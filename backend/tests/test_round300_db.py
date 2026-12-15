"""Putaran 300 backend A/B — tes DB.

A300-1: bulk_state_summary membaca keadaan hidup ber-scope:
serial tenant lain dan serial ter-soft-delete sama-sama missing
(keberadaan tenant lain tidak bocor), admin_state NULL unknown.
A300-2: get_user per id menjawab 404 untuk baris ter-soft-delete
dan baris di luar scope Admin pemanggil.
B300-1: skema hasil migrasi penuh mencapai head pada Postgres
tanpa pg_trgm (migrasi e2130a000004 berpenjaga ekstensi).
"""

import uuid

import pytest
from sqlalchemy import delete, text

from app.core.db import SessionLocal, engine
from app.core.exceptions import NotFoundError
from app.models.olt import Olt, PonPort
from app.models.onu import Onu
from app.models.user import User
from app.services import onu_service, user_service


async def _require_db():
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception:
        pytest.skip("Postgres tidak terjangkau")


def _tag():
    return uuid.uuid4().hex[:8]


def _user(tag, suffix, role="admin", admin_id=None):
    return User(username=f"t300{suffix}_{tag}", full_name=tag,
                password_hash="x", role=role, admin_id=admin_id)


def _olt(tag, owner_id, suffix=""):
    return Olt(name=f"t300{suffix}_{tag}", host="192.0.2.63", vendor="zte",
               model="C320", cli_username="x", cli_password_enc=b"x",
               snmp_community_enc=b"x", owner_id=owner_id,
               cli_port=26000 + (int(tag, 16)
                                 + sum(map(ord, suffix)) * 977) % 8000,
               pon_port_count=2, max_onu_per_port=128)


def _onu(tag, olt_id, pon_id, suffix, admin_state):
    return Onu(olt_id=olt_id, pon_port_id=pon_id,
               serial_number=f"T300{suffix}{tag}".upper()[:20],
               status="online", config_state="success",
               admin_state=admin_state)


async def _cleanup(user_ids=(), olt_ids=()):
    async with SessionLocal() as db:
        if olt_ids:
            await db.execute(delete(Onu).where(Onu.olt_id.in_(list(olt_ids))))
            await db.execute(delete(PonPort).where(
                PonPort.olt_id.in_(list(olt_ids))))
            await db.execute(delete(Olt).where(Olt.id.in_(list(olt_ids))))
        if user_ids:
            await db.execute(delete(User).where(
                User.id.in_(list(user_ids)), User.admin_id.is_not(None)))
            await db.execute(delete(User).where(
                User.id.in_(list(user_ids))))
        await db.commit()


@pytest.mark.asyncio
async def test_a300_1_summary_scope_and_soft_delete():
    await _require_db()
    tag = _tag()
    user_ids, olt_ids = [], []
    try:
        async with SessionLocal() as db:
            owner = _user(tag, "a")
            other = _user(tag, "b")
            db.add_all([owner, other])
            await db.flush()
            user_ids += [owner.id, other.id]
            olt_a = _olt(tag, owner.id, "a")
            olt_b = _olt(tag, other.id, "b")
            db.add_all([olt_a, olt_b])
            await db.flush()
            olt_ids += [olt_a.id, olt_b.id]
            pon_a = PonPort(olt_id=olt_a.id, slot=1, port=1)
            pon_b = PonPort(olt_id=olt_b.id, slot=1, port=1)
            db.add_all([pon_a, pon_b])
            await db.flush()
            disabled = _onu(tag, olt_a.id, pon_a.id, "D", "disabled")
            unknown = _onu(tag, olt_a.id, pon_a.id, "U", None)
            deleted = _onu(tag, olt_a.id, pon_a.id, "X", "disabled")
            foreign = _onu(tag, olt_b.id, pon_b.id, "F", "disabled")
            db.add_all([disabled, unknown, deleted, foreign])
            await db.flush()
            from datetime import UTC, datetime

            deleted.deleted_at = datetime.now(UTC)
            await db.commit()
            serials = [disabled.serial_number, unknown.serial_number,
                       deleted.serial_number, foreign.serial_number]
            actor = await db.get(User, owner.id)
            out = await onu_service.bulk_state_summary(db, serials, actor)
            assert out["total"] == 4
            assert out["disabled"] == 1
            assert out["unknown"] == 1
            # Terhapus dan tenant lain satu ember missing.
            assert out["missing"] == 2
            assert out["all_disabled"] is False
            out = await onu_service.bulk_state_summary(
                db, [disabled.serial_number], actor)
            assert out["all_disabled"] is True
    finally:
        await _cleanup(user_ids, olt_ids)


@pytest.mark.asyncio
async def test_a300_2_get_user_deleted_and_out_of_scope_404():
    await _require_db()
    tag = _tag()
    user_ids = []
    try:
        async with SessionLocal() as db:
            admin_a = _user(tag, "a")
            admin_b = _user(tag, "b")
            db.add_all([admin_a, admin_b])
            await db.flush()
            user_ids += [admin_a.id, admin_b.id]
            child = _user(tag, "c", role="user", admin_id=admin_a.id)
            db.add(child)
            await db.flush()
            user_ids.append(child.id)
            await db.commit()
            actor_a = await db.get(User, admin_a.id)
            out = await user_service.get_user(db, child.id, actor_a)
            assert out.id == child.id
            actor_b = await db.get(User, admin_b.id)
            with pytest.raises(NotFoundError):
                await user_service.get_user(db, child.id, actor_b)
            from datetime import UTC, datetime

            row = await db.get(User, child.id)
            row.deleted_at = datetime.now(UTC)
            row.is_active = False
            await db.commit()
            with pytest.raises(NotFoundError):
                await user_service.get_user(db, child.id, actor_a)
    finally:
        await _cleanup(user_ids)


