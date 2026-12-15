"""Putaran 634: database_url tak sah ditolak saat boot, menyebut field.

Pola 629/633: field Settings yang tidak pernah bisa bekerja harus
gagal boot dengan pesan yang menyebut field-nya, bukan lolos lalu
rusak diam-diam. database_url belum dijaga: URL standar Postgres
tanpa ``+asyncpg`` (kesalahan salin paling lazim) meledak
``ModuleNotFoundError: psycopg2`` saat import db.py tanpa menyebut
konfigurasi mana yang salah, skema asing (sqlite/mysql) sama, dan
URL asyncpg tanpa nama database lolos boot lalu menyambung ke
database bernama user, sehingga query aplikasi gagal runtime.
Aplikasi ini Postgres-only (ARRAY, ENUM native, advisory lock,
LISTEN/NOTIFY), jadi satu-satunya bentuk yang bisa bekerja adalah
``postgresql+asyncpg://.../<nama database>``.

Pesan galat tidak boleh memuat URL-nya: URL membawa password
database, dan traceback boot masuk journal.
"""

import pytest
from pydantic import ValidationError

from app.core.config import Settings


@pytest.mark.parametrize("url", [
    # Skema/driver yang tidak pernah bisa dipakai aplikasi ini.
    "postgresql://nexfiber:sandi@localhost:5432/nexfiber_db",
    "postgresql+psycopg2://nexfiber:sandi@localhost/nexfiber_db",
    "sqlite+aiosqlite:///nexfiber.db",
    "mysql+aiomysql://nexfiber:sandi@localhost/nexfiber_db",
    "POSTGRESQL+ASYNCPG://nexfiber:sandi@localhost/nexfiber_db",
    # Tanpa nama database: asyncpg menyambung ke database bernama
    # user, aplikasi boot lalu query-nya gagal runtime.
    "postgresql+asyncpg://nexfiber:sandi@localhost:5432",
    "postgresql+asyncpg://nexfiber:sandi@localhost:5432/",
    # Port di luar jangkauan TCP tidak pernah bisa menyambung.
    "postgresql+asyncpg://nexfiber:sandi@localhost:0/nexfiber_db",
    "postgresql+asyncpg://nexfiber:sandi@localhost:99999/nexfiber_db",
    # Bukan URL sama sekali / kosong / spasi tepi.
    "",
    "   ",
    "bukan-url",
    " postgresql+asyncpg://nexfiber:sandi@localhost/nexfiber_db ",
])
def test_settings_unusable_database_url_rejected(url):
    """URL yang tidak bisa menyambung sebagai Postgres asyncpg
    ditolak saat boot, bukan meledak kriptik atau rusak runtime."""
    with pytest.raises(ValidationError) as excinfo:
        Settings(database_url=url)
    # Password di dalam URL tidak pernah ikut tercetak ke galat
    # boot yang masuk journal.
    assert "sandi" not in str(excinfo.value)


def test_settings_bad_database_url_from_env_rejected(monkeypatch):
    """Bentuk persis jalur produksi tanpa config.ini: env salah."""
    monkeypatch.setenv(
        "DATABASE_URL", "postgresql://nexfiber:sandi@localhost/db")
    with pytest.raises(ValidationError) as excinfo:
        Settings()
    assert "sandi" not in str(excinfo.value)


@pytest.mark.parametrize("url", [
    # Bentuk install.sh persis.
    "postgresql+asyncpg://nexfiber:sandi@localhost:5432/nexfiber_db",
    # Tanpa port, password percent-encoded, parameter query.
    "postgresql+asyncpg://nexfiber:sandi%40kuat@db.internal/nexfiber_db",
    "postgresql+asyncpg://nexfiber:sandi@localhost/nexfiber_db?ssl=require",
    # Socket Unix lewat query host, host URL kosong.
    "postgresql+asyncpg://nexfiber@/nexfiber_db?host=/var/run/postgresql",
    # IPv6.
    "postgresql+asyncpg://nexfiber:sandi@[::1]:5432/nexfiber_db",
])
def test_settings_usable_database_url_kept(url):
    """URL Postgres asyncpg yang sah diterima apa adanya."""
    assert Settings(database_url=url).database_url == url
