"""Putaran 25 (2026-12-04 18:40): audit A API + B lapisan data.

Dikunci di sini: kontrak push-profile TR-069 (vlan_mode tiba lewat
HTTP, profile_id wajib eksplisit, mode management tanpa mgmt_vlan
ditolak 422 saat enqueue), profil default kedua is not lagi 409,
cabut semua port uplink VLAN sah di skema, tulis global TR-069/VPN
only Superadmin, download sertifikat VPN only for tunnel hidup,
dan pembuatan tunnel yang gagal di tengah membersihkan efek
eksternalnya.
"""

import uuid
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import delete, select, text

from app.core.db import SessionLocal, engine
from app.core.exceptions import NotFoundError, ValidationAppError
from app.models.tr069 import Tr069Profile
from app.models.user import User
from app.models.vpn import VpnTunnel
from app.routers import tr069 as tr069_router
from app.routers import vpn as vpn_router
from app.schemas.tr069 import Tr069ActionBody
from app.schemas.vlan import VlanPorts
from app.services import genieacs_service as acs
from app.services import tr069_service as tr069
from app.services import vpn_service as vpn


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


# --- Kontrak push-profile -------------------------------------------------

def test_action_body_menerima_vlan_mode():
    body = Tr069ActionBody(profile_id=1, vlan_mode="internet")
    assert body.vlan_mode == "internet"
    assert "profile_id" in body.model_fields_set
    with pytest.raises(ValidationError):
        Tr069ActionBody(profile_id=1, vlan_mode="acak")


async def test_push_profile_tanpa_profile_id_ditolak():
    user = SimpleNamespace(id=1, role="superadmin")
    with pytest.raises(ValidationAppError):
        await tr069_router.onu_tr069_action(
            7, "push-profile", Tr069ActionBody(), db=None, user=user)


async def test_push_profile_null_eksplisit_lolos(monkeypatch):
    async def fake_enqueue(db, onu_id, kind, payload, user):
        assert payload["profile_id"] is None
        assert payload["vlan_mode"] == "internet"
        return 42

    monkeypatch.setattr(tr069_router.svc, "enqueue_action", fake_enqueue)
    user = SimpleNamespace(id=1, role="superadmin")
    out = await tr069_router.onu_tr069_action(
        7, "push-profile",
        Tr069ActionBody(profile_id=None, vlan_mode="internet"),
        db=None, user=user)
    assert out.job_id == 42


class _ProfileDb:
    def __init__(self, profile):
        self._profile = profile

    async def get(self, model, pk):
        return self._profile

    async def execute(self, _stmt):
        # Gerbang profil bacaan kolom (putaran 594).
        p = self._profile
        row = SimpleNamespace(
            is_active=p.is_active,
            username=getattr(p, "username", None),
            has_password=getattr(p, "password_enc", None) is not None,
            name=getattr(p, "name", None), vlan_mode=p.vlan_mode,
            mgmt_vlan=p.mgmt_vlan) if p is not None else None
        return SimpleNamespace(first=lambda: row)

    async def scalar(self, stmt):
        # Probe keberadaan VLAN utama (putaran 594).
        params = stmt.compile().params
        return next((v for v in params.values()
                     if isinstance(v, int)
                     and not isinstance(v, bool)), None)

    async def commit(self):
        pass


async def test_push_management_tanpa_mgmt_vlan_ditolak_422(monkeypatch):
    # vlan_id master terisi: override internet putaran 169 butuh
    # VLAN utama ONU (jalur inform host 1).
    onu = SimpleNamespace(id=7, olt_id=3, config_method="omci",
                          service_vlan_ids=None, vlan_id=9)

    async def fake_scoped(db, onu_id, user):
        return onu

    monkeypatch.setattr(tr069, "_scoped_onu", fake_scoped)
    profile = SimpleNamespace(id=5, is_active=True, vlan_mode="management",
                              mgmt_vlan=None)
    user = SimpleNamespace(id=1, role="superadmin")
    with pytest.raises(ValidationAppError):
        await tr069.enqueue_action(
            _ProfileDb(profile), 7, "push-profile",
            {"profile_id": 5, "vlan_mode": None}, user)
    # Override internet pada profil yang sama sah (tidak butuh mgmt_vlan).
    enqueued = {}

    async def fake_enqueue(db, kind, **kw):
        enqueued.update(kw)
        return SimpleNamespace(id=11)

    monkeypatch.setattr(tr069, "enqueue", fake_enqueue)
    job_id = await tr069.enqueue_action(
        _ProfileDb(profile), 7, "push-profile",
        {"profile_id": 5, "vlan_mode": "internet"}, user)
    assert job_id == 11
    assert enqueued["payload"]["vlan_mode"] == "internet"


