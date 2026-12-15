"""APScheduler -> enqueue periodic jobs per active OLT (PRD 4.4). Runs inside the worker
process. Pileup guard is the DB partial unique index; ConflictError = skip this tick.
"""

import asyncio
import logging
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from sqlalchemy import and_, or_, select, text

from app.core.db import SessionLocal
from app.core.exceptions import ConflictError, is_deadlock_or_serialization
from app.models.activity_log import ActivityLog
from app.models.job import Job
from app.models.olt import Olt
from app.repositories import activity_log_repo, job_repo
from app.services import graph_data_service, housekeeping_service, job_service, olt_onboarding
from app.services import onu_traffic_history_service as traffic_history_service

log = logging.getLogger("nexfiber.schedules")

# Higher number = lower priority: user-triggered jobs (100) jump ahead of periodic sync.
SYNC_PRIORITY = 200

# Enqueue berkala per OLT: sejajar terbatas + batas per OLT
# (putaran 254 C3, lihat enqueue_for_active_olts). Enqueue
# sehat selesai jauh di bawah 1 detik; 15 detik margin besar
# di atasnya dan tetap jauh di bawah interval tick 60 detik.
ENQUEUE_CONCURRENCY = 4
ENQUEUE_OLT_TIMEOUT_S = 15.0

# Batas eksekusi badan job scheduler non-enqueue (putaran 263
# C2): engine tanpa command_timeout membuat koneksi yang stall
# per-koneksi (TCP stall tanpa RST, kelas insiden 2026-12-08)
# menggantungkan await job scheduler selamanya, dan
# max_instances=1 membuat tick berikutnya dilewati tanpa batas
# waktu — retensi/backup berhenti diam-diam sampai restart
# manual walau loop klaim sehat. Kelas stall yang sama sudah
# dibatasi di loop klaim (154), recheck/pencatatan (185), dan
# pemajuan rantai onboarding. Anggaran longgar di atas durasi
# sehat terlama (purge/rollup ber-batch commit per batch,
# pembatalan aman: batch ter-commit bertahan, sisanya diulang
# tick berikutnya).
PURGE_TIMEOUT_S = 1800.0
ROLLUP_TIMEOUT_S = 1800.0
SCRUB_TIMEOUT_S = 900.0
VPN_SYNC_TIMEOUT_S = 120.0
PARTITION_TIMEOUT_S = 900.0
# Tunggu kunci ACCESS EXCLUSIVE partisi: antrean kunci itu di
# Postgres menahan insert log berikutnya di belakangnya, jadi
# DDL yang menunggu transaksi panjang ikut menstallkan
# log_activity jalur lain selama tunggu itu. Timeout lock
# membuat percobaan ini gagal dan diulang jalan berikutnya
# (boot/tanggal 25), bukan menahan antrean tanpa batas.
PARTITION_LOCK_TIMEOUT_MS = 5000


async def _run_bounded(coro, timeout_s: float, label: str):
    """Jalankan satu badan job scheduler dengan batas waktu.

    Timeout dibatalkan dan dicatat peringatan, lalu None
    dikembalikan: instans APScheduler bebas untuk tick
    berikutnya alih-alih menggantung selamanya (putaran 263
    C2). Galat lain diteruskan ke pemanggil seperti biasa.

    asyncio.timeout, bukan wait_for (putaran 309 C3, pola
    batas keras worker putaran 143 C1): wait_for mengangkat
    TimeoutError yang sama untuk tenggatnya sendiri dan
    TimeoutError yang diangkat badan job (timeout perintah
    DB asyncpg, wait_for dalam badan), sehingga kegagalan
    badan pada detik pertama tercatat "melewati batas" dan
    ditelan sebagai None padahal batasnya tidak pernah
    tercapai — pemanggil loop klaim membacanya sebagai
    "tidak ada job" dan sebab aslinya hilang dari jurnal.
    expired() membedakan keduanya."""
    deadline = asyncio.timeout(timeout_s)
    try:
        async with deadline:
            return await coro
    except TimeoutError:
        if not deadline.expired():
            raise
        log.warning("%s melewati batas %.0f detik; dibatalkan, "
                    "tick berikutnya mengulang", label, timeout_s)
        return None

# Zona waktu jadwal cron (backup 02:00, purge 03:00/03:30, partisi tanggal
# 25): jam dinding operator WIB. Eksplisit di sini supaya jadwal tidak
# bergeser 7 jam bila server suatu saat dibangun ulang dengan zona UTC;
# cap waktu DB tetap UTC, hanya pemicu cron yang memakai jam dinding ini.
SCHEDULER_TZ = ZoneInfo("Asia/Jakarta")


def _interval(adv: dict, key: str, default: int, lo: int, hi: int) -> int:
    """Interval scheduler dari pengaturan lanjutan, divalidasi dan dijepit.

    Nilai tersimpan hanya bisa masuk lewat API berbatas, tetapi baris
    pengaturan lama/suntingan manual bisa memuat nilai di luar rentang
    atau bukan angka: int() mentah di start_scheduler akan meledak dan
    worker gagal mulai sama sekali (restart loop systemd, semua job
    berhenti) hanya karena satu pengaturan rusak. Nilai tak sah jatuh
    ke default, nilai di luar rentang dijepit ke batas schema.

    Parse ketat pola traffic_interval_minutes (putaran 140 C3):
    int() mentah meledak OverflowError pada float inf (tidak
    tertangkap except TypeError/ValueError) sehingga scheduler
    tidak pernah jalan, bool True menjadi interval minimum, dan
    float pecahan terpotong diam-diam menjadi interval lain."""
    raw = adv.get(key, default)
    value: int | None = None
    if isinstance(raw, bool):
        value = None
    elif isinstance(raw, int):
        value = raw
    elif isinstance(raw, float) and raw.is_integer():
        value = int(raw)
    elif isinstance(raw, str):
        # strict_int, bukan int() mentah (putaran 272 C2, kelas
        # 269 D8): int() menerima underscore pemisah ("1_0"
        # menjadi 10) dan digit Unicode, sehingga baris
        # pengaturan rusak terbaca sebagai interval sah lain
        # diam-diam alih-alih jatuh ke default.
        from app.core.payload_int import strict_int

        value = strict_int(raw)
    if value is None:
        log.warning("pengaturan %s tidak sah (%r); memakai default %s", key, raw, default)
        return default
    clamped = max(lo, min(value, hi))
    if clamped != value:
        log.warning("pengaturan %s=%s di luar rentang %s-%s; dijepit ke %s",
                    key, value, lo, hi, clamped)
    return clamped


def _wib_day_start_utc(now: datetime) -> datetime:
    """Awal hari WIB (00:00 Asia/Jakarta) untuk `now`, sebagai UTC."""
    # Cap naif dibaca UTC seperti save_config_due (putaran 143
    # C4): astimezone pada datetime naif memakai zona sistem,
    # jadi awal hari bergeser mengikuti zona host, bukan WIB.
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    wib = now.astimezone(SCHEDULER_TZ)
    start = wib.replace(hour=0, minute=0, second=0, microsecond=0)
    return start.astimezone(UTC)

