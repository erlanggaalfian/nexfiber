from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_db
from app.core.deps import get_current_user, require_roles
from app.core.rbac import MANAGERS, SUPERADMIN
from app.models.user import User
from app.schemas.olt_settings import (
    AdvancedSettingsOut,
    AdvancedSettingsUpdate,
    OltSettingsOut,
    OltSettingsUpdate,
)
from app.schemas.olt import (
    InterfaceOut,
    InterfacesOut,
    JobAccepted,
    OltCreate,
    OltDetail,
    OltOut,
    OltQuickSearchOut,
    OltRow,
    OltSyncStatus,
    OltTestRequest,
    OltTestResult,
    OltUpdate,
    PonBulkResult,
    RebootOnusBody,
    PonAdminChange,
    PonPortOut,
    PonPortUpdate,
    PonZoneChange,
    PortConfigRequest,
    SnmpCommunityProbeRequest,
    SnmpCommunityProbeResult,
)
from app.services import olt_service
from app.schemas.base import DigitInt, PathId, SlotPort, StrictBoolQuery, parse_bool_query

router = APIRouter(prefix="/api/olts", tags=["olts"])
# Role "user" never reaches Settings > OLT Management (PRD 3.7): 403 on every endpoint here.
admin = require_roles(MANAGERS)
# Pengaturan lanjutan (interval polling, sakelar global) berlaku untuk
# seluruh sistem, bukan per OLT: hanya Superadmin yang mengubahnya.
superadmin = require_roles({SUPERADMIN})

@router.get("", response_model=list[OltOut])
async def list_olts(response: Response,
                    limit: DigitInt | None = Query(None, ge=1, le=5000),
                    offset: DigitInt = Query(0, ge=0, le=1_000_000),
                    db: AsyncSession = Depends(get_db),
                    user: User = Depends(get_current_user)):
    # Permukaan OLT membawa IP host infrastruktur, owner_name,
    # access_user_ids, dan penanda kredensial: no-store pola
    # A253-1 (putaran 271). Paginasi opsional +
    # X-Total-Count, terplafon tanpa limit (putaran 286).
    rows, total = await olt_service.list_olts_page(
        db, user, limit=limit, offset=offset)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Total-Count"] = str(total)
    return rows

@router.get("/quick-search", response_model=list[OltQuickSearchOut])
async def quick_search(response: Response,
                       q: str = Query(..., min_length=1, max_length=100),
                       db: AsyncSession = Depends(get_db),
                       user: User = Depends(get_current_user)):
    # Navigasi Quick Search untuk semua peran terautentikasi; hasil
    # tetap disaring scope OLT pengguna di repository. Barisnya
    # membawa host OLT: no-store (putaran 271).
    response.headers["Cache-Control"] = "no-store"
    return await olt_service.quick_search(db, user, q)


@router.get("/rows", response_model=list[OltRow])
async def list_rows(response: Response,
                    search: str | None = Query(None, max_length=100),
                    limit: DigitInt | None = Query(None, ge=1, le=5000),
                    offset: DigitInt = Query(0, ge=0, le=1_000_000),
                    db: AsyncSession = Depends(get_db), user: User = Depends(admin)):
    response.headers["Cache-Control"] = "no-store"
    # Plafon MASTER_LIST_MAX + total (putaran 296), pola
    # GET /api/olts putaran 286: tanpa limit plafon berlaku,
    # bukan daftar tanpa batas.
    rows, total = await olt_service.list_rows_page(
        db, user, search, limit=limit, offset=offset)
    response.headers["X-Total-Count"] = str(total)
    return rows

@router.post("", response_model=OltOut, status_code=status.HTTP_201_CREATED)
async def create_olt(body: OltCreate, response: Response,
                     db: AsyncSession = Depends(get_db),
                     user: User = Depends(admin)):
    response.headers["Cache-Control"] = "no-store"
    return await olt_service.create_olt(db, body, user)

@router.post("/test", response_model=OltTestResult)
async def test_before_save(body: OltTestRequest, response: Response,
                           db: AsyncSession = Depends(get_db),
                           user: User = Depends(admin)):
    # Pesan hasil uji adalah teks perangkat/host uji: no-store
    # pola A253-1 (putaran 277), sama seperti probe community.
    response.headers["Cache-Control"] = "no-store"
    return await olt_service.test_connection(db, body, user)

