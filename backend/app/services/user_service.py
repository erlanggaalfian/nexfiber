"""User CRUD scoped per role (PRD 3.4.9 + 3.7). Delete is a soft-delete (`deleted_at`),
never a row removal, so Logs and `olts.owner_id` keep pointing at a real row.
"""

import secrets
from datetime import UTC, datetime

from sqlalchemy import delete, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import (
    ConflictError,
    ForbiddenError,
    NotFoundError,
    ValidationAppError,
    integrity_constraint,
    is_fk_violation,
    is_unique_violation,
    short_repr,
)
from app.core.like import clean_search_term
from app.core.payload_int import payload_id
from app.core.rbac import ADMIN, SUPERADMIN, USER, require_manager, scope_olt_ids
from app.core.security import hash_password_async
from app.core.serial import ascii_lower
from app.models.olt import OltAccess
from app.models.user import User
from app.repositories import user_repo
from app.repositories.activity_log_repo import log_activity
from app.schemas.user import UserCreate, UserOut, UserUpdate

TEMP_PASSWORD_BYTES = 12


def _out(row: tuple[User, str | None, int]) -> UserOut:
    user, admin_username, olt_count = row
    return UserOut(
        id=user.id, username=user.username, full_name=user.full_name, role=user.role,
        admin_id=user.admin_id, admin_username=admin_username, olt_count=olt_count,
        is_active=user.is_active, must_change_password=user.must_change_password,
        last_login_at=user.last_login_at, created_at=user.created_at,
    )


_ROLES = frozenset({SUPERADMIN, ADMIN, USER})


def _require_list_role(viewer: User, role: str | None) -> None:
    # Gerbang peran service cermin router manager (putaran 115):
    # role user tidak pernah mencapai halaman ini (PRD 3.7).
    require_manager(viewer)
    # Gerbang service cermin pola router GET /api/users: role di luar
    # enum users.role sebelumnya diteruskan ke perbandingan kolom
    # enum Postgres dan meledak DataError (22P02) bagi pemanggil
    # non-router; string kosong lolos sebagai "tanpa saringan"
    # diam-diam lewat `if role:` di repository. Keduanya 422 di sini.
    # Nilai tak-terhash (list/dict) diperiksa tipenya dulu: `in`
    # pada frozenset melempar TypeError untuk kunci tak-terhash
    # sebelum 422 tercapai, dan gema nilai dibatasi short_repr
    # (pola _require_kind Graph Data, putaran 115).
    if role is not None and (not isinstance(role, str) or role not in _ROLES):
        raise ValidationAppError(f"Unknown role filter: {short_repr(role)}")


async def list_users_page(db: AsyncSession, viewer: User,
                          role: str | None = None, q: str | None = None, *,
                          limit=None, offset=0) -> tuple[list[UserOut], int]:
    """Halaman daftar user + total terlihat (putaran 286):
    jalur API terplafon MASTER_LIST_MAX tanpa limit, gerbang
    role yang sama dengan list_users mendahului query.

    q (putaran 302 A302-1) menyaring username/full_name di
    server: pencarian klien atas daftar terplafon tidak pernah
    menemukan user di luar plafon. Total memakai saringan
    yang sama."""
    from app.core.pagination import master_limit_offset

    _require_list_role(viewer, role)
    term = clean_search_term(q)
    limit, offset = master_limit_offset(limit, offset)
    rows, total = await user_repo.list_visible_with_total(
        db, viewer, role, term, limit=limit, offset=offset)
    return [_out(row) for row in rows], total


async def _get(db: AsyncSession, user_id: int, viewer: User) -> tuple[User, str | None, int]:
    require_manager(viewer)
    user_id = payload_id(user_id, "user_id")
    row = await user_repo.get_visible(db, user_id, viewer)
    if row is None:
        raise NotFoundError(f"User {user_id} not found")
    return row


async def get_user(db: AsyncSession, user_id: int, viewer: User) -> UserOut:
    return _out(await _get(db, user_id, viewer))


