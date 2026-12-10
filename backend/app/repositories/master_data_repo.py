"""Pure queries for zones / onu_types / splitters (PRD repository convention: no business rules).

Owner scope: zones belong to an Admin (`zones.owner_id`), splitters inherit it through their
zone. `rbac.owner_of` is the single source of truth for which owner a user may see.
"""

from sqlalchemy import Select, and_, func, literal, or_, select, union_all, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.like import like_contains
from app.core.rbac import Scope, scoped
from app.models.onu import Onu
from app.models.onu_preset import OnuPreset
from app.models.onu_type import OnuType
from app.models.splitter import Splitter
from app.models.zone import Zone


def _onu_count_join(col):
    """Kondisi ON LEFT JOIN hitungan ONU per master: predikat
    deleted_at di ON supaya master tanpa ONU aktif tetap muncul
    dengan hitungan 0 (count kolom FK atas baris NULL outer join
    bernilai 0, baris cocok FK-nya non-null). Daftar
    tipe/splitter/preset memakai satu LEFT JOIN + GROUP BY,
    bukan subquery skalar berkorelasi per baris master (pola sama
    dengan olt_repo.list_rows). Hitungannya count(kolom FK), bukan
    count(Onu.id): indeks parsial per FK (ix_onus_type_active,
    uq_onu_splitter_port) tidak memuat id,
    jadi count(id) memaksa kunjungan heap per ONU pada tiap muat
    daftar master, sedangkan count(FK) dijawab index-only dari
    indeks yang sama (putaran 84 E). Pengecualian preset:
    ix_onus_preset_active dibuang putaran 213 E (produksi tanpa
    preset dan tanpa ONU ber-preset_id, terverifikasi ulang
    putaran 256: 0/0), jadi count(preset_id) dijawab scan
    himpunan aktif pada aksi preset yang langka; count(FK)
    tetap bentuk yang benar bila indeks itu kelak dipasang lagi
    saat preset benar-benar dipakai."""
    return col & Onu.deleted_at.is_(None)


def owned(stmt: Select, owner_id: int | None) -> Select:
    """owner_id None = Superadmin, no restriction (same contract as rbac.scoped)."""
    return stmt if owner_id is None else stmt.where(Zone.owner_id == owner_id)


def owned_splitter(stmt: Select, owner_id: int | None,
                   scope: Select | None) -> Select:
    """Visibilitas splitter: pemilik zone, atau splitter tanpa
    zone yang terikat OLT dalam scope pemanggil (putaran 214).

    Splitter auto-provision dari description ber-token odb_
    tanpa zone_ lahir ber-zone NULL dan ber-olt_id OLT-nya, lalu
    tertaut ke ONU oleh sync; filter zone-saja membuatnya yatim
    bagi pemilik OLT itu (404 di require_splitter, hilang dari
    daftar dan dropdown) padahal aplikasi sendiri yang membuat
    dan menautkannya. Scope adalah subquery rbac.scope_olt_ids
    pemanggil (pemilik OLT atau akses bersama), jadi splitter
    tanpa zone hanya terlihat tenant yang memang berhak atas
    OLT-nya. owner_id None = Superadmin tanpa batasan.
    """
    if owner_id is None:
        return stmt
    visible = Zone.owner_id == owner_id
    if scope is not None:
        visible = or_(visible, and_(
            Splitter.zone_id.is_(None), Splitter.olt_id.in_(scope)))
    return stmt.where(visible)


# --- zones -------------------------------------------------------------------

