"""Speed Profile CRUD (PRD 3.4.12) + push/read ke OLT lewat job.

Opsi A (TODO Speed Profile pisah Download/Upload): satu baris = satu arah lewat kolom
`direction`. push_to_olt kirim satu profile per job (bukan pasangan UP+DN sekaligus);
sync_from_olt memasangkan tiap <name>_UP / <name>_DN device jadi 2 baris terpisah.

Job type yang dipakai: `push_speed_profile` ("Simpan ke OLT") dan `sync_speed_profiles`
("Baca dari OLT") — keduanya baru di fase ini, dibuat lewat job_service.enqueue yang sudah
ada (tabel jobs + SKIP LOCKED), bukan queue baru.
"""

import re

from sqlalchemy import case, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.changes import effective_changes
from app.core.exceptions import (
    ConflictError,
    ForbiddenError,
    NotFoundError,
    ValidationAppError,
    is_fk_violation,
    is_unique_violation,
)
from app.core.payload_int import job_payload, payload_id
from app.core.profile_name import clean_profile_name
from app.core.rbac import (
    MANAGERS,
    SUPERADMIN,
    olt_preset_owner_ids,
    require_manager,
    scope_olt_ids,
)
from app.drivers.base import OltDriver
from app.drivers.errors import result_error
from app.models.job import Job
from app.models.olt import Olt
from app.models.onu import Onu
from app.models.onu_preset import OnuPreset
from app.models.speed_profile import SpeedProfile
from app.models.user import User
from app.models.vlan import Vlan
from app.repositories import job_repo, master_data_repo, olt_repo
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
    if not isinstance(include_inactive, bool):
        # String "false" truthy sebelumnya membuka baris nonaktif
        # diam-diam bagi manager.
        raise ValidationAppError("include_inactive must be true or false")
    if include_inactive and user.role not in MANAGERS:
        include_inactive = False
    if olt_id is not None:
        olt_id = payload_id(olt_id, "olt_id")
        # olt_id eksplisit di luar scope / terhapus / tidak ada = 404,
        # bukan 200 berisi baris global saja.
        if not await olt_repo.exists_active(db, olt_id, scope_olt_ids(user)):
            raise NotFoundError("OLT not found")
    # Hitungan ONU per profil sebagai dua tabel turunan GROUP BY
    # kolom FK arahnya (putaran 87 E, pola _zone_rows putaran 84):
    # bentuk lama dua subquery skalar berkorelasi per baris profil
    # yang dipilih CASE, dieksekusi ulang Postgres per profil pada
    # tiap muat daftar dan dropdown. Turunan mengagregat onus sekali
    # per arah secara index-only lewat indeks parsial
    # ix_onus_dl_profile_active / ix_onus_ul_profile_active, lalu
    # probe per profil; dua turunan terpisah supaya kedua hitungan
    # tidak saling mengalikan. Profil tanpa ONU aktif tetap muncul
    # dengan 0 lewat coalesce, grup FK NULL tidak pernah cocok
    # join-nya. count() bukan count(id): id PK non-null sehingga
    # hasilnya sama, tetapi indeks parsial profil tidak memuat id
    # sehingga count(id) memaksa kunjungan heap per baris.
    # _row_for (satu baris) tetap memakai count langsung.
    # Hitungan profil global ter-scope pemanggil (putaran 211):
    # profil olt_id NULL tampil ke semua, dan hitungan
    # fleet-wide membocorkan volume tenant lain ke Admin
    # ter-scope. Profil per-OLT tidak berubah (ONU-nya memang
    # se-OLT). Scope None = Superadmin.
    count_scope = scope_olt_ids(user)

    def _counts(col):
        stmt = (
            select(col.label("profile_id"), func.count().label("n"))
            .where(Onu.deleted_at.is_(None))
            .group_by(col)
        )
        if count_scope is not None:
            stmt = stmt.where(Onu.olt_id.in_(count_scope))
        return stmt.subquery()

    dl_counts = _counts(Onu.download_speed_profile_id)
    ul_counts = _counts(Onu.upload_speed_profile_id)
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
               case((SpeedProfile.direction == "download",
                     func.coalesce(dl_counts.c.n, 0)),
                    else_=func.coalesce(ul_counts.c.n, 0)))
        .options(load_only(
            SpeedProfile.name, SpeedProfile.direction, SpeedProfile.speed_kbps,
            SpeedProfile.olt_id, SpeedProfile.vlan_db_id,
            SpeedProfile.device_profile_id, SpeedProfile.description,
            SpeedProfile.is_active))
        .outerjoin(dl_counts, dl_counts.c.profile_id == SpeedProfile.id)
        .outerjoin(ul_counts, ul_counts.c.profile_id == SpeedProfile.id)
        .outerjoin(Olt, Olt.id == SpeedProfile.olt_id)
        .outerjoin(Vlan, Vlan.id == SpeedProfile.vlan_db_id)
        .where(or_(SpeedProfile.olt_id.is_(None), Olt.deleted_at.is_(None)))
        .order_by(SpeedProfile.name, SpeedProfile.direction, SpeedProfile.id)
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
                      user: User, *, enforce_vlan_active: bool = True) -> None:
    if olt_id is not None:
        if not await olt_repo.exists_active(db, olt_id, scope_olt_ids(user)):
            raise NotFoundError(f"OLT {olt_id} not found")
    if vlan_db_id is not None:
        # Kunci baris VLAN FOR SHARE sampai commit profile
        # (putaran 274, pola rujukan preset): ubah tipe/hapus
        # VLAN memegang FOR UPDATE dan menghitung rujukan
        # profile sesudah kunci, jadi profile yang commit lebih
        # dulu terlihat guard-nya dan profile yang menunggu
        # menilai ulang tipe/aktif dari baris terkunci. Bacaan
        # db.get lama membiarkan profile insert menunjuk VLAN
        # yang baru saja menjadi management.
        vlan = await db.scalar(
            select(Vlan).where(Vlan.id == vlan_db_id)
            .with_for_update(read=True)
            .execution_options(populate_existing=True))
        if vlan is None:
            raise NotFoundError(f"VLAN {vlan_db_id} not found")
        # VLAN harus global (olt_id NULL) atau milik OLT yang sama dengan profile,
        # DAN OLT itu harus dalam scope pengguna. Dulu hanya dicek keberadaannya,
        # jadi profile OLT A bisa menunjuk VLAN OLT B milik tenant lain.
        if vlan.olt_id is not None and vlan.olt_id != olt_id:
            raise NotFoundError(f"VLAN {vlan_db_id} not found for this OLT")
        if vlan.olt_id is not None and not await olt_repo.exists_active(
                db, vlan.olt_id, scope_olt_ids(user)):
            raise NotFoundError(f"VLAN {vlan_db_id} not found for this OLT")
        # VLAN OLT yang belum aktif berarti push ke perangkat belum
        # berhasil; jalur ONU menolak VLAN seperti itu saat dipakai,
        # jadi profile yang baru menunjuknya hanya menjanjikan VLAN
        # yang belum bisa dipakai. VLAN global tidak di-push dan
        # selalu berlaku. Update yang tidak menyentuh vlan_db_id
        # tidak ditegakkan (enforce_vlan_active=False) supaya profile
        # warisan tetap bisa diedit field lain.
        if enforce_vlan_active and vlan.olt_id is not None\
                and vlan.is_active is False:
            raise ValidationAppError(
                "VLAN is not active on the device yet; wait for the VLAN push to succeed first")
        # VLAN management bukan VLAN layanan profile: penjaga
        # ubah tipe VLAN menolak menjadi management selama
        # profile merujuknya, jadi rujukan baru ke VLAN yang
        # sudah management adalah keadaan yang sama terlarangnya
        # dari arah sebaliknya (putaran 274). Rujukan warisan
        # tidak ditegakkan (flag yang sama dengan aktif) supaya
        # profile lama tetap bisa diedit field lain.
        if enforce_vlan_active and vlan.type == "management":
            raise ValidationAppError(
                "VLAN is a management VLAN; a speed profile must "
                "reference a service VLAN")


