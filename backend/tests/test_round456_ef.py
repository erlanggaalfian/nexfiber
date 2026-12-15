"""Putaran 456 (rotasi E kinerja + F tes).

E456-1: aset frontend hasil build Vite di /assets bernama
ber-hash isi (mis. vendor-DeE9Ocj4.js, 74 chunk di dist saat
audit), tetapi disajikan StaticFiles polos tanpa Cache-Control.
Tanpa header itu browser wajib merevalidasi tiap chunk pada
tiap muat halaman (74 request kondisional, 304 bila sama) dan
setiap jawaban 200 di-gzip ulang middleware, padahal nama
ber-hash tidak pernah menunjuk isi lain: isi berubah berarti
nama berubah, dan index.html yang menunjuknya sudah no-cache.
Aset ber-hash kini menjawab public, max-age=31536000,
immutable (termasuk jawaban 304 revalidasi pertama), sedangkan
berkas tanpa hash di direktori yang sama tidak ikut di-cache
jangka panjang karena namanya bisa menunjuk isi baru.
"""

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.testclient import TestClient

from app import main

_Static = getattr(main, "HashedAssetStaticFiles", StaticFiles)
_IMMUTABLE = "public, max-age=31536000, immutable"


def _client(tmp_path):
    (tmp_path / "vendor-DeE9Ocj4.js").write_text("x" * 2048)
    (tmp_path / "index-M3kghPws.css").write_text("y" * 2048)
    (tmp_path / "icon.svg").write_text("<svg/>")
    app = FastAPI()
    app.mount("/assets", _Static(directory=tmp_path), name="assets")
    return TestClient(app)


def test_e456_1_aset_berhash_immutable(tmp_path):
    client = _client(tmp_path)
    for name in ("vendor-DeE9Ocj4.js", "index-M3kghPws.css"):
        response = client.get(f"/assets/{name}")
        assert response.status_code == 200
        assert response.headers["cache-control"] == _IMMUTABLE


def test_e456_1_revalidasi_304_tetap_immutable(tmp_path):
    client = _client(tmp_path)
    first = client.get("/assets/vendor-DeE9Ocj4.js")
    etag = first.headers["etag"]
    second = client.get("/assets/vendor-DeE9Ocj4.js",
                        headers={"If-None-Match": etag})
    assert second.status_code == 304
    assert second.headers["cache-control"] == _IMMUTABLE


def test_e456_1_aset_tanpa_hash_tidak_immutable(tmp_path):
    client = _client(tmp_path)
    response = client.get("/assets/icon.svg")
    assert response.status_code == 200
    assert "immutable" not in response.headers.get("cache-control", "")
