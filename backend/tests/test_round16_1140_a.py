"""Putaran 16 area A: kontrak API (netmask 422, serial kosong Graph
Data, induk-diri user, master zombie lintas tenant, PUT location
parsial, daftar VLAN/profil zombie, lebar nama profil, kontrak null
PON, header no-store Detail ONU).
"""

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from pydantic import ValidationError
from sqlalchemy import delete, text

from app.core.db import SessionLocal, engine
from app.core.exceptions import NotFoundError, ValidationAppError
from app.drivers.errors import CommandValidationError
from app.drivers.zte_onu_actions import validate_netmask
from app.models.activity_log import ActivityLog
from app.models.network_masters import IpPool
from app.models.olt import Olt, PonPort
from app.models.onu import Onu
from app.models.onu_preset import OnuPreset
from app.models.speed_profile import SpeedProfile
from app.models.user import User
from app.models.vlan import Vlan
from app.models.zone import Zone
from app.routers.onu_actions import LocationBody
from app.schemas.graph_data import GraphDeleteRequest
from app.schemas.olt import PonBulkResult, PonZoneChange
from app.schemas.olt_settings import OltSettingsUpdate
from app.services import graph_data_service, network_master_service
from app.services import olt_service, user_service, vlan_service


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


# --- A8: netmask tidak kontigu 422, bukan 500 --------------------------------

def test_validate_netmask_non_contiguous_rejected():
    with pytest.raises(CommandValidationError):
        validate_netmask("255.255.0.255")


def test_validate_netmask_valid_canonical():
    assert validate_netmask("255.255.255.0") == "255.255.255.0"
    assert validate_netmask("255.255.255.252") == "255.255.255.252"


# --- A3: serial kosong Graph Data tidak memperlebar cakupan ------------------

async def test_graph_blank_serial_rejected_not_widened():
    user = SimpleNamespace(id=1, role="superadmin")
    for blank in ("", "   "):
        with pytest.raises(ValidationAppError):
            await graph_data_service._onu_ids(None, user, None, blank)


def test_graph_serial_max_length():
    # Batas serial Graph Data 50 menyelaraskan SerialPath dan
    # kolom serial_number String(50) (putaran 115): 33-50 sah,
    # 51 ditolak.
    body = GraphDeleteRequest(kinds=["traffic"], date_from="2026-12-01",
                              date_to="2026-12-02", onu_serial="X" * 50)
    assert body.onu_serial == "X" * 50
    with pytest.raises(ValidationError):
        GraphDeleteRequest(kinds=["traffic"], date_from="2026-12-01",
                           date_to="2026-12-02", onu_serial="X" * 51)


# --- A4: PUT location parsial ditolak, null eksplisit tetap sah --------------

def test_location_body_partial_rejected():
    with pytest.raises(ValidationError):
        LocationBody.model_validate({"address": "Baru"})


def test_location_body_full_nulls_ok():
    body = LocationBody.model_validate({
        "zone_id": None, "splitter_id": None, "splitter_port": None,
        "customer_name": None, "address": "Baru", "contact": None,
        "latitude": None, "longitude": None})
    assert body.address == "Baru"
    assert body.zone_id is None


# --- A2: induk-diri dan admin_id non-user ------------------------------------

async def test_parent_id_self_parent_rejected():
    actor = SimpleNamespace(id=1, role="superadmin")
    with pytest.raises(ValidationAppError):
        await user_service._parent_id(None, "user", 7, actor, target_id=7)


async def test_parent_id_admin_id_for_non_user_rejected_when_explicit():
    actor = SimpleNamespace(id=1, role="superadmin")
    with pytest.raises(ValidationAppError):
        await user_service._parent_id(None, "admin", 3, actor,
                                      admin_id_explicit=True)
    # Warisan admin_id lama saat promosi user ke admin (tidak dikirim
    # eksplisit) tetap dibersihkan diam-diam menjadi None.
    assert await user_service._parent_id(None, "admin", 3, actor) is None


def test_user_model_has_not_self_constraint():
    names = {c.name for c in User.__table__.constraints}
    assert "ck_users_admin_not_self" in names


# --- A6: lebar kolom nama profil ---------------------------------------------

def test_profile_name_column_widths():
    assert SpeedProfile.__table__.c.device_profile_id.type.length == 64
    assert OnuPreset.__table__.c.download_profile.type.length == 100
    assert OnuPreset.__table__.c.upload_profile.type.length == 100


# --- A7: kontrak null PON + flag clear settings -------------------------------

def test_pon_zone_change_accepts_null():
    assert PonZoneChange(zone_id=None).zone_id is None
    assert PonZoneChange(zone_id=5).zone_id == 5


def test_pon_bulk_result_frontend_fields():
    result = PonBulkResult(affected=2, queued=2, skipped=1, updated_onus=3)
    assert (result.queued, result.skipped, result.updated_onus) == (2, 1, 3)


def test_settings_clear_flags():
    body = OltSettingsUpdate(clear_max_igmp_channels=True,
                             clear_cli_enable_password=True,
                             clear_snmp_community_rw=True)
    assert body.clear_max_igmp_channels
    assert body.clear_cli_enable_password
    assert body.clear_snmp_community_rw


# --- Tes DB (dilewati tanpa Postgres) -----------------------------------------

def _user(tag: str, role: str = "admin") -> User:
    return User(username=f"r16a_{tag}", full_name=tag, password_hash="x",
                role=role, is_active=True)


def _olt(tag: str, owner_id: int, port_seed: int) -> Olt:
    return Olt(name=f"r16a_{tag}", host="192.0.2.20", vendor="zte", model="C320",
               cli_username="x", cli_password_enc=b"x",
               snmp_community_enc=b"x", owner_id=owner_id,
               pon_port_count=16, cli_port=20000 + port_seed)


