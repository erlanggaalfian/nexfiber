"""Pure queries for onus / unconfigured_onus / onu logs (PRD repository convention)."""

from datetime import UTC, datetime
from typing import NamedTuple

from sqlalchemy import Float, Select, case, cast, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased, load_only

from app.core.exceptions import ValidationAppError
from app.core.like import like_contains
from app.core.rbac import Scope, scoped
from app.core.serial import normalize_serial
from app.core.signal import RX_MIN_DBM, SIGNAL_WARN_DEFAULT_DBM, BUCKETS, bucket_filter, signal_warn_dbm_value
from app.models.activity_log import ActivityLog
from app.models.olt import Olt, PonPort
from app.models.onu import Onu, OnuSignalHistory
from app.models.onu_preset import OnuPreset
from app.models.speed_profile import SpeedProfile
from app.models.splitter import Splitter
from app.models.tr069 import Tr069Profile
from app.models.unconfigured_onu import UnconfiguredOnu
from app.models.user import User
from app.models.vlan import Vlan
from app.models.zone import Zone

DOWN_STATUSES = ("offline", "los", "dying_gasp", "power_off")
# Status PowerDown/Down untuk daftar perlu perhatian; nilai harus anggota enum onu_status.
ATTENTION_DOWN_STATUSES = ("dying_gasp", "power_off", "offline")
SORT_COLUMNS = {
    "serial": Onu.serial_number,
    "customer": Onu.customer_name,
    "rx": Onu.rx_power_dbm,
    "olt_rx": Onu.olt_rx_power_dbm,
    "status": Onu.status,
    "last_seen": Onu.last_seen_at,
}

# Kolom Onu yang benar-benar dibaca baris daftar (schemas OnuRow) plus
# description untuk fallback nama zona/splitter di onu_service._row.
# Jalur daftar memuat hanya kolom ini: bentuk lama menarik seluruh
# entitas Onu per baris, termasuk bytes kredensial terenkripsi dan
# JSONB port_configs/service_vlan_ids, pada tiap halaman Configured dan
# pada ekspor CSV sampai 50.000 baris, padahal tidak satu pun dibaca
# baris daftar. Filter/sortir tetap bekerja: load_only hanya membatasi
# kolom yang dipilih entitas, klausa WHERE/ORDER BY memakai kolom tabel.
_LIST_ONU_COLUMNS = (
    Onu.id, Onu.serial_number, Onu.name, Onu.customer_name, Onu.customer_id,
    Onu.olt_id, Onu.onu_index, Onu.onu_type, Onu.status, Onu.config_state,
    Onu.admin_state, Onu.rx_power_dbm, Onu.olt_rx_power_dbm, Onu.last_seen_at,
    Onu.last_down_at, Onu.last_down_reason, Onu.description,
)


def _onu_rows(list_only: bool = False) -> Select:
    DownProfile = aliased(SpeedProfile)
    UpProfile = aliased(SpeedProfile)
    stmt = (
        select(Onu, Olt.name, PonPort.slot, PonPort.port, DownProfile.name, UpProfile.name,
               Vlan.vlan_id, Zone.name, Splitter.name, OnuPreset.name, User.username,
               DownProfile.speed_kbps, UpProfile.speed_kbps,
               # Status + sinkron terakhir OLT pemilik untuk Detail ONU:
               # join Olt per PK ini sudah ada, jadi dua kolom ini ikut
               # di sini alih-alih db.get(Olt) entitas penuh (JSONB
               # cards/settings + kredensial terenkripsi) per muat detail.
               Olt.status, Olt.last_sync_at,
               # Nama profil TR-069 terpasang untuk baris Profil
               # TR-069 Detail ONU: satu outerjoin PK di query yang
               # sama menggantikan scalar terpisah per muat detail
               # ONU TR-069 (putaran 57). Hanya nama yang diambil,
               # acs_url dan password_enc profil tidak ikut.
               Tr069Profile.name)
        .join(Olt, Olt.id == Onu.olt_id)
        .join(PonPort, PonPort.id == Onu.pon_port_id)
        .outerjoin(DownProfile, DownProfile.id == Onu.download_speed_profile_id)
        .outerjoin(UpProfile, UpProfile.id == Onu.upload_speed_profile_id)
        .outerjoin(Vlan, Vlan.id == Onu.vlan_id)
        .outerjoin(Zone, Zone.id == Onu.zone_id)
        .outerjoin(Splitter, Splitter.id == Onu.splitter_id)
        .outerjoin(OnuPreset, OnuPreset.id == Onu.preset_id)
        .outerjoin(User, User.id == Onu.registered_by)
        .outerjoin(Tr069Profile, Tr069Profile.id == Onu.tr069_profile_id)
        .where(Onu.deleted_at.is_(None))
    )
    if list_only:
        stmt = stmt.options(load_only(*_LIST_ONU_COLUMNS))
    return stmt

def _multi_id_condition(column, values, single):
    """Kondisi filter ID multi-nilai, termasuk pilihan "none" (belum terisi).

    UI Configured mengirim nilai berulang; nilai "none" berarti kolomnya
    kosong (mis. ONU tanpa splitter/ODP). "none" bisa digabung dengan ID
    nyata: hasilnya OR antara IN dan IS NULL. Nilai sudah divalidasi di
    service (angka atau "none"), jadi int() di sini tidak meledak.
    """
    if values:
        ids = [int(v) for v in values if str(v).lower() != "none"]
        conds = []
        if ids:
            conds.append(column.in_(ids))
        if any(str(v).lower() == "none" for v in values):
            conds.append(column.is_(None))
        return or_(*conds) if conds else None
    if single:
        return column == single
    return None


def _olt_warn_expr(olt_alias):
    """Ambang peringatan Rx per OLT dari settings JSONB, defensif: nilai
    yang bukan angka sah (settings rusak/edit manual) jatuh ke default
    global, bukan meledak cast di SQL. Dibaca dari alias Olt hasil JOIN
    PK, bukan subquery skalar berkorelasi: bentuk lama dieksekusi
    Postgres sebagai SubPlan per baris ONU pada tiap filter rx_warn
    (daftar dan hitungan totalnya), join PK memberi nilai yang sama
    tanpa eksekusi berulang. Kunci settings yang hilang memberi raw
    NULL, kondisi regex-nya NULL sehingga CASE jatuh ke else default,
    sama seperti coalesce bentuk lama."""
    raw = olt_alias.settings["signal_warn_dbm"].astext
    # Cermin domain _coerce_dbm (core.signal): angka di luar -40..0
    # (tersimpan dari jalur lama/edit manual) jatuh ke default, bukan
    # membuat semua ONU masuk perhatian (ambang >= 0) atau tidak ada
    # sama sekali (ambang < -40).
    # CASE bersarang: cast hanya dievaluasi di cabang yang regex-nya
    # lolos. Bentuk lama menaruh cast di operand AND bersama regex;
    # Postgres tidak menjamin urutan evaluasi operand AND, jadi settings
    # non-numerik bisa melempar galat cast (500) sebelum regex sempat
    # menolaknya. CASE mengevaluasi cabangnya berurutan dan malas.
    parsed = case(
        (raw.op("~")(r"^-?[0-9]+(\.[0-9]+)?$"), cast(raw, Float)),
        else_=None)
    return case(
        ((parsed >= RX_MIN_DBM) & (parsed < 0), parsed),
        else_=SIGNAL_WARN_DEFAULT_DBM)


async def _rx_warn_thresholds(db: AsyncSession, scope: Scope) -> dict[int, float]:
    """Ambang peringatan Rx per OLT dalam scope, dihitung sekali di
    Python lewat definisi tunggal signal_warn_dbm_value (settings
    rusak atau di luar rentang jatuh ke default yang sama seperti
    ekspresi SQL lama). Jumlah OLT kecil, jadi satu query ramping ini
    mengganti ekstrak JSONB + regex + cast per baris ONU pada tiap
    muat Configured berfilter rx_warn (E-10 putaran 40). Hanya nilai
    kunci signal_warn_dbm yang diambil sebagai teks (`->>`): bentuk
    lama menarik JSONB settings utuh per OLT (termasuk konfigurasi
    uplink dan kunci lain) hanya untuk membaca satu angka, dan
    koersinya lewat fungsi yang sama dengan jalur dict sehingga
    hasilnya identik untuk semua bentuk nilai tersimpan."""
    stmt = scoped(
        select(Olt.id, Olt.settings["signal_warn_dbm"].astext)
        .where(Olt.deleted_at.is_(None)),
        Olt.id, scope)
    rows = (await db.execute(stmt)).all()
    return {int(r[0]): signal_warn_dbm_value(r[1]) for r in rows}


