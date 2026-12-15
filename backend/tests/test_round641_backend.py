"""Putaran 641: varian namespace cadangan tidak jatuh ke SPA.

Putaran 493 menutup /api, /healthz/, /docs, /redoc, dan
/openapi.json persis supaya pemantau dan klien API yang salah
alamat tidak dijawab 200 + index.html. Varian bentuknya masih
lolos ke catch-all SPA: garis miring ganda (//healthz,
 //api/onus), huruf besar (/HEALTHZ, /API/onus), dan segmen
titik (/./api/onus, /x/../healthz) semuanya menjawab 200 HTML,
sehingga pemantau yang memakai //healthz melaporkan sehat
walau basis data mati dan klien API varian itu mengira
endpoint-nya ada. Metode selain GET pada varian itu menjawab
405 Allow: GET, seolah GET-nya memang sah. Kelas yang sama
dengan putaran 493/99; celahnya normalisasi bentuk path
sebelum namespace cadangan dinilai.
"""

import asyncio
import json

import pytest
from fastapi.testclient import TestClient

from app import main
from app.main import app

client = TestClient(app, raise_server_exceptions=False)


async def _call(path: str, method: str = "GET"):
    """Panggil ASGI mentah: TestClient/httpx menormalkan
    //healthz menjadi host healthz + path /, jadi bentuk
    garis miring ganda hanya terbukti lewat scope mentah
    seperti yang diterima uvicorn dari request line."""
    scope = {
        "type": "http", "http_version": "1.1", "method": method,
        "scheme": "http", "path": path, "raw_path": path.encode(),
        "query_string": b"", "root_path": "", "headers": [],
        "client": ("127.0.0.1", 1234), "server": ("test", 80),
    }
    messages = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        messages.append(message)

    await app(scope, receive, send)
    start = next(m for m in messages
                 if m["type"] == "http.response.start")
    body = b"".join(m.get("body", b"") for m in messages
                    if m["type"] == "http.response.body")
    headers = {k.decode(): v.decode() for k, v in start["headers"]}
    return start["status"], headers, body


def _request(path: str, method: str = "GET"):
    return asyncio.run(_call(path, method))


@pytest.mark.parametrize("path", [
    "//healthz", "/HEALTHZ", "//api/onus", "/API/onus",
    "///docs/anything", "/Docs", "//openapi.json",
    "/./api/onus", "/x/../healthz", "/REDOC/", r"/\api\onus",
])
def test_varian_namespace_cadangan_404_json(path):
    status, headers, body = _request(path)
    assert status == 404, (path, status, body[:80])
    assert headers["content-type"].startswith("application/json")
    assert headers.get("cache-control") == "no-store"
    assert json.loads(body) == {"detail": "Not found"}


@pytest.mark.parametrize("method", ["POST", "PUT", "DELETE"])
def test_varian_namespace_cadangan_metode_lain_404_bukan_405(method):
    status, headers, body = _request("//api/onus", method)
    assert status == 404, (method, status, body[:80])
    assert json.loads(body) == {"detail": "Not found"}


def test_head_varian_namespace_cadangan_404_tanpa_body():
    status, headers, body = _request("//healthz", "HEAD")
    assert status == 404
    assert body == b""


def test_bentuk_kanonis_tetap_dijawab_routing():
    # Bentuk persis yang sudah ditutup putaran 493/99 tidak
    # berubah: path API hantu dan dokumentasi tetap 404 JSON.
    for path in ["/api/ghost", "/docs", "/healthz/anything"]:
        status, _headers, body = _request(path)
        assert status == 404, (path, status)
        assert json.loads(body) == {"detail": "Not found"}


@pytest.mark.skipif(not main.FRONTEND_DIST.is_dir(),
                    reason="dist frontend tidak ada di checkout ini")
@pytest.mark.parametrize("path", [
    "/login", "/apiary", "/healthzz", "//apiary",
])
def test_rute_spa_biasa_tetap_index(path):
    # Batas namespace persis segmen pertama hasil normalisasi:
    # rute SPA biasa dan nama yang hanya mirip awalan cadangan
    # tidak ikut terblokir, termasuk bentuk garis miring ganda.
    status, headers, _body = _request(path)
    assert status == 200, (path, status)
    assert headers["content-type"].startswith("text/html")
