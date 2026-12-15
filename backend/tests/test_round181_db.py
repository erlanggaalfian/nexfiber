"""Putaran 181 (rotasi A/B) — tes DB.

A181-1: PON is full (indeks DB menutupi 1..kapasitas) is rejected 409
di enqueue authorize pilih-otomatis, move, resync, dan replace
ber-index kosong, not after 202 sebagai job gagal di pick
worker. Authorize ke PON down tetap boleh (keputusan lama).
A181-2: create_olt vendor "ZTE" pemanggil non-router diterima
sebagai zte/C300, not 501 palsu.
A181-3: profil TR-069 bawaan wajib aktif.
B181-1: check constraint DB menolak Value di luar himpunan/
rentang kolom mode, status, dan pasangan ratio/capacity.
"""

import uuid
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, func, select, text
from sqlalchemy.exc import IntegrityError

from app.core.db import SessionLocal, engine
from app.core.exceptions import ConflictError, ValidationAppError
from app.models.activity_log import ActivityLog
from app.models.job import Job
from app.models.network_masters import IpPool
from app.models.olt import Olt, PonPort
from app.models.onu import Onu
from app.models.splitter import Splitter
from app.models.tr069 import Tr069Profile
from app.models.unconfigured_onu import UnconfiguredOnu
from app.models.user import User
from app.models.vpn import VpnTunnel
from app.schemas.olt import OltCreate
from app.schemas.onu import AuthorizeBody
from app.services import olt_service, onu_service, tr069_service


async def _require_db():
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception:
        pytest.skip("Postgres is not terjangkau")


def _tag():
    return uuid.uuid4().hex[:8]


async def _cleanup(user_ids=(), olt_ids=(), profile_ids=()):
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
            await db.execute(delete(Job).where(
                Job.olt_id.in_(list(olt_ids))))
            await db.execute(delete(UnconfiguredOnu).where(
                UnconfiguredOnu.olt_id.in_(list(olt_ids))))
            await db.execute(delete(Onu).where(
                Onu.olt_id.in_(list(olt_ids))))
            await db.execute(delete(PonPort).where(
                PonPort.olt_id.in_(list(olt_ids))))
            await db.execute(delete(Splitter).where(
                Splitter.olt_id.in_(list(olt_ids))))
        if profile_ids:
            await db.execute(delete(Tr069Profile).where(
                Tr069Profile.id.in_(list(profile_ids))))
        if olt_ids:
            await db.execute(delete(Olt).where(
                Olt.id.in_(list(olt_ids))))
        if user_ids:
            await db.execute(delete(User).where(
                User.id.in_(list(user_ids))))
        await db.commit()


async def _pon_fixture(tag, *, max_onus=2, indexes=(1, 2),
                       oper_state=None, extra_pon=False):
    """Admin pemilik + OLT + PON with capacity kecil terisi indexes."""
    async with SessionLocal() as db:
        user = User(username=f"t181_{tag}", full_name=tag,
                    password_hash="x", role="admin")
        db.add(user)
        await db.flush()
        olt = Olt(name=f"t181_{tag}", host="192.0.2.61", vendor="zte",
                  model="C320", cli_username="x", cli_password_enc=b"x",
                  snmp_community_enc=b"x", owner_id=user.id,
                  cli_port=27000 + int(tag, 16) % 8000,
                  pon_port_count=2, max_onu_per_port=128)
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1, max_onus=max_onus,
                      oper_state=oper_state)
        db.add(pon)
        await db.flush()
        pon2 = None
        if extra_pon:
            pon2 = PonPort(olt_id=olt.id, slot=1, port=2,
                           max_onus=max_onus)
            db.add(pon2)
            await db.flush()
        onus = {}
        for n in indexes:
            onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=n,
                      serial_number=f"T181{tag}{n:02d}",
                      config_state="success", status="online")
            db.add(onu)
            await db.flush()
            onus[n] = onu.id
        ids = SimpleNamespace(user=user.id, olt=olt.id, pon=pon.id,
                              pon2=pon2.id if pon2 else None, onus=onus)
        await db.commit()
        return ids


async def _actor(user_id):
    async with SessionLocal() as db:
        user = await db.get(User, user_id)
        return SimpleNamespace(id=user.id, role=user.role,
                               admin_id=user.admin_id)


