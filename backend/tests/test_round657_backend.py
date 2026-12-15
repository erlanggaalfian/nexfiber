"""Putaran 657 backend: pemisah baris non-LF pada keluaran CLI.

cap_output menormalkan CR dan NEL menjadi LF, tetapi pemisah
baris lain yang diakui splitlines() Python (VT, FF, FS, GS,
RS) dibuang sebagai kontrol C0 sehingga dua baris perangkat
menyatu: "ok<VT>%Error 20202: x" menjadi "ok%Error ..." dan
deteksi galat berjangkar awal baris tidak lagi melihat
penolakan perangkat, job tulis bisa mengaku sukses. LS/PS
(U+2028/U+2029) diteruskan apa adanya: deteksi splitlines
melihatnya, tetapi parser berbasis split("\\n") dan regex
re.M (clean_output, histori) tidak, jadi baris yang sama
dinilai berbeda antarparser.

Perbaikan: semua pemisah baris itu menjadi LF di cap_output,
satu bentuk baris untuk semua parser, pasangan CR/NEL.
"""

import pytest

from app.drivers.errors import ZTE_ERROR_PATTERNS, is_error_output
from app.drivers.onu_report import clean_output
from app.drivers.transport.output import cap_output

SEPARATORS = ["\x0b", "\x0c", "\x1c", "\x1d", "\x1e",
              "\u0085", "\u2028", "\u2029"]


@pytest.mark.parametrize("sep", SEPARATORS)
def test_pemisah_baris_menjadi_lf_dan_galat_terdeteksi(sep):
    raw = f"ok{sep}%Error 20202: x"
    assert cap_output(raw) == "ok\n%Error 20202: x"
    assert is_error_output(cap_output(raw), ZTE_ERROR_PATTERNS)


@pytest.mark.parametrize("sep", SEPARATORS)
def test_pemisah_baris_konsisten_parser_split_lf(sep):
    # clean_output memisah hanya pada LF: sesudah normalisasi
    # transport, baris kedua berdiri sendiri di sana juga.
    assert clean_output(cap_output(f"ok{sep}baris kedua")) \
        == "ok\nbaris kedua"


def test_kontrol_bukan_pemisah_tetap_dibuang():
    # BEL/BS bukan pemisah baris: perilaku lama putaran 546
    # tidak berubah, dan teks biasa tidak disentuh.
    assert cap_output("\x07\x08%Error 20202: x") == "%Error 20202: x"
    assert cap_output("nama café\tkedua") == "nama café\tkedua"
