"""Putaran 523 (rotasi A kebenaran endpoint + B validasi/respons).

PATCH /api/olts/settings/advanced yang hanya mengubah
auto_save_config_minutes menjawab requires_worker_restart=true,
padahal tick save_olt_config berjalan tetap tiap 5 menit dan
gerbangnya membaca interval pengaturan segar pada tiap tick
(worker/schedules.py _enqueue_targets). Perubahan itu berlaku
langsung tanpa restart; penanda restart yang menyala palsu
membuat operator mengira perubahan belum berlaku atau
me-restart worker tanpa perlu. Interval polling dan sampler
traffic memang dibaca sekali saat worker mulai, jadi penanda
restart untuk keduanya tetap wajib menyala.
"""

from types import SimpleNamespace

import pytest

from app.schemas.olt_settings import AdvancedSettingsUpdate
from app.services import olt_service


class _Db:
    async def execute(self, _stmt):
        return None

    async def commit(self):
        return None

    async def rollback(self):
        return None


@pytest.fixture
def _fakes(monkeypatch):
    async def fake_current(_db):
        return dict(olt_service.ADVANCED_DEFAULTS)

    async def fake_lock(_db, _key):
        return None

    async def fake_log(_db, **_kwargs):
        return None

    monkeypatch.setattr(
        olt_service, "get_advanced_settings", fake_current)
    monkeypatch.setattr(
        olt_service.setting_repo, "lock_setting", fake_lock)
    monkeypatch.setattr(olt_service, "log_activity", fake_log)


def _user():
    return SimpleNamespace(id=1, role="superadmin")


@pytest.mark.asyncio
async def test_auto_save_minutes_change_applies_without_restart(_fakes):
    out = await olt_service.update_advanced_settings(
        _Db(), AdvancedSettingsUpdate(auto_save_config_minutes=30),
        _user())

    assert out.auto_save_config_minutes == 30
    assert out.requires_worker_restart is False


@pytest.mark.asyncio
async def test_boot_interval_change_still_requires_restart(_fakes):
    out = await olt_service.update_advanced_settings(
        _Db(), AdvancedSettingsUpdate(polling_status_seconds=120),
        _user())

    assert out.polling_status_seconds == 120
    assert out.requires_worker_restart is True


@pytest.mark.asyncio
async def test_mixed_change_still_requires_restart(_fakes):
    out = await olt_service.update_advanced_settings(
        _Db(),
        AdvancedSettingsUpdate(
            auto_save_config_minutes=30, traffic_sample_minutes=10),
        _user())

    assert out.auto_save_config_minutes == 30
    assert out.traffic_sample_minutes == 10
    assert out.requires_worker_restart is True
