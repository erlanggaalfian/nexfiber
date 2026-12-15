"""Tes putaran 299 (rotasi C job/worker + D integrasi perangkat).

C299-1: LockLostError yang terdeteksi watcher sesudah badan
kunci selesai (mark_success sudah commit sukses di dalam
badan) kini memasang penanda divergensi ONU; sebelumnya _fail
membaca baris terminal sukses dan membuang kegagalannya
sebagai zombie tanpa penanda, padahal sesi penulis lain bisa
menyisip selagi kunci hilang.

C299-2: pembatalan job pending menilai bukti persisten
device_may_be_touched, bukan attempts. attempts terhitung
untuk kegagalan validasi pra-device (penanda divergensi
palsu) dan dikembalikan requeue shutdown di tengah handler
(penanda hilang padahal perintah bisa sudah terkirim).
Bukti diisi mark_failed berpenanda divergensi, requeue
shutdown handler-started, dan stale-release handler-started.
"""
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.core.exceptions import LockLostError
from app.models.onu import OnuStatus as DbOnuStatus
from app.repositories import job_repo, onu_repo
from app.worker import main as worker_main

# --- Pin tiga bug 2026-12-02 ---------------------------------------------------


def test_pin_status_perhatian_enum_sah():
    assert set(onu_repo.ATTENTION_DOWN_STATUSES) <= set(DbOnuStatus.enums)


def test_pin_rx_power_dbm_angka_bukan_string_decimal():
    from app.schemas.onu import OnuRow

    row = OnuRow(
        id=1, serial_number="ABC123", name=None, customer_name=None,
        customer_id=None, olt_id=1, olt_name="OLT", slot=1, port=1,
        onu_index=1, onu_type=None, status="online",
        config_state="success", admin_state="enabled",
        rx_power_dbm=Decimal("-20.50"), olt_rx_power_dbm=None,
        download_profile_name=None, upload_profile_name=None,
        vlan_number=None, zone_name=None, splitter_name=None,
        last_seen_at=None, last_down_at=None, last_down_reason=None)
    assert isinstance(row.rx_power_dbm, float)
    assert '"rx_power_dbm":-20.5' in row.model_dump_json()


@pytest.mark.asyncio
async def test_pin_date_bin_interval_timedelta():
    captured = {}

    class _Db:
        async def execute(self, stmt):
            captured["stmt"] = stmt
            return iter([])

    await onu_repo.signal_history_bucketed(
        _Db(), 1, datetime(2026, 12, 9, tzinfo=UTC),
        datetime(2026, 12, 10, tzinfo=UTC), timedelta(hours=1))
    params = captured["stmt"].compile().params
    assert any(isinstance(v, timedelta) for v in params.values())


# --- C299-1: LockLostError sesudah mark_success -------------------------------


class _FailDb:
    """Sesi palsu _fail: baris job tetap, OLT tidak ditemukan."""

    def __init__(self, job):
        self._job = job
        self.commits = 0

    async def rollback(self):
        pass

    async def commit(self):
        self.commits += 1

    async def get(self, model, _id, populate_existing=False, **_kw):
        from app.models.job import Job

        return self._job if model is Job else None

    async def execute(self, _stmt):
        # Cap zombie membaca tiga kolom identitas saja (586);
        # OLT tidak ditemukan di fake ini, jadi tanpa cap.
        return SimpleNamespace(first=lambda: None)


def _success_job(token, *, handler_started=True):
    return SimpleNamespace(
        id=41, job_type="set_onu_vlan", status="success",
        olt_id=3, onu_id=7, created_by=1, attempts=1, max_attempts=3,
        started_at=token,
        handler_started_at=token if handler_started else None,
        error_code=None)


@pytest.mark.asyncio
async def test_c299_1_lock_lost_sesudah_sukses_menandai_divergensi(monkeypatch):
    marks = []

    async def fake_mark(db, jobs, **kwargs):
        marks.append((jobs, kwargs))

    monkeypatch.setattr(job_repo, "_mark_exhausted_onu_effects", fake_mark)
    token = datetime.now(UTC)
    job = _success_job(token)
    db = _FailDb(job)
    await worker_main._fail(
        db, 41, LockLostError("kunci hilang"), token,
        handler_started=True)
    assert len(marks) == 1
    assert marks[0][0] == [job]
    assert marks[0][1]["write_action"] == "onu.write.lock_lost_after_success"
    assert db.commits == 1
    assert job.status == "success"  # status sukses tidak diubah


@pytest.mark.asyncio
async def test_c299_1_token_beda_tidak_menandai(monkeypatch):
    marks = []

    async def fake_mark(db, jobs, **kwargs):
        marks.append(jobs)

    monkeypatch.setattr(job_repo, "_mark_exhausted_onu_effects", fake_mark)
    token = datetime.now(UTC)
    job = _success_job(token)
    db = _FailDb(job)
    await worker_main._fail(
        db, 41, LockLostError("kunci hilang"),
        token - timedelta(minutes=5), handler_started=True)
    assert marks == []


@pytest.mark.asyncio
async def test_c299_1_bukan_lock_lost_tidak_menandai(monkeypatch):
    marks = []

    async def fake_mark(db, jobs, **kwargs):
        marks.append(jobs)

    monkeypatch.setattr(job_repo, "_mark_exhausted_onu_effects", fake_mark)
    token = datetime.now(UTC)
    job = _success_job(token)
    db = _FailDb(job)
    await worker_main._fail(
        db, 41, RuntimeError("galat lain"), token, handler_started=True)
    assert marks == []


