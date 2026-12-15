"""Putaran 76 (rotasi backend A API + B lapisan data).

- A1 Gerbang role service list_users: role di luar enum users.role
  is rejected 422 di pintu masuk service sebelum query dieksekusi
  (sebelumnya diteruskan ke perbandingan kolom enum Postgres dan
  meledak DataError bagi pemanggil non-router; string kosong lolos
  sebagai tanpa saringan diam-diam).
- B1 Guard rujukan VLAN (_ensure_unused) melengkapi tiga rujukan
  nomor VLAN yang sebelumnya lolos: profil TR-069 mgmt_vlan, baris
  VLAN lain yang menunjuk nomor ini sebagai user_vlan, dan ikatan
  VLAN on konfigurasi port ONU (port_configs vlan_id /
  allowed_vlans). Guard yang sama menjaga hapus VLAN, perubahan
  tipe VLAN, dan cek ulang worker push_delete.

Tes DB nyata skip bila Postgres mati (pola putaran sebelumnya).
"""

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, select, text

from app.core.db import SessionLocal, engine
from app.core.exceptions import ConflictError, ValidationAppError
from app.models.activity_log import ActivityLog
from app.models.job import Job
from app.models.olt import Olt, PonPort
from app.models.onu import Onu
from app.models.tr069 import Tr069Profile
from app.models.user import User
from app.models.vlan import Vlan
from app.schemas.vlan import VlanUpdate
from app.services import user_service, vlan_service


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


# --- A1: gerbang role list_users --------------------------------------------


class _ExplodingDb:
    """DB palsu yang meledak bila disentuh: gerbang must be menolak
    sebelum query apa pun dieksekusi."""

    def __init__(self):
        self.touched = []

    async def execute(self, *args, **kwargs):
        self.touched.append("execute")
        raise AssertionError("execute is not boleh terpanggil")

    async def scalar(self, *args, **kwargs):
        self.touched.append("scalar")
        raise AssertionError("scalar is not boleh terpanggil")


def _viewer() -> User:
    return User(id=1, username="r76", full_name="R76",
                password_hash="x", role="superadmin")


@pytest.mark.parametrize("role", ["", "root", "ADMIN", "super", "admin "])
async def test_list_users_role_asing_ditolak_422_tanpa_db(role):
    db = _ExplodingDb()
    with pytest.raises(ValidationAppError):
        (await user_service.list_users_page(db, _viewer(), role))[0]
    assert db.touched == []


class _EmptyDb:
    async def execute(self, *args, **kwargs):
        return []


@pytest.mark.parametrize("role", [None, "superadmin", "admin", "user"])
async def test_list_users_role_sah_melewati_gerbang(role):
    assert (await user_service.list_users_page(_EmptyDb(), _viewer(), role))[0] == []


# --- B1: guard rujukan VLAN ---------------------------------------------------


async def _seed(tag: str):
    async with SessionLocal() as db:
        admin = User(username=f"r76_{tag}", full_name=tag,
                     password_hash="x", role="superadmin")
        db.add(admin)
        await db.flush()
        olt = Olt(name=f"r76_{tag}", host="192.0.2.76", vendor="zte",
                  model="C320", cli_username="x", cli_password_enc=b"x",
                  snmp_community_enc=b"x", owner_id=admin.id,
                  pon_port_count=16,
                  cli_port=31000 + int(tag, 16) % 15000)
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        db.add(pon)
        await db.flush()
        await db.commit()
    return SimpleNamespace(admin=admin, olt=olt, pon=pon)


