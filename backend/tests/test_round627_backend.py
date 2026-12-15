"""Putaran 627 backend: path statis/SPA aneh tidak boleh 500.

Catch-all SPA me-resolve full_path ke filesystem tanpa penjaga:
segmen ber-NUL (GET /%00, terdekode Starlette menjadi \\x00)
meledak ValueError di Path.resolve, segmen lebih panjang dari
batas nama berkas meledak OSError ENAMETOOLONG di is_file, dan
symlink melingkar di dist meledak RuntimeError. Semuanya rute
tak dikenal yang seharusnya dijawab index.html seperti rute SPA
lain, bukan 500 tanpa autentikasi. Mount /assets (StaticFiles)
punya lubang yang sama pada lookup_path untuk NUL: seharusnya
404 seperti aset tak dikenal lain.
"""

import os

import pytest

from app import main as main_module
from app.main import app


async def _get(path: str):
    scope = {"type": "http", "http_version": "1.1", "method": "GET",
             "scheme": "http", "path": path,
             "raw_path": path.encode("utf-8", "surrogatepass"),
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
    (dist / "index.html").write_text("SPA-INDEX-627")
    (dist / "icon.svg").write_text("<svg>sah</svg>")
    monkeypatch.setattr(main_module, "FRONTEND_DIST", dist)
    return dist


@pytest.mark.parametrize("path", ["/\x00", "/a\x00b", "/" + "a" * 300])
async def test_spa_path_aneh_dijawab_index_bukan_500(
        tmp_path, monkeypatch, path):
    _dist(tmp_path, monkeypatch)
    status, headers, body = await _get(path)
    assert status == 200
    assert b"SPA-INDEX-627" in body
    assert headers.get("cache-control") == "no-cache"


async def test_spa_symlink_melingkar_dijawab_index(tmp_path, monkeypatch):
    dist = _dist(tmp_path, monkeypatch)
    os.symlink("loop", dist / "loop")
    status, _headers, body = await _get("/loop")
    assert status == 200
    assert b"SPA-INDEX-627" in body


async def test_spa_berkas_sah_tetap_dilayani(tmp_path, monkeypatch):
    _dist(tmp_path, monkeypatch)
    status, _headers, body = await _get("/icon.svg")
    assert status == 200
    assert b"sah" in body


async def test_assets_path_nul_dijawab_404_bukan_500():
    if not any(getattr(r, "path", None) == "/assets"
               for r in app.routes):
        pytest.skip("frontend/dist tidak ada saat import, mount "
                    "/assets tidak terdaftar")
    status, _headers, _body = await _get("/assets/\x00")
    assert status == 404
