"""Putaran 22 (area A API + B lapisan data).

Temuan yang ditutup:
- Shutdown worker/API is not menutup pool DB: listener dibatalkan di
  tengah remove_listener, is not ada engine.dispose(), sehingga log
  deploy contains connection_lost asyncpg.
- Oper-state PON ditulis satu UPDATE per port tiap 60 seconds tanpa
  penjaga perubahan.
- Total log aktivitas dari count terpisah bisa drift dari barisnya.
- VoipProfileOut.onu_count selalu 0 (tidak pernah dihitung).
- offset menerima BIGINT_MAX, filter multi-id menerima 0 diam-diam,
  dan sejumlah batas skema belum selaras.
- Tiga cek sempit contains entitas penuh only for satu kolom.
"""

import asyncio
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError
from sqlalchemy import delete, select, text
from sqlalchemy.dialects import postgresql

from app.core.db import SessionLocal, engine
from app.core.exceptions import ConflictError, ValidationAppError
from app.core.security import create_access_token
from app.main import _lifespan, app
from app.models.activity_log import ActivityLog
from app.models.job import Job
from app.models.speed_profile import SpeedProfile
from app.models.splitter import Splitter
from app.models.user import User
from app.models.zone import Zone
from app.repositories import activity_log_repo, onu_repo
from app.schemas.auth import SetupRequest
from app.schemas.graph_data import GraphRetention
from app.schemas.network_masters import VoipProfileOut
from app.schemas.olt import PonPortUpdate
from app.services import master_data_service, onu_service, speed_profile_service, sync_service, vlan_service
from app.worker import main as worker_main


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


# --- 1. Shutdown bersih -------------------------------------------------------


class _FakeDriverConn:
    def __init__(self):
        self.removed = False
        self.remove_completed = False

    async def add_listener(self, _channel, _cb):
        pass

    def add_termination_listener(self, _cb):
        pass

    async def remove_listener(self, _channel, _cb):
        self.removed = True
        await asyncio.sleep(0.05)
        self.remove_completed = True

    def remove_termination_listener(self, _cb):
        pass


class _FakeConn:
    def __init__(self, driver_conn):
        self._driver_conn = driver_conn

    async def get_raw_connection(self):
        return SimpleNamespace(driver_connection=self._driver_conn)


class _FakeEngine:
    def __init__(self, driver_conn):
        self._driver_conn = driver_conn
        self.disposed = False

    def connect(self):
        driver_conn = self._driver_conn

        class _CM:
            async def __aenter__(self):
                return _FakeConn(driver_conn)

            async def __aexit__(self, *_exc):
                return False

        return _CM()

    async def dispose(self):
        self.disposed = True


async def test_listener_stop_selesai_tanpa_cancel(monkeypatch):
    driver_conn = _FakeDriverConn()
    monkeypatch.setattr(worker_main, "engine", _FakeEngine(driver_conn))
    wake, stop = asyncio.Event(), asyncio.Event()
    task = asyncio.create_task(worker_main._listen_job_notifications(wake, stop))
    await asyncio.sleep(0.05)
    stop.set()
    await asyncio.wait_for(task, timeout=2)
    assert not task.cancelled()
    assert driver_conn.remove_completed


async def test_run_menunggu_pembersihan_listener(monkeypatch):
    cleaned = False

    async def fake_listener(_wake, stop):
        nonlocal cleaned
        await stop.wait()
        await asyncio.sleep(0.05)
        cleaned = True

    async def noop(*_a, **_k):
        return None

    monkeypatch.setattr(worker_main, "_listen_job_notifications", fake_listener)
    monkeypatch.setattr(worker_main, "claim_one", noop)
    monkeypatch.setattr(worker_main, "release_stale", noop)
    monkeypatch.setattr(worker_main, "heartbeat", noop)
    stop = asyncio.Event()
    task = asyncio.create_task(worker_main.run(stop))
    await asyncio.sleep(0.05)
    stop.set()
    await asyncio.wait_for(task, timeout=3)
    assert cleaned


