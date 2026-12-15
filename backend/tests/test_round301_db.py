"""Tes DB putaran 301 (C301-1 tahanan zombie lintas onu_id,
C301-2 dedup cleanup ACS lintas OLT).

Berpenjaga skip tanpa Postgres lokal, pola test_round299_cd.
"""
import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import pytest

from app.repositories import job_repo


async def _db_up():
    from sqlalchemy import text

    from app.core.db import engine

    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


async def _seed_olt(db, tag, suffix, user_id, cli_port):
    from app.core.security import encrypt_secret
    from app.models.olt import Olt, PonPort

    olt = Olt(name=f"r301_{tag}_{suffix}", host="192.0.2.62",
              vendor="zte", model="C320", cli_username="x",
              cli_password_enc=encrypt_secret("x"),
              snmp_community_enc=encrypt_secret("x"),
              owner_id=user_id, pon_port_count=16, cli_port=cli_port)
    db.add(olt)
    await db.flush()
    pon = PonPort(olt_id=olt.id, slot=1, port=1)
    db.add(pon)
    await db.flush()
    return olt, pon


async def _seed_onu(db, tag, olt, pon, index, suffix):
    from app.models.onu import Onu

    onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=index,
              serial_number=f"ZTEG{tag[:4].upper()}{suffix}",
              status="online", config_state="success")
    db.add(onu)
    await db.flush()
    return onu


async def test_c301_1_zombie_level_olt_dan_cleanup_ditahan():
    """Zombie set_vlan_ports (onu_id NULL) menahan kandidat ACS
    se-OLT dan kandidat cleanup tanpa onu_id; kandidat OLT
    lain bebas. Sesudah jendela lewat keduanya terklaim."""
    from conftest import park_foreign_pending_jobs, purge_test_graph, unpark_pending_jobs

    from app.core.db import SessionLocal, engine
    from app.models.job import Job
    from app.models.user import User

    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    now = datetime.now(UTC)
    ids = {}
    parked = []
    try:
        async with SessionLocal() as db:
            user = User(username=f"r301c1_{tag}", full_name=tag,
                        password_hash="x", role="admin")
            db.add(user)
            await db.flush()
            olt1, pon1 = await _seed_olt(
                db, tag, "a", user.id, 20000 + int(tag, 16) % 30000)
            olt2, pon2 = await _seed_olt(
                db, tag, "b", user.id, 30000 + int(tag, 16) % 30000)
            onu1 = await _seed_onu(db, tag, olt1, pon1, 1, "0001")
            onu2 = await _seed_onu(db, tag, olt2, pon2, 1, "0002")
            zombie = Job(job_type="set_vlan_ports", olt_id=olt1.id,
                         onu_id=None, status="failed",
                         error_code="JobTimeoutError", run_after=now,
                         created_by=user.id,
                         finished_at=now - timedelta(seconds=10))
            held_acs = Job(job_type="tr069_set_params", olt_id=olt1.id,
                           onu_id=onu1.id, status="pending",
                           payload={"section": "wan_mode", "fields": {}},
                           run_after=now, created_by=user.id)
            held_cleanup = Job(
                job_type="tr069_delete_device", olt_id=olt1.id,
                onu_id=None, status="pending",
                payload={"cleanup_device_id": f"dev-{tag}",
                         "cleanup_onu_id": onu1.id},
                run_after=now, created_by=user.id)
            free = Job(job_type="tr069_set_params", olt_id=olt2.id,
                       onu_id=onu2.id, status="pending",
                       payload={"section": "wan_mode", "fields": {}},
                       run_after=now, created_by=user.id)
            db.add_all([zombie, held_acs, held_cleanup, free])
            await db.commit()
            ids = {"user": user.id, "olt1": olt1.id, "olt2": olt2.id,
                   "zombie": zombie.id, "held_acs": held_acs.id,
                   "held_cleanup": held_cleanup.id, "free": free.id}
        parked = await park_foreign_pending_jobs(set(ids.values()))
        async with SessionLocal() as db:
            claimed = await job_repo.claim_next(db, "uji-zombie-301")
            assert claimed is not None and claimed.id == ids["free"]
            await db.rollback()
        async with SessionLocal() as db:
            zombie = await db.get(Job, ids["zombie"])
            zombie.finished_at = datetime.now(UTC) - timedelta(seconds=400)
            await db.commit()
        got = set()
        for _ in range(2):
            async with SessionLocal() as db:
                claimed = await job_repo.claim_next(db, "uji-zombie-301")
                assert claimed is not None
                got.add(claimed.id)
                await db.commit()
        assert got == {ids["held_acs"], ids["held_cleanup"]}
    finally:
        if ids:
            await purge_test_graph(
                olt_ids=[ids["olt1"], ids["olt2"]],
                user_ids=[ids["user"]])
            await unpark_pending_jobs(parked)
        await engine.dispose()


