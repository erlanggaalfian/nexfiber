"""Putaran 129 area E (kinerja) dan F (tes).

E129-1: agregasi keranjang _points_by_onu (histori traffic per ONU,
batch Graph Data 12 grafik) is not lagi ORDER BY (onu_id, bin) di
SQL. Urutan itu memaksa Postgres mengurutkan seluruh sampel mentah
rentang sebelum GroupAggregate berhenti (terukur produksi
2026-12-07, 12 ONU: 30d/2h 186,2 ms dengan external merge spill
4,2 MB atas 101.828 rows; 7d/30m 34,1 ms). Tanpa ORDER BY planner
memakai HashAggregate atas indeks (onu_id, sampled_at) dan titik
hasil per ONU (<= 360) diurutkan di Python: 69,4 ms dan 25,8 ms
pada data yang sama, baris hasil identik (EXCEPT 0 baris beda).
Cabang mentah 24h tetap ORDER BY (onu_id, sampled_at): urutan itu
adalah urutan indeksnya sendiri, tanpa biaya sortir.

Audit E129 tanpa perubahan (bukti EXPLAIN produksi 2026-12-07,
armada 2.562 ONU aktif, traffic 3,18 jt baris, signal 1,75 jt):
dashboard counts 13,3 ms, daftar OLT 5,0 ms, monitoring PON 1,0 ms,
signal per ONU 30d 5,7 ms index-only, klaim job 0,17 ms, pending
0,21 ms, rollup traffic armada 30d 1,4 dtk (bentuk GroupAggregate
indeks mengalahkan HashAggregate 2,2-3,4 dtk), probe tak-tercakup
rollup 106 ms ber-cache 10 dtk. Window count Configured
dipertahankan: CTE halaman+total terukur lebih lambat on skala
armada ini (10,5 melawan 9,9 ms) karena count terpisah memindai
ulang; pola E126-1 only menang saat WindowAgg menahan himpunan
besar (jobs 142 rb baris). B5 (INCLUDE klaim jobs) is not perlu:
klaim sudah Index Scan ix_jobs_status_id 26 buffer. B8 (INCLUDE
octet on indeks traffic) ditunda dengan bukti: _previous sampler
39,9 -> 27,7 ms per siklus 5-minute time limit is not sebanding rebuild indeks
tabel 3,18 jt baris + amplifikasi tulis jalur insert terpanas;
12939 heap fetch varian index-only menunjukkan visibility map,
not kolom indeks, adalah biayanya. Hitungan stats dingin 405 ms
tetap dimitigasi TTL 300 dtk (count paksa index-only terukur lebih
lambat, 582 ms).

F129: bentuk statement E129-1 (tanpa ORDER BY, date_bin timedelta),
pengurutan + jepitan label dari baris SQL acak, kesetaraan batch
30d on DB nyata (skip jujur tanpa Postgres), dan invariant hasil
audit: _previous only kolom delta + batas since, hitungan stats
count() satu statement gabungan, dashboard is not menarik total/raw
log.
"""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, select, text
from sqlalchemy.dialects import postgresql

from app.core.db import SessionLocal, engine
from app.models.olt import Olt, PonPort
from app.models.onu import Onu, OnuTrafficHistory
from app.models.user import User
from app.services import dashboard_service
from app.services import graph_data_service as graph_svc
from app.services import onu_traffic_history_service as hsvc


def _sql(stmt) -> str:
    return str(stmt.compile(dialect=postgresql.dialect())).lower()


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


class _PointsDb:
    """DB palsu _points_by_onu: satu execute menjawab baris
    (onu_id, bucket, avg_in, avg_out) dalam urutan yang diberikan
    tes (sengaja acak: SQL is not lagi menjanjikan urutan)."""

    def __init__(self, rows=()):
        self.rows = list(rows)
        self.execute_sql: list[str] = []
        self.execute_params: list[dict] = []

    async def execute(self, stmt, *args, **kwargs):
        compiled = stmt.compile(dialect=postgresql.dialect())
        self.execute_sql.append(str(compiled).lower())
        self.execute_params.append(compiled.params)
        return list(self.rows)


# --- E129-1: bentuk statement keranjang tanpa ORDER BY -----------------------

@pytest.mark.asyncio
async def test_points_keranjang_tanpa_order_by_satu_statement():
    base = datetime(2026, 12, 5, 10, 0, tzinfo=UTC)
    db = _PointsDb(rows=[(7, base, 250.0, 500.0)])
    out = await hsvc._points_by_onu(db, [7], "30d")
    assert [p.in_bps for p in out[7]] == [250]
    assert len(db.execute_sql) == 1
    sql = db.execute_sql[0]
    assert "order by" not in sql
    assert "group by" in sql and "date_bin" in sql
    # Penjaga bug 2026-12-02: interval date_bin adalah timedelta.
    assert any(isinstance(v, timedelta)
               for v in db.execute_params[0].values())


