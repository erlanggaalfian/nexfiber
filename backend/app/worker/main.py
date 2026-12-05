"""Worker loop (PRD 4.5.A): claim job -> execute -> write result. Beberapa job jalan
bersamaan (batas dari NEXFIBER_WORKER_CONCURRENCY) sehingga OLT berbeda tidak saling
menunggu, sedangkan SATU OLT tetap satu sesi CLI pada satu waktu — dijaga advisory lock
Postgres per olt_id (PRD 4.3), jadi aman walau worker/proses-nya lebih dari satu.
"""

import asyncio
import logging
import os
import random
import signal
import socket
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError

from app.core.db import (
    SessionLocal,
    cli_read_lock_held,
    device_key,
    engine,
    olt_cli_lock,
    olt_write_lock_held,
    onu_write_lock,
    scheduler_leadership,
    snmp_device_lock,
    snmp_lock_for,
)
from app.core.exceptions import (
    AppError,
    CommandRejectedError,
    ConflictError,
    DeferExpiredError,
    DriverError,
    ForbiddenError,
    NotFoundError,
    NotSupportedError,
    OltDeletedDuringJob,
    SessionRefusedError,
    ValidationAppError,
    integrity_constraint,
    is_session_refusal,
    is_unique_violation,
)
from app.core.rbac import scope_olt_ids
from app.drivers.errors import CommandValidationError
from app.drivers.factory import build_driver
from app.models.job import Job
from app.models.olt import Olt
from app.models.onu import Onu
from app.models.setting import Setting
from app.models.user import User
from app.repositories import job_repo, olt_repo
from app.repositories.activity_log_repo import log_activity
from app.worker.handlers import HANDLERS, NotImplementedPhase2
from app.worker.schedules import start_scheduler

log = logging.getLogger("nexfiber.worker")

POLL_INTERVAL_S = 1
STALE_CHECK_INTERVAL_S = 60
HEARTBEAT_INTERVAL_S = 30
# Lima kali heartbeat job (60 detik): worker yang restart (deploy) memulihkan
# job running yatim dalam sekitar 5 menit, bukan 15. Job hidup tidak pernah
# ter-requeue keliru karena locked_at-nya disegarkan tiap 60 detik, dan bila
# pun ter-requeue, fencing token started_at membuang hasil zombie.
STALE_AFTER = timedelta(minutes=5)
WORKER_NAME = f"{socket.gethostname()}:worker"

# Deterministic failures: retrying can't help and, for writes, could double-apply.
# ValidationAppError masuk di sini: validasi yang gagal di worker (mis. job lama yang
# antre sebelum validasi enqueue ada) bersifat deterministik — retry tidak akan
# membuatnya lolos, hanya mengulang kegagalan yang sama.
PERMANENT_ERRORS = (
    CommandRejectedError, ForbiddenError, NotFoundError, NotImplementedPhase2, KeyError,
    NotSupportedError, ValidationAppError, CommandValidationError, ConflictError,
)

# Job baca-saja diagnostik: kegagalannya bersifat lokal pada probe itu (satu ONU /
# satu perintah baca), bukan bukti OLT tidak terjangkau — _fail tidak boleh
# menandai OLT unreachable karena satu diagnostik gagal/timeout.
DIAGNOSTIC_JOBS = frozenset({
    "refresh_onu_detail", "read_onu_status", "read_onu_running_config", "read_onu_software",
})

# Error yang memang menandakan perangkat tidak terjangkau (bukan perintah ditolak /
# validasi gagal): timeout koneksi, socket, dan penolakan sesi CLI.
# DriverError generik TIDAK cukup: driver juga melemparnya saat perangkat
# MENJAWAB dengan penolakan perintah baca, yang membuktikan perangkat
# terjangkau. DriverError generik hanya dihitung bukti konektivitas dari
# job pemilik status (sinkron status/metrik/test_connection), bukan dari
# sampler trafik atau sinkron optik yang memang tidak boleh menulis
# status kesehatan (K3).
CONNECTION_ERRORS = (TimeoutError, ConnectionError, OSError, SessionRefusedError)
STATUS_OWNER_JOBS = frozenset({"sync_onu_status", "sync_olt_metrics", "test_connection"})

# Heartbeat job berjalan: refresh locked_at tiap 60 detik, jauh di bawah
# STALE_AFTER 5 menit, supaya stale-release tidak me-requeue job yang masih
# hidup tetapi worker yang benar-benar mati pulih dalam sekitar 5 menit.
JOB_HEARTBEAT_INTERVAL_S = 60

# Batas penundaan tanpa penalti (kunci SNMP sibuk, kunci tulis CLI
# sibuk, penolakan sesi). Tanpa batas, job bisa pending selamanya:
# requeue_unpenalized selalu mengembalikan attempts dan stale-release
# hanya menyentuh job running. Skenario nyata: kredensial CLI salah
# sesudah rotasi terbaca penolakan sesi, dan selama ada job CLI lain
# running pada momen gagal, job tulis operator berputar berjam-jam
# mengunci baris ONU di configuring. Melewati batas, kegagalan jatuh
# ke _fail biasa supaya attempts terhitung dan job berakhir gagal
# jujur.
#
# Batas diukur dari PROGRES antrean, bukan umur job (putaran 20):
# bulk reboot 200 ONU satu OLT adalah antrean tulis sah yang
# kumulatifnya melewati 30 menit, dan job ekornya tidak boleh gagal
# permanen hanya karena dibuat lebih awal. Tenggat adalah 30 menit
# sesudah yang paling akhir dari created_at job ini dan finished_at
# job sekelas terakhir pada OLT yang sama: selama antrean bergerak,
# tenggat ikut bergerak; kunci macet tanpa progres apa pun tetap
# kedaluwarsa 30 menit sesudah progres terakhir.
#
# Progres hanya dihitung dari job CLI non-berkala yang SUKSES
# (putaran 26): job berkala menulis finished_at segar tiap menit
# (gagal terminal) atau tiap 15 menit (metrik sukses parsial walau
# CLI mati), dan selesainya job berkala bukan bukti sesi CLI pernah
# bebas. Tanpa saringan ini skenario kredensial salah sesudah
# rotasi tidak pernah kedaluwarsa dan job tulis berputar tanpa
# batas. Batas absolut 2 jam dari created_at adalah jaring
# terakhir untuk antrean non-berkala yang bergerak tanpa henti.
DEFER_MAX_AGE = timedelta(minutes=30)
DEFER_ABSOLUTE_MAX_AGE = timedelta(hours=2)

# Penanda "nilai polos tidak diteruskan" untuk _defer_expired dan
# _defer_periodic_behind_write (None adalah nilai sah: created_at
# tidak diketahui).
_PLAIN_UNSET = object()


async def _defer_periodic_behind_write(db, job, olt_id, job_id, claim_token,
                                       created_at=_PLAIN_UNSET, host=None, cli_port=None,
                                       snmp_port=None) -> bool:
    """Tunda sinkron berkala selagi job tulis operator berjalan di
    perangkat yang sama. True = job sudah ditunda/digagalkan,
    pemanggil berhenti.

    Beban CLI/SNMP sinkron memperlambat prompt OLT dan membuat aksi
    pengguna terasa lambat (kasus tr069_push 85 detik 2026-12-05:
    inform 5 detik, sisanya antre prompt di bawah beban
    sync_olt_metrics + metadata). Sinkron yang sudah berjalan tidak
    diinterupsi; yang baru mulai menunggu giliran berikutnya.
    `host` membuat probe melihat job tulis baris OLT saudara
    sehost juga: prompt yang diperebutkan adalah prompt perangkat
    fisik yang sama, bukan prompt per baris OLT.
    """
    write_id = await job_repo.active_write_job_id(
        db, olt_id, WRITE_CLI_JOBS, job_id, host=host,
        cli_port=cli_port, snmp_port=snmp_port)
    if write_id is None:
        # Aksi tulis langsung API memegang kunci sesi tulis CLI
        # tanpa baris job (putaran 80): probe job saja melewatkannya,
        # sehingga sinkron berkala bisa mulai di tengah aksi operator
        # itu dan memperlambat prompt perangkatnya, persis beban
        # yang penundaan ini ada untuk mencegah. Kunci tulis yang
        # terpegang siapa pun adalah bukti sesi config operator
        # sedang berjalan di perangkat ini. Probe yang gagal bukan
        # bukti kunci terpegang (pola _other_cli_activity): jawab
        # tidak terpegang supaya kegagalan DB tidak menunda sinkron
        # tanpa akhir.
        try:
            lock_held = await olt_write_lock_held(
                db, device_key(host, olt_id, cli_port, snmp_port))
        except Exception:
            lock_held = False
        if not lock_held:
            return False
    if await _defer_expired(db, job, WRITE_CLI_JOBS,
                            created_at=created_at, olt_id=olt_id,
                            job_id=job_id, host=host,
                            cli_port=cli_port, snmp_port=snmp_port):
        await _fail(db, job_id, DeferExpiredError(
            "Penundaan job melewati batas 30 menit; job tulis OLT ini tidak pernah selesai"),
            claim_token)
        return True
    log.info("OLT %s sedang menjalankan %s; sinkron %s ditunda",
             olt_id,
             f"job tulis {write_id}" if write_id is not None
             else "aksi tulis langsung (kunci sesi tulis terpegang)",
             job_id)
    await job_repo.requeue_unpenalized(
        db, job, busy_retry_delay(),
        "Menunggu job tulis operator selesai",
        started_at=claim_token)
    return True


