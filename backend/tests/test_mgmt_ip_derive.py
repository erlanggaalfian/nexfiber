"""Management IP ONU TR-069 terisi dari pohon ACS.

Keluhan pemilik 2026-12-05: baris Mgmt IP Detail ONU 823 hanya
menampilkan "DHCP · VLAN 100" tanpa IP, padahal IP terbaca dari
TR-069. Derive kini membaca koneksi manajemen (atau host
ConnectionRequestURL) dan mengisi ip_address + mgmt_ip_mode.
"""
from types import SimpleNamespace

from app.services import tr069_service


def _v(value):
    return {"_value": value}


def _fh_device(mgmt_ip="10.111.200.60", with_mgmt_conn=True):
    wcd = {
        "2": {"WANPPPConnection": {"1": {
            "Name": _v("2_INTERNET_R_VID_15"),
            "Enable": _v(True),
            "ConnectionStatus": _v("Connected"),
            "ConnectionType": _v("IP_Routed"),
            "ExternalIPAddress": _v("172.29.108.97"),
            "Username": _v("1802250500012@mamura.net"),
            "VLANID": _v(15),
        }}},
    }
    if with_mgmt_conn:
        wcd["1"] = {"WANIPConnection": {"1": {
            "Name": _v("1_TR069_R_VID_100"),
            "Enable": _v(True),
            "ConnectionStatus": _v("Connected"),
            "ConnectionType": _v("IP_Routed"),
            "AddressingType": _v("DHCP"),
            "ExternalIPAddress": _v(mgmt_ip),
            "VLANID": _v(100),
        }}}
    return {
        "_id": "000AC2-HG6045F3-FHTTC1966825",
        "InternetGatewayDevice": {
            "DeviceInfo": {
                "Manufacturer": _v("FiberHome"),
                "ModelName": _v("HG6045F3"),
                "SerialNumber": _v("FHTTC1966825"),
            },
            "ManagementServer": {
                "ConnectionRequestURL": _v(f"http://{mgmt_ip}:7547/"),
            },
            "WANDevice": {"1": {"WANConnectionDevice": wcd}},
        },
    }


def test_derive_mengisi_ip_manajemen_dari_koneksi_tr069():
    derived = tr069_service._derive_from_device(_fh_device())
    assert derived["wan_mode"] == "pppoe"
    assert derived["ip_address"] == "10.111.200.60"
    assert derived["mgmt_ip_mode"] == "dhcp"


def test_derive_ip_manajemen_cadangan_connection_request_url():
    derived = tr069_service._derive_from_device(
        _fh_device(with_mgmt_conn=False))
    assert derived["ip_address"] == "10.111.200.60"
    assert "mgmt_ip_mode" not in derived


def test_apply_derive_ip_manajemen_saja_tidak_hapus_kredensial():
    onu = SimpleNamespace(
        onu_mode="routing", wan_mode="pppoe",
        pppoe_username="1802250500012@mamura.net",
        pppoe_password_enc="cipher", wan_ip_address="172.29.108.97",
        wan_vlan=15, ip_address=None, mgmt_ip_mode="dhcp")
    changed = tr069_service.apply_derived_wan(
        onu, {"ip_address": "10.111.200.60"})
    assert changed is True
    assert onu.ip_address == "10.111.200.60"
    assert onu.pppoe_username == "1802250500012@mamura.net"
    assert onu.pppoe_password_enc == "cipher"
