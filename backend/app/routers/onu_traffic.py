"""`GET /api/onus/{serial}/traffic` — snapshot counter LIVE per ONU (SNMP read-only).

Router terpisah dari `onus.py` supaya track ini tidak bentrok dengan agent diagnostics
yang sedang memegang file itu. Prefix sama (`/api/onus`), jadi path tetap satu keluarga.

Semua role boleh (counter saja, bukan kredensial) tapi **tetap dibatasi scope OLT**:
ONU milik Admin lain -> 404 (ditegakkan di service lewat `rbac.scope_olt_ids`).
Response `no-store`: angka live tidak boleh nyangkut di cache browser/proxy.
"""

from fastapi import APIRouter, Depends, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_db
from app.core.deps import get_current_user
from app.models.user import User
from app.schemas.base import SerialPath
from app.schemas.onu_traffic import (
    OnuLiveSample,
    OnuTrafficHistoryBatchItem,
    OnuTrafficHistoryBatchRequest,
    OnuTrafficPoint,
    OnuTrafficSample,
    TrafficHistoryRange,
)
from app.services import onu_traffic_history_service as history_service
from app.services import onu_traffic_service

router = APIRouter(prefix="/api/onus", tags=["onus"])


@router.post("/traffic/history/batch",
             response_model=list[OnuTrafficHistoryBatchItem])
async def onu_traffic_history_batch(
    body: OnuTrafficHistoryBatchRequest,
    response: Response,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> list:
    """Histori traffic banyak ONU dalam satu request (Graph Data memuat
    12 grafik per halaman). Titik per serial identik dengan endpoint
    satuan; serial yang tidak ter-resolusi dalam scope pemanggil
    menjawab titik kosong, bukan 404 per item."""
    # Data traffic pelanggan per ONU: no-store seperti sampel
    # live-nya (putaran 256).
    response.headers["Cache-Control"] = "no-store"
    return await history_service.history_batch(db, body.serials, body.range, user)


@router.get("/{serial}/traffic/history", response_model=list[OnuTrafficPoint])
async def onu_traffic_history(
    serial: SerialPath,
    response: Response,
    range: TrafficHistoryRange = "24h",
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> list:
    """Titik grafik `Traffic history` dari sampel yang sudah tersimpan (tanpa menyentuh
    OLT). Rentang mengikuti endpoint signal (`/{serial}/signal`). Daftar kosong = sampler
    memang belum punya sampel untuk ONU ini, bukan error."""
    response.headers["Cache-Control"] = "no-store"
    return await history_service.history(db, serial, range, user)


@router.get("/{serial}/traffic", response_model=OnuTrafficSample)
async def onu_traffic(
    serial: SerialPath,
    response: Response,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> OnuTrafficSample:
    response.headers["Cache-Control"] = "no-store"
    return await onu_traffic_service.read_sample(db, serial, user)


@router.get("/{serial}/live", response_model=OnuLiveSample)
async def onu_live(
    serial: SerialPath,
    response: Response,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> OnuLiveSample:
    """Sampel popup LIVE: Rx ONU, Rx OLT, dan laju traffic satu ONU dari SNMP.

    Dipolling popup tiap 2 detik; backend mengoalesensi bacaan per ONU
    dalam jendela 2 detik (satu set walk SNMP melayani semua peminta,
    `sampled_at` menunjukkan umur sampel). Laju null pada sampel pertama.
    """
    response.headers["Cache-Control"] = "no-store"
    return await onu_traffic_service.read_live(db, serial, user)
