"""Pembatalan job manual mencatat alasan.

Toast hasil job (DESIGN §13) dan jejak job menampilkan alasan
pembatalan dari error_message; pembatalan sistem sudah mengisinya
("Dibatalkan: OLT dihapus/dinonaktifkan"), pembatalan manual operator
sebelumnya membiarkannya kosong sehingga toast hanya berbunyi
"dibatalkan" tanpa sebab.
"""

from unittest.mock import AsyncMock, MagicMock

import pytest

from app.core.exceptions import ConflictError
from app.models.job import Job
from app.models.user import User
from app.services import job_service


def _manager() -> User:
    return User(id=1, username="uji", full_name="Uji", password_hash="x", role="superadmin")


async def test_manual_cancel_records_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    job = Job(id=9, job_type="read_onu_status", status="pending", olt_id=158, onu_id=702, created_by=1)
    monkeypatch.setattr(job_service, "get_job", AsyncMock(return_value=job))
    db = MagicMock()
    db.commit = AsyncMock()
    # UPDATE bersyarat status='pending' berhasil (rowcount 1).
    db.execute = AsyncMock(return_value=MagicMock(rowcount=1))
    out = await job_service.cancel_job(db, 9, MagicMock(), viewer=_manager())
    assert out.status == "cancelled"
    assert out.error_message == "Dibatalkan operator"
    assert out.finished_at is not None


async def test_running_job_cannot_be_cancelled(monkeypatch: pytest.MonkeyPatch) -> None:
    job = Job(id=10, job_type="read_onu_status", status="running", olt_id=158, onu_id=702, created_by=1)
    monkeypatch.setattr(job_service, "get_job", AsyncMock(return_value=job))
    with pytest.raises(ConflictError):
        await job_service.cancel_job(MagicMock(), 10, MagicMock(), viewer=_manager())
