"""Speed Profile endpoints (PRD 3.4.12). User boleh lihat, Admin/Superadmin boleh ubah."""

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_db
from app.core.deps import get_current_user, require_roles
from app.core.rbac import MANAGERS
from app.models.user import User
from app.schemas.olt import JobAccepted
from app.schemas.speed_profile import SpeedProfileCreate, SpeedProfileRow, SpeedProfileUpdate
from app.services import speed_profile_service as svc
from app.schemas.base import DigitInt, PathId, QueryIdInt, StrictBoolQuery, parse_bool_query

router = APIRouter(prefix="/api/speed-profiles", tags=["speed-profiles"])
manager = require_roles(MANAGERS)
ACCEPTED = {"response_model": JobAccepted, "status_code": status.HTTP_202_ACCEPTED}


@router.get("", response_model=list[SpeedProfileRow])
async def list_profiles(response: Response,
                        q: str | None = Query(None, max_length=200),
                        direction: str | None = Query(
                            None, pattern="^(download|upload)$"),
                        olt_id: QueryIdInt | None = None, include_inactive: StrictBoolQuery = "false",
                        limit: DigitInt | None = Query(None, ge=1, le=5000),
                        offset: DigitInt = Query(0, ge=0, le=1_000_000),
                        db: AsyncSession = Depends(get_db),
                        user: User = Depends(get_current_user)):
    # include_inactive hanya untuk halaman Settings (mengaktifkan kembali profile
    # nonaktif); dropdown otorisasi tetap memanggil tanpa flag ini (aktif saja).
    # Paginasi opsional + X-Total-Count, terplafon tanpa
    # limit (putaran 286).
    rows, total = await svc.list_profiles_page(
        db, olt_id, user, include_inactive=parse_bool_query(include_inactive),
        q=q, direction=direction, limit=limit, offset=offset)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Total-Count"] = str(total)
    return rows


@router.post("", response_model=SpeedProfileRow, status_code=status.HTTP_201_CREATED)
async def create_profile(body: SpeedProfileCreate, response: Response,
                         db: AsyncSession = Depends(get_db),
                         user: User = Depends(manager)):
    response.headers["Cache-Control"] = "no-store"
    return await svc.create_profile(db, body, user)


@router.patch("/{profile_id}", response_model=SpeedProfileRow)
async def update_profile(profile_id: PathId, body: SpeedProfileUpdate,
                         response: Response,
                         db: AsyncSession = Depends(get_db), user: User = Depends(manager)):
    response.headers["Cache-Control"] = "no-store"
    return await svc.update_profile(db, profile_id, body, user)


@router.delete("/{profile_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_profile(profile_id: PathId, db: AsyncSession = Depends(get_db),
                         user: User = Depends(manager)) -> None:
    await svc.delete_profile(db, profile_id, user)


@router.post("/{profile_id}/push", **ACCEPTED)
async def push_profile(profile_id: PathId, db: AsyncSession = Depends(get_db),
                       user: User = Depends(manager)):
    return JobAccepted(job_id=await svc.enqueue_push(db, profile_id, user))


@router.post("/sync", **ACCEPTED)
async def sync_profiles(olt_id: PathId, db: AsyncSession = Depends(get_db),
                        user: User = Depends(manager)):
    return JobAccepted(job_id=await svc.enqueue_sync(db, olt_id, user))
