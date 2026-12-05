"""Settings -> Graph Data: statistik, retensi otomatis, dan hapus manual rentang tanggal
untuk dua tabel time-series ONU (`onu_traffic_history`, `onu_signal_history`).

Kenapa di sini dan bukan di sampler: retensi dulu dikerjakan sampler trafik sendiri
(RETENTION_DAYS hardcode), jadi (a) tabel sinyal tidak pernah dibersihkan dan (b) tidak
ada pembersihan sama sekali kalau sampler mati. Sekarang satu job harian membersihkan
keduanya sesuai nilai di tabel `settings` (key `graph_retention`) — tanpa migrasi.

Penghapusan selalu BERBATCH (`DELETE ... WHERE id IN (SELECT ... LIMIT n)`): satu DELETE
puluhan juta baris menahan lock tabel dan membuat sampler ikut gagal.
"""

import logging
import time
import uuid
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
)
from sqlalchemy.dialects.postgresql import ARRAY, insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import NotFoundError, ValidationAppError
from app.core.rbac import scope_olt_ids
from app.core.serial import normalize_serial
from app.core.signal import RX_MIN_DBM
from app.models.olt import Olt, PonPort
from app.models.onu import Onu, OnuGraphRollup, OnuSignalHistory, OnuTrafficHistory
from app.models.setting import Setting
from app.models.user import User
from app.repositories import activity_log_repo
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
    dari MODELS[kind] (pemanggil non-router)."""
    if kind not in MODELS:
        raise ValidationAppError(f"Jenis data graph tidak dikenal: '{kind}'")


def _require_kinds(kinds) -> None:
    """Daftar jenis hapus wajib tidak kosong dan semua anggotanya
    dikenal: daftar kosong sebelumnya menjawab nol diam-diam, dan
    jenis asing meledak KeyError sesudah penanda kotor ter-commit."""
    if not isinstance(kinds, (list, tuple)) or not kinds:
        raise ValidationAppError("Jenis data graph wajib diisi")
    for kind in kinds:
        _require_kind(kind)


def _require_range(range_key: str) -> None:
    """Rentang di luar Literal router dijawab 422, bukan jatuh diam-diam
    ke 1d lewat RANGES.get (pemanggil non-router)."""
    if range_key not in RANGES:
        raise ValidationAppError(f"Rentang data graph tidak dikenal: '{range_key}'")


async def get_retention(db: AsyncSession) -> GraphRetention:
    row = await db.get(Setting, SETTING_KEY)
    stored = row.value if row else {}
    return GraphRetention(**{
        kind: _valid_days(stored.get(kind, default), kind)
        for kind, default in DEFAULT_RETENTION.items()
    })


def _valid_days(value: object, kind: str) -> int:
    """Nilai di luar daftar ditolak. Baris `settings` yang rusak (diedit manual) jatuh
    kembali ke default alih-alih membuat halaman gagal dimuat."""
    if isinstance(value, int) and value in ALLOWED_DAYS:
        return value
    return DEFAULT_RETENTION[kind]


async def set_retention(db: AsyncSession, body: GraphRetention, user: User) -> GraphRetention:
    for kind in DEFAULT_RETENTION:
        days = getattr(body, kind)
        if days not in ALLOWED_DAYS:
            raise ValidationAppError(
                f"Retensi {kind} harus salah satu dari {list(ALLOWED_DAYS)} hari"
            )
    value = {kind: getattr(body, kind) for kind in DEFAULT_RETENTION}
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
# (2,1 jt baris produksi) adalah seq scan paralel ~420 ms dan sinyal
# ~160 ms per muat halaman Graph Data (terukur 2026-12-04); bentuk
# index-only jauh lebih lambat (9,7 dtk) karena visibility map tidak
# all-visible sesudah purge berkala. Sampler menulis tiap 5 menit,
# jadi hitungan yang berumur <= 60 detik tetap jujur untuk halaman
# pengelolaan retensi ini, dan delete_range mengosongkan cache supaya
# angka sesudah hapus langsung segar. Kunci = (kind, tuple id OLT
# ter-scope yang dimaterialisasi) sehingga perubahan akses OLT tidak
# pernah menyajikan hitungan cakupan lain. Hanya sesi Postgres nyata
# yang memakai cache; sesi fake tes selalu menghitung langsung.
_STATS_COUNT_TTL_S = 60.0
_stats_count_cache: dict[tuple, tuple[float, int]] = {}


def _invalidate_stats_counts() -> None:
    _stats_count_cache.clear()


async def _stats_count(db: AsyncSession, kind: str, model, scope_ids) -> int:
    key = (kind, scope_ids)
    if _is_postgres(db):
        hit = _stats_count_cache.get(key)
        if hit is not None and time.monotonic() - hit[0] < _STATS_COUNT_TTL_S:
            return hit[1]
    # count() bukan count(id): id adalah PK non-null sehingga hasilnya
    # sama, tetapi count(id) memaksa Postgres mengambil nilai id dari
    # heap per baris (indeks (sampled_at, onu_id) tidak memuat id),
    # sedangkan count() bisa dijawab index-only dari indeks yang sama.
    stmt = select(func.count()).select_from(model)
    if scope_ids is not None:
        stmt = stmt.where(model.onu_id.in_(
            select(Onu.id).where(Onu.olt_id.in_(scope_ids))))
    rows = int(await db.scalar(stmt) or 0)
    if _is_postgres(db):
        # Kunci per cakupan (tuple id OLT) berganti setiap akses OLT
        # berubah: entri cakupan lama tidak pernah dibaca lagi dan
        # tidak boleh menumpuk selama proses hidup. Sapu entri
        # kedaluwarsa saat melewati ambang, pola cache armada dan
        # cakupan rollup.
        if len(_stats_count_cache) > 256:
            now_mono = time.monotonic()
            expired = [k for k, (ts, _v) in _stats_count_cache.items()
                       if now_mono - ts >= _STATS_COUNT_TTL_S]
            for k in expired:
                del _stats_count_cache[k]
        _stats_count_cache[key] = (time.monotonic(), rows)
    return rows


def _edge_probe(model, *, newest: bool):
    """Satu ujung histori satu ONU sebagai probe indeks tunggal:
    ORDER BY sampled_at LIMIT 1 lewat indeks (onu_id, sampled_at)
    selalu berhenti pada entri pertama, berapa pun sampel ONU itu."""
    order = model.sampled_at.desc() if newest else model.sampled_at.asc()
    return (select(model.sampled_at)
            .where(model.onu_id == Onu.id)
            .order_by(order).limit(1)
            .correlate(Onu).scalar_subquery())


async def _stats_edges_all(db: AsyncSession, scope_ids) -> dict[str, tuple]:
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
    bisa membaca seluruh entri indeks histori tiap ONU (trafik
    produksi jutaan entri) dan membayar dua sweep armada (satu per
    jenis). Kini satu sweep atas onus ter-scope membawa empat probe
    LIMIT 1 (tertua/terbaru x trafik/sinyal) sebagai subquery skalar
    berkorelasi: kerja per ONU tetap empat probe indeks berapa pun
    panjang historinya, dan armada hanya disapu sekali. Semantik
    sama persis dengan min/max lama, termasuk None saat cakupan
    kosong dan histori ONU terhapus yang tetap ikut terhitung.
    Ujung tidak di-cache: kontrak kesegarannya (ujung terbaru
    bergerak saat hitungan tertahan cache) dikunci tes stats."""
    if scope_ids is None:
        # Empat ujung dalam satu pernyataan sebagai subquery skalar:
        # tiap subquery tetap probe ujung indeks (sampled_at, onu_id)
        # LIMIT 1, bukan agregat min/max yang memindai tabel.
        # Hasilnya identik, termasuk None saat tabel kosong.
        probes = []
        for model in MODELS.values():
            probes.append(select(model.sampled_at)
                          .order_by(model.sampled_at.asc()).limit(1)
                          .scalar_subquery())
            probes.append(select(model.sampled_at)
                          .order_by(model.sampled_at.desc()).limit(1)
                          .scalar_subquery())
        row = (await db.execute(select(*probes))).one()
        return {kind: (row[i * 2], row[i * 2 + 1])
                for i, kind in enumerate(MODELS)}
    aggregates = []
    for model in MODELS.values():
        aggregates.append(func.min(_edge_probe(model, newest=False)))
        aggregates.append(func.max(_edge_probe(model, newest=True)))
    row = (await db.execute(
        select(*aggregates).select_from(Onu)
        .where(Onu.olt_id.in_(scope_ids)))).one()
    return {kind: (row[i * 2], row[i * 2 + 1])
            for i, kind in enumerate(MODELS)}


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
    scope = scope_olt_ids(user)
    # Scope dimaterialisasi sekali: jadi kunci cache hitungan yang
    # persis dan menggantikan subquery IN yang sama di tiga query.
    scope_ids = None if scope is None else tuple(
        sorted(int(i) for i in (await db.execute(scope)).scalars()))
    # Ukuran tabel global hanya untuk Superadmin: untuk scope terbatas
    # angka itu membocorkan volume tenant lain dan berpasangan
    # menyesatkan dengan hitungan baris ter-scope di sampingnya.
    # Kedua ukuran dibaca dalam satu pernyataan (putaran 57):
    # bentuk lama membayar satu round trip per jenis histori.
    sizes: dict[str, int | None] = {}
    if scope is None:
        size_stmt = text(
            "SELECT pg_total_relation_size(CAST(:t0 AS regclass)), "
            "pg_total_relation_size(CAST(:t1 AS regclass))"
        ).bindparams(t0=MODELS["traffic"].__tablename__,
                     t1=MODELS["signal"].__tablename__)
        traffic_size, signal_size = (await db.execute(size_stmt)).one()
        sizes = {"traffic": traffic_size, "signal": signal_size}
    # Ujung kedua jenis dalam satu pernyataan (sweep probe gabungan):
    # bentuk lama membayar satu sweep armada per jenis pada tiap muat
    # halaman Graph Data ter-scope.
    edges = {} if scope_ids == () else await _stats_edges_all(db, scope_ids)
    out: list[GraphStat] = []
    for kind, model in MODELS.items():
        if scope_ids == ():
            rows, oldest, newest = 0, None, None
        else:
            rows = await _stats_count(db, kind, model, scope_ids)
            oldest, newest = edges[kind]
        size = sizes.get(kind)
        out.append(GraphStat(kind=kind, rows=rows or 0, oldest_at=oldest, newest_at=newest,
                             size_bytes=int(size) if size is not None else None))
    return out


