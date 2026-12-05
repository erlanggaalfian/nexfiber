"""OLT CRUD + OLT-level jobs. Any contact with the OLT goes through the job queue (PRD 4.2),
except the pre-save connection check, which has no saved credentials to hand the worker.
"""

import asyncio
import logging
import math
import time
from dataclasses import asdict
from datetime import UTC, datetime

from pydantic import ValidationError as PydanticValidationError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.like import clean_search_term

logger = logging.getLogger(__name__)

from app.core.changes import effective_changes, same_value
from app.core.config import settings
from app.core.db import cli_read_session, device_key
from app.core.exceptions import (
    AppError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
    NotSupportedError,
    TooManyRequestsError,
    ValidationAppError,
    is_session_refusal,
    is_unique_violation,
)
from app.core.payload_int import job_payload
from app.core.rbac import MANAGERS, SUPERADMIN, owner_scope_id, scope_olt_ids
from app.core.security import decrypt_secret, encrypt_secret
from app.core.signal import (
    SIGNAL_CRITICAL_DEFAULT_DBM,
    SIGNAL_WARN_DEFAULT_DBM,
    olt_reject_below_dbm,
    olt_signal_critical_dbm,
    olt_signal_warn_dbm,
)
from app.drivers.errors import redact_secrets, result_error
from app.drivers.factory import build_driver
from app.drivers.transport.snmp import SnmpTransport
from app.drivers.types import debug_log
from app.drivers.zte_c320 import (
    OID_BOARD_NAME,
    build_port_config_commands,
    normalize_uplink_name,
    parse_uplink_config,
)
from app.models.job import Job
from app.models.olt import Olt
from app.models.user import User
from app.repositories import job_repo, olt_repo, user_repo
from app.repositories.activity_log_repo import log_activity
from app.schemas.olt import (
    InterfaceOut,
    OltCardOut,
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
    PonPortOut,
    PonPortUpdate,
    PonZoneChange,
    PortConfigRequest,
    SnmpCommunityProbeRequest,
    SnmpCommunityProbeResult,
)
from app.schemas.olt_settings import (
    AdvancedSettingsOut,
    AdvancedSettingsUpdate,
    OltSettingsOut,
    OltSettingsUpdate,
)
from app.services import job_service, olt_onboarding
from app.services.onu_service import ensure_writes_allowed

SECRET_FIELDS = {
    "cli_password": "cli_password_enc",
    "cli_enable_password": "cli_enable_password_enc",
    "snmp_community": "snmp_community_enc",
    "snmp_community_rw": "snmp_community_rw_enc",
}

# sysDescr (NEXFIBER-SNMP-OID.md, verified on every vendor): cheapest proof SNMP answers.
OID_SYS_DESCR = "1.3.6.1.2.1.1.1"

async def get_olt(db: AsyncSession, olt_id: int, user: User) -> Olt:
    olt = await olt_repo.get_active(db, olt_id, scope_olt_ids(user))
    if olt is None:
        raise NotFoundError(f"OLT {olt_id} not found")
    return olt

async def get_olt_for_action(db: AsyncSession, olt_id: int, user: User) -> Olt:
    """get_olt + gate is_active, KHUSUS endpoint aksi manual (antre job, sync ulang,
    set_port_config). Detail/list sengaja tetap pakai get_olt: OLT nonaktif tetap
    harus bisa dilihat dan diaktifkan kembali, bukan 404/409 di halaman detailnya."""
    olt = await get_olt(db, olt_id, user)
    if getattr(olt, "is_active", True) is False:
        raise ConflictError(f"OLT {olt_id} nonaktif; aktifkan dulu sebelum antre job")
    return olt

async def list_olts(db: AsyncSession, user: User) -> list[Olt]:
    return await olt_repo.list_active(db, scope_olt_ids(user))

async def quick_search(db: AsyncSession, user: User, q: str) -> list[OltQuickSearchOut]:
    # Kata kosong sesudah pangkas spasi bukan pencarian: q=" "
    # lolos min_length router tetapi sebelumnya mencocokkan nama
    # ber-spasi saja. Pencarian cepat tanpa kata = tanpa hasil,
    # bukan daftar semua OLT.
    cleaned = clean_search_term(q)
    if cleaned is None:
        return []
    rows = await olt_repo.quick_search(db, scope_olt_ids(user), cleaned)
    return [OltQuickSearchOut(id=r[0], name=r[1], host=r[2], model=r[3],
                              status=r[4]) for r in rows]


async def list_rows(db: AsyncSession, user: User, search: str | None = None,
                    onu_counts: dict[int, tuple[int, int, int]] | None = None) -> list[OltRow]:
    # onu_counts hanya diteruskan bila terisi (jalur Dashboard):
    # bentuk panggilan lama utuh untuk pemanggil lain.
    if onu_counts is None:
        rows = await olt_repo.list_rows(db, scope_olt_ids(user),
                                       clean_search_term(search))
    else:
        rows = await olt_repo.list_rows(db, scope_olt_ids(user),
                                       clean_search_term(search),
                                       onu_counts=onu_counts)
    # access_user_ids adalah data pengelolaan akses (siapa saja yang
    # diberi akses ke OLT ini): hanya Superadmin dan pemilik OLT yang
    # melihatnya. Admin penerima akses bersama tidak perlu enumerasi
    # penerima lain, dan role User menerima daftar kosong.
    visible_ids = [olt.id for olt, *_ in rows
                   if user.role == SUPERADMIN or olt.owner_id == user.id]
    access = await olt_repo.access_map(db, visible_ids) if visible_ids else {}
    return [
        OltRow(**OltOut.model_validate(olt).model_dump(), owner_name=owner_name,
               access_user_ids=access.get(olt.id, []),
               onu_count=onu_count, onu_online=onu_online, onu_los=onu_los,
               cpu_pct=olt.cpu_pct, ram_pct=olt.ram_pct, temperature_c=olt.temperature_c)
        for olt, owner_name, onu_count, onu_online, onu_los in rows
    ]

async def _manager(db: AsyncSession, user_id: int) -> User:
    """Hanya Admin/Superadmin aktif boleh memiliki atau diberi akses ke OLT (PRD 3.7).

    "Aktif" di sini dicek dua lapis: tidak soft-delete DAN is_active — sebelumnya
    hanya deleted_at yang dicek, sehingga user yang dinonaktifkan masih bisa
    dijadikan pemilik/penerima akses.
    """
    # Kunci baris penerima sebelum menilai aktifnya: deaktivasi user
    # mengunci baris yang sama dan menghitung ulang OLT sesudah kunci,
    # jadi transfer ke Admin yang sedang dinonaktifkan tidak bisa
    # commit bersamaan meninggalkan Admin nonaktif pemilik OLT.
    manager = await user_repo.lock_user(db, user_id)
    if manager is None or manager.deleted_at is not None \
            or manager.is_active is not True or manager.role not in MANAGERS:
        raise ValidationAppError("Pemilik/penerima akses OLT harus Admin atau Superadmin aktif")
    return manager

async def _owner_id(db: AsyncSession, owner_id: int | None, user: User) -> int:
    """Superadmin picks the owner; anyone else owns what it touches (PRD 3.7).

    Perubahan perilaku yang disengaja (sebelumnya diam-diam ditulis ulang):
    non-Superadmin yang MENGIRIM owner_id kini DITOLAK, bukan ditulis ulang
    menjadi user.id — penulisan ulang diam-diam menyembunyikan percobaan
    merebut/mengubah kepemilikan dan membuat API berbohong tentang apa yang
    disimpan. Bila owner_id tidak dikirim (None), pemiliknya tetap pemanggil.
    """
    if owner_id is None:
        # Pemilik = pemanggil: kunci barisnya juga, supaya deaktivasi
        # pemanggil yang berjalan bersamaan tidak lolos cek jumlah OLT
        # sebelum OLT baru ini commit.
        return (await _manager(db, user.id)).id
    if user.role != SUPERADMIN:
        raise ForbiddenError("Hanya Superadmin bisa menentukan owner_id OLT")
    return (await _manager(db, owner_id)).id

def _secret_changed(olt: Olt, field: str, plaintext: str) -> bool:
    """Rahasia PATCH sama dengan tersimpan = bukan perubahan: membandingkan
    ciphertext tidak bisa (enkripsi ber-nonce), jadi bandingkan plaintext
    hasil dekripsi. Tanpa ini form edit yang mengisi ulang kredensial
    yang sama memulai rantai sinkron dan membatalkan job pending."""
    stored = getattr(olt, SECRET_FIELDS[field])
    if stored is None:
        return True
    try:
        return decrypt_secret(stored) != plaintext
    except Exception:
        # Ciphertext korup tidak bisa dibandingkan dan tidak boleh
        # menghalangi operator menyimpan ulang kredensial untuk
        # memperbaikinya: anggap berubah supaya nilai baru menimpa.
        return True


async def _access_wanted(db: AsyncSession, owner_id: int, user_ids: list[int],
                         user: User) -> list[int]:
    """Validasi daftar akses bersama: Superadmin saja, penerima manager
    aktif, pemilik utama tidak perlu baris sendiri."""
    if user.role != SUPERADMIN:
        raise ForbiddenError("Hanya Superadmin bisa mengatur akses bersama OLT")
    wanted = [uid for uid in dict.fromkeys(user_ids) if uid != owner_id]
    # Kunci penerima dalam urutan id menaik (urutan global jalur user)
    # supaya dua pengaturan akses bersamaan tidak deadlock.
    for uid in sorted(wanted):
        await _manager(db, uid)
    return wanted


async def _set_access(db: AsyncSession, olt: Olt, user_ids: list[int], user: User) -> list[int]:
    """Daftar akses tambahan dikirim utuh. Pemilik utama tidak perlu baris sendiri.

    Hanya Superadmin yang boleh membagi OLT, sealasan dengan pindah pemilik (PRD 3.7
    aturan “Pindah pemilik OLT: Superadmin”); Admin tidak bisa memperluas akses sendiri.
    """
    wanted = await _access_wanted(db, olt.owner_id, user_ids, user)
    await olt_repo.set_access(db, olt.id, wanted)
    return wanted

