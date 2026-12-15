"""Pure queries for zones / onu_types / splitters (PRD repository convention: no business rules).

Owner scope: zones belong to an Admin (`zones.owner_id`), splitters inherit it through their
zone. `rbac.owner_of` is the single source of truth for which owner a user may see.
"""

from sqlalchemy import (
    Select,
    and_,
    exists,
    func,
    literal,
    or_,
    select,
    true,
    union_all,
    update,
)
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.core.exceptions import NotFoundError
from app.core.like import like_contains
from app.core.rbac import Scope
from app.core.serial import ascii_lower, ascii_lower_sql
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

def _zone_rows(zone_id: int | None = None, page=None, total_cte=None,
               scope: Scope = None) -> Select:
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
    # onu_count ter-scope OLT pemanggil (putaran 408, pola
    # preset putaran 385 dan tipe ONU putaran 211): zone memang
    # owner-scoped, tetapi ONU perujuknya bisa berada di OLT
    # luar scope (akses bersama dicabut, OLT berpindah pemilik,
    # tautan warisan lintas tenant), dan hitungan global
    # membocorkan volume tenant lain. Scope None = Superadmin,
    # total global. Guard hapus zone di service tetap
    # menghitung global; splitter_count tidak di-scope karena
    # splitter perujuk zone terlihat pemilik zone lewat zone
    # itu sendiri.
    if scope is not None:
        onu_counts_stmt = onu_counts_stmt.where(Onu.olt_id.in_(scope))
    if zone_id is not None:
        splitter_counts_stmt = splitter_counts_stmt.where(
            Splitter.zone_id == zone_id)
        onu_counts_stmt = onu_counts_stmt.where(Onu.zone_id == zone_id)
    if page is not None:
        # Halaman dulu (putaran 286, pola splitter 258): kedua
        # turunan hitungan hanya mengagregat zone halaman,
        # bukan seluruh zone + armada ONU baru memotong
        # halaman. Saringan dan urutan halaman satu definisi
        # dengan count_zones di bawah.
        splitter_counts_stmt = splitter_counts_stmt.where(
            Splitter.zone_id.in_(select(page.c.id)))
        onu_counts_stmt = onu_counts_stmt.where(
            Onu.zone_id.in_(select(page.c.id)))
    splitter_counts = splitter_counts_stmt.group_by(
        Splitter.zone_id).subquery()
    onu_counts = onu_counts_stmt.group_by(Onu.zone_id).subquery()
    if total_cte is not None:
        # Halaman + total satu statement (putaran 321 E321-1,
        # pola 319 B319-1): total CTE di-LEFT JOIN supaya ekor
        # paginasi kosong tetap membawa total snapshot yang
        # sama; baris total-only ber-Zone None disaring
        # pemanggil. Zone di-join sebelum turunan hitungan
        # supaya urutan join sah.
        return (
            select(Zone, func.coalesce(splitter_counts.c.n, 0),
                   func.coalesce(onu_counts.c.n, 0), total_cte.c.n)
            .select_from(total_cte)
            .outerjoin(page, true())
            .outerjoin(Zone, Zone.id == page.c.id)
            .outerjoin(splitter_counts,
                       splitter_counts.c.zone_id == Zone.id)
            .outerjoin(onu_counts, onu_counts.c.zone_id == Zone.id)
        )
    stmt = (
        select(Zone, func.coalesce(splitter_counts.c.n, 0),
               func.coalesce(onu_counts.c.n, 0))
        .outerjoin(splitter_counts,
                   splitter_counts.c.zone_id == Zone.id)
        .outerjoin(onu_counts, onu_counts.c.zone_id == Zone.id)
    )
    if zone_id is not None:
        stmt = stmt.where(Zone.id == zone_id)
    if page is not None:
        stmt = stmt.join(page, page.c.id == Zone.id)
    return stmt


def _zone_search(q: str | None):
    """Pencarian q zone (putaran 302 A302-5): nama ATAU
    external_id, cermin pencarian frontend Splitters. Bentuk
    lama hanya nama, jadi mengadopsi q server apa adanya
    menghilangkan pencarian external_id. Satu definisi untuk
    halaman, total, dan jalur tanpa paginasi."""
    if not q:
        return None
    pattern = like_contains(q)
    return or_(Zone.name.ilike(pattern, escape="\\"),
               Zone.external_id.ilike(pattern, escape="\\"))