def save_config_due(last_success_at: datetime | None, now: datetime,
                    interval_minutes: int) -> bool:
    """Save berkala satu OLT sudah jatuh tempo?

    Jangkarnya created_at job sukses terakhir (waktu tick yang
    mengantrekannya), bukan finished_at: periode scheduler diukur
    tick-ke-tick, jadi jangkar selesai membuat tick tepat satu
    interval sesudahnya selalu tertahan oleh durasi job sebelumnya
    dan save efektif berjalan dua interval sekali. Batasnya ketat:
    sukses tepat satu interval lalu berarti jatuh tempo.
    """
    if last_success_at is None:
        return True
    # Cap naif (baris warisan/fake) dibaca UTC seperti pemanggil
    # tenggat penundaan worker: perbandingan naif-vs-aware meledak
    # TypeError di luar try per-OLT enqueue_for_active_olts dan
    # membatalkan seluruh tick save, bukan hanya OLT itu
    # (putaran 143 C4).
    if last_success_at.tzinfo is None:
        last_success_at = last_success_at.replace(tzinfo=UTC)
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    # Cap sukses masa depan bukan bukti save baru saja berjalan
    # (putaran 200 C3): mempercayainya menahan auto-save selama
    # selisih masa depannya dan konfigurasi perubahan terbaru
    # tidak masuk startup. Jatuh tempo sekarang: satu write
    # ekstra tidak berbahaya.
    if last_success_at > now:
        return True
    return last_success_at <= now - timedelta(minutes=interval_minutes)


# Percobaan ulang deadlock/serialisasi untuk pekerjaan scheduler
# (putaran 236 C1). Bukti produksi 2026-12-09 14:57 WIB: transaksi
# pemindahan partisi activity_logs (INSERT ... SELECT dari DEFAULT
# memicu cek FK KEY SHARE ke baris olts/jobs), enqueue INSERT jobs,
# dan transaksi pemegang olts FOR UPDATE membentuk siklus deadlock
# tiga pihak; Postgres membunuh korbannya dan pekerjaan scheduler
# yang menjadi korban hilang begitu saja — enqueue tick itu tidak
# pernah terantre (untuk backup cron 02:00: backup OLT itu hilang
# hari itu) dan pemindahan partisi bulan 2026-01..03 gagal di
# setiap boot (216 baris tertinggal di DEFAULT). Transaksi korban
# deadlock sudah di-rollback utuh Postgres, jadi pengulangan di
# sesi segar aman dan idempoten (anti-tumpuk enqueue dan
# IF NOT EXISTS partisi menjaga pengulangan). Pola yang sama
# dengan retry deadlock derive TR-069 (onu_service) dan klasifikasi
# transient worker/API; galat non-deadlock tidak diulang.
_DEADLOCK_ATTEMPTS = 3


async def _deadlock_backoff(attempt: int) -> None:
    await asyncio.sleep(0.25 * (attempt + 1))


async def _enqueue_one(job_type: str, olt_id: int) -> bool:
    """Enqueue satu job berkala satu OLT; True bila terantre.

    ConflictError (job sejenis masih aktif) menjawab False tanpa
    pengulangan. Deadlock/serialisasi diulang di sesi segar sampai
    _DEADLOCK_ATTEMPTS kali; galat lain diteruskan ke pemanggil
    yang mencatatnya per OLT."""
    for attempt in range(_DEADLOCK_ATTEMPTS):
        async with SessionLocal() as db:
            try:
                await job_service.enqueue(
                    db, job_type, olt_id=olt_id, priority=SYNC_PRIORITY)
                await db.commit()
                return True
            except ConflictError:
                await db.rollback()
                return False
            except Exception as exc:
                await db.rollback()
                if is_deadlock_or_serialization(exc)\
                        and attempt + 1 < _DEADLOCK_ATTEMPTS:
                    log.warning(
                        "%s for OLT %s korban deadlock; percobaan %s/%s",
                        job_type, olt_id, attempt + 2, _DEADLOCK_ATTEMPTS)
                    await _deadlock_backoff(attempt)
                    continue
                raise
    return False


# Batas kepala enqueue berkala (putaran 266 C1): bacaan settings,
# daftar OLT aktif, dan gerbang save berjalan sebelum enqueue
# per-OLT yang sudah berbatas 15 detik. Engine tanpa
# command_timeout membuat koneksi stall per-koneksi menggantungkan
# bacaan kepala itu selamanya, dan max_instances=1 melewati semua
# tick berikutnya tipe job itu — sinkron berkala berhenti diam-diam
# sampai restart walau loop klaim sehat (kelas yang sama dengan
# badan scheduler putaran 263 C2). Kepala yang sehat selesai jauh
# di bawah 1 detik; timeout melewati tick ini saja, tick berkala
# berikutnya adalah pengulangannya.
ENQUEUE_HEAD_TIMEOUT_S = 30.0


async def _enqueue_targets(
        job_type: str) -> tuple[list[int], set[int]] | None:
    """(daftar OLT aktif, OLT tertutup gerbang save) untuk satu tick.

    None berarti tick dilewati (save nonaktif/terlarang tulis).
    Dipisah dari enqueue_for_active_olts supaya pemanggil bisa
    membatasi bacaan kepalanya dengan _run_bounded.
    """
    save_interval_minutes: int | None = None
    if job_type == "save_olt_config":
        from app.core.config import settings

        if not settings.allow_write_commands:
            return None
        from app.services.olt_service import get_advanced_settings

        async with SessionLocal() as db:
            adv = await get_advanced_settings(db)
            if not adv["auto_save_config_enabled"]:
                return None
            save_interval_minutes = _interval(
                adv, "auto_save_config_minutes", 60, 5, 1440)
    async with SessionLocal() as db:
        olt_ids = (await db.execute(
            select(Olt.id).where(Olt.is_active.is_(True), Olt.deleted_at.is_(None))
        )).scalars().all()
        # Gerbang interval save (putaran 128): tick pertama sesudah
        # worker mulai selalu boot+120 detik, jadi tiap restart
        # (deploy per jam) mengulang `write` ke flash walau save
        # sukses baru berjalan menit sebelumnya (terbukti
        # 2026-12-07 12:11 -> 12:18 dan 2026-12-05 tiap 6-15
        # menit). Anti-tumpuk enqueue hanya mencegah job aktif
        # bersamaan, bukan pengulangan sesudah sukses cepat.
        # Sukses save manual operator ikut menutup jendela:
        # konfigurasi baru saja tersimpan. Job gagal tidak
        # menutup: tick berikutnya adalah pengulangannya. Satu
        # query max per OLT aktif, pola yang sama dengan
        # catch-up backup harian.
        # Cap yang dinilai adalah waktu save SELESAI, bukan
        # waktu job dibuat (putaran 272 C3): job save yang
        # mengantre lama di belakang backlog tulis/downtime
        # worker bisa dibuat berjam-jam sebelum `write`-nya
        # benar-benar berjalan, dan max(created_at) membaca
        # save itu seolah sudah lama sehingga tick berikutnya
        # menulis flash lagi menit sesudah save terakhir.
        # finished_at baris sukses selalu terisi; coalesce ke
        # created_at hanya menjaga baris warisan tanpa cap
        # selesai.
        save_covered: set[int] = set()
        if save_interval_minutes is not None and olt_ids:
            from sqlalchemy import func

            now = datetime.now(UTC)
            # Cap sukses masa depan disaring dari max (putaran
            # 305 C2): save_config_due menjawab jatuh tempo
            # untuk cap masa depan (200 C3), jadi satu baris
            # sukses ber-finished_at masa depan menjadi max
            # selamanya, sukses normal berikutnya tidak pernah
            # menggesernya, dan gerbang tidak pernah menutup:
            # `write` ke flash berulang tiap tick 5 menit
            # sampai cap masa depan itu lewat. Pola saringan
            # yang sama dengan _last_progress_at.
            rows = (await db.execute(
                select(Job.olt_id,
                       func.max(func.coalesce(Job.finished_at,
                                              Job.created_at)))
                .where(Job.olt_id.in_(olt_ids),
                       Job.job_type == "save_olt_config",
                       Job.status == "success",
                       func.coalesce(Job.finished_at,
                                     Job.created_at) <= now)
                .group_by(Job.olt_id))).all()
            save_covered = {
                int(olt_id) for olt_id, last_success in rows
                if not save_config_due(
                    last_success, now, save_interval_minutes)}
    return [int(olt_id) for olt_id in olt_ids], save_covered


