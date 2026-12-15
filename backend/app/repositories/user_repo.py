"""Pure queries for users (PRD repository convention: no business rules).

Visibility (PRD 3.7 table "User Management"): Superadmin = every user, Admin = only the
Users whose admin_id is itself, plus its own row for single-target reads/writes
(putaran 262; self guards live in user_service). User has no access at all
(blocked by the role gate).
"""

from sqlalchemy import and_, func, or_, select, true
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased, load_only

from app.core.like import like_contains
from app.core.rbac import SUPERADMIN, Scope
from app.models.olt import Olt, OltAccess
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


def _rows(page=None, total_cte=None):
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
    if total_cte is not None:
        # Halaman + total satu statement (putaran 321 E321-2,
        # pola master_data): User di-join sesudah total/page
        # supaya urutan join sah; baris total-only ber-User
        # None disaring pemanggil.
        return (
            select(User, Parent.username,
                   func.coalesce(olt_counts.c.n, 0), total_cte.c.n)
            .select_from(total_cte)
            .outerjoin(page, true())
            .outerjoin(User, User.id == page.c.id)
            .options(load_only(
                User.username, User.full_name, User.role,
                User.admin_id, User.is_active,
                User.must_change_password, User.last_login_at,
                User.created_at, User.deleted_at))
            .outerjoin(Parent, Parent.id == User.admin_id)
            .outerjoin(olt_counts, olt_counts.c.owner_id == User.id)
        )
    return (
        select(User, Parent.username, func.coalesce(olt_counts.c.n, 0))
        # Hanya kolom yang dibaca UserOut + cek jalur tulis
        # sebelum kunci baris (role/admin_id/is_active):
        # entitas penuh ikut menarik password_hash dan email
        # tiap baris pada tiap muat daftar user, padahal
        # keduanya tidak pernah dirender (putaran 276 E).
        # Jalur tulis mengunci barisnya lewat lock_user
        # (populate_existing) sebelum menulis, jadi atribut
        # di luar daftar ini tetap segar saat dibutuhkan.
        .options(load_only(
            User.username, User.full_name, User.role,
            User.admin_id, User.is_active,
            User.must_change_password, User.last_login_at,
            User.created_at, User.deleted_at))
        .outerjoin(Parent, Parent.id == User.admin_id)
        .outerjoin(olt_counts, olt_counts.c.owner_id == User.id)
    )


def _search_filter(q: str | None):
    """Pencarian q daftar user (putaran 302 A302-1): username
    ATAU full_name, cermin pencarian frontend UserManagement.
    Satu definisi untuk baris dan total."""
    if not q:
        return None
    pattern = like_contains(q)
    return or_(User.username.ilike(pattern, escape="\\"),
               User.full_name.ilike(pattern, escape="\\"))


async def list_visible_with_total(db: AsyncSession, viewer: User,
                                  role: str | None, q: str | None = None,
                                  *, limit: int,
                                  offset: int) -> tuple[list[Row], int]:
    """Halaman user terlihat + total satu statement (putaran
    321 E321-2, sisa B319-1): saringan visibilitas/role/q
    satu definisi."""
    ids = _visible(select(User.id), viewer)
    if role:
        ids = ids.where(User.role == role)
    search = _search_filter(q)
    if search is not None:
        ids = ids.where(search)
    ids = ids.order_by(User.username, User.id)
    page = ids.limit(limit).offset(offset).cte("page")
    total_cte = (select(func.count().label("n"))
                 .select_from(ids.subquery()).cte("total"))
    stmt = _rows(page=page, total_cte=total_cte).order_by(
        User.username, User.id)
    rows = list(await db.execute(stmt))
    if not rows:
        return [], 0
    total = int(rows[0][-1] or 0)
    return [(u, parent, n) for u, parent, n, _t in rows
            if u is not None], total


async def get_visible(db: AsyncSession, user_id: int, viewer: User) -> Row | None:
    stmt = _visible(_rows().where(User.id == user_id), viewer,
                    include_self=True)
    return (await db.execute(stmt)).first()


async def visible_access_olt_ids(db: AsyncSession, user_id: int,
                                 viewer: User,
                                 scope: Scope) -> list[int] | None:
    """Id OLT akses tambahan pengguna terlihat, satu statement
    (putaran 534 E).

    GET olt-access sebelumnya membayar get_visible penuh
    (entitas User + induk + turunan GROUP BY hitungan OLT)
    yang hasilnya dibuang hanya sebagai gerbang, lalu
    olt_repo.access_olt_ids sebagai statement kedua dari
    snapshot lain. Di sini gerbang visibilitas yang sama
    (_visible include_self) membawa daftar aksesnya lewat
    outer join: tanpa baris = pengguna hilang/di luar
    visibilitas (None, pemanggil menjawab 404), baris ber-id
    OLT NULL = pengguna ada tanpa akses sah. Saringan OLT
    sama dengan access_olt_ids: ter-soft-delete dan di luar
    scope aktor tidak tampil, urutan id menaik sama."""
    olt_join = and_(Olt.id == OltAccess.olt_id,
                    Olt.deleted_at.is_(None))
    if scope is not None:
        olt_join = and_(olt_join, Olt.id.in_(scope))
    stmt = _visible(
        select(User.id, Olt.id)
        .outerjoin(OltAccess, OltAccess.user_id == User.id)
        .outerjoin(Olt, olt_join)
        .where(User.id == user_id),
        viewer, include_self=True).order_by(Olt.id)
    rows = list(await db.execute(stmt))
    if not rows:
        return None
    return [int(olt_id) for _uid, olt_id in rows if olt_id is not None]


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