async def _job_count(olt_id):
    async with SessionLocal() as db:
        return await db.scalar(select(func.count()).select_from(Job)
                               .where(Job.olt_id == olt_id)) or 0


# --- A181-1: authorize pilih-otomatis ke PON penuh -------------------------

async def _authorize_body(ids, tag, **overrides):
    values = {
        "olt_id": ids.olt, "serial_number": f"T181{tag}99",
        "customer_id": f"C181{tag}", "customer_name": "Customer",
    }
    values.update(overrides)
    return AuthorizeBody(**values)


async def _add_pending(ids, tag):
    async with SessionLocal() as db:
        now = datetime.now(timezone.utc)
        db.add(UnconfiguredOnu(
            olt_id=ids.olt, pon_port_id=ids.pon,
            serial_number=f"T181{tag}99", onu_type="HG8145V5",
            first_seen_at=now, last_seen_at=now))
        await db.commit()


async def test_a181_authorize_pon_penuh_ditolak_tanpa_baris():
    await _require_db()
    tag = _tag()
    ids = await _pon_fixture(tag, max_onus=2, indexes=(1, 2))
    try:
        await _add_pending(ids, tag)
        actor = await _actor(ids.user)
        async with SessionLocal() as db:
            with pytest.raises(ConflictError, match="is full"):
                await onu_service.create_and_enqueue_authorize(
                    db, await _authorize_body(ids, tag), actor)
            await db.rollback()
        async with SessionLocal() as db:
            row = await db.scalar(select(Onu.id).where(
                Onu.serial_number == f"T181{tag}99"))
            assert row is None
        assert await _job_count(ids.olt) == 0
    finally:
        await _cleanup([ids.user], [ids.olt])


async def test_a181_authorize_pon_belum_penuh_tetap_antre():
    await _require_db()
    tag = _tag()
    ids = await _pon_fixture(tag, max_onus=3, indexes=(1, 2))
    try:
        await _add_pending(ids, tag)
        actor = await _actor(ids.user)
        async with SessionLocal() as db:
            job_id = await onu_service.create_and_enqueue_authorize(
                db, await _authorize_body(ids, tag), actor)
            assert job_id
    finally:
        await _cleanup([ids.user], [ids.olt])


async def test_a181_authorize_pon_down_tetap_boleh():
    # Keputusan lama: entry authorize boleh disiapkan selagi PON
    # mati; gerbang penuh tidak boleh ikut menolak PON down yang
    # masih punya slot.
    await _require_db()
    tag = _tag()
    ids = await _pon_fixture(tag, max_onus=3, indexes=(1, 2),
                             oper_state="down")
    try:
        await _add_pending(ids, tag)
        actor = await _actor(ids.user)
        async with SessionLocal() as db:
            job_id = await onu_service.create_and_enqueue_authorize(
                db, await _authorize_body(ids, tag), actor)
            assert job_id
    finally:
        await _cleanup([ids.user], [ids.olt])


async def test_a181_authorize_index_di_atas_kapasitas_tidak_memakan_slot():
    # Kapasitas diturunkan sesudah ONU index 3 terdaftar: slot 2
    # dari 1..2 masih kosong, pick worker pasti menemukan 2,
    # jadi enqueue tidak boleh menolak.
    await _require_db()
    tag = _tag()
    ids = await _pon_fixture(tag, max_onus=2, indexes=(1, 3))
    try:
        await _add_pending(ids, tag)
        actor = await _actor(ids.user)
        async with SessionLocal() as db:
            job_id = await onu_service.create_and_enqueue_authorize(
                db, await _authorize_body(ids, tag), actor)
            assert job_id
    finally:
        await _cleanup([ids.user], [ids.olt])


async def test_a181_authorize_index_eksplisit_perilaku_lama():
    await _require_db()
    tag = _tag()
    ids = await _pon_fixture(tag, max_onus=2, indexes=(1, 2))
    try:
        await _add_pending(ids, tag)
        actor = await _actor(ids.user)
        async with SessionLocal() as db:
            with pytest.raises(ConflictError, match="already in use"):
                await onu_service.create_and_enqueue_authorize(
                    db, await _authorize_body(ids, tag, onu_index=1),
                    actor)
            await db.rollback()
        async with SessionLocal() as db:
            with pytest.raises(ValidationAppError, match=r"1\.\.2"):
                await onu_service.create_and_enqueue_authorize(
                    db, await _authorize_body(ids, tag, onu_index=3),
                    actor)
            await db.rollback()
    finally:
        await _cleanup([ids.user], [ids.olt])


