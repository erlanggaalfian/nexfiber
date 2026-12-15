"""Profil TR-069 (ACS) yang didorong ke ONU lewat OLT.

Satu profil = satu tujuan ACS + kredensial validasi + jalur VLAN
manajemen. Password ACS tersimpan terenkripsi Fernet (encrypt_secret),
tidak pernah keluar di respons API.
"""

from sqlalchemy import Boolean, CheckConstraint, Index, Integer, String, text
from sqlalchemy.dialects.postgresql import BYTEA
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.core.serial import ascii_lower_sql_text
from app.models.mixins import TimestampMixin


class Tr069Profile(TimestampMixin, Base):
    __tablename__ = "tr069_profiles"
    __table_args__ = (
        # Ekspresi ascii_lower (putaran 674): lower() menyatukan
        # "Kantor" (U+212A) dengan "Kantor".
        Index("uq_tr069_profiles_name",
              text(ascii_lower_sql_text("name")), unique=True),
        Index("uq_tr069_profiles_default", text("(1)"), unique=True,
              postgresql_where=text("is_default")),
        # Rentang dan himpunan yang sama dengan gerbang service,
        # ditegakkan DB juga (putaran 181, migrasi e2130a000033).
        # Bawaan wajib aktif: push menolak profil nonaktif, jadi
        # bawaan nonaktif adalah janji yang tidak bisa dipakai.
        CheckConstraint("vlan_mode IN ('management', 'internet')",
                        name="ck_tr069_profiles_vlan_mode"),
        CheckConstraint("mgmt_priority BETWEEN 0 AND 7",
                        name="ck_tr069_profiles_mgmt_priority"),
        CheckConstraint(
            "mgmt_vlan IS NULL OR mgmt_vlan BETWEEN 1 AND 4094",
            name="ck_tr069_profiles_mgmt_vlan"),
        CheckConstraint(
            "periodic_inform_interval BETWEEN 30 AND 86400",
            name="ck_tr069_profiles_interval"),
        CheckConstraint("NOT (is_default AND NOT is_active)",
                        name="ck_tr069_profiles_default_active"),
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
