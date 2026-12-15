"""Putaran 257 — regresi config-options (prioritas induk) + rotasi C/D.

A257-1 (regresi putaran 256, live rusak sebagian):
GET /api/onus/{id}/config-options menjawab 422
"splitters.N.ports: must be an integer" untuk splitter hasil
auto-provision yang capacity-nya NULL (kolom nullable, pasangan
ratio/capacity NULL sah menurut ck_splitters_ratio_capacity).
SplitterOption.ports: int menolak None yang sah itu; frontend
memang bertipe ports: number | null. Perbaikan: ports int | None.
Skema response_model 256 lain diaudit terhadap nullability kolom
dan keluaran service nyata; tes penjaga di bawah mengunci bentuk
sah mereka (note None, IP None, route_failures absen, baris
perhatian ber-customer/admin None).

C257-1: finally _lock_olt_row menjalankan SET LOCAL pengembali
tanpa syarat. Saat percobaan kunci dibatalkan (wait_for enqueue
15 detik putaran 254 C3 / DB stall), transaksi ter-deaktivasi dan
SET LOCAL itu melempar PendingRollbackError yang menimpa
CancelledError aslinya: jalur TimeoutError jadwal (peringatan,
OLT dilewati tick ini) berubah menjadi ERROR traceback
"gagal diantrekan" (jurnal produksi 2026-12-10 03:29, 03:36 WIB).
Perbaikan: pengembali hanya dijalankan selagi transaksi masih
aktif (SET LOCAL mati bersama transaksinya sendiri), dan pada
jalur galat kegagalan pengembali tidak menimpa galat asli.
"""

import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.exc import DBAPIError, PendingRollbackError

from app.core.db import get_db
from app.core.deps import get_current_user
from app.main import app
from app.repositories import olt_repo
from app.routers.onu_actions import (
    ActionsOut,
    ConfigOptionsOut,
    RefreshIpOut,
)
from app.schemas.vpn import VpnSyncOut
from app.services import onu_action_service


@pytest.fixture
async def client():
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport,
                           base_url="http://test") as ac:
        yield ac


@pytest.fixture
def authed():
    async def _fake_db():
        yield SimpleNamespace()

    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
        id=1, role="admin", admin_id=None)
    app.dependency_overrides[get_db] = _fake_db
    yield
    app.dependency_overrides.pop(get_current_user, None)
    app.dependency_overrides.pop(get_db, None)


def _options_payload() -> dict:
    return {
        "vlans": [{"number": 100, "name": "MGMT", "is_management": True,
                        "has_egress": True}],
        "zones": [{"id": 1, "name": "Z1"}],
        "splitters": [
            # Auto-provision odb_: ratio/capacity NULL sah di DB.
            {"id": 10, "name": "WNG-01B0102", "zone_id": None,
             "ports": None},
            {"id": 11, "name": "WNG-01B0103", "zone_id": 1,
             "ports": 16},
        ],
        "sectors": [{"id": 1, "name": "Z1"}],
        "speed_profiles": [
            {"id": 5, "name": "10M", "direction": "download",
             "speed_kbps": 10240, "pushed": False},
        ],
        "onu_types": [{"id": 3, "name": "ALL-ONT"}],
        "wan_modes": ["webpage", "dhcp", "static", "pppoe"],
    }


async def test_config_options_splitter_capacity_none_is_200(
        client, authed, monkeypatch):
    async def _options(db, onu_id, user):
        return _options_payload()

    monkeypatch.setattr(onu_action_service, "config_options", _options)
    r = await client.get("/api/onus/764/config-options")
    assert r.status_code == 200, r.text
    splitters = r.json()["splitters"]
    assert splitters[0]["ports"] is None
    assert splitters[1]["ports"] == 16


def test_config_options_model_accepts_null_capacity():
    out = ConfigOptionsOut.model_validate(_options_payload())
    assert out.splitters[0].ports is None
    assert out.splitters[1].ports == 16
    # Penjaga bentuk sah lain: direction enum DB terbaca string,
    # pushed bool dari device_profile_id kosong.
    assert out.speed_profiles[0].direction == "download"
    assert out.speed_profiles[0].pushed is False


