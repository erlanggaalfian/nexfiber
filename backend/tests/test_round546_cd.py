"""Putaran 546 C/D: urutan escape ANSI/kontrol terminal pada
keluaran CLI lolos normalisasi transport.

cap_output (titik normalisasi bersama SSH/Telnet) menormalkan
CRLF/CR, NUL, dan surogat, tetapi urutan ANSI (warna, hapus
baris, judul OSC) dan karakter kontrol terminal (BEL, BS)
diteruskan apa adanya. Driver netmiko zte_zxros tidak
mengaktifkan strip ANSI, jadi keluaran perangkat yang
berwarna/berpaging ANSI sampai ke parser mentah: baris
"ESC[31m%Error 20202: ..." tidak dikenali is_error_output
sebagai penolakan perangkat sehingga job tulis bisa mengaku
sukses, dan baris tabel berawalan ANSI gagal diparse.
onu_report sudah mengantisipasi baris ANSI mandiri, bukti
bentuk ini memang muncul di keluaran sesi.

Perbaikan: cap_output membuang urutan escape ANSI dan
karakter kontrol C0/DEL selain tab dan newline, sebagai
bagian normalisasi rendering terminal yang sama.
"""

from app.drivers.errors import is_error_output
from app.drivers.transport.output import cap_output

_PATTERNS = ["%error", "%code", "invalid input"]


def test_ansi_warna_galat_perangkat_terdeteksi():
    raw = "\x1b[31m%Error 20202: Invalid input detected\x1b[0m"
    assert cap_output(raw) == "%Error 20202: Invalid input detected"
    assert is_error_output(cap_output(raw), _PATTERNS)


def test_ansi_galat_tergabung_prompt_terdeteksi():
    raw = "ZXAN# \x1b[1;31m%Error 20202: Invalid input detected\x1b[0m"
    assert is_error_output(cap_output(raw), _PATTERNS)


def test_ansi_hapus_baris_dan_judul_osc_dibuang():
    assert cap_output("\x1b[K%Code 63953: failed") == "%Code 63953: failed"
    assert cap_output("\x1b]0;ZXAN\x07%Error 20202: x") == "%Error 20202: x"
    assert cap_output("\x1b]0;ZXAN\x1b\\%Error 20202: x") == "%Error 20202: x"
    assert cap_output("\x1bPz$rmuatan\x1b\\%Error 20202: x") == "%Error 20202: x"


def test_kontrol_terminal_awal_baris_dibuang():
    assert cap_output("\x07\x08%Error 20202: x") == "%Error 20202: x"
    assert is_error_output(cap_output("\x07%Error 20202: x"), _PATTERNS)


def test_ansi_di_tengah_baris_tabel_tidak_mengubah_isi():
    raw = "\x1b[32m1/1/1:1\x1b[0m  ZTEGC12345678  online"
    assert cap_output(raw) == "1/1/1:1  ZTEGC12345678  online"


def test_echo_deskripsi_beransi_tetap_bukan_galat():
    raw = "description cafe \x1b[31m%Error 20202: Invalid input\x1b[0m"
    assert not is_error_output(cap_output(raw), _PATTERNS)


def test_escape_tak_tuntas_di_akhir_dibuang():
    assert cap_output("online\x1b[31") == "online"
    assert cap_output("online\x1b") == "online"
    assert cap_output("online\x1b]0;judul tanpa penutup") == "online"


def test_teks_polos_tab_dan_unicode_bertahan():
    text = "baris\tbertab\nbaris kedua é \U0001F600"
    assert cap_output(text) == text