async def test_worker_main_dispose_engine(monkeypatch):
    fake_engine = _FakeEngine(_FakeDriverConn())
    scheduler = SimpleNamespace(shutdown_calls=[])
    scheduler.shutdown = lambda wait=False: scheduler.shutdown_calls.append(wait)

    class _SessionCM:
        async def __aenter__(self):
            return object()

        async def __aexit__(self, *_exc):
            return False

    async def fake_run(_stop):
        # Beri task pemimpin scheduler kesempatan jalan seperti
        # loop produksi yang terus meng-await.
        await asyncio.sleep(0.05)

    async def fake_advanced(_db):
        return {}

    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def fake_leadership():
        async def verify():
            return True

        yield True, verify

    monkeypatch.setattr(worker_main, "engine", fake_engine)
    monkeypatch.setattr(worker_main, "run", fake_run)
    monkeypatch.setattr(
        worker_main, "scheduler_leadership_session", fake_leadership)
    monkeypatch.setattr(worker_main, "start_scheduler", lambda _a: scheduler)
    monkeypatch.setattr(worker_main, "SessionLocal", lambda: _SessionCM())
    monkeypatch.setattr("app.services.olt_service.get_advanced_settings", fake_advanced)
    await worker_main.main()
    assert fake_engine.disposed
    assert scheduler.shutdown_calls == [False]


async def test_lifespan_api_dispose_engine(monkeypatch):
    fake_engine = _FakeEngine(_FakeDriverConn())
    monkeypatch.setattr("app.main.engine", fake_engine)
    async with _lifespan(app):
        pass
    assert fake_engine.disposed


# --- 2. Oper-state batching ---------------------------------------------------


class _FakeDb:
    def __init__(self, rowcounts):
        self.statements = []
        self._rowcounts = list(rowcounts)

    async def execute(self, stmt):
        self.statements.append(stmt)
        # Query job pon_port_admin aktif (putaran 202) membaca
        # payload lewat scalars(); rowcount hanya untuk UPDATE.
        if str(stmt).startswith("UPDATE"):
            return SimpleNamespace(
                rowcount=self._rowcounts.pop(0) if self._rowcounts else 0)
        return SimpleNamespace(
            rowcount=0,
            scalars=lambda: SimpleNamespace(all=lambda: []),
            all=lambda: [])


async def test_oper_state_satu_update_per_kelompok():
    async def fetch():
        return {(1, 1): "up", (1, 2): "up", (1, 3): "down", (1, 4): "down"}

    db = _FakeDb([1, 2])
    written = await sync_service._refresh_pon_oper_states(
        db, SimpleNamespace(id=7), SimpleNamespace(fetch_pon_oper_states=fetch))
    updates = [s for s in db.statements if str(s).startswith("UPDATE")]
    assert len(updates) == 2
    assert written == 3
    for stmt in updates:
        sql = str(stmt.compile(dialect=postgresql.dialect()))
        assert "IS DISTINCT FROM" in sql


async def test_oper_state_kosong_tidak_menulis():
    async def fetch():
        return {}

    db = _FakeDb([])
    written = await sync_service._refresh_pon_oper_states(
        db, SimpleNamespace(id=7), SimpleNamespace(fetch_pon_oper_states=fetch))
    assert written == 0
    assert [s for s in db.statements if str(s).startswith("UPDATE")] == []
    # Driver tanpa metode: dilewati diam-diam seperti sebelumnya.
    assert await sync_service._refresh_pon_oper_states(
        db, SimpleNamespace(id=7), SimpleNamespace()) == 0


# --- 3. Window count log aktivitas (Postgres) ---------------------------------


