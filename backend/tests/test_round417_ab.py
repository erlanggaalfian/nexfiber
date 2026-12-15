"""Putaran 417 A/B — q splitter menilai external ID.

Kolom External ID (code) tampil di tabel Splitters, tetapi
q daftar splitter hanya menilai nama: kode yang terlihat
persis di layar (mis. BYL-01A0101) tidak ketemu dicari bila
namanya berbeda. Kini q menilai nama ATAU code, pola q zone
putaran 302, dengan indeks trigram e2130a000073.
"""

from types import SimpleNamespace

import pytest
from sqlalchemy.dialects import postgresql

from app.models.splitter import Splitter
from app.services import master_data_service


def _sql(stmt) -> str:
    return str(stmt.compile(
        dialect=postgresql.dialect(),
        compile_kwargs={"literal_binds": True}))


class _Result:
    def __init__(self, rows):
        self._rows = rows

    def __iter__(self):
        return iter(self._rows)


class _CaptureDb:
    def __init__(self, rows=None):
        self.statements = []
        self._rows = rows if rows is not None else []

    async def execute(self, stmt):
        self.statements.append(stmt)
        return _Result(self._rows)

    async def scalar(self, stmt):
        self.statements.append(stmt)
        return None


@pytest.mark.asyncio
async def test_417_splitter_q_menilai_nama_atau_code():
    db = _CaptureDb(rows=[])
    viewer = SimpleNamespace(id=1, role="superadmin", admin_id=None)
    rows, total = await master_data_service.list_splitters_page(
        db, viewer, "BYL-01A0101", None, limit=10, offset=0)
    assert rows == [] and total == 0
    sql = _sql(db.statements[0])
    # Halaman dan total satu statement: saringan yang sama
    # menilai id halaman dan totalnya.
    assert sql.count("splitters.name ILIKE '%%BYL-01A0101%%'") >= 2
    assert sql.count("splitters.code ILIKE '%%BYL-01A0101%%'") >= 2
    assert "OR" in sql


def test_417_indeks_trigram_code_terdaftar_di_model():
    names = {idx.name for idx in Splitter.__table__.indexes}
    assert "ix_splitters_code_trgm" in names
