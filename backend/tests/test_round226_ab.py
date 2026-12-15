"""Putaran 226 (rotasi A API + B lapisan data) — tes.

A226-1/B226-1: transfer pemilik OLT mendamparkan preset pemilik
lama yang is not dirujuk ONU mana pun di OLT itu. _transfer_masters
only meValue preset yang dirujuk ONU OLT tersebut, padahal preset
pemilik lama juga bisa terikat OLT itu lewat splitter-nya
(splitter.olt_id), nama speed profile per-OLT, or nomor VLAN
per-OLT. Sesudah transfer, pemilik lama kehilangan scope atas OLT
itu (baris aksesnya dibersihkan putaran 223), sehingga presetnya
menunjuk splitter/profile/VLAN yang is not akan pernah cocok saat
dipakai otorisasi, dan pemilik baru is not menerima preset yang
memang dibangun for OLT itu. Ini cermin A223-2 (pindah OLT speed
profile mendamparkan preset) dari arah transfer OLT. Perbaikan:
preset pemilik lama yang rujukannya only hidup di OLT yang
ditransfer ikut masuk semesta transfer (pindah/gandakan seperti
preset rujukan ONU); preset yang rujukannya juga hidup di cakupan
pemilik lama after transfer (profile/VLAN global or OLT lain
dalam scope-nya) tetap tinggal, dan pemilik lama yang dipertahankan
akses eksplisitnya or berperan Superadmin is not kehilangan apa pun.
"""

import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, select, text

from app.core.db import SessionLocal, engine
from app.models.activity_log import ActivityLog
from app.models.olt import Olt, OltAccess, PonPort
from app.models.onu_preset import OnuPreset
from app.models.onu_type import OnuType
from app.models.speed_profile import SpeedProfile
from app.models.splitter import Splitter
from app.models.user import User
from app.models.vlan import Vlan
from app.models.zone import Zone
from app.schemas.master_data import OnuPresetCreate
from app.schemas.olt import OltUpdate
from app.schemas.speed_profile import SpeedProfileCreate
from app.services import master_data_service, olt_service, speed_profile_service


# --- Unit: preset terdampar oleh transfer (tanpa DB) -------------------

def _preset(pid, **kw):
    base = dict(id=pid, splitter_id=None, download_profile=None,
                upload_profile=None, vlan=None)
    base.update(kw)
    return SimpleNamespace(**base)


def _profile(name, olt_id, direction="download", is_active=True):
    return SimpleNamespace(name=name, direction=direction,
                           olt_id=olt_id, is_active=is_active)


def _vlan(number, olt_id, vtype="internet", is_active=True):
    return SimpleNamespace(vlan_id=number, olt_id=olt_id,
                           type=vtype, is_active=is_active)


def _stranded(candidates, **kw):
    kw.setdefault("olt_id", 10)
    kw.setdefault("splitter_olts", {})
    kw.setdefault("profiles", [])
    kw.setdefault("vlans", [])
    kw.setdefault("post_scope_olt_ids", {20})
    return olt_service._transfer_stranded_preset_ids(candidates, **kw)


def test_a2261_profile_only_on_transferred_olt_strands():
    p = _preset(1, download_profile="P10M")
    assert _stranded([p], profiles=[_profile("P10M", 10)]) == {1}


def test_a2261_global_or_post_scope_profile_survives():
    p = _preset(1, download_profile="P10M")
    assert _stranded([p], profiles=[_profile("P10M", 10),
                                    _profile("P10M", None)]) == set()
    assert _stranded([p], profiles=[_profile("P10M", 10),
                                    _profile("P10M", 20)]) == set()
    # Profile di OLT luar scope sesudah transfer tidak menyelamatkan.
    assert _stranded([p], profiles=[_profile("P10M", 10),
                                    _profile("P10M", 99)]) == {1}
    # Profile nonaktif tidak dihitung hidup di mana pun.
    assert _stranded([p], profiles=[_profile("P10M", 10),
                                    _profile("P10M", None,
                                             is_active=False)]) == {1}


