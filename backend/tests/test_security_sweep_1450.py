"""Sapuan keamanan 2026-12-03 14:50: injeksi CLI, perebutan owner OLT,
cakupan master global, gema input pada 422, kunci sesi aksi langsung,
injeksi formula CSV, dan status login 401.

Sebagian tes unit murni; yang butuh Postgres mengikuti pola
test_graph_rollup (skip bila DB mati, baris bertanda acak, dibersihkan
sendiri).
"""

import uuid
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from pydantic import ValidationError
from sqlalchemy import delete, text

from app.core.db import SessionLocal, engine
from app.core.exceptions import (
    ConflictError,
    ForbiddenError,
    NotFoundError,
    UnauthorizedError,
)
from app.drivers import zte_onu_actions as za
from app.drivers.errors import CommandValidationError
from app.drivers.zte_c320 import ZteC320Driver, build_authorize_apply_commands
from app.drivers.types import AuthorizeRequest, DriverResult
from app.models.activity_log import ActivityLog
from app.models.olt import Olt, PonPort
from app.models.onu import Onu
from app.models.user import User
from app.schemas.olt import OltUpdate
from app.schemas.onu import AuthorizeBody, OnuInfoBody
from app.schemas.vlan import VlanCreate, VlanPorts
from app.services import (
    auth_service,
    network_master_service,
    olt_service,
    onu_action_service,
    speed_profile_service,
    vlan_service,
)
from app.services.onu_service import _csv_safe


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


@pytest.fixture(autouse=True)
async def _fresh_pool():
    await engine.dispose()
    yield
    await engine.dispose()


# --- Injeksi CLI -----------------------------------------------------------

@pytest.mark.parametrize("bad", ["a\nno onu 1", "a\rno onu 1", "a\x07b", "\x1b[31m"])
def test_validate_cli_text_menolak_kontrol(bad):
    with pytest.raises(CommandValidationError):
        za.validate_cli_text(bad, "Nama ONU")


def test_validate_cli_text_mengizinkan_spasi():
    assert za.validate_cli_text("Sdr Sulistyo Adhi Negoro") == "Sdr Sulistyo Adhi Negoro"


def test_builder_authorize_menolak_newline():
    req = AuthorizeRequest(slot=1, port=2, onu_id=3, serial_number="ABCD1234",
                           auth_type="sn", name="pelanggan\nno onu 3")
    with pytest.raises(CommandValidationError):
        build_authorize_apply_commands(req)


class _FakeCli:
    def __init__(self):
        self.calls: list[str] = []

    async def send_command(self, cmd: str) -> str:
        self.calls.append(cmd)
        return ""


async def test_send_config_tidak_mengirim_perintah_multibaris():
    driver = ZteC320Driver.__new__(ZteC320Driver)
    cli = _FakeCli()
    result = await driver._send_config(cli, ["interface gpon-onu_1/1/1:1", "name a\nwrite"])
    assert result.success is False
    assert cli.calls == []  # tidak ada yang terkirim, termasuk configure terminal


def test_skema_menolak_newline_pada_teks_cli():
    with pytest.raises(ValidationError):
        AuthorizeBody(olt_id=1, serial_number="ABCD1234", customer_id="C1",
                      customer_name="X", name="a\nno onu 1")
    with pytest.raises(ValidationError):
        OnuInfoBody(description="d\nwrite")
    with pytest.raises(ValidationError):
        VlanCreate(vlan_id=15, name="V", description="d\nno vlan 15")
    with pytest.raises(ValidationError):
        VlanPorts(ports={"gei_1/1\nno vlan 5": "tagged"})
    # Nama ber-spasi tetap sah.
    assert OnuInfoBody(name="Sdr Sulistyo Adhi").name == "Sdr Sulistyo Adhi"


# --- CSV -------------------------------------------------------------------

@pytest.mark.parametrize("cell,want", [
    ("=2+5", "'=2+5"),
    ("+2+5", "'+2+5"),
    ("-2+5", "'-2+5"),
    ("@SUM(A1)", "'@SUM(A1)"),
    ("\t=cmd", "'\t=cmd"),
    ("-22.8", "-22.8"),   # angka polos bukan formula
    ("-22,8", "-22,8"),
    ("Bapak Gatot", "Bapak Gatot"),
    ("", ""),
])
def test_csv_safe(cell, want):
    assert _csv_safe(cell) == want


# --- Master global hanya Superadmin (unit) ---------------------------------

def _user(role):
    return SimpleNamespace(id=1, role=role, admin_id=None)


def test_vlan_global_hanya_superadmin():
    vlan = SimpleNamespace(olt_id=None)
    with pytest.raises(ForbiddenError):
        vlan_service._require_global_write(vlan, _user("admin"))
    vlan_service._require_global_write(vlan, _user("superadmin"))
    vlan_service._require_global_write(SimpleNamespace(olt_id=5), _user("admin"))


def test_speed_profile_global_hanya_superadmin():
    with pytest.raises(ForbiddenError):
        speed_profile_service._require_global_write(None, _user("admin"))
    speed_profile_service._require_global_write(None, _user("superadmin"))


async def test_network_master_global_hanya_superadmin():
    with pytest.raises(ForbiddenError):
        await network_master_service._check_olt_scope(None, None, _user("admin"))
    await network_master_service._check_olt_scope(None, None, _user("superadmin"))


