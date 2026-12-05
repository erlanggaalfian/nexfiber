"""Normalisasi keluaran CLI bersama untuk transport SSH dan Telnet."""

from app.core.exceptions import DriverError

# Batas ukuran keluaran satu perintah (D14): perangkat rusak yang
# meneteskan keluaran tanpa henti tidak boleh menumpuk memori dan
# baris log tak terbatas. Keluaran sah terbesar (running-config OLT
# penuh) berorde beberapa MB; 8 juta karakter margin besar di atasnya.
# Pemotongan ditandai eksplisit supaya parser dan operator tahu
# keluarannya tidak utuh, bukan mengira perangkat menjawab segitu.
MAX_OUTPUT_CHARS = 8_000_000
TRUNCATION_MARKER = "[keluaran dipotong: melebihi batas ukuran]"


def cap_output(output: str | bytes | bytearray | None) -> str:
    """Normalisasi keluaran transport menjadi teks yang aman diparse.

    CRLF dan CR tunggal dinormalisasi ke LF: parser stanza berbasis
    \\n gagal total pada keluaran CRLF (R6), dan baris progres
    perangkat yang memakai CR tunggal ("Collecting...\\rWriting...")
    menyembunyikan baris keduanya dari parser berbasis baris.
    None (transport tidak mengembalikan teks) menjadi string
    kosong: parser menerima str selalu, bukan meledak TypeError
    pada keluaran perangkat yang aneh (R6-2). Bytes didekode UTF-8
    dengan penggantian karakter rusak, bentuk yang dikembalikan
    channel mentah bila transport berubah; tipe lain adalah
    kegagalan transport dan menjadi DriverError, bukan TypeError
    yang menembus isolasi fase pemanggil."""
    if output is None:
        return ""
    if isinstance(output, (bytes, bytearray)):
        output = bytes(output).decode("utf-8", errors="replace")
    if not isinstance(output, str):
        raise DriverError("Keluaran CLI bukan teks")
    output = output.replace("\r\n", "\n").replace("\r", "\n")
    if len(output) <= MAX_OUTPUT_CHARS:
        return output
    return output[:MAX_OUTPUT_CHARS] + "\n" + TRUNCATION_MARKER
