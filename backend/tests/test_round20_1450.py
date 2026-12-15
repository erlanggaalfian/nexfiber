"""Putaran 20 (jalan 14:50): rotasi C (job/worker) + D (integrasi device).

Cacat yang ditutup:
1. sync_olt_metrics menandai OLT online palsu saat semua bacaan device
   gagal, karena fase metadata DB-only dihitung bukti device.
2. Kunci baris OLT FOR UPDATE dari recheck worker ditahan sampai commit
   pertama handler, menahan enqueue dan job baca paralel.
3. Batas penundaan 30-minute time limit berbasis created_at menghukum queue tulis
   sah (bulk 200 ONU); kini berbasis progres queue.
4. snmp_version=1 diterima API tetapi diabaikan semua jalur SNMP.
5. Exception pysnmp mentah lolos dari bulkwalk tanpa bungkus DriverError.
6. Fase SNMP sync_olt_metrics melewati kunci SNMP per OLT.
7. Scrub result sensitif berjalan harian, not per jam seperti janjinya.
8. Job interval pertama jalan after satu interval penuh pasca-restart.
9. Debounce diagnostik per ONU is not atomik antartransaksi.
10. Walk SNMP only mendeteksi halaman identik persis; halaman berputar
    dan tooBig is not ditangani.
11. LIVE/sampel membaca subtree PON penuh per permintaan; kini GET daun.
"""

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from app.core.db import SessionLocal, engine
from app.core.exceptions import DriverError
from app.core.security import encrypt_secret
from app.drivers.transport.snmp import SnmpTransport
from app.models.job import Job
from app.models.olt import Olt, PonPort
from app.models.onu import Onu
from app.models.user import User
from app.services import housekeeping_service, sync_service
from app.services.onu_traffic_service import _walk_octets
from app.worker import main as worker_main
from app.worker.schedules import start_scheduler


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


# --- 1. metrik tidak menandai online palsu -----------------------------------

class _EmptyResult:
    rowcount = 0

    def __iter__(self):
        return iter(())

    def scalars(self):
        return iter(())

    def all(self):
        return []


class _MetricsDb:
    async def execute(self, _stmt):
        return _EmptyResult()

    async def scalar(self, _stmt):
        return None

    def add(self, _obj):
        pass

    async def commit(self):
        pass

    async def rollback(self):
        pass


class _MetricsOlt:
    id = 8
    status = "unreachable"
    last_sync_at = None
    last_error = "galat lama"
    cpu_pct = ram_pct = temperature_c = uptime_seconds = software_version = None
    sys_name = sys_location = None
    cards: list = []
    uplink_ports: list = []
    health_cli_at = health_snmp_at = None


class _AllFailDriver:
    async def fetch_inventory(self):
        raise DriverError("CLI mati")

    async def fetch_optical(self, _slot, _port):
        raise DriverError("SNMP mati")

    async def fetch_provisioning(self):
        raise DriverError("SNMP mati")

    async def fetch_health(self):
        raise DriverError("SNMP mati")

    async def list_pon_ports(self):
        raise DriverError("SNMP mati")


async def test_metrics_semua_fase_gagal_tidak_menandai_online():
    # Kontrak putaran 44 C-P4: semua fase gagal berarti job failed
    # (DriverError), bukan success kosong; OLT tetap tidak ditandai
    # online dan penanda lama tidak ditimpa.
    olt = _MetricsOlt()
    with pytest.raises(DriverError):
        await sync_service.sync_olt_metrics(_MetricsDb(), olt, _AllFailDriver())
    assert olt.status == "unreachable"
    assert olt.last_error == "galat lama"
    assert olt.last_sync_at is None


class _InventoryOkDriver(_AllFailDriver):
    async def fetch_inventory(self):
        from app.drivers.base import OltInventory

        return OltInventory(onus=[], vlan_ids=[])


async def test_metrics_inventaris_saja_sukses_menandai_ok():
    # Inventaris CLI yang terbaca adalah bukti device walau tidak ada
    # ONU yang berubah dan semua fase SNMP failed.
    olt = _MetricsOlt()
    out = await sync_service.sync_olt_metrics(_MetricsDb(), olt, _InventoryOkDriver())
    assert out["olt_marked_ok"] is True
    assert olt.status == "online"


# --- 3. tenggat penundaan berbasis progres -----------------------------------

class _DeferDb:
    def __init__(self, last_finished):
        self._last = last_finished

    async def scalar(self, _stmt):
        return self._last


