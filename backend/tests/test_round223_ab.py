"""Putaran 223 (rotasi A API + B lapisan data) — tes.

A223-1: transfer pemilik OLT tanpa access_user_ids meninggalkan
baris olt_access pemilik baru. Penerima akses bersama B yang
dipromosikan jadi pemilik lewat PATCH {owner_id: B} tetap punya
baris aksesnya (pemilik utama is not pernah perlu baris sendiri,
_access_wanted selalu mengecualikannya), sehingga daftar akses
menampilkan pemilik sebagai penerima, dan transfer berikutnya
B->C menghidupkan kembali baris basi itu: B mempertahankan scope
penuh atas OLT yang kini milik C tanpa pernah diberi akses oleh
Superadmin after transfer pertama. Perbaikan: transfer pemilik
tanpa daftar akses eksplisit menghapus baris akses pemilik lama
dan baru (akses eksplisit on PATCH yang sama tetap menang
lewat set_access).

A223-2: memindah speed profile antar-OLT (atau global menjadi
per-OLT) is not meValue rujukan preset. Preset merujuk profile
lewat nama dan only sah bila pemilik preset boleh menargetkan
OLT profile itu; _preset_refs sebelumnya only diValue saat
ganti nama/nonaktif/hapus, jadi pindah OLT membuat preset
pemilik lama menjadi jalan buntu diam-diam (baru ketahuan saat
preset dipakai otorisasi). Perbaikan: pindah olt_id menilai
rujukan preset cakupan lama dan menolak 409 bila ada preset
yang pemiliknya cannot be menargetkan cakupan baru; pindah ke
global selalu sah, dan pemilik yang juga penerima akses OLT
tujuan tetap sah.
"""

import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, select, text

from app.core.db import SessionLocal, engine
from app.core.exceptions import ConflictError
from app.core.rbac import scope_olt_ids
from app.models.activity_log import ActivityLog
from app.models.olt import Olt, OltAccess
from app.models.onu_preset import OnuPreset
from app.models.onu_type import OnuType
from app.models.speed_profile import SpeedProfile
from app.models.user import User
from app.repositories import olt_repo
from app.schemas.master_data import OnuPresetCreate
from app.schemas.olt import OltUpdate
from app.schemas.speed_profile import SpeedProfileCreate, SpeedProfileUpdate
from app.services import master_data_service, olt_service, speed_profile_service


# --- Unit: definisi pembersihan akses transfer (tanpa DB) -------------

def test_a2231_transfer_cleanup_covers_old_and_new_owner():
    ids = olt_service._owner_transfer_access_cleanup(
        old_owner=3, new_owner=5, access_explicit=False)
    assert set(ids) == {3, 5}


def test_a2231_transfer_cleanup_skips_explicit_access_and_noop():
    # Daftar akses eksplisit pada PATCH yang sama menang lewat
    # set_access (yang sudah mengecualikan pemilik baru).
    assert olt_service._owner_transfer_access_cleanup(
        old_owner=3, new_owner=5, access_explicit=True) == ()
    # Bukan transfer: tidak ada yang dibersihkan.
    assert olt_service._owner_transfer_access_cleanup(
        old_owner=5, new_owner=5, access_explicit=False) == ()


# --- Unit: preset terdampar pindah OLT (tanpa DB) ----------------------

def _preset(owner_id):
    return SimpleNamespace(owner_id=owner_id)


def test_a2232_stranded_presets_by_new_scope():
    refs = [_preset(3), _preset(5), _preset(7)]
    # Cakupan baru per-OLT: hanya pemilik 5 yang boleh menargetkan.
    stranded = speed_profile_service._stranded_preset_refs(refs, {5})
    assert [p.owner_id for p in stranded] == [3, 7]
    # Cakupan baru global: tidak ada yang terdampar.
    assert speed_profile_service._stranded_preset_refs(refs, None) == []
    # Semua pemilik sah di cakupan baru: tidak ada yang terdampar.
    assert speed_profile_service._stranded_preset_refs(
        refs, {3, 5, 7}) == []
    # Preset Superadmin tidak pernah terdampar (cakupan seluruh OLT).
    assert speed_profile_service._stranded_preset_refs(
        refs, {5}, superadmin_ids={3, 7}) == []


# --- DB: transfer pemilik + pindah profile atas baris nyata -----------

async def _require_db():
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception:
        pytest.skip("Postgres is not terjangkau")


def _tag():
    return uuid.uuid4().hex[:8]


def _user(tag, suffix, role="admin"):
    return User(username=f"t223{suffix}_{tag}", full_name=tag,
                password_hash="x", role=role)


def _olt(tag, suffix, owner_id, port_seed):
    return Olt(name=f"t223{suffix}_{tag}", host="192.0.2.63",
               vendor="zte", model="C320", cli_username="x",
               cli_password_enc=b"x", snmp_community_enc=b"x",
               owner_id=owner_id, cli_port=28000 + port_seed % 7000,
               pon_port_count=2, max_onu_per_port=128)


