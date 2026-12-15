"""Putaran 185 rotasi C job/worker + D integrasi device.

C1: fase non-handler run_job (recheck pra-handler dan pencatatan
kegagalan) kini berbatas RECHECK_TIMEOUT_S. Sebelumnya kedua fase
berjalan di luar JOB_TIMEOUT_S on engine tanpa command_timeout:
koneksi yang stall per-koneksi menggantungkan await-nya selamanya,
heartbeat sesi terpisah membuat stale-release is not pernah
menyelamatkan, dan slot worker hilang permanen. Recheck yang macet
kini mengembalikan job ke queue tanpa penalti; pencatatan
kegagalan yang macet dicoba sekali lagi lewat _fail_fallback
berbatas. Pembatalan dari tenggat fase dibedakan dari shutdown
lewat phase_deadline.expired() di semua penangan
CancelledError/cancelling().

C2: exists_other_running_job mensyaratkan handler_started_at
terisi (cermin 182 C2 on exists_cli_job_finished_since): klaim
pra-handler belum membuka sesi CLI, jadi cannot be menjadi
penyebab penolakan sesi yang sedang dinilai.

D2: refresh_onu_detail on fase down pasti mengosongkan seluruh
kolom optik lewat clear_optical bersama dan is not memajukan
last_sync_at. Sebelumnya Value optik non-None yang ikut terbawa
detail (mis. atenuasi mencetak bacaan terakhir ONU yang sudah
LOS) ditulis apa adanya: UI menampilkan Rx/Tx seolah bacaan segar
pada ONU mati.

Tes DB-free: fake sesi + monkeypatch, pola test_round60_ef dan
test_optical_clear_on_refresh.
"""

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.drivers.types import OnuLiveDetail
from app.repositories import job_repo
from app.services import onu_service
from app.worker import main as worker
from fakes_onu_detail import FakeDb, FakeDriver, FakeJob, _onu, _pon

TOKEN = datetime(2026, 12, 8, 18, 0, tzinfo=UTC)
OPTICAL = ("rx_power_dbm", "tx_power_dbm", "olt_rx_power_dbm",
           "temperature_c", "voltage_v", "bias_current_ma")


# --- C1: batas fase non-handler run_job --------------------------------------

class _SessionCtx:
    def __init__(self, db):
        self._db = db

    async def __aenter__(self):
        return self._db

    async def __aexit__(self, *_a):
        return False


class _HangGetDb:
    """Sesi yang query pertamanya menggantung: koneksi stall."""

    async def get(self, _model, _pk, **_kw):
        await asyncio.sleep(30)

    async def commit(self):
        pass

    async def rollback(self):
        pass


def _job_ns():
    return SimpleNamespace(
        id=42, status="running", started_at=TOKEN,
        job_type="tr069_refresh", created_by=None, onu_id=None,
        created_at=TOKEN, first_claimed_at=TOKEN)


def _olt_ns():
    return SimpleNamespace(
        id=8, deleted_at=None, is_active=True, host="10.0.0.1",
        cli_port=22, snmp_port=161)


class _RecheckDb:
    """Recheck lolos sampai dispatch ACS; rollback pencatatan bisa macet."""

    def __init__(self, hang_rollback=False):
        self.hang_rollback = hang_rollback

    async def get(self, model, _pk, **_kw):
        return _job_ns() if model.__name__ == "Job" else _olt_ns()

    async def commit(self):
        pass

    async def rollback(self):
        if self.hang_rollback:
            await asyncio.sleep(30)


async def _fake_heartbeat(_job_id, stop, _token=None):
    await stop.wait()


def _patch_run_job(monkeypatch, db):
    monkeypatch.setattr(worker, "SessionLocal", lambda: _SessionCtx(db))
    monkeypatch.setattr(worker, "RECHECK_TIMEOUT_S", 0.2)
    monkeypatch.setattr(worker, "_heartbeat_loop", _fake_heartbeat)
    monkeypatch.setattr(worker.olt_repo, "try_lock_olt",
                        AsyncMock(return_value=(_olt_ns(), True)))
    requeue = AsyncMock()
    monkeypatch.setattr(worker, "_shutdown_requeue", requeue)
    return requeue


async def test_recheck_macet_dikembalikan_tanpa_penalti(monkeypatch):
    """db.get pertama menggantung: tenggat fase mengembalikan job
    ke queue (handler belum mulai), slot is not hilang."""
    _patch_run_job(monkeypatch, _HangGetDb())
    # Putaran 269 C1: penyelesaian timeout recheck lewat
    # _recheck_timeout_requeue berakuntansi, bukan
    # _shutdown_requeue polos.
    recheck_requeue = AsyncMock()
    monkeypatch.setattr(worker, "_recheck_timeout_requeue", recheck_requeue)
    await asyncio.wait_for(worker.run_job(42, 8, claim_token=TOKEN), 5)
    recheck_requeue.assert_awaited_once()
    args, _kwargs = recheck_requeue.await_args
    assert args[0] == 42 and args[1] == TOKEN


