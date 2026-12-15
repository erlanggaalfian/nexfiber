"""Settings -> Graph Data: statistik, retensi otomatis, dan hapus manual rentang tanggal
untuk dua tabel time-series ONU (`onu_traffic_history`, `onu_signal_history`).

Kenapa di sini dan bukan di sampler: retensi dulu dikerjakan sampler traffic sendiri
(RETENTION_DAYS hardcode), jadi (a) tabel signal tidak pernah dibersihkan dan (b) tidak
ada pembersihan sama sekali kalau sampler mati. Sekarang satu job harian membersihkan
keduanya sesuai nilai di tabel `settings` (key `graph_retention`) — tanpa migrasi.

Penghapusan selalu BERBATCH (`DELETE ... WHERE id IN (SELECT ... LIMIT n)`): satu DELETE
puluhan juta baris menahan lock tabel dan membuat sampler ikut gagal.
"""

import asyncio
import contextvars
import logging
import time
import uuid
from contextlib import suppress
from datetime import UTC, date, datetime, timedelta, timezone

from sqlalchemy import (
    Float,
    Integer,
    and_,
    any_,
    bindparam,
    case,
    cast,
    delete,
    exists,
    func,
    literal,
    or_,
    select,
    text,
    true,
    tuple_,
    union_all,
    update,
)
from sqlalchemy.dialects.postgresql import ARRAY, REGCLASS, array, insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.async_utils import gather_cancel_on_error
from app.core.exceptions import NotFoundError, ValidationAppError, short_repr
from app.core.payload_int import payload_id, payload_int, safe_float
from app.core.rbac import require_manager, require_superadmin, scope_olt_ids
from app.core.serial import normalize_serial, require_serial
from app.core.signal import RX_MIN_DBM, valid_rx_dbm
from app.models.olt import Olt, PonPort
from app.models.onu import (
    Onu,
    OnuGraphRollup,
    OnuGraphRollupCoarse,
    OnuSignalHistory,
    OnuTrafficHistory,
)
from app.models.setting import Setting
from app.models.user import User
from app.repositories import activity_log_repo, setting_repo
from app.schemas.graph_data import (
    GraphDeleteByOlt,
    GraphDeleteResult,
    GraphKind,
    GraphRetention,
    GraphStat,
)

log = logging.getLogger("nexfiber.graph_data")

SETTING_KEY = "graph_retention"
# Penanda jendela rollup kotor: satu baris `settings` per jendela
# (kunci berprefix ini + uuid, supaya dua hapus bersamaan tidak saling
# menimpa daftar). Ditulis dan di-commit SEBELUM histori mentah dihapus
# berbatch: bila recompute rollup sesudahnya gagal atau proses mati di
# tengah, penanda bertahan dan refresh_rollup berikutnya menghitung
# ulang jendela itu. Tanpa penanda, rollup basi untuk jendela lama
# permanen karena refresh biasa hanya bergerak maju dari jam terakhir.
DIRTY_PREFIX = "graph_rollup_dirty:"
# Epoch graph lintas proses (putaran 328 E328-4): satu baris
# settings yang dinaikkan dalam transaksi yang sama dengan
# penanda kotor, recompute rollup, dan pembersihan penanda.
# Generasi cache in-process tidak terlihat proses lain, jadi
# epoch DB inilah yang membatalkan cache seri/stats proses
# API sesudah purge/refresh worker commit.
GRAPH_EPOCH_KEY = "graph_rollup_epoch"
# Epoch mutasi armada ONU lintas proses (putaran 329 B329-1):
# trigger DB (migrasi 069) menaikkannya pada INSERT/DELETE/
# UPDATE created_at/deleted_at tabel onus, dalam transaksi
# mutasi yang sama. Cache _fleet_arrays memvalidasi epoch
# ini, jadi ONU yang dibuat/dihapus proses lain (authorize
# API, delete worker, auto-delete sync, hapus OLT) langsung
# membatalkan penyebut armada basi tanpa menunggu TTL 30
# detik. Epoch graph di atas tidak mewakili mutasi tabel
# ONU, jadi epoch armada berdiri sendiri.
FLEET_EPOCH_KEY = "onu_fleet_epoch"
# Pilihan yang boleh dipakai; 0 = retensi otomatis nonaktif (simpan selamanya).
ALLOWED_DAYS = (0, 7, 14, 30, 60, 90, 180)
# Trafik 30 hari = nilai yang dulu hardcode di sampler. Sinyal 90 hari: barisnya jauh
# lebih sedikit (15 menit sekali, hanya saat berubah) jadi aman disimpan lebih lama.
DEFAULT_RETENTION = {"traffic": 30, "signal": 90}
# Tanggal di UI dibaca sebagai hari kalender WIB (zona operasional pemilik), bukan UTC.
WIB = timezone(timedelta(hours=7))
# Satu batch DELETE. Cukup besar supaya purge harian selesai cepat, cukup kecil supaya
# lock baris tidak menahan sampler yang jalan tiap 5 menit.
BATCH = 20_000

MODELS: dict[GraphKind, type] = {"traffic": OnuTrafficHistory, "signal": OnuSignalHistory}


def _require_kind(kind: str) -> None:
    """Jenis di luar Literal router dijawab 422, bukan KeyError 500
    dari MODELS[kind] (pemanggil non-router). Nilai tak-terhash
    (list/dict) diperiksa tipenya dulu: `in` pada dict melempar
    TypeError untuk kunci tak-terhash (putaran 115)."""
    if not isinstance(kind, str) or kind not in MODELS:
        raise ValidationAppError(
            f"Unknown graph data type: {short_repr(kind)}")


def _require_kinds(kinds) -> None:
    """Daftar jenis hapus wajib tidak kosong dan semua anggotanya
    dikenal: daftar kosong sebelumnya menjawab nol diam-diam, dan
    jenis asing meledak KeyError sesudah penanda kotor ter-commit."""
    if not isinstance(kinds, (list, tuple)) or not kinds:
        raise ValidationAppError("Graph data type is required")
    for kind in kinds:
        _require_kind(kind)
    # Duplikat ditolak, bukan didedupe diam-diam (putaran 294,
    # cermin validator skema GraphDeleteRequest).
    if len(set(kinds)) != len(kinds):
        raise ValidationAppError("Graph data types must not contain duplicates")


def _require_range(range_key: str) -> None:
    """Rentang di luar Literal router dijawab 422, bukan jatuh diam-diam
    ke 1d lewat RANGES.get (pemanggil non-router). Nilai tak-terhash
    diperiksa tipenya dulu seperti _require_kind (putaran 115)."""
    if not isinstance(range_key, str) or range_key not in RANGES:
        raise ValidationAppError(f"Unknown graph data range: {short_repr(range_key)}")


async def get_retention(db: AsyncSession,
                        user: User | None = None) -> GraphRetention:
    # Jalur API membawa user dan digerbangi manager di service
    # cermin router (putaran 160); pemanggil internal worker
    # (purge harian, set_retention sesudah gerbang superadmin-nya)
    # tidak membawa user dan membaca nilai yang sama.
    if user is not None:
        require_manager(user)
    row = await db.get(Setting, SETTING_KEY)
    # Baris settings rusak bukan-objek (JSONB list/teks dari edit
    # manual) jatuh ke default seperti nilai per-kunci rusak di
    # _valid_days: bentuk lama meledak AttributeError pada .get
    # sehingga GET retensi 500 dan purge harian gagal seluruhnya
    # (putaran 142). Pembaca settings TR-069/VPN/OLT sudah
    # menjaga isinstance dict yang sama.
    stored = row.value if row is not None and isinstance(row.value, dict) else {}
    return GraphRetention(**{
        kind: _valid_days(stored.get(kind, default), kind)
        for kind, default in DEFAULT_RETENTION.items()
    })


def _valid_days(value: object, kind: str) -> int:
    """Nilai di luar daftar ditolak. Baris `settings` yang rusak (diedit manual) jatuh
    kembali ke default alih-alih membuat halaman gagal dimuat.

    Bool bukan int sah di sini: False == 0 lolos `in ALLOWED_DAYS`
    dan diam-diam berarti retensi nonaktif (putaran 97)."""
    if type(value) is int and value in ALLOWED_DAYS:
        return value
    return DEFAULT_RETENTION[kind]


async def set_retention(db: AsyncSession, body: GraphRetention, user: User) -> GraphRetention:
    for kind in DEFAULT_RETENTION:
        # getattr ber-default: badan non-skema dari pemanggil
        # non-router tanpa atribut kind sebelumnya meledak
        # AttributeError 500, bukan 422 (putaran 142).
        days = getattr(body, kind, None)
        if type(days) is not int or days not in ALLOWED_DAYS:
            raise ValidationAppError(
                f"Retention {kind} must be one of {list(ALLOWED_DAYS)} days"
            )
    value = {kind: getattr(body, kind) for kind in DEFAULT_RETENTION}
    # Gerbang peran service cermin router Superadmin (putaran 121)
    # sesudah validasi bentuk: pemanggil non-router berperan admin
    # sebelumnya menulis retensi sungguhan. Kunci settings sebelum
    # baca (B121): dua penulis bersamaan membaca potret yang sama
    # dan log penulis kedua berdiff terhadap nilai awal, bukan
    # nilai antara penulis pertama.
    require_superadmin(user)
    await setting_repo.lock_setting(db, SETTING_KEY)
    current = await get_retention(db)
    if value == {kind: getattr(current, kind) for kind in DEFAULT_RETENTION}:
        return current
    stmt = insert(Setting).values(
        key=SETTING_KEY, value=value, updated_by=user.id,
        description="Retensi data graph (hari, 0 = nonaktif)",
    )
    await db.execute(stmt.on_conflict_do_update(
        index_elements=[Setting.key],
        set_={"value": value, "updated_by": user.id, "updated_at": datetime.now(UTC)},
    ))
    await activity_log_repo.log_activity(
        db, action="graph_data.set_retention", entity_type="setting", entity_id=SETTING_KEY,
        success=True, user_id=user.id,
        after={kind: days for kind, days in value.items()
               if days != getattr(current, kind)},
    )
    return GraphRetention(**value)


# Cache hitungan baris stats: count(*) eksak atas histori trafik
# (3,1 jt baris produksi) adalah seq scan paralel 406-571 ms per
# kedaluwarsa cache per cakupan (terukur 2026-12-07; bentuk
# index-only jauh lebih lambat karena visibility map tidak
# all-visible sesudah purge berkala). TTL 300 detik (putaran 126,
# sebelumnya 60): satu-satunya jalur yang mengurangi hitungan
# (delete_range dan purge_expired) mengosongkan cache lewat
# _invalidate_stats_counts sehingga angka sesudah hapus langsung
# segar, sedangkan sampler/sinkron hanya menambah baris tiap
# 5-15 menit, jadi TTL yang lebih panjang hanya menunda
# pertumbuhan angka paling lama 300 detik untuk halaman
# pengelolaan retensi ini. Ujung histori (min/max) tetap probe
# hidup di luar cache ini. Kunci = (kind, tuple id OLT ter-scope
# yang dimaterialisasi) sehingga perubahan akses OLT tidak pernah
# menyajikan hitungan cakupan lain. Hanya sesi Postgres nyata
# yang memakai cache; sesi fake tes selalu menghitung langsung.
_STATS_COUNT_TTL_S = 300.0
_stats_count_cache: dict[tuple, tuple[float, int]] = {}
_stats_count_epoch: dict[tuple, int] = {}
# Batas entri indeks (sampled_at, onu_id) yang boleh disapu dari
# satu ujung histori saat mencari ujung ter-scope (putaran 135):
# ujung ter-scope yang berada di dalam batas ini ditemukan dari
# entri indeks berurutan yang sama dengan probe tanpa cakupan;
# di luar batas, probe per ONU lama yang menjawab, jadi kerja
# kasus terburuk tetap sebanding jumlah ONU cakupan ditambah
# sapuan berbatas ini, tidak pernah sebanding seluruh tabel.
# Batas per arah (putaran 138): sapuan hanya membayar penuh saat
# ujung TIDAK ditemukan (kecocokan awal berhenti dini di planner),
# jadi batas adalah harga kegagalan, bukan harga keberhasilan.
# Ujung tertua ter-scope hanya berada di dekat ujung global bila
# cakupan memuat OLT yang sudah bersampel sejak awal armada
# (terukur produksi 2026-12-07: OLT tertua memegang sampel global
# tertua pada peringkat ~0, dua OLT lain peringkat >100.000),
# sehingga batas tertua 4.096 (satu siklus sampler armada penuh
# 2.563 baris + margin) mempertahankan semua kecocokan nyata
# sambil memangkas sapuan sia-sia cakupan OLT baru dari ~54 ms
# menjadi ~12 ms. Ujung terbaru cakupan yang OLT-nya diam satu
# siklus sampler berjarak ~2.300 entri dari ujung global, jadi
# batas terbaru 8.192 menampung diam ~18 menit sebelum probe
# per ONU mengambil alih.
# Batas terbaru naik ke 65.536 (putaran 165 E): peringkat ujung
# terbaru diukur dalam ENTRI, bukan menit, dan laju entri sinyal
# produksi jauh lebih tinggi dari perkiraan 138 (terukur
# 2026-12-08: sinyal ~950 entri/menit dari status_change +
# optik, trafik ~303/menit). OLT 158 yang ujung sinyalnya baru
# 11 menit tertinggal sudah berperingkat 10.074, melewati batas
# lama, sehingga tiap muat stats ter-scope OLT itu membayar
# tahap 2 per ONU (terukur 232 ms dingin, ~25 ms hangat untuk
# 264 ONU; 60-73 ms untuk 4.117 baris OLT terbesar) sesudah
# sapuan gagal 15 ms. Siklus optik 15 menit membuat peringkat
# ~14.000 keadaan normal menjelang siklus berikutnya, bukan
# pengecualian. Batas 65.536 menampung diam sinyal ~69 menit
# (trafik ~3,6 jam): kecocokan pada peringkat 10.075 terukur
# 17-18 ms, dan harga kegagalan penuhnya hanya naik dari
# ~15 ms menjadi ~25 ms hangat (58 ms pada 131.072, jadi batas
# yang lebih besar lagi tidak sebanding). OLT yang mati
# berjam-jam tetap jatuh ke tahap 2 seperti sebelumnya, hanya
# sesudah sapuan gagal yang ~10 ms lebih mahal.
_STATS_EDGE_SCAN_CAP_OLDEST = 4_096
_STATS_EDGE_SCAN_CAP_NEWEST = 65_536
# Cache ujung TERTUA ter-scope (putaran 162 E): ujung tertua hanya
# bergerak maju saat baris terhapus (purge/hapus manual, keduanya
# mengosongkan cache ini lewat _invalidate_stats_counts) dan tidak
# pernah mundur oleh sampel baru (sampler/sinkron hanya menyisipkan
# sampel ~sekarang), jadi nilai tersimpan tetap eksak di antara dua
# penghapusan. Tanpa cache ini, cakupan yang ujung tertuanya jauh
# dari ujung global membayar probe per ONU tahap 2 pada TIAP muat
# Graph Data (terukur produksi 2026-12-08: 71 ms per ujung untuk
# OLT 2.056 ONU). Ujung TERBARU tidak di-cache: kontrak kesegarannya
# (ujung terbaru bergerak saat hitungan tertahan cache) dikunci tes
# stats, dan probe tahap 1-nya berhenti dini di planner. Kunci dan
# TTL sama dengan cache hitungan; generasi menjaga penyegar latar
# tidak menyimpan ujung basi sesudah invalidasi penghapusan.
_stats_oldest_cache: dict[tuple, tuple[float, int, object]] = {}
_stats_oldest_epoch: dict[tuple, int] = {}
# Penyegar latar stats (putaran 162 E): TTL cache 300 detik berarti
# kunjungan Graph Data yang berjarak >5 menit dari kunjungan
# sebelumnya selalu membayar count dingin (~325-450 ms terukur
# produksi 2026-12-08 atas 3,6 jt + 3,0 jt baris). Tugas latar di
# proses API menyegarkan hitungan + ujung tertua cakupan yang pernah
# diminta (plus cakupan superadmin None sejak startup) tiap 120
# detik, jadi kunjungan operator hampir selalu membaca cache hangat
# dan hanya panggilan pertama per cakupan sesudah restart yang
# dingin. Biaya: satu count gabungan per cakupan per 120 detik.
_STATS_REFRESH_INTERVAL_S = 120.0
_stats_refresher_task = None
# Gerbang permintaan tugas latar Graph Data (putaran 324 E):
# penyegar stats dan penghangat seri sebelumnya bekerja
# terus-menerus (8 agregasi seri tiap ~30-60 detik + dua
# pemindaian histori tiap 120 detik, terukur ±10% satu core
# dari angka produksi di komentar penghangat) termasuk
# berhari-hari tanpa ada yang membuka Graph Data dan untuk
# kombinasi rentang yang tidak pernah dibuka. Permintaan
# nyata mencatat cap monotonnya di sini; tugas latar hanya
# memelihara kombinasi yang diminta dalam jendela ini.
# Kunjungan pertama sesudah idle membayar hitung sinkron
# sekali (perilaku sebelum ada penghangat), bukan pemanasan
# semua kombinasi. Seri ter-scope tidak dicatat: penghangat
# hanya memanaskan cakupan armada.
_DEMAND_WINDOW_S = 600.0
_series_demand: dict[tuple[str, str], float] = {}
_stats_demand_at: float | None = None


def _note_series_demand(kind: str, range_key: str) -> None:
    _series_demand[(kind, range_key)] = time.monotonic()


def _note_stats_demand() -> None:
    global _stats_demand_at
    _stats_demand_at = time.monotonic()


def _series_demanded(kind: str, range_key: str) -> bool:
    noted = _series_demand.get((kind, range_key))
    return noted is not None\
        and time.monotonic() - noted < _DEMAND_WINDOW_S


def _stats_demanded() -> bool:
    return _stats_demand_at is not None\
        and time.monotonic() - _stats_demand_at < _DEMAND_WINDOW_S


def _invalidate_stats_counts() -> None:
    _stats_count_cache.clear()
    _stats_count_epoch.clear()
    _stats_oldest_cache.clear()
    _stats_oldest_epoch.clear()
    # Penghapusan baris histori (delete_range/purge) mengubah seri
    # sama seperti hitungan: titik tersimpan tidak boleh menyajikan
    # sampel yang sudah dihapus (putaran 156); generasi naik supaya
    # hitungan yang sedang berjalan tidak menyimpan titik basi
    # sesudah invalidasi ini (putaran 157).
    _bump_cache_generation()


def _stats_count_stmt(model, scope_ids):
    """Satu hitungan baris histori ter-scope (bentuk tunggal untuk
    jalur satuan dan gabungan). count() bukan count(id): id adalah
    PK non-null sehingga hasilnya sama, tetapi count(id) memaksa
    Postgres mengambil nilai id dari heap per baris (indeks
    (sampled_at, onu_id) tidak memuat id), sedangkan count() bisa
    dijawab index-only dari indeks yang sama."""
    stmt = select(func.count()).select_from(model)
    if scope_ids is not None:
        stmt = stmt.where(model.onu_id.in_(
            select(Onu.id).where(Onu.olt_id.in_(scope_ids))))
    return stmt


# Plafon keras entri cache berkunci cakupan Graph Data (putaran
# 192 E): sapuan kedaluwarsa saja tidak membatasi entri SEGAR,
# dan kunci per serial lahir tiap halaman Graph Data (12 serial
# x 2 jenis x rentang x tepi bucket), jadi sesi paging cepat
# menumpuk ratusan entri segar tanpa batas selama proses hidup
# (titik seri 1m = 360 titik per entri). Simpan berbatas:
# entri kedaluwarsa dibuang lebih dulu, lalu entri tertua
# sampai plafon, pola plafon cache faults GenieACS putaran 190.
# Eviksi hanya berarti cache miss berikutnya menghitung ulang.
_CACHE_MAX_ENTRIES = 256


def _bounded_cache_store(cache: dict, key, entry, ttl_s: float) -> None:
    """Simpan entri (cap waktu monoton di indeks 0) berplafon keras."""
    cache[key] = entry
    if len(cache) <= _CACHE_MAX_ENTRIES:
        return
    now_mono = time.monotonic()
    expired = [k for k, e in cache.items()
               if k != key and now_mono - e[0] >= ttl_s]
    for stale in expired:
        del cache[stale]
    while len(cache) > _CACHE_MAX_ENTRIES:
        oldest = min(cache.items(), key=lambda kv: kv[1][0])[0]
        del cache[oldest]


def _prune_epoch_sidecar(cache: dict, epochs: dict) -> None:
    """Pangkas dict epoch samping ke kunci yang masih di cache.

    Cache-nya berplafon keras (putaran 192), tetapi dict epoch
    samping (putaran 328) sebelumnya tidak pernah dieviksi:
    kunci seri memuat tuple id ONU cakupan plus tepi bucket
    30 menit, jadi tiap bucket baru menahan tuple ribuan id
    selamanya selama proses API hidup (putaran 331 E331-1).
    Epoch tanpa entri cache tidak pernah dibaca — hit dinilai
    dari cache dulu — jadi membuangnya tidak mengubah
    penilaian kesegaran entri yang masih hidup."""
    for stale in [k for k in epochs if k not in cache]:
        del epochs[stale]


def _store_stats_count(key, rows: int, generation: int,
                       epoch: int | None = None) -> None:
    # Penjaga generasi yang sama dengan _store_stats_oldest
    # (putaran 210 E): hitungan dingin membayar pemindaian penuh
    # ~300 ms, dan penghapusan histori yang commit di tengah
    # hitungan itu mengosongkan cache lewat
    # _invalidate_stats_counts. Tanpa penjaga ini hasil hitungan
    # pra-hapus tersimpan SESUDAH invalidasi dan disajikan
    # sebagai angka segar selama sisa TTL 300 detik, membatalkan
    # kontrak "angka sesudah hapus langsung segar". Hasil balapan
    # itu tetap dikembalikan ke pemanggilnya (potret statement
    # yang memang mendahului hapus), hanya tidak disimpan.
    if generation != _cache_generation:
        return
    # Kunci per cakupan (tuple id OLT) berganti setiap akses OLT
    # berubah: entri cakupan lama tidak pernah dibaca lagi dan
    # tidak boleh menumpuk selama proses hidup (plafon keras
    # _bounded_cache_store, putaran 192).
    _bounded_cache_store(
        _stats_count_cache, key, (time.monotonic(), rows),
        _STATS_COUNT_TTL_S)
    if epoch is not None:
        _stats_count_epoch[key] = epoch
    _prune_epoch_sidecar(_stats_count_cache, _stats_count_epoch)


async def _stats_counts(db: AsyncSession, scope_ids,
                        epoch: int | None = None) -> dict[str, int]:
    """Hitungan baris kedua jenis histori dalam SATU pernyataan.

    Bentuk lama menembak satu scalar count per jenis pada tiap muat
    Graph Data yang cache-nya dingin: dua round trip untuk dua angka
    yang tidak saling bergantung. Jenis yang masih segar di cache
    tidak ikut dihitung ulang (statement hanya memuat subquery
    skalar jenis yang kedaluwarsa/belum ada), jadi jalur cache-hit
    tetap nol statement dan jalur setengah segar tetap satu.
    Sesi non-Postgres (fake tes) tidak memakai cache, pola yang
    sama dengan bentuk lama."""
    use_cache = _is_postgres(db)
    # Epoch DB dibaca sebelum hit dinilai (putaran 328 E328-4):
    # purge worker menaikkan epoch dalam transaksi penandanya,
    # jadi hitungan pra-purge tidak disajikan lagi sesudah
    # penanda dibersihkan hanya karena generasi proses API
    # tidak berubah. Entri tanpa epoch (disimpan pemanggil
    # lama/tes langsung ke cache) diterima apa adanya.
    # Epoch dari stats() dipakai apa adanya (putaran 346 E):
    # satu bacaan melayani penilaian hit ujung tertua dan
    # hitungan dalam respons yang sama, jadi keduanya selalu
    # dinilai terhadap epoch yang sama. Bacaan epoch sesudah
    # hitung di bawah tetap ada sebagai penjaga purge di
    # tengah pemindaian.
    if epoch is None:
        epoch = await _graph_epoch(db) if use_cache else 0
    out: dict[str, int] = {}
    missing: list[str] = []
    for kind in MODELS:
        if use_cache:
            key = (kind, scope_ids)
            hit = _stats_count_cache.get(key)
            if hit is not None and time.monotonic() - hit[0] < _STATS_COUNT_TTL_S\
                    and _stats_count_epoch.get(key, epoch) == epoch:
                out[kind] = hit[1]
                continue
        missing.append(kind)
    if missing:
        # Generasi ditangkap sebelum hitung (putaran 210 E, pola
        # _stats_edges_scoped): invalidasi penghapusan di tengah
        # pemindaian membuang hasil simpan di bawah, permintaan
        # berikutnya menghitung ulang angka sesudah hapus.
        # Epoch sesudah hitung wajib sama: purge yang commit di
        # tengah pemindaian membuat hasil ini potret pra-purge,
        # dikembalikan ke pemanggil tetapi tidak disimpan.
        generation = _cache_generation
        computed = await _compute_stats_counts(db, scope_ids, missing)
        epoch_after = await _graph_epoch(db) if use_cache else epoch
        for kind, rows in computed.items():
            out[kind] = rows
            if use_cache and epoch_after == epoch:
                _store_stats_count((kind, scope_ids), rows, generation,
                                   epoch)
    return out


async def _compute_stats_counts(db: AsyncSession, scope_ids,
                                kinds) -> dict[str, int]:
    """Hitung eksak jenis-jenis yang diminta dalam SATU pernyataan
    (tanpa membaca cache): jalur sinkron _stats_counts untuk jenis
    yang kedaluwarsa dan penyegar latar untuk semua jenis memakai
    bentuk yang sama, jadi angka penyegar tidak pernah menyimpang
    dari angka jalur sinkron."""
    # Count dingin adalah pemindaian penuh tabel histori
    # (terukur produksi 2026-12-07: 538 ms gabungan dua jenis
    # tanpa penalaan, 269-295 ms dengan penalaan paralel
    # lokal transaksi): penalaan bersama core.db diterapkan
    # hanya saat ada jenis yang benar-benar dihitung, jalur
    # cache-hit tetap nol statement.
    from app.core.db import set_parallel_scan_tuning

    await set_parallel_scan_tuning(db)
    probes = [_stats_count_stmt(MODELS[kind], scope_ids).scalar_subquery()
              for kind in kinds]
    row = (await db.execute(select(*probes))).one()
    return {kind: int(value or 0)
            for kind, value in zip(kinds, row, strict=True)}


async def _stats_count(db: AsyncSession, kind: str, model, scope_ids) -> int:
    return (await _stats_counts(db, scope_ids))[kind]


def _edge_probe(model, *, newest: bool):
    """Satu ujung histori satu ONU sebagai probe indeks tunggal:
    ORDER BY sampled_at LIMIT 1 lewat indeks (onu_id, sampled_at)
    selalu berhenti pada entri pertama, berapa pun sampel ONU itu."""
    order = model.sampled_at.desc() if newest else model.sampled_at.asc()
    return (select(model.sampled_at)
            .where(model.onu_id == Onu.id)
            .order_by(order).limit(1)
            .correlate(Onu).scalar_subquery())


async def _stats_edges_all(db: AsyncSession, scope_ids,
                           with_sizes: bool = False):
    """Ujung (tertua, terbaru) kedua jenis histori dalam SATU pernyataan.

    min()+max() dalam satu agregat memaksa pemindaian seluruh tabel
    bersama count. Tanpa cakupan, ORDER BY ... LIMIT 1 dijawab ujung
    indeks (sampled_at, onu_id) dalam <2 ms. Ter-scope bentuk itu
    berbahaya: pemindaian mundur indeks yang sama menyapu ratusan
    ribu baris mencari kecocokan cakupan sempit (terukur 508 ms
    produksi untuk cakupan tanpa sampel), jadi ujung per ONU dibaca
    lewat indeks (onu_id, sampled_at).

    Bentuk ter-scope putaran 37 memakai agregat min+max per ONU dalam
    satu lateral per jenis: agregat gabungan min/max atas rentang
    indeks satu ONU tidak dijamin planner berhenti di ujung (optimasi
    min/max Postgres berlaku per agregat tunggal), sehingga sweep
    bisa membaca seluruh entri indeks histori tiap ONU (traffic
    produksi jutaan entri) dan membayar dua sweep armada (satu per
    jenis). Putaran 63 menggantinya dengan empat probe LIMIT 1 per
    ONU ter-scope: benar dan berbatas, tetapi tiap probe adalah
    seek indeks tersebar, sehingga muat Graph Data pertama sesudah
    restart/deploy membayar ribuan halaman indeks acak (terukur
    produksi 2026-12-07: 1.051 ms untuk cakupan penuh 2.563 ONU
    saat buffer dingin, 18.149 buffer read untuk satu jenis pada
    cakupan 264 ONU).

    Kini (putaran 135, batas per arah putaran 138) ujung
    ter-scope dicari dulu dari ujung indeks (sampled_at, onu_id)
    yang sama dengan probe tanpa cakupan, dibatasi
    _STATS_EDGE_SCAN_CAP_OLDEST/_NEWEST entri pertama dari tiap
    ujung: kecocokan pertama di dalam batas itu adalah ujung
    ter-scope yang persis (sapuan berjalan berurutan dari ujung
    global), dan entri yang dibaca berurutan sehingga halaman
    indeksnya sedikit. Ujung yang tidak ditemukan di dalam batas
    (cakupan yang sampelnya jauh dari ujung global, mis. OLT baru
    yang ujung tertuanya sebulan sesudah OLT lain: probe tanpa
    batas terukur 1.653 ms) dijawab probe per ONU putaran 63
    untuk ujung itu saja. Kasus terburuk = sapuan berbatas +
    probe lama, tidak pernah sapuan seluruh tabel. Semantik sama
    persis dengan min/max lama, termasuk None saat cakupan kosong
    dan histori ONU terhapus yang tetap ikut terhitung. Ujung
    terbaru tidak di-cache: kontrak kesegarannya (ujung terbaru
    bergerak saat hitungan tertahan cache) dikunci tes stats;
    ujung tertua ter-scope di-cache terpisah di _stats_edges_scoped
    (putaran 162 E)."""
    wanted = [(kind, newest) for kind in MODELS for newest in (False, True)]
    # Ukuran tabel global menumpang statement ujung yang sama
    # (putaran 565 E): stats() Superadmin sebelumnya membayar
    # statement pg_total_relation_size tersendiri di samping
    # statement ujung ini dan statement hitungan, padahal kedua
    # ukuran adalah nilai skalar tanpa ketergantungan. Hanya
    # jalur tanpa cakupan yang boleh memintanya (ukuran global
    # membocorkan volume tenant lain ke pemanggil ter-scope),
    # dan pemanggil lama tanpa with_sizes menerima bentuk lama.
    if with_sizes:
        wanted += [("size", kind) for kind in MODELS]
    computed = await _stats_edges_compute(db, scope_ids, wanted)
    edges = {kind: (computed[(kind, False)], computed[(kind, True)])
             for kind in MODELS}
    if not with_sizes:
        return edges
    return edges, {kind: computed[("size", kind)] for kind in MODELS}


