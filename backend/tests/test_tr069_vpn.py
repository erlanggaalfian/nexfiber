"""Fitur TR-069 (GenieACS) dan VPN Tunnels dari SmartOLT.

Yang dikunci di sini: sintaks perintah tr069-mgmt (produksi SmartOLT),
resolusi device ACS dari nomor seri (termasuk konversi hex Huawei),
kirim parameter per-field dengan kegagalan parsial yang jujur, parsing
status log OpenVPN per CN, dan validasi route/username VPN.
"""

import httpx
import pytest

from app.core.exceptions import ValidationAppError
from app.drivers.errors import CommandValidationError
from app.drivers.zte_onu_actions import build_tr069
from app.services import genieacs_service as acs
from app.services import vpn_service as vpn


# --------------------------------------------------------------- build_tr069

def test_build_tr069_management():
    cmds = build_tr069(1, 2, 5, acs_url="http://acs.example:7547",
                       username="acsuser", password="acspass", mgmt_vlan=99)
    assert cmds == [
        "pon-onu-mng gpon-onu_1/1/2:5",
        "tr069-mgmt 1 state unlock",
        "tr069-mgmt 1 acs http://acs.example:7547 validate basic "
        "username acsuser password acspass",
        "tr069-mgmt 1 tag pri 2 vlan 99",
        "veip 1 port udp 1232 host 2",
        "exit",
    ]


def test_build_tr069_internet_tanpa_kredensial():
    cmds = build_tr069(1, 3, 7, acs_url="https://acs.example:7547",
                       vlan_mode="internet", internet_vlan=25)
    assert "tr069-mgmt 1 acs https://acs.example:7547" in cmds
    assert "tr069-mgmt 1 tag pri 2 vlan 25" in cmds
    assert "veip 1 port udp 1232 host 1" in cmds


def test_build_tr069_nonaktif():
    assert build_tr069(1, 2, 5, acs_url=None) == [
        "pon-onu-mng gpon-onu_1/1/2:5",
        "tr069-mgmt 1 state lock",
        "no tr069-mgmt 1 acs",
        "exit",
    ]


@pytest.mark.parametrize("kwargs", [
    {"acs_url": "ftp://acs.example"},
    {"acs_url": "http://acs.example/x y"},
    {"acs_url": "http://acs.example", "username": "a b", "password": "x"},
    {"acs_url": "http://acs.example", "mgmt_priority": 9},
    {"acs_url": "http://acs.example", "mgmt_vlan": 5000},
])
def test_build_tr069_menolak_input_tidak_sah(kwargs):
    with pytest.raises(CommandValidationError):
        build_tr069(1, 2, 5, **kwargs)


# --------------------------------------------------------------- GenieACS

def _client(handler):
    return acs.GenieAcsClient("http://nbi.test",
                              transport=httpx.MockTransport(handler))


@pytest.mark.asyncio
async def test_find_device_id_konversi_hex_huawei():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        if "48575443AB12" in str(request.url) and "SerialNumber" in str(request.url):
            return httpx.Response(200, json=[{"_id": "00259E-HG8145V5-48575443AB12"}])
        if "00259E" in str(request.url):
            # get_device untuk verifikasi serial penuh hasil query.
            return httpx.Response(200, json=[{
                "_id": "00259E-HG8145V5-48575443AB12",
                "InternetGatewayDevice": {
                    "DeviceInfo": {"SerialNumber": {"_value": "48575443AB12"}},
                },
            }])
        return httpx.Response(200, json=[])

    found = await _client(handler).find_device_id("HWTCAB12")
    assert found == "00259E-HG8145V5-48575443AB12"
    assert any("48575443AB12" in u for u in seen)


@pytest.mark.asyncio
async def test_find_device_id_suffix_fallback():
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if request.url.path == "/devices/" and "projection=_id" in url \
                and "query" not in url:
            return httpx.Response(200, json=[{"_id": "000AC2-HG6045F3-FHTTC19C67EA"}])
        if "query" in url and "000AC2" in url:
            # get_device kandidat suffix: serial penuh harus cocok
            # sebelum kandidat diterima (putaran 23).
            return httpx.Response(200, json=[{
                "_id": "000AC2-HG6045F3-FHTTC19C67EA",
                "InternetGatewayDevice": {
                    "DeviceInfo": {"SerialNumber": {"_value": "FHTTC19C67EA"}},
                },
            }])
        return httpx.Response(200, json=[])

    found = await _client(handler).find_device_id("FHTTC19C67EA")
    assert found == "000AC2-HG6045F3-FHTTC19C67EA"


