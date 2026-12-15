from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_db
from app.core.deps import get_current_user, require_roles
from app.core.rbac import SUPERADMIN
from app.models.user import User
from app.schemas.master_data import OnuTypeCreate, OnuTypeOut, OnuTypeUpdate
from app.services import master_data_service as svc
from app.schemas.base import DigitInt, PathId, StrictBoolQuery, parse_bool_query

router = APIRouter(prefix="/api/onu-types", tags=["onu-types"])
superadmin = require_roles({SUPERADMIN})  # katalog global: tulis hanya Superadmin (PRD 3.7)


@router.get("", response_model=list[OnuTypeOut])
async def list_onu_types(response: Response,
                         q: str | None = Query(None, max_length=200),
                         active_only: StrictBoolQuery = "false",
                         pon_type: str | None = Query(
                             None, pattern="^(gpon|epon|xgpon|xgspon)$"),
                         limit: DigitInt | None = Query(None, ge=1, le=5000),
                         offset: DigitInt = Query(0, ge=0, le=1_000_000),
                         db: AsyncSession = Depends(get_db),
                         user: User = Depends(get_current_user)):
    # Paginasi opsional + X-Total-Count, terplafon tanpa
    # limit (putaran 286).
    rows, total = await svc.list_onu_types_page(
        db, q, parse_bool_query(active_only), user, pon_type=pon_type,
        limit=limit, offset=offset)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Total-Count"] = str(total)
    return rows


@router.post("", response_model=OnuTypeOut, status_code=status.HTTP_201_CREATED)
async def create_onu_type(body: OnuTypeCreate, response: Response,
                          db: AsyncSession = Depends(get_db),
                          user: User = Depends(superadmin)):
    response.headers["Cache-Control"] = "no-store"
    return await svc.create_onu_type(db, body, user)


@router.get("/{type_id}", response_model=OnuTypeOut)
async def get_onu_type(type_id: PathId, response: Response,
                       db: AsyncSession = Depends(get_db),
                       user: User = Depends(get_current_user)):
    response.headers["Cache-Control"] = "no-store"
    return await svc.get_onu_type(db, type_id, user)


@router.patch("/{type_id}", response_model=OnuTypeOut)
async def update_onu_type(type_id: PathId, body: OnuTypeUpdate, response: Response,
                          db: AsyncSession = Depends(get_db),
                          user: User = Depends(superadmin)):
    response.headers["Cache-Control"] = "no-store"
    return await svc.update_onu_type(db, type_id, body, user)


@router.delete("/{type_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_onu_type(type_id: PathId, db: AsyncSession = Depends(get_db),
                          user: User = Depends(superadmin)) -> None:
    await svc.delete_onu_type(db, type_id, user)