# --- Profil default ---------------------------------------------------------

async def test_profil_default_kedua_menggantikan_yang_lama():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    async with SessionLocal() as db:
        user = User(username=f"r25_{tag}", full_name=tag, password_hash="x",
                    role="superadmin")
        db.add(user)
        await db.flush()
        user_id = user.id
        await db.commit()
    created = []
    try:
        async with SessionLocal() as db:
            u = await db.get(User, user_id)
            first = await tr069.create_profile(db, {
                "name": f"r25-a-{tag}", "acs_url": "http://acs.test:7547",
                "is_default": True, "vlan_mode": "internet"}, u)
            created.append(first["id"])
        async with SessionLocal() as db:
            u = await db.get(User, user_id)
            second = await tr069.create_profile(db, {
                "name": f"r25-b-{tag}", "acs_url": "http://acs.test:7547",
                "is_default": True, "vlan_mode": "internet"}, u)
            created.append(second["id"])
        assert second["is_default"] is True
        async with SessionLocal() as db:
            old = await db.get(Tr069Profile, first["id"])
            assert old.is_default is False
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(Tr069Profile).where(
                Tr069Profile.id.in_(created)))
            from app.models.activity_log import ActivityLog
            await db.execute(delete(ActivityLog).where(
                ActivityLog.user_id == user_id))
            await db.execute(delete(User).where(User.id == user_id))
            await db.commit()


# --- VLAN ports -------------------------------------------------------------

def test_vlan_ports_kosong_sah_untuk_cabut_semua():
    assert VlanPorts(ports={}).ports == {}


# --- Gerbang Superadmin tulis global ----------------------------------------

def _checker_for(router, path: str, method: str):
    for route in router.routes:
        if getattr(route, "path", None) == path and method in route.methods:
            for dep in route.dependant.dependencies:
                # Pemeriksa peran adalah dependensi yang punya
                # sub-dependensi get_current_user.
                if dep.dependencies:
                    return dep.call
    raise AssertionError(f"route {method} {path} not found")


@pytest.mark.parametrize("router,path,method", [
    (tr069_router.router, "/api/settings/tr069/settings", "PUT"),
    (tr069_router.router, "/api/settings/tr069/profiles", "POST"),
    (tr069_router.router, "/api/settings/tr069/profiles/{profile_id}", "PATCH"),
    (tr069_router.router, "/api/settings/tr069/profiles/{profile_id}", "DELETE"),
    (vpn_router.router, "/api/settings/vpn-tunnels", "POST"),
    (vpn_router.router, "/api/settings/vpn-tunnels/{tunnel_id}", "PATCH"),
    (vpn_router.router, "/api/settings/vpn-tunnels/{tunnel_id}", "DELETE"),
    (vpn_router.router, "/api/settings/vpn-tunnels/sync", "POST"),
    (vpn_router.router, "/api/settings/vpn-tunnels/settings", "PUT"),
])
def test_tulis_global_hanya_superadmin(router, path, method):
    checker = _checker_for(router, path, method)
    admin = SimpleNamespace(id=2, role="admin")
    with pytest.raises(HTTPException) as exc:
        checker(user=admin)
    assert exc.value.status_code == 403
    boss = SimpleNamespace(id=1, role="superadmin")
    assert checker(user=boss) is boss


