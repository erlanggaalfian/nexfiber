"""Putaran 53 area C (job/worker) + D (integrasi device).

Fokus pengunci:
- heartbeat job menutupi masa tunggu kunci SNMP dan berhenti
  berbatas waktu: job yang menunggu kunci is not boleh di-requeue
  stale-release selagi eksekusi pertamanya masih menunggu, dan
  heartbeat yang macet di DB is not boleh menggantung slot worker
  serta kunci tulis CLI selamanya;
- balasan SNMP GET ber-OID lain dan var_binds berbentuk di luar
  kontrak pysnmp menjadi DriverError jujur, not Value karangan
  or TypeError yang menembus isolasi fase; konstruksi OID
  lanjutan walk yang gagal juga DriverError;
- durasi job is not pernah negatif dan job worker-mati yang
  kehabisan percobaan tetap mencatat durasinya;
- keluaran CLI bytes/CR-tunggal dinormalisasi, keluaran bukan
  teks menjadi DriverError di titik baca driver.
"""

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.core.exceptions import DriverError
from app.drivers.transport.output import cap_output
from app.drivers.transport.snmp import SnmpTransport
from app.drivers.zte_c320 import ZteC320Driver
from app.repositories import job_repo
from app.worker import main as worker_main


# ------------------------------------------------------------ heartbeat

def _job_stub():
    return SimpleNamespace(id=53, job_type="sync_onu_status")


async def test_heartbeat_menutupi_tunggu_kunci_snmp(monkeypatch):
    started = asyncio.Event()
    executed = []

    async def fake_heartbeat(_job_id, stop, _token=None):
        started.set()
        await stop.wait()

    async def fake_execute(_db, _job, _olt, _token=None):
        executed.append(True)

    monkeypatch.setattr(worker_main, "_heartbeat_loop", fake_heartbeat)
    monkeypatch.setattr(worker_main, "_execute", fake_execute)

    lock = asyncio.Lock()
    await lock.acquire()
    task = asyncio.create_task(worker_main._execute_with_heartbeat(
        None, _job_stub(), None, None, lock=lock))
    try:
        await asyncio.wait_for(started.wait(), timeout=2)
        # Heartbeat sudah jalan selagi eksekusi masih menunggu kunci:
        # locked_at job disegarkan, stale-release tidak me-requeue
        # eksekusi yang masih hidup ini.
        assert executed == []
    finally:
        lock.release()
    await asyncio.wait_for(task, timeout=2)
    assert executed == [True]


async def test_heartbeat_macet_tidak_menggantung_job(monkeypatch):
    cancelled = []

    async def hanging_heartbeat(_job_id, _stop, _token=None):
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            cancelled.append(True)
            raise

    async def fake_execute(_db, _job, _olt, _token=None):
        return None

    monkeypatch.setattr(worker_main, "_heartbeat_loop", hanging_heartbeat)
    monkeypatch.setattr(worker_main, "_execute", fake_execute)
    monkeypatch.setattr(worker_main, "HEARTBEAT_STOP_TIMEOUT_S", 0.05)
    monkeypatch.setattr(worker_main, "HEARTBEAT_REAP_TIMEOUT_S", 0.05)

    await asyncio.wait_for(
        worker_main._execute_with_heartbeat(None, _job_stub(), None, None),
        timeout=2)
    assert cancelled == [True]


# ---------------------------------------------------------------- SNMP

class _FakeVarBind:
    """Meniru ObjectType pysnmp: terurai menjadi (oid, value)."""

    def __init__(self, oid, value):
        self._pair = (oid, value)

    def __iter__(self):
        return iter(self._pair)


def _fake_snmp_engine(monkeypatch):
    class FakeDispatcher:
        def closeDispatcher(self):
            pass

    class FakeEngine:
        def __init__(self):
            self.transportDispatcher = FakeDispatcher()

    monkeypatch.setattr("app.drivers.transport.snmp.SnmpEngine", FakeEngine)
    monkeypatch.setattr(
        "app.drivers.transport.snmp.UdpTransportTarget",
        lambda *_a, **_k: None)


