"""FK onus.tr069_profile_id tanpa ON DELETE SET NULL (putaran 91).

FK lama (migrasi e2130a000009) memakai ON DELETE SET NULL, satu-
satunya penyimpangan dari pola master lain di repo ini (detach
rujukan ONU ter-soft-delete lalu FK 409 jujur). Balapan nyata:
push-profil menempelkan profil ke ONU aktif di antara cek
"masih dipakai" pada delete_profile dan commit hapusnya, lalu
SET NULL melepas profil ONU aktif itu diam-diam sementara
config_method-nya tetap tr069. Tanpa aksi ON DELETE, balapan
yang sama menabrak FK dan menjawab 409; rujukan baris terhapus
dikosongkan delete_profile dalam transaksi yang sama.

Nama constraint lama dicari dari katalog (FK inline migrasi 009
bernama otomatis Postgres), bukan ditebak.

Revision ID: e2130a000022
Revises: e2130a000021
Create Date: 2026-12-06
"""
from typing import Sequence, Union

from alembic import op

revision: str = "e2130a000022"
down_revision: Union[str, None] = "e2130a000021"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _replace_fk(on_delete: str) -> None:
    op.execute(
        """
        DO $$
        DECLARE
            fk_name text;
        BEGIN
            SELECT con.conname INTO fk_name
            FROM pg_constraint con
            JOIN pg_class rel ON rel.oid = con.conrelid
            JOIN pg_attribute att
              ON att.attrelid = rel.oid AND att.attnum = ANY (con.conkey)
            WHERE rel.relname = 'onus'
              AND con.contype = 'f'
              AND att.attname = 'tr069_profile_id';
            IF fk_name IS NOT NULL THEN
                EXECUTE format(
                    'ALTER TABLE onus DROP CONSTRAINT %I', fk_name);
            END IF;
        END $$;
        """)
    op.execute(
        "ALTER TABLE onus ADD CONSTRAINT fk_onus_tr069_profile_id "
        f"FOREIGN KEY (tr069_profile_id) REFERENCES tr069_profiles(id)"
        f"{on_delete}")


def upgrade() -> None:
    _replace_fk("")


def downgrade() -> None:
    _replace_fk(" ON DELETE SET NULL")
