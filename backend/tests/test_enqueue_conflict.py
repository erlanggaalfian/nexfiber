"""Regresi: konflik enqueue job sinkron is not boleh menjadi 500.

Bug live 2026-12-03 09:50 WIB: klik "Scan ulang" saat job
sync_unconfigured terjadwal sedang antre menjawab 500. Akar: handler
IntegrityError di job_service.enqueue memanggil db.expunge(job) sesudah
db.rollback(), padahal rollback sudah membuang objek pending dari sesi,
sehingga expunge melempar InvalidRequestError dan menelan ConflictError
yang seharusnya 409. Tes pertama mengunci handler itu dengan sesi palsu
yang meniru perilaku rollback SQLAlchemy (objek hilang dari sesi).

Perbaikan kedua: pemicu manual job sinkron berkala (Scan ulang, Sync
pelanggan, Perbarui metrik) idempoten. Job terjadwal yang sedang aktif
dikembalikan id-nya for ditonton UI, not ditolak. Tipe manual lain
tetap konflik.
"""

from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy.exc import IntegrityError, InvalidRequestError

from app.core.exceptions import ConflictError
from app.models.user import User
from app.services import job_service, olt_service


class _PgError(Exception):
    def __init__(self, sqlstate):
        super().__init__(sqlstate)
        self.sqlstate = sqlstate


class _Savepoint:
    """Konteks savepoint palsu: keluar dengan galat membuang objek yang
    ditambah di dalamnya (rollback ke savepoint), galat tetap naik."""

    def __init__(self, session) -> None:
        self._session = session
        self._mark = 0

    async def __aenter__(self):
        self._mark = len(self._session._pending)
        return self

    async def __aexit__(self, exc_type, exc, tb):
        if exc_type is not None:
            del self._session._pending[self._mark:]
        return False


class _RollbackExpungesSession:
    """Sesi palsu: flush gagal unik, rollback membuang objek pending
    (seperti SQLAlchemy), expunge objek yang sudah is not di sesi melempar
    InvalidRequestError."""

    def __init__(self) -> None:
        self._pending: list = []

    def add(self, obj) -> None:
        self._pending.append(obj)

    def begin_nested(self):
        return _Savepoint(self)

    async def flush(self) -> None:
        raise IntegrityError("INSERT INTO jobs", {}, _PgError("23505"))

    async def rollback(self) -> None:
        self._pending.clear()

    async def scalar(self, stmt, *args, **kwargs):
        # Job aktif yang menabrak INSERT: konflik 409 membawanya sebagai
        # active_job_id supaya UI bisa menonton job itu.
        return 555

    def __contains__(self, obj) -> bool:
        return obj in self._pending

    def expunge(self, obj) -> None:
        if obj not in self._pending:
            raise InvalidRequestError("Instance is not present in this Session")
        self._pending.remove(obj)


async def test_enqueue_conflict_after_rollback_raises_conflict_not_500() -> None:
    db = _RollbackExpungesSession()
    with pytest.raises(ConflictError) as excinfo:
        await job_service.enqueue(db, "sync_unconfigured", olt_id=158, created_by=1)
    assert excinfo.value.extra == {"active_job_id": 555}


class _PgSession:
    """Sesi Postgres palsu: mencatat SQL kunci advisory dan menjawab
    cek anti-tumpuk dengan job aktif yang sudah ada."""

    def __init__(self, active_job_id):
        self.bind = MagicMock()
        self.bind.dialect.name = "postgresql"
        self.active_job_id = active_job_id
        self.executed = []
        self._pending = []

    async def execute(self, stmt, params=None):
        self.executed.append((str(stmt), params))
        if "max_onu_per_port" in str(stmt):
            # Kunci OLT state_only jalur kolom (putaran 296):
            # baris keadaan OLT aktif.
            from types import SimpleNamespace

            row = SimpleNamespace(id=31, deleted_at=None,
                                  is_active=True, max_onu_per_port=128)

            class _Result:
                def first(self):
                    return row

            return _Result()
        return MagicMock()

    async def scalar(self, stmt, *args, **kwargs):
        if "olts" in str(stmt):
            return 31
        return self.active_job_id

    def add(self, obj):
        pass

    def begin_nested(self):
        return _Savepoint(self)

    async def flush(self):
        pass


async def test_single_active_enqueue_serializes_check_with_xact_lock() -> None:
    """Cek anti-tumpuk OLT_LEVEL_SINGLE_ACTIVE diserialkan kunci
    advisory level transaksi: dua transaksi bersamaan is not bisa
    sama-sama melihat kosong lalu sama-sama INSERT."""
    db = _PgSession(active_job_id=777)
    with pytest.raises(ConflictError) as excinfo:
        await job_service.enqueue(db, "set_port_config", olt_id=31, created_by=1)
    assert excinfo.value.extra == {"active_job_id": 777}
    # Kunci advisory dibungkus pasangan SET LOCAL lock_timeout (enqueue
    # tidak menggantung di kunci OLT): pernyataan kuncinya yang dipaku.
    locks = [(sql, params) for sql, params in db.executed if "pg_advisory_xact_lock" in sql]
    assert len(locks) == 1
    sql, params = locks[0]
    assert params["key"] == "nexfiber:job-single-active:31:set_port_config"


def _user() -> User:
    return User(id=1, username="uji", full_name="Uji", password_hash="x", role="superadmin")


async def test_manual_sync_trigger_reuses_active_scheduled_job(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(olt_service, "get_olt_for_action", AsyncMock())
    monkeypatch.setattr(
        olt_service.job_service, "enqueue",
        AsyncMock(side_effect=ConflictError("Job sync_unconfigured for this target is still pending/running")),
    )
    monkeypatch.setattr(olt_service.job_repo, "active_id_for_olt", AsyncMock(return_value=4242))
    job_id = await olt_service.enqueue_olt_job(MagicMock(), 158, "sync_unconfigured", _user())
    assert job_id == 4242


async def test_manual_backup_trigger_reuses_active_job(monkeypatch: pytest.MonkeyPatch) -> None:
    # Putaran 328 F328-2: backup manual memakai ulang job
    # aktif seperti sync, bukan menjawab 409 galat.
    monkeypatch.setattr(olt_service, "get_olt_for_action", AsyncMock())
    monkeypatch.setattr(
        olt_service.job_service, "enqueue",
        AsyncMock(side_effect=ConflictError("Job backup_olt_config for this target is still pending/running")),
    )
    monkeypatch.setattr(olt_service.job_repo, "active_id_for_olt", AsyncMock(return_value=4242))
    job_id = await olt_service.enqueue_olt_job(MagicMock(), 158, "backup_olt_config", _user())
    assert job_id == 4242
