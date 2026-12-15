"""Putaran 77 (rotasi C job/worker + D integrasi device).

C1: job pengubah device for ONU yang sama diserialkan lintas
channel. Kunci tulis CLI only menserialkan job CLI per device;
job ACS berjalan tanpa kunci, jadi set-params ACS bisa menyisip di
tengah job tulis CLI ONU yang sama dan tulisan DB keduanya
balapan. Kunci tulis per ONU (advisory) menutup celah itu: yang
tidak dapat kunci ditunda tanpa penalti.

D2: cadangan Management IP on pencarian device ACS menolak
device yang terbukti milik pelanggan PPPoE lain. IP sewa DHCP
bisa berpindah ke ONU lain after device lama hilang dari ACS;
satu-satunya device ber-host IP itu lalu milik pelanggan lain dan
reboot/set-params is not boleh mengenainya. Cabang verifikasi
tr069_service after pencarian ulang kini ikut menerima bukti
PPPoE, sama seperti pemeriksaan akhir di fungsi yang sama.
"""

import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace

import httpx
import pytest

from app.services import genieacs_service as acs
from app.services import tr069_service
from app.worker import main as worker

# ------------------------------------------------------------------ C1

class _FakeDb:
    def __init__(self, job, olt, onu):
        self._job = job
        self._olt = olt
        self._onu = onu
        self.commits = 0
        self.rollbacks = 0

    async def get(self, model, ident, **_kw):
        name = model.__name__
        if name == "Job":
            return self._job
        if name == "Onu":
            return self._onu
        return self._olt

    async def scalar(self, _stmt, *_a, **_kw):
        return None

    async def commit(self):
        self.commits += 1

    async def rollback(self):
        self.rollbacks += 1

    async def flush(self):
        return None

    async def execute(self, stmt, *_a, **_kw):
        if "onus.olt_id" in str(stmt):
            # Recheck pasangan (onu_id, olt_id) worker satu kolom
            # (putaran 589): jawab baris olt_id ONU fixture.
            row = (self._onu.olt_id,) if self._onu is not None else None
            return SimpleNamespace(first=lambda: row, rowcount=1)
        if getattr(stmt, "is_update", False):
            if self._job.status != "running":
                return SimpleNamespace(rowcount=0)
            for column, value in stmt._values.items():
                setattr(self._job, column.key,
                        getattr(value, "value", value))
            return SimpleNamespace(rowcount=1)
        return SimpleNamespace(rowcount=0)


def _job(job_type, job_id=77, onu_id=55):
    return SimpleNamespace(
        id=job_id, job_type=job_type, status="running", attempts=1,
        max_attempts=3, olt_id=31, onu_id=onu_id,
        started_at=datetime.now(UTC), finished_at=None,
        duration_ms=None, error_message=None, error_code=None,
        locked_at=None, locked_by=None, run_after=None,
        result=None, created_by=None, created_at=datetime.now(UTC),
        payload={},
    )


def _olt():
    return SimpleNamespace(id=31, deleted_at=None, is_active=True,
                           status="online", last_error=None,
                           host="10.0.0.1", cli_port=22, snmp_port=161)


def _onu():
    return SimpleNamespace(id=55, olt_id=31)


class _OnuLockFake:
    """Kunci tulis ONU palsu: satu pemegang, try-acquire."""

    def __init__(self):
        self._lock = asyncio.Lock()
        self.entered: list[int] = []
        self.exited: list[int] = []

    @asynccontextmanager
    async def __call__(self, onu_id):
        self.entered.append(onu_id)
        got = not self._lock.locked()
        if got:
            await self._lock.acquire()
        try:
            yield got
        finally:
            self.exited.append(onu_id)
            if got:
                self._lock.release()


@pytest.fixture(autouse=True)
def _clean_sessions():
    worker._cli_sessions.clear()
    yield
    worker._cli_sessions.clear()


def _wire(monkeypatch, job, handler, onu_lock):
    db = _FakeDb(job, _olt(), _onu())

    @asynccontextmanager
    async def fake_session():
        yield db

    @asynccontextmanager
    async def fake_cli_lock(_dkey):
        yield True

    monkeypatch.setattr(worker, "SessionLocal", lambda: fake_session())
    monkeypatch.setattr(worker, "HANDLERS", {job.job_type: handler})
    monkeypatch.setattr(worker, "build_driver", lambda olt: object())
    monkeypatch.setattr(worker, "olt_cli_lock", fake_cli_lock)
    monkeypatch.setattr(worker, "onu_write_lock", onu_lock)
    return db


