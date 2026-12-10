"""Buang dua indeks onus yang konsumennya tidak pernah dikirim UI.

ix_onus_customer_name_active (customer_name INCLUDE id, parsial
deleted_at IS NULL, 14 MB): satu-satunya konsumennya sortir
Configured sort=customer/-customer pada subquery halaman daftar
dan ekspor CSV. Frontend selalu mengirim sort=serial untuk
keduanya, jadi bentuk sortir itu tidak pernah berjalan di
produksi: pg_stat_user_indexes mencatat idx_scan 0 sejak indeks
dibangun ulang migrasi e2130a000015 (2026-12-04), terverifikasi
2026-12-07. EXPLAIN produksi memang memilih indeks ini untuk
bentuk sort=customer (index-only scan, 22 ms), tetapi tanpa
indeks bentuk yang sama dijawab scan + sortir atas himpunan
terfilter (terukur 116 ms atas 2.305 baris aktif; window count
total memang memaksa scan himpunan penuh pada kedua bentuk),
dan himpunan terfilter terikat ukuran armada. Indeks teks ini
dipelihara tiap UPDATE non-HOT onus (3,78 jt dari 5,89 jt
update tercatat), jadi membuangnya memangkas biaya tulis tiap
siklus sinkron tanpa mengubah hasil query mana pun.

ix_onus_olt_config_state_active ((olt_id, config_state) parsial
config_state <> 'success', 8 kB): satu-satunya konsumennya
filter Configured state=not_configured. Frontend tidak pernah
mengirim parameter state (filter UI memakai status dan signal),
jadi bentuk itu tidak pernah berjalan: idx_scan 0 sejak migrasi
e2130a000006 (2026-12-04). Semua filter config_state lain di
kode berjangkar PK (transisi job_repo), tidak memakai indeks
ini. Tanpa indeks, filter not_configured dijawab indeks olt_id
+ saringan atas himpunan terfilter; baris belum-success langka
dan transien (0 baris di produksi saat diukur). Hasil query
tidak berubah.

Revision ID: e2130a000028
Revises: e2130a000027
Create Date: 2026-12-07
"""
from typing import Sequence, Union

from alembic import op

revision: str = "e2130a000028"
down_revision: Union[str, None] = "e2130a000027"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.drop_index("ix_onus_customer_name_active", table_name="onus")
    op.drop_index("ix_onus_olt_config_state_active", table_name="onus")


def downgrade() -> None:
    op.create_index(
        "ix_onus_customer_name_active", "onus", ["customer_name"],
        postgresql_where="deleted_at IS NULL",
        postgresql_include=["id"])
    op.create_index(
        "ix_onus_olt_config_state_active", "onus",
        ["olt_id", "config_state"],
        postgresql_where=(
            "deleted_at IS NULL AND config_state <> 'success'"))