async def _stats_edges_compute(db: AsyncSession, scope_ids,
                               wanted) -> dict:
    """Ujung-ujung yang diminta ((kind, newest)) dalam bentuk
    tahap 1 + tahap 2 yang sama untuk semua pemanggil: _stats_edges_all
    meminta keempatnya, jalur ter-scope ber-cache meminta ujung
    terbaru saja (plus tertua yang belum ter-cache), dan penyegar
    latar meminta ujung tertua saja."""
    if scope_ids is None:
        # Ujung dalam satu pernyataan sebagai subquery skalar:
        # tiap subquery tetap probe ujung indeks (sampled_at, onu_id)
        # LIMIT 1, bukan agregat min/max yang memindai tabel.
        # Hasilnya identik, termasuk None saat tabel kosong.
        probes = []
        for kind, newest in wanted:
            if kind == "size":
                # Ukuran tabel global (putaran 565 E): nama tabel
                # dari MODELS sendiri, bukan masukan pemanggil.
                probes.append(func.pg_total_relation_size(cast(
                    literal(MODELS[newest].__tablename__), REGCLASS)))
                continue
            model = MODELS[kind]
            order = model.sampled_at.desc() if newest else model.sampled_at.asc()
            probes.append(select(model.sampled_at)
                          .order_by(order).limit(1)
                          .scalar_subquery())
        row = (await db.execute(select(*probes))).one()
        return dict(zip(wanted, row, strict=True))
    # Tahap 1: probe ujung berbatas dalam satu pernyataan.
    # Subquery berbatas membaca entri pertama indeks
    # (sampled_at, onu_id) dari ujungnya; saringan cakupan dan
    # ORDER BY luar memilih kecocokan pertama, yaitu ujung
    # ter-scope bila ia berada di dalam batas.
    scoped_onu_ids = select(Onu.id).where(Onu.olt_id.in_(scope_ids))
    probes = []
    for kind, newest in wanted:
        model = MODELS[kind]
        order = model.sampled_at.desc() if newest else model.sampled_at.asc()
        cap = (_STATS_EDGE_SCAN_CAP_NEWEST if newest
               else _STATS_EDGE_SCAN_CAP_OLDEST)
        capped = (select(model.sampled_at, model.onu_id)
                  .order_by(order).limit(cap)
                  .subquery())
        probes.append(
            select(capped.c.sampled_at)
            .where(capped.c.onu_id.in_(scoped_onu_ids))
            .order_by(capped.c.sampled_at.desc() if newest
                      else capped.c.sampled_at.asc())
            .limit(1).scalar_subquery())
    row = list((await db.execute(select(*probes))).one())
    # Tahap 2 hanya untuk ujung yang tidak ditemukan di dalam
    # batas: probe per ONU putaran 63, digabung satu pernyataan
    # untuk semua ujung yang hilang. Ujung yang tetap None
    # sesudah tahap ini berarti cakupan memang tanpa sampel
    # jenis itu.
    missing = [i for i, value in enumerate(row) if value is None]
    if missing:
        aggregates = []
        for i in missing:
            kind, newest = wanted[i]
            aggregate = func.max if newest else func.min
            aggregates.append(aggregate(
                _edge_probe(MODELS[kind], newest=newest)))
        fallback = (await db.execute(
            select(*aggregates).select_from(Onu)
            .where(Onu.olt_id.in_(scope_ids)))).one()
        for i, value in zip(missing, fallback, strict=True):
            row[i] = value
    return dict(zip(wanted, row, strict=True))


def _store_stats_oldest(key, value, generation: int,
                        epoch: int | None = None) -> None:
    if generation != _cache_generation:
        return
    _bounded_cache_store(
        _stats_oldest_cache, key, (time.monotonic(), generation, value),
        _STATS_COUNT_TTL_S)
    if epoch is not None:
        _stats_oldest_epoch[key] = epoch
    _prune_epoch_sidecar(_stats_oldest_cache, _stats_oldest_epoch)


async def _stats_edges_scoped(db: AsyncSession, scope_ids,
                              epoch: int | None = None) -> dict[str, tuple]:
    """Ujung ter-scope untuk stats(): terbaru selalu dibaca hidup,
    tertua dari cache bila segar (putaran 162 E).

    Ujung tertua hanya bergerak saat baris terhapus, dan kedua
    jalur penghapusan mengosongkan cache ini, jadi nilai tersimpan
    eksak di antara penghapusan; sampel baru tidak pernah lebih
    tua dari ujung tersimpan. Jenis yang tertuanya belum ter-cache
    dihitung bersama ujung terbaru dalam pernyataan tahap 1/2 yang
    sama, lalu disimpan. Sesi non-Postgres tidak memakai cache,
    pola cache hitungan."""
    use_cache = _is_postgres(db)
    generation = _cache_generation
    # Epoch yang sama dengan hitungan stats (putaran 328
    # E328-4): ujung tertua hanya bergerak saat purge/hapus,
    # dan purge worker menaikkan epoch DB, jadi ujung
    # pra-purge tidak berpasangan dengan hitungan pasca-purge.
    # stats() meneruskan satu bacaan epoch untuk kedua
    # penilaian hit itu (putaran 346 E); pemanggil langsung
    # tanpa epoch membaca sendiri seperti sebelumnya.
    if epoch is None:
        epoch = await _graph_epoch(db) if use_cache else 0
    oldest: dict[str, object] = {}
    missing_oldest: list[str] = []
    for kind in MODELS:
        key = (kind, scope_ids)
        hit = _stats_oldest_cache.get(key) if use_cache else None
        if hit is not None and hit[1] == generation\
                and time.monotonic() - hit[0] < _STATS_COUNT_TTL_S\
                and _stats_oldest_epoch.get(key, epoch) == epoch:
            oldest[kind] = hit[2]
        else:
            missing_oldest.append(kind)
    # Urutan kanonis (tertua, terbaru) per jenis seperti bentuk
    # gabungan lama: probe yang tidak diminta (tertua ter-cache)
    # tinggal dilewati, urutan sisanya tidak berubah.
    wanted = [(kind, newest) for kind in MODELS for newest in (False, True)
              if newest or kind in missing_oldest]
    computed = await _stats_edges_compute(db, scope_ids, wanted)
    out: dict[str, tuple] = {}
    for kind in MODELS:
        if kind in missing_oldest:
            value = computed[(kind, False)]
            oldest[kind] = value
            if use_cache:
                _store_stats_oldest((kind, scope_ids), value, generation,
                                    epoch)
        out[kind] = (oldest[kind], computed[(kind, True)])
    return out


async def _compute_stats_by_olt(db: AsyncSession) -> tuple[
        dict[str, dict[int, int]], dict[str, dict[int, object]]]:
    """(hitungan, ujung tertua) baris histori per (jenis, olt_id)
    dalam satu pemindaian per jenis, untuk penyegar latar
    (putaran 165 E, digabung putaran 216 E).

    Bentuk lama penyegar menjalankan _compute_stats_counts per
    cakupan: tiap cakupan memindai kedua tabel histori penuh
    (terukur produksi 2026-12-08: 458 ms + 47.679 buffer read
    untuk satu jenis satu cakupan), jadi N cakupan membayar N
    pemindaian yang sama persis tiap 120 detik dan mengusir
    halaman panas dari shared_buffers. Join ke onus mengelompokkan
    baris yang sama per OLT pemiliknya dalam satu lintasan;
    hitungan cakupan mana pun adalah jumlah kelompok OLT-nya
    (_scope_count_from_by_olt), dan jumlah seluruh kelompok
    sama dengan count(*) tanpa cakupan karena onu_id adalah FK
    non-null ke onus. ONU ter-soft-delete tetap ikut (join tanpa
    saringan deleted_at), sama seperti subquery cakupan
    _stats_count_stmt. Jalur sinkron per permintaan tidak
    berubah: satu cakupan tetap membayar satu pemindaian yang
    sama pada kedua bentuk.

    Ujung tertua per OLT adalah min(sampled_at) kelompok yang
    sama: minimum dari minimum per ONU (bentuk probe putaran
    165) sama persis dengan minimum gabungan kelompoknya, dan
    OLT tanpa satu pun sampel tidak muncul sebagai kelompok
    (penyumbang nol/None yang sama lewat .get di penggabung
    cakupan). Bentuk probe per ONU sebelumnya membayar 4.729
    probe indeks per jenis tiap penyegaran dan terukur produksi
    2026-12-09 6,1 detik untuk kedua jenis (42.901 heap fetch
    pada probe signal: entri indeks tertua tiap ONU menunjuk
    tuple mati sisa purge, jadi probe LIMIT 1 berjalan melewati
    entri mati satu per satu), padahal lintasan count yang
    sama sudah mengunjungi setiap baris itu: min() menumpang
    agregat yang sama tanpa lintasan kedua (terukur bentuk
    gabungan 1,09-1,21 detik per jenis, sama dengan count
    saja).

    Agregasi dua tingkat (putaran 219 E): tingkat dalam
    mengelompokkan per onu_id (count + min atas indeks
    (onu_id, sampled_at) saja), tingkat luar baru bergabung ke
    onus sekali per ONU untuk mengelompokkan per OLT. Bentuk
    satu tingkat sebelumnya membayar probe hash join ke onus
    untuk SETIAP baris histori (jutaan probe per jenis tiap
    penyegaran 120 detik) padahal yang dibutuhkan dari onus
    hanya olt_id per ONU. Hasilnya identik: jumlah count per
    ONU adalah count kelompok OLT-nya dan min dari min per ONU
    adalah min kelompoknya; onu_id FK non-null ke onus jadi
    join luar tidak membuang kelompok mana pun."""
    from app.core.db import set_parallel_scan_tuning

    await set_parallel_scan_tuning(db)
    counts: dict[str, dict[int, int]] = {}
    oldest: dict[str, dict[int, object]] = {}
    for kind, model in MODELS.items():
        per_onu = (select(model.onu_id.label("onu_id"),
                          func.count().label("n"),
                          func.min(model.sampled_at).label("first"))
                   .group_by(model.onu_id)
                   .subquery())
        stmt = (select(Onu.olt_id, func.sum(per_onu.c.n),
                       func.min(per_onu.c.first))
                .select_from(per_onu)
                .join(Onu, Onu.id == per_onu.c.onu_id)
                .group_by(Onu.olt_id))
        counts[kind] = {}
        oldest[kind] = {}
        for olt_id, n, first in await db.execute(stmt):
            counts[kind][int(olt_id)] = int(n or 0)
            oldest[kind][int(olt_id)] = first
    return counts, oldest


def _scope_count_from_by_olt(by_olt: dict[int, int], scope_ids) -> int:
    """Hitungan satu cakupan dari kelompok per OLT: None berarti
    seluruh armada (jumlah semua kelompok), tuple berarti jumlah
    kelompok OLT di dalamnya; OLT tanpa baris histori menyumbang
    nol, sama seperti count ter-scope yang tidak menemukan
    barisnya."""
    if scope_ids is None:
        return sum(by_olt.values())
    return sum(by_olt.get(olt_id, 0) for olt_id in scope_ids)


def _scope_oldest_from_by_olt(by_olt: dict[int, object], scope_ids):
    """Ujung tertua satu cakupan dari kelompok per OLT: minimum
    ujung OLT-OLT di dalamnya; cakupan tanpa satu pun sampel
    (semua kelompok None atau OLT-nya tanpa baris onus) menjawab
    None, sama seperti tahap 1/2."""
    values = [by_olt[olt_id] for olt_id in scope_ids
              if by_olt.get(olt_id) is not None]
    return min(values) if values else None


async def _refresh_stats_once(session_factory=None) -> None:
    """Satu putaran penyegaran cache stats: hitungan + ujung tertua
    untuk cakupan superadmin (None) dan tiap cakupan yang sudah ada
    di cache. Generasi ditangkap sebelum hitung: invalidasi
    penghapusan di tengah putaran membuang hasil putaran ini,
    permintaan berikutnya menghitung sinkron seperti biasa.

    Satu sesi dan dua pernyataan untuk semua cakupan (putaran
    165 E, digabung 216 E): hitungan dan ujung tertua tergrup
    per OLT dalam satu pemindaian per jenis menggantikan
    pemindaian + probe yang diulang per cakupan, jadi biaya
    putaran tidak lagi tumbuh mengikuti jumlah cakupan yang
    pernah diminta. min() menumpang lintasan count yang sama,
    jadi ujung tertua selalu ikut terhitung; penyimpanannya
    tetap hanya untuk cakupan ter-scope karena cakupan None
    tidak pernah menyimpan ujung tertua."""
    # Gerbang permintaan (putaran 324 E): tanpa permintaan
    # stats dalam jendela, pemindaian histori latar hanya
    # membakar CPU untuk halaman yang tidak dibuka; cache
    # basi dihitung sinkron pada kunjungan berikutnya.
    if not _stats_demanded():
        return
    scopes = {None}
    for _kind, scope_ids in list(_stats_count_cache) + list(_stats_oldest_cache):
        scopes.add(scope_ids)
    # Tick segar dilewati tanpa sesi (putaran 450 E, pola
    # penghangat seri 447): bentuk lama memindai kedua tabel
    # histori penuh tiap tick 120 detik selama permintaan
    # stats masih dalam jendela, walau jalur sinkron stats()
    # baru saja menyimpan semua entri dan umurnya jauh dari
    # TTL 300 detik. Pemindaian hanya wajib bila ada entri
    # cakupan yang hilang, generasi ujung tertuanya basi, atau
    # umurnya mencapai TTL - interval tick, titik terakhir
    # yang masih menjamin entri tidak kedaluwarsa sebelum tick
    # berikutnya sempat menyegarkannya. Entri yang epoch
    # DB-nya tertinggal purge worker tetap tidak pernah
    # disajikan basi: jalur baca stats() menilai epoch dan
    # menghitung sinkron, tick yang dilewati hanya menunda
    # pemanasan latarnya sampai ambang umur itu.
    refresh_age = _STATS_COUNT_TTL_S - _STATS_REFRESH_INTERVAL_S
    now_mono = time.monotonic()
    fresh = True
    for scope_ids in scopes:
        for kind in MODELS:
            hit = _stats_count_cache.get((kind, scope_ids))
            if hit is None or now_mono - hit[0] >= refresh_age:
                fresh = False
                break
            if scope_ids is not None:
                oldest = _stats_oldest_cache.get((kind, scope_ids))
                if oldest is None or oldest[1] != _cache_generation \
                        or now_mono - oldest[0] >= refresh_age:
                    fresh = False
                    break
        if not fresh:
            break
    if fresh:
        return
    generation = _cache_generation
    if session_factory is None:
        from app.core.db import SessionLocal

        session_factory = SessionLocal
    async with session_factory() as db:
        epoch = await _graph_epoch(db)
        counts_by_olt, oldest_by_olt = await _compute_stats_by_olt(db)
        epoch_after = await _graph_epoch(db)
    if generation != _cache_generation or epoch_after != epoch:
        return
    for scope_ids in scopes:
        for kind in MODELS:
            _store_stats_count(
                (kind, scope_ids),
                _scope_count_from_by_olt(counts_by_olt[kind], scope_ids),
                generation, epoch)
            if scope_ids is not None:
                _store_stats_oldest(
                    (kind, scope_ids),
                    _scope_oldest_from_by_olt(oldest_by_olt[kind], scope_ids),
                    generation, epoch)


async def _stats_refresher_loop() -> None:
    while True:
        try:
            await _refresh_stats_once()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("penyegaran cache stats graph gagal; "
                          "cache lama tetap melayani")
        await asyncio.sleep(_STATS_REFRESH_INTERVAL_S)


def start_stats_refresher() -> None:
    """Mulai tugas penyegar cache Graph Data (dipanggil lifespan
    API): penyegar stats dan penghangat seri armada (putaran
    174 E). Idempoten: panggilan kedua selagi tugas hidup tidak
    membuat penyegar ganda."""
    global _stats_refresher_task, _series_warmer_task
    if _stats_refresher_task is None or _stats_refresher_task.done():
        _stats_refresher_task = asyncio.create_task(_stats_refresher_loop())
    if _series_warmer_task is None or _series_warmer_task.done():
        _series_warmer_task = asyncio.create_task(_series_warmer_loop())


async def stop_stats_refresher() -> None:
    global _stats_refresher_task, _series_warmer_task
    tasks = [t for t in (_stats_refresher_task, _series_warmer_task)
             if t is not None]
    _stats_refresher_task = None
    _series_warmer_task = None
    for task in tasks:
        task.cancel()
    for task in tasks:
        with suppress(asyncio.CancelledError):
            await task


async def _stats_edges(db: AsyncSession, model, scope_ids) -> tuple:
    """Ujung satu jenis; delegasi ke sweep gabungan supaya bentuk
    ujung hanya hidup di satu tempat."""
    kind = next(k for k, m in MODELS.items() if m is model)
    return (await _stats_edges_all(db, scope_ids))[kind]


async def stats(db: AsyncSession, user: User) -> list[GraphStat]:
    """Jumlah baris + sampel tertua/terbaru dalam cakupan OLT user, plus ukuran tabel.

    Ukuran dari `pg_total_relation_size` = seluruh tabel (tidak bisa dibagi per OLT);
    jumlah baris tetap dibatasi cakupan supaya Admin tidak melihat volume Admin lain.
    """
    # Gerbang peran service cermin router manager (putaran 121).
    require_manager(user)
    # Permintaan nyata membuka gerbang penyegar latar
    # (putaran 324 E).
    _note_stats_demand()
    scope = scope_olt_ids(user)
    # Scope dimaterialisasi sekali: jadi kunci cache hitungan yang
    # persis dan menggantikan subquery IN yang sama di tiga query.
    scope_ids = None if scope is None else tuple(
        sorted(int(i) for i in (await db.execute(scope)).scalars()))
    # Ukuran tabel global hanya untuk Superadmin: untuk scope terbatas
    # angka itu membocorkan volume tenant lain dan berpasangan
    # menyesatkan dengan hitungan baris ter-scope di sampingnya.
    # Kedua ukuran menumpang statement ujung di bawah (putaran
    # 565 E, menggantikan statement ukuran tersendiri putaran 57).
    sizes: dict[str, int | None] = {}
    # Ujung kedua jenis dalam satu pernyataan (sweep probe gabungan):
    # bentuk lama membayar satu sweep armada per jenis pada tiap muat
    # halaman Graph Data ter-scope. Jalur ter-scope kini membaca
    # ujung terbaru hidup dan ujung tertua dari cache (putaran 162
    # E); tanpa cakupan probe ujung indeksnya sudah <2 ms sehingga
    # bentuk gabungan lama dipertahankan apa adanya.
    # Satu bacaan epoch untuk penilaian hit ujung tertua dan
    # hitungan ter-scope (putaran 346 E): bentuk lama membaca
    # baris settings epoch yang sama dua kali per muat stats,
    # sekali di _stats_edges_scoped dan sekali di
    # _stats_counts. Jalur tanpa cakupan tidak menilai hit
    # ujung tertua, jadi epochnya tetap dibaca _stats_counts
    # sendiri; sesi non-Postgres tidak memakai cache dan
    # tidak membaca epoch sama sekali.
    epoch = None
    if scope_ids == ():
        edges = {}
    elif scope_ids is None:
        edges, sizes = await _stats_edges_all(
            db, scope_ids, with_sizes=True)
    else:
        if _is_postgres(db):
            epoch = await _graph_epoch(db)
        edges = await _stats_edges_scoped(db, scope_ids, epoch=epoch)
    # Kedua hitungan dalam satu pernyataan (jenis segar dari cache
    # tidak dihitung ulang): bentuk lama membayar satu round trip
    # count per jenis pada tiap muat dingin Graph Data.
    counts = {} if scope_ids == () else await _stats_counts(
        db, scope_ids, epoch=epoch)
    out: list[GraphStat] = []
    for kind, model in MODELS.items():
        if scope_ids == ():
            rows, oldest, newest = 0, None, None
        else:
            rows = counts[kind]
            oldest, newest = edges[kind]
        size = sizes.get(kind)
        out.append(GraphStat(kind=kind, rows=rows or 0, oldest_at=oldest, newest_at=newest,
                             size_bytes=int(size) if size is not None else None))
    return out


MAX_DELETE_DAYS = 366


def _window(date_from: date, date_to: date) -> tuple[datetime, datetime]:
    """Rentang tanggal WIB inklusif -> batas waktu [awal hari, awal hari berikutnya)."""
    # Gerbang tipe cermin skema GraphDeleteRequest (date): teks
    # atau nilai lain dari pemanggil non-router sebelumnya
    # meledak TypeError pada perbandingan di bawah, dan datetime
    # meledak saat dibandingkan dengan date hari ini. Datetime
    # dijatuhkan ke tanggalnya seperti koersi Pydantic (142).
    checked: list[date] = []
    for label, value in (("date_from", date_from), ("date_to", date_to)):
        if isinstance(value, datetime):
            value = value.date()
        if not isinstance(value, date):
            raise ValidationAppError(
                f"{label} must be a date: {short_repr(value)}")
        checked.append(value)
    date_from, date_to = checked
    if date_from > date_to:
        raise ValidationAppError("Start date must not be after end date")
    if (date_to - date_from).days + 1 > MAX_DELETE_DAYS:
        # Satu panggilan hapus dibatasi setahun: recompute rollup dan
        # batch hapus rentang tak terbatas bisa menahan worker dan
        # transaksi sangat lama. Penghapusan lebih panjang diulang
        # per tahun oleh operator.
        raise ValidationAppError(
            f"Maximum delete range is {MAX_DELETE_DAYS} days per call; "
            "repeat per year for longer ranges")
    today = datetime.now(WIB).date()
    if date_to > today:
        raise ValidationAppError("End date must not be in the future")
    start = datetime.combine(date_from, datetime.min.time(), tzinfo=WIB)
    end = datetime.combine(date_to + timedelta(days=1), datetime.min.time(), tzinfo=WIB)
    return start, end


async def _onu_ids(db: AsyncSession, user: User, olt_id: int | None,
                   onu_serial: str | None = None, *, include_deleted: bool = False):
    if olt_id is not None:
        # Id kanonis sebelum perbandingan kolom mana pun (putaran
        # 121): bool menyamar OLT 1 dan id raksasa meledak galat
        # tipe bigint bagi pemanggil non-router.
        olt_id = payload_id(olt_id, "olt_id")
    if onu_serial is not None:
        # Serial terisi tetapi kosong sesudah strip bukan "semua scope":
        # klien yang bermaksud per ONU tidak boleh melebar diam-diam
        # menjadi hapus/seri seluruh scope. Tanpa serial sama sekali
        # (None) tetap berarti semua scope secara eksplisit.
        # require_serial menilai tipe/batas 50/karakter kontrol
        # cermin skema GraphDeleteRequest dan SerialPath (142).
        onu_serial = require_serial(onu_serial)
        if not onu_serial:
            raise ValidationAppError(
                "Serial Number must not be empty; clear the field "
                "for all-ONU scope")
    if onu_serial:
        scope = scope_olt_ids(user)
        # Serial bisa dipakai ulang sesudah soft-delete: baris aktif
        # adalah pemilik serial sekarang. Tanpa filter deleted_at,
        # serial terpakai ulang menghasilkan dua baris dan galat palsu
        # "terdaftar di lebih dari satu OLT". Jalur hapus histori boleh
        # menjangkau baris terhapus (include_deleted) supaya histori
        # ONU yang sudah dihapus tetap bisa dibersihkan manual.
        canonical = normalize_serial(onu_serial)

        # Satu statement untuk empat tingkat preferensi lama
        # (aktif-eksak, aktif-lipat, terhapus-eksak,
        # terhapus-lipat; putaran 189 E): predikat upper() seek
        # lewat indeks ekspresi serial, urutan (terhapus, eksak)
        # menaruh tingkat terbaik di depan, dan LIMIT 2 cukup
        # untuk menilai ambiguitas tingkat itu di Python. Bentuk
        # lama membayar sampai empat statement berurutan pada
        # serial tak ditemukan jalur hapus histori dan dua pada
        # serial berhuruf campuran, di tiap muat seri per ONU.
        deleted_flag = case((Onu.deleted_at.is_not(None), 1), else_=0)
        exact_flag = case((Onu.serial_number == canonical, 0), else_=1)
        stmt = select(Onu.id, deleted_flag, exact_flag).where(
            func.upper(Onu.serial_number) == canonical)
        if not include_deleted:
            stmt = stmt.where(Onu.deleted_at.is_(None))
        if scope is not None:
            stmt = stmt.where(Onu.olt_id.in_(scope))
        if olt_id is not None:
            # Serial hanya unik per OLT: filter OLT yang dikirim pemanggil
            # harus ikut menentukan, bukan diabaikan jalur serial ini.
            stmt = stmt.where(Onu.olt_id == olt_id)
        tiers = [(int(row[0]), int(row[1]), int(row[2]))
                 for row in await db.execute(
                     stmt.order_by(deleted_flag, exact_flag).limit(2))]
        found = [tiers[0][0]] if tiers else []
        if len(tiers) > 1 and tiers[0][1:] == tiers[1][1:]:
            found = [tiers[0][0], tiers[1][0]]
        if not found:
            raise NotFoundError(f"ONU {onu_serial} not found")
        if len(found) > 1:
            # Serial yang sama terdaftar di dua OLT dalam scope: memilih
            # salah satu diam-diam menampilkan grafik ONU yang salah, dan
            # scalar_one_or_none lama meledak 500. Tolak jujur.
            raise ValidationAppError(
                f"Serial {onu_serial} is registered on more than one OLT; "
                "specify olt_id")
        # Daftar konkret, bukan subquery id == id yang baru
        # ditemukan (putaran 513 E): semua pemanggil aplikasi
        # langsung mematerialisasi hasil _onu_ids, jadi bentuk
        # subquery membayar statement kedua per seri per ONU
        # (12 per halaman grafik) dan per hapus histori serial
        # hanya untuk membaca kembali id ini.
        return found
    # Cakupan tanpa serial/OLT: subquery ONU yang boleh
    # disentuh, atau None = semua ONU (Superadmin tanpa
    # filter). OLT di luar cakupan dijawab 404 di cabang
    # olt_id di bawah, pola endpoint ONU/OLT lain (PRD 3.7).
    scope = scope_olt_ids(user)
    if olt_id is not None:
        # Superadmin (scope None) boleh menyentuh histori OLT yang sudah dihapus:
        # dulu filter deleted_at membuat hapus manual untuk OLT terhapus selalu 404
        # dan, bila retensi diset 0, historinya yatim permanen. Non-superadmin
        # tetap dibatasi scope + OLT yang belum dihapus.
        # Gerbang dan daftar id dalam satu statement (putaran
        # 531 E, pola cabang serial putaran 513): bentuk lama
        # membaca gerbang sebagai scalar terpisah lalu
        # mengembalikan subquery id yang langsung dimaterialisasi
        # semua pemanggil, dua statement per seri per OLT,
        # pratinjau/hapus histori per OLT, dan seri PON. Outer
        # join membedakan ketiganya dari baris yang sama: tanpa
        # baris berarti OLT hilang/di luar cakupan (404), baris
        # ber-Onu NULL berarti OLT sah tanpa ONU (daftar
        # kosong), sisanya daftar id konkret. ONU terhapus tetap
        # ikut seperti subquery lama (tanpa saringan
        # onus.deleted_at) supaya histori-nya tetap terjangkau.
        stmt = (select(Onu.id, Olt.id)
                .select_from(Olt)
                .outerjoin(Onu, Onu.olt_id == Olt.id)
                .where(Olt.id == olt_id))
        if scope is not None:
            stmt = stmt.where(Olt.deleted_at.is_(None),
                              Olt.id.in_(scope))
        rows = list(await db.execute(stmt))
        if not rows:
            raise NotFoundError(f"OLT {olt_id} not found")
        return [int(onu_id) for onu_id, _olt_id in rows
                if onu_id is not None]
    if scope is None:
        return None
    return select(Onu.id).where(Onu.olt_id.in_(scope))


def _onu_id_in(db, column, onu_ids, param_name: str = "onu_ids_any"):
    """Filter cakupan ONU sebagai ANY(array) di Postgres, IN di sesi lain.

    Delegasi ke core.db.id_in (putaran 123): bentuk ANY/IN hanya
    hidup di satu tempat untuk filter rollup, seri mentah, armada,
    anti-join cakupan, rentang hapus, dan jalur sinkron/sampler.
    Daftar id termaterialisasi bisa berisi ribuan id (satu OLT
    penuh): IN (daftar) mengembang menjadi ribuan bind parameter
    yang di-parse ulang tiap panggilan (terukur lokal putaran 66:
    105 ms dengan IN, 47 ms dengan ANY pada data yang sama)."""
    from app.core.db import id_in

    return id_in(db, column, onu_ids, param_name)


def _onu_id_not_in(db, column, onu_ids, param_name: str):
    """Negasi _onu_id_in untuk pengecualian daftar tak tercakup
    dari bagian rollup (putaran 328 E328-2); None bila daftar
    kosong/None supaya bentuk statement tidak berubah."""
    if not onu_ids:
        return None
    return ~_onu_id_in(db, column, list(onu_ids), param_name)


def _range_filter(model, start: datetime, end: datetime, onu_ids, db=None,
                  param_name: str = "range_onu_ids"):
    conds = [model.sampled_at >= start, model.sampled_at < end]
    if onu_ids is not None:
        conds.append(_onu_id_in(db, model.onu_id, onu_ids, param_name))
    return conds


async def _write_dirty_marker(db: AsyncSession, start: datetime, end: datetime,
                              kinds, onu_ids: list[int] | None,
                              purge_before: datetime | None = None) -> str:
    """Tulis penanda jendela kotor; pemanggil yang commit (commit harus
    terjadi sebelum penghapusan mentah berbatch dimulai)."""
    key = DIRTY_PREFIX + uuid.uuid4().hex
    value: dict = {
        "start": start.isoformat(), "end": end.isoformat(),
        "kinds": list(kinds),
        "onu_ids": [int(i) for i in onu_ids] if onu_ids is not None else None,
        # Fase deleting: penghapusan mentah masih berjalan, refresh
        # tidak boleh menyembuhkan lalu membuang penanda ini di tengah
        # batch. Pemanggil memajukannya ke ready sesudah batch selesai
        # (_mark_dirty_ready) dan memperbarui updated_at per tahap.
        "phase": "deleting",
        "updated_at": datetime.now(UTC).isoformat(),
    }
    if purge_before is not None:
        value["purge_before"] = purge_before.isoformat()
    db.add(Setting(key=key, value=value,
                   description="Jendela rollup graph menunggu hitung ulang"))
    await db.flush()
    # Epoch naik dalam transaksi penanda yang sama (putaran
    # 328 E328-4): proses lain melihat epoch baru persis saat
    # penanda ini commit, sebelum batch hapus pertama.
    await _bump_graph_epoch(db)
    return key


async def _mark_dirty_ready(db: AsyncSession, key: str) -> None:
    """Majukan penanda ke fase ready (batch hapus selesai) dan commit:
    refresh boleh menyembuhkannya mulai titik ini."""
    # Satu UPDATE bersyarat seperti _dirty_heartbeat (putaran
    # 121): penanda rusak (bukan objek JSON) tidak disentuh
    # karena _parse_dirty_marker membacanya sebagai rusak dan
    # refresh membuangnya; menulis phase ke dict kosong justru
    # menghilangkan start/end/kinds-nya. Baris yang sudah hilang
    # menghasilkan 0 baris dan tidak ada commit paksa.
    result = await db.execute(
        update(Setting)
        .where(Setting.key == key,
               func.jsonb_typeof(Setting.value) == "object")
        .values(value=Setting.value.op("||")(
            func.jsonb_build_object(
                "phase", "ready",
                "updated_at", datetime.now(UTC).isoformat()))))
    if result.rowcount:
        await db.commit()


async def _dirty_heartbeat(db: AsyncSession, key: str) -> None:
    # Satu UPDATE bersyarat, bukan get+ubah+commit (putaran 121):
    # refresh yang menghapus penanda basi tepat di antara get dan
    # flush membuat UPDATE ORM mengenai 0 baris dan melempar
    # StaleDataError yang membatalkan sisa batch hapus. Di sini
    # baris yang sudah hilang menghasilkan 0 baris terpengaruh dan
    # heartbeat diam: tidak ada lagi penanda yang perlu dijaga.
    # Syarat jsonb_typeof menjaga penanda rusak (bukan objek)
    # tetap tidak disentuh, sama seperti pemeriksaan dict lama.
    await db.execute(
        update(Setting)
        .where(Setting.key == key,
               func.jsonb_typeof(Setting.value) == "object")
        .values(value=Setting.value.op("||")(
            func.jsonb_build_object(
                "updated_at", datetime.now(UTC).isoformat()))))
    await db.commit()


async def _clear_dirty_marker(db: AsyncSession, key: str) -> None:
    await db.execute(delete(Setting).where(Setting.key == key))
    # Epoch naik dalam transaksi pembersihan yang sama:
    # cache pra-purge proses lain tidak hidup lagi sesudah
    # penanda hilang (putaran 328 E328-4).
    await _bump_graph_epoch(db)


async def _setting_epoch(db: AsyncSession, key: str) -> int:
    """Epoch settings DB lintas proses; 0 pada sesi
    non-Postgres atau baris epoch belum ada/rusak.

    Sesi fake tes yang menyamar Postgres lewat dialect semu
    tidak punya scalar/sync_session sesi nyata: epoch 0
    konsisten untuknya (cache fake memang tidak lintas
    proses), bukan AttributeError di tengah jalur cache."""
    if not _is_postgres(db) or not callable(getattr(db, "scalar", None))\
            or getattr(db, "sync_session", None) is None:
        return 0
    value = await db.scalar(
        select(Setting.value).where(Setting.key == key))
    return _epoch_from_value(value)


def _epoch_from_value(value: object) -> int:
    """Nilai baris settings epoch -> epoch sah, 0 bila rusak.
    Satu definisi untuk bacaan epoch satuan dan bacaan gabungan
    penanda kotor + epoch (putaran 343)."""
    if isinstance(value, dict):
        epoch = value.get("epoch")
        if isinstance(epoch, int) and not isinstance(epoch, bool)\
                and epoch >= 0:
            return epoch
    return 0


async def _graph_epoch(db: AsyncSession) -> int:
    """Epoch graph DB lintas proses (putaran 328 E328-4)."""
    return await _setting_epoch(db, GRAPH_EPOCH_KEY)


async def _fleet_epoch(db: AsyncSession) -> int:
    """Epoch mutasi armada ONU lintas proses (putaran 329
    B329-1), dinaikkan trigger DB migrasi 069."""
    return await _setting_epoch(db, FLEET_EPOCH_KEY)


