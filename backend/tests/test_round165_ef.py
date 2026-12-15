"""Putaran 165 (rotasi E kinerja + F tes).

E165-1: batas sapuan ujung terbaru stats Graph Data 8.192 ->
65.536. Peringkat ujung terbaru ter-scope diukur dalam entri
indeks, dan laju entri signal produksi ~950/menit (terukur
2026-12-08) membuat OLT yang baru 11-minute time limit tertinggal sudah
berperingkat 10.074: batas lama terlewati on keadaan normal
menjelang siklus optik 15-minute time limit berikutnya, sehingga tiap muat
stats ter-scope membayar probe tahap 2 per ONU (232 ms dingin
terukur) after sapuan gagal. Batas baru menampung diam
signal ~69-minute time limit; kecocokan tahap 1 berhenti dini di planner
dan harga kegagalan penuhnya only naik ~10 ms hangat.

E165-2: penyegar latar stats satu lintasan tergrup per OLT.
Bentuk lama menjalankan count pemindaian penuh + probe ujung
tertua per cakupan tiap 120 seconds (458 ms + 47.679 buffer read
per jenis per cakupan terukur), jadi biaya dan churn
shared_buffers tumbuh mengikuti jumlah cakupan. Kini satu
pemindaian tergrup per jenis + satu probe tergrup melayani
semua cakupan; angka per cakupan adalah jumlah/minimum
kelompok OLT-nya, identik dengan bentuk per cakupan (FK
onu_id menjamin partisi join-nya persis).
"""

import re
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
from app.services import graph_data_service as graph_svc

T_HI = datetime(2026, 12, 8, 10, 20, tzinfo=UTC)
S_HI = datetime(2026, 12, 8, 10, 21, tzinfo=UTC)
T0 = datetime(2026, 11, 8, 3, 0, tzinfo=UTC)
T1 = datetime(2026, 12, 5, 15, 59, tzinfo=UTC)
S0 = datetime(2026, 11, 8, 3, 12, tzinfo=UTC)
S1 = datetime(2026, 12, 5, 15, 58, tzinfo=UTC)
# Peringkat ujung terbaru signal OLT 158 terukur produksi
# 2026-12-08 (11 menit tertinggal, laju signal ~950 entri/menit).
RANK_TERUKUR = 10_075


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


# --- E165-1: batas sapuan ujung terbaru ------------------------------------


def test_batas_terbaru_menampung_peringkat_siklus_optik():
    assert graph_svc._STATS_EDGE_SCAN_CAP_NEWEST == 65_536
    # Satu siklus optik 15 menit pada laju signal terukur
    # ~950 entri/menit berperingkat ~14.250 menjelang siklus
    # berikutnya: batas wajib melewatinya dengan margin, dan
    # melewati peringkat nyata 10.075 yang terukur live.
    assert graph_svc._STATS_EDGE_SCAN_CAP_NEWEST > 15 * 950
    assert graph_svc._STATS_EDGE_SCAN_CAP_NEWEST > RANK_TERUKUR
    # Batas tertua tidak ikut naik: ujung tertua ter-scope
    # berperingkat ratusan ribu sampai jutaan (terukur 594.670
    # dan 3.014.610), jadi menaikkannya hanya mempermahal
    # kegagalan tanpa pernah mencapai kecocokan; cache +
    # penyegar yang melayaninya.
    assert graph_svc._STATS_EDGE_SCAN_CAP_OLDEST == 4_096


class _EdgeDb:
    """Sesi semu ujung stats: tahap 1 menemukan ujung terbaru
    only bila batas sapuan on SQL mencapai peringkat ujung
    ter-scope; tahap 2 (probe per ONU) menjawab Value yang
    sama tetapi dicatat sebagai terpanggil."""

    bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

    def __init__(self, rank: int):
        self.rank = rank
        self.statements: list[str] = []
        self.stage2_called = False

    async def execute(self, stmt, *a, **k):
        sql = _sql(stmt)
        self.statements.append(sql)
        caps = [int(n) for n in re.findall(r"LIMIT (\d+)", sql)]
        if caps and max(caps) > 1:
            # Pernyataan tahap 1: dua probe berbatas (traffic,
            # signal), urutan kanonis MODELS.
            if max(caps) >= self.rank:
                return SimpleNamespace(one=lambda: (T_HI, S_HI))
            return SimpleNamespace(one=lambda: (None, None))
        self.stage2_called = True
        return SimpleNamespace(one=lambda: (T_HI, S_HI))


