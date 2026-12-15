"""Putaran 655: password surogat tunggal bukan 500.

Escape JSON "\\ud800" lolos parser dan skema password (teks
1-128 karakter), tetapi argon2 meng-encode UTF-8 dan melempar
UnicodeEncodeError: login/ganti password menjawab 500 tanpa
catatan lockout/audit, setup/buat user 500 bukan 422. Hash
tersimpan yang korup ber-surogat bentuknya sama di sisi verify.
Definisi bersama core.security yang menilai: verify menjawab
False (password salah), hash menolak ValidationAppError.
"""

import pytest

from app.core.exceptions import ValidationAppError
from app.core.security import hash_password, verify_password

SURROGATE = "\ud800abc"


def test_verify_password_surogat_adalah_password_salah():
    hashed = hash_password("lama-12345")
    assert verify_password(SURROGATE, hashed) is False


def test_verify_hash_korup_surogat_adalah_password_salah():
    assert verify_password("lama-12345", SURROGATE) is False


def test_hash_password_surogat_ditolak_422():
    with pytest.raises(ValidationAppError):
        hash_password(SURROGATE)


def test_password_normal_tetap_bekerja():
    hashed = hash_password("lama-12345")
    assert verify_password("lama-12345", hashed) is True
    assert verify_password("salah", hashed) is False
