"""Speed Profile CRUD (PRD 3.4.12) + push/read ke OLT lewat job.

Opsi A (TODO Speed Profile pisah Download/Upload): satu baris = satu arah lewat kolom
`direction`. push_to_olt kirim satu profile per job (bukan pasangan UP+DN sekaligus);
sync_from_olt memasangkan tiap <name>_UP / <name>_DN device jadi 2 baris terpisah.

Job type yang dipakai: `push_speed_profile` ("Simpan ke OLT") dan `sync_speed_profiles`
("Baca dari OLT") — keduanya baru di fase ini, dibuat lewat job_service.enqueue yang sudah
ada (tabel jobs + SKIP LOCKED), bukan antrean baru.
"""

from sqlalchemy import case, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.changes import effective_changes
from app.core.exceptions import (
    ConflictError,
    ForbiddenError,
    NotFoundError,
    is_fk_violation,
    is_unique_violation,
)
from app.core.payload_int import job_payload, payload_id
from app.core.profile_name import clean_profile_name
from app.core.rbac import MANAGERS, SUPERADMIN, scope_olt_ids
from app.drivers.base import OltDriver
from app.drivers.errors import result_error
from app.models.job import Job
from app.models.olt import Olt
from app.models.onu import Onu
from app.models.onu_preset import OnuPreset
from app.models.speed_profile import SpeedProfile
from app.models.user import User
from app.models.vlan import Vlan
from app.repositories import master_data_repo, olt_repo
from app.repositories.activity_log_repo import log_activity
from app.schemas.speed_profile import SpeedProfileCreate, SpeedProfileRow, SpeedProfileUpdate
from app.services import job_service
from app.services.onu_service import _require_olt_active, ensure_writes_allowed

# Suffix nama profile di device per arah (dipakai push_to_olt + sync_from_olt).
DEVICE_SUFFIX = {"download": "_DN", "upload": "_UP"}

# Suffix yang DIPAKAI PERANGKAT NYATA dan harus dilepas saat menamai baris master, supaya
# "SMARTOLT-HFA_Lite-UP" + "SMARTOLT-HFA_Lite-DOWN" jadi satu nama profil "SMARTOLT-HFA_Lite"
# di dua arah. Terbaca di OLT WNG (C320, 2026-10-25): arah upload berakhiran `-UP`/`_UP`,
# download `-DOWN`/`_DN`. Profil tanpa suffix (mis. `SMARTOLT-VOIPMNG-10M`, dipakai di dua
# arah sekaligus) dipakai apa adanya — nama tidak dikarang.
DEVICE_NAME_SUFFIXES = {
    "upload": ("-UP", "_UP"),
    "download": ("-DOWN", "_DOWN", "-DN", "_DN"),
}


def strip_device_suffix(device_name: str, direction: str) -> str:
    """`SMARTOLT-HFA_Lite-UP` + upload -> `SMARTOLT-HFA_Lite`. Tanpa suffix: apa adanya."""
    for suffix in DEVICE_NAME_SUFFIXES[direction]:
        if device_name.upper().endswith(suffix):
            return device_name[: -len(suffix)]
    return device_name


def _row(profile: SpeedProfile, olt_name: str | None,
         vlan_id: int | None, vlan_name: str | None,
         onu_count: int) -> SpeedProfileRow:
    return SpeedProfileRow(
        # Nama dibersihkan saat TAMPIL juga, bukan cuma saat disimpan: baris lama di DB
        # produksi masih memuat token `SMARTOLT` dan tidak dimigrasi.
        id=profile.id, name=clean_profile_name(profile.name), direction=profile.direction,
        speed_kbps=profile.speed_kbps, olt_id=profile.olt_id, olt_name=olt_name,
        vlan_db_id=profile.vlan_db_id, vlan_id=vlan_id,
        vlan_name=vlan_name, device_profile_id=profile.device_profile_id,
        description=profile.description, is_active=profile.is_active, onu_count=onu_count,
    )


