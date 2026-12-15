"""Putaran 612 backend: host IPv6 reserved pada URL layanan.

validate_url_host menolak host IPv4 reserved dan IPv4 tertanam
reserved/loopback pada bentuk v4-mapped (putaran 350), tetapi
host IPv6 reserved polos lolos: 100::1 (discard-only),
::127.0.0.1 (IPv4-compatible usang), 64:ff9b::127.0.0.1
(NAT64 menanam loopback), dan 5f00::1 (SRv6 SID) diterima
sebagai host URL ACS yang didorong ke ONU, padahal alamat itu
tidak pernah menjawab sebagai server ACS dan ONU tidak pernah
inform sementara job melaporkan sukses. Bentuk 6to4
2002:7f00:1::1 juga menanam 127.0.0.1 tetapi lolos cek
allow_loopback=False yang sama dengan bentuk mapped.
"""

import pytest

from app.core.ipv4 import StaticIpv4Error, validate_url_host


@pytest.mark.parametrize("host", [
    "100::1",               # discard-only
    "::127.0.0.1",          # IPv4-compatible usang
    "::10.0.0.1",           # idem, embedded privat tetap bukan host
    "64:ff9b::127.0.0.1",   # NAT64 well-known menanam loopback
    "64:ff9b:1::10.0.0.1",  # NAT64 local-use
    "5f00::1",              # SRv6 SID
])
def test_reserved_ipv6_url_host_rejected(host):
    with pytest.raises(StaticIpv4Error):
        validate_url_host(host, "ACS", allow_loopback=False)
    # Reserved bukan loopback sah: tetap ditolak walau loopback
    # diizinkan (pengaturan NBI server-side).
    with pytest.raises(StaticIpv4Error):
        validate_url_host(host, "NBI", allow_loopback=True)


@pytest.mark.parametrize("host", [
    "2002:7f00:1::1",     # 6to4 menanam 127.0.0.1
    "2002:a9fe:101::1",   # 6to4 menanam 169.254.1.1 link-local
    "2002:e000:1::1",     # 6to4 menanam 224.0.0.1 multicast
    "2002:f000:1::1",     # 6to4 menanam 240.0.0.1 reserved
    "2002:0:0::1",        # 6to4 menanam 0.0.0.0 unspecified
])
def test_sixtofour_embedded_bad_ipv4_rejected(host):
    with pytest.raises(StaticIpv4Error):
        validate_url_host(host, "ACS", allow_loopback=False)


def test_legitimate_ipv6_url_hosts_still_pass():
    # Loopback IPv6 sah saat diizinkan (NBI server-side).
    validate_url_host("::1", "NBI", allow_loopback=True)
    with pytest.raises(StaticIpv4Error):
        validate_url_host("::1", "ACS", allow_loopback=False)
    # Global, ULA privat, dokumentasi, mapped privat, dan 6to4
    # ber-embedded privat adalah host yang bisa menjawab.
    for host in ("2001:db8::1", "fd00::1", "::ffff:10.0.0.5",
                 "2002:a00:1::1", "2606:4700:4700::1111"):
        validate_url_host(host, "ACS", allow_loopback=False)