def test_round256_schemas_accept_real_nullable_outputs():
    # ActionsOut: note boleh None (kind tanpa catatan).
    actions = ActionsOut.model_validate({"actions": [
        {"kind": "reboot", "supported": True, "writes_device": True,
         "note": None}]})
    assert actions.actions[0].note is None
    # RefreshIpOut: kedua IP belum terbaca = None sah.
    refresh = RefreshIpOut.model_validate(
        {"ip_address": None, "wan_ip_address": None})
    assert refresh.ip_address is None and refresh.wan_ip_address is None
    # VpnSyncOut jalur log tak terbaca: route_failures absen.
    sync = VpnSyncOut.model_validate(
        {"total": 2, "connected": 1, "disconnected": 1,
         "status_log_readable": False})
    assert sync.route_failures is None


# --- C257-1: _lock_olt_row finally tidak menimpa galat asli ---


class _Orig(Exception):
    def __init__(self, sqlstate):
        super().__init__(sqlstate)
        self.sqlstate = sqlstate


class _FakeLockDb:
    """Sesi palsu jalur _lock_olt_row: scalar berperilaku per mode,
    execute pengembali ('0') melempar PendingRollbackError bila
    transaksi ter-deaktivasi, meniru sesi SQLAlchemy nyata."""

    def __init__(self, mode: str):
        self.mode = mode
        self.statements: list[str] = []
        self.scalar_calls = 0
        self.row = SimpleNamespace(id=7, deleted_at=None, is_active=True)
        self.sync_session = SimpleNamespace(
            is_active=mode != "cancelled")

    async def execute(self, stmt):
        text = str(stmt)
        self.statements.append(text)
        if "'0'" in text and self.mode == "cancelled":
            raise PendingRollbackError(
                "Can't reconnect until invalid transaction is rolled back")
        return SimpleNamespace()

    @asynccontextmanager
    async def begin_nested(self):
        yield

    async def scalar(self, stmt):
        self.scalar_calls += 1
        if self.mode == "cancelled":
            raise asyncio.CancelledError()
        if self.mode == "busy" and self.scalar_calls <= 4:
            raise DBAPIError("x", {}, _Orig("55P03"))
        if self.mode == "db_error":
            raise DBAPIError("x", {}, _Orig("08006"))
        return self.row


async def test_lock_olt_row_cancellation_not_masked_by_reset():
    db = _FakeLockDb("cancelled")
    with pytest.raises(asyncio.CancelledError):
        await olt_repo._lock_olt_row(db, 7, timeout_ms=1000)


async def test_lock_olt_row_success_resets_lock_timeout():
    db = _FakeLockDb("ok")
    row, held = await olt_repo._lock_olt_row(db, 7, timeout_ms=1000)
    assert row is db.row and held is True
    assert any("'0'" in s for s in db.statements)


async def test_lock_olt_row_db_error_propagates_and_resets():
    db = _FakeLockDb("db_error")
    with pytest.raises(DBAPIError):
        await olt_repo._lock_olt_row(db, 7, timeout_ms=1000)
    assert any("'0'" in s for s in db.statements)


async def test_lock_olt_row_busy_falls_back_unlocked(monkeypatch):
    async def _no_sleep(_seconds):
        return None

    monkeypatch.setattr(asyncio, "sleep", _no_sleep)
    db = _FakeLockDb("busy")
    row, held = await olt_repo._lock_olt_row(db, 7, timeout_ms=1000)
    assert row is db.row and held is False
    assert any("'0'" in s for s in db.statements)


# --- D257: integrasi perangkat ---

from contextlib import asynccontextmanager as _acm

from app.drivers.errors import CommandValidationError
from app.drivers.zte_c300 import ZteC300Driver
from app.drivers.zte_c320 import (
    AuthorizeRequest,
    ZteC320Driver,
    _parse_pon_oper_states,
    _parse_port_status,
)


