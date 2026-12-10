"""Indeks FK preset ONU (onu_type_id, zone_id, splitter_id).

Putaran 253 B4: ketiga FK onu_presets tidak berindeks, sehingga
probe pemakaian pada hapus zone/tipe/splitter
(master_data_service usage_hits) dan penegakan FK saat master
dihapus memindai seluruh tabel preset. Dampak hari ini kecil
(preset langka), tetapi indeks FK adalah bentuk baku kolom
rujukan dan biayanya tiga indeks btree kecil pada tabel master.
Tanpa parsial: tabel preset tidak soft-delete. Nama mengikuti
konvensi index=True SQLAlchemy seperti ix_onu_presets_owner_id.

Revision ID: e2130a000050
Revises: e2130a000049
Create Date: 2026-12-10
"""
from typing import Sequence, Union

from alembic import op

revision: str = "e2130a000050"
down_revision: Union[str, None] = "e2130a000049"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_index("ix_onu_presets_onu_type_id", "onu_presets",
                    ["onu_type_id"])
    op.create_index("ix_onu_presets_zone_id", "onu_presets",
                    ["zone_id"])
    op.create_index("ix_onu_presets_splitter_id", "onu_presets",
                    ["splitter_id"])


def downgrade() -> None:
    op.drop_index("ix_onu_presets_splitter_id", table_name="onu_presets")
    op.drop_index("ix_onu_presets_zone_id", table_name="onu_presets")
    op.drop_index("ix_onu_presets_onu_type_id", table_name="onu_presets")
