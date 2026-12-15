"""Putaran 118 area A (API) + B (lapisan data).

A118-1: user_vlan VLAN adalah rujukan nomor ke baris target
translate; jalur tulis kini memvalidasi targetnya ada (global atau
OLT yang sama), mengunci target FOR SHARE, dan delete_vlan
mengunci baris FOR UPDATE sebelum cek pemakaian.

A118-2: pemakaian pool IP global dihitung searmada penuh, bukan
ter-scope pembaca, sehingga next_free_ip is not menawarkan alamat
yang is already used by ONU di luar scope Admin. Pool per-OLT tetap
only membaca irisan OLT-nya.

A118-3: reset_password mengunci baris target seperti update/hapus;
target yang ter-soft-delete after cek visibilitas dibaca 404 dan
dua reset bersamaan terserialisasi.

A118-4: of splitter ber-PON wajib ber-OLT pemilik PON itu.

A118-5: transfer OLT memakai ulang zone pemilik baru berkunci
normalize_master_name (underscore menjadi spasi), satu definisi
dengan get_or_create_zone, not lower() saja.

A118-6: speed profile is not boleh baru menunjuk VLAN OLT yang
belum aktif di device; update yang is not menyentuh rujukan
VLAN is not ditegakkan supaya profile warisan tetap bisa diedit.

B118-1: daftar master (zone, splitter, tipe ONU, preset, user,
pool, ACL, VoIP, speed profile, OLT, VLAN, profil TR-069, tunnel
VPN) berurutan deterministik dengan tiebreaker id.

Tes DB di berkas ini wajib dijalankan di server saat deploy
(Postgres tes lokal is not terjangkau -> skip jujur).
"""

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import delete, select, text
from sqlalchemy.dialects import postgresql

from app.core.db import SessionLocal, engine
from app.core.exceptions import NotFoundError, ValidationAppError
from app.models.activity_log import ActivityLog
from app.models.olt import Olt, PonPort
from app.models.onu import Onu
from app.models.user import User
from app.models.vlan import Vlan
from app.models.zone import Zone
from app.repositories import master_data_repo, olt_repo, onu_repo, user_repo
from app.services import (
    master_data_service,
    network_master_service,
    olt_service,
    speed_profile_service,
    user_service,
    vlan_service,
)


async def _require_db() -> None:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception:
        pytest.skip("Postgres is not terjangkau")


def _tag() -> str:
    return uuid.uuid4().hex[:8]


def _sql(stmt) -> str:
    return str(stmt.compile(dialect=postgresql.dialect()))


# ---------------------------------------------------------------- A118-1

class _ScalarDb:
    def __init__(self, value):
        self.value = value
        self.stmts = []

    async def scalar(self, stmt):
        self.stmts.append(stmt)
        return self.value


@pytest.mark.asyncio
async def test_user_vlan_target_tidak_ada_ditolak():
    db = _ScalarDb(None)
    with pytest.raises(ValidationAppError):
        await vlan_service._validate_user_vlan_target(db, 5, 100, 200)


@pytest.mark.asyncio
async def test_user_vlan_sama_dengan_sendiri_dan_kosong_lolos():
    db = _ScalarDb(None)
    await vlan_service._validate_user_vlan_target(db, 5, 100, 100)
    await vlan_service._validate_user_vlan_target(db, 5, 100, None)
    assert db.stmts == []


@pytest.mark.asyncio
async def test_user_vlan_global_hanya_menunjuk_target_global(monkeypatch):
    db = _ScalarDb(77)
    monkeypatch.setattr(onu_repo, "lock_vlan_share",
                        AsyncMock(return_value=SimpleNamespace(id=77, is_active=True)))
    await vlan_service._validate_user_vlan_target(db, None, 100, 200)
    sql = _sql(db.stmts[0])
    assert "olt_id IS NULL" in sql


@pytest.mark.asyncio
async def test_user_vlan_target_terkunci_share(monkeypatch):
    db = _ScalarDb(77)
    lock = AsyncMock(return_value=None)
    monkeypatch.setattr(onu_repo, "lock_vlan_share", lock)
    with pytest.raises(ValidationAppError):
        await vlan_service._validate_user_vlan_target(db, 5, 100, 200)
    lock.assert_awaited_once()


