"""Putaran 660: kode splitter bebas hanya huruf ASCII yang diangkat.

_canonical_splitter_code memakai str.upper() untuk kode bebas:
karakter non-ASCII terpetakan menjadi huruf ASCII (ß -> SS,
ﬀ -> FF, ſ -> S, ı -> I), sehingga kode manual "ß01" tersimpan
sebagai "SS01", identitas splitter lain yang tidak pernah
diketik operator dan bisa menabrak/menyatu dengan master
berkode SS01 sungguhan. Ekspansinya juga melewati kolom
String(50): kode 50 karakter "ß" lolos cek panjang sebelum
upper lalu menjadi 100 karakter dan meledak
StringDataRightTruncation 500 saat flush. Kanonisasi hanya
boleh mengangkat a-z; karakter lain tetap apa adanya, pola
normalize_serial putaran 654.
"""

import pytest

from app.services.master_data_service import (
    _canonical_splitter_code,
    _splitter_code_out,
)

NON_ASCII_UPPER_TO_ASCII = ["ß", "ﬀ", "ſ", "ı"]


@pytest.mark.parametrize("char", NON_ASCII_UPPER_TO_ASCII)
def test_kode_splitter_non_ascii_tidak_menjadi_kode_ascii(char):
    assert _canonical_splitter_code(f"{char}01") == f"{char}01"
    assert _canonical_splitter_code(f"{char}01") != \
        _canonical_splitter_code("SS01")


def test_kode_splitter_ekspansi_tidak_melewati_kolom():
    # 50 karakter sah menurut cek panjang: hasil kanonis wajib
    # tetap muat kolom String(50), bukan 100 karakter hasil
    # ekspansi upper().
    hasil = _canonical_splitter_code("ß" * 50)
    assert hasil == "ß" * 50
    assert len(hasil) <= 50


def test_kode_splitter_tersimpan_non_ascii_tampil_apa_adanya():
    # Jalur baca memakai definisi yang sama: kode warisan
    # non-ASCII tidak ditulis ulang menjadi kode lain.
    assert _splitter_code_out("ß01") == "ß01"


def test_kode_splitter_ascii_tetap_kanonis():
    assert _canonical_splitter_code(" wng-01b0101 ") == "WNG-01B0101"
    assert _canonical_splitter_code("odc-utara-2") == "ODC-UTARA-2"
    assert _canonical_splitter_code("") is None
    assert _canonical_splitter_code(None) is None
