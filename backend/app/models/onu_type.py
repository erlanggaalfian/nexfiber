from sqlalchemy import Boolean, CheckConstraint, Index, Integer, String, text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, TolerantEnum
from app.core.serial import ascii_lower_sql_text
from app.models.mixins import TimestampMixin

OnuPonType = TolerantEnum("gpon", "epon", "xgpon", "xgspon", name="onu_type_pon_type")
OnuTypeCapability = TolerantEnum("bridging", "bridging_routing", name="onu_type_capability")


class OnuType(TimestampMixin, Base):
    """Global catalog (managed by Superadmin), not owner-scoped — PRD 4.6."""

    __tablename__ = "onu_types"
    # Case-insensitive ASCII seperti cek aplikasi: unique polos
    # pada name mengizinkan "ALL-ONT" dan "all-ont" jadi dua baris
    # katalog lewat balapan get_or_create. lower(name) memetakan
    # K warisan menjadi k dan menyatukannya dengan K (putaran 673).
    __table_args__ = (
        Index("uq_onu_type_name_lower",
              text(ascii_lower_sql_text("name")), unique=True),
        Index("ix_onu_types_name_trgm", "name", postgresql_using="gin",
              postgresql_ops={"name": "gin_trgm_ops"}),
        # Jumlah port katalog 0..32 di semua penulis (skema,
        # gerbang service, parser layout nama perangkat):
        # ditegakkan DB juga (putaran 184, migrasi e2130a000035).
        CheckConstraint(
            "eth_ports BETWEEN 0 AND 32 AND "
            "wifi_ssids BETWEEN 0 AND 32 AND "
            "voip_ports BETWEEN 0 AND 32",
            name="ck_onu_types_port_counts"),
    )

    pon_type: Mapped[str] = mapped_column(OnuPonType, nullable=False, default="gpon")
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    eth_ports: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    wifi_ssids: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    voip_ports: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    catv: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    capability: Mapped[str] = mapped_column(OnuTypeCapability, nullable=False, default="bridging")
    allow_custom_profiles: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