def _zone_page(owner_id: int | None, q: str | None):
    """Id zone terfilter terurut: satu definisi untuk halaman
    dan hitungan total supaya total tidak menilai himpunan
    berbeda dari barisnya (putaran 286)."""
    stmt = owned(select(Zone.id), owner_id)
    search = _zone_search(q)
    if search is not None:
        stmt = stmt.where(search)
    return stmt.order_by(Zone.name, Zone.id)


async def list_zones_with_total(db: AsyncSession, owner_id: int | None,
                                q: str | None, *, limit: int,
                                offset: int,
                                scope: Scope = None) -> tuple[list[tuple], int]:
    """Halaman zone + total satu statement (putaran 321
    E321-1, sisa B319-1): bentuk lama membaca halaman lalu
    count_zones pada statement terpisah, jadi zone yang
    dibuat/dihapus di antaranya membuat X-Total-Count
    menilai himpunan lain dari baris yang disajikan.
    onu_count ter-scope pemanggil (putaran 408, lihat
    _zone_rows)."""
    ids = _zone_page(owner_id, q)
    page = ids.limit(limit).offset(offset).cte("page")
    total_cte = (select(func.count().label("n"))
                 .select_from(ids.subquery()).cte("total"))
    stmt = _zone_rows(page=page, total_cte=total_cte,
                      scope=scope).order_by(Zone.name, Zone.id)
    rows = list(await db.execute(stmt))
    if not rows:
        return [], 0
    total = int(rows[0][-1] or 0)
    return [r[:3] for r in rows if r[0] is not None], total


async def get_zone_row(db: AsyncSession, zone_id: int, owner_id: int | None,
                       scope: Scope = None) -> tuple | None:
    stmt = owned(_zone_rows(zone_id, scope=scope), owner_id)
    return (await db.execute(stmt)).first()


async def zone_name_taken(db: AsyncSession, owner_id: int, name: str, skip_id: int | None) -> bool:
    # Pencocokan ternormalisasi seperti get_or_create_zone: "_" dianggap spasi dan
    # spasi dirapatkan, supaya "Jakarta ", "Kecamatan_Selogiri", dan
    # "Kecamatan Selogiri" tidak lolos sebagai nama berbeda.
    # ascii_lower, bukan lower(): lower Python/Postgres memetakan
    # K (U+212A) menjadi k, zone "Kantor" menyatu "Kantor"
    # (putaran 672, pola preset 671).
    key = ascii_lower(" ".join(name.replace("_", " ").split()))
    stmt = select(Zone.id).where(
        Zone.owner_id == owner_id,
        # btrim menyamakan baris lama ber-spasi-ekor hasil potongan
        # get_or_create_zone lama, sama seperti _find di sana: tanpa
        # ini nama manual yang sama persis lolos sebagai zone kedua.
        ascii_lower_sql(func.btrim(
            func.regexp_replace(Zone.name, r"[_\s]+", " ", "g"))) == key)
    if skip_id:
        stmt = stmt.where(Zone.id != skip_id)
    return await db.scalar(stmt) is not None


# --- onu types ---------------------------------------------------------------

