"""Putaran 59 (rotasi backend C job/worker + D integrasi device).

Fokus audit kode baru d648e37 (hapus OLT membatalkan job baca) dan
b7ddee4 (community SNMP created bila belum ada):

- Gerbang hapus/nonaktifkan OLT memakai job pengubah device
  lewat jalur mana pun: job ACS pengubah (set-params, reset pabrik,
  reboot, hapus device) mengunci seperti job tulis CLI, karena
  pembatalan DB is not menghentikan handler yang sedang berjalan.
- Fase tulis handler sinkron berhenti di kunci fase OLT begitu OLT
  terhapus, supaya commit fase is not menghidupkan lagi baris di
  bawah OLT terhapus (dan urutan kunci OLT-lalu-ONU tunggal).
- Nonaktifkan OLT mengikuti gerbang hapus yang sama.
- Pembatalan job running menulis baris terminal yang bersih
  (error_code kosong, durasi terisi).
- ensure community: satu pembaca konfigurasi bersama fetch,
  verifikasi SNMP sungguhan on jalur community yang sudah ada,
  kegagalan write parsial dipulihkan dalam sesi yang sama,
  community baru dikenali di antara community lain, nama view
  dari device divalidasi sebelum masuk perintah CLI.

Tes DB nyata skip bila Postgres mati (pola test_round3_1730).
"""

import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, text
from sqlalchemy.dialects import postgresql

from app.core.db import SessionLocal, engine
from app.core.exceptions import (
    ConflictError,
    DriverError,
    OltDeletedDuringJob,
)
from app.drivers import zte_c320
from app.drivers.types import DriverResult
from app.drivers.zte_c320 import (
    build_snmp_community_commands,
    parse_snmp_communities,
    parse_snmp_community_lists,
    parse_snmp_view,
)
from app.models.activity_log import ActivityLog
from app.models.job import Job
from app.models.olt import Olt, PonPort
from app.models.user import User
from app.repositories import job_repo, olt_repo
from app.schemas.olt import OltUpdate
from app.services import olt_service, sync_service


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


# --- C: klasifikasi job pengubah device ---

def test_device_write_mencakup_acs_pengubah():
    for job_type in ("tr069_reboot", "tr069_factory_reset",
                     "tr069_set_params", "tr069_delete_device",
                     "authorize_onu", "save_olt_config", "tr069_push"):
        assert job_type in job_repo.DEVICE_WRITE_JOB_TYPES
    # Refresh ACS dan job baca lain aman dibatalkan.
    for job_type in ("tr069_refresh", "sync_olt_metrics",
                     "sync_onu_status", "backup_olt_config",
                     "test_connection", "refresh_onu_detail",
                     "sample_onu_traffic", "sync_speed_profiles"):
        assert job_type not in job_repo.DEVICE_WRITE_JOB_TYPES
    # Serialisasi tulis CLI worker tidak berubah: job ACS tetap
    # tanpa slot CLI.
    assert "tr069_set_params" not in job_repo.WRITE_JOB_TYPES


# --- C: kunci fase tulis ---

class _LockDb:
    def __init__(self, deleted_at):
        self._deleted_at = deleted_at

    async def get(self, _model, _id):
        return SimpleNamespace(id=1, deleted_at=self._deleted_at,
                               is_active=True)


@pytest.mark.asyncio
async def test_kunci_fase_menolak_olt_terhapus():
    db = _LockDb(datetime.now(UTC))
    with pytest.raises(OltDeletedDuringJob):
        await olt_repo.lock_olt_for_write_phase(db, 1)


@pytest.mark.asyncio
async def test_kunci_fase_meloloskan_olt_hidup():
    locked = await olt_repo.lock_olt_for_write_phase(_LockDb(None), 1)
    assert locked is not None


@pytest.mark.asyncio
async def test_kunci_fase_menolak_olt_nonaktif():
    class _Db:
        async def get(self, _model, _id):
            return SimpleNamespace(id=1, deleted_at=None, is_active=False)

    with pytest.raises(OltDeletedDuringJob):
        await olt_repo.lock_olt_for_write_phase(_Db(), 1)


