"""Putaran 178 (rotasi B lapisan data) — tes DB.

B178-2: pakai-ulang of splitter on transfer OLT is not memeriksa
port terpakai dan kapasitas target, sehingga transfer gagal 409
generik dari indeks unik or ONU berakhir di atas kapasitas.
B178-3: edit info memasang of splitter tanpa port melewati batas
keras kapasitas.
B178-4: get_or_create_zone._find memilih zone tanpa urutan
deterministik di atas predikat yang lebih kasar dari indeks unik.
B178-5: sentinel optik only membersihkan Rx; Tx/temperature/tegangan/
arus bias basi bertahan dengan cap sinkron segar.
"""

import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, select, text

from app.core.db import SessionLocal, engine
from app.core.exceptions import ConflictError, ValidationAppError
from app.drivers.types import OpticalSample
from app.models.activity_log import ActivityLog
from app.models.olt import Olt, PonPort
from app.models.onu import Onu, OnuSignalHistory
from app.models.splitter import Splitter
from app.models.user import User
from app.models.zone import Zone
from app.schemas.onu import OnuInfoBody
from app.services import master_data_service, olt_service, onu_service, sync_service


async def _require_db():
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception:
        pytest.skip("Postgres is not terjangkau")


def _tag():
    return uuid.uuid4().hex[:8]


def _user(tag, suffix):
    return User(username=f"t178{suffix}_{tag}", full_name=tag,
                password_hash="x", role="admin")


def _olt(tag, owner_id, suffix=""):
    return Olt(name=f"t178{suffix}_{tag}", host="192.0.2.60", vendor="zte",
               model="C320", cli_username="x", cli_password_enc=b"x",
               snmp_community_enc=b"x", owner_id=owner_id,
               cli_port=26000 + (int(tag, 16)
                                 + sum(map(ord, suffix)) * 977) % 8000,
               pon_port_count=2, max_onu_per_port=128)


async def _cleanup(user_ids=(), olt_ids=(), zone_ids=(), splitter_ids=()):
    async with SessionLocal() as db:
        if user_ids:
            await db.execute(delete(ActivityLog).where(
                ActivityLog.user_id.in_(list(user_ids))))
        if olt_ids:
            onu_ids = (await db.execute(select(Onu.id).where(
                Onu.olt_id.in_(list(olt_ids))))).scalars().all()
            if onu_ids:
                await db.execute(delete(ActivityLog).where(
                    ActivityLog.onu_id.in_(onu_ids)))
                await db.execute(delete(OnuSignalHistory).where(
                    OnuSignalHistory.onu_id.in_(onu_ids)))
            await db.execute(delete(Onu).where(
                Onu.olt_id.in_(list(olt_ids))))
            await db.execute(delete(PonPort).where(
                PonPort.olt_id.in_(list(olt_ids))))
        if splitter_ids:
            await db.execute(delete(Splitter).where(
                Splitter.id.in_(list(splitter_ids))))
        if zone_ids:
            await db.execute(delete(Zone).where(
                Zone.id.in_(list(zone_ids))))
        if olt_ids:
            await db.execute(delete(Olt).where(
                Olt.id.in_(list(olt_ids))))
        if user_ids:
            await db.execute(delete(User).where(
                User.id.in_(list(user_ids))))
        await db.commit()


# --- B178-2: transfer splitter pakai-ulang harus muat --------------------

