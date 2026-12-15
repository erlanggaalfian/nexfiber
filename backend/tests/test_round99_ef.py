"""Putaran 99 area E (kinerja) + F (tes).

E1: gerbang hapus master (zone/tipe ONU/splitter) membayar satu
round trip per jenis rujukan (sampai tiga scalar berurutan);
kini semua probe pemakaian satu UNION ALL berlabel
(repo.usage_hits), urutan penilaian pesan is not berubah.
E2: validasi zone/splitter on edit info ONU memakai
get_zone/get_splitter yang membayar agregasi hitungan dan
memuat seluruh ONU installed of splitter only for membuktikan
baris itu ada; kini require_zone/require_splitter ramping.
A-sisa: metode salah on path API yang dikenal dijawab 404
oleh catch-all /api; kini 405 dengan header Allow.
F: semantik _fleet_by_bucket/_covered_buckets (audit ulang
putaran ini) dipaku supaya lantai cakupan armada tidak
bergeser diam-diam.
"""

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, event, func, select, text
from sqlalchemy.dialects import postgresql

from app.core.db import SessionLocal, engine
from app.core.exceptions import ConflictError, NotFoundError
from app.main import app
from app.models.activity_log import ActivityLog
from app.models.onu import Onu
from app.models.onu_preset import OnuPreset
from app.models.onu_type import OnuType
from app.models.splitter import Splitter
from app.models.user import User
from app.models.zone import Zone
from app.repositories import master_data_repo as repo
from app.schemas.onu import OnuInfoBody
from app.services import graph_data_service, master_data_service, onu_service


async def _require_db() -> None:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception:
        pytest.skip("Postgres is not terjangkau")


def _tag() -> str:
    return uuid.uuid4().hex[:8]


def _sql(stmt) -> str:
    return str(stmt.compile(dialect=postgresql.dialect()))


class _QueryCounter:
    def __init__(self):
        self.count = 0
        self.statements: list[str] = []

    def __enter__(self):
        def _count(_conn, _cursor, _statement, _params, _ctx, _many):
            head = _statement.strip().upper()
            if head.startswith(("BEGIN", "COMMIT", "ROLLBACK",
                                "SAVEPOINT", "RELEASE", "SET ")):
                return
            self.count += 1
            self.statements.append(_statement)

        self._fn = _count
        event.listen(engine.sync_engine, "before_cursor_execute", _count)
        return self

    def __exit__(self, *_exc):
        event.remove(engine.sync_engine, "before_cursor_execute",
                     self._fn)
        return False


# ---------------------------------------------------------------- E1


class _UsageDb:
    def __init__(self, rows):
        self._rows = rows
        self.stmts = []

    async def execute(self, stmt):
        self.stmts.append(stmt)
        return list(self._rows)


@pytest.mark.asyncio
async def test_usage_hits_satu_union_label_terisi():
    db = _UsageDb([("onu", 2), ("preset", 0), ("turunan", 1)])
    hits = await repo.usage_hits(db, [
        ("onu", select(func.count()).select_from(Onu)
         .where(Onu.splitter_id == 9, Onu.deleted_at.is_(None))),
        ("turunan", select(func.count()).select_from(Splitter)
         .where(Splitter.parent_id == 9)),
        ("preset", select(func.count()).select_from(OnuPreset)
         .where(OnuPreset.splitter_id == 9)),
    ])
    assert hits == {"onu", "turunan"}
    assert len(db.stmts) == 1
    sql = _sql(db.stmts[0])
    assert "UNION ALL" in sql.upper()
    params = db.stmts[0].compile(
        dialect=postgresql.dialect()).params.values()
    for label in ("onu", "turunan", "preset"):
        assert label in params