async def _defer_expired(db, job, job_types, *, created_at=_PLAIN_UNSET,
                         olt_id=_PLAIN_UNSET, job_id=_PLAIN_UNSET,
                         host=None, cli_port=None,
                         snmp_port=None) -> bool:
    # Nilai polos (created_at/olt_id/job_id) wajib diteruskan jalur
    # galat sesudah rollback: rollback AsyncSession mengedaluarsakan
    # atribut ORM, dan membaca job.created_at sesudahnya meledakkan
    # MissingGreenlet di luar blok try probe di bawah — jalur
    # penolakan sesi berakhir sebagai galat task tak tertangkap,
    # job tertinggal running, lalu stale-release menghukumnya
    # WorkerDied alih-alih menundanya tanpa penalti (temuan putaran
    # 56). Tanpa nilai polos (pemanggil lama/tes) atribut dibaca
    # dari job seperti sebelumnya.
    created = getattr(job, "created_at", None) \
        if created_at is _PLAIN_UNSET else created_at
    if created is None:
        return False
    if created.tzinfo is None:
        created = created.replace(tzinfo=UTC)
    if datetime.now(UTC) - created > DEFER_ABSOLUTE_MAX_AGE:
        return True
    base = created
    if olt_id is _PLAIN_UNSET:
        olt_id = getattr(job, "olt_id", None)
    if job_id is _PLAIN_UNSET:
        job_id = getattr(job, "id", None)
    if olt_id is not None and job_types:
        try:
            # Progres antrean dihitung se-perangkat fisik: selesainya
            # job sekelas baris OLT saudara sehost membuktikan antrean
            # sesi perangkat yang sama bergerak, sama seperti probe
            # penundaan/penolakan sesi. Tanpa ini tenggat job baris
            # ini kedaluwarsa di tengah antrean saudara yang sehat.
            last = await db.scalar(
                select(func.max(Job.finished_at)).where(
                    job_repo.device_olt_condition(
                        olt_id, host, cli_port, snmp_port),
                    Job.job_type.in_(job_types),
                    Job.job_type.notin_(PERIODIC_SYNC_JOBS),
                    Job.status == "success",
                    Job.finished_at.is_not(None),
                    Job.id != job_id,
                )
            )
        except Exception:
            # Probe tenggat gagal (DB bermasalah) bukan bukti tenggat
            # lewat dan tidak boleh meledakkan jalur galat pemanggil:
            # jawab belum kedaluwarsa, _fail/_fail_fallback yang
            # menentukan hasil akhir job.
            log.warning("probe tenggat penundaan job %s gagal; "
                        "dianggap belum kedaluwarsa", job_id)
            return False
        if last is not None:
            if last.tzinfo is None:
                last = last.replace(tzinfo=UTC)
            base = max(base, last)
    return datetime.now(UTC) - base > DEFER_MAX_AGE

# Batas keras satu eksekusi job. Heartbeat membuat job yang menggantung
# (handler macet di luar transport, mis. loop parser atau query DB yang
# tidak pernah kembali) tidak pernah dianggap stale: locked_at-nya segar
# selamanya dan slot worker hilang permanen. Job sah terpanjang adalah
# sync_olt_metrics (terukur sekitar 150 detik di OLT produksi, tiap
# perintah CLI sendiri berbatas 120 detik), jadi 30 menit adalah margin
# besar di atasnya. Timeout dihitung kegagalan sungguhan dengan
# retry/backoff biasa; thread transport yang masih berjalan berhenti
# pada batas perintahnya sendiri dan sesi ditutup saat disconnect.
JOB_TIMEOUT_S = 1800.0

# Job yang HANYA pakai SNMP (lihat driver: fetch_onu_status/fetch_optical tidak membuka
# CLI). Job ini tidak perlu kunci CLI, jadi status/optical satu OLT boleh jalan bersamaan
# dengan job CLI OLT lain tanpa ikut mengantre.
SNMP_ONLY_JOBS = frozenset({"sync_onu_status", "sync_onu_metadata", "sync_onu_optical", "sample_onu_traffic"})

# Job ACS (TR-069 lewat NBI GenieACS): tidak menyentuh CLI OLT sama
# sekali, jadi tanpa slot sesi CLI, tanpa kunci tulis, dan tanpa
# penundaan penolakan sesi. Anti-numpuk per ONU tetap dijaga indeks
# uq_jobs_active_per_onu. tr069_push BUKAN di sini: ia job CLI tulis.
ACS_JOBS = frozenset({
    "tr069_reboot", "tr069_factory_reset", "tr069_refresh",
    "tr069_set_params", "tr069_delete_device",
})
# Kegagalan job ACS adalah bukti GenieACS/NBI tidak terjangkau, bukan
# bukti OLT tidak terjangkau: AcsError timeout tidak boleh menulis
# olt.status unreachable pada OLT yang CLI/SNMP-nya sehat.
NO_STATUS_MARK_JOBS = DIAGNOSTIC_JOBS | {"sample_onu_traffic", "sync_onu_optical"} | ACS_JOBS
# OLT sedang dipakai sesi CLI lain: bukan error, cuma antre. Coba lagi sebentar lagi.
CLI_BUSY_RETRY = timedelta(seconds=5)


def busy_retry_delay() -> timedelta:
    """Jeda antre ulang sesi sibuk, di-jitter 3-8 detik.

    Jeda tetap 5 detik membuat semua job yang tertunda karena sesi
    sibuk bangun pada detik yang sama dan bertabrakan lagi di sesi
    berikutnya; jitter menyebar percobaan ulangnya."""
    base = CLI_BUSY_RETRY.total_seconds()
    return timedelta(seconds=base - 2.0 + random.random() * 5.0)


# Kanal pg_notify untuk job pending baru (trigger di migrasi
# g4a5b6c7d8e9). Worker mendengarkannya supaya klaim job interaktif
# (klik Get Status dsb.) mulai dalam milidetik, bukan menunggu sisa
# jeda polling. Polling 1 detik tetap jalan sebagai cadangan penuh:
# listener mati tidak mengubah perilaku apa pun selain latensi.
JOB_NOTIFY_CHANNEL = "nexfiber_jobs"


def _wake_callback(wake: asyncio.Event):
    """Callback asyncpg add_listener: tandai ada job baru."""
    def _on_notify(*_args: object) -> None:
        wake.set()
    return _on_notify


async def _wait_wake(stop: asyncio.Event, wake: asyncio.Event, timeout: float) -> None:
    """Tunggu sampai ada job baru, perintah berhenti, atau timeout polling."""
    wake_task = asyncio.ensure_future(wake.wait())
    stop_task = asyncio.ensure_future(stop.wait())
    try:
        await asyncio.wait({wake_task, stop_task}, timeout=timeout,
                           return_when=asyncio.FIRST_COMPLETED)
    finally:
        wake_task.cancel()
        stop_task.cancel()
    # Notifikasi yang tiba selama fase klaim sudah terlihat di sini
    # (wait langsung kembali); membersihkannya sesudah wait aman karena
    # putaran berikutnya langsung mengklaim lagi.
    wake.clear()