async def _duplicate_exists(db: AsyncSession, name: str, direction: str,
                            olt_id: int | None, skip_id: int | None) -> bool:
    """Duplikat (nama bersih, arah, OLT) — nama dibandingkan setelah dibersihkan,
    karena tampilan juga dibersihkan (`SMARTOLT-10M` dan `10M` tampil identik)."""
    cleaned = (clean_profile_name(name) or name).lower()
    # Perbandingan nama bersih butuh logika Python, tetapi hanya kolom
    # name yang diperlukan, bukan entitas profil penuh.
    stmt = select(SpeedProfile.name).where(SpeedProfile.direction == direction)
    stmt = stmt.where(SpeedProfile.olt_id == olt_id) if olt_id is not None\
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
        raise ForbiddenError("Only a Superadmin can change a global speed profile")


async def _get(db: AsyncSession, profile_id: int, user: User,
               *, allow_deleted_olt: bool = False,
               for_update: bool = False) -> SpeedProfile:
    profile_id = payload_id(profile_id, "profile_id")
    if for_update:
        # Jalur tulis (update/hapus) mengunci baris sejak baca:
        # push worker yang selesai di tengah edit tidak boleh
        # membuat edit menilai device_profile_id dari potret basi
        # lalu menulis kbps baru di atas penanda ter-push lama.
        profile = await db.scalar(
            select(SpeedProfile).where(SpeedProfile.id == profile_id)
            .with_for_update()
            .execution_options(populate_existing=True))
    else:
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


