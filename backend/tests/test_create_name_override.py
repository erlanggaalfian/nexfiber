"""Regresi: create data master yang membersihkan nama sebelum simpan.

Bug 2026-12-03: `Model(**body.model_dump(), name=name)` melempar TypeError
"got multiple values for keyword argument 'name'" karena model_dump sudah
memuat name, sehingga buat preset/zona/tipe ONU/speed profile selalu gagal
422 di produksi. Tes ini mengunci pola penggantinya (dict di-override dulu)
tanpa butuh Postgres: dependensi DB di-monkeypatch.
"""

from unittest.mock import AsyncMock, MagicMock

import pytest

from app.models.user import User
from app.schemas.master_data import OnuPresetCreate, OnuTypeCreate, ZoneCreate
from app.schemas.speed_profile import SpeedProfileCreate
from app.services import master_data_service as md
from app.services import speed_profile_service as sp


def _user() -> User:
    return User(id=1, username="uji", full_name="Uji", password_hash="x", role="superadmin")


async def _fake_save(db, obj, **kwargs):
    obj.id = 7


async def test_create_preset_uses_cleaned_name(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(md.repo, "preset_name_taken", AsyncMock(return_value=False))
    monkeypatch.setattr(md, "_validate_preset_refs", AsyncMock())
    monkeypatch.setattr(md, "_save", _fake_save)
    body = OnuPresetCreate(name="  Preset Uji  ", onu_type_id=194, onu_mode="bridging")
    out = await md.create_preset(MagicMock(), body, _user())
    assert out.id == 7
    assert out.name == "Preset Uji"


async def test_create_zone_uses_cleaned_name(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(md.repo, "zone_name_taken", AsyncMock(return_value=False))
    monkeypatch.setattr(md, "_save", _fake_save)
    sentinel = object()
    monkeypatch.setattr(md, "get_zone", AsyncMock(return_value=sentinel))
    out = await md.create_zone(MagicMock(), ZoneCreate(name="Zona Uji"), _user())
    assert out is sentinel


async def test_create_onu_type_uses_cleaned_name(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(md.repo, "onu_type_name_taken", AsyncMock(return_value=False))
    monkeypatch.setattr(md, "_save", _fake_save)
    sentinel = object()
    monkeypatch.setattr(md, "get_onu_type", AsyncMock(return_value=sentinel))
    out = await md.create_onu_type(MagicMock(), OnuTypeCreate(name="Tipe-Uji"), _user())
    assert out is sentinel


async def test_create_speed_profile_uses_cleaned_name(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sp, "_check_refs", AsyncMock())
    monkeypatch.setattr(sp, "_duplicate_exists", AsyncMock(return_value=False))
    monkeypatch.setattr(sp, "log_activity", AsyncMock())
    sentinel = object()
    monkeypatch.setattr(sp, "list_one", AsyncMock(return_value=sentinel))
    db = MagicMock()
    db.flush = AsyncMock()
    db.commit = AsyncMock()
    body = SpeedProfileCreate(name="SMARTOLT-20Mbps", direction="download", speed_kbps=20000)
    out = await sp.create_profile(db, body, _user())
    assert out is sentinel
    added = db.add.call_args.args[0]
    assert added.name == "20Mbps"
