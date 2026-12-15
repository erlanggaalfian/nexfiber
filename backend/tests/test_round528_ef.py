"""Putaran 528 (rotasi E kinerja jalur panas + F tes).

GET /api/olts/{id}/sync-status dipolling frontend tiap 3 detik
selama rantai sinkron aktif. Bentuk lama membayar dua statement
baca berurutan per poll: identitas OLT ter-scope
(olt_repo.get_active_identity) lalu db.get(Setting) record
rantai (olt_onboarding.load_chain), padahal record itu satu
baris settings berkunci olt_sync:<id> yang bisa ikut statement
identitas lewat outer join. Identitas dan record kini dibaca
dalam satu statement (satu snapshot juga: OLT yang terhapus di
antara dua bacaan lama tidak lagi menjawab record rantainya),
dan validasi record tetap satu definisi di olt_onboarding.
"""

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from sqlalchemy.dialects import postgresql

from app.core.exceptions import NotFoundError
from app.services import olt_onboarding, olt_service

_CREATED = datetime(2026, 12, 1, tzinfo=UTC)
_USER = SimpleNamespace(id=1, role="superadmin", admin_id=None)


def _record():
    record = olt_onboarding._blank(_CREATED, "manual", 1)
    record["state"] = "running"
    return record


class _Db:
    """Fake sesi: menjawab baris selebar bentuk yang diminta
    statement itu (dengan atau tanpa kolom record rantai)."""

    def __init__(self, record, *, missing=False):
        self._record = record
        self._missing = missing
        self.statements = []
        self.get_calls = 0

    async def execute(self, stmt):
        self.statements.append(stmt)
        sql = str(stmt.compile(dialect=postgresql.dialect()))
        if self._missing:
            return SimpleNamespace(first=lambda: None)
        if "settings" in sql:
            row = (1, _CREATED, self._record)
        else:
            row = (1, _CREATED)
        return SimpleNamespace(first=lambda: row)

    async def get(self, _model, _key):
        self.get_calls += 1
        if self._record is None:
            return None
        return SimpleNamespace(value=self._record)


@pytest.mark.asyncio
async def test_sync_status_one_statement_carries_chain_record():
    db = _Db(_record())
    out = await olt_service.sync_status(db, 1, _USER)

    assert db.get_calls == 0
    assert len(db.statements) == 1
    sql = str(db.statements[0].compile(
        dialect=postgresql.dialect(),
        compile_kwargs={"literal_binds": True}))
    # Record rantai ikut statement identitas: outer join baris
    # settings berkunci rantai OLT ini, saringan OLT yang sama.
    assert "LEFT OUTER JOIN settings" in sql
    assert "olt_sync:1" in sql
    assert "deleted_at IS NULL" in sql
    assert out.olt_id == 1
    assert out.state == "running"
    assert out.trigger == "manual"
    assert len(out.stages) == len(olt_onboarding.STAGES)


@pytest.mark.asyncio
async def test_sync_status_without_record_is_pending_one_statement():
    db = _Db(None)
    out = await olt_service.sync_status(db, 1, _USER)

    assert db.get_calls == 0
    assert len(db.statements) == 1
    assert out.state == "pending"
    assert out.trigger == "none"
    assert len(out.stages) == len(olt_onboarding.STAGES)


@pytest.mark.asyncio
async def test_sync_status_corrupt_record_is_pending_one_statement():
    db = _Db({"state": "running", "stages": "rusak"})
    out = await olt_service.sync_status(db, 1, _USER)

    assert db.get_calls == 0
    assert len(db.statements) == 1
    assert out.state == "pending"


@pytest.mark.asyncio
async def test_sync_status_missing_olt_404_one_statement():
    db = _Db(_record(), missing=True)
    with pytest.raises(NotFoundError):
        await olt_service.sync_status(db, 1, _USER)

    assert db.get_calls == 0
    assert len(db.statements) == 1
