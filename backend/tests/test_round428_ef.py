"""Putaran 428 E: plafon panjang sort Configured/ekspor di service.

Router GET /api/onus dan /export.csv membatasi sort dengan
Query(max_length=32), dan gerbang service _validate_search_filters
sudah mencerminkan plafon router lain pada jalur yang sama
(daftar filter 200 nilai putaran 419, kata cari q 200 karakter
putaran 422, tipe ONU 50 karakter). Sort adalah satu-satunya
skalar jalur panas itu tanpa cermin: string sepanjang apa pun
dari pemanggil non-router dinilai keanggotaan SORT_COLUMNS
(hash atas seluruh string) lalu digemakan lewat short_repr,
yang merepr string utuhnya sebelum memotong, padahal sortir
sah terpanjang hanya 10 karakter ("-auth_date"). Plafon 32
dinilai sebelum kedua kerja itu; sort sah dan sort tak dikenal
berpanjang <= 32 menjawab persis seperti sebelumnya.
"""

import pytest

from app.core.exceptions import ValidationAppError
from app.services import onu_service


def _filters(sort):
    return onu_service._validate_search_filters(sort=sort, signal=None)


@pytest.mark.parametrize("sort", [
    "serial", "-serial", "customer", "-customer", "rx", "-rx",
    "olt_rx", "-olt_rx", "status", "-status", "last_seen",
    "-last_seen", "auth_date", "-auth_date",
])
def test_sort_sah_tetap_lolos(sort):
    assert _filters(sort)["q"] is None


def test_sort_tak_dikenal_32_karakter_tetap_pesan_lama():
    with pytest.raises(ValidationAppError, match="Unknown sort order"):
        _filters("x" * 32)


def test_sort_lebih_32_karakter_ditolak_plafon():
    with pytest.raises(
            ValidationAppError,
            match="Sort order must be at most 32 characters"):
        _filters("x" * 33)


def test_sort_raksasa_ditolak_plafon_tanpa_gema():
    with pytest.raises(
            ValidationAppError,
            match="Sort order must be at most 32 characters") as exc:
        _filters("-" + "serial" + "x" * 100_000)
    assert len(str(exc.value)) < 100
