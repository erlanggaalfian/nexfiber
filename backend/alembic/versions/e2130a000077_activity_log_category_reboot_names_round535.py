"""Kategori Logs ejaan nama reboot/factory-reset lain (putaran 535).

Reboot massal satu PON tercatat olt.pon_reboot_onus sehingga jatuh
ke kategori olt, dan aksi langsung Detail ONU tercatat
onu.action.reboot / onu.action.restore-factory sehingga jatuh ke
service; ketiganya hilang dari filter Reboot/Delete halaman Logs
padahal operasi yang sama lewat jalur lain (onu.reboot,
onu.tr069_reboot, onu.restore_factory, onu.tr069_factory_reset)
masuk Reboot/Delete. Ekspresi kolom generated category dibangun
ulang dengan ketiga nama itu sekategori operasinya; baris lama ikut
terhitung ulang dari action tersimpan, tanpa backfill manual.
Indeks kategori dibangun ulang persis seperti migrasi
e2130a000076.

Revision ID: e2130a000077
Revises: e2130a000076
Create Date: 2026-12-14
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "e2130a000077"
down_revision: Union[str, None] = "e2130a000076"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_CATEGORY_CASE_NEW = (
    "CASE "
    "WHEN action = 'onu.authorize' THEN 'authorize' "
    "WHEN action IN ('onu.reboot', 'onu.tr069_reboot', "
    "'olt.pon_reboot_onus', 'onu.action.reboot') THEN 'reboot' "
    "WHEN action LIKE '%.delete' "
    "OR action LIKE '%\\_delete' ESCAPE '\\' OR action IN "
    "('onu.restore_factory', 'onu.tr069_factory_reset', "
    "'onu.tr069_delete_device', 'onu.action.restore-factory') "
    "THEN 'delete' "
    "WHEN action = 'user.login' THEN 'login' "
    "WHEN action = 'olt' OR action LIKE 'olt.%' THEN 'olt' "
    "WHEN action = 'user' OR action LIKE 'user.%' THEN 'user' "
    "ELSE 'service' END"
)

_CATEGORY_CASE_OLD = (
    "CASE "
    "WHEN action = 'onu.authorize' THEN 'authorize' "
    "WHEN action IN ('onu.reboot', 'onu.tr069_reboot') THEN 'reboot' "
    "WHEN action LIKE '%.delete' "
    "OR action LIKE '%\\_delete' ESCAPE '\\' OR action IN "
    "('onu.restore_factory', 'onu.tr069_factory_reset', "
    "'onu.tr069_delete_device') THEN 'delete' "
    "WHEN action = 'user.login' THEN 'login' "
    "WHEN action = 'olt' OR action LIKE 'olt.%' THEN 'olt' "
    "WHEN action = 'user' OR action LIKE 'user.%' THEN 'user' "
    "ELSE 'service' END"
)


def _rebuild_category(case_sql: str) -> None:
    op.drop_index("ix_activity_logs_category_created",
                  table_name="activity_logs")
    op.drop_column("activity_logs", "category")
    op.add_column(
        "activity_logs",
        sa.Column("category", sa.String(20),
                  sa.Computed(case_sql, persisted=True),
                  nullable=False))
    op.create_index(
        "ix_activity_logs_category_created", "activity_logs",
        ["category", "created_at", "id"],
        postgresql_include=["olt_id", "user_id", "success"])


def upgrade() -> None:
    _rebuild_category(_CATEGORY_CASE_NEW)


def downgrade() -> None:
    _rebuild_category(_CATEGORY_CASE_OLD)
