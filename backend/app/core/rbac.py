"""Roles & OLT scope (PRD 3.7). Superadmin = all OLTs, Admin = OLTs it owns, User = OLTs of
its Admin. Out-of-scope reads answer 404 so other Admins' data never leaks.

Kepemilikan OLT dibagi: selain `olts.owner_id` (pemilik utama), baris `olt_access`
memberi Admin/Superadmin lain akses penuh ke OLT yang sama. Scope satu-satunya tempat
aturan itu ditulis — semua query ONU/OLT/log/job memakai `scope_olt_ids` (DRY).
"""

from types import SimpleNamespace

from sqlalchemy import Select, or_, select, union, union_all

from app.core.exceptions import ForbiddenError, NotFoundError
from app.core.payload_int import payload_id
from app.models.olt import Olt, OltAccess
from app.models.user import User

SUPERADMIN, ADMIN, USER = "superadmin", "admin", "user"
MANAGERS = {SUPERADMIN, ADMIN}  # manage OLTs, delete ONU, restore factory

# None = no restriction; otherwise a subquery of allowed olts.id for `col.in_(scope)`.
Scope = Select | None

async def load_actor(db, user_id: int, *,
                     include_must_change: bool = False
                     ) -> SimpleNamespace | None:
    """Aktor/pembuat job dari lima kolom saja, bukan entitas penuh.

    Jalur job dan gerbang peran service hanya membaca id (log,
    created_by), role (require_manager/require_superadmin), dan
    admin_id (scope_olt_ids lewat owner_of), ditambah deleted_at/
    is_active pada recheck wewenang worker; bentuk lama
    db.get(User, ...) memuat entitas utuh sehingga password_hash
    ikut terbaca bersama username/email/full_name tanpa pernah
    dibaca (putaran 590 worker, dituntaskan putaran 593 ke handler
    onu_mode/mgmt_ip, rantai WAN authorize, dan update_settings
    VPN). Namespace polos ini cukup untuk semua pembaca itu dan
    tidak pernah dimutasi atau di-refresh pemanggilnya; baris
    hilang tetap None. Bacaan kolom juga selalu membaca baris
    ter-commit terbaru, bukan salinan identity map sesi, jadi
    penurunan peran/nonaktif yang baru commit langsung terlihat.
    Situs yang hanya butuh satu kolom (role, username) membaca
    kolom itu langsung, bukan helper ini; jalur yang memakai
    password_hash atau memutasi baris user (auth, lock_user)
    tetap entitas penuh.

    include_must_change (putaran 606): recheck pembuat job worker
    ikut menilai must_change_password, flag yang menangguhkan
    wewenang sesi pembuat di semua endpoint; situs aktor lain
    tidak membacanya dan tidak ikut membayar kolom keenam."""
    columns = [User.id, User.role, User.admin_id,
               User.deleted_at, User.is_active]
    if include_must_change:
        columns.append(User.must_change_password)
    row = (await db.execute(
        select(*columns).where(User.id == user_id))).first()
    if row is None:
        return None
    return SimpleNamespace(
        id=row[0], role=row[1], admin_id=row[2],
        deleted_at=row[3], is_active=row[4],
        must_change_password=bool(row[5]) if include_must_change
        else False)


def require_manager(user: User) -> None:
    """Gerbang peran service cermin router manager (putaran 115).

    Router menahan jalur API, tetapi service adalah gerbang
    terakhir: pemanggil non-router berperan user sebelumnya bisa
    menulis lewat service yang sama (buat akun, ubah OLT).
    """
    if getattr(user, "role", None) not in MANAGERS:
        raise ForbiddenError("Only Admin and Superadmin can do this")


def require_superadmin(user: User) -> None:
    """Gerbang peran service cermin router superadmin (putaran 115)."""
    if getattr(user, "role", None) != SUPERADMIN:
        raise ForbiddenError("Only Superadmin can do this")


def owner_of(user: User) -> int | None:
    if user.role == SUPERADMIN:
        return None
    return user.id if user.role == ADMIN else user.admin_id

# Owner yang tidak pernah cocok baris mana pun (id selalu >= 1).
NO_OWNER = -1

def owner_scope_id(user: User) -> int | None:
    """Owner untuk filter baca master owner-scoped: None HANYA berarti
    Superadmin tanpa batasan. Non-Superadmin tanpa owner (user yatim
    admin_id NULL dari data lama/suntingan manual) mendapat NO_OWNER
    sehingga daftarnya kosong dan cek `!= owner` selalu menolak —
    pola yang sama dengan scope kosong di scope_olt_ids. Memakai
    owner_of langsung di jalur baca membuat None yatim terbaca sebagai
    Superadmin dan membocorkan master semua tenant."""
    if user.role == SUPERADMIN:
        return None
    owner = owner_of(user)
    return owner if owner is not None else NO_OWNER

def scope_olt_ids(user: User) -> Scope:
    """OLT yang boleh disentuh: pemilik utama ATAU punya baris akses tambahan.

    Untuk role User yang dipakai adalah Admin induknya, jadi User ikut melihat OLT
    yang dibagikan ke Admin-nya.
    """
    owner = owner_of(user)
    if owner is None:
        # Superadmin saja yang tanpa batasan. Non-Superadmin dengan owner None
        # (mis. user yatim tanpa admin_id) sebelumnya mendapat scope None =
        # tanpa batasan; kini scope kosong, bukan tanpa batasan.
        if user.role != SUPERADMIN:
            return select(Olt.id).where(False)
        return None
    shared = select(OltAccess.olt_id).where(OltAccess.user_id == owner)
    return select(Olt.id).where(or_(Olt.owner_id == owner, Olt.id.in_(shared)))

