"""Putaran 217 (rotasi A API + B lapisan data) — tes.

A217-1: cek keberadaan filter of splitter on Configured/ekspor
(_master_filter_checks) only meValue pemilik zone, is not mengikuti
owned_splitter putaran 214. Splitter auto-provision tanpa zone yang
terikat OLT dalam scope tampil di daftar of splitter dan dropdown,
tetapi filter splitter_id-nya dijawab 404 "Splitter tidak
ditemukan" padahal ONU-nya nyata. Perbaikan: cabang Splitter
memakai master_data_repo.owned_splitter (satu definisi visibilitas).

A217-2: PATCH of splitter tanpa zone yang mengosongkan olt_id mencabut
satu-satunya jangkar visibilitasnya (owned_splitter: zone NULL +
olt_id dalam scope). Bentuk lama menerima PATCH, commit, lalu
baca-balik akhir menjawab 404 atas of splitter yang masih ditempeli
ONU dan cannot be lagi dikelola/dihapus pemiliknya. Perbaikan:
tolak 422 mengosongkan olt_id selagi zone efektif kosong; mengisi
zone on PATCH yang sama tetap boleh melepas OLT.
"""

import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, select, text
from sqlalchemy.dialects import postgresql

from app.core.db import SessionLocal, engine
from app.core.exceptions import NotFoundError, ValidationAppError
from app.core.rbac import scope_olt_ids
from app.models.activity_log import ActivityLog
from app.models.job import Job
from app.models.olt import Olt, PonPort
from app.models.onu import Onu, OnuSignalHistory
from app.models.splitter import Splitter
from app.models.user import User
from app.models.zone import Zone
from app.schemas.master_data import SplitterUpdate
from app.services import master_data_service, onu_service


def test_a2171_splitter_filter_predicate_matches_owned_splitter():
    """Unit tanpa DB: cabang Splitter cek filter contains cabang
    tanpa-zone ber-OLT dalam scope, not only pemilik zone."""
    admin = SimpleNamespace(id=7, role="admin", admin_id=None)
    checks = onu_service._master_filter_checks(
        admin, {"splitter_ids": ["42"]}, scope_olt_ids(admin))
    splitter_checks = [c for c in checks if c[0] == "Splitter"]
    assert len(splitter_checks) == 1
    sql = str(splitter_checks[0][2].compile(
        dialect=postgresql.dialect(),
        compile_kwargs={"literal_binds": True}))
    assert "splitters.zone_id IS NULL" in sql
    assert "splitters.olt_id IN" in sql
    assert "zones.owner_id" in sql


async def _require_db():
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception:
        pytest.skip("Postgres is not terjangkau")


def _tag():
    return uuid.uuid4().hex[:8]


def _user(tag, suffix, role="admin", admin_id=None):
    return User(username=f"t217{suffix}_{tag}", full_name=tag,
                password_hash="x", role=role, admin_id=admin_id)


def _olt(tag, owner_id):
    return Olt(name=f"t217_{tag}", host="192.0.2.62", vendor="zte",
               model="C320", cli_username="x", cli_password_enc=b"x",
               snmp_community_enc=b"x", owner_id=owner_id,
               cli_port=27000 + int(tag, 16) % 8000,
               pon_port_count=2, max_onu_per_port=128)


async def _fixture(tag):
    """Admin pemilik OLT + admin lain + superadmin; splitter
    auto-provision tanpa zone ber-OLT admin, of splitter ber-zone
    admin, of splitter ber-zone admin lain; satu ONU di splitter
    tanpa zone."""
    async with SessionLocal() as db:
        admin = _user(tag, "a")
        other = _user(tag, "z")
        root = _user(tag, "r", role="superadmin")
        db.add_all([admin, other, root])
        await db.flush()
        olt = _olt(tag, admin.id)
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        db.add(pon)
        await db.flush()
        zone = Zone(owner_id=admin.id, name=f"Zone {tag}")
        other_zone = Zone(owner_id=other.id, name=f"ZonaLain {tag}")
        db.add_all([zone, other_zone])
        await db.flush()
        zoneless = Splitter(zone_id=None, olt_id=olt.id, pon_port_id=pon.id,
                            name=f"ODP-AP {tag}", type="odp",
                            ratio="1:8", capacity=8)
        zoned = Splitter(zone_id=zone.id, olt_id=olt.id,
                         name=f"ODP-Z {tag}", type="odp",
                         ratio="1:8", capacity=8)
        foreign = Splitter(zone_id=other_zone.id, olt_id=None,
                           name=f"ODP-F {tag}", type="odp",
                           ratio="1:8", capacity=8)
        db.add_all([zoneless, zoned, foreign])
        await db.flush()
        onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                  serial_number=f"T217{tag}A", zone_id=None,
                  splitter_id=zoneless.id, splitter_port=1)
        db.add(onu)
        await db.flush()
        ids = SimpleNamespace(
            admin=admin.id, other=other.id, root=root.id, olt=olt.id,
            zone=zone.id, other_zone=other_zone.id,
            zoneless=zoneless.id, zoned=zoned.id, foreign=foreign.id,
            onu=onu.id)
        await db.commit()
        return ids


