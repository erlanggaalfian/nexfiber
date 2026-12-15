"""Putaran 542 (C/D): redaksi authentication-mode bentuk routing.

Pola lama hanya mengenal `authentication-mode md5/sha [cipher]
<nilai>` (ntp-service dan snmp-agent usm-user Huawei). Bentuk
routing Huawei yang sama-sama membawa nilai rahasia lolos utuh
atau hanya token tengahnya yang teredaksi:

- `authentication-mode simple [plain|cipher] <nilai>` (OSPF,
  IS-IS, RIP) tidak memuat kata kunci rahasia apa pun.
- `authentication-mode md5 <key-id> [plain|cipher] <nilai>` dan
  `hmac-md5 <key-id> ...` (OSPF) meredaksi key-id-nya dan
  membocorkan nilai sesudah plain/cipher.
- `authentication-mode md5 usual|rfc2082 [plain|cipher]
  <nilai>` (RIP) kelas yang sama.

Teks konfigurasi perangkat mengalir ke raw_command/raw_output,
log aktivitas, result job, dan JobOut lewat redact_secrets,
jadi nilai itu tampil ke operator yang tidak berhak melihat
kredensial. Mode tanpa nilai rahasia (radius, aaa, password,
keychain <nama>) bukan rahasia dan tidak boleh ikut tersensor.
"""
import pytest

from app.drivers.errors import redact_secrets

SECRET = "S3cretValue542"


@pytest.mark.parametrize("line", [
    f"authentication-mode simple cipher {SECRET}",
    f"authentication-mode simple plain {SECRET}",
    f"authentication-mode simple {SECRET}",
    f"ospf authentication-mode md5 1 cipher {SECRET}",
    f"ospf authentication-mode md5 1 plain {SECRET}",
    f"ospf authentication-mode md5 1 {SECRET}",
    f"authentication-mode hmac-md5 1 cipher {SECRET}",
    f"authentication-mode hmac-sha256 1 cipher {SECRET}",
    f"rip authentication-mode md5 usual cipher {SECRET}",
    f"rip authentication-mode md5 usual plain {SECRET}",
    f"rip authentication-mode md5 rfc2082 cipher {SECRET}",
    f"isis authentication-mode simple cipher {SECRET}",
    # Bentuk lama yang sudah tertutup tidak boleh mundur.
    f"ntp-service authentication-keyid 5 authentication-mode md5 {SECRET}",
    f"snmp-agent usm-user v3 bob grp authentication-mode sha cipher "
    f"{SECRET} privacy-mode aes256 cipher privpass1",
])
def test_authentication_mode_nilai_rahasia_teredaksi(line):
    out = redact_secrets(line)
    assert SECRET not in out
    assert "<REDACTED>" in out


def test_authentication_mode_token_mode_dan_key_id_tetap_tampil():
    # Hanya nilainya yang rahasia: mode, key-id, dan token
    # plain/cipher dipertahankan supaya baris teredaksi tetap
    # bisa dibaca operator.
    assert redact_secrets(
        f"authentication-mode md5 1 cipher {SECRET}") == \
        "authentication-mode md5 1 cipher <REDACTED>"
    assert redact_secrets(
        f"authentication-mode simple plain {SECRET}") == \
        "authentication-mode simple plain <REDACTED>"
    assert redact_secrets(
        f"authentication-mode md5 usual cipher {SECRET}") == \
        "authentication-mode md5 usual cipher <REDACTED>"


@pytest.mark.parametrize("line", [
    "authentication-mode radius",
    "authentication-mode aaa",
    "authentication-mode password",
    "authentication-mode keychain MYCHAIN",
    "authentication-mode none",
])
def test_authentication_mode_tanpa_nilai_rahasia_utuh(line):
    assert redact_secrets(line) == line