@pytest.mark.asyncio
async def test_find_device_id_suffix_serial_beda_ditolak():
    """Kandidat suffix yang serial penuhnya beda tidak boleh diterima:
    ekor serial sama bisa milik device pelanggan lain."""
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if request.url.path == "/devices/" and "projection=_id" in url \
                and "query" not in url:
            return httpx.Response(200, json=[{"_id": "000AC2-HG6045F3-XXXXXC19C67EA"}])
        if "query" in url:
            return httpx.Response(200, json=[{
                "_id": "000AC2-HG6045F3-XXXXXC19C67EA",
                "InternetGatewayDevice": {
                    "DeviceInfo": {"SerialNumber": {"_value": "XXXXXC19C67EA"}},
                },
            }])
        return httpx.Response(200, json=[])

    found = await _client(handler).find_device_id("FHTTC19C67EA")
    assert found is None


@pytest.mark.asyncio
async def test_edit_ppp_per_field_gagal_parsial():
    sent_paths = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = request.content.decode()
        sent_paths.append(body)
        if "MaxMRUSize" in body:
            return httpx.Response(500, json={"error": "boom"})
        return httpx.Response(200, json={"_id": "task1"})

    result = await acs.edit_ppp_params(
        _client(handler), "dev1",
        {"username": "user1", "password": "secret", "max_mru": 1492})
    assert result["sent"] == ["username", "password"]
    assert result["failed"] == ["max_mru"]


@pytest.mark.asyncio
async def test_edit_generic_menolak_path_di_luar_igd():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={})

    with pytest.raises(acs.AcsError):
        await acs.edit_generic_params(
            _client(handler), "dev1",
            [{"path": "Device.WiFi.SSID", "value": "x", "type": "xsd:string"}])
    with pytest.raises(acs.AcsError):
        await acs.edit_generic_params(
            _client(handler), "dev1",
            [{"path": "InternetGatewayDevice.WANDevice.1", "value": "x",
              "type": "xsd:string"}])


def test_device_summary_tanpa_password():
    device = {
        "_id": "00259E-HG8145V5-48575443AB12",
        "_lastInform": "2026-12-04T10:00:00Z",
        "InternetGatewayDevice": {
            "DeviceInfo": {
                "Manufacturer": {"_value": "Huawei"},
                "ModelName": {"_value": "HG8145V5"},
                "SerialNumber": {"_value": "48575443AB12"},
            },
            "WANDevice": {"1": {"WANConnectionDevice": {"1": {
                "WANPPPConnection": {"1": {
                    "Username": {"_value": "pelanggan1"},
                    "Password": {"_value": "rahasia"},
                    "ConnectionStatus": {"_value": "Connected"},
                    "ExternalIPAddress": {"_value": "100.64.1.2"},
                }},
            }}}},
            "LANDevice": {"1": {"WLANConfiguration": {"1": {
                "SSID": {"_value": "RumahKu"},
                "PreSharedKey": {"1": {"KeyPassphrase": {"_value": "wifirahasia"}}},
            }}}},
        },
    }
    summary = acs.device_summary(device)
    assert summary["ppp"][0]["username"] == "pelanggan1"
    assert summary["ppp"][0]["external_ip"] == "100.64.1.2"
    assert summary["wlan"][0]["ssid"] == "RumahKu"
    blob = str(summary)
    assert "rahasia" not in blob
    assert "wifirahasia" not in blob


# --------------------------------------------------------------- VPN

STATUS_LOG = """TITLE,OpenVPN 2.6
HEADER,CLIENT_LIST,Common Name,Real Address,Virtual Address,Virtual IPv6 Address,Bytes Received,Bytes Sent,Connected Since,Connected Since (time_t),Username,Client ID,Peer ID,Data Channel Cipher
CLIENT_LIST,mikrotik-1,203.0.113.10:58028,10.198.198.5,,238822,4927,2026-12-04 17:27:14,1796380034,UNDEF,1,1,AES-128-CBC
HEADER,ROUTING_TABLE,Virtual Address,Common Name,Real Address,Last Ref,Last Ref (time_t)
ROUTING_TABLE,10.198.198.5,mikrotik-1,203.0.113.10:58028,2026-12-04 17:27:14,1796380034
END
"""


