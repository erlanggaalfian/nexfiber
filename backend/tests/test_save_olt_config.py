"""Auto save konfigurasi OLT per jam (keputusan pemilik 2026-12-01):
job save_olt_config menjalankan `write` di OLT tiap 60 menit.

Yang dikunci di sini:
- handler terdaftar dan jadwal interval 60 menit terpasang;
- kegagalan write = job gagal (CommandRejectedError) SETELAH log aktivitas
  di-commit, supaya jejak CLI tidak hilang oleh rollback _fail worker;
"""

from types import SimpleNamespace

import pytest

from app.core.exceptions import CommandRejectedError
from app.drivers.types import DriverResult
from app.services import sync_service
from app.worker import handlers, schedules


async def test_save_job_registered_and_scheduled_hourly():
    assert "save_olt_config" in handlers.HANDLERS
    scheduler = schedules.start_scheduler()
    try:
        jobs = [j for j in scheduler.get_jobs() if list(j.args) == ["save_olt_config"]]
        assert len(jobs) == 1
        assert jobs[0].trigger.interval.total_seconds() == 3600
    finally:
        scheduler.shutdown(wait=False)


class _SaveDb:
    def __init__(self):
        self.added: list = []
        self.commits = 0

    def add(self, obj):
        self.added.append(obj)

    async def flush(self):
        return None

    async def commit(self):
        self.commits += 1


class _SaveDriver:
    def __init__(self, result: DriverResult):
        self.result = result

    async def save_config(self):
        return self.result


def _olt():
    return SimpleNamespace(id=31, status=None, last_sync_at=None, last_error=None)


async def test_save_success_logs_and_marks_olt_ok():
    db = _SaveDb()
    driver = _SaveDriver(DriverResult(
        success=True, raw_command="write",
        raw_output="Writing configuration into flash....[OK]"))
    out = await sync_service.save_olt_config(db, _olt(), driver)
    assert out == {"saved": True}
    logs = [o for o in db.added if getattr(o, "action", None) == "olt.save_config"]
    assert len(logs) == 1 and logs[0].success is True
    assert "[OK]" in logs[0].raw_output


async def test_save_failure_logs_commits_then_raises():
    db = _SaveDb()
    driver = _SaveDriver(DriverResult(
        success=False, raw_command="write", raw_output="Collecting...",
        message="'write' tidak selesai ([OK] tidak muncul)"))
    with pytest.raises(CommandRejectedError):
        await sync_service.save_olt_config(db, _olt(), driver)
    logs = [o for o in db.added if getattr(o, "action", None) == "olt.save_config"]
    assert len(logs) == 1 and logs[0].success is False
    # Log harus selamat dari rollback _fail worker: di-commit sebelum raise.
    assert db.commits == 1