def _zone_rows(zone_id: int | None = None) -> Select:
    # Dua hitungan (splitter + ONU) sebagai tabel turunan GROUP BY
    # zone_id yang di-LEFT JOIN sekali, bukan dua subquery skalar
    # berkorelasi per baris zone: bentuk lama mengeksekusi dua
    # probe indeks per zone pada tiap muat daftar Zone dan dropdown
    # zone (zone dibuat otomatis dari description perangkat,
    # jumlahnya tumbuh bersama armada), sedangkan bentuk ini
    # mengagregat tiap tabel sekali (index-only lewat
    # ix_splitters_zone dan ix_onus_zone_active) lalu probe PK per
    # zone. Menggabungkan kedua hitungan ke satu GROUP BY join
    # akan mengalikannya lewat cross product, jadi dua turunan
    # terpisah. count() bukan count(id): hasil sama (PK non-null)
    # dan index-only lebih mudah. Zone tanpa splitter/ONU aktif
    # tetap muncul dengan 0 lewat coalesce, sama seperti subquery
    # lama; grup zone_id NULL tidak pernah cocok join-nya.
    # zone_id tunggal (get_zone_row, baca-balik sesudah
    # update/delete zone): saringan yang sama didorong masuk ke
    # kedua turunan supaya agregasi hanya menyentuh baris zone
    # itu lewat indeks zone_id, bukan mengagregat seluruh tabel
    # splitter/ONU untuk menjawab satu baris (putaran 105 E1).
    # Hasilnya identik: grup zone lain tidak pernah cocok join
    # Zone.id = zone_id.
    splitter_counts_stmt = select(
        Splitter.zone_id.label("zone_id"), func.count().label("n"))
    onu_counts_stmt = select(
        Onu.zone_id.label("zone_id"), func.count().label("n")).where(
            Onu.deleted_at.is_(None))
    if zone_id is not None:
        splitter_counts_stmt = splitter_counts_stmt.where(
            Splitter.zone_id == zone_id)
        onu_counts_stmt = onu_counts_stmt.where(Onu.zone_id == zone_id)
    splitter_counts = splitter_counts_stmt.group_by(
        Splitter.zone_id).subquery()
    onu_counts = onu_counts_stmt.group_by(Onu.zone_id).subquery()
    stmt = (
        select(Zone, func.coalesce(splitter_counts.c.n, 0),
               func.coalesce(onu_counts.c.n, 0))
        .outerjoin(splitter_counts,
                   splitter_counts.c.zone_id == Zone.id)
        .outerjoin(onu_counts, onu_counts.c.zone_id == Zone.id)
    )
    if zone_id is not None:
        stmt = stmt.where(Zone.id == zone_id)
    return stmt


async def list_zones(db: AsyncSession, owner_id: int | None, q: str | None) -> list[tuple]:
    stmt = owned(_zone_rows(), owner_id).order_by(Zone.name, Zone.id)
    if q:
        stmt = stmt.where(Zone.name.ilike(like_contains(q), escape="\\"))
    return list(await db.execute(stmt))


async def get_zone_row(db: AsyncSession, zone_id: int, owner_id: int | None) -> tuple | None:
    stmt = owned(_zone_rows(zone_id), owner_id)
    return (await db.execute(stmt)).first()


async def zone_name_taken(db: AsyncSession, owner_id: int, name: str, skip_id: int | None) -> bool:
    # Pencocokan ternormalisasi seperti get_or_create_zone: "_" dianggap spasi dan
    # spasi dirapatkan, supaya "Jakarta ", "Kecamatan_Selogiri", dan
    # "Kecamatan Selogiri" tidak lolos sebagai nama berbeda.
    key = " ".join(name.replace("_", " ").split()).lower()
    stmt = select(Zone.id).where(
        Zone.owner_id == owner_id,
        # btrim menyamakan baris lama ber-spasi-ekor hasil potongan
        # get_or_create_zone lama, sama seperti _find di sana: tanpa
        # ini nama manual yang sama persis lolos sebagai zone kedua.
        func.btrim(func.lower(
            func.regexp_replace(Zone.name, r"[_\s]+", " ", "g"))) == key)
    if skip_id:
        stmt = stmt.where(Zone.id != skip_id)
    return await db.scalar(stmt) is not None


# --- onu types ---------------------------------------------------------------

def _onu_type_rows(scope: Scope = None) -> Select:
    # Hitungan tipe katalog global wajib ter-scope pemanggil
    # (putaran 211): katalognya tampil ke semua peran, dan
    # hitungan fleet-wide membocorkan volume armada tenant lain
    # ke pengguna ter-scope (prinsip yang sama dengan penahan
    # ukuran tabel global di graph_data_service.stats). Scope
    # None = Superadmin, total armada memang haknya.
    join = _onu_count_join(Onu.onu_type_id == OnuType.id)
    if scope is not None:
        join = join & Onu.olt_id.in_(scope)
    return (
        select(OnuType, func.count(Onu.onu_type_id))
        .outerjoin(Onu, join)
        .group_by(OnuType.id)
    )


