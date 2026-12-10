"""Serial ONU aktif dikanonikkan ke huruf besar.

Serial tersimpan berhuruf campuran (adopsi inventaris lama menyimpan
ejaan perangkat apa adanya) membuat lookup berkunci serial gagal 404:
semua jalur pencarian menormalisasi masukan ke huruf besar, jadi baris
"FhttC..." tidak pernah cocok dengan pencarian "FHTTC...". Titik simpan
kini mengkanonikkan serial (parser driver, adopsi inventaris/SNMP,
authorize, unconfigured); migrasi ini menyembuhkan baris aktif yang
sudah terlanjur tersimpan campuran.

Bila dua baris aktif pada OLT yang sama hanya berbeda ejaan huruf
(kanonisnya sama), migrasi gagal dengan pesan jelas: itu duplikat nyata
yang harus diselesaikan operator manual, bukan digabung diam-diam.

Baris pending unconfigured yang bertabrakan sesudah kanonisasi
didahulukan yang terakhir terlihat (pending bersifat sesaat dan
ditulis ulang tiap pindaian), lalu sisanya dikanonikkan.

Revision ID: f0a1b2c3d4e5
Revises: e0f1a2b3c4d5
Create Date: 2026-12-03
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "f0a1b2c3d4e5"
down_revision: Union[str, None] = "e0f1a2b3c4d5"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_CANON = "upper(btrim(serial_number))"


def _check_active_duplicates() -> None:
    rows = op.get_bind().execute(sa.text(
        f"SELECT olt_id, {_CANON} AS serial, count(*) AS n FROM onus "
        "WHERE deleted_at IS NULL "
        f"GROUP BY olt_id, {_CANON} HAVING count(*) > 1 "
        "ORDER BY olt_id, serial LIMIT 20"
    )).fetchall()
    if rows:
        detail = ", ".join(
            f"OLT {r[0]} serial {r[1]} ({r[2]} baris)" for r in rows)
        raise RuntimeError(
            "Migrasi kanonisasi serial dibatalkan: serial aktif duplikat "
            f"(hanya berbeda ejaan huruf) ditemukan: {detail}. Selesaikan "
            "duplikatnya manual (soft-delete baris yang salah), lalu "
            "jalankan migrasi lagi.")


def upgrade() -> None:
    _check_active_duplicates()
    op.execute(
        f"UPDATE onus SET serial_number = {_CANON} "
        f"WHERE deleted_at IS NULL AND serial_number <> {_CANON}")
    # Pending: buang duplikat kanonis yang lebih lama terlihat, lalu
    # kanonikkan sisanya supaya get_pending menemukannya.
    op.execute(
        "DELETE FROM unconfigured_onus u USING unconfigured_onus v "
        "WHERE u.olt_id = v.olt_id "
        "AND upper(btrim(u.serial_number)) = upper(btrim(v.serial_number)) "
        "AND (u.last_seen_at, u.id) < (v.last_seen_at, v.id)")
    op.execute(
        f"UPDATE unconfigured_onus SET serial_number = {_CANON} "
        f"WHERE serial_number <> {_CANON}")


def downgrade() -> None:
    # Ejaan huruf asli tidak bisa dipulihkan, dan bentuk kanonis adalah
    # kontrak lookup sekarang: downgrade sengaja tidak mengubah apa pun.
    pass
