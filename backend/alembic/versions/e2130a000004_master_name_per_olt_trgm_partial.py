"""Nama master jaringan unik per OLT + trigram users/olts parsial (D6/D11).

Nama pool/ACL/profil VoIP sebelumnya unik global: nama sama di dua OLT
berbeda ditolak padahal scope-nya memang per OLT. Diganti dua indeks
unik parsial per tabel: (olt_id, name) untuk baris ber-OLT dan (name)
untuk baris global.

Trigram users/olts dibuat parsial deleted_at IS NULL mengikuti
predikat query daftarnya, sama seperti trigram onus yang sudah parsial.

Revision ID: e2130a000004
Revises: e2130a000003
"""

import sqlalchemy as sa
from alembic import op

revision = "e2130a000004"
down_revision = "e2130a000003"
branch_labels = None
depends_on = None

_MASTERS = (
    ("ip_pools", "ip_pools_name_key", "uq_ip_pools_olt_name", "uq_ip_pools_global_name"),
    ("remote_acls", "remote_acls_name_key", "uq_remote_acls_olt_name", "uq_remote_acls_global_name"),
    ("voip_profiles", "voip_profiles_name_key", "uq_voip_profiles_olt_name", "uq_voip_profiles_global_name"),
)

_TRGM = (
    ("ix_users_username_trgm", "users", "username"),
    ("ix_olts_name_trgm", "olts", "name"),
    ("ix_olts_model_trgm", "olts", "model"),
)


def upgrade() -> None:
    # Nilai enum job baru untuk job pindah PON (D7).
    op.execute("COMMIT")
    op.execute("ALTER TYPE job_type ADD VALUE IF NOT EXISTS 'move_onu'")
    # Idempoten: percobaan deploy pertama sempat menerapkan sebagian
    # DDL sebelum gagal (COMMIT enum mengakhiri transaksi), jadi semua
    # langkah memakai IF EXISTS / IF NOT EXISTS.
    for table, old_key, olt_idx, global_idx in _MASTERS:
        op.execute(
            f"ALTER TABLE {table} DROP CONSTRAINT IF EXISTS {old_key}")
        op.execute(
            f"CREATE UNIQUE INDEX IF NOT EXISTS {olt_idx} ON {table} "
            f"(olt_id, lower(name)) WHERE olt_id IS NOT NULL")
        op.execute(
            f"CREATE UNIQUE INDEX IF NOT EXISTS {global_idx} ON {table} "
            f"(lower(name)) WHERE olt_id IS NULL")
    # pg_trgm bisa tidak ada di build Postgres minimal (d1820b000002
    # melewati indeksnya di sana): tanpa ekstensi, gin_trgm_ops tidak
    # dikenal dan migrasi ini putus di tengah instalasi segar. Indeks
    # trigram hanya soal kecepatan, jadi lewati dengan pola penjaga
    # yang sama seperti d1820b000002 dan e2130a000015 (putaran 300).
    trgm = op.get_bind().execute(
        sa.text("SELECT 1 FROM pg_extension WHERE extname = 'pg_trgm'")
    ).scalar()
    if trgm:
        for name, table, column in _TRGM:
            op.execute(f"DROP INDEX IF EXISTS {name}")
            op.create_index(name, table, [column], postgresql_using="gin",
                            postgresql_ops={column: "gin_trgm_ops"},
                            postgresql_where="deleted_at IS NULL")
    # admin_state tidak terbaca = NULL jujur, bukan "enabled" karangan
    # saat insert inventaris (D24).
    op.alter_column("onus", "admin_state", nullable=True)


def downgrade() -> None:
    op.execute("UPDATE onus SET admin_state = 'enabled' WHERE admin_state IS NULL")
    op.alter_column("onus", "admin_state", nullable=False)
    # Tanpa pg_trgm indeksnya tidak pernah dibuat upgrade: drop
    # ber-IF EXISTS dan buat ulang hanya bila ekstensinya ada.
    trgm = op.get_bind().execute(
        sa.text("SELECT 1 FROM pg_extension WHERE extname = 'pg_trgm'")
    ).scalar()
    for name, table, column in _TRGM:
        op.execute(f"DROP INDEX IF EXISTS {name}")
        if trgm:
            op.create_index(name, table, [column], postgresql_using="gin",
                            postgresql_ops={column: "gin_trgm_ops"})
    for table, old_key, olt_idx, global_idx in _MASTERS:
        op.drop_index(global_idx, table_name=table)
        op.drop_index(olt_idx, table_name=table)
        op.create_unique_constraint(old_key, table, ["name"])
