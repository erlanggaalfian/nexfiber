"""Putaran 543 (rotasi E kinerja jalur panas + F tes).

Daftar job berfilter olt_id/onu_id (GET /api/jobs, dipolling dari
Detail ONU/OLT) membayar dua statement baca berurutan per muat:
probe keberadaan filter UNION ALL (_validate_job_filters), lalu
statement CTE halaman+total. Keduanya membaca snapshot berbeda:
OLT/ONU yang dicabut aksesnya di antara probe dan halaman tetap
menyajikan halamannya. Gerbang keberadaan kini ikut statement
halaman sebagai kolom EXISTS ter-scope di ekor baris pembawa
total (CTE total selalu menghasilkan minimal satu baris, jadi
ekor paginasi kosong pun tetap membawa putusan gerbang).
Kontrak tidak berubah: filter hantu/di luar scope 404, bentuk id
rusak 422 dengan urutan galat yang sama (404 OLT mengalahkan
bentuk onu_id rusak, bentuk onu_id mengalahkan 404 ONU), status
asing 422 sesudah gerbang, ONU ter-soft-delete tetap lolos.
"""

import pytest
from sqlalchemy.dialects import postgresql

from app.core.exceptions import NotFoundError, ValidationAppError
from app.core.rbac import scope_olt_ids
from app.models.user import User
from app.services import job_service


class _Db:
    """Fake sesi: menjawab baris halaman berbentuk baru
    (job, total, gerbang_olt, gerbang_onu); probe UNION lama
    dijawab label ditemukan supaya bentuk lama terukur jumlah
    statement-nya, bukan meledak bentuk baris."""

    def __init__(self, rows):
        self._rows = rows
        self.statements = []

    async def execute(self, stmt, *args, **kwargs):
        sql = str(stmt.compile(dialect=postgresql.dialect()))
        self.statements.append(sql)
        if "as label" in sql.lower():
            return [("OLT", 5), ("ONU", 9)]
        return list(self._rows)


@pytest.mark.asyncio
async def test_daftar_job_berfilter_satu_statement():
    db = _Db([(None, 37, True, True)])
    rows, total = await job_service.list_jobs_with_total(
        db, None, olt_id=5, onu_id=9, limit=10, offset=50)
    assert rows == [] and total == 37
    # Satu statement: CTE halaman+total sekaligus gerbang EXISTS
    # kedua filter, bukan probe UNION terpisah sebelumnya.
    assert len(db.statements) == 1
    sql = db.statements[0].lower()
    assert "page as" in sql and "total as" in sql
    assert sql.count("exists") >= 2
    assert "olts" in sql and "onus" in sql
    assert "union all" not in sql


@pytest.mark.asyncio
async def test_daftar_job_filter_hantu_404_satu_statement():
    db = _Db([(None, 0, False, True)])
    with pytest.raises(NotFoundError, match="OLT not found"):
        await job_service.list_jobs_with_total(db, None, olt_id=5)
    assert len(db.statements) == 1
    assert "exists" in db.statements[0].lower()

    db = _Db([(None, 0, True, False)])
    with pytest.raises(NotFoundError, match="ONU not found"):
        await job_service.list_jobs_with_total(db, None, onu_id=9)
    assert len(db.statements) == 1


@pytest.mark.asyncio
async def test_daftar_job_urutan_galat_tetap():
    # 404 OLT mengalahkan bentuk onu_id rusak dan status asing.
    db = _Db([(None, 0, False, True)])
    with pytest.raises(NotFoundError, match="OLT not found"):
        await job_service.list_jobs_with_total(
            db, None, olt_id=5, onu_id=True, status="selesai")
    assert len(db.statements) == 1
    # Bentuk onu_id rusak tidak ikut statement sebagai filter.
    assert "onus" not in db.statements[0].lower()

    # OLT ada, bentuk onu_id rusak: 422.
    db = _Db([(None, 0, True, True)])
    with pytest.raises(ValidationAppError):
        await job_service.list_jobs_with_total(
            db, None, olt_id=5, onu_id=True)
    assert len(db.statements) == 1

    # Gerbang lolos, status asing: 422.
    db = _Db([(None, 0, True, True)])
    with pytest.raises(ValidationAppError):
        await job_service.list_jobs_with_total(
            db, None, olt_id=5, status="selesai")


@pytest.mark.asyncio
async def test_daftar_job_gerbang_ter_scope():
    admin = User(id=3, username="adm", full_name="Adm", role="admin")
    db = _Db([(None, 0, True, True)])
    rows, total = await job_service.list_jobs_with_total(
        db, scope_olt_ids(admin), olt_id=5, onu_id=9)
    assert rows == [] and total == 0
    assert len(db.statements) == 1
    sql = db.statements[0].lower()
    # Scope pemilik/akses bersama ikut kedua gerbang EXISTS,
    # bukan hanya filter halaman job-nya.
    assert sql.count("olt_access") >= 2
    assert sql.count("owner_id") >= 2


@pytest.mark.asyncio
async def test_daftar_ringkas_berfilter_satu_statement():
    db = _Db([(None,) * 15 + (7, True, False)])
    with pytest.raises(NotFoundError, match="ONU not found"):
        await job_service.list_job_summaries_with_total(
            db, None, onu_id=9, limit=50, offset=100)
    assert len(db.statements) == 1
    assert "exists" in db.statements[0].lower()

    db = _Db([(None,) * 15 + (7, True, True)])
    rows, total = await job_service.list_job_summaries_with_total(
        db, None, olt_id=5, onu_id=9, limit=50, offset=100)
    assert rows == [] and total == 7
    assert len(db.statements) == 1
