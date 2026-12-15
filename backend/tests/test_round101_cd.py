"""Putaran 101 (rotasi C job/worker + D integrasi device).

C1: penanda ONU on stale-release diturunkan dari RETURNING UPDATE
yang benar-benar bertransisi, not SELECT pendahuluan — heartbeat
yang mendarat di antara SELECT dan UPDATE is not lagi membuat baris
ONU ditandai failed/belum terverifikasi padahal jobnya hidup.

C2: pemimpin scheduler memverifikasi kunci advisory-nya berkala dan
turun bila kunci lepas (koneksi mati/restart DB), not terus
memimpin bersama penantang yang mengambil kunci bebas itu.

C3: stream SSE membaca jendela overlap penuh sejak tick pertama dan
menandai history lama yang sudah terlihat tanpa meng-yield-nya;
commit yang menyeberangi pembukaan stream (updated_at cap
transaksi lebih tua dari waktu mulai) tetap terkirim.

C4: scrub kredensial ikut membersihkan baris terminal
ber-finished_at NULL lewat cabang updated_at (cabang yang sama
dengan purge_jobs), not membiarkannya sampai purge 180 hari.

C5: payload sync_olt_metrics dibaca ketat (objek + full boolean
sungguhan) dan tipe job tanpa handler gagal deterministik
berpesan jelas, not KeyError generik.

D1: jalur upsert tanpa selisih tetap menjalankan write: kecocokan
running-config dari percobaan sebelumnya yang write-nya gagal
transient is not lagi mengaku sukses tanpa persist ke startup.

D2: kegagalan transport di tengah _send_config menjadi
DriverResult transient berjejak perintah yang sudah terkirim
(not pengecualian yang membuang jejak audit); penolakan sesi
tetap merambat sebagai signal tunda.

D3: baseinfo inventaris membaca PON yang only muncul di state
bila daftar PON SNMP parsial, dibatasi anggaran yang sama.

D4: penandaan absent is not menghukum ONU yang serialnya dilaporkan
sampel on posisi lain di siklus yang sama (pindah posisi).

D5: parser flow/vlan-filter multi-pri ter-resolve ke VLAN pri 0
(entri bawaan pembawa ip-host/WAN); konflik se-pri tetap ambigu.

D6: laporan status ONU dengan detail-info %Error gagal jujur
seperti fetch_onu_detail, not laporan N/A yang sukses.
"""

import asyncio
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, text, update

from app.core.db import SessionLocal, engine, scheduler_leadership_session
from app.core.exceptions import DriverError, SessionRefusedError, ValidationAppError
from app.drivers import onu_report
from app.drivers.types import OnuStatusSample, PonPortInfo
from app.drivers.zte_c320 import ZteC320Driver, _parse_onu_state
from app.models.job import Job
from app.models.olt import Olt
from app.models.user import User
from app.repositories import job_repo
from app.services import housekeeping_service as hk
from app.services import job_service, sync_service
from app.worker import handlers
from app.worker import main as worker

FIXTURES = Path(__file__).parent / "fixtures" / "cli"


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


def _driver() -> ZteC320Driver:
    return ZteC320Driver(
        host="192.0.2.1", cli_username="u", cli_password="p",
        cli_protocol="telnet", cli_port=23, snmp_community="c",
        snmp_port=161)


# ------------------------------------------------------------------- C1

class _StaleResult:
    def __init__(self, rows, rowcount=0):
        self._rows = rows
        self.rowcount = rowcount

    def all(self):
        return self._rows


class _StaleDb:
    """Sesi palsu stale-release: UPDATE exhausted menjawab RETURNING
    sesuai baris yang benar-benar bertransisi."""

    def __init__(self, transitioned):
        self.transitioned = transitioned
        self.statements: list[str] = []

    async def execute(self, stmt):
        sql = str(stmt.compile(dialect=__import__("sqlalchemy.dialects.postgresql", fromlist=["dialect"]).dialect(), compile_kwargs={"literal_binds": True}))
        self.statements.append(sql)
        if "RETURNING" in sql:
            return _StaleResult(self.transitioned,
                                rowcount=len(self.transitioned))
        return _StaleResult([], rowcount=0)

    async def commit(self):
        pass


async def test_stale_release_penanda_dari_returning():
    row = SimpleNamespace(id=5, onu_id=42, job_type="authorize_onu",
                          olt_id=1, created_by=None)
    db = _StaleDb([row])
    released = await job_repo.release_stale_locks(db, timedelta(minutes=5))
    assert released == 1
    onu_updates = [s for s in db.statements if "UPDATE onus" in s]
    assert len(onu_updates) == 1
    assert "42" in onu_updates[0]


