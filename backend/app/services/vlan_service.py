"""VLAN master data + push ke OLT (DECISIONS: fase ini backend-only, UI penuh nanti di
Detail OLT). API side: tulis baris + enqueue job dalam satu commit. Worker side: kirim
command ke OLT lewat driver, hasil mentah dicatat ke activity_logs.
"""

from sqlalchemy import func, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.changes import changed_after, effective_changes
from app.core.exceptions import (
    ConflictError,
    ForbiddenError,
    NotFoundError,
    ValidationAppError,
    is_unique_violation,
)
from app.core.payload_int import job_payload, payload_id
from app.core.rbac import MANAGERS, SUPERADMIN, scope_olt_ids
from app.drivers.base import OltDriver
from app.drivers.errors import result_error
from app.drivers.types import DriverResult, debug_log
from app.models.job import Job
from app.models.olt import Olt
from app.models.onu import Onu
from app.models.onu_preset import OnuPreset
from app.models.speed_profile import SpeedProfile
from app.models.tr069 import Tr069Profile
from app.models.user import User
from app.models.vlan import Vlan
from app.repositories import job_repo, master_data_repo, olt_repo, onu_repo
from app.repositories.activity_log_repo import log_activity
from app.schemas.vlan import VlanCreate, VlanUpdate
from app.services import job_service
from app.services.onu_service import _require_olt_active, ensure_writes_allowed


async def list_vlans(db: AsyncSession, olt_id: int | None, user: User,
                     include_inactive: bool = False) -> list[dict]:
    # DRY: query + scope VLAN sudah ada di onu_repo.list_vlans (dipakai dropdown lama).
    # include_inactive hanya untuk manager (tab VLANs Detail OLT): baris yang
    # push-nya gagal tetap terlihat dengan push_state "failed" dan bisa
    # dipush ulang. Dropdown otorisasi memanggil tanpa flag ini (aktif saja),
    # sama seperti pola speed profile.
    if include_inactive and user.role not in MANAGERS:
        include_inactive = False
    if olt_id is not None:
        # olt_id eksplisit di luar scope / terhapus / tidak ada = 404,
        # bukan 200 berisi baris global saja.
        if await olt_repo.get_active(db, olt_id, scope_olt_ids(user)) is None:
            raise NotFoundError("OLT tidak ditemukan")
    rows = await onu_repo.list_vlans(db, olt_id, scope_olt_ids(user),
                                     include_inactive=include_inactive)
    pending_ids = await _pending_push_ids(db, [v.id for v in rows if not v.is_active])
    return [_vlan_out(v, pending_ids) for v in rows]


async def _pending_push_ids(db: AsyncSession, vlan_ids: list[int]) -> set[int]:
    if not vlan_ids:
        return set()
    # Hanya kunci payload yang dibutuhkan: entitas Job penuh ikut
    # menarik payload dan result JSONB utuh pada tiap daftar VLAN.
    # Operator ->> mengambil vlan_db_id sebagai teks di SQL; payload
    # bukan dict menghasilkan NULL dan tersaring sendiri.
    vlan_db_id = Job.payload["vlan_db_id"].astext
    rows = (await db.execute(
        select(vlan_db_id).where(
            Job.job_type == "create_vlan",
            Job.status.in_(("pending", "running")),
            vlan_db_id.in_([str(v) for v in vlan_ids])))).scalars().all()
    return {int(v) for v in rows if v is not None}


def _vlan_out(vlan: Vlan, pending_ids: set[int]) -> dict:
    from app.schemas.onu import VlanOut

    item = VlanOut.model_validate(vlan).model_dump()
    if vlan.is_active or vlan.olt_id is None:
        item["push_state"] = "active"
    elif vlan.id in pending_ids:
        item["push_state"] = "pending"
    else:
        item["push_state"] = "failed"
    return item


async def vlan_out(db: AsyncSession, vlan: Vlan) -> dict:
    return _vlan_out(vlan, await _pending_push_ids(db, [vlan.id]))