@pytest.mark.asyncio
async def test_user_vlan_db():
    await _require_db()
    tag = _tag()
    vlan_ids = []
    try:
        async with SessionLocal() as db:
            target = Vlan(olt_id=None, vlan_id=3901, name=f"r118t{tag}",
                          type="internet", is_active=True)
            db.add(target)
            await db.flush()
            vlan_ids.append(target.id)
            # Target global sah untuk VLAN OLT mana pun.
            await vlan_service._validate_user_vlan_target(
                db, 999999, 3902, 3901)
            # Nomor tanpa baris target ditolak.
            with pytest.raises(ValidationAppError):
                await vlan_service._validate_user_vlan_target(
                    db, 999999, 3902, 3903)
            # VLAN global tidak boleh menunjuk target per-OLT.
            owner = User(username=f"r118o{tag}", full_name=tag,
                         password_hash="x", role="admin", is_active=True)
            db.add(owner)
            await db.flush()
            olt = Olt(name=f"r118{tag}", host="10.0.0.1", vendor="zte", model="C320",
                      cli_username="x", cli_password_enc=b"x",
                      snmp_community_enc=b"x", owner_id=owner.id,
                      cli_port=20000 + uuid.uuid4().int % 40000,
                      pon_port_count=2, max_onu_per_port=128)
            db.add(olt)
            await db.flush()
            per_olt = Vlan(olt_id=olt.id, vlan_id=3904, name=f"r118p{tag}",
                           type="internet", is_active=True)
            db.add(per_olt)
            await db.flush()
            vlan_ids.append(per_olt.id)
            with pytest.raises(ValidationAppError):
                await vlan_service._validate_user_vlan_target(
                    db, None, 3905, 3904)
            await db.rollback()
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(Vlan).where(Vlan.id.in_(vlan_ids or [0])))
            await db.execute(delete(Olt).where(Olt.name == f"r118{tag}"))
            await db.execute(delete(User).where(User.username == f"r118o{tag}"))
            await db.commit()


# ---------------------------------------------------------------- A118-2

class _RowsDb:
    def __init__(self):
        self.stmts = []

    async def execute(self, stmt):
        self.stmts.append(stmt)
        return [(1, "10.0.0.5")]


@pytest.mark.asyncio
async def test_onu_ip_rows_fleet_wide_tanpa_scope():
    db = _RowsDb()
    admin = SimpleNamespace(role="admin", id=7, admin_id=None)
    await network_master_service._onu_ip_rows(db, "wan", admin)
    scoped_sql = _sql(db.stmts[0])
    await network_master_service._onu_ip_rows(
        db, "wan", admin, fleet_wide=True)
    fleet_sql = _sql(db.stmts[1])
    assert "IN (SELECT" in scoped_sql.upper()
    assert "IN (SELECT" not in fleet_sql.upper()


@pytest.mark.asyncio
async def test_used_ips_pool_global_fleet_wide(monkeypatch):
    seen = {}

    async def fake_rows(db, kind, user, *, fleet_wide=False, pools=None):
        seen["fleet_wide"] = fleet_wide
        seen["pools"] = pools
        return [(1, "10.0.0.5"), (2, "10.0.0.6")]

    monkeypatch.setattr(network_master_service, "_onu_ip_rows", fake_rows)
    user = SimpleNamespace(role="admin", id=7, admin_id=None)
    pool_g = SimpleNamespace(olt_id=None, cidr="10.0.0.0/24", kind="wan")
    used = await network_master_service._used_ips(None, pool_g, user)
    assert seen["fleet_wide"] is True
    assert len(used) == 2
    pool_a = SimpleNamespace(olt_id=1, cidr="10.0.0.0/24", kind="wan")
    used = await network_master_service._used_ips(None, pool_a, user)
    assert seen["fleet_wide"] is False
    assert len(used) == 1


# ---------------------------------------------------------------- A118-3

@pytest.mark.asyncio
async def test_reset_password_mengunci_target(monkeypatch):
    target = SimpleNamespace(id=42, password_hash="lama",
                             must_change_password=False)
    actor = SimpleNamespace(id=1, role="superadmin")
    monkeypatch.setattr(user_service, "_get",
                        AsyncMock(return_value=(target, None, 0)))
    lock = AsyncMock()
    monkeypatch.setattr(user_service, "_lock_user_rows", lock)
    monkeypatch.setattr(user_service, "log_activity", AsyncMock())
    db = SimpleNamespace(commit=AsyncMock())
    temp = await user_service.reset_password(db, 42, actor)
    lock.assert_awaited_once_with(db, {42}, 42)
    assert temp and target.password_hash != "lama"
    assert target.must_change_password is True


