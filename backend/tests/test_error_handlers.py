"""Handler galat HTTP: bug pemrograman = 500 tercatat, not 422 tersamar.

Audit 2026-12-03 menemukan handler global lama memetakan ValueError,
KeyError, dan TypeError ke 422 tanpa logging, sehingga bug seperti
subscript None tampil ke klien sebagai "input is invalid" dan hilang
tanpa jejak. Kini only galat validasi yang disengaja (ValidationError
Pydantic, CommandValidationError) yang menjadi 422; sisanya 500 dengan
traceback di log server.
"""

import logging

import pytest
from fastapi import APIRouter
from httpx import ASGITransport, AsyncClient
from pydantic import BaseModel

from app.core.exceptions import NotSupportedError, TooManyRequestsError
from app.drivers.errors import CommandValidationError
from app.main import app


class _Probe(BaseModel):
    vlan: int


# Rute probe disisipkan di depan daftar rute aplikasi: catch-all SPA di
# main.py terdaftar lebih dulu dan akan menelan path apa pun yang
# didaftarkan sesudahnya.
_probe = APIRouter()


@_probe.get("/__test__/type-error")
async def _type_error():
    return None["bug"]  # TypeError: bug pemrograman


@_probe.get("/__test__/value-error")
async def _value_error():
    raise ValueError("bug polos di kode internal")


@_probe.get("/__test__/key-error")
async def _key_error():
    return {}["kunci-hilang"]


@_probe.get("/__test__/command-validation")
async def _command_validation():
    raise CommandValidationError("VLAN 9999 di luar rentang 1-4094")


@_probe.get("/__test__/pydantic-validation")
async def _pydantic_validation():
    _Probe(vlan="bukan-angka")  # ValidationError Pydantic


@_probe.get("/__test__/not-supported")
async def _not_supported():
    raise NotSupportedError("sintaks belum terbukti di device")


@_probe.get("/__test__/cooldown")
async def _cooldown():
    raise TooManyRequestsError("baru saja gagal; try again in 12 seconds",
                               headers={"Retry-After": "12"})


app.router.routes[0:0] = _probe.routes


@pytest.fixture
async def client():
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        yield c


@pytest.mark.parametrize("path", ["/__test__/type-error", "/__test__/value-error",
                                  "/__test__/key-error"])
async def test_programming_bug_is_500_and_logged(client, caplog, path):
    with caplog.at_level(logging.ERROR, logger="nexfiber.api"):
        response = await client.get(path)
    assert response.status_code == 500
    assert response.json() == {"detail": "Internal server error"}
    # Traceback tercatat di log server (exc_info), tidak bocor ke klien.
    assert any(r.exc_info for r in caplog.records if r.name == "nexfiber.api")
    assert "bug" not in response.text


async def test_command_validation_error_is_422(client):
    response = await client.get("/__test__/command-validation")
    assert response.status_code == 422
    assert "VLAN 9999" in response.json()["detail"]


async def test_pydantic_validation_error_is_422(client):
    response = await client.get("/__test__/pydantic-validation")
    assert response.status_code == 422
    assert response.json()["detail"]


async def test_healthz_still_ok(client):
    # Putaran 169: healthz membuktikan DB menjawab SELECT 1 dan
    # melaporkan db=true; badan lama {"status": "ok"} saja
    # menyembunyikan PostgreSQL yang mati dari gerbang deploy.
    # Sesi DB di-stub: fixture client memakai app asli tanpa
    # override, dan DB lingkungan tes tidak terjangkau.
    from app.core.db import get_db

    class _OkDb:
        async def execute(self, _stmt):
            return None

    async def _fake_db():
        yield _OkDb()

    app.dependency_overrides[get_db] = _fake_db
    try:
        response = await client.get("/healthz")
    finally:
        app.dependency_overrides.pop(get_db, None)
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "db": True}


async def test_not_supported_is_501_with_global_error_shape(client):
    """Kemampuan tanpa sintaks terbukti: 501 bentuk galat global
    {"detail": ...}, sama seperti galat domain lain."""
    response = await client.get("/__test__/not-supported")
    assert response.status_code == 501
    assert response.json() == {"detail": "sintaks belum terbukti di device"}


async def test_cooldown_is_429_with_retry_after_header(client):
    response = await client.get("/__test__/cooldown")
    assert response.status_code == 429
    assert response.headers["retry-after"] == "12"
    assert "12 seconds" in response.json()["detail"]


async def test_action_501_keeps_action_result_shape(client, monkeypatch):
    """POST actions/{kind} mempertahankan kontrak ActionResult pada
    501: frontend membaca field yang sama on jalur sukses dan gagal,
    jadi penyeragaman ke bentuk global saja akan memutus kontrak."""
    from types import SimpleNamespace

    from app.core.db import get_db
    from app.core.deps import get_current_user
    from app.services import onu_action_service

    async def _fake_onu_and_pon(db, onu_id, user):
        # ONU dalam cakupan: 501 kind tak didukung baru dijawab sesudah
        # cakupan lolos (R10-3); di luar cakupan jawabannya 404.
        return (SimpleNamespace(id=5, olt_id=31, onu_index=7),
                SimpleNamespace(slot=6, port=1))

    async def _fake_db():
        yield SimpleNamespace()

    monkeypatch.setattr(onu_action_service, "_onu_and_pon", _fake_onu_and_pon)
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
        id=1, role="admin")
    app.dependency_overrides[get_db] = _fake_db
    try:
        response = await client.post("/api/onus/5/actions/iptv", json={})
    finally:
        app.dependency_overrides.pop(get_current_user, None)
        app.dependency_overrides.pop(get_db, None)
    assert response.status_code == 501
    body = response.json()
    assert body["ok"] is False
    assert body["executed"] is False
    assert body["commands"] == []
    assert "IPTV" in body["detail"]


async def test_refresh_ip_501_uses_global_error_shape(client, monkeypatch):
    """refresh-ip not endpoint ActionResult: 501-nya bentuk galat
    global {"detail": ...} seperti galat domain lain."""
    from types import SimpleNamespace

    from app.core.db import get_db
    from app.core.deps import get_current_user
    from app.services import onu_action_service

    async def _fake_onu_and_pon(db, onu_id, user):
        return (SimpleNamespace(id=5, olt_id=31, onu_index=7),
                SimpleNamespace(slot=6, port=1))

    class _Db:
        async def get(self, model, key):
            return SimpleNamespace(vendor="cdata")

    async def _fake_db():
        yield _Db()

    monkeypatch.setattr(onu_action_service, "_onu_and_pon", _fake_onu_and_pon)
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
        id=1, role="admin")
    app.dependency_overrides[get_db] = _fake_db
    try:
        response = await client.post("/api/onus/5/refresh-ip")
    finally:
        app.dependency_overrides.pop(get_current_user, None)
        app.dependency_overrides.pop(get_db, None)
    assert response.status_code == 501
    assert "cdata" in response.json()["detail"]