async def push_vlan(db: AsyncSession, vlan_db_id: int, user: User) -> int:
    """Antre ulang create_vlan untuk baris nonaktif yang push-nya gagal.

    Idempoten: baris yang sudah aktif dijawab 409 (tidak ada yang perlu
    dipush), dan bila job create_vlan untuk baris ini masih pending/running
    job yang sama dikembalikan tanpa membuat job baru.
    """
    vlan = await _get_scoped(db, vlan_db_id, user)
    _require_global_write(vlan, user)
    if vlan.olt_id is None:
        raise ConflictError("VLAN global tidak dipush ke OLT")
    if vlan.is_active:
        raise ConflictError(f"VLAN {vlan.vlan_id} sudah aktif di OLT")
    ensure_writes_allowed()
    # OLT nonaktif ditolak di enqueue (409), bukan job 202 yang lalu
    # dibatalkan worker: pola yang sama dengan enqueue ONU/OLT.
    await _require_olt_active(db, vlan.olt_id)
    jobs = (await db.execute(select(Job).where(
        Job.job_type == "create_vlan", Job.olt_id == vlan.olt_id,
        Job.status.in_(("pending", "running"))))).scalars().all()
    for job in jobs:
        if isinstance(job.payload, dict) and job.payload.get("vlan_db_id") == vlan.id:
            return job.id
    try:
        job = await job_service.enqueue(db, "create_vlan", olt_id=vlan.olt_id,
                                        payload={"vlan_db_id": vlan.id},
                                        created_by=user.id)
    except ConflictError as exc:
        # Balapan dua push bersamaan: keduanya lolos bacaan di atas,
        # enqueue kedua ditolak anti-tumpuk payload. Idempotensi
        # yang dijanjikan docstring berarti pemanggil kedua menerima
        # job aktif yang sama, bukan 409 (putaran 55). Konflik lain
        # (mis. OLT baru saja dinonaktifkan) tidak membawa
        # active_job_id dan tetap diteruskan.
        active_id = exc.extra.get("active_job_id") or \
            await job_repo.active_id_for_olt_payload(
                db, vlan.olt_id, "create_vlan", "vlan_db_id", vlan.id)
        if active_id is None:
            raise
        return int(active_id)
    await log_activity(db, action="vlan.push_requested", entity_type="vlan",
                       entity_id=str(vlan.id), success=True, user_id=user.id,
                       olt_id=vlan.olt_id, job_id=job.id)
    await db.commit()
    return job.id


async def _get_scoped(db: AsyncSession, vlan_db_id: int, user: User,
                      *, allow_deleted_olt: bool = False) -> Vlan:
    vlan = await db.get(Vlan, vlan_db_id)
    if vlan is None:
        raise NotFoundError(f"VLAN {vlan_db_id} not found")
    if vlan.olt_id is not None:
        if allow_deleted_olt:
            # Jalur hapus cleanup: baris zombie OLT terhapus boleh
            # dijangkau pemilik scope-nya supaya bisa dibersihkan;
            # tenant lain tetap 404.
            olt = await db.get(Olt, vlan.olt_id)
            if olt is not None and olt.deleted_at is not None:
                scope = scope_olt_ids(user)
                if scope is not None and await db.scalar(
                        select(Olt.id).where(Olt.id == vlan.olt_id,
                                             Olt.id.in_(scope))) is None:
                    raise NotFoundError(f"VLAN {vlan_db_id} not found")
                return vlan
        # Di luar cakupan OLT = 404, sama seperti endpoint lain (PRD 3.7).
        await _get_olt(db, vlan.olt_id, user)
    return vlan


def _require_global_write(vlan: Vlan, user: User) -> None:
    """VLAN global (olt_id NULL) berlaku untuk semua OLT: tulis hanya
    Superadmin (PRD 3.7: Admin mengelola OLT miliknya). Baca tetap terbuka
    untuk dropdown semua manager."""
    if vlan.olt_id is None and user.role != SUPERADMIN:
        raise ForbiddenError("VLAN global hanya bisa diubah Superadmin")


async def _get_olt(db: AsyncSession, olt_id: int, user: User):
    olt = await olt_repo.get_active(db, olt_id, scope_olt_ids(user))
    if olt is None:
        raise NotFoundError(f"OLT {olt_id} not found")
    return olt


