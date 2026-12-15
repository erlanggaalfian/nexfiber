"""Putaran 402 D1: label rahasia bentuk teks lolos sensor terstruktur.

Pola teks redact_secrets sudah mengenal "security name <community>"
(bentuk ber-spasi securityname Huawei, putaran 360) dan
"key-string 7 <nilai>" (putaran 124), tetapi sensor nama kunci
terstruktur is_secret_key_name hanya mengenal securityname/
security-name/security_name dan tidak mengenal key-string sama
sekali. Payload/result job berkunci "security name" atau
"key-string" karena itu lolos sensor jalur baca redact_job dan
redaksi result jalur tulis, dan teks "security name <nilai>" tidak
memuat satu pun SECRET_HINTS sehingga scrub permanen housekeeping
tidak pernah memilih barisnya: community bertahan polos di DB
sampai purge. Varian spasi berulang/tab label majemuk ber-spasi
("check  code", "security\tname") kelas yang sama: pola teksnya
memakai \\s+ tetapi penilaian terstruktur hanya cocok satu spasi
persis.
"""

import pytest

from app.drivers.errors import is_secret_key_name, redact_secrets
from app.services.housekeeping_service import SECRET_HINTS
from app.services.job_service import _scrub_value

VALUE = "Val402Secret"


@pytest.mark.parametrize("name", [
    "security name", "security  name", "security\tname",
    "check  code", "check\tcode", "auth\tcode", "pin  code",
    "key-string", "key_string", "keystring", "keyString",
    "key string",
])
def test_d402_1_nama_kunci_label_teks_rahasia(name):
    assert is_secret_key_name(name) is True


@pytest.mark.parametrize("text", [
    f"security name {VALUE}",
    f"security  name {VALUE}",
    f"security\tname {VALUE}",
    f"security name is {VALUE}",
    f"key string 7 {VALUE}",
    f"key-string 7 {VALUE}",
])
def test_d402_1_teks_label_teredaksi(text):
    assert VALUE not in redact_secrets(text)


def test_d402_1_scrub_payload_dan_petunjuk_housekeeping():
    assert _scrub_value({"security name": VALUE}) == {
        "security name": None}
    assert _scrub_value({"key-string": VALUE}) == {"key-string": None}
    assert _scrub_value(
        {"name": "security name", "value": VALUE}) == {
        "name": "security name", "value": None}
    # Saringan scrub permanen wajib memilih baris yang satu-satunya
    # penanda rahasianya bentuk ber-spasi ini.
    for text in (f"security name {VALUE}",
                 f'{{"security name": "{VALUE}"}}'):
        assert any(hint in text.lower() for hint in SECRET_HINTS), text


@pytest.mark.parametrize("name", [
    "security", "security level", "monkey", "keynote", "shopping",
])
def test_d402_1_nama_sah_bukan_rahasia(name):
    assert is_secret_key_name(name) is False


@pytest.mark.parametrize("text", [
    "security level high",
    "monkey see monkey do",
])
def test_d402_1_teks_sah_tidak_ikut_tersensor(text):
    assert redact_secrets(text) == text
