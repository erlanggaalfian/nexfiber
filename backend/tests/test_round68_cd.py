"""Putaran 68 (rotasi backend C job/worker + D integrasi device).

Temuan dan perbaikan yang dipaku tes ini:

- C: ekspresi durasi SQL penanda terminal dijepit int32 sebelum
  cast; klaim lebih tua dari 24,8 hari is not lagi meledakkan
  stale-release dan pembatalan hapus OLT dengan overflow Postgres.
- C: pembatalan pending (hapus/nonaktifkan OLT dan operator)
  membersihkan error_code percobaan sebelumnya, sama seperti
  pembatalan running; baris batal is not tampil seolah gagal.
- C: kunci SNMP advisory lintas proses menutup celah antar tipe
  job (indeks partial unique only per tipe); job SNMP mandiri
  antre ulang tanpa penalti bila proses lain memegang kunci, dan
  kegagalan DB saat mengakuisisi kunci SNMP bersifat best-effort
  sedangkan kunci tulis CLI tetap ketat.
- C: tenggat penundaan diukur dari progres queue se-device
  fisik (baris OLT saudara sehost ikut memajukan tenggat).
- D: test_connection driver dan pra-simpan menuntut subtree ZTE
  menjawab, not only MIB-2; view sempit dilaporkan jujur.
- D: stanza/line duplikat bertentangan on parser CLI menjadi
  unreadable (pola parser state/baseinfo), not first/last
  wins diam-diam.

Tes DB nyata skip bila Postgres mati (pola test_round62_cd).
"""

import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy import delete, text
from sqlalchemy.dialects import postgresql

from app.core import db as db_module
from app.core.db import SessionLocal, engine
from app.drivers.onu_report import PPPOE_UNREADABLE, parse_pppoe
from app.drivers.zte_c320 import (
    OID_BOARD_NAME,
    OID_SYS_UPTIME,
    ZteC320Driver,
    _parse_onu_metadata,
    _parse_onu_pppoe,
    _parse_onu_service_port_indices,
    _parse_processor,
    parse_onu_running_state,
)
from app.models.job import Job
from app.models.olt import Olt
from app.models.user import User
from app.repositories import job_repo
from app.schemas.olt import OltTestRequest
from app.services import job_service, olt_service
from app.worker import main as worker


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


# --- C: durasi SQL dijepit int32 -------------------------------------------

def test_duration_ms_sql_dijepit_sebelum_cast():
    now = datetime.now(UTC)
    compiled = str(job_repo._duration_ms_sql(now).compile(
        dialect=postgresql.dialect(),
        compile_kwargs={"literal_binds": True}))
    assert "least" in compiled.lower()
    assert "2147483647" in compiled
    assert "greatest" in compiled.lower()


async def test_stale_exhausted_klaim_tua_durasi_dijepit():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    async with SessionLocal() as db:
        user = User(username=f"r68_{tag}", full_name="r68",
                    password_hash="x", role="admin")
        db.add(user)
        await db.flush()
        olt = Olt(name=f"r68_{tag}", host="192.0.2.68", vendor="zte",
                  model="C320", cli_username="x", cli_password_enc=b"x",
                  snmp_community_enc=b"x", owner_id=user.id,
                  pon_port_count=8, cli_port=24068)
        db.add(olt)
        await db.flush()
        old = datetime.now(UTC) - timedelta(days=40)
        # handler_started_at terisi (putaran 180 F menyelaraskan
        # seed ke semantik putaran 179 C3): tes ini mensimulasikan
        # worker mati DI TENGAH handler, bukan klaim yatim
        # pra-handler. Penanda NULL kini berarti handler tidak
        # pernah dipanggil dan job dijadwalkan ulang tanpa
        # penalti, jadi tanpa penanda ini vonis failed/WorkerDied
        # di bawah tidak lagi menguji cabang habis-percobaan.
        job = Job(job_type="test_connection", status="running",
                  olt_id=olt.id, run_after=old, locked_at=old,
                  locked_by="worker-mati", started_at=old,
                  handler_started_at=old,
                  attempts=3, max_attempts=3)
        db.add(job)
        await db.commit()
        job_id, olt_id, user_id = job.id, olt.id, user.id
    try:
        async with SessionLocal() as db:
            released = await job_repo.release_stale_locks(
                db, timedelta(minutes=5))
        assert released >= 1
        async with SessionLocal() as db:
            row = await db.get(Job, job_id)
        assert row.status == "failed"
        assert row.error_code == "WorkerDied"
        assert row.duration_ms == 2_147_483_647
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(Job).where(Job.olt_id == olt_id))
            await db.execute(delete(Olt).where(Olt.id == olt_id))
            await db.execute(delete(User).where(User.id == user_id))
            await db.commit()
            await engine.dispose()


