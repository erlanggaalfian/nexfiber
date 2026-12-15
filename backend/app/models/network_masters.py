"""Master network untuk UI prototipe (2026-12-02): pool IP, ACL remote, profil VoIP.

Ketiganya master data aplikasi: dipakai popup WAN/Mgmt IP (pilihan pool),
WAN remote access (ACL), dan tab VoIP profiles. Penegakan ke device
membutuhkan perintah CLI yang belum terverifikasi untuk ACL dan profil VoIP,
jadi baris ini tidak diklaim sudah diterapkan ke OLT; pengaktifan VoIP per
ONU tetap lewat aksi voip-enable yang sudah ada.
"""

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    String,
    text,
)
from sqlalchemy.dialects.postgresql import CIDR, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.core.serial import ascii_lower_sql_text
from app.models.mixins import TimestampMixin


class IpPool(TimestampMixin, Base):
    __tablename__ = "ip_pools"
    # Nama unik per scope OLT (D6): pool "WAN" di dua OLT berbeda sah,
    # global hanya satu. Migrasi e2130a000004. Ekspresi ascii_lower
    # (putaran 675): lower(name) menyatukan "Kantor" (U+212A) dengan
    # "Kantor" di keenam indeks nama master jaringan ini.
    __table_args__ = (
        Index("uq_ip_pools_olt_name", "olt_id", text(ascii_lower_sql_text("name")), unique=True,
              postgresql_where=text("olt_id IS NOT NULL")),
        Index("uq_ip_pools_global_name", text(ascii_lower_sql_text("name")), unique=True,
              postgresql_where=text("olt_id IS NULL")),
        # Himpunan kind tertutup di service; DB menegakkannya juga
        # (putaran 181, migrasi e2130a000033).
        CheckConstraint("kind IN ('wan', 'management')",
                        name="ck_ip_pools_kind"),
    )

    name: Mapped[str] = mapped_column(String(100), nullable=False)
    cidr: Mapped[str] = mapped_column(CIDR, nullable=False)
    kind: Mapped[str] = mapped_column(String(20), nullable=False, default="wan")  # wan | management
    olt_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("olts.id"), nullable=True)
    gateway: Mapped[str | None] = mapped_column(String(45), nullable=True)
    note: Mapped[str | None] = mapped_column(String(255), nullable=True)


class RemoteAcl(TimestampMixin, Base):
    __tablename__ = "remote_acls"
    __table_args__ = (
        Index("uq_remote_acls_olt_name", "olt_id", text(ascii_lower_sql_text("name")), unique=True,
              postgresql_where=text("olt_id IS NOT NULL")),
        Index("uq_remote_acls_global_name", text(ascii_lower_sql_text("name")), unique=True,
              postgresql_where=text("olt_id IS NULL")),
        CheckConstraint("purpose IN ('wan', 'management')",
                        name="ck_remote_acls_purpose"),
    )

    name: Mapped[str] = mapped_column(String(100), nullable=False)
    cidr: Mapped[str] = mapped_column(CIDR, nullable=False)
    purpose: Mapped[str] = mapped_column(String(20), nullable=False, default="wan")  # wan | management
    olt_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("olts.id"), nullable=True)
    note: Mapped[str | None] = mapped_column(String(255), nullable=True)


class VoipProfile(TimestampMixin, Base):
    __tablename__ = "voip_profiles"
    # Satu default per scope: per OLT, dan satu untuk scope global.
    __table_args__ = (
        Index("uq_voip_default_per_olt", "olt_id", unique=True,
              postgresql_where=text("is_default AND olt_id IS NOT NULL")),
        Index("uq_voip_default_global", text("(1)"), unique=True,
              postgresql_where=text("is_default AND olt_id IS NULL")),
        Index("uq_voip_profiles_olt_name", "olt_id", text(ascii_lower_sql_text("name")), unique=True,
              postgresql_where=text("olt_id IS NOT NULL")),
        Index("uq_voip_profiles_global_name", text(ascii_lower_sql_text("name")), unique=True,
              postgresql_where=text("olt_id IS NULL")),
        # Port SIP 1..65535 di skema + service; ditegakkan DB
        # juga (putaran 238, migrasi e2130a000044).
        CheckConstraint("sip_port BETWEEN 1 AND 65535",
                        name="ck_voip_profiles_sip_port"),
        # Bentuk JSONB sisa putaran 241 (putaran 277):
        # codecs hanya tiga kode sah skema/service;
        # _codecs_out menyaring bentuk korup diam-diam
        # sehingga profil tampil tanpa codec seolah
        # memang kosong.
        CheckConstraint(
            "jsonb_typeof(codecs) = 'array' AND NOT "
            "jsonb_path_exists(codecs, "
            "'$[*] ? (@ != \"G.711\" && @ != \"G.729\" "
            "&& @ != \"G.722\")')",
            name="ck_voip_profiles_codecs"),
    )

    name: Mapped[str] = mapped_column(String(100), nullable=False)
    sip_server: Mapped[str] = mapped_column(String(255), nullable=False)
    sip_port: Mapped[int] = mapped_column(Integer, nullable=False, default=5060)
    codecs: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    olt_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("olts.id"), nullable=True)
    is_default: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    note: Mapped[str | None] = mapped_column(String(255), nullable=True)
