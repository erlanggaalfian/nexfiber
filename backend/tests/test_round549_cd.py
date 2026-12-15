"""Putaran 549 C/D: label pass-phrase Huawei lolos redaksi teks.

Sintaks WLAN Huawei menaruh label ``pass-phrase`` di antara
kata kunci psk dan nilai WiFi-nya (``security wpa2 psk
pass-phrase <nilai> aes``). Bentuk menempel ``passphrase``
sudah dikenal sebagai label pengisi sejak putaran 521 dan
bentuk ber-spasi ``pass phrase`` sebagai kata kunci majemuk
sejak putaran 418, tetapi bentuk berstripnya tidak: pola psk
mengonsumsi token ``pass-phrase`` itu sendiri sebagai nilai
sehingga kunci WiFi aslinya lolos utuh ke raw_command/
raw_output, log aktivitas, result job, dan JobOut. Berdiri
sendiri pun labelnya terpotong (``pass-phrase <nilai>``
menjadi ``pass <REDACTED>`` lewat kata kunci pass), walau
sensor terstruktur sudah mengakui nama kunci pass-phrase
sejak putaran 418.
"""

import pytest

from app.drivers.errors import redact_secrets
from app.services.job_service import scrub_payload_secrets

SECRET = "KunciWifi549"


@pytest.mark.parametrize("line", [
    f"security wpa2 psk pass-phrase {SECRET} aes",
    f"security wpa psk pass-phrase {SECRET} tkip",
    f"security wpa-wpa2 psk pass-phrase {SECRET} aes",
    f"security wpa2-psk pass-phrase {SECRET}",
    f"wpa-psk pass-phrase {SECRET}",
    f"psk pass-phrase {SECRET}",
    f"psk pass_phrase {SECRET}",
    f"password pass-phrase {SECRET}",
    f"security wpa2 psk pass-phrase \"{SECRET} frasa\" aes",
])
def test_pass_phrase_berstrip_nilai_teredaksi(line):
    out = redact_secrets(line)
    assert SECRET not in out, line
    assert "<REDACTED>" in out, line


def test_pass_phrase_label_dan_token_mode_tetap_tampil():
    # Hanya nilainya yang rahasia: mode keamanan, label
    # pass-phrase, dan token enkripsi sesudahnya dipertahankan
    # supaya baris teredaksi tetap bisa dibaca operator.
    assert redact_secrets(
        f"security wpa2 psk pass-phrase {SECRET} aes") == \
        "security wpa2 psk pass-phrase <REDACTED> aes"
    assert redact_secrets(f"pass-phrase {SECRET}") == \
        "pass-phrase <REDACTED>"
    # Pemisah titik dua dikanonikkan ke spasi seperti kata
    # kunci lain pada definisi bersama ini.
    assert redact_secrets(f"pass-phrase: {SECRET}") == \
        "pass-phrase <REDACTED>"


def test_pass_phrase_payload_job_dan_bentuk_lama():
    out = scrub_payload_secrets(
        {"raw_output": f"security wpa2 psk pass-phrase {SECRET} aes"})
    assert SECRET not in str(out)
    # Bentuk yang sudah tertutup tidak boleh mundur.
    assert redact_secrets(f"psk passphrase {SECRET}") == \
        "psk passphrase <REDACTED>"
    assert redact_secrets(
        "ssid auth wpa wifi_0/1 wpa2-psk encrypt aes key "
        f"{SECRET}") == \
        "ssid auth wpa wifi_0/1 wpa2-psk encrypt aes key <REDACTED>"


def test_pass_phrase_tanpa_nilai_dan_prosa_utuh():
    # Label sebagai nilai terakhir tetap teredaksi sebagai
    # nilai, dan teks tanpa nilai rahasia tidak berubah.
    assert redact_secrets("psk pass-phrase") == "psk <REDACTED>"
    assert redact_secrets("security wpa2 enterprise") == \
        "security wpa2 enterprise"
    assert redact_secrets("security profile policy is shown") == \
        "security profile policy is shown"
