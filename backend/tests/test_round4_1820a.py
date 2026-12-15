"""Tes paket A security dan autentikasi, jalan 2026-12-03 18:20 WIB.

Mencakup temuan K1 (path traversal SPA), T1 (token SSE sebagai token
akses), T5 (stream selamat dari logout), T6 (ganti password sama),
T7 (integer di luar bigint), T9 (/setup after soft-delete), S19
(fungsi query-token mati), S7 (batas body), S20 (batas daftar), dan
S6 (cli_username termasker). Tes DB only lewat conftest (DB _test)
dan dilewati jujur bila Postgres is not terjangkau.
"""

import time
import uuid
from datetime import UTC, datetime

import jwt
import pytest
from fastapi import APIRouter, HTTPException
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.exc import DataError

import app.main as main_module
from app.core import deps
from app.core.config import settings
from app.core.db import SessionLocal, engine, get_db
from app.core.deps import _user_from_token, get_current_user
from app.core.exceptions import UnauthorizedError, ValidationAppError
from app.core.security import (
    create_access_token,
    create_sse_token,
    decode_access_token,
    hash_password,
    verify_password,
)
from app.main import app
from app.models.setting import Setting
from app.models.user import User
from app.schemas.graph_data import GraphDeleteRequest
from app.schemas.olt import OltOut, OltUpdate
from app.schemas.onu import BulkActionBody
from app.schemas.user import OltAccessIds
from app.services import auth_service

HUGE_ID = 99999999999999999999999


# ---------------------------------------------------------------- utilitas

class FakeDb:
    """DB tiruan minimal: get mengembalikan user/setting sesuai model."""

    def __init__(self, user=None):
        self._user = user
        self.settings: dict[str, Setting] = {}
        self.added: list = []

    async def get(self, model, key):
        if model is Setting:
            return self.settings.get(key)
        return self._user

    async def scalar(self, stmt):
        return self.settings.get(auth_service.REVOKED_BEFORE_KEY)

    async def execute(self, stmt):
        # Pembacaan revokasi mengekstrak skalar di SQL
        # (value -> jti, value -> user_id, putaran 459):
        # token_revocation_state menjawab pasangan skalar lewat
        # one(), user_and_revocation_state menjawab
        # (User, exp, epoch) lewat one_or_none(). Kunci ekstraksi
        # dibaca dari bind param statement, dijawab dari isi dict
        # settings yang sama.
        rows = [(s.key, s.value) for s in self.settings.values()]
        user = self._user
        revoked = self.settings.get(auth_service.REVOKED_TOKENS_KEY)
        epoch = self.settings.get(auth_service.REVOKED_BEFORE_KEY)
        params = list(stmt.compile().params.values())

        def _scalar(setting):
            if setting is None or not isinstance(setting.value, dict):
                return None
            for param in params:
                if isinstance(param, str) and param in setting.value:
                    return setting.value[param]
            return None

        pair = (_scalar(revoked), _scalar(epoch))
        auth_row = None if user is None else (user, *pair)

        class _Result:
            def all(self):
                return rows

            def one(self):
                return pair

            def one_or_none(self):
                return auth_row

        return _Result()

    def add(self, obj):
        self.added.append(obj)
        if isinstance(obj, Setting):
            self.settings[obj.key] = obj

    async def flush(self):
        pass

    async def commit(self):
        pass

    async def rollback(self):
        pass


def _user(role="admin", password_hash="hash-lama", **kw):
    return User(id=7, username="u1820", full_name="U", password_hash=password_hash,
                role=role, admin_id=None, is_active=True, **kw)


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


@pytest.fixture
async def client():
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        yield c


