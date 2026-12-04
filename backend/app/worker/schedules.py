"""APScheduler -> enqueue periodic jobs per active OLT (PRD 4.4). Runs inside the worker
process. Pileup guard is the DB partial unique index; ConflictError = skip this tick.
"""

import logging
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from sqlalchemy import select, text

from app.core.db import SessionLocal
from app.core.exceptions import ConflictError
from app.models.activity_log import ActivityLog
from app.models.job import Job
from app.models.olt import Olt
from app.repositories import activity_log_repo
from app.services import graph_data_service, housekeeping_service, job_service, olt_onboarding
from app.services import onu_traffic_history_service as traffic_history_service

log = logging.getLogger("nexfiber.schedules")

# Higher number = lower priority: user-triggered jobs (100) jump ahead of periodic sync.
SYNC_PRIORITY = 200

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
    ke default, nilai di luar rentang dijepit ke batas schema."""
    raw = adv.get(key, default)
    try:
        value = int(raw)
    except (TypeError, ValueError):
        log.warning("pengaturan %s tidak sah (%r); memakai default %s", key, raw, default)
        return default
    clamped = max(lo, min(value, hi))
    if clamped != value:
        log.warning("pengaturan %s=%s di luar rentang %s-%s; dijepit ke %s",
                    key, value, lo, hi, clamped)
    return clamped


def _wib_day_start_utc(now: datetime) -> datetime:
    """Awal hari WIB (00:00 Asia/Jakarta) untuk `now`, sebagai UTC."""
    wib = now.astimezone(SCHEDULER_TZ)
    start = wib.replace(hour=0, minute=0, second=0, microsecond=0)
    return start.astimezone(UTC)

async def enqueue_for_active_olts(job_type: str) -> None:
    if job_type == "save_olt_config":
        from app.core.config import settings

        if not settings.allow_write_commands:
            return
        from app.services.olt_service import get_advanced_settings

        async with SessionLocal() as db:
            if not (await get_advanced_settings(db))["auto_save_config_enabled"]:
                return
    async with SessionLocal() as db:
        olt_ids = (await db.execute(
            select(Olt.id).where(Olt.is_active.is_(True), Olt.deleted_at.is_(None))
        )).scalars().all()
    for olt_id in olt_ids:
        async with SessionLocal() as db:
            try:
                await job_service.enqueue(db, job_type, olt_id=olt_id, priority=SYNC_PRIORITY)
                await db.commit()
            except ConflictError:
                await db.rollback()
                log.debug("%s for OLT %s still pending/running; skipped", job_type, olt_id)
            except Exception:
                # Isolasi per OLT: galat enqueue satu OLT (DB sesaat
                # putus, baris berubah di tengah jalan) tidak boleh
                # membatalkan enqueue OLT berikutnya pada tick yang sama.
                # Untuk job interval dampaknya hanya satu tick, tetapi
                # untuk backup harian (cron 02:00) pembatalan di tengah
                # daftar berarti OLT sisanya kehilangan backup hari itu.
                await db.rollback()
                log.exception("%s for OLT %s gagal diantrekan; lanjut OLT berikutnya",
                              job_type, olt_id)

async def purge_graph_data() -> None:
    """Retensi data graph (Settings -> Graph Data). Bukan job per OLT: satu tabel global,
    tidak menyentuh perangkat, jadi dijalankan langsung di worker tanpa lewat job queue.
    Purge dicatat ringkas di activity log (jumlah per jenis, tanpa isi baris),
    bukan hanya log.info — sama seperti purge housekeeping di bawah.
    """
    async with SessionLocal() as db:
        purged = await graph_data_service.purge_expired(db)
        await activity_log_repo.log_activity(
            db, action="housekeeping.purge_graph", entity_type="graph_data",
            success=True, after={"purged": purged, "total": sum(purged.values())},
        )
        await db.commit()
    log.info("purge graph data: %s", purged)


async def refresh_graph_rollup() -> None:
    """Rollup per jam untuk seri Graph Data rentang panjang.

    Bukan job per OLT dan tidak menyentuh perangkat, jadi dijalankan
    langsung seperti purge di bawah. Jalan pertama melakukan backfill
    penuh; jalan berikutnya hanya jendela sejak jam terakhir (menyembuhkan
    celah bila worker sempat mati). Selama rollup belum lengkap, seri
    jatuh kembali ke agregasi mentah.
    """
    async with SessionLocal() as db:
        result = await graph_data_service.refresh_rollup(db)
    log.info("rollup graph data: %s", result)


async def purge_housekeeping() -> None:
    """Retensi log/jobs/backup (housekeeping_service). Bukan job per OLT dan tidak
    menyentuh perangkat, jadi dijalankan langsung seperti purge graph — setelahnya
    (03:30) supaya tidak berebut lock dengan purge graph 03:00."""
    async with SessionLocal() as db:
        purged = await housekeeping_service.purge_all(db)
    log.info("purge housekeeping: %s", purged)


async def scrub_sensitive_results() -> None:
    """Kosongkan isi sensitif jobs.result yang berumur lebih dari 1 jam.

    Terpisah dari purge harian 03:30 (putaran 20): scrub yang hanya
    berjalan di purge harian membiarkan running-config berkredensial
    bertahan sampai sekitar 23,5 jam, bukan 1 jam seperti dinyatakan
    SENSITIVE_SCRUB_AFTER_HOURS."""
    async with SessionLocal() as db:
        scrubbed = await housekeeping_service.scrub_sensitive_job_results(db)
    if scrubbed:
        log.info("scrub hasil job sensitif: %s baris", scrubbed)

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
    try:
        async with SessionLocal() as db:
            await db.execute(text(sql))
            await db.commit()
    except Exception:
        log.exception("create activity_logs partition gagal untuk %s", name)
        return
    log.info("activity_logs partition ready: %s", name)


async def create_next_activity_log_partition(today: date | None = None) -> None:
    """Buat partisi activity_logs untuk bulan berikutnya, satu bulan sebelumnya.

    Aman tanpa DB nyata untuk dinilai: hanya DDL CREATE TABLE ... PARTITION OF
    (IF NOT EXISTS), tidak memindahkan satu baris pun. Baris yang sudah terlanjur
    masuk partisi DEFAULT tetap di DEFAULT — memindahkannya butuh jendela
    perawatan dan ditulis sebagai langkah manual di docs/db-maintenance.md,
    bukan dilakukan scheduler ini. Bila partisi sudah ada, IF NOT EXISTS
    membuatnya no-op; bila DDL gagal, dicatat dan tidak menggagalkan scheduler.
    """
    await _create_activity_log_partition(_next_month_first(today or date.today()))


async def ensure_activity_log_partitions(today: date | None = None) -> None:
    """Pastikan partisi bulan berjalan DAN bulan berikutnya ada (catch-up restart).

    Cron tanggal 25 membuat partisi bulan berikutnya; bila worker mati
    pada tanggal 25 itu, partisi bulan berikutnya tidak pernah dibuat dan
    baris bulan itu menumpuk di partisi DEFAULT (insert tetap jalan,
    pruning memburuk). Fungsi ini dijalankan sekali sesudah worker mulai:
    kedua partisi dibuat bila belum ada, no-op bila sudah ada."""
    current = today or date.today()
    await _create_activity_log_partition(date(current.year, current.month, 1))
    await _create_activity_log_partition(_next_month_first(current))


async def enqueue_missed_daily_backup(now: datetime | None = None) -> list[int]:
    """Catch-up backup harian 02:00 WIB sesudah worker restart.

    Jobstore scheduler di memori: cron yang terlewat selagi worker mati
    tidak diputar ulang saat worker mulai lagi, jadi backup hari itu
    hilang diam-diam. Fungsi ini dijalankan sekali sesudah worker mulai:
    bila jam WIB sudah melewati 02:00 dan satu OLT aktif belum punya job
    backup sukses/pending/running yang dibuat hari WIB ini, backup-nya
    diantrekan sekarang. Job backup yang failed hari ini tidak dihitung
    terpenuhi — catch-up mengantrekannya lagi. Mengembalikan id OLT yang
    diantrekan (untuk tes/log)."""
    now = now or datetime.now(UTC)
    if now.astimezone(SCHEDULER_TZ).hour < 2:
        return []
    day_start = _wib_day_start_utc(now)
    async with SessionLocal() as db:
        olt_ids = (await db.execute(
            select(Olt.id).where(Olt.is_active.is_(True), Olt.deleted_at.is_(None))
        )).scalars().all()
    enqueued: list[int] = []
    for olt_id in olt_ids:
        async with SessionLocal() as db:
            try:
                covered = await db.scalar(
                    select(Job.id).where(
                        Job.olt_id == olt_id,
                        Job.job_type == "backup_olt_config",
                        Job.status.in_(("success", "pending", "running")),
                        Job.created_at >= day_start,
                    ).limit(1))
                if covered is not None:
                    continue
                await job_service.enqueue(
                    db, "backup_olt_config", olt_id=olt_id, priority=SYNC_PRIORITY)
                await db.commit()
                enqueued.append(olt_id)
            except ConflictError:
                await db.rollback()
            except Exception:
                await db.rollback()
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
        async with SessionLocal() as db:
            done = await db.scalar(
                select(ActivityLog.id).where(
                    ActivityLog.action == action,
                    ActivityLog.created_at >= day_start,
                ).limit(1))
        if done is not None:
            continue
        try:
            await fn()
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
        extra = {"misfire_grace_time": 3600} if trigger == "cron" else {}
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
        minutes=_interval(adv, "traffic_sample_minutes",
                          traffic_history_service.SAMPLE_INTERVAL_MINUTES, 1, 60))
    # DECISIONS "Job & scheduling": optical + kesehatan OLT satu job (sync_olt_metrics),
    # satu koneksi per OLT tiap 15 menit. Jangan tambah job sync_olt_health terpisah.
    add("sync_olt_metrics", "interval",
        seconds=_interval(adv, "polling_optical_seconds", 900, 60, 86400))
    add("sync_unconfigured", "interval",
        seconds=_interval(adv, "polling_unconfigured_seconds", 60, 30, 3600))
    add("backup_olt_config", "cron", hour=2)  # PRD only says "harian"; 02:00 = quiet hours
    # Auto save konfigurasi OLT (`write` ke startup) per jam, keputusan pemilik
    # 2026-12-01: perubahan dari jalur mana pun tidak hilang bila OLT reboot.
    # Satu sesi CLI ~7 dtk per jam per OLT; anti-tumpuk lewat partial unique +
    # OLT_LEVEL_SINGLE_ACTIVE.
    add("save_olt_config", "interval",
        minutes=_interval(adv, "auto_save_config_minutes", 60, 5, 1440))
    # Rollup graph per jam: tiap 15 menit, seirama siklus optical yang
    # menulis sampel sinyal terbaru. Jalan pertama segera sesudah worker
    # mulai (bukan menunggu 15 menit): backfill sesudah deploy dan
    # penyembuhan celah sesudah worker mati tidak tertunda satu interval,
    # dan seri rentang panjang memakai rollup secepatnya.
    scheduler.add_job(refresh_graph_rollup, "interval", minutes=15,
                      max_instances=1, coalesce=True,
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
                      max_instances=1, coalesce=True,
                      next_run_time=boot + timedelta(seconds=90))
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
    scheduler.add_job(ensure_activity_log_partitions, "date",
                      run_date=boot + timedelta(seconds=15),
                      max_instances=1, coalesce=True)
    scheduler.add_job(enqueue_missed_daily_backup, "date",
                      run_date=boot + timedelta(seconds=30),
                      max_instances=1, coalesce=True)
    scheduler.add_job(catch_up_purges, "date",
                      run_date=boot + timedelta(seconds=45),
                      max_instances=1, coalesce=True)
    # Rantai onboarding OLT: tahap berikutnya diantre begitu tahap sebelumnya sukses.
    # 5 detik = progres terasa langsung di UI tanpa membebani DB (query 1 tabel settings).
    scheduler.add_job(olt_onboarding.advance_active_chains, "interval", seconds=5,
                      max_instances=1, coalesce=True)
    # Status tunnel VPN dari status log OpenVPN tiap menit (bukan job
    # per-OLT: sinkronisasi langsung membaca berkas lokal + DB).
    scheduler.add_job(sync_vpn_status, "interval", seconds=60,
                      max_instances=1, coalesce=True,
                      next_run_time=boot + timedelta(seconds=20))
    scheduler.start()
    return scheduler


async def sync_vpn_status() -> None:
    from app.services import vpn_service

    async with SessionLocal() as db:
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