async def test_zombie_master_delete_scoped_to_owner():
    if not await _db_up():
        pytest.skip("Postgres is not terjangkau")
    tag = datetime.now(UTC).strftime("%H%M%S%f")
    async with SessionLocal() as db:
        owner, other = _user(tag + "a"), _user(tag + "b")
        db.add_all([owner, other])
        await db.flush()
        olt = _olt(tag, owner.id, int(tag[-4:]) % 9000)
        db.add(olt)
        await db.flush()
        pool = IpPool(name="WAN", cidr="10.99.0.0/24", kind="wan", olt_id=olt.id)
        db.add(pool)
        await db.flush()
        olt.deleted_at = datetime.now(UTC)
        await db.commit()
        owner_id, other_id, olt_id, pool_id = owner.id, other.id, olt.id, pool.id
    try:
        async with SessionLocal() as db:
            other = await db.get(User, other_id)
            with pytest.raises(NotFoundError):
                await network_master_service.delete_ip_pool(db, pool_id, other)
            await db.rollback()
            assert await db.get(IpPool, pool_id) is not None
        async with SessionLocal() as db:
            owner = await db.get(User, owner_id)
            await network_master_service.delete_ip_pool(db, pool_id, owner)
            assert await db.get(IpPool, pool_id) is None
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(ActivityLog).where(
                ActivityLog.user_id.in_([owner_id, other_id])))
            await db.execute(delete(IpPool).where(IpPool.id == pool_id))
            await db.execute(delete(Olt).where(Olt.id == olt_id))
            await db.execute(delete(User).where(
                User.id.in_([owner_id, other_id])))
            await db.commit()


async def test_vlan_list_explicit_olt_validated_and_zombie_hidden():
    if not await _db_up():
        pytest.skip("Postgres is not terjangkau")
    tag = datetime.now(UTC).strftime("%H%M%S%f")
    async with SessionLocal() as db:
        owner, other = _user(tag + "a"), _user(tag + "b")
        db.add_all([owner, other])
        await db.flush()
        olt = _olt(tag, owner.id, int(tag[-4:]) % 9000)
        db.add(olt)
        await db.flush()
        zombie = Vlan(vlan_id=3901, name=f"zombie-{tag}", olt_id=olt.id,
                      is_active=True)
        db.add(zombie)
        await db.flush()
        olt.deleted_at = datetime.now(UTC)
        await db.commit()
        owner_id, other_id, olt_id, vlan_id = owner.id, other.id, olt.id, zombie.id
    try:
        async with SessionLocal() as db:
            owner = await db.get(User, owner_id)
            rows = (await vlan_service.list_vlans_page(db, None, owner))[0]
            assert all(r["id"] != vlan_id for r in rows)
            with pytest.raises(NotFoundError):
                (await vlan_service.list_vlans_page(db, olt_id, owner))[0]
            with pytest.raises(NotFoundError):
                (await vlan_service.list_vlans_page(db, 999999999, owner))[0]
        async with SessionLocal() as db:
            other = await db.get(User, other_id)
            with pytest.raises(NotFoundError):
                await vlan_service.delete_vlan(db, vlan_id, other)
            await db.rollback()
        async with SessionLocal() as db:
            owner = await db.get(User, owner_id)
            assert await vlan_service.delete_vlan(db, vlan_id, owner) is None
            assert await db.get(Vlan, vlan_id) is None
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(ActivityLog).where(
                ActivityLog.user_id.in_([owner_id, other_id])))
            await db.execute(delete(Vlan).where(Vlan.id == vlan_id))
            await db.execute(delete(Olt).where(Olt.id == olt_id))
            await db.execute(delete(User).where(
                User.id.in_([owner_id, other_id])))
            await db.commit()


async def test_pon_max_onus_null_clears_and_zone_null_clears():
    if not await _db_up():
        pytest.skip("Postgres is not terjangkau")
    from app.schemas.olt import PonPortUpdate

    tag = datetime.now(UTC).strftime("%H%M%S%f")
    async with SessionLocal() as db:
        owner = _user(tag + "a")
        db.add(owner)
        await db.flush()
        olt = _olt(tag, owner.id, int(tag[-4:]) % 9000)
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1, max_onus=42)
        zone = Zone(name=f"zone-{tag}", owner_id=owner.id)
        db.add_all([pon, zone])
        await db.flush()
        onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                  serial_number=f"R16A{tag[-6:]}", status="online",
                  zone_id=zone.id)
        db.add(onu)
        await db.commit()
        owner_id, olt_id, pon_id, onu_id, zone_id = (
            owner.id, olt.id, pon.id, onu.id, zone.id)
    try:
        async with SessionLocal() as db:
            owner = await db.get(User, owner_id)
            out = await olt_service.update_pon_port(
                db, olt_id, 1, 1, PonPortUpdate(max_onus=None), owner)
            assert out.max_onus is None
            result = await olt_service.pon_change_zone(
                db, olt_id, 1, 1, PonZoneChange(zone_id=None), owner)
            assert result.updated_onus == 1
            onu = await db.get(Onu, onu_id)
            assert onu.zone_id is None
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(ActivityLog).where(
                ActivityLog.user_id == owner_id))
            await db.execute(delete(Onu).where(Onu.id == onu_id))
            await db.execute(delete(PonPort).where(PonPort.id == pon_id))
            await db.execute(delete(Zone).where(Zone.id == zone_id))
            await db.execute(delete(Olt).where(Olt.id == olt_id))
            await db.execute(delete(User).where(User.id == owner_id))
            await db.commit()
