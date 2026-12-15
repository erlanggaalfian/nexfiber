"""Putaran 313 backend rotasi A (API) + B (lapisan data).

B313-1: penjaga rujukan nomor VLAN menilai semua baris
bernomor sama, bukan baris efektif. Nomor yang sama bisa
hidup sebagai baris global dan baris per-OLT; klasifikasi
ONU di OLT berbayang mengikuti baris OLT-nya
(effective_vlan_types), tetapi _ensure_unused dan
_ensure_type_change_coherent menghitung ONU di OLT itu
sebagai perujuk baris global, sehingga VLAN global tidak
bisa dihapus/diubah tipe walau tidak ada ONU yang
klasifikasinya bergantung padanya. Probe nomor kini
mengecualikan OLT berbayang, probe user_vlan menilai
target efektif perujuk, _installed_mgmt_onu_count hanya
menghitung ONU yang sumber efektifnya baris ini, dan
_validate_user_vlan_target mengunci baris OLT efektif
lebih dulu daripada baris global ber-id lebih kecil.

A313-1: gerbang pengikatan VLAN primer menilai baris
terpilih saja. Memilih baris global internet bernomor N
pada OLT yang baris N-nya management meloloskan
service-port pelanggan ke VLAN yang sinkron
klasifikasikan management (primer lalu dihitung ulang
menjauh), dan memilih baris global melewati gerbang
egress yang menolak baris OLT-nya. Jalur attached/port
sudah menilai baris efektif (putaran 232); authorize,
set_onu_vlan, dan kedua worker kini sama: penolakan
management dan egress dinilai dari baris efektif OLT
tujuan, dan has_egress baris global berbayang mewarisi
putusan baris OLT-nya.

B313-2: cek tumpang tindih pool IP membaca pool milik OLT
ter-soft-delete. Pool zombie itu disembunyikan daftar
(_scope_filter) dan tidak bisa mengalokasikan apa pun,
tetapi menolak pembuatan pool global baru dengan 409
yang menyebut pool tak terlihat. Cek kini mengecualikan
pool OLT terhapus, pola _scope_filter yang sama.
"""

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, select, text

from app.core.db import SessionLocal, engine
from app.core.exceptions import ConflictError, ValidationAppError
from app.models.activity_log import ActivityLog
from app.models.network_masters import IpPool
from app.models.olt import Olt, PonPort
from app.models.onu import Onu
from app.models.user import User
from app.models.vlan import Vlan
from app.schemas.vlan import VlanUpdate
from app.services import network_master_service as nms
from app.services import onu_service, vlan_service

NOW = datetime(2026, 12, 11, 19, 0, tzinfo=UTC)


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


@pytest.fixture(autouse=True)
async def _require_db():
    if not await _db_up():
        pytest.skip("Postgres unreachable")


def _tag() -> str:
    return uuid.uuid4().hex[:8]


def _num(tag: str, offset: int = 0) -> int:
    # Nomor VLAN khas per tes: baris global unik per nomor,
    # jadi nomor bersama antar tes bisa bertabrakan sisa tes
    # lain di DB tes yang sama.
    return 3000 + int(tag, 16) % 400 + offset


async def _seed_admin(db, tag: str) -> User:
    admin = User(username=f"r313_{tag}", full_name=tag,
                 password_hash="x", role="superadmin", is_active=True)
    db.add(admin)
    await db.flush()
    return admin


async def _seed_olt(db, admin, tag: str, suffix: str,
                    deleted: bool = False):
    olt = Olt(name=f"r313_{tag}{suffix}", host="192.0.2.113",
              vendor="zte", model="C320", cli_username="x",
              cli_password_enc=b"x", snmp_community_enc=b"x",
              owner_id=admin.id, pon_port_count=16,
              cli_port=35000 + int(tag, 16) % 8000 + len(suffix),
              deleted_at=NOW if deleted else None)
    db.add(olt)
    await db.flush()
    pon = PonPort(olt_id=olt.id, slot=1, port=1)
    db.add(pon)
    await db.flush()
    return olt, pon


async def _seed_onu(db, olt, pon, tag: str, suffix: str, **kw) -> Onu:
    onu = Onu(olt_id=olt.id, pon_port_id=pon.id,
              serial_number=f"ZTEG{tag.upper()}{suffix}", **kw)
    db.add(onu)
    await db.flush()
    return onu


