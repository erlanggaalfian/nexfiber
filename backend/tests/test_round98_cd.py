"""Putaran 98 (rotasi C job/worker + D integrasi device).

C1: dua loop heartbeat klaim (run_job dan _execute_with_heartbeat)
digabung menjadi satu loop milik run_job; jalur produksi is not lagi
menulis locked_at yang sama dua kali per-minute time limit, masa tunggu kunci
dan batas keras job tetap tertutupi heartbeat yang sama.

C2: klaim queue mendapat aging. Job pending yang menunggu
CLAIM_AGING_AFTER sejak created naik ke tier klaim pertama, jadi
ledakan job operator prioritas 100 yang datang terus-menerus tidak
menunda job berkala prioritas 200 tanpa batas.

D1: fragmen nama tipe ONU berakhir tanda hubung ("FIBERHOME-")
ditutup di semua jalur yang tersisa: validator tipe driver satu
definisi (_bounded_onu_type) kini menolak fragmen for baseinfo,
metadata SNMP, dan unconfigured; titik simpan unconfigured dan
resolusi tipe authorize menjatuhkan fragmen lama menjadi tidak
terbaca; skema authorize/replace dan validasi payload replace
menolaknya 422 di pintu masuk.

D2: sisa putaran 77. Kandidat cadangan Management IP yang lolos
only karena pohon ACS belum contains username PPP kini
di-refresh subtree WAN-nya sekali (jalur job/derive saja) lalu
diValue ulang, supaya device pelanggan lain on IP sewa yang
berpindah terbukti berkonflik alih-alih lolos bukti IP saja.

D3: SSHException paramiko di tengah perintah (channel mati) kini
meracuni sesi dan dibungkus DriverError putus-di-tengah-perintah.
Sebelumnya namanya is not masuk daftar mana pun: sesi tidak
diracuni dan is_session_refusal mengenalinya dari nama sehingga
job tulis yang gagal sebagian ditunda tanpa menghitung gagal
seolah sesi baru ditolak.
"""

import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace

import httpx
import pytest
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.dialects import postgresql

from app.core.exceptions import (
    DriverError,
    JobTimeoutError,
    SessionRefusedError,
    is_session_breaking_error,
    is_session_refusal,
    wrap_command_error,
    wrap_connect_error,
)
from app.drivers.transport.ssh import SshTransport
from app.drivers.types import UnconfiguredOnu
from app.drivers.zte_c320 import (
    _bounded_onu_type,
    _parse_onu_baseinfo,
    _parse_unconfigured,
)
from app.models.job import Job
from app.repositories import job_repo
from app.schemas.onu import AuthorizeBody, ReplaceOnuBody
from app.services import genieacs_service as acs
from app.services import onu_service, sync_service
from app.worker import main as worker

# ------------------------------------------------------------------- D1


def test_bounded_onu_type_menolak_fragmen():
    assert _bounded_onu_type("FIBERHOME-") is None
    assert _bounded_onu_type("ONU-type-eth-4-pots-2-") is None
    assert _bounded_onu_type("HG8145V5") == "HG8145V5"
    assert _bounded_onu_type("ONU-type-eth-4-pots-2-catv-0") == \
        "ONU-type-eth-4-pots-2-catv-0"
    assert _bounded_onu_type("ALL-ONT") == "ALL-ONT"
    assert _bounded_onu_type("X" * 51) is None
    assert _bounded_onu_type("tipe spasi") is None
    assert _bounded_onu_type("") is None
    assert _bounded_onu_type(None) is None


def test_parse_unconfigured_fragmen_tipe_tidak_terbaca():
    out = (
        "gpon-onu_1/2/1:1  FHTTC193ACD0  FIBERHOME-\n"
        "gpon-onu_1/2/1:2  HWTC2FB2BAB2  HG8145V5\n"
    )
    rows = {r.serial_number: r for r in _parse_unconfigured(out)}
    # Serial fragmen tetap sah (pending bisa diotorisasi dengan
    # tipe pilihan operator/katalog); tipenya tidak terbaca.
    assert rows["FHTTC193ACD0"].onu_type is None
    assert rows["HWTC2FB2BAB2"].onu_type == "HG8145V5"


