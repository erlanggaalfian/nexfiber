from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_db
from app.core.deps import get_current_user
from app.models.user import User
from app.schemas.activity_log import LogCategory, LogPage, LogRow
from app.services import activity_log_service
from app.schemas.base import (
    DigitInt, IsoDateTime, PathId, QueryIdInt, StrictBoolQueryOpt,
    parse_bool_query,
)

router = APIRouter(prefix="/api/logs", tags=["logs"])


@router.get("", response_model=LogPage)
async def list_logs(
    response: Response,
    q: str | None = Query(None, max_length=200),
    olt_id: QueryIdInt | None = None,
    user_id: QueryIdInt | None = None,
    category: LogCategory | None = None,
    success: StrictBoolQueryOpt = None,
    since: IsoDateTime | None = None,
    until: IsoDateTime | None = None,
    page: DigitInt = Query(1, ge=1, le=10000),
    size: DigitInt = Query(50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    # Log memuat transkrip perintah/keluaran perangkat (teredaksi,
    # tetapi tetap keluaran device): no-store seperti detail ONU
    # dan jobs supaya tidak tertahan cache perantara (A253-1).
    response.headers["Cache-Control"] = "no-store"
    return await activity_log_service.search_logs(
        db, user, q=q, olt_id=olt_id, user_id=user_id, category=category,
        since=since, until=until, page=page, size=size,
        success=parse_bool_query(success),
    )


@router.get("/{log_id}", response_model=LogRow)
async def get_log(log_id: PathId, response: Response,
                  db: AsyncSession = Depends(get_db),
                  user: User = Depends(get_current_user)):
    """Detail satu log: raw_command/raw_output utuh untuk dialog Logs.

    Daftar hanya membawa kepala raw terbatas; endpoint ini mengambil
    teks penuhnya per id dengan scope yang sama (luar cakupan = 404)."""
    response.headers["Cache-Control"] = "no-store"
    return await activity_log_service.get_log(db, user, log_id)