def _apply_filters(stmt: Select, *, q, olt_id, pon_port_id, state,
                   download_speed_profile_id, upload_speed_profile_id,
                   rx_warn_dbm: float | None = None, signal=None, status=None, vlan_id=None, zone_id=None,
                   splitter_id=None, onu_type=None, olt_ids=None, vlan_ids=None,
                   zone_ids=None, splitter_ids=None, download_speed_profile_ids=None,
                   upload_speed_profile_ids=None, onu_types=None,
                   rx_warn_olt=None, rx_warn_thresholds=None) -> Select:
    if q:
        like = like_contains(q)
        stmt = stmt.where(or_(
            Onu.serial_number.ilike(like, escape="\\"), Onu.customer_name.ilike(like, escape="\\"),
            Onu.customer_id.ilike(like, escape="\\"), Onu.mac_address.ilike(like, escape="\\"),
            Onu.name.ilike(like, escape="\\"), Onu.address.ilike(like, escape="\\"),
            Onu.pppoe_username.ilike(like, escape="\\"), Onu.external_id.ilike(like, escape="\\"),
        ))
    # Daftar multi-nilai menggantikan nilai tunggal bila diisi (UI Configured
    # mengirim filter berulang); daftar kosong = tidak difilter, bukan "tidak ada".
    if olt_ids:
        stmt = stmt.where(Onu.olt_id.in_(olt_ids))
    elif olt_id:
        stmt = stmt.where(Onu.olt_id == olt_id)
    if pon_port_id:
        stmt = stmt.where(Onu.pon_port_id == pon_port_id)
    for column, values, single in (
        (Onu.download_speed_profile_id, download_speed_profile_ids,
         download_speed_profile_id),
        (Onu.upload_speed_profile_id, upload_speed_profile_ids,
         upload_speed_profile_id),
        (Onu.vlan_id, vlan_ids, vlan_id),
        (Onu.zone_id, zone_ids, zone_id),
        (Onu.splitter_id, splitter_ids, splitter_id),
    ):
        cond = _multi_id_condition(column, values, single)
        if cond is not None:
            stmt = stmt.where(cond)
    if onu_types:
        types = [t for t in onu_types if t.lower() != "none"]
        conds = []
        if types:
            conds.append(Onu.onu_type.in_(types))
        if any(t.lower() == "none" for t in onu_types):
            conds.append(or_(Onu.onu_type.is_(None), Onu.onu_type == ""))
        if conds:
            stmt = stmt.where(or_(*conds))
    elif onu_type:
        stmt = stmt.where(Onu.onu_type == onu_type)
    if status:
        stmt = stmt.where(Onu.status.in_(status))
    if signal:
        # DECISIONS.md: satu definisi bucket, dari app.core.signal. Jangan ulangi batas dBm di sini.
        stmt = stmt.where(or_(*(bucket_filter(Onu.rx_power_dbm, b) for b in signal)))
    if state == "online":
        stmt = stmt.where(Onu.status == "online")
    elif state == "down":
        stmt = stmt.where(Onu.status.in_(DOWN_STATUSES))
    elif state == "rx_warn":
        # Perhatian Rx memakai ambang per OLT (signal_warn_dbm settings
        # OLT masing-masing), bukan lagi satu ambang global. Hanya Rx sah
        # (-40 <= dBm < 0) yang dihitung; bucket warna tetap konstanta
        # global core.signal. Parameter rx_warn_dbm lama diterima demi
        # kompatibilitas pemanggil lama dan tidak lagi dipakai.
        # Ambang per OLT yang sudah dihitung di Python (jalur utama
        # search/search_export): predikat konstanta per OLT, tanpa
        # JSONB/regex/cast per baris dan tanpa join Olt tambahan.
        # OLT di luar peta ambang (terhapus sesudah ambang dibaca)
        # tidak cocok, sama seperti join lama yang gagal menemukan
        # baris OLT-nya.
        if rx_warn_thresholds is not None:
            stmt = stmt.where(Onu.rx_power_dbm >= RX_MIN_DBM,
                              Onu.rx_power_dbm < 0)
            if rx_warn_thresholds:
                stmt = stmt.where(or_(*(
                    (Onu.olt_id == oid) & (Onu.rx_power_dbm < threshold)
                    for oid, threshold in rx_warn_thresholds.items())))
            else:
                stmt = stmt.where(Onu.id.is_(None))
        # Query baris (_onu_rows) sudah men-join Olt utama per PK:
        # pakai join itu untuk ambang per OLT, bukan join alias kedua
        # ke tabel yang sama. Query hitungan cadangan (select_from
        # Onu tanpa join Olt) tidak memasok rx_warn_olt dan men-join
        # aliasnya sendiri seperti sebelumnya.
        elif rx_warn_olt is not None:
            stmt = stmt.where(Onu.rx_power_dbm >= RX_MIN_DBM,
                              Onu.rx_power_dbm < 0,
                              Onu.rx_power_dbm < _olt_warn_expr(rx_warn_olt))
        else:
            warn_olt = aliased(Olt)
            stmt = (stmt.join(warn_olt, warn_olt.id == Onu.olt_id)
                    .where(Onu.rx_power_dbm >= RX_MIN_DBM,
                           Onu.rx_power_dbm < 0,
                           Onu.rx_power_dbm < _olt_warn_expr(warn_olt)))
    elif state == "not_configured":
        stmt = stmt.where(Onu.config_state != "success")
    return stmt

def _search_page_subquery(scope: Scope, filters: dict, sort: str,
                          offset: int, limit: int | None):
    """Subquery halaman pencarian ONU: id + kunci sortir + total window.

    Satu definisi untuk search() (halaman Configured) dan search_export()
    (ekspor CSV streaming): filter, sortir, dan hitungan total tidak
    boleh menyimpang antara daftar dan berkas ekspornya."""
    column = SORT_COLUMNS[sort.lstrip("-")]
    order = column.desc().nulls_last() if sort.startswith("-") else column.asc().nulls_last()
    # _apply_filters mewajibkan enam kunci pertama; pemanggil ekspor
    # boleh memberi dict parsial, sisanya berarti "tanpa filter".
    full_filters = dict(q=None, olt_id=None, pon_port_id=None, state=None,
                        download_speed_profile_id=None,
                        upload_speed_profile_id=None)
    full_filters.update(filters)
    page_stmt = scoped(_apply_filters(
        select(Onu.id, column.label("sort_key"),
               func.count().over().label("total"))
        .select_from(Onu).where(Onu.deleted_at.is_(None)),
        **full_filters), Onu.olt_id, scope).order_by(order, Onu.id)
    if limit is not None:
        page_stmt = page_stmt.offset(offset).limit(limit)
    return page_stmt.subquery()


def _search_rows_stmt(page_sub, sort: str):
    """Baris tampilan untuk id di subquery halaman, urutan yang sama."""
    page_order = (page_sub.c.sort_key.desc().nulls_last()
                  if sort.startswith("-") else page_sub.c.sort_key.asc().nulls_last())
    return (_onu_rows(list_only=True)
            .join(page_sub, Onu.id == page_sub.c.id)
            .add_columns(page_sub.c.total)
            .order_by(page_order, Onu.id))


def _export_stmt(scope: Scope, filters: dict, sort: str, limit: int,
                 chunk_size: int):
    """Statement ekspor CSV: subquery halaman yang sama dengan search(),
    dibatasi limit baris, di-stream per chunk_size baris (yield_per)
    supaya 50.000 baris tidak pernah dimaterialisasi sekaligus."""
    page_sub = _search_page_subquery(scope, filters, sort, 0, limit)
    return _search_rows_stmt(page_sub, sort).execution_options(
        yield_per=chunk_size)


async def search_export(db: AsyncSession, scope: Scope, *, sort: str,
                        limit: int, chunk_size: int, filters: dict):
    """Ekspor CSV sebagai aliran partisi (baris, total).

    Satu statement dengan window count yang sama seperti search():
    total hasil filter terbaca dari partisi pertama, baris berikutnya
    mengalir per chunk_size lewat cursor server (db.stream), jadi
    puncak memori API sebesar satu partisi, bukan seluruh hasil.
    Hasil kosong menghasilkan satu partisi ([], 0)."""
    if filters.get("state") == "rx_warn" and "rx_warn_thresholds" not in filters:
        filters = {**filters,
                   "rx_warn_thresholds": await _rx_warn_thresholds(db, scope)}
    result = await db.stream(_export_stmt(scope, filters, sort, limit, chunk_size))
    yielded = False
    try:
        async for partition in result.partitions(chunk_size):
            if not partition:
                continue
            yielded = True
            yield [row[:-1] for row in partition], int(partition[0][-1])
    finally:
        await result.close()
    if not yielded:
        yield [], 0


