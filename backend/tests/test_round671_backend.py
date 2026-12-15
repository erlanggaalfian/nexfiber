"""Putaran 671 backend: nama preset ONU melipat ASCII saja.

Nama preset bebas (skema hanya membatasi panjang), jadi "Kantor"
(U+212A tanda Kelvin) sah dibuat operator. Identitas nama preset
per pemilik dinilai lower() di Python dan Postgres plus indeks
unik lower(name): keduanya memetakan K menjadi k, sehingga preset
"Kantor" dan "Kantor" menyatu. Pembuatan nama kedua ditolak
konflik, dan transfer kepemilikan OLT memakai ulang preset asing
itu untuk ONU yang seharusnya memakai preset lain. Lipatan yang
benar hanya A-Z (ascii_lower/ascii_lower_sql putaran 669/670):
"KANTOR"/"kantor" tetap sama, "Kantor"/"Kantor" identitas beda.
"""

import importlib.util
from pathlib import Path

import pytest
from sqlalchemy.dialects import postgresql

from app.models.onu_preset import OnuPreset
from app.repositories import master_data_repo as repo

KELVIN = "K"


class _FakeDb:
    def __init__(self):
        self.statements = []

    async def scalar(self, stmt):
        self.statements.append(stmt)
        return None


def _compiled(stmt) -> str:
    return str(stmt.compile(
        dialect=postgresql.dialect(),
        compile_kwargs={"literal_binds": True}))


@pytest.mark.asyncio
async def test_preset_name_taken_melipat_ascii_saja():
    db = _FakeDb()
    assert await repo.preset_name_taken(db, 7, f" {KELVIN}ANTOR ") is False
    sql = _compiled(db.statements[0])
    assert "translate(btrim(onu_presets.name)" in sql, sql
    assert "lower(" not in sql, sql
    # Sisi Python: K tetap K, hanya A-Z yang turun.
    assert f"'{KELVIN}antor'" in sql, sql
    assert "'kantor'" not in sql, sql


@pytest.mark.asyncio
async def test_preset_name_taken_ascii_tetap_tidak_peka_huruf():
    db = _FakeDb()
    assert await repo.preset_name_taken(db, 7, " KANTOR ") is False
    sql = _compiled(db.statements[0])
    assert "'kantor'" in sql, sql


def test_indeks_unik_preset_melipat_ascii_saja():
    index = next(i for i in OnuPreset.__table__.indexes
                 if i.name == "uq_onu_preset_owner_name_lower")
    expr = str(index.expressions[1])
    assert expr.startswith("translate(name,"), expr
    assert "lower(" not in expr, expr


def test_migrasi_indeks_preset_ascii(monkeypatch):
    import sys
    import types

    stub = types.ModuleType("alembic")
    stub.op = object()
    monkeypatch.setitem(sys.modules, "alembic", stub)
    path = (Path(__file__).resolve().parents[1] / "alembic" / "versions"
             / "e2130a000080_preset_name_ascii_lower_index_round671.py")
    spec = importlib.util.spec_from_file_location("mig671", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.revision == "e2130a000080"
    assert module.down_revision == "e2130a000079"

    calls = []

    class _Op:
        def drop_index(self, name, table_name=None):
            calls.append(("drop", name, table_name))

        def create_index(self, name, table, columns, **kwargs):
            calls.append(("create", name, table,
                          [str(c) for c in columns], kwargs))

    module.op = _Op()
    module.upgrade()
    creates = [c for c in calls if c[0] == "create"]
    assert [c[1] for c in creates] == ["uq_onu_preset_owner_name_lower"]
    assert creates[0][2] == "onu_presets"
    assert creates[0][3][0] == "owner_id"
    assert creates[0][3][1].startswith("translate(name,"), creates
    assert "lower(" not in creates[0][3][1]

    calls.clear()
    module.downgrade()
    creates = [c for c in calls if c[0] == "create"]
    assert creates[0][3] == ["owner_id", "lower(name)"], creates