async def _cleanup(ids) -> None:
    async with SessionLocal() as db:
        await db.execute(delete(ActivityLog).where(
            (ActivityLog.user_id == ids.admin.id)
            | (ActivityLog.olt_id == ids.olt.id)))
        await db.execute(delete(Job).where(Job.olt_id == ids.olt.id))
        await db.execute(delete(Onu).where(Onu.olt_id == ids.olt.id))
        await db.execute(delete(Vlan).where(Vlan.olt_id == ids.olt.id))
        await db.execute(delete(Vlan).where(
            Vlan.name.like(f"r76-{ids.admin.id}-%")))
        await db.execute(delete(Tr069Profile).where(
            Tr069Profile.name.like(f"r76-{ids.admin.id}-%")))
        await db.execute(delete(PonPort).where(PonPort.olt_id == ids.olt.id))
        await db.execute(delete(Olt).where(Olt.id == ids.olt.id))
        await db.execute(delete(User).where(User.id == ids.admin.id))
        await db.commit()


async def _add_vlan(db, ids, vlan_id: int, *, olt_id="olt", type="internet",
                    user_vlan=None, suffix=""):
    vlan = Vlan(
        olt_id=ids.olt.id if olt_id == "olt" else None,
        vlan_id=vlan_id,
        name=f"r76-{ids.admin.id}-{vlan_id}{suffix}",
        type=type, user_vlan=user_vlan, is_active=True,
        # Pasangan tag_action/user_vlan satu kesatuan (putaran
        # 187): baris ber-user_vlan adalah baris translate.
        tag_action="translate" if user_vlan is not None else "tag")
    db.add(vlan)
    await db.flush()
    return vlan


async def _add_onu(db, ids, tag: str, *, port_configs=None, deleted=False):
    onu = Onu(olt_id=ids.olt.id, pon_port_id=ids.pon.id,
              serial_number=f"R76{tag.upper()}",
              port_configs=port_configs,
              deleted_at=datetime.now(UTC) if deleted else None)
    db.add(onu)
    await db.flush()
    return onu


async def test_hapus_vlan_dirujuk_profil_tr069_ditolak():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    ids = await _seed(tag)
    try:
        async with SessionLocal() as db:
            vlan = await _add_vlan(db, ids, 100, type="management")
            db.add(Tr069Profile(
                name=f"r76-{ids.admin.id}-acs",
                acs_url="http://acs.example.invalid:7547",
                mgmt_vlan=100))
            await db.commit()
            admin = await db.get(User, ids.admin.id)
            with pytest.raises(ConflictError, match="TR-069"):
                await vlan_service.delete_vlan(db, vlan.id, admin)
            # Baris tetap ada: guard menolak sebelum job hapus dibuat.
            assert await db.get(Vlan, vlan.id) is not None
    finally:
        await _cleanup(ids)


async def test_ubah_tipe_vlan_dirujuk_profil_tr069_ditolak():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    ids = await _seed(tag)
    try:
        async with SessionLocal() as db:
            vlan = await _add_vlan(db, ids, 101, type="management")
            db.add(Tr069Profile(
                name=f"r76-{ids.admin.id}-acs",
                acs_url="http://acs.example.invalid:7547",
                mgmt_vlan=101))
            await db.commit()
            admin = await db.get(User, ids.admin.id)
            with pytest.raises(ConflictError, match="TR-069"):
                await vlan_service.update_vlan(
                    db, vlan.id, VlanUpdate(type="internet"), admin)
            fresh = await db.get(Vlan, vlan.id)
            assert fresh.type == "management"
    finally:
        await _cleanup(ids)


async def test_hapus_vlan_target_user_vlan_ditolak():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    ids = await _seed(tag)
    try:
        async with SessionLocal() as db:
            target = await _add_vlan(db, ids, 200)
            await _add_vlan(db, ids, 201, user_vlan=200,
                            suffix="-translate")
            await db.commit()
            admin = await db.get(User, ids.admin.id)
            with pytest.raises(ConflictError, match="user VLAN"):
                await vlan_service.delete_vlan(db, target.id, admin)
    finally:
        await _cleanup(ids)


