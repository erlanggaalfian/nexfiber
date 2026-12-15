"""Tes putaran 366 (rotasi C job/worker + D integrasi perangkat).

D366-1: label menempel kata kunci rahasia panjang yang diakui
sensor terstruktur is_secret_key_name lolos redact_secrets utuh
ke raw_command/raw_output/log aktivitas/error_message:

- Kata kunci panjang selain password/passphrase/token tidak ada
  di pola menempel _SECRET_GLUED_RE, dan pola segmen
  _SECRET_SEGMENT_RE menuntut batas underscore/CamelCase:
  appsecret, sharedsecret, snmpcommunity, usercheckcode,
  userauthcode, wifipreshared, wifipsk bentuk teksnya lolos
  walau kunci terstrukturnya diakui rahasia (substring
  secret/community/checkcode/authcode/preshared/psk).
- Awalan huruf besar semua atau digit sebelum kata kunci
  menempel tidak dikenal batas pola menempel/segmen:
  WIFIPASSWORD, ACCESSTOKEN, SNMPCOMMUNITY, APPSECRET,
  WIFIpassword, level2password lolos utuh.
- Akhiran digit/segmen/id/hash sesudah kata kunci menempel
  atau segmen tidak dikenal (akhiran itu hanya ada di pola
  kata kunci polos sejak putaran 236): wifiPassword1,
  wifiPassword_hash, accessToken_id, wifi_key1, app_secret1,
  appSecret_hash lolos utuh.

Kata sah yang hanya memuat kata kunci sebagai awalan kata lain
tetap utuh: secretary, communitycenter, tokenizer,
passwordless, monkey, bypass, shopping.
"""
import pytest

from app.drivers.errors import is_secret_key_name, redact_secrets

VALUE = "hunter2rahasia"


@pytest.mark.parametrize("label", [
    # Kata kunci panjang menempel huruf kecil.
    "appsecret", "sharedsecret", "snmpcommunity",
    "usercheckcode", "userauthcode", "wifipreshared", "wifipsk",
    # Awalan huruf besar semua / digit / campuran.
    "WIFIPASSWORD", "USERPASSWORD", "ACCESSTOKEN",
    "REFRESHTOKEN", "SNMPCOMMUNITY", "APPSECRET",
    "WIFIPASSPHRASE", "WPAKEYPASSPHRASE", "USERCHECKCODE",
    "WIFIpassword", "level2password",
    # Akhiran digit/segmen/id/hash sesudah kata kunci menempel
    # atau segmen.
    "wifiPassword1", "wifiPassword_hash", "wifiPassword-hash",
    "accessToken1", "accessToken_id", "userPassword2",
    "wifiPassphrase1", "wifi_key1", "app_secret1",
    "snmp_community1", "wifiKey1", "appSecret_hash",
    "WIFIPASSWORD1", "ACCESSTOKEN1",
    # Akhiran digit kata kunci pendek: teks pin1/pass1 sudah
    # teredaksi pola utama, tetapi sensor terstruktur dan pola
    # teks key belum mengenalnya.
    "key1", "pin1", "pass1", "wifi_pin1",
])
@pytest.mark.parametrize("sep", [": ", " ", "="])
def test_d366_1_label_menempel_teredaksi(label, sep):
    assert is_secret_key_name(label) is True
    out = redact_secrets(f"{label}{sep}{VALUE}")
    assert VALUE not in out
    assert "<REDACTED>" in out


@pytest.mark.parametrize("text", [
    # Bentuk lama yang sudah tertutup, pin anti-regresi.
    f"wifiPassword: {VALUE}",
    f"ConnectionRequestPassword: {VALUE}",
    f"WPAKeyPassphrase: {VALUE}",
    f"wifi_key: {VALUE}",
    f"app_secret: {VALUE}",
    f"password1: {VALUE}",
    f"password_hash: {VALUE}",
])
def test_d366_1_bentuk_lama_tetap_teredaksi(text):
    out = redact_secrets(text)
    assert VALUE not in out
    assert "<REDACTED>" in out


@pytest.mark.parametrize("text", [
    "secretary: budi",
    "communitycenter: balai warga",
    "tokenizer: aktif",
    "passwordless: enabled",
    "monkey: pisang",
    "monkey1: pisang",
    "bypass: aktif",
    "shopping: selesai",
    "wifi_keyboard: aktif",
    "shopping1: selesai",
    "key default",
    "session timeout 300",
])
def test_d366_1_kata_sah_tetap_utuh(text):
    assert redact_secrets(text) == text