class _FakeCli:
    """CLI palsu jalur prompt: keluaran per perintah dari peta."""

    def __init__(self, outputs: dict[str, str]):
        self.outputs = outputs
        self.sent: list[str] = []

    async def send_command_prompt(self, command: str) -> str:
        self.sent.append(command)
        return self.outputs.get(command, "OLT(config)#")

    async def send_command(self, command: str) -> str:
        self.sent.append(command)
        return self.outputs.get(command, "OLT#")

    async def show(self, command: str, read_timeout: float = 60,
                   expect_string: str | None = None) -> str:
        self.sent.append(command)
        return self.outputs.get(command, "OLT#")


def _driver(cls=ZteC320Driver):
    return cls(host="192.0.2.1", cli_username="u", cli_password="p",
               cli_protocol="ssh", cli_port=22, snmp_community="c",
               snmp_port=161)


# D257-1: prompt konfirmasi pada keluaran exit penutup _send_config
# dijawab "n" seperti jalur per-perintah dan _run_write, bukan
# diklaim "cancelled" tanpa pembatalan terkirim.


async def test_send_config_exit_confirmation_sends_n():
    cli = _FakeCli({
        "configure terminal": "OLT(config)#",
        "tcont 1 profile P": "OLT(config)#",
        "exit": "Are you sure to exit? (y/n)",
    })
    result = await _driver()._send_config(
        cli, ["tcont 1 profile P"], persist=True)
    assert result.success is False
    assert "n" in cli.sent
    assert "write" not in cli.sent


async def test_send_config_exit_normal_no_n():
    cli = _FakeCli({
        "configure terminal": "OLT(config)#",
        "tcont 1 profile P": "OLT(config)#",
        "exit": "OLT#",
        "write": "Writing configuration into flash....[OK]\nOLT#",
    })
    result = await _driver()._send_config(
        cli, ["tcont 1 profile P"], persist=True)
    assert result.success is True
    assert "n" not in cli.sent


# D257-3: authorize memakai batas slot model (C300 MAX_SLOT=32)
# sebelum sesi CLI dibuka, bukan batas keluarga 64 builder.


async def test_authorize_mengirim_templat_penuh_bila_mgmt_terisi():
    # Templat penuh 2026-12-11: authorize dengan VLAN/profil
    # manajemen mengirim blok tcont 2 + pon-onu-mng sesudah
    # blok penerapan, supaya replace modem ikut lengkap.
    cli = _FakeCli({
        "write": "Writing configuration into flash....[OK]\nOLT#",
        "show running-config interface gpon-onu_1/2/3:20": (
            "interface gpon-onu_1/2/3:20\n"
            "  name Ibu Wening Pangesti\n!\nend\nOLT#"),
    })

    @_acm
    async def _open():
        yield cli

    driver = _driver()
    driver._open_cli = _open
    req = AuthorizeRequest(
        slot=2, port=3, onu_id=20, onu_type="ALL-ONT",
        serial_number="FHTTC19C540B", auth_type="sn",
        name="Ibu Wening Pangesti",
        upload_profile="SMARTOLT-HFA_Lite-UP",
        download_profile="SMARTOLT-HFA_Lite-DOWN", vlan_id=15,
        mgmt_vlan=100, mgmt_profile="SMARTOLT-VOIPMNG-10M",
        tr069_acs_url="http://10.198.198.1:7547",
        tr069_username="admin1", tr069_password="admin1")
    result = await driver.authorize(req)
    assert result.success, result.message
    assert "tcont 2 profile SMARTOLT-VOIPMNG-10M" in cli.sent
    assert "service-port 2 vport 2 user-vlan 100 vlan 100" in cli.sent
    assert "tr069-mgmt 1 state unlock" in cli.sent
    assert ("security-mgmt 998 state enable mode forward "
            "ingress-type lan protocol web https") in cli.sent


