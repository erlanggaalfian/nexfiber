"""Putaran 126 area E (kinerja) dan F (tes).

E126-1: daftar jobs is not lagi memakai window count. WindowAgg
count(*) OVER() menahan seluruh himpunan terfilter dalam tuplestore
sebelum LIMIT bisa berhenti (terukur produksi 2026-12-07: halaman
50 tanpa filter 135,9 ms + temp spill 310 halaman, status=failed
51,4 ms, ter-scope satu OLT 16,5 ms). Bentuk CTE halaman+total
mengalirkan agregat count dan berhenti on LIMIT halaman dalam
satu statement yang sama (51,3 / 19,1 / 3,9 ms on data yang sama),
total tetap konsisten dengan halaman karena satu snapshot statement,
dan ekor paginasi membawa total lewat baris LEFT JOIN berjob NULL.

E126-2: tingkat dalam rollup bucket 30-minute time limit mengelompokkan
hour_start langsung, not date_bin(30-minute time limit, hour_start).
hour_start rollup selalu selaras bucket 30-minute time limit (recompute menulis
date_bin dan _ensure_rollup_granularity menjaga granularitasnya),
jadi kedua bentuk setara (bukti produksi: EXCEPT kedua bentuk 0
baris beda). Bentuk langsung mengalir sebagai GroupAggregate atas
indeks (kind, hour_start, onu_id) tanpa HashAggregate 110 ribu grup
(384,0 ms melawan 487,1 ms on work_mem aplikasi 64 MB).

E126-3: cache hitungan stats graph 60 -> 300 seconds. Hitungan
mentah adalah parallel seq scan atas tabel histori (terukur
406-571 ms, 37 ribu buffer terbaca) on tiap kedaluwarsa cache
per cakupan. Satu-satunya jalur yang mengurangi hitungan
(delete_range dan purge_expired) sudah memanggil
_invalidate_stats_counts; sampler/sinkron only menambah baris,
jadi TTL yang lebih panjang only menunda pertumbuhan angka
paling lama 300 seconds, is not pernah mengklaim baris yang sudah
dihapus masih ada. Ujung histori (min/max) tetap probe hidup.

F126: bentuk statement ketiga perbaikan, kesetaraan hasil daftar
jobs dan rollup bucket 30 terhadap bentuk lama on DB nyata
(skip jujur tanpa Postgres), dan penjaga regresi interval
date_bin tetap timedelta on jalur yang masih memakainya.
"""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, select, text
from sqlalchemy.dialects import postgresql

from app.core.db import SessionLocal, engine
from app.models.job import Job
from app.models.olt import Olt, PonPort
from app.models.onu import Onu, OnuGraphRollup, OnuTrafficHistory
from app.models.user import User
from app.services import graph_data_service as graph_svc
from app.services import job_service


def _sql(stmt) -> str:
    return str(stmt.compile(dialect=postgresql.dialect())).lower()


class _PgDb:
    bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


# --- E126-1: daftar jobs CTE halaman+total ----------------------------------

class _JobsCteDb:
    """DB palsu daftar jobs bentuk CTE: satu execute menjawab baris
    (job, total); ekor paginasi menjawab satu baris (None, total)."""

    def __init__(self, rows=()):
        self.rows = list(rows)
        self.execute_sql: list[str] = []
        self.scalar_sql: list[str] = []

    async def execute(self, stmt, *args, **kwargs):
        self.execute_sql.append(_sql(stmt))
        return list(self.rows)

    async def scalar(self, stmt, *args, **kwargs):
        self.scalar_sql.append(_sql(stmt))
        return 0


@pytest.mark.asyncio
async def test_list_jobs_tanpa_window_satu_statement():
    job = SimpleNamespace(id=7)
    db = _JobsCteDb(rows=[(job, 42)])
    rows, total = await job_service.list_jobs_with_total(
        db, None, limit=50, offset=0)
    assert rows == [job] and total == 42
    # Satu statement halaman+total, tanpa scalar hitungan terpisah.
    assert len(db.execute_sql) == 1
    assert db.scalar_sql == []
    sql = db.execute_sql[0]
    assert "over" not in sql  # bukan window count
    assert "page as" in sql
    assert "total as" in sql
    assert "count(" in sql  # total tetap dihitung di statement yang sama
    assert "limit" in sql


@pytest.mark.asyncio
async def test_list_jobs_ekor_paginasi_total_dari_baris_null():
    db = _JobsCteDb(rows=[(None, 37)])
    rows, total = await job_service.list_jobs_with_total(
        db, None, limit=10, offset=50)
    assert rows == [] and total == 37
    assert len(db.execute_sql) == 1
    assert db.scalar_sql == []


@pytest.mark.asyncio
async def test_list_jobs_kosong_total_nol():
    db = _JobsCteDb(rows=[(None, 0)])
    rows, total = await job_service.list_jobs_with_total(
        db, None, status="failed", limit=50, offset=0)
    assert rows == [] and total == 0