async def create_vlan(db: AsyncSession, body: VlanCreate, user: User) -> tuple[Vlan, int | None]:
    """Baris VLAN + job push dalam satu commit. olt_id NULL = VLAN global, tanpa job."""
    if body.olt_id is not None:
        await _get_olt(db, body.olt_id, user)
        ensure_writes_allowed()
        await _require_olt_active(db, body.olt_id)
    elif user.role != SUPERADMIN:
        raise ForbiddenError("VLAN global hanya bisa dibuat Superadmin")
    vlan = Vlan(**body.model_dump())
    # VLAN OLT dibuat TIDAK AKTIF sampai push_create sukses di worker (yang
    # mengeset is_active=True). Sebelumnya default model True membuat baris
    # tampil aktif padahal perintah belum tentu sampai ke perangkat. VLAN
    # global tanpa job tetap aktif langsung (tidak ada push yang ditunggu).
    if vlan.olt_id is not None:
        vlan.is_active = False
    db.add(vlan)
    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        if is_unique_violation(exc):
            from app.core.exceptions import integrity_constraint

            if "global" in (integrity_constraint(exc) or ""):
                raise ConflictError(
                    f"VLAN {body.vlan_id} sudah ada sebagai VLAN global") from exc
            raise ConflictError(f"VLAN {body.vlan_id} already exists on this OLT") from exc
        raise
    job_id = None
    if vlan.olt_id is not None:
        job = await job_service.enqueue(db, "create_vlan", olt_id=vlan.olt_id,
                                        payload={"vlan_db_id": vlan.id}, created_by=user.id)
        job_id = job.id
    await log_activity(db, action="vlan.create", entity_type="vlan", entity_id=str(vlan.id),
                       success=True, user_id=user.id, olt_id=vlan.olt_id)
    await db.commit()
    await db.refresh(vlan)
    return vlan, job_id


async def update_vlan(db: AsyncSession, vlan_db_id: int, body: VlanUpdate, user: User) -> Vlan:
    """Edit atribut VLAN di DB saja.

    JUJUR soal perangkat: untuk VLAN yang SUDAH ADA, tidak ada perintah push yang
    mengirim ulang description/gemport/tag_action/user_vlan — `push_ports` hanya
    mengirim perintah switchport per port uplink, dan `push_create` (yang memang
    mengirim description) hanya terjadi sekali saat pembuatan. Jadi perubahan
    field-field itu di sini hanya tersimpan di DB sampai VLAN dihapus dan dibuat
    ulang; UI wajib menyampaikan hal itu, bukan mengklaim perangkat ikut berubah.
    """
    vlan = await _get_scoped(db, vlan_db_id, user)
    _require_global_write(vlan, user)
    values = body.model_dump(exclude_unset=True)
    # Keputusan (lihat laporan): perubahan `type` DITOLAK bila VLAN masih
    # dirujuk, bukan sekadar diperingatkan. Alasan: tipe menentukan perilaku
    # layanan di perangkat (internet/management/voip/iptv), tetapi update_vlan
    # adalah DB-only — tidak ada perintah yang mengirim ulang tipe ke perangkat
    # (lihat docstring fungsi ini). Mengizinkan perubahan tipe berarti DB
    # mengklaim tipe baru sementara perangkat tetap memakai tipe lama, dan
    # tidak ada jalan "push ulang tipe" untuk memperbaikinya kecuali hapus +
    # buat ulang. Menolak lebih jujur daripada peringatan yang bisa diabaikan.
    if "type" in values and values["type"] is not None and values["type"] != vlan.type:
        await _ensure_unused(db, vlan, reason="mengubah tipe")
    changed = effective_changes(vlan, values)
    if not changed:
        return vlan
    for field, value in changed.items():
        setattr(vlan, field, value)
    await log_activity(db, action="vlan.update", entity_type="vlan", entity_id=str(vlan.id),
                       success=True, user_id=user.id, olt_id=vlan.olt_id,
                       after=changed_after(body.model_dump(exclude_unset=True, mode="json"), changed))
    await db.commit()
    await db.refresh(vlan)
    return vlan


