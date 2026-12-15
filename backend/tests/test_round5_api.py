"""Putaran 5 jalan 2026-12-03 20:00 paket API.

Mencakup: (1) pool IPv6 meracuni daftar, (2) host OLT IPv6 lewat PATCH
settings, (3) invariant update splitter, (4) pon_change_zone vs splitter
ber-zone lain, (5) body bebas actions salah tipe menjadi 500 + jaring
DataError 22P02, (6) password diset manager memaksa ganti + full_name
spasi-saja, (7) filter vlan digit Unicode, (8) update_pon_port 501
sebelum cek cakupan, (9) replace digerbangi manager bertentangan PRD 3.7.

Unit tanpa DB for skema/fungsi murni; integrasi DB nyata skip bila
Postgres mati. DB only lewat conftest (akhiran _test).
"""

import uuid
from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError
from sqlalchemy import delete, select, text
from sqlalchemy.exc import DataError

from app.core.db import SessionLocal, engine
from app.core.exceptions import ConflictError, NotFoundError, NotSupportedError, ValidationAppError
from app.core.security import create_access_token, hash_password
from app.main import app, data_error_handler
from app.models.activity_log import ActivityLog
from app.models.job import Job
from app.models.network_masters import IpPool
from app.models.olt import Olt, PonPort
from app.models.onu import Onu
from app.models.splitter import Splitter
from app.models.user import User
from app.models.zone import Zone
from app.schemas.auth import SetupRequest
from app.schemas.network_masters import IpPoolIn, IpPoolPatch, RemoteAclIn
from app.schemas.olt import PonPortUpdate
from app.schemas.olt_settings import OltSettingsUpdate
from app.schemas.user import UserCreate, UserUpdate
from app.services import olt_service as olt_svc
from app.services import onu_action_service as act_svc
from app.services import onu_service


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


def _auth(u: User) -> dict:
    return {"Authorization": f"Bearer {create_access_token(u.id, u.role)}"}


# ---------------------------------------------------------------- unit: 1+2

def test_pool_ipv6_cidr_and_gateway_rejected():
    with pytest.raises(ValidationError):
        IpPoolIn(name="P", cidr="fd00::/64")
    with pytest.raises(ValidationError):
        IpPoolIn(name="P", cidr="10.0.0.0/24", gateway="fd00::1")
    with pytest.raises(ValidationError):
        IpPoolPatch(cidr="fd00::/64")
    with pytest.raises(ValidationError):
        IpPoolPatch(gateway="::1")
    # _cidr dipakai bersama ACL remote: IPv6 ditolak di sana juga.
    with pytest.raises(ValidationError):
        RemoteAclIn(name="A", cidr="fd00::/64")
    ok = IpPoolIn(name="P", cidr="10.0.0.0/24", gateway="10.0.0.1")
    assert ok.cidr == "10.0.0.0/24" and ok.gateway == "10.0.0.1"


def test_olt_settings_host_ipv6_rejected():
    with pytest.raises(ValidationError):
        OltSettingsUpdate(host="fd00::1")
    with pytest.raises(ValidationError):
        OltSettingsUpdate(host="::1")
    assert OltSettingsUpdate(host="192.0.2.10").host == "192.0.2.10"


# ---------------------------------------------------------------- unit: 6 nama

def test_full_name_whitespace_only_rejected_and_stripped():
    with pytest.raises(ValidationError):
        UserCreate(username="budi", full_name="   ", password="password1234",
                   role="user", admin_id=1)
    with pytest.raises(ValidationError):
        UserUpdate(full_name=" \t ")
    with pytest.raises(ValidationError):
        SetupRequest(username="budi", full_name="  ", password="password1234",
                     password_confirm="password1234")
    assert UserUpdate(full_name="  Budi Santoso ").full_name == "Budi Santoso"
    assert UserCreate(username="budi", full_name=" Budi ", password="password1234",
                      role="admin").full_name == "Budi"


