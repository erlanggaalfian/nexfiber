"""Putaran 656 backend: path URL layanan TR-069 wajib URI sah.

Validator simpan URL (profil ACS dan pengaturan NBI/CWMP) dan
builder CLI TR-069 hanya menilai skema, host, port, kredensial
tertanam, query/fragment, spasi, dan kontrol. Path berkarakter
di luar RFC 3986 (backslash, pipa, non-ASCII) atau percent-
encoding rusak (%zz) lolos tersimpan lalu terkirim apa adanya
ke ONU lewat perintah tr069-mgmt: klien HTTP ONU menilai path
itu berbeda (backslash dibaca pemisah oleh sebagian klien) atau
menolaknya, job push tetap mengaku sukses dan ONU tidak pernah
inform. Baris warisan berpath sama juga tampil apa adanya di
respons profil, lalu form yang menyimpannya kembali tertahan
422 sesudah validator diperbaiki bila jalur baca tidak ikut
membuang path rusak itu.
"""

import pytest

from app.core.exceptions import ValidationAppError
from app.drivers.errors import CommandValidationError
from app.drivers.zte_onu_actions import build_tr069
from app.services.tr069_service import _acs_url_out, _validate_service_url

BAD_PATH_URLS = [
    r"http://acs.example:7547/cwmp\evil",
    "http://acs.example:7547/%zz",
    "http://acs.example:7547/%2",
    "http://acs.example:7547/café",
    "http://acs.example:7547/cwmp|evil",
    "http://acs.example:7547/cwmp<evil>",
    "http://acs.example:7547/cwmp^evil",
    "http://acs.example:7547/cwmp`evil",
    "http://acs.example:7547/cwmp{evil}",
]


@pytest.mark.parametrize("url", BAD_PATH_URLS)
def test_validate_service_url_rejects_invalid_path(url):
    with pytest.raises(ValidationAppError):
        _validate_service_url(url, "ACS", allow_loopback=False)


@pytest.mark.parametrize("url", BAD_PATH_URLS)
def test_build_tr069_rejects_invalid_path(url):
    with pytest.raises(CommandValidationError):
        build_tr069(1, 1, 1, acs_url=url, mgmt_vlan=100)


@pytest.mark.parametrize("url", BAD_PATH_URLS)
def test_acs_url_out_drops_invalid_path(url):
    assert _acs_url_out(url) == "http://acs.example:7547"


def test_valid_paths_still_accepted():
    for url in (
        "http://acs.example:7547/cwmp",
        "http://acs.example:7547/",
        "http://acs.example:7547",
        "https://acs.example:7547/a-b_c.d~e/f%20g",
        "http://acs.example:7547/cwmp:1@x",
    ):
        _validate_service_url(url, "ACS", allow_loopback=False)
        assert _acs_url_out(url) == url
    commands = build_tr069(
        1, 1, 1, acs_url="http://acs.example:7547/cwmp", mgmt_vlan=100)
    assert any("acs.example:7547/cwmp" in c for c in commands)