async def test_defer_expired_mengikuti_progres_antrean():
    now = datetime.now(UTC)
    job = SimpleNamespace(id=99, olt_id=8, created_at=now - timedelta(minutes=31))
    # Job tulis terakhir selesai 5 menit lalu: queue bergerak, job
    # berumur 31 menit tidak kedaluwarsa.
    db = _DeferDb(now - timedelta(minutes=5))
    assert await worker_main._defer_expired(db, job, worker_main.WRITE_CLI_JOBS) is False
    # Tanpa progres 31 menit: kedaluwarsa.
    db = _DeferDb(now - timedelta(minutes=31))
    assert await worker_main._defer_expired(db, job, worker_main.WRITE_CLI_JOBS) is True
    # Belum pernah ada job sekelas selesai: umur job yang menentukan.
    db = _DeferDb(None)
    assert await worker_main._defer_expired(db, job, worker_main.WRITE_CLI_JOBS) is True


# --- 4+5+10. transport SNMP ---------------------------------------------------

class _FakeOid:
    def __init__(self, s):
        self._s = s

    def __str__(self):
        return self._s


def _fake_engine(monkeypatch):
    class FakeDispatcher:
        def closeDispatcher(self):
            pass

    class FakeEngine:
        def __init__(self):
            self.transportDispatcher = FakeDispatcher()

    monkeypatch.setattr("app.drivers.transport.snmp.SnmpEngine", FakeEngine)
    monkeypatch.setattr("app.drivers.transport.snmp.UdpTransportTarget", lambda *_a, **_k: None)


async def test_bulkwalk_exception_pysnmp_dibungkus_driver_error(monkeypatch):
    _fake_engine(monkeypatch)

    async def boom(*_a, **_k):
        raise ValueError("BER rusak")

    monkeypatch.setattr("app.drivers.transport.snmp.bulkCmd", boom)
    t = SnmpTransport("10.0.0.1", "public", 161)
    with pytest.raises(DriverError):
        await t.bulkwalk("1.3.6.1.2.1.1.1")


async def test_bulkwalk_halaman_berputar_gagal_cepat(monkeypatch):
    _fake_engine(monkeypatch)
    calls = {"n": 0}

    async def rotating(*_a, **_k):
        calls["n"] += 1
        return (None, 0, 0, [[(_FakeOid("1.3.6.1.2.1.1.1.1"), "a")],
                             [(_FakeOid("1.3.6.1.2.1.1.1.2"), "b")]])

    monkeypatch.setattr("app.drivers.transport.snmp.bulkCmd", rotating)
    t = SnmpTransport("10.0.0.1", "public", 161)
    with pytest.raises(DriverError):
        await t.bulkwalk("1.3.6.1.2.1.1.1")
    assert calls["n"] <= 3


async def test_bulkwalk_toobig_mencoba_repetitions_kecil(monkeypatch):
    _fake_engine(monkeypatch)
    reps = []

    async def fake_bulk(*args, **_k):
        reps.append(args[5])
        if len(reps) == 1:
            return (None, 1, 0, [])  # tooBig
        if len(reps) == 2:
            return (None, 0, 0, [[(_FakeOid("1.3.6.1.2.1.1.1.0"), "hello")]])
        # Akhir walk agen nyata: varbind exception EndOfMibView
        # (putaran 140 D3), bukan halaman kosong.
        from pysnmp.hlapi.asyncio import EndOfMibView

        return (None, 0, 0, [[(_FakeOid("1.3.6.1.2.1.1.1.0"), EndOfMibView())]])

    monkeypatch.setattr("app.drivers.transport.snmp.bulkCmd", fake_bulk)
    t = SnmpTransport("10.0.0.1", "public", 161)
    rows = await t.bulkwalk("1.3.6.1.2.1.1.1")
    assert rows == [("1.3.6.1.2.1.1.1.0", "hello")]
    assert reps[0] == 25 and reps[1] == 5


async def test_snmp_v1_memakai_nextcmd(monkeypatch):
    _fake_engine(monkeypatch)
    t = SnmpTransport("10.0.0.1", "public", 161, "1")
    assert t._auth.mpModel == 0
    pages = [
        (None, 0, 0, [[(_FakeOid("1.3.6.1.2.1.1.1.1"), "a")]]),
        (None, 0, 0, [[(_FakeOid("1.3.6.1.2.1.1.1.2"), "b")]]),
        (None, 0, 0, [[(_FakeOid("1.3.6.1.2.1.1.2.0"), "di luar subtree")]]),
    ]

    async def fake_next(*_a, **_k):
        return pages.pop(0)

    monkeypatch.setattr("app.drivers.transport.snmp.nextCmd", fake_next)
    rows = await t.bulkwalk("1.3.6.1.2.1.1.1")
    assert rows == [("1.3.6.1.2.1.1.1.1", "a"), ("1.3.6.1.2.1.1.1.2", "b")]


