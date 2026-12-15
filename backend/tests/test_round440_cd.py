"""Putaran 440 D1: label majemuk terkuotasi bocor.

Bentuk JSON label satu kata ("password": "<nilai>") teredaksi
sejak putaran 149 D1 karena kutip penutup kata kunci sebelum
titik dua adalah pemisah sah (_SECRET_SEP). Label majemuk
ber-spasi di dalam kutip yang sama tidak: token kedua label
(key/token pengisi 342, token tipe hash/salt 272/436, pengisi
value/string 342, code/number 396, name 236) hanya dikonsumsi
awalan bila diikuti [:=] atau spasi polos, jadi kutip penutup
label ("secret key": "<nilai>") membuat token keduanya yang
teredaksi dan nilai aslinya lolos utuh ke raw_command/
raw_output, log aktivitas, dan pesan galat ACS. Bentuk tanpa
kutipnya ("secret key: <nilai>", "password hash: <nilai>")
sama-sama teredaksi, dan sensor terstruktur mengenal label
majemuk ini sebagai rahasia (is_secret_key_name).
"""

import pytest

from app.drivers.errors import redact_secrets

VALUE = "Val440Secret"


@pytest.mark.parametrize("text", [
    # Pengisi key/token (342) di dalam kutip label.
    f'"secret key": "{VALUE}"',
    f"'secret key': '{VALUE}'",
    f'"preshared key": "{VALUE}"',
    f'"key string": "{VALUE}"',
    # Token tipe hash/salt (272/436) di dalam kutip label.
    f'"password hash": "{VALUE}"',
    f'"password salt": "{VALUE}"',
    # Pengisi value/string (342) di dalam kutip label.
    f'"token value": "{VALUE}"',
    f'"community string": "{VALUE}"',
    # Pengisi code/number (396) di dalam kutip label.
    f'"secret code": "{VALUE}"',
    f'"pin number": "{VALUE}"',
    # Pengisi name (236) di dalam kutip label.
    f'"community name": "{VALUE}"',
    # JSON ter-escape, pasangan bentuk satu katanya (149 D1).
    f'\\"secret key\\": \\"{VALUE}\\"',
    # Pemisah sama-dengan sesudah kutip penutup label.
    f'"secret key" = "{VALUE}"',
])
def test_label_majemuk_terkuotasi_teredaksi(text):
    out = redact_secrets(text)
    assert VALUE not in out
    assert "<REDACTED>" in out


def test_label_majemuk_terkuotasi_tidak_memakan_field_berikutnya():
    out = redact_secrets(
        f'"secret key": "{VALUE}", "region": "id"')
    assert VALUE not in out
    assert '"region": "id"' in out


@pytest.mark.parametrize("text", [
    # Kontrol bentuk tanpa kutip yang sudah teredaksi.
    f"secret key: {VALUE}",
    f"password hash: {VALUE}",
    f"community string: {VALUE}",
    # Kontrol label satu kata terkuotasi (149 D1).
    f'"password": "{VALUE}"',
])
def test_bentuk_lama_tetap_teredaksi(text):
    assert VALUE not in redact_secrets(text)