async def _asgi(method: str, path: str, body_chunks: list[bytes] | None = None,
                headers: list[tuple[bytes, bytes]] | None = None):
    """Panggil ASGI mentah supaya path traversal dan body chunked tidak
    dinormalisasi klien HTTP."""
    # Query string dipisah dari path: Starlette mencocokkan rute dari
    # "path" saja, jadi "?token=..." yang tertinggal di path membuat
    # rute /api/stream/jobs tidak cocok dan jatuh ke 404.
    raw_path, _, query = path.partition("?")
    scope = {"type": "http", "http_version": "1.1", "method": method,
             "scheme": "http", "path": raw_path, "raw_path": raw_path.encode(),
             "query_string": query.encode(), "root_path": "",
             "headers": headers or [],
             "client": ("t", 1), "server": ("t", 80)}
    chunks = list(body_chunks or [b""])
    sent: list[dict] = []

    async def receive():
        if chunks:
            chunk = chunks.pop(0)
            return {"type": "http.request", "body": chunk,
                    "more_body": bool(chunks)}
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        sent.append(message)

    await app(scope, receive, send)
    status = next(m["status"] for m in sent if m["type"] == "http.response.start")
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    return status, body


# ---------------------------------------------------------------- K1

def _spa_route_exists() -> bool:
    return any(getattr(r, "path", None) == "/{full_path:path}" for r in app.routes)


async def test_k1_traversal_serves_index_not_files(tmp_path, monkeypatch):
    if not _spa_route_exists():
        pytest.skip("frontend/dist is not ada saat import, rute SPA is not terdaftar")
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("SPA-INDEX-1820")
    (dist / "icon.svg").write_text("<svg>sah</svg>")
    secret = tmp_path / "secret.txt"
    secret.write_text("RAHASIA-1820")
    (dist / "link.txt").symlink_to(secret)
    monkeypatch.setattr(main_module, "FRONTEND_DIST", dist)

    for path in ("/../../backend/app/main.py", "/../../../../etc/hostname",
                 "/../secret.txt", "/%2e%2e/secret.txt", "/link.txt"):
        status, body = await _asgi("GET", path)
        assert status == 200, path
        assert b"SPA-INDEX-1820" in body, path
        assert b"RAHASIA-1820" not in body, path
        assert b"FastAPI" not in body, path

    status, body = await _asgi("GET", "/icon.svg")
    assert status == 200
    assert b"sah" in body


# ---------------------------------------------------------------- T1

def test_t1_sse_token_rejected_as_access_token():
    sse = create_sse_token(7, "admin", "hash-lama")
    with pytest.raises(ValueError):
        decode_access_token(sse)


async def test_t1_sse_token_bearer_is_401_and_access_token_ok():
    user = _user(password_hash=hash_password("password-uji-123"))
    sse = create_sse_token(user.id, user.role, user.password_hash)
    with pytest.raises(HTTPException) as exc:
        await _user_from_token(FakeDb(user), sse)
    assert exc.value.status_code == 401

    access = create_access_token(user.id, user.role, user.password_hash)
    assert decode_access_token(access)["typ"] == "access"
    assert (await _user_from_token(FakeDb(user), access)).id == user.id


def test_t1_legacy_token_without_typ_still_accepted():
    # Keputusan kompatibilitas: token lama tanpa typ tetap diterima sampai
    # kedaluwarsa; hanya typ yang ADA dan bukan "access" yang ditolak.
    legacy = jwt.encode(
        {"sub": "7", "role": "admin",
         "exp": datetime.now(UTC).timestamp() + 600},
        settings.jwt_secret_key, algorithm=settings.jwt_algorithm)
    assert decode_access_token(legacy)["sub"] == "7"


# ---------------------------------------------------------------- T5

def test_t5_epoch_logic():
    payload = {"iat": 1000.0}
    assert auth_service.token_revoked_by_epoch(payload, None) is False
    assert auth_service.token_revoked_by_epoch(payload, 1000.5) is True
    assert auth_service.token_revoked_by_epoch(payload, 999.5) is False
    # Token tanpa iat tidak bisa membuktikan terbit sesudah logout.
    assert auth_service.token_revoked_by_epoch({}, 1000.5) is True
    assert auth_service.token_revoked_by_epoch({}, None) is False


