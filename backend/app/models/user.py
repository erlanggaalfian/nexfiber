from datetime import datetime

from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKey, Index, String, text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, TolerantEnum
from app.core.serial import ascii_lower_sql_text
from app.models.mixins import TimestampMixin

# PRD 4.6 / trade-off #4: fixed 3-value ENUM; access rules live in app/core/rbac.py (PRD 3.7).
UserRole = TolerantEnum("superadmin", "admin", "user", name="user_role")

class User(TimestampMixin, Base):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint("(role = 'user') = (admin_id IS NOT NULL)", name="ck_users_admin_id"),
        # User tidak boleh menjadi Admin induk dirinya sendiri: scope
        # peran user memakai admin_id sebagai owner, jadi admin_id = id
        # mempertahankan akses masa Admin dan menghitung dirinya anak.
        CheckConstraint("admin_id IS NULL OR admin_id <> id",
                        name="ck_users_admin_not_self"),
        # Peran target admin_id (harus admin/superadmin yang belum
        # terhapus) dan larangan menurunkan induk beranak aktif
        # menjadi user ditegakkan trigger trg_users_admin_parent
        # (putaran 244, migrasi e2130a000047): CHECK tidak bisa
        # membaca baris target.
        # Partial unique case-insensitive: username user ter-soft-delete
        # bisa dipakai lagi, dan "Budi" tidak bisa hidup berdampingan
        # dengan "budi".
        Index(
            "uq_users_username_active", text(ascii_lower_sql_text()),
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
        # Email dipertahankan (bukan dihapus): kolom ini memang tidak ditulis
        # API/skema manapun saat ini, tetapi skema awal membuatnya NOT NULL
        # sehingga DB lama bisa berisi email — menghapus kolom adalah kehilangan
        # data yang tidak bisa dikembalikan. Yang diubah hanya constraint-nya:
        # dari unique penuh menjadi partial unique, supaya email akun
        # ter-soft-delete tidak memblokir pemakaian ulang, sama seperti username.
        Index(
            "uq_users_email_active", "email", unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
        # Daftar user Admin difilter admin_id = viewer dan hitungan anak
        # per Admin memakai kolom ini.
        Index(
            "ix_users_admin_active", "admin_id",
            postgresql_where=text("deleted_at IS NULL AND admin_id IS NOT NULL"),
        ),
        # Pencarian q Logs meng-ILIKE username lewat join (migrasi
        # d1820b000002).
        Index(
            "ix_users_username_trgm", "username", postgresql_using="gin",
            postgresql_ops={"username": "gin_trgm_ops"},
            postgresql_where=text("deleted_at IS NULL"),
        ),
        # Jalur q Logs tidak menyaring deleted_at pada subquery
        # username; indeks non-parsial ini melayaninya (e2130a000015).
        Index(
            "ix_users_username_trgm_all", "username", postgresql_using="gin",
            postgresql_ops={"username": "gin_trgm_ops"},
        ),
        # Pencarian q daftar user meng-ILIKE full_name juga
        # (putaran 302, migrasi e2130a000064).
        Index(
            "ix_users_full_name_trgm", "full_name", postgresql_using="gin",
            postgresql_ops={"full_name": "gin_trgm_ops"},
            postgresql_where=text("deleted_at IS NULL"),
        ),
    )

    username: Mapped[str] = mapped_column(String(64), nullable=False)
    email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    full_name: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[str] = mapped_column(UserRole, nullable=False)
    admin_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"), nullable=True)
    must_change_password: Mapped[bool] = mapped_column(default=False, nullable=False)
    is_active: Mapped[bool] = mapped_column(default=True, nullable=False)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