async def search(db: AsyncSession, scope: Scope, *, q, olt_id, pon_port_id, state,
                 download_speed_profile_id, upload_speed_profile_id,
                 rx_warn_dbm: float | None = None, sort: str, page: int, size: int, signal=None, status=None,
                 vlan_id=None, zone_id=None, splitter_id=None, onu_type=None,
                 olt_ids=None, vlan_ids=None, zone_ids=None, splitter_ids=None,
                 download_speed_profile_ids=None, upload_speed_profile_ids=None,
                 onu_types=None) -> tuple[list, int]:
    filters = dict(q=q, olt_id=olt_id, pon_port_id=pon_port_id, state=state,
                   download_speed_profile_id=download_speed_profile_id,
                   upload_speed_profile_id=upload_speed_profile_id,
                   rx_warn_dbm=rx_warn_dbm, signal=signal,
                   status=status, vlan_id=vlan_id, zone_id=zone_id, splitter_id=splitter_id,
                   onu_type=onu_type, olt_ids=olt_ids, vlan_ids=vlan_ids, zone_ids=zone_ids,
                   splitter_ids=splitter_ids,
                   download_speed_profile_ids=download_speed_profile_ids,
                   upload_speed_profile_ids=upload_speed_profile_ids, onu_types=onu_types)
    if state == "rx_warn":
        filters["rx_warn_thresholds"] = await _rx_warn_thresholds(db, scope)
    # Halaman + totalnya dalam satu query (window count), pola yang
    # sama dengan list_jobs_with_total dan list_pending_with_total:
    # bentuk lama menembak count terfilter lalu query baris, jadi
    # seluruh filter (ILIKE trigram delapan kolom, join rx_warn,
    # predikat bucket) dievaluasi dua kali per muat Configured dan
    # per ekspor CSV. count() OVER() menghitung total atas himpunan
    # terfilter yang sama di query baris itu sendiri; join-join
    # _onu_rows semuanya PK/outerjoin unik sehingga hitungan baris
    # hasil join sama dengan hitungan ONU terfilter. Halaman kosong
    # di offset > 0 tidak membawa baris window, jadi totalnya jatuh
    # kembali ke query count (kasus langka di ekor paginasi).
    #
    # Window count + sortir + LIMIT dihitung di subquery atas onus
    # saja (id + kunci sortir + total), join tampilan _onu_rows
    # hanya menyentuh baris halaman lewat PK: bentuk sebelumnya
    # men-join sembilan tabel tampilan ke seluruh himpunan terfilter
    # dan WindowAgg menghalangi LIMIT berhenti lebih awal, jadi
    # tiap muat Configured membayar join untuk semua ONU terfilter
    # padahal yang tampil <= 200 (ekspor CSV memakai subquery yang
    # sama dengan limit CSV_MAX lalu di-stream per partisi, lihat
    # search_export). Filter tidak berubah:
    # semua predikat _apply_filters menunjuk kolom Onu, dan rx_warn
    # men-join alias Olt-nya sendiri di subquery (ambang per OLT
    # dievaluasi sekali per ONU terfilter, sama seperti sebelumnya;
    # join Olt tampilan di luar hanya probe PK per baris halaman).
    offset = (page - 1) * size if size is not None else 0
    page_sub = _search_page_subquery(scope, filters, sort, offset, size)
    stmt = _search_rows_stmt(page_sub, sort)
    rows = list(await db.execute(stmt))
    if rows:
        return [row[:-1] for row in rows], int(rows[0][-1])
    if offset == 0:
        return [], 0
    # count() bukan count(id): id PK non-null, hasil sama, tetapi
    # count(id) memaksa Postgres mengambil nilai id dari heap per baris
    # (indeks filter parsial tidak memuat id), count() bisa dijawab
    # index-only (pola sama dengan graph_data_service.stats).
    # select_from eksplisit: count() tanpa kolom entitas membuat
    # join rx_warn (alias Olt) di _apply_filters ambigu bagi
    # SQLAlchemy ("don't know how to join").
    total = await db.scalar(scoped(_apply_filters(
        select(func.count()).select_from(Onu).where(Onu.deleted_at.is_(None)),
        **filters
    ), Onu.olt_id, scope))
    return [], total or 0

async def get_row_by_serial(db: AsyncSession, serial: str, scope: Scope):
    # Normalisasi di repository (satu tempat): pemanggil yang lupa
    # menormalisasi (jalur trafik/live) tidak lagi 404 untuk serial huruf
    # kecil yang endpoint ONU lain terima.
    # Serial hanya unik per OLT: serial yang sama bisa terdaftar di dua
    # OLT dalam scope (mis. ONU pindah OLT, baris lama belum terhapus).
    # first() tanpa urutan memilih baris sembarang, dan aksi berkunci
    # serial (reboot, hapus, ganti VLAN) bisa mengenai ONU pelanggan
    # lain. Tolak jujur seperti graph_data_service._onu_ids; pemanggil
    # berkunci id (by-id) tidak terpengaruh karena id-nya menentukan.
    canonical = normalize_serial(serial)
    stmt = scoped(_onu_rows().where(Onu.serial_number == canonical),
                  Onu.olt_id, scope).limit(2)
    rows = list(await db.execute(stmt))
    if not rows:
        # Baris lama berhuruf campuran (tersimpan sebelum kanonisasi
        # titik simpan): cocokkan tanpa peduli huruf supaya detail
        # tidak 404 hanya karena ejaan tersimpan. Jalur eksak di atas
        # tetap utama (memakai indeks serial); fallback ini hanya
        # jalan bila jalur eksak kosong.
        stmt = scoped(_onu_rows().where(
            func.upper(Onu.serial_number) == canonical),
            Onu.olt_id, scope).limit(2)
        rows = list(await db.execute(stmt))
    if len(rows) > 1:
        raise ValidationAppError(
            f"Serial {serial} terdaftar di lebih dari satu OLT; "
            "buka ONU-nya dari daftar Configured (tautan per id)")
    return rows[0] if rows else None


async def get_row_by_id(db: AsyncSession, onu_id: int, scope: Scope):
    """Baris detail yang sama dengan get_row_by_serial, berkunci id DB.

    Jalur by-id tidak boleh ikut ditolak ambiguitas serial: id menentukan
    barisnya secara pasti, jadi detail ONU yang serialnya kembar di OLT
    lain tetap bisa dibuka (dan dari sanalah operator membersihkan
    duplikatnya). Aksi berkunci serial tetap menolak lewat
    get_row_by_serial."""
    stmt = scoped(_onu_rows().where(Onu.id == onu_id), Onu.olt_id, scope)
    return (await db.execute(stmt)).first()

async def _resolve_serial_rows(db: AsyncSession, stmt, serial: str) -> list:
    """Jalankan query resolusi berkunci serial dengan semantik yang sama
    seperti get_row_by_serial: jalur eksak dulu (indeks serial), fallback
    upper() hanya bila eksak kosong, dan serial kembar antar-OLT dalam
    scope ditolak jujur alih-alih memilih baris sembarang. stmt harus
    sudah ter-scope dan menyaring deleted_at; di sini hanya predikat
    serial + limit 2 yang ditambahkan."""
    canonical = normalize_serial(serial)
    rows = list(await db.execute(
        stmt.where(Onu.serial_number == canonical).limit(2)))
    if not rows:
        rows = list(await db.execute(
            stmt.where(func.upper(Onu.serial_number) == canonical).limit(2)))
    if len(rows) > 1:
        raise ValidationAppError(
            f"Serial {serial} terdaftar di lebih dari satu OLT; "
            "buka ONU-nya dari daftar Configured (tautan per id)")
    return rows


async def get_onu_id_by_serial(db: AsyncSession, serial: str,
                               scope: Scope) -> int | None:
    """Id ONU dari serial, tanpa menarik baris detail penuh.

    Jalur histori sinyal/log/trafik hanya butuh id-nya, tetapi selama
    ini memakai get_row_by_serial: sembilan join + seluruh entitas Onu
    (termasuk bytes kredensial terenkripsi dan JSONB) per panggilan.
    Resolusi ini satu query kolom tunggal dengan semantik ambiguitas
    dan fallback huruf yang sama."""
    stmt = scoped(select(Onu.id).where(Onu.deleted_at.is_(None)),
                  Onu.olt_id, scope)
    rows = await _resolve_serial_rows(db, stmt, serial)
    return int(rows[0][0]) if rows else None