async def _bump_graph_epoch(db: AsyncSession) -> None:
    """Naikkan epoch graph DB atomik dalam transaksi pemanggil.

    Upsert satu statement: dua penulis bersamaan terserialisasi
    pada baris epoch yang sama, dan kenaikan hanya terlihat
    proses lain sesudah transaksi pemanggil commit bersama
    perubahan yang diwakilinya (penanda/recompute/pembersihan).
    Sesi non-Postgres melewatinya (cache lintas proses hanya
    hidup di Postgres nyata)."""
    if not _is_postgres(db) or getattr(db, "sync_session", None) is None:
        return
    # Epoch rusak (teks/float/bool/negatif/raksasa dari edit
    # manual atau rollback) dinilai 0 seperti pembaca
    # _setting_epoch (B335-1): cast ::bigint polos meledak di
    # transaksi pemanggil, sehingga baris turunan cache bisa
    # memblokir penanda/recompute/pembersihan. Hanya bilangan
    # bulat non-negatif <=18 digit yang diteruskan ke cast;
    # sisanya ditulis ulang mulai 1, yang tetap membatalkan
    # cache lama (pembaca melihat 0 -> 1). Ekspresi yang sama
    # dipakai trigger epoch armada migrasi 070.
    await db.execute(text(
        "INSERT INTO settings (key, value, description, updated_at) "
        "VALUES (:key, jsonb_build_object('epoch', 1), "
        ":description, now()) "
        "ON CONFLICT (key) DO UPDATE SET "
        "value = jsonb_build_object('epoch', "
        "(CASE WHEN jsonb_typeof(settings.value->'epoch') = 'number' "
        "AND settings.value->>'epoch' ~ '^[0-9]{1,18}$' "
        "THEN (settings.value->>'epoch')::bigint ELSE 0 END) + 1), "
        "updated_at = now()"),
        {"key": GRAPH_EPOCH_KEY,
         "description": "Epoch cache graph lintas proses"})


def _parse_dirty_marker(value: object) -> dict | None:
    """Penanda tersimpan -> dict ternormalisasi, atau None bila rusak
    (baris settings diedit manual). Penanda rusak tidak bisa menyembuhkan
    apa pun; refresh membuangnya sesudah mencatat, dan selama ia ada
    _rollup_ready menjawab tidak siap supaya seri memakai jalur mentah."""
    if not isinstance(value, dict):
        return None
    try:
        # kinds wajib daftar JSONB seperti onu_ids: dict
        # {"traffic": 1} sebelumnya terbaca ["traffic"] lewat
        # iterasi kunci. Duplikat didupe urutan kemunculan
        # pertama (putaran 477 E): refresh_rollup mengulang
        # recompute per entri kinds, jadi penanda suntingan
        # manual berkinds ["traffic"] * 1000 menghitung ulang
        # jendela yang sama seribu kali per siklus; penulis
        # sah tidak pernah menulis duplikat. Sapuan berhenti
        # begitu semua jenis dikenal terkumpul.
        raw_kinds = value["kinds"]
        if not isinstance(raw_kinds, list):
            return None
        kinds = []
        for k in raw_kinds:
            if k in MODELS and k not in kinds:
                kinds.append(k)
                if len(kinds) == len(MODELS):
                    break
        if not kinds:
            return None
        onu_ids = value.get("onu_ids")
        if onu_ids is not None and not isinstance(onu_ids, list):
            return None
        # Anggota bukan int sejati (bool, float 1.5) sebelumnya
        # dipotong int() diam-diam menjadi id ONU lain: cakupan
        # penanda berubah tanpa galat dan penyembuhan menghitung
        # ulang ONU yang salah (putaran 199).
        if onu_ids is not None and any(
                isinstance(i, bool) or not isinstance(i, int)
                for i in onu_ids):
            return None
        # Batas kewajaran penanda (putaran 265): penulis sah
        # membatasi hapus manual 366 hari dan penanda purge satu
        # bucket, tetapi penanda suntingan manual ber-jendela
        # seabad membuat refresh berputar puluhan ribu recompute
        # per hari tiap siklus, id di atas bigint meledakkan
        # binding ANY sehingga penanda dicoba ulang selamanya,
        # dan purge_before jauh di masa depan menghapus rollup
        # melampaui jendela recompute. Di luar batas = penanda
        # rusak, dibuang jalur yang sudah ada.
        if onu_ids is not None and (
                len(onu_ids) > 100_000
                or any(not 1 <= i <= 9_223_372_036_854_775_807
                       for i in onu_ids)):
            return None

        def _aware(raw: object) -> datetime:
            # Semua cap penanda wajib berzona: aplikasi selalu
            # menulis isoformat UTC berzona, jadi cap naif hanya
            # lahir dari edit manual dan penandanya rusak.
            # start/end naif sudah ditolak sejak awal, tetapi
            # updated_at/purge_before naif sebelumnya lolos:
            # updated_at naif meledak TypeError pada perbandingan
            # umur di refresh_rollup (di luar try per penanda,
            # jadi seluruh refresh berhenti) dan purge_before
            # naif terkoersi zona sesi pada DELETE SQL
            # (putaran 199). Ketat yang sama untuk keempatnya.
            parsed = datetime.fromisoformat(raw)  # type: ignore[arg-type]
            if parsed.tzinfo is None:
                raise ValueError("cap penanda tanpa zone")
            return parsed

        start = _aware(value["start"])
        end = _aware(value["end"])
        if end <= start:
            return None
        if end - start > timedelta(days=400):
            return None
        purge_before = (_aware(value["purge_before"])
                        if value.get("purge_before") else None)
        if purge_before is not None and purge_before > end + ROLLUP_BUCKET:
            return None
        updated = value.get("updated_at")
        return {
            "start": start,
            "end": end,
            "kinds": kinds,
            # Duplikat onu_ids didupe urutan kemunculan pertama
            # (putaran 477 E, pola kinds di atas): salinan yang
            # sama hanya menggembungkan ANY(array) recompute
            # dan set _marker_blocks per penilaian seri.
            "onu_ids": (list(dict.fromkeys(onu_ids))
                        if onu_ids is not None else None),
            "purge_before": purge_before,
            # Penanda lama tanpa fase dianggap ready (perilaku lama).
            "phase": value.get("phase") if value.get("phase") in ("deleting", "ready") else "ready",
            "updated_at": (_aware(updated)
                           if isinstance(updated, str) else None),
        }
    except (KeyError, TypeError, ValueError):
        return None


def _deleting_marker_live(now: datetime,
                          updated: datetime | None) -> bool:
    """Penanda fase deleting masih dijaga proses penghapus hidup?

    Heartbeat penghapus memperbarui updated_at tiap batch, jadi
    umur 0..30 menit berarti penghapusan masih berjalan dan
    penyembuhan harus menunggu. Cap masa depan (edit manual/jam
    melompat) sebelumnya menghasilkan umur negatif yang selalu
    < 30 menit, sehingga penanda deleting tidak pernah
    disembuhkan dan rollup jendelanya basi permanen (putaran
    199): umur negatif dinilai basi, sama seperti cap yang
    hilang.
    """
    if updated is None:
        return False
    age = now - updated
    return timedelta(0) <= age < timedelta(minutes=30)


async def _dirty_markers(db: AsyncSession) -> list[tuple[str, dict | None]]:
    rows = (await db.execute(
        select(Setting.key, Setting.value)
        .where(Setting.key.startswith(DIRTY_PREFIX, autoescape=True)))).all()
    return [(key, _parse_dirty_marker(value)) for key, value in rows]


async def _dirty_markers_and_epoch(
        db: AsyncSession) -> tuple[list[tuple[str, dict | None]], int]:
    """(penanda kotor, epoch graph DB) dalam SATU statement.

    Keduanya baris settings yang selalu dinilai bersama pada
    jalur seri (kurung konsistensi _series_bracket dan penilaian
    hit cache series): bentuk lama membayar dua round trip
    berurutan per kurung, dan kurung dibaca dua kali per
    hitungan segar (putaran 343 E). Satu statement juga membaca
    keduanya dari potret yang sama, lebih ketat dari dua bacaan
    berurutan. Sesi fake/non-Postgres mempertahankan bentuk lama
    persis (_dirty_markers yang bisa dipalsukan tes, epoch 0
    dari _graph_epoch)."""
    if not _is_postgres(db) or not callable(getattr(db, "execute", None))\
            or getattr(db, "sync_session", None) is None:
        return await _dirty_markers(db), await _graph_epoch(db)
    rows = (await db.execute(
        select(Setting.key, Setting.value).where(or_(
            Setting.key == GRAPH_EPOCH_KEY,
            Setting.key.startswith(DIRTY_PREFIX, autoescape=True))))).all()
    markers = []
    epoch = 0
    for key, value in rows:
        if key == GRAPH_EPOCH_KEY:
            epoch = _epoch_from_value(value)
        else:
            markers.append((key, _parse_dirty_marker(value)))
    return markers, epoch


async def _materialize_onu_ids(db: AsyncSession, onu_ids) -> list[int] | None:
    """Subquery cakupan -> daftar id konkret (None tetap None = semua ONU).

    Penanda kotor harus menyimpan cakupan yang bisa dimainkan ulang oleh
    refresh sistem tanpa konteks pengguna, jadi subquery scope pengguna
    dibekukan menjadi daftar id di titik hapus. Jalur seri memakai
    pembekuan yang sama sekali per request (putaran 48): subquery
    cakupan yang sama sebelumnya dievaluasi ulang di probe cakupan
    rollup, agregasi baris, dan kunci fleet (yang mematerialisasinya
    sendiri), jadi satu request bisa membaca potret cakupan yang
    berbeda antar tahap. Daftar kosong sah: tidak ada ONU dalam
    cakupan, tidak ada yang dihapus/ditampilkan. Daftar id yang
    sudah konkret (cabang serial _onu_ids, putaran 513 E)
    diteruskan apa adanya tanpa menyentuh DB."""
    if onu_ids is None:
        return None
    if isinstance(onu_ids, (list, tuple)):
        return [int(i) for i in onu_ids]
    return [int(i) for i in (await db.execute(onu_ids)).scalars().all()]


async def _by_olt(db: AsyncSession, kinds: list[str], start: datetime, end: datetime,
                  onu_ids) -> list[GraphDeleteByOlt]:
    """Rincian hitungan per OLT untuk jenis-jenis yang diminta. Filter yang sama
    dengan hitungan total (rentang + cakupan user), jadi Admin hanya melihat
    OLT dalam scope-nya. OLT tanpa baris di rentang ini tidak muncul.

    Agregasi dua tingkat (putaran 219 E, pola _compute_stats_by_olt):
    count per onu_id atas rentang dulu, baru join onus/olts sekali
    per ONU. Bentuk satu tingkat membayar probe join ke onus untuk
    setiap baris histori dalam rentang (pratinjau hapus 30 hari =
    jutaan probe) padahal yang dibutuhkan dari onus hanya olt_id
    per ONU; jumlah count per ONU identik dengan count kelompok
    OLT-nya karena onu_id FK ke tepat satu baris onus."""
    merged: dict[int, dict] = {}
    for kind in dict.fromkeys(kinds):
        model = MODELS[kind]
        per_onu = (select(model.onu_id.label("onu_id"),
                          func.count().label("n"))
                   .where(*_range_filter(model, start, end, onu_ids, db))
                   .group_by(model.onu_id)
                   .subquery())
        stmt = (
            select(Onu.olt_id, Olt.name, func.sum(per_onu.c.n))
            .select_from(per_onu)
            .join(Onu, Onu.id == per_onu.c.onu_id)
            .outerjoin(Olt, Olt.id == Onu.olt_id)
            .group_by(Onu.olt_id, Olt.name)
            .order_by(Onu.olt_id)
        )
        for olt_id, olt_name, count in await db.execute(stmt):
            row = merged.setdefault(olt_id, {"olt_name": olt_name, "deleted": {}})
            row["deleted"][kind] = int(count or 0)
    out = []
    for olt_id in sorted(merged):
        row = merged[olt_id]
        out.append(GraphDeleteByOlt(
            olt_id=olt_id, olt_name=row["olt_name"],
            deleted=row["deleted"], total=sum(row["deleted"].values())))
    return out


async def preview_delete(db: AsyncSession, body, user: User) -> GraphDeleteResult:
    # Gerbang peran service cermin router manager (putaran 121).
    require_manager(user)
    _require_kinds(getattr(body, "kinds", None))
    # getattr ber-default: badan non-skema tanpa date_from/olt_id
    # sebelumnya meledak AttributeError 500; _window dan _onu_ids
    # menilai None secara jujur (422 / tanpa filter OLT).
    start, end = _window(getattr(body, "date_from", None),
                         getattr(body, "date_to", None))
    # Satu snapshot REPEATABLE READ untuk seluruh pratinjau
    # (putaran 324 E, pola dashboard): _by_olt menembak satu
    # statement per jenis, dan sampler yang menyisip di antara
    # keduanya membuat total dua jenis berasal dari dua saat
    # berbeda. Transaksi sesi sudah dimulai jalur auth, jadi
    # akhiri dulu (rollback) lalu tetapkan karakteristiknya
    # sebelum query pertama; viewer disalin sebagai objek
    # lepas karena rollback meng-expire objek sesi. Hanya
    # sesi Postgres nyata: fake tes tidak punya transaksi.
    from app.core.db import begin_read_snapshot

    viewer = await begin_read_snapshot(db, user)
    # Cakupan dimaterialisasi sekali seperti delete_range: _by_olt
    # menembak satu query per jenis, dan subquery cakupan yang sama
    # tidak perlu dievaluasi ulang di tiap jenis.
    onu_ids = await _materialize_onu_ids(
        db, await _onu_ids(db, viewer, getattr(body, "olt_id", None),
                           getattr(body, "onu_serial", None),
                           include_deleted=True))
    # Hitungan total diturunkan dari rincian per OLT: FK onu_id
    # menjamin tiap baris histori bergabung ke tepat satu ONU, jadi
    # jumlah per OLT identik dengan hitungan total tanpa memindai
    # rentang yang sama dua kali per jenis (E5).
    by_olt = await _by_olt(db, body.kinds, start, end, onu_ids)
    counts: dict[str, int] = {kind: 0 for kind in dict.fromkeys(body.kinds)}
    for row in by_olt:
        for kind, n in row.deleted.items():
            counts[kind] = counts.get(kind, 0) + n
    return GraphDeleteResult(deleted=counts, total=sum(counts.values()), by_olt=by_olt)


async def delete_range(db: AsyncSession, body, user: User) -> GraphDeleteResult:
    """Hard-delete. Tidak ada undo, jadi UI wajib memakai pratinjau + konfirmasi."""
    # Gerbang peran service cermin router manager (putaran 121):
    # jalur hapus histori tidak boleh terjangkau pemanggil
    # non-router berperan user.
    require_manager(user)
    # Jenis asing ditolak sebelum penanda kotor ditulis: penanda itu
    # di-commit sebelum batch hapus pertama, jadi KeyError di tengah
    # loop jenis meninggalkan penanda tanpa penghapusan.
    _require_kinds(getattr(body, "kinds", None))
    start, end = _window(getattr(body, "date_from", None),
                         getattr(body, "date_to", None))
    onu_ids = await _materialize_onu_ids(
        db, await _onu_ids(db, user, getattr(body, "olt_id", None),
                           getattr(body, "onu_serial", None),
                           include_deleted=True))
    # Konfirmasi dinilai sesudah scope cakupan dinilai
    # (putaran 325 A325-6): olt_id/serial hantu atau di luar
    # scope menjawab 404, bukan 422 konfirmasi. Tetap
    # sebelum penanda kotor ditulis di bawah.
    if getattr(body, "confirm", False) is not True:
        raise ValidationAppError(
            "Deleting graph data requires explicit confirmation (confirm=true); "
            "run the preview first, then confirm")
    kinds = tuple(dict.fromkeys(body.kinds))
    # Penanda kotor di-commit sebelum batch hapus pertama: sesudah titik
    # ini histori mentah bisa hilang sebagian per batch, dan rollup
    # jendela ini wajib dihitung ulang walau recompute di bawah gagal.
    marker_key = await _write_dirty_marker(db, start, end, kinds, onu_ids)
    await db.commit()
    # Rincian per OLT dihitung dari baris yang BENAR-BENAR terhapus
    # (DELETE ... RETURNING per batch), bukan potret sebelum hapus:
    # baris yang disisipkan sampler bersamaan dengan penghapusan
    # berbatch membuat potret lama tidak menjumlah ke total.
    counts: dict[str, int] = {}
    merged: dict[int, dict[str, int]] = {}
    actor_id = user.id  # dibaca sebelum rollback potensial mengedaluarsakan objek user
    try:
        for kind in dict.fromkeys(body.kinds):
            model = MODELS[kind]
            # Kemajuan per batch yang sudah ter-commit dicatat di
            # progress (putaran 115): batch berikutnya yang gagal
            # tidak boleh menghapus hitungan batch sebelumnya dari
            # jejak audit parsial di bawah.
            progress: dict = {"total": 0, "per_olt": {}}
            counts[kind] = 0
            try:
                counts[kind], per_olt = await _delete_batched_by_olt(
                    db, model, _range_filter(model, start, end, onu_ids, db),
                    progress=progress,
                    heartbeat=lambda: _dirty_heartbeat(db, marker_key))
            except Exception:
                counts[kind] = progress["total"]
                for olt_id, n in progress["per_olt"].items():
                    merged.setdefault(olt_id, {})[kind] = n
                raise
            for olt_id, n in per_olt.items():
                merged.setdefault(olt_id, {})[kind] = n
    except Exception:
        # Batch gagal di tengah: batch sebelumnya sudah ter-commit,
        # jadi catat kegagalan dengan hitungan parsial dan penanda
        # yang tetap ada, lalu lempar ulang. Tanpa log ini penghapusan
        # parsial tidak meninggalkan jejak audit.
        await db.rollback()
        await activity_log_repo.log_activity(
            db, action="graph_data.delete", entity_type="graph_data", success=False,
            user_id=actor_id, olt_id=body.olt_id,
            after={"kinds": list(kinds),
                   "date_from": body.date_from.isoformat(),
                   "date_to": body.date_to.isoformat(),
                   "olt_id": body.olt_id,
                   "onu_serial": getattr(body, "onu_serial", None),
                   "deleted": counts, "total": sum(counts.values()),
                   "rollup_pending": True, "partial": True},
        )
        await db.commit()
        # Batch sebelumnya sudah ter-commit: hitungan stats tersimpan
        # tidak lagi menggambarkan tabel.
        _invalidate_stats_counts()
        raise
    await _mark_dirty_ready(db, marker_key)
    _invalidate_stats_counts()
    names = {}
    if merged:
        names = {oid: name for oid, name in await db.execute(
            select(Olt.id, Olt.name).where(Olt.id.in_(sorted(merged))))}
    by_olt = [GraphDeleteByOlt(olt_id=oid, olt_name=names.get(oid),
                               deleted=merged[oid],
                               total=sum(merged[oid].values()))
              for oid in sorted(merged)]
    # Rollup adalah turunan histori mentah: jendela yang baru dihapus
    # dihitung ulang dari sisa mentah supaya grafik tidak menampilkan
    # data yang sudah dihapus operator. Kegagalan recompute TIDAK
    # membatalkan penghapusan (mentahnya sudah ter-commit per batch):
    # penanda kotor dibiarkan supaya refresh berikutnya menyembuhkan
    # jendela ini, dan selama penanda ada seri memakai agregasi mentah.
    rollup_pending = False
    try:
        # Recompute per potongan hari dengan commit per potongan:
        # jendela lebar tidak menjadi satu transaksi besar yang
        # kegagalan potongan terakhirnya membatalkan potongan awal.
        chunk = _floor_bucket(start)
        win_end = _ceil_bucket(end)
        while chunk < win_end:
            chunk_end = min(chunk + timedelta(days=1), win_end)
            await recompute_rollup(db, chunk, chunk_end, onu_ids=onu_ids, kinds=kinds)
            await db.commit()
            chunk = chunk_end
        # Tingkat kasar jendela yang sama diturunkan ulang dari
        # tingkat halus yang baru dihitung ulang, cakupan yang sama.
        await recompute_coarse_rollup(db, start, end, onu_ids=onu_ids,
                                      kinds=kinds)
        await db.commit()
        await _clear_dirty_marker(db, marker_key)
    except Exception:
        await db.rollback()
        rollup_pending = True
        log.exception("recompute rollup sesudah hapus graph gagal; "
                      "penanda kotor %s ditinggalkan untuk refresh", marker_key)
        # Penanda bisa sudah hilang (disembuhkan refresh dari fase
        # deleting yang basi): tulis ulang supaya jendela ini tetap
        # disembuhkan refresh berikutnya, bukan rollup basi permanen.
        if await db.get(Setting, marker_key) is None:
            marker_key = await _write_dirty_marker(db, start, end, kinds, onu_ids)
            await _mark_dirty_ready(db, marker_key)
    await activity_log_repo.log_activity(
        db, action="graph_data.delete", entity_type="graph_data", success=True,
        user_id=actor_id, olt_id=body.olt_id,
        after={"kinds": list(kinds),
               "date_from": body.date_from.isoformat(), "date_to": body.date_to.isoformat(),
               "olt_id": body.olt_id,
               "onu_serial": getattr(body, "onu_serial", None),
               "deleted": counts, "total": sum(counts.values()),
               "rollup_pending": rollup_pending},
    )
    return GraphDeleteResult(deleted=counts, total=sum(counts.values()), by_olt=by_olt)


async def _batch_keys(db: AsyncSession, model, conds: list,
                      cursor) -> list:
    """Kunci batch berikutnya: (id, sampled_at, onu_id) terurut
    (sampled_at, onu_id, id) sesudah kursor, sebanyak BATCH.
    Perbandingan tupel memakai indeks (sampled_at, onu_id)
    dengan id sebagai pemutus seri yang unik."""
    # Rencana kustom dipaksa per batch (putaran 328 E328-5):
    # rencana generik prepared statement bentuk ber-scope ANY
    # mengestimasi baris terlalu kecil dan memilih Bitmap
    # Heap Scan atas seluruh sisa rentang per batch (terukur
    # EXPLAIN auditor 328: 89 ms dan kerja kuadratik),
    # sedangkan rencana kustom membaca nilai ANY/kursor
    # sebenarnya dan memilih Index Scan seek (21 ms). SET
    # LOCAL hanya transaksi batch ini; parse ulang per batch
    # jauh di bawah penghematan pemindaian sisa rentang.
    if _is_postgres(db):
        await db.execute(text(
            "SELECT set_config('plan_cache_mode', "
            "'force_custom_plan', true)"))
    stmt = select(model.id, model.sampled_at, model.onu_id).where(*conds)
    if cursor is not None:
        stmt = stmt.where(
            tuple_(model.sampled_at, model.onu_id, model.id)
            > tuple_(*cursor))
    stmt = stmt.order_by(model.sampled_at, model.onu_id,
                         model.id).limit(BATCH)
    return (await db.execute(stmt)).all()


async def _delete_batched(db: AsyncSession, model, conds: list,
                          progress: dict | None = None,
                          heartbeat=None) -> int:
    """Hapus per BATCH baris sampai habis, commit tiap batch supaya lock cepat dilepas.

    progress (bila diberikan) diperbarui sesudah tiap commit batch
    dengan total yang sudah permanen terhapus, supaya pemanggil
    melaporkan hitungan parsial yang jujur bila batch berikutnya
    gagal (putaran 115). heartbeat dipanggil sesudah tiap batch:
    penanda deleting yang hanya diperbarui per kind bisa dianggap
    basi oleh refresh di tengah hapus panjang lalu dibuang
    sebelum penghapusan selesai.
    """
    total = 0
    cursor = None
    swept = False
    while True:
        # Kursor keyset (sampled_at, onu_id, id) (putaran 325
        # B325-2): bentuk subquery tanpa kursor memindai ulang
        # awalan rentang pada tiap batch dan melintasi entri
        # indeks mati batch sebelumnya sampai autovacuum
        # membersihkannya, jadi biaya hapus rentang lebar
        # kuadratik terhadap baris terhapus. Kursor membuat
        # index scan (sampled_at, onu_id) mulai tepat sesudah
        # batch terakhir. Sesudah kursor habis, satu sapuan
        # ulang dari awal menangkap baris yang disisipkan di
        # belakang kursor selama hapus berjalan.
        rows = await _batch_keys(db, model, conds, cursor)
        if not rows:
            if cursor is not None and not swept:
                cursor = None
                swept = True
                continue
            return total
        ids = [r[0] for r in rows]
        result = await db.execute(
            delete(model).where(model.id.in_(ids)))
        removed = result.rowcount or 0
        await db.commit()
        total += removed
        if progress is not None:
            progress["total"] = total
        if heartbeat is not None:
            await heartbeat()
        cursor = (rows[-1][1], rows[-1][2], rows[-1][0])
        if len(rows) < BATCH:
            if not swept:
                cursor = None
                swept = True
                continue
            return total


async def _delete_batched_by_olt(db: AsyncSession, model, conds: list,
                                 progress: dict | None = None,
                                 heartbeat=None) -> tuple[int, dict[int, int]]:
    """Sama seperti _delete_batched, tetapi mengembalikan hitungan per OLT
    dari baris yang benar-benar terhapus, sehingga jumlah per-OLT selalu
    sama dengan total.

    Satu statement per batch: CTE DELETE ... RETURNING onu_id langsung
    di-JOIN ke onus dan di-GROUP BY olt_id di server, bukan DELETE lalu
    query pemetaan onu->OLT terpisah plus hitung di Python per batch.
    onu_id histori selalu ada di onus (FK, soft-delete saja) sehingga
    hitungan JOIN sama dengan baris yang terhapus.

    progress/heartbeat: sama seperti _delete_batched (putaran 115).
    """
    total = 0
    per_olt: dict[int, int] = {}
    cursor = None
    swept = False
    while True:
        # Kursor keyset yang sama dengan _delete_batched
        # (B325-2): batch berikutnya mulai sesudah kunci
        # terakhir, bukan memindai ulang awalan mati.
        rows = await _batch_keys(db, model, conds, cursor)
        if not rows:
            if cursor is not None and not swept:
                cursor = None
                swept = True
                continue
            return total, per_olt
        ids = [r[0] for r in rows]
        deleted = (delete(model).where(model.id.in_(ids))
                   .returning(model.onu_id).cte("del"))
        stmt = (select(Onu.olt_id, func.count())
                .select_from(deleted.join(Onu, Onu.id == deleted.c.onu_id))
                .group_by(Onu.olt_id))
        removed = 0
        batch_per_olt: dict[int, int] = {}
        for olt_id, n in await db.execute(stmt):
            removed += int(n)
            batch_per_olt[olt_id] = batch_per_olt.get(olt_id, 0) + int(n)
        await db.commit()
        total += removed
        for olt_id, n in batch_per_olt.items():
            per_olt[olt_id] = per_olt.get(olt_id, 0) + n
        if progress is not None:
            progress["total"] = total
            progress["per_olt"] = dict(per_olt)
        if heartbeat is not None:
            await heartbeat()
        cursor = (rows[-1][1], rows[-1][2], rows[-1][0])
        if len(rows) < BATCH:
            if not swept:
                cursor = None
                swept = True
                continue
            return total, per_olt


async def purge_expired(db: AsyncSession, now: datetime | None = None) -> dict[str, int]:
    """Job harian: hapus sampel lebih tua dari retensi. 0 hari = jenis itu dilewati."""
    now = now or datetime.now(UTC)
    retention = await get_retention(db)
    purged: dict[str, int] = {}
    for kind, model in MODELS.items():
        days = getattr(retention, kind)
        if days <= 0:
            purged[kind] = 0
            continue
        cutoff = now - timedelta(days=days)
        # Penanda kotor yang sama seperti hapus manual: purge mentah
        # ter-commit per batch, jadi kegagalan recompute jam terpotong
        # (atau pembuangan rollup lama) harus bisa disembuhkan refresh
        # berikutnya, bukan menunggu purge besok yang mungkin tidak
        # berjalan bila retensi dimatikan sesudahnya.
        marker_key = await _write_dirty_marker(
            db, _floor_bucket(cutoff), cutoff + ROLLUP_BUCKET, (kind,), None,
            purge_before=_floor_bucket(cutoff))
        await db.commit()
        # Kegagalan satu jenis tidak menghentikan jenis lain: penanda
        # jenis yang gagal tetap ada untuk disembuhkan refresh, dan
        # ringkasan purge tetap kembali dengan hitungan yang sudah
        # ter-commit per batch.
        # Hitungan parsial yang sudah ter-commit tetap dilaporkan
        # (putaran 115): batch awal yang permanen terhapus tidak
        # boleh tercatat 0 di ringkasan dan jejak audit purge.
        progress: dict = {"total": 0}
        purged[kind] = 0
        try:
            purged[kind] = await _delete_batched(
                db, model, [model.sampled_at < cutoff], progress=progress,
                heartbeat=lambda: _dirty_heartbeat(db, marker_key))
        except Exception:
            await db.rollback()
            purged[kind] = progress["total"]
            # Batch sebelumnya sudah ter-commit: hitungan stats
            # tersimpan tidak lagi menggambarkan tabel.
            _invalidate_stats_counts()
            log.exception("purge %s gagal di batch hapus; penanda %s ditinggalkan",
                          kind, marker_key)
            continue
        # Batch jenis ini sudah ter-commit: hitungan stats tersimpan
        # tidak lagi menggambarkan tabel (sama seperti delete_range).
        # Invalidasi di titik ini, bukan sesudah recompute rollup,
        # supaya kegagalan recompute tidak menyisakan hitungan basi.
        _invalidate_stats_counts()
        await _mark_dirty_ready(db, marker_key)
        try:
            # Rollup mengikuti retensi yang sama: bucket yang sepenuhnya
            # sebelum cutoff dibuang, bucket yang terpotong cutoff
            # dihitung ulang dari sisa mentah.
            await db.execute(delete(OnuGraphRollup).where(
                OnuGraphRollup.kind == kind,
                OnuGraphRollup.hour_start < _floor_bucket(cutoff)))
            await recompute_rollup(db, _floor_bucket(cutoff),
                                   cutoff + ROLLUP_BUCKET,
                                   kinds=(kind,))
            # Tingkat kasar mengikuti retensi yang sama: bucket
            # kasar yang sepenuhnya sebelum cutoff dibuang, bucket
            # kasar yang terpotong cutoff diturunkan ulang dari
            # tingkat halus yang baru dihitung ulang.
            await db.execute(delete(OnuGraphRollupCoarse).where(
                OnuGraphRollupCoarse.kind == kind,
                OnuGraphRollupCoarse.bucket_start < _floor_coarse(cutoff)))
            await recompute_coarse_rollup(
                db, _floor_coarse(cutoff), _ceil_coarse(cutoff),
                kinds=(kind,))
            await _clear_dirty_marker(db, marker_key)
            await db.commit()
        except Exception:
            await db.rollback()
            log.exception("recompute rollup purge %s gagal; penanda %s ditinggalkan",
                          kind, marker_key)
            # Penanda bisa sudah hilang (disembuhkan refresh dari
            # fase deleting yang basi di tengah hapus panjang):
            # tulis ulang seperti delete_range supaya jendela ini
            # tetap disembuhkan refresh berikutnya (putaran 115).
            if await db.get(Setting, marker_key) is None:
                marker_key = await _write_dirty_marker(
                    db, _floor_bucket(cutoff), cutoff + ROLLUP_BUCKET,
                    (kind,), None, purge_before=_floor_bucket(cutoff))
                await _mark_dirty_ready(db, marker_key)
    return purged


# --- Seri grafik agregat (prototipe 2026-12-02) ---

RANGES = {"1d": (24, 30), "2d": (48, 60), "1w": (168, 240), "1m": (720, 720)}
"""Rentang -> (jam ke belakang, menit per bucket)."""

# Origin bucket diselaraskan ke epoch (bukan start=now-rentang): batas
# bucket stabil antar-refresh dan bucket rollup bisa digabung ke bucket
# yang lebih besar tanpa sisa pecahan.
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)

# Granularitas rollup (putaran 66): bucket 30 menit. Seri 1d memakai
# bucket 30 menit dan sebelumnya selalu jatuh ke agregasi mentah
# (sekitar 600 ribu baris indeks per panggilan pada armada TGR,
# 341 ms live). Bucket 30 menit membagi semua bucket RANGES
# (30/60/240/720), jadi satu granularitas melayani semua rentang
# dengan semantik jumlah/hitungan yang sama persis seperti rollup
# per jam lama: jumlah dua bucket 30 menit = jumlah jamnya. Kolom
# hour_start kini menyimpan awal bucket 30 menit (nama kolom lama
# dipertahankan supaya tidak perlu migrasi; baris lama per jam
# dibuang dan dibangun ulang oleh refresh pertama sesudah deploy
# lewat penanda granularitas di bawah, bukan dicampur diam-diam).
ROLLUP_BUCKET_MIN = 30
ROLLUP_BUCKET = timedelta(minutes=ROLLUP_BUCKET_MIN)
ROLLUP_GRANULARITY_KEY = "graph_rollup_bucket_minutes"

