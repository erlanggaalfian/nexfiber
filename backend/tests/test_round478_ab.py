"""Putaran 478 (rotasi A API + B lapisan data) — tes.

Filter Configured/ekspor zone_id dan splitter_id (_master_filter_checks)
hanya menilai kepemilikan master. Penerima akses bersama OLT melihat
nama zone/splitter pemilik utama pada Detail/daftar ONU dalam
scope-nya (config-options sudah mengakui zone terpasang itu putaran
469), tetapi memfilter daftar dengan zone/splitter terpasang itu
dijawab 404 seolah masternya tidak ada, padahal filter FK-nya sendiri
akan cocok. Perbaikan: master yang terpasang pada ONU aktif dalam
scope pemanggil ikut sah difilter; master tenant lain tanpa ONU
ter-scope yang memasangnya tetap 404.
"""

import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, text
from sqlalchemy.dialects import postgresql

from app.core.db import SessionLocal, engine
from app.core.exceptions import NotFoundError
from app.core.rbac import scope_olt_ids
from app.models.activity_log import ActivityLog
from app.models.job import Job
from app.models.olt import Olt, OltAccess, PonPort
from app.models.onu import Onu, OnuSignalHistory
from app.models.splitter import Splitter
from app.models.user import User
from app.models.zone import Zone
from app.services import onu_service


def _sql(stmt) -> str:
    return str(stmt.compile(
        dialect=postgresql.dialect(),
        compile_kwargs={"literal_binds": True}))


def test_cabang_zone_splitter_memuat_master_terpasang():
    """Unit tanpa DB: kedua cabang memuat subquery ONU ter-scope."""
    admin = SimpleNamespace(id=7, role="admin", admin_id=None)
    checks = onu_service._master_filter_checks(
        admin, {"zone_ids": ["11"], "splitter_ids": ["42"]},
        scope_olt_ids(admin))
    by_label = {label: _sql(stmt) for label, _ids, stmt in checks}
    assert "onus.zone_id IN (11)" in by_label["Zone"]
    assert "zones.owner_id" in by_label["Zone"]
    assert "onus.splitter_id IN (42)" in by_label["Splitter"]
    # Visibilitas lama tetap ada (putaran 214/217).
    assert "splitters.zone_id IS NULL" in by_label["Splitter"]


async def _require_db():
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception:
        pytest.skip("Postgres tidak terjangkau")


def _tag():
    return uuid.uuid4().hex[:8]


def _user(tag, suffix):
    return User(username=f"t478{suffix}_{tag}", full_name=tag,
                password_hash="x", role="admin", admin_id=None)


async def _fixture(tag):
    """Pemilik OLT+zone+splitter, penerima akses bersama, tenant lain.

    ONU pemilik terpasang zone+splitter pemilik; zone/splitter tenant
    lain tidak terpasang pada ONU mana pun dalam scope penerima.
    """
    async with SessionLocal() as db:
        owner = _user(tag, "a")
        recipient = _user(tag, "b")
        other = _user(tag, "z")
        db.add_all([owner, recipient, other])
        await db.flush()
        olt = Olt(name=f"t478_{tag}", host="192.0.2.78", vendor="zte",
                  model="C320", cli_username="x", cli_password_enc=b"x",
                  snmp_community_enc=b"x", owner_id=owner.id,
                  cli_port=27000 + int(tag, 16) % 8000,
                  pon_port_count=2, max_onu_per_port=128)
        db.add(olt)
        await db.flush()
        db.add(OltAccess(olt_id=olt.id, user_id=recipient.id))
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        db.add(pon)
        await db.flush()
        zone = Zone(owner_id=owner.id, name=f"Zone {tag}")
        other_zone = Zone(owner_id=other.id, name=f"ZonaLain {tag}")
        db.add_all([zone, other_zone])
        await db.flush()
        splitter = Splitter(zone_id=zone.id, olt_id=olt.id,
                            pon_port_id=pon.id, name=f"ODP {tag}",
                            type="odp", ratio="1:8", capacity=8)
        other_splitter = Splitter(zone_id=other_zone.id, olt_id=None,
                                  name=f"ODP-Lain {tag}", type="odp",
                                  ratio="1:8", capacity=8)
        db.add_all([splitter, other_splitter])
        await db.flush()
        onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                  serial_number=f"T478{tag}A", zone_id=zone.id,
                  splitter_id=splitter.id, splitter_port=1)
        db.add(onu)
        await db.flush()
        ids = SimpleNamespace(
            owner=owner.id, recipient=recipient.id, other=other.id,
            olt=olt.id, zone=zone.id, other_zone=other_zone.id,
            splitter=splitter.id, other_splitter=other_splitter.id,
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
            ActivityLog.user_id.in_(
                [ids.owner, ids.recipient, ids.other])))
        await db.execute(delete(Splitter).where(Splitter.id.in_(
            [ids.splitter, ids.other_splitter])))
        await db.execute(delete(OltAccess).where(
            OltAccess.olt_id == ids.olt))
        await db.execute(delete(PonPort).where(PonPort.olt_id == ids.olt))
        await db.execute(delete(Zone).where(Zone.id.in_(
            [ids.zone, ids.other_zone])))
        await db.execute(delete(Olt).where(Olt.id == ids.olt))
        await db.execute(delete(User).where(User.id.in_(
            [ids.owner, ids.recipient, ids.other])))
        await db.commit()


def _actor(user_id):
    return SimpleNamespace(id=user_id, role="admin", admin_id=None)


async def _search(db, actor, **kw):
    return await onu_service.search_onus(
        db, actor, q=None, sort="serial", page=1, size=50, **kw)


@pytest.mark.asyncio
async def test_filter_master_terpasang_penerima_akses_bersama():
    await _require_db()
    ids = await _fixture(_tag())
    try:
        async with SessionLocal() as db:
            for kw in ({"zone_ids": [str(ids.zone)]},
                       {"splitter_ids": [str(ids.splitter)]},
                       {"zone_id": ids.zone},
                       {"splitter_id": ids.splitter}):
                rows, total = await _search(db, _actor(ids.recipient), **kw)
                assert total == 1, kw
                assert [r.id for r in rows] == [ids.onu], kw
    finally:
        await _cleanup(ids)


@pytest.mark.asyncio
async def test_filter_master_tenant_lain_tetap_404():
    await _require_db()
    ids = await _fixture(_tag())
    try:
        async with SessionLocal() as db:
            for kw in ({"zone_ids": [str(ids.other_zone)]},
                       {"splitter_ids": [str(ids.other_splitter)]}):
                with pytest.raises(NotFoundError):
                    await _search(db, _actor(ids.recipient), **kw)
                await db.rollback()
    finally:
        await _cleanup(ids)
