"""Putaran 296 backend B (tes DB).

B296-1: _reject_if_pon_full membaca PonPort lewat db.get
polos; jalur per-id memuat PonPort parsial
(_ACTION_PON_COLUMNS tanpa max_onus) ke identity map,
sehingga pon_capacity membaca kolom deferred secara
sinkron dan meledak MissingGreenlet (500) untuk
resync/replace ONU ber-index kosong di PON penuh, bukan
409. Baca ulang populate_existing pola cabang move.

B296-2: _lock_olt_row state_only memakai
load_only+populate_existing pada entitas Olt: instance
penuh di identity map pemanggil teracuni (kolom lain
expired, loader options menempel, db.refresh pun hanya
memuat tiga kolom). Akibat: authorize ke PON tanpa
override max_onus meledak MissingGreenlet saat
pon_capacity membaca olt.max_onu_per_port, dan
create_olt mengembalikan Olt yang vendor/modelnya tidak
bisa dibaca. state_only kini membaca kolom keadaan
(+ max_onu_per_port) dan mengembalikan Olt transien.
"""

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, select, text

from app.core.db import SessionLocal, engine
from app.core.exceptions import ConflictError
from app.models.activity_log import ActivityLog
from app.models.job import Job
from app.models.olt import Olt, PonPort
from app.models.onu import Onu
from app.models.unconfigured_onu import UnconfiguredOnu
from app.models.user import User
from app.schemas.olt import OltCreate
from app.schemas.onu import AuthorizeBody
from app.services import olt_service, onu_service


async def _require_db():
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception:
        pytest.skip("Postgres is not terjangkau")


def _tag():
    return uuid.uuid4().hex[:8]


async def _cleanup(user_ids=(), olt_ids=()):
    async with SessionLocal() as db:
        if olt_ids:
            onu_ids = (await db.execute(select(Onu.id).where(
                Onu.olt_id.in_(list(olt_ids))))).scalars().all()
            if onu_ids:
                await db.execute(delete(ActivityLog).where(
                    ActivityLog.onu_id.in_(onu_ids)))
            await db.execute(delete(ActivityLog).where(
                ActivityLog.olt_id.in_(list(olt_ids))))
            await db.execute(delete(Job).where(
                Job.olt_id.in_(list(olt_ids))))
            await db.execute(delete(UnconfiguredOnu).where(
                UnconfiguredOnu.olt_id.in_(list(olt_ids))))
            await db.execute(delete(Onu).where(
                Onu.olt_id.in_(list(olt_ids))))
            await db.execute(delete(PonPort).where(
                PonPort.olt_id.in_(list(olt_ids))))
            await db.execute(delete(Olt).where(
                Olt.id.in_(list(olt_ids))))
        if user_ids:
            await db.execute(delete(ActivityLog).where(
                ActivityLog.user_id.in_(list(user_ids))))
            await db.execute(delete(User).where(
                User.id.in_(list(user_ids))))
        await db.commit()


async def _fixture(tag, *, pon_max_onus):
    async with SessionLocal() as db:
        user = User(username=f"t296_{tag}", full_name=tag,
                    password_hash="x", role="admin")
        db.add(user)
        await db.commit()
        olt = Olt(name=f"t296_{tag}", host="192.0.2.81", vendor="zte",
                  model="C320", cli_protocol="ssh",
                  cli_port=29000 + int(tag, 16) % 8000,
                  cli_username="admin", cli_password_enc=b"x",
                  snmp_community_enc=b"x", snmp_port=161,
                  snmp_version="2c", pon_port_count=1,
                  max_onu_per_port=128, owner_id=user.id,
                  is_active=True)
        db.add(olt)
        await db.commit()
        pon = PonPort(olt_id=olt.id, slot=1, port=1,
                      max_onus=pon_max_onus)
        db.add(pon)
        await db.commit()
        return SimpleNamespace(user=user.id, olt=olt.id, pon=pon.id)


