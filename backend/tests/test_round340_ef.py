"""Putaran 340 backend E/F.

E340-1: gerbang middleware (body tak terduga selalu, query tak
dikenal bila ada query string) memanggil _matched_route pada
tiap request API: pindaian linear 162 rute dengan regex
route.matches per rute sampai cocok (terukur 42-143 us per
panggilan), lalu _allowed_query_params dan _route_requires_auth
menghitung ulang himpunan parameter dan pohon dependensi rute
yang sama pada tiap request. Rute tidak berubah sesudah startup,
jadi hasil ketiganya di-cache terbatas: kunci rute cocok
(jumlah rute, metode, path) berplafon 512 entri (path ber-id
berganti terus, cache dibersihkan utuh saat penuh), parameter
query dan kebutuhan auth per objek rute.

F340-1: flake test_a338_head_healthz (event loop closed di HEAD
bersih, putaran 339). Tes itu menembak /healthz dua kali lewat
TestClient tanpa konteks: tiap request membuat event loop
portal baru, sedangkan koneksi pool asyncpg terikat loop
request/tes sebelumnya, jadi GET atau HEAD sesekali meledak
RuntimeError loop tertutup bergantung urutan suite. Semantik
HEAD tidak butuh DB nyata (perilaku DB healthz sudah dipin
satuan putaran 169), jadi tes 338 kini meng-override get_db
dengan sesi palsu dan menegaskan 200 persis. Pin di sini
mengunci bentuk override itu: dua request, dua execute palsu,
status dan Content-Length HEAD sama dengan GET.
"""

from types import SimpleNamespace

from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from app import main
from app.core.db import get_db
from app.main import app


def _scope(method: str, path: str) -> dict:
    return {"type": "http", "method": method, "path": path,
            "headers": [], "query_string": b""}


def test_e340_matched_route_kedua_tanpa_pindai_ulang(monkeypatch):
    calls = {"n": 0}
    real_matches = APIRoute.matches

    def counting(self, scope):
        calls["n"] += 1
        return real_matches(self, scope)

    monkeypatch.setattr(APIRoute, "matches", counting)
    # Cache bisa sudah hangat dari tes sebelumnya dalam suite
    # penuh: kosongkan supaya panggilan pertama benar memindai.
    getattr(main, "_MATCHED_ROUTE_CACHE", {}).clear()
    scope = _scope("GET", "/api/onus")
    first = main._matched_route(scope)
    assert first is not None and first.path == "/api/onus"
    scanned = calls["n"]
    assert scanned > 1
    second = main._matched_route(scope)
    assert second is first
    assert calls["n"] == scanned, (
        "panggilan kedua scope sama masih memindai rute")


def test_e340_matched_route_cache_berplafon_dan_jujur():
    # Path hantu tetap None dan path ber-id tetap rute paramnya,
    # sesudah cache terisi ratusan path berbeda ukurannya
    # tidak melewati plafon.
    for i in range(600):
        assert main._matched_route(
            _scope("GET", f"/api/hantu-340-{i}")) is None
    cache = getattr(main, "_MATCHED_ROUTE_CACHE", {})
    assert 0 < len(cache) <= 512
    route = main._matched_route(_scope("GET", "/api/onus/SERIAL340"))
    assert route is not None and route.path == "/api/onus/{serial}"
    # Metode salah pada path nyata tetap tidak cocok penuh.
    assert main._matched_route(_scope("PUT", "/api/onus")) is None


def test_e340_allowed_query_params_tetap_sama():
    kinds = main._allowed_query_params(_scope("GET", "/api/onus"))
    assert kinds is not None
    allowed, multi = kinds
    assert "page" in allowed and "page" not in multi
    assert "vlan_id" in multi
    again = main._allowed_query_params(_scope("GET", "/api/onus"))
    assert again == kinds
    assert main._allowed_query_params(
        _scope("GET", "/api/hantu-340")) is None


class _OkDb:
    def __init__(self):
        self.executes = 0

    async def execute(self, _stmt):
        self.executes += 1
        return SimpleNamespace()

    async def rollback(self):
        return None


def test_f340_head_healthz_db_palsu_dua_request():
    fake = _OkDb()

    async def _fake_db():
        yield fake

    app.dependency_overrides[get_db] = _fake_db
    try:
        client = TestClient(app, raise_server_exceptions=False)
        get = client.get("/healthz")
        head = client.head("/healthz")
    finally:
        app.dependency_overrides.pop(get_db, None)
    assert get.status_code == 200
    assert get.json() == {"status": "ok", "db": True}
    assert head.status_code == 200
    assert head.content == b""
    assert int(head.headers["content-length"]) == len(get.content)
    assert fake.executes == 2