def _normalize_ports(ports: object, *, allow_empty: bool = False) -> dict[str, str]:
    """Normalisasi map port uplink satu bentuk untuk enqueue + worker.

    Map kosong/bukan dict/mode tidak sah ditolak: menerima payload
    kosong tanpa pencabutan berarti job sukses palsu tanpa mengubah
    perangkat. Map kosong SAH hanya bila ada port yang dicabut
    (allow_empty: operator mengosongkan semua port VLAN ini). Dua
    bentuk nama yang menormalisasi ke port sama (gei-1/1/1 dan
    gei_1/1/1) dengan mode bertentangan ditolak, bukan diam-diam
    salah satu menang."""
    from app.drivers.zte_c320 import validate_uplink_name

    if not isinstance(ports, dict) or (not ports and not allow_empty):
        raise ValidationAppError("Daftar port uplink kosong")
    out: dict[str, str] = {}
    for name, mode in ports.items():
        if mode not in ("tagged", "untagged"):
            raise ValidationAppError(f"Mode port tidak valid: {mode!r}")
        try:
            key = validate_uplink_name(str(name))
        except ValueError as exc:
            raise ValidationAppError(str(exc)) from exc
        if key in out and out[key] != mode:
            raise ValidationAppError(
                f"Port {key} disebut dua kali dengan mode bertentangan")
        out[key] = mode
    return out


async def set_ports(db: AsyncSession, vlan_db_id: int, ports: dict[str, str],
                    user: User) -> int:
    """Konfigurasi tagged/untagged port uplink: enqueue job push, TANPA menulis DB dulu.

    Dulu `vlan.uplink_ports` ditulis saat enqueue, jadi job yang gagal pun membuat DB
    mengklaim konfigurasi yang tidak pernah sampai ke perangkat. Sekarang yang
    ditulis saat enqueue hanya niat di payload job; `push_ports` (worker) yang
    menulis `uplink_ports` setelah driver sukses.

    Port yang DIHILANGKAN dari map dicabut dari perangkat oleh driver
    (`no switchport vlan <vlan>` di `zte_c320.set_vlan_ports`, termasuk lepas
    PVID saat perangkat menjawab 60591). Worker menghitung ulang port yang
    dicabut dari keadaan DB saat eksekusi, bukan hanya niat payload, lalu
    menulis `uplink_ports` persis map baru sesudah driver sukses.
    """
    vlan = await _get_scoped(db, vlan_db_id, user)
    if vlan.olt_id is None:
        raise ConflictError("VLAN global tidak punya port uplink; pilih VLAN milik OLT")
    if vlan.is_active is False:
        # VLAN belum terpasang di perangkat (push gagal/masih antre):
        # perintah switchport untuk VLAN yang belum ada hanya gagal di
        # perangkat. Push VLAN-nya dulu sampai aktif.
        raise ConflictError(
            f"VLAN {vlan.vlan_id} belum aktif di OLT; push VLAN dulu sebelum mengatur port")
    ensure_writes_allowed()
    await _require_olt_active(db, vlan.olt_id)
    # Normalisasi selalu berjalan (bukan hanya saat daftar uplink
    # dikenal): payload job dan DB menyimpan bentuk kanonik yang sama
    # dengan perintah perangkat. Validasi terhadap daftar uplink OLT
    # menolak salah ketik 422 di muka; daftar kosong (belum pernah
    # tersinkron) mempertahankan perilaku longgar yang ada.
    from app.drivers.zte_c320 import normalize_uplink_name

    old = vlan.uplink_ports or {}
    # Map kosong sah hanya sebagai pencabutan semua port yang terpasang.
    ports = _normalize_ports(ports, allow_empty=bool(old))
    olt = await db.get(Olt, vlan.olt_id)
    known = {normalize_uplink_name(str(p)) for p in (olt.uplink_ports or [])} if olt else set()
    if known:
        unknown = sorted(p for p in ports if p not in known)
        if unknown:
            raise ValidationAppError(
                f"Port tidak dikenal di OLT ini: {', '.join(unknown)}")
    removed = sorted(p for p in old if p not in ports)
    job = await job_service.enqueue(db, "set_vlan_ports", olt_id=vlan.olt_id,
                                    payload={"vlan_db_id": vlan.id, "ports": ports,
                                             "removed_ports": removed},
                                    created_by=user.id)
    await log_activity(db, action="vlan.set_ports", entity_type="vlan", entity_id=str(vlan.id),
                       success=True, user_id=user.id, olt_id=vlan.olt_id, job_id=job.id,
                       after={"ports": ports, "removed_ports": removed})
    await db.commit()
    return job.id


