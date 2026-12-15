"""Putaran 674 backend: nama profil TR-069 melipat ASCII saja.

Identitas nama profil TR-069 hanya ditegakkan indeks unik
uq_tr069_profiles_name (buat/ganti nama mengandalkan konflik
indeks itu lewat _profile_conflict; tidak ada lookup nama,
get_or_create, atau resolusi default berdasarkan nama, default
dari bendera is_default dan push dari id). Indeks itu memakai
lower(name): lower() Postgres memetakan K (U+212A tanda Kelvin)
menjadi k, sehingga profil "Kantor" menolak pembuatan atau
penggantian nama "Kantor" sebagai konflik padahal keduanya nama
beda. Lipatan yang benar hanya A-Z (ascii_lower/ascii_lower_sql
putaran 669/670): "KANTOR"/"kantor" tetap sama, "Kantor"/"Kantor"
beda.
"""

import importlib.util
from pathlib import Path

from app.models.tr069 import Tr069Profile

KELVIN = "K"


def test_indeks_nama_profil_tr069_melipat_ascii_saja():
    index = next(i for i in Tr069Profile.__table__.indexes
                 if i.name == "uq_tr069_profiles_name")
    assert index.unique is True
    expr = str(index.expressions[0])
    assert expr.startswith("translate(name,"), expr
    assert "lower(" not in expr, expr


def test_migrasi_indeks_nama_profil_tr069_ascii(monkeypatch):
    import sys
    import types

    stub = types.ModuleType("alembic")
    stub.op = object()
    monkeypatch.setitem(sys.modules, "alembic", stub)
    path = (Path(__file__).resolve().parents[1] / "alembic" / "versions"
             / "e2130a000083_tr069_profile_name_ascii_lower_index_round674.py")
    spec = importlib.util.spec_from_file_location("mig674", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.revision == "e2130a000083"
    assert module.down_revision == "e2130a000082"

    calls = []

    class _Op:
        def drop_index(self, name, table_name=None):
            calls.append(("drop", name, table_name))

        def create_index(self, name, table, columns, **kwargs):
            calls.append(("create", name, table,
                          [str(c) for c in columns], kwargs))

    module.op = _Op()
    module.upgrade()
    assert calls[0] == ("drop", "uq_tr069_profiles_name", "tr069_profiles")
    creates = [c for c in calls if c[0] == "create"]
    assert [(c[1], c[2]) for c in creates] == [
        ("uq_tr069_profiles_name", "tr069_profiles")]
    assert creates[0][3][0].startswith("translate(name,"), creates
    assert creates[0][4].get("unique") is True
    assert "lower(" not in creates[0][3][0]

    calls.clear()
    module.downgrade()
    creates = [c for c in calls if c[0] == "create"]
    assert creates[0][3] == ["lower(name)"], creates
    assert creates[0][4].get("unique") is True