async def test_ujung_terbaru_peringkat_terukur_tanpa_tahap2():
    db = _EdgeDb(rank=RANK_TERUKUR)
    out = await graph_svc._stats_edges_compute(
        db, (158,), [("traffic", True), ("signal", True)])
    assert out == {("traffic", True): T_HI, ("signal", True): S_HI}
    # Peringkat 10.075 berada di dalam batas baru: tahap 1
    # menjawab, probe per ONU tahap 2 tidak pernah dibayar.
    # Pada batas lama 8.192 pernyataan tahap 2 ikut terkirim.
    assert db.stage2_called is False
    assert f"LIMIT {graph_svc._STATS_EDGE_SCAN_CAP_NEWEST}" in db.statements[0]


async def test_ujung_terbaru_di_luar_batas_tetap_tahap2():
    # OLT mati berjam-jam: peringkat melewati batas baru pun
    # tahap 2 tetap menjawab nilai yang persis sama.
    db = _EdgeDb(rank=graph_svc._STATS_EDGE_SCAN_CAP_NEWEST + 1)
    out = await graph_svc._stats_edges_compute(
        db, (158,), [("traffic", True), ("signal", True)])
    assert out == {("traffic", True): T_HI, ("signal", True): S_HI}
    assert db.stage2_called is True


async def test_ujung_terbaru_hidup_dan_tertua_dari_cache():
    # Jalur stats ter-scope: tertua dari cache (tanpa sapuan
    # tertua), terbaru dibaca hidup tahap 1 tanpa tahap 2.
    generation = graph_svc._cache_generation
    graph_svc._store_stats_oldest(("traffic", (158,)), T1, generation)
    graph_svc._store_stats_oldest(("signal", (158,)), S1, generation)
    db = _EdgeDb(rank=RANK_TERUKUR)
    out = await graph_svc._stats_edges_scoped(db, (158,))
    assert out == {"traffic": (T1, T_HI), "signal": (S1, S_HI)}
    assert db.stage2_called is False
    assert all(f"LIMIT {graph_svc._STATS_EDGE_SCAN_CAP_OLDEST}" not in sql
               for sql in db.statements)


# --- E165-2: penyegar satu lintasan tergrup ---------------------------------


class _GroupedRefreshDb:
    """Sesi semu penyegar tergrup: satu lintasan per jenis
    membawa hitungan + ujung tertua per OLT (putaran 216 E):
    traffic {101: (30, T1), 102: (11, T0), 103: (5, T1)},
    signal {101: (7, S1), 102: (3, S0)}; OLT 103 tanpa baris
    signal is not muncul sebagai kelompok signal."""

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
            return [(101, 30, T1), (102, 11, T0), (103, 5, T1)]
        return [(101, 7, S1), (102, 3, S0)]


async def test_penyegar_satu_lintasan_semua_cakupan():
    for scope in ((101,), (101, 102), (103,), (999,)):
        graph_svc._store_stats_count(("traffic", scope), 1, graph_svc._cache_generation)
    sessions: list[_GroupedRefreshDb] = []

    def factory():
        db = _GroupedRefreshDb()
        sessions.append(db)
        return db

    await graph_svc._refresh_stats_once(session_factory=factory)
    # Satu sesi, dua pernyataan tergrup (satu per jenis) yang
    # masing-masing membawa count + min(sampled_at), berapa pun
    # cakupannya (putaran 216 E: ujung tertua menumpang
    # lintasan count, tanpa pernyataan probe terpisah). Bentuk
    # lama: satu sesi + count gabungan per cakupan (5 sesi
    # untuk 5 cakupan di sini).
    assert len(sessions) == 1
    sqls = sessions[0].statements
    count_sqls = [s for s in sqls if "count(*)" in s]
    assert len(count_sqls) == 2
    assert all("GROUP BY onus.olt_id" in s for s in count_sqls)
    assert all("JOIN onus" in s for s in count_sqls)
    assert all("min(" in s for s in count_sqls)
    assert len([s for s in sqls if "set_config" not in s]) == 2
    # Angka per cakupan = jumlah kelompok OLT-nya.
    counts = graph_svc._stats_count_cache
    assert counts[("traffic", None)][1] == 46
    assert counts[("signal", None)][1] == 10
    assert counts[("traffic", (101,))][1] == 30
    assert counts[("traffic", (101, 102))][1] == 41
    assert counts[("signal", (101, 102))][1] == 10
    assert counts[("traffic", (103,))][1] == 5
    # OLT tanpa baris histori/onus: nol jujur, bukan hilang.
    assert counts[("traffic", (999,))][1] == 0
    assert counts[("signal", (999,))][1] == 0
    # Ujung tertua per cakupan = minimum kelompok OLT-nya.
    oldest = graph_svc._stats_oldest_cache
    assert oldest[("traffic", (101,))][2] == T1
    assert oldest[("traffic", (101, 102))][2] == T0
    assert oldest[("signal", (101, 102))][2] == S0
    assert oldest[("traffic", (103,))][2] == T1
    # OLT tanpa kelompok jenis itu (103 tanpa baris signal)
    # dan OLT tanpa baris onus sama-sama menjawab None.
    assert oldest[("signal", (103,))][2] is None
    assert oldest[("traffic", (999,))][2] is None
    assert ("traffic", None) not in oldest