def _onu_type_rows(scope: Scope = None, page=None, total_cte=None,
                   preset_owner_id: int | None = None,
                   preset_type_id: int | None = None) -> Select:
    # Hitungan tipe katalog global wajib ter-scope pemanggil
    # (putaran 211): katalognya tampil ke semua peran, dan
    # hitungan fleet-wide membocorkan volume armada tenant lain
    # ke pengguna ter-scope (prinsip yang sama dengan penahan
    # ukuran tabel global di graph_data_service.stats). Scope
    # None = Superadmin, total armada memang haknya.
    join = _onu_count_join(Onu.onu_type_id == OnuType.id)
    if scope is not None:
        join = join & Onu.olt_id.in_(scope)
    # preset_count ikut statement ini sebagai LEFT JOIN agregat
    # preset (putaran 556 E): bentuk lama membayar GROUP BY
    # preset_counts_by_type terpisah sesudah halaman/detail,
    # dan daftar membayar snapshot REPEATABLE READ hanya untuk
    # menyelaraskan keduanya, sedangkan detail tanpa snapshot
    # bisa menilai preset_count saat lain dari onu_count-nya.
    # Agregat ter-scope pemilik sama seperti daftar preset
    # (preset_owner_id None = Superadmin global, selain itu
    # hanya preset pemilik itu) dan dibatasi id halaman / id
    # tipe detail, bukan seluruh katalog preset pemilik.
    preset_agg_stmt = (
        select(OnuPreset.onu_type_id.label("onu_type_id"),
               func.count(OnuPreset.onu_type_id).label("n"))
        .group_by(OnuPreset.onu_type_id))
    if preset_owner_id is not None:
        preset_agg_stmt = preset_agg_stmt.where(
            OnuPreset.owner_id == preset_owner_id)
    if page is not None:
        preset_agg_stmt = preset_agg_stmt.join(
            page, page.c.id == OnuPreset.onu_type_id)
    elif preset_type_id is not None:
        preset_agg_stmt = preset_agg_stmt.where(
            OnuPreset.onu_type_id == preset_type_id)
    preset_agg = preset_agg_stmt.subquery("preset_agg")
    preset_count = func.coalesce(preset_agg.c.n, 0).label("preset_count")
    preset_join = preset_agg.c.onu_type_id == OnuType.id
    if total_cte is not None:
        # Halaman + total satu statement (putaran 321 E321-1,
        # pola _zone_rows): OnuType di-join sesudah total/page
        # supaya urutan join sah; total ikut GROUP BY (satu
        # nilai) dan baris total-only ber-OnuType None
        # disaring pemanggil.
        return (
            select(OnuType, func.count(Onu.onu_type_id), preset_count,
                   total_cte.c.n)
            .select_from(total_cte)
            .outerjoin(page, true())
            .outerjoin(OnuType, OnuType.id == page.c.id)
            .outerjoin(Onu, join)
            .outerjoin(preset_agg, preset_join)
            .group_by(OnuType.id, total_cte.c.n, preset_agg.c.n)
        )
    stmt = (
        select(OnuType, func.count(Onu.onu_type_id), preset_count)
        .select_from(OnuType)
        .outerjoin(Onu, join)
        .outerjoin(preset_agg, preset_join)
        .group_by(OnuType.id, preset_agg.c.n)
    )
    if page is not None:
        # Halaman dulu (putaran 286): join hitungan ONU hanya
        # memprobe tipe halaman lewat indeks tipe, bukan
        # mengagregat seluruh katalog + armada.
        stmt = stmt.join(page, page.c.id == OnuType.id)
    return stmt


def _onu_type_page(q: str | None, active_only: bool,
                   pon_type: str | None = None):
    """Id tipe terfilter terurut: satu definisi halaman +
    hitungan total (putaran 286). pon_type (putaran 302
    A302-4) ikut definisi yang sama."""
    stmt = select(OnuType.id)
    if q:
        stmt = stmt.where(OnuType.name.ilike(like_contains(q), escape="\\"))
    if active_only:
        stmt = stmt.where(OnuType.is_active.is_(True))
    if pon_type is not None:
        stmt = stmt.where(OnuType.pon_type == pon_type)
    return stmt.order_by(OnuType.pon_type, OnuType.name, OnuType.id)


async def list_onu_types_with_total(db: AsyncSession, q: str | None,
                                    active_only: bool, scope: Scope = None,
                                    pon_type: str | None = None, *,
                                    limit: int,
                                    offset: int,
                                    preset_owner_id: int | None = None,
                                    ) -> tuple[list[tuple], int]:
    """Halaman tipe ONU + total + preset_count satu statement
    (putaran 321 E321-1, preset_count putaran 556 E)."""
    ids = _onu_type_page(q, active_only, pon_type)
    page = ids.limit(limit).offset(offset).cte("page")
    total_cte = (select(func.count().label("n"))
                 .select_from(ids.subquery()).cte("total"))
    stmt = _onu_type_rows(
        scope, page=page, total_cte=total_cte,
        preset_owner_id=preset_owner_id).order_by(
        OnuType.pon_type, OnuType.name, OnuType.id)
    rows = list(await db.execute(stmt))
    if not rows:
        return [], 0
    total = int(rows[0][-1] or 0)
    return [r[:3] for r in rows if r[0] is not None], total


async def get_onu_type_row(db: AsyncSession, type_id: int,
                           scope: Scope = None,
                           preset_owner_id: int | None = None,
                           ) -> tuple | None:
    return (await db.execute(
        _onu_type_rows(scope, preset_owner_id=preset_owner_id,
                       preset_type_id=type_id)
        .where(OnuType.id == type_id))).first()