def scoped(stmt: Select, olt_col, scope: Scope) -> Select:
    return stmt if scope is None else stmt.where(olt_col.in_(scope))


def olt_preset_owner_ids_stmt(olt_id: int) -> Select:
    """Bentuk subquery olt_preset_owner_ids untuk pemanggil yang
    wajib tetap satu pernyataan (UNION probe _ensure_unused VLAN):
    pemilik OLT digabung penerima akses bersama dan Superadmin."""
    return union(
        select(Olt.owner_id).where(Olt.id == olt_id),
        select(OltAccess.user_id).where(OltAccess.olt_id == olt_id),
        select(User.id).where(User.role == SUPERADMIN))


async def olt_preset_owner_ids(db, olt_id: int) -> set[int]:
    """Pemilik preset yang presetnya boleh menargetkan OLT ini.

    Preset tidak membawa olt_id, tetapi validasi preset menerima
    rujukan ke OLT dalam scope pemilik preset — termasuk OLT yang
    dibagikan lewat olt_access. Guard hapus/ganti nama master
    per-OLT (VLAN, speed profile) karena itu wajib menghitung
    preset pemilik OLT DAN penerima akses bersama: menghitung
    pemilik saja meninggalkan preset penerima akses menggantung
    ke nomor VLAN/nama profil yang sudah hilang, sedangkan
    menghitung semua tenant memblokir hapus oleh preset tenant
    yang tidak pernah bisa memakai OLT ini (putaran 115).

    Superadmin ikut dihitung (putaran 274): scope validasi
    presetnya None, jadi preset Superadmin sah merujuk profil
    dan VLAN per-OLT mana pun; tanpa cabang ini ganti nama,
    nonaktif, dan hapus master per-OLT lolos di bawah preset
    Superadmin dan meninggalkannya menunjuk nama/nomor yang
    sudah hilang. Satu pernyataan UNION yang sama dengan
    bentuk subquery-nya supaya kedua bentuk tidak menyimpang."""
    return set(await db.scalars(olt_preset_owner_ids_stmt(olt_id)))


async def olt_preset_owner_ids_many(db, olt_ids) -> dict[int, set[int]]:
    """olt_preset_owner_ids untuk banyak OLT dalam satu statement.

    Bentuk per-OLT menembak satu UNION per OLT; pemanggil yang
    menilai banyak OLT sekaligus (ganti nama speed profile
    bernama sama di banyak OLT) membayar query linier terhadap
    jumlah OLT di dalam transaksi tulis berkunci. Tiga cabang
    yang sama dengan olt_preset_owner_ids_stmt, digroup per
    olt_id: pemilik OLT, penerima akses bersama, dan
    Superadmin (sekali per OLT berbaris nyata; OLT tanpa baris
    tidak punya pemilik preset)."""
    ids = sorted({int(olt_id) for olt_id in olt_ids})
    owners: dict[int, set[int]] = {olt_id: set() for olt_id in ids}
    if not ids:
        return owners
    stmt = union_all(
        select(Olt.id, Olt.owner_id).where(Olt.id.in_(ids)),
        select(OltAccess.olt_id, OltAccess.user_id).where(
            OltAccess.olt_id.in_(ids)),
        select(Olt.id, User.id)
        .join(User, User.role == SUPERADMIN)
        .where(Olt.id.in_(ids)),
    )
    for olt_id, user_id in await db.execute(stmt):
        owners[int(olt_id)].add(int(user_id))
    return owners


async def require_olt_filter(db, olt_id: int, scope: Scope) -> None:
    """Filter `olt_id` eksplisit wajib menunjuk OLT nyata dalam scope.

    Daftar ber-scope yang menyaring `olt_id = X` menjawab kosong untuk
    X yang tidak ada atau milik tenant lain, sehingga salah ketik dan
    id basi terbaca "tidak ada data" (kelas A1 yang sudah ditutup di
    daftar VLAN/speed profile/master network/grafik). Satu definisi
    untuk daftar job, log, ONU, dan pending: di luar cakupan = 404
    (AGENTS.md), sama seperti endpoint OLT satuan.

    OLT ter-soft-delete tetap lolos: daftar tanpa filter memang masih
    menampilkan history job/log OLT itu (scope tidak menyaring
    deleted_at), jadi filter eksplisit ke OLT yang sama tidak boleh
    menjawab 404 atas data yang baru saja terlihat tanpa filter.

    Id dibaca ketat lewat payload_id (putaran 115): bool/float/teks
    bebas/raksasa dari pemanggil non-router dijawab 422, bukan
    menyamar OLT 1 atau meledak galat tipe di parameter bigint."""
    olt_id = payload_id(olt_id, "olt_id")
    stmt = scoped(select(Olt.id).where(Olt.id == olt_id), Olt.id, scope)
    if await db.scalar(stmt) is None:
        raise NotFoundError("OLT not found")


async def require_olt_filters(db, olt_ids, scope: Scope) -> None:
    """Varian multi-nilai require_olt_filter (filter Configured).

    Satu query untuk semua id; id pertama yang hilang (urut menaik,
    deterministik) disebut di pesan 404. Setiap id dibaca ketat
    lewat payload_id: int() polos menerima True sebagai OLT 1 dan
    memotong 1.9 menjadi 1, atau meledak ValueError 500 pada teks
    bebas (putaran 115)."""
    ids = sorted({payload_id(i, "olt_id") for i in olt_ids or []})
    if not ids:
        return
    stmt = scoped(select(Olt.id).where(Olt.id.in_(ids)), Olt.id, scope)
    found = set(await db.scalars(stmt))
    missing = [i for i in ids if i not in found]
    if missing:
        raise NotFoundError(f"OLT {missing[0]} not found")
