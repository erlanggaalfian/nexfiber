"""Putaran 413 E: INCLUDE olt_id indeks filter Configured ter-scope.

Filter Configured (PON, splitter, zone, VLAN, profil, tipe,
Rx) dan hitungan master ter-scope (zone putaran 408, katalog
tipe putaran 211, opsi tipe putaran 302) menilai predikat
scope olt_id pemanggil bersama kolom filternya, tetapi
indeks kolom filter itu tidak memuat olt_id sehingga tiap
baris cocok membayar kunjungan heap hanya untuk menilai
scope. Indeks lower(onu_type) juga tidak memuat onu_type
aslinya yang dibaca opsi/probe tipe. Pelebaran INCLUDE ini
membuat penilaian itu index-only tanpa mengubah hasil.
"""

import ast
import re
from pathlib import Path

from app.models.onu import Onu

_EXPECTED_INCLUDE = {
    "uq_onu_ponport_index": ["olt_id"],
    "uq_onu_splitter_port": ["olt_id"],
    "ix_onus_rx_active": ["id", "olt_id"],
    "ix_onus_zone_active": ["olt_id"],
    "ix_onus_type_active": ["olt_id"],
    "ix_onus_vlan_active": ["olt_id"],
    "ix_onus_dl_profile_active": ["olt_id"],
    "ix_onus_ul_profile_active": ["olt_id"],
    "ix_onus_tr069_profile_active": ["olt_id"],
    "ix_onus_onu_type_str_active": ["olt_id"],
    "ix_onus_lower_onu_type_active": ["olt_id", "onu_type"],
}


def _indexes():
    return {ix.name: ix for ix in Onu.__table__.indexes}


def test_indeks_filter_configured_memuat_olt_id_di_include():
    indexes = _indexes()
    for name, include in _EXPECTED_INCLUDE.items():
        index = indexes[name]
        assert list(
            index.dialect_options["postgresql"]["include"]) == include, name
        assert "deleted_at IS NULL" in str(
            index.dialect_options["postgresql"]["where"]), name


def test_indeks_unik_filter_tetap_unik():
    indexes = _indexes()
    assert indexes["uq_onu_ponport_index"].unique
    assert indexes["uq_onu_splitter_port"].unique
    assert [c.name for c in indexes["uq_onu_ponport_index"].columns] == [
        "pon_port_id", "onu_index"]
    assert [c.name for c in indexes["uq_onu_splitter_port"].columns] == [
        "splitter_id", "splitter_port"]


def _migration_specs():
    """(revision, down_revision, {nama: spesifikasi}) dari berkas
    migrasi lewat AST: impor modulnya tertutup direktori
    alembic lokal (pola tes head putaran sebelumnya)."""
    path = (Path(__file__).resolve().parent.parent / "alembic" / "versions"
            / "e2130a000072_onu_filter_index_include_olt_round413.py")
    tree = ast.parse(path.read_text())

    def value(node):
        if isinstance(node, ast.Call):  # text("...") predikat/kolom
            return value(node.args[0])
        if isinstance(node, ast.Name):  # _ACTIVE predikat bersama
            return node.id
        if isinstance(node, (ast.List, ast.Tuple)):
            return [value(item) for item in node.elts]
        return ast.literal_eval(node)

    revision = down_revision = None
    specs = {}
    for node in tree.body:
        if isinstance(node, ast.AnnAssign):
            target = node.target
        elif isinstance(node, ast.Assign):
            target = node.targets[0]
        else:
            continue
        if not isinstance(target, ast.Name):
            continue
        if target.id == "revision":
            revision = value(node.value)
        elif target.id == "down_revision":
            down_revision = value(node.value)
        elif target.id == "_INDEXES":
            for entry in node.value.elts:
                name, columns, unique, _where, include, old = (
                    value(item) for item in entry.elts)
                specs[name] = (columns, unique, include, old)
    return revision, down_revision, specs


def test_migrasi_072_cermin_model_dan_downgrade_memulihkan():
    revision, down_revision, specs = _migration_specs()
    assert revision == "e2130a000072"
    assert down_revision == "e2130a000071"
    assert set(specs) == set(_EXPECTED_INCLUDE)
    indexes = _indexes()
    for name, include in _EXPECTED_INCLUDE.items():
        columns, unique, migration_include, old_include = specs[name]
        assert migration_include == include, name
        assert unique == bool(indexes[name].unique), name
        model_columns = [str(expr).replace("onus.", "")
                         for expr in indexes[name].expressions]
        if name == "ix_onus_lower_onu_type_active":
            # Ekspresi indeks ini dibangun ulang putaran 444
            # (migrasi e2130a000074) mengikuti predikat btrim
            # putaran 442; spesifikasi migrasi 072 tetap bentuk
            # lamanya dan INCLUDE-nya yang dinilai di sini.
            assert columns == ["lower(onu_type)"]
            assert model_columns[0].startswith("translate(btrim(onu_type),")  # ascii 673
            continue
        assert columns == model_columns, name
    # Downgrade memulihkan INCLUDE lama persis: rx kembali
    # (id) saja, sisanya tanpa INCLUDE.
    assert specs["ix_onus_rx_active"][3] == ["id"]
    for name, (_columns, _unique, _include, old_include) in specs.items():
        if name != "ix_onus_rx_active":
            assert old_include is None, name


def test_alembic_satu_head_072():
    versions = Path(__file__).resolve().parent.parent / "alembic" / "versions"
    revisions, downs = {}, set()
    for path in versions.glob("*.py"):
        text = path.read_text()
        rev = re.search(r'^revision[^=\n]*=\s*["\']([^"\']+)', text, re.M)
        down = re.search(r'^down_revision[^=\n]*=\s*["\']([^"\']+)',
                         text, re.M)
        if rev:
            revisions[rev.group(1)] = down.group(1) if down else None
            if down:
                downs.add(down.group(1))
    assert revisions.get("e2130a000072") == "e2130a000071"
    assert set(revisions) - downs == {"e2130a000085"}  # head indeks nama speed profile ASCII putaran 676
