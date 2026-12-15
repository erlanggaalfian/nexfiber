"""Putaran 573 C/D: kontrol C1 dan karakter format tak terlihat
pada keluaran CLI lolos normalisasi transport.

cap_output membuang urutan ANSI (ESC) dan kontrol C0/DEL sejak
putaran 546, tetapi padanan C1-nya (CSI U+009B, OSC U+009D,
DCS/SOS/PM/APC, NEL U+0085, ST U+009C) dan karakter format
Unicode kategori Cf (BOM, ZWSP, word joiner, kontrol bidi,
tag tak terlihat) diteruskan apa adanya. Baris galat yang
diawali karakter itu ("<BOM>%Error 20202: ...",
"<CSI>31m%Error ...") tidak dikenali is_error_output sebagai
penolakan perangkat sehingga job tulis bisa mengaku sukses,
frasa galat yang dibelah ZWSP ("Unknown<ZWSP> command") lolos,
dan prompt konfirmasi/config yang ditutup ZWSP tidak dikenali
driver. Lebih buruk, urutan OSC/DCS bentuk ESC yang ditutup
ST (U+009C) tidak dikenali regex ANSI: alternatif tak
tertutupnya menghapus seluruh sisa keluaran termasuk baris
galat sesudahnya. Kontrol bidi yang tersimpan di raw_output
juga bisa mengacak urutan tampil teks di UI.

Perbaikan: cap_output membuang urutan C1 seperti bentuk
ESC-nya, NEL menjadi baris baru (pasangan CR), sisa kontrol
C1 dibuang seperti C0, karakter format Cf dibuang, dan regex
ANSI mengakui ST sebagai penutup urutan string.
"""

from app.drivers.errors import (
    ZTE_ERROR_PATTERNS,
    has_config_prompt,
    has_confirmation_prompt,
    is_error_output,
)
from app.drivers.transport.output import cap_output


def test_karakter_format_awal_baris_galat_dibuang():
    for prefix in ("\ufeff", "\u200b", "\u2060", "\u202e",
                   "\u00ad", "\u061c", "\U000e0041"):
        raw = f"{prefix}%Error 20202: x"
        assert cap_output(raw) == "%Error 20202: x", repr(prefix)
        assert is_error_output(cap_output(raw), ZTE_ERROR_PATTERNS)


def test_frasa_galat_dibelah_zwsp_terdeteksi():
    assert cap_output("Unknown\u200b command") == "Unknown command"
    assert is_error_output(
        cap_output("Unknown\u200b command"), ZTE_ERROR_PATTERNS)


def test_prompt_ditutup_zwsp_terdeteksi():
    assert has_confirmation_prompt(
        cap_output("Are you sure? (y/n)\u200b"))
    assert has_config_prompt(cap_output("OLT(config)#\u200b"))


def test_urutan_c1_dibuang_seperti_bentuk_esc():
    assert cap_output("\u009b31m%Error 20202: x") == "%Error 20202: x"
    assert cap_output("\u009d0;ZXAN\u009c%Error 20202: x") \
        == "%Error 20202: x"
    assert cap_output("\u009d0;ZXAN\x07%Error 20202: x") \
        == "%Error 20202: x"
    assert cap_output("\u0090data\u009c%Error 20202: x") \
        == "%Error 20202: x"
    assert is_error_output(
        cap_output("\u009b31m%Error 20202: x"), ZTE_ERROR_PATTERNS)


def test_urutan_esc_ditutup_st_tidak_menghapus_sisa():
    assert cap_output("\x1b]0;ZXAN\u009c%Error 20202: x") \
        == "%Error 20202: x"
    assert cap_output("\x1bPdata\u009c%Error 20202: x") \
        == "%Error 20202: x"


def test_nel_baris_baru_dan_sisa_c1_dibuang():
    assert cap_output("ok\u0085%Error 20202: x") \
        == "ok\n%Error 20202: x"
    assert cap_output("\u0084\u009c%Error 20202: x") \
        == "%Error 20202: x"
    assert cap_output("online\u009d0;judul tanpa penutup") == "online"


def test_teks_unicode_biasa_bertahan():
    text = "nama café \U0001F600 baris\tkedua"
    assert cap_output(text) == text