async def test_acs_write_job_requeues_when_onu_write_busy(monkeypatch):
    """set-params ACS is not menyisip selagi ONU yang sama diubah
    job tulis lain: ditunda tanpa penalti, handler is not jalan."""
    job = _job("tr069_set_params")
    called = []

    async def handler(db, job_, olt, driver):
        called.append(job_.id)
        return {"ok": True}

    lock = _OnuLockFake()
    await lock._lock.acquire()  # job tulis lain sedang memegang
    _wire(monkeypatch, job, handler, lock)
    await worker.run_job(job.id, job.olt_id)
    assert called == []
    assert job.status == "pending"
    assert job.attempts == 0  # ditunda, bukan gagal
    assert lock.entered == [55]
    assert lock.exited == [55]


async def test_acs_write_job_runs_and_releases_onu_lock(monkeypatch):
    job = _job("tr069_set_params")
    called = []

    async def handler(db, job_, olt, driver):
        called.append(job_.id)
        return {"ok": True}

    lock = _OnuLockFake()
    _wire(monkeypatch, job, handler, lock)
    await worker.run_job(job.id, job.olt_id)
    assert called == [job.id]
    assert job.status == "success"
    assert lock.entered == [55]
    assert lock.exited == [55]
    assert not lock._lock.locked()


async def test_cli_write_job_requeues_when_onu_write_busy(monkeypatch):
    """Job tulis CLI (onu_mode) ikut menunggu kunci ONU yang sama,
    not only kunci CLI device."""
    job = _job("onu_mode")
    called = []

    async def handler(db, job_, olt, driver):
        called.append(job_.id)
        return {"ok": True}

    lock = _OnuLockFake()
    await lock._lock.acquire()
    _wire(monkeypatch, job, handler, lock)
    await worker.run_job(job.id, job.olt_id)
    assert called == []
    assert job.status == "pending"
    assert job.attempts == 0


async def test_read_job_does_not_take_onu_write_lock(monkeypatch):
    """Job baca per ONU is not diserialkan kunci tulis: diagnostik
    tetap paralel dengan job tulis."""
    job = _job("read_onu_status")
    called = []

    async def handler(db, job_, olt, driver):
        called.append(job_.id)
        return {"ok": True}

    lock = _OnuLockFake()
    await lock._lock.acquire()
    _wire(monkeypatch, job, handler, lock)
    await worker.run_job(job.id, job.olt_id)
    assert called == [job.id]
    assert job.status == "success"
    assert lock.entered == []


async def test_two_device_writes_same_onu_never_overlap(monkeypatch):
    """Dua job pengubah device beda tipe for ONU sama yang
    terklaim bersamaan: only satu handler yang jalan, satunya
    ditunda ke pending."""
    lock = _OnuLockFake()
    first = _job("onu_mode", job_id=81)
    second = _job("tr069_set_params", job_id=82)
    started = asyncio.Event()
    release = asyncio.Event()
    calls: list[int] = []

    async def slow_handler(db, job_, olt, driver):
        calls.append(job_.id)
        started.set()
        await release.wait()
        return {"ok": True}

    async def fast_handler(db, job_, olt, driver):
        calls.append(job_.id)
        return {"ok": True}

    # Dua sesi palsu terpisah, satu per run_job.
    dbs = {81: _FakeDb(first, _olt(), _onu()),
           82: _FakeDb(second, _olt(), _onu())}
    sessions = iter([81, 82])

    @asynccontextmanager
    async def fake_session():
        yield dbs[next(sessions)]

    @asynccontextmanager
    async def fake_cli_lock(_dkey):
        yield True

    monkeypatch.setattr(worker, "SessionLocal", lambda: fake_session())
    monkeypatch.setattr(worker, "HANDLERS", {
        "onu_mode": slow_handler, "tr069_set_params": fast_handler})
    monkeypatch.setattr(worker, "build_driver", lambda olt: object())
    monkeypatch.setattr(worker, "olt_cli_lock", fake_cli_lock)
    monkeypatch.setattr(worker, "onu_write_lock", lock)

    task_first = asyncio.create_task(worker.run_job(81, 31))
    await asyncio.wait_for(started.wait(), timeout=5)
    await worker.run_job(82, 31)
    assert second.status == "pending"
    assert calls == [81]
    release.set()
    await asyncio.wait_for(task_first, timeout=5)
    assert first.status == "success"
    assert calls == [81]


# ------------------------------------------------------------------ D2