def _validate_profile_values(values: dict) -> None:
    """Gerbang terakhir service speed profile (putaran 115).

    Nama masuk perintah device sebagai token dan maks 61 supaya
    nama+suffix tetap di bawah batas builder 64: nama ber-spasi
    atau 62-100 karakter dari pemanggil non-router sebelumnya
    tersimpan lalu tidak pernah bisa dipush. speed_kbps dinilai
    ketat 64..10.000.000 seperti skema."""
    from app.core.payload_int import payload_int
    from app.core.serial import CLI_TOKEN_PATTERN

    if "name" in values:
        name = values["name"]
        if not isinstance(name, str) or not re.fullmatch(
                CLI_TOKEN_PATTERN, name.strip())\
                or len(name.strip()) > 61:
            raise ValidationAppError(
                "Speed profile name must be a CLI token of 1-61 characters")
        values["name"] = name.strip()
    if "direction" in values and values["direction"] not in (
            "download", "upload"):
        raise ValidationAppError("Speed profile direction must be download or upload")
    if "speed_kbps" in values:
        # None eksplisit sebelumnya lolos guard `is not None` lalu
        # SpeedProfile(speed_kbps=None) meledak IntegrityError
        # NOT NULL mentah; kolomnya tidak nullable.
        from app.core.payload_int import payload_int as _pi

        values["speed_kbps"] = _pi(
            values["speed_kbps"], "speed_kbps", 64, 10_000_000)
    for field in ("olt_id", "vlan_db_id"):
        if field in values and values[field] is not None:
            # True menyamar OLT/VLAN 1 di cek referensi dan teks
            # meledak galat tipe bigint; id digit dikanonikkan.
            from app.core.payload_int import payload_id

            values[field] = payload_id(values[field], field)
    if "description" in values and values["description"] is not None:
        if not isinstance(values["description"], str)\
                or len(values["description"]) > 255 or any(
                    ord(c) < 32 or ord(c) == 127
                    for c in values["description"]):
            raise ValidationAppError("Description must be at most 255 characters")
    if "is_active" in values and values["is_active"] is not None\
            and not isinstance(values["is_active"], bool):
        raise ValidationAppError("is_active must be true or false")