async def list_profiles(db: AsyncSession, olt_id: int | None, user: User,
                        include_inactive: bool = False) -> list[SpeedProfileRow]:
    # Halaman Settings yang harus bisa MENGAKTIFKAN KEMBALI profile
    # nonaktif memakai jalur include_inactive (daftar tanpa filter
    # aktif, dengan badge di UI); dropdown otorisasi tetap memanggil
    # tanpa flag ini. Flag itu hanya untuk manager (halaman
    # Settings), sama seperti vlan_service.list_vlans: role user
    # tidak perlu melihat profile nonaktif/gagal push.
    if include_inactive and user.role not in MANAGERS:
        include_inactive = False
    if olt_id is not None:
        # olt_id eksplisit di luar scope / terhapus / tidak ada = 404,
        # bukan 200 berisi baris global saja.
        if await olt_repo.get_active(db, olt_id, scope_olt_ids(user)) is None:
            raise NotFoundError("OLT tidak ditemukan")
    # Dulu: satu query count per baris (N+1). Sekarang: satu query saja, dengan
    # scalar_subquery per arah yang dipilih lewat CASE berdasarkan direction
    # baris itu (pola yang sama dengan _onu_count di master_data_repo, hanya
    # saja kolom FK-nya bergantung arah). _row_for (satu baris) tetap memakai
    # count langsung — itu bukan N+1.
    # count() bukan count(id): id PK non-null sehingga hasilnya sama,
    # tetapi indeks parsial profil (download/upload_speed_profile_id)
    # tidak memuat id sehingga count(id) memaksa kunjungan heap per
    # baris; count() dijawab index-only (konvensi _onu_count).
    dl_count = (
        select(func.count()).select_from(Onu)
        .where(Onu.download_speed_profile_id == SpeedProfile.id,
               Onu.deleted_at.is_(None))
        .scalar_subquery()
    )
    ul_count = (
        select(func.count()).select_from(Onu)
        .where(Onu.upload_speed_profile_id == SpeedProfile.id,
               Onu.deleted_at.is_(None))
        .scalar_subquery()
    )
    # Satu statement untuk seluruh daftar (putaran 81 E): bentuk lama
    # menembak query id terizinkan lebih dulu (jalur aktif bahkan
    # mematerialisasi entitas SpeedProfile penuh hanya untuk id-nya),
    # lalu query kedua WHERE id IN (daftar Python itu). Kondisi
    # global-or-scoped yang sama dengan onu_repo._global_or_scoped
    # kini diterapkan langsung di statement daftar ini: baris global
    # (olt_id NULL) selalu tampil, baris per-OLT hanya bila OLT-nya
    # belum terhapus dan dalam scope, dan filter olt_id eksplisit
    # menyempit ke OLT itu plus baris global. Join Olt di sini adalah
    # join tampilan nama yang sama, jadi predikat zombie dibaca dari
    # join itu, bukan join kedua. Hanya kolom yang dibaca _row yang
    # dimuat: entitas Vlan penuh dan kolom dba/tcont/timestamp profil
    # tidak ikut menyeberang per baris daftar.
    from sqlalchemy.orm import load_only

    stmt = (
        select(SpeedProfile, Olt.name, Vlan.vlan_id, Vlan.name,
               case((SpeedProfile.direction == "download", dl_count), else_=ul_count))
        .options(load_only(
            SpeedProfile.name, SpeedProfile.direction, SpeedProfile.speed_kbps,
            SpeedProfile.olt_id, SpeedProfile.vlan_db_id,
            SpeedProfile.device_profile_id, SpeedProfile.description,
            SpeedProfile.is_active))
        .outerjoin(Olt, Olt.id == SpeedProfile.olt_id)
        .outerjoin(Vlan, Vlan.id == SpeedProfile.vlan_db_id)
        .where(or_(SpeedProfile.olt_id.is_(None), Olt.deleted_at.is_(None)))
        .order_by(SpeedProfile.name, SpeedProfile.direction)
    )
    if not include_inactive:
        stmt = stmt.where(SpeedProfile.is_active.is_(True))
    if olt_id is not None:
        stmt = stmt.where(or_(SpeedProfile.olt_id == olt_id,
                              SpeedProfile.olt_id.is_(None)))
    scope = scope_olt_ids(user)
    if scope is not None:
        stmt = stmt.where(or_(SpeedProfile.olt_id.is_(None),
                              SpeedProfile.olt_id.in_(scope)))
    rows = []
    for profile, olt_name, vlan_id, vlan_name, onu_count in await db.execute(stmt):
        rows.append(_row(profile, olt_name, vlan_id, vlan_name, onu_count or 0))
    return rows


