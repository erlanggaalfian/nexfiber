"""Putaran 474 area E (kinerja jalur panas) + F (tes).

E474-1: halaman Logs ter-scope tanpa q memakai probe lateral
per OLT (putaran 324, plafon kedalaman putaran 431). Probe itu
menguntungkan hanya bila saringannya dinilai dari indeks
(olt_id, created_at) per cabang: tanpa filter selektif, tiap
cabang berhenti sesudah offset+size baris OLT-nya. Dengan
filter selektif bukan-OLT (category/actions/user_id/success),
tiap cabang harus memindai jauh lebih dalam untuk menemukan
offset+size kecocokan, dan pekerjaan itu diulang untuk SETIAP
OLT cakupan: cabang berkategori memilih indeks
(category, created_at) lalu menyapu awalan indeks yang sama
sekali per OLT, atau indeks OLT lalu membayar heap fetch
category per baris kandidat (category tidak ada di INCLUDE
indeks OLT). Bentuk sapuan global _filtered menilai saringan
yang sama sekali: indeks kategori/user/action/created
menjawab urutan + LIMIT dan saringan scope dinilai dari
INCLUDE-nya. Semantik kedua bentuk identik (cabang lateral
diturunkan dari definisi _scoped_logs yang sama), jadi
filter selektif tanpa olt_id eksplisit memakai bentuk global.
Filter selektif DENGAN olt_id eksplisit tetap lateral: cabang
nyata tinggal satu OLT, tidak ada pengulangan antar-OLT.
"""

import pytest
from sqlalchemy import select
from sqlalchemy.dialects import postgresql

from app.models.olt import Olt
from app.repositories import activity_log_repo


class _FakeDb:
    """Sesi palsu penangkap statement (pola putaran 431):
    search count_total=False satu execute cukup."""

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


async def _search_sql(**filters):
    db = _FakeDb()
    rows, total = await activity_log_repo.search(
        db, _scope(), q=None, olt_id=None, user_id=None,
        page=1, size=50, viewer_id=7, count_total=False,
        include_raw=False, **filters)
    assert rows == [] and total == 0
    assert len(db.statements) == 1
    return _sql(db.statements[0])


@pytest.mark.asyncio
async def test_e474_1_filter_kategori_tidak_probe_lateral_per_olt():
    sql = await _search_sql(category="delete")
    assert "LATERAL" not in sql


@pytest.mark.asyncio
async def test_e474_1_filter_success_tidak_probe_lateral_per_olt():
    sql = await _search_sql(success=False)
    assert "LATERAL" not in sql


@pytest.mark.asyncio
async def test_e474_1_filter_user_tidak_probe_lateral_per_olt():
    db = _FakeDb()
    rows, total = await activity_log_repo.search(
        db, _scope(), q=None, olt_id=None, user_id=9,
        page=1, size=50, viewer_id=7, count_total=False,
        include_raw=False)
    assert rows == [] and total == 0
    assert "LATERAL" not in _sql(db.statements[0])


@pytest.mark.asyncio
async def test_e474_1_filter_selektif_satu_olt_tetap_probe_lateral():
    db = _FakeDb()
    rows, total = await activity_log_repo.search(
        db, _scope(), q=None, olt_id=3, user_id=None,
        category="delete", page=1, size=50, viewer_id=7,
        count_total=False, include_raw=False)
    assert rows == [] and total == 0
    # Satu OLT eksplisit: cabang nyata tunggal, probe lateral
    # putaran 324 tetap bentuk termurahnya.
    assert "LATERAL" in _sql(db.statements[0])
