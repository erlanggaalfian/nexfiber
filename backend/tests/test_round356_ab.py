"""Putaran 356 A/B: kunci sortir Rx hanya nilai sah.

Rx di luar domain sah (-40 <= dBm < 0, core.signal.valid_rx_dbm)
adalah artefak tanpa bacaan: tampil strip, bucket los. Tetapi
sortir Configured/ekspor memakai kolom mentah, jadi artefak
>= 0 (dan NaN/Infinity, yang di Postgres lebih besar dari semua
angka) menempati baris teratas sortir -rx (terkuat dulu), dan
artefak < -40 menempati baris teratas sortir rx (terlemah dulu),
mengalahkan nulls_last yang dimaksudkan menaruh tanpa bacaan di
ujung. Urutan daftar perhatian dashboard punya cacat yang sama
pada kunci rx-nya. Kunci sortir wajib nilai sah saja, artefak
menjadi NULL seperti tanpa bacaan.
"""

import pytest
from sqlalchemy.dialects import postgresql

from app.repositories import onu_repo


def _sql(stmt) -> str:
    return str(stmt.compile(
        dialect=postgresql.dialect(),
        compile_kwargs={"literal_binds": True}))


@pytest.mark.parametrize("sort", ["rx", "-rx", "olt_rx", "-olt_rx"])
def test_sortir_rx_hanya_nilai_sah(sort):
    page_cte, _total = onu_repo._search_ctes(None, {}, sort, 0, 50)
    sql = _sql(onu_repo._search_rows_cte_stmt(page_cte, _total, sort))
    # Kunci sortir adalah CASE domain sah, bukan kolom mentah:
    # artefak di luar -40 <= dBm < 0 menjadi NULL (nulls_last).
    column = "olt_rx_power_dbm" if "olt_rx" in sort else "rx_power_dbm"
    assert f"CASE WHEN (onus.{column} >= -40" in sql
    assert f"onus.{column} < 0" in sql


def test_sortir_lain_tidak_berubah():
    page_cte, total_cte = onu_repo._search_ctes(None, {}, "serial", 0, 50)
    sql = _sql(onu_repo._search_rows_cte_stmt(page_cte, total_cte, "serial"))
    assert "CASE WHEN" not in sql


class _FakeDb:
    def __init__(self):
        self.stmts = []

    async def execute(self, stmt):
        self.stmts.append(stmt)
        return []


@pytest.mark.asyncio
async def test_urutan_perhatian_rx_hanya_nilai_sah():
    db = _FakeDb()
    rows, total, _by_kind = await onu_repo.attention_onus(
        db, None, by_kind={"los": 0})
    assert (rows, total) == ([], 0)
    sql = _sql(db.stmts[0])
    assert "CASE WHEN (onus.rx_power_dbm >= -40" in sql
    assert "onus.rx_power_dbm < 0" in sql