async def _check_refs(db: AsyncSession, olt_id: int | None, vlan_db_id: int | None,
                      user: User) -> None:
    if olt_id is not None:
        if await olt_repo.get_active(db, olt_id, scope_olt_ids(user)) is None:
            raise NotFoundError(f"OLT {olt_id} not found")
    if vlan_db_id is not None:
        vlan = await db.get(Vlan, vlan_db_id)
        if vlan is None:
            raise NotFoundError(f"VLAN {vlan_db_id} not found")
        # VLAN harus global (olt_id NULL) atau milik OLT yang sama dengan profile,
        # DAN OLT itu harus dalam scope pengguna. Dulu hanya dicek keberadaannya,
        # jadi profile OLT A bisa menunjuk VLAN OLT B milik tenant lain.
        if vlan.olt_id is not None and vlan.olt_id != olt_id:
            raise NotFoundError(f"VLAN {vlan_db_id} not found for this OLT")
        if vlan.olt_id is not None and \
                await olt_repo.get_active(db, vlan.olt_id, scope_olt_ids(user)) is None:
            raise NotFoundError(f"VLAN {vlan_db_id} not found for this OLT")


async def _duplicate_exists(db: AsyncSession, name: str, direction: str,
                            olt_id: int | None, skip_id: int | None) -> bool:
    """Duplikat (nama bersih, arah, OLT) — nama dibandingkan setelah dibersihkan,
    karena tampilan juga dibersihkan (`SMARTOLT-10M` dan `10M` tampil identik)."""
    cleaned = (clean_profile_name(name) or name).lower()
    # Perbandingan nama bersih butuh logika Python, tetapi hanya kolom
    # name yang diperlukan, bukan entitas profil penuh.
    stmt = select(SpeedProfile.name).where(SpeedProfile.direction == direction)
    stmt = stmt.where(SpeedProfile.olt_id == olt_id) if olt_id is not None \
        else stmt.where(SpeedProfile.olt_id.is_(None))
    if skip_id is not None:
        stmt = stmt.where(SpeedProfile.id != skip_id)
    for existing in (await db.execute(stmt)).scalars().all():
        if (clean_profile_name(existing) or existing).lower() == cleaned:
            return True
    return False


def _require_global_write(olt_id: int | None, user: User) -> None:
    """Profile global (olt_id NULL, berlaku semua OLT) hanya ditulis
    Superadmin; Admin mengelola profile OLT miliknya (PRD 3.7). Tanpa ini
    PATCH olt_id null mengubah profile OLT menjadi global dan Admin lain
    bisa mengubah/menghapus profile global yang belum terpakai."""
    if olt_id is None and user.role != SUPERADMIN:
        raise ForbiddenError("Speed profile global hanya bisa diubah Superadmin")


async def _get(db: AsyncSession, profile_id: int, user: User,
               *, allow_deleted_olt: bool = False) -> SpeedProfile:
    profile = await db.get(SpeedProfile, profile_id)
    if profile is None:
        raise NotFoundError(f"Speed profile {profile_id} not found")
    if profile.olt_id is not None:
        if allow_deleted_olt:
            # Jalur hapus cleanup: baris zombie OLT terhapus boleh
            # dijangkau pemilik scope-nya; tenant lain tetap 404.
            olt = await db.get(Olt, profile.olt_id)
            if olt is not None and olt.deleted_at is not None:
                scope = scope_olt_ids(user)
                if scope is not None and await db.scalar(
                        select(Olt.id).where(Olt.id == profile.olt_id,
                                             Olt.id.in_(scope))) is None:
                    raise NotFoundError(f"Speed profile {profile_id} not found")
                return profile
        await _check_refs(db, profile.olt_id, None, user)
    return profile


async def create_profile(db: AsyncSession, body: SpeedProfileCreate,
                         user: User) -> SpeedProfileRow:
    _require_global_write(body.olt_id, user)
    await _check_refs(db, body.olt_id, body.vlan_db_id, user)
    # Nama dibersihkan SAAT SIMPAN (bukan hanya saat tampil), supaya cek duplikat
    # dan pencocokan preset/otorisasi memakai nilai yang sama dengan yang tampil.
    name = clean_profile_name(body.name) or body.name
    if await _duplicate_exists(db, name, body.direction, body.olt_id, None):
        raise ConflictError(
            f"Speed profile '{name}' ({body.direction}) sudah ada untuk OLT ini")
    data = body.model_dump()
    data["name"] = name
    profile = SpeedProfile(**data)
    db.add(profile)
    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        if is_unique_violation(exc):
            from app.core.exceptions import integrity_constraint

            if "device_profile" in (integrity_constraint(exc) or ""):
                raise ConflictError(
                    "ID profil perangkat sudah dipakai profil lain") from exc
            raise ConflictError(f"Speed profile '{name}' sudah ada") from exc
        raise
    await log_activity(db, action="speed_profile.create", entity_type="speed_profile",
                       entity_id=str(profile.id), success=True, user_id=user.id,
                       olt_id=profile.olt_id)
    await db.commit()
    return (await list_one(db, profile.id, user))


async def _preset_refs(db: AsyncSession, profile: SpeedProfile,
                       name: str) -> list[OnuPreset]:
    """Preset yang merujuk nama profile ini (referensi nama, bukan FK).

    Preset menyimpan `download_profile`/`upload_profile` sebagai nama
    string yang dicocokkan ke `speed_profiles.name` sesudah dibersihkan
    (master_data_service._validate_preset_refs). Tanpa penjaga di sini,
    ganti nama/hapus/nonaktifkan profile meninggalkan preset menunjuk
    nama yang tidak ada lagi dan kegagalannya baru terlihat saat preset
    dipakai di Form Otorisasi. Cakupan owner mengikuti pola
    vlan_service._preset_owner_id: profile per-OLT hanya diblokir
    preset pemilik OLT itu, profile global diblokir preset mana pun.
    """
    field = "download_profile" if profile.direction == "download" \
        else "upload_profile"
    column = getattr(OnuPreset, field)
    stmt = select(OnuPreset).where(column.is_not(None))
    if profile.olt_id is not None:
        olt = await db.get(Olt, profile.olt_id)
        owner = getattr(olt, "owner_id", None)
        if owner is not None:
            stmt = stmt.where(OnuPreset.owner_id == owner)
    wanted = (clean_profile_name(name) or name).lower()
    return [p for p in (await db.execute(stmt)).scalars()
            if (clean_profile_name(getattr(p, field)) or "").lower() == wanted]


