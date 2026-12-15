"""Putaran 222 (rotasi E kinerja + F tes).

E222-1: ekspor CSV Configured (onu_repo.search_export) memakai
CTE halaman+total satu statement, pola yang sama dengan
search() putaran 150 dan list_jobs_with_total putaran 117.
Bentuk lama adalah pemakai count() OVER() terakhir di
repository: WindowAgg di subquery halaman must be membaca
seluruh himpunan terfilter sebelum baris pertama bisa
mengalir, jadi db.stream/yield_per is not pernah benar-benar
mengalir dan LIMIT CSV_MAX is not menghentikan pemindaian
indeks terurut lebih awal. CTE halaman berhenti di LIMIT,
CTE total menghitung count() index-only atas filter yang
sama, dan hasil kosong tetap membawa totalnya lewat baris
ber-Onu NULL dari LEFT JOIN CTE total. Baris ekspor, urutan,
total (termasuk total > limit for X-Truncated), dan
semantik partisi search_export is not berubah.

F222-1: cakupan semantik partisi search_export yang
sebelumnya only teruji lewat mock service (putaran 39):
partisi kosong-total menghasilkan tepat satu ([], total),
total truncasi terbaca dari partisi pertama, cursor ditutup
saat generator ditutup lebih awal, dan ambang rx_warn
diterapkan di kedua CTE ekspor seperti di search().
"""

import uuid

import pytest
from sqlalchemy import delete
from sqlalchemy.dialects import postgresql

from app.core.db import SessionLocal, engine
from app.models.olt import Olt, PonPort
from app.models.onu import Onu
from app.models.user import User
from app.repositories import onu_repo


def _sql(stmt) -> str:
    return str(stmt.compile(
        dialect=postgresql.dialect(),
        compile_kwargs={"literal_binds": True}))


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.exec_driver_sql("SELECT 1")
        return True
    except Exception:
        return False


def _export_row(serial: str, total: int) -> tuple:
    """Baris ekspor repo: 21 kolom CSV + total (urutan
    _export_rows_stmt)."""
    return (serial, "Name", "CID-1", "Customer", "OLT-A", 1, 2, 3,
            "HG8145V5", "online", "enabled", -21.5, -18.0,
            "10M", "5M", 100, "Zone", "Splitter", None, None,
            "deskripsi", total)


class _StreamResult:
    def __init__(self, partitions):
        self._partitions = partitions
        self.closed = False

    async def partitions(self, _n):
        for part in self._partitions:
            yield part

    async def close(self):
        self.closed = True


class _ExportDb:
    """DB palsu search_export: stream() mengembalikan partisi
    yang disiapkan; execute() only for ambang rx_warn."""

    def __init__(self, partitions):
        self.result = _StreamResult(partitions)
        self.stream_stmts = []
        self.execute_stmts = []

    async def stream(self, stmt):
        self.stream_stmts.append(stmt)
        return self.result

    async def execute(self, stmt):
        self.execute_stmts.append(stmt)
        rows = [(7, "-27.5")]

        class _Result:
            def all(self):
                return rows

        return _Result()


# ------------------------------------------------- E222-1: ekspor CTE tanpa window


@pytest.mark.asyncio
async def test_e2221_export_satu_statement_cte_tanpa_window():
    db = _ExportDb([[_export_row("HWTC0001", 7)]])
    partitions = [p async for p in onu_repo.search_export(
        db, None, sort="serial", limit=50000, chunk_size=1000,
        filters={})]
    assert partitions == [([_export_row("HWTC0001", 7)[:-1]], 7)]
    assert len(db.stream_stmts) == 1
    sql = _sql(db.stream_stmts[0])
    assert "count(*) OVER" not in sql
    assert "page AS" in sql and "total AS" in sql
    # LIMIT berhenti di CTE halaman, sebelum join tampilan.
    assert sql.index("LIMIT") < sql.index("FROM total")
    assert "LEFT OUTER JOIN onus ON onus.id = page.id" in sql
    # Kolom ekspor tetap polos tanpa entitas/kbps (putaran 114).
    assert "download_kbps" not in sql and "upload_kbps" not in sql


@pytest.mark.asyncio
async def test_e2221_export_kosong_total_tanpa_baris_semu():
    # Baris total ber-Onu NULL (LEFT JOIN CTE total): ekspor
    # kosong menghasilkan tepat satu ([], total), bukan satu
    # baris CSV berisi NULL.
    db = _ExportDb([[(None,) * 21 + (0,)]])
    partitions = [p async for p in onu_repo.search_export(
        db, None, sort="serial", limit=50000, chunk_size=1000,
        filters={"q": "tidak-ada"})]
    assert partitions == [([], 0)]


