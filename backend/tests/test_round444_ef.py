"""Putaran 444 E/F: indeks ekspresi tipe ONU mengikuti predikat btrim.

Putaran 442 mengubah probe keberadaan filter tipe Configured dan
pengelompokan type-options menjadi lower(btrim(onu_type)) supaya
ejaan tersimpan ber-spasi tepi tetap ditemukan. Indeks ekspresi
parsialnya masih lower(onu_type) (putaran 189): Postgres hanya
memakai indeks ekspresi bila ekspresinya cocok persis, jadi probe
yang dulu seek indeks kembali memindai seluruh armada aktif pada
tiap muat Configured berfilter tipe, dan GROUP BY type-options
kehilangan sapuan index-only berurutan dari indeks yang sama.
"""

import re
from pathlib import Path

from sqlalchemy.dialects import postgresql

from app.models.onu import Onu
from app.services.onu_service import _onu_type_branches


def test_probe_tipe_memakai_lower_btrim():
    branches = _onu_type_branches(None, ["f609"])
    sql = str(branches[1].compile(
        dialect=postgresql.dialect(),
        compile_kwargs={"literal_binds": True}))
    assert "translate(btrim(onus.onu_type)" in sql  # ascii 673


def test_indeks_tipe_cocok_ekspresi_probe():
    indexes = {ix.name: ix for ix in Onu.__table__.indexes}
    index = indexes["ix_onus_lower_onu_type_active"]
    expressions = [str(expr) for expr in index.expressions]
    assert expressions[0].startswith("translate(btrim(onu_type),")  # ascii 673
    assert "deleted_at IS NULL" in str(
        index.dialect_options["postgresql"]["where"])
    include = index.dialect_options["postgresql"]["include"]
    assert list(include) == ["olt_id", "onu_type"]


def test_migrasi_indeks_tipe_btrim_satu_head():
    revisions, downs = {}, set()
    for path in Path("alembic/versions").glob("*.py"):
        text = path.read_text()
        rev = re.search(r'^revision[^=\n]*=\s*["\']([^"\']+)', text, re.M)
        down = re.search(
            r'^down_revision[^=\n]*=\s*["\']([^"\']+)', text, re.M)
        if rev:
            revisions[rev.group(1)] = down.group(1) if down else None
        if down:
            downs.add(down.group(1))
    assert set(revisions) - downs == {"e2130a000085"}  # head indeks nama speed profile ASCII putaran 676
    assert revisions["e2130a000074"] == "e2130a000073"
    migration = next(Path("alembic/versions").glob(
        "e2130a000074_*.py")).read_text()
    assert "lower(btrim(onu_type))" in migration
    assert "ix_onus_lower_onu_type_active" in migration
