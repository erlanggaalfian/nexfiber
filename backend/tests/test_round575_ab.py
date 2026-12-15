"""Putaran 575 backend A: metode salah pada /healthz adalah 405.

Gerbang query asing (putaran 454) dan body asing (putaran 338)
mencakup /healthz sebagai rute GET tanpa parameter/body, tetapi
keduanya menilai path itu untuk metode apa pun: POST /healthz?x=1
dan POST /healthz berbodi menjawab 422 gerbang, padahal POST
/healthz polos menjawab 405 routing. Rute /api setara (POST
/api/dashboard?x=1) menjawab 405 karena gerbangnya hanya menilai
rute yang cocok penuh termasuk metode. /healthz wajib sama:
metode selain GET/HEAD adalah 405 dengan Allow menyebut GET dan
HEAD (HEAD dilayani HeadMiddleware), query/body asing pada GET
tetap 422 seperti sebelumnya.
"""

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.core.db import get_db
from app.main import app

client = TestClient(app, raise_server_exceptions=False)


class _OkDb:
    """Sesi palsu healthz, pola test_round454_ab."""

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


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE",
                                    "TRACE", "OPTIONS"])
def test_a575_healthz_metode_salah_berquery_405(healthz_db_palsu, method):
    r = client.request(method, "/healthz?x=1")
    assert r.status_code == 405
    assert r.headers.get("allow") == "GET, HEAD"
    assert r.json() == {"detail": "Method not allowed"}


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
def test_a575_healthz_metode_salah_berbody_405(healthz_db_palsu, method):
    r = client.request(method, "/healthz", json={"x": 1})
    assert r.status_code == 405
    assert r.headers.get("allow") == "GET, HEAD"
    assert r.json() == {"detail": "Method not allowed"}


def test_a575_healthz_metode_salah_polos_405(healthz_db_palsu):
    # Bentuk polos sebelumnya 405 Allow: GET dari Starlette,
    # tanpa HEAD padahal HEAD /healthz benar-benar dilayani.
    r = client.post("/healthz")
    assert r.status_code == 405
    assert r.headers.get("allow") == "GET, HEAD"


def test_a575_healthz_get_query_asing_tetap_422(healthz_db_palsu):
    r = client.get("/healthz?x=1")
    assert r.status_code == 422
    assert r.json() == {"detail": "Unknown query parameter: x"}


def test_a575_healthz_get_body_asing_tetap_422(healthz_db_palsu):
    r = client.request("GET", "/healthz", json={"x": 1})
    assert r.status_code == 422
    assert "not accepted" in r.json()["detail"]


def test_a575_healthz_head_query_asing_tetap_422(healthz_db_palsu):
    r = client.head("/healthz?x=1")
    assert r.status_code == 422
    assert r.content == b""


def test_a575_healthz_get_tetap_200(healthz_db_palsu):
    r = client.get("/healthz")
    assert r.status_code == 200
    assert r.json() == {"status": "ok", "db": True}
