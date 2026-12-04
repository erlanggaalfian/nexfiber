from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_db
from app.core.deps import require_roles
from app.core.rbac import MANAGERS, SUPERADMIN
from app.models.user import User
from typing import Literal

from app.schemas.graph_data import (
    GraphDeleteRequest,
    GraphDeleteResult,
    GraphKind,
    GraphRetention,
    GraphSeries,
    GraphStat,
)
from app.services import graph_data_service as svc
from app.schemas.base import IdInt

router = APIRouter(prefix="/api/settings/graph-data", tags=["graph-data"])
manager = require_roles(MANAGERS)  # User tidak boleh menghapus histori (PRD 3.7)
# Retensi adalah pengaturan global satu baris Setting: purge harian memakai
# nilai ini untuk semua tenant, jadi mengubahnya hanya Superadmin.
superadmin = require_roles({SUPERADMIN})


@router.get("/stats", response_model=list[GraphStat])
async def stats(db: AsyncSession = Depends(get_db), user: User = Depends(manager)):
    return await svc.stats(db, user)


@router.get("/retention", response_model=GraphRetention)
async def get_retention(db: AsyncSession = Depends(get_db), user: User = Depends(manager)):
    return await svc.get_retention(db)


@router.put("/retention", response_model=GraphRetention)
async def put_retention(body: GraphRetention, db: AsyncSession = Depends(get_db),
                        user: User = Depends(superadmin)):
    result = await svc.set_retention(db, body, user)
    await db.commit()
    return result


@router.post("/preview-delete", response_model=GraphDeleteResult)
async def preview_delete(body: GraphDeleteRequest, db: AsyncSession = Depends(get_db),
                         user: User = Depends(manager)):
    return await svc.preview_delete(db, body, user)


@router.post("/delete", response_model=GraphDeleteResult)
async def delete_range(body: GraphDeleteRequest, db: AsyncSession = Depends(get_db),
                       user: User = Depends(manager)):
    result = await svc.delete_range(db, body, user)
    await db.commit()
    return result


@router.get("/series", response_model=GraphSeries)
async def series(kind: GraphKind = "traffic",
                 range: Literal["1d", "2d", "1w", "1m"] = "1d",
                 olt_id: IdInt | None = None,
                 onu_serial: str | None = Query(None, max_length=32),
                 db: AsyncSession = Depends(get_db), user: User = Depends(manager)):
    """Seri grafik agregat per OLT atau per ONU untuk halaman Graph Data."""
    return await svc.series(db, user, kind, range, olt_id, onu_serial)