async def _listen_job_notifications(wake: asyncio.Event, stop: asyncio.Event) -> None:
    """Dengarkan pg_notify job pending; sambung ulang bila putus.

    Satu koneksi pool dipegang selama listener hidup. Kegagalan apa pun
    hanya dicatat: polling cadangan tetap mengklaim job, jadi listener
    tidak pernah menjadi titik gagal tunggal antrean.
    """
    while not stop.is_set():
        try:
            async with engine.connect() as conn:
                raw = await conn.get_raw_connection()
                driver_conn = raw.driver_connection
                dead = asyncio.Event()
                callback = _wake_callback(wake)
                term_callback = lambda _c: dead.set()  # noqa: E731
                await driver_conn.add_listener(JOB_NOTIFY_CHANNEL, callback)
                driver_conn.add_termination_listener(term_callback)
                try:
                    stop_task = asyncio.ensure_future(stop.wait())
                    dead_task = asyncio.ensure_future(dead.wait())
                    try:
                        await asyncio.wait({stop_task, dead_task},
                                           return_when=asyncio.FIRST_COMPLETED)
                    finally:
                        stop_task.cancel()
                        dead_task.cancel()
                finally:
                    try:
                        await driver_conn.remove_listener(
                            JOB_NOTIFY_CHANNEL, callback)
                        driver_conn.remove_termination_listener(term_callback)
                    except Exception:
                        pass
        except Exception:
            log.warning("listener pg_notify job gagal; polling tetap jalan",
                        exc_info=True)
        if not stop.is_set():
            try:
                await asyncio.wait_for(stop.wait(), timeout=5.0)
            except TimeoutError:
                pass

# Job CLI yang MENGUBAH konfigurasi perangkat. Hanya job ini yang diserialkan
# per OLT (kunci advisory lintas proses): dua sesi config bersamaan bisa
# menyisipkan perintah yang saling bertabrakan. sync_speed_profiles TIDAK
# masuk daftar ini: handlernya hanya membaca profile perangkat (dua perintah
# show) dan menulis baris DB, jadi ia job baca paralel seperti sinkron lain.
# Job CLI baca-saja (sinkron
# inventaris/unconfigured, diagnostik, backup baca, test_connection) berjalan
# PARALEL tanpa batas sesi per OLT — keputusan pemilik 2026-12-02: "berjalan
# paralel, lalu kalau OLT menolak baru di tunda dulu sampai ada yang selesai"
# dan "jangan ada maksimal 3 sesi CLI per OLT, tapi maksimal sampai cli olt
# menolak". Jadi satu-satunya penunda sesi baca adalah penolakan perangkat
# itu sendiri (koneksi ditolak/reset, login gagal saat sesi lain aktif):
# job ditunda tanpa menghitung gagal; kegagalan koneksi saat tidak ada sesi
# lain aktif tetap kegagalan sungguhan. Batas efektif tinggal slot job
# worker (MAX_PARALLEL_JOBS). Hitungan sesi aktif dipertahankan hanya untuk
# membedakan penolakan karena sesi lain dari kegagalan sungguhan.
# Definisi tunggal di job_repo (dipakai juga gerbang hapus OLT).
WRITE_CLI_JOBS = job_repo.WRITE_JOB_TYPES

# Semua tipe job CLI (bukan SNMP-only): kelas progres untuk tenggat
# penundaan jalur penolakan sesi — selesainya job CLI mana pun pada
# OLT yang sama membuktikan antrean sesi bergerak.
CLI_JOB_TYPES = frozenset(set(HANDLERS) - SNMP_ONLY_JOBS - ACS_JOBS)

# Job sinkron berkala yang tick scheduler-nya adalah retry-nya: kegagalan
# job ini tidak di-retry antrean (tick berikutnya mengantrekan job segar).
# Daftar eksplisit, BUKAN awalan "sync_": sync_speed_profiles tidak punya
# tick scheduler (manual "Baca dari OLT" + tahap rantai onboarding), jadi
# kegagalan sesaatnya harus retry dengan backoff seperti job lain, bukan
# ditutup permanen pada percobaan pertama. sync_onu_optical masuk daftar
# karena siklus status 60 detik mengantrekannya ulang bila masih perlu
# dan siklus metrik 15 menit menutup optik yang sama.
PERIODIC_SYNC_JOBS = frozenset({
    "sync_onu_status", "sync_onu_metadata", "sync_onu_optical",
    "sync_olt_metrics", "sync_unconfigured",
})

_cli_sessions: dict[str, int] = {}

def _is_session_refusal(exc: Exception) -> bool:
    """Alias definisi bersama di core.exceptions (dipakai juga endpoint baca
    live)."""
    return is_session_refusal(exc)


def _acquire_cli_slot(dkey: str) -> None:
    """Catat satu sesi CLI aktif. Tidak ada batas per OLT: sesi dibuka
    sebanyak job paralel yang berjalan, perangkat yang menentukan batasnya
    lewat penolakan sesi.

    Sinkron tanpa kunci: badan fungsi tidak punya titik await, jadi
    tambah/kurang hitungan atomik terhadap event loop. Bentuk async
    berkunci sebelumnya bisa bocor satu hitungan permanen bila task
    dibatalkan (shutdown) selagi menunggu kunci di finally, dan
    hitungan bocor itu membuat _other_cli_activity menjawab True
    selamanya untuk OLT tersebut."""
    _cli_sessions[dkey] = _cli_sessions.get(dkey, 0) + 1


def _release_cli_slot(dkey: str) -> None:
    remaining = _cli_sessions.get(dkey, 1) - 1
    if remaining > 0:
        _cli_sessions[dkey] = remaining
    else:
        _cli_sessions.pop(dkey, None)


def _active_cli_sessions(dkey: str | None) -> int:
    """Sesi CLI yang sedang aktif untuk OLT ini (slot job penilai sudah
    dilepas di finally sebelum penilaian penolakan, jadi hitungan ini murni
    sesi milik job lain)."""
    if dkey is None:
        return 0
    return _cli_sessions.get(dkey, 0)


async def _other_cli_activity(db, olt_id: int | None, job_id: int,
                              dkey: str | None = None, host=None, cli_port=None,
                              snmp_port=None) -> bool:
    """Ada aktivitas CLI lain untuk OLT ini selain job penilai?

    Empat sumber, dari yang termurah: hitungan sesi proses ini, job CLI
    lain yang running di DB (worker lain), kunci sesi tulis advisory
    (aksi langsung proses API atau worker lain), dan pendaftaran sesi
    baca live proses API (cli_read_session). Tanpa sumber terakhir,
    batas sesi perangkat yang habis oleh bacaan live API (refresh-ip,
    tab Uplink) membuat penolakan sesi job worker dihitung kegagalan
    sungguhan alih-alih ditunda tanpa penalti (temuan putaran 56).
    Probe DB yang gagal menjawab False: kegagalan probe tidak boleh
    mengubah kegagalan sungguhan menjadi penundaan tanpa akhir."""
    if olt_id is None:
        return False
    # Kunci turunan dari host/port yang diteruskan pemanggil, bukan
    # selalu id: pemanggil yang membawa identitas perangkat tetapi
    # tidak membawa dkey harus tetap mengenai kunci advisory yang
    # sama dengan pendaftaran sesi baca/tulis perangkat itu.
    dkey = dkey or device_key(host, olt_id, cli_port, snmp_port)
    if _active_cli_sessions(dkey) > 0:
        return True
    try:
        # Job ACS tidak memakai sesi CLI OLT: mengecualikannya
        # mencegah job ACS yang sedang jalan membuat penolakan sesi
        # CLI tampak disebabkan sesi lain (putaran 44 C-P6).
        # host: job CLI baris OLT saudara sehost di worker lain juga
        # memakai sesi perangkat fisik yang sama; tanpa itu penolakan
        # sesi karenanya dihitung kegagalan sungguhan.
        if await job_repo.exists_other_running_job(
                db, olt_id, job_id, tuple(SNMP_ONLY_JOBS | ACS_JOBS),
                host=host, cli_port=cli_port, snmp_port=snmp_port):
            return True
        if await olt_write_lock_held(db, dkey):
            return True
        return await cli_read_lock_held(db, dkey)
    except Exception:
        log.warning("probe aktivitas CLI OLT %s gagal; dianggap tidak ada sesi lain",
                    olt_id)
        return False

