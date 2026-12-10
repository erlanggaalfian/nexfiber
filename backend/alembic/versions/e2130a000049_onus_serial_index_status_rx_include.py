"""Pelebaran INCLUDE indeks serial Configured pada onus.

Putaran 249 E: CTE halaman pencarian ONU (_search_ctes) berjalan
di ix_onus_serial_olt_active (urutan serial_number, berhenti di
LIMIT halaman), tetapi saringan status, signal (bucket
rx_power_dbm), state online/down, dan rx_warn menilai kolom di
luar indeks itu, sehingga tiap baris kandidat membayar
kunjungan heap sebelum LIMIT bisa berhenti. Terukur produksi
2026-12-10 (EXPLAIN ANALYZE, 2.604 ONU aktif): halaman
state=down memindai 728 kandidat serial untuk 50 baris cocok
dengan 1.320 buffer (596 baca disk) dan 7,5 ms pada CTE
halamannya saja, CTE totalnya Bitmap Heap Scan 1.318 blok;
bentuk utuh state=down 33,7 ms dan state=rx_warn 24,8 ms.
Halaman tanpa saringan kolom luar menjawab CTE halamannya
0,3 ms index-only dari indeks yang sama.

Pelebaran INCLUDE (id) menjadi (id, status, rx_power_dbm)
membuat saringan-saringan itu dinilai dari entri indeks pada
sapuan berurutan yang sama: halaman berhenti di LIMIT tanpa
heap-fetch per kandidat, dan CTE total, halaman attention
Dashboard (peringkat dari status+rx), serta hitungan
dashboard per (olt_id, status, bucket rx) mendapat jalur
index-only atas indeks ini (olt_id sudah kolom kunci kedua).
status dan rx_power_dbm sudah menjadi kolom kunci
ix_onus_olt_status_rx_active, ix_onus_pon_status_rx_active,
dan ix_onus_rx_active, jadi UPDATE kedua kolom itu sudah
non-HOT sebelum pelebaran ini dan tidak ada kehilangan HOT
baru; biayanya satu entri indeks tambahan per UPDATE
non-HOT onus. Indeks dibangun ulang dengan nama yang sama
(drop + create dalam satu transaksi migrasi, pola migrasi
pelebaran INCLUDE sebelumnya); downgrade memulihkan bentuk
INCLUDE (id) persis.

Revision ID: e2130a000049
Revises: e2130a000048
Create Date: 2026-12-10
"""
from typing import Sequence, Union

from alembic import op

revision: str = "e2130a000049"
down_revision: Union[str, None] = "e2130a000048"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.drop_index("ix_onus_serial_olt_active", table_name="onus")
    op.create_index(
        "ix_onus_serial_olt_active", "onus",
        ["serial_number", "olt_id"],
        postgresql_where="deleted_at IS NULL",
        postgresql_include=["id", "status", "rx_power_dbm"])


def downgrade() -> None:
    op.drop_index("ix_onus_serial_olt_active", table_name="onus")
    op.create_index(
        "ix_onus_serial_olt_active", "onus",
        ["serial_number", "olt_id"],
        postgresql_where="deleted_at IS NULL",
        postgresql_include=["id"])