MAX_DELETE_DAYS = 366


def _window(date_from: date, date_to: date) -> tuple[datetime, datetime]:
    """Rentang tanggal WIB inklusif -> batas waktu [awal hari, awal hari berikutnya)."""
    if date_from > date_to:
        raise ValidationAppError("Tanggal awal tidak boleh setelah tanggal akhir")
    if (date_to - date_from).days + 1 > MAX_DELETE_DAYS:
        # Satu panggilan hapus dibatasi setahun: recompute rollup dan
        # batch hapus rentang tak terbatas bisa menahan worker dan
        # transaksi sangat lama. Penghapusan lebih panjang diulang
        # per tahun oleh operator.
        raise ValidationAppError(
            f"Rentang hapus maksimal {MAX_DELETE_DAYS} hari per panggilan; "
            "ulangi per tahun untuk rentang yang lebih panjang")
    today = datetime.now(WIB).date()
    if date_to > today:
        raise ValidationAppError("Tanggal akhir tidak boleh di masa depan")
    start = datetime.combine(date_from, datetime.min.time(), tzinfo=WIB)
    end = datetime.combine(date_to + timedelta(days=1), datetime.min.time(), tzinfo=WIB)
    return start, end


async def _onu_ids(db: AsyncSession, user: User, olt_id: int | None,
                   onu_serial: str | None = None, *, include_deleted: bool = False):
    if onu_serial is not None:
        # Serial terisi tetapi kosong sesudah strip bukan "semua scope":
        # klien yang bermaksud per ONU tidak boleh melebar diam-diam
        # menjadi hapus/seri seluruh scope. Tanpa serial sama sekali
        # (None) tetap berarti semua scope secara eksplisit.
        onu_serial = onu_serial.strip()
        if not onu_serial:
            raise ValidationAppError(
                "Nomor seri tidak boleh kosong; kosongkan field-nya "
                "untuk cakupan semua ONU")
    if onu_serial:
        scope = scope_olt_ids(user)
        # Serial bisa dipakai ulang sesudah soft-delete: baris aktif
        # adalah pemilik serial sekarang. Tanpa filter deleted_at,
        # serial terpakai ulang menghasilkan dua baris dan galat palsu
        # "terdaftar di lebih dari satu OLT". Jalur hapus histori boleh
        # menjangkau baris terhapus (include_deleted) supaya histori
        # ONU yang sudah dihapus tetap bisa dibersihkan manual.
        canonical = normalize_serial(onu_serial)

        def _serial_stmt(deleted: bool, tolerant: bool):
            # Jalur eksak memakai indeks serial; fallback tahan huruf
            # hanya untuk baris lama berhuruf campuran.
            cond = (func.upper(Onu.serial_number) == canonical if tolerant
                    else Onu.serial_number == canonical)
            stmt = select(Onu.id).where(
                cond,
                Onu.deleted_at.is_not(None) if deleted
                else Onu.deleted_at.is_(None))
            if scope is not None:
                stmt = stmt.where(Onu.olt_id.in_(scope))
            if olt_id is not None:
                # Serial hanya unik per OLT: filter OLT yang dikirim pemanggil
                # harus ikut menentukan, bukan diabaikan jalur serial ini.
                stmt = stmt.where(Onu.olt_id == olt_id)
            return stmt

        found = list((await db.execute(
            _serial_stmt(False, False).limit(2))).scalars().all())
        if not found:
            found = list((await db.execute(
                _serial_stmt(False, True).limit(2))).scalars().all())
        if not found and include_deleted:
            found = list((await db.execute(
                _serial_stmt(True, False).limit(2))).scalars().all())
            if not found:
                found = list((await db.execute(
                    _serial_stmt(True, True).limit(2))).scalars().all())
        if not found:
            raise NotFoundError(f"ONU {onu_serial} tidak ditemukan")
        if len(found) > 1:
            # Serial yang sama terdaftar di dua OLT dalam scope: memilih
            # salah satu diam-diam menampilkan grafik ONU yang salah, dan
            # scalar_one_or_none lama meledak 500. Tolak jujur.
            raise ValidationAppError(
                f"Serial {onu_serial} terdaftar di lebih dari satu OLT; "
                "tentukan olt_id")
        return select(Onu.id).where(Onu.id == found[0])
    """Subquery ONU yang boleh disentuh. `None` = semua ONU (Superadmin tanpa filter OLT).

    OLT di luar cakupan dijawab 404, pola sama dengan endpoint ONU/OLT lain (PRD 3.7).
    """
    scope = scope_olt_ids(user)
    if olt_id is not None:
        # Superadmin (scope None) boleh menyentuh histori OLT yang sudah dihapus:
        # dulu filter deleted_at membuat hapus manual untuk OLT terhapus selalu 404
        # dan, bila retensi diset 0, historinya yatim permanen. Non-superadmin
        # tetap dibatasi scope + OLT yang belum dihapus.
        if scope is None:
            allowed = select(Olt.id).where(Olt.id == olt_id)
        else:
            allowed = select(Olt.id).where(Olt.id == olt_id, Olt.deleted_at.is_(None),
                                           Olt.id.in_(scope))
        if await db.scalar(allowed) is None:
            raise NotFoundError(f"OLT {olt_id} tidak ditemukan")
        return select(Onu.id).where(Onu.olt_id == olt_id)
    if scope is None:
        return None
    return select(Onu.id).where(Onu.olt_id.in_(scope))


