"""Putaran 600 A/B: audit API/otorisasi, penegakan
must_change_password di stream SSE job.

Semua endpoint terautentikasi menjawab 403 untuk sesi
must_change_password (deps.get_current_user), dan jalur sesi
opsional download skrip VPN sudah menegakkannya sejak putaran
97. Stream SSE job adalah satu-satunya jalur data terautentikasi
yang menilai tokennya sendiri, dan tiga situsnya melewatkan
flag itu:

- gerbang buka koneksi (routers/jobs.stream_jobs): token SSE
  yang diterbitkan sebelum flag menyala (mis. PATCH user
  menyalakan must_change_password tanpa mengganti password,
  jadi klaim ph tetap cocok) tetap membuka stream;
- validasi ulang berkala token (_revalidate_stream_token):
  stream yang sudah berjalan tidak pernah berhenti sesudah
  flag menyala, frame job terus mengalir tanpa batas;
- fallback tanpa token (_stream_viewer + loop stream):
  kolomnya bahkan tidak dimuat, jadi tidak bisa dinilai.

Perbaikan menilai flag di ketiga situs, pola yang sama dengan
user nonaktif/terhapus: gerbang menjawab 403 pesan yang sama
dengan deps sebelum jti dibakar, validasi ulang menghentikan
stream.
"""

from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy.dialects import postgresql

from app.core.security import create_sse_token, hash_password
from app.models.user import User
from app.routers import jobs as jobs_router
from app.services import auth_service, job_service


def _user(must_change=True):
    return User(id=7, username="t", full_name="t",
                password_hash=hash_password("password-uji-123"),
                role="admin", is_active=True,
                must_change_password=must_change)


class _Db:
    """Db penangkap statement untuk user_and_revocation_state."""

    def __init__(self, user):
        self.statements = []
        self._user = user

    async def execute(self, stmt):
        self.statements.append(stmt)
        row = (self._user, None, None)

        class _R:
            def one_or_none(self):
                return row

        return _R()


def _patch_session(monkeypatch, db):
    class _Session:
        async def __aenter__(self):
            return db

        async def __aexit__(self, *_a):
            return False

    monkeypatch.setattr(job_service, "SessionLocal", lambda: _Session())


# --- gerbang buka koneksi ----------------------------------------------------


@pytest.mark.asyncio
async def test_stream_jobs_menolak_must_change_tanpa_membakar_jti(monkeypatch):
    user = _user()
    token = create_sse_token(user.id, user.role, user.password_hash)
    consumed = []

    async def fake_state(db, user_id, jti):
        return user, None, None

    async def fake_consume(db, jti, exp):
        consumed.append(jti)
        return True

    monkeypatch.setattr(auth_service, "user_and_revocation_state", fake_state)
    monkeypatch.setattr(auth_service, "consume_sse_token", fake_consume)
    with pytest.raises(HTTPException) as exc:
        await jobs_router.stream_jobs(token=token, db=object())
    assert exc.value.status_code == 403
    # Penolakan sebelum consume: jti tidak ikut terbakar, pola
    # penolakan epoch di gerbang yang sama.
    assert consumed == []


@pytest.mark.asyncio
async def test_stream_jobs_tanpa_flag_tetap_terbuka(monkeypatch):
    user = _user(must_change=False)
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
    assert resp.media_type == "text/event-stream"
    await resp.body_iterator.aclose()


# --- validasi ulang berkala ---------------------------------------------------


@pytest.mark.asyncio
async def test_validasi_ulang_stream_berhenti_saat_must_change(monkeypatch):
    user = _user()
    token = create_sse_token(user.id, user.role, user.password_hash)
    _patch_session(monkeypatch, _Db(user))
    fresh, scope = await job_service._revalidate_stream_token(token)
    assert fresh is None and scope is None


@pytest.mark.asyncio
async def test_validasi_ulang_stream_tanpa_flag_tetap_jalan(monkeypatch):
    user = _user(must_change=False)
    token = create_sse_token(user.id, user.role, user.password_hash)
    _patch_session(monkeypatch, _Db(user))
    fresh, scope = await job_service._revalidate_stream_token(token)
    assert fresh is user and scope is not None


# --- fallback tanpa token -----------------------------------------------------


@pytest.mark.asyncio
async def test_stream_viewer_memuat_kolom_must_change(monkeypatch):
    user = SimpleNamespace(id=7, role="admin", admin_id=None,
                           is_active=True, deleted_at=None,
                           must_change_password=True)

    class _CaptureDb:
        def __init__(self):
            self.statements = []

        async def scalar(self, stmt):
            self.statements.append(stmt)
            return user

    db = _CaptureDb()
    _patch_session(monkeypatch, db)
    assert await job_service._stream_viewer(7) is user
    sql = str(db.statements[0].compile(
        dialect=postgresql.dialect(),
        compile_kwargs={"literal_binds": True}))
    assert "users.must_change_password" in sql
    assert "password_hash" not in sql


@pytest.mark.asyncio
async def test_stream_fallback_berhenti_saat_must_change(monkeypatch):
    viewer = SimpleNamespace(id=7, role="admin", admin_id=None,
                             is_active=True, deleted_at=None,
                             must_change_password=False)
    fresh = SimpleNamespace(id=7, role="admin", admin_id=None,
                            is_active=True, deleted_at=None,
                            must_change_password=True)

    async def fake_viewer(user_id):
        return fresh

    async def fake_keys(cutoff, scope):
        return []

    monkeypatch.setattr(job_service, "_stream_viewer", fake_viewer)
    monkeypatch.setattr(job_service, "_changed_keys", fake_keys)
    monkeypatch.setattr(job_service, "STREAM_INTERVAL_S", 0)
    frames = []
    async for frame in job_service.stream_job_events(
            None, viewer=viewer, token=None):
        frames.append(frame)
        if len(frames) > 70:
            # Sebelum perbaikan stream mengalir tanpa batas:
            # berhenti mengumpulkan supaya tes gagal, bukan
            # menggantung.
            break
    # Stream berhenti pada validasi ulang tick ke-61: hanya ping
    # tick 1..60, tidak mengalir tanpa batas.
    assert frames == [": ping\n\n"] * 60
