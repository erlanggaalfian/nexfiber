"""Pola LIKE untuk pencarian teks bebas: satu definisi escape.

Tanpa escape, karakter `%` dan `_` pada kata pencarian pengguna bekerja
sebagai wildcard SQL (mencari "%" cocok dengan semua baris, "_" cocok
dengan karakter apa pun), sehingga hasil pencarian tidak lagi berarti
"mengandung teks ini". Semua pencarian `q` memakai pola dari sini dengan
`escape="\\\\"`.
"""


def like_contains(term: str) -> str:
    escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"