async def list_onu_types(db: AsyncSession, q: str | None, active_only: bool,
                         scope: Scope = None) -> list[tuple]:
    stmt = _onu_type_rows(scope).order_by(OnuType.pon_type, OnuType.name, OnuType.id)
    if q:
        stmt = stmt.where(OnuType.name.ilike(like_contains(q), escape="\\"))
    if active_only:
        stmt = stmt.where(OnuType.is_active.is_(True))
    return list(await db.execute(stmt))


async def get_onu_type_row(db: AsyncSession, type_id: int,
                           scope: Scope = None) -> tuple | None:
    return (await db.execute(
        _onu_type_rows(scope).where(OnuType.id == type_id))).first()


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
        select(Splitter, Zone.name, Parent.c.name, func.count(Onu.splitter_id))
        .outerjoin(Zone, Zone.id == Splitter.zone_id)
        .outerjoin(Parent, Parent.c.id == Splitter.parent_id)
        .outerjoin(Onu, _onu_count_join(Onu.splitter_id == Splitter.id))
        # Zone.name/Parent.name sah dipilih karena grupnya memuat PK
        # tabel masing-masing (ketergantungan fungsional PK).
        .group_by(Splitter.id, Zone.id, Parent.c.id)
    )


def _splitter_filters(stmt: Select, q: str | None,
                      zone_id: int | None) -> Select:
    """Saringan q/zone daftar splitter: satu definisi untuk query
    baris dan query hitungan paginasi supaya total tidak pernah
    menilai himpunan yang berbeda dari barisnya (B256-1)."""
    if q:
        stmt = stmt.where(Splitter.name.ilike(like_contains(q), escape="\\"))
    if zone_id is not None:
        stmt = stmt.where(Splitter.zone_id == zone_id)
    return stmt


async def list_splitters(db: AsyncSession, owner_id: int | None, q: str | None,
                         zone_id: int | None,
                         scope: Scope = None, *, limit: int | None = None,
                         offset: int = 0) -> list[tuple]:
    if limit is None and not offset:
        # Tanpa paginasi (dropdown): seluruh daftar memang
        # diminta, agregasi hitungan atas semuanya tidak
        # terhindarkan.
        stmt = _splitter_filters(
            owned_splitter(_splitter_rows(), owner_id, scope), q, zone_id) \
            .order_by(Splitter.name, Splitter.id)
        return list(await db.execute(stmt))
    # Halaman dulu, agregasi sesudahnya (putaran 258 E):
    # bentuk B256-1 menaruh LIMIT sesudah GROUP BY hitungan ONU,
    # jadi Postgres mengagregat seluruh splitter ter-scope
    # (join ONU searmada) baru memotong halaman; halaman 50 dari
    # 520 splitter produksi membayar agregasi 520 grup. Kini id
    # halaman dipotong lebih dulu dari query terfilter terurut
    # yang sama dengan count_splitters, lalu _splitter_rows
    # hanya mengagregat splitter halaman itu (join ONU per
    # splitter lewat indeks splitter_id). Baris, urutan, dan
    # hitungan identik: saringan dan urutan satu definisi
    # (_splitter_filters + name/id) di kedua bentuk.
    page = _splitter_filters(
        owned_splitter(
            select(Splitter.id).outerjoin(Zone, Zone.id == Splitter.zone_id),
            owner_id, scope),
        q, zone_id).order_by(Splitter.name, Splitter.id)
    if limit is not None:
        page = page.limit(limit).offset(offset)
    elif offset:
        page = page.offset(offset)
    page = page.subquery()
    stmt = (_splitter_rows()
            .join(page, page.c.id == Splitter.id)
            .order_by(Splitter.name, Splitter.id))
    return list(await db.execute(stmt))


async def count_splitters(db: AsyncSession, owner_id: int | None,
                          q: str | None, zone_id: int | None,
                          scope: Scope = None) -> int:
    """Total splitter ter-scope untuk X-Total-Count paginasi.

    Join Zone adalah outer join PK (satu baris per splitter),
    jadi hitungan subquery id sama dengan jumlah baris daftar
    tanpa membayar join hitungan ONU per baris.
    """
    ids = _splitter_filters(
        owned_splitter(
            select(Splitter.id).outerjoin(Zone, Zone.id == Splitter.zone_id),
            owner_id, scope),
        q, zone_id)
    stmt = select(func.count()).select_from(ids.subquery())
    return int(await db.scalar(stmt) or 0)


