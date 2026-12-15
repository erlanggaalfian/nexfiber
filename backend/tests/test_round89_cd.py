"""Putaran 89 (rotasi backend C job/worker + D integrasi device).

Temuan dan perbaikan yang dipaku tes ini:

- C1: rantai onboarding berputar tanpa akhir bila enqueue tahap
  ConflictError tanpa job aktif (OLT dinonaktifkan di tengah
  pemajuan): tahap ditandai running berjob_id kosong dan
  _advance_one mengantre ulang selamanya, memblokir tick scheduler.
  Kini konflik tanpa job aktif dilempar ulang, rantai dibatalkan
  jujur, dan loop pemajuan punya batas iterasi.
- C2: job pending yatim belongs to OLT nonaktif/terhapus (balapan
  enqueue melawan nonaktifkan/hapus) is not pernah diklaim dan
  is not pernah mencapai recheck worker, jadi tertinggal pending
  selamanya or berjalan basi after reaktivasi. claim_next kini
  menyapu dan membatalkannya dalam transaksi klaim yang sama.

Tes DB nyata skip bila Postgres mati (pola test_round68_cd).
"""

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import delete, text

from app.core.db import SessionLocal, engine
from app.core.exceptions import ConflictError
from app.models.job import Job
from app.models.olt import Olt
from app.models.user import User
from app.repositories import job_repo
from app.services import job_service, olt_onboarding


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


def _stage() -> dict:
    return {"key": "test_connection", "label": "Connection check",
            "job_type": "test_connection", "status": "pending",
            "job_id": None, "started_at": None, "finished_at": None,
            "error": None, "count": None}


# --- C1: konflik enqueue tanpa job aktif tidak memutar rantai ---------------

async def test_enqueue_stage_konflik_tanpa_job_aktif_dilempar(monkeypatch):
    monkeypatch.setattr(olt_onboarding, "_existing_job_id",
                        AsyncMock(return_value=None))
    monkeypatch.setattr(job_service, "enqueue",
                        AsyncMock(side_effect=ConflictError("OLT nonaktif")))
    stage = _stage()
    with pytest.raises(ConflictError):
        await olt_onboarding._enqueue_stage(AsyncMock(), 7, stage, None)
    # Tahap tidak ditandai running berjob_id kosong.
    assert stage["job_id"] is None
    assert stage["status"] == "pending"


async def test_enqueue_stage_konflik_mengadopsi_job_aktif(monkeypatch):
    monkeypatch.setattr(olt_onboarding, "_existing_job_id",
                        AsyncMock(side_effect=[None, 42]))
    monkeypatch.setattr(job_service, "enqueue",
                        AsyncMock(side_effect=ConflictError("job aktif")))
    stage = _stage()
    await olt_onboarding._enqueue_stage(AsyncMock(), 7, stage, None)
    assert stage["job_id"] == 42
    assert stage["status"] == "running"


def _running_record() -> dict:
    now = datetime.now(UTC)
    record = olt_onboarding._blank(now, "uji", None)
    record["state"] = "running"
    return record


def _fake_db_active_olt() -> SimpleNamespace:
    async def _get(_model, _id):
        return SimpleNamespace(deleted_at=None, is_active=True)
    return SimpleNamespace(get=_get)


async def test_advance_chain_konflik_membatalkan_rantai(monkeypatch):
    record = _running_record()
    monkeypatch.setattr(olt_onboarding, "_load",
                        AsyncMock(side_effect=[record, record]))
    monkeypatch.setattr(olt_onboarding, "_advance_one",
                        AsyncMock(side_effect=ConflictError("OLT nonaktif")))
    cancel = AsyncMock()
    monkeypatch.setattr(olt_onboarding, "cancel_chain", cancel)
    monkeypatch.setattr(olt_onboarding, "_save", AsyncMock())
    out = await olt_onboarding.advance_chain(_fake_db_active_olt(), 7)
    assert out is record
    cancel.assert_awaited_once()
    assert cancel.await_args.args[2] == "OLT deleted/deactivated"


