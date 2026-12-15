"""Putaran 453 (rotasi E kinerja + F tes).

E453-1: sapuan cleanup ACS yatim per jam
(housekeeping_service.sweep_orphan_acs_cleanups) memuat SELURUH
riwayat job tr069_delete_device untuk device pada halaman
keyset-nya (sampai 800 device) tanpa saringan status/waktu,
padahal penilaian Python sesudahnya hanya memakai dua himpunan:
cleanup aktif (pending/running) dan cleanup non-sukses yang
selesai di dalam jendela jeda satu jam dua sisi. Device yatim
yang cleanup-nya gagal berulang diantre ulang tiap jam selama
retensi job 180 hari, jadi satu device bisa menyumbang ribuan
baris historis yang tidak pernah memengaruhi keputusan sapuan,
dan hasil tak terbatas itu diangkut + diiterasi tiap jam per
halaman. Saringan SQL kini mencerminkan persis dua himpunan
yang dinilai itu; indeks parsial ix_jobs_cleanup_device
(INCLUDE status, finished_at) tetap melayani saringannya
secara index-only.
"""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy.dialects import postgresql

from app.services import housekeeping_service, job_service


class _SweepDb:
    """Fake sesi: halaman ONU terhapus, lalu baris cleanup."""

    def __init__(self, cleanup_rows):
        self.statements = []
        self._cleanup_rows = cleanup_rows
        self.committed = False

    async def execute(self, stmt, *a, **k):
        self.statements.append(stmt)
        if len(self.statements) == 1:
            rows = [(1, 10, "dev-aktif"), (2, 10, "dev-jeda"),
                    (3, 10, "dev-bebas")]
        elif len(self.statements) == 2:
            rows = self._cleanup_rows
        else:
            # Halaman keyset berikutnya kosong: sapuan berhenti.
            rows = []
        return SimpleNamespace(all=lambda: rows)

    async def commit(self):
        self.committed = True


async def _run_sweep(monkeypatch, cleanup_rows, now):
    queued_calls = []

    async def fake_enqueue(db, *, olt_id, cleanups, created_by):
        queued_calls.append((olt_id, list(cleanups), created_by))
        return list(cleanups)

    monkeypatch.setattr(
        job_service, "enqueue_acs_cleanups", fake_enqueue)
    db = _SweepDb(cleanup_rows)
    queued = await housekeeping_service.sweep_orphan_acs_cleanups(
        db, now=now)
    return db, queued, queued_calls


@pytest.mark.asyncio
async def test_e453_1_query_cleanup_terbatas_status_dan_jendela_jeda(
        monkeypatch):
    now = datetime(2026, 12, 13, 5, 0, tzinfo=UTC)
    db, queued, queued_calls = await _run_sweep(
        monkeypatch,
        [("dev-aktif", "pending", None),
         ("dev-jeda", "failed", now - timedelta(minutes=5))],
        now)
    # Perilaku tidak berubah: aktif dan dalam jeda menahan,
    # device bebas diantre.
    assert queued == 1
    assert queued_calls == [(10, [(3, "dev-bebas")], None)]
    assert db.committed
    # Query cleanup (statement kedua) wajib menyaring di SQL
    # persis himpunan yang dinilai: aktif, atau non-sukses
    # selesai di dalam jendela jeda dua sisi. Tanpa saringan
    # ini seluruh riwayat cleanup device ikut terangkut.
    stmt = db.statements[1]
    compiled = stmt.compile(dialect=postgresql.dialect())
    sql = str(compiled)
    assert "jobs.status IN" in sql
    assert "jobs.finished_at >" in sql
    assert "jobs.finished_at <" in sql
    params = list(compiled.params.values())
    cooldown = housekeeping_service.ACS_CLEANUP_SWEEP_COOLDOWN
    assert now - cooldown in params
    assert now + cooldown in params


@pytest.mark.asyncio
async def test_e453_1_cleanup_lama_atau_sukses_tidak_menahan(monkeypatch):
    now = datetime(2026, 12, 13, 5, 0, tzinfo=UTC)
    # Baris yang lolos dari fake (seolah saringan SQL tidak ada)
    # tetap dinilai Python seperti semula: gagal lama dan
    # sukses tidak menahan antre ulang.
    _db, queued, queued_calls = await _run_sweep(
        monkeypatch,
        [("dev-aktif", "failed", now - timedelta(hours=2)),
         ("dev-jeda", "success", now - timedelta(minutes=5)),
         ("dev-bebas", "failed", now + timedelta(days=30))],
        now)
    assert queued == 3
    assert queued_calls == [(
        10,
        [(1, "dev-aktif"), (2, "dev-jeda"), (3, "dev-bebas")],
        None)]