async def test_stale_release_job_pulih_tidak_menandai_onu():
    """Heartbeat mendarat sebelum UPDATE: RETURNING kosong, jadi
    is not ada penanda ONU sama sekali (balapan SELECT lama)."""
    db = _StaleDb([])
    released = await job_repo.release_stale_locks(db, timedelta(minutes=5))
    assert released == 0
    assert not any("UPDATE onus" in s for s in db.statements)


# ------------------------------------------------------------------- C2

async def test_pemimpin_scheduler_turun_saat_kunci_lepas(monkeypatch):
    stop = asyncio.Event()
    entries: list[int] = []
    shutdowns: list[bool] = []

    class _Sched:
        def shutdown(self, wait=False):
            shutdowns.append(wait)

    @asynccontextmanager
    async def fake_session():
        entries.append(1)
        if len(entries) == 1:
            calls = {"n": 0}

            async def verify():
                calls["n"] += 1
                return calls["n"] < 2  # verifikasi kedua: kunci lepas

            yield True, verify
        else:
            stop.set()

            async def verify2():
                return False

            yield False, verify2

    monkeypatch.setattr(worker, "scheduler_leadership_session", fake_session)
    monkeypatch.setattr(worker, "start_scheduler", lambda _a: _Sched())
    monkeypatch.setattr(worker, "LEADERSHIP_REVALIDATE_S", 0.01)
    await asyncio.wait_for(worker._run_scheduler_as_leader(stop, None), 10)
    # Scheduler dimatikan saat turun, lalu kepemimpinan
    # dipertandingkan ulang (entri sesi kedua).
    assert shutdowns == [False]
    assert len(entries) == 2


@pytest.mark.asyncio
async def test_verify_kepemimpinan_scheduler_db():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    async with scheduler_leadership_session() as (got, verify):
        assert got is True
        assert await verify() is True
        async with scheduler_leadership_session() as (got2, verify2):
            assert got2 is False
            assert await verify2() is False


# ------------------------------------------------------------------- C3

def _job(job_id: int, updated_at: datetime) -> Job:
    return Job(id=job_id, job_type="sync_olt_metrics", status="success",
               priority=0, payload={}, result={"ok": True}, olt_id=1,
               onu_id=None, created_by=None, attempts=1, max_attempts=3,
               created_at=updated_at, started_at=updated_at,
               finished_at=updated_at, duration_ms=5, error_message=None,
               error_code=None, updated_at=updated_at)


async def test_stream_commit_penyeberang_tetap_terkirim(monkeypatch):
    base = datetime.now(UTC)
    old_key = (1, base - timedelta(minutes=10))
    recent_key = (2, base)
    straddle_key = (3, base - timedelta(minutes=10))
    tick = {"n": 0}

    async def fake_keys(since, scope):
        tick["n"] += 1
        if tick["n"] == 1:
            return [old_key, recent_key]
        # Commit penyeberang: transaksinya mulai sebelum stream
        # dibuka (updated_at lama) tetapi baru terlihat sekarang.
        return [old_key, recent_key, straddle_key]

    async def fake_fetch(ids, scope):
        known = {1: old_key[1], 2: recent_key[1], 3: straddle_key[1]}
        return [_job(i, known[i]) for i in ids]

    monkeypatch.setattr(job_service, "_changed_keys", fake_keys)
    monkeypatch.setattr(job_service, "_fetch_jobs", fake_fetch)
    monkeypatch.setattr(job_service, "_fetch_seed_rows", fake_fetch)
    monkeypatch.setattr(job_service, "STREAM_INTERVAL_S", 0.01)
    job_service._shutdown_requested.clear()
    stream = job_service.stream_job_events(scope=None)
    try:
        frames = [await stream.__anext__() for _ in range(3)]
    finally:
        await stream.aclose()
    # Kontrak putaran 304 A1: riwayat terminal dalam jendela
    # overlap diputar ulang sekali pada tick pertama (job 1),
    # perubahan segar (2) dan commit penyeberang (3) terkirim,
    # dan tidak ada yang terkirim dua kali.
    assert '"id":1' in frames[0]
    assert '"id":2' in frames[1]
    assert '"id":3' in frames[2]


# ------------------------------------------------------------------- C4