async def create_profile(db: AsyncSession, body: SpeedProfileCreate,
                         user: User) -> SpeedProfileRow:
    require_manager(user)
    data = body.model_dump()
    _validate_profile_values(data)
    # Nilai kanonis hasil validasi yang dipakai, bukan atribut body
    # mentah: id digit string sebelumnya lolos ke cek referensi dan
    # konstruksi baris apa adanya.
    _require_global_write(data.get("olt_id"), user)
    await _check_refs(db, data.get("olt_id"), data.get("vlan_db_id"), user)
    # Nama dibersihkan SAAT SIMPAN (bukan hanya saat tampil), supaya cek duplikat
    # dan pencocokan preset/otorisasi memakai nilai yang sama dengan yang tampil.
    name = clean_profile_name(data["name"]) or data["name"]
    if await _duplicate_exists(
            db, name, data["direction"], data.get("olt_id"), None):
        raise ConflictError(
            f"Speed profile '{name}' ({data['direction']}) already exists for this OLT")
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
                    "Device profile ID is already used by another profile") from exc
            raise ConflictError(f"Speed profile '{name}' already exists") from exc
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
    dipakai di Form Otorisasi. Cakupan owner mengikuti
    olt_preset_owner_ids (putaran 115): profile per-OLT diblokir
    preset pemilik OLT dan penerima akses bersama (preset mereka
    sah menargetkan OLT ini), profile global diblokir preset
    mana pun.
    """
    field = "download_profile" if profile.direction == "download"\
        else "upload_profile"
    column = getattr(OnuPreset, field)
    stmt = select(OnuPreset).where(column.is_not(None))
    if profile.olt_id is not None:
        owners = await olt_preset_owner_ids(db, profile.olt_id)
        stmt = stmt.where(OnuPreset.owner_id.in_(owners or {0}))
    wanted = (clean_profile_name(name) or name).lower()
    return [p for p in (await db.execute(stmt)).scalars()
            if (clean_profile_name(getattr(p, field)) or "").lower() == wanted]


def _stranded_preset_refs(refs: list, new_owners,
                          superadmin_ids=()) -> list:
    """Preset rujukan yang terdampar oleh cakupan OLT baru profile.

    Preset hanya sah selama pemiliknya boleh menargetkan OLT
    profile itu (pemilik OLT + penerima akses bersama, definisi
    olt_preset_owner_ids): pindah profile ke OLT lain atau dari
    global menjadi per-OLT membuat preset pemilik di luar
    himpunan baru menunjuk nama yang tidak akan pernah cocok
    saat dipakai otorisasi. new_owners None berarti cakupan
    baru global, yang cocok untuk semua pemilik. Preset milik
    Superadmin tidak pernah terdampar: cakupannya seluruh OLT,
    jadi profile per-OLT mana pun tetap bisa ditargetkan
    presetnya."""
    if new_owners is None:
        return []
    exempt = set(superadmin_ids)
    return [p for p in refs
            if p.owner_id not in new_owners and p.owner_id not in exempt]


def _ambiguous_rename_refs(refs: list, other_olt_ids, owners_by_olt,
                           superadmin_ids=()) -> list:
    """Preset rujukan yang ganti namanya ambigu (putaran 229).

    Ganti nama profile per-OLT diteruskan ke preset perujuk supaya
    rujukannya mengikuti profile yang sama. Penerusan itu hanya
    benar bila nama lama tidak lagi cocok ke profile lain dalam
    cakupan pemilik preset: preset tidak terikat satu OLT, jadi
    nama yang sama di OLT lain (atau profile global bernama sama)
    berarti preset itu juga dipakai menargetkan OLT lain, dan
    menulis ulang namanya memutus cocokannya di sana (atau diam-
    diam mengganti speed-nya bila OLT lain kebetulan punya
    profile bernama baru). other_olt_ids memuat olt_id profile
    aktif lain bernama bersih sama (None = global, cocok untuk
    semua pemilik); owners_by_olt memetakan olt_id itu ke pemilik
    preset yang boleh menargetkannya; preset Superadmin cocok ke
    OLT mana pun.
    """
    others = list(other_olt_ids)
    if not others:
        return []
    exempt = set(superadmin_ids)
    ambiguous = []
    for preset in refs:
        if None in others or preset.owner_id in exempt or any(
                preset.owner_id in owners_by_olt.get(olt_id, set())
                for olt_id in others if olt_id is not None):
            ambiguous.append(preset)
    return ambiguous


async def _rename_ambiguous_preset_refs(
        db: AsyncSession, profile: SpeedProfile,
        refs: list[OnuPreset]) -> list[OnuPreset]:
    """Preset yang terdampar ambigu oleh ganti nama profile ini.

    Profile lain yang dihitung hanya yang akan tetap cocok dengan
    nama lama sesudah ganti nama: arah sama, nama bersih sama,
    aktif, dan global atau milik OLT yang belum terhapus (cermin
    pencocokan _validate_preset_refs). Ganti nama profile global
    tidak pernah ambigu: nama global baru cocok di OLT mana pun,
    jadi penerusan ke preset selalu benar.
    """
    if profile.olt_id is None or not refs:
        return []
    wanted = (clean_profile_name(profile.name) or profile.name).lower()
    live_olts = select(Olt.id).where(Olt.deleted_at.is_(None))
    rows = await db.execute(
        select(SpeedProfile.olt_id, SpeedProfile.name).where(
            SpeedProfile.direction == profile.direction,
            SpeedProfile.is_active.is_(True),
            SpeedProfile.id != profile.id,
            or_(SpeedProfile.olt_id.is_(None),
                SpeedProfile.olt_id.in_(live_olts))))
    other_olt_ids = [olt_id for olt_id, name in rows
                     if (clean_profile_name(name) or name).lower() == wanted]
    if not other_olt_ids:
        return []
    owners_by_olt = {}
    for olt_id in {o for o in other_olt_ids if o is not None}:
        owners_by_olt[olt_id] = await olt_preset_owner_ids(db, olt_id)
    owner_ids = {p.owner_id for p in refs}
    superadmin_ids = set(await db.scalars(
        select(User.id).where(User.id.in_(owner_ids),
                              User.role == SUPERADMIN)))
    return _ambiguous_rename_refs(
        refs, other_olt_ids, owners_by_olt, superadmin_ids)


async def update_profile(db: AsyncSession, profile_id: int, body: SpeedProfileUpdate,
                         user: User) -> SpeedProfileRow:
    require_manager(user)
    profile = await _get(db, profile_id, user, for_update=True)
    values = body.model_dump(exclude_unset=True)
    _validate_profile_values(values)
    if "name" in values and values["name"] is not None:
        values["name"] = clean_profile_name(values["name"]) or values["name"]
    # Validasi terhadap keadaan AKHIR (nilai lama + patch), bukan hanya field yang
    # ikut di-patch: patch `vlan_db_id` saja pada profile OLT A yang tadinya
    # menunjuk VLAN OLT A harus tetap dicek terhadap OLT A, dan sebaliknya.
    merged_olt = values.get("olt_id", profile.olt_id)
    merged_vlan = values.get("vlan_db_id", profile.vlan_db_id)
    _require_global_write(profile.olt_id, user)
    _require_global_write(merged_olt, user)
    await _check_refs(db, merged_olt, merged_vlan, user,
                      enforce_vlan_active=merged_vlan != profile.vlan_db_id
                      or merged_olt != profile.olt_id)
    if "name" in values or "olt_id" in values:
        if await _duplicate_exists(db, values.get("name", profile.name),
                                   profile.direction, merged_olt, profile.id):
            raise ConflictError("A speed profile with that name already exists for this OLT")
    # PENDEKATAN TERAMAN untuk profile yang dipakai ONU: tolak perubahan yang
    # memengaruhi perangkat (nama/kecepatan/OLT/VLAN) selama masih dipakai. Alasan:
    # push ulang membuat device profile BARU dan membuat yang lama yatim, sementara
    # ONU yang sudah ter-apply tetap memakai profile lama sampai di-apply ulang
    # satu per satu — jadi "edit lalu push" diam-diam tetap menyimpang. Perubahan
    # deskripsi dan is_active (termasuk mengaktifkan kembali) tetap diizinkan.
    col = Onu.download_speed_profile_id if profile.direction == "download"\
        else Onu.upload_speed_profile_id
    in_use = await db.scalar(
        select(func.count()).select_from(Onu).where(col == profile.id, Onu.deleted_at.is_(None))) or 0
    device_fields = {"name": profile.name, "speed_kbps": profile.speed_kbps,
                     "olt_id": profile.olt_id, "vlan_db_id": profile.vlan_db_id}
    changed = [f for f, old in device_fields.items()
               if f in values and values[f] != old]
    if in_use and changed:
        raise ConflictError(
            f"Speed profile is still used by {in_use} ONUs; changing {', '.join(changed)} is rejected "
            "so the database and device do not diverge. Create a new profile and apply it "
            "to the ONUs, or detach this profile from the ONUs first.")
    # Preset merujuk profile lewat NAMA: menonaktifkan profile yang
    # dirujuk preset membuat preset itu jalan buntu (validasi preset
    # memperlakukan profile nonaktif sebagai tidak ada), jadi tolak
    # seperti hapus. Ganti nama sebaliknya diteruskan ke preset di
    # bawah supaya rujukannya mengikuti profile yang sama.
    preset_refs: list[OnuPreset] = []
    if "name" in changed or "olt_id" in changed\
            or values.get("is_active") is False:
        preset_refs = await _preset_refs(db, profile, profile.name)
    if preset_refs and values.get("is_active") is False and profile.is_active:
        raise ConflictError(
            f"Speed profile is still used by {len(preset_refs)} ONU presets; "
            "change the presets first before disabling this profile")
    if preset_refs and "olt_id" in changed:
        # Pindah cakupan OLT dinilai seperti nonaktif: preset
        # yang pemiliknya tidak bisa menargetkan OLT tujuan
        # (atau profile global yang menjadi per-OLT) terdampar
        # menunjuk nama di luar cakupannya (putaran 223).
        # Pindah ke global tidak mendamparkan siapa pun, dan
        # pemilik yang penerima akses OLT tujuan tetap sah.
        new_owners = None if merged_olt is None else\
            await olt_preset_owner_ids(db, merged_olt)
        superadmin_ids = set()
        if new_owners is not None:
            owner_ids = {p.owner_id for p in preset_refs}
            superadmin_ids = set(await db.scalars(
                select(User.id).where(User.id.in_(owner_ids),
                                      User.role == SUPERADMIN)))
        stranded = _stranded_preset_refs(
            preset_refs, new_owners, superadmin_ids)
        if stranded:
            raise ConflictError(
                f"Speed profile is still used by {len(stranded)} ONU presets "
                "whose owners cannot use the destination OLT; change "
                "the presets first or grant access to the destination OLT before "
                "moving this profile")
    if preset_refs and "name" in changed and (
            (clean_profile_name(values["name"]) or values["name"]).lower()
            != (clean_profile_name(profile.name) or profile.name).lower()):
        # Ganti nama diteruskan ke preset perujuk di bawah, tetapi
        # penerusan itu memutus preset yang nama lamanya juga cocok
        # ke profile lain dalam cakupan pemiliknya (nama sama di
        # OLT lain atau profile global): preset tidak terikat satu
        # OLT, jadi tidak ada satu penulisan ulang yang benar untuk
        # semua OLT tujuannya. Tolak 409 seperti preset terdampar
        # pindah OLT; ganti nama yang hanya beda huruf besar/kecil
        # atau suffix perangkat tidak mengubah pencocokan dan
        # tetap diteruskan (putaran 229).
        ambiguous = await _rename_ambiguous_preset_refs(
            db, profile, preset_refs)
        if ambiguous:
            raise ConflictError(
                f"Speed profile name is still used by {len(ambiguous)} "
                "ONU presets that also match a same-named profile "
                "on another OLT; change the presets first or rename "
                "that same-named profile before renaming "
                "this profile")
    effective = effective_changes(profile, values)
    if not effective:
        return await list_one(db, profile_id, user)
    for field, value in effective.items():
        setattr(profile, field, value)
    if preset_refs and "name" in changed:
        field = "download_profile" if profile.direction == "download"\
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
                "A speed profile with that name already exists for this OLT") from exc
        raise
    return await list_one(db, profile_id, user)


async def get_or_create_from_device(db: AsyncSession, olt_id: int, device_name: str,
                                    direction: str, kbps: int | None) -> SpeedProfile | None:
    """Baris `speed_profiles` untuk profil yang SUDAH ADA di device.

    Kunci = (olt_id, lower(device_profile_id)): nama device-nya yang unik, bukan nama
    tampilan. Idempoten; `speed_kbps` hanya diisi sekali supaya nilai yang diubah operator
    tidak ditimpa tiap sinkron. kbps None = device tidak melaporkannya -> tidak dibuat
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
    # Batas di titik tulis seperti kesehatan OLT: kbps di luar
    # rentang profil sah (sentinel agen 2147483647, nilai di atas
    # int4, bool) adalah tidak terbaca, bukan master berkecepatan
    # karangan atau DataError yang menggagalkan transaksi sinkron.
    # Driver ZTE sudah membatasinya, tetapi invarian master tidak
    # boleh bergantung pada satu driver (putaran 154).
    if isinstance(kbps, bool) or not isinstance(kbps, int)\
            or not 64 <= kbps <= 10_000_000:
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


