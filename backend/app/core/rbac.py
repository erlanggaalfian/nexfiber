"""Roles & OLT scope (PRD 3.7). Superadmin = all OLTs, Admin = OLTs it owns, User = OLTs of
its Admin. Out-of-scope reads answer 404 so other Admins' data never leaks.

Kepemilikan OLT dibagi: selain `olts.owner_id` (pemilik utama), baris `olt_access`
memberi Admin/Superadmin lain akses penuh ke OLT yang sama. Scope satu-satunya tempat
aturan itu ditulis — semua query ONU/OLT/log/job memakai `scope_olt_ids` (DRY).
"""

from sqlalchemy import Select, or_, select, union

from app.core.exceptions import ForbiddenError, NotFoundError
from app.core.payload_int import payload_id
from app.models.olt import Olt, OltAccess
from app.models.user import User

SUPERADMIN, ADMIN, USER = "superadmin", "admin", "user"
MANAGERS = {SUPERADMIN, ADMIN}  # manage OLTs, delete ONU, restore factory

# None = no restriction; otherwise a subquery of allowed olts.id for `col.in_(scope)`.
Scope = Select | None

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
