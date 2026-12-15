"""Normalisasi keluaran CLI bersama untuk transport SSH dan Telnet."""

import re

from app.core.exceptions import DriverError, db_safe_text

# Urutan escape ANSI/VT100 (putaran 546 D1): driver netmiko
# zte_zxros tidak mengaktifkan strip ANSI, jadi warna, hapus
# baris, dan judul OSC dari sesi perangkat sampai mentah ke
# parser: baris "ESC[31m%Error ..." tidak dikenali deteksi
# galat dan job tulis bisa mengaku sukses, baris tabel
# berawalan ANSI gagal diparse. Bentuk yang dibuang: CSI
# (ESC[ parameter/intermediate/final), OSC (ESC] ... ditutup
# BEL atau ESC\\), urutan ESC lain (charset ESC(B, ESC=,
# ESC7), dan urutan tak tuntas di akhir teks terpotong cap.
_ANSI_ESCAPE_RE = re.compile(
    r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b\u009c]*(?:\x07|\x1b\\|\u009c|$)"
    r"|[PX^_][^\x1b\u009c]*(?:\x1b\\|\u009c|$)"
    r"|\[[0-?]*[ -/]*$|[ -/]*[0-Z\\^_`a-~]|$)")
# Padanan C1 urutan di atas (putaran 573 D1): CSI U+009B,
# OSC U+009D, dan string DCS/SOS/PM/APC U+0090/U+0098/
# U+009E/U+009F yang ditutup ST U+009C (atau BEL/ESC\\
# untuk OSC) adalah rendering terminal yang sama tanpa
# byte ESC, dan sebelumnya lolos utuh: baris
# "<CSI>31m%Error ..." tidak dikenali deteksi galat sama
# seperti bentuk ESC-nya sebelum putaran 546. Regex ANSI
# di atas juga mengakui ST sebagai penutup urutan string
# bentuk ESC: tanpa itu alternatif tak tertutupnya
# menghapus seluruh sisa keluaran termasuk baris galat
# sesudah penutup ST. Urutan C1 dinilai sebelum urutan
# ESC supaya penutup ESC\\ milik OSC C1 tidak dikonsumsi
# regex ANSI lebih dulu dan menyisakan OSC tak tertutup.
_C1_SEQUENCE_RE = re.compile(
    r"(?:\u009b[0-?]*[ -/]*[@-~]"
    r"|\u009d[^\x07\x1b\u009c]*(?:\x07|\x1b\\|\u009c|$)"
    r"|[\u0090\u0098\u009e\u009f][^\x1b\u009c]*(?:\x1b\\|\u009c|$)"
    r"|\u009b[0-?]*[ -/]*$)")
_C1_PRESENT_RE = re.compile(r"[\u0080-\u009f]")
# Karakter kontrol C0/DEL selain tab dan newline (BEL, BS,
# ...) adalah derau rendering terminal yang sama: BEL di
# awal baris galat menyembunyikannya dari deteksi sama
# seperti ANSI. CR sudah dinormalisasi ke LF sebelum tabel
# ini dipakai, NUL ditangani db_safe_text sesudahnya
# (menjadi U+FFFD, kerusakan tetap terlihat). Sisa kontrol
# C1 sesudah urutan di atas dibuang dengan alasan yang sama.
# Pengecualian pemisah baris (putaran 657): VT, FF, FS, GS,
# RS, NEL, LS, dan PS adalah batas baris yang diakui
# splitlines() Python, jadi membuangnya menyatukan dua
# baris perangkat ("ok<VT>%Error ..." menjadi satu baris
# dan penolakannya hilang dari deteksi awal baris), dan
# meneruskan LS/PS apa adanya membuat parser split("\n")/
# re.M menilai baris yang sama berbeda dari splitlines().
# Semuanya menjadi LF, pasangan CR/NEL, supaya satu bentuk
# baris dinilai semua parser.
_CONTROL_DELETE = {code: None for code in range(0x20)
                   if code not in (0x09, 0x0A, 0x00)}
_CONTROL_DELETE[0x7F] = None
_CONTROL_DELETE.update({code: None for code in range(0x80, 0xA0)})
_CONTROL_DELETE.update({code: "\n" for code in (
    0x0B, 0x0C, 0x1C, 0x1D, 0x1E, 0x85, 0x2028, 0x2029)})
