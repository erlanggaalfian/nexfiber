"""Putaran 354 area C/D: kode fault CWMP dari ACS/perangkat.

Hanya kode CWMP 4 digit ASCII yang dikenal yang boleh menentukan
semantik retry job: 9001/9002/9004 sesaat, 9000/9003/9005-9009
deterministik. Kode tak dikenal atau malformed (digit Unicode,
angka di luar daftar CWMP, struktur/objek, teks bebas) adalah
keadaan tidak diketahui: sesaat (job di-retry), bukan penolakan
deterministik permanen, dan teks mentahnya tidak boleh diekokan ke
pesan galat/fault_code (bisa membawa kredensial atau teks raksasa
dari pohon ACS rusak).
"""

import httpx
import pytest

from app.services import genieacs_service as acs


def _client(handler) -> acs.GenieAcsClient:
    return acs.GenieAcsClient(
        "http://127.0.0.1:7559", transport=httpx.MockTransport(handler))


def _fault_handler(code, message="fault"):
    def handler(request):
        if request.method == "GET" and request.url.path.startswith("/faults"):
            return httpx.Response(200, json=[{
                "_id": "dev1:task_t1", "code": code, "message": message}])
        if request.method == "GET":
            return httpx.Response(200, json=[])
        return httpx.Response(202, json={
            "_id": "t1", "name": "setParameterValues", "device": "dev1"})

    return handler


async def _fault_exc(code, message="fault"):
    with pytest.raises(acs.AcsError) as excinfo:
        await _client(_fault_handler(code, message)).set_params(
            "dev1", {"InternetGatewayDevice.X": ("v", "xsd:string")})
    return excinfo.value


@pytest.mark.asyncio
@pytest.mark.parametrize("code", [
    "٩٠٠٧",          # digit Arab-Indic: isdigit() True, bukan CWMP
    "⁹⁰⁰⁷",          # superscript: isdigit() True
    "1234",          # angka di luar daftar kode CWMP yang dikenal
    "90070",         # lima digit, bukan kode CWMP
    "09007",         # nol di depan, bukan bentuk kanonis
])
async def test_kode_fault_tak_dikenal_sesaat_bukan_permanen(code):
    exc = await _fault_exc(code)
    assert exc.transient is True


@pytest.mark.asyncio
@pytest.mark.parametrize("code", [
    {"password": "rahasia-354"},
    ["password=rahasia-354"],
    "password=rahasia-354",
    "9" * 5000,
    True,
])
async def test_kode_fault_malformed_tidak_diekokan(code):
    exc = await _fault_exc(code)
    assert exc.transient is True
    assert exc.fault_code is None
    assert "rahasia-354" not in str(exc)
    assert len(str(exc)) < 500


@pytest.mark.asyncio
@pytest.mark.parametrize("code,transient", [
    ("9000", False), ("9001", True), ("9002", True), ("9003", False),
    ("9004", True), ("9005", False), ("9006", False), ("9007", False),
    ("9008", False), ("9009", False),
    (9007, False),   # ACS bisa menjawab code sebagai int
    (" 9007 ", False),
])
async def test_kode_fault_cwmp_dikenal_semantik_tetap(code, transient):
    exc = await _fault_exc(code)
    assert exc.transient is transient
    assert exc.fault_code == str(code).strip()
