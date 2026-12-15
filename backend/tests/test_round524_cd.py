"""Putaran 524 C/D: dua kata kunci rahasia berurutan.

Label nilai kedua yang berupa kata kunci rahasia polos
("secret password <nilai>", "token password <nilai>",
"community secret <nilai>") sebelumnya dikonsumsi pola
pertama sebagai nilainya, sehingga nilai aslinya lolos utuh
ke raw_command/raw_output/log aktivitas/result job. Awalan
_SECRET_PREFIX_ONE hanya mengenal label key/token/passphrase,
label majemuk ber-[-_], dan pengulangan kata kunci yang sama
persis (putaran 281/342/521), bukan kata kunci rahasia lain.
Pola credential/session/otp berpemisah [:=] kelas yang sama:
"otp: password <nilai>" meredaksi kata "password" dan
membocorkan nilainya.
"""

import pytest

from app.drivers.errors import redact_secrets

VALUE = "S3cr3tValue524"


@pytest.mark.parametrize("text", [
    f"secret password {VALUE}",
    f"password secret {VALUE}",
    f"token password {VALUE}",
    f"community password {VALUE}",
    f"community secret {VALUE}",
    f"secret community {VALUE}",
    f"pin password {VALUE}",
    f"secret pin {VALUE}",
    f"psk password {VALUE}",
    f"psk secret {VALUE}",
    f"passphrase secret {VALUE}",
    f"password credential {VALUE}",
    f"authorization password {VALUE}",
    f"checkcode password {VALUE}",
    f"enable secret password {VALUE}",
    f"secret password: {VALUE}",
    f"secret: password {VALUE}",
    f"secret password cipher {VALUE}",
    f"password secret 5 {VALUE}",
    f"secret secret password {VALUE}",
    f"token secret password {VALUE}",
    f"otp: password {VALUE}",
    f"pwd: secret {VALUE}",
    f"credential: secret {VALUE}",
    f"credentials: password {VALUE}",
    f"session: password {VALUE}",
    f"otp_code: password {VALUE}",
    f"secret password 'frasa {VALUE}'",
])
def test_second_secret_keyword_label_does_not_leak_value(text):
    out = redact_secrets(text)
    assert VALUE not in out
    assert "<REDACTED>" in out


def test_keyword_as_final_value_still_redacted():
    # Kata kunci kedua di akhir baris adalah nilainya sendiri
    # (fixture running-config "password secret"): awalan label
    # wajib diikuti nilai sesudahnya, jadi pola mundur
    # memperlakukannya sebagai nilai seperti pengulangan
    # kata kunci sama putaran 281.
    assert redact_secrets("pppoe 1 user alice password secret") == \
        "pppoe 1 user alice password <REDACTED>"
    assert redact_secrets("secret password") == "secret <REDACTED>"


def test_prose_without_second_keyword_unchanged():
    assert redact_secrets("password value must be changed") == \
        "password <REDACTED> must be changed"
    assert redact_secrets("credentials expired yesterday") == \
        "credentials expired yesterday"
    assert redact_secrets("session timeout is 30") == \
        "session timeout is 30"