@pytest.mark.asyncio
async def test_scrub_baris_terminal_tanpa_finished_at():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    old = datetime.now(UTC) - timedelta(hours=2)
    async with SessionLocal() as db:
        user = User(username=f"r101_{tag}", full_name=tag,
                    password_hash="x", role="admin")
        db.add(user)
        await db.flush()
        olt = Olt(name=f"r101_{tag}", host="192.0.2.31", vendor="zte",
                  model="C320", cli_username="x", cli_password_enc=b"x",
                  snmp_community_enc=b"x", owner_id=user.id,
                  pon_port_count=16,
                  cli_port=20000 + int(tag, 16) % 40000)
        db.add(olt)
        await db.flush()
        job = Job(job_type="tr069_set_params", olt_id=olt.id,
                  status="success", run_after=old, finished_at=None,
                  payload={"pppoe_password": "rahasia123", "vlan_id": 100})
        db.add(job)
        await db.commit()
        ids = {"user": user.id, "olt": olt.id, "job": job.id}
        await db.execute(update(Job).where(Job.id == job.id)
                         .values(updated_at=old))
        await db.commit()
    try:
        async with SessionLocal() as db:
            scrubbed = await hk.scrub_sensitive_job_results(db)
        assert scrubbed >= 1
        async with SessionLocal() as db:
            job = await db.get(Job, ids["job"])
            assert job.payload["pppoe_password"] is None
            assert job.payload["sensitive_scrubbed"] is True
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(Job).where(Job.id == ids["job"]))
            await db.execute(delete(Olt).where(Olt.id == ids["olt"]))
            await db.execute(delete(User).where(User.id == ids["user"]))
            await db.commit()


# ------------------------------------------------------------------- C5

async def test_sync_olt_metrics_full_harus_boolean(monkeypatch):
    captured = {}

    async def fake_sync(db, olt, driver, full=False, claim=None):
        captured["full"] = full
        return {}

    monkeypatch.setattr(handlers.sync_service, "sync_olt_metrics", fake_sync)
    olt = SimpleNamespace(last_full_inventory_at=datetime.now(UTC))
    job = SimpleNamespace(payload={"full": "false"})
    await handlers.sync_olt_metrics(None, job, olt, None)
    assert captured["full"] is False
    job = SimpleNamespace(payload={"full": True})
    await handlers.sync_olt_metrics(None, job, olt, None)
    assert captured["full"] is True
    job = SimpleNamespace(payload=["bukan", "objek"])
    with pytest.raises(ValidationAppError):
        await handlers.sync_olt_metrics(None, job, olt, None)


async def test_execute_tipe_job_tanpa_handler():
    job = SimpleNamespace(id=9, job_type="tipe_sudah_dicabut")
    with pytest.raises(ValidationAppError, match="has no worker handler"):
        await worker._execute(None, job, SimpleNamespace())


# ------------------------------------------------------------------- D1

class _WriteCli:
    """CLI palsu jalur tanpa selisih: only write yang dikirim."""

    def __init__(self, write_out="Writing configuration into flash....[OK]"):
        self.sent: list[str] = []
        self.write_out = write_out

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False

    async def send_command(self, cmd):
        self.sent.append(cmd)
        if cmd == "write":
            return self.write_out
        return ""


async def test_upsert_tanpa_selisih_tetap_write(monkeypatch):
    driver = _driver()
    cli = _WriteCli()
    driver._open_cli = lambda: cli  # noqa: SLF001 - test seam

    async def fake_read_state(_cli, _iface):
        return "RUNNING"

    monkeypatch.setattr(driver, "_read_onu_state", fake_read_state)
    monkeypatch.setattr(
        "app.drivers.zte_c320.parse_onu_running_state",
        lambda _running, expected=None: ({}, {}))
    monkeypatch.setattr(
        "app.drivers.zte_onu_actions.build_mgmt_ip_host_upsert",
        lambda *a, **k: [])
    result = await driver.set_mgmt_ip_host(1, 1, 1, mode="inactive")
    assert result.success
    assert cli.sent == ["write"]
    assert result.raw_command == "write"


async def test_upsert_tanpa_selisih_write_gagal_transient(monkeypatch):
    driver = _driver()
    cli = _WriteCli(write_out="Collecting configuration into memory...")
    driver._open_cli = lambda: cli  # noqa: SLF001 - test seam

    async def fake_read_state(_cli, _iface):
        return "RUNNING"

    monkeypatch.setattr(driver, "_read_onu_state", fake_read_state)
    monkeypatch.setattr(
        "app.drivers.zte_c320.parse_onu_running_state",
        lambda _running, expected=None: ({}, {}))
    monkeypatch.setattr(
        "app.drivers.zte_onu_actions.build_mgmt_ip_host_upsert",
        lambda *a, **k: [])
    result = await driver.set_mgmt_ip_host(1, 1, 1, mode="inactive")
    assert not result.success
    assert result.transient is True
    assert "NOT been saved" in (result.message or "")