# Granularitas tingkat kasar (putaran 183 E): bucket 240 menit di
# tabel onu_graph_rollup_coarse, diturunkan dari rollup 30 menit.
# Bucket 240 membagi bucket RANGES 1w (240) dan 1m (720) tanpa sisa,
# jadi seri kedua rentang itu membaca baris kasar (masukan tingkat
# dalam menyusut 8x/24x: terukur produksi 2026-12-08 tingkat dalam
# 1m armada 676 ribu baris rollup, 976 ms dingin, dan penghangat
# seri membayar agregasi yang sama tiap 30 detik). Rentang 1d/2d
# (bucket 30/60) tetap dilayani tingkat halus. Semantik jumlah/
# hitungan sama persis: jumlah delapan bucket 30 menit adalah
# jumlah bucket 240-nya, jadi rata-rata per bucket tingkat kasar
# identik dengan penyusunan dari tingkat halus.
COARSE_BUCKET_MIN = 240
COARSE_BUCKET = timedelta(minutes=COARSE_BUCKET_MIN)


def _floor_hour(dt: datetime) -> datetime:
    return dt.replace(minute=0, second=0, microsecond=0)


def _ceil_hour(dt: datetime) -> datetime:
    floored = _floor_hour(dt)
    return floored if floored == dt else floored + timedelta(hours=1)


def _floor_bucket(dt: datetime) -> datetime:
    """Awal bucket rollup 30 menit yang memuat dt (selaras epoch)."""
    return dt - (dt - EPOCH) % ROLLUP_BUCKET


def _ceil_bucket(dt: datetime) -> datetime:
    floored = _floor_bucket(dt)
    return floored if floored == dt else floored + ROLLUP_BUCKET


def _floor_coarse(dt: datetime) -> datetime:
    """Awal bucket kasar 240 menit yang memuat dt (selaras epoch,
    jadi batasnya kelipatan batas bucket halus)."""
    return dt - (dt - EPOCH) % COARSE_BUCKET


def _ceil_coarse(dt: datetime) -> datetime:
    floored = _floor_coarse(dt)
    return floored if floored == dt else floored + COARSE_BUCKET


def _value_exprs(kind: str, model):
    """Pasangan ekspresi nilai (a, b) satu jenis histori.

    traffic: (in_bps, out_bps). signal: Rx sah saja (negatif, lihat
    core.signal.valid_rx_dbm) — artefak >= 0 pada baris lama tidak boleh
    menarik rata-rata ke atas, jadi diubah NULL sebelum diagregasi.
    Baris source='status_change' juga diubah NULL: baris itu menyimpan
    SALINAN Rx terakhir sebelum status berubah (sync_service menulis
    rx_power_dbm=onu.rx_power_dbm), bukan pengukuran baru, jadi ikut
    merata-ratakannya menggandakan satu bacaan lama. Baris lama tanpa
    source (NULL, asal tidak diketahui) tetap dihitung. Baris
    status_change tetap ada di tingkat dalam (n=0) dan tetap dipakai
    histori per-ONU untuk status terburuk bucket.
    """
    if kind == "traffic":
        # Plausibilitas per baris, cermin cabang signal di bawah
        # (putaran 288): sampler tidak pernah menulis laju di atas
        # MAX_PLAUSIBLE_BPS, jadi baris di atasnya hanya warisan
        # lama/suntingan manual. Tanpa saringan per baris, satu
        # baris 50 Gbps bercampur sebelas sampel sah 10 Mbps
        # menghasilkan rata-rata bucket sekitar 4 Gbps: sanitasi
        # sesudah agregasi (_safe_bps) hanya menangkap hasil yang
        # ikut melewati batas, bukan campuran yang rata-ratanya
        # lolos. Baris tak plausibel menjadi NULL sebelum
        # dijumlahkan, jadi bucket berisi sampel sah saja.
        from app.services.onu_traffic_service import MAX_PLAUSIBLE_BPS

        return (case(((model.in_bps >= 0)
                       & (model.in_bps <= MAX_PLAUSIBLE_BPS),
                      model.in_bps)),
                case(((model.out_bps >= 0)
                       & (model.out_bps <= MAX_PLAUSIBLE_BPS),
                      model.out_bps)))
    not_status_change = or_(model.source.is_(None),
                            model.source != "status_change")
    return (case(((model.rx_power_dbm >= RX_MIN_DBM) & (model.rx_power_dbm < 0)
                  & not_status_change,
                  model.rx_power_dbm)),
            case(((model.olt_rx_power_dbm >= RX_MIN_DBM) & (model.olt_rx_power_dbm < 0)
                  & not_status_change,
                  model.olt_rx_power_dbm)))


async def recompute_rollup(db: AsyncSession, start: datetime, end: datetime,
                           onu_ids=None, kinds: tuple[str, ...] = ("traffic", "signal")) -> int:
    """Hitung ulang rollup per 30 menit untuk jendela [start, end) dari histori mentah.

    Jendela dibulatkan keluar ke batas bucket 30 menit. Baris rollup lama
    pada jendela (dan cakupan ONU yang sama) dihapus lalu diisi ulang dari
    mentah, jadi fungsi ini idempoten dan aman dipanggil sesudah
    penghapusan mentah. Bucket tanpa sampel mentah tidak menghasilkan
    baris: celah data tetap celah, tidak ada titik karangan.
    Mengembalikan jumlah baris rollup yang ditulis.
    """
    win_start, win_end = _floor_bucket(start), _ceil_bucket(end)
    written = 0
    for kind in kinds:
        # Kunci advisory per jenis sebelum hapus+insert (B121):
        # delete_range operator dan refresh worker bisa menghitung
        # ulang jendela tumpang tindih bersamaan; tanpa kunci, yang
        # kalah menabrak indeks unik rollup dan penyembuhan tertunda
        # satu siklus refresh dengan log galat semu. Kunci transaksi
        # menyerialkan penulis jenis yang sama; sesi non-Postgres
        # (fake tes) melewatinya seperti lock_setting.
        bind = getattr(db, "bind", None)
        if getattr(getattr(bind, "dialect", None), "name", None) == "postgresql":
            await db.execute(
                text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
                {"key": f"nexfiber:rollup:{kind}"})
        model = MODELS[kind]
        expr_a, expr_b = _value_exprs(kind, model)
        hour = func.date_bin(ROLLUP_BUCKET, model.sampled_at, EPOCH)
        delete_stmt = delete(OnuGraphRollup).where(
            OnuGraphRollup.kind == kind,
            OnuGraphRollup.hour_start >= win_start,
            OnuGraphRollup.hour_start < win_end)
        # Trafik dikelompokkan juga per cap posisi sampel (slot/port
        # histori, putaran 90) supaya seri per PON mengikuti PON
        # tempat sampel diambil (P6); sinyal tidak punya cap posisi
        # dan barisnya ber-slot/port NULL.
        if kind == "traffic":
            pos_a, pos_b = model.slot, model.port
            group = (model.onu_id, hour, model.slot, model.port)
        else:
            pos_a = literal(None, type_=Integer)
            pos_b = literal(None, type_=Integer)
            group = (model.onu_id, hour)
        source = (select(model.onu_id, literal(kind), hour,
                         func.sum(expr_a), func.count(expr_a),
                         func.sum(expr_b), func.count(expr_b),
                         pos_a, pos_b)
                  .where(model.sampled_at >= win_start, model.sampled_at < win_end)
                  .group_by(*group))
        if onu_ids is not None:
            # ANY(array) satu definisi dengan jalur seri (B121):
            # IN (daftar) mem-parse ulang ribuan bind parameter per
            # potongan hari delete_range cakupan OLT penuh.
            delete_stmt = delete_stmt.where(
                _onu_id_in(db, OnuGraphRollup.onu_id, onu_ids,
                           "rollup_delete_onu_ids"))
            source = source.where(
                _onu_id_in(db, model.onu_id, onu_ids,
                           "rollup_source_onu_ids"))
        await db.execute(delete_stmt)
        result = await db.execute(insert(OnuGraphRollup).from_select(
            ["onu_id", "kind", "hour_start", "sum_a", "n_a", "sum_b", "n_b",
             "slot", "port"], source))
        written += result.rowcount or 0
    # Rollup berubah: probe kesiapan yang ter-cache (mis. lo=None sebelum
    # backfill pertama) tidak boleh menahan gate sampai TTL habis.
    # Vonis cakupan anti-join ikut kosong: baris rollup yang baru
    # ditulis bisa menutup ONU yang vonis tersimpannya "belum tercakup".
    _bump_cache_generation()
    # Epoch DB naik dalam transaksi recompute yang sama
    # (putaran 328 E328-4): commit potongan refresh worker
    # terlihat proses API sebagai epoch baru.
    await _bump_graph_epoch(db)
    return written


async def recompute_coarse_rollup(db: AsyncSession, start: datetime,
                                  end: datetime, onu_ids=None,
                                  kinds: tuple[str, ...] = ("traffic", "signal")) -> int:
    """Hitung ulang tingkat kasar 240 menit untuk jendela [start, end)
    dari rollup 30 menit.

    Jendela dibulatkan keluar ke batas bucket kasar. Baris kasar lama
    pada jendela (dan cakupan ONU yang sama) dihapus lalu diisi ulang
    dari tingkat halus, jadi fungsi ini idempoten dan aman dipanggil
    sesudah recompute_rollup jendela yang sama. Jumlah kasar adalah
    jumlah dari jumlah halus dan hitungan kasar jumlah dari hitungan
    halus per (ONU, bucket kasar, posisi): rata-rata per bucket
    tingkat kasar identik dengan penyusunan delapan bucket halus.
    Bucket kasar tanpa baris halus tidak menghasilkan baris: celah
    tetap celah. Mengembalikan jumlah baris kasar yang ditulis."""
    win_start, win_end = _floor_coarse(start), _ceil_coarse(end)
    written = 0
    for kind in kinds:
        # Kunci advisory yang sama dengan recompute_rollup per jenis:
        # tingkat kasar diturunkan dari tingkat halus, jadi penulis
        # kasar wajib terserialisasi terhadap penulis halus jenis
        # yang sama (bukan hanya sesama penulis kasar) supaya
        # insert-from-select tidak membaca potret halus yang sedang
        # dihapus+ditulis ulang transaksi lain.
        bind = getattr(db, "bind", None)
        if getattr(getattr(bind, "dialect", None), "name", None) == "postgresql":
            await db.execute(
                text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
                {"key": f"nexfiber:rollup:{kind}"})
        bucket = func.date_bin(COARSE_BUCKET, OnuGraphRollup.hour_start, EPOCH)
        delete_stmt = delete(OnuGraphRollupCoarse).where(
            OnuGraphRollupCoarse.kind == kind,
            OnuGraphRollupCoarse.bucket_start >= win_start,
            OnuGraphRollupCoarse.bucket_start < win_end)
        if kind == "traffic":
            pos_a, pos_b = OnuGraphRollup.slot, OnuGraphRollup.port
            group = (OnuGraphRollup.onu_id, bucket,
                     OnuGraphRollup.slot, OnuGraphRollup.port)
        else:
            pos_a = literal(None, type_=Integer)
            pos_b = literal(None, type_=Integer)
            group = (OnuGraphRollup.onu_id, bucket)
        source = (select(OnuGraphRollup.onu_id, literal(kind), bucket,
                         func.sum(OnuGraphRollup.sum_a),
                         func.sum(OnuGraphRollup.n_a),
                         func.sum(OnuGraphRollup.sum_b),
                         func.sum(OnuGraphRollup.n_b),
                         pos_a, pos_b)
                  .where(OnuGraphRollup.kind == kind,
                         OnuGraphRollup.hour_start >= win_start,
                         OnuGraphRollup.hour_start < win_end)
                  .group_by(*group))
        if onu_ids is not None:
            delete_stmt = delete_stmt.where(
                _onu_id_in(db, OnuGraphRollupCoarse.onu_id, onu_ids,
                           "coarse_delete_onu_ids"))
            source = source.where(
                _onu_id_in(db, OnuGraphRollup.onu_id, onu_ids,
                           "coarse_source_onu_ids"))
        await db.execute(delete_stmt)
        result = await db.execute(insert(OnuGraphRollupCoarse).from_select(
            ["onu_id", "kind", "bucket_start", "sum_a", "n_a", "sum_b",
             "n_b", "slot", "port"], source))
        written += result.rowcount or 0
    # Tingkat kasar berubah: probe kasar ter-cache tidak boleh
    # menahan gerbang kasar sampai TTL habis (generasi yang sama
    # dengan probe halus).
    _bump_cache_generation()
    # Epoch DB naik dalam transaksi recompute yang sama
    # (putaran 328 E328-4): commit potongan refresh worker
    # terlihat proses API sebagai epoch baru.
    await _bump_graph_epoch(db)
    return written


def _rollup_gap_min_subquery(kind: str, model):
    """Subquery skalar sampel tertua ONU tanpa baris rollup jenis ini.

    Kandidat berakar di tabel onus (kecil) dengan NOT EXISTS baris
    rollup jenis itu, lalu sampel pertama per kandidat dibaca
    probe ujung indeks (onu_id, sampled_at) yang sama dengan
    tahap 2 ujung stats (_edge_probe): satu seek berhenti pada
    entri pertama kandidat, dan kandidat tanpa sampel menjawab
    NULL sesudah satu seek kosong. Bentuk lama distinct EXCEPT
    atas seluruh histori memindai jutaan baris hanya untuk
    menemukan segelintir ONU baru; bentuk join+GROUP BY
    sesudahnya menyerahkan pilihan ke planner, yang untuk
    signal memilih hash join + seq scan seluruh histori
    (terukur produksi 2026-12-09: 406 ms dan 35.520 buffer read
    per refresh rollup 15 menit untuk nol kandidat ber-sampel,
    melawan 165 ms dan 332 buffer read bentuk probe ini).
    Semantik sama: kandidat adalah ONU tanpa baris rollup jenis
    ini, min() luar mengabaikan NULL kandidat tanpa sampel
    persis seperti join lama membuangnya, dan setiap onu_id
    histori ada di onus karena FK dan soft-delete saja.
    Bentuk subquery supaya probe refresh kedua jenis bisa
    digabung satu statement (putaran 117 E); _rollup_gap_min
    adalah pembungkus scalar-nya."""
    has_rollup = exists(select(1).select_from(OnuGraphRollup).where(
        OnuGraphRollup.onu_id == Onu.id,
        OnuGraphRollup.kind == kind))
    per_candidate = (
        select(_edge_probe(model, newest=False).label("m"))
        .select_from(Onu)
        .where(~has_rollup)
        .subquery())
    return select(func.min(per_candidate.c.m)).scalar_subquery()


async def _rollup_gap_min(db: AsyncSession, kind: str, model):
    return await db.scalar(select(_rollup_gap_min_subquery(kind, model)))


ROLLUP_POSITION_KEY = "graph_rollup_position_v1"


async def _ensure_rollup_position(db: AsyncSession) -> bool:
    """Pastikan rollup traffic terpisah per posisi PON sampel (P6).

    Baris rollup sebelum putaran 109 tidak membawa slot/port, jadi
    seri per PON tidak bisa membedakan sampel yang diambil di PON
    lain. Penanda settings mencatat pembangunan per posisi sudah
    dilakukan: penanda belum ada berarti baris traffic dibuang dan
    refresh di bawah membangunnya ulang dari histori mentah
    (backfill per potongan hari, pola granularitas). Selama
    pembangunan ulang belum menjangkau awal rentang, _rollup_ready
    menjawab tidak siap dan seri memakai agregasi mentah yang
    sudah teratribusi cap posisi sampel. Mengembalikan True bila
    pembangunan ulang dipicu."""
    row = await db.get(Setting, ROLLUP_POSITION_KEY)
    value = row.value if row is not None else None
    version = value.get("version") if isinstance(value, dict) else None
    if version == 1:
        return False
    await db.execute(delete(OnuGraphRollup).where(
        OnuGraphRollup.kind == "traffic"))
    # Tingkat kasar trafik diturunkan dari baris yang baru dibuang:
    # ikut dibuang supaya tidak menyajikan posisi lama selagi
    # tingkat halus dibangun ulang (gerbang kasar menolak selama
    # tabel kasar kosong, seri jatuh ke tingkat halus/mentah).
    await db.execute(delete(OnuGraphRollupCoarse).where(
        OnuGraphRollupCoarse.kind == "traffic"))
    stmt = insert(Setting).values(
        key=ROLLUP_POSITION_KEY, value={"version": 1},
        description="Rollup traffic terpisah per posisi PON sampel")
    await db.execute(stmt.on_conflict_do_update(
        index_elements=[Setting.key],
        set_={"value": {"version": 1},
              "updated_at": datetime.now(UTC)}))
    await db.commit()
    _bump_cache_generation()
    return True


ROLLUP_BPS_CAP_KEY = "graph_rollup_bps_cap_v1"


async def _ensure_rollup_bps_cap(db: AsyncSession) -> bool:
    """Pastikan rollup traffic dibangun dengan saringan plausibilitas
    per baris (putaran 288).

    Jumlah rollup lama bisa memuat baris warisan di atas
    MAX_PLAUSIBLE_BPS yang ikut teragregasi sebelum _value_exprs
    menyaringnya per baris; refresh maju hanya menghitung ulang
    jendela ekor, jadi bucket lama tetap tercemar tanpa langkah
    ini. Penanda settings mencatat pembangunan ber-saringan:
    penanda belum ada berarti baris traffic dibuang dan refresh
    di bawah membangunnya ulang dari histori mentah (pola
    _ensure_rollup_position). Selama pembangunan ulang belum
    menjangkau awal rentang, gerbang rollup menjawab tidak siap
    dan seri memakai agregasi mentah yang sudah tersaring.
    Mengembalikan True bila pembangunan ulang dipicu.
    """
    row = await db.get(Setting, ROLLUP_BPS_CAP_KEY)
    value = row.value if row is not None else None
    version = value.get("version") if isinstance(value, dict) else None
    if version == 1:
        return False
    await db.execute(delete(OnuGraphRollup).where(
        OnuGraphRollup.kind == "traffic"))
    await db.execute(delete(OnuGraphRollupCoarse).where(
        OnuGraphRollupCoarse.kind == "traffic"))
    stmt = insert(Setting).values(
        key=ROLLUP_BPS_CAP_KEY, value={"version": 1},
        description="Rollup traffic tersaring plausibilitas per baris")
    await db.execute(stmt.on_conflict_do_update(
        index_elements=[Setting.key],
        set_={"value": {"version": 1},
              "updated_at": datetime.now(UTC)}))
    await db.commit()
    _bump_cache_generation()
    return True


async def _ensure_rollup_granularity(db: AsyncSession) -> bool:
    """Pastikan baris rollup yang ada bergranularitas bucket saat ini.

    Baris per jam dari versi lama tidak bisa dibedakan dari bucket
    30 menit berawal :00, jadi mencampurnya membuat seri 30 menit
    mengklaim rata-rata sejam sebagai paruh jam pertama. Penanda
    settings mencatat granularitas yang membangun tabel: penanda
    tidak cocok berarti seluruh baris dibuang dan refresh di bawah
    membangun ulang dari histori mentah (backfill per potongan
    hari). Selama pembangunan ulang belum menjangkau awal rentang,
    _rollup_ready menjawab tidak siap dan seri memakai agregasi
    mentah, jadi tidak ada celah palsu. Mengembalikan True bila
    pembangunan ulang dipicu.
    """
    row = await db.get(Setting, ROLLUP_GRANULARITY_KEY)
    value = row.value if row is not None else None
    minutes = value.get("minutes") if isinstance(value, dict) else None
    if minutes == ROLLUP_BUCKET_MIN:
        return False
    await db.execute(delete(OnuGraphRollup))
    # Tingkat kasar diturunkan dari baris bergranularitas lama yang
    # baru dibuang: ikut dibuang seluruhnya.
    await db.execute(delete(OnuGraphRollupCoarse))
    stmt = insert(Setting).values(
        key=ROLLUP_GRANULARITY_KEY, value={"minutes": ROLLUP_BUCKET_MIN},
        description="Granularitas bucket rollup graph (menit)")
    await db.execute(stmt.on_conflict_do_update(
        index_elements=[Setting.key],
        set_={"value": {"minutes": ROLLUP_BUCKET_MIN},
              "updated_at": datetime.now(UTC)}))
    await db.commit()
    _bump_cache_generation()
    return True


async def _vacuum_rollup(db: AsyncSession) -> None:
    """VACUUM tabel rollup sesudah refresh menulis baris.

    Refresh menghapus+menulis ulang dua bucket terakhir tiap
    15 menit: halaman heap bucket-bucket itu kehilangan bit
    all-visible visibility map, dan bucket terakhir adalah
    tepat halaman yang dibaca tiap seri Graph Data, sehingga
    index-only scan seri membayar heap fetch per baris sampai
    autovacuum berikutnya sempat menandai ulang halamannya
    (terukur produksi 2026-12-07: agregasi rollup traffic 1d
    488 ms dengan 107.996 heap fetch dari 120.277 baris,
    melawan 352 ms dan 0 heap fetch sesudah autovacuum;
    simpul scan-nya 224 ms melawan 64 ms). VACUUM polos
    sesudah commit refresh menandai halaman itu seketika:
    ia hanya mengunjungi halaman yang perlu (dipandu VM),
    mengambil SHARE UPDATE EXCLUSIVE yang tidak memblokir
    baca/tulis seri, dan berjalan di koneksi autocommit
    terpisah karena VACUUM tidak boleh di dalam transaksi.
    Kegagalannya tidak menggagalkan refresh (rollup-nya sudah
    ter-commit dan benar): autovacuum rapat tabel ini tetap
    cadangan, kegagalan hanya dicatat."""
    if not _is_postgres(db):
        return
    try:
        async with db.bind.connect() as conn:
            # AsyncConnection.execution_options adalah coroutine yang
            # mengembalikan koneksi yang sama beropsi baru: ia wajib
            # di-await dulu sebelum execute. Bentuk berantai lama
            # memanggil .execute pada coroutine-nya sehingga VACUUM
            # tidak pernah jalan (AttributeError tertelan except di
            # bawah + RuntimeWarning coroutine never awaited,
            # teramati jurnal worker 2026-12-08 03:05 WIB).
            await conn.execution_options(isolation_level="AUTOCOMMIT")
            await conn.execute(text("VACUUM onu_graph_rollup"))
            # Bucket kasar berjalan ditulis ulang refresh yang sama:
            # halaman bucket terakhirnya kehilangan bit all-visible
            # dengan cara yang sama, dan bucket itu tepat yang
            # dibaca seri 1w/1m.
            await conn.execute(text("VACUUM onu_graph_rollup_coarse"))
    except Exception:
        log.warning(
            "VACUUM rollup sesudah refresh gagal; "
            "autovacuum menjadi cadangan", exc_info=True)


async def refresh_rollup(db: AsyncSession, now: datetime | None = None) -> dict[str, int]:
    """Perbarui rollup sampai bucket berjalan; backfill penuh pada jalan pertama.

    Jendela mulai dari bucket rollup terakhir dikurangi satu bucket
    tumpang tindih, jadi worker yang mati berjam-jam menyembuhkan celahnya
    sendiri pada jalan berikutnya (dihitung per potongan hari supaya
    transaksi tidak membengkak). Sampel mentah selalu ditulis dengan
    sampled_at=now oleh sampler/sinkron, jadi tidak ada sampel backdated
    yang luput dari jendela ini.
    """
    now = now or datetime.now(UTC)
    out: dict[str, int] = {kind: 0 for kind in MODELS}
    coarse_written = 0
    await _ensure_rollup_granularity(db)
    await _ensure_rollup_position(db)
    await _ensure_rollup_bps_cap(db)
    # Jendela kotor dari hapus manual/purge yang recompute-nya gagal
    # disembuhkan lebih dulu: refresh maju biasa tidak pernah menengok
    # jendela lama, jadi tanpa langkah ini rollup basi permanen.
    for key, marker in await _dirty_markers(db):
        if marker is None:
            log.warning("penanda rollup kotor rusak dibuang: %s", key)
            await _clear_dirty_marker(db, key)
            await db.commit()
            continue
        if marker["phase"] == "deleting":
            # Penghapusan mentah masih berjalan: menyembuhkan sekarang
            # akan menghitung dari data yang baru terhapus sebagian
            # lalu membuang penandanya. Penanda deleting yang basi
            # (proses penghapus mati) tetap disembuhkan.
            if _deleting_marker_live(now, marker["updated_at"]):
                continue
        try:
            for kind in marker["kinds"]:
                if marker["purge_before"] is not None:
                    await db.execute(delete(OnuGraphRollup).where(
                        OnuGraphRollup.kind == kind,
                        OnuGraphRollup.hour_start < marker["purge_before"]))
                    # Bucket kasar yang sepenuhnya sebelum purge_before
                    # ikut dibuang; bucket kasar yang terpotongnya
                    # dihitung ulang dari tingkat halus di bawah.
                    await db.execute(delete(OnuGraphRollupCoarse).where(
                        OnuGraphRollupCoarse.kind == kind,
                        OnuGraphRollupCoarse.bucket_start
                        < _floor_coarse(marker["purge_before"])))
                    await db.commit()
                chunk = _floor_bucket(marker["start"])
                win_end = _ceil_bucket(marker["end"])
                while chunk < win_end:
                    chunk_end = min(chunk + timedelta(days=1), win_end)
                    out[kind] += await recompute_rollup(
                        db, chunk, chunk_end, onu_ids=marker["onu_ids"],
                        kinds=(kind,))
                    # Commit per potongan hari seperti refresh maju:
                    # kegagalan potongan terakhir tidak membatalkan
                    # potongan yang sudah sembuh.
                    await db.commit()
                    chunk = chunk_end
                # Tingkat kasar jendela yang sama diturunkan ulang
                # dari tingkat halus yang baru sembuh, cakupan ONU
                # penanda yang sama.
                coarse_written += await recompute_coarse_rollup(
                    db, marker["start"], marker["end"],
                    onu_ids=marker["onu_ids"], kinds=(kind,))
                await db.commit()
            await _clear_dirty_marker(db, key)
            await db.commit()
        except Exception:
            # Satu penanda buruk tidak memblokir penanda berikutnya
            # dan refresh maju: penanda ini tetap ada untuk jalan
            # berikutnya, sisanya lanjut.
            await db.rollback()
            log.exception("penyembuhan penanda rollup %s gagal; penanda ditinggalkan", key)
            continue
    # Enam probe ujung kedua jenis dalam satu statement (putaran
    # 117 E): bentuk lama membayar tiga round trip berurutan per
    # jenis (max rollup, min mentah, celah ONU baru) pada tiap
    # refresh 15 menit, padahal keenamnya probe ujung indeks yang
    # tidak saling bergantung. Nilai dan urutan penilaian jendela
    # per jenis tidak berubah; probe celah jenis tanpa sampel
    # mentah menjawab NULL dari subquery yang sama.
    probes: dict[str, tuple] = {}
    probe_cols = []
    for kind, model in MODELS.items():
        probe_cols.append(select(func.max(OnuGraphRollup.hour_start))
                          .where(OnuGraphRollup.kind == kind)
                          .scalar_subquery())
        probe_cols.append(select(func.min(model.sampled_at))
                          .scalar_subquery())
        probe_cols.append(_rollup_gap_min_subquery(kind, model))
        # Ujung kasar terakhir ikut statement yang sama: jendela
        # kasar maju diturunkan darinya (backfill kasar kosong
        # mulai dari sampel mentah tertua).
        probe_cols.append(select(func.max(OnuGraphRollupCoarse.bucket_start))
                          .where(OnuGraphRollupCoarse.kind == kind)
                          .scalar_subquery())
    probe_row = (await db.execute(select(*probe_cols))).one()
    for i, kind in enumerate(MODELS):
        probes[kind] = (probe_row[i * 4], probe_row[i * 4 + 1],
                        probe_row[i * 4 + 2], probe_row[i * 4 + 3])
    for kind, model in MODELS.items():
        last, raw_min, gap_min, coarse_last = probes[kind]
        if raw_min is None:
            continue
        # Tumpang tindih satu bucket (putaran 117 E, sebelumnya
        # satu jam): sampel mentah selalu ditulis sampled_at=now,
        # jadi bucket sebelum bucket terakhir sudah final pada
        # refresh sebelumnya; satu bucket tumpang tindih cukup
        # menutup bucket yang refresh sebelumnya hitung saat masih
        # berjalan dan sampel yang commit-nya berlomba dengan
        # bacaan refresh. Bentuk lama menghapus+menulis ulang tiga
        # bucket tiap refresh 15 menit: tuple mati dan halaman
        # visibility-map kotor tepat pada bucket-bucket terbaru
        # yang dibaca seri (terukur produksi 2026-12-07: 90%
        # heap fetches pada scan rollup 24 jam).
        window_start = (last - ROLLUP_BUCKET) if last is not None else _floor_bucket(raw_min)
        # ONU yang belum punya baris rollup sama sekali (baru dibuat, atau
        # rollup-nya terhapus) bisa punya sampel lebih tua dari jendela di
        # atas; tanpa perbaikan ini bucket-bucket awalnya hilang selamanya
        # dari grafik rentang panjang. Jendela ditarik mundur ke sampel
        # tertua ONU-ONU itu.
        if gap_min is not None:
            window_start = min(window_start, _floor_bucket(gap_min))
        # Bucket rollup masa depan (refresh yang berjalan saat jam
        # server miring maju, lalu jam dikoreksi mundur) membuat
        # last - ROLLUP_BUCKET berada sesudah window_end sehingga
        # gelung di bawah tidak pernah berjalan: bucket berjalan
        # tidak pernah ter-rollup lagi sampai waktu nyata melewati
        # bucket masa depan itu, dan seri rollup menyajikan jumlah
        # basi bucket berjalan tanpa ekor mentah (ekor mulai dari
        # hi masa depan). Awal jendela dijepit ke bucket berjalan
        # supaya bucket itu selalu dihitung ulang; bucket masa
        # depan tetap ada tetapi tidak lagi menghentikan rantai
        # refresh (putaran 207 E). Penjepitan yang sama menutup
        # raw_min masa depan pada backfill pertama.
        window_start = min(window_start, _floor_bucket(now))
        window_end = _ceil_bucket(now)
        total = 0
        chunk = window_start
        while chunk < window_end:
            chunk_end = min(chunk + timedelta(days=1), window_end)
            total += await recompute_rollup(db, chunk, chunk_end, kinds=(kind,))
            await db.commit()
            chunk = chunk_end
        out[kind] += total
        # Tingkat kasar mengikuti jendela halus yang sama, ditarik
        # mundur ke ujung kasarnya sendiri: tabel kasar kosong
        # (jalan pertama sesudah deploy) membangun dari sampel
        # mentah tertua, dan celah ONU baru menariknya sama jauh
        # dengan tingkat halus. Potongan 7 hari: satu potongan
        # membaca paling banyak 7 hari baris halus (~300 ribu
        # baris armada penuh) dalam satu insert-from-select.
        coarse_start = (coarse_last - COARSE_BUCKET)\
            if coarse_last is not None else _floor_coarse(raw_min)
        coarse_start = min(coarse_start, _floor_coarse(window_start))
        if gap_min is not None:
            coarse_start = min(coarse_start, _floor_coarse(gap_min))
        # Penjepitan bucket kasar masa depan yang sama dengan
        # tingkat halus di atas (putaran 207 E): coarse_last masa
        # depan tidak boleh menghentikan penurunan tingkat kasar
        # bucket kasar berjalan.
        coarse_start = min(coarse_start, _floor_coarse(now))
        coarse_end = _ceil_coarse(now)
        chunk = coarse_start
        while chunk < coarse_end:
            chunk_end = min(chunk + timedelta(days=7), coarse_end)
            coarse_written += await recompute_coarse_rollup(
                db, chunk, chunk_end, kinds=(kind,))
            await db.commit()
            chunk = chunk_end
    # Refresh yang menulis baris (termasuk penyembuhan penanda)
    # meninggalkan halaman bucket terakhir tanpa bit all-visible:
    # vacuum seketika supaya seri berikutnya tidak membayar heap
    # fetch sampai autovacuum lewat (putaran 144). Refresh tanpa
    # tulisan tidak menyentuh halaman mana pun dan melewatinya.
    if sum(out.values()) > 0 or coarse_written > 0:
        await _vacuum_rollup(db)
    return out


# Probe kesiapan rollup (min/max jam rollup + sampel mentah tertua)
# di-cache per jenis selama 30 detik: halaman Graph Data menembak banyak
# panggilan seri sekaligus (agregat + grafik per ONU terpaginasi), dan
# tanpa cache tiap panggilan mengulang tiga query yang sama. Cache basi
# tidak bisa menampilkan data salah: kesiapan yang basi-positif tetap
# dijaga jalur cadangan _series_rows (rollup kosong -> agregasi mentah),
# dan kesiapan basi-negatif hanya berarti agregasi mentah yang benar
# selama sisa jendela cache.
_ROLLUP_PROBE_TTL_S = 30.0
_rollup_probe_cache: dict[str, tuple[float, int, tuple]] = {}