async def set_user_access(db: AsyncSession, user_id: int, olt_ids: list[int],
                          actor: User) -> list[int]:
    """Arah balik `_set_access`: satu user, daftar OLT yang dikelolanya (User Management).

    Aturan persis sama — hanya Superadmin boleh mengatur akses OLT, penerima harus
    Admin/Superadmin aktif, dan OLT yang sudah dimiliki sendiri tidak perlu baris akses.
    """
    if actor.role != SUPERADMIN:
        raise ForbiddenError("Hanya Superadmin bisa mengatur akses bersama OLT")
    target = await _manager(db, user_id)
    wanted = []
    for olt_id in dict.fromkeys(olt_ids):
        olt = await olt_repo.get_active(db, olt_id, None)
        if olt is None:
            raise NotFoundError(f"OLT {olt_id} not found")
        if olt.owner_id != target.id:
            wanted.append(olt.id)
    if set(wanted) == set(await olt_repo.access_olt_ids(db, target.id)):
        # Aktor disegarkan sesudah rollback (putaran 21, pola putaran
        # 19): rollback mengedaluarsakan semua objek sesi, dan
        # pemanggil yang membaca aktor sesudahnya memicu lazy-load
        # sinkron yang gagal di sesi async.
        await db.rollback()
        await _refresh_actor(db, actor)
        return wanted
    await olt_repo.set_user_access(db, target.id, wanted)
    await log_activity(db, action="olt.set_user_access", entity_type="user",
                       entity_id=str(target.id), success=True, user_id=actor.id,
                       after={"olt_ids": wanted})
    await db.commit()
    return wanted

def _apply(olt: Olt, values: dict) -> None:
    for field, value in values.items():
        if field in SECRET_FIELDS:
            setattr(olt, SECRET_FIELDS[field], encrypt_secret(value) if value else None)
        elif field == "host":
            olt.host = str(value)
        else:
            setattr(olt, field, value)

async def _refresh_actor(db: AsyncSession, user: User) -> None:
    """Segarkan aktor sesudah rollback jalur no-op (putaran 21).

    Rollback mengedaluarsakan objek yang persisten di sesi ini,
    termasuk aktor yang dibaca cek scope panggilan berikutnya.
    Aktor lepas dari sesi lain (mis. objek seed tes) tidak ikut
    kedaluwarsa dan refresh() padanya justru meledak
    InvalidRequestError, jadi hanya aktor persisten sesi ini yang
    disegarkan."""
    from sqlalchemy import inspect as sa_inspect

    state = sa_inspect(user)
    if state.persistent and state.session is db.sync_session:
        await db.refresh(user)


async def _flush(db: AsyncSession) -> None:
    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        if is_unique_violation(exc):
            raise ConflictError("An OLT with this host and CLI port already exists") from exc
        raise

async def _commit(db: AsyncSession, olt: Olt) -> Olt:
    try:
        await db.commit()
    except IntegrityError as exc:
        # Balapan duplikat host/port yang lolos _flush (dua request
        # bersamaan) baru meledak di commit; tanpa ini hasilnya 500,
        # bukan 409 seperti jalur flush. SQLSTATE lain tetap galat server.
        await db.rollback()
        if is_unique_violation(exc):
            raise ConflictError("An OLT with this host and CLI port already exists") from exc
        raise
    await db.refresh(olt)
    return olt

async def create_olt(db: AsyncSession, body: OltCreate, user: User) -> Olt:
    # Vendor/model tanpa driver (mis. cdata, Phase 2) ditolak 501 di sini,
    # bukan diterima lalu rantai onboarding dan job berkala-nya gagal 501
    # selamanya: OLT seperti itu tidak bisa dipakai sama sekali, dan
    # kegagalan berulangnya hanya mengotori antrean + log. Registry adalah
    # satu sumber kebenaran kombinasi yang didukung (DRY).
    from app.drivers.registry import canonical_model, get_driver_class

    # Model disimpan kanonis ("ZXA10 C300" -> "C300") supaya label,
    # registry, dan driver selalu menyebut bentuk yang sama.
    body.model = canonical_model(body.vendor, body.model)
    get_driver_class(body.vendor, body.model)
    olt = Olt(owner_id=await _owner_id(db, body.owner_id, user))
    _apply(olt, body.model_dump(exclude={"owner_id", "access_user_ids"}))
    # Jumlah port PON hasil scan aplikasi, bukan isian: mulai 0,
    # rantai onboarding memindai port dan menulis hitungannya.
    olt.pon_port_count = 0
    db.add(olt)
    await _flush(db)
    if body.access_user_ids:
        await _set_access(db, olt, body.access_user_ids, user)
    await _flush(db)
    await log_activity(db, action="olt.create", entity_type="olt", entity_id=str(olt.id),
                       success=True, user_id=user.id, olt_id=olt.id)
    # Tanpa klik apa pun: rantai sinkron penuh diantre sendiri (olt_onboarding.STAGES).
    await olt_onboarding.start_chain(db, olt.id, trigger="create", created_by=user.id)
    return await _commit(db, olt)

async def _transfer_masters(db: AsyncSession, olt_id: int, old_owner: int,
                            new_owner: int) -> dict:
    """Pindahkan master per-pemilik (zona, preset) mengikuti transfer OLT.

    Zona dan preset dimiliki Admin, sedangkan ONU menautkannya. Tanpa
    pemindahan ini, pemilik baru tidak melihat zona/preset yang dipakai
    ONU OLT-nya (dropdown kosong, sinkron membuat duplikat nama di bawah
    pemilik baru sementara tautan lama tetap ke master pemilik lama).
    Master yang hanya dipakai OLT ini berpindah pemilik; master yang
    masih dipakai OLT lain digandakan di bawah pemilik baru dan hanya
    tautan OLT ini yang dialihkan. Nama yang sudah ada di pemilik baru
    dipakai ulang, tidak digandakan.
    """
    from sqlalchemy import func, or_, select, update

    from app.models.onu import Onu
    from app.models.onu_preset import OnuPreset
    from app.models.splitter import Splitter
    from app.models.zone import Zone

    if old_owner == new_owner:
        return {}
    onu_zone_ids = set((await db.execute(select(Onu.zone_id).where(
        Onu.olt_id == olt_id, Onu.deleted_at.is_(None),
        Onu.zone_id.is_not(None)))).scalars())
    preset_ids = set((await db.execute(select(Onu.preset_id).where(
        Onu.olt_id == olt_id, Onu.deleted_at.is_(None),
        Onu.preset_id.is_not(None)))).scalars())
    presets = {p.id: p for p in (await db.execute(
        select(OnuPreset).where(OnuPreset.id.in_(preset_ids)))).scalars()} \
        if preset_ids else {}
    splitter_ids = set((await db.execute(select(Onu.splitter_id).where(
        Onu.olt_id == olt_id, Onu.deleted_at.is_(None),
        Onu.splitter_id.is_not(None)))).scalars())
    zone_ids = set(onu_zone_ids)
    zone_ids |= {p.zone_id for p in presets.values() if p.zone_id}
    zone_ids |= set((await db.execute(select(Splitter.zone_id).where(
        or_(Splitter.olt_id == olt_id, Splitter.id.in_(splitter_ids or {0})),
        Splitter.zone_id.is_not(None)))).scalars())

    async def _preset_shared(pid: int) -> bool:
        return await db.scalar(select(Onu.id).where(
            Onu.preset_id == pid, Onu.olt_id != olt_id,
            Onu.deleted_at.is_(None)).limit(1)) is not None

    moving_presets = {pid for pid, p in presets.items()
                      if p.owner_id == old_owner and not await _preset_shared(pid)}

    zone_remap: dict[int, int] = {}
    zones_moved = zones_cloned = 0
    for zone in (await db.execute(
            select(Zone).where(Zone.id.in_(zone_ids or {0})))).scalars():
        if zone.owner_id == new_owner:
            zone_remap[zone.id] = zone.id
            continue
        existing = (await db.execute(select(Zone).where(
            Zone.owner_id == new_owner,
            func.lower(Zone.name) == zone.name.lower()))).scalars().first()
        if existing is not None:
            zone_remap[zone.id] = existing.id
            continue
        shared = await db.scalar(select(Onu.id).where(
            Onu.zone_id == zone.id, Onu.olt_id != olt_id,
            Onu.deleted_at.is_(None)).limit(1)) is not None
        if not shared:
            shared = await db.scalar(select(Splitter.id).where(
                Splitter.zone_id == zone.id,
                or_(Splitter.olt_id.is_(None), Splitter.olt_id != olt_id),
                Splitter.id.notin_(splitter_ids or {0})).limit(1)) is not None
        if not shared:
            shared = await db.scalar(select(OnuPreset.id).where(
                OnuPreset.zone_id == zone.id,
                OnuPreset.id.notin_(moving_presets or {0})).limit(1)) is not None
        if not shared and zone.owner_id == old_owner:
            zone.owner_id = new_owner
            zone_remap[zone.id] = zone.id
            zones_moved += 1
        else:
            clone = Zone(owner_id=new_owner, name=zone.name,
                         external_id=zone.external_id,
                         latitude=zone.latitude, longitude=zone.longitude)
            db.add(clone)
            await db.flush()
            zone_remap[zone.id] = clone.id
            zones_cloned += 1
    for old_id, new_id in zone_remap.items():
        if old_id == new_id:
            continue
        await db.execute(update(Onu).where(
            Onu.olt_id == olt_id, Onu.zone_id == old_id).values(zone_id=new_id))
        await db.execute(update(Splitter).where(
            or_(Splitter.olt_id == olt_id, Splitter.id.in_(splitter_ids or {0})),
            Splitter.zone_id == old_id).values(zone_id=new_id))

    presets_moved = presets_cloned = 0
    for preset in presets.values():
        if preset.owner_id == new_owner:
            continue
        existing = (await db.execute(select(OnuPreset).where(
            OnuPreset.owner_id == new_owner,
            func.lower(OnuPreset.name) == preset.name.lower()))).scalars().first()
        if existing is not None:
            await db.execute(update(Onu).where(
                Onu.olt_id == olt_id, Onu.preset_id == preset.id
            ).values(preset_id=existing.id))
            continue
        splitter_id = preset.splitter_id
        if splitter_id is not None:
            sp = await db.get(Splitter, splitter_id)
            if sp is None or (sp.olt_id is not None and sp.olt_id != olt_id):
                splitter_id = None
        new_zone = zone_remap.get(preset.zone_id, preset.zone_id) \
            if preset.zone_id else None
        if preset.id in moving_presets:
            preset.owner_id = new_owner
            preset.zone_id = new_zone
            preset.splitter_id = splitter_id
            presets_moved += 1
        else:
            clone = OnuPreset(
                owner_id=new_owner, name=preset.name,
                onu_type_id=preset.onu_type_id, vlan=preset.vlan,
                download_profile=preset.download_profile,
                upload_profile=preset.upload_profile,
                onu_mode=preset.onu_mode, wan_mode=preset.wan_mode,
                zone_id=new_zone, splitter_id=splitter_id)
            db.add(clone)
            await db.flush()
            await db.execute(update(Onu).where(
                Onu.olt_id == olt_id, Onu.preset_id == preset.id
            ).values(preset_id=clone.id))
            presets_cloned += 1
    await db.flush()
    return {"zones_moved": zones_moved, "zones_cloned": zones_cloned,
            "presets_moved": presets_moved, "presets_cloned": presets_cloned}


