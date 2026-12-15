"""Putaran 487 A/B: cap last_sync_at masa depan tidak memenangkan
last_poll_at agregat.

last_poll_at dashboard dan status sistem adalah maksimum
last_sync_at OLT aktif. Cap masa depan (jam server melompat mundur
sesudah sinkron, suntingan manual, rollback) selalu menjadi
maksimum itu sampai capnya lewat, jadi header/dashboard mengklaim
polling dari masa depan dan menyembunyikan kesegaran armada aktif
yang sebenarnya, pola cap masa depan heartbeat worker putaran 426
dan _lastInform putaran 481/485. Cap mentah per baris OLT tetap
ditampilkan apa adanya; yang dinilai dua sisi hanya agregatnya,
dan hitungan status tidak berubah.
"""
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from sqlalchemy.dialects import postgresql

from app.repositories import olt_repo
from app.services import dashboard_service


def _sql(stmt) -> str:
    return str(stmt.compile(
        dialect=postgresql.dialect(),
        compile_kwargs={"literal_binds": True}))


def test_last_sync_stmt_menolak_cap_masa_depan():
    sql = _sql(olt_repo.last_sync_stmt(None))
    assert "olts.last_sync_at <=" in sql


def test_dashboard_last_poll_melewati_cap_masa_depan():
    now = datetime.now(UTC)
    past = now - timedelta(hours=2)
    rows = [
        SimpleNamespace(is_active=True, status="online",
                        last_sync_at=past),
        SimpleNamespace(is_active=True, status="online",
                        last_sync_at=now + timedelta(days=1)),
        SimpleNamespace(is_active=True, status="offline",
                        last_sync_at=None),
    ]
    by_status, last_poll = dashboard_service._olt_status_and_last_poll(rows)
    assert by_status == {"online": 2, "offline": 1}
    assert last_poll == past


def test_dashboard_semua_cap_masa_depan_tanpa_last_poll():
    now = datetime.now(UTC)
    rows = [SimpleNamespace(is_active=True, status="online",
                            last_sync_at=now + timedelta(hours=1))]
    by_status, last_poll = dashboard_service._olt_status_and_last_poll(rows)
    assert by_status == {"online": 1}
    assert last_poll is None