def _concurrency() -> int:
    """Berapa job paralel per proses worker.

    Pool nyata 20+10 (core/db.py). Tiap job memegang koneksi sesi +
    sampai satu koneksi kunci CLI, ditambah heartbeat, listener, dan
    scheduler: batas 8 menyisakan ruang untuk API/scheduler/heartbeat
    (K10). Env di atas itu dijepit, bukan dihormati membabi buta."""
    try:
        value = int(os.environ.get("NEXFIBER_WORKER_CONCURRENCY", "8"))
    except ValueError:
        value = 8
    return max(1, min(value, 8))

MAX_PARALLEL_JOBS = _concurrency()
_slots = asyncio.Semaphore(MAX_PARALLEL_JOBS)

async def claim_one() -> tuple[int, int | None, datetime | None] | None:
    async with SessionLocal() as db:
        job = await job_repo.claim_next(db, WORKER_NAME)
        await db.commit()
        # started_at klaim INI diteruskan ke run_job sebagai token fencing:
        # membaca ulang token dari baris saat eksekusi mulai membuat
        # eksekusi zombie mengadopsi token klaim baru dan menjalankan
        # handler bersamaan dengan klaim baru (perintah CLI tulis dobel).
        return (job.id, job.olt_id, job.started_at) if job else None

_TOKEN_UNSET = object()