@pytest.mark.asyncio
async def test_c299_1_handler_belum_mulai_tidak_menandai(monkeypatch):
    marks = []

    async def fake_mark(db, jobs, **kwargs):
        marks.append(jobs)

    monkeypatch.setattr(job_repo, "_mark_exhausted_onu_effects", fake_mark)
    token = datetime.now(UTC)
    job = _success_job(token, handler_started=False)
    db = _FailDb(job)
    await worker_main._fail(
        db, 41, LockLostError("kunci hilang"), token,
        handler_started=False)
    assert marks == []


# --- C299-2: bukti sentuh perangkat persisten ---------------------------------


def test_c299_2_helper_bukti_sentuh():
    assert job_repo.prior_attempt_may_have_touched_device(
        SimpleNamespace(device_may_be_touched=True, attempts=0)) is True
    assert job_repo.prior_attempt_may_have_touched_device(
        SimpleNamespace(device_may_be_touched=False, attempts=3)) is False
    # Baris tanpa kolom (fake lama) jatuh ke attempts.
    assert job_repo.prior_attempt_may_have_touched_device(
        SimpleNamespace(attempts=1)) is True
    assert job_repo.prior_attempt_may_have_touched_device(
        SimpleNamespace(attempts=0)) is False


async def _cancel(monkeypatch, job):
    from app.models.user import User
    from app.services import job_service

    marks = []

    async def fake_mark(db, jobs, **kwargs):
        marks.append((jobs, kwargs))

    async def fake_fail_configuring(db, _job):
        return None

    monkeypatch.setattr(job_repo, "_mark_exhausted_onu_effects", fake_mark)
    monkeypatch.setattr(job_repo, "fail_configuring_onu", fake_fail_configuring)
    monkeypatch.setattr(job_service, "get_job", AsyncMock(return_value=job))
    viewer = User(id=1, username="uji", full_name="Uji",
                  password_hash="x", role="superadmin")
    db = MagicMock()
    db.execute = AsyncMock(return_value=MagicMock(rowcount=1))
    db.commit = AsyncMock()
    db.rollback = AsyncMock()
    out = await job_service.cancel_job(db, job.id, MagicMock(), viewer=viewer)
    assert out.status == "cancelled"
    return marks


@pytest.mark.asyncio
async def test_c299_2_batal_validasi_pra_device_tanpa_penanda(monkeypatch):
    from app.models.job import Job

    # attempts 2 dari kegagalan validasi pra-device: perangkat
    # tidak pernah disentuh, penanda divergensi tidak boleh ada.
    job = Job(id=11, job_type="set_onu_vlan", status="pending",
              olt_id=3, onu_id=7, created_by=1, attempts=2,
              device_may_be_touched=False,
              error_code="ValidationAppError")
    assert await _cancel(monkeypatch, job) == []


@pytest.mark.asyncio
async def test_c299_2_batal_sesudah_shutdown_handler_menandai(monkeypatch):
    from app.models.job import Job

    # attempts kembali 0 oleh requeue shutdown, tetapi handler
    # sempat berjalan: penanda divergensi wajib ada.
    job = Job(id=12, job_type="set_onu_vlan", status="pending",
              olt_id=3, onu_id=7, created_by=1, attempts=0,
              device_may_be_touched=True)
    marks = await _cancel(monkeypatch, job)
    assert len(marks) == 1
    assert marks[0][1]["write_action"] == "onu.write.cancelled_after_attempt"


class _MarkDb:
    def __init__(self):
        self.values = {}

    async def execute(self, stmt, *_a, **_kw):
        for column, value in stmt._values.items():
            self.values[column.key] = getattr(value, "value", value)
        return SimpleNamespace(rowcount=1)

    async def commit(self):
        pass

    async def rollback(self):
        pass


def _pending_job(**over):
    base = dict(
        id=5, status="running", started_at=datetime.now(UTC),
        attempts=1, max_attempts=3, result=None, finished_at=None,
        duration_ms=None, error_message=None, error_code=None,
        locked_at=None, locked_by=None, run_after=None,
        handler_started_at=None, first_claimed_at=None,
        device_may_be_touched=False)
    base.update(over)
    return SimpleNamespace(**base)


@pytest.mark.asyncio
async def test_c299_2_mark_failed_menulis_bukti_sentuh():
    db = _MarkDb()
    job = _pending_job()
    assert await job_repo.mark_failed(
        db, job, "timeout", "JobTimeoutError",
        mark_onu_divergence=True) is True
    assert db.values["device_may_be_touched"] is True
    assert job.device_may_be_touched is True


@pytest.mark.asyncio
async def test_c299_2_mark_failed_pra_device_tidak_menulis_bukti():
    db = _MarkDb()
    job = _pending_job()
    assert await job_repo.mark_failed(
        db, job, "validasi", "ValidationAppError",
        mark_onu_divergence=False) is True
    assert db.values["device_may_be_touched"] is False


@pytest.mark.asyncio
async def test_c299_2_bukti_lama_bertahan_mark_failed_berikutnya():
    db = _MarkDb()
    job = _pending_job(device_may_be_touched=True)
    assert await job_repo.mark_failed(
        db, job, "validasi", "ValidationAppError",
        mark_onu_divergence=False) is True
    assert db.values["device_may_be_touched"] is True


@pytest.mark.asyncio
async def test_c299_2_requeue_shutdown_menulis_bukti_sentuh():
    db = _MarkDb()
    job = _pending_job()
    assert await job_repo.requeue_unpenalized(
        db, job, timedelta(0), "worker berhenti",
        device_may_be_touched=True) is True
    assert db.values["device_may_be_touched"] is True
    assert db.values["attempts"] == 0


@pytest.mark.asyncio
async def test_c299_2_shutdown_handler_mulai_meneruskan_bukti(monkeypatch):
    from contextlib import asynccontextmanager

    token = datetime.now(UTC)
    job = SimpleNamespace(
        id=9, job_type="set_onu_vlan", status="running",
        started_at=token, handler_started_at=token,
        attempts=1, max_attempts=3)
    captured = {}

    @asynccontextmanager
    async def fake_session():
        yield _FailDb(job)

    async def fake_requeue(db, _job, delay, reason, **kwargs):
        captured.update(kwargs)
        return True

    monkeypatch.setattr(worker_main, "_control_session", fake_session)
    monkeypatch.setattr(job_repo, "requeue_unpenalized", fake_requeue)
    await worker_main._requeue_on_shutdown(9, token, handler_started=True)
    assert captured["device_may_be_touched"] is True


@pytest.mark.asyncio
async def test_c299_2_stale_release_requeue_menulis_bukti():
    captured = []

    class _Db:
        async def execute(self, stmt):
            # Dialek PostgreSQL: ekspresi interval zombie_until
            # (putaran 323 C1) hanya ter-render literal pada
            # dialek produksinya.
            from sqlalchemy.dialects import postgresql

            captured.append(str(stmt.compile(
                dialect=postgresql.dialect(),
                compile_kwargs={"literal_binds": True})))
            return SimpleNamespace(rowcount=0, all=lambda: [])

        async def commit(self):
            pass

    await job_repo.release_stale_locks(_Db(), timedelta(minutes=5))
    requeued = [s for s in captured if "WorkerDied" in s
                and "rescheduled" in s]
    assert requeued and "device_may_be_touched" in requeued[0]

# --- D299-1: deteksi error CLI bentuk tanpa % ---------------------------------


@pytest.mark.parametrize("text", [
    "Error 20202: Invalid input detected",
    "Error: Unknown command",
    "Error: command rejected",
    "ZXAN# %Error 20202: Invalid input detected",
    "%There is no such flow",
    "The operation failed",
    "Code 63953-GPONSRV : Flow does not exist.",
])
def test_d299_1_error_tanpa_persen_terdeteksi(text):
    from app.drivers.errors import ZTE_ERROR_PATTERNS, is_error_output

    assert is_error_output(text, ZTE_ERROR_PATTERNS) is True


@pytest.mark.parametrize("text", [
    "description operation failed cafe",
    "description already exist cafe",
    "name errors happened yesterday",
    "cafe# operation failed kemarin",
    "description %error palsu",
])
def test_d299_1_teks_bebas_bukan_error(text):
    from app.drivers.errors import ZTE_ERROR_PATTERNS, is_error_output

    assert is_error_output(text, ZTE_ERROR_PATTERNS) is False


def test_d299_1_absence_bersubjek_dan_write_busy():
    from app.drivers.errors import is_absence_output, is_write_busy_output

    assert is_absence_output("Flow does not exist.") is True
    assert is_absence_output("Vlan 100 not found") is True
    assert is_absence_output("description not found") is False
    assert is_write_busy_output(
        "Error: Writing is on, please wait") is True


# --- D299-2: paritas token kredensial -----------------------------------------


def test_d299_2_token_titik_koma_ditolak_driver():
    from app.drivers.errors import CommandValidationError
    from app.drivers.zte_onu_actions import _validate_cli_token, build_tr069

    with pytest.raises(CommandValidationError):
        _validate_cli_token("a;b", "Password PPPoE")
    with pytest.raises(CommandValidationError):
        build_tr069(1, 1, 1, acs_url="http://192.0.2.1:7547",
                    username="u;exit", password="p;w", mgmt_vlan=100)


def test_d299_2_paritas_lapisan_simpan():
    from app.core.exceptions import ValidationAppError
    from app.core.pppoe import validate_pppoe_password
    from app.services.tr069_service import _acs_token

    with pytest.raises(ValidationAppError):
        _acs_token('a"b', "Password ACS")
    with pytest.raises(ValidationAppError):
        _acs_token("a;b", "Password ACS")
    with pytest.raises(ValueError):
        validate_pppoe_password('a"b')
    # Nilai sah tetap lolos di ketiga lapisan.
    assert _acs_token("s3cret!", "Password ACS") == "s3cret!"
    validate_pppoe_password("s3cret!")


# --- D299-3: marker truncasi hanya sufiks -------------------------------------


def test_d299_3_marker_di_tengah_teks_bukan_truncasi():
    from app.drivers.transport.output import (
        MAX_OUTPUT_CHARS,
        TRUNCATION_MARKER,
        cap_output,
        output_truncated,
    )

    text = (f"interface gpon-onu_1/1/1:1\n description toko "
            f"{TRUNCATION_MARKER} cabang\nend\n")
    capped = cap_output(text)
    assert capped == text
    assert output_truncated(capped) is False
    assert output_truncated(cap_output("x" * (MAX_OUTPUT_CHARS + 1))) is True
    assert output_truncated(None) is False


@pytest.mark.asyncio
async def test_d299_3_read_marker_tengah_tidak_ditolak():
    from app.drivers.transport.output import TRUNCATION_MARKER
    from app.drivers.zte_c320 import ZteC320Driver

    class _Cli:
        async def show(self, command, **_kw):
            return f"description toko {TRUNCATION_MARKER} cabang\nend"

    driver = ZteC320Driver.__new__(ZteC320Driver)
    out = await driver._read(_Cli(), "show running-config interface x")
    assert "cabang" in out


# --- D299-4: sel numerik laporan ONU tervalidasi ------------------------------


@pytest.mark.parametrize("token", ["abc", "12a", "-5", "1e2", "12.5", "99999"])
def test_d299_4_vlan_id_non_digit(token):
    from app.drivers.onu_report import _vlan_id_cell

    assert _vlan_id_cell(token) == "--"


def test_d299_4_vlan_list_dan_blok():
    from app.drivers.onu_report import _vlan_list_cell, lan_block, vlan_block

    assert _vlan_list_cell("100,xyz") == "100,--"
    assert _vlan_list_cell("100,200-300") == "100,200-300"
    out = vlan_block("eth_0/1 trunk abc -1 xyz")
    assert "abc" not in out and "xyz" not in out and "-1" not in out
    lan = lan_block("eth_0/1 auto enable -99 1e9")
    assert "-99" not in lan and "1e9" not in lan


# --- D299-5: sentinel optik 0.0 di konsumen -----------------------------------


@pytest.mark.asyncio
async def test_d299_5_sentinel_nol_tidak_ditulis():
    import uuid

    from sqlalchemy import delete, text

    from app.core.db import SessionLocal, engine
    from app.drivers.types import OpticalSample
    from app.models.olt import Olt, PonPort
    from app.models.onu import Onu, OnuSignalHistory
    from app.models.user import User
    from app.services import sync_service

    async def _db_up():
        try:
            async with engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
            return True
        except Exception:
            return False

    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    async with SessionLocal() as db:
        user = User(username=f"d_{tag}", full_name="d",
                    password_hash="x", role="admin")
        db.add(user)
        await db.flush()
        olt = Olt(name=f"d_{tag}", host="192.0.2.51", vendor="zte",
                  model="C320", cli_username="x", cli_password_enc=b"x",
                  snmp_community_enc=b"x", owner_id=user.id,
                  pon_port_count=8, cli_port=25000 + int(tag, 16) % 9000)
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        db.add(pon)
        await db.flush()
        onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                  serial_number=f"D{tag}1", status="online",
                  config_state="success", rx_power_dbm=-21.0,
                  temperature_c=45.0, voltage_v=3.3,
                  bias_current_ma=12.0)
        db.add(onu)
        await db.commit()
        olt_id, user_id, onu_id = olt.id, user.id, onu.id

    class _Driver:
        async def fetch_optical(self, slot, port):
            return [OpticalSample(
                slot=1, port=1, onu_id=1, rx_power_dbm=-22.0,
                temperature_c=0.0, voltage_v=0.0,
                bias_current_ma=12.0)]

    try:
        async with SessionLocal() as db:
            olt = await db.get(Olt, olt_id)
            await sync_service.sync_onu_optical(db, olt, _Driver())
            await db.commit()
        async with SessionLocal() as db:
            onu = await db.get(Onu, onu_id)
            assert onu.rx_power_dbm == -22.0
            # 0.0 sentinel: tanpa bacaan, bukan pengukuran 0.00.
            assert onu.temperature_c is None
            assert onu.voltage_v is None
            assert onu.bias_current_ma == 12.0
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(OnuSignalHistory).where(
                OnuSignalHistory.onu_id == onu_id))
            await db.execute(delete(Onu).where(Onu.olt_id == olt_id))
            await db.execute(delete(PonPort).where(PonPort.olt_id == olt_id))
            await db.execute(delete(Olt).where(Olt.id == olt_id))
            await db.execute(delete(User).where(User.id == user_id))
            await db.commit()
        await engine.dispose()

# --- C299-3: gerbang FIFO klaim job tulis -------------------------------------


def test_c299_3_sql_klaim_memuat_gerbang_fifo():
    import re

    aged, young = job_repo._claim_stmts(datetime.now(UTC))
    for stmt in (aged, young):
        sql = str(stmt.compile(compile_kwargs={"literal_binds": True}))
        assert "EXISTS" in sql
        # Alias job lebih tua (nomor alias bergantung urutan
        # EXISTS lain di statement yang sama).
        assert re.search(r"jobs_\d+\.id < jobs\.id", sql)
        assert re.search(r"jobs_\d+\.onu_id = jobs\.onu_id", sql)
        assert re.search(r"jobs_\d+\.status = 'pending'", sql)


@pytest.mark.asyncio
async def test_c299_3_job_baru_tidak_menyalip_job_tua_tertunda():
    import uuid

    from sqlalchemy import delete, text

    from app.core.db import SessionLocal, engine
    from app.models.job import Job
    from app.models.olt import Olt, PonPort
    from app.models.onu import Onu
    from app.models.user import User

    async def _db_up():
        try:
            async with engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
            return True
        except Exception:
            return False

    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    async with SessionLocal() as db:
        user = User(username=f"f_{tag}", full_name="f",
                    password_hash="x", role="admin")
        db.add(user)
        await db.flush()
        olt = Olt(name=f"f_{tag}", host="192.0.2.52", vendor="zte",
                  model="C320", cli_username="x", cli_password_enc=b"x",
                  snmp_community_enc=b"x", owner_id=user.id,
                  pon_port_count=8, cli_port=26000 + int(tag, 16) % 9000)
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        db.add(pon)
        await db.flush()
        onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                  serial_number=f"F{tag}1", status="online",
                  config_state="success")
        db.add(onu)
        await db.flush()
        now = datetime.now(UTC)
        tua = Job(job_type="onu_mode", olt_id=olt.id, onu_id=onu.id,
                  status="pending", payload={}, priority=100,
                  run_after=now + timedelta(minutes=5))
        baru = Job(job_type="set_onu_vlan", olt_id=olt.id, onu_id=onu.id,
                   status="pending", payload={}, priority=100,
                   run_after=now - timedelta(minutes=1))
        db.add_all([tua, baru])
        await db.commit()
        olt_id, user_id, tua_id, baru_id = olt.id, user.id, tua.id, baru.id
    # claim_next memilih job pending global: sisa pending tes lain
    # di DB bersama ikut terklaim dan memalsukan kegagalan FIFO
    # (putaran 300, kelas round227). Parkir job asing dulu.
    from conftest import park_foreign_pending_jobs, unpark_pending_jobs

    parked = await park_foreign_pending_jobs({tua_id, baru_id})
    try:
        async with SessionLocal() as db:
            # Job baru runnable tetapi job tua se-ONU masih
            # pending tertunda: klaim tidak boleh menyalip.
            claimed = await job_repo.claim_next(db, "uji-fifo")
            assert claimed is None or claimed.id not in (tua_id, baru_id)
            await db.rollback()
        async with SessionLocal() as db:
            tua = await db.get(Job, tua_id)
            tua.status = "success"
            tua.finished_at = datetime.now(UTC)
            await db.commit()
        async with SessionLocal() as db:
            claimed = await job_repo.claim_next(db, "uji-fifo")
            assert claimed is not None and claimed.id == baru_id
            await db.rollback()
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(Job).where(Job.olt_id == olt_id))
            await db.execute(delete(Onu).where(Onu.olt_id == olt_id))
            await db.execute(delete(PonPort).where(PonPort.olt_id == olt_id))
            await db.execute(delete(Olt).where(Olt.id == olt_id))
            await db.execute(delete(User).where(User.id == user_id))
            await db.commit()
        await unpark_pending_jobs(parked)
        await engine.dispose()


