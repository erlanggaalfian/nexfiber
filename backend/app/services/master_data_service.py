"""Zone / ONU type / Splitter CRUD (PRD 3.4.10–3.4.11). No OLT contact, so no jobs here.

Scope rules, enforced per endpoint via the service:
  * zones + splitters: owner-scoped (`rbac.owner_of`), Superadmin sees everything;
  * onu_types: global catalog, written by Superadmin only, read by everyone.
"""

import re
from types import SimpleNamespace

from sqlalchemy import case, func, or_, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import (
    ConflictError,
    NotFoundError,
    ValidationAppError,
    is_fk_violation,
    is_unique_violation,
)
from app.core.changes import changed_after, effective_changes
from app.core.like import clean_search_term
from app.core.profile_name import clean_profile_name
from app.core.payload_int import payload_id, safe_float
from app.core.rbac import (
    SUPERADMIN,
    owner_of,
    owner_scope_id,
    require_manager,
    require_superadmin,
    scope_olt_ids,
)
from app.models.olt import Olt, PonPort
from app.models.onu import Onu
from app.models.onu_preset import OnuPreset
from app.models.onu_type import OnuType
from app.models.speed_profile import SpeedProfile
from app.models.splitter import Splitter
from app.models.user import User
from app.models.vlan import Vlan
from app.models.zone import Zone
from app.repositories import master_data_repo as repo, olt_repo
from app.repositories.activity_log_repo import log_activity
from app.schemas.base import check_coordinate_pair
from app.schemas.master_data import (
    OnuPresetCreate,
    OnuPresetOut,
    OnuPresetPatch,
    OnuTypeCreate,
    OnuTypeOut,
    OnuTypeUpdate,
    SplitterCreate,
    SplitterDetail,
    SplitterOnu,
    SplitterOut,
    SplitterUpdate,
    ZoneCreate,
    ZoneOut,
    ZoneUpdate,
)

RATIO_CAPACITY = {"1:2": 2, "1:4": 4, "1:8": 8, "1:16": 16, "1:32": 32, "1:64": 64}


def _writer_owner(user: User) -> int:
    """Owner an Admin/Superadmin writes as.

    Gerbang peran di service (putaran 121): docstring lama
    menyerahkan penolakan peran user ke router, tetapi service
    adalah gerbang terakhir (pola putaran 115) — pemanggil
    non-router berperan user sebelumnya menulis zone/preset
    atas nama owner Admin-nya.
    """
    require_manager(user)
    return user.id if user.role == SUPERADMIN else (owner_of(user) or user.id)


async def _save(db: AsyncSession, obj, *, action: str, entity: str, user: User,
                after: dict | None = None):
    db.add(obj)
    try:
        await db.flush()
    except IntegrityError as exc:
        # Race duplikat / FK yang lolos cek aplikasi harus jadi 409, bukan 500,
        # dan sesi harus di-rollback sebelum dipakai lagi. SQLSTATE lain
        # (NOT NULL/CHECK) adalah bug skema: naik apa adanya, bukan
        # disamarkan jadi "duplikat".
        await db.rollback()
        if is_unique_violation(exc) or is_fk_violation(exc):
            raise ConflictError("Data conflicts with existing data (duplicate)") from exc
        raise
    await log_activity(db, action=action, entity_type=entity, entity_id=str(obj.id),
                       success=True, user_id=user.id, after=after)
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        if is_unique_violation(exc) or is_fk_violation(exc):
            raise ConflictError("Data conflicts with existing data (duplicate)") from exc
        raise
    await db.refresh(obj)
    return obj


def _clean_name(name: str | None) -> str | None:
    return name.strip() if name else name


def _clean_zone_name(name: str) -> str:
    """Nama zone dinormalisasi seperti `get_or_create_zone` (spasi dirapatkan,
    `_` dianggap spasi), supaya "Jakarta ", "Jakarta", dan "Kecamatan_Selogiri"
    vs "Kecamatan Selogiri" tidak jadi baris ganda."""
    return " ".join(name.replace("_", " ").split())


def _require_zone_name(name) -> str:
    """Nama zone hasil normalisasi wajib tidak kosong (putaran 115):
    "___" lolos skema (bukan kosong sesudah strip tepi) tetapi
    normalisasi underscore-menjadi-spasi mengosongkannya, dan baris
    zone tanpa nama tersimpan diam-diam."""
    if not isinstance(name, str):
        raise ValidationAppError("Zone name is required")
    cleaned = _clean_zone_name(name)
    if not cleaned:
        raise ValidationAppError("Zone name is required")
    if len(cleaned) > 100 or any(
            ord(c) < 32 or ord(c) == 127 for c in cleaned):
        # Kolom name String(100): nama lebih panjang sebelumnya
        # meledak DataError 500 dan karakter kontrol tersimpan,
        # padahal skema router menolak keduanya.
        raise ValidationAppError("Zone name must be at most 100 characters")
    return cleaned