class _ScalarDb:
    def __init__(self, value):
        self._value = value

    async def scalar(self, stmt):
        return self._value


async def test_network_master_scope_bukan_typeerror():
    # Dulu: `olt_id not in scope` dengan scope berupa Select -> TypeError 500.
    admin = SimpleNamespace(id=9, role="admin", admin_id=None)
    with pytest.raises(NotFoundError):
        await network_master_service._check_olt_scope(_ScalarDb(None), 158, admin)
    await network_master_service._check_olt_scope(_ScalarDb(158), 158, admin)


# --- 422 tanpa gema input ----------------------------------------------------

def test_422_tidak_menggemakan_password():
    from fastapi.testclient import TestClient

    from app.main import app

    client = TestClient(app, raise_server_exceptions=False)
    rv = client.post("/api/auth/login",
                     json={"username": 12345, "password": "rahasia-xyz-999"})
    assert rv.status_code == 422
    body = rv.json()
    assert isinstance(body["detail"], str)
    assert "rahasia-xyz-999" not in rv.text
    assert '"input"' not in rv.text


# --- DB: owner_id, login 401, kunci aksi langsung --------------------------

async def _seed_users_olt(tag: str):
    async with SessionLocal() as db:
        superadmin = User(username=f"ss_{tag}", full_name=tag, password_hash="x",
                          role="superadmin")
        admin = User(username=f"sa_{tag}", full_name=tag, password_hash="x",
                     role="admin")
        db.add_all([superadmin, admin])
        await db.flush()
        olt = Olt(name=f"s_{tag}", host="192.0.2.30", vendor="zte", model="C320",
                  cli_username="x", cli_password_enc=b"x", snmp_community_enc=b"x",
                  owner_id=superadmin.id, pon_port_count=16,
                  cli_port=31000 + int(tag, 16) % 20000)
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        db.add(pon)
        await db.flush()
        onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                  serial_number=f"S{tag.upper()}1", status="online")
        db.add(onu)
        await db.commit()
    return superadmin, admin, olt, pon, onu


async def _cleanup(superadmin, admin, olt, pon, onu):
    async with SessionLocal() as db:
        await db.execute(delete(ActivityLog).where(
            ActivityLog.user_id.in_([superadmin.id, admin.id])))
        await db.execute(delete(Onu).where(Onu.id == onu.id))
        await db.execute(delete(PonPort).where(PonPort.id == pon.id))
        await db.execute(delete(Olt).where(Olt.id == olt.id))
        await db.execute(delete(User).where(
            User.id.in_([superadmin.id, admin.id])))
        await db.commit()


async def test_patch_owner_null_tidak_merebut_kepemilikan():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    superadmin, admin, olt, pon, onu = await _seed_users_olt(tag)
    try:
        async with SessionLocal() as db:
            # Beri admin akses bersama dulu (jalur serangan audit: PATCH
            # owner_id null dari Admin berakses-bersama).
            await olt_service._set_access(db, olt, [admin.id], superadmin)
            await db.commit()
        async with SessionLocal() as db:
            updated = await olt_service.update_olt(
                db, olt.id, OltUpdate(owner_id=None), admin)
            assert updated.owner_id == superadmin.id
        async with SessionLocal() as db:
            with pytest.raises(ForbiddenError):
                await olt_service.update_olt(
                    db, olt.id, OltUpdate(owner_id=admin.id), admin)
    finally:
        await _cleanup(superadmin, admin, olt, pon, onu)


async def test_login_salah_401():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    superadmin, admin, olt, pon, onu = await _seed_users_olt(tag)
    try:
        async with SessionLocal() as db:
            with pytest.raises(UnauthorizedError) as exc:
                await auth_service.login(db, f"sa_{tag}", "salah-total", "127.0.0.1")
            assert exc.value.status_code == 401
    finally:
        await _cleanup(superadmin, admin, olt, pon, onu)


class _FakeDriver:
    def __init__(self):
        self.called = False

    async def run_onu_commands(self, commands):
        self.called = True
        return DriverResult(success=True, raw_command=";".join(commands), raw_output="")


async def test_aksi_langsung_menolak_saat_kunci_tulis_terpakai(monkeypatch):
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    superadmin, admin, olt, pon, onu = await _seed_users_olt(tag)
    fake = _FakeDriver()
    monkeypatch.setattr("app.drivers.factory.build_driver", lambda o: fake)

    @asynccontextmanager
    async def busy_lock(olt_id):
        yield False

    monkeypatch.setattr(onu_action_service, "olt_cli_lock", busy_lock)
    try:
        async with SessionLocal() as db:
            with pytest.raises(ConflictError):
                await onu_action_service.run_action(
                    db, onu.id, "voip-disable", {"confirm": True}, superadmin)
        assert fake.called is False

        @asynccontextmanager
        async def free_lock(olt_id):
            yield True

        monkeypatch.setattr(onu_action_service, "olt_cli_lock", free_lock)
        async with SessionLocal() as db:
            result = await onu_action_service.run_action(
                db, onu.id, "voip-disable", {"confirm": True}, superadmin)
        assert fake.called is True
        assert result["ok"] is True
    finally:
        await _cleanup(superadmin, admin, olt, pon, onu)
