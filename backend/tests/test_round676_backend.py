"""Putaran 676 backend: nama speed profile melipat ASCII saja.

Identitas nama speed profile ditegakkan dua indeks unik parsial
lower(name) (per OLT dan global) dan dinilai ulang di banyak titik
aplikasi: cek duplikat buat/ganti nama, rujukan preset ONU
(master_data_service, olt_service, _preset_refs), get_or_create dan
merge sinkron dari perangkat, pencocokan profil device saat push dan
ensure, serta penahan job mgmt di job_repo. Semuanya memakai
lower()/upper() penuh Python/Postgres yang memetakan K (U+212A
tanda Kelvin) menjadi k/K, sehingga profil warisan/sinkron
"Kantor" menyatu dengan "Kantor": pembuatan/ganti nama ditolak
duplikat, sinkron melewatkan profil perangkat yang beda, dan preset
merujuk profil yang salah. Jalur buat API memang membatasi nama ke
token ASCII (CLI_TOKEN_PATTERN), tetapi baris warisan dan nama
perangkat hasil sinkron tidak melewati skema itu. Lipatan yang benar
hanya A-Z/a-z (ascii_lower/ascii_upper putaran 669/670):
"KANTOR"/"kantor" tetap sama, "Kantor"/"Kantor" beda.
"""

import importlib.util
from pathlib import Path
from types import SimpleNamespace

from app.drivers.types import TrafficProfile
from app.models.speed_profile import SpeedProfile
from app.services import speed_profile_service

KELVIN = "K"


def test_indeks_nama_speed_profile_melipat_ascii_saja():
    for name, per_olt in (
            ("uq_speed_profile_olt_direction_name", True),
            ("uq_speed_profile_global_direction_name", False)):
        index = next(i for i in SpeedProfile.__table__.indexes
                     if i.name == name)
        assert index.unique is True, name
        exprs = [str(e) for e in index.expressions]
        assert exprs[-1].startswith("translate(name,"), (name, exprs)
        assert "lower(" not in exprs[-1], (name, exprs)
        where = str(index.dialect_options["postgresql"]["where"])
        if per_olt:
            assert exprs[0].endswith(".olt_id"), (name, exprs)
            assert exprs[1].endswith(".direction"), (name, exprs)
            assert where == "olt_id IS NOT NULL", (name, where)
        else:
            assert exprs[0].endswith(".direction"), (name, exprs)
            assert where == "olt_id IS NULL", (name, where)


def test_migrasi_indeks_nama_speed_profile_ascii(monkeypatch):
    import sys
    import types

    stub = types.ModuleType("alembic")
    stub.op = object()
    monkeypatch.setitem(sys.modules, "alembic", stub)
    path = (Path(__file__).resolve().parents[1] / "alembic" / "versions"
             / "e2130a000085_speed_profile_name_ascii_lower_index_round676.py")
    spec = importlib.util.spec_from_file_location("mig676", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.revision == "e2130a000085"
    assert module.down_revision == "e2130a000084"

    calls = []

    class _Op:
        def drop_index(self, name, table_name=None):
            calls.append(("drop", name, table_name))

        def create_index(self, name, table, columns, **kwargs):
            calls.append(("create", name, table,
                          [str(c) for c in columns], kwargs))

    module.op = _Op()
    expected = [
        ("uq_speed_profile_olt_direction_name", True),
        ("uq_speed_profile_global_direction_name", False),
    ]
    module.upgrade()
    assert [(c[1], c[2]) for c in calls if c[0] == "drop"] == [
        (name, "speed_profiles") for name, _ in expected]
    creates = [c for c in calls if c[0] == "create"]
    assert [(c[1], c[2]) for c in creates] == [
        (name, "speed_profiles") for name, _ in expected]
    for create, (_, per_olt) in zip(creates, expected):
        assert create[3][-1].startswith("translate(name,"), create
        assert "lower(" not in create[3][-1], create
        assert create[4].get("unique") is True, create
        where = str(create[4].get("postgresql_where"))
        if per_olt:
            assert create[3][:2] == ["olt_id", "direction"], create
            assert where == "olt_id IS NOT NULL", create
        else:
            assert create[3][0] == "direction", create
            assert where == "olt_id IS NULL", create

    calls.clear()
    module.downgrade()
    creates = [c for c in calls if c[0] == "create"]
    assert [(c[1], c[2]) for c in creates] == [
        (name, "speed_profiles") for name, _ in expected]
    for create, (_, per_olt) in zip(creates, expected):
        assert create[3][-1] == "lower(name)", create
        assert create[4].get("unique") is True, create
        where = str(create[4].get("postgresql_where"))
        assert where == ("olt_id IS NOT NULL" if per_olt
                         else "olt_id IS NULL"), create


def test_merge_profiles_kelvin_bukan_kantor():
    existing = [SpeedProfile(name="Kantor", direction="download",
                             speed_kbps=10000,
                             device_profile_id="Kantor_DN")]
    device = [
        TrafficProfile(KELVIN + "antor_DN", "download", 20000),
        TrafficProfile("KANTOR_DN", "download", 10000),
    ]
    assert speed_profile_service.merge_profiles(existing, device) == [
        (KELVIN + "antor_DN", "download", 20000),
    ]


async def test_duplicate_exists_kelvin_bukan_kantor():
    class _Result:
        def scalars(self):
            return self

        def all(self):
            return ["Kantor"]

    class _Db:
        async def execute(self, stmt):
            return _Result()

    assert await speed_profile_service._duplicate_exists(
        _Db(), KELVIN + "antor", "download", 1, None) is False
    assert await speed_profile_service._duplicate_exists(
        _Db(), "KANTOR", "download", 1, None) is True


def test_cleaned_name_candidates_sql_ascii():
    from sqlalchemy.dialects import postgresql

    cond = speed_profile_service._cleaned_name_candidates(
        SpeedProfile.name, KELVIN + "antor")
    sql = str(cond.compile(dialect=postgresql.dialect(),
                           compile_kwargs={"literal_binds": True}))
    assert "translate(" in sql, sql
    assert "lower(" not in sql, sql


async def test_get_or_create_lookup_device_ascii():
    captured = []
    sentinel = object()

    class _Db:
        async def scalar(self, stmt):
            captured.append(stmt)
            return sentinel

    out = await speed_profile_service.get_or_create_from_device(
        _Db(), 1, KELVIN + "antor_DN", "download", 10000)
    assert out is sentinel
    from sqlalchemy.dialects import postgresql

    sql = str(captured[0].compile(
        dialect=postgresql.dialect(),
        compile_kwargs={"literal_binds": True}))
    assert "translate(" in sql, sql
    assert "lower(" not in sql, sql
    # Kandidat Python tidak melipat Kelvin menjadi k.
    assert KELVIN + "antor_dn" in sql, sql


def test_preset_profile_ref_names_kelvin_terjaga():
    from app.services.master_data_service import _preset_profile_ref_names

    body = SimpleNamespace(download_profile=KELVIN + "antor",
                           upload_profile="KANTOR")
    refs = _preset_profile_ref_names(body)
    assert ("download", KELVIN + "antor") in refs, refs
    assert ("upload", "kantor") in refs, refs