async def get_olt_access(db: AsyncSession, user_id: int,
                         viewer: User) -> list[int]:
    """Checklist akses OLT satu pengguna (putaran 534 E):
    gerbang manager/visibilitas dan daftar id satu statement
    repo, bukan get_user penuh yang hasilnya dibuang lalu
    access_olt_ids terpisah. 404-nya sama dengan _get."""
    require_manager(viewer)
    user_id = payload_id(user_id, "user_id")
    olt_ids = await user_repo.visible_access_olt_ids(
        db, user_id, viewer, scope_olt_ids(viewer))
    if olt_ids is None:
        raise NotFoundError(f"User {user_id} not found")
    return olt_ids


async def _parent_id(db: AsyncSession, role: str, admin_id: int | None, actor: User,
                     target_id: int | None = None,
                     admin_id_explicit: bool = False) -> int | None:
    """Admin only ever creates Users under itself; Superadmin must name the parent Admin."""
    if role != USER:
        if admin_id_explicit and admin_id is not None:
            # admin_id terisi pada peran admin/superadmin sebelumnya
            # dibuang diam-diam dan API menjawab sukses seolah diterima.
            raise ValidationAppError(
                "Parent Admin is only for the User role; clear admin_id")
        return None
    if actor.role != SUPERADMIN:
        # admin_id eksplisit milik Admin lain (atau hantu)
        # sebelumnya ditimpa actor.id diam-diam dan API menjawab
        # 201 seolah induk yang diminta diterima, padahal user
        # lahir di tenant aktor (putaran 294): pola yang sama
        # dengan cabang non-User di atas yang sudah menolak
        # admin_id terisi. admin_id dirinya sendiri tetap sah.
        if admin_id_explicit and admin_id is not None\
                and payload_id(admin_id, "admin_id") != actor.id:
            raise ValidationAppError(
                "Admin can only create Users under itself; "
                "clear admin_id or set it to your own id")
        parent_id = actor.id
    elif admin_id is None:
        raise ValidationAppError("User must have a parent Admin")
    else:
        parent_id = payload_id(admin_id, "admin_id")
    if target_id is not None and parent_id == target_id:
        # Demote Admin ke user dengan admin_id dirinya sendiri: baris
        # target masih Admin aktif saat dibaca, jadi cek induk biasa
        # lolos, lalu scope peran user (owner = admin_id) mempertahankan
        # akses masa Admin dan count_children menghitung dirinya anak.
        raise ValidationAppError(
            "User cannot be their own parent Admin")
    # Kunci baris induk sebelum menilai aktifnya: tanpa kunci, Admin
    # induk bisa dinonaktifkan permintaan bersamaan sesudah cek ini
    # tetapi sebelum commit, meninggalkan anak aktif di bawah Admin
    # nonaktif. Jalur nonaktif mengunci baris yang sama, jadi tepat
    # satu dari keduanya yang menang.
    parent = await user_repo.lock_user(db, parent_id)
    if parent is None or parent.deleted_at is not None or parent.role != ADMIN\
            or not parent.is_active:
        # is_active sebelumnya tidak dicek padahal docstring menyebut "aktif":
        # user baru di bawah Admin nonaktif langsung bekerja lewat scope induknya.
        raise ConflictError("Parent Admin must be an active Admin")
    return parent.id


async def _parent_active(db: AsyncSession, user: User) -> None:
    """Saat user diaktifkan kembali, induknya harus masih Admin aktif;
    kalau tidak, user itu akan langsung bekerja lewat scope induk
    yang bukan Admin aktif.

    Cermin _parent_id (putaran 220): induk yang barisnya hilang,
    ter-soft-delete, berganti peran bukan Admin (mis. promosi lama
    ke Superadmin sebelum penjaga promosi beranak ada), atau
    nonaktif semuanya bukan induk sah. Bentuk lama hanya menilai
    baris yang ditemukan dan hanya deleted_at/is_active, sehingga
    reaktivasi anak Admin yang sudah menjadi Superadmin lolos dan
    scope anak (owner = admin_id) ikut membuka OLT milik
    Superadmin itu."""
    if user.admin_id is None:
        return
    parent = await user_repo.lock_user(db, user.admin_id)
    if parent is None or parent.deleted_at is not None\
            or parent.role != ADMIN or not parent.is_active:
        raise ConflictError(
            "Parent Admin is not an active Admin; move this User to an "
            "active Admin first or activate the parent")