async def _cleanup(user_ids=(), olt_ids=(), type_ids=()):
    async with SessionLocal() as db:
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
            await db.execute(delete(OnuPreset).where(
                OnuPreset.owner_id.in_(list(user_ids))))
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


async def test_a2231_owner_transfer_drops_stale_access_row():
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
        olt = _olt(tag, "o", adm_a.id, seed)
        db.add(olt)
        await db.flush()
        # B penerima akses bersama di bawah pemilik A.
        await olt_repo.set_access(db, olt.id, [adm_b.id])
        await db.commit()
        ids = SimpleNamespace(root=root.id, a=adm_a.id, b=adm_b.id,
                              c=adm_c.id, olt=olt.id)
    try:
        async with SessionLocal() as db:
            actor = await db.get(User, ids.root)
            # Transfer A -> B tanpa daftar akses: baris akses B
            # (kini pemilik) tidak boleh tertinggal.
            await olt_service.update_olt(
                db, ids.olt, OltUpdate(owner_id=ids.b), actor)
        async with SessionLocal() as db:
            assert await olt_repo.access_user_ids(db, ids.olt) == []
            actor = await db.get(User, ids.root)
            # Transfer B -> C: B tidak boleh mempertahankan scope
            # lewat baris basi; C pemilik melihat OLT-nya.
            await olt_service.update_olt(
                db, ids.olt, OltUpdate(owner_id=ids.c), actor)
        async with SessionLocal() as db:
            adm_b = await db.get(User, ids.b)
            adm_c = await db.get(User, ids.c)
            assert await olt_repo.get_active(
                db, ids.olt, scope_olt_ids(adm_b)) is None
            assert await olt_repo.get_active(
                db, ids.olt, scope_olt_ids(adm_c)) is not None
            # Kontrol: transfer dengan akses eksplisit tetap
            # memberi akses penerima yang disebut.
            actor = await db.get(User, ids.root)
            await olt_service.update_olt(
                db, ids.olt,
                OltUpdate(owner_id=ids.a, access_user_ids=[ids.b]),
                actor)
        async with SessionLocal() as db:
            assert await olt_repo.access_user_ids(db, ids.olt) == [ids.b]
    finally:
        await _cleanup(user_ids=(ids.root, ids.a, ids.b, ids.c),
                       olt_ids=(ids.olt,))


async def test_a2232_profile_olt_move_stranding_preset_conflict():
    await _require_db()
    tag = _tag()
    seed = int(tag, 16)
    async with SessionLocal() as db:
        root = _user(tag, "r", role="superadmin")
        adm_a = _user(tag, "a")
        adm_b = _user(tag, "b")
        db.add_all([root, adm_a, adm_b])
        await db.flush()
        olt1 = _olt(tag, "1", adm_a.id, seed)
        olt2 = _olt(tag, "2", adm_b.id, seed + 1)
        otype = OnuType(name=f"T223-{tag}")
        db.add_all([olt1, olt2, otype])
        await db.commit()
        ids = SimpleNamespace(root=root.id, a=adm_a.id, b=adm_b.id,
                              olt1=olt1.id, olt2=olt2.id, otype=otype.id)
    try:
        async with SessionLocal() as db:
            adm_a = await db.get(User, ids.a)
            profile = await speed_profile_service.create_profile(
                db, SpeedProfileCreate(
                    name=f"P223DL-{tag}", direction="download",
                    speed_kbps=10000, olt_id=ids.olt1), adm_a)
            await master_data_service.create_preset(
                db, OnuPresetCreate(
                    name=f"preset-{tag}", onu_type_id=ids.otype,
                    download_profile=f"P223DL-{tag}"), adm_a)
            profile_id = profile.id
        async with SessionLocal() as db:
            actor = await db.get(User, ids.root)
            # Pindah ke OLT2: preset milik A tidak bisa lagi
            # menargetkan profile itu -> 409, profile tidak pindah.
            with pytest.raises(ConflictError):
                await speed_profile_service.update_profile(
                    db, profile_id,
                    SpeedProfileUpdate(olt_id=ids.olt2), actor)
            await db.rollback()
        async with SessionLocal() as db:
            row = await db.get(SpeedProfile, profile_id)
            assert row.olt_id == ids.olt1
            # Kontrol 1: A diberi akses bersama ke OLT2, pindah
            # kini sah karena preset A tetap bisa menargetkan.
            await olt_repo.set_access(db, ids.olt2, [ids.a])
            await db.commit()
        async with SessionLocal() as db:
            actor = await db.get(User, ids.root)
            out = await speed_profile_service.update_profile(
                db, profile_id,
                SpeedProfileUpdate(olt_id=ids.olt2), actor)
            assert out.olt_id == ids.olt2
            # Kontrol 2: pindah ke global selalu sah.
            out = await speed_profile_service.update_profile(
                db, profile_id,
                SpeedProfileUpdate(olt_id=None), actor)
            assert out.olt_id is None
    finally:
        await _cleanup(user_ids=(ids.root, ids.a, ids.b),
                       olt_ids=(ids.olt1, ids.olt2),
                       type_ids=(ids.otype,))