def test_parse_baseinfo_fragmen_dan_gabungan_baris():
    prefix = "gpon-onu_1/6/1:2    "
    type_col = len(prefix)
    out = (
        f"{prefix}FIBERHOME-    sn      SN:FHTTC193ACD0         ready\n"
        "gpon-onu_1/6/1:3    ONU-type-et    sn      SN:HWTC2FB2BAB2"
        "         ready\n"
        + " " * type_col + "h-4-pots-2-\n"
        + " " * type_col + "catv-0\n"
    )
    rows = _parse_onu_baseinfo(out)
    # Kunci posisi (slot, port, onu_id): rak 1, slot 6, port 1.
    assert rows[(6, 1, 2)] == ("FHTTC193ACD0", None)
    # Gabungan baris lanjutan yang sah tetap utuh sesudah
    # penyatuan validator.
    assert rows[(6, 1, 3)] == (
        "HWTC2FB2BAB2", "ONU-type-eth-4-pots-2-catv-0")


@pytest.mark.asyncio
async def test_sync_unconfigured_tidak_menyimpan_fragmen(monkeypatch):
    captured = []

    class FakeDb:
        async def execute(self, stmt, *_a, **_kw):
            captured.append(stmt)
            return SimpleNamespace(rowcount=0)

        async def commit(self):
            return None

    class FakeDriver:
        async def list_unconfigured(self):
            return [UnconfiguredOnu(
                slot=1, port=2, serial_number="FHTTC193ACD0",
                onu_type="FIBERHOME-")]

        async def list_pon_ports(self):
            return [SimpleNamespace(slot=1, port=2, ifindex=100)]

    async def _noop(*_a, **_kw):
        return None

    async def _ports(_db, _olt_id):
        return {(1, 2): 7}

    monkeypatch.setattr(sync_service.olt_repo,
                        "lock_olt_for_write_phase", _noop)
    monkeypatch.setattr(sync_service, "_upsert_pon_ports", _noop)
    monkeypatch.setattr(sync_service, "_pon_ports_by_position", _ports)

    olt = SimpleNamespace(id=31, status="online", last_error=None,
                          last_sync_at=None)
    result = await sync_service.sync_unconfigured(
        FakeDb(), olt, FakeDriver())
    assert result["found"] == 1
    inserts = [s for s in captured if getattr(s, "is_insert", False)]
    assert inserts, "upsert pending is not tercatat"
    params = inserts[0].compile(
        dialect=postgresql.dialect()).params
    assert "FIBERHOME-" not in params.values()
    assert None in params.values()


def _authorize_body(**kw):
    base = dict(olt_id=31, serial_number="FHTTC193ACD0",
                customer_id="C-1", customer_name="Customer")
    base.update(kw)
    return AuthorizeBody(**base)


def test_skema_authorize_replace_menolak_tipe_fragmen():
    with pytest.raises(ValidationError):
        _authorize_body(onu_type="FIBERHOME-")
    with pytest.raises(ValidationError):
        ReplaceOnuBody(serial_number="FHTTC193ACD0",
                       onu_type="FIBERHOME-")
    assert _authorize_body(onu_type="HG8145V5").onu_type == "HG8145V5"
    assert ReplaceOnuBody(
        serial_number="FHTTC193ACD0",
        onu_type="ALL-ONT").onu_type == "ALL-ONT"


