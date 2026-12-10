"""Pola LIKE untuk pencarian teks bebas: satu definisi escape.

Tanpa escape, karakter `%` dan `_` pada kata pencarian pengguna bekerja
sebagai wildcard SQL (mencari "%" cocok dengan semua baris, "_" cocok
dengan karakter apa pun), sehingga hasil pencarian tidak lagi berarti
"mengandung teks ini". Semua pencarian `q` memakai pola dari sini dengan
`escape="\\\\"`.
"""

from app.core.exceptions import ValidationAppError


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
    dipangkas, kosong berarti tidak ada saringan teks.

    Karakter kontrol (termasuk byte NUL) ditolak 422 di sini:
    Postgres menolak NUL pada parameter teks mana pun (22021),
    jadi q berkontrol yang diteruskan menjadi pola ILIKE menjawab
    500 seolah server rusak (putaran 115)."""
    if term is None:
        return None
    if not isinstance(term, str):
        # Term bukan teks (angka/list dari pemanggil non-router)
        # sebelumnya meledak AttributeError 500 di semua permukaan q.
        raise ValidationAppError("Search term must be text")
    cleaned = term.strip()
    if any(ord(c) < 32 or ord(c) == 127 for c in cleaned):
        raise ValidationAppError("Search term contains control characters")
    return cleaned or None