# ------------------------------------------------------------------- D2

class _FailMidwayCli:
    def __init__(self, fail_on, exc):
        self.sent: list[str] = []
        self.fail_on = fail_on
        self.exc = exc

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False

    async def send_command(self, cmd):
        self.sent.append(cmd)
        if cmd == self.fail_on:
            raise self.exc
        return ""


async def test_send_config_transport_gagal_berjejak():
    driver = _driver()
    cli = _FailMidwayCli("name Pelanggan", TimeoutError("read timeout"))
    result = await driver._send_config(  # noqa: SLF001 - test seam
        cli, ["interface gpon-onu_1/1/1:1", "name Pelanggan", "exit"],
        persist=True)
    assert not result.success
    assert result.transient is True
    # Perintah yang sudah terkirim (termasuk yang timeout) tercatat.
    assert "interface gpon-onu_1/1/1:1" in result.raw_command
    assert "name Pelanggan" in result.raw_command
    assert "timeout" in (result.message or "").lower()


async def test_send_config_penolakan_sesi_tetap_merambat():
    driver = _driver()
    cli = _FailMidwayCli(
        "interface gpon-onu_1/1/1:1",
        SessionRefusedError("sesi is rejected device"))
    with pytest.raises(SessionRefusedError):
        await driver._send_config(  # noqa: SLF001 - test seam
            cli, ["interface gpon-onu_1/1/1:1", "exit"], persist=True)


# ------------------------------------------------------------------- D3

async def test_inventaris_pon_hanya_di_state_tetap_dibaca(monkeypatch):
    driver = _driver()
    state_text = (FIXTURES / "zte_show_gpon_onu_state.txt").read_text()
    baseinfo_text = (FIXTURES / "zte_show_gpon_onu_baseinfo.txt").read_text()
    states = _parse_onu_state(state_text)
    on_62 = [s for s in states if (s.slot, s.port) == (6, 2)]
    assert on_62
    full_62 = "\n".join(
        f"gpon-onu_1/6/2:{s.onu_id}    HG8145V5    sn      "
        f"SN:TEST{s.onu_id:08d}         ready"
        for s in on_62)
    requested: list[str] = []

    class FakeCli:
        async def show(self, command: str, read_timeout: float = 60) -> str:
            return await self.send_command(command)

        async def send_command(self, command: str) -> str:
            requested.append(command)
            if command == "show gpon onu state":
                return state_text
            if command == "show vlan summary":
                return (FIXTURES / "zte_show_vlan_summary.txt").read_text()
            if command == "show running-config":
                return (FIXTURES
                        / "zte_show_running_config_inventory.txt").read_text()
            if command.endswith("gpon-olt_1/6/1"):
                return baseinfo_text
            if command.endswith("gpon-olt_1/6/2"):
                return full_62
            return "%Error 20202: Invalid input detected at '^' marker."

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return None

    monkeypatch.setattr(driver, "_open_cli", lambda: FakeCli())

    async def partial_pons():
        # Tabel PON SNMP parsial: hanya 6/1 yang terdaftar.
        return [PonPortInfo(slot=6, port=1)]

    monkeypatch.setattr(driver, "list_pon_ports", partial_pons)
    inv = await driver.fetch_inventory()
    assert any(c.endswith("gpon-olt_1/6/2") for c in requested)
    assert inv.state_total == len(states)
    assert inv.state_unresolved == 0
    assert len(inv.onus) == len(states)


# ------------------------------------------------------------------- D4

def _onu(id_, index, serial):
    return SimpleNamespace(
        id=id_, onu_index=index, status="online", serial_number=serial,
        rx_power_dbm=-20.0, tx_power_dbm=2.0, olt_rx_power_dbm=-21.0,
        temperature_c=40.0, voltage_v=3.3, bias_current_ma=10.0,
        last_down_at=None, last_down_reason=None, last_seen_at=None)


class _AbsentDb:
    def __init__(self, rows):
        self.rows = rows
        self.added: list = []

    async def execute(self, stmt):
        text = str(stmt)
        if "JOIN onus" in text:
            rows = self.rows
            if "onu_index IS NOT NULL" in text:
                rows = [r for r in rows if r[2].onu_index is not None]
            return iter(rows)
        if "FROM pon_ports" in text:
            return iter([(1, 1, 9)])
        return SimpleNamespace(rowcount=1)

    def add(self, obj):
        self.added.append(obj)


