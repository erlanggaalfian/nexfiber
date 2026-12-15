"""Putaran 422 E: plafon panjang kata pencarian di service.

Router membatasi q/search max_length=200 (OLT 100), tetapi
clean_search_term, satu definisi semua permukaan q, tidak
mencerminkan plafon itu. Pemanggil non-router bisa mengirim
kata sepanjang apa pun dan seluruhnya menjadi pola ILIKE
'%...%' atas banyak kolom (Configured: 8 kolom trigram,
Logs: 4 cabang) pada CTE halaman+total, membebani planner
dan pemindaian tanpa pernah bisa cocok: kolom terpanjang
yang dicari pun jauh di bawah 200 karakter.
"""
import pytest

from app.core.exceptions import ValidationAppError
from app.core.like import clean_search_term


def test_kata_tepat_plafon_sah():
    assert clean_search_term("a" * 200) == "a" * 200
    assert clean_search_term("  " + "a" * 200 + "  ") == "a" * 200


def test_kata_melebihi_plafon_422():
    with pytest.raises(ValidationAppError):
        clean_search_term("a" * 201)
    with pytest.raises(ValidationAppError):
        clean_search_term("x" * 100_000)


def test_plafon_olt_lebih_ketat():
    assert clean_search_term("a" * 100, max_length=100) == "a" * 100
    with pytest.raises(ValidationAppError):
        clean_search_term("a" * 101, max_length=100)
