"""Profil aplikasi yang belum ada di OLT dibuatkan di OLT.

Perintah pemilik 2026-12-12 sesudah melihat HFA_Lite, HFA_Lite-UP,
dan HFA_Lite-DOWN berdampingan di TGR: baris HFA_Lite-UP/DOWN
adalah duplikat hasil push nama bersuffix arah (device
SMARTOLT-HFA_Lite-UP_UP), sedangkan profil yang benar adalah
HFA_Lite dua arah dengan device SMARTOLT-HFA_Lite-UP/-DOWN.
Profil aplikasi yang belum ada di OLT tidak lagi ditolak
"has not been pushed", worker membuatnya di OLT lebih dulu.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core.exceptions import ConflictError
from app.drivers.types import DriverResult, TrafficProfile
from app.services import onu_service


def _profile(**kw):
    base = dict(id=1, name="HFA_Lite", direction="upload",
                speed_kbps=25600, olt_id=1159, device_profile_id=None)
    base.update(kw)
    return SimpleNamespace(**base)


def _driver(device, create_ok=True):
    driver = SimpleNamespace(
        list_traffic_profiles=AsyncMock(return_value=device),
        create_traffic_profile=AsyncMock(return_value=DriverResult(
            success=create_ok, message="ok" if create_ok else "rejected",
            raw_command="profile tcont", raw_output="")),
    )
    return driver


@pytest.fixture(autouse=True)
def _no_log(monkeypatch):
    monkeypatch.setattr(onu_service, "log_activity", AsyncMock())


async def test_unpushed_profile_is_created_on_olt():
    profile = _profile()
    driver = _driver([])
    job = SimpleNamespace(id=7, created_by=1, olt_id=1159)
    names = await onu_service._ensure_device_profiles(
        SimpleNamespace(), job, driver, (profile,))
    assert names == {1: "HFA_Lite_UP"}
    driver.create_traffic_profile.assert_awaited_once_with(
        "HFA_Lite", "upload", 25600)
    assert profile.device_profile_id == "HFA_Lite_UP"


async def test_suffixed_app_name_does_not_double_suffix():
    profile = _profile(name="HFA_Lite-UP")
    driver = _driver([])
    job = SimpleNamespace(id=7, created_by=1, olt_id=1159)
    names = await onu_service._ensure_device_profiles(
        SimpleNamespace(), job, driver, (profile,))
    assert names == {1: "HFA_Lite_UP"}
    driver.create_traffic_profile.assert_awaited_once_with(
        "HFA_Lite", "upload", 25600)


async def test_existing_device_profile_is_adopted_not_recreated():
    profile = _profile()
    driver = _driver([TrafficProfile("HFA_Lite_UP", "upload", 25600)])
    job = SimpleNamespace(id=7, created_by=1, olt_id=1159)
    names = await onu_service._ensure_device_profiles(
        SimpleNamespace(), job, driver, (profile,))
    assert names == {1: "HFA_Lite_UP"}
    driver.create_traffic_profile.assert_not_awaited()
    assert profile.device_profile_id == "HFA_Lite_UP"


async def test_pushed_profile_missing_on_olt_is_recreated():
    profile = _profile(device_profile_id="SMARTOLT-HFA_Lite-UP")
    driver = _driver([])
    job = SimpleNamespace(id=7, created_by=1, olt_id=1159)
    names = await onu_service._ensure_device_profiles(
        SimpleNamespace(), job, driver, (profile,))
    assert names == {1: "SMARTOLT-HFA_Lite_UP"}
    driver.create_traffic_profile.assert_awaited_once_with(
        "SMARTOLT-HFA_Lite", "upload", 25600)


async def test_same_name_different_kbps_is_not_overwritten():
    profile = _profile()
    driver = _driver([TrafficProfile("HFA_Lite_UP", "upload", 10240)])
    job = SimpleNamespace(id=7, created_by=1, olt_id=1159)
    with pytest.raises(ConflictError):
        await onu_service._ensure_device_profiles(
            SimpleNamespace(), job, driver, (profile,))
    driver.create_traffic_profile.assert_not_awaited()


async def test_global_profile_created_without_marking_row():
    profile = _profile(name="20Mbps", direction="download",
                       speed_kbps=20000, olt_id=None)
    driver = _driver([])
    job = SimpleNamespace(id=7, created_by=1, olt_id=1159)
    names = await onu_service._ensure_device_profiles(
        SimpleNamespace(), job, driver, (profile,))
    assert names == {1: "20Mbps_DN"}
    assert profile.device_profile_id is None
