"""Putaran 555 (C/D): label nilai sesudah token algoritme/mode.

Pola beralgoritme di redact_secrets berjalan sebelum pola kata
kunci generik dan mengonsumsi token pertama sesudah
mode/algoritmenya sebagai nilai. Bila token itu label nilai
(password/key/passphrase/...), labelnya yang teredaksi dan
nilai rahasia aslinya lolos utuh ke raw_command/raw_output,
log aktivitas, result job, dan JobOut:

- `bfd authentication-mode simple password <nilai>` (Huawei)
- `authentication-mode md5 1 password <nilai>`,
  `authentication-mode simple plain password <nilai>`
- `privacy-mode aes256 cipher password <nilai>` (SNMPv3 Huawei)
- `snmp-server user ... auth sha password <nilai> priv aes
  password <nilai>`, `auth sha key <nilai>`
- `authentication-key 1 md5 password <nilai>`,
  `key-string 7 password <nilai>`
- `params securityname password <nilai>`

Label sebagai token terakhir tetap teredaksi sebagai nilai
(backtrack), dan mode tanpa nilai rahasia tetap utuh.
"""
import pytest

from app.drivers.errors import redact_secrets

SECRET = "S3cretValue555"


@pytest.mark.parametrize("line", [
    f"bfd authentication-mode simple password {SECRET}",
    f"authentication-mode simple password {SECRET}",
    f"authentication-mode simple plain password {SECRET}",
    f"authentication-mode simple cipher password {SECRET}",
    f"authentication-mode md5 password {SECRET}",
    f"authentication-mode md5 1 password {SECRET}",
    f"authentication-mode md5 usual cipher password {SECRET}",
    f"authentication-mode sha256 key {SECRET}",
    f"authentication-mode simple passphrase {SECRET}",
    f"authentication-mode simple pass-phrase {SECRET}",
    f"authentication-mode simple secret {SECRET}",
    f"authentication-mode simple password: {SECRET}",
    f'authentication-mode simple password "frasa {SECRET}"',
    f"privacy-mode aes256 cipher password {SECRET}",
    f"privacy-mode aes128 key {SECRET}",
    f"snmp-server user bob grp v3 auth sha password {SECRET} "
    f"priv aes password {SECRET}",
    f"auth sha key {SECRET}",
    f"priv aes128 key {SECRET}",
    f"authentication-key 1 md5 password {SECRET}",
    f"authentication-key password {SECRET}",
    f"key-string 7 password {SECRET}",
    f"key-string password {SECRET}",
    f"params securityname password {SECRET}",
    f"securityname cipher password {SECRET}",
    # Bentuk lama tanpa label tidak boleh mundur.
    f"authentication-mode simple cipher {SECRET}",
    f"authentication-mode md5 1 cipher {SECRET}",
    f"privacy-mode aes256 cipher {SECRET}",
    f"auth sha {SECRET}",
    f"key-string 7 {SECRET}",
])
def test_label_nilai_sesudah_algoritme_teredaksi(line):
    out = redact_secrets(line)
    assert SECRET not in out
    assert "<REDACTED>" in out


def test_label_dan_mode_tetap_tampil():
    # Hanya nilainya yang rahasia: mode, label, dan token
    # plain/cipher dipertahankan supaya baris teredaksi tetap
    # bisa dibaca operator.
    assert redact_secrets(
        f"bfd authentication-mode simple password {SECRET}") == \
        "bfd authentication-mode simple password <REDACTED>"
    assert redact_secrets(
        f"privacy-mode aes256 cipher password {SECRET}") == \
        "privacy-mode aes256 cipher password <REDACTED>"
    # key-string diringkas pola key generik sesudahnya, sama
    # seperti bentuk tanpa label yang sudah lama berlaku.
    assert redact_secrets(
        f"key-string 7 password {SECRET}") == "key <REDACTED>"


@pytest.mark.parametrize("line", [
    "authentication-mode radius",
    "authentication-mode aaa",
    "authentication-mode password",
    "authentication-mode keychain MYCHAIN",
    "authentication-mode none",
])
def test_mode_tanpa_nilai_rahasia_utuh(line):
    assert redact_secrets(line) == line


@pytest.mark.parametrize("line", [
    "authentication-mode simple password",
    "privacy-mode aes256 cipher password",
    "auth sha password",
    "key-string 7 password",
])
def test_label_sebagai_token_terakhir_tetap_teredaksi(line):
    # Tanpa nilai sesudahnya label itu sendiri adalah slot
    # nilai terakhir: pola mundur meredaksinya, bukan
    # membiarkannya tampil.
    assert redact_secrets(line).endswith("<REDACTED>")
    assert "password" not in redact_secrets(line).rsplit(" ", 1)[-1]
