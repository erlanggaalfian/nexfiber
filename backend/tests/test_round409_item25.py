"""Item 25 antrean test ONU (putaran 409): apply_speed_profile NameError.

Kasus 32 pada 2026-12-13 00:08 WIB: tempel profil TEST 401/402 dan
kembali ke HFA_Lite 138/139 sama-sama gagal 3/3 attempts dengan
error_code NameError, padahal jalur yang sama sukses 2026-12-12
19:20 WIB. Regresi commit 4d1a861d (20:45 WIB): handler apply
diganti memakai device_names dari _ensure_device_profiles seperti
authorize, tetapi panggilan _ensure_device_profiles-nya sendiri
tidak ikut ditambahkan di apply, jadi nama itu tidak terdefinisi
dan setiap apply yang lolos validasi meledak sebelum CLI.

Tes ini menjalankan handler apply_speed_profile utuh (bukan hanya
_ensure_device_profiles) dengan driver tiruan: profil sudah
ter-push dan ada di OLT (persis keadaan kasus 32), dan profil
belum ter-push yang harus dibuatkan di OLT lebih dulu.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock

from app.drivers.types import DriverResult, TrafficProfile
from app.services import onu_service


def _profile(pid, direction, device_profile_id):
    return SimpleNamespace(
        id=pid, name="TEST-SPEED", direction=direction,
        speed_kbps=10240, olt_id=1159, is_active=True,
        device_profile_id=device_profile_id)


class _Db:
    def __init__(self, profiles):
        self._profiles = profiles

    async def execute(self, _stmt):
        profiles = self._profiles
        return SimpleNamespace(
            scalars=lambda: SimpleNamespace(all=lambda: profiles))


def _setup(monkeypatch, profiles, device_profiles):
    onu = SimpleNamespace(
        id=7378, olt_id=1159, onu_index=5,
        download_speed_profile_id=138, upload_speed_profile_id=139,
        line_profile_id="HFA_Lite_DN", srv_profile_id="HFA_Lite_UP")
    pon = SimpleNamespace(slot=2, port=6)

    async def fake_load_positioned(_db, _job):
        return onu, pon

    monkeypatch.setattr(onu_service, "ensure_writes_allowed", lambda: None)
    monkeypatch.setattr(onu_service, "_load_positioned", fake_load_positioned)
    monkeypatch.setattr(
        onu_service, "_require_position_serial", AsyncMock())
    monkeypatch.setattr(onu_service, "_record", AsyncMock())
    monkeypatch.setattr(onu_service, "log_activity", AsyncMock())

    driver = SimpleNamespace(
        list_traffic_profiles=AsyncMock(return_value=device_profiles),
        create_traffic_profile=AsyncMock(return_value=DriverResult(
            success=True, message="ok",
            raw_command="profile tcont", raw_output="")),
        modify=AsyncMock(return_value=DriverResult(
            success=True, message="ok",
            raw_command="interface gpon-onu", raw_output="")),
    )
    job = SimpleNamespace(
        id=237671, created_by=1, olt_id=1159,
        payload={"download_speed_profile_id": 401,
                 "upload_speed_profile_id": 402})
    return onu, job, driver


async def test_apply_pushed_profiles_reaches_driver_modify(monkeypatch):
    """Keadaan kasus 32: profil 401/402 sudah ter-push dan ada di
    OLT; apply harus sampai ke driver.modify, bukan NameError."""
    dn = _profile(401, "download", "TEST-SPEED_DN")
    up = _profile(402, "upload", "TEST-SPEED_UP")
    onu, job, driver = _setup(monkeypatch, [dn, up], [
        TrafficProfile("TEST-SPEED_DN", "download", 10240),
        TrafficProfile("TEST-SPEED_UP", "upload", 10240),
    ])

    result = await onu_service.apply_speed_profile(
        _Db([dn, up]), job, driver)

    assert result == {"raw_command": "interface gpon-onu"}
    driver.create_traffic_profile.assert_not_awaited()
    req = driver.modify.await_args.args[0]
    assert (req.slot, req.port, req.onu_id) == (2, 6, 5)
    assert req.download_profile == "TEST-SPEED_DN"
    assert req.upload_profile == "TEST-SPEED_UP"
    assert onu.download_speed_profile_id == 401
    assert onu.upload_speed_profile_id == 402
    assert onu.line_profile_id == "TEST-SPEED_DN"
    assert onu.srv_profile_id == "TEST-SPEED_UP"


async def test_apply_unpushed_profiles_created_on_olt_first(monkeypatch):
    """Profil belum ter-push dibuatkan di OLT lebih dulu (perintah
    pemilik 2026-12-12) lalu nama device-nya yang dikirim ke
    modify dan ditulis balik ke baris ONU."""
    dn = _profile(401, "download", None)
    up = _profile(402, "upload", None)
    onu, job, driver = _setup(monkeypatch, [dn, up], [])

    result = await onu_service.apply_speed_profile(
        _Db([dn, up]), job, driver)

    assert result == {"raw_command": "interface gpon-onu"}
    assert driver.create_traffic_profile.await_count == 2
    req = driver.modify.await_args.args[0]
    assert req.download_profile == "TEST-SPEED_DN"
    assert req.upload_profile == "TEST-SPEED_UP"
    assert dn.device_profile_id == "TEST-SPEED_DN"
    assert up.device_profile_id == "TEST-SPEED_UP"
    assert onu.line_profile_id == "TEST-SPEED_DN"
    assert onu.srv_profile_id == "TEST-SPEED_UP"
