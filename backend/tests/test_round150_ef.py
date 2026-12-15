"""Putaran 150 area E (kinerja) + F (tes).

E150-1: kandidat jalur ekor anti-join cakupan rollup
(_uncovered_onu_ids_tail) is not lagi membaca jendela tepi awal
[start, ceil(start)). ONU ber-sampel only on tepi awal itu
tidak menyumbang baris on jalur rollup maupun hibrida
(keduanya mulai dari ceil(start)), jadi membacanya hanya
memaksa hibrida menggantikan rollup murni dan menghitung ONU
mati sejak awal rentang ke plafon hibrida. Terukur produksi
2026-12-08 (traffic 1d, cakupan semua, hangat): 56,0 ms menjadi
46,2 ms, daftar kedua bentuk sama on data saat itu.

E150-2: pencarian Configured (onu_repo.search) memakai CTE
halaman+total satu statement (pola list_jobs_with_total
putaran 117), not window count yang membaca seluruh
himpunan terfilter sebelum LIMIT berhenti. Terukur produksi
2026-12-08: halaman bawaan sortir serial 40,1 ms menjadi
8,1 ms, q ILIKE 15,7 ms menjadi 8,2 ms, sortir rx setara
(9,7 vs 9,3 ms). Halaman kosong on offset berapa pun tetap
membawa total lewat LEFT JOIN CTE total, tanpa statement
count cadangan. Ekspor CSV tetap subquery window (totalnya
terbaca dari partisi pertama aliran).

F150: pin plafon hibrida on daftar ekor (501 straggler ekor
menjawab None, 500 tetap daftar), penyebut _points tidak
pernah di bawah terukur (histori ONU ter-soft-delete yang
masih menyumbang), dan paritas total daftar CTE dengan total
ekspor window on data yang sama.

Tes DB di berkas ini wajib dijalankan di server saat deploy
(Postgres tes lokal is not terjangkau -> skip jujur).
"""

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import delete
from sqlalchemy.dialects import postgresql

from app.core.db import SessionLocal, engine
from app.models.olt import Olt, PonPort
from app.models.onu import Onu, OnuGraphRollup, OnuSignalHistory
from app.models.user import User
from app.repositories import onu_repo
from app.services import graph_data_service as svc

BASE = datetime(2026, 12, 8, tzinfo=UTC)


def _sql(stmt) -> str:
    return str(stmt.compile(dialect=postgresql.dialect()))


def _params(stmt) -> dict:
    return stmt.compile(dialect=postgresql.dialect()).params


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.exec_driver_sql("SELECT 1")
        return True
    except Exception:
        return False


# --- E150-1: kandidat ekor tanpa jendela tepi awal ---------------------------


class _TailDb:
    """DB palsu Postgres anti-join ekor: probe rollup lalu
    statement kandidat+anti-probe, dibedakan dari bentuk SQL."""

    bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

    def __init__(self, uncovered=(12,)):
        self.lo = BASE - timedelta(days=40)
        self.hi = BASE + timedelta(hours=23, minutes=30)
        self.raw_min = self.lo
        self.uncovered = list(uncovered)
        self.statements: list[str] = []
        self.params: list[dict] = []

    async def execute(self, stmt, *args, **kwargs):
        sql = _sql(stmt)
        lower = sql.lower()
        self.statements.append(sql)
        self.params.append(_params(stmt))
        if "min(" in lower and "max(" in lower:
            return SimpleNamespace(
                one=lambda: (self.lo, self.hi, self.raw_min))
        return SimpleNamespace(
            scalars=lambda: SimpleNamespace(
                all=lambda: list(self.uncovered)))