async def test_authorize_c300_slot_beyond_model_rejected_before_cli():
    driver = _driver(ZteC300Driver)
    opened = False

    @_acm
    async def _open():
        nonlocal opened
        opened = True
        yield _FakeCli({})

    driver._open_cli = _open
    req = AuthorizeRequest(slot=40, port=1, onu_id=11,
                           onu_type="ALL-ONT",
                           serial_number="ZTEGC0000046", auth_type="sn")
    with pytest.raises(CommandValidationError):
        await driver.authorize(req)
    assert opened is False


async def test_authorize_c320_slot_40_still_reaches_cli():
    driver = _driver(ZteC320Driver)
    cli = _FakeCli({
        "configure terminal": "OLT(config)#",
        "exit": "OLT#",
        "write": "Writing configuration into flash....[OK]\nOLT#",
    })

    @_acm
    async def _open():
        yield cli

    driver._open_cli = _open
    req = AuthorizeRequest(slot=40, port=1, onu_id=11,
                           onu_type="ALL-ONT",
                           serial_number="ZTEGC0000046", auth_type="sn")
    result = await driver.authorize(req)
    assert result.success is True


# D257-4: _parse_port_status menolak baris ber-link di luar
# kontrak up/down (kolom bergeser), bukan menampilkannya.


def test_port_status_garbage_link_skipped():
    out = (
        "gei_1/5/1 optical 1 enable auto full disable activate xyz\n"
        "gei_1/5/2 optical 1 enable auto full disable activate up\n"
        "gei_1/5/3 optical 1 enable auto full disable activate down\n"
    )
    rows = _parse_port_status(out)
    assert [(r.name, r.link) for r in rows] == [
        ("gei_1/5/2", "up"), ("gei_1/5/3", "down")]


# D257-5: bentuk enum kata(angka) yang bertentangan (up(2))
# adalah nilai korup: PON itu tidak diketahui, bukan down
# dari angkanya saja.


def test_pon_states_contradictory_enum_word_skipped():
    name_rows = [("1.3.6.1.2.1.31.1.1.1.1.268501248", "gpon-olt_1/1/1"),
                 ("1.3.6.1.2.1.31.1.1.1.1.268501504", "gpon-olt_1/1/2"),
                 ("1.3.6.1.2.1.31.1.1.1.1.268501760", "gpon-olt_1/1/3")]
    status_rows = [("1.3.6.1.2.1.2.2.1.8.268501248", "up(2)"),
                   ("1.3.6.1.2.1.2.2.1.8.268501504", "up(1)"),
                   ("1.3.6.1.2.1.2.2.1.8.268501760", "down(2)")]
    states = _parse_pon_oper_states(name_rows, status_rows)
    # Kata/angka bertentangan = tidak terbaca (303 D6):
    # penanda None, bukan keadaan dari angkanya saja.
    assert states == {(1, 1): None, (1, 2): "up", (1, 3): "down"}


# D257-2: SSID ber-spasi (di luar token WORD help perangkat)
# hanya sukses bila baca-ulang stanza membuktikan SSID utuh
# terpasang; terpotong kata pertama adalah gagal jujur, bukan
# sukses palsu yang menulis SSID utuh ke port_configs.

_IFACE_CFG = """interface gpon-onu_1/4/1:11
  name TEST
!
"""

_WIFI_COMMANDS = [
    "pon-onu-mng gpon-onu_1/4/1:11",
    "interface wifi wifi_0/1 state unlock",
    "ssid ctrl wifi_0/1 name Nexfiber Test",
    "ssid auth wpa wifi_0/1 wpa2-psk encrypt aes key rahasia123",
    "exit",
]


def _mng_cfg(ssid_line: str) -> str:
    return f"""pon-onu-mng gpon-onu_1/4/1:11
  {ssid_line}
!
"""


async def _run_wifi(ssid_line: str):
    driver = _driver()
    cli = _FakeCli({
        "configure terminal": "OLT(config)#",
        "exit": "OLT#",
        "write": "Writing configuration into flash....[OK]\nOLT#",
        "show running-config interface gpon-onu_1/4/1:11": _IFACE_CFG,
        "show onu running config gpon-onu_1/4/1:11": _mng_cfg(ssid_line),
    })

    @_acm
    async def _open():
        yield cli

    driver._open_cli = _open
    return await driver.run_onu_commands(list(_WIFI_COMMANDS)), cli


