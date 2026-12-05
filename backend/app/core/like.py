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


def clean_search_term(term: str | None) -> str | None:
    """Kata pencarian bebas -> bentuk kanonisnya, atau None bila kosong.

    Spasi tepi bukan bagian kata pencarian: q="  budi " sebelumnya
    menjadi pola '% budi %' yang tidak cocok dengan nama berawalan
    "Budi", dan q berisi spasi saja menyaring baris ber-spasi seolah
    operator memang mencari spasi. Satu definisi untuk semua
    permukaan pencarian q/search (ONU, log, master, OLT): tepi
    dipangkas, kosong berarti tidak ada saringan teks."""
    if term is None:
        return None
    cleaned = term.strip()
    return cleaned or None