class _PhaseDb:
    async def commit(self):
        pass

    async def rollback(self):
        pass


def _metrics_olt():
    return SimpleNamespace(
        id=158, status="offline", last_sync_at=None, last_error="lama",
        cpu_pct=None, ram_pct=None, temperature_c=None,
        uptime_seconds=None, software_version=None, sys_name=None,
        sys_location=None, cards=[], uplink_ports=[],
        health_cli_at=None, health_snmp_at=None)


@pytest.mark.asyncio
async def test_metrics_abort_hapus_tidak_ditelan_fase(monkeypatch):
    """Abort hapus di fase inventaris not hasil parsial: job
    berhenti, not lanjut ke fase SNMP yang commit lagi."""

    async def deleted_inventory(*_a, **_k):
        raise OltDeletedDuringJob("OLT terhapus")

    async def fake_pre_fetch(_db, _olt):
        return {}

    monkeypatch.setattr(sync_service, "_adoption_pre_fetch", fake_pre_fetch)
    monkeypatch.setattr(sync_service, "_apply_adoption",
                        deleted_inventory)

    async def fake_fetch_inventory():
        from app.drivers.types import OltInventory
        return OltInventory(onus=[], vlan_ids=[], state_total=0,
                            state_unresolved=0)

    with pytest.raises(OltDeletedDuringJob):
        await sync_service.sync_olt_metrics(
            _PhaseDb(), _metrics_olt(),
            SimpleNamespace(fetch_inventory=fake_fetch_inventory))


@pytest.mark.asyncio
async def test_unconfigured_abort_sebelum_tulis(monkeypatch):
    """Kunci fase menolak after scan: is not ada tulisan pending
    yang ter-flush for OLT yang sudah terhapus."""

    class _Driver:
        async def list_unconfigured(self):
            return [SimpleNamespace(serial_number="ZTEG00000001",
                                    slot=1, port=1, onu_type="ALL-ONT")]

        async def list_pon_ports(self):
            return [SimpleNamespace(slot=1, port=1, ifindex=1)]

    class _Db:
        def __init__(self):
            self.executed = 0

        async def execute(self, _stmt):
            self.executed += 1
            raise AssertionError("tulisan is not boleh jalan")

    async def refuse(_db, _olt_id, claim=None):
        raise OltDeletedDuringJob("OLT terhapus")

    monkeypatch.setattr(olt_repo, "lock_olt_for_write_phase", refuse)
    db = _Db()
    with pytest.raises(OltDeletedDuringJob):
        await sync_service.sync_unconfigured(
            db, SimpleNamespace(id=9), _Driver())
    assert db.executed == 0


# --- C: baris terminal pembatalan ---

class _CaptureDb:
    def __init__(self):
        self.stmts = []

    async def execute(self, stmt):
        self.stmts.append(stmt)
        return SimpleNamespace(rowcount=1)

    async def commit(self):
        pass

    async def rollback(self):
        pass


@pytest.mark.asyncio
async def test_cancel_running_baris_terminal_bersih():
    db = _CaptureDb()
    n = await job_repo.cancel_running_for_olt(
        db, 7, [11], reason="Cancelled: OLT disabled")
    assert n == 1
    sql = str(db.stmts[0].compile(dialect=postgresql.dialect())).lower()
    assert "error_code" in sql and "duration_ms" in sql
    assert "cancelled" in str(db.stmts[0].compile(
        dialect=postgresql.dialect(),
        compile_kwargs={"literal_binds": True})).lower()


@pytest.mark.asyncio
async def test_cancel_claimed_mengisi_durasi():
    db = _CaptureDb()
    job = SimpleNamespace(
        id=5, job_type="sync_onu_status", onu_id=None,
        started_at=datetime.now(UTC), status="running")
    assert await job_repo.cancel_claimed(db, job, "batal") is True
    assert job.duration_ms is not None and job.duration_ms >= 0
    assert job.error_code is None