@pytest.mark.asyncio
async def test_e1501_kandidat_ekor_satu_jendela_tanpa_tepi_awal():
    svc._coverage_cache.clear()
    svc._rollup_probe_cache.clear()
    db = _TailDb()
    start = BASE + timedelta(minutes=10)
    end = BASE + timedelta(hours=24)
    assert await svc._uncovered_onu_ids(
        db, "traffic", start, end, [11, 12, 13, 14]) == [12]
    assert len(db.statements) == 2  # probe + statement gabungan
    sql = db.statements[1].lower()
    # Kandidat DISTINCT hanya jendela ekor [hi, end): satu
    # batas bawah sampled_at, bukan dua jendela putaran 144.
    assert sql.count("sampled_at >=") == 1
    assert sql.count("exists") == 1
    params = db.params[1]
    assert start not in params.values()
    assert db.hi in params.values()
    assert end in params.values()
    # ceil(start) tetap batas anti-probe rollup.
    assert BASE + timedelta(minutes=30) in params.values()


@pytest.mark.asyncio
async def test_f150_plafon_hibrida_dihitung_dari_straggler_ekor():
    svc._coverage_cache.clear()
    svc._rollup_probe_cache.clear()
    start = BASE + timedelta(minutes=10)
    end = BASE + timedelta(hours=24)
    # Tepat plafon: daftar tetap dilayani hibrida.
    db = _TailDb(uncovered=list(range(1, svc._HYBRID_MAX_UNCOVERED + 1)))
    got = await svc._uncovered_onu_ids(
        db, "traffic", start, end, list(range(1, 600)))
    assert got == list(range(1, svc._HYBRID_MAX_UNCOVERED + 1))
    # Satu di atas plafon: None, seri jatuh ke mentah penuh.
    svc._coverage_cache.clear()
    svc._rollup_probe_cache.clear()
    db = _TailDb(uncovered=list(range(1, svc._HYBRID_MAX_UNCOVERED + 2)))
    assert await svc._uncovered_onu_ids(
        db, "traffic", start, end, list(range(1, 600))) is None


