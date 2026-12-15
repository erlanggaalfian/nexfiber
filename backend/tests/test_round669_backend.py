"""Putaran 669 backend: username melipat ASCII saja.

str.lower() memetakan K (U+212A, tanda Kelvin) menjadi k,
satu-satunya karakter non-ASCII yang lower-nya huruf ASCII.
Username kanonis selalu ASCII ([a-z0-9_.-]), jadi masukan
"Kadmin" bukan ejaan lain dari akun "kadmin": sebelumnya
login menormalisasinya menjadi kadmin (identitas orang lain
terbaca dari karakter asing, kunci lockout ikut menyatu),
gerbang service buat/setup menerimanya lalu menyimpan akun
kadmin yang tidak diketik operator, dan username_out
menampilkan baris warisan "Kadmin" sebagai kadmin.
Karakter lain harus tetap apa adanya supaya pola username
menolaknya dan lookup menjawab tidak cocok (pola 654-668,
sisi lower).
"""

import pytest

from app.core.exceptions import ValidationAppError
from app.schemas.auth import LoginRequest
from app.schemas.user import username_out
from app.services import auth_service, user_service

KELVIN = "\u212a"  # K


def test_login_kelvin_bukan_username_k():
    req = LoginRequest(username=f"{KELVIN}admin", password="x")
    assert req.username == f"{KELVIN}admin"


def test_normalize_username_service_kelvin_tetap_asing():
    assert auth_service._normalize_username(
        f" {KELVIN}Admin ") == f"{KELVIN}admin"


def test_gerbang_buat_user_kelvin_ditolak():
    values = {"username": f"{KELVIN}admin"}
    with pytest.raises(ValidationAppError):
        user_service._validate_user_fields(values)


def test_username_out_warisan_kelvin_tidak_dikarang():
    # Di luar domain kanonis tampil apa adanya, bukan kadmin.
    assert username_out(f"{KELVIN}admin") == f"{KELVIN}admin"


def test_username_ascii_huruf_besar_tetap_kanonis():
    # Kontrol positif: lipatan ASCII A-Z tetap jalan di semua titik.
    assert LoginRequest(username=" KAdmin ", password="x").username \
        == "kadmin"
    assert auth_service._normalize_username(" KAdmin ") == "kadmin"
    values = {"username": " KAdmin "}
    user_service._validate_user_fields(values)
    assert values["username"] == "kadmin"
    assert username_out(" KAdmin ") == "kadmin"
