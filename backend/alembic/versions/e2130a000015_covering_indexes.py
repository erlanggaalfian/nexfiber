"""Indeks penutup jalur panas (E-08b sampai E-08d, putaran 40).

Subquery halaman Logs dan Configured memilih id + kunci sortir +
total window; indeks lama tidak memuat id sehingga planner membayar
heap fetch per baris terfilter. Migrasi ini:

- activity_logs: indeks (created_at) diganti (created_at, id)
  INCLUDE (olt_id, user_id) supaya subquery halaman dan saringan
  scope Admin bisa index-only; indeks per olt/user/onu/action
  ditambah id dan INCLUDE (action, success) untuk filter umum.
  Tabel terpartisi per bulan: indeks menyebar ke tiap partisi.
- unconfigured_onus: indeks (olt_id, first_seen_at, id) INCLUDE
  kolom tampilan pending, mendukung urutan ORDER BY first_seen_at.
- onus: indeks sortir utama Configured ditambah INCLUDE (id).
- Trigram non-parsial serial ONU dan username pengguna khusus jalur
  pencarian q Logs: subquery log tidak menyaring deleted_at IS NULL
  (baris soft-delete tetap ikut semantik log), jadi indeks trigram
  parsial yang ada tidak sah dipakai planner untuknya.

Revision ID: e2130a000015
Revises: e2130a000014
Create Date: 2026-12-05
"""
from alembic import op
import sqlalchemy as sa

revision = "e2130a000015"
down_revision = "e2130a000014"
branch_labels = None
depends_on = None

_ACTIVE = sa.text("deleted_at IS NULL")


def upgrade() -> None:
    # activity_logs (terpartisi): ganti indeks lama dengan penutup.
    op.drop_index("ix_activity_logs_created", table_name="activity_logs")
    op.create_index(
        "ix_activity_logs_created", "activity_logs", ["created_at", "id"],
        postgresql_include=["olt_id", "user_id"])
    for name, col in (("ix_activity_logs_olt_created", "olt_id"),
                      ("ix_activity_logs_user_created", "user_id"),
                      ("ix_activity_logs_onu_created", "onu_id")):
        op.drop_index(name, table_name="activity_logs")
        op.create_index(
            name, "activity_logs", [col, "created_at", "id"],
            postgresql_include=["action", "success"])
    op.drop_index("ix_activity_logs_action_created", table_name="activity_logs")
    op.create_index(
        "ix_activity_logs_action_created", "activity_logs",
        ["action", "created_at", "id"], postgresql_include=["success"])

    # unconfigured_onus: urutan pending first_seen_at + kolom tampilan.
    op.create_index(
        "ix_unconfigured_olt_first_seen", "unconfigured_onus",
        ["olt_id", "first_seen_at", "id"],
        postgresql_include=["pon_port_id", "serial_number", "onu_type",
                            "last_seen_at"])

    # onus: INCLUDE (id) pada indeks sortir utama Configured.
    for name, cols, where in (
        ("ix_onus_serial_olt_active", ["serial_number", "olt_id"], _ACTIVE),
        ("ix_onus_olt_status_rx_active", ["olt_id", "status", "rx_power_dbm"], _ACTIVE),
        ("ix_onus_customer_name_active", ["customer_name"], _ACTIVE),
        ("ix_onus_last_seen_active", ["last_seen_at"], _ACTIVE),
        ("ix_onus_rx_active", ["rx_power_dbm"],
         sa.text("deleted_at IS NULL AND rx_power_dbm IS NOT NULL")),
        ("ix_onus_olt_rx_active", ["olt_rx_power_dbm"],
         sa.text("deleted_at IS NULL AND olt_rx_power_dbm IS NOT NULL")),
    ):
        op.drop_index(name, table_name="onus")
        op.create_index(name, "onus", cols, postgresql_where=where,
                        postgresql_include=["id"])

    # Trigram non-parsial untuk pencarian q Logs (semantik soft-delete
    # ikut). pg_trgm mungkin tidak tersedia di server tanpa ekstensi;
    # migrasi d1820b000002 sudah memasang ekstensinya, tetapi jaga
    # dengan DO block yang sama supaya migrasi tidak gagal di
    # lingkungan tanpa pg_trgm.
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'pg_trgm') THEN
                EXECUTE 'CREATE INDEX IF NOT EXISTS ix_onus_serial_trgm_all '
                        'ON onus USING gin (serial_number gin_trgm_ops)';
                EXECUTE 'CREATE INDEX IF NOT EXISTS ix_users_username_trgm_all '
                        'ON users USING gin (username gin_trgm_ops)';
            END IF;
        END $$;
        """
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_users_username_trgm_all")
    op.execute("DROP INDEX IF EXISTS ix_onus_serial_trgm_all")
    for name, cols, where in (
        ("ix_onus_serial_olt_active", ["serial_number", "olt_id"], _ACTIVE),
        ("ix_onus_olt_status_rx_active", ["olt_id", "status", "rx_power_dbm"], _ACTIVE),
        ("ix_onus_customer_name_active", ["customer_name"], _ACTIVE),
        ("ix_onus_last_seen_active", ["last_seen_at"], _ACTIVE),
        ("ix_onus_rx_active", ["rx_power_dbm"],
         sa.text("deleted_at IS NULL AND rx_power_dbm IS NOT NULL")),
        ("ix_onus_olt_rx_active", ["olt_rx_power_dbm"],
         sa.text("deleted_at IS NULL AND olt_rx_power_dbm IS NOT NULL")),
    ):
        op.drop_index(name, table_name="onus")
        op.create_index(name, "onus", cols, postgresql_where=where)
    op.drop_index("ix_unconfigured_olt_first_seen", table_name="unconfigured_onus")
    op.drop_index("ix_activity_logs_action_created", table_name="activity_logs")
    op.create_index("ix_activity_logs_action_created", "activity_logs",
                    ["action", "created_at"])
    for name, col in (("ix_activity_logs_olt_created", "olt_id"),
                      ("ix_activity_logs_user_created", "user_id"),
                      ("ix_activity_logs_onu_created", "onu_id")):
        op.drop_index(name, table_name="activity_logs")
        op.create_index(name, "activity_logs", [col, "created_at"])
    op.drop_index("ix_activity_logs_created", table_name="activity_logs")
    op.create_index("ix_activity_logs_created", "activity_logs", ["created_at"])