# --- A181-1: move/resync/replace ke PON penuh ------------------------------

async def test_a181_move_ke_pon_penuh_ditolak_di_enqueue():
    await _require_db()
    tag = _tag()
    ids = await _pon_fixture(tag, max_onus=2, indexes=(1, 2),
                             extra_pon=True)
    try:
        # Isi PON tujuan sampai penuh.
        async with SessionLocal() as db:
            for n in (1, 2):
                db.add(Onu(olt_id=ids.olt, pon_port_id=ids.pon2,
                           onu_index=n, serial_number=f"T181{tag}7{n}",
                           config_state="success", status="online"))
            await db.commit()
        actor = await _actor(ids.user)
        async with SessionLocal() as db:
            with pytest.raises(ConflictError, match="is full"):
                await onu_service.enqueue_onu_job_by_id(
                    db, ids.onus[1], "move_onu", actor,
                    {"pon_port_id": ids.pon2})
            await db.rollback()
        assert await _job_count(ids.olt) == 0
    finally:
        await _cleanup([ids.user], [ids.olt])


async def test_a181_move_ke_pon_berruang_tetap_antre():
    await _require_db()
    tag = _tag()
    ids = await _pon_fixture(tag, max_onus=2, indexes=(1, 2),
                             extra_pon=True)
    try:
        actor = await _actor(ids.user)
        async with SessionLocal() as db:
            job_id = await onu_service.enqueue_onu_job_by_id(
                db, ids.onus[1], "move_onu", actor,
                {"pon_port_id": ids.pon2})
            assert job_id
    finally:
        await _cleanup([ids.user], [ids.olt])


async def _failed_indexless(ids, tag):
    async with SessionLocal() as db:
        onu = Onu(olt_id=ids.olt, pon_port_id=ids.pon, onu_index=None,
                  serial_number=f"T181{tag}88", config_state="failed",
                  status="offline")
        db.add(onu)
        await db.commit()
        return onu.id


async def test_a181_resync_index_kosong_pon_penuh_ditolak():
    await _require_db()
    tag = _tag()
    ids = await _pon_fixture(tag, max_onus=2, indexes=(1, 2))
    try:
        failed_id = await _failed_indexless(ids, tag)
        actor = await _actor(ids.user)
        async with SessionLocal() as db:
            with pytest.raises(ConflictError, match="is full"):
                await onu_service.enqueue_onu_job_by_id(
                    db, failed_id, "resync_onu", actor)
            await db.rollback()
        # ONU ber-index di PON penuh yang sama tetap bisa resync:
        # posisinya sudah miliknya, pick tidak berjalan.
        async with SessionLocal() as db:
            job_id = await onu_service.enqueue_onu_job_by_id(
                db, ids.onus[1], "resync_onu", actor)
            assert job_id
    finally:
        await _cleanup([ids.user], [ids.olt])


async def test_a181_replace_index_kosong_pon_penuh_ditolak():
    await _require_db()
    tag = _tag()
    ids = await _pon_fixture(tag, max_onus=2, indexes=(1, 2))
    try:
        failed_id = await _failed_indexless(ids, tag)
        actor = await _actor(ids.user)
        async with SessionLocal() as db:
            with pytest.raises(ConflictError, match="is full"):
                await onu_service.enqueue_onu_job_by_id(
                    db, failed_id, "replace_onu", actor,
                    {"serial_number": f"T181{tag}77"})
            await db.rollback()
    finally:
        await _cleanup([ids.user], [ids.olt])


async def test_a181_bulk_resync_pon_penuh_galat_per_item():
    await _require_db()
    tag = _tag()
    ids = await _pon_fixture(tag, max_onus=2, indexes=(1, 2))
    try:
        await _failed_indexless(ids, tag)
        actor = await _actor(ids.user)
        async with SessionLocal() as db:
            results = await onu_service.enqueue_bulk(
                db, [f"T181{tag}88", f"T181{tag}01"], "resync_onu",
                actor)
        # Serial hasil dinormalisasi bulk (huruf besar): cocokkan
        # tanpa membedakan huruf.
        by_serial = {r["serial_number"].upper(): r for r in results}
        assert by_serial[f"T181{tag}88".upper()]["job_id"] is None
        assert "is full" in by_serial[f"T181{tag}88".upper()]["error"]
        assert by_serial[f"T181{tag}01".upper()]["job_id"]
    finally:
        await _cleanup([ids.user], [ids.olt])