async def _transfer_fixture(tag, *, target_capacity, target_port_used):
    """OLT pemilik lama ber-ONU port 3 di of splitter bersama manual;
    pemilik baru punya of splitter seidentitas di zone remap."""
    async with SessionLocal() as db:
        old, new = _user(tag, "o"), _user(tag, "n")
        db.add_all([old, new])
        await db.flush()
        olt = _olt(tag, old.id)
        olt_other = _olt(tag, old.id, "x")
        olt_new = _olt(tag, new.id, "y")
        db.add_all([olt, olt_other, olt_new])
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        pon_other = PonPort(olt_id=olt_other.id, slot=1, port=1)
        pon_new = PonPort(olt_id=olt_new.id, slot=1, port=1)
        db.add_all([pon, pon_other, pon_new])
        await db.flush()
        zone_old = Zone(owner_id=old.id, name=f"Zone {tag}")
        zone_new = Zone(owner_id=new.id, name=f"Zone {tag}")
        db.add_all([zone_old, zone_new])
        await db.flush()
        shared = Splitter(zone_id=zone_old.id, name=f"ODP {tag}",
                          type="odp", ratio="1:8", capacity=8)
        # Ratio mengikuti kapasitas (putaran 181: pasangan
        # ratio/capacity ditegakkan constraint DB).
        target = Splitter(zone_id=zone_new.id, name=f"ODP {tag}",
                          type="odp", ratio=f"1:{target_capacity}",
                          capacity=target_capacity)
        db.add_all([shared, target])
        await db.flush()
        moving = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                     serial_number=f"T178{tag}M", zone_id=zone_old.id,
                     splitter_id=shared.id, splitter_port=3)
        staying = Onu(olt_id=olt_other.id, pon_port_id=pon_other.id,
                      onu_index=1, serial_number=f"T178{tag}S",
                      zone_id=zone_old.id, splitter_id=shared.id,
                      splitter_port=4)
        db.add_all([moving, staying])
        await db.flush()
        if target_port_used:
            db.add(Onu(olt_id=olt_new.id, pon_port_id=pon_new.id,
                       onu_index=1, serial_number=f"T178{tag}T",
                       zone_id=zone_new.id, splitter_id=target.id,
                       splitter_port=3))
            await db.flush()
        ids = SimpleNamespace(
            old=old.id, new=new.id, olt=olt.id,
            olts=[olt.id, olt_other.id, olt_new.id],
            zones=[zone_old.id, zone_new.id],
            splitters=[shared.id, target.id],
            moving=moving.id, target=target.id)
        await db.commit()
        return ids


async def test_b178_transfer_reuse_port_bentrok_ditolak_jelas():
    await _require_db()
    tag = _tag()
    ids = await _transfer_fixture(tag, target_capacity=8,
                                  target_port_used=True)
    try:
        async with SessionLocal() as db:
            with pytest.raises(ConflictError, match="ODP"):
                await olt_service._transfer_masters(
                    db, ids.olt, ids.old, ids.new)
            await db.rollback()
    finally:
        await _cleanup([ids.old, ids.new], ids.olts, ids.zones,
                       ids.splitters)


async def test_b178_transfer_reuse_di_atas_kapasitas_ditolak():
    await _require_db()
    tag = _tag()
    ids = await _transfer_fixture(tag, target_capacity=2,
                                  target_port_used=False)
    try:
        async with SessionLocal() as db:
            with pytest.raises(ConflictError, match="ODP"):
                await olt_service._transfer_masters(
                    db, ids.olt, ids.old, ids.new)
            await db.rollback()
    finally:
        await _cleanup([ids.old, ids.new], ids.olts, ids.zones,
                       ids.splitters)


async def test_b178_transfer_reuse_muat_tetap_jalan():
    await _require_db()
    tag = _tag()
    ids = await _transfer_fixture(tag, target_capacity=8,
                                  target_port_used=False)
    try:
        async with SessionLocal() as db:
            await olt_service._transfer_masters(db, ids.olt, ids.old,
                                                ids.new)
            await db.flush()
            moving = await db.get(Onu, ids.moving)
            assert moving.splitter_id == ids.target
            assert moving.splitter_port == 3
            await db.rollback()
    finally:
        await _cleanup([ids.old, ids.new], ids.olts, ids.zones,
                       ids.splitters)


# --- B178-3: edit info memasang splitter penuh tanpa port -----------------

