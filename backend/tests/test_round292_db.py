"""Putaran 292 backend B — tes DB.

B292-2: transfer OLT terblokir 409 permanen bila splitter
bersama berada di ember coded/nz: identitas clone sama persis
dengan sumber dan sumber dikecualikan dari peta pakai-ulang,
jadi insert clone selalu menabrak indeks unik splitter.
Sumber adalah target pakai-ulang yang benar karena
identitasnya berjangkar OLT/zone, bukan pemilik; transfer
harus sukses dan ONU berpindah tetap menunjuk splitter itu.

C293-3 mempersempit coded berzone lama: bila zone splitter
digandakan ke pemilik baru, memakai sumber apa adanya
meninggalkan ONU berpindah berzone clone menunjuk splitter
berzone lama yang tidak terlihat pemilik baru. Keadaan itu
ditolak eksplisit sampai kaitan bersama dilepas.
"""

import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, select, text

from app.core.db import SessionLocal, engine
from app.core.exceptions import ConflictError
from app.models.activity_log import ActivityLog
from app.models.olt import Olt, PonPort
from app.models.onu import Onu, OnuSignalHistory
from app.models.onu_preset import OnuPreset
from app.models.onu_type import OnuType
from app.models.splitter import Splitter
from app.models.user import User
from app.models.zone import Zone
from app.services import olt_service


async def _require_db():
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception:
        pytest.skip("Postgres is not terjangkau")


def _tag():
    return uuid.uuid4().hex[:8]


def _user(tag, suffix):
    return User(username=f"t292{suffix}_{tag}", full_name=tag,
                password_hash="x", role="admin")


def _olt(tag, owner_id, suffix=""):
    return Olt(name=f"t292{suffix}_{tag}", host="192.0.2.61", vendor="zte",
               model="C320", cli_username="x", cli_password_enc=b"x",
               snmp_community_enc=b"x", owner_id=owner_id,
               cli_port=26000 + (int(tag, 16)
                                 + sum(map(ord, suffix)) * 977) % 8000,
               pon_port_count=2, max_onu_per_port=128)


async def _cleanup(user_ids=(), olt_ids=(), zone_ids=(), splitter_ids=(),
                   preset_ids=(), type_ids=()):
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
        if type_ids:
            await db.execute(delete(OnuType).where(
                OnuType.id.in_(list(type_ids))))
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


async def _fixture(tag, splitter_kwargs, holder="onu"):
    """OLT pemilik lama ber-ONU di splitter bersama; penahan di
    luar OLT yang ditransfer membuat splitter itu tetap bersama
    (tidak ikut berpindah).

    Penahan "onu": ONU OLT lain merujuk splitter langsung —
    hanya sah untuk splitter global sejak trigger pasangan
    master e2130a000047 menolak rujukan ONU lintas OLT ke
    splitter per-OLT. Penahan "preset": preset pemilik lama
    merujuk splitter dan dipakai ONU OLT lain; rujukan preset
    tidak ditegakkan trigger itu, jadi splitter per-OLT tetap
    bisa bersama lewat jalur ini (putaran 300)."""
    async with SessionLocal() as db:
        old, new = _user(tag, "o"), _user(tag, "n")
        db.add_all([old, new])
        await db.flush()
        olt = _olt(tag, old.id)
        olt_other = _olt(tag, old.id, "x")
        db.add_all([olt, olt_other])
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        pon_other = PonPort(olt_id=olt_other.id, slot=1, port=1)
        db.add_all([pon, pon_other])
        await db.flush()
        zone_old = Zone(owner_id=old.id, name=f"Zone {tag}")
        db.add(zone_old)
        await db.flush()
        shared = Splitter(name=f"ODP {tag}", type="odp", ratio="1:8",
                          capacity=8, **splitter_kwargs(olt, zone_old))
        db.add(shared)
        await db.flush()
        preset_id = type_id = None
        staying_kwargs = {"splitter_id": shared.id, "splitter_port": 4}
        if holder == "preset":
            onu_type = OnuType(name=f"T292{tag}")
            db.add(onu_type)
            await db.flush()
            preset = OnuPreset(owner_id=old.id, name=f"P292{tag}",
                               onu_type_id=onu_type.id,
                               zone_id=zone_old.id,
                               splitter_id=shared.id)
            db.add(preset)
            await db.flush()
            preset_id, type_id = preset.id, onu_type.id
            staying_kwargs = {"preset_id": preset.id}
        moving = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                     serial_number=f"T292{tag}M", zone_id=zone_old.id,
                     splitter_id=shared.id, splitter_port=3)
        staying = Onu(olt_id=olt_other.id, pon_port_id=pon_other.id,
                      onu_index=1, serial_number=f"T292{tag}S",
                      zone_id=zone_old.id, **staying_kwargs)
        db.add_all([moving, staying])
        await db.flush()
        ids = SimpleNamespace(
            old=old.id, new=new.id, olt=olt.id,
            olts=[olt.id, olt_other.id], zones=[zone_old.id],
            splitters=[shared.id], moving=moving.id, staying=staying.id,
            shared=shared.id, preset=preset_id, type=type_id,
            holder=holder)
        await db.commit()
        return ids


