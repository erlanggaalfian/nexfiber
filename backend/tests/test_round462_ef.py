"""Putaran 462 backend E/F: indeks kandidat rute middleware.

Cache rute cocok putaran 340 berkunci path persis, jadi path
berparameter yang selalu berganti (detail ONU per serial, status
job per id) tidak pernah hit: tiap request memindai linear 162
rute dengan regex route.matches (terukur lokal 54-67 us untuk
path ber-serial/id, 154 us path hantu), dan 512 path berbeda
mengosongkan cache utuh termasuk rute statis panas
(dashboard/Configured). Gerbang body memanggil _matched_route
pada tiap request API, jadi biaya itu dibayar semua polling.

Perbaikan: kandidat rute diindeks per (metode, jumlah segmen,
segmen sumber daya) dan hanya kandidat itu (maks belasan) yang
dinilai route.matches dalam urutan rute asli; rute berkonverter
:path dan rute berparameter pada segmen sumber daya selalu ikut
dinilai. Hasil pencocokan wajib identik pindai penuh lama.
"""

from fastapi.routing import APIRoute
from starlette.routing import Match

from app import main


def _scope(method: str, path: str) -> dict:
    return {"type": "http", "method": method, "path": path,
            "headers": [], "query_string": b""}


def _brute_force(scope):
    """Pindai penuh bentuk lama sebagai rujukan kesetaraan."""
    for route in main.app.routes:
        if not isinstance(route, APIRoute):
            continue
        if route.endpoint is main.api_not_found:
            continue
        if not route.path.startswith("/api/"):
            continue
        match, _child = route.matches(scope)
        if match is Match.FULL:
            return route
    return None


def test_e462_path_berparameter_tidak_memindai_semua_rute(monkeypatch):
    calls = {"n": 0}
    real_matches = APIRoute.matches

    def counting(self, scope):
        calls["n"] += 1
        return real_matches(self, scope)

    monkeypatch.setattr(APIRoute, "matches", counting)
    main._MATCHED_ROUTE_CACHE.clear()
    # Serial berganti tiap request: cache path persis tidak
    # pernah hit, jadi kandidat yang dinilai harus sedikit.
    for i in range(20):
        calls["n"] = 0
        route = main._matched_route(
            _scope("GET", f"/api/onus/HWTC{i:08d}"))
        assert route is not None and route.path == "/api/onus/{serial}"
        assert calls["n"] <= 20, (
            f"path ber-serial menilai {calls['n']} rute")
    calls["n"] = 0
    assert main._matched_route(
        _scope("GET", "/api/hantu-462")) is None
    assert calls["n"] <= 20, (
        f"path hantu menilai {calls['n']} rute")


def test_e462_hasil_identik_pindai_penuh():
    cases = [
        ("GET", "/api/onus"),
        ("GET", "/api/onus/HWTC12345678"),
        ("PUT", "/api/onus"),
        ("GET", "/api/jobs/123456"),
        ("POST", "/api/jobs/123456/cancel"),
        ("GET", "/api/settings/tr069/devices"),
        ("GET", "/api/dashboard/summary"),
        ("GET", "/api/hantu-462"),
        ("GET", "/api/onus/"),
        # Rute berkonverter :path tetap ditemukan, metode salah
        # tetap tidak cocok penuh.
        ("POST", "/api/olts/3/interfaces/eth0/1/config"),
        ("GET", "/api/olts/3/interfaces/eth0/1/config"),
        ("HEAD", "/api/onus"),
    ]
    for method, path in cases:
        scope = _scope(method, path)
        expected = _brute_force(scope)
        main._MATCHED_ROUTE_CACHE.clear()
        got = main._matched_route(scope)
        assert got is expected, (method, path, got, expected)
