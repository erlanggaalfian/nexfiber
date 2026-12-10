"""Potret bacaan tab Uplink pada olts untuk tampil seketika.

Keluhan pemilik 2026-12-08: tab Uplink terasa sangat lambat
karena setiap buka tab menunggu bacaan CLI penuh (7-60 detik
tergantung kesibukan perangkat yang menserialkan CLI-nya).
Potret bacaan terakhir disimpan di DB: tab menampilkan
potret itu seketika beserta cap waktunya, lalu bacaan live
berjalan di latar belakang dan menggantinya. NULL = belum
pernah terbaca; bacaan pertama tetap sinkron.

Revision ID: e2130a000038
Revises: e2130a000037
Create Date: 2026-12-08
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "e2130a000038"
down_revision: Union[str, None] = "e2130a000037"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("olts", sa.Column(
        "uplink_snapshot", postgresql.JSONB(), nullable=True))
    op.add_column("olts", sa.Column(
        "uplink_snapshot_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("olts", "uplink_snapshot_at")
    op.drop_column("olts", "uplink_snapshot")