def test_parse_status_log_per_cn():
    live = vpn.parse_status_log(STATUS_LOG)
    assert live["mikrotik-1"]["client_ip"] == "203.0.113.10"
    assert live["mikrotik-1"]["tunnel_ip"] == "10.198.198.5"
    assert live["mikrotik-1"]["bytes_in"] == 238822
    assert "mikrotik-2" not in live


def test_validate_routes_dan_ccd():
    assert vpn._validate_routes(["10.10.0.0/24", "10.10.0.0/24", ""]) == ["10.10.0.0/24"]
    assert vpn._ccd_content(["10.10.0.0/24"]) == "iroute 10.10.0.0 255.255.255.0\n"
    with pytest.raises(ValidationAppError):
        vpn._validate_routes(["bukan-cidr"])
    with pytest.raises(ValidationAppError):
        vpn._validate_username("ada spasi")
    with pytest.raises(ValidationAppError):
        vpn._validate_username("titik.saja")


async def test_cert_path_whitelist():
    from app.core.exceptions import NotFoundError

    class _Db:
        async def scalar(self, stmt):
            return 1

    with pytest.raises(NotFoundError):
        await vpn.cert_path(_Db(), "../etc/passwd")
    with pytest.raises(NotFoundError):
        await vpn.cert_path(_Db(), "mikrotik-1.exe")


# ------------------------------------------------- gerbang aksi ACS per metode

class _FakeOnu:
    def __init__(self, config_method):
        self.id = 7
        self.olt_id = 3
        self.config_method = config_method


class _FakeDb:
    async def commit(self):
        pass


class _FakeJob:
    id = 99


async def test_aksi_acs_ditolak_bila_onu_belum_tr069(monkeypatch):
    """Aksi ACS hanya untuk ONU yang memakai TR-069 dari aplikasi;
    push-profile tetap boleh karena itulah jalan memasangnya."""
    from app.services import tr069_service as svc

    async def fake_scoped(db, onu_id, user):
        return _FakeOnu("omci")

    async def fake_enqueue(db, job_type, **kw):
        return _FakeJob()

    monkeypatch.setattr(svc, "_scoped_onu", fake_scoped)
    monkeypatch.setattr(svc, "enqueue", fake_enqueue)
    user = type("U", (), {"id": 1})()
    for kind, body in [("refresh", {}), ("reboot", {}),
                       ("set-params", {"section": "ppp", "fields": {}})]:
        with pytest.raises(ValidationAppError):
            await svc.enqueue_action(_FakeDb(), 7, kind, body, user)
    # Pasang profil (dan lepas) tetap diizinkan untuk ONU OMCI.
    assert await svc.enqueue_action(_FakeDb(), 7, "push-profile",
                                    {"profile_id": None}, user) == 99


async def test_aksi_acs_boleh_bila_onu_tr069(monkeypatch):
    from app.services import tr069_service as svc

    async def fake_scoped(db, onu_id, user):
        return _FakeOnu("tr069")

    async def fake_enqueue(db, job_type, **kw):
        return _FakeJob()

    monkeypatch.setattr(svc, "_scoped_onu", fake_scoped)
    monkeypatch.setattr(svc, "enqueue", fake_enqueue)
    user = type("U", (), {"id": 1})()
    assert await svc.enqueue_action(_FakeDb(), 7, "refresh", {}, user) == 99



async def test_push_profile_vlan_mode_popup(monkeypatch):
    """Popup pemilih profil boleh menimpa mode VLAN; nilai lain ditolak."""
    from app.services import tr069_service as svc

    async def fake_scoped(db, onu_id, user):
        return _FakeOnu("omci")

    seen = {}

    async def fake_enqueue(db, job_type, **kw):
        seen.update(kw)
        return _FakeJob()

    monkeypatch.setattr(svc, "_scoped_onu", fake_scoped)
    monkeypatch.setattr(svc, "enqueue", fake_enqueue)
    user = type("U", (), {"id": 1})()
    with pytest.raises(ValidationAppError):
        await svc.enqueue_action(_FakeDb(), 7, "push-profile",
                                 {"profile_id": None, "vlan_mode": "aneh"}, user)
    await svc.enqueue_action(_FakeDb(), 7, "push-profile",
                             {"profile_id": None, "vlan_mode": "internet"}, user)
    assert seen["payload"]["vlan_mode"] == "internet"