async def get_onu_ids_by_serials(db: AsyncSession, serials: list[str],
                                 scope: Scope) -> dict[str, int]:
    """Resolusi banyak serial dalam SATU query ter-scope (batch histori
    trafik, putaran 45): memetakan serial kanonis -> onu_id hanya untuk
    serial yang ter-resolusi tunggal dalam scope.

    Semantik per serial sama persis dengan _resolve_serial_rows pada
    jalur satuan: kecocokan eksak `serial_number == kanonis` didahulukan,
    fallback `upper(serial_number) == kanonis` hanya bila eksak kosong,
    dan lebih dari satu kandidat pada jalur yang berlaku berarti ambigu.
    Bedanya hanya pada hasil ambigu/tidak ditemukan: jalur satuan
    menolak/menjawab 404, di sini serial itu cukup absen dari peta
    supaya batch menjawab titik kosong tanpa membocorkan keberadaan
    dan tanpa gagal karena satu serial. Pengelompokan eksak/fallback
    dilakukan di Python atas baris hasil satu query `IN` gabungan,
    jadi jumlah statement tidak tumbuh mengikuti jumlah serial."""
    canonicals = list(dict.fromkeys(normalize_serial(s) for s in serials))
    if not canonicals:
        return {}
    stmt = scoped(
        select(Onu.id, Onu.serial_number).where(
            Onu.deleted_at.is_(None),
            or_(Onu.serial_number.in_(canonicals),
                func.upper(Onu.serial_number).in_(canonicals))),
        Onu.olt_id, scope)
    exact: dict[str, list[int]] = {}
    folded: dict[str, list[int]] = {}
    for onu_id, stored in await db.execute(stmt):
        if stored in canonicals:
            exact.setdefault(stored, []).append(int(onu_id))
        folded.setdefault(stored.upper(), []).append(int(onu_id))
    resolved: dict[str, int] = {}
    for canonical in canonicals:
        candidates = exact.get(canonical) or folded.get(canonical) or []
        if len(candidates) == 1:
            resolved[canonical] = candidates[0]
    return resolved


class EnqueueTarget(NamedTuple):
    """Nilai ramping resolusi enqueue per ONU: hanya yang dibaca gerbang
    job, validasi payload, dan enqueue pusat (id/OLT untuk pasangan,
    config_state/onu_index untuk gerbang, vlan/pon/serial untuk validasi
    payload). Bentuknya nilai polos lepas sesi: resolusi massal membaca
    semuanya sebelum loop enqueue, jadi rollback satu item konflik tidak
    mengedaluarsakan target item berikutnya (cacat racun bulk putaran 54:
    rollback+expunge sesudah konflik membuat serial sesudahnya gagal
    DetachedInstanceError alih-alih antre)."""

    id: int
    olt_id: int
    pon_port_id: int
    onu_index: int | None
    config_state: str
    vlan_id: int | None
    serial_number: str


async def resolve_enqueue_targets(
        db: AsyncSession, serials: list[str], scope: Scope
) -> tuple[dict[str, EnqueueTarget], set[str]]:
    """Resolusi serial -> EnqueueTarget dalam SATU query ter-scope.

    Mengembalikan (targets, ambiguous): targets memetakan serial
    kanonis ke targetnya hanya untuk serial yang ter-resolusi tunggal;
    ambiguous memuat serial kanonis yang kandidatnya lebih dari satu.
    Serial yang tidak ada di keduanya tidak ditemukan dalam scope.

    Semantik per serial sama persis dengan _resolve_serial_rows pada
    jalur satuan: kecocokan eksak `serial_number == kanonis`
    didahulukan, fallback `upper(serial_number) == kanonis` hanya bila
    eksak kosong, dan lebih dari satu kandidat pada jalur yang berlaku
    berarti ambigu. Pengelompokan eksak/fallback dilakukan di Python
    atas baris hasil satu query `IN` gabungan (pola
    get_onu_ids_by_serials), jadi jumlah statement tidak tumbuh
    mengikuti jumlah serial: bentuk lama bulk menembak baris detail
    sembilan join per serial (200 serial = 200 query entitas penuh
    termasuk bytes kredensial terenkripsi dan JSONB) hanya untuk
    membaca tujuh nilai gerbang ini."""
    canonicals = list(dict.fromkeys(normalize_serial(s) for s in serials))
    if not canonicals:
        return {}, set()
    stmt = scoped(
        select(Onu.id, Onu.olt_id, Onu.pon_port_id, Onu.onu_index,
               Onu.config_state, Onu.vlan_id, Onu.serial_number).where(
            Onu.deleted_at.is_(None),
            or_(Onu.serial_number.in_(canonicals),
                func.upper(Onu.serial_number).in_(canonicals))),
        Onu.olt_id, scope)
    exact: dict[str, list[EnqueueTarget]] = {}
    folded: dict[str, list[EnqueueTarget]] = {}
    for row in await db.execute(stmt):
        target = EnqueueTarget(
            id=int(row[0]), olt_id=int(row[1]), pon_port_id=int(row[2]),
            onu_index=row[3], config_state=str(row[4]),
            vlan_id=row[5], serial_number=row[6])
        if target.serial_number in canonicals:
            exact.setdefault(target.serial_number, []).append(target)
        folded.setdefault(target.serial_number.upper(), []).append(target)
    targets: dict[str, EnqueueTarget] = {}
    ambiguous: set[str] = set()
    for canonical in canonicals:
        candidates = exact.get(canonical) or folded.get(canonical) or []
        if len(candidates) == 1:
            targets[canonical] = candidates[0]
        elif len(candidates) > 1:
            ambiguous.add(canonical)
    return targets, ambiguous


async def get_traffic_target(db: AsyncSession, serial: str, scope: Scope):
    """Target pembacaan trafik/LIVE satu ONU dalam satu query ramping.

    Mengembalikan tuple (onu_id, serial_number, onu_index, olt_id, slot,
    port, host, snmp_port, snmp_community_enc, olt_is_active,
    olt_deleted_at, snmp_version) atau None. Jalur LIVE memolling tiap 1 detik per
    popup terbuka; bentuk lama (get_row_by_serial sembilan join +
    db.get(Olt) entitas penuh berisi JSONB cards/settings dan semua
    kredensial terenkripsi) membayar dua query berat untuk tujuh nilai
    yang benar-benar dipakai. Semantik serial (eksak, fallback upper,
    tolak kembar) sama lewat _resolve_serial_rows."""
    stmt = scoped(
        select(Onu.id, Onu.serial_number, Onu.onu_index, Onu.olt_id,
               PonPort.slot, PonPort.port, Olt.host, Olt.snmp_port,
               Olt.snmp_community_enc, Olt.is_active, Olt.deleted_at,
               Olt.snmp_version)
        .join(PonPort, PonPort.id == Onu.pon_port_id)
        .join(Olt, Olt.id == Onu.olt_id)
        .where(Onu.deleted_at.is_(None)),
        Onu.olt_id, scope)
    rows = await _resolve_serial_rows(db, stmt, serial)
    return tuple(rows[0]) if rows else None


async def get_scoped_onu(db: AsyncSession, onu_id: int, scope: Scope) -> Onu | None:
    """Entitas ONU aktif dalam scope pemanggil dalam SATU query.

    Menggantikan pasangan get_serial_by_id (cek scope) + get_active
    (db.get) yang membayar dua round trip per permintaan TR-069 dan
    membuka celah balapan kecil di antaranya (baris terhapus di
    antara dua query menjawab 404 dari query kedua padahal query
    pertama baru saja membuktikan keberadaannya). None = tidak ada /
    di luar scope / sudah soft-delete; pemanggil menjawab 404,
    semantik yang sama seperti pasangan lama.
    """
    stmt = scoped(
        select(Onu).where(Onu.id == onu_id, Onu.deleted_at.is_(None)),
        Onu.olt_id, scope)
    return (await db.execute(stmt)).scalars().first()


async def get_scoped_onu_with_pon(db: AsyncSession, onu_id: int,
                                  scope: Scope) -> tuple[Onu, PonPort] | None:
    """(ONU aktif ter-scope, PonPort-nya) dalam satu query join PK.

    Jalur aksi ONU berkunci id sebelumnya menembak get_serial_by_id
    + get_active + db.get(PonPort): tiga round trip untuk dua baris
    yang terhubung FK. None = ONU tidak ada / di luar scope /
    terhapus (PonPort selalu ada lewat FK), pemanggil menjawab 404.
    """
    stmt = scoped(
        select(Onu, PonPort)
        .join(PonPort, PonPort.id == Onu.pon_port_id)
        .where(Onu.id == onu_id, Onu.deleted_at.is_(None)),
        Onu.olt_id, scope)
    row = (await db.execute(stmt)).first()
    return (row[0], row[1]) if row else None