def test_baca_global_tetap_manager():
    checker = _checker_for(tr069_router.router, "/api/settings/tr069/profiles", "GET")
    admin = SimpleNamespace(id=2, role="admin")
    assert checker(user=admin) is admin


# --- Sertifikat VPN -----------------------------------------------------------

class _TunnelDb:
    def __init__(self, alive_username):
        self._alive_username = alive_username

    async def scalar(self, stmt):
        return self._alive_username


async def test_cert_path_hanya_tunnel_hidup(tmp_path, monkeypatch):
    monkeypatch.setattr(vpn, "CERT_DIR", tmp_path)
    (tmp_path / "mikrotik-1.crt").write_text("crt")
    (tmp_path / "mikrotik-1.key").write_text("key")
    (tmp_path / vpn.CA_FILE).write_text("ca")
    assert await vpn.cert_path(_TunnelDb("mikrotik-1"), "mikrotik-1.key") == (
        tmp_path / "mikrotik-1.key")
    with pytest.raises(NotFoundError):
        await vpn.cert_path(_TunnelDb(None), "mikrotik-1.key")
    # CA tetap bisa diunduh tanpa tunnel.
    assert await vpn.cert_path(_TunnelDb(None), vpn.CA_FILE) == (
        tmp_path / vpn.CA_FILE)
    with pytest.raises(NotFoundError):
        await vpn.cert_path(_TunnelDb("mikrotik-1"), "../etc/passwd")


class _CreateDb:
    def __init__(self):
        self.rolled_back = False

    async def scalar(self, stmt):
        return None

    async def get(self, _model, _pk):
        # get_settings (cek overlap route putaran 67): tanpa baris
        # pengaturan, subnet bawaan yang berlaku.
        return None

    async def execute(self, _stmt):
        class _R:
            def all(self_inner):
                return []

        return _R()

    def add(self, obj):
        self.obj = obj

    async def flush(self):
        self.obj.id = 77

    async def rollback(self):
        self.rolled_back = True

    async def commit(self):
        pass


async def test_buat_tunnel_gagal_membersihkan_efek_eksternal(
        tmp_path, monkeypatch):
    monkeypatch.setattr(vpn, "CERT_DIR", tmp_path)
    (tmp_path / "t-r25.crt").write_text("crt")
    (tmp_path / "t-r25.key").write_text("key")
    calls = []

    async def fake_ensure(username):
        return True

    async def fake_run(argv, stdin=None):
        calls.append(argv)
        if "ccd-write" in argv:
            raise RuntimeError("helper gagal")

    async def fake_chap(db):
        calls.append(["chap-sync"])

    monkeypatch.setattr(vpn, "_ensure_cert", fake_ensure)
    monkeypatch.setattr(vpn, "_run", fake_run)
    monkeypatch.setattr(vpn, "_sync_chap_secrets", fake_chap)
    db = _CreateDb()
    user = SimpleNamespace(id=1, role="superadmin")
    with pytest.raises(RuntimeError):
        await vpn.create_tunnel(db, {
            "username": "t-r25", "password": "rahasia1",
            "routes": ["10.0.0.0/24"]}, user)
    assert db.rolled_back is True
    assert any("ccd-delete" in c for c in calls)
    assert ["chap-sync"] in calls
    assert not (tmp_path / "t-r25.crt").exists()
    assert not (tmp_path / "t-r25.key").exists()


# --- Health GenieACS memakai ulang daftar device ------------------------------

async def test_health_menyertakan_devices():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "HEAD":
            # Jawaban khas GenieACS nyata (putaran 119).
            if request.url.port == 7547:
                return httpx.Response(405)
            if request.url.port == 7567:
                return httpx.Response(404)
            return httpx.Response(
                404, headers={"GenieACS-Version": "1.2.13"})
        return httpx.Response(200, json=[{"_id": "d1"}, {"_id": "d2"}])

    client = acs.GenieAcsClient(
        "http://nbi.test", transport=httpx.MockTransport(handler))
    out = await client.health()
    assert out["device_count"] == 2
    assert len(out["devices"]) == 2
