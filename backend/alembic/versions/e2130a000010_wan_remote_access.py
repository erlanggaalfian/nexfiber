"""Akses Remote WAN per ONU (security-mgmt ingress-type wan).

Revision ID: e2130a000010
Revises: e2130a000009
Create Date: 2026-12-04
"""
from alembic import op
import sqlalchemy as sa

revision = "e2130a000010"
down_revision = "e2130a000009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "onus",
        sa.Column("wan_remote_access", sa.Boolean(), nullable=False,
                  server_default=sa.false()),
    )


def downgrade() -> None:
    op.drop_column("onus", "wan_remote_access")
