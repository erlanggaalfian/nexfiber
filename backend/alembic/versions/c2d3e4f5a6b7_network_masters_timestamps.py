"""Default now() untuk created_at/updated_at master jaringan.

Migrasi b0c1d2e3f4a5 membuat created_at/updated_at NOT NULL tanpa
server_default, padahal TimestampMixin mengandalkan default database.
Akibatnya setiap INSERT pool IP, ACL remote, dan profil VoIP gagal
NotNullViolation dan tampil sebagai 409 "nama sudah dipakai" palsu.
Migrasi ini menyelaraskan skema dengan model.

Revision ID: c2d3e4f5a6b7
Revises: b0c1d2e3f4a5
Create Date: 2026-12-02
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "c2d3e4f5a6b7"
down_revision: Union[str, None] = "b0c1d2e3f4a5"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLES = ("ip_pools", "remote_acls", "voip_profiles")


def upgrade() -> None:
    for table in TABLES:
        for column in ("created_at", "updated_at"):
            op.alter_column(
                table, column,
                existing_type=sa.DateTime(timezone=True),
                server_default=sa.func.now(),
            )


def downgrade() -> None:
    for table in TABLES:
        for column in ("created_at", "updated_at"):
            op.alter_column(
                table, column,
                existing_type=sa.DateTime(timezone=True),
                server_default=None,
            )