# Daftar tak tercakup anti-join _uncovered_onu_ids (putaran 69,
# bentuk daftar putaran 117): kunci (jenis, tuple id cakupan
# termaterialisasi atau None, bucket tepi awal, bucket tepi akhir,
# kunci PON atau None) -> (cap waktu monoton, daftar id atau None
# bila melewati plafon hibrida). TTL pendek 10 detik: cukup
# menyerap tembakan seri serentak satu muat halaman Graph Data,
# cukup singkat supaya ONU yang baru bersampel segera kembali
# dinilai anti-join sungguhan.
_COVERAGE_CACHE_TTL_S = 10.0
_coverage_cache: dict[tuple, tuple[float, int, list[int] | None]] = {}

# Cache titik seri agregat (putaran 156): agregasi dua tingkat seri
# armada/OLT besar terukur produksi 2026-12-08 380-590 ms per
# panggilan (117 ribu grup (bucket, ONU) trafik 1d, tingkat dalam
# serial di leader), sedangkan halaman Graph Data memuat seri
# trafik+sinyal yang sama berulang (pindah rentang bolak-balik,
# muat ulang halaman, operator kedua). Titik disimpan 60 detik per
# (jenis, rentang, kunci cakupan termaterialisasi, bucket tepi
# akhir): bucket yang sudah selesai hanya berubah saat recompute
# rollup (mengosongkan cache ini bersama cache cakupan) atau
# penghapusan histori (mengosongkannya lewat
# _invalidate_stats_counts); penyebut armada pada titik tersimpan
# bisa tertinggal paling lama TTL bila ONU dibuat/dihapus di
# tengahnya, dan geseran jendela [start, end) selama TTL paling
# lama 60 detik sampel tepi — kelas kebasian yang sama dengan
# cache armada 30 detik dan cakupan 10 detik di jalur yang sama. Kunci cakupan adalah tuple id ONU
# termaterialisasi (atau None armada penuh), jadi perubahan akses
# OLT tidak pernah menyajikan seri cakupan lain. Hanya sesi
# Postgres nyata yang memakai cache; sesi fake tes selalu
# menghitung langsung.
_SERIES_CACHE_TTL_S = 60.0
_series_cache: dict[tuple, tuple[float, int, list]] = {}
_series_cache_epoch: dict[tuple, int] = {}

# Penghangat seri armada (putaran 174 E): agregasi seri cakupan
# penuh membayar pemindaian rollup ~0,5-1,1 detik per (jenis,
# rentang) pada cache miss (terukur produksi 2026-12-08: 8
# kombinasi 669-1.074 ms panggilan pertama, 8-20 ms hit),
# sehingga kunjungan Graph Data pertama sesudah TTL 60 detik
# lewat selalu menunggu agregasi itu di jalur permintaan.
# Penghangat latar menyegarkan 8 kombinasi cakupan armada
# (onu_ids None, tampilan bawaan Graph Data) sebelum TTL-nya
# lewat: tick 30 detik, segarkan bila umur entri >= 25 detik
# (margin 35 detik terhadap TTL menampung waktu hitung 8
# kombinasi berurutan). Seri ter-scope (per OLT/serial) tidak
# dihangatkan: pemindaiannya selektif indeks (terukur 41-145 ms
# dingin) dan himpunan cakupannya tidak terbatas. Beban latar:
# 8 agregasi per tick, masing-masing terparalelkan planner ke
# 3-4 worker sesaat; permintaan yang datang di tengah
# penghangatan tetap dilayani hit lama yang masih segar atau
# menghitung sinkron seperti sebelumnya.
_SERIES_WARM_INTERVAL_S = 30.0
_SERIES_WARM_REFRESH_AGE_S = 25.0
# Kunci cache memakai tepi bucket 30 menit: sesaat sebelum
# tepi bergeser, titik yang sama juga disimpan di bawah kunci
# tepi berikutnya supaya permintaan pertama sesudah tepi
# bergeser tidak membayar cache miss. Jendela titik itu
# berakhir <= 90 detik sebelum tepi, kelas kebasian yang sama
# dengan TTL 60 detik di atas.
_SERIES_WARM_EDGE_AHEAD_S = 90.0
_series_warmer_task = None

# Generasi cache (putaran 157): invalidasi menaikkan generasi dan
# mengosongkan ketiga cache; entri menyimpan generasi saat dihitung
# dan hitungan yang dimulai sebelum invalidasi tidak boleh
# menyimpan hasilnya sesudahnya, karena titiknya bisa memuat
# sampel yang baru dihapus di tengah hitungan.
_cache_generation = 0


def _bump_cache_generation() -> None:
    global _cache_generation
    _cache_generation += 1
    _rollup_probe_cache.clear()
    _coverage_cache.clear()
    _series_cache.clear()
    _series_cache_epoch.clear()


def _store_series_points(key, points: list, generation: int,
                         epoch: int | None = None) -> None:
    if generation != _cache_generation:
        return
    # Kunci per cakupan (termasuk per serial ONU) berplafon keras
    # (putaran 192): sapuan kedaluwarsa saja membiarkan entri
    # segar menumpuk tanpa batas pada sesi paging Graph Data.
    _bounded_cache_store(
        _series_cache, key, (time.monotonic(), generation, points),
        _SERIES_CACHE_TTL_S)
    if epoch is not None:
        _series_cache_epoch[key] = epoch
    _prune_epoch_sidecar(_series_cache, _series_cache_epoch)


def _store_coverage(key, result, generation: int) -> None:
    """Simpan daftar tak tercakup berplafon keras (putaran 192).

    Pemanggil sudah menilai generasi; simpan ini hanya membatasi
    pertumbuhan kunci per (jenis, cakupan, tepi bucket, PON).
    """
    _bounded_cache_store(
        _coverage_cache, key, (time.monotonic(), generation, result),
        _COVERAGE_CACHE_TTL_S)


def _series_warm_edges(end: datetime) -> list[datetime]:
    """Tepi bucket kunci cache yang wajib hangat pada waktu
    end: tepi berjalan selalu, tepi berikutnya bila
    pergeserannya <= _SERIES_WARM_EDGE_AHEAD_S lagi."""
    edge = _floor_bucket(end)
    edges = [edge]
    next_edge = edge + ROLLUP_BUCKET
    if (next_edge - end).total_seconds() <= _SERIES_WARM_EDGE_AHEAD_S:
        edges.append(next_edge)
    return edges


async def _warm_series_once(session_factory=None) -> None:
    """Satu putaran penghangatan seri armada: hitung ulang
    kombinasi (jenis, rentang, tepi) yang entri cache-nya
    hilang, basi generasi, atau berumur >= ambang segar, lalu
    simpan titiknya di bawah kunci cakupan armada (None) yang
    sama persis dengan kunci permintaan series().

    Generasi ditangkap sebelum hitung per kombinasi dan
    _store_series_points membuang hasil yang generasinya sudah
    bergeser (penghapusan histori di tengah hitung), sama
    seperti jalur permintaan. Penanda kotor tidak dinilai di
    sini: hitungan melewati gerbang rollup yang sama
    (_series_rows jatuh ke mentah selagi penanda memblokir
    cakupan armada) dan jalur hit series() tetap memeriksa
    penanda sebelum menyajikan titik tersimpan. Kegagalan satu
    kombinasi dicatat dan tidak menghentikan kombinasi lain;
    permintaan berikutnya menghitung sinkron seperti biasa.
    Sesi non-Postgres (fake tes) melewati putaran: cache seri
    memang hanya hidup di sesi Postgres nyata."""
    end = datetime.now(UTC)
    edges = _series_warm_edges(end)
    # Rencana kerja dinilai sebelum sesi dibuka (putaran 447 E):
    # gerbang permintaan 324 menutup agregasi saat idle dan
    # entri segar tidak dihitung ulang, tetapi bentuk lama tetap
    # membuka sesi (checkout pool) tiap tick 30 detik selamanya
    # tanpa satu pun query, pola yang sudah ditutup penyegar
    # stats. Sesi hanya dibuka bila ada kombinasi basi yang
    # benar-benar akan dihitung.
    plan = []
    for kind in MODELS:
        for range_key, (hours, bucket_min) in RANGES.items():
            # Gerbang permintaan (putaran 324 E): kombinasi
            # yang tidak diminta dalam jendela tidak
            # dihangatkan; kunjungan pertamanya menghitung
            # sinkron seperti sebelum ada penghangat.
            if not _series_demanded(kind, range_key):
                continue
            # Satu hitungan melayani semua kunci tepi yang
            # basi kombinasi ini (tepi berjalan dan, dekat
            # pergeseran, tepi berikutnya): jendelanya sama,
            # hanya kunci tepinya berbeda.
            stale_keys = []
            for edge in edges:
                key = (kind, range_key, None, edge)
                hit = _series_cache.get(key)
                if hit is None or hit[1] != _cache_generation\
                        or time.monotonic() - hit[0]\
                        >= _SERIES_WARM_REFRESH_AGE_S:
                    stale_keys.append(key)
            if stale_keys:
                plan.append((kind, range_key, hours, bucket_min,
                             stale_keys))
    if not plan:
        return
    if session_factory is None:
        from app.core.db import SessionLocal

        session_factory = SessionLocal
    async with session_factory() as db:
        if not _is_postgres(db):
            return
        for kind, range_key, hours, bucket_min, stale_keys in plan:
            generation = _cache_generation
            epoch = await _graph_epoch(db)
            try:
                points = await _compute_series_points(
                    db, kind, None, end - timedelta(hours=hours),
                    end, bucket_min)
            except Exception:
                log.exception(
                    "penghangatan seri %s %s gagal; permintaan "
                    "menghitung sinkron seperti biasa",
                    kind, range_key)
                continue
            if await _graph_epoch(db) != epoch:
                continue
            for key in stale_keys:
                _store_series_points(key, points, generation, epoch)


async def _series_warmer_loop() -> None:
    while True:
        try:
            await _warm_series_once()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("penghangatan cache seri graph gagal; "
                          "permintaan menghitung sinkron seperti biasa")
        await asyncio.sleep(_SERIES_WARM_INTERVAL_S)


async def _rollup_probe(db: AsyncSession, kind: str) -> tuple:
    now = time.monotonic()
    # Cache hanya untuk sesi Postgres nyata, pola yang sama dengan
    # cache hitungan stats dan armada: sesi fake tes selalu membaca
    # langsung supaya probe satu tes tidak bocor ke tes berikutnya
    # lewat kunci per-kind (putaran 57).
    use_cache = _is_postgres(db)
    generation = _cache_generation
    cached = _rollup_probe_cache.get(kind) if use_cache else None
    if cached is not None and cached[1] == generation and now - cached[0] < _ROLLUP_PROBE_TTL_S:
        return cached[2]
    # Tiga ujung dalam satu pernyataan subquery skalar (putaran 57):
    # bentuk lama membayar dua round trip per probe dingin, padahal
    # ketiganya probe ujung indeks yang sama seperti _stats_edges.
    rollup_lo = (select(func.min(OnuGraphRollup.hour_start))
                 .where(OnuGraphRollup.kind == kind).scalar_subquery())
    rollup_hi = (select(func.max(OnuGraphRollup.hour_start))
                 .where(OnuGraphRollup.kind == kind).scalar_subquery())
    raw_lo = select(func.min(MODELS[kind].sampled_at)).scalar_subquery()
    lo, hi, raw_min = (await db.execute(
        select(rollup_lo, rollup_hi, raw_lo))).one()
    probe = (lo, hi, raw_min)
    if use_cache and generation == _cache_generation:
        _rollup_probe_cache[kind] = (now, generation, probe)
    return probe


async def _marker_blocks(db: AsyncSession, marker: dict, onu_ids) -> bool:
    """Penanda hanya memblokir cakupan yang beririsan dengan cakupan
    penandanya. Penanda cakupan semua ONU (onu_ids None) memblokir
    semua; permintaan tanpa cakupan (semua ONU) diblokir penanda apa
    pun. Penanda rusak ditangani pemanggil (memblokir semua)."""
    marker_ids = marker["onu_ids"]
    if marker_ids is None or onu_ids is None:
        return True
    if isinstance(onu_ids, (list, tuple, set)):
        return bool(set(marker_ids) & set(onu_ids))
    overlap = await db.scalar(
        select(func.count()).select_from(Onu).where(
            Onu.id.in_(marker_ids), Onu.id.in_(onu_ids)))
    return bool(overlap)


async def _rollup_gates(db: AsyncSession, kind: str, start: datetime,
                        end: datetime, onu_ids=None) -> bool:
    """Gerbang global rollup: tidak ada penanda kotor yang memblokir
    dan backfill menjangkau awal rentang serta segar sampai dekat
    akhir rentang. Kelengkapan per ONU dinilai terpisah oleh
    _uncovered_onu_ids."""
    # Jendela kotor yang bertindih rentang ini berarti rollup-nya bisa
    # masih memuat data yang sudah dihapus: layani dari mentah sampai
    # refresh menyembuhkannya. Penanda rusak diperlakukan sama (tidak
    # siap) supaya keadaan tak terbaca tidak menampilkan data basi.
    # Penanda hanya memblokir cakupan yang beririsan dengannya:
    # penanda OLT lain tidak membuat seri OLT ini lambat tanpa alasan.
    for _key, marker in await _dirty_markers(db):
        if marker is None:
            return False
        if kind in marker["kinds"] and marker["start"] < end and marker["end"] > start\
                and await _marker_blocks(db, marker, onu_ids):
            return False
    lo, hi, raw_min = await _rollup_probe(db, kind)
    if lo is None or hi is None:
        return False
    # Toleransi tepi satu jam (sama seperti granularitas per jam
    # lama): lo/hi adalah bucket pertama/terakhir yang BER-SAMPEL,
    # jadi pada data jarang keduanya bisa bergeser dari tepi
    # rentang walau rollup lengkap. Kelengkapan per ONU dijaga
    # anti-join di bawah; toleransi ini hanya membuktikan backfill
    # menjangkau awal rentang dan refresh segar sampai dekat akhir.
    needed_lo = _floor_bucket(max(start, raw_min)) if raw_min is not None else _floor_bucket(start)
    # Batas atas kesegaran (putaran 207 E): hi adalah bucket
    # terakhir yang BER-SAMPEL, jadi hi sesudah bucket berjalan
    # berarti bucket masa depan (jam miring) memenangkan max()
    # dan bukti "refresh segar sampai dekat akhir rentang" di
    # bawah lolos trivial walau rantai refresh sebenarnya sudah
    # berhenti berjam-jam. Bucket masa depan tidak membuktikan
    # kesegaran apa pun: gerbang menolak dan jalur mentah yang
    # jujur melayani sampai waktu nyata mencapai bucket itu.
    # Batasnya max(end, sekarang) supaya panggilan ber-akhir
    # historis (tes, rentang lampau) yang hi-nya sah melewati
    # end tetapi tidak melewati sekarang tetap lolos: bucket
    # yang mulai sesudah cap itu adalah bucket masa depan.
    fresh_hi_cap = max(end, datetime.now(UTC))
    return (lo <= needed_lo + timedelta(hours=1)
            and hi >= _floor_bucket(end) - timedelta(hours=1)
            and hi <= fresh_hi_cap)


# Probe ujung tingkat kasar (min/max bucket_start) di-cache dengan
# pola yang sama seperti probe halus: TTL 30 detik, hanya sesi
# Postgres nyata, generasi cache yang sama (recompute kasar dan
# halus sama-sama menaikkannya).
_coarse_probe_cache: dict[str, tuple[float, int, tuple]] = {}


async def _coarse_probe(db: AsyncSession, kind: str) -> tuple:
    now = time.monotonic()
    use_cache = _is_postgres(db)
    generation = _cache_generation
    cached = _coarse_probe_cache.get(kind) if use_cache else None
    if cached is not None and cached[1] == generation and now - cached[0] < _ROLLUP_PROBE_TTL_S:
        return cached[2]
    coarse_lo = (select(func.min(OnuGraphRollupCoarse.bucket_start))
                 .where(OnuGraphRollupCoarse.kind == kind).scalar_subquery())
    coarse_hi = (select(func.max(OnuGraphRollupCoarse.bucket_start))
                 .where(OnuGraphRollupCoarse.kind == kind).scalar_subquery())
    lo, hi = (await db.execute(select(coarse_lo, coarse_hi))).one()
    probe = (lo, hi)
    if use_cache and generation == _cache_generation:
        _coarse_probe_cache[kind] = (now, generation, probe)
    return probe


async def _coarse_gates(db: AsyncSession, kind: str, start: datetime,
                        end: datetime) -> bool:
    """Tingkat kasar boleh melayani rentang ini: backfill kasar
    menjangkau awal rentang dan segar sampai dekat akhir rentang.

    Penanda kotor dan kelengkapan per ONU dinilai gerbang halus
    (_rollup_gates + _uncovered_onu_ids) yang selalu dinilai lebih
    dulu: tingkat kasar diturunkan dari tingkat halus pada refresh
    yang sama, jadi rantai kasar lengkap persis bila rantai halus
    lengkap dan ujung kasar di sini menjangkau rentang. Toleransi
    satu bucket kasar di kedua tepi, kelas yang sama dengan
    toleransi satu jam gerbang halus: lo/hi adalah bucket pertama/
    terakhir yang BER-SAMPEL, jadi pada data jarang keduanya bisa
    bergeser dari tepi rentang walau rantai kasar lengkap."""
    lo, hi = await _coarse_probe(db, kind)
    if lo is None or hi is None:
        return False
    _fine_lo, _fine_hi, raw_min = await _rollup_probe(db, kind)
    needed_lo = _floor_coarse(max(start, raw_min))\
        if raw_min is not None else _floor_coarse(start)
    # Batas atas kesegaran yang sama dengan gerbang halus
    # (putaran 207 E): bucket kasar masa depan tidak membuktikan
    # rantai kasar segar.
    fresh_hi_cap = max(end, datetime.now(UTC))
    return (lo <= needed_lo + COARSE_BUCKET
            and hi >= _floor_coarse(end) - COARSE_BUCKET
            and hi <= fresh_hi_cap)


# Plafon ONU tak tercakup yang masih dilayani hibrida rollup+mentah
# (putaran 117 E): di atas plafon ini keadaan rollup tidak lagi
# "straggler sesudah refresh 15 menit" melainkan pembangunan ulang
# besar, dan agregasi mentah penuh adalah jalur yang jujur.
_HYBRID_MAX_UNCOVERED = 500


async def _uncovered_onu_ids_tail(db: AsyncSession, kind: str,
                                  start: datetime, end: datetime,
                                  scope_key) -> list[int] | None:
    """Jalur cepat anti-join cakupan lewat kandidat ekor rentang.

    Mengembalikan daftar id tak tercakup yang melayani baris seri
    yang sama persis dengan anti-join penuh, atau None bila
    syarat kelengkapan rollup tidak terbukti (pemanggil memakai
    anti-join penuh). Daftarnya sendiri boleh berbeda dari
    bentuk penuh pada satu kelas ONU: ONU yang sampelnya hanya
    ada pada tepi awal [start, ceil(start)) tidak ikut daftar
    ini (lihat di bawah), dan kelas itu tidak menyumbang baris
    apa pun pada jalur rollup maupun hibrida.

    Bentuk penuh memprobe dua EXISTS per ONU cakupan (terukur
    produksi 2026-12-07: 231 ms dingin untuk armada 4.674 ONU
    pada rentang 1d, di-cache hanya 10 detik; bentuk ekor ini
    122 ms pada data yang sama). Padahal bila
    probe rollup membuktikan backfill menjangkau awal rentang
    dan segar sampai dekat akhir rentang (syarat yang sama
    dengan gerbang _rollup_gates), rollup lengkap untuk semua
    bucket sebelum bucket terakhirnya (hi): refresh menulis
    ulang jendela berantai dari sampel mentah tertua/celah ONU
    baru sampai bucket berjalan dalam transaksi per potongan,
    jadi ONU ber-sampel mentah pada [ceil(start), hi) pasti
    punya baris rollup pada rentang. ONU tak tercakup yang bisa
    menyumbang baris seri karena itu hanya bisa ber-sampel pada
    ekor [hi, end) sesudah refresh terakhir (bucket hi sendiri
    ikut: sampel pertama ONU pada bucket hi yang tiba sesudah
    refresh belum ter-rollup). Kandidat dibaca sebagai DISTINCT
    onu_id jendela ekor itu dari indeks (sampled_at, onu_id)
    (terbatas ~1,5 jam sampel oleh syarat hi), lalu anti-probe
    rollup yang sama menilai kandidat itu saja.

    Jendela tepi awal [start, ceil(start)) yang dulu ikut
    dibaca (putaran 144) dibuang putaran 150: bucket rollup
    parsial itu memang dilewati seri rollup, dan bagian mentah
    hibrida juga mulai dari ceil(start) yang sama
    (_series_rows_hybrid), jadi ONU ber-sampel hanya pada tepi
    awal tidak menyumbang baris pada kedua jalur itu. Membacanya
    hanya memaksa seri menjawab lewat hibrida (gabungan dua
    tingkat) padahal barisnya sama dengan jalur rollup murni,
    dan menghitung ONU mati sejak awal rentang ke plafon
    hibrida seolah rollup sedang dibangun ulang. Terukur
    produksi 2026-12-08 (traffic 1d, cakupan semua ONU, hangat):
    dua jendela 56,0 ms menjadi satu jendela 46,2 ms, dan
    daftar kedua bentuk sama pada data saat itu (0 selisih
    EXCEPT). Penanda kotor tidak perlu dinilai di
    sini: ia hanya bisa menyisakan baris rollup berlebih untuk
    mentah yang terhapus (membuat ONU tampak tercakup), dan
    gerbang _rollup_gates sudah menolak jalur rollup selama
    penanda bertindih, jadi daftar ini tidak pernah dipakai
    untuk melayani seri dari rollup basi. Syarat probe gagal
    (backfill belum menjangkau, refresh basi, pembangunan
    ulang granularitas/posisi berjalan) menjawab None dan
    anti-join penuh yang menjawab, semantiknya tidak berubah
    pada keadaan apa pun."""
    lo, hi, raw_min = await _rollup_probe(db, kind)
    # hi di luar rentang (hi >= end): jendela ekor [hi, end)
    # kosong, dan daftar kosongnya akan mengaku semua ONU
    # tercakup padahal kelengkapan rantai refresh untuk rentang
    # yang seluruhnya mendahului hi tidak terbukti oleh probe
    # ini (recompute parsial per ONU bisa meninggalkan ONU tak
    # tercakup di tengah rentang). Anti-join penuh yang
    # menjawab (putaran 177; jalur produksi end=sekarang
    # selalu hi < end, jadi syarat ini tidak mengubahnya).
    if lo is None or hi is None or hi <= start or hi >= end:
        return None
    needed_lo = _floor_bucket(max(start, raw_min))\
        if raw_min is not None else _floor_bucket(start)
    if not (lo <= needed_lo + timedelta(hours=1)
            and hi >= _floor_bucket(end) - timedelta(hours=1)):
        return None
    model = MODELS[kind]
    ceil_start = _ceil_bucket(start)
    # Satu statement: kandidat DISTINCT jendela ekor menjadi
    # semi-join, anti-probe rollup yang sama menilai kandidat
    # itu saja (terukur produksi 2026-12-07: 122 ms melawan
    # anti-join penuh 231 ms pada armada yang sama; bentuk dua
    # statement kandidat-lalu-probe membayar round trip dan
    # materialisasi daftar yang sama di Python). Jendela tepi
    # awal tidak dibaca: ONU ber-sampel hanya di sana tidak
    # menyumbang baris rollup/hibrida (keduanya mulai dari
    # ceil_start), jadi ia tidak perlu dinilai anti-probe
    # (putaran 150).
    candidates = (
        select(model.onu_id)
        .where(model.sampled_at >= hi,
               model.sampled_at < end)
        .distinct())
    if scope_key is not None:
        candidates = candidates.where(
            _onu_id_in(db, model.onu_id, list(scope_key),
                       "coverage_tail_ids"))
    has_rollup = exists(select(1).select_from(OnuGraphRollup).where(
        OnuGraphRollup.onu_id == Onu.id,
        OnuGraphRollup.kind == kind,
        OnuGraphRollup.hour_start >= ceil_start,
        OnuGraphRollup.hour_start < end))
    stmt = (select(Onu.id)
            .where(Onu.id.in_(candidates), ~has_rollup)
            .order_by(Onu.id).limit(_HYBRID_MAX_UNCOVERED + 1))
    return [int(i) for i in (await db.execute(stmt)).scalars().all()]


async def _uncovered_onu_ids(db: AsyncSession, kind: str, start: datetime,
                             end: datetime, onu_ids=None,
                             pon=None) -> list[int] | None:
    """Id ONU cakupan ber-sampel mentah pada rentang tanpa baris
    rollup pada rentang, terurut menaik; None bila jumlahnya
    melewati plafon hibrida.

    Anti-join dua EXISTS yang sama dengan gerbang cakupan putaran
    37 (probe indeks unik (onu_id, kind, hour_start) dan
    (onu_id, sampled_at) per ONU cakupan), tetapi mengembalikan
    id-nya sebatas plafon+1 alih-alih satu boolean: id inilah yang
    dilayani agregasi mentah terbatas pada jalur hibrida, jadi
    satu ONU baru sesudah refresh rollup 15 menit tidak lagi
    memaksa seluruh armada membayar agregasi mentah 24 jam
    (terukur produksi 2026-12-07: seri signal 24,6 detik dan
    traffic 8,1 detik pada jendela tak tercakup, melawan <1 detik
    jalur rollup). Setiap onu_id histori ada di tabel onus (FK,
    soft-delete saja) sehingga kandidat dari onus setara kandidat
    dari histori.

    Pada seri PON (pon terisi, traffic) kedua EXISTS memakai
    predikat posisi yang sama dengan agregasinya: ONU yang pindah
    PON sesudah refresh punya baris rollup posisi lama pada
    rentang, tetapi sampel posisi barunya belum ter-rollup; tanpa
    predikat posisi ia terbaca tercakup dan seri PON baru
    kehilangan sampelnya sampai refresh berikutnya.

    Daftar di-cache 10 detik per (jenis, cakupan, bucket tepi
    rentang, PON) pada sesi Postgres nyata (putaran 69): daftar
    basi hanya berarti ONU yang baru bersampel sesudah daftar
    tersimpan absen dari rata-rata selama sisa TTL, kelas kebasian
    yang sama dengan vonis boolean sebelumnya; penanda kotor
    tetap dibaca segar di _rollup_gates dan recompute_rollup
    mengosongkan cache ini bersama cache probe. Sesi fake tes
    tidak memakai cache (pola cache stats/armada)."""
    if isinstance(onu_ids, (list, tuple, set)) and not onu_ids:
        return []  # cakupan kosong: tidak ada ONU yang bisa hilang
    use_cache = _is_postgres(db)
    cache_key = None
    scope_key = None
    if use_cache:
        scope_key = await _fleet_scope_key(db, onu_ids)
        pon_key = None
        if pon is not None:
            pon_key = (pon[0], pon[1],
                       tuple(sorted(int(i) for i in pon[2])))
        cache_key = (kind, scope_key,
                     _floor_bucket(start), _floor_bucket(end), pon_key)
        hit = _coverage_cache.get(cache_key)
        if hit is not None and hit[1] == _cache_generation and time.monotonic() - hit[0] < _COVERAGE_CACHE_TTL_S:
            return hit[2]
    # Jalur cepat kandidat ekor (putaran 144) hanya untuk sesi
    # Postgres nyata tanpa predikat PON: seri PON cakupannya
    # sebatas penyumbang satu PON (ratusan ONU) sehingga
    # anti-join penuhnya sudah murah, dan predikat posisinya
    # tidak ikut bentuk ekor. Syarat kelengkapan probe tidak
    # terbukti menjawab None dan anti-join penuh di bawah yang
    # menjawab; hasil keduanya identik (lihat
    # _uncovered_onu_ids_tail).
    generation = _cache_generation
    ids: list[int] | None = None
    if use_cache and pon is None:
        ids = await _uncovered_onu_ids_tail(
            db, kind, start, end, scope_key)
    if ids is None:
        ids = await _uncovered_onu_ids_full(
            db, kind, start, end, onu_ids, pon, use_cache, scope_key)
    result: list[int] | None = (
        ids if len(ids) <= _HYBRID_MAX_UNCOVERED else None)
    if use_cache and generation == _cache_generation:
        _store_coverage(cache_key, result, generation)
    return result


async def _uncovered_onu_ids_full(db: AsyncSession, kind: str,
                                  start: datetime, end: datetime,
                                  onu_ids, pon, use_cache: bool,
                                  scope_key) -> list[int]:
    """Anti-join cakupan penuh: dua EXISTS per ONU cakupan.

    Bentuk asal putaran 117; jalur cepat kandidat ekor
    (_uncovered_onu_ids_tail) menggantikannya hanya bila
    kelengkapan rollup terbukti probe, dan bentuk ini tetap
    menjawab seri PON serta semua keadaan probe gagal."""
    model = MODELS[kind]
    raw_where = [model.onu_id == Onu.id,
                 model.sampled_at >= start, model.sampled_at < end]
    rollup_where = [OnuGraphRollup.onu_id == Onu.id,
                    OnuGraphRollup.kind == kind,
                    OnuGraphRollup.hour_start >= _ceil_bucket(start),
                    OnuGraphRollup.hour_start < end]
    if pon is not None and kind == "traffic":
        raw_where.append(_pon_predicate(
            db, model.slot, model.port, model.onu_id, pon))
        rollup_where.append(_pon_predicate(
            db, OnuGraphRollup.slot, OnuGraphRollup.port,
            OnuGraphRollup.onu_id, pon))
    has_raw = exists(select(1).select_from(model).where(*raw_where))
    has_rollup = exists(select(1).select_from(OnuGraphRollup).where(
        *rollup_where))
    stmt = (select(Onu.id).where(has_raw, ~has_rollup)
            .order_by(Onu.id).limit(_HYBRID_MAX_UNCOVERED + 1))
    if onu_ids is not None:
        # Kunci cakupan termaterialisasi dipakai ulang sebagai daftar
        # IN anti-join: subquery cakupan tidak dievaluasi dua kali,
        # dan kunci cache serta anti-join membaca potret cakupan yang
        # sama. Tanpa cache (sesi fake), bentuk asal dipertahankan.
        stmt = stmt.where(_onu_id_in(
            db, Onu.id,
            list(scope_key) if use_cache else
            list(onu_ids) if isinstance(onu_ids, (list, tuple, set))
            else onu_ids, "coverage_onu_ids"))
    return [int(i) for i in (await db.execute(stmt)).scalars().all()]


async def _rollup_ready(db: AsyncSession, kind: str, start: datetime, end: datetime,
                        onu_ids=None, pon=None) -> bool:
    """Rollup boleh melayani rentang ini hanya bila backfill-nya menjangkau
    awal rentang (atau awal data mentah bila lebih muda) dan segar sampai
    dekat akhir rentang. Di luar itu seri jatuh kembali ke agregasi
    mentah: lebih lambat, tetapi tidak pernah menampilkan celah palsu.

    Siap berarti gerbang global lolos DAN tidak ada ONU tak
    tercakup: bentuk ketat ini dipertahankan untuk pemanggil dan
    tes lama; jalur seri memakai _rollup_gates + _uncovered_onu_ids
    langsung supaya straggler terbatas dilayani hibrida."""
    if not await _rollup_gates(db, kind, start, end, onu_ids):
        return False
    return await _uncovered_onu_ids(db, kind, start, end, onu_ids,
                                    pon=pon) == []