async def test_snmp_get_oid_lain_driver_error(monkeypatch):
    _fake_snmp_engine(monkeypatch)

    async def fake_get(*_a, **_k):
        # Agen menjawab nilai untuk OID LAIN dari yang diminta:
        # nilai itu bukan bacaan daun yang diminta.
        return (None, 0, 0, [_FakeVarBind("1.3.6.1.2.1.1.3.0", 42)])

    monkeypatch.setattr("app.drivers.transport.snmp.getCmd", fake_get)
    transport = SnmpTransport("192.0.2.1", "public", 161)
    with pytest.raises(DriverError):
        await transport.get("1.3.6.1.2.1.1.5.0")


async def test_snmp_get_oid_cocok_dan_exception(monkeypatch):
    _fake_snmp_engine(monkeypatch)

    async def fake_get_ok(*_a, **_k):
        return (None, 0, 0, [_FakeVarBind("1.3.6.1.2.1.1.5.0", "OLT")])

    monkeypatch.setattr("app.drivers.transport.snmp.getCmd", fake_get_ok)
    transport = SnmpTransport("192.0.2.1", "public", 161)
    assert await transport.get("1.3.6.1.2.1.1.5.0") == "OLT"

    class NoSuchInstance:
        pass

    async def fake_get_exc(*_a, **_k):
        return (None, 0, 0, [_FakeVarBind("1.3.6.1.2.1.1.5.0",
                                           NoSuchInstance())])

    monkeypatch.setattr("app.drivers.transport.snmp.getCmd", fake_get_exc)
    assert await transport.get("1.3.6.1.2.1.1.5.0") is None


@pytest.mark.parametrize("var_binds", [123, {"a": 1}])
async def test_snmp_get_varbinds_bukan_daftar_driver_error(
        monkeypatch, var_binds):
    _fake_snmp_engine(monkeypatch)

    async def fake_get(*_a, **_k):
        return (None, 0, 0, var_binds)

    monkeypatch.setattr("app.drivers.transport.snmp.getCmd", fake_get)
    transport = SnmpTransport("192.0.2.1", "public", 161)
    with pytest.raises(DriverError):
        await transport.get("1.3.6.1.2.1.1.5.0")


async def test_snmp_oid_bentuk_komponen_terbaca(monkeypatch):
    # ObjectIdentity pysnmp terurai menjadi komponen int dan
    # str()-nya tidak selalu bertitik polos: bentuk komponen wajib
    # terbaca sebagai OID yang sama di get maupun bulkwalk.
    _fake_snmp_engine(monkeypatch)

    class SeqOid:
        def __iter__(self):
            return iter([1, 3, 6, 1, 2, 1, 1, 5, 0])

    async def fake_get(*_a, **_k):
        return (None, 0, 0, [_FakeVarBind(SeqOid(), "OLT")])

    monkeypatch.setattr("app.drivers.transport.snmp.getCmd", fake_get)
    transport = SnmpTransport("192.0.2.1", "public", 161)
    assert await transport.get("1.3.6.1.2.1.1.5.0") == "OLT"

    calls = {"n": 0}

    async def fake_bulk(*_a, **_k):
        calls["n"] += 1
        if calls["n"] == 1:
            return (None, 0, 0, [[(SeqOid(), "OLT")]])
        # Akhir walk agen nyata: varbind exception EndOfMibView
        # (putaran 140 D3), bukan daftar kosong.
        from pysnmp.hlapi.asyncio import EndOfMibView

        return (None, 0, 0, [[(SeqOid(), EndOfMibView())]])

    monkeypatch.setattr("app.drivers.transport.snmp.bulkCmd", fake_bulk)
    rows = await transport.bulkwalk("1.3.6.1.2.1.1.5")
    assert rows == [("1.3.6.1.2.1.1.5.0", "OLT")]