def _may_set_role(role: str, actor: User) -> None:
    """Superadmin may create any role (peers included); an Admin may create Admins and
    Users, never a Superadmin. Role "user" never reaches here (router gate, PRD 3.7).
    ponytail: an Admin-created Admin is not visible to its creator (visibility is still
    `admin_id`-based per PRD 3.7); add a `created_by` column if that becomes a problem.
    """
    if role == SUPERADMIN and actor.role != SUPERADMIN:
        raise ForbiddenError("Only Superadmin can create a Superadmin")


def _not_self(user: User, actor: User, what: str) -> None:
    """Nobody locks itself out of the app."""
    if user.id == actor.id:
        raise ValidationAppError(f"You cannot {what} your own account")


async def _save(db: AsyncSession) -> None:
    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        # Sebelumnya SEMUA IntegrityError dipetakan ke "Username sudah dipakai",
        # termasuk pelanggaran kolom lain. Bedakan berdasarkan nama constraint
        # bila bisa dibaca dari pesan DB; sisanya tetap ConflictError generik.
        # Pesan spesifik hanya untuk constraint unik yang dikenal;
        # FK (induk terhapus dalam balapan) menjadi konflik generik dan
        # SQLSTATE lain naik sebagai galat server, bukan "username
        # sudah dipakai" palsu.
        constraint = integrity_constraint(exc) or ""
        msg = str(getattr(exc, "orig", exc))
        # Nama constraint partial unique yang benar (model user.py):
        # uq_users_username_active, bukan users_username_key lama. Nama lama
        # tetap dicek sebagai fallback bila DB belum dimigrasi.
        if is_unique_violation(exc) and (
                "uq_users_username_active" in constraint or "uq_users_username_active" in msg
                or "users_username_key" in constraint or "users_username_key" in msg):
            raise ConflictError("Username already in use") from exc
        if is_unique_violation(exc) and (
                "uq_users_email_active" in constraint or "uq_users_email_active" in msg
                or "users_email_key" in constraint or "users_email_key" in msg):
            raise ConflictError("Email already in use") from exc
        if is_unique_violation(exc) or is_fk_violation(exc):
            raise ConflictError("User data conflicts with existing data") from exc
        raise


def _validate_user_fields(values: dict) -> None:
    """Gerbang terakhir service pengguna (putaran 115).

    Skema router membatasi username/pola, nama, password, dan
    peran; pemanggil non-router sebelumnya bisa menyimpan
    username kosong (strip dari "  "), nama spasi saja, password
    kosong ter-hash, dan peran asing menjadi DataError mentah.
    Username dinormalisasi di tempat (strip + lowercase)."""
    import re

    if "username" in values:
        username = values["username"]
        if not isinstance(username, str):
            raise ValidationAppError("Username is required")
        # ascii_lower, bukan str.lower() (putaran 669): "Kadmin"
        # harus ditolak pola di bawah, bukan disimpan kadmin.
        username = ascii_lower(username.strip())
        if not re.fullmatch(r"[a-z0-9_.-]{3,64}", username):
            raise ValidationAppError(
                "Username must be 3-64 letters/digits/._- characters")
        values["username"] = username
    if "full_name" in values:
        full_name = values["full_name"]
        if not isinstance(full_name, str) or not full_name.strip()\
                or len(full_name.strip()) > 255 or any(
                    ord(c) < 32 or ord(c) == 127 for c in full_name):
            raise ValidationAppError("Full name is required")
        values["full_name"] = full_name.strip()
    if "password" in values and values["password"] is not None:
        password = values["password"]
        if not isinstance(password, str) or not password\
                or len(password) > 128:
            raise ValidationAppError("Password is required (max 128 characters)")
    if "role" in values and values["role"] not in (SUPERADMIN, ADMIN, USER):
        raise ValidationAppError("Unknown role")
    if "is_active" in values and values["is_active"] is not None\
            and not isinstance(values["is_active"], bool):
        raise ValidationAppError("is_active must be true or false")
    if "admin_id" in values and values["admin_id"] is not None:
        # admin_id sebelumnya lolos mentah ke lock_user: True
        # menyamar pengguna 1 (bool == 1 di Python) dan teks/raksasa
        # meledak galat tipe bigint 500. Id digit sah dikanonikkan.
        values["admin_id"] = payload_id(values["admin_id"], "admin_id")