async def update_olt(db: AsyncSession, olt_id: int, body: OltUpdate, user: User) -> Olt:
    olt = await get_olt(db, olt_id, user)
    # Kunci baris OLT sebelum hitung job running + cancel pending
    # (K2): enqueue dan recheck worker memegang kunci yang sama,
    # jadi tidak ada job yang lolos di antara hitung dan batal.
    await olt_repo.lock_olt(db, olt_id)
    was_active = olt.is_active
    old_owner = olt.owner_id
    values = body.model_dump(exclude_unset=True)
    if "owner_id" in values:
        if values["owner_id"] is None:
            # PATCH owner_id null = tidak mengubah pemilik. _owner_id
            # memetakan None ke pemanggil (semantik create); memakai itu di
            # sini membuat Admin berakses-bersama merebut kepemilikan OLT
            # Admin lain hanya dengan mengirim {"owner_id": null}.
            del values["owner_id"]
        else:
            values["owner_id"] = await _owner_id(db, values["owner_id"], user)
    # Nonaktifkan mengikuti gerbang delete_olt (putaran 59): job
    # pengubah perangkat yang running mengunci, job baca dibatalkan
    # sesudah is_active jatuh (fase tulisnya berhenti di kunci fase
    # OLT). Menghitung semua job running membuat OLT aktif praktis
    # tidak bisa dinonaktifkan karena sinkron berkala selalu
    # menyisakan job running, persis kasus hapus TGR.
    deactivate_running: list = []
    if was_active and values.get("is_active") is False:
        running = await job_repo.running_jobs_for_olt(db, olt_id)
        write_running = [j for j in running
                         if j.job_type in job_repo.DEVICE_WRITE_JOB_TYPES]
        if write_running:
            names = ", ".join(f"{j.job_type} #{j.id}" for j in write_running)
            raise ConflictError(
                f"OLT sedang menjalankan job tulis ke perangkat ({names}); "
                "tunggu job itu selesai lalu nonaktifkan lagi")
        deactivate_running = running
    if values.get("max_onu_per_port") is not None:
        await _check_pon_capacity_floor(
            db, olt, new_default=values["max_onu_per_port"])
    # Jumlah port PON hasil scan aplikasi: nilai dari klien lama
    # diabaikan, bukan ditolak, dan tidak pernah menimpa hitungan
    # hasil pindaian.
    values.pop("pon_port_count", None)
    if "model" in values or "vendor" in values:
        from app.drivers.registry import canonical_model, get_driver_class

        # Pasangan vendor/model efektif divalidasi seperti create
        # (kanonisasi + driver terdaftar) SEBELUM _apply: pasangan
        # tanpa driver dijawab 501 dan tidak ada field lain PATCH
        # ini yang ikut tertulis.
        eff_vendor = values.get("vendor", olt.vendor)
        eff_model = canonical_model(
            eff_vendor, values.get("model", olt.model))
        get_driver_class(eff_vendor, eff_model)
        if "model" in values:
            values["model"] = eff_model
    access = values.pop("access_user_ids", None)
    # OltOut kini memasker cli_username (S6): form edit lama yang mengisi
    # ulang nilai masker itu tidak boleh menimpanya menjadi username asli.
    if values.get("cli_username") == "********":
        del values["cli_username"]
    # Empty secret = field left blank in the form = keep the stored credential (PRD 3.4.8).
    values = {k: v for k, v in values.items() if not (k in SECRET_FIELDS and not v)}
    # Perubahan efektif dihitung dari NILAI, bukan kunci yang dikirim:
    # form edit mengisi ulang host dan kredensial yang sama persis, dan
    # sebelumnya itu tetap memulai rantai sinkron, membatalkan job
    # pending, dan menulis log "olt.update" tanpa perubahan nyata.
    changed = effective_changes(
        olt, {k: v for k, v in values.items() if k not in SECRET_FIELDS})
    for field in SECRET_FIELDS:
        if field in values and _secret_changed(olt, field, values[field]):
            changed[field] = values[field]
    wanted_access: list[int] | None = None
    access_changed = False
    if access is not None:
        wanted_access = await _access_wanted(
            db, values.get("owner_id", olt.owner_id), access, user)
        access_changed = set(wanted_access) != set(
            await olt_repo.access_user_ids(db, olt.id))
    if not changed and not access_changed:
        # Pengguna ikut disegarkan (putaran 21): rollback
        # mengedaluarsakan aktor juga, dan panggilan service
        # berikutnya dengan sesi+aktor yang sama membaca user.role
        # di cek scope (kegagalan tes s6 masked-username).
        await db.rollback()
        await _refresh_actor(db, user)
        await db.refresh(olt)
        return olt
    _apply(olt, changed)
    if "model" in changed or "vendor" in changed:
        # Driver berganti: rekonsiliasi inventaris berikutnya
        # wajib penuh dengan hook model yang benar, bukan ringan
        # menunggu cap sejam dari driver lama.
        olt.last_full_inventory_at = None
    await _flush(db)
    transferred: dict = {}
    if olt.owner_id != old_owner:
        transferred = await _transfer_masters(db, olt.id, old_owner, olt.owner_id)
        await _flush(db)
    if access_changed and wanted_access is not None:
        await olt_repo.set_access(db, olt.id, wanted_access)
        await _flush(db)
    # Nonaktifkan = hentikan pekerjaan yang masih antre untuk OLT ini dan rantai
    # onboardingnya, supaya job lama tidak berjalan di OLT yang sudah dimatikan.
    cancelled_running = 0
    if was_active and not olt.is_active:
        cancelled_running = await job_repo.cancel_running_for_olt(
            db, olt.id, [j.id for j in deactivate_running],
            reason="Dibatalkan: OLT dinonaktifkan")
        await job_repo.cancel_pending_for_olt(db, olt.id)
        await olt_onboarding.cancel_chain(db, olt.id, reason="olt_deactivated")
    after = OltUpdate(**changed).model_dump(
        exclude_unset=True, exclude=set(SECRET_FIELDS), mode="json")
    if cancelled_running:
        after["running_read_jobs_cancelled"] = cancelled_running
    if access_changed:
        after["access_user_ids"] = wanted_access
    if transferred:
        after["masters_transferred"] = transferred
    await log_activity(db, action="olt.update", entity_type="olt", entity_id=str(olt.id),
                       success=True, user_id=user.id, olt_id=olt.id, after=after)
    # Alamat/port/kredensial berubah, atau OLT dinyalakan kembali = data lama tidak bisa
    # dipercaya; sinkron ulang sendiri dengan rantai yang sama.
    reconnected = bool(olt_onboarding.RECONNECT_FIELDS & changed.keys())
    if olt.is_active and (reconnected or not was_active):
        await olt_onboarding.start_chain(
            db, olt.id, trigger="reconnect" if reconnected else "reactivate",
            created_by=user.id)
    return await _commit(db, olt)

async def delete_olt(db: AsyncSession, olt_id: int, user: User, confirm_name: str | None) -> None:
    """Blocked while ONUs exist unless the OLT name is typed back (PRD 3.4.8)."""
    olt = await get_olt(db, olt_id, user)
    await olt_repo.lock_olt(db, olt_id)
    # Job tulis yang sedang running tidak bisa dibatalkan di tengah
    # perintah CLI: menghapus OLT selagi job itu berjalan membuat
    # perintah tulis tetap terkirim ke perangkat yang operator kira
    # sudah berhenti disentuh. Job baca (sinkron, backup, cek) aman
    # dibatalkan: penanda akhir worker bersyarat token klaim, jadi
    # handler yang selesai sesudah pembatalan tidak menimpa status
    # dan tulisannya yang belum commit di-rollback. Tanpa pembedaan
    # ini OLT aktif praktis tidak pernah bisa dihapus karena sinkron
    # berkala selalu menyisakan job running (kasus TGR 2026-12-05).
    running = await job_repo.running_jobs_for_olt(db, olt_id)
    # Gerbangnya job pengubah perangkat lewat jalur mana pun (CLI
    # dan ACS): pembatalan DB tidak menghentikan handler ACS yang
    # sedang mengubah perangkat (putaran 59).
    write_running = [j for j in running
                     if j.job_type in job_repo.DEVICE_WRITE_JOB_TYPES]
    if write_running:
        names = ", ".join(f"{j.job_type} #{j.id}" for j in write_running)
        raise ConflictError(
            f"OLT sedang menjalankan job tulis ke perangkat ({names}); "
            "tunggu job itu selesai lalu hapus lagi")
    onu_count = await olt_repo.count_onus(db, olt_id)
    if onu_count and confirm_name != olt.name:
        raise ConflictError(f"OLT masih punya {onu_count} ONU; ketik nama OLT untuk konfirmasi")
    now = datetime.now(UTC)
    olt.deleted_at = now
    olt.is_active = False
    # Hapus = hentikan juga job pending + rantai onboarding OLT ini;
    # job baca yang running dibatalkan di sini, job tulis sudah
    # ditolak di atas.
    cancelled_running = await job_repo.cancel_running_for_olt(
        db, olt.id, [j.id for j in running])
    await job_repo.cancel_pending_for_olt(db, olt.id)
    await olt_onboarding.cancel_chain(db, olt.id, reason="olt_deleted")
    deleted = await olt_repo.soft_delete_onus(db, olt_id, now)
    await log_activity(db, action="olt.delete", entity_type="olt", entity_id=str(olt.id),
                       success=True, user_id=user.id, olt_id=olt.id,
                       after={"onus_soft_deleted": deleted,
                              "running_read_jobs_cancelled": cancelled_running})
    await db.commit()