def test_build_driver_meneruskan_snmp_version():
    from app.drivers.factory import build_driver

    olt = Olt(name="v1", host="10.0.0.9", vendor="zte", model="C320",
              cli_username="u", cli_password_enc=encrypt_secret("p"),
              snmp_community_enc=encrypt_secret("public"), snmp_version="1")
    driver = build_driver(olt)
    assert driver._snmp._version == "1"
    assert driver._snmp._auth.mpModel == 0


# --- 11. GET daun untuk counter LIVE/sampel -----------------------------------

class Counter64(int):
    """Counter pysnmp sungguhan mendukung int()/==; fake
    ber-__str__ saja tertinggal disiplin _snmp_int (301 D7)."""


class _FakeSnmpGet:
    def __init__(self, get_value):
        self._get_value = get_value
        self.walked = False

    async def get(self, _oid):
        return self._get_value

    async def bulkwalk(self, prefix, stop_oid=None):
        self.walked = True
        return [(f"{prefix}.7", Counter64(999))]


async def test_walk_octets_get_daun_dulu():
    snmp = _FakeSnmpGet(Counter64(12345))
    assert await _walk_octets(snmp, "1.3.6.1.4.1.999", 268501248, 7) == (12345, 64)
    assert snmp.walked is False
    # GET tanpa instance: jatuh ke bulkwalk PON.
    snmp = _FakeSnmpGet(None)
    assert await _walk_octets(snmp, "1.3.6.1.4.1.999", 268501248, 7) == (999, 64)
    assert snmp.walked is True


async def test_snmp_get_exception_varbind_none(monkeypatch):
    _fake_engine(monkeypatch)

    class EndOfMibView:
        pass

    async def fake_get(*_a, **_k):
        return (None, 0, 0, [[(_FakeOid("1.3.6.1.2.1.1.1.0"), EndOfMibView())]])

    monkeypatch.setattr("app.drivers.transport.snmp.getCmd", fake_get)
    t = SnmpTransport("10.0.0.1", "public", 161)
    assert await t.get("1.3.6.1.2.1.1.1.0") is None


# --- 8. scheduler: jalan pertama + scrub per jam -------------------------------

async def test_scheduler_jalan_pertama_dan_scrub():
    scheduler = start_scheduler({})
    try:
        jobs = scheduler.get_jobs()
        by_func = {}
        for j in jobs:
            by_func.setdefault(getattr(j.func, "__name__", ""), []).append(j)
        assert "scrub_sensitive_results" in by_func
        scrub = by_func["scrub_sensitive_results"][0]
        assert scrub.next_run_time is not None
        assert scrub.next_run_time <= datetime.now(UTC) + timedelta(minutes=3)
        interval_first = [
            j for j in jobs
            if getattr(j.func, "__name__", "") == "enqueue_for_active_olts"
        ]
        assert interval_first
        for j in interval_first:
            if j.args and j.args[0] in (
                    "sync_onu_status", "sync_onu_metadata", "sync_unconfigured",
                    "sample_onu_traffic", "sync_olt_metrics", "save_olt_config"):
                assert j.next_run_time is not None
                assert j.next_run_time <= datetime.now(UTC) + timedelta(minutes=3), j.args
    finally:
        scheduler.shutdown(wait=False)


# --- 2+6+7+9. perilaku DB (Postgres) -------------------------------------------

async def _seed_olt(db, tag: str) -> tuple[User, Olt]:
    user = User(username=f"r20_{tag}", full_name="r20", password_hash="x", role="admin")
    db.add(user)
    await db.flush()
    # Host dari seluruh tag (putaran 180 F): bentuk lama hanya
    # memakai 4 digit hex pertama (ruang 65 ribu) dengan cli_port
    # bawaan tetap, dan baris seed tidak pernah dibersihkan,
    # sehingga tabrakan uq_olt_host_cliport menumpuk menjadi
    # flake seed. Tiga oktet dari 8 digit hex (ruang 16,7 juta)
    # plus cli_port turunan tag penuh, pola seed tes lain.
    n = int(tag, 16)
    host = f"10.{(n >> 16) & 255}.{(n >> 8) & 255}.{n & 255 or 9}"
    olt = Olt(name=f"OLT-{tag}", host=host, vendor="zte", model="C320",
              cli_port=20000 + n % 40000,
              owner_id=user.id, cli_username="u",
              cli_password_enc=encrypt_secret("p"),
              snmp_community_enc=encrypt_secret("public"),
              pon_port_count=16, max_onu_per_port=128)
    db.add(olt)
    await db.commit()
    await db.refresh(olt)
    return user, olt