async def create_user(db: AsyncSession, body: UserCreate, actor: User) -> UserOut:
    # Gerbang peran service (putaran 115): aktor role user
    # sebelumnya bisa membuat akun admin lewat service langsung.
    require_manager(actor)
    fields = {"username": body.username, "full_name": body.full_name,
              "password": body.password, "role": body.role,
              "admin_id": body.admin_id}
    _validate_user_fields(fields)
    body.username = fields["username"]
    body.full_name = fields["full_name"]
    body.admin_id = fields["admin_id"]
    _may_set_role(body.role, actor)
    # Guard _username_taken_by_deleted DIHAPUS: partial unique
    # uq_users_username_active (WHERE deleted_at IS NULL) sudah mengizinkan
    # pemakaian ulang username dari baris soft-delete, dan guard lama justru
    # memblokirnya lagi di lapisan aplikasi. Duplikat aktif tetap ditolak
    # oleh constraint DB yang dipetakan di _save di atas.
    user = User(
        # Username disimpan lowercase: "Budi" dan "budi" adalah akun yang
        # sama (indeks unik parsial lipatan ASCII username penjaganya).
        username=ascii_lower(body.username.strip()),
        full_name=body.full_name, role=body.role,
        password_hash=await hash_password_async(body.password),
        admin_id=await _parent_id(db, body.role, body.admin_id, actor,
                                  admin_id_explicit=body.admin_id is not None),
    )
    db.add(user)
    await _save(db)
    await log_activity(db, action="user.create", entity_type="user", entity_id=str(user.id),
                       success=True, user_id=actor.id,
                       after={"username": user.username, "role": user.role,
                              "admin_id": user.admin_id})
    await db.commit()
    await db.refresh(user)
    # Read back from the row itself, not through the visibility filter: an Admin creating an
    # Admin peer may not see it afterwards (visibility is admin_id-based, PRD 3.7) and a
    # scoped re-read would answer 404 on a creation that did succeed.
    # Hanya username induk yang dirender (putaran 593): satu
    # kolom, bukan entitas penuh ber-password_hash. Baris induk
    # hilang menjawab None persis seperti parent None lama.
    parent_username = await db.scalar(
        select(User.username).where(User.id == user.admin_id)) \
        if user.admin_id else None
    return _out((user, parent_username, 0))


async def _is_last_active_superadmin(db: AsyncSession, user: User) -> bool:
    """Target adalah Superadmin AKTIF terakhir (DECISIONS).

    Satu definisi untuk penjaga demote dan nonaktif/hapus:
    hitungan aktif <= 1 saja tidak cukup, karena Superadmin yang
    sudah nonaktif bukan bagian hitungan itu. Menilai hitungan
    saja membuat baris nonaktif tidak pernah bisa dihapus atau
    didemote selama tepat satu Superadmin aktif lain tersisa,
    padahal menghapusnya tidak mengurangi Superadmin aktif
    (putaran 644). Target nonaktif juga melewati query hitungan.
    """
    return user.role == SUPERADMIN and bool(user.is_active) \
        and await user_repo.count_active_superadmins(db) <= 1


async def _lock_last_superadmin(db: AsyncSession) -> None:
    """Kunci advisory transaksi (seperti setup): menahan semua demote/nonaktif/
    hapus Superadmin lain sampai transaksi ini commit/rollback, supaya cek
    "Superadmin terakhir" tidak bisa dilompati dua permintaan bersamaan.
    Kunci dilepas otomatis di akhir transaksi (xact), bukan manual."""
    await db.execute(text("SELECT pg_advisory_xact_lock(hashtext('nexfiber_last_superadmin'))"))