# --- C299-4: hapus idempoten absent wajib tetap memersist write ------------


class _DeleteDriver:
    def __init__(self, verdict, delete_result):
        self.verdict = verdict
        self.delete_result = delete_result
        self.delete_calls = []

    async def verify_onu_serial(self, slot, port, onu_id, expected):
        return self.verdict

    async def delete(self, slot, port, onu_id, expected_serial=None):
        # Gerbang serial kini di dalam sesi delete (2026-12-11):
        # putusan mismatch/unverified gagal sebelum tulis,
        # absent/ok lanjut menghapus.
        self.delete_calls.append((slot, port, onu_id))
        if self.verdict == "mismatch":
            from app.core.exceptions import DriverError
            raise DriverError(
                "The ONU serial at this position differs from the "
                "stored data; run an inventory sync to update the "
                "position")
        if self.verdict not in ("ok", "absent"):
            from app.core.exceptions import DriverError
            raise DriverError(
                "The ONU serial at this position could not be read "
                "from the device; write commands are held until "
                "the position is verified")
        return self.delete_result


def _delete_fakes(monkeypatch):
    from app.drivers.errors import result_error
    from app.services import onu_service

    monkeypatch.setattr(onu_service, "ensure_writes_allowed", lambda: None)
    onu = SimpleNamespace(
        id=7, olt_id=3, onu_index=1, serial_number="ZTEGC1234567",
        deleted_at=None)
    pon = SimpleNamespace(slot=1, port=2)

    async def fake_load(_db, _job):
        return onu, pon

    monkeypatch.setattr(onu_service, "_load", fake_load)
    recorded = []

    async def fake_record(_db, _job, _onu, action, result):
        # Cermin kontrak _record: kegagalan driver diangkat
        # sebagai galat sesudah log ditulis.
        recorded.append((action, result))
        if not result.success:
            raise result_error(result, "OLT rejected command")

    monkeypatch.setattr(onu_service, "_record", fake_record)

    class _Db:
        async def get(self, *_a, **_kw):
            return onu

        async def execute(self, _stmt):
            # Cek idempoten deleted_at saja (putaran 594).
            return SimpleNamespace(
                first=lambda: (onu.deleted_at,))

    job = SimpleNamespace(
        id=99, onu_id=7, created_by=5, payload={}, started_at=None)
    return onu_service, onu, _Db(), job, recorded


async def test_c299_4_delete_absent_tetap_memanggil_driver_delete(monkeypatch):
    from app.drivers.types import DriverResult

    onu_service, onu, db, job, recorded = _delete_fakes(monkeypatch)
    driver = _DeleteDriver("absent", DriverResult(
        success=True,
        raw_command="interface gpon-olt_1/1/2\nno onu 1\nexit\nwrite",
        raw_output="%Code 20202: ONU does not exist\nwrite ok",
        message="deleted"))
    out = await onu_service.delete_onu(db, job, driver)
    # Jalur persistensi driver (write) wajib berjalan walau
    # posisi terbukti kosong: hapus percobaan sebelumnya bisa
    # baru teraplikasi di running-config.
    assert driver.delete_calls == [(1, 2, 1)]
    assert onu.deleted_at is not None
    assert recorded[0][0] == "onu.delete"
    assert out["raw_command"].endswith("write")


async def test_c299_4_delete_write_gagal_tidak_diubah_sukses(monkeypatch):
    from app.core.exceptions import DriverError
    from app.drivers.types import DriverResult

    onu_service, onu, db, job, _recorded = _delete_fakes(monkeypatch)
    driver = _DeleteDriver("ok", DriverResult(
        success=False,
        raw_command="interface gpon-olt_1/1/2\nno onu 1\nexit\nwrite",
        raw_output=("%Code 20202: ONU does not exist\n"
                    "%Error: write did not complete"),
        message="write failed", transient=True))
    with pytest.raises(DriverError):
        await onu_service.delete_onu(db, job, driver)
    # Penanda absence pada keluaran agregat tidak mengubah
    # kegagalan write menjadi sukses: baris belum terhapus
    # dan retry mengulang persistensinya.
    assert onu.deleted_at is None


async def test_c299_4_delete_for_reauthorize_absent_tetap_write():
    from app.drivers.types import DriverResult
    from app.services import onu_service

    class _Db:
        async def rollback(self):
            pass

        async def get(self, *_a, **_kw):
            return None

        async def commit(self):
            pass

    onu = SimpleNamespace(id=7, serial_number="ZTEGC1234567")
    driver = _DeleteDriver("absent", DriverResult(
        success=True, raw_command="no onu 1\nwrite",
        raw_output="%Code 20202: ONU does not exist\nwrite ok",
        message="deleted"))
    result = await onu_service._delete_for_reauthorize(
        _Db(), onu, driver, 1, 2, 1)
    assert driver.delete_calls == [(1, 2, 1)]
    assert result.success is True


