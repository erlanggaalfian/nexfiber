"""Endpoint TR-069 (GenieACS): pengaturan, profil, device, faults,
detail per ONU, dan aksi job. Baca khusus MANAGERS seperti menu
Settings; tulis pengaturan dan profil adalah baris global tanpa
owner, jadi hanya Superadmin seperti katalog global lain (PRD 3.7,
putaran 25). Aksi per ONU tetap MANAGERS + scope OLT pengguna."""

from typing import Literal

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_db
from app.core.deps import get_current_user, require_roles
from app.core.exceptions import ValidationAppError
from app.core.rbac import MANAGERS, SUPERADMIN
from app.models.user import User
from app.schemas.base import DigitInt, PathId
from app.schemas.olt import JobAccepted
from app.schemas.tr069 import (
    OnuTr069DetailOut,
    Tr069ActionBody,
    Tr069DeviceRow,
    Tr069FaultRow,
    Tr069ProfileCreate,
    Tr069ProfileOut,
    Tr069ProfileUpdate,
    Tr069SettingsOut,
    Tr069SettingsUpdate,
    Tr069StatusOut,
)
from app.services import tr069_service as svc

router = APIRouter(prefix="/api/settings/tr069", tags=["tr069"])
onu_router = APIRouter(prefix="/api/onus", tags=["tr069"])
manager = require_roles(MANAGERS)
superadmin = require_roles({SUPERADMIN})
ACCEPTED = {"response_model": JobAccepted, "status_code": status.HTTP_202_ACCEPTED}


@router.get("/status", response_model=Tr069StatusOut)
async def tr069_status(response: Response,
                       db: AsyncSession = Depends(get_db),
                       user: User = Depends(manager)):
    # URL ACS dan keadaan infrastruktur ACS: no-store pola
    # devices/faults di bawah (putaran 271).
    response.headers["Cache-Control"] = "no-store"
    return await svc.status(db, user)


@router.get("/settings", response_model=Tr069SettingsOut)
async def get_settings(response: Response,
                       db: AsyncSession = Depends(get_db),
                       user: User = Depends(manager)):
    response.headers["Cache-Control"] = "no-store"
    return await svc.get_settings(db)


# PATCH adalah metode yang jujur untuk pembaruan sebagian
# exclude_unset ini (putaran 296); PUT dipertahankan sebagai
# alias kompatibilitas klien lama dengan semantik yang sama.
@router.patch("/settings", response_model=Tr069SettingsOut)
@router.put("/settings", response_model=Tr069SettingsOut)
async def put_settings(body: Tr069SettingsUpdate, response: Response,
                       db: AsyncSession = Depends(get_db),
                       user: User = Depends(superadmin)):
    response.headers["Cache-Control"] = "no-store"
    return await svc.update_settings(db, body.model_dump(exclude_unset=True), user)


@router.get("/profiles", response_model=list[Tr069ProfileOut])
async def list_profiles(response: Response,
                        limit: DigitInt | None = Query(None, ge=1, le=5000),
                        offset: DigitInt = Query(0, ge=0, le=1_000_000),
                        db: AsyncSession = Depends(get_db),
                        user: User = Depends(manager)):
    # Username profil ACS dan penanda kata sandi: no-store
    # (putaran 271). Paginasi opsional + X-Total-Count,
    # terplafon tanpa limit (putaran 286).
    rows, total = await svc.list_profiles_page(
        db, user, limit=limit, offset=offset)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Total-Count"] = str(total)
    return rows


@router.post("/profiles", response_model=Tr069ProfileOut,
             status_code=status.HTTP_201_CREATED)
async def create_profile(body: Tr069ProfileCreate, response: Response,
                         db: AsyncSession = Depends(get_db),
                         user: User = Depends(superadmin)):
    # Bentuk Tr069ProfileOut yang sama dengan daftar no-store
    # (putaran 277).
    response.headers["Cache-Control"] = "no-store"
    return await svc.create_profile(db, body.model_dump(), user)


@router.patch("/profiles/{profile_id}", response_model=Tr069ProfileOut)
async def update_profile(profile_id: PathId, body: Tr069ProfileUpdate,
                         response: Response,
                         db: AsyncSession = Depends(get_db),
                         user: User = Depends(superadmin)):
    response.headers["Cache-Control"] = "no-store"
    return await svc.update_profile(
        db, profile_id, body.model_dump(exclude_unset=True), user)


@router.delete("/profiles/{profile_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_profile(profile_id: PathId, db: AsyncSession = Depends(get_db),
                         user: User = Depends(superadmin)) -> None:
    await svc.delete_profile(db, profile_id, user)