async def test_activity_total_dari_snapshot_yang_sama():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    action = f"r22_{tag}"
    async with SessionLocal() as db:
        for i in range(5):
            db.add(ActivityLog(created_at=datetime.now(UTC), action=action,
                               entity_type="test", entity_id=str(i), success=True))
        await db.commit()
    try:
        async with SessionLocal() as db:
            rows, total = await activity_log_repo.search(
                db, None, q=None, olt_id=None, user_id=None,
                actions=[action], page=1, size=2)
            assert total == 5
            assert len(rows) == 2
            # Putaran 39 (E-06): baris repo 7 kolom (log, username, OLT,
            # serial, kepala raw_command, kepala raw_output, has_raw);
            # kolom total window tetap dipotong dari baris.
            assert all(len(r) == 7 for r in rows)
            rows3, total3 = await activity_log_repo.search(
                db, None, q=None, olt_id=None, user_id=None,
                actions=[action], page=3, size=2)
            assert (len(rows3), total3) == (1, 5)
            # Halaman kosong di offset > 0: total jatuh ke count terpisah.
            rows4, total4 = await activity_log_repo.search(
                db, None, q=None, olt_id=None, user_id=None,
                actions=[action], page=4, size=2)
            assert (rows4, total4) == ([], 5)
            # count_total=False tetap tidak menghitung.
            _rows, total0 = await activity_log_repo.search(
                db, None, q=None, olt_id=None, user_id=None,
                actions=[action], page=1, size=2, count_total=False)
            assert total0 == 0
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(ActivityLog).where(ActivityLog.action == action))
            await db.commit()


# --- 4. VoIP onu_count --------------------------------------------------------


def test_voip_out_tanpa_onu_count():
    assert "onu_count" not in VoipProfileOut.model_fields


# --- 5. Batas masukan ----------------------------------------------------------


def test_offset_dan_serial_terbatas_di_openapi():
    spec = app.openapi()
    jobs = spec["paths"]["/api/jobs"]["get"]["parameters"]
    offset = next(p for p in jobs if p["name"] == "offset")
    assert offset["schema"]["maximum"] == 1_000_000
    pending = spec["paths"]["/api/onus/pending"]["get"]["parameters"]
    poffset = next(p for p in pending if p["name"] == "offset")
    assert poffset["schema"]["maximum"] == 1_000_000
    serial = spec["paths"]["/api/onus/{serial}"]["get"]["parameters"]
    sp = next(p for p in serial if p["name"] == "serial")
    assert sp["schema"]["maxLength"] == 50
    taken = spec["paths"]["/api/onus/customer-id-taken"]["get"]["parameters"]
    cid = next(p for p in taken if p["name"] == "customer_id")
    assert cid["schema"]["maxLength"] == 50


async def test_offset_di_atas_plafon_422():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    async with SessionLocal() as db:
        sup = User(username=f"r22_{tag}", full_name="s", password_hash="x",
                   role="superadmin")
        db.add(sup)
        await db.commit()
        await db.refresh(sup)
    try:
        headers = {"Authorization": f"Bearer {create_access_token(sup.id, sup.role)}"}
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
            r = await c.get("/api/jobs", params={"offset": 1_000_001}, headers=headers)
            assert r.status_code == 422
            r = await c.get("/api/jobs", params={"offset": 1_000_000}, headers=headers)
            assert r.status_code == 200
            r = await c.get(f"/api/onus/{'X' * 51}", headers=headers)
            assert r.status_code == 422
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(ActivityLog).where(ActivityLog.user_id == sup.id))
            await db.execute(delete(User).where(User.id == sup.id))
            await db.commit()


async def test_filter_id_nol_ditolak(monkeypatch):
    async def fake_search(*_a, **_k):
        return [], 0

    monkeypatch.setattr(onu_repo, "search", fake_search)
    user = User(id=1, username="r22", full_name="r22", password_hash="x",
                role="superadmin")
    for kwargs in ({"vlan_ids": ["0"]}, {"zone_ids": ["0"]},
                   {"splitter_ids": ["0"]}, {"download_speed_profile_ids": ["0"]}):
        with pytest.raises(ValidationAppError):
            await onu_service.search_onus(
                None, user, q=None, sort="serial", page=1, size=10, **kwargs)
    # "007" tetap sah sebagai 7, "none" tetap sah. Putaran 70:
    # filter master eksplisit divalidasi keberadaannya, jadi DB
    # palsu menjawab VLAN 7 ditemukan (splitter "none" tanpa query).
    class _Db:
        async def execute(self, stmt):
            return iter([("VLAN", 7)])

    rows, total = await onu_service.search_onus(
        _Db(), user, q=None, sort="serial", page=1, size=10,
        vlan_ids=["007"], splitter_ids=["none"])
    assert (rows, total) == ([], 0)


