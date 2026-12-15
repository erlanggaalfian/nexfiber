"""Putaran 362 backend A/B: updated_at baris settings membeku pada
upsert ON CONFLICT.

Kolom settings.updated_at ber-onupdate=func.now(), tetapi onupdate
ORM hanya berlaku untuk UPDATE ORM/Core biasa, bukan klausa
DO UPDATE pada INSERT ... ON CONFLICT: set_ eksplisit di sana
adalah satu-satunya kolom yang ditulis. Jalur heartbeat worker,
rantai onboarding, retensi graph, dan penanda rollup sudah
menulis updated_at eksplisit di set_-nya; tiga jalur lain tidak:
upsert_setting bersama (pengaturan TR-069 dan VPN), pengaturan
lanjutan (advanced_settings), dan watermark scrub housekeeping.
Sesudah baris pertama dibuat, tiap perubahan nilai lewat ketiga
jalur itu membiarkan updated_at menunjuk waktu pembuatan baris,
jadi cap "terakhir diubah" baris settings berbohong permanen.
Perbaikan: ketiga set_ ikut menulis updated_at, pola yang sama
dengan jalur yang sudah benar.
"""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy.dialects import postgresql

from app.repositories import setting_repo
from app.schemas.olt_settings import AdvancedSettingsUpdate
from app.services import housekeeping_service as hk
from app.services import olt_service


def _do_update_set(stmt) -> str:
    sql = str(stmt.compile(dialect=postgresql.dialect()))
    assert "DO UPDATE SET" in sql
    return sql.split("DO UPDATE SET", 1)[1]


class _PgDb:
    """Sesi fake berdialek Postgres yang menangkap statement."""

    bind = SimpleNamespace(
        dialect=SimpleNamespace(name="postgresql"))

    def __init__(self):
        self.statements = []

    async def execute(self, stmt, *_a, **_kw):
        self.statements.append(stmt)
        return SimpleNamespace(scalar_one_or_none=lambda: None)

    async def scalar(self, *_a, **_kw):
        return None

    async def flush(self):
        return None

    async def commit(self):
        return None

    async def rollback(self):
        return None


@pytest.mark.asyncio
async def test_upsert_setting_menulis_updated_at_saat_konflik():
    db = _PgDb()
    await setting_repo.upsert_setting(
        db, "kunci", {"a": 1}, description="d", updated_by=2)
    assert "updated_at" in _do_update_set(db.statements[0])


@pytest.mark.asyncio
async def test_advanced_settings_menulis_updated_at_saat_konflik(
        monkeypatch):
    async def fake_lock(_db, _key):
        return None

    async def fake_current(_db):
        return dict(olt_service.ADVANCED_DEFAULTS)

    async def fake_log(*_a, **_kw):
        return None

    monkeypatch.setattr(olt_service.setting_repo, "lock_setting",
                        fake_lock)
    monkeypatch.setattr(olt_service, "get_advanced_settings",
                        fake_current)
    monkeypatch.setattr(olt_service, "log_activity", fake_log)
    db = _PgDb()
    body = AdvancedSettingsUpdate(polling_status_seconds=120)
    user = SimpleNamespace(id=1, role="superadmin")
    out = await olt_service.update_advanced_settings(db, body, user)
    assert out.polling_status_seconds == 120
    assert len(db.statements) == 1
    assert "updated_at" in _do_update_set(db.statements[0])


@pytest.mark.asyncio
async def test_watermark_scrub_menulis_updated_at_saat_konflik():
    db = _PgDb()
    cutoff = datetime.now(UTC) - timedelta(hours=1)
    await hk._store_scrub_watermark(db, cutoff, None)
    inserts = [s for s in db.statements if not s.is_select]
    assert len(inserts) == 1
    assert "updated_at" in _do_update_set(inserts[0])