async def test_connection(db: AsyncSession, body: OltTestRequest, user: User) -> OltTestResult:
    """SNMP sysDescr get against the values in the form; no row needed, nothing written.

    Batasan yang didokumentasikan, bukan disembunyikan: form pra-simpan ini TIDAK
    membawa kredensial CLI (hanya host + SNMP), jadi uji CLI penuh tidak mungkin di
    endpoint ini tanpa menambah field form + halaman (di luar kepemilikan Area 2).
    Yang diperbaiki: walk KOSONG tidak lagi dilaporkan sukses — sysDescr kosong
    berarti SNMP tidak benar-benar menjawab, bukan "SNMP menjawab". Sukses juga
    menuntut walk nama papan ZTE menjawab: sysDescr (MIB-2) saja membuktikan
    community sah, tetapi view sempit MIB-2-saja membuat OLT tersimpan lalu
    semua walk ZTE aplikasi kosong. Uji ini baca saja, tanpa penulisan ke
    perangkat, standar yang sama dengan verifikasi community probe.
    """
    snmp = SnmpTransport(str(body.host), body.snmp_community, body.snmp_port, body.snmp_version)
    try:
        rows = await snmp.bulkwalk(OID_SYS_DESCR)
    except AppError as exc:
        message = exc.message
    except Exception as exc:  # pysnmp surfaces socket/engine errors as plain exceptions
        # Galat tak terduga hanya menyebut nama tipenya: str(exc)
        # mentah bisa memuat detail internal dan pesan ini tampil
        # ke operator serta tersimpan di log aktivitas.
        message = f"SNMP gagal: {type(exc).__name__}"
    else:
        if not rows:
            message = "SNMP tidak mengembalikan sysDescr (walk kosong)"
        else:
            descr = str(rows[0][1]) if rows else ""
            try:
                board_rows = await snmp.bulkwalk(OID_BOARD_NAME)
            except AppError as exc:
                message = ("SNMP menjawab sysDescr tetapi subtree ZTE "
                           f"gagal diperiksa: {exc.message}")
            except Exception as exc:
                message = ("SNMP menjawab sysDescr tetapi subtree ZTE "
                           f"gagal diperiksa: {type(exc).__name__}")
            else:
                if not board_rows:
                    message = ("SNMP menjawab sysDescr tetapi subtree ZTE "
                               "kosong; periksa view community")
                else:
                    # Host ikut dicatat: log uji pra-simpan tanpa host tidak
                    # bisa ditelusur perangkat mana yang diuji (putaran 58).
                    await log_activity(db, action="olt.test_connection", entity_type="olt", success=True,
                                       user_id=user.id,
                                       raw_command=f"snmpget {OID_SYS_DESCR} @{body.host}",
                                       raw_output=descr[:500])
                    await db.commit()
                    return OltTestResult(success=True, message=descr[:200] or "SNMP menjawab")
    await log_activity(db, action="olt.test_connection", entity_type="olt", success=False,
                       user_id=user.id, raw_command=f"snmpget {OID_SYS_DESCR} @{body.host}",
                       raw_output=message[:500])
    await db.commit()
    return OltTestResult(success=False, message=message[:200])

# Probe community membuka sesi CLI ke host yang dipilih pemanggil
# (perangkat belum tersimpan, jadi tidak ada scope OLT yang bisa
# dicek). Dua penjaga supaya endpoint ini tidak menjadi penguat
# tebakan kata sandi CLI dan tidak menghantam batas sesi perangkat
# (pola cooldown refresh-ip, putaran 58):
# - kunci per endpoint (host+port+protokol): sesi CLI ke perangkat
#   yang sama diserialkan antar pemanggil proses API ini;
# - cooldown kegagalan per (pengguna, endpoint): percobaan gagal
#   berikutnya dalam 30 detik dijawab 429 + Retry-After tanpa
#   membuka sesi baru. Keberhasilan membersihkan cooldown.
# Keadaan di memori proses API; restart mengosongkannya.
PROBE_FAILURE_COOLDOWN_S = 30.0
_probe_locks: dict[tuple[str, int, str], asyncio.Lock] = {}
_probe_failure_at: dict[tuple[int, str, int, str], float] = {}


def _probe_lock(host: str, cli_port: int, cli_protocol: str) -> asyncio.Lock:
    key = (host, cli_port, cli_protocol)
    lock = _probe_locks.get(key)
    if lock is None:
        lock = _probe_locks[key] = asyncio.Lock()
    return lock


async def probe_snmp_community(
        db: AsyncSession, body: SnmpCommunityProbeRequest,
        user: User) -> SnmpCommunityProbeResult:
    """Baca community SNMP dari konfigurasi perangkat lewat CLI.

    Community adalah kredensial perangkat: hasil hanya dikembalikan
    ke operator yang baru saja membuktikan akses CLI ke perangkat
    itu, tidak pernah ditulis ke log aktivitas (log hanya mencatat
    berhasil atau gagal beserta sebabnya dan host yang diuji).
    """
    host = str(body.host)
    async with _probe_lock(host, body.cli_port, body.cli_protocol):
        return await _probe_snmp_community_locked(db, body, user, host)


async def _probe_snmp_community_locked(
        db: AsyncSession, body: SnmpCommunityProbeRequest,
        user: User, host: str) -> SnmpCommunityProbeResult:
    """Satu probe community (di dalam kunci per endpoint pemanggil)."""

    fail_key = (user.id, host, body.cli_port, body.cli_protocol)
    last_failure = _probe_failure_at.get(fail_key)
    if last_failure is not None:
        remaining = PROBE_FAILURE_COOLDOWN_S - (time.monotonic() - last_failure)
        if remaining > 0:
            retry_after = max(1, math.ceil(remaining))
            raise TooManyRequestsError(
                f"Deteksi community ke {host} baru saja gagal; "
                f"coba lagi dalam {retry_after} detik",
                headers={"Retry-After": str(retry_after)})

    def _mark_failure() -> None:
        now = time.monotonic()
        _probe_failure_at[fail_key] = now
        # Entri kedaluwarsa hanya dibuang saat kuncinya berhasil
        # (pop di jalur sukses): probe gagal ke banyak endpoint
        # berbeda menumpuk entri mati selamanya di proses API.
        # Sapu entri yang sudah lewat cooldown begitu peta
        # membesar; entri segar tidak pernah ikut terbuang.
        if len(_probe_failure_at) > 256:
            expired = [k for k, ts in _probe_failure_at.items()
                       if now - ts >= PROBE_FAILURE_COOLDOWN_S]
            for k in expired:
                del _probe_failure_at[k]

    from app.drivers.registry import canonical_model, get_driver_class

    try:
        driver_cls = get_driver_class(body.vendor, body.model)
    except NotSupportedError as exc:
        await log_activity(
            db, action="olt.probe_snmp_community", entity_type="olt",
            success=False, user_id=user.id,
            raw_output=f"Driver belum didukung untuk probe ke {host}: "
                       f"{redact_secrets(exc.message)}"[:500])
        await db.commit()
        raise
    driver = driver_cls(
        host=host,
        cli_username=body.cli_username,
        cli_password=body.cli_password,
        cli_protocol=body.cli_protocol,
        cli_port=body.cli_port,
        # Community belum diketahui: itulah yang sedang dicari.
        # Transport SNMP tidak dipakai jalur CLI ini.
        snmp_community="public",
        snmp_port=161,
        snmp_version="2c",
        # String kosong berarti tidak ada kata sandi enable (sama
        # seperti penyimpanan create yang menyimpannya None), bukan
        # percobaan enable dengan kata sandi kosong.
        cli_enable_password=body.cli_enable_password or None,
        model=canonical_model(body.vendor, body.model),
    )
    try:
        community, community_rw, created, verified, verified_rw = (
            await driver.ensure_snmp_communities(
                body.snmp_port, body.snmp_version))
    except Exception as exc:
        _mark_failure()
        # Teks galat transport bisa membawa nilai rahasia dari
        # keluaran perangkat: redaksi yang sama seperti DriverResult
        # sebelum masuk log maupun respons (AGENTS.md: kredensial
        # tidak pernah masuk log). Galat tak terduga hanya nama
        # tipenya: str(exc) mentahnya bisa memuat detail internal
        # di luar pola redaksi (pola test_connection putaran 71).
        detail = (redact_secrets(str(exc)) if isinstance(exc, AppError)
                  else f"galat tak terduga ({type(exc).__name__})")
        await log_activity(
            db, action="olt.probe_snmp_community", entity_type="olt",
            success=False, user_id=user.id,
            raw_output=f"CLI ke {host} gagal: {detail}"[:500])
        await db.commit()
        raise ValidationAppError(
            f"CLI ke perangkat gagal: {detail}. "
            "Periksa alamat, protokol, dan kredensial CLI, "
            "atau isi community manual") from exc
    if not community:
        _mark_failure()
        await log_activity(
            db, action="olt.probe_snmp_community", entity_type="olt",
            success=False, user_id=user.id,
            raw_output=f"Community SNMP tidak terbaca dan tidak bisa dibuat {host}")
        await db.commit()
        raise ValidationAppError(
            "Community SNMP tidak terbaca dari konfigurasi perangkat "
            "dan tidak bisa dibuat otomatis; isi community manual")
    _probe_failure_at.pop(fail_key, None)
    # Keadaan verifikasi disebut apa adanya di log (tanpa nilai
    # community): community tulis yang belum terbukti menjawab
    # tidak boleh terbaca seolah terverifikasi penuh.
    verify_note = "" if verified else "; SNMP belum menjawab atau view tidak mencakup ZTE"
    if community_rw and community_rw != community and verified_rw is False:
        verify_note += "; community tulis belum terverifikasi"
    await log_activity(
        db, action="olt.probe_snmp_community", entity_type="olt",
        success=True, user_id=user.id,
        raw_output=(
            f"Community SNMP dibuat otomatis di perangkat {host}{verify_note}"
            if created else
            f"Community SNMP terbaca dari konfigurasi perangkat {host}{verify_note}"))
    await db.commit()
    return SnmpCommunityProbeResult(
        community=community,
        community_rw=community_rw if community_rw != community else None,
        created=created, verified=verified,
        verified_rw=(verified_rw if community_rw != community else None))

# Koalesensi tab Interfaces (putaran 44 E-14, pola read_live
# onu_traffic_service): panggilan bersamaan untuk OLT yang sama
# berbagi satu sesi CLI, dan hasil segar dipakai ulang selama TTL
# pendek supaya beberapa tab/operator tidak membuka sesi CLI
# beruntun ke perangkat yang sama. force=True (query force=1)
# melewati cache untuk Baca ulang eksplisit; frontend saat ini
# belum mengirimnya, refetch-nya berbagi cache TTL ini.
INTERFACES_CACHE_TTL_S = 12.0
_interfaces_cache: dict[int, tuple[float, list[InterfaceOut]]] = {}
_interfaces_locks: dict[int, asyncio.Lock] = {}
# Parse konfigurasi uplink dari backup config tidak berubah selama
# backup-nya sama: simpan per id backup, bukan parse ulang tiap
# panggilan (config_text bisa ratusan KB).
_uplink_parse_cache: dict[int, dict] = {}