async def test_space_ssid_truncated_by_device_fails():
    result, _cli = await _run_wifi("ssid ctrl wifi_0/1 name Nexfiber")
    assert result.success is False
    assert "verification" in (result.message or "")


async def test_space_ssid_installed_whole_succeeds():
    result, cli = await _run_wifi(
        "ssid ctrl wifi_0/1 name Nexfiber Test")
    assert result.success is True
    assert "show onu running config gpon-onu_1/4/1:11" in cli.sent


async def test_single_word_ssid_skips_verification_read():
    driver = _driver()
    cli = _FakeCli({
        "configure terminal": "OLT(config)#",
        "exit": "OLT#",
        "write": "Writing configuration into flash....[OK]\nOLT#",
    })

    @_acm
    async def _open():
        yield cli

    driver._open_cli = _open
    commands = [c.replace("Nexfiber Test", "NexfiberTest")
                for c in _WIFI_COMMANDS]
    result = await driver.run_onu_commands(commands)
    assert result.success is True
    assert not any(c.startswith("show ") for c in cli.sent)


T0 = datetime(2026, 12, 10, 4, 0, tzinfo=UTC)


# ================================================================ C257-1
# Jendela zombie 180 detik lebih pendek dari thread write 270 detik.

def test_c257_1_jendela_zombie_menutup_thread_write():
    from app.drivers.transport.ssh import DISCONNECT_TIMEOUT_S
    from app.drivers.zte_c320 import WRITE_READ_TIMEOUT_S
    from app.repositories import job_repo

    # Thread perintah write hidup sampai read_timeout+30 sejak
    # perintah dimulai; kegagalan dicatat sesudah disconnect
    # berbatas DISCONNECT_TIMEOUT_S. Jendela klaim/retry wajib
    # menutup seluruh umur thread itu.
    needed = timedelta(
        seconds=WRITE_READ_TIMEOUT_S + 30 + DISCONNECT_TIMEOUT_S)
    assert job_repo.TIMEOUT_THREAD_WINDOW >= needed


# ================================================================ C257-5
# Sentinel token tidak dinormalkan di _fail/_fail_fallback.

class _FailDb:
    def __init__(self, job):
        self.job = job

    async def rollback(self):
        return None

    async def get(self, _model, _id, populate_existing=False):
        return self.job


def _running_job_ns():
    return SimpleNamespace(
        id=9, status="running", started_at=T0,
        job_type="sync_onu_status", olt_id=1, attempts=1,
        max_attempts=3, handler_started_at=None,
        first_claimed_at=T0, created_at=T0)


@pytest.mark.asyncio
async def test_c257_5_fail_sentinel_mencatat_kegagalan(monkeypatch):
    from app.worker import main as worker

    job = _running_job_ns()
    marked = {}

    async def fake_outcome(_db, _job, _exc):
        return "pesan"

    async def fake_mark_failed(_db, _job, message, code=None,
                               started_at=None, **_kw):
        marked.update(message=message, started_at=started_at)
        return True

    monkeypatch.setattr(worker, "_apply_failure_outcome", fake_outcome)
    monkeypatch.setattr(worker.job_repo, "mark_failed", fake_mark_failed)
    await worker._fail(_FailDb(job), 9, RuntimeError("boom"),
                       worker._TOKEN_UNSET)
    assert marked.get("started_at") == T0


@pytest.mark.asyncio
async def test_c257_5_fail_token_nyata_tidak_cocok_tetap_dibuang(monkeypatch):
    from app.worker import main as worker

    job = _running_job_ns()
    calls = []

    async def fake_outcome(_db, _job, _exc):
        return "pesan"

    async def fake_mark_failed(*_a, **_kw):
        calls.append(1)
        return True

    monkeypatch.setattr(worker, "_apply_failure_outcome", fake_outcome)
    monkeypatch.setattr(worker.job_repo, "mark_failed", fake_mark_failed)
    await worker._fail(_FailDb(job), 9, RuntimeError("boom"),
                       T0 + timedelta(minutes=5))
    assert calls == []


