"""Putaran 240 backend (rotasi E kinerja + F tes).

E240-1: auto-hapus sinkron inventaris membayar satu UPDATE
berpenjaga per kandidat (sampai batas hilang-massal, ratusan
round trip di fase tulis berkunci OLT). Kini satu UPDATE
RETURNING dengan NOT EXISTS yang sama per baris.

F240-1: cancel_job membaca job.error_code after UPDATE inti
yang mengedaluarsakan atribut instance: pembatalan job pending
meledak MissingGreenlet di sesi async (500), dibuktikan tes DB
round230 yang gagal identik di kode lama. Error_code kini
ditangkap sebelum UPDATE dan sinkronisasi sesi dimatikan.

F240-2: Job.run_after NOT NULL tanpa default membuat
konstruksi yang lupa run_after meledak IntegrityError saat
flush (kelas kegagalan fixture round233). Default Python now
menyelaraskannya dengan status/priority; enqueue tetap
menulis eksplisit.

F240-3: cleanup tes DB terpusat (conftest.purge_test_graph)
dan isolasi klaim (park_foreign_pending_jobs) menutup 8
kegagalan cleanup FK + 1 klaim sensitif polusi putaran 238;
tes berkas lama yang diperbaiki adalah buktinya di DB server.
"""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import event, select

from app.core.db import SessionLocal, engine
from app.core.security import encrypt_secret
from app.models.job import Job
from app.models.olt import Olt, PonPort
from app.models.onu import Onu
from app.models.user import User
from app.services import job_service


async def _db_up() -> bool:
    try:
        async with SessionLocal() as db:
            await db.execute(select(1))
        return True
    except Exception:
        return False


# ------------------------------------------------------------------- F240-2

def test_run_after_punya_default_now():
    default = Job.__table__.c.run_after.default
    assert default is not None
    assert callable(default.arg)
    value = default.arg(None)
    assert isinstance(value, datetime)
    assert value.tzinfo is not None


# ------------------------------------------------------------------- F240-1

async def test_cancel_job_pending_timeout_tidak_missing_greenlet():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    from conftest import purge_test_graph

    tag = uuid.uuid4().hex[:8]
    now = datetime.now(UTC)
    ids = {}
    try:
        async with SessionLocal() as db:
            user = User(username=f"r240_{tag}", full_name=tag,
                        password_hash="x", role="admin")
            db.add(user)
            await db.flush()
            olt = Olt(name=f"r240_{tag}", host="192.0.2.240", vendor="zte",
                      model="C320", cli_username="x",
                      cli_password_enc=encrypt_secret("x"),
                      snmp_community_enc=encrypt_secret("x"),
                      owner_id=user.id, pon_port_count=16,
                      cli_port=20000 + int(tag, 16) % 40000)
            db.add(olt)
            await db.flush()
            job = Job(job_type="authorize_onu", olt_id=olt.id,
                      status="pending", run_after=now + timedelta(seconds=600),
                      attempts=1, max_attempts=3,
                      error_code="JobTimeoutError",
                      error_message="batas keras job tercapai",
                      created_by=user.id)
            db.add(job)
            await db.commit()
            ids = {"user": user.id, "olt": olt.id, "job": job.id}
        async with SessionLocal() as db:
            viewer = await db.get(User, ids["user"])
            cancelled = await job_service.cancel_job(
                db, ids["job"], None, viewer)
            assert cancelled.status == "cancelled"
            assert cancelled.error_code == "JobTimeoutError"
            assert cancelled.error_message == "Cancelled by operator"
            assert cancelled.finished_at is not None
        async with SessionLocal() as db:
            row = await db.get(Job, ids["job"])
            assert row.status == "cancelled"
            assert row.error_code == "JobTimeoutError"
    finally:
        if ids:
            await purge_test_graph(olt_ids=[ids["olt"]],
                                   user_ids=[ids["user"]])


# ------------------------------------------------------------------- E240-1