async def static_wan_ip_holder(db: AsyncSession, olt_id: int, ip: str,
                               wan_vlan: int, exclude_id: int) -> str | None:
    """Serial ONU aktif lain yang sudah memakai IP WAN statis ini.

    Hanya pemegang statis (wan_mode='static') pada OLT dan VLAN WAN
    yang sama yang bentrok deterministik: IP DHCP/PPPoE yang sedang
    terpegang adalah keadaan sesaat server DHCP, bukan kepemilikan.
    Tanpa penjaga ini dua ONU bisa dipasang IP statis sama dan
    saling merebut ARP di VLAN yang sama sementara kedua job
    melaporkan sukses.
    """
    # btrim: baris lama bisa menyimpan IP ber-spasi tepi dari jalur
    # tulis sebelum normalisasi kanonis (putaran 55).
    return await db.scalar(select(Onu.serial_number).where(
        Onu.olt_id == olt_id,
        Onu.id != exclude_id,
        Onu.deleted_at.is_(None),
        Onu.wan_mode == "static",
        Onu.wan_vlan == wan_vlan,
        func.btrim(Onu.wan_ip_address) == ip).limit(1))


async def static_mgmt_ip_holder(db: AsyncSession, olt_id: int, ip: str,
                                mgmt_vlan_number: int,
                                exclude_id: int) -> str | None:
    """Serial ONU aktif lain pemegang IP manajemen statis ini.

    Sama seperti static_wan_ip_holder tetapi untuk ip-host
    manajemen: bentrok hanya pada VLAN manajemen yang sama (nomor
    ada di service_vlan_ids pemegang), karena IP yang sama di VLAN
    manajemen berbeda adalah L2 berbeda. IP manajemen ganda juga
    merusak pencocokan device TR-069 cadangan berbasis IP
    manajemen, jadi bentroknya harus ditolak di pintu masuk.
    """
    # Tanpa btrim (beda dengan static_wan_ip_holder): ip_address
    # adalah kolom INET, Postgres menormalisasikannya saat simpan
    # sehingga spasi tepi tidak pernah ada, dan btrim(inet) tidak
    # terdefinisi. Perbandingan INET langsung sudah kanonis.
    return await db.scalar(select(Onu.serial_number).where(
        Onu.olt_id == olt_id,
        Onu.id != exclude_id,
        Onu.deleted_at.is_(None),
        Onu.mgmt_ip_mode == "static",
        Onu.ip_address == ip,
        Onu.service_vlan_ids.contains([mgmt_vlan_number])).limit(1))


async def exists_serial(db: AsyncSession, olt_id: int, serial: str,
                        exclude_id: int | None = None) -> bool:
    """Serial sudah dipakai OLT ini? exclude_id = baris yang sedang diproses sendiri
    (authorize ulang / replace): tanpa ini, baris itu memblokir dirinya sendiri."""
    stmt = select(Onu.id).where(Onu.olt_id == olt_id,
                                Onu.serial_number == normalize_serial(serial),
                                Onu.deleted_at.is_(None))
    if exclude_id is not None:
        stmt = stmt.where(Onu.id != exclude_id)
    if await db.scalar(stmt) is not None:
        return True
    # Fallback tahan huruf untuk baris lama berhuruf campuran: tanpa
    # ini authorize/replace bisa membuat duplikat yang hanya beda ejaan.
    stmt = select(Onu.id).where(
        Onu.olt_id == olt_id,
        func.upper(Onu.serial_number) == normalize_serial(serial),
        Onu.deleted_at.is_(None))
    if exclude_id is not None:
        stmt = stmt.where(Onu.id != exclude_id)
    return await db.scalar(stmt) is not None

async def exists_index(db: AsyncSession, pon_port_id: int, onu_index: int,
                       exclude_id: int | None = None) -> bool:
    stmt = select(Onu.id).where(Onu.pon_port_id == pon_port_id, Onu.onu_index == onu_index,
                                Onu.deleted_at.is_(None))
    if exclude_id is not None:
        stmt = stmt.where(Onu.id != exclude_id)
    return await db.scalar(stmt) is not None

async def exists_customer_id(db: AsyncSession, customer_id: str) -> bool:
    stmt = select(Onu.id).where(Onu.customer_id == customer_id, Onu.deleted_at.is_(None))
    return await db.scalar(stmt) is not None


async def exists_customer_id_scoped(db: AsyncSession, customer_id: str,
                                    scope: Scope) -> bool:
    """Varian ber-scope untuk endpoint pengecekan: tanpa ini, siapa pun bisa
    menguji apakah customer_id milik tenant lain sudah dipakai (oracle global).
    Keunikan global customer_id sendiri TIDAK diubah (keputusan produk) — yang
    diubah hanya apa yang terlihat lewat endpoint cek: pemanggil hanya melihat
    baris dalam scope OLT-nya sendiri.
    """
    stmt = scoped(
        select(Onu.id).where(Onu.customer_id == customer_id, Onu.deleted_at.is_(None)),
        Onu.olt_id, scope)
    return await db.scalar(stmt) is not None

def _pending_visible():
    """Predikat "pending yang benar-benar ditawarkan untuk otorisasi".

    Anti-join ke onus: serial yang sudah terdaftar aktif dalam keadaan
    APA PUN (success, configuring, failed, initial) tidak ditawarkan.
    Klik otorisasi untuk serial itu selalu ditolak exists_serial
    (409) tanpa jalan keluar, dan sync_unconfigured menghapus pending
    semacam itu pada scan berikutnya (anti-join-nya tidak membedakan
    config_state) — menampilkannya hanya menawarkan aksi yang pasti
    gagal. Baris failed ditangani dari Configured/Detail ONU
    (resync/hapus), bukan dari Unconfigured.

    Invariant angka: predikat ini dipakai daftar Unconfigured DAN
    hitungan dashboard, dan kedua pemanggilnya (_pending_count_stmt,
    count_pending) sama-sama menyaring OLT aktif yang belum
    soft-delete. Dashboard menghitung dengan _active_scope (OLT
    aktif saja); halaman memakai scope penuh pengguna — saringan
    is_active di kedua pemanggil membuat angkanya tetap sama, karena
    pending milik OLT nonaktif tidak bisa diauthorize (OLT nonaktif
    ditolak jalur otorisasi) dan tidak dipoll lagi.
    """
    registered = select(Onu.id).where(
        Onu.olt_id == UnconfiguredOnu.olt_id,
        # Tahan huruf: pending dan baris terdaftar yang hanya beda
        # ejaan huruf adalah ONU yang sama.
        func.upper(Onu.serial_number) == func.upper(UnconfiguredOnu.serial_number),
        Onu.deleted_at.is_(None),
    ).exists()
    return ~registered


def _pending_count_stmt(olt_id: int | None, scope: Scope):
    """Statement count pending (badge, dashboard, fallback total daftar).

    count() bukan count(id): id PK non-null, hasil sama, index-only
    lebih mudah (alasan sama dengan search di atas). select_from
    eksplisit: count() tanpa kolom tidak memberi tahu SQLAlchemy
    tabel asal untuk join di bawah. Tanpa join PonPort: jalur count
    tidak membaca slot/port, dan join itu memaksa probe PON per
    baris pending pada tiap polling badge. Jalur daftar memakai
    _pending_page_subquery + _pending_rows_stmt (putaran 43)."""
    stmt = (
        select(func.count()).select_from(UnconfiguredOnu)
        .join(Olt, Olt.id == UnconfiguredOnu.olt_id)
        # OLT nonaktif disembunyikan seperti di agregat dashboard
        # (_active_scope): pending-nya tidak bisa diauthorize dan
        # statusnya membeku karena tidak dipoll lagi. Tanpa saringan
        # ini angka Unconfigured dashboard lebih kecil dari isi
        # halaman Unconfigured.
        .where(_pending_visible(), Olt.deleted_at.is_(None),
               Olt.is_active.is_(True))
    )
    if olt_id:
        stmt = stmt.where(UnconfiguredOnu.olt_id == olt_id)
    return scoped(stmt, UnconfiguredOnu.olt_id, scope)