def _interfaces_lock(olt_id: int) -> asyncio.Lock:
    lock = _interfaces_locks.get(olt_id)
    if lock is None:
        lock = _interfaces_locks[olt_id] = asyncio.Lock()
    return lock


def _fresh_interfaces(olt_id: int) -> list[InterfaceOut] | None:
    entry = _interfaces_cache.get(olt_id)
    if entry is None or time.monotonic() - entry[0] > INTERFACES_CACHE_TTL_S:
        return None
    return [row.model_copy() for row in entry[1]]


async def list_interfaces(db: AsyncSession, olt_id: int, user: User,
                          force: bool = False) -> list[InterfaceOut]:
    """Status port uplink dibaca LIVE tiap kali tab Interfaces dibuka (PRD 3.4.7).

    Baca-saja, jadi dipanggil langsung dari endpoint — sama alasannya dengan cek koneksi
    pra-simpan: tidak ada state yang diubah, dan nilainya tidak berguna kalau basi.
    Panggilan bersamaan dikoalesensi per OLT dan hasil segar (< TTL)
    dipakai ulang; force melewati cache. Scope selalu diperiksa
    sebelum cache dibaca.
    """
    # Baca live menyentuh perangkat: OLT nonaktif tidak disentuh sama
    # sekali (pola yang sama dengan job baca manual), dijawab 409.
    olt = await get_olt_for_action(db, olt_id, user)
    if not force:
        cached = _fresh_interfaces(olt.id)
        if cached is not None:
            return cached
    async with _interfaces_lock(olt.id):
        if not force:
            cached = _fresh_interfaces(olt.id)
            if cached is not None:
                return cached
        return await _list_interfaces_live(db, olt)


async def _list_interfaces_live(db: AsyncSession, olt: Olt) -> list[InterfaceOut]:
    """Satu bacaan live Interfaces; pemanggil memegang kunci per OLT."""
    # E-02: semua kebutuhan DB diambil sebelum CLI berjalan. Backup
    # konfigurasi terbaru (config_text) dulu hanya dibaca sesudah
    # sesi CLI selesai, sehingga transaksi resolusi menahan satu
    # koneksi pool selama sesi CLI yang bisa puluhan detik. Driver
    # dibangun sekarang juga (menyalin kredensial dari baris OLT),
    # lalu transaksi murni baca ini diakhiri sebelum I/O perangkat.
    from sqlalchemy import select

    from app.models.olt import OltConfigBackup

    latest_backup = (await db.execute(
        select(OltConfigBackup)
        .where(OltConfigBackup.olt_id == olt.id)
        .order_by(OltConfigBackup.taken_at.desc(),
                  OltConfigBackup.id.desc()).limit(1))).scalar_one_or_none()
    latest_id = latest_backup.id if latest_backup else None
    latest = latest_backup.config_text if latest_backup else None
    driver = build_driver(olt)
    await db.commit()
    # Baca live ini job baca: berjalan paralel tanpa kunci sesi tulis
    # (keputusan pemilik 2026-12-02, sama seperti job CLI baca di worker).
    # Sebelumnya endpoint ini mengambil kunci tulis advisory, sehingga tab
    # Uplink menjawab 409 setiap ada sesi tulis berjalan padahal bacaan
    # paralel aman. Perangkat yang menentukan batas sesinya: penolakan sesi
    # dijawab 409 yang jelas supaya UI mencoba lagi, bukan 502 generik.
    try:
        # Didaftarkan sebagai sesi baca live (kunci shared) supaya
        # worker melihatnya saat menilai penolakan sesi, sama
        # seperti refresh-ip. Kuncinya device_key perangkat yang
        # sama dengan probe worker: id mentah menghasilkan kunci
        # advisory berbeda sehingga pendaftaran ini tidak pernah
        # terlihat worker (terlewat saat kunci per perangkat
        # diperkenalkan).
        async with cli_read_session(device_key(
                getattr(olt, "host", None), getattr(olt, "id", None),
                getattr(olt, "cli_port", None),
                getattr(olt, "snmp_port", None))):
            rows = await driver.fetch_interfaces()
    except Exception as exc:
        if is_session_refusal(exc):
            raise ConflictError(
                "OLT menolak sesi baca baru; coba lagi sesaat lagi") from exc
        raise
    # Backup baru tersimpan terenkripsi (awalan enc:): dekripsi dulu,
    # kalau tidak tab Interfaces membaca ciphertext sebagai teks
    # mentah dan semua field uplink tampak tidak dilaporkan (D21).
    from app.services.sync_service import decrypt_backup_config

    config = _uplink_parse_cache.get(latest_id) if latest_id else None
    if config is None:
        try:
            config = parse_uplink_config(
                decrypt_backup_config(latest) if latest else "")
        except Exception:
            config = {}
        if latest_id:
            # Satu backup terbaru per OLT yang relevan; jaga cache
            # parse tidak tumbuh tanpa batas.
            if len(_uplink_parse_cache) > 16:
                _uplink_parse_cache.clear()
            _uplink_parse_cache[latest_id] = config
    out = []
    for row in rows:
        data = asdict(row)
        extra = config.get(row.name) or {}
        for key in ("description", "mtu", "mode", "tagged_vlans", "untagged_vlans"):
            if extra.get(key) is not None:
                data[key] = extra[key]
        if data.get("pvid") is None and extra.get("pvid") is not None:
            data["pvid"] = extra["pvid"]
        out.append(InterfaceOut(**data))
    _interfaces_cache[olt.id] = (time.monotonic(), out)
    return [row.model_copy() for row in out]


async def set_port_config(db: AsyncSession, olt_id: int, port: str, body: PortConfigRequest,
                          user: User) -> int:
    """Push auto-nego/speed/duplex satu port uplink lewat job (AGENTS.md: menyentuh
    perangkat selalu lewat job, sama seperti VLAN uplink ports).

    Validasi DI ENQUEUE, bukan di worker: format port + kombinasi speed/duplex
    dicek dengan builder perintah driver yang sama (satu sumber aturan, DRY), dan
    port harus ada di daftar uplink terakhir yang diketahui perangkat bila daftar
    itu sudah pernah tersinkron. Gagal validasi di sini = ValidationAppError, yang
    tidak pernah masuk antrean — bukan job gagal yang di-retry.
    """
    olt = await get_olt_for_action(db, olt_id, user)
    # Celah gate sebelumnya: set_port_config (enqueue maupun worker) tidak memanggil
    # ensure_writes_allowed, sehingga ALLOW_WRITE_COMMANDS=false tidak memblokirnya
    # padahal semua push VLAN/speed-profile diblokir. Diselaraskan dengan keduanya.
    ensure_writes_allowed()
    # Normalisasi hyphen/underscore di sisi enqueue: "gei-1/5/1" dan "gei_1/5/1"
    # adalah port yang sama; tanpa ini, port hyphen ditolak perbandingan daftar
    # uplink yang tersimpan (selalu bentuk "_"), padahal driver akan
    # menormalisasinya juga saat membangun perintah.
    port = normalize_uplink_name(port)
    try:
        build_port_config_commands(port, body.auto_nego, body.speed, body.duplex)
    except ValueError as exc:
        raise ValidationAppError(str(exc)) from exc
    known_uplinks = [normalize_uplink_name(str(p)) for p in (olt.uplink_ports or [])]
    if known_uplinks and port not in known_uplinks:
        raise ValidationAppError(
            f"Port {port} tidak ada di daftar uplink OLT ini ({', '.join(known_uplinks)})")
    job = await job_service.enqueue(
        db, "set_port_config", olt_id=olt_id, created_by=user.id,
        payload={"port": port, "auto_nego": body.auto_nego, "speed": body.speed,
                 "duplex": body.duplex},
    )
    await log_activity(db, action="olt.set_port_config", entity_type="olt",
                       entity_id=str(olt_id), success=True, user_id=user.id, olt_id=olt_id,
                       job_id=job.id, after=body.model_dump(mode="json") | {"port": port})
    await db.commit()
    return job.id


async def push_port_config(db: AsyncSession, job: Job, driver) -> dict:
    """Worker: kirim konfigurasi port ke OLT, catat command mentah ke activity_logs.

    Pola sama vlan_service.push_ports: jejak CLI ikut ke job.result supaya tab Interfaces
    bisa menampilkannya baik saat sukses maupun gagal.
    """
    payload = job_payload(job)
    # Gate yang sama di worker: job yang antre sebelum gate enqueue ada (atau
    # flag dimatikan setelah enqueue) tetap tidak boleh menyentuh perangkat.
    ensure_writes_allowed()
    port = payload.get("port")
    if not isinstance(port, str) or not port.strip():
        raise ValidationAppError("port uplink wajib teks")
    if payload.get("auto_nego") not in ("enable", "disable"):
        raise ValidationAppError("auto_nego harus enable atau disable")
    # Normalisasi sisi worker juga (job lama yang antre sebelum normalisasi
    # enqueue ada, atau payload dikirim API langsung dengan hyphen).
    payload = {**payload, "port": normalize_uplink_name(port)}
    # Validasi ulang di worker untuk job lama yang antre sebelum validasi enqueue
    # ada: ValueError di sini menjadi ValidationAppError (permanen, bukan retry).
    try:
        build_port_config_commands(payload["port"], payload["auto_nego"],
                                   payload.get("speed"), payload.get("duplex"))
    except ValueError as exc:
        raise ValidationAppError(str(exc)) from exc
    result = await driver.set_port_config(
        payload["port"], payload["auto_nego"], payload.get("speed"), payload.get("duplex")
    )
    await log_activity(db, action="olt.push_port_config", entity_type="olt",
                       entity_id=str(job.olt_id), success=result.success,
                       user_id=job.created_by, job_id=job.id, olt_id=job.olt_id,
                       raw_command=result.raw_command, raw_output=result.raw_output)
    if not result.success:
        job.result = {"debug_log": debug_log(result)}
        await db.commit()
        raise result_error(result, "OLT menolak perintah")
    return {"debug_log": debug_log(result), "port": payload["port"]}


# Job sinkron berkala yang pemicu manualnya idempoten: klik Scan ulang /
# Sync pelanggan / Perbarui metrik saat job terjadwal sejenis sedang antre
# atau berjalan sudah memenuhi maksud operator (data sedang disegarkan),
# jadi job aktif itu dikembalikan untuk ditonton UI, bukan ditolak 409.
# Tipe manual lain (backup, test, simpan konfigurasi) tetap konflik supaya
# operator tahu aksinya belum dimulai.
_REUSE_ACTIVE_SYNC = {
    "sync_unconfigured", "sync_onu_status", "sync_onu_optical", "sync_olt_metrics",
}