def _onu_id_in(db, column, onu_ids, param_name: str = "onu_ids_any"):
    """Filter cakupan ONU sebagai ANY(array) di Postgres, IN di sesi lain.

    Daftar id termaterialisasi bisa berisi ribuan id (satu OLT
    penuh): IN (daftar) mengembang menjadi ribuan bind parameter
    yang di-parse ulang tiap panggilan dan memakan puluhan ms
    sebelum query berjalan (terukur lokal putaran 66: 105 ms dengan
    IN, 47 ms dengan ANY pada data yang sama). ANY dengan satu
    parameter array memberi planner bentuk yang sama tanpa biaya
    parse itu. Subquery cakupan dan sesi non-Postgres (fake tes)
    diteruskan sebagai IN apa adanya. Satu definisi untuk filter
    rollup, seri mentah, armada, anti-join cakupan, dan rentang
    hapus (putaran 81 E: sebelumnya hanya jalur rollup yang
    memakai ANY, jalur mentah/armada/anti-join masih IN daftar)."""
    if isinstance(onu_ids, (list, tuple)) and db is not None \
            and _is_postgres(db):
        return column == any_(
            bindparam(param_name, value=list(onu_ids),
                      type_=ARRAY(Integer)))
    return column.in_(onu_ids)


def _range_filter(model, start: datetime, end: datetime, onu_ids, db=None):
    conds = [model.sampled_at >= start, model.sampled_at < end]
    if onu_ids is not None:
        conds.append(_onu_id_in(db, model.onu_id, onu_ids, "range_onu_ids"))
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
    return key


async def _mark_dirty_ready(db: AsyncSession, key: str) -> None:
    """Majukan penanda ke fase ready (batch hapus selesai) dan commit:
    refresh boleh menyembuhkannya mulai titik ini."""
    row = await db.get(Setting, key)
    if row is None:
        return
    value = dict(row.value or {})
    value["phase"] = "ready"
    value["updated_at"] = datetime.now(UTC).isoformat()
    row.value = value
    await db.commit()


async def _dirty_heartbeat(db: AsyncSession, key: str) -> None:
    row = await db.get(Setting, key)
    if row is None:
        return
    value = dict(row.value or {})
    value["updated_at"] = datetime.now(UTC).isoformat()
    row.value = value
    await db.commit()


async def _clear_dirty_marker(db: AsyncSession, key: str) -> None:
    await db.execute(delete(Setting).where(Setting.key == key))


def _parse_dirty_marker(value: object) -> dict | None:
    """Penanda tersimpan -> dict ternormalisasi, atau None bila rusak
    (baris settings diedit manual). Penanda rusak tidak bisa menyembuhkan
    apa pun; refresh membuangnya sesudah mencatat, dan selama ia ada
    _rollup_ready menjawab tidak siap supaya seri memakai jalur mentah."""
    if not isinstance(value, dict):
        return None
    try:
        kinds = [k for k in value["kinds"] if k in MODELS]
        if not kinds:
            return None
        onu_ids = value.get("onu_ids")
        if onu_ids is not None and not isinstance(onu_ids, list):
            return None
        start = datetime.fromisoformat(value["start"])
        end = datetime.fromisoformat(value["end"])
        if start.tzinfo is None or end.tzinfo is None or end <= start:
            return None
        updated = value.get("updated_at")
        return {
            "start": start,
            "end": end,
            "kinds": kinds,
            "onu_ids": [int(i) for i in onu_ids] if onu_ids is not None else None,
            "purge_before": (datetime.fromisoformat(value["purge_before"])
                             if value.get("purge_before") else None),
            # Penanda lama tanpa fase dianggap ready (perilaku lama).
            "phase": value.get("phase") if value.get("phase") in ("deleting", "ready") else "ready",
            "updated_at": (datetime.fromisoformat(updated)
                           if isinstance(updated, str) else None),
        }
    except (KeyError, TypeError, ValueError):
        return None


