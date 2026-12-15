"""Putaran 651 backend: domain entri service-port keadaan ONU.

Cermin D158-1 (entri flow/vlan-filter stanza pon-onu-mng di luar
batas pri/VLAN membuat keadaan mng tidak terbaca): entri
service-port stanza interface sebelumnya diterima apa adanya
selama tokennya digit ASCII <=10 digit. Indeks/vport di luar
1..512 (domain builder MAX_SERVICE_PORT_INDEX dan vport tabel
MAC) atau user-vlan/vlan di luar 1..4094 adalah baris korup
(keluaran bergeser/wrap), bukan keadaan terbaca: peta itu
mengalir ke attached_vlans_plan yang menolaknya sebagai
CommandValidationError permanen, dan ke perbandingan upsert
yang memperlakukannya sebagai fakta perangkat. Keadaan iface
wajib tidak terbaca (None) supaya pemanggil jatuh ke urutan
penuh / gagal transient yang bisa di-retry, pola flow mng.
"""

import pytest

from app.drivers.zte_c320 import parse_onu_running_state


def _iface(service_port_line: str) -> str:
    return (
        "interface gpon-onu_1/2/1:3\n"
        "  name Pelanggan\n"
        "  tcont 1 profile 100M\n"
        "  gemport 1 tcont 1\n"
        f"  {service_port_line}\n"
        "!\n"
    )


@pytest.mark.parametrize("line", [
    # Indeks di luar domain builder 1..512.
    "service-port 0 vport 1 user-vlan 100 vlan 100",
    "service-port 513 vport 1 user-vlan 100 vlan 100",
    # Vport di luar 1..512.
    "service-port 1 vport 0 user-vlan 100 vlan 100",
    "service-port 1 vport 513 user-vlan 100 vlan 100",
    # VLAN di luar 1..4094, kedua sisi.
    "service-port 1 vport 1 user-vlan 0 vlan 100",
    "service-port 1 vport 1 user-vlan 4095 vlan 100",
    "service-port 1 vport 1 user-vlan 100 vlan 0",
    "service-port 1 vport 1 user-vlan 100 vlan 99999",
    # Nilai terparse 10 digit yang mustahil, bukan token raksasa
    # tak terparse (yang tetap dilewati, kontrak putaran 29).
    "service-port 1 vport 1 user-vlan 100 vlan 9999999999",
    # Entri sah di samping entri korup: keadaan tetap tidak
    # terbaca utuh, bukan peta parsial yang mengaku lengkap.
    "service-port 1 vport 1 user-vlan 100 vlan 100\n"
    "  service-port 2 vport 2 user-vlan 200 vlan 99999",
])
def test_service_port_di_luar_domain_tidak_terbaca(line):
    iface, _mng = parse_onu_running_state(_iface(line), expected=(2, 1, 3))
    assert iface is None


def test_service_port_sah_tetap_terbaca():
    iface, _mng = parse_onu_running_state(
        _iface("service-port 1 vport 1 user-vlan 100 vlan 100\n"
               "  service-port 512 vport 512 user-vlan 4094 vlan 4094"),
        expected=(2, 1, 3))
    assert iface is not None
    assert iface["service_port"] == {
        1: {"vport": 1, "user_vlan": 100, "vlan": 100},
        512: {"vport": 512, "user_vlan": 4094, "vlan": 4094},
    }