async def _row_for(db: AsyncSession, profile: SpeedProfile,
                   user: User | None = None) -> SpeedProfileRow:
    # Satu pernyataan untuk baca-balik satu baris (putaran 96):
    # bentuk lama membayar tiga round trip berurutan (nama OLT,
    # entitas Vlan penuh, hitungan ONU) sesudah _get, padahal
    # ketiganya probe PK/indeks atas baris profil yang sama.
    # Outerjoin memberi None yang sama untuk profil global dan
    # profil tanpa VLAN; hitungan tetap count() atas kolom FK
    # arahnya (index-only lewat indeks parsial profil).
    col = Onu.download_speed_profile_id if profile.direction == "download"\
        else Onu.upload_speed_profile_id
    # Hitungan ter-scope pemanggil seperti daftar (putaran
    # 211); user None hanya jalur internal tanpa pemanggil
    # HTTP ter-scope.
    count_stmt = select(func.count()).select_from(Onu).where(
        col == profile.id, Onu.deleted_at.is_(None))
    if user is not None:
        count_scope = scope_olt_ids(user)
        if count_scope is not None:
            count_stmt = count_stmt.where(Onu.olt_id.in_(count_scope))
    onu_count = count_stmt.scalar_subquery()
    stmt = (
        select(Olt.name, Vlan.vlan_id, Vlan.name, onu_count)
        .select_from(SpeedProfile)
        .outerjoin(Olt, Olt.id == SpeedProfile.olt_id)
        .outerjoin(Vlan, Vlan.id == SpeedProfile.vlan_db_id)
        .where(SpeedProfile.id == profile.id)
    )
    row = (await db.execute(stmt)).first()
    if row is None:
        # Profil terhapus transaksi lain di antara _get dan
        # baca-balik ini: 404 jujur, bukan baris basi.
        raise NotFoundError(f"Speed profile {profile.id} not found")
    olt_name, vlan_id, vlan_name, count = row
    return _row(profile, olt_name, vlan_id, vlan_name, count or 0)


