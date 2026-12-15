"""Putaran 515 C/D: label pengisi menempel lolos redaksi teks.

Bentuk ber-spasi label pengisi sudah dikenal redaksi teks
("password value: <nilai>", "community string: <nilai>",
"pin number: <nilai>", "secret answer: <nilai>") dan sensor
terstruktur is_secret_key_name mengakui nama kuncinya lewat
substring kata kuncinya, tetapi bentuk menempelnya
("passwordValue=<nilai>", "communityString <nilai>",
"pinNumber: <nilai>") lolos utuh: _SECRET_SUFFIX hanya
mengenal segmen [-_]kata, digit, id, dan hash sesudah kata
kunci, jadi pemisah nilai tidak pernah cocok. Teks semacam
itu mengalir ke raw_command/raw_output, log aktivitas, dan
pesan galat job dari gema JSON/log perangkat atau ACS.
Pengisi "text" bahkan bentuk ber-spasinya lolos
("password text: <nilai>": kata "text" yang teredaksi).
"""

from app.drivers.errors import redact_secrets

SECRET = "Secret123"


def test_label_pengisi_menempel_camel_teredaksi():
    for label in (
            "passwordValue", "passwordText", "passwordCode",
            "passwordConfirmation", "tokenValue", "tokenString",
            "secretValue", "secretAnswer", "communityString",
            "communityName", "communityRead", "communityWrite",
            "pinNumber", "passphraseValue", "pskValue",
            "wifiKeyValue", "appSecretValue"):
        for text in (f"{label}={SECRET}", f"{label}: {SECRET}",
                     f"{label} {SECRET}"):
            assert SECRET not in redact_secrets(text), text


def test_label_pengisi_menempel_huruf_kecil_teredaksi():
    for label in ("passwordvalue", "passwordtext",
                  "communitystring", "tokenvalue", "secretvalue"):
        assert SECRET not in redact_secrets(f"{label}={SECRET}"), label


def test_label_pengisi_menempel_bentuk_json_teredaksi():
    assert SECRET not in redact_secrets(
        '{"passwordValue": "' + SECRET + '"}')
    assert SECRET not in redact_secrets(
        '{"communityString": "' + SECRET + '"}')


def test_label_pengisi_sesudah_akhiran_lama_teredaksi():
    for label in ("passwordHashValue", "password1Value",
                  "password_hash_value", "tokenIdValue"):
        assert SECRET not in redact_secrets(f"{label}={SECRET}"), label


def test_label_pengisi_keluarga_cred_session_cookie_teredaksi():
    for label in ("credentialValue", "otpValue", "pwdValue",
                  "sessionValue", "cookieValue"):
        assert SECRET not in redact_secrets(f"{label}={SECRET}"), label
        assert SECRET not in redact_secrets(f"{label}: {SECRET}"), label


def test_pengisi_text_ber_spasi_teredaksi():
    assert SECRET not in redact_secrets(f"password text: {SECRET}")
    assert SECRET not in redact_secrets(f"token text is {SECRET}")


def test_kata_sah_tanpa_label_pengisi_tetap_utuh():
    for text in ("passwordless login enabled",
                 "secretary general",
                 "tokenizer model",
                 "communitycenter hall",
                 "monkeyValue=abc",
                 "passwordChangedAt=2026-12-14",
                 "tokenType=Bearer",
                 "session timeout 30",
                 "credentials expired"):
        assert redact_secrets(text) == text, text