# --- A181-2: create_olt vendor kanonis -------------------------------------

async def test_a181_create_olt_vendor_huruf_besar_diterima():
    await _require_db()
    tag = _tag()
    async with SessionLocal() as db:
        user = User(username=f"t181s_{tag}", full_name=tag,
                    password_hash="x", role="superadmin")
        db.add(user)
        await db.commit()
        user_id = user.id
    olt_id = None
    try:
        actor = SimpleNamespace(id=user_id, role="superadmin",
                                admin_id=None)
        body = OltCreate.model_construct(
            name=f"t181_{tag}", host="192.0.2.77", vendor="ZTE",
            model="ZXA10 C300", cli_protocol="ssh",
            cli_port=28000 + int(tag, 16) % 8000,
            cli_username="admin", cli_password="secret181",
            cli_enable_password=None, snmp_community="public",
            snmp_community_rw=None, snmp_port=161, snmp_version="2c",
            pon_port_count=0, max_onu_per_port=128, location=None,
            owner_id=None, access_user_ids=None)
        async with SessionLocal() as db:
            olt = await olt_service.create_olt(db, body, actor)
            olt_id = olt.id
            assert olt.vendor == "zte"
            assert olt.model == "C300"
    finally:
        await _cleanup([user_id], [olt_id] if olt_id else [])


# --- A181-3: profil TR-069 bawaan wajib aktif -------------------------------

def _profile_body181(tag, **overrides):
    values = {
        "name": f"t181-{tag}", "acs_url": "http://192.0.2.5:7547",
        "username": None, "password": None,
        "periodic_inform_interval": 300, "mgmt_vlan": None,
        "mgmt_priority": 2, "vlan_mode": "management",
        "is_default": False, "is_active": True, "description": None,
    }
    values.update(overrides)
    return values


async def test_a181_profil_bawaan_nonaktif_ditolak():
    await _require_db()
    tag = _tag()
    async with SessionLocal() as db:
        user = User(username=f"t181t_{tag}", full_name=tag,
                    password_hash="x", role="superadmin")
        db.add(user)
        await db.commit()
        actor = SimpleNamespace(id=user.id, role="superadmin",
                                admin_id=None)
        user_id = user.id
    profile_ids = []
    try:
        async with SessionLocal() as db:
            first = await tr069_service.create_profile(
                db, _profile_body181(tag, is_default=True), actor)
            profile_ids.append(first["id"])
        # A181-4: update ber-perubahan nyata harus menjawab
        # profil segar, bukan MissingGreenlet 500 sesudah commit
        # (updated_at onupdate server kedaluwarsa di _profile_out).
        async with SessionLocal() as db:
            renamed = await tr069_service.update_profile(
                db, profile_ids[0], {"name": f"t181-{tag}-baru"}, actor)
            assert renamed["name"] == f"t181-{tag}-baru"
            assert renamed["updated_at"] is not None
        async with SessionLocal() as db:
            with pytest.raises(ValidationAppError, match="default"):
                await tr069_service.create_profile(
                    db, _profile_body181(f"{tag}b", is_default=True,
                                         is_active=False), actor)
            await db.rollback()
        # Bawaan lama tidak ikut mati oleh create yang ditolak.
        async with SessionLocal() as db:
            row = await db.get(Tr069Profile, profile_ids[0])
            assert row.is_default is True and row.is_active is True
        # Menonaktifkan bawaan yang berjalan ditolak.
        async with SessionLocal() as db:
            with pytest.raises(ValidationAppError, match="default"):
                await tr069_service.update_profile(
                    db, profile_ids[0], {"is_active": False}, actor)
            await db.rollback()
        # Menonaktifkan sekaligus melepas bawaan boleh.
        async with SessionLocal() as db:
            out = await tr069_service.update_profile(
                db, profile_ids[0],
                {"is_active": False, "is_default": False}, actor)
            assert out["is_active"] is False
            assert out["is_default"] is False
        # Profil nonaktif tidak bisa dijadikan bawaan.
        async with SessionLocal() as db:
            with pytest.raises(ValidationAppError, match="default"):
                await tr069_service.update_profile(
                    db, profile_ids[0], {"is_default": True}, actor)
            await db.rollback()
        # Mengaktifkan kembali lalu menjadikan bawaan boleh.
        async with SessionLocal() as db:
            out = await tr069_service.update_profile(
                db, profile_ids[0],
                {"is_active": True, "is_default": True}, actor)
            assert out["is_default"] is True
    finally:
        await _cleanup([user_id], [], profile_ids)


