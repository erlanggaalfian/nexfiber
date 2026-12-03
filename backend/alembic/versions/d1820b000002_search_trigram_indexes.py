"""Indeks trigram pencarian teks (sisa audit area B jalan 20:00).

Semua pencarian `q` memakai ILIKE '%...%' (daftar ONU delapan kolom,
OLT, zone, tipe ONU, splitter, dan Logs pada action/entity_id plus
join username/serial). Tanpa indeks pg_trgm pola itu memindai tabel
penuh; activity_logs yang tumbuh setahun adalah yang paling terasa.
Indeks GIN gin_trgm_ops membuat ILIKE berawalan wildcard tetap bisa
seek untuk pola >= 3 karakter; pola lebih pendek tetap memindai,
tetapi hasilnya benar (indeks hanya soal kecepatan).

Indeks ONU/OLT/user parsial deleted_at IS NULL mengikuti predikat
query daftar. pg_trgm adalah ekstensi trusted Postgres 13+, jadi
pemilik database aplikasi boleh membuatnya tanpa superuser.

Revision ID: d1820b000002
Revises: d1820b000001
Create Date: 2026-12-03
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "d1820b000002"
down_revision: Union[str, None] = "d1820b000001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# (nama indeks, tabel, kolom, parsial deleted_at)
_INDEXES = (
    ("ix_onus_serial_trgm", "onus", "serial_number", True),
    ("ix_onus_customer_name_trgm", "onus", "customer_name", True),
    ("ix_onus_customer_id_trgm", "onus", "customer_id", True),
    ("ix_onus_mac_trgm", "onus", "mac_address", True),
    ("ix_onus_name_trgm", "onus", "name", True),
    ("ix_onus_address_trgm", "onus", "address", True),
    ("ix_onus_pppoe_username_trgm", "onus", "pppoe_username", True),
    ("ix_onus_external_id_trgm", "onus", "external_id", True),
    ("ix_zones_name_trgm", "zones", "name", False),
    ("ix_onu_types_name_trgm", "onu_types", "name", False),
    ("ix_splitters_name_trgm", "splitters", "name", False),
    ("ix_olts_name_trgm", "olts", "name", True),
    ("ix_olts_model_trgm", "olts", "model", True),
    ("ix_users_username_trgm", "users", "username", True),
    ("ix_activity_logs_action_trgm", "activity_logs", "action", False),
    ("ix_activity_logs_entity_trgm", "activity_logs", "entity_id", False),
)


def upgrade() -> None:
    # pg_trgm adalah ekstensi trusted dan termasuk paket postgresql
    # Debian/Ubuntu standar, tetapi build Postgres minimal (mis. binary
    # tes tanpa contrib) tidak memilikinya. Indeks trigram hanya soal
    # kecepatan: tanpa ekstensi, migrasi melewati indeks dengan NOTICE
    # yang jelas alih-alih menggagalkan seluruh upgrade.
    available = op.get_bind().execute(
        sa.text("SELECT 1 FROM pg_available_extensions WHERE name = 'pg_trgm'")
    ).scalar()
    if not available:
        op.execute(
            "DO $$ BEGIN RAISE NOTICE "
            "'pg_trgm tidak tersedia: indeks trigram pencarian dilewati'; "
            "END $$")
        return
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
    for name, table, column, partial in _INDEXES:
        where = " WHERE deleted_at IS NULL" if partial else ""
        op.execute(
            f"CREATE INDEX IF NOT EXISTS {name} ON {table} "
            f"USING gin ({column} gin_trgm_ops){where}")


def downgrade() -> None:
    for name, _table, _column, _partial in reversed(_INDEXES):
        op.execute(f"DROP INDEX IF EXISTS {name}")
    # Ekstensi pg_trgm dibiarkan: ekstensi lain/indeks masa depan bisa
    # memakainya, dan membuang ekstensi bukan syarat rollback indeks.
