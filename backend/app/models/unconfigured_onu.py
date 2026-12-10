from datetime import datetime

from sqlalchemy import (
    BigInteger,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class UnconfiguredOnu(Base):
    """Latest sync_unconfigured scan per OLT; feeds /onus/pending. Rows not seen in a
    successful scan are deleted, and a row is removed once its ONU is authorized.
    """

    __tablename__ = "unconfigured_onus"
    __table_args__ = (
        UniqueConstraint("olt_id", "serial_number", name="uq_unconfigured_olt_serial"),
        # PON pending harus milik OLT pending itu sendiri
        # (putaran 274, pola fk_onus_pon_port_olt putaran 241):
        # FK satuan lama membiarkan pasangan lintas OLT
        # tersimpan, lalu daftar pending menampilkan
        # slot/port PON milik OLT lain dan authorize membawa
        # pasangan salah itu sampai ditolak FK gabungan onus
        # sebagai pending beracun permanen.
        ForeignKeyConstraint(
            ["pon_port_id", "olt_id"], ["pon_ports.id", "pon_ports.olt_id"],
            name="fk_unconfigured_pon_port_olt"),
        # Daftar pending mengurutkan first_seen_at per OLT dan membaca
        # kolom tampilan ini (migrasi e2130a000015).
        Index("ix_unconfigured_olt_first_seen", "olt_id", "first_seen_at", "id",
              postgresql_include=["pon_port_id", "serial_number", "onu_type",
                                  "last_seen_at"]),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    olt_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("olts.id"), nullable=False)
    # FK-nya gabungan (pon_port_id, olt_id) di __table_args__.
    pon_port_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    serial_number: Mapped[str] = mapped_column(String(50), nullable=False)
    onu_type: Mapped[str | None] = mapped_column(String(50), nullable=True)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