async def test_b178_update_info_splitter_penuh_ditolak():
    await _require_db()
    tag = _tag()
    async with SessionLocal() as db:
        user = _user(tag, "u")
        db.add(user)
        await db.flush()
        olt = _olt(tag, user.id)
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        db.add(pon)
        await db.flush()
        zone = Zone(owner_id=user.id, name=f"Zone {tag}")
        db.add(zone)
        await db.flush()
        splitter = Splitter(zone_id=zone.id, name=f"ODP {tag}",
                            type="odp", ratio="1:2", capacity=2)
        db.add(splitter)
        await db.flush()
        onus = [Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=n,
                    serial_number=f"T178{tag}{n}", zone_id=zone.id,
                    splitter_id=splitter.id, splitter_port=n)
                for n in (1, 2)]
        third = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=3,
                    serial_number=f"T178{tag}3", zone_id=zone.id)
        db.add_all([*onus, third])
        await db.flush()
        ids = ([user.id], [olt.id], [zone.id], [splitter.id])
        try:
            actor = SimpleNamespace(id=user.id, role="admin",
                                    admin_id=None)
            with pytest.raises(ConflictError, match="capacity"):
                await onu_service._update_info_onu(
                    db, third, OnuInfoBody(splitter_id=splitter.id),
                    actor)
            await db.rollback()
        finally:
            await _cleanup(*ids)


# --- B178-4: zone _find deterministik -------------------------------------

async def test_b178_get_or_create_zone_pilihan_stabil():
    await _require_db()
    tag = _tag()
    async with SessionLocal() as db:
        user = _user(tag, "z")
        db.add(user)
        await db.flush()
        z_space = Zone(owner_id=user.id, name=f"Kecamatan Selogiri {tag}")
        z_under = Zone(owner_id=user.id, name=f"Kecamatan_Selogiri {tag}")
        db.add_all([z_space, z_under])
        await db.flush()
        ids = ([user.id], [], [z_space.id, z_under.id], [])
        try:
            found = await master_data_service.get_or_create_zone(
                db, user.id, f"kecamatan_selogiri {tag}")
            # Id terkecil menang, sama dengan jalur transfer.
            assert found.id == min(z_space.id, z_under.id)
            await db.rollback()
        finally:
            await _cleanup(*ids)


# --- B178-5: sentinel optik membersihkan Tx dan kawan-kawannya ------------

class _OpticalDriver178:
    def __init__(self, samples):
        self.samples = samples

    async def fetch_optical(self, slot, port):
        return self.samples


async def test_b178_sentinel_membersihkan_tx_suhu_tegangan_arus():
    await _require_db()
    tag = _tag()
    async with SessionLocal() as db:
        user = _user(tag, "s")
        db.add(user)
        await db.flush()
        olt = _olt(tag, user.id)
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        db.add(pon)
        await db.flush()
        onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                  serial_number=f"T178{tag}1", status="online",
                  config_state="success", rx_power_dbm=-21.0,
                  tx_power_dbm=2.0, olt_rx_power_dbm=-23.0,
                  temperature_c=45.0, voltage_v=3.3,
                  bias_current_ma=12.0)
        db.add(onu)
        await db.commit()
        ids = ([user.id], [olt.id], [], [])
        onu_id, olt_id = onu.id, olt.id
    try:
        # Siklus berikut: Rx terbaca berubah, Tx/temperature/tegangan/
        # arus tidak dilaporkan device (None).
        samples = [OpticalSample(slot=1, port=1, onu_id=1,
                                 rx_power_dbm=-22.0, tx_power_dbm=None,
                                 olt_rx_power_dbm=-24.0,
                                 temperature_c=None, voltage_v=None,
                                 bias_current_ma=None)]
        async with SessionLocal() as db:
            olt = await db.get(Olt, olt_id)
            await sync_service.sync_onu_optical(
                db, olt, _OpticalDriver178(samples))
            await db.commit()
        async with SessionLocal() as db:
            onu = await db.get(Onu, onu_id)
            assert float(onu.rx_power_dbm) == -22.0
            assert onu.tx_power_dbm is None
            assert onu.temperature_c is None
            assert onu.voltage_v is None
            assert onu.bias_current_ma is None
    finally:
        await _cleanup(*ids)