# --- C: pembatalan membersihkan error_code basi -----------------------------

async def test_cancel_job_operator_membersihkan_error_code(monkeypatch):
    job = Job(id=9, job_type="read_onu_status", status="pending",
              olt_id=158, onu_id=702, created_by=1,
              error_code="DriverError",
              error_message="percobaan sebelumnya gagal")
    monkeypatch.setattr(job_service, "get_job", AsyncMock(return_value=job))
    db = MagicMock()
    db.commit = AsyncMock()
    captured = {}

    async def fake_execute(stmt, *_a, **_kw):
        captured["stmt"] = stmt
        return MagicMock(rowcount=1)

    db.execute = fake_execute
    viewer = User(id=1, username="uji", full_name="Uji",
                  password_hash="x", role="superadmin")
    out = await job_service.cancel_job(db, 9, MagicMock(), viewer=viewer)
    assert out.status == "cancelled"
    assert out.error_code is None
    assert "error_code" in str(captured["stmt"])


async def test_cancel_pending_for_olt_membersihkan_error_code():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    async with SessionLocal() as db:
        user = User(username=f"r68c_{tag}", full_name="r68",
                    password_hash="x", role="admin")
        db.add(user)
        await db.flush()
        olt = Olt(name=f"r68c_{tag}", host="192.0.2.69", vendor="zte",
                  model="C320", cli_username="x", cli_password_enc=b"x",
                  snmp_community_enc=b"x", owner_id=user.id,
                  pon_port_count=8, cli_port=24069)
        db.add(olt)
        await db.flush()
        job = Job(job_type="backup_olt_config", status="pending",
                  olt_id=olt.id, run_after=datetime.now(UTC),
                  attempts=1, max_attempts=3, error_code="DriverError",
                  error_message="percobaan sebelumnya gagal")
        db.add(job)
        await db.commit()
        job_id, olt_id, user_id = job.id, olt.id, user.id
    try:
        async with SessionLocal() as db:
            cancelled = await job_repo.cancel_pending_for_olt(db, olt_id)
            await db.commit()
        assert cancelled == 1
        async with SessionLocal() as db:
            row = await db.get(Job, job_id)
        assert row.status == "cancelled"
        assert row.error_code is None
        assert row.error_message == "Cancelled: OLT deleted/disabled"
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(Job).where(Job.olt_id == olt_id))
            await db.execute(delete(Olt).where(Olt.id == olt_id))
            await db.execute(delete(User).where(User.id == user_id))
            await db.commit()
            await engine.dispose()


# --- C: kunci SNMP advisory lintas proses -----------------------------------

class _FakeConn:
    def __init__(self, scalar_result=True, scalar_exc=None):
        self.scalar_result = scalar_result
        self.scalar_exc = scalar_exc
        self.unlocked = False
        self.closed = False
        self.invalidated = False

    async def scalar(self, *_a, **_kw):
        if self.scalar_exc is not None:
            raise self.scalar_exc
        return self.scalar_result

    async def exec_driver_sql(self, sql):
        if "pg_advisory_unlock" in sql:
            self.unlocked = True
        return None

    async def invalidate(self):
        self.invalidated = True

    async def close(self):
        self.closed = True


def _fake_engine(conn):
    class _Ctx:
        async def __aenter__(self):
            return conn

        async def __aexit__(self, *_exc):
            conn.closed = True
            return False

    class _Engine:
        def connect(self):
            return _Ctx()

    return _Engine()


async def test_snmp_device_lock_sibuk_menjawab_false(monkeypatch):
    conn = _FakeConn(scalar_result=False)
    monkeypatch.setattr(db_module, "engine", _fake_engine(conn))
    async with db_module.snmp_device_lock("192.0.2.1:22/161") as got:
        assert got is False
    assert conn.unlocked is False
    assert conn.closed is True


async def test_snmp_device_lock_dapat_lalu_unlock(monkeypatch):
    conn = _FakeConn(scalar_result=True)
    monkeypatch.setattr(db_module, "engine", _fake_engine(conn))
    async with db_module.snmp_device_lock("192.0.2.1:22/161") as got:
        assert got is True
    assert conn.unlocked is True
    assert conn.closed is True


