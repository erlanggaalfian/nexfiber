"""Putaran 341 backend A/B.

- A341-1: bentuk alamat inet_aton bukan IPv4 empat kelompok
  (127.1, 2130706433, 0x7f000001, 017700000001, 1.2.3,
  123.456, 0x7f.1) lolos normalize_host_token sebagai "nama
  host" karena tiap labelnya huruf/angka sah. Resolver
  (inet_aton, dipakai gethostbyname dan klien SIP/NTP/VPN/
  ACS di device) menafsirkan bentuk itu sebagai alamat IP:
  127.1 dan 2130706433 dan 0x7f000001 semuanya 127.0.0.1,
  1.2.3 adalah 1.2.0.3, 123.456 adalah 123.0.1.200. Jadi
  cek loopback allow_loopback=False (server SIP, server
  NTP, host publik VPN, host URL ACS yang dihubungi device
  lain) bisa ditembus, dan host yang tersimpan menunjuk
  alamat lain dari yang dibaca operator. Ini sisa tercatat
  "hostname label numerik bukan IPv4" putaran 332/338.
  Bentuk semua-label-numerik (desimal atau heksadesimal
  0x..) wajib ditulis IPv4 empat kelompok kanonis; nama
  host berlabel numerik dengan TLD huruf tetap sah.
"""

import pytest

from app.core.ipv4 import StaticIpv4Error, normalize_host_token
from app.schemas.network_masters import VoipProfileIn


@pytest.mark.parametrize("host", [
    "127.1",            # inet_aton: 127.0.0.1
    "2130706433",       # inet_aton: 127.0.0.1
    "0x7f000001",       # inet_aton: 127.0.0.1
    "017700000001",     # inet_aton oktal: 127.0.0.1
    "0x7f.1",           # inet_aton: 127.0.0.1
    "0x7f.0.0.1",       # inet_aton: 127.0.0.1
    "1.2.3",            # inet_aton: 1.2.0.3
    "123.456",          # inet_aton: 123.0.1.200
    "10.1",             # inet_aton: 10.0.0.1
    "12345",            # inet_aton: 0.0.48.57
    "127.1.",           # titik akar tidak menolong
])
def test_a341_1_bentuk_inet_aton_ditolak(host):
    with pytest.raises(StaticIpv4Error):
        normalize_host_token(host, "Server uji",
                             allow_loopback=False)
    # Bukan soal loopback saja: bentuknya bukan nama host dan
    # bukan IPv4 kanonis, jadi pemanggil yang mengizinkan
    # loopback pun wajib menulis 127.0.0.1.
    with pytest.raises(StaticIpv4Error):
        normalize_host_token(host, "Server uji",
                             allow_loopback=True)


@pytest.mark.parametrize("host", [
    "sip.example.id",
    "123.example.id",       # label numerik + TLD huruf: nama host
    "0x7f.example.id",      # label mirip heksa + TLD huruf
    "server123.example.id",
    "123server.example.id",
    "pool.ntp.org",
    "10.0.0.50",            # IPv4 kanonis tetap sah
])
def test_a341_1_nama_host_dan_ipv4_kanonis_tetap_sah(host):
    assert normalize_host_token(
        host, "Server uji", allow_loopback=False) == host


def test_a341_1_sip_server_bentuk_inet_aton_ditolak():
    with pytest.raises(Exception):
        VoipProfileIn(name="SIP", sip_server="127.1")
    ok = VoipProfileIn(name="SIP", sip_server="sip.example.id")
    assert ok.sip_server == "sip.example.id"
