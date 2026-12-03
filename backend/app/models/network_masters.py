"""Master jaringan untuk UI prototipe (2026-12-02): pool IP, ACL remote, profil VoIP.

Ketiganya master data aplikasi: dipakai popup WAN/Mgmt IP (pilihan pool),
WAN remote access (ACL), dan tab VoIP profiles. Penegakan ke perangkat
membutuhkan perintah CLI yang belum terverifikasi untuk ACL dan profil VoIP,
jadi baris ini tidak diklaim sudah diterapkan ke OLT; pengaktifan VoIP per
ONU tetap lewat aksi voip-enable yang sudah ada.
"""

from sqlalchemy import BigInteger, Boolean, ForeignKey, Index, Integer, String, text
from sqlalchemy.dialects.postgresql import CIDR, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models.mixins import TimestampMixin


class IpPool(TimestampMixin, Base):
    __tablename__ = "ip_pools"
    # Nama unik per scope OLT (D6): pool "WAN" di dua OLT berbeda sah,
    # global hanya satu. Migrasi e2130a000004.
    __table_args__ = (
        Index("uq_ip_pools_olt_name", "olt_id", text("lower(name)"), unique=True,
              postgresql_where=text("olt_id IS NOT NULL")),
        Index("uq_ip_pools_global_name", text("lower(name)"), unique=True,
              postgresql_where=text("olt_id IS NULL")),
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
        Index("uq_remote_acls_olt_name", "olt_id", text("lower(name)"), unique=True,
              postgresql_where=text("olt_id IS NOT NULL")),
        Index("uq_remote_acls_global_name", text("lower(name)"), unique=True,
              postgresql_where=text("olt_id IS NULL")),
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
        Index("uq_voip_profiles_olt_name", "olt_id", text("lower(name)"), unique=True,
              postgresql_where=text("olt_id IS NOT NULL")),
        Index("uq_voip_profiles_global_name", text("lower(name)"), unique=True,
              postgresql_where=text("olt_id IS NULL")),
    )

    name: Mapped[str] = mapped_column(String(100), nullable=False)
    sip_server: Mapped[str] = mapped_column(String(255), nullable=False)
    sip_port: Mapped[int] = mapped_column(Integer, nullable=False, default=5060)
    codecs: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    olt_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("olts.id"), nullable=True)
    is_default: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    note: Mapped[str | None] = mapped_column(String(255), nullable=True)
