"""Putaran 654: normalisasi serial tidak boleh mengarang identitas.

str.upper() Python memetakan karakter non-ASCII menjadi huruf ASCII
(ß -> SS, ﬀ -> FF, ſ -> S, ı -> I), sehingga serial masukan
"ßHT12345678" (11 karakter, bukan serial GPON) berubah menjadi
"SSHT12345678" dan lolos gerbang is_valid_gpon_serial yang dipakai
jalur replace-sn/replace_onu sebelum job destruktif dibuat: entry
lama dihapus lalu serial BERBEDA dari yang diketik operator yang
diauthorize. Serial device selalu ASCII; kanonisasi hanya boleh
mengangkat a-z, karakter lain harus tetap apa adanya supaya gerbang
pola menolaknya dan perbandingan serial menjawab mismatch jujur.
"""

import pytest

from app.core.serial import (
    is_valid_gpon_serial,
    is_valid_serial,
    normalize_serial,
    serial_out,
    serial_verdict,
)

# Karakter yang upper()-nya menjadi huruf ASCII (ekspansi atau 1-ke-1).
NON_ASCII_UPPER_TO_ASCII = ["ß", "ﬀ", "ſ", "ı"]


@pytest.mark.parametrize("char", NON_ASCII_UPPER_TO_ASCII)
def test_non_ascii_serial_does_not_become_gpon_serial(char):
    raw = f"{char}HT12345678"
    assert not is_valid_gpon_serial(raw)
    assert not is_valid_gpon_serial(normalize_serial(raw))


@pytest.mark.parametrize("char", NON_ASCII_UPPER_TO_ASCII)
def test_normalize_serial_only_uppercases_ascii(char):
    assert normalize_serial(f"  {char}ht12345678 ") == f"{char}HT12345678"


def test_non_ascii_serial_not_valid_loose_and_not_rewritten_on_read():
    assert not is_valid_serial("ZTEß1234")
    # Jalur baca: identitas di luar domain tampil apa adanya,
    # bukan ditulis ulang menjadi serial lain.
    assert serial_out("ZTEß1234") == "ZTEß1234"


def test_serial_verdict_non_ascii_sample_is_mismatch_not_ok():
    assert serial_verdict("ßHT12345678", "SSHT12345678") == "mismatch"


def test_ascii_serial_still_canonicalizes():
    assert normalize_serial("  fhtt0123abcd ") == "FHTT0123ABCD"
    assert is_valid_gpon_serial("fhtt0123abcd")
    assert is_valid_serial("zteg1234")
    assert serial_out(" zteg1234 ") == "ZTEG1234"
    assert serial_verdict("fhtt0123abcd", "FHTT0123ABCD") == "ok"
