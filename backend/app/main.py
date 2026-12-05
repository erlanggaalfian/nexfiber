import logging
import signal
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError as PydanticValidationError
from sqlalchemy import func, select
from sqlalchemy.exc import DataError, IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.db import engine, get_db
from app.core.deps import get_current_user
from app.core.exceptions import (
    AppError,
    format_validation_errors,
    integrity_constraint,
    integrity_sqlstate,
    is_fk_violation,
    is_unique_violation,
)
from app.drivers.errors import CommandValidationError
from app.core.rbac import scope_olt_ids, scoped
from app.models.job import Job
from app.models.setting import Setting
from app.models.user import User
from app.repositories import olt_repo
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
    meneruskan sinyal ke handler itu supaya urutan shutdown uvicorn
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
    _install_shutdown_signal_handlers()
    yield
    # Tutup pool sebelum uvicorn menutup loop: koneksi yang masih
    # terbuka dirobek dan memunculkan connection_lost pada log deploy.
    await engine.dispose()


app = FastAPI(title="Nexfiber API", lifespan=_lifespan)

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
        body = b'{"detail":"Body permintaan terlalu besar"}'
        await send({"type": "http.response.start", "status": 413,
                    "headers": [(b"content-type", b"application/json"),
                                (b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})


app.add_middleware(BodySizeLimitMiddleware)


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
    return JSONResponse(status_code=422, content={"detail": str(exc) or "Input tidak valid"})


logger = logging.getLogger("nexfiber.api")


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
                        content={"detail": "Kesalahan internal server"})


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
            "uq_onu_olt_serial": "Nomor seri sudah dipakai ONU lain di OLT ini",
            "uq_onu_ponport_index": "ONU ID sudah dipakai di PON ini",
            "uq_onus_customer_id_active": "ID pelanggan sudah dipakai ONU lain",
            "uq_onu_splitter_port": "Port splitter sudah dipakai ONU lain",
            "uq_jobs_active_per_onu": "Job sejenis untuk ONU ini masih berjalan",
        }.get(constraint or "", "Data bertentangan dengan data yang sudah ada")
        return JSONResponse(status_code=409, content={"detail": detail})
    if is_fk_violation(exc):
        logger.warning("Konflik FK %s %s constraint=%s sqlstate=%s",
                       request.method, request.url.path, constraint, code)
        return JSONResponse(status_code=409, content={"detail": "Data masih dirujuk data lain"})
    logger.exception("IntegrityError bukan konflik klien pada %s %s constraint=%s sqlstate=%s",
                     request.method, request.url.path, constraint, code)
    return JSONResponse(status_code=500, content={"detail": "Kesalahan internal server"})


@app.exception_handler(DataError)
async def data_error_handler(request: Request, exc: DataError) -> JSONResponse:
    # Jaring pengaman temuan T7: nilai di luar rentang kolom (SQLSTATE
    # 22003 numeric_value_out_of_range, mis. id di atas bigint yang lolos
    # batas skema) adalah kesalahan klien 422, bukan 500. Batas le pada
    # parameter id tetap jalur utama; handler ini menutup celah yang
    # tersisa. DataError lain (mis. string terlalu panjang 22001, atau
    # teks tak terbaca sebagai angka 22P02 dari id salah tipe di body
    # bebas) juga berasal dari nilai klien, jadi sama-sama 422; sisanya
    # dicatat 500.
    orig = getattr(exc, "orig", None)
    code = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
    if code in ("22003", "22001", "22P02"):
        logger.warning("DataError nilai klien %s %s sqlstate=%s",
                       request.method, request.url.path, code)
        return JSONResponse(status_code=422,
                            content={"detail": "Nilai di luar rentang yang sah"})
    logger.exception("DataError tak terduga pada %s %s sqlstate=%s",
                     request.method, request.url.path, code)
    return JSONResponse(status_code=500, content={"detail": "Kesalahan internal server"})


@app.get("/healthz")
async def healthz() -> dict:
    return {"status": "ok"}

@app.get("/api/system/status")
async def system_status(
    user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
) -> dict:
    """PRD 3.3 header indicator + popover. Worker alive = heartbeat < 2 min (c12)."""
    hb = await db.get(Setting, "worker_heartbeat")
    last = hb.updated_at if hb else None
    scope = scope_olt_ids(user)
    now = datetime.now(UTC)
    # Pending + macet dalam satu agregat FILTER atas himpunan pending
    # yang sama: endpoint ini dipolling header tiap 30 detik, jadi dua
    # scan indeks status per poll adalah kerja ganda. count() bukan
    # count(id): PK non-null, hasil sama, index-only lebih mudah.
    # Macet = sudah boleh diklaim (run_after lewat) tetapi tidak diklaim
    # lebih dari JOB_STALLED_AFTER. Job dalam masa backoff atau penundaan
    # (run_after di masa depan) menunggu dengan sengaja; menghitungnya
    # dari created_at menyalakan "Sistem tertunda" palsu setiap ada retry.
    counts = scoped(
        select(
            func.count(),
            func.count().filter(Job.run_after <= now - JOB_STALLED_AFTER),
        ).select_from(Job).where(Job.status == "pending"),
        Job.olt_id, scope)
    pending, stalled = (await db.execute(counts)).one()
    return {
        "worker_alive": last is not None and now - last < WORKER_ALIVE,
        "worker_heartbeat_at": last,
        "jobs_pending": pending or 0,
        "jobs_stalled": stalled or 0,
        "last_poll_at": await olt_repo.last_sync_at(db, scope),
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


@app.api_route("/api/{full_path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
async def api_not_found(full_path: str) -> JSONResponse:
    # Didaftarkan SETELAH semua router API dan SEBELUM catch-all SPA di bawah:
    # path /api/ yang tidak dikenal sebelumnya jatuh ke SPA dan dibalas 200 +
    # HTML, sehingga klien API yang salah ketik endpoint mengira sukses.
    # Route ini hanya tercapai bila tidak ada router yang cocok.
    return JSONResponse(status_code=404, content={"detail": "Not found"})

# ponytail: sajikan frontend build dari API sendiri, satu port saja, no nginx/caddy.
# skipped: CDN/edge caching terpisah, add kalau trafik butuh itu.
FRONTEND_DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"
if FRONTEND_DIST.is_dir():
    app.mount("/assets", StaticFiles(directory=FRONTEND_DIST / "assets"), name="assets")

    @app.get("/{full_path:path}")
    async def spa(full_path: str) -> FileResponse:
        # Path traversal (temuan kritis K1): full_path bisa memuat segmen
        # ".." (termasuk varian ter-encode yang sudah didecode Starlette)
        # dan symlink di dalam dist bisa menunjuk keluar. Kandidat wajib
        # di-resolve dan hasil resolve-nya wajib berada di dalam dist;
        # selain itu sajikan index.html seperti rute SPA biasa. Tanpa
        # penjaga ini berkas arbitrer (config.ini, .env, kode sumber)
        # terbaca tanpa autentikasi.
        candidate = (FRONTEND_DIST / full_path).resolve()
        if full_path and candidate.is_file() \
                and candidate.is_relative_to(FRONTEND_DIST.resolve()):
            return FileResponse(candidate)
        # no-cache = browser WAJIB revalidasi tiap muat (ETag 304 kalau sama).
        # Tanpa ini browser menyimpan index.html secara heuristik dan tab SPA
        # lama terus menjalankan bundel basi setelah deploy (bug tabel ghost
        # yang terlihat lagi padahal sudah di-fix, laporan 2026-10-29).
        return FileResponse(FRONTEND_DIST / "index.html",
                            headers={"Cache-Control": "no-cache"})