# --- C299-5: sukses delegasi TR-069 bukan bukti sesi CLI ---------------------


async def test_c299_5_onu_mode_delegasi_berpenanda(monkeypatch):
    from app.services import onu_action_service

    async def fake_run_action(*_a, **_kw):
        return {"ok": True, "executed": False, "job_id": 123,
                "detail": "job tr069_set_params #123 created"}

    monkeypatch.setattr(onu_action_service, "run_action", fake_run_action)

    class _Db:
        async def get(self, *_a, **_kw):
            return SimpleNamespace(id=5)

        async def execute(self, *_a, **_kw):
            # Aktor lima kolom load_actor (putaran 593).
            row = (5, "admin", None, None, True)
            return SimpleNamespace(first=lambda: row)

    job = SimpleNamespace(id=9, onu_id=7, created_by=5, payload={})
    out = await onu_action_service.run_onu_mode_job(_Db(), job, None)
    assert out["delegated"] is True
    assert out["delegated_job_id"] == 123


async def test_c299_5_onu_mode_tereksekusi_tanpa_penanda(monkeypatch):
    from app.services import onu_action_service

    async def fake_run_action(*_a, **_kw):
        return {"ok": True, "executed": True, "detail": "applied"}

    monkeypatch.setattr(onu_action_service, "run_action", fake_run_action)

    class _Db:
        async def get(self, *_a, **_kw):
            return SimpleNamespace(id=5)

        async def execute(self, *_a, **_kw):
            # Aktor lima kolom load_actor (putaran 593).
            row = (5, "admin", None, None, True)
            return SimpleNamespace(first=lambda: row)

        async def scalar(self, _stmt):
            # Penyembuhan failed load_only (putaran 594).
            return SimpleNamespace(id=7, deleted_at=None,
                                   config_state="success")

    job = SimpleNamespace(id=9, onu_id=7, created_by=5, payload={})
    out = await onu_action_service.run_onu_mode_job(_Db(), job, None)
    assert "delegated" not in out


async def test_c299_5_delegasi_bukan_bukti_sesi_db():
    import uuid

    from sqlalchemy import delete, text

    from app.core.db import SessionLocal, engine
    from app.models.job import Job
    from app.models.olt import Olt
    from app.models.user import User

    async def _db_up():
        try:
            async with engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
            return True
        except Exception:
            return False

    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    now = datetime.now(UTC)
    async with SessionLocal() as db:
        user = User(username=f"d_{tag}", full_name="d",
                    password_hash="x", role="admin")
        db.add(user)
        await db.flush()
        olt = Olt(name=f"d_{tag}", host="192.0.2.53", vendor="zte",
                  model="C320", cli_username="x", cli_password_enc=b"x",
                  snmp_community_enc=b"x", owner_id=user.id,
                  pon_port_count=8, cli_port=26000 + int(tag, 16) % 9000)
        db.add(olt)
        await db.flush()
        delegasi = Job(
            job_type="onu_mode", olt_id=olt.id, status="success",
            payload={}, priority=100, finished_at=now,
            result={"ok": True, "delegated": True,
                    "delegated_job_id": 123,
                    "detail": "job tr069_set_params #123 created"})
        db.add(delegasi)
        await db.commit()
        olt_id, user_id = olt.id, user.id
    try:
        async with SessionLocal() as db:
            # Sukses delegasi saja: bukan progres sesi dan bukan
            # bukti sesi lain aktif.
            last = await worker_main._last_progress_at(
                db, olt_id, 999999, worker_main.SESSION_PROGRESS_TYPES)
            assert last is None
            assert await job_repo.exists_cli_job_finished_since(
                db, olt_id, 999999, now - timedelta(minutes=5)) is False
        async with SessionLocal() as db:
            db.add(Job(
                job_type="onu_mode", olt_id=olt_id, status="success",
                payload={}, priority=100,
                finished_at=datetime.now(UTC),
                result={"ok": True, "detail": "applied"}))
            await db.commit()
        async with SessionLocal() as db:
            # Sukses onu_mode yang benar-benar tereksekusi CLI
            # tetap bukti sah.
            last = await worker_main._last_progress_at(
                db, olt_id, 999999, worker_main.SESSION_PROGRESS_TYPES)
            assert last is not None
            assert await job_repo.exists_cli_job_finished_since(
                db, olt_id, 999999, now - timedelta(minutes=5)) is True
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(Job).where(Job.olt_id == olt_id))
            await db.execute(delete(Olt).where(Olt.id == olt_id))
            await db.execute(delete(User).where(User.id == user_id))
            await db.commit()
        await engine.dispose()


# --- C299-6: auto-hapus menghormati tulis yang selesai selama fetch --------