@pytest.mark.asyncio
async def test_points_mentah_24h_tetap_order_by_indeks():
    db = _PointsDb(rows=[])
    out = await hsvc._points_by_onu(db, [7], "24h")
    assert out == {}
    sql = db.execute_sql[0]
    # Cabang mentah mengurutkan per urutan indeks (onu_id,
    # sampled_at) sendiri: tanpa sortir tambahan di planner.
    assert "order by onu_traffic_history.onu_id, " \
        "onu_traffic_history.sampled_at" in sql
    assert "group by" not in sql


@pytest.mark.asyncio
async def test_points_baris_acak_terurut_dan_label_terjepit():
    now = datetime.now(UTC)
    # Bucket pertama berlabel sebelum since (date_bin 2 jam atas
    # sampel pertama): jepitan harus mengenai titik terawal,
    # bukan baris pertama yang kebetulan kembali dari SQL.
    first = now - timedelta(days=30) - timedelta(minutes=30)
    rows = [
        (7, first + timedelta(hours=4), 300.0, 600.0),
        (9, first + timedelta(hours=2), None, None),
        (7, first, 100.0, 200.0),
        (7, first + timedelta(hours=2), 200.4, 400.6),
        (9, first, 50.0, 25.0),
    ]
    db = _PointsDb(rows=rows)
    out = await hsvc._points_by_onu(db, [7, 9], "30d")
    stamps7 = [p.sampled_at for p in out[7]]
    assert stamps7 == sorted(stamps7)
    assert [p.in_bps for p in out[7]] == [100, 200, 300]
    assert [p.out_bps for p in out[7]] == [200, 401, 600]
    # Titik pertama terjepit ke awal rentang (since), nilai tetap.
    assert out[7][0].sampled_at > first
    assert out[7][0].sampled_at >= now - timedelta(days=30, seconds=5)
    # Bucket semua-None tetap null dan ikut terurut.
    assert [p.in_bps for p in out[9]] == [50, None]


# --- F129: invariant hasil audit E -------------------------------------------

@pytest.mark.asyncio
async def test_previous_hanya_kolom_delta_dan_berbatas_since():
    captured = {}

    class _Db:
        bind = SimpleNamespace(
            dialect=SimpleNamespace(name="postgresql"))

        async def execute(self, stmt, *args, **kwargs):
            captured["sql"] = _sql(stmt)
            return []

    since = datetime(2026, 12, 7, tzinfo=UTC)
    out = await hsvc._previous(_Db(), [11, 12], since=since)
    assert out == {}
    sql = captured["sql"]
    # Bentuk Postgres sejak putaran 228 E adalah probe lateral
    # per ONU (berhenti pada baris pertama indeks), bukan
    # DISTINCT ON yang memindai seluruh sampel jendela.
    assert "lateral" in sql
    assert "distinct on" not in sql
    assert "sampled_at >=" in sql
    # Hanya kolom yang dibaca delta: entitas penuh menarik kolom
    # lain (mis. created_at) per ONU tiap siklus sampler.
    assert "in_octets" in sql and "out_octets" in sql
    assert "created_at" not in sql and "in_bps" not in sql


def test_stats_count_stmt_count_bukan_count_id():
    stmt = graph_svc._stats_count_stmt(OnuTrafficHistory, None)
    sql = _sql(stmt)
    assert "count(*)" in sql
    assert "count(onu_traffic_history.id)" not in sql


@pytest.mark.asyncio
async def test_dashboard_tidak_menarik_total_dan_raw_log(monkeypatch):
    captured = {}

    async def fake_search_logs(db, user, **kwargs):
        captured.update(kwargs)
        return SimpleNamespace(items=[])

    async def fake_counts(db, scope):
        return [], 0

    async def fake_list_rows(db, user, onu_counts=None):
        return []

    async def fake_attention(db, scope, by_kind=None):
        return [], 0, {}

    async def fake_count_pending(db, scope):
        return 0

    class _Db:
        async def rollback(self):
            pass

        async def execute(self, stmt, *args, **kwargs):
            return None

    monkeypatch.setattr(dashboard_service.activity_log_service,
                        "search_logs", fake_search_logs)
    monkeypatch.setattr(dashboard_service.onu_repo,
                        "dashboard_counts_and_pending", fake_counts)
    monkeypatch.setattr(dashboard_service.olt_service,
                        "list_rows", fake_list_rows)
    monkeypatch.setattr(dashboard_service.onu_repo,
                        "per_olt_onu_counts", lambda rows: {})
    monkeypatch.setattr(dashboard_service.onu_repo,
                        "active_dashboard_counts",
                        lambda rows, ids: ({}, {}, {}))
    monkeypatch.setattr(dashboard_service.onu_repo,
                        "attention_onus", fake_attention)
    monkeypatch.setattr(dashboard_service.onu_repo,
                        "count_pending", fake_count_pending)
    viewer = User(id=1, username="r129", full_name="r129",
                  role="superadmin")
    await dashboard_service.summary(_Db(), viewer)
    # Polling dashboard tidak boleh memindai total activity_logs
    # maupun mengangkut transkrip CLI mentah (audit E129).
    assert captured["need_total"] is False
    assert captured["include_raw"] is False
    # 11 = 10 tampil + 1 baris penanda jendela terpotong
    # (putaran 323), tetap tanpa COUNT total.
    assert captured["size"] == 11