async def test_snmp_bulkwalk_varbinds_bukan_daftar_driver_error(monkeypatch):
    _fake_snmp_engine(monkeypatch)

    async def fake_bulk(*_a, **_k):
        return (None, 0, 0, 123)

    monkeypatch.setattr("app.drivers.transport.snmp.bulkCmd", fake_bulk)
    transport = SnmpTransport("192.0.2.1", "public", 161)
    with pytest.raises(DriverError):
        await transport.bulkwalk("1.3.6.1.2.1.1.1")


async def test_snmp_bulkwalk_oid_lanjutan_rusak_driver_error(monkeypatch):
    _fake_snmp_engine(monkeypatch)
    from app.drivers.transport import snmp as snmp_module

    real_identity = snmp_module.ObjectIdentity

    def strict_identity(oid):
        # Komponen OID raksasa ditolak ObjectIdentity (SmiError pada
        # resolusi pysnmp): konstruksi OID lanjutan berada di luar
        # try bulkCmd, jadi penolakannya wajib menjadi DriverError.
        if "999999999999999999999" in str(oid):
            raise ValueError("OID component too large")
        return real_identity(oid)

    monkeypatch.setattr(snmp_module, "ObjectIdentity", strict_identity)

    async def fake_bulk(*_a, **_k):
        return (None, 0, 0, [[("1.3.6.1.4.1.3902.999999999999999999999",
                                7)]])

    monkeypatch.setattr("app.drivers.transport.snmp.bulkCmd", fake_bulk)
    transport = SnmpTransport("192.0.2.1", "public", 161)
    with pytest.raises(DriverError):
        await transport.bulkwalk("1.3.6.1.4.1.3902")


# --------------------------------------------------------------- durasi

def test_duration_ms_tidak_pernah_negatif():
    start = datetime(2026, 12, 5, 10, 0, tzinfo=UTC)
    assert job_repo._duration_ms(start, start - timedelta(seconds=5)) == 0
    assert job_repo._duration_ms(start, start + timedelta(seconds=2)) == 2000
    assert job_repo._duration_ms(None, start) is None


async def test_stale_release_exhausted_mencatat_durasi():
    class _Result:
        def __init__(self, rows=None, rowcount=0):
            self._rows = rows or []
            self.rowcount = rowcount

        def scalars(self):
            return iter(self._rows)

    class _Db:
        def __init__(self):
            self.statements = []

        async def execute(self, stmt):
            self.statements.append(str(stmt))
            if str(stmt).strip().lower().startswith("select"):
                return _Result()
            return _Result(rowcount=1)

        async def commit(self):
            pass

    db = _Db()
    await job_repo.release_stale_locks(db, timedelta(minutes=5))
    exhausted = [s for s in db.statements
                 if "WorkerDied" not in s and "duration_ms" in s]
    assert exhausted, "update job exhausted is not mencatat duration_ms"


# --------------------------------------------------------- keluaran CLI

def test_cap_output_bytes_dan_cr_tunggal():
    assert cap_output(b"a\r\nb\rc") == "a\nb\nc"
    assert cap_output(bytearray(b"x\r\ny")) == "x\ny"
    assert cap_output("a\rb") == "a\nb"


def _driver_stub():
    driver = object.__new__(ZteC320Driver)
    return driver


async def test_read_keluaran_bukan_teks_driver_error():
    class Cli:
        async def show(self, _command, read_timeout=60):
            return 123

    with pytest.raises(DriverError):
        await _driver_stub()._read(Cli(), "show card")


async def test_read_keluaran_bytes_dan_none():
    class CliBytes:
        async def show(self, _command, read_timeout=60):
            return b"baris\r\nkedua"

    assert await _driver_stub()._read(CliBytes(), "show card") == \
        "baris\nkedua"

    class CliNone:
        async def show(self, _command, read_timeout=60):
            return None

    assert await _driver_stub()._read(CliNone(), "show card") == ""
