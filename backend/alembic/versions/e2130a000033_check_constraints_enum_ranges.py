"""Check constraint himpunan nilai dan rentang kolom String/int.

Putaran 181 B: kolom mode/status berbentuk String bebas di DB
tetapi himpunan nilainya tertutup di semua penulis service
(aksi, sinkron CLI, derive ACS, sinkron log VPN). Tanpa check
constraint, nilai di luar himpunan dari penulis masa depan atau
perbaikan manual tersimpan lalu tampil sebagai mode yang tidak
dikenal UI/builder dan hanya gagal jauh dari sumbernya.
Constraint membuat DB menolaknya di titik tulis. Pasangan
ratio/capacity splitter dan bawaan-aktif profil TR-069 adalah
invariant yang sama: ditegakkan service, kini juga DB.

Nilai produksi terverifikasi baca-saja 2026-12-08 sebelum
migrasi ditulis: config_method omci/tr069, onu_mode
routing/NULL, wan_mode pppoe/NULL, mgmt_ip_mode
dhcp/inactive/NULL, wan_vlan 15..2780, splitter NULL/NULL dan
1:8/8, tr069 vlan_mode management, bawaan+nonaktif 0 baris,
vpn status connected, max_onu_per_port 128, max_onus semua
NULL. Semua di dalam himpunan di bawah.

Revision ID: e2130a000033
Revises: e2130a000032
Create Date: 2026-12-08
"""
from typing import Sequence, Union

from alembic import op

revision: str = "e2130a000033"
down_revision: Union[str, None] = "e2130a000032"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_CHECKS: tuple[tuple[str, str, str], ...] = (
    ("onus", "ck_onus_config_method",
     "config_method IN ('omci', 'tr069')"),
    ("onus", "ck_onus_onu_mode",
     "onu_mode IS NULL OR onu_mode IN ('routing', 'bridging')"),
    ("onus", "ck_onus_wan_mode",
     "wan_mode IS NULL OR wan_mode IN "
     "('webpage', 'dhcp', 'static', 'pppoe', 'bridging')"),
    ("onus", "ck_onus_mgmt_ip_mode",
     "mgmt_ip_mode IS NULL OR mgmt_ip_mode IN "
     "('dhcp', 'static', 'inactive')"),
    ("onus", "ck_onus_wan_vlan",
     "wan_vlan IS NULL OR wan_vlan BETWEEN 1 AND 4094"),
    ("onus", "ck_onus_onu_index",
     "onu_index IS NULL OR onu_index >= 1"),
    ("ip_pools", "ck_ip_pools_kind",
     "kind IN ('wan', 'management')"),
    ("remote_acls", "ck_remote_acls_purpose",
     "purpose IN ('wan', 'management')"),
    ("tr069_profiles", "ck_tr069_profiles_vlan_mode",
     "vlan_mode IN ('management', 'internet')"),
    ("tr069_profiles", "ck_tr069_profiles_mgmt_priority",
     "mgmt_priority BETWEEN 0 AND 7"),
    ("tr069_profiles", "ck_tr069_profiles_mgmt_vlan",
     "mgmt_vlan IS NULL OR mgmt_vlan BETWEEN 1 AND 4094"),
    ("tr069_profiles", "ck_tr069_profiles_interval",
     "periodic_inform_interval BETWEEN 30 AND 86400"),
    ("tr069_profiles", "ck_tr069_profiles_default_active",
     "NOT (is_default AND NOT is_active)"),
    ("vpn_tunnels", "ck_vpn_tunnels_status",
     "status IN ('connected', 'disconnected')"),
    ("splitters", "ck_splitters_ratio_capacity",
     "(ratio IS NULL AND capacity IS NULL) "
     "OR (ratio IS NOT NULL AND capacity IS NOT NULL AND ("
     "(ratio = '1:2' AND capacity = 2) "
     "OR (ratio = '1:4' AND capacity = 4) "
     "OR (ratio = '1:8' AND capacity = 8) "
     "OR (ratio = '1:16' AND capacity = 16) "
     "OR (ratio = '1:32' AND capacity = 32) "
     "OR (ratio = '1:64' AND capacity = 64)))"),
    ("pon_ports", "ck_pon_ports_max_onus",
     "max_onus IS NULL OR max_onus BETWEEN 1 AND 256"),
    ("olts", "ck_olts_max_onu_per_port",
     "max_onu_per_port BETWEEN 1 AND 256"),
    ("olts", "ck_olts_pon_port_count",
     "pon_port_count >= 0"),
)


def upgrade() -> None:
    for table, name, condition in _CHECKS:
        op.create_check_constraint(name, table, condition)


def downgrade() -> None:
    for table, name, _condition in reversed(_CHECKS):
        op.drop_constraint(name, table, type_="check")
