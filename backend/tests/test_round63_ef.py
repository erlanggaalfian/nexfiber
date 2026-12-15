"""Putaran 63 (E kinerja + F tes): ujung stats Graph Data satu sweep probe.

Ujung ter-scope bentuk lama (putaran 37) memakai agregat min+max per
ONU dalam satu lateral per jenis: agregat gabungan min/max atas
rentang indeks satu ONU is not dijamin berhenti di ujung indeks,
sehingga sweep bisa membaca seluruh entri histori tiap ONU dan
membayar dua sweep armada per muat halaman. Kini satu sweep atas
onus ter-scope membawa empat probe ORDER BY sampled_at LIMIT 1
(tertua/terbaru x traffic/signal); tanpa cakupan empat probe ujung
indeks dalam satu pernyataan. Tes ini memaku bentuknya, pemetaan
ujung per jenis, cakupan kosong yang jujur, dan Value eksak di DB
nyata. Sekalian memaku rute traffic batch yang memang POST saja
(GET menjawab 404/405 not cacat rute) dan bentuk agregasi seri
mentah 1d yang tetap date_bin satu pernyataan.
"""

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, text
from sqlalchemy.dialects import postgresql

from app.core.db import SessionLocal, engine
from app.models.olt import Olt, PonPort
from app.models.onu import Onu, OnuSignalHistory, OnuTrafficHistory
from app.models.user import User
from app.services import graph_data_service as svc


@pytest.fixture(autouse=True)
def _clean_stats_cache():
    svc._invalidate_stats_counts()
    yield
    svc._invalidate_stats_counts()


def _sql(stmt) -> str:
    return str(stmt.compile(dialect=postgresql.dialect(),
                            compile_kwargs={"literal_binds": True}))


class _Scalars(list):
    def all(self):
        return list(self)


class _Res:
    def __init__(self, one=None, scalars=None):
        self._one = one
        self._scalars = scalars or []

    def one(self):
        return self._one

    def scalars(self):
        return _Scalars(self._scalars)


T_LO = datetime(2026, 11, 1, tzinfo=UTC)
T_HI = datetime(2026, 12, 4, tzinfo=UTC)
S_LO = datetime(2026, 10, 2, tzinfo=UTC)
S_HI = datetime(2026, 12, 3, tzinfo=UTC)


class _StatsDb:
    """DB palsu stats: ujung berbeda per jenis supaya pemetaan
    traffic/signal yang tertukar ketahuan."""

    bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

    def __init__(self, scope_ids):
        self.scope_ids = scope_ids
        self.records: list[str] = []

    async def execute(self, stmt):
        sql = _sql(stmt)
        self.records.append(sql)
        if "FROM olts" in sql:
            return _Res(scalars=list(self.scope_ids))
        if "pg_total_relation_size" in sql:
            # Ukuran menumpang statement ujung (putaran 565):
            # empat ujung lalu dua ukuran.
            return _Res(one=(T_LO, T_HI, S_LO, S_HI, 111, 222))
        if "count(*)" in sql:
            # Kedua hitungan satu pernyataan (putaran 114):
            # (traffic, signal) berbeda supaya tertukar ketahuan.
            return _Res(one=(41, 17))
        return _Res(one=(T_LO, T_HI, S_LO, S_HI))

    async def scalar(self, stmt, *a, **k):
        sql = _sql(stmt)
        self.records.append(sql)
        return 0


def _admin(uid: int) -> User:
    return User(id=uid, username=f"adm63_{uid}", full_name="Admin",
                password_hash="x", role="admin", is_active=True)


def _edge_sqls(db: _StatsDb) -> list[str]:
    return [s for s in db.records
            if "onu_traffic_history" in s and "onu_signal_history" in s
            and "ORDER BY" in s]


async def test_stats_scoped_edges_single_probe_sweep():
    db = _StatsDb([101, 202])
    out = await svc.stats(db, _admin(9))
    by_kind = {s.kind: s for s in out}
    assert by_kind["traffic"].rows == 41
    assert (by_kind["traffic"].oldest_at, by_kind["traffic"].newest_at) == (T_LO, T_HI)
    assert by_kind["signal"].rows == 17
    assert (by_kind["signal"].oldest_at, by_kind["signal"].newest_at) == (S_LO, S_HI)
    edges = _edge_sqls(db)
    assert len(edges) == 1
    sql = edges[0]
    # Empat probe ujung indeks, bukan agregat min/max per ONU:
    # tidak ada LATERAL dan tidak ada min/max langsung atas kolom
    # histori (min/max luar hanya merangkum hasil probe).
    assert sql.count("LIMIT 1") == 4
    assert "LATERAL" not in sql
    assert "min(onu_traffic_history" not in sql
    assert "max(onu_signal_history" not in sql
    assert "onus.olt_id IN" in sql


async def test_stats_unscoped_edges_single_statement():
    db = _StatsDb([])
    user = User(id=1, username="root63", full_name="root",
                password_hash="x", role="superadmin")
    out = await svc.stats(db, user)
    by_kind = {s.kind: s for s in out}
    assert (by_kind["traffic"].oldest_at, by_kind["traffic"].newest_at) == (T_LO, T_HI)
    assert (by_kind["signal"].oldest_at, by_kind["signal"].newest_at) == (S_LO, S_HI)
    assert by_kind["traffic"].size_bytes == 111
    assert by_kind["signal"].size_bytes == 222
    edges = _edge_sqls(db)
    assert len(edges) == 1
    assert edges[0].count("LIMIT 1") == 4
    assert "FROM onus" not in edges[0]


