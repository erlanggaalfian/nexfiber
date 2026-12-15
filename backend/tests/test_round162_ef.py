"""Putaran 162 (rotasi E kinerja + F tes).

E162-1: daftar job ringkas. GET /api/jobs sebelumnya mengembalikan
JobOut penuh per baris: payload + result JSONB dibaca, disanitasi,
dan diserialisasi for halaman daftar yang is not menampilkannya,
dan isi result (keluaran device) ikut tersebar ke setiap
pembaca daftar. Kini daftar memakai JobSummaryOut (tanpa payload
dan result); detail per job dan stream SSE tetap JobOut penuh.

E162-2: stats Graph Data hangat. Count dingin stats adalah
pemindaian penuh 3,6 jt + 3,0 jt baris (~325-450 ms produksi
2026-12-08) dan TTL 300 seconds membuat kunjungan berjarak >5-minute time limit
selalu dingin; ujung tertua ter-scope membayar probe per ONU
tahap 2 (~71 ms per ujung) on tiap muat. Kini ujung tertua
ter-scope di-cache (only bergerak saat penghapusan, yang
mengosongkan cache) dan penyegar latar lifespan menyegarkan
hitungan + ujung tertua tiap 120 seconds. Ujung terbaru tetap
dibaca hidup (kontrak kesegaran tes stats).
"""

import asyncio
import time
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, text
from sqlalchemy.dialects import postgresql

from app.core.db import SessionLocal, engine
from app.models.job import Job
from app.models.olt import Olt, PonPort
from app.models.user import User
from app.routers import jobs as jobs_router
from app.schemas.job import JobOut, JobSummaryOut
from app.services import graph_data_service as graph_svc
from app.services import job_service


@pytest.fixture(autouse=True)
def _clean_stats_caches():
    graph_svc._invalidate_stats_counts()
    # Gerbang permintaan putaran 324: penyegar hanya berjalan
    # sesudah permintaan stats nyata; tes kontrak penyegar
    # ini menyatakan permintaan itu ada.
    graph_svc._note_stats_demand()
    yield
    graph_svc._invalidate_stats_counts()


def _sql(stmt) -> str:
    return str(stmt.compile(
        dialect=postgresql.dialect(),
        compile_kwargs={"literal_binds": True}))


# --- E162-1: daftar job ringkas ---------------------------------------------


class _JobsDb:
    """Sesi Postgres semu for daftar ringkas: penalaan paralel
    dilewati sebagai statement tercatat, statement halaman
    mengembalikan baris tuple (15 kolom ringkas + total)."""

    bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

    def __init__(self, rows):
        self.rows = rows
        self.statements: list[str] = []

    async def execute(self, stmt, *a, **k):
        sql = _sql(stmt)
        self.statements.append(sql)
        if "set_config" in sql:
            return SimpleNamespace(one=lambda: (None, None, None))
        return list(self.rows)


def _summary_row(job_id: int, total: int, error_message=None):
    now = datetime(2026, 12, 8, tzinfo=UTC)
    return (job_id, "read_onu_status", "success", 100, 7, 42, 3, 1, 3,
            now, now, now, 120, error_message, None, total)


async def test_daftar_ringkas_tanpa_payload_result():
    db = _JobsDb([_summary_row(11, 2), _summary_row(10, 2)])
    rows, total = await job_service.list_job_summaries_with_total(
        db, None, limit=50, offset=0)
    assert total == 2
    assert [r.id for r in rows] == [11, 10]
    assert all(isinstance(r, JobSummaryOut) for r in rows)
    # Statement halaman tidak pernah menyebut kolom payload/result:
    # JSONB-nya tidak dibaca sama sekali untuk halaman daftar.
    page_sql = db.statements[-1]
    assert "jobs.payload" not in page_sql
    assert "jobs.result" not in page_sql
    # Bentuk ringkas memang tidak punya kedua field itu.
    assert "payload" not in JobSummaryOut.model_fields
    assert "result" not in JobSummaryOut.model_fields


async def test_daftar_ringkas_error_message_tersensor():
    # error_message tampil ke semua peran dalam cakupan: sensor
    # jalur baca redact_job wajib ikut di bentuk ringkas.
    secret = "pppoe 1 nat enable user budi password Rahasia123"
    db = _JobsDb([_summary_row(11, 1, error_message=secret)])
    rows, _total = await job_service.list_job_summaries_with_total(db, None)
    assert "Rahasia123" not in rows[0].error_message


async def test_daftar_ringkas_ekor_paginasi_bawa_total():
    # Halaman kosong di ekor paginasi: satu baris ber-id NULL dari
    # LEFT JOIN CTE total tetap membawa totalnya.
    db = _JobsDb([(None,) * 15 + (7,)])
    rows, total = await job_service.list_job_summaries_with_total(
        db, None, limit=50, offset=100)
    assert rows == []
    assert total == 7


