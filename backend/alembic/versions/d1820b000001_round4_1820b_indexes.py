"""Indeks unik paket B jalan 2026-12-03 18:20 (S3, S4, S14, S15).

S3: nama speed profile unik per arah, per OLT dan global. Cek aplikasi
saja kalah balapan dua create bersamaan; nama tersimpan sudah
clean_profile_name sehingga lower(name) selaras dengan cek aplikasi.
Duplikat yang sudah ada membuat migrasi gagal jujur dengan rincian,
bukan digabung diam-diam.

S4: splitter manual tanpa code unik (zone, nama ternormalisasi).
Indeks hanya dipasang bila tidak ada duplikat lama; bila duplikat
lama ditemukan, indeks dilewati (cek aplikasi tetap mencegah
duplikat baru) supaya deploy tidak macet oleh data lama.

S14: satu is_default VoIP per scope. Duplikat default lama
diselesaikan deterministik: baris ber-id terkecil per scope tetap
default, sisanya dimatikan, lalu indeks parsial dipasang.

S15: username case-insensitive. Tabrakan lower(username) di antara
baris aktif membuat migrasi gagal jujur. Username aktif
dikanonikkan ke lowercase supaya login (yang menormalisasi masukan
ke lowercase) cocok dengan baris lama berhuruf besar; indeks unik
parsial diganti bentuk lower(username).

Revision ID: d1820b000001
Revises: f0a1b2c3d4e5
Create Date: 2026-12-03
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "d1820b000001"
down_revision: Union[str, None] = "f0a1b2c3d4e5"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_SPLITTER_NORM = "lower(regexp_replace(name, '[-_[:space:]]+', ' ', 'g'))"


def _check_speed_profile_duplicates() -> None:
    bind = op.get_bind()
    rows = bind.execute(sa.text(
        "SELECT olt_id, direction, lower(name) AS nm, count(*) AS n "
        "FROM speed_profiles WHERE olt_id IS NOT NULL "
        "GROUP BY olt_id, direction, lower(name) HAVING count(*) > 1 "
        "ORDER BY olt_id, nm LIMIT 20")).fetchall()
    rows += bind.execute(sa.text(
        "SELECT NULL, direction, lower(name) AS nm, count(*) AS n "
        "FROM speed_profiles WHERE olt_id IS NULL "
        "GROUP BY direction, lower(name) HAVING count(*) > 1 "
        "ORDER BY nm LIMIT 20")).fetchall()
    if rows:
        detail = ", ".join(
            f"OLT {r[0]} arah {r[1]} nama '{r[2]}' ({r[3]} baris)" for r in rows)
        raise RuntimeError(
            "Migrasi indeks speed profile dibatalkan: duplikat nama "
            f"ditemukan: {detail}. Selesaikan duplikatnya manual "
            "(ganti nama atau hapus baris yang salah), lalu jalankan "
            "migrasi lagi.")


def _splitter_duplicates_exist() -> bool:
    row = op.get_bind().execute(sa.text(
        f"SELECT count(*) FROM (SELECT zone_id, {_SPLITTER_NORM} AS nm "
        "FROM splitters WHERE code IS NULL AND zone_id IS NOT NULL "
        f"GROUP BY zone_id, {_SPLITTER_NORM} HAVING count(*) > 1) dup")).scalar()
    return bool(row)


def _check_username_collisions() -> None:
    rows = op.get_bind().execute(sa.text(
        "SELECT lower(username) AS nm, count(*) AS n FROM users "
        "WHERE deleted_at IS NULL "
        "GROUP BY lower(username) HAVING count(*) > 1 "
        "ORDER BY nm LIMIT 20")).fetchall()
    if rows:
        detail = ", ".join(f"'{r[0]}' ({r[1]} baris)" for r in rows)
        raise RuntimeError(
            "Migrasi username lowercase dibatalkan: username aktif "
            f"bertahan hanya berbeda huruf besar/kecil: {detail}. "
            "Selesaikan manual (nonaktifkan/hapus akun yang salah), "
            "lalu jalankan migrasi lagi.")


def upgrade() -> None:
    # S3 speed profile.
    _check_speed_profile_duplicates()
    op.create_index(
        "uq_speed_profile_olt_direction_name", "speed_profiles",
        ["olt_id", "direction", sa.text("lower(name)")], unique=True,
        postgresql_where=sa.text("olt_id IS NOT NULL"))
    op.create_index(
        "uq_speed_profile_global_direction_name", "speed_profiles",
        ["direction", sa.text("lower(name)")], unique=True,
        postgresql_where=sa.text("olt_id IS NULL"))

    # S4 splitter manual: hanya bila aman (tanpa duplikat lama).
    if _splitter_duplicates_exist():
        print("PERINGATAN migrasi d1820b000001: duplikat splitter manual "
              "lama ditemukan; indeks uq_splitter_zone_name_manual "
              "dilewati. Cek aplikasi tetap mencegah duplikat baru.")
    else:
        op.create_index(
            "uq_splitter_zone_name_manual", "splitters",
            ["zone_id", sa.text(_SPLITTER_NORM)], unique=True,
            postgresql_where=sa.text("code IS NULL AND zone_id IS NOT NULL"))

    # S14 default VoIP tunggal per scope.
    op.execute(
        "UPDATE voip_profiles SET is_default = false "
        "WHERE is_default AND id NOT IN ("
        "SELECT min(id) FROM voip_profiles WHERE is_default GROUP BY olt_id)")
    op.create_index(
        "uq_voip_default_per_olt", "voip_profiles", ["olt_id"], unique=True,
        postgresql_where=sa.text("is_default AND olt_id IS NOT NULL"))
    op.create_index(
        "uq_voip_default_global", "voip_profiles", [sa.text("(1)")], unique=True,
        postgresql_where=sa.text("is_default AND olt_id IS NULL"))

    # S15 username case-insensitive.
    _check_username_collisions()
    op.execute(
        "UPDATE users SET username = lower(username) "
        "WHERE deleted_at IS NULL AND username <> lower(username)")
    op.drop_index("uq_users_username_active", table_name="users")
    op.create_index(
        "uq_users_username_active", "users", [sa.text("lower(username)")],
        unique=True, postgresql_where=sa.text("deleted_at IS NULL"))


def downgrade() -> None:
    op.drop_index("uq_users_username_active", table_name="users")
    op.create_index(
        "uq_users_username_active", "users", ["username"], unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"))
    op.drop_index("uq_voip_default_global", table_name="voip_profiles")
    op.drop_index("uq_voip_default_per_olt", table_name="voip_profiles")
    op.execute("DROP INDEX IF EXISTS uq_splitter_zone_name_manual")
    op.drop_index("uq_speed_profile_global_direction_name",
                  table_name="speed_profiles")
    op.drop_index("uq_speed_profile_olt_direction_name",
                  table_name="speed_profiles")
