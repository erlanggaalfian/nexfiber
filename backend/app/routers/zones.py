from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_db
from app.core.deps import get_current_user, require_roles
from app.core.rbac import MANAGERS
from app.models.user import User
from app.schemas.master_data import ZoneCreate, ZoneOut, ZoneUpdate
from app.services import master_data_service as svc
from app.schemas.base import DigitInt, PathId

router = APIRouter(prefix="/api/zones", tags=["zones"])
manager = require_roles(MANAGERS)  # User hanya baca (PRD 3.7)


@router.get("", response_model=list[ZoneOut])
async def list_zones(response: Response,
                     q: str | None = Query(None, max_length=200),
                     limit: DigitInt | None = Query(None, ge=1, le=5000),
                     offset: DigitInt = Query(0, ge=0, le=1_000_000),
                     db: AsyncSession = Depends(get_db),
                     user: User = Depends(get_current_user)):
    # Paginasi opsional + X-Total-Count pola splitter
    # B256-1, terplafon tanpa limit (putaran 286).
    rows, total = await svc.list_zones_page(
        db, user, q, limit=limit, offset=offset)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Total-Count"] = str(total)
    return rows


@router.post("", response_model=ZoneOut, status_code=status.HTTP_201_CREATED)
async def create_zone(body: ZoneCreate, response: Response,
                      db: AsyncSession = Depends(get_db),
                      user: User = Depends(manager)):
    response.headers["Cache-Control"] = "no-store"
    return await svc.create_zone(db, body, user)


@router.get("/{zone_id}", response_model=ZoneOut)
async def get_zone(zone_id: PathId, response: Response,
                   db: AsyncSession = Depends(get_db),
                   user: User = Depends(get_current_user)):
    response.headers["Cache-Control"] = "no-store"
    return await svc.get_zone(db, zone_id, user)


@router.patch("/{zone_id}", response_model=ZoneOut)
async def update_zone(zone_id: PathId, body: ZoneUpdate, response: Response,
                      db: AsyncSession = Depends(get_db),
                      user: User = Depends(manager)):
    response.headers["Cache-Control"] = "no-store"
    return await svc.update_zone(db, zone_id, body, user)


@router.delete("/{zone_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_zone(zone_id: PathId, db: AsyncSession = Depends(get_db),
                      user: User = Depends(manager)) -> None:
    await svc.delete_zone(db, zone_id, user)
