"""Kolom generated category pada activity_logs + indeks kategorinya.

Filter kategori halaman Logs sebelumnya berupa kondisi LIKE
('%.delete', 'olt.%', ...) di activity_log_repo: pola berawalan %
tidak bisa seek indeks action, jadi tiap halaman berkategori
memindai partisi lalu mengurutkan hasilnya (EXPLAIN produksi
2026-12-05: seq scan per partisi + sort untuk kategori delete).
Kategori kini kolom generated STORED dari action (cermin SQL
persis category_of di schemas/activity_log.py, urutan cabang:
spesifik, *.delete, user.login, prefix olt/user, sisanya service),
sehingga filter menjadi equality yang bisa seek indeks
(category, created_at, id) INCLUDE (olt_id, user_id, success)
untuk subquery halaman Logs. Tabel terpartisi per bulan: kolom
dan indeks menyebar ke tiap partisi. Nilai kategori lama tidak
perlu backfill manual: kolom generated menghitung dari action
yang sudah tersimpan.

Revision ID: e2130a000016
Revises: e2130a000015
Create Date: 2026-12-05
"""
from alembic import op
import sqlalchemy as sa

revision = "e2130a000016"
down_revision = "e2130a000015"
branch_labels = None
depends_on = None

_CATEGORY_CASE = (
    "CASE "
    "WHEN action = 'onu.authorize' THEN 'authorize' "
    "WHEN action = 'onu.reboot' THEN 'reboot' "
    "WHEN action LIKE '%.delete' OR action = 'onu.restore_factory' THEN 'delete' "
    "WHEN action = 'user.login' THEN 'login' "
    "WHEN action = 'olt' OR action LIKE 'olt.%' THEN 'olt' "
    "WHEN action = 'user' OR action LIKE 'user.%' THEN 'user' "
    "ELSE 'service' END"
)


def upgrade() -> None:
    op.add_column(
        "activity_logs",
        sa.Column("category", sa.String(20),
                  sa.Computed(_CATEGORY_CASE, persisted=True),
                  nullable=False))
    op.create_index(
        "ix_activity_logs_category_created", "activity_logs",
        ["category", "created_at", "id"],
        postgresql_include=["olt_id", "user_id", "success"])


def downgrade() -> None:
    op.drop_index("ix_activity_logs_category_created",
                  table_name="activity_logs")
    op.drop_column("activity_logs", "category")
