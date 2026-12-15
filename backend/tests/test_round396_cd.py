"""Putaran 396 D1: label kredensial majemuk ber-spasi bocor.

Bentuk menempel/berstrip checkcode/check-code, authcode/auth-code,
pincode/pin-code, dan passcode sudah kata kunci rahasia, tetapi
bentuk ber-spasinya ("check code <nilai>", "auth code: <nilai>",
"PIN code <nilai>", "pass code <nilai>") lolos utuh atau hanya
meredaksi kata "code" dan membocorkan nilainya. Label pengisi
code/number sesudah kata kunci lain ("password code: <nilai>",
"pin number is <nilai>") kelas yang sama dengan pengisi
value/string putaran 342. Nama kunci terstruktur ber-spasi
("check code", "api key") juga belum diakui sensor.
"""

import pytest

from app.drivers.errors import is_secret_key_name, redact_secrets
from app.services.housekeeping_service import SECRET_HINTS

VALUE = "Val396Secret"


@pytest.mark.parametrize("text", [
    f"check code {VALUE}",
    f"check code: {VALUE}",
    f"check  code {VALUE}",
    f"check\tcode {VALUE}",
    f"auth code {VALUE}",
    f"auth code: {VALUE}",
    f"PIN code {VALUE}",
    f"pin code: {VALUE}",
    f"PIN code is {VALUE}",
    f"pass code {VALUE}",
    f"password code: {VALUE}",
    f"password code is {VALUE}",
    f"secret code: {VALUE}",
    f"token code = {VALUE}",
    f"pin number: {VALUE}",
    f"pin number is {VALUE}",
    f"password number: {VALUE}",
])
def test_d396_1_label_majemuk_ber_spasi_teredaksi(text):
    assert VALUE not in redact_secrets(text)


@pytest.mark.parametrize("name", [
    "check code", "auth code", "pin code", "pass code",
    "api key", "private key", "wep key",
])
def test_d396_1_nama_kunci_ber_spasi_rahasia(name):
    assert is_secret_key_name(name) is True


def test_d396_1_petunjuk_scrub_menutupi_check_code():
    assert any(hint in "check code" for hint in SECRET_HINTS)


@pytest.mark.parametrize("text,expected", [
    ("error code 20202: invalid input",
     "error code 20202: invalid input"),
    ("code 9007 fault", "code 9007 fault"),
    # Pengisi value tanpa [:=]/kopula: kata sesudahnya tetap
    # terbaca (pin putaran 342), hanya "value" yang teredaksi.
    ("password value must be changed",
     "password <REDACTED> must be changed"),
    ("duplicate key value violates unique constraint",
     "duplicate key <REDACTED> violates unique constraint"),
    ("monkey see monkey do", "monkey see monkey do"),
    ("session timeout 300", "session timeout 300"),
])
def test_d396_1_teks_sah_tidak_ikut_tersensor(text, expected):
    assert redact_secrets(text) == expected


@pytest.mark.parametrize("name", ["monkey", "shopping", "hotspot"])
def test_d396_1_nama_sah_bukan_rahasia(name):
    assert is_secret_key_name(name) is False