# Karakter format Unicode kategori Cf (putaran 573 D1):
# BOM, ZWSP/ZWNJ/ZWJ, word joiner, kontrol bidi, tag tak
# terlihat, dan sekeluarganya bukan isi jawaban perangkat,
# tetapi satu karakter di awal baris menyembunyikan baris
# galat dari deteksi berjangkar awal baris ("<BOM>%Error
# ..."), ZWSP membelah frasa galat ("Unknown<ZWSP>
# command") dan menutup prompt konfirmasi/config tanpa
# dikenali driver, dan kontrol bidi yang tersimpan di
# raw_output mengacak urutan tampil teks di UI. Rentang di
# bawah adalah seluruh kategori Cf; huruf dan tanda biasa
# (termasuk emoji dan aksen) tidak disentuh.
_FORMAT_RANGES = (
    (0x00AD, 0x00AD), (0x0600, 0x0605), (0x061C, 0x061C),
    (0x06DD, 0x06DD), (0x070F, 0x070F), (0x0890, 0x0891),
    (0x08E2, 0x08E2), (0x180E, 0x180E), (0x200B, 0x200F),
    (0x202A, 0x202E), (0x2060, 0x2064), (0x2066, 0x206F),
    (0xFEFF, 0xFEFF), (0xFFF9, 0xFFFB), (0x110BD, 0x110BD),
    (0x110CD, 0x110CD), (0x13430, 0x1343F),
    (0x1BCA0, 0x1BCA3), (0x1D173, 0x1D17A),
    (0xE0001, 0xE0001), (0xE0020, 0xE007F),
)
_CONTROL_DELETE.update(
    {code: None for lo, hi in _FORMAT_RANGES
     for code in range(lo, hi + 1)})

# Batas ukuran keluaran satu perintah (D14): perangkat rusak yang
# meneteskan keluaran tanpa henti tidak boleh menumpuk memori dan
# baris log tak terbatas. Keluaran sah terbesar (running-config OLT
# penuh) berorde beberapa MB; 8 juta karakter margin besar di atasnya.
# Pemotongan ditandai eksplisit supaya parser dan operator tahu
# keluarannya tidak utuh, bukan mengira perangkat menjawab segitu.
MAX_OUTPUT_CHARS = 8_000_000
TRUNCATION_MARKER = "[keluaran dipotong: melebihi batas ukuran]"


# Batas atas timeout satu perintah CLI: bacaan sah terpanjang
# adalah running-config penuh (read_timeout 300 detik); 1800
# detik adalah batas keras job worker, jadi timeout perintah di
# atasnya tidak pernah berguna dan hanya menunda kegagalan.
MAX_COMMAND_TIMEOUT_S = 1800.0


def require_timeout(value: object, label: str = "timeout") -> float:
    """Timeout perintah yang sah, atau DriverError sebelum thread jalan.

    asyncio.wait_for menerima None sebagai "tanpa batas":
    timeout_s=None dari pemanggil yang rusak membuat pembacaan
    netmiko menggantung tanpa batas transport (heartbeat job
    menahan stale-release, jadi hanya batas keras 30 menit yang
    menyelamatkannya), dan NaN/inf meledak OverflowError/
    ValueError di penjadwalan wait_for sesudah task thread
    dibuat, meninggalkan thread berjalan di sesi yang tidak
    diracuni (perintah berikutnya konkuren di koneksi yang
    sama). Timeout negatif/bool/teks bentuk yang sama.
    Validasi di sini, sebelum to_thread: sesi tidak disentuh,
    tidak diracuni, dan kegagalannya DriverError yang terisolasi
    fase pemanggil (putaran 143 D3)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise DriverError(f"{label} CLI value is invalid")
    # int raksasa (putaran 307 D3): float(10**400) melempar
    # OverflowError mentah, lolos dari kontrak fungsi ini
    # bahwa nilai tak sah menjadi DriverError sebelum thread
    # jalan. Nilai int di luar plafon ditolak tanpa konversi.
    if isinstance(value, int) and not 0 < value <= MAX_COMMAND_TIMEOUT_S:
        raise DriverError(f"{label} CLI value is invalid")
    result = float(value)
    if not (0 < result <= MAX_COMMAND_TIMEOUT_S) or result != result:
        raise DriverError(f"{label} CLI value is invalid")
    return result


# Batas atas delay_factor netmiko: pengali jeda baca timing
# (pemanggil sah memakai 1.0). Di atas ini jeda per putaran baca
# tidak lagi bermakna sebagai penantian prompt dan hanya menunda
# kegagalan sampai batas wait_for luar.
MAX_PROMPT_DELAY = 60.0


def require_prompt_delay(value: object) -> float:
    """delay_factor perintah timing yang sah, atau DriverError.

    Pasangan require_timeout (putaran 152 D2): delay_factor
    NaN/negatif/teks/raksasa sebelumnya diteruskan apa adanya ke
    thread netmiko, meledak di sana sebagai galat mentah yang
    lolos wrap_command_error dan isolasi fase DriverError
    pemanggil, atau membuat pembacaan timing menunggu tanpa
    makna. Validasi sebelum thread jalan: sesi tidak disentuh
    dan tidak diracuni."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise DriverError("CLI prompt delay is invalid")
    # int raksasa: float() melempar OverflowError mentah,
    # pasangan require_timeout (putaran 307 D3).
    if isinstance(value, int) and not 0 < value <= MAX_PROMPT_DELAY:
        raise DriverError("CLI prompt delay is invalid")
    result = float(value)
    if not (0 < result <= MAX_PROMPT_DELAY) or result != result:
        raise DriverError("CLI prompt delay is invalid")
    return result


