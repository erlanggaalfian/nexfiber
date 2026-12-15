"""Indeks ekspresi payload cleanup_device_id pada jobs (putaran 306 B2).

Probe cleanup ACS menyaring jobs lewat ekspresi JSONB
payload ->> 'cleanup_device_id': sapuan per jam housekeeping
(housekeeping_service) menilai device/status/finished_at job
tr069_delete_device tanpa predikat status, dan idempotensi
cleanup job_service menilai himpunan aktif lintas OLT. Tanpa
indeks ekspresi, sapuan memindai seluruh tabel jobs (retensi
180 hari, 117 ribu baris terukur 2026-12-03) dengan evaluasi
->> per baris, berulang per batch keyset ONU terhapus.
Indeks parsial ini hanya memuat baris cleanup (segelintir)
dan INCLUDE status/finished_at membuat sapuan index-only.

Revision ID: e2130a000066
Revises: e2130a000065
Create Date: 2026-12-11
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "e2130a000066"
down_revision: Union[str, None] = "e2130a000065"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_index(
        "ix_jobs_cleanup_device",
        "jobs",
        [sa.text("(payload ->> 'cleanup_device_id')")],
        postgresql_where=sa.text("job_type = 'tr069_delete_device'"),
        postgresql_include=["status", "finished_at"])


def downgrade() -> None:
    op.drop_index("ix_jobs_cleanup_device", table_name="jobs")