@router.post("/probe-snmp-community", response_model=SnmpCommunityProbeResult)
async def probe_snmp_community(body: SnmpCommunityProbeRequest,
                               response: Response,
                               db: AsyncSession = Depends(get_db),
                               user: User = Depends(admin)):
    # Badan respons membawa community SNMP teks polos
    # (termasuk community tulis): kredensial perangkat tidak
    # boleh tersimpan cache mana pun (putaran 277).
    response.headers["Cache-Control"] = "no-store"
    return await olt_service.probe_snmp_community(db, body, user)

@router.get("/settings/advanced", response_model=AdvancedSettingsOut)
async def get_advanced(response: Response, db: AsyncSession = Depends(get_db),
                       user: User = Depends(admin)):
    response.headers["Cache-Control"] = "no-store"
    """Pengaturan lanjutan sistem. Perubahan interval polling dan sampler
    berlaku setelah worker dimulai ulang; simpan otomatis (sakelar dan
    menitnya) dan hapus otomatis berlaku langsung."""
    return await olt_service.advanced_settings_out(db)


@router.patch("/settings/advanced", response_model=AdvancedSettingsOut)
async def update_advanced(body: AdvancedSettingsUpdate, response: Response,
                          db: AsyncSession = Depends(get_db),
                          user: User = Depends(superadmin)):
    response.headers["Cache-Control"] = "no-store"
    return await olt_service.update_advanced_settings(db, body, user)


@router.get("/{olt_id}", response_model=OltOut)
async def get_olt(olt_id: PathId, response: Response,
                  db: AsyncSession = Depends(get_db),
                  user: User = Depends(get_current_user)):
    response.headers["Cache-Control"] = "no-store"
    return await olt_service.get_olt(db, olt_id, user)

@router.patch("/{olt_id}", response_model=OltOut)
async def update_olt(olt_id: PathId, body: OltUpdate, response: Response,
                     db: AsyncSession = Depends(get_db),
                     user: User = Depends(admin)):
    response.headers["Cache-Control"] = "no-store"
    return await olt_service.update_olt(db, olt_id, body, user)

@router.delete("/{olt_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_olt(olt_id: PathId, confirm_name: str | None = Query(None, max_length=100),
                     db: AsyncSession = Depends(get_db), user: User = Depends(admin)) -> None:
    await olt_service.delete_olt(db, olt_id, user, confirm_name)

@router.get("/{olt_id}/detail", response_model=OltDetail)
async def get_detail(olt_id: PathId, response: Response,
                     db: AsyncSession = Depends(get_db),
                     user: User = Depends(get_current_user)):
    """Halaman Detail OLT (PRD 3.4.7). Role user boleh baca (tab Monitoring + Daftar ONU);
    scope OLT sudah membatasi baris mana yang terlihat.
    """
    response.headers["Cache-Control"] = "no-store"
    return await olt_service.get_detail(db, olt_id, user)

@router.get("/{olt_id}/sync-status", response_model=OltSyncStatus)
async def sync_status(olt_id: PathId, response: Response,
                     db: AsyncSession = Depends(get_db),
                     user: User = Depends(get_current_user)):
    """Progres rantai sinkron otomatis OLT (dipoll frontend saat OLT baru ditambah).
    Baca-saja; scope OLT membatasi baris mana yang terlihat.
    """
    response.headers["Cache-Control"] = "no-store"
    return await olt_service.sync_status(db, olt_id, user)

@router.post("/{olt_id}/sync-all", response_model=OltSyncStatus,
             status_code=status.HTTP_202_ACCEPTED)
async def sync_all(olt_id: PathId, response: Response,
                   db: AsyncSession = Depends(get_db),
                   user: User = Depends(admin)):
    """"Sinkron ulang semua": rantai onboarding yang sama, idempoten."""
    # Bentuk OltSyncStatus yang sama dengan GET sync-status
    # no-store (putaran 277).
    response.headers["Cache-Control"] = "no-store"
    return await olt_service.sync_all(db, olt_id, user)