async def _dirty_markers(db: AsyncSession) -> list[tuple[str, dict | None]]:
    rows = (await db.execute(
        select(Setting.key, Setting.value)
        .where(Setting.key.startswith(DIRTY_PREFIX, autoescape=True)))).all()
    return [(key, _parse_dirty_marker(value)) for key, value in rows]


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
    cakupan, tidak ada yang dihapus/ditampilkan."""
    if onu_ids is None:
        return None
    return [int(i) for i in (await db.execute(onu_ids)).scalars().all()]


async def _by_olt(db: AsyncSession, kinds: list[str], start: datetime, end: datetime,
                  onu_ids) -> list[GraphDeleteByOlt]:
    """Rincian hitungan per OLT untuk jenis-jenis yang diminta. Filter yang sama
    dengan hitungan total (rentang + cakupan user), jadi Admin hanya melihat
    OLT dalam scope-nya. OLT tanpa baris di rentang ini tidak muncul."""
    merged: dict[int, dict] = {}
    for kind in dict.fromkeys(kinds):
        model = MODELS[kind]
        stmt = (
            select(Onu.olt_id, Olt.name, func.count())
            .select_from(model)
            .join(Onu, Onu.id == model.onu_id)
            .outerjoin(Olt, Olt.id == Onu.olt_id)
            .where(*_range_filter(model, start, end, onu_ids, db))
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
    _require_kinds(getattr(body, "kinds", None))
    start, end = _window(body.date_from, body.date_to)
    # Cakupan dimaterialisasi sekali seperti delete_range: _by_olt
    # menembak satu query per jenis, dan subquery cakupan yang sama
    # tidak perlu dievaluasi ulang di tiap jenis.
    onu_ids = await _materialize_onu_ids(
        db, await _onu_ids(db, user, body.olt_id, getattr(body, "onu_serial", None),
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
    # Jenis asing ditolak sebelum penanda kotor ditulis: penanda itu
    # di-commit sebelum batch hapus pertama, jadi KeyError di tengah
    # loop jenis meninggalkan penanda tanpa penghapusan.
    _require_kinds(getattr(body, "kinds", None))
    if getattr(body, "confirm", False) is not True:
        raise ValidationAppError(
            "Hapus data graph butuh konfirmasi eksplisit (confirm=true); "
            "jalankan pratinjau dulu lalu konfirmasi")
    start, end = _window(body.date_from, body.date_to)
    onu_ids = await _materialize_onu_ids(
        db, await _onu_ids(db, user, body.olt_id, getattr(body, "onu_serial", None),
                           include_deleted=True))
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
            counts[kind], per_olt = await _delete_batched_by_olt(
                db, model, _range_filter(model, start, end, onu_ids, db))
            for olt_id, n in per_olt.items():
                merged.setdefault(olt_id, {})[kind] = n
            await _dirty_heartbeat(db, marker_key)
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


async def _delete_batched(db: AsyncSession, model, conds: list) -> int:
    """Hapus per BATCH baris sampai habis, commit tiap batch supaya lock cepat dilepas."""
    total = 0
    while True:
        ids = select(model.id).where(*conds).limit(BATCH).scalar_subquery()
        result = await db.execute(delete(model).where(model.id.in_(ids)))
        removed = result.rowcount or 0
        total += removed
        await db.commit()
        if removed < BATCH:
            return total


async def _delete_batched_by_olt(db: AsyncSession, model, conds: list) -> tuple[int, dict[int, int]]:
    """Sama seperti _delete_batched, tetapi mengembalikan hitungan per OLT
    dari baris yang benar-benar terhapus, sehingga jumlah per-OLT selalu
    sama dengan total.

    Satu statement per batch: CTE DELETE ... RETURNING onu_id langsung
    di-JOIN ke onus dan di-GROUP BY olt_id di server, bukan DELETE lalu
    query pemetaan onu->OLT terpisah plus hitung di Python per batch.
    onu_id histori selalu ada di onus (FK, soft-delete saja) sehingga
    hitungan JOIN sama dengan baris yang terhapus."""
    total = 0
    per_olt: dict[int, int] = {}
    while True:
        ids = select(model.id).where(*conds).limit(BATCH).scalar_subquery()
        deleted = (delete(model).where(model.id.in_(ids))
                   .returning(model.onu_id).cte("del"))
        stmt = (select(Onu.olt_id, func.count())
                .select_from(deleted.join(Onu, Onu.id == deleted.c.onu_id))
                .group_by(Onu.olt_id))
        removed = 0
        for olt_id, n in await db.execute(stmt):
            removed += int(n)
            per_olt[olt_id] = per_olt.get(olt_id, 0) + int(n)
        total += removed
        await db.commit()
        if removed < BATCH:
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
        try:
            purged[kind] = await _delete_batched(db, model, [model.sampled_at < cutoff])
        except Exception:
            await db.rollback()
            purged[kind] = 0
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
            await _clear_dirty_marker(db, marker_key)
            await db.commit()
        except Exception:
            await db.rollback()
            log.exception("recompute rollup purge %s gagal; penanda %s ditinggalkan",
                          kind, marker_key)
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
        return model.in_bps, model.out_bps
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
        model = MODELS[kind]
        expr_a, expr_b = _value_exprs(kind, model)
        hour = func.date_bin(ROLLUP_BUCKET, model.sampled_at, EPOCH)
        delete_stmt = delete(OnuGraphRollup).where(
            OnuGraphRollup.kind == kind,
            OnuGraphRollup.hour_start >= win_start,
            OnuGraphRollup.hour_start < win_end)
        source = (select(model.onu_id, literal(kind), hour,
                         func.sum(expr_a), func.count(expr_a),
                         func.sum(expr_b), func.count(expr_b))
                  .where(model.sampled_at >= win_start, model.sampled_at < win_end)
                  .group_by(model.onu_id, hour))
        if onu_ids is not None:
            delete_stmt = delete_stmt.where(OnuGraphRollup.onu_id.in_(onu_ids))
            source = source.where(model.onu_id.in_(onu_ids))
        await db.execute(delete_stmt)
        result = await db.execute(insert(OnuGraphRollup).from_select(
            ["onu_id", "kind", "hour_start", "sum_a", "n_a", "sum_b", "n_b"], source))
        written += result.rowcount or 0
    # Rollup berubah: probe kesiapan yang ter-cache (mis. lo=None sebelum
    # backfill pertama) tidak boleh menahan gate sampai TTL habis.
    # Vonis cakupan anti-join ikut kosong: baris rollup yang baru
    # ditulis bisa menutup ONU yang vonis tersimpannya "belum tercakup".
    _rollup_probe_cache.clear()
    _coverage_cache.clear()
    return written


async def _rollup_gap_min(db: AsyncSession, kind: str, model):
    """Sampel tertua ONU yang belum punya baris rollup jenis ini.

    Kandidat berakar di tabel onus (kecil) dengan NOT EXISTS baris
    rollup jenis itu, lalu min(sampled_at) per kandidat dari histori
    lewat indeks (onu_id, sampled_at). Bentuk lama distinct EXCEPT
    atas seluruh histori memindai jutaan baris hanya untuk
    menemukan segelintir ONU baru. Semantik sama: kandidat adalah
    ONU berhistori tanpa baris rollup jenis ini (join histori
    membuang kandidat tanpa sampel, dan setiap onu_id histori ada
    di onus karena FK dan soft-delete saja), hasilnya sampel
    tertua di antara kandidat itu.
    """
    has_rollup = exists(select(1).select_from(OnuGraphRollup).where(
        OnuGraphRollup.onu_id == Onu.id,
        OnuGraphRollup.kind == kind))
    per_candidate = (
        select(func.min(model.sampled_at).label("m"))
        .select_from(Onu)
        .join(model, model.onu_id == Onu.id)
        .where(~has_rollup)
        .group_by(Onu.id)
        .subquery())
    return await db.scalar(select(func.min(per_candidate.c.m)))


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
    stmt = insert(Setting).values(
        key=ROLLUP_GRANULARITY_KEY, value={"minutes": ROLLUP_BUCKET_MIN},
        description="Granularitas bucket rollup graph (menit)")
    await db.execute(stmt.on_conflict_do_update(
        index_elements=[Setting.key],
        set_={"value": {"minutes": ROLLUP_BUCKET_MIN},
              "updated_at": datetime.now(UTC)}))
    await db.commit()
    _rollup_probe_cache.clear()
    _coverage_cache.clear()
    return True


async def refresh_rollup(db: AsyncSession, now: datetime | None = None) -> dict[str, int]:
    """Perbarui rollup sampai bucket berjalan; backfill penuh pada jalan pertama.

    Jendela mulai dari bucket rollup terakhir dikurangi satu jam tumpang
    tindih, jadi worker yang mati berjam-jam menyembuhkan celahnya sendiri
    pada jalan berikutnya (dihitung per potongan hari supaya transaksi
    tidak membengkak). Sampel mentah selalu ditulis dengan sampled_at=now
    oleh sampler/sinkron, jadi tidak ada sampel backdated yang luput dari
    jendela ini.
    """
    now = now or datetime.now(UTC)
    out: dict[str, int] = {kind: 0 for kind in MODELS}
    await _ensure_rollup_granularity(db)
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
            updated = marker["updated_at"]
            if updated is not None and now - updated < timedelta(minutes=30):
                continue
        try:
            for kind in marker["kinds"]:
                if marker["purge_before"] is not None:
                    await db.execute(delete(OnuGraphRollup).where(
                        OnuGraphRollup.kind == kind,
                        OnuGraphRollup.hour_start < marker["purge_before"]))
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
            await _clear_dirty_marker(db, key)
            await db.commit()
        except Exception:
            # Satu penanda buruk tidak memblokir penanda berikutnya
            # dan refresh maju: penanda ini tetap ada untuk jalan
            # berikutnya, sisanya lanjut.
            await db.rollback()
            log.exception("penyembuhan penanda rollup %s gagal; penanda ditinggalkan", key)
            continue
    for kind, model in MODELS.items():
        last = await db.scalar(select(func.max(OnuGraphRollup.hour_start))
                               .where(OnuGraphRollup.kind == kind))
        raw_min = await db.scalar(select(func.min(model.sampled_at)))
        if raw_min is None:
            continue
        window_start = (last - timedelta(hours=1)) if last is not None else _floor_bucket(raw_min)
        # ONU yang belum punya baris rollup sama sekali (baru dibuat, atau
        # rollup-nya terhapus) bisa punya sampel lebih tua dari jendela di
        # atas; tanpa perbaikan ini bucket-bucket awalnya hilang selamanya
        # dari grafik rentang panjang. Jendela ditarik mundur ke sampel
        # tertua ONU-ONU itu.
        gap_min = await _rollup_gap_min(db, kind, model)
        if gap_min is not None:
            window_start = min(window_start, _floor_bucket(gap_min))
        window_end = _ceil_bucket(now)
        total = 0
        chunk = window_start
        while chunk < window_end:
            chunk_end = min(chunk + timedelta(days=1), window_end)
            total += await recompute_rollup(db, chunk, chunk_end, kinds=(kind,))
            await db.commit()
            chunk = chunk_end
        out[kind] += total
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
_rollup_probe_cache: dict[str, tuple[float, tuple]] = {}

# Vonis cakupan anti-join _rollup_ready (putaran 69): kunci
# (jenis, tuple id cakupan termaterialisasi atau None, bucket tepi
# awal, bucket tepi akhir) -> (cap waktu monoton, tercakup). TTL
# pendek 10 detik: cukup menyerap tembakan seri serentak satu muat
# halaman Graph Data, cukup singkat supaya ONU yang baru bersampel
# segera kembali dinilai anti-join sungguhan.
_COVERAGE_CACHE_TTL_S = 10.0
_coverage_cache: dict[tuple, tuple[float, bool]] = {}


async def _rollup_probe(db: AsyncSession, kind: str) -> tuple:
    now = time.monotonic()
    # Cache hanya untuk sesi Postgres nyata, pola yang sama dengan
    # cache hitungan stats dan armada: sesi fake tes selalu membaca
    # langsung supaya probe satu tes tidak bocor ke tes berikutnya
    # lewat kunci per-kind (putaran 57).
    use_cache = _is_postgres(db)
    cached = _rollup_probe_cache.get(kind) if use_cache else None
    if cached is not None and now - cached[0] < _ROLLUP_PROBE_TTL_S:
        return cached[1]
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
    if use_cache:
        _rollup_probe_cache[kind] = (now, probe)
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


async def _rollup_ready(db: AsyncSession, kind: str, start: datetime, end: datetime,
                        onu_ids=None) -> bool:
    """Rollup boleh melayani rentang ini hanya bila backfill-nya menjangkau
    awal rentang (atau awal data mentah bila lebih muda) dan segar sampai
    dekat akhir rentang. Di luar itu seri jatuh kembali ke agregasi
    mentah: lebih lambat, tetapi tidak pernah menampilkan celah palsu."""
    # Jendela kotor yang bertindih rentang ini berarti rollup-nya bisa
    # masih memuat data yang sudah dihapus: layani dari mentah sampai
    # refresh menyembuhkannya. Penanda rusak diperlakukan sama (tidak
    # siap) supaya keadaan tak terbaca tidak menampilkan data basi.
    # Penanda hanya memblokir cakupan yang beririsan dengannya:
    # penanda OLT lain tidak membuat seri OLT ini lambat tanpa alasan.
    for _key, marker in await _dirty_markers(db):
        if marker is None:
            return False
        if kind in marker["kinds"] and marker["start"] < end and marker["end"] > start \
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
    if not (lo <= needed_lo + timedelta(hours=1)
            and hi >= _floor_bucket(end) - timedelta(hours=1)):
        return False
    # Cakupan per ONU: ONU baru yang baru punya sampel mentah belum
    # punya baris rollup pada rentang ini. Rollup global yang siap
    # tidak cukup: seri agregat akan menghilangkan ONU itu dari
    # rata-rata sampai refresh berikutnya. Ada ONU ber-sampel mentah
    # tanpa cakupan rollup pada rentang = tidak siap.
    #
    # Satu EXISTS anti-join di SQL (putaran 37): ada ONU cakupan yang
    # punya sampel mentah pada rentang tetapi tidak punya baris
    # rollup pada rentang. Bentuk sebelumnya membaca himpunan
    # tercakup distinct dari indeks (kind, hour_start, onu_id) —
    # entri indeks sebesar jam x armada — lalu mematerialisasi id
    # cakupan ke Python dan menghitung selisih himpunan di sana.
    # Anti-join ini memprobe indeks unik (onu_id, kind, hour_start)
    # dan (onu_id, sampled_at) per ONU cakupan dan berhenti pada
    # baris pertama yang cocok: O(armada) probe, hasil satu boolean,
    # tanpa transfer daftar id. Semantik sama persis: ONU
    # ber-sampel mentah pada rentang tanpa baris rollup pada rentang
    # = tidak siap; setiap onu_id histori ada di tabel onus (FK,
    # soft-delete saja) sehingga kandidat dari onus setara kandidat
    # dari histori.
    if isinstance(onu_ids, (list, tuple, set)) and not onu_ids:
        return True  # cakupan kosong: tidak ada ONU yang bisa hilang
    # Vonis anti-join di-cache 10 detik per (jenis, cakupan, bucket
    # tepi rentang) pada sesi Postgres nyata (putaran 69): anti-join
    # memprobe dua indeks per ONU cakupan, jadi seri agregat armada
    # membayar ribuan probe pada tiap panggilan, dan halaman Graph
    # Data menembak seri trafik + sinyal sekaligus. Rentang seri
    # bergeser mengikuti jam, jadi tepi rentang dibulatkan ke bucket
    # rollup untuk kunci; vonis yang tersimpan berasal dari rentang
    # yang bergeser paling jauh sepanjang TTL. Vonis basi-positif
    # (ONU yang baru bersampel sesudah vonis tersimpan) hanya berarti
    # ONU itu absen dari rata-rata armada selama sisa TTL, kelas
    # kebasian yang sama dengan cache probe (30 detik) di atas; vonis
    # basi-negatif hanya memilih agregasi mentah yang selalu benar.
    # Penanda kotor di atas tetap dibaca segar tiap panggilan, dan
    # recompute_rollup mengosongkan cache ini bersama cache probe.
    # Sesi fake tes tidak memakai cache (pola cache stats/armada).
    use_cache = _is_postgres(db)
    cache_key = None
    scope_key = None
    if use_cache:
        scope_key = await _fleet_scope_key(db, onu_ids)
        cache_key = (kind, scope_key,
                     _floor_bucket(start), _floor_bucket(end))
        hit = _coverage_cache.get(cache_key)
        if hit is not None and time.monotonic() - hit[0] < _COVERAGE_CACHE_TTL_S:
            return hit[1]
    model = MODELS[kind]
    has_raw = exists(select(1).select_from(model).where(
        model.onu_id == Onu.id,
        model.sampled_at >= start, model.sampled_at < end))
    has_rollup = exists(select(1).select_from(OnuGraphRollup).where(
        OnuGraphRollup.onu_id == Onu.id,
        OnuGraphRollup.kind == kind,
        OnuGraphRollup.hour_start >= _ceil_bucket(start),
        OnuGraphRollup.hour_start < end))
    uncovered = select(1).select_from(Onu).where(has_raw, ~has_rollup)
    if onu_ids is not None:
        # Kunci cakupan termaterialisasi dipakai ulang sebagai daftar
        # IN anti-join: subquery cakupan tidak dievaluasi dua kali,
        # dan kunci cache serta anti-join membaca potret cakupan yang
        # sama. Tanpa cache (sesi fake), bentuk asal dipertahankan.
        uncovered = uncovered.where(_onu_id_in(
            db, Onu.id,
            list(scope_key) if use_cache else
            list(onu_ids) if isinstance(onu_ids, (list, tuple, set))
            else onu_ids, "coverage_onu_ids"))
    covered = not await db.scalar(select(exists(uncovered)))
    if use_cache:
        # Kunci per cakupan (termasuk per serial ONU) tidak boleh
        # tumbuh tanpa batas: sapu entri kedaluwarsa saat melewati
        # ambang, pola cache armada.
        if len(_coverage_cache) > 256:
            now_mono = time.monotonic()
            expired = [k for k, (ts, _v) in _coverage_cache.items()
                       if now_mono - ts >= _COVERAGE_CACHE_TTL_S]
            for k in expired:
                del _coverage_cache[k]
        _coverage_cache[cache_key] = (time.monotonic(), covered)
    return covered


def _covered_buckets(rows: list, fleet_total: int | None = None,
                     fleet_by_bucket: dict | None = None) -> list:
    """Buang bucket agregat yang cakupan ONU-nya jauh di bawah armada.

    Rata-rata OLT/PON dari segelintir ONU menyesatkan: bucket terakhir yang
    baru berisi bacaan sesaat satu ONU (mis. Get Status menulis sampel sinyal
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
    rata_b, jumlah_onu_terukur, jumlah_onu_total); yang dibandingkan
    adalah terukur (indeks 3)."""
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
    return [r for r in rows if r[3] >= floor_of(r) and r[3] > 0]


# Larik peristiwa armada (created_at/deleted_at terurut + total
# aktif) di-cache per cakupan termaterialisasi selama 30 detik, pola
# yang sama dengan cache probe rollup: halaman Graph Data menembak
# seri trafik dan sinyal sekaligus, dan tanpa cache tiap panggilan
# mengulang pemindaian cakupan + sortir yang sama persis. Penyebut
# basi maksimal 30 detik aman: _points menjaga total tidak pernah di
# bawah terukur (max(fleet_at, measured)), dan armada hanya berubah
# saat ONU dibuat/dihapus. Kunci = tuple id cakupan termaterialisasi
# (None = seluruh armada) sehingga perubahan cakupan tidak pernah
# menyajikan larik cakupan lain. Penanda kotor rollup sengaja tidak
# ikut pola ini: ia dibaca segar tiap panggilan _rollup_ready.
# Hanya sesi Postgres nyata yang memakai cache; sesi fake tes selalu
# memindai langsung (pola cache hitungan stats).
_FLEET_CACHE_TTL_S = 30.0
_fleet_cache: dict[tuple | None, tuple[float, tuple]] = {}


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
    if _is_postgres(db):
        hit = _fleet_cache.get(key)
        if hit is not None and time.monotonic() - hit[0] < _FLEET_CACHE_TTL_S:
            return hit[1]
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
    if _is_postgres(db):
        # Kunci cache per cakupan (termasuk per serial ONU) tidak
        # boleh tumbuh tanpa batas selama proses hidup: sapu entri
        # kedaluwarsa saat cache melewati ambang, pola yang sama
        # dengan cooldown probe community.
        if len(_fleet_cache) > 256:
            now_mono = time.monotonic()
            expired = [k for k, (ts, _v) in _fleet_cache.items()
                       if now_mono - ts >= _FLEET_CACHE_TTL_S]
            for k in expired:
                del _fleet_cache[k]
        _fleet_cache[key] = (time.monotonic(), arrays)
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
    bind = getattr(db, "bind", None)
    dialect = getattr(bind, "dialect", None)
    return getattr(dialect, "name", None) == "postgresql"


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
    if _is_postgres(db):
        await db.execute(text("SELECT set_config('work_mem', '64MB', true)"))


async def _series_rows_raw(db: AsyncSession, kind: str, start: datetime, end: datetime,
                           onu_ids, bucket_min: int) -> list:
    """Baris (bucket, rata_a, rata_b, cakupan_onu, total_onu) dari sampel mentah.

    Agregasi dua tingkat: tingkat dalam menjumlah per (bucket, ONU),
    tingkat luar merata-rata rata-rata PER ONU (avg(sum_a/n_a)), bukan
    rata-rata tertimbang jumlah sampel: ONU yang kebetulan menulis lebih
    banyak sampel dalam satu bucket tidak boleh mendominasi rata-rata
    armada. Cakupan = ONU berbeda yang menyumbang nilai terukur, tanpa
    count(distinct) yang memaksa Postgres mengurutkan jutaan baris
    mentah per bucket — terukur produksi 2026-12-03: seri trafik 1m
    1797 ms dan sinyal 1m 931 ms dengan bentuk satu tingkat.
    """
    model = MODELS[kind]
    expr_a, expr_b = _value_exprs(kind, model)
    bucket = func.date_bin(timedelta(minutes=bucket_min), model.sampled_at, EPOCH)
    inner = (select(bucket.label("bucket"), model.onu_id,
                    func.sum(expr_a).label("sum_a"), func.count(expr_a).label("n_a"),
                    func.sum(expr_b).label("sum_b"), func.count(expr_b).label("n_b"))
             .where(*_range_filter(model, start, end, onu_ids, db))
             .group_by(bucket, model.onu_id).subquery())
    # Cakupan = ONU yang benar-benar menyumbang nilai terukur (n_a/n_b > 0),
    # bukan sekadar punya baris di bucket: baris baseline tanpa laju
    # (bps NULL) sebelumnya ikut dihitung sehingga bucket berisi satu
    # bacaan nyata lolos saringan cakupan dan tampil sebagai lonjakan.
    # Total per bucket (kolom terakhir) dipertahankan untuk kesetaraan
    # mentah/rollup; penyebut yang tampil ke UI adalah armada aktif
    # (_fleet_by_bucket lewat _points), bukan hitungan per bucket ini.
    # Rata-rata luar: avg(sum/n) per ONU; cast Float supaya pembagian
    # trafik (bigint) tidak terpotong integer per ONU. Baris n=0
    # menghasilkan NULL dan dilewati avg.
    measured = func.count(case((or_(inner.c.n_a > 0, inner.c.n_b > 0), 1)))
    stmt = (select(inner.c.bucket,
                   func.avg(cast(inner.c.sum_a, Float)
                            / func.nullif(inner.c.n_a, 0)),
                   func.avg(cast(inner.c.sum_b, Float)
                            / func.nullif(inner.c.n_b, 0)),
                   measured, func.count())
            .group_by(inner.c.bucket).order_by(inner.c.bucket))
    await _set_series_work_mem(db)
    return _clamp_first_bucket(list(await db.execute(stmt)), start)


def _rollup_onu_filter(db: AsyncSession, onu_ids):
    """Filter scope ONU untuk query rollup: delegasi ke _onu_id_in
    supaya bentuk ANY/IN hanya hidup di satu tempat."""
    return _onu_id_in(db, OnuGraphRollup.onu_id, onu_ids, "rollup_onu_ids")


async def _series_rows_rollup(db: AsyncSession, kind: str, start: datetime, end: datetime,
                              onu_ids, bucket_min: int) -> list:
    """Baris yang sama dari rollup 30 menit (bucket kelipatan 30 menit).

    Bucket rollup pertama yang terpotong awal rentang dilewati (bukan
    diisi sampel sebelum rentang): tepi kiri kehilangan < 30 menit
    sampel, dan tidak ada sampel di luar rentang yang ikut terhitung.
    Label bucket pertama dijepit ke start (_clamp_first_bucket) supaya
    titik pertama tidak mendahului awal rentang. Rata-rata luar sama
    seperti jalur mentah: rata-rata dari rata-rata per ONU, dan bucket
    tanpa baris rollup tidak menghasilkan titik (celah jujur).
    """
    where = [OnuGraphRollup.kind == kind,
             OnuGraphRollup.hour_start >= _ceil_bucket(start),
             OnuGraphRollup.hour_start < end]
    if onu_ids is not None:
        where.append(_rollup_onu_filter(db, onu_ids))
    if bucket_min == ROLLUP_BUCKET_MIN:
        # Bucket seri sama dengan granularitas rollup: satu baris
        # rollup per (bucket, ONU) sudah merupakan agregat dalam,
        # jadi tingkat dalam tidak perlu meng-hash ulang puluhan
        # ribu grup yang hasilnya identik dengan barisnya sendiri
        # (terukur lokal: hash agregat dalam meluap ke disk dan
        # memakan separuh waktu seri 1d). Rata-rata luar langsung
        # atas rasio per baris, cakupan dan total sama seperti
        # jalur dua tingkat.
        measured = func.count(case(
            (or_(OnuGraphRollup.n_a > 0, OnuGraphRollup.n_b > 0), 1)))
        stmt = (select(OnuGraphRollup.hour_start,
                       func.avg(cast(OnuGraphRollup.sum_a, Float)
                                / func.nullif(OnuGraphRollup.n_a, 0)),
                       func.avg(cast(OnuGraphRollup.sum_b, Float)
                                / func.nullif(OnuGraphRollup.n_b, 0)),
                       measured, func.count())
                .where(*where)
                .group_by(OnuGraphRollup.hour_start)
                .order_by(OnuGraphRollup.hour_start))
        return _clamp_first_bucket(list(await db.execute(stmt)), start)
    bucket = func.date_bin(timedelta(minutes=bucket_min), OnuGraphRollup.hour_start, EPOCH)
    inner = (select(bucket.label("bucket"), OnuGraphRollup.onu_id,
                    func.sum(OnuGraphRollup.sum_a).label("sum_a"),
                    func.sum(OnuGraphRollup.n_a).label("n_a"),
                    func.sum(OnuGraphRollup.sum_b).label("sum_b"),
                    func.sum(OnuGraphRollup.n_b).label("n_b"))
             .where(*where)
             .group_by(bucket, OnuGraphRollup.onu_id))
    inner = inner.subquery()
    # Total dari baris rollup apa pun di bucket: rollup menyimpan baris
    # n=0 per bucket untuk bucket yang semua nilainya NULL, jadi keberadaan
    # baris tingkat dalam sama artinya dengan jalur mentah. Penyebut UI
    # tetap armada aktif (_fleet_by_bucket lewat _points).
    measured = func.count(case((or_(inner.c.n_a > 0, inner.c.n_b > 0), 1)))
    stmt = (select(inner.c.bucket,
                   func.avg(cast(inner.c.sum_a, Float)
                            / func.nullif(inner.c.n_a, 0)),
                   func.avg(cast(inner.c.sum_b, Float)
                            / func.nullif(inner.c.n_b, 0)),
                   measured, func.count())
            .group_by(inner.c.bucket).order_by(inner.c.bucket))
    # Bucket di atas granularitas rollup menggabungkan beberapa
    # baris per ONU di tingkat dalam: grupnya puluhan ribu dan
    # meluap ke disk pada work_mem bawaan (terukur lokal putaran
    # 66), jadi work_mem lokal yang sama dengan jalur mentah.
    await _set_series_work_mem(db)
    return _clamp_first_bucket(list(await db.execute(stmt)), start)


async def _series_rows(db: AsyncSession, kind: str, start: datetime, end: datetime,
                       onu_ids, bucket_min: int) -> list:
    # Rollup melayani bucket kelipatan granularitasnya saja: bucket
    # yang bukan kelipatan 30 menit tidak bisa disusun dari bucket
    # 30 menit tanpa sisa pecahan, jadi tetap agregasi mentah.
    if bucket_min >= ROLLUP_BUCKET_MIN and bucket_min % ROLLUP_BUCKET_MIN == 0 \
            and await _rollup_ready(db, kind, start, end, onu_ids):
        rows = await _series_rows_rollup(db, kind, start, end, onu_ids, bucket_min)
        if rows:
            return rows
        # Rollup global siap tetapi cakupan ini belum punya baris (ONU baru
        # sebelum refresh berikutnya): jawab dari mentah daripada grafik
        # kosong palsu. Biaya query kedua hanya pada kasus kosong ini.
    return await _series_rows_raw(db, kind, start, end, onu_ids, bucket_min)


def _points(kind: str, rows: list, fleet_total: int | None = None,
            fleet_by_bucket: dict | None = None):
    from app.schemas.graph_data import GraphSeriesPoint

    covered = _covered_buckets(rows, fleet_total, fleet_by_bucket)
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
            points.append(GraphSeriesPoint(
                sampled_at=ts,
                download_bps=int(a) if a is not None else None,
                upload_bps=int(b) if b is not None else None, **counts))
        else:
            points.append(GraphSeriesPoint(
                sampled_at=ts,
                rx_dbm=round(float(a), 2) if a is not None else None,
                olt_rx_dbm=round(float(b), 2) if b is not None else None,
                **counts))
    return points


async def series(db: AsyncSession, user: User, kind: str, range_key: str,
                 olt_id: int | None = None, onu_serial: str | None = None):
    """Rata-rata per bucket: trafik = rata-rata bps ONU dalam cakupan,
    sinyal = rata-rata Rx. Bucket tanpa data tidak dikirim (garis putus)."""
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
    rows = await _series_rows(db, kind, start, end, onu_ids, bucket_min)
    by_bucket, fleet = await _fleet_by_bucket(
        db, onu_ids, rows, timedelta(minutes=bucket_min))
    return GraphSeries(kind=kind, range=range_key,
                       points=_points(kind, rows, fleet, by_bucket))



async def pon_traffic_series(db: AsyncSession, user: User, olt_id: int, slot: int,
                             port: int, range_key: str):
    """Trafik satu port PON: rata-rata laju ONU-ONU di port itu per bucket
    waktu, dari histori yang sama dengan Graph Data. Cakupan OLT diperiksa
    lewat _onu_ids (di luar cakupan = 404)."""
    from app.schemas.graph_data import GraphSeries

    hours, bucket_min = RANGES.get(range_key, RANGES["1d"])
    end = datetime.now(UTC)
    start = end - timedelta(hours=hours)
    await _onu_ids(db, user, olt_id)  # 404 bila OLT di luar cakupan
    # Hanya id PON yang dibutuhkan: entitas penuh ikut menarik
    # kolom label/deskripsi port pada tiap panggilan seri PON.
    pon_id = (await db.execute(
        select(PonPort.id).where(PonPort.olt_id == olt_id, PonPort.slot == slot,
                                 PonPort.port == port))).scalar_one_or_none()
    if pon_id is None:
        raise NotFoundError(f"Port PON {slot}/{port} tidak ditemukan")
    # Jalur yang sama dengan series() (rollup bila siap, selain itu
    # mentah dua tingkat), dibatasi ONU-ONU pada port PON ini.
    # Cakupan PON dimaterialisasi sekali seperti series().
    onu_ids = await _materialize_onu_ids(
        db, select(Onu.id).where(Onu.pon_port_id == pon_id))
    rows = await _series_rows(db, "traffic", start, end, onu_ids, bucket_min)
    by_bucket, fleet = await _fleet_by_bucket(
        db, onu_ids, rows, timedelta(minutes=bucket_min))
    return GraphSeries(kind="traffic", range=range_key,
                       points=_points("traffic", rows, fleet, by_bucket))