async def test_snmp_device_lock_best_effort_saat_db_gagal(monkeypatch):
    conn = _FakeConn(scalar_exc=OSError("db putus"))
    monkeypatch.setattr(db_module, "engine", _fake_engine(conn))
    async with db_module.snmp_device_lock("192.0.2.1:22/161") as got:
        # DB tidak terjangkau: pekerjaan DB job akan gagal jujur di
        # langkah berikutnya, kunci SNMP tidak menggagalkannya lebih
        # dulu dan tidak mengklaim kunci terpegang.
        assert got is True
    assert conn.unlocked is False


async def test_olt_cli_lock_tetap_ketat_saat_db_gagal(monkeypatch):
    conn = _FakeConn(scalar_exc=OSError("db putus"))
    monkeypatch.setattr(db_module, "engine", _fake_engine(conn))
    with pytest.raises(OSError):
        async with db_module.olt_cli_lock("192.0.2.1:22/161"):
            pass


def _failing_connect_engine(exc):
    """Engine yang pembukaan koneksinya sendiri gagal (DB restart,
    pool habis): bentuk kegagalan yang sebelumnya lolos dari
    best-effort karena `engine.connect()` berada di luar try."""

    class _Ctx:
        async def __aenter__(self):
            raise exc

        async def __aexit__(self, *_exc):
            return False

    class _Engine:
        def connect(self):
            return _Ctx()

    return _Engine()


async def test_snmp_device_lock_best_effort_saat_connect_gagal(monkeypatch):
    monkeypatch.setattr(db_module, "engine",
                        _failing_connect_engine(OSError("connect gagal")))
    async with db_module.snmp_device_lock("192.0.2.1:22/161") as got:
        # Sama seperti kegagalan scalar: kunci dilewati dengan
        # peringatan, pekerjaan DB job gagal jujur di langkah
        # berikutnya alih-alih runtuh di akuisisi kunci.
        assert got is True


async def test_olt_cli_lock_tetap_ketat_saat_connect_gagal(monkeypatch):
    monkeypatch.setattr(db_module, "engine",
                        _failing_connect_engine(OSError("connect gagal")))
    with pytest.raises(OSError):
        async with db_module.olt_cli_lock("192.0.2.1:22/161"):
            pass


async def test_snmp_device_lock_pembatalan_connect_diteruskan(monkeypatch):
    import asyncio

    monkeypatch.setattr(db_module, "engine",
                        _failing_connect_engine(asyncio.CancelledError()))
    with pytest.raises(asyncio.CancelledError):
        async with db_module.snmp_device_lock("192.0.2.1:22/161"):
            pass


class _FakeDb:
    def __init__(self, job, olt):
        self._job = job
        self._olt = olt

    async def get(self, model, ident, **_kw):
        return self._job if model.__name__ == "Job" else self._olt

    async def scalar(self, _stmt, *_a, **_kw):
        return None

    async def commit(self):
        return None

    async def rollback(self):
        return None

    async def flush(self):
        return None

    async def execute(self, stmt, *_a, **_kw):
        if getattr(stmt, "is_update", False):
            if self._job.status != "running":
                return SimpleNamespace(rowcount=0)
            for column, value in stmt._values.items():
                setattr(self._job, column.key, getattr(value, "value", value))
            return SimpleNamespace(rowcount=1)
        return SimpleNamespace(rowcount=0)


def _snmp_job():
    return SimpleNamespace(
        id=681, job_type="sync_onu_status", status="running", attempts=1,
        max_attempts=3, olt_id=31, started_at=datetime.now(UTC),
        finished_at=None, duration_ms=None, error_message=None,
        error_code=None, locked_at=None, locked_by=None, run_after=None,
        result=None, created_by=None, onu_id=None, created_at=None,
    )


def _wire_snmp(monkeypatch, job, handler, snmp_got):
    db = _FakeDb(job, SimpleNamespace(
        id=31, deleted_at=None, is_active=True, status="online",
        last_error=None, host=None, cli_port=None, snmp_port=None))

    @asynccontextmanager
    async def fake_session():
        yield db

    @asynccontextmanager
    async def fake_snmp_lock(_dkey, wait=False):
        yield snmp_got

    monkeypatch.setattr(worker, "SessionLocal", lambda: fake_session())
    monkeypatch.setattr(worker, "HANDLERS", {job.job_type: handler})
    monkeypatch.setattr(worker, "build_driver", lambda olt: object())
    monkeypatch.setattr(worker, "snmp_device_lock", fake_snmp_lock)
    return db