@pytest.mark.parametrize("make_kwargs,holder", [
    # nz ber-olt_id OLT yang ditransfer; penahan bersama lewat
    # preset (rujukan ONU lintas OLT ditolak trigger 047)
    (lambda olt, zone: {"olt_id": olt.id}, "preset"),
    # nz global; penahan ONU OLT lain tetap sah
    (lambda olt, zone: {}, "onu"),
])
async def test_b292_transfer_splitter_seidentitas_sukses(make_kwargs, holder):
    await _require_db()
    tag = _tag()
    ids = await _fixture(tag, make_kwargs, holder)
    try:
        async with SessionLocal() as db:
            # Dua kali: percobaan kedua pada kode lama menjawab
            # 409 yang sama selamanya; sesudah perbaikan keduanya
            # sukses dan rujukan tidak berubah.
            await olt_service._transfer_masters(db, ids.olt, ids.old,
                                                ids.new)
            await db.flush()
            await olt_service._transfer_masters(db, ids.olt, ids.old,
                                                ids.new)
            await db.flush()
            moving = await db.get(Onu, ids.moving)
            staying = await db.get(Onu, ids.staying)
            assert moving.splitter_id == ids.shared
            assert moving.splitter_port == 3
            if ids.holder == "onu":
                assert staying.splitter_id == ids.shared
                assert staying.splitter_port == 4
            else:
                # Preset penahan tetap milik pemilik lama dan
                # tetap menunjuk splitter yang sama.
                assert staying.preset_id == ids.preset
                preset = await db.get(OnuPreset, ids.preset)
                assert preset.splitter_id == ids.shared
                assert preset.owner_id == ids.old
            await db.rollback()
    finally:
        await _cleanup([ids.old, ids.new], ids.olts, ids.zones,
                       ids.splitters,
                       [ids.preset] if ids.preset else [],
                       [ids.type] if ids.type else [])


async def test_c293_3_coded_berzone_lama_bersama_ditolak_lalu_lepas():
    await _require_db()
    tag = _tag()
    ids = await _fixture(
        tag,
        lambda olt, zone: {"olt_id": olt.id, "code": "ODP-292",
                           "zone_id": zone.id},
        holder="preset")
    try:
        async with SessionLocal() as db:
            with pytest.raises(ConflictError, match="coded splitter"):
                await olt_service._transfer_masters(
                    db, ids.olt, ids.old, ids.new)
            await db.rollback()

        async with SessionLocal() as db:
            # Lepas kaitan bersama: preset penahan tidak lagi
            # merujuk splitter dan ONU penahan tidak lagi
            # memakai preset itu.
            preset = await db.get(OnuPreset, ids.preset)
            preset.splitter_id = None
            staying = await db.get(Onu, ids.staying)
            staying.preset_id = None
            await db.commit()

        async with SessionLocal() as db:
            await olt_service._transfer_masters(
                db, ids.olt, ids.old, ids.new)
            await db.flush()
            moving = await db.get(Onu, ids.moving)
            staying = await db.get(Onu, ids.staying)
            splitter = await db.get(Splitter, ids.shared)
            await db.refresh(moving)
            await db.refresh(staying)
            await db.refresh(splitter)
            zone = await db.get(Zone, moving.zone_id)
            assert moving.splitter_id == ids.shared
            assert moving.splitter_port == 3
            assert staying.splitter_id is None
            assert splitter.zone_id == moving.zone_id
            assert zone is not None and zone.owner_id == ids.new
            await db.rollback()
    finally:
        await _cleanup([ids.old, ids.new], ids.olts, ids.zones,
                       ids.splitters,
                       [ids.preset] if ids.preset else [],
                       [ids.type] if ids.type else [])
