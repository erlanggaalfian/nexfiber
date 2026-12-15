"""Putaran 619: counter byte status log VPN di luar uint64.

_counter_value membatasi token digit ASCII maks 20 digit, tetapi
20 digit masih bisa jauh di atas nilai maksimum uint64
(18446744073709551615), misalnya 99999999999999999999. Counter
byte OpenVPN adalah uint64, jadi nilai di atas itu mustahil dan
tidak boleh tampil sebagai bytes_in/bytes_out nyata di daftar
tunnel. Baris log rusak seperti itu harus menjadi None (tanpa
bacaan), sama seperti token bukan digit, tanpa menggagalkan
parse seluruh log dan tanpa membuang field sah lain pada baris
yang sama.
"""
from app.services.vpn_service import parse_status_log

_UINT64_MAX = 2**64 - 1


def _line(bytes_in: str, bytes_out: str) -> str:
    return (
        "CLIENT_LIST,mikrotik-1,203.0.113.5:1194,10.198.198.2,,"
        f"{bytes_in},{bytes_out}\nEND\n"
    )


def test_counter_di_atas_uint64_jadi_none():
    clients = parse_status_log(_line("99999999999999999999", "2000"))
    info = clients["mikrotik-1"]
    assert info["bytes_in"] is None
    # Field sah lain pada baris yang sama tidak ikut hilang.
    assert info["bytes_out"] == 2000
    assert info["client_ip"] == "203.0.113.5"
    assert info["tunnel_ip"] == "10.198.198.2"


def test_counter_satu_di_atas_uint64_max_jadi_none():
    clients = parse_status_log(_line("1000", str(_UINT64_MAX + 1)))
    info = clients["mikrotik-1"]
    assert info["bytes_in"] == 1000
    assert info["bytes_out"] is None


def test_counter_uint64_max_tetap_sah():
    clients = parse_status_log(_line(str(_UINT64_MAX), "0"))
    info = clients["mikrotik-1"]
    assert info["bytes_in"] == _UINT64_MAX
    assert info["bytes_out"] == 0