# ---------------------------------------------------------------- unit: 7 filter

async def test_search_onus_unicode_digit_filter_is_422_not_500():
    with pytest.raises(ValidationAppError):
        await onu_service.search_onus(
            None, None, q=None, sort="serial", page=1, size=50,
            vlan_ids=["²"])
    with pytest.raises(ValidationAppError):
        await onu_service.search_onus(
            None, None, q=None, sort="serial", page=1, size=50,
            zone_ids=["١٢٣"])


async def test_search_onus_ascii_digit_filter_still_works(monkeypatch):
    async def fake_search(db, scope, **kw):
        return [], 0

    monkeypatch.setattr(onu_service.onu_repo, "search", fake_search)
    user = SimpleNamespace(role="superadmin", id=1, admin_id=None)

    # Putaran 70: filter master eksplisit divalidasi keberadaannya,
    # jadi DB palsu menjawab VLAN 100 ditemukan.
    class _Db:
        async def execute(self, stmt):
            return iter([("VLAN", 100)])

    rows, total = await onu_service.search_onus(
        _Db(), user, q=None, sort="serial", page=1, size=50,
        vlan_ids=["100", "none"])
    assert rows == [] and total == 0


# ---------------------------------------------------------------- unit: 8 urutan 404/501

async def test_update_pon_port_scope_check_before_501(monkeypatch):
    # Putaran 72: cek cakupan update_pon_port lewat get_olt (scope
    # OLT) + olt_repo.get_pon_port, bukan _get_pon; urutannya tetap
    # 404 sebelum 501.
    async def found_olt(db, olt_id, user):
        return SimpleNamespace(id=olt_id)

    monkeypatch.setattr(olt_svc, "get_olt_gate", found_olt)

    async def missing_pon(db, olt_id, slot, port):
        return None

    monkeypatch.setattr(olt_svc.olt_repo, "get_pon_port", missing_pon)
    manager = SimpleNamespace(id=1, role="admin", admin_id=None)
    with pytest.raises(NotFoundError):
        await olt_svc.update_pon_port(
            None, 1, 2, 3, PonPortUpdate(admin_state="disabled"), manager)

    async def found_pon(db, olt_id, slot, port):
        return SimpleNamespace(id=5, slot=slot, port=port, max_onus=None)

    monkeypatch.setattr(olt_svc.olt_repo, "get_pon_port", found_pon)
    with pytest.raises(NotSupportedError):
        await olt_svc.update_pon_port(
            None, 1, 2, 3, PonPortUpdate(admin_state="disabled"), manager)


# ---------------------------------------------------------------- unit: 5+9 actions

class _FakeDb:
    async def get(self, model, ident):
        if model is Olt:
            return SimpleNamespace(vendor="zte", id=1)
        return None

    async def execute(self, stmt, *_a, **_kw):
        # name/is_active saja (putaran 596): tipe tidak ditemukan.
        return SimpleNamespace(first=lambda: None)


def _fake_onu_pon(monkeypatch, **onu_kw):
    onu = SimpleNamespace(
        id=11, olt_id=1, config_state="success", service_vlan_ids=[],
        serial_number="ZTEG00000001", onu_index=1, **onu_kw)
    pon = SimpleNamespace(slot=1, port=1)

    async def fake(db, onu_id, user):
        return onu, pon

    monkeypatch.setattr(act_svc, "_onu_and_pon", fake)
    return onu


_ADMIN = SimpleNamespace(role="admin", id=7, admin_id=None)
_USER = SimpleNamespace(role="user", id=8, admin_id=7)


async def test_action_attached_vlans_wrong_types_are_422(monkeypatch):
    _fake_onu_pon(monkeypatch)
    for bad in (5, [["x"]], [True], [1.5], "100"):
        with pytest.raises(ValidationAppError):
            await act_svc.run_action(
                _FakeDb(), 11, "attached-vlans",
                {"confirm": True, "vlans": bad}, _ADMIN)