@pytest.mark.asyncio
async def test_resolve_mgmt_vlan_jatuh_ke_vlan_manajemen_onu():
    """Profil tanpa mgmt_vlan memakai VLAN manajemen yang sudah
    terpasang di ONU (IP Manajemen), mis. VLAN 100."""
    from types import SimpleNamespace

    from app.services.tr069_service import _resolve_mgmt_vlan

    class FakeDb:
        def __init__(self, rows):
            self.rows = rows

        async def execute(self, _stmt):
            return iter(self.rows)

    onu = SimpleNamespace(olt_id=1, service_vlan_ids=[15, 100])
    profile = SimpleNamespace(mgmt_vlan=None)

    # Master management VLAN 100 ditemukan: dipakai.
    assert await _resolve_mgmt_vlan(FakeDb([(100,)]), onu, profile) == 100
    # mgmt_vlan profil menang tanpa menyentuh DB.
    profile.mgmt_vlan = 99
    assert await _resolve_mgmt_vlan(FakeDb([]), onu, profile) == 99
    # Tanpa VLAN manajemen di ONU: None (422 di pintu masuk).
    profile.mgmt_vlan = None
    assert await _resolve_mgmt_vlan(FakeDb([]), onu, profile) is None
    # service_vlan_ids kosong: None tanpa query.
    onu.service_vlan_ids = None
    assert await _resolve_mgmt_vlan(FakeDb([(100,)]), onu, profile) is None


@pytest.mark.asyncio
async def test_lock_olt_timeout_jatuh_ke_baca_tanpa_kunci():
    """Kunci baris OLT sibuk (55P03): percobaan dibatasi lalu baca
    tanpa kunci, enqueue tidak menggantung."""
    from contextlib import asynccontextmanager

    from sqlalchemy.exc import DBAPIError

    from app.repositories.olt_repo import _lock_olt_id

    class Orig(Exception):
        sqlstate = "55P03"

    class FakeDb:
        def __init__(self):
            self.calls = 0
            self.timeouts = []

        async def execute(self, stmt):
            self.timeouts.append(str(stmt))

        @asynccontextmanager
        async def begin_nested(self):
            yield

        async def scalar(self, stmt):
            self.calls += 1
            if self.calls <= 4:
                raise DBAPIError("lock", {}, Orig())
            return 158

    db = FakeDb()
    assert await _lock_olt_id(db, 158, 1000) == 158
    assert db.calls == 5  # 4 percobaan kunci + 1 baca tanpa kunci
    assert any("1000ms" in t for t in db.timeouts)
    assert any("'0'" in t for t in db.timeouts)  # timeout direset


@pytest.mark.asyncio
async def test_lock_olt_timeout_berhasil_pada_percobaan_kedua():
    from contextlib import asynccontextmanager

    from sqlalchemy.exc import DBAPIError

    from app.repositories.olt_repo import _lock_olt_id

    class Orig(Exception):
        sqlstate = "55P03"

    class FakeDb:
        def __init__(self):
            self.calls = 0

        async def execute(self, stmt):
            pass

        @asynccontextmanager
        async def begin_nested(self):
            yield

        async def scalar(self, stmt):
            self.calls += 1
            if self.calls == 1:
                raise DBAPIError("lock", {}, Orig())
            return 158

    db = FakeDb()
    assert await _lock_olt_id(db, 158, 1000) == 158
    assert db.calls == 2


def test_vendor_serial_kebalikan_alt_serial():
    from app.services.genieacs_service import alt_serial, vendor_serial

    assert alt_serial("HWTC23097EB1") == "4857544323097EB1"
    assert vendor_serial("4857544323097EB1") == "HWTC23097EB1"
    assert vendor_serial("FHTTC19C1549") == ""
    assert vendor_serial("") == ""
