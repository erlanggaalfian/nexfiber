"""`/api/onus/{onu_id}/...` — aksi & konfigurasi ONU (semua modal SmartOLT).

Kontrak (frontend bergantung, nama field TIDAK boleh berubah):
  GET  /api/onus/{id}/actions        -> {actions:[{kind, supported, writes_device, note?}]}
  GET  /api/onus/{id}/config-options -> isi dropdown semua modal
  PUT  /api/onus/{id}/location       -> OnuDetail (hanya DB Nexfiber, tanpa device)
  POST /api/onus/{id}/refresh-ip     -> {ip_address: str|null, wan_ip_address: str|null}
                                        (read-only, satu perintah; kolom terpisah —
                                        ip_address = IP VLAN management,
                                        wan_ip_address = IP VLAN non-management)
  POST /api/onus/{id}/actions/{kind} -> {ok, executed, detail, commands:[str tanpa sandi]}

Router terpisah dari `onus.py` (yang berkunci serial) karena kontrak ini berkunci id DB.
Harus di-include SEBELUM `onus.router` supaya `/{id}/...` tidak ketelan `/{serial}`.
Kind yang sintaksnya belum terbukti di device -> 501, tidak pernah dikarang.
"""

from typing import Literal

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, Field, model_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_db
from app.core.deps import get_current_user
from app.core.exceptions import AppError
from app.models.user import User
from app.schemas.base import BIGINT_MAX, RequestModel, StrictFloat, check_coordinate_pair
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
    # Opsional (putaran 379): Detail ONU mengedit Customer ID lewat
    # endpoint ini, tetapi klien lama yang tidak mengirimnya harus
    # tetap jalan. Tanpa validator teks di sini: service memvalidasi
    # ulang lewat OnuInfoBody (clean_name menolak kosong/kontrol,
    # null eksplisit ditolak, duplikat 409), satu tempat saja.
    customer_id: str | None = Field(None, max_length=50)
    customer_name: str | None = Field(max_length=255)
    address: str | None = Field(max_length=500)
    contact: str | None = Field(max_length=100)
    # StrictFloat seperti skema koordinat lain (putaran 85): float
    # polos menerima bool True sebagai 1.0, sehingga koordinat
    # "true" tersimpan sebagai lintang 1.0 diam-diam.
    latitude: StrictFloat | None = Field(ge=-90, le=90)
    longitude: StrictFloat | None = Field(ge=-180, le=180)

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
    # Konflik enqueue 409 membawa id job aktif yang sama seperti
    # bentuk galat global {"active_job_id": ...} (DECISIONS.md):
    # frontend membaca field ini untuk menonton job yang sedang
    # berjalan alih-alih menampilkan galat mentah.
    active_job_id: IdInt | None = None


class ActionInfo(BaseModel):
    kind: str
    supported: bool
    writes_device: bool
    note: str | None


class ActionsOut(BaseModel):
    actions: list[ActionInfo]


class VlanOption(BaseModel):
    number: int
    name: str
    is_management: bool
    # Baris efektif per nomor untuk OLT ONU ini; has_egress
    # meniru gerbang require_vlan_egress penambahan VLAN
    # (putaran 280) supaya modal bisa menandai pilihan yang
    # pasti ditolak backend.
    has_egress: bool


class NamedOption(BaseModel):
    id: int
    name: str


class SplitterOption(BaseModel):
    id: int
    name: str
    zone_id: int | None
    # ports = Splitter.capacity, nullable: splitter auto-provision
    # odb_ lahir tanpa ratio/capacity (pasangan NULL sah menurut
    # ck_splitters_ratio_capacity). int polos menolaknya 422 dan
    # mematikan seluruh config-options (regresi putaran 256,
    # terbukti live ONU 764). Frontend bertipe number | null.
    ports: int | None


class SpeedProfileOption(BaseModel):
    id: int
    name: str
    direction: str
    speed_kbps: int
    pushed: bool