def test_a2261_splitter_and_vlan_refs():
    p = _preset(2, splitter_id=7)
    assert _stranded([p], splitter_olts={7: 10}) == {2}
    assert _stranded([p], splitter_olts={7: 20}) == set()
    assert _stranded([p], splitter_olts={7: None}) == set()
    v = _preset(3, vlan=100)
    assert _stranded([v], vlans=[_vlan(100, 10)]) == {3}
    assert _stranded([v], vlans=[_vlan(100, 10),
                                 _vlan(100, None)]) == set()
    # Nomor yang di OLT ini hanya management bukan rujukan VLAN
    # utama preset yang sah, jadi tidak mendamparkan.
    assert _stranded([v], vlans=[_vlan(100, 10, "management")]) == set()


def test_a2261_unreferenced_preset_not_stranded():
    assert _stranded([_preset(4)]) == set()
    assert _stranded([_preset(5, download_profile="LAIN")],
                     profiles=[_profile("P10M", 10)]) == set()


# --- DB: transfer OLT atas baris nyata ---------------------------------

async def _require_db():
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception:
        pytest.skip("Postgres is not terjangkau")


def _tag():
    return uuid.uuid4().hex[:8]


def _user(tag, suffix, role="admin"):
    return User(username=f"t226{suffix}_{tag}", full_name=tag,
                password_hash="x", role=role)


def _olt(tag, suffix, owner_id, port_seed):
    return Olt(name=f"t226{suffix}_{tag}", host="192.0.2.64",
               vendor="zte", model="C320", cli_username="x",
               cli_password_enc=b"x", snmp_community_enc=b"x",
               owner_id=owner_id, cli_port=29000 + port_seed % 6000,
               pon_port_count=2, max_onu_per_port=128)


async def _cleanup(user_ids=(), olt_ids=(), type_ids=(), profile_ids=()):
    # Helper terpusat aman-FK (putaran 240 F): cleanup lama
    # menghapus Splitter sebelum OnuPreset yang menunjuknya
    # sesudah transfer memindahkan preset terdampar.
    from conftest import purge_test_graph

    await purge_test_graph(olt_ids=list(olt_ids), user_ids=list(user_ids),
                           type_ids=list(type_ids),
                           profile_ids=list(profile_ids))