async def test_t5_epoch_recorded_and_deps_rejects_old_token():
    user = _user(password_hash=hash_password("password-uji-123"))
    db = FakeDb(user)
    old_access = create_access_token(user.id, user.role, user.password_hash)
    sse = create_sse_token(user.id, user.role, user.password_hash)
    assert "iat" in decode_access_token(old_access)

    await auth_service.record_revocation_epoch(db, user.id)
    epoch = await auth_service.revocation_epoch(db, user.id)
    assert epoch is not None and epoch > time.time() - 60

    with pytest.raises(HTTPException) as exc:
        await _user_from_token(db, old_access)
    assert exc.value.status_code == 401

    from app.core.security import decode_sse_token
    assert auth_service.token_revoked_by_epoch(decode_sse_token(sse), epoch)

    fresh = create_access_token(user.id, user.role, user.password_hash)
    assert (await _user_from_token(db, fresh)).id == user.id


async def test_t5_stream_revalidation_and_gate_reject_after_logout():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    from app.services.job_service import _revalidate_stream_token

    tag = uuid.uuid4().hex[:8]
    user = User(username=f"t1820_{tag}", full_name="t",
                password_hash=hash_password("password-uji-123"), role="admin")
    async with SessionLocal() as db:
        db.add(user)
        await db.commit()
        await db.refresh(user)
        user_id, pw_hash = user.id, user.password_hash
    try:
        sse = create_sse_token(user_id, "admin", pw_hash)
        async with SessionLocal() as db:
            await auth_service.record_revocation_epoch(db, user_id)
            await db.commit()

        fresh, _scope = await _revalidate_stream_token(sse)
        assert fresh is None

        status, _body = await _asgi("GET", f"/api/stream/jobs?token={sse}")
        assert status == 401
    finally:
        async with SessionLocal() as db:
            row = await db.get(User, user_id)
            if row is not None:
                await db.delete(row)
            await db.commit()


# ---------------------------------------------------------------- T6

async def test_t6_same_password_rejected_flag_stays():
    auth_service._fails.clear()
    user = _user(password_hash=hash_password("sementara-12345"),
                 must_change_password=True)
    db = FakeDb(user)
    with pytest.raises(ValidationAppError) as exc:
        await auth_service.change_password(
            db, user, "sementara-12345", "sementara-12345", ip="10.0.0.9")
    assert exc.value.status_code == 422
    assert user.must_change_password is True

    await auth_service.change_password(
        db, user, "sementara-12345", "baru-beda-67890", ip="10.0.0.9")
    assert user.must_change_password is False
    assert verify_password("baru-beda-67890", user.password_hash)


async def test_t6_wrong_old_password_counts_toward_lockout():
    auth_service._fails.clear()
    user = _user(password_hash=hash_password("benar-1234567"))
    db = FakeDb(user)
    for _ in range(auth_service.MAX_FAILS):
        # Putaran 247: password lama salah = 401; hitungan
        # lockout-nya tidak berubah.
        with pytest.raises(UnauthorizedError):
            await auth_service.change_password(
                db, user, "salah-total", "baru-beda-67890", ip="10.0.0.10")
    with pytest.raises(auth_service.TooManyAttempts) as exc:
        await auth_service.change_password(
            db, user, "benar-1234567", "baru-beda-67890", ip="10.0.0.10")
    assert exc.value.status_code == 429
    auth_service._fails.clear()


# ---------------------------------------------------------------- T7

def test_t7_schema_bounds_reject_huge_ids():
    with pytest.raises(ValidationError):
        GraphDeleteRequest(kinds=["traffic"], date_from="2026-12-01",
                           date_to="2026-12-02", olt_id=10**30)
    with pytest.raises(ValidationError):
        OltAccessIds(olt_ids=[10**30])
    with pytest.raises(ValidationError):
        OltAccessIds(olt_ids=[0])
    assert GraphDeleteRequest(kinds=["traffic"], date_from="2026-12-01",
                              date_to="2026-12-02",
                              olt_id=9223372036854775807).olt_id == 9223372036854775807


