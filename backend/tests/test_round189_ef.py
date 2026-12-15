"""Putaran 189 (rotasi backend E kinerja + F tes).

- E189-1: probe keberadaan filter tipe ONU memakai
  lower(onu_type) IN (...) atas onus aktif. Indeks string biasa
  cannot be seek for ekspresi itu sehingga probe memindai
  seluruh indeks tipe dengan Filter (terukur produksi
  2026-12-08: 9,9 ms, 2.610 baris, 1.133 buffer; bentuk Index
  Cond setara terukur 2,1 ms, 258 buffer). Migrasi e2130a000037
  menambah indeks ekspresi parsial lower(onu_type); predikat dan
  hasil probe is not berubah.
- E189-2: resolusi serial satuan (detail ONU, histori/LIVE,
  seri Graph Data per ONU, hapus histori per serial) membayar
  statement kedua (atau sampai empat on jalur hapus
  include_deleted) for fallback lipat-huruf dan for serial
  tak ditemukan. Ketiga resolver kini satu statement: predikat
  upper() seek lewat indeks ekspresi serial (terukur produksi
  0,16 ms, setara probe eksak 0,11 ms), urutan eksak-dulu (dan
  aktif-dulu on Graph Data) membuat LIMIT 2 cukup menilai
  ambiguitas tingkat yang berlaku di Python. Semantik persis
  sama: eksak menang atas lipat, aktif menang atas terhapus,
  dua kandidat setingkat is rejected jujur.

Tes memakai sesi palsu penghitung statement: jumlah statement
adalah bukti kinerjanya (round trip yang hilang), dan baris
palsu membuktikan klasifikasi tingkat tanpa Postgres. Bentuk
lama gagal on hitungan statement jalur lipat/tak-ditemukan.
"""

from types import SimpleNamespace

import pytest
from sqlalchemy import select
from sqlalchemy.dialects import postgresql

from app.core.exceptions import NotFoundError, ValidationAppError
from app.models.onu import Onu
from app.models.user import User
from app.repositories import onu_repo
from app.services import graph_data_service as gd


class _FakeDb:
    """Sesi palsu: mencatat statement, menjawab baris preset."""

    def __init__(self, rows):
        self.rows = rows
        self.statements = []

    async def execute(self, stmt):
        self.statements.append(stmt)
        return list(self.rows)


def _sql(stmt) -> str:
    return str(stmt.compile(dialect=postgresql.dialect())).lower()


def _id_stmt():
    return select(Onu.id).where(Onu.deleted_at.is_(None))


# --- E189-2: _resolve_serial_rows (histori signal/traffic, LIVE) ---

async def test_resolve_exact_hit_one_statement():
    db = _FakeDb([(7, 1)])
    rows = await onu_repo._resolve_serial_rows(db, _id_stmt(), "hwtc1")
    assert rows == [(7,)]
    assert len(db.statements) == 1


async def test_resolve_folded_hit_one_statement():
    # Bentuk lama: probe eksak kosong lalu probe upper() kedua.
    db = _FakeDb([(7, 0)])
    rows = await onu_repo._resolve_serial_rows(db, _id_stmt(), "HWTC1")
    assert rows == [(7,)]
    assert len(db.statements) == 1
    assert "upper(onus.serial_number)" in _sql(db.statements[0])


async def test_resolve_miss_one_statement():
    db = _FakeDb([])
    rows = await onu_repo._resolve_serial_rows(db, _id_stmt(), "HWTC1")
    assert rows == []
    assert len(db.statements) == 1


async def test_resolve_exact_beats_folded_not_ambiguous():
    db = _FakeDb([(7, 1), (8, 0)])
    rows = await onu_repo._resolve_serial_rows(db, _id_stmt(), "HWTC1")
    assert rows == [(7,)]
    assert len(db.statements) == 1


@pytest.mark.parametrize("rows", [[(7, 1), (8, 1)], [(7, 0), (8, 0)]])
async def test_resolve_same_tier_pair_is_ambiguous(rows):
    db = _FakeDb(rows)
    with pytest.raises(ValidationAppError):
        await onu_repo._resolve_serial_rows(db, _id_stmt(), "HWTC1")
    assert len(db.statements) == 1


# --- E189-2: get_row_by_serial (detail dan aksi berkunci serial) ---

def _detail_row(serial, exact):
    # Bentuk baris statement baru: kolom detail + penanda eksak
    # terakhir (dibuang resolver sebelum baris dikembalikan).
    return (SimpleNamespace(serial_number=serial), "OLT", 1, 2, exact)


async def test_detail_folded_hit_one_statement():
    db = _FakeDb([_detail_row("hwtc1", 0)])
    row = await onu_repo.get_row_by_serial(db, "HWTC1", None)
    assert row[0].serial_number == "hwtc1"
    assert len(db.statements) == 1