def _pending_page_subquery(olt_id: int | None, scope: Scope,
                           limit: int | None, offset: int,
                           with_total: bool):
    """Subquery halaman pending: id + kunci urut + total window saja.

    Pola yang sama dengan _search_page_subquery (Configured) dan
    subquery halaman Logs: saringan (anti-join _pending_visible,
    OLT aktif belum soft-delete, scope, olt_id) dan urutan
    first_seen_at/id dinilai atas kolom indeks unconfigured_onus
    saja, lalu join tampilan (nama OLT, slot/port PON) hanya
    menyentuh baris halaman lewat PK. Bentuk sebelumnya men-join
    PonPort dan mematerialisasi entitas UnconfiguredOnu untuk
    seluruh himpunan terfilter sebelum LIMIT, dan WindowAgg
    menghalangi LIMIT berhenti lebih awal: sesudah OLT restart
    massal pending bisa ribuan baris padahal halaman yang tampil
    dibatasi limit. Join Olt tetap di subquery karena saringan
    is_active/deleted_at membacanya; yang ditunda ke luar hanya
    kolom tampilannya."""
    cols = [UnconfiguredOnu.id, UnconfiguredOnu.first_seen_at]
    if with_total:
        cols.append(func.count().over().label("total"))
    stmt = (
        select(*cols).select_from(UnconfiguredOnu)
        .join(Olt, Olt.id == UnconfiguredOnu.olt_id)
        .where(_pending_visible(), Olt.deleted_at.is_(None),
               Olt.is_active.is_(True))
        # Tiebreaker id: baris hasil satu scan berbagi first_seen_at
        # yang sama, dan tanpa penentu seri halaman limit/offset bisa
        # menampilkan baris yang sama dua kali atau melewatkannya.
        .order_by(UnconfiguredOnu.first_seen_at, UnconfiguredOnu.id))
    if olt_id:
        stmt = stmt.where(UnconfiguredOnu.olt_id == olt_id)
    stmt = scoped(stmt, UnconfiguredOnu.olt_id, scope)
    if limit is not None:
        stmt = stmt.limit(limit).offset(offset)
    return stmt.subquery()


def _pending_rows_stmt(page_sub, with_total: bool):
    """Baris tampilan pending untuk id di subquery halaman, urutan sama."""
    stmt = (
        select(UnconfiguredOnu, Olt.name, PonPort.slot, PonPort.port)
        .join(page_sub, UnconfiguredOnu.id == page_sub.c.id)
        .join(Olt, Olt.id == UnconfiguredOnu.olt_id)
        .join(PonPort, PonPort.id == UnconfiguredOnu.pon_port_id)
        .order_by(page_sub.c.first_seen_at, UnconfiguredOnu.id))
    if with_total:
        stmt = stmt.add_columns(page_sub.c.total)
    return stmt


async def list_pending(db: AsyncSession, olt_id: int | None, scope: Scope,
                       limit: int | None = None, offset: int = 0) -> list:
    page_sub = _pending_page_subquery(olt_id, scope, limit, offset,
                                      with_total=False)
    return list(await db.execute(_pending_rows_stmt(page_sub, False)))


async def list_pending_with_total(db: AsyncSession, olt_id: int | None,
                                  scope: Scope, limit: int,
                                  offset: int = 0) -> tuple[list, int]:
    """Halaman pending + totalnya dalam satu query (window count).

    Bentuk lama menembak count_pending_filtered sesudah daftarnya:
    anti-join _pending_visible (EXISTS berkorelasi per baris pending)
    dieksekusi dua kali per muat halaman Unconfigured. count() OVER()
    menghitung total atas himpunan terfilter yang sama dalam query
    daftar itu sendiri. Halaman kosong di offset > 0 tidak membawa
    baris window, jadi totalnya jatuh kembali ke query count (kasus
    langka: operator membuka halaman sesudah pending terakhir hilang)."""
    page_sub = _pending_page_subquery(olt_id, scope, limit, offset,
                                      with_total=True)
    rows = list(await db.execute(_pending_rows_stmt(page_sub, True)))
    if rows:
        return [row[:4] for row in rows], int(rows[0][4])
    if offset == 0:
        return [], 0
    return [], await count_pending_filtered(db, olt_id, scope)


async def count_pending_filtered(db: AsyncSession, olt_id: int | None,
                                 scope: Scope) -> int:
    return int(await db.scalar(_pending_count_stmt(olt_id, scope)) or 0)

async def get_pending(db: AsyncSession, olt_id: int, serial: str) -> UnconfiguredOnu | None:
    stmt = select(UnconfiguredOnu).where(
        UnconfiguredOnu.olt_id == olt_id,
        UnconfiguredOnu.serial_number == normalize_serial(serial))
    found = await db.scalar(stmt)
    if found is not None:
        return found
    # Fallback tahan huruf untuk pending lama berhuruf campuran.
    stmt = (select(UnconfiguredOnu).where(
        UnconfiguredOnu.olt_id == olt_id,
        func.upper(UnconfiguredOnu.serial_number) == normalize_serial(serial))
        .order_by(UnconfiguredOnu.last_seen_at.desc()).limit(1))
    return (await db.execute(stmt)).scalars().first()

async def count_pending(db: AsyncSession, scope: Scope) -> int:
    # Predikat yang sama dengan list_pending: sebelumnya hitungan ini
    # menghitung semua baris unconfigured termasuk serial yang sudah
    # terdaftar sukses dan pending milik OLT ter-soft-delete, sehingga
    # angka dashboard lebih besar dari isi halaman Unconfigured.
    # Saringan is_active yang sama dengan _pending_count_stmt: dashboard
    # memanggil ini dengan _active_scope, halaman dengan scope penuh,
    # dan keduanya harus menghasilkan angka yang sama. Satu definisi
    # statement count (_pending_count_stmt) untuk dashboard,
    # badge, dan fallback total daftar: salinan query terpisah di sini
    # sebelumnya bisa menyimpang diam-diam dari daftar.
    return await count_pending_filtered(db, None, scope)

_SIGNAL_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
# Peringkat keburukan status bucket, sama seperti
# onu_service._SIGNAL_STATUS_RANK (status terburuk bucket yang tampil).
_SIGNAL_RANK_CASE = case(
    (OnuSignalHistory.status == "los", 6),
    (OnuSignalHistory.status == "dying_gasp", 5),
    (OnuSignalHistory.status == "power_off", 4),
    (OnuSignalHistory.status == "offline", 3),
    (OnuSignalHistory.status == "online", 1),
    else_=2,
)
_SIGNAL_RANK_STATUS = {1: "online", 2: "unknown", 3: "offline",
                       4: "power_off", 5: "dying_gasp", 6: "los"}


async def signal_history_bucketed(db: AsyncSession, onu_id: int, since: datetime,
                                  bucket) -> list[tuple]:
    """Agregasi histori sinyal per bucket date_bin di SQL, semantik sama
    dengan aggregate_signal_points Python: rata-rata Rx/OLT-Rx hanya dari
    nilai sah (-40 <= dBm < 0) pada baris pengukuran (bukan salinan
    source='status_change', yang menyimpan Rx terakhir sebelum status
    berubah), Tx rata-rata nilai tak-kosong, status terburuk bucket dari
    SEMUA baris termasuk status_change, sample_count jumlah sampel
    mentah. Baris yang menyeberang dari DB sebanding jumlah bucket,
    bukan jumlah sampel. Interval date_bin adalah timedelta (bukan
    string)."""
    not_status_change = or_(OnuSignalHistory.source.is_(None),
                            OnuSignalHistory.source != "status_change")

    def _valid(col):
        return case(((col >= RX_MIN_DBM) & (col < 0) & not_status_change, col))

    bucket_expr = func.date_bin(bucket, OnuSignalHistory.sampled_at, _SIGNAL_EPOCH)
    stmt = (
        select(bucket_expr.label("bucket"),
               func.avg(_valid(OnuSignalHistory.rx_power_dbm)),
               func.avg(OnuSignalHistory.tx_power_dbm),
               func.avg(_valid(OnuSignalHistory.olt_rx_power_dbm)),
               func.max(_SIGNAL_RANK_CASE),
               # count() bukan count(id): id PK non-null, hasil sama,
               # tetapi count(id) memaksa kunjungan heap per baris
               # (indeks INCLUDE tidak memuat id), count() dijawab
               # index-only (pola sama dengan search di atas).
               func.count())
        .where(OnuSignalHistory.onu_id == onu_id,
               OnuSignalHistory.sampled_at >= since)
        .group_by(bucket_expr)
        .order_by(bucket_expr)
    )
    return [
        (start,
         round(float(rx), 2) if rx is not None else None,
         round(float(tx), 2) if tx is not None else None,
         round(float(olt_rx), 2) if olt_rx is not None else None,
         _SIGNAL_RANK_STATUS.get(int(rank), "unknown"),
         int(count))
        for start, rx, tx, olt_rx, rank, count in await db.execute(stmt)
    ]