def test_router_daftar_jobs_memakai_ringkasan():
    # Kontrak HTTP: daftar ringkas, detail tetap penuh.
    routes = {r.path: r for r in jobs_router.router.routes}
    assert routes["/api/jobs"].response_model == list[JobSummaryOut]
    assert routes["/api/jobs/{job_id}"].response_model == JobOut


def test_detail_job_tetap_penuh():
    # Perampingan daftar tidak boleh menyentuh detail: redact_job
    # tetap mengembalikan payload + result untuk JobTrace/diagnostik.
    job = Job(id=5, job_type="read_onu_status", status="success",
              priority=100, payload={"view": "status"},
              result={"output": "online"}, olt_id=7, onu_id=42,
              created_by=3, attempts=1, max_attempts=3,
              created_at=datetime(2026, 12, 8, tzinfo=UTC),
              started_at=None, finished_at=None, duration_ms=10,
              error_message=None, error_code=None)
    manager = User(id=3, username="mgr", full_name="Mgr",
                   password_hash="x", role="admin")
    out = job_service.redact_job(job, manager)
    assert out.payload == {"view": "status"}
    assert out.result == {"output": "online"}


# --- E162-2: ujung tertua ter-cache, terbaru hidup ---------------------------

T_LO = datetime(2026, 11, 1, tzinfo=UTC)
T_HI = datetime(2026, 12, 8, tzinfo=UTC)
T_HI2 = datetime(2026, 12, 8, 1, tzinfo=UTC)
S_LO = datetime(2026, 11, 2, tzinfo=UTC)
S_HI = datetime(2026, 12, 8, tzinfo=UTC)
S_HI2 = datetime(2026, 12, 8, 2, tzinfo=UTC)


class _EdgesDb:
    """Sesi semu ujung stats: baris tahap 1 mengikuti urutan probe
    yang diminta (tertua traffic, terbaru traffic, tertua signal,
    terbaru signal saat keempatnya diminta; terbaru saja saat
    tertua ter-cache)."""

    bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

    def __init__(self):
        self.statements: list[str] = []
        self.newest = (T_HI, S_HI)

    async def execute(self, stmt, *a, **k):
        sql = _sql(stmt)
        self.statements.append(sql)
        # Urutan wanted kanonis: (tertua, terbaru) per jenis;
        # tertua yang ter-cache dilewati dari pernyataan.
        if f"LIMIT {graph_svc._STATS_EDGE_SCAN_CAP_OLDEST}" in sql:
            row = (T_LO, self.newest[0], S_LO, self.newest[1])
        else:
            row = self.newest
        return SimpleNamespace(one=lambda: row)


async def test_ujung_tertua_tercache_terbaru_hidup():
    db = _EdgesDb()
    first = await graph_svc._stats_edges_scoped(db, (101,))
    assert first == {"traffic": (T_LO, T_HI), "signal": (S_LO, S_HI)}
    assert len(db.statements) == 1
    assert db.statements[0].count(
        f"LIMIT {graph_svc._STATS_EDGE_SCAN_CAP_OLDEST}") == 2

    # Panggilan kedua: tertua dari cache (tanpa sapuan tertua),
    # terbaru dibaca hidup dan mencerminkan sampel yang lebih baru.
    db.newest = (T_HI2, S_HI2)
    second = await graph_svc._stats_edges_scoped(db, (101,))
    assert second == {"traffic": (T_LO, T_HI2), "signal": (S_LO, S_HI2)}
    assert len(db.statements) == 2
    assert f"LIMIT {graph_svc._STATS_EDGE_SCAN_CAP_OLDEST}" \
        not in db.statements[1]
    assert db.statements[1].count(
        f"LIMIT {graph_svc._STATS_EDGE_SCAN_CAP_NEWEST}") == 2

    # Invalidasi penghapusan mengosongkan cache tertua: sapuan
    # tertua dibayar lagi supaya ujung sesudah hapus eksak.
    graph_svc._invalidate_stats_counts()
    await graph_svc._stats_edges_scoped(db, (101,))
    assert len(db.statements) == 3
    assert f"LIMIT {graph_svc._STATS_EDGE_SCAN_CAP_OLDEST}" \
        in db.statements[2]