async def test_detail_miss_one_statement():
    db = _FakeDb([])
    assert await onu_repo.get_row_by_serial(db, "HWTC1", None) is None
    assert len(db.statements) == 1


async def test_detail_exact_beats_folded():
    db = _FakeDb([_detail_row("HWTC1", 1), _detail_row("hwtc1", 0)])
    row = await onu_repo.get_row_by_serial(db, "HWTC1", None)
    assert row[0].serial_number == "HWTC1"


async def test_detail_folded_pair_is_ambiguous():
    db = _FakeDb([_detail_row("hwtc1", 0), _detail_row("Hwtc1", 0)])
    with pytest.raises(ValidationAppError):
        await onu_repo.get_row_by_serial(db, "HWTC1", None)


# --- E189-2: graph_data_service._onu_ids (seri dan hapus per serial) ---

def _superadmin():
    return User(id=1, username="root", full_name="Root",
                role="superadmin", admin_id=None)


def _picked_id(ids) -> int:
    # Cabang serial mengembalikan daftar id konkret (putaran 513):
    # id yang sudah ditemukan tidak dibaca ulang lewat subquery.
    assert isinstance(ids, list) and len(ids) == 1
    return ids[0]


async def test_graph_serial_folded_one_statement():
    db = _FakeDb([(5, 0, 1)])
    stmt = await gd._onu_ids(db, _superadmin(), None, "HWTC1")
    assert _picked_id(stmt) == 5
    assert len(db.statements) == 1
    # Tanpa include_deleted baris terhapus tidak pernah dinilai.
    assert "deleted_at is null" in _sql(db.statements[0])


async def test_graph_serial_miss_one_statement_even_with_deleted():
    # Bentuk lama jalur hapus: empat probe berurutan sebelum 404.
    db = _FakeDb([])
    with pytest.raises(NotFoundError):
        await gd._onu_ids(db, _superadmin(), None, "HWTC1",
                          include_deleted=True)
    assert len(db.statements) == 1
    assert "deleted_at is null" not in _sql(db.statements[0])


async def test_graph_serial_active_folded_beats_deleted_exact():
    db = _FakeDb([(5, 0, 1), (6, 1, 0)])
    stmt = await gd._onu_ids(db, _superadmin(), None, "HWTC1",
                             include_deleted=True)
    assert _picked_id(stmt) == 5


async def test_graph_serial_deleted_exact_reachable_for_delete():
    db = _FakeDb([(6, 1, 0)])
    stmt = await gd._onu_ids(db, _superadmin(), None, "HWTC1",
                             include_deleted=True)
    assert _picked_id(stmt) == 6


@pytest.mark.parametrize("rows", [[(5, 0, 0), (6, 0, 0)],
                                  [(5, 0, 1), (6, 0, 1)],
                                  [(5, 1, 0), (6, 1, 0)]])
async def test_graph_serial_same_tier_pair_is_ambiguous(rows):
    db = _FakeDb(rows)
    with pytest.raises(ValidationAppError):
        await gd._onu_ids(db, _superadmin(), None, "HWTC1",
                          include_deleted=True)
    assert len(db.statements) == 1


# --- E189-1: indeks ekspresi lower(onu_type) ---

def test_lower_onu_type_index_declared_on_model():
    indexes = {ix.name: ix for ix in Onu.__table__.indexes}
    index = indexes["ix_onus_lower_onu_type_active"]
    expressions = [str(expr) for expr in index.expressions]
    assert expressions[0].startswith("translate(btrim(onu_type),")  # ascii 673
    assert "deleted_at IS NULL" in str(index.dialect_options[
        "postgresql"]["where"])


def test_alembic_single_head_is_lower_onu_type_index():
    # Graf revisi dibaca dari berkas migrasi (impor paket alembic
    # dari folder backend tertutup direktori alembic lokal, pola
    # test_round26_1900): satu head, dan head itu migrasi indeks
    # ini yang berantai ke e2130a000036.
    import re
    from pathlib import Path

    revisions, downs = {}, set()
    for path in Path("alembic/versions").glob("*.py"):
        text = path.read_text()
        rev = re.search(r'^revision[^=\n]*=\s*["\']([^"\']+)', text, re.M)
        down = re.search(r'^down_revision[^=\n]*=\s*["\']([^"\']+)',
                         text, re.M)
        if rev:
            revisions[rev.group(1)] = down.group(1) if down else None
        if down:
            downs.add(down.group(1))
    heads = set(revisions) - downs
    assert heads == {"e2130a000085"}  # head indeks nama speed profile ASCII putaran 676
    assert revisions["e2130a000037"] == "e2130a000036"
    assert revisions["e2130a000038"] == "e2130a000037"
    assert revisions["e2130a000039"] == "e2130a000038"
    assert revisions["e2130a000040"] == "e2130a000039"