async def test_action_attached_vlans_valid_types_pass_type_gate(monkeypatch):
    _fake_onu_pon(monkeypatch)

    async def no_vlans(db, olt_id, scope):
        return []

    monkeypatch.setattr(act_svc.onu_repo, "list_vlans", no_vlans)
    # Tipe sah (int dan string digit) lolos gerbang tipe lalu ditolak
    # karena VLAN not registered, bukan karena tipe.
    with pytest.raises(ValidationAppError, match="not registered"):
        await act_svc.run_action(
            _FakeDb(), 11, "attached-vlans",
            {"confirm": True, "vlans": [999, "998"]}, _ADMIN)


async def test_action_onu_type_wrong_types_are_422(monkeypatch):
    _fake_onu_pon(monkeypatch)
    for bad in ("abc", True, [1], 1.5):
        with pytest.raises(ValidationAppError, match="must be an id number"):
            await act_svc.run_action(
                _FakeDb(), 11, "onu-type",
                {"confirm": True, "onu_type_id": bad}, _ADMIN)
    with pytest.raises(ValidationAppError, match="unknown"):
        await act_svc.run_action(
            _FakeDb(), 11, "onu-type",
            {"confirm": True, "onu_type_id": 424242}, _ADMIN)


async def test_action_speed_profile_and_delete_wrong_types_are_422(monkeypatch):
    _fake_onu_pon(monkeypatch)
    with pytest.raises(ValidationAppError, match="must be an id number"):
        await act_svc.run_action(
            _FakeDb(), 11, "speed-profile",
            {"confirm": True, "download_profile": "abc"}, _ADMIN)
    with pytest.raises(ValidationAppError, match="must be an id number"):
        await act_svc.run_action(
            _FakeDb(), 11, "speed-profile",
            {"confirm": True, "upload_profile": True}, _ADMIN)
    with pytest.raises(ValidationAppError, match="reason must be text"):
        await act_svc.run_action(
            _FakeDb(), 11, "delete",
            {"confirm": True, "reason": ["x"]}, _ADMIN)
    with pytest.raises(ValidationAppError, match="details must be text"):
        await act_svc.run_action(
            _FakeDb(), 11, "delete",
            {"confirm": True, "reason": "other", "details": 5}, _ADMIN)


async def test_replace_sn_not_manager_gated_for_user(monkeypatch):
    # PRD 3.7: replace kerja operasional User. User dalam scope mencapai
    # validasi bisnis (serial sama ditolak), bukan ForbiddenError.
    assert "replace-sn" not in act_svc.MANAGER_KINDS
    assert {"delete", "restore-factory", "move"} <= act_svc.MANAGER_KINDS
    onu = _fake_onu_pon(monkeypatch)
    # replace-sn kini job replace_onu: validasi serial sama terjadi
    # di _validate_job_payload jalur enqueue.
    from app.services import onu_service

    async def fake_resolve(db, onu_id, scope):
        # Seam enqueue berkunci id putaran 157: baris ter-scope per
        # id membawa nilai yang dibaca validasi replace (serial
        # sama ditolak di sana).
        return onu, SimpleNamespace(slot=1, port=1)

    async def fake_olt_states(db, olt_ids):
        return {onu.olt_id: (True, None)}

    async def noop(*_a, **_kw):
        return None

    monkeypatch.setattr(onu_service.onu_repo, "get_scoped_onu_with_pon", fake_resolve)
    monkeypatch.setattr(onu_service, "_olt_states", fake_olt_states)
    monkeypatch.setattr(onu_service, "_check_onu_job_gate", noop)
    with pytest.raises(ConflictError, match="same as the current"):
        await act_svc.run_action(
            _FakeDb(), 11, "replace-sn",
            {"confirm": True, "new_sn": "ZTEG00000001"}, _USER)


