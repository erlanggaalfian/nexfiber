"""Master network: pool IP, ACL remote, profil VoIP (prototipe 2026-12-02).

Baca untuk semua peran dalam scope OLT-nya (dipakai dropdown popup WAN dan
Mgmt IP); tulis khusus manager. Penegakan ACL dan profil VoIP ke device
menunggu verifikasi perintah CLI; master ini tidak diklaim sudah diterapkan.
"""

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_db
from app.core.deps import get_current_user, require_roles
from app.core.rbac import MANAGERS
from app.models.user import User
from app.schemas.network_masters import (
    IpPoolIn,
    IpPoolOut,
    IpPoolPatch,
    RemoteAclIn,
    RemoteAclOut,
    RemoteAclPatch,
    VoipProfileIn,
    VoipProfileOut,
    VoipProfilePatch,
)
from app.services import network_master_service as svc
from app.schemas.base import DigitInt, PathId, QueryIdInt

manager = require_roles(MANAGERS)

pools = APIRouter(prefix="/api/ip-pools", tags=["ip-pools"])
acls = APIRouter(prefix="/api/remote-acls", tags=["remote-acls"])
voip = APIRouter(prefix="/api/voip-profiles", tags=["voip-profiles"])


@pools.get("", response_model=list[IpPoolOut])
async def list_pools(response: Response, olt_id: QueryIdInt | None = None,
                     limit: DigitInt | None = Query(None, ge=1, le=5000),
                     offset: DigitInt = Query(0, ge=0, le=1_000_000),
                     db: AsyncSession = Depends(get_db),
                     user: User = Depends(get_current_user)):
    # CIDR/gateway pool adalah data infrastruktur: no-store
    # pola A253-1 (putaran 277). Paginasi opsional +
    # X-Total-Count, terplafon tanpa limit (putaran 286).
    rows, total = await svc.list_ip_pools_page(
        db, user, olt_id, limit=limit, offset=offset)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Total-Count"] = str(total)
    return rows


@pools.post("", response_model=IpPoolOut, status_code=status.HTTP_201_CREATED)
async def create_pool(body: IpPoolIn, response: Response,
                      db: AsyncSession = Depends(get_db),
                      user: User = Depends(manager)):
    response.headers["Cache-Control"] = "no-store"
    return await svc.create_ip_pool(db, body, user)


@pools.patch("/{pool_id}", response_model=IpPoolOut)
async def update_pool(pool_id: PathId, body: IpPoolPatch, response: Response,
                      db: AsyncSession = Depends(get_db),
                      user: User = Depends(manager)):
    response.headers["Cache-Control"] = "no-store"
    return await svc.update_ip_pool(db, pool_id, body, user)


@pools.delete("/{pool_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_pool(pool_id: PathId, db: AsyncSession = Depends(get_db),
                      user: User = Depends(manager)):
    await svc.delete_ip_pool(db, pool_id, user)


@acls.get("", response_model=list[RemoteAclOut])
async def list_acls(response: Response, olt_id: QueryIdInt | None = None,
                    limit: DigitInt | None = Query(None, ge=1, le=5000),
                    offset: DigitInt = Query(0, ge=0, le=1_000_000),
                    db: AsyncSession = Depends(get_db),
                    user: User = Depends(get_current_user)):
    rows, total = await svc.list_acls_page(
        db, user, olt_id, limit=limit, offset=offset)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Total-Count"] = str(total)
    return rows


@acls.post("", response_model=RemoteAclOut, status_code=status.HTTP_201_CREATED)
async def create_acl(body: RemoteAclIn, response: Response,
                     db: AsyncSession = Depends(get_db),
                     user: User = Depends(manager)):
    response.headers["Cache-Control"] = "no-store"
    return await svc.create_acl(db, body, user)


@acls.patch("/{acl_id}", response_model=RemoteAclOut)
async def update_acl(acl_id: PathId, body: RemoteAclPatch, response: Response,
                     db: AsyncSession = Depends(get_db),
                     user: User = Depends(manager)):
    response.headers["Cache-Control"] = "no-store"
    return await svc.update_acl(db, acl_id, body, user)


@acls.delete("/{acl_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_acl(acl_id: PathId, db: AsyncSession = Depends(get_db),
                     user: User = Depends(manager)):
    await svc.delete_acl(db, acl_id, user)


@voip.get("", response_model=list[VoipProfileOut])
async def list_voip(response: Response, olt_id: QueryIdInt | None = None,
                    limit: DigitInt | None = Query(None, ge=1, le=5000),
                    offset: DigitInt = Query(0, ge=0, le=1_000_000),
                    db: AsyncSession = Depends(get_db),
                    user: User = Depends(get_current_user)):
    rows, total = await svc.list_voip_profiles_page(
        db, user, olt_id, limit=limit, offset=offset)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Total-Count"] = str(total)
    return rows


@voip.post("", response_model=VoipProfileOut, status_code=status.HTTP_201_CREATED)
async def create_voip(body: VoipProfileIn, response: Response,
                      db: AsyncSession = Depends(get_db),
                      user: User = Depends(manager)):
    response.headers["Cache-Control"] = "no-store"
    return await svc.create_voip_profile(db, body, user)


@voip.patch("/{profile_id}", response_model=VoipProfileOut)
async def update_voip(profile_id: PathId, body: VoipProfilePatch, response: Response,
                      db: AsyncSession = Depends(get_db),
                      user: User = Depends(manager)):
    response.headers["Cache-Control"] = "no-store"
    return await svc.update_voip_profile(db, profile_id, body, user)


@voip.delete("/{profile_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_voip(profile_id: PathId, db: AsyncSession = Depends(get_db),
                      user: User = Depends(manager)):
    await svc.delete_voip_profile(db, profile_id, user)