# --- C: gerbang hapus/nonaktifkan (DB nyata) ---

async def _seed_olt(tag: str):
    async with SessionLocal() as db:
        owner = User(username=f"r59_{tag}", full_name=tag,
                     password_hash="x", role="admin")
        db.add(owner)
        await db.flush()
        olt = Olt(name=f"r59_{tag}", host="192.0.2.31", vendor="zte",
                  model="C320", cli_username="x", cli_password_enc=b"x",
                  snmp_community_enc=b"x", owner_id=owner.id,
                  pon_port_count=16, is_active=True,
                  cli_port=42000 + int(tag, 16) % 9000)
        db.add(olt)
        await db.flush()
        db.add(PonPort(olt_id=olt.id, slot=1, port=1))
        await db.commit()
        return owner, olt


async def _seed_running_job(olt_id: int, job_type: str) -> int:
    async with SessionLocal() as db:
        job = Job(job_type=job_type, status="running", olt_id=olt_id,
                  payload={}, run_after=datetime.now(UTC),
                  started_at=datetime.now(UTC))
        db.add(job)
        await db.commit()
        return job.id


async def _cleanup(tag: str):
    async with SessionLocal() as db:
        olt_ids = [r[0] for r in await db.execute(
            text("SELECT id FROM olts WHERE name = :n"),
            {"n": f"r59_{tag}"})]
        for olt_id in olt_ids:
            # delete_olt/update_olt menulis activity_logs ber-olt_id:
            # tanpa menghapusnya dulu, DELETE olts menabrak FK
            # activity_logs_olt_id_fkey dan cleanup gagal (putaran 66).
            await db.execute(delete(ActivityLog).where(
                ActivityLog.olt_id == olt_id))
            await db.execute(delete(Job).where(Job.olt_id == olt_id))
            await db.execute(delete(PonPort).where(PonPort.olt_id == olt_id))
        await db.execute(delete(Olt).where(Olt.name == f"r59_{tag}"))
        await db.execute(delete(User).where(User.username == f"r59_{tag}"))
        await db.commit()


@pytest.mark.asyncio
async def test_hapus_ditolak_job_acs_pengubah_running():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    try:
        owner, olt = await _seed_olt(tag)
        await _seed_running_job(olt.id, "tr069_set_params")
        async with SessionLocal() as db:
            user = await db.get(User, owner.id)
            with pytest.raises(ConflictError, match="device write job"):
                await olt_service.delete_olt(db, olt.id, user, olt.name)
    finally:
        await _cleanup(tag)


@pytest.mark.asyncio
async def test_hapus_membatalkan_refresh_acs_running():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    try:
        owner, olt = await _seed_olt(tag)
        job_id = await _seed_running_job(olt.id, "tr069_refresh")
        async with SessionLocal() as db:
            user = await db.get(User, owner.id)
            await olt_service.delete_olt(db, olt.id, user, olt.name)
        async with SessionLocal() as db:
            cancelled = await db.get(Job, job_id)
            assert cancelled.status == "cancelled"
            assert cancelled.error_code is None
            assert cancelled.duration_ms is not None
    finally:
        await _cleanup(tag)


@pytest.mark.asyncio
async def test_nonaktifkan_membatalkan_job_baca_running():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    try:
        owner, olt = await _seed_olt(tag)
        job_id = await _seed_running_job(olt.id, "sync_onu_status")
        async with SessionLocal() as db:
            user = await db.get(User, owner.id)
            out = await olt_service.update_olt(
                db, olt.id, OltUpdate(is_active=False), user)
            assert out.is_active is False
        async with SessionLocal() as db:
            cancelled = await db.get(Job, job_id)
            assert cancelled.status == "cancelled"
            assert "disabled" in (cancelled.error_message or "")
    finally:
        await _cleanup(tag)


@pytest.mark.asyncio
async def test_nonaktifkan_ditolak_job_tulis_running():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    try:
        owner, olt = await _seed_olt(tag)
        await _seed_running_job(olt.id, "tr069_factory_reset")
        async with SessionLocal() as db:
            user = await db.get(User, owner.id)
            with pytest.raises(ConflictError, match="device write job"):
                await olt_service.update_olt(
                    db, olt.id, OltUpdate(is_active=False), user)
    finally:
        await _cleanup(tag)


