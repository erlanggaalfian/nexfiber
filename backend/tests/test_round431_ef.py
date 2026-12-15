"""Putaran 431 area E (kinerja) + F (tes).

E431-1: halaman Logs ter-scope tanpa q memakai probe lateral
per OLT (putaran 324) dengan batas per cabang offset+size.
Pada halaman dalam batas itu menggembung: page=10000,
size=200 berarti tiap cabang OLT (plus cabang viewer)
mengembalikan sampai 2.000.000 kandidat yang lalu digabung
dan diurutkan top-N, padahal bentuk sapuan indeks global
sebelumnya membaca entri (created_at, id) sampai
offset+size kecocokan ditemukan, tidak pernah lebih dari
seluruh tabel. Biaya lateral adalah kelipatan jumlah OLT
cakupan atas kedalaman halaman; manfaatnya (cakupan jarang
di dekat ujung indeks) hanya menentukan pada halaman
dangkal yang memang dimuat dashboard (11 baris) dan
halaman awal Logs. Di atas plafon probe, bentuk sapuan
global _filtered yang semantiknya identik (definisi yang
sama yang diturunkan menjadi cabang lateral) yang melayani.
"""

import pytest
from sqlalchemy import select
from sqlalchemy.dialects import postgresql

from app.models.olt import Olt
from app.repositories import activity_log_repo


class _FakeDb:
    """Sesi palsu penangkap statement: search count_total=False
    tidak menyentuh penalaan paralel, jadi satu execute cukup."""

    def __init__(self):
        self.statements = []

    async def execute(self, stmt):
        self.statements.append(stmt)
        return []


def _scope():
    return select(Olt.id).where(Olt.owner_id == 7)


def _sql(stmt) -> str:
    return str(stmt.compile(
        dialect=postgresql.dialect(),
        compile_kwargs={"literal_binds": True})).upper()


@pytest.mark.asyncio
async def test_e431_1_halaman_log_dalam_tidak_probe_lateral_per_olt():
    db = _FakeDb()
    rows, total = await activity_log_repo.search(
        db, _scope(), q=None, olt_id=None, user_id=None,
        page=200, size=50, viewer_id=7, count_total=False,
        include_raw=False)
    assert rows == [] and total == 0
    assert len(db.statements) == 1
    sql = _sql(db.statements[0])
    # Kedalaman 10.000: kandidat lateral per OLT tidak boleh
    # menggembung mengikuti kedalaman halaman.
    assert "LATERAL" not in sql


@pytest.mark.asyncio
async def test_e431_1_halaman_log_dangkal_tetap_probe_lateral():
    db = _FakeDb()
    rows, total = await activity_log_repo.search(
        db, _scope(), q=None, olt_id=None, user_id=None,
        page=1, size=11, viewer_id=7, count_total=False,
        include_raw=False)
    assert rows == [] and total == 0
    assert len(db.statements) == 1
    # Halaman dashboard/awal Logs mempertahankan probe
    # lateral putaran 324 untuk cakupan jarang.
    assert "LATERAL" in _sql(db.statements[0])
