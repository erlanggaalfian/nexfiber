"""Endpoint VPN Tunnels (OpenVPN MikroTik) + unduhan sertifikat/skrip.

Baca khusus MANAGERS; tulis tunnel dan pengaturan adalah baris
global yang menerapkan route di server, jadi hanya Superadmin
seperti katalog global lain (PRD 3.7, putaran 25). Skrip .rsc dan
berkas sertifikat bisa diunduh
sesi admin ATAU token URL (kebutuhan /tool fetch MikroTik tanpa sesi);
token hanya membuka unduhan berkas tunnel, bukan API lain.
"""

from fastapi import APIRouter, Depends, Response, status
from fastapi.responses import FileResponse, PlainTextResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_db
from app.core.deps import get_optional_user, require_roles
from app.core.exceptions import ForbiddenError
from app.core.rbac import MANAGERS, SUPERADMIN
from app.models.user import User
from app.schemas.base import PathId
from app.schemas.vpn import (
    VpnListOut,
    VpnSettingsUpdate,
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
async def list_tunnels(db: AsyncSession = Depends(get_db),
                       user: User = Depends(manager)):
    return await svc.list_tunnels(db)


@router.post("", response_model=VpnTunnelOut, status_code=status.HTTP_201_CREATED)
async def create_tunnel(body: VpnTunnelCreate, db: AsyncSession = Depends(get_db),
                        user: User = Depends(superadmin)):
    return await svc.create_tunnel(db, body.model_dump(), user)


@router.patch("/{tunnel_id}", response_model=VpnTunnelOut)
async def update_tunnel(tunnel_id: PathId, body: VpnTunnelUpdate,
                        db: AsyncSession = Depends(get_db),
                        user: User = Depends(superadmin)):
    return await svc.update_tunnel(
        db, tunnel_id, body.model_dump(exclude_unset=True), user)


@router.delete("/{tunnel_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_tunnel(tunnel_id: PathId, db: AsyncSession = Depends(get_db),
                        user: User = Depends(superadmin)) -> None:
    await svc.delete_tunnel(db, tunnel_id, user)


@router.post("/sync")
async def sync_tunnels(db: AsyncSession = Depends(get_db),
                       user: User = Depends(superadmin)):
    return await svc.sync_status(db)


@router.put("/settings", response_model=VpnListOut)
async def put_settings(body: VpnSettingsUpdate, db: AsyncSession = Depends(get_db),
                       user: User = Depends(superadmin)):
    cfg = await svc.get_settings(db)
    for key, value in body.model_dump(exclude_unset=True).items():
        if value is not None:
            cfg[key] = value
    cfg = svc.validate_settings(cfg)
    # Subnet baru tidak boleh menelan route tunnel yang sudah ada
    # (kebalikan cek overlap saat route ditulis).
    await svc.check_subnet_against_routes(db, cfg["subnet"])
    await svc.save_settings(db, cfg, user.id)
    await db.commit()
    return await svc.list_tunnels(db)


@router.get("/{tunnel_id}/mikrotik-script")
async def mikrotik_script(tunnel_id: PathId, response: Response,
                          token: str | None = None,
                          db: AsyncSession = Depends(get_db),
                          user: User | None = Depends(get_optional_user)):
    # Sesi MANAGERS ATAU token unduh MikroTik.
    is_manager = user is not None and user.role in MANAGERS
    if not is_manager and not await svc.token_ok_tunnel(db, tunnel_id, token):
        raise ForbiddenError("Akses ditolak")
    name, content = await svc.mikrotik_script(db, tunnel_id)
    response.headers["Cache-Control"] = "no-store"
    return PlainTextResponse(
        content, headers={"Content-Disposition": f'attachment; filename="{name}"'})


@cert_router.get("/{filename}/{token}")
async def download_cert(filename: str, token: str,
                        db: AsyncSession = Depends(get_db)):
    if not await svc.token_ok_cert(db, filename, token):
        raise ForbiddenError("Akses ditolak")
    path = await svc.cert_path(db, filename)
    return FileResponse(path, filename=filename,
                        headers={"Cache-Control": "no-store"})
