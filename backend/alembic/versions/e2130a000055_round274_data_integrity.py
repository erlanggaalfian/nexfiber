"""Integritas dan indeks lapisan data putaran 274.

Tiga perbaikan B putaran 274 dalam satu migrasi:

1. ix_jobs_write_busy_olt: predikat sibuk-tulis klaim dan
   probe zombie timeout menilai job running atau
   ber-error_code JobTimeoutError per OLT saudara. Tanpa
   indeks penutup, keadaan umum "device tidak sibuk"
   memindai riwayat job OLT itu dan membayar heap fetch
   per baris untuk error_code/finished_at/updated_at.
   Indeks parsial ini hanya memuat baris running/timeout
   dan INCLUDE kolom penilaiannya.

2. ix_onus_genieacs_device_active menjadi unik: satu
   device GenieACS hanya boleh terikat ke satu ONU aktif.
   Indeks biasa lama membiarkan device yang sama terikat
   ke dua baris aktif (serial sama di dua OLT atau
   pencocokan IP manajemen), sehingga aksi ACS satu baris
   menyasar CPE pelanggan baris lain. Penulis binding
   memeriksa pemegang aktif lain di bawah lock_acs_device
   sejak putaran ini; indeks unik adalah penegak terakhir
   balapan antartransaksi. Bila produksi menyimpan
   duplikat aktif warisan, pembuatan indeks unik gagal
   keras di migrasi ini dan duplikat harus dibersihkan
   operator lebih dulu (memilih pemenang diam-diam di
   migrasi bisa mengikat CPE ke pelanggan yang salah).

3. fk_unconfigured_pon_port_olt: FK gabungan
   (pon_port_id, olt_id) pada unconfigured_onus, pola
   fk_onus_pon_port_olt putaran 241. FK satuan lama
   membiarkan pending ber-PON milik OLT lain tersimpan,
   lalu daftar pending menampilkan slot/port OLT lain
   dan authorize membawa pasangan salah itu sampai
   ditolak FK gabungan onus. Target unik
   uq_ponport_id_olt sudah ada sejak e2130a000045.

Revision ID: e2130a000055
Revises: e2130a000054
Create Date: 2026-12-10
"""
from typing import Sequence, Union

from alembic import op
from sqlalchemy import text

revision: str = "e2130a000055"
down_revision: Union[str, None] = "e2130a000054"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_index(
        "ix_jobs_write_busy_olt", "jobs", ["olt_id"],
        postgresql_where=text(
            "status = 'running' OR error_code = 'JobTimeoutError'"),
        postgresql_include=["id", "job_type", "status",
                            "error_code", "finished_at",
                            "updated_at"])
    op.drop_index("ix_onus_genieacs_device_active", table_name="onus")
    op.create_index(
        "ix_onus_genieacs_device_active", "onus",
        ["genieacs_device_id"], unique=True,
        postgresql_where=text(
            "deleted_at IS NULL AND genieacs_device_id IS NOT NULL"))
    op.drop_constraint(
        "unconfigured_onus_pon_port_id_fkey", "unconfigured_onus",
        type_="foreignkey")
    op.create_foreign_key(
        "fk_unconfigured_pon_port_olt", "unconfigured_onus",
        "pon_ports", ["pon_port_id", "olt_id"], ["id", "olt_id"])


def downgrade() -> None:
    op.drop_constraint(
        "fk_unconfigured_pon_port_olt", "unconfigured_onus",
        type_="foreignkey")
    op.create_foreign_key(
        "unconfigured_onus_pon_port_id_fkey", "unconfigured_onus",
        "pon_ports", ["pon_port_id"], ["id"])
    op.drop_index("ix_onus_genieacs_device_active", table_name="onus")
    op.create_index(
        "ix_onus_genieacs_device_active", "onus",
        ["genieacs_device_id"],
        postgresql_where=text(
            "deleted_at IS NULL AND genieacs_device_id IS NOT NULL"))
    op.drop_index("ix_jobs_write_busy_olt", table_name="jobs")
