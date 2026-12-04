"""Endpoint TR-069 (GenieACS): pengaturan, profil, device, faults,
detail per ONU, dan aksi job. Baca khusus MANAGERS seperti menu
Settings; tulis pengaturan dan profil adalah baris global tanpa
owner, jadi hanya Superadmin seperti katalog global lain (PRD 3.7,
putaran 25). Aksi per ONU tetap MANAGERS + scope OLT pengguna."""

from typing import Literal

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_db
from app.core.deps import get_current_user, require_roles
from app.core.exceptions import ValidationAppError
from app.core.rbac import MANAGERS, SUPERADMIN
from app.models.user import User
from app.schemas.base import PathId
from app.schemas.olt import JobAccepted
from app.schemas.tr069 import (
    Tr069ActionBody,
    Tr069DeviceRow,
    Tr069FaultRow,
    Tr069ProfileCreate,
    Tr069ProfileOut,
    Tr069ProfileUpdate,
    Tr069SettingsOut,
    Tr069SettingsUpdate,
    Tr069StatusOut,
)
from app.services import tr069_service as svc

router = APIRouter(prefix="/api/settings/tr069", tags=["tr069"])
onu_router = APIRouter(prefix="/api/onus", tags=["tr069"])
manager = require_roles(MANAGERS)
superadmin = require_roles({SUPERADMIN})
ACCEPTED = {"response_model": JobAccepted, "status_code": status.HTTP_202_ACCEPTED}


@router.get("/status", response_model=Tr069StatusOut)
async def tr069_status(db: AsyncSession = Depends(get_db),
                       user: User = Depends(manager)):
    return await svc.status(db, user)


@router.get("/settings", response_model=Tr069SettingsOut)
async def get_settings(db: AsyncSession = Depends(get_db),
                       user: User = Depends(manager)):
    return await svc.get_settings(db)


@router.put("/settings", response_model=Tr069SettingsOut)
async def put_settings(body: Tr069SettingsUpdate, db: AsyncSession = Depends(get_db),
                       user: User = Depends(superadmin)):
    return await svc.update_settings(db, body.model_dump(exclude_unset=True), user)


@router.get("/profiles", response_model=list[Tr069ProfileOut])
async def list_profiles(db: AsyncSession = Depends(get_db),
                        user: User = Depends(manager)):
    return await svc.list_profiles(db)


@router.post("/profiles", response_model=Tr069ProfileOut,
             status_code=status.HTTP_201_CREATED)
async def create_profile(body: Tr069ProfileCreate, db: AsyncSession = Depends(get_db),
                         user: User = Depends(superadmin)):
    return await svc.create_profile(db, body.model_dump(), user)


@router.patch("/profiles/{profile_id}", response_model=Tr069ProfileOut)
async def update_profile(profile_id: PathId, body: Tr069ProfileUpdate,
                         db: AsyncSession = Depends(get_db),
                         user: User = Depends(superadmin)):
    return await svc.update_profile(
        db, profile_id, body.model_dump(exclude_unset=True), user)


@router.delete("/profiles/{profile_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_profile(profile_id: PathId, db: AsyncSession = Depends(get_db),
                         user: User = Depends(superadmin)) -> None:
    await svc.delete_profile(db, profile_id, user)


@router.get("/devices", response_model=list[Tr069DeviceRow])
async def list_devices(db: AsyncSession = Depends(get_db),
                       user: User = Depends(manager)):
    return await svc.list_devices(db, user)


@router.get("/faults", response_model=list[Tr069FaultRow])
async def list_faults(limit: int = Query(50, ge=1, le=200),
                      db: AsyncSession = Depends(get_db),
                      user: User = Depends(manager)):
    # Batas Query seperti endpoint daftar lain (422 jujur), bukan
    # clamp diam-diam: limit=0/negatif/raksasa adalah kesalahan
    # klien, bukan permintaan 1/200 baris (putaran 43). Frontend
    # mengirim limit=50.
    return await svc.list_faults(db, user, limit)


@onu_router.get("/{onu_id}/tr069")
async def onu_tr069(onu_id: PathId, response: Response,
                    db: AsyncSession = Depends(get_db),
                    user: User = Depends(manager)):
    response.headers["Cache-Control"] = "no-store"
    return await svc.onu_detail(db, onu_id, user)


ActionKind = Literal[
    "push-profile", "reboot", "factory-reset", "refresh", "delete-device",
    "set-params",
]


@onu_router.post("/{onu_id}/tr069/actions/{kind}", **ACCEPTED)
async def onu_tr069_action(onu_id: PathId, kind: ActionKind,
                           body: Tr069ActionBody,
                           db: AsyncSession = Depends(get_db),
                           user: User = Depends(manager)):
    # push-profile wajib menyebut profile_id secara eksplisit
    # (null = lepas TR-069): body {} tidak boleh diam-diam berarti
    # melepas profil (putaran 25).
    if kind == "push-profile" and "profile_id" not in body.model_fields_set:
        raise ValidationAppError(
            "profile_id wajib diisi untuk push-profile (null untuk melepas TR-069)")
    payload = body.model_dump()
    if payload.get("items"):
        payload["items"] = [dict(i) for i in payload["items"]]
    return JobAccepted(job_id=await svc.enqueue_action(db, onu_id, kind, payload, user))
