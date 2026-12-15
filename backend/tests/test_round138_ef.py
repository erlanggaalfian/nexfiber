"""Putaran 138 (E kinerja + F tes): ujung stats per arah, jumlah
float8 seri, penalaan paralel cakupan besar, indeks cakupan OLT.

Temuan produksi 2026-12-07 yang dipaku tes ini:

- E138-1: satu-satunya cakupan ter-scope nyata (OLT baru GBB,
  254 ONU) membayar sapuan berbatas 20.000 sia-sia on kedua
  ujung tertua (sampel tertuanya sebulan dari ujung global,
  peringkat >100.000) sebelum probe cadangan menjawab; sapuan
  itu 54 ms dari 55,7 ms tahap 1. Batas kini per arah
  (tertua 4.096, terbaru 8.192): tahap 1 yang sama 12,0 ms,
  kecocokan nyata is not berubah. Probe cadangan dan hitungan
  stats ter-scope sama-sama memindai heap onus penuh karena
  is not ada indeks (olt_id, id) non-parsial for subquery
  cakupan tanpa saringan deleted_at (94-154 ms); migrasi
  e2130a000030 menambahkannya.
- E138-2: tingkat dalam seri rollup menjumlah Numeric(20,2)
  per baris (560 ms seri traffic 1d); jumlah float8 setara
  persis on data produksi (selisih 0) dan menjawab 408 ms.
  Tingkat dalam mentah membawa cast yang sama supaya jalur
  cadangan mentah is not membayar sum(numeric) jutaan baris.
- E138-3: agregasi seri armada 1m serial 1.293 ms; penalaan
  paralel lokal transaksi (3 worker Partial HashAggregate)
  menjawab 552 ms for bentuk yang sama. Penalaan hanya
  for cakupan besar non-PON: cakupan 254 ONU terukur
  dirugikan parallel seq scan (280 ms).
- E138-4: autovacuum rollup dirapatkan (migrasi yang sama)
  karena refresh 15-minute time limit membuat 85.170 dari 111.639 baris
  scan 24 jam membayar heap fetch.

Tes DB nyata membuktikan kesetaraan float8 dua tingkat
termasuk baris posisi ganda satu ONU dalam satu bucket
(pindah PON di tengah bucket) dan Value bps besar.
"""

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, select, text
from sqlalchemy.dialects import postgresql

from app.core.db import SessionLocal, engine
from app.models.olt import Olt, PonPort
from app.models.onu import Onu, OnuGraphRollup, OnuTrafficHistory
from app.models.user import User
from app.services import graph_data_service as svc


def _sql(stmt) -> str:
    return str(stmt.compile(dialect=postgresql.dialect(),
                            compile_kwargs={"literal_binds": True}))


class _CaptureDb:
    """DB palsu pencatat pernyataan; bind meniru Postgres atau
    bukan, execute menjawab daftar kosong seperti tes seri lama."""

    def __init__(self, dialect_name="postgresql"):
        self.bind = SimpleNamespace(
            dialect=SimpleNamespace(name=dialect_name)) \
            if dialect_name else None
        self.stmts: list[str] = []

    async def execute(self, stmt, *a, **k):
        self.stmts.append(_sql(stmt) if not isinstance(stmt, str)
                          else stmt)
        return _ProbeRows()


class _ProbeRows(list):
    """Baris kosong yang juga menjawab probe ekor rollup
    putaran 288: (lo, hi, raw_min) kosong berarti tanpa ekor."""

    def one(self):
        return (None, None, None)


# ------------------------------------------------------- E138-1 batas per arah

async def test_batas_ujung_per_arah_dan_cadangan_tetap_jalan():
    assert svc._STATS_EDGE_SCAN_CAP_OLDEST == 4_096
    # Batas terbaru 65.536 sejak putaran 165 E (pengukuran
    # peringkat entri signal produksi di komentar konstanta);
    # asersi nilai persis diperbarui mengikuti perubahan itu.
    assert svc._STATS_EDGE_SCAN_CAP_NEWEST == 65_536
    # Batas tertua menampung satu siklus sampler armada penuh
    # (2.563 baris produksi) supaya cakupan pemegang OLT tertua
    # tetap ditemukan tahap 1; batas terbaru menampung diam
    # satu siklus (~2.300 entri) berlipat.
    assert svc._STATS_EDGE_SCAN_CAP_OLDEST > 2_563
    assert svc._STATS_EDGE_SCAN_CAP_NEWEST > 2_300


# ------------------------------------------------------- E138-2 jumlah float8

def test_tingkat_dalam_rollup_jumlah_float8():
    start = datetime(2026, 12, 6, tzinfo=UTC)
    end = start + timedelta(days=1)
    sql = _sql(svc._rollup_inner_stmt(_CaptureDb(), "traffic",
                                      start, end, None, 30))
    assert "sum(CAST(onu_graph_rollup.sum_a AS FLOAT))" in sql
    assert "sum(CAST(onu_graph_rollup.sum_b AS FLOAT))" in sql
    # Hitungan n tetap jumlah integer biasa, bukan float.
    assert "sum(onu_graph_rollup.n_a)" in sql
    assert "sum(onu_graph_rollup.n_b)" in sql