async def _cleanup(ids):
    async with SessionLocal() as db:
        await db.execute(delete(ActivityLog).where(
            ActivityLog.onu_id == ids.onu))
        await db.execute(delete(Job).where(Job.onu_id == ids.onu))
        await db.execute(delete(OnuSignalHistory).where(
            OnuSignalHistory.onu_id == ids.onu))
        await db.execute(delete(Onu).where(Onu.id == ids.onu))
        await db.execute(delete(ActivityLog).where(
            ActivityLog.user_id.in_([ids.admin, ids.other, ids.root])))
        await db.execute(delete(Splitter).where(Splitter.id.in_(
            [ids.zoneless, ids.zoned, ids.foreign])))
        await db.execute(delete(PonPort).where(PonPort.olt_id == ids.olt))
        await db.execute(delete(Zone).where(Zone.id.in_(
            [ids.zone, ids.other_zone])))
        await db.execute(delete(Olt).where(Olt.id == ids.olt))
        await db.execute(delete(User).where(User.id.in_(
            [ids.admin, ids.other, ids.root])))
        await db.commit()


def _actor(user_id, role="admin", admin_id=None):
    return SimpleNamespace(id=user_id, role=role, admin_id=admin_id)


async def _search(db, actor, **kw):
    return await onu_service.search_onus(
        db, actor, q=None, sort="serial", page=1, size=50, **kw)


@pytest.mark.asyncio
async def test_a2171_zoneless_splitter_filter_returns_onu():
    await _require_db()
    ids = await _fixture(_tag())
    try:
        async with SessionLocal() as db:
            rows, total = await _search(
                db, _actor(ids.admin), splitter_ids=[str(ids.zoneless)])
            assert total == 1
            assert [r.id for r in rows] == [ids.onu]
            # Jalur tunggal warisan memakai cabang yang sama.
            rows, total = await _search(
                db, _actor(ids.admin), splitter_id=ids.zoneless)
            assert total == 1
    finally:
        await _cleanup(ids)


@pytest.mark.asyncio
async def test_a2171_zoneless_splitter_filter_other_tenant_404():
    await _require_db()
    ids = await _fixture(_tag())
    try:
        async with SessionLocal() as db:
            with pytest.raises(NotFoundError):
                await _search(db, _actor(ids.other),
                              splitter_ids=[str(ids.zoneless)])
            # Splitter ber-zone pemilik lain tetap 404 bagi admin.
            with pytest.raises(NotFoundError):
                await _search(db, _actor(ids.admin),
                              splitter_ids=[str(ids.foreign)])
            # Superadmin tetap lolos untuk splitter tanpa zone.
            rows, total = await _search(
                db, _actor(ids.root, role="superadmin"),
                splitter_ids=[str(ids.zoneless)])
            assert total == 1
    finally:
        await _cleanup(ids)


@pytest.mark.asyncio
async def test_a2172_clear_olt_on_zoneless_splitter_rejected():
    await _require_db()
    ids = await _fixture(_tag())
    try:
        async with SessionLocal() as db:
            with pytest.raises(ValidationAppError):
                await master_data_service.update_splitter(
                    db, ids.zoneless, SplitterUpdate(olt_id=None),
                    _actor(ids.admin))
            await db.rollback()
            # Splitter tetap terlihat pemiliknya sesudah penolakan.
            detail = await master_data_service.get_splitter(
                db, ids.zoneless, _actor(ids.admin))
            assert detail.id == ids.zoneless
            assert detail.olt_id == ids.olt
    finally:
        await _cleanup(ids)


@pytest.mark.asyncio
async def test_a2172_clear_olt_with_zone_same_patch_ok():
    await _require_db()
    ids = await _fixture(_tag())
    try:
        async with SessionLocal() as db:
            detail = await master_data_service.update_splitter(
                db, ids.zoneless,
                SplitterUpdate(olt_id=None, pon_port_id=None,
                               zone_id=ids.zone),
                _actor(ids.admin))
            assert detail.zone_id == ids.zone
            assert detail.olt_id is None
            # Splitter ber-zone sejak awal tetap boleh melepas OLT.
            detail = await master_data_service.update_splitter(
                db, ids.zoned, SplitterUpdate(olt_id=None),
                _actor(ids.admin))
            assert detail.olt_id is None
    finally:
        await _cleanup(ids)
