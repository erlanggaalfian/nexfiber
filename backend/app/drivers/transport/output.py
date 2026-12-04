"""Normalisasi keluaran CLI bersama untuk transport SSH dan Telnet."""

# Batas ukuran keluaran satu perintah (D14): perangkat rusak yang
# meneteskan keluaran tanpa henti tidak boleh menumpuk memori dan
# baris log tak terbatas. Keluaran sah terbesar (running-config OLT
# penuh) berorde beberapa MB; 8 juta karakter margin besar di atasnya.
# Pemotongan ditandai eksplisit supaya parser dan operator tahu
# keluarannya tidak utuh, bukan mengira perangkat menjawab segitu.
MAX_OUTPUT_CHARS = 8_000_000
TRUNCATION_MARKER = "[keluaran dipotong: melebihi batas ukuran]"


def cap_output(output: str | None) -> str:
    """CRLF dinormalisasi ke LF: parser stanza berbasis \\n gagal total
    pada keluaran CRLF (R6). None (transport tidak mengembalikan teks)
    menjadi string kosong: parser menerima str selalu, bukan meledak
    TypeError pada keluaran perangkat yang aneh (R6-2)."""
    if output is None:
        return ""
    output = output.replace("\r\n", "\n")
    if len(output) <= MAX_OUTPUT_CHARS:
        return output
    return output[:MAX_OUTPUT_CHARS] + "\n" + TRUNCATION_MARKER