# --- D: parser community dan view ---

def test_daftar_community_urut_dan_semantik_lama():
    text_cfg = (
        "snmp-server community pertama view allview ro\n"
        "snmp-server community kedua view allview ro\n"
        "snmp-server community pertama view allview ro\n"
        "snmp-server community tulis view allview rw\n")
    assert parse_snmp_community_lists(text_cfg) == (
        ["pertama", "kedua"], ["tulis"])
    assert parse_snmp_communities(text_cfg) == ("pertama", "tulis")
    # Hanya rw: rw menjadi baca juga (semantik lama dipertahankan).
    assert parse_snmp_communities(
        "snmp-server community solo view allview rw\n") == ("solo", "solo")


def test_view_subtree_dan_nama_sah():
    assert parse_snmp_view(
        "snmp-server view v1361 1.3.6.1 included\n") == "v1361"
    assert parse_snmp_view(
        "snmp-server view sempit 1.3.6.1.2 included\n") is None
    # Nama view berkarakter pemisah perintah tidak lolos ke CLI;
    # view sah berikutnya yang dipakai.
    assert parse_snmp_view(
        "snmp-server view jahat;write 1.3 included\n"
        "snmp-server view bersih 1.3 included\n") == "bersih"
    assert build_snmp_community_commands("ro1", "rw1", "jahat;write") == [
        "snmp-server view allview 1.3 included",
        "snmp-server community ro1 view allview ro",
        "snmp-server community rw1 view allview rw",
    ]


# --- D: ensure community ---

def _driver():
    return zte_c320.ZteC320Driver(
        host="192.0.2.9", cli_username="u", cli_password="p",
        cli_protocol="ssh", cli_port=22, snmp_community="public",
        snmp_port=161)


def _patch_cli(monkeypatch, driver, read_fn, send_fn=None,
               snmp_rows=None, write_fn=None):
    @asynccontextmanager
    async def fake_open_cli():
        yield object()

    class FakeSnmp:
        def __init__(self, *a):
            pass

        async def bulkwalk(self, oid):
            return snmp_rows if snmp_rows is not None else [(oid, "ZTE")]

    monkeypatch.setattr(driver, "_open_cli", fake_open_cli)
    monkeypatch.setattr(driver, "_read", read_fn)
    if send_fn is not None:
        monkeypatch.setattr(driver, "_send_config", send_fn)
    if write_fn is not None:
        monkeypatch.setattr(driver, "_run_write", write_fn)
    monkeypatch.setattr(zte_c320, "SnmpTransport", FakeSnmp)


@pytest.mark.asyncio
async def test_ensure_community_ada_verifikasi_jujur(monkeypatch):
    """Community yang sudah ada is not lagi mengaku terverifikasi
    tanpa uji: SNMP yang is not menjawab menghasilkan False."""
    driver = _driver()

    async def fake_read(cli, command):
        return "snmp-server community lama view allview ro\n"

    _patch_cli(monkeypatch, driver, fake_read, snmp_rows=[])
    ro, rw, created, verified, verified_rw = await driver.ensure_snmp_communities()
    assert (ro, rw, created, verified, verified_rw) == ("lama", None, False, False, None)


@pytest.mark.asyncio
async def test_ensure_community_hanya_di_running_config_penuh(monkeypatch):
    """Community yang only terbaca lewat running-config penuh
    ditemukan pembaca bersama, not createdkan duplikat."""
    driver = _driver()
    sent = {"called": False}

    async def fake_read(cli, command):
        if command == "show running-config":
            return "hostname x\nsnmp-server community penuh view allview ro\n"
        raise DriverError("timed out")

    async def fake_send(cli, commands, *, persist=False, **kw):
        sent["called"] = True
        return DriverResult(success=True, raw_command="", raw_output="")

    _patch_cli(monkeypatch, driver, fake_read, send_fn=fake_send)
    ro, _rw, created, verified, _vrw = await driver.ensure_snmp_communities()
    assert (ro, created, verified) == ("penuh", False, True)
    assert sent["called"] is False