@pytest.mark.asyncio
async def test_db_e1501_tepi_awal_tidak_mengubah_baris_seri():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    svc._coverage_cache.clear()
    svc._rollup_probe_cache.clear()
    ids: dict[str, int] = {}
    admin_id = olt_id = pon_id = None
    try:
        async with SessionLocal() as db:
            admin = User(username=f"r150_{tag}", full_name=tag,
                         password_hash="x", role="admin", is_active=True)
            db.add(admin)
            await db.flush()
            olt = Olt(name=f"r150_{tag}", host="192.0.2.150",
                      vendor="zte", model="C320", cli_username="x",
                      cli_password_enc=b"x", snmp_community_enc=b"x",
                      owner_id=admin.id, pon_port_count=16,
                      is_active=True,
                      cli_port=31000 + int(tag, 16) % 20000)
            db.add(olt)
            await db.flush()
            pon = PonPort(olt_id=olt.id, slot=1, port=1)
            db.add(pon)
            await db.flush()
            for idx, key in enumerate(
                    ("covered", "edge", "straggler"), start=1):
                onu = Onu(olt_id=olt.id, pon_port_id=pon.id,
                          onu_index=idx,
                          serial_number=f"R150{tag}{idx}",
                          status="online")
                db.add(onu)
                await db.flush()
                ids[key] = onu.id
            # Basis jauh di masa depan per tag: hi probe rollup
            # bersifat global, basis ini menjadi maksimum global.
            base = datetime(2027, 4, 1, tzinfo=UTC) + timedelta(
                days=int(tag[:2], 16))
            for step in range(8):
                db.add(OnuSignalHistory(
                    onu_id=ids["covered"], status="online",
                    rx_power_dbm=-20.0, olt_rx_power_dbm=-30.0,
                    sampled_at=base + timedelta(minutes=30 * step),
                    source="optical"))
            # edge hanya ber-sampel pada tepi awal rentang tak
            # selaras (start = base+10m, ceil = base+30m).
            db.add(OnuSignalHistory(
                onu_id=ids["edge"], status="online",
                rx_power_dbm=-19.0, olt_rx_power_dbm=-30.0,
                sampled_at=base + timedelta(minutes=12),
                source="optical"))
            await db.commit()
            admin_id, olt_id, pon_id = admin.id, olt.id, pon.id
        end = base + timedelta(hours=4)
        async with SessionLocal() as db:
            await svc.recompute_rollup(db, base, end, kinds=("signal",))
            await db.commit()
            # Straggler ekor sesudah refresh: sampel pada bucket
            # hi (base+3:30) tanpa baris rollup.
            db.add(OnuSignalHistory(
                onu_id=ids["straggler"], status="online",
                rx_power_dbm=-21.0, olt_rx_power_dbm=-30.0,
                sampled_at=base + timedelta(hours=3, minutes=45),
                source="optical"))
            await db.commit()
        start = base + timedelta(minutes=10)
        scope = sorted(ids.values())
        async with SessionLocal() as db:
            full = await svc._uncovered_onu_ids_full(
                db, "signal", start, end, scope, None, True,
                tuple(scope))
            assert full == sorted([ids["edge"], ids["straggler"]])
            # Jalur ekor (lewat _uncovered_onu_ids) melewatkan
            # edge, tetapi baris serinya sama persis dengan
            # hibrida daftar penuh.
            svc._coverage_cache.clear()
            svc._rollup_probe_cache.clear()
            got = await svc._uncovered_onu_ids(
                db, "signal", start, end, scope)
            assert got == [ids["straggler"]]
            rows, source = await svc._series_rows_with_source(
                db, "signal", start, end, scope, 30)
            rows_full = await svc._series_rows_hybrid(
                db, "signal", start, end, scope, 30, full)
            assert source == "raw"  # hibrida melaporkan mentah
            assert rows == rows_full
            # Tanpa straggler ekor: tidak ada tak tercakup, seri
            # dilayani rollup murni dan edge tetap tidak
            # menyumbang titik (bucket parsial awal dilewati).
            await db.execute(delete(OnuSignalHistory).where(
                OnuSignalHistory.onu_id == ids["straggler"]))
            await db.commit()
            svc._coverage_cache.clear()
            svc._rollup_probe_cache.clear()
            assert await svc._uncovered_onu_ids(
                db, "signal", start, end, scope) == []
            rows2, source2 = await svc._series_rows_with_source(
                db, "signal", start, end, scope, 30)
            assert source2 == "rollup"
            assert rows2 == await svc._series_rows_rollup(
                db, "signal", start, end, scope, 30)
    finally:
        if ids:
            async with SessionLocal() as db:
                onu_ids = list(ids.values())
                await db.execute(delete(OnuGraphRollup).where(
                    OnuGraphRollup.onu_id.in_(onu_ids)))
                await db.execute(delete(OnuSignalHistory).where(
                    OnuSignalHistory.onu_id.in_(onu_ids)))
                await db.execute(delete(Onu).where(Onu.id.in_(onu_ids)))
                await db.execute(delete(PonPort).where(
                    PonPort.id == pon_id))
                await db.execute(delete(Olt).where(Olt.id == olt_id))
                await db.execute(delete(User).where(User.id == admin_id))
                await db.commit()


# --- E150-2: pencarian Configured CTE halaman+total ---------------------------


class _SearchDb:
    """DB palsu pencarian ONU: baris execute apa adanya, ambang
    rx_warn dibedakan dari teks settings-nya."""

    def __init__(self, rows):
        self._rows = rows
        self.execute_stmts: list = []
        self.scalar_stmts: list = []

    async def execute(self, stmt):
        self.execute_stmts.append(stmt)
        if "settings" in str(stmt):
            return SimpleNamespace(all=lambda: [(1, "-27.5")])
        return list(self._rows)

    async def scalar(self, stmt):
        self.scalar_stmts.append(stmt)
        return 0


