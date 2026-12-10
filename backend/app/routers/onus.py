from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Depends, Query, Response, status
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_db
from app.core.deps import get_current_user, require_roles
from app.core.exceptions import ValidationAppError
from app.core.rbac import MANAGERS
from app.models.user import User
from app.schemas.olt import JobAccepted
from app.schemas.onu import (
    AuthorizeBody,
    BulkActionBody,
    BulkActionItem,
    BulkActionResult,
    CustomerIdTaken,
    DiagnosticBody,
    OnuDetail,
    OnuInfoBody,
    OnuLog,
    OnuPage,
    OnuStatus,
    PendingCount,
    PendingOnu,
    ReplaceOnuBody,
    SignalBucket,
    SignalPoint,
    SpeedProfileBody,
    StateBody,
    VlanBody,
)
from app.services import olt_service, onu_service
from app.schemas.base import IdInt, PathId, SerialPath

router = APIRouter(prefix="/api/onus", tags=["onus"])
ACCEPTED = {"response_model": JobAccepted, "status_code": status.HTTP_202_ACCEPTED}


@router.get("", response_model=OnuPage)
async def list_onus(
    response: Response,
    q: str | None = Query(None, max_length=200),
    # Filter ini memang multi-nilai di UI Configured (dikirim berulang):
    # FastAPI list menerima satu nilai maupun berulang, jadi kontrak lama
    # (satu nilai) tetap jalan.
    olt_id: list[IdInt] | None = Query(None, max_length=200),
    pon_port_id: list[IdInt] | None = Query(None, max_length=200),
    state: Literal["online", "down", "rx_warn", "not_configured"] | None = None,
    download_speed_profile_id: list[str] | None = Query(None, max_length=200),
    upload_speed_profile_id: list[str] | None = Query(None, max_length=200),
    signal: list[SignalBucket] | None = Query(None, max_length=200, description="RX bucket filter, can be multiple"),
    onu_status: list[OnuStatus] | None = Query(None, max_length=200, alias="status"),
    vlan_id: list[str] | None = Query(None, max_length=200),
    zone_id: list[str] | None = Query(None, max_length=200),
    splitter_id: list[str] | None = Query(None, max_length=200),
    onu_type: list[str] | None = Query(None, max_length=200),
    # Filter layanan/akses (perintah pemilik 2026-12-09): himpunan
    # tertutup sama dengan gerbang service; "none" pada kolom
    # nullable berarti belum terisi.
    config_method: list[Literal["omci", "tr069"]] | None = Query(None, max_length=200),
    tr069_profile_id: list[str] | None = Query(None, max_length=200),
    wan_mode: list[Literal["pppoe", "dhcp", "static", "bridging", "webpage", "none"]] | None = Query(None, max_length=200),
    onu_mode: list[Literal["routing", "bridging", "none"]] | None = Query(None, max_length=200),
    admin_state: list[Literal["enabled", "disabled", "none"]] | None = Query(None, max_length=200),
    mgmt_ip: list[Literal["present", "none"]] | None = Query(None, max_length=200),
    wan_remote: list[Literal["active", "inactive"]] | None = Query(None, max_length=200),
    sort: str = Query("serial", max_length=32),
    page: int = Query(1, ge=1, le=10000),
    size: int = Query(50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    items, total = await onu_service.search_onus(
        db, user, q=q, pon_port_ids=pon_port_id, state=state,
        sort=sort, page=page, size=size,
        signal=signal, status=onu_status,
        olt_ids=olt_id, vlan_ids=vlan_id, zone_ids=zone_id,
        splitter_ids=splitter_id,
        download_speed_profile_ids=download_speed_profile_id,
        upload_speed_profile_ids=upload_speed_profile_id, onu_types=onu_type,
        config_methods=config_method, tr069_profile_ids=tr069_profile_id,
        wan_modes=wan_mode, onu_modes=onu_mode,
        admin_states=admin_state, mgmt_ip=mgmt_ip,
        wan_remote=wan_remote,
    )
    # Baris pelanggan (nama, customer_id) per halaman: no-store
    # seperti detail ONU-nya (A253-1).
    response.headers["Cache-Control"] = "no-store"
    return OnuPage(items=items, total=total, page=page, size=size)

@router.get("/export.csv", response_class=StreamingResponse)
async def export_csv(
    q: str | None = Query(None, max_length=200),
    olt_id: list[IdInt] | None = Query(None, max_length=200),
    pon_port_id: list[IdInt] | None = Query(None, max_length=200),
    state: Literal["online", "down", "rx_warn", "not_configured"] | None = None,
    download_speed_profile_id: list[str] | None = Query(None, max_length=200),
    upload_speed_profile_id: list[str] | None = Query(None, max_length=200),
    signal: list[SignalBucket] | None = Query(None, max_length=200),
    onu_status: list[OnuStatus] | None = Query(None, max_length=200, alias="status"),
    vlan_id: list[str] | None = Query(None, max_length=200),
    zone_id: list[str] | None = Query(None, max_length=200),
    splitter_id: list[str] | None = Query(None, max_length=200),
    onu_type: list[str] | None = Query(None, max_length=200),
    config_method: list[Literal["omci", "tr069"]] | None = Query(None, max_length=200),
    tr069_profile_id: list[str] | None = Query(None, max_length=200),
    wan_mode: list[Literal["pppoe", "dhcp", "static", "bridging", "webpage", "none"]] | None = Query(None, max_length=200),
    onu_mode: list[Literal["routing", "bridging", "none"]] | None = Query(None, max_length=200),
    admin_state: list[Literal["enabled", "disabled", "none"]] | None = Query(None, max_length=200),
    mgmt_ip: list[Literal["present", "none"]] | None = Query(None, max_length=200),
    wan_remote: list[Literal["active", "inactive"]] | None = Query(None, max_length=200),
    sort: str = Query("serial", max_length=32),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Export CSV mengikuti filter aktif (PRD 3.4.5). Parameternya sama persis dengan
    GET /api/onus kecuali paginasi — seluruh hasil filter diexport, dibatasi CSV_MAX.
    Seluruh partisi diambil dari DB sebelum respons dibuka (putaran
    124): download klien yang lambat tidak menahan koneksi pool dan
    snapshot transaksi, dan kegagalan ambil menjawab galat, bukan
    berkas terpotong.
    """
    export = await onu_service.open_csv_export(
        db, user, q=q, pon_port_id=None, state=state,
        sort=sort, signal=signal, status=onu_status,
        olt_ids=olt_id, vlan_ids=vlan_id, zone_ids=zone_id,
        splitter_ids=splitter_id,
        download_speed_profile_ids=download_speed_profile_id,
        upload_speed_profile_ids=upload_speed_profile_id, onu_types=onu_type,
        config_methods=config_method, tr069_profile_ids=tr069_profile_id,
        wan_modes=wan_mode, onu_modes=onu_mode,
        admin_states=admin_state, pon_port_ids=pon_port_id,
        mgmt_ip=mgmt_ip, wan_remote=wan_remote,
    )
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M")
    # Pemotongan di CSV_MAX tidak boleh diam-diam: total hasil filter dan
    # penanda terpotong dikirim sebagai header supaya operator tahu
    # berkasnya belum lengkap dan perlu mempersempit filter. Total
    # dibaca dari partisi pertama sebelum header dikirim.
    return StreamingResponse(
        export.chunks,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="onu-{stamp}.csv"',
                 "X-Total-Count": str(export.total),
                 "X-Truncated": "true" if export.total > onu_service.CSV_MAX else "false",
                 # Berkas berisi data pelanggan: jangan tertinggal di
                 # cache browser/proxy bersama (R9).
                 "Cache-Control": "no-store"},
    )

@router.get("/pending", response_model=list[PendingOnu])
async def list_pending(response: Response, olt_id: IdInt | None = None,
                       limit: int = Query(1000, ge=1, le=1000),
                       offset: int = Query(0, ge=0, le=1_000_000),
                       db: AsyncSession = Depends(get_db),
                       user: User = Depends(get_current_user)):
    # Bentuk respons tetap daftar polos (frontend mengharapkan PendingOnu[]);
    # total dikirim lewat X-Total-Count, limit/offset membuka halaman
    # berikutnya. Batas bawaan 1000 jauh di atas kapasitas fisik pending
    # per OLT, jadi UI saat ini tidak terpotong diam-diam.
    rows, total = await onu_service.list_pending_with_total(
        db, olt_id, user, limit=limit, offset=offset)
    response.headers["X-Total-Count"] = str(total)
    # Baris pending membawa serial perangkat: no-store pola
    # A253-1 (putaran 256).
    response.headers["Cache-Control"] = "no-store"
    return rows

@router.get("/pending/count", response_model=PendingCount)
async def pending_count(olt_id: IdInt | None = None,
                        db: AsyncSession = Depends(get_db),
                        user: User = Depends(get_current_user)):
    """Hitungan pending saja untuk badge Layout.

    Badge hanya menampilkan angka (dipolling 60 detik di semua
    halaman): jalur ini menjalankan satu count anti-join ber-scope
    dan mengembalikan satu angka jujur, bukan sampai 1.000 baris
    PendingOnu yang panjang daftarnya juga salah di atas 1.000."""
    return PendingCount(count=await onu_service.count_pending(db, olt_id, user))

@router.post("/pending/rescan", **ACCEPTED)
async def rescan_pending(olt_id: PathId, db: AsyncSession = Depends(get_db),
                         user: User = Depends(get_current_user)):
    """Tombol "Scan ulang" (PRD 3.4.3). Satu OLT per klik; scan otomatis 1 menit tetap jalan."""
    return JobAccepted(job_id=await olt_service.enqueue_olt_job(
        db, olt_id, "sync_unconfigured", user))

@router.post("/sync", **ACCEPTED)
async def sync_onus(olt_id: PathId, db: AsyncSession = Depends(get_db),
                    user: User = Depends(get_current_user)):
    """Tombol "Sync pelanggan" (PRD 3.4.5): baca ulang ONU terdaftar dari satu OLT.

    Memakai job sync_onu_status yang sudah ada — jangan bikin alur sinkron sendiri.
    """
    return JobAccepted(job_id=await olt_service.enqueue_olt_job(
        db, olt_id, "sync_onu_status", user))

@router.get("/customer-id-taken", response_model=CustomerIdTaken)
async def customer_id_taken(customer_id: str = Query(..., max_length=50),
                            db: AsyncSession = Depends(get_db),
                            user: User = Depends(get_current_user)):
    # Ber-scope: tanpa user, endpoint ini menjadi oracle global customer_id
    # milik tenant lain (lihat exists_customer_id_scoped).
    return CustomerIdTaken(
        taken=await onu_service.customer_id_taken(db, customer_id, user))

@router.post("/authorize", **ACCEPTED)
async def authorize(body: AuthorizeBody, db: AsyncSession = Depends(get_db),
                    user: User = Depends(get_current_user)):
    return JobAccepted(job_id=await onu_service.create_and_enqueue_authorize(db, body, user))

@router.post("/bulk", response_model=BulkActionResult, status_code=status.HTTP_202_ACCEPTED)
async def bulk_action(body: BulkActionBody, db: AsyncSession = Depends(get_db),
                      user: User = Depends(get_current_user)):
    """Aksi massal tabel Configured. Hapus massal butuh role manager (sama dengan DELETE satuan)."""
    if body.action == "delete_onu":
        require_roles(MANAGERS)(user)
    # Aksi massal destruktif wajib konfirmasi server
    # (putaran 274): dialog UI saja tidak menahan panggilan
    # API keliru yang menghapus/me-reboot/menonaktifkan
    # sampai 200 ONU sekaligus.
    if (body.action in ("delete_onu", "reboot_onu")
            or (body.action == "set_state" and body.enabled is False))\
            and body.confirm is not True:
        raise ValidationAppError(
            f"Bulk action {body.action} writes to the devices: "
            "requires confirm=true")
    payload = {k: v for k, v in body.model_dump(
        exclude={"serials", "action", "confirm"}).items()
        if v is not None} or None
    items = await onu_service.enqueue_bulk(db, body.serials, body.action, user, payload)
    return BulkActionResult(
        items=[BulkActionItem(**i) for i in items],
        queued=sum(1 for i in items if i["job_id"] is not None),
        failed=sum(1 for i in items if i["job_id"] is None),
    )

@router.get("/{serial}", response_model=OnuDetail)
async def get_onu(serial: SerialPath, response: Response, db: AsyncSession = Depends(get_db),
                  user: User = Depends(get_current_user)):
    # Detail memuat data pelanggan dan kredensial PPPoE terdekripsi
    # untuk operator: no-store supaya tidak tertinggal di cache
    # browser/proxy bersama (R9), sama seperti diagnostik dan trafik.
    response.headers["Cache-Control"] = "no-store"
    return await onu_service.get_onu(db, serial, user)

@router.patch("/{serial}/info", response_model=OnuDetail)
async def update_info(serial: SerialPath, body: OnuInfoBody, response: Response,
                      db: AsyncSession = Depends(get_db),
                      user: User = Depends(get_current_user)):
    """Edit data pelanggan/lokasi (kolom DB saja, tanpa perintah ke OLT) — PRD 3.4.6."""
    response.headers["Cache-Control"] = "no-store"
    return await onu_service.update_info(db, serial, body, user)

@router.post("/{serial}/refresh", **ACCEPTED)
async def refresh_detail(serial: SerialPath, db: AsyncSession = Depends(get_db),
                         user: User = Depends(get_current_user)):
    """Baca ulang live dari OLT (optical, versi, running-config). Read-only, tetap lewat job."""
    return JobAccepted(job_id=await onu_service.enqueue_onu_job(
        db, serial, "refresh_onu_detail", user))

@router.post("/{serial}/resync", **ACCEPTED)
async def resync(serial: SerialPath, db: AsyncSession = Depends(get_db),
                 user: User = Depends(get_current_user)):
    return JobAccepted(job_id=await onu_service.enqueue_onu_job(db, serial, "resync_onu", user))

@router.post("/{serial}/vlan", **ACCEPTED)
async def set_vlan(serial: SerialPath, body: VlanBody, db: AsyncSession = Depends(get_db),
                   user: User = Depends(get_current_user)):
    job_id = await onu_service.enqueue_onu_job(db, serial, "set_onu_vlan", user, body.model_dump())
    return JobAccepted(job_id=job_id)

@router.post("/{serial}/replace", **ACCEPTED)
async def replace(serial: SerialPath, body: ReplaceOnuBody, db: AsyncSession = Depends(get_db),
                  user: User = Depends(get_current_user)):
    # PRD 3.7: replace adalah kerja operasional User (baris "Reboot,
    # resync, ubah speed/VLAN/mode, replace, nonaktifkan ONU"), bukan
    # aksi manager seperti restore factory/hapus. Cakupan OLT tetap
    # ditegakkan di enqueue_onu_job (luar scope = 404).
    # Replace menghapus entry lama di device: konfirmasi
    # server wajib, sama seperti pintu replace-sn aksi ONU
    # (putaran 274).
    if body.confirm is not True:
        raise ValidationAppError(
            "Replace writes to the device: requires confirm=true")
    job_id = await onu_service.enqueue_onu_job(
        db, serial, "replace_onu", user,
        body.model_dump(exclude={"confirm"}))
    return JobAccepted(job_id=job_id)

@router.post("/{serial}/restore-factory", **ACCEPTED)
async def restore_factory(serial: SerialPath, db: AsyncSession = Depends(get_db),
                          user: User = Depends(require_roles(MANAGERS))):
    """Destruktif: ONU kembali ke setelan pabrik. Role manager + konfirmasi di UI."""
    return JobAccepted(job_id=await onu_service.enqueue_onu_job(
        db, serial, "restore_factory", user))

@router.post("/{serial}/diagnostics", **ACCEPTED)
async def diagnostics(serial: SerialPath, body: DiagnosticBody, response: Response,
                      db: AsyncSession = Depends(get_db),
                      user: User = Depends(get_current_user)):
    """Tombol Status / Show running-config / Info SW di Detail ONU — read-only ke OLT.

    Satu endpoint, `view` menentukan laporan mana yang dibaca. Hasil tidak ikut di
    response ini (hanya `job_id`); teks output ada di `job.result.output` lewat
    `GET /api/jobs/{id}` atau SSE job.

    `view=running` menampilkan config UTUH tanpa penyamaran dan dibatasi role
    superadmin/admin dalam scope OLT-nya (dicek di service, bukan hanya di UI).
    no-store supaya jejaknya tidak tertinggal di cache browser/proxy.
    """
    response.headers["Cache-Control"] = "no-store"
    job_id = await onu_service.enqueue_diagnostic(db, serial, body.view, user)
    return JobAccepted(job_id=job_id)

@router.get("/{serial}/signal", response_model=list[SignalPoint])
async def signal(serial: SerialPath, response: Response,
                 range: Literal["24h", "48h", "7d", "30d"] = "24h",
                 db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    # Histori sinyal per pelanggan: no-store pola A253-1
    # (putaran 268), sama seperti detail dan trafik ONU.
    response.headers["Cache-Control"] = "no-store"
    return await onu_service.signal_history(db, serial, range, user)

@router.get("/{serial}/logs", response_model=list[OnuLog])
async def logs(serial: SerialPath, response: Response,
               limit: int = Query(100, ge=1, le=500),
               db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    # Log aktivitas per ONU (aktor, aksi, waktu): no-store pola
    # A253-1 (putaran 268), sama seperti daftar log global.
    response.headers["Cache-Control"] = "no-store"
    return await onu_service.onu_logs(db, serial, limit, user)

@router.post("/{serial}/reboot", **ACCEPTED)
async def reboot(serial: SerialPath, db: AsyncSession = Depends(get_db),
                 user: User = Depends(get_current_user)):
    return JobAccepted(job_id=await onu_service.enqueue_onu_job(db, serial, "reboot_onu", user))

@router.post("/{serial}/state", **ACCEPTED)
async def set_state(serial: SerialPath, body: StateBody, db: AsyncSession = Depends(get_db),
                    user: User = Depends(get_current_user)):
    job_id = await onu_service.enqueue_onu_job(db, serial, "set_state", user, body.model_dump())
    return JobAccepted(job_id=job_id)

@router.post("/{serial}/speed-profile", **ACCEPTED)
async def speed_profile(serial: SerialPath, body: SpeedProfileBody, db: AsyncSession = Depends(get_db),
                        user: User = Depends(get_current_user)):
    job_id = await onu_service.enqueue_onu_job(
        db, serial, "apply_speed_profile", user, body.model_dump()
    )
    return JobAccepted(job_id=job_id)

@router.delete("/{serial}", **ACCEPTED)
async def delete(serial: SerialPath,
                 reason: str | None = Query(None, max_length=50),
                 details: str | None = Query(None, max_length=500),
                 db: AsyncSession = Depends(get_db),
                 user: User = Depends(require_roles(MANAGERS))):
    # Batas sama dengan BulkActionBody. details tanpa reason tetap
    # diteruskan (dulu dibuang diam-diam karena payload hanya dibuat
    # bila reason terisi): rincian operator tidak boleh hilang tanpa
    # jejak hanya karena alasan tidak dipilih.
    payload = {"reason": reason, "details": details}\
        if (reason or details) else None
    return JobAccepted(job_id=await onu_service.enqueue_onu_job(
        db, serial, "delete_onu", user, payload))