class _PgError(Exception):
    def __init__(self, sqlstate):
        super().__init__(sqlstate)
        self.sqlstate = sqlstate


async def test_data_error_22p02_maps_to_422():
    request = SimpleNamespace(method="POST", url=SimpleNamespace(path="/api/onus/1/actions/onu-type"))
    resp = await data_error_handler(request, DataError("x", None, _PgError("22P02")))
    assert resp.status_code == 422
    resp = await data_error_handler(request, DataError("x", None, _PgError("22003")))
    assert resp.status_code == 422
    resp = await data_error_handler(request, DataError("x", None, _PgError("99999")))
    assert resp.status_code == 500


# ---------------------------------------------------------------- integrasi DB

async def _seed(tag: str) -> SimpleNamespace:
    async with SessionLocal() as db:
        root = User(username=f"r5_{tag}_r", full_name="Root",
                    password_hash=hash_password("password1234"), role="superadmin")
        admin = User(username=f"r5_{tag}_a", full_name="Admin",
                     password_hash=hash_password("password1234"), role="admin")
        other = User(username=f"r5_{tag}_b", full_name="Admin B",
                     password_hash=hash_password("password1234"), role="admin")
        db.add_all([root, admin, other])
        await db.flush()
        user = User(username=f"r5_{tag}_u", full_name="User",
                    password_hash=hash_password("password1234"), role="user",
                    admin_id=admin.id)
        outsider = User(username=f"r5_{tag}_o", full_name="Outsider",
                        password_hash=hash_password("password1234"), role="user",
                        admin_id=other.id)
        db.add_all([user, outsider])
        await db.flush()
        olt = Olt(name=f"r5-{tag}", host="192.0.2.71", vendor="zte", model="C320",
                  cli_username="x", cli_password_enc=b"x", snmp_community_enc=b"x",
                  owner_id=admin.id, pon_port_count=16,
                  cli_port=32000 + int(tag, 16) % 12000)
        olt2 = Olt(name=f"r5-{tag}-2", host="192.0.2.72", vendor="zte", model="C320",
                   cli_username="x", cli_password_enc=b"x", snmp_community_enc=b"x",
                   owner_id=admin.id, pon_port_count=16,
                   cli_port=32000 + int(tag, 16) % 12000 + 1)
        db.add_all([olt, olt2])
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        pon2 = PonPort(olt_id=olt.id, slot=1, port=2)
        pon_b = PonPort(olt_id=olt2.id, slot=1, port=1)
        zone_a = Zone(owner_id=admin.id, name=f"Zone A {tag}")
        zone_b = Zone(owner_id=admin.id, name=f"Zone B {tag}")
        db.add_all([pon, pon2, pon_b, zone_a, zone_b])
        await db.flush()
        splitter = Splitter(name=f"ODP {tag}", type="odp", ratio="1:16", capacity=16,
                            zone_id=zone_a.id, olt_id=olt.id, pon_port_id=pon.id)
        free_splitter = Splitter(name=f"ODP bebas {tag}", type="odp", ratio="1:8",
                                 capacity=8, zone_id=zone_a.id)
        odc = Splitter(name=f"ODC {tag}", type="odc", ratio="1:8", capacity=8,
                       zone_id=zone_a.id)
        odc_free = Splitter(name=f"ODC bebas {tag}", type="odc", ratio="1:8",
                            capacity=8, zone_id=zone_a.id)
        db.add_all([splitter, free_splitter, odc, odc_free])
        await db.flush()
        child = Splitter(name=f"ODP anak {tag}", type="odp", ratio="1:8", capacity=8,
                         zone_id=zone_a.id, parent_id=odc.id)
        onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                  serial_number=f"R5{tag.upper()}A1", customer_name="Customer",
                  zone_id=zone_a.id, splitter_id=splitter.id, splitter_port=1,
                  status="online", config_state="success", rx_power_dbm=-26.0)
        onu2 = Onu(olt_id=olt.id, pon_port_id=pon2.id, onu_index=1,
                   serial_number=f"R5{tag.upper()}B1", customer_name="Pelanggan 2",
                   zone_id=zone_a.id, status="online", config_state="success",
                   rx_power_dbm=-26.0)
        db.add_all([child, onu, onu2])
        await db.commit()
        return SimpleNamespace(
            root=root, admin=admin, user=user, outsider=outsider,
            olt_id=olt.id, olt2_id=olt2.id,
            pon_id=pon.id, pon2_id=pon2.id, pon_b_id=pon_b.id,
            zone_a=zone_a.id, zone_b=zone_b.id, splitter_id=splitter.id,
            free_splitter_id=free_splitter.id, odc_id=odc.id,
            odc_free_id=odc_free.id, onu_id=onu.id, serial=onu.serial_number,
            serial2=onu2.serial_number)


