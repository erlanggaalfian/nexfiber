"""Trigger pasangan master per-OLT/global dan induk admin (sisa B238-5).

Putaran 241 memasang FK gabungan onus(pon_port_id, olt_id) dan
mencatat sisa B238-5: FK gabungan polos untuk vlan/profil/
splitter akan menolak pemakaian sah baris global (olt_id NULL),
jadi penegak yang benar adalah trigger BEFORE INSERT/UPDATE:
baris master per-OLT hanya boleh dirujuk ONU OLT itu sendiri,
baris global bebas. Penjaga service memang ada di sebagian
jalur (onu_service untuk splitter, onu_action_service untuk
VLAN), tetapi jalur lain (adopsi sinkron, penerapan preset,
impor) menulis kolom yang sama tanpa penjaga pasangan, dan
penjaga service tidak bisa menutup penulisan yang menyempitkan
master global menjadi per-OLT sesudah ONU asing merujuknya.

Migrasi ini memasang:
- trg_onus_master_pairing: INSERT/UPDATE vlan_id, kedua FK
  profil kecepatan, splitter_id, atau olt_id pada onus
  menolak master per-OLT milik OLT lain.
- trg_*_olt_narrowing pada vlans/speed_profiles/splitters:
  UPDATE olt_id menjadi per-OLT ditolak bila masih ada ONU
  OLT lain yang merujuk baris itu (dan, untuk splitter, anak
  splitter di OLT lain).
- trg_splitters_parent_pairing: induk splitter per-OLT harus
  se-OLT dengan anaknya; induk global bebas.
- FK gabungan splitters(pon_port_id, olt_id) ->
  pon_ports(id, olt_id) menggantikan FK satuan (unik
  (id, olt_id) dari putaran 241), plus CHECK pon_port_id
  hanya bersama olt_id dan parent_id bukan dirinya sendiri.
- trg_users_admin_parent: admin_id harus menunjuk pengguna
  berperan admin/superadmin yang belum terhapus; penurunan
  peran menjadi user ditolak selagi masih ada user aktif di
  bawahnya. CHECK bentuk (role='user')=(admin_id IS NOT NULL)
  dan admin_id<>id sudah ada, tetapi peran target tidak bisa
  ditegakkan CHECK.

Produksi terverifikasi baca-saja 2026-12-09 sebelum migrasi:
0 pelanggaran pasangan vlan/profil unduh/profil unggah/
splitter, 0 splitter ber-PON tanpa OLT atau lintas OLT,
0 induk splitter lintas OLT atau diri sendiri, 0 admin_id
berperan user atau menunjuk induk terhapus.

Revision ID: e2130a000047
Revises: e2130a000046
Create Date: 2026-12-09
"""
from typing import Sequence, Union

from alembic import op