async def preset_counts_by_type(db: AsyncSession,
                                owner_id: int | None = None,
                                type_id: int | None = None,
                                type_ids=None) -> dict[int, int]:
    """Hitungan preset per tipe ONU dalam satu GROUP BY (putaran 284).

    owner_id mengikuti owner_scope_id pemanggil: None hanya
    Superadmin (total global, sama dengan guard ganti nama/
    nonaktif/hapus tipe), selain itu hanya preset pemilik itu
    supaya hitungan tidak membocorkan volume preset tenant
    lain. Satu query kelompok untuk seluruh daftar, bukan
    count per baris tipe. Jalur halaman membatasi agregasi ke
    id tipe halaman (putaran 328 E328-6), bukan seluruh
    katalog pemilik.
    """
    stmt = (select(OnuPreset.onu_type_id,
                   func.count(OnuPreset.onu_type_id))
            .where(OnuPreset.onu_type_id.is_not(None))
            .group_by(OnuPreset.onu_type_id))
    if owner_id is not None:
        stmt = stmt.where(OnuPreset.owner_id == owner_id)
    if type_id is not None:
        stmt = stmt.where(OnuPreset.onu_type_id == type_id)
    if type_ids is not None:
        stmt = stmt.where(OnuPreset.onu_type_id.in_(type_ids))
    return {tid: n for tid, n in await db.execute(stmt)}


async def onu_type_name_taken(db: AsyncSession, name: str, skip_id: int | None) -> bool:
    # btrim menyamakan baris katalog lama ber-spasi tepi (potongan
    # 100 karakter get_or_create_onu_type lama, suntingan manual)
    # dengan nama bersihnya, sama seperti type-options putaran 442:
    # tanpa ini nama bersih lolos sebagai baris katalog kedua.
    # ascii_lower, bukan lower(): lower Python/Postgres memetakan
    # K (U+212A) menjadi k, menyatukan tipe warisan "K609" dengan
    # "K609" (putaran 673, pola preset/zone 671/672).
    stmt = select(OnuType.id).where(
        ascii_lower_sql(func.btrim(OnuType.name))
        == ascii_lower(name.strip()))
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
        # Nama ATAU external ID (code, putaran 417): kolom
        # External ID tampil di tabel, tetapi q lama hanya
        # menilai nama sehingga kode yang terlihat persis di
        # layar tidak ketemu dicari, pola q zone putaran 302.
        pattern = like_contains(q)
        stmt = stmt.where(or_(
            Splitter.name.ilike(pattern, escape="\\"),
            Splitter.code.ilike(pattern, escape="\\")))
    if zone_id is not None:
        stmt = stmt.where(Splitter.zone_id == zone_id)
    return stmt


def _splitter_page_ids(owner_id: int | None, q: str | None,
                       zone_id: int | None, scope: Scope = None) -> Select:
    """Id splitter terfilter terurut: satu definisi halaman,
    total, dan halaman+total (putaran 321 E321-1)."""
    return _splitter_filters(
        owned_splitter(
            select(Splitter.id).outerjoin(Zone, Zone.id == Splitter.zone_id),
            owner_id, scope),
        q, zone_id).order_by(Splitter.name, Splitter.id)