def _covered_buckets(rows: list, fleet_total: int | None = None,
                     fleet_by_bucket: dict | None = None) -> list:
    """Buang bucket agregat yang cakupan ONU-nya jauh di bawah armada.

    Rata-rata OLT/PON dari segelintir ONU menyesatkan: bucket terakhir yang
    baru berisi bacaan sesaat satu ONU (mis. Get Status menulis sampel signal
    satu ONU sebelum sinkron massal berikutnya mendarat) tampil sebagai
    lonjakan rata-rata OLT. Lantai cakupannya separuh ARMADA aktif dalam
    cakupan seri (total dari _fleet_by_bucket), bukan separuh cakupan
    terbesar seri: lantai berbasis puncak menyembunyikan gangguan massal,
    karena saat separuh armada down tanpa baris histori, puncak seri ikut
    turun dan bucket sisa segelintir ONU lolos seolah cakupan penuh.
    Dengan lantai armada, bucket di bawah separuh armada menjadi celah
    jujur di garis. fleet_total None (pemanggil lama/tes): armada ditaksir
    dari kolom total terbesar baris (atau terukur terbesar untuk baris
    4-tuple lama). Seri satu ONU (armada 1, lantai 0,5) tidak pernah
    membuang bucket berukuran 1; bucket tanpa nilai terukur sama sekali
    (rata-rata NULL) selalu gugur. Baris berbentuk (bucket, rata_a,
    rata_b, jumlah_onu_terukur, jumlah_onu_total, terukur_a,
    terukur_b). Lantai dinilai PER ARAH (putaran 377): terukur
    gabungan (n_a>0 ATAU n_b>0) meloloskan rata-rata arah yang
    hanya dari segelintir ONU bila arah lawannya penuh, dan
    onu_measured gabungan mengklaim cakupan itu untuk kedua arah.
    Arah di bawah lantai menjadi celah jujur (None) tanpa
    menjatuhkan arah yang lolos; bucket gugur bila kedua arah
    gugur. Indeks 3 baris hasil ditulis ulang menjadi cakupan
    terkecil arah yang tampil, jadi onu_measured tidak pernah
    melebihkan cakupan arah mana pun yang ditampilkan. Baris
    lama tanpa cakupan per arah (<= 5 kolom, tes) dinilai dari
    terukur gabungan seperti sebelumnya."""
    if not rows:
        return rows
    if fleet_total is None:
        fleet_total = max(r[4] if len(r) > 4 else r[3] for r in rows)
    # Armada per bucket (dari created_at/deleted_at) menang atas armada
    # saat ini: bucket historis yang penuh pada masanya tidak boleh
    # dibuang menjadi celah palsu hanya karena armada sesudahnya tumbuh.
    def floor_of(row) -> float:
        fleet = fleet_total
        if fleet_by_bucket is not None:
            fleet = fleet_by_bucket.get(row[0], fleet_total)
        return fleet / 2
    covered = []
    for r in rows:
        floor = floor_of(r)
        if len(r) <= 6:
            if r[3] >= floor and r[3] > 0:
                covered.append(r)
            continue
        measured_a = int(r[5] or 0)
        measured_b = int(r[6] or 0)
        a = r[1] if measured_a >= floor and measured_a > 0 else None
        b = r[2] if measured_b >= floor and measured_b > 0 else None
        shown = [m for m, value in ((measured_a, a), (measured_b, b))
                 if value is not None]
        if shown:
            covered.append((r[0], a, b, min(shown), *tuple(r)[4:]))
    return covered


# Larik peristiwa armada (created_at/deleted_at terurut + total
# aktif) di-cache per cakupan termaterialisasi selama 30 detik, pola
# yang sama dengan cache probe rollup: halaman Graph Data menembak
# seri trafik dan sinyal sekaligus, dan tanpa cache tiap panggilan
# mengulang pemindaian cakupan + sortir yang sama persis. Sejak
# putaran 329 B329-1 hit cache juga memvalidasi epoch mutasi
# armada DB (trigger migrasi 069): ONU dibuat/dihapus proses
# mana pun membatalkan larik basi seketika, TTL 30 detik hanya
# plafon umur entri yang epoch-nya masih sama. Kunci = tuple id
# cakupan termaterialisasi (None = seluruh armada) sehingga
# perubahan cakupan tidak pernah menyajikan larik cakupan lain.
# Entri berbentuk (cap monoton, epoch armada, larik). Hanya sesi
# Postgres nyata yang memakai cache; sesi fake tes selalu
# memindai langsung (pola cache hitungan stats).
_FLEET_CACHE_TTL_S = 30.0
_fleet_cache: dict[tuple | None, tuple[float, int, tuple]] = {}


async def _fleet_scope_key(db: AsyncSession, onu_ids):
    """Cakupan seri -> kunci cache termaterialisasi (None = semua ONU)."""
    if onu_ids is None:
        return None
    if isinstance(onu_ids, (list, tuple, set)):
        return tuple(sorted(int(i) for i in onu_ids))
    return tuple(sorted(int(i) for i in (await db.execute(onu_ids)).scalars()))


async def _fleet_arrays(db: AsyncSession, onu_ids) -> tuple:
    """(created_none, created_sorted, deleted_sorted, total_aktif)
    dari satu pemindaian (created_at, deleted_at) cakupan seri.

    Total aktif diturunkan dari baris yang sama (deleted_at NULL),
    menggantikan COUNT terpisah _fleet_total lama yang memindai
    himpunan yang sama untuk kedua kalinya per panggilan seri."""
    key = await _fleet_scope_key(db, onu_ids)
    if key == ():
        return 0, [], [], 0
    use_cache = _is_postgres(db)
    # Epoch dibaca sebelum hit dinilai dan sebelum pemindaian:
    # mutasi armada yang commit di antara baca epoch dan
    # pemindaian membuat entri tersimpan berlabel epoch lama,
    # jadi panggilan berikutnya menilai epoch baru dan
    # memindai ulang (konservatif, tidak pernah menyajikan
    # larik pra-mutasi sebagai segar). Di dalam snapshot
    # REPEATABLE READ seri, epoch dan pemindaian membaca
    # snapshot yang sama persis.
    epoch = await _fleet_epoch(db) if use_cache else 0
    if use_cache:
        hit = _fleet_cache.get(key)
        if hit is not None and len(hit) == 3 and hit[1] == epoch\
                and time.monotonic() - hit[0] < _FLEET_CACHE_TTL_S:
            return hit[2]
    stmt = select(Onu.created_at, Onu.deleted_at)
    if key is not None:
        stmt = stmt.where(_onu_id_in(db, Onu.id, list(key), "fleet_onu_ids"))
    created_none = 0
    created_sorted: list = []
    deleted_sorted: list = []
    total = 0
    for created_at, deleted_at in await db.execute(stmt):
        if deleted_at is None:
            total += 1
        else:
            deleted_sorted.append(deleted_at)
        if created_at is None:
            created_none += 1
        else:
            created_sorted.append(created_at)
    created_sorted.sort()
    deleted_sorted.sort()
    arrays = (created_none, created_sorted, deleted_sorted, total)
    if use_cache:
        # Kunci cache per cakupan (termasuk per serial ONU)
        # berplafon keras (putaran 192).
        _bounded_cache_store(
            _fleet_cache, key, (time.monotonic(), epoch, arrays),
            _FLEET_CACHE_TTL_S)
    return arrays


async def _fleet_by_bucket(db: AsyncSession, onu_ids, rows: list,
                           width: timedelta | None = None) -> tuple[dict, int]:
    """(peta armada per bucket, total armada aktif) dari satu
    pemindaian cakupan seri. Bucket historis dinilai terhadap
    armada masanya, bukan armada hari ini; total aktif adalah
    penyebut onu_total semua titik (ONU down yang tidak menulis
    baris histori pada bucket itu tetap terhitung, jadi "rata-rata
    dari X dari Y ONU" jujur saat gangguan massal).

    Peristiwa lahir/hapus armada dibaca satu query ramping lalu
    disapu per bucket dengan bisect (putaran 27 menggantikan satu
    count FILTER per bucket yang kompilasi statement-nya mendominasi
    biaya panggilan; bentuk Python O(bucket x armada) lama juga tidak
    dipakai). Halaman Graph Data menembak banyak seri sekaligus,
    jadi kerja per panggilan tidak boleh tumbuh kuadratik terhadap
    armada. Semantik sama persis: ONU ikut armada bucket bila dibuat
    sebelum akhir bucket (dibuat di tengah bucket ikut) dan belum
    terhapus pada awal bucket.
    """
    created_none, created_sorted, deleted_sorted, total = await _fleet_arrays(
        db, onu_ids)
    if not rows:
        return {}, total
    starts = sorted({r[0] for r in rows if r[0] is not None})
    if not starts:
        return {}, total
    # Lebar bucket eksplisit dari pemanggil (RANGES): menebaknya dari
    # selisih antar awal bucket teracuni bucket pertama yang labelnya
    # dijepit ke start oleh _clamp_first_bucket, selisih pertamanya
    # interval parsial sehingga jendela semua bucket menyusut dan ONU
    # yang lahir di ekor bucket tidak terhitung. Tebakan hanya cadangan
    # untuk pemanggil lama/tes tanpa lebar eksplisit. Akhir bucket =
    # min(awal + lebar, awal bucket berikutnya): untuk bucket pertama
    # terjepit akhir sejatinya adalah awal bucket berikutnya, untuk
    # bucket sesudah celah akhir sejatinya awal + lebar.
    if width is None:
        width = timedelta(hours=1)
        diffs = [b - a for a, b in zip(starts, starts[1:]) if b > a]
        if diffs:
            width = min(diffs)
    ends = [min(ts + width, starts[i + 1]) if i + 1 < len(starts) else ts + width
            for i, ts in enumerate(starts)]
    # Armada per bucket dari peristiwa lahir/hapus yang diurutkan
    # sekali lalu disapu per bucket (bisect), bukan satu
    # count FILTER per bucket: bentuk FILTER membangun dan
    # mengompilasi ulang puluhan ekspresi agregat pada tiap
    # panggilan seri (terukur 83 ms untuk 61 bucket x 303 ONU,
    # didominasi kompilasi statement). Sapuan ini O(armada log
    # armada + bucket) di atas larik _fleet_arrays. Semantik sama
    # persis dengan FILTER lama: ONU ikut bucket bila created_at
    # NULL atau < akhir bucket, dan deleted_at NULL atau > awal
    # bucket.
    from bisect import bisect_left, bisect_right

    return {
        ts: created_none + bisect_left(created_sorted, end)
        - bisect_right(deleted_sorted, ts)
        for ts, end in zip(starts, ends, strict=True)
    }, total


def _clamp_first_bucket(rows: list, start: datetime) -> list:
    """Labeli titik pertama max(bucket, start).

    Bucket date_bin selaras epoch bisa mulai sebelum awal rentang
    (bucket pertama hanya berisi sampel sejak start, tetapi labelnya
    mendahului start). Titik pertama dilabeli start supaya sumbu waktu
    tidak mengklaim data sebelum rentang yang diminta. Diterapkan di
    jalur mentah dan rollup supaya keduanya setara."""
    if not rows:
        return rows
    first = rows[0]
    if first[0] is not None and first[0] < start:
        return [(start, *tuple(first)[1:]), *rows[1:]]
    return rows


def _is_postgres(db: AsyncSession) -> bool:
    from app.core.db import is_postgres_session

    return is_postgres_session(db)


async def _set_series_work_mem(db: AsyncSession) -> None:
    """work_mem lokal transaksi untuk agregasi seri.

    Agregasi dua tingkat seri mentah 1m mengurutkan/grouping 2,1 jt
    baris: dengan work_mem bawaan (4 MB) planner memilih
    GroupAggregate + sort eksternal yang menumpahkan ~143 MB temp
    ke disk per panggilan (terukur produksi 2026-12-04). 64 MB
    membuat planner memilih HashAggregate dalam memori (hash aktual
    ~14 MB pada armada saat ini) dan memangkas waktu hangat
    1550 -> 1350 ms tanpa tumpahan disk; hash yang tumbuh melewati
    batas tetap tumpah berbatch secara aman. set_config(..., true)
    = SET LOCAL: hanya transaksi permintaan ini, sesi lain tidak
    terpengaruh. Sesi non-Postgres (fake tes) melewatinya."""
    await _set_series_tuning(db, None, parallel=False)


# Ambang cakupan penalaan paralel seri (putaran 138): di bawah
# ini planner memilih jalur indeks selektif dan biaya paralel
# justru merugikan (terukur cakupan 254 ONU: parallel seq scan
# 280 ms melawan jalur indeks puluhan ms).
_SERIES_PARALLEL_MIN_ONUS = 1_000


async def _set_series_parallel(db: AsyncSession, onu_ids,
                               pon=None) -> None:
    """Penalaan paralel lokal transaksi untuk agregasi seri besar.

    Agregasi dua tingkat seri armada 1m membaca 565 ribu baris
    rollup; planner bawaan memilih HashAggregate serial
    (terukur produksi 2026-12-07: 1.293 ms) karena biaya paralel
    bawaan (setup 1.000, tuple 0,1) menaksir rencana paralel
    lebih mahal daripada kenyataannya pada server 8 CPU ini.
    max_parallel_workers_per_gather=4 saja tidak mengubah
    pilihan planner; menurunkan kedua biaya lokal transaksi
    membuat planner memilih Partial HashAggregate 3 worker
    (552 ms) untuk bentuk yang sama persis. Penalaan hanya
    untuk cakupan besar (armada None atau >= 1.000 ONU) dan
    bukan seri PON: predikat posisi PON selektif lewat indeks
    pon_scan, dan biaya paralel rendah bisa menyeret planner
    ke parallel seq scan atas seluruh rollup. set_config(...,
    true) = SET LOCAL seperti work_mem di atas: hanya transaksi
    permintaan ini. Sesi non-Postgres melewatinya."""
    await _set_series_tuning(db, onu_ids, pon, work_mem=False)


async def _set_series_tuning(db: AsyncSession, onu_ids, pon=None, *,
                             work_mem: bool = True,
                             parallel: bool = True) -> None:
    """Penalaan lokal transaksi jalur seri dalam SATU statement.

    Keempat jalur baris seri (mentah, rollup, hibrida, kasar)
    memasang work_mem dan, untuk cakupan besar non-PON, ketiga
    kunci paralel di atas. Keduanya set_config(..., true) atas
    transaksi yang sama dan tidak saling bergantung, jadi bentuk
    dua statement berurutan membayar satu round trip murni per
    eksekusi jalur: seri armada teriris menjalankannya pada empat
    sesi irisan sejajar (delapan statement penalaan untuk empat
    agregasi) dan penghangat latar membayarnya lagi tiap siklus
    per kombinasi yang diminta (putaran 507 E). Gerbangnya sama
    persis dengan dua pembungkus di atas, yang kini mendelegasikan
    ke definisi ini: sesi non-Postgres tidak memasang apa pun,
    cakupan kecil dan seri PON hanya work_mem, dan penalaan tetap
    statement pertama jalur seri."""
    if not _is_postgres(db):
        return
    configs = []
    if work_mem:
        configs.append("set_config('work_mem', '64MB', true)")
    if parallel and pon is None and (
            onu_ids is None or (
                isinstance(onu_ids, (list, tuple, set))
                and len(onu_ids) >= _SERIES_PARALLEL_MIN_ONUS)):
        configs.extend((
            "set_config('max_parallel_workers_per_gather', '4', true)",
            "set_config('parallel_setup_cost', '100', true)",
            "set_config('parallel_tuple_cost', '0.01', true)"))
    if configs:
        await db.execute(text("SELECT " + ", ".join(configs)))


# Cakupan PON untuk seri per PON (P6): (slot, port, id ONU anggota
# PON saat ini). Predikatnya memilih sampel yang cap posisinya
# persis PON ini, ditambah sampel lama tanpa cap posisi (NULL,
# sebelum putaran 90) milik anggota saat ini — satu-satunya
# atribusi yang tersedia untuk histori lama itu.
PonScope = tuple[int, int, list]


def _pon_predicate(db: AsyncSession, slot_col, port_col, onu_col,
                   pon: PonScope):
    slot, port, legacy_ids = pon
    stamped = and_(slot_col == slot, port_col == port)
    if not legacy_ids:
        return stamped
    return or_(stamped,
               and_(slot_col.is_(None),
                    _onu_id_in(db, onu_col, legacy_ids, "pon_legacy_ids")))


def _raw_inner_stmt(db: AsyncSession, kind: str, start: datetime,
                    end: datetime, onu_ids, bucket_min: int,
                    pon: PonScope | None = None,
                    param_name: str = "range_onu_ids"):
    """Tingkat dalam agregasi mentah: jumlah+hitungan per (bucket, ONU).

    Satu definisi untuk jalur mentah penuh dan bagian mentah jalur
    hibrida (putaran 117 E) supaya ekspresi nilai dan predikat PON
    tidak menyimpang antar jalur."""
    model = MODELS[kind]
    expr_a, expr_b = _value_exprs(kind, model)
    bucket = func.date_bin(timedelta(minutes=bucket_min), model.sampled_at, EPOCH)
    where = _range_filter(model, start, end, onu_ids, db, param_name)
    if pon is not None:
        where.append(_pon_predicate(db, model.slot, model.port,
                                     model.onu_id, pon))
    # Jumlah float8, bukan sum(bigint/numeric) yang berakumulasi
    # numeric arbitrer per baris (putaran 138): tingkat luar
    # memang membagi hasil jumlah ini sebagai Float, jadi cast
    # di dalam sum hanya memindahkan konversi yang sama ke
    # sebelum akumulasi. Presisi aman: satu grup (bucket, ONU)
    # memuat paling banyak 144 sampel trafik (bucket 720 menit /
    # sampler 5 menit) bernilai bulat bps, jumlahnya jauh di
    # bawah 2^53 sehingga float8 menyimpannya persis; sinyal
    # menjumlah paling banyak 144 nilai dBm dua desimal, galat
    # float8 ~1e-13 tidak mengubah pembulatan dua desimal di
    # _points. count tetap atas ekspresi asal (NULL-nya sama).
    return (select(bucket.label("bucket"), model.onu_id,
                   func.sum(cast(expr_a, Float)).label("sum_a"),
                   func.count(expr_a).label("n_a"),
                   func.sum(cast(expr_b, Float)).label("sum_b"),
                   func.count(expr_b).label("n_b"))
            .where(*where)
            .group_by(bucket, model.onu_id))


def _merge_inner_parts(parts):
    """Gabungan tingkat dalam dikelompokkan ulang per (bucket, ONU).

    Tingkat luar mengasumsikan tepat satu baris per (bucket, ONU):
    avg(sum/n) per baris dan measured menghitung baris. Bagian
    gabungan yang tumpang tindih pada (bucket, ONU) yang sama
    (ekor mentah dan potong rollup pada bucket di atas 30 menit,
    tepi kasar pada bucket 720) membuat ONU terhitung dua kali
    dengan bobot rata-rata parsial yang sama, bukan bobot jumlah
    sampel (putaran 292; bentuk yang sama dengan pengelompokan
    ulang _points_via_rollup per ONU). Menjumlahkan sum dan n
    per (bucket, ONU) mengembalikan satu baris per pasangan
    tanpa mengubah rata-rata per ONU."""
    unioned = union_all(*parts).subquery()
    return (select(unioned.c.bucket, unioned.c.onu_id,
                   func.sum(unioned.c.sum_a).label("sum_a"),
                   func.sum(unioned.c.n_a).label("n_a"),
                   func.sum(unioned.c.sum_b).label("sum_b"),
                   func.sum(unioned.c.n_b).label("n_b"))
            .group_by(unioned.c.bucket, unioned.c.onu_id)).subquery()


def _outer_series_stmt(inner):
    """Tingkat luar agregasi seri atas baris tingkat dalam (bucket,
    onu_id, sum_a, n_a, sum_b, n_b).

    Cakupan = ONU yang benar-benar menyumbang nilai terukur (n_a/n_b > 0),
    bukan sekadar punya baris di bucket: baris baseline tanpa laju
    (bps NULL) sebelumnya ikut dihitung sehingga bucket berisi satu
    bacaan nyata lolos saringan cakupan dan tampil sebagai lonjakan.
    Total per bucket (kolom terakhir) dipertahankan untuk kesetaraan
    mentah/rollup; penyebut yang tampil ke UI adalah armada aktif
    (_fleet_by_bucket lewat _points), bukan hitungan per bucket ini.
    Rata-rata luar: avg(sum/n) per ONU; cast Float supaya pembagian
    traffic (bigint) tidak terpotong integer per ONU. Baris n=0
    menghasilkan NULL dan dilewati avg. Dua kolom terakhir adalah
    cakupan per arah (terukur_a, terukur_b) untuk lantai per arah
    _covered_buckets (putaran 377); terukur gabungan dipertahankan
    di indeks 3 untuk bentuk baris lama."""
    measured = func.count(case((or_(inner.c.n_a > 0, inner.c.n_b > 0), 1)))
    measured_a = func.count(case((inner.c.n_a > 0, 1)))
    measured_b = func.count(case((inner.c.n_b > 0, 1)))
    return (select(inner.c.bucket,
                   func.avg(cast(inner.c.sum_a, Float)
                            / func.nullif(inner.c.n_a, 0)),
                   func.avg(cast(inner.c.sum_b, Float)
                            / func.nullif(inner.c.n_b, 0)),
                   measured, func.count(), measured_a, measured_b)
            .group_by(inner.c.bucket).order_by(inner.c.bucket))


async def _series_rows_raw(db: AsyncSession, kind: str, start: datetime, end: datetime,
                           onu_ids, bucket_min: int,
                           pon: PonScope | None = None) -> list:
    """Baris (bucket, rata_a, rata_b, cakupan_onu, total_onu) dari sampel mentah.

    Agregasi dua tingkat: tingkat dalam menjumlah per (bucket, ONU),
    tingkat luar merata-rata rata-rata PER ONU (avg(sum_a/n_a)), bukan
    rata-rata tertimbang jumlah sampel: ONU yang kebetulan menulis lebih
    banyak sampel dalam satu bucket tidak boleh mendominasi rata-rata
    armada. Cakupan = ONU berbeda yang menyumbang nilai terukur, tanpa
    count(distinct) yang memaksa Postgres mengurutkan jutaan baris
    mentah per bucket — terukur produksi 2026-12-03: seri traffic 1m
    1797 ms dan signal 1m 931 ms dengan bentuk satu tingkat.
    """
    inner = _raw_inner_stmt(db, kind, start, end, onu_ids, bucket_min,
                            pon).subquery()
    await _set_series_tuning(db, onu_ids, pon)
    return _clamp_first_bucket(
        list(await db.execute(_outer_series_stmt(inner))), start)


def _rollup_onu_filter(db: AsyncSession, onu_ids):
    """Filter scope ONU untuk query rollup: delegasi ke _onu_id_in
    supaya bentuk ANY/IN hanya hidup di satu tempat."""
    return _onu_id_in(db, OnuGraphRollup.onu_id, onu_ids, "rollup_onu_ids")


def _rollup_inner_stmt(db: AsyncSession, kind: str, start: datetime,
                       end: datetime, onu_ids, bucket_min: int,
                       pon: PonScope | None = None,
                       exclude_onu_ids=None):
    """Tingkat dalam agregasi rollup: jumlah+hitungan per (bucket, ONU).

    Satu definisi untuk jalur rollup dan bagian rollup jalur
    hibrida (putaran 117 E)."""
    where = [OnuGraphRollup.kind == kind,
             OnuGraphRollup.hour_start >= _ceil_bucket(start),
             OnuGraphRollup.hour_start < end]
    if onu_ids is not None:
        where.append(_rollup_onu_filter(db, onu_ids))
    excluded = _onu_id_not_in(db, OnuGraphRollup.onu_id,
                              exclude_onu_ids, "rollup_excluded_onu_ids")
    if excluded is not None:
        # Kesaling-lepasan hibrida per konstruksi statement
        # (putaran 328 E328-2): daftar tak tercakup bisa basi
        # 10 detik sesudah refresh worker menutup celahnya,
        # jadi bagian rollup mengecualikan id itu di dalam
        # statement yang sama dan bagian mentah melayaninya
        # penuh; tanpa ini sampel yang sama terhitung dua kali.
        where.append(excluded)
    if pon is not None:
        where.append(_pon_predicate(db, OnuGraphRollup.slot,
                                     OnuGraphRollup.port,
                                     OnuGraphRollup.onu_id, pon))
    # Bucket sebesar granularitas rollup: hour_start sudah selaras
    # bucket 30 menit (recompute menulis date_bin dan granularitas
    # dijaga _ensure_rollup_granularity), jadi pengelompokan
    # hour_start langsung setara date_bin(30 menit, hour_start)
    # dan mengalir sebagai GroupAggregate atas indeks
    # (kind, hour_start, onu_id) tanpa HashAggregate puluhan ribu
    # grup (terukur produksi 2026-12-07: 384,0 ms melawan 487,1 ms
    # bentuk date_bin pada work_mem aplikasi; kesetaraan kedua
    # bentuk dibuktikan EXCEPT 0 baris beda).
    if bucket_min == ROLLUP_BUCKET_MIN:
        bucket = OnuGraphRollup.hour_start
    else:
        bucket = func.date_bin(timedelta(minutes=bucket_min),
                               OnuGraphRollup.hour_start, EPOCH)
    # Jumlah float8 seperti tingkat dalam mentah (putaran 138):
    # sum_a/sum_b rollup bertipe Numeric(20,2), dan sum(numeric)
    # atas 111 ribu baris seri 1d terukur menjadi biaya tingkat
    # dalam terbesar sesudah pemindaian indeksnya (560 ms
    # menjadi 408 ms bentuk float8, hasil per bucket identik
    # selisih 0 pada pengukuran produksi). Satu grup menggabung
    # paling banyak 24 baris rollup (bucket 720/30 menit);
    # jumlah trafiknya bilangan bulat bps jauh di bawah 2^53
    # dan jumlah sinyalnya <= 24 nilai dua desimal, jadi
    # float8 tidak mengubah rata-rata yang ditampilkan.
    return (select(bucket.label("bucket"), OnuGraphRollup.onu_id,
                   func.sum(cast(OnuGraphRollup.sum_a, Float)).label("sum_a"),
                   func.sum(OnuGraphRollup.n_a).label("n_a"),
                   func.sum(cast(OnuGraphRollup.sum_b, Float)).label("sum_b"),
                   func.sum(OnuGraphRollup.n_b).label("n_b"))
            .where(*where)
            .group_by(bucket, OnuGraphRollup.onu_id))


async def _rollup_tail_bounds(db: AsyncSession, kind: str,
                              start: datetime,
                              end: datetime) -> tuple[datetime, datetime | None]:
    """Batas ekor mentah jalur rollup seri armada (putaran 288).

    Bucket rollup terakhir (hi, max hour_start ber-sampel) bisa
    parsial: refresh 15 menit menulis bucket berjalan sampai
    saat refresh, dan sampel sesudahnya pada bucket yang sama
    belum ter-rollup. Bentuk lama membaca rollup sampai end
    sehingga titik terakhir seri armada/PON basi sampai refresh
    berikutnya (dan bisa gugur lantai cakupan menjadi celah
    palsu), selagi histori per ONU untuk ONU yang sama sudah
    segar lewat ekor mentah _points_via_rollup. Cermin pola itu:
    rollup melayani hour_start < hi, ekor mentah mengambil alih
    [hi, end). Ekor tidak mulai sebelum ceil_bucket(start)
    supaya semantik tepi kiri jalur rollup (bucket pertama
    terpotong dilewati) tidak berubah. Mengembalikan
    (rollup_end, tail_start); tail_start None berarti tidak ada
    ekor (hi mencapai end atau probe kosong)."""
    _lo, hi, _raw_min = await _rollup_probe(db, kind)
    if hi is None or hi >= end:
        return end, None
    return hi, max(hi, _ceil_bucket(start))


async def _series_rows_rollup(db: AsyncSession, kind: str, start: datetime, end: datetime,
                              onu_ids, bucket_min: int,
                              pon: PonScope | None = None) -> list:
    """Baris yang sama dari rollup 30 menit (bucket kelipatan 30 menit).

    Bucket rollup pertama yang terpotong awal rentang dilewati (bukan
    diisi sampel sebelum rentang): tepi kiri kehilangan < 30 menit
    sampel, dan tidak ada sampel di luar rentang yang ikut terhitung.
    Label bucket pertama dijepit ke start (_clamp_first_bucket) supaya
    titik pertama tidak mendahului awal rentang. Rata-rata luar sama
    seperti jalur mentah: rata-rata dari rata-rata per ONU, dan bucket
    tanpa baris rollup tidak menghasilkan titik (celah jujur).

    Tingkat dalam mengelompokkan per (bucket, ONU): sejak rollup
    traffic terpisah per posisi PON (P6), satu ONU bisa punya dua
    baris pada bucket yang sama (pindah PON di tengah bucket), dan
    rata-rata luar atas baris mentah akan menghitung ONU itu dua
    kali. Pengecualian signal bucket 30 menit (putaran 117 E):
    rollup signal tidak terpisah per posisi (slot/port NULL,
    indeks unik satu baris per ONU per bucket), jadi tingkat dalam
    adalah identitas dan agregasi langsung per hour_start memberi
    baris yang sama persis tanpa HashAggregate 100 ribu grup —
    planner mengalirkannya sebagai GroupAggregate paralel atas
    indeks (kind, hour_start, onu_id). Traffic tetap dua tingkat
    karena baris posisinya memang bisa ganda.

    Ekor mentah (putaran 288, _rollup_tail_bounds): bucket
    rollup terakhir yang parsial tidak dilayani rollup; sampel
    [hi, end) diagregasi mentah dan digabung di tingkat dalam,
    jadi titik terakhir sama segarnya dengan histori per ONU.
    Jalur cepat signal satu tingkat hanya dipakai tanpa ekor:
    dengan ekor, gabungan tingkat dalam adalah bentuk yang
    sama persis untuk bucket-bucket sebelum hi."""
    # Penalaan sesi dipasang sebelum probe ekor: kontrak lama
    # menempatkan work_mem sebagai pernyataan pertama jalur
    # seri, dan probe tidak bergantung padanya.
    await _set_series_tuning(db, onu_ids, pon)
    rollup_end, tail_start = await _rollup_tail_bounds(db, kind, start, end)
    if kind == "signal" and bucket_min == ROLLUP_BUCKET_MIN and pon is None\
            and tail_start is None:
        measured = func.count(case(
            (or_(OnuGraphRollup.n_a > 0, OnuGraphRollup.n_b > 0), 1)))
        # Cakupan per arah yang sama dengan _outer_series_stmt
        # (putaran 377): jalur cepat ini tidak boleh menyajikan
        # bentuk baris yang lebih miskin dari jalur dua tingkat.
        measured_a = func.count(case((OnuGraphRollup.n_a > 0, 1)))
        measured_b = func.count(case((OnuGraphRollup.n_b > 0, 1)))
        stmt = (select(OnuGraphRollup.hour_start.label("bucket"),
                       func.avg(cast(OnuGraphRollup.sum_a, Float)
                                / func.nullif(OnuGraphRollup.n_a, 0)),
                       func.avg(cast(OnuGraphRollup.sum_b, Float)
                                / func.nullif(OnuGraphRollup.n_b, 0)),
                       measured, func.count(), measured_a, measured_b)
                .where(OnuGraphRollup.kind == kind,
                       OnuGraphRollup.hour_start >= _ceil_bucket(start),
                       OnuGraphRollup.hour_start < end)
                .group_by(OnuGraphRollup.hour_start)
                .order_by(OnuGraphRollup.hour_start))
        if onu_ids is not None:
            stmt = stmt.where(_rollup_onu_filter(db, onu_ids))
        return _clamp_first_bucket(list(await db.execute(stmt)), start)
    if tail_start is None:
        inner = _rollup_inner_stmt(db, kind, start, end, onu_ids, bucket_min,
                                   pon).subquery()
    else:
        parts = [
            _rollup_inner_stmt(db, kind, start, rollup_end, onu_ids,
                               bucket_min, pon),
            _raw_inner_stmt(db, kind, tail_start, end, onu_ids,
                            bucket_min, pon)]
        # Bucket di atas granularitas rollup: bucket yang memuat
        # hi menerima potong rollup sebelum hi dan potong mentah
        # sesudah hi untuk ONU yang sama (putaran 292), jadi
        # gabungannya dikelompokkan ulang per (bucket, ONU).
        # Bucket 30 menit saling lepas pada tepi hi.
        inner = _merge_inner_parts(parts) \
            if bucket_min > ROLLUP_BUCKET_MIN \
            else union_all(*parts).subquery()
    # Total dari baris rollup apa pun di bucket: rollup menyimpan baris
    # n=0 per bucket untuk bucket yang semua nilainya NULL, jadi keberadaan
    # baris tingkat dalam sama artinya dengan jalur mentah. Penyebut UI
    # tetap armada aktif (_fleet_by_bucket lewat _points).
    # Bucket di atas granularitas rollup menggabungkan beberapa
    # baris per ONU di tingkat dalam: grupnya puluhan ribu dan
    # meluap ke disk pada work_mem bawaan (terukur lokal putaran
    # 66), jadi work_mem lokal yang sama dengan jalur mentah
    # (dipasang di awal fungsi, sebelum probe ekor).
    return _clamp_first_bucket(
        list(await db.execute(_outer_series_stmt(inner))), start)