async def test_c301_2_dedup_cleanup_lintas_olt_terserialisasi():
    """Dua transaksi bersamaan mengantre cleanup device yang
    sama dari OLT berbeda: transaksi kedua menunggu kunci
    advisory per device, lalu mengembalikan job pertama;
    hanya satu cleanup aktif yang ada."""
    from conftest import purge_test_graph
    from sqlalchemy import func, select

    from app.core.db import SessionLocal, engine
    from app.models.job import Job
    from app.models.user import User
    from app.services import job_service

    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    device_id = f"dev301-{tag}"
    ids = {}
    try:
        async with SessionLocal() as db:
            user = User(username=f"r301c2_{tag}", full_name=tag,
                        password_hash="x", role="admin")
            db.add(user)
            await db.flush()
            olt1, _pon1 = await _seed_olt(
                db, tag, "a", user.id, 20000 + int(tag, 16) % 30000)
            olt2, _pon2 = await _seed_olt(
                db, tag, "b", user.id, 30000 + int(tag, 16) % 30000)
            await db.commit()
            ids = {"user": user.id, "olt1": olt1.id, "olt2": olt2.id}

        payload = {"cleanup_device_id": device_id, "cleanup_onu_id": 1}
        async with SessionLocal() as db_a:
            job_a = await job_service.enqueue(
                db_a, "tr069_delete_device", olt_id=ids["olt1"],
                payload=dict(payload), created_by=ids["user"])
            await db_a.flush()
            job_a_id = job_a.id

            async def _enqueue_b():
                async with SessionLocal() as db_b:
                    job_b = await job_service.enqueue(
                        db_b, "tr069_delete_device", olt_id=ids["olt2"],
                        payload=dict(payload), created_by=ids["user"])
                    await db_b.commit()
                    return job_b.id

            task_b = asyncio.create_task(_enqueue_b())
            await asyncio.sleep(0.5)
            assert not task_b.done(), \
                "enqueue lintas OLT tidak menunggu kunci per device"
            await db_a.commit()
            job_b_id = await asyncio.wait_for(task_b, timeout=10)
        assert job_b_id == job_a_id
        async with SessionLocal() as db:
            count = await db.scalar(
                select(func.count()).select_from(Job).where(
                    Job.job_type == "tr069_delete_device",
                    Job.payload["cleanup_device_id"].astext == device_id))
            assert count == 1
    finally:
        if ids:
            await purge_test_graph(
                olt_ids=[ids["olt1"], ids["olt2"]],
                user_ids=[ids["user"]])
        await engine.dispose()


