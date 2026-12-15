"""Buang ix_jobs_claim lama sesudah indeks klaim 057 terbukti melayani klaim.

Putaran 279 mengganti klaim satu query CASE menjadi dua
langkah berindeks parsial pending (ix_jobs_claim_aged /
ix_jobs_claim_young, migrasi e2130a000057) dan mempertahankan
ix_jobs_claim (status, run_after, priority) sampai statistik
sesudah deploy membuktikan ia tidak lagi dipakai klaim.
Bukti produksi 2026-12-10 sesudah 057 live (deploy 281
18:28 dan 282 19:28 WIB): ix_jobs_claim_aged menanggung
26.493 idx_scan klaim; ix_jobs_claim naik 138.474 ->
147.330 hanya karena clamp_far_future_run_after, UPDATE
per klaim yang menyaring status='pending' AND run_after >
now+1 hari. EXPLAIN produksi atas query itu memilih
ix_jobs_claim, tetapi kedua indeks parsial pending memuat
persis himpunan baris pending dengan run_after ter-INCLUDE,
jadi saringan yang sama tetap terlayani pemindaian indeks
parsial yang terikat jumlah pending (produksi: 3 baris),
bukan ukuran tabel. Query klaim muda ter-EXPLAIN memakai
ix_jobs_claim_aged (index-only + sortir himpunan pending
kecil), metrik macet /api/system/status sudah parallel seq
scan, dan tidak ada query lain yang mengurutkan priority
di luar dua statement klaim (grep Job.priority hanya di
_claim_stmts). Indeks 12 MB ini dibayar pemeliharaannya
pada setiap transisi status jobs (187 ribu baris, churn
tinggi) tanpa pembaca yang tersisa.

Revision ID: e2130a000059
Revises: e2130a000058
Create Date: 2026-12-10
"""
from typing import Sequence, Union

from alembic import op

revision: str = "e2130a000059"
down_revision: Union[str, None] = "e2130a000058"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.drop_index("ix_jobs_claim", table_name="jobs")


def downgrade() -> None:
    op.create_index(
        "ix_jobs_claim", "jobs", ["status", "run_after", "priority"])