async def _cleanup(tag: str) -> None:
    async with SessionLocal() as db:
        olt_ids = list((await db.execute(
            select(Olt.id).where(Olt.name.like(f"r5-{tag}%")))).scalars().all())
        if olt_ids:
            await db.execute(delete(ActivityLog).where(ActivityLog.olt_id.in_(olt_ids)))
            await db.execute(delete(Job).where(Job.olt_id.in_(olt_ids)))
            await db.execute(delete(Onu).where(Onu.olt_id.in_(olt_ids)))
            # Splitter merujuk pon_ports (splitters_pon_port_id_fkey),
            # jadi splitter seed harus hilang sebelum port PON-nya.
            await db.execute(delete(Splitter).where(Splitter.name.like(f"%{tag}%")))
            await db.execute(delete(PonPort).where(PonPort.olt_id.in_(olt_ids)))
            # Pool seed terikat OLT (ip_pools_olt_id_fkey) hilang dulu.
            await db.execute(delete(IpPool).where(IpPool.name.like(f"%{tag}%")))
            await db.execute(delete(Olt).where(Olt.id.in_(olt_ids)))
        await db.execute(delete(IpPool).where(IpPool.name.like(f"%{tag}%")))
        mine = select(User.id).where(User.username.like(f"r5_{tag}%"))
        await db.execute(delete(ActivityLog).where(ActivityLog.user_id.in_(mine)))
        await db.execute(delete(Splitter).where(Splitter.name.like(f"%{tag}%")))
        await db.execute(delete(Zone).where(Zone.name.like(f"%{tag}%")))
        await db.execute(delete(User).where(
            User.username.like(f"r5_{tag}%"), User.role == "user"))
        await db.execute(delete(User).where(User.username.like(f"r5_{tag}%")))
        await db.commit()


async def test_api_pool_ipv6_rejected_and_list_stays_200():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    ids = await _seed(tag)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
            r = await c.post("/api/ip-pools", headers=_auth(ids.admin), json={
                "name": f"pool-v6-{tag}", "cidr": "fd00::/64"})
            assert r.status_code == 422, r.text
            r = await c.post("/api/ip-pools", headers=_auth(ids.admin), json={
                "name": f"pool-gw6-{tag}", "cidr": "10.9.0.0/24", "gateway": "fd00::1"})
            assert r.status_code == 422, r.text
            # Pool tanpa olt_id adalah baris global khusus Superadmin;
            # pool sah diikat ke OLT milik admin supaya jalur 201 teruji.
            r = await c.post("/api/ip-pools", headers=_auth(ids.admin), json={
                "name": f"pool-ok-{tag}", "cidr": "10.9.0.0/24", "gateway": "10.9.0.1",
                "olt_id": ids.olt_id})
            assert r.status_code == 201, r.text
            pool_id = r.json()["id"]
            r = await c.patch(f"/api/ip-pools/{pool_id}", headers=_auth(ids.admin),
                              json={"cidr": "fd00::/64"})
            assert r.status_code == 422, r.text
            r = await c.get("/api/ip-pools", headers=_auth(ids.admin))
            assert r.status_code == 200, r.text
            assert any(p["id"] == pool_id for p in r.json())
    finally:
        await _cleanup(tag)


