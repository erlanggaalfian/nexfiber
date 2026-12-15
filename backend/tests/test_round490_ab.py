"""Putaran 490 A/B: cap pindai unconfigured masa depan tidak menang.

Probe last_unconfigured_scan_at memilih job sync_unconfigured sukses
terbaru per OLT dan cap-nya (finished_at, cadangan created_at) tampil
sebagai last_scan_at per baris pending serta agregat header
X-Last-Scan-At. Cap masa depan (jam server melompat mundur sesudah
pindai, suntingan manual) sebelumnya memenangkan probe dan agregat
max() pemanggil, mengklaim pindai yang belum terjadi dan
menyembunyikan kesegaran antrean sampai cap itu lewat, pola yang sama
dengan cap sinkron OLT putaran 487. Probe wajib menyaring cap
<= sekarang di SQL supaya job sukses jujur sebelumnya tetap terbaca,
bukan sekadar membuang hasil probe di Python.
"""

import asyncio

from sqlalchemy.dialects import postgresql

from app.repositories import onu_repo


class _CaptureDb:
    def __init__(self):
        self.stmt = None

    async def execute(self, stmt):
        self.stmt = stmt
        return []


def _compiled_sql() -> str:
    db = _CaptureDb()
    out = asyncio.run(onu_repo.last_unconfigured_scan_at(db, [7, 9]))
    assert out == {}
    assert db.stmt is not None
    return str(db.stmt.compile(
        dialect=postgresql.dialect(),
        compile_kwargs={"literal_binds": True})).lower()


def test_probe_cap_pindai_menolak_masa_depan():
    sql = _compiled_sql()
    # Saringan cap jujur hidup di probe SQL: coalesce yang sama
    # dengan cap tampil dinilai <= batas sekarang terikat.
    assert "coalesce(jobs.finished_at, jobs.created_at) <=" in sql


def test_probe_cap_pindai_tetap_satu_lateral_terbaru():
    sql = _compiled_sql()
    assert "lateral" in sql
    assert "order by jobs.id desc" in sql
    assert "limit 1" in sql