class _FakeOrig(Exception):
    sqlstate = "22003"


_probe = APIRouter()


@_probe.get("/__test1820__/data-error")
async def _data_error():
    raise DataError("SELECT", {}, _FakeOrig("numeric_value_out_of_range"))


app.router.routes[0:0] = _probe.routes


async def test_t7_data_error_22003_is_422(client):
    response = await client.get("/__test1820__/data-error")
    assert response.status_code == 422
    assert response.json()["detail"] == "Value is outside the valid range"


@pytest.fixture
def overridden_client():
    user = _user(role="superadmin")

    async def fake_db():
        yield FakeDb(user)

    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_db] = fake_db
    yield user
    app.dependency_overrides.pop(get_current_user, None)
    app.dependency_overrides.pop(get_db, None)


async def test_t7_huge_path_ids_never_500(client, overridden_client):
    for path in (f"/api/olts/{HUGE_ID}", f"/api/jobs/{HUGE_ID}",
                 f"/api/users/{HUGE_ID}", f"/api/olts/{HUGE_ID}/detail"):
        response = await client.get(path)
        assert response.status_code in (404, 422), (path, response.status_code)
    # Id sah yang tidak ada tetap 404 jujur.
    assert (await client.get("/api/olts/424242")).status_code == 404


async def test_t7_huge_query_ids_are_422(client, overridden_client):
    assert (await client.get(f"/api/onus?pon_port_id={HUGE_ID}")).status_code == 422
    assert (await client.get(f"/api/onus?olt_id={HUGE_ID}")).status_code == 422
    assert (await client.get(f"/api/jobs?olt_id={HUGE_ID}")).status_code == 422


# ---------------------------------------------------------------- T9

async def test_t9_needs_setup_counts_soft_deleted():
    captured = {}

    class CaptureDb:
        async def scalar(self, stmt):
            captured["stmt"] = stmt
            return 1  # satu baris pengguna (ter-soft-delete) tetap terhitung

    assert await auth_service.needs_setup(CaptureDb()) is False
    assert "deleted_at" not in str(captured["stmt"])


async def test_t9_setup_closed_when_only_soft_deleted_user(client):
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    user = User(username=f"t1820sd_{tag}", full_name="t", password_hash="x",
                role="admin", is_active=False, deleted_at=datetime.now(UTC))
    async with SessionLocal() as db:
        db.add(user)
        await db.commit()
        await db.refresh(user)
        user_id = user.id
    try:
        async with SessionLocal() as db:
            assert await auth_service.needs_setup(db) is False
        assert (await client.get("/api/auth/setup")).json() == {"needed": False}
        response = await client.post("/api/auth/setup", json={
            "username": f"baru{tag}", "full_name": "Baru",
            "password": "password-baru-123",
            "password_confirm": "password-baru-123"})
        assert response.status_code == 404
    finally:
        async with SessionLocal() as db:
            row = await db.get(User, user_id)
            if row is not None:
                await db.delete(row)
            await db.commit()


# ---------------------------------------------------------------- S19

def test_s19_query_token_helper_removed():
    assert not hasattr(deps, "get_user_from_query_token")


# ---------------------------------------------------------------- S7

async def test_s7_oversized_body_is_413(client):
    response = await client.post(
        "/api/auth/login", content=b"x" * (5 * 1024 * 1024),
        headers={"content-type": "application/json"})
    assert response.status_code == 413
    assert response.json() == {"detail": "Request body too large"}


async def test_s7_chunked_oversized_body_is_413():
    chunks = [b"x" * (1024 * 1024)] * 3  # tanpa Content-Length, total 3 MB
    status, body = await _asgi("POST", "/api/auth/login", body_chunks=chunks,
                               headers=[(b"content-type", b"application/json")])
    assert status == 413
    assert b"Request body too large" in body


async def test_s7_normal_body_passes_middleware(client):
    response = await client.post("/api/auth/login", json={
        "username": "tidak-ada-1820", "password": "salah-123456"})
    assert response.status_code != 413


