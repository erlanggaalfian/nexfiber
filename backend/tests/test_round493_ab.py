"""Putaran 493 backend A/B: namespace cadangan tidak jatuh ke SPA.

Rute catch-all API hanya menelan /api/<path>, penjaga dokumentasi
di SPA hanya menilai /docs, /redoc, dan /openapi.json persis, dan
/healthz hanya persis tanpa garis miring akhir. Varian /api,
/healthz/, /docs/, /redoc/, dan /openapi.json/ karena itu jatuh
ke catch-all SPA dan dijawab 200 + index.html: pemantau kesehatan
yang memakai /healthz/ melaporkan sehat walau basis data mati
(/healthz sendiri menjawab 503), dan klien API atau dokumentasi
yang salah alamat mengira endpoint-nya ada. Kelas yang sama
dengan catch-all API putaran 99, healthz membuktikan DB putaran
169, dan dokumentasi dimatikan putaran 265; celahnya varian
namespace cadangan yang belum tertutup ketiganya.
"""

import pytest
from fastapi.testclient import TestClient

from app import main
from app.main import app

client = TestClient(app, raise_server_exceptions=False)


@pytest.mark.parametrize("method", ["GET", "POST", "PUT", "DELETE"])
def test_a493_api_tanpa_garis_miring_404_json(method):
    r = client.request(method, "/api")
    assert r.status_code == 404
    assert r.headers["content-type"].startswith("application/json")
    assert r.json() == {"detail": "Not found"}


@pytest.mark.parametrize("method", ["GET", "POST"])
@pytest.mark.parametrize("path", [
    "/healthz/", "/healthz/anything",
    "/docs", "/docs/", "/docs/anything",
    "/redoc", "/redoc/", "/redoc/anything",
    "/openapi.json", "/openapi.json/", "/openapi.json/anything",
])
def test_a493_namespace_cadangan_404_json(method, path):
    r = client.request(method, path)
    assert r.status_code == 404
    assert r.headers["content-type"].startswith("application/json")
    assert r.json() == {"detail": "Not found"}


def test_a493_head_namespace_cadangan_404_tanpa_body():
    r = client.head("/healthz/")
    assert r.status_code == 404
    assert r.content == b""


@pytest.mark.skipif(not main.FRONTEND_DIST.is_dir(),
                    reason="dist frontend tidak ada di checkout ini")
@pytest.mark.parametrize("path", ["/dashboard", "/apiary", "/healthzz"])
def test_a493_rute_spa_biasa_tetap_index(path):
    # Batas namespace persis segmen pertama: rute SPA biasa dan
    # nama yang hanya mirip awalan cadangan tidak ikut terblokir.
    r = client.get(path)
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/html")
