"""Putaran 675 backend: nama master jaringan melipat ASCII saja.

Identitas nama pool IP, ACL remote, dan profil VoIP hanya
ditegakkan enam indeks unik parsial lower(name) di
models/network_masters.py (per OLT dan global per tabel):
buat/ganti nama di network_master_service mengandalkan konflik
indeks itu menjadi 409, tidak ada cek nama terpakai, lookup nama,
get_or_create, resolusi, atau filter nama di service/router/skema.
lower() Postgres memetakan K (U+212A tanda Kelvin) menjadi k,
sehingga pool/ACL/profil "Kantor" menolak pembuatan atau
penggantian nama "Kantor" dalam scope yang sama sebagai konflik
padahal keduanya nama beda; clean_name menerima keduanya.
Lipatan yang benar hanya A-Z (ascii_lower/ascii_lower_sql_text
putaran 669/670): "KANTOR"/"kantor" tetap sama, "Kantor"/"Kantor"
beda.
"""

import importlib.util
from pathlib import Path

from app.core.serial import ascii_lower
from app.models.network_masters import IpPool, RemoteAcl, VoipProfile

KELVIN = "K"

_INDEXES = (
    (IpPool, "uq_ip_pools_olt_name", True),
    (IpPool, "uq_ip_pools_global_name", False),
    (RemoteAcl, "uq_remote_acls_olt_name", True),
    (RemoteAcl, "uq_remote_acls_global_name", False),
    (VoipProfile, "uq_voip_profiles_olt_name", True),
    (VoipProfile, "uq_voip_profiles_global_name", False),
)


def test_ascii_lower_memisahkan_kelvin_dari_k():
    assert ascii_lower("KANTOR") == ascii_lower("kantor")
    assert ascii_lower(KELVIN + "antor") != ascii_lower("Kantor")


def test_indeks_nama_master_jaringan_melipat_ascii_saja():
    for model, name, per_olt in _INDEXES:
        index = next(i for i in model.__table__.indexes if i.name == name)
        assert index.unique is True, name
        exprs = [str(e) for e in index.expressions]
        name_expr = exprs[-1]
        assert name_expr.startswith("translate(name,"), (name, exprs)
        assert "lower(" not in name_expr, (name, exprs)
        where = str(index.dialect_options["postgresql"]["where"])
        if per_olt:
            assert exprs[0].endswith(".olt_id"), (name, exprs)
            assert where == "olt_id IS NOT NULL", (name, where)
        else:
            assert len(exprs) == 1, (name, exprs)
            assert where == "olt_id IS NULL", (name, where)


def test_migrasi_indeks_nama_master_jaringan_ascii(monkeypatch):
    import sys
    import types

    stub = types.ModuleType("alembic")
    stub.op = object()
    monkeypatch.setitem(sys.modules, "alembic", stub)
    path = (Path(__file__).resolve().parents[1] / "alembic" / "versions"
             / "e2130a000084_network_master_name_ascii_lower_index_round675.py")
    spec = importlib.util.spec_from_file_location("mig675", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.revision == "e2130a000084"
    assert module.down_revision == "e2130a000083"

    calls = []

    class _Op:
        def drop_index(self, name, table_name=None):
            calls.append(("drop", name, table_name))

        def create_index(self, name, table, columns, **kwargs):
            calls.append(("create", name, table,
                          [str(c) for c in columns], kwargs))

    module.op = _Op()
    module.upgrade()
    expected = [
        ("uq_ip_pools_olt_name", "ip_pools", True),
        ("uq_ip_pools_global_name", "ip_pools", False),
        ("uq_remote_acls_olt_name", "remote_acls", True),
        ("uq_remote_acls_global_name", "remote_acls", False),
        ("uq_voip_profiles_olt_name", "voip_profiles", True),
        ("uq_voip_profiles_global_name", "voip_profiles", False),
    ]
    assert [(c[1], c[2]) for c in calls if c[0] == "drop"] == [
        (name, table) for name, table, _ in expected]
    creates = [c for c in calls if c[0] == "create"]
    assert [(c[1], c[2]) for c in creates] == [
        (name, table) for name, table, _ in expected]
    for create, (_, _, per_olt) in zip(creates, expected):
        assert create[3][-1].startswith("translate(name,"), create
        assert "lower(" not in create[3][-1], create
        assert create[4].get("unique") is True, create
        where = str(create[4].get("postgresql_where"))
        if per_olt:
            assert create[3][0] == "olt_id", create
            assert where == "olt_id IS NOT NULL", create
        else:
            assert len(create[3]) == 1, create
            assert where == "olt_id IS NULL", create

    calls.clear()
    module.downgrade()
    creates = [c for c in calls if c[0] == "create"]
    assert [(c[1], c[2]) for c in creates] == [
        (name, table) for name, table, _ in expected]
    for create, (_, _, per_olt) in zip(creates, expected):
        assert create[3][-1] == "lower(name)", create
        assert create[4].get("unique") is True, create
        where = str(create[4].get("postgresql_where"))
        assert where == ("olt_id IS NOT NULL" if per_olt
                         else "olt_id IS NULL"), create