async def test_a2261_transfer_moves_stranded_presets():
    await _require_db()
    tag = _tag()
    seed = int(tag, 16)
    async with SessionLocal() as db:
        root = _user(tag, "r", role="superadmin")
        adm_a = _user(tag, "a")
        adm_b = _user(tag, "b")
        adm_c = _user(tag, "c")
        db.add_all([root, adm_a, adm_b, adm_c])
        await db.flush()
        olt1 = _olt(tag, "1", adm_a.id, seed)
        otype = OnuType(name=f"T226-{tag}")
        db.add_all([olt1, otype])
        await db.flush()
        pon = PonPort(olt_id=olt1.id, slot=1, port=1)
        zone = Zone(owner_id=adm_a.id, name=f"Zone {tag}")
        db.add_all([pon, zone])
        await db.flush()
        splitter = Splitter(zone_id=zone.id, olt_id=olt1.id,
                            pon_port_id=pon.id, name=f"ODP {tag}",
                            type="odp", ratio="1:8", capacity=8)
        db.add(splitter)
        await db.commit()
        ids = SimpleNamespace(root=root.id, a=adm_a.id, b=adm_b.id,
                              c=adm_c.id, olt1=olt1.id, otype=otype.id,
                              zone=zone.id, splitter=splitter.id)
    global_profile_id = None
    try:
        async with SessionLocal() as db:
            adm_a = await db.get(User, ids.a)
            root = await db.get(User, ids.root)
            await speed_profile_service.create_profile(
                db, SpeedProfileCreate(
                    name=f"P226OLT-{tag}", direction="download",
                    speed_kbps=10000, olt_id=ids.olt1), adm_a)
            global_profile = await speed_profile_service.create_profile(
                db, SpeedProfileCreate(
                    name=f"P226G-{tag}", direction="download",
                    speed_kbps=20000, olt_id=None), root)
            global_profile_id = global_profile.id
            stranded = await master_data_service.create_preset(
                db, OnuPresetCreate(
                    name=f"stranded-{tag}", onu_type_id=ids.otype,
                    download_profile=f"P226OLT-{tag}"), adm_a)
            by_splitter = await master_data_service.create_preset(
                db, OnuPresetCreate(
                    name=f"splitter-{tag}", onu_type_id=ids.otype,
                    zone_id=ids.zone, splitter_id=ids.splitter), adm_a)
            surviving = await master_data_service.create_preset(
                db, OnuPresetCreate(
                    name=f"surviving-{tag}", onu_type_id=ids.otype,
                    download_profile=f"P226G-{tag}"), adm_a)
            preset_ids = SimpleNamespace(
                stranded=stranded.id, by_splitter=by_splitter.id,
                surviving=surviving.id)
        async with SessionLocal() as db:
            actor = await db.get(User, ids.root)
            await olt_service.update_olt(
                db, ids.olt1, OltUpdate(owner_id=ids.b), actor)
        async with SessionLocal() as db:
            # Preset yang hanya hidup lewat OLT ini mengikuti OLT
            # ke pemilik baru; preset global tetap milik A.
            assert (await db.get(
                OnuPreset, preset_ids.stranded)).owner_id == ids.b
            assert (await db.get(
                OnuPreset, preset_ids.by_splitter)).owner_id == ids.b
            assert (await db.get(
                OnuPreset, preset_ids.surviving)).owner_id == ids.a
            # Kontrol: B membuat preset terdampar baru, lalu
            # transfer B->C dengan akses eksplisit untuk B:
            # preset tetap milik B karena scope-nya dipertahankan.
            adm_b = await db.get(User, ids.b)
            kept = await master_data_service.create_preset(
                db, OnuPresetCreate(
                    name=f"kept-{tag}", onu_type_id=ids.otype,
                    download_profile=f"P226OLT-{tag}"), adm_b)
            kept_id = kept.id
        async with SessionLocal() as db:
            actor = await db.get(User, ids.root)
            await olt_service.update_olt(
                db, ids.olt1,
                OltUpdate(owner_id=ids.c, access_user_ids=[ids.b]),
                actor)
        async with SessionLocal() as db:
            assert (await db.get(OnuPreset, kept_id)).owner_id == ids.b
    finally:
        await _cleanup(
            user_ids=(ids.root, ids.a, ids.b, ids.c),
            olt_ids=(ids.olt1,), type_ids=(ids.otype,),
            profile_ids=(global_profile_id,) if global_profile_id else ())


async def test_a2261_superadmin_old_owner_presets_stay():
    await _require_db()
    tag = _tag()
    seed = int(tag, 16)
    async with SessionLocal() as db:
        root = _user(tag, "r", role="superadmin")
        adm_a = _user(tag, "a")
        db.add_all([root, adm_a])
        await db.flush()
        olt1 = _olt(tag, "1", root.id, seed)
        otype = OnuType(name=f"T226S-{tag}")
        db.add_all([olt1, otype])
        await db.commit()
        ids = SimpleNamespace(root=root.id, a=adm_a.id,
                              olt1=olt1.id, otype=otype.id)
    try:
        async with SessionLocal() as db:
            root = await db.get(User, ids.root)
            await speed_profile_service.create_profile(
                db, SpeedProfileCreate(
                    name=f"P226S-{tag}", direction="download",
                    speed_kbps=10000, olt_id=ids.olt1), root)
            preset = await master_data_service.create_preset(
                db, OnuPresetCreate(
                    name=f"root-{tag}", onu_type_id=ids.otype,
                    download_profile=f"P226S-{tag}"), root)
            preset_id = preset.id
        async with SessionLocal() as db:
            actor = await db.get(User, ids.root)
            await olt_service.update_olt(
                db, ids.olt1, OltUpdate(owner_id=ids.a), actor)
        async with SessionLocal() as db:
            # Superadmin tidak kehilangan scope apa pun oleh
            # transfer: presetnya tidak ikut berpindah.
            assert (await db.get(OnuPreset, preset_id)).owner_id == ids.root
    finally:
        await _cleanup(user_ids=(ids.root, ids.a),
                       olt_ids=(ids.olt1,), type_ids=(ids.otype,))
