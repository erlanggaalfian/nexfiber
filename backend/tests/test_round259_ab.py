"""Putaran 259 A/B — response_model detail TR-069 per ONU dan
penyaringan skalar pohon ACS di sumbernya.

A259-1: GET /api/onus/{id}/tr069 adalah satu-satunya endpoint
baca besar tanpa response_model (sisa lama 253/256 yang ditunda
karena bentuk kartu dinamis). Bentuknya sebenarnya tetap:
amplop onu_detail tetap dan kunci device_summary tetap
(konstruksi backend, bukan pohon ACS mentah). Model respons
amplop + ringkasan kini mengunci bentuk kawat: field asing
tersaring, daun skalar rusak dari pohon ACS (dict/list/NaN)
menjadi None (tidak terbaca), bukan token NaN yang membuat
JSON tidak sah atau objek yang menjatuhkan render panel.

B259-1: _val meneruskan _value pohon ACS apa adanya. _value
CWMP selalu skalar; dict/list/NaN/Infinity adalah pohon rusak
dan sebelumnya mengalir ke ringkasan (manufacturer dict menjadi
teks "{...}" lewat str(_val or "") pada klasifikasi FiberHome,
NaN menjadi token JSON tidak sah). _val kini hanya meneruskan
skalar finite; bentuk lain tidak terbaca (None), pola yang
sama dengan _text_or_none putaran 154 untuk baris daftar.

B259-2: _text_or_none mengubah float non-finite menjadi teks
"nan"/"inf" dan int raksasa meledakkan str() batas digit
Python. Keduanya kini None (tidak terbaca).
"""

import json
import math
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.db import get_db
from app.core.deps import get_current_user
from app.main import app
from app.services import genieacs_service as acs
from app.services import tr069_service


def _v(value):
    return {"_value": value}


def _corrupt_device() -> dict:
    return {
        "_id": "dev-1",
        "_lastInform": "2026-12-10T00:00:00Z",
        "_registered": {"bukan": "skalar"},
        "InternetGatewayDevice": {
            "DeviceInfo": {
                "Manufacturer": _v({"rusak": 1}),
                "ModelName": _v("HG8145V5"),
                "SerialNumber": _v("HWTC1234"),
                "SoftwareVersion": _v(float("inf")),
                "HardwareVersion": _v("V5"),
                "UpTime": _v(3600),
            },
            "LANDevice": {"1": {
                "WLANConfiguration": {"1": {
                    "SSID": _v(["bukan", "teks"]),
                    "Enable": _v(True),
                    "Channel": _v(float("nan")),
                    "TotalBytesSent": _v(12345),
                }},
                "LANHostConfigManagement": {
                    "DHCPServerEnable": _v("true"),
                },
            }},
            "WANDevice": {"1": {"WANConnectionDevice": {"1": {
                "WANPPPConnection": {"1": {
                    "Name": _v("internet"),
                    "Enable": _v(1),
                    "Username": _v("user1"),
                    "ConnectionStatus": _v({"rusak": 1}),
                    "NATEnabled": _v("0"),
                    "X_HW_VLAN": _v(200),
                }},
            }}}},
        },
    }


# --- B259-1: _val hanya skalar finite ---------------------------------

def test_val_hanya_skalar_finite():
    node = {"a": _v({"x": 1}), "b": _v([1, 2]), "c": _v(float("nan")),
            "d": _v(float("inf")), "e": _v("teks"), "f": _v(0),
            "g": _v(False), "h": _v(2.5), "i": _v(None)}
    assert acs._val(node, "a") is None
    assert acs._val(node, "b") is None
    assert acs._val(node, "c") is None
    assert acs._val(node, "d") is None
    assert acs._val(node, "e") == "teks"
    assert acs._val(node, "f") == 0
    assert acs._val(node, "g") is False
    assert acs._val(node, "h") == 2.5
    assert acs._val(node, "i") is None
    assert acs._val(node, "hilang") is None
    assert acs._val("bukan-dict", "a") is None


def test_device_summary_pohon_rusak_tetap_json_sah():
    summary = acs.device_summary(_corrupt_device())
    # Serialisasi ketat: token NaN/Infinity tidak boleh ada.
    json.dumps(summary, allow_nan=False)
    assert summary["manufacturer"] is None
    assert summary["model"] == "HG8145V5"
    assert summary["software_version"] is None
    assert summary["registered"] is None
    assert summary["last_inform"] == "2026-12-10T00:00:00Z"
    wlan = summary["wlan"][0]
    assert wlan["ssid"] is None
    assert wlan["channel"] is None
    assert wlan["enable"] is True
    assert wlan["counters"]["bytes_sent"] == 12345
    ppp = summary["ppp"][0]
    assert ppp["connection_status"] is None
    assert ppp["username"] == "user1"
    assert ppp["vlan"] == 200
    # Klasifikasi FiberHome tidak mengarang manufacturer dari dict.
    assert summary["fh_acl"] is None


def test_device_summary_nilai_sah_utuh():
    summary = acs.device_summary(_corrupt_device())
    assert summary["serial_number"] == "HWTC1234"
    assert summary["device_id"] == "dev-1"
    assert summary["general"]["uptime"] == 3600
    assert summary["lan"]["dhcp_enable"] == "true"
    assert summary["ppp"][0]["nat"] == "0"


# --- B259-2: _text_or_none non-finite / int raksasa -------------------

