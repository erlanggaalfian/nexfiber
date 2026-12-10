"""Job type sync_onu_metadata: sinkron metadata ONU cepat via SNMP tiap menit.

Keputusan pemilik 2026-12-03: nama, deskripsi, ODP, dan turunan deskripsi
lainnya disinkronkan via SNMP supaya perubahan CLI masuk dalam hitungan
menit, bukan menunggu siklus inventaris CLI 15 menit. Inventaris CLI tetap
menjadi rekonsiliasi penuh dan cadangan bila SNMP gagal.

Dua hal:
1. Nilai baru `sync_onu_metadata` pada enum job_type.
2. Predikat partial unique uq_jobs_sync_pending_per_olt diperluas memuat tipe
   baru, supaya jadwal per menit tidak menumpuk (satu sinkron metadata aktif
   per OLT).

Revision ID: e5f6a7b8c9d0
Revises: d4e5f6a7b8c9
"""

from collections.abc import Sequence

from alembic import op

revision: str = "e5f6a7b8c9d0"
down_revision: str | None = "d4e5f6a7b8c9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TYPES_WITH_METADATA = (
    "'sync_onu_status','sync_onu_metadata','sync_onu_optical','sync_unconfigured',"
    "'sync_olt_metrics','sample_onu_traffic','backup_olt_config',"
    "'sync_speed_profiles','test_connection','save_olt_config'"
)
_TYPES_WITHOUT_METADATA = (
    "'sync_onu_status','sync_onu_optical','sync_unconfigured',"
    "'sync_olt_metrics','sample_onu_traffic','backup_olt_config',"
    "'sync_speed_profiles','test_connection','save_olt_config'"
)


def _recreate_index(types: str) -> None:
    op.execute("DROP INDEX IF EXISTS uq_jobs_sync_pending_per_olt")
    op.execute(
        "CREATE UNIQUE INDEX uq_jobs_sync_pending_per_olt ON jobs (job_type, olt_id) "
        f"WHERE status IN ('pending','running') AND job_type IN ({types})"
    )


def upgrade() -> None:
    # ALTER TYPE ... ADD VALUE tidak bisa di dalam blok transaksi di Postgres < 12;
    # commit dulu supaya aman di semua versi yang didukung (pola e8f9a0b1c2d3).
    op.execute("COMMIT")
    op.execute("ALTER TYPE job_type ADD VALUE IF NOT EXISTS 'sync_onu_metadata'")
    _recreate_index(_TYPES_WITH_METADATA)


def downgrade() -> None:
    # Postgres tidak mendukung DROP VALUE pada enum; nilai dibiarkan (pola
    # e8f9a0b1c2d3). Indeks dikembalikan ke predikat tanpa sync_onu_metadata.
    _recreate_index(_TYPES_WITHOUT_METADATA)
