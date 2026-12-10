"""Indeks id ONU per OLT non-parsial + autovacuum rollup lebih rapat (putaran 138 E).

Dua biaya terukur produksi 2026-12-07 pada jalur Graph Data:

- Statistik ter-scope (hitungan dan ujung histori) menghitung
  histori ONU terhapus juga, jadi subquery cakupannya
  (SELECT id FROM onus WHERE olt_id IN cakupan) tidak membawa
  saringan deleted_at dan tidak bisa memakai indeks parsial
  deleted_at IS NULL yang ada. Planner memindai heap onus
  penuh: 18.469 halaman / 16,8 ribu buffer read untuk cakupan
  satu OLT berisi 254 ONU (94 ms daftar id saja, 154 ms
  probe cadangan ujung, 76 ms hitungan trafik). Indeks
  non-parsial (olt_id, id) menjawab daftar id itu index-only
  (visibility map onus 18.096/18.469 halaman all-visible).
  Indeks parsial lama tetap melayani jalur daftar aktif;
  indeks ini hanya menambah jalur tanpa saringan deleted_at.
  Biaya tulisnya kecil: olt_id hampir tidak pernah berubah
  dan id adalah PK.

- Indeks rollup dirancang index-only, tetapi refresh rollup
  menghapus+menulis ulang bucket terakhir tiap 15 menit
  sehingga halaman yang disentuhnya kehilangan all-visible
  sampai vacuum berikutnya: scan rollup 24 jam terukur
  membayar 85.170 heap fetches dari 111.639 baris walau
  parameter autovacuum putaran 117 sudah rapat (scale 0,02
  atas 1,08 jt baris = ambang ~21 ribu baris, vacuum pemicu
  insert baru jalan sesudah ~2 jam penulisan refresh).
  Parameter rollup dirapatkan lagi di sini (insert scale
  0,002 + ambang 200, vacuum scale 0,005 + ambang 200)
  supaya vacuum mengikuti ritme refresh 15 menit; tabelnya
  16 ribu halaman sehingga vacuum-nya murah. Tabel panas
  lain tidak diubah (parameter putaran 117 tetap).

Tidak ada perubahan data atau kontrak API.

Revision ID: e2130a000030
Revises: e2130a000029
Create Date: 2026-12-07
"""
from typing import Sequence, Union

from alembic import op

revision: str = "e2130a000030"
down_revision: Union[str, None] = "e2130a000029"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_ROLLUP_PARAMS = (
    "autovacuum_vacuum_scale_factor = 0.005, "
    "autovacuum_vacuum_threshold = 200, "
    "autovacuum_vacuum_insert_scale_factor = 0.002, "
    "autovacuum_vacuum_insert_threshold = 200"
)

# Nilai putaran 117 (migrasi e2130a000025) untuk downgrade.
_ROLLUP_PARAMS_117 = (
    "autovacuum_vacuum_scale_factor = 0.02, "
    "autovacuum_vacuum_threshold = 500, "
    "autovacuum_vacuum_insert_scale_factor = 0.02, "
    "autovacuum_vacuum_insert_threshold = 500"
)


def upgrade() -> None:
    op.create_index("ix_onus_olt_id_all", "onus", ["olt_id", "id"])
    op.execute(f"ALTER TABLE onu_graph_rollup SET ({_ROLLUP_PARAMS})")


def downgrade() -> None:
    op.execute(
        f"ALTER TABLE onu_graph_rollup SET ({_ROLLUP_PARAMS_117})")
    op.drop_index("ix_onus_olt_id_all", table_name="onus")
