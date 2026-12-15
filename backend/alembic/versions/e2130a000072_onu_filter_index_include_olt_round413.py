"""INCLUDE olt_id pada indeks filter Configured (putaran 413).

Indeks kolom filter Configured (PON, splitter, zone, VLAN,
profil kecepatan, profil TR-069, tipe ONU string/lower, Rx)
dan hitungan katalog tipe lahir sebelum predikat scope
olt_id pemanggil ikut dinilai di query yang sama: filter
Configured untuk Admin/User selalu berpasangan dengan
scope rbac.scope_olt_ids, hitungan zone ter-scope putaran
408 dan tipe putaran 211 menambah predikat itu ke agregat
yang sebelumnya index-only, dan opsi tipe Configured
putaran 302 mengelompokkan lower(onu_type) ter-scope sambil
membaca onu_type aslinya. Tanpa olt_id (dan onu_type pada
indeks lower) di INCLUDE, tiap baris cocok membayar
kunjungan heap hanya untuk menilai scope/nilai aslinya,
pada daftar yang disegar semenit. Pelebaran ini membuat
penilaian itu index-only; olt_id hanya berubah saat ONU
pindah OLT dan sudah kolom kunci indeks lain, jadi tidak
ada kehilangan HOT baru. Hasil query tidak berubah.

Revision ID: e2130a000072
Revises: e2130a000071
Create Date: 2026-12-13
"""
from typing import Sequence, Union

from alembic import op
from sqlalchemy import text

revision: str = "e2130a000072"
down_revision: Union[str, None] = "e2130a000071"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_ACTIVE = text("deleted_at IS NULL")
# (nama, kolom kunci, unik, predikat parsial, INCLUDE baru,
# INCLUDE lama untuk downgrade)
_INDEXES = [
    ("uq_onu_ponport_index", ["pon_port_id", "onu_index"], True,
     _ACTIVE, ["olt_id"], None),
    ("uq_onu_splitter_port", ["splitter_id", "splitter_port"], True,
     _ACTIVE, ["olt_id"], None),
    ("ix_onus_rx_active", ["rx_power_dbm"], False,
     text("deleted_at IS NULL AND rx_power_dbm IS NOT NULL"),
     ["id", "olt_id"], ["id"]),
    ("ix_onus_zone_active", ["zone_id"], False,
     _ACTIVE, ["olt_id"], None),
    ("ix_onus_type_active", ["onu_type_id"], False,
     _ACTIVE, ["olt_id"], None),
    ("ix_onus_vlan_active", ["vlan_id"], False,
     _ACTIVE, ["olt_id"], None),
    ("ix_onus_dl_profile_active", ["download_speed_profile_id"], False,
     _ACTIVE, ["olt_id"], None),
    ("ix_onus_ul_profile_active", ["upload_speed_profile_id"], False,
     _ACTIVE, ["olt_id"], None),
    ("ix_onus_tr069_profile_active", ["tr069_profile_id"], False,
     _ACTIVE, ["olt_id"], None),
    ("ix_onus_onu_type_str_active", ["onu_type"], False,
     _ACTIVE, ["olt_id"], None),
    ("ix_onus_lower_onu_type_active", [text("lower(onu_type)")], False,
     _ACTIVE, ["olt_id", "onu_type"], None),
]


def _rebuild(include_index: int) -> None:
    for name, columns, unique, where, *includes in _INDEXES:
        op.drop_index(name, table_name="onus")
        kwargs = {"unique": unique, "postgresql_where": where}
        include = includes[include_index]
        if include is not None:
            kwargs["postgresql_include"] = include
        op.create_index(name, "onus", columns, **kwargs)


def upgrade() -> None:
    _rebuild(0)


def downgrade() -> None:
    _rebuild(1)