revision: str = "e2130a000047"
down_revision: Union[str, None] = "e2130a000046"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("""
        CREATE OR REPLACE FUNCTION enforce_onu_master_pairing()
        RETURNS trigger AS $$
        DECLARE m_olt bigint;
        BEGIN
            IF NEW.vlan_id IS NOT NULL THEN
                SELECT olt_id INTO m_olt FROM vlans WHERE id = NEW.vlan_id;
                IF m_olt IS NOT NULL AND m_olt <> NEW.olt_id THEN
                    RAISE EXCEPTION 'vlan % milik OLT %, bukan OLT %',
                        NEW.vlan_id, m_olt, NEW.olt_id USING ERRCODE = '23514';
                END IF;
            END IF;
            IF NEW.download_speed_profile_id IS NOT NULL THEN
                SELECT olt_id INTO m_olt FROM speed_profiles
                WHERE id = NEW.download_speed_profile_id;
                IF m_olt IS NOT NULL AND m_olt <> NEW.olt_id THEN
                    RAISE EXCEPTION 'profil unduh % milik OLT %, bukan OLT %',
                        NEW.download_speed_profile_id, m_olt, NEW.olt_id
                        USING ERRCODE = '23514';
                END IF;
            END IF;
            IF NEW.upload_speed_profile_id IS NOT NULL THEN
                SELECT olt_id INTO m_olt FROM speed_profiles
                WHERE id = NEW.upload_speed_profile_id;
                IF m_olt IS NOT NULL AND m_olt <> NEW.olt_id THEN
                    RAISE EXCEPTION 'profil unggah % milik OLT %, bukan OLT %',
                        NEW.upload_speed_profile_id, m_olt, NEW.olt_id
                        USING ERRCODE = '23514';
                END IF;
            END IF;
            IF NEW.splitter_id IS NOT NULL THEN
                SELECT olt_id INTO m_olt FROM splitters WHERE id = NEW.splitter_id;
                IF m_olt IS NOT NULL AND m_olt <> NEW.olt_id THEN
                    RAISE EXCEPTION 'splitter % milik OLT %, bukan OLT %',
                        NEW.splitter_id, m_olt, NEW.olt_id USING ERRCODE = '23514';
                END IF;
            END IF;
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql
    """)
    op.execute("""
        CREATE TRIGGER trg_onus_master_pairing
        BEFORE INSERT OR UPDATE OF vlan_id, download_speed_profile_id,
            upload_speed_profile_id, splitter_id, olt_id
        ON onus FOR EACH ROW EXECUTE FUNCTION enforce_onu_master_pairing()
    """)
    op.execute("""
        CREATE OR REPLACE FUNCTION enforce_master_olt_narrowing()
        RETURNS trigger AS $$
        BEGIN
            IF NEW.olt_id IS NULL THEN
                RETURN NEW;
            END IF;
            IF TG_TABLE_NAME = 'vlans' THEN
                IF EXISTS (SELECT 1 FROM onus
                           WHERE vlan_id = NEW.id AND olt_id <> NEW.olt_id) THEN
                    RAISE EXCEPTION 'vlan % masih dipakai ONU OLT lain', NEW.id
                        USING ERRCODE = '23514';
                END IF;
            ELSIF TG_TABLE_NAME = 'speed_profiles' THEN
                IF EXISTS (SELECT 1 FROM onus
                           WHERE (download_speed_profile_id = NEW.id
                                  OR upload_speed_profile_id = NEW.id)
                             AND olt_id <> NEW.olt_id) THEN
                    RAISE EXCEPTION 'profil % masih dipakai ONU OLT lain', NEW.id
                        USING ERRCODE = '23514';
                END IF;
            ELSIF TG_TABLE_NAME = 'splitters' THEN
                IF EXISTS (SELECT 1 FROM onus
                           WHERE splitter_id = NEW.id AND olt_id <> NEW.olt_id) THEN
                    RAISE EXCEPTION 'splitter % masih dipakai ONU OLT lain', NEW.id
                        USING ERRCODE = '23514';
                END IF;
                IF EXISTS (SELECT 1 FROM splitters
                           WHERE parent_id = NEW.id AND olt_id IS NOT NULL
                             AND olt_id <> NEW.olt_id) THEN
                    RAISE EXCEPTION 'splitter % masih induk splitter OLT lain', NEW.id
                        USING ERRCODE = '23514';
                END IF;
            END IF;
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql
    """)
    for table in ("vlans", "speed_profiles", "splitters"):
        op.execute(f"""
            CREATE TRIGGER trg_{table}_olt_narrowing
            BEFORE UPDATE OF olt_id ON {table}
            FOR EACH ROW EXECUTE FUNCTION enforce_master_olt_narrowing()
        """)
    op.execute("""
        CREATE OR REPLACE FUNCTION enforce_splitter_parent_pairing()
        RETURNS trigger AS $$
        DECLARE p_olt bigint;
        BEGIN
            IF NEW.parent_id IS NOT NULL AND NEW.olt_id IS NOT NULL THEN
                SELECT olt_id INTO p_olt FROM splitters WHERE id = NEW.parent_id;
                IF p_olt IS NOT NULL AND p_olt <> NEW.olt_id THEN
                    RAISE EXCEPTION 'induk splitter % milik OLT %, bukan OLT %',
                        NEW.parent_id, p_olt, NEW.olt_id USING ERRCODE = '23514';
                END IF;
            END IF;
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql
    """)
    op.execute("""
        CREATE TRIGGER trg_splitters_parent_pairing
        BEFORE INSERT OR UPDATE OF parent_id, olt_id ON splitters
        FOR EACH ROW EXECUTE FUNCTION enforce_splitter_parent_pairing()
    """)
    op.drop_constraint("splitters_pon_port_id_fkey", "splitters",
                       type_="foreignkey")
    op.create_foreign_key(
        "fk_splitters_pon_port_olt", "splitters", "pon_ports",
        ["pon_port_id", "olt_id"], ["id", "olt_id"])
    op.create_check_constraint(
        "ck_splitters_pon_requires_olt", "splitters",
        "pon_port_id IS NULL OR olt_id IS NOT NULL")
    op.create_check_constraint(
        "ck_splitters_parent_not_self", "splitters",
        "parent_id IS NULL OR parent_id <> id")
    op.execute("""
        CREATE OR REPLACE FUNCTION enforce_user_admin_parent()
        RETURNS trigger AS $$
        DECLARE a_role text; a_deleted timestamptz;
        BEGIN
            IF NEW.admin_id IS NOT NULL THEN
                SELECT role::text, deleted_at INTO a_role, a_deleted
                FROM users WHERE id = NEW.admin_id;
                IF FOUND THEN
                    IF a_role NOT IN ('admin', 'superadmin') THEN
                        RAISE EXCEPTION 'admin_id % bukan admin/superadmin',
                            NEW.admin_id USING ERRCODE = '23514';
                    END IF;
                    IF a_deleted IS NOT NULL THEN
                        RAISE EXCEPTION 'admin_id % sudah dihapus',
                            NEW.admin_id USING ERRCODE = '23514';
                    END IF;
                END IF;
            END IF;
            IF TG_OP = 'UPDATE' AND NEW.role = 'user' AND OLD.role <> 'user' THEN
                IF EXISTS (SELECT 1 FROM users
                           WHERE admin_id = NEW.id AND deleted_at IS NULL) THEN
                    RAISE EXCEPTION
                        'pengguna % masih punya user aktif di bawahnya', NEW.id
                        USING ERRCODE = '23514';
                END IF;
            END IF;
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql
    """)
    op.execute("""
        CREATE TRIGGER trg_users_admin_parent
        BEFORE INSERT OR UPDATE OF admin_id, role ON users
        FOR EACH ROW EXECUTE FUNCTION enforce_user_admin_parent()
    """)


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_users_admin_parent ON users")
    op.execute("DROP FUNCTION IF EXISTS enforce_user_admin_parent()")
    op.drop_constraint("ck_splitters_parent_not_self", "splitters",
                       type_="check")
    op.drop_constraint("ck_splitters_pon_requires_olt", "splitters",
                       type_="check")
    op.drop_constraint("fk_splitters_pon_port_olt", "splitters",
                       type_="foreignkey")
    op.create_foreign_key(
        "splitters_pon_port_id_fkey", "splitters", "pon_ports",
        ["pon_port_id"], ["id"])
    op.execute(
        "DROP TRIGGER IF EXISTS trg_splitters_parent_pairing ON splitters")
    op.execute("DROP FUNCTION IF EXISTS enforce_splitter_parent_pairing()")
    for table in ("vlans", "speed_profiles", "splitters"):
        op.execute(f"DROP TRIGGER IF EXISTS trg_{table}_olt_narrowing ON {table}")
    op.execute("DROP FUNCTION IF EXISTS enforce_master_olt_narrowing()")
    op.execute("DROP TRIGGER IF EXISTS trg_onus_master_pairing ON onus")
    op.execute("DROP FUNCTION IF EXISTS enforce_onu_master_pairing()")
