"""Indeks penutup filter layanan/akses Configured pada onus.

Putaran 246 E: filter layanan/akses Configured (perintah
pemilik 2026-12-09) menyaring config_method, wan_mode,
onu_mode, admin_state, wan_remote_access, dan keberadaan
ip_address — kolom tanpa indeks baca. CTE total pencarian
(_search_ctes) menilai saringan itu lewat Bitmap Heap Scan
atas seluruh himpunan aktif: bitmap diambil dari indeks
parsial deleted_at mana pun, lalu tiap baris aktif
di-heap-fetch hanya untuk membaca kolom filternya. Terukur
produksi 2026-12-09 (EXPLAIN ANALYZE bentuk _search_ctes
sortir serial, halaman 50): total wan_modes=webpage
5,8-16,4 ms atas 1.317 blok heap (1.001 dari 2.604 baris
cocok), onu_modes=routing 16,4 ms, config_methods=omci
6,0 ms, wan_modes=pppoe 5,3 ms, wan_remote=aktif 5,2 ms,
admin_states=disabled 4,3 ms, mgmt_ip=tidak 4,1 ms;
bentuk ter-scope satu OLT besar (2.092 ONU) membayar
10,2 ms untuk total yang sama. Filter terindeks
mgmt_ip=ada menjawab totalnya 0,07 ms index-only lewat
ix_onus_ip_active — pola yang sama yang indeks ini
perluas ke enam saringan lain.

Indeks penutup (olt_id, config_method, wan_mode, onu_mode,
admin_state, wan_remote_access) INCLUDE (id, ip_address)
WHERE deleted_at IS NULL: olt_id memimpin untuk seek scope
pemanggil, kolom filter dinilai dari entri indeks
(termasuk bentuk efektif IS NULL/'' pada mode dan IS NULL
ip_address lewat INCLUDE), dan id ikut INCLUDE supaya CTE
halaman selektif bisa memilih bitmap index-only + sortir
himpunan kecil alih-alih memindai indeks serial sambil
heap-fetch seluruh armada (admin_states=disabled: 1 baris
cocok, halaman lama 4,1 ms). Satu indeks untuk enam
saringan: kolom-kolom ini berubah langka (hanya lewat aksi
operator atau sinkron perubahan perangkat), jadi biaya
pemeliharaan per UPDATE non-HOT onus adalah satu entri
indeks, bukan enam. Indeks parsial mengikuti predikat
query daftar (deleted_at IS NULL) seperti indeks baca
onus lain.

Revision ID: e2130a000048
Revises: e2130a000047
Create Date: 2026-12-09
"""
from typing import Sequence, Union

from alembic import op

revision: str = "e2130a000048"
down_revision: Union[str, None] = "e2130a000047"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_index(
        "ix_onus_service_filter_active", "onus",
        ["olt_id", "config_method", "wan_mode", "onu_mode",
         "admin_state", "wan_remote_access"],
        postgresql_where="deleted_at IS NULL",
        postgresql_include=["id", "ip_address"])


def downgrade() -> None:
    op.drop_index("ix_onus_service_filter_active", table_name="onus")
