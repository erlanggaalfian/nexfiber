"""Handler galat HTTP: bug pemrograman = 500 tercatat, bukan 422 tersamar.

Audit 2026-12-03 menemukan handler global lama memetakan ValueError,
KeyError, dan TypeError ke 422 tanpa logging, sehingga bug seperti
subscript None tampil ke klien sebagai "input tidak valid" dan hilang
tanpa jejak. Kini hanya galat validasi yang disengaja (ValidationError
Pydantic, CommandValidationError) yang menjadi 422; sisanya 500 dengan
traceback di log server.
"""

import logging

import pytest
from fastapi import APIRouter
from httpx import ASGITransport, AsyncClient
from pydantic import BaseModel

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
    assert response.json() == {"detail": "Kesalahan internal server"}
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
    response = await client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