async def test_ujung_tertua_cache_kedaluwarsa_dihitung_ulang():
    db = _EdgesDb()
    await graph_svc._stats_edges_scoped(db, (101,))
    # Kedaluwarsakan entri tertua: panggilan berikutnya menghitung
    # ulang tertua bersama terbaru dalam satu pernyataan.
    generation = graph_svc._cache_generation
    stale_at = time.monotonic() - graph_svc._STATS_COUNT_TTL_S - 1
    for kind in graph_svc.MODELS:
        graph_svc._stats_oldest_cache[(kind, (101,))] = (
            stale_at, generation, T_LO)
    await graph_svc._stats_edges_scoped(db, (101,))
    assert len(db.statements) == 2
    assert f"LIMIT {graph_svc._STATS_EDGE_SCAN_CAP_OLDEST}" \
        in db.statements[1]


async def test_ujung_tertua_scope_lain_tidak_bocor():
    db = _EdgesDb()
    await graph_svc._stats_edges_scoped(db, (101,))
    # Cakupan lain tidak membaca cache cakupan (101,): sapuan
    # tertuanya dibayar sendiri.
    await graph_svc._stats_edges_scoped(db, (202,))
    assert len(db.statements) == 2
    assert f"LIMIT {graph_svc._STATS_EDGE_SCAN_CAP_OLDEST}" \
        in db.statements[1]


# --- E162-2: penyegar latar ---------------------------------------------------


class _RefreshDb:
    """Sesi semu penyegar: satu lintasan tergrup per jenis
    membawa hitungan + ujung tertua per OLT (OLT 101: traffic
    41/T_LO, signal 7/S_LO).

    Bentuk tergrup adalah bentuk penyegar sejak putaran 165 E
    (satu pemindaian per jenis for semua cakupan), digabung
    menjadi count+min satu lintasan putaran 216 E; sesi semu
    ini diperbarui mengikuti bentuk itu, Value cache yang
    diharapkan tes di bawah is not berubah."""

    bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

    def __init__(self, on_count=None):
        self.on_count = on_count
        self.statements: list[str] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def execute(self, stmt, *a, **k):
        sql = _sql(stmt)
        self.statements.append(sql)
        if "set_config" in sql:
            return SimpleNamespace(one=lambda: (None, None, None))
        if self.on_count is not None:
            self.on_count()
        if "onu_traffic_history" in sql:
            return [(101, 41, T_LO)]
        return [(101, 7, S_LO)]


async def test_penyegar_menghangatkan_hitungan_dan_tertua():
    # Cakupan (101,) pernah diminta: penyegar menyegarkannya plus
    # cakupan superadmin None sejak putaran pertama.
    graph_svc._store_stats_count(("traffic", (101,)), 1, graph_svc._cache_generation)
    sessions: list[_RefreshDb] = []

    def factory():
        db = _RefreshDb()
        sessions.append(db)
        return db

    await graph_svc._refresh_stats_once(session_factory=factory)
    assert graph_svc._stats_count_cache[("traffic", None)][1] == 41
    assert graph_svc._stats_count_cache[("signal", None)][1] == 7
    assert graph_svc._stats_count_cache[("traffic", (101,))][1] == 41
    assert graph_svc._stats_oldest_cache[("traffic", (101,))][2] == T_LO
    assert graph_svc._stats_oldest_cache[("signal", (101,))][2] == S_LO
    # Cakupan None tidak menyimpan ujung tertua: jalur tanpa
    # cakupan membaca probe ujung indeksnya langsung.
    assert ("traffic", None) not in graph_svc._stats_oldest_cache
    # Satu sesi untuk semua cakupan sejak putaran 165 E
    # (sebelumnya satu sesi per cakupan).
    assert len(sessions) == 1


async def test_penyegar_tidak_menyimpan_sesudah_invalidasi():
    # Penghapusan histori di tengah putaran penyegaran menaikkan
    # generasi: hasil putaran itu basi dan tidak boleh disimpan.
    graph_svc._store_stats_count(("traffic", (101,)), 1, graph_svc._cache_generation)

    def factory():
        return _RefreshDb(on_count=graph_svc._invalidate_stats_counts)

    await graph_svc._refresh_stats_once(session_factory=factory)
    assert graph_svc._stats_count_cache == {}
    assert graph_svc._stats_oldest_cache == {}


async def test_penyegar_start_stop_idempoten(monkeypatch):
    calls = 0

    async def _stub():
        nonlocal calls
        calls += 1

    monkeypatch.setattr(graph_svc, "_refresh_stats_once", _stub)
    monkeypatch.setattr(graph_svc, "_STATS_REFRESH_INTERVAL_S", 60.0)
    graph_svc.start_stats_refresher()
    task = graph_svc._stats_refresher_task
    graph_svc.start_stats_refresher()
    assert graph_svc._stats_refresher_task is task
    await asyncio.sleep(0.05)
    assert calls >= 1
    await graph_svc.stop_stats_refresher()
    assert graph_svc._stats_refresher_task is None
    assert task.done()