@router.get("/{olt_id}/pon-ports", response_model=list[PonPortOut])
async def list_pon_ports(olt_id: PathId, response: Response,
                         db: AsyncSession = Depends(get_db),
                         user: User = Depends(get_current_user)):
    response.headers["Cache-Control"] = "no-store"
    return await olt_service.list_pon_ports(db, olt_id, user)

@router.patch("/{olt_id}/pon-ports/{slot}/{port}", response_model=PonPortOut)
async def update_pon_port(olt_id: PathId, slot: SlotPort, port: SlotPort, body: PonPortUpdate,
                          response: Response,
                          db: AsyncSession = Depends(get_db), user: User = Depends(admin)):
    response.headers["Cache-Control"] = "no-store"
    """Configure port PON: max ONUs per PON (metadata aplikasi). Field
    device dijawab 501 sampai perintah CLI-nya terverifikasi."""
    return await olt_service.update_pon_port(db, olt_id, slot, port, body, user)


@router.post("/{olt_id}/pon-ports/{slot}/{port}/admin", response_model=JobAccepted,
             status_code=status.HTTP_202_ACCEPTED)
async def pon_admin(olt_id: PathId, slot: SlotPort, port: SlotPort, body: PonAdminChange,
                    db: AsyncSession = Depends(get_db), user: User = Depends(admin)):
    """Set PON admin state: antre job pon_port_admin (shutdown/no shutdown)."""
    return JobAccepted(job_id=await olt_service.set_pon_admin(
        db, olt_id, slot, port, body.enabled, user,
        confirm=body.confirm))


@router.post("/{olt_id}/pon-ports/{slot}/{port}/zone", response_model=PonBulkResult)
async def pon_change_zone(olt_id: PathId, slot: SlotPort, port: SlotPort, body: PonZoneChange,
                          db: AsyncSession = Depends(get_db), user: User = Depends(admin)):
    """Change ONUs Zone: pindahkan semua ONU aktif di port ini ke zone tujuan."""
    return await olt_service.pon_change_zone(db, olt_id, slot, port, body, user)


@router.post("/{olt_id}/pon-ports/{slot}/{port}/reboot-onus", response_model=PonBulkResult,
             status_code=status.HTTP_202_ACCEPTED)
async def pon_reboot_onus(olt_id: PathId, slot: SlotPort, port: SlotPort,
                          body: RebootOnusBody,
                          db: AsyncSession = Depends(get_db), user: User = Depends(admin)):
    """Reboot ONUs: antre job reboot_onu untuk ONU online di port ini."""
    return await olt_service.pon_reboot_onus(
        db, olt_id, slot, port, user, confirm=body.confirm)


@router.post("/{olt_id}/slots/{slot}/reboot-onus", response_model=PonBulkResult,
             status_code=status.HTTP_202_ACCEPTED)
async def slot_reboot_onus(olt_id: PathId, slot: SlotPort,
                           body: RebootOnusBody,
                           db: AsyncSession = Depends(get_db), user: User = Depends(admin)):
    """Reboot all ONUs on slot: antre job reboot_onu untuk ONU online di slot ini."""
    return await olt_service.slot_reboot_onus(
        db, olt_id, slot, user, confirm=body.confirm)


@router.post("/{olt_id}/cards/{slot}/reboot")
async def card_reboot(olt_id: PathId, slot: SlotPort,
                      db: AsyncSession = Depends(get_db), user: User = Depends(admin)):
    """Reboot kartu: 501 sampai perintah CLI-nya terverifikasi di device."""
    await olt_service.card_reboot(db, olt_id, slot, user)


@router.post("/{olt_id}/lag")
async def create_lag(olt_id: PathId,
                     db: AsyncSession = Depends(get_db), user: User = Depends(admin)):
    """Create LAG: 501 sampai perintah CLI-nya terverifikasi di device."""
    await olt_service.create_lag(db, olt_id, user)