async def enqueue_for_active_olts(job_type: str) -> None:
    # _run_bounded (asyncio.timeout + expired), bukan wait_for
    # (putaran 320 C2, pola 309 C3): TimeoutError badan pada
    # detik pertama tidak lagi tercatat sebagai tenggat yang
    # tercapai; ia diteruskan ke log.exception di bawah.
    try:
        targets = await _run_bounded(
            _enqueue_targets(job_type), ENQUEUE_HEAD_TIMEOUT_S,
            f"{job_type}: bacaan kepala enqueue")
    except Exception:
        log.exception(
            "%s: bacaan kepala enqueue gagal; tick dilewati, "
            "tick berikutnya mengulang", job_type)
        return
    if targets is None:
        return
    olt_ids, save_covered = targets
    # Enqueue per OLT berjalan sejajar terbatas (putaran 254 C3):
    # bentuk serial membuat satu OLT yang enqueue-nya menunggu
    # kunci baris/checkout pool menunda semua OLT sesudahnya,
    # dan pada DB lambat satu jalan enqueue melewati interval
    # 60 detiknya sehingga tick berikutnya dilewati APScheduler
    # ("maximum number of running instances reached", jurnal
    # 2026-12-10 02:23 dan 02:25 WIB). Tiap OLT transaksinya
    # sendiri dan kunci anti-tumpuknya per OLT, jadi sejajar
    # aman; semafor membatasi tekanan pool. Batas per OLT
    # membuat OLT yang macet dilewati tick ini (tick berkala
    # berikutnya adalah pengulangannya, anti-tumpuk menjaga
    # pembatalan di tengah commit tidak menggandakan job),
    # bukan menahan seluruh tick.
    semaphore = asyncio.Semaphore(ENQUEUE_CONCURRENCY)

    async def _enqueue_bounded(olt_id: int) -> None:
        if olt_id in save_covered:
            log.debug("save_olt_config OLT %s baru sukses dalam "
                      "intervalnya; tick dilewati", olt_id)
            return
        async with semaphore:
            try:
                enqueued = await _run_bounded(
                    _enqueue_one(job_type, olt_id),
                    ENQUEUE_OLT_TIMEOUT_S,
                    f"{job_type} for OLT {olt_id}")
                if not enqueued:
                    log.debug("%s for OLT %s still pending/running; skipped",
                              job_type, olt_id)
            except Exception:
                # Isolasi per OLT: galat enqueue satu OLT (DB sesaat
                # putus, baris berubah di tengah jalan) tidak boleh
                # membatalkan enqueue OLT berikutnya pada tick yang sama.
                # Untuk job interval dampaknya hanya satu tick, tetapi
                # untuk backup harian (cron 02:00) pembatalan di tengah
                # daftar berarti OLT sisanya kehilangan backup hari itu.
                # Korban deadlock sudah diulang _enqueue_one; yang sampai
                # di sini adalah kegagalan sesudah pengulangan habis.
                log.exception("%s for OLT %s gagal diantrekan; lanjut OLT berikutnya",
                              job_type, olt_id)

    await asyncio.gather(
        *(_enqueue_bounded(olt_id) for olt_id in olt_ids))

async def purge_graph_data() -> None:
    """Retensi data graph (Settings -> Graph Data). Bukan job per OLT: satu tabel global,
    tidak menyentuh device, jadi dijalankan langsung di worker tanpa lewat job queue.
    Purge dicatat ringkas di activity log (jumlah per jenis, tanpa isi baris),
    bukan hanya log.info — sama seperti purge housekeeping di bawah.
    Korban deadlock diulang (putaran 236 C1): purge cron 03:00 yang
    mati sebagai korban deadlock tidak punya jalan berikutnya hari
    itu selain catch-up boot berikutnya, dan pengulangan aman
    karena transaksi korbannya sudah ter-rollback utuh.
    """
    async def _run() -> dict:
        for attempt in range(_DEADLOCK_ATTEMPTS):
            try:
                async with SessionLocal() as db:
                    purged = await graph_data_service.purge_expired(db)
                    await activity_log_repo.log_activity(
                        db, action="housekeeping.purge_graph",
                        entity_type="graph_data",
                        success=True,
                        after={"purged": purged,
                               "total": sum(purged.values())},
                    )
                    await db.commit()
                return purged
            except Exception as exc:
                if is_deadlock_or_serialization(exc)\
                        and attempt + 1 < _DEADLOCK_ATTEMPTS:
                    log.warning("purge graph data korban deadlock; "
                                "percobaan %s/%s", attempt + 2,
                                _DEADLOCK_ATTEMPTS)
                    await _deadlock_backoff(attempt)
                    continue
                raise
        return {}

    purged = await _run_bounded(_run(), PURGE_TIMEOUT_S,
                                 "purge graph data")
    if purged is not None:
        log.info("purge graph data: %s", purged)
    # Hasil dikembalikan (None khusus timeout) supaya catch-up
    # purge tidak mencatat purge yang dibatalkan batas waktu
    # sebagai sudah berjalan (putaran 281 C2).
    return purged


async def refresh_graph_rollup() -> None:
    """Rollup per jam untuk seri Graph Data rentang panjang.

    Bukan job per OLT dan tidak menyentuh device, jadi dijalankan
    langsung seperti purge di bawah. Jalan pertama melakukan backfill
    penuh; jalan berikutnya hanya jendela sejak jam terakhir (menyembuhkan
    celah bila worker sempat mati). Selama rollup belum lengkap, seri
    jatuh kembali ke agregasi mentah.
    """
    async def _run() -> dict:
        async with SessionLocal() as db:
            return await graph_data_service.refresh_rollup(db)

    result = await _run_bounded(_run(), ROLLUP_TIMEOUT_S,
                                 "rollup graph data")
    if result is not None:
        log.info("rollup graph data: %s", result)