async def test_absent_tidak_menghukum_onu_pindah_posisi():
    moved = _onu(1, 1, "TEST00000001")   # pindah ke posisi 2
    occupant = _onu(2, 2, "TEST00000002")
    db = _AbsentDb([(1, 1, moved), (1, 1, occupant)])
    olt = SimpleNamespace(id=31, status=None, last_sync_at=None,
                          last_error=None)

    class _Driver:
        async def fetch_onu_status(self):
            # Serial ONU 1 kini dilaporkan device di posisi 2.
            return [OnuStatusSample(slot=1, port=1, onu_id=2,
                                    status="online",
                                    serial_number="TEST00000001")]

    out = await sync_service.sync_onu_status(db, olt, _Driver())
    assert out["serial_mismatch_skipped"] == 1
    assert out["absent_marked_offline"] == 0
    assert moved.status == "online"
    assert moved.last_down_reason is None


async def test_absent_tetap_menandai_onu_hilang_sungguhan():
    gone = _onu(1, 1, "TEST00000001")
    present = _onu(2, 2, "TEST00000002")
    db = _AbsentDb([(1, 1, gone), (1, 1, present)])
    olt = SimpleNamespace(id=31, status=None, last_sync_at=None,
                          last_error=None)

    class _Driver:
        async def fetch_onu_status(self):
            return [OnuStatusSample(slot=1, port=1, onu_id=2,
                                    status="online",
                                    serial_number="TEST00000002")]

    out = await sync_service.sync_onu_status(db, olt, _Driver())
    assert out["absent_marked_offline"] == 1
    assert gone.status == "offline"
    assert gone.last_down_reason == "absent_from_device_sample"


# ------------------------------------------------------------------- D5

def test_parse_wan_vlan_multi_pri_resolusi_pri0():
    running = ("  flow 1 pri 0 vlan 15\n"
               "  flow 1 pri 5 vlan 77\n")
    assert onu_report.parse_wan_vlan(running) == 15
    # Konflik se-pri tetap ambigu.
    running = ("  flow 1 pri 0 vlan 15\n"
               "  flow 1 pri 0 vlan 77\n")
    assert onu_report.parse_wan_vlan(running) is None
    # Multi-VLAN tanpa pri 0: ambigu.
    running = ("  flow 1 pri 5 vlan 77\n"
               "  flow 1 pri 2 vlan 88\n")
    assert onu_report.parse_wan_vlan(running) is None
    # Satu VLAN walau pri bukan 0: tidak ambigu.
    assert onu_report.parse_wan_vlan("  flow 1 pri 5 vlan 77\n") == 77


def test_parse_management_ip_flow_multi_pri():
    running = ("  ip-host 1 dhcp-enable enable\n"
               "  ip-host 2 dhcp-enable enable\n"
               "  gemport 1 flow 1\n"
               "  gemport 2 flow 2\n"
               "  flow 1 pri 0 vlan 100\n"
               "  flow 1 pri 5 vlan 200\n"
               "  flow 2 pri 0 vlan 300\n")
    candidates = onu_report.parse_management_ip(running)
    assert candidates == [(100, "dhcp", None, None, None, None), (300, "dhcp", None, None, None, None)]


def test_host_vlan_map_multi_pri():
    running = ("  vlan-filter iphost 1 pri 0 vlan 15\n"
               "  vlan-filter iphost 1 pri 5 vlan 77\n"
               "  ip-host 1 dhcp-enable enable\n")
    assert onu_report._host_vlan_map(running) == {1: 15}  # noqa: SLF001
    # Konflik se-pri 0 tetap tidak ter-resolve (putaran 24).
    running = ("  vlan-filter iphost 1 pri 0 vlan 15\n"
               "  vlan-filter iphost 1 pri 0 vlan 231\n"
               "  ip-host 1 dhcp-enable enable\n")
    assert onu_report._host_vlan_map(running) == {}  # noqa: SLF001


# ------------------------------------------------------------------- D6

class _ReportCli:
    def __init__(self, detail_out):
        self.detail_out = detail_out

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False

    async def show(self, command, read_timeout=60):
        if "detail-info" in command:
            return self.detail_out
        return "isi blok"

    send_command = show


async def test_laporan_status_detail_error_gagal_jujur():
    driver = _driver()
    driver._open_cli = lambda: _ReportCli(  # noqa: SLF001 - test seam
        "%Error 20203: The ONU does not exist")
    with pytest.raises(DriverError, match="detail-info"):
        await driver.fetch_onu_status_report(1, 1, 1)


async def test_laporan_status_detail_sah_tetap_laporan():
    driver = _driver()
    driver._open_cli = lambda: _ReportCli(  # noqa: SLF001 - test seam
        "ONU detail sah")
    report = await driver.fetch_onu_status_report(1, 1, 1)
    assert report.view == "status"
