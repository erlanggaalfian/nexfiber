"""Indeks jalur panas putaran kedua (kinerja dashboard/graph/jobs).

Audit kinerja 2026-12-03 putaran kedua menemukan:

- Stream SSE jobs membaca perubahan per (updated_at, id) tiap detik
  per klien tanpa indeks pendukung: terukur produksi Parallel Seq
  Scan + Sort atas 117 ribu baris jobs (retensi 180 hari) pada tiap
  tick. ix_jobs_updated_id membuat tick itu range scan indeks.
  Daftar jobs (filter status, urut id menurun, LIMIT) mendapat
  ix_jobs_status_id dengan alasan yang sama.
- Kolom sortir/filter Configured yang belum terindeks: customer_name,
  olt_rx_power_dbm, last_seen_at, dan onu_type (kolom string yang
  benar-benar dipakai filter; indeks tipe putaran pertama menutupi FK
  onu_type_id).
- Hitungan per PON (count + online + avg Rx) memindai onus per baris
  PON; indeks penutup (pon_port_id, status) INCLUDE (rx_power_dbm)
  melayaninya index-only.

Indeks onus parsial deleted_at IS NULL mengikuti predikat query
daftar, pola sama dengan migrasi f3a4b5c6d7e8. Dibuat CONCURRENTLY:
onus dan jobs ditulis sampler, sinkron, dan worker berkala.

Revision ID: a6b7c8d9e0f1
Revises: g4a5b6c7d8e9
Create Date: 2026-12-03
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "a6b7c8d9e0f1"
down_revision: Union[str, None] = "g4a5b6c7d8e9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_ONU_INDEXES = [
    ("ix_onus_customer_name_active", ["customer_name"], "deleted_at IS NULL", None),
    ("ix_onus_olt_rx_active", ["olt_rx_power_dbm"],
     "deleted_at IS NULL AND olt_rx_power_dbm IS NOT NULL", None),
    ("ix_onus_last_seen_active", ["last_seen_at"], "deleted_at IS NULL", None),
    ("ix_onus_onu_type_str_active", ["onu_type"], "deleted_at IS NULL", None),
    ("ix_onus_pon_status_rx_active", ["pon_port_id", "status"],
     "deleted_at IS NULL", ["rx_power_dbm"]),
]


def upgrade() -> None:
    with op.get_context().autocommit_block():
        op.create_index("ix_jobs_updated_id", "jobs", ["updated_at", "id"],
                        postgresql_concurrently=True)
        op.create_index("ix_jobs_status_id", "jobs", ["status", "id"],
                        postgresql_concurrently=True)
        for name, cols, where, include in _ONU_INDEXES:
            kwargs = {"postgresql_concurrently": True,
                      "postgresql_where": sa.text(where)}
            if include:
                kwargs["postgresql_include"] = include
            op.create_index(name, "onus", cols, **kwargs)


def downgrade() -> None:
    with op.get_context().autocommit_block():
        for name, _cols, _where, _include in reversed(_ONU_INDEXES):
            op.drop_index(name, table_name="onus", postgresql_concurrently=True)
        op.drop_index("ix_jobs_status_id", table_name="jobs",
                      postgresql_concurrently=True)
        op.drop_index("ix_jobs_updated_id", table_name="jobs",
                      postgresql_concurrently=True)