@pytest.mark.asyncio
async def test_ensure_write_gagal_parsial_dipulihkan(monkeypatch):
    """Perintah teraplikasi tetapi write failed: baca ulang
    membuktikannya dan write ditry again in sesi yang sama."""
    driver = _driver()
    sent = {}

    async def fake_read(cli, command):
        if "commands" not in sent:
            return "snmp-server location lab\n"
        ro = sent["commands"][1].split()[2]
        rw = sent["commands"][2].split()[2]
        return (f"snmp-server community {ro} view allview ro\n"
                f"snmp-server community {rw} view allview rw\n")

    async def fake_send(cli, commands, *, persist=False, **kw):
        sent["commands"] = commands
        return DriverResult(
            success=False, raw_command="", raw_output="",
            message="Commands applied, but 'write' is not selesai")

    async def fake_write(cli):
        sent["write_retried"] = True
        return ("Writing configuration into flash....[OK]", None)

    _patch_cli(monkeypatch, driver, fake_read, send_fn=fake_send,
               write_fn=fake_write)
    ro, rw, created, verified, verified_rw = await driver.ensure_snmp_communities()
    assert created is True and verified is True and verified_rw is True
    assert ro == sent["commands"][1].split()[2]
    assert sent["write_retried"] is True


@pytest.mark.asyncio
async def test_ensure_write_retry_gagal_jujur(monkeypatch):
    driver = _driver()
    sent = {}

    async def fake_read(cli, command):
        if "commands" not in sent:
            return "snmp-server location lab\n"
        ro = sent["commands"][1].split()[2]
        rw = sent["commands"][2].split()[2]
        return (f"snmp-server community {ro} view allview ro\n"
                f"snmp-server community {rw} view allview rw\n")

    async def fake_send(cli, commands, *, persist=False, **kw):
        sent["commands"] = commands
        return DriverResult(success=False, raw_command="", raw_output="",
                            message="write gagal")

    async def fake_write(cli):
        return ("", "tidak_selesai")

    _patch_cli(monkeypatch, driver, fake_read, send_fn=fake_send,
               write_fn=fake_write)
    with pytest.raises(DriverError, match="has not been saved"):
        await driver.ensure_snmp_communities()


@pytest.mark.asyncio
async def test_ensure_community_baru_di_antara_yang_lama(monkeypatch):
    """Baca ulang contains community lama mendahului yang baru:
    community baru yang dipakai, not gagal palsu."""
    driver = _driver()
    sent = {}

    async def fake_read(cli, command):
        if "commands" not in sent:
            return "snmp-server location lab\n"
        ro = sent["commands"][1].split()[2]
        rw = sent["commands"][2].split()[2]
        return ("snmp-server community lama view allview ro\n"
                f"snmp-server community {ro} view allview ro\n"
                f"snmp-server community {rw} view allview rw\n")

    async def fake_send(cli, commands, *, persist=False, **kw):
        sent["commands"] = commands
        return DriverResult(success=True, raw_command="", raw_output="")

    _patch_cli(monkeypatch, driver, fake_read, send_fn=fake_send)
    ro, rw, created, _v, _vrw = await driver.ensure_snmp_communities()
    assert created is True
    assert ro == sent["commands"][1].split()[2]
    assert rw == sent["commands"][2].split()[2]


@pytest.mark.asyncio
async def test_fetch_semua_perintah_gagal_melempar(monkeypatch):
    """Tanpa satu pun keluaran layak, fetch melempar galat CLI
    terakhir (semantik lama dipertahankan pembaca bersama)."""
    driver = _driver()

    async def fake_read(cli, command):
        raise DriverError("sesi timeout")

    _patch_cli(monkeypatch, driver, fake_read)
    with pytest.raises(DriverError, match="sesi timeout"):
        await driver.fetch_snmp_communities()
