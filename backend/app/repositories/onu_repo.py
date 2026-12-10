"""Pure queries for onus / unconfigured_onus / onu logs (PRD repository convention)."""

from datetime import UTC, datetime
from typing import NamedTuple

from sqlalchemy import Float, Select, String, case, cast, func, literal, or_, select, text, true
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased, load_only

from app.core.exceptions import ValidationAppError
from app.core.like import like_contains
from app.core.rbac import Scope, scoped
from app.core.serial import normalize_serial
from app.core.signal import RX_MIN_DBM, SIGNAL_RANK_STATUS, SIGNAL_WARN_DEFAULT_DBM, BUCKETS, bucket_filter, finite_case, signal_status_rank_case, signal_warn_dbm_value, valid_rx_dbm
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
from app.schemas.onu import DEFAULT_ONU_MODE, DEFAULT_WAN_MODE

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


def _list_onu_columns():
    """Kolom tuple baris daftar + alias profilnya, satu definisi
    untuk _onu_rows(list_only) dan statement CTE pencarian
    (_search_rows_cte_stmt): bentuk tuple yang di-unpack _row
    tidak boleh menyimpang antar kedua jalur itu."""
    DownProfile = aliased(SpeedProfile)
    UpProfile = aliased(SpeedProfile)
    columns = (Onu, Olt.name, PonPort.slot, PonPort.port, DownProfile.name,
               UpProfile.name, Vlan.vlan_id, Zone.name, Splitter.name,
               literal(None, type_=String), literal(None, type_=String),
               DownProfile.speed_kbps, UpProfile.speed_kbps,
               Olt.status, Olt.last_sync_at,
               literal(None, type_=String))
    return columns, DownProfile, UpProfile


