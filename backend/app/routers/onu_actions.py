"""`/api/onus/{onu_id}/...` — aksi & konfigurasi ONU (semua modal SmartOLT).

Kontrak (frontend bergantung, nama field TIDAK boleh berubah):
  GET  /api/onus/{id}/actions        -> {actions:[{kind, supported, writes_device, note?}]}
  GET  /api/onus/{id}/config-options -> isi dropdown semua modal
  PUT  /api/onus/{id}/location       -> OnuDetail (hanya DB Nexfiber, tanpa perangkat)
  POST /api/onus/{id}/refresh-ip     -> {ip_address: str|null, wan_ip_address: str|null}
                                        (read-only, satu perintah; kolom terpisah —
                                        ip_address = IP VLAN management,
                                        wan_ip_address = IP VLAN non-management)
  POST /api/onus/{id}/actions/{kind} -> {ok, executed, detail, commands:[str tanpa sandi]}

Router terpisah dari `onus.py` (yang berkunci serial) karena kontrak ini berkunci id DB.
Harus di-include SEBELUM `onus.router` supaya `/{id}/...` tidak ketelan `/{serial}`.
Kind yang sintaksnya belum terbukti di perangkat -> 501, tidak pernah dikarang.
"""

from typing import Literal

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, Field, model_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_db
from app.core.deps import get_current_user
from app.core.exceptions import AppError
from app.models.user import User
from app.schemas.base import BIGINT_MAX, RequestModel, check_coordinate_pair
from app.schemas.onu import OnuDetail
from app.services import onu_action_service
from app.schemas.base import IdInt, PathId, SplitterPort

router = APIRouter(prefix="/api/onus", tags=["onu-actions"])


class LocationBody(RequestModel):
    """Update location details — tidak ada perintah ke OLT, jadi tanpa `confirm`.

    PUT penuh: semua field selalu dikirim frontend, termasuk null untuk mengosongkan.
    Tidak ada `sector_id`: sector bukan tabel sendiri (zone dipakai sebagai sektor),
    dan field itu sebelumnya diterima lalu dibuang diam-diam oleh service.
    """

    # Semua field WAJIB ada (boleh null eksplisit untuk mengosongkan):
    # PUT parsial sebelumnya mengosongkan field yang tidak dikirim
    # diam-diam karena default None terbaca sebagai ter-set sesudah
    # diteruskan ke OnuInfoBody. Field hilang kini 422.
    zone_id: IdInt | None
    splitter_id: IdInt | None
    splitter_port: SplitterPort | None
    customer_name: str | None = Field(max_length=255)
    address: str | None = Field(max_length=500)
    contact: str | None = Field(max_length=100)
    latitude: float | None = Field(ge=-90, le=90)
    longitude: float | None = Field(ge=-180, le=180)

    @model_validator(mode="after")
    def _coords_paired(self):
        check_coordinate_pair(self.latitude, self.longitude)
        return self


class ActionResult(BaseModel):
    ok: bool
    executed: bool
    detail: str
    commands: list[str] = []
    job_id: IdInt | None = None


@router.get("/{onu_id}/actions")
async def list_actions(onu_id: PathId, db: AsyncSession = Depends(get_db),
                       user: User = Depends(get_current_user)) -> dict:
    return await onu_action_service.list_actions(db, onu_id, user)


@router.get("/{onu_id}/config-options")
async def config_options(onu_id: PathId, db: AsyncSession = Depends(get_db),
                         user: User = Depends(get_current_user)) -> dict:
    return await onu_action_service.config_options(db, onu_id, user)


@router.post("/{onu_id}/refresh-ip")
async def refresh_ip(onu_id: PathId, db: AsyncSession = Depends(get_db),
                     user: User = Depends(get_current_user)) -> dict:
    """IP ONU terbaca perangkat untuk tautan Detail ONU; read-only, tanpa `confirm`.

    Vendor non-ZTE dijawab 501 bentuk galat global {"detail": ...} lewat
    NotSupportedError (AppError): bentuk kawat sama seperti sebelumnya,
    tetapi galatnya kini galat domain, bukan NotImplementedError bawaan
    Python yang juga bisa berarti bug pemrograman. Frontend menampilkan
    kegagalan ini sebagai catatan, bukan diam-diam.
    """
    return await onu_action_service.refresh_ip(db, onu_id, user)


@router.put("/{onu_id}/location", response_model=OnuDetail)
async def update_location(onu_id: PathId, body: LocationBody, response: Response,
                          db: AsyncSession = Depends(get_db),
                          user: User = Depends(get_current_user)) -> OnuDetail:
    response.headers["Cache-Control"] = "no-store"
    return await onu_action_service.update_location(
        db, onu_id, body.model_dump(), user)


ActionKind = Literal[
    "attached-vlans", "onu-mode", "eth-port", "wifi-port", "wifi-clear", "external-id",
    "onu-type", "speed-profile", "move", "replace-sn", "mgmt-ip", "voip-enable",
    "voip-disable", "iptv", "reboot", "disable", "enable", "restore-factory",
    "resync-config", "delete",
]


@router.post("/{onu_id}/actions/{kind}", response_model=ActionResult)
async def run_action(onu_id: PathId, kind: ActionKind, body: dict, response: Response,
                     db: AsyncSession = Depends(get_db),
                     user: User = Depends(get_current_user)) -> ActionResult:
    """Body bebas per kind (divalidasi di service/pembangun perintah).

    `commands` pada respons SELALU sudah diredaksi — password WiFi/PPPoE tidak pernah
    keluar dari backend. no-store supaya tidak tertinggal di cache browser/proxy.
    """
    response.headers["Cache-Control"] = "no-store"
    try:
        result = await onu_action_service.run_action(db, onu_id, kind, body or {}, user)
    except AppError as exc:
        # Satu bentuk badan untuk endpoint ini: semua galat domain
        # (403, 404, 409, 422, 501) menjawab ActionResult dengan status
        # asli dipertahankan, bukan campuran ActionResult dan bentuk
        # global {"detail": ...} untuk endpoint yang sama.
        response.status_code = exc.status_code
        return ActionResult(ok=False, executed=False, detail=exc.message)
    return ActionResult(**result)