@pytest.mark.asyncio
async def test_authorize_fragmen_pending_jatuh_ke_fallback(monkeypatch):
    added = []

    class FakeDb:
        async def get(self, _model, _ident, **_kw):
            return SimpleNamespace(name="HG8145V5")

        async def scalar(self, _stmt, *_a, **_kw):
            # name saja (putaran 596): nama katalog tipe.
            return "HG8145V5"

        def add(self, obj):
            added.append(obj)

        async def flush(self):
            return None

        async def commit(self):
            return None

        async def rollback(self):
            return None

    async def _pending(_db, _body, _user):
        return SimpleNamespace(pon_port_id=7, onu_type="FIBERHOME-")

    async def _enqueue(_db, *_a, **_kw):
        return SimpleNamespace(id=99)

    monkeypatch.setattr(onu_service, "ensure_writes_allowed",
                        lambda: None)
    monkeypatch.setattr(onu_service, "_check_authorize", _pending)
    monkeypatch.setattr(onu_service.job_service, "enqueue", _enqueue)

    user = SimpleNamespace(id=5)
    job_id = await onu_service.create_and_enqueue_authorize(
        FakeDb(), _authorize_body(), user)
    assert job_id == 99
    # Fragmen pending lama tidak menjadi tipe ONU: worker jatuh
    # ke ALL-ONT, bukan perintah CLI bertipe fragmen.
    assert added[0].onu_type is None

    # Pilihan katalog tetap menang atas fragmen pending.
    added.clear()
    await onu_service.create_and_enqueue_authorize(
        FakeDb(), _authorize_body(onu_type_id=5), user)
    assert added[0].onu_type == "HG8145V5"


@pytest.mark.asyncio
async def test_validasi_payload_replace_menolak_fragmen():
    onu = SimpleNamespace(id=55, olt_id=31,
                          serial_number="HWTC2FB2BAB2")
    with pytest.raises(Exception) as excinfo:
        await onu_service._validate_job_payload(
            None, onu, "replace_onu",
            {"serial_number": "FHTTC193ACD0",
             "onu_type": "FIBERHOME-"})
    assert "ONU type is invalid" in str(excinfo.value)


# ------------------------------------------------------------------- D3


class SSHException(Exception):
    """Nama persis exception paramiko (dicek lewat nama tipe)."""


class AuthenticationException(Exception):
    """Nama persis exception paramiko (dicek lewat nama tipe)."""


def test_ssh_exception_tengah_perintah_bukan_penolakan_sesi():
    wrapped = wrap_command_error(SSHException("Socket is closed"))
    assert isinstance(wrapped, DriverError)
    assert not isinstance(wrapped, SessionRefusedError)
    assert "dropped mid-command" in str(wrapped)
    # Sesudah dibungkus, worker tidak lagi menundanya sebagai
    # penolakan sesi baru.
    assert is_session_refusal(wrapped) is False
    assert is_session_breaking_error(SSHException("x")) is True

    wrapped_auth = wrap_command_error(AuthenticationException("re-auth"))
    assert isinstance(wrapped_auth, DriverError)
    assert is_session_refusal(wrapped_auth) is False

    # Fase connect tidak berubah: nama yang sama tetap penolakan
    # sesi baru.
    refused = wrap_connect_error(SSHException("no banner"))
    assert isinstance(refused, SessionRefusedError)
    assert is_session_refusal(refused) is True


@pytest.mark.asyncio
async def test_transport_ssh_meracuni_sesi_saat_ssh_exception():
    transport = SshTransport("10.0.0.1", "user", "secret")

    class FakeConn:
        def send_command_timing(self, *_a, **_kw):
            raise SSHException("Channel closed")

        def disconnect(self):
            return None

    transport._conn = FakeConn()
    with pytest.raises(DriverError):
        await transport.send_command("show version")
    assert transport._broken is True
    assert transport._conn is None
    # Sesi teracuni tidak dipakai perintah berikutnya.
    with pytest.raises(DriverError):
        await transport.send_command("show version")


# ------------------------------------------------------------------- D2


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