def test_batas_skema_selaras():
    with pytest.raises(ValidationError):
        GraphRetention(traffic=8, signal=0)
    assert GraphRetention(traffic=30, signal=180).traffic == 30
    with pytest.raises(ValidationError):
        PonPortUpdate(admin_state="on")
    with pytest.raises(ValidationError):
        PonPortUpdate(range_m=-1)
    with pytest.raises(ValidationError):
        PonPortUpdate(range_m=100001)
    assert PonPortUpdate(admin_state="enabled", range_m=20000).range_m == 20000
    with pytest.raises(ValidationError) as exc:
        SetupRequest(username="r22user", full_name="R22", password="password-1",
                     password_confirm="a" * 129)
    assert any(e["loc"] == ("password_confirm",) and e["type"] == "string_too_long"
               for e in exc.value.errors())


# --- 6. Cek sempit tanpa entitas penuh (Postgres) ------------------------------


async def test_pending_push_ids_dan_cek_nama():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    vlan_a, vlan_b = 900000 + int(tag[:4], 16), 910000 + int(tag[:4], 16)
    job_ids: list[int] = []
    profile_id = zone_id = splitter_id = owner_id = None
    async with SessionLocal() as db:
        owner = User(username=f"r22o_{tag}", full_name="o", password_hash="x",
                     role="admin")
        db.add(owner)
        await db.commit()
        await db.refresh(owner)
        owner_id = owner.id
        zone = Zone(owner_id=owner.id, name=f"Zone-{tag}")
        db.add(zone)
        await db.commit()
        await db.refresh(zone)
        zone_id = zone.id
        splitter = Splitter(zone_id=zone.id, name=f"ODP {tag} A", type="odp")
        profile = SpeedProfile(name=f"SMARTOLT-{tag}-10M", direction="download",
                               speed_kbps=10000)
        now = datetime.now(UTC)
        jobs = [
            Job(job_type="create_vlan", status="pending", run_after=now,
                payload={"vlan_db_id": vlan_a}),
            Job(job_type="create_vlan", status="running", run_after=now,
                payload={"vlan_db_id": str(vlan_b)}),
            Job(job_type="create_vlan", status="success", run_after=now,
                payload={"vlan_db_id": vlan_a}),
            Job(job_type="create_vlan", status="pending", run_after=now, payload={}),
        ]
        db.add_all([splitter, profile, *jobs])
        await db.commit()
        for obj in (splitter, profile, *jobs):
            await db.refresh(obj)
        splitter_id, profile_id = splitter.id, profile.id
        job_ids = [j.id for j in jobs]
    try:
        async with SessionLocal() as db:
            assert await vlan_service._pending_push_ids(db, [vlan_a, vlan_b, 1]) == {vlan_a, vlan_b}
            assert await vlan_service._pending_push_ids(db, []) == set()
            # Nama bersih: "SMARTOLT-<tag>-10M" dan "<tag>-10M" tampil sama.
            assert await speed_profile_service._duplicate_exists(
                db, f"{tag}-10M", "download", None, None)
            assert not await speed_profile_service._duplicate_exists(
                db, f"{tag}-10M", "download", None, profile_id)
            assert not await speed_profile_service._duplicate_exists(
                db, f"{tag}-20M", "download", None, None)
            with pytest.raises(ConflictError):
                await master_data_service._check_splitter_name_unique(
                    db, zone_id, f"odp-{tag}_a", None)
            await master_data_service._check_splitter_name_unique(
                db, zone_id, f"ODP {tag} B", None)
            await master_data_service._check_splitter_name_unique(
                db, zone_id, f"ODP {tag} A", splitter_id)
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(Job).where(Job.id.in_(job_ids)))
            await db.execute(delete(SpeedProfile).where(SpeedProfile.id == profile_id))
            await db.execute(delete(Splitter).where(Splitter.id == splitter_id))
            await db.execute(delete(Zone).where(Zone.id == zone_id))
            await db.execute(delete(User).where(User.id == owner_id))
            await db.commit()