async def test_c299_6_auto_hapus_melewati_tulis_selama_fetch():
    import uuid

    from conftest import purge_test_graph
    from sqlalchemy import text

    from app.core.db import SessionLocal, engine
    from app.core.security import encrypt_secret
    from app.drivers.types import OltInventory, OnuSnapshot
    from app.models.activity_log import ActivityLog
    from app.models.job import Job
    from app.models.olt import Olt, PonPort
    from app.models.onu import Onu
    from app.models.user import User
    from app.services import sync_service

    async def _db_up():
        try:
            async with engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
            return True
        except Exception:
            return False

    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    now = datetime.now(UTC)
    serials = [f"ZTEG{tag[:4].upper()}{i:04d}" for i in range(8)]
    ids = {}
    try:
        async with SessionLocal() as db:
            user = User(username=f"r299c6_{tag}", full_name=tag,
                        password_hash="x", role="admin")
            db.add(user)
            await db.flush()
            olt = Olt(name=f"r299c6_{tag}", host="192.0.2.60",
                      vendor="zte", model="C320", cli_username="x",
                      cli_password_enc=encrypt_secret("x"),
                      snmp_community_enc=encrypt_secret("x"),
                      owner_id=user.id, pon_port_count=16,
                      cli_port=20000 + int(tag, 16) % 40000)
            db.add(olt)
            await db.flush()
            pon = PonPort(olt_id=olt.id, slot=1, port=1)
            db.add(pon)
            await db.flush()
            onus = []
            for i, serial in enumerate(serials, start=1):
                onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=i,
                          serial_number=serial, status="online",
                          config_state="success", last_sync_at=now)
                db.add(onu)
                onus.append(onu)
            await db.flush()
            # ONU 6: resync sukses selesai sesudah fetch dimulai
            # (finished_at masa depan terhadap cap fetch).
            db.add(Job(job_type="resync_onu", olt_id=olt.id,
                       onu_id=onus[5].id, status="success",
                       run_after=now, created_by=user.id,
                       finished_at=now + timedelta(minutes=5)))
            # ONU 7: aksi langsung tercatat sesudah fetch dimulai.
            db.add(ActivityLog(
                action="onu.action.attached-vlans.intent",
                entity_type="onu", entity_id=str(onus[6].id),
                success=True, olt_id=olt.id, onu_id=onus[6].id,
                created_at=now + timedelta(minutes=5)))
            await db.commit()
            ids = {"user": user.id, "olt": olt.id,
                   "job_guard": onus[5].id, "log_guard": onus[6].id,
                   "gone": onus[7].id}

        class FakeDriver:
            async def fetch_inventory(self):
                return OltInventory(
                    onus=[OnuSnapshot(slot=1, port=1, onu_id=i + 1,
                                      serial_number=serials[i],
                                      status="online")
                          for i in range(5)],
                    vlan_ids=[], state_total=5, state_unresolved=0)

        async with SessionLocal() as db:
            olt_row = await db.get(Olt, ids["olt"])
            result = await sync_service._adopt_inventory(
                db, olt_row, FakeDriver(), datetime.now(UTC))
            await db.commit()
        assert result["onus_auto_deleted"] == 1
        assert result["auto_delete_skipped"].get("tulis_selama_fetch") == 2
        async with SessionLocal() as db:
            assert (await db.get(Onu, ids["job_guard"])).deleted_at is None
            assert (await db.get(Onu, ids["log_guard"])).deleted_at is None
            assert (await db.get(Onu, ids["gone"])).deleted_at is not None
    finally:
        if ids:
            await purge_test_graph(olt_ids=[ids["olt"]],
                                   user_ids=[ids["user"]])
        await engine.dispose()


# --- C299-7: jendela zombie menahan job ACS pengubah perangkat --------------


def test_c299_7_sql_klaim_memuat_tahanan_zombie_per_onu():
    from app.repositories.job_repo import _claim_stmts

    aged, _young = _claim_stmts(datetime.now(UTC))
    sql = str(aged.compile(
        compile_kwargs={"literal_binds": True}))
    # Tahanan per ONU: EXISTS zombie berkorelasi onu_id dengan
    # kode bukti zombie; bentuk lama hanya menahan kandidat
    # WRITE_JOB_TYPES lewat predikat sibuk level device.
    assert "JobTimeoutError" in sql
    assert sql.count("onu_id") >= 3
    assert "tr069_set_params" in sql


async def test_c299_7_set_params_ditahan_jendela_zombie():
    import uuid

    from conftest import purge_test_graph
    from sqlalchemy import text

    from app.core.db import SessionLocal, engine
    from app.core.security import encrypt_secret
    from app.models.job import Job
    from app.models.olt import Olt, PonPort
    from app.models.onu import Onu
    from app.models.user import User

    async def _db_up():
        try:
            async with engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
            return True
        except Exception:
            return False

    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    now = datetime.now(UTC)
    ids = {}
    parked = []
    try:
        async with SessionLocal() as db:
            user = User(username=f"r299c7_{tag}", full_name=tag,
                        password_hash="x", role="admin")
            db.add(user)
            await db.flush()
            olt = Olt(name=f"r299c7_{tag}", host="192.0.2.61",
                      vendor="zte", model="C320", cli_username="x",
                      cli_password_enc=encrypt_secret("x"),
                      snmp_community_enc=encrypt_secret("x"),
                      owner_id=user.id, pon_port_count=16,
                      cli_port=20000 + int(tag, 16) % 40000)
            db.add(olt)
            await db.flush()
            pon = PonPort(olt_id=olt.id, slot=1, port=1)
            db.add(pon)
            await db.flush()
            onu_a = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                        serial_number=f"ZTEG{tag[:4].upper()}0001",
                        status="online", config_state="success")
            onu_b = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=2,
                        serial_number=f"ZTEG{tag[:4].upper()}0002",
                        status="online", config_state="success")
            db.add_all([onu_a, onu_b])
            await db.flush()
            zombie = Job(job_type="onu_mode", olt_id=olt.id,
                         onu_id=onu_a.id, status="failed",
                         error_code="JobTimeoutError", run_after=now,
                         created_by=user.id,
                         finished_at=now - timedelta(seconds=10))
            held = Job(job_type="tr069_set_params", olt_id=olt.id,
                       onu_id=onu_a.id, status="pending",
                       payload={"section": "wan_mode", "fields": {}},
                       run_after=now, created_by=user.id)
            free = Job(job_type="tr069_set_params", olt_id=olt.id,
                       onu_id=onu_b.id, status="pending",
                       payload={"section": "wan_mode", "fields": {}},
                       run_after=now, created_by=user.id)
            db.add_all([zombie, held, free])
            await db.commit()
            ids = {"user": user.id, "olt": olt.id, "held": held.id,
                   "free": free.id, "zombie": zombie.id}
        # Parkir pending asing: claim_next global (putaran 300).
        from conftest import park_foreign_pending_jobs, unpark_pending_jobs

        parked = await park_foreign_pending_jobs(
            {ids["held"], ids["free"], ids["zombie"]})
        async with SessionLocal() as db:
            claimed = await job_repo.claim_next(db, "uji-zombie-acs")
            assert claimed is not None and claimed.id == ids["free"]
            await db.rollback()
        async with SessionLocal() as db:
            zombie = await db.get(Job, ids["zombie"])
            zombie.finished_at = datetime.now(UTC) - timedelta(seconds=400)
            await db.commit()
        async with SessionLocal() as db:
            claimed = await job_repo.claim_next(db, "uji-zombie-acs")
            assert claimed is not None and claimed.id == ids["held"]
            await db.rollback()
    finally:
        if ids:
            await purge_test_graph(olt_ids=[ids["olt"]],
                                   user_ids=[ids["user"]])
            await unpark_pending_jobs(parked)
        await engine.dispose()


