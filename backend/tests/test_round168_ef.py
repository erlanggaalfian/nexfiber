"""Putaran 168 (rotasi E kinerja + F tes).

E168-1: klien httpx GenieACS dipakai bersama per (base_url,
transport), not dibangun per permintaan. Konstruksi
httpx.AsyncClient membangun konteks SSL + bundel CA certifi,
terukur 52-98 ms per konstruksi di server produksi
(2026-12-08), sedangkan permintaan NBI loopback-nya sendiri
only hitungan ms. Bentuk lama membangun klien baru di
_request_status dan di tiap probe health(): status TR-069
membayar lima konstruksi (tiga probe + devices + faults) dan
terukur 181-243 ms hangat. Kini satu klien berpool dipakai
ulang seumur proses; timeout tetap per permintaan, base_url
tetap di klien supaya join path relatif is not berubah, dan
entri dari loop lain dibangun ulang karena pool koneksi
terikat loop pembuatnya.
"""

import asyncio

import httpx
import pytest

from app.services import genieacs_service as acs


@pytest.fixture(autouse=True)
def _clean_shared_clients():
    cache = getattr(acs, "_shared_clients", None)
    if cache is not None:
        cache.clear()
    yield
    if cache is not None:
        cache.clear()


def _counting_client_class(monkeypatch):
    """httpx.AsyncClient asli yang menghitung konstruksinya."""
    real = httpx.AsyncClient
    counter = {"n": 0}

    def factory(*args, **kwargs):
        counter["n"] += 1
        return real(*args, **kwargs)

    monkeypatch.setattr(acs.httpx, "AsyncClient", factory)
    return counter


def _ok_handler(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json=[])


@pytest.mark.asyncio
async def test_klien_bersama_satu_konstruksi_untuk_banyak_permintaan(monkeypatch):
    counter = _counting_client_class(monkeypatch)
    transport = httpx.MockTransport(_ok_handler)
    client = acs.GenieAcsClient("http://127.0.0.1:7559",
                                transport=transport)
    await client.list_devices()
    acs._devices_cache.clear()
    await client.list_devices()
    await client.faults(10)
    assert counter["n"] == 1


@pytest.mark.asyncio
async def test_klien_bersama_terpisah_per_transport_dan_base():
    t1 = httpx.MockTransport(_ok_handler)
    t2 = httpx.MockTransport(_ok_handler)
    a = acs._shared_client("http://127.0.0.1:7559", t1)
    assert acs._shared_client("http://127.0.0.1:7559", t1) is a
    assert acs._shared_client("http://127.0.0.1:7559", t2) is not a
    assert acs._shared_client("http://nbi.test:7559", t1) is not a
    assert acs._shared_client("http://127.0.0.1:7559", None) is not a


@pytest.mark.asyncio
async def test_klien_bersama_dibangun_ulang_di_loop_lain():
    transport = httpx.MockTransport(_ok_handler)
    first = acs._shared_client("http://127.0.0.1:7559", transport)

    async def _again():
        return acs._shared_client("http://127.0.0.1:7559", transport)

    # Loop tes ini still running; loop kedua dijalankan di
    # thread sendiri supaya benar-benar loop yang berbeda.
    import threading

    box = {}

    def _run():
        box["client"] = asyncio.run(_again())

    th = threading.Thread(target=_run)
    th.start()
    th.join(timeout=10)
    assert box["client"] is not first
    # Sesudah loop lain menimpa entri, loop ini membangun ulang
    # lagi, bukan memakai klien milik loop yang sudah mati.
    assert acs._shared_client("http://127.0.0.1:7559", transport) is not first


@pytest.mark.asyncio
async def test_timeout_tetap_per_permintaan():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["timeout"] = request.extensions.get("timeout")
        return httpx.Response(200, json=[])

    client = acs.GenieAcsClient(
        "http://127.0.0.1:7559",
        transport=httpx.MockTransport(handler))
    await client._request("GET", "/devices/", timeout=2.5)
    timeout = seen["timeout"]
    assert timeout is not None
    assert timeout["read"] == 2.5


@pytest.mark.asyncio
async def test_health_memakai_satu_klien_untuk_tiga_probe(monkeypatch):
    counter = _counting_client_class(monkeypatch)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "HEAD":
            port = request.url.port
            if port == 7547:
                return httpx.Response(405)
            if port == 7567:
                return httpx.Response(404)
            return httpx.Response(
                404, headers={"GenieACS-Version": "1.2"})
        return httpx.Response(200, json=[])

    client = acs.GenieAcsClient(
        "http://127.0.0.1:7559",
        transport=httpx.MockTransport(handler))
    health = await client.health()
    assert health["nbi_ok"] is True
    assert health["device_count"] == 0
    # Tiga probe + download devices berbagi satu konstruksi.
    assert counter["n"] == 1


@pytest.mark.asyncio
async def test_pemetaan_galat_tidak_berubah():
    def redirect(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": "/x"})

    client = acs.GenieAcsClient(
        "http://127.0.0.1:7559",
        transport=httpx.MockTransport(redirect))
    with pytest.raises(acs.AcsError) as exc:
        await client._request("GET", "/devices/")
    assert exc.value.transient is True

    def server_error(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    client = acs.GenieAcsClient(
        "http://127.0.0.1:7559",
        transport=httpx.MockTransport(server_error))
    with pytest.raises(acs.AcsError) as exc:
        await client._request("GET", "/devices/")
    assert exc.value.transient is True
    assert exc.value.status == 503