async def _seed_vlan(db, tag: str, suffix: str, number: int,
                     olt_id=None, type_: str = "internet", **kw) -> Vlan:
    vlan = Vlan(olt_id=olt_id, vlan_id=number,
                name=f"r313_{tag}{suffix}", type=type_, **kw)
    db.add(vlan)
    await db.flush()
    return vlan


async def _cleanup(tag: str):
    async with SessionLocal() as db:
        olt_ids = list((await db.execute(
            select(Olt.id).where(
                Olt.name.like(f"r313_{tag}%")))).scalars())
        user_ids = list((await db.execute(
            select(User.id).where(
                User.username.like(f"r313_{tag}%")))).scalars())
        await db.execute(delete(Onu).where(
            Onu.olt_id.in_(olt_ids or [0])))
        await db.execute(delete(Vlan).where(
            Vlan.name.like(f"r313_{tag}%")))
        await db.execute(delete(IpPool).where(
            IpPool.name.like(f"r313_{tag}%")))
        await db.execute(delete(ActivityLog).where(
            ActivityLog.olt_id.in_(olt_ids or [0])))
        await db.execute(delete(ActivityLog).where(
            ActivityLog.user_id.in_(user_ids or [0])))
        await db.execute(delete(PonPort).where(
            PonPort.olt_id.in_(olt_ids or [0])))
        await db.execute(delete(Olt).where(
            Olt.id.in_(olt_ids or [0])))
        await db.execute(delete(User).where(
            User.id.in_(user_ids or [0])))
        await db.commit()


# --- B313-1: hapus/ubah tipe VLAN global vs OLT berbayang -------------------

async def test_b313_1_hapus_global_lolos_di_olt_berbayang():
    tag = _tag()
    number = _num(tag)
    try:
        async with SessionLocal() as db:
            admin = await _seed_admin(db, tag)
            olt, pon = await _seed_olt(db, admin, tag, "a")
            own = await _seed_vlan(db, tag, "own", number, olt_id=olt.id)
            glob = await _seed_vlan(db, tag, "glob", number)
            await _seed_onu(
                db, olt, pon, tag, "A", vlan_id=own.id,
                service_vlan_ids=[number], wan_vlan=number,
                port_configs={"1": {"mode": "access",
                                    "vlan_id": number}})
            await db.commit()
            # Satu-satunya perujuk nomor berada di OLT yang
            # master efektifnya baris OLT sendiri: hapus
            # global tidak mengubah klasifikasi ONU itu.
            job_id = await vlan_service.delete_vlan(db, glob.id, admin)
            assert job_id is None
            assert await db.get(Vlan, glob.id) is None
            assert await db.get(Vlan, own.id) is not None
    finally:
        await _cleanup(tag)


async def test_b313_1_hapus_global_tetap_409_di_olt_tak_berbayang():
    tag = _tag()
    number = _num(tag)
    try:
        async with SessionLocal() as db:
            admin = await _seed_admin(db, tag)
            olt, pon = await _seed_olt(db, admin, tag, "a")
            glob = await _seed_vlan(db, tag, "glob", number)
            await _seed_onu(db, olt, pon, tag, "A",
                            service_vlan_ids=[number])
            await db.commit()
            # Tanpa baris OLT sendiri, baris global adalah
            # master efektif ONU itu: penjaga tidak melemah.
            with pytest.raises(ConflictError):
                await vlan_service.delete_vlan(db, glob.id, admin)
    finally:
        await _cleanup(tag)


async def test_b313_1_ubah_tipe_global_ke_management_lolos_berbayang():
    tag = _tag()
    number = _num(tag)
    try:
        async with SessionLocal() as db:
            admin = await _seed_admin(db, tag)
            olt, pon = await _seed_olt(db, admin, tag, "a")
            own = await _seed_vlan(db, tag, "own", number, olt_id=olt.id)
            glob = await _seed_vlan(db, tag, "glob", number)
            await _seed_onu(
                db, olt, pon, tag, "A", vlan_id=own.id,
                service_vlan_ids=[number], wan_vlan=number)
            await db.commit()
            out = await vlan_service.update_vlan(
                db, glob.id, VlanUpdate(type="management"), admin)
            assert out.type == "management"
            # Primer ONU tetap baris OLT-nya: klasifikasi
            # efektifnya tidak berubah oleh tipe global.
            onu = (await db.execute(select(Onu).where(
                Onu.olt_id == olt.id))).scalar_one()
            assert onu.vlan_id == own.id
    finally:
        await _cleanup(tag)


