"""Putaran 350 A/B: host URL layanan TR-069 bentuk tersamar.

Validator URL ACS yang dikirim ke ONU menolak loopback dan
link-local (allow_loopback=False), tetapi bentuk IPv6 v4-mapped
(::ffff:127.0.0.1) lolos karena is_loopback IPv6 hanya benar
untuk ::1, padahal socket dual-stack menghubungkannya persis ke
127.0.0.1 ONU itu sendiri. Bentuk mapped multicast/unspecified/
reserved juga lolos. IPv4 link-local polos (169.254.x.x) pun
lolos jalur normalize_host_token walau IPv6 fe80:: ditolak,
bertentangan dengan kontrak validatornya sendiri.
"""

import pytest

from app.core.exceptions import ValidationAppError
from app.services import tr069_service


@pytest.mark.parametrize("url", [
    # v4-mapped loopback: menunjuk ONU itu sendiri.
    "http://[::ffff:127.0.0.1]:7547",
    "http://[::ffff:7f00:1]:7547",
    "http://[0:0:0:0:0:ffff:127.0.0.1]:7547",
    # v4-mapped multicast / unspecified / reserved: bukan host
    # unicast yang bisa menjawab, sama seperti bentuk IPv4-nya.
    "http://[::ffff:224.0.0.1]:7547",
    "http://[::ffff:0.0.0.0]:7547",
    "http://[::ffff:240.0.0.1]:7547",
    # v4-mapped dan polos link-local: segmen ONU sendiri.
    "http://[::ffff:169.254.1.1]:7547",
    "http://169.254.1.1:7547",
])
def test_a350_url_acs_host_tersamar_ditolak(url):
    with pytest.raises(ValidationAppError):
        tr069_service._validate_service_url(
            url, "ACS", allow_loopback=False)


@pytest.mark.parametrize("url", [
    # Mapped unicast sah tetap boleh: alamat ACS LAN/publik yang
    # ditulis bentuk mapped bekerja apa adanya di dual-stack.
    "http://[::ffff:10.0.0.5]:7547",
    "http://[::ffff:8.8.8.8]:7547",
    "http://10.0.0.5:7547",
    "http://[2001:db8::1]:7547",
])
def test_a350_url_acs_host_sah_tetap_lolos(url):
    tr069_service._validate_service_url(
        url, "ACS", allow_loopback=False)


@pytest.mark.parametrize("url", [
    # URL pengaturan server-side (NBI/CWMP) menerima loopback:
    # bentuk mapped dan link-local dinilai sama seperti bentuk
    # polosnya yang memang sah di jalur ini.
    "http://[::ffff:127.0.0.1]:7559",
    "http://169.254.1.1:7559",
    "http://[::ffff:169.254.1.1]:7559",
])
def test_a350_url_server_side_loopback_tetap_lolos(url):
    tr069_service._validate_service_url(url, "NBI")


@pytest.mark.parametrize("url", [
    # Multicast/unspecified/reserved mapped bukan host di jalur
    # mana pun, sama seperti bentuk IPv4 polosnya.
    "http://[::ffff:224.0.0.1]:7559",
    "http://[::ffff:0.0.0.0]:7559",
    "http://[::ffff:240.0.0.1]:7559",
])
def test_a350_url_server_side_mapped_bukan_host_ditolak(url):
    with pytest.raises(ValidationAppError):
        tr069_service._validate_service_url(url, "NBI")
