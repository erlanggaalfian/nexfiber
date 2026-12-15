"""Putaran 498 backend E/F: api_not_found memakai indeks kandidat rute.

Indeks kandidat rute putaran 462 hanya dipakai gerbang middleware
(_matched_route): catch-all api_not_found yang menjawab 404/405
path hantu dan metode salah masih memindai linear seluruh rute
dengan route.matches per request (terukur lokal 159 panggilan
matches untuk tiap kasus di bawah), padahal kandidat parsialnya
(path cocok, metode tidak) adalah ember yang sama dengan jumlah
segmen dan segmen sumber daya yang sama untuk metode apa pun,
ditambah rute liar. Pemindai eksternal yang menghantam path
hantu/salah metode membayar pindaian penuh itu di tiap request.

Perbaikan: pemilihan kandidat satu definisi untuk _matched_route
dan api_not_found; hasil 404/405 + header Allow wajib identik
pindai penuh lama, termasuk metode di luar daftar cadangan
catch-all (CONNECT/FOO: catch-all sendiri cocok parsial) dan
rute liar berkonverter :path.
"""

import asyncio

from fastapi.routing import APIRoute
from starlette.requests import Request
from starlette.routing import Match

from app import main


def _request(method: str, path: str) -> Request:
    return Request({
        "type": "http", "method": method, "path": path,
        "headers": [], "query_string": b"", "app": main.app,
    })


def _answer(method: str, path: str) -> tuple[int, str | None]:
    response = asyncio.run(main.api_not_found(_request(method, path)))
    return response.status_code, response.headers.get("allow")


def _brute_force(method: str, path: str) -> tuple[int, str | None]:
    """Pindai penuh bentuk lama sebagai rujukan kesetaraan."""
    scope = _request(method, path).scope
    allowed: set[str] = set()
    for route in main.app.routes:
        if not getattr(route, "path", "").startswith("/api/"):
            continue
        match, _ = route.matches(scope)
        if match == Match.PARTIAL:
            allowed |= set(getattr(route, "methods", None) or ())
    if allowed:
        if "GET" in allowed:
            allowed.add("HEAD")
        return 405, ", ".join(sorted(allowed))
    return 404, None


def test_e498_api_not_found_tidak_memindai_semua_rute(monkeypatch):
    calls = {"n": 0}
    real_matches = APIRoute.matches

    def counting(self, scope):
        calls["n"] += 1
        return real_matches(self, scope)

    monkeypatch.setattr(APIRoute, "matches", counting)
    cases = [
        ("GET", "/api/hantu-498", (404, None)),
        ("PUT", "/api/onus", (405, "GET, HEAD")),
        ("DELETE", "/api/dashboard", (405, "GET, HEAD")),
        ("POST", "/api/onus/HWTC12345678",
         (405, "DELETE, GET, HEAD")),
    ]
    for method, path, expected in cases:
        calls["n"] = 0
        assert _answer(method, path) == expected
        assert calls["n"] <= 20, (
            f"{method} {path} menilai {calls['n']} rute")


def test_e498_hasil_identik_pindai_penuh():
    cases = [
        ("GET", "/api/hantu-498"),
        ("PUT", "/api/onus"),
        ("DELETE", "/api/dashboard"),
        ("POST", "/api/onus/HWTC12345678"),
        ("PUT", "/api/jobs/123456/cancel"),
        # Rute liar :path (interfaces config POST saja).
        ("PUT", "/api/olts/1/interfaces/eth0/1/config"),
        ("GET", "/api/olts/1/interfaces/eth0/1/config"),
        # Metode di luar daftar cadangan catch-all: catch-all
        # /api/{full_path:path} sendiri cocok parsial.
        ("CONNECT", "/api/hantu-498"),
        ("FOO", "/api/onus"),
        ("CONNECT", "/api"),
        ("CONNECT", "/api/"),
        ("TRACE", "/api/onus"),
        ("OPTIONS", "/api/onus"),
        ("GET", "/api"),
        ("GET", "/api/"),
        ("DELETE", "/healthz/ekstra"),
        ("DELETE", "/docs"),
        ("DELETE", "/openapi.json/ekstra"),
    ]
    for method, path in cases:
        assert _answer(method, path) == _brute_force(method, path), (
            f"{method} {path}")