# --- B181-1: check constraint DB --------------------------------------------

async def _expect_integrity(make_row):
    async with SessionLocal() as db:
        db.add(make_row())
        with pytest.raises(IntegrityError):
            await db.flush()
        await db.rollback()


async def test_b181_constraint_kolom_mode_onu():
    await _require_db()
    tag = _tag()
    ids = await _pon_fixture(tag, max_onus=8, indexes=(1,))
    try:
        def onu(**kw):
            base = dict(olt_id=ids.olt, pon_port_id=ids.pon,
                        onu_index=2, serial_number=f"T181{tag}C1")
            base.update(kw)
            return Onu(**base)

        await _expect_integrity(lambda: onu(config_method="snmp"))
        await _expect_integrity(lambda: onu(wan_mode="ppoe"))
        await _expect_integrity(lambda: onu(onu_mode="route"))
        await _expect_integrity(lambda: onu(mgmt_ip_mode="auto"))
        await _expect_integrity(lambda: onu(wan_vlan=4095))
        await _expect_integrity(lambda: onu(onu_index=0))
        async with SessionLocal() as db:
            db.add(onu(wan_mode="bridging", onu_mode="bridging",
                       mgmt_ip_mode="inactive", wan_vlan=4094))
            await db.flush()
            await db.rollback()
    finally:
        await _cleanup([ids.user], [ids.olt])


async def test_b181_constraint_master_dan_kapasitas():
    await _require_db()
    tag = _tag()
    ids = await _pon_fixture(tag, max_onus=8, indexes=(1,))
    try:
        await _expect_integrity(lambda: IpPool(
            name=f"t181-{tag}", cidr="10.181.0.0/24", kind="guest"))
        await _expect_integrity(lambda: Splitter(
            name=f"t181-{tag}", type="odp", ratio="1:8", capacity=4,
            olt_id=ids.olt))
        await _expect_integrity(lambda: Splitter(
            name=f"t181-{tag}", type="odp", ratio=None, capacity=8,
            olt_id=ids.olt))
        await _expect_integrity(lambda: Tr069Profile(
            name=f"t181-{tag}", acs_url="http://192.0.2.5:7547",
            is_default=True, is_active=False))
        await _expect_integrity(lambda: Tr069Profile(
            name=f"t181-{tag}", acs_url="http://192.0.2.5:7547",
            mgmt_priority=9))
        await _expect_integrity(lambda: VpnTunnel(
            username=f"t181-{tag}", password_enc=b"x", status="online"))
        await _expect_integrity(lambda: PonPort(
            olt_id=ids.olt, slot=2, port=1, max_onus=0))
        async with SessionLocal() as db:
            db.add(Splitter(name=f"t181-{tag}", type="odp",
                            ratio="1:8", capacity=8, olt_id=ids.olt))
            db.add(IpPool(name=f"t181-{tag}", cidr="10.181.0.0/24",
                          kind="management"))
            await db.flush()
            await db.rollback()
    finally:
        await _cleanup([ids.user], [ids.olt])


def test_b181_head_migrasi_tunggal_181():
    import os
    import subprocess
    import sys

    # Skrip konsol alembic di samping interpreter (pola conftest):
    # import alembic dari cwd backend tertutup direktori migrasi
    # lokal bernama sama.
    alembic_bin = os.path.join(os.path.dirname(sys.executable), "alembic")
    cmd = [alembic_bin, "heads"] if os.path.exists(alembic_bin) else [
        sys.executable, "-c",
        "from alembic.config import main; main()", "heads"]
    root = Path(__file__).resolve().parent.parent
    out = subprocess.run(cmd, cwd=root, capture_output=True,
                         text=True, timeout=60)
    assert out.returncode == 0, out.stderr[-500:]
    heads = [line.split()[0] for line in out.stdout.splitlines()
             if line.strip()]
    assert heads == ["e2130a000085"]  # head indeks nama speed profile ASCII putaran 676