async def test_advance_chain_loop_tanpa_kemajuan_berhenti(monkeypatch):
    record = _running_record()
    monkeypatch.setattr(olt_onboarding, "_load",
                        AsyncMock(side_effect=[record, record]))
    advance = AsyncMock(return_value=True)  # selalu True, state tak berubah
    monkeypatch.setattr(olt_onboarding, "_advance_one", advance)
    cancel = AsyncMock()
    monkeypatch.setattr(olt_onboarding, "cancel_chain", cancel)
    monkeypatch.setattr(olt_onboarding, "_save", AsyncMock())
    out = await olt_onboarding.advance_chain(_fake_db_active_olt(), 7)
    assert out is record
    assert advance.await_count == 4 * len(record["stages"]) + 8
    cancel.assert_awaited_once()
    assert cancel.await_args.args[2] == "Sync chain made no progress"


# --- C2: sapuan job pending OLT nonaktif/terhapus ----------------------------

async def test_sapuan_memanggil_batal_per_olt(monkeypatch):
    # Putaran 121: sapuan satu UPDATE untuk semua OLT nonaktif
    # (bukan 1-2 UPDATE per OLT); baris authorize yang ikut batal
    # tetap menutup baris configuring-nya lewat UPDATE kedua.
    rows = [SimpleNamespace(onu_id=11, job_type="authorize_onu"),
            SimpleNamespace(onu_id=12, job_type="reboot_onu"),
            SimpleNamespace(onu_id=None, job_type="sync_olt_metrics")]

    class _Result:
        def all(self):
            return rows

    db = SimpleNamespace(execute=AsyncMock(return_value=_Result()))
    total = await job_repo.cancel_pending_for_inactive_olts(db)
    assert total == 3
    assert db.execute.await_count == 2
    sweep_stmt = str(db.execute.await_args_list[0].args[0])
    assert "EXISTS" in sweep_stmt and "jobs" in sweep_stmt


async def test_sapuan_sesi_palsu_tanpa_scalars_dilewati():
    class _Result:
        def scalar_one_or_none(self):
            return None

    db = SimpleNamespace(execute=AsyncMock(return_value=_Result()))
    assert await job_repo.cancel_pending_for_inactive_olts(db) == 0


async def test_claim_next_membatalkan_job_yatim_olt_nonaktif():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    async with SessionLocal() as db:
        user = User(username=f"r89_{tag}", full_name="r89",
                    password_hash="x", role="admin")
        db.add(user)
        await db.flush()
        olt = Olt(name=f"r89_{tag}", host="192.0.2.89", vendor="zte",
                  model="C320", cli_username="x", cli_password_enc=b"x",
                  snmp_community_enc=b"x", owner_id=user.id,
                  pon_port_count=8, cli_port=24089, is_active=False)
        db.add(olt)
        await db.flush()
        # Job pending yatim: lahir sesudah cancel_pending_for_olt
        # (balapan enqueue vs nonaktifkan). run_after jauh ke depan
        # supaya worker nyata tidak mengklaimnya sebelum tes ini;
        # sapuan tidak peduli run_after.
        job = Job(job_type="backup_olt_config", status="pending",
                  olt_id=olt.id,
                  run_after=datetime.now(UTC) + timedelta(days=1),
                  attempts=0, max_attempts=3)
        db.add(job)
        await db.commit()
        job_id, olt_id, user_id = job.id, olt.id, user.id
    try:
        async with SessionLocal() as db:
            claimed = await job_repo.claim_next(db, "worker-r89")
            await db.commit()
        # Job yatim tidak diklaim (klaim boleh mengambil job lain
        # milik OLT aktif, tetapi bukan yang ini).
        assert claimed is None or claimed.id != job_id
        async with SessionLocal() as db:
            row = await db.get(Job, job_id)
        assert row.status == "cancelled"
        assert row.error_message == "Cancelled: OLT deleted/disabled"
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(Job).where(Job.olt_id == olt_id))
            await db.execute(delete(Olt).where(Olt.id == olt_id))
            await db.execute(delete(User).where(User.id == user_id))
            await db.commit()
            await engine.dispose()