def _clean_optional_text(value, label: str, max_len: int) -> str | None:
    """Teks opsional master: None sah (pengosongan), bukan teks /
    kontrol / melebihi kolom ditolak 422 sebelum flush; spasi tepi
    dipangkas dan kosong menjadi None seperti skema router."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValidationAppError(f"{label} must be text")
    cleaned = value.strip()
    if any(ord(c) < 32 or ord(c) == 127 for c in cleaned):
        raise ValidationAppError(f"{label} contains control characters")
    if len(cleaned) > max_len:
        raise ValidationAppError(f"{label} must be at most {max_len} characters")
    return cleaned or None


def _apply(obj, values: dict) -> None:
    for field, value in values.items():
        setattr(obj, field, value)


# --- zones -------------------------------------------------------------------

def _zone_out(zone: Zone, splitters: int, onus: int) -> ZoneOut:
    return ZoneOut(
        id=zone.id, owner_id=zone.owner_id, name=zone.name, external_id=zone.external_id,
        latitude=zone.latitude, longitude=zone.longitude,
        splitter_count=splitters, onu_count=onus,
    )


async def list_zones(db: AsyncSession, user: User, q: str | None) -> list[ZoneOut]:
    rows = await repo.list_zones(db, owner_scope_id(user), clean_search_term(q))
    return [_zone_out(*r) for r in rows]


async def get_zone(db: AsyncSession, zone_id: int, user: User) -> ZoneOut:
    zone_id = payload_id(zone_id, "zone_id")
    row = await repo.get_zone_row(db, zone_id, owner_scope_id(user))
    if row is None:
        raise NotFoundError(f"Zone {zone_id} not found")
    return _zone_out(*row)


async def _zone_for_write(db: AsyncSession, zone_id: int, user: User) -> Zone:
    zone_id = payload_id(zone_id, "zone_id")
    zone = await db.get(Zone, zone_id)
    owner = owner_scope_id(user)
    if zone is None or (owner is not None and zone.owner_id != owner):
        raise NotFoundError(f"Zone {zone_id} not found")
    return zone


async def create_zone(db: AsyncSession, body: ZoneCreate, user: User) -> ZoneOut:
    owner_id = _writer_owner(user)
    name = _require_zone_name(body.name)
    external_id = _clean_optional_text(body.external_id, "ID eksternal", 50)
    try:
        check_coordinate_pair(body.latitude, body.longitude)
    except ValueError as exc:
        raise ValidationAppError(str(exc)) from exc
    if await repo.zone_name_taken(db, owner_id, name, None):
        raise ConflictError(f"Zone '{name}' already exists")
    data = body.model_dump()
    data["name"] = name
    data["external_id"] = external_id
    zone = Zone(owner_id=owner_id, **data)
    await _save(db, zone, action="zone.create", entity="zone", user=user,
                after={**body.model_dump(mode="json"), "name": name})
    return await get_zone(db, zone.id, user)


async def update_zone(db: AsyncSession, zone_id: int, body: ZoneUpdate, user: User) -> ZoneOut:
    # Gerbang peran service cermin router manager (putaran 121).
    require_manager(user)
    zone = await _zone_for_write(db, zone_id, user)
    values = body.model_dump(exclude_unset=True)
    # Pasangan koordinat terhadap keadaan akhir PATCH (pola sama
    # dengan cek kapasitas splitter di bawah).
    try:
        check_coordinate_pair(values.get("latitude", zone.latitude),
                              values.get("longitude", zone.longitude))
    except ValueError as exc:
        raise ValidationAppError(str(exc)) from exc
    if "external_id" in values:
        values["external_id"] = _clean_optional_text(
            values["external_id"], "ID eksternal", 50)
    name = values.get("name")
    if "name" in values:
        # Nama yang menjadi kosong sesudah normalisasi ("___")
        # ditolak, bukan diterapkan sebagai pengosongan nama zone
        # yang sudah ada (putaran 115).
        values["name"] = _require_zone_name(name)
        name = values["name"]
    if name and await repo.zone_name_taken(db, zone.owner_id, name, zone.id):
        raise ConflictError(f"Zone '{name}' already exists")
    # PATCH tanpa perubahan efektif (body kosong / nilai sama) tidak
    # menulis log "zone.update": Log tidak boleh mengklaim perubahan
    # yang tidak terjadi.
    changed = effective_changes(zone, values)
    if not changed:
        return await get_zone(db, zone.id, user)
    _apply(zone, changed)
    await _save(db, zone, action="zone.update", entity="zone", user=user,
                after=changed_after(body.model_dump(exclude_unset=True, mode="json"), changed))
    return await get_zone(db, zone.id, user)


async def require_zone(db: AsyncSession, zone_id: int, user: User) -> Zone:
    """Zone terlihat pemanggil, tanpa hitungan daftar.

    Validasi rujukan jalur tulis ONU (edit info) hanya butuh
    keberadaan + scope pemilik; get_zone ikut membayar agregasi
    hitungan splitter/ONU per baris yang tidak pernah dibaca
    pemanggil validasi. Pesan dan scope sama persis dengan
    get_zone/_zone_for_write.
    """
    return await _zone_for_write(db, zone_id, user)


async def require_splitter(db: AsyncSession, splitter_id: int,
                           user: User) -> Splitter:
    """Splitter terlihat pemanggil, tanpa daftar ONU-nya.

    Pasangan require_zone: get_splitter ikut memuat seluruh ONU
    terpasang splitter (baris tak terbatas sebesar kapasitas
    splitter) hanya untuk membuktikan splitter itu ada dan
    terlihat. Scope dan pesan sama persis dengan get_splitter.
    """
    splitter_id = payload_id(splitter_id, "splitter_id")
    row = await repo.get_splitter_row(db, splitter_id, owner_scope_id(user),
                              scope_olt_ids(user))
    if row is None:
        raise NotFoundError(f"Splitter {splitter_id} not found")
    return row[0]


async def delete_zone(db: AsyncSession, zone_id: int, user: User) -> None:
    # Gerbang peran service cermin router manager (putaran 121).
    require_manager(user)
    zone = await _zone_for_write(db, zone_id, user)
    # Id kanonis dari baris terverifikasi: probe pemakaian dan
    # detach di bawah tidak memakai zone_id mentah pemanggil
    # (putaran 154, pola delete_splitter/delete_onu_type).
    zone_id = zone.id
    # Tiga probe pemakaian dalam satu UNION ALL berlabel
    # (putaran 99 E): bentuk lama membayar sampai tiga round
    # trip berurutan per hapus zone. Pesan gabungannya sama.
    used = await repo.usage_hits(db, [
        ("splitter", select(func.count()).select_from(Splitter)
         .where(Splitter.zone_id == zone_id)),
        ("preset", select(func.count()).select_from(OnuPreset)
         .where(OnuPreset.zone_id == zone_id)),
        ("onu", select(func.count()).select_from(Onu)
         .where(Onu.zone_id == zone_id, Onu.deleted_at.is_(None))),
    ])
    if used:
        raise ConflictError("Zone is still used by a splitter/ONU/preset; move them first")
    detached = await repo.detach_deleted_onu_refs(db, Onu.zone_id, zone_id)
    try:
        await db.delete(zone)
        await log_activity(db, action="zone.delete", after=({"detached_deleted_onu_refs": detached} if detached else None), entity_type="zone", entity_id=str(zone.id),
                           success=True, user_id=user.id)
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        if is_fk_violation(exc) or is_unique_violation(exc):
            raise ConflictError("Zone is still in use and cannot be deleted") from exc
        raise


# --- onu types ---------------------------------------------------------------

def _onu_type_out(t: OnuType, onus: int) -> OnuTypeOut:
    return OnuTypeOut(**{f: getattr(t, f) for f in OnuTypeOut.model_fields if f != "onu_count"},
                      onu_count=onus)


async def list_onu_types(db: AsyncSession, q: str | None, active_only: bool,
                         user: User | None = None) -> list[OnuTypeOut]:
    if not isinstance(active_only, bool):
        # String "false" truthy sebelumnya menyaring aktif diam-diam.
        raise ValidationAppError("active_only must be true or false")
    # onu_count ter-scope pemanggil (putaran 211): user None
    # hanya jalur internal Superadmin (create/update), yang
    # memang berhak atas total armada.
    scope = scope_olt_ids(user) if user is not None else None
    return [_onu_type_out(*r) for r in await repo.list_onu_types(
        db, clean_search_term(q), active_only, scope)]


async def get_onu_type(db: AsyncSession, type_id: int,
                       user: User | None = None) -> OnuTypeOut:
    type_id = payload_id(type_id, "type_id")
    scope = scope_olt_ids(user) if user is not None else None
    row = await repo.get_onu_type_row(db, type_id, scope)
    if row is None:
        raise NotFoundError(f"ONU type {type_id} not found")
    return _onu_type_out(*row)


def _validate_onu_type_values(values: dict) -> None:
    """Gerbang terakhir service katalog tipe ONU (putaran 115).

    Skema router membatasi token nama CLI, rentang port 0..32, dan
    enum; pemanggil non-router sebelumnya bisa menyimpan
    eth_ports 999/True, enum asing menjadi DataError mentah, dan
    nama spasi saja lewat fallback `_clean_name(...) or body.name`.
    """
    from app.core.payload_int import payload_int
    from app.core.serial import CLI_TOKEN_PATTERN
    from app.schemas.master_data import CAPABILITIES, PON_TYPES

    if "name" in values:
        name = values["name"]
        if not isinstance(name, str) or not re.fullmatch(
                CLI_TOKEN_PATTERN, name.strip())\
                or len(name.strip()) > 50\
                or name.strip().endswith("-"):
            # Akhiran "-" adalah fragmen nama terpotong wrap
            # perangkat (skema clean_onu_type_name menolaknya):
            # tersimpan, perintah `onu N type FIBERHOME-` gagal di
            # perangkat.
            raise ValidationAppError(
                "ONU type name must be a CLI token of 1-50 characters")
        values["name"] = name.strip()
    if "pon_type" in values and not (
            isinstance(values["pon_type"], str)
            and re.fullmatch(PON_TYPES, values["pon_type"])):
        raise ValidationAppError("Unknown PON type")
    if "capability" in values and not (
            isinstance(values["capability"], str)
            and re.fullmatch(CAPABILITIES, values["capability"])):
        raise ValidationAppError("Unknown ONU type capability")
    for field in ("eth_ports", "wifi_ssids", "voip_ports"):
        if field in values:
            # None eksplisit sebelumnya lolos guard lalu meledak
            # IntegrityError NOT NULL mentah; kolomnya tidak nullable.
            values[field] = payload_int(values[field], field, 0, 32)
    for field in ("catv", "allow_custom_profiles", "is_active"):
        if field in values and not isinstance(values[field], bool):
            raise ValidationAppError(f"{field} must be true or false")


async def create_onu_type(db: AsyncSession, body: OnuTypeCreate, user: User) -> OnuTypeOut:
    # Gerbang peran service cermin router superadmin (putaran
    # 115): katalog global hanya ditulis Superadmin (PRD 3.7).
    require_superadmin(user)
    data = body.model_dump()
    _validate_onu_type_values(data)
    name = data["name"]
    if await repo.onu_type_name_taken(db, name, None):
        raise ConflictError(f"ONU type '{name}' already exists")
    onu_type = OnuType(**data)
    await _save(db, onu_type, action="onu_type.create", entity="onu_type", user=user,
                after={**body.model_dump(mode="json"), "name": name})
    return await get_onu_type(db, onu_type.id)


async def update_onu_type(db: AsyncSession, type_id: int, body: OnuTypeUpdate,
                          user: User) -> OnuTypeOut:
    require_superadmin(user)
    type_id = payload_id(type_id, "type_id")
    # Kunci baris FOR UPDATE sejak baca tulis (pola update_vlan):
    # cek pemakaian untuk ganti nama di bawah dan UPDATE-nya harus
    # atomik terhadap authorize yang mengikat tipe ini (jalur itu
    # membaca baris yang sama FOR SHARE sampai commit sisipan
    # ONU). Tanpa kunci, cek pemakaian membaca keadaan sebelum
    # sisipan authorize commit lalu nama berpindah di bawah ONU
    # yang baru terikat. Kunci yang sama menutup balapan hapus:
    # bacaan terkunci sesudah hapus bersamaan menjawab None
    # (404), bukan UPDATE atas baris terhapus.
    onu_type = await db.scalar(
        select(OnuType).where(OnuType.id == type_id)
        .with_for_update()
        .execution_options(populate_existing=True))
    if onu_type is None:
        raise NotFoundError(f"ONU type {type_id} not found")
    values = body.model_dump(exclude_unset=True)
    _validate_onu_type_values(values)
    name = values.get("name")
    if name and await repo.onu_type_name_taken(db, name, type_id):
        raise ConflictError(f"ONU type '{name}' already exists")
    if name and name.lower() != onu_type.name.lower():
        # Ganti nama tipe yang masih dirujuk ditolak, sejajar
        # guard hapus/nonaktif di bawah (putaran 208 A): nama
        # katalog adalah string tipe yang dikirim ke perangkat
        # saat authorize (resolved_type = catalog.name) dan kunci
        # pencocokan sinkron inventaris (get_or_create_onu_type
        # mencari per nama dari tipe yang dilaporkan perangkat).
        # Mengganti nama baris yang dipakai ONU membuat sinkron
        # berikutnya tidak menemukan nama perangkatnya lagi,
        # membuat baris katalog baru berlayout generik, dan
        # memindahkan seluruh ONU ke baris itu; preset yang
        # menunjuk baris lama sesudah itu mengotorisasi dengan
        # nama tipe yang tidak dikenal perangkat. Perubahan
        # huruf besar/kecil saja tidak mengubah identitas
        # (pencocokan sinkron case-insensitive) dan tetap sah.
        used = await repo.usage_hits(db, [
            ("onu", select(func.count()).select_from(Onu)
             .where(Onu.onu_type_id == type_id, Onu.deleted_at.is_(None))),
            ("preset", select(func.count()).select_from(OnuPreset)
             .where(OnuPreset.onu_type_id == type_id)),
        ])
        if "onu" in used:
            raise ConflictError(
                "ONU type is still used by an ONU and cannot be renamed; "
                "the type name follows the type reported by the device")
        if "preset" in used:
            raise ConflictError(
                "ONU type is still used by a preset and cannot be renamed")
    if values.get("is_active") is False and onu_type.is_active is not False:
        # Penonaktifan sama seperti penghapusan bagi preset perujuk:
        # preset menunjuk tipe nonaktif tidak akan pernah cocok di
        # authorize. Tolak 409, sama dengan guard delete.
        if await repo.count_rows(db, OnuPreset, OnuPreset.onu_type_id == type_id):
            raise ConflictError(
                "ONU type is still used by a preset and cannot be disabled")
    changed = effective_changes(onu_type, values)
    if not changed:
        return await get_onu_type(db, type_id)
    _apply(onu_type, changed)
    await _save(db, onu_type, action="onu_type.update", entity="onu_type", user=user,
                after=changed_after(body.model_dump(exclude_unset=True, mode="json"), changed))
    return await get_onu_type(db, type_id)


async def delete_onu_type(db: AsyncSession, type_id: int, user: User) -> None:
    require_superadmin(user)
    type_id = payload_id(type_id, "type_id")
    onu_type = await db.get(OnuType, type_id)
    if onu_type is None:
        raise NotFoundError(f"ONU type {type_id} not found")
    # Dua probe pemakaian satu UNION ALL; urutan penilaian
    # pesannya tetap ONU dulu lalu preset (putaran 99 E).
    used = await repo.usage_hits(db, [
        ("onu", select(func.count()).select_from(Onu)
         .where(Onu.onu_type_id == type_id, Onu.deleted_at.is_(None))),
        ("preset", select(func.count()).select_from(OnuPreset)
         .where(OnuPreset.onu_type_id == type_id)),
    ])
    if "onu" in used:
        raise ConflictError("ONU type is still used by an ONU and cannot be deleted")
    if "preset" in used:
        raise ConflictError("ONU type is still used by a preset and cannot be deleted")
    detached = await repo.detach_deleted_onu_refs(db, Onu.onu_type_id, type_id)
    try:
        await db.delete(onu_type)
        await log_activity(db, action="onu_type.delete", after=({"detached_deleted_onu_refs": detached} if detached else None), entity_type="onu_type",
                           entity_id=str(type_id), success=True, user_id=user.id)
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        if is_fk_violation(exc) or is_unique_violation(exc):
            raise ConflictError("ONU type is still in use and cannot be deleted") from exc
        raise


# --- splitters ---------------------------------------------------------------

def _splitter_out(s: Splitter, zone_name: str | None, parent_name: str | None,
                  onus: int) -> SplitterOut:
    fields = {f: getattr(s, f) for f in SplitterOut.model_fields
              if f not in {"zone_name", "parent_name", "onu_count"}}
    return SplitterOut(**fields, zone_name=zone_name, parent_name=parent_name, onu_count=onus)


async def _splitter_zone_filter(db: AsyncSession, user: User,
                                zone_id: int | None) -> int | None:
    if zone_id is None:
        return None
    # Filter zone eksplisit yang tidak ada/di luar scope pemilik
    # menjawab 404, bukan daftar kosong seolah zone itu tidak
    # punya splitter (pola A1 filter olt_id daftar lain). Id
    # kanonis diteruskan ke repo (putaran 121): penilaian
    # _zone_for_write saja membuang hasil payload_id-nya,
    # sehingga string digit pemanggil non-router diteruskan
    # mentah ke perbandingan kolom bigint (putaran 151).
    zone_id = payload_id(zone_id, "zone_id")
    await _zone_for_write(db, zone_id, user)
    return zone_id


async def list_splitters(db: AsyncSession, user: User, q: str | None,
                         zone_id: int | None) -> list[SplitterOut]:
    zone_id = await _splitter_zone_filter(db, user, zone_id)
    rows = await repo.list_splitters(db, owner_scope_id(user),
                                     clean_search_term(q), zone_id,
                                     scope_olt_ids(user))
    return [_splitter_out(*r) for r in rows]


async def list_splitters_page(db: AsyncSession, user: User, q: str | None,
                              zone_id: int | None, *, limit=None,
                              offset=0) -> tuple[list[SplitterOut], int]:
    """Halaman daftar splitter + total ter-scope (B256-1).

    Splitter tumbuh ±1 per 8–16 pelanggan (520 baris produksi
    putaran 253): limit/offset opsional pola A253-4 membuka
    jalan paginasi frontend tanpa memutus kontrak dropdown
    (tanpa limit = seluruh daftar seperti sebelumnya), dan
    LIMIT/OFFSET + COUNT dijalankan repo di query. Gerbang
    paginasi service mencerminkan batas Query router untuk
    pemanggil non-router.
    """
    from app.core.pagination import require_limit, require_offset

    if limit is not None:
        limit = require_limit(limit, limit_max=1000)
    offset = require_offset(offset)
    zone_id = await _splitter_zone_filter(db, user, zone_id)
    owner = owner_scope_id(user)
    term = clean_search_term(q)
    scope = scope_olt_ids(user)
    rows = await repo.list_splitters(db, owner, term, zone_id, scope,
                                     limit=limit, offset=offset)
    total = await repo.count_splitters(db, owner, term, zone_id, scope)
    return [_splitter_out(*r) for r in rows], total


async def get_splitter(db: AsyncSession, splitter_id: int, user: User) -> SplitterDetail:
    splitter_id = payload_id(splitter_id, "splitter_id")
    row = await repo.get_splitter_row(db, splitter_id, owner_scope_id(user),
                              scope_olt_ids(user))
    if row is None:
        raise NotFoundError(f"Splitter {splitter_id} not found")
    onus = await repo.splitter_onus(db, splitter_id, scope_olt_ids(user))
    return SplitterDetail(
        **_splitter_out(*row).model_dump(),
        onus=[SplitterOnu(id=o.id, serial_number=o.serial_number, name=o.name,
                          customer_name=o.customer_name, splitter_port=o.splitter_port)
              for o in onus],
    )


async def _check_refs(db: AsyncSession, values: dict, user: User, splitter_id: int | None,
                      current: Splitter | None = None) -> None:
    """Zone must be in scope; parent/OLT/PON must exist and stay consistent.

    Validasi memakai keadaan AKHIR (nilai lama + patch), bukan hanya field yang
    ikut di-patch: PATCH {"pon_port_id": PON milik OLT B} pada splitter OLT A
    dulu lolos karena `olt_id` tidak dikirim, dan PATCH {"olt_id": B} pada
    splitter dengan PON milik OLT A tidak dicek sama sekali. Pengecualian: pada
    update, invariant induk/OLT-PON hanya ditegakkan bila field terkait ikut
    di-patch — supaya baris lama (legacy) yang belum memenuhi invariant tetap
    bisa diedit field lain tanpa dipaksa memperbaiki relasi lama.
    """
    eff = {}
    if current is not None:
        eff = {"zone_id": current.zone_id, "parent_id": current.parent_id,
               "olt_id": current.olt_id, "pon_port_id": current.pon_port_id}
    eff.update(values)
    touched = set(values) if current is not None else None
    # Kunci baris splitter ini (dan calon induknya) terurut id
    # sebelum cek relasi apa pun (putaran 274): bentuk lama hanya
    # mengunci di blok induk, jadi pindah zone/OLT/PON splitter
    # tanpa induk berjalan tanpa kunci dan balapan dengan
    # pembuatan preset yang mengunci baris ini FOR SHARE —
    # preset lolos validasi zone lama, pindah zone membaca
    # daftar preset sebelum preset insert, keduanya commit
    # sebagai pasangan (zone, splitter) yang tidak koheren.
    # Satu statement terurut menutup balapan siklus dua arah
    # (A induk B, B induk A) tanpa deadlock.
    if splitter_id is not None and touched is not None and touched & {
            "zone_id", "parent_id", "olt_id", "pon_port_id"}:
        bind = getattr(db, "bind", None)
        if getattr(getattr(bind, "dialect", None), "name", None) == "postgresql":
            lock_ids = {splitter_id}
            if eff.get("parent_id") is not None:
                lock_ids.add(eff["parent_id"])
            await db.execute(select(Splitter.id).where(
                Splitter.id.in_(lock_ids)
            ).order_by(Splitter.id).with_for_update())
    if eff.get("zone_id") is not None:
        await _zone_for_write(db, eff["zone_id"], user)
    parent_id = eff.get("parent_id")
    if parent_id is not None and (touched is None or touched & {
            "parent_id", "zone_id", "olt_id", "pon_port_id"}):
        if parent_id == splitter_id:
            raise ValidationAppError("A splitter cannot be its own parent")
        # Kedua baris sudah terkunci terurut id di awal fungsi
        # (putaran 274): dua update berlawanan (A induk B, B
        # induk A) terserialisasi, yang kedua membaca keadaan
        # sesudah commit pertama.
        parent = await repo.get_splitter_row(db, parent_id, owner_scope_id(user),
                              scope_olt_ids(user))
        if parent is None:
            raise NotFoundError(f"Parent splitter {parent_id} not found")
        parent_obj: Splitter = parent[0]
        # Invariant produk (label UI "Induk (ODC)"): induk harus ODC dan satu zone
        # dengan splitter ini. Dulu ODP atau splitter zona lain bisa jadi induk.
        if parent_obj.type != "odc":
            raise ValidationAppError("Parent splitter must be of type ODC")
        if eff.get("zone_id") is not None and parent_obj.zone_id != eff["zone_id"]:
            raise ValidationAppError("Parent splitter must be in the same zone as this splitter")
        # Induk adalah umpan fisik turunan: ODP yang terikat OLT/PON
        # lain dari induk ODC-nya mengaku diumpan jalur yang tidak
        # melewati induknya, dan akuntansi kapasitas per PON serta
        # penjaga authorize membaca pohon itu apa adanya. Sisi yang
        # belum terikat (None) tidak punya pasangan yang dilanggar
        # (putaran 274).
        if parent_obj.olt_id is not None and eff.get("olt_id") is not None\
                and parent_obj.olt_id != eff["olt_id"]:
            raise ValidationAppError(
                "Parent splitter is bound to a different OLT; "
                "a child splitter must use its parent's OLT")
        if parent_obj.pon_port_id is not None\
                and eff.get("pon_port_id") is not None\
                and parent_obj.pon_port_id != eff["pon_port_id"]:
            raise ValidationAppError(
                "Parent splitter is bound to a different PON port; "
                "a child splitter must use its parent's PON port")
        # Siklus tidak langsung (A induk B, lalu B induk A) juga harus ditolak:
        # telusuri rantai induk calon induk; kalau sampai ke splitter yang diubah,
        # itu siklus. Untuk splitter baru (splitter_id None) tidak mungkin ada siklus.
        if splitter_id is not None:
            seen = set()
            current_obj = parent_obj
            while current_obj is not None and current_obj.parent_id is not None\
                    and current_obj.id not in seen:
                if current_obj.parent_id == splitter_id:
                    raise ValidationAppError(
                        "Parent splitter forms a cycle (its parent is a descendant of this splitter)")
                seen.add(current_obj.id)
                current_obj = await db.get(Splitter, current_obj.parent_id)
    scope = scope_olt_ids(user)
    olt_id = eff.get("olt_id")
    if olt_id is not None and (touched is None or touched & {"olt_id", "pon_port_id"}):
        # exists_active memfilter deleted_at; scope memastikan OLT milik tenant lain
        # tidak bisa ditautkan (dulu hanya db.get, tanpa scope dan tanpa deleted_at).
        if not await olt_repo.exists_active(db, olt_id, scope):
            raise NotFoundError(f"OLT {olt_id} not found or out of scope")
    pon_port_id = eff.get("pon_port_id")
    if pon_port_id is not None and (touched is None or touched & {"olt_id", "pon_port_id"}):
        pon = await db.get(PonPort, pon_port_id)
        if pon is None:
            raise NotFoundError(f"PON port {pon_port_id} not found")
        if olt_id is None:
            # PON selalu milik satu OLT: splitter ber-PON tanpa OLT
            # adalah keadaan tak konsisten (daftar ter-scope OLT
            # menyembunyikannya, pemindahan ONU membacanya sebagai
            # tanpa OLT). Tolak jujur, jangan menebak OLT-nya.
            raise ValidationAppError(
                "PON port must include its owning OLT")
        if pon.olt_id != olt_id:
            raise ValidationAppError("PON port does not belong to the selected OLT")
        if not await olt_repo.exists_active(db, pon.olt_id, scope):
            raise NotFoundError("PON port's owning OLT not found or out of scope")
    # Cermin arah sebaliknya (putaran 274): memindah ikatan
    # OLT/PON splitter ini meninggalkan turunan terikat OLT/PON
    # lama, pasangan yang blok induk di atas tolak dari sisi
    # turunan. Turunan yang belum terikat tidak menghalangi;
    # pelepasan ikatan (eff None) juga tidak, karena sisi induk
    # yang kosong tidak punya pasangan yang dilanggar.
    if splitter_id is not None and touched is not None\
            and touched & {"olt_id", "pon_port_id"}:
        child_mismatch = []
        if olt_id is not None:
            child_mismatch.append(
                Splitter.olt_id.is_not(None) & (Splitter.olt_id != olt_id))
        if pon_port_id is not None:
            child_mismatch.append(
                Splitter.pon_port_id.is_not(None)
                & (Splitter.pon_port_id != pon_port_id))
        if child_mismatch:
            child_conflict = await db.scalar(
                select(Splitter.id).where(
                    Splitter.parent_id == splitter_id,
                    or_(*child_mismatch)).limit(1))
            if child_conflict is not None:
                raise ConflictError(
                    "Splitter still has descendants bound to the old "
                    "OLT/PON; move its descendants first before moving "
                    "the parent OLT/PON")


def _canonical_splitter_code(code) -> str | None:
    """Kode splitter manual dikanonikkan seperti kode hasil sinkron
    (putaran 115): bentuk ODP menjadi huruf besar ber-dash lewat
    split_odp_name, kode bebas lain menjadi huruf besar. Tanpa ini
    `wng-01b0101` dan `WNG-01B0101` tersimpan sebagai dua master
    ODP yang sama karena indeks unik membandingkan code apa adanya.
    """
    if code is None:
        return None
    if not isinstance(code, str):
        raise ValidationAppError("Splitter code must be text")
    cleaned = code.strip()
    if not cleaned:
        return None
    if len(cleaned) > 50 or any(
            ord(c) < 32 or ord(c) == 127 for c in cleaned):
        raise ValidationAppError("Splitter code must be at most 50 characters")
    odp_code, _label = split_odp_name(cleaned)
    return odp_code or cleaned.upper()


async def _lock_splitter_identity(db: AsyncSession, keys: list[str]) -> None:
    """Kunci advisory transaksi per identitas splitter (putaran 115).

    Cek-lalu-insert identitas splitter tidak ditutup indeks unik
    pada semua bentuknya (splitter berkode tanpa OLT, varian label
    berawalan sama, nama bertepi pemisah): dua transaksi bersamaan
    sama-sama lolos cek lalu sama-sama insert. Kunci xact per kunci
    identitas menyerialkan jalur tulis identitas yang sama sampai
    commit; urutan kunci terurut supaya dua transaksi tidak
    deadlock. Sesi non-Postgres (fake tes) melewati kunci."""
    bind = getattr(db, "bind", None)
    if getattr(getattr(bind, "dialect", None), "name", None) != "postgresql":
        return
    for key in sorted(set(keys)):
        await db.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
            {"key": key})


def _splitter_identity_keys(*, code: str | None, name: str,
                            zone_id: int | None,
                            olt_id: int | None) -> list[str]:
    keys = []
    if code:
        keys.append(f"nexfiber_splitter_code:{olt_id}:{code}")
    if zone_id is not None and name:
        keys.append(
            f"nexfiber_splitter_name:{zone_id}:{_splitter_name_key(name)}")
    return keys


async def _check_splitter_name_unique(db: AsyncSession, zone_id: int | None,
                                      name: str, skip_id: int | None) -> None:
    """Splitter manual: (zone, nama ternormalisasi) tidak boleh ganda.

    Indeks unik lama hanya menutup baris ber-code; tanpa cek ini dua
    splitter manual bernama sama di zone yang sama bisa dibuat dan
    pencocokan sinkron dari nama bisa memilih baris yang salah.
    Kunci nama memakai _splitter_name_key satu definisi (putaran
    115; salinan _normalized_splitter_name yang identik dibuang).
    """
    if zone_id is None or not name:
        return
    # Hanya kolom name: zone besar bisa berisi ratusan splitter dan
    # perbandingan ternormalisasi tidak butuh entitas penuh.
    stmt = select(Splitter.name).where(Splitter.zone_id == zone_id)
    if skip_id is not None:
        stmt = stmt.where(Splitter.id != skip_id)
    target = _splitter_name_key(name)
    for other_name in (await db.execute(stmt)).scalars().all():
        if _splitter_name_key(other_name) == target:
            raise ConflictError(
                f"Splitter '{name}' already exists in this zone")


async def _check_splitter_code_unique(db: AsyncSession, code: str | None,
                                      name: str, olt_id: int | None,
                                      skip_id: int | None) -> None:
    """Identitas berkode tidak boleh ganda dalam ember OLT yang sama.

    Indeks uq_splitter_olt_code_name membandingkan code apa adanya
    dan mengecualikan olt_id NULL, jadi splitter berkode tanpa OLT
    (dan varian huruf kode sebelum kanonisasi) lolos sebagai master
    duplikat. Ember yang dinilai: olt_id yang sama persis (NULL
    adalah ember globalnya sendiri, cermin preferensi _find
    sinkron yang membedakan baris khusus-OLT dari baris global).

    Identitas label dinilai dengan _same_odp_label yang sama
    dengan sinkron (putaran 211): label berawalan (Barat vs Barat
    PDAM) adalah ODP yang sama bagi sinkron, jadi pasangan manual
    semacam itu dalam ember yang sama adalah jebakan — token
    device cocok ke keduanya, baris terpilih diganti namanya ke
    label terpanjang, dan flush sinkron menabrak indeks unik milik
    baris satunya tiap siklus. Kesetaraan kunci nama utuh lama
    meloloskan pasangan itu. Label berbeda penuh tetap master
    terpisah (keputusan pemilik 2026-12-02).
    """
    if not code:
        return
    stmt = select(Splitter.name, Splitter.olt_id).where(
        func.upper(Splitter.code) == code)
    if skip_id is not None:
        stmt = stmt.where(Splitter.id != skip_id)
    target_label = split_odp_name(name)[1]
    for other_name, other_olt in (await db.execute(stmt)).all():
        if other_olt == olt_id and _same_odp_label(
                split_odp_name(other_name)[1], target_label):
            raise ConflictError(
                f"Splitter with code '{code}' with that name already exists")


def _require_splitter_name(name) -> str:
    """Nama splitter wajib punya kunci identitas tidak kosong
    (putaran 115): nama hanya pemisah ("___", "-") sebelumnya
    tersimpan dengan kunci nama kosong sehingga pencocokan
    sinkron dan cek unik kehilangan identitasnya."""
    if not isinstance(name, str):
        raise ValidationAppError("Splitter name is required")
    cleaned = name.strip()
    if not cleaned or not _splitter_name_key(cleaned)\
            or len(cleaned) > 100 or any(
                ord(c) < 32 or ord(c) == 127 for c in cleaned):
        raise ValidationAppError(
            "Splitter name must be 1-100 characters without control characters")
    return cleaned


def _validate_splitter_text_values(values: dict) -> None:
    """Teks + attenuation splitter (putaran 139): location/notes dan
    insertion_loss_db sebelumnya diteruskan mentah ke flush, jadi
    int/melebihi kolom menjadi 500 mentah, True menjadi 1.0
    diam-diam, dan 999/-5/NaN tersimpan di kolom Numeric(5,2)."""
    if "location" in values:
        values["location"] = _clean_optional_text(
            values["location"], "Splitter location", 255)
    if "notes" in values:
        values["notes"] = _clean_optional_text(
            values["notes"], "Splitter note", 500)
    if "insertion_loss_db" in values\
            and values["insertion_loss_db"] is not None:
        from decimal import Decimal

        raw = values["insertion_loss_db"]
        if isinstance(raw, bool) or not isinstance(
                raw, (int, float, Decimal)):
            raise ValidationAppError(
                "Insertion loss must be a number from 0-99 dB")
        # safe_float: int raksasa melempar OverflowError pada
        # float() polos, bukan 422 (putaran 148).
        number = safe_float(raw)
        if number is None or number < 0 or number > 99:
            raise ValidationAppError(
                "Insertion loss must be a number from 0-99 dB")
        # Kolomnya Numeric(5,2): desimal ketiga dibulatkan
        # Postgres diam-diam (17.555 tersimpan 17.55/17.56
        # mengikuti artefak float), jadi nilai atenuasi yang
        # dijawab sukses bukan yang dikirim operator. Batas
        # yang sama dengan koordinat 6 desimal (putaran 274).
        if Decimal(repr(number)).as_tuple().exponent < -2:
            raise ValidationAppError(
                "Insertion loss must have at most 2 decimal places")
        values["insertion_loss_db"] = number


def _ratio_capacity(ratio) -> int:
    capacity = RATIO_CAPACITY.get(ratio) if isinstance(ratio, str) else None
    if capacity is None:
        raise ValidationAppError(
            "Splitter ratio must be 1:2, 1:4, 1:8, 1:16, 1:32, or 1:64")
    return capacity


async def create_splitter(db: AsyncSession, body: SplitterCreate, user: User) -> SplitterDetail:
    # Gerbang peran service cermin router manager (putaran 121).
    require_manager(user)
    values = body.model_dump()
    values["name"] = _require_splitter_name(values.get("name"))
    if values.get("type") not in ("odc", "odp"):
        raise ValidationAppError("Splitter type must be odc or odp")
    capacity = _ratio_capacity(values.get("ratio"))
    try:
        check_coordinate_pair(values.get("latitude"), values.get("longitude"))
    except ValueError as exc:
        raise ValidationAppError(str(exc)) from exc
    values["code"] = _canonical_splitter_code(values.get("code"))
    _validate_splitter_text_values(values)
    # Zone menentukan pemilik splitter (skema mewajibkannya IdInt):
    # pemanggil non-router ber-zone None sebelumnya membuat splitter
    # yatim yang tidak terlihat API sesudah commit lalu create
    # menjawab 404 atas baris yang sudah tersimpan. Id dinilai
    # payload_id supaya bool/teks tidak menyamar id 1 atau meledak
    # galat tipe di query (putaran 136).
    if values.get("zone_id") is None:
        raise ValidationAppError(
            "Splitter zone is required; the zone determines the splitter's owner")
    for field in ("zone_id", "parent_id", "olt_id", "pon_port_id"):
        if values.get(field) is not None:
            values[field] = payload_id(values[field], field)
    await _check_refs(db, values, user, None)
    # Kunci identitas sebelum cek unik: dua create bersamaan
    # identitas yang sama diserialkan sampai commit (putaran 115).
    await _lock_splitter_identity(db, _splitter_identity_keys(
        code=values.get("code"), name=values.get("name") or "",
        zone_id=values.get("zone_id"), olt_id=values.get("olt_id")))
    await _check_splitter_name_unique(db, values.get("zone_id"),
                                      values.get("name") or "", None)
    await _check_splitter_code_unique(db, values.get("code"),
                                      values.get("name") or "",
                                      values.get("olt_id"), None)
    splitter = Splitter(**values, capacity=capacity)
    await _save(db, splitter, action="splitter.create", entity="splitter", user=user,
                after=body.model_dump(mode="json"))
    return await get_splitter(db, splitter.id, user)


async def update_splitter(db: AsyncSession, splitter_id: int, body: SplitterUpdate,
                          user: User) -> SplitterDetail:
    # Gerbang peran service cermin router manager (putaran 121).
    require_manager(user)
    splitter_id = payload_id(splitter_id, "splitter_id")
    row = await repo.get_splitter_row(db, splitter_id, owner_scope_id(user),
                              scope_olt_ids(user))
    if row is None:
        raise NotFoundError(f"Splitter {splitter_id} not found")
    splitter: Splitter = row[0]
    # Kunci baris splitter selama cek invariant + tulis (D5):
    # pon_change_zone mengunci baris yang sama sebelum mengubah zone
    # ONU massal, jadi pasangan zone splitter-ONU tidak balapan.
    bind = getattr(db, "bind", None)
    if getattr(getattr(bind, "dialect", None), "name", None) == "postgresql":
        await db.scalar(select(Splitter.id).where(
            Splitter.id == splitter_id).with_for_update())
    values = body.model_dump(exclude_unset=True)
    if "name" in values:
        values["name"] = _require_splitter_name(values["name"])
    if "type" in values and values["type"] not in ("odc", "odp"):
        raise ValidationAppError("Splitter type must be odc or odp")
    if "ratio" in values:
        _ratio_capacity(values["ratio"])
    # Zone tidak boleh dikosongkan lewat PATCH: zone menentukan pemilik splitter,
    # dan splitter tanpa zone menjadi tidak terlihat API (inner join ke Zone).
    if "zone_id" in values and values["zone_id"] is None:
        raise ValidationAppError("Splitter zone cannot be cleared")
    # Splitter tanpa zone (auto-provision) terlihat pemiliknya hanya
    # lewat olt_id dalam scope (owned_splitter): mengosongkan olt_id
    # selagi zone efektif tetap kosong mencabut satu-satunya jangkar
    # visibilitasnya. Bentuk lama menerima PATCH itu, commit, lalu
    # baca-balik akhir menjawab 404 atas splitter yang masih ditempeli
    # ONU dan tidak bisa lagi dikelola/dihapus pemiliknya (putaran
    # 217). Isi zone pada PATCH yang sama tetap boleh melepas OLT.
    if "olt_id" in values and values["olt_id"] is None\
            and values.get("zone_id", splitter.zone_id) is None:
        raise ValidationAppError(
            "OLT of a splitter without a zone cannot be cleared; "
            "a splitter without a zone is visible through its OLT; set its zone first")
    # Id patch dinilai payload_id sebelum _check_refs (putaran 136):
    # parent/olt/pon mentah sebelumnya masuk query apa adanya.
    for field in ("zone_id", "parent_id", "olt_id", "pon_port_id"):
        if values.get(field) is not None:
            values[field] = payload_id(values[field], field)
    try:
        check_coordinate_pair(values.get("latitude", splitter.latitude),
                              values.get("longitude", splitter.longitude))
    except ValueError as exc:
        raise ValidationAppError(str(exc)) from exc
    if "code" in values:
        values["code"] = _canonical_splitter_code(values["code"])
    _validate_splitter_text_values(values)
    await _check_refs(db, values, user, splitter_id, current=splitter)
    if {"name", "zone_id", "code", "olt_id"} & values.keys():
        # Identitas akhir dikunci lalu dinilai uniknya (putaran 115):
        # perubahan code/olt_id sebelumnya tidak melewati cek unik
        # nama sama sekali, dan balapan dua PATCH/create identitas
        # yang sama tidak diserialkan.
        eff_code = values.get("code", splitter.code)
        eff_name = values.get("name", splitter.name)
        eff_zone = values.get("zone_id", splitter.zone_id)
        eff_olt = values.get("olt_id", splitter.olt_id)
        await _lock_splitter_identity(db, _splitter_identity_keys(
            code=eff_code, name=eff_name or "", zone_id=eff_zone,
            olt_id=eff_olt))
        await _check_splitter_name_unique(
            db, eff_zone, eff_name, splitter_id)
        await _check_splitter_code_unique(
            db, eff_code, eff_name or "", eff_olt, splitter_id)
    # Invariant ONU terpasang: splitter harus milik OLT/PON/zone ONU-nya.
    # Memindah zone/OLT/PON splitter yang sudah ditempeli ONU membuat
    # pasangan splitter-ONU tidak konsisten (filter dan tampilan zone/PON
    # menyimpang), jadi perubahan seperti itu ditolak seperti guard
    # kapasitas di bawah: pindahkan ONU-nya dulu. Nilai efektif None
    # (OLT/PON dilepas) berarti tidak terikat, bukan milik OLT lain.
    moved = {f for f in ("zone_id", "olt_id", "pon_port_id")
             if f in values and values[f] != getattr(splitter, f)}
    if moved:
        eff = {"zone_id": values.get("zone_id", splitter.zone_id),
               "olt_id": values.get("olt_id", splitter.olt_id),
               "pon_port_id": values.get("pon_port_id", splitter.pon_port_id)}
        # Hitungan di SQL, bukan memuat entitas Onu penuh (kredensial
        # terenkripsi + JSONB per ONU terpasang) hanya untuk dihitung
        # di Python: predikatnya cermin persis syarat lama per field
        # yang berpindah. count(splitter_id) bukan count(id) supaya
        # indeks unik parsial uq_onu_splitter_port menjawabnya
        # index-only (pola count(FK) putaran 84).
        mismatch = []
        if "zone_id" in moved:
            mismatch.append(
                Onu.zone_id.is_not(None) if eff["zone_id"] is None
                else (Onu.zone_id.is_not(None)
                      & (Onu.zone_id != eff["zone_id"])))
        if "olt_id" in moved and eff["olt_id"] is not None:
            mismatch.append(Onu.olt_id != eff["olt_id"])
        if "pon_port_id" in moved and eff["pon_port_id"] is not None:
            mismatch.append(Onu.pon_port_id != eff["pon_port_id"])
        inconsistent = 0
        if mismatch:
            inconsistent = int(await db.scalar(
                select(func.count(Onu.splitter_id)).where(
                    Onu.splitter_id == splitter_id,
                    Onu.deleted_at.is_(None),
                    or_(*mismatch))) or 0)
        if inconsistent:
            raise ConflictError(
                f"Splitter still has {inconsistent} ONUs that are not "
                "consistent with the new zone/OLT/PON; move the ONUs first")
        if "zone_id" in moved:
            # Turunan mensyaratkan induk satu zone (_check_refs):
            # memindah zone induk meninggalkan anak-anaknya dengan
            # induk di zone lain, invariant yang ditolak di semua
            # jalur tulis lain. Anak yang zone-nya sudah zone tujuan
            # (data lama) tidak menghalangi; anak tanpa zone tidak
            # punya pasangan zone yang bisa dilanggar.
            child_conflict = await db.scalar(
                select(Splitter.id).where(
                    Splitter.parent_id == splitter_id,
                    Splitter.zone_id.is_not(None),
                    Splitter.zone_id != eff["zone_id"]).limit(1))
            if child_conflict is not None:
                raise ConflictError(
                    "Splitter still has descendants in the old zone; "
                    "move its descendants first before moving the parent zone")
            # Preset merujuk pasangan (zone, splitter) yang divalidasi
            # saat preset ditulis: memindah zone splitter membuat
            # preset itu menunjuk splitter di zone lain dan gagal
            # cocok saat dipakai otorisasi.
            preset_conflict = await db.scalar(
                select(OnuPreset.id).where(
                    OnuPreset.splitter_id == splitter_id,
                    OnuPreset.zone_id.is_not(None),
                    OnuPreset.zone_id != eff["zone_id"]).limit(1))
            if preset_conflict is not None:
                raise ConflictError(
                    "Splitter is still referenced by a preset with the old zone; "
                    "adjust the preset first before moving the zone")
    # ODC yang masih punya turunan tidak boleh turun jadi ODP: turunannya
    # mensyaratkan induk ODC (lihat _check_refs), jadi perubahan itu
    # membuat seluruh rantai di bawahnya tidak sah.
    if values.get("type") == "odp" and splitter.type == "odc":
        children = await repo.count_children(db, splitter_id)
        if children:
            raise ConflictError(
                f"Splitter still has {children} descendant splitters; "
                "move its descendants first before changing the type to ODP")
    if values.get("ratio"):
        # Kunci baris splitter: tanpa itu penurunan ratio bisa kalah
        # balapan dengan authorize/edit yang memasang port bersamaan
        # (keduanya membaca keadaan lama, keduanya commit, ONU
        # berakhir di port di atas kapasitas baru). Jalur assign
        # mengambil kunci yang sama sebelum membaca kapasitas.
        await db.execute(select(Splitter.id).where(
            Splitter.id == splitter_id).with_for_update())
        values["capacity"] = _ratio_capacity(values["ratio"])
        # Kapasitas adalah batas keras di sini: menurunkan ratio di bawah jumlah
        # ONU yang menempel ditolak, bukan diam-diam membuat splitter over-capacity.
        onu_count = await repo.count_onus(db, Onu.splitter_id == splitter_id)
        if onu_count > values["capacity"]:
            raise ConflictError(
                f"Ratio {values['ratio']} (capacity {values['capacity']}) is smaller "
                f"than {onu_count} ONUs attached to this splitter")
        # Jumlah saja tidak cukup: satu ONU di port 16 pada splitter yang
        # diturunkan ke kapasitas 8 menyisakan port di atas kapasitas.
        max_port = await db.scalar(select(func.max(Onu.splitter_port)).where(
            Onu.splitter_id == splitter_id, Onu.deleted_at.is_(None)))
        if max_port is not None and max_port > values["capacity"]:
            raise ConflictError(
                f"Ratio {values['ratio']} (capacity {values['capacity']}) is smaller "
                f"than splitter port {max_port} currently used by an ONU")
    changed = effective_changes(splitter, values)
    if not changed:
        return await get_splitter(db, splitter_id, user)
    _apply(splitter, changed)
    await _save(db, splitter, action="splitter.update", entity="splitter", user=user,
                after=changed_after(body.model_dump(exclude_unset=True, mode="json"), changed))
    return await get_splitter(db, splitter_id, user)


async def delete_splitter(db: AsyncSession, splitter_id: int, user: User) -> None:
    # Gerbang peran service cermin router manager (putaran 121).
    require_manager(user)
    splitter_id = payload_id(splitter_id, "splitter_id")
    row = await repo.get_splitter_row(db, splitter_id, owner_scope_id(user),
                              scope_olt_ids(user))
    if row is None:
        raise NotFoundError(f"Splitter {splitter_id} not found")
    # Tiga probe pemakaian satu UNION ALL; urutan penilaian
    # pesannya tetap ONU, turunan, lalu preset (putaran 99 E).
    used = await repo.usage_hits(db, [
        ("onu", select(func.count()).select_from(Onu)
         .where(Onu.splitter_id == splitter_id, Onu.deleted_at.is_(None))),
        ("turunan", select(func.count()).select_from(Splitter)
         .where(Splitter.parent_id == splitter_id)),
        ("preset", select(func.count()).select_from(OnuPreset)
         .where(OnuPreset.splitter_id == splitter_id)),
    ])
    if "onu" in used:
        raise ConflictError("Splitter is still used by an ONU and cannot be deleted")
    if "turunan" in used:
        raise ConflictError("Splitter still has descendant splitters; delete its descendants first")
    if "preset" in used:
        raise ConflictError("Splitter is still used by a preset and cannot be deleted")
    detached = await repo.detach_deleted_onu_refs(
        db, Onu.splitter_id, splitter_id, also_null=(Onu.splitter_port,))
    try:
        await db.delete(row[0])
        await log_activity(db, action="splitter.delete", after=({"detached_deleted_onu_refs": detached} if detached else None), entity_type="splitter",
                           entity_id=str(splitter_id), success=True, user_id=user.id)
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        if is_fk_violation(exc) or is_unique_violation(exc):
            raise ConflictError("Splitter is still in use and cannot be deleted") from exc
        raise


# --- auto-provisioning master data dari isi perangkat ------------------------
# Dipakai onboarding_sync saat OLT BARU di-onboarding: nama zone/ODP yang sudah tertulis
# di `description` ONU dipetakan ke baris master. Pencocokan case-insensitive supaya
# "Ngadirojo" dan "ngadirojo" tidak jadi dua baris.
# CATATAN IZIN: pembuatan baris master baru di sini otomatis — user belum menjawab izin
# eksplisit, jadi pemanggil WAJIB membatasinya ke OLT yang baru onboarding (lihat
# onboarding_sync.sync_onu_metadata) dan `create` bisa dimatikan lewat argumen.


def normalize_master_name(name: str) -> str:
    """Kunci pencocokan nama master: huruf kecil, `_` dianggap spasi, spasi dirapatkan.

    Device menulis nama zone yang SAMA dengan dua gaya (OLT WNG nyata:
    `zone_Kecamatan_Selogiri_...` dan `zone_Kecamatan Selogiri_...`). Tanpa normalisasi
    ini keduanya jadi dua baris Zone terpisah.
    """
    return " ".join(name.replace("_", " ").split()).lower()


def zone_display_and_key(name: str) -> tuple[str, str]:
    """(bentuk tersimpan, kunci pencarian) nama zone dari token device.

    Satu definisi untuk get_or_create_zone dan find_zones_bulk:
    bentuk tersimpan dipotong sekali ke lebar kolom String(100)
    dan kunci pencarian diturunkan dari bentuk yang sama seperti
    yang disimpan, supaya nama di atas 100 karakter tetap
    ditemukan lagi oleh pencarian berikutnya."""
    display = " ".join(name.replace("_", " ").split())[:100].strip()
    return display, normalize_master_name(display)


async def find_zones_bulk(db: AsyncSession, owner_id: int,
                          names) -> dict[str, int]:
    """Peta kunci-loop -> id zone untuk token zone yang sudah ada.

    Satu statement atas zone milik owner ini (jumlahnya puluhan)
    menggantikan satu scalar _find per nama berbeda pada tiap
    siklus sinkron metadata semenit (putaran 267 E). Pencocokan
    mencerminkan _find get_or_create_zone persis: kunci baris =
    normalize_master_name(name) (cermin ekspresi SQL
    btrim(lower(regexp_replace(name, '[_\\s]+', ' ', 'g')))),
    kunci token = kunci bentuk tersimpan terpotong
    (zone_display_and_key), baris ber-id terkecil menang.
    Nama yang tidak ditemukan absen dari peta; pemanggil jatuh
    ke get_or_create_zone (pembuatan + balapan unik tetap di
    sana). Kunci peta adalah kunci cache pemanggil
    (normalize_master_name atas nama token utuh)."""
    wanted: dict[str, str] = {}
    for name in names:
        display, key = zone_display_and_key(name or "")
        if display:
            wanted.setdefault(normalize_master_name(name), key)
    if not wanted:
        return {}
    by_key: dict[str, int] = {}
    rows = sorted(await db.execute(
        select(Zone.id, Zone.name).where(Zone.owner_id == owner_id)
        .order_by(Zone.id)), key=lambda r: int(r[0]))
    for zone_id, zone_name in rows:
        by_key.setdefault(normalize_master_name(zone_name or ""), int(zone_id))
    return {loop_key: by_key[key] for loop_key, key in wanted.items()
            if key in by_key}


async def zone_owners_bulk(db: AsyncSession, zone_ids) -> dict[int, int | None]:
    """Pemilik tiap zone dalam satu statement (putaran 267 E).

    Id yang barisnya tidak ada dipetakan None eksplisit: probe
    scalar lama menjawab None untuk baris hilang, dan pemanggil
    memperlakukan None sebagai bukan-bukti-asing; memetakan
    eksplisit membuat jawaban itu tidak membayar scalar ulang."""
    ids = sorted({int(z) for z in zone_ids if z is not None})
    if not ids:
        return {}
    owners: dict[int, int | None] = {z: None for z in ids}
    for zone_id, owner_id in await db.execute(
            select(Zone.id, Zone.owner_id).where(Zone.id.in_(ids))):
        owners[int(zone_id)] = owner_id
    return owners


async def get_or_create_zone(db: AsyncSession, owner_id: int, name: str,
                             *, create: bool = True) -> Zone | None:
    """Zone milik `owner_id` dengan nama ini; dibuat kalau belum ada dan create=True.

    Idempoten: dipanggil dua kali dengan nama sama tidak pernah membuat baris kedua.
    """
    name = (name or "").strip()
    if not name:
        return None
    # Potong sekali di batas layanan ke lebar kolom (String(100)) dan
    # turunkan kunci pencarian dari bentuk yang sama seperti yang
    # disimpan (pola get_or_create_onu_type): bentuk lama mencari kunci
    # dari nama penuh tetapi menyimpan bentuk terpotong, sehingga nama
    # di atas 100 karakter tidak pernah ditemukan lagi, insert
    # berikutnya menabrak indeks unik, dan job sinkron gagal berulang
    # tiap siklus. strip sesudah potong membuang spasi ekor bila
    # potongan jatuh tepat sesudah spasi; btrim di _find membuat baris
    # lama ber-spasi-ekor hasil potongan kode lama tetap ketemu.
    display, key = zone_display_and_key(name)
    if not display:
        # Nama hanya pemisah ("___"): bukan zone sah, jangan buat
        # baris tanpa nama (putaran 115).
        return None

    async def _find() -> Zone | None:
        # Predikat ternormalisasi lebih kasar dari indeks unik
        # lower(name): varian legacy "Kecamatan_Selogiri" dan
        # "Kecamatan Selogiri" sama-sama cocok. Urutan id membuat
        # pilihan deterministik dan sama dengan jalur transfer
        # (putaran 178); tanpa urutan, pilihan mengikuti urutan
        # fisik DB.
        return await db.scalar(
            select(Zone).where(
                Zone.owner_id == owner_id,
                func.btrim(func.lower(
                    func.regexp_replace(Zone.name, r"[_\s]+", " ", "g"))) == key,
            ).order_by(Zone.id).limit(1)
        )

    existing = await _find()
    if existing is not None or not create:
        return existing
    # Simpan gaya yang bisa dibaca manusia (spasi), bukan `Kecamatan_Selogiri`.
    zone = Zone(owner_id=owner_id, name=display)
    try:
        # Savepoint: dua job sinkron bersamaan bisa sama-sama lolos cek di
        # atas; yang kalah balapan unique harus memakai baris pemenang,
        # bukan menggagalkan seluruh job sinkron.
        async with db.begin_nested():
            db.add(zone)
            await db.flush()
    except IntegrityError:
        existing = await _find()
        if existing is None:
            raise
        return existing
    return zone


# Kode ODP operator: `WNG-01B0301` (3 huruf area, 2 digit, 1 huruf, 3-4 digit). Kode ini
# identitas ODP yang stabil; teks sesudahnya cuma label yang ditulis tak konsisten di
# perangkat (spasi vs `_`, huruf besar/kecil, terpotong batas panjang description OLT).
# Dash sesudah huruf area opsional: `WNG01B0301` adalah ODP yang sama
# (keputusan pemilik 2026-12-02), kode dikanonikkan ke bentuk ber-dash.
_ODP_CODE_RE = re.compile(r"^\s*([A-Za-z]{2,5})-?(\d{2}[A-Za-z]\d{3,5})(?![A-Za-z0-9])[\s_\-]*(.*)$", re.S)


def split_odp_name(name: str) -> tuple[str | None, str]:
    """`WNG-01B0301-Barat_PDAM` -> (`WNG-01B0301`, `Barat PDAM`). Tanpa kode -> (None, nama)."""
    m = _ODP_CODE_RE.match(name or "")
    if not m:
        return None, " ".join((name or "").replace("_", " ").split())
    code = f"{m.group(1).upper()}-{m.group(2).upper()}"
    label = " ".join(m.group(3).replace("_", " ").split()).strip(" -")
    # sisa token `_authd_` yang terpotong batas panjang description OLT
    label = re.sub(r"\s(?:au|aut|auth|authd)$", "", label, flags=re.I)
    return code, label


def _splitter_name_key(name: str) -> str:
    """Kunci nama splitter: huruf kecil, `-`/`_`/spasi sama-sama pemisah kata.

    Cermin ekspresi indeks unik uq_splitter_olt_code_name dan
    uq_splitter_zone_name_manual (lower(regexp_replace(name,
    '[-_[:space:]]+', ' '))): pencarian yang lebih sempit dari indeks
    (normalize_master_name mempertahankan strip) membuat varian
    "ODC-Utara" vs "ODC Utara" tidak ditemukan _find lalu insert-nya
    ditolak indeks, dan job sinkron gagal berulang tiap siklus.
    """
    return re.sub(r"[-_\s]+", " ", name.lower()).strip()


def splitter_key(name: str, zone_id: int | None = None) -> tuple:
    """Kunci identitas ODP: kode bila ada (zone diabaikan), kalau tidak nama+zone."""
    code, label = split_odp_name(name)
    return ("code", code) if code else ("name", _splitter_name_key(label), zone_id)


def _same_odp_label(a: str, b: str) -> bool:
    # Varian gaya penulisan (huruf besar/kecil, `-`/`_`/spasi sebagai
    # pemisah kata) adalah label yang sama; normalisasi ini WAJIB sama
    # dengan ekspresi indeks unik uq_splitter_olt_code_name supaya
    # indeks tidak menolak master yang tidak ditemukan _find.
    a = _splitter_name_key(a)
    b = _splitter_name_key(b)
    return a == b or a.startswith(b) or b.startswith(a)  # terpotong = awalan dari yang utuh


def splitter_name_parts(name: str) -> tuple[str | None, str, str | None, str]:
    """(code, label, full, display) token splitter device.

    Satu definisi untuk get_or_create_splitter dan
    find_splitters_bulk (putaran 267 E): display jalur tanpa kode
    dipotong sekali ke lebar kolom dan kunci pencariannya
    diturunkan dari bentuk tersimpan itu; jalur berkode tidak
    memakai kunci ini karena _same_odp_label toleran awalan
    terpotong."""
    code, label = split_odp_name(name)
    clean = " ".join(name.replace("_", " ").split())
    full = f"{code}-{label}" if label else code
    return code, label, full, clean[:100].strip()


def _coded_splitter_matches(row_name: str, row_code: str | None,
                            code: str, label: str) -> bool:
    """Baris master cocok token berkode (kode, label) ini.

    Cermin _coded_match lama di _find get_or_create_splitter:
    nama yang memuat awalan kode memakai identitas namanya
    (kolom code yang bertentangan tidak menyeberangkan cocok);
    nama tanpa awalan kode memakai kolom code dengan label =
    nama utuh."""
    name_code, name_label = split_odp_name(row_name or "")
    if name_code is not None:
        # Awalan nama mentah wajib bentuk kode atau tanpa-dash-nya,
        # cermin saringan ILIKE _find lama: nama tersimpan berawalan
        # spasi tidak pernah ditemukan jalur lama dan tidak boleh
        # tiba-tiba cocok lewat jalur massal.
        lowered = (row_name or "").lower()
        if not (lowered.startswith(code.lower())
                or lowered.startswith(code.replace("-", "").lower())):
            return False
        return name_code == code and _same_odp_label(name_label, label)
    return (row_code or "").upper() == code \
        and _same_odp_label(name_label, label)


def _pick_coded_splitter(cands, *, label: str, zone_id: int | None,
                         olt_id: int | None):
    """Pemenang deterministik kandidat berkode (cermin _find lama):
    splitter khusus OLT ini mengalahkan global, label eksak
    mengalahkan label awalan, zone yang diminta penentu
    berikutnya, id terkecil penentu akhir."""
    def _label_exact(c) -> bool:
        return _splitter_name_key(
            split_odp_name(c.name)[1]) == _splitter_name_key(label)

    return sorted(cands, key=lambda c: (
        0 if olt_id is not None and c.olt_id == olt_id else 1,
        0 if _label_exact(c) else 1,
        0 if zone_id is not None and c.zone_id == zone_id else 1,
        c.id))[0]


async def find_splitters_bulk(db: AsyncSession, *, olt_id: int | None,
                              requests, existing_ids=()):
    """Resolusi master splitter yang sudah ada dalam SATU statement.

    `requests` = iterable (key, name, zone_id) token berbeda
    siklus ini (key = splitter_key pemanggil). Mengembalikan
    (found, legacy_needed, splitter_zones, candidate_zone_ids):

    - found: key -> (id, pon_port_id, zone_id) untuk token yang
      master-nya ditemukan dan tidak membutuhkan sentuhan tulis
      get_or_create_splitter.
    - legacy_needed: key yang master-nya ditemukan tetapi jalur
      lama wajib jalan (ganti nama ke label terpanjang atau
      pengisian kolom code kosong) — pemanggil jatuh ke
      get_or_create_splitter untuk key itu saja.
    - splitter_zones: id -> zone_id untuk splitter terpasang
      `existing_ids` dan splitter hasil resolusi, menggantikan
      scalar per id berbeda pada penyelarasan zone.
    - candidate_zone_ids: zone para kandidat hasil resolusi,
      untuk probe pemilik massal (zone_owners_bulk).

    Token tanpa master absen dari found dan legacy_needed;
    pemanggil jatuh ke get_or_create_splitter (pembuatan dan
    kunci identitas tetap di sana). Pencocokan mencerminkan
    _find get_or_create_splitter persis lewat helper bersama
    _coded_splitter_matches/_pick_coded_splitter dan kunci nama
    _splitter_name_key; predikat statement hanya memuat baris
    yang bisa cocok: kandidat berkode mensyaratkan olt_id OLT
    ini atau NULL, kandidat tanpa kode mensyaratkan zone yang
    sama (atau sama-sama NULL), ditambah baris terpasang
    existing_ids. Bentuk lama membayar kunci advisory + query
    _find per token berbeda tiap siklus metadata semenit
    (putaran 267 E)."""
    reqs = list(requests)
    existing = {int(i) for i in existing_ids if i is not None}
    if not reqs and not existing:
        return {}, set(), {}, set()
    token_zones = {zone_id for _key, _name, zone_id in reqs
                   if zone_id is not None}
    stmt = select(Splitter.id, Splitter.name, Splitter.code,
                  Splitter.zone_id, Splitter.pon_port_id,
                  Splitter.olt_id).where(or_(
                      Splitter.olt_id.is_(None),
                      Splitter.olt_id == olt_id,
                      Splitter.id.in_(existing or {0}),
                      Splitter.zone_id.in_(token_zones or {0}),
                      Splitter.zone_id.is_(None)))
    rows = [SimpleNamespace(id=int(r[0]), name=r[1] or "", code=r[2],
                            zone_id=r[3], pon_port_id=r[4], olt_id=r[5])
            for r in await db.execute(stmt)]
    splitter_zones = {r.id: r.zone_id for r in rows if r.id in existing}
    found: dict = {}
    legacy_needed: set = set()
    candidate_zone_ids: set = set()
    for key, name, zone_id in reqs:
        code, label, full, display = splitter_name_parts(name or "")
        picked = None
        if code:
            cands = [r for r in rows
                     if _coded_splitter_matches(r.name, r.code, code, label)
                     and (olt_id is None or r.olt_id in (olt_id, None))]
            if cands:
                picked = _pick_coded_splitter(
                    cands, label=label, zone_id=zone_id, olt_id=olt_id)
                if len(full or "") > len(picked.name) \
                        or picked.code is None:
                    legacy_needed.add(key)
                    continue
        else:
            name_key = _splitter_name_key(display)
            cands = [r for r in rows
                     if _splitter_name_key(r.name) == name_key
                     and r.zone_id == zone_id]
            if cands:
                picked = sorted(cands, key=lambda c: (
                    0 if olt_id is not None and c.olt_id == olt_id else 1,
                    c.id))[0]
        if picked is not None:
            found[key] = (picked.id, picked.pon_port_id, picked.zone_id)
            splitter_zones[picked.id] = picked.zone_id
            if picked.zone_id is not None:
                candidate_zone_ids.add(picked.zone_id)
    return found, legacy_needed, splitter_zones, candidate_zone_ids


async def get_or_create_splitter(db: AsyncSession, name: str, *, zone_id: int | None,
                                 olt_id: int | None, create: bool = True) -> Splitter | None:
    """Splitter/ODP bernama ini; dibuat sebagai tipe `odp` bila perlu.

    Bila nama memuat kode ODP (`WNG-01B0301-...`) kuncinya KODE di OLT yang sama — varian
    `_` vs spasi, beda huruf besar, atau nama terpotong dianggap ODP yang sama, dan label
    terpanjang yang dipakai. Tanpa kode: (zone_id, nama ter-normalisasi) seperti dulu.
    `ratio`/`capacity` TIDAK ditebak — operator mengisi di Settings > Splitter.

    KEBIJAKAN KAPASITAS (dipilih pada audit 2026-10-28, dikoordinasikan ke area
    lifecycle lewat laporan): splitter auto-provision dengan capacity NULL
    berarti "kapasitas BELUM DIKETAHUI", BUKAN "tidak terbatas". Otorisasi ke
    splitter seperti itu HARUS ditolak sampai ratio diisi — tetapi penolakan itu
    hidup di `onu_service._check_authorize` (di luar file area ini), jadi di
    sini TIDAK diubah perilaku otorisasinya. Yang dilakukan sisi master data:
    capacity tetap NULL (tidak dikarang angka default, karena angka karangan
    bisa memblokir port yang sah atau meloloskan port yang melebihi splitter
    asli), dan UI Splitters menandai splitter tanpa kapasitas supaya operator
    melihat dan mengisinya sebelum dipakai otorisasi.
    """
    name = (name or "").strip()
    if not name:
        return None
    code, label, full, display = splitter_name_parts(name)
    # Serialisasi identitas sebelum _find (putaran 115): varian
    # label berawalan sama (WNG-01B0101-Barat vs ...-Barat PDAM)
    # adalah identitas yang sama menurut _same_odp_label tetapi
    # nama ternormalisasinya berbeda sehingga indeks unik tidak
    # menangkap balapannya; dua sinkron bersamaan sama-sama lolos
    # _find lalu sama-sama insert. Kunci per (olt, code) untuk
    # jalur berkode dan per (zone, kunci nama) untuk jalur manual.
    await _lock_splitter_identity(db, _splitter_identity_keys(
        code=code, name=display, zone_id=zone_id, olt_id=olt_id))

    async def _find() -> Splitter | None:
        if code:
            # Filter akhir di Python (kode bisa ada di `code` ATAU awalan nama); SQL hanya menyempit.
            # Nama tersimpan bisa tanpa dash (`WNG01B0301`), jadi saring dua bentuk awalan.
            # Kolom code ikut disaring (putaran 208 B): splitter
            # manual berkode yang namanya tidak memuat awalan kode
            # (nama "Barat", code WNG-01B0301) sebelumnya tidak
            # pernah ditemukan jalur ini, sehingga token deskripsi
            # membuat baris master kedua untuk ODP fisik yang sama
            # dan ONU terbelah ke dua baris berkapasitas terpisah.
            # Cek unik manual (_check_splitter_code_unique) sudah
            # memperlakukan pasangan (code, label nama) sebagai
            # identitas yang sama; pencarian sinkron wajib sama.
            rows = (await db.execute(
                select(Splitter).where(or_(
                    Splitter.name.ilike(f"{code}%"),
                    Splitter.name.ilike(f"{code.replace('-', '')}%"),
                    func.upper(Splitter.code) == code,
                )))).scalars()

            cands = [c for c in rows
                     if _coded_splitter_matches(c.name, c.code, code, label)
                     and (olt_id is None or c.olt_id in (olt_id, None))]
            if not cands:
                return None
            # Preferensi deterministik bersama find_splitters_bulk
            # (_pick_coded_splitter): splitter khusus OLT ini
            # mengalahkan global, label eksak mengalahkan awalan
            # (putaran 211), zone yang diminta, lalu id terkecil.
            return _pick_coded_splitter(
                cands, label=label, zone_id=zone_id, olt_id=olt_id)
        key = _splitter_name_key(display)
        stmt = select(Splitter).where(
            func.btrim(func.lower(
                func.regexp_replace(Splitter.name, r"[-_\s]+", " ", "g"))) == key)
        stmt = stmt.where(Splitter.zone_id == zone_id) if zone_id is not None\
            else stmt.where(Splitter.zone_id.is_(None))
        # Urutan stabil yang sama: baris milik OLT ini dulu, lalu id.
        if olt_id is not None:
            stmt = stmt.order_by(
                case((Splitter.olt_id == olt_id, 0), else_=1), Splitter.id)
        else:
            stmt = stmt.order_by(Splitter.id)
        return await db.scalar(stmt.limit(1))

    existing = await _find()
    if existing is not None:
        if code:
            if len(full) > len(existing.name):
                new_name = full[:100].strip()
                # Ganti nama ke label terpanjang tidak boleh
                # menabrak uq_splitter_olt_code_name milik baris
                # lain (putaran 211): pasangan warisan berlabel
                # awalan dalam ember (olt_id, code) yang sama
                # membuat flush pemanggil gagal IntegrityError dan
                # job sinkron gagal berulang tiap siklus. Nama
                # tujuan yang sudah dipakai baris lain berarti
                # identitasnya sudah terwakili baris itu; baris ini
                # mempertahankan namanya dan sinkron tetap jalan.
                # Ember indeks hanya menutup olt_id dan code
                # non-NULL, jadi penjaga mengikuti ember yang sama
                # dengan code efektif sesudah pengisian di bawah.
                effective_code = existing.code or code
                clash = False
                if existing.olt_id is not None:
                    others = (await db.execute(
                        select(Splitter.name).where(
                            func.upper(Splitter.code)
                            == effective_code.upper(),
                            Splitter.olt_id == existing.olt_id,
                            Splitter.id != existing.id))).scalars()
                    clash = any(
                        _splitter_name_key(o)
                        == _splitter_name_key(new_name) for o in others)
                if not clash:
                    existing.name = new_name
            if existing.code is None:
                existing.code = code
        return existing
    if not create:
        return None
    splitter = Splitter(name=full[:100].strip() if code else display,
                        code=code, type="odp", zone_id=zone_id, olt_id=olt_id)
    try:
        # Savepoint seperti get_or_create_zone: balapan unique
        # (olt_id, code) memakai baris pemenang, bukan menggagalkan job.
        async with db.begin_nested():
            db.add(splitter)
            await db.flush()
    except IntegrityError:
        existing = await _find()
        if existing is None:
            raise
        return existing
    return splitter


# Nama tipe kapabilitas dari SmartOLT mengkodekan layout port-nya sendiri:
# `ONU-type-eth-4-pots-2-catv-0` = 4 eth, 2 pots (voip), tanpa catv.
_ONU_TYPE_LAYOUT_RE = re.compile(r"eth-(\d+)-pots-(\d+)-catv-(\d+)", re.I)


async def get_or_create_onu_type(db: AsyncSession, name: str) -> OnuType | None:
    """Baris katalog Tipe ONU bernama ini (case-insensitive); dibuat bila belum ada.

    Dipakai sinkron inventaris: tipe yang dilaporkan device untuk ONU-nya
    adalah master yang sah (keputusan pemilik 2026-12-02, master dibuat
    otomatis saat ada pelanggan yang memakainya). Layout port diambil dari
    nama kapabilitas bila terkode di nama; selain itu bentuk umum armada
    (4 eth, 4 ssid, bridging+routing, sama seperti baris ALL-ONT) dan
    operator memperhalusnya di Settings > Tipe ONU.
    """
    # Potong sekali di batas layanan ke lebar kolom (String(100)) dan
    # cari dengan bentuk yang sama seperti yang disimpan. Bentuk lama
    # mencari nama penuh tetapi menyimpan name[:100]: nama perangkat di
    # atas 100 karakter tidak pernah ditemukan lagi, insert berikutnya
    # menabrak indeks unik, dan sinkron gagal berulang tiap siklus.
    full = (name or "").strip()
    if not full:
        return None
    if full.endswith("-"):
        # Fragmen wrap nama tipe (mis. "FIBERHOME-") bukan master yang
        # sah: katalog tidak dibuat dari potongan nama perangkat.
        # Nama utuh dari siklus berikutnya membuat barisnya saat itu.
        # Fragmen dinilai pada nama UTUH (putaran 115): bentuk lama
        # menilai sesudah potong 100, sehingga nama sah 101 karakter
        # yang karakter ke-100-nya "-" ditolak selamanya.
        return None
    name = full[:100].rstrip("-")
    if not name:
        return None

    async def _find() -> OnuType | None:
        return await db.scalar(
            select(OnuType).where(func.lower(OnuType.name) == name.lower()))

    existing = await _find()
    if existing is not None:
        return existing
    layout = _ONU_TYPE_LAYOUT_RE.search(name)

    def _layout_count(raw: str | None, default: int) -> int:
        # Digit tanpa batas dari token perangkat tidak boleh meledak
        # (batas digit int Python) atau menyimpan ribuan port: rentang
        # sah katalog sama dengan rentang API 0..32, di luar itu pakai
        # bawaan bentuk umum.
        if raw is None or len(raw) > 2:
            return default
        value = int(raw)
        return value if 0 <= value <= 32 else default

    onu_type = OnuType(
        name=name,
        eth_ports=_layout_count(layout.group(1), 4) if layout else 4,
        wifi_ssids=4,
        voip_ports=_layout_count(layout.group(2), 0) if layout else 0,
        catv=bool(_layout_count(layout.group(3), 0)) if layout else False,
        capability="bridging_routing",
    )
    try:
        async with db.begin_nested():
            db.add(onu_type)
            await db.flush()
    except IntegrityError:
        existing = await _find()
        if existing is None:
            raise
        return existing
    return onu_type


# --- onu presets -------------------------------------------------------------
# "Gunakan preset" + "Simpan sebagai preset" di Form Otorisasi (PRD 3.4.4). Scope ikut
# pola zone/splitter: owner-scoped lewat rbac.owner_of, Superadmin lihat semua.

def _preset_out(preset: OnuPreset, onu_count: int = 0) -> OnuPresetOut:
    """Nama profile di preset dibersihkan saat tampil, sama seperti baris speed_profiles.

    Form Otorisasi mencocokkan `download_profile`/`upload_profile` preset ke `name` speed
    profile dari API; dua-duanya harus lewat pembersih yang sama atau preset lama (berisi
    `SMARTOLT-...`) berhenti cocok.
    """
    out = OnuPresetOut.model_validate(preset)
    return out.model_copy(update={
        "download_profile": clean_profile_name(out.download_profile),
        "upload_profile": clean_profile_name(out.upload_profile),
        "onu_count": onu_count,
    })


async def list_presets(db: AsyncSession, user: User) -> list[OnuPresetOut]:
    return [_preset_out(p, n) for p, n in await repo.list_presets(db, owner_scope_id(user))]


async def _validate_preset_refs(db: AsyncSession, body: OnuPresetCreate,
                                user: User) -> None:
    """Validasi referensi preset, dipakai create DAN update (DRY).

    Termasuk aturan baru: bila zone_id dan splitter_id keduanya diisi, splitter
    harus berada di zone itu (splitter.zone_id == zone_id). Sebelumnya preset
    bisa menyimpan pasangan zone/splitter yang tidak cocok, lalu otorisasi yang
    memakai preset itu gagal atau menempelkan ONU ke splitter di zone lain.
    """
    # Pasangan mode dinilai dengan aturan authorize yang sama:
    # bridging + wan_mode layanan ditolak _check_authorize, jadi
    # preset yang menyimpannya adalah jalan buntu yang baru ketahuan
    # saat preset dipakai. Dinilai dari keadaan akhir (update_preset
    # menggabungkan patch dulu), jadi PATCH routing->bridging dengan
    # wan_mode dhcp lama ikut tertolak.
    if body.onu_mode == "bridging" and body.wan_mode in (
            "dhcp", "static", "pppoe"):
        raise ValidationAppError(
            "Bridging mode does not use a service WAN mode; "
            "clear the WAN mode or select Routing")
    if body.onu_mode not in ("routing", "bridging"):
        # Kolomnya ENUM Postgres: nilai asing sebelumnya menjadi
        # DataError 22P02 mentah saat insert (putaran 139).
        raise ValidationAppError("ONU mode must be routing or bridging")
    if body.wan_mode is not None and body.wan_mode not in (
            "dhcp", "static", "pppoe", "webpage"):
        raise ValidationAppError("Unknown preset WAN mode")
    if body.vlan is not None:
        from app.core.payload_int import payload_int

        body.vlan = payload_int(body.vlan, "vlan", 1, 4094)
    for field in ("download_profile", "upload_profile"):
        value = getattr(body, field)
        if value is None:
            continue
        if not isinstance(value, str):
            # clean_profile_name atas bukan teks meledak TypeError
            # di regex internalnya (putaran 139).
            raise ValidationAppError("Profile name must be text")
        cleaned = value.strip()
        if any(ord(c) < 32 or ord(c) == 127 for c in cleaned)\
                or len(cleaned) > 100:
            raise ValidationAppError(
                "Profile name must be at most 100 characters without control characters")
        setattr(body, field, cleaned or None)
    body.onu_type_id = payload_id(body.onu_type_id, "onu_type_id")
    if body.zone_id is not None:
        body.zone_id = payload_id(body.zone_id, "zone_id")
    if body.splitter_id is not None:
        body.splitter_id = payload_id(body.splitter_id, "splitter_id")
    # Kunci baris tipe FOR SHARE sampai commit preset (putaran
    # 274, pola rujukan profil/VLAN di bawah): nonaktif/hapus
    # tipe memegang FOR UPDATE dan menghitung preset sesudah
    # kunci, jadi preset yang commit lebih dulu terlihat
    # guard-nya dan preset yang menunggu menilai ulang aktifnya
    # dari baris terkunci. Bacaan db.get lama membiarkan preset
    # insert menunjuk tipe yang baru saja dinonaktifkan.
    onu_type = await db.scalar(
        select(OnuType).where(OnuType.id == body.onu_type_id)
        .with_for_update(read=True)
        .execution_options(populate_existing=True))
    if onu_type is None or onu_type.is_active is False:
        # Tipe nonaktif ditolak authorize: preset yang menunjuknya
        # adalah jalan buntu yang baru ketahuan saat preset dipakai.
        raise NotFoundError(f"ONU type {body.onu_type_id} not found")
    if body.zone_id is not None:
        await _zone_for_write(db, body.zone_id, user)
    splitter = None
    if body.splitter_id is not None:
        row = await repo.get_splitter_row(db, body.splitter_id, owner_scope_id(user),
                              scope_olt_ids(user))
        if row is None:
            raise NotFoundError(f"Splitter {body.splitter_id} not found")
        splitter = row[0]
        # Kunci baris splitter FOR SHARE lalu nilai ulang zone
        # dari baris terkunci (putaran 274): pindah zone splitter
        # memegang FOR UPDATE baris yang sama di _check_refs dan
        # membaca rujukan preset sesudah kunci, jadi pasangan
        # (zone, splitter) preset ini tidak bisa lahir dari
        # potret zone sebelum pindahan commit.
        locked_zone = await db.scalar(
            select(Splitter.zone_id).where(Splitter.id == body.splitter_id)
            .with_for_update(read=True))
    if body.zone_id is not None and splitter is not None\
            and locked_zone != body.zone_id:
        raise ValidationAppError(
            f"Splitter {splitter.name} is in a different zone, not the zone selected "
            "in this preset")
    # Nama profile dan nomor VLAN divalidasi keberadaannya di katalog master
    # (preset tidak terikat satu OLT; pencocokan per-OLT tetap terjadi saat
    # preset dipakai, sesuai komentar skema). Nama dibandingkan setelah
    # dibersihkan, sama seperti tampilan — dulu disimpan mentah tanpa validasi,
    # jadi nama salah ketik / VLAN yang tidak ada gagal cocok diam-diam di
    # form otorisasi.
    scope = scope_olt_ids(user)
    for field, direction in (("download_profile", "download"), ("upload_profile", "upload")):
        value = getattr(body, field)
        if not value:
            continue
        cleaned = (clean_profile_name(value) or value).lower()
        # Hanya kolom nama yang dibutuhkan pencocokan; jangan muat baris
        # profile utuh untuk validasi preset. Profile nonaktif tidak
        # dihitung: dropdown authorize tidak menawarkannya, jadi preset
        # yang menunjuknya tidak akan pernah cocok saat dipakai.
        # Profile milik OLT terhapus tidak dihitung ada: scope
        # Superadmin (None) dulu meloloskannya, padahal authorize
        # tidak akan pernah bisa memakainya.
        live_olts = select(Olt.id).where(Olt.deleted_at.is_(None))
        stmt = select(SpeedProfile.id, SpeedProfile.name).where(
            SpeedProfile.direction == direction,
            SpeedProfile.is_active.is_(True),
            or_(SpeedProfile.olt_id.is_(None), SpeedProfile.olt_id.in_(live_olts)))
        if scope is not None:
            stmt = stmt.where(or_(SpeedProfile.olt_id.is_(None),
                                  SpeedProfile.olt_id.in_(scope)))
        matched = [pid for pid, name in await db.execute(stmt)
                   if (clean_profile_name(name) or name).lower() == cleaned]
        if matched:
            # Kunci baris profile yang cocok FOR SHARE sampai commit
            # preset ini (putaran 115): preset merujuk profile lewat
            # nama tanpa FK, jadi tanpa kunci, ganti nama/hapus
            # bersamaan membaca daftar preset sebelum preset ini
            # insert dan meninggalkannya menunjuk nama lama.
            # FOR SHARE menahan FOR UPDATE ganti nama/hapus; sesudah
            # kunci diperoleh, keberadaan dinilai ulang dari baris
            # terkunci (nama/aktif bisa berubah selama menunggu).
            locked = await db.execute(
                select(SpeedProfile.name, SpeedProfile.is_active).where(
                    SpeedProfile.id.in_(matched)).with_for_update(read=True))
            matched = [name for name, active in locked
                       if active and (clean_profile_name(name) or name).lower() == cleaned]
        if not matched:
            raise ValidationAppError(
                f"Profile {direction} '{value}' not found in speed profiles")
    if body.vlan is not None:
        # VLAN nonaktif (push gagal/belum terpasang) sama seperti tidak
        # ada bagi authorize; preset tidak boleh menunjuknya.
        live_olts = select(Olt.id).where(Olt.deleted_at.is_(None))
        # Hanya tipe yang dinilai (keberadaan + semua-management):
        # entitas Vlan penuh tidak perlu menyeberang per validasi
        # preset (putaran 96).
        stmt = select(Vlan.id, Vlan.type).where(
            Vlan.vlan_id == body.vlan, Vlan.is_active.is_(True),
            or_(Vlan.olt_id.is_(None), Vlan.olt_id.in_(live_olts)))
        if scope is not None:
            stmt = stmt.where(or_(Vlan.olt_id.is_(None), Vlan.olt_id.in_(scope)))
        matched = [vid for vid, _t in await db.execute(stmt)]
        types = []
        if matched:
            # Kunci baris VLAN yang cocok FOR SHARE (putaran 115,
            # pola profile di atas): hapus/ubah tipe VLAN memegang
            # FOR UPDATE dan membaca rujukan preset sesudah kunci,
            # jadi preset yang commit lebih dulu terlihat guard-nya
            # dan preset yang menunggu menilai ulang keberadaan
            # dari baris terkunci.
            locked = await db.execute(
                select(Vlan.type, Vlan.is_active).where(
                    Vlan.id.in_(matched)).with_for_update(read=True))
            types = [t for t, active in locked if active]
        if not types:
            raise ValidationAppError(f"VLAN {body.vlan} not found in master VLANs")
        # Nomor yang di semua OLT dalam scope hanya ada sebagai VLAN
        # management tidak akan pernah bisa menjadi VLAN utama saat
        # preset dipakai (authorize menolaknya); tolak di sini supaya
        # preset tidak menjadi jalan buntu. Bila nomor yang sama juga
        # ada sebagai non-management di OLT lain, preset tetap sah dan
        # penjaga per-OLT di authorize yang memutuskan.
        if all(t == "management" for t in types):
            raise ValidationAppError(
                f"VLAN {body.vlan} is a management VLAN, "
                "it cannot be the preset's primary VLAN")


async def create_preset(db: AsyncSession, body: OnuPresetCreate, user: User) -> OnuPresetOut:
    owner_id = _writer_owner(user)
    # Nama spasi saja ditolak, bukan dihidupkan kembali oleh
    # fallback `or body.name` (putaran 115).
    name = body.name.strip() if isinstance(body.name, str) else ""
    if not name or len(name) > 100 or any(
            ord(c) < 32 or ord(c) == 127 for c in name):
        raise ValidationAppError(
            "Preset name must be 1-100 characters without control characters")
    if await repo.preset_name_taken(db, owner_id, name):
        raise ConflictError(f"Preset '{name}' already exists")
    await _validate_preset_refs(db, body, user)
    data = body.model_dump()
    data["name"] = name
    preset = OnuPreset(owner_id=owner_id, **data)
    await _save(db, preset, action="onu_preset.create", entity="onu_preset", user=user,
                after={**body.model_dump(mode="json"), "name": name})
    return _preset_out(preset)


async def update_preset(db: AsyncSession, preset_id: int, body: OnuPresetPatch,
                        user: User) -> OnuPresetOut:
    """PATCH parsial preset: hanya field terkirim yang berubah. Validasi
    nama dan referensi berjalan terhadap keadaan akhir (lama + patch),
    dibangun sebagai OnuPresetCreate supaya aturan create dipakai ulang.
    Scope sama dengan delete: Superadmin bebas, Admin hanya preset miliknya.
    """
    # Gerbang peran service cermin router manager (putaran 121).
    require_manager(user)
    preset_id = payload_id(preset_id, "preset_id")
    preset = await db.get(OnuPreset, preset_id)
    owner = owner_scope_id(user)
    if preset is None or (owner is not None and preset.owner_id != owner):
        raise NotFoundError(f"Preset {preset_id} not found")
    values = body.model_dump(exclude_unset=True)
    # Keadaan akhir dibangun lewat skema create supaya aturan
    # create dipakai ulang, tetapi field warisan baris lama (nama
    # spasi/kontrol, mode di luar pola, VLAN di luar rentang)
    # membuat konstruksi manual ini melempar ValidationError
    # pydantic mentah: PATCH apa pun atas preset warisan itu
    # menjawab 500, bukan 422. Bungkus menjadi galat domain
    # seperti jalur external-id (putaran 145).
    from pydantic import ValidationError as PydanticValidationError

    from app.core.exceptions import format_validation_errors

    try:
        merged = OnuPresetCreate(
            name=values.get("name", preset.name),
            onu_type_id=values.get("onu_type_id", preset.onu_type_id),
            vlan=values.get("vlan", preset.vlan),
            download_profile=values.get("download_profile", preset.download_profile),
            upload_profile=values.get("upload_profile", preset.upload_profile),
            onu_mode=values.get("onu_mode", preset.onu_mode),
            wan_mode=values.get("wan_mode", preset.wan_mode),
            zone_id=values.get("zone_id", preset.zone_id),
            splitter_id=values.get("splitter_id", preset.splitter_id),
        )
    except PydanticValidationError as exc:
        raise ValidationAppError(format_validation_errors(exc.errors())) from exc
    name = _clean_name(merged.name) or merged.name
    taken = await db.scalar(
        select(OnuPreset.id).where(OnuPreset.owner_id == preset.owner_id,
                                   func.lower(OnuPreset.name) == name.lower(),
                                   OnuPreset.id != preset_id))
    if taken is not None:
        raise ConflictError(f"Preset '{name}' already exists")
    await _validate_preset_refs(db, merged, user)
    # Kandidat dari merged kanonis, bukan values mentah: patch
    # termutasi (zone_id="7") sebelumnya lolos validasi merged
    # lalu setattr string ke kolom bigint (putaran 154).
    candidate = {field: getattr(merged, field) for field in values}
    candidate["name"] = name
    changed = effective_changes(preset, candidate)
    if not changed:
        return _preset_out(preset, await repo.count_onus(db, Onu.preset_id == preset.id))
    for field, value in changed.items():
        setattr(preset, field, value)
    await _save(db, preset, action="onu_preset.update", entity="onu_preset", user=user,
                after=changed_after(
                    {**body.model_dump(exclude_unset=True, mode="json"), "name": name},
                    changed))
    return _preset_out(preset, await repo.count_onus(db, Onu.preset_id == preset.id))


async def delete_preset(db: AsyncSession, preset_id: int, user: User) -> None:
    # Gerbang peran service cermin router manager (putaran 121).
    require_manager(user)
    preset_id = payload_id(preset_id, "preset_id")
    preset = await db.get(OnuPreset, preset_id)
    owner = owner_scope_id(user)
    if preset is None or (owner is not None and preset.owner_id != owner):
        raise NotFoundError(f"Preset {preset_id} not found")
    if await repo.count_onus(db, Onu.preset_id == preset_id):
        raise ConflictError("Preset is still used by an ONU and cannot be deleted")
    detached = await repo.detach_deleted_onu_refs(db, Onu.preset_id, preset_id)
    try:
        await db.delete(preset)
        await log_activity(db, action="onu_preset.delete", after=({"detached_deleted_onu_refs": detached} if detached else None), entity_type="onu_preset",
                           entity_id=str(preset_id), success=True, user_id=user.id)
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        if is_fk_violation(exc) or is_unique_violation(exc):
            raise ConflictError("Preset is still in use and cannot be deleted") from exc
        raise