def _search_kwargs(**over):
    base = dict(q=None, olt_id=None, pon_port_id=None, state=None,
                download_speed_profile_id=None,
                upload_speed_profile_id=None,
                sort="serial", page=1, size=10)
    base.update(over)
    return base


@pytest.mark.asyncio
async def test_e1502_search_satu_statement_cte_tanpa_window():
    rows = [tuple(range(13)) + (7,), tuple(range(13)) + (7,)]
    db = _SearchDb(rows)
    found, total = await onu_repo.search(db, None, **_search_kwargs())
    assert total == 7
    assert found == [tuple(range(13)), tuple(range(13))]
    assert len(db.execute_stmts) == 1
    assert db.scalar_stmts == []
    sql = _sql(db.execute_stmts[0])
    assert "count(*) OVER" not in sql
    assert "page AS" in sql and "total AS" in sql
    # LIMIT berhenti di CTE halaman, sebelum join tampilan.
    assert sql.index("LIMIT") < sql.index("FROM total")
    assert "LEFT OUTER JOIN onus ON onus.id = page.id" in sql


@pytest.mark.asyncio
async def test_e1502_search_halaman_kosong_total_tanpa_count_cadangan():
    # Baris total ber-Onu NULL (LEFT JOIN CTE total): total
    # tetap terbaca pada offset berapa pun, satu statement.
    db = _SearchDb([(None,) * 13 + (42,)])
    found, total = await onu_repo.search(
        db, None, **_search_kwargs(page=3, size=10))
    assert (found, total) == ([], 42)
    assert len(db.execute_stmts) == 1
    assert db.scalar_stmts == []
    db = _SearchDb([(None,) * 13 + (0,)])
    found, total = await onu_repo.search(db, None, **_search_kwargs())
    assert (found, total) == ([], 0)


@pytest.mark.asyncio
async def test_e1502_search_filter_sama_di_cte_halaman_dan_total():
    db = _SearchDb([tuple(range(13)) + (1,)])
    await onu_repo.search(db, None, **_search_kwargs(q="HWTC"))
    sql = _sql(db.execute_stmts[0]).lower()
    # Delapan kolom ILIKE dinilai sekali di CTE filtered
    # termaterialisasi (putaran 243 E): halaman dan total
    # membaca himpunan yang sama, jadi filter total tidak
    # bisa menyimpang dari filter halaman — invarian yang
    # sama yang dulu dijaga hitungan 16 ILIKE dua CTE.
    assert sql.count("ilike") == 8
    assert "filtered as materialized" in sql
    # Sortir menurun: urutan CTE halaman dan urutan luar sama.
    # Sejak putaran 356 kunci sortir rx adalah CASE nilai sah
    # (artefak tanpa bacaan menjadi NULL), jadi sortir rx ikut
    # himpunan termaterialisasi seperti sortir tanpa indeks
    # urutan lain dan sort_key dinilai menurun di kedua lapis.
    db = _SearchDb([tuple(range(13)) + (1,)])
    await onu_repo.search(db, None, **_search_kwargs(sort="-rx"))
    sql = _sql(db.execute_stmts[0])
    assert sql.count("sort_key DESC NULLS LAST") == 2
    assert "CASE WHEN (onus.rx_power_dbm >=" in sql


@pytest.mark.asyncio
async def test_e1502_search_rx_warn_ambang_di_kedua_cte():
    db = _SearchDb([tuple(range(13)) + (1,)])
    await onu_repo.search(db, None, **_search_kwargs(state="rx_warn"))
    # Statement pertama ambang per OLT, kedua CTE pencarian.
    assert len(db.execute_stmts) == 2
    sql = str(db.execute_stmts[1].compile(
        dialect=postgresql.dialect(),
        compile_kwargs={"literal_binds": True}))
    # Ambang terhitung Python (-27,5) menilai CTE halaman dan
    # CTE total; JSONB settings tidak disentuh statement ini.
    assert sql.count("-27.5") == 2
    assert "signal_warn_dbm" not in sql
    assert sql.count("JOIN olts AS") == 0
    assert sql.count("JOIN olts") == 1  # join nama OLT tampilan