async def _lock_user_rows(db: AsyncSession, user_ids, target_id: int) -> None:
    """Kunci baris-baris user dalam urutan id menaik (urutan global yang
    sama di semua jalur tulis user, supaya dua update yang saling
    menunjuk induk tidak deadlock). Target yang ternyata sudah
    ter-soft-delete sesudah cek visibilitas dibaca sebagai tidak ada;
    induk terhapus dinilai cek induknya sendiri."""
    for uid in sorted(set(user_ids)):
        locked = await user_repo.lock_user(db, uid)
        if uid == target_id and (locked is None or locked.deleted_at is not None):
            raise NotFoundError(f"User {uid} not found")


async def update_user(db: AsyncSession, user_id: int, body: UserUpdate, actor: User) -> UserOut:
    user, _, olt_count = await _get(db, user_id, actor)
    # Id kanonis dari baris terverifikasi: kunci baris dan
    # hitung OLT di bawah tidak memakai user_id mentah (campuran
    # str/int di lock_ids meledak TypeError saat sorted).
    user_id = user.id
    values = body.model_dump(exclude_unset=True)
    _validate_user_fields(values)
    # Kunci baris target (dan calon induknya) SEBELUM cek nonaktif/
    # demote/reaktivasi, lalu hitung ulang jumlah OLT sesudah kunci:
    # angka dari _get bisa basi bila transfer OLT atau pembuatan anak
    # commit bersamaan di antara cek dan commit transaksi ini.
    lock_ids = {user_id}
    if values.get("is_active") is True and user.admin_id is not None:
        lock_ids.add(user.admin_id)
    if "role" in values or "admin_id" in values:
        if values.get("role", user.role) == USER:
            parent_candidate = actor.id if actor.role != SUPERADMIN\
                else values.get("admin_id", user.admin_id)
            if parent_candidate is not None:
                lock_ids.add(parent_candidate)
    await _lock_user_rows(db, lock_ids, user_id)
    olt_count = await user_repo.count_owned_olts(db, user_id)
    # Ganti password SENDIRI hanya lewat POST /api/auth/change-password:
    # jalur itu memverifikasi password lama dan menolak password baru
    # yang sama dengan lama (temuan T6). PATCH ini tidak membawa
    # password lama, jadi membiarkan password sendiri lewat sini
    # memberi jalan kedua yang lebih lemah: sesi yang dicuri bisa
    # mengganti password permanen tanpa tahu password saat ini.
    # Manager menyetel password ORANG LAIN tetap sah di sini (flag
    # must_change_password dipaksa menyala di bawah).
    if user.id == actor.id and values.get("password"):
        raise ValidationAppError(
            "Change your own password on the Change password page, "
            "not through edit user")
    # Ambil kunci SEBELUM cek demote/nonaktif, supaya hitungan di bawah ini
    # dibaca setelah kunci dipegang (bukan sebelum). Hanya bila targetnya
    # Superadmin dan aksinya demote atau nonaktif — update biasa tidak perlu
    # diserialisasi.
    if user.role == SUPERADMIN and (values.get("role") not in (None, SUPERADMIN)
                                    or values.get("is_active") is False):
        await _lock_last_superadmin(db)

    if {"role", "admin_id"} & values.keys() and actor.role != SUPERADMIN:
        raise ForbiddenError("Only Superadmin can change role or parent Admin")
    if values.get("is_active") is False:
        _not_self(user, actor, "deactivate")
        await _check_deactivable(db, user, olt_count)

    role = values.get("role", user.role)
    if "role" in values:
        _may_set_role(role, actor)
        # Proteksi demote, sejajar dengan proteksi nonaktif: Superadmin terakhir
        # tidak boleh didemote (sebelumnya hanya nonaktif yang dicek, sehingga
        # PATCH role bisa mengunci sistem dari tier Superadmin). Admin yang
        # masih memiliki OLT juga tidak boleh didemote jadi user.
        if role != SUPERADMIN\
                and await _is_last_active_superadmin(db, user):
            raise ConflictError("The last Superadmin cannot be demoted")
        # Demote menuju USER dari peran mana pun (Admin maupun Superadmin)
        # ditolak bila masih memiliki OLT: owner_of peran user adalah
        # admin_id induknya, sehingga OLT milik Superadmin yang didemote
        # langsung ke User menjadi yatim dari scope tenant mana pun.
        if role == USER and user.role != USER and olt_count:
            raise ConflictError(
                f"This user still owns {olt_count} OLT(s). Move or delete the OLT(s) first")
        # Demote Admin beranak: sejajar jalur nonaktif/hapus. Tanpa ini anak
        # tetap admin_id menunjuk User berperan user, dan scope anak (owner_of
        # = admin_id) tetap membuka OLT induk lama walau induknya kini
        # berscope lewat Admin barunya.
        if role == USER and user.role != USER\
                and await user_repo.count_children(db, user.id):
            raise ConflictError(
                "This user still has Users under them. Delete or move them first")
        # Promosi Admin beranak ke Superadmin (putaran 220): sejajar
        # demote ke User di atas. Anak tetap admin_id menunjuk
        # Superadmin, padahal _parent_id mewajibkan induk berperan
        # Admin aktif; scope anak (owner_of = admin_id) lalu ikut
        # membuka setiap OLT yang dimiliki Superadmin itu, bukan
        # hanya armada tenant Admin asalnya. Pindahkan/hapus anak
        # dulu, baru promosikan.
        if role == SUPERADMIN and user.role == ADMIN\
                and await user_repo.count_children(db, user.id):
            raise ConflictError(
                "This Admin still has Users under them. Delete or move them first")
    before = {field: getattr(user, field) for field in
              ("role", "admin_id", "full_name", "is_active", "must_change_password")}
    if "role" in values or "admin_id" in values:
        # Hitung induk baru SEBELUM mengubah role: _parent_id membaca DB
        # dan autoflush perubahan role yang pending akan menabrak check
        # constraint ck_users_admin_id (role user wajib admin_id terisi)
        # selagi admin_id lama masih kosong.
        new_admin_id = await _parent_id(
            db, role, values.get("admin_id", user.admin_id), actor,
            target_id=user.id, admin_id_explicit="admin_id" in values)
        if "role" in values:
            user.role = role
        user.admin_id = new_admin_id
        if role == USER and before["role"] != USER:
            # Demote ke User: baris olt_access atas nama pengguna ini
            # adalah pemberian akses tingkat Admin. Scope User memang
            # mengabaikannya (yang dipakai Admin induknya), tetapi
            # baris basi itu hidup lagi diam-diam bila pengguna
            # dipromosikan kembali jadi Admin. Hapus sekarang.
            await db.execute(
                delete(OltAccess).where(OltAccess.user_id == user.id))
    # Reaktivasi dinilai terhadap induk KEADAAN AKHIR (putaran 115):
    # PATCH gabungan {admin_id: B_aktif, is_active: true} untuk user
    # di bawah Admin nonaktif sebelumnya ditolak karena _parent_active
    # membaca induk lama sebelum pemindahan diterapkan, padahal
    # keadaan akhirnya sah. Blok peran/induk di atas sudah
    # memvalidasi induk baru lewat _parent_id; di sini admin_id
    # pengguna sudah final.
    if values.get("is_active") is True:
        await _parent_active(db, user)
    if values.get("password"):
        user.password_hash = await hash_password_async(values["password"])
        # Password yang diset orang lain (manager) wajib diganti pemilik
        # akun saat login berikutnya, sama seperti reset_password; hanya
        # ganti password sendiri yang membersihkan penanda ini.
        user.must_change_password = user.id != actor.id
    if "full_name" in values:
        user.full_name = values["full_name"]
    if "is_active" in values:
        user.is_active = values["is_active"]

    changed = {field: getattr(user, field) for field, old in before.items()
               if getattr(user, field) != old}
    if not changed and not values.get("password"):
        # PATCH tanpa perubahan efektif: lepas kunci baris dan jawab
        # keadaan sekarang tanpa log "user.update" palsu. Id dari
        # parameter dan aktor disegarkan: rollback mengedaluarsakan
        # semua objek sesi, termasuk aktor yang dibaca cek scope.
        await db.rollback()
        await db.refresh(actor)
        return await get_user(db, user_id, actor)
    await _save(db)
    await log_activity(db, action="user.update", entity_type="user", entity_id=str(user.id),
                       success=True, user_id=actor.id,
                       after={k: v for k, v in changed.items()
                              if k != "must_change_password"}
                       | ({"password": "[REDACTED]"} if values.get("password") else {}))
    await db.commit()
    return await get_user(db, user.id, actor)


