from datetime import datetime

from sqlalchemy import (
    BigInteger, Boolean, Computed, DateTime, ForeignKey, Identity, Index, String,
)
from sqlalchemy.dialects.postgresql import INET, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base

#: Ekspresi kategori log (putaran 43): cermin SQL persis dari
#: `category_of` di schemas/activity_log.py. Urutan cabang penting:
#: aksi spesifik dulu, lalu semua *.delete, lalu user.login, lalu
#: prefix olt/user (termasuk aksi tanpa titik persis "olt"/"user",
#: sama seperti split(".", 1)[0] di Python), sisanya service.
#: Dipakai kolom generated `category` di bawah dan migrasi
#: e2130a000016 (migrasi membawa salinan bekunya sendiri). LIKE di
#: sini hanya memakai wildcard %; titik adalah literal, dan nilai
#: action berasal dari konstanta kode (tanpa %).
CATEGORY_CASE_SQL = (
    "CASE "
    "WHEN action = 'onu.authorize' THEN 'authorize' "
    "WHEN action = 'onu.reboot' THEN 'reboot' "
    "WHEN action LIKE '%.delete' OR action = 'onu.restore_factory' THEN 'delete' "
    "WHEN action = 'user.login' THEN 'login' "
    "WHEN action = 'olt' OR action LIKE 'olt.%' THEN 'olt' "
    "WHEN action = 'user' OR action LIKE 'user.%' THEN 'user' "
    "ELSE 'service' END"
)


class ActivityLog(Base):
    """raw_command/raw_output mandatory for every write to an OLT (PRD 4.3/4.6). Retention 1 year.

    Partitioned by month on created_at (PRD Database/Infra 3.2 "wajib partisi") — partition
    key must be part of the PK, hence the composite (id, created_at). Partitions are created
    by the Alembic migration + a monthly cron (see docs/db-maintenance.md), not by the ORM.
    """

    __tablename__ = "activity_logs"
    __table_args__ = (
        # Halaman Logs memfilter olt_id/user_id/action + created_at; tanpa index ini
        # query memburuk seiring tabel tumbuh (retensi 1 tahun). Index non-unique di
        # tabel terpartisi diizinkan Postgres dan menyebar ke tiap partisi.
        # Indeks penutup (migrasi e2130a000015): subquery halaman Logs
        # memilih id + created_at + total window dan menyaring scope
        # lewat olt_id/user_id; tanpa id dan kolom scope di indeks,
        # planner membayar heap fetch per baris terfilter.
        Index("ix_activity_logs_olt_created", "olt_id", "created_at", "id",
              postgresql_include=["action", "success"]),
        Index("ix_activity_logs_user_created", "user_id", "created_at", "id",
              postgresql_include=["action", "success"]),
        Index("ix_activity_logs_action_created", "action", "created_at", "id",
              postgresql_include=["success"]),
        # Filter kategori Logs (migrasi e2130a000016): kategori adalah
        # kolom generated dari action, jadi halaman berkategori bisa
        # seek + urut dari indeks ini alih-alih LIKE '%.delete' yang
        # memindai tiap partisi lalu mengurutkan (terukur produksi
        # 2026-12-05: seq scan per partisi + sort). INCLUDE kolom
        # saringan subquery halaman (scope olt/user, success) supaya
        # halaman berkategori index-only.
        Index("ix_activity_logs_category_created", "category", "created_at", "id",
              postgresql_include=["olt_id", "user_id", "success"]),
        # Riwayat per ONU di Detail ONU memfilter onu_id + urut created_at;
        # housekeeping memeriksa rujukan job_id. Tanpa index ini keduanya
        # memindai seluruh partisi seiring tabel tumbuh.
        Index("ix_activity_logs_onu_created", "onu_id", "created_at", "id",
              postgresql_include=["action", "success"]),
        Index("ix_activity_logs_job_id", "job_id"),
        # Log terbaru tanpa filter (dashboard + halaman Logs bawaan)
        # mengurutkan created_at saja; indeks komposit di atas tidak bisa
        # seek untuk urutan global itu. INCLUDE success (putaran
        # 243 E, migrasi e2130a000046): filter Hasil Sukses/Gagal
        # halaman Logs menyaring success pada CTE halaman yang
        # berjalan di indeks ini, dan tanpa kolom itu tiap baris
        # kandidat membayar heap fetch sebelum LIMIT bisa
        # berhenti, terutama filter Gagal yang baris cocoknya
        # jarang sehingga sapuan berjalan jauh. Indeks saudara
        # (olt/user/action/category) sudah membawa success
        # dengan alasan yang sama; indeks ini satu-satunya yang
        # tertinggal.
        Index("ix_activity_logs_created", "created_at", "id",
              postgresql_include=["olt_id", "user_id", "success"]),
        # Pencarian q Logs ILIKE '%...%' pada action/entity_id
        # (migrasi d1820b000002); indeks GIN pada tabel terpartisi
        # menyebar ke tiap partisi.
        Index("ix_activity_logs_action_trgm", "action",
              postgresql_using="gin",
              postgresql_ops={"action": "gin_trgm_ops"}),
        Index("ix_activity_logs_entity_trgm", "entity_id",
              postgresql_using="gin",
              postgresql_ops={"entity_id": "gin_trgm_ops"}),
        {"postgresql_partition_by": "RANGE (created_at)"},
    )

    # Composite PK disables SQLAlchemy's implicit autoincrement, so declare it explicitly.
    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    user_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"), nullable=True)
    job_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("jobs.id"), nullable=True)
    olt_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("olts.id"), nullable=True)
    onu_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("onus.id"), nullable=True)
    action: Mapped[str] = mapped_column(String(100), nullable=False)
    # Kategori filter Logs, dihitung Postgres dari action (generated
    # STORED, migrasi e2130a000016): satu definisi SQL yang tidak bisa
    # menyimpang dari action-nya, menggantikan kondisi LIKE berulang
    # di repo. Python category_of tetap cerminnya untuk baris yang
    # belum ter-flush (tes) dan dikunci tes paritas putaran 43.
    category: Mapped[str] = mapped_column(
        String(20), Computed(CATEGORY_CASE_SQL, persisted=True), nullable=False)
    entity_type: Mapped[str] = mapped_column(String(50), nullable=False)
    entity_id: Mapped[str | None] = mapped_column(String(50), nullable=True)
    before: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    after: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    raw_command: Mapped[str | None] = mapped_column(nullable=True)
    raw_output: Mapped[str | None] = mapped_column(nullable=True)
    success: Mapped[bool] = mapped_column(Boolean, nullable=False)
    ip_address: Mapped[str | None] = mapped_column(INET, nullable=True)
    user_agent: Mapped[str | None] = mapped_column(String(255), nullable=True)
