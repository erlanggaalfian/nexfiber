"""Job type save_olt_config: simpan running-config OLT ke startup (`write`) per jam.

Keputusan pemilik 2026-12-01: auto save/write di OLT per 1 jam supaya perubahan
konfigurasi dari jalur mana pun tidak hilang bila OLT reboot.

Dua hal:
1. Nilai baru `save_olt_config` pada enum job_type.
2. Predikat partial unique uq_jobs_sync_pending_per_olt diperluas memuat tipe
   baru, supaya jadwal per jam tidak menumpuk (satu save aktif per OLT).

Revision ID: e8f9a0b1c2d3
Revises: d7a300000002
"""

from collections.abc import Sequence

from alembic import op

revision: str = "e8f9a0b1c2d3"
down_revision: str | None = "d7a300000002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TYPES_WITH_SAVE = (
    "'sync_onu_status','sync_onu_optical','sync_unconfigured',"
    "'sync_olt_metrics','sample_onu_traffic','backup_olt_config',"
    "'sync_speed_profiles','test_connection','save_olt_config'"
)
_TYPES_WITHOUT_SAVE = (
    "'sync_onu_status','sync_onu_optical','sync_unconfigured',"
    "'sync_olt_metrics','sample_onu_traffic','backup_olt_config',"
    "'sync_speed_profiles','test_connection'"
)


def _recreate_index(types: str) -> None:
    op.execute("DROP INDEX IF EXISTS uq_jobs_sync_pending_per_olt")
    op.execute(
        "CREATE UNIQUE INDEX uq_jobs_sync_pending_per_olt ON jobs (job_type, olt_id) "
        f"WHERE status IN ('pending','running') AND job_type IN ({types})"
    )


def upgrade() -> None:
    # ALTER TYPE ... ADD VALUE tidak bisa di dalam blok transaksi di Postgres < 12;
    # commit dulu supaya aman di semua versi yang didukung (pola a2b3c4d5e6f7).
    op.execute("COMMIT")
    op.execute("ALTER TYPE job_type ADD VALUE IF NOT EXISTS 'save_olt_config'")
    _recreate_index(_TYPES_WITH_SAVE)


def downgrade() -> None:
    # Postgres tidak mendukung DROP VALUE pada enum; nilai dibiarkan (pola
    # a2b3c4d5e6f7). Indeks dikembalikan ke predikat tanpa save_olt_config.
    _recreate_index(_TYPES_WITHOUT_SAVE)
