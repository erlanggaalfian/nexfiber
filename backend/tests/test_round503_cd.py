"""Putaran 503 C/D: kunci terstruktur privkey lolos sensor rahasia.

Redaksi teks mengenal privkey sejak putaran 149 D1 ("privkey aes
128 <nilai>" teredaksi), tetapi sensor nama kunci terstruktur
(is_secret_key_name, definisi bersama scrub payload jalur baca,
redaksi result jalur tulis, dan penilaian tag XML) tidak
memuatnya: bentuk menempel huruf kecil tidak punya batas kata
sebelum segmen key sehingga _segment_secret_suffix menolaknya,
dan _SECRET_KEY_PARTS hanya memuat pasangan authkey/privatekey.
Akibatnya {"privkey": <nilai>} lolos utuh ke JobOut dan bertahan
di DB, dan elemen XML <privkey><nilai></privkey> tidak teredaksi,
padahal bentuk teks dan authkey-nya teredaksi.
"""

import pytest

from app.drivers.errors import is_secret_key_name, redact_secrets
from app.repositories.job_repo import _redact_result_value
from app.services.job_service import scrub_payload_secrets

SECRET = "rahasia-privasi-503"


@pytest.mark.parametrize("name", [
    "privkey", "privkey1", "myprivkey", "snmp_privkey",
    "InternetGatewayDevice.X_Privkey",
])
def test_privkey_nama_kunci_rahasia(name):
    assert is_secret_key_name(name)


def test_privkey_scrub_payload_dan_result():
    assert scrub_payload_secrets(
        {"privkey": SECRET, "ssid": "tetap"}) == {
            "privkey": None, "ssid": "tetap"}
    assert _redact_result_value(
        {"nested": {"privkey": SECRET}}, "sync_onu_status") == {
            "nested": {"privkey": None}}


def test_privkey_elemen_xml_teredaksi():
    assert redact_secrets(f"<privkey>{SECRET}</privkey>") == \
        "<privkey><REDACTED></privkey>"


@pytest.mark.parametrize("name", ["monkey", "privilege", "keynote"])
def test_nama_sah_tidak_ikut_tersensor(name):
    assert not is_secret_key_name(name)