async def test_seed_tag_beda_ekor_tidak_bertabrakan():
    # Putaran 180 F: dua tag yang hanya berbeda pada 4 digit hex
    # terakhir dulu menghasilkan pasangan (host, cli_port) yang
    # sama persis (host dari 4 digit pertama, port bawaan tetap)
    # dan seed kedua meledak uq_olt_host_cliport. Baris seed
    # tidak pernah dibersihkan antar-jalan suite, jadi tabrakan
    # itu menumpuk menjadi flake.
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    base = uuid.uuid4().hex[:8]
    tag2 = base[:4] + f"{(int(base[4:], 16) + 1) % 0x10000:04x}"
    seeded = []
    try:
        async with SessionLocal() as db:
            user1, olt1 = await _seed_olt(db, base)
            seeded.append((user1.id, olt1.id))
            user2, olt2 = await _seed_olt(db, tag2)
            seeded.append((user2.id, olt2.id))
            assert (str(olt1.host), olt1.cli_port) != \
                (str(olt2.host), olt2.cli_port)
    finally:
        from sqlalchemy import delete

        async with SessionLocal() as db:
            for user_id, olt_id in seeded:
                await db.execute(delete(Olt).where(Olt.id == olt_id))
                await db.execute(delete(User).where(User.id == user_id))
            await db.commit()


async def test_kunci_baris_olt_lepas_sebelum_handler(monkeypatch):
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    async with SessionLocal() as db:
        _user, olt = await _seed_olt(db, tag)
        token = datetime.now(UTC)
        job = Job(job_type="sync_unconfigured", olt_id=olt.id, status="running",
                  started_at=token, locked_at=token, run_after=token,
                  attempts=1, max_attempts=3,
                  payload={}, result=None, priority=100)
        db.add(job)
        await db.commit()
        await db.refresh(job)
        job_id, olt_id = job.id, olt.id

    probe: dict = {}

    async def probe_handler(db, job, olt, driver):
        # Sesi lain mengambil kunci baris OLT NOWAIT: berhasil hanya bila
        # kunci recheck worker sudah lepas sebelum handler jalan.
        async with SessionLocal() as other:
            try:
                await other.execute(
                    text("SELECT id FROM olts WHERE id = :id FOR UPDATE NOWAIT"),
                    {"id": olt.id})
                probe["lock_free"] = True
            except Exception:
                probe["lock_free"] = False
            await other.rollback()
        return {"ok": True}

    monkeypatch.setitem(worker_main.HANDLERS, "sync_unconfigured", probe_handler)
    await worker_main.run_job(job_id, olt_id, token)
    assert probe.get("lock_free") is True
    async with SessionLocal() as db:
        done = await db.get(Job, job_id)
        assert done.status == "success"


async def test_scrub_mengosongkan_result_sensitif_tua():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    async with SessionLocal() as db:
        _user, olt = await _seed_olt(db, tag)
        old = Job(job_type="read_onu_running_config", olt_id=olt.id, status="success",
                  run_after=datetime.now(UTC),
                  finished_at=datetime.now(UTC) - timedelta(hours=2),
                  payload={}, result={"running_config": "rahasia", "view": "running"})
        fresh = Job(job_type="read_onu_running_config", olt_id=olt.id, status="success",
                    run_after=datetime.now(UTC),
                    finished_at=datetime.now(UTC) - timedelta(minutes=10),
                    payload={}, result={"running_config": "segar"})
        db.add_all([old, fresh])
        await db.commit()
        old_id, fresh_id = old.id, fresh.id
    async with SessionLocal() as db:
        scrubbed = await housekeeping_service.scrub_sensitive_job_results(db)
    assert scrubbed >= 1
    async with SessionLocal() as db:
        old = await db.get(Job, old_id)
        fresh = await db.get(Job, fresh_id)
        assert "running_config" not in (old.result or {})
        assert old.result.get("view") == "running"
        assert (fresh.result or {}).get("running_config") == "segar"


async def test_diagnostik_konkuren_view_sama_satu_job():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    from app.services import onu_service

    tag = uuid.uuid4().hex[:8]
    async with SessionLocal() as db:
        user, olt = await _seed_olt(db, tag)
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        db.add(pon)
        await db.flush()
        onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=3,
                  serial_number=f"R20{tag.upper()}", config_state="success",
                  status="online")
        db.add(onu)
        await db.commit()
        serial, user_id = onu.serial_number, user.id

    async def ask(view):
        async with SessionLocal() as db:
            u = await db.get(User, user_id)
            try:
                return ("ok", await onu_service.enqueue_diagnostic(db, serial, view, u))
            except Exception as exc:  # ConflictError untuk view berbeda
                return ("err", type(exc).__name__)

    results = await asyncio.gather(ask("status"), ask("status"))
    assert results[0][0] == results[1][0] == "ok"
    assert results[0][1] == results[1][1]
    other = await ask("software")
    assert other[0] == "err"
