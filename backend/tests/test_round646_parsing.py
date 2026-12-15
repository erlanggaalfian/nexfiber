"""Putaran 646: instance TR-069 berindeks 0 bukan instance sah.

Nomor instance CWMP selalu positif (addObject mengembalikan nomor
mulai 1), dan jalur tulis repo ini memang menolak indeks di bawah
1 (WLAN 1..32, port-mapping dan ACL rule 1..64). Pohon ACS rusak
yang memuat kunci "0" sebelumnya lolos _instances: ringkasan panel
menampilkan kartu berindeks 0 yang tidak bisa diubah, dan
find_wan_instances mengurutkannya sebelum instance 1 yang asli,
sehingga pemilihan koneksi internet bisa mengambil path
...WANPPPConnection.0 dan mengirim setParameterValues ke instance
yang tidak ada di perangkat, sementara koneksi asli tidak disentuh.
Kunci "0"/"00" adalah sisa pohon rusak: dilewati seperti kunci
bukan instance lain, instance positif tetap utuh.
"""
from app.services import genieacs_service as acs


def test_instance_nol_dilewati():
    node = {
        "0": {"SSID": {"_value": "Nol"}},
        "00": {"SSID": {"_value": "Nol"}},
        "1": {"SSID": {"_value": "Satu"}},
        "2": {"SSID": {"_value": "Dua"}},
    }
    assert [k for k, _n in acs._instances(node)] == ["1", "2"]


def test_hanya_instance_nol_kosong():
    assert acs._instances({"0": {"a": 1}}) == []


def _ppp_node(name):
    return {
        "Name": {"_value": name},
        "Enable": {"_value": True},
        "ConnectionStatus": {"_value": "Connected"},
        "X_HW_SERVICELIST": {"_value": "INTERNET"},
    }


def test_wan_instance_nol_tidak_mengalahkan_asli():
    device = {"InternetGatewayDevice": {"WANDevice": {"1": {
        "WANConnectionDevice": {"1": {"WANPPPConnection": {
            "0": _ppp_node("Rusak"),
            "1": _ppp_node("Asli"),
        }}},
    }}}}
    entries = acs.find_wan_instances(device)["ppp"]
    assert [e["path"] for e in entries] == [
        "InternetGatewayDevice.WANDevice.1.WANConnectionDevice.1"
        ".WANPPPConnection.1"]