async def enqueue_olt_job(db: AsyncSession, olt_id: int, job_type: str, user: User) -> int:
    # Aksi manual (test/refresh/backup) ditolak untuk OLT nonaktif; anti-pileup
    # untuk tipe yang sama ada di job_service.enqueue.
    if job_type == "save_olt_config" and not settings.allow_write_commands:
        raise ForbiddenError(
            "ALLOW_WRITE_COMMANDS=false: write commands to the OLT are disabled")
    await get_olt_for_action(db, olt_id, user)
    try:
        # Sinkron manual operator = rekonsiliasi penuh (mode ringan
        # hanya untuk siklus berkala).
        payload = {"full": True} if job_type == "sync_olt_metrics" else None
        job = await job_service.enqueue(db, job_type, olt_id=olt_id, created_by=user.id,
                                        payload=payload)
    except ConflictError:
        if job_type not in _REUSE_ACTIVE_SYNC:
            raise
        # Pakai-ulang hanya untuk konflik anti-tumpuk. Enqueue juga
        # bisa konflik karena OLT dinonaktifkan/dihapus di bawah
        # kunci sesudah cek awal: mengembalikan job sinkron lama di
        # sana berarti menjawab 202 untuk OLT nonaktif. Verifikasi
        # ulang gerbang yang sama sebelum memakai ulang (putaran 55).
        await get_olt_for_action(db, olt_id, user)
        active_id = await job_repo.active_id_for_olt(db, olt_id, job_type)
        if active_id is None:
            raise
        return active_id
    await db.commit()
    return job.id

async def sync_status(db: AsyncSession, olt_id: int, user: User) -> OltSyncStatus:
    """Progres rantai sinkron otomatis, murni baca: GET tidak menulis dan
    tidak mengantre job. Pemajuan rantai hanya dari tick worker
    (advance_active_chains tiap 5 detik), jadi peran baca pun tidak bisa
    mengubah keadaan lewat endpoint ini.
    """
    # Hanya (id, created_at) yang dibaca status_payload: entitas
    # penuh per poll 3 detik adalah kerja buang (putaran 72 E).
    # Scope/404 sama dengan get_olt.
    identity = await olt_repo.get_active_identity(
        db, olt_id, scope_olt_ids(user))
    if identity is None:
        raise NotFoundError(f"OLT {olt_id} not found")
    record = await olt_onboarding.load_chain(db, olt_id)
    return OltSyncStatus(**olt_onboarding.status_payload(
        identity[0], identity[1], record))

async def sync_all(db: AsyncSession, olt_id: int, user: User) -> OltSyncStatus:
    """Tombol "Sinkron ulang semua": rantai yang sama, idempoten (rantai yang masih
    jalan dikembalikan apa adanya, tanpa job kedua).
    """
    olt = await get_olt_for_action(db, olt_id, user)
    record = await olt_onboarding.start_chain(db, olt_id, trigger="manual",
                                              created_by=user.id)
    await log_activity(db, action="olt.sync_all", entity_type="olt", entity_id=str(olt_id),
                       success=True, user_id=user.id, olt_id=olt_id,
                       after={"state": record["state"]})
    await db.commit()
    return OltSyncStatus(**olt_onboarding.status_payload(
        olt.id, olt.created_at, record))

async def list_pon_ports(db: AsyncSession, olt_id: int, user: User) -> list[PonPortOut]:
    olt = await get_olt(db, olt_id, user)
    return _pon_ports(olt, await olt_repo.list_pon_ports(db, olt_id))

def _pon_ports(olt: Olt, rows) -> list[PonPortOut]:
    return [
        PonPortOut(id=pon.id, slot=pon.slot, port=pon.port, ifindex=pon.ifindex,
                   oper_state=pon.oper_state, onu_count=count,
                   capacity=pon.max_onus or olt.max_onu_per_port,
                   last_sync_at=pon.last_sync_at,
                   description=pon.description, admin_state=pon.admin_state,
                   tx_power_dbm=float(pon.tx_power_dbm) if pon.tx_power_dbm is not None else None,
                   temperature_c=float(pon.temperature_c) if pon.temperature_c is not None else None,
                   online_count=online, avg_rx_dbm=avg_rx, max_onus=pon.max_onus)
        for pon, count, online, avg_rx in rows
    ]


async def _get_pon(db: AsyncSession, olt_id: int, slot: int, port: int, user: User):
    await get_olt(db, olt_id, user)
    pon = await olt_repo.get_pon_port(db, olt_id, slot, port)
    if pon is None:
        raise NotFoundError(f"Port PON {slot}/{port} tidak ditemukan di OLT ini")
    return pon


async def _pon_capacity_facts(db: AsyncSession, pon_id: int) -> tuple[int, int | None]:
    """(jumlah ONU aktif, ONU ID terbesar) satu PON dalam satu query:
    cek lantai kapasitas override dulu menembak count lalu max
    sebagai dua query atas himpunan baris yang sama persis (E-12
    sisa putaran 48). Kedua agregat membaca saringan yang sama
    (pon_port_id + belum terhapus), jadi hasilnya identik."""
    from sqlalchemy import func, select

    from app.models.onu import Onu

    count, max_index = (await db.execute(
        select(func.count(Onu.id), func.max(Onu.onu_index)).where(
            Onu.pon_port_id == pon_id, Onu.deleted_at.is_(None)))).one()
    return int(count or 0), (int(max_index) if max_index is not None else None)


async def _check_pon_capacity_floor(db: AsyncSession, olt: Olt,
                                    pon=None, new_max_onus: int | None = None,
                                    new_default: int | None = None) -> None:
    """Kapasitas PON tidak boleh diturunkan di bawah ONU yang sudah ada.

    Pola yang sama dengan guard ratio splitter: kapasitas adalah batas
    keras penempatan (authorize/move menolak PON penuh), jadi
    menurunkannya di bawah isi saat ini diam-diam membuat PON
    over-capacity dan tampilan beban berbohong. `pon`+`new_max_onus`
    untuk override satu PON; `new_default` untuk max_onu_per_port OLT
    (hanya PON tanpa override yang diatur default itu)."""
    if pon is not None:
        if new_max_onus is None:
            return
        # Satu query untuk jumlah + ONU ID terbesar; urutan cek
        # dipertahankan (jumlah dulu) supaya pesan galat yang sama
        # yang dilaporkan bila keduanya melanggar.
        count, max_index = await _pon_capacity_facts(db, pon.id)
        if count > new_max_onus:
            raise ConflictError(
                f"Kapasitas PON {pon.slot}/{pon.port} ({new_max_onus}) lebih kecil "
                f"dari {count} ONU yang sudah ada di PON ini; "
                "pindahkan ONU-nya dulu sebelum menurunkan kapasitas")
        # Jumlah saja tidak cukup: satu ONU di index 100 lolos
        # penurunan ke 50 bila hanya jumlah yang dibandingkan.
        if max_index is not None and max_index > new_max_onus:
            raise ConflictError(
                f"Kapasitas PON {pon.slot}/{pon.port} ({new_max_onus}) lebih kecil "
                f"dari ONU ID terbesar yang sudah ada ({max_index}); "
                "pindahkan ONU-nya dulu sebelum menurunkan kapasitas")
        return
    if new_default is None:
        return
    # Satu query gabungan (jumlah + ONU ID terbesar per PON)
    # menggantikan list_pon_ports + _pon_max_indexes; urutan
    # slot/port dan urutan cek per PON tidak berubah.
    rows = await olt_repo.pon_capacity_rows(db, olt.id)
    for row_pon, count, max_index in rows:
        if row_pon.max_onus is None and count > new_default:
            raise ConflictError(
                f"max_onu_per_port ({new_default}) lebih kecil dari {count} ONU "
                f"di PON {row_pon.slot}/{row_pon.port}; pindahkan ONU-nya dulu "
                "atau beri PON itu kapasitas sendiri sebelum menurunkan default")
        if row_pon.max_onus is None:
            if max_index is not None and max_index > new_default:
                raise ConflictError(
                    f"max_onu_per_port ({new_default}) lebih kecil dari ONU ID "
                    f"terbesar ({max_index}) di PON {row_pon.slot}/{row_pon.port}; "
                    "pindahkan ONU-nya dulu atau beri PON itu kapasitas "
                    "sendiri sebelum menurunkan default")


async def update_pon_port(db: AsyncSession, olt_id: int, slot: int, port: int,
                          body: PonPortUpdate, user: User) -> PonPortOut:
    """Configure port PON: max_onus disimpan sebagai metadata aplikasi;
    field perangkat dijawab 501 (perintah CLI belum terverifikasi)."""
    # Cakupan dicek lebih dulu: OLT di luar scope / PON tidak ada harus
    # menjawab 404, bukan 501 yang membocorkan keberadaan endpoint untuk
    # sumber daya yang tidak boleh dilihat pemanggil. OLT diambil
    # sekali di sini dan dipakai ulang cabang max_onus (putaran 72
    # E: bentuk lama mengambilnya tiga kali dalam satu permintaan
    # lewat _get_pon, cabang max_onus, dan baca-balik akhir).
    olt = await get_olt(db, olt_id, user)
    pon = await olt_repo.get_pon_port(db, olt_id, slot, port)
    if pon is None:
        raise NotFoundError(f"Port PON {slot}/{port} tidak ditemukan di OLT ini")
    if body.admin_state is not None or body.range_m is not None or body.rogue_detect is not None:
        raise NotSupportedError(
            "Konfigurasi perangkat port PON (admin state, range, rogue ONU detect) "
            "belum terverifikasi perintah CLI-nya di perangkat nyata")
    if "max_onus" in body.model_fields_set:
        # null eksplisit = kembali ke kapasitas default OLT; field
        # tidak dikirim = tidak berubah. Keduanya dulu sama-sama
        # diam-diam mempertahankan nilai lama.
        # Kunci baris PON selama cek lantai + tulis: worker authorize
        # mengunci baris yang sama saat pick index, jadi penurunan
        # kapasitas tidak balapan dengan klaim index baru.
        from sqlalchemy import select as _select

        from app.models.olt import PonPort as _PonPort

        locked = await db.scalar(_select(_PonPort).where(
            _PonPort.id == pon.id).with_for_update())
        if locked is not None:
            pon = locked
        # Mengosongkan override berarti kapasitas efektif menjadi
        # default OLT: lantai dicek terhadap nilai efektif itu, bukan
        # dilewati, supaya PON tidak diam-diam over-capacity.
        effective = body.max_onus if body.max_onus is not None else olt.max_onu_per_port
        await _check_pon_capacity_floor(db, olt, pon=pon, new_max_onus=effective)
        if pon.max_onus == body.max_onus:
            # Pengguna disegarkan: get_olt di bawah membaca
            # user.role lewat cek scope sesudah rollback ini.
            await db.rollback()
            await _refresh_actor(db, user)
        else:
            pon.max_onus = body.max_onus
            await log_activity(db, action="olt.pon_max_onus", entity_type="olt",
                               entity_id=str(olt_id), success=True, user_id=user.id,
                               olt_id=olt_id, after={"slot": slot, "port": port,
                                                     "max_onus": body.max_onus})
            await db.commit()
    olt = await get_olt(db, olt_id, user)
    # Baca-balik satu PON saja (putaran 72 E): agregat semua PON
    # OLT untuk mengembalikan satu PonPortOut adalah kerja buang.
    row = await olt_repo.pon_port_row(db, olt_id, slot, port)
    if row is None:
        raise NotFoundError(f"Port PON {slot}/{port} tidak ditemukan di OLT ini")
    return _pon_ports(olt, [row])[0]


