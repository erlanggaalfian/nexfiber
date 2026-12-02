"""Master jaringan: pool IP, ACL remote, profil VoIP (prototipe 2026-12-02).

Revision ID: b0c1d2e3f4a5
Revises: a9b0c1d2e3f4
Create Date: 2026-12-02
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "b0c1d2e3f4a5"
down_revision: Union[str, None] = "a9b0c1d2e3f4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "ip_pools",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("name", sa.String(100), nullable=False, unique=True),
        sa.Column("cidr", postgresql.CIDR(), nullable=False),
        sa.Column("kind", sa.String(20), nullable=False, server_default="wan"),
        sa.Column("olt_id", sa.BigInteger(), sa.ForeignKey("olts.id"), nullable=True),
        sa.Column("gateway", sa.String(45), nullable=True),
        sa.Column("note", sa.String(255), nullable=True),
    )
    op.create_table(
        "remote_acls",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("name", sa.String(100), nullable=False, unique=True),
        sa.Column("cidr", postgresql.CIDR(), nullable=False),
        sa.Column("purpose", sa.String(20), nullable=False, server_default="wan"),
        sa.Column("olt_id", sa.BigInteger(), sa.ForeignKey("olts.id"), nullable=True),
        sa.Column("note", sa.String(255), nullable=True),
    )
    op.create_table(
        "voip_profiles",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("name", sa.String(100), nullable=False, unique=True),
        sa.Column("sip_server", sa.String(255), nullable=False),
        sa.Column("sip_port", sa.Integer(), nullable=False, server_default="5060"),
        sa.Column("codecs", postgresql.JSONB(), nullable=False, server_default="[]"),
        sa.Column("olt_id", sa.BigInteger(), sa.ForeignKey("olts.id"), nullable=True),
        sa.Column("is_default", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("note", sa.String(255), nullable=True),
    )


def downgrade() -> None:
    op.drop_table("voip_profiles")
    op.drop_table("remote_acls")
    op.drop_table("ip_pools")