def _client(handler):
    return acs.GenieAcsClient("http://nbi.test",
                              transport=httpx.MockTransport(handler))


def _device_raw(ppp_username=None):
    raw = {
        "_id": "D476EA-F660-ZTENQCPG2G19054",
        "InternetGatewayDevice": {
            "DeviceInfo": {"SerialNumber": {"_value": "ZTENQCPG2G19054"}},
            "ManagementServer": {"ConnectionRequestURL": {
                "_value": "http://10.111.193.110:58000"}},
        },
    }
    if ppp_username is not None:
        raw["InternetGatewayDevice"]["WANDevice"] = {"1": {
            "WANConnectionDevice": {"1": {
                "WANPPPConnection": {"1": {
                    "Username": {"_value": ppp_username},
                }},
            }},
        }}
    return raw


def _ip_handler(raw):
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "ConnectionRequestURL" in url:
            return httpx.Response(200, json=[{"_id": raw["_id"]}])
        if "D476EA" in url:
            return httpx.Response(200, json=[raw])
        return httpx.Response(200, json=[])

    return handler


def test_pppoe_conflicts_only_on_positive_contradiction():
    client = _client(lambda request: httpx.Response(200, json=[]))
    assert client.pppoe_conflicts(
        "pelanggan-a", _device_raw("pelanggan-b")) is True
    assert client.pppoe_conflicts(
        "pelanggan-a", _device_raw("pelanggan-a")) is False
    # Device tanpa username termuat bukan bukti milik lain.
    assert client.pppoe_conflicts("pelanggan-a", _device_raw()) is False
    assert client.pppoe_conflicts(None, _device_raw("pelanggan-b")) is False
    assert client.pppoe_conflicts("pelanggan-a", None) is False


@pytest.mark.asyncio
async def test_ip_fallback_rejects_other_subscriber_device():
    """Satu-satunya device ber-host Management IP ini memegang
    PPPoE pelanggan lain (IP sewa berpindah): cadangan IP
    menolaknya, not mengembalikan device pelanggan lain."""
    client = _client(_ip_handler(_device_raw("pelanggan-b")))
    found = await client.find_device_id(
        "ZTEGC18DB646", "10.111.193.110",
        pppoe_username="pelanggan-a")
    assert found is None


@pytest.mark.asyncio
async def test_ip_fallback_accepts_matching_or_unknown_pppoe():
    client = _client(_ip_handler(_device_raw("pelanggan-a")))
    found = await client.find_device_id(
        "ZTEGC18DB646", "10.111.193.110",
        pppoe_username="pelanggan-a")
    assert found == "D476EA-F660-ZTENQCPG2G19054"

    # Tanpa username termuat di device, bukti IP tetap sah.
    client = _client(_ip_handler(_device_raw()))
    found = await client.find_device_id(
        "ZTEGC18DB646", "10.111.193.110",
        pppoe_username="pelanggan-a")
    assert found == "D476EA-F660-ZTENQCPG2G19054"


@pytest.mark.asyncio
async def test_verified_device_accepts_pppoe_proven_search_result():
    """Sesudah pencarian ulang, device yang terbukti lewat PPPoE
    (serial pabrik beda, Management IP has not been saved) diterima,
    sama seperti pemeriksaan akhir _verified_device."""
    stored_raw = _device_raw("pelanggan-lain")
    found_raw = _device_raw("pelanggan-a")
    found_raw["_id"] = "D476EA-F660-ZTENQCPG2G99999"
    found_raw["InternetGatewayDevice"]["ManagementServer"][
        "ConnectionRequestURL"]["_value"] = "http://10.111.193.200:58000"

    class _FakeClient:
        def __init__(self):
            self._raws = {"old-id": stored_raw, "new-id": found_raw}

        async def get_device(self, device_id, timeout=None):
            return self._raws.get(device_id)

        async def find_device_id(self, serial, mgmt_ip=None, **_kw):
            return "new-id"

        def serial_matches(self, serial, raw):
            return False

        def ip_matches(self, mgmt_ip, raw):
            return False

        def pppoe_matches(self, username, raw):
            return acs.GenieAcsClient.pppoe_matches(self, username, raw)

    onu = SimpleNamespace(
        serial_number="ZTEGC18DB646", pppoe_username="pelanggan-a",
        genieacs_device_id="old-id")
    device_id, raw = await tr069_service._verified_device(
        _FakeClient(), onu, "10.111.193.110")
    assert device_id == "new-id"
    assert raw is found_raw
