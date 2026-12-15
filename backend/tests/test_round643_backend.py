"""Putaran 643 backend: IP pool dan baris INET ber-netmask.

Kolom onus.ip_address bertipe INET: nilai ber-netmask seperti
10.0.0.1/24 adalah bentuk sah kolom itu (putaran 622 mengakui
bentuk yang sama pada perbandingan PATCH: host-nya 10.0.0.1).
Saringan rentang SQL _pool_range_cond membandingkan kolom INET
itu apa adanya, jadi barisnya sampai ke Python sebagai teks
"10.0.0.1/24" lewat str(value) di _onu_ip_rows.

Tetapi _ip_index mem-parse teks itu dengan ipaddress.ip_address,
yang menolak suffix netmask, sehingga barisnya dibuang diam-diam
sebagai "tidak ter-parse". Akibatnya used_addresses kurang dan
next_free_ip menawarkan alamat yang sudah dipakai ONU itu:
operator yang memasang IP tawaran tersebut ke ONU lain membuat
dua ONU berbagi IP manajemen yang sama.

Host bagian dari nilai INET ber-netmask adalah IP terpakainya,
sama seperti penilaian ip_interface(...).ip di core/changes.py.
"""

import ipaddress
from types import SimpleNamespace

from app.services import network_master_service as svc


def _pool(cidr="10.0.0.0/24", gateway=None):
    return SimpleNamespace(
        id=1, name="Pool Mgmt", cidr=cidr, kind="mgmt", olt_id=None,
        gateway=gateway, note=None)


def test_ip_inet_ber_netmask_terhitung_terpakai():
    used = svc._used_from_rows(_pool(), [(7, "10.0.0.1/24")])
    assert used == {ipaddress.ip_address("10.0.0.1")}


def test_next_free_tidak_menawarkan_ip_inet_ber_netmask():
    used = svc._used_from_rows(
        _pool(), [(7, "10.0.0.1/24"), (7, "10.0.0.2/32")])
    out = svc._pool_out(_pool(), used)
    assert out.used_addresses == 2
    assert out.next_free_ip == "10.0.0.3"


def test_ip_rusak_dan_ipv6_tetap_dibuang():
    used = svc._used_from_rows(_pool(), [
        (7, "10.0.0.1/33"),
        (7, "bukan-ip"),
        (7, "123"),
        (7, "::1/128"),
        (7, "10.0.0.9"),
    ])
    assert used == {ipaddress.ip_address("10.0.0.9")}