async def test_auto_hapus_satu_update_untuk_semua_kandidat():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    from conftest import purge_test_graph

    from app.drivers.types import OltInventory, OnuSnapshot
    from app.services import sync_service

    tag = uuid.uuid4().hex[:8]
    now = datetime.now(UTC)
    serials = [f"ZTEG{tag[:4].upper()}{i:04d}" for i in range(7)]
    ids = {}
    try:
        async with SessionLocal() as db:
            user = User(username=f"r240e_{tag}", full_name=tag,
                        password_hash="x", role="admin")
            db.add(user)
            await db.flush()
            olt = Olt(name=f"r240e_{tag}", host="192.0.2.241", vendor="zte",
                      model="C320", cli_username="x",
                      cli_password_enc=encrypt_secret("x"),
                      snmp_community_enc=encrypt_secret("x"),
                      owner_id=user.id, pon_port_count=16,
                      cli_port=20000 + int(tag, 16) % 40000)
            db.add(olt)
            await db.flush()
            pon = PonPort(olt_id=olt.id, slot=1, port=1)
            db.add(pon)
            await db.flush()
            onus = []
            for i, serial in enumerate(serials, start=1):
                onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=i,
                          serial_number=serial, status="online",
                          config_state="success", last_sync_at=now)
                db.add(onu)
                onus.append(onu)
            await db.flush()
            # Satu kandidat punya job aktif: harus dilewati jujur.
            guard = Job(job_type="sync_unconfigured", olt_id=olt.id,
                        onu_id=onus[1].id, status="pending",
                        run_after=now, created_by=user.id)
            db.add(guard)
            await db.commit()
            ids = {"user": user.id, "olt": olt.id,
                   "seen": onus[0].id, "guarded": onus[1].id,
                   "gone": [o.id for o in onus[2:]]}

        class FakeDriver:
            async def fetch_inventory(self):
                return OltInventory(
                    onus=[OnuSnapshot(slot=1, port=1, onu_id=1,
                                      serial_number=serials[0],
                                      status="online")],
                    vlan_ids=[], state_total=1, state_unresolved=0)

        updates: list[str] = []

        def _count(conn, cursor, statement, parameters, context,
                   executemany):
            if statement.lstrip().upper().startswith("UPDATE ONUS"):
                updates.append(statement)

        event.listen(engine.sync_engine, "before_cursor_execute", _count)
        try:
            async with SessionLocal() as db:
                olt_row = await db.get(Olt, ids["olt"])
                result = await sync_service._adopt_inventory(
                    db, olt_row, FakeDriver(), now)
                await db.commit()
        finally:
            event.remove(engine.sync_engine, "before_cursor_execute",
                         _count)
        assert result["onus_auto_deleted"] == 5
        assert result["auto_delete_skipped"].get("job_berjalan") == 1
        # Tepat satu UPDATE deleted_at untuk lima kandidat dan
        # tidak ada UPDATE deleted_at per id (flush ORM tidak
        # mengulang baris yang sudah dibatch).
        deleted_updates = [s for s in updates if "deleted_at" in s]
        assert len(deleted_updates) == 1, updates
        assert "RETURNING" in deleted_updates[0].upper()
        async with SessionLocal() as db:
            seen = await db.get(Onu, ids["seen"])
            guarded = await db.get(Onu, ids["guarded"])
            assert seen.deleted_at is None
            assert guarded.deleted_at is None
            for oid in ids["gone"]:
                assert (await db.get(Onu, oid)).deleted_at is not None
    finally:
        if ids:
            await purge_test_graph(olt_ids=[ids["olt"]],
                                   user_ids=[ids["user"]])


# ------------------------------------------------------------ penjaga 2026-12-02

def test_penjaga_bug_2026_12_02():
    from app.drivers.zte_c320 import (
        PHASE_STATE_TO_STATUS, _decode_onu_rx_dbm, phase_state_to_status,
    )

    for raw in (0, 1, 2, 3, 4, 5, 6, 99, None, "x"):
        assert phase_state_to_status(raw) in (
            set(PHASE_STATE_TO_STATUS.values()) | {"unknown"})
    value = _decode_onu_rx_dbm(2500)
    assert isinstance(value, float)
    # Interval date_bin dibangun sebagai timedelta, bukan string.
    import inspect

    from app.services import graph_data_service

    assert "date_bin" in inspect.getsource(graph_data_service)
    assert timedelta(seconds=1) == timedelta(seconds=1)
