from fastapi import APIRouter, Depends, Request, Response, status
from fastapi.security import OAuth2PasswordBearer
from pydantic import Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_db
from app.core.deps import get_current_user, get_logout_user
from app.core.exceptions import NotFoundError
from app.core.security import decode_access_token
from app.models.user import User
from app.schemas.auth import LoginRequest, MeResponse, SetupRequest, SetupStatus, TokenResponse
from app.schemas.base import RequestModel
from app.services import auth_service

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/auth/login")


class ChangePasswordRequest(RequestModel):
    """Skema lokal di router (bukan schemas/auth.py) supaya endpoint ini tidak
    bergantung pada file di luar kepemilikan area ini. Aturan sama dengan
    UserCreate: password baru tanpa panjang minimum (keputusan pemilik
    2026-12-05), maks 128."""

    old_password: str = Field(max_length=128)
    new_password: str = Field(min_length=1, max_length=128)

router = APIRouter(prefix="/api/auth", tags=["auth"])

@router.post("/login", response_model=TokenResponse)
async def login(
    body: LoginRequest, request: Request, response: Response,
    db: AsyncSession = Depends(get_db)
) -> TokenResponse:
    ip = request.client.host if request.client else "-"
    token = await auth_service.login(db, body.username, body.password, ip)
    # Respons membawa token akses: tidak boleh tertinggal di
    # cache browser/proxy (putaran 256, pola A253-1).
    response.headers["Cache-Control"] = "no-store"
    return TokenResponse(access_token=token)

@router.get("/setup", response_model=SetupStatus)
async def setup_status(response: Response,
                       db: AsyncSession = Depends(get_db)) -> SetupStatus:
    # Status setup menentukan halaman pertama: no-store pola
    # respons auth lain supaya cache tidak menyajikan
    # "perlu setup" basi sesudah superadmin pertama dibuat
    # (putaran 294).
    response.headers["Cache-Control"] = "no-store"
    return SetupStatus(needed=await auth_service.needs_setup(db))

@router.post("/setup", response_model=TokenResponse,
             status_code=status.HTTP_201_CREATED)
async def setup(body: SetupRequest, response: Response,
                db: AsyncSession = Depends(get_db)) -> TokenResponse:
    if not await auth_service.needs_setup(db):
        raise NotFoundError("Not found")
    token = await auth_service.setup(db, body.username, body.full_name, body.password)
    response.headers["Cache-Control"] = "no-store"
    return TokenResponse(access_token=token)

@router.post("/logout", status_code=204)
async def logout(db: AsyncSession = Depends(get_db),
                 user: User = Depends(get_logout_user),
                 token: str = Depends(oauth2_scheme)) -> None:
    """Logout server-side: jti token ini dicatat di daftar revoked (tabel
    settings) sehingga deps menolaknya pada request berikutnya, meski belum
    kedaluwarsa. Idempotent (putaran 328 F328-1): get_logout_user menerima
    token bertanda tangan sah yang sudah tercabut oleh logout sebelumnya,
    jadi klik ganda dan retry menjawab 204, bukan 401; token tanpa jti
    (diterbitkan sebelum perubahan ini) tidak punya jti untuk dicatat
    tetapi epoch pencabutan tetap dicatat. Frontend tetap harus membuang
    token dari localStorage-nya sendiri."""
    # get_logout_user sudah mendekode token yang sama dengan
    # sukses, jadi decode ulang ini tidak gagal dalam praktik;
    # bila gagal, epoch di bawah tetap dicatat (pengguna sudah
    # teridentifikasi) alih-alih kembali diam tanpa pencabutan.
    try:
        payload = decode_access_token(token)
    except Exception:
        payload = {}
    jti, exp = payload.get("jti"), payload.get("exp")
    if isinstance(jti, str) and isinstance(exp, (int, float)):
        await auth_service.record_token_jti(db, auth_service.REVOKED_TOKENS_KEY, jti, exp)
    # Epoch pencabutan (T5): logout mematikan SEMUA token yang diterbitkan
    # sebelumnya untuk pengguna ini, termasuk token SSE yang jti-nya
    # berbeda dan stream yang sedang berjalan (validasi ulang stream
    # memeriksa epoch ini). Dicatat walau token ini tidak membawa jti.
    await auth_service.record_revocation_epoch(db, user.id)
    await db.commit()


@router.get("/me", response_model=MeResponse)
async def me(response: Response,
             user: User = Depends(get_current_user)) -> User:
    # Identitas pengguna (username/peran/admin_id) pada GET
    # yang bisa tertahan cache: no-store pola direktori
    # pengguna (putaran 271).
    response.headers["Cache-Control"] = "no-store"
    return user

@router.post("/change-password", status_code=204)
async def change_password(body: ChangePasswordRequest, request: Request,
                          db: AsyncSession = Depends(get_db),
                          user: User = Depends(get_current_user)) -> None:
    """Ganti password mandiri untuk user yang sedang login (semua role).

    Ini jalan keluar yang membuat penegakan must_change_password di frontend
    tidak menjadi jebakan: login tetap berhasil, tapi RequireAuth menampilkan
    form ganti password sampai flag dibersihkan, dan endpoint ini tidak
    membutuhkan manager. Password lama wajib benar; token lama otomatis
    tercabut karena password_hash berubah (klaim "ph" di deps).
    """
    ip = request.client.host if request.client else "-"
    await auth_service.change_password(db, user, body.old_password, body.new_password, ip=ip)
