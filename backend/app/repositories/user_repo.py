"""Pure queries for users (PRD repository convention: no business rules).

Visibility (PRD 3.7 table "User Management"): Superadmin = every user, Admin = only the
Users whose admin_id is itself, plus its own row for single-target reads/writes
(putaran 262; self guards live in user_service). User has no access at all
(blocked by the role gate).
"""

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.core.rbac import SUPERADMIN
from app.models.olt import Olt
from app.models.user import User

Parent = aliased(User)

Row = tuple[User, str | None, int]


def _visible(stmt, viewer: User, *, include_self: bool = False):
    stmt = stmt.where(User.deleted_at.is_(None))
    if viewer.role == SUPERADMIN:
        return stmt
    if include_self:
        # Target satuan (putaran 262): Admin boleh membaca dan
        # mengubah profilnya sendiri; penjaga akun sendiri di
        # user_service (password sendiri, nonaktif/hapus diri,
        # ganti peran/induk khusus Superadmin, reset diri)
        # sudah menutup semua jalur berbahaya. Daftar tetap
        # hanya anak Admin itu (tabel PRD 3.7).
        return stmt.where(or_(User.admin_id == viewer.id,
                              User.id == viewer.id))
    return stmt.where(User.admin_id == viewer.id)


def _rows():
    # Hitungan OLT per pemilik sebagai tabel turunan GROUP BY
    # owner_id (putaran 87 E, pola _zone_rows putaran 84): bentuk
    # lama subquery skalar berkorelasi count(Olt.id) dieksekusi
    # ulang per baris user pada tiap muat daftar user dan membaca
    # id dari heap per OLT. Turunan mengagregat olts sekali lewat
    # indeks owner_id lalu probe per user; user tanpa OLT aktif
    # tetap muncul dengan 0 lewat coalesce. count() bukan
    # count(id): hasil sama (PK non-null) dan index-only lebih
    # mudah. get_visible satu user ikut mengagregat turunan atas
    # indeks owner yang sama; tabel olts kecil sehingga biayanya
    # setara probe satu pemilik, dan satu definisi baris user
    # tetap terjaga (DRY).
    olt_counts = (
        select(Olt.owner_id.label("owner_id"), func.count().label("n"))
        .where(Olt.deleted_at.is_(None))
        .group_by(Olt.owner_id)
        .subquery()
    )
    return (
        select(User, Parent.username, func.coalesce(olt_counts.c.n, 0))
        .outerjoin(Parent, Parent.id == User.admin_id)
        .outerjoin(olt_counts, olt_counts.c.owner_id == User.id)
    )


async def list_visible(db: AsyncSession, viewer: User, role: str | None) -> list[Row]:
    stmt = _visible(_rows(), viewer).order_by(User.username, User.id)
    if role:
        stmt = stmt.where(User.role == role)
    return [(u, parent, n) for u, parent, n in await db.execute(stmt)]


async def get_visible(db: AsyncSession, user_id: int, viewer: User) -> Row | None:
    stmt = _visible(_rows().where(User.id == user_id), viewer,
                    include_self=True)
    return (await db.execute(stmt)).first()


async def lock_user(db: AsyncSession, user_id: int) -> User | None:
    """Kunci baris user FOR UPDATE dan segarkan atributnya dari DB.

    Dipakai jalur tulis yang keputusannya bergantung keadaan baris itu
    (nonaktif/demote/hapus user, induk user baru, penerima OLT): tanpa
    kunci, cek membaca angka basi dan dua permintaan bersamaan bisa
    sama-sama lolos cek lalu commit meninggalkan keadaan yang justru
    dilarang cek itu. populate_existing memastikan objek identitas yang
    sudah terlanjur dimuat ikut segar sesudah kunci dipegang."""
    stmt = select(User).where(User.id == user_id).with_for_update()
    return (await db.execute(
        stmt.execution_options(populate_existing=True))).scalar_one_or_none()


async def lock_users(db: AsyncSession,
                     user_ids: list[int]) -> dict[int, User]:
    """Kunci banyak baris user FOR UPDATE dalam satu statement.

    Pasangan batch lock_user untuk validasi daftar penerima akses
    bersama (putaran 102 E): bentuk lama mengunci satu per satu
    dalam loop, sampai 200 round trip per pengaturan akses.
    ORDER BY id membuat kunci diambil dalam urutan global yang
    sama seperti loop lama (urutan id menaik), jadi dua
    pengaturan bersamaan tetap tidak deadlock; populate_existing
    sama seperti lock_user. Id yang tidak ada tidak muncul di
    hasil: pemanggil menilai ketiadaannya persis seperti
    lock_user yang menjawab None.
    """
    if not user_ids:
        return {}
    stmt = (select(User).where(User.id.in_(user_ids))
            .order_by(User.id).with_for_update())
    rows = (await db.execute(
        stmt.execution_options(populate_existing=True))).scalars().all()
    return {user.id: user for user in rows}


async def count_owned_olts(db: AsyncSession, owner_id: int) -> int:
    return await db.scalar(
        select(func.count(Olt.id)).where(Olt.owner_id == owner_id, Olt.deleted_at.is_(None))
    )


async def count_children(db: AsyncSession, admin_id: int) -> int:
    """Live Users under an Admin; a parent is not removed while they exist."""
    return await db.scalar(
        select(func.count(User.id)).where(User.admin_id == admin_id, User.deleted_at.is_(None))
    )


async def count_active_superadmins(db: AsyncSession) -> int:
    return await db.scalar(
        select(func.count(User.id)).where(
            User.role == SUPERADMIN, User.is_active.is_(True), User.deleted_at.is_(None)
        )
    )