async def _add_onu(ids, tag, suffix, *, onu_index, config_state="success"):
    async with SessionLocal() as db:
        onu = Onu(olt_id=ids.olt, pon_port_id=ids.pon,
                  serial_number=f"T296{tag}{suffix}".upper(),
                  customer_id=f"C296{tag}{suffix}",
                  customer_name="Customer", onu_index=onu_index,
                  config_state=config_state, status="offline")
        db.add(onu)
        await db.commit()
        return onu.id


# --- B296-2: authorize PON tanpa override tidak 500 -----------------------

async def test_b296_authorize_pon_tanpa_override_antre():
    await _require_db()
    tag = _tag()
    ids = await _fixture(tag, pon_max_onus=None)
    try:
        async with SessionLocal() as db:
            pend = UnconfiguredOnu(
                olt_id=ids.olt, pon_port_id=ids.pon,
                serial_number=f"T296{tag}P".upper(),
                first_seen_at=datetime.now(UTC),
                last_seen_at=datetime.now(UTC))
            db.add(pend)
            await db.commit()
            serial = pend.serial_number
        actor = SimpleNamespace(id=ids.user, role="admin", admin_id=None)
        body = AuthorizeBody.model_construct(
            olt_id=ids.olt, serial_number=serial,
            customer_id=f"C296{tag}", customer_name="Customer",
            address=None, name=None, description=None, phone=None,
            contact=None, external_id=None, onu_type=None,
            onu_type_id=None, vlan_id=None,
            download_speed_profile_id=None,
            upload_speed_profile_id=None, line_profile_id=None,
            srv_profile_id=None, zone_id=None, splitter_id=None,
            splitter_port=None, preset_id=None, onu_mode=None,
            wan_mode=None, pppoe_username=None, pppoe_password=None,
            latitude=None, longitude=None, onu_index=None)
        async with SessionLocal() as db:
            onu_id = await onu_service.create_and_enqueue_authorize(
                db, body, actor)
        assert onu_id is not None
    finally:
        await _cleanup([ids.user], [ids.olt])


async def test_b296_create_olt_vendor_terbaca_sesudah_commit():
    await _require_db()
    tag = _tag()
    async with SessionLocal() as db:
        user = User(username=f"t296s_{tag}", full_name=tag,
                    password_hash="x", role="superadmin")
        db.add(user)
        await db.commit()
        user_id = user.id
    olt_id = None
    try:
        actor = SimpleNamespace(id=user_id, role="superadmin",
                                admin_id=None)
        body = OltCreate.model_construct(
            name=f"t296_{tag}", host="192.0.2.82", vendor="ZTE",
            model="ZXA10 C300", cli_protocol="ssh",
            cli_port=28000 + int(tag, 16) % 8000,
            cli_username="admin", cli_password="secret123",
            cli_enable_password=None, snmp_community="public",
            snmp_community_rw=None, snmp_port=161, snmp_version="2c",
            pon_port_count=0, max_onu_per_port=128, location=None,
            owner_id=None, access_user_ids=None)
        async with SessionLocal() as db:
            olt = await olt_service.create_olt(db, body, actor)
            olt_id = olt.id
            # Instance hasil create tidak teracuni kunci
            # state_only start_chain: atribut terbaca sinkron.
            assert olt.vendor == "zte"
            assert olt.model == "C300"
    finally:
        await _cleanup([user_id], [olt_id] if olt_id else [])


# --- B296-1: resync index kosong PON penuh menjawab 409 --------------------

async def test_b296_resync_index_kosong_pon_penuh_409():
    await _require_db()
    tag = _tag()
    ids = await _fixture(tag, pon_max_onus=1)
    try:
        await _add_onu(ids, tag, "1", onu_index=1)
        failed_id = await _add_onu(
            ids, tag, "2", onu_index=None, config_state="failed")
        actor = SimpleNamespace(id=ids.user, role="admin", admin_id=None)
        async with SessionLocal() as db:
            with pytest.raises(ConflictError, match="is full"):
                await onu_service.enqueue_onu_job_by_id(
                    db, failed_id, "resync_onu", actor)
    finally:
        await _cleanup([ids.user], [ids.olt])