async def test_api_olt_settings_host_ipv6_rejected():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    ids = await _seed(tag)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
            r = await c.patch(f"/api/olts/{ids.olt_id}/settings",
                              headers=_auth(ids.admin), json={"host": "fd00::1"})
            assert r.status_code == 422, r.text
            # Host tujuan diturunkan dari tag: pasangan (host, port
            # CLI) tetap 192.0.2.99 bertabrakan dengan sisa baris
            # jalan tes sebelumnya di DB tes persisten (409).
            new_host = f"192.0.2.{100 + int(tag, 16) % 100}"
            r = await c.patch(f"/api/olts/{ids.olt_id}/settings",
                              headers=_auth(ids.admin), json={"host": new_host})
            assert r.status_code == 200, r.text
            assert r.json()["host"] == new_host
            r = await c.get(f"/api/olts/{ids.olt_id}", headers=_auth(ids.admin))
            assert r.status_code == 200, r.text
    finally:
        await _cleanup(tag)


async def test_api_splitter_update_invariant_guards():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    ids = await _seed(tag)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
            h = _auth(ids.admin)
            url = f"/api/splitters/{ids.splitter_id}"
            r = await c.patch(url, headers=h, json={"zone_id": ids.zone_b})
            assert r.status_code == 409, r.text
            r = await c.patch(url, headers=h, json={"pon_port_id": ids.pon2_id})
            assert r.status_code == 409, r.text
            r = await c.patch(url, headers=h, json={
                "olt_id": ids.olt2_id, "pon_port_id": ids.pon_b_id})
            assert r.status_code == 409, r.text
            # Jalur sah: field lain dan nilai yang sama tetap lulus.
            r = await c.patch(url, headers=h, json={"notes": "catatan baru"})
            assert r.status_code == 200, r.text
            r = await c.patch(url, headers=h, json={"zone_id": ids.zone_a})
            assert r.status_code == 200, r.text
            # Splitter tanpa ONU boleh pindah zone.
            r = await c.patch(f"/api/splitters/{ids.free_splitter_id}", headers=h,
                              json={"zone_id": ids.zone_b})
            assert r.status_code == 200, r.text
            # ODC beranak tidak boleh jadi ODP; ODC tanpa anak boleh.
            r = await c.patch(f"/api/splitters/{ids.odc_id}", headers=h,
                              json={"type": "odp"})
            assert r.status_code == 409, r.text
            r = await c.patch(f"/api/splitters/{ids.odc_free_id}", headers=h,
                              json={"type": "odp"})
            assert r.status_code == 200, r.text
    finally:
        await _cleanup(tag)


async def test_api_pon_change_zone_blocked_by_splitter_zone():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    ids = await _seed(tag)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
            h = _auth(ids.admin)
            r = await c.post(f"/api/olts/{ids.olt_id}/pon-ports/1/1/zone",
                             headers=h, json={"zone_id": ids.zone_b})
            assert r.status_code == 409, r.text
            assert "1 ONU" in r.json()["detail"]
            # PON tanpa splitter ber-zone lain: pindah zone sah.
            r = await c.post(f"/api/olts/{ids.olt_id}/pon-ports/1/2/zone",
                             headers=h, json={"zone_id": ids.zone_b})
            assert r.status_code == 200, r.text
            assert r.json()["affected"] == 1
            # Sesudah splitter dilepas, PON pertama boleh pindah.
            async with SessionLocal() as db:
                onu = await db.get(Onu, ids.onu_id)
                onu.splitter_id = None
                await db.commit()
            r = await c.post(f"/api/olts/{ids.olt_id}/pon-ports/1/1/zone",
                             headers=h, json={"zone_id": ids.zone_b})
            assert r.status_code == 200, r.text
            assert r.json()["affected"] == 1
    finally:
        await _cleanup(tag)