async def delete_vlan(db: AsyncSession, vlan_db_id: int, user: User) -> int | None:
    """Global VLAN: hapus baris langsung. VLAN milik OLT: job hapus di device dulu,
    baris dihapus oleh worker setelah OLT menerima command."""
    vlan = await _get_scoped(db, vlan_db_id, user, allow_deleted_olt=True)
    _require_global_write(vlan, user)
    await _ensure_unused(db, vlan)
    olt_deleted = False
    if vlan.olt_id is not None:
        olt = await db.get(Olt, vlan.olt_id)
        olt_deleted = olt is not None and olt.deleted_at is not None
    if vlan.olt_id is None or olt_deleted:
        # Zombie OLT terhapus: tidak ada perangkat untuk menerima job
        # hapus, baris dibersihkan langsung seperti VLAN global.
        # _ensure_unused hanya menghitung ONU aktif; FK dari baris ONU
        # ter-soft-delete menabrak delete keras selamanya. Kosongkan
        # rujukan baris terhapus dalam transaksi yang sama.
        detached = await master_data_repo.detach_deleted_onu_refs(
            db, Onu.vlan_id, vlan.id)
        try:
            await db.delete(vlan)
            await log_activity(db, action="vlan.delete", entity_type="vlan", entity_id=str(vlan_db_id),
                               success=True, user_id=user.id,
                               after=({"detached_deleted_onu_refs": detached}
                                      if detached else None))
            await db.commit()
        except IntegrityError as exc:
            # Guard di atas seharusnya sudah menolak, tapi race tetap mungkin:
            # FK yang menabrak di sini harus jadi 409 yang bisa dibaca operator,
            # bukan 500.
            await db.rollback()
            raise ConflictError(f"VLAN {vlan.vlan_id} masih dipakai, tidak bisa dihapus") from exc
        return None
    ensure_writes_allowed()
    await _require_olt_active(db, vlan.olt_id)
    # is_active TIDAK diubah saat enqueue: baris tetap tampil aktif sampai
    # worker sukses menghapusnya (lalu baris dihapus). Bila worker gagal, baris
    # tetap aktif apa adanya — tidak perlu "mengembalikan" nilai, karena nilai
    # aslinya tidak pernah diubah. Mengeset False saat enqueue adalah klaim
    # palsu yang sama seperti kasus buat VLAN di atas, hanya arah sebaliknya.
    job = await job_service.enqueue(db, "delete_vlan", olt_id=vlan.olt_id,
                                    payload={"vlan_db_id": vlan.id}, created_by=user.id)
    # Jejak permintaan hapus di sisi API (sebelumnya hanya ada jejak worker, jadi
    # permintaan hapus yang job-nya tidak pernah dieksekusi tidak punya jejak audit).
    await log_activity(db, action="vlan.delete_requested", entity_type="vlan",
                       entity_id=str(vlan.id), success=True, user_id=user.id,
                       olt_id=vlan.olt_id, job_id=job.id)
    await db.commit()
    return job.id


async def _preset_owner_id(db: AsyncSession, vlan: Vlan) -> int | None:
    """Owner yang dipakai membatasi cek preset, atau None = tanpa batas (global).

    Preset tidak terikat OLT (hanya owner_id), jadi satu-satunya pemetaan tenant
    yang bisa dibuktikan adalah pemilik OLT pemilik VLAN. Untuk VLAN global
    tidak ada pemilik OLT, sehingga cek preset sengaja TIDAK dibatasi: VLAN
    global berdampak ke semua OLT, jadi preset tenant mana pun yang merujuk
    nomornya menghalangi hapus (konservatif, didokumentasikan — bukan lintas
    tenant yang salah, melainkan penghalang global yang disengaja).
    Batasan yang tersisa: preset milik tenant lain yang berbagi OLT lewat
    olt_access tidak terhitung untuk VLAN OLT, karena preset tidak membawa
    olt_id sehingga tidak bisa dibuktikan preset itu berlaku untuk OLT ini.
    """
    if vlan.olt_id is None:
        return None
    olt = await db.get(Olt, vlan.olt_id)
    owner = getattr(olt, "owner_id", None)
    # Test double lama mengembalikan objek VLAN untuk model apa pun; owner_id
    # yang hilang di sana berarti "tidak diketahui", bukan "tanpa batas" —
    # fallback konservatif ke cek tanpa batas, sama seperti VLAN global.
    return owner