async def test_job_snmp_antre_ulang_saat_kunci_proses_lain_sibuk(monkeypatch):
    job = _snmp_job()
    called = []

    async def handler(db, job_, olt, driver):
        called.append(job_.id)
        return {"ok": True}

    _wire_snmp(monkeypatch, job, handler, snmp_got=False)
    await worker.run_job(job.id, job.olt_id)
    assert called == []
    assert job.status == "pending"
    assert job.attempts == 0  # antre, bukan gagal


async def test_job_snmp_jalan_saat_kunci_bebas(monkeypatch):
    job = _snmp_job()
    called = []

    async def handler(db, job_, olt, driver):
        called.append(job_.id)
        return {"ok": True}

    _wire_snmp(monkeypatch, job, handler, snmp_got=True)
    await worker.run_job(job.id, job.olt_id)
    assert called == [job.id]
    assert job.status == "success"


# --- C: tenggat penundaan se-device --------------------------------------

class _DeferDb:
    def __init__(self, last_finished):
        self.last_finished = last_finished
        self.stmt = None

    async def scalar(self, stmt, *_a, **_kw):
        self.stmt = stmt
        return self.last_finished


async def test_defer_expired_progres_saudara_sehost_memajukan_tenggat():
    created = datetime.now(UTC) - timedelta(minutes=40)
    job = SimpleNamespace(id=5, olt_id=31, created_at=created)
    db = _DeferDb(datetime.now(UTC) - timedelta(minutes=1))
    expired = await worker._defer_expired(
        db, job, worker.WRITE_CLI_JOBS, host="192.0.2.1",
        cli_port=22, snmp_port=161)
    assert expired is False
    compiled = db.stmt.compile(dialect=postgresql.dialect())
    # Probe progres melihat baris OLT saudara sehost, bukan olt_id saja.
    assert "olts" in str(compiled)
    assert "192.0.2.1" in {str(v) for v in compiled.params.values()}


async def test_defer_expired_tanpa_progres_tetap_kedaluwarsa():
    created = datetime.now(UTC) - timedelta(minutes=40)
    job = SimpleNamespace(id=5, olt_id=31, created_at=created)
    db = _DeferDb(None)
    expired = await worker._defer_expired(
        db, job, worker.WRITE_CLI_JOBS, host="192.0.2.1",
        cli_port=22, snmp_port=161)
    assert expired is True


# --- D: test_connection menuntut subtree ZTE --------------------------------

class _FakeSnmp:
    def __init__(self, rows_by_oid):
        self.rows_by_oid = rows_by_oid

    async def bulkwalk(self, oid):
        value = self.rows_by_oid.get(oid, [])
        if isinstance(value, Exception):
            raise value
        return value


def _driver_with_snmp(rows_by_oid):
    driver = object.__new__(ZteC320Driver)
    driver._snmp = _FakeSnmp(rows_by_oid)

    @asynccontextmanager
    async def fake_cli():
        yield object()

    driver._open_cli = fake_cli

    async def fake_read(cli, command, read_timeout=60):
        # Baris MVR version-running sah; banner telanjang bukan
        # bukti versi (putaran 322 D322-8).
        return ("1/1/6   GTGOG      MVR        V2.1.0            "
                "2017-01-17 00:41:50 6906120\nOLT#")

    driver._read = fake_read
    return driver


async def test_driver_test_connection_view_mib2_saja_gagal_jujur():
    driver = _driver_with_snmp({
        OID_SYS_UPTIME: [(OID_SYS_UPTIME + ".0", 12345)],
        OID_BOARD_NAME: [],
    })
    check = await driver.test_connection()
    assert check.cli_ok is True
    assert check.snmp_ok is False
    assert "ZTE subtree is empty" in check.snmp_message


async def test_driver_test_connection_subtree_zte_menjawab():
    driver = _driver_with_snmp({
        OID_SYS_UPTIME: [(OID_SYS_UPTIME + ".0", 12345)],
        OID_BOARD_NAME: [(OID_BOARD_NAME + ".1", "SCXN")],
    })
    check = await driver.test_connection()
    assert check.snmp_ok is True


async def test_driver_test_connection_board_gagal_diperiksa():
    driver = _driver_with_snmp({
        OID_SYS_UPTIME: [(OID_SYS_UPTIME + ".0", 12345)],
        OID_BOARD_NAME: RuntimeError("timed out"),
    })
    check = await driver.test_connection()
    assert check.snmp_ok is False
    assert "failed to check" in check.snmp_message


