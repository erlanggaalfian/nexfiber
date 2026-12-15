"""Putaran 622 backend: kesamaan IP semantik di core/changes.

same_value membandingkan nilai IP tersimpan (objek ipaddress dari
kolom INET/CIDR) dengan nilai PATCH (string skema) sebagai string.
Notasi lain dari alamat/network yang sama karena itu dinilai
berubah: PATCH yang mengirim ulang nilai yang sama menulis log
"update" palsu dan, di update_olt, memulai rantai sinkron serta
membatalkan job pending padahal host tidak berubah.

Kasus nyata bentuk tersimpan:
- kolom INET ber-netmask terbaca psycopg sebagai IPv4Interface
  ("192.168.1.5/24"), sedangkan form mengirim host polos
  "192.168.1.5";
- host IPv6 warisan terbaca IPv6Address kanonis, isian operator
  bisa bentuk ter-expand "2001:0db8:0000::0001";
- CIDR pool/ACL terbaca IPv4Network "/24", isian bisa notasi
  netmask "192.168.1.0/255.255.255.0" yang diterima ip_network.
"""

from ipaddress import IPv4Address, IPv4Interface, IPv4Network, IPv6Address
from types import SimpleNamespace

from app.core.changes import effective_changes, same_value


def test_host_interface_tersimpan_sama_dengan_host_polos():
    assert same_value(IPv4Interface("192.168.1.5/24"), "192.168.1.5")
    assert same_value("192.168.1.5", IPv4Interface("192.168.1.5/24"))
    assert same_value(IPv4Address("192.168.1.5"), "192.168.1.5/24")
    assert not same_value(IPv4Interface("192.168.1.5/24"), "192.168.1.6")


def test_ipv6_bentuk_terexpand_sama_dengan_kanonis():
    assert same_value(IPv6Address("2001:db8::1"), "2001:0db8:0000::0001")
    assert not same_value(IPv6Address("2001:db8::1"), "2001:db8::2")


def test_cidr_notasi_netmask_sama_dengan_prefix():
    assert same_value(IPv4Network("192.168.1.0/24"),
                      "192.168.1.0/255.255.255.0")
    assert not same_value(IPv4Network("192.168.1.0/24"),
                          "192.168.1.0/255.255.255.128")


def test_beda_jenis_tetap_berubah():
    # Alamat host bukan network /32, dan CIDR ber-host-bits bukan
    # network-nya: keduanya tidak boleh disamakan diam-diam.
    assert not same_value(IPv4Network("192.168.1.5/32"), "192.168.1.5")
    assert not same_value(IPv4Network("192.168.1.0/24"), "192.168.1.5/24")
    assert not same_value(IPv4Address("192.168.1.5"), "bukan-ip")
    assert not same_value(IPv4Address("192.168.1.5"), 12345)


def test_effective_changes_host_sama_tidak_berubah():
    olt = SimpleNamespace(host=IPv4Interface("192.168.1.5/24"),
                          name="WNG")
    assert effective_changes(
        olt, {"host": "192.168.1.5", "name": "WNG"}) == {}
    assert effective_changes(
        olt, {"host": "192.168.1.6"}) == {"host": "192.168.1.6"}
