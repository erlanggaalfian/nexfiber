"""Putaran 497 C/D: mask perangkat berbentuk prefix polos bukan mask.

Parser mask laporan CLI (parse_ip_host_value, wan_block) dan pohon
ACS (_mask_or_none) memakai ip_network(f"0.0.0.0/{token}"), yang
menafsirkan token "24" sebagai prefix /24 lalu mengarang mask
255.255.255.0. Render perangkat selalu mask titik; token prefix
polos adalah keluaran bergeser/rusak. Jalur tulis dan sinkron
(normalize_netmask) sudah menolak bentuk itu, jadi parser baca
wajib sepakat: tidak terbaca, bukan mask karangan yang lalu
tersimpan/ditampilkan sebagai fakta perangkat.
"""

from app.drivers import onu_report
from app.services.genieacs_service import _mask_or_none


def test_ip_host_mask_prefix_polos_tidak_terbaca():
    parsed = onu_report.parse_ip_host_value(
        "ip 10.0.0.5 mask 24 gateway 10.0.0.1")
    assert parsed["mode"] == "unknown"
    # Mask titik sah tetap terbaca apa adanya.
    ok = onu_report.parse_ip_host_value(
        "ip 10.0.0.5 mask 255.255.255.0 gateway 10.0.0.1")
    assert ok["mode"] == "static"
    assert ok["mask"] == "255.255.255.0"
    # Bentuk prefix eksplisit ip-address X/24 tetap sah (render lain).
    prefix = onu_report.parse_ip_host_value(
        "ip-address 10.0.0.5/24 gateway 10.0.0.1")
    assert prefix["mode"] == "static"
    assert prefix["mask"] == "255.255.255.0"


def test_wan_block_mask_prefix_polos_tidak_ditampilkan():
    block = onu_report.wan_block(
        "Host ID: 1\n"
        "MAC address: 0011.2233.4455\n"
        "Current IP address: 10.0.0.9\n"
        "Current mask: 24\n")
    assert "Subnet mask" not in block
    assert "255.255.255.0" not in block


def test_acs_mask_prefix_polos_tidak_terbaca():
    assert _mask_or_none("24") is None
    assert _mask_or_none("32") is None
    assert _mask_or_none("255.255.255.0") == "255.255.255.0"
    assert _mask_or_none("0.0.0.0") is None
    assert _mask_or_none("255.255.0.255") is None