async def purge_housekeeping() -> None:
    """Retensi log/jobs/backup (housekeeping_service). Bukan job per OLT dan tidak
    menyentuh device, jadi dijalankan langsung seperti purge graph — setelahnya
    (03:30) supaya tidak berebut lock dengan purge graph 03:00.
    Korban deadlock diulang seperti purge graph (putaran 236 C1)."""
    async def _run() -> dict:
        for attempt in range(_DEADLOCK_ATTEMPTS):
            try:
                async with SessionLocal() as db:
                    return await housekeeping_service.purge_all(db)
            except Exception as exc:
                if is_deadlock_or_serialization(exc)\
                        and attempt + 1 < _DEADLOCK_ATTEMPTS:
                    log.warning("purge housekeeping korban deadlock; "
                                "percobaan %s/%s", attempt + 2,
                                _DEADLOCK_ATTEMPTS)
                    await _deadlock_backoff(attempt)
                    continue
                raise
        return {}

    purged = await _run_bounded(_run(), PURGE_TIMEOUT_S,
                                 "purge housekeeping")
    if purged is not None:
        log.info("purge housekeeping: %s", purged)
    return purged


async def scrub_sensitive_results() -> None:
    """Kosongkan isi sensitif jobs.result yang berumur lebih dari 1 jam.

    Terpisah dari purge harian 03:30 (putaran 20): scrub yang hanya
    berjalan di purge harian membiarkan running-config berkredensial
    bertahan sampai sekitar 23,5 jam, bukan 1 jam seperti dinyatakan
    SENSITIVE_SCRUB_AFTER_HOURS."""
    async def _run() -> int:
        async with SessionLocal() as db:
            return await housekeeping_service.scrub_sensitive_job_results(db)

    scrubbed = await _run_bounded(_run(), SCRUB_TIMEOUT_S,
                                   "scrub hasil job sensitif")
    if scrubbed:
        log.info("scrub hasil job sensitif: %s baris", scrubbed)


async def sweep_acs_cleanups() -> None:
    """Antre ulang cleanup device ACS yatim yang gagal terminal.

    Cleanup hanya mencoba sekitar dua menit (max_attempts=3);
    gangguan NBI yang lebih lama meninggalkannya failed tanpa
    pemulihan dan device yatim bisa terikat ke ONU berikutnya
    yang menerima IP manajemen sama (299 C8). Sapuan per jam
    menilai baris ONU terhapus ber-genieacs_device_id tanpa
    cleanup aktif/sukses dan tanpa cleanup terminal dalam jeda
    satu jam terakhir (housekeeping_service)."""
    async def _run() -> int:
        async with SessionLocal() as db:
            return await housekeeping_service.sweep_orphan_acs_cleanups(db)

    queued = await _run_bounded(_run(), SCRUB_TIMEOUT_S,
                                 "sapuan cleanup ACS")
    if queued:
        log.info("sapuan cleanup ACS: %s job terantre", queued)

def _next_month_first(d: date) -> date:
    return date(d.year + 1, 1, 1) if d.month == 12 else date(d.year, d.month + 1, 1)


async def _create_activity_log_partition(start: date) -> None:
    """Buat satu partisi bulanan activity_logs (idempoten, IF NOT EXISTS)."""
    end = _next_month_first(start)
    name = f"activity_logs_{start.year:04d}_{start.month:02d}"
    sql = (
        f"CREATE TABLE IF NOT EXISTS {name} PARTITION OF activity_logs "
        f"FOR VALUES FROM ('{start.isoformat()}') TO ('{end.isoformat()}')"
    )
    # Parameter autovacuum rapat yang sama dengan migrasi e2130a000025:
    # induk terpartisi tidak menerimanya, jadi tiap partisi baru
    # memasangnya sendiri supaya vacuum pemicu-insert menjaga
    # visibility map untuk scan index-only Logs.
    params = (
        "autovacuum_vacuum_scale_factor = 0.02, "
        "autovacuum_vacuum_threshold = 500, "
        "autovacuum_vacuum_insert_scale_factor = 0.02, "
        "autovacuum_vacuum_insert_threshold = 500, "
        "autovacuum_analyze_scale_factor = 0.02, "
        "autovacuum_analyze_threshold = 500"
    )
    for attempt in range(_DEADLOCK_ATTEMPTS):
        try:
            async def _attempt() -> bool:
                await _create_partition_attempt(
                    start, end, name, sql, params)
                return True

            # DDL yang dibatalkan batas waktu me-rollback
            # transaksinya utuh; partisi dicoba lagi jalan
            # berikutnya, bukan menggantungkan job partisi
            # selamanya (putaran 263 C2). _run_bounded
            # membedakan tenggatnya dari TimeoutError badan
            # (putaran 320 C2): badan yang timeout dicatat
            # log.exception di bawah, bukan sebagai batas
            # 900 detik yang tercapai.
            done = await _run_bounded(
                _attempt(), PARTITION_TIMEOUT_S,
                f"create activity_logs partition {name}")
            if done is None:
                return
            break
        except Exception as exc:
            # Korban deadlock diulang di sesi segar (putaran 236
            # C1): pemindahan baris DEFAULT memicu cek FK ke
            # olts/jobs dan siklusnya dengan enqueue + pemegang
            # olts FOR UPDATE membunuh transaksi ini di setiap
            # boot, sehingga partisi bulan terlewat tidak pernah
            # tercipta. Transaksi korban sudah ter-rollback utuh;
            # pengulangan membaca ulang keadaan (partisi bisa saja
            # sudah dibuat pemenang siklus sebelumnya).
            if is_deadlock_or_serialization(exc)\
                    and attempt + 1 < _DEADLOCK_ATTEMPTS:
                log.warning(
                    "create activity_logs partition %s korban "
                    "deadlock; percobaan %s/%s",
                    name, attempt + 2, _DEADLOCK_ATTEMPTS)
                await _deadlock_backoff(attempt)
                continue
            log.exception("create activity_logs partition gagal untuk %s", name)
            return
    log.info("activity_logs partition ready: %s", name)


