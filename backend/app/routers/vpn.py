"""Endpoint VPN Tunnels (OpenVPN MikroTik) + download sertifikat/skrip.

Baca khusus MANAGERS; tulis tunnel dan pengaturan adalah baris
global yang menerapkan route di server, jadi hanya Superadmin
seperti katalog global lain (PRD 3.7, putaran 25). Skrip .rsc dan
berkas sertifikat bisa diunduh
sesi admin ATAU token URL (kebutuhan /tool fetch MikroTik tanpa sesi);
token hanya membuka download berkas tunnel, bukan API lain.
"""

from fastapi import APIRouter, Depends, Path, Query, Response, status
from fastapi.responses import FileResponse, PlainTextResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_db
from app.core.deps import get_optional_user, require_roles
from app.core.exceptions import ForbiddenError
from app.core.rbac import MANAGERS, SUPERADMIN
from app.models.user import User
from app.schemas.base import DigitInt, PathId
from app.schemas.vpn import (
    VpnListOut,
    VpnSettingsUpdate,
    VpnSyncOut,
    VpnTunnelCreate,
    VpnTunnelOut,
    VpnTunnelUpdate,
)
from app.services import vpn_service as svc

router = APIRouter(prefix="/api/settings/vpn-tunnels", tags=["vpn"])
cert_router = APIRouter(prefix="/api/vpn-cert", tags=["vpn"])
manager = require_roles(MANAGERS)
superadmin = require_roles({SUPERADMIN})


@router.get("", response_model=VpnListOut)
async def list_tunnels(response: Response,
                       limit: DigitInt | None = Query(None, ge=1, le=5000),
                       offset: DigitInt = Query(0, ge=0, le=1_000_000),
                       db: AsyncSession = Depends(get_db),
                       user: User = Depends(manager)):
    # Daftar membawa username tunnel, IP klien, dan route:
    # no-store pola A253-1 (putaran 256). Plafon daftar master
    # putaran 286 berlaku juga di sini (putaran 288): tanpa
    # limit halaman tunnels berplafon 5000, total global tetap
    # di field total dan header X-Total-Count.
    response.headers["Cache-Control"] = "no-store"
    result = await svc.list_tunnels(db, user, limit=limit, offset=offset)
    total = result["total"] if isinstance(result, dict) else result.total
    response.headers["X-Total-Count"] = str(total)
    return result


@router.post("", response_model=VpnTunnelOut, status_code=status.HTTP_201_CREATED)
async def create_tunnel(body: VpnTunnelCreate, response: Response,
                        db: AsyncSession = Depends(get_db),
                        user: User = Depends(superadmin)):
    # VpnTunnelOut yang sama dengan daftar no-store di atas
    # (username tunnel, IP klien, route): header yang sama
    # (putaran 271).
    response.headers["Cache-Control"] = "no-store"
    return await svc.create_tunnel(db, body.model_dump(), user)


# Rute /settings wajib terdaftar sebelum /{tunnel_id}:
# Starlette mencocokkan berurutan, dan PATCH
# /settings tertelan rute tunnel_id bila didaftarkan
# sesudahnya (putaran 304 A3).
# PATCH metode jujur pembaruan sebagian (putaran 296);
# PUT alias kompatibilitas semantik sama.
@router.patch("/settings", response_model=VpnListOut)
@router.put("/settings", response_model=VpnListOut)
async def put_settings(body: VpnSettingsUpdate, response: Response,
                       db: AsyncSession = Depends(get_db),
                       user: User = Depends(superadmin)):
    # Mengembalikan VpnListOut yang sama persis dengan GET
    # daftar: no-store yang sama (putaran 271).
    response.headers["Cache-Control"] = "no-store"
    await svc.update_settings(
        db, body.model_dump(exclude_unset=True), user.id)
    await db.commit()
    return await svc.list_tunnels(db, user)



@router.patch("/{tunnel_id}", response_model=VpnTunnelOut)
async def update_tunnel(tunnel_id: PathId, body: VpnTunnelUpdate,
                        response: Response,
                        db: AsyncSession = Depends(get_db),
                        user: User = Depends(superadmin)):
    response.headers["Cache-Control"] = "no-store"
    return await svc.update_tunnel(
        db, tunnel_id, body.model_dump(exclude_unset=True), user)


@router.delete("/{tunnel_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_tunnel(tunnel_id: PathId, db: AsyncSession = Depends(get_db),
                        user: User = Depends(superadmin)) -> None:
    await svc.delete_tunnel(db, tunnel_id, user)


@router.post("/sync", response_model=VpnSyncOut,
             response_model_exclude_none=True)
async def sync_tunnels(response: Response,
                       db: AsyncSession = Depends(get_db),
                       user: User = Depends(superadmin)):
    response.headers["Cache-Control"] = "no-store"
    return VpnSyncOut.model_validate(await svc.sync_status(db))


@router.get("/{tunnel_id}/mikrotik-script")
async def mikrotik_script(tunnel_id: PathId,
                          token: str | None = Query(None, max_length=128),
                          db: AsyncSession = Depends(get_db),
                          user: User | None = Depends(get_optional_user)):
    # Sesi MANAGERS ATAU token unduh MikroTik.
    is_manager = user is not None and user.role in MANAGERS
    if not is_manager and not await svc.token_ok_tunnel(db, tunnel_id, token):
        raise ForbiddenError("Access denied")
    name, content = await svc.mikrotik_script(db, tunnel_id)
    # Header wajib menempel pada PlainTextResponse yang
    # dikembalikan langsung: header pada parameter Response
    # injeksi tidak digabungkan FastAPI ke Response yang
    # dikembalikan handler, jadi no-store bentuk lama terbuang
    # diam-diam dan skrip berisi kata sandi tunnel terdekripsi
    # plus URL sertifikat bertoken bisa tertahan cache
    # (putaran 271).
    return PlainTextResponse(
        content, headers={"Content-Disposition": f'attachment; filename="{name}"',
                          "Cache-Control": "no-store"})


@cert_router.get("/{filename}/{token}")
async def download_cert(filename: str = Path(max_length=80),
                        token: str = Path(max_length=128),
                        db: AsyncSession = Depends(get_db)):
    if not await svc.token_ok_cert(db, filename, token):
        raise ForbiddenError("Access denied")
    path = await svc.cert_path(db, filename)
    return FileResponse(path, filename=filename,
                        headers={"Cache-Control": "no-store"})