async def test_penyegar_tanpa_cakupan_ter_scope_tidak_simpan_tertua():
    # Cache kosong: hanya cakupan None yang disegarkan. min()
    # ikut lintasan count yang sama (putaran 216 E), tetapi
    # ujung tertua tidak pernah disimpan untuk cakupan None.
    sessions: list[_GroupedRefreshDb] = []

    def factory():
        db = _GroupedRefreshDb()
        sessions.append(db)
        return db

    await graph_svc._refresh_stats_once(session_factory=factory)
    assert len(sessions) == 1
    assert len([s for s in sessions[0].statements
                if "set_config" not in s]) == 2
    assert graph_svc._stats_count_cache[("traffic", None)][1] == 46
    assert graph_svc._stats_oldest_cache == {}


async def test_penyegar_tergrup_tidak_menyimpan_sesudah_invalidasi():
    graph_svc._store_stats_count(("traffic", (101,)), 1, graph_svc._cache_generation)

    def factory():
        return _GroupedRefreshDb(
            on_count=graph_svc._invalidate_stats_counts)

    await graph_svc._refresh_stats_once(session_factory=factory)
    assert graph_svc._stats_count_cache == {}
    assert graph_svc._stats_oldest_cache == {}


def test_penggabung_cakupan_dari_kelompok_olt():
    by_olt = {101: 30, 102: 11}
    assert graph_svc._scope_count_from_by_olt(by_olt, None) == 41
    assert graph_svc._scope_count_from_by_olt(by_olt, (102, 999)) == 11
    assert graph_svc._scope_count_from_by_olt(by_olt, ()) == 0
    assert graph_svc._scope_count_from_by_olt({}, None) == 0
    oldest = {101: T1, 102: T0, 103: None}
    assert graph_svc._scope_oldest_from_by_olt(oldest, (101, 102)) == T0
    assert graph_svc._scope_oldest_from_by_olt(oldest, (103,)) is None
    assert graph_svc._scope_oldest_from_by_olt(oldest, (999,)) is None
    assert graph_svc._scope_oldest_from_by_olt(oldest, ()) is None


# --- F165: paritas bentuk tergrup vs bentuk per cakupan (DB nyata) ----------


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