async def run_job(job_id: int, olt_id: int | None,
                  claim_token=_TOKEN_UNSET) -> None:
    """Whole body guarded: one bad job/OLT marks that job failed, never kills the worker.

    `claim_token` wajib dari claim_one pada jalur produksi (loop worker
    selalu meneruskannya). Nilai sentinel hanya untuk pemanggil langsung
    lama (tes): token diambil dari baris saat itu, tanpa jaminan fencing
    zombie — jalur produksi tidak pernah memakai sentinel.
    """
    async with _slots, SessionLocal() as db:
        job = None
        # Nilai polos untuk jalur galat/finally: sesudah flush handler
        # gagal atau task dibatalkan di tengah flush, sesi berada dalam
        # keadaan "transaction rolled back" dan membaca atribut ORM
        # kedaluwarsa (job.job_type, olt.id) meledakkan
        # PendingRollbackError yang menggantikan galat aslinya dan
        # melewati pencatatan kegagalan (terbukti di journal worker
        # 2026-12-04 22:14). Jalur galat hanya memakai tangkapan ini.
        job_type: str | None = None
        job_created_at = None
        # Identitas perangkat polos untuk jalur galat: rollback di
        # blok except mengedaluarsakan atribut olt, jadi membaca
        # olt.host/port di sana meledakkan MissingGreenlet dan
        # jalur penundaan penolakan sesi tidak pernah tercapai
        # (kelas bug yang sama dengan temuan putaran 56 pada
        # _defer_expired; putaran 60 memperkenalkan lagi lewat
        # device_key(getattr(olt, ...)) di blok except). Nilai
        # ditangkap sesudah recheck OLT, sebelum handler jalan.
        olt_host = None
        olt_cli_port = None
        olt_snmp_port = None
        # Heartbeat klaim mulai SEGERA sesudah fencing lolos, sebelum
        # recheck: lock_olt recheck menunggu FOR UPDATE tanpa batas,
        # dan tanpa heartbeat masa tunggu itu membuat job running
        # tampak mati bagi stale-release (temuan putaran 56).
        # _execute_with_heartbeat menjalankan loopnya sendiri selama
        # handler; dua loop yang sama-sama bersyarat token tidak
        # saling mengganggu.
        hb_stop: asyncio.Event | None = None
        hb_task: asyncio.Task | None = None
        # Konteks kunci tulis per ONU yang dibuka manual (bukan
        # `async with`): cabang eksekusi di bawah kembali dari
        # banyak titik, jadi penutupnya wajib di finally run_job.
        onu_lock_cm = None
        try:
            job = await db.get(Job, job_id)
            if job is None:
                return
            job_type = job.job_type
            job_created_at = getattr(job, "created_at", None)
            if claim_token is _TOKEN_UNSET:
                claim_token = job.started_at
            # Recheck status saat eksekusi dimulai: job yang sudah dibatalkan
            # sebelum eksekusi (mis. OLT dihapus/dinonaktifkan setelah antre)
            # tidak boleh dieksekusi — batalkan diam-diam, bukan gagal.
            if job.status == "cancelled":
                return
            # Fencing klaim: baris harus masih running pada klaim yang
            # sama persis dengan yang diambil claim_one. Token berbeda
            # berarti klaim ini sudah di-stale-release dan diklaim ulang:
            # eksekusi ini zombie dan tidak boleh menyentuh handler
            # maupun baris job sama sekali.
            if job.status != "running" or job.started_at != claim_token:
                log.info("job %s klaim sudah berpindah; eksekusi zombie dilewati", job_id)
                return
            hb_stop = asyncio.Event()
            hb_task = asyncio.create_task(
                _heartbeat_loop(job_id, hb_stop, claim_token))
            # Kunci baris OLT saat recheck (K2): nonaktifkan/hapus
            # memegang kunci yang sama sebelum menghitung job running,
            # jadi handler tidak pernah mulai sesudah nonaktifkan
            # commit. Kunci lepas pada commit pertama handler; sesudah
            # itu job running menahan nonaktifkan lewat hitungan.
            olt = await olt_repo.lock_olt(db, olt_id) if olt_id else None
            if olt is None:
                raise NotFoundError(f"Job {job_id} has no valid olt_id")
            # Fencing dicek ulang sesudah kunci diperoleh: masa tunggu
            # FOR UPDATE bisa melewati ambang stale bila heartbeat
            # sendiri ikut gagal (DB stall), dan klaim yang sudah
            # berpindah tidak boleh menjalankan handler bersamaan
            # klaim penggantinya.
            job = await db.get(Job, job_id, populate_existing=True)
            if (job is None or job.status != "running"
                    or job.started_at != claim_token):
                await db.rollback()
                log.info("job %s klaim berpindah selagi menunggu kunci "
                         "OLT; eksekusi zombie dilewati", job_id)
                return
            # OLT deleted/nonaktif: job pending yang terlanjur terklaim dibatalkan,
            # bukan gagal — dan job yang sudah running tidak dihentikan paksa di
            # tengah perintah CLI (tidak ada cancellation token); yang bisa
            # dihentikan hanyalah job yang belum mulai dieksekusi.
            if olt.deleted_at is not None or not olt.is_active:
                await job_repo.cancel_claimed(
                    db, job,
                    "Dibatalkan: OLT dihapus/dinonaktifkan sebelum eksekusi",
                    started_at=claim_token)
                return
            # Validasi ulang cakupan pembuat job: antrean bisa menunggu
            # lama, dan dalam jeda itu pembuatnya bisa dinonaktifkan,
            # dihapus, atau kehilangan OLT ini (transfer pemilik, akses
            # dicabut). Job pengguna yang cakupannya sudah tidak berlaku
            # dibatalkan, bukan dieksekusi dengan wewenang sistem.
            # Job sistem terjadwal (created_by kosong) tidak terpengaruh.
            if job.created_by is not None:
                creator = await db.get(User, job.created_by)
                scope = scope_olt_ids(creator) if creator is not None else None
                in_scope = (
                    creator is not None
                    and creator.deleted_at is None
                    and creator.is_active is True
                    and (scope is None
                         or await db.scalar(select(Olt.id).where(
                             Olt.id == olt.id, Olt.id.in_(scope))) is not None)
                )
                if not in_scope:
                    await job_repo.cancel_claimed(
                        db, job,
                        "Dibatalkan: pembuat job tidak lagi berwenang atas OLT ini",
                        started_at=claim_token)
                    return
            # Pasangan (onu_id, olt_id) diperiksa ulang di worker:
            # enqueue pusat menolak pasangan yang tidak cocok, tetapi
            # job lama yang antre sebelum cek itu ada (atau baris job
            # yang ditulis jalur lain) tetap tidak boleh dieksekusi —
            # driver dibangun dari olt job ini sedangkan handler
            # membaca posisi dari baris ONU, jadi pasangan keliru
            # mengirim perintah CLI ke OLT fisik yang salah.
            # ValidationAppError permanen: retry tidak mengubah
            # kepemilikan ONU.
            job_onu_id = getattr(job, "onu_id", None)
            if job_onu_id is not None:
                onu = await db.get(Onu, job_onu_id)
                if onu is None:
                    raise NotFoundError(f"ONU {job_onu_id} tidak ditemukan")
                if onu.olt_id != olt.id:
                    raise ValidationAppError(
                        f"ONU {job_onu_id} milik OLT {onu.olt_id}, "
                        f"bukan OLT {olt.id}")
            # Kunci baris OLT dari recheck dilepas SEKARANG (putaran 20):
            # sebelumnya kunci FOR UPDATE baru lepas pada commit pertama
            # handler, jadi handler panjang (backup sampai 240 detik)
            # menahan enqueue operator dan job baca paralel kedua di
            # recheck. Sesudah titik ini status job sudah running sejak
            # klaim, dan nonaktifkan/hapus menghitung job running
            # sesudah mengambil kunci yang sama, jadi handler tidak
            # pernah mulai sesudah nonaktifkan commit. Objek tetap
            # valid (expire_on_commit=False).
            await db.commit()
            # Kunci sesi berbasis host perangkat: dua baris OLT yang
            # menunjuk perangkat fisik sama berbagi satu kunci.
            # Identitas perangkat ditangkap sebagai nilai polos di
            # sini juga: blok except sesudah rollback tidak boleh
            # membaca atribut olt lagi (lihat tangkapan di atas).
            olt_host = getattr(olt, "host", None)
            olt_cli_port = getattr(olt, "cli_port", None)
            olt_snmp_port = getattr(olt, "snmp_port", None)
            dkey = device_key(olt_host, olt_id, olt_cli_port, olt_snmp_port)
            # Satu ONU hanya boleh diubah satu job pada satu waktu,
            # lintas kanal: kunci tulis CLI menserialkan job CLI per
            # perangkat, tetapi job ACS berjalan tanpa kunci, jadi
            # set-params ACS bisa menyisip di tengah job tulis CLI
            # ONU yang sama (mis. onu_mode OMCI dan wan_mode ACS
            # mengubah WAN yang sama bersamaan; tulisan DB keduanya
            # balapan dan keadaan akhir perangkat campuran). Indeks
            # partial unique per ONU hanya mencegah tipe yang sama.
            # Kunci dipegang selama handler berjalan; yang tidak
            # dapat kunci ditunda tanpa penalti seperti kunci tulis
            # CLI, dengan batas kedaluwarsa penundaan yang sama.
            if job_type in job_repo.DEVICE_WRITE_JOB_TYPES \
                    and job_onu_id is not None:
                onu_lock_cm = onu_write_lock(job_onu_id)
                if not await onu_lock_cm.__aenter__():
                    if await _defer_expired(
                            db, job, job_repo.DEVICE_WRITE_JOB_TYPES,
                            created_at=job_created_at,
                            olt_id=olt_id, job_id=job_id,
                            host=olt_host, cli_port=olt_cli_port,
                            snmp_port=olt_snmp_port):
                        await _fail(db, job_id, DeferExpiredError(
                            "Penundaan job melewati batas 30 menit; "
                            "aksi tulis perangkat ONU ini tidak pernah bebas"),
                            claim_token)
                        return
                    log.info("ONU %s sedang diubah job tulis lain; "
                             "job %s diantre ulang", job_onu_id, job_id)
                    await job_repo.requeue_unpenalized(
                        db, job, busy_retry_delay(),
                        "Menunggu aksi tulis perangkat ONU ini selesai",
                        started_at=claim_token)
                    return
            # Sampler trafik ikut ditunda di belakang job tulis
            # operator seperti sinkron berkala lain (keputusan
            # 2026-12-05: beban sinkron tidak memperlambat aksi
            # operator), tetapi semantik retry-nya tidak berubah:
            # ia bukan anggota PERIODIC_SYNC_JOBS, jadi kegagalan
            # sesaatnya tetap retry dengan backoff, bukan terminal
            # per tick.
            if (job.job_type in PERIODIC_SYNC_JOBS
                    or job.job_type == "sample_onu_traffic") \
                    and await _defer_periodic_behind_write(
                    db, job, olt_id, job_id, claim_token,
                    created_at=job_created_at,
                    host=olt_host,
                    cli_port=olt_cli_port,
                    snmp_port=olt_snmp_port):
                return
            if job.job_type in ACS_JOBS:
                # ACS/NBI murni: jalan langsung tanpa slot/lock CLI.
                await _execute_with_heartbeat(db, job, olt, claim_token)
                return
            if job.job_type in SNMP_ONLY_JOBS:
                # SNMP-only tidak pakai kunci CLI, tapi walk antar
                # tipe untuk perangkat yang sama tidak boleh double-run:
                # kunci memori menserialkan satu proses, kunci advisory
                # Postgres menserialkan antar proses (indeks partial
                # unique hanya per tipe). Bila salah satu terpegang,
                # antre ulang tanpa dihitung gagal.
                async def _defer_snmp_busy() -> None:
                    if await _defer_expired(
                            db, job, SNMP_ONLY_JOBS,
                            created_at=job_created_at,
                            olt_id=olt_id, job_id=job_id,
                            host=olt_host, cli_port=olt_cli_port,
                            snmp_port=olt_snmp_port):
                        await _fail(db, job_id, DeferExpiredError(
                            "Penundaan job melewati batas 30 menit; "
                            "sinkron SNMP OLT ini tidak pernah bebas"),
                            claim_token)
                        return
                    await job_repo.requeue_unpenalized(
                        db, job, busy_retry_delay(),
                        "Sinkron SNMP OLT ini sedang berjalan",
                        started_at=claim_token)

                lock = snmp_lock_for(dkey)
                if lock.locked():
                    await _defer_snmp_busy()
                    return
                async with snmp_device_lock(dkey) as snmp_got:
                    if not snmp_got:
                        await _defer_snmp_busy()
                        return
                    # Kunci memori diambil di dalam
                    # _execute_with_heartbeat: balapan dua klaim yang
                    # sama-sama melihat kunci bebas membuat yang
                    # kedua menunggu di dalam masa heartbeat, bukan
                    # tanpa heartbeat (lihat docstring fungsi itu).
                    # Kunci advisory sudah dipegang selama masa itu,
                    # jadi proses lain melihat perangkat sibuk.
                    await _execute_with_heartbeat(db, job, olt, claim_token,
                                                  lock=lock)
                return
            # Job CLI: baca berjalan paralel tanpa batas sesi per OLT (perangkat
            # yang menentukan batasnya lewat penolakan sesi); tulis diserialkan
            # kunci advisory lintas proses (satu sesi config aktif).
            _acquire_cli_slot(dkey)
            try:
                if job.job_type in WRITE_CLI_JOBS:
                    async with olt_cli_lock(dkey) as acquired:
                        if not acquired:
                            if await _defer_expired(
                                    db, job, WRITE_CLI_JOBS,
                                    created_at=job_created_at,
                                    olt_id=olt_id, job_id=job_id,
                                    host=olt_host,
                                    cli_port=olt_cli_port,
                                    snmp_port=olt_snmp_port):
                                await _fail(db, job_id, DeferExpiredError(
                                    "Penundaan job melewati batas 30 menit; "
                                    "sesi tulis CLI OLT ini tidak pernah bebas"),
                                    claim_token)
                                return
                            log.info("OLT %s sedang dipakai sesi tulis CLI lain; job %s diantre ulang",
                                     olt_id, job_id)
                            await job_repo.requeue_unpenalized(
                                db, job, busy_retry_delay(), "Menunggu sesi CLI OLT yang sedang dipakai",
                                started_at=claim_token
                            )
                            return
                        await _execute_with_heartbeat(db, job, olt, claim_token)
                else:
                    await _execute_with_heartbeat(db, job, olt, claim_token)
            finally:
                # Sinkron dan memakai olt_id tangkapan parameter:
                # pelepasan tidak boleh bergantung pada atribut ORM
                # atau titik await, keduanya bisa gagal tepat pada
                # jalur pembatalan/flush-gagal yang paling membutuhkan
                # pelepasan ini.
                _release_cli_slot(dkey)
        except Exception as exc:
            # Rollback DULU tanpa syarat, sebelum membaca atribut atau
            # menjalankan query apa pun: sesudah flush handler gagal,
            # sesi menolak query dan muat atribut kedaluwarsa dengan
            # PendingRollbackError, dan galat kedua itu sebelumnya
            # bisa menggantikan galat asli serta melewati _fail.
            # Rollback juga membuang tulisan parsial handler supaya
            # tidak ikut commit oleh requeue/_fail. Best-effort: bila
            # rollback sendiri gagal (DB putus), _fail mencoba lagi
            # dan _fail_fallback memakai sesi segar.
            try:
                await db.rollback()
            except Exception:
                pass
            if isinstance(exc, OltDeletedDuringJob):
                # Hapus OLT membatalkan job baca ini dan fase tulis
                # handler berhenti di kunci fase: bukan kegagalan,
                # job sudah cancelled oleh delete_olt.
                log.info("job %s berhenti: OLT terhapus selagi berjalan",
                         job_id)
                return
            # OLT menolak sesi baru selagi sesi lain aktif: tunda sampai ada
            # yang selesai, bukan gagal (keputusan pemilik 2026-12-02).
            # Tanpa sesi lain aktif, kegagalan yang sama adalah
            # kegagalan sungguhan dan jatuh ke _fail seperti biasa.
            if (job is not None and job_type not in SNMP_ONLY_JOBS
                    and job_type not in ACS_JOBS
                    and _is_session_refusal(exc)
                    and not await _defer_expired(
                        db, job, CLI_JOB_TYPES,
                        created_at=job_created_at, olt_id=olt_id,
                        job_id=job_id, host=olt_host,
                        cli_port=olt_cli_port,
                        snmp_port=olt_snmp_port)
                    and await _other_cli_activity(
                        db, olt_id, job_id,
                        device_key(olt_host, olt_id, olt_cli_port, olt_snmp_port),
                        host=olt_host,
                        cli_port=olt_cli_port,
                        snmp_port=olt_snmp_port)):
                job = await db.get(Job, job_id, populate_existing=True)
                if job is not None and job.status == "running":
                    log.info("OLT %s menolak sesi CLI job %s; ditunda sampai sesi lain selesai",
                             olt_id, job_id)
                    await job_repo.requeue_unpenalized(
                        db, job, busy_retry_delay(),
                        "OLT menolak sesi CLI baru; ditunda sampai sesi lain selesai",
                        started_at=claim_token)
                    return
            log.warning("job %s (%s) failed: %s", job_id,
                        job_type if job_type is not None else "?", exc)
            try:
                await _fail(db, job_id, exc, claim_token)
            except Exception:
                # Pencatatan kegagalan sendiri gagal (mis. DB putus di
                # tengah mark_failed): tanpa jalur cadangan, galat ini
                # lolos dari run_job sebagai exception task yang tidak
                # pernah diambil dan job menggantung running sampai
                # stale-release 15 menit. Coba sekali lagi lewat sesi
                # segar; bila itu pun gagal, stale-release tetap jaring
                # terakhirnya.
                log.exception("job %s: pencatatan kegagalan gagal; "
                              "mencoba sesi segar", job_id)
                await _fail_fallback(job_id, exc, claim_token)
        finally:
            if onu_lock_cm is not None:
                # Lepas kunci tulis ONU sebelum heartbeat berhenti:
                # job berikutnya untuk ONU ini boleh mulai begitu
                # handler job ini selesai. Kegagalan melepas tidak
                # boleh menggantikan hasil job (koneksi kunci
                # di-invalidate di dalam konteksnya bila unlock
                # gagal); di sini cukup ditelan sesudah tercatat.
                try:
                    await onu_lock_cm.__aexit__(None, None, None)
                except Exception:
                    log.warning("kunci tulis ONU job %s gagal dilepas",
                                job_id, exc_info=True)
            if hb_task is not None and hb_stop is not None:
                await _stop_heartbeat(hb_stop, hb_task, job_id)


