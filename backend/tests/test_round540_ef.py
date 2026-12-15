"""Putaran 540 (rotasi E kinerja jalur panas + F tes).

Dashboard (endpoint polling terpanas) membayar count_pending
sebagai statement terpisah sesudah dashboard_counts_by_olt,
padahal keduanya agregat baca atas snapshot yang sama dan
_pending_count_stmt sudah menyaring OLT aktif/belum terhapus
sendiri sehingga scope penuh dan _active_scope menghasilkan
angka pending yang sama. Kini hitungan GROUP BY per OLT dan
hitungan pending dibawa satu statement: CTE pending satu baris
di-LEFT JOIN ke turunan GROUP BY, jadi armada tanpa ONU aktif
tetap mengembalikan angka pending-nya (baris ber-olt NULL),
bukan menghilangkannya.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.dialects import postgresql

from app.repositories import onu_repo
from app.services import dashboard_service


class _Db:
    def __init__(self, rows):
        self._rows = rows
        self.statements = []

    async def execute(self, stmt):
        self.statements.append(stmt)
        return list(self._rows)


def _sql(db):
    return str(db.statements[0].compile(
        dialect=postgresql.dialect(),
        compile_kwargs={"literal_binds": True}))


@pytest.mark.asyncio
async def test_dashboard_counts_and_pending_one_statement():
    db = _Db([(3, "online", "good", 10, 4), (3, "los", "none", 2, 4),
              (5, "offline", "none", 1, 4)])
    rows, pending = await onu_repo.dashboard_counts_and_pending(db, None)

    assert rows == [(3, "online", "good", 10), (3, "los", "none", 2),
                    (5, "offline", "none", 1)]
    assert pending == 4
    assert len(db.statements) == 1
    sql = _sql(db)
    # Satu statement memuat GROUP BY hitungan ONU dan hitungan
    # pending unconfigured dengan saringan OLT aktifnya sendiri.
    assert "GROUP BY" in sql
    assert "unconfigured_onus" in sql
    assert "is_active" in sql
    assert "LEFT OUTER JOIN" in sql


@pytest.mark.asyncio
async def test_dashboard_counts_empty_fleet_keeps_pending():
    # Tanpa ONU aktif GROUP BY tidak menghasilkan baris; baris
    # CTE pending ber-olt NULL tetap membawa angkanya.
    db = _Db([(None, None, None, None, 7)])
    rows, pending = await onu_repo.dashboard_counts_and_pending(db, None)

    assert rows == []
    assert pending == 7
    assert len(db.statements) == 1


@pytest.mark.asyncio
async def test_dashboard_summary_no_separate_count_pending(monkeypatch):
    async def fake_search_logs(db, user, **kwargs):
        return SimpleNamespace(items=[])

    async def fake_combined(db, scope):
        return [], 5

    async def fake_list_rows(db, user, onu_counts=None):
        return []

    async def boom(*args, **kwargs):
        raise AssertionError("statement dashboard terpisah tidak boleh dipanggil")

    monkeypatch.setattr(dashboard_service.activity_log_service,
                        "search_logs", fake_search_logs)
    monkeypatch.setattr(dashboard_service.onu_repo,
                        "dashboard_counts_and_pending", fake_combined,
                        raising=False)
    monkeypatch.setattr(dashboard_service.onu_repo,
                        "dashboard_counts_by_olt", boom)
    monkeypatch.setattr(dashboard_service.onu_repo,
                        "count_pending", boom)
    monkeypatch.setattr(dashboard_service.olt_service,
                        "list_rows", fake_list_rows)

    db = SimpleNamespace(rollback=AsyncMock(), execute=AsyncMock())
    user = SimpleNamespace(id=1, username="t", full_name="t",
                           role="superadmin", admin_id=None)
    out = await dashboard_service.summary(db, user)
    assert out["unconfigured"] == 5