def _onu_rows(list_only: bool = False) -> Select:
    DownProfile = aliased(SpeedProfile)
    UpProfile = aliased(SpeedProfile)
    if list_only:
        # Baris daftar (OnuRow) tidak membawa preset_name,
        # registered_by_name, maupun tr069_profile_name: ketiga
        # outerjoin PK itu (preset, user pendaftar, profil TR-069)
        # hanya melayani Detail ONU. Jalur daftar dan ekspor CSV
        # (sampai 50.000 baris) membuang ketiga join itu dan
        # mengisi posisinya dengan literal None supaya bentuk
        # tuple baris yang di-unpack _row tidak berubah (putaran
        # 111 E). Status/sinkron OLT tetap dibaca dari join Olt
        # yang memang ada untuk nama OLT.
        columns, DownProfile, UpProfile = _list_onu_columns()
        stmt = (
            select(*columns)
            .join(Olt, Olt.id == Onu.olt_id)
            .join(PonPort, PonPort.id == Onu.pon_port_id)
            .outerjoin(DownProfile, DownProfile.id == Onu.download_speed_profile_id)
            .outerjoin(UpProfile, UpProfile.id == Onu.upload_speed_profile_id)
            .outerjoin(Vlan, Vlan.id == Onu.vlan_id)
            .outerjoin(Zone, Zone.id == Onu.zone_id)
            .outerjoin(Splitter, Splitter.id == Onu.splitter_id)
            .where(Onu.deleted_at.is_(None))
            .options(load_only(*_LIST_ONU_COLUMNS))
        )
        return stmt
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
    # is not None, bukan truthiness (putaran 196): id tunggal 0
    # dari pemanggil repository langsung sebelumnya dilewati
    # diam-diam sehingga filter yang diminta tidak diterapkan.
    if single is not None:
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
    # Jangkar \A..\Z (putaran 262, cermin _CANONICAL_DBM_TEXT di
    # core.signal): $ cocok sebelum newline penutup, sehingga
    # teks "-25\n" lolos sebagai angka sah di satu sisi saja.
    # Penjaga panjang (putaran 265, pola cast epoch zombie
    # B262-2): teks kanonis ratusan digit lolos regex lalu cast
    # float8 melempar out of range sebelum cek domain -40..0
    # sempat menilai; ambang sah tidak pernah melewati 32
    # karakter, dan sisi Python jatuh ke default untuk nilai
    # yang sama lewat safe_float.
    parsed = case(
        ((func.length(raw) <= 32)
         & raw.op("~")(r"\A-?[0-9]+(\.[0-9]+)?\Z"), cast(raw, Float)),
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
                   config_methods=None, tr069_profile_ids=None, wan_modes=None,
                   onu_modes=None, admin_states=None, pon_port_ids=None,
                   mgmt_ip=None, wan_remote=None,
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
    elif olt_id is not None:
        stmt = stmt.where(Onu.olt_id == olt_id)
    if pon_port_ids:
        stmt = stmt.where(Onu.pon_port_id.in_(pon_port_ids))
    elif pon_port_id is not None:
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
    # Filter layanan dan akses (perintah pemilik 2026-12-09):
    # metode konfigurasi, profil TR-069, mode WAN/ONU, status
    # admin, keberadaan IP manajemen, dan akses remote WAN.
    # Nilai sudah divalidasi tertutup di service; "none" pada
    # kolom nullable berarti belum terisi, pola yang sama
    # dengan filter master.
    if config_methods:
        stmt = stmt.where(Onu.config_method.in_(config_methods))
    cond = _multi_id_condition(Onu.tr069_profile_id, tr069_profile_ids, None)
    if cond is not None:
        stmt = stmt.where(cond)
    # Mode WAN/ONU kolom NULL tampil sebagai default efektif
    # pemilik (webpage/routing, DECISIONS.md) di Detail ONU, jadi
    # filter nilai default itu wajib mencakup NULL: menyaring
    # kolom mentah saja melewatkan semua ONU yang mode efektifnya
    # persis nilai yang dipilih operator. "none" tetap berarti
    # belum terisi. admin_state tidak punya default efektif.
    # Kosong pada kolom mode teks juga berbentuk "" (putaran 220):
    # _apply_mode_defaults Detail ONU membaca None DAN "" sebagai
    # default yang sama, dan filter tipe ONU "none" di atas sudah
    # mencakup "" — filter mode yang hanya IS NULL melewatkan
    # baris "" dari filter default maupun "none". admin_state
    # kolom ENUM, perbandingan "" di sana meledak 22P02, jadi
    # bentuk kosongnya tetap IS NULL saja.
    for column, values, default, empty_str in (
            (Onu.wan_mode, wan_modes, DEFAULT_WAN_MODE, True),
            (Onu.onu_mode, onu_modes, DEFAULT_ONU_MODE, True),
            (Onu.admin_state, admin_states, None, False)):
        if not values:
            continue
        real = [v for v in values if str(v).lower() != "none"]
        conds = []
        if real:
            conds.append(column.in_(real))
        if default in real or any(str(v).lower() == "none" for v in values):
            conds.append(or_(column.is_(None), column == "")
                         if empty_str else column.is_(None))
        if conds:
            stmt = stmt.where(or_(*conds))
    if mgmt_ip:
        # ip_address bertipe INET: keberadaan cukup IS NOT NULL,
        # tidak ada bentuk string kosong untuk dibandingkan.
        conds = []
        if "present" in mgmt_ip:
            conds.append(Onu.ip_address.is_not(None))
        if "none" in mgmt_ip:
            conds.append(Onu.ip_address.is_(None))
        if conds:
            stmt = stmt.where(or_(*conds))
    if wan_remote:
        conds = []
        if "active" in wan_remote:
            conds.append(Onu.wan_remote_access.is_(True))
        if "inactive" in wan_remote:
            conds.append(Onu.wan_remote_access.is_(False))
        if conds:
            stmt = stmt.where(or_(*conds))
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

def _search_order(sort: str):
    """(kolom sortir, ekspresi urutan) pencarian ONU, satu definisi
    untuk CTE halaman daftar dan ekspor."""
    column = SORT_COLUMNS[sort.lstrip("-")]
    order = column.desc().nulls_last() if sort.startswith("-") else column.asc().nulls_last()
    return column, order


def _full_search_filters(filters: dict) -> dict:
    """Dict filter lengkap untuk _apply_filters: pemanggil ekspor
    boleh memberi dict parsial, kunci yang hilang berarti "tanpa
    filter" (enam kunci pertama wajib ada untuk _apply_filters)."""
    full_filters = dict(q=None, olt_id=None, pon_port_id=None, state=None,
                        download_speed_profile_id=None,
                        upload_speed_profile_id=None)
    full_filters.update(filters)
    return full_filters


def _search_page_cte(scope: Scope, filters: dict, sort: str,
                     offset: int, limit: int | None):
    """CTE halaman pencarian ONU: id + kunci sortir, berhenti di
    LIMIT halaman.

    Bentuk window lama (count() OVER() di subquery halaman)
    memaksa WindowAgg membaca seluruh himpunan terfilter sebelum
    LIMIT bisa berhenti: terukur produksi 2026-12-08, halaman
    bawaan Configured (sortir serial, 50 dari 2.563 ONU)
    40,1 ms, padahal halaman itu sendiri berhenti pada 51 baris
    indeks dalam 0,3 ms. CTE ini berhenti di LIMIT seperti CTE
    halaman list_jobs_with_total (putaran 117 E); totalnya
    dihitung CTE total terpisah dalam statement yang sama."""
    column, order = _search_order(sort)
    page_stmt = scoped(_apply_filters(
        select(Onu.id, column.label("sort_key"))
        .select_from(Onu).where(Onu.deleted_at.is_(None)),
        **_full_search_filters(filters)), Onu.olt_id, scope).order_by(order, Onu.id)
    if limit is not None:
        page_stmt = page_stmt.offset(offset).limit(limit)
    return page_stmt.cte("page")


def _search_total_cte(scope: Scope, filters: dict):
    """CTE total pencarian ONU: count() atas filter yang sama
    dengan CTE halaman, dalam statement yang sama sehingga total
    dan halaman berasal dari snapshot yang sama. count() bukan
    count(id): PK non-null, hasil sama, index-only lebih mudah
    (alasan yang sama dengan hitungan cadangan bentuk lama)."""
    return scoped(_apply_filters(
        select(func.count().label("n")).select_from(Onu)
        .where(Onu.deleted_at.is_(None)),
        **_full_search_filters(filters)), Onu.olt_id, scope).cte("total")


def _search_filtered_cte(scope: Scope, filters: dict, sort: str):
    """Himpunan terfilter pencarian q (id + kunci sortir) sebagai
    CTE MATERIALIZED: saringan ILIKE delapan kolom trigram
    dinilai SEKALI, lalu CTE halaman dan CTE total sama-sama
    membaca hasil materialisasi itu (putaran 243 E, pola
    _pending_filtered_cte putaran 159).

    Tanpa materialisasi, CTE halaman dan CTE total masing-masing
    menilai OR delapan ILIKE '%...%' atas delapan indeks GIN
    trigram: dua BitmapOr penuh per muat Configured ber-q,
    padahal halaman ber-q memang tidak bisa berhenti dini di
    LIMIT lewat urutan indeks (hasil bitmap tetap harus
    diurutkan), jadi tidak ada keuntungan berhenti-dini yang
    hilang. Materialisasi membayar saringan sekali atas baris
    sempit (id + kunci sortir); halaman mengurutkan himpunan
    hasil saringan itu dan total menghitungnya. Jalur tanpa q
    tidak memakai bentuk ini: halaman bawaan berhenti pada
    ~51 baris indeks urutan serial (terukur putaran 150) dan
    materialisasi justru memaksa seluruh himpunan terfilter
    dibaca sebelum LIMIT bisa berhenti."""
    column, _order = _search_order(sort)
    return scoped(_apply_filters(
        select(Onu.id, column.label("sort_key"))
        .select_from(Onu).where(Onu.deleted_at.is_(None)),
        **_full_search_filters(filters)), Onu.olt_id, scope).cte(
            "filtered").prefix_with("MATERIALIZED", dialect="postgresql")


def _search_ctes(scope: Scope, filters: dict, sort: str,
                 offset: int, limit: int | None):
    """(CTE halaman, CTE total) pencarian ONU satu definisi
    untuk daftar dan ekspor: ber-q lewat himpunan terfilter
    termaterialisasi (saringan dinilai sekali), tanpa q lewat
    CTE halaman berhenti-di-LIMIT dan CTE total terpisah
    seperti sebelumnya. Bentuk kolom halaman (id, sort_key)
    dan total (n) sama pada kedua jalur, jadi
    _search_rows_cte_stmt/_export_rows_stmt tidak berubah."""
    if not filters.get("q"):
        return (_search_page_cte(scope, filters, sort, offset, limit),
                _search_total_cte(scope, filters))
    filtered_cte = _search_filtered_cte(scope, filters, sort)
    _column, order = _search_order(sort)
    page_order = (filtered_cte.c.sort_key.desc().nulls_last()
                  if sort.startswith("-")
                  else filtered_cte.c.sort_key.asc().nulls_last())
    page_stmt = (select(filtered_cte.c.id, filtered_cte.c.sort_key)
                 .order_by(page_order, filtered_cte.c.id))
    if limit is not None:
        page_stmt = page_stmt.offset(offset).limit(limit)
    total_cte = (select(func.count().label("n"))
                 .select_from(filtered_cte).cte("total"))
    return page_stmt.cte("page"), total_cte


def _search_rows_cte_stmt(page_cte, total_cte, sort: str):
    """Baris tampilan halaman CTE + totalnya dalam satu statement.

    Pola list_jobs_with_total: LEFT JOIN dari CTE total membuat
    halaman kosong pada offset berapa pun tetap membawa totalnya
    (satu baris ber-Onu NULL), jadi tidak ada hitungan cadangan
    terpisah dan filter tidak dinilai kedua kalinya di statement
    lain. Join tampilan Olt/PonPort menjadi outerjoin: untuk
    baris ONU nyata keduanya selalu menemukan baris FK-nya
    (OLT/PON tidak pernah hard-delete selagi ONU menunjuknya),
    jadi isinya sama dengan join dalam _onu_rows; outerjoin
    hanya menjaga baris total ber-Onu NULL tidak terbuang.
    Saringan deleted_at hidup di CTE halaman, bukan di sini."""
    columns, DownProfile, UpProfile = _list_onu_columns()
    page_order = (page_cte.c.sort_key.desc().nulls_last()
                  if sort.startswith("-") else page_cte.c.sort_key.asc().nulls_last())
    return (
        select(*columns, total_cte.c.n)
        .select_from(total_cte)
        .outerjoin(page_cte, true())
        .outerjoin(Onu, Onu.id == page_cte.c.id)
        .outerjoin(Olt, Olt.id == Onu.olt_id)
        .outerjoin(PonPort, PonPort.id == Onu.pon_port_id)
        .outerjoin(DownProfile, DownProfile.id == Onu.download_speed_profile_id)
        .outerjoin(UpProfile, UpProfile.id == Onu.upload_speed_profile_id)
        .outerjoin(Vlan, Vlan.id == Onu.vlan_id)
        .outerjoin(Zone, Zone.id == Onu.zone_id)
        .outerjoin(Splitter, Splitter.id == Onu.splitter_id)
        .options(load_only(*_LIST_ONU_COLUMNS))
        .order_by(page_order, page_cte.c.id))


def _export_rows_stmt(page_cte, total_cte, sort: str):
    """Baris ekspor CSV: hanya kolom yang benar-benar ditulis berkas.

    Bentuk lama memakai baris daftar (_onu_rows list_only): entitas
    Onu terhidrasi per baris (identity map + load_only 17 kolom)
    ditambah kbps profil, status dan sinkron OLT yang tidak pernah
    masuk CSV, lalu service membangun OnuRow penuh per baris hanya
    untuk membaca 20 kolom CSV (terukur lokal putaran 114: 192 ms
    serialisasi per 5.000 baris, sekitar 1,9 detik CPU per ekspor
    50.000 baris sebelum byte pertama partisi berikutnya). Statement
    ini memilih kolom polos urutan CSV + description (fallback nama
    zone/splitter di service, definisi yang sama dengan _row) tanpa
    hidrasi entitas; join tampilannya sama dengan jalur daftar
    (profil/VLAN/zone/splitter outer per PK) sehingga baris dan
    urutannya identik. Urutan kolom tuple: serial, name,
    customer_id, customer_name, olt_name, slot, port, onu_index,
    onu_type, status, admin_state, rx, olt_rx, download profile,
    upload profile, vlan_number, zone_name, splitter_name,
    last_seen_at, last_down_reason, description, total.

    Halaman + totalnya CTE yang sama dengan search() (putaran
    222 E): bentuk window count() OVER() lama adalah pemakai
    window terakhir di repository dan memaksa WindowAgg membaca
    seluruh himpunan terfilter sebelum baris pertama bisa
    mengalir, jadi stream/yield_per tidak pernah benar-benar
    mengalir dan LIMIT tidak menghentikan pemindaian indeks
    terurut lebih awal. LEFT JOIN dari CTE total membuat ekspor
    kosong tetap membawa totalnya (satu baris ber-Onu NULL);
    join Olt/PonPort menjadi outerjoin seperti
    _search_rows_cte_stmt karena untuk baris ONU nyata keduanya
    selalu menemukan baris FK-nya. Saringan deleted_at hidup di
    CTE halaman, bukan di sini."""
    DownProfile = aliased(SpeedProfile)
    UpProfile = aliased(SpeedProfile)
    page_order = (page_cte.c.sort_key.desc().nulls_last()
                  if sort.startswith("-") else page_cte.c.sort_key.asc().nulls_last())
    return (
        select(Onu.serial_number, Onu.name, Onu.customer_id,
               Onu.customer_name, Olt.name, PonPort.slot, PonPort.port,
               Onu.onu_index, Onu.onu_type, Onu.status, Onu.admin_state,
               Onu.rx_power_dbm, Onu.olt_rx_power_dbm, DownProfile.name,
               UpProfile.name, Vlan.vlan_id, Zone.name, Splitter.name,
               Onu.last_seen_at, Onu.last_down_reason, Onu.description,
               total_cte.c.n)
        .select_from(total_cte)
        .outerjoin(page_cte, true())
        .outerjoin(Onu, Onu.id == page_cte.c.id)
        .outerjoin(Olt, Olt.id == Onu.olt_id)
        .outerjoin(PonPort, PonPort.id == Onu.pon_port_id)
        .outerjoin(DownProfile, DownProfile.id == Onu.download_speed_profile_id)
        .outerjoin(UpProfile, UpProfile.id == Onu.upload_speed_profile_id)
        .outerjoin(Vlan, Vlan.id == Onu.vlan_id)
        .outerjoin(Zone, Zone.id == Onu.zone_id)
        .outerjoin(Splitter, Splitter.id == Onu.splitter_id)
        .order_by(page_order, page_cte.c.id))


def _export_stmt(scope: Scope, filters: dict, sort: str, limit: int,
                 chunk_size: int):
    """Statement ekspor CSV: CTE halaman+total yang sama dengan
    search(), dibatasi limit baris, di-stream per chunk_size
    baris (yield_per) supaya 50.000 baris tidak pernah
    dimaterialisasi sekaligus."""
    page_cte, total_cte = _search_ctes(scope, filters, sort, 0, limit)
    return _export_rows_stmt(page_cte, total_cte, sort).execution_options(
        yield_per=chunk_size)


async def search_export(db: AsyncSession, scope: Scope, *, sort: str,
                        limit: int, chunk_size: int, filters: dict):
    """Ekspor CSV sebagai aliran partisi (baris, total).

    Satu statement CTE halaman+total yang sama seperti search():
    total hasil filter terbaca dari partisi pertama, baris berikutnya
    mengalir per chunk_size lewat cursor server (db.stream), jadi
    puncak memori API sebesar satu partisi, bukan seluruh hasil.
    Hasil kosong menghasilkan satu partisi ([], 0): baris total
    ber-Onu NULL dari LEFT JOIN CTE total membawa totalnya tanpa
    menjadi baris CSV semu."""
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
            yield ([row[:-1] for row in partition if row[0] is not None],
                   int(partition[0][-1] or 0))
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
                 onu_types=None, config_methods=None, tr069_profile_ids=None,
                 wan_modes=None, onu_modes=None, admin_states=None,
                 pon_port_ids=None, mgmt_ip=None, wan_remote=None) -> tuple[list, int]:
    filters = dict(q=q, olt_id=olt_id, pon_port_id=pon_port_id, state=state,
                   download_speed_profile_id=download_speed_profile_id,
                   upload_speed_profile_id=upload_speed_profile_id,
                   rx_warn_dbm=rx_warn_dbm, signal=signal,
                   status=status, vlan_id=vlan_id, zone_id=zone_id, splitter_id=splitter_id,
                   onu_type=onu_type, olt_ids=olt_ids, vlan_ids=vlan_ids, zone_ids=zone_ids,
                   splitter_ids=splitter_ids,
                   download_speed_profile_ids=download_speed_profile_ids,
                   upload_speed_profile_ids=upload_speed_profile_ids, onu_types=onu_types,
                   config_methods=config_methods,
                   tr069_profile_ids=tr069_profile_ids, wan_modes=wan_modes,
                   onu_modes=onu_modes, admin_states=admin_states,
                   pon_port_ids=pon_port_ids, mgmt_ip=mgmt_ip,
                   wan_remote=wan_remote)
    if state == "rx_warn":
        filters["rx_warn_thresholds"] = await _rx_warn_thresholds(db, scope)
    # Halaman + totalnya dalam satu statement CTE (pola
    # list_jobs_with_total putaran 117 E): CTE halaman berhenti
    # di LIMIT dan CTE total menghitung count() atas filter yang
    # sama, jadi total dan halaman berasal dari snapshot
    # statement yang sama tanpa WindowAgg membaca seluruh
    # himpunan terfilter. Bentuk window sebelumnya (count()
    # OVER() di subquery halaman) membayar pemindaian + sortir
    # seluruh hasil filter per muat Configured: terukur produksi
    # 2026-12-08, halaman bawaan sortir serial 40,1 ms menjadi
    # 8,1 ms bentuk CTE (halaman berhenti pada 51 baris indeks,
    # total index-only), dan q ILIKE 15,7 ms menjadi 8,2 ms.
    # Halaman kosong pada offset berapa pun tetap membawa total
    # lewat LEFT JOIN dari CTE total (satu baris ber-Onu NULL),
    # jadi hitungan cadangan terpisah bentuk lama tidak ada lagi.
    # Join tampilan hanya menyentuh baris halaman lewat PK;
    # filter dinilai CTE halaman dan CTE total dari definisi
    # _apply_filters yang sama (rx_warn memakai ambang per OLT
    # terhitung Python di kedua CTE, tanpa join Olt tambahan).
    # Ekspor CSV memakai kedua CTE yang sama (putaran 222 E):
    # totalnya terbaca dari partisi pertama aliran.
    offset = (page - 1) * size if size is not None else 0
    page_cte, total_cte = _search_ctes(scope, filters, sort, offset, size)
    stmt = _search_rows_cte_stmt(page_cte, total_cte, sort)
    rows = list(await db.execute(stmt))
    if not rows:
        return [], 0
    total = int(rows[0][-1] or 0)
    return [row[:-1] for row in rows if row[0] is not None], total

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
    # Satu statement untuk kedua jalur (putaran 189 E): predikat
    # upper() memakai indeks ekspresi ix_onus_upper_serial_olt_active
    # (terukur produksi 0,16 ms, setara probe eksak 0,11 ms), dan
    # urutan eksak-dulu membuat LIMIT 2 cukup untuk menilai
    # ambiguitas di Python: dua baris sama-sama eksak atau
    # sama-sama lipat-huruf berarti kembar, satu eksak + satu
    # lipat berarti eksak menang. Bentuk lama membayar statement
    # kedua pada setiap serial berhuruf campuran dan setiap
    # serial tak ditemukan (jalur 404 detail/aksi).
    exact = case((Onu.serial_number == canonical, 1), else_=0)
    stmt = scoped(_onu_rows().where(
        func.upper(Onu.serial_number) == canonical),
        Onu.olt_id, scope).add_columns(
            exact.label("_serial_exact")).order_by(
                exact.desc()).limit(2)
    rows = list(await db.execute(stmt))
    if len(rows) > 1 and int(rows[0][-1]) == int(rows[1][-1]):
        raise ValidationAppError(
            f"Serial {serial} is registered on more than one OLT; "
            "open its ONU from the Configured list (link per id)")
    # Penanda eksak kolom terakhir dibuang: bentuk baris yang
    # di-unpack _row pemanggil tidak berubah.
    return tuple(rows[0][:-1]) if rows else None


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
    seperti get_row_by_serial: kecocokan eksak didahulukan, fallback
    lipat-huruf hanya bila eksak kosong, dan serial kembar antar-OLT
    dalam scope ditolak jujur alih-alih memilih baris sembarang.
    stmt harus sudah ter-scope dan menyaring deleted_at; di sini
    predikat serial, urutan eksak-dulu, dan limit 2 ditambahkan.

    Satu statement (putaran 189 E, pola yang sama dengan
    get_row_by_serial): predikat upper() seek lewat indeks
    ekspresi, penanda eksak ikut dipilih sebagai kolom terakhir
    lalu dibuang sebelum baris dikembalikan supaya bentuk baris
    pemanggil tidak berubah. Dua baris berpenanda sama berarti
    kembar pada jalur yang berlaku; eksak + lipat berarti eksak
    menang. Bentuk lama membayar statement kedua pada serial
    berhuruf campuran dan pada setiap serial tak ditemukan,
    termasuk polling LIVE per detik yang serialnya sudah terhapus
    di tengah jalan."""
    canonical = normalize_serial(serial)
    exact = case((Onu.serial_number == canonical, 1), else_=0)
    rows = list(await db.execute(
        stmt.where(func.upper(Onu.serial_number) == canonical)
        .add_columns(exact.label("_serial_exact"))
        .order_by(exact.desc()).limit(2)))
    if len(rows) > 1 and int(rows[0][-1]) == int(rows[1][-1]):
        raise ValidationAppError(
            f"Serial {serial} is registered on more than one OLT; "
            "open its ONU from the Configured list (link per id)")
    return [tuple(row[:-1]) for row in rows[:1]]


async def get_onu_id_by_serial(db: AsyncSession, serial: str,
                               scope: Scope) -> int | None:
    """Id ONU dari serial, tanpa menarik baris detail penuh.

    Jalur histori signal/log/traffic hanya butuh id-nya, tetapi selama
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
    traffic, putaran 45): memetakan serial kanonis -> onu_id hanya untuk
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
    # Gerbang move menilai splitter terpasang (putaran 127): tanpa
    # nilai ini _validate_job_payload tidak bisa menolak pindah PON
    # yang meninggalkan splitter terikat PON asal.
    splitter_id: int | None = None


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
               Onu.config_state, Onu.vlan_id, Onu.serial_number,
               Onu.splitter_id).where(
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
            vlan_id=row[5], serial_number=row[6], splitter_id=row[7])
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
    """Target pembacaan traffic/LIVE satu ONU dalam satu query ramping.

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

async def lock_static_wan_ip(db: AsyncSession, olt_id: int, wan_vlan: int,
                             ip: str) -> None:
    """Serialkan cek+push+tulis IP WAN statis antarjob (putaran 91).

    Cek pemegang (static_wan_ip_holder) saja tidak atomik: dua job
    TR-069 set-params untuk dua ONU berbeda berjalan paralel tanpa
    kunci CLI, sama-sama lolos cek sebelum salah satu menulis DB,
    lalu sama-sama memasang IP yang sama. Kunci advisory transaksi
    yang diambil sebelum cek dan lepas pada commit tulis DB
    membuat urutan cek-push-tulis atomik terhadap job lain
    berkunci sama, termasuk lintas jalur OMCI/TR-069. Kunci per
    (olt, ip) tanpa VLAN (putaran 265): cek ber-VLAN-tak-dikenal
    menilai pemegang se-OLT, jadi ia wajib terserialkan dengan
    cek ber-VLAN eksplisit untuk IP yang sama; kunci per VLAN
    membiarkan keduanya lolos bersamaan. wan_vlan tetap parameter
    untuk pemanggil, tidak lagi bagian kunci. Hanya Postgres yang
    punya advisory lock; sesi non-Postgres (fake tes) melewatinya,
    pola yang sama dengan kunci anti-tumpuk job_service."""
    bind = getattr(db, "bind", None)
    dialect = getattr(bind, "dialect", None)
    if getattr(dialect, "name", None) != "postgresql":
        return
    await db.execute(
        text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
        {"key": f"nexfiber:static-wan-ip:{olt_id}:{ip}"},
    )


async def lock_static_mgmt_ip(db: AsyncSession, olt_id: int,
                              mgmt_vlan_number: int, ip: str) -> None:
    """Serialkan cek+push+tulis IP manajemen statis (pola lock_static_wan_ip).

    Cek pemegang di _prepare_mgmt_ip saja tidak atomik pada jalur
    aksi langsung: dua request untuk dua ONU berbeda bisa sama-sama
    lolos cek selagi yang pertama masih CLI/tulis balik, lalu
    memasang IP manajemen yang sama. Kunci advisory transaksi per
    (olt, vlan manajemen, ip) yang diambil sebelum cek ulang di
    dalam kunci tulis dan lepas pada commit tulis balik membuat
    urutannya atomik. Hanya Postgres; sesi fake melewatinya."""
    bind = getattr(db, "bind", None)
    dialect = getattr(bind, "dialect", None)
    if getattr(dialect, "name", None) != "postgresql":
        return
    await db.execute(
        text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
        {"key": f"nexfiber:static-mgmt-ip:{olt_id}:{mgmt_vlan_number}:{ip}"},
    )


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


async def static_wan_ip_holder_any_vlan(db: AsyncSession, olt_id: int,
                                        ip: str,
                                        exclude_id: int) -> str | None:
    """Serial pemegang IP WAN statis ini di VLAN mana pun pada OLT.

    Untuk cek yang VLAN efektifnya tidak dikenal (putaran 265):
    tanpa lingkup VLAN, bentrok hanya bisa dinilai konservatif
    se-OLT — pemegang di VLAN lain yang ternyata berbeda memang
    ikut menolak, tetapi melewatkan cek seluruhnya (bentuk lama)
    memasang dua pelanggan pada IP yang sama di VLAN device yang
    sama. Pemegang ber-wan_vlan kosong ikut terlihat di sini,
    berbeda dari static_wan_ip_holder yang mensyaratkan VLAN sama.
    """
    return await db.scalar(select(Onu.serial_number).where(
        Onu.olt_id == olt_id,
        Onu.id != exclude_id,
        Onu.deleted_at.is_(None),
        Onu.wan_mode == "static",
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
    # Satu probe lipat-huruf: cocok eksak adalah subset-nya, dan
    # indeks ekspresi ix_onus_upper_serial_olt_active melayani
    # bentuk ini. Bentuk dua probe lama membayar dua round trip
    # pada kasus lazim (serial baru saat authorize, B253-2) dan
    # baris lama berhuruf campuran tetap tertangkap supaya
    # authorize/replace tidak membuat duplikat beda ejaan.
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


def _pending_filtered(stmt, olt_id: int | None, scope: Scope):
    """Saringan pending bersama count, CTE halaman, dan CTE total.

    Satu definisi supaya total tidak pernah menyimpang dari halaman:
    anti-join _pending_visible, OLT aktif belum soft-delete (OLT
    nonaktif disembunyikan seperti agregat dashboard _active_scope —
    pending-nya tidak bisa diauthorize dan statusnya membeku karena
    tidak dipoll lagi; tanpa saringan ini angka Unconfigured
    dashboard lebih kecil dari isi halaman Unconfigured), filter
    olt_id eksplisit, dan scope pemanggil. Join Olt di sini karena
    saringan is_active/deleted_at membacanya; join tampilan PonPort
    tidak ikut (probe PON per baris pending pada tiap polling badge
    adalah biaya tanpa pembaca)."""
    stmt = (
        stmt.join(Olt, Olt.id == UnconfiguredOnu.olt_id)
        .where(_pending_visible(), Olt.deleted_at.is_(None),
               Olt.is_active.is_(True))
    )
    if olt_id is not None:
        stmt = stmt.where(UnconfiguredOnu.olt_id == olt_id)
    return scoped(stmt, UnconfiguredOnu.olt_id, scope)


def _pending_count_stmt(olt_id: int | None, scope: Scope):
    """Statement count pending (badge, dashboard, CTE total daftar).

    count() bukan count(id): id PK non-null, hasil sama, index-only
    lebih mudah (alasan sama dengan search di atas). select_from
    eksplisit: count() tanpa kolom tidak memberi tahu SQLAlchemy
    tabel asal untuk join di bawah."""
    return _pending_filtered(
        select(func.count().label("n")).select_from(UnconfiguredOnu),
        olt_id, scope)


def _pending_page_stmt(olt_id: int | None, scope: Scope,
                       limit: int | None, offset: int):
    """Select halaman pending: id + kunci urut terfilter, terurut,
    berhenti di LIMIT (tanpa total; dipakai list_pending)."""
    stmt = _pending_filtered(
        select(UnconfiguredOnu.id, UnconfiguredOnu.first_seen_at)
        .select_from(UnconfiguredOnu), olt_id, scope).order_by(
            # Tiebreaker id: baris hasil satu scan berbagi
            # first_seen_at yang sama, dan tanpa penentu seri
            # halaman limit/offset bisa menampilkan baris yang
            # sama dua kali atau melewatkannya.
            UnconfiguredOnu.first_seen_at, UnconfiguredOnu.id)
    if limit is not None:
        stmt = stmt.limit(limit).offset(offset)
    return stmt


def _pending_filtered_cte(olt_id: int | None, scope: Scope):
    """Himpunan pending terfilter (id + kunci urut) sebagai CTE
    MATERIALIZED: saringan anti-join _pending_visible dinilai
    SEKALI, lalu CTE halaman dan CTE total sama-sama membaca hasil
    materialisasi itu.

    Bentuk window lama (count() OVER() di subquery halaman,
    putaran 43) memaksa WindowAgg membaca seluruh himpunan
    terfilter sebelum LIMIT bisa berhenti, dan halaman kosong di
    offset > 0 jatuh kembali ke query count terpisah (anti-join
    dinilai kedua kalinya). CTE halaman+total polos ala jobs/
    Configured menilai anti-join dua kali juga (sekali per CTE)
    karena saringannya bukan predikat indeks murah. Materialisasi
    membayar anti-join sekali: terukur produksi 2026-12-08 atas
    himpunan sintetis 2.563 pending, window 48,5 ms, CTE polos
    67,9 ms, materialisasi 27,1 ms, baris hasil identik."""
    return _pending_filtered(
        select(UnconfiguredOnu.id, UnconfiguredOnu.first_seen_at)
        .select_from(UnconfiguredOnu), olt_id, scope).cte(
            "filtered").prefix_with("MATERIALIZED", dialect="postgresql")


def _pending_page_cte(filtered_cte, limit: int | None, offset: int):
    """CTE halaman dari himpunan terfilter termaterialisasi:
    urutan first_seen_at/id yang sama dengan _pending_page_stmt,
    berhenti di LIMIT atas baris sempit hasil materialisasi."""
    stmt = (select(filtered_cte.c.id, filtered_cte.c.first_seen_at)
            .order_by(filtered_cte.c.first_seen_at, filtered_cte.c.id))
    if limit is not None:
        stmt = stmt.limit(limit).offset(offset)
    return stmt.cte("page")


def _pending_total_cte(filtered_cte):
    """CTE total: count() atas himpunan terfilter yang sama dengan
    CTE halaman, dalam statement yang sama sehingga total dan
    halaman berasal dari snapshot yang sama."""
    return (select(func.count().label("n")).select_from(filtered_cte)
            .cte("total"))


def _pending_rows_stmt(page_cte, total_cte=None):
    """Baris tampilan pending untuk id di CTE halaman, urutan sama.

    Dengan total_cte, LEFT JOIN dari CTE total membuat halaman
    kosong pada offset berapa pun tetap membawa totalnya (satu baris
    ber-UnconfiguredOnu NULL), jadi tidak ada hitungan cadangan
    terpisah dan anti-join tidak dinilai kedua kalinya di statement
    lain (pola _search_rows_cte_stmt). Join tampilan menjadi
    outerjoin pada jalur total: untuk baris pending nyata keduanya
    selalu menemukan baris FK-nya, jadi isinya sama dengan join
    dalam jalur tanpa total."""
    if total_cte is None:
        return (
            select(UnconfiguredOnu, Olt.name, PonPort.slot, PonPort.port)
            .join(page_cte, UnconfiguredOnu.id == page_cte.c.id)
            .join(Olt, Olt.id == UnconfiguredOnu.olt_id)
            .join(PonPort, PonPort.id == UnconfiguredOnu.pon_port_id)
            .order_by(page_cte.c.first_seen_at, UnconfiguredOnu.id))
    return (
        select(UnconfiguredOnu, Olt.name, PonPort.slot, PonPort.port,
               total_cte.c.n)
        .select_from(total_cte)
        .outerjoin(page_cte, true())
        .outerjoin(UnconfiguredOnu, UnconfiguredOnu.id == page_cte.c.id)
        .outerjoin(Olt, Olt.id == UnconfiguredOnu.olt_id)
        .outerjoin(PonPort, PonPort.id == UnconfiguredOnu.pon_port_id)
        .order_by(page_cte.c.first_seen_at, page_cte.c.id))


async def list_pending(db: AsyncSession, olt_id: int | None, scope: Scope,
                       limit: int | None = None, offset: int = 0) -> list:
    page_cte = _pending_page_stmt(olt_id, scope, limit, offset).cte("page")
    return list(await db.execute(_pending_rows_stmt(page_cte)))


async def list_pending_with_total(db: AsyncSession, olt_id: int | None,
                                  scope: Scope, limit: int,
                                  offset: int = 0) -> tuple[list, int]:
    """Halaman pending + totalnya dalam satu statement CTE.

    Himpunan terfilter dimaterialisasi sekali (_pending_filtered_
    cte): CTE halaman berhenti di LIMIT dan CTE total menghitung
    baris materialisasi yang sama, jadi anti-join _pending_visible
    tidak dinilai dua kali dan tidak ada WindowAgg yang menahan
    seluruh himpunan sebelum LIMIT berhenti. Ekor paginasi tetap
    membawa total lewat baris ber-pending NULL dari LEFT JOIN CTE
    total, tanpa query count cadangan (putaran 159)."""
    filtered_cte = _pending_filtered_cte(olt_id, scope)
    page_cte = _pending_page_cte(filtered_cte, limit, offset)
    total_cte = _pending_total_cte(filtered_cte)
    rows = list(await db.execute(_pending_rows_stmt(page_cte, total_cte)))
    if not rows:
        return [], 0
    total = int(rows[0][4] or 0)
    return [row[:4] for row in rows if row[0] is not None], total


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
    # Unik (olt_id, serial_number) peka huruf, jadi dua baris
    # warisan yang hanya beda huruf bisa sama-sama cocok di sini
    # dan membawa posisi PON berbeda; last_seen_at yang sama
    # (satu sapuan scan menulis cap yang sama) membuat pilihan
    # limit(1) tanpa tiebreaker bergantung rencana query.
    # id DESC memilih baris termuda secara deterministik
    # (putaran 274).
    stmt = (select(UnconfiguredOnu).where(
        UnconfiguredOnu.olt_id == olt_id,
        func.upper(UnconfiguredOnu.serial_number) == normalize_serial(serial))
        .order_by(UnconfiguredOnu.last_seen_at.desc(),
                  UnconfiguredOnu.id.desc()).limit(1))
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
# Peringkat keburukan status bucket satu definisi di core.signal
# (status terburuk bucket yang tampil); CASE dan peta baliknya
# diturunkan dari definisi yang sama dengan agregasi Python
# onu_service supaya keduanya tidak berpisah (putaran 97).
_SIGNAL_RANK_CASE = signal_status_rank_case(OnuSignalHistory.status)
_SIGNAL_RANK_STATUS = SIGNAL_RANK_STATUS


async def signal_history_bucketed(db: AsyncSession, onu_id: int, since: datetime,
                                  bucket,
                                  until: datetime | None = None) -> list[tuple]:
    """Agregasi histori signal per bucket date_bin di SQL, semantik sama
    dengan aggregate_signal_points Python: rata-rata Rx/OLT-Rx hanya dari
    nilai sah (-40 <= dBm < 0) pada baris pengukuran (bukan salinan
    source='status_change', yang menyimpan Rx terakhir sebelum status
    berubah), Tx rata-rata nilai finite tak-kosong, status terburuk bucket dari
    SEMUA baris termasuk status_change, sample_count jumlah sampel
    mentah. Baris yang menyeberang dari DB sebanding jumlah bucket,
    bukan jumlah sampel. Interval date_bin adalah timedelta (bukan
    string).

    Batas atas until (putaran 204 E): rentang [since, until) sama
    dengan seri Graph Data (_range_filter). Tanpa batas atas,
    sampel ber-cap masa depan membentuk bucket sesudah akhir
    rentang yang diminta dan ikut menggeser status terburuk serta
    rata-rata bucket berjalan. until=None mempertahankan bentuk
    lama untuk pemanggil/tes lama."""
    not_status_change = or_(OnuSignalHistory.source.is_(None),
                            OnuSignalHistory.source != "status_change")

    def _valid(col):
        return case(((col >= RX_MIN_DBM) & (col < 0) & not_status_change, col))

    bucket_expr = func.date_bin(bucket, OnuSignalHistory.sampled_at, _SIGNAL_EPOCH)
    stmt = (
        select(bucket_expr.label("bucket"),
               func.avg(_valid(OnuSignalHistory.rx_power_dbm)),
               # Tx di luar domain Rx, tetapi NaN warisan tetap harus
               # disaring: satu NaN meracuni avg() seluruh bucket
               # menjadi NaN (finite_case, core.signal).
               func.avg(finite_case(OnuSignalHistory.tx_power_dbm)),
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
    if until is not None:
        stmt = stmt.where(OnuSignalHistory.sampled_at < until)
    return [
        (start,
         round(float(rx), 2) if rx is not None else None,
         round(float(tx), 2) if tx is not None else None,
         round(float(olt_rx), 2) if olt_rx is not None else None,
         _SIGNAL_RANK_STATUS.get(int(rank), "unknown"),
         int(count))
        for start, rx, tx, olt_rx, rank, count in await db.execute(stmt)
    ]


async def signal_history(db: AsyncSession, onu_id: int, since: datetime,
                         until: datetime | None = None) -> list:
    # Hanya kolom yang dibaca SignalPoint dan aggregate_signal_points:
    # entitas penuh ikut menarik id/onu_id per sampel tanpa dibaca, dan
    # kolom-kolom ini persis isi INCLUDE indeks per-ONU sehingga
    # rentang mentah 24h dijawab index-only. Baris hasil mendukung
    # akses atribut per nama kolom seperti entitasnya.
    # Batas atas until sama dengan signal_history_bucketed
    # (putaran 204 E): sampel ber-cap masa depan tidak tampil
    # sebagai titik sesudah akhir rentang.
    stmt = (
        select(OnuSignalHistory.sampled_at, OnuSignalHistory.rx_power_dbm,
               OnuSignalHistory.tx_power_dbm, OnuSignalHistory.olt_rx_power_dbm,
               OnuSignalHistory.status, OnuSignalHistory.source)
        .where(OnuSignalHistory.onu_id == onu_id, OnuSignalHistory.sampled_at >= since)
        .order_by(OnuSignalHistory.sampled_at, OnuSignalHistory.id)
    )
    if until is not None:
        stmt = stmt.where(OnuSignalHistory.sampled_at < until)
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
    """CASE bucket signal — pakai bucket_filter() dari core.signal, jangan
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
    """Hitungan status, bucket signal, DAN jenis perhatian Dashboard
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
    hitungan global status/signal/perhatian (count_status_signal_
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
    """Baris bucket signal Dashboard (PRD 3.4.2). Delegasi ke hitungan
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
    berbanding signal lemah/kritis) alih-alih memotong diam-diam."""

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
            # Rx artefak/NaN baris lama adalah tanpa bacaan, sama
            # seperti OnuRow/SignalPoint: float() polos meneruskan
            # NaN ke respons dashboard tanpa response_model, dan
            # token NaN membuat JSON-nya tidak sah.
            "rx_power_dbm": (float(valid) if (valid := valid_rx_dbm(rx)) is not None
                             else None),
            "last_down_reason": reason,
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
    if olt_id is not None:
        stmt = stmt.where(or_(col == olt_id, col.is_(None)))
    if scope is not None:
        stmt = stmt.where(or_(col.is_(None), col.in_(scope)))
    return stmt

async def list_vlans(db: AsyncSession, olt_id: int | None, scope: Scope,
                     include_inactive: bool = False) -> list[Vlan]:
    stmt = select(Vlan).order_by(Vlan.vlan_id, Vlan.id)
    if not include_inactive:
        stmt = stmt.where(Vlan.is_active.is_(True))
    stmt = _global_or_scoped(stmt, Vlan.olt_id, olt_id, scope)
    return list((await db.execute(stmt)).scalars().all())


def effective_vlan_types(pairs, olt_id: int) -> dict[int, tuple[int | None, str]]:
    """Tipe master efektif per nomor VLAN untuk satu OLT.

    Nomor yang sama bisa hidup sebagai baris global (olt_id NULL)
    dan baris per-OLT; baris OLT ini menang atas global bernomor
    sama, urutan masukan tidak menentukan (satu definisi untuk
    klasifikasi berkunci nomor: sinkron inventaris, refresh-ip,
    sinkron WAN, TR-069, attached/eth-port — pola yang sama
    dengan _service_vlans dan onboarding_sync). Baris OLT lain
    diabaikan. `pairs` = iterable (nomor, olt_id baris, tipe).
    """
    eff: dict[int, tuple[int | None, str]] = {}
    for number, row_olt_id, type_ in pairs:
        if row_olt_id is not None and row_olt_id != olt_id:
            continue
        current = eff.get(number)
        if current is None or (row_olt_id is not None
                               and current[0] is None):
            eff[number] = (row_olt_id, type_)
    return eff


def management_numbers_from_types(pairs, olt_id: int) -> set[int]:
    """Nomor VLAN yang master efektifnya management untuk OLT ini.

    Bentuk lama memilih hanya baris bertipe management, sehingga
    baris per-OLT internet tidak pernah menimpa baris global
    management bernomor sama dan nomor itu salah diklasifikasikan
    sebagai management di OLT tersebut (putaran 232)."""
    return {number for number, (_olt, type_) in
            effective_vlan_types(pairs, olt_id).items()
            if type_ == "management"}


def effective_vlan_by_number(rows, olt_id: int) -> dict[int, Vlan]:
    """Baris master efektif per nomor untuk satu OLT (objek Vlan).

    Pasangan effective_vlan_types untuk pemanggil yang butuh
    barisnya (gerbang egress, kunci FOR SHARE): peta nomor->baris
    yang dibangun urutan id bisa memenangkan baris global atas
    baris OLT bernomor sama."""
    eff: dict[int, Vlan] = {}
    for row in rows:
        if row.olt_id is not None and row.olt_id != olt_id:
            continue
        current = eff.get(row.vlan_id)
        if current is None or (row.olt_id is not None
                               and current.olt_id is None):
            eff[row.vlan_id] = row
    return eff


async def management_vlan_numbers(db: AsyncSession,
                                  olt_id: int) -> set[int]:
    """Himpunan nomor VLAN management efektif satu OLT.

    Satu query ramping tiga kolom atas baris global + baris OLT
    ini; presedensinya effective_vlan_types. Dipakai semua jalur
    yang mengklasifikasikan ip-host/WAN dari nomor VLAN
    device (sinkron inventaris, refresh-ip, sinkron WAN
    running-config, tulis balik mgmt-ip)."""
    # Proyeksi tiga kolom yang benar-benar dibaca klasifikasi
    # (putaran 237 E): bentuk lama select(Vlan) menghidrasi
    # entitas penuh (identity map + kolom nama/deskripsi/
    # timestamp) pada tiap panggilan sinkron inventaris,
    # refresh-ip, dan sinkron WAN, padahal docstring di atas
    # sudah menjanjikan query ramping tiga kolom sejak
    # putaran 232. Hasilnya identik: management_numbers_from_types
    # hanya membaca (vlan_id, olt_id, type).
    rows = await db.execute(
        select(Vlan.vlan_id, Vlan.olt_id, Vlan.type).where(
            or_(Vlan.olt_id == olt_id, Vlan.olt_id.is_(None))))
    return management_numbers_from_types(
        [(int(r.vlan_id), r.olt_id, r.type) for r in rows], olt_id)

async def lock_vlan_share(db: AsyncSession, vlan_id: int) -> Vlan | None:
    """Baca baris VLAN dengan kunci FOR SHARE sampai transaksi pemanggil selesai.

    Jalur yang mengikat VLAN ke ONU (authorize, set VLAN, attached/port)
    wajib membaca master lewat kunci ini: FOR SHARE bertentangan dengan
    FOR UPDATE pada ubah tipe/hapus VLAN, jadi tipe tidak bisa berpindah
    menjadi management di antara cek `_reject_management_vlan` dan
    commit pengikatan, sedangkan sesama pengikat tidak saling menahan.
    Tanpa kunci, bacaan polos membuka celah itu (cek lolos saat tipe
    internet, ubah tipe commit, lalu pengikatan mendarat menunjuk VLAN
    management). populate_existing menyegarkan nilai dari baris
    terkunci, bukan salinan basi di sesi."""
    return await db.scalar(
        select(Vlan).where(Vlan.id == vlan_id)
        .with_for_update(read=True)
        .execution_options(populate_existing=True))


async def lock_vlans_share(db: AsyncSession,
                           vlan_ids) -> dict[int, Vlan]:
    """lock_vlan_share untuk banyak baris, urutan id menaik.

    Urutan kunci yang sama di semua pemanggil mencegah deadlock antar
    aksi yang mengikat himpunan VLAN tumpang tindih. Baris yang sudah
    terhapus tidak muncul di hasil: pemanggil membacanya sebagai
    perubahan bersamaan, bukan mengarang baris pengganti."""
    ids = sorted({int(i) for i in vlan_ids})
    if not ids:
        return {}
    rows = (await db.execute(
        select(Vlan).where(Vlan.id.in_(ids)).order_by(Vlan.id)
        .with_for_update(read=True)
        .execution_options(populate_existing=True))).scalars().all()
    return {v.id: v for v in rows}


async def list_speed_profiles(db: AsyncSession, olt_id: int | None,
                              scope: Scope) -> list[SpeedProfile]:
    stmt = select(SpeedProfile).where(SpeedProfile.is_active.is_(True)).order_by(SpeedProfile.name, SpeedProfile.id)
    stmt = _global_or_scoped(stmt, SpeedProfile.olt_id, olt_id, scope)
    return list((await db.execute(stmt)).scalars().all())


async def list_vlan_options(db: AsyncSession, olt_id: int | None,
                            scope: Scope) -> list[tuple]:
    """(vlan_id, name, type) aktif untuk dropdown config-options.

    Proyeksi kolom list_vlans: saringan global/ter-scope dan urutan
    yang sama, tetapi config-options hanya membaca tiga kolom ini —
    entitas Vlan penuh ikut menarik kolom lain dan menghidrasi
    identity map per buka Detail ONU (putaran 159). Pemanggil yang
    butuh entitas (validasi VLAN terpasang, daftar Settings) tetap
    memakai list_vlans."""
    stmt = (select(Vlan.vlan_id, Vlan.name, Vlan.type)
            .where(Vlan.is_active.is_(True))
            .order_by(Vlan.vlan_id, Vlan.id))
    stmt = _global_or_scoped(stmt, Vlan.olt_id, olt_id, scope)
    return list(await db.execute(stmt))


async def list_speed_profile_options(db: AsyncSession, olt_id: int | None,
                                     scope: Scope) -> list[tuple]:
    """(id, name, direction, speed_kbps, device_profile_id) aktif
    untuk dropdown config-options; proyeksi list_speed_profiles
    dengan alasan yang sama seperti list_vlan_options."""
    stmt = (select(SpeedProfile.id, SpeedProfile.name,
                   SpeedProfile.direction, SpeedProfile.speed_kbps,
                   SpeedProfile.device_profile_id)
            .where(SpeedProfile.is_active.is_(True))
            .order_by(SpeedProfile.name, SpeedProfile.id))
    stmt = _global_or_scoped(stmt, SpeedProfile.olt_id, olt_id, scope)
    return list(await db.execute(stmt))