async def _check_deactivable(db: AsyncSession, user: User, olt_count: int) -> None:
    """PRD 3.4.9: an Admin that still owns OLTs must hand them over first; and the last
    active Superadmin can never be locked out.

    Penolakan di sini dan penjaga demote/induk di atas adalah
    prasyarat keadaan target, bukan bentuk isian: dijawab
    ConflictError 409 mengikuti taksonomi repo (putaran 211,
    diselaraskan putaran 214), bukan 422.
    """
    if olt_count:
        raise ConflictError(
            f"This user still owns {olt_count} OLT(s). Move or delete the OLT(s) first"
        )
    # Sebelumnya hanya delete_user yang memeriksa anak; menonaktifkan Admin
    # membiarkan seluruh subtree tetap login dan mengakses OLT induk nonaktif.
    if await user_repo.count_children(db, user.id):
        raise ConflictError(
            "This user still has Users under them. Delete or move them first")
    if await _is_last_active_superadmin(db, user):
        raise ConflictError("The last Superadmin cannot be deactivated")


async def delete_user(db: AsyncSession, user_id: int, actor: User) -> None:
    """Soft-delete only (`deleted_at` + is_active=False), same as OLT/ONU: Logs and
    olts.owner_id keep pointing at a real row (PRD 3.4.9).
    """
    user, _, olt_count = await _get(db, user_id, actor)
    user_id = user.id
    _not_self(user, actor, "delete")
    # Kunci baris target dan hitung ulang OLT/anak sesudahnya, sama
    # seperti update: cek hapus tidak boleh membaca angka basi.
    await _lock_user_rows(db, {user_id}, user_id)
    olt_count = await user_repo.count_owned_olts(db, user_id)
    if user.role == SUPERADMIN:
        await _lock_last_superadmin(db)
    await _check_deactivable(db, user, olt_count)
    if await user_repo.count_children(db, user.id):
        raise ConflictError("This user still has Users under them. Delete or move them first")
    user.deleted_at = datetime.now(UTC)
    user.is_active = False
    await log_activity(db, action="user.delete", entity_type="user", entity_id=str(user.id),
                       success=True, user_id=actor.id,
                       before={"username": user.username, "role": user.role})
    await db.commit()


