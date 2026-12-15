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
from sqlalchemy.orm import load_only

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
from app.core.serial import ascii_lower, ascii_lower_sql, ascii_upper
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


def _optional_text_out(value, label: str, max_len: int) -> str | None:
    """Teks opsional tersimpan -> bentuk kanonis jalur tulis.

    Satu definisi _clean_optional_text: spasi tepi dibuang,
    kosong menjadi None, di luar domain tulis (bukan teks,
    kontrol, melebihi kolom) menjadi None, bukan ditampilkan
    apa adanya lalu ditolak 422 saat form menyimpannya kembali
    (putaran 508, pola connection_note putaran 499)."""
    try:
        return _clean_optional_text(value, label, max_len)
    except ValidationAppError:
        return None


def _name_out(value, *, zone: bool = False):
    """Nama master wajib tersimpan -> bentuk kanonis jalur tulis.

    Zone dinormalisasi _clean_zone_name (spasi dirapatkan, `_`
    menjadi spasi, sama seperti cek duplikatnya), master lain
    di-strip seperti clean_name skema. Nama di luar domain tulis
    (bukan teks, hasil kosong, kontrol, melebihi kolom 100)
    tampil apa adanya: nama wajib tidak boleh menjadi None atau
    dikarang, dan barisnya tidak boleh hilang dari daftar
    (putaran 532, pola teks opsional putaran 508)."""
    if not isinstance(value, str):
        return value
    cleaned = _clean_zone_name(value) if zone else value.strip()
    if not cleaned or len(cleaned) > 100 or any(
            ord(c) < 32 or ord(c) == 127 for c in cleaned):
        return value
    return cleaned


def _preset_profile_out(value) -> str | None:
    """Profil preset tersimpan -> teks opsional kanonis, lalu
    pembersih nama profil yang sama dengan baris speed profile:
    spasi-saja/kontrol menjadi None seperti domain tulisnya,
    bukan tampil apa adanya lalu ditolak 422 saat preset
    disimpan kembali (putaran 532)."""
    cleaned = _optional_text_out(value, "Preset profile", 100)
    return clean_profile_name(cleaned) if cleaned else None


def _apply(obj, values: dict) -> None:
    for field, value in values.items():
        setattr(obj, field, value)


# --- zones -------------------------------------------------------------------

def _zone_out(zone: Zone, splitters: int, onus: int) -> ZoneOut:
    return ZoneOut(
        id=zone.id, owner_id=zone.owner_id, name=_name_out(zone.name, zone=True),
        external_id=_optional_text_out(zone.external_id, "ID eksternal", 50),
        latitude=zone.latitude, longitude=zone.longitude,
        splitter_count=splitters, onu_count=onus,
    )


async def list_zones_page(db: AsyncSession, user: User, q: str | None, *,
                          limit=None, offset=0) -> tuple[list[ZoneOut], int]:
    """Halaman daftar zone + total ter-scope (putaran 286).

    Jalur API daftar zone: limit/offset opsional pola
    splitter B256-1, tanpa limit tetap terplafon
    MASTER_LIST_MAX, total jujur untuk X-Total-Count.
    """
    from app.core.pagination import master_limit_offset

    limit, offset = master_limit_offset(limit, offset)
    owner = owner_scope_id(user)
    term = clean_search_term(q)
    rows, total = await repo.list_zones_with_total(
        db, owner, term, limit=limit, offset=offset,
        scope=scope_olt_ids(user))
    return [_zone_out(*r) for r in rows], total


async def get_zone(db: AsyncSession, zone_id: int, user: User) -> ZoneOut:
    zone_id = payload_id(zone_id, "zone_id")
    row = await repo.get_zone_row(db, zone_id, owner_scope_id(user),
                                  scope=scope_olt_ids(user))
    if row is None:
        raise NotFoundError(f"Zone {zone_id} not found")
    return _zone_out(*row)


async def _zone_for_write(db: AsyncSession, zone_id: int, user: User,
                          *, lock: str | None = "share",
                          installed_id: int | None = None) -> Zone:
    zone_id = payload_id(zone_id, "zone_id")
    # Kunci baris zone pada jalur tulis (putaran 294 B294-1):
    # zone adalah satu-satunya master tanpa kunci share, jadi
    # penempelan zone-saja (authorize tanpa splitter, edit info,
    # preset/splitter zone-saja) membaca pemilik tanpa kunci dan
    # lolos di antara probe shared transfer OLT dan commitnya —
    # zone berpindah pemilik sementara rujukan tenant lama baru
    # menempel padanya. FOR SHARE + populate_existing membuat
    # validasi pemilik terserialisasi terhadap kunci FOR UPDATE
    # transfer dan membaca pemilik terbaru sesudah menunggu.
    # Jalur yang menulis baris zone sendiri (update/delete)
    # mengambil FOR UPDATE supaya dua penulis zone tidak
    # deadlock upgrade SHARE->UPDATE. Jalur baca murni
    # (filter daftar) meneruskan lock=None.
    if lock is None:
        # id/owner_id saja (putaran 596): jalur baca murni hanya
        # menilai keberadaan + pemilik di bawah.
        zone = await db.scalar(
            select(Zone).options(load_only(Zone.id, Zone.owner_id))
            .where(Zone.id == zone_id))
    else:
        zone = await db.scalar(
            select(Zone).where(Zone.id == zone_id)
            .with_for_update(read=(lock == "share"))
            .execution_options(populate_existing=True))
    owner = owner_scope_id(user)
    # Zone yang sudah terpasang pada ONU yang sedang diedit
    # (installed_id, putaran 469): penerima akses bersama OLT
    # mengelola ONU itu sama seperti pemilik utama (PRD 3.7),
    # tetapi zone-nya milik pemilik utama, jadi menilai ulang
    # kepemilikan nilai yang tidak berubah menjawab 404 dan
    # mengunci edit field lain. Keberadaan + kunci share tetap
    # dinilai; menempelkan zone milik orang lain yang baru
    # (zone_id != installed_id) tetap 404.
    if zone is None or (owner is not None and zone.owner_id != owner
                        and zone_id != installed_id):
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
    zone = await _zone_for_write(db, zone_id, user, lock="update")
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