@pytest.mark.asyncio
async def test_b300_2_unknown_job_type_does_not_poison_claim_or_list():
    """Nilai enum job_type dari deploy masa depan (rollback kode
    tanpa restore DB) tidak boleh meledakkan klaim/daftar job:
    bacaan toleran meneruskan string mentah dan jalur handler
    tak dikenal menutupnya deterministik."""
    await _require_db()
    from app.repositories import job_repo
    from app.services import job_service

    tag = _tag()
    user_ids, olt_ids = [], []
    try:
        async with engine.begin() as conn:
            await conn.execute(text(
                "ALTER TYPE job_type ADD VALUE IF NOT EXISTS "
                "'future_job_300'"))
        async with SessionLocal() as db:
            owner = _user(tag, "p")
            db.add(owner)
            await db.flush()
            user_ids.append(owner.id)
            olt = _olt(tag, owner.id, "p")
            db.add(olt)
            await db.flush()
            olt_ids.append(olt.id)
            await db.commit()
            await db.execute(text(
                "INSERT INTO jobs (job_type, status, olt_id, payload, "
                "priority, attempts, max_attempts, run_after, "
                "created_at, updated_at) VALUES ('future_job_300', "
                "'pending', :olt, '{}', 100, 0, 3, now(), now(), now())"),
                {"olt": olt.id})
            await db.commit()
            from app.core.rbac import scope_olt_ids

            rows, total = await job_service.list_jobs_with_total(
                db, scope_olt_ids(owner), limit=50, offset=0)
            assert any(r.job_type == "future_job_300" for r in rows)
            from conftest import park_foreign_pending_jobs, unpark_pending_jobs

            poison_id = next(r.id for r in rows
                             if r.job_type == "future_job_300")
            parked = await park_foreign_pending_jobs({poison_id})
            try:
                claimed = await job_repo.claim_next(db, "uji-racun-300")
                assert claimed is not None
                assert claimed.job_type == "future_job_300"
                await db.rollback()
            finally:
                await unpark_pending_jobs(parked)
    finally:
        async with SessionLocal() as db:
            if olt_ids:
                from app.models.job import Job

                await db.execute(delete(Job).where(
                    Job.olt_id.in_(olt_ids)))
                await db.commit()
        await _cleanup(user_ids, olt_ids)


@pytest.mark.asyncio
async def test_b300_1_migrated_schema_at_head():
    await _require_db()
    async with engine.connect() as conn:
        version = (await conn.execute(
            text("SELECT version_num FROM alembic_version"))).scalar()
    assert version == "e2130a000085"  # head indeks nama speed profile ASCII putaran 676


@pytest.mark.asyncio
async def test_a300_6_onu_logs_pagination_reaches_oldest():
    await _require_db()
    from app.models.activity_log import ActivityLog

    tag = _tag()
    user_ids, olt_ids = [], []
    try:
        async with SessionLocal() as db:
            owner = _user(tag, "l")
            db.add(owner)
            await db.flush()
            user_ids.append(owner.id)
            olt = _olt(tag, owner.id, "l")
            db.add(olt)
            await db.flush()
            olt_ids.append(olt.id)
            pon = PonPort(olt_id=olt.id, slot=1, port=1)
            db.add(pon)
            await db.flush()
            onu = _onu(tag, olt.id, pon.id, "L", "enabled")
            db.add(onu)
            await db.flush()
            from datetime import UTC, datetime, timedelta

            base = datetime.now(UTC)
            for i in range(3):
                db.add(ActivityLog(
                    created_at=base + timedelta(seconds=i),
                    action=f"t300.log{i}", entity_type="onu",
                    entity_id=str(onu.id), success=True,
                    onu_id=onu.id, user_id=owner.id, olt_id=olt.id))
            await db.commit()
            serial = onu.serial_number
        async with SessionLocal() as db:
            actor = await db.get(User, user_ids[0])
            page1, total = await onu_service.onu_logs_with_total(
                db, serial, 2, actor, offset=0)
            page2, total2 = await onu_service.onu_logs_with_total(
                db, serial, 2, actor, offset=2)
        assert total == total2 == 3
        assert [r.action for r in page1] == ["t300.log2", "t300.log1"]
        assert [r.action for r in page2] == ["t300.log0"]
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(ActivityLog).where(
                ActivityLog.action.like("t300.log%")))
            await db.commit()
        await _cleanup(user_ids, olt_ids)


@pytest.mark.asyncio
async def test_b300_4_none_jsonb_columns_write_sql_null():
    await _require_db()
    from app.models.job import Job

    tag = _tag()
    user_ids, olt_ids = [], []
    try:
        async with SessionLocal() as db:
            owner = _user(tag, "n")
            db.add(owner)
            await db.flush()
            user_ids.append(owner.id)
            olt = _olt(tag, owner.id, "n")
            olt.uplink_snapshot = None
            db.add(olt)
            await db.flush()
            olt_ids.append(olt.id)
            job = Job(job_type="sync_unconfigured", status="pending",
                      payload={}, result=None, olt_id=olt.id)
            db.add(job)
            await db.flush()
            is_null = await db.scalar(text(
                "SELECT result IS NULL FROM jobs WHERE id = :i"),
                {"i": job.id})
            snap_null = await db.scalar(text(
                "SELECT uplink_snapshot IS NULL FROM olts WHERE id = :i"),
                {"i": olt.id})
            assert is_null is True and snap_null is True
            await db.execute(delete(Job).where(Job.id == job.id))
            await db.commit()
    finally:
        await _cleanup(user_ids, olt_ids)