def test_tingkat_dalam_mentah_jumlah_float8_dan_date_bin_timedelta():
    start = datetime(2026, 12, 6, tzinfo=UTC)
    end = start + timedelta(days=30)
    db = _CaptureDb()
    stmt = svc._raw_inner_stmt(db, "traffic", start, end, None, 720)
    sql = _sql(stmt)
    # Sejak putaran 288 nilai traffic tersaring plausibilitas
    # per baris (CASE batas MAX_PLAUSIBLE_BPS) sebelum sum;
    # jumlah tetap float8 dan count menghitung baris yang
    # lolos saringan yang sama.
    assert "sum(CAST(CASE WHEN (onu_traffic_history.in_bps" in sql
    assert "sum(CAST(CASE WHEN (onu_traffic_history.out_bps" in sql
    assert "count(CASE WHEN (onu_traffic_history.in_bps" in sql
    # Penjaga bug 2026-12-02: interval date_bin adalah timedelta
    # terikat, bukan string.
    compiled = stmt.compile(dialect=postgresql.dialect())
    assert any(isinstance(v, timedelta)
               for v in compiled.params.values())
    # Signal: ekspresi CASE nilai sah ikut di-cast sebelum sum.
    sql_signal = _sql(svc._raw_inner_stmt(db, "signal", start, end,
                                          None, 720))
    assert "sum(CAST(CASE" in sql_signal


# ------------------------------------------------------- E138-3 penalaan paralel

async def test_paralel_hanya_cakupan_besar_non_pon():
    pg = _CaptureDb()
    await svc._set_series_parallel(pg, None)
    assert len(pg.stmts) == 1
    assert "max_parallel_workers_per_gather" in pg.stmts[0]
    assert "parallel_setup_cost" in pg.stmts[0]
    assert "parallel_tuple_cost" in pg.stmts[0]

    besar = _CaptureDb()
    await svc._set_series_parallel(besar, list(range(1_000)))
    assert len(besar.stmts) == 1

    kecil = _CaptureDb()
    await svc._set_series_parallel(kecil, list(range(254)))
    assert kecil.stmts == []

    pon = _CaptureDb()
    await svc._set_series_parallel(pon, None, (1, 1, [1, 2, 3]))
    assert pon.stmts == []

    fake = _CaptureDb(dialect_name=None)
    await svc._set_series_parallel(fake, None)
    assert fake.stmts == []


async def test_jalur_seri_memasang_paralel_sesudah_work_mem():
    db = _CaptureDb()
    start = datetime(2026, 12, 6, tzinfo=UTC)
    end = start + timedelta(days=30)
    await svc._series_rows_rollup(db, "traffic", start, end, None, 720)
    joined = "\n".join(db.stmts)
    assert "set_config('work_mem', '64MB', true)" in joined
    assert "max_parallel_workers_per_gather" in joined
    # work_mem tetap pernyataan penalaan pertama (kontrak tes
    # putaran 27: stmts[0] adalah work_mem).
    assert "work_mem" in db.stmts[0]
    # Cakupan kecil tidak membayar penalaan paralel.
    db_kecil = _CaptureDb()
    await svc._series_rows_rollup(db_kecil, "traffic", start, end,
                                  [1, 2, 3], 720)
    assert all("max_parallel" not in s for s in db_kecil.stmts)


# ------------------------------------------------------- E138-4 indeks + migrasi

def test_indeks_onus_olt_id_all_pada_metadata():
    idx = {i.name: i for i in Onu.__table__.indexes}
    assert "ix_onus_olt_id_all" in idx
    cols = [c.name for c in idx["ix_onus_olt_id_all"].columns]
    assert cols == ["olt_id", "id"]
    # Non-parsial: subquery cakupan statistik tidak menyaring
    # deleted_at, indeks parsial tidak akan dipilih planner.
    assert idx["ix_onus_olt_id_all"].dialect_options[
        "postgresql"].get("where") is None


def test_migrasi_030_head_dan_isi():
    versions = Path(__file__).resolve().parent.parent / "alembic" / "versions"
    body = (versions / "e2130a000030_onus_olt_id_all_rollup_vacuum.py"
            ).read_text()
    assert 'down_revision: Union[str, None] = "e2130a000029"' in body
    assert '"ix_onus_olt_id_all", "onus", ["olt_id", "id"]' in body
    assert "autovacuum_vacuum_insert_scale_factor = 0.002" in body
    assert "autovacuum_vacuum_scale_factor = 0.005" in body
    # Downgrade mengembalikan parameter putaran 117.
    assert "autovacuum_vacuum_insert_scale_factor = 0.02" in body


# ------------------------------------------------------- tes DB nyata

async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