def cap_output(output: str | bytes | bytearray | None) -> str:
    """Normalisasi keluaran transport menjadi teks yang aman diparse.

    CRLF dan CR tunggal dinormalisasi ke LF: parser stanza berbasis
    \\n gagal total pada keluaran CRLF (R6), dan baris progres
    device yang memakai CR tunggal ("Collecting...\\rWriting...")
    menyembunyikan baris keduanya dari parser berbasis baris.
    Urutan escape ANSI dan kontrol terminal lain dibuang
    (putaran 546 D1). None (transport tidak mengembalikan
    teks) menjadi string kosong: parser menerima str selalu,
    bukan meledak TypeError
    pada keluaran device yang aneh (R6-2). Bytes didekode UTF-8
    dengan penggantian karakter rusak, bentuk yang dikembalikan
    channel mentah bila transport berubah; tipe lain adalah
    kegagalan transport dan menjadi DriverError, bukan TypeError
    yang menembus isolasi fase pemanggil."""
    if output is None:
        return ""
    if isinstance(output, (bytes, bytearray)):
        output = bytes(output).decode("utf-8", errors="replace")
    if not isinstance(output, str):
        raise DriverError("CLI output is not text")
    output = output.replace("\r\n", "\n").replace("\r", "\n")
    # Rendering terminal bukan isi jawaban (putaran 546 D1):
    # buang urutan ANSI dan kontrol C0/DEL selain tab/newline
    # supaya parser dan deteksi galat menilai teks yang sama
    # dengan yang dilihat operator di terminal. Padanan C1
    # dan karakter format tak terlihat dibuang dengan alasan
    # yang sama (putaran 573 D1); NEL adalah pemisah baris
    # seperti CR, jadi menjadi LF, bukan dibuang.
    if _C1_PRESENT_RE.search(output):
        output = _C1_SEQUENCE_RE.sub("", output)
        output = output.replace("\u0085", "\n")
    if "\x1b" in output:
        output = _ANSI_ESCAPE_RE.sub("", output)
    output = output.translate(_CONTROL_DELETE)
    # NUL dari derau transport/perangkat dan surogat tunggal
    # ditolak kolom text/JSONB Postgres saat keluaran ini
    # disimpan sebagai raw_output/result: bersihkan di titik
    # normalisasi bersama ini, sebelum pemotongan batas
    # supaya potongan tidak membelah pasangan surogat
    # (putaran 287 D1).
    output = db_safe_text(output)
    if len(output) <= MAX_OUTPUT_CHARS:
        return output
    return output[:MAX_OUTPUT_CHARS] + "\n" + TRUNCATION_MARKER


def output_truncated(output: object) -> bool:
    """Keluaran ini benar-benar dipotong cap_output?

    Marker hanya pernah ditempel cap_output sebagai sufiks
    sesudah pemotongan, jadi penilaian substring menolak
    keluaran sah yang memuat frasa marker di tengah teks
    (deskripsi pelanggan "[keluaran dipotong: melebihi batas
    ukuran] cabang" lolos validate_cli_text) sebagai
    terpotong selamanya (putaran 299 D3). Penilaian yang
    benar: marker menutup keluaran (spasi akhir ditoleransi).
    """
    return isinstance(output, str) and output.rstrip().endswith(
        TRUNCATION_MARKER)