async def update_profile(db: AsyncSession, profile_id: int, body: SpeedProfileUpdate,
                         user: User) -> SpeedProfileRow:
    profile = await _get(db, profile_id, user)
    values = body.model_dump(exclude_unset=True)
    if "name" in values and values["name"] is not None:
        values["name"] = clean_profile_name(values["name"]) or values["name"]
    # Validasi terhadap keadaan AKHIR (nilai lama + patch), bukan hanya field yang
    # ikut di-patch: patch `vlan_db_id` saja pada profile OLT A yang tadinya
    # menunjuk VLAN OLT A harus tetap dicek terhadap OLT A, dan sebaliknya.
    merged_olt = values.get("olt_id", profile.olt_id)
    merged_vlan = values.get("vlan_db_id", profile.vlan_db_id)
    _require_global_write(profile.olt_id, user)
    _require_global_write(merged_olt, user)
    await _check_refs(db, merged_olt, merged_vlan, user)
    if "name" in values or "olt_id" in values:
        if await _duplicate_exists(db, values.get("name", profile.name),
                                   profile.direction, merged_olt, profile.id):
            raise ConflictError("Speed profile dengan nama itu sudah ada untuk OLT ini")
    # PENDEKATAN TERAMAN untuk profile yang dipakai ONU: tolak perubahan yang
    # memengaruhi perangkat (nama/kecepatan/OLT/VLAN) selama masih dipakai. Alasan:
    # push ulang membuat device profile BARU dan membuat yang lama yatim, sementara
    # ONU yang sudah ter-apply tetap memakai profile lama sampai di-apply ulang
    # satu per satu — jadi "edit lalu push" diam-diam tetap menyimpang. Perubahan
    # deskripsi dan is_active (termasuk mengaktifkan kembali) tetap diizinkan.
    col = Onu.download_speed_profile_id if profile.direction == "download" \
        else Onu.upload_speed_profile_id
    in_use = await db.scalar(
        select(func.count()).select_from(Onu).where(col == profile.id, Onu.deleted_at.is_(None))) or 0
    device_fields = {"name": profile.name, "speed_kbps": profile.speed_kbps,
                     "olt_id": profile.olt_id, "vlan_db_id": profile.vlan_db_id}
    changed = [f for f, old in device_fields.items()
               if f in values and values[f] != old]
    if in_use and changed:
        raise ConflictError(
            f"Speed profile masih dipakai {in_use} ONU; ubah {', '.join(changed)} ditolak "
            "agar DB dan perangkat tidak menyimpang. Buat profile baru lalu terapkan "
            "ke ONU, atau lepaskan dulu profile ini dari ONU.")
    # Preset merujuk profile lewat NAMA: menonaktifkan profile yang
    # dirujuk preset membuat preset itu jalan buntu (validasi preset
    # memperlakukan profile nonaktif sebagai tidak ada), jadi tolak
    # seperti hapus. Ganti nama sebaliknya diteruskan ke preset di
    # bawah supaya rujukannya mengikuti profile yang sama.
    preset_refs: list[OnuPreset] = []
    if "name" in changed or values.get("is_active") is False:
        preset_refs = await _preset_refs(db, profile, profile.name)
    if preset_refs and values.get("is_active") is False and profile.is_active:
        raise ConflictError(
            f"Speed profile masih dipakai {len(preset_refs)} preset ONU; "
            "ubah presetnya dulu sebelum menonaktifkan profile ini")
    effective = effective_changes(profile, values)
    if not effective:
        return await list_one(db, profile_id, user)
    for field, value in effective.items():
        setattr(profile, field, value)
    if preset_refs and "name" in changed:
        field = "download_profile" if profile.direction == "download" \
            else "upload_profile"
        for preset in preset_refs:
            setattr(preset, field, profile.name)
    # Profile yang sudah ter-push: mengubah nama/kecepatan/OLT membuat
    # device_profile_id menunjuk profile perangkat lama (nama dan kbps
    # lama), sementara DB mengklaim nilai baru. Tandai kotor dengan
    # mengosongkan device_profile_id supaya apply_speed_profile menolak
    # sampai profile di-push ulang, bukan diam-diam menerapkan profile
    # perangkat yang berbeda dari yang tampil. vlan_db_id tidak dikirim
    # ke perangkat oleh push, jadi mengubahnya tidak mengotori.
    device_cleared = bool(
        profile.device_profile_id
        and any(f in changed for f in ("name", "speed_kbps", "olt_id")))
    if device_cleared:
        profile.device_profile_id = None
    await log_activity(db, action="speed_profile.update", entity_type="speed_profile",
                       entity_id=str(profile.id), success=True, user_id=user.id,
                       olt_id=profile.olt_id,
                       after={**effective, "device_profile_cleared": device_cleared})
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        if is_unique_violation(exc):
            raise ConflictError(
                "Speed profile dengan nama itu sudah ada untuk OLT ini") from exc
        raise
    return await list_one(db, profile_id, user)


async def get_or_create_from_device(db: AsyncSession, olt_id: int, device_name: str,
                                    direction: str, kbps: int | None) -> SpeedProfile | None:
    """Baris `speed_profiles` untuk profil yang SUDAH ADA di perangkat.

    Kunci = (olt_id, lower(device_profile_id)): nama device-nya yang unik, bukan nama
    tampilan. Idempoten; `speed_kbps` hanya diisi sekali supaya nilai yang diubah operator
    tidak ditimpa tiap sinkron. kbps None = perangkat tidak melaporkannya -> tidak dibuat
    (kolom `speed_kbps` NOT NULL, dan angkanya tidak boleh dikarang).
    """
    device_name = device_name.strip()
    if not device_name or direction not in DEVICE_NAME_SUFFIXES:
        return None
    # `sync_speed_profiles` (jalur "Baca dari OLT") menyimpan device_profile_id dengan
    # DEVICE_SUFFIX ditambahkan, jadi profil `SMARTOLT-100M-DOWN` di perangkat tersimpan
    # sebagai `SMARTOLT-100M-DOWN_DN`. Cocokkan KEDUA bentuk, kalau tidak baris master
    # yang sama akan terduplikat tiap sinkron.
    candidates = {device_name.lower(), (device_name + DEVICE_SUFFIX[direction]).lower()}
    existing = await db.scalar(
        select(SpeedProfile).where(
            SpeedProfile.olt_id == olt_id,
            SpeedProfile.direction == direction,
            func.lower(SpeedProfile.device_profile_id).in_(candidates),
        )
    )
    if existing is not None:
        return existing
    if kbps is None:
        return None
    # Indeks unik (olt_id, direction, lower(name)): profil perangkat yang
    # nama tampilannya sama dengan baris yang sudah ada adalah profil yang
    # sama menurut aturan duplikat aplikasi; pakai baris itu, jangan
    # tabrak indeks di tengah sinkron.
    display_name = clean_profile_name(strip_device_suffix(device_name, direction))[:100]
    by_name = await db.scalar(
        select(SpeedProfile).where(
            SpeedProfile.olt_id == olt_id,
            SpeedProfile.direction == direction,
            func.lower(SpeedProfile.name) == display_name.lower(),
        )
    )
    if by_name is not None:
        return by_name
    profile = SpeedProfile(
        name=clean_profile_name(strip_device_suffix(device_name, direction))[:100],
        direction=direction,
        speed_kbps=kbps, olt_id=olt_id, device_profile_id=device_name[:64],
    )
    try:
        # Savepoint: dua sinkron bersamaan dapat sama-sama lolos cek
        # keberadaan di atas lalu bertabrakan di indeks unik. Yang
        # kalah mengambil baris pemenang, bukan menggagalkan seluruh
        # transaksi sinkron.
        async with db.begin_nested():
            db.add(profile)
            await db.flush()
    except IntegrityError:
        winner = await db.scalar(
            select(SpeedProfile).where(
                SpeedProfile.olt_id == olt_id,
                SpeedProfile.direction == direction,
                func.lower(SpeedProfile.name) == display_name.lower(),
            )
        )
        if winner is None:
            raise
        return winner
    return profile


