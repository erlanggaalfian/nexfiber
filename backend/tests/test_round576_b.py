"""Putaran 576 backend B: Tx salinan status_change tidak ikut rata-rata.

Baris source='status_change' menyimpan angka optik terakhir sebelum
status berubah, bukan pengukuran baru. Rata-rata bucket histori sinyal
sudah mengecualikan salinan itu untuk Rx dan OLT-Rx di kedua jalur
(aggregate_signal_points Python dan signal_history_bucketed SQL),
tetapi Tx masih dirata-rata dari semua baris: salinan Tx lama ikut
menarik rata-rata bucket dan menggandakan satu bacaan, persis cacat
yang pengecualian Rx/OLT-Rx cegah. Status terburuk dan sample_count
tetap memakai semua baris.
"""

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from sqlalchemy.dialects import postgresql

from app.repositories import onu_repo
from app.services import onu_service

BASE = datetime(2026, 12, 14, 10, 0, tzinfo=UTC)


def _row(minutes, rx, tx, olt_rx, status, source):
    return SimpleNamespace(
        sampled_at=BASE + timedelta(minutes=minutes),
        rx_power_dbm=rx, tx_power_dbm=tx, olt_rx_power_dbm=olt_rx,
        status=status, source=source)


def test_b576_tx_status_change_tidak_ikut_rata_rata_python():
    points = onu_service.aggregate_signal_points([
        _row(1, -20.0, 2.0, -25.0, "online", "optical"),
        # Salinan angka terakhir sebelum LOS: bukan pengukuran baru.
        _row(2, -30.0, 10.0, -31.0, "los", "status_change"),
    ], timedelta(minutes=30))
    assert len(points) == 1
    assert points[0].rx_power_dbm == -20.0
    assert points[0].tx_power_dbm == 2.0
    assert points[0].olt_rx_power_dbm == -25.0
    # Status terburuk dan sample_count tetap memakai baris salinan.
    assert points[0].status == "los"
    assert points[0].sample_count == 2


def test_b576_bucket_hanya_status_change_tx_kosong():
    points = onu_service.aggregate_signal_points([
        _row(1, -30.0, 10.0, -31.0, "los", "status_change"),
    ], timedelta(minutes=30))
    assert len(points) == 1
    assert points[0].rx_power_dbm is None
    assert points[0].tx_power_dbm is None
    assert points[0].olt_rx_power_dbm is None
    assert points[0].status == "los"
    assert points[0].sample_count == 1


class _CaptureDb:
    """Sesi fake penangkap statement signal_history_bucketed."""

    def __init__(self):
        self.stmt = None

    async def execute(self, stmt):
        self.stmt = stmt
        return []


def test_b576_tx_status_change_tidak_ikut_rata_rata_sql():
    db = _CaptureDb()
    asyncio.run(onu_repo.signal_history_bucketed(
        db, 7, BASE, timedelta(minutes=30), until=BASE + timedelta(hours=1)))
    sql = str(db.stmt.compile(
        dialect=postgresql.dialect(),
        compile_kwargs={"literal_binds": True}))
    # avg Tx wajib digerbangi pengecualian status_change yang sama
    # dengan Rx/OLT-Rx, bukan hanya domain sah Tx.
    tx_avg = sql.split("avg(CASE WHEN (onu_signal_history.tx_power_dbm")[1]
    tx_avg = tx_avg.split("END)")[0]
    assert "status_change" in tx_avg
