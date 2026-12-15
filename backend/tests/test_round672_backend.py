"""Putaran 672 backend: nama zone melipat ASCII saja.

Nama zone bebas (skema hanya membatasi panjang), jadi "Kantor"
(U+212A tanda Kelvin) sah dibuat operator atau datang dari token
zone_ device. Identitas nama zone per pemilik dinilai lower() di
Python (normalize_master_name, zone_name_taken) dan Postgres
(lookup get_or_create_zone, transfer kepemilikan OLT, indeks unik
lower(name)): keduanya memetakan K menjadi k, sehingga zone
"Kantor" dan "Kantor" menyatu. Pembuatan nama kedua ditolak
konflik, sinkron device menautkan ONU ke zone asing, dan transfer
memakai ulang zone pemilik baru yang bukan zone itu. Lipatan yang
benar hanya A-Z (ascii_lower/ascii_lower_sql putaran 669/670):
"KANTOR"/"kantor" tetap sama, "Kantor"/"Kantor" identitas beda.
Normalisasi pemisah lama dipertahankan: "_" dianggap spasi dan
spasi dirapatkan.
"""

import importlib.util
from pathlib import Path

import pytest
from sqlalchemy.dialects import postgresql

from app.models.zone import Zone
from app.repositories import master_data_repo as repo
from app.services import master_data_service as svc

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


def test_normalize_master_name_melipat_ascii_saja():
    assert svc.normalize_master_name(f"{KELVIN}ANTOR") == f"{KELVIN}antor"
    assert svc.normalize_master_name(f"{KELVIN}ANTOR") != \
        svc.normalize_master_name("KANTOR")
    # Kontrol positif: ASCII tetap tidak peka huruf, "_" jadi spasi.
    assert svc.normalize_master_name("Kecamatan_SELOGIRI") == \
        "kecamatan selogiri"


@pytest.mark.asyncio
async def test_zone_name_taken_melipat_ascii_saja():
    db = _FakeDb()
    assert await repo.zone_name_taken(
        db, 7, f" {KELVIN}ANTOR_X ", None) is False
    sql = _compiled(db.statements[0])
    assert "translate(btrim(regexp_replace(zones.name" in sql, sql
    assert "lower(" not in sql, sql
    # Sisi Python: K tetap K, hanya A-Z yang turun, "_" jadi spasi.
    assert f"'{KELVIN}antor x'" in sql, sql
    assert "'kantor x'" not in sql, sql


@pytest.mark.asyncio
async def test_get_or_create_zone_lookup_melipat_ascii_saja():
    db = _FakeDb()
    assert await svc.get_or_create_zone(
        db, 7, f"{KELVIN}ANTOR", create=False) is None
    sql = _compiled(db.statements[0])
    assert "translate(btrim(regexp_replace(zones.name" in sql, sql
    assert "lower(" not in sql, sql
    assert f"'{KELVIN}antor'" in sql, sql
    assert "'kantor'" not in sql, sql


def test_indeks_unik_zone_melipat_ascii_saja():
    index = next(i for i in Zone.__table__.indexes
                 if i.name == "uq_zone_owner_name_lower")
    expr = str(index.expressions[1])
    assert expr.startswith("translate(name,"), expr
    assert "lower(" not in expr, expr


def test_migrasi_indeks_zone_ascii(monkeypatch):
    import sys
    import types

    stub = types.ModuleType("alembic")
    stub.op = object()
    monkeypatch.setitem(sys.modules, "alembic", stub)
    path = (Path(__file__).resolve().parents[1] / "alembic" / "versions"
             / "e2130a000081_zone_name_ascii_lower_index_round672.py")
    spec = importlib.util.spec_from_file_location("mig672", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.revision == "e2130a000081"
    assert module.down_revision == "e2130a000080"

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
    assert [c[1] for c in creates] == ["uq_zone_owner_name_lower"]
    assert creates[0][2] == "zones"
    assert creates[0][3][0] == "owner_id"
    assert creates[0][3][1].startswith("translate(name,"), creates
    assert "lower(" not in creates[0][3][1]

    calls.clear()
    module.downgrade()
    creates = [c for c in calls if c[0] == "create"]
    assert creates[0][3] == ["owner_id", "lower(name)"], creates