async def test_db_rollup_float8_setara_dengan_posisi_ganda():
    """Dua baris posisi satu ONU on bucket yang sama wajib
    digabung per ONU sebelum rata-rata luar (semantik P6), dan
    jumlah float8 is not mengubah hasil: rata-rata luar adalah
    rata-rata dari rata-rata per ONU, dihitung manual di sini
    dari Value mentah yang sama."""
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    ids: dict = {}
    try:
        async with SessionLocal() as db:
            admin = User(username=f"adm138{tag}", full_name="Admin",
                         password_hash="x", role="admin", is_active=True)
            db.add(admin)
            await db.flush()
            olt = Olt(name=f"OLT138-{tag}", host="192.0.2.1", vendor="zte",
                      model="C320", cli_username="x", cli_password_enc=b"x",
                      snmp_community_enc=b"x", owner_id=admin.id,
                      pon_port_count=16, is_active=True)
            db.add(olt)
            await db.flush()
            pon = PonPort(olt_id=olt.id, slot=1, port=1)
            db.add(pon)
            await db.flush()
            onu_a = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                        serial_number=f"SN138A{tag}".upper(), status="online")
            onu_b = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=2,
                        serial_number=f"SN138B{tag}".upper(), status="online")
            db.add_all([onu_a, onu_b])
            await db.flush()
            ids = {"admin": admin.id, "olt": olt.id, "pon": pon.id,
                   "onu_a": onu_a.id, "onu_b": onu_b.id}
            bucket = svc._floor_bucket(datetime.now(UTC)) \
                - timedelta(hours=2)
            ids["bucket"] = bucket
            # ONU A pindah PON di tengah bucket: dua baris posisi.
            # Rata-rata per ONU A = (600+300)/(2+1) = 300 untuk
            # sum_a; nilai bps besar membuktikan float8 persis
            # pada jumlah bulat besar (sum_b total 1,4e12).
            db.add_all([
                OnuGraphRollup(onu_id=onu_a.id, kind="traffic",
                               hour_start=bucket, slot=1, port=1,
                               sum_a=600, n_a=2, sum_b=1_400_000_000_000,
                               n_b=2),
                OnuGraphRollup(onu_id=onu_a.id, kind="traffic",
                               hour_start=bucket, slot=1, port=2,
                               sum_a=300, n_a=1, sum_b=None, n_b=0),  # sum NULL bila n=0 (CHECK 241)
                OnuGraphRollup(onu_id=onu_b.id, kind="traffic",
                               hour_start=bucket, slot=1, port=1,
                               sum_a=100, n_a=1, sum_b=50, n_b=1),
                # Bucket semua NULL: baris ada, n=0, tidak ikut
                # rata-rata maupun hitungan terukur.
                OnuGraphRollup(onu_id=onu_b.id, kind="traffic",
                               hour_start=bucket + timedelta(minutes=30),
                               slot=1, port=1, sum_a=None, n_a=0,
                               sum_b=None, n_b=0),
            ])
            # Sampel mentah NULL bucket kedua: baris rollup n=0
            # produksi lahir dari sampel berbps NULL, dan ekor
            # mentah putaran 288 melayani bucket terakhir dari
            # sampel itu (putaran 300).
            db.add(OnuTrafficHistory(
                onu_id=onu_b.id,
                sampled_at=bucket + timedelta(minutes=35),
                in_octets=0, out_octets=0, in_bps=None,
                out_bps=None, slot=1, port=1))
            await db.commit()
        bucket = ids["bucket"]
        async with SessionLocal() as db:
            rows = await svc._series_rows_rollup(
                db, "traffic", bucket, bucket + timedelta(hours=1),
                [ids["onu_a"], ids["onu_b"]], 30)
        # Rata-rata luar bucket pertama: A=300, B=100 -> 200;
        # terukur 2 ONU (A tidak dihitung dua kali), total 2.
        assert len(rows) == 2
        first = rows[0]
        assert first[0] == bucket
        assert float(first[1]) == pytest.approx(200.0)
        assert float(first[2]) == pytest.approx(
            (1_400_000_000_000 / 2 + 50) / 2)
        assert int(first[3]) == 2 and int(first[4]) == 2
        # Bucket n=0: titik ada dengan rata-rata NULL dan
        # terukur 0 (celah jujur, bukan angka karangan).
        second = rows[1]
        assert second[1] is None and second[2] is None
        assert int(second[3]) == 0
    finally:
        if ids:
            async with SessionLocal() as db:
                await db.execute(delete(OnuGraphRollup).where(
                    OnuGraphRollup.onu_id.in_(
                        [ids["onu_a"], ids["onu_b"]])))
                await db.execute(delete(OnuTrafficHistory).where(
                    OnuTrafficHistory.onu_id.in_(
                        [ids["onu_a"], ids["onu_b"]])))
                await db.execute(delete(Onu).where(
                    Onu.id.in_([ids["onu_a"], ids["onu_b"]])))
                await db.execute(delete(PonPort).where(
                    PonPort.id == ids["pon"]))
                await db.execute(delete(Olt).where(Olt.id == ids["olt"]))
                await db.execute(delete(User).where(
                    User.id == ids["admin"]))
                await db.commit()