async def _row_for(db: AsyncSession, profile: SpeedProfile) -> SpeedProfileRow:
    olt_name = None
    if profile.olt_id is not None:
        olt_name = await db.scalar(select(Olt.name).where(Olt.id == profile.olt_id))
    vlan = await db.get(Vlan, profile.vlan_db_id) if profile.vlan_db_id else None
    col = Onu.download_speed_profile_id if profile.direction == "download" \
        else Onu.upload_speed_profile_id
    onu_count = await db.scalar(
        select(func.count()).select_from(Onu).where(col == profile.id, Onu.deleted_at.is_(None))) or 0
    return _row(profile, olt_name,
                vlan.vlan_id if vlan else None,
                vlan.name if vlan else None, onu_count)


async def list_one(db: AsyncSession, profile_id: int, user: User) -> SpeedProfileRow:
    # JANGAN lewat list_profiles: daftar itu memfilter is_active=True, sehingga
    # update ke is_active=False yang sukses justru dibalas 404. Ambil barisnya
    # langsung (dengan cek scope yang sama seperti _get).
    profile = await _get(db, profile_id, user)
    return await _row_for(db, profile)


async def delete_profile(db: AsyncSession, profile_id: int, user: User) -> None:
    profile = await _get(db, profile_id, user, allow_deleted_olt=True)
    _require_global_write(profile.olt_id, user)
    col = Onu.download_speed_profile_id if profile.direction == "download" \
        else Onu.upload_speed_profile_id
    in_use = await db.scalar(
        select(Onu.id).where(col == profile.id, Onu.deleted_at.is_(None)).limit(1)
    )
    if in_use is not None:
        raise ConflictError("Speed profile masih dipakai ONU")
    # Preset merujuk lewat nama (bukan FK), jadi constraint DB tidak
    # menahannya: tanpa cek ini hapus profile meninggalkan preset
    # menunjuk nama yang hilang (pola sama dengan _ensure_unused VLAN
    # untuk referensi nomor preset).
    if await _preset_refs(db, profile, profile.name):
        raise ConflictError("Speed profile masih dipakai preset ONU, tidak bisa dihapus")
    # Rujukan dari ONU ter-soft-delete tidak menghalangi hapus (cek di
    # atas hanya menghitung ONU aktif), tetapi FK-nya menabrak delete
    # keras selamanya: kosongkan rujukan baris terhapus dalam transaksi
    # yang sama (pola detach_deleted_onu_refs master data lain).
    detached = await master_data_repo.detach_deleted_onu_refs(db, col, profile.id)
    try:
        await db.delete(profile)
        await log_activity(db, action="speed_profile.delete", entity_type="speed_profile",
                           entity_id=str(profile_id), success=True, user_id=user.id,
                           olt_id=profile.olt_id,
                           after=({"detached_deleted_onu_refs": detached}
                                  if detached else None))
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        if is_fk_violation(exc) or is_unique_violation(exc):
            raise ConflictError("Speed profile masih dipakai, tidak bisa dihapus") from exc
        raise


