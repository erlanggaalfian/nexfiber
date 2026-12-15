"""Putaran 338 backend A/B: body GET dan HEAD.

A338-1: UnexpectedBodyMiddleware hanya menilai POST/PUT/
PATCH/DELETE, jadi body pada GET dibuang diam-diam: klien
yang mengirim filter/target di body GET menerima jawaban
tanpa saringan seolah body-nya dihormati, kelas yang sama
dengan body asing putaran 274 dan query tak dikenal 157.

A338-2: HEAD pada rute GET menjawab 405 Allow: GET. FastAPI
mendaftarkan rute GET tanpa HEAD, dan catch-all api_not_found
menelan HEAD menjadi 405, sehingga pemantau kesehatan dan
klien HTTP standar yang memakai HEAD (semantik RFC 9110:
sama seperti GET tanpa body) mengira endpoint tidak
mendukungnya padahal GET-nya ada. Allow pada 405 rute GET
juga tidak menyebut HEAD.
"""

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.core.db import get_db
from app.main import app

client = TestClient(app, raise_server_exceptions=False)
JSON = {"content-type": "application/json"}


class _OkDb:
    """Sesi palsu healthz (putaran 340 F340-1): tes HEAD/body
    kosong di berkas ini menilai semantik HTTP, bukan DB, dan
    perilaku DB healthz sudah dipin satuan putaran 169.
    Menembak DB nyata lewat TestClient tanpa konteks membuat
    tiap request ber-event-loop portal baru sedangkan koneksi
    pool asyncpg terikat loop sebelumnya, sehingga tes ini
    flake "event loop closed" bergantung urutan suite."""

    async def execute(self, _stmt):
        return SimpleNamespace()

    async def rollback(self):
        return None


@pytest.fixture
def healthz_db_palsu():
    async def _fake_db():
        yield _OkDb()

    app.dependency_overrides[get_db] = _fake_db
    yield
    app.dependency_overrides.pop(get_db, None)


# --- A338-1: body pada GET ------------------------------------


def test_a338_get_body_publik_422():
    r = client.request("GET", "/api/auth/setup",
                       content=b'{"username": "lain"}', headers=JSON)
    assert r.status_code == 422
    assert r.json() == {
        "detail": "Request body is not accepted by this endpoint"}


def test_a338_get_body_healthz_422():
    r = client.request("GET", "/healthz",
                       content=b'{"x": 1}', headers=JSON)
    assert r.status_code == 422


def test_a338_get_body_kosong_tetap_lolos(healthz_db_palsu):
    # {} kosong semantik tetap diteruskan seperti metode lain:
    # healthz menjawab status DB-nya sendiri, bukan 422.
    r = client.request("GET", "/healthz", content=b"{}", headers=JSON)
    assert r.status_code == 200
    assert r.json() == {"status": "ok", "db": True}


def test_a338_get_body_rute_auth_urutan_auth():
    # Tanpa header Authorization, 401 tetap menang (pola
    # gerbang query/body lama); dengan header, body asing
    # dijawab 422 sebelum token dinilai.
    r = client.request("GET", "/api/system/status",
                       content=b'{"x": 1}', headers=JSON)
    assert r.status_code == 401
    r = client.request(
        "GET", "/api/system/status", content=b'{"x": 1}',
        headers={**JSON, "Authorization": "Bearer token-uji"})
    assert r.status_code == 422


# --- A338-2: HEAD pada rute GET -------------------------------


def test_a338_head_healthz_sama_get_tanpa_body(healthz_db_palsu):
    get = client.get("/healthz")
    head = client.head("/healthz")
    assert get.status_code == 200
    assert head.status_code == get.status_code
    assert head.content == b""
    assert int(head.headers["content-length"]) == len(get.content)


def test_a338_head_rute_auth_401_tanpa_body():
    get = client.get("/api/system/status")
    head = client.head("/api/system/status")
    assert head.status_code == 401 == get.status_code
    assert head.content == b""
    assert head.headers["www-authenticate"] == "Bearer"
    assert int(head.headers["content-length"]) == len(get.content)


def test_a338_head_path_hantu_404_tanpa_body():
    head = client.head("/api/tidak-ada-338")
    assert head.status_code == 404
    assert head.content == b""


def test_a338_head_rute_post_saja_405_allow_tanpa_head():
    head = client.head("/api/auth/login")
    assert head.status_code == 405
    assert head.content == b""
    allow = {m.strip() for m in head.headers["allow"].split(",")}
    assert "POST" in allow
    assert "HEAD" not in allow and "GET" not in allow


def test_a338_allow_405_rute_get_menyebut_head():
    r = client.put("/api/onus")
    assert r.status_code == 405
    allow = {m.strip() for m in r.headers["allow"].split(",")}
    assert {"GET", "HEAD"} <= allow


def test_a338_head_body_asing_422_tanpa_body():
    head = client.request(
        "HEAD", "/api/system/status", content=b'{"x": 1}',
        headers={**JSON, "Authorization": "Bearer token-uji"})
    assert head.status_code == 422
    assert head.content == b""


def test_a338_trace_405_allow_menyebut_head():
    # TRACE tidak ada di daftar metode catch-all lama, jadi
    # 405-nya dijawab Starlette dari metode rute mentah
    # (Allow: GET tanpa HEAD), tidak konsisten dengan 405
    # metode lain sesudah A338-2.
    r = client.request("TRACE", "/api/onus")
    assert r.status_code == 405
    allow = {m.strip() for m in r.headers["allow"].split(",")}
    assert {"GET", "HEAD"} <= allow
    assert client.request("TRACE", "/api/tidak-ada-338").status_code == 404


def test_a338_head_stream_sse_tetap_405():
    # Stream SSE tidak pernah dimulai oleh HEAD: rute stream
    # dikecualikan dari penulisan ulang HEAD->GET supaya
    # pemantau tidak membuka stream yang menggantung dan
    # token sekali pakai tidak ikut terkonsumsi.
    head = client.head("/api/stream/jobs")
    assert head.status_code == 405