async def test_tergrup_sama_dengan_per_cakupan_db_nyata():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    ids: dict = {}
    try:
        async with SessionLocal() as db:
            admin = User(username=f"adm165{tag}", full_name="Admin",
                         password_hash="x", role="admin", is_active=True)
            db.add(admin)
            await db.flush()
            olt_a = Olt(name=f"OLT165A-{tag}", host="192.0.2.1",
                        vendor="zte", model="C320", cli_username="x",
                        cli_password_enc=b"x", snmp_community_enc=b"x",
                        owner_id=admin.id, pon_port_count=16,
                        is_active=True)
            olt_b = Olt(name=f"OLT165B-{tag}", host="192.0.2.2",
                        vendor="zte", model="C320", cli_username="x",
                        cli_password_enc=b"x", snmp_community_enc=b"x",
                        owner_id=admin.id, pon_port_count=16,
                        is_active=True)
            db.add_all([olt_a, olt_b])
            await db.flush()
            pon_a = PonPort(olt_id=olt_a.id, slot=1, port=1)
            pon_b = PonPort(olt_id=olt_b.id, slot=1, port=1)
            db.add_all([pon_a, pon_b])
            await db.flush()
            onu_a = Onu(olt_id=olt_a.id, pon_port_id=pon_a.id,
                        onu_index=1,
                        serial_number=f"SN165A{tag}".upper(),
                        status="online")
            # ONU ter-soft-delete di OLT A: historinya tetap
            # ikut hitungan dan ujung ter-scope pada kedua
            # bentuk (join tanpa saringan deleted_at).
            onu_del = Onu(olt_id=olt_a.id, pon_port_id=pon_a.id,
                          onu_index=2,
                          serial_number=f"SN165D{tag}".upper(),
                          status="offline",
                          deleted_at=datetime.now(UTC))
            onu_b = Onu(olt_id=olt_b.id, pon_port_id=pon_b.id,
                        onu_index=1,
                        serial_number=f"SN165B{tag}".upper(),
                        status="online")
            db.add_all([onu_a, onu_del, onu_b])
            await db.flush()
            ids = {"admin": admin.id, "olt_a": olt_a.id,
                   "olt_b": olt_b.id, "pon_a": pon_a.id,
                   "pon_b": pon_b.id, "onu_a": onu_a.id,
                   "onu_del": onu_del.id, "onu_b": onu_b.id}
            now = datetime.now(UTC).replace(microsecond=0)
            ids["now"] = now
            db.add_all([
                OnuTrafficHistory(onu_id=onu_a.id, in_octets=1000,
                                  out_octets=2000, in_bps=100,
                                  out_bps=200,
                                  sampled_at=now - timedelta(hours=5)),
                OnuTrafficHistory(onu_id=onu_a.id, in_octets=3000,
                                  out_octets=4000, in_bps=300,
                                  out_bps=400,
                                  sampled_at=now - timedelta(hours=1)),
                # Sampel ONU terhapus lebih tua dari semua:
                # ujung tertua OLT A wajib membacanya.
                OnuTrafficHistory(onu_id=onu_del.id, in_octets=500,
                                  out_octets=600, in_bps=50,
                                  out_bps=60,
                                  sampled_at=now - timedelta(hours=9)),
                OnuTrafficHistory(onu_id=onu_b.id, in_octets=1000,
                                  out_octets=2000, in_bps=100,
                                  out_bps=200,
                                  sampled_at=now - timedelta(hours=3)),
                OnuSignalHistory(onu_id=onu_a.id, rx_power_dbm=-20.0,
                                 status="online",
                                 sampled_at=now - timedelta(hours=4)),
                OnuSignalHistory(onu_id=onu_b.id, rx_power_dbm=-21.0,
                                 status="online",
                                 sampled_at=now - timedelta(hours=2)),
            ])
            await db.commit()
        now = ids["now"]
        ghost = 999_999_999
        async with SessionLocal() as db:
            counts_by_olt, oldest_by_olt = \
                await graph_svc._compute_stats_by_olt(db)
            # Kelompok mentah: A traffic 3 (termasuk ONU
            # terhapus), B traffic 1; tertua A dari ONU terhapus.
            assert counts_by_olt["traffic"][ids["olt_a"]] == 3
            assert counts_by_olt["traffic"][ids["olt_b"]] == 1
            assert oldest_by_olt["traffic"][ids["olt_a"]] == \
                now - timedelta(hours=9)
            for scope in (None, (ids["olt_a"],),
                          (ids["olt_a"], ids["olt_b"]), (ghost,)):
                expected_counts = await graph_svc._compute_stats_counts(
                    db, scope, list(graph_svc.MODELS))
                for kind in graph_svc.MODELS:
                    assert graph_svc._scope_count_from_by_olt(
                        counts_by_olt[kind], scope) == \
                        expected_counts[kind], (scope, kind)
                if scope is None:
                    continue
                expected_oldest = await graph_svc._stats_edges_compute(
                    db, scope, [(kind, False)
                                for kind in graph_svc.MODELS])
                for kind in graph_svc.MODELS:
                    assert graph_svc._scope_oldest_from_by_olt(
                        oldest_by_olt[kind], scope) == \
                        expected_oldest[(kind, False)], (scope, kind)
    finally:
        if ids:
            async with SessionLocal() as db:
                onu_ids = [ids["onu_a"], ids["onu_del"], ids["onu_b"]]
                await db.execute(delete(OnuTrafficHistory).where(
                    OnuTrafficHistory.onu_id.in_(onu_ids)))
                await db.execute(delete(OnuSignalHistory).where(
                    OnuSignalHistory.onu_id.in_(onu_ids)))
                await db.execute(delete(Onu).where(
                    Onu.id.in_(onu_ids)))
                await db.execute(delete(PonPort).where(
                    PonPort.id.in_([ids["pon_a"], ids["pon_b"]])))
                await db.execute(delete(Olt).where(
                    Olt.id.in_([ids["olt_a"], ids["olt_b"]])))
                await db.execute(delete(User).where(
                    User.id == ids["admin"]))
                await db.commit()
