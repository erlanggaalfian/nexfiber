"""Tunnel VPN OpenVPN per MikroTik (fitur VPN Tunnels dari SmartOLT).

username = CN sertifikat klien (satu sertifikat per tunnel). Password
tersimpan terenkripsi Fernet; plaintext hanya dipakai saat membuat
skrip .rsc MikroTik untuk admin yang berhak. routes = daftar subnet
CIDR di belakang MikroTik, diterapkan sebagai iroute CCD + ip route
server. status/client_ip/tunnel_ip disinkronkan dari status log
OpenVPN berdasarkan CN (bukan urutan baris).
"""

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    text,
)
from sqlalchemy.dialects.postgresql import BYTEA, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.core.serial import ascii_lower_sql_text
from app.models.mixins import TimestampMixin


class VpnTunnel(TimestampMixin, Base):
    __tablename__ = "vpn_tunnels"
    __table_args__ = (
        Index("uq_vpn_tunnels_username",
              text(ascii_lower_sql_text()), unique=True),
        # Status hanya dua nilai dari sinkron log OpenVPN; DB
        # menegakkannya juga (putaran 181, migrasi e2130a000033).
        CheckConstraint("status IN ('connected', 'disconnected')",
                        name="ck_vpn_tunnels_status"),
        # Bentuk JSONB sisa putaran 241 (putaran 277):
        # routes adalah array string CIDR yang dibaca
        # _route_networks untuk iroute/route server;
        # elemen bukan string sebelumnya baru gagal di
        # jalur penerapan route. Pra-cek produksi
        # 2026-12-10: 2 array, 5 elemen string.
        CheckConstraint(
            "jsonb_typeof(routes) = 'array' AND NOT "
            "jsonb_path_exists(routes, "
            "'$[*] ? (@.type() != \"string\")')",
            name="ck_vpn_tunnels_routes"),
    )

    username: Mapped[str] = mapped_column(String(64), nullable=False)
    password_enc: Mapped[bytes] = mapped_column(BYTEA, nullable=False)
    routes: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="disconnected")
    client_ip: Mapped[str | None] = mapped_column(String(45), nullable=True)
    tunnel_ip: Mapped[str | None] = mapped_column(String(45), nullable=True)
    last_seen_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True)
    cert_issued_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True)
    created_by: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id"), nullable=True)