@pytest.mark.asyncio
async def test_hapus_master_semantik_dan_anggaran_db():
    await _require_db()
    tag = _tag()
    ids = SimpleNamespace(user_ids=[], zone_ids=[], splitter_ids=[],
                          preset_ids=[], type_ids=[], onu_ids=[],
                          pon_ids=[], olt_ids=[])
    try:
        async with SessionLocal() as db:
            admin = User(username=f"r99m_{tag}", full_name=tag,
                         password_hash="x", role="superadmin")
            db.add(admin)
            await db.flush()
            ids.user_ids.append(admin.id)
            zone_used = Zone(owner_id=admin.id, name=f"ZU{tag}")
            zone_clean = Zone(owner_id=admin.id, name=f"ZC{tag}")
            db.add_all([zone_used, zone_clean])
            await db.flush()
            ids.zone_ids = [zone_used.id, zone_clean.id]
            parent = Splitter(zone_id=zone_used.id, name=f"ODC{tag}",
                              type="odc")
            db.add(parent)
            await db.flush()
            child = Splitter(zone_id=zone_used.id, parent_id=parent.id,
                             name=f"ODP{tag}", type="odp")
            db.add(child)
            await db.flush()
            ids.splitter_ids = [parent.id, child.id]
            otype = OnuType(name=f"r99t_{tag}")
            db.add(otype)
            await db.flush()
            ids.type_ids.append(otype.id)
            preset = OnuPreset(owner_id=admin.id, name=f"r99p_{tag}",
                               onu_type_id=otype.id,
                               splitter_id=parent.id)
            db.add(preset)
            await db.flush()
            ids.preset_ids.append(preset.id)
            await db.commit()
            keep = SimpleNamespace(
                admin=admin.id, zone_used=zone_used.id,
                zone_clean=zone_clean.id, parent=parent.id,
                child=child.id, otype=otype.id)
        async with SessionLocal() as db:
            viewer = await db.get(User, keep.admin)
            # Zone terpakai splitter: tertolak, dan penilaian
            # pemakaiannya satu statement sesudah baca zone.
            with _QueryCounter() as counter:
                with pytest.raises(ConflictError) as exc:
                    await master_data_service.delete_zone(
                        db, keep.zone_used, viewer)
            assert "still used by a splitter/ONU/preset" in str(exc.value)
            assert counter.count <= 3, counter.statements
            # Splitter induk: turunan menang atas preset dalam
            # urutan pesan, persis probe berurutan lama.
            with pytest.raises(ConflictError) as exc:
                await master_data_service.delete_splitter(
                    db, keep.parent, viewer)
            assert "descendant splitters" in str(exc.value)
            # Tipe hanya dirujuk preset: pesan preset.
            with pytest.raises(ConflictError) as exc:
                await master_data_service.delete_onu_type(
                    db, keep.otype, viewer)
            assert "used by a preset" in str(exc.value)
            # Zone bersih benar-benar terhapus.
            await master_data_service.delete_zone(
                db, keep.zone_clean, viewer)
            assert await db.get(Zone, keep.zone_clean) is None
            ids.zone_ids.remove(keep.zone_clean)
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(OnuPreset).where(
                OnuPreset.id.in_(ids.preset_ids or [0])))
            await db.execute(delete(Splitter).where(
                Splitter.id.in_(ids.splitter_ids or [0])))
            await db.execute(delete(OnuType).where(
                OnuType.id.in_(ids.type_ids or [0])))
            await db.execute(delete(Zone).where(
                Zone.id.in_(ids.zone_ids or [0])))
            # delete_zone yang sukses menulis activity_log ber-user
            # seed; log itu harus dibersihkan sebelum pengguna seed
            # dihapus keras, kalau tidak FK activity_logs menolak.
            await db.execute(delete(ActivityLog).where(
                ActivityLog.user_id.in_(ids.user_ids or [0])))
            await db.execute(delete(User).where(
                User.id.in_(ids.user_ids or [0])))
            await db.commit()


# ---------------------------------------------------------------- E2


@pytest.mark.asyncio
async def test_require_splitter_tanpa_memuat_onu(monkeypatch):
    splitter = SimpleNamespace(id=4, zone_id=3)
    monkeypatch.setattr(
        repo, "get_splitter_row",
        AsyncMock(return_value=(splitter, "Zone", None, 5)))

    async def _boom(*_a, **_k):
        raise AssertionError("get_splitter_detail is not boleh dipanggil")

    monkeypatch.setattr(repo, "get_splitter_detail", _boom)
    user = SimpleNamespace(role="superadmin", id=1, admin_id=None)
    out = await master_data_service.require_splitter(
        SimpleNamespace(), 4, user)
    assert out is splitter

    monkeypatch.setattr(repo, "get_splitter_row",
                        AsyncMock(return_value=None))
    with pytest.raises(NotFoundError) as exc:
        await master_data_service.require_splitter(
            SimpleNamespace(), 99, user)
    assert "Splitter 99 not found" in str(exc.value)


