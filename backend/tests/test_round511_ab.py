"""Putaran 511 (backend A/B): gateway pool IP pada respons wajib
kanonis seperti domain tulisnya.

Jalur tulis mewajibkan gateway berupa IPv4 host di dalam CIDR
pool (bukan alamat network/broadcast pada prefix di bawah /31)
lewat _gateway plus check_gateway_in_cidr, tetapi _pool_out
meneruskan nilai tersimpan apa adanya sementara perhitungan
used/free/next_free_ip diam-diam mengabaikan gateway yang tidak
sah atau di luar rentang host. Baris warisan/suntingan manual
karena itu mengklaim gateway yang tidak pernah menempati alamat:
operator melihat gateway terpasang, next_free_ip bisa menawarkan
alamat lain tanpa reservasi itu, dan form yang menyimpan kembali
nilai tampilannya ditolak 422. Di luar domain tulis bukan nilai
sah, jadi None, pola teks opsional putaran 508.
"""

import ipaddress
from types import SimpleNamespace

from app.services.network_master_service import _pool_out


def _pool(gateway, cidr="10.0.0.0/30"):
    return SimpleNamespace(
        id=1, name="WAN", cidr=cidr, kind="wan", olt_id=None,
        gateway=gateway, note=None)


def test_gateway_sah_dikanonisasi_saat_dibaca():
    out = _pool_out(_pool(" 10.0.0.1 "), set())
    assert out.gateway == "10.0.0.1"
    assert out.used_addresses == 1
    assert out.next_free_ip == "10.0.0.2"


def test_gateway_kosong_jadi_none():
    for raw in (None, "", "   "):
        out = _pool_out(_pool(raw), set())
        assert out.gateway is None
        assert out.used_addresses == 0
        assert out.next_free_ip == "10.0.0.1"


def test_gateway_di_luar_domain_tulis_jadi_none():
    # Bukan IPv4 sah, IPv6, di luar CIDR, alamat network, dan
    # alamat broadcast: kelimanya ditolak jalur tulis dan tidak
    # pernah menempati host pada perhitungan, jadi respons tidak
    # boleh mengklaimnya sebagai gateway pool.
    for raw in ("bukan-ip", "999.0.0.1", "2001:db8::1",
                "10.0.1.1", "10.0.0.0", "10.0.0.3", 42):
        out = _pool_out(_pool(raw), set())
        assert out.gateway is None, raw
        assert out.used_addresses == 0, raw
        assert out.free_addresses == out.total_addresses, raw
        assert out.next_free_ip == "10.0.0.1", raw


def test_gateway_pool_ipv6_warisan_jadi_none():
    # Pool warisan IPv6 tetap tampil apa adanya tanpa perhitungan
    # host IPv4 (putaran 115), tetapi gateway IPv4 di dalamnya
    # bukan pasangan yang bisa dibuat jalur tulis (gateway wajib
    # di dalam CIDR) dan tidak menempati apa pun.
    out = _pool_out(
        _pool("10.0.0.1", cidr="2001:db8::/126"), set())
    assert out.gateway is None
    assert out.next_free_ip is None


def test_gateway_host_slash31_tetap_sah():
    # /31 tidak punya alamat network/broadcast terpisah
    # (RFC 3021): kedua alamat adalah host, sama seperti
    # check_gateway_in_cidr jalur tulis.
    out = _pool_out(
        _pool("10.0.0.0", cidr="10.0.0.0/31"),
        {ipaddress.IPv4Address("10.0.0.1")})
    assert out.gateway == "10.0.0.0"
    assert out.used_addresses == 2
    assert out.next_free_ip is None