async def get_splitter_row(db: AsyncSession, splitter_id: int,
                           owner_id: int | None,
                           scope: Scope = None) -> tuple | None:
    stmt = owned_splitter(
        _splitter_rows().where(Splitter.id == splitter_id), owner_id, scope)
    return (await db.execute(stmt)).first()


async def splitter_onus(db: AsyncSession, splitter_id: int,
                        scope: Scope) -> list:
    # Hanya kolom SplitterOnu: entitas penuh ikut menarik bytes
    # kredensial terenkripsi dan JSONB per ONU pada tiap muat detail
    # splitter. Baris hasil mendukung akses atribut per nama kolom.
    # Scope OLT pemanggil (rbac.scope_olt_ids: pemilik ATAU akses
    # bersama) ikut menyaring, definisi scope tunggal yang sama
    # dengan semua query ONU lain: tautan ONU lintas tenant (sisa
    # keadaan lama) tidak boleh membocorkan serial/nama pelanggan
    # tenant lain di detail splitter, tetapi ONU pada OLT yang
    # dibagikan ke pemilik zone adalah ONU yang sah terlihat
    # pemanggil di daftar/detail ONU dan harus tampil di sini juga.
    # Bentuk lama menyaring Olt.owner_id saja sehingga ONU sah itu
    # hilang dari detail ("Belum ada ONU") padahal onu_count fisik
    # menghitungnya. scope None = Superadmin, tanpa batas.
    # onu_count di _splitter_rows sengaja tetap hitungan fisik
    # global: ia menggerakkan bar kapasitas dan penonaktifan tombol
    # hapus di frontend, yang harus mencerminkan semua ONU terpasang.
    stmt = scoped(
        select(Onu.id, Onu.serial_number, Onu.name, Onu.customer_name,
               Onu.splitter_port)
        .where(Onu.splitter_id == splitter_id, Onu.deleted_at.is_(None))
        .order_by(Onu.splitter_port, Onu.serial_number),
        Onu.olt_id, scope)
    return list(await db.execute(stmt))


async def count_children(db: AsyncSession, splitter_id: int) -> int:
    return await count_rows(db, Splitter, Splitter.parent_id == splitter_id)


async def count_rows(db: AsyncSession, model, where) -> int:
    return await db.scalar(select(func.count()).select_from(model).where(where))


async def count_onus(db: AsyncSession, col) -> int:
    return await db.scalar(select(func.count()).where(col, Onu.deleted_at.is_(None)))


async def usage_hits(db: AsyncSession,
                     probes: list[tuple[str, Select]]) -> set[str]:
    """Label probe pemakaian yang terisi, dalam satu UNION ALL.

    Gerbang hapus master (zone/tipe/splitter) sebelumnya membayar
    satu round trip per jenis rujukan (sampai tiga scalar
    berurutan) hanya untuk tahu rujukan mana yang menghalangi,
    padahal tiap probe adalah hitungan indeks atas segelintir
    baris. Bentuk ini pola yang sama dengan _ensure_unused VLAN
    (putaran 96 E3): semua probe hitungan digabung satu statement
    berlabel, pemanggil menilai labelnya dalam urutan prioritas
    pesannya sendiri. Semantik hitungan tidak berubah: tiap
    cabang adalah statement count yang sama persis dengan probe
    count_rows/count_onus lama, termasuk saringan ONU aktif pada
    probe ONU.
    """
    branches = [
        select(literal(label).label("label"),
               stmt.scalar_subquery().label("n"))
        for label, stmt in probes
    ]
    return {str(label) for label, n in await db.execute(
        union_all(*branches)) if n}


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
    stmt = (select(OnuPreset, func.count(Onu.preset_id))
            .outerjoin(Onu, _onu_count_join(Onu.preset_id == OnuPreset.id))
            .group_by(OnuPreset.id)
            .order_by(OnuPreset.name, OnuPreset.id))
    if owner_id is not None:
        stmt = stmt.where(OnuPreset.owner_id == owner_id)
    return list(await db.execute(stmt))


async def preset_name_taken(db: AsyncSession, owner_id: int, name: str) -> bool:
    stmt = select(OnuPreset.id).where(OnuPreset.owner_id == owner_id,
                                      func.lower(OnuPreset.name) == name.lower())
    return await db.scalar(stmt) is not None