def test_text_or_none_nonfinite_dan_raksasa():
    assert acs._text_or_none(float("nan")) is None
    assert acs._text_or_none(float("inf")) is None
    assert acs._text_or_none(float("-inf")) is None
    assert acs._text_or_none(10 ** 5000) is None
    assert acs._text_or_none(42) == "42"
    assert acs._text_or_none(2.5) == "2.5"
    assert acs._text_or_none("teks") == "teks"
    assert acs._text_or_none(True) is None
    assert acs._text_or_none({"x": 1}) is None


def test_device_identity_skalar():
    device_id, serial = acs.device_identity(_corrupt_device())
    assert device_id == "dev-1"
    assert serial == "HWTC1234"
    device = {"_id": 123,
              "InternetGatewayDevice": {"DeviceInfo": {
                  "SerialNumber": _v({"rusak": 1})}}}
    device_id, serial = acs.device_identity(device)
    assert device_id == "123"
    assert serial is None


# --- A259-1: response_model detail TR-069 -----------------------------

@pytest.fixture
async def client():
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport,
                           base_url="http://test") as ac:
        yield ac


@pytest.fixture
def authed():
    async def _fake_db():
        yield SimpleNamespace()

    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
        id=1, role="admin", admin_id=None)
    app.dependency_overrides[get_db] = _fake_db
    yield
    app.dependency_overrides.pop(get_current_user, None)
    app.dependency_overrides.pop(get_db, None)


def _detail_payload() -> dict:
    now = datetime.now(UTC)
    return {
        "onu_id": 7,
        "serial_number": "HWTC1234",
        "config_method": "tr069",
        "profile": {
            "id": 3, "name": "Profil", "acs_url": "http://acs:7547",
            "username": "acs", "has_password": True,
            "periodic_inform_interval": 300, "mgmt_vlan": 100,
            "mgmt_priority": 2, "vlan_mode": "management",
            "is_default": True, "is_active": True,
            "description": None, "created_at": now, "updated_at": now,
            "password_enc": "bocor",
        },
        "device": acs.device_summary(_corrupt_device()),
        "acs_error": None,
        "section_timestamps": {"InternetGatewayDevice.DeviceInfo": 123,
                               "InternetGatewayDevice.LANDevice.1": None},
        "genieacs_password": "bocor",
    }


async def test_tr069_detail_response_model(client, authed, monkeypatch):
    async def _detail(db, onu_id, user):
        return _detail_payload()

    monkeypatch.setattr(tr069_service, "onu_detail", _detail)
    r = await client.get("/api/onus/7/tr069")
    assert r.status_code == 200
    assert "password_enc" not in r.text
    assert "genieacs_password" not in r.text
    assert "NaN" not in r.text
    assert "Infinity" not in r.text
    body = r.json()
    assert body["onu_id"] == 7
    assert body["profile"]["name"] == "Profil"
    assert body["section_timestamps"][
        "InternetGatewayDevice.DeviceInfo"] == 123
    dev = body["device"]
    assert dev["manufacturer"] is None
    assert dev["model"] == "HG8145V5"
    assert dev["wlan"][0]["ssid"] is None
    assert dev["wlan"][0]["enable"] is True
    assert dev["wlan"][0]["counters"]["bytes_sent"] == 12345
    # Bool ACS berbentuk "true"/"0"/1 dinilai jujur menjadi bool.
    assert dev["lan"]["dhcp_enable"] is True
    assert dev["ppp"][0]["enable"] is True
    assert dev["ppp"][0]["nat"] is False
    assert dev["ppp"][0]["vlan"] == 200
    assert dev["ppp"][0]["connection_status"] is None
    assert dev["general"]["uptime"] == 3600
    assert dev["fh_acl"] is None


async def test_tr069_detail_tanpa_device(client, authed, monkeypatch):
    async def _detail(db, onu_id, user):
        return {"onu_id": 7, "serial_number": "HWTC1234",
                "config_method": "omci", "profile": None,
                "device": None, "acs_error": "ACS tidak menjawab",
                "section_timestamps": {}}

    monkeypatch.setattr(tr069_service, "onu_detail", _detail)
    r = await client.get("/api/onus/7/tr069")
    assert r.status_code == 200
    body = r.json()
    assert body["device"] is None
    assert body["acs_error"] == "ACS tidak menjawab"
    assert body["section_timestamps"] == {}


def test_summary_model_langsung_menolak_bentuk_rusak_tanpa_500():
    from app.schemas.tr069 import OnuTr069DetailOut

    payload = _detail_payload()
    # Daun rusak mentah (sebelum sanitasi _val pun) tidak 500.
    payload["device"]["wlan"][0]["channel"] = {"rusak": 1}
    payload["device"]["wlan"][0]["enable"] = "bukan-bool"
    payload["device"]["ppp"][0]["external_port"] = "bukan-angka"
    payload["device"]["general"]["cpu_usage"] = float("nan")
    out = OnuTr069DetailOut.model_validate(payload)
    dumped = out.model_dump()
    json.dumps(dumped, allow_nan=False, default=str)
    assert dumped["device"]["wlan"][0]["channel"] is None
    assert dumped["device"]["wlan"][0]["enable"] is None
    assert dumped["device"]["general"]["cpu_usage"] is None
    assert math.isfinite(dumped["device"]["optical_power"] or 0)
