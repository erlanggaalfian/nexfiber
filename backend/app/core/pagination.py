"""Gerbang paginasi service: cermin batas Query router di lapisan service.

Router membatasi page/size/limit/offset lewat Query(ge=..., le=...),
tetapi service juga dipanggil jalur non-router (dashboard, tes,
pemanggil internal masa depan). Tanpa gerbang ini page=0 menghasilkan
offset negatif yang meledak sebagai galat SQL 500, size/limit negatif
atau raksasa lolos ke LIMIT statement, dan offset negatif ditolak
Postgres sebagai galat server, bukan 422 yang jujur.

Satu definisi di sini dipakai semua service daftar: nilai di luar
rentang router adalah ValidationAppError 422 sebelum query apa pun
dieksekusi. Batas maksimum diteruskan pemanggil supaya angka router
terlihat di titik panggil dan mudah dicerminkan bila router berubah.
Bool dan float ditolak lewat strict_int (True tidak boleh menyamar
sebagai 1, 1.5 tidak boleh terpotong diam-diam); string digit bulat
diterima dan dikembalikan sebagai int, sama seperti payload_int.
"""

from app.core.exceptions import ValidationAppError
from app.core.payload_int import strict_int

# Batas atas yang sama di semua router daftar berpaginasi
# (onus.py, activity_logs.py, jobs.py).
PAGE_MAX = 10_000
OFFSET_MAX = 1_000_000


def _require(value, label: str, lo: int, hi: int) -> int:
    number = strict_int(value)
    if number is None or not lo <= number <= hi:
        raise ValidationAppError(
            f"Parameter {label} must be an integer {lo}-{hi}")
    return number


def require_page(page, *, page_max: int = PAGE_MAX) -> int:
    """Halaman 1..page_max (router: Query(1, ge=1, le=10000))."""
    return _require(page, "page", 1, page_max)


def require_size(size, *, size_max: int) -> int:
    """Ukuran halaman eksplisit 1..size_max (router daftar: le=200)."""
    return _require(size, "size", 1, size_max)


def require_limit(limit, *, limit_max: int) -> int:
    """Limit daftar 1..limit_max (batas per endpoint di router)."""
    return _require(limit, "limit", 1, limit_max)


def require_offset(offset, *, offset_max: int = OFFSET_MAX) -> int:
    """Offset 0..offset_max (router: Query(0, ge=0, le=1_000_000))."""
    return _require(offset, "offset", 0, offset_max)


def require_page_size(page, size, *, size_max: int,
                      page_max: int = PAGE_MAX) -> tuple[int, int]:
    """Pasangan (page, size) sah, atau 422 sebelum query dieksekusi."""
    return (require_page(page, page_max=page_max),
            require_size(size, size_max=size_max))


def require_limit_offset(limit, offset, *, limit_max: int,
                         offset_max: int = OFFSET_MAX) -> tuple[int, int]:
    """Pasangan (limit, offset) sah, atau 422 sebelum query dieksekusi."""
    return (require_limit(limit, limit_max=limit_max),
            require_offset(offset, offset_max=offset_max))


# Plafon daftar master (T7 putaran 262, dituntaskan putaran 286):
# daftar master tanpa limit eksplisit sebelumnya mengembalikan
# seluruh baris ter-scope, jadi respons tumbuh tanpa batas
# mengikuti tabel master. Kini jalur API daftar master selalu
# berplafon MASTER_LIST_MAX baris per respons; total ter-scope
# tetap jujur lewat X-Total-Count, jadi klien bisa membedakan
# daftar utuh dari halaman pertama. Plafon jauh di atas skala
# produksi master saat ini (ratusan sampai ribuan baris),
# sehingga dropdown yang mengharapkan daftar utuh tidak
# terpotong pada skala itu.
MASTER_LIST_MAX = 5000


def master_limit_offset(limit, offset, *,
                        explicit_max: int = MASTER_LIST_MAX) -> tuple[int, int]:
    """(limit efektif, offset) daftar master, atau 422.

    limit None berarti klien tidak meminta halaman tertentu:
    limit efektifnya plafon MASTER_LIST_MAX, bukan tanpa
    batas. limit eksplisit dinilai 1..explicit_max (router
    splitter mempertahankan batas eksplisitnya 1000).
    """
    effective = MASTER_LIST_MAX if limit is None else require_limit(
        limit, limit_max=explicit_max)
    return effective, require_offset(offset)
