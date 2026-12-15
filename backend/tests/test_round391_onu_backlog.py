"""Item 11 antrean test ONU (2026-12-12): kembali management DHCP
job sukses tetapi Detail tetap static.

Akar: mode/trio manajemen milik OMCI ip-host 2 (tulis balik job
mgmt-ip + sinkron CLI), tetapi derive ACS menimpanya dari
AddressingType pohon TR-069. FiberHome HG6045F3 mengubah
AddressingType menjadi Static saat ip-host 2 statis, namun
kembali ke dhcp-enable tidak mengubahnya kembali, jadi derive
mengembalikan mode dhcp hasil job sukses menjadi static beserta
trio lama tiap Detail dibuka. ACS hanya sumber IP lease.
"""
from types import SimpleNamespace

from app.services import tr069_service


def _onu(**kw):
    base = dict(
        onu_mode="routing", wan_mode="pppoe", pppoe_username="test",
        pppoe_password_enc="cipher", wan_ip_address=None, wan_vlan=68,
        ip_address="10.111.192.250", mgmt_ip_mode="dhcp",
        wan_subnet_mask=None, wan_gateway=None, wan_dns=None,
        wan_dns_secondary=None, mgmt_subnet_mask="255.255.255.0",
        mgmt_gateway="10.111.192.1")
    base.update(kw)
    return SimpleNamespace(**base)


def test_item11_derive_acs_static_tidak_menimpa_dhcp_omci():
    onu = _onu()
    changed = tr069_service.apply_derived_wan(onu, {
        "ip_address": "10.111.192.148",
        "mgmt_ip_mode": "static",
        "mgmt_subnet_mask": "255.255.255.0",
        "mgmt_gateway": "10.111.192.1",
        "_mgmt_trio_proven": True,
    })
    assert changed is True
    # IP lease ACS tetap terbaca, mode OMCI tidak ditimpa, trio
    # statis lama dibersihkan karena mode dhcp.
    assert onu.ip_address == "10.111.192.148"
    assert onu.mgmt_ip_mode == "dhcp"
    assert onu.mgmt_subnet_mask is None
    assert onu.mgmt_gateway is None


def test_item11_derive_acs_dhcp_tidak_menimpa_static_omci():
    onu = _onu(mgmt_ip_mode="static", ip_address="10.111.192.250")
    tr069_service.apply_derived_wan(onu, {
        "ip_address": "10.111.192.250", "mgmt_ip_mode": "dhcp"})
    assert onu.mgmt_ip_mode == "static"
    assert onu.mgmt_subnet_mask == "255.255.255.0"
    assert onu.mgmt_gateway == "10.111.192.1"


def test_item11_mode_belum_dikenal_tetap_diisi_derive_acs():
    onu = _onu(mgmt_ip_mode=None, mgmt_subnet_mask=None,
               mgmt_gateway=None, ip_address=None)
    tr069_service.apply_derived_wan(onu, {
        "ip_address": "10.111.192.148", "mgmt_ip_mode": "dhcp"})
    assert onu.mgmt_ip_mode == "dhcp"
    assert onu.ip_address == "10.111.192.148"