async def _series_rows_hybrid(db: AsyncSession, kind: str, start: datetime,
                              end: datetime, onu_ids, bucket_min: int,
                              uncovered: list[int],
                              pon: PonScope | None = None) -> list:
    """Baris seri hibrida: rollup untuk ONU tercakup + mentah terbatas
    untuk ONU tak tercakup (putaran 117 E).

    Refresh rollup berjalan tiap 15 menit; ONU yang baru bersampel
    sesudah refresh terakhir belum punya baris rollup pada rentang
    ini. Bentuk lama menjawab keadaan itu dengan agregasi mentah
    SELURUH armada (terukur produksi 2026-12-07: signal 1d 24,6
    detik, traffic 1d 8,1 detik) padahal yang belum tercakup hanya
    segelintir ONU. Hibrida menggabungkan tingkat dalam rollup
    dengan tingkat dalam mentah yang dibatasi id tak tercakup:
    kedua himpunan (bucket, ONU) saling lepas karena ONU tak
    tercakup menurut definisinya tidak punya baris rollup pada
    [ceil_bucket(start), end), dan bagian mentah dimulai dari tepi
    bucket yang sama supaya semantik tepi kiri identik dengan
    jalur rollup murni. Rata-rata per ONU rollup sama dengan
    rata-rata mentahnya (recompute memakai _value_exprs yang
    sama), jadi hasil hibrida setara agregasi mentah penuh untuk
    ONU tercakup dan mentah untuk sisanya; bucket tanpa sampel
    tetap tidak menghasilkan titik."""
    await _set_series_tuning(db, onu_ids, pon)
    # Ekor mentah putaran 288: ONU tercakup pun mendapat potong
    # mentah [hi, end); bagian mentah tak tercakup berhenti di
    # hi supaya kedua potong mentah tidak tumpang tindih.
    rollup_end, tail_start = await _rollup_tail_bounds(db, kind, start, end)
    rollup_inner = _rollup_inner_stmt(db, kind, start, rollup_end, onu_ids,
                                      bucket_min, pon,
                                      exclude_onu_ids=uncovered)
    raw_inner = _raw_inner_stmt(db, kind, _ceil_bucket(start), rollup_end,
                                uncovered, bucket_min, pon,
                                param_name="range_onu_ids_uncovered")
    parts = [rollup_inner, raw_inner]
    if tail_start is not None:
        parts.append(_raw_inner_stmt(db, kind, tail_start, end, onu_ids,
                                     bucket_min, pon,
                                     param_name="range_onu_ids_tail"))
    # Ekor mentah pada bucket di atas 30 menit tumpang tindih
    # potong rollup pada (bucket, ONU) yang sama (putaran 292,
    # cermin _series_rows_rollup): kelompokkan ulang gabungan.
    # Tanpa ekor kedua bagian saling lepas per ONU: bagian
    # rollup mengecualikan id tak tercakup di dalam statement
    # yang sama (E328-2), jadi daftar basi dari cache cakupan
    # tidak menggandakan sampel ONU yang baru ter-rollup.
    inner = _merge_inner_parts(parts) \
        if tail_start is not None and bucket_min > ROLLUP_BUCKET_MIN \
        else union_all(*parts).subquery()
    return _clamp_first_bucket(
        list(await db.execute(_outer_series_stmt(inner))), start)


def _coarse_inner_stmt(db: AsyncSession, kind: str, start: datetime,
                       end: datetime, onu_ids, bucket_min: int,
                       pon: PonScope | None = None,
                       exclude_onu_ids=None):
    """Tingkat dalam agregasi kasar: jumlah+hitungan per (bucket, ONU)
    dari rollup 240 menit.

    Cermin _rollup_inner_stmt pada tabel kasar: bucket kasar pertama
    yang terpotong awal rentang dilewati (bucket_start >=
    ceil_coarse(start)), tepi kirinya dilayani tingkat halus oleh
    _series_rows_coarse supaya semantik tepi sama persis dengan
    jalur halus (sampel [start, ceil30(start)) tetap terlewati,
    sampel [ceil30(start), ceil240(start)) tetap terhitung)."""
    where = [OnuGraphRollupCoarse.kind == kind,
             OnuGraphRollupCoarse.bucket_start >= _ceil_coarse(start),
             OnuGraphRollupCoarse.bucket_start < end]
    if onu_ids is not None:
        where.append(_onu_id_in(db, OnuGraphRollupCoarse.onu_id, onu_ids,
                                "coarse_onu_ids"))
    excluded = _onu_id_not_in(db, OnuGraphRollupCoarse.onu_id,
                              exclude_onu_ids, "coarse_excluded_onu_ids")
    if excluded is not None:
        where.append(excluded)
    if pon is not None:
        where.append(_pon_predicate(db, OnuGraphRollupCoarse.slot,
                                     OnuGraphRollupCoarse.port,
                                     OnuGraphRollupCoarse.onu_id, pon))
    # Bucket sebesar granularitas kasar: bucket_start sudah selaras
    # bucket 240 menit (recompute kasar menulis date_bin 240), jadi
    # pengelompokan bucket_start langsung setara date_bin(240,
    # bucket_start) dan mengalir sebagai GroupAggregate atas indeks
    # (kind, bucket_start, onu_id), alasan yang sama dengan bucket
    # 30 menit pada _rollup_inner_stmt.
    if bucket_min == COARSE_BUCKET_MIN:
        bucket = OnuGraphRollupCoarse.bucket_start
    else:
        bucket = func.date_bin(timedelta(minutes=bucket_min),
                               OnuGraphRollupCoarse.bucket_start, EPOCH)
    return (select(bucket.label("bucket"), OnuGraphRollupCoarse.onu_id,
                   func.sum(cast(OnuGraphRollupCoarse.sum_a, Float)).label("sum_a"),
                   func.sum(OnuGraphRollupCoarse.n_a).label("n_a"),
                   func.sum(cast(OnuGraphRollupCoarse.sum_b, Float)).label("sum_b"),
                   func.sum(OnuGraphRollupCoarse.n_b).label("n_b"))
            .where(*where)
            .group_by(bucket, OnuGraphRollupCoarse.onu_id))


def _coarse_signal_rows_stmt(db: AsyncSession, start: datetime,
                             end: datetime, onu_ids,
                             exclude_onu_ids=None):
    """Baris kasar signal apa adanya per (bucket 240, ONU), tanpa
    pengelompokan tingkat dalam (putaran 186 E).

    Rollup signal tidak terpisah per posisi PON: recompute kasar
    signal mengelompokkan (onu_id, bucket) dengan slot/port NULL
    dan indeks unik nulls-not-distinct menjamin tepat satu baris
    kasar per (ONU, bucket 240). Tingkat dalam _coarse_inner_stmt
    karena itu identitas untuk signal bucket 240 — pengelompokan
    ulang gabungan di _series_rows_coarse pun identitas, sebab
    ketiga bagiannya saling lepas pada (bucket, ONU): baris kasar
    mulai dari ceil240(start), tepi kiri halus mendarat di bucket
    240 sebelum itu, dan ONU tak tercakup menurut definisinya
    tidak punya baris halus (maka tidak punya baris kasar turunan
    halus) pada rentang ini. Bentuk ini cermin pengecualian signal
    bucket 30 menit putaran 117 E pada tingkat kasar: barisnya
    langsung masuk tingkat luar, planner mengalirkannya sebagai
    GroupAggregate atas indeks (kind, bucket_start, onu_id) tanpa
    dua HashAggregate puluhan ribu grup."""
    stmt = (select(OnuGraphRollupCoarse.bucket_start.label("bucket"),
                   OnuGraphRollupCoarse.onu_id,
                   cast(OnuGraphRollupCoarse.sum_a, Float).label("sum_a"),
                   OnuGraphRollupCoarse.n_a.label("n_a"),
                   cast(OnuGraphRollupCoarse.sum_b, Float).label("sum_b"),
                   OnuGraphRollupCoarse.n_b.label("n_b"))
            .where(OnuGraphRollupCoarse.kind == "signal",
                   OnuGraphRollupCoarse.bucket_start >= _ceil_coarse(start),
                   OnuGraphRollupCoarse.bucket_start < end))
    if onu_ids is not None:
        stmt = stmt.where(_onu_id_in(
            db, OnuGraphRollupCoarse.onu_id, onu_ids, "coarse_onu_ids"))
    excluded = _onu_id_not_in(db, OnuGraphRollupCoarse.onu_id,
                              exclude_onu_ids, "coarse_excluded_onu_ids")
    if excluded is not None:
        stmt = stmt.where(excluded)
    return stmt


async def _series_rows_coarse(db: AsyncSession, kind: str, start: datetime,
                              end: datetime, onu_ids, bucket_min: int,
                              uncovered: list[int],
                              pon: PonScope | None = None) -> list:
    """Baris seri dari tingkat kasar 240 menit (bucket 240/720).

    Tiga bagian tingkat dalam yang saling lepas pada sampelnya:
    kasar untuk bucket kasar utuh [ceil240(start), end), halus
    untuk tepi kiri [ceil30(start), ceil240(start)) yang bucket
    kasarnya terpotong awal rentang, dan mentah terbatas untuk ONU
    tak tercakup halus (definisi _uncovered_onu_ids yang sama:
    tanpa baris halus pada rentang berarti tanpa baris kasar pula,
    karena kasar diturunkan dari halus). Gabungannya dikelompokkan
    ulang per (bucket, ONU) sebelum tingkat luar: pada bucket 720
    tepi kiri halus dan bucket-bucket kasar sesudahnya mendarat di
    bucket 720 yang sama untuk ONU yang sama, dan tanpa
    pengelompokan ulang ONU itu terhitung dua kali pada rata-rata
    luar. Hasilnya identik dengan _series_rows_rollup/
    _series_rows_hybrid untuk data yang sama: jumlah kasar adalah
    jumlah dari jumlah halus, jadi rata-rata per ONU per bucket
    tidak berubah, hanya baris yang dipindai menyusut 8x/24x."""
    # Ekor dua tingkat (putaran 288): bucket kasar terakhir
    # (coarse_hi) dan bucket halus terakhir (hi) sama-sama bisa
    # parsial sesudah refresh. Kasar melayani bucket_start <
    # coarse_hi, halus melayani [coarse_hi, hi), mentah
    # mengambil alih [hi, end): cermin _rollup_tail_bounds pada
    # kedua granularitas. Tanpa ekor (kedua hi mencapai end)
    # bentuknya persis bentuk lama.
    await _set_series_tuning(db, onu_ids, pon)
    _fine_lo, fine_hi, _raw_min = await _rollup_probe(db, kind)
    _coarse_lo, coarse_hi = await _coarse_probe(db, kind)
    coarse_end = coarse_hi if coarse_hi is not None and coarse_hi < end else end
    fine_end = fine_hi if fine_hi is not None and fine_hi < end else end
    tail_start = max(fine_hi, _ceil_bucket(start))\
        if fine_hi is not None and fine_hi < end else None
    # Sinyal bucket 240 tanpa cakupan PON: baris kasar masuk
    # tingkat luar apa adanya (lihat _coarse_signal_rows_stmt);
    # tepi kiri halus dan mentah tak tercakup tetap tingkat dalam
    # terkelompok, dan ketiganya saling lepas pada (bucket, ONU)
    # sehingga pengelompokan ulang gabungan di bawah tidak
    # diperlukan. Trafik dan bucket 720 tetap bentuk terkelompok:
    # trafik bisa punya dua baris posisi per (bucket, ONU) dan
    # bucket 720 menggabungkan tiga baris kasar per ONU. Dengan
    # ekor, bagian halus tengah dan mentah ekor mendarat di
    # bucket kasar berjalan yang sama untuk ONU yang sama,
    # jadi bentuk terkelompok di bawah yang melayani.
    if kind == "signal" and bucket_min == COARSE_BUCKET_MIN and pon is None\
            and tail_start is None and coarse_end >= end:
        parts = [_coarse_signal_rows_stmt(
            db, start, end, onu_ids, exclude_onu_ids=uncovered)]
        if _ceil_coarse(start) > _ceil_bucket(start):
            parts.append(_rollup_inner_stmt(db, kind, start,
                                            _ceil_coarse(start), onu_ids,
                                            bucket_min, pon,
                                            exclude_onu_ids=uncovered))
        if uncovered:
            parts.append(_raw_inner_stmt(db, kind, _ceil_bucket(start), end,
                                         uncovered, bucket_min, pon))
        inner = union_all(*parts).subquery()
        return _clamp_first_bucket(
            list(await db.execute(_outer_series_stmt(inner))), start)
    parts = [_coarse_inner_stmt(db, kind, start, coarse_end, onu_ids,
                                bucket_min, pon,
                                exclude_onu_ids=uncovered)]
    if _ceil_coarse(start) > _ceil_bucket(start):
        parts.append(_rollup_inner_stmt(db, kind, start,
                                        _ceil_coarse(start), onu_ids,
                                        bucket_min, pon,
                                        exclude_onu_ids=uncovered))
    if coarse_end < fine_end:
        # Halus tengah: bucket halus utuh di dalam bucket kasar
        # berjalan yang belum ditutup tingkat kasar.
        parts.append(_rollup_inner_stmt(db, kind, coarse_end, fine_end,
                                        onu_ids, bucket_min, pon,
                                        exclude_onu_ids=uncovered))
    if uncovered:
        parts.append(_raw_inner_stmt(db, kind, _ceil_bucket(start), fine_end,
                                     uncovered, bucket_min, pon,
                                     param_name="range_onu_ids_uncovered"))
    if tail_start is not None:
        parts.append(_raw_inner_stmt(db, kind, tail_start, end, onu_ids,
                                     bucket_min, pon,
                                     param_name="range_onu_ids_tail"))
    return _clamp_first_bucket(
        list(await db.execute(
            _outer_series_stmt(_merge_inner_parts(parts)))), start)


# Pengirisan jendela seri per bucket (putaran 255 E): agregasi dua
# tingkat seri armada membayar transisi agregat per grup (bucket,
# ONU) di satu backend — terukur produksi 2026-12-10: traffic 1d
# 416 ms (125 ribu grup), traffic 2d 676 ms, signal 2d 840 ms,
# signal/traffic 1w kasar 243 ms, 1m 287 ms, dan penghangat latar
# membayar jumlah itu tiap 30 detik. Partial aggregate planner
# tidak menolong: grup hampir sebanyak baris sehingga finalize
# tetap menserialkan transisi yang sama di leader (terukur bentuk
# hashagg-off dan biaya paralel dinolkan sama-sama >= bentuk kini).
# Grup (bucket, ONU) terpisah bersih per rentang bucket, jadi
# jendela diiris pada tepi kisi bucket menjadi beberapa subrentang
# yang dihitung sejajar pada sesi terpisah lalu barisnya digabung
# berurutan: tiap irisan menjalankan jalur yang sama persis
# (rollup/hibrida/kasar/mentah) atas subrentangnya, sehingga
# semantik per bucket — termasuk penggabungan baris posisi PON
# ganda di tingkat dalam — tidak berubah sama sekali. Simulasi
# produksi 4 irisan sejajar: traffic 1d 186 ms dinding, signal 2d
# 283 ms. Keputusan gerbang dan daftar tak tercakup tetap dihitung
# sekali secara global sebelum pengirisan, jadi vonis jalur dan
# daftar hibrida sama dengan bentuk tanpa irisan.
_SERIES_SLICES = 4
_SERIES_SLICE_MIN_BUCKETS = 16
_SERIES_SLICE_MIN_ONUS = 1_000