@pytest.mark.asyncio
async def test_e2221_export_filter_sama_di_cte_halaman_dan_total():
    db = _ExportDb([[_export_row("HWTC0001", 1)]])
    [p async for p in onu_repo.search_export(
        db, None, sort="-rx", limit=50000, chunk_size=1000,
        filters={"q": "HWTC"})]
    sql = _sql(db.stream_stmts[0])
    # Delapan kolom ILIKE dinilai sekali di CTE filtered
    # termaterialisasi (putaran 243 E): halaman ekspor dan
    # totalnya membaca himpunan yang sama, jadi total ekspor
    # tidak bisa menyimpang dari barisnya — invarian yang
    # sama yang dulu dijaga hitungan 16 ILIKE dua CTE.
    assert sql.lower().count("ilike") == 8
    assert "filtered AS MATERIALIZED" in sql
    # Sortir menurun: CTE halaman mengurutkan kunci sortir
    # himpunan termaterialisasi dan urutan luar mengulanginya
    # sesudah join tampilan (putaran 243 E: keduanya kini
    # membaca sort_key yang sama, bukan kolom mentah di CTE
    # halaman dan sort_key di luar).
    assert sql.count("sort_key DESC NULLS LAST") == 2
    # Kunci sortir rx adalah CASE nilai sah sejak putaran 356,
    # bukan kolom mentah.
    assert "CASE WHEN (onus.rx_power_dbm >= -40" in sql
    assert "END AS sort_key" in sql


@pytest.mark.asyncio
async def test_e2221_export_rx_warn_ambang_di_kedua_cte():
    db = _ExportDb([[_export_row("HWTC0001", 1)]])
    [p async for p in onu_repo.search_export(
        db, None, sort="serial", limit=50000, chunk_size=1000,
        filters={"state": "rx_warn"})]
    # Statement pertama ambang per OLT, lalu stream CTE ekspor.
    assert len(db.execute_stmts) == 1
    sql = _sql(db.stream_stmts[0])
    # Ambang terhitung Python (-27,5) menilai CTE halaman dan
    # CTE total; JSONB settings tidak disentuh statement ini.
    assert sql.count("-27.5") == 2
    assert "signal_warn_dbm" not in sql


# ------------------------------------------------- F222-1: semantik partisi ekspor


@pytest.mark.asyncio
async def test_f2221_export_total_truncasi_dari_partisi_pertama():
    # Total hasil filter (60000) melebihi baris yang diekspor:
    # total partisi pertama adalah dasar X-Truncated router.
    rows = [_export_row("HWTC0001", 60000),
            _export_row("HWTC0002", 60000)]
    db = _ExportDb([rows[:1], rows[1:]])
    partitions = [p async for p in onu_repo.search_export(
        db, None, sort="serial", limit=2, chunk_size=1, filters={})]
    assert partitions[0][1] == 60000
    assert [r[0] for part, _t in partitions for r in part] == [
        "HWTC0001", "HWTC0002"]
    assert all(len(r) == 21 for part, _t in partitions for r in part)


@pytest.mark.asyncio
async def test_f2221_export_cursor_ditutup_saat_generator_ditutup():
    db = _ExportDb([[_export_row("HWTC0001", 2)],
                    [_export_row("HWTC0002", 2)]])
    stream = onu_repo.search_export(
        db, None, sort="serial", limit=50000, chunk_size=1, filters={})
    first = await stream.__anext__()
    assert first[1] == 2
    await stream.aclose()
    assert db.result.closed is True


@pytest.mark.asyncio
async def test_db_e2221_export_cte_paritas_daftar_dan_truncasi():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    ids: list[int] = []
    admin_id = olt_id = pon_id = None
    try:
        async with SessionLocal() as db:
            admin = User(username=f"r222e_{tag}", full_name=tag,
                         password_hash="x", role="admin", is_active=True)
            db.add(admin)
            await db.flush()
            olt = Olt(name=f"r222e_{tag}", host="192.0.2.222",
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
                          serial_number=f"R222E{tag}{idx}",
                          status="online", rx_power_dbm=-21.0)
                db.add(onu)
                await db.flush()
                ids.append(onu.id)
            await db.commit()
            admin_id, olt_id, pon_id = admin.id, olt.id, pon.id
        async with SessionLocal() as db:
            # Paritas total + urutan dengan daftar CTE search().
            rows, total = await onu_repo.search(
                db, None, q=f"R222E{tag}", olt_id=None, pon_port_id=None,
                state=None, download_speed_profile_id=None,
                upload_speed_profile_id=None, sort="serial",
                page=1, size=10)
            assert total == 3
            partitions = [p async for p in onu_repo.search_export(
                db, None, sort="serial", limit=50000, chunk_size=2,
                filters=dict(q=f"R222E{tag}"))]
            exported = [r for part, _t in partitions for r in part]
            assert partitions[0][1] == total
            assert [r[0] for r in exported] == [
                f"R222E{tag}1", f"R222E{tag}2", f"R222E{tag}3"]
            assert [r[0] for r in exported] == [
                r[0].serial_number for r in rows]
            # Truncasi: limit 2 tetap melaporkan total 3.
            partitions = [p async for p in onu_repo.search_export(
                db, None, sort="serial", limit=2, chunk_size=2,
                filters=dict(q=f"R222E{tag}"))]
            exported = [r for part, _t in partitions for r in part]
            assert partitions[0][1] == 3 and len(exported) == 2
            # Kosong: tepat satu partisi ([], 0).
            partitions = [p async for p in onu_repo.search_export(
                db, None, sort="serial", limit=50000, chunk_size=2,
                filters=dict(q=f"R222E{tag}TIDAKADA"))]
            assert partitions == [([], 0)]
    finally:
        if ids:
            async with SessionLocal() as db:
                await db.execute(delete(Onu).where(Onu.id.in_(ids)))
                await db.execute(delete(PonPort).where(
                    PonPort.id == pon_id))
                await db.execute(delete(Olt).where(Olt.id == olt_id))
                await db.execute(delete(User).where(User.id == admin_id))
                await db.commit()