async def signal_history(db: AsyncSession, onu_id: int, since: datetime) -> list:
    # Hanya kolom yang dibaca SignalPoint dan aggregate_signal_points:
    # entitas penuh ikut menarik id/onu_id per sampel tanpa dibaca, dan
    # kolom-kolom ini persis isi INCLUDE indeks per-ONU sehingga
    # rentang mentah 24h dijawab index-only. Baris hasil mendukung
    # akses atribut per nama kolom seperti entitasnya.
    stmt = (
        select(OnuSignalHistory.sampled_at, OnuSignalHistory.rx_power_dbm,
               OnuSignalHistory.tx_power_dbm, OnuSignalHistory.olt_rx_power_dbm,
               OnuSignalHistory.status, OnuSignalHistory.source)
        .where(OnuSignalHistory.onu_id == onu_id, OnuSignalHistory.sampled_at >= since)
        .order_by(OnuSignalHistory.sampled_at, OnuSignalHistory.id)
    )
    return list(await db.execute(stmt))

async def logs(db: AsyncSession, onu_id: int, limit: int) -> list:
    # Daftar log per ONU tidak membawa raw_command/raw_output: panel
    # "Log aksi terakhir" hanya membaca aksi/waktu/hasil dan menautkan
    # ke halaman Logs, jadi transkrip CLI utuh per baris (sampai 500
    # baris) hanya membebani payload. Teks utuh diambil per id lewat
    # GET /api/logs/{id}; baris daftar cukup membawa penanda has_raw.
    has_raw = or_(
        func.coalesce(func.length(ActivityLog.raw_command), 0) > 0,
        func.coalesce(func.length(ActivityLog.raw_output), 0) > 0,
    ).label("has_raw")
    stmt = (
        select(ActivityLog, User.username, has_raw)
        # Hanya kolom OnuLog: JSONB before/after dan ip/user_agent
        # tidak dibaca baris log per-ONU (alasan sama dengan _base
        # activity_log_repo).
        .options(load_only(
            ActivityLog.created_at, ActivityLog.action, ActivityLog.success,
            ActivityLog.job_id))
        .outerjoin(User, User.id == ActivityLog.user_id)
        .where(ActivityLog.onu_id == onu_id)
        .order_by(ActivityLog.created_at.desc(), ActivityLog.id.desc())
        .limit(limit)
    )
    return list(await db.execute(stmt))

def _signal_bucket_case():
    """CASE bucket sinyal — pakai bucket_filter() dari core.signal, jangan
    tulis ulang batas dBm di sini. Urutan sama dengan rx_bucket():
    los, critical, weak, fair, good."""
    return case(
        (bucket_filter(Onu.rx_power_dbm, "los"), "los"),
        (bucket_filter(Onu.rx_power_dbm, "critical"), "critical"),
        (bucket_filter(Onu.rx_power_dbm, "weak"), "weak"),
        (bucket_filter(Onu.rx_power_dbm, "fair"), "fair"),
        else_="good",
    )


def _attention_kind(status: str, bucket: str) -> str | None:
    """Jenis perhatian dari pasangan (status, bucket), None bila bukan
    perhatian. Cermin persis kind_case + attention_where di
    attention_onus: status los/offline/dying_gasp/power_off menang atas
    bucket, lalu bucket critical, lalu weak. Pasangan lain (mis. online
    berbucket los karena Rx kosong) bukan perhatian."""
    if status == "los":
        return "los"
    if status == "offline":
        return "down"
    if status in ("dying_gasp", "power_off"):
        return "powerdown"
    if bucket == "critical":
        return "critical"
    if bucket == "weak":
        return "weak"
    return None


async def count_status_signal_attention(
        db: AsyncSession, scope: Scope
) -> tuple[dict[str, int], dict[str, int], dict[str, int]]:
    """Hitungan status, bucket sinyal, DAN jenis perhatian Dashboard
    dalam satu scan.

    Satu GROUP BY (status, bucket_case) atas himpunan ter-scope yang
    sama, lalu ketiga dict diturunkan di Python: jenis perhatian
    deterministik dari pasangan (status, bucket) yang sama
    (_attention_kind), jadi query GROUP BY kind terpisah di
    attention_onus adalah scan kedua atas himpunan yang sama persis.
    Agregasi tetap di SQL, bukan menarik semua rx_power_dbm ke Python:
    dashboard adalah jalur panas dan jumlah ONU hanya tumbuh."""
    bucket_case = _signal_bucket_case()
    stmt = scoped(
        select(Onu.status, bucket_case, func.count())
        .where(Onu.deleted_at.is_(None))
        .group_by(Onu.status, bucket_case),
        Onu.olt_id, scope)
    by_status: dict[str, int] = {}
    by_signal = {b: 0 for b in BUCKETS}
    by_kind: dict[str, int] = {}
    for status, bucket, n in await db.execute(stmt):
        by_status[status] = by_status.get(status, 0) + n
        by_signal[bucket] += n
        kind = _attention_kind(status, bucket)
        if kind is not None:
            by_kind[kind] = by_kind.get(kind, 0) + n
    return by_status, by_signal, by_kind


async def dashboard_counts_by_olt(db: AsyncSession, scope: Scope) -> list[tuple]:
    """Baris GROUP BY (olt_id, status, bucket) untuk Dashboard.

    Satu pemindaian onus melayani dua konsumen yang sebelumnya
    memindai himpunan yang sama dua kali per muat dashboard:
    hitungan global status/sinyal/perhatian (count_status_signal_
    attention, cakupan OLT aktif) dan hitungan per OLT pada baris
    OLT dashboard (list_rows: total/online/los per OLT, cakupan
    penuh termasuk OLT nonaktif). Pengelompokan per OLT membuat
    keduanya turunan murni dari baris yang sama: global adalah
    jumlah baris ber-OLT aktif, per-OLT adalah jumlah per olt_id.
    Indeks parsial (olt_id, status, rx_power_dbm) INCLUDE id
    melayani pengelompokan ini secara index-only (bucket diturunkan
    dari rx_power_dbm). Baris hasil: (olt_id, status, bucket, n)."""
    bucket_case = _signal_bucket_case()
    stmt = scoped(
        select(Onu.olt_id, Onu.status, bucket_case, func.count())
        .where(Onu.deleted_at.is_(None))
        .group_by(Onu.olt_id, Onu.status, bucket_case),
        Onu.olt_id, scope)
    return [(int(olt_id), status, bucket, int(n))
            for olt_id, status, bucket, n in await db.execute(stmt)]


def per_olt_onu_counts(rows: list[tuple]) -> dict[int, tuple[int, int, int]]:
    """(total, online, los) per OLT dari baris dashboard_counts_by_olt.

    Cermin persis agregat list_rows lama: total = count ONU aktif
    OLT itu, online/los = count berfilter status yang sama."""
    per_olt: dict[int, tuple[int, int, int]] = {}
    for olt_id, status, _bucket, n in rows:
        total, online, los = per_olt.get(olt_id, (0, 0, 0))
        per_olt[olt_id] = (
            total + n,
            online + (n if status == "online" else 0),
            los + (n if status == "los" else 0),
        )
    return per_olt


def active_dashboard_counts(rows: list[tuple], active_ids) -> tuple[dict, dict, dict]:
    """(by_status, by_signal, by_kind) global dari baris per-OLT,
    hanya OLT aktif.

    Cermin persis count_status_signal_attention atas cakupan
    _active_scope: OLT nonaktif/terhapus tidak menyumbang agregat
    (status tersimpannya membeku), dan jenis perhatian diturunkan
    _attention_kind dari pasangan (status, bucket) yang sama."""
    by_status: dict[str, int] = {}
    by_signal = {b: 0 for b in BUCKETS}
    by_kind: dict[str, int] = {}
    for olt_id, status, bucket, n in rows:
        if olt_id not in active_ids:
            continue
        by_status[status] = by_status.get(status, 0) + n
        by_signal[bucket] += n
        kind = _attention_kind(status, bucket)
        if kind is not None:
            by_kind[kind] = by_kind.get(kind, 0) + n
    return by_status, by_signal, by_kind


async def count_status_and_signal(
        db: AsyncSession, scope: Scope) -> tuple[dict[str, int], dict[str, int]]:
    by_status, by_signal, _ = await count_status_signal_attention(db, scope)
    return by_status, by_signal