# --- F162: jalur stats ter-scope ujung-ke-ujung (sesi semu) -------------------


class _StatsScopedDb:
    """Sesi semu stats() admin ter-scope: materialisasi cakupan,
    ujung, dan hitungan dibedakan dari SQL-nya."""

    bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

    def __init__(self):
        self.statements: list[str] = []

    async def execute(self, stmt, *a, **k):
        sql = _sql(stmt)
        self.statements.append(sql)
        if "set_config" in sql:
            return SimpleNamespace(one=lambda: (None, None, None))
        if "count(*)" in sql:
            return SimpleNamespace(one=lambda: (41, 7))
        if f"LIMIT {graph_svc._STATS_EDGE_SCAN_CAP_OLDEST}" in sql \
                or f"LIMIT {graph_svc._STATS_EDGE_SCAN_CAP_NEWEST}" in sql:
            if f"LIMIT {graph_svc._STATS_EDGE_SCAN_CAP_OLDEST}" in sql:
                return SimpleNamespace(
                    one=lambda: (T_LO, T_HI, S_LO, S_HI))
            return SimpleNamespace(one=lambda: (T_HI, S_HI))
        # Materialisasi cakupan scope_olt_ids(admin).
        return SimpleNamespace(scalars=lambda: [101])


async def test_stats_ter_scope_panggilan_kedua_tanpa_count_dan_sapuan_tertua():
    admin = User(id=9, username="adm162", full_name="Admin",
                 password_hash="x", role="admin")
    db = _StatsScopedDb()
    first = await graph_svc.stats(db, admin)
    assert [(s.kind, s.rows, s.oldest_at, s.newest_at) for s in first] == [
        ("traffic", 41, T_LO, T_HI), ("signal", 7, S_LO, S_HI)]
    cold_statements = len(db.statements)

    second = await graph_svc.stats(db, admin)
    assert [(s.kind, s.rows) for s in second] == [("traffic", 41),
                                                  ("signal", 7)]
    warm = db.statements[cold_statements:]
    # Panggilan hangat: materialisasi cakupan + satu pernyataan
    # ujung terbaru saja; count dan sapuan tertua tidak dibayar.
    assert not any("count(*)" in s for s in warm)
    assert not any(
        f"LIMIT {graph_svc._STATS_EDGE_SCAN_CAP_OLDEST}" in s for s in warm)
    assert sum(
        f"LIMIT {graph_svc._STATS_EDGE_SCAN_CAP_NEWEST}" in s
        for s in warm) == 1


# --- DB nyata (dilewati bila Postgres tidak terjangkau) ------------------------


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


async def test_daftar_ringkas_db_nyata():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    ids = SimpleNamespace(job_ids=[], pon_ids=[], olt_ids=[], user_ids=[])
    try:
        async with SessionLocal() as db:
            admin = User(username=f"r162_{tag}", full_name=tag,
                         password_hash="x", role="superadmin")
            db.add(admin)
            await db.flush()
            ids.user_ids.append(admin.id)
            olt = Olt(name=f"OLT-{tag}", host="192.0.2.1", vendor="zte",
                      model="C320", cli_username="x",
                      cli_password_enc=b"x", snmp_community_enc=b"x",
                      owner_id=admin.id, pon_port_count=16, is_active=True)
            db.add(olt)
            await db.flush()
            ids.olt_ids.append(olt.id)
            job = Job(job_type="read_onu_status", status="failed",
                      olt_id=olt.id, payload={"view": "status"},
                      result={"output": "x" * 5000},
                      error_message="gagal password Rahasia162",
                      run_after=datetime.now(UTC))
            db.add(job)
            await db.flush()
            ids.job_ids.append(job.id)
            await db.commit()
            olt_id, job_id = olt.id, job.id
        async with SessionLocal() as db:
            rows, total = await job_service.list_job_summaries_with_total(
                db, None, olt_id=olt_id, limit=50, offset=0)
            assert total == 1
            assert rows[0].id == job_id
            assert "Rahasia162" not in rows[0].error_message
            # Detail tetap penuh: payload + result terbaca utuh.
            full = await job_service.get_job(db, job_id, None)
            out = job_service.redact_job(
                full, User(id=1, username="r", full_name="r",
                           password_hash="x", role="superadmin"))
            assert out.payload == {"view": "status"}
            assert out.result == {"output": "x" * 5000}
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(Job).where(
                Job.id.in_(ids.job_ids or [0])))
            await db.execute(delete(Olt).where(
                Olt.id.in_(ids.olt_ids or [0])))
            await db.execute(delete(User).where(
                User.id.in_(ids.user_ids or [0])))
            await db.commit()