class ConfigOptionsOut(BaseModel):
    vlans: list[VlanOption]
    zones: list[NamedOption]
    splitters: list[SplitterOption]
    sectors: list[NamedOption]
    speed_profiles: list[SpeedProfileOption]
    onu_types: list[NamedOption]
    wan_modes: list[str]
    # Penanda plafon MASTER_LIST_MAX per daftar dropdown
    # (putaran 296, VLAN/profil putaran 322): True berarti
    # daftar terpotong plafon dan tidak utuh; aditif, klien
    # lama mengabaikannya.
    vlans_truncated: bool = False
    speed_profiles_truncated: bool = False
    zones_truncated: bool = False
    splitters_truncated: bool = False
    onu_types_truncated: bool = False


class RefreshIpOut(BaseModel):
    ip_address: str | None
    wan_ip_address: str | None


@router.get("/{onu_id}/actions", response_model=ActionsOut)
async def list_actions(onu_id: PathId, response: Response,
                       db: AsyncSession = Depends(get_db),
                       user: User = Depends(get_current_user)) -> ActionsOut:
    # Model respons + no-store pola A253-1/A253-2 (putaran 256):
    # dict bebas sebelumnya meneruskan field asing service apa
    # adanya ke kawat.
    response.headers["Cache-Control"] = "no-store"
    return ActionsOut.model_validate(
        await onu_action_service.list_actions(db, onu_id, user))


@router.get("/{onu_id}/config-options", response_model=ConfigOptionsOut)
async def config_options(onu_id: PathId, response: Response,
                         db: AsyncSession = Depends(get_db),
                         user: User = Depends(get_current_user)) -> ConfigOptionsOut:
    # Dropdown membawa nama zone/splitter tenant pemanggil:
    # no-store seperti daftar sensitif lain.
    response.headers["Cache-Control"] = "no-store"
    return ConfigOptionsOut.model_validate(
        await onu_action_service.config_options(db, onu_id, user))


@router.post("/{onu_id}/refresh-ip", response_model=RefreshIpOut)
async def refresh_ip(onu_id: PathId, response: Response,
                     db: AsyncSession = Depends(get_db),
                     user: User = Depends(get_current_user)) -> RefreshIpOut:
    """IP ONU terbaca device untuk tautan Detail ONU; read-only, tanpa `confirm`.

    Vendor non-ZTE dijawab 501 bentuk galat global {"detail": ...} lewat
    NotSupportedError (AppError): bentuk kawat sama seperti sebelumnya,
    tetapi galatnya kini galat domain, bukan NotImplementedError bawaan
    Python yang juga bisa berarti bug pemrograman. Frontend menampilkan
    kegagalan ini sebagai catatan, bukan diam-diam.
    """
    # IP pelanggan tidak boleh tertinggal di cache (putaran 256).
    response.headers["Cache-Control"] = "no-store"
    return RefreshIpOut.model_validate(
        await onu_action_service.refresh_ip(db, onu_id, user))


@router.put("/{onu_id}/location", response_model=OnuDetail)
async def update_location(onu_id: PathId, body: LocationBody, response: Response,
                          db: AsyncSession = Depends(get_db),
                          user: User = Depends(get_current_user)) -> OnuDetail:
    response.headers["Cache-Control"] = "no-store"
    # exclude_unset: customer_id opsional yang tidak dikirim tidak
    # boleh menjadi null eksplisit (ditolak update_info); field
    # wajib lain selalu terkirim karena required.
    return await onu_action_service.update_location(
        db, onu_id, body.model_dump(exclude_unset=True), user)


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
        # global {"detail": ...} untuk endpoint yang sama. Extra dan
        # header galat tidak boleh hilang di terjemahan ini: konflik
        # enqueue membawa active_job_id dan cooldown membawa
        # Retry-After, sama seperti handler global meneruskannya.
        response.status_code = exc.status_code
        for key, value in exc.headers.items():
            response.headers[key] = value
        return ActionResult(ok=False, executed=False, detail=exc.message,
                            active_job_id=exc.extra.get("active_job_id"))
    # Konsistensi 202 job async (A157-7): hasil berjob_id berarti
    # pekerjaan baru antre, belum selesai — 202 seperti endpoint
    # job lain. Aksi langsung yang tuntas sinkron tetap 200.
    # Bentuk badan tidak berubah; klien membaca job_id dari badan.
    if result.get("job_id") is not None:
        response.status_code = 202
    return ActionResult(**result)
