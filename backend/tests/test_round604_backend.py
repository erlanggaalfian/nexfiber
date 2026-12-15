"""Putaran 604 backend: audit API, header cache stream SSE job.

Frame stream SSE membawa JobOut penuh yang sama dengan
GET /api/jobs/{id} (redact_job per viewer), dan detail job
itu no-store karena error_message bisa memuat gema teks
perangkat. Stream menjawab Cache-Control: no-cache saja:
no-cache mengizinkan cache menyimpan respons asal
direvalidasi, jadi salinan frame job per viewer boleh
tersimpan di cache browser/proxy, tidak konsisten dengan
seluruh endpoint API lain yang no-store. Perbaikan:
stream menjawab no-store, X-Accel-Buffering tetap.
"""

from pathlib import Path

import pytest

from app.core.security import create_sse_token, hash_password
from app.models.user import User
from app.routers import jobs as jobs_router
from app.services import auth_service


def _user():
    return User(id=7, username="t", full_name="t",
                password_hash=hash_password("password-uji-123"),
                role="admin", is_active=True,
                must_change_password=False)


@pytest.mark.asyncio
async def test_stream_jobs_no_store(monkeypatch):
    user = _user()
    token = create_sse_token(user.id, user.role, user.password_hash)

    async def fake_state(db, user_id, jti):
        return user, None, None

    async def fake_consume(db, jti, exp):
        return True

    class _DbCommit:
        async def commit(self):
            return None

    monkeypatch.setattr(auth_service, "user_and_revocation_state", fake_state)
    monkeypatch.setattr(auth_service, "consume_sse_token", fake_consume)
    resp = await jobs_router.stream_jobs(token=token, db=_DbCommit())
    try:
        assert resp.media_type == "text/event-stream"
        assert resp.headers["cache-control"] == "no-store"
        assert resp.headers["x-accel-buffering"] == "no"
    finally:
        await resp.body_iterator.aclose()


def test_tidak_ada_router_api_no_cache():
    # Sapuan sekeluarga: satu-satunya no-cache yang sah adalah
    # index.html frontend di main.py, bukan endpoint API.
    routers = Path(__file__).resolve().parents[1] / "app" / "routers"
    offenders = [p.name for p in sorted(routers.glob("*.py"))
                 if '"no-cache"' in p.read_text(encoding="utf-8")]
    assert offenders == []