@pytest.mark.asyncio
async def test_db_e1502_search_cte_paritas_ekspor_dan_ekor():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    ids: list[int] = []
    admin_id = olt_id = pon_id = None
    try:
        async with SessionLocal() as db:
            admin = User(username=f"r150s_{tag}", full_name=tag,
                         password_hash="x", role="admin", is_active=True)
            db.add(admin)
            await db.flush()
            olt = Olt(name=f"r150s_{tag}", host="192.0.2.151",
                      vendor="zte", model="C320", cli_username="x",
                      cli_password_enc=b"x", snmp_community_enc=b"x",
                      owner_id=admin.id, pon_port_count=16,
                      is_active=True,
                      cli_port=31000 + int(tag, 16) % 20000)
            db.add(olt)
            await db.flush()
            pon = PonPort(olt_id=olt.id, slot=1, port=1)
            db.add(pon)
            await db.flush()
            for idx in range(1, 4):
                onu = Onu(olt_id=olt.id, pon_port_id=pon.id,
                          onu_index=idx,
                          serial_number=f"R150S{tag}{idx}",
                          status="online", rx_power_dbm=-21.0)
                db.add(onu)
                await db.flush()
                ids.append(onu.id)
            await db.commit()
            admin_id, olt_id, pon_id = admin.id, olt.id, pon.id
        kwargs = dict(q=f"R150S{tag}", olt_id=None, pon_port_id=None,
                      state=None, download_speed_profile_id=None,
                      upload_speed_profile_id=None, sort="serial")
        async with SessionLocal() as db:
            rows, total = await onu_repo.search(
                db, None, page=1, size=2, **kwargs)
            assert total == 3 and len(rows) == 2
            assert [r[0].serial_number for r in rows] == [
                f"R150S{tag}1", f"R150S{tag}2"]
            # Ekor paginasi: total tetap 3 tanpa baris.
            rows, total = await onu_repo.search(
                db, None, page=5, size=2, **kwargs)
            assert (rows, total) == ([], 3)
            # Paritas ekspor window: total partisi pertama sama
            # dengan total daftar CTE untuk filter yang sama.
            partitions = [p async for p in onu_repo.search_export(
                db, None, sort="serial", limit=50000, chunk_size=2,
                filters=dict(q=f"R150S{tag}"))]
            exported = [r for part, _t in partitions for r in part]
            assert partitions[0][1] == 3
            assert [r[0] for r in exported] == [
                f"R150S{tag}1", f"R150S{tag}2", f"R150S{tag}3"]
    finally:
        if ids:
            async with SessionLocal() as db:
                await db.execute(delete(Onu).where(Onu.id.in_(ids)))
                await db.execute(delete(PonPort).where(
                    PonPort.id == pon_id))
                await db.execute(delete(Olt).where(Olt.id == olt_id))
                await db.execute(delete(User).where(User.id == admin_id))
                await db.commit()


# --- F150: penyebut titik seri tidak di bawah terukur -------------------------


def test_f150_points_total_tidak_di_bawah_terukur():
    ts = BASE
    # Bucket terukur 5 ONU tetapi armada bucket itu 3 (histori
    # ONU ter-soft-delete masih menyumbang): total titik adalah
    # terukur, bukan armada yang lebih kecil.
    points = svc._points(
        "signal", [(ts, -20.0, -30.0, 5, 5)],
        fleet_total=3, fleet_by_bucket={ts: 3})
    assert len(points) == 1
    assert points[0].onu_measured == 5
    assert points[0].onu_total == 5
    # Armada lebih besar dari terukur tetap menjadi penyebut.
    points = svc._points(
        "signal", [(ts, -20.0, -30.0, 5, 5)],
        fleet_total=9, fleet_by_bucket={ts: 9})
    assert points[0].onu_total == 9