async def _create_partition_attempt(start, end, name, sql, params) -> None:
    """Satu percobaan pembuatan partisi; galat diteruskan ke
    pembungkus retry _create_activity_log_partition."""
    async with SessionLocal() as db:
        # PostgreSQL menolak CREATE PARTITION bila partisi
        # DEFAULT berisi baris dalam rentang partisi baru
        # ("updated partition constraint for default partition
        # would be violated"). Catch-up restart yang berjalan
        # sesudah batas bulan — worker mati melewati tanggal 25
        # DAN batas bulan, API tetap menulis log bulan baru ke
        # DEFAULT — karena itu gagal permanen: partisi tidak
        # pernah tercipta pada restart berikutnya dan bulan itu
        # selamanya tinggal di DEFAULT (putaran 211). Baris
        # rentang itu dipindahkan dalam transaksi yang sama:
        # DETACH DEFAULT, buat partisi, INSERT baris rentang
        # dari tabel default lama ke induk (terute ke partisi
        # baru), DELETE dari default, ATTACH kembali. Kunci
        # ACCESS EXCLUSIVE dari DETACH menahan insert log
        # sesaat selama pemindahan satu bulan; keadaan ini
        # hanya terjadi sekali per bulan yang terlewat.
        exists = await db.scalar(
            text("SELECT to_regclass(:name)"), {"name": name})
        if exists is not None:
            # Partisi yang ada pasti sudah berparameter autovacuum:
            # CREATE dan ALTER SET di bawah berjalan dalam satu
            # transaksi yang sama, jadi kegagalan ALTER ikut
            # me-rollback CREATE-nya (partisi migrasi awal juga
            # memasang parameter yang sama). Jalan catch-up per
            # jam (putaran 278 C1) karena itu cukup probe ini —
            # tanpa jalan pintas ini tiap jalan membayar ALTER
            # TABLE (kunci ACCESS EXCLUSIVE sesaat) per partisi.
            return
        if exists is None:
            # Kunci ACCESS EXCLUSIVE induk lalu DEFAULT lebih
            # dulu, urutan yang sama dengan jalur insert log
            # (RowShare induk -> RowExclusive partisi): tanpa
            # ini transaksi DDL memegang AccessShare DEFAULT
            # dari SELECT EXISTS di bawah selagi mengantre
            # ACCESS EXCLUSIVE DETACH, dan antrean kunci itu
            # ikut membentuk siklus deadlock produksi
            # 2026-12-09 (putaran 236 C1). Jalur partisi-sudah-
            # ada tidak mengambil kunci ini: ALTER SET di
            # bawah cukup sesaat.
            # Batas tunggu kunci (putaran 263 C2): antrean
            # ACCESS EXCLUSIVE menahan insert log berikutnya di
            # belakangnya, jadi tunggu tanpa batas ikut
            # menstallkan log_activity selama transaksi panjang
            # pemegang kunci berjalan. Timeout lock menggagalkan
            # percobaan ini dan jalan berikutnya mengulang.
            await db.execute(text(
                f"SET LOCAL lock_timeout = {PARTITION_LOCK_TIMEOUT_MS}"))
            await db.execute(text(
                "LOCK TABLE activity_logs IN ACCESS EXCLUSIVE MODE"))
            await db.execute(text(
                "LOCK TABLE activity_logs_default "
                "IN ACCESS EXCLUSIVE MODE"))
            has_default_rows = await db.scalar(text(
                "SELECT EXISTS (SELECT 1 FROM activity_logs_default "
                "WHERE created_at >= :start AND created_at < :end)"),
                {"start": start, "end": end})
            if has_default_rows:
                # Daftar kolom eksplisit tanpa kolom generated
                # `category`: INSERT ... SELECT * ditolak
                # Postgres untuk kolom generated STORED.
                cols = ", ".join(
                    c.name for c in ActivityLog.__table__.columns
                    if c.computed is None)
                await db.execute(text(
                    "ALTER TABLE activity_logs DETACH PARTITION "
                    "activity_logs_default"))
                await db.execute(text(sql))
                await db.execute(text(
                    f"INSERT INTO activity_logs ({cols}) "
                    f"SELECT {cols} FROM activity_logs_default "
                    "WHERE created_at >= :start "
                    "AND created_at < :end"),
                    {"start": start, "end": end})
                await db.execute(text(
                    "DELETE FROM activity_logs_default "
                    "WHERE created_at >= :start "
                    "AND created_at < :end"),
                    {"start": start, "end": end})
                await db.execute(text(
                    "ALTER TABLE activity_logs ATTACH PARTITION "
                    "activity_logs_default DEFAULT"))
                log.info(
                    "activity_logs partition %s dibuat; baris "
                    "DEFAULT dalam rentangnya dipindahkan", name)
            else:
                await db.execute(text(sql))
        await db.execute(text(f"ALTER TABLE {name} SET ({params})"))
        await db.commit()


async def create_next_activity_log_partition(today: date | None = None) -> None:
    """Buat partisi activity_logs untuk bulan berikutnya, satu bulan sebelumnya.

    Aman tanpa DB nyata untuk dinilai: DDL CREATE TABLE ... PARTITION OF
    (IF NOT EXISTS). Bila partisi DEFAULT sudah berisi baris dalam rentang
    partisi baru (worker mati melewati batas bulan), baris rentang itu
    dipindahkan ke partisi baru dalam transaksi yang sama — tanpa itu
    Postgres menolak pembuatan partisinya selamanya (putaran 211); baris
    DEFAULT di luar rentang tetap di DEFAULT. Bila partisi sudah ada,
    no-op; bila DDL gagal, dicatat dan tidak menggagalkan scheduler.
    """
    await _create_activity_log_partition(_next_month_first(today or date.today()))


async def ensure_activity_log_partitions(today: date | None = None) -> None:
    """Pastikan partisi bulan berjalan DAN bulan berikutnya ada (catch-up restart).

    Cron tanggal 25 membuat partisi bulan berikutnya; bila worker mati
    pada tanggal 25 itu, partisi bulan berikutnya tidak pernah dibuat dan
    baris bulan itu menumpuk di partisi DEFAULT (insert tetap jalan,
    pruning memburuk). Fungsi ini dijalankan sesudah worker mulai dan
    per jam sesudahnya (putaran 278 C1): kedua partisi dibuat bila
    belum ada, probe tanpa DDL bila sudah ada."""
    current = today or date.today()
    await _create_activity_log_partition(date(current.year, current.month, 1))
    await _create_activity_log_partition(_next_month_first(current))
    # Bulan lama yang barisnya masih di DEFAULT (mis. bulan sebelum
    # partisi pertama dibuat, atau bulan yang catch-up-nya dulu
    # gagal) tidak pernah mendapat partisi dari dua panggilan di
    # atas: buat partisi per bulan yang benar-benar ada di DEFAULT
    # supaya barisnya ikut berpindah dan pruning bulan itu pulih
    # (putaran 211). Jumlah bulan berbeda di DEFAULT kecil.
    try:
        # Bacaan bulan ber-batas (putaran 266 C1): query pada
        # koneksi stall tidak boleh menggantungkan catch-up
        # partisi ini selamanya; jalan berikutnya mengulang.
        async def _read_months():
            async with SessionLocal() as db:
                return (await db.execute(text(
                    "SELECT DISTINCT date_trunc('month', created_at)::date "
                    "FROM activity_logs_default ORDER BY 1"))).scalars().all()

        months = await _run_bounded(
            _read_months(), ENQUEUE_HEAD_TIMEOUT_S,
            "baca bulan activity_logs_default")
    except Exception:
        log.exception("baca bulan activity_logs_default gagal")
        return
    if months is None:
        return
    for month in months:
        await _create_activity_log_partition(month)