async def _ensure_unused(db: AsyncSession, vlan: Vlan, reason: str = "menghapus") -> None:
    """Tolak bila VLAN masih dirujuk — sebagai FK, angka, maupun JSONB.

    Perhatian kolom (bug lama): `Onu.vlan_id` adalah FK ke `vlans.id` (id baris),
    BUKAN nomor VLAN. Membandingkannya dengan `vlan.vlan_id` (nomor 1-4094) membuat
    guard hampir selalu lolos. Untuk VLAN global (`olt_id` NULL) tidak ada filter
    OLT sama sekali: rujukan dari OLT mana pun menghalangi hapus.
    `reason` hanya mengubah kata kerja di pesan error (hapus vs mengubah tipe).
    """
    if await db.scalar(select(Onu.id).where(
            Onu.vlan_id == vlan.id, Onu.deleted_at.is_(None)).limit(1)) is not None:
        raise ConflictError(
            f"VLAN {vlan.vlan_id} masih dipakai ONU sebagai VLAN primer, tidak bisa {reason}")
    if await db.scalar(select(SpeedProfile.id).where(
            SpeedProfile.vlan_db_id == vlan.id).limit(1)) is not None:
        raise ConflictError(f"VLAN {vlan.vlan_id} masih dipakai speed profile, tidak bisa {reason}")
    # Referensi non-FK (angka VLAN perangkat, bukan id baris): preset, service-port
    # yang terpasang, dan VLAN WAN. Untuk VLAN milik OLT, batasi ke ONU OLT itu;
    # untuk VLAN global, berlaku untuk semua OLT.
    onu_scope = [Onu.deleted_at.is_(None)]
    if vlan.olt_id is not None:
        onu_scope.append(Onu.olt_id == vlan.olt_id)
    preset_stmt = select(OnuPreset.id).where(OnuPreset.vlan == vlan.vlan_id)
    preset_owner = await _preset_owner_id(db, vlan)
    if preset_owner is not None:
        # Hanya preset milik pemilik VLAN yang menghalangi — preset tenant lain
        # tidak boleh memblokir hapus VLAN tenant ini.
        preset_stmt = preset_stmt.where(OnuPreset.owner_id == preset_owner)
    if await db.scalar(preset_stmt.limit(1)) is not None:
        raise ConflictError(
            f"VLAN {vlan.vlan_id} masih dipakai preset ONU (nomor VLAN di preset), "
            f"tidak bisa {reason}")
    if await db.scalar(select(Onu.id).where(
            Onu.service_vlan_ids.contains([vlan.vlan_id]), *onu_scope).limit(1)) is not None:
        raise ConflictError(
            f"VLAN {vlan.vlan_id} masih terpasang di perangkat ONU (service VLAN), "
            f"tidak bisa {reason}")
    if await db.scalar(select(Onu.id).where(
            Onu.wan_vlan == vlan.vlan_id, *onu_scope).limit(1)) is not None:
        raise ConflictError(
            f"VLAN {vlan.vlan_id} masih dipakai sebagai VLAN WAN ONU, tidak bisa {reason}")
    # Profil TR-069 merujuk VLAN manajemen lewat nomor (mgmt_vlan),
    # bukan FK: menghapus baris master atau mengubah tipenya dari
    # management membuat sinkron IP manajemen berhenti mengenali
    # VLAN itu sebagai manajemen, padahal push profil tetap
    # memasangnya di perangkat. Profil bersifat global (tanpa
    # pemilik/OLT), jadi rujukannya menghalangi VLAN global maupun
    # VLAN OLT mana pun, pola sama dengan preset untuk VLAN global.
    if await db.scalar(select(Tr069Profile.id).where(
            Tr069Profile.mgmt_vlan == vlan.vlan_id).limit(1)) is not None:
        raise ConflictError(
            f"VLAN {vlan.vlan_id} masih dipakai profil TR-069 sebagai "
            f"VLAN manajemen, tidak bisa {reason}")
    # Baris VLAN lain bisa menunjuk nomor ini sebagai user_vlan
    # (target translate): menghapus targetnya meninggalkan rujukan
    # menggantung. Target translate berlaku per OLT, jadi untuk
    # VLAN OLT hanya baris OLT yang sama yang menghalangi; VLAN
    # global menjadi target baris mana pun.
    user_vlan_stmt = select(Vlan.id).where(
        Vlan.user_vlan == vlan.vlan_id, Vlan.id != vlan.id)
    if vlan.olt_id is not None:
        user_vlan_stmt = user_vlan_stmt.where(Vlan.olt_id == vlan.olt_id)
    if await db.scalar(user_vlan_stmt.limit(1)) is not None:
        raise ConflictError(
            f"VLAN {vlan.vlan_id} masih menjadi user VLAN baris VLAN "
            f"lain, tidak bisa {reason}")
    # Konfigurasi port eth/wifi terakhir yang ditulis Nexfiber
    # (port_configs) mengikat nomor VLAN per port (vlan_id port
    # access/hybrid dan allowed_vlans trunk/hybrid) di luar
    # service-port yang sudah dicek lewat service_vlan_ids di atas.
    # jsonpath lax: kunci yang tidak ada pada objek lain di pohon
    # menghasilkan himpunan kosong, bukan galat.
    port_ref = func.jsonb_path_exists(
        Onu.port_configs,
        text("'$.** ? (@.vlan_id == $n || @.allowed_vlans[*] == $n)'"),
        func.jsonb_build_object("n", vlan.vlan_id))
    if await db.scalar(select(Onu.id).where(
            port_ref, *onu_scope).limit(1)) is not None:
        raise ConflictError(
            f"VLAN {vlan.vlan_id} masih terikat konfigurasi port ONU "
            f"(port_configs), tidak bisa {reason}")


