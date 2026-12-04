"""Profil TR-069 (ACS) yang didorong ke ONU lewat OLT.

Satu profil = satu tujuan ACS + kredensial validasi + jalur VLAN
manajemen. Password ACS tersimpan terenkripsi Fernet (encrypt_secret),
tidak pernah keluar di respons API.
"""

from sqlalchemy import Boolean, Index, Integer, String, text
from sqlalchemy.dialects.postgresql import BYTEA
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models.mixins import TimestampMixin


class Tr069Profile(TimestampMixin, Base):
    __tablename__ = "tr069_profiles"
    __table_args__ = (
        Index("uq_tr069_profiles_name", text("lower(name)"), unique=True),
        Index("uq_tr069_profiles_default", text("(1)"), unique=True,
              postgresql_where=text("is_default")),
    )

    name: Mapped[str] = mapped_column(String(100), nullable=False)
    acs_url: Mapped[str] = mapped_column(String(255), nullable=False)
    username: Mapped[str | None] = mapped_column(String(100), nullable=True)
    password_enc: Mapped[bytes | None] = mapped_column(BYTEA, nullable=True)
    periodic_inform_interval: Mapped[int] = mapped_column(
        Integer, nullable=False, default=300)
    mgmt_vlan: Mapped[int | None] = mapped_column(Integer, nullable=True)
    mgmt_priority: Mapped[int] = mapped_column(Integer, nullable=False, default=2)
    # management = iphost 2 VLAN manajemen terpisah; internet = ikut
    # VLAN internet/PPPoE (iphost 1) seperti mode SmartOLT.
    vlan_mode: Mapped[str] = mapped_column(
        String(20), nullable=False, default="management")
    is_default: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    description: Mapped[str | None] = mapped_column(String(255), nullable=True)