async def list_one(db: AsyncSession, profile_id: int, user: User) -> SpeedProfileRow:
    # JANGAN lewat list_profiles: daftar itu memfilter is_active=True, sehingga
    # update ke is_active=False yang sukses justru dibalas 404. Ambil barisnya
    # langsung (dengan cek scope yang sama seperti _get).
    profile = await _get(db, profile_id, user)
    return await _row_for(db, profile, user)


async def delete_profile(db: AsyncSession, profile_id: int, user: User) -> None:
    require_manager(user)
    profile = await _get(db, profile_id, user, allow_deleted_olt=True,
                         for_update=True)
    _require_global_write(profile.olt_id, user)
    col = Onu.download_speed_profile_id if profile.direction == "download"\
        else Onu.upload_speed_profile_id
    in_use = await db.scalar(
        select(Onu.id).where(col == profile.id, Onu.deleted_at.is_(None)).limit(1)
    )
    if in_use is not None:
        raise ConflictError("Speed profile is still used by an ONU")
    # Preset merujuk lewat nama (bukan FK), jadi constraint DB tidak
    # menahannya: tanpa cek ini hapus profile meninggalkan preset
    # menunjuk nama yang hilang (pola sama dengan _ensure_unused VLAN
    # untuk referensi nomor preset).
    if await _preset_refs(db, profile, profile.name):
        raise ConflictError("Speed profile is still used by an ONU preset and cannot be deleted")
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
            raise ConflictError("Speed profile is still in use and cannot be deleted") from exc
        raise


