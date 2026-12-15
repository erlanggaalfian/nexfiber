"""Putaran 650 backend: bukti percobaan handler untuk escape kelaparan.

Escape kelaparan sinkron berkala (_defer_periodic_behind_write)
hanya boleh ditahan percobaan handler yang benar-benar berjalan
dalam jendela DEFER_MAX_AGE. Job terminal se-tipe yang handlernya
tidak pernah jalan (dibatalkan selagi pending, kedaluwarsa
penundaan, gagal pra-device) tidak pernah mencoba connect, jadi
finished_at-nya bukan bukti percobaan: menghitungnya menahan
escape 30 menit lagi dan sinkron berkala tetap basi di belakang
antrean tulis massal. Penanda handler berjalan adalah
handler_started_at, pola exists_other_running_job (185 C2) dan
exists_cli_job_finished_since (182 C2): pembatalan pending
mengosongkannya (224 C2), pembatalan running dan penanda
sukses/gagal terminal mempertahankannya.
"""

from types import SimpleNamespace

import pytest
from sqlalchemy.dialects import postgresql


class _CaptureDb:
    """Sesi palsu: tangkap statement probe, jawab tidak ada baris."""

    def __init__(self):
        self.stmt = None

    async def scalar(self, stmt, *_a, **_kw):
        self.stmt = stmt
        return None


def _job():
    return SimpleNamespace(id=5, job_type="sync_onu_status", olt_id=1,
                           payload={})


@pytest.mark.asyncio
async def test_r650_probe_percobaan_menuntut_handler_berjalan():
    from app.worker import main as worker

    db = _CaptureDb()
    attempt = await worker._last_attempt_at(
        db, _job(), 1, 5, "sync_onu_status", host="192.0.2.1")
    assert attempt is None
    sql = str(db.stmt.compile(dialect=postgresql.dialect()))
    # Job terminal tanpa handler berjalan bukan percobaan connect.
    assert "jobs.handler_started_at IS NOT NULL" in sql
    # Saringan lama tetap: se-tipe, terminal, bukan job penilai.
    assert "jobs.job_type =" in sql
    assert "jobs.id !=" in sql


@pytest.mark.asyncio
async def test_r650_penanda_penolakan_sesi_sendiri_tetap_percobaan():
    from datetime import UTC, datetime

    from app.worker import main as worker

    job = _job()
    worker._mark_session_refused(job)
    marked = worker._session_refused_at(job)
    assert marked is not None
    assert datetime.now(UTC) - marked < worker.DEFER_MAX_AGE
    attempt = await worker._last_attempt_at(
        _CaptureDb(), job, 1, 5, "sync_onu_status", host="192.0.2.1")
    assert attempt == marked