@pytest.mark.asyncio
async def test_list_jobs_filter_status_terbawa_ke_dua_cte():
    job = SimpleNamespace(id=3)
    db = _JobsCteDb(rows=[(job, 5)])
    await job_service.list_jobs_with_total(
        db, None, status="failed", limit=50, offset=0)
    sql = db.execute_sql[0]
    # Filter yang sama di CTE halaman dan CTE total (satu definisi
    # _jobs_stmt): dua kemunculan predikat status.
    assert sql.count("jobs.status =") == 2


# --- E126-2: rollup bucket 30 mengelompokkan hour_start ----------------------

def test_rollup_inner_bucket30_tanpa_date_bin():
    stmt = graph_svc._rollup_inner_stmt(
        _PgDb(), "traffic",
        datetime(2026, 12, 7, tzinfo=UTC),
        datetime(2026, 12, 8, tzinfo=UTC), None, 30)
    sql = _sql(stmt)
    assert "date_bin" not in sql
    assert "group by onu_graph_rollup.hour_start, onu_graph_rollup.onu_id" in sql


def test_rollup_inner_bucket60_tetap_date_bin_timedelta():
    stmt = graph_svc._rollup_inner_stmt(
        _PgDb(), "traffic",
        datetime(2026, 12, 7, tzinfo=UTC),
        datetime(2026, 12, 8, tzinfo=UTC), None, 60)
    compiled = stmt.compile(dialect=postgresql.dialect())
    assert "date_bin" in str(compiled).lower()
    # Penjaga bug 2026-12-02: interval date_bin adalah timedelta,
    # bukan string.
    assert any(isinstance(v, timedelta) for v in compiled.params.values())


def test_raw_inner_date_bin_timedelta():
    stmt = graph_svc._raw_inner_stmt(
        _PgDb(), "traffic",
        datetime(2026, 12, 7, tzinfo=UTC),
        datetime(2026, 12, 8, tzinfo=UTC), None, 30)
    compiled = stmt.compile(dialect=postgresql.dialect())
    assert "date_bin" in str(compiled).lower()
    assert any(isinstance(v, timedelta) for v in compiled.params.values())


# --- E126-3: TTL cache stats --------------------------------------------------

def test_stats_count_ttl_300_detik():
    assert graph_svc._STATS_COUNT_TTL_S == 300.0


@pytest.mark.asyncio
async def test_stats_counts_cache_dan_invalidasi():
    graph_svc._invalidate_stats_counts()
    calls = []

    class _Db:
        bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

        async def execute(self, stmt, *args, **kwargs):
            calls.append(_sql(stmt))
            return SimpleNamespace(one=lambda: (11, 22))

    out = await graph_svc._stats_counts(_Db(), None)
    assert out == {"traffic": 11, "signal": 22}
    # Penalaan paralel (putaran 144) + satu statement count.
    assert len(calls) == 2
    assert "set_config" in calls[0]
    # Panggilan kedua dalam TTL: tanpa statement baru.
    out2 = await graph_svc._stats_counts(_Db(), None)
    assert out2 == out and len(calls) == 2
    # Invalidasi (jalur delete/purge) memaksa hitung ulang.
    graph_svc._invalidate_stats_counts()
    await graph_svc._stats_counts(_Db(), None)
    assert len(calls) == 4
    graph_svc._invalidate_stats_counts()


# --- F126: kesetaraan DB nyata (skip jujur tanpa Postgres) -------------------

@pytest.mark.asyncio
async def test_db_list_jobs_cte_setara_halaman_dan_count():
    if not await _db_up():
        pytest.skip("Postgres lokal is not terjangkau")
    tag = "r126j"
    ids = SimpleNamespace(user_ids=[], olt_ids=[], pon_ids=[], job_ids=[])
    try:
        async with SessionLocal() as db:
            admin = User(username=f"{tag}_a", full_name=tag,
                         password_hash="x", role="superadmin")
            db.add(admin)
            await db.flush()
            ids.user_ids.append(admin.id)
            olt = Olt(name=f"{tag}-olt", host="10.0.0.126", vendor="zte", model="C320",
                      cli_username="x", cli_password_enc=b"x",
                      snmp_community_enc=b"x", pon_port_count=16,
                      owner_id=admin.id)
            db.add(olt)
            await db.flush()
            ids.olt_ids.append(olt.id)
            jobs = [Job(job_type="read_onu_status",
                        status="failed" if i % 2 else "success",
                        olt_id=olt.id, payload={},
                        run_after=datetime.now(UTC)) for i in range(7)]
            db.add_all(jobs)
            await db.flush()
            ids.job_ids = [j.id for j in jobs]
            await db.commit()
            olt_id = olt.id
        async with SessionLocal() as db:
            rows, total = await job_service.list_jobs_with_total(
                db, None, olt_id=olt_id, limit=3, offset=0)
            assert total == 7
            assert [j.id for j in rows] == sorted(ids.job_ids,
                                                  reverse=True)[:3]
            # Ekor paginasi: halaman kosong, total tetap 7 (bukan 0).
            rows, total = await job_service.list_jobs_with_total(
                db, None, olt_id=olt_id, limit=3, offset=30)
            assert rows == [] and total == 7
            # Filter status cocok dengan count_jobs terpisah.
            rows, total = await job_service.list_jobs_with_total(
                db, None, olt_id=olt_id, status="failed",
                limit=50, offset=0)
            assert total == 3
            # Total CTE cocok dengan hitungan SQL mandiri.
            from sqlalchemy import func as _func

            assert total == await db.scalar(
                select(_func.count()).select_from(Job).where(
                    Job.olt_id == olt_id, Job.status == "failed"))
            assert all(j.status == "failed" for j in rows)
    finally:
        if await _db_up():
            async with SessionLocal() as db:
                await db.execute(delete(Job).where(
                    Job.id.in_(ids.job_ids or [0])))
                await db.execute(delete(Olt).where(
                    Olt.id.in_(ids.olt_ids or [0])))
                await db.execute(delete(User).where(
                    User.id.in_(ids.user_ids or [0])))
                await db.commit()


