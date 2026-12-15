from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_db
from app.core.deps import require_roles
from app.core.rbac import MANAGERS
from app.models.user import User
from app.schemas.user import OltAccessIds, TempPassword, UserCreate, UserOut, UserUpdate
from app.services import olt_service, user_service
from app.schemas.base import DigitInt, PathId

router = APIRouter(prefix="/api/users", tags=["users"])
# Role "user" never reaches this page (PRD 3.7): the gate answers 403 on every endpoint.
manager = require_roles(MANAGERS)

@router.get("", response_model=list[UserOut])
async def list_users(response: Response,
                     q: str | None = Query(None, max_length=200),
                     role: str | None = Query(None, pattern="^(superadmin|admin|user)$"),
                     limit: DigitInt | None = Query(None, ge=1, le=5000),
                     offset: DigitInt = Query(0, ge=0, le=1_000_000),
                     db: AsyncSession = Depends(get_db), actor: User = Depends(manager)):
    # Direktori user (username/peran/aktivitas login): no-store
    # pola A253-1 (putaran 256). Paginasi opsional +
    # X-Total-Count, terplafon tanpa limit (putaran 286).
    rows, total = await user_service.list_users_page(
        db, actor, role, q, limit=limit, offset=offset)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Total-Count"] = str(total)
    return rows

@router.post("", response_model=UserOut, status_code=status.HTTP_201_CREATED)
async def create_user(body: UserCreate, response: Response,
                      db: AsyncSession = Depends(get_db),
                      actor: User = Depends(manager)):
    response.headers["Cache-Control"] = "no-store"
    return await user_service.create_user(db, body, actor)

@router.get("/{user_id}", response_model=UserOut)
async def get_user(user_id: PathId, response: Response,
                   db: AsyncSession = Depends(get_db),
                   actor: User = Depends(manager)):
    response.headers["Cache-Control"] = "no-store"
    return await user_service.get_user(db, user_id, actor)

@router.patch("/{user_id}", response_model=UserOut)
async def update_user(user_id: PathId, body: UserUpdate, response: Response,
                      db: AsyncSession = Depends(get_db),
                      actor: User = Depends(manager)):
    response.headers["Cache-Control"] = "no-store"
    return await user_service.update_user(db, user_id, body, actor)

@router.delete("/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_user(user_id: PathId, db: AsyncSession = Depends(get_db),
                      actor: User = Depends(manager)) -> None:
    """Soft-delete; activate/deactivate goes through PATCH {"is_active": true|false}."""
    await user_service.delete_user(db, user_id, actor)

@router.get("/{user_id}/olt-access", response_model=OltAccessIds)
async def get_olt_access(user_id: PathId, response: Response,
                         db: AsyncSession = Depends(get_db),
                         actor: User = Depends(manager)):
    """OLT yang dibagikan ke user ini (olt_access), untuk checklist User Management."""
    # Pemetaan akses pengguna ke OLT: no-store pola A253-1
    # (putaran 268), sama seperti direktori pengguna.
    response.headers["Cache-Control"] = "no-store"
    # Gerbang visibilitas + daftar id satu statement service
    # (putaran 534 E), bukan get_user yang hasilnya dibuang.
    return OltAccessIds(
        olt_ids=await user_service.get_olt_access(db, user_id, actor))

@router.put("/{user_id}/olt-access", response_model=OltAccessIds)
async def set_olt_access(user_id: PathId, body: OltAccessIds, response: Response,
                         db: AsyncSession = Depends(get_db),
                         actor: User = Depends(manager)):
    """Superadmin-only (dicek di olt_service, aturan sama dengan akses bersama per OLT)."""
    response.headers["Cache-Control"] = "no-store"
    await user_service.get_user(db, user_id, actor)
    return OltAccessIds(olt_ids=await olt_service.set_user_access(db, user_id, body.olt_ids, actor))

@router.post("/{user_id}/reset-password", response_model=TempPassword)
async def reset_password(user_id: PathId, response: Response,
                         db: AsyncSession = Depends(get_db),
                         actor: User = Depends(manager)):
    # Badan respons adalah kata sandi sementara plaintext:
    # no-store wajib (putaran 256).
    response.headers["Cache-Control"] = "no-store"
    return TempPassword(password=await user_service.reset_password(db, user_id, actor))