async def enqueue_push(db: AsyncSession, profile_id: int, user: User) -> int:
    """Tombol "Simpan ke OLT" -> job push_speed_profile."""
    ensure_writes_allowed()
    profile = await _get(db, profile_id, user)
    if profile.olt_id is None:
        raise ConflictError("Profile global (semua OLT) tidak bisa dipush ke satu OLT")
    if not profile.is_active:
        # Profile nonaktif tidak bisa diterapkan ke ONU (authorize dan
        # apply menolaknya): mem-push-nya hanya membuat profile
        # perangkat yang tidak bisa dipakai. Aktifkan dulu.
        raise ConflictError(
            "Speed profile nonaktif; aktifkan dulu sebelum push ke OLT")
    await _require_olt_active(db, profile.olt_id)
    job = await job_service.enqueue(db, "push_speed_profile", olt_id=profile.olt_id,
                                    payload={"speed_profile_id": profile.id},
                                    created_by=user.id)
    # Jejak permintaan di sisi API (sebelumnya hanya jejak worker `speed_profile.push`,
    # jadi push yang job-nya tidak pernah dieksekusi tidak punya jejak audit).
    await log_activity(db, action="speed_profile.push_requested", entity_type="speed_profile",
                       entity_id=str(profile.id), success=True, user_id=user.id,
                       olt_id=profile.olt_id, job_id=job.id)
    await db.commit()
    return job.id


async def enqueue_sync(db: AsyncSession, olt_id: int, user: User) -> int:
    """Tombol "Baca dari OLT" -> job sync_speed_profiles."""
    if await olt_repo.get_active(db, olt_id, scope_olt_ids(user)) is None:
        raise NotFoundError(f"OLT {olt_id} not found")
    await _require_olt_active(db, olt_id)
    job = await job_service.enqueue(db, "sync_speed_profiles", olt_id=olt_id,
                                    created_by=user.id)
    await log_activity(db, action="speed_profile.sync_requested", entity_type="speed_profile",
                       success=True, user_id=user.id, olt_id=olt_id, job_id=job.id)
    await db.commit()
    return job.id


# --- worker handlers ---------------------------------------------------------

async def push_to_olt(db: AsyncSession, job: Job, driver: OltDriver) -> dict:
    ensure_writes_allowed()
    profile_id = payload_id(
        job_payload(job).get("speed_profile_id"), "speed_profile_id")
    profile = await db.get(SpeedProfile, profile_id)
    if profile is None:
        raise NotFoundError(f"Speed profile {profile_id} not found")
    if profile.is_active is False:
        # Dinonaktifkan sesudah enqueue (atau job lama sebelum gate
        # enqueue ada): jangan buat profile perangkat yang tidak bisa
        # diterapkan ke ONU mana pun. `is False`, bukan `not`, mengikuti
        # konvensi repo: objek belum ter-flush ber-is_active None tidak
        # boleh salah ditolak.
        raise ConflictError(
            "Speed profile nonaktif; aktifkan dulu sebelum push ke OLT")
    if profile.olt_id != job.olt_id:
        # Profile dipindah ke OLT lain (atau menjadi global) sesudah
        # enqueue: driver job ini menunjuk OLT job, bukan OLT profile.
        # Push tetap jalan akan menulis device_profile_id seolah
        # ter-push padahal OLT tujuan profile tidak menerimanya.
        raise ConflictError(
            "Speed profile sudah berpindah OLT sejak job diantrekan; "
            "antrekan ulang push dari OLT tujuannya")
    result = await driver.create_traffic_profile(
        profile.name, profile.direction, profile.speed_kbps
    )
    verified_existing = False
    if not result.success and any(
            marker in (result.raw_output or "").lower()
            for marker in ("already exist", "entry is existed", "existed")):
        # Idempotensi push: percobaan sebelumnya bisa sudah membuat
        # profile di perangkat lalu gagal sesudahnya (mis. `write`
        # tidak selesai), dan retry ditolak "already exist" secara
        # permanen padahal keadaan perangkat sudah benar. Penolakan
        # itu hanya diterima sebagai sukses bila profile terbukti ada
        # di perangkat dengan arah dan kbps yang sama persis — profile
        # senama ber-kbps lain (dibuat manual) tetap gagal jujur.
        device_name = f"{profile.name}{DEVICE_SUFFIX[profile.direction]}"
        try:
            device_profiles = await driver.list_traffic_profiles()
        except Exception:
            device_profiles = []
        verified_existing = any(
            item.name.upper() == device_name.upper()
            and item.direction == profile.direction
            and item.kbps == profile.speed_kbps
            for item in device_profiles)
    await log_activity(db, action="speed_profile.push", entity_type="speed_profile",
                       entity_id=str(profile.id),
                       success=result.success or verified_existing,
                       user_id=job.created_by, job_id=job.id, olt_id=profile.olt_id,
                       raw_command=result.raw_command, raw_output=result.raw_output,
                       after={"verified_existing": True} if verified_existing else None)
    if not result.success and not verified_existing:
        await db.commit()
        raise result_error(result, "OLT rejected command")
    # Nama profile di device = yang dipakai saat authorize/modify ONU.
    profile.device_profile_id = f"{profile.name}{DEVICE_SUFFIX[profile.direction]}"
    out = {"raw_command": result.raw_command}
    if verified_existing:
        out["verified_existing"] = True
    return out