async def require_zone(db: AsyncSession, zone_id: int, user: User,
                       *, installed_id: int | None = None) -> Zone:
    """Zone terlihat pemanggil, tanpa hitungan daftar.

    Validasi rujukan jalur tulis ONU (edit info) hanya butuh
    keberadaan + scope pemilik; get_zone ikut membayar agregasi
    hitungan splitter/ONU per baris yang tidak pernah dibaca
    pemanggil validasi. Pesan dan scope sama persis dengan
    get_zone/_zone_for_write. installed_id adalah zone yang
    sudah terpasang pada ONU yang diedit: mempertahankannya
    tidak dinilai kepemilikannya (putaran 469, lihat
    _zone_for_write).
    """
    return await _zone_for_write(db, zone_id, user,
                                 installed_id=installed_id)


async def require_splitter(db: AsyncSession, splitter_id: int,
                           user: User,
                           *, installed_id: int | None = None) -> Splitter:
    """Splitter terlihat pemanggil, tanpa daftar ONU-nya.

    Pasangan require_zone: get_splitter ikut memuat seluruh ONU
    terpasang splitter (baris tak terbatas sebesar kapasitas
    splitter) hanya untuk membuktikan splitter itu ada dan
    terlihat. Scope dan pesan sama persis dengan get_splitter.
    installed_id adalah splitter yang sudah terpasang pada ONU
    yang diedit: mempertahankannya tidak dinilai kepemilikan
    zone-nya (putaran 469, pasangan require_zone), keberadaannya
    tetap dinilai.
    """
    splitter_id = payload_id(splitter_id, "splitter_id")
    if installed_id is not None and splitter_id == installed_id:
        row = await repo.get_splitter_row(db, splitter_id, None, None)
    else:
        row = await repo.get_splitter_row(
            db, splitter_id, owner_scope_id(user), scope_olt_ids(user))
    if row is None:
        raise NotFoundError(f"Splitter {splitter_id} not found")
    return row[0]


async def delete_zone(db: AsyncSession, zone_id: int, user: User) -> None:
    # Gerbang peran service cermin router manager (putaran 121).
    require_manager(user)
    zone = await _zone_for_write(db, zone_id, user, lock="update")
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

def _onu_type_out(t: OnuType, onus: int, presets: int = 0) -> OnuTypeOut:
    # Konstruksi langsung (putaran 376 E, pola _zone_out):
    # dict-comp atas model_fields + getattr + set pengecualian
    # per baris daftar terplafon MASTER_LIST_MAX adalah dict
    # perantara murni; validasi skema yang sama berjalan satu
    # kali di konstruktor dan model keluarannya identik.
    return OnuTypeOut(
        id=t.id, pon_type=t.pon_type, name=_name_out(t.name),
        eth_ports=t.eth_ports, wifi_ssids=t.wifi_ssids,
        voip_ports=t.voip_ports, catv=t.catv, capability=t.capability,
        allow_custom_profiles=t.allow_custom_profiles,
        is_active=t.is_active, onu_count=onus, preset_count=presets,
    )


def _onu_type_outs(rows):
    # preset_count datang bersama baris halaman/detail dari
    # statement yang sama (putaran 556 E, ter-scope pemilik di
    # repository): tidak ada GROUP BY preset terpisah lagi.
    return [_onu_type_out(t, n, presets) for t, n, presets in rows]


_PON_TYPE_VALUES = ("gpon", "epon", "xgpon", "xgspon")


def _validate_pon_type(pon_type):
    """Gerbang filter PON (putaran 302 A302-4): nilai di luar
    katalog PON_TYPES 422, bukan daftar kosong diam-diam.
    Router membatasi pattern yang sama untuk jalur API."""
    if pon_type is not None and pon_type not in _PON_TYPE_VALUES:
        raise ValidationAppError(
            "pon_type must be gpon, epon, xgpon, or xgspon")
    return pon_type


async def list_onu_types_page(db: AsyncSession, q: str | None,
                              active_only: bool, user: User | None = None,
                              pon_type: str | None = None, *,
                              limit=None, offset=0
                              ) -> tuple[list[OnuTypeOut], int]:
    """Halaman daftar tipe ONU + total terfilter (putaran
    286): jalur API terplafon MASTER_LIST_MAX tanpa limit.
    Halaman, total, onu_count, dan preset_count satu statement
    (putaran 556 E), jadi snapshot REPEATABLE READ putaran 328
    yang dulu menyelaraskan statement halaman dengan GROUP BY
    preset sesudahnya tidak lagi dibayar: satu statement adalah
    snapshotnya sendiri."""
    from app.core.pagination import master_limit_offset

    if not isinstance(active_only, bool):
        raise ValidationAppError("active_only must be true or false")
    pon_type = _validate_pon_type(pon_type)
    limit, offset = master_limit_offset(limit, offset)
    scope = scope_olt_ids(user) if user is not None else None
    term = clean_search_term(q)
    rows, total = await repo.list_onu_types_with_total(
        db, term, active_only, scope, pon_type,
        limit=limit, offset=offset,
        preset_owner_id=owner_scope_id(user) if user is not None else None)
    return _onu_type_outs(rows), total


async def get_onu_type(db: AsyncSession, type_id: int,
                       user: User | None = None) -> OnuTypeOut:
    type_id = payload_id(type_id, "type_id")
    scope = scope_olt_ids(user) if user is not None else None
    # preset_count ikut statement detail (putaran 556 E):
    # bentuk lama membayar GROUP BY preset kedua tanpa snapshot,
    # jadi hitungannya bisa menilai saat lain dari onu_count.
    row = await repo.get_onu_type_row(
        db, type_id, scope,
        preset_owner_id=owner_scope_id(user) if user is not None else None)
    if row is None:
        raise NotFoundError(f"ONU type {type_id} not found")
    return _onu_type_out(row[0], row[1], row[2])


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
    if name and ascii_lower(name.strip()) != ascii_lower(onu_type.name.strip()):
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
    # Kunci FOR UPDATE seperti update_onu_type (putaran 297):
    # probe pemakaian dan DELETE harus atomik terhadap jalur
    # pengikat yang membaca baris ini FOR SHARE (authorize,
    # aksi onu-type fase tulis balik). Bacaan polos membiarkan
    # probe menghitung 0 sebelum ikatan commit lalu DELETE
    # menabrak FK ikatan itu (atau menghapus baris di bawah
    # tulis balik yang sedang berjalan).
    onu_type = await db.scalar(
        select(OnuType).where(OnuType.id == type_id)
        .with_for_update()
        .execution_options(populate_existing=True))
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

