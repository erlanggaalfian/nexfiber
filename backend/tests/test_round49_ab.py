"""Putaran 49 (A API + B lapisan data).

Temuan yang dikunci tes ini:
1. Profil TR-069: pasangan kredensial pincang (username tanpa
   password or sebaliknya) sebelumnya tersimpan lalu push
   melaporkan sukses tanpa klausa validate terkirim. Kini ditolak
   422 saat profil disimpan (create selalu; update yang membuat
   pasangan pincang baru), token ACS (URL/username/password)
   divalidasi bentuknya di pintu masuk seperti builder CLI,
   password null eksplisit mengosongkan password, push profil
   pincang lama is rejected 422 di enqueue, dan builder menolak
   pasangan pincang sebagai penjaga terakhir.
2. Aksi TR-069: index/paths/path/items kini berbatas di skema,
   set-params generik maks 64 parameter, Value teks generik maks
   4096, field teks seksi maks 1024.
3. Pencocokan device ACS ambigu is not memilih sembarang: dua
   device ber-Management IP sama membuat find_device_id menjawab
   None, dan kunci serial/IP dengan dua ONU kandidat dibuang
   dari peta _match_devices.
"""

from types import SimpleNamespace

import httpx
import pytest
from pydantic import ValidationError as PydanticValidationError

from app.core.exceptions import ValidationAppError
from app.drivers.errors import CommandValidationError
from app.drivers.zte_onu_actions import build_tr069
from app.models.tr069 import Tr069Profile
from app.schemas.tr069 import Tr069ActionBody, Tr069ProfileUpdate
from app.services import genieacs_service as acs
from app.services import tr069_service as svc


def _profile(username=None, password_enc=None) -> Tr069Profile:
    p = Tr069Profile()
    p.name = "uji"
    p.acs_url = "http://acs.test:7547"
    p.username = username
    p.password_enc = password_enc
    p.periodic_inform_interval = 300
    p.mgmt_vlan = 100
    p.mgmt_priority = 2
    p.vlan_mode = "management"
    p.is_active = True
    p.description = None
    return p


_BASE = {"name": "uji", "acs_url": "http://acs.test:7547",
         "vlan_mode": "management", "mgmt_vlan": 100}


# ------------------------------------------------- pasangan kredensial

def test_profil_create_username_tanpa_password_ditolak():
    with pytest.raises(ValidationAppError):
        svc._apply_profile_fields(
            _profile(), {**_BASE, "username": "acsuser"}, partial=False)


def test_profil_create_password_tanpa_username_ditolak():
    with pytest.raises(ValidationAppError):
        svc._apply_profile_fields(
            _profile(), {**_BASE, "password": "acspass"}, partial=False)


def test_profil_create_pasangan_utuh_dan_kosong_lolos():
    p = _profile()
    svc._apply_profile_fields(
        p, {**_BASE, "username": "acsuser", "password": "acspass"},
        partial=False)
    assert p.username == "acsuser" and p.password_enc is not None
    p2 = _profile()
    svc._apply_profile_fields(p2, dict(_BASE), partial=False)
    assert p2.username is None and p2.password_enc is None


def test_profil_token_tidak_sah_ditolak_di_pintu():
    for body in (
        {**_BASE, "username": "a b", "password": "x"},
        {**_BASE, "username": "acsuser", "password": "a\x01b"},
        {**_BASE, "username": "acsuser", "password": "a?b"},
        {**_BASE, "acs_url": "http://acs.test:7547/x?y=1"},
        {**_BASE, "acs_url": "http://acs.test:7547/\x01"},
    ):
        with pytest.raises(ValidationAppError):
            svc._apply_profile_fields(_profile(), body, partial=False)


def test_profil_update_pincang_lama_tanpa_sentuh_kredensial_lolos():
    # Profil impor lama username-saja: edit deskripsi tidak boleh
    # terkunci 422, tetapi mengosongkan username memperbaikinya.
    p = _profile(username="acsuser", password_enc=None)
    svc._apply_profile_fields(p, {"description": "catatan"}, partial=True)
    assert p.description == "catatan" and p.username == "acsuser"
    svc._apply_profile_fields(p, {"username": None}, partial=True)
    assert p.username is None and p.password_enc is None


def test_profil_update_membuat_pincang_baru_ditolak():
    p = _profile(username="acsuser", password_enc=b"enc")
    with pytest.raises(ValidationAppError):
        svc._apply_profile_fields(p, {"username": None}, partial=True)
    p2 = _profile()
    with pytest.raises(ValidationAppError):
        svc._apply_profile_fields(p2, {"username": "acsuser"}, partial=True)


