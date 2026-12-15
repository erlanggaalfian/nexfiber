"""Putaran 577 C/D: label kata sandi Indonesia lolos redaksi.

Redaksi teks mengenal kopula Indonesia ("password adalah
<nilai>", putaran 330) dan seluruh label Inggris, tetapi label
Indonesia "kata sandi" dan bentuknya (katasandi, kata-sandi,
kata_sandi, KataSandi, sandi berpemisah [:=], wifi_sandi,
sandi_wifi) tidak dikenal pola mana pun: nilai sesudahnya lolos
utuh ke raw_command/raw_output, log aktivitas, dan pesan galat
job dari deskripsi/echo perangkat berbahasa Indonesia, dan
sensor terstruktur is_secret_key_name melewatkan kunci
payload/result yang sama. Gerbang pemicu _REDACT_TRIGGERS dan
petunjuk scrub housekeeping SECRET_HINTS juga tidak memuat
"sandi", jadi baris lama bentuk itu tidak pernah terpilih
scrub permanen.

"Sandi" polos ber-spasi adalah nama orang Indonesia yang lazim
("name Sandi Pratama" pada description perangkat), jadi bentuk
polosnya hanya berpemisah [:=], kopula, atau digit seperti
pwd/otp (188 D3); bentuk majemuk kata sandi bukan nama orang
dan pemisah spasi sah seperti label majemuk lain.
"""

from app.drivers.errors import is_secret_key_name, redact_secrets
from app.services.housekeeping_service import SECRET_HINTS

SECRET = "Rahasia577Xy"


def test_kata_sandi_majemuk_teredaksi():
    for label in ("kata sandi", "kata  sandi", "kata-sandi",
                  "kata_sandi", "katasandi", "KataSandi",
                  "KATA SANDI"):
        for text in (f"{label}: {SECRET}", f"{label}={SECRET}",
                     f"{label} {SECRET}",
                     f"{label} adalah {SECRET}",
                     f'{{"{label}": "{SECRET}"}}'):
            assert SECRET not in redact_secrets(text), text


def test_kata_sandi_wifi_teredaksi():
    # Label pemilik wifi/wlan di antara kata kunci dan nilai:
    # tanpa token awalan itu kata "wifi" yang teredaksi dan
    # nilai aslinya lolos (kelas yang sama untuk password).
    for text in (f"kata sandi wifi: {SECRET}",
                 f"kata sandi wifi {SECRET}",
                 f"password wifi: {SECRET}"):
        assert SECRET not in redact_secrets(text), text


def test_sandi_polos_berpemisah_teredaksi():
    for text in (f"sandi: {SECRET}", f"sandi={SECRET}",
                 f"sandi adalah {SECRET}",
                 f"wifi_sandi: {SECRET}", f"wifi_sandi {SECRET}",
                 f"sandi_wifi: {SECRET}", f"sandi_wifi {SECRET}",
                 f"wifiSandi: {SECRET}"):
        assert SECRET not in redact_secrets(text), text


def test_kata_sandi_elemen_xml_teredaksi():
    for text in (f"<kataSandi>{SECRET}</kataSandi>",
                 f"<sandi>{SECRET}</sandi>",
                 f"<kata-sandi>{SECRET}</kata-sandi>"):
        assert SECRET not in redact_secrets(text), text


def test_sensor_terstruktur_kata_sandi():
    for key in ("sandi", "kata_sandi", "kata-sandi", "kata sandi",
                "katasandi", "kataSandi", "wifi_sandi",
                "sandi_wifi", "wifiSandi"):
        assert is_secret_key_name(key), key


def test_petunjuk_scrub_memuat_sandi():
    assert any(hint in "kata sandi" for hint in SECRET_HINTS)


def test_nama_orang_sandi_tidak_tersensor():
    # Pin: "Sandi" nama pelanggan pada description perangkat
    # bukan label rahasia; kata sah berawalan sandi juga utuh.
    for text in ("name Sandi Pratama",
                 "description Sandi Pratama rumah",
                 "sandika pelanggan",
                 "sandiaga uno"):
        assert redact_secrets(text) == text, text
    for key in ("sandika", "name", "ssid"):
        assert not is_secret_key_name(key), key
