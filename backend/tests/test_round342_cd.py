"""Putaran 342 lapis C/D: pasangan nama-nilai terstruktur
selain {path, value} pada sensor payload/result job, dan
label pengisi (secret key, bearer token, token value:)
pada redact_secrets.
"""
from app.drivers.errors import redact_secrets
from app.repositories.job_repo import _redact_result_value
from app.services.job_service import scrub_payload_secrets


# ---------------------------------------------------------------- C342-1

def test_c342_1_pasangan_nama_nilai_rahasia_disensor():
    # Pasangan {path, value} berpath rahasia sudah disensor
    # (289 D5/307 D4), tetapi bentuk pasangan yang sama dengan
    # kunci nama lain (name/parameter/field/label/key) lolos:
    # kunci "value" sendiri bukan rahasia dan nilai telanjangnya
    # tidak dikenali redact_secrets, jadi kredensial keluar ke
    # JobOut dan bertahan di result/payload tersimpan.
    for pair in (
            {"name": "password", "value": "S3CRET"},
            {"parameter": "Device.WiFi.KeyPassphrase",
             "value": "S3CRET"},
            {"field": "pppoe_password", "value": "S3CRET"},
            {"label": "Password", "value": "S3CRET"},
            {"key": "password", "value": "S3CRET"},
            {"path": "Device.WiFi.KeyPassphrase",
             "value": "S3CRET"},
            {"items": [{"name": "otp_code", "value": "123456"}]},
    ):
        scrubbed = scrub_payload_secrets(pair)
        assert "S3CRET" not in repr(scrubbed), pair
        assert "123456" not in repr(scrubbed), pair
        redacted = _redact_result_value(pair, None)
        assert "S3CRET" not in repr(redacted), pair
        assert "123456" not in repr(redacted), pair


def test_c342_1_pasangan_nama_biasa_tetap_utuh():
    # Nama bukan rahasia: nilai pasangan tetap terbaca operator.
    pair = {"name": "SSID", "value": "cafe"}
    assert scrub_payload_secrets(pair) == pair
    assert _redact_result_value(pair, None) == pair
    pair = {"parameter": "Device.WiFi.SSID", "value": "cafe"}
    assert scrub_payload_secrets(pair) == pair
    assert _redact_result_value(pair, None) == pair


# ---------------------------------------------------------------- D342-1

def test_d342_1_label_pengisi_tidak_bocor():
    # Label pengisi di antara kata kunci dan nilai sebelumnya
    # yang teredaksi, nilai aslinya lolos utuh: "secret key:"
    # meredaksi "key:" dan membocorkan nilainya, kelas yang
    # sama dengan token tipe putaran 272 D1.
    for text in (
            "secret key: S3CRET",
            "secret key S3CRET",
            "Bearer token S3CRET",
            "bearer token: S3CRET",
            "token value: S3CRET",
            "token value = S3CRET",
            "password value is S3CRET",
            "password string: S3CRET",
            "key string: S3CRET",
            "otp_code value: 123456",
            "user_pwd value is S3CRET",
            "session_id value: S3CRET",
            "psk value: S3CRET",
            "credentials value: S3CRET",
            "pwd value: S3CRET",
    ):
        out = redact_secrets(text)
        assert "S3CRET" not in out and "123456" not in out, text
        assert "<REDACTED>" in out, text


def test_d342_1_prosa_pengisi_tetap_terbaca():
    # "value" tanpa pemisah/kopula sesudahnya bukan label
    # pengisi: perilaku lama (value yang teredaksi) bertahan
    # dan kata berikutnya tidak ikut hilang.
    assert redact_secrets("password value must be changed") == \
        "password <REDACTED> must be changed"
    assert redact_secrets("duplicate key value violates") == \
        "duplicate key <REDACTED> violates"
    assert redact_secrets("credentials expired") == \
        "credentials expired"
