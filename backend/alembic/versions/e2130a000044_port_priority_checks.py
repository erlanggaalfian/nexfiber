"""Check constraint port dan prioritas job.

Revision ID: e2130a000044
Revises: e2130a000043

Rentang port koneksi OLT (cli/snmp 1..65535), port SIP VoIP
(1..65535), prioritas job (0..32767), dan anggaran percobaan
job (0..10; 0 warisan sah sebagai anggaran habis, tes putaran
144) selama ini hanya dijaga skema request dan gerbang service.
Kelas yang sama ditutup putaran 181/184 untuk rentang lain;
port dan prioritas terlewat dari sapuan itu (putaran 238).
Nilai produksi terverifikasi di dalam rentang sebelum migrasi
ditulis (cli 22..22099, snmp 161..2170, priority 10..200,
max_attempts 1..3).
"""

from alembic import op

revision: str = "e2130a000044"
down_revision: str | None = "e2130a000043"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_check_constraint(
        "ck_olts_cli_port", "olts", "cli_port BETWEEN 1 AND 65535")
    op.create_check_constraint(
        "ck_olts_snmp_port", "olts", "snmp_port BETWEEN 1 AND 65535")
    op.create_check_constraint(
        "ck_voip_profiles_sip_port", "voip_profiles",
        "sip_port BETWEEN 1 AND 65535")
    op.create_check_constraint(
        "ck_jobs_priority", "jobs", "priority BETWEEN 0 AND 32767")
    op.create_check_constraint(
        "ck_jobs_max_attempts", "jobs", "max_attempts BETWEEN 0 AND 10")


def downgrade() -> None:
    op.drop_constraint("ck_jobs_max_attempts", "jobs", type_="check")
    op.drop_constraint("ck_jobs_priority", "jobs", type_="check")
    op.drop_constraint(
        "ck_voip_profiles_sip_port", "voip_profiles", type_="check")
    op.drop_constraint("ck_olts_snmp_port", "olts", type_="check")
    op.drop_constraint("ck_olts_cli_port", "olts", type_="check")