async def _pra_simpan(monkeypatch, rows_by_oid):
    # Cooldown kegagalan test_connection (putaran 133) adalah
    # keadaan proses: bersihkan supaya dua tes pra-simpan berurutan
    # ke endpoint yang sama tidak saling mengunci 429.
    olt_service._test_conn_failure_at.clear()
    olt_service._test_conn_locks.clear()
    monkeypatch.setattr(
        olt_service, "SnmpTransport",
        lambda *a, **kw: _FakeSnmp(rows_by_oid))
    monkeypatch.setattr(olt_service, "log_activity", AsyncMock())
    db = MagicMock()
    db.commit = AsyncMock()
    body = OltTestRequest(host="192.0.2.1", snmp_community="uji")
    user = User(id=1, username="uji", full_name="Uji",
                password_hash="x", role="superadmin")
    return await olt_service.test_connection(db, body, user)


async def test_pra_simpan_view_mib2_saja_bukan_sukses(monkeypatch):
    out = await _pra_simpan(monkeypatch, {
        olt_service.OID_SYS_DESCR: [(olt_service.OID_SYS_DESCR + ".0", "ZTE")],
        OID_BOARD_NAME: [],
    })
    assert out.success is False
    assert "ZTE subtree is empty" in out.message


async def test_pra_simpan_subtree_zte_menjawab_sukses(monkeypatch):
    out = await _pra_simpan(monkeypatch, {
        olt_service.OID_SYS_DESCR: [(olt_service.OID_SYS_DESCR + ".0", "ZTE")],
        OID_BOARD_NAME: [(OID_BOARD_NAME + ".1", "SCXN")],
    })
    assert out.success is True


# --- D: stanza/line duplikat bertentangan menjadi tidak terbaca -------------

_IFACE = """interface gpon-onu_1/1/1:1
  name {name}
  description {desc}
!
"""


def test_metadata_stanza_duplikat_bertentangan_tidak_terbaca():
    out = (_IFACE.format(name="Pelanggan A", desc="odb_A")
           + _IFACE.format(name="Pelanggan B", desc="odb_A"))
    assert _parse_onu_metadata(out) == {}


def test_metadata_stanza_duplikat_identik_satu_nilai():
    stanza = _IFACE.format(name="Pelanggan A", desc="odb_A")
    rows = _parse_onu_metadata(stanza + stanza)
    assert rows == {(1, 1, 1): ("Pelanggan A", "odb_A")}


def test_metadata_dua_baris_name_berbeda_tidak_terbaca():
    out = """interface gpon-onu_1/1/1:1
  name Pelanggan A
  name Pelanggan B
!
"""
    assert _parse_onu_metadata(out) == {}


def test_service_port_stanza_duplikat_bertentangan_tidak_terbaca():
    out = """interface gpon-onu_1/1/1:1
  service-port 1 vport 1 user-vlan 100 vlan 100
!
interface gpon-onu_1/1/1:1
  service-port 2 vport 1 user-vlan 200 vlan 200
!
"""
    assert _parse_onu_service_port_indices(out) == {}


_MNG = """pon-onu-mng gpon-onu_1/1/1:1
  pppoe 1 nat enable user {user} password {password}
!
"""


def test_mng_stanza_duplikat_bertentangan_pppoe_tidak_terbaca():
    out = (_MNG.format(user="usera", password="passa")
           + _MNG.format(user="userb", password="passb"))
    assert _parse_onu_pppoe(out) == {}


def test_parse_pppoe_dua_baris_bertentangan_tidak_terbaca():
    body = ("  pppoe 1 nat enable user usera password passa\n"
            "  pppoe 1 nat enable user userb password passb\n")
    assert parse_pppoe(body) == PPPOE_UNREADABLE


def test_parse_pppoe_baris_identik_dua_kali_satu_pasangan():
    body = ("  pppoe 1 nat enable user usera password passa\n"
            "  pppoe 1 nat enable user usera password passa\n")
    assert parse_pppoe(body) == ("usera", "passa")


def test_processor_slot_duplikat_bertentangan_tidak_diketahui():
    out = (" 1 1 3 10% 20% 30% 1024 40%\n"
           " 1 1 3 50% 20% 30% 1024 40%\n"
           " 1 1 4 11% 21% 31% 1024 41%\n")
    load = _parse_processor(out)
    assert 3 not in load
    assert load[4] == (11.0, 41.0)


def test_running_state_stanza_ganda_tidak_terbaca():
    iface = _IFACE.format(name="Pelanggan A", desc="odb_A")
    iface_state, _mng = parse_onu_running_state(iface + iface)
    assert iface_state is None
    mng = _MNG.format(user="usera", password="passa")
    _iface, mng_state = parse_onu_running_state(iface + mng + mng)
    assert mng_state is None