@pytest.mark.asyncio
async def test_require_zone_scope_dan_hantu():
    user = SimpleNamespace(role="superadmin", id=1, admin_id=None)
    zone = SimpleNamespace(id=3, owner_id=8)

    class _Db:
        async def get(self, _model, pk):
            return zone if pk == 3 else None

        # _zone_for_write kini membaca terkunci lewat scalar
        # (putaran 294 B294-1).
        async def scalar(self, stmt):
            return zone if 3 in stmt.compile().params.values() else None

    assert await master_data_service.require_zone(_Db(), 3, user) is zone
    with pytest.raises(NotFoundError) as exc:
        await master_data_service.require_zone(_Db(), 99, user)
    assert "Zone 99 not found" in str(exc.value)


@pytest.mark.asyncio
async def test_update_info_memakai_require_bukan_get(monkeypatch):
    async def _boom(*_a, **_k):
        raise AssertionError("get_zone/get_splitter is not boleh dipakai")

    monkeypatch.setattr(master_data_service, "get_zone", _boom)
    monkeypatch.setattr(master_data_service, "get_splitter", _boom)
    require_zone = AsyncMock(return_value=SimpleNamespace(id=3))
    require_splitter = AsyncMock(return_value=SimpleNamespace(id=4))
    monkeypatch.setattr(master_data_service, "require_zone", require_zone)
    monkeypatch.setattr(master_data_service, "require_splitter",
                        require_splitter)
    monkeypatch.setattr(onu_service, "log_activity", AsyncMock())
    sentinel = SimpleNamespace(marker="detail")
    monkeypatch.setattr(onu_service, "get_onu_by_id",
                        AsyncMock(return_value=sentinel))

    splitter_row = SimpleNamespace(olt_id=5, pon_port_id=7, zone_id=3,
                                   capacity=16)
    # Kunci splitter, hitungan menempel (putaran 178), cek bentrok.
    scalars = [splitter_row, 0, None]

    class _Db:
        async def scalar(self, _stmt):
            return scalars.pop(0)

        async def commit(self):
            return None

        async def rollback(self):
            return None

    onu = SimpleNamespace(
        id=1, olt_id=5, pon_port_id=7, zone_id=None, splitter_id=None,
        splitter_port=None, latitude=None, longitude=None,
        customer_id="C1", serial_number="S1", onu_index=1,
        name=None, description=None)
    user = SimpleNamespace(role="superadmin", id=1, admin_id=None)
    body = OnuInfoBody(zone_id=3, splitter_id=4, splitter_port=2)
    out = await onu_service._update_info_onu(_Db(), onu, body, user)
    assert out is sentinel
    require_zone.assert_awaited_once()
    require_splitter.assert_awaited_once()
    assert (onu.zone_id, onu.splitter_id, onu.splitter_port) == (3, 4, 2)


# ---------------------------------------------------------------- 405


@pytest.fixture
async def client():
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        yield c


@pytest.mark.asyncio
async def test_metode_salah_path_dikenal_405(client):
    resp = await client.post("/api/system/status")
    assert resp.status_code == 405
    assert "GET" in resp.headers["allow"]
    assert resp.json() == {"detail": "Method not allowed"}


@pytest.mark.asyncio
async def test_path_tidak_dikenal_tetap_404(client):
    for method in ("GET", "POST", "DELETE"):
        resp = await client.request(method, "/api/rute-hantu-putaran99")
        assert resp.status_code == 404, method
        assert resp.json() == {"detail": "Not found"}


# ---------------------------------------------------------------- F