def merge_profiles(existing: list[SpeedProfile], device: list) -> list[tuple[str, str, int]]:
    """Ubah tiap <name>_UP / <name>_DN dari device jadi (name, direction, kbps) untuk
    profile per-arah yang belum ada di DB. Pure function supaya bisa diuji tanpa device.

    `name` yang dikembalikan masih nama DEVICE (tanpa suffix arah) karena pemanggil
    memakainya untuk `device_profile_id`; token SmartOLT dibuang saat menulis kolom `name`.
    Pencocokan "sudah ada" pakai nama yang sudah dibersihkan di kedua sisi, supaya baris
    `5Mbps` lama tidak terduplikat oleh device `SMARTOLT-5Mbps`.
    """
    known = {(clean_profile_name(p.name), p.direction) for p in existing}
    rows = []
    for item in device:
        suffix = DEVICE_SUFFIX[item.direction]
        name = item.name.removesuffix(suffix)
        key = (clean_profile_name(name), item.direction)
        if key in known or item.kbps is None:
            continue
        # Nama yang tidak muat kolomnya (name String(100),
        # device_profile_id String(64) termasuk suffix arah) dilewati:
        # memotong device_profile_id akan mengarang nama CLI yang
        # salah, dan satu nama panjang tidak boleh menggagalkan
        # seluruh job sinkron profil.
        if not key[0] or len(key[0]) > 100 or len(name) + len(suffix) > 64:
            continue
        rows.append((name, item.direction, item.kbps))
        # Nama bersih yang sama dari dua nama perangkat (mis.
        # SMARTOLT-5M dan 5M) adalah satu profil: tanpa ini baris
        # kedua menabrak indeks unik saat commit sinkron.
        known.add(key)
    return rows


async def sync_from_olt(db: AsyncSession, job: Job, driver: OltDriver) -> dict:
    device = await driver.list_traffic_profiles()
    existing = list((await db.execute(
        select(SpeedProfile).where(SpeedProfile.olt_id == job.olt_id)
    )).scalars().all())
    added = merge_profiles(existing, device)
    for name, direction, kbps in added:
        # `name` kolom = nama tampilan (bersih); `device_profile_id` = nama di perangkat apa
        # adanya, karena dipakai di command CLI saat authorize/modify.
        db.add(SpeedProfile(name=clean_profile_name(name), direction=direction,
                            speed_kbps=kbps, olt_id=job.olt_id,
                            device_profile_id=f"{name}{DEVICE_SUFFIX[direction]}"))
    # Sebelumnya sync tidak mencatat apa pun (padahal menambahkan baris baru):
    # jejak "siapa menarik profile dari OLT ini dan apa yang ditambahkan" hilang.
    unmapped = sum(1 for item in device if item.kbps is None)
    await log_activity(db, action="speed_profile.sync", entity_type="speed_profile",
                       success=True, user_id=job.created_by, job_id=job.id,
                       olt_id=job.olt_id,
                       after={"found": len(device), "added": len(added),
                              "unmapped": unmapped})
    return {"found": len(device), "added": len(added), "unmapped": unmapped}