def _refresh_handler(after_username, refresh_status=200):
    state = {"refreshed": False, "posts": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if request.method == "GET" and (
                request.url.path.startswith("/faults")
                or request.url.path.startswith("/tasks")):
            # Verifikasi hasil task putaran 110: tanpa fault dan
            # task refresh tidak lagi terantre.
            return httpx.Response(200, json=[])
        if request.method == "POST" and "/tasks" in url:
            state["posts"] += 1
            state["refreshed"] = True
            return httpx.Response(refresh_status, json={
                "_id": "t1", "name": "refreshObject"})
        if "ConnectionRequestURL" in url:
            return httpx.Response(
                200, json=[{"_id": "D476EA-F660-ZTENQCPG2G19054"}])
        if "D476EA" in url:
            raw = _device_raw(
                after_username if state["refreshed"] else None)
            return httpx.Response(200, json=[raw])
        return httpx.Response(200, json=[])

    return handler, state


@pytest.mark.asyncio
async def test_ip_fallback_refresh_membuktikan_konflik_pppoe():
    """Pohon awal tanpa username PPP; after refresh subtree
    WAN username pelanggan lain terbaca: kandidat ditolak,
    not diterima bukti IP saja."""
    handler, state = _refresh_handler("pelanggan-b")
    client = _client(handler)
    found = await client.find_device_id(
        "ZTEGC18DB646", "10.111.193.110",
        pppoe_username="pelanggan-a")
    assert found is None
    assert state["posts"] == 1


@pytest.mark.asyncio
async def test_ip_fallback_refresh_membuktikan_kecocokan_pppoe():
    handler, state = _refresh_handler("pelanggan-a")
    client = _client(handler)
    found = await client.find_device_id(
        "ZTEGC18DB646", "10.111.193.110",
        pppoe_username="pelanggan-a")
    assert found == "D476EA-F660-ZTENQCPG2G19054"
    assert state["posts"] == 1


@pytest.mark.asyncio
async def test_ip_fallback_refresh_gagal_tetap_bukti_ip():
    """Refresh gagal (NBI 500) not bukti kepemilikan lain:
    kandidat diValue dari pohon semula seperti perilaku lama."""
    handler, state = _refresh_handler("pelanggan-b", refresh_status=500)
    client = _client(handler)
    found = await client.find_device_id(
        "ZTEGC18DB646", "10.111.193.110",
        pppoe_username="pelanggan-a")
    assert found == "D476EA-F660-ZTENQCPG2G19054"
    assert state["posts"] == 1


@pytest.mark.asyncio
async def test_ip_fallback_tanpa_refresh_jalur_panel():
    """allow_stale_refresh False (GET panel): is not ada POST
    refresh ke CPE, bukti IP diValue apa adanya."""
    handler, state = _refresh_handler("pelanggan-b")
    client = _client(handler)
    found = await client.find_device_id(
        "ZTEGC18DB646", "10.111.193.110",
        pppoe_username="pelanggan-a", allow_stale_refresh=False)
    assert found == "D476EA-F660-ZTENQCPG2G19054"
    assert state["posts"] == 0


# ------------------------------------------------------------------- C1


def _job_stub():
    return SimpleNamespace(id=98, job_type="read_onu_status")


@pytest.mark.asyncio
async def test_execute_tanpa_loop_heartbeat_sendiri(monkeypatch):
    loops = []
    executed = []

    async def fake_heartbeat(_job_id, stop, _token=None):
        loops.append(True)
        await stop.wait()

    async def fake_execute(_db, _job, _olt, _token=None):
        executed.append(True)

    monkeypatch.setattr(worker, "_heartbeat_loop", fake_heartbeat)
    monkeypatch.setattr(worker, "_execute", fake_execute)

    await worker._execute_with_heartbeat(
        None, _job_stub(), None, None, heartbeat=False)
    assert executed == [True]
    assert loops == []

    # Pemanggil langsung lama tetap mendapat loopnya sendiri.
    await worker._execute_with_heartbeat(None, _job_stub(), None, None)
    assert loops == [True]


@pytest.mark.asyncio
async def test_execute_heartbeat_false_batas_keras_tetap(monkeypatch):
    async def slow_execute(_db, _job, _olt, _token=None):
        await asyncio.sleep(5)

    monkeypatch.setattr(worker, "_execute", slow_execute)
    monkeypatch.setattr(worker, "JOB_TIMEOUT_S", 0.05)
    with pytest.raises(JobTimeoutError, match="time limit"):
        await worker._execute_with_heartbeat(
            None, _job_stub(), None, None, heartbeat=False)


class _FakeDb:
    def __init__(self, job, olt, onu):
        self._job = job
        self._olt = olt
        self._onu = onu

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
        return None

    async def rollback(self):
        return None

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


@pytest.mark.asyncio
async def test_run_job_satu_loop_heartbeat(monkeypatch):
    job = SimpleNamespace(
        id=98, job_type="read_onu_status", status="running",
        attempts=1, max_attempts=3, olt_id=31, onu_id=55,
        started_at=datetime.now(UTC), finished_at=None,
        duration_ms=None, error_message=None, error_code=None,
        locked_at=None, locked_by=None, run_after=None,
        result=None, created_by=None, created_at=datetime.now(UTC),
        payload={},
    )
    olt = SimpleNamespace(id=31, deleted_at=None, is_active=True,
                          status="online", last_error=None,
                          host="10.0.0.1", cli_port=22, snmp_port=161)
    onu = SimpleNamespace(id=55, olt_id=31)
    db = _FakeDb(job, olt, onu)
    loops = []

    async def counting_heartbeat(_job_id, stop, _token=None):
        loops.append(True)
        await stop.wait()

    async def handler(_db, _job, _olt, _driver):
        return {"ok": True}

    @asynccontextmanager
    async def fake_session():
        yield db

    monkeypatch.setattr(worker, "SessionLocal", lambda: fake_session())
    monkeypatch.setattr(worker, "HANDLERS", {"read_onu_status": handler})
    monkeypatch.setattr(worker, "build_driver", lambda _olt: object())
    monkeypatch.setattr(worker, "_heartbeat_loop", counting_heartbeat)

    await worker.run_job(98, 31, job.started_at)
    assert job.status == "success"
    # Satu loop untuk seluruh run_job: loop kedua di
    # _execute_with_heartbeat sudah digabung.
    assert loops == [True]


# ------------------------------------------------------------------- C2


def test_claim_order_tier_aging_lalu_prioritas():
    # Putaran 279 E: urutan CASE lama diganti dua statement
    # berurutan indeks dengan semantik yang sama. Tier aged
    # FIFO (created_at, priority, id) dinilai lebih dulu,
    # tier muda (priority, id) sesudahnya; tidak ada CASE di
    # ORDER BY mana pun supaya indeks parsial pending bisa
    # melayani urutannya.
    now = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)
    aged_stmt, young_stmt = job_repo._claim_stmts(now)
    aged_sql = str(aged_stmt.compile(dialect=postgresql.dialect()))
    young_sql = str(young_stmt.compile(dialect=postgresql.dialect()))
    aged_order = aged_sql.split("ORDER BY", 1)[1]
    assert "CASE WHEN" not in aged_order
    # Putaran 107 C2: tier aged diurutkan FIFO (created_at)
    # sebelum prioritas, supaya job 200 tua tidak dilompati job
    # 100 yang baru menua; prioritas sebelum id di tier muda.
    assert aged_order.index("jobs.created_at") \
        < aged_order.index("jobs.priority") \
        < aged_order.index("jobs.id")
    assert "jobs.created_at <=" in aged_sql
    young_order = young_sql.split("ORDER BY", 1)[1]
    assert "CASE WHEN" not in young_order
    assert young_order.index("jobs.priority") \
        < young_order.index("jobs.id")
    assert "jobs.created_at >" in young_sql
    assert job_repo.CLAIM_AGING_AFTER.total_seconds() == 600


@pytest.mark.asyncio
async def test_claim_next_memakai_urutan_aging():
    captured = []

    class FakeDb:
        async def execute(self, stmt, *_a, **_kw):
            captured.append(stmt)
            return SimpleNamespace(
                scalars=lambda: [],
                scalar_one_or_none=lambda: None,
                rowcount=0)

        async def commit(self):
            return None

    job = await job_repo.claim_next(FakeDb(), "worker-test")
    assert job is None
    # Putaran 279 E: dua statement klaim (aged lalu muda),
    # keduanya FOR UPDATE tanpa urutan CASE.
    claim_sqls = [str(s.compile(dialect=postgresql.dialect()))
                  for s in captured
                  if "FOR UPDATE" in str(s.compile(
                      dialect=postgresql.dialect()))]
    assert len(claim_sqls) == 2
    for claim_sql in claim_sqls:
        assert "CASE WHEN" not in claim_sql.split("ORDER BY", 1)[1]