async def test_pencatatan_kegagalan_macet_jatuh_ke_fallback(monkeypatch):
    """Handler gagal lalu rollback pencatatan menggantung: tenggat
    fase mencatat kegagalan asli lewat _fail_fallback, BUKAN
    requeue shutdown tanpa penalti (itu mengulang kegagalan
    deterministik tanpa batas)."""
    requeue = _patch_run_job(monkeypatch, _RecheckDb(hang_rollback=True))
    monkeypatch.setattr(
        worker, "_execute_with_heartbeat",
        AsyncMock(side_effect=RuntimeError("handler gagal")))
    fallback = AsyncMock()
    monkeypatch.setattr(worker, "_fail_fallback", fallback)
    await asyncio.wait_for(worker.run_job(42, 8, claim_token=TOKEN), 5)
    fallback.assert_awaited_once()
    args, kwargs = fallback.await_args
    assert isinstance(args[1], RuntimeError)
    assert kwargs["handler_started"] is True
    requeue.assert_not_awaited()


async def test_jalur_normal_tidak_terganggu_tenggat_fase(monkeypatch):
    """Job ACS normal tetap dieksekusi handlernya: tenggat fase
    dimatikan tepat sebelum handler berjalan."""
    requeue = _patch_run_job(monkeypatch, _RecheckDb())
    execute = AsyncMock()
    monkeypatch.setattr(worker, "_execute_with_heartbeat", execute)
    fallback = AsyncMock()
    monkeypatch.setattr(worker, "_fail_fallback", fallback)
    await asyncio.wait_for(worker.run_job(42, 8, claim_token=TOKEN), 5)
    execute.assert_awaited_once()
    requeue.assert_not_awaited()
    fallback.assert_not_awaited()


# --- C2: exists_other_running_job mensyaratkan handler mulai ------------------

class _ScalarDb:
    def __init__(self, value=None):
        self.value = value
        self.statements = []

    async def scalar(self, stmt):
        self.statements.append(stmt)
        return self.value


async def test_exists_other_running_job_mensyaratkan_handler_mulai():
    db = _ScalarDb(value=None)
    out = await job_repo.exists_other_running_job(db, 8, exclude_job_id=42)
    assert out is False
    sql = str(db.statements[0].compile())
    assert "handler_started_at IS NOT NULL" in sql
    assert "status" in sql


# --- D2: refresh detail fase down pasti mengosongkan optik ---------------------

@pytest.fixture
def patched(monkeypatch):
    onu, pon = _onu(), _pon()

    async def fake_load(_db, _job):
        return onu, pon

    async def noop(*_a, **_kw):
        return None

    monkeypatch.setattr(onu_service, "_load", fake_load)
    monkeypatch.setattr(onu_service, "log_activity", noop)
    return onu, pon


def _stale(onu):
    onu.rx_power_dbm = -24.0
    onu.tx_power_dbm = 2.1
    onu.olt_rx_power_dbm = -18.2
    onu.temperature_c = 43.5
    onu.voltage_v = 3.28
    onu.bias_current_ma = 12.0
    onu.last_sync_at = datetime(2026, 12, 1, 0, 0, tzinfo=UTC)


def _detail_driver(driver, monkeypatch, detail):
    async def fetch(*_a):
        return detail

    monkeypatch.setattr(driver, "fetch_onu_detail", fetch)
    return driver


@pytest.mark.parametrize("phase", ["los", "dyinggasp", "poweroff"])
async def test_refresh_down_pasti_mengosongkan_optik_bawaan_detail(
        patched, monkeypatch, phase):
    """Fase down pasti + detail membawa optik non-None (bacaan
    terakhir dari atenuasi): seluruh kolom optik dikosongkan dan
    last_sync_at is not maju, not Rx segar palsu on ONU mati."""
    onu, _ = patched
    _stale(onu)
    last_sync = onu.last_sync_at
    detail = OnuLiveDetail(
        phase_state=phase, rx_power_dbm=-25.0, tx_power_dbm=2.0,
        olt_rx_power_dbm=-19.0, temperature_c=40.0, voltage_v=3.3,
        raw_command="x")
    driver = _detail_driver(FakeDriver(), monkeypatch, detail)
    await onu_service.refresh_onu_detail(FakeDb(), FakeJob(), driver)
    assert [getattr(onu, f) for f in OPTICAL] == [None] * len(OPTICAL)
    assert onu.last_sync_at == last_sync


async def test_refresh_working_tetap_menulis_dan_memajukan_sync(patched):
    """Jalur normal is not berubah: fase working menulis optik baru
    dan memajukan last_sync_at."""
    onu, _ = patched
    _stale(onu)
    last_sync = onu.last_sync_at
    await onu_service.refresh_onu_detail(FakeDb(), FakeJob(), FakeDriver())
    assert onu.rx_power_dbm == -26.51
    assert onu.last_sync_at > last_sync