def _splitter_code_out(code) -> str | None:
    """Code splitter tersimpan -> bentuk kanonis jalur tulis
    (_canonical_splitter_code: huruf besar ber-dash, spasi tepi
    dibuang, kosong menjadi None); di luar domain tulis menjadi
    None seperti _optional_text_out (putaran 508)."""
    try:
        return _canonical_splitter_code(code)
    except ValidationAppError:
        return None


def _splitter_out(s: Splitter, zone_name: str | None, parent_name: str | None,
                  onus: int) -> SplitterOut:
    # Konstruksi langsung (putaran 376 E, pola _zone_out):
    # dict-comp atas model_fields + getattr + set pengecualian
    # per baris daftar splitter terplafon MASTER_LIST_MAX
    # adalah dict perantara murni; validasi skema yang sama
    # (termasuk FiniteFloat) berjalan satu kali di konstruktor.
    return SplitterOut(
        id=s.id, name=_name_out(s.name), code=_splitter_code_out(s.code),
        type=s.type, ratio=s.ratio,
        capacity=s.capacity, zone_id=s.zone_id,
        zone_name=_name_out(zone_name, zone=True) if zone_name else zone_name,
        parent_id=s.parent_id,
        parent_name=_name_out(parent_name) if parent_name else parent_name, olt_id=s.olt_id,
        pon_port_id=s.pon_port_id,
        location=_optional_text_out(s.location, "Splitter location", 255),
        latitude=s.latitude, longitude=s.longitude,
        insertion_loss_db=s.insertion_loss_db,
        notes=_optional_text_out(s.notes, "Splitter note", 500),
        onu_count=onus,
    )


def _splitter_zone_filter(zone_id: int | None) -> int | None:
    """Id kanonis zone_id eksplisit daftar splitter, sinkron
    tanpa query: putusan keberadaan/scope pemilik zone ikut
    statement halaman repo sebagai kolom EXISTS (putaran 550),
    bukan probe entitas Zone terpisah. Filter zone yang tidak
    ada/di luar scope pemilik tetap 404 dari gerbang itu, bukan
    daftar kosong seolah zone itu tidak punya splitter (pola A1
    filter olt_id daftar lain). Id kanonis diteruskan ke repo
    (putaran 121/151): string digit pemanggil non-router tidak
    boleh mentah ke perbandingan kolom bigint, dan bentuk id
    rusak tetap 422 sebelum query apa pun."""
    if zone_id is None:
        return None
    return payload_id(zone_id, "zone_id")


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
    from app.core.pagination import master_limit_offset

    # Batas eksplisit router splitter tetap 1000; tanpa
    # limit jalur API kini terplafon MASTER_LIST_MAX
    # (putaran 286), bukan seluruh daftar tanpa batas.
    limit, offset = master_limit_offset(limit, offset, explicit_max=1000)
    zone_id = _splitter_zone_filter(zone_id)
    owner = owner_scope_id(user)
    term = clean_search_term(q)
    scope = scope_olt_ids(user)
    rows, total = await repo.list_splitters_with_total(
        db, owner, term, zone_id, scope, limit=limit, offset=offset)
    return [_splitter_out(*r) for r in rows], total


