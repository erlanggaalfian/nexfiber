import asyncio
import logging
import signal
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

from urllib.parse import parse_qsl

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.routing import APIRoute
from fastapi.staticfiles import StaticFiles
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

# Token SSE dan token unduh VPN lewat URL (EventSource dan
# /tool fetch tidak bisa mengirim header): log akses uvicorn
# mencatat path+query utuh, jadi sensor dipasang sejak modul
# dimuat, sebelum permintaan pertama sempat tercatat.
install_access_log_redaction()

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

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
                                (b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})


app.add_middleware(BodySizeLimitMiddleware)


def _route_requires_auth(route: APIRoute) -> bool:
    """Rute ini menuntut sesi lewat get_current_user (langsung atau
    lewat require_roles)?

    get_optional_user SENGAJA tidak dihitung: rute itu punya jalur
    otorisasi kedua tanpa header (token download MikroTik), jadi
    gerbang query-nya berlaku juga tanpa header Authorization.
    """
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
    """APIRoute yang cocok penuh dengan scope, atau None."""
    for route in app.routes:
        if not isinstance(route, APIRoute):
            continue
        match, _child = route.matches(scope)
        if match is Match.FULL:
            return route
    return None


def _allowed_query_params(scope) -> set[str] | None:
    """Nama query sah rute yang cocok penuh dengan scope, atau None.

    None berarti tidak ada APIRoute yang cocok penuh (404/405
    routing yang menjawab, bukan gerbang ini). Nama sah adalah
    alias parameter query rute (nama yang benar-benar diterima
    FastAPI), termasuk parameter dari sub-dependency.
    """
    route = _matched_route(scope)
    if route is None:
        return None
    return {p.alias or p.name for p in route.dependant.query_params}