async def _missed_backup_targets(
        day_start: datetime, now: datetime) -> tuple[list[int], set[int]]:
    """(OLT aktif, OLT yang backup hari ini sudah terpenuhi).

    Dipisah dari enqueue_missed_daily_backup supaya pemanggil
    bisa membatasi bacaan kepalanya dengan _run_bounded (putaran
    266 C1).
    """
    async with SessionLocal() as db:
        olt_ids = (await db.execute(
            select(Olt.id).where(Olt.is_active.is_(True), Olt.deleted_at.is_(None))
        )).scalars().all()
        # OLT yang sudah terpenuhi hari ini dalam SATU query
        # (putaran 84 E): bentuk lama membuka sesi dan menembak
        # satu scalar per OLT pada tiap worker mulai, padahal
        # himpunan terpenuhi adalah satu probe ix_jobs_olt_created
        # atas daftar OLT aktif yang sama. Enqueue per OLT tetap
        # sesi dan commit sendiri supaya ConflictError satu OLT
        # tidak menggagalkan OLT lain; balapan job yang lahir di
        # antara query ini dan enqueue tetap ditangani anti-tumpuk
        # enqueue itu sendiri, sama seperti balapan lama di antara
        # scalar dan enqueue.
        covered_ids: set[int] = set()
        if olt_ids:
            covered_ids = {int(i) for i in (await db.execute(
                select(Job.olt_id).where(
                    Job.olt_id.in_(olt_ids),
                    Job.job_type == "backup_olt_config",
                    # Backup yang dibatalkan operator hari ini
                    # ikut terpenuhi (putaran 272 C1): pembatalan
                    # operator adalah keputusan sadar untuk tidak
                    # menjalankan backup itu (mis. jendela
                    # pemeliharaan), dan catch-up per jam
                    # membangkitkannya lagi dalam satu jam
                    # menimpa keputusan itu. Pembatalan sistem
                    # (OLT dinonaktifkan/dihapus) tidak ikut:
                    # OLT yang diaktifkan lagi hari yang sama
                    # tetap layak diantrekan. Job failed tetap
                    # tidak terpenuhi, catch-up mengulanginya.
                    or_(Job.status.in_(("success", "pending", "running")),
                        and_(Job.status == "cancelled",
                             Job.error_message
                             == job_repo.OPERATOR_CANCEL_MESSAGE)),
                    Job.created_at >= day_start,
                    # Batas atas (putaran 209 C1): job backup
                    # ber-created_at masa depan memenuhi batas
                    # bawah hari ini juga, sehingga catch-up
                    # melewati backup hari ini diam-diam. Backup
                    # hari ini selalu dibuat tidak sesudah
                    # penilaian ini berjalan.
                    Job.created_at <= now,
                ).distinct())).scalars()}
    return [int(i) for i in olt_ids], covered_ids


async def enqueue_missed_daily_backup(now: datetime | None = None) -> list[int]:
    """Catch-up backup harian 02:00 WIB sesudah worker restart.

    Jobstore scheduler di memori: cron yang terlewat selagi worker mati
    tidak diputar ulang saat worker mulai lagi, jadi backup hari itu
    hilang diam-diam. Fungsi ini dijalankan sesudah worker mulai dan
    per jam sesudahnya (putaran 266 C3): bila jam WIB sudah melewati
    02:00 dan satu OLT aktif belum punya job
    backup sukses/pending/running yang dibuat hari WIB ini, backup-nya
    diantrekan sekarang. Job backup yang failed hari ini tidak dihitung
    terpenuhi — catch-up mengantrekannya lagi; backup yang dibatalkan
    operator hari ini terhitung terpenuhi (keputusan operator hari itu
    berlaku, cron besok berjalan normal). Mengembalikan id OLT yang
    diantrekan (untuk tes/log)."""
    now = now or datetime.now(UTC)
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    if now.astimezone(SCHEDULER_TZ).hour < 2:
        return []
    day_start = _wib_day_start_utc(now)
    # Kepala catch-up ber-batas (putaran 266 C1): bacaan daftar
    # OLT + bukti terpenuhi pada koneksi stall tidak boleh
    # menggantungkan instans catch-up ini selamanya; jalan per
    # jam berikutnya adalah pengulangannya.
    try:
        targets = await _run_bounded(
            _missed_backup_targets(day_start, now),
            ENQUEUE_HEAD_TIMEOUT_S,
            "catch-up backup: bacaan kepala")
    except Exception:
        log.exception("catch-up backup: bacaan kepala gagal; "
                      "dilewati jalan ini")
        return []
    if targets is None:
        return []
    olt_ids, covered_ids = targets
    enqueued: list[int] = []
    for olt_id in olt_ids:
        if olt_id in covered_ids:
            continue
        try:
            # _enqueue_one mengulang korban deadlock (putaran 236
            # C1): catch-up ini berjalan sekali sesudah boot, jadi
            # backup yang hilang karena deadlock tidak punya jalan
            # berikutnya hari itu. Batas per OLT yang sama dengan
            # enqueue berkala (putaran 263 C2): enqueue yang
            # menggantung tidak boleh menghentikan catch-up OLT
            # sesudahnya pada boot yang sama.
            if await _run_bounded(
                    _enqueue_one("backup_olt_config", olt_id),
                    ENQUEUE_OLT_TIMEOUT_S,
                    f"catch-up backup OLT {olt_id}"):
                enqueued.append(olt_id)
        except Exception:
            log.exception("catch-up backup OLT %s gagal diantrekan", olt_id)
    if enqueued:
        log.info("catch-up backup harian: %s OLT diantrekan", len(enqueued))
    return enqueued


async def catch_up_purges(now: datetime | None = None) -> list[str]:
    """Catch-up purge retensi 03:00/03:30 WIB sesudah worker restart.

    Sama seperti backup: cron purge yang terlewat selagi worker mati
    tidak diputar ulang, retensi tertunda sampai besok. Kedua purge
    menulis ringkasan activity log tiap jalan (housekeeping.purge_graph
    dan housekeeping.purge), jadi "sudah jalan hari ini" bisa dibuktikan
    dari log itu: bila jam WIB sudah melewati jadwalnya dan ringkasan
    hari ini belum ada, purge dijalankan sekali sekarang. Mengembalikan
    nama purge yang dijalankan (untuk tes/log)."""
    now = now or datetime.now(UTC)
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    wib = now.astimezone(SCHEDULER_TZ)
    day_start = _wib_day_start_utc(now)
    ran: list[str] = []
    checks = (
        ("purge_graph", 3, 0, "housekeeping.purge_graph", purge_graph_data),
        ("purge_housekeeping", 3, 30, "housekeeping.purge", purge_housekeeping),
    )
    for name, hour, minute, action, fn in checks:
        if (wib.hour, wib.minute) < (hour, minute):
            continue

        async def _probe(action=action) -> int | None:
            async with SessionLocal() as db:
                return await db.scalar(
                    select(ActivityLog.id).where(
                        ActivityLog.action == action,
                        ActivityLog.created_at >= day_start,
                        # Batas atas yang sama dengan catch-up backup
                        # (putaran 209 C1): ringkasan purge ber-cap
                        # masa depan bukan bukti purge hari ini
                        # sudah berjalan.
                        ActivityLog.created_at <= now,
                    ).limit(1))

        # Probe bukti ber-batas (putaran 263 C2): probe yang
        # menggantung tidak boleh menghentikan catch-up purge
        # satunya; timeout diperlakukan "belum terbukti jalan"
        # hanya sesudah batasnya, dan fn() sendiri ber-batas di
        # badannya sehingga nama hanya tercatat bila purge
        # benar-benar berjalan.
        async def _probe_wrapped():
            return [await _probe()]

        try:
            # Hasil dibungkus daftar: None dari _run_bounded
            # berarti tenggat tercapai (lewati boot ini),
            # sedangkan [None] berarti probe selesai dan
            # purge belum terbukti jalan (putaran 320 C2).
            probed = await _run_bounded(
                _probe_wrapped(), ENQUEUE_OLT_TIMEOUT_S,
                f"catch-up {name}: probe bukti")
        except Exception:
            log.exception("catch-up %s: probe bukti gagal", name)
            continue
        if probed is None:
            continue
        done = probed[0]
        if done is not None:
            continue
        try:
            # fn() menelan timeout badannya sendiri dan
            # mengembalikan None (putaran 281 C2): purge yang
            # dibatalkan batas waktu belum menulis ringkasan
            # buktinya, jadi tidak tercatat berjalan di sini
            # dan jalan per jam berikutnya mengulanginya.
            if await fn() is not None:
                ran.append(name)
        except Exception:
            log.exception("catch-up %s gagal", name)
    return ran


