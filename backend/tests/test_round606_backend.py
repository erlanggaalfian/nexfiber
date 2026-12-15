"""Putaran 606 backend: recheck pembuat job menilai must_change_password.

Flag must_change_password menyala sesudah job antre (reset kata
sandi admin atau PATCH user) menangguhkan wewenang sesi pembuat di
semua endpoint (deps.get_current_user menjawab 403, stream SSE
sejak putaran 600), tetapi recheck wewenang worker hanya menilai
deleted_at, is_active, cakupan OLT, dan peran manager. Job tulis
yang antre sebelum flag menyala tetap dieksekusi dengan wewenang
basi, kelas yang sama dengan penurunan peran dan penonaktifan yang
sudah membatalkan job di recheck ini.
"""

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.models.job import Job
from app.models.olt import Olt
from app.models.user import User
from app.worker import main as worker_main


async def _run_job(monkeypatch, must_change: bool) -> dict:
    now = datetime.now(UTC)
    token = now
    job = SimpleNamespace(
        id=31, job_type="pon_port_admin", status="running",
        started_at=token, created_at=now, first_claimed_at=now,
        created_by=7, onu_id=None, olt_id=8, payload={})
    olt = SimpleNamespace(
        id=8, deleted_at=None, is_active=True, host="192.0.2.8",
        cli_port=23, snmp_port=161)
    creator = SimpleNamespace(
        id=7, role="admin", admin_id=None, deleted_at=None,
        is_active=True, must_change_password=must_change)
    captured: dict = {}

    class _RunDb:
        async def get(self, model, _id, populate_existing=False):
            if model is Job:
                return job
            if model is Olt:
                return olt
            if model is User:
                return creator
            return None

        async def scalar(self, _stmt):
            if "error_code" in str(_stmt):
                return None
            return 8

        async def execute(self, stmt, *_a, **_kw):
            if "users.role" in str(stmt):
                return SimpleNamespace(
                    first=lambda: (creator.id, creator.role,
                                   creator.admin_id,
                                   creator.deleted_at,
                                   creator.is_active,
                                   creator.must_change_password),
                    rowcount=1)
            return SimpleNamespace(rowcount=0)

        async def commit(self):
            pass

        async def rollback(self):
            pass

    class _SessionCtx:
        async def __aenter__(self):
            return _RunDb()

        async def __aexit__(self, *_exc):
            return False

    async def fake_lock(_db, _olt_id, timeout_ms=None):
        return olt, True

    async def fake_hb(_job_id, stop, _token):
        await stop.wait()

    async def fake_execute(*_a, **_kw):
        captured["executed"] = True

    async def fake_cancel(_db, _job, reason, started_at=None):
        captured["cancelled"] = reason
        return True

    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def fake_cli_lock(_dkey):
        yield True

    monkeypatch.setattr(worker_main, "SessionLocal", lambda: _SessionCtx())
    monkeypatch.setattr(worker_main.olt_repo, "try_lock_olt", fake_lock)
    monkeypatch.setattr(worker_main, "olt_cli_lock", fake_cli_lock)
    monkeypatch.setattr(worker_main, "_heartbeat_loop", fake_hb)
    monkeypatch.setattr(worker_main, "_execute_with_heartbeat", fake_execute)
    monkeypatch.setattr(worker_main.job_repo, "cancel_claimed", fake_cancel)
    monkeypatch.setattr(worker_main, "scope_olt_ids", lambda _u: None)
    await worker_main.run_job(31, 8, token)
    return captured


@pytest.mark.asyncio
async def test_pembuat_must_change_password_dibatalkan(monkeypatch):
    captured = await _run_job(monkeypatch, must_change=True)
    assert "executed" not in captured
    assert "no longer authorized" in captured["cancelled"]


@pytest.mark.asyncio
async def test_pembuat_tanpa_flag_tetap_jalan(monkeypatch):
    captured = await _run_job(monkeypatch, must_change=False)
    assert captured.get("executed") is True
    assert "cancelled" not in captured


@pytest.mark.asyncio
async def test_load_job_creator_memuat_flag_tanpa_hash():
    statements = []

    class _Db:
        async def execute(self, stmt, *_a, **_kw):
            statements.append(stmt)
            return SimpleNamespace(
                first=lambda: (7, "admin", None, None, True, True))

    creator = await worker_main._load_job_creator(_Db(), 7)
    assert creator.must_change_password is True
    sql = str(statements[0].compile(
        compile_kwargs={"literal_binds": True})).lower()
    assert "users.must_change_password" in sql
    assert "password_hash" not in sql
