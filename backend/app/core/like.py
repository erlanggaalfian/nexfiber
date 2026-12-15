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


# Plafon panjang kata pencarian: cermin max_length Query router
# semua permukaan q/search (200; OLT 100 lewat argumen). Tanpa
# cermin ini pemanggil non-router bisa mengirim kata sepanjang
# apa pun dan seluruhnya menjadi pola ILIKE '%...%' atas banyak
# kolom (Configured 8 kolom, Logs 4 cabang) pada statement
# halaman+total, padahal kata sepanjang itu tidak akan pernah
# cocok dengan kolom mana pun yang dicari (putaran 422 E).
SEARCH_TERM_MAX = 200


def clean_search_term(term: str | None,
                      max_length: int = SEARCH_TERM_MAX) -> str | None:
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
    if len(cleaned) > max_length:
        raise ValidationAppError(
            f"Search term must be at most {max_length} characters")
    if any(ord(c) < 32 or ord(c) == 127 for c in cleaned):
        raise ValidationAppError("Search term contains control characters")
    return cleaned or None