@pytest.mark.asyncio
async def test_reset_password_target_terhapus_404(monkeypatch):
    target = SimpleNamespace(id=42, password_hash="lama",
                             must_change_password=False)
    actor = SimpleNamespace(id=1, role="superadmin")
    monkeypatch.setattr(user_service, "_get",
                        AsyncMock(return_value=(target, None, 0)))
    monkeypatch.setattr(
        user_service, "_lock_user_rows",
        AsyncMock(side_effect=NotFoundError("User 42 not found")))
    db = SimpleNamespace(commit=AsyncMock())
    with pytest.raises(NotFoundError):
        await user_service.reset_password(db, 42, actor)
    assert target.password_hash == "lama"


# ---------------------------------------------------------------- A118-4

class _GetDb:
    def __init__(self, obj):
        self.obj = obj

    async def get(self, model, pk):
        return self.obj

    async def scalar(self, stmt):
        # Putaran 274: _check_refs profil membaca VLAN terkunci
        # FOR SHARE lewat scalar, bukan db.get lagi. Putaran 595:
        # olt_id PON splitter dibaca skalar satu kolom.
        if str(stmt).startswith("SELECT pon_ports.olt_id"):
            return self.obj.olt_id
        return self.obj


@pytest.mark.asyncio
async def test_splitter_pon_tanpa_olt_ditolak(monkeypatch):
    db = _GetDb(SimpleNamespace(id=3, olt_id=7))
    user = SimpleNamespace(role="superadmin", id=1, admin_id=None)
    with pytest.raises(ValidationAppError):
        await master_data_service._check_refs(
            db, {"pon_port_id": 3}, user, None)


@pytest.mark.asyncio
async def test_splitter_pon_dengan_olt_cocok_lolos(monkeypatch):
    db = _GetDb(SimpleNamespace(id=3, olt_id=7))
    monkeypatch.setattr(olt_repo, "exists_active",
                        AsyncMock(return_value=True))
    user = SimpleNamespace(role="superadmin", id=1, admin_id=None)
    await master_data_service._check_refs(
        db, {"olt_id": 7, "pon_port_id": 3}, user, None)


@pytest.mark.asyncio
async def test_splitter_patch_olt_kosong_dengan_pon_ditolak(monkeypatch):
    db = _GetDb(SimpleNamespace(id=3, olt_id=7))
    monkeypatch.setattr(olt_repo, "exists_active",
                        AsyncMock(return_value=True))
    user = SimpleNamespace(role="superadmin", id=1, admin_id=None)
    current = SimpleNamespace(zone_id=None, parent_id=None,
                              olt_id=7, pon_port_id=3)
    with pytest.raises(ValidationAppError):
        await master_data_service._check_refs(
            db, {"olt_id": None}, user, 9, current=current)


# ---------------------------------------------------------------- A118-5

