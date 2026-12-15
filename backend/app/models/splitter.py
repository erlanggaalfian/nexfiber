from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    String,
    column,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, TolerantEnum
from app.models.mixins import TimestampMixin

SplitterType = TolerantEnum("odc", "odp", name="splitter_type")


class Splitter(TimestampMixin, Base):
    __tablename__ = "splitters"
    # Identitas get_or_create: (code, nama ternormalisasi) unik per OLT.
    # Kode sama dengan label berbeda penuh adalah master terpisah
    # (keputusan pemilik 2026-12-02), jadi unik (olt_id, code) saja
    # menolak master kedua dan menggagalkan sinkron OLT itu tiap
    # siklus. Nama ternormalisasi (huruf kecil, `_` menjadi spasi)
    # menyamakan varian gaya penulisan label yang sama. NULL dianggap
    # berbeda oleh Postgres, jadi splitter tanpa code tidak saling
    # memblokir.
    __table_args__ = (
        Index("uq_splitter_olt_code_name", "olt_id", "code",
              func.lower(func.regexp_replace(column("name"), "[-_[:space:]]+", " ", "g")),
              unique=True),
        # Splitter manual tanpa code: identitasnya (zone, nama
        # ternormalisasi). Indeks di atas tidak menutup code NULL, jadi
        # dua splitter manual bernama sama di zone yang sama bisa dibuat
        # dan jalur sinkron bisa memilih baris yang salah.
        Index("uq_splitter_zone_name_manual", "zone_id",
              func.lower(func.regexp_replace(column("name"), "[-_[:space:]]+", " ", "g")),
              unique=True,
              postgresql_where=text("code IS NULL AND zone_id IS NOT NULL")),
        # Splitter auto-provision tanpa code dan tanpa zone:
        # identitasnya (olt, nama ternormalisasi). Dua indeks di
        # atas tidak menutup ember ini (code NULL dan zone NULL
        # sama-sama lolos), jadi balapan dua sinkron bersamaan
        # membuat master ganda (putaran 290). olt_id NULL adalah
        # ember globalnya sendiri lewat coalesce.
        Index("uq_splitter_nz_name",
              func.coalesce(column("olt_id"), 0),
              func.lower(func.regexp_replace(column("name"), "[-_[:space:]]+", " ", "g")),
              unique=True,
              postgresql_where=text("code IS NULL AND zone_id IS NULL")),
        # Daftar splitter difilter per zone dan hitungan turunan per
        # parent; dua kolom FK ini sebelumnya tanpa indeks.
        Index("ix_splitters_zone", "zone_id"),
        Index("ix_splitters_parent", "parent_id"),
        # Pencarian q ILIKE '%...%' pada nama (migrasi d1820b000002).
        Index("ix_splitters_name_trgm", "name", postgresql_using="gin",
              postgresql_ops={"name": "gin_trgm_ops"}),
        # Pencarian q juga menilai external ID (code) sejak
        # putaran 417, migrasi e2130a000073.
        Index("ix_splitters_code_trgm", "code", postgresql_using="gin",
              postgresql_ops={"code": "gin_trgm_ops"}),
        # capacity adalah turunan ratio di semua penulis (create/
        # update menulis keduanya, auto-provision keduanya NULL,
        # transfer menyalin keduanya): DB menegakkan pasangan itu
        # supaya capacity tidak bisa menyimpang dari ratio yang
        # ditampilkan (putaran 181, migrasi e2130a000033).
        # Bentuk OR berpasangan polos menghasilkan NULL (lolos
        # CHECK) untuk ratio NULL + capacity terisi, jadi cabang
        # berpasangan ditutup IS NOT NULL eksplisit.
        CheckConstraint(
            "(ratio IS NULL AND capacity IS NULL) "
            "OR (ratio IS NOT NULL AND capacity IS NOT NULL AND ("
            "(ratio = '1:2' AND capacity = 2) "
            "OR (ratio = '1:4' AND capacity = 4) "
            "OR (ratio = '1:8' AND capacity = 8) "
            "OR (ratio = '1:16' AND capacity = 16) "
            "OR (ratio = '1:32' AND capacity = 32) "
            "OR (ratio = '1:64' AND capacity = 64)))",
            name="ck_splitters_ratio_capacity"),
        # Koordinat berpasangan di dalam rentang bumi dan rugi
        # sisipan 0..99 dB (putaran 184, migrasi e2130a000035).
        CheckConstraint(
            "(latitude IS NULL) = (longitude IS NULL) AND "
            "(latitude IS NULL OR "
            "(latitude BETWEEN -90 AND 90 AND "
            "longitude BETWEEN -180 AND 180))",
            name="ck_splitters_latlon"),
        CheckConstraint(
            "insertion_loss_db IS NULL OR "
            "insertion_loss_db BETWEEN 0 AND 99",
            name="ck_splitters_insertion_loss_db"),
        # Putaran 244 (sisa B238-5): PON splitter harus milik OLT
        # splitter itu sendiri (FK gabungan pola onus putaran 241);
        # PON tanpa OLT tidak punya pasangan yang bisa dinilai,
        # dan splitter tidak boleh menjadi induk dirinya sendiri.
        ForeignKeyConstraint(
            ["pon_port_id", "olt_id"], ["pon_ports.id", "pon_ports.olt_id"],
            name="fk_splitters_pon_port_olt"),
        CheckConstraint(
            "pon_port_id IS NULL OR olt_id IS NOT NULL",
            name="ck_splitters_pon_requires_olt"),
        CheckConstraint(
            "parent_id IS NULL OR parent_id <> id",
            name="ck_splitters_parent_not_self"),
    )

    parent_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("splitters.id"), nullable=True
    )  # ODC -> ODP chaining
    olt_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("olts.id"), nullable=True)
    pon_port_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    zone_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("zones.id"), nullable=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    code: Mapped[str | None] = mapped_column(String(50), nullable=True)
    type: Mapped[str] = mapped_column(SplitterType, nullable=False)
    ratio: Mapped[str | None] = mapped_column(String(10), nullable=True)  # 1:8, 1:16, 1:32, 1:64
    capacity: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # used_ports DIHAPUS pada migrasi area4-2026-10-28: tidak pernah dibaca/
    # ditulis kode mana pun (grep: hanya definisi model + migrasi awal), dan
    # tidak ada di SplitterOut maupun frontend. Jumlah port terpakai yang
    # benar dihitung dari Onu.splitter_id (lihat master_data_repo._splitter_rows).
    location: Mapped[str | None] = mapped_column(String(255), nullable=True)
    latitude: Mapped[float | None] = mapped_column(Numeric(9, 6), nullable=True)
    longitude: Mapped[float | None] = mapped_column(Numeric(9, 6), nullable=True)
    insertion_loss_db: Mapped[float | None] = mapped_column(Numeric(5, 2), nullable=True)
    notes: Mapped[str | None] = mapped_column(String(500), nullable=True)
