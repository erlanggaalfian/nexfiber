from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_db
from app.core.deps import get_current_user, require_roles
from app.core.rbac import MANAGERS
from app.models.user import User
from app.schemas.master_data import SplitterCreate, SplitterDetail, SplitterOut, SplitterUpdate
from app.services import master_data_service as svc
from app.schemas.base import IdInt, PathId

router = APIRouter(prefix="/api/splitters", tags=["splitters"])
manager = require_roles(MANAGERS)  # User hanya baca (PRD 3.7)


@router.get("", response_model=list[SplitterOut])
async def list_splitters(response: Response,
                         q: str | None = Query(None, max_length=200), zone_id: IdInt | None = None,
                         limit: int | None = Query(None, ge=1, le=1000),
                         offset: int = Query(0, ge=0, le=1_000_000),
                         db: AsyncSession = Depends(get_db),
                         user: User = Depends(get_current_user)):
    # Paginasi opsional + X-Total-Count pola A253-4 (B256-1):
    # tanpa limit seluruh daftar ter-scope seperti sebelumnya,
    # jadi dropdown frontend tidak putus; LIMIT/OFFSET dan
    # COUNT dijalankan di query repo.
    rows, total = await svc.list_splitters_page(
        db, user, q, zone_id, limit=limit, offset=offset)
    response.headers["X-Total-Count"] = str(total)
    return rows


@router.post("", response_model=SplitterDetail, status_code=status.HTTP_201_CREATED)
async def create_splitter(body: SplitterCreate, db: AsyncSession = Depends(get_db),
                          user: User = Depends(manager)):
    return await svc.create_splitter(db, body, user)


@router.get("/{splitter_id}", response_model=SplitterDetail)
async def get_splitter(splitter_id: PathId, db: AsyncSession = Depends(get_db),
                       user: User = Depends(get_current_user)):
    return await svc.get_splitter(db, splitter_id, user)


@router.patch("/{splitter_id}", response_model=SplitterDetail)
async def update_splitter(splitter_id: PathId, body: SplitterUpdate,
                          db: AsyncSession = Depends(get_db), user: User = Depends(manager)):
    return await svc.update_splitter(db, splitter_id, body, user)


@router.delete("/{splitter_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_splitter(splitter_id: PathId, db: AsyncSession = Depends(get_db),
                          user: User = Depends(manager)) -> None:
    await svc.delete_splitter(db, splitter_id, user)
