"""Indeks lapisan data + unique nama master case-insensitive.

Audit lapisan data 2026-12-03 menemukan jalur baca panas tanpa indeks:
detail ONU dicari per serial saja (unique per-OLT tidak bisa seek dari
serial), cek customer_id per authorize/edit memindai onus, hitungan
dashboard per (olt, status, rx), filter rx_warn per rx, hitungan master
per FK (zone/tipe/vlan/preset/profile) memindai onus per baris master,
backup terbaru per OLT memindai olt_config_backups, daftar splitter per
zone/parent, daftar user per admin_id, dan log terbaru global per
created_at. Semua indeks onus parsial deleted_at IS NULL mengikuti
predikat query daftar.

Unique nama katalog Tipe ONU dan preset dibuat case-insensitive
(lower(name)) supaya sama dengan cek aplikasi: unique polos lama
mengizinkan "ALL-ONT" dan "all-ont" menjadi dua baris lewat balapan
get_or_create. Baris duplikat beda huruf yang sudah ada digabung dulu:
referensi ONU/preset diarahkan ke baris ber-id terkecil, lalu duplikat
dihapus (aplikasi memang sudah memperlakukan keduanya sebagai nama yang
sama, jadi tidak ada baris sah yang hilang).

Indeks dibuat CONCURRENTLY mengikuti pola migrasi indeks histori:
tabel onus ditulis sampler dan sinkron berkala.

Revision ID: f3a4b5c6d7e8
Revises: e5f6a7b8c9d2
Create Date: 2026-12-03
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "f3a4b5c6d7e8"
down_revision: Union[str, None] = "e5f6a7b8c9d2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_ONU_INDEXES = [
    ("ix_onus_serial_olt_active", ["serial_number", "olt_id"], "deleted_at IS NULL"),
    ("ix_onus_customer_id_active", ["customer_id"],
     "deleted_at IS NULL AND customer_id IS NOT NULL"),
    ("ix_onus_olt_status_rx_active", ["olt_id", "status", "rx_power_dbm"],
     "deleted_at IS NULL"),
    ("ix_onus_rx_active", ["rx_power_dbm"],
     "deleted_at IS NULL AND rx_power_dbm IS NOT NULL"),
    ("ix_onus_zone_active", ["zone_id"], "deleted_at IS NULL"),
    ("ix_onus_type_active", ["onu_type_id"], "deleted_at IS NULL"),
    ("ix_onus_vlan_active", ["vlan_id"], "deleted_at IS NULL"),
    ("ix_onus_preset_active", ["preset_id"], "deleted_at IS NULL"),
    ("ix_onus_dl_profile_active", ["download_speed_profile_id"], "deleted_at IS NULL"),
    ("ix_onus_ul_profile_active", ["upload_speed_profile_id"], "deleted_at IS NULL"),
]


def _dedupe_onu_types() -> None:
    op.execute(
        """
        UPDATE onus SET onu_type_id = k.keep_id
        FROM (SELECT id, MIN(id) OVER (PARTITION BY lower(name)) AS keep_id
              FROM onu_types) k
        WHERE onus.onu_type_id = k.id AND k.id <> k.keep_id
        """
    )
    op.execute(
        """
        UPDATE onu_presets SET onu_type_id = k.keep_id
        FROM (SELECT id, MIN(id) OVER (PARTITION BY lower(name)) AS keep_id
              FROM onu_types) k
        WHERE onu_presets.onu_type_id = k.id AND k.id <> k.keep_id
        """
    )
    op.execute(
        """
        DELETE FROM onu_types t
        USING (SELECT id, MIN(id) OVER (PARTITION BY lower(name)) AS keep_id
               FROM onu_types) k
        WHERE t.id = k.id AND k.id <> k.keep_id
        """
    )


def _dedupe_presets() -> None:
    op.execute(
        """
        UPDATE onus SET preset_id = k.keep_id
        FROM (SELECT id, MIN(id) OVER (PARTITION BY owner_id, lower(name)) AS keep_id
              FROM onu_presets) k
        WHERE onus.preset_id = k.id AND k.id <> k.keep_id
        """
    )
    op.execute(
        """
        DELETE FROM onu_presets p
        USING (SELECT id, MIN(id) OVER (PARTITION BY owner_id, lower(name)) AS keep_id
               FROM onu_presets) k
        WHERE p.id = k.id AND k.id <> k.keep_id
        """
    )


def upgrade() -> None:
    _dedupe_onu_types()
    _dedupe_presets()
    op.drop_index("uq_onu_type_name", table_name="onu_types")
    op.drop_index("uq_onu_preset_owner_name", table_name="onu_presets")
    # activity_logs terpartisi: CREATE INDEX CONCURRENTLY tidak didukung
    # pada tabel terpartisi, jadi indeks ini dibuat biasa (pola migrasi
    # d4e5f6a7b8c9); Postgres menyebarkannya ke tiap partisi.
    op.create_index("ix_activity_logs_created", "activity_logs", ["created_at"])
    with op.get_context().autocommit_block():
        op.create_index(
            "uq_onu_type_name_lower", "onu_types", [sa.text("lower(name)")],
            unique=True, postgresql_concurrently=True)
        op.create_index(
            "uq_onu_preset_owner_name_lower", "onu_presets",
            ["owner_id", sa.text("lower(name)")],
            unique=True, postgresql_concurrently=True)
        for name, cols, where in _ONU_INDEXES:
            op.create_index(name, "onus", cols, postgresql_concurrently=True,
                            postgresql_where=sa.text(where))
        op.create_index("ix_olt_config_backups_olt_taken", "olt_config_backups",
                        ["olt_id", "taken_at"], postgresql_concurrently=True)
        op.create_index("ix_splitters_zone", "splitters", ["zone_id"],
                        postgresql_concurrently=True)
        op.create_index("ix_splitters_parent", "splitters", ["parent_id"],
                        postgresql_concurrently=True)
        op.create_index("ix_users_admin_active", "users", ["admin_id"],
                        postgresql_concurrently=True,
                        postgresql_where=sa.text(
                            "deleted_at IS NULL AND admin_id IS NOT NULL"))


def downgrade() -> None:
    # Baris duplikat beda huruf yang digabung saat upgrade tidak bisa
    # dipulihkan; downgrade hanya mengembalikan bentuk indeks lama.
    op.drop_index("ix_activity_logs_created", table_name="activity_logs")
    with op.get_context().autocommit_block():
        op.drop_index("ix_users_admin_active", table_name="users",
                      postgresql_concurrently=True)
        op.drop_index("ix_splitters_parent", table_name="splitters",
                      postgresql_concurrently=True)
        op.drop_index("ix_splitters_zone", table_name="splitters",
                      postgresql_concurrently=True)
        op.drop_index("ix_olt_config_backups_olt_taken",
                      table_name="olt_config_backups", postgresql_concurrently=True)
        for name, _cols, _where in reversed(_ONU_INDEXES):
            op.drop_index(name, table_name="onus", postgresql_concurrently=True)
        op.drop_index("uq_onu_preset_owner_name_lower", table_name="onu_presets",
                      postgresql_concurrently=True)
        op.drop_index("uq_onu_type_name_lower", table_name="onu_types",
                      postgresql_concurrently=True)
        op.create_index("uq_onu_preset_owner_name", "onu_presets",
                        ["owner_id", "name"], unique=True,
                        postgresql_concurrently=True)
        op.create_index("uq_onu_type_name", "onu_types", ["name"], unique=True,
                        postgresql_concurrently=True)