async def enqueue_push(db: AsyncSession, profile_id: int, user: User) -> int:
    """Tombol "Simpan ke OLT" -> job push_speed_profile."""
    ensure_writes_allowed()
    profile = await _get(db, profile_id, user)
    # Gerbang manager cermin router (putaran 154): push antre job
    # tulis perangkat seperti create/update/delete.
    require_manager(user)
    if profile.olt_id is None:
        raise ConflictError("A global profile (all OLTs) cannot be pushed to a single OLT")
    if not profile.is_active:
        # Profile nonaktif tidak bisa diterapkan ke ONU (authorize dan
        # apply menolaknya): mem-push-nya hanya membuat profile
        # perangkat yang tidak bisa dipakai. Aktifkan dulu.
        raise ConflictError(
            "Speed profile is inactive; enable it first before pushing to the OLT")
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
    # Id kanonis sebelum probe cakupan: nilai mentah pemanggil
    # non-router ("5") sebelumnya tiba di perbandingan kolom
    # bigint get_active/_require_olt_active (putaran 154).
    olt_id = payload_id(olt_id, "olt_id")
    if not await olt_repo.exists_active(db, olt_id, scope_olt_ids(user)):
        raise NotFoundError(f"OLT {olt_id} not found")
    require_manager(user)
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
            "Speed profile is inactive; enable it first before pushing to the OLT")
    if profile.olt_id != job.olt_id:
        # Profile dipindah ke OLT lain (atau menjadi global) sesudah
        # enqueue: driver job ini menunjuk OLT job, bukan OLT profile.
        # Push tetap jalan akan menulis device_profile_id seolah
        # ter-push padahal OLT tujuan profile tidak menerimanya.
        raise ConflictError(
            "Speed profile has moved to another OLT since the job was queued; "
            "re-queue the push from its destination OLT")
    # Potret nilai yang benar-benar dikirim ke perangkat: CLI
    # memakan beberapa detik dan edit operator bisa commit di
    # tengahnya. Penanda ter-push di bawah hanya sah bila baris
    # DB masih persis potret ini saat dibaca ulang terkunci.
    pushed = (profile.name, profile.direction, profile.speed_kbps,
              profile.olt_id)
    result = await driver.create_traffic_profile(
        profile.name, profile.direction, profile.speed_kbps
    )
    verified_existing = False
    if not result.success:
        # Idempotensi push: percobaan sebelumnya bisa sudah membuat
        # profile di perangkat lalu gagal sesudahnya (mis. `write`
        # tidak selesai), dan retry ditolak "already exist" secara
        # permanen padahal keadaan perangkat sudah benar. Penolakan
        # itu hanya diterima sebagai sukses bila profile terbukti ada
        # di perangkat dengan arah dan kbps yang sama persis — profile
        # senama ber-kbps lain (dibuat manual) tetap gagal jujur.
        # Verifikasi dicoba pada kegagalan create apa pun, bukan
        # hanya yang raw_output-nya memuat kata duplikat yang
        # diketahui (269 D5): kata penolakan firmware di luar
        # daftar itu membuat push gagal permanen walau profile
        # terbukti ada persis. Bukti daftar perangkat adalah
        # penentunya; verifikasi yang tidak membuktikan apa-apa
        # mengembalikan kegagalan create asal di bawah.
        device_name = f"{pushed[0]}{DEVICE_SUFFIX[pushed[1]]}"
        try:
            device_profiles = await driver.list_traffic_profiles()
        except Exception:
            device_profiles = []
        verified_existing = any(
            item.name.upper() == device_name.upper()
            and item.direction == pushed[1]
            and item.kbps == pushed[2]
            for item in device_profiles)
    if verified_existing:
        # Keberadaan di running-config bukan bukti tersimpan:
        # penolakan duplikat menghentikan _send_config sebelum
        # langkah write-nya, jadi percobaan pertama yang write-nya
        # gagal transient meninggalkan profile hanya di running.
        # Tanpa write di sini job mengaku sukses dan DB mengaku
        # ter-push padahal startup-config kosong (putaran 266 D5,
        # kelas celah yang ditutup _persist_running di driver
        # putaran 101). Write wajib sukses sebelum penanda
        # ter-push ditulis; kegagalannya dipetakan seperti
        # kegagalan create.
        save_result = await driver.save_config()
        if not save_result.success:
            async def _save_fail_log():
                await log_activity(
                    db, action="speed_profile.push",
                    entity_type="speed_profile", entity_id=str(profile.id),
                    success=False, user_id=job.created_by, job_id=job.id,
                    olt_id=profile.olt_id,
                    raw_command=save_result.raw_command,
                    raw_output=save_result.raw_output,
                    after={"verified_existing": True,
                           "save_failed": True})

            await _save_fail_log()
            # Commit log ter-fencing token klaim (269 C5).
            await job_repo.fenced_log_commit(
                db, job.id, getattr(job, "started_at", None),
                _save_fail_log)
            raise result_error(
                save_result,
                "OLT profile exists but saving it to startup failed")
    async def _push_log():
        await log_activity(db, action="speed_profile.push", entity_type="speed_profile",
                           entity_id=str(profile.id),
                           success=result.success or verified_existing,
                           user_id=job.created_by, job_id=job.id, olt_id=profile.olt_id,
                           raw_command=result.raw_command, raw_output=result.raw_output,
                           after={"verified_existing": True} if verified_existing else None)

    await _push_log()
    if not result.success and not verified_existing:
        await job_repo.fenced_log_commit(
            db, job.id, getattr(job, "started_at", None), _push_log)
        raise result_error(result, "OLT rejected command")
    # Baca ulang terkunci sebelum menandai ter-push: edit yang
    # commit selama CLI berjalan mengubah nama/kbps/OLT (atau
    # menonaktifkan/menghapus profile), dan perangkat berisi
    # nilai potret lama. Menandai baris baru sebagai ter-push
    # membuat apply berikutnya menerapkan kbps lama seolah kbps
    # baru, persis penyimpangan yang penanda kotor di
    # update_profile berusaha cegah. Edit sesudah kunci ini
    # menunggu lalu membaca baris segar termasuk penandanya,
    # jadi penanda kotornya tetap bekerja.
    fresh = await db.get(SpeedProfile, profile_id,
                         populate_existing=True, with_for_update=True)
    if fresh is None:
        await job_repo.fenced_log_commit(
            db, job.id, getattr(job, "started_at", None), _push_log)
        raise NotFoundError(f"Speed profile {profile_id} not found")
    if (fresh.name, fresh.direction, fresh.speed_kbps,
            fresh.olt_id) != pushed or fresh.is_active is False:
        await job_repo.fenced_log_commit(
            db, job.id, getattr(job, "started_at", None), _push_log)
        raise ConflictError(
            "Speed profile changed while the push was running; the device "
            "holds the previous values, push this profile again")
    # Nama profile di device = yang dipakai saat authorize/modify ONU.
    fresh.device_profile_id = f"{pushed[0]}{DEVICE_SUFFIX[pushed[1]]}"
    out = {"raw_command": result.raw_command}
    if verified_existing:
        out["verified_existing"] = True
    return out