async def get_splitter(db: AsyncSession, splitter_id: int, user: User) -> SplitterDetail:
    splitter_id = payload_id(splitter_id, "splitter_id")
    # Baris splitter + onu_count fisik + daftar ONU ter-scope
    # satu statement (putaran 559 E): bentuk lama dua statement
    # tanpa snapshot bersama, jadi splitter yang dihapus/
    # berpindah pemilik di antaranya tetap menyajikan daftar
    # ONU-nya dan hitungan bisa menilai saat lain dari daftar.
    found = await repo.get_splitter_detail(
        db, splitter_id, owner_scope_id(user), scope_olt_ids(user))
    if found is None:
        raise NotFoundError(f"Splitter {splitter_id} not found")
    row, onus = found
    return SplitterDetail(
        **_splitter_out(*row).model_dump(),
        onus=[SplitterOnu(id=onu_id, serial_number=serial,
                          name=_optional_text_out(name, "ONU name", 100),
                          customer_name=_optional_text_out(
                              customer_name, "Customer name", 255),
                          splitter_port=splitter_port)
              for onu_id, serial, name, customer_name, splitter_port
              in onus],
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
    # Kunci OLT FOR SHARE sebelum kunci splitter apa pun
    # (putaran 298): urutan kunci global OLT -> splitter ->
    # zone sama dengan transfer OLT (B294-1), jadi tulis
    # splitter yang mengikat OLT terserialisasi terhadap
    # hapus/transfer/pencabutan akses OLT tanpa deadlock
    # urutan terbalik. Cek tanpa kunci sebelumnya membiarkan
    # OLT berpindah pemilik di antara cek dan commit.
    if eff.get("olt_id") is not None and (
            touched is None or touched & {"olt_id", "pon_port_id"}):
        if not await olt_repo.exists_active_share(
                db, eff["olt_id"], scope_olt_ids(user)):
            raise NotFoundError(
                f"OLT {eff['olt_id']} not found or out of scope")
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
    # Buat splitter anak: kunci baris induk FOR SHARE sebelum
    # pemeriksaan induk apa pun (putaran 294 B294-3). Jalur
    # create tidak masuk blok kunci di atas (splitter_id None),
    # jadi tipe/zone/OLT/PON induk dinilai dari potret tanpa
    # kunci: sisipan anak mengambil KEY SHARE FK yang kompatibel
    # dengan UPDATE pindah/turun-tipe induk, dan anak bisa
    # commit terikat keadaan induk lama sementara induk
    # berpindah. FOR SHARE bertabrakan dengan FOR UPDATE jalur
    # pindah induk, jadi kedua urutan terserialisasi dan bacaan
    # induk sesudah kunci adalah keadaan ter-commit terbaru.
    # Kunci diambil sebelum cek zone supaya urutan kunci
    # splitter->zone sama dengan jalur tulis lain (transfer
    # OLT mengunci splitter sebelum zone).
    if splitter_id is None and eff.get("parent_id") is not None:
        bind = getattr(db, "bind", None)
        if getattr(getattr(bind, "dialect", None), "name", None) == "postgresql":
            await db.execute(select(Splitter.id).where(
                Splitter.id == eff["parent_id"]).with_for_update(read=True))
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
        # Penelusuran ini hanya sah di bawah kunci advisory
        # reparent (putaran 298, diambil update_splitter sebelum
        # kunci baris): kunci pasangan (splitter, induk) saja
        # tidak menutup siklus multi-node dari pasangan lepas
        # (B induk C dan D induk A bersamaan atas A->B, C->D
        # yang sudah ada: tidak ada baris bersama yang dikunci,
        # kedua penelusuran membaca rantai lama, keduanya
        # commit menjadi siklus A->B->C->D->A). Leluhur dibaca
        # populate_existing supaya parent_id dari identity map
        # pra-kunci tidak menutupi reparent yang baru commit.
        if splitter_id is not None:
            seen = set()
            current_obj = parent_obj
            while current_obj is not None and current_obj.parent_id is not None\
                    and current_obj.id not in seen:
                if current_obj.parent_id == splitter_id:
                    raise ValidationAppError(
                        "Parent splitter forms a cycle (its parent is a descendant of this splitter)")
                seen.add(current_obj.id)
                # id/parent_id saja (putaran 596): penelusuran
                # siklus hanya mengikuti rantai induk. Bacaan
                # kolom tidak menyentuh identity map, jadi
                # parent_id pra-kunci tidak menutupi reparent
                # yang baru commit, persis maksud
                # populate_existing bentuk lama.
                current_obj = (await db.execute(select(
                    Splitter.id, Splitter.parent_id).where(
                    Splitter.id == current_obj.parent_id))).first()
    scope = scope_olt_ids(user)
    olt_id = eff.get("olt_id")
    # Keberadaan+scope OLT sudah dinilai terkunci FOR SHARE di
    # awal fungsi (putaran 298); blok ini hanya menilai PON.
    pon_port_id = eff.get("pon_port_id")
    if pon_port_id is not None and (touched is None or touched & {"olt_id", "pon_port_id"}):
        # olt_id saja (putaran 595): gerbang ini hanya menilai
        # kepemilikan OLT PON; entitas penuh ikut menarik
        # description/ifindex/state yang tidak dibaca. olt_id
        # NOT NULL, jadi None persis berarti baris hilang.
        pon_olt_id = await db.scalar(select(PonPort.olt_id).where(
            PonPort.id == pon_port_id))
        if pon_olt_id is None:
            raise NotFoundError(f"PON port {pon_port_id} not found")
        if olt_id is None:
            # PON selalu milik satu OLT: splitter ber-PON tanpa OLT
            # adalah keadaan tak konsisten (daftar ter-scope OLT
            # menyembunyikannya, pemindahan ONU membacanya sebagai
            # tanpa OLT). Tolak jujur, jangan menebak OLT-nya.
            raise ValidationAppError(
                "PON port must include its owning OLT")
        if pon_olt_id != olt_id:
            raise ValidationAppError("PON port does not belong to the selected OLT")
        if not await olt_repo.exists_active_share(db, pon_olt_id, scope):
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
            # Seluruh turunan dinilai, bukan hanya anak langsung
            # (putaran 322 B322-2): rantai A(OLT 1) -> B(tanpa
            # ikatan) -> C(OLT 1) lolos penjaga anak-langsung
            # saat A dipindah ke OLT 2, meninggalkan C terikat
            # OLT 1 di bawah akar OLT 2 — persis pasangan yang
            # penjaga ini menolak dari sisi turunan. CTE
            # rekursif menuruni parent_id dari splitter ini.
            # UNION (distinct), bukan UNION ALL (putaran 463):
            # siklus parent_id warisan/suntingan manual yang
            # memuat splitter ini membuat UNION ALL menghasilkan
            # id yang sama tanpa henti dan PATCH menggantung di
            # query ini (engine tanpa statement_timeout), sama
            # seperti penelusuran leluhur di atas yang sudah
            # berpenjaga seen. Konsumennya hanya probe LIMIT 1,
            # jadi dedupe tidak mengubah hasil pohon normal.
            descendants = select(Splitter.id).where(
                Splitter.parent_id == splitter_id).cte(
                    "splitter_descendants", recursive=True)
            descendants = descendants.union(
                select(Splitter.id).where(
                    Splitter.parent_id == descendants.c.id))
            child_conflict = await db.scalar(
                select(Splitter.id).where(
                    Splitter.id.in_(select(descendants.c.id)),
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
    Hanya a-z yang diangkat (ascii_upper, putaran 660):
    str.upper() memetakan ß menjadi SS sehingga kode "ß01"
    tersimpan sebagai kode splitter lain "SS01", dan ekspansinya
    membuat kode 50 karakter menjadi 100 karakter yang meledak
    StringDataRightTruncation pada kolom String(50).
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
    return odp_code or ascii_upper(cleaned)


async def _lock_splitter_reparent(db: AsyncSession) -> None:
    """Kunci advisory transaksi untuk semua reparent splitter
    (putaran 298).

    Penjaga siklus menelusuri rantai leluhur calon induk,
    tetapi kunci baris pasangan (splitter, induk) tidak
    menyerialkan dua reparent berpasangan lepas yang bersama
    membentuk siklus multi-node (A->B dan C->D sudah ada;
    B induk C bersamaan D induk A: tidak ada baris bersama,
    kedua penelusuran lolos atas rantai lama). Satu kunci
    advisory global menyerialkan semua reparent sampai
    commit; reparent adalah aksi operator langka, jadi
    serialisasi global tidak terasa. Kunci WAJIB diambil
    sebelum kunci baris splitter mana pun: pemegang advisory
    yang menunggu baris milik reparent lain yang menunggu
    advisory adalah deadlock. Sesi non-Postgres (fake tes)
    melewati kunci."""
    bind = getattr(db, "bind", None)
    if getattr(getattr(bind, "dialect", None), "name", None) != "postgresql":
        return
    await db.execute(
        text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
        {"key": "nexfiber_splitter_reparent"})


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
    if not code and zone_id is None and name:
        # Ember auto-provision tanpa kode dan tanpa zone (putaran
        # 290): bentuk ini sebelumnya tanpa kunci sama sekali,
        # sehingga dua sinkron bersamaan sama-sama lolos _find
        # lalu sama-sama insert baris master ganda. Embernya
        # (olt, kunci nama) cermin indeks uq_splitter_nz_name.
        keys.append(
            f"nexfiber_splitter_name_nz:{olt_id}:"
            f"{_splitter_name_key(name)}")
    return keys


async def _check_splitter_name_unique(db: AsyncSession, zone_id: int | None,
                                      name: str, skip_id: int | None,
                                      *, code: str | None = None,
                                      olt_id: int | None = None) -> None:
    """Splitter manual: (zone, nama ternormalisasi) tidak boleh ganda.

    Indeks unik lama hanya menutup baris ber-code; tanpa cek ini dua
    splitter manual bernama sama di zone yang sama bisa dibuat dan
    pencocokan sinkron dari nama bisa memilih baris yang salah.
    Kunci nama memakai _splitter_name_key satu definisi (putaran
    115; salinan _normalized_splitter_name yang identik dibuang).

    Ember tanpa zone dan tanpa code (auto-provision, putaran
    290): identitasnya (olt, nama ternormalisasi) cermin indeks
    uq_splitter_nz_name, jadi rename/clear-code splitter hasil
    auto-provision tidak bisa membuat master ganda yang
    pencocokan sinkronnya ambigu. Splitter berkode tanpa zone
    dinilai cek kode, bukan cek nama ini.
    """
    if not name:
        return
    if zone_id is None and code:
        return
    # Hanya kolom name: zone besar bisa berisi ratusan splitter dan
    # perbandingan ternormalisasi tidak butuh entitas penuh.
    if zone_id is not None:
        stmt = select(Splitter.name).where(Splitter.zone_id == zone_id)
    else:
        stmt = select(Splitter.name).where(
            Splitter.zone_id.is_(None), Splitter.code.is_(None),
            Splitter.olt_id.is_(olt_id) if olt_id is None
            else Splitter.olt_id == olt_id)
    if skip_id is not None:
        stmt = stmt.where(Splitter.id != skip_id)
    target = _splitter_name_key(name)
    for other_name in (await db.execute(stmt)).scalars().all():
        if _splitter_name_key(other_name) == target:
            raise ConflictError(
                f"Splitter '{name}' already exists in this zone"
                if zone_id is not None else
                f"Splitter '{name}' already exists on this OLT")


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
    # Kunci advisory reparent + kunci OLT FOR SHARE diambil
    # SEBELUM kunci baris splitter (putaran 298): advisory
    # menyerialkan reparent multi-node (lihat
    # _lock_splitter_reparent) dan kunci OLT menjaga urutan
    # global OLT -> splitter terhadap transfer OLT. Nilai
    # patch diintip dari body; validasi penuhnya tetap di
    # bawah sesudah kunci baris.
    peek = body.model_dump(exclude_unset=True)
    if "parent_id" in peek:
        await _lock_splitter_reparent(db)
    if {"olt_id", "pon_port_id"} & set(peek):
        eff_olt = peek.get("olt_id", splitter.olt_id)
        if eff_olt is not None:
            eff_olt = payload_id(eff_olt, "olt_id")
            if not await olt_repo.exists_active_share(
                    db, eff_olt, scope_olt_ids(user)):
                raise NotFoundError(
                    f"OLT {eff_olt} not found or out of scope")
    # Kunci baris splitter selama cek invariant + tulis (D5):
    # pon_change_zone mengunci baris yang sama sebelum mengubah zone
    # ONU massal, jadi pasangan zone splitter-ONU tidak balapan.
    # Kunci membaca entitas dengan populate_existing lalu
    # visibilitas dinilai ulang (putaran 294 B294-2): bentuk
    # lama mengunci id-saja tanpa menyegarkan entitas dari
    # get_splitter_row, jadi keadaan akhir PATCH (eff di
    # _check_refs, zone/OLT/PON/induk) dinilai dari potret
    # pra-kunci dan PATCH induk bisa lolos dengan zone efektif
    # basi sesudah commit bersamaan.
    bind = getattr(db, "bind", None)
    if getattr(getattr(bind, "dialect", None), "name", None) == "postgresql":
        locked = await db.scalar(select(Splitter).where(
            Splitter.id == splitter_id).with_for_update()
            .execution_options(populate_existing=True))
        if locked is None:
            raise NotFoundError(f"Splitter {splitter_id} not found")
        row = await repo.get_splitter_row(db, splitter_id, owner_scope_id(user),
                                  scope_olt_ids(user))
        if row is None:
            raise NotFoundError(f"Splitter {splitter_id} not found")
        splitter = row[0]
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
            db, eff_zone, eff_name, splitter_id,
            code=eff_code, olt_id=eff_olt)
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
    # Kunci baris FOR UPDATE sebelum probe (putaran 325
    # B325-5): delete_splitter adalah satu-satunya hapus
    # master tanpa kunci baris, jadi pengikat ONU yang commit
    # di antara probe dan DELETE menabrak FK menjadi 409
    # generik, dan splitter yang berpindah zone tenant lain
    # di antara baca scope dan DELETE ikut terhapus atas
    # keputusan scope basi. Kunci menyerialkan terhadap
    # pengikat/pengubah (keduanya FOR UPDATE), lalu
    # visibilitas dibaca ulang dari keadaan terkunci.
    await db.scalar(select(Splitter.id).where(
        Splitter.id == splitter_id).with_for_update())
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
    # ascii_lower, bukan lower(): lower() memetakan K (U+212A)
    # menjadi k, zone "Kantor" menyatu "Kantor" (putaran 672).
    return ascii_lower(" ".join(name.replace("_", " ").split()))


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
    translate(btrim(regexp_replace(name, '[_\\s]+', ' ', 'g')),
    'ABC...Z', 'abc...z')),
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
        # translate(name, ...): varian legacy "Kecamatan_Selogiri" dan
        # "Kecamatan Selogiri" sama-sama cocok. Urutan id membuat
        # pilihan deterministik dan sama dengan jalur transfer
        # (putaran 178); tanpa urutan, pilihan mengikuti urutan
        # fisik DB.
        # id saja (putaran 596): pemanggil hanya memakai zone.id;
        # nama hanya predikat pencarian.
        return await db.scalar(
            select(Zone).options(load_only(Zone.id)).where(
                Zone.owner_id == owner_id,
                ascii_lower_sql(func.btrim(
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
# Digit kode hanya ASCII (putaran 659): \d menerima digit desimal
# Unicode, jadi "WNG-٠١B٠٣٠١" terbaca berkode sendiri yang tidak
# pernah cocok dengan master ASCII "WNG-01B0301" dan sinkron membuat
# splitter duplikat; digit Unicode di ekor juga ditelan sebagai digit
# kode berikutnya. Lookahead menolak sisa alfanumerik Unicode apa pun
# menempel sesudah kode, sama seperti sisa ASCII.
_ODP_CODE_RE = re.compile(r"^\s*([A-Za-z]{2,5})-?([0-9]{2}[A-Za-z][0-9]{3,5})(?![^\W_])[\s_\-]*(.*)$", re.S)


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
    # ascii_upper, bukan str.upper() (putaran 667, pola 660):
    # kode manual "ßX-01B0101" tersimpan apa adanya, tetapi
    # upper() melipatnya menjadi "SSX-01B0101" sehingga token
    # device berkode SSX cocok ke master splitter lain.
    return ascii_upper(row_code or "") == code \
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
    # Indeks ember sekali per panggilan (putaran 480 E): bentuk
    # lama memindai seluruh baris hasil statement untuk tiap
    # token berbeda, dengan regex split_odp_name di dalam
    # _coded_splitter_matches per baris per token berkode dan
    # _splitter_name_key per baris per token tanpa kode, pada
    # siklus sinkron metadata semenit. Ember kode adalah
    # himpunan persis baris yang bisa lolos
    # _coded_splitter_matches untuk kode itu: nama berawalan
    # kode dinilai dari kode namanya, nama tanpa awalan kode
    # dari kolom code-nya; saringan awalan mentah, label, dan
    # OLT tetap dinilai helper yang sama atas ember itu.
    # Ember tanpa kode berkunci (kunci nama, zone) yang sama
    # persis dengan predikat jalur tanpa kode.
    by_code: dict[str, list] = {}
    by_name_zone: dict[tuple, list] = {}
    if reqs:
        for r in rows:
            name_code, _label = split_odp_name(r.name)
            # ascii_upper, bukan upper() (putaran 667): ember
            # kode non-ASCII tidak boleh menyatu ke ember ASCII.
            effective = name_code if name_code is not None \
                else ascii_upper(r.code or "") or None
            if effective:
                by_code.setdefault(effective, []).append(r)
            by_name_zone.setdefault(
                (_splitter_name_key(r.name), r.zone_id), []).append(r)
    found: dict = {}
    legacy_needed: set = set()
    candidate_zone_ids: set = set()
    for key, name, zone_id in reqs:
        code, label, full, display = splitter_name_parts(name or "")
        picked = None
        if code:
            cands = [r for r in by_code.get(code, ())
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
            cands = list(by_name_zone.get((name_key, zone_id), ()))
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
            # Kolom identitas + ikatan saja (putaran 596):
            # pencocokan membaca name/code/olt_id, pemenang
            # dimutasi name/code, pemanggil membaca
            # id/pon_port_id/zone_id.
            rows = (await db.execute(
                select(Splitter).options(load_only(
                    Splitter.id, Splitter.name, Splitter.code,
                    Splitter.olt_id, Splitter.zone_id,
                    Splitter.pon_port_id)).where(or_(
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
        stmt = select(Splitter).options(load_only(
            Splitter.id, Splitter.name, Splitter.code,
            Splitter.olt_id, Splitter.zone_id,
            Splitter.pon_port_id)).where(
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
                            == ascii_upper(effective_code),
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
# Batas token dan digit ASCII (putaran 616): bentuk lama tanpa
# batas membaca catv-1x sebagai catv True, xeth-... sebagai
# layout utuh, dan digit Unicode ikut terparse int(), layout
# karangan tersimpan ke katalog. Pemisah sesudah angka catv
# (mis. -rev2) tetap sah.
_ONU_TYPE_LAYOUT_RE = re.compile(
    r"(?<![A-Za-z0-9])eth-([0-9]+)-pots-([0-9]+)-catv-([0-9]+)(?![A-Za-z0-9])",
    re.I)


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
    # Potongan yang jatuh tepat sesudah spasi/tanda hubung tidak
    # boleh menyimpan spasi ekor: baris seperti itu tidak ditemukan
    # lagi oleh pencarian nama bersih dan katalog terbelah dua
    # (putaran 445, pola zone_display_and_key).
    name = full[:100].rstrip("- ").strip()
    if not name:
        return None

    async def _find() -> OnuType | None:
        # btrim menemukan baris lama ber-spasi tepi; urutan id
        # membuat pilihan deterministik bila duplikat lama terlanjur
        # ada, sama seperti _find zone.
        # id saja (putaran 596): pemanggil sinkron hanya memakai
        # type_row.id; nama hanya predikat pencarian.
        return await db.scalar(
            select(OnuType).options(load_only(OnuType.id)).where(
                # ascii_lower (putaran 673): tipe warisan "K609"
                # bukan katalog "K609".
                ascii_lower_sql(func.btrim(OnuType.name))
                == ascii_lower(name))
            .order_by(OnuType.id).limit(1))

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
    # Konstruksi langsung, bukan model_validate(preset) lalu
    # model_copy (putaran 373 E): daftar preset terplafon 5.000
    # baris dan introspeksi from_attributes + salinan model per
    # baris terukur 107 ms per 5.000 baris, konstruksi langsung
    # 30 ms dengan validasi skema yang sama satu kali. Atribut
    # hilang diteruskan None supaya tetap galat validasi seperti
    # jalur lama; profil di luar domain tulis menjadi None lewat
    # _preset_profile_out (putaran 532).
    download = getattr(preset, "download_profile", None)
    upload = getattr(preset, "upload_profile", None)
    return OnuPresetOut(
        id=getattr(preset, "id", None),
        owner_id=getattr(preset, "owner_id", None),
        name=_name_out(getattr(preset, "name", None)),
        onu_type_id=getattr(preset, "onu_type_id", None),
        vlan=getattr(preset, "vlan", None),
        download_profile=_preset_profile_out(download),
        upload_profile=_preset_profile_out(upload),
        onu_mode=getattr(preset, "onu_mode", None),
        wan_mode=getattr(preset, "wan_mode", None),
        zone_id=getattr(preset, "zone_id", None),
        splitter_id=getattr(preset, "splitter_id", None),
        onu_count=onu_count,
    )


async def list_presets_page(db: AsyncSession, user: User,
                            q: str | None = None, *,
                            limit=None, offset=0
                            ) -> tuple[list[OnuPresetOut], int]:
    """Halaman daftar preset + total ter-scope (putaran
    286): jalur API terplafon MASTER_LIST_MAX tanpa limit.
    q (putaran 302 A302-3) menyaring nama di server; total
    memakai saringan yang sama."""
    from app.core.pagination import master_limit_offset

    term = clean_search_term(q)
    limit, offset = master_limit_offset(limit, offset)
    owner = owner_scope_id(user)
    rows, total = await repo.list_presets_with_total(
        db, owner, term, limit=limit, offset=offset,
        scope=scope_olt_ids(user))
    return [_preset_out(p, n) for p, n in rows], total


async def _lock_preset_profile_refs(db: AsyncSession, body, user: User) -> set:
    """Kunci FOR SHARE baris profil yang cocok dengan rujukan nama
    preset (putaran 320 A4): urutan kunci global profil -> preset
    sama dengan ganti nama profil (profil FOR UPDATE lalu tulis
    preset perujuk), jadi PATCH preset yang mengunci profil lebih
    dulu tidak lagi membentuk siklus deadlock dengan ganti nama.
    Mengembalikan himpunan (direction, nama bersih) yang dikunci
    supaya pemanggil bisa mendeteksi rujukan yang berubah sesudah
    baris preset dikunci."""
    scope = scope_olt_ids(user)
    live_olts = select(Olt.id).where(Olt.deleted_at.is_(None))
    locked_refs: set = set()
    for field, direction in (("download_profile", "download"),
                             ("upload_profile", "upload")):
        value = getattr(body, field)
        if not value:
            continue
        cleaned = ascii_lower(clean_profile_name(value) or value)
        stmt = select(SpeedProfile.id, SpeedProfile.name).where(
            SpeedProfile.direction == direction,
            SpeedProfile.is_active.is_(True),
            or_(SpeedProfile.olt_id.is_(None),
                SpeedProfile.olt_id.in_(live_olts)))
        if scope is not None:
            stmt = stmt.where(or_(SpeedProfile.olt_id.is_(None),
                                  SpeedProfile.olt_id.in_(scope)))
        matched = [pid for pid, name in await db.execute(stmt)
                   if ascii_lower(clean_profile_name(name) or name) == cleaned]
        if matched:
            await db.execute(
                select(SpeedProfile.id).where(
                    SpeedProfile.id.in_(matched))
                .order_by(SpeedProfile.id)
                .with_for_update(read=True))
        locked_refs.add((direction, cleaned))
    return locked_refs


def _preset_profile_ref_names(body) -> set:
    refs = set()
    for field, direction in (("download_profile", "download"),
                             ("upload_profile", "upload")):
        value = getattr(body, field)
        if value:
            refs.add((direction, ascii_lower(clean_profile_name(value) or value)))
    return refs


async def _live_scoped_olt_ids(db: AsyncSession, olt_ids, scope) -> set[int]:
    """Id OLT hidup dan di dalam scope dari himpunan kandidat.

    Satu query IN menggantikan scalar keanggotaan per baris
    terkunci (putaran 322 B322-1): validasi preset menilai
    baris profil/VLAN senama lintas OLT di bawah kunci
    FOR SHARE, dan query per baris memanjangkan pegangan
    kunci itu linier terhadap jumlah baris cocok."""
    ids = {int(i) for i in olt_ids if i is not None}
    if not ids:
        return set()
    stmt = select(Olt.id).where(
        Olt.id.in_(ids), Olt.deleted_at.is_(None))
    if scope is not None:
        stmt = stmt.where(Olt.id.in_(scope))
    return {int(i) for i in (await db.execute(stmt)).scalars()}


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
    # Cek zone sesudah kunci splitter di bawah (putaran 294
    # B294-1): urutan kunci splitter->zone sama dengan transfer
    # OLT dan jalur tulis splitter, jadi tidak ada siklus
    # deadlock SHARE/UPDATE antar jalur penempelan.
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
    if body.zone_id is not None:
        await _zone_for_write(db, body.zone_id, user)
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
        cleaned = ascii_lower(clean_profile_name(value) or value)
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
                   if ascii_lower(clean_profile_name(name) or name) == cleaned]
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
                select(SpeedProfile.name, SpeedProfile.is_active,
                       SpeedProfile.olt_id).where(
                    SpeedProfile.id.in_(matched)).with_for_update(read=True))
            # Nilai ulang keanggotaan OLT/scope dari baris terkunci
            # (putaran 320 A1): pindah OLT yang commit selama kunci
            # SHARE menunggu mengubah olt_id tanpa mengubah nama,
            # jadi penilaian nama+aktif saja meloloskan preset yang
            # menunjuk profil di luar scope pemiliknya (terdampar,
            # tidak pernah cocok saat authorize). Pindah itu memegang
            # FOR UPDATE baris yang sama, jadi sesudah kunci SHARE
            # didapat baris terkunci adalah keadaan ter-commit
            # terbaru dan keanggotaannya dinilai persis query
            # pencocokan awal di atas.
            locked_rows = list(locked)
            # Keanggotaan OLT dinilai satu query IN atas himpunan
            # olt_id terkunci (putaran 322 B322-1): scalar per
            # baris memanjangkan pegangan kunci FOR SHARE linier
            # terhadap baris senama lintas OLT dan menahan
            # penulis profil yang menunggu FOR UPDATE.
            member_olt_ids = await _live_scoped_olt_ids(
                db, {olt_id for _n, _a, olt_id in locked_rows
                     if olt_id is not None}, scope)
            kept = []
            for name, active, olt_id in locked_rows:
                if not active or ascii_lower(clean_profile_name(name) or name) != cleaned:
                    continue
                if olt_id is not None and olt_id not in member_olt_ids:
                    continue
                kept.append(name)
            matched = kept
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
                select(Vlan.type, Vlan.is_active, Vlan.olt_id).where(
                    Vlan.id.in_(matched)).with_for_update(read=True))
            # Keanggotaan OLT/scope dinilai ulang dari baris
            # terkunci seperti profil di atas (putaran 320 A1):
            # hapus OLT bersamaan mengunci baris VLAN-nya, jadi
            # sesudah kunci SHARE didapat baris yang OLT-nya sudah
            # terhapus/dikeluarkan dari scope tidak lagi dihitung
            # ada bagi preset ini.
            locked_rows = list(locked)
            member_olt_ids = await _live_scoped_olt_ids(
                db, {olt_id for _t, _a, olt_id in locked_rows
                     if olt_id is not None}, scope)
            types = []
            for t, active, olt_id in locked_rows:
                if not active:
                    continue
                if olt_id is not None and olt_id not in member_olt_ids:
                    continue
                types.append(t)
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


def _build_preset_merged(preset: OnuPreset, values: dict) -> OnuPresetCreate:
    """Keadaan akhir PATCH preset lewat skema create supaya aturan
    create dipakai ulang; field warisan baris lama yang membuat
    konstruksi melempar ValidationError pydantic mentah dibungkus
    menjadi galat domain 422, bukan 500 (putaran 145)."""
    from pydantic import ValidationError as PydanticValidationError

    from app.core.exceptions import format_validation_errors

    try:
        return OnuPresetCreate(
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
    values = body.model_dump(exclude_unset=True)
    # Urutan kunci global profil -> preset (putaran 320 A4):
    # ganti nama profil mengunci profil FOR UPDATE lalu menulis
    # preset perujuk, jadi PATCH preset mengunci profil rujukan
    # FOR SHARE SEBELUM baris preset FOR UPDATE. Bentuk lama
    # (preset dulu, profil di validasi) membentuk siklus
    # deadlock 40P01 -> 409 semu dengan ganti nama bersamaan.
    # Rujukan dibaca dari potret tanpa kunci untuk menentukan
    # profil yang dikunci; sesudah preset terkunci merged
    # dibangun ulang dari baris terkunci (294 B294-2: dua PATCH
    # bersamaan tidak commit pasangan yang ditolak validator),
    # dan bila rujukan profil merged berubah dari yang sudah
    # dikunci (PATCH lain commit di tengah), transaksi diulang
    # dari awal supaya urutan kunci tidak pernah terbalik.
    preset = None
    merged = None
    for _attempt in range(3):
        preset = await db.scalar(
            select(OnuPreset).where(OnuPreset.id == preset_id)
            .execution_options(populate_existing=True))
        owner = owner_scope_id(user)
        if preset is None or (owner is not None and preset.owner_id != owner):
            raise NotFoundError(f"Preset {preset_id} not found")
        merged = _build_preset_merged(preset, values)
        locked_refs = await _lock_preset_profile_refs(db, merged, user)
        preset = await db.scalar(
            select(OnuPreset).where(OnuPreset.id == preset_id)
            .with_for_update()
            .execution_options(populate_existing=True))
        owner = owner_scope_id(user)
        if preset is None or (owner is not None and preset.owner_id != owner):
            raise NotFoundError(f"Preset {preset_id} not found")
        merged = _build_preset_merged(preset, values)
        if _preset_profile_ref_names(merged) <= locked_refs:
            break
        await db.rollback()
        await db.refresh(user)
    else:
        raise ConflictError(
            "Preset changed concurrently; retry the update")
    name = _clean_name(merged.name) or merged.name
    taken = await db.scalar(
        select(OnuPreset.id).where(OnuPreset.owner_id == preset.owner_id,
                                   ascii_lower_sql(
                                       func.btrim(OnuPreset.name))
                                   == ascii_lower(name.strip()),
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
    # onu_count baca-balik ter-scope pemanggil seperti daftar
    # (putaran 414, pola putaran 385): hitungan global lama
    # membocorkan volume ONU tenant lain yang merujuk preset
    # ini dan tidak sama dengan angka daftar. Guard hapus di
    # delete_preset tetap global.
    if not changed:
        return _preset_out(preset, await repo.count_onus(
            db, Onu.preset_id == preset.id, scope_olt_ids(user)))
    for field, value in changed.items():
        setattr(preset, field, value)
    await _save(db, preset, action="onu_preset.update", entity="onu_preset", user=user,
                after=changed_after(
                    {**body.model_dump(exclude_unset=True, mode="json"), "name": name},
                    changed))
    return _preset_out(preset, await repo.count_onus(
        db, Onu.preset_id == preset.id, scope_olt_ids(user)))


async def delete_preset(db: AsyncSession, preset_id: int, user: User) -> None:
    # Gerbang peran service cermin router manager (putaran 121).
    require_manager(user)
    preset_id = payload_id(preset_id, "preset_id")
    # Kunci FOR UPDATE seperti update_preset (putaran 294
    # B294-1): probe pemakaian di bawah terserialisasi terhadap
    # authorize yang membaca preset FOR SHARE, jadi hapus
    # menjawab 409 bersih, bukan balapan FK.
    preset = await db.scalar(
        select(OnuPreset).where(OnuPreset.id == preset_id)
        .with_for_update()
        .execution_options(populate_existing=True))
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