async def count_by_status(db: AsyncSession, scope: Scope) -> dict[str, int]:
    by_status, _ = await count_status_and_signal(db, scope)
    return by_status


async def count_by_signal(db: AsyncSession, scope: Scope) -> dict[str, int]:
    """Baris bucket sinyal Dashboard (PRD 3.4.2). Delegasi ke hitungan
    gabungan supaya definisi bucket hanya hidup di satu query."""
    _, by_signal = await count_status_and_signal(db, scope)
    return by_signal

async def attention_onus(db: AsyncSession, scope: Scope, limit: int = 8,
                         by_kind: dict[str, int] | None = None) -> tuple[list[dict], int, dict[str, int]]:
    """ONU paling perlu perhatian: LOS lebih dulu, lalu Down, PowerDown,
    Rx kritis, Rx lemah (urutan prototipe putaran 17 supaya Down dan
    PowerDown tidak tenggelam di bawah Rx lemah). Batas bucket dari
    core.signal (satu sumber). Mengembalikan (baris terbatas, total
    semua ONU yang memenuhi syarat, hitungan per jenis) supaya UI bisa
    menyatakan "menampilkan X dari N" beserta rinciannya (tidak online
    berbanding sinyal lemah/kritis) alih-alih memotong diam-diam."""

    # Peringkat dan hitungan per jenis dihitung di SQL, bukan dengan
    # menarik semua baris perhatian ke Python lalu mengurutkan/memotong:
    # saat satu OLT mati, himpunan perhatian bisa sebesar seluruh ONU,
    # padahal UI hanya menampilkan `limit` baris teratas. Urutan peringkat
    # sama seperti sebelumnya (los, offline, dying/power, critical, weak),
    # dengan Onu.id sebagai penentu seri yang deterministik (sebelumnya
    # seri mengikuti urutan DB yang tidak terdefinisi).
    attention_where = or_(
        Onu.status == "los",
        bucket_filter(Onu.rx_power_dbm, "weak"),
        bucket_filter(Onu.rx_power_dbm, "critical"),
        Onu.status.in_(ATTENTION_DOWN_STATUSES),
    )
    rank_case = case(
        (Onu.status == "los", 0),
        (Onu.status == "offline", 1),
        (Onu.status.in_(("dying_gasp", "power_off")), 2),
        (bucket_filter(Onu.rx_power_dbm, "critical"), 3),
        (bucket_filter(Onu.rx_power_dbm, "weak"), 4),
        else_=5,
    )
    kind_case = case(
        (Onu.status == "los", "los"),
        (Onu.status == "offline", "down"),
        (Onu.status.in_(("dying_gasp", "power_off")), "powerdown"),
        (bucket_filter(Onu.rx_power_dbm, "critical"), "critical"),
        (bucket_filter(Onu.rx_power_dbm, "weak"), "weak"),
        else_="down",
    )
    # Halaman perhatian dipilih dulu sebagai subquery atas onus saja
    # (putaran 69, pola subquery halaman yang sama dengan search,
    # Logs, pending, dan jobs): peringkat, saringan perhatian, dan
    # LIMIT dinilai atas kolom onus, lalu nama OLT dan slot/port PON
    # hanya di-join untuk <= limit baris teratas lewat PK. Bentuk
    # lama men-join kedua tabel tampilan ke seluruh himpunan
    # perhatian sebelum LIMIT bisa berhenti: saat satu OLT mati
    # himpunan itu sebesar armada, dan dashboard membayar join +
    # sortir baris lebar untuk menampilkan 8 baris. Urutan dan
    # isi baris sama persis: join PK FK selalu menemukan barisnya,
    # dan urutan akhir diulang atas kolom halaman (peringkat, rx
    # nulls last, id).
    #
    # Subquery halaman hanya membawa (id, peringkat, rx) (putaran
    # 78 E): ketiganya hidup di indeks parsial
    # ix_onus_olt_status_rx_active (olt_id, status, rx INCLUDE id),
    # jadi pemindaian + sortir himpunan perhatian bisa index-only
    # tanpa kunjungan heap per baris perhatian. Kolom tampilan
    # (serial, nama, admin_state, sebab turun) baru dibaca lewat
    # join PK untuk <= limit baris halaman di query luar; bentuk
    # sebelumnya memilih sebelas kolom tampilan di subquery,
    # sehingga heap disentuh untuk seluruh himpunan perhatian
    # sebelum LIMIT sempat berhenti.
    page = scoped(
        select(Onu.id, rank_case.label("rank"),
               Onu.rx_power_dbm.label("rx"))
        .where(Onu.deleted_at.is_(None))
        .where(attention_where)
        .order_by(rank_case, Onu.rx_power_dbm.asc().nulls_last(), Onu.id)
        .limit(limit),
        Onu.olt_id, scope).subquery()
    stmt = (
        select(Onu.id, Onu.serial_number, Onu.customer_name,
               Onu.name, Onu.status, Onu.admin_state,
               Onu.rx_power_dbm, Onu.last_down_reason,
               Onu.last_down_at, Olt.name, PonPort.slot, PonPort.port,
               kind_case.label("kind"))
        .join(page, Onu.id == page.c.id)
        .join(Olt, Olt.id == Onu.olt_id)
        .join(PonPort, PonPort.id == Onu.pon_port_id)
        .order_by(page.c.rank, page.c.rx.asc().nulls_last(),
                  page.c.id)
    )
    rows = list(await db.execute(stmt))

    # by_kind boleh dipasok pemanggil dari count_status_signal_attention
    # (scan yang sama dengan hitungan status/sinyal dashboard): query
    # GROUP BY kind di bawah adalah scan kedua atas himpunan perhatian
    # yang sama, jadi dashboard melewatkannya. Tanpa pasokan, hitung
    # sendiri seperti sebelumnya.
    if by_kind is None:
        kind_stmt = scoped(
            select(kind_case, func.count())
            .where(Onu.deleted_at.is_(None))
            .where(attention_where)
            .group_by(kind_case),
            Onu.olt_id, scope)
        by_kind = {kind: n for kind, n in await db.execute(kind_stmt)}

    out = []
    for r in rows:
        (onu_id, sn, cust, name, status, admin_state, rx, reason, down_at,
         olt_name, slot, port, kind) = r
        out.append({
            "onu_id": onu_id, "serial_number": sn,
            "customer_name": cust or name, "status": status,
            # admin_state ikut supaya UI melabeli ONU nonaktif admin
            # sebagai Nonaktif, sama seperti daftar ONU lain.
            "admin_state": admin_state, "kind": kind,
            "rx_power_dbm": float(rx) if rx is not None else None, "last_down_reason": reason,
            "last_down_at": down_at.isoformat() if down_at else None,
            "olt_name": olt_name, "slot": slot, "port": port,
        })
    return out, sum(by_kind.values()), by_kind


def _global_or_scoped(stmt: Select, col, olt_id: int | None, scope: Scope) -> Select:
    """Rows with olt_id NULL are global; per-OLT rows follow the OLT scope.

    Baris zombie (OLT pemilik sudah soft-delete) tidak pernah tampil:
    scope_olt_ids tidak memfilter deleted_at, jadi tanpa saringan ini
    daftar VLAN/speed profile memuat baris OLT terhapus yang tidak bisa
    diubah lewat jalur aktif. Pembersihannya lewat jalur hapus cleanup
    di service masing-masing."""
    stmt = stmt.outerjoin(Olt, col == Olt.id).where(
        or_(col.is_(None), Olt.deleted_at.is_(None)))
    if olt_id:
        stmt = stmt.where(or_(col == olt_id, col.is_(None)))
    if scope is not None:
        stmt = stmt.where(or_(col.is_(None), col.in_(scope)))
    return stmt

async def list_vlans(db: AsyncSession, olt_id: int | None, scope: Scope,
                     include_inactive: bool = False) -> list[Vlan]:
    stmt = select(Vlan).order_by(Vlan.vlan_id)
    if not include_inactive:
        stmt = stmt.where(Vlan.is_active.is_(True))
    stmt = _global_or_scoped(stmt, Vlan.olt_id, olt_id, scope)
    return list((await db.execute(stmt)).scalars().all())

async def list_speed_profiles(db: AsyncSession, olt_id: int | None,
                              scope: Scope) -> list[SpeedProfile]:
    stmt = select(SpeedProfile).where(SpeedProfile.is_active.is_(True)).order_by(SpeedProfile.name)
    stmt = _global_or_scoped(stmt, SpeedProfile.olt_id, olt_id, scope)
    return list((await db.execute(stmt)).scalars().all())
