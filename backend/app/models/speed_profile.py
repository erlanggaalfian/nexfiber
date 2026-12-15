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
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, TolerantEnum
from app.core.serial import ascii_lower_sql_text
from app.models.mixins import TimestampMixin

SpeedProfileDirection = TolerantEnum("download", "upload", name="speed_profile_direction")


class SpeedProfile(TimestampMixin, Base):
    """Satu baris = satu arah (Opsi A, TODO Speed Profile pisah Download/Upload):
    sebelumnya satu profile menyimpan download_kbps + upload_kbps sekaligus, sekarang
    tiap arah punya baris + nama + device profile sendiri supaya kombinasi download/upload
    bebas dipasangkan per ONU.
    """

    __tablename__ = "speed_profiles"
    # Identitas get_or_create dari sync: satu device profile per OLT+arah.
    # NULL di device_profile_id dianggap berbeda oleh Postgres, jadi profile
    # yang belum di-push tidak saling memblokir.
    __table_args__ = (
        Index(
            "uq_speed_profile_olt_direction_device", "olt_id", "direction",
            "device_profile_id", unique=True,
        ),
        # Nama tampilan unik per arah: cek aplikasi saja kalah balapan dua
        # create bersamaan. Nama tersimpan sudah clean_profile_name, jadi
        # ekspresi ascii_lower(name) selaras dengan cek duplikat aplikasi.
        # lower() menyatukan K (U+212A) dengan k (putaran 676, migrasi
        # e2130a000085): profil warisan/sinkron "Kantor" bukan "Kantor".
        Index(
            "uq_speed_profile_olt_direction_name", "olt_id", "direction",
            text(ascii_lower_sql_text("name")), unique=True,
            postgresql_where=text("olt_id IS NOT NULL"),
        ),
        Index(
            "uq_speed_profile_global_direction_name", "direction",
            text(ascii_lower_sql_text("name")), unique=True,
            postgresql_where=text("olt_id IS NULL"),
        ),
        # Rentang profil sah 64..10.000.000 kbps di semua penulis
        # (skema dan get_or_create_from_device): ditegakkan DB
        # juga (putaran 184, migrasi e2130a000035).
        CheckConstraint("speed_kbps BETWEEN 64 AND 10000000",
                        name="ck_speed_profiles_speed_kbps"),
        # Pencarian q daftar profil meng-ILIKE nama (putaran
        # 302, migrasi e2130a000064).
        Index("ix_speed_profiles_name_trgm", "name",
              postgresql_using="gin",
              postgresql_ops={"name": "gin_trgm_ops"}),
    )

    name: Mapped[str] = mapped_column(String(100), nullable=False)
    direction: Mapped[str] = mapped_column(SpeedProfileDirection, nullable=False)
    speed_kbps: Mapped[int] = mapped_column(Integer, nullable=False)
    olt_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("olts.id"), nullable=True
    )  # NULL = applies to all OLTs
    vlan_db_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("vlans.id", name="fk_speed_profiles_vlan_db_id"), nullable=True
    )  # dropdown VLAN existing (read-only di halaman Speed Profile, DECISIONS)
    dba_profile_id: Mapped[str | None] = mapped_column(String(50), nullable=True)
    dba_type: Mapped[str | None] = mapped_column(String(10), nullable=True)  # type1-4
    # Nama profile di device (mis. <name>_UP untuk upload, <name>_DN untuk download) — diisi
    # saat push_to_olt. Satu baris = satu arah, jadi cukup satu field (dulu line/srv terpisah).
    # 64 = batas nama profil CLI perangkat (validate_profile_name):
    # nama aplikasi maks 61 + suffix arah 3 karakter harus muat utuh,
    # kalau tidak push profil nama 48-61 gagal commit sesudah profil
    # terbuat di perangkat.
    device_profile_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    tcont_id: Mapped[str | None] = mapped_column(String(50), nullable=True)
    description: Mapped[str | None] = mapped_column(String(255), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
