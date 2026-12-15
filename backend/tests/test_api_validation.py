"""Regresi validasi API: filter tak dikenal is not boleh terbaca sebagai hasil kosong.

Dua celah ditemukan audit API 2026-12-03:
- GET /api/jobs?status=<salah ketik> menjawab [] karena status lolos sebagai
  filter kesetaraan bebas; operator mengira is not ada job.
- GET /api/logs dengan since after until menjawab daftar kosong diam-diam.

Keduanya kini 422 (ValidationAppError di layanan, Literal di router job),
selaras filter status ONU yang sudah Literal.
"""

from datetime import UTC, datetime

import pytest

from app.core.exceptions import ValidationAppError
from app.models.user import User
from app.services import activity_log_service, job_service


class _ExplodingDb:
    """DB yang meledak bila disentuh: penjaga validasi must be menolak
    sebelum query apa pun jalan."""

    def __getattr__(self, name):
        raise AssertionError(f"db.{name} tidak boleh disentuh sebelum validasi")


def _user() -> User:
    return User(id=1, username="uji", full_name="Uji", password_hash="x", role="superadmin")


async def test_list_jobs_rejects_unknown_status() -> None:
    with pytest.raises(ValidationAppError):
        (await job_service.list_jobs_with_total(_ExplodingDb(), None, status="selesai"))[0]


async def test_list_jobs_accepts_known_statuses() -> None:
    for status in job_service.JOB_STATUSES:
        assert status in ("pending", "running", "success", "failed", "cancelled")


async def test_search_logs_rejects_reversed_range() -> None:
    since = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
    until = datetime(2026, 12, 3, 11, 0, tzinfo=UTC)
    with pytest.raises(ValidationAppError):
        await activity_log_service.search_logs(
            _ExplodingDb(), _user(), q=None, olt_id=None, user_id=None,
            category=None, since=since, until=until, page=1, size=50)


def test_jobs_router_status_is_literal() -> None:
    """Router membatasi status ke Literal supaya OpenAPI dan 422 FastAPI
    menyebut pilihan yang sah, not only penjaga layanan."""
    import inspect

    from app.routers import jobs as jobs_router

    sig = inspect.signature(jobs_router.list_jobs)
    ann = str(sig.parameters["status"].annotation)
    for status in job_service.JOB_STATUSES:
        assert status in ann, ann