def test_profil_password_null_eksplisit_mengosongkan():
    p = _profile(username=None, password_enc=b"enc")
    svc._apply_profile_fields(p, {"password": None}, partial=True)
    assert p.password_enc is None
    # Pasangan utuh: kosongkan keduanya sekaligus lolos.
    p2 = _profile(username="acsuser", password_enc=b"enc")
    svc._apply_profile_fields(
        p2, {"username": None, "password": None}, partial=True)
    assert p2.username is None and p2.password_enc is None


def test_skema_update_password_null_tidak_ditolak_patchmodel():
    body = Tr069ProfileUpdate(password=None)
    assert body.model_dump(exclude_unset=True) == {"password": None}


def test_builder_menolak_pasangan_pincang():
    for kwargs in ({"username": "acsuser"}, {"password": "acspass"},
                   {"username": "  ", "password": "acspass"}):
        with pytest.raises(CommandValidationError):
            build_tr069(1, 2, 5, acs_url="http://acs.example:7547",
                        mgmt_vlan=99, **kwargs)
    cmds = build_tr069(1, 2, 5, acs_url="http://acs.example:7547",
                       username="acsuser", password="acspass", mgmt_vlan=99)
    assert "validate basic username acsuser password acspass" in cmds[2]


class _PushDb:
    def __init__(self, profile):
        self._profile = profile

    async def get(self, _model, _pk):
        return self._profile

    async def execute(self, _stmt):
        # Gerbang profil bacaan kolom (putaran 594).
        p = self._profile
        row = SimpleNamespace(
            is_active=p.is_active,
            username=getattr(p, "username", None),
            has_password=getattr(p, "password_enc", None) is not None,
            name=getattr(p, "name", None), vlan_mode=p.vlan_mode,
            mgmt_vlan=p.mgmt_vlan) if p is not None else None
        return SimpleNamespace(first=lambda: row)

    async def scalar(self, stmt):
        # Probe keberadaan VLAN utama (putaran 594).
        params = stmt.compile().params
        return next((v for v in params.values()
                     if isinstance(v, int)
                     and not isinstance(v, bool)), None)

    async def commit(self):
        pass


@pytest.mark.asyncio
async def test_push_profil_pincang_ditolak_422(monkeypatch):
    # vlan_id master terisi: mode internet putaran 169 butuh
    # VLAN utama ONU, supaya profil utuh di bawah tetap lolos
    # ke antre dan yang diuji murni pasangan kredensial pincang.
    onu = SimpleNamespace(id=7, olt_id=3, config_method="omci",
                          service_vlan_ids=None, vlan_id=9)

    async def fake_scoped(db, onu_id, user):
        return onu

    monkeypatch.setattr(svc, "_scoped_onu", fake_scoped)
    user = SimpleNamespace(id=1, role="superadmin")
    pincang = SimpleNamespace(
        id=5, is_active=True, name="lama", vlan_mode="internet",
        mgmt_vlan=None, username="acsuser", password_enc=None)
    with pytest.raises(ValidationAppError):
        await svc.enqueue_action(
            _PushDb(pincang), 7, "push-profile",
            {"profile_id": 5, "vlan_mode": None}, user)
    utuh = SimpleNamespace(
        id=5, is_active=True, name="utuh", vlan_mode="internet",
        mgmt_vlan=None, username="acsuser", password_enc=b"enc")
    enqueued = {}

    async def fake_enqueue(db, kind, **kw):
        enqueued.update(kw)
        return SimpleNamespace(id=99)

    monkeypatch.setattr(svc, "enqueue", fake_enqueue)
    job_id = await svc.enqueue_action(
        _PushDb(utuh), 7, "push-profile",
        {"profile_id": 5, "vlan_mode": None}, user)
    assert job_id == 99 and enqueued["payload"]["profile_id"] == 5


# ------------------------------------------------- batas aksi TR-069

def test_skema_aksi_batas_index_paths_items():
    with pytest.raises(PydanticValidationError):
        Tr069ActionBody(index=0)
    with pytest.raises(PydanticValidationError):
        Tr069ActionBody(index=65)
    with pytest.raises(PydanticValidationError):
        Tr069ActionBody(paths=["InternetGatewayDevice"] * 9)
    with pytest.raises(PydanticValidationError):
        Tr069ActionBody(paths=["x" * 301])
    with pytest.raises(PydanticValidationError):
        Tr069ActionBody(path="x" * 301)
    with pytest.raises(PydanticValidationError):
        Tr069ActionBody(items=[{"path": "InternetGatewayDevice.A"}] * 65)
    ok = Tr069ActionBody(index=64, paths=["InternetGatewayDevice"],
                         items=[{"path": "InternetGatewayDevice.A",
                                 "value": "x"}])
    assert ok.index == 64