async def pon_change_zone(db: AsyncSession, olt_id: int, slot: int, port: int,
                          body: PonZoneChange, user: User) -> PonBulkResult:
    """Pindahkan semua ONU aktif di satu port PON ke zone lain (data aplikasi;
    zone adalah master Nexfiber, bukan konfigurasi perangkat)."""
    from sqlalchemy import func, select, update

    from app.models.onu import Onu
    from app.models.zone import Zone

    pon = await _get_pon(db, olt_id, slot, port, user)
    # Kunci baris PON + splitter terpasang selama cek invariant +
    # update massal (D5): update_splitter mengunci baris splitter
    # yang sama, jadi zone splitter tidak bisa berpindah di antara
    # cek mismatched dan UPDATE ONU di bawah.
    from app.models.olt import PonPort as _PonPort

    await db.scalar(select(_PonPort.id).where(
        _PonPort.id == pon.id).with_for_update())
    from app.models.splitter import Splitter as _Splitter

    await db.execute(
        select(_Splitter.id).join(Onu, Onu.splitter_id == _Splitter.id)
        .where(Onu.pon_port_id == pon.id, Onu.deleted_at.is_(None))
        .with_for_update())
    # Zone tidak punya kolom deleted_at (hapus zone = hard-delete setelah
    # cek pemakaian di master_data_service); cek lama `zone.deleted_at`
    # meledak AttributeError sehingga endpoint ini selalu 500. Scope
    # pemilik sama dengan master_data_service._zone_for_write: Admin hanya
    # boleh memindahkan ONU ke zone miliknya, di luar scope = 404.
    if body.zone_id is not None:
        zone = await db.get(Zone, body.zone_id)
        owner = owner_scope_id(user)
        if zone is None or (owner is not None and zone.owner_id != owner):
            raise NotFoundError("Zone tidak ditemukan")
    # ONU yang splitter-nya ber-zone lain tidak boleh ikut berpindah:
    # sesudah pindah, zone ONU dan zone splitter-nya menyimpang
    # (invariant yang sama dijaga update_splitter dari arah sebaliknya).
    # Melepas zone (null) sama: splitter ber-zone apa pun menghalangi.
    from app.models.splitter import Splitter

    mismatch_cond = (Splitter.zone_id.is_not(None) if body.zone_id is None
                     else Splitter.zone_id != body.zone_id)
    mismatched = await db.scalar(
        select(func.count(Onu.id)).join(Splitter, Onu.splitter_id == Splitter.id)
        .where(Onu.pon_port_id == pon.id, Onu.deleted_at.is_(None),
               Splitter.zone_id.is_not(None), mismatch_cond))
    if mismatched:
        raise ConflictError(
            f"{mismatched} ONU di PON ini memakai splitter ber-zone lain; "
            "pindahkan splitter atau ONU-nya dulu sebelum mengubah zone PON")
    result = await db.execute(
        update(Onu).where(Onu.pon_port_id == pon.id, Onu.deleted_at.is_(None))
        .values(zone_id=body.zone_id))
    await log_activity(db, action="olt.pon_change_zone", entity_type="olt",
                       entity_id=str(olt_id), success=True, user_id=user.id,
                       olt_id=olt_id, after={"slot": slot, "port": port,
                                             "zone_id": body.zone_id,
                                             "affected": result.rowcount or 0})
    await db.commit()
    return PonBulkResult(affected=result.rowcount or 0,
                         updated_onus=result.rowcount or 0)


async def _reboot_onus(db: AsyncSession, olt_id: int, user: User,
                       slot: int | None, port: int | None) -> PonBulkResult:
    """Antre job reboot_onu yang sudah ada untuk ONU aktif terpilih; job per
    ONU yang sudah antre dilewati (indeks anti-numpuk), bukan gagal total."""
    from sqlalchemy import select

    from app.models.olt import PonPort
    from app.models.onu import Onu

    # Gate yang sama dengan reboot satuan: writes mati menolak di
    # muka, dan hanya ONU ter-provisioning (config_state success +
    # index) yang diantrekan. ONU online ber-config_state failed
    # ditolak gate satuan, jadi massal tidak boleh meloloskannya.
    ensure_writes_allowed()
    # Antre job reboot untuk OLT nonaktif ditolak di muka (409), bukan
    # job yang lalu dibatalkan worker satu per satu.
    await get_olt_for_action(db, olt_id, user)
    # Hanya id yang dipakai antrean di bawah: entitas penuh ikut
    # menarik kredensial terenkripsi dan JSONB per ONU untuk satu
    # slot/PON penuh (putaran 21).
    stmt = (select(Onu.id).join(PonPort, Onu.pon_port_id == PonPort.id)
            .where(PonPort.olt_id == olt_id, Onu.deleted_at.is_(None),
                   Onu.status == "online", Onu.onu_index.is_not(None),
                   Onu.config_state == "success"))
    if slot is not None:
        stmt = stmt.where(PonPort.slot == slot)
    if port is not None:
        stmt = stmt.where(PonPort.port == port)
    onus = list((await db.execute(stmt)).scalars().all())
    # Antre massal dalam statement konstan (putaran 72 E): loop
    # enqueue() per ONU mengulang kunci OLT + probe pasangan +
    # savepoint INSERT per ONU (sekitar 9 statement x sampai 2.048
    # ONU satu slot). enqueue_many_onu mempertahankan semantiknya:
    # ONU berjob reboot aktif dilewati, pasangan menyimpang
    # menggagalkan permintaan.
    job_ids = await job_service.enqueue_many_onu(
        db, "reboot_onu", olt_id=olt_id, onu_ids=onus,
        created_by=user.id)
    await log_activity(db, action="olt.pon_reboot_onus", entity_type="olt",
                       entity_id=str(olt_id), success=True, user_id=user.id,
                       olt_id=olt_id, after={"slot": slot, "port": port,
                                             "jobs": len(job_ids)})
    await db.commit()
    return PonBulkResult(affected=len(job_ids), job_ids=job_ids,
                         queued=len(job_ids),
                         skipped=len(onus) - len(job_ids))


async def pon_reboot_onus(db: AsyncSession, olt_id: int, slot: int, port: int,
                          user: User) -> PonBulkResult:
    await _get_pon(db, olt_id, slot, port, user)
    return await _reboot_onus(db, olt_id, user, slot, port)


async def slot_reboot_onus(db: AsyncSession, olt_id: int, slot: int,
                           user: User) -> PonBulkResult:
    # Slot yang tidak ada adalah 404, bukan sukses 0 job: varian PON
    # sudah mengecek keberadaan port lewat _get_pon.
    await get_olt(db, olt_id, user)
    from sqlalchemy import func, select

    from app.models.olt import PonPort

    exists = await db.scalar(select(func.count(PonPort.id)).where(
        PonPort.olt_id == olt_id, PonPort.slot == slot))
    if not exists:
        raise NotFoundError(f"Slot {slot} tidak ditemukan di OLT ini")
    return await _reboot_onus(db, olt_id, user, slot, None)


async def card_reboot(db: AsyncSession, olt_id: int, slot: int, user: User) -> None:
    await get_olt(db, olt_id, user)
    raise NotSupportedError(
        "Reboot kartu OLT belum terverifikasi perintah CLI-nya di perangkat nyata")


async def create_lag(db: AsyncSession, olt_id: int, user: User) -> None:
    await get_olt(db, olt_id, user)
    raise NotSupportedError(
        "Pembuatan LAG uplink belum terverifikasi perintah CLI-nya di perangkat nyata")

def _cards_out(olt_id: int, cards: object) -> list[OltCardOut]:
    """Validasi kartu JSONB satu-satu; kartu rusak dilewati, bukan 500."""
    if not isinstance(cards, list):
        if cards:
            logger.warning("Daftar kartu OLT %s tidak berbentuk list, diabaikan", olt_id)
        return []
    out: list[OltCardOut] = []
    for card in cards:
        try:
            out.append(OltCardOut.model_validate(card))
        except PydanticValidationError as exc:
            logger.warning(
                "Kartu OLT %s tidak valid, dilewati: %s",
                olt_id,
                [(err["loc"], err["type"]) for err in exc.errors()],
            )
    return out


async def get_detail(db: AsyncSession, olt_id: int, user: User) -> OltDetail:
    """Semua yang dibutuhkan halaman Detail OLT dalam satu query set (PRD 3.4.7).

    Dibaca dari DB saja — nilai kesehatan ditulis job sync_olt_metrics tiap 15 menit,
    halaman tidak pernah menghubungi OLT sendiri.
    """
    # Dua query gabungan (E-12 putaran 46): OLT+nama pemilik dalam satu
    # join PK, dan baris PON + hitungan status dalam satu GROUP BY
    # (PON, status). Bentuk lama menembak empat query terpisah
    # (get_olt, owner_name, onu_count_by_status, list_pon_ports) untuk
    # data yang sama; access_user_ids tetap query tersendiri karena
    # hanya ditembak untuk Superadmin/pemilik.
    found = await olt_repo.get_active_with_owner(db, olt_id, scope_olt_ids(user))
    if found is None:
        raise NotFoundError(f"OLT {olt_id} not found")
    olt, owner = found
    pon_rows, by_status = await olt_repo.pon_ports_with_status(db, olt_id)
    return OltDetail(
        **OltOut.model_validate(olt).model_dump(),
        owner_name=owner,
        # Sama seperti list_rows: daftar akses hanya untuk Superadmin
        # dan pemilik OLT.
        access_user_ids=await olt_repo.access_user_ids(db, olt_id)
        if user.role == SUPERADMIN or olt.owner_id == user.id else [],
        onu_count=sum(by_status.values()),
        onu_by_status=by_status,
        cpu_pct=olt.cpu_pct,
        ram_pct=olt.ram_pct,
        temperature_c=olt.temperature_c,
        uptime_seconds=olt.uptime_seconds,
        software_version=olt.software_version,
        sys_name=olt.sys_name,
        sys_location=olt.sys_location,
        cards=_cards_out(olt.id, olt.cards),
        pon_ports=_pon_ports(olt, pon_rows),
        uplink_ports=list(olt.uplink_ports or []),
    )