@pytest.mark.asyncio
async def test_c257_5_fail_fallback_sentinel_mencatat(monkeypatch):
    from app.worker import main as worker

    job = _running_job_ns()
    marked = {}

    class _Session:
        async def __aenter__(self):
            return _FailDb(job)

        async def __aexit__(self, *_exc):
            return False

    async def fake_outcome(_db, _job, _exc):
        return "pesan"

    async def fake_mark_failed(_db, _job, message, code=None,
                               started_at=None, **_kw):
        marked.update(started_at=started_at)
        return True

    monkeypatch.setattr(worker, "SessionLocal", lambda: _Session())
    monkeypatch.setattr(worker, "_apply_failure_outcome", fake_outcome)
    monkeypatch.setattr(worker.job_repo, "mark_failed", fake_mark_failed)
    await worker._fail_fallback(9, RuntimeError("boom"),
                                worker._TOKEN_UNSET)
    assert marked.get("started_at") == T0


# ================================================================ C257-6
# Klaim tidak membersihkan error_message/error_code percobaan lama.

class _ClaimResult:
    def __init__(self, job=None):
        self._job = job
        self.rowcount = 0

    def all(self):
        return []

    def scalar_one_or_none(self):
        return self._job


class _ClaimDb:
    def __init__(self, job):
        self.job = job

    async def execute(self, stmt):
        if str(stmt).lstrip().upper().startswith("SELECT"):
            return _ClaimResult(self.job)
        return _ClaimResult()

    async def flush(self):
        return None


@pytest.mark.asyncio
async def test_c257_6_klaim_membersihkan_error_lama():
    from app.repositories import job_repo

    job = SimpleNamespace(
        id=9, status="pending", attempts=1, max_attempts=3,
        job_type="sync_onu_status", olt_id=1, onu_id=None,
        error_message="kegagalan percobaan pertama",
        error_code="RuntimeError", first_claimed_at=T0,
        started_at=None, handler_started_at=T0,
        locked_at=None, locked_by=None, run_after=T0)
    claimed = await job_repo.claim_next(_ClaimDb(job), "worker-1")
    assert claimed is job
    assert job.status == "running" and job.attempts == 2
    assert job.error_message is None
    assert job.error_code is None


# ================================================================ C257-3
# Penundaan berkala di belakang tulis tanpa jalan keluar kelaparan.

def _periodic_job_ns():
    return SimpleNamespace(
        id=5, job_type="sync_onu_status", olt_id=1,
        created_at=T0, first_claimed_at=T0)


async def _defer_setup(monkeypatch, last_success):
    from app.worker import main as worker

    captured = {}

    async def fake_write_id(_db, _olt_id, _types, _job_id, **_kw):
        return 77

    async def fake_progress(_db, _olt_id, _job_id, _types, **_kw):
        return last_success

    async def fake_attempt(*_a, **_kw):
        # Gerbang percobaan escape (putaran 263 C4): fake ini
        # menilai escape tanpa percobaan segar.
        return None

    async def fake_requeue(_db, _job, delay, _reason, started_at=None):
        captured["delay"] = delay
        return True

    async def fake_fail(*_a, **_kw):
        captured["failed"] = True

    monkeypatch.setattr(worker.job_repo, "active_write_job_id",
                        fake_write_id)
    monkeypatch.setattr(worker, "_last_progress_at", fake_progress)
    monkeypatch.setattr(worker, "_last_attempt_at", fake_attempt)
    monkeypatch.setattr(worker.job_repo, "requeue_unpenalized",
                        fake_requeue)
    monkeypatch.setattr(worker, "_fail", fake_fail)
    return worker, captured


