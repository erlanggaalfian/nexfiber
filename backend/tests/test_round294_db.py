"""Putaran 294 backend B — tes DB balapan dua sesi.

B294-1: probe shared transfer OLT berjalan tanpa kunci master,
jadi penempelan zone asing yang commit di antara probe dan
commit transfer membuat zone berpindah pemilik sementara ONU
tenant lama menempel padanya. Perbaikan: transfer mengunci
splitter/preset/zone semesta FOR UPDATE sebelum probe, jalur
penempelan membaca zone/preset FOR SHARE + populate_existing.

B294-2: validasi keadaan akhir PATCH preset dinilai dari
potret tanpa kunci; dua PATCH bersamaan bisa commit preset
bridging+pppoe yang ditolak validatornya sendiri. Perbaikan:
kunci baris preset FOR UPDATE + populate_existing (pola yang
sama diterapkan ke update_splitter dan kunci splitter
update_info/authorize).

B294-3: buat splitter anak menilai induk tanpa kunci; anak
bisa commit terikat OLT lama sementara induk berpindah.
Perbaikan: kunci induk FOR SHARE sebelum pemeriksaan induk.

B294-4: hitung ulang primer VLAN menimpa hasil sinkron
metadata yang lebih baru. Perbaikan: kunci baris kandidat ONU
FOR UPDATE terurut id sebelum menghitung primer.
"""

import asyncio
import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, select, text

from app.core.db import SessionLocal, engine
from app.core.exceptions import NotFoundError, ValidationAppError
from app.models.activity_log import ActivityLog
from app.models.olt import Olt, PonPort
from app.models.onu import Onu, OnuSignalHistory
from app.models.onu_preset import OnuPreset
from app.models.onu_type import OnuType
from app.models.splitter import Splitter
from app.models.user import User
from app.models.vlan import Vlan
from app.models.zone import Zone
from app.schemas.master_data import OnuPresetPatch, SplitterCreate
from app.schemas.onu import OnuInfoBody
from app.services import master_data_service, olt_service, onu_service, vlan_service


async def _require_db():
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception:
        pytest.skip("Postgres is not terjangkau")


def _tag():
    return uuid.uuid4().hex[:8]


def _user(tag, suffix, role="admin"):
    return User(username=f"t294{suffix}_{tag}", full_name=tag,
                password_hash="x", role=role)


def _olt(tag, owner_id, suffix=""):
    return Olt(name=f"t294{suffix}_{tag}", host="192.0.2.62", vendor="zte",
               model="C320", cli_username="x", cli_password_enc=b"x",
               snmp_community_enc=b"x", owner_id=owner_id,
               cli_port=26000 + (int(tag, 16)
                                 + sum(map(ord, suffix)) * 977) % 8000,
               pon_port_count=2, max_onu_per_port=128)


async def _cleanup(user_ids=(), olt_ids=(), zone_ids=(), splitter_ids=(),
                   preset_ids=(), type_ids=(), vlan_ids=()):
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
        if preset_ids:
            await db.execute(delete(OnuPreset).where(
                OnuPreset.id.in_(list(preset_ids))))
        if splitter_ids:
            await db.execute(delete(Splitter).where(
                Splitter.id.in_(list(splitter_ids))))
        if zone_ids:
            await db.execute(delete(Zone).where(
                Zone.id.in_(list(zone_ids))))
        if vlan_ids:
            await db.execute(delete(Vlan).where(
                Vlan.id.in_(list(vlan_ids))))
        if type_ids:
            await db.execute(delete(OnuType).where(
                OnuType.id.in_(list(type_ids))))
        if olt_ids:
            await db.execute(delete(Olt).where(
                Olt.id.in_(list(olt_ids))))
        if user_ids:
            await db.execute(delete(User).where(
                User.id.in_(list(user_ids))))
        await db.commit()