# --- Pengaturan OLT dan lanjutan (prototipe 2026-12-02) ---

OLT_SETTINGS_DEFAULTS = {
    "connection_note": None,
    "signal_warn_dbm": SIGNAL_WARN_DEFAULT_DBM,
    "signal_critical_dbm": SIGNAL_CRITICAL_DEFAULT_DBM,
    "reject_below_dbm": None,
    "ntp_servers": [],
    "iptv_enabled": True,
    "max_igmp_channels": None,
    "snmp_traps_enabled": True,
}

ADVANCED_DEFAULTS = {
    "polling_status_seconds": 60,
    "polling_metadata_seconds": 60,
    "polling_optical_seconds": 900,
    "polling_unconfigured_seconds": 60,
    "traffic_sample_minutes": 5,
    "auto_save_config_enabled": True,
    "auto_save_config_minutes": 60,
    "auto_delete_missing_enabled": True,
}
ADVANCED_KEY = "advanced_settings"


def _settings_out(olt: Olt) -> OltSettingsOut:
    merged = {**OLT_SETTINGS_DEFAULTS, **(olt.settings or {})}
    return OltSettingsOut(
        olt_id=olt.id, name=olt.name, host=str(olt.host), vendor=str(olt.vendor),
        model=olt.model, cli_protocol=str(olt.cli_protocol), cli_port=olt.cli_port,
        cli_username_masked="********" if olt.cli_username else "",
        has_cli_password=bool(olt.cli_password_enc),
        has_cli_enable_password=bool(olt.cli_enable_password_enc),
        snmp_version=olt.snmp_version, snmp_port=olt.snmp_port,
        has_snmp_community=bool(olt.snmp_community_enc),
        has_snmp_community_rw=bool(olt.snmp_community_rw_enc),
        max_onu_per_port=olt.max_onu_per_port,
        software_version=olt.software_version, hardware_version=olt.firmware_version,
        connection_note=merged["connection_note"],
        signal_warn_dbm=olt_signal_warn_dbm(olt.settings),
        signal_critical_dbm=olt_signal_critical_dbm(olt.settings),
        reject_below_dbm=olt_reject_below_dbm(olt.settings),
        ntp_servers=list(merged["ntp_servers"] or []),
        iptv_enabled=bool(merged["iptv_enabled"]),
        max_igmp_channels=merged["max_igmp_channels"],
        snmp_traps_enabled=bool(merged["snmp_traps_enabled"]),
    )


async def get_olt_settings(db: AsyncSession, olt_id: int, user: User) -> OltSettingsOut:
    return _settings_out(await get_olt(db, olt_id, user))


async def update_olt_settings(db: AsyncSession, olt_id: int, body: OltSettingsUpdate,
                              user: User) -> OltSettingsOut:
    olt = await get_olt(db, olt_id, user)
    data = body.model_dump(exclude_unset=True)
    # Nilai masker username (S6) berarti tidak berubah, bukan username baru.
    if data.get("cli_username") == "********":
        del data["cli_username"]
    # Perubahan dihitung dari nilai efektif, bukan kunci yang dikirim:
    # tab Settings mengisi ulang seluruh form, jadi PATCH bernilai sama
    # sebelumnya tetap menulis log, membatalkan job pending, dan
    # memulai rantai sinkron untuk "perubahan" yang tidak terjadi.
    changed: list[str] = []
    conn_fields = ("host", "cli_protocol", "cli_port", "cli_username",
                   "snmp_version", "snmp_port")
    if data.get("max_onu_per_port") is not None:
        await _check_pon_capacity_floor(
            db, olt, new_default=data["max_onu_per_port"])
    for field in ("name", "host", "cli_protocol", "cli_port", "cli_username",
                  "snmp_version", "snmp_port", "max_onu_per_port"):
        if field in data and data[field] is not None \
                and not same_value(getattr(olt, field), data[field]):
            setattr(olt, field, data[field])
            changed.append(field)
    secret_changed = False
    for field, column in SECRET_FIELDS.items():
        if data.get(field) and _secret_changed(olt, field, data[field]):
            setattr(olt, column, encrypt_secret(data[field]))
            changed.append(field)
            secret_changed = True
    reconnected = any(f in changed for f in conn_fields) or secret_changed
    settings = dict(olt.settings or {})
    effective_settings = {**OLT_SETTINGS_DEFAULTS, **settings}
    for key in OLT_SETTINGS_DEFAULTS:
        if key in data and data[key] is not None \
                and not same_value(effective_settings.get(key), data[key]):
            settings[key] = data[key]
            changed.append(key)
    if data.get("clear_reject_below") and effective_settings.get("reject_below_dbm") is not None:
        settings["reject_below_dbm"] = None
        changed.append("reject_below_dbm")
    if data.get("clear_max_igmp_channels") and effective_settings.get("max_igmp_channels") is not None:
        settings["max_igmp_channels"] = None
        changed.append("max_igmp_channels")
    # Mengosongkan kredensial opsional adalah perubahan koneksi:
    # job pending lama dibangun dengan kredensial itu, jadi rantai
    # sinkron dimulai ulang sama seperti mengganti kredensial.
    cleared_secret = False
    for flag, field in (("clear_cli_enable_password", "cli_enable_password"),
                        ("clear_snmp_community_rw", "snmp_community_rw")):
        if data.get(flag) and getattr(olt, SECRET_FIELDS[field]) is not None:
            setattr(olt, SECRET_FIELDS[field], None)
            changed.append(field)
            cleared_secret = True
    reconnected = reconnected or cleared_secret
    # Urutan ambang terhadap keadaan AKHIR (lama + patch): kritis harus
    # lebih negatif dari peringatan. Pasangan terbalik (mis. warn -32,
    # critical -30) membuat label kritis tidak pernah lebih parah dari
    # peringatan dan menyesatkan operator; skema per-field tidak bisa
    # melihat pasangan ini karena PATCH parsial. Pasangan yang tidak
    # disentuh patch ini dilewati: baris lama terbalik (hanya mungkin
    # dari edit manual DB, jalur ini selalu menolaknya) tidak boleh
    # memblokir PATCH no-op atau perubahan field lain (putaran 55).
    threshold_touched = {"signal_warn_dbm", "signal_critical_dbm"} & set(changed)
    if threshold_touched and \
            olt_signal_critical_dbm(settings) >= olt_signal_warn_dbm(settings):
        raise ValidationAppError(
            "Ambang kritis harus lebih rendah (lebih negatif) dari ambang peringatan")
    if not changed:
        await db.rollback()
        await _refresh_actor(db, user)
        await db.refresh(olt)
        return _settings_out(olt)
    olt.settings = settings
    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        if is_unique_violation(exc):
            raise ConflictError("Host dan port CLI sudah dipakai OLT aktif lain") from exc
        raise
    await log_activity(db, action="olt.settings_update", entity_type="olt",
                       entity_id=str(olt_id), success=True, user_id=user.id,
                       olt_id=olt_id, after={"changed": sorted(set(changed))})
    if reconnected and olt.is_active:
        # Job pending lama dibangun untuk perangkat lama; batalkan supaya
        # tidak berjalan ke host baru, lalu mulai rantai sinkron yang sama
        # seperti jalur update_olt.
        await job_repo.cancel_pending_for_olt(db, olt.id)
        await olt_onboarding.cancel_chain(db, olt.id, reason="reconnect")
        await olt_onboarding.start_chain(db, olt.id, trigger="reconnect",
                                         created_by=user.id)
    await db.commit()
    return _settings_out(olt)


async def get_advanced_settings(db: AsyncSession) -> dict:
    from sqlalchemy import select

    from app.models.setting import Setting

    rows = (await db.execute(
        select(Setting).where(Setting.key == ADVANCED_KEY))).scalars()
    row = next(iter(rows), None)
    stored = row.value if row is not None and isinstance(row.value, dict) else {}
    return {**ADVANCED_DEFAULTS, **stored}


async def advanced_settings_out(db: AsyncSession) -> AdvancedSettingsOut:
    return AdvancedSettingsOut(**await get_advanced_settings(db))


async def update_advanced_settings(db: AsyncSession, body: AdvancedSettingsUpdate,
                                   user: User) -> AdvancedSettingsOut:
    from app.models.setting import Setting

    # Kunci advisory per kunci setting (D7): baca-ubah-tulis dua
    # request bersamaan tidak saling menimpa kunci yang berbeda, dan
    # balapan buat-baris-pertama tidak meledak unique 500.
    bind = getattr(db, "bind", None)
    if getattr(getattr(bind, "dialect", None), "name", None) == "postgresql":
        from sqlalchemy import text as _text

        await db.execute(
            _text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
            {"key": f"nexfiber:setting:{ADVANCED_KEY}"})
    current = await get_advanced_settings(db)
    data = body.model_dump(exclude_unset=True)
    interval_keys = {"polling_status_seconds", "polling_metadata_seconds",
                     "polling_optical_seconds",
                     "polling_unconfigured_seconds", "traffic_sample_minutes",
                     "auto_save_config_minutes"}
    changed = {k: v for k, v in data.items()
               if v is not None and not same_value(current.get(k), v)}
    if not changed:
        await db.rollback()
        await _refresh_actor(db, user)
        return AdvancedSettingsOut(**current, requires_worker_restart=False)
    restart = any(k in changed for k in interval_keys)
    current.update(changed)

    from sqlalchemy.dialects.postgresql import insert as _pg_insert

    stmt = _pg_insert(Setting).values(
        key=ADVANCED_KEY, value=current, updated_by=user.id,
        description="Pengaturan lanjutan: interval polling dan otomatisasi",
    ).on_conflict_do_update(
        index_elements=[Setting.key],
        set_={"value": current, "updated_by": user.id})
    await db.execute(stmt)
    await log_activity(db, action="settings.advanced_update", entity_type="setting",
                       entity_id=ADVANCED_KEY, success=True, user_id=user.id,
                       after={"changed": sorted(changed)})
    await db.commit()
    return AdvancedSettingsOut(**current, requires_worker_restart=restart)
