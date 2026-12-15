"""Integritas lapisan data putaran 277.

Dua perbaikan B putaran 277 dalam satu migrasi:

1. FK gabungan (onu_id, olt_id) pada jobs dan activity_logs
   (sisa B241, menunggu pra-cek produksi): FK satuan onu_id
   lama hanya membuktikan ONU-nya ada; baris berpasangan
   lintas OLT lolos diam-diam lalu daftar ter-scope
   mengatribusikan baris itu ke OLT yang salah dan worker
   membangun driver dari job.olt_id tetapi membaca posisi
   dari baris ONU. Target unik uq_onus_id_olt ditambah di
   onus, FK gabungan menggantikan FK satuan onu_id di kedua
   tabel, dan CHECK pasangan menutup celah MATCH SIMPLE
   (onu terisi wajib membawa olt-nya). Pra-cek baca-saja
   produksi 2026-12-10: pasangan silang 0, onu tanpa olt 0,
   yatim 0 di kedua tabel.

2. CHECK bentuk JSONB sisa putaran 241: vlans.uplink_ports
   (objek tagged/untagged), olts.uplink_ports (array
   string), olts.cards (array objek), olts.capabilities dan
   olts.settings (objek), olts.uplink_snapshot (array),
   vpn_tunnels.routes (array string), voip_profiles.codecs
   (array berkode sah), jobs.payload (objek), jobs.result
   (objek), settings.value (objek), activity_logs
   before/after (objek). Pembaca yang ada mengandaikan
   bentuk-bentuk itu; penulis menyimpang sebelumnya
   menyimpan bentuk korup yang disaring diam-diam atau
   meledak sebagai 500 di jalur baca. JSON 'null' warisan
   pada before/after (4.841 baris produksi) di-backfill
   menjadi SQL NULL sebelum CHECK-nya dipasang, dan model
   kini memakai none_as_null supaya satu representasi
   kosong berlaku. Pra-cek produksi 2026-12-10 bersih
   untuk semua kolom.

Revision ID: e2130a000056
Revises: e2130a000055
Create Date: 2026-12-10
"""
from typing import Sequence, Union

from alembic import op

revision: str = "e2130a000056"
down_revision: Union[str, None] = "e2130a000055"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_CHECKS = (
    ("ck_vlans_uplink_ports", "vlans",
     "jsonb_typeof(uplink_ports) = 'object' AND NOT "
     "jsonb_path_exists(uplink_ports, "
     "'$.* ? (@ != \"tagged\" && @ != \"untagged\")')"),
    ("ck_olts_uplink_ports", "olts",
     "jsonb_typeof(uplink_ports) = 'array' AND NOT "
     "jsonb_path_exists(uplink_ports, "
     "'$[*] ? (@.type() != \"string\")')"),
    ("ck_olts_cards", "olts",
     "jsonb_typeof(cards) = 'array' AND NOT "
     "jsonb_path_exists(cards, "
     "'$[*] ? (@.type() != \"object\")')"),
    ("ck_olts_capabilities", "olts",
     "jsonb_typeof(capabilities) = 'object'"),
    ("ck_olts_settings", "olts",
     "jsonb_typeof(settings) = 'object'"),
    ("ck_olts_uplink_snapshot", "olts",
     "uplink_snapshot IS NULL OR "
     "jsonb_typeof(uplink_snapshot) = 'array'"),
    ("ck_vpn_tunnels_routes", "vpn_tunnels",
     "jsonb_typeof(routes) = 'array' AND NOT "
     "jsonb_path_exists(routes, "
     "'$[*] ? (@.type() != \"string\")')"),
    ("ck_voip_profiles_codecs", "voip_profiles",
     "jsonb_typeof(codecs) = 'array' AND NOT "
     "jsonb_path_exists(codecs, "
     "'$[*] ? (@ != \"G.711\" && @ != \"G.729\" "
     "&& @ != \"G.722\")')"),
    ("ck_jobs_payload", "jobs",
     "jsonb_typeof(payload) = 'object'"),
    ("ck_jobs_result", "jobs",
     "result IS NULL OR jsonb_typeof(result) = 'object'"),
    ("ck_settings_value", "settings",
     "jsonb_typeof(value) = 'object'"),
    ("ck_activity_logs_before", "activity_logs",
     "before IS NULL OR jsonb_typeof(before) = 'object'"),
    ("ck_activity_logs_after", "activity_logs",
     "after IS NULL OR jsonb_typeof(after) = 'object'"),
    ("ck_jobs_onu_olt_pair", "jobs",
     "onu_id IS NULL OR olt_id IS NOT NULL"),
    ("ck_activity_logs_onu_olt_pair", "activity_logs",
     "onu_id IS NULL OR olt_id IS NOT NULL"),
)


def upgrade() -> None:
    op.execute(
        "UPDATE activity_logs SET before = NULL "
        "WHERE jsonb_typeof(before) = 'null'")
    op.execute(
        "UPDATE activity_logs SET after = NULL "
        "WHERE jsonb_typeof(after) = 'null'")
    op.create_unique_constraint(
        "uq_onus_id_olt", "onus", ["id", "olt_id"])
    op.drop_constraint(
        "jobs_onu_id_fkey", "jobs", type_="foreignkey")
    op.create_foreign_key(
        "fk_jobs_onu_olt", "jobs", "onus",
        ["onu_id", "olt_id"], ["id", "olt_id"])
    op.drop_constraint(
        "activity_logs_onu_id_fkey", "activity_logs",
        type_="foreignkey")
    op.create_foreign_key(
        "fk_activity_logs_onu_olt", "activity_logs", "onus",
        ["onu_id", "olt_id"], ["id", "olt_id"])
    for name, table, sql in _CHECKS:
        op.create_check_constraint(name, table, sql)


def downgrade() -> None:
    for name, table, _sql in reversed(_CHECKS):
        op.drop_constraint(name, table, type_="check")
    op.drop_constraint(
        "fk_activity_logs_onu_olt", "activity_logs",
        type_="foreignkey")
    op.create_foreign_key(
        "activity_logs_onu_id_fkey", "activity_logs", "onus",
        ["onu_id"], ["id"])
    op.drop_constraint(
        "fk_jobs_onu_olt", "jobs", type_="foreignkey")
    op.create_foreign_key(
        "jobs_onu_id_fkey", "jobs", "onus", ["onu_id"], ["id"])
    op.drop_constraint("uq_onus_id_olt", "onus", type_="unique")