async def test_b313_1_ubah_tipe_global_ke_management_tetap_409_tak_berbayang():
    tag = _tag()
    number = _num(tag)
    try:
        async with SessionLocal() as db:
            admin = await _seed_admin(db, tag)
            olt, pon = await _seed_olt(db, admin, tag, "a")
            glob = await _seed_vlan(db, tag, "glob", number)
            await _seed_onu(db, olt, pon, tag, "A",
                            service_vlan_ids=[number], wan_vlan=number)
            await db.commit()
            with pytest.raises(ConflictError):
                await vlan_service.update_vlan(
                    db, glob.id, VlanUpdate(type="management"), admin)
    finally:
        await _cleanup(tag)


async def test_b313_1_installed_mgmt_dihitung_dari_baris_efektif():
    tag = _tag()
    number = _num(tag)
    try:
        async with SessionLocal() as db:
            admin = await _seed_admin(db, tag)
            olt, pon = await _seed_olt(db, admin, tag, "a")
            own = await _seed_vlan(db, tag, "own", number,
                                   olt_id=olt.id, type_="management")
            glob = await _seed_vlan(db, tag, "glob", number,
                                    type_="management")
            await _seed_onu(db, olt, pon, tag, "A",
                            service_vlan_ids=[number],
                            mgmt_ip_mode="dhcp")
            await db.commit()
            # VLAN manajemen terpasang ONU itu bersumber
            # baris OLT, bukan baris global bernomor sama.
            assert await vlan_service._installed_mgmt_onu_count(
                db, glob, vlan_service._vlan_onu_scope(glob)) == 0
            assert await vlan_service._installed_mgmt_onu_count(
                db, own, vlan_service._vlan_onu_scope(own)) == 1
            # Mengubah baris global meninggalkan management
            # karena itu tidak terhalang ONU tersebut.
            out = await vlan_service.update_vlan(
                db, glob.id, VlanUpdate(type="internet"), admin)
            assert out.type == "internet"
    finally:
        await _cleanup(tag)


async def test_b313_1_user_vlan_target_mengunci_baris_olt_efektif(monkeypatch):
    tag = _tag()
    number = _num(tag)
    try:
        async with SessionLocal() as db:
            admin = await _seed_admin(db, tag)
            olt, _pon = await _seed_olt(db, admin, tag, "a")
            # Baris global dibuat lebih dulu (id lebih kecil).
            glob = await _seed_vlan(db, tag, "glob", number)
            own = await _seed_vlan(db, tag, "own", number, olt_id=olt.id)
            await db.commit()
            locked: list[int] = []

            async def fake_lock(_db, vlan_id):
                locked.append(int(vlan_id))
                return SimpleNamespace(is_active=True)

            monkeypatch.setattr(
                vlan_service.onu_repo, "lock_vlan_share", fake_lock)
            await vlan_service._validate_user_vlan_target(
                db, olt.id, number + 1, number)
            assert locked == [own.id]
            assert glob.id < own.id
    finally:
        await _cleanup(tag)


async def test_b313_1_user_vlan_perujuk_berbayang_tidak_menahan_global():
    tag = _tag()
    target = _num(tag)
    referencer = _num(tag, 1)
    try:
        async with SessionLocal() as db:
            admin = await _seed_admin(db, tag)
            olt, _pon = await _seed_olt(db, admin, tag, "a")
            glob = await _seed_vlan(db, tag, "glob", target)
            own = await _seed_vlan(db, tag, "own", target, olt_id=olt.id)
            await _seed_vlan(db, tag, "ref", referencer, olt_id=olt.id,
                             tag_action="translate", user_vlan=target)
            await db.commit()
            own_id, glob_id = own.id, glob.id
            # Target efektif perujuk adalah baris OLT-nya:
            # hapus baris OLT ditolak, hapus global lolos.
            with pytest.raises(ConflictError):
                await vlan_service.delete_vlan(db, own_id, admin)
            await db.rollback()
            await db.refresh(admin)
            assert await vlan_service.delete_vlan(
                db, glob_id, admin) is None
    finally:
        await _cleanup(tag)