# --- C299-8: cleanup ACS idempoten dan sapuan pemulihan ----------------------


async def test_c299_8_cleanup_dedup_dan_sapuan():
    import uuid

    from conftest import purge_test_graph
    from sqlalchemy import select, text

    from app.core.db import SessionLocal, engine
    from app.core.security import encrypt_secret
    from app.models.job import Job
    from app.models.olt import Olt, PonPort
    from app.models.onu import Onu
    from app.models.user import User
    from app.services import housekeeping_service, job_service

    async def _db_up():
        try:
            async with engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
            return True
        except Exception:
            return False

    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    now = datetime.now(UTC)
    ids = {}
    try:
        async with SessionLocal() as db:
            user = User(username=f"r299c8_{tag}", full_name=tag,
                        password_hash="x", role="admin")
            db.add(user)
            await db.flush()
            olt = Olt(name=f"r299c8_{tag}", host="192.0.2.62",
                      vendor="zte", model="C320", cli_username="x",
                      cli_password_enc=encrypt_secret("x"),
                      snmp_community_enc=encrypt_secret("x"),
                      owner_id=user.id, pon_port_count=16,
                      cli_port=20000 + int(tag, 16) % 40000)
            db.add(olt)
            await db.flush()
            pon = PonPort(olt_id=olt.id, slot=1, port=1)
            db.add(pon)
            await db.flush()
            onus = []
            for i in range(1, 4):
                onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=i,
                          serial_number=f"ZTEG{tag[:4].upper()}{i:04d}",
                          status="offline", config_state="success",
                          deleted_at=now,
                          genieacs_device_id=f"dev-{tag}-{i}")
                db.add(onu)
                onus.append(onu)
            await db.flush()
            # Device 1: cleanup gagal terminal dua jam lalu.
            db.add(Job(job_type="tr069_delete_device", olt_id=olt.id,
                       status="failed", run_after=now,
                       created_by=user.id,
                       finished_at=now - timedelta(hours=2),
                       payload={"cleanup_device_id": f"dev-{tag}-1",
                                "cleanup_onu_id": onus[0].id}))
            # Device 2: cleanup sukses yang benar-benar menghapus
            # device mengosongkan binding baris asalnya (301 C3),
            # jadi barisnya keluar dari himpunan sapuan. Binding
            # yang masih terisi sesudah cleanup sukses adalah
            # keadaan sukses-skip (device dipakai ONU hidup),
            # yang justru wajib diantre ulang sapuan — keadaan
            # itu dinilai tes 301 C5, bukan di sini.
            onus[1].genieacs_device_id = None
            db.add(Job(job_type="tr069_delete_device", olt_id=olt.id,
                       status="success", run_after=now,
                       created_by=user.id,
                       finished_at=now - timedelta(hours=2),
                       payload={"cleanup_device_id": f"dev-{tag}-2",
                                "cleanup_onu_id": onus[1].id}))
            # Device 3: cleanup gagal terminal lima menit lalu
            # (masih dalam jeda sapuan).
            db.add(Job(job_type="tr069_delete_device", olt_id=olt.id,
                       status="failed", run_after=now,
                       created_by=user.id,
                       finished_at=now - timedelta(minutes=5),
                       payload={"cleanup_device_id": f"dev-{tag}-3",
                                "cleanup_onu_id": onus[2].id}))
            await db.commit()
            ids = {"user": user.id, "olt": olt.id,
                   "onus": [o.id for o in onus]}
        async with SessionLocal() as db:
            queued = await housekeeping_service.sweep_orphan_acs_cleanups(
                db, now)
            assert queued == 1
        async with SessionLocal() as db:
            active = (await db.execute(
                select(Job).where(
                    Job.job_type == "tr069_delete_device",
                    Job.status.in_(("pending", "running")),
                    Job.payload["cleanup_device_id"].astext
                    == f"dev-{tag}-1"))).scalars().all()
            assert len(active) == 1
            # Dedup antar-panggilan: batch kedua untuk device
            # yang sama tidak menggandakan job aktif.
            again = await job_service.enqueue_acs_cleanups(
                db, olt_id=ids["olt"],
                cleanups=[(ids["onus"][0], f"dev-{tag}-1")],
                created_by=ids["user"])
            assert again == []
            await db.commit()
            active = (await db.execute(
                select(Job).where(
                    Job.job_type == "tr069_delete_device",
                    Job.status.in_(("pending", "running")),
                    Job.payload["cleanup_device_id"].astext
                    == f"dev-{tag}-1"))).scalars().all()
            assert len(active) == 1
            # Sapuan kedua: cleanup aktif menahan antre ulang.
            queued = await housekeeping_service.sweep_orphan_acs_cleanups(
                db, now)
            assert queued == 0
    finally:
        if ids:
            await purge_test_graph(olt_ids=[ids["olt"]],
                                   user_ids=[ids["user"]])
        await engine.dispose()
