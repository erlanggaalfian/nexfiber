from datetime import datetime

from sqlalchemy import (
    BigInteger, CheckConstraint, DateTime, ForeignKey, String, func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class Setting(Base):
    __tablename__ = "settings"
    __table_args__ = (
        # Bentuk JSONB sisa putaran 241 (putaran 277):
        # semua penulis Setting menulis dict dan pembaca
        # mengindeks value sebagai dict; bentuk lain
        # sebelumnya baru gagal di pembaca pengaturan.
        # Pra-cek produksi 2026-12-10: 19/19 objek.
        CheckConstraint(
            "jsonb_typeof(value) = 'object'",
            name="ck_settings_value"),
    )

    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    value: Mapped[dict] = mapped_column(JSONB, nullable=False)
    description: Mapped[str | None] = mapped_column(String(255), nullable=True)
    updated_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
