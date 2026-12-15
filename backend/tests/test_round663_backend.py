"""Putaran 663 backend: serial teks SNMP non-ASCII.

_decode_onu_serial jalur teks memakai str.upper() sendiri, yang
memetakan karakter non-ASCII menjadi huruf ASCII (ß -> SS,
ﬀ -> FF, ſ -> S, ı -> I). Serial bacaan agen rusak berubah
menjadi serial GPON lain yang sah lalu dipakai sinkron sebagai
bukti identitas posisi ONU, pola yang sama dengan putaran 654
(normalize_serial) dan 662 (builder authorize/replace) yang
belum sampai ke parser ini. Bentuk tidak terbaca wajib None.
"""

import pytest

from app.drivers.zte_c320 import _decode_onu_serial


@pytest.mark.parametrize("text", [
    "ßHT12345678",   # ß -> SS
    "ﬀHT12345678",   # ﬀ -> FF
    "ſHTT12345678",  # ſ -> S
    "ıHTT12345678",  # ı -> I
    " ßHT12345678 ",  # spasi tepi tidak menyelamatkan pemetaan
])
def test_serial_teks_non_ascii_tidak_berubah_jadi_serial_lain(text):
    assert _decode_onu_serial(text) is None


@pytest.mark.parametrize("text,expected", [
    ("FHTTC19C447C", "FHTTC19C447C"),
    ("fhttc19c447c", "FHTTC19C447C"),
    (" fhttc19c447c ", "FHTTC19C447C"),
])
def test_serial_teks_ascii_tetap_dikanonikkan(text, expected):
    assert _decode_onu_serial(text) == expected