async def test_c301_3_fifo_lintas_level_vlan():
    """delete_vlan pending (run_after masa depan) menahan
    set_onu_vlan ke VLAN yang sama; VLAN berbeda bebas."""
    from conftest import (park_foreign_pending_jobs, purge_test_graph,
                          unpark_pending_jobs)

    from app.core.db import SessionLocal, engine
    from app.models.job import Job
    from app.models.user import User

    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    now = datetime.now(UTC)
    ids = {}
    parked = []
    try:
        async with SessionLocal() as db:
            user = User(username=f"r301c3_{tag}", full_name=tag,
                        password_hash="x", role="admin")
            db.add(user)
            await db.flush()
            olt, pon = await _seed_olt(
                db, tag, "a", user.id, 20000 + int(tag, 16) % 30000)
            onu = await _seed_onu(db, tag, olt, pon, 1, "0003")
            # Kandidat bebas di ONU lain (315 F4): dua job
            # set_onu_vlan aktif untuk ONU yang sama mustahil
            # di produksi (indeks anti-numpuk per ONU menolak
            # yang kedua), dan gerbang FIFO per ONU (299 C3)
            # akan menahan kandidat se-ONU di belakang job
            # tertahan apa pun VLAN-nya. Yang dinilai tes ini
            # adalah gerbang lintas level bertarget VLAN:
            # kandidat ONU lain ke VLAN berbeda bebas.
            onu_free = await _seed_onu(db, tag, olt, pon, 2, "0004")
            older = Job(job_type="delete_vlan", olt_id=olt.id,
                        onu_id=None, status="pending",
                        payload={"vlan_db_id": 4242},
                        run_after=now + timedelta(seconds=600),
                        created_by=user.id)
            held = Job(job_type="set_onu_vlan", olt_id=olt.id,
                       onu_id=onu.id, status="pending",
                       payload={"vlan_id": 4242},
                       run_after=now, created_by=user.id)
            free = Job(job_type="set_onu_vlan", olt_id=olt.id,
                       onu_id=onu_free.id, status="pending",
                       payload={"vlan_id": 7777},
                       run_after=now, created_by=user.id)
            db.add_all([older, held, free])
            await db.commit()
            ids = {"user": user.id, "olt": olt.id, "older": older.id,
                   "held": held.id, "free": free.id}
        parked = await park_foreign_pending_jobs(set(ids.values()))
        async with SessionLocal() as db:
            claimed = await job_repo.claim_next(db, "uji-fifo-301")
            assert claimed is not None and claimed.id == ids["free"]
            await db.rollback()
        async with SessionLocal() as db:
            older = await db.get(Job, ids["older"])
            older.status = "cancelled"
            older.finished_at = now
            await db.commit()
        async with SessionLocal() as db:
            claimed = await job_repo.claim_next(db, "uji-fifo-301")
            assert claimed is not None and claimed.id == ids["held"]
            await db.rollback()
    finally:
        if ids:
            await purge_test_graph(olt_ids=[ids["olt"]],
                                   user_ids=[ids["user"]])
            await unpark_pending_jobs(parked)
        await engine.dispose()


async def test_c301_5_sapuan_sukses_skip_tidak_meracuni():
    """Cleanup sukses-skip lama tidak menghalangi sapuan
    mengantre ulang sesudah holder terhapus dan cleanup
    berikutnya gagal terminal (pemburu C H3)."""
    from conftest import purge_test_graph
    from sqlalchemy import select

    from app.core.db import SessionLocal, engine
    from app.models.job import Job
    from app.models.onu import Onu
    from app.models.user import User
    from app.services.housekeeping_service import sweep_orphan_acs_cleanups

    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    now = datetime.now(UTC)
    device_id = f"dev301s-{tag}"
    ids = {}
    try:
        async with SessionLocal() as db:
            user = User(username=f"r301c5_{tag}", full_name=tag,
                        password_hash="x", role="admin")
            db.add(user)
            await db.flush()
            olt, pon = await _seed_olt(
                db, tag, "a", user.id, 20000 + int(tag, 16) % 30000)
            onu = await _seed_onu(db, tag, olt, pon, 1, "0005")
            onu.deleted_at = now
            onu.genieacs_device_id = device_id
            skip_ok = Job(
                job_type="tr069_delete_device", olt_id=olt.id,
                onu_id=None, status="success",
                payload={"cleanup_device_id": device_id,
                         "cleanup_onu_id": onu.id},
                run_after=now, created_by=user.id,
                finished_at=now - timedelta(hours=3))
            failed = Job(
                job_type="tr069_delete_device", olt_id=olt.id,
                onu_id=None, status="failed",
                payload={"cleanup_device_id": device_id,
                         "cleanup_onu_id": onu.id},
                run_after=now, created_by=user.id,
                finished_at=now - timedelta(hours=2))
            db.add_all([skip_ok, failed])
            await db.commit()
            ids = {"user": user.id, "olt": olt.id, "onu": onu.id}
        async with SessionLocal() as db:
            queued = await sweep_orphan_acs_cleanups(db, now=now)
            assert queued >= 1
            fresh = (await db.execute(
                select(Job).where(
                    Job.job_type == "tr069_delete_device",
                    Job.status == "pending",
                    Job.payload["cleanup_device_id"].astext
                    == device_id))).scalars().all()
            assert len(fresh) == 1
    finally:
        if ids:
            await purge_test_graph(olt_ids=[ids["olt"]],
                                   user_ids=[ids["user"]])
        await engine.dispose()
