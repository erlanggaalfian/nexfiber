"""Putaran 198 E/F: gzip respons besar (SSE dikecualikan), klien
httpx bersama ditutup saat URL NBI berubah/terusir, dan prune
lockout per kunci (not pindai semua kunci per percobaan login).
"""

import asyncio
import gzip
import json
import time

import httpx
import pytest

from app.main import ApiGZipMiddleware
from app.services import auth_service, genieacs_service


# --- E198-1: gzip -----------------------------------------------------------


def _dummy_app(body: bytes):
    async def app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200,
                    "headers": [(b"content-type", b"application/json"),
                                (b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})

    return app


async def _call(middleware, path: str, accept_encoding: str | None):
    headers = []
    if accept_encoding is not None:
        headers.append((b"accept-encoding", accept_encoding.encode()))
    scope = {"type": "http", "method": "GET", "path": path,
             "headers": headers, "query_string": b""}
    sent = []

    async def receive():
        return {"type": "http.request", "body": b""}

    async def send(message):
        sent.append(message)

    await middleware(scope, receive, send)
    start = sent[0]
    body = b"".join(m.get("body", b"") for m in sent[1:])
    return dict(start["headers"]), body


_BIG = json.dumps([{"id": i, "name": f"splitter-{i}", "zone": "WNG"}
                   for i in range(300)]).encode()


async def test_gzip_respons_besar_terkompresi_dan_utuh():
    mw = ApiGZipMiddleware(_dummy_app(_BIG))
    headers, body = await _call(mw, "/api/splitters", "gzip")
    assert headers.get(b"content-encoding") == b"gzip"
    assert len(body) < len(_BIG) // 2
    assert gzip.decompress(body) == _BIG


async def test_gzip_tanpa_accept_encoding_tidak_terkompresi():
    mw = ApiGZipMiddleware(_dummy_app(_BIG))
    headers, body = await _call(mw, "/api/splitters", None)
    assert b"content-encoding" not in headers
    assert body == _BIG


async def test_gzip_respons_kecil_tidak_terkompresi():
    small = b'{"ok": true}'
    mw = ApiGZipMiddleware(_dummy_app(small))
    headers, body = await _call(mw, "/healthz", "gzip")
    assert b"content-encoding" not in headers
    assert body == small


async def test_gzip_stream_sse_dikecualikan():
    # Event SSE tidak boleh tertahan buffer gzip: jalur stream
    # melewati middleware apa adanya walau badannya besar.
    mw = ApiGZipMiddleware(_dummy_app(_BIG))
    headers, body = await _call(mw, "/api/stream/jobs", "gzip")
    assert b"content-encoding" not in headers
    assert body == _BIG


# --- E198-2: klien httpx bersama --------------------------------------------


@pytest.fixture
def shared_clients_bersih():
    genieacs_service._shared_clients.clear()
    yield
    genieacs_service._shared_clients.clear()


def _transport() -> httpx.MockTransport:
    return httpx.MockTransport(lambda request: httpx.Response(200, json={}))


async def _tunggu_tutup():
    if genieacs_service._closing_clients:
        await asyncio.gather(*list(genieacs_service._closing_clients))


async def test_klien_url_lama_ditutup_saat_url_berubah(shared_clients_bersih):
    transport = _transport()
    lama = genieacs_service._shared_client("http://127.0.0.1:7559", transport)
    baru = genieacs_service._shared_client("http://127.0.0.1:7560", transport)
    await _tunggu_tutup()
    assert lama.is_closed
    assert not baru.is_closed
    # URL yang sama tetap memakai klien yang sama (pool bersama).
    assert genieacs_service._shared_client(
        "http://127.0.0.1:7560", transport) is baru
    await baru.aclose()


async def test_klien_bersama_terbatas_dan_yang_terusir_ditutup(
        shared_clients_bersih):
    transports = [_transport() for _ in range(12)]
    clients = [genieacs_service._shared_client("http://127.0.0.1:7559", t)
               for t in transports]
    await _tunggu_tutup()
    assert len(genieacs_service._shared_clients) <= \
        genieacs_service._MAX_SHARED_CLIENTS
    terusir = [c for c in clients
               if c not in [e[1] for e in
                            genieacs_service._shared_clients.values()]]
    assert terusir and all(c.is_closed for c in terusir)
    for _loop, client in list(genieacs_service._shared_clients.values()):
        await client.aclose()


# --- E198-3: prune lockout per kunci -----------------------------------------


@pytest.fixture
def fails_bersih():
    auth_service._fails.clear()
    auth_service._last_full_prune = 0.0
    yield
    auth_service._fails.clear()
    auth_service._last_full_prune = 0.0


def test_recent_fails_tidak_memindai_semua_kunci(fails_bersih, monkeypatch):
    now = time.monotonic()
    kedaluwarsa = now - auth_service.WINDOW_S - 10
    for i in range(50):
        auth_service._fails[("10.0.0.1", f"probe-{i}")] = [kedaluwarsa]
    target = ("10.0.0.2", "admin")
    auth_service._fails[target] = [kedaluwarsa, now]
    # Prune menyeluruh baru saja berjalan: jalur per percobaan
    # hanya boleh menyentuh kunci yang ditanya.
    monkeypatch.setattr(auth_service, "_last_full_prune", now)
    assert auth_service._recent_fails(target) == [now]
    # Kunci lain belum dibersihkan (bentuk lama menghapusnya di
    # setiap percobaan, biaya O(semua kunci) per login).
    assert ("10.0.0.1", "probe-0") in auth_service._fails


def test_recent_fails_kunci_kedaluwarsa_terhapus(fails_bersih):
    now = time.monotonic()
    key = ("10.0.0.3", "admin")
    auth_service._fails[key] = [now - auth_service.WINDOW_S - 10]
    assert auth_service._recent_fails(key) == []
    assert key not in auth_service._fails


def test_record_fail_dict_penuh_kedaluwarsa_tidak_menahan_kunci_baru(
        fails_bersih):
    now = time.monotonic()
    kedaluwarsa = now - auth_service.WINDOW_S - 10
    for i in range(auth_service._MAX_FAIL_KEYS):
        auth_service._fails[("10.0.0.9", f"lama-{i}")] = [kedaluwarsa]
    key = ("10.0.0.4", "admin")
    auth_service._record_fail(key)
    # Bentuk lama melupakan percobaan ini karena dict "penuh"
    # oleh entri yang sebenarnya sudah kedaluwarsa.
    assert auth_service._fails.get(key)


def test_record_fail_dict_penuh_aktif_tetap_tidak_mengusir(fails_bersih):
    # Kebijakan putaran 265: kunci belum terkunci paling basi
    # diusir supaya kunci baru tetap tercatat (bentuk lama gagal
    # terbuka untuk akun korban yang ditargetkan sesudah dict
    # dipenuhi kunci sampah); lockout aktif tidak pernah terusir.
    now = time.monotonic()
    for i in range(auth_service._MAX_FAIL_KEYS - 1):
        auth_service._fails[("10.0.0.9", f"aktif-{i}")] = [now]
    locked = ("10.0.0.9", "terkunci")
    auth_service._fails[locked] = [now] * auth_service.MAX_FAILS
    key = ("10.0.0.5", "admin")
    auth_service._record_fail(key)
    assert auth_service._fails.get(key)
    assert auth_service._fails[locked] == [now] * auth_service.MAX_FAILS
    assert len(auth_service._fails) <= auth_service._MAX_FAIL_KEYS
