"""Putaran 229 (rotasi A API + B lapisan data) — tes.

A229-1/B229-1: ganti nama speed profile per-OLT meneruskan nama
baru ke semua preset perujuk, padahal preset is not terikat satu
OLT dan nama lama bisa juga cocok ke profile bernama sama di OLT
lain (atau profile global) dalam cakupan pemilik preset. Sesudah
penulisan ulang, preset itu is not lagi cocok saat dipakai
otorisasi di OLT lain, or diam-diam memakai profile bernama
baru di sana dengan speed berbeda. Perbaikan: ganti nama
yang ambigu bagi preset perujuk is rejected 409 (sejajar preset
terdampar pindah OLT putaran 223); ganti nama tanpa profile
bernama sama lain tetap diteruskan, ganti nama profile global
tetap sah (nama global baru cocok di OLT mana pun), dan ganti
nama yang only beda huruf/suffix device is not mengubah
pencocokan sehingga is not ditolak.
"""

import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, select, text

from app.core.db import SessionLocal, engine
from app.core.exceptions import ConflictError
from app.models.activity_log import ActivityLog
from app.models.olt import Olt, OltAccess
from app.models.onu_preset import OnuPreset
from app.models.onu_type import OnuType
from app.models.speed_profile import SpeedProfile
from app.models.user import User
from app.repositories import olt_repo
from app.schemas.master_data import OnuPresetCreate
from app.schemas.speed_profile import SpeedProfileCreate, SpeedProfileUpdate
from app.services import master_data_service, speed_profile_service


# --- Unit: preset ambigu ganti nama (tanpa DB) -------------------------

def _preset(owner_id):
    return SimpleNamespace(owner_id=owner_id)


def test_a2291_no_other_profile_no_ambiguity():
    refs = [_preset(3), _preset(5)]
    assert speed_profile_service._ambiguous_rename_refs(
        refs, [], {}) == []


def test_a2291_global_other_makes_every_ref_ambiguous():
    refs = [_preset(3), _preset(5)]
    ambiguous = speed_profile_service._ambiguous_rename_refs(
        refs, [None], {})
    assert [p.owner_id for p in ambiguous] == [3, 5]


def test_a2291_other_olt_only_owners_who_can_target_it():
    refs = [_preset(3), _preset(5), _preset(7)]
    # Profile bernama sama di OLT 9 hanya bisa ditargetkan pemilik 5.
    ambiguous = speed_profile_service._ambiguous_rename_refs(
        refs, [9], {9: {5}})
    assert [p.owner_id for p in ambiguous] == [5]


def test_a2291_superadmin_preset_matches_any_other_olt():
    refs = [_preset(3), _preset(5)]
    ambiguous = speed_profile_service._ambiguous_rename_refs(
        refs, [9], {9: set()}, superadmin_ids={3})
    assert [p.owner_id for p in ambiguous] == [3]


# --- DB: ganti nama atas baris nyata -----------------------------------

async def _require_db():
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception:
        pytest.skip("Postgres is not terjangkau")


def _tag():
    return uuid.uuid4().hex[:8]


def _user(tag, suffix, role="admin"):
    return User(username=f"t229{suffix}_{tag}", full_name=tag,
                password_hash="x", role=role)


def _olt(tag, suffix, owner_id, port_seed):
    return Olt(name=f"t229{suffix}_{tag}", host="192.0.2.63",
               vendor="zte", model="C320", cli_username="x",
               cli_password_enc=b"x", snmp_community_enc=b"x",
               owner_id=owner_id, cli_port=28000 + port_seed % 7000,
               pon_port_count=2, max_onu_per_port=128)