async def test_hapus_vlan_terikat_port_configs_ditolak():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    ids = await _seed(tag)
    try:
        async with SessionLocal() as db:
            vlan_access = await _add_vlan(db, ids, 300)
            vlan_trunk = await _add_vlan(db, ids, 301)
            await _add_onu(db, ids, tag, port_configs={
                "eth": {"1": {"enabled": True, "mode": "access",
                              "vlan_id": 300, "allowed_vlans": [],
                              "dhcp": "none"}},
                "wifi": {"1": {"enabled": True, "mode": "trunk",
                               "vlan_id": None, "allowed_vlans": [301],
                               "ssid": "uji", "auth_mode": "wpa2"}},
            })
            await db.commit()
            admin = await db.get(User, ids.admin.id)
            with pytest.raises(ConflictError, match="port_configs"):
                await vlan_service.delete_vlan(db, vlan_access.id, admin)
            with pytest.raises(ConflictError, match="port_configs"):
                await vlan_service.delete_vlan(db, vlan_trunk.id, admin)
    finally:
        await _cleanup(ids)


async def test_hapus_vlan_global_rujukan_hanya_onu_terhapus_lolos():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    ids = await _seed(tag)
    try:
        async with SessionLocal() as db:
            vlan = await _add_vlan(db, ids, 302, olt_id=None)
            await _add_onu(db, ids, tag, deleted=True, port_configs={
                "eth": {"1": {"enabled": True, "mode": "access",
                              "vlan_id": 302, "allowed_vlans": [],
                              "dhcp": "none"}},
            })
            await db.commit()
            admin = await db.get(User, ids.admin.id)
            # ONU ter-soft-delete tidak menghalangi: hapus global jalan.
            assert await vlan_service.delete_vlan(db, vlan.id, admin) is None
            assert await db.get(Vlan, vlan.id) is None
    finally:
        await _cleanup(ids)


async def test_hapus_vlan_global_tanpa_rujukan_lolos():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    ids = await _seed(tag)
    try:
        async with SessionLocal() as db:
            vlan = await _add_vlan(db, ids, 400, olt_id=None)
            db.add(Tr069Profile(
                name=f"r76-{ids.admin.id}-acs",
                acs_url="http://acs.example.invalid:7547",
                mgmt_vlan=None))
            await db.commit()
            admin = await db.get(User, ids.admin.id)
            assert await vlan_service.delete_vlan(db, vlan.id, admin) is None
            assert await db.get(Vlan, vlan.id) is None
    finally:
        await _cleanup(ids)


async def test_guard_port_configs_terbatas_olt_vlan():
    # Rujukan port ONU di OLT lain tidak menghalangi VLAN OLT ini:
    # cakupan rujukan nomor mengikuti pola service_vlan_ids/wan_vlan.
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    ids = await _seed(tag)
    try:
        async with SessionLocal() as db:
            vlan = await _add_vlan(db, ids, 500)
            other = Olt(name=f"r76b_{tag}", host="192.0.2.77", vendor="zte",
                        model="C320", cli_username="x",
                        cli_password_enc=b"x", snmp_community_enc=b"x",
                        owner_id=ids.admin.id, pon_port_count=16,
                        cli_port=32000 + int(tag, 16) % 10000)
            db.add(other)
            await db.flush()
            pon2 = PonPort(olt_id=other.id, slot=1, port=1)
            db.add(pon2)
            await db.flush()
            db.add(Onu(olt_id=other.id, pon_port_id=pon2.id,
                       serial_number=f"R76{tag.upper()}B",
                       port_configs={
                           "eth": {"1": {"enabled": True, "mode": "access",
                                         "vlan_id": 500,
                                         "allowed_vlans": [],
                                         "dhcp": "none"}}}))
            await db.commit()
            # Tidak melempar: rujukan berada di OLT lain.
            await vlan_service._ensure_unused(db, vlan)
            await db.execute(delete(Onu).where(Onu.olt_id == other.id))
            await db.execute(delete(PonPort).where(
                PonPort.olt_id == other.id))
            await db.execute(delete(Olt).where(Olt.id == other.id))
            await db.commit()
    finally:
        await _cleanup(ids)
