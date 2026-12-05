"""Kata sandi tanpa panjang minimum (keputusan pemilik 2026-12-05).

Skema buat/ubah pengguna, setup, dan ganti kata sandi menerima kata
sandi pendek; yang tetap ditolak hanya kata sandi kosong pada jalur
yang mewajibkan kata sandi dan kata sandi di atas 128 karakter.
"""
import pytest
from pydantic import ValidationError

from app.routers.auth import ChangePasswordRequest
from app.schemas.auth import SetupRequest
from app.schemas.user import UserCreate, UserUpdate


def test_user_create_menerima_kata_sandi_pendek():
    body = UserCreate(username="noc", full_name="noc", password="abc", role="admin")
    assert body.password == "abc"


def test_user_update_menerima_kata_sandi_pendek():
    assert UserUpdate(password="x").password == "x"


def test_setup_menerima_kata_sandi_pendek():
    body = SetupRequest(username="root", full_name="Root", password="1", password_confirm="1")
    assert body.password == "1"


def test_ganti_kata_sandi_menerima_pendek():
    body = ChangePasswordRequest(old_password="lama", new_password="baru")
    assert body.new_password == "baru"


def test_kata_sandi_kosong_tetap_ditolak():
    with pytest.raises(ValidationError):
        UserCreate(username="noc", full_name="noc", password="", role="admin")
    with pytest.raises(ValidationError):
        ChangePasswordRequest(old_password="lama", new_password="")


def test_kata_sandi_di_atas_128_tetap_ditolak():
    with pytest.raises(ValidationError):
        UserUpdate(password="a" * 129)
