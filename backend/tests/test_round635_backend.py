"""Putaran 635: cors_origins tak sah ditolak saat boot, menyebut field.

Pola 629/633/634: field Settings yang tidak pernah bisa bekerja
harus gagal boot dengan pesan yang menyebut field-nya, bukan lolos
lalu rusak diam-diam. cors_origins belum dijaga: Starlette mencocokkan
header Origin secara persis, jadi origin berekor slash, berspasi,
berpath, berhuruf besar pada skema/host, atau berport bawaan eksplisit
tidak pernah cocok dan CORS mati diam-diam. Entri "*" lebih buruk:
main.py memasang allow_credentials=True, sehingga Starlette
memantulkan Origin situs mana pun beserta kredensialnya.
"""

import pytest
from pydantic import ValidationError

from app.core.config import Settings


@pytest.mark.parametrize("origin", [
    # Wildcard bersama allow_credentials=True memantulkan origin
    # mana pun; bukan daftar origin yang aman.
    "*",
    # Bentuk yang tidak pernah sama dengan header Origin.
    "http://localhost:5173/",
    " http://localhost:5173",
    "http://localhost:5173 ",
    "http://localhost:5173/app",
    "http://localhost:5173?x=1",
    "http://localhost:5173#frag",
    "HTTP://localhost:5173",
    "http://LOCALHOST:5173",
    "http://localhost:80",
    "https://contoh.id:443",
    # Bukan origin http/https yang utuh.
    "",
    "   ",
    "localhost:5173",
    "ftp://localhost:21",
    "http://",
    "http://user:sandi@localhost:5173",
    "http://localhost:99999",
    "http://localhost:abc",
    "bukan url",
])
def test_cors_origin_tak_sah_ditolak_saat_boot(origin):
    with pytest.raises(ValidationError) as exc:
        Settings(cors_origins=[origin])
    assert "cors_origins" in str(exc.value)


@pytest.mark.parametrize("origins", [
    [],
    ["http://localhost:5173"],
    ["http://localhost:5173", "https://nexfiber.contoh.id"],
    ["http://127.0.0.1:8088"],
    ["http://[::1]:5173"],
    ["https://contoh.id:8443"],
])
def test_cors_origin_sah_diteruskan_apa_adanya(origins):
    assert Settings(cors_origins=origins).cors_origins == origins