@pytest.mark.asyncio
async def test_c257_3_berkala_kelaparan_berjalan_sekali(monkeypatch):
    now = datetime.now(UTC)
    worker, captured = await _defer_setup(
        monkeypatch, now - timedelta(minutes=31))
    job = _periodic_job_ns()
    job.created_at = now - timedelta(minutes=40)
    job.first_claimed_at = now - timedelta(minutes=40)
    deferred = await worker._defer_periodic_behind_write(
        object(), job, 1, 5, T0,
        created_at=job.created_at,
        first_claimed_at=job.first_claimed_at, host="192.0.2.1")
    assert deferred is False
    assert "delay" not in captured and "failed" not in captured


@pytest.mark.asyncio
async def test_c257_3_berkala_segara_tetap_ditunda_jeda_panjang(monkeypatch):
    now = datetime.now(UTC)
    worker, captured = await _defer_setup(
        monkeypatch, now - timedelta(minutes=5))
    job = _periodic_job_ns()
    deferred = await worker._defer_periodic_behind_write(
        object(), job, 1, 5, T0,
        created_at=now - timedelta(minutes=6),
        first_claimed_at=now - timedelta(minutes=6), host="192.0.2.1")
    assert deferred is True
    assert captured["delay"] >= timedelta(seconds=30)


# ================================================================ C257-4
# Job massal satu prioritas dengan aksi satuan operator.

def test_c257_4_prioritas_bulk_di_bawah_satuan():
    import inspect

    from app.services import job_service

    default = inspect.signature(
        job_service.enqueue_many_onu).parameters["priority"].default
    assert default == 120


# ================================================================ C257-2
# Commit fase handler sinkron tidak ter-fencing token klaim.

class _PhaseDb:
    def __init__(self, job_row):
        self.job_row = job_row
        self.stmts = []

    async def execute(self, stmt):
        self.stmts.append(stmt)
        return _ClaimResult(self.job_row)


def _phase_setup(monkeypatch, job_row):
    from app.repositories import olt_repo

    async def fake_lock_olt(_db, _olt_id, **_kw):
        return SimpleNamespace(id=1, deleted_at=None, is_active=True)

    monkeypatch.setattr(olt_repo, "lock_olt", fake_lock_olt)
    return olt_repo, _PhaseDb(job_row)


@pytest.mark.asyncio
async def test_c257_2_fase_dengan_klaim_utuh_lolos(monkeypatch):
    row = SimpleNamespace(id=9, status="running", started_at=T0)
    olt_repo, db = _phase_setup(monkeypatch, row)
    locked = await olt_repo.lock_olt_for_write_phase(
        db, 1, claim=(9, T0))
    assert locked.id == 1
    # Baris job dikunci untuk fencing + sentuhan locked_at
    # dalam transaksi gerbang (putaran 260 C6).
    assert len(db.stmts) == 2


@pytest.mark.asyncio
async def test_c257_2_fase_klaim_berpindah_berhenti(monkeypatch):
    from app.core.exceptions import OltDeletedDuringJob

    row = SimpleNamespace(id=9, status="running",
                          started_at=T0 + timedelta(minutes=6))
    olt_repo, db = _phase_setup(monkeypatch, row)
    with pytest.raises(OltDeletedDuringJob):
        await olt_repo.lock_olt_for_write_phase(db, 1, claim=(9, T0))


@pytest.mark.asyncio
async def test_c257_2_fase_tanpa_klaim_tidak_query_job(monkeypatch):
    olt_repo, db = _phase_setup(monkeypatch, None)
    locked = await olt_repo.lock_olt_for_write_phase(db, 1)
    assert locked.id == 1
    assert db.stmts == []


@pytest.mark.asyncio
async def test_c257_2_handler_meneruskan_klaim(monkeypatch):
    from app.worker import handlers

    captured = {}

    async def fake_sync(_db, _olt, _driver, **kw):
        captured.update(kw)
        return {}

    monkeypatch.setattr(handlers.sync_service, "sync_onu_status",
                        fake_sync)
    job = SimpleNamespace(id=9, started_at=T0)
    await handlers.sync_onu_status(None, job, None, None)
    assert captured.get("claim") == (9, T0)