async def test_stats_empty_scope_skips_edges_and_counts():
    db = _StatsDb([])
    out = await svc.stats(db, _admin(10))
    assert [(s.kind, s.rows, s.oldest_at, s.newest_at) for s in out] == [
        ("traffic", 0, None, None), ("signal", 0, None, None)]
    assert _edge_sqls(db) == []
    assert not any("count(*)" in s for s in db.records)


async def test_stats_edges_wrapper_delegates_to_combined_sweep():
    db = _StatsDb([101])
    oldest, newest = await svc._stats_edges(db, svc.MODELS["signal"], (101,))
    assert (oldest, newest) == (S_LO, S_HI)
    assert len(_edge_sqls(db)) == 1


async def test_series_raw_1d_single_aggregation_statement():
    """Seri mentah bucket 30-minute time limit: satu pernyataan agregasi
    date_bin dua tingkat after set_config work_mem, tanpa query
    per bucket or per ONU."""
    statements: list[str] = []

    class _Db:
        bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

        async def execute(self, stmt, *a, **k):
            statements.append(_sql(stmt))
            return []

    end = datetime(2026, 12, 5, tzinfo=UTC)
    rows = await svc._series_rows_raw(
        _Db(), "traffic", end - timedelta(hours=24), end, [1, 2, 3], 30)
    assert rows == []
    assert len(statements) == 2
    assert "set_config" in statements[0]
    agg = statements[1]
    assert "date_bin" in agg
    assert "onu_traffic_history" in agg
    assert agg.count("GROUP BY") == 2  # tingkat dalam + luar


def test_traffic_history_batch_route_is_post_only():
    """GET /api/onus/traffic/history/batch not cacat rute:
    endpoint batch memang POST (serials + range di badan), dan
    histori satuan tetap GET per serial."""
    from app.routers.onu_traffic import router

    by_path = {r.path: set(r.methods or ()) for r in router.routes}
    assert by_path["/api/onus/traffic/history/batch"] == {"POST"}
    assert by_path["/api/onus/{serial}/traffic/history"] == {"GET"}


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


async def test_stats_edges_exact_per_kind_and_scope_isolated():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    ids: dict = {}
    try:
        async with SessionLocal() as db:
            admin = User(username=f"adm63{tag}", full_name="Admin",
                         password_hash="x", role="admin", is_active=True)
            other = User(username=f"oth63{tag}", full_name="Other",
                         password_hash="x", role="admin", is_active=True)
            db.add_all([admin, other])
            await db.flush()
            olt = Olt(name=f"OLT63-{tag}", host="192.0.2.1", vendor="zte",
                      model="C320", cli_username="x", cli_password_enc=b"x",
                      snmp_community_enc=b"x", owner_id=admin.id,
                      pon_port_count=16, is_active=True)
            db.add(olt)
            await db.flush()
            pon = PonPort(olt_id=olt.id, slot=1, port=1)
            db.add(pon)
            await db.flush()
            onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                      serial_number=f"SN63{tag}".upper(), status="online")
            db.add(onu)
            await db.flush()
            ids = {"admin": admin.id, "other": other.id, "olt": olt.id,
                   "pon": pon.id, "onu": onu.id}
            now = datetime.now(UTC).replace(microsecond=0)
            ids["now"] = now
            db.add_all([
                OnuTrafficHistory(onu_id=onu.id, in_octets=1000,
                                  out_octets=2000, in_bps=100, out_bps=200,
                                  sampled_at=now - timedelta(hours=5)),
                OnuTrafficHistory(onu_id=onu.id, in_octets=3000,
                                  out_octets=4000, in_bps=300, out_bps=400,
                                  sampled_at=now - timedelta(hours=1)),
                OnuSignalHistory(onu_id=onu.id, rx_power_dbm=-20.0,
                                 status="online",
                                 sampled_at=now - timedelta(hours=3)),
                OnuSignalHistory(onu_id=onu.id, rx_power_dbm=-21.0,
                                 status="online",
                                 sampled_at=now - timedelta(minutes=30)),
            ])
            await db.commit()
        now = ids["now"]
        async with SessionLocal() as db:
            admin = await db.get(User, ids["admin"])
            out = {s.kind: s for s in await svc.stats(db, admin)}
        assert out["traffic"].rows == 2
        assert out["traffic"].oldest_at == now - timedelta(hours=5)
        assert out["traffic"].newest_at == now - timedelta(hours=1)
        assert out["signal"].rows == 2
        assert out["signal"].oldest_at == now - timedelta(hours=3)
        assert out["signal"].newest_at == now - timedelta(minutes=30)
        # Admin lain tanpa OLT: cakupan kosong jujur, bukan ujung
        # armada Admin pertama.
        async with SessionLocal() as db:
            other = await db.get(User, ids["other"])
            out = {s.kind: s for s in await svc.stats(db, other)}
        assert all(s.rows == 0 and s.oldest_at is None and s.newest_at is None
                   for s in out.values())
    finally:
        if ids:
            async with SessionLocal() as db:
                await db.execute(delete(OnuTrafficHistory).where(
                    OnuTrafficHistory.onu_id == ids["onu"]))
                await db.execute(delete(OnuSignalHistory).where(
                    OnuSignalHistory.onu_id == ids["onu"]))
                await db.execute(delete(Onu).where(Onu.id == ids["onu"]))
                await db.execute(delete(PonPort).where(PonPort.id == ids["pon"]))
                await db.execute(delete(Olt).where(Olt.id == ids["olt"]))
                await db.execute(delete(User).where(
                    User.id.in_([ids["admin"], ids["other"]])))
                await db.commit()
