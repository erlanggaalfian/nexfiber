"""Putaran 521 C/D: token tipe/enkoding nilai lolos redaksi teks.

Token tipe nilai perangkat di antara kata kunci dan nilainya
sudah dikonsumsi awalan redaksi sejak putaran 272 D1
("password cipher/simple/irreversible-cipher <nilai>",
"secret 5 <hash>"), tetapi token tipe/enkoding lain yang
sama lazimnya pada konfigurasi perangkat belum ada di
daftar itu: ascii/hex (Cisco "wpa-psk ascii 0 <kunci>",
Huawei "pre-shared-key ascii cipher <kunci>"),
plaintext/cleartext/clear-text/plain-text/unencrypted, dan
base64. Bentuk itu sebelumnya meredaksi token tipenya dan
membocorkan nilai aslinya utuh ke raw_command/raw_output,
log aktivitas, result job, dan JobOut. Label "passphrase"
di antara kata kunci dan nilai ("psk passphrase <nilai>")
kelas yang sama dengan label key/token yang sudah dikenal.
Nilai yang persis token tipenya di akhir baris tetap
teredaksi sebagai nilai, bukan dikonsumsi sebagai awalan.
"""

from app.drivers.errors import redact_secrets
from app.services.job_service import scrub_payload_secrets

SECRET = "S3cr3tValue99"


def test_token_tipe_ascii_hex_teredaksi_nilai_aslinya():
    for text in (
            f"wpa-psk ascii 0 {SECRET}",
            f"wpa-psk hex 0 {SECRET}",
            f"pre-shared-key ascii cipher {SECRET}",
            f"pre-shared-key hex cipher {SECRET}",
            f"presharedkey ascii {SECRET}",
            f"psk ascii {SECRET}",
            f"psk hex {SECRET}",
            f"key ascii {SECRET}",
            f"community hex {SECRET}",
    ):
        out = redact_secrets(text)
        assert SECRET not in out, text


def test_token_enkoding_teredaksi_nilai_aslinya():
    for label in ("plaintext", "cleartext", "clear-text",
                  "plain-text", "unencrypted", "base64"):
        for keyword in ("password", "secret", "key", "token"):
            text = f"{keyword} {label} {SECRET}"
            out = redact_secrets(text)
            assert SECRET not in out, text


def test_label_passphrase_di_antara_kata_kunci():
    for text in (f"psk passphrase {SECRET}",
                 f"password passphrase {SECRET}"):
        out = redact_secrets(text)
        assert SECRET not in out, text


def test_bentuk_berpemisah_dan_payload_job():
    for text in (f"psk=ascii {SECRET}", f"password: plaintext {SECRET}"):
        assert SECRET not in redact_secrets(text), text
    out = scrub_payload_secrets(
        {"raw_output": f"wpa-psk ascii 0 {SECRET}"})
    assert SECRET not in str(out)


def test_nilai_persis_token_tipe_tetap_teredaksi():
    # Token tipe sebagai nilai terakhir (tanpa nilai sesudahnya)
    # adalah slot rahasia sungguhan: tetap teredaksi, dan teks
    # tanpa kata kunci rahasia tidak berubah.
    assert redact_secrets("password ascii") == "password <REDACTED>"
    assert redact_secrets("psk hex") == "psk <REDACTED>"
    assert redact_secrets("ascii table is shown") == \
        "ascii table is shown"
    assert redact_secrets("authentication failed for user admin") == \
        "authentication failed for user admin"
