"""Putaran 360 backend C/D: nama rahasia terstruktur yang diakui
is_secret_key_name tetapi bentuk teksnya lolos redact_secrets.

wepkey/preshared ada di _SECRET_KEY_PARTS (sensor payload/result
menyensor nilainya), dan securityname/security_name juga (317 C1),
tetapi pola teks redact_secrets tidak mengenalnya: bentuk huruf
kecil menempel ("wepkey: <nilai>", "preshared <nilai>") dan bentuk
berindeks TR-069 ("WEPKey1: <nilai>") lolos utuh ke raw_command/
raw_output/log aktivitas/error_message, padahal bentuk CamelCase
"WEPKey <nilai>" dan "params securityname <nilai>" sudah teredaksi.
preshared bahkan tidak punya substring pemicu gerbang redaksi
(355 E), jadi teksnya kembali sebelum pola mana pun dinilai.
"""

from app.drivers.errors import is_secret_key_name, redact_secrets


def test_wepkey_teks_teredaksi():
    for text in ("wepkey hunter2", "wepkey: hunter2",
                 "wepkey=hunter2", "wepkey1 hunter2",
                 "wepkey1: hunter2", "WEPKey1: hunter2",
                 "wepkey is hunter2"):
        out = redact_secrets(text)
        assert "hunter2" not in out, text
        assert "<REDACTED>" in out, text


def test_preshared_teks_teredaksi():
    for text in ("preshared hunter2", "preshared: hunter2",
                 "preshared=hunter2", "preshared-key hunter2"):
        out = redact_secrets(text)
        assert "hunter2" not in out, text
        assert "<REDACTED>" in out, text


def test_securityname_teks_teredaksi():
    for text in ("securityname: hunter2", "securityname=hunter2",
                 "security_name hunter2", "security-name hunter2",
                 "security name is hunter2"):
        out = redact_secrets(text)
        assert "hunter2" not in out, text
        assert "<REDACTED>" in out, text


def test_bentuk_lama_tetap_teredaksi_dan_prosa_utuh():
    # Bentuk yang sudah teredaksi sebelum putaran ini tidak berubah.
    assert redact_secrets("WEPKey x") == "WEPKey <REDACTED>"
    assert redact_secrets(
        "params securityname cipher RAHASIA") == \
        "params securityname cipher <REDACTED>"
    assert redact_secrets("presharedkey hunter2") == \
        "presharedkey <REDACTED>"
    # Kata sah berujung key tanpa batas tetap tidak tersensor.
    assert redact_secrets("monkey hunter2") == "monkey hunter2"
    # Penilaian terstruktur tidak berubah.
    assert is_secret_key_name("wepkey")
    assert is_secret_key_name("preshared")
    assert is_secret_key_name("security_name")
    assert not is_secret_key_name("monkey")
