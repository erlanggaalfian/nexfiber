"""Putaran 633: konfigurasi JWT tak sah ditolak saat boot, bukan 500 login.

Putaran 607/629 menolak secret kosong di config.ini dan env/.env
karena boot diam-diam dengan secret publik lebih buruk daripada
gagal boot yang jelas. Dua field JWT lain di model yang sama belum
dijaga: jwt_algorithm di luar keluarga HMAC (``none``, ``RS256``,
salah ketik, huruf kecil) lolos boot, lalu jwt.encode di
create_access_token meledak InvalidKeyError/NotImplementedError
pada setiap login (500) karena kunci aplikasi adalah string secret
HMAC, bukan key material asimetris dan bukan None. Begitu pula
jwt_access_token_minutes <= 0 menerbitkan token yang sudah
kedaluwarsa saat login (login sukses, semua request berikutnya
401), dan nilai raksasa meledak OverflowError di
now + timedelta(minutes=...) saat login. Gerbangnya di model
Settings supaya jalur env/.env dinilai saat boot dengan pesan
yang menyebut field-nya.
"""

import pytest
from pydantic import ValidationError

from app.core.config import Settings


@pytest.mark.parametrize("algorithm", [
    "none", "RS256", "ES256", "hs256", "HS999", "", " HS256",
])
def test_settings_non_hmac_jwt_algorithm_rejected(algorithm):
    """Algoritma yang tidak bisa dipakai kunci secret HMAC aplikasi
    ditolak saat boot, bukan meledak di login pertama."""
    with pytest.raises(ValidationError):
        Settings(jwt_algorithm=algorithm)


@pytest.mark.parametrize("algorithm", ["HS256", "HS384", "HS512"])
def test_settings_hmac_jwt_algorithm_kept(algorithm):
    """Keluarga HMAC yang memang bisa ditandatangani secret string
    tetap sah apa adanya."""
    assert Settings(jwt_algorithm=algorithm).jwt_algorithm == algorithm


def test_settings_bad_jwt_algorithm_from_env_rejected(monkeypatch):
    """Bentuk persis jalur produksi tanpa config.ini: env salah ketik."""
    monkeypatch.setenv("JWT_ALGORITHM", "none")
    with pytest.raises(ValidationError):
        Settings()


@pytest.mark.parametrize("minutes", [0, -5, 10 ** 12, True, 1.5])
def test_settings_unusable_token_minutes_rejected(minutes):
    """Menit token yang menerbitkan token mati atau meledak
    OverflowError saat login ditolak saat boot."""
    with pytest.raises(ValidationError):
        Settings(jwt_access_token_minutes=minutes)


@pytest.mark.parametrize("minutes", ["0", "-5", "999999999999"])
def test_settings_unusable_token_minutes_from_env_rejected(
        minutes, monkeypatch):
    """Nilai env selalu string: bentuk string-nya dinilai sama."""
    monkeypatch.setenv("JWT_ACCESS_TOKEN_MINUTES", minutes)
    with pytest.raises(ValidationError):
        Settings()


@pytest.mark.parametrize("minutes", [1, 60 * 8, 60 * 24 * 365])
def test_settings_usable_token_minutes_kept(minutes):
    """Umur token wajar (termasuk setahun) tetap sah apa adanya."""
    settings = Settings(jwt_access_token_minutes=minutes)
    assert settings.jwt_access_token_minutes == minutes
