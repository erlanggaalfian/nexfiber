"""Putaran 617 backend: index.html langsung wajib no-cache juga.

Rute SPA menjawab index.html dengan Cache-Control no-cache supaya
browser merevalidasi tiap muat dan tidak menjalankan bundel basi
sesudah deploy. Tetapi GET /index.html cocok dengan cabang berkas
nyata di dist dan dikembalikan FileResponse polos tanpa header
itu, jadi browser boleh menyimpan heuristik salinan lama penunjuk
bundel lama. Berkas statis lain (ikon) tidak ikut berubah.
"""

import pytest

from app import main as main_module
from app.main import app


async def _get(path: str):
    scope = {"type": "http", "http_version": "1.1", "method": "GET",
             "scheme": "http", "path": path, "raw_path": path.encode(),
             "query_string": b"", "root_path": "", "headers": [],
             "client": ("t", 1), "server": ("t", 80)}
    sent: list[dict] = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        sent.append(message)

    await app(scope, receive, send)
    start = next(m for m in sent if m["type"] == "http.response.start")
    body = b"".join(m.get("body", b"") for m in sent
                    if m["type"] == "http.response.body")
    headers = {k.decode().lower(): v.decode()
               for k, v in start.get("headers") or []}
    return start["status"], headers, body


def _dist(tmp_path, monkeypatch):
    if not any(getattr(r, "path", None) == "/{full_path:path}"
               for r in app.routes):
        pytest.skip("frontend/dist tidak ada saat import, rute SPA "
                    "tidak terdaftar")
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("SPA-INDEX-617")
    (dist / "icon.svg").write_text("<svg>sah</svg>")
    monkeypatch.setattr(main_module, "FRONTEND_DIST", dist)
    return dist


async def test_index_html_langsung_no_cache(tmp_path, monkeypatch):
    _dist(tmp_path, monkeypatch)
    status, headers, body = await _get("/index.html")
    assert status == 200
    assert b"SPA-INDEX-617" in body
    assert headers.get("cache-control") == "no-cache"


async def test_rute_spa_tetap_no_cache(tmp_path, monkeypatch):
    _dist(tmp_path, monkeypatch)
    status, headers, body = await _get("/configured")
    assert status == 200
    assert b"SPA-INDEX-617" in body
    assert headers.get("cache-control") == "no-cache"


async def test_berkas_statis_lain_tidak_ikut_no_cache(tmp_path, monkeypatch):
    _dist(tmp_path, monkeypatch)
    status, headers, body = await _get("/icon.svg")
    assert status == 200
    assert b"sah" in body
    assert headers.get("cache-control") != "no-cache"
