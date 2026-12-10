"""Fitur TR-069 (GenieACS) dan VPN Tunnels (OpenVPN) dari SmartOLT.

TR-069: tabel profil ACS, kolom metode konfigurasi ONU (omci/tr069),
FK profil TR-069 menggantikan kolom teks bebas lama, dan tipe job ACS
(reboot/reset/refresh/set-params/hapus device lewat NBI; tr069_push
sudah ada sebagai job CLI pendorong profil ke OLT).

VPN: tabel tunnel OpenVPN per MikroTik (username = CN sertifikat,
password terenkripsi Fernet seperti kredensial OLT, routes JSON,
status sinkron dari status log OpenVPN).

Revision ID: e2130a000009
Revises: e2130a000008
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "e2130a000009"
down_revision = "e2130a000008"
branch_labels = None
depends_on = None

_JOB_VALUES = (
    "tr069_reboot",
    "tr069_factory_reset",
    "tr069_refresh",
    "tr069_set_params",
    "tr069_delete_device",
)


def upgrade() -> None:
    # ALTER TYPE ... ADD VALUE tidak boleh di dalam blok transaksi yang
    # kemudian memakai nilai barunya; COMMIT dulu seperti migrasi enum
    # sebelumnya. Semua langkah idempoten (deploy gagal sebagian bisa
    # diulang aman).
    op.execute("COMMIT")
    for value in _JOB_VALUES:
        op.execute(f"ALTER TYPE job_type ADD VALUE IF NOT EXISTS '{value}'")

    op.execute(
        """
        CREATE TABLE IF NOT EXISTS tr069_profiles (
            id BIGSERIAL PRIMARY KEY,
            name VARCHAR(100) NOT NULL,
            acs_url VARCHAR(255) NOT NULL,
            username VARCHAR(100),
            password_enc BYTEA,
            periodic_inform_interval INTEGER NOT NULL DEFAULT 300,
            mgmt_vlan INTEGER,
            mgmt_priority INTEGER NOT NULL DEFAULT 2,
            vlan_mode VARCHAR(20) NOT NULL DEFAULT 'management',
            is_default BOOLEAN NOT NULL DEFAULT FALSE,
            is_active BOOLEAN NOT NULL DEFAULT TRUE,
            description VARCHAR(255),
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_tr069_profiles_name "
        "ON tr069_profiles (lower(name))"
    )
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_tr069_profiles_default "
        "ON tr069_profiles ((1)) WHERE is_default"
    )

    # Metode konfigurasi ONU: omci (bawaan) atau tr069 (WAN dikelola ACS).
    op.execute(
        "ALTER TABLE onus ADD COLUMN IF NOT EXISTS config_method "
        "VARCHAR(10) NOT NULL DEFAULT 'omci'"
    )
    # tr069_profile_id lama teks bebas (Phase 2, tidak pernah terisi):
    # ganti FK bigint ke tr069_profiles.
    op.execute("ALTER TABLE onus DROP COLUMN IF EXISTS tr069_profile_id")
    op.execute(
        "ALTER TABLE onus ADD COLUMN IF NOT EXISTS tr069_profile_id BIGINT "
        "REFERENCES tr069_profiles(id) ON DELETE SET NULL"
    )

    op.execute(
        """
        CREATE TABLE IF NOT EXISTS vpn_tunnels (
            id BIGSERIAL PRIMARY KEY,
            username VARCHAR(64) NOT NULL,
            password_enc BYTEA NOT NULL,
            routes JSONB NOT NULL DEFAULT '[]'::jsonb,
            status VARCHAR(20) NOT NULL DEFAULT 'disconnected',
            client_ip VARCHAR(45),
            tunnel_ip VARCHAR(45),
            last_seen_at TIMESTAMPTZ,
            cert_issued_at TIMESTAMPTZ,
            created_by BIGINT REFERENCES users(id),
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_vpn_tunnels_username "
        "ON vpn_tunnels (lower(username))"
    )

    # Pengaturan bawaan fitur; service membaca dengan fallback yang sama
    # bila baris belum ada, jadi seed ini hanya membuat nilainya terlihat.
    op.execute(
        """
        INSERT INTO settings (key, value, description) VALUES
        ('tr069', '{"enabled": true, "nbi_url": "http://127.0.0.1:7559", "cwmp_url": "http://127.0.0.1:7547"}'::jsonb,
         'TR-069 GenieACS: NBI server-side dan URL CWMP untuk ONU'),
        ('vpn', '{"enabled": true, "server_host": "", "port": 1194, "subnet": "10.198.198.0/24"}'::jsonb,
         'VPN OpenVPN: host publik, port, dan subnet tunnel')
        ON CONFLICT (key) DO NOTHING
        """
    )


def downgrade() -> None:
    op.execute("DELETE FROM settings WHERE key IN ('tr069', 'vpn')")
    op.execute("DROP TABLE IF EXISTS vpn_tunnels")
    op.execute("ALTER TABLE onus DROP COLUMN IF EXISTS tr069_profile_id")
    op.execute(
        "ALTER TABLE onus ADD COLUMN IF NOT EXISTS tr069_profile_id VARCHAR(50)"
    )
    op.execute("ALTER TABLE onus DROP COLUMN IF EXISTS config_method")
    op.execute("DROP TABLE IF EXISTS tr069_profiles")
    # Nilai enum job tidak bisa dicabut di Postgres; dibiarkan.