# --- worker handlers ---------------------------------------------------------

async def _load(db: AsyncSession, job: Job) -> Vlan:
    vlan_id = payload_id(job_payload(job).get("vlan_db_id"), "vlan_db_id")
    vlan = await db.get(Vlan, vlan_id)
    if vlan is None:
        raise NotFoundError(f"VLAN {vlan_id} not found")
    return vlan


def _payload_removed_ports(payload: dict) -> list[str]:
    """Port tercabut dari payload worker: daftar nama uplink sah.

    Payload lama/rusak berbentuk teks akan terurai menjadi karakter
    oleh set comprehension dan mengalir ke driver sebagai nama port
    karangan; validasi bentuknya di worker sebelum driver dipanggil."""
    from app.drivers.zte_c320 import validate_uplink_name

    raw = payload.get("removed_ports")
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValidationAppError("removed_ports harus daftar")
    removed: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            raise ValidationAppError("removed_ports harus daftar nama port")
        removed.append(validate_uplink_name(item))
    return removed


async def _record(db: AsyncSession, job: Job, vlan: Vlan, action: str,
                  result: DriverResult) -> None:
    # Pola sama dengan onu_service._record: log command mentah, commit sebelum raise.
    await log_activity(db, action=action, entity_type="vlan", entity_id=str(vlan.id),
                       success=result.success, user_id=job.created_by, job_id=job.id,
                       olt_id=vlan.olt_id, raw_command=result.raw_command,
                       raw_output=result.raw_output)
    if not result.success:
        # mark_failed tidak menulis job.result, dan worker me-rollback sebelum menandai
        # gagal — jadi jejak CLI harus ikut commit di sini supaya UI tetap bisa
        # menampilkannya saat aksi gagal.
        job.result = {"debug_log": debug_log(result)}
        await db.commit()
        raise result_error(result, "OLT rejected command")


async def push_create(db: AsyncSession, job: Job, driver: OltDriver) -> dict:
    ensure_writes_allowed()
    vlan = await _load(db, job)
    result = await driver.create_vlan(vlan.vlan_id, vlan.description or vlan.name)
    await _record(db, job, vlan, "vlan.push_create", result)
    vlan.is_active = True
    return {"debug_log": debug_log(result)}