async def test_api_manager_set_password_forces_change():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    ids = await _seed(tag)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
            r = await c.patch(f"/api/users/{ids.user.id}", headers=_auth(ids.admin),
                              json={"password": "password-baru-123"})
            assert r.status_code == 200, r.text
            assert r.json()["must_change_password"] is True
            # Ganti password SENDIRI lewat PATCH ditolak (putaran keenam):
            # PATCH tidak memverifikasi password lama, jadi sesi yang
            # dicuri bisa mengganti password permanen tanpa tahu
            # password saat ini. Jalur sahnya POST
            # /api/auth/change-password (memverifikasi password lama dan
            # membersihkan must_change_password). Jalur PATCH akun
            # sendiri hanya terlihat Superadmin (visibilitas Admin
            # berbasis admin_id), jadi kasus sendiri memakai root.
            r = await c.patch(f"/api/users/{ids.root.id}", headers=_auth(ids.root),
                              json={"password": "password-sendiri-123"})
            assert r.status_code == 422, r.text
            r = await c.patch(f"/api/users/{ids.user.id}", headers=_auth(ids.admin),
                              json={"full_name": "   "})
            assert r.status_code == 422, r.text
            r = await c.patch(f"/api/users/{ids.user.id}", headers=_auth(ids.admin),
                              json={"full_name": "  Nama Baru "})
            assert r.status_code == 200, r.text
            assert r.json()["full_name"] == "Nama Baru"
    finally:
        await _cleanup(tag)


async def test_api_unicode_vlan_filter_and_replace_scope():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    ids = await _seed(tag)
    vlan_master_id = None
    try:
        # Putaran 70: filter master eksplisit 404 bila id hantu, jadi
        # kasus digit ASCII sah memakai master VLAN nyata yang
        # dibuat di sini (id master, bukan nomor VLAN).
        from app.models.vlan import Vlan

        async with SessionLocal() as db:
            master = Vlan(olt_id=None, vlan_id=100, name=f"R5-{tag}",
                          type="internet")
            db.add(master)
            await db.commit()
            vlan_master_id = master.id
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
            r = await c.get("/api/onus", headers=_auth(ids.admin),
                            params={"vlan_id": "²"})
            assert r.status_code == 422, r.text
            r = await c.get("/api/onus", headers=_auth(ids.admin),
                            params={"vlan_id": str(vlan_master_id)})
            assert r.status_code == 200, r.text
            r = await c.get("/api/onus", headers=_auth(ids.admin),
                            params={"vlan_id": "999999999"})
            assert r.status_code == 404, r.text
            # PRD 3.7: User dalam scope boleh replace (202 antre job).
            r = await c.post(f"/api/onus/{ids.serial}/replace",
                             headers=_auth(ids.user),
                             json={"serial_number": f"R5{tag.upper()}N1", "confirm": True})
            assert r.status_code == 202, r.text
            # User luar scope: 404, bukan 403/202.
            r = await c.post(f"/api/onus/{ids.serial2}/replace",
                             headers=_auth(ids.outsider),
                             json={"serial_number": f"R5{tag.upper()}N2", "confirm": True})
            assert r.status_code == 404, r.text
            # Gerbang manager lain tetap: restore-factory untuk User 403.
            r = await c.post(f"/api/onus/{ids.serial}/restore-factory",
                             headers=_auth(ids.user))
            assert r.status_code == 403, r.text
    finally:
        if vlan_master_id is not None:
            from app.models.vlan import Vlan

            async with SessionLocal() as db:
                await db.execute(delete(Vlan).where(Vlan.id == vlan_master_id))
                await db.commit()
        await _cleanup(tag)