# ---------------------------------------------------------------- S20

def test_s20_list_limits():
    with pytest.raises(ValidationError):
        OltAccessIds(olt_ids=list(range(1, 202)))
    assert len(OltAccessIds(olt_ids=list(range(1, 201))).olt_ids) == 200
    # Batas per item 50 sejak putaran 169 (sejajar SerialPath dan
    # kolom String(50)); batas 32 lama menolak serial sah 33-50.
    with pytest.raises(ValidationError):
        BulkActionBody(serials=["X" * 51], action="reboot_onu")
    assert BulkActionBody(serials=["X" * 50], action="reboot_onu").serials == ["X" * 50]


async def test_s20_repeated_olt_id_over_200_is_422(client, overridden_client):
    query = "&".join(f"olt_id={i}" for i in range(1, 202))
    assert (await client.get(f"/api/onus?{query}")).status_code == 422


# ---------------------------------------------------------------- S6

class _OltStub:
    id = 3
    name = "OLT-Uji"
    host = "192.0.2.10"
    vendor = "zte"
    model = "C320"
    firmware_version = None
    cli_protocol = "ssh"
    cli_port = 22
    cli_username = "adminrahasia1820"
    snmp_port = 161
    pon_port_count = 16
    max_onu_per_port = 128
    location = None
    status = "online"
    last_sync_at = None
    last_error = None
    is_active = True
    owner_id = 7


def test_s6_olt_out_masks_cli_username():
    out = OltOut.model_validate(_OltStub())
    assert out.cli_username == "********"
    assert "adminrahasia1820" not in out.model_dump_json()


async def test_s6_masked_username_does_not_overwrite_stored():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    from app.models.olt import Olt
    from app.services import olt_service

    tag = uuid.uuid4().hex[:8]
    async with SessionLocal() as db:
        owner = User(username=f"t1820o_{tag}", full_name="t",
                     password_hash="x", role="superadmin")
        db.add(owner)
        await db.flush()
        olt = Olt(name=f"t1820_{tag}", host="192.0.2.20", vendor="zte",
                  model="C320", cli_username="asli1820",
                  cli_password_enc=b"x", snmp_community_enc=b"x",
                  owner_id=owner.id, pon_port_count=16,
                  cli_port=23000 + int(tag, 16) % 5000)
        db.add(olt)
        await db.commit()
        await db.refresh(olt)
        olt_id, owner_id = olt.id, owner.id
    try:
        async with SessionLocal() as db:
            owner = await db.get(User, owner_id)
            updated = await olt_service.update_olt(
                db, olt_id, OltUpdate(cli_username="********"), owner)
            assert updated.cli_username == "asli1820"
            renamed = await olt_service.update_olt(
                db, olt_id, OltUpdate(cli_username="baru1820"), owner)
            assert renamed.cli_username == "baru1820"
    finally:
        async with SessionLocal() as db:
            # update_olt dengan perubahan kredensial mengantre ulang rantai
            # onboarding (job + Setting + log merujuk OLT): bersihkan dulu
            # sebelum OLT dihapus, atau FK jobs_olt_id_fkey menolak.
            from sqlalchemy import delete as _delete

            from app.models.activity_log import ActivityLog
            from app.models.job import Job
            from app.models.olt import PonPort
            from app.services.olt_onboarding import KEY_PREFIX

            await db.execute(_delete(ActivityLog).where(
                ActivityLog.olt_id == olt_id))
            await db.execute(_delete(Job).where(Job.olt_id == olt_id))
            await db.execute(_delete(Setting).where(
                Setting.key == f"{KEY_PREFIX}{olt_id}"))
            await db.execute(_delete(PonPort).where(PonPort.olt_id == olt_id))
            olt = await db.get(Olt, olt_id)
            if olt is not None:
                await db.delete(olt)
            owner = await db.get(User, owner_id)
            if owner is not None:
                await db.delete(owner)
            await db.commit()