@router.get("/{olt_id}/interfaces", response_model=InterfacesOut)
async def list_interfaces(olt_id: PathId, response: Response,
                          force: StrictBoolQuery = "false",
                          db: AsyncSession = Depends(get_db),
                          user: User = Depends(admin)):
    # Status port uplink live dari device: no-store (putaran 271).
    response.headers["Cache-Control"] = "no-store"
    """Tab Interfaces (PRD 3.4.7): status port uplink dibaca live dari device.

    force=true melewati cache koalesensi backend untuk Baca ulang
    eksplisit. Bool query ketat true/false saja (putaran 305,
    pola A304-5): koersi longgar bool menerima 1/yes/on sebagai
    True, jadi nilai asing kini dijawab 422 di batas router
    alih-alih diam-diam membuka sesi CLI baca live.
    """
    return await olt_service.list_interfaces(
        db, olt_id, user, force=parse_bool_query(force))

@router.post("/{olt_id}/interfaces/{port:path}/config", response_model=JobAccepted,
             status_code=status.HTTP_202_ACCEPTED)
async def set_port_config(olt_id: PathId,
                          port: Annotated[str, Path(max_length=64)],
                          body: PortConfigRequest,
                          db: AsyncSession = Depends(get_db), user: User = Depends(admin)):
    """Auto-nego/speed/duplex satu port uplink -> job push, pola sama VLAN uplink ports.

    Nama port nyata memuat slash (gei_1/5/1): converter path
    membuat route cocok untuk nama utuh; segmen tunggal lama
    menjawab 404 routing untuk semua port nyata (putaran 115).
    """
    job_id = await olt_service.set_port_config(db, olt_id, port, body, user)
    return JobAccepted(job_id=job_id)

@router.post("/{olt_id}/test", response_model=JobAccepted, status_code=status.HTTP_202_ACCEPTED)
async def test_connection(olt_id: PathId, db: AsyncSession = Depends(get_db),
                          user: User = Depends(admin)):
    job_id = await olt_service.enqueue_olt_job(db, olt_id, "test_connection", user)
    return JobAccepted(job_id=job_id)

@router.post("/{olt_id}/refresh-metrics", response_model=JobAccepted,
             status_code=status.HTTP_202_ACCEPTED)
async def refresh_metrics(olt_id: PathId, db: AsyncSession = Depends(get_db),
                          user: User = Depends(admin)):
    """Tombol Refresh tab Monitoring: antre job sync_olt_metrics yang sama dengan
    scheduler 15 menit (DECISIONS: satu job optical+health, bukan dua).
    """
    job_id = await olt_service.enqueue_olt_job(db, olt_id, "sync_olt_metrics", user)
    return JobAccepted(job_id=job_id)

@router.post("/{olt_id}/save-config", response_model=JobAccepted,
             status_code=status.HTTP_202_ACCEPTED)
async def save_config(olt_id: PathId, db: AsyncSession = Depends(get_db),
                      user: User = Depends(admin)):
    """Save configuration: antre job save_olt_config yang sama dengan jadwal
    per jam (write ke startup, sukses hanya dengan tanda [OK] device)."""
    job_id = await olt_service.enqueue_olt_job(db, olt_id, "save_olt_config", user)
    return JobAccepted(job_id=job_id)


@router.post("/{olt_id}/backup", response_model=JobAccepted,
             status_code=status.HTTP_202_ACCEPTED)
async def backup_config(olt_id: PathId, db: AsyncSession = Depends(get_db),
                        user: User = Depends(admin)):
    job_id = await olt_service.enqueue_olt_job(db, olt_id, "backup_olt_config", user)
    return JobAccepted(job_id=job_id)


@router.get("/{olt_id}/settings", response_model=OltSettingsOut)
async def get_olt_settings(olt_id: PathId, response: Response,
                           db: AsyncSession = Depends(get_db),
                           user: User = Depends(admin)):
    """Pengaturan OLT: kredensial hanya penanda keberadaan, tidak pernah nilai aslinya."""
    response.headers["Cache-Control"] = "no-store"
    return await olt_service.get_olt_settings(db, olt_id, user)


@router.patch("/{olt_id}/settings", response_model=OltSettingsOut)
async def update_olt_settings(olt_id: PathId, body: OltSettingsUpdate,
                              response: Response,
                              db: AsyncSession = Depends(get_db),
                              user: User = Depends(admin)):
    response.headers["Cache-Control"] = "no-store"
    return await olt_service.update_olt_settings(db, olt_id, body, user)


