"""Putaran 629: secret kosong lewat env/.env ditolak seperti config.ini.

Putaran 607 menolak secret kosong/blank di config.ini karena secret
kosong adalah secret yang diketahui publik (JWT bisa dipalsukan,
kredensial OLT terdekripsi). Jalur env/.env (tanpa NEXFIBER_CONFIG)
tidak ikut dijaga: APP_SECRET_KEY= dan JWT_SECRET_KEY="   " boot
diam-diam, bahkan tanpa peringatan secret default karena nilainya
bukan default. Gerbangnya di model Settings supaya kedua jalur
(env/.env dan nilai dari _from_ini) dinilai aturan yang sama.
"""

import pytest
from pydantic import ValidationError

from app.core.config import Settings


@pytest.mark.parametrize("field", ["app_secret_key", "jwt_secret_key"])
@pytest.mark.parametrize("value", ["", "   ", "\t\n"])
def test_settings_empty_secret_rejected(field, value):
    """Secret kosong/blank eksplisit bukan secret: tolak saat boot."""
    with pytest.raises(ValidationError):
        Settings(**{field: value})


@pytest.mark.parametrize("field", ["app_secret_key", "jwt_secret_key"])
def test_settings_empty_secret_from_env_rejected(field, monkeypatch):
    """Bentuk persis jalur produksi tanpa config.ini: env kosong."""
    monkeypatch.setenv(field.upper(), "")
    with pytest.raises(ValidationError):
        Settings()


def test_settings_nonempty_secret_kept_verbatim():
    """Secret berisi tetap apa adanya, termasuk spasi tepinya:
    men-strip-nya mengubah kunci Fernet/JWT yang sudah hidup."""
    settings = Settings(app_secret_key=" app-acak ",
                        jwt_secret_key="jwt-acak")
    assert settings.app_secret_key == " app-acak "
    assert settings.jwt_secret_key == "jwt-acak"