async def _base(tag):
    """Dua Admin, dua OLT Admin lama, satu zone Admin lama."""
    async with SessionLocal() as db:
        old, new = _user(tag, "o"), _user(tag, "n")
        db.add_all([old, new])
        await db.flush()
        olt1 = _olt(tag, old.id, "1")
        olt2 = _olt(tag, old.id, "2")
        db.add_all([olt1, olt2])
        await db.flush()
        pon1 = PonPort(olt_id=olt1.id, slot=1, port=1)
        pon2 = PonPort(olt_id=olt2.id, slot=1, port=1)
        db.add_all([pon1, pon2])
        await db.flush()
        zone = Zone(owner_id=old.id, name=f"Zone {tag}")
        db.add(zone)
        await db.flush()
        ids = SimpleNamespace(
            old=old.id, new=new.id, olt1=olt1.id, olt2=olt2.id,
            olts=[olt1.id, olt2.id], pon1=pon1.id, pon2=pon2.id,
            zone=zone.id, zones=[zone.id])
        await db.commit()
        return ids


async def test_b294_1_penempelan_zone_asing_tidak_menempel_zone_berpindah():
    await _require_db()
    tag = _tag()
    ids = await _base(tag)
    try:
        async with SessionLocal() as db:
            moving = Onu(olt_id=ids.olt1, pon_port_id=ids.pon1, onu_index=1,
                         serial_number=f"T294{tag}M", zone_id=ids.zone)
            foreign = Onu(olt_id=ids.olt2, pon_port_id=ids.pon2, onu_index=1,
                          serial_number=f"T294{tag}F")
            db.add_all([moving, foreign])
            await db.commit()
            moving_id, foreign_id = moving.id, foreign.id

        async def _attach():
            async with SessionLocal() as db:
                user = await db.get(User, ids.old)
                return await onu_service.update_info_by_id(
                    db, foreign_id, OnuInfoBody(zone_id=ids.zone), user)

        async with SessionLocal() as transfer_db:
            # Transfer memegang kunci zone (kunci yang kini diambil
            # _transfer_masters sebelum probe shared), lalu
            # penempelan asing dimulai di tengah jalan.
            await transfer_db.execute(select(Zone.id).where(
                Zone.id == ids.zone).with_for_update())
            attach_task = asyncio.create_task(_attach())
            await asyncio.sleep(0.5)
            await olt_service._transfer_masters(
                transfer_db, ids.olt1, ids.old, ids.new)
            await transfer_db.commit()

        # Penempelan harus tertolak 404: sesudah menunggu kunci,
        # zone sudah milik Admin baru. Pada kode lama penempelan
        # lolos dari bacaan tanpa kunci dan zone terclone,
        # bukan berpindah.
        with pytest.raises(NotFoundError):
            await attach_task

        async with SessionLocal() as db:
            zone = await db.get(Zone, ids.zone)
            foreign = await db.get(Onu, foreign_id)
            moving = await db.get(Onu, moving_id)
            assert zone.owner_id == ids.new
            assert foreign.zone_id is None
            assert moving.zone_id == ids.zone
    finally:
        await _cleanup(user_ids=[ids.old, ids.new], olt_ids=ids.olts,
                       zone_ids=ids.zones)


async def test_b294_2_patch_preset_bersamaan_tidak_melahirkan_bridging_pppoe():
    await _require_db()
    tag = _tag()
    ids = await _base(tag)
    type_id = preset_id = None
    try:
        async with SessionLocal() as db:
            onu_type = OnuType(name=f"T294-{tag}")
            db.add(onu_type)
            await db.flush()
            preset = OnuPreset(name=f"Preset {tag}", owner_id=ids.old,
                               onu_type_id=onu_type.id, onu_mode="routing",
                               wan_mode="webpage")
            db.add(preset)
            await db.commit()
            type_id, preset_id = onu_type.id, preset.id

        async def _patch_wan():
            async with SessionLocal() as db:
                user = await db.get(User, ids.old)
                return await master_data_service.update_preset(
                    db, preset_id, OnuPresetPatch(wan_mode="pppoe"), user)

        async with SessionLocal() as first_db:
            # PATCH pertama (routing -> bridging, sah dengan
            # webpage) sudah menulis tetapi belum commit; PATCH
            # kedua menilai keadaan akhir dari potret lama pada
            # kode lama.
            locked = await first_db.scalar(select(OnuPreset).where(
                OnuPreset.id == preset_id).with_for_update())
            locked.onu_mode = "bridging"
            await first_db.flush()
            patch_task = asyncio.create_task(_patch_wan())
            await asyncio.sleep(0.5)
            await first_db.commit()

        with pytest.raises(ValidationAppError):
            await patch_task

        async with SessionLocal() as db:
            preset = await db.get(OnuPreset, preset_id)
            assert preset.onu_mode == "bridging"
            assert preset.wan_mode == "webpage"
    finally:
        await _cleanup(user_ids=[ids.old, ids.new], olt_ids=ids.olts,
                       zone_ids=ids.zones,
                       preset_ids=[preset_id] if preset_id else [],
                       type_ids=[type_id] if type_id else [])


