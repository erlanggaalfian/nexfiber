"""Cap waktu inventaris CLI penuh terakhir per OLT.

last_full_inventory_at: penentu mode job sync_olt_metrics.
Inventaris CLI penuh (running-config 3,5 MB pada OLT 2056 ONU,
157 detik) hanya berjalan saat onboarding, sinkron manual, atau
cap ini berumur lebih dari satu jam; siklus metrik 15 menit
lainnya berjalan ringan lewat SNMP saja (optik, metadata,
kesehatan). NULL berarti belum pernah inventaris penuh.

Revision ID: e2130a000017
Revises: e2130a000016
Create Date: 2026-12-05
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "e2130a000017"
down_revision: Union[str, None] = "e2130a000016"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("olts", sa.Column("last_full_inventory_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("olts", "last_full_inventory_at")
