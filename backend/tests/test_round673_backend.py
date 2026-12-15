"""Putaran 673 backend: nama tipe ONU warisan melipat ASCII saja.

Penulis sekarang membatasi nama tipe ke token CLI ASCII, tetapi
baris katalog dan string onu_type warisan/manual bisa memuat
karakter non-ASCII. Identitasnya dinilai lower() di Python dan
Postgres (cek nama terpakai, get_or_create sinkron, filter tipe
Configured, type-options, indeks unik katalog dan indeks probe
string tipe): keduanya memetakan K (U+212A tanda Kelvin) menjadi
k, sehingga tipe warisan "K609" dan "K609" menyatu. Pembuatan
nama kedua ditolak konflik, sinkron menautkan ONU ke katalog
asing, dan filter satu tipe mengembalikan ejaan tipe lain.
Lipatan yang benar hanya A-Z (ascii_lower/ascii_lower_sql
putaran 669/670): "K609"/"k609" tetap sama, "K609"/"K609" beda.
"""

import importlib.util
from pathlib import Path

import pytest
from sqlalchemy.dialects import postgresql

from app.models.onu import Onu
from app.models.onu_type import OnuType
from app.repositories import master_data_repo as repo
from app.services import master_data_service as svc
from app.services import onu_service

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
async def test_onu_type_name_taken_melipat_ascii_saja():
    db = _FakeDb()
    assert await repo.onu_type_name_taken(
        db, f" {KELVIN}609 ", None) is False
    sql = _compiled(db.statements[0])
    assert "translate(btrim(onu_types.name" in sql, sql
    assert "lower(" not in sql, sql
    assert f"'{KELVIN}609'" in sql, sql
    assert "'k609'" not in sql, sql


@pytest.mark.asyncio
async def test_get_or_create_onu_type_lookup_melipat_ascii_saja():
    # Baris ditemukan pada lookup pertama: tidak ada insert.
    class _Db(_FakeDb):
        async def scalar(self, stmt):
            self.statements.append(stmt)
            return object()

    db = _Db()
    assert await svc.get_or_create_onu_type(
        db, f"{KELVIN}609") is not None
    sql = _compiled(db.statements[0])
    assert "translate(btrim(onu_types.name" in sql, sql
    assert "lower(" not in sql, sql
    assert f"'{KELVIN}609'" in sql, sql
    assert "'k609'" not in sql, sql


def test_filter_tipe_melipat_ascii_saja():
    plan = onu_service._onu_type_filter_plan(
        {"onu_types": [f"{KELVIN}609", "K609", "k609"]})
    assert plan == ([f"{KELVIN}609", "K609"],
                    [f"{KELVIN}609", "k609"])
    # Ejaan tersimpan dinilai per identitas ASCII: filter K609
    # tidak boleh mengembalikan ejaan K609.
    filters = {"onu_types": [f"{KELVIN}609"]}
    with pytest.raises(Exception):
        onu_service._apply_onu_type_filter_result(
            filters, [f"{KELVIN}609"], ["K609"])
    filters = {"onu_types": ["K609"]}
    onu_service._apply_onu_type_filter_result(
        filters, ["K609"], ["k609", f"{KELVIN}609"])
    assert filters["onu_types"] == ["k609"]


def test_cabang_filter_tipe_sql_melipat_ascii_saja():
    branches = onu_service._onu_type_branches(None, [f"{KELVIN}609"])
    for branch in branches:
        sql = _compiled(branch)
        assert "translate(btrim(" in sql, sql
        assert "lower(" not in sql, sql


def test_indeks_tipe_melipat_ascii_saja():
    catalog = next(i for i in OnuType.__table__.indexes
                   if i.name == "uq_onu_type_name_lower")
    expr = str(catalog.expressions[0])
    assert expr.startswith("translate(name,"), expr
    assert "lower(" not in expr, expr
    probe = next(i for i in Onu.__table__.indexes
                 if i.name == "ix_onus_lower_onu_type_active")
    expr = str(probe.expressions[0])
    assert expr.startswith("translate(btrim(onu_type),"), expr
    assert "lower(" not in expr, expr


def test_migrasi_indeks_tipe_ascii(monkeypatch):
    import sys
    import types

    stub = types.ModuleType("alembic")
    stub.op = object()
    monkeypatch.setitem(sys.modules, "alembic", stub)
    path = (Path(__file__).resolve().parents[1] / "alembic" / "versions"
             / "e2130a000082_onu_type_name_ascii_lower_index_round673.py")
    spec = importlib.util.spec_from_file_location("mig673", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.revision == "e2130a000082"
    assert module.down_revision == "e2130a000081"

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
    assert [(c[1], c[2]) for c in creates] == [
        ("uq_onu_type_name_lower", "onu_types"),
        ("ix_onus_lower_onu_type_active", "onus")]
    assert creates[0][3][0].startswith("translate(name,"), creates
    assert creates[0][4].get("unique") is True
    assert creates[1][3][0].startswith("translate(btrim(onu_type),"), creates
    assert "lower(" not in creates[0][3][0] + creates[1][3][0]

    calls.clear()
    module.downgrade()
    creates = [c for c in calls if c[0] == "create"]
    assert creates[0][3] == ["lower(btrim(onu_type))"], creates
    assert creates[1][3] == ["lower(name)"], creates