def start_scheduler(advanced: dict | None = None) -> AsyncIOScheduler:
    # Interval dari pengaturan lanjutan (dibaca worker saat mulai; perubahan
    # interval berlaku setelah worker dimulai ulang, sakelar berlaku langsung).
    # Semua interval lewat _interval: nilai tersimpan yang rusak tidak boleh
    # menggagalkan start worker.
    adv = advanced or {}
    scheduler = AsyncIOScheduler(timezone=SCHEDULER_TZ)
    boot = datetime.now(UTC)
    # Jalan pertama job interval berjenjang sesudah boot (putaran 20):
    # tanpa next_run_time, APScheduler menjalankan interval pertama
    # sesudah satu interval penuh, jadi tiap restart worker (sering
    # saat deploy) status/metadata basi 60 detik, metrik 15 menit, dan
    # save config sampai 60 menit. Jenjangnya menghindari semua job
    # menembak OLT pada detik yang sama.
    first_run_delay_s = {
        "sync_onu_status": 10,
        "sync_onu_metadata": 15,
        "sync_unconfigured": 20,
        "sample_onu_traffic": 30,
        "sync_olt_metrics": 45,
        "save_olt_config": 120,
    }
    def add(job_type: str, trigger: str, **when: int) -> None:
        # misfire_grace_time 1 jam untuk cron: loop yang sesaat terblokir
        # tepat pada jam cron tidak membuang jadwal harian itu; jadwal
        # yang terlewat karena worker MATI ditutup job catch-up di bawah
        # (jobstore memori tidak memutar ulang cron masa lalu).
        # Job interval mendapat tenggang 300 detik (putaran 164 C1):
        # bawaan APScheduler hanya 1 detik, jadi tick yang jatuh tepat
        # saat event loop terblokir sesaat (parse inventaris CLI
        # 3,5 MB berjalan sinkron di loop yang sama) dihitung misfire
        # dan dibuang — sinkron status/metadata semenit itu hilang
        # diam-diam sampai tick berikutnya. coalesce tetap menggabung
        # tick yang menumpuk menjadi satu jalan, jadi tenggang ini
        # tidak menggandakan pekerjaan.
        extra = {"misfire_grace_time": 3600 if trigger == "cron" else 300}
        if trigger == "interval" and job_type in first_run_delay_s:
            extra["next_run_time"] = boot + timedelta(seconds=first_run_delay_s[job_type])
        scheduler.add_job(enqueue_for_active_olts, trigger, args=[job_type],
                          max_instances=1, coalesce=True, **extra, **when)

    add("sync_onu_status", "interval",
        seconds=_interval(adv, "polling_status_seconds", 60, 30, 3600))
    # Metadata ONU (nama/deskripsi/tipe) via SNMP tiap menit, keputusan pemilik
    # 2026-12-03: perubahan CLI masuk dalam hitungan menit. Inventaris CLI
    # 15 menit (sync_olt_metrics) tetap rekonsiliasi penuh + cadangan SNMP gagal.
    add("sync_onu_metadata", "interval",
        seconds=_interval(adv, "polling_metadata_seconds", 60, 30, 3600))
    # Histori trafik: sampel counter per ONU, 2 bulkwalk per OLT per siklus (bukan per
    # ONU). 5 menit = kompromi yang dipakai aplikasi referensi: cukup halus untuk grafik
    # 24 jam, cukup jarang supaya 30 hari × 1000 ONU tetap wajar di tabel biasa.
    add("sample_onu_traffic", "interval",
        minutes=traffic_history_service.set_boot_traffic_interval(adv))
    # DECISIONS "Job & scheduling": optical + kesehatan OLT satu job (sync_olt_metrics),
    # satu koneksi per OLT tiap 15 menit. Jangan tambah job sync_olt_health terpisah.
    add("sync_olt_metrics", "interval",
        seconds=_interval(adv, "polling_optical_seconds", 900, 60, 86400))
    add("sync_unconfigured", "interval",
        seconds=_interval(adv, "polling_unconfigured_seconds", 60, 30, 3600))
    add("backup_olt_config", "cron", hour=2)  # PRD only says "harian"; 02:00 = quiet hours
    # Auto save konfigurasi OLT (`write` ke startup) per jam, keputusan pemilik
    # 2026-12-01: perubahan dari jalur mana pun tidak hilang bila OLT reboot.
    # Anti-tumpuk aktif lewat partial unique + OLT_LEVEL_SINGLE_ACTIVE;
    # pengulangan sesudah sukses cepat (tick boot+120 detik tiap restart)
    # ditahan gerbang interval save_config_due di enqueue_for_active_olts.
    # Tick-nya sendiri 5 menit, bukan sebesar interval save
    # (putaran 179 C5): tick sebesar interval yang ditolak
    # gerbang (sukses terakhir berumur 59 dari 60 menit saat
    # tick boot+120 detik) membuat tick berikutnya baru satu
    # interval penuh sesudah boot, sehingga jarak antar-save
    # sukses menjadi dua kali interval sesudah tiap restart.
    # Gerbang per-OLT membaca interval pengaturan segar tiap
    # tick, jadi tick rapat tidak menulis lebih sering dari
    # intervalnya; biaya tick kosong satu query max(created_at)
    # per OLT aktif.
    add("save_olt_config", "interval", minutes=5)
    # Rollup graph per jam: tiap 15 menit, seirama siklus optical yang
    # menulis sampel sinyal terbaru. Jalan pertama segera sesudah worker
    # mulai (bukan menunggu 15 menit): backfill sesudah deploy dan
    # penyembuhan celah sesudah worker mati tidak tertunda satu interval,
    # dan seri rentang panjang memakai rollup secepatnya.
    scheduler.add_job(refresh_graph_rollup, "interval", minutes=15,
                      max_instances=1, coalesce=True, misfire_grace_time=300,
                      next_run_time=datetime.now(UTC) + timedelta(seconds=5))
    # Purge retensi data graph: 03:00, setelah backup, jauh dari jam sibuk.
    scheduler.add_job(purge_graph_data, "cron", hour=3, max_instances=1, coalesce=True,
                      misfire_grace_time=3600)
    # Purge retensi log/jobs/backup: 03:30, setelah purge graph selesai.
    scheduler.add_job(purge_housekeeping, "cron", hour=3, minute=30,
                      max_instances=1, coalesce=True, misfire_grace_time=3600)
    # Scrub isi sensitif jobs.result tiap jam (putaran 20): janji
    # scrub sesudah 1 jam tidak boleh menunggu purge harian 03:30.
    # Jalan pertama 90 detik sesudah boot menutup result yang menua
    # selagi worker mati.
    scheduler.add_job(scrub_sensitive_results, "interval", minutes=60,
                      max_instances=1, coalesce=True, misfire_grace_time=300,
                      next_run_time=boot + timedelta(seconds=90))
    # Sapuan cleanup device ACS yatim tiap jam (299 C8): cleanup
    # yang gagal terminal karena gangguan NBI diantre ulang
    # dengan jeda satu jam per device, bukan menunggu purge
    # harian. Jalan pertama 120 detik sesudah boot menutup
    # cleanup yang gagal selagi worker mati.
    scheduler.add_job(sweep_acs_cleanups, "interval", minutes=60,
                      max_instances=1, coalesce=True, misfire_grace_time=300,
                      next_run_time=boot + timedelta(seconds=120))
    # Partisi activity_logs bulan berikutnya dibuat tanggal 25 tiap bulan,
    # sebelum bulan itu dimulai — tidak memindahkan data DEFAULT (lihat fungsi).
    scheduler.add_job(create_next_activity_log_partition, "cron", day=25, hour=4,
                      max_instances=1, coalesce=True, misfire_grace_time=3600)
    # Catch-up sekali jalan sesudah worker mulai: jadwal cron yang terlewat
    # selagi worker mati (backup 02:00, purge 03:00/03:30, partisi tanggal
    # 25) tidak diputar ulang jobstore memori. Ketiganya memeriksa bukti
    # "sudah jalan hari ini" sebelum bekerja, jadi restart di jam berapa
    # pun tidak menggandakan pekerjaan. Dijadwalkan berjenjang supaya
    # tidak berebut koneksi dengan klaim job pertama.
    # misfire_grace_time wajib eksplisit juga di sini (putaran
    # 233 C3): bawaan APScheduler 1 detik, dan loop yang sama
    # menjalankan parse inventaris sinkron serta jalan pertama
    # job interval berjenjang di detik-detik yang sama; blokir
    # sesaat tepat pada run_date membuang job date ini permanen
    # (trigger date tidak punya jalan berikutnya) sehingga
    # catch-up backup/purge/partisi hari itu hilang diam-diam.
    # Tenggang 3600 sejalan cron; ketiganya memeriksa bukti
    # "sudah jalan hari ini", jadi jalan terlambat tetap aman.
    scheduler.add_job(ensure_activity_log_partitions, "date",
                      run_date=boot + timedelta(seconds=15),
                      max_instances=1, coalesce=True,
                      misfire_grace_time=3600)
    # Catch-up partisi juga berjalan per jam (putaran 278 C1,
    # pola catch-up backup 266 C3 dan purge 275 C1): cron
    # tanggal 25 yang gagal sesaat selagi worker hidup (DB
    # putus melewati tenggang misfire, deadlock sesudah
    # anggaran retry habis) tidak punya jalan berikutnya
    # sampai restart, dan baris bulan berikutnya menumpuk di
    # partisi DEFAULT. Jalan per jam murah: partisi yang ada
    # berhenti pada probe to_regclass tanpa DDL (lihat
    # _create_partition_attempt), jadi tidak ada kunci ACCESS
    # EXCLUSIVE per jam; DDL hanya berjalan bila partisi
    # benar-benar belum ada.
    scheduler.add_job(ensure_activity_log_partitions, "interval",
                      minutes=60, max_instances=1, coalesce=True,
                      misfire_grace_time=300,
                      next_run_time=boot + timedelta(minutes=60))
    scheduler.add_job(enqueue_missed_daily_backup, "date",
                      run_date=boot + timedelta(seconds=30),
                      max_instances=1, coalesce=True,
                      misfire_grace_time=3600)
    # Catch-up backup juga berjalan per jam (putaran 266 C3):
    # job backup cron 02:00 menghabiskan 3 percobaan retry-nya
    # dalam hitungan menit, jadi gangguan perangkat sesaat di
    # 02:00 (OLT reboot 5 menit) menghilangkan backup hari itu
    # walau OLT pulih sesudahnya — catch-up boot tidak pernah
    # berjalan lagi tanpa restart. Fungsi ini memeriksa bukti
    # terpenuhi hari ini (success/pending/running hari WIB ini)
    # sehingga jalan per jam murah dan tidak menggandakan.
    scheduler.add_job(enqueue_missed_daily_backup, "interval",
                      minutes=60, max_instances=1, coalesce=True,
                      misfire_grace_time=300,
                      next_run_time=boot + timedelta(minutes=60))
    scheduler.add_job(catch_up_purges, "date",
                      run_date=boot + timedelta(seconds=45),
                      max_instances=1, coalesce=True,
                      misfire_grace_time=3600)
    # Catch-up purge juga berjalan per jam (putaran 275 C1, pola
    # catch-up backup 266 C3): purge cron 03:00/03:30 yang gagal
    # sesaat selagi worker hidup (DB putus sesaat, deadlock
    # sesudah anggaran retry habis) tidak punya jalan berikutnya
    # hari itu sampai restart, dan retensi tertunda sehari
    # penuh. Fungsi ini memeriksa bukti ringkasan purge hari ini
    # sebelum bekerja, jadi jalan per jam murah dan tidak
    # menggandakan purge yang sudah sukses.
    scheduler.add_job(catch_up_purges, "interval",
                      minutes=60, max_instances=1, coalesce=True,
                      misfire_grace_time=300,
                      next_run_time=boot + timedelta(minutes=60))
    # Rantai onboarding OLT: tahap berikutnya diantre begitu tahap sebelumnya sukses.
    # 5 detik = progres terasa langsung di UI tanpa membebani DB (query 1 tabel settings).
    scheduler.add_job(olt_onboarding.advance_active_chains, "interval", seconds=5,
                      max_instances=1, coalesce=True, misfire_grace_time=30)
    # Status tunnel VPN dari status log OpenVPN tiap menit (bukan job
    # per-OLT: sinkronisasi langsung membaca berkas lokal + DB).
    scheduler.add_job(sync_vpn_status, "interval", seconds=60,
                      max_instances=1, coalesce=True, misfire_grace_time=120,
                      next_run_time=boot + timedelta(seconds=20))
    scheduler.start()
    return scheduler


async def sync_vpn_status() -> None:
    from app.services import vpn_service

    async def _run() -> None:
        async with SessionLocal() as db:
            await _sync_vpn_status_once(db, vpn_service)

    # Ber-batas seperti badan scheduler lain (putaran 263 C2):
    # sinkron yang menggantung tidak boleh mematikan tick VPN
    # berikutnya selamanya.
    await _run_bounded(_run(), VPN_SYNC_TIMEOUT_S, "sinkron status VPN")


async def _sync_vpn_status_once(db, vpn_service) -> None:
    try:
        cfg = await vpn_service.get_settings(db)
        if cfg["enabled"]:
            result = await vpn_service.sync_status(db)
            if not result.get("status_log_readable", True):
                log.warning(
                    "status log OpenVPN tidak terbaca: status tunnel "
                    "VPN dipertahankan dari keadaan terakhir")
            if result.get("route_failures"):
                log.warning("sinkron VPN: kegagalan route/chap pada %s",
                            ", ".join(result["route_failures"]))
    except Exception:
        log.warning("sinkron status VPN gagal", exc_info=True)
