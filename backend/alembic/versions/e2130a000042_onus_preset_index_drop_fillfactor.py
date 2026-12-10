"""Buang indeks preset onus + fillfactor 70 onus (putaran 213 E).

Dua biaya tulis terukur produksi 2026-12-09 pada tabel onus
(2.610 baris aktif, 4.729 baris total): heap 144 MB dan
indeks 209 MB untuk rata-rata baris hidup ~715 byte
(~3,4 MB data hidup), 7,39 juta UPDATE sepanjang umur
statistik dengan hanya 39 persen HOT, dan laju berjalan
1.063 UPDATE/menit (704 HOT, 359 non-HOT). Setiap UPDATE
non-HOT menulis entri baru ke seluruh ~28 indeks onus, jadi
indeks tanpa konsumen nyata adalah biaya murni per siklus
sinkron.

ix_onus_preset_active (preset_id, parsial deleted_at IS
NULL, 3,7 MB): konsumennya hitungan ONU per preset (daftar
preset LEFT JOIN GROUP BY di master_data_repo.list_presets
dan count_onus per preset pada ubah/hapus preset). Produksi
tidak punya satu pun baris onu_presets dan tidak ada ONU
ber-preset_id terisi: pg_stat mencatat idx_scan 21
sepanjang umur statistik, dan EXPLAIN bentuk daftar preset
menunjukkan Nested Loop dengan Index Only Scan indeks ini
berstatus "never executed". Tanpa indeks, hitungan per
preset dijawab hash join / scan atas himpunan aktif yang
terikat ukuran armada (bentuk scan penuh 2.610 baris
terukur ~14 ms) pada aksi preset yang langka; hasil query
tidak berubah. Pola yang sama dengan pembuangan indeks
putaran 72/123/124.

fillfactor 70 pada onus: halaman baru (insert dan hasil
rewrite berikutnya) menyisakan 30 persen ruang untuk versi
baris HOT, supaya UPDATE kolom tak terindeks (cap
last_seen_at/last_sync_at) tetap HOT alih-alih menumpahkan
versi baris ke halaman lain dan meninggalkan lubang.
Parameter ini tidak menulis ulang halaman yang sudah ada:
penyusutan heap/indeks yang sudah membengkak tetap
membutuhkan REINDEX/VACUUM FULL operasional (keputusan
pemilik yang masih terbuka), dan sesudah rewrite itu
fillfactor 70 menjaga ruang HOT-nya tidak langsung habis
lagi. Downgrade mengembalikan fillfactor bawaan 100.

Tidak ada perubahan data atau kontrak API.

Revision ID: e2130a000042
Revises: e2130a000041
Create Date: 2026-12-09
"""
from typing import Sequence, Union

from alembic import op

revision: str = "e2130a000042"
down_revision: Union[str, None] = "e2130a000041"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.drop_index("ix_onus_preset_active", table_name="onus")
    op.execute("ALTER TABLE onus SET (fillfactor = 70)")


def downgrade() -> None:
    op.execute("ALTER TABLE onus SET (fillfactor = 100)")
    op.create_index(
        "ix_onus_preset_active", "onus", ["preset_id"],
        postgresql_where="deleted_at IS NULL")