def test_covered_buckets_lantai_armada():
    t0 = datetime(2026, 12, 1, tzinfo=UTC)
    t1 = t0 + timedelta(hours=1)
    rows = [(t0, 10.0, 5.0, 90, 100), (t1, 99.0, 5.0, 3, 100)]
    # Bucket kedua hanya 3 dari 100 ONU: celah jujur, bukan lonjakan.
    assert graph_data_service._covered_buckets(rows, 100) == [rows[0]]


def test_covered_buckets_armada_per_bucket_menang():
    t0 = datetime(2026, 12, 1, tzinfo=UTC)
    rows = [(t0, 10.0, 5.0, 8, 8)]
    # Armada hari ini 100, tetapi pada bucket itu armada hanya 8
    # dan kedelapan ONU terukur: bucket historis penuh tidak
    # boleh dibuang menjadi celah palsu.
    assert graph_data_service._covered_buckets(
        rows, 100, {t0: 8}) == rows
    # Tanpa peta per bucket, lantai armada saat ini yang menilai.
    assert graph_data_service._covered_buckets(rows, 100) == []


def test_covered_buckets_satu_onu_dan_nol_terukur():
    t0 = datetime(2026, 12, 1, tzinfo=UTC)
    t1 = t0 + timedelta(hours=1)
    rows = [(t0, 10.0, 5.0, 1, 1), (t1, None, None, 0, 1)]
    # Seri satu ONU tidak pernah membuang bucket terukur 1;
    # bucket tanpa nilai terukur selalu gugur.
    assert graph_data_service._covered_buckets(rows, 1) == [rows[0]]


class _FleetDb:
    """DB palsu _fleet_arrays: execute mengembalikan baris
    (created_at, deleted_at) cakupan; sesi non-Postgres tidak
    memakai cache armada."""

    bind = None

    def __init__(self, rows):
        self._rows = rows

    async def execute(self, _stmt):
        return list(self._rows)


@pytest.mark.asyncio
async def test_fleet_by_bucket_semantik_lahir_hapus():
    t0 = datetime(2026, 12, 1, 10, tzinfo=UTC)
    t1 = t0 + timedelta(hours=1)
    rows = [(t0, 1.0, 1.0, 3, 3), (t1, 1.0, 1.0, 2, 2)]
    fleet_rows = [
        (t0 - timedelta(hours=2), None),          # A: selalu ada
        (t0 + timedelta(minutes=30),              # B: lahir tengah
         t1 + timedelta(minutes=30)),             #    bucket0, hapus
        (None, t0 + timedelta(minutes=10)),       # C: lahir tak
    ]                                             #    tercatat, hapus
    by_bucket, total = await graph_data_service._fleet_by_bucket(
        _FleetDb(fleet_rows), [1, 2, 3], rows, timedelta(hours=1))
    # Bucket0: A+B+C (C terhapus sesudah awal bucket). Bucket1:
    # A+B (C sudah terhapus sebelum awal bucket).
    assert by_bucket == {t0: 3, t1: 2}
    # Total aktif adalah armada SAAT INI: B dan C sudah
    # ter-soft-delete sekarang, jadi hanya A yang aktif; peta
    # per bucket di atas tetap menghitung B pada bucket
    # historisnya (penyebut _points memakai peta itu).
    assert total == 1


@pytest.mark.asyncio
async def test_fleet_by_bucket_bucket_terjepit():
    start = datetime(2026, 12, 1, 10, 15, tzinfo=UTC)
    nxt = start + timedelta(minutes=15)  # bucket sejati 10:00-10:30
    rows = [(start, 1.0, 1.0, 1, 1), (nxt, 1.0, 1.0, 2, 2)]
    fleet_rows = [
        (start - timedelta(hours=1), None),
        (start + timedelta(minutes=20), None),  # lahir 10:35
    ]
    by_bucket, total = await graph_data_service._fleet_by_bucket(
        _FleetDb(fleet_rows), [1, 2], rows, timedelta(minutes=30))
    # Akhir bucket terjepit adalah awal bucket berikutnya
    # (10:30), bukan start+lebar (10:45): ONU lahir 10:35 tidak
    # ikut bucket pertama.
    assert by_bucket == {start: 1, nxt: 2}
    assert total == 2