async def _cleanup(user_ids=(), olt_ids=(), type_ids=(), profile_ids=()):
    async with SessionLocal() as db:
        if user_ids:
            await db.execute(delete(OnuPreset).where(
                OnuPreset.owner_id.in_(list(user_ids))))
        if profile_ids:
            await db.execute(delete(SpeedProfile).where(
                SpeedProfile.id.in_(list(profile_ids))))
        if olt_ids:
            await db.execute(delete(OltAccess).where(
                OltAccess.olt_id.in_(list(olt_ids))))
            await db.execute(delete(ActivityLog).where(
                ActivityLog.olt_id.in_(list(olt_ids))))
            await db.execute(delete(SpeedProfile).where(
                SpeedProfile.olt_id.in_(list(olt_ids))))
            await db.execute(delete(Olt).where(
                Olt.id.in_(list(olt_ids))))
        if user_ids:
            await db.execute(delete(ActivityLog).where(
                ActivityLog.user_id.in_(list(user_ids))))
            await db.execute(delete(OltAccess).where(
                OltAccess.user_id.in_(list(user_ids))))
            await db.execute(delete(User).where(
                User.id.in_(list(user_ids))))
        if type_ids:
            await db.execute(delete(OnuType).where(
                OnuType.id.in_(list(type_ids))))
        await db.commit()


async def test_a2291_rename_ambiguous_preset_conflict():
    await _require_db()
    tag = _tag()
    seed = int(tag, 16)
    async with SessionLocal() as db:
        root = _user(tag, "r", role="superadmin")
        adm = _user(tag, "a")
        adm_b = _user(tag, "b")
        db.add_all([root, adm, adm_b])
        await db.flush()
        olt1 = _olt(tag, "1", adm.id, seed)
        olt2 = _olt(tag, "2", adm.id, seed + 1)
        otype = OnuType(name=f"T229-{tag}")
        db.add_all([olt1, olt2, otype])
        await db.flush()
        # adm_b hanya penerima akses OLT1: presetnya tidak pernah
        # bisa menargetkan OLT2, jadi tidak ambigu.
        await olt_repo.set_access(db, olt1.id, [adm_b.id])
        await db.commit()
        ids = SimpleNamespace(root=root.id, a=adm.id, b=adm_b.id,
                              olt1=olt1.id, olt2=olt2.id, otype=otype.id)
    profile_ids = []
    try:
        async with SessionLocal() as db:
            adm = await db.get(User, ids.a)
            adm_b = await db.get(User, ids.b)
            p1 = await speed_profile_service.create_profile(
                db, SpeedProfileCreate(
                    name=f"P229DL-{tag}", direction="download",
                    speed_kbps=10000, olt_id=ids.olt1), adm)
            p2 = await speed_profile_service.create_profile(
                db, SpeedProfileCreate(
                    name=f"P229DL-{tag}", direction="download",
                    speed_kbps=20000, olt_id=ids.olt2), adm)
            profile_ids = [p1.id, p2.id]
            preset = await master_data_service.create_preset(
                db, OnuPresetCreate(
                    name=f"Preset229-{tag}", onu_type_id=ids.otype,
                    download_profile=f"P229DL-{tag}"), adm)
            preset_id = preset.id
            preset_b = await master_data_service.create_preset(
                db, OnuPresetCreate(
                    name=f"Preset229B-{tag}", onu_type_id=ids.otype,
                    download_profile=f"P229DL-{tag}"), adm_b)
            preset_b_id = preset_b.id
        # Nama sama hidup di OLT2 dalam cakupan pemilik preset
        # adm: ganti nama profile OLT1 ambigu dan harus ditolak.
        async with SessionLocal() as db:
            adm = await db.get(User, ids.a)
            with pytest.raises(ConflictError):
                await speed_profile_service.update_profile(
                    db, profile_ids[0],
                    SpeedProfileUpdate(name=f"P229DLX-{tag}"), adm)
        async with SessionLocal() as db:
            row = await db.get(SpeedProfile, profile_ids[0])
            assert row.name == f"P229DL-{tag}"
            preset = await db.get(OnuPreset, preset_id)
            assert preset.download_profile == f"P229DL-{tag}"
            # Kontrol: preset ambigu dihapus pemiliknya, ganti
            # nama sah dan diteruskan ke preset adm_b yang tidak
            # ambigu.
            adm = await db.get(User, ids.a)
            await master_data_service.delete_preset(db, preset_id, adm)
        async with SessionLocal() as db:
            adm = await db.get(User, ids.a)
            await speed_profile_service.update_profile(
                db, profile_ids[0],
                SpeedProfileUpdate(name=f"P229DLX-{tag}"), adm)
        async with SessionLocal() as db:
            preset_b = await db.get(OnuPreset, preset_b_id)
            assert preset_b.download_profile == f"P229DLX-{tag}"
    finally:
        await _cleanup(user_ids=(ids.root, ids.a, ids.b),
                       olt_ids=(ids.olt1, ids.olt2),
                       type_ids=(ids.otype,),
                       profile_ids=profile_ids)


