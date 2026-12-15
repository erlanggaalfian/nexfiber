"""Putaran 572 (rotasi A API + B lapisan data): header CORS galat gerbang.

CORSMiddleware terdaftar pertama di app/main.py, jadi ia lapisan
paling dalam: galat yang dijawab aplikasi (401/404/422 skema)
membawa Access-Control-Allow-Origin untuk Origin yang diizinkan,
tetapi galat yang dijawab gerbang middleware di luarnya (query tak
dikenal, kunci JSON duplikat, body tak terduga, body terlalu besar)
tidak membawanya. Frontend dev lintas-origin (5173 -> 8088, asal
default cors_origins) karena itu tidak bisa membaca detail galat
gerbang sama sekali: browser memblokir responsnya dan UI hanya
melihat galat jaringan generik, padahal galat aplikasi permukaan
yang sama terbaca normal.

Perbaikan: CORSMiddleware didaftarkan terakhir (paling luar)
supaya header CORS menempel pada semua respons permintaan nyata,
termasuk galat gerbang. Preflight, Origin tak diizinkan, dan
Cache-Control no-store galat (putaran 569) tidak berubah.
"""

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.main import app

pytestmark = pytest.mark.skipif(
    not settings.cors_origins, reason="cors_origins kosong")
ORIGIN = settings.cors_origins[0] if settings.cors_origins else ""
HEADERS = {"Origin": ORIGIN}


def _client():
    return TestClient(app, raise_server_exceptions=False)


def _assert_cors_no_store(r, status):
    assert r.status_code == status
    assert r.headers.get("access-control-allow-origin") == ORIGIN
    assert r.headers.get("cache-control") == "no-store"


def test_galat_query_tak_dikenal_membawa_cors():
    r = _client().get("/api/olts?bogus=1",
                      headers={**HEADERS, "Authorization": "Bearer x"})
    _assert_cors_no_store(r, 422)
    assert "bogus" in r.json()["detail"]


def test_galat_kunci_json_duplikat_membawa_cors():
    r = _client().post(
        "/api/auth/login",
        content=b'{"username":"a","username":"b","password":"x"}',
        headers={**HEADERS, "Content-Type": "application/json"})
    _assert_cors_no_store(r, 422)
    assert "username" in r.json()["detail"]


def test_galat_body_tak_terduga_membawa_cors():
    r = _client().request(
        "GET", "/api/auth/setup", content=b'{"x":1}',
        headers={**HEADERS, "Content-Type": "application/json"})
    _assert_cors_no_store(r, 422)


def test_galat_body_terlalu_besar_membawa_cors():
    r = _client().post(
        "/api/auth/login",
        content=b'{"username":"' + b"a" * 2_100_000
        + b'","password":"x"}',
        headers={**HEADERS, "Content-Type": "application/json"})
    _assert_cors_no_store(r, 413)


def test_galat_aplikasi_tetap_membawa_cors():
    # Penjaga: jalur yang sudah benar sebelum perbaikan.
    r = _client().get("/api/olts", headers=HEADERS)
    _assert_cors_no_store(r, 401)


def test_origin_tak_diizinkan_tetap_tanpa_cors():
    r = _client().get(
        "/api/olts?bogus=1",
        headers={"Origin": "http://evil.example",
                 "Authorization": "Bearer x"})
    assert r.status_code == 422
    assert "access-control-allow-origin" not in r.headers


def test_preflight_tetap_dijawab_cors_bukan_gerbang():
    r = _client().options(
        "/api/olts?bogus=1",
        headers={**HEADERS, "Access-Control-Request-Method": "GET"})
    assert r.status_code == 200
    assert r.headers.get("access-control-allow-origin") == ORIGIN
