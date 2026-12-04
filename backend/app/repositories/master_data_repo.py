"""Pure queries for zones / onu_types / splitters (PRD repository convention: no business rules).

Owner scope: zones belong to an Admin (`zones.owner_id`), splitters inherit it through their
zone. `rbac.owner_of` is the single source of truth for which owner a user may see.
"""

from sqlalchemy import Select, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.like import like_contains
from app.models.onu import Onu
from app.models.onu_preset import OnuPreset
from app.models.onu_type import OnuType
from app.models.splitter import Splitter
from app.models.zone import Zone


def _onu_count(col) -> Select:
    # count() bukan count(id): PK non-null, hasil sama, index-only
    # lebih mudah. Dipakai daftar zone (dua hitungan sekaligus:
    # splitter + ONU; menggabungkannya ke satu GROUP BY akan
    # mengalikan kedua hitungan lewat cross product join).
    return (
        select(func.count())
        .where(col, Onu.deleted_at.is_(None))
        .scalar_subquery()
    )


def _onu_count_join(col):
    """Kondisi ON LEFT JOIN hitungan ONU per master: predikat
    deleted_at di ON supaya master tanpa ONU aktif tetap muncul
    dengan hitungan 0 (count(Onu.id) atas baris NULL outer join).
    Daftar tipe/splitter/preset memakai satu LEFT JOIN + GROUP BY,
    bukan subquery skalar berkorelasi per baris master (pola sama
    dengan olt_repo.list_rows)."""
    return col & Onu.deleted_at.is_(None)


def owned(stmt: Select, owner_id: int | None) -> Select:
    """owner_id None = Superadmin, no restriction (same contract as rbac.scoped)."""
    return stmt if owner_id is None else stmt.where(Zone.owner_id == owner_id)


# --- zones -------------------------------------------------------------------

def _zone_rows() -> Select:
    splitters = (
        select(func.count(Splitter.id)).where(Splitter.zone_id == Zone.id).scalar_subquery()
    )
    return select(Zone, splitters, _onu_count(Onu.zone_id == Zone.id))


async def list_zones(db: AsyncSession, owner_id: int | None, q: str | None) -> list[tuple]:
    stmt = owned(_zone_rows(), owner_id).order_by(Zone.name)
    if q:
        stmt = stmt.where(Zone.name.ilike(like_contains(q), escape="\\"))
    return list(await db.execute(stmt))


async def get_zone_row(db: AsyncSession, zone_id: int, owner_id: int | None) -> tuple | None:
    stmt = owned(_zone_rows().where(Zone.id == zone_id), owner_id)
    return (await db.execute(stmt)).first()


async def zone_name_taken(db: AsyncSession, owner_id: int, name: str, skip_id: int | None) -> bool:
    # Pencocokan ternormalisasi seperti get_or_create_zone: "_" dianggap spasi dan
    # spasi dirapatkan, supaya "Jakarta ", "Kecamatan_Selogiri", dan
    # "Kecamatan Selogiri" tidak lolos sebagai nama berbeda.
    key = " ".join(name.replace("_", " ").split()).lower()
    stmt = select(Zone.id).where(
        Zone.owner_id == owner_id,
        func.lower(func.regexp_replace(Zone.name, r"[_\s]+", " ", "g")) == key)
    if skip_id:
        stmt = stmt.where(Zone.id != skip_id)
    return await db.scalar(stmt) is not None


# --- onu types ---------------------------------------------------------------

def _onu_type_rows() -> Select:
    return (
        select(OnuType, func.count(Onu.id))
        .outerjoin(Onu, _onu_count_join(Onu.onu_type_id == OnuType.id))
        .group_by(OnuType.id)
    )


async def list_onu_types(db: AsyncSession, q: str | None, active_only: bool) -> list[tuple]:
    stmt = _onu_type_rows().order_by(OnuType.pon_type, OnuType.name)
    if q:
        stmt = stmt.where(OnuType.name.ilike(like_contains(q), escape="\\"))
    if active_only:
        stmt = stmt.where(OnuType.is_active.is_(True))
    return list(await db.execute(stmt))


async def get_onu_type_row(db: AsyncSession, type_id: int) -> tuple | None:
    return (await db.execute(_onu_type_rows().where(OnuType.id == type_id))).first()


async def onu_type_name_taken(db: AsyncSession, name: str, skip_id: int | None) -> bool:
    stmt = select(OnuType.id).where(func.lower(OnuType.name) == name.lower())
    if skip_id:
        stmt = stmt.where(OnuType.id != skip_id)
    return await db.scalar(stmt) is not None


# --- splitters ---------------------------------------------------------------