async def test_b294_3_buat_anak_splitter_menilai_induk_terkunci():
    await _require_db()
    tag = _tag()
    ids = await _base(tag)
    parent_id = None
    child_ids = []
    try:
        async with SessionLocal() as db:
            parent = Splitter(name=f"ODC {tag}", type="odc", ratio="1:8",
                              capacity=8, zone_id=ids.zone, olt_id=ids.olt1)
            db.add(parent)
            await db.commit()
            parent_id = parent.id

        async def _create_child():
            async with SessionLocal() as db:
                user = await db.get(User, ids.old)
                return await master_data_service.create_splitter(
                    db, SplitterCreate(name=f"ODP {tag}", type="odp",
                                       ratio="1:8", zone_id=ids.zone,
                                       parent_id=parent_id,
                                       olt_id=ids.olt1), user)

        async with SessionLocal() as move_db:
            # Induk berpindah OLT tetapi belum commit.
            locked = await move_db.scalar(select(Splitter).where(
                Splitter.id == parent_id).with_for_update())
            locked.olt_id = ids.olt2
            await move_db.flush()
            create_task = asyncio.create_task(_create_child())
            await asyncio.sleep(0.5)
            await move_db.commit()

        with pytest.raises(ValidationAppError):
            await create_task

        async with SessionLocal() as db:
            children = (await db.execute(select(Splitter.id).where(
                Splitter.parent_id == parent_id))).scalars().all()
            child_ids = list(children)
            assert child_ids == []
    finally:
        await _cleanup(user_ids=[ids.old, ids.new], olt_ids=ids.olts,
                       zone_ids=ids.zones,
                       splitter_ids=child_ids
                       + ([parent_id] if parent_id else []))


async def test_b294_4_hitung_ulang_primer_tidak_menimpa_sinkron_baru():
    await _require_db()
    tag = _tag()
    ids = await _base(tag)
    vlan_ids = []
    try:
        number_a = 1000 + int(tag[:4], 16) % 2000
        number_b = number_a + 1
        async with SessionLocal() as db:
            vlan_a = Vlan(olt_id=ids.olt1, vlan_id=number_a,
                          name=f"VA {tag}", type="management")
            vlan_b = Vlan(olt_id=ids.olt1, vlan_id=number_b,
                          name=f"VB {tag}", type="internet")
            db.add_all([vlan_a, vlan_b])
            await db.flush()
            onu = Onu(olt_id=ids.olt1, pon_port_id=ids.pon1, onu_index=1,
                      serial_number=f"T294{tag}V", vlan_id=vlan_a.id,
                      service_vlan_ids=[number_a])
            db.add(onu)
            await db.commit()
            vlan_a_id, vlan_b_id, onu_id = vlan_a.id, vlan_b.id, onu.id
            vlan_ids = [vlan_a_id, vlan_b_id]

        async def _recompute():
            async with SessionLocal() as db:
                vlan = await db.get(Vlan, vlan_a_id)
                changed = await vlan_service._recompute_primaries_after_type_change(
                    db, vlan)
                await db.commit()
                return changed

        async with SessionLocal() as sync_db:
            # Sinkron metadata menulis daftar layanan baru +
            # primer baru, belum commit.
            locked = await sync_db.scalar(select(Onu).where(
                Onu.id == onu_id).with_for_update())
            locked.service_vlan_ids = [number_b]
            locked.vlan_id = vlan_b_id
            await sync_db.flush()
            recompute_task = asyncio.create_task(_recompute())
            await asyncio.sleep(0.5)
            await sync_db.commit()

        await recompute_task

        async with SessionLocal() as db:
            onu = await db.get(Onu, onu_id)
            assert onu.service_vlan_ids == [number_b]
            assert onu.vlan_id == vlan_b_id
    finally:
        await _cleanup(user_ids=[ids.old, ids.new], olt_ids=ids.olts,
                       zone_ids=ids.zones, vlan_ids=vlan_ids)
