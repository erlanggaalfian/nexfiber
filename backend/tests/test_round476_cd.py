"""Putaran 476 C/D: skema URL ACS huruf besar/campuran.

Validator simpan profil TR-069 menilai skema lewat urlsplit,
yang menormalkan skema ke huruf kecil: "HTTP://acs.../cwmp"
lolos simpan dan tersimpan apa adanya. Builder CLI titik
terakhir memeriksa awalan persis huruf kecil, jadi profil yang
sah tersimpan itu selalu gagal di job tr069_push dan templat
authorize/resync/replace dengan "ACS URL must be http:// or
https://" padahal skemanya memang http (skema URL tidak peka
huruf). Builder wajib menerima bentuk yang diterima validator
simpan dan mengirim skema kanonis huruf kecil ke perangkat,
tanpa melonggarkan penolakan skema lain.
"""

import pytest

from app.drivers.errors import CommandValidationError
from app.drivers.zte_onu_actions import build_tr069
from app.services.tr069_service import _validate_service_url


@pytest.mark.parametrize("url,expected", [
    ("HTTP://acs.example.com:7547/cwmp",
     "http://acs.example.com:7547/cwmp"),
    ("Http://acs.example.com/cwmp",
     "http://acs.example.com/cwmp"),
    ("HTTPS://acs.example.com/cwmp",
     "https://acs.example.com/cwmp"),
    ("http://acs.example.com/cwmp",
     "http://acs.example.com/cwmp"),
])
def test_acs_url_scheme_case_accepted_and_canonicalized(url, expected):
    # Kontrak validator simpan: bentuk ini sah tersimpan.
    _validate_service_url(url, "ACS", allow_loopback=False)
    commands = build_tr069(1, 1, 1, acs_url=url, mgmt_vlan=100)
    assert f"tr069-mgmt 1 acs {expected}" in commands


@pytest.mark.parametrize("url", [
    "FTP://acs.example.com/cwmp",
    "http:/acs.example.com/cwmp",
    "http:acs.example.com/cwmp",
])
def test_acs_url_non_http_scheme_still_rejected(url):
    with pytest.raises(CommandValidationError):
        build_tr069(1, 1, 1, acs_url=url, mgmt_vlan=100)
