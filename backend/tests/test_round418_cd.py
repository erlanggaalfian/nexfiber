"""Putaran 418 D1: label majemuk pass phrase/pass code bocor.

Sensor rahasia mengenal passphrase/passcode menempel dan
"pass code" ber-spasi (putaran 396), tetapi bentuk pemisah
lainnya tidak: teks "pass phrase <nilai>" hanya meredaksi kata
"phrase" lewat kata kunci pass dan membocorkan nilainya, dan
nama kunci terstruktur "pass_phrase"/"pass-phrase"/
"pass phrase"/"pass_code"/"pass-code" tidak dinilai rahasia
sehingga payload/result job berkunci itu lolos sensor jalur
baca dan redaksi result jalur tulis.
"""

import pytest

from app.drivers.errors import is_secret_key_name, redact_secrets
from app.services.job_service import _scrub_value

VALUE = "Val418Secret"


@pytest.mark.parametrize("name", [
    "pass phrase", "pass  phrase", "pass\tphrase",
    "pass_phrase", "pass-phrase", "wifi_pass_phrase",
    "key_pass_phrase", "pass_code", "pass-code",
])
def test_d418_1_nama_kunci_pass_phrase_code_rahasia(name):
    assert is_secret_key_name(name) is True


@pytest.mark.parametrize("text", [
    f"pass phrase {VALUE}",
    f"pass  phrase {VALUE}",
    f"pass\tphrase {VALUE}",
    f"pass phrase: {VALUE}",
    f"pass phrase is {VALUE}",
    f"wifi pass phrase {VALUE}",
    f"key pass phrase {VALUE}",
    f"pass phrase1 {VALUE}",
])
def test_d418_1_teks_pass_phrase_teredaksi(text):
    assert VALUE not in redact_secrets(text)


def test_d418_1_scrub_payload_pass_phrase_code():
    assert _scrub_value({"pass_phrase": VALUE}) == {
        "pass_phrase": None}
    assert _scrub_value({"pass-code": VALUE}) == {"pass-code": None}
    assert _scrub_value(
        {"name": "pass_phrase", "value": VALUE}) == {
        "name": "pass_phrase", "value": None}


@pytest.mark.parametrize("name", [
    "phrase", "passage", "compass", "bypass", "monkey",
])
def test_d418_1_nama_sah_bukan_rahasia(name):
    assert is_secret_key_name(name) is False


@pytest.mark.parametrize("text", [
    "phrase of the day",
    "compass heading north",
])
def test_d418_1_teks_sah_tidak_ikut_tersensor(text):
    assert redact_secrets(text) == text
