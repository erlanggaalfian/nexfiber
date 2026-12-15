import asyncio
import json
import logging
import re
import signal
import types
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Union, get_args, get_origin

from urllib.parse import parse_qsl

from fastapi import Depends, FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.routing import APIRoute
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.gzip import GZipMiddleware
from starlette.routing import Match
from pydantic import ValidationError as PydanticValidationError
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError, DataError, IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.exc import StaleDataError

from app.core.config import settings
from app.core.db import engine, get_db
from app.core.log_redaction import install_access_log_redaction
from app.core.deps import get_current_user
from app.core.exceptions import (
    AppError,
    format_validation_errors,
    integrity_constraint,
    integrity_sqlstate,
    is_deadlock_or_serialization,
    is_fk_violation,
    is_unique_violation,
    short_names,
)
from app.drivers.errors import CommandValidationError
from app.core.rbac import scope_olt_ids, scoped
from app.models.job import Job
from app.models.setting import Setting
from app.models.user import User
from app.repositories import olt_repo
from app.schemas.dashboard import SystemStatusOut
from app.routers import (
    activity_logs,
    auth,
    graph_data,
    jobs,
    master_data,
    network_masters,
    olts,
    onu_actions,
    onu_by_id,
    onu_presets,
    onu_traffic,
    onu_types,
    onus,
    speed_profiles,
    splitters,
    tr069,
    users,
    vlans,
    vpn,
    zones,
)

WORKER_ALIVE = timedelta(minutes=2)
# Job pending yang menunggu lebih lama dari ini dianggap macet: job
# berkala tiap menit memang selalu sempat pending sesaat sebelum
# diklaim worker, jadi "ada pending" saja bukan tanda sistem tertunda.
JOB_STALLED_AFTER = timedelta(minutes=2)


def _install_shutdown_signal_handlers() -> None:
    """Rantai handler SIGTERM/SIGINT: tandai stream SSE berhenti, lalu
    teruskan ke handler uvicorn yang sudah terpasang.

    Lifespan shutdown tidak cukup: uvicorn menguras koneksi aktif SEBELUM
    lifespan shutdown, dan koneksi SSE tidak pernah selesai sendiri,
    sehingga `systemctl stop` menggantung sampai systemd membunuh proses
    (insiden deploy 2026-12-03 16:35 WIB). Handler ini dipasang saat
    lifespan startup, sesudah uvicorn memasang handler-nya sendiri, dan
    meneruskan signal ke handler itu supaya urutan shutdown uvicorn
    tidak berubah — hanya stream yang kini ikut menutup dalam ≤1 detik.
    """
    from app.services import job_service

    for sig in (signal.SIGTERM, signal.SIGINT):
        previous = signal.getsignal(sig)

        def _handler(signum, frame, _previous=previous):
            job_service.request_shutdown()
            if callable(_previous):
                _previous(signum, frame)

        try:
            signal.signal(sig, _handler)
        except (ValueError, OSError):
            # Bukan thread utama (mis. TestClient di thread lain): sinyal
            # proses tidak relevan, lewati tanpa menggagalkan startup.
            pass


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    # Sensor token log akses dipasang ulang di startup (idempoten):
    # konfigurasi log uvicorn yang berjalan sesudah impor modul
    # tidak boleh meninggalkan logger akses tanpa sensor.
    install_access_log_redaction()
    _install_shutdown_signal_handlers()
    # Penyegar cache Graph Data (putaran 162 E, seri armada
    # putaran 174 E): menjaga hitungan + ujung tertua stats dan
    # titik seri cakupan armada tetap hangat supaya kunjungan
    # Graph Data tidak membayar agregasi dingin sesudah TTL
    # lewat. Berhenti sebelum pool ditutup.
    from app.services import graph_data_service

    graph_data_service.start_stats_refresher()
    yield
    await graph_data_service.stop_stats_refresher()
    # Tutup pool sebelum uvicorn menutup loop: koneksi yang masih
    # terbuka dirobek dan memunculkan connection_lost pada log deploy.
    await engine.dispose()


# Dokumentasi OpenAPI tidak disajikan lewat HTTP (putaran 265):
# /openapi.json, /docs, dan /redoc memetakan seluruh permukaan
# API manajemen untuk perangkat LAN tanpa sesi. Skema programatik
# app.openapi() tetap tersedia untuk tes kontrak internal.
app = FastAPI(title="Nexfiber API", lifespan=_lifespan,
              docs_url=None, redoc_url=None, openapi_url=None)


def _openapi_batas_standar():
    """OpenAPI dengan batas angka bernama standar (putaran 308).

    DigitInt membungkus int_schema dengan validator digit, jadi
    batas Field ge/le tidak terlipat ke skema int dan Pydantic
    menuliskannya sebagai kunci mentah ge/le/gt/lt. Validasi
    tetap menegakkan batas itu; di sini kuncinya dipetakan ke
    minimum/maximum/exclusiveMinimum/exclusiveMaximum supaya
    skema yang dibaca klien dan tes kontrak menyatakan plafon
    yang sama dengan yang ditegakkan server.
    """
    if app.openapi_schema is not None:
        return app.openapi_schema
    from fastapi.openapi.utils import get_openapi
    schema = get_openapi(title=app.title, version=app.version,
                         routes=app.routes)
    peta = {"ge": "minimum", "le": "maximum",
            "gt": "exclusiveMinimum", "lt": "exclusiveMaximum"}

    def _jalan(node):
        if isinstance(node, dict):
            for mentah, standar in peta.items():
                if mentah in node and node.get("type") in (
                        "integer", "number"):
                    node[standar] = node.pop(mentah)
            for nilai in node.values():
                _jalan(nilai)
        elif isinstance(node, list):
            for nilai in node:
                _jalan(nilai)

    _jalan(schema)
    app.openapi_schema = schema
    return schema


app.openapi = _openapi_batas_standar


def _no_store_json(status_code: int, content: dict,
                   headers: dict | None = None) -> JSONResponse:
    """JSON galat/kesehatan yang tidak boleh disimpan cache.

    Respons sukses permukaan API membawa Cache-Control: no-store
    pola A253-1, tetapi handler pengecualian dan catch-all
    membangun JSONResponse baru sehingga header yang dipasang
    handler rute hilang pada galatnya (putaran 569): 404/405
    termasuk status yang boleh di-cache heuristik (RFC 9110),
    jadi galat di luar scope, 409 berisi active_job_id, 429
    lockout, dan status /healthz bisa tertahan cache
    perantara/browser dan disajikan basi. Header eksplisit
    pemanggil (Allow, WWW-Authenticate, Retry-After) dipertahankan;
    Cache-Control yang sudah dinyatakan pemanggil tidak ditimpa.
    """
    merged = dict(headers or {})
    if not any(key.lower() == "cache-control" for key in merged):
        merged["Cache-Control"] = "no-store"
    return JSONResponse(status_code=status_code, content=content,
                        headers=merged)


# Token SSE dan token unduh VPN lewat URL (EventSource dan
# /tool fetch tidak bisa mengirim header): log akses uvicorn
# mencatat path+query utuh, jadi sensor dipasang sejak modul
# dimuat, sebelum permintaan pertama sempat tercatat.
install_access_log_redaction()

# CORSMiddleware didaftarkan paling akhir di bawah (lapisan
# paling luar, putaran 572): pendaftaran pertama di sini
# membuatnya lapisan paling dalam, sehingga galat gerbang
# middleware (query tak dikenal, kunci JSON duplikat, body tak
# terduga, body terlalu besar) menjawab tanpa
# Access-Control-Allow-Origin dan frontend lintas-origin tidak
# bisa membaca detail galatnya, padahal galat aplikasi
# permukaan yang sama membawanya.

# Batas ukuran body request (temuan S7): tidak ada endpoint upload berkas,
# body sah terbesar adalah bulk authorize 200 serial dan map ports VLAN,
# keduanya jauh di bawah 2 MB. Tanpa batas ini, body JSON ratusan megabyte
# ke endpoint publik seperti login dibaca utuh ke memori sebelum validasi
# skema sempat menolaknya.
MAX_BODY_BYTES = 2 * 1024 * 1024


