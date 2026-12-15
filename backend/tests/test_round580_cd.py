"""Putaran 580 C/D: label pemilik di antara kata kunci dan nilai.

Sisa tercatat putaran 577: hanya label pemilik wifi/wlan yang
ditutup token awalan, label pemilik bebas lain di antara kata
kunci rahasia dan nilainya masih membuat kata pemiliknya yang
teredaksi dan nilai aslinya lolos utuh ("password pelanggan:
<nilai>" menjadi "password <REDACTED> <nilai>") ke
raw_command/raw_output, log aktivitas, dan pesan galat job.
Bentuk yang sama pada kata kunci berpemisah terbatas
(sandi/credential/otp) lolos utuh sama sekali karena pemisah
sesudah kata kuncinya tidak dikenal.

Label pemilik hanya dikonsumsi bila ditutup pemisah [:=] atau
kopula (pola pengisi value/string putaran 342), jadi prosa
"password pelanggan harus diganti" tidak kehilangan kata
sesudah label pemiliknya melebihi perilaku lama.
"""

from app.drivers.errors import redact_secrets

SECRET = "Rahasia580Xy"

OWNERS = ("pelanggan", "customer", "user", "admin", "onu",
          "pppoe", "acs", "modem", "router", "device", "olt",
          "account", "login", "baru", "lama")


def test_label_pemilik_satu_token_teredaksi():
    for owner in OWNERS:
        for text in (f"password {owner}: {SECRET}",
                     f"password {owner}={SECRET}",
                     f"password {owner} adalah {SECRET}",
                     f"kata sandi {owner}: {SECRET}",
                     f"secret {owner}: {SECRET}",
                     f"community {owner}: {SECRET}"):
            assert SECRET not in redact_secrets(text), text


def test_label_pemilik_dua_token_teredaksi():
    for text in (f"password wifi pelanggan: {SECRET}",
                 f"password pelanggan wifi: {SECRET}",
                 f"kata sandi pelanggan wifi: {SECRET}",
                 f"password user admin: {SECRET}"):
        assert SECRET not in redact_secrets(text), text


def test_label_pemilik_pola_key_psk_teredaksi():
    for text in (f"key pelanggan: {SECRET}",
                 f"psk pelanggan: {SECRET}"):
        assert SECRET not in redact_secrets(text), text


def test_label_pemilik_kata_kunci_berpemisah_terbatas():
    # sandi/credential/otp berpemisah terbatas (188 D3): label
    # pemilik ber-[-:=] sesudahnya adalah label nilai yang sama.
    for text in (f"sandi pelanggan: {SECRET}",
                 f"credential pelanggan: {SECRET}",
                 f"otp pelanggan: {SECRET}",
                 f"wifi_sandi pelanggan: {SECRET}"):
        assert SECRET not in redact_secrets(text), text


def test_prosa_label_pemilik_tidak_kehilangan_kata():
    # Pin: tanpa [:=]/kopula sesudah label pemilik, perilaku
    # lama dipertahankan (label pemilik teredaksi sebagai
    # nilai, kata sesudahnya utuh), bukan mengonsumsi prosa.
    assert redact_secrets(
        "password pelanggan harus diganti berkala"
    ) == "password <REDACTED> harus diganti berkala"
    assert redact_secrets("name Sandi Pratama") == \
        "name Sandi Pratama"
