from sqlalchemy import (
    BigInteger, CheckConstraint, ForeignKey, Index, Numeric, String,
    text)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.core.serial import ascii_lower_sql_text
from app.models.mixins import TimestampMixin


class Zone(TimestampMixin, Base):
    __tablename__ = "zones"
    # Case-insensitive ASCII, sesuai cek aplikasi
    # (normalize_master_name): "Jakarta" dan "jakarta" milik owner
    # yang sama tidak boleh jadi dua baris, tetapi lower(name)
    # memetakan K menjadi k dan menyatukan zone beda (672).
    __table_args__ = (
        Index("uq_zone_owner_name_lower", "owner_id",
              text(ascii_lower_sql_text("name")), unique=True),
        # Pencarian q ILIKE '%...%' pada nama (migrasi d1820b000002).
        Index("ix_zones_name_trgm", "name", postgresql_using="gin",
              postgresql_ops={"name": "gin_trgm_ops"}),
        # q zone menilai external_id juga (putaran 302,
        # migrasi e2130a000064).
        Index("ix_zones_external_id_trgm", "external_id",
              postgresql_using="gin",
              postgresql_ops={"external_id": "gin_trgm_ops"}),
        # Koordinat berpasangan dan di dalam rentang bumi
        # (putaran 184, migrasi e2130a000035).
        CheckConstraint(
            "(latitude IS NULL) = (longitude IS NULL) AND "
            "(latitude IS NULL OR "
            "(latitude BETWEEN -90 AND 90 AND "
            "longitude BETWEEN -180 AND 180))",
            name="ck_zones_latlon"),
    )

    owner_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    external_id: Mapped[str | None] = mapped_column(String(50), nullable=True)
    latitude: Mapped[float | None] = mapped_column(Numeric(9, 6), nullable=True)
    longitude: Mapped[float | None] = mapped_column(Numeric(9, 6), nullable=True)
