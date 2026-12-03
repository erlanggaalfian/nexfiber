"""Master jaringan: pool IP, ACL remote, profil VoIP (prototipe 2026-12-02).

Baca untuk semua peran dalam scope OLT-nya (dipakai dropdown popup WAN dan
Mgmt IP); tulis khusus manager. Penegakan ACL dan profil VoIP ke perangkat
menunggu verifikasi perintah CLI; master ini tidak diklaim sudah diterapkan.
"""

from fastapi import APIRouter, Depends, status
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
from app.schemas.base import IdInt, PathId

manager = require_roles(MANAGERS)

pools = APIRouter(prefix="/api/ip-pools", tags=["ip-pools"])
acls = APIRouter(prefix="/api/remote-acls", tags=["remote-acls"])
voip = APIRouter(prefix="/api/voip-profiles", tags=["voip-profiles"])


@pools.get("", response_model=list[IpPoolOut])
async def list_pools(olt_id: IdInt | None = None, db: AsyncSession = Depends(get_db),
                     user: User = Depends(get_current_user)):
    return await svc.list_ip_pools(db, user, olt_id)


@pools.post("", response_model=IpPoolOut, status_code=status.HTTP_201_CREATED)
async def create_pool(body: IpPoolIn, db: AsyncSession = Depends(get_db),
                      user: User = Depends(manager)):
    return await svc.create_ip_pool(db, body, user)


@pools.patch("/{pool_id}", response_model=IpPoolOut)
async def update_pool(pool_id: PathId, body: IpPoolPatch, db: AsyncSession = Depends(get_db),
                      user: User = Depends(manager)):
    return await svc.update_ip_pool(db, pool_id, body, user)


@pools.delete("/{pool_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_pool(pool_id: PathId, db: AsyncSession = Depends(get_db),
                      user: User = Depends(manager)):
    await svc.delete_ip_pool(db, pool_id, user)


@acls.get("", response_model=list[RemoteAclOut])
async def list_acls(olt_id: IdInt | None = None, db: AsyncSession = Depends(get_db),
                    user: User = Depends(get_current_user)):
    return await svc.list_acls(db, user, olt_id)


@acls.post("", response_model=RemoteAclOut, status_code=status.HTTP_201_CREATED)
async def create_acl(body: RemoteAclIn, db: AsyncSession = Depends(get_db),
                     user: User = Depends(manager)):
    return await svc.create_acl(db, body, user)


@acls.patch("/{acl_id}", response_model=RemoteAclOut)
async def update_acl(acl_id: PathId, body: RemoteAclPatch, db: AsyncSession = Depends(get_db),
                     user: User = Depends(manager)):
    return await svc.update_acl(db, acl_id, body, user)


@acls.delete("/{acl_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_acl(acl_id: PathId, db: AsyncSession = Depends(get_db),
                     user: User = Depends(manager)):
    await svc.delete_acl(db, acl_id, user)


@voip.get("", response_model=list[VoipProfileOut])
async def list_voip(olt_id: IdInt | None = None, db: AsyncSession = Depends(get_db),
                    user: User = Depends(get_current_user)):
    return await svc.list_voip_profiles(db, user, olt_id)


@voip.post("", response_model=VoipProfileOut, status_code=status.HTTP_201_CREATED)
async def create_voip(body: VoipProfileIn, db: AsyncSession = Depends(get_db),
                      user: User = Depends(manager)):
    return await svc.create_voip_profile(db, body, user)


@voip.patch("/{profile_id}", response_model=VoipProfileOut)
async def update_voip(profile_id: PathId, body: VoipProfilePatch, db: AsyncSession = Depends(get_db),
                      user: User = Depends(manager)):
    return await svc.update_voip_profile(db, profile_id, body, user)


@voip.delete("/{profile_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_voip(profile_id: PathId, db: AsyncSession = Depends(get_db),
                      user: User = Depends(manager)):
    await svc.delete_voip_profile(db, profile_id, user)