async def list_splitters_with_total(db: AsyncSession, owner_id: int | None,
                                    q: str | None, zone_id: int | None,
                                    scope: Scope = None, *, limit: int,
                                    offset: int) -> tuple[list[tuple], int]:
    """Halaman splitter + total satu statement (putaran 321
    E321-1, sisa B319-1): agregasi hitungan ONU hanya atas
    splitter halaman.

    zone_id eksplisit: gerbang keberadaan/scope pemilik zone
    ikut statement ini sebagai kolom EXISTS di baris pembawa
    total (putaran 550 E, pola speed-profiles putaran 547):
    bentuk lama memprobe entitas Zone penuh di service sebelum
    statement ini, dan daftar splitter tidak bersnapshot baca
    bersama, jadi zone yang dihapus/berpindah pemilik di antara
    keduanya tetap menyajikan halamannya dengan 200, bukan 404.
    CTE total selalu menghasilkan minimal satu baris, jadi ekor
    paginasi kosong pun membawa putusan gerbang; saringan
    pemilik sama persis dengan probe lama (owner_id None =
    Superadmin tanpa batas, NO_OWNER tidak pernah cocok).
    Alias gate_zone terpisah dari join zones tampilan supaya
    EXISTS tidak berkorelasi ke baris join yang NULL pada ekor
    kosong. Putusan 404 diangkat di sini karena tidak terpisah
    dari statement-nya (pola ambiguitas serial onu_repo);
    kolom gerbang dibuang sebelum baris dikembalikan."""
    ids = _splitter_page_ids(owner_id, q, zone_id, scope)
    page = ids.limit(limit).offset(offset).cte("page")
    total_cte = (select(func.count().label("n"))
                 .select_from(ids.subquery()).cte("total"))
    stmt = (
        select(Splitter, Zone.name, Parent.c.name,
               func.count(Onu.splitter_id), total_cte.c.n)
        .select_from(total_cte)
        .outerjoin(page, true())
        .outerjoin(Splitter, Splitter.id == page.c.id)
        .outerjoin(Zone, Zone.id == Splitter.zone_id)
        .outerjoin(Parent, Parent.c.id == Splitter.parent_id)
        .outerjoin(Onu, _onu_count_join(Onu.splitter_id == Splitter.id))
        .group_by(Splitter.id, Zone.id, Parent.c.id, total_cte.c.n)
        .order_by(Splitter.name, Splitter.id)
    )
    if zone_id is not None:
        gate_zone = aliased(Zone, name="gate_zone")
        gate_stmt = select(gate_zone.id).where(gate_zone.id == zone_id)
        if owner_id is not None:
            gate_stmt = gate_stmt.where(gate_zone.owner_id == owner_id)
        gate = exists(gate_stmt).label("zone_filter_ok")
        # Gerbang konstan per statement: ikut GROUP BY supaya
        # agregat count menerima kolomnya, tanpa memecah grup.
        stmt = stmt.add_columns(gate).group_by(gate)
    rows = list(await db.execute(stmt))
    if not rows:
        return [], 0
    if zone_id is not None and not rows[0][-1]:
        raise NotFoundError(f"Zone {zone_id} not found")
    total = int(rows[0][4] or 0)
    return [r[:4] for r in rows if r[0] is not None], total


async def get_splitter_row(db: AsyncSession, splitter_id: int,
                           owner_id: int | None,
                           scope: Scope = None) -> tuple | None:
    stmt = owned_splitter(
        _splitter_rows().where(Splitter.id == splitter_id), owner_id, scope)
    return (await db.execute(stmt)).first()


async def get_splitter_detail(db: AsyncSession, splitter_id: int,
                              owner_id: int | None,
                              scope: Scope = None) -> tuple | None:
    """(baris splitter, daftar ONU ter-scope) satu statement.

    Bentuk lama membayar get_splitter_row lalu splitter_onus
    berurutan tanpa snapshot baca bersama (putaran 559 E):
    splitter yang dihapus/berpindah pemilik di antara keduanya
    tetap menyajikan daftar ONU-nya, dan onu_count menilai saat
    lain dari daftar pada respons yang sama. onu_count tetap
    hitungan fisik global dari agregat turunan terbatas splitter
    ini (menggerakkan bar kapasitas dan penonaktifan tombol
    hapus, harus mencerminkan semua ONU terpasang), sedangkan
    daftar ONU LEFT JOIN ter-scope OLT pemanggil
    (rbac.scope_olt_ids: pemilik ATAU akses bersama, definisi
    scope tunggal yang sama dengan semua query ONU lain): tautan
    ONU lintas tenant tidak membocorkan serial/nama pelanggan
    tenant lain, tetapi ONU pada OLT bersama yang sah terlihat
    pemanggil tetap tampil. Saringan scope di ON join, bukan
    WHERE, supaya splitter sah tanpa ONU dalam scope tetap
    tampil dengan daftar kosong. Hanya kolom SplitterOnu yang
    dipilih: entitas penuh ikut menarik bytes kredensial
    terenkripsi dan JSONB per ONU. scope None = Superadmin.
    """
    count_agg = (
        select(Onu.splitter_id.label("splitter_id"),
               func.count(Onu.splitter_id).label("n"))
        .where(Onu.splitter_id == splitter_id,
               Onu.deleted_at.is_(None))
        .group_by(Onu.splitter_id)
        .subquery("splitter_onu_count"))
    onu_join = (Onu.splitter_id == Splitter.id) \
        & Onu.deleted_at.is_(None)
    if scope is not None:
        onu_join = onu_join & Onu.olt_id.in_(scope)
    stmt = owned_splitter(
        select(Splitter, Zone.name, Parent.c.name,
               func.coalesce(count_agg.c.n, 0),
               Onu.id, Onu.serial_number, Onu.name,
               Onu.customer_name, Onu.splitter_port)
        .outerjoin(Zone, Zone.id == Splitter.zone_id)
        .outerjoin(Parent, Parent.c.id == Splitter.parent_id)
        .outerjoin(count_agg,
                   count_agg.c.splitter_id == Splitter.id)
        .outerjoin(Onu, onu_join)
        .where(Splitter.id == splitter_id)
        # Tiebreaker id (putaran 290): serial hanya unik per OLT,
        # jadi dua ONU beda OLT ber-serial sama dan port NULL
        # pada splitter global seri dan urutannya tidak stabil.
        .order_by(Onu.splitter_port, Onu.serial_number, Onu.id),
        owner_id, scope)
    rows = list(await db.execute(stmt))
    if not rows:
        return None
    return rows[0][:4], [r[4:] for r in rows if r[4] is not None]


