from sqlalchemy import (
    BigInteger, CheckConstraint, Enum, ForeignKey, Index, Integer,
    String, text)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models.mixins import TimestampMixin

OnuPresetMode = Enum("routing", "bridging", name="onu_preset_onu_mode")
OnuPresetWanMode = Enum("webpage", "dhcp", "static", "pppoe", name="onu_preset_wan_mode")


class OnuPreset(TimestampMixin, Base):
    """Config template picked when authorizing an ONU — name matched per-OLT at use (PRD 4.6)."""

    __tablename__ = "onu_presets"
    # Case-insensitive seperti preset_name_taken (lower(name)).
    __table_args__ = (
        Index("uq_onu_preset_owner_name_lower", "owner_id", text("lower(name)"),
              unique=True),
        # VLAN preset 1..4094 ditegakkan DB juga (putaran 184,
        # migrasi e2130a000035).
        CheckConstraint("vlan IS NULL OR vlan BETWEEN 1 AND 4094",
                        name="ck_onu_presets_vlan"),
    )

    owner_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    # Indeks FK (putaran 253 B4, migrasi e2130a000050): probe
    # pemakaian pada hapus master dan penegakan FK tidak lagi
    # memindai seluruh tabel preset.
    onu_type_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("onu_types.id"), nullable=False, index=True)
    vlan: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Nama profil bisa 61 karakter (skema) sampai 100 (hasil sinkron
    # perangkat): kolom 50 menolak preset yang merujuk profil sah.
    download_profile: Mapped[str | None] = mapped_column(String(100), nullable=True)
    upload_profile: Mapped[str | None] = mapped_column(String(100), nullable=True)
    onu_mode: Mapped[str] = mapped_column(OnuPresetMode, nullable=False, default="routing")
    wan_mode: Mapped[str] = mapped_column(OnuPresetWanMode, nullable=False, default="dhcp")
    zone_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("zones.id"), nullable=True, index=True)
    splitter_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("splitters.id"), nullable=True, index=True)