async def test_a2291_global_rename_still_propagates():
    await _require_db()
    tag = _tag()
    seed = int(tag, 16)
    async with SessionLocal() as db:
        root = _user(tag, "r", role="superadmin")
        adm = _user(tag, "a")
        db.add_all([root, adm])
        await db.flush()
        olt1 = _olt(tag, "1", adm.id, seed)
        otype = OnuType(name=f"T229G-{tag}")
        db.add_all([olt1, otype])
        await db.commit()
        ids = SimpleNamespace(root=root.id, a=adm.id, olt1=olt1.id,
                              otype=otype.id)
    profile_ids = []
    try:
        async with SessionLocal() as db:
            root = await db.get(User, ids.root)
            adm = await db.get(User, ids.a)
            glob = await speed_profile_service.create_profile(
                db, SpeedProfileCreate(
                    name=f"P229G-{tag}", direction="download",
                    speed_kbps=10000, olt_id=None), root)
            per_olt = await speed_profile_service.create_profile(
                db, SpeedProfileCreate(
                    name=f"P229G-{tag}", direction="download",
                    speed_kbps=20000, olt_id=ids.olt1), adm)
            profile_ids = [glob.id, per_olt.id]
            preset = await master_data_service.create_preset(
                db, OnuPresetCreate(
                    name=f"Preset229G-{tag}", onu_type_id=ids.otype,
                    download_profile=f"P229G-{tag}"), adm)
            preset_id = preset.id
        # Ganti nama profile GLOBAL: nama baru cocok di semua OLT,
        # jadi penerusan ke preset tetap benar walau ada profile
        # per-OLT bernama sama.
        async with SessionLocal() as db:
            root = await db.get(User, ids.root)
            await speed_profile_service.update_profile(
                db, profile_ids[0],
                SpeedProfileUpdate(name=f"P229GX-{tag}"), root)
        async with SessionLocal() as db:
            preset = await db.get(OnuPreset, preset_id)
            assert preset.download_profile == f"P229GX-{tag}"
            # Sebaliknya ganti nama per-OLT kini ambigu: nama lama
            # per-OLT cocok ke preset yang sama, dan nama global
            # baru tidak lagi sama, jadi tidak ada profile lain
            # bernama lama; ganti nama per-OLT sah dan diteruskan.
            adm = await db.get(User, ids.a)
            await speed_profile_service.update_profile(
                db, profile_ids[1],
                SpeedProfileUpdate(name=f"P229GY-{tag}"), adm)
        async with SessionLocal() as db:
            preset = await db.get(OnuPreset, preset_id)
            # Preset kini menunjuk nama global baru, bukan nama
            # per-OLT lama, jadi ganti nama per-OLT tidak
            # menyentuhnya.
            assert preset.download_profile == f"P229GX-{tag}"
    finally:
        await _cleanup(user_ids=(ids.root, ids.a),
                       olt_ids=(ids.olt1,), type_ids=(ids.otype,),
                       profile_ids=profile_ids)