async def _fail_fallback(job_id: int, exc: Exception, claim_token=None) -> None:
    """Tandai job gagal lewat sesi segar sesudah _fail gagal mencatat.

    Fencing yang sama seperti _fail: hanya klaim yang masih running pada
    token ini yang ditandai; klaim yang sudah berpindah atau sudah
    tercatat (status bukan running) dilewati. Hasil kegagalannya
    dihitung _apply_failure_outcome yang sama dengan _fail (permanen
    vs retry, pesan per constraint, penanda replace/OLT): cabang
    status-masih-running di sini membuktikan transaksi _fail tidak
    commit (mark_failed meng-commit penanda dan baris job atomik, jadi
    commit yang berhasil mengubah status keluar dari running), sehingga
    menulis penanda yang sama di sesi segar tidak menggandakan apa pun.
    Bentuk lama yang menyalin sebagian aturan _fail membuat
    test_connection yang ditolak perangkat menjadi permanen pada
    percobaan pertama, IntegrityError di-retry mengulang operasi
    perangkat, dan pesan operator CommandValidationError berubah
    menjadi pesan internal generik — persis pada jalur yang hanya
    jalan saat DB sedang bermasalah."""
    try:
        async with SessionLocal() as db:
            job = await db.get(Job, job_id, populate_existing=True)
            if job is None or job.status != "running":
                return
            if claim_token is not None and job.started_at != claim_token:
                return
            message = await _apply_failure_outcome(db, job, exc)
            await job_repo.mark_failed(
                db, job, message,
                type(exc).__name__[:50], started_at=claim_token)
    except Exception:
        log.exception("job %s: pencatatan kegagalan cadangan juga gagal; "
                      "stale-release akan memulihkan", job_id)

async def _heartbeat_loop(job_id: int, stop: asyncio.Event,
                          claim_token=None) -> None:
    """Refresh locked_at job yang sedang berjalan dari sesi TERPISAH (commit sendiri):
    refresh di sesi eksekusi tidak terlihat proses lain karena transaksinya belum
    commit, jadi heartbeat harus lewat sesi baru — kalau tidak, stale-release tetap
    mengira job mati dan me-requeue job yang masih hidup."""
    while not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), JOB_HEARTBEAT_INTERVAL_S)
        except TimeoutError:
            pass
        if stop.is_set():
            break
        try:
            async with SessionLocal() as sdb:
                await job_repo.refresh_lock(sdb, job_id, started_at=claim_token)
                await sdb.commit()
        except Exception:
            log.warning("heartbeat job %s gagal", job_id)

# Batas berhenti heartbeat sesudah eksekusi selesai: heartbeat yang
# macet di refresh DB (DB stall, pool habis) tidak boleh menggantung
# penyelesaian job, slot worker, dan kunci tulis CLI yang dipegang
# run_job di luar fungsi ini. Sesudah batas pertama heartbeat
# dibatalkan; sesudah batas kedua ia ditinggalkan (task-nya tetap
# tercatat lewat _job_done_callback jalur task job, dan refresh
# berikutnya tidak ada karena loop-nya sudah dibatalkan).
HEARTBEAT_STOP_TIMEOUT_S = 5.0
HEARTBEAT_REAP_TIMEOUT_S = 2.0


async def _execute_with_heartbeat(db, job: Job, olt: Olt, claim_token=None,
                                  lock: asyncio.Lock | None = None) -> None:
    """Eksekusi handler dengan heartbeat klaim dan batas keras job.

    `lock` (kunci SNMP per OLT) diambil DI DALAM masa heartbeat:
    sebelumnya kunci diambil sebelum heartbeat mulai, sehingga job
    yang menunggu kunci di belakang job SNMP panjang tidak pernah
    menyegarkan locked_at dan stale-release me-requeue-nya selagi
    eksekusi pertamanya masih menunggu; eksekusi zombie itu lalu
    menjalankan handler bersamaan dengan klaim penggantinya.
    Batas keras job menutupi masa tunggu kunci + eksekusi."""
    stop = asyncio.Event()
    hb = asyncio.create_task(_heartbeat_loop(job.id, stop, claim_token))

    async def _run() -> None:
        if lock is None:
            await _execute(db, job, olt, claim_token)
        else:
            async with lock:
                await _execute(db, job, olt, claim_token)

    try:
        await asyncio.wait_for(_run(), timeout=JOB_TIMEOUT_S)
    except TimeoutError:
        # Batas keras worker: sebabnya batas waktu job, bukan bug
        # internal. Pesan eksplisit ini yang disimpan _fail;
        # error_code tetap TimeoutError.
        raise TimeoutError(
            f"Job dihentikan batas waktu {int(JOB_TIMEOUT_S // 60)} menit")
    finally:
        await _stop_heartbeat(stop, hb, job.id)


async def _stop_heartbeat(stop: asyncio.Event, hb: asyncio.Task,
                          job_id: int) -> None:
    """Hentikan loop heartbeat berbatas; aman dipanggil dua kali
    (task yang sudah selesai langsung lolos)."""
    stop.set()
    done, _pending = await asyncio.wait(
        {hb}, timeout=HEARTBEAT_STOP_TIMEOUT_S)
    if not done:
        hb.cancel()
        await asyncio.wait({hb}, timeout=HEARTBEAT_REAP_TIMEOUT_S)
    if hb.done() and not hb.cancelled():
        exc = hb.exception()
        if exc is not None:
            log.warning("heartbeat job %s berakhir dengan galat: %s",
                        job_id, exc)

