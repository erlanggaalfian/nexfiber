"""Putaran 569 A: respons galat API wajib no-store seperti suksesnya.

Semua GET terautentikasi yang sukses membawa Cache-Control:
no-store (pola A253-1), tetapi respons galatnya tidak: handler
pengecualian global dan gerbang middleware membangun JSONResponse
baru sehingga header yang dipasang handler rute hilang, dan
404/405 termasuk status yang boleh di-cache heuristik menurut
RFC 9110. Galat 404 di luar scope, 409 berisi active_job_id, dan
429 lockout karena itu bisa tertahan cache perantara/browser dan
disajikan basi, padahal jawaban sukses permukaan yang sama
dilarang disimpan. /healthz juga tanpa header: status kesehatan
basi dari cache membuat pemantau mengira DB sehat.
"""

from types import SimpleNamespace

from fastapi.testclient import TestClient

from app.core.db import get_db
from app.core.exceptions import AppError
from app.main import app, app_error_handler

client = TestClient(app, raise_server_exceptions=False)


class _OkDb:
    async def execute(self, _stmt):
        return SimpleNamespace()

    async def rollback(self):
        return None


def test_error_responses_are_no_store():
    cases = [
        # 401 dependency auth (token absen).
        client.get("/api/olts"),
        # 404 catch-all API dan 405 metode salah.
        client.get("/api/tidak-ada"),
        client.put("/api/auth/login"),
        # 422 validasi skema FastAPI.
        client.post("/api/auth/login", json={"username": "a"}),
        # 422 gerbang query tak dikenal (middleware).
        client.get("/api/olts?bogus=1",
                   headers={"Authorization": "Bearer x"}),
        # 422 gerbang kunci JSON duplikat (middleware).
        client.post("/api/auth/login",
                    content=b'{"username":"a","username":"b",'
                            b'"password":"x"}',
                    headers={"Authorization": "Bearer x",
                             "Content-Type": "application/json"}),
        # 422 gerbang body tak terduga (middleware).
        client.post("/api/olts/1/test",
                    json={"serial_number": "LAIN"},
                    headers={"Authorization": "Bearer x"}),
    ]
    assert [r.status_code for r in cases] == [
        401, 404, 405, 422, 422, 422, 422]
    for response in cases:
        assert response.headers.get("cache-control") == "no-store", (
            response.status_code, dict(response.headers))


def test_healthz_is_no_store():
    async def fake_db():
        yield _OkDb()

    app.dependency_overrides[get_db] = fake_db
    try:
        response = client.get("/healthz")
    finally:
        app.dependency_overrides.pop(get_db, None)
    assert response.status_code == 200
    assert response.headers.get("cache-control") == "no-store"


async def test_app_error_keeps_retry_after_and_adds_no_store():
    exc = AppError("slow down", headers={"Retry-After": "7"})
    exc.status_code = 429
    response = await app_error_handler(SimpleNamespace(), exc)
    assert response.status_code == 429
    assert response.headers["retry-after"] == "7"
    assert response.headers["cache-control"] == "no-store"
