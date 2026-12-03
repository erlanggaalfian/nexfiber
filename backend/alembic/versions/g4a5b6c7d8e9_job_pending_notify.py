"""Trigger pg_notify untuk job pending (LISTEN/NOTIFY worker).

AGENTS.md menetapkan antrean job Postgres SKIP LOCKED + LISTEN/NOTIFY,
tetapi worker selama ini hanya polling 1 detik: job interaktif (klik
Get Status, reboot) menunggu sampai 1 detik sebelum mulai diklaim.
Trigger ini memberi tahu worker seketika saat baris job menjadi
pending (insert baru maupun requeue), worker mendengarkannya lewat
asyncpg add_listener dan polling 1 detik tetap berjalan sebagai
cadangan penuh bila listener mati.

Notify hanya dikirim untuk transisi ke pending: klaim (running) dan
penyelesaian tidak perlu membangunkan worker. Payload id job tidak
dipakai worker (ia mengklaim lewat query SKIP LOCKED yang sama),
tetapi berguna untuk penelusuran manual di psql.

Revision ID: g4a5b6c7d8e9
Revises: f3a4b5c6d7e8
Create Date: 2026-12-03
"""

from typing import Sequence, Union

from alembic import op

revision: str = "g4a5b6c7d8e9"
down_revision: Union[str, None] = "f3a4b5c6d7e8"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        """
        CREATE OR REPLACE FUNCTION nexfiber_notify_job_pending()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        BEGIN
            PERFORM pg_notify('nexfiber_jobs', NEW.id::text);
            RETURN NEW;
        END;
        $$
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_jobs_notify_pending
        AFTER INSERT OR UPDATE OF status ON jobs
        FOR EACH ROW
        WHEN (NEW.status = 'pending')
        EXECUTE FUNCTION nexfiber_notify_job_pending()
        """
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_jobs_notify_pending ON jobs")
    op.execute("DROP FUNCTION IF EXISTS nexfiber_notify_job_pending()")