# --- A313-1: pengikatan primer menilai baris efektif ------------------------

async def test_a313_1_set_vlan_global_ditolak_bila_baris_olt_management():
    tag = _tag()
    number = _num(tag)
    try:
        async with SessionLocal() as db:
            admin = await _seed_admin(db, tag)
            olt, pon = await _seed_olt(db, admin, tag, "a")
            await _seed_vlan(db, tag, "own", number, olt_id=olt.id,
                             type_="management")
            glob = await _seed_vlan(db, tag, "glob", number)
            onu = await _seed_onu(db, olt, pon, tag, "A")
            await db.commit()
            # Memilih baris global internet tidak boleh
            # meloloskan primer ke VLAN yang efektifnya
            # management pada OLT ini.
            with pytest.raises(ValidationAppError,
                               match="management VLAN"):
                await onu_service._validate_job_payload(
                    db, onu, "set_onu_vlan", {"vlan_id": glob.id})
    finally:
        await _cleanup(tag)


async def test_a313_1_set_vlan_global_lolos_tanpa_bayangan():
    tag = _tag()
    number = _num(tag)
    try:
        async with SessionLocal() as db:
            admin = await _seed_admin(db, tag)
            olt, pon = await _seed_olt(db, admin, tag, "a")
            glob = await _seed_vlan(db, tag, "glob", number)
            onu = await _seed_onu(db, olt, pon, tag, "A")
            await db.commit()
            await onu_service._validate_job_payload(
                db, onu, "set_onu_vlan", {"vlan_id": glob.id})
    finally:
        await _cleanup(tag)


async def test_a313_1_egress_global_dinilai_dari_baris_olt():
    tag = _tag()
    number = _num(tag)
    try:
        async with SessionLocal() as db:
            admin = await _seed_admin(db, tag)
            olt, _pon = await _seed_olt(db, admin, tag, "a")
            own = await _seed_vlan(db, tag, "own", number, olt_id=olt.id)
            glob = await _seed_vlan(db, tag, "glob", number)
            await db.commit()
            # Baris OLT belum punya port uplink/bukti: memilih
            # baris global tidak melewati gerbang egress.
            with pytest.raises(ValidationAppError,
                               match="no uplink port"):
                await onu_service.require_vlan_egress(db, glob, olt.id)
            verdict = await onu_service.vlan_egress_map(
                db, [glob, own], target_olt_id=olt.id)
            assert verdict[glob.id] is False
            assert verdict[own.id] is False
            own.uplink_ports = {"xgei_1/1/1": "tagged"}
            await db.commit()
            await onu_service.require_vlan_egress(db, glob, olt.id)
            verdict = await onu_service.vlan_egress_map(
                db, [glob, own], target_olt_id=olt.id)
            assert verdict[glob.id] is True
    finally:
        await _cleanup(tag)


# --- B313-2: pool zombie tidak menolak pool baru -----------------------------

async def test_b313_2_pool_olt_terhapus_tidak_menolak_pool_baru():
    tag = _tag()
    third = int(tag, 16) % 200 + 20
    cidr = f"10.99.{third}.0/24"
    overlap = f"10.99.{third}.128/25"
    try:
        async with SessionLocal() as db:
            admin = await _seed_admin(db, tag)
            dead, _pon = await _seed_olt(db, admin, tag, "dead",
                                         deleted=True)
            db.add(IpPool(name=f"r313_{tag}zombie", cidr=cidr,
                          kind="management", olt_id=dead.id))
            await db.commit()
            # Pool zombie tidak terlihat dan tidak bisa
            # mengalokasi: pool global baru di CIDR yang sama
            # tidak ditolak karenanya.
            await nms._check_pool_overlap(
                db, kind="management", cidr=overlap, olt_id=None)
            live, _pon2 = await _seed_olt(db, admin, tag, "live")
            db.add(IpPool(name=f"r313_{tag}live", cidr=cidr,
                          kind="management", olt_id=live.id))
            await db.commit()
            # Pool OLT hidup tetap domain alokasi bersama
            # pool global (putaran 304 A4).
            with pytest.raises(ConflictError):
                await nms._check_pool_overlap(
                    db, kind="management", cidr=overlap, olt_id=None)
    finally:
        await _cleanup(tag)