@router.get("/devices", response_model=list[Tr069DeviceRow])
async def list_devices(response: Response,
                       limit: DigitInt | None = Query(None, ge=1, le=1000),
                       offset: DigitInt = Query(0, ge=0, le=1_000_000),
                       db: AsyncSession = Depends(get_db),
                       user: User = Depends(manager)):
    # Daftar device tumbuh mengikuti ONU TR-069 (ribuan pada
    # skala penuh): limit/offset opsional + X-Total-Count pola
    # daftar jobs, supaya frontend bisa beralih ke paginasi
    # tanpa memutus kontrak lama (tanpa limit = seluruh daftar
    # ter-scope seperti sebelumnya, A253-4). Pemotongan halaman
    # kini di service sebelum ringkasan baris dibangun
    # (B256-2): bentuk lama membangun ringkasan semua device
    # lalu memotongnya di sini. Serial/device id perangkat:
    # no-store pola A253-1.
    response.headers["Cache-Control"] = "no-store"
    rows, total = await svc.list_devices_page(
        db, user, limit=limit, offset=offset)
    response.headers["X-Total-Count"] = str(total)
    return rows


@router.get("/faults", response_model=list[Tr069FaultRow])
async def list_faults(response: Response,
                      limit: DigitInt = Query(50, ge=1, le=200),
                      offset: DigitInt = Query(0, ge=0, le=1_000_000),
                      db: AsyncSession = Depends(get_db),
                      user: User = Depends(manager)):
    response.headers["Cache-Control"] = "no-store"
    # Batas Query seperti endpoint daftar lain (422 jujur), bukan
    # clamp diam-diam: limit=0/negatif/raksasa adalah kesalahan
    # klien, bukan permintaan 1/200 baris (putaran 43). Frontend
    # mengirim limit=50. Offset + X-Total-Count (putaran 296):
    # fault lebih tua dari limit kini terjangkau halaman
    # berikutnya dan total membedakan ACS bersih dari
    # daftar terpotong, pola endpoint devices tetangganya.
    rows, total = await svc.list_faults_page(
        db, user, limit=limit, offset=offset)
    response.headers["X-Total-Count"] = str(total)
    return rows


@onu_router.get("/{onu_id}/tr069", response_model=OnuTr069DetailOut)
async def onu_tr069(onu_id: PathId, response: Response,
                    db: AsyncSession = Depends(get_db),
                    user: User = Depends(manager)):
    response.headers["Cache-Control"] = "no-store"
    return await svc.onu_detail(db, onu_id, user)


ActionKind = Literal[
    "push-profile", "reboot", "factory-reset", "refresh", "delete-device",
    "set-params",
]


#: Kunci body yang relevan per kind aksi TR-069. Field kind lain
#: yang terkirim sebelumnya diabaikan diam-diam (reboot + fields
#: menjawab 202 seolah parameter ikut diubah). Dinilai dari kunci
#: yang benar-benar terkirim (model_fields_set), bukan nilai
#: sesudah default skema (wlan_index bawaan 1 bukan kiriman klien).
TR069_ACTION_FIELDS: dict[str, frozenset[str]] = {
    "push-profile": frozenset({"profile_id", "vlan_mode"}),
    # reboot wajib confirm (putaran 300): memutus layanan
    # pelanggan sama seperti reboot OMCI satuan.
    "reboot": frozenset({"confirm"}),
    "factory-reset": frozenset({"confirm"}),
    "refresh": frozenset({"paths", "path"}),
    "delete-device": frozenset({"confirm"}),
    "set-params": frozenset({
        "section", "fields", "items", "index", "wlan_index", "base_path"}),
}


@onu_router.post("/{onu_id}/tr069/actions/{kind}", **ACCEPTED)
async def onu_tr069_action(onu_id: PathId, kind: ActionKind,
                           body: Tr069ActionBody,
                           db: AsyncSession = Depends(get_db),
                           user: User = Depends(manager)):
    foreign = sorted(
        body.model_fields_set - TR069_ACTION_FIELDS.get(kind, frozenset()))
    if foreign:
        raise ValidationAppError(
            f"Field is not relevant for action {kind}: {', '.join(foreign)}")
    # push-profile wajib menyebut profile_id secara eksplisit
    # (null = lepas TR-069): body {} tidak boleh diam-diam berarti
    # melepas profil (putaran 25).
    if kind == "push-profile" and "profile_id" not in body.model_fields_set:
        raise ValidationAppError(
            "profile_id is required for push-profile (null to remove TR-069)")
    # index/wlan_index hanya dipakai section tertentu (putaran
    # 292): worker memakai index hanya untuk lan_port/voice dan
    # wlan_index hanya untuk wlan, jadi nilai eksplisit di
    # section lain sebelumnya diterima lalu diabaikan diam-diam.
    # Dinilai di sini dari nilai/model_fields_set karena skema
    # mengisi bawaan wlan_index=1 dan enqueue mengisi bawaan
    # index=1, sehingga validator service tidak bisa
    # membedakan kiriman eksplisit dari bawaan. Section absen
    # dibiarkan ke galat section service yang lebih jelas.
    if kind == "set-params" and body.section is not None:
        if body.index is not None and body.section not in (
                "lan_port", "voice"):
            raise ValidationAppError(
                f"index is not used by section {body.section}")
        if "wlan_index" in body.model_fields_set \
                and body.section != "wlan":
            raise ValidationAppError(
                f"wlan_index is not used by section {body.section}")
    payload = body.model_dump()
    if payload.get("items"):
        payload["items"] = [dict(i) for i in payload["items"]]
    return JobAccepted(job_id=await svc.enqueue_action(db, onu_id, kind, payload, user))
