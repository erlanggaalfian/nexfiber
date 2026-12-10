from fastapi import APIRouter, Depends, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_db
from app.core.deps import get_current_user
from app.models.user import User
from app.schemas.dashboard import DashboardOut
from app.services import dashboard_service

router = APIRouter(prefix="/api", tags=["master-data"])

# GET /api/vlans pindah ke routers/vlans.py dan GET /api/speed-profiles ke
# routers/speed_profiles.py (Fase B4) — satu definisi per endpoint, jangan dua.

@router.get("/dashboard", response_model=DashboardOut)
async def dashboard(response: Response, db: AsyncSession = Depends(get_db),
                    user: User = Depends(get_current_user)) -> DashboardOut:
    # Memuat aktivitas terbaru dan daftar attention pelanggan:
    # no-store seperti daftar sensitif lain (A253-1).
    response.headers["Cache-Control"] = "no-store"
    # response_model mengunci bentuk kawat (putaran 256):
    # field asing service tersaring dan rx perhatian terkoersi
    # FiniteFloat, bukan diteruskan mentah sebagai dict bebas.
    return DashboardOut.model_validate(
        await dashboard_service.summary(db, user))