async def _execute(db, job: Job, olt: Olt, claim_token=None) -> None:
    # Job ACS tidak menyentuh OLT: membangun driver mendekripsi
    # kredensial OLT dan menggagalkan job ACS sehat bila ciphertext
    # rusak atau vendor tanpa driver. Driver hanya untuk job CLI/SNMP.
    driver = None if job.job_type in ACS_JOBS else build_driver(olt)
    result = await HANDLERS[job.job_type](db, job, olt, driver)
    if not await job_repo.mark_success(db, job, result, started_at=claim_token):
        # Klaim sudah berpindah (stale-release + klaim ulang) selagi handler
        # berjalan: hasil eksekusi ini dibuang, klaim baru yang menentukan
        # hasil akhir job. Tulisan handler sudah di-rollback mark_success.
        log.warning("job %s selesai sesudah klaim berpindah; hasil dibuang", job.id)

async def _fail(db, job_id: int, exc: Exception, claim_token=None) -> None:
    await db.rollback()
    job = await db.get(Job, job_id, populate_existing=True)
    if job is not None and claim_token is not None and (
            job.status != "running" or job.started_at != claim_token):
        # Eksekusi zombie: job sudah di-requeue/diklaim ulang. Kegagalan
        # eksekusi lama tidak boleh menandai klaim baru gagal, mengantrekan
        # ulang, atau menulis status OLT unreachable atas namanya.
        log.warning("job %s gagal sesudah klaim berpindah; kegagalan dibuang: %s",
                    job_id, exc)
        return
    if job is None:
        # Baris job hilang (mis. dibersihkan housekeeping di tengah
        # jalan): tidak ada yang bisa ditandai, dan meledak di sini
        # hanya menyembunyikan galat aslinya.
        log.warning("job %s tidak ditemukan saat mencatat kegagalan: %s", job_id, exc)
        return
    message = await _apply_failure_outcome(db, job, exc)
    await job_repo.mark_failed(db, job, message, type(exc).__name__[:50],
                               started_at=claim_token)


async def _apply_failure_outcome(db, job: Job, exc: Exception) -> str:
    """Terapkan hasil kegagalan job dan kembalikan pesan yang disimpan.

    Satu-satunya tempat aturan permanen-vs-retry, pesan per constraint,
    penanda replace yang konflik unik, dan penanda status OLT dihitung:
    dipakai _fail dan _fail_fallback supaya jalur cadangan tidak
    menyimpang dari jalur utama (DRY). Penanda ditulis ke sesi
    pemanggil dan ikut commit/rollback bersama mark_failed sesudahnya,
    jadi pemanggil wajib memanggil mark_failed tepat sesudah ini."""
    # Job sinkron berkala tidak retry: tick scheduler berikutnya adalah
    # retry-nya, dan anti-tumpuk menahan tick baru selagi retry pending.
    # Hanya PERIODIC_SYNC_JOBS yang begitu; sync_speed_profiles (manual +
    # rantai onboarding, tanpa tick) retry dengan backoff biasa.
    # test_connection yang gagal kedua protokol bisa sesaat (R5):
    # retry dengan backoff, bukan permanen pada percobaan pertama.
    permanent = isinstance(exc, PERMANENT_ERRORS) and not (
        job.job_type == "test_connection"
        and isinstance(exc, CommandRejectedError))
    if job.job_type in PERIODIC_SYNC_JOBS or permanent:
        job.attempts = job.max_attempts
    # Pelanggaran unik identitas (K4/D10) deterministik: retry hanya
    # mengulang operasi perangkat untuk konflik yang tidak berubah.
    # Tutup permanen dengan pesan per constraint; khusus replace,
    # perangkat mungkin sudah memegang serial baru sementara DB
    # serial lama, jadi baris ditandai failed + needs_sync dan
    # last_sync_at dikosongkan supaya auto-hapus sinkron tidak
    # membuang baris pelanggan sebelum operator memutuskan.
    unique_conflict_message = None
    if isinstance(exc, IntegrityError):
        # Semua IntegrityError deterministik (unik, FK, CHECK): retry
        # hanya mengulang operasi perangkat untuk konflik DB yang tidak
        # berubah. Pesan per constraint hanya untuk pelanggaran unik.
        job.attempts = job.max_attempts
    if isinstance(exc, IntegrityError) and is_unique_violation(exc):
        constraint = integrity_constraint(exc) or ""
        unique_conflict_message = {
            "uq_onu_olt_serial": "Nomor seri sudah dipakai ONU lain di OLT ini",
            "uq_onu_ponport_index": "ONU ID sudah dipakai di PON ini",
            "uq_onus_customer_id_active": "ID pelanggan sudah dipakai ONU lain",
            "uq_onu_splitter_port": "Port splitter sudah dipakai ONU lain",
        }.get(constraint, "Data bentrok dengan baris yang sudah ada")
        if job.job_type == "replace_onu" and job.onu_id:
            onu = await db.get(Onu, job.onu_id, populate_existing=True)
            if onu is not None and onu.deleted_at is None:
                onu.config_state = "failed"
                onu.last_sync_at = None
                await log_activity(
                    db, action="onu.replace.conflict", entity_type="onu",
                    entity_id=str(onu.id), success=False,
                    user_id=job.created_by, job_id=job.id,
                    olt_id=job.olt_id, onu_id=onu.id,
                    after={"reason": "konflik unik saat commit replace",
                           "needs_sync": True, "constraint": constraint})
    # Status OLT hanya ditulis untuk kegagalan konektivitas yang sesungguhnya, dan
    # TIDAK PERNAH dari job diagnostik baca-saja: satu perintah ditolak / validasi
    # gagal / diagnostik timeout bukan bukti OLT tidak terjangkau, dan sebelumnya
    # justru itulah yang membuat OLT sehat mendadak "unreachable" di UI.
    _msg = str(exc).lower()
    _timeout_markers = ("timeout", "timed out", "no snmp response",
                        "tidak menjawab", "connection refused",
                        "gagal terhubung")
    connectivity_proof = (
        isinstance(exc, CONNECTION_ERRORS)
        or (isinstance(exc, DriverError) and job.job_type in STATUS_OWNER_JOBS)
        or (isinstance(exc, DriverError)
            and any(m in _msg for m in _timeout_markers))
    )
    if (job.olt_id and job.job_type not in NO_STATUS_MARK_JOBS
            and connectivity_proof
            and not isinstance(exc, PERMANENT_ERRORS)):
        olt = await db.get(Olt, job.olt_id, populate_existing=True)
        if olt is not None:
            olt.status = "unreachable"
            olt.last_error = str(exc)[:500]
    if (job.olt_id and job.job_type == "test_connection"
            and isinstance(exc, CommandRejectedError)):
        # Handler test_connection menulis unreachable + last_error SEBELUM
        # raise CommandRejectedError (kedua protokol gagal), tetapi _fail
        # melakukan rollback dulu — penanda itu hilang dan job tercatat
        # failed sementara status OLT di DB tetap nilai lama (temuan
        # putaran sebelumnya). Tulis ulang penanda di sini, tepat sebelum
        # mark_failed meng-commit, supaya penanda tidak hilang lagi.
        # Hanya CommandRejectedError handler yang berarti "kedua protokol
        # gagal": galat tak terduga (bug pemrograman, galat DB) pada job
        # test_connection bukan bukti OLT tidak terjangkau, dan str(exc)
        # galat semacam itu tidak boleh bocor ke last_error yang tampil
        # di UI. Galat koneksi sungguhan (DriverError/Timeout) sudah
        # ditandai cabang CONNECTION_ERRORS di atas.
        olt = await db.get(Olt, job.olt_id, populate_existing=True)
        if olt is not None:
            olt.status = "unreachable"
            olt.last_error = str(exc)[:500]
    # error_message tampil ke semua user dalam cakupan lewat JobOut: galat
    # domain (AppError) pesannya memang untuk operator, tetapi bug
    # pemrograman bisa memuat detail internal pada str(exc). Detail lengkap
    # cukup di log server; yang disimpan pesan generik + nama tipe.
    if unique_conflict_message is not None:
        message = unique_conflict_message
    elif isinstance(exc, TimeoutError) and str(exc):
        # TimeoutError berbunyi dari batas keras worker: sebabnya
        # batas waktu, bukan bug internal generik.
        message = str(exc)
    elif isinstance(exc, (AppError, CommandValidationError)):
        message = str(exc) or type(exc).__name__
    else:
        log.exception("job %s (%s) gagal karena galat tak terduga",
                      job.id, job.job_type)
        message = "Kesalahan internal saat menjalankan job"
    return message