# --- F129: kesetaraan DB nyata (skip jujur tanpa Postgres) -------------------

@pytest.mark.asyncio
async def test_db_batch_30d_rata_rata_keranjang_terurut():
    if not await _db_up():
        pytest.skip("Postgres lokal is not terjangkau")
    tag = "r129p"
    ids = SimpleNamespace(user_ids=[], olt_ids=[], pon_ids=[], onu_ids=[])
    base = datetime.now(UTC).replace(minute=0, second=0,
                                      microsecond=0) - timedelta(days=3)
    serials = [f"R129P000000{i}" for i in (1, 2)]
    try:
        async with SessionLocal() as db:
            admin = User(username=f"{tag}_a", full_name=tag,
                         password_hash="x", role="superadmin")
            db.add(admin)
            await db.flush()
            ids.user_ids.append(admin.id)
            olt = Olt(name=f"{tag}-olt", host="10.0.0.129", vendor="zte",
                      model="C320", cli_username="x",
                      cli_password_enc=b"x", snmp_community_enc=b"x",
                      pon_port_count=16, owner_id=admin.id)
            db.add(olt)
            await db.flush()
            ids.olt_ids.append(olt.id)
            pon = PonPort(olt_id=olt.id, slot=1, port=1)
            db.add(pon)
            await db.flush()
            ids.pon_ids.append(pon.id)
            onus = []
            for i, serial in enumerate(serials, start=1):
                onu = Onu(serial_number=serial, olt_id=olt.id,
                          pon_port_id=pon.id, onu_index=i,
                          status="online")
                db.add(onu)
                await db.flush()
                ids.onu_ids.append(onu.id)
                onus.append(onu)
            # Sampel disisipkan tidak berurutan waktu: hasil batch
            # tetap rata-rata keranjang 2 jam yang sama dan titik
            # menaik, berapa pun urutan fisik barisnya.
            samples = [
                (onus[0].id, base + timedelta(hours=4), 900),
                (onus[1].id, base + timedelta(hours=2), 70),
                (onus[0].id, base, 100),
                (onus[0].id, base + timedelta(minutes=30), 300),
                (onus[1].id, base, 50),
                (onus[0].id, base + timedelta(hours=2), None),
            ]
            for n, (onu_id, at, bps) in enumerate(samples):
                db.add(OnuTrafficHistory(
                    onu_id=onu_id, sampled_at=at,
                    in_octets=1000 * (n + 1), out_octets=2000 * (n + 1),
                    in_bps=bps, out_bps=None if bps is None else bps * 2))
            await db.commit()
        async with SessionLocal() as db:
            batch = await hsvc.history_batch(db, serials, "30d", admin)
            by_serial = {b.serial_number: b.points for b in batch}
            p1 = by_serial[serials[0]]
            assert [p.in_bps for p in p1] == [200, None, 900]
            assert [p.sampled_at for p in p1] == sorted(
                p.sampled_at for p in p1)
            p2 = by_serial[serials[1]]
            assert [p.in_bps for p in p2] == [50, 70]
            # Satuan dan batch identik (satu rumus _points_by_onu).
            single = await hsvc.history(db, serials[0], "30d", admin)
            assert [(p.sampled_at, p.in_bps) for p in single] == \
                [(p.sampled_at, p.in_bps) for p in p1]
    finally:
        if await _db_up():
            async with SessionLocal() as db:
                await db.execute(delete(OnuTrafficHistory).where(
                    OnuTrafficHistory.onu_id.in_(ids.onu_ids or [0])))
                await db.execute(delete(Onu).where(
                    Onu.id.in_(ids.onu_ids or [0])))
                await db.execute(delete(PonPort).where(
                    PonPort.id.in_(ids.pon_ids or [0])))
                await db.execute(delete(Olt).where(
                    Olt.id.in_(ids.olt_ids or [0])))
                await db.execute(delete(User).where(
                    User.id.in_(ids.user_ids or [0])))
                await db.commit()