async def push_delete(db: AsyncSession, job: Job, driver: OltDriver) -> dict:
    ensure_writes_allowed()
    # Kunci baris VLAN FOR UPDATE sebelum cek pemakaian dan tahan sampai
    # CLI + delete + commit selesai (commit dilakukan worker sesudah
    # handler kembali). Tanpa kunci, penugasan VLAN ke ONU yang bersamaan
    # selama jendela CLI membuat commit hapus menabrak FK SESUDAH VLAN
    # hilang di perangkat: job gagal generik dan DB menampilkan VLAN
    # yang perangkatnya sudah tidak punya. Kunci FOR UPDATE menahan
    # KEY SHARE penugasan FK baru sampai transaksi ini selesai.
    vlan_id = payload_id(job_payload(job).get("vlan_db_id"), "vlan_db_id")
    vlan = await db.scalar(
        select(Vlan).where(Vlan.id == vlan_id).with_for_update())
    if vlan is None:
        raise NotFoundError(f"VLAN {vlan_id} not found")
    # Cek ulang pemakaian di worker: menutup race enqueue->eksekusi (VLAN yang
    # tadinya tidak terpakai bisa dipakai ONU/profile/preset baru selama job
    # mengantre). Bila guard ini menolak, perintah TIDAK dikirim dan job gagal
    # dengan ConflictError — baris tetap ada, perangkat tidak disentuh.
    await _ensure_unused(db, vlan)
    result = await driver.delete_vlan(vlan.vlan_id)
    await _record(db, job, vlan, "vlan.push_delete", result)
    # Cek ulang sesudah CLI (pertahanan berlapis): rujukan yang terlanjur
    # ada harus menggagalkan penghapusan DB secara jujur, bukan menabrak
    # FK sebagai galat generik.
    await _ensure_unused(db, vlan)
    # Rujukan FK dari baris ONU ter-soft-delete tidak menghalangi cek aktif
    # di atas, tetapi menabrak FK saat delete keras. Kosongkan FK baris
    # terhapus itu sesudah CLI sukses dan sebelum delete, dalam transaksi
    # yang sama dengan delete-nya.
    await db.execute(
        update(Onu).where(Onu.vlan_id == vlan.id, Onu.deleted_at.is_not(None))
        .values(vlan_id=None))
    await db.delete(vlan)
    return {"debug_log": debug_log(result)}


async def push_ports(db: AsyncSession, job: Job, driver: OltDriver) -> dict:
    ensure_writes_allowed()
    vlan = await _load(db, job)
    if vlan.is_active is False:
        # Job lama yang antre sebelum gate enqueue ada: VLAN yang belum
        # terpasang tidak boleh menerima perintah switchport.
        raise ConflictError(
            f"VLAN {vlan.vlan_id} belum aktif di OLT; push VLAN dulu sebelum mengatur port")
    # Payload job lama bisa kosong atau belum ternormalisasi (antre
    # sebelum validasi enqueue ada): validasi ulang di worker supaya
    # job kosong gagal permanen, bukan sukses palsu dari driver.
    # Port yang dicabut dihitung dari DB saat eksekusi (keadaan perangkat
    # terakhir yang tercatat), bukan hanya payload: job yang antre lama
    # tidak boleh melewatkan port yang terpasang sesudah enqueue. Payload
    # `removed_ports` tetap dihormati sebagai niat operator. Map port
    # kosong sah hanya bila pencabutan itu ada (cabut semua port).
    old = vlan.uplink_ports or {}
    payload = job_payload(job)
    payload_removed = _payload_removed_ports(payload)
    ports = _normalize_ports(payload.get("ports", {}),
                             allow_empty=bool(old or payload_removed))
    removed = sorted({p for p in old if p not in ports}
                     | {p for p in payload_removed if p not in ports})
    result = await driver.set_vlan_ports(vlan.vlan_id, ports,
                                         removed_ports=tuple(removed))
    await _record(db, job, vlan, "vlan.push_ports", result)
    # BARU ditulis di sini (setelah driver sukses), bukan saat enqueue.
    # Driver sudah mencabut port yang dihilangkan dari perangkat, jadi DB
    # kini persis map baru: tidak ada lagi port hantu yang diklaim masih
    # terpasang padahal operator sudah menghilangkannya.
    vlan.uplink_ports = dict(ports)
    out: dict = {"debug_log": debug_log(result), "ports": len(ports)}
    if removed:
        out["removed_ports"] = removed
    return out