async def reset_password(db: AsyncSession, user_id: int, actor: User) -> str:
    """Returns a one-time temp password; the user must change it at next login."""
    user, _, _ = await _get(db, user_id, actor)
    user_id = user.id
    # Reset diri sendiri ditolak seperti PATCH password sendiri: respons
    # mengembalikan temp password, jadi sesi yang dicuri bisa mengambil
    # alih akun permanen tanpa tahu password lama. Ganti password
    # sendiri hanya lewat POST /api/auth/change-password.
    if user.id == actor.id:
        raise ValidationAppError(
            "Change your own password on the Change password page, "
            "not through password reset")
    # Kunci baris target sebelum menulis hash (cermin update/hapus):
    # tanpa kunci, reset bersamaan dengan hapus bisa menulis kata
    # sandi ke baris yang baru ter-soft-delete, dan dua reset
    # bersamaan sama-sama mengembalikan kata sandi sementara padahal
    # hanya yang commit terakhir yang berlaku. _lock_user_rows
    # membaca target terhapus sesudah cek visibilitas sebagai 404.
    await _lock_user_rows(db, {user_id}, user_id)
    temp = secrets.token_urlsafe(TEMP_PASSWORD_BYTES)
    user.password_hash = await hash_password_async(temp)
    user.must_change_password = True
    await log_activity(db, action="user.reset_password", entity_type="user",
                       entity_id=str(user.id), success=True, user_id=actor.id)
    await db.commit()
    return temp