Parent = Splitter.__table__.alias("parent")


def _splitter_rows() -> Select:
    # OUTER join ke Zone: splitter tanpa zone (mis. dari auto-provision) dulu hilang
    # dari list/detail untuk semua role karena inner join. Untuk Admin, filter
    # `owned()` tetap menyembunyikan splitter tanpa zone (kepemilikannya tidak
    # bisa diwariskan dari zone), tapi Superadmin sekarang bisa melihat dan
    # memperbaikinya.
    return (
        select(Splitter, Zone.name, Parent.c.name, func.count(Onu.id))
        .outerjoin(Zone, Zone.id == Splitter.zone_id)
        .outerjoin(Parent, Parent.c.id == Splitter.parent_id)
        .outerjoin(Onu, _onu_count_join(Onu.splitter_id == Splitter.id))
        # Zone.name/Parent.name sah dipilih karena grupnya memuat PK
        # tabel masing-masing (ketergantungan fungsional PK).
        .group_by(Splitter.id, Zone.id, Parent.c.id)
    )


async def list_splitters(db: AsyncSession, owner_id: int | None, q: str | None,
                         zone_id: int | None) -> list[tuple]:
    stmt = owned(_splitter_rows(), owner_id).order_by(Splitter.name)
    if q:
        stmt = stmt.where(Splitter.name.ilike(like_contains(q), escape="\\"))
    if zone_id:
        stmt = stmt.where(Splitter.zone_id == zone_id)
    return list(await db.execute(stmt))


async def get_splitter_row(db: AsyncSession, splitter_id: int,
                           owner_id: int | None) -> tuple | None:
    stmt = owned(_splitter_rows().where(Splitter.id == splitter_id), owner_id)
    return (await db.execute(stmt)).first()


async def splitter_onus(db: AsyncSession, splitter_id: int) -> list:
    # Hanya kolom SplitterOnu: entitas penuh ikut menarik bytes
    # kredensial terenkripsi dan JSONB per ONU pada tiap muat detail
    # splitter. Baris hasil mendukung akses atribut per nama kolom.
    stmt = (
        select(Onu.id, Onu.serial_number, Onu.name, Onu.customer_name,
               Onu.splitter_port)
        .where(Onu.splitter_id == splitter_id, Onu.deleted_at.is_(None))
        .order_by(Onu.splitter_port, Onu.serial_number)
    )
    return list(await db.execute(stmt))


async def count_children(db: AsyncSession, splitter_id: int) -> int:
    return await count_rows(db, Splitter, Splitter.parent_id == splitter_id)


async def count_rows(db: AsyncSession, model, where) -> int:
    return await db.scalar(select(func.count()).select_from(model).where(where))


async def count_onus(db: AsyncSession, col) -> int:
    return await db.scalar(select(func.count()).where(col, Onu.deleted_at.is_(None)))


async def detach_deleted_onu_refs(db: AsyncSession, column, value: int,
                                  also_null: tuple = ()) -> int:
    """Kosongkan FK master pada baris ONU ter-soft-delete saja.

    count_onus hanya menghitung ONU aktif, jadi master yang hanya
    dirujuk baris terhapus lolos cek lalu menabrak FK saat delete keras.
    Baris terhapus tidak lagi memakai master itu: FK-nya dikosongkan
    dalam transaksi yang sama, jumlahnya dikembalikan untuk dicatat di
    activity log. Baris aktif tidak disentuh (cek aktif tetap 409).
    """
    values = {column.key: None}
    for extra in also_null:
        values[extra.key] = None
    res = await db.execute(
        update(Onu).where(column == value, Onu.deleted_at.is_not(None))
        .values(**values))
    return res.rowcount or 0


# --- onu presets -------------------------------------------------------------

async def list_presets(db: AsyncSession, owner_id: int | None) -> list[tuple]:
    # Hitungan ONU per preset dalam query yang sama (LEFT JOIN +
    # GROUP BY, pola daftar tipe/splitter): sebelumnya service
    # menembak satu count per preset.
    stmt = (select(OnuPreset, func.count(Onu.id))
            .outerjoin(Onu, _onu_count_join(Onu.preset_id == OnuPreset.id))
            .group_by(OnuPreset.id)
            .order_by(OnuPreset.name))
    if owner_id is not None:
        stmt = stmt.where(OnuPreset.owner_id == owner_id)
    return list(await db.execute(stmt))


async def preset_name_taken(db: AsyncSession, owner_id: int, name: str) -> bool:
    stmt = select(OnuPreset.id).where(OnuPreset.owner_id == owner_id,
                                      func.lower(OnuPreset.name) == name.lower())
    return await db.scalar(stmt) is not None