class BodySizeLimitMiddleware:
    """ASGI murni: tolak body di atas MAX_BODY_BYTES dengan 413.

    Content-Length di atas batas ditolak sebelum body dibaca. Body tanpa
    Content-Length (chunked) dibuffer sampai batas; melewati batas berarti
    413 tanpa meneruskan apa pun ke aplikasi. Buffering aman di sini
    karena tidak ada endpoint yang menerima body streaming/upload.
    Respons streaming (SSE) tidak terpengaruh: yang dibuffer hanya body
    request, bukan respons."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        headers = dict(scope.get("headers") or [])
        raw_length = headers.get(b"content-length")
        if raw_length is not None:
            try:
                if int(raw_length) > MAX_BODY_BYTES:
                    await self._too_large(send)
                    return
            except ValueError:
                pass  # Content-Length rusak: biar jalur buffering yang menjaga.
        buffered: list[dict] = []
        total = 0
        while True:
            message = await receive()
            if message.get("type") == "http.request":
                total += len(message.get("body", b""))
                if total > MAX_BODY_BYTES:
                    await self._too_large(send)
                    return
                buffered.append(message)
                if not message.get("more_body", False):
                    break
            elif message.get("type") == "http.disconnect":
                buffered.append(message)
                break
            else:
                buffered.append(message)
                break

        async def replay():
            if buffered:
                return buffered.pop(0)
            return await receive()

        await self.app(scope, replay, send)

    @staticmethod
    async def _too_large(send) -> None:
        # Bahasa Inggris seperti seluruh pesan API lain (putaran 262).
        body = b'{"detail":"Request body too large"}'
        await send({"type": "http.response.start", "status": 413,
                    "headers": [(b"content-type", b"application/json"),
                                (b"cache-control", b"no-store"),
                                (b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})


app.add_middleware(BodySizeLimitMiddleware)


# Cache gerbang middleware (putaran 340 E340-1): _matched_route
# dipanggil tiap request API dan bentuk lama memindai linear
# 162 rute dengan regex per rute (42-143 us terukur), lalu
# _allowed_query_params/_route_requires_auth menghitung ulang
# himpunan parameter dan pohon dependensi rute yang sama.
# Rute tidak berubah sesudah startup, jadi hasilnya di-cache:
# kunci rute cocok (jumlah rute, metode, path) berplafon 512
# (path ber-id berganti terus; penuh dibersihkan utuh, bukan
# tumbuh tanpa batas), parameter/auth per objek rute (terbatas
# jumlah rute itu sendiri). Jumlah rute di kunci membuat cache
# tidak basi bila rute ditambah sesudah panggilan pertama.
_MATCHED_ROUTE_CACHE: dict[tuple[int, str, str], APIRoute | None] = {}
_MATCHED_ROUTE_CACHE_MAX = 512
# Indeks kandidat rute (putaran 462 E): cache path persis di
# atas tidak pernah hit untuk path berparameter yang selalu
# berganti (detail ONU per serial, status job per id), jadi
# tiap request itu tetap memindai linear 162 rute (terukur
# 54-67 us, path hantu 154 us) dan 512 path berbeda
# mengosongkan cache utuh termasuk rute statis panas.
# Kandidat diindeks per (metode, jumlah segmen, segmen sumber
# daya) sehingga yang dinilai route.matches hanya belasan
# rute seember dalam urutan rute asli; rute berkonverter
# :path (jumlah segmen bebas) dan rute berparameter pada
# segmen sumber daya selalu ikut dinilai. Kunci jumlah rute
# sama seperti cache path: rute ditambah sesudah panggilan
# pertama membangun indeks baru.
_ROUTE_INDEX_CACHE: dict[int, tuple[dict, tuple, dict]] = {}
_ROUTE_QUERY_PARAMS_CACHE: dict[
    int, tuple[frozenset, frozenset]] = {}
_ROUTE_REQUIRES_AUTH_CACHE: dict[int, bool] = {}


def _route_requires_auth(route: APIRoute) -> bool:
    """Rute ini menuntut sesi lewat get_current_user (langsung atau
    lewat require_roles)?

    get_optional_user SENGAJA tidak dihitung: rute itu punya jalur
    otorisasi kedua tanpa header (token download MikroTik), jadi
    gerbang query-nya berlaku juga tanpa header Authorization.
    """
    cached = _ROUTE_REQUIRES_AUTH_CACHE.get(id(route))
    if cached is not None:
        return cached
    result = _route_requires_auth_uncached(route)
    _ROUTE_REQUIRES_AUTH_CACHE[id(route)] = result
    return result


def _route_requires_auth_uncached(route: APIRoute) -> bool:
    stack = [route.dependant]
    seen: set[int] = set()
    while stack:
        dependant = stack.pop()
        if id(dependant) in seen:
            continue
        seen.add(id(dependant))
        if dependant.call is get_current_user:
            return True
        stack.extend(dependant.dependencies)
    return False


def _matched_route(scope) -> APIRoute | None:
    """APIRoute yang cocok penuh dengan scope, atau None.

    Route catch-all api_not_found dikecualikan (putaran 325
    A325-3): ia cocok FULL untuk semua path /api/* dan semua
    metode, sehingga gerbang query/body menganggap path hantu
    dan metode salah sebagai rute nyata tanpa parameter/body
    lalu menjawab 422, menelan 404/405 yang seharusnya
    dijawab routing (docstring _allowed_query_params).
    """
    key = (len(app.routes), str(scope.get("method") or ""),
           str(scope.get("path") or ""))
    if key in _MATCHED_ROUTE_CACHE:
        return _MATCHED_ROUTE_CACHE[key]
    matched = _matched_route_uncached(scope)
    if len(_MATCHED_ROUTE_CACHE) >= _MATCHED_ROUTE_CACHE_MAX:
        _MATCHED_ROUTE_CACHE.clear()
    _MATCHED_ROUTE_CACHE[key] = matched
    return matched


def _route_index() -> tuple[dict, tuple, dict]:
    """(ember kandidat, rute liar, ember bentuk) untuk kandidat rute.

    Ember berkunci (metode, jumlah segmen, segmen sumber daya):
    rute API yang cocok penuh wajib sama metode, sama jumlah
    segmen, dan sama segmen sumber daya statisnya, jadi rute
    di luar ember tidak mungkin cocok. Rute berkonverter :path
    dan rute berparameter pada segmen sumber daya tidak
    memenuhi ketiganya secara statis dan masuk daftar liar
    yang selalu dinilai. Urutan asli rute dipertahankan lewat
    indeks posisinya supaya rute pertama yang cocok penuh
    tetap pemenang yang sama seperti pindai penuh. Ember
    bentuk berkunci (jumlah segmen, segmen sumber daya) tanpa
    metode (putaran 501 E): kandidat metode apa pun
    api_not_found sebelumnya mengiterasi seluruh dict ember
    metode untuk menemukan bentuk yang sama lalu mendedupe
    dan mengurutkan ulang hasilnya pada tiap request hantu/
    salah metode; bentuk yang sudah didedupe per posisi dan
    terurut posisi asli dibangun sekali di sini."""
    key = len(app.routes)
    cached = _ROUTE_INDEX_CACHE.get(key)
    if cached is not None:
        return cached
    buckets: dict[tuple[str, int, str], list] = {}
    by_shape: dict[tuple[int, str], dict[int, APIRoute]] = {}
    wild: list = []
    for position, route in enumerate(app.routes):
        if not isinstance(route, APIRoute):
            continue
        if route.endpoint is api_not_found:
            continue
        # Catch-all SPA (/{full_path:path}) juga cocok FULL
        # untuk path /api/*: gerbang ini hanya menilai rute
        # API, jadi rute non-API bukan kecocokan.
        if not route.path.startswith("/api/"):
            continue
        segments = route.path.split("/")
        if ":path" in route.path or len(segments) <= 2 \
                or "{" in segments[2]:
            wild.append((position, route))
            continue
        # Ember bentuk didedupe per posisi: rute bermetode
        # ganda hanya masuk sekali, sama seperti dedupe
        # by_position bentuk lama _route_candidates; rute
        # tanpa metode tidak masuk ember mana pun seperti
        # sebelumnya.
        if route.methods:
            by_shape.setdefault(
                (len(segments), segments[2]), {})[position] = route
        for method in route.methods or ():
            buckets.setdefault(
                (method, len(segments), segments[2]), []
            ).append((position, route))
    result = (buckets, tuple(wild), {
        shape: tuple(sorted(items.items()))
        for shape, items in by_shape.items()})
    _ROUTE_INDEX_CACHE.clear()
    _ROUTE_INDEX_CACHE[key] = result
    return result


def _route_candidates(path: str,
                      method: str | None = None) -> list:
    """Kandidat (posisi, rute) indeks untuk satu path, urut asli.

    Satu definisi pemilihan kandidat untuk gerbang middleware
    (_matched_route_uncached, metode persis) dan catch-all
    api_not_found (metode apa pun, putaran 498): kecocokan
    parsial api_not_found adalah path cocok dengan metode
    salah, jadi kandidatnya ember bentuk jumlah segmen +
    segmen sumber daya yang sama untuk semua metode (sudah
    didedupe per posisi di _route_index, putaran 501 E).
    Rute liar selalu ikut dinilai di kedua bentuk."""
    buckets, wild, by_shape = _route_index()
    segments = path.split("/")
    resource = segments[2] if len(segments) > 2 else ""
    if method is not None:
        candidates = list(buckets.get(
            (method, len(segments), resource), ()))
    else:
        candidates = list(by_shape.get(
            (len(segments), resource), ()))
    candidates.extend(wild)
    candidates.sort(key=lambda item: item[0])
    return candidates


def _matched_route_uncached(scope) -> APIRoute | None:
    candidates = _route_candidates(
        str(scope.get("path") or ""),
        str(scope.get("method") or ""))
    for _position, route in candidates:
        match, _child = route.matches(scope)
        if match is Match.FULL:
            return route
    return None


def _is_list_annotation(annotation) -> bool:
    """Anotasi parameter query berbentuk list (boleh berulang)?

    Union/Optional dan Annotated dikupas; list di cabang mana
    pun berarti FastAPI mengumpulkan nilai berulang menjadi
    daftar (filter multi Configured/ekspor)."""
    origin = get_origin(annotation)
    if origin is list:
        return True
    if origin is Annotated or origin is Union \
            or isinstance(annotation, types.UnionType):
        return any(_is_list_annotation(arg)
                   for arg in get_args(annotation))
    return False


def _allowed_query_params(
        scope) -> tuple[frozenset, frozenset] | None:
    """(nama query sah, nama multi-nilai) rute yang cocok penuh.

    None berarti tidak ada APIRoute yang cocok penuh (404/405
    routing yang menjawab, bukan gerbang ini). Nama sah adalah
    alias parameter query rute (nama yang benar-benar diterima
    FastAPI), termasuk parameter dari sub-dependency. Nama
    multi-nilai adalah parameter beranotasi list: hanya itu
    yang boleh dikirim berulang (A335-1).
    """
    route = _matched_route(scope)
    if route is None:
        return None
    cached = _ROUTE_QUERY_PARAMS_CACHE.get(id(route))
    if cached is not None:
        return cached
    allowed: set[str] = set()
    multi: set[str] = set()
    for param in route.dependant.query_params:
        name = param.alias or param.name
        allowed.add(name)
        if _is_list_annotation(
                getattr(param.field_info, "annotation", None)
                or param.type_):
            multi.add(name)
    result = (frozenset(allowed), frozenset(multi))
    _ROUTE_QUERY_PARAMS_CACHE[id(route)] = result
    return result


class UnknownQueryParamMiddleware:
    """ASGI murni: parameter query tak dikenal dijawab 422 (A157-3).

    FastAPI mengabaikan query yang tidak dideklarasikan rute:
    salah ketik nama filter (mis. `onu_status` untuk alias
    `status`, atau `Page` untuk `page`) sebelumnya menjawab daftar
    tanpa saringan seolah filter tidak dipasang. Body request
    sudah ketat lewat extra=forbid skema; gerbang ini menyamakan
    perlakuan query string. Parameter single-value yang dikirim
    duplikat juga 422 (A335-1): FastAPI mengambil nilai terakhir
    dan membuang nilai awal diam-diam, termasuk confirm_name
    DELETE OLT, sehingga permintaan ambigu diterima seolah hanya
    nilai terakhir yang dikirim. Parameter list tetap berulang.

    Urutan auth lama dipertahankan: rute ber-auth tanpa header
    Authorization diteruskan apa adanya supaya 401 menjawab
    seperti sebelumnya (validasi parameter FastAPI pun kalah dari
    401 pada permintaan tanpa sesi). Rute publik dan rute
    berjalur token tanpa header tetap digerbangi.

    /healthz ikut digerbangi walau di luar /api/ (putaran 454,
    pola UnexpectedBodyMiddleware putaran 338): ia tidak
    mendeklarasikan parameter query apa pun, jadi query apa pun
    di sana asing dan sebelumnya dibuang diam-diam sementara
    body asing pada rute yang sama dijawab 422. Hanya GET yang
    digerbangi (putaran 575; HEAD tiba sebagai GET hasil
    HeadMiddleware): metode lain pada /healthz adalah 405
    routing seperti rute /api bermetode salah, bukan 422
    gerbang hanya karena query-nya asing.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        # OPTIONS preflight dijawab CORSMiddleware di luar
        # gerbang ini (putaran 572); OPTIONS non-preflight yang
        # sampai ke sini tetap bukan dinilai gerbang query.
        path = str(scope.get("path") or "")
        if scope.get("type") != "http"\
                or scope.get("method") == "OPTIONS"\
                or not (path.startswith("/api/")
                        or (path == "/healthz"
                            and scope.get("method") == "GET")):
            await self.app(scope, receive, send)
            return
        raw_query = scope.get("query_string") or b""
        if not raw_query:
            await self.app(scope, receive, send)
            return
        pairs = parse_qsl(
            raw_query.decode("latin-1"), keep_blank_values=True)
        names = {name for name, _value in pairs}
        if not names:
            await self.app(scope, receive, send)
            return
        # _matched_route hanya menilai rute /api/, jadi himpunan
        # sah /healthz dinyatakan langsung: kosong.
        kinds = (frozenset(), frozenset()) if path == "/healthz" \
            else _allowed_query_params(scope)
        if kinds is None:
            await self.app(scope, receive, send)
            return
        allowed, multi = kinds
        unknown = sorted(names - allowed)
        counts: dict[str, int] = {}
        for name, _value in pairs:
            counts[name] = counts.get(name, 0) + 1
        duplicate = sorted(
            name for name, count in counts.items()
            if count > 1 and name in allowed and name not in multi)
        if not unknown and not duplicate:
            await self.app(scope, receive, send)
            return
        headers = dict(scope.get("headers") or [])
        if b"authorization" not in headers:
            # Rute nyata sudah terbukti ada (kinds bukan None di
            # atas), jadi rute cocok ter-cache yang sama dinilai,
            # bukan pindaian rute kedua (putaran 340 E340-1).
            route = _matched_route(scope)
            if route is not None and _route_requires_auth(route):
                await self.app(scope, receive, send)
                return
        problems = []
        if unknown:
            problems.append(
                f"Unknown query parameter: {short_names(unknown)}")
        if duplicate:
            problems.append(
                "Duplicate query parameter: "
                f"{short_names(duplicate)}")
        body = JSONResponse(
            status_code=422,
            content={"detail": "; ".join(problems)}).body
        await send({"type": "http.response.start", "status": 422,
                    "headers": [(b"content-type", b"application/json"),
                                (b"cache-control", b"no-store"),
                                (b"content-length",
                                 str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})


app.add_middleware(UnknownQueryParamMiddleware)


class UnexpectedBodyMiddleware:
    """ASGI murni: body pada rute tanpa body dijawab 422.

    FastAPI tidak menilai body request pada rute yang tidak
    mendeklarasikan parameter body: POST reboot berbodi
    {"serial_number": "SERIAL_LAIN"} sebelumnya menjawab 202
    untuk serial di path dan body-nya dibuang diam-diam,
    seolah target di body dihormati (putaran 274). Query tak
    dikenal dan field body asing sudah ditolak gerbang lain;
    gerbang ini menyamakan perlakuan body utuh yang tidak
    punya tempat. Body kosong dan JSON kosong ({}, [], null)
    tetap diteruskan: klien yang selalu mengirim {} tidak
    berubah perilaku. Urutan auth sama dengan gerbang query:
    rute ber-auth tanpa header Authorization diteruskan
    supaya 401 menjawab seperti sebelumnya.

    GET ikut dinilai (putaran 338 A338-1): bentuk lama hanya
    menilai POST/PUT/PATCH/DELETE, jadi body pada GET dibuang
    diam-diam dan klien yang mengirim filter/target di body
    GET menerima jawaban tanpa saringan seolah body-nya
    dihormati. /healthz ikut digerbangi walau di luar /api/:
    ia rute GET tanpa body yang sama. HEAD mencapai gerbang
    ini sebagai GET hasil penulisan ulang HeadMiddleware.
    Hanya GET /healthz yang digerbangi (putaran 575, pola
    gerbang query): metode lain di sana 405 routing, bukan
    422 body asing.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        path = str(scope.get("path") or "")
        if scope.get("type") != "http" \
                or scope.get("method") not in (
                    "GET", "POST", "PUT", "PATCH", "DELETE") \
                or not (path.startswith("/api/")
                        or (path == "/healthz"
                            and scope.get("method") == "GET")):
            await self.app(scope, receive, send)
            return
        route = _matched_route(scope)
        if route is not None and route.dependant.body_params:
            await self.app(scope, receive, send)
            return
        if route is None and path != "/healthz":
            # Path hantu / metode salah: 404/405 routing yang
            # menjawab, bukan gerbang ini.
            await self.app(scope, receive, send)
            return
        headers = dict(scope.get("headers") or [])
        if route is not None and b"authorization" not in headers \
                and _route_requires_auth(route):
            await self.app(scope, receive, send)
            return
        chunks: list[bytes] = []
        total = 0
        while True:
            message = await receive()
            if message.get("type") == "http.disconnect":
                return
            if message.get("type") != "http.request":
                continue
            chunk = message.get("body") or b""
            total += len(chunk)
            if total > MAX_BODY_BYTES:
                # Middleware ini berjalan di luar
                # BodySizeLimitMiddleware (didaftarkan
                # belakangan), jadi plafon yang sama harus
                # ditegakkan di sini: tanpa ini body raksasa
                # ke rute tanpa body dibuffer utuh ke memori
                # dan batas 2 MB tidak pernah bekerja di
                # jalur ini (putaran 304 A2).
                payload = b'{"detail":"Request body too large"}'
                await send({"type": "http.response.start",
                            "status": 413,
                            "headers": [
                                (b"content-type",
                                 b"application/json"),
                                (b"cache-control", b"no-store"),
                                (b"content-length",
                                 str(len(payload)).encode())]})
                await send({"type": "http.response.body",
                            "body": payload})
                return
            chunks.append(chunk)
            if not message.get("more_body"):
                break
        body = b"".join(chunks)
        # Kosong dinilai dari hasil parse JSON, bukan pencocokan
        # byte persis (putaran 288): "{ }" dan "{\n}" adalah JSON
        # kosong yang sah secara semantik, tetapi bentuk byte-nya
        # tidak ada di daftar lama sehingga klien yang selalu
        # mengirim body terformat dijawab 422. JSON tidak sah
        # tetap bukan body kosong dan jatuh ke penolakan di bawah.
        _empty_body = not body.strip()
        if not _empty_body:
            try:
                _empty_body = json.loads(body) in ({}, [], None)
            except (ValueError, RecursionError):
                # RecursionError: body bersarang melampaui batas
                # rekursi parser (putaran 451, pola
                # DuplicateJsonKeyMiddleware) bukan body kosong;
                # tanpa tangkapan ini rute tanpa body menjawab
                # 500, bukan 422 body asing di bawah.
                _empty_body = False
        if _empty_body:
            sent = False

            async def replay():
                nonlocal sent
                if not sent:
                    sent = True
                    return {"type": "http.request", "body": body,
                            "more_body": False}
                return await receive()

            await self.app(scope, replay, send)
            return
        payload = JSONResponse(
            status_code=422,
            content={"detail": "Request body is not accepted "
                     "by this endpoint"}).body
        await send({"type": "http.response.start", "status": 422,
                    "headers": [(b"content-type", b"application/json"),
                                (b"cache-control", b"no-store"),
                                (b"content-length",
                                 str(len(payload)).encode())]})
        await send({"type": "http.response.body", "body": payload})


app.add_middleware(UnexpectedBodyMiddleware)


class DuplicateJsonKeyMiddleware:
    """ASGI murni: kunci JSON duplikat pada body dijawab 422.

    json.loads bawaan Starlette/FastAPI menerima kunci duplikat
    dan nilai terakhir menang diam-diam: {"username": "a",
    "username": "b"} mencapai handler seolah hanya "b" yang
    dikirim, padahal pembaca lain payload yang sama (log, proksi,
    operator) bisa membaca "a". Kelas ambigu yang sama dengan
    parameter query duplikat (A335-1), jadi perlakuannya sama:
    422 menyebut nama kuncinya, termasuk bentuk alias escape
    unicode yang menjadi kunci sama sesudah decode, kunci
    bersarang, dan kunci di dalam item daftar. Body dinilai apa
    adanya tanpa memandang Content-Type karena FastAPI tetap
    mem-parse JSON berlabel text/plain; body yang bukan JSON sah
    diteruskan supaya galat skema FastAPI yang menjawab seperti
    sebelumnya. Urutan auth sama dengan gerbang lain: rute
    ber-auth tanpa header Authorization diteruskan supaya 401
    menjawab lebih dulu. Plafon MAX_BODY_BYTES ditegakkan di
    sini juga karena middleware ini berjalan di luar
    BodySizeLimitMiddleware (pola UnexpectedBodyMiddleware).
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        path = str(scope.get("path") or "")
        if scope.get("type") != "http" \
                or scope.get("method") not in (
                    "POST", "PUT", "PATCH", "DELETE") \
                or not path.startswith("/api/"):
            await self.app(scope, receive, send)
            return
        route = _matched_route(scope)
        if route is None or not route.dependant.body_params:
            # Path hantu/metode salah dijawab routing; rute tanpa
            # body sudah digerbangi UnexpectedBodyMiddleware.
            await self.app(scope, receive, send)
            return
        headers = dict(scope.get("headers") or [])
        if b"authorization" not in headers \
                and _route_requires_auth(route):
            await self.app(scope, receive, send)
            return
        chunks: list[bytes] = []
        total = 0
        while True:
            message = await receive()
            if message.get("type") == "http.disconnect":
                return
            if message.get("type") != "http.request":
                continue
            chunk = message.get("body") or b""
            total += len(chunk)
            if total > MAX_BODY_BYTES:
                payload = b'{"detail":"Request body too large"}'
                await send({"type": "http.response.start",
                            "status": 413,
                            "headers": [
                                (b"content-type",
                                 b"application/json"),
                                (b"cache-control", b"no-store"),
                                (b"content-length",
                                 str(len(payload)).encode())]})
                await send({"type": "http.response.body",
                            "body": payload})
                return
            chunks.append(chunk)
            if not message.get("more_body"):
                break
        body = b"".join(chunks)
        duplicate: set[str] = set()

        def _pairs(pairs):
            seen: set[str] = set()
            for key, _value in pairs:
                if key in seen:
                    duplicate.add(key)
                seen.add(key)
            return dict(pairs)

        if body.strip():
            try:
                json.loads(body, object_pairs_hook=_pairs)
            except (ValueError, RecursionError):
                # Bukan JSON sah (atau terlalu bersarang untuk
                # parser ini): galat skema FastAPI yang menjawab,
                # persis perilaku lama.
                duplicate.clear()
        if duplicate:
            payload = JSONResponse(
                status_code=422,
                content={"detail": "Duplicate JSON key: "
                         f"{short_names(sorted(duplicate))}"}).body
            await send({"type": "http.response.start",
                        "status": 422,
                        "headers": [(b"content-type",
                                     b"application/json"),
                                (b"cache-control", b"no-store"),
                                    (b"content-length",
                                     str(len(payload)).encode())]})
            await send({"type": "http.response.body",
                        "body": payload})
            return
        sent = False

        async def replay():
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": body,
                        "more_body": False}
            return await receive()

        await self.app(scope, replay, send)


app.add_middleware(DuplicateJsonKeyMiddleware)


class ApiGZipMiddleware:
    """Kompresi gzip respons besar, kecuali stream SSE (putaran 198 E).

    Daftar master yang memang harus utuh untuk dropdown/filter
    frontend (splitters terukur 165 KB, speed-profiles 87 KB di
    produksi) dan daftar Configured menyeberang tanpa kompresi
    sama sekali: tidak ada middleware gzip di tumpukan, dan
    uvicorn tidak mengompresi. JSON berulang seperti itu menyusut
    80-90 persen dengan gzip, tanpa mengubah kontrak apa pun
    (klien yang tidak mengirim Accept-Encoding: gzip menerima
    respons apa adanya, persis perilaku lama).

    Stream SSE (/api/stream/) dikecualikan: GZipResponder
    starlette menulis per chunk tanpa flush sampai respons
    selesai, sehingga event SSE kecil akan tertahan di buffer
    zlib dan tidak sampai ke EventSource tepat waktu. Respons
    di bawah minimum_size juga tidak dikompresi (overhead header
    gzip tidak sebanding, dan token SSE/login tetap polos).
    """

    def __init__(self, app):
        self.app = app
        self._gzip = GZipMiddleware(app, minimum_size=1024,
                                    compresslevel=6)

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http" or str(
                scope.get("path") or "").startswith("/api/stream/"):
            await self.app(scope, receive, send)
            return
        await self._gzip(scope, receive, send)


app.add_middleware(ApiGZipMiddleware)


class HeadMiddleware:
    """ASGI murni: HEAD dijawab seperti GET tanpa body (A338-2).

    FastAPI mendaftarkan rute GET tanpa HEAD, jadi HEAD pada
    endpoint GET yang ada sebelumnya jatuh ke catch-all
    api_not_found dan dijawab 405 Allow: GET, padahal semantik
    RFC 9110 mewajibkan HEAD sama seperti GET minus body dan
    pemantau kesehatan/klien standar memakainya untuk itu.
    Middleware ini (di dalam CORSMiddleware sejak putaran 572)
    menulis ulang HEAD menjadi GET
    sebelum gerbang query/body dan gzip menilai permintaan
    (jadi HEAD berbodi asing dan berquery tak dikenal tetap
    422, dan header termasuk Content-Length persis header
    GET-nya), lalu membuang body responsnya.

    Stream SSE dikecualikan: HEAD tidak boleh membuka stream
    yang menggantung atau mengonsumsi token sekali pakai,
    jadi /api/stream/ tetap dijawab 405 routing. HEAD pada
    rute tanpa GET (mis. POST saja) ditulis ulang menjadi GET
    lalu dijawab 405 catch-all dengan Allow tanpa HEAD/GET,
    persis kebenaran metodenya.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http" \
                or scope.get("method") != "HEAD" \
                or str(scope.get("path") or "").startswith(
                    "/api/stream/"):
            await self.app(scope, receive, send)
            return
        scope = {**scope, "method": "GET"}
        finished = False

        async def send_without_body(message):
            nonlocal finished
            if message.get("type") in (
                    "http.response.body", "http.response.pathsend"):
                if finished:
                    # Chunk lanjutan respons streaming ditelan:
                    # body HEAD sudah ditutup pada chunk pertama.
                    return
                finished = True
                await send({"type": "http.response.body",
                            "body": b"", "more_body": False})
                return
            await send(message)

        await self.app(scope, receive, send_without_body)


app.add_middleware(HeadMiddleware)


# Namespace cadangan bentuk kanonisnya: rute nyata dan
# catch-all api_not_found (putaran 493) hanya menilai bentuk
# persis ini, jadi bentuk kanonis diteruskan apa adanya.
_RESERVED_CANONICAL = ("/api", "/healthz", "/docs", "/redoc",
                       "/openapi.json")
_RESERVED_SEGMENTS = frozenset(
    name.lstrip("/") for name in _RESERVED_CANONICAL)


def _normalized_first_segment(path: str) -> str | None:
    """Segmen pertama path sesudah normalisasi bentuk.

    Garis miring berulang dan kosong, segmen titik, segmen
    naik (..) yang membatalkan segmen sebelumnya, dan garis
    miring terbalik (browser membacanya sebagai pemisah path)
    dilipat; huruf dilipat casefold. Hanya untuk menilai
    namespace cadangan, path aslinya tidak diubah."""
    segments: list[str] = []
    for segment in path.replace("\\", "/").split("/"):
        if segment in ("", "."):
            continue
        if segment == "..":
            if segments:
                segments.pop()
            continue
        segments.append(segment)
    return segments[0].casefold() if segments else None


class ReservedNamespaceVariantMiddleware:
    """ASGI murni: varian namespace cadangan dijawab 404 JSON.

    Catch-all api_not_found (putaran 493) hanya menelan bentuk
    kanonis /api, /healthz, /docs, /redoc, /openapi.json dan
    turunannya. Varian garis miring ganda (//healthz,
    //api/onus), huruf besar (/HEALTHZ, /API/onus), segmen
    titik (/./api/onus, /x/../healthz), dan garis miring
    terbalik jatuh ke catch-all SPA dan dijawab 200 +
    index.html (putaran 641): pemantau yang memakai //healthz
    melaporkan sehat walau basis data mati, dan klien API
    varian itu mengira endpoint-nya ada, persis kebohongan
    yang ditutup putaran 493 untuk bentuk kanonisnya. Metode
    selain GET pada varian itu sebelumnya 405 Allow: GET dari
    rute SPA, seolah GET-nya sah; di sini semua metode 404
    yang sama, HEAD tanpa body seperti HEAD rute GET lain.
    Bentuk kanonis diteruskan ke routing apa adanya (rute
    nyata, 404/405 api_not_found, dan /healthz persis tidak
    berubah), dan segmen pertama di luar namespace cadangan
    (rute SPA biasa, /apiary, /healthzz) tidak disentuh.
    Didaftarkan di dalam CORSMiddleware supaya preflight
    tetap dijawab CORS dan 404 ini membawa header CORS.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        path = str(scope.get("path") or "")
        if scope.get("type") != "http" \
                or _normalized_first_segment(path) \
                not in _RESERVED_SEGMENTS \
                or any(path == name or path.startswith(name + "/")
                       for name in _RESERVED_CANONICAL):
            await self.app(scope, receive, send)
            return
        payload = b'{"detail":"Not found"}'
        await send({"type": "http.response.start", "status": 404,
                    "headers": [(b"content-type",
                                 b"application/json"),
                                (b"cache-control", b"no-store"),
                                (b"content-length",
                                 str(len(payload)).encode())]})
        body = b"" if scope.get("method") == "HEAD" else payload
        await send({"type": "http.response.body", "body": body})


app.add_middleware(ReservedNamespaceVariantMiddleware)

# Lapisan paling luar (didaftarkan terakhir, putaran 572):
# header CORS harus menempel juga pada galat yang dijawab
# gerbang middleware di dalamnya (422 query/body/kunci
# duplikat, 413 body terlalu besar), bukan hanya galat
# aplikasi. Preflight dijawab di sini sebelum gerbang mana
# pun menilai permintaan; OPTIONS non-preflight diteruskan
# dan tetap dikecualikan gerbang query seperti sebelumnya.
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


_ACTION_ROUTE = re.compile(r"^/api/onus/[^/]+/actions/[^/]+$")


def _action_error_response(request: Request, detail: str) -> JSONResponse | None:
    """Bentuk ActionResult untuk galat validasi endpoint aksi ONU.

    Router aksi menerjemahkan AppError domain menjadi
    ActionResult supaya endpoint itu satu bentuk badan, tetapi
    galat validasi framework (kind di luar Literal, body bukan
    objek, onu_id tak sah) dan ValidationError Pydantic dari
    service sebelumnya jatuh ke bentuk global {"detail": ...}
    (putaran 296). Galat 401/403 dependency tetap bentuk
    global: itu kontrak autentikasi semua endpoint.
    """
    if not _ACTION_ROUTE.match(request.url.path):
        return None
    return _no_store_json(status_code=422, content={
        "ok": False, "executed": False, "detail": detail,
        "commands": [], "job_id": None, "active_job_id": None})


@app.exception_handler(StarletteHTTPException)
async def http_exception_handler(request: Request,
                                 exc: StarletteHTTPException) -> JSONResponse:
    # 401 manual (deps token kedaluwarsa/dicabut, SSE token
    # tidak sah) sebelumnya tidak membawa WWW-Authenticate,
    # sedangkan 401 bawaan OAuth2PasswordBearer (token
    # absen) membawanya: kelas galat yang sama menjawab
    # header berbeda, padahal RFC 9110 mewajibkan header
    # itu pada 401 (306 A1). Badan dan header lain (Allow
    # pada 405) dipertahankan apa adanya.
    headers = dict(exc.headers or {})
    if exc.status_code == 401 and not any(
            key.lower() == "www-authenticate" for key in headers):
        headers["WWW-Authenticate"] = "Bearer"
    return _no_store_json(status_code=exc.status_code,
                        content={"detail": exc.detail},
                        headers=headers or None)


@app.exception_handler(RequestValidationError)
async def request_validation_handler(request: Request,
                                     exc: RequestValidationError) -> JSONResponse:
    # Handler bawaan FastAPI menjawab {"detail": [{... "input": ...}]},
    # yang menggemakan nilai terkirim — termasuk password pada
    # login/setup/ganti-password dan kredensial OLT pada create-OLT — ke
    # badan respons 422. Bentuk di sini sama dengan galat lain
    # ({"detail": <string>}) dan hanya memuat lokasi field + pesan,
    # tidak pernah nilai inputnya (format_validation_errors, satu
    # definisi bersama handler ValidationError di bawah).
    detail = format_validation_errors(exc.errors())
    action = _action_error_response(request, detail)
    if action is not None:
        return action
    return _no_store_json(status_code=422, content={"detail": detail})


@app.exception_handler(AppError)
async def app_error_handler(request: Request, exc: AppError) -> JSONResponse:
    return _no_store_json(status_code=exc.status_code,
                        content={"detail": exc.message, **exc.extra},
                        headers=exc.headers or None)


@app.exception_handler(PydanticValidationError)
async def pydantic_validation_handler(request: Request,
                                      exc: PydanticValidationError) -> JSONResponse:
    # ValidationError Pydantic dari validasi di service (mis. body aksi
    # ONU berupa dict bebas): 422 dengan ringkasan lokasi + pesan saja.
    # str(exc) TIDAK dipakai di sini karena memuat input_value tiap
    # galat — jalur yang sama yang sudah ditutup handler
    # RequestValidationError di atas untuk password/kredensial.
    detail = format_validation_errors(exc.errors())
    action = _action_error_response(request, detail)
    if action is not None:
        return action
    return _no_store_json(status_code=422, content={"detail": detail})


@app.exception_handler(CommandValidationError)
async def input_error_handler(request: Request, exc: Exception) -> JSONResponse:
    # Hanya galat validasi yang memang disengaja yang menjadi 422:
    # CommandValidationError dari pembangun perintah perangkat (pesannya
    # ditulis pembangun sendiri, tanpa nilai rahasia). ValueError/
    # KeyError/TypeError polos TIDAK lagi dipetakan ke sini: ketiganya
    # adalah bentuk umum bug pemrograman (subscript None, argumen salah
    # tipe, kunci hilang di kode internal), dan memetakannya ke 422
    # menyamarkan bug sebagai kesalahan klien tanpa jejak di log.
    # Bug semacam itu kini jatuh ke handler 500 di bawah dan tercatat.
    # Service yang menerima input bebas wajib mengonversi galat inputnya
    # sendiri menjadi ValidationAppError di titik panggil (pola yang sudah
    # dipakai onu_action_service dan olt_service).
    return _no_store_json(status_code=422, content={"detail": str(exc) or "Invalid input"})


logger = logging.getLogger("nexfiber.api")


@app.exception_handler(StaleDataError)
async def stale_data_error_handler(request: Request, exc: StaleDataError) -> JSONResponse:
    # UPDATE/DELETE ORM yang mengenai 0 baris: barisnya dihapus atau
    # diubah transaksi bersamaan di antara baca dan tulis (mis. edit
    # zone/VLAN balapan dengan hapusnya). Itu konflik keadaan yang
    # terlihat klien, bukan bug pemrograman: jawab 409 jujur supaya
    # operator memuat ulang, bukan 500 yang menyamarkannya sebagai
    # kerusakan server. Jalur tulis yang kritis tetap mengunci baris
    # sejak baca; handler ini jaring pengaman sisanya.
    logger.warning("Konflik data basi %s %s", request.method, request.url.path)
    return _no_store_json(status_code=409,
                        content={"detail": "Data changed concurrently; refresh and try again"})


@app.exception_handler(Exception)
async def unhandled_error_handler(request: Request, exc: Exception) -> JSONResponse:
    # Bug pemrograman dan kegagalan tak terduga lain: 500 dengan bentuk
    # galat yang sama seperti handler lain ({"detail": ...}), tanpa
    # membocorkan traceback/pesan internal ke klien. Traceback lengkap
    # dicatat di log server supaya bugnya bisa ditemukan dan diperbaiki,
    # bukan hilang sebagai 422 palsu. Starlette melempar ulang pengecualian
    # sesudah respons terkirim, jadi uvicorn juga mencatatnya.
    logger.exception("Galat tak tertangani pada %s %s", request.method, request.url.path)
    return _no_store_json(status_code=500,
                        content={"detail": "Internal server error"})


@app.exception_handler(IntegrityError)
async def integrity_error_handler(request: Request, exc: IntegrityError) -> JSONResponse:
    # Hanya pelanggaran unik (23505) dan FK (23503) yang merupakan konflik
    # klien 409. SQLSTATE lain (NOT NULL 23502, CHECK 23514) berarti skema
    # atau bug server: menjawabnya 409 "duplikat" menyamarkan bug sebagai
    # kesalahan klien tanpa jejak. Pesan ke klien tetap generik supaya
    # detail constraint DB tidak bocor; sqlstate dan nama constraint
    # dicatat di log server untuk penelusuran.
    code = integrity_sqlstate(exc)
    constraint = integrity_constraint(exc)
    if is_unique_violation(exc):
        logger.warning("Konflik unik %s %s constraint=%s sqlstate=%s",
                       request.method, request.url.path, constraint, code)
        # Pesan per constraint yang dikenal (D10): operator tahu field
        # mana yang bentrok tanpa nama constraint internal bocor.
        detail = {
            "uq_onu_olt_serial": "Serial Number is already used by another ONU on this OLT",
            "uq_onu_ponport_index": "ONU ID is already used on this PON",
            "uq_onus_customer_id_active": "Customer ID is already used by another ONU",
            "uq_onu_splitter_port": "Splitter port is already used by another ONU",
            "uq_jobs_active_per_onu": "A similar job for this ONU is still running",
        }.get(constraint or "", "Data conflicts with existing data")
        return _no_store_json(status_code=409, content={"detail": detail})
    if is_fk_violation(exc):
        logger.warning("Konflik FK %s %s constraint=%s sqlstate=%s",
                       request.method, request.url.path, constraint, code)
        return _no_store_json(status_code=409, content={"detail": "Data is still referenced by other data"})
    logger.exception("IntegrityError bukan konflik klien pada %s %s constraint=%s sqlstate=%s",
                     request.method, request.url.path, constraint, code)
    return _no_store_json(status_code=500, content={"detail": "Internal server error"})


@app.exception_handler(DBAPIError)
async def dbapi_error_handler(request: Request, exc: DBAPIError) -> JSONResponse:
    # Deadlock/serialization failure (40P01/40001) pada jalur API
    # adalah konflik kunci sesaat, bukan kerusakan server: Postgres
    # sudah membatalkan transaksi korban utuh, jadi tidak ada
    # tulisan parsial dan operator cukup mencoba lagi. Bentuk lama
    # jatuh ke handler generik 500 "Kesalahan internal" + traceback,
    # menyamarkan konflik yang bisa pulih sendiri sebagai bug
    # (kelas yang sama dengan pesan job worker putaran 116; jalur
    # tulis API berkunci baris seperti pon_change_zone dan update
    # splitter memang bisa menjadi korban). DBAPIError lain tetap
    # 500 tercatat penuh: kegagalan koneksi/skema bukan konflik
    # klien. Handler IntegrityError/DataError yang lebih spesifik
    # tetap menang lewat urutan MRO Starlette.
    if is_deadlock_or_serialization(exc):
        logger.warning("Konflik kunci basis data sesaat %s %s",
                       request.method, request.url.path)
        return _no_store_json(
            status_code=409,
            content={"detail": "Temporary database lock conflict; try again"})
    logger.exception("DBAPIError tak tertangani pada %s %s",
                     request.method, request.url.path)
    return _no_store_json(status_code=500,
                        content={"detail": "Internal server error"})


@app.exception_handler(DataError)
async def data_error_handler(request: Request, exc: DataError) -> JSONResponse:
    # Jaring pengaman temuan T7: nilai di luar rentang kolom (SQLSTATE
    # 22003 numeric_value_out_of_range, mis. id di atas bigint yang lolos
    # batas skema) adalah kesalahan klien 422, bukan 500. Batas le pada
    # parameter id tetap jalur utama; handler ini menutup celah yang
    # tersisa. DataError lain (mis. string terlalu panjang 22001, atau
    # teks tak terbaca sebagai angka 22P02 dari id salah tipe di body
    # bebas) juga berasal dari nilai klien, jadi sama-sama 422; sisanya
    # dicatat 500. 22021 (character_not_in_repertoire) adalah byte NUL
    # atau urutan tak sah pada teks klien (q, nama, serial): Postgres
    # menolaknya di parameter teks mana pun, jadi tanpa pemetaan ini
    # satu karakter kontrol menjawab 500 seolah server rusak
    # (putaran 115).
    orig = getattr(exc, "orig", None)
    code = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
    if code in ("22003", "22001", "22P02", "22021"):
        logger.warning("DataError nilai klien %s %s sqlstate=%s",
                       request.method, request.url.path, code)
        return _no_store_json(status_code=422,
                            content={"detail": "Value is outside the valid range"})
    logger.exception("DataError tak terduga pada %s %s sqlstate=%s",
                     request.method, request.url.path, code)
    return _no_store_json(status_code=500, content={"detail": "Internal server error"})


@app.get("/healthz")
async def healthz(db: AsyncSession = Depends(get_db),
                  response: Response = None):
    """Kesehatan API untuk gerbang deploy dan pemantau luar.

    SELECT 1 berbatas 2 detik (putaran 169): bentuk lama menjawab
    ok walau PostgreSQL mati, sehingga update.sh menganggap
    deploy sehat dan pemantau tidak pernah tahu DB tumbang.
    Kegagalan DB menjawab 503; keadaan worker tetap urusan
    /api/system/status, bukan endpoint tanpa autentikasi ini.
    """
    # Status kesehatan tidak boleh basi dari cache (putaran 569,
    # pola _no_store_json pada cabang 503 di bawah).
    if response is not None:
        response.headers["Cache-Control"] = "no-store"
    try:
        await asyncio.wait_for(db.execute(text("SELECT 1")), timeout=2)
    except Exception:
        try:
            await db.rollback()
        except Exception:
            pass
        return _no_store_json(status_code=503,
                            content={"status": "error", "db": False})
    return {"status": "ok", "db": True}

@app.get("/api/system/status", response_model=SystemStatusOut)
async def system_status(
    response: Response,
    user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
) -> dict:
    """PRD 3.3 header indicator + popover. Worker alive = heartbeat < 2 min (c12)."""
    # Dipolling header tiap 30 detik dan membawa heartbeat +
    # hitungan job ter-scope: no-store pola GET terautentikasi
    # lain (putaran 296), supaya indikator tidak menampilkan
    # worker_alive basi dari cache heuristik.
    response.headers["Cache-Control"] = "no-store"
    scope = scope_olt_ids(user)
    now = datetime.now(UTC)
    # Satu pernyataan untuk keempat nilai (putaran 96): endpoint ini
    # dipolling header tiap 30 detik per klien, dan bentuk lama
    # membayar tiga round trip (get heartbeat, agregat job, scalar
    # sinkron terakhir) untuk empat nilai indeks. Pending + macet
    # tetap satu agregat FILTER atas himpunan pending yang sama
    # sebagai subquery dua kolom. count() bukan count(id): PK
    # non-null, hasil sama, index-only lebih mudah.
    # Macet = sudah boleh diklaim (run_after lewat) tetapi tidak diklaim
    # lebih dari JOB_STALLED_AFTER. Job dalam masa backoff atau penundaan
    # (run_after di masa depan) menunggu dengan sengaja; menghitungnya
    # dari created_at menyalakan "Sistem tertunda" palsu setiap ada retry.
    counts = scoped(
        select(
            func.count().label("pending"),
            func.count().filter(
                Job.run_after <= now - JOB_STALLED_AFTER).label("stalled"),
        ).select_from(Job).where(Job.status == "pending"),
        Job.olt_id, scope).subquery()
    stmt = select(
        select(Setting.updated_at)
        .where(Setting.key == "worker_heartbeat").scalar_subquery(),
        counts.c.pending,
        counts.c.stalled,
        olt_repo.last_sync_stmt(scope).scalar_subquery(),
    ).select_from(counts)
    last, pending, stalled, last_poll_at = (await db.execute(stmt)).one()
    return {
        # Umur dinilai dua sisi (putaran 426): cap heartbeat masa
        # depan (jam melompat mundur/suntingan manual) berumur
        # negatif dan lolos batas atas saja selamanya sampai cap
        # itu lewat, mengklaim worker mati tetap hidup. Pola cap
        # potret masa depan kedaluwarsa putaran 199; worker hidup
        # menulis ulang heartbeat tiap 30 detik dan menyembuhkan
        # capnya sendiri. Cap mentah tetap dikembalikan di bawah.
        "worker_alive": last is not None
        and timedelta(0) <= now - last < WORKER_ALIVE,
        "worker_heartbeat_at": last,
        "jobs_pending": pending or 0,
        "jobs_stalled": stalled or 0,
        "last_poll_at": last_poll_at,
    }


# onu_actions sebelum onus: path /{onu_id}/... tidak boleh ketelan /{serial} di onus.py.
for module in (auth, olts, onu_by_id, onu_actions, onu_traffic, onus, jobs, master_data,
               users, zones,
               onu_types, splitters, vlans, speed_profiles, onu_presets, activity_logs,
               graph_data, tr069, vpn):
    app.include_router(module.router)
app.include_router(tr069.onu_router)
app.include_router(vpn.cert_router)
for router in (network_masters.pools, network_masters.acls, network_masters.voip):
    app.include_router(router)


# Namespace cadangan di luar SPA (putaran 493): /api tanpa garis
# miring akhir, turunan /healthz/, dan dokumentasi yang dimatikan
# (/docs, /redoc, /openapi.json beserta turunannya) sebelumnya
# jatuh ke catch-all SPA dan dijawab 200 + index.html, sehingga
# pemantau /healthz/ melaporkan sehat walau DB mati dan klien
# yang salah alamat mengira endpoint-nya ada. Satu handler yang
# sama dengan catch-all /api/<path> di bawah; /healthz persis
# tetap rute kesehatan nyata di atas dan tidak ikut tertelan.
_RESERVED_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD",
                     "OPTIONS", "TRACE"]


# /healthz persis bermetode selain GET/HEAD (putaran 575):
# tanpa rute ini Starlette menjawab 405 bawaannya sendiri
# (Allow: GET tanpa HEAD padahal HeadMiddleware melayani HEAD,
# detail "Method Not Allowed" beda kapital dari 405 /api).
# Handler yang sama dengan catch-all di bawah; GET/HEAD tetap
# rute kesehatan nyata di atas dan tidak ikut tertelan.
@app.api_route("/healthz",
               methods=["POST", "PUT", "PATCH", "DELETE", "TRACE",
                        "OPTIONS"],
               include_in_schema=False)
@app.api_route("/api", methods=_RESERVED_METHODS,
               include_in_schema=False)
@app.api_route("/api/{full_path:path}", methods=_RESERVED_METHODS,
               include_in_schema=False)
@app.api_route("/healthz/{full_path:path}", methods=_RESERVED_METHODS,
               include_in_schema=False)
@app.api_route("/docs", methods=_RESERVED_METHODS,
               include_in_schema=False)
@app.api_route("/docs/{full_path:path}", methods=_RESERVED_METHODS,
               include_in_schema=False)
@app.api_route("/redoc", methods=_RESERVED_METHODS,
               include_in_schema=False)
@app.api_route("/redoc/{full_path:path}", methods=_RESERVED_METHODS,
               include_in_schema=False)
@app.api_route("/openapi.json", methods=_RESERVED_METHODS,
               include_in_schema=False)
@app.api_route("/openapi.json/{full_path:path}",
               methods=_RESERVED_METHODS, include_in_schema=False)
async def api_not_found(request: Request,
                        full_path: str = "") -> JSONResponse:
    # Didaftarkan SETELAH semua router API dan SEBELUM catch-all SPA di bawah:
    # path /api/ yang tidak dikenal sebelumnya jatuh ke SPA dan dibalas 200 +
    # HTML, sehingga klien API yang salah ketik endpoint mengira sukses.
    # Route ini hanya tercapai bila tidak ada router yang cocok.
    # Path yang dikenal dengan metode yang salah adalah 405, bukan
    # 404: catch-all ini cocok untuk semua metode sehingga
    # menelan 405 bawaan Starlette (putaran 99). Kecocokan parsial
    # (path cocok, metode tidak) dari route nyata menentukan
    # header Allow; tanpa kecocokan parsial path memang tidak ada.
    from starlette.routing import Match

    # Kandidat parsial dari indeks rute yang sama dengan gerbang
    # middleware (putaran 498): bentuk lama memindai linear
    # seluruh rute dengan route.matches per path hantu/metode
    # salah (159 panggilan terukur), padahal yang mungkin cocok
    # parsial hanya ember segmen+sumber daya yang sama untuk
    # metode apa pun plus rute liar. Indeks itu sudah menyaring
    # rute non-API (catch-all SPA cocok parsial untuk semua
    # path) dan catch-all ini sendiri. Metode di luar daftar
    # cadangan membuat catch-all /api/{full_path:path} sendiri
    # cocok parsial pada pindai lama, jadi metode cadangannya
    # ikut Allow persis seperti sebelumnya. Aplikasi asing
    # (bukan app modul ini) tetap dipindai apa adanya.
    path = str(request.scope.get("path") or "")
    if path == "/healthz":
        # Rute kesehatan GET di luar indeks kandidat /api/;
        # HEAD dilayani HeadMiddleware (putaran 575).
        return _no_store_json(
            status_code=405, content={"detail": "Method not allowed"},
            headers={"Allow": "GET, HEAD"})
    if request.app is app:
        candidates = [route for _position, route
                      in _route_candidates(path)]
        allowed: set[str] = set()
        if path.startswith("/api/") \
                and request.method not in _RESERVED_METHODS:
            allowed |= set(_RESERVED_METHODS)
    else:
        candidates = [
            route for route in request.app.routes
            if getattr(route, "path", "").startswith("/api/")]
        allowed = set()
    for route in candidates:
        match, _ = route.matches(request.scope)
        if match == Match.PARTIAL:
            allowed |= set(getattr(route, "methods", None) or ())
    if allowed:
        # HEAD dilayani HeadMiddleware untuk setiap rute GET
        # (putaran 338 A338-2), jadi Allow wajib menyebutnya
        # walau rute FastAPI hanya mendaftarkan GET.
        if "GET" in allowed:
            allowed.add("HEAD")
        return _no_store_json(
            status_code=405, content={"detail": "Method not allowed"},
            headers={"Allow": ", ".join(sorted(allowed))})
    return _no_store_json(status_code=404, content={"detail": "Not found"})

class HashedAssetStaticFiles(StaticFiles):
    """Aset build Vite ber-hash isi boleh di-cache immutable.

    Nama berkas /assets memuat hash isinya (vendor-DeE9Ocj4.js):
    isi berubah berarti nama berubah, dan index.html penunjuknya
    sudah no-cache, jadi salinan tersimpan tidak pernah basi.
    Tanpa Cache-Control browser merevalidasi tiap chunk (74
    berkas di dist saat putaran 456) pada tiap muat halaman dan
    tiap jawaban 200 di-gzip ulang ApiGZipMiddleware. Berkas
    tanpa pola hash 8 karakter Vite tidak ikut: namanya bisa
    menunjuk isi baru, jadi header bawaannya dibiarkan.
    Jawaban 304 revalidasi pertama membawa header yang sama
    supaya browser berhenti merevalidasi sesudahnya."""

    _HASHED_NAME = re.compile(r"-[A-Za-z0-9_-]{8}\.[^.]+$")

    def lookup_path(self, path):
        # Path aset aneh adalah aset tak dikenal (404), bukan
        # 500 (putaran 627): NUL terdekode (%00) meledak
        # ValueError di realpath StaticFiles, symlink melingkar
        # meledak OSError ELOOP di stat-nya; keduanya lolos
        # penjaga ENAMETOOLONG get_response. PermissionError
        # diteruskan supaya jawaban 401 bawaannya tidak berubah.
        try:
            return super().lookup_path(path)
        except PermissionError:
            raise
        except (OSError, RuntimeError, ValueError):
            return "", None

    def file_response(self, full_path, stat_result, scope):
        response = super().file_response(full_path, stat_result, scope)
        if response.status_code in (200, 304) and self._HASHED_NAME.search(
                Path(full_path).name):
            response.headers["Cache-Control"] = (
                "public, max-age=31536000, immutable")
        return response


# ponytail: sajikan frontend build dari API sendiri, satu port saja, no nginx/caddy.
# skipped: CDN/edge caching terpisah, add kalau trafik butuh itu.
FRONTEND_DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"
if FRONTEND_DIST.is_dir():
    app.mount("/assets", HashedAssetStaticFiles(
        directory=FRONTEND_DIST / "assets"), name="assets")

    @app.get("/{full_path:path}")
    async def spa(full_path: str) -> FileResponse:
        # Namespace cadangan (API, healthz, dokumentasi yang
        # dimatikan) sudah dijawab 404 JSON oleh api_not_found
        # di atas sebelum catch-all ini tercapai (putaran 493).
        # Path traversal (temuan kritis K1): full_path bisa memuat segmen
        # ".." (termasuk varian ter-encode yang sudah didecode Starlette)
        # dan symlink di dalam dist bisa menunjuk keluar. Kandidat wajib
        # di-resolve dan hasil resolve-nya wajib berada di dalam dist;
        # selain itu sajikan index.html seperti rute SPA biasa. Tanpa
        # penjaga ini berkas arbitrer (config.ini, .env, kode sumber)
        # terbaca tanpa autentikasi.
        # Path yang tidak bisa dinilai filesystem adalah rute
        # SPA tak dikenal, bukan 500 (putaran 627): NUL
        # terdekode (%00) meledak ValueError di resolve, segmen
        # melebihi batas nama berkas meledak OSError
        # ENAMETOOLONG di is_file, symlink melingkar di dist
        # meledak RuntimeError. Kandidat yang gagal dinilai
        # tidak terbukti berkas di dalam dist, jadi jatuh ke
        # index.html di bawah seperti rute tak dikenal lain.
        try:
            candidate = (FRONTEND_DIST / full_path).resolve()
            is_dist_file = bool(full_path) and candidate.is_file() \
                and candidate.is_relative_to(FRONTEND_DIST.resolve())
        except (OSError, RuntimeError, ValueError):
            candidate, is_dist_file = None, False
        if is_dist_file:
            # GET /index.html menunjuk berkas yang sama dengan
            # jawaban rute SPA di bawah: header no-cache-nya wajib
            # ikut, kalau tidak browser menyimpan heuristik
            # penunjuk bundel lama sesudah deploy (putaran 617).
            if candidate == (FRONTEND_DIST / "index.html").resolve():
                return FileResponse(
                    candidate, headers={"Cache-Control": "no-cache"})
            return FileResponse(candidate)
        # no-cache = browser WAJIB revalidasi tiap muat (ETag 304 kalau sama).
        # Tanpa ini browser menyimpan index.html secara heuristik dan tab SPA
        # lama terus menjalankan bundel basi setelah deploy (bug tabel ghost
        # yang terlihat lagi padahal sudah di-fix, laporan 2026-10-29).
        return FileResponse(FRONTEND_DIST / "index.html",
                            headers={"Cache-Control": "no-cache"})
