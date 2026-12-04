"""Putaran 36 (2026-12-05 00:00 WIB): instance TR-069 non-numerik.

_instances menjanjikan instance numerik, tetapi kunci bukan digit
(metadata tanpa garis bawah, sisa pohon aneh dari ACS) ikut lolos dan
mengalir menjadi index ringkasan: judul WLAN bisa menampilkan kunci
aneh dan PATHS.wlan(Number(index)) menjadi NaN di frontend. Kini
hanya kunci digit yang instance sungguhan.
"""
from app.services import genieacs_service as acs


def test_instances_hanya_kunci_digit():
    node = {
        "2": {"SSID": {"_value": "Dua"}},
        "1": {"SSID": {"_value": "Satu"}},
        "10": {"SSID": {"_value": "Sepuluh"}},
        "_timestamp": {"_value": "2026"},
        "metadata": {"_value": "aneh"},
        "1a": {"SSID": {"_value": "Campuran"}},
        "3": "bukan dict",
    }
    out = acs._instances(node)
    assert [k for k, _n in out] == ["1", "2", "10"]


def test_instances_bukan_dict_kosong():
    assert acs._instances(None) == []
    assert acs._instances("teks") == []
    assert acs._instances({}) == []


def test_device_summary_wlan_kunci_aneh_diabaikan():
    def v(x):
        return {"_value": x}

    device = {
        "_id": "dev-36", "_lastInform": "2026-12-05T00:00:00Z",
        "InternetGatewayDevice": {
            "DeviceInfo": {"SerialNumber": v("4857544300000036")},
            "LANDevice": {"1": {"WLANConfiguration": {
                "1": {"SSID": v("Rumah"), "Enable": v(True)},
                "aneh": {"SSID": v("Hantu"), "Enable": v(True)},
                "_meta": {"SSID": v("Meta")},
            }}},
        },
    }
    s = acs.device_summary(device)
    assert [w["index"] for w in s["wlan"]] == [1]
    assert s["wlan"][0]["ssid"] == "Rumah"


def test_device_summary_wan_kunci_aneh_diabaikan():
    def v(x):
        return {"_value": x}

    device = {
        "_id": "dev-36b",
        "InternetGatewayDevice": {
            "WANDevice": {"1": {"WANConnectionDevice": {
                "1": {"WANIPConnection": {"1": {
                    "Name": v("Internet"), "ExternalIPAddress": v("100.64.0.2"),
                }}},
                "x": {"WANIPConnection": {"1": {
                    "Name": v("Hantu"), "ExternalIPAddress": v("100.64.0.9"),
                }}},
            }}},
        },
    }
    s = acs.device_summary(device)
    assert len(s["ip"]) == 1
    assert s["ip"][0]["external_ip"] == "100.64.0.2"