def _slice_windows(start: datetime, end: datetime,
                   bucket_min: int) -> list[tuple[datetime, datetime]] | None:
    """Subrentang [awal, akhir) yang mempartisi [start, end) pada
    tepi kisi bucket date_bin(bucket_min, ..., EPOCH), atau None
    bila bucket jendelanya terlalu sedikit untuk diiris.

    Irisan pertama mulai persis di start (tepi kiri parsial tetap
    dilayani semantik jalur asalnya); irisan berikutnya mulai di
    tepi kisi bucket sehingga tidak ada bucket yang membelah dua
    irisan. Lebar bucket timedelta yang sama dengan yang dikirim
    ke date_bin di tingkat dalam (bug 2026-12-02: interval harus
    timedelta, bukan string)."""
    width = timedelta(minutes=bucket_min)
    first = start - (start - EPOCH) % width
    total_buckets = -(-(end - first) // width)
    if total_buckets < _SERIES_SLICE_MIN_BUCKETS:
        return None
    per_slice = -(-total_buckets // _SERIES_SLICES)
    edges = [start]
    for k in range(1, _SERIES_SLICES):
        edge = first + per_slice * k * width
        if start < edge < end:
            edges.append(edge)
    edges.append(end)
    if len(edges) < 3:
        return None
    return list(zip(edges, edges[1:]))


def _series_slicing_ok(db: AsyncSession, onu_ids, pon) -> bool:
    """Pengirisan hanya untuk seri besar non-PON pada sesi
    Postgres nyata: seri PON cakupannya sebatas satu PON dan
    penyebutnya diturunkan dari sumber barisnya, sesi fake tes
    tidak punya sesi kedua, dan cakupan kecil sudah selektif
    indeks. Sesi dengan perubahan belum ter-commit tidak diiris:
    sesi irisan tidak bisa melihat tulisan sesi pemanggil yang
    belum commit, jadi jalur tunggal yang membacanya tetap
    menjawab (jalur permintaan dan penghangat seri baca-saja)."""
    if pon is not None or not _is_postgres(db):
        return False
    if _series_snapshot_ctx.get():
        return False
    if onu_ids is not None and not (
            isinstance(onu_ids, (list, tuple, set))
            and len(onu_ids) >= _SERIES_SLICE_MIN_ONUS):
        return False
    # Sesi nyata selalu membawa sync_session; fake tes yang
    # menyamar Postgres lewat dialect semu tidak punya, dan
    # mengirisnya akan membuka sesi SessionLocal sungguhan yang
    # tidak melihat statement fake itu (tes round37 menghitung
    # statement per panggilan seri).
    sync = getattr(db, "sync_session", None)
    if sync is None or sync.new or sync.dirty or sync.deleted:
        return False
    return True


async def _run_series_path(db: AsyncSession, kind: str,
                           start: datetime, end: datetime,
                           onu_ids, bucket_min: int, pon, path):
    """Jalankan satu jalur baris seri (rollup/hibrida/kasar/
    mentah): teriris sejajar per subrentang bucket bila layak,
    selain itu satu panggilan pada sesi pemanggil seperti
    sebelumnya. path(sesi, awal, akhir) mengembalikan baris
    terurut bucket untuk subrentang itu; gabungan irisan tetap
    terurut karena subrentangnya berurutan dan bucketnya tidak
    tumpang tindih. Kegagalan satu irisan menggagalkan seluruh
    hitungan, sama seperti kegagalan query tunggalnya."""
    windows = None
    if _series_slicing_ok(db, onu_ids, pon):
        windows = _slice_windows(start, end, bucket_min)
    if windows is None:
        return await path(db, start, end)
    from app.core.db import SessionLocal

    async def _one(window):
        async with SessionLocal() as slice_db:
            return await path(slice_db, window[0], window[1])

    # Akhiri transaksi baca pemanggil sebelum irisan berjalan
    # (putaran 271): cakupan sudah dimaterialisasi ke nilai
    # polos dan _series_slicing_ok menjamin sesi bersih, jadi
    # koneksi pemanggil tidak perlu tertahan idle di dalam
    # transaksi selama empat irisan memakai koneksinya sendiri
    # (enam seri armada besar bersamaan menghabiskan pool
    # utama 30 koneksi). expire_on_commit=False menjaga
    # atribut yang masih dibaca pemanggil.
    from app.core.db import release_db_if_clean

    await release_db_if_clean(db)
    # gather_cancel_on_error, bukan gather polos (putaran 495,
    # pola walk SNMP putaran 161): kegagalan satu irisan
    # membatalkan irisan saudara dan menunggu sesinya tertutup,
    # bukan meninggalkan agregasi yatim memegang koneksi pool
    # sesudah permintaan seri ini sudah gagal.
    parts = await gather_cancel_on_error(*(_one(w) for w in windows))
    return [row for part in parts for row in part]


async def _series_rows_with_source(db: AsyncSession, kind: str,
                                   start: datetime, end: datetime,
                                   onu_ids, bucket_min: int,
                                   pon: PonScope | None = None
                                   ) -> tuple[list, str]:
    """Baris seri + sumber yang melayaninya ("rollup" atau "raw").

    Penyebut armada seri PON wajib diturunkan dari sumber yang sama
    dengan barisnya: armada dari rollup parsial selagi baris
    dilayani mentah mengklaim cakupan penuh pada bucket ekor yang
    rollupnya belum terbangun (putaran 109). Jalur hibrida
    (putaran 117 E) melaporkan sumber "raw" untuk penyebut itu:
    segmen armada dari mentah utuh mencakup ONU tak tercakup yang
    barisnya ikut dilayani hibrida, sedangkan segmen rollup akan
    menghilangkannya dari penyebut."""
    # Rollup melayani bucket kelipatan granularitasnya saja: bucket
    # yang bukan kelipatan 30 menit tidak bisa disusun dari bucket
    # 30 menit tanpa sisa pecahan, jadi tetap agregasi mentah.
    gates_passed = False
    if bucket_min >= ROLLUP_BUCKET_MIN and bucket_min % ROLLUP_BUCKET_MIN == 0\
            and await _rollup_gates(db, kind, start, end, onu_ids):
        uncovered = await _uncovered_onu_ids(db, kind, start, end, onu_ids,
                                             pon=pon)
        # Gerbang lolos + daftar tak tercakup diketahui (bukan
        # None plafon hibrida): jalur rollup/hibrida/kasar di
        # bawah yang kosong membuktikan tidak ada sampel pada
        # [ceil(start), end) — ONU tercakup ber-sampel di sana
        # pasti punya baris rollup (anti-join cakupan), ONU tak
        # tercakup dilayani bagian mentah hibrida mulai
        # ceil(start) yang sama, dan ekor [hi, end) termasuk
        # jalur rollup. Fallback mentah di ujung karena itu
        # cukup membaca tepi parsial [start, ceil(start))
        # (putaran 324 E), bukan mengagregasi ulang rentang
        # penuh untuk membuktikan kekosongan yang sama.
        gates_passed = uncovered is not None and pon is None
        # Tingkat kasar lebih dulu untuk bucket kelipatannya (240/
        # 720, putaran 183 E): gerbang halus di atas sudah membuktikan
        # rantai halus lengkap dan tidak ada penanda kotor, dan
        # gerbang kasar membuktikan rantai kasar menjangkau rentang.
        # Hasil kosong kasar (cakupan baru sebelum refresh kasar
        # berikutnya) jatuh ke jalur halus di bawah, bukan grafik
        # kosong palsu. Sumber "rollup" untuk kasar murni: penyebut
        # PON diturunkan dari cap posisi rollup halus, yang ada
        # persis di mana baris kasar ada.
        if uncovered is not None\
                and bucket_min >= COARSE_BUCKET_MIN\
                and bucket_min % COARSE_BUCKET_MIN == 0\
                and await _coarse_gates(db, kind, start, end):
            rows = await _run_series_path(
                db, kind, start, end, onu_ids, bucket_min, pon,
                lambda sdb, s, e: _series_rows_coarse(
                    sdb, kind, s, e, onu_ids, bucket_min, uncovered,
                    pon=pon))
            if rows:
                return rows, "rollup" if uncovered == [] else "raw"
        if uncovered == []:
            rows = await _run_series_path(
                db, kind, start, end, onu_ids, bucket_min, pon,
                lambda sdb, s, e: _series_rows_rollup(
                    sdb, kind, s, e, onu_ids, bucket_min, pon=pon))
            if rows:
                return rows, "rollup"
            # Rollup global siap tetapi cakupan ini belum punya baris (ONU baru
            # sebelum refresh berikutnya): jawab dari mentah daripada grafik
            # kosong palsu. Biaya query kedua hanya pada kasus kosong ini.
        elif uncovered is not None:
            rows = await _run_series_path(
                db, kind, start, end, onu_ids, bucket_min, pon,
                lambda sdb, s, e: _series_rows_hybrid(
                    sdb, kind, s, e, onu_ids, bucket_min, uncovered,
                    pon=pon))
            if rows:
                return rows, "raw"
    if gates_passed:
        # Semua jalur rollup kosong sesudah gerbang lolos:
        # sampel hanya mungkin berada di tepi parsial bucket
        # pertama (lihat gates_passed di atas). Bucket pertama
        # mentah menampung tepi itu ke bucket yang sama
        # seperti agregasi penuh, dan sampel sesudahnya yang
        # terbukti tidak ada tidak ikut bucket itu pada
        # bentuk penuh, jadi hasilnya identik. Tepi kosong
        # (start selaras bucket) tidak membayar query sama
        # sekali.
        edge_end = _ceil_bucket(start)
        if edge_end <= start:
            return [], "raw"
        return await _run_series_path(
            db, kind, start, edge_end, onu_ids, bucket_min, pon,
            lambda sdb, s, e: _series_rows_raw(
                sdb, kind, s, e, onu_ids, bucket_min, pon=pon)), "raw"
    return await _run_series_path(
        db, kind, start, end, onu_ids, bucket_min, pon,
        lambda sdb, s, e: _series_rows_raw(
            sdb, kind, s, e, onu_ids, bucket_min, pon=pon)), "raw"


async def _series_rows(db: AsyncSession, kind: str, start: datetime, end: datetime,
                       onu_ids, bucket_min: int,
                       pon: PonScope | None = None) -> list:
    rows, _source = await _series_rows_with_source(
        db, kind, start, end, onu_ids, bucket_min, pon=pon)
    return rows


def _safe_bps(value) -> int | None:
    """Bps bulat dari agregat tersimpan, atau None bila tidak
    terbaca: jumlah rollup NaN/raksasa (baris warisan atau
    suntingan manual) membuat int(round(float(...))) melempar
    ValueError/OverflowError dan seluruh seri traffic menjawab
    500 (putaran 211). Nilai non-finite bukan pengukuran:
    titiknya celah jujur, pola FiniteFloat cabang signal.
    Seri traffic adalah rata-rata laju per ONU, jadi negatif
    dan nilai di atas batas fisik satu ONU juga bukan
    pengukuran (putaran 271): sampler tidak pernah menulis
    laju di atas MAX_PLAUSIBLE_BPS, dan rata-rata per-ONU
    tidak bisa melewatinya."""
    from app.services.onu_traffic_service import MAX_PLAUSIBLE_BPS

    number = safe_float(value)
    if number is None or number < 0 or number > MAX_PLAUSIBLE_BPS:
        return None
    return int(round(number))


def _points(kind: str, rows: list, fleet_total: int | None = None,
            fleet_by_bucket: dict | None = None):
    from app.schemas.graph_data import GraphSeriesPoint

    # Nilai artefak disaring SEBELUM lantai/cakupan per arah
    # dinilai (putaran 623): bentuk lama menilai _covered_buckets
    # atas rata-rata mentah lalu menyaring artefak di bawah
    # (_safe_bps/valid_rx_dbm), jadi arah artefak yang tidak
    # tampil ikut menentukan onu_measured arah lawan yang sah
    # (cakupan penuh dilaporkan sebesar cakupan artefak yang
    # lebih kecil) dan bucket kedua arah artefak menjadi titik
    # ber-onu_measured penuh tanpa nilai tampil. Sesudah
    # penyaringan ini artefak adalah None yang sama dengan
    # rata-rata NULL: arahnya celah per arah putaran 377, dan
    # bucket tanpa arah tampil gugur di bawah. Penyaringan di
    # bawah tetap ada sebagai penilaian ulang nilai yang sama
    # (idempoten untuk nilai yang sudah bersih).
    if kind == "traffic":
        clean = _safe_bps
    else:
        clean = valid_rx_dbm
    rows = [(row[0], clean(row[1]), clean(row[2]),
             *tuple(row)[3:]) for row in rows]
    covered = [row for row in _covered_buckets(
        rows, fleet_total, fleet_by_bucket)
        if row[1] is not None or row[2] is not None]
    points = []
    for row in covered:
        ts, a, b, measured = row[0], row[1], row[2], row[3]
        if fleet_total is not None:
            # Penyebut = armada aktif cakupan seri pada bucket itu
            # (armada saat ini bila peta per bucket tidak tersedia).
            # max() menjaga total tidak pernah di bawah terukur bila
            # histori ONU yang baru ter-soft-delete masih menyumbang
            # nilai pada rentang ini.
            fleet_at = fleet_total
            if fleet_by_bucket is not None:
                fleet_at = fleet_by_bucket.get(ts, fleet_total)
            total = max(fleet_at, int(measured))
        else:
            # Baris lama berbentuk 4-tuple (tes): total = terukur.
            total = row[4] if len(row) > 4 else measured
        counts = {"onu_measured": int(measured), "onu_total": int(total)}
        if kind == "traffic":
            # Dibulatkan, bukan dipotong int() (putaran 163):
            # pemotongan bias turun sistematis di bawah 1 bps dan
            # tidak konsisten dengan histori per-ONU berbucket
            # yang memakai int(round(...)) untuk rata-rata yang
            # sama.
            points.append(GraphSeriesPoint(
                sampled_at=ts,
                download_bps=_safe_bps(a),
                upload_bps=_safe_bps(b),
                **counts))
        else:
            # Domain Rx dinilai ulang sesudah agregasi, cermin
            # _safe_bps cabang traffic (putaran 310): jalur
            # mentah menyaring artefak >= 0 / di bawah -40
            # sebelum agregasi (_value_exprs), tetapi jumlah
            # rollup warisan bisa memuat artefak itu dan
            # rata-ratanya tampil sebagai titik +5 dBm mustahil.
            # valid_rx_dbm menjadikan artefak/non-finite celah
            # jujur; nilai sah dibulatkan seperti sebelumnya.
            points.append(GraphSeriesPoint(
                sampled_at=ts,
                rx_dbm=(round(float(valid), 2)
                        if (valid := valid_rx_dbm(a)) is not None
                        else None),
                olt_rx_dbm=(round(float(valid), 2)
                            if (valid := valid_rx_dbm(b)) is not None
                            else None),
                **counts))
    return points


async def _series_bracket(db: AsyncSession, kind: str, start, end,
                          onu_ids):
    """(generasi cache, epoch DB, kunci penanda kotor
    bertindih) sebagai kurung konsistensi hitungan seri
    (putaran 328 E328-4): delete_range menulis penanda dan
    menaikkan epoch DB sebelum batch pertamanya, recompute
    dan pembersihan penanda menaikkan epoch dalam transaksi
    commit-nya, jadi kurung bergeser di antara dua bacaan
    berarti hitungan di antaranya membaca campuran keadaan
    sebelum dan sesudah perubahan itu, termasuk perubahan
    proses worker yang tidak terlihat generasi in-process."""
    markers, epoch = await _dirty_markers_and_epoch(db)
    keys = []
    for key, marker in markers:
        if marker is None or (kind in marker["kinds"]
                and marker["start"] < end and marker["end"] > start
                and await _marker_blocks(db, marker, onu_ids)):
            keys.append(key)
    return (_cache_generation, epoch, frozenset(keys))


async def series(db: AsyncSession, user: User, kind: str, range_key: str,
                 olt_id: int | None = None, onu_serial: str | None = None):
    """Rata-rata per bucket: traffic = rata-rata bps ONU dalam cakupan,
    signal = rata-rata Rx. Bucket tanpa data tidak dikirim (garis putus)."""
    from app.schemas.graph_data import GraphSeries

    _require_kind(kind)
    _require_range(range_key)
    hours, bucket_min = RANGES[range_key]
    end = datetime.now(UTC)
    start = end - timedelta(hours=hours)
    # Cakupan dimaterialisasi sekali per request (putaran 48): probe
    # cakupan rollup, agregasi baris, penanda kotor, dan armada
    # memakai daftar id yang sama, bukan subquery yang dievaluasi
    # ulang di tiap tahap. None (Superadmin tanpa filter) tetap
    # None, dan _fleet_scope_key menghasilkan kunci cache yang sama
    # dari daftar ini seperti dari subquery sebelumnya.
    onu_ids = await _materialize_onu_ids(
        db, await _onu_ids(db, user, olt_id, onu_serial))
    # Gerbang manager cermin router (putaran 154), sesudah
    # cakupan 404 dinilai _onu_ids: stats/preview/delete sudah
    # bergerbang, seri sebelumnya hanya digerbang router.
    require_manager(user)
    # Permintaan armada nyata membuka gerbang penghangat
    # kombinasi ini (putaran 324 E); seri ter-scope tidak
    # dihangatkan dan tidak membuka gerbangnya.
    if onu_ids is None:
        _note_series_demand(kind, range_key)
    # Cache titik seri (putaran 156): kunci memakai bucket tepi
    # akhir yang sama dengan cache cakupan, jadi panggilan dalam
    # bucket 30 menit yang sama dan TTL 60 detik menyajikan titik
    # yang sama tanpa agregasi ulang; recompute rollup dan
    # penghapusan histori mengosongkan cache sebelum titik basi
    # sempat disajikan sesudah perubahan itu ter-commit.
    series_key = None
    if _is_postgres(db):
        series_key = (kind, range_key,
                      await _fleet_scope_key(db, onu_ids),
                      _floor_bucket(end))
        hit = _series_cache.get(series_key)
        # Epoch dan penanda hanya dibaca bila ada hit segar yang
        # dinilai (putaran 343 E): bentuk lama membaca epoch DB
        # pada tiap cache miss/kedaluwarsa juga, padahal hasilnya
        # dibuang dan kurung di bawah membacanya lagi. Keduanya
        # kini satu statement gabungan.
        if hit is not None and hit[1] == _cache_generation and time.monotonic() - hit[0] < _SERIES_CACHE_TTL_S:
            markers, hit_epoch = await _dirty_markers_and_epoch(db)
            if _series_cache_epoch.get(series_key, hit_epoch) != hit_epoch:
                markers = None
            # Penanda kotor yang bertindih berarti histori rentang
            # ini baru dihapus/diubah sesudah titik tersimpan
            # dihitung (delete_range menulis penanda sebelum batch
            # hapus dan menginvalidasi cache sesudahnya): hit tidak
            # boleh menyajikan titik lama selama jendela itu.
            dirty = markers is None
            for _k, marker in markers or []:
                if marker is None or (kind in marker["kinds"]
                        and marker["start"] < end and marker["end"] > start
                        and await _marker_blocks(db, marker, onu_ids)):
                    dirty = True
                    break
            # Generasi dinilai ulang sesudah sapuan penanda
            # (putaran 210 E): penghapusan yang commit di tengah
            # sapuan itu menaikkan generasi dan mengosongkan
            # cache, tetapi titik hit yang sudah terambil di
            # tangan tidak ikut kosong. Menyajikannya berarti
            # menampilkan sampel yang baru dihapus; generasi
            # bergeser berarti jatuh ke hitungan segar di bawah.
            if not dirty and hit[1] == _cache_generation\
                    and _series_cache_epoch.get(
                        series_key, hit_epoch) == await _graph_epoch(db):
                return GraphSeries(kind=kind, range=range_key,
                                   points=list(hit[2]))
    generation = _cache_generation
    generation_bracket = None
    if series_key is not None:
        generation_bracket = await _series_bracket(
            db, kind, start, end, onu_ids)
        generation = generation_bracket[0]
    # Penanda bertindih yang sudah hidup sebelum hitungan
    # (putaran 328 E328-4): batch delete/purge masih commit
    # progresif, jadi hitungan normal teriris bisa robek
    # walau kurung kedua ujungnya sama. Langsung satu
    # snapshot REPEATABLE READ tanpa irisan, bukan hitung
    # normal lalu hitung ulang.
    if generation_bracket is not None and generation_bracket[2]:
        points = await _compute_series_points_snapshot(
            db, kind, onu_ids, start, end, bucket_min)
        _store_series_points(series_key, points, generation,
                             generation_bracket[1])
        return GraphSeries(kind=kind, range=range_key, points=points)
    points = await _compute_series_points(
        db, kind, onu_ids, start, end, bucket_min)
    if series_key is not None:
        # Validasi kurung (putaran 325 B325-6, epoch DB
        # putaran 328 E328-4): hitungan segar membaca gerbang,
        # irisan sesi terpisah, dan armada pada snapshot yang
        # berbeda, jadi delete_range atau refresh rollup yang
        # commit di tengah hitungan bisa mencampur keadaan
        # pra dan pasca perubahan dalam satu respons. Kurung
        # (generasi, epoch DB, penanda bertindih) ditangkap
        # sebelum hitungan dan dibaca ulang sesudahnya;
        # bergeser atau penanda baru hidup berarti hitung
        # ulang satu snapshot REPEATABLE READ tanpa irisan.
        # Epoch yang disimpan adalah epoch kurung pemicu
        # snapshot (konservatif: epoch yang naik di antara
        # kurung dan query pertama snapshot membuat hit
        # berikutnya menghitung ulang, bukan menyajikan
        # titik berlabel epoch yang lebih baru dari isinya).
        bracket = await _series_bracket(db, kind, start, end, onu_ids)
        if bracket != generation_bracket or bracket[2]:
            generation = _cache_generation
            points = await _compute_series_points_snapshot(
                db, kind, onu_ids, start, end, bucket_min)
        _store_series_points(series_key, points, generation, bracket[1])
    return GraphSeries(kind=kind, range=range_key, points=points)


async def _compute_series_points(db: AsyncSession, kind: str, onu_ids,
                                 start: datetime, end: datetime,
                                 bucket_min: int) -> list:
    """Titik seri satu (jenis, jendela, cakupan) dari agregasi
    langsung: baris seri + penyebut armada + titik tampilan.

    Satu definisi untuk jalur permintaan (cache miss series())
    dan penghangat latar (_warm_series_once) supaya titik yang
    dihangatkan identik dengan titik yang dihitung permintaan
    untuk jendela yang sama."""
    rows = await _series_rows(db, kind, start, end, onu_ids, bucket_min)
    # Seri kosong tidak membayar pemindaian armada: penyebut hanya
    # dipakai _points untuk baris yang ada, dan baris kosong
    # menghasilkan titik kosong apa pun penyebutnya (pola yang sama
    # dengan _pon_fleet_by_bucket). Cakupan tanpa sampel dalam
    # rentang (mis. OLT mati melewati rentang) sebelumnya tetap
    # memindai + mengurutkan larik armada pada cache miss armada.
    if rows:
        by_bucket, fleet = await _fleet_by_bucket(
            db, onu_ids, rows, timedelta(minutes=bucket_min))
    else:
        by_bucket, fleet = {}, 0
    return _points(kind, rows, fleet, by_bucket)


_series_snapshot_ctx: contextvars.ContextVar[bool] = \
    contextvars.ContextVar("nexfiber_series_snapshot", default=False)


async def _compute_series_points_snapshot(db: AsyncSession, kind: str,
                                          onu_ids, start: datetime,
                                          end: datetime,
                                          bucket_min: int) -> list:
    """Hitung titik seri dalam satu snapshot REPEATABLE READ
    read-only tanpa pengirisan (putaran 328 E328-4).

    Dipakai hanya saat kurung seri tidak stabil (penanda
    hidup/bergeser): jalur normal tetap teriris sejajar.
    Pengirisan dimatikan dengan menandai sesi snapshot lewat
    atribut sesaat yang dibaca _series_slicing_ok, supaya
    semua irisan tidak membuka sesi READ COMMITTED sendiri
    yang merobek snapshot ini."""
    from app.core.db import begin_read_snapshot

    await begin_read_snapshot(db, None)
    # ContextVar, bukan atribut sesi: sesi fake tes (object())
    # tidak bisa diberi atribut, dan irisan berjalan sebagai
    # task anak yang mewarisi konteks ini.
    token = _series_snapshot_ctx.set(True)
    try:
        return await _compute_series_points(
            db, kind, onu_ids, start, end, bucket_min)
    finally:
        _series_snapshot_ctx.reset(token)


def _fleet_from_intervals(intervals: dict, rows: list,
                          width: timedelta) -> tuple[dict, int]:
    """(armada per bucket, armada bucket terakhir) dari segmen
    kehadiran per ONU {onu_id: [(awal, akhir_eksklusif)]}.

    ONU ikut armada bucket bila salah satu segmennya beririsan
    dengan jendela bucket [awal, akhir) yang sama seperti
    _fleet_by_bucket (akhir = min(awal + lebar, awal bucket
    berikutnya) supaya bucket pertama yang labelnya dijepit tidak
    menyusut). Segmen ganda satu ONU dalam bucket yang sama
    (pindah keluar-masuk di tengah bucket) terhitung sekali.

    Jendela bucket berurutan dan tidak tumpang tindih, jadi segmen
    selalu mencakup rentang indeks bucket yang berurutan: awal
    rentang adalah bucket pertama yang akhirnya sesudah awal
    segmen, akhir rentang bucket terakhir yang awalnya sebelum
    akhir segmen (bisect atas larik awal/akhir bucket). Rentang
    per ONU digabung dulu (segmen ganda dalam bucket yang sama
    tidak terhitung dua kali), lalu ditambahkan ke larik selisih.
    Kerja O(segmen log bucket + bucket), bukan O(bucket x ONU x
    segmen) bentuk lama: terukur lokal 42 ms menjadi di bawah
    2 ms pada 2056 ONU x 48 bucket (putaran 111 E)."""
    starts = sorted({r[0] for r in rows if r[0] is not None})
    if not starts:
        return {}, 0
    ends = [min(ts + width, starts[i + 1]) if i + 1 < len(starts)
            else ts + width
            for i, ts in enumerate(starts)]
    from bisect import bisect_left, bisect_right

    diff = [0] * (len(starts) + 1)
    for segments in intervals.values():
        ranges = []
        for first, last_excl in segments:
            lo = bisect_right(ends, first)
            hi = bisect_left(starts, last_excl) - 1
            if lo <= hi:
                ranges.append((lo, hi))
        if not ranges:
            continue
        ranges.sort()
        merged_lo, merged_hi = ranges[0]
        for lo, hi in ranges[1:]:
            if lo <= merged_hi + 1:
                merged_hi = max(merged_hi, hi)
            else:
                diff[merged_lo] += 1
                diff[merged_hi + 1] -= 1
                merged_lo, merged_hi = lo, hi
        diff[merged_lo] += 1
        diff[merged_hi + 1] -= 1
    by_bucket = {}
    running = 0
    for i, ts in enumerate(starts):
        running += diff[i]
        by_bucket[ts] = running
    return by_bucket, by_bucket[starts[-1]]


def _pon_flag(slot_col, port_col, onu_col, pon: PonScope, db: AsyncSession):
    """Ekspresi 1/0: baris histori berada di PON ini.

    Cap posisi persis PON ini = 1; cap NULL milik anggota warisan
    (legacy_ids) = 1; selain itu 0 (termasuk cap NULL non-anggota:
    segmen "bukan di sini")."""
    slot, port, legacy_ids = pon
    stamped = and_(slot_col == slot, port_col == port)
    if legacy_ids:
        stamped = or_(stamped, and_(
            slot_col.is_(None),
            _onu_id_in(db, onu_col, legacy_ids, "pon_flag_legacy_ids")))
    return case((stamped, 1), else_=0)


def _stamped_contributors_stmt(model, ts_col, start: datetime,
                               end: datetime, slot: int, port: int,
                               extra_where: list,
                               include_ts: bool = False):
    """Penyumbang bercap posisi PON ini sebagai loose index scan.

    Bentuk lama (DISTINCT onu_id atas rentang + predikat posisi +
    ANY cakupan OLT) memindai seluruh sampel OLT dalam rentang
    untuk menjawab "ONU mana yang pernah di PON ini": terukur
    produksi 2026-12-07 (PON tersibuk TGR, 122 penyumbang) 544,9 ms
    pada rentang 30 hari dan 203,8 ms pada 1 hari, 1,08 jt entri
    indeks dikunjungi untuk 122 hasil, pada tiap muat grafik PON.
    Yang ditanyakan sebenarnya hanya, per ONU bercap PON ini,
    apakah sampel terbarunya sebelum akhir rentang masih di dalam
    rentang: ada sampel pada [start, end) tepat bila sampel
    terakhir sebelum end tidak lebih tua dari start. CTE rekursif
    ini melompat dari satu ONU bercap ke ONU bercap berikutnya
    (probe ORDER BY onu_id, ts DESC LIMIT 1 atas indeks
    (slot, port, onu_id, ts DESC) parsial bercap), jadi kerja
    sebanding jumlah ONU yang pernah bercap PON ini (ratusan),
    bukan jumlah sampel rentang (jutaan). Hasilnya himpunan yang
    sama persis dengan DISTINCT lama untuk bagian bercap
    (dibuktikan EXCEPT 0 baris beda pada data produksi). Cakupan
    OLT diterapkan pemanggil di Python: pemindaian ini menjangkau
    slot/port yang sama di OLT lain, dan irisan cakupan
    membuangnya tanpa mengubah himpunan akhir."""
    probe_where = [model.slot == slot, model.port == port,
                   ts_col < end, *extra_where]
    first = (select(model.onu_id.label("onu_id"), ts_col.label("ts"))
             .where(*probe_where)
             .order_by(model.onu_id, ts_col.desc()).limit(1))
    scan = first.cte("pon_contrib_scan", recursive=True)
    probe = (select(model.onu_id.label("onu_id"), ts_col.label("ts"))
             .where(*probe_where, model.onu_id > scan.c.onu_id)
             .order_by(model.onu_id, ts_col.desc()).limit(1)
             .lateral("pon_contrib_probe"))
    step = (select(probe.c.onu_id, probe.c.ts)
            .select_from(scan.join(probe, true())))
    scan = scan.union_all(step)
    if include_ts:
        # Bentuk pasangan (putaran 504 E): cap sampel terakhir
        # ikut kembali supaya penyumbang rentang dan penyumbang
        # pernah diturunkan dari pindaian yang sama; saringan
        # ts >= start dinilai pemanggil atas cap itu.
        return select(scan.c.onu_id, scan.c.ts)
    return select(scan.c.onu_id).where(scan.c.ts >= start)


def _legacy_contributors_stmt(model, ts_col, start: datetime,
                              end: datetime, legacy_ids: list,
                              extra_where: list,
                              pair: bool = False):
    """Probe EXISTS warisan slot NULL per anggota PON saat ini.

    Bentuk pasangan (putaran 504 E) mengembalikan (id, di
    rentang) untuk anggota yang pernah berbaris warisan
    sebelum akhir rentang, dari probe yang sama: bentuk lama
    menilai EXISTS itu dua kali, sekali untuk rentang dan
    sekali untuk pernah sejak epoch."""
    def _exists(since):
        return exists(select(literal(1)).where(
            model.onu_id == Onu.id, model.slot.is_(None),
            ts_col >= since, ts_col < end, *extra_where))

    if pair:
        return (select(Onu.id, _exists(start).label("in_range"))
                .where(Onu.id.in_(legacy_ids), _exists(EPOCH)))
    return (select(Onu.id).where(
        Onu.id.in_(legacy_ids), _exists(start)))


async def _pon_contributors(db: AsyncSession, model, ts_col,
                            start: datetime, end: datetime,
                            pon: PonScope, scope_ids,
                            extra_where: list | None = None) -> list[int]:
    """Penyumbang seri PON: ONU cakupan yang punya baris teratribusi
    PON ini pada [start, end).

    Satu definisi untuk pon_traffic_series (mentah) dan
    _pon_segments (sumber rollup/mentah): bagian bercap posisi
    lewat loose index scan _stamped_contributors_stmt, bagian
    warisan (slot NULL milik anggota PON saat ini) lewat probe
    EXISTS per anggota atas indeks parsial slot NULL, sehingga
    tidak ada lagi pemindaian rentang armada per muat grafik PON
    (putaran 132 E). Semantik sama persis dengan bentuk lama
    DISTINCT + _pon_predicate + ANY cakupan: bercap persis PON
    ini, atau slot NULL milik legacy_ids, dan hanya ONU dalam
    scope_ids. Urutan hasil menaik (pemanggil lama menerima
    urutan DISTINCT yang tidak dijamin; urutan menaik membuat
    probe berikutnya deterministik)."""
    slot, port, legacy_ids = pon
    extra = list(extra_where or [])
    stamped_stmt = _stamped_contributors_stmt(
        model, ts_col, start, end, slot, port, extra)
    found = {int(i) for i in (await db.execute(stamped_stmt)).scalars().all()}
    if legacy_ids:
        legacy_stmt = _legacy_contributors_stmt(
            model, ts_col, start, end, legacy_ids, extra)
        found.update(
            int(i) for i in (await db.execute(legacy_stmt)).scalars().all())
    scope_set = {int(i) for i in scope_ids}
    return sorted(found & scope_set)


async def _pon_contributors_pair(db: AsyncSession, model, ts_col,
                                 start: datetime, end: datetime,
                                 pon: PonScope, scope_ids,
                                 extra_where: list | None = None
                                 ) -> tuple[list[int], list[int]]:
    """(penyumbang [start, end), penyumbang pernah sebelum end).

    Kedua himpunan dari satu pindaian per bagian (putaran
    504 E): loose scan bercap membaca sampel terakhir per
    ONU sebelum end, jadi keanggotaan rentang adalah cap
    itu >= start dan keanggotaan pernah adalah barisnya ada
    sama sekali; probe warisan mengembalikan penanda rentang
    bersama baris pernahnya. Bentuk lama menjalankan
    _pon_contributors dua kali (rentang lalu EPOCH) atas
    probe yang identik pada tiap muat grafik PON. Semantik
    dan irisan cakupan sama persis dengan dua panggilan itu,
    termasuk batas pernah ts >= EPOCH bagian warisan."""
    slot, port, legacy_ids = pon
    extra = list(extra_where or [])
    stamped_stmt = _stamped_contributors_stmt(
        model, ts_col, start, end, slot, port, extra,
        include_ts=True)
    in_range: set[int] = set()
    ever: set[int] = set()
    for onu_id, ts in await db.execute(stamped_stmt):
        if ts is not None and ts >= EPOCH:
            ever.add(int(onu_id))
        if ts is not None and ts >= start:
            in_range.add(int(onu_id))
    if legacy_ids:
        legacy_stmt = _legacy_contributors_stmt(
            model, ts_col, start, end, legacy_ids, extra,
            pair=True)
        for onu_id, was_in_range in await db.execute(legacy_stmt):
            ever.add(int(onu_id))
            if was_in_range:
                in_range.add(int(onu_id))
    scope_set = {int(i) for i in scope_ids}
    return sorted(in_range & scope_set), sorted(ever & scope_set)


def _segments_from_boundaries(initial: dict, boundaries: dict,
                              end: datetime) -> dict:
    """Segmen per ONU dari keadaan awal + baris batas penanda posisi.

    initial: {onu_id: (ts, flag)} baris terakhir sebelum rentang.
    boundaries: {onu_id: [(ts, flag)]} baris dalam rentang yang
    penandanya berubah dari baris sebelumnya (baris pertama ikut).
    Segmen terbuka ditutup pada akhir rentang: tanpa bukti pindah,
    ONU tetap armada (down bukan pindah)."""
    segments: dict[int, list] = {}
    for onu_id in set(initial) | set(boundaries):
        state = initial[onu_id][1] if onu_id in initial else None
        open_since = initial[onu_id][0] if state == 1 else None
        segs = []
        for ts, fl in boundaries.get(onu_id, []):
            if fl == state:
                continue
            if fl == 1:
                open_since = ts
            elif open_since is not None:
                segs.append((open_since, ts))
                open_since = None
            state = fl
        if open_since is not None:
            segs.append((open_since, end))
        if segs:
            segments[onu_id] = segs
    return segments


async def _pon_segments(db: AsyncSession, source: str, pon: PonScope,
                        olt_onu_ids: list, start: datetime,
                        end: datetime,
                        contributors: list | None = None,
                        ever: list | None = None) -> dict:
    """Segmen kehadiran per ONU di PON ini: {onu_id: [(awal, akhir)]}.

    Segmen adalah run posisi berurutan di PON ini, bukan min/max
    sampel: segmen berakhir pada sampel pertama di posisi lain
    atau deleted_at, dan terbuka sampai akhir rentang bila tidak
    ada bukti lawan, sehingga ONU yang down (berhenti bersampel
    tanpa pindah) tetap di armada dan gangguan sebagian tidak
    tampil sebagai cakupan penuh. ONU A ke B ke A menghasilkan dua
    segmen. Sumber baris mengikuti sumber seri (rollup atau
    mentah) supaya penyebut tidak dibaca dari rollup parsial
    selagi baris dilayani mentah (putaran 109).

    Batas run dihitung di SQL dengan lag() atas penanda posisi;
    hanya baris batas yang kembali ke Python. Keadaan awal
    rentang diambil dari baris terakhir sebelum start per ONU.

    Pemindaian batas hanya menyentuh ONU kandidat (putaran 111
    E): penyumbang seri ini (sampel berpenanda PON ini dalam
    rentang) ditambah ONU yang keadaan awalnya di PON ini. ONU
    di luar kandidat tidak pernah berpenanda 1 dalam rentang dan
    keadaan awalnya bukan 1, jadi segmennya pasti kosong; bentuk
    lama tetap memindai seluruh histori rentang armada OLT
    (ribuan ONU) dengan window lag hanya untuk membuangnya.
    Kandidat per PON terikat kapasitas PON + pemindah, jauh di
    bawah armada OLT. Probe keadaan awalnya sendiri juga hanya
    menyentuh kandidat pernah (ONU berbaris teratribusi PON ini
    sebelum akhir rentang, putaran 147 E): keadaan awal
    berpenanda 1 hanya mungkin untuk ONU semacam itu, jadi
    probe lateral per kandidat pernah memberi keadaan awal yang
    sama persis tanpa memindai histori seluruh armada OLT.
    contributors dari pemanggil adalah
    penyumbang mentah seri PON: himpunan yang sama persis untuk
    sumber mentah, jadi dipakai ulang di sana. Untuk sumber
    rollup penyumbang diturunkan dari rollup itu sendiri, bukan
    dari mentah: bucket rollup yang mengangkangi akhir rentang
    bisa memuat sampel sesudah akhir rentang yang tidak masuk
    penyumbang mentah, dan kandidat dari mentah akan kehilangan
    ONU itu dari penyebut bucket terakhir."""
    if source == "rollup":
        model = OnuGraphRollup
        ts_col = model.hour_start
        kind_filter = [model.kind == "traffic"]
    else:
        model = OnuTrafficHistory
        ts_col = model.sampled_at
        kind_filter = []
    flag = _pon_flag(model.slot, model.port, model.onu_id, pon, db)
    # Pasangan rentang/pernah satu pindaian (putaran 504 E):
    # sumber rollup selalu menghitung pasangannya dari rollup
    # (pasokan mentah pemanggil tidak berlaku di sana), sumber
    # mentah tanpa pasokan lengkap menghitung pasangannya di
    # sini, dan pasokan mentah lengkap dari pon_traffic_series
    # dipakai apa adanya. Pemanggil lama yang hanya memasok
    # contributors mentah tetap membayar pindaian pernah
    # tunggal di bawah seperti sebelumnya.
    if source == "rollup" or contributors is None:
        contributors, ever = await _pon_contributors_pair(
            db, model, ts_col, start, end, pon, olt_onu_ids,
            extra_where=kind_filter)
    # Keadaan awal hanya bisa berpenanda 1 untuk ONU yang pernah
    # berbaris teratribusi PON ini sebelum akhir rentang: baris
    # terakhir sebelum start berpenanda 1 berarti baris itu sendiri
    # teratribusi PON ini (bercap persis PON ini, atau cap NULL
    # anggota warisan), jadi ONU-nya termasuk penyumbang "pernah"
    # (rentang sejak epoch) di bawah, dan penyumbang rentang ini
    # juga termasuk di dalamnya. Probe keadaan awal karena itu
    # hanya menyentuh kandidat pernah (ratusan, terikat kapasitas
    # PON + pemindah), bukan seluruh armada OLT: bentuk DISTINCT
    # ON lama atas cakupan OLT memindai semua entri indeks histori
    # sebelum start milik ribuan ONU hanya untuk membuang hampir
    # semuanya (Postgres 15 server tidak punya skip scan, jadi
    # DISTINCT ON tidak berhenti pada baris pertama per ONU).
    # Probe lateral per kandidat berhenti pada baris pertamanya
    # lewat indeks (onu_id, ts), pola yang sama dengan _edge_probe
    # stats dan loose scan penyumbang di atas (putaran 147 E).
    if ever is None:
        ever = await _pon_contributors(
            db, model, ts_col, EPOCH, end, pon, olt_onu_ids,
            extra_where=kind_filter)
    # Keadaan awal: baris terakhir sebelum start per kandidat.
    initial: dict[int, tuple] = {}
    if ever:
        # Penentu seri flag wajib ada (putaran 115): bucket perpindahan
        # rollup punya dua baris (onu, ts) yang sama, satu berpenanda
        # PON ini dan satu bukan. Tanpa penentu seri urutan fisik
        # plan menentukan keadaan awal dan batas, sehingga bucket
        # perpindahan bisa terhitung atau tidak antar pemanggilan.
        # Keadaan awal memilih penanda 1 (ONU hadir di PON ini pada
        # bucket terakhir sebelum rentang); batas mengurutkan 0
        # sebelum 1 supaya bucket perpindahan selalu terhitung.
        cand = select(func.unnest(array(ever)).label("onu_id")).subquery()
        probe = (
            select(model.onu_id.label("onu_id"), ts_col.label("ts"),
                   flag.label("flag"))
            .where(*kind_filter, model.onu_id == cand.c.onu_id,
                   ts_col < start)
            .order_by(ts_col.desc(), flag.desc()).limit(1)
            .lateral("pon_initial_probe"))
        initial_stmt = select(probe.c.onu_id, probe.c.ts, probe.c.flag)\
            .select_from(cand.join(probe, true()))
        for onu_id, ts, fl in await db.execute(initial_stmt):
            initial[int(onu_id)] = (ts, int(fl))
    candidates = sorted(
        {int(i) for i in contributors}
        | {onu_id for onu_id, (_ts, fl) in initial.items() if fl == 1})
    if not candidates:
        return {}
    initial = {onu_id: initial[onu_id] for onu_id in candidates
               if onu_id in initial}
    boundary_scope = _onu_id_in(db, model.onu_id, candidates,
                                "pon_boundary_ids")
    # Baris batas dalam rentang: penanda berubah dari baris
    # sebelumnya (lag dalam rentang; baris pertama ber-prev NULL).
    flagged = (
        select(model.onu_id.label("onu_id"), ts_col.label("ts"),
               flag.label("flag"))
        .where(*kind_filter, ts_col >= start, ts_col < end,
               boundary_scope)
        .subquery())
    lagged = (
        select(flagged.c.onu_id, flagged.c.ts, flagged.c.flag,
               func.lag(flagged.c.flag).over(
                   partition_by=flagged.c.onu_id,
                   order_by=(flagged.c.ts, flagged.c.flag)).label("prev"))
        .subquery())
    boundary_stmt = (
        select(lagged.c.onu_id, lagged.c.ts, lagged.c.flag)
        .where(or_(lagged.c.prev.is_(None), lagged.c.prev != lagged.c.flag))
        .order_by(lagged.c.onu_id, lagged.c.ts, lagged.c.flag))
    boundaries: dict[int, list] = {}
    for onu_id, ts, fl in await db.execute(boundary_stmt):
        boundaries.setdefault(int(onu_id), []).append((ts, int(fl)))
    segments = _segments_from_boundaries(initial, boundaries, end)
    if segments:
        # deleted_at mengakhiri segmen: ONU ter-soft-delete tidak
        # lagi armada PON sesudah penghapusannya, sama seperti
        # armada seri agregat.
        deleted = dict((await db.execute(
            select(Onu.id, Onu.deleted_at).where(
                Onu.id.in_(list(segments)),
                Onu.deleted_at.is_not(None)))).all())
        for onu_id, deleted_at in deleted.items():
            capped = [(first, min(last, deleted_at))
                      for first, last in segments[onu_id]
                      if first < deleted_at]
            if capped:
                segments[onu_id] = capped
            else:
                del segments[onu_id]
    return segments


async def _pon_fleet_by_bucket(db: AsyncSession, pon: PonScope,
                               olt_onu_ids: list, rows: list,
                               width: timedelta,
                               source: str = "raw",
                               start: datetime | None = None,
                               end: datetime | None = None,
                               contributors: list | None = None,
                               ever: list | None = None
                               ) -> tuple[dict, int]:
    """Armada per bucket seri PON dari segmen kehadiran posisi.

    Penyebut seri PON adalah ONU yang benar-benar berada di PON
    itu pada bucket tersebut, bukan anggota saat ini dan bukan
    armada OLT. Segmen diturunkan dari run cap posisi pada sumber
    yang sama dengan baris serinya (lihat _pon_segments): ONU
    down tetap terhitung sampai ada bukti pindah/hapus, jadi
    lantai cakupan tidak meloloskan bucket penyintas sebagai
    cakupan penuh saat gangguan sebagian."""
    if not rows or not olt_onu_ids or start is None or end is None:
        return {}, 0
    segments = await _pon_segments(db, source, pon, olt_onu_ids, start, end,
                                   contributors=contributors, ever=ever)
    return _fleet_from_intervals(segments, rows, width)


async def pon_traffic_series(db: AsyncSession, user: User, olt_id: int, slot: int,
                             port: int, range_key: str):
    """Traffic satu port PON: rata-rata laju ONU-ONU di port itu per bucket
    waktu, dari histori yang sama dengan Graph Data. Cakupan OLT diperiksa
    lewat _onu_ids (di luar cakupan = 404).

    Atribusi mengikuti cap posisi saat sampel diambil (P6): sampel
    ONU yang kini berada di PON lain tetapi diambil saat ONU itu di
    PON ini tetap menyumbang seri PON ini, dan sebaliknya. Sampel
    lama tanpa cap posisi (sebelum putaran 90) diatribusikan ke
    keanggotaan PON saat ini."""
    from app.schemas.graph_data import GraphSeries

    # Rentang asing ditolak 422 seperti series(): bentuk lama
    # jatuh diam-diam ke 1d lewat RANGES.get tetapi tetap
    # mengembalikan GraphSeries(range=range_key) seolah rentang
    # itu yang dilayani (putaran 87, cacat kejujuran).
    _require_range(range_key)
    hours, bucket_min = RANGES[range_key]
    end = datetime.now(UTC)
    start = end - timedelta(hours=hours)
    # Satu snapshot REPEATABLE READ untuk seluruh bacaan PON
    # (putaran 328 E328-3): cakupan, penyumbang, baris seri,
    # dan segmen armada sebelumnya membaca snapshot READ
    # COMMITTED berbeda, jadi delete/refresh yang commit di
    # antaranya mencampur keadaan. Seri PON tidak diiris,
    # jadi snapshot ini tidak menahan koneksi pemanggil
    # melewati satu transaksi baca singkat.
    from app.core.db import begin_read_snapshot

    user = await begin_read_snapshot(db, user)
    # Cakupan OLT dimaterialisasi sekali: daftar inilah batas ONU
    # yang historinya boleh menyumbang seri PON ini (termasuk ONU
    # ter-soft-delete, historinya tetap bagian dari masa PON itu).
    olt_onu_ids = await _materialize_onu_ids(
        db, await _onu_ids(db, user, olt_id))  # 404 bila di luar cakupan
    # Gerbang manager + id kanonis seperti series (putaran 154):
    # query PonPort di bawah tidak memakai olt_id/slot/port mentah.
    require_manager(user)
    olt_id = payload_id(olt_id, "olt_id")
    slot = payload_int(slot, "slot", 0, 2147483647)
    port = payload_int(port, "port", 0, 2147483647)
    # Hanya id PON yang dibutuhkan: entitas penuh ikut menarik
    # kolom label/deskripsi port pada tiap panggilan seri PON.
    pon_id = (await db.execute(
        select(PonPort.id).where(PonPort.olt_id == olt_id, PonPort.slot == slot,
                                 PonPort.port == port))).scalar_one_or_none()
    if pon_id is None:
        raise NotFoundError(f"Port PON {slot}/{port} not found")
    # Predikat olt_id (putaran 325 B325-4): hasil identik (FK
    # komposit pon_port_id+olt_id menjamin PON ini milik OLT
    # itu dan olt_id sudah terverifikasi di atas), tetapi
    # tanpanya tidak ada indeks yang bisa melayani query ini
    # (kedua indeks berawalan pon_port_id bersifat parsial
    # deleted_at IS NULL) sehingga tiap muat grafik PON
    # memindai heap onus penuh. Anggota ter-soft-delete tetap
    # ikut: tidak ada saringan deleted_at yang ditambahkan.
    legacy_ids = await _materialize_onu_ids(
        db, select(Onu.id).where(Onu.olt_id == olt_id,
                                 Onu.pon_port_id == pon_id))
    pon: PonScope = (slot, port, legacy_ids or [])
    if not olt_onu_ids:
        return GraphSeries(kind="traffic", range=range_key, points=[])
    # Penyumbang = ONU OLT ini yang punya sampel teratribusi PON
    # ini pada rentang: himpunan inilah cakupan kesiapan rollup dan
    # agregasi, bukan anggota PON saat ini.
    model = OnuTrafficHistory
    # Pasangan rentang/pernah sekali pindai (putaran 504 E):
    # segmen armada mentah di bawah memakai himpunan pernah
    # yang sama, bukan memindai penyumbang kedua kalinya.
    contributors, ever = await _pon_contributors_pair(
        db, model, model.sampled_at, start, end, pon, olt_onu_ids)
    if not contributors:
        return GraphSeries(kind="traffic", range=range_key, points=[])
    # Jalur yang sama dengan series() (rollup bila siap, selain itu
    # mentah dua tingkat), dengan predikat posisi PON di kedua jalur.
    # Armada diturunkan dari sumber yang sama dengan barisnya.
    rows, source = await _series_rows_with_source(
        db, "traffic", start, end, contributors, bucket_min, pon=pon)
    by_bucket, fleet = await _pon_fleet_by_bucket(
        db, pon, olt_onu_ids, rows, timedelta(minutes=bucket_min),
        source=source, start=start, end=end, contributors=contributors,
        ever=ever)
    return GraphSeries(kind="traffic", range=range_key,
                       points=_points("traffic", rows, fleet, by_bucket))