def test_set_params_generik_maks_64_parameter():
    items = [{"path": f"InternetGatewayDevice.Param{i}", "value": "x"}
             for i in range(65)]
    with pytest.raises(ValidationAppError):
        svc._validate_set_params({"section": "generic", "items": items})


def test_set_params_generik_nilai_teks_raksasa_ditolak():
    items = [{"path": "InternetGatewayDevice.Param", "value": "x" * 4097}]
    with pytest.raises(ValidationAppError):
        svc._validate_set_params({"section": "generic", "items": items})


def test_set_params_field_teks_seksi_raksasa_ditolak():
    with pytest.raises(ValidationAppError):
        svc._validate_set_params(
            {"section": "wlan", "wlan_index": 1,
             "fields": {"ssid": "x" * 1025}})
    # Nilai sah tetap lolos.
    svc._validate_set_params(
        {"section": "wlan", "wlan_index": 1, "fields": {"ssid": "Rumah"}})


# ------------------------------------------------- pencocokan ambigu

def _device(serial: str, mgmt_ip: str) -> dict:
    return {"InternetGatewayDevice": {
        "DeviceInfo": {"SerialNumber": {"_value": serial}},
        "ManagementServer": {"ConnectionRequestURL": {
            "_value": f"http://{mgmt_ip}:7547/acs"}}}}


def _ip_client(devices: dict[str, dict]):
    """ACS palsu: jalur serial kosong, jalur IP mengembalikan
    device-device di `devices` (id -> pohon)."""
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "ConnectionRequestURL" in url:
            return httpx.Response(200, json=[{"_id": i} for i in devices])
        if "SerialNumber" in url or "projection=_id" in url:
            return httpx.Response(200, json=[])
        for device_id, raw in devices.items():
            if device_id in url:
                # get_device membaca query _id sebagai daftar.
                return httpx.Response(
                    200, json=[{"_id": device_id, **raw}])
        return httpx.Response(404, json={})
    return acs.GenieAcsClient(
        "http://nbi.test", transport=httpx.MockTransport(handler))


@pytest.mark.asyncio
async def test_find_device_id_ip_tunggal_ketemu():
    client = _ip_client({"D1": _device("ZTEF66000001", "10.0.0.5")})
    assert await client.find_device_id("ZTEGC18DB646", "10.0.0.5") == "D1"


@pytest.mark.asyncio
async def test_find_device_id_ip_ambigu_none():
    # Dua ONT ber-IP manajemen sama (alamat privat dipakai ulang
    # antar-OLT): memilih yang pertama bisa mengarahkan aksi ke
    # pelanggan lain, jadi jawabannya None.
    client = _ip_client({
        "D1": _device("ZTEF66000001", "10.0.0.5"),
        "D2": _device("ZTEF66000002", "10.0.0.5"),
    })
    assert await client.find_device_id("ZTEGC18DB646", "10.0.0.5") is None


class _FakeResult:
    def __init__(self, rows):
        self._rows = rows

    def scalars(self):
        return self

    def all(self):
        return self._rows


class _FakeDb:
    def __init__(self, rows):
        self._rows = rows

    async def execute(self, _stmt):
        return _FakeResult(self._rows)


def _onu(onu_id: int, serial: str, ip: str | None = None):
    return SimpleNamespace(id=onu_id, serial_number=serial, ip_address=ip)


@pytest.mark.asyncio
async def test_match_devices_serial_kembar_dibuang():
    admin = SimpleNamespace(id=1, role="superadmin", admin_id=None)
    devices = [_device("HWTC12345678", "10.0.0.9")]
    rows = [_onu(1, "HWTC12345678"), _onu(2, "HWTC12345678")]
    matched = await svc._match_devices(_FakeDb(rows), admin, devices)
    assert matched == {}
    matched = await svc._match_devices(_FakeDb(rows[:1]), admin, devices)
    assert matched["HWTC12345678"].id == 1


@pytest.mark.asyncio
async def test_match_devices_ip_kembar_dibuang():
    admin = SimpleNamespace(id=1, role="superadmin", admin_id=None)
    devices = [_device("ZTENQCPG2G19054", "10.0.0.5")]
    rows = [_onu(1, "ZTEGC18DB646", "10.0.0.5"),
            _onu(2, "ZTEGC18DB999", "10.0.0.5")]
    matched = await svc._match_devices(_FakeDb(rows), admin, devices)
    assert matched == {}
    matched = await svc._match_devices(_FakeDb(rows[:1]), admin, devices)
    assert matched["ZTENQCPG2G19054"].id == 1