def merge_profiles(existing: list[SpeedProfile], device: list) -> list[tuple[str, str, int]]:
    """Ubah tiap profil device jadi (device_name, direction, kbps) untuk
    profile per-arah yang belum ada di DB. Pure function supaya bisa diuji tanpa device.

    `device_name` yang dikembalikan adalah nama device UTUH (dengan
    suffix arahnya) karena pemanggil memakainya apa adanya untuk
    `device_profile_id`; token SmartOLT dan suffix arah dibuang saat
    menulis kolom `name`. Pencocokan "sudah ada" cermin
    get_or_create_from_device (putaran 115): suffix dilepas lewat
    strip_device_suffix (semua bentuk nyata -DOWN/-UP/_DOWN/_DN,
    bukan hanya _DN/_UP huruf besar), kunci nama dibandingkan
    case-insensitive seperti indeks unik lower(name), dan
    device_profile_id yang sudah tersimpan ikut dicocokkan. Bentuk
    lama peka huruf dan hanya melepas _DN/_UP: baris `Paket20` +
    device `PAKET20_DN` melahirkan baris kedua yang menabrak indeks
    unik tiap commit sehingga job sinkron gagal permanen, dan
    `SMARTOLT-HFA_Lite-DOWN` menjadi master duplikat dengan
    device_profile_id karangan `...-DOWN_DN`.
    """
    known = set()
    known_device = set()
    for p in existing:
        known.add(((clean_profile_name(p.name) or "").lower(), p.direction))
        known.add(((clean_profile_name(
            strip_device_suffix(p.name, p.direction)) or "").lower(),
            p.direction))
        if p.device_profile_id:
            known_device.add((p.device_profile_id.lower(), p.direction))
    rows = []
    for item in device:
        # kbps di luar rentang profil sah adalah tidak terbaca
        # (batas titik tulis yang sama dengan
        # get_or_create_from_device): sentinel agen tidak menjadi
        # master dan nilai di atas int4 tidak menggagalkan commit
        # sinkron profil.
        if isinstance(item.kbps, bool) or not isinstance(item.kbps, int)\
                or not 64 <= item.kbps <= 10_000_000\
                or item.direction not in DEVICE_SUFFIX:
            continue
        suffix = DEVICE_SUFFIX[item.direction]
        base = strip_device_suffix(item.name, item.direction)
        display = clean_profile_name(base) or ""
        key = (display.lower(), item.direction)
        device_keys = {(item.name.lower(), item.direction),
                       (f"{base}{suffix}".lower(), item.direction)}
        if key in known or device_keys & known_device:
            continue
        # Nama yang tidak muat kolomnya (name String(100),
        # device_profile_id String(64) nama perangkat utuh) dilewati:
        # memotong device_profile_id akan mengarang nama CLI yang
        # salah, dan satu nama panjang tidak boleh menggagalkan
        # seluruh job sinkron profil.
        if not display or len(display) > 100 or len(item.name) > 64:
            continue
        rows.append((item.name, item.direction, item.kbps))
        # Nama bersih yang sama dari dua nama perangkat (mis.
        # SMARTOLT-5M dan 5M) adalah satu profil: tanpa ini baris
        # kedua menabrak indeks unik saat commit sinkron.
        known.add(key)
        known_device |= device_keys
    return rows


async def sync_from_olt(db: AsyncSession, job: Job, driver: OltDriver) -> dict:
    device = await driver.list_traffic_profiles()
    existing = list((await db.execute(
        select(SpeedProfile).where(SpeedProfile.olt_id == job.olt_id)
    )).scalars().all())
    added = merge_profiles(existing, device)
    for device_name, direction, kbps in added:
        # `name` kolom = nama tampilan (bersih, tanpa suffix arah);
        # `device_profile_id` = nama di perangkat apa adanya, karena
        # dipakai di command CLI saat authorize/modify. Bentuk lama
        # menyusun ulang suffix _DN/_UP sehingga profil -DOWN/-UP
        # perangkat tersimpan dengan nama CLI karangan (putaran 115).
        db.add(SpeedProfile(
            name=clean_profile_name(strip_device_suffix(device_name, direction)),
            direction=direction,
            speed_kbps=kbps, olt_id=job.olt_id,
            device_profile_id=device_name))
    # Sebelumnya sync tidak mencatat apa pun (padahal menambahkan baris baru):
    # jejak "siapa menarik profile dari OLT ini dan apa yang ditambahkan" hilang.
    unmapped = sum(1 for item in device if item.kbps is None)
    await log_activity(db, action="speed_profile.sync", entity_type="speed_profile",
                       success=True, user_id=job.created_by, job_id=job.id,
                       olt_id=job.olt_id,
                       after={"found": len(device), "added": len(added),
                              "unmapped": unmapped})
    return {"found": len(device), "added": len(added), "unmapped": unmapped}