async def count_children(db: AsyncSession, splitter_id: int) -> int:
    return await count_rows(db, Splitter, Splitter.parent_id == splitter_id)


async def count_rows(db: AsyncSession, model, where) -> int:
    return await db.scalar(select(func.count()).select_from(model).where(where))


async def count_onus(db: AsyncSession, col, scope: Scope = None) -> int:
    # scope terisi = hitungan tampilan ter-scope OLT pemanggil
    # (baca-balik PATCH preset, putaran 414, pola daftar preset
    # putaran 385); tanpa scope hitungan fisik global untuk
    # guard hapus dan kapasitas splitter, yang memang harus
    # menilai semua ONU terpasang.
    stmt = select(func.count()).where(col, Onu.deleted_at.is_(None))
    if scope is not None:
        stmt = stmt.where(Onu.olt_id.in_(scope))
    return await db.scalar(stmt)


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

def _preset_page(owner_id: int | None, q: str | None = None):
    """Id preset terfilter terurut: satu definisi halaman +
    hitungan total (putaran 286). q (putaran 302 A302-3)
    menyaring nama preset, cermin pencarian frontend."""
    stmt = select(OnuPreset.id)
    if owner_id is not None:
        stmt = stmt.where(OnuPreset.owner_id == owner_id)
    if q:
        stmt = stmt.where(
            OnuPreset.name.ilike(like_contains(q), escape="\\"))
    return stmt.order_by(OnuPreset.name, OnuPreset.id)


async def list_presets_with_total(db: AsyncSession, owner_id: int | None,
                                  q: str | None = None, *, limit: int,
                                  offset: int,
                                  scope: Scope = None) -> tuple[list[tuple], int]:
    """Halaman preset + total satu statement (putaran 321
    E321-1, sisa B319-1).

    onu_count ter-scope OLT pemanggil (putaran 385, pola
    hitungan tipe ONU putaran 211): preset memang owner-scoped,
    tetapi ONU perujuknya bisa berada di OLT luar scope
    (akses bersama dicabut, OLT berpindah pemilik, tautan
    warisan), dan hitungan global membocorkan volume tenant
    lain. Scope None = Superadmin, total global. Guard hapus
    preset di service tetap menghitung global."""
    ids = _preset_page(owner_id, q)
    page = ids.limit(limit).offset(offset).cte("page")
    total_cte = (select(func.count().label("n"))
                 .select_from(ids.subquery()).cte("total"))
    join = _onu_count_join(Onu.preset_id == OnuPreset.id)
    if scope is not None:
        join = join & Onu.olt_id.in_(scope)
    stmt = (
        select(OnuPreset, func.count(Onu.preset_id), total_cte.c.n)
        .select_from(total_cte)
        .outerjoin(page, true())
        .outerjoin(OnuPreset, OnuPreset.id == page.c.id)
        .outerjoin(Onu, join)
        .group_by(OnuPreset.id, total_cte.c.n)
        .order_by(OnuPreset.name, OnuPreset.id)
    )
    rows = list(await db.execute(stmt))
    if not rows:
        return [], 0
    total = int(rows[0][-1] or 0)
    return [r[:2] for r in rows if r[0] is not None], total


async def preset_name_taken(db: AsyncSession, owner_id: int, name: str) -> bool:
    # Identitas nama preset sama seperti tipe ONU di atas: baris lama
    # ber-spasi tepi adalah preset yang sama, bukan nama bebas.
    # ascii_lower, bukan lower(): lower Python/Postgres memetakan
    # K (U+212A) menjadi k, menyatukan preset "Kantor"/"Kantor"
    # (putaran 671, pola username 669/670).
    stmt = select(OnuPreset.id).where(
        OnuPreset.owner_id == owner_id,
        ascii_lower_sql(func.btrim(OnuPreset.name))
        == ascii_lower(name.strip()))
    return await db.scalar(stmt) is not None
