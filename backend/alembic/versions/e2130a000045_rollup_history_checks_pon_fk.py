"""CHECK invarian histori/rollup + JSONB onus, FK gabungan PON-OLT.

Revision ID: e2130a000045
Revises: e2130a000044

Putaran 241 menutup sisa B238-4 dan sebagian B238-5:

- onu_traffic_history: octet >= 0, bps >= 0 atau NULL,
  slot/port/onu_index >= 1, slot/port berpasangan.
- onu_graph_rollup / onu_graph_rollup_coarse: n_a/n_b >= 0,
  sum NULL tepat bila n = 0, sum trafik >= 0, bucket selaras
  30/240 menit dari epoch UTC (date_bin penulis), posisi
  >= 1 dan berpasangan.
- onus: service_vlan_ids array bilangan bulat 1..4094,
  service_port_indices array bilangan bulat >= 1,
  port_configs objek JSONB. JSON 'null' warisan penulis
  `= None` (JSONB tanpa none_as_null; produksi 2 baris
  service_port_indices) dinormalisasi ke SQL NULL lebih
  dulu, dan model kini JSONB(none_as_null=True).
- onus(pon_port_id, olt_id) -> pon_ports(id, olt_id)
  menggantikan FK satuan pon_port_id: ONU tidak bisa
  menunjuk PON milik OLT lain. FK gabungan vlan/profil/
  splitter tidak dipasang karena baris global ber-olt_id
  NULL sah dipakai lintas OLT.

Produksi terverifikasi 2026-12-09 sebelum migrasi ditulis:
0 pelanggaran pada semua invarian di atas (199.225 baris
coarse selaras epoch UTC; service_vlan_ids 4.693 array sah
+ 39 NULL; pasangan PON-OLT 0 mismatch).
"""

from alembic import op

revision: str = "e2130a000045"
down_revision: str | None = "e2130a000044"
branch_labels = None
depends_on = None

_CHECKS = [
    ("ck_onu_traffic_octets", "onu_traffic_history",
     "in_octets >= 0 AND out_octets >= 0"),
    ("ck_onu_traffic_bps", "onu_traffic_history",
     "(in_bps IS NULL OR in_bps >= 0) AND "
     "(out_bps IS NULL OR out_bps >= 0)"),
    ("ck_onu_traffic_pos", "onu_traffic_history",
     "(slot IS NULL OR slot >= 1) AND (port IS NULL OR port >= 1) AND "
     "(onu_index IS NULL OR onu_index >= 1) AND "
     "(slot IS NULL) = (port IS NULL)"),
    ("ck_onu_graph_rollup_n", "onu_graph_rollup",
     "n_a >= 0 AND n_b >= 0"),
    ("ck_onu_graph_rollup_sum_n", "onu_graph_rollup",
     "(n_a = 0) = (sum_a IS NULL) AND (n_b = 0) = (sum_b IS NULL)"),
    ("ck_onu_graph_rollup_traffic_sum", "onu_graph_rollup",
     "kind <> 'traffic' OR (coalesce(sum_a, 0) >= 0 AND "
     "coalesce(sum_b, 0) >= 0)"),
    ("ck_onu_graph_rollup_bucket30", "onu_graph_rollup",
     "hour_start = date_bin(INTERVAL '30 minutes', hour_start, "
     "TIMESTAMPTZ '1970-01-01 00:00:00+00')"),
    ("ck_onu_graph_rollup_pos", "onu_graph_rollup",
     "(slot IS NULL OR slot >= 1) AND (port IS NULL OR port >= 1) AND "
     "(slot IS NULL) = (port IS NULL)"),
    ("ck_onu_graph_rollup_coarse_n", "onu_graph_rollup_coarse",
     "n_a >= 0 AND n_b >= 0"),
    ("ck_onu_graph_rollup_coarse_sum_n", "onu_graph_rollup_coarse",
     "(n_a = 0) = (sum_a IS NULL) AND (n_b = 0) = (sum_b IS NULL)"),
    ("ck_onu_graph_rollup_coarse_traffic_sum", "onu_graph_rollup_coarse",
     "kind <> 'traffic' OR (coalesce(sum_a, 0) >= 0 AND "
     "coalesce(sum_b, 0) >= 0)"),
    ("ck_onu_graph_rollup_coarse_bucket240", "onu_graph_rollup_coarse",
     "bucket_start = date_bin(INTERVAL '240 minutes', bucket_start, "
     "TIMESTAMPTZ '1970-01-01 00:00:00+00')"),
    ("ck_onu_graph_rollup_coarse_pos", "onu_graph_rollup_coarse",
     "(slot IS NULL OR slot >= 1) AND (port IS NULL OR port >= 1) AND "
     "(slot IS NULL) = (port IS NULL)"),
    ("ck_onus_service_vlan_ids", "onus",
     "service_vlan_ids IS NULL OR ("
     "jsonb_typeof(service_vlan_ids) = 'array' AND NOT "
     "jsonb_path_exists(service_vlan_ids, "
     "'$[*] ? (@.type() != \"number\" || @ < 1 || @ > 4094 "
     "|| @ != @.floor())'))"),
    ("ck_onus_port_configs", "onus",
     "port_configs IS NULL OR jsonb_typeof(port_configs) = 'object'"),
    ("ck_onus_service_port_indices", "onus",
     "service_port_indices IS NULL OR ("
     "jsonb_typeof(service_port_indices) = 'array' AND NOT "
     "jsonb_path_exists(service_port_indices, "
     "'$[*] ? (@.type() != \"number\" || @ < 1 "
     "|| @ != @.floor())'))"),
]


def upgrade() -> None:
    # Normalisasi JSON 'null' warisan ke SQL NULL supaya CHECK
    # bentuk di bawah menilai satu representasi kosong saja.
    for column in ("service_vlan_ids", "service_port_indices",
                   "port_configs"):
        op.execute(
            f"UPDATE onus SET {column} = NULL "
            f"WHERE {column} = 'null'::jsonb")
    for name, table, condition in _CHECKS:
        op.create_check_constraint(name, table, condition)
    op.create_unique_constraint(
        "uq_ponport_id_olt", "pon_ports", ["id", "olt_id"])
    op.drop_constraint("onus_pon_port_id_fkey", "onus", type_="foreignkey")
    op.create_foreign_key(
        "fk_onus_pon_port_olt", "onus", "pon_ports",
        ["pon_port_id", "olt_id"], ["id", "olt_id"])


def downgrade() -> None:
    op.drop_constraint("fk_onus_pon_port_olt", "onus", type_="foreignkey")
    op.create_foreign_key(
        "onus_pon_port_id_fkey", "onus", "pon_ports",
        ["pon_port_id"], ["id"])
    op.drop_constraint("uq_ponport_id_olt", "pon_ports", type_="unique")
    for name, table, _condition in reversed(_CHECKS):
        op.drop_constraint(name, table, type_="check")
