"""Putaran 607: parsing config.ini instalasi (kebenaran + keamanan).

install.sh menulis config.ini hanya dengan app_secret_key dan
jwt_secret_key terpisah (tanpa secret_key lama), tetapi _from_ini
menuntut secret_key tanpa fallback sehingga instalasi baru
meledak NoOptionError saat boot. Nilai config juga dibaca dengan
interpolasi configparser bawaan: URL database ber-password
percent-encoded (%40) meledak InterpolationSyntaxError yang
pesannya memuat potongan password, dan secret kosong lolos
sebagai secret JWT/Fernet yang diketahui semua orang.
"""

import pytest

from app.core.config import _from_ini

_DB = "[database]\nurl = postgresql+asyncpg://u:p@h:5432/db\n"


def _write(tmp_path, text):
    path = tmp_path / "config.ini"
    path.write_text(text)
    return str(path)


def test_from_ini_split_secrets_without_legacy_secret_key(tmp_path):
    """Format persis yang ditulis install.sh wajib bisa boot."""
    values = _from_ini(_write(
        tmp_path,
        _DB + "[app]\napp_secret_key = app-acak\n"
              "jwt_secret_key = jwt-acak\n"))
    assert values["app_secret_key"] == "app-acak"
    assert values["jwt_secret_key"] == "jwt-acak"


def test_from_ini_one_split_secret_falls_back_to_legacy(tmp_path):
    values = _from_ini(_write(
        tmp_path,
        _DB + "[app]\nsecret_key = lama\napp_secret_key = app-baru\n"))
    assert values["app_secret_key"] == "app-baru"
    assert values["jwt_secret_key"] == "lama"


def test_from_ini_missing_secret_is_clear_runtime_error(tmp_path):
    """Satu secret hilang tanpa fallback: galat jelas, bukan
    NoOptionError mentah dan bukan secret default diam-diam."""
    with pytest.raises(RuntimeError):
        _from_ini(_write(
            tmp_path, _DB + "[app]\napp_secret_key = app-acak\n"))


def test_from_ini_percent_encoded_database_url_read_literally(tmp_path):
    """Password DB percent-encoded di URL bukan sintaks interpolasi."""
    values = _from_ini(_write(
        tmp_path,
        "[database]\n"
        "url = postgresql+asyncpg://u:p%40ss%25@h:5432/db\n"
        "[app]\nsecret_key = lama\n"))
    assert values["database_url"] == \
        "postgresql+asyncpg://u:p%40ss%25@h:5432/db"


def test_from_ini_secret_with_percent_read_literally(tmp_path):
    values = _from_ini(_write(
        tmp_path,
        _DB + "[app]\napp_secret_key = a%40b\njwt_secret_key = c%(x)s\n"))
    assert values["app_secret_key"] == "a%40b"
    assert values["jwt_secret_key"] == "c%(x)s"


@pytest.mark.parametrize("app_section", [
    "[app]\nsecret_key =\n",
    "[app]\nsecret_key =    \n",
    "[app]\napp_secret_key = app-acak\njwt_secret_key =\n",
    "[app]\napp_secret_key =\njwt_secret_key = jwt-acak\n",
])
def test_from_ini_empty_secret_rejected(tmp_path, app_section):
    """Secret kosong/blank adalah secret yang diketahui publik:
    JWT bisa dipalsukan dan kredensial OLT terdekripsi."""
    with pytest.raises(RuntimeError):
        _from_ini(_write(tmp_path, _DB + app_section))
