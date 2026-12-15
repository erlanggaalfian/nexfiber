"""Putaran 501 backend E/F: kandidat rute metode-apa-pun tanpa pindai ember.

Indeks kandidat rute putaran 462/498 mengemberkan rute per
(metode, jumlah segmen, segmen sumber daya). Jalur metode persis
(_matched_route) mengambil embernya langsung, tetapi jalur
metode apa pun (api_not_found: path hantu dan metode salah)
masih mengiterasi seluruh dict ember (96 ember terukur) untuk
menemukan ember berjumlah segmen + sumber daya yang sama, lalu
mendedupe dan mengurutkan ulang hasilnya pada tiap request
hantu/salah metode (terukur lokal 10-12 us per panggilan
_route_candidates, melawan 1-2,6 us jalur metode persis).

Perbaikan: indeks yang sama juga memuat ember bentuk
(jumlah segmen, sumber daya) yang sudah didedupe per posisi
dan terurut posisi asli, dibangun sekali bersama indeks;
_route_candidates metode apa pun mengambilnya langsung.
Kandidat dan jawaban 404/405 + Allow wajib identik bentuk lama.
"""

import asyncio

from starlette.requests import Request
from starlette.routing import Match

from app import main


class _CountingBuckets(dict):
    """Dict ember yang menghitung iterasi items()-nya."""

    def __init__(self, source):
        super().__init__(source)
        self.items_calls = 0

    def items(self):
        self.items_calls += 1
        return super().items()


def test_e501_kandidat_metode_apa_pun_tidak_memindai_ember(monkeypatch):
    cached = list(main._route_index())
    counting = _CountingBuckets(cached[0])
    cached[0] = counting
    monkeypatch.setitem(
        main._ROUTE_INDEX_CACHE, len(main.app.routes), tuple(cached))

    for path in ("/api/hantu-501", "/api/onus", "/api/onus/HWTC12345678"):
        candidates = main._route_candidates(path)
        assert candidates, path
    assert counting.items_calls == 0, (
        f"ember dipindai {counting.items_calls} kali untuk "
        "kandidat metode apa pun")


def _request(method: str, path: str) -> Request:
    return Request({
        "type": "http", "method": method, "path": path,
        "headers": [], "query_string": b"", "app": main.app,
    })


def _answer(method: str, path: str) -> tuple[int, str | None]:
    response = asyncio.run(main.api_not_found(_request(method, path)))
    return response.status_code, response.headers.get("allow")


def _brute_force(method: str, path: str) -> tuple[int, str | None]:
    """Pindai penuh sebagai rujukan kesetaraan (pola putaran 498)."""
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


def test_e501_hasil_identik_pindai_penuh():
    cases = [
        ("GET", "/api/hantu-501"),
        ("PUT", "/api/onus"),
        ("DELETE", "/api/dashboard"),
        ("POST", "/api/onus/HWTC12345678"),
        ("PUT", "/api/jobs/123456/cancel"),
        ("PUT", "/api/olts/1/interfaces/eth0/1/config"),
        ("CONNECT", "/api/hantu-501"),
        ("FOO", "/api/onus"),
        ("TRACE", "/api/onus"),
        ("GET", "/api"),
        ("GET", "/api/"),
    ]
    for method, path in cases:
        assert _answer(method, path) == _brute_force(method, path), (
            f"{method} {path}")