@pytest.mark.asyncio
async def test_transfer_zone_underscore_dipakai_ulang_db():
    await _require_db()
    tag = _tag()
    user_ids, olt_ids, zone_ids, onu_ids, pon_ids = [], [], [], [], []
    try:
        async with SessionLocal() as db:
            old = User(username=f"r118o_{tag}", full_name=tag,
                       password_hash="x", role="admin")
            new = User(username=f"r118n_{tag}", full_name=tag,
                       password_hash="x", role="admin")
            db.add_all([old, new])
            await db.flush()
            user_ids += [old.id, new.id]
            olt = Olt(name=f"r118z{tag}", host="10.0.0.2", vendor="zte", model="C320",
                      cli_username="x", cli_password_enc=b"x",
                      snmp_community_enc=b"x", owner_id=old.id,
                      cli_port=20000 + uuid.uuid4().int % 40000,
                      pon_port_count=2, max_onu_per_port=128)
            db.add(olt)
            await db.flush()
            olt_ids.append(olt.id)
            pon = PonPort(olt_id=olt.id, slot=1, port=1)
            db.add(pon)
            await db.flush()
            pon_ids.append(pon.id)
            zone_old = Zone(owner_id=old.id, name=f"Kecamatan_Selogiri {tag}")
            zone_new = Zone(owner_id=new.id, name=f"Kecamatan Selogiri {tag}")
            db.add_all([zone_old, zone_new])
            await db.flush()
            zone_ids += [zone_old.id, zone_new.id]
            onu = Onu(olt_id=olt.id, pon_port_id=pon.id,
                      serial_number=f"R118{tag}", zone_id=zone_old.id)
            db.add(onu)
            await db.flush()
            onu_ids.append(onu.id)
            await olt_service._transfer_masters(db, olt.id, old.id, new.id)
            await db.flush()
            await db.refresh(onu)
            assert onu.zone_id == zone_new.id
            zones = (await db.execute(
                select(Zone).where(Zone.name.like(f"%{tag}%")))).scalars().all()
            assert len(zones) == 2
            await db.rollback()
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(ActivityLog).where(
                ActivityLog.user_id.in_(user_ids or [0])))
            await db.execute(delete(Onu).where(Onu.id.in_(onu_ids or [0])))
            await db.execute(delete(PonPort).where(PonPort.id.in_(pon_ids or [0])))
            await db.execute(delete(Zone).where(Zone.id.in_(zone_ids or [0])))
            await db.execute(delete(Olt).where(Olt.id.in_(olt_ids or [0])))
            await db.execute(delete(User).where(User.id.in_(user_ids or [0])))
            await db.commit()


# ---------------------------------------------------------------- A118-6

@pytest.mark.asyncio
async def test_speed_profile_vlan_nonaktif_ditolak(monkeypatch):
    db = _GetDb(SimpleNamespace(id=5, olt_id=7, is_active=False))
    monkeypatch.setattr(olt_repo, "exists_active",
                        AsyncMock(return_value=True))
    user = SimpleNamespace(role="superadmin", id=1, admin_id=None)
    with pytest.raises(ValidationAppError):
        await speed_profile_service._check_refs(db, 7, 5, user)


@pytest.mark.asyncio
async def test_speed_profile_vlan_global_dan_warisan_lolos(monkeypatch):
    user = SimpleNamespace(role="superadmin", id=1, admin_id=None)
    monkeypatch.setattr(olt_repo, "exists_active",
                        AsyncMock(return_value=True))
    db = _GetDb(SimpleNamespace(id=5, olt_id=None, is_active=False,
                                type="internet"))
    await speed_profile_service._check_refs(db, 7, 5, user)
    db = _GetDb(SimpleNamespace(id=5, olt_id=7, is_active=False,
                                type="internet"))
    await speed_profile_service._check_refs(
        db, 7, 5, user, enforce_vlan_active=False)


# ---------------------------------------------------------------- B118-1

class _EmptyResult:
    def scalars(self):
        return SimpleNamespace(all=lambda: [])

    def all(self):
        return []

    def __iter__(self):
        return iter([])


class _EmptyDb:
    def __init__(self):
        self.stmts = []

    async def execute(self, stmt):
        self.stmts.append(stmt)
        return _EmptyResult()

    async def scalar(self, stmt):
        self.stmts.append(stmt)
        return None


@pytest.mark.asyncio
async def test_tiebreaker_id_daftar_pool_dan_acl():
    db = _EmptyDb()
    user = SimpleNamespace(role="superadmin", id=1, admin_id=None)
    (await network_master_service.list_ip_pools_page(db, user))[0]
    (await network_master_service.list_acls_page(db, user))[0]
    sqls = [_sql(s) for s in db.stmts]
    assert any("ORDER BY ip_pools.name, ip_pools.id" in s for s in sqls)
    assert any("ORDER BY remote_acls.name, remote_acls.id" in s for s in sqls)


@pytest.mark.asyncio
async def test_tiebreaker_id_daftar_zone_dan_user():
    db = _EmptyDb()
    await master_data_repo.list_zones_with_total(db, 1, None, limit=5000, offset=0)
    user = SimpleNamespace(role="superadmin", id=1, admin_id=None)
    await user_repo.list_visible_with_total(db, user, None, limit=5000, offset=0)
    sqls = [_sql(s) for s in db.stmts]
    assert any("ORDER BY zones.name, zones.id" in s for s in sqls)
    assert any("ORDER BY users.username, users.id" in s for s in sqls)