class UnknownQueryParamMiddleware:
    """ASGI murni: parameter query tak dikenal dijawab 422 (A157-3).

    FastAPI mengabaikan query yang tidak dideklarasikan rute:
    salah ketik nama filter (mis. `onu_status` untuk alias
    `status`, atau `Page` untuk `page`) sebelumnya menjawab daftar
    tanpa saringan seolah filter tidak dipasang. Body request
    sudah ketat lewat extra=forbid skema; gerbang ini menyamakan
    perlakuan query string.

    Urutan auth lama dipertahankan: rute ber-auth tanpa header
    Authorization diteruskan apa adanya supaya 401 menjawab
    seperti sebelumnya (validasi parameter FastAPI pun kalah dari
    401 pada permintaan tanpa sesi). Rute publik dan rute
    berjalur token tanpa header tetap digerbangi.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        # OPTIONS adalah preflight CORS: diteruskan ke
        # CORSMiddleware, bukan dinilai gerbang query ini.
        if scope.get("type") != "http"\
                or scope.get("method") == "OPTIONS"\
                or not str(scope.get("path") or "").startswith("/api/"):
            await self.app(scope, receive, send)
            return
        raw_query = scope.get("query_string") or b""
        if not raw_query:
            await self.app(scope, receive, send)
            return
        names = {name for name, _value in parse_qsl(
            raw_query.decode("latin-1"), keep_blank_values=True)}
        if not names:
            await self.app(scope, receive, send)
            return
        allowed = _allowed_query_params(scope)
        if allowed is None:
            await self.app(scope, receive, send)
            return
        unknown = sorted(names - allowed)
        if not unknown:
            await self.app(scope, receive, send)
            return
        headers = dict(scope.get("headers") or [])
        if b"authorization" not in headers:
            for route in app.routes:
                if not isinstance(route, APIRoute):
                    continue
                match, _child = route.matches(scope)
                if match is Match.FULL:
                    if _route_requires_auth(route):
                        await self.app(scope, receive, send)
                        return
                    break
        body = JSONResponse(
            status_code=422,
            content={"detail": "Unknown query parameter: "
                     f"{short_names(unknown)}"}).body
        await send({"type": "http.response.start", "status": 422,
                    "headers": [(b"content-type", b"application/json"),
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
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http" \
                or scope.get("method") not in (
                    "POST", "PUT", "PATCH", "DELETE") \
                or not str(scope.get("path") or "").startswith("/api/"):
            await self.app(scope, receive, send)
            return
        route = _matched_route(scope)
        if route is None or route.dependant.body_params:
            await self.app(scope, receive, send)
            return
        headers = dict(scope.get("headers") or [])
        if b"authorization" not in headers \
                and _route_requires_auth(route):
            await self.app(scope, receive, send)
            return
        chunks: list[bytes] = []
        while True:
            message = await receive()
            if message.get("type") == "http.disconnect":
                return
            if message.get("type") != "http.request":
                continue
            chunks.append(message.get("body") or b"")
            if not message.get("more_body"):
                break
        body = b"".join(chunks)
        if body.strip() in (b"", b"{}", b"[]", b"null"):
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
                                (b"content-length",
                                 str(len(payload)).encode())]})
        await send({"type": "http.response.body", "body": payload})


app.add_middleware(UnexpectedBodyMiddleware)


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
    return JSONResponse(status_code=422,
                        content={"detail": format_validation_errors(exc.errors())})


@app.exception_handler(AppError)
async def app_error_handler(request: Request, exc: AppError) -> JSONResponse:
    return JSONResponse(status_code=exc.status_code,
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
    return JSONResponse(status_code=422,
                        content={"detail": format_validation_errors(exc.errors())})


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
    return JSONResponse(status_code=422, content={"detail": str(exc) or "Invalid input"})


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
    return JSONResponse(status_code=409,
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
    return JSONResponse(status_code=500,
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
        return JSONResponse(status_code=409, content={"detail": detail})
    if is_fk_violation(exc):
        logger.warning("Konflik FK %s %s constraint=%s sqlstate=%s",
                       request.method, request.url.path, constraint, code)
        return JSONResponse(status_code=409, content={"detail": "Data is still referenced by other data"})
    logger.exception("IntegrityError bukan konflik klien pada %s %s constraint=%s sqlstate=%s",
                     request.method, request.url.path, constraint, code)
    return JSONResponse(status_code=500, content={"detail": "Internal server error"})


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
        return JSONResponse(
            status_code=409,
            content={"detail": "Temporary database lock conflict; try again"})
    logger.exception("DBAPIError tak tertangani pada %s %s",
                     request.method, request.url.path)
    return JSONResponse(status_code=500,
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
        return JSONResponse(status_code=422,
                            content={"detail": "Value is outside the valid range"})
    logger.exception("DataError tak terduga pada %s %s sqlstate=%s",
                     request.method, request.url.path, code)
    return JSONResponse(status_code=500, content={"detail": "Internal server error"})


@app.get("/healthz")
async def healthz(db: AsyncSession = Depends(get_db)):
    """Kesehatan API untuk gerbang deploy dan pemantau luar.

    SELECT 1 berbatas 2 detik (putaran 169): bentuk lama menjawab
    ok walau PostgreSQL mati, sehingga update.sh menganggap
    deploy sehat dan pemantau tidak pernah tahu DB tumbang.
    Kegagalan DB menjawab 503; keadaan worker tetap urusan
    /api/system/status, bukan endpoint tanpa autentikasi ini.
    """
    try:
        await asyncio.wait_for(db.execute(text("SELECT 1")), timeout=2)
    except Exception:
        try:
            await db.rollback()
        except Exception:
            pass
        return JSONResponse(status_code=503,
                            content={"status": "error", "db": False})
    return {"status": "ok", "db": True}

@app.get("/api/system/status", response_model=SystemStatusOut)
async def system_status(
    user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
) -> dict:
    """PRD 3.3 header indicator + popover. Worker alive = heartbeat < 2 min (c12)."""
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
        "worker_alive": last is not None and now - last < WORKER_ALIVE,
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


@app.api_route("/api/{full_path:path}",
               methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"],
               include_in_schema=False)
async def api_not_found(request: Request, full_path: str) -> JSONResponse:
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

    allowed: set[str] = set()
    for route in request.app.routes:
        # Catch-all SPA (/{full_path:path}, GET) cocok parsial
        # untuk semua path: tanpa saringan ini setiap path API
        # hantu ber-metode selain GET ikut dijawab 405.
        if not getattr(route, "path", "").startswith("/api/"):
            continue
        match, _ = route.matches(request.scope)
        if match == Match.PARTIAL:
            allowed |= set(getattr(route, "methods", None) or ())
    if allowed:
        return JSONResponse(
            status_code=405, content={"detail": "Method not allowed"},
            headers={"Allow": ", ".join(sorted(allowed))})
    return JSONResponse(status_code=404, content={"detail": "Not found"})

# ponytail: sajikan frontend build dari API sendiri, satu port saja, no nginx/caddy.
# skipped: CDN/edge caching terpisah, add kalau trafik butuh itu.
FRONTEND_DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"
if FRONTEND_DIST.is_dir():
    app.mount("/assets", StaticFiles(directory=FRONTEND_DIST / "assets"), name="assets")

    @app.get("/{full_path:path}")
    async def spa(full_path: str) -> FileResponse:
        # Path dokumentasi API yang dimatikan (putaran 265)
        # menjawab 404 jujur, bukan index.html SPA ber-200 yang
        # menyamar seolah endpoint-nya ada.
        if full_path in ("openapi.json", "docs", "redoc"):
            return JSONResponse(status_code=404,
                                content={"detail": "Not found"})
        # Path traversal (temuan kritis K1): full_path bisa memuat segmen
        # ".." (termasuk varian ter-encode yang sudah didecode Starlette)
        # dan symlink di dalam dist bisa menunjuk keluar. Kandidat wajib
        # di-resolve dan hasil resolve-nya wajib berada di dalam dist;
        # selain itu sajikan index.html seperti rute SPA biasa. Tanpa
        # penjaga ini berkas arbitrer (config.ini, .env, kode sumber)
        # terbaca tanpa autentikasi.
        candidate = (FRONTEND_DIST / full_path).resolve()
        if full_path and candidate.is_file()\
                and candidate.is_relative_to(FRONTEND_DIST.resolve()):
            return FileResponse(candidate)
        # no-cache = browser WAJIB revalidasi tiap muat (ETag 304 kalau sama).
        # Tanpa ini browser menyimpan index.html secara heuristik dan tab SPA
        # lama terus menjalankan bundel basi setelah deploy (bug tabel ghost
        # yang terlihat lagi padahal sudah di-fix, laporan 2026-10-29).
        return FileResponse(FRONTEND_DIST / "index.html",
                            headers={"Cache-Control": "no-cache"})