async def release_stale() -> None:
    async with SessionLocal() as db:
        released = await job_repo.release_stale_locks(db, STALE_AFTER)
        if released:
            log.warning("requeued %s stale job(s)", released)

async def heartbeat() -> None:
    """Read by GET /api/system/status (PRD 3.4: worker aktif bila < 2 menit)."""
    value = {"at": datetime.now(UTC).isoformat(), "worker": WORKER_NAME}
    stmt = insert(Setting).values(key="worker_heartbeat", value=value)
    stmt = stmt.on_conflict_do_update(
        index_elements=[Setting.key], set_={"value": value, "updated_at": datetime.now(UTC)}
    )
    async with SessionLocal() as db:
        await db.execute(stmt)
        await db.commit()

def _job_done_callback(tasks: set, wake: asyncio.Event):
    """Callback selesai job: lepaskan slot DAN bangunkan loop klaim.

    pg_notify hanya membangunkan loop saat job baru masuk; job yang
    selesai membebaskan slot tetapi tidak mengirim notify, sehingga
    job pending berikutnya menunggu sisa jeda polling (sampai 1 detik)
    padahal slotnya sudah bebas. Callback ini menutup celah latensi
    itu: loop langsung mengklaim lagi begitu satu job selesai."""
    def _done(task: asyncio.Task) -> None:
        tasks.discard(task)
        wake.set()
        # Ambil exception task: run_job menjaga badannya sendiri, tetapi
        # galat di luar penjagaan itu (sesi gagal dibuka, _fail cadangan
        # gagal) tidak boleh hilang sebagai "Task exception was never
        # retrieved" di log GC — catat di sini dengan konteksnya.
        if not task.cancelled():
            exc = task.exception()
            if exc is not None:
                log.error("task job berakhir dengan galat tak tertangkap: %s",
                          exc, exc_info=exc)
    return _done


# Masa tenggang shutdown: job berjalan diberi waktu menyelesaikan
# langkahnya, sesudah itu dibatalkan. Tanpa batas ini, `gather` di
# akhir run() menunggu job terpanjang (batas job 30 menit) dan
# `systemctl stop` menggantung sampai systemd membunuh proses —
# deploy ikut tertahan. 10 detik cukup untuk perintah CLI yang sedang
# di tengah langkah pendek; job yang dibatalkan tetap berstatus
# running dan di-requeue stale-release seperti worker mati mendadak,
# jadi tidak ada job yang hilang diam-diam.
SHUTDOWN_GRACE_S = 10.0
# Batas menunggu task yang sudah dibatalkan benar-benar berhenti:
# pembatalan asyncio tidak bisa memaksa thread transport berhenti,
# jadi penantian sesudah cancel pun harus berbatas.
SHUTDOWN_REAP_S = 2.0


async def _drain_tasks(tasks: set[asyncio.Task],
                       grace_s: float = SHUTDOWN_GRACE_S,
                       reap_s: float = SHUTDOWN_REAP_S) -> None:
    """Tunggu task selesai paling lama grace_s, batalkan sisanya.

    Mengembalikan sesudah semua task berhenti atau reap_s sesudah
    pembatalan — tidak pernah menggantung tanpa batas."""
    if not tasks:
        return
    done, pending = await asyncio.wait(tasks, timeout=grace_s)
    if not pending:
        return
    log.warning("shutdown: %s job belum selesai sesudah %.0f detik; dibatalkan",
                len(pending), grace_s)
    for task in pending:
        task.cancel()
    await asyncio.wait(pending, timeout=reap_s)


async def run(stop: asyncio.Event) -> None:
    tasks: set[asyncio.Task] = set()
    loop = asyncio.get_running_loop()
    wake = asyncio.Event()
    listener = asyncio.create_task(_listen_job_notifications(wake, stop))
    next_stale_check = 0.0
    next_heartbeat = 0.0
    while not stop.is_set():
        try:
            if loop.time() >= next_stale_check:
                await release_stale()
                next_stale_check = loop.time() + STALE_CHECK_INTERVAL_S
            if loop.time() >= next_heartbeat:
                await heartbeat()
                next_heartbeat = loop.time() + HEARTBEAT_INTERVAL_S
            # Klaim sebanyak slot yang masih bebas saja. Kalau semua slot penuh, job
            # dibiarkan pending supaya worker lain (atau siklus berikutnya) bisa ambil —
            # bukan ditahan sebagai 'running' tanpa dikerjakan.
            while len(tasks) < MAX_PARALLEL_JOBS and (claimed := await claim_one()) is not None:
                task = asyncio.create_task(run_job(*claimed))
                tasks.add(task)
                task.add_done_callback(_job_done_callback(tasks, wake))
        except Exception:
            log.exception("worker loop error (DB down?); retrying")
        # Bangun seketika oleh pg_notify job baru; POLL_INTERVAL_S
        # adalah cadangan bila listener mati (perilaku lama).
        await _wait_wake(stop, wake, POLL_INTERVAL_S)
    # Listener keluar sendiri saat stop terpicu: finally-nya melepas
    # remove_listener sebelum koneksi kembali ke pool. Cancel di depan
    # memotong pembersihan itu (CancelledError tertelan except di sana)
    # sehingga koneksi kembali dengan listener masih terdaftar. Tunggu
    # dulu tanpa cancel; cancel hanya bila tidak selesai dalam reap.
    done, _pending = await asyncio.wait({listener}, timeout=SHUTDOWN_REAP_S)
    if not done:
        listener.cancel()
        await asyncio.wait({listener}, timeout=SHUTDOWN_REAP_S)
    if tasks:
        log.info("waiting for %s running job(s)", len(tasks))
        await _drain_tasks(tasks)

async def _run_scheduler_as_leader(stop: asyncio.Event,
                                   advanced: dict | None) -> None:
    """Jalankan scheduler hanya di proses pemimpin.

    Klaim job SKIP LOCKED aman untuk banyak worker, tetapi jadwal
    berkala tidak: purge/scrub ganda menulis ringkasan activity log
    ganda dan advance rantai ganda hanya ditahan sebagian indeks
    unik (temuan putaran 56). Penantang mencoba lagi tiap menit
    supaya pemimpin yang mati digantikan tanpa campur tangan."""
    while not stop.is_set():
        try:
            async with scheduler_leadership() as leader:
                if not leader:
                    log.info("scheduler dipegang proses lain; proses ini "
                             "hanya mengklaim job")
                    try:
                        await asyncio.wait_for(stop.wait(), timeout=60.0)
                    except TimeoutError:
                        pass
                    continue
                scheduler = start_scheduler(advanced)
                log.info("scheduler berjalan di proses ini (pemimpin)")
                try:
                    await stop.wait()
                finally:
                    scheduler.shutdown(wait=False)
                return
        except Exception:
            log.exception("kepemimpinan scheduler gagal; coba lagi")
            try:
                await asyncio.wait_for(stop.wait(), timeout=60.0)
            except TimeoutError:
                pass


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    stop = asyncio.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            asyncio.get_running_loop().add_signal_handler(sig, stop.set)
        except NotImplementedError:  # Windows dev box; Ctrl+C still raises KeyboardInterrupt
            pass
    from app.core.db import SessionLocal
    from app.services.olt_service import get_advanced_settings

    async with SessionLocal() as _db:
        _advanced = await get_advanced_settings(_db)
    leader_task = asyncio.create_task(
        _run_scheduler_as_leader(stop, _advanced))
    log.info("worker %s started", WORKER_NAME)
    try:
        await run(stop)
    finally:
        leader_task.cancel()
        await asyncio.wait({leader_task}, timeout=SHUTDOWN_REAP_S)
        # Tutup pool sebelum loop ditutup asyncio.run: koneksi yang
        # masih terbuka dirobek loop dan memunculkan connection_lost
        # asyncpg pada log deploy, menutupi galat sungguhan.
        await engine.dispose()
