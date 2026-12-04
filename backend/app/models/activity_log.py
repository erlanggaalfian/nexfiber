from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, Identity, Index, String
from sqlalchemy.dialects.postgresql import INET, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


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
        # Riwayat per ONU di Detail ONU memfilter onu_id + urut created_at;
        # housekeeping memeriksa rujukan job_id. Tanpa index ini keduanya
        # memindai seluruh partisi seiring tabel tumbuh.
        Index("ix_activity_logs_onu_created", "onu_id", "created_at", "id",
              postgresql_include=["action", "success"]),
        Index("ix_activity_logs_job_id", "job_id"),
        # Log terbaru tanpa filter (dashboard + halaman Logs bawaan)
        # mengurutkan created_at saja; indeks komposit di atas tidak bisa
        # seek untuk urutan global itu.
        Index("ix_activity_logs_created", "created_at", "id",
              postgresql_include=["olt_id", "user_id"]),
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
    entity_type: Mapped[str] = mapped_column(String(50), nullable=False)
    entity_id: Mapped[str | None] = mapped_column(String(50), nullable=True)
    before: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    after: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    raw_command: Mapped[str | None] = mapped_column(nullable=True)
    raw_output: Mapped[str | None] = mapped_column(nullable=True)
    success: Mapped[bool] = mapped_column(Boolean, nullable=False)
    ip_address: Mapped[str | None] = mapped_column(INET, nullable=True)
    user_agent: Mapped[str | None] = mapped_column(String(255), nullable=True)
