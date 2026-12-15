"""Putaran 454 backend A/B: query asing pada /healthz.

UnknownQueryParamMiddleware hanya menilai path /api/, jadi
parameter query tak dikenal pada /healthz dibuang diam-diam
dan healthz menjawab status DB seolah parameter itu tidak
dikirim. Gerbang saudaranya UnexpectedBodyMiddleware sudah
mencakup /healthz sejak putaran 338 dengan alasan yang sama
(rute GET tanpa body/parameter di luar /api/), tetapi gerbang
query tertinggal: kelas ambiguitas yang sama (A157-3 query
tak dikenal, A335-1 query duplikat) menjawab berbeda hanya
karena path-nya di luar /api/. /healthz tidak mendeklarasikan
parameter query apa pun, jadi query apa pun di sana asing.
"""

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.core.db import get_db
from app.main import app

client = TestClient(app, raise_server_exceptions=False)


class _OkDb:
    """Sesi palsu healthz, pola test_round338_ab: tes ini
    menilai gerbang query, bukan DB."""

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


def test_a454_healthz_query_tak_dikenal_422(healthz_db_palsu):
    r = client.get("/healthz?x=1")
    assert r.status_code == 422
    assert r.json() == {"detail": "Unknown query parameter: x"}


def test_a454_healthz_query_duplikat_422(healthz_db_palsu):
    # Duplikat nama asing tetap satu penolakan 422 yang sama,
    # bukan lolos karena namanya tidak dikenal gerbang.
    r = client.get("/healthz?x=1&x=2")
    assert r.status_code == 422
    assert "Unknown query parameter: x" in r.json()["detail"]


def test_a454_head_healthz_query_tak_dikenal_422(healthz_db_palsu):
    # HEAD ditulis ulang menjadi GET oleh HeadMiddleware
    # sebelum gerbang query, jadi perlakuannya sama persis
    # minus body (pola A338-2).
    r = client.head("/healthz?x=1")
    assert r.status_code == 422
    assert r.content == b""


def test_a454_healthz_tanpa_query_tetap_200(healthz_db_palsu):
    r = client.get("/healthz")
    assert r.status_code == 200
    assert r.json() == {"status": "ok", "db": True}