@pytest.mark.asyncio
async def test_db_rollup_bucket30_hour_start_setara_date_bin():
    if not await _db_up():
        pytest.skip("Postgres lokal is not terjangkau")
    tag = "r126r"
    ids = SimpleNamespace(user_ids=[], olt_ids=[], pon_ids=[], onu_ids=[])
    base = datetime(2026, 12, 6, 10, 0, tzinfo=UTC)
    try:
        async with SessionLocal() as db:
            admin = User(username=f"{tag}_a", full_name=tag,
                         password_hash="x", role="superadmin")
            db.add(admin)
            await db.flush()
            ids.user_ids.append(admin.id)
            olt = Olt(name=f"{tag}-olt", host="10.0.0.127", vendor="zte", model="C320",
                      cli_username="x", cli_password_enc=b"x",
                      snmp_community_enc=b"x", pon_port_count=16,
                      owner_id=admin.id)
            db.add(olt)
            await db.flush()
            ids.olt_ids.append(olt.id)
            pon = PonPort(olt_id=olt.id, slot=1, port=1)
            db.add(pon)
            await db.flush()
            ids.pon_ids.append(pon.id)
            onu = Onu(serial_number="R126R0000001", olt_id=olt.id,
                      pon_port_id=pon.id, status="online")
            db.add(onu)
            await db.flush()
            ids.onu_ids.append(onu.id)
            # Dua baris posisi berbeda pada bucket yang sama (pindah
            # PON di tengah bucket): tingkat dalam wajib menggabung.
            db.add_all([
                OnuGraphRollup(onu_id=onu.id, kind="traffic",
                               hour_start=base, sum_a=100, n_a=2,
                               sum_b=50, n_b=2, slot=1, port=1),
                OnuGraphRollup(onu_id=onu.id, kind="traffic",
                               hour_start=base, sum_a=300, n_a=1,
                               sum_b=90, n_b=1, slot=1, port=2),
                OnuGraphRollup(onu_id=onu.id, kind="traffic",
                               hour_start=base + timedelta(minutes=30),
                               sum_a=200, n_a=4, sum_b=80, n_b=4,
                               slot=1, port=2),
            ])
            # Sampel mentah bucket terakhir: ekor mentah putaran 288
            # melayani bucket rollup terakhir dari histori mentah,
            # dan rollup produksi selalu diturunkan dari sampel
            # itu. Tanpa baris mentah ini bucket base+30m hilang
            # dari seri walau baris rollupnya ada (putaran 300).
            db.add_all([
                OnuTrafficHistory(
                    onu_id=onu.id,
                    sampled_at=base + timedelta(minutes=m),
                    in_octets=0, out_octets=0, in_bps=50.0,
                    out_bps=20.0, slot=1, port=2)
                for m in (35, 40, 45, 50)])
            await db.commit()
            onu_id = onu.id
        async with SessionLocal() as db:
            stmt = graph_svc._rollup_inner_stmt(
                db, "traffic", base, base + timedelta(hours=2),
                [onu_id], 30)
            rows = {(r[0], r[1]): (r[2], r[3], r[4], r[5])
                    for r in await db.execute(stmt)}
            assert rows == {
                (base, onu_id): (400, 3, 140, 3),
                (base + timedelta(minutes=30), onu_id): (200, 4, 80, 4),
            }
            # Seri penuh lewat jalur rollup menjawab rata-rata per
            # ONU yang sama: bucket pertama (400/3), kedua (200/4).
            # Rentang seri 1 jam: gerbang kesegaran rollup menuntut
            # bucket terakhir ber-sampel dekat akhir rentang, dan
            # semaian tes berhenti di base+30m.
            points, source = await graph_svc._series_rows_with_source(
                db, "traffic", base, base + timedelta(hours=1),
                [onu_id], 30)
            assert source == "rollup"
            by_bucket = {p[0]: p[1] for p in points}
            assert by_bucket[base] == pytest.approx(400 / 3)
            assert by_bucket[base + timedelta(minutes=30)] == \
                pytest.approx(50.0)
    finally:
        if await _db_up():
            async with SessionLocal() as db:
                await db.execute(delete(OnuGraphRollup).where(
                    OnuGraphRollup.onu_id.in_(ids.onu_ids or [0])))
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
