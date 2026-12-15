from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_db
from app.core.deps import get_current_user
from app.core.rbac import scope_olt_ids
from app.core.security import SSE_TOKEN_SECONDS, create_sse_token, decode_sse_token, password_token_claim, token_user_id
from app.models.user import User
from app.schemas.job import JobOut, JobSummaryOut
from app.services import auth_service, job_service
from app.schemas.base import DigitInt, PathId, QueryIdInt

router = APIRouter(tags=["jobs"])


class SseTokenResponse(BaseModel):
    token: str
    expires_in: int

@router.get("/api/jobs", response_model=list[JobSummaryOut])
async def list_jobs(response: Response,
                    status: Literal["pending", "running", "success", "failed", "cancelled"] | None = None,
                    olt_id: QueryIdInt | None = None,
                    onu_id: QueryIdInt | None = None, limit: DigitInt = Query(50, ge=1, le=200),
                    offset: DigitInt = Query(0, ge=0, le=1_000_000),
                    db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    # Bentuk respons tetap daftar polos; total dikirim lewat header
    # X-Total-Count dan offset membuka halaman berikutnya, supaya job
    # lebih tua dari 200 terbaru tetap terjangkau. Baris daftar
    # ringkas (JobSummaryOut, putaran 162 E): payload dan result
    # tidak ikut — keduanya dibaca per job lewat GET /api/jobs/{id}
    # dan stream SSE yang tetap JobOut penuh.
    scope = scope_olt_ids(user)
    jobs, total = await job_service.list_job_summaries_with_total(
        db, scope, status=status, olt_id=olt_id, onu_id=onu_id,
        limit=limit, offset=offset)
    response.headers["X-Total-Count"] = str(total)
    # Respons job tetap no-store seperti detail: error_message bisa
    # memuat gema teks perangkat walau sudah disensor.
    response.headers["Cache-Control"] = "no-store"
    return jobs

@router.get("/api/jobs/{job_id}", response_model=JobOut)
async def get_job(job_id: PathId, response: Response,
                  db: AsyncSession = Depends(get_db),
                  user: User = Depends(get_current_user)):
    job = await job_service.get_job(db, job_id, scope_olt_ids(user), viewer=user)
    response.headers["Cache-Control"] = "no-store"
    return job_service.redact_job(job, user)

@router.post("/api/jobs/{job_id}/cancel", response_model=JobOut)
async def cancel_job(job_id: PathId, response: Response,
                     db: AsyncSession = Depends(get_db),
                     user: User = Depends(get_current_user)):
    job = await job_service.cancel_job(db, job_id, scope_olt_ids(user), viewer=user)
    # JobOut yang sama dengan detail job: no-store yang sama
    # (putaran 256).
    response.headers["Cache-Control"] = "no-store"
    return job_service.redact_job(job, user)

@router.post("/api/stream/jobs/token", response_model=SseTokenResponse)
async def issue_sse_token(response: Response,
                          user: User = Depends(get_current_user)) -> SseTokenResponse:
    """Terbitkan token SSE sekali pakai untuk satu koneksi EventSource.

    Dipanggil dengan token akses di header Authorization (bukan query string),
    lalu frontend memakai token ini di URL EventSource. Berlaku
    SSE_TOKEN_SECONDS detik; saat koneksi pertama dibuka, jti-nya ditandai
    terpakai, sehingga token yang sama tidak bisa dipakai membuka koneksi
    kedua — frontend WAJIB meminta token baru tiap (re)koneksi, bukan memakai
    ulang token lama saat EventSource reconnect otomatis.
    """
    # Token SSE sekali pakai di badan respons: no-store pola
    # POST login/setup bertoken akses (putaran 271).
    response.headers["Cache-Control"] = "no-store"
    return SseTokenResponse(
        token=create_sse_token(user.id, user.role, user.password_hash),
        expires_in=SSE_TOKEN_SECONDS)


@router.get("/api/stream/jobs")
async def stream_jobs(token: str = Query("", max_length=512),
                      db: AsyncSession = Depends(get_db)) -> StreamingResponse:
    """Stream SSE HANYA menerima token SSE sekali pakai (bukan token akses).

    Token akses 8 jam tidak lagi boleh lewat query string URL: ia masuk access
    log/proxy dan bertahan lama bila bocor. Di sini token SSE divalidasi
    (typ=sse, exp, klaim ph vs password_hash, user aktif) dan ditolak bila
    jti-nya sudah terpakai; lalu jti ditandai terpakai SEBELUM stream dimulai.
    Exp HANYA gerbang di sini: validasi ulang di dalam stream (tiap 60 detik)
    memeriksa ph/user/scope lagi, tapi TIDAK memeriksa exp maupun "terpakai" —
    kalau tidak, stream yang sedang berjalan akan membunuh dirinya sendiri
    (tiap 120 detik karena exp). Koneksi kedua dengan token yang sama tetap
    ditolak di gerbang ini.
    """
    try:
        payload = decode_sse_token(token)
        user_id = token_user_id(payload)
        if user_id is None:
            raise ValueError("Invalid token sub claim")
    except Exception as exc:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid SSE token") from exc
    # Baris User + epoch pencabutan dalam satu statement
    # (user_and_revocation_state, pola jalur autentikasi):
    # bentuk lama membayar db.get(User) lalu db.get(Setting)
    # berurutan pada tiap (re)koneksi stream. Bagian jti
    # dinilai consume_sse_token di bawah, bukan di sini
    # (putaran 276 E).
    user, _jti_revoked, epoch = \
        await auth_service.user_and_revocation_state(db, user_id, None)
    if user is None or not user.is_active or user.deleted_at is not None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "User not found or inactive")
    # must_change_password ditegakkan seperti endpoint lain
    # (deps.get_current_user, putaran 600): token SSE yang
    # diterbitkan sebelum flag menyala tanpa ganti password
    # (klaim ph tetap cocok) tidak boleh membuka stream data
    # job. Dicek sebelum consume supaya penolakan ini tidak
    # ikut membakar jti-nya, pola penolakan epoch di bawah.
    if user.must_change_password:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "Password must be changed first (POST /api/auth/change-password)")
    ph = payload.get("ph")
    if ph is not None and ph != password_token_claim(user.password_hash):
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, "Token is no longer valid (password changed)")
    # Epoch pencabutan logout (T5): token SSE yang diterbitkan sebelum
    # logout tidak boleh membuka stream baru sesudahnya, walau umurnya
    # 120 detik belum habis. Dicek sebelum consume supaya penolakan ini
    # tidak ikut membakar jti-nya.
    if auth_service.token_revoked_by_epoch(payload, epoch):
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, "Token is no longer valid (logout)")
    jti, exp = payload.get("jti"), payload.get("exp")
    if not isinstance(jti, str) or not isinstance(exp, (int, float)):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid SSE token")
    # Cek + catat atomik dalam satu kunci: dua koneksi bersamaan dengan
    # token yang sama tidak bisa sama-sama lolos gerbang sekali-pakai.
    if not await auth_service.consume_sse_token(db, jti, exp):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "SSE token has already been used")
    await db.commit()
    # Token mentah diteruskan supaya stream_job_events bisa memvalidasi penuh
    # (decode + exp + klaim ph) dan menghitung ulang scope tiap 60 detik.
    # Tanpa ini, stream hanya mengandalkan user awal yang sudah didecode sekali.
    # Frame membawa JobOut penuh yang sama dengan detail job
    # no-store di atas (error_message bisa memuat gema teks
    # perangkat): no-store, bukan no-cache yang mengizinkan
    # cache menyimpan salinan frame per viewer (putaran 604).
    return StreamingResponse(
        job_service.stream_job_events(scope_olt_ids(user), viewer=user, token=token),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )
