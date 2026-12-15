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
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import (
    DBAPIError,
    IntegrityError,
    OperationalError,
)
from sqlalchemy.exc import TimeoutError as SATimeoutError

from app.core.db import (
    ControlSessionLocal,
    SessionLocal,
    cli_read_ended_since,
    cli_read_lock_held,
    device_key,
    engine,
    olt_cli_lock,
    olt_write_lock_held,
    onu_write_lock,
    scheduler_leadership,
    scheduler_leadership_session,
    snmp_device_lock,
    snmp_lock_for,
    stamp_cli_write_zombie,
)
from app.core.exceptions import (
    AppError,
    CommandRejectedError,
    ConflictError,
    DeferExpiredError,
    DriverError,
    ForbiddenError,
    JobTimeoutError,
    LockLostError,
    NotFoundError,
    NotSupportedError,
    OltDeletedDuringJob,
    SessionRefusedError,
    ValidationAppError,
    integrity_constraint,
    is_auth_refusal,
    is_deadlock_or_serialization,
    is_session_refusal,
    is_unique_violation,
)
from app.core.rbac import MANAGERS, load_actor, scope_olt_ids
from app.drivers.errors import (
    CommandValidationError,
    redact_secrets,
    redacted_error_text,
)
from app.drivers.factory import build_driver
from app.drivers.transport.registry import (
    begin_transport_tracking,
    reset_transport_tracking,
    transports_disconnect_incomplete,
)
from app.models.job import Job
from app.models.olt import Olt
from app.models.onu import Onu
from app.models.setting import Setting
from app.repositories import job_repo, olt_repo
from app.repositories.activity_log_repo import log_activity
from app.worker.handlers import HANDLERS, NotImplementedPhase2
from app.worker.schedules import start_scheduler

log = logging.getLogger("nexfiber.worker")

# Pool kontrol worker (C257-8, 269 C10): klaim, heartbeat klaim,
# stale-release, heartbeat Setting, dan sesi pemulihan berjalan
# di pool khusus kecil supaya tidak kelaparan di belakang
# koneksi handler + kunci pool utama. Tes mempatch SessionLocal
# modul ini; sesi kontrol ikut pabrik yang dipatch supaya tes
# tidak menyentuh engine kontrol nyata.
_ORIGINAL_SESSION_LOCAL = SessionLocal


def _control_session():
    factory = SessionLocal if SessionLocal is not _ORIGINAL_SESSION_LOCAL \
        else ControlSessionLocal
    return factory()

POLL_INTERVAL_S = 1
STALE_CHECK_INTERVAL_S = 60
HEARTBEAT_INTERVAL_S = 30
# Batas waktu tiap langkah loop klaim (insiden 2026-12-08 03:10 WIB:
# heartbeat membeku 15+ menit, jobs_pending menumpuk, scheduler tetap
# jalan): stale-release dan klaim berbagi satu loop, jadi
# satu await yang menggantung (checkout pool, tunggu kunci baris,
# commit yang tidak kembali) menghentikan keduanya sekaligus tanpa
# log. Tiap langkah kini dibatasi wait_for: yang melewati batas
# dibatalkan, dicatat sebagai peringatan, dan loop lanjut ke langkah
# berikutnya pada siklus yang sama. Heartbeat Setting berjalan di
# task tersendiri sejak putaran 254 (lihat _heartbeat_task) dengan
# batas penulisan yang sama. Pembatalan klaim yang kebetulan
# mendarat sesudah commit klaimnya meninggalkan job running tanpa
# task; stale-release me-requeue-nya seperti worker mati mendadak,
# jadi tidak ada job yang hilang diam-diam.
HEARTBEAT_TIMEOUT_S = 10.0
STALE_RELEASE_TIMEOUT_S = 30.0
CLAIM_TIMEOUT_S = 30.0
# Refresh locked_at per job juga dibatasi: refresh yang menggantung
# menahan satu koneksi pool dan membuat job hidup tampak stale.
JOB_HEARTBEAT_REFRESH_TIMEOUT_S = 10.0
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
# DeferExpiredError masuk di sini (putaran 602): kedaluwarsa penundaan
# dimaksudkan menutup job jujur sebagai gagal, tetapi tanpa kelas
# permanen mark_failed mengembalikannya ke pending dan mengosongkan
# first_claimed_at, jadi percobaan berikutnya mendapat anggaran
# penundaan segar penuh dan job tulis berputar siklus penundaan
# sebanyak max_attempts kali (sampai ~6 jam absolut) sebelum
# terminal — persis keadaan yang batas penundaan ada untuk
# mencegahnya. Kelas pra-device lain (_PRE_DEVICE_ERRORS,
# PRE_DEVICE_ERROR_CODES) sudah memuatnya sejak lama.
PERMANENT_ERRORS = (
    CommandRejectedError, ForbiddenError, NotFoundError, NotImplementedPhase2, KeyError,
    NotSupportedError, ValidationAppError, CommandValidationError, ConflictError,
    DeferExpiredError,
)

# Tipe job yang enqueue-nya khusus MANAGERS (cermin gerbang router
# tr069/vlans/speed_profiles/olts dan MANAGER_KINDS aksi ONU).
# Recheck worker memeriksa ulang peran pembuat untuk tipe ini:
# Admin yang diturunkan menjadi User selagi jobnya antre tetap
# lolos cakupan OLT lewat Admin induknya, tetapi permintaan baru
# yang sama kini ditolak 403 — job antre tidak boleh dieksekusi
# dengan wewenang basi (putaran 107 C3). onu_mode/onu_mgmt_ip tidak
# masuk: run_action memeriksa ulang gerbang kind-nya sendiri.
# read_onu_running_config masuk (putaran 173 C1): gerbangnya ada
# di service enqueue_diagnostic (MANAGER_ONLY_VIEWS), bukan di
# router, sehingga cermin awal melewatkannya dan job diagnostik
# running-config berkredensial pelanggan milik Admin yang turun
# peran tetap dieksekusi. Job sistem terjadwal (created_by
# kosong) tidak terpengaruh.
# pon_port_admin masuk (putaran 197 C1): endpoint dan service
# enqueue-nya khusus manager (router olts admin +
# olt_service.set_pon_admin require_manager), tetapi daftar ini
# melewatkannya sehingga Admin yang turun peran selagi job
# shutdown port PON antre tetap mengeksekusinya dengan wewenang
# basi — kelas yang sama dengan temuan putaran 173.
MANAGER_JOB_TYPES = frozenset({
    "delete_onu", "restore_factory", "move_onu",
    "read_onu_running_config",
    "tr069_push", "tr069_reboot", "tr069_factory_reset",
    "tr069_refresh", "tr069_set_params", "tr069_delete_device",
    "create_vlan", "delete_vlan", "set_vlan_ports",
    "push_speed_profile", "sync_speed_profiles",
    "set_port_config", "pon_port_admin", "test_connection",
    "save_olt_config", "backup_olt_config", "sync_olt_metrics",
})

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
# sampler trafik, sinkron optik, atau sinkron metadata yang memang tidak
# boleh menulis status kesehatan (K3, putaran 452).
# TimeoutError polos sengaja TIDAK masuk: timeout transport dibungkus
# DriverError oleh transport, jadi TimeoutError polos yang sampai ke
# _apply_failure_outcome adalah batas keras worker (kini
# JobTimeoutError) atau timeout DB — keduanya bukan bukti perangkat
# tidak terjangkau (putaran 104 C4).
CONNECTION_ERRORS = (ConnectionError, OSError, SessionRefusedError)
STATUS_OWNER_JOBS = frozenset({"sync_onu_status", "sync_olt_metrics", "test_connection"})

# Heartbeat job berjalan: refresh locked_at tiap 60 detik, jauh di bawah
# STALE_AFTER 5 menit, supaya stale-release tidak me-requeue job yang masih
# hidup tetapi worker yang benar-benar mati pulih dalam sekitar 5 menit.
JOB_HEARTBEAT_INTERVAL_S = 60
# Jeda percobaan ulang refresh locked_at sesudah refresh gagal
# (putaran 254 C2): menunggu interval penuh 60 detik sesudah
# kegagalan memberi hanya ~4 percobaan dalam jendela
# STALE_AFTER 5 menit (refresh timeout 10 detik + jeda 60
# detik), jadi DB lambat beberapa menit membuat job yang
# handlernya masih berjalan tampak stale dan di-requeue di
# bawah eksekusinya sendiri (bukti jurnal 2026-12-10 02:27
# WIB: refresh job 189446 TimeoutError). Percobaan ulang 10
# detik memberi ~15 percobaan dalam jendela yang sama;
# refresh yang sukses mengembalikan jeda ke interval penuh.
JOB_HEARTBEAT_RETRY_S = 10.0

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
# sesudah yang paling akhir dari klaim pertama job ini
# (first_claimed_at, putaran 122; created_at hanya cadangan baris
# lama) dan finished_at job sekelas terakhir pada OLT yang sama:
# selama antrean bergerak, tenggat ikut bergerak; kunci macet
# tanpa progres apa pun tetap kedaluwarsa 30 menit sesudah
# progres terakhir.
#
# Progres hanya dihitung dari job CLI non-berkala yang SUKSES
# (putaran 26): job berkala menulis finished_at segar tiap menit
# (gagal terminal) atau tiap 15 menit (metrik sukses parsial walau
# CLI mati), dan selesainya job berkala bukan bukti sesi CLI pernah
# bebas. Tanpa saringan ini skenario kredensial salah sesudah
# rotasi tidak pernah kedaluwarsa dan job tulis berputar tanpa
# batas. Batas absolut 2 jam dari klaim pertama adalah jaring
# terakhir untuk antrean non-berkala yang bergerak tanpa henti.
#
# Saringan berkala itu hanya benar untuk kelas CLI-tulis (putaran
# 104 C6): kelas SNMP dan penolakan sesi meneruskan progress_types
# sendiri ke _defer_expired. Sukses job SNMP berkala membuktikan
# kunci SNMP berputar (walk-nya harus berhasil), dan sukses
# sync_unconfigured membuktikan sesi CLI berhasil dibuka (scan-nya
# membuka sesi CLI), jadi keduanya progres sah untuk kelasnya
# masing-masing walau berkala. Batas absolut 2 jam juga diukur
# dari klaim pertama (putaran 122), bukan created_at: waktu
# menunggu klaim bukan penundaan. Jangkar itu per percobaan:
# kegagalan sungguhan yang mengembalikan job ke pending
# mengosongkan first_claimed_at (233 C5), jadi waktu handler
# dan backoff percobaan sebelumnya tidak menghabiskan anggaran
# penundaan percobaan berikutnya.
DEFER_MAX_AGE = timedelta(minutes=30)
DEFER_ABSOLUTE_MAX_AGE = timedelta(hours=2)

# Penanda "nilai polos tidak diteruskan" untuk _defer_expired dan
# _defer_periodic_behind_write (None adalah nilai sah: created_at
# tidak diketahui).
_PLAIN_UNSET = object()


async def _defer_periodic_behind_write(db, job, olt_id, job_id, claim_token,
                                       created_at=_PLAIN_UNSET,
                                       first_claimed_at=_PLAIN_UNSET,
                                       host=None, cli_port=None,
                                       snmp_port=None) -> bool:
    """Tunda sinkron berkala selagi job tulis operator berjalan di
    device yang sama. True = job sudah ditunda/digagalkan,
    pemanggil berhenti.

    Beban CLI/SNMP sinkron memperlambat prompt OLT dan membuat aksi
    pengguna terasa lambat (kasus tr069_push 85 detik 2026-12-05:
    inform 5 detik, sisanya antre prompt di bawah beban
    sync_olt_metrics + metadata). Sinkron yang sudah berjalan tidak
    diinterupsi; yang baru mulai menunggu giliran berikutnya.
    `host` membuat probe melihat job tulis baris OLT saudara
    sehost juga: prompt yang diperebutkan adalah prompt device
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
    # Jalan keluar kelaparan (putaran 257 C3): antrean tulis
    # massal satu OLT berjalan berjam-jam dan selalu ada job
    # tulis running, sehingga sinkron berkala ditunda terus
    # dan batas absolut 2 jam hanya mengubah kelaparan
    # menjadi kegagalan jujur berulang; status/optik basi
    # tanpa batas selama bulk berjalan. Bila sukses terakhir
    # tipe berkala ini di device ini lebih tua dari
    # DEFER_MAX_AGE, jalankan sekali ini: bacaan berkala aman
    # sejajar sesi config (DECISIONS CLI baca paralel),
    # biayanya satu putaran beban prompt sesudah 30 menit
    # data basi. Tanpa sukses sebelumnya tidak ada garis
    # dasar kelaparan (OLT baru: sinkron pertamanya berjalan
    # begitu tulis selesai, dan bulk tulis menargetkan ONU
    # yang sudah teradopsi sinkron pertama itu). Probe yang
    # gagal bukan bukti kelaparan: penundaan biasa lanjut.
    job_type = getattr(job, "job_type", None)
    if job_type in PERIODIC_SYNC_JOBS or job_type == "sample_onu_traffic":
        try:
            last_own = await _last_progress_at(
                db, olt_id, job_id, (job_type,), host=host,
                cli_port=cli_port, snmp_port=snmp_port)
        except Exception:
            last_own = None
        if isinstance(last_own, datetime) and (
                datetime.now(UTC) - last_own > DEFER_MAX_AGE):
            # Escape hanya sekali per jendela kelaparan
            # (putaran 263 C4): sukses terakhir tidak berubah
            # oleh percobaan yang ditolak sesi, jadi tanpa
            # gerbang percobaan ini escape menyala ulang tiap
            # klaim dan handler mencoba connect tiap jeda
            # requeue penolakan sesi (3-8 detik) sampai batas
            # absolut 2 jam — churn yang jeda berkala ada untuk
            # menghindarinya. Percobaan handler terakhir tipe
            # ini di device yang sama (job ini sendiri lewat
            # penanda payload penolakan sesi, job lain lewat
            # finished_at terminalnya) yang lebih muda dari
            # DEFER_MAX_AGE menahan escape; probe yang gagal
            # bukan bukti tidak ada percobaan, jadi escape
            # ditahan dan penundaan biasa lanjut.
            try:
                last_attempt = await _last_attempt_at(
                    db, job, olt_id, job_id, job_type, host=host,
                    cli_port=cli_port, snmp_port=snmp_port)
            except Exception:
                last_attempt = datetime.now(UTC)
            if last_attempt is None or (
                    datetime.now(UTC) - last_attempt > DEFER_MAX_AGE):
                log.info("OLT %s: sinkron %s berjalan di tengah job "
                         "tulis; sukses terakhir tipe ini melewati "
                         "batas kelaparan", olt_id, job_id)
                return False
    if await _defer_expired(db, job, WRITE_CLI_JOBS,
                            created_at=created_at,
                            first_claimed_at=first_claimed_at,
                            olt_id=olt_id,
                            job_id=job_id, host=host,
                            cli_port=cli_port, snmp_port=snmp_port):
        await _fail(db, job_id, DeferExpiredError(
            "Job deferral exceeded the 30-minute limit; this OLT write job never finished"),
            claim_token)
        return True
    log.info("OLT %s sedang menjalankan %s; sinkron %s ditunda",
             olt_id,
             f"job tulis {write_id}" if write_id is not None
             else "aksi tulis langsung (kunci sesi tulis terpegang)",
             job_id)
    await _defer_requeue(
        db, job, job_id, claim_token, periodic_defer_delay(),
        "Waiting for the operator write job to finish")
    return True


async def _defer_expired(db, job, job_types, *, created_at=_PLAIN_UNSET,
                         first_claimed_at=_PLAIN_UNSET,
                         olt_id=_PLAIN_UNSET, job_id=_PLAIN_UNSET,
                         host=None, cli_port=None,
                         snmp_port=None, progress_types=None) -> bool:
    # progress_types: tipe job yang SUKSES-nya membuktikan antrean
    # kelas penundaan ini bergerak. None = perilaku lama (job_types
    # di luar PERIODIC_SYNC_JOBS). Kelas SNMP dan penolakan sesi
    # meneruskan daftarnya sendiri: sukses berkala mereka adalah
    # bukti putaran kunci/sesi yang sah untuk kelasnya (putaran 104
    # C6), sedangkan untuk kelas tulis sukses berkala bukan bukti
    # sesi config pernah bebas.
    # Nilai polos (created_at/olt_id/job_id) wajib diteruskan jalur
    # galat sesudah rollback: rollback AsyncSession mengedaluarsakan
    # atribut ORM, dan membaca job.created_at sesudahnya meledakkan
    # MissingGreenlet di luar blok try probe di bawah — jalur
    # penolakan sesi berakhir sebagai galat task tak tertangkap,
    # job tertinggal running, lalu stale-release menghukumnya
    # WorkerDied alih-alih menundanya tanpa penalti (temuan putaran
    # 56). Tanpa nilai polos (pemanggil lama/tes) atribut dibaca
    # dari job seperti sebelumnya.
    created = getattr(job, "created_at", None)\
        if created_at is _PLAIN_UNSET else created_at
    if created is None:
        return False
    if created.tzinfo is None:
        created = created.replace(tzinfo=UTC)
    # Jangkar penundaan adalah klaim pertama, bukan pembuatan:
    # job ekor antrean massal menunggu klaim berjam-jam, dan
    # waktu menunggu itu bukan penundaan. Mengukur batas dari
    # created_at membuat pemeriksaan penundaan pertamanya
    # langsung kedaluwarsa dan job gagal terminal walau antrean
    # bergerak sehat (putaran 122). Baris lama tanpa
    # first_claimed_at jatuh kembali ke created_at.
    first_claimed = getattr(job, "first_claimed_at", None)\
        if first_claimed_at is _PLAIN_UNSET else first_claimed_at
    now = datetime.now(UTC)
    anchor = created
    if first_claimed is not None:
        if first_claimed.tzinfo is None:
            first_claimed = first_claimed.replace(tzinfo=UTC)
        # Cap masa depan bukan bukti apa pun (putaran 200 C1):
        # first_claimed_at sesudah sekarang (jam mundur sesudah
        # cap ditulis, baris suntingan manual) membuat selisih
        # negatif dan tenggat tidak pernah tercapai sampai masa
        # depan itu lewat. Jangkar jatuh kembali ke created_at.
        if first_claimed <= now:
            anchor = first_claimed
    if anchor > now:
        # created_at pun masa depan: umur penundaan tidak bisa
        # diukur dari cap yang tidak masuk akal. Kedaluwarsakan
        # supaya job gagal jujur dengan retry biasa, bukan
        # ditunda tanpa penalti sampai masa depan itu lewat.
        return True
    if now - anchor > DEFER_ABSOLUTE_MAX_AGE:
        return True
    base = anchor
    if olt_id is _PLAIN_UNSET:
        olt_id = getattr(job, "olt_id", None)
    if job_id is _PLAIN_UNSET:
        job_id = getattr(job, "id", None)
    progress = job_types if progress_types is None else progress_types
    if olt_id is not None and progress:
        try:
            last = await _last_progress_at(
                db, olt_id, job_id, progress,
                exclude_periodic=progress_types is None,
                host=host, cli_port=cli_port, snmp_port=snmp_port)
        except Exception:
            # Probe tenggat gagal (DB bermasalah) bukan bukti tenggat
            # lewat dan tidak boleh meledakkan jalur galat pemanggil:
            # jawab belum kedaluwarsa, _fail/_fail_fallback yang
            # menentukan hasil akhir job.
            log.warning("probe tenggat penundaan job %s gagal; "
                        "dianggap belum kedaluwarsa", job_id)
            return False
        # Progres ber-cap masa depan diabaikan dengan alasan
        # yang sama (200 C1): finished_at sesudah sekarang
        # bukan bukti antrean baru saja bergerak.
        if last is not None and last <= now:
            base = max(base, last)
    return now - base > DEFER_MAX_AGE


async def _last_progress_at(db, olt_id, job_id, progress_types, *,
                            exclude_periodic: bool = False,
                            host=None, cli_port=None,
                            snmp_port=None) -> datetime | None:
    """finished_at sukses terakhir job sekelas se-device fisik.

    Satu definisi untuk tenggat penundaan (_defer_expired) dan
    bukti kredensial (_credentials_recently_proven): progres
    dihitung se-device fisik karena selesainya job sekelas
    baris OLT saudara sehost membuktikan queue/sesi device
    yang sama bergerak. Galat DB diteruskan ke pemanggil, yang
    masing-masing menjawab "tidak terbukti" dengan caranya.
    Cap naif (baris warisan) dibaca UTC seperti pemanggil lama.

    finished_at masa depan dikeluarkan di query (putaran 203
    C1): max() mentah memilih cap masa depan itu di atas progres
    sungguhan yang lebih baru, sehingga satu baris ber-cap masa
    depan meracuni kedua pemanggil sekaligus — tenggat
    penundaan kehilangan progresnya dan bukti kredensial
    menjawab tidak terbukti walau login baru saja diterima.
    Cap masa depan bukan bukti progres (putaran 200 C1);
    menyaringnya di sumber membuat max memilih progres sah
    terbaru, bukan menuntut tiap pemanggil menebak."""
    last = await db.scalar(
        select(func.max(Job.finished_at)).where(
            job_repo.device_olt_condition(
                olt_id, host, cli_port, snmp_port),
            Job.job_type.in_(progress_types),
            *([Job.job_type.notin_(PERIODIC_SYNC_JOBS)]
              if exclude_periodic else []),
            Job.status == "success",
            Job.finished_at.is_not(None),
            Job.finished_at <= datetime.now(UTC),
            Job.id != job_id,
            # Progres wajib membuktikan sesi CLI benar-benar dibuka
            # (putaran 122): test_connection sukses bila CLI ATAU
            # SNMP menjawab, jadi sukses ber-cli_ok=false adalah
            # bukti SNMP saja, persis alasan sync_olt_metrics
            # dikecualikan dari progres sesi. delete_onu yang
            # sukses tanpa perintah perangkat (baris sudah
            # terhapus, onu_index kosong) juga tidak membuka sesi
            # CLI; raw_command kosong membedakannya dari hapus
            # yang benar-benar mengirim perintah.
            or_(Job.job_type != "test_connection",
                Job.result["cli_ok"].astext == "true"),
            or_(Job.job_type != "delete_onu",
                and_(Job.result["raw_command"].astext.is_not(None),
                     Job.result["raw_command"].astext != "")),
            # Sukses delegasi onu_mode/onu_mgmt_ip ke TR-069
            # (299 C5) hanya mengantrekan job ACS dan tidak
            # membuka sesi CLI; penanda delegated pada hasil
            # job mengecualikannya dari bukti sesi/kredensial.
            # Baris warisan tanpa penanda tetap dihitung seperti
            # sebelumnya dan menua keluar jendela bukti.
            or_(and_(Job.job_type != "onu_mode",
                     Job.job_type != "onu_mgmt_ip"),
                Job.result["delegated"].astext.is_distinct_from("true")),
        )
    )
    if last is not None and last.tzinfo is None:
        last = last.replace(tzinfo=UTC)
    return last


# Penanda payload percobaan handler berkala yang ditolak sesi
# (putaran 263 C4): requeue penolakan sesi membersihkan
# started_at/handler_started_at baris job, jadi percobaan job
# ini sendiri tidak meninggalkan cap waktu di kolom mana pun.
# Penanda ini ditulis jalur penolakan sesi sebelum requeue dan
# dibaca gerbang escape kelaparan; handler berkala mengabaikan
# kunci asing payload.
SESSION_REFUSED_AT_KEY = "_session_refused_at"

# Akuntansi timeout fase recheck berurutan (putaran 269 C1):
# tenggat recheck mengembalikan job tanpa penalti, jadi stall
# recheck yang berulang pada await yang sama berputar klaim ->
# 120 detik -> requeue tanpa pernah gagal jujur (attempts
# dikembalikan requeue_unpenalized dan jangkar direset).
# Penanda payload menghitung timeout recheck berurutan klaim
# ini; pada batasnya kegagalan dicatat terhitung (mark_failed
# biasa: attempts klaim ini tidak dikembalikan, backoff/max
# attempts berlaku, job berkala terminal per tick). Penanda
# dibersihkan saat handler benar-benar mulai (recheck lulus)
# dan saat kegagalan terhitung dicatat.
RECHECK_TIMEOUTS_KEY = "_recheck_timeouts"
RECHECK_TIMEOUT_MAX_CONSECUTIVE = 3


def _recheck_timeouts(job) -> int:
    payload = getattr(job, "payload", None)
    if not isinstance(payload, dict):
        return 0
    raw = payload.get(RECHECK_TIMEOUTS_KEY)
    if isinstance(raw, bool) or not isinstance(raw, int):
        return 0
    return min(max(raw, 0), RECHECK_TIMEOUT_MAX_CONSECUTIVE)


def _set_recheck_timeouts(job, count: int) -> None:
    # Payload bukan objek (JSONB korup list/string/angka, kelas
    # housekeeping 104/107) dinilai {} seperti getter-nya:
    # dict(list/teks) meledak di _defer_requeue sebelum try
    # requeue, mengubah tunda tanpa penalti jadi kegagalan
    # terhitung padahal perintah belum terkirim (488 C/D).
    raw = getattr(job, "payload", None)
    payload = dict(raw) if isinstance(raw, dict) else {}
    if count > 0:
        payload[RECHECK_TIMEOUTS_KEY] = count
    else:
        payload.pop(RECHECK_TIMEOUTS_KEY, None)
    job.payload = payload


def _mark_session_refused(job) -> None:
    """Tulis penanda percobaan ditolak sesi ke payload job.

    Payload diganti dict baru supaya perubahan JSONB ter-flush
    bersama commit requeue penolakan sesi sesudahnya.
    Payload bukan objek dinilai {} (488 C/D, pola setter
    _set_recheck_timeouts)."""
    raw = getattr(job, "payload", None)
    job.payload = {
        **(raw if isinstance(raw, dict) else {}),
        SESSION_REFUSED_AT_KEY: datetime.now(UTC).isoformat()}


def _session_refused_at(job) -> datetime | None:
    payload = getattr(job, "payload", None)
    if not isinstance(payload, dict):
        return None
    raw = payload.get(SESSION_REFUSED_AT_KEY)
    if not isinstance(raw, str):
        return None
    try:
        parsed = datetime.fromisoformat(raw)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        return parsed.astimezone(UTC)
    except (ValueError, OverflowError):
        # Cap ekstrem ber-offset (tahun 0001/9999) sah ISO tetapi
        # konversi UTC-nya keluar rentang datetime: penanda rusak
        # yang sama dengan teks bukan tanggal, bukan galat yang
        # menggagalkan probe penundaan (putaran 464).
        return None


async def _last_attempt_at(db, job, olt_id, job_id, job_type, *,
                           host=None, cli_port=None,
                           snmp_port=None) -> datetime | None:
    """Percobaan handler terakhir tipe berkala ini se-device.

    Dua sumber bukti (putaran 263 C4): penanda penolakan sesi
    pada payload job ini sendiri, dan finished_at terminal
    job se-tipe lain di device fisik yang sama (percobaan job
    tick sebelumnya yang berakhir gagal/kedaluwarsa sesudah
    handlernya berjalan). Cap masa depan bukan bukti
    percobaan, pola _last_progress_at.

    Job terminal lain hanya bukti percobaan bila handlernya
    benar-benar berjalan (putaran 650, pola
    exists_other_running_job 185 C2): job yang dibatalkan
    selagi pending, kedaluwarsa penundaan, atau gagal
    pra-device tidak pernah mencoba connect, dan
    handler_started_at-nya kosong (pembatalan pending
    mengosongkannya, 224 C2; penanda sukses/gagal terminal
    dan pembatalan running mempertahankannya). Menghitung
    finished_at-nya menahan escape kelaparan 30 menit lagi
    atas percobaan yang tidak pernah terjadi, sehingga
    sinkron berkala tetap basi di belakang antrean tulis
    massal walau tidak ada connect yang perlu dihindari
    churn-nya."""
    now = datetime.now(UTC)
    candidates = []
    own = _session_refused_at(job)
    if own is not None and own <= now:
        candidates.append(own)
    other = await db.scalar(
        select(func.max(Job.finished_at)).where(
            job_repo.device_olt_condition(
                olt_id, host, cli_port, snmp_port),
            Job.job_type == job_type,
            Job.status.in_(("success", "failed", "cancelled")),
            Job.handler_started_at.is_not(None),
            Job.finished_at.is_not(None),
            Job.finished_at <= now,
            Job.id != job_id,
        )
    )
    if other is not None:
        if other.tzinfo is None:
            other = other.replace(tzinfo=UTC)
        candidates.append(other)
    return max(candidates) if candidates else None

# Batas keras satu eksekusi job. Heartbeat membuat job yang menggantung
# (handler macet di luar transport, mis. loop parser atau query DB yang
# tidak pernah kembali) tidak pernah dianggap stale: locked_at-nya segar
# selamanya dan slot worker hilang permanen. Job sah terpanjang adalah
# sync_olt_metrics (terukur sekitar 150 detik di OLT produksi, tiap
# perintah CLI sendiri berbatas 120 detik), jadi 30 menit adalah margin
# besar di atasnya. Timeout dihitung kegagalan sungguhan dengan
# retry/backoff biasa; thread transport yang masih berjalan berhenti
# pada batas perintahnya sendiri dan sesi ditutup saat disconnect.
# Satu definisi di job_repo: jendela zombie WorkerDied
# diturunkan dari batas keras ini (putaran 323 C1).
JOB_TIMEOUT_S = job_repo.JOB_TIMEOUT_S

# Batas fase non-handler run_job: recheck pra-handler (fencing,
# kunci OLT, cakupan pembuat, pasangan ONU, kunci tulis ONU,
# penundaan berkala, akuisisi kunci sesi) dan pencatatan
# kegagalan sesudah handler. Kedua fase berjalan di luar
# JOB_TIMEOUT_S, dan engine tanpa command_timeout membuat
# koneksi yang stall per-koneksi (TCP stall tanpa RST)
# menggantungkan await-nya selamanya: heartbeat sesi terpisah
# terus menyegarkan locked_at sehingga stale-release tidak
# pernah menyelamatkan, dan slot worker hilang permanen —
# delapan kejadian menghentikan klaim walau DB sehat untuk
# koneksi lain (kelas yang sama dengan putaran 154 dan 179 C4,
# jalur recheck dan pencatatan tertinggal; putaran 185 C1).
# Fase normalnya milidetik sampai hitungan detik (tunggu kunci
# OLT sendiri berbatas 1 detik), jadi 120 detik margin besar.
# Batas dimatikan tepat sebelum handler berjalan (handler
# punya batas kerasnya sendiri) dan dipasang ulang untuk
# pencatatan kegagalan.
RECHECK_TIMEOUT_S = 120.0

# Lantai jeda retry sesudah batas keras worker (putaran 104 C8):
# pembatalan wait_for meracuni sesi transport dan disconnect-nya
# berbatas 10 detik, tetapi bila disconnect itu sendiri timeout,
# thread netmiko hidup sampai batas perintahnya (read_timeout+30,
# maks 150 detik) sementara kunci tulis CLI sudah dilepas.
# Backoff percobaan pertama hanya 15-30 detik, jadi retry job tulis
# yang sama bisa membuka sesi config kedua selagi thread zombie
# masih memegang sesi pertama — persis yang serialisasi tulis ada
# untuk mencegah. Lantai 300 detik menutup batas thread perintah
# write (240 + 30) + margin disconnect (putaran 257 C2). Satu
# definisi dengan jendela klaim
# job_repo.TIMEOUT_THREAD_WINDOW yang menutup job tulis
# berikutnya pada perangkat yang sama (putaran 179 C1).
JOB_TIMEOUT_RETRY_FLOOR = job_repo.TIMEOUT_THREAD_WINDOW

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
# Job yang handlernya tidak memakai driver sama sekali: job ACS
# (NBI GenieACS) dan sampler trafik (membangun SnmpTransport
# sendiri dari community tersimpan, lihat handlers). Membangun
# driver untuk job ini mendekripsi kredensial CLI/enable dan
# meresolusi vendor/model tanpa kebutuhan: ciphertext CLI korup
# atau vendor tanpa driver menggagalkan sampler SNMP yang sehat
# tiap siklus (putaran 446, alasan yang sama dengan pengecualian
# ACS sebelumnya). Job SNMP lain tetap memakai driver untuk
# metode fetch-nya, jadi tidak masuk kelas ini.
NO_DRIVER_JOBS = ACS_JOBS | {"sample_onu_traffic"}
# Kegagalan job ACS adalah bukti GenieACS/NBI tidak terjangkau, bukan
# bukti OLT tidak terjangkau: AcsError timeout tidak boleh menulis
# olt.status unreachable pada OLT yang CLI/SNMP-nya sehat.
# sync_onu_metadata ikut kelas ini (putaran 452): bulkwalk SNMP
# berkala semenit yang suksesnya pun tidak menandai OLT online
# (bukan pemilik status, sama seperti sampler trafik dan sinkron
# optik), jadi satu walk metadata yang timeout di bawah beban
# tidak boleh menandai unreachable dan menimpa last_error padahal
# sinkron status semenit yang sama membuktikan agen menjawab.
NO_STATUS_MARK_JOBS = DIAGNOSTIC_JOBS | {
    "sample_onu_traffic", "sync_onu_optical", "sync_onu_metadata",
} | ACS_JOBS
# OLT sedang dipakai sesi CLI lain: bukan error, cuma antre. Coba lagi sebentar lagi.
CLI_BUSY_RETRY = timedelta(seconds=5)


def busy_retry_delay() -> timedelta:
    """Jeda antre ulang sesi sibuk, di-jitter 3-8 detik.

    Jeda tetap 5 detik membuat semua job yang tertunda karena sesi
    sibuk bangun pada detik yang sama dan bertabrakan lagi di sesi
    berikutnya; jitter menyebar percobaan ulangnya."""
    base = CLI_BUSY_RETRY.total_seconds()
    return timedelta(seconds=base - 2.0 + random.random() * 5.0)


def periodic_defer_delay() -> timedelta:
    """Jeda penundaan berkala di belakang tulis, 30-45 detik.

    Job tulis operator berjalan hitungan menit, bukan detik:
    siklus klaim-tunda 3-8 detik membayar recheck penuh +
    probe progres per siklus selama bulk berjam-jam (putaran
    257 C3). Kelas penundaan lain (kunci SNMP/CLI sibuk,
    penolakan sesi) tetap memakai busy_retry_delay."""
    return timedelta(seconds=30.0 + random.random() * 15.0)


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


# Probe liveness listener LISTEN/NOTIFY (putaran 303 C4):
# koneksi half-open (NAT timeout, jaringan DB putus tanpa RST)
# tidak pernah memicu callback terminasi asyncpg, jadi tanpa
# probe berkala listener menunggu selamanya dan notify mati
# diam-diam sampai worker restart. Polling 1 detik tetap
# mengklaim job, jadi dampaknya latensi klaim — probe ini
# memulihkan jalur notify-nya.
LISTEN_PROBE_INTERVAL_S = 30.0
LISTEN_PROBE_TIMEOUT_S = 5.0


async def _listen_job_notifications(wake: asyncio.Event, stop: asyncio.Event) -> None:
    """Dengarkan pg_notify job pending; sambung ulang bila putus.

    Satu koneksi pool dipegang selama listener hidup. Kegagalan apa pun
    hanya dicatat: polling cadangan tetap mengklaim job, jadi listener
    tidak pernah menjadi titik gagal tunggal queue.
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
                    while not stop.is_set() and not dead.is_set():
                        stop_task = asyncio.ensure_future(stop.wait())
                        dead_task = asyncio.ensure_future(dead.wait())
                        try:
                            done, _pending = await asyncio.wait(
                                {stop_task, dead_task},
                                timeout=LISTEN_PROBE_INTERVAL_S,
                                return_when=asyncio.FIRST_COMPLETED)
                        finally:
                            stop_task.cancel()
                            dead_task.cancel()
                            # Task tunggu yang dibatalkan wajib
                            # di-await: membiarkannya menggantung
                            # meninggalkan task yatim yang
                            # exception-nya tidak pernah diambil
                            # (putaran 309 C2).
                            await asyncio.gather(
                                stop_task, dead_task,
                                return_exceptions=True)
                        if done:
                            break
                        # Tidak ada terminasi dalam satu interval:
                        # buktikan koneksi masih hidup sebelum
                        # menunggu interval berikutnya. Probe
                        # gagal/menggantung melempar ke jalur
                        # reconnect di bawah.
                        await asyncio.wait_for(
                            driver_conn.fetchval("SELECT 1"),
                            LISTEN_PROBE_TIMEOUT_S)
                finally:
                    try:
                        await driver_conn.remove_listener(
                            JOB_NOTIFY_CHANNEL, callback)
                        driver_conn.remove_termination_listener(term_callback)
                    except Exception:
                        pass
        except asyncio.CancelledError:
            # Pembatalan task listener (reap shutdown) bukan
            # kegagalan listener: menelannya mencatat peringatan
            # palsu lalu loop reconnect berjalan lagi selagi
            # proses berhenti (putaran 309 C2).
            raise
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

# Progres kelas penolakan sesi (putaran 104 C6): sukses job CLI
# non-berkala membuktikan antrean sesi bergerak, dan sukses
# sync_unconfigured ikut membuktikan sesi CLI berhasil dibuka
# (scan unconfigured membuka sesi CLI), walau ia berkala.
# sync_olt_metrics tetap di luar: sukses parsialnya bisa lahir dari
# fase SNMP saja selagi CLI mati, jadi bukan bukti sesi bebas.
SESSION_PROGRESS_TYPES = frozenset(
    (CLI_JOB_TYPES - PERIODIC_SYNC_JOBS) | {"sync_unconfigured"})

# Jendela bukti kredensial CLI masih benar: sukses sesi CLI
# SESSION_PROGRESS_TYPES dalam rentang ini membuktikan login
# perangkat diterima dengan kredensial yang sama, jadi penolakan
# login sesudahnya bukan kredensial salah melainkan penolakan
# sesaat sisi perangkat (batas sesi terpakai sesi di luar
# Nexfiber, mis. SmartOLT atau telnet manual, atau gangguan auth
# perangkat). Terukur produksi OLT 1159 2026-12-06: sync_unconfigured
# gagal SessionRefusedError "periksa kredensial" padahal sukses
# semenit sebelum dan sesudahnya dan tidak ada sesi CLI Nexfiber
# aktif. Jendela ini satu basis dengan tenggat penundaan
# (DEFER_MAX_AGE dari progres terakhir, putaran 122): jendela
# 15 menit yang lebih pendek dari tenggat 30 menit membuat
# penolakan login pada menit 16-30 jatuh ke kegagalan sungguhan
# walau tenggat penundaannya belum lewat dan perangkat sehat.
# Kredensial yang benar-benar berotasi tetap gagal jujur:
# progres berhenti, bukti dan tenggat kedaluwarsa bersama, dan
# batas absolut _defer_expired tetap jaring terakhirnya.
SESSION_CREDENTIAL_PROOF_WINDOW = DEFER_MAX_AGE

_cli_sessions: dict[str, int] = {}

def _is_session_refusal(exc: Exception) -> bool:
    """Alias definisi bersama di core.exceptions (dipakai juga endpoint baca
    live)."""
    return is_session_refusal(exc)


def _acquire_cli_slot(dkey: str) -> None:
    """Catat satu sesi CLI aktif. Tidak ada batas per OLT: sesi dibuka
    sebanyak job paralel yang berjalan, device yang menentukan batasnya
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
                              snmp_port=None, since=None) -> bool:
    """Ada aktivitas CLI lain untuk OLT ini selain job penilai?

    Enam sumber, dari yang termurah: hitungan sesi proses ini, job CLI
    lain yang running di DB (worker lain), kunci sesi tulis advisory
    (aksi langsung proses API atau worker lain), pendaftaran sesi
    baca live proses API (cli_read_session), cap berakhir sesi baca
    live sejak klaim penilai mulai (putaran 215 C2), dan job CLI lain
    yang selesai sejak klaim penilai mulai (sesi yang baru berakhir
    bisa menjadi penyebab penolakan ini, putaran 122). Tanpa sumber
    keempat, batas sesi device yang habis oleh bacaan live API
    (refresh-ip, tab Uplink) membuat penolakan sesi job worker
    dihitung kegagalan sungguhan alih-alih ditunda tanpa penalti
    (temuan putaran 56). Probe DB yang gagal menjawab True
    (putaran 212 C3): probe gagal adalah keadaan tidak diketahui,
    bukan bukti tidak ada sesi lain, dan menjawab False
    mengonsumsi percobaan serta menandai OLT unreachable atas
    penolakan yang bisa saja disebabkan sesi lain. Penundaan
    tanpa penalti yang lahir dari jawaban ini tetap berujung
    jujur: pemanggil memeriksa _defer_expired sebelum probe ini,
    dan batas absolutnya tidak bergantung probe mana pun."""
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
        if await cli_read_lock_held(db, dkey):
            return True
        # Sesi baca live API yang berakhir di dalam jendela klaim
        # penilai (putaran 215 C2): pg_locks di atas hanya melihat
        # sesi yang masih berjalan, sedangkan sesi baca yang
        # berakhir sesudah job ini mencoba login tetap bisa
        # menjadi penyebab penolakannya. Cap berakhir per
        # perangkat (cli_read_session) adalah buktinya.
        if await cli_read_ended_since(db, dkey, since):
            return True
        # Sesi yang baru berakhir di dalam jendela klaim penilai:
        # job lain selesai sesudah klaim ini mulai, jadi sesinya
        # aktif selama jendela eksekusi ini dan bisa menjadi
        # penyebab penolakan yang sedang dinilai.
        if await job_repo.exists_cli_job_finished_since(
                db, olt_id, job_id, since,
                tuple(SNMP_ONLY_JOBS | ACS_JOBS),
                host=host, cli_port=cli_port, snmp_port=snmp_port):
            return True
        # Thread zombie job CLI yang gagal sebelum klaim ini
        # mulai (putaran 323 C3): finished_at-nya mendahului
        # jendela klaim dan slot sesi proses sudah dilepas,
        # tetapi thread transportnya masih memegang slot sesi
        # perangkat sampai jendela zombie-nya berakhir.
        # Penolakan sesi di dalam jendela itu ditunda tanpa
        # penalti, bukan kegagalan sungguhan.
        return await job_repo.zombie_cli_session_active(
            db, olt_id, job_id,
            tuple(SNMP_ONLY_JOBS | ACS_JOBS),
            host=host, cli_port=cli_port, snmp_port=snmp_port)
    except Exception:
        log.warning("probe aktivitas CLI OLT %s gagal; penolakan sesi "
                    "ditunda tanpa penalti sampai probe pulih", olt_id)
        return True


async def _credentials_recently_proven(db, olt_id, job_id, host=None,
                                       cli_port=None, snmp_port=None) -> bool:
    """Kredensial CLI baris OLT ini terbukti diterima baru-baru ini?

    Sukses job SESSION_PROGRESS_TYPES pada baris OLT yang sama
    dalam SESSION_CREDENTIAL_PROOF_WINDOW membuktikan login CLI
    diterima dengan kredensial tersimpan baris ini. Sukses baris
    saudara seperangkat fisik tidak ikut membuktikan (putaran
    212 C4): kredensial tersimpan per baris, dan sesudah rotasi
    yang hanya memperbarui satu baris, sukses saudara membuat
    penolakan login baris berkredensial salah dinilai penolakan
    sesaat dan ditunda sampai batas absolut, bukan gagal jujur
    dalam hitungan menit. Progres tenggat penundaan tetap
    se-device (_defer_expired): selesainya job saudara
    memang membuktikan queue sesi device bergerak, hanya
    tidak membuktikan kredensial baris ini. Penolakan login
    sesudah bukti baris ini adalah penolakan sesaat sisi
    device (batas sesi di luar Nexfiber atau gangguan auth
    device), bukan kredensial salah: menundanya tanpa
    penalti mengikuti keputusan pemilik 2026-12-02, dan
    _defer_expired tetap menggagalkannya bila progres berhenti
    (kredensial benar-benar berotasi). Probe yang gagal
    menjawab False: tanpa bukti, penolakan tetap kegagalan
    sungguhan seperti sebelumnya."""
    if olt_id is None:
        return False
    try:
        # host/port sengaja tidak diteruskan: _last_progress_at
        # tanpa host menilai baris ini saja.
        last = await _last_progress_at(
            db, olt_id, job_id, SESSION_PROGRESS_TYPES)
    except Exception:
        log.warning("probe bukti kredensial OLT %s gagal; dianggap tidak terbukti",
                    olt_id)
        return False
    if last is None:
        return False
    # Sukses ber-cap masa depan bukan bukti login baru saja
    # diterima (putaran 200 C1): selisih negatifnya lolos
    # jendela bukti sampai masa depan itu lewat.
    age = datetime.now(UTC) - last
    return timedelta(0) <= age <= SESSION_CREDENTIAL_PROOF_WINDOW

def _concurrency() -> int:
    """Berapa job paralel per proses worker.

    Pool nyata 20+10 (core/db.py). Tiap job memegang koneksi sesi +
    sampai satu koneksi kunci CLI, ditambah heartbeat, listener, dan
    scheduler: batas 8 menyisakan ruang untuk API/scheduler/heartbeat
    (K10). Env di atas itu dijepit, bukan dihormati membabi buta."""
    # strict_int, bukan int() mentah (putaran 272 C2, kelas
    # 269 D8): int() menerima "1_0" dan digit Unicode sebagai
    # angka sah; env rusak harus jatuh ke default 8, bukan
    # terbaca sebagai konkurensi lain diam-diam.
    from app.core.payload_int import strict_int

    value = strict_int(os.environ.get("NEXFIBER_WORKER_CONCURRENCY", "8"))
    if value is None:
        value = 8
    return max(1, min(value, 8))

MAX_PARALLEL_JOBS = _concurrency()
_slots = asyncio.Semaphore(MAX_PARALLEL_JOBS)

async def claim_one() -> tuple[int, int | None, datetime | None] | None:
    async with _control_session() as db:
        job = await job_repo.claim_next(db, WORKER_NAME)
        await db.commit()
        # started_at klaim INI diteruskan ke run_job sebagai token fencing:
        # membaca ulang token dari baris saat eksekusi mulai membuat
        # eksekusi zombie mengadopsi token klaim baru dan menjalankan
        # handler bersamaan dengan klaim baru (perintah CLI tulis dobel).
        return (job.id, job.olt_id, job.started_at) if job else None

_TOKEN_UNSET = object()


def _handler_actually_started(job, claimed: bool) -> bool:
    """Handler klaim ini benar-benar sudah mulai, menurut penanda DB?

    Bendera lokal run_job dipasang True SEBELUM _execute berjalan,
    sedangkan penanda persisten handler_started_at baru ter-commit
    di _execute tepat sebelum handler dipanggil (putaran 179 C3).
    Pembatalan/galat di jendela antaranya (build_driver, commit
    penanda) membuat bendera lokal mengaku handler sudah mulai
    padahal perintah device tidak mungkin terkirim: jalur
    shutdown lalu menerminalkan job sekali-percobaan sebagai
    "perintah bisa sudah sampai device" dan jalur gagal
    menulis penanda divergensi ONU, sementara stale-release
    menilai keadaan DB yang sama persis sebagai klaim yatim
    pra-handler yang di-requeue tanpa penalti. Penanda DB adalah
    bukti yang sama untuk ketiga jalur pemulihan; bendera lokal
    hanya cadangan untuk baris/fake tanpa kolom penanda
    (putaran 188 C1)."""
    marker = getattr(job, "handler_started_at", _TOKEN_UNSET)
    if marker is _TOKEN_UNSET:
        return claimed
    return marker is not None


async def _stamp_zombie_for_olt(db, olt_id: int) -> None:
    """Cap zombie sesi tulis untuk satu OLT, dari identitasnya saja.

    Kelima titik cap di worker (shutdown dua cabang, _fail,
    _fail_fallback, _apply_failure_outcome) hanya membaca host,
    cli_port, dan snmp_port untuk device_key. Bentuk lama
    db.get(Olt, populate_existing=True) di tiap titik memuat
    entitas utuh: bytes kredensial terenkripsi dan JSONB
    cards/settings/capabilities/uplink ikut terbaca di jalur
    pemulihan kegagalan tanpa pernah dibaca (putaran 586 C/D).
    Bacaan kolom ini juga tidak menyentuh identity map, jadi
    instance Olt penuh pemanggil tidak teracuni loader options
    (kelas putaran 296). Baris OLT hilang berarti tanpa cap,
    sama seperti pemeriksaan olt is not None bentuk lama.
    """
    row = (await db.execute(
        select(Olt.host, Olt.cli_port, Olt.snmp_port)
        .where(Olt.id == olt_id))).first()
    if row is None:
        return
    await stamp_cli_write_zombie(device_key(
        row[0], olt_id, row[1], row[2]))


async def _check_job_onu_olt(db, onu_id: int, olt_id: int) -> None:
    """Pasangan (onu_id, olt_id) job cocok, dari olt_id ONU saja.

    Recheck di run_job hanya membaca onu.olt_id, tetapi bentuk lama
    db.get(Onu, job_onu_id) memuat entitas utuh di tiap job
    ber-onu_id: bytes kredensial terenkripsi (auth_password_enc,
    pppoe_password_enc) dan JSONB service_vlan_ids/
    service_port_indices/port_configs ikut terbaca tanpa pernah
    dibaca (putaran 589 C/D). Bacaan kolom ini juga selalu membaca
    baris ter-commit terbaru, bukan salinan identity map sesi.
    Baris hilang tetap NotFoundError, olt_id beda tetap
    ValidationAppError permanen, pesan sama persis bentuk lama.
    deleted_at sengaja tidak dinilai: delete_onu atas baris
    ter-soft-delete adalah sukses idempoten di handler.
    """
    row = (await db.execute(
        select(Onu.olt_id).where(Onu.id == onu_id))).first()
    if row is None:
        raise NotFoundError(f"ONU {onu_id} not found")
    if row[0] != olt_id:
        raise ValidationAppError(
            f"ONU {onu_id} belongs to OLT {row[0]}, "
            f"not OLT {olt_id}")


async def _load_job_creator(db, user_id: int):
    """Pembuat job untuk recheck wewenang, dari enam kolom saja.

    Recheck di run_job hanya membaca id/role/admin_id (lewat
    scope_olt_ids), deleted_at, is_active, must_change_password
    (putaran 606), dan role lagi untuk job khusus manager;
    bacaannya satu definisi bersama handler aktor lain di
    rbac.load_actor (putaran 590, disatukan putaran 593) supaya
    password_hash tidak termuat di tiap job ber-created_by dan
    bentuk aktor tidak menyimpang antarjalur.
    """
    return await load_actor(db, user_id, include_must_change=True)


async def _mark_olt_unreachable(db, olt_id: int, exc: Exception) -> None:
    """Penanda unreachable satu OLT, dari dua kolom tulis saja.

    Dua cabang _apply_failure_outcome (bukti konektivitas dan
    test_connection kedua protokol gagal) hanya menulis status dan
    last_error, tetapi bentuk lama db.get(Olt,
    populate_existing=True) memuat entitas utuh: bytes kredensial
    terenkripsi dan JSONB cards/settings/capabilities/uplink ikut
    terbaca di jalur gagal tanpa pernah dibaca (putaran 591 C/D).
    UPDATE ini berjalan di transaksi sesi yang sama dengan
    mark_failed sesudahnya, jadi atomiknya sama dengan mutasi
    instance bentuk lama: commit mark_failed yang menyimpan
    penanda, rollback rowcount-0-nya (klaim berpindah) membatalkan
    penanda juga. synchronize_session bawaan ORM UPDATE
    menyinkronkan instance Olt yang mungkin sudah ada di identity
    map sesi eksekusi, dan autoflush execute menulis perubahan
    belum-flush sebelumnya (job.attempts, penanda replace) di
    transaksi yang sama seperti SELECT populate_existing lama;
    tidak ada mutasi Olt belum-flush yang bisa terlewat karena
    _fail sudah rollback dan _fail_fallback memakai sesi segar.
    updated_at ikut lewat onupdate kolom. Baris OLT hilang berarti
    rowcount 0 tanpa galat, paritas pemeriksaan olt is not None.
    last_error tampil ke semua peran dalam cakupan: redaksi yang
    sama dengan raw_command/raw_output di titik tulis (putaran
    124)."""
    await db.execute(
        update(Olt).where(Olt.id == olt_id).values(
            status="unreachable",
            last_error=redacted_error_text(exc, limit=500)))


async def _requeue_on_shutdown(job_id: int, claim_token,
                               *, handler_started: bool = False,
                               job_type: str | None = None,
                               reason: str | None = None) -> None:
    """Selesaikan job in-flight saat worker shutdown.

    Sesi segar karena sesi run_job berada di tengah pembatalan.
    Hanya klaim yang masih running pada token ini yang disentuh
    (bersyarat token): klaim yang sudah berpindah atau job yang
    sudah tercatat terminal tidak disentuh. `reason` mengganti
    pesan requeue pra-handler untuk pemulihan yang bukan
    shutdown (batas fase recheck, putaran 185 C1): pesan
    "worker berhenti" untuk sebab lain menyesatkan operator.

    Job kelas sekali-percobaan (reboot/reset) yang handlernya
    sudah mulai TIDAK dikembalikan ke queue: perintah bisa
    sudah sampai device sebelum pembatalan, dan menjalankan
    ulang berarti reboot/reset dua kali. Job ditutup gagal jujur
    (keadaan device tidak diketahui). Pembatalan sebelum
    handler mulai tetap requeue tanpa penalti (putaran 110).
    """
    async with _control_session() as db:
        job = await db.get(Job, job_id, populate_existing=True)
        if job is None or job.status != "running":
            return
        token = job.started_at if claim_token is _TOKEN_UNSET else claim_token
        if job.started_at != token:
            return
        if _handler_actually_started(job, handler_started)\
                and (job_type or job.job_type)\
                in job_repo.SINGLE_ATTEMPT_JOB_TYPES:
            # Invarian kelas ditegakkan di titik pakai, bukan hanya
            # di enqueue: mark_failed menutup gagal hanya bila
            # attempts >= max_attempts, dan baris yang max_attempts-
            # nya tidak 1 (warisan/suntingan manual) akan di-retry
            # mark_failed sehingga reboot/reset berjalan dua kali
            # persis yang kelas ini ada untuk mencegah (putaran
            # 122). Pola yang sama dengan cabang permanen
            # _apply_failure_outcome.
            max_attempts = getattr(job, "max_attempts", None)
            if max_attempts is not None:
                job.attempts = max_attempts
            # Job sekali-percobaan tulis CLI (reboot_onu/
            # restore_factory) yang handlernya sudah mulai
            # meninggalkan thread transport yang belum terbukti
            # berakhir, sama seperti cabang requeue di bawah
            # (320 C1): tanpa cap zombie + error_code WorkerDied
            # penutupan terminal ini menghapus satu-satunya bukti
            # zombie, dan penulis berikutnya (worker lain/restart)
            # langsung membuka sesi config kedua di tengah thread
            # pertama (putaran 333 C1). Job ACS sekali-percobaan
            # tidak membuka sesi CLI, jadi tidak dicap.
            write_started = (job_type or job.job_type) in WRITE_CLI_JOBS
            if write_started and getattr(job, "olt_id", None):
                await _stamp_zombie_for_olt(db, job.olt_id)
            await job_repo.mark_failed(
                db, job,
                "Worker stopped while the job was running; the command may "
                "have reached the device and is not retried automatically. "
                "Check the ONU state before retrying.",
                error_code="WorkerDied" if write_started else None,
                started_at=token,
                # Handler sudah berjalan dan perintah bisa sudah
                # sampai perangkat: penanda divergensi yang sama
                # dengan kegagalan terminal jalur _fail (161 C1).
                mark_onu_divergence=True)
            return
        started = _handler_actually_started(job, handler_started)
        # Job tulis CLI yang handlernya sudah mulai: thread
        # transport eksekusi ini belum terbukti berakhir saat
        # pembatalan mendarat (watcher kunci ONU yang menang
        # balapan watcher kunci CLI tiba di sini sebagai
        # CancelledError, dan shutdown multi-worker mengantre
        # ulang selagi proses pertama masih drain). Requeue
        # jeda nol tanpa bukti zombie membuka sesi config
        # kedua di tengah thread pertama (putaran 320 C1).
        # Samakan dengan stale-release: lantai
        # TIMEOUT_THREAD_WINDOW menahan retry job ini,
        # error_code WorkerDied + cap zombie menahan penulis
        # berikutnya lintas proses. Job baca dan job yang
        # handlernya belum mulai tetap jeda nol.
        write_started = started and (
            job_type or job.job_type) in WRITE_CLI_JOBS
        if write_started and getattr(job, "olt_id", None):
            await _stamp_zombie_for_olt(db, job.olt_id)
        await job_repo.requeue_unpenalized(
            db, job,
            job_repo.TIMEOUT_THREAD_WINDOW if write_started
            else timedelta(0),
            reason or "Worker stopped; job returned to the queue",
            started_at=token,
            # Klaim berakhir karena worker berhenti/batas fase,
            # bukan penundaan: jangkar penundaan direset supaya
            # waktu worker mati tidak menghabiskan anggaran
            # penundaan klaim berikutnya (putaran 236 C6).
            reset_anchor=True,
            # Handler yang sudah mulai bisa sudah mengirim
            # perintah sebelum pembatalan: bukti sentuh
            # perangkatnya persisten walau attempts
            # dikembalikan requeue ini (299 C2).
            device_may_be_touched=started,
            error_code="WorkerDied" if write_started else None)


async def _recheck_timeout_requeue(job_id: int, claim_token,
                                   job_type: str | None) -> None:
    """Selesaikan klaim yang fase recheck-nya melewati tenggat.

    Di bawah batas berurutan: requeue tanpa penalti seperti
    sebelumnya, dengan penanda hitungan ikut commit requeue
    (pola _mark_session_refused). Pada batas: kegagalan
    dicatat terhitung lewat _apply_failure_outcome +
    mark_failed (fencing token yang sama dengan
    _fail_fallback), supaya stall recheck persisten berakhir
    gagal jujur alih-alih berputar tanpa batas (putaran 269
    C1). Handler belum mulai pada kedua cabang, jadi tidak
    ada penanda divergensi dan tidak ada bukti zombie:
    TimeoutError polos, bukan JobTimeoutError batas keras.
    """
    async with _control_session() as db:
        job = await db.get(Job, job_id, populate_existing=True)
        if job is None or job.status != "running":
            return
        token = job.started_at if claim_token is _TOKEN_UNSET else claim_token
        if job.started_at != token:
            return
        count = _recheck_timeouts(job) + 1
        if count < RECHECK_TIMEOUT_MAX_CONSECUTIVE:
            _set_recheck_timeouts(job, count)
            # Jangkar penundaan TIDAK direset (putaran 323
            # C4): siklus timeout-recheck -> lulus -> tunda
            # -> timeout mereset penghitung berurutan pada
            # keputusan tunda, jadi reset jangkar di sini
            # membuat batas absolut 2 jam tidak pernah
            # tercapai dan job pending tanpa batas. Waktu
            # recheck yang stall selagi worker hidup adalah
            # waktu tunggu eksekusi job ini; reset jangkar
            # tetap milik requeue shutdown (236 C6).
            await job_repo.requeue_unpenalized(
                db, job, timedelta(0),
                "Recheck phase exceeded the time limit; "
                "job returned to the queue",
                started_at=token)
            return
        _set_recheck_timeouts(job, 0)
        exc = TimeoutError(
            f"Recheck phase exceeded the time limit "
            f"{RECHECK_TIMEOUT_MAX_CONSECUTIVE} times in a row; "
            "the job could not start")
        await _apply_failure_outcome(db, job, exc)
        # TimeoutError polos dipetakan _apply_failure_outcome ke
        # pesan internal generik + traceback log (galat tak
        # terduga): sebab recheck-nya hilang dari error_message
        # operator (269 C8). Teks eksplisit ini statis dan aman;
        # akuntansi permanen/retry tetap dari
        # _apply_failure_outcome di atas.
        message = str(exc)
        await job_repo.mark_failed(
            db, job, message, _error_code_for(exc, job.job_type),
            started_at=token,
            min_delay=_retry_floor(exc, job.job_type),
            mark_onu_divergence=False)


async def _shutdown_requeue(job_id: int, claim_token,
                            handler_started: bool,
                            job_type: str | None,
                            reason: str | None = None) -> None:
    """Kembalikan job in-flight ke queue saat task dibatalkan.

    Satu definisi untuk jalur CancelledError dan jalur galat
    yang berubah bentuk selagi pembatalan berjalan (putaran
    119): ter-shield berbatas 5 detik lewat sesi segar
    (_requeue_on_shutdown). Gagal mengembalikan bukan alasan
    menelan pembatalan: stale-release tetap jaringnya."""
    try:
        await asyncio.wait_for(
            asyncio.shield(_requeue_on_shutdown(
                job_id, claim_token,
                handler_started=handler_started,
                job_type=job_type, reason=reason)),
            timeout=5.0)
    except Exception:
        log.warning(
            "job %s: pengembalian queue saat shutdown gagal; "
            "stale-release yang memulihkan", job_id, exc_info=True)


# Batas penutupan sesi eksekusi run_job (putaran 215 C3):
# penutupan sesi berjalan sesudah tenggat fase dan batas keras
# handler, di luar keduanya. close() mengembalikan koneksi ke
# pool (rollback + reset); pada koneksi yang stall per-koneksi
# await-nya menggantung selamanya, slot worker tidak pernah
# lepas, dan delapan kejadian menghentikan klaim walau jobnya
# sudah terminal (kelas yang sama dengan unlock advisory yang
# stall, putaran 179 C4). Melewati batas, penutupan diteruskan
# di latar belakang (koneksinya kembali ke pool saat selesai
# atau dibuang pool saat reset gagal) dan slot lepas sekarang.
SESSION_CLOSE_TIMEOUT_S = 10.0


async def _close_session_bounded(db, job_id: int) -> None:
    """Tutup sesi eksekusi berbatas; galat tutup tidak menimpa hasil job."""
    close = getattr(db, "close", None)
    if close is None:
        return
    close_task = asyncio.ensure_future(close())
    try:
        done, _pending = await asyncio.wait(
            {close_task}, timeout=SESSION_CLOSE_TIMEOUT_S)
    except asyncio.CancelledError:
        # Shutdown membatalkan penantian ini: penutupan tetap
        # diteruskan di latar belakang supaya koneksi tidak
        # bocor, pembatalannya diteruskan.
        close_task.add_done_callback(
            lambda t: t.exception() if not t.cancelled() else None)
        raise
    if not done:
        log.warning(
            "penutupan sesi job %s melewati batas %s detik; "
            "diteruskan di latar belakang",
            job_id, int(SESSION_CLOSE_TIMEOUT_S))
        close_task.add_done_callback(
            lambda t: t.exception() if not t.cancelled() else None)
        return
    if not close_task.cancelled():
        exc = close_task.exception()
        if exc is not None:
            log.warning("penutupan sesi job %s gagal: %s", job_id, exc)


@asynccontextmanager
async def _job_session(job_id: int):
    """Sesi eksekusi run_job dengan penutupan berbatas (215 C3).

    SessionLocal nyata mengembalikan AsyncSession (context
    manager yang mengembalikan dirinya); sesi palsu tes
    mengembalikan context manager pembungkus sesi. Keduanya
    dimasuki lewat __aenter__ supaya bentuknya sama, dan
    pembungkusnya ditutup sesudah sesi tertutup berbatas."""
    cm = SessionLocal()
    db = await cm.__aenter__()
    try:
        yield db
    finally:
        await _close_session_bounded(db, job_id)
        if db is not cm:
            try:
                await asyncio.wait_for(
                    cm.__aexit__(None, None, None),
                    SESSION_CLOSE_TIMEOUT_S)
            except Exception:
                log.warning("penutupan pembungkus sesi job %s gagal",
                            job_id, exc_info=True)


async def run_job(job_id: int, olt_id: int | None,
                  claim_token=_TOKEN_UNSET) -> None:
    """Whole body guarded: one bad job/OLT marks that job failed, never kills the worker.

    `claim_token` wajib dari claim_one pada jalur produksi (loop worker
    selalu meneruskannya). Nilai sentinel hanya untuk pemanggil langsung
    lama (tes): token diambil dari baris saat itu, tanpa jaminan fencing
    zombie — jalur produksi tidak pernah memakai sentinel.
    """
    async with _slots, _job_session(job_id) as db:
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
        job_first_claimed_at = None
        # Handler sudah mulai berjalan? Shutdown membedakan
        # pembatalan sebelum handler (requeue aman) dari sesudah
        # handler mulai (job sekali-percobaan ditutup gagal,
        # putaran 110).
        handler_started = False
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
        # tampak mati bagi stale-release (temuan putaran 56). Loop
        # ini satu-satunya heartbeat jalur produksi (putaran 98):
        # ia menutupi recheck, masa tunggu kunci, dan eksekusi
        # handler, jadi _execute_with_heartbeat dipanggil dengan
        # heartbeat=False dan tidak membuat loop kedua.
        hb_stop: asyncio.Event | None = None
        hb_task: asyncio.Task | None = None
        # Konteks kunci tulis per ONU yang dibuka manual (bukan
        # `async with`): cabang eksekusi di bawah kembali dari
        # banyak titik, jadi penutupnya wajib di finally run_job.
        onu_lock_cm = None
        # Batas fase non-handler (putaran 185 C1, lihat
        # RECHECK_TIMEOUT_S): recheck pra-handler dan pencatatan
        # kegagalan berjalan di bawah tenggat ini; tenggat
        # dimatikan tepat sebelum handler berjalan dan dipasang
        # ulang di kepala pencatatan kegagalan. Kedaluwarsa
        # tenggat dibedakan dari pembatalan shutdown lewat
        # phase_deadline.expired() di setiap penangan
        # CancelledError/cancelling() di bawah: pembatalan dari
        # tenggat sendiri tidak boleh dibaca sebagai shutdown
        # (requeue tanpa penalti untuk kegagalan handler yang
        # pencatatannya macet akan mengulang job deterministik
        # tanpa batas), melainkan jatuh ke penangan TimeoutError
        # luar yang memulihkan sesuai fasenya.
        phase_deadline = asyncio.timeout(RECHECK_TIMEOUT_S)
        failure_exc: Exception | None = None
        try:
            async with phase_deadline:
                try:
                    job = await db.get(Job, job_id)
                    if job is None:
                        return
                    job_type = job.job_type
                    job_created_at = getattr(job, "created_at", None)
                    job_first_claimed_at = getattr(job, "first_claimed_at", None)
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
                    # timeout_ms membatasi masa tunggu kunci (putaran 104 C7):
                    # FOR UPDATE tanpa batas menggantung selamanya di
                    # belakang transaksi pemegang kunci yang idle, dan
                    # heartbeat membuat job tidak pernah stale sehingga slot
                    # worker hilang permanen. Kunci sibuk sesudah percobaan
                    # habis jatuh ke baca tanpa kunci; kesegaran keadaan OLT
                    # dipulihkan refresh populate_existing di bawah, dan
                    # gerbang fencing + kunci fase tulis tetap menjaga
                    # eksekusi sesudah nonaktifkan commit.
                    olt, olt_locked = await olt_repo.try_lock_olt(
                        db, olt_id, timeout_ms=1000) if olt_id else (None, True)
                    if olt is None:
                        raise NotFoundError(f"Job {job_id} has no valid olt_id")
                    if not olt_locked\
                            and job_type in job_repo.DEVICE_WRITE_JOB_TYPES:
                        # Kunci OLT tidak terpegang dan job ini menulis
                        # perangkat: transaksi hapus/nonaktifkan bisa sedang
                        # memegang kunci itu dan commit sesudah recheck ini
                        # membaca keadaan lama, lalu handler tetap menyentuh
                        # perangkat OLT yang sudah dinyatakan terhapus
                        # (putaran 109). Kunci fase tulis hanya menjaga
                        # handler sinkron, bukan handler tulis perangkat.
                        # Tunda tanpa penalti seperti kunci tulis ONU; job
                        # baca tetap jalan karena gerbang fase tulis +
                        # fencing melindunginya.
                        if await _defer_expired(
                                db, job, job_repo.DEVICE_WRITE_JOB_TYPES,
                                created_at=job_created_at,
                                first_claimed_at=job_first_claimed_at,
                                olt_id=olt_id, job_id=job_id,
                                host=getattr(olt, "host", None),
                                cli_port=getattr(olt, "cli_port", None),
                                snmp_port=getattr(olt, "snmp_port", None)):
                            await _fail(db, job_id, DeferExpiredError(
                                "Job deferral exceeded the 30-minute limit; "
                                "the OLT lock never became free"),
                                claim_token)
                            return
                        log.info("kunci OLT %s sibuk; job tulis %s diantre ulang",
                                 olt_id, job_id)
                        await _defer_requeue(
                            db, job, job_id, claim_token,
                            busy_retry_delay(),
                            "Waiting for the OLT lock to become free for write recheck")
                        return
                    # Baca ulang keadaan OLT ter-commit terbaru: pada jalur
                    # kunci terpegang refresh ini membaca baris yang sama di
                    # bawah kunci transaksi ini; pada jalur baca tanpa kunci
                    # ia menutup jendela nonaktifkan yang commit di antara
                    # percobaan kunci dan titik ini.
                    olt = await db.get(Olt, olt_id, populate_existing=True)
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
                    # Pembersihan device ACS yatim (putaran 227 C1):
                    # job ini lahir dari penghapusan OLT/ONU dan
                    # menyasar device di GenieACS, jadi gerbang
                    # OLT terhapus/nonaktif dan recheck wewenang
                    # pembuat di bawah tidak berlaku untuknya —
                    # membatalkannya di sini membuat device yatim
                    # tidak pernah dibersihkan dan bisa terikat ke
                    # ONU berikutnya yang menerima IP manajemen
                    # yang sama. Payload-nya hanya ditulis jalur
                    # sistem enqueue_device_cleanup; penjaga adopsi
                    # ulang handler tetap menilai ONU yang hidup
                    # lagi sebelum menghapus.
                    acs_cleanup = job_repo.is_acs_cleanup_job(job)
                    # OLT deleted/nonaktif: job pending yang terlanjur terklaim dibatalkan,
                    # bukan gagal — dan job yang sudah running tidak dihentikan paksa di
                    # tengah perintah CLI (tidak ada cancellation token); yang bisa
                    # dihentikan hanyalah job yang belum mulai dieksekusi.
                    if not acs_cleanup and (
                            olt.deleted_at is not None or not olt.is_active):
                        await job_repo.cancel_claimed(
                            db, job,
                            "Cancelled: OLT deleted/deactivated before execution",
                            started_at=claim_token)
                        return
                    # Validasi ulang cakupan pembuat job: antrean bisa menunggu
                    # lama, dan dalam jeda itu pembuatnya bisa dinonaktifkan,
                    # dihapus, kehilangan OLT ini (transfer pemilik, akses
                    # dicabut), atau wajib ganti kata sandi (reset admin
                    # menyalakan must_change_password, yang menangguhkan
                    # wewenang sesinya di semua endpoint; putaran 606).
                    # Job pengguna yang cakupannya sudah tidak berlaku
                    # dibatalkan, bukan dieksekusi dengan wewenang sistem.
                    # Job sistem terjadwal (created_by kosong) tidak terpengaruh.
                    # Pembersihan ACS yatim juga dikecualikan: ia
                    # pekerjaan sistem sesudah penghapusan, bukan
                    # aksi atas wewenang pembuatnya (227 C1).
                    if job.created_by is not None and not acs_cleanup:
                        creator = await _load_job_creator(db, job.created_by)
                        scope = scope_olt_ids(creator) if creator is not None else None
                        in_scope = (
                            creator is not None
                            and creator.deleted_at is None
                            and creator.is_active is True
                            and not getattr(
                                creator, "must_change_password", False)
                            and (scope is None
                                 or await db.scalar(select(Olt.id).where(
                                     Olt.id == olt.id, Olt.id.in_(scope))) is not None)
                        )
                        if not in_scope:
                            await job_repo.cancel_claimed(
                                db, job,
                                "Cancelled: job creator is no longer authorized for this OLT",
                                started_at=claim_token)
                            return
                        # Peran pembuat diperiksa ulang untuk job khusus
                        # manager: cakupan OLT saja tidak cukup sesudah
                        # penurunan peran (putaran 107 C3). Reboot
                        # massal berpenanda bulk ikut dinilai manager
                        # (putaran 236 C5): tipenya reboot_onu yang
                        # sama dengan reboot satuan User yang sah,
                        # jadi daftar tipe saja tidak bisa
                        # membedakannya.
                        _payload = job.payload if isinstance(
                            getattr(job, "payload", None), dict) else {}
                        # Pengecualian wan_mode cermin enqueue putaran
                        # 214: aksi onu-mode metode TR-069 mengantrekan
                        # tr069_set_params section wan_mode atas nama
                        # User yang memang berhak ubah mode (PRD 3.7),
                        # tetapi recheck ini membatalkan semuanya
                        # karena tipenya manager-only — perubahan WAN
                        # User tidak pernah sampai ACS (putaran 260).
                        # Aman: User tidak bisa mengantrekan set-params
                        # langsung (router + service manager-only tanpa
                        # bendera internal onu-mode), dan handler
                        # mengeksekusi persis section payload ini;
                        # cakupan OLT pembuat tetap dinilai di atas.
                        _user_wan_mode = (
                            job.job_type == "tr069_set_params"
                            and _payload.get("section") == "wan_mode")
                        _manager_only = (
                            (job.job_type in MANAGER_JOB_TYPES
                             and not _user_wan_mode)
                            or (job.job_type == "reboot_onu"
                                and _payload.get("bulk") is True))
                        if _manager_only\
                                and creator.role not in MANAGERS:
                            await job_repo.cancel_claimed(
                                db, job,
                                "Cancelled: job creator is no longer authorized to "
                                "run this manager-only action",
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
                        await _check_job_onu_olt(db, job_onu_id, olt.id)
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
                    # Job cleanup ACS tidak membawa onu_id (putaran
                    # 236 C2) tetapi tetap mengubah keadaan device
                    # ONU asalnya: kunci tulisnya memakai
                    # cleanup_onu_id payload supaya cleanup tidak
                    # menyisip di tengah tr069_push ONU yang sama.
                    lock_onu_id = job_onu_id
                    if lock_onu_id is None and acs_cleanup:
                        _payload = job.payload if isinstance(
                            getattr(job, "payload", None), dict) else {}
                        _cleanup_onu = _payload.get("cleanup_onu_id")
                        if isinstance(_cleanup_onu, int)\
                                and not isinstance(_cleanup_onu, bool)\
                                and _cleanup_onu > 0:
                            lock_onu_id = _cleanup_onu
                    if job_type in job_repo.DEVICE_WRITE_JOB_TYPES\
                            and lock_onu_id is not None:
                        onu_lock_cm = onu_write_lock(lock_onu_id)
                        try:
                            onu_lock_got = await onu_lock_cm.__aenter__()
                        except (TimeoutError, LockLostError):
                            # Akuisisi kunci gagal karena pool/DB
                            # stall (269 C7): handler belum mulai
                            # dan perintah belum terkirim, jadi
                            # semantiknya penundaan tanpa penalti
                            # seperti kunci sibuk di bawah, bukan
                            # kegagalan terhitung. Tenggat fase
                            # sendiri tetap milik penangan luar.
                            if phase_deadline.expired():
                                raise
                            onu_lock_cm = None
                            onu_lock_got = False
                        if not onu_lock_got:
                            if await _defer_expired(
                                    db, job, job_repo.DEVICE_WRITE_JOB_TYPES,
                                    created_at=job_created_at,
                                first_claimed_at=job_first_claimed_at,
                                    olt_id=olt_id, job_id=job_id,
                                    host=olt_host, cli_port=olt_cli_port,
                                    snmp_port=olt_snmp_port):
                                await _fail(db, job_id, DeferExpiredError(
                                    "Job deferral exceeded the 30-minute limit; "
                                    "this ONU device write action never became free"),
                                    claim_token)
                                return
                            log.info("ONU %s sedang diubah job tulis lain; "
                                     "job %s diantre ulang", lock_onu_id, job_id)
                            await _defer_requeue(
                                db, job, job_id, claim_token,
                                busy_retry_delay(),
                                "Waiting for this ONU device write action to finish")
                            return
                    async def _defer_if_zombie_write_active(
                            job_types, what: str) -> bool:
                        """Tunda tanpa penalti bila thread zombie tulis aktif.

                        Recheck sesudah klaim (putaran 307 C2):
                        gerbang klaim menilai jendela zombie
                        pada saat klaim, tetapi cap zombie
                        tulis sinkron bisa lahir sesudahnya —
                        aksi langsung API yang berjalan selagi
                        worker di fase recheck dibatalkan dan
                        capnya terpasang, kunci CLI/ONU lepas,
                        lalu worker memperoleh kunci dan
                        handler-nya membuka sesi config kedua
                        (atau mengubah perangkat lewat ACS)
                        selagi thread zombie masih mungkin
                        mengirim perintah. Probe yang sama
                        dengan jalur tulis langsung API
                        (182 C3) dinilai ulang tepat sebelum
                        handler jalan; probe yang gagal bukan
                        bukti zombie (pola _defer_expired).
                        True = job sudah ditunda/digagalkan,
                        pemanggil kembali.
                        """
                        try:
                            active = await job_repo.timeout_zombie_write_active(
                                db, olt_id=olt_id, host=olt_host,
                                cli_port=olt_cli_port,
                                snmp_port=olt_snmp_port)
                        except Exception:
                            log.warning(
                                "probe zombie job %s gagal; dianggap "
                                "tidak aktif", job_id)
                            return False
                        if not active:
                            return False
                        if await _defer_expired(
                                db, job, job_types,
                                created_at=job_created_at,
                                first_claimed_at=job_first_claimed_at,
                                olt_id=olt_id, job_id=job_id,
                                host=olt_host, cli_port=olt_cli_port,
                                snmp_port=olt_snmp_port):
                            await _fail(db, job_id, DeferExpiredError(
                                "Job deferral exceeded the 30-minute "
                                f"limit; {what}"), claim_token)
                            return True
                        log.info(
                            "thread zombie tulis OLT %s masih mungkin "
                            "hidup; job %s diantre ulang",
                            olt_id, job_id)
                        await _defer_requeue(
                            db, job, job_id, claim_token,
                            busy_retry_delay(),
                            "Waiting for the previous OLT write "
                            "session to finish")
                        return True

                    # Sampler trafik ikut ditunda di belakang job tulis
                    # operator seperti sinkron berkala lain (keputusan
                    # 2026-12-05: beban sinkron tidak memperlambat aksi
                    # operator), tetapi semantik retry-nya tidak berubah:
                    # ia bukan anggota PERIODIC_SYNC_JOBS, jadi kegagalan
                    # sesaatnya tetap retry dengan backoff, bukan terminal
                    # per tick.
                    if (job.job_type in PERIODIC_SYNC_JOBS
                            or job.job_type == "sample_onu_traffic")\
                            and await _defer_periodic_behind_write(
                            db, job, olt_id, job_id, claim_token,
                            created_at=job_created_at,
                            first_claimed_at=job_first_claimed_at,
                            host=olt_host,
                            cli_port=olt_cli_port,
                            snmp_port=olt_snmp_port):
                        return
                    if job.job_type in ACS_JOBS:
                        # Kandidat ACS pengubah perangkat ikut
                        # recheck zombie sesudah klaim (307 C2):
                        # kunci tulis ONU di atas lepas saat
                        # aksi sinkron batal, dan handler ACS
                        # tidak boleh mengubah perangkat di
                        # dalam jendela cap zombie-nya.
                        if job.job_type in job_repo.DEVICE_WRITE_JOB_TYPES\
                                and await _defer_if_zombie_write_active(
                                    job_repo.DEVICE_WRITE_JOB_TYPES,
                                    "this ONU device write action "
                                    "never became free"):
                            return
                        # ACS/NBI murni: jalan langsung tanpa slot/lock CLI.
                        handler_started = True
                        # Handler berjalan di bawah batas kerasnya sendiri:
                        # tenggat fase dimatikan di sini (185 C1).
                        phase_deadline.reschedule(None)
                        await _execute_with_heartbeat(db, job, olt, claim_token,
                                                      heartbeat=False)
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
                                first_claimed_at=job_first_claimed_at,
                                    olt_id=olt_id, job_id=job_id,
                                    host=olt_host, cli_port=olt_cli_port,
                                    snmp_port=olt_snmp_port,
                                    # Sukses SNMP berkala membuktikan kunci
                                    # SNMP berputar: progres kelas ini semua
                                    # SNMP_ONLY_JOBS, bukan hanya sampler
                                    # (putaran 104 C6).
                                    progress_types=SNMP_ONLY_JOBS):
                                await _fail(db, job_id, DeferExpiredError(
                                    "Job deferral exceeded the 30-minute limit; "
                                    "this OLT SNMP sync never became free"),
                                    claim_token)
                                return
                            await _defer_requeue(
                                db, job, job_id, claim_token,
                                busy_retry_delay(),
                                "This OLT SNMP sync is currently running")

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
                            handler_started = True
                            # Handler berjalan di bawah batas kerasnya sendiri:
                            # tenggat fase dimatikan di sini (185 C1).
                            phase_deadline.reschedule(None)
                            await _execute_with_heartbeat(db, job, olt, claim_token,
                                                          lock=lock, heartbeat=False)
                        return
                    # Job CLI: baca berjalan paralel tanpa batas sesi per OLT (perangkat
                    # yang menentukan batasnya lewat penolakan sesi); tulis diserialkan
                    # kunci advisory lintas proses (satu sesi config aktif).
                    _acquire_cli_slot(dkey)
                    try:
                        if job.job_type in WRITE_CLI_JOBS:
                            async def _run_write_cli_locked(acquired):
                                nonlocal handler_started
                                if not acquired:
                                    if await _defer_expired(
                                            db, job, WRITE_CLI_JOBS,
                                            created_at=job_created_at,
                                            first_claimed_at=job_first_claimed_at,
                                            olt_id=olt_id, job_id=job_id,
                                            host=olt_host,
                                            cli_port=olt_cli_port,
                                            snmp_port=olt_snmp_port):
                                        await _fail(db, job_id, DeferExpiredError(
                                            "Job deferral exceeded the 30-minute limit; "
                                            "this OLT CLI write session never became free"),
                                            claim_token)
                                        return
                                    log.info("OLT %s sedang dipakai sesi tulis CLI lain; job %s diantre ulang",
                                             olt_id, job_id)
                                    await _defer_requeue(
                                        db, job, job_id, claim_token,
                                        busy_retry_delay(),
                                        "Waiting for the OLT CLI session currently in use")
                                    return
                                # Recheck zombie di dalam kunci
                                # (307 C2, cermin probe jalur
                                # langsung 182 C3): cap yang lahir
                                # sesudah klaim tidak boleh
                                # dilewati hanya karena kunci
                                # advisory sudah terpegang.
                                if await _defer_if_zombie_write_active(
                                        WRITE_CLI_JOBS,
                                        "this OLT CLI write session "
                                        "never became free"):
                                    return
                                handler_started = True
                                # Handler berjalan di bawah batas kerasnya sendiri:
                                # tenggat fase dimatikan di sini (185 C1).
                                phase_deadline.reschedule(None)
                                await _execute_with_heartbeat(db, job, olt, claim_token,
                                                      heartbeat=False)

                            try:
                                async with olt_cli_lock(dkey) as acquired:
                                    await _run_write_cli_locked(acquired)
                            except (TimeoutError, LockLostError):
                                # Akuisisi kunci gagal (pool/DB
                                # stall) atau kunci hilang sebelum
                                # handler mulai (269 C7/C4):
                                # perintah belum terkirim, tunda
                                # tanpa penalti seperti kunci
                                # sibuk. Sesudah handler mulai
                                # galatnya milik _fail (cap zombie
                                # + lantai retry); tenggat fase
                                # milik penangan luar.
                                if handler_started or phase_deadline.expired():
                                    raise
                                if await _defer_expired(
                                        db, job, WRITE_CLI_JOBS,
                                        created_at=job_created_at,
                                        first_claimed_at=job_first_claimed_at,
                                        olt_id=olt_id, job_id=job_id,
                                        host=olt_host,
                                        cli_port=olt_cli_port,
                                        snmp_port=olt_snmp_port):
                                    await _fail(db, job_id, DeferExpiredError(
                                        "Job deferral exceeded the 30-minute limit; "
                                        "this OLT CLI write session never became free"),
                                        claim_token)
                                    return
                                log.info("akuisisi kunci CLI job %s gagal; "
                                         "diantre ulang", job_id)
                                await _defer_requeue(
                                    db, job, job_id, claim_token,
                                    busy_retry_delay(),
                                    "Waiting for the OLT CLI write lock")
                                return
                        else:
                            handler_started = True
                            # Handler berjalan di bawah batas kerasnya sendiri:
                            # tenggat fase dimatikan di sini (185 C1).
                            phase_deadline.reschedule(None)
                            await _execute_with_heartbeat(db, job, olt, claim_token,
                                                      heartbeat=False)
                    finally:
                        # Sinkron dan memakai olt_id tangkapan parameter:
                        # pelepasan tidak boleh bergantung pada atribut ORM
                        # atau titik await, keduanya bisa gagal tepat pada
                        # jalur pembatalan/flush-gagal yang paling membutuhkan
                        # pelepasan ini.
                        _release_cli_slot(dkey)
                except asyncio.CancelledError:
                    # Pembatalan dari tenggat fase sendiri (185 C1)
                    # bukan shutdown: penangan TimeoutError luar
                    # yang memulihkan sesuai fasenya.
                    if phase_deadline.expired():
                        raise
                    # Shutdown worker membatalkan task ini (putaran 107 C5):
                    # tanpa pengembalian eksplisit job tertinggal running
                    # sampai stale-release 5 menit dan satu attempt terbuang
                    # untuk penghentian yang bukan kegagalan job. Kembalikan
                    # ke antrean tanpa penalti lewat sesi segar ter-shield
                    # berbatas waktu; fencing token menjaga klaim pengganti
                    # tidak ikut tertarik. Gagal mengembalikan bukan alasan
                    # menelan pembatalan: stale-release tetap jaringnya.
                    await _shutdown_requeue(job_id, claim_token,
                                            handler_started, job_type)
                    raise
                except Exception as exc:
                    failure_exc = exc
                    # Pencatatan kegagalan adalah fase non-handler
                    # kedua: pasang ulang tenggat fase untuknya
                    # (185 C1). Kepala blok ini sinkron sampai
                    # reschedule, jadi tenggat recheck tidak bisa
                    # kedaluwarsa di antaranya.
                    phase_deadline.reschedule(
                        asyncio.get_running_loop().time()
                        + RECHECK_TIMEOUT_S)
                    # Pembatalan shutdown yang berubah bentuk di tengah
                    # flush handler (PendingRollbackError dan kawan-kawan)
                    # sampai di sini sebagai Exception biasa, bukan
                    # CancelledError: mencatatnya lewat _fail membuang
                    # satu attempt dan menulis sebab "kesalahan internal"
                    # untuk penghentian yang bukan kegagalan job (journal
                    # 2026-12-06 job 136055). cancelling()>0 berarti task
                    # ini memang sedang dibatalkan: perlakukan persis
                    # jalur CancelledError di atas.
                    _task = asyncio.current_task()
                    if _task is not None and _task.cancelling() > 0:
                        await _shutdown_requeue(job_id, claim_token,
                                                handler_started, job_type)
                        raise asyncio.CancelledError() from exc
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
                    except asyncio.CancelledError:
                        # Pembatalan dari tenggat fase sendiri
                        # (185 C1): penangan TimeoutError luar yang
                        # mencatat kegagalan lewat sesi segar.
                        if phase_deadline.expired():
                            raise
                        # Pembatalan yang tiba di rollback ini (shutdown
                        # sesudah pemeriksaan cancelling di kepala blok)
                        # lolos dari except Exception di bawah
                        # (CancelledError adalah BaseException) dan
                        # melewati _shutdown_requeue: job tertinggal
                        # running sampai stale-release 15 menit
                        # memulihkannya. Kembalikan sekarang tanpa
                        # penalti (putaran 155 C1).
                        await _shutdown_requeue(job_id, claim_token,
                                                handler_started, job_type)
                        raise
                    except Exception:
                        pass
                    if isinstance(exc, OltDeletedDuringJob):
                        # Hapus/nonaktifkan OLT membatalkan job baca ini
                        # dan fase tulis handler berhenti di kunci fase:
                        # bukan kegagalan. Job yang ada di snapshot
                        # cancel_running_for_olt sudah cancelled, tetapi
                        # job yang diklaim sesudah snapshot itu diambil
                        # (klaim tidak mengambil kunci baris OLT, job
                        # baca lanjut tanpa kunci dan recheck-nya membaca
                        # OLT yang masih tampak aktif sebelum commit
                        # hapus) tidak ada di daftar batal: tanpa
                        # penandaan di sini ia tertinggal running sampai
                        # stale-release, lalu bisa ditutup failed/
                        # WorkerDied padahal sebabnya pembatalan hapus
                        # OLT (putaran 233 C2). cancel_claimed bersyarat
                        # token klaim: job yang sudah dibatalkan snapshot
                        # atau klaimnya berpindah tidak tersentuh.
                        fresh = await db.get(
                            Job, job_id, populate_existing=True)
                        if fresh is not None\
                                and fresh.status == "running"\
                                and fresh.started_at == claim_token:
                            await job_repo.cancel_claimed(
                                db, fresh,
                                "Cancelled: OLT deleted/deactivated "
                                "while the job was running",
                                started_at=claim_token)
                        log.info("job %s berhenti: OLT terhapus selagi berjalan",
                                 job_id)
                        return
                    if isinstance(exc, LockLostError) and not handler_started:
                        # Kunci sesi hilang sebelum handler mulai
                        # (watcher 269 C4): perintah belum terkirim,
                        # jadi semantiknya penundaan tanpa penalti
                        # seperti kunci sibuk, bukan kegagalan
                        # terhitung ber-cap zombie. Kunci hilang
                        # sesudah handler mulai jatuh ke _fail:
                        # thread transport bisa masih mengirim.
                        if await _defer_expired(
                                db, job, WRITE_CLI_JOBS,
                                created_at=job_created_at,
                                first_claimed_at=job_first_claimed_at,
                                olt_id=olt_id, job_id=job_id,
                                host=olt_host, cli_port=olt_cli_port,
                                snmp_port=olt_snmp_port):
                            await _fail(db, job_id, DeferExpiredError(
                                "Job deferral exceeded the 30-minute "
                                "limit; the write session lock kept "
                                "being lost"), claim_token)
                            return
                        log.info("kunci sesi job %s hilang sebelum "
                                 "handler mulai; diantre ulang", job_id)
                        await _defer_requeue(
                            db, job, job_id, claim_token,
                            busy_retry_delay(),
                            "The write session lock was lost before "
                            "the job could start")
                        return
                    # Penilaian penolakan sesi dibungkus pembatalan
                    # (putaran 155 C1): pembatalan yang tiba di probe/
                    # db.get blok ini lolos sebagai CancelledError
                    # (BaseException, tidak tertangkap except
                    # Exception) dan melewati _shutdown_requeue,
                    # meninggalkan job running sampai stale-release.
                    # Bungkus ini mengembalikannya tanpa penalti,
                    # sama seperti pembatalan di handler.
                    deferred_reason = None
                    try:
                        # OLT menolak sesi baru selagi sesi lain aktif: tunda sampai ada
                        # yang selesai, bukan gagal (keputusan pemilik 2026-12-02).
                        # Tanpa sesi lain aktif, kegagalan yang sama adalah
                        # kegagalan sungguhan dan jatuh ke _fail seperti biasa —
                        # kecuali penolakan LOGIN yang kredensialnya terbukti
                        # diterima baru-baru ini: penolakan login sesudah bukti
                        # itu adalah penolakan sesaat sisi perangkat (sesi di
                        # luar Nexfiber memakai batas sesi perangkat), bukan
                        # kredensial salah, dan menggagalkannya dengan pesan
                        # "periksa kredensial" menyesatkan operator (putaran
                        # 122, bukti OLT 1159). Bukti kredensial hanya membantah
                        # penolakan login: koneksi ditolak/timeout tanpa sesi
                        # lain tetap kegagalan sungguhan yang menandai OLT
                        # tidak terjangkau, bukan ditunda seolah sesi sibuk.
                        if (job is not None and job_type not in SNMP_ONLY_JOBS
                                and job_type not in ACS_JOBS
                                and _is_session_refusal(exc)
                                and not await _defer_expired(
                                    db, job, CLI_JOB_TYPES,
                                    created_at=job_created_at,
                                    first_claimed_at=job_first_claimed_at, olt_id=olt_id,
                                    job_id=job_id, host=olt_host,
                                    cli_port=olt_cli_port,
                                    snmp_port=olt_snmp_port,
                                    progress_types=SESSION_PROGRESS_TYPES)):
                            other_active = await _other_cli_activity(
                                db, olt_id, job_id,
                                device_key(olt_host, olt_id, olt_cli_port, olt_snmp_port),
                                host=olt_host,
                                cli_port=olt_cli_port,
                                snmp_port=olt_snmp_port,
                                since=claim_token if claim_token is not _TOKEN_UNSET
                                else None)
                            cred_proven = (not other_active
                                           and is_auth_refusal(exc)
                                           and await _credentials_recently_proven(
                                               db, olt_id, job_id, host=olt_host,
                                               cli_port=olt_cli_port,
                                               snmp_port=olt_snmp_port))
                            if other_active or cred_proven:
                                job = await db.get(Job, job_id, populate_existing=True)
                                if job is not None and job.status == "running":
                                    reason = (
                                        "OLT briefly rejected the CLI login even though "
                                        "credentials were recently proven accepted; "
                                        "deferred without penalty"
                                        if cred_proven else
                                        "OLT rejected a new CLI session; deferred "
                                        "until another session finishes")
                                    log.info("OLT %s menolak sesi CLI job %s; %s",
                                             olt_id, job_id,
                                             "login ditolak sesaat, kredensial "
                                             "terbukti benar" if cred_proven
                                             else "ditunda sampai sesi lain selesai")
                                    deferred_reason = reason
                                    if job_type in PERIODIC_SYNC_JOBS\
                                            or job_type == "sample_onu_traffic":
                                        # Penanda percobaan untuk
                                        # gerbang escape kelaparan
                                        # (putaran 263 C4): requeue
                                        # membersihkan cap klaim
                                        # baris ini, jadi tanpa
                                        # penanda escape menyala
                                        # ulang tiap klaim.
                                        _mark_session_refused(job)
                                    # Handler klaim ini berjalan
                                    # sampai penolakan sesi: recheck
                                    # lulus, hitungan timeout recheck
                                    # tidak lagi berurutan (269 C8).
                                    _set_recheck_timeouts(job, 0)
                                    await job_repo.requeue_unpenalized(
                                        db, job, busy_retry_delay(), reason,
                                        started_at=claim_token,
                                        device_may_be_touched=
                                        _session_refusal_touched(job_type))
                                    return
                    except asyncio.CancelledError:
                        if phase_deadline.expired():
                            raise
                        await _shutdown_requeue(job_id, claim_token,
                                                handler_started, job_type)
                        raise
                    except Exception:
                        # Galat DB di tengah penilaian penolakan sesi
                        # (db.get/requeue sesudah keputusan tunda, atau
                        # probe yang tidak menelan galatnya) tidak boleh
                        # lolos dari blok ini: job tertinggal running
                        # sampai stale-release, yang me-requeue-nya
                        # TANPA mengembalikan attempts (penundaan tanpa
                        # penalti berubah jadi percobaan gagal) dan
                        # menerminalkan kelas sekali-percobaan sebagai
                        # WorkerDied padahal perintah belum terkirim
                        # (putaran 179 C2). Keputusan tunda yang sudah
                        # diambil dicoba sekali lagi lewat sesi segar
                        # (pola _fail_fallback); requeue ter-fencing
                        # token klaim jadi commit ambigu percobaan
                        # pertama tidak tertimpa. Penilaian yang belum
                        # sampai keputusan jatuh ke _fail di bawah:
                        # kegagalan tercatat jujur pada siklus yang sama.
                        log.warning("penilaian penolakan sesi job %s gagal; "
                                    "jatuh ke pencatatan kegagalan", job_id,
                                    exc_info=True)
                        if deferred_reason is not None and await _requeue_deferred_fresh(
                                job_id, claim_token, deferred_reason,
                                device_may_be_touched=
                                _session_refusal_touched(job_type)):
                            return
                    # Pembatalan bisa tiba sesudah pemeriksaan cancelling
                    # di kepala blok except ini dan berubah bentuk di
                    # await blok ini (pola putaran 119: sesi yang
                    # ter-cancel menjawab galat lain): nilai ulang
                    # sebelum mencatat kegagalan, supaya penghentian
                    # tidak tercatat sebagai kegagalan job.
                    _task = asyncio.current_task()
                    # cancelling()>0 dari tenggat fase sendiri
                    # (185 C1) bukan shutdown: kedaluwarsa tenggat
                    # jatuh ke penangan TimeoutError luar.
                    if _task is not None and _task.cancelling() > 0\
                            and not phase_deadline.expired():
                        await _shutdown_requeue(job_id, claim_token,
                                                handler_started, job_type)
                        raise asyncio.CancelledError() from exc
                    log.warning("job %s (%s) failed: %s", job_id,
                                job_type if job_type is not None else "?", exc)
                    try:
                        await _fail(db, job_id, exc, claim_token,
                                    handler_started=handler_started)
                    except asyncio.CancelledError:
                        if phase_deadline.expired():
                            raise
                        # Pembatalan di tengah pencatatan kegagalan lolos
                        # dari except Exception di bawah dan melewati
                        # _shutdown_requeue (putaran 155 C1): job
                        # dikembalikan ke antrean seperti shutdown lain,
                        # bukan menunggu stale-release.
                        await _shutdown_requeue(job_id, claim_token,
                                                handler_started, job_type)
                        raise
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
                        try:
                            await _fail_fallback(
                                job_id, exc, claim_token,
                                handler_started=handler_started)
                        except asyncio.CancelledError:
                            if phase_deadline.expired():
                                raise
                            await _shutdown_requeue(job_id, claim_token,
                                                    handler_started, job_type)
                            raise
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
                        except LockLostError:
                            # Kunci ONU terbukti hilang selama
                            # handler berjalan (konversi watcher
                            # di generator kunci). Hasil job sudah
                            # tercatat di atas; jalur pembatalan
                            # watcher ini melewati _shutdown_requeue
                            # yang kini memasang lantai + cap
                            # zombie untuk job tulis handler-started
                            # (putaran 320 C1), jadi di sini cukup
                            # dicatat sebabnya dengan benar, bukan
                            # sebagai kegagalan melepas kunci.
                            log.warning(
                                "kunci tulis ONU job %s hilang selama "
                                "handler berjalan", job_id)
                        except Exception:
                            log.warning("kunci tulis ONU job %s gagal dilepas",
                                        job_id, exc_info=True)
                    if hb_task is not None and hb_stop is not None:
                        await _stop_heartbeat(hb_stop, hb_task, job_id)
        except TimeoutError:
            if not phase_deadline.expired():
                raise
            # Tenggat fase tercapai. Pemulihan per fase: recheck
            # yang macet mengembalikan job ke antrean tanpa
            # penalti (handler belum mulai, fencing token
            # menjaga commit ambigu cabang recheck); pencatatan
            # kegagalan yang macet dicoba sekali lagi lewat sesi
            # segar berbatas (_fail_fallback ter-fencing, jadi
            # pencatatan yang sebenarnya sudah commit tidak
            # tertimpa); handler yang sudah selesai tidak perlu
            # apa-apa karena hasilnya tercatat di _execute.
            # Pembatalan eksternal yang balapan dengan tenggat
            # tetap dihormati sesudah pemulihan.
            _task = asyncio.current_task()
            _external_cancel = _task is not None and _task.cancelling() > 0
            if failure_exc is not None:
                # Ada kegagalan yang sedang dicatat (handler atau
                # recheck): catat lewat sesi segar, jangan
                # antre-ulang tanpa penalti yang akan mengulang
                # kegagalan deterministik yang sama.
                log.warning(
                    "job %s: pencatatan kegagalan melewati batas %s "
                    "detik; mencoba sesi segar",
                    job_id, int(RECHECK_TIMEOUT_S))
                try:
                    await asyncio.wait_for(
                        asyncio.shield(_fail_fallback(
                            job_id, failure_exc, claim_token,
                            handler_started=handler_started)),
                        timeout=10.0)
                except Exception:
                    log.warning(
                        "job %s: pencatatan kegagalan cadangan juga "
                        "gagal; stale-release yang memulihkan",
                        job_id, exc_info=True)
            elif not handler_started:
                log.warning(
                    "job %s: fase recheck melewati batas %s detik; "
                    "dikembalikan ke queue tanpa penalti",
                    job_id, int(RECHECK_TIMEOUT_S))
                # Ter-shield berbatas seperti _shutdown_requeue,
                # tetapi dengan akuntansi berurutan (269 C1):
                # timeout ketiga berturut-turut dicatat sebagai
                # kegagalan terhitung, bukan requeue lagi.
                try:
                    await asyncio.wait_for(
                        asyncio.shield(_recheck_timeout_requeue(
                            job_id, claim_token, job_type)),
                        timeout=10.0)
                except Exception:
                    log.warning(
                        "job %s: penyelesaian timeout recheck "
                        "gagal; stale-release yang memulihkan",
                        job_id, exc_info=True)
            else:
                log.warning(
                    "job %s: batas fase tercapai sesudah handler "
                    "selesai; hasil handler sudah tercatat", job_id)
            if _external_cancel:
                raise asyncio.CancelledError()
            return


async def _fail_fallback(job_id: int, exc: Exception, claim_token=None,
                         handler_started: bool = False) -> None:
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
    test_connection yang ditolak device menjadi permanen pada
    percobaan pertama, IntegrityError di-retry mengulang operasi
    device, dan pesan operator CommandValidationError berubah
    menjadi pesan internal generik — persis pada jalur yang hanya
    jalan saat DB sedang bermasalah."""
    try:
        async with _control_session() as db:
            job = await db.get(Job, job_id, populate_existing=True)
            if job is None:
                return
            if job.status != "running":
                # Sukses klaim ini yang diikuti LockLostError:
                # _fail meledak sebelum penanda divergensinya,
                # jalur cadangan ini yang memasangnya (299 C1).
                if claim_token is not _TOKEN_UNSET:
                    await _mark_lock_lost_after_success(
                        db, job, exc, claim_token, handler_started)
                return
            if claim_token is _TOKEN_UNSET:
                # Sentinel dinormalkan seperti _fail (257 C5):
                # membandingkannya dengan started_at menyimpulkan
                # zombie dan pencatatan cadangan ikut terbuang.
                claim_token = job.started_at
            if claim_token is not None and job.started_at != claim_token:
                # Klaim berpindah: cap zombie yang sama dengan
                # _fail (287 C5). Jalur cadangan ini ada justru
                # saat _fail meledak sebelum capnya; tanpa cap
                # di sini tidak ada bukti JobTimeoutError yang
                # pernah tertulis untuk thread yang belum
                # terbukti berakhir.
                if (job.olt_id and job.job_type in WRITE_CLI_JOBS
                        and _zombie_unresolved(exc)):
                    await _stamp_zombie_for_olt(db, job.olt_id)
                return
            if await _prehandler_transient_requeue(
                    db, job, exc, claim_token, handler_started):
                return
            message = await _apply_failure_outcome(db, job, exc)
            await job_repo.mark_failed(
                db, job, message,
                _error_code_for(exc, job.job_type),
                started_at=claim_token,
                min_delay=_retry_floor(exc, job.job_type),
                mark_onu_divergence=_divergence_marker_applies(
                    exc, _handler_actually_started(job, handler_started)))
    except Exception:
        log.exception("job %s: pencatatan kegagalan cadangan juga gagal; "
                      "stale-release akan memulihkan", job_id)


def _session_refusal_touched(job_type: str | None) -> bool:
    """Penolakan sesi job ini bisa lahir sesudah perangkat tersentuh?

    SessionRefusedError lahir di fase connect, jadi job tulis
    satu-sesi yang ditolak belum mengirim perintah apa pun.
    Handler multi-sesi tulis bisa sudah menerapkan tulisan pada
    sesi sebelumnya (push_speed_profile: sesi create menerapkan
    profil ke running-config, sesi verifikasi/save ditolak),
    dan penundaan tanpa penalti yang tidak mencatat bukti itu
    membuat pembatalan retry-nya kehilangan penanda divergensi
    (putaran 303 C3, kelas 299 C2). Job baca multi-sesi tidak
    mengubah konfigurasi, jadi tidak ikut ditandai."""
    return job_type in job_repo.MULTI_SESSION_JOB_TYPES\
        and job_type in job_repo.DEVICE_WRITE_JOB_TYPES


async def _requeue_deferred_fresh(job_id: int, claim_token,
                                  reason: str,
                                  delay: timedelta | None = None,
                                  device_may_be_touched: bool = False) -> bool:
    """Tunda job tanpa penalti lewat sesi segar; True bila tercatat.

    Cadangan jalur penolakan sesi (putaran 179 C2): keputusan
    tunda sudah diambil tetapi requeue di sesi eksekusi gagal
    (galat DB sesaat). Fencing token klaim yang sama seperti
    _fail_fallback: baris yang sudah bukan running pada token
    ini berarti penundaan pertama sebenarnya ter-commit
    (commit ambigu) atau klaim berpindah — keduanya selesai
    tanpa tulisan kedua. False berarti pemanggil jatuh ke
    pencatatan kegagalan biasa."""
    try:
        async with _control_session() as db:
            job = await db.get(Job, job_id, populate_existing=True)
            if job is None or job.status != "running":
                return True
            if claim_token is not None and claim_token is not _TOKEN_UNSET\
                    and job.started_at != claim_token:
                return True
            return await job_repo.requeue_unpenalized(
                db, job,
                delay if delay is not None else busy_retry_delay(),
                reason, started_at=claim_token,
                device_may_be_touched=device_may_be_touched)
    except Exception:
        log.exception("job %s: penundaan cadangan juga gagal; "
                      "jatuh ke pencatatan kegagalan", job_id)
        return False


async def _defer_requeue(db, job, job_id: int, claim_token,
                         delay: timedelta, reason: str) -> None:
    """Requeue penundaan tanpa penalti dengan cadangan sesi segar.

    Keputusan tunda (kunci sibuk, berkala di belakang tulis,
    SNMP sibuk) sudah benar sebelum requeue dicoba; galat DB
    sesaat pada requeue di sesi eksekusi sebelumnya jatuh ke
    _fail dan menutup kelas sekali-percobaan terminal
    ("Internal error") padahal perintah tidak pernah terkirim
    (putaran 260; kelas yang sama sudah diperbaiki di jalur
    penolakan sesi, 179 C2). Cadangan sesi segar ter-fencing
    token klaim yang sama; hanya bila cadangan juga gagal
    galat aslinya diteruskan ke pencatatan kegagalan biasa.
    Pembatalan tidak ditelan: penghentian tetap penghentian."""
    # Recheck klaim ini lulus sampai keputusan penundaan:
    # timeout recheck klaim sebelumnya tidak lagi "berurutan"
    # (269 C8). Reset ikut commit requeue di bawah; cadangan
    # sesi segar yang jarang dipakai tidak membawanya, dan
    # hitungan lama lanjut — konservatif, bukan regresi.
    _set_recheck_timeouts(job, 0)
    try:
        await job_repo.requeue_unpenalized(
            db, job, delay, reason, started_at=claim_token)
    except asyncio.CancelledError:
        raise
    except Exception:
        log.warning("job %s: requeue penundaan gagal; mencoba "
                    "sesi segar", job_id, exc_info=True)
        if not await _requeue_deferred_fresh(
                job_id, claim_token, reason, delay=delay):
            raise

async def _heartbeat_loop(job_id: int, stop: asyncio.Event,
                          claim_token=None) -> None:
    """Refresh locked_at job yang sedang berjalan dari sesi TERPISAH (commit sendiri):
    refresh di sesi eksekusi tidak terlihat proses lain karena transaksinya belum
    commit, jadi heartbeat harus lewat sesi baru — kalau tidak, stale-release tetap
    mengira job mati dan me-requeue job yang masih hidup."""
    wait_s = JOB_HEARTBEAT_INTERVAL_S
    while not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), wait_s)
        except TimeoutError:
            pass
        if stop.is_set():
            break
        try:
            # Refresh dibatasi seperti langkah loop klaim (putaran
            # 154): refresh yang menggantung menahan koneksi pool
            # dan membuat job hidup tampak stale sampai batas
            # berhenti heartbeat membatalkannya dari luar.
            async def _refresh() -> None:
                async with _control_session() as sdb:
                    await job_repo.refresh_lock(
                        sdb, job_id, started_at=claim_token)
                    await sdb.commit()

            await asyncio.wait_for(
                _refresh(), JOB_HEARTBEAT_REFRESH_TIMEOUT_S)
            wait_s = JOB_HEARTBEAT_INTERVAL_S
        except asyncio.CancelledError:
            # Pembatalan loop heartbeat (batas berhenti
            # _stop_heartbeat) bukan kegagalan refresh:
            # menelannya membuat loop berputar sekali lagi
            # dan mencatat peringatan palsu (putaran 309 C2).
            raise
        except Exception:
            # Sebabnya ikut tercatat: heartbeat yang gagal berulang
            # tanpa sebab di jurnal tidak bisa dibedakan antara DB
            # putus, pool habis, dan klaim berpindah, padahal
            # tindakan operatornya berbeda (putaran 122).
            log.warning("heartbeat job %s gagal", job_id, exc_info=True)
            # Retry lebih cepat dari interval normal, tidak
            # pernah lebih lambat darinya.
            wait_s = min(JOB_HEARTBEAT_RETRY_S, JOB_HEARTBEAT_INTERVAL_S)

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
                                  lock: asyncio.Lock | None = None,
                                  heartbeat: bool = True) -> None:
    """Eksekusi handler dengan heartbeat klaim dan batas keras job.

    `lock` (kunci SNMP per OLT) diambil DI DALAM masa heartbeat:
    sebelumnya kunci diambil sebelum heartbeat mulai, sehingga job
    yang menunggu kunci di belakang job SNMP panjang tidak pernah
    menyegarkan locked_at dan stale-release me-requeue-nya selagi
    eksekusi pertamanya masih menunggu; eksekusi zombie itu lalu
    menjalankan handler bersamaan dengan klaim penggantinya.
    Batas keras job menutupi masa tunggu kunci + eksekusi.

    `heartbeat=False` (jalur produksi run_job, putaran 98): loop
    heartbeat run_job sudah berjalan sejak fencing lolos dan
    menutupi masa tunggu kunci + eksekusi ini, jadi loop kedua di
    sini hanya menulis locked_at yang sama dua kali per menit.
    Pemanggil langsung lama (tes) tetap mendapat loopnya sendiri
    lewat nilai bawaan True."""
    # Nilai polos ditangkap saat sesi masih sehat: finally di
    # bawah berjalan tepat pada jalur pembatalan/flush-gagal,
    # dan membaca job.id (atribut ORM kedaluwarsa) di sana
    # meledakkan PendingRollbackError yang menggantikan
    # CancelledError/JobTimeoutError aslinya (terbukti journal
    # worker 2026-12-06 08:53 job 136055: job ter-cancel saat
    # shutdown tercatat gagal "kesalahan internal", bukan
    # dikembalikan ke antrean).
    job_id_plain = job.id
    stop = asyncio.Event()
    hb = asyncio.create_task(_heartbeat_loop(job_id_plain, stop, claim_token))\
        if heartbeat else None

    async def _run() -> None:
        try:
            if lock is None:
                await _execute(db, job, olt, claim_token)
            else:
                async with lock:
                    await _execute(db, job, olt, claim_token)
        except Exception as exc:
            # Pembatalan (batas keras wait_for atau shutdown) yang
            # di tengah flush berubah menjadi PendingRollbackError
            # atau galat sesi lain tidak boleh menyamar sebagai
            # kegagalan handler: sebab sebenarnya adalah
            # pembatalan, dan wait_for/run_job di atas yang
            # menentukan akibatnya (JobTimeoutError atau requeue
            # shutdown). cancelling()>0 membedakan pembatalan
            # sungguhan dari kegagalan handler biasa.
            task = asyncio.current_task()
            if task is not None and task.cancelling() > 0:
                raise asyncio.CancelledError() from exc
            raise

    # asyncio.timeout, bukan wait_for: wait_for mengangkat
    # TimeoutError yang sama untuk timeout-nya sendiri dan untuk
    # TimeoutError yang diangkat handler (pool DB timeout, wait_for
    # dalam handler yang tidak terbungkus transport), sehingga
    # kegagalan handler pada menit kedua tercatat "dihentikan
    # batas waktu 30 menit" dan mendapat lantai retry batas keras
    # padahal batasnya tidak pernah tercapai (putaran 143 C1).
    # expired() membedakan keduanya: hanya tenggat yang benar-
    # benar lewat yang menjadi JobTimeoutError.
    deadline = asyncio.timeout(JOB_TIMEOUT_S)
    # Registrasi transport eksekusi ini (putaran 248): bukti
    # zombie batas keras dibaca dari transport yang benar-benar
    # dipakai handler, karena pembatalan di bawah mengganti
    # CancelledError terfinalisasi transport menjadi
    # JobTimeoutError baru dan bukti disconnect-nya hilang.
    tracking_token = begin_transport_tracking()
    try:
        async with deadline:
            await _run()
    except TimeoutError:
        if not deadline.expired():
            raise
        # Batas keras worker: sebabnya batas waktu job, bukan bug
        # internal dan bukan bukti perangkat tidak terjangkau.
        # JobTimeoutError (bukan TimeoutError polos) supaya
        # _apply_failure_outcome tidak menandai OLT sehat
        # unreachable dan retry-nya mendapat lantai delay khusus.
        # Lantai dan bukti jendela klaim hanya berlaku bila
        # thread transport belum terbukti berakhir: semua
        # transport eksekusi disconnect tuntas berarti tidak ada
        # zombie; tanpa bukti transport tetap konservatif.
        timeout_exc = JobTimeoutError(
            f"Job stopped at the {int(JOB_TIMEOUT_S // 60)}-minute time limit")
        timeout_exc.disconnect_incomplete = \
            transports_disconnect_incomplete() is not False
        raise timeout_exc
    finally:
        reset_transport_tracking(tracking_token)
        if hb is not None:
            await _stop_heartbeat(stop, hb, job_id_plain)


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
    # Tipe job tanpa handler (baris lama dari enum yang handlernya
    # dicabut) adalah kegagalan deterministik berpesan jelas, bukan
    # KeyError yang tercatat sebagai kesalahan internal generik.
    # Nilai polos sebelum handler berjalan: sesudah handler,
    # sesi bisa berada dalam keadaan flush-gagal dan membaca
    # atribut ORM di jalur ini meledakkan PendingRollbackError
    # yang menggantikan hasil handler (kelas bug yang sama
    # dengan finally _execute_with_heartbeat, putaran 119).
    job_type_plain = job.job_type
    job_id_plain = job.id
    handler = HANDLERS.get(job_type_plain)
    if handler is None:
        raise ValidationAppError(
            f"Job type {job_type_plain} has no worker handler")
    # Job tanpa driver (ACS dan sampler trafik) tidak menyentuh
    # driver: membangunnya mendekripsi kredensial CLI OLT dan
    # menggagalkan job sehat bila ciphertext rusak atau vendor
    # tanpa driver (putaran 446). Driver hanya untuk job yang
    # handlernya benar-benar memakainya.
    driver = None if job_type_plain in NO_DRIVER_JOBS else build_driver(olt)
    # Penanda persisten handler-mulai (putaran 179 C3): dicatat
    # dan di-commit tepat sebelum handler dipanggil supaya
    # stale-release membedakan klaim yatim pra-handler dari
    # worker mati di tengah handler. Klaim yang sudah berpindah
    # (penanda gagal ter-fencing) tidak menjalankan handler:
    # klaim penggantinya yang menentukan hasil job.
    # Recheck lulus sampai handler: hitungan timeout recheck
    # berurutan direset, ikut ter-flush commit
    # mark_handler_started di bawah (269 C1).
    if _recheck_timeouts(job):
        _set_recheck_timeouts(job, 0)
    if not await job_repo.mark_handler_started(db, job_id_plain,
                                               claim_token):
        log.info("job %s klaim berpindah sebelum handler jalan; "
                 "eksekusi zombie dilewati", job_id_plain)
        return
    result = await handler(db, job, olt, driver)
    if not await job_repo.mark_success(db, job, result, started_at=claim_token):
        # Klaim sudah berpindah (stale-release + klaim ulang) selagi handler
        # berjalan: hasil eksekusi ini dibuang, klaim baru yang menentukan
        # hasil akhir job. Tulisan handler sudah di-rollback mark_success.
        log.warning("job %s selesai sesudah klaim berpindah; hasil dibuang",
                    job_id_plain)

# SQLSTATE konflik konkurensi Postgres yang aman di-retry dengan
# transaksi baru: deadlock (40P01) dan serialization failure
# (40001). Transaksi korban di-rollback utuh oleh Postgres, jadi
# tidak ada tulisan parsial yang tertinggal; retry dengan backoff
# biasa (lantai 15 detik percobaan pertama) adalah pemulihannya.
# Bukti produksi 2026-12-07: deadlock _upsert_pon_ports tercatat
# sebagai "Kesalahan internal" generik sehingga operator tidak
# bisa membedakan konflik kunci sesaat dari bug pemrograman.
# Klasifikasi deadlock satu definisi di core.exceptions (dipakai
# juga handler API putaran 117); alias nama lama dipertahankan
# untuk pemanggil dan tes worker.
_is_deadlock_or_serialization = is_deadlock_or_serialization


def _zombie_unresolved(exc: Exception) -> bool:
    """Thread transport kegagalan ini belum terbukti berakhir.

    Putaran 245: session_poisoned saja tidak cukup — disconnect
    yang tuntas beserta thread perintah yang berakhir di dalam
    batas membuktikan tidak ada zombie, jadi cap dan lantai
    retry tidak berlaku. Galat tanpa finalisasi (atribut hilang)
    belum terbukti tuntas dan tetap konservatif True.

    Putaran 248: JobTimeoutError dinilai dari finalisasi
    registrasi transport-nya sendiri (disconnect_incomplete,
    bawaan True): batas keras yang sesi CLI-nya disconnect
    tuntas tidak meninggalkan zombie, dan yang belum terbukti
    tuntas ikut dicap per device — termasuk pada klaim yang
    sudah berpindah, tempat tidak ada mark_failed yang menulis
    bukti JobTimeoutError bagi penulis berikutnya."""
    if isinstance(exc, JobTimeoutError):
        return bool(getattr(exc, "disconnect_incomplete", True))
    return bool(getattr(exc, "session_poisoned", False)) and bool(
        getattr(exc, "disconnect_incomplete", True))


def _error_code_for(exc: Exception,
                    job_type: str | None = None) -> str:
    """error_code baris job untuk kegagalan ini.

    JobTimeoutError adalah bukti zombie jendela klaim
    (predikat _write_busy_condition dan probe tulis langsung
    menilai kode itu), jadi batas keras yang thread-nya
    terbukti berakhir dicatat JobTimeoutCleanError: sebabnya
    tetap batas waktu job, tetapi penulis berikutnya tidak
    ditahan jendela zombie (putaran 248). Job SNMP/ACS tidak
    pernah membuka transport CLI, jadi batas kerasnya tidak
    bisa meninggalkan thread zombie: kodenya bersih walau
    tidak ada bukti transport yang terdaftar (putaran 263
    C6). job_type kosong dari pemanggil lama diperlakukan
    konservatif sebagai job CLI."""
    if isinstance(exc, JobTimeoutError) and (
            not getattr(exc, "disconnect_incomplete", True)
            or job_type in SNMP_ONLY_JOBS or job_type in ACS_JOBS):
        return "JobTimeoutCleanError"
    if isinstance(exc, JobTimeoutError):
        # Subclass (LockLostError 269 C4) membawa bukti zombie
        # yang sama: predikat jendela klaim menilai error_code
        # persis "JobTimeoutError", nama subclass akan lolos.
        return "JobTimeoutError"
    return type(exc).__name__[:50]


def _retry_floor(exc: Exception,
                 job_type: str | None = None) -> timedelta | None:
    """Lantai jeda retry untuk kegagalan ber-thread zombie.

    Satu definisi untuk _fail dan _fail_fallback: JobTimeoutError
    yang thread-nya belum terbukti berakhir (putaran 248) dan
    DriverError ber-sesi teracuni yang disconnect-nya tidak
    tuntas (putaran 242, difinalisasi putaran 245) sama-sama
    bisa meninggalkan thread transport yang masih mengirim
    perintah sesudah kunci tulis lepas. Batas keras yang semua
    transport-nya disconnect tuntas memakai backoff biasa.
    Lantai sesi teracuni hanya untuk job tulis CLI (job baca
    berjalan paralel dan thread bacanya tidak mengirim perintah
    config); job_type kosong dari pemanggil lama diperlakukan
    konservatif sebagai job tulis. Kegagalan lain memakai
    backoff biasa.

    Lantai batas keras hanya untuk job yang bisa membuka
    transport CLI (putaran 263 C6): job SNMP/ACS yang macet
    di query DB tidak meninggalkan thread transport, dan
    ketiadaan transport terdaftar dinilai konservatif
    disconnect_incomplete=True oleh registrasi, sehingga
    lantai 300 detik sebelumnya menunda retry job baca/ACS
    tanpa zombie apa pun yang perlu ditahan."""
    if isinstance(exc, JobTimeoutError):
        if job_type is not None and job_type not in CLI_JOB_TYPES:
            return None
        return JOB_TIMEOUT_RETRY_FLOOR if _zombie_unresolved(exc) else None
    if _zombie_unresolved(exc) and (
            job_type is None or job_type in WRITE_CLI_JOBS):
        return JOB_TIMEOUT_RETRY_FLOOR
    return None


# Kegagalan yang membuktikan perangkat belum disentuh: validasi
# payload/prasyarat handler, target tidak ditemukan, gerbang
# peran, konflik keadaan DB, dan sintaks belum terbukti (501)
# semuanya berhenti sebelum perintah perangkat apa pun terkirim.
# Penolakan perangkat (CommandRejectedError), timeout/putus di
# tengah urutan, batas keras worker, dan konflik DB sesudah
# handler berjalan TIDAK masuk: perintah sebelumnya dalam urutan
# yang sama bisa sudah teraplikasi (putaran 161 C1).
_PRE_DEVICE_ERRORS = (
    ValidationAppError, CommandValidationError, NotFoundError,
    ForbiddenError, ConflictError, NotSupportedError,
    NotImplementedPhase2, DeferExpiredError,
)


def _divergence_marker_applies(exc: Exception,
                               handler_started: bool) -> bool:
    """Kegagalan ini layak penanda divergensi ONU saat terminal?

    Syaratnya handler benar-benar sudah berjalan (penundaan
    pra-handler yang kedaluwarsa tidak menyentuh device) dan
    kegagalannya bukan validasi pra-device. Tipe job dinilai
    job_repo.mark_failed lewat daftar divergensinya sendiri
    (replace/move + _ONU_WRITE_DIVERGENCE_TYPES); di sini hanya
    sebab kegagalannya yang dinilai."""
    return handler_started and not isinstance(exc, _PRE_DEVICE_ERRORS)


def _is_transient_db_error(exc: Exception) -> bool:
    """Galat DB sesaat yang bisa pulih sendiri pada klaim berikutnya.

    Deadlock/serialisasi, koneksi putus/server restart
    (OperationalError, DBAPIError ber-connection_invalidated),
    dan timeout checkout pool. Galat deterministik
    (IntegrityError, DataError, ProgrammingError) bukan:
    retry hanya mengulang konflik yang sama. JobTimeoutError
    batas keras bukan galat DB dan handlernya sudah berjalan.
    """
    if isinstance(exc, JobTimeoutError):
        return False
    if is_deadlock_or_serialization(exc):
        return True
    if isinstance(exc, OperationalError | SATimeoutError):
        return True
    return isinstance(exc, DBAPIError) and bool(
        getattr(exc, "connection_invalidated", False))


async def _prehandler_transient_requeue(db, job: Job, exc: Exception,
                                        claim_token,
                                        handler_started: bool) -> bool:
    """Antre ulang tanpa penalti galat DB transien pra-handler (289 C1).

    Galat DB cepat di fase recheck (Postgres restart sesaat,
    deadlock kunci baris, checkout pool timeout) sebelumnya
    jatuh ke pencatatan kegagalan terhitung: job sekali-
    percobaan (reboot/reset) tertutup terminal padahal badan
    handler terbukti belum jalan dan perintah belum terkirim,
    dan job biasa membakar attempts untuk kedip DB. Tenggat
    recheck mendapat requeue tanpa penalti berakuntansi
    berurutan (269 C1); galat DB cepat di fase yang sama kini
    memakai akuntansi yang sama persis (penghitung
    _recheck_timeouts, dibersihkan saat handler mulai).
    Bukti handler belum mulai adalah penanda DB
    handler_started_at kosong lewat _handler_actually_started:
    commit penanda yang mendarat tetapi responsnya hilang
    meninggalkan penanda terisi, dan kegagalan terhitung
    adalah sisi konservatif yang benar. Pada batas berurutan
    penghitung dibersihkan dan False dikembalikan supaya
    pemanggil mencatat kegagalan terhitung seperti biasa.
    True = job sudah diantre ulang, pemanggil berhenti.
    """
    if not _is_transient_db_error(exc):
        return False
    if _handler_actually_started(job, handler_started):
        return False
    count = _recheck_timeouts(job) + 1
    if count >= RECHECK_TIMEOUT_MAX_CONSECUTIVE:
        _set_recheck_timeouts(job, 0)
        return False
    _set_recheck_timeouts(job, count)
    # Requeue bersyarat token: False berarti klaim berpindah di
    # antara cek fencing pemanggil dan requeue ini, dan berhenti
    # tetap benar (klaim pengganti pemilik barisnya; handler
    # klaim ini tidak pernah jalan jadi tidak ada cap zombie).
    # Jangkar tidak direset (putaran 323 C4, pasangan
    # _recheck_timeout_requeue): siklus galat-transien ->
    # tunda -> galat-transien mengalahkan batas absolut
    # penundaan dengan cara yang sama.
    await job_repo.requeue_unpenalized(
        db, job, busy_retry_delay(),
        "Transient database error before the handler started; "
        "job returned to the queue",
        started_at=claim_token if claim_token is not None
        else job.started_at)
    return True


async def _mark_lock_lost_after_success(db, job: Job, exc: Exception,
                                        claim_token,
                                        handler_started: bool) -> bool:
    """Penanda divergensi untuk LockLostError sesudah mark_success.

    Kunci tulis yang hilang terdeteksi watcher sesudah badan
    kunci selesai (core.db menaikkan LockLostError pada keluar
    konteks): mark_success sudah commit sukses di dalam badan
    itu, jadi _fail membaca baris terminal dan membuang
    kegagalannya sebagai zombie. Padahal kunci yang hilang di
    tengah badan berarti sesi penulis lain bisa menyisip di
    antara perintah handler ini atau di antara bacaan
    perangkat dan tulis-balik DB-nya: sukses tercatat tetapi
    keadaan perangkat belum terverifikasi terhadap DB.
    Penanda divergensi yang sama dengan kegagalan terminal
    job tulis (last_sync_at kosong + log, replace/move failed)
    dipasang tanpa mengubah status sukses jobnya; cap zombie
    sesi tulis tetap ditulis pemanggil. True bila penanda
    dipasang. Hanya sukses klaim ini sendiri (started_at sama
    dengan token) dan handler yang terbukti sudah mulai:
    sukses klaim pengganti bukan urusan eksekusi ini.
    """
    if not isinstance(exc, LockLostError):
        return False
    if job.status != "success" or job.started_at != claim_token:
        return False
    if not _handler_actually_started(job, handler_started):
        return False
    await job_repo._mark_exhausted_onu_effects(
        db, [job],
        write_action="onu.write.lock_lost_after_success",
        write_reason=(
            "the write session lock was lost during this job; "
            "another session may have interleaved and the "
            "device state may not match the DB"))
    await db.commit()
    return True


async def _fail(db, job_id: int, exc: Exception, claim_token=None,
                handler_started: bool = False) -> None:
    await db.rollback()
    job = await db.get(Job, job_id, populate_existing=True)
    if job is not None and claim_token is _TOKEN_UNSET:
        # Sentinel berarti db.get awal run_job gagal sebelum
        # token diganti token baris: tanpa normalisasi ini
        # perbandingan fencing di bawah menyimpulkan zombie
        # dan membuang pencatatan, job tertinggal running
        # tanpa heartbeat sampai stale-release (putaran 257
        # C5). Pola yang sama dengan _requeue_on_shutdown.
        claim_token = job.started_at
    if job is not None and claim_token is not None and (
            job.status != "running" or job.started_at != claim_token):
        # Eksekusi zombie: job sudah di-requeue/diklaim ulang. Kegagalan
        # eksekusi lama tidak boleh menandai klaim baru gagal, mengantrekan
        # ulang, atau menulis status OLT unreachable atas namanya.
        # Cap zombie yang thread-nya belum terbukti berakhir
        # tetap dicatat (putaran 242, difinalisasi 245;
        # JobTimeoutError belum tuntas ikut putaran 248 karena
        # jalur ini tidak menulis bukti JobTimeoutError apa pun):
        # thread transport eksekusi zombie inilah yang bisa masih
        # hidup sesudah kunci tulisnya lepas, dan klaim pengganti
        # tidak boleh membuka sesi config kedua di tengahnya.
        # Disconnect tuntas membuktikan thread berakhir: tanpa cap.
        if (job.olt_id and job.job_type in WRITE_CLI_JOBS
                and _zombie_unresolved(exc)):
            await _stamp_zombie_for_olt(db, job.olt_id)
        # LockLostError yang terdeteksi sesudah mark_success
        # klaim ini commit: barisnya terminal sukses, tetapi
        # sesi penulis lain bisa menyisip selagi kunci hilang,
        # jadi penanda divergensi ONU tetap dipasang (299 C1).
        await _mark_lock_lost_after_success(
            db, job, exc, claim_token, handler_started)
        log.warning("job %s gagal sesudah klaim berpindah; kegagalan dibuang: %s",
                    job_id, exc)
        return
    if job is None:
        # Baris job hilang (mis. dibersihkan housekeeping di tengah
        # jalan): tidak ada yang bisa ditandai, dan meledak di sini
        # hanya menyembunyikan galat aslinya.
        log.warning("job %s tidak ditemukan saat mencatat kegagalan: %s", job_id, exc)
        return
    if await _prehandler_transient_requeue(
            db, job, exc, claim_token, handler_started):
        return
    message = await _apply_failure_outcome(db, job, exc)
    await job_repo.mark_failed(
        db, job, message, _error_code_for(exc, job.job_type),
        started_at=claim_token,
        min_delay=_retry_floor(exc, job.job_type),
        mark_onu_divergence=_divergence_marker_applies(
            exc, _handler_actually_started(job, handler_started)))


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
    # Kelas sekali-percobaan ditutup terminal di jalur gagal juga
    # (putaran 140 C1): invarian kelas ditegakkan di enqueue
    # (max_attempts dipaksa 1), shutdown, dan stale-release, tetapi
    # baris warisan/suntingan manual ber-max_attempts > 1 yang
    # handlernya gagal di sini — termasuk batas keras
    # JobTimeoutError sesudah perintah bisa terkirim — sebelumnya
    # di-retry mark_failed dan reboot/reset berjalan dua kali.
    if job.job_type in job_repo.SINGLE_ATTEMPT_JOB_TYPES:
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
            "uq_onu_olt_serial": "Serial Number already used by another ONU on this OLT",
            "uq_onu_ponport_index": "ONU ID already used on this PON",
            "uq_onus_customer_id_active": "Customer ID already used by another ONU",
            "uq_onu_splitter_port": "Splitter port already used by another ONU",
        }.get(constraint, "Data conflicts with an existing row")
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
                    after={"reason": "unique conflict during replace commit",
                           "needs_sync": True, "constraint": constraint})
    # Cap zombie sesi teracuni yang disconnect-nya tidak tuntas
    # (putaran 242, difinalisasi 245; JobTimeoutError belum
    # tuntas ikut putaran 248): kegagalan tulis tengah perintah
    # (DriverError timeout/putus) dan batas keras yang thread-nya
    # belum terbukti berakhir bisa meninggalkan thread transport
    # yang masih mengirim perintah sesudah kunci tulis lepas;
    # disconnect tuntas membuktikan thread berakhir sehingga
    # tidak ada cap. Lantai retry hanya menunda job
    # ini; cap per perangkat adalah bukti yang dinilai predikat
    # klaim untuk menahan job tulis BERIKUTNYA selama jendela
    # thread yang sama (pola cap tulis sinkron 239 C1 dan baris
    # JobTimeoutError 179 C1). Job baca tidak dicap: thread
    # bacanya tidak mengirim perintah config dan sesi baca memang
    # paralel. Penulisan cap best-effort ter-shield di latar
    # (stamp_cli_write_zombie tidak pernah melempar galatnya).
    if (job.olt_id and job.job_type in WRITE_CLI_JOBS
            and _zombie_unresolved(exc)):
        await _stamp_zombie_for_olt(db, job.olt_id)
    # Status OLT hanya ditulis untuk kegagalan konektivitas yang sesungguhnya, dan
    # TIDAK PERNAH dari job diagnostik baca-saja: satu perintah ditolak / validasi
    # gagal / diagnostik timeout bukan bukti OLT tidak terjangkau, dan sebelumnya
    # justru itulah yang membuat OLT sehat mendadak "unreachable" di UI.
    _msg = str(exc).lower()
    _timeout_markers = ("timeout", "timed out", "no snmp response",
                        "tidak menjawab", "connection refused",
                        "gagal terhubung", "did not respond",
                        "failed to connect", "unreachable", "no response")
    connectivity_proof = (
        # TimeoutError adalah subclass OSError: tanpa pengecualian
        # eksplisit ini ia tetap lolos lewat CONNECTION_ERRORS.
        (isinstance(exc, CONNECTION_ERRORS)
         and not isinstance(exc, TimeoutError))
        or (isinstance(exc, DriverError) and job.job_type in STATUS_OWNER_JOBS)
        or (isinstance(exc, DriverError)
            and any(m in _msg for m in _timeout_markers))
    )
    if (job.olt_id and job.job_type not in NO_STATUS_MARK_JOBS
            and connectivity_proof
            and not isinstance(exc, PERMANENT_ERRORS)):
        await _mark_olt_unreachable(db, job.olt_id, exc)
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
        await _mark_olt_unreachable(db, job.olt_id, exc)
    # error_message tampil ke semua user dalam cakupan lewat JobOut: galat
    # domain (AppError) pesannya memang untuk operator, tetapi bug
    # pemrograman bisa memuat detail internal pada str(exc). Detail lengkap
    # cukup di log server; yang disimpan pesan generik + nama tipe.
    if unique_conflict_message is not None:
        message = unique_conflict_message
    elif _is_deadlock_or_serialization(exc):
        # Konflik kunci sesaat, bukan bug: transaksi korban sudah
        # di-rollback utuh. Job non-berkala di-retry mark_failed
        # dengan backoff biasa (attempts tidak ditutup permanen di
        # sini); job berkala ditutup seperti kegagalan berkala lain
        # dan tick berikutnya adalah pengulangannya. Pesan operator
        # menyebut sebabnya apa adanya, log cukup peringatan tanpa
        # traceback galat tak terduga.
        log.warning("job %s (%s) menjadi korban deadlock/serialisasi "
                    "basis data; transaksi dibatalkan", job.id, job.job_type)
        message = ("Transient database lock conflict; transaction "
                   "cancelled and work retried")
    elif isinstance(exc, (AppError, CommandValidationError)):
        # JobTimeoutError masuk cabang ini: pesan batas waktunya
        # memang untuk operator. TimeoutError polos (timeout DB)
        # jatuh ke pesan internal generik di bawah, bukan str(exc)
        # mentah yang bisa memuat detail internal.
        message = str(exc) or type(exc).__name__
    else:
        log.exception("job %s (%s) gagal karena galat tak terduga",
                      job.id, job.job_type)
        message = "Internal error while running the job"
    # error_message tampil ke semua peran dalam cakupan lewat
    # JobOut: redaksi yang sama dengan olt.last_error di atas
    # wajib menutup permukaan ini juga (putaran 140 D4). Pesan
    # domain bisa memuat gema teks perangkat/operator berbenih
    # rahasia (mis. perintah PPPoE pada pesan penolakan), dan
    # kredensial tidak pernah keluar ke respons.
    return redact_secrets(message)

async def _run_bounded(coro, timeout_s: float, label: str):
    """Jalankan satu langkah loop klaim dengan batas waktu.

    Timeout dibatalkan dan dicatat sebagai peringatan (bukan
    exception loop generik), lalu None dikembalikan supaya loop
    lanjut ke langkah berikutnya; galat lain diteruskan ke
    penjagaan loop yang sudah ada. Satu definisi untuk heartbeat,
    stale-release, dan klaim (putaran 154).

    asyncio.timeout, bukan wait_for (putaran 317 C2, pola
    schedules 309 C3): wait_for mengangkat TimeoutError yang
    sama untuk tenggatnya sendiri dan TimeoutError yang
    diangkat badan langkah (timeout DB asyncpg, checkout
    pool), sehingga kegagalan DB pada detik pertama tercatat
    "melewati batas 30 detik" dan ditelan sebagai None padahal
    batasnya tidak pernah tercapai — sebab aslinya hilang dari
    jurnal dan loop klaim membacanya sebagai "tidak ada job".
    expired() membedakan keduanya; TimeoutError non-tenggat
    diteruskan ke penjagaan loop pemanggil."""
    deadline = asyncio.timeout(timeout_s)
    try:
        async with deadline:
            return await coro
    except TimeoutError:
        if not deadline.expired():
            raise
        log.warning("%s melewati batas %.0f detik; dibatalkan, "
                    "loop lanjut", label, timeout_s)
        return None


async def release_stale() -> None:
    async with _control_session() as db:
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
    async with _control_session() as db:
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
# jadi penantian sesudah cancel pun harus berbatas. Reap wajib
# menutup penyelesaian terburuk satu job sesudah cancel: requeue
# shutdown ter-shield 5 detik, lalu finally run_job melepas kunci
# ONU dan menghentikan heartbeat (sampai 5+2 detik). Reap 6 detik
# lama bisa menutup loop dan membuang pool selagi finally itu
# masih berjalan pada DB lambat, menyisakan kebisingan log dan
# ketergantungan stale-release (putaran 110, diperpanjang
# putaran 122). Batas systemd stop (90 detik) jauh di atasnya.
SHUTDOWN_REAP_S = 15.0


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


async def _heartbeat_task(stop: asyncio.Event) -> None:
    """Tulis heartbeat worker berkala dari task tersendiri (putaran 254 C1).

    Heartbeat sebelumnya langkah loop klaim: tiap langkah loop
    memang berbatas (stale 30 detik, klaim 30 detik), tetapi
    loop klaim mengklaim sampai MAX_PARALLEL_JOBS job berurutan,
    jadi delapan klaim yang masing-masing menunggu batasnya
    (kunci baris sapuan klaim, checkout pool lambat) menunda
    heartbeat berikutnya sampai ~4 menit — melewati ambang
    WORKER_ALIVE 2 menit endpoint status selagi proses worker
    hidup dan scheduler-nya tetap mengantrekan job. Indikator
    "Worker down" palsu itu persis yang terlihat pada tangkapan
    2026-12-10 02:33 WIB. Task tersendiri menulis heartbeat
    tiap HEARTBEAT_INTERVAL_S apa pun yang sedang dikerjakan
    loop klaim; penulisan yang gagal/timeout dicatat dan
    dicoba lagi interval berikutnya, tidak menghentikan task.
    """
    while not stop.is_set():
        try:
            await _run_bounded(heartbeat(), HEARTBEAT_TIMEOUT_S,
                               "heartbeat worker")
        except asyncio.CancelledError:
            raise
        except Exception:
            # _run_bounded hanya menelan timeout-nya sendiri;
            # galat penulisan lain (DB putus sesaat) tidak boleh
            # membunuh task ini — loop klaim lama menangkapnya
            # di penjagaan loop dan heartbeat berikutnya tetap
            # dicoba interval sesudahnya.
            log.warning("heartbeat worker gagal; dicoba lagi "
                        "interval berikutnya", exc_info=True)
        try:
            await asyncio.wait_for(stop.wait(), HEARTBEAT_INTERVAL_S)
        except TimeoutError:
            pass


async def run(stop: asyncio.Event) -> None:
    tasks: set[asyncio.Task] = set()
    loop = asyncio.get_running_loop()
    wake = asyncio.Event()
    listener = asyncio.create_task(_listen_job_notifications(wake, stop))
    heartbeat_task = asyncio.create_task(_heartbeat_task(stop))
    next_stale_check = 0.0
    while not stop.is_set():
        try:
            # Jadwal langkah berikutnya dimajukan SEBELUM langkahnya
            # jalan: langkah yang dibatalkan batas waktu tidak boleh
            # dicoba ulang seketika pada siklus berikutnya seolah
            # belum pernah dicoba (putaran 154).
            if loop.time() >= next_stale_check:
                next_stale_check = loop.time() + STALE_CHECK_INTERVAL_S
                await _run_bounded(release_stale(),
                                   STALE_RELEASE_TIMEOUT_S,
                                   "stale-release")
            # Klaim sebanyak slot yang masih bebas saja. Kalau semua slot penuh, job
            # dibiarkan pending supaya worker lain (atau siklus berikutnya) bisa ambil —
            # bukan ditahan sebagai 'running' tanpa dikerjakan.
            while len(tasks) < MAX_PARALLEL_JOBS and (claimed := await _run_bounded(
                    claim_one(), CLAIM_TIMEOUT_S, "klaim job")) is not None:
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
    # Task heartbeat keluar sendiri saat stop terpicu (tungguannya
    # sadar-stop); cancel hanya bila penulisan terakhirnya macet
    # melewati reap, sama seperti listener.
    done, _pending = await asyncio.wait(
        {heartbeat_task}, timeout=SHUTDOWN_REAP_S)
    if not done:
        heartbeat_task.cancel()
        await asyncio.wait({heartbeat_task}, timeout=SHUTDOWN_REAP_S)
    if tasks:
        log.info("waiting for %s running job(s)", len(tasks))
        await _drain_tasks(tasks)

# Jeda verifikasi ulang kepemilikan kunci pemimpin: kunci advisory
# level sesi lepas diam-diam bila koneksinya mati (restart DB),
# dan tanpa verifikasi pemimpin lama + penantang baru menjalankan
# scheduler bersamaan (putaran 101). 30 detik membatasi jendela
# kepemimpinan ganda itu tanpa membebani DB.
LEADERSHIP_REVALIDATE_S = 30.0
# Batas menunggu tugas scheduler yang dibatalkan shutdown
# selesai mengurai sebelum kunci kepemimpinan dilepas
# (putaran 263 C3): executor asyncio APScheduler membatalkan
# future berjalan pada shutdown(wait=False) tanpa menunggu
# penguraiannya, jadi penantang bisa memulai scheduler-nya
# selagi purge/scrub pemimpin lama masih menutup sesinya.
LEADERSHIP_DRAIN_S = 10.0


async def _shutdown_scheduler_drained(scheduler) -> None:
    """Matikan scheduler dan tunggu tugas batalnya mengurai.

    Future pending ditangkap SEBELUM shutdown membersihkan
    himpunannya; penantian berbatas LEADERSHIP_DRAIN_S di
    dalam konteks kepemimpinan, jadi kunci advisory baru
    lepas sesudah tugas lama berhenti atau batasnya lewat.
    Scheduler tanpa executor asyncio yang dikenal (fake tes)
    cukup dimatikan seperti sebelumnya."""
    executor = getattr(scheduler, "_executors", {}).get("default")\
        if hasattr(scheduler, "_executors") else None
    pending = [f for f in getattr(executor, "_pending_futures", ())
               if not f.done()]
    scheduler.shutdown(wait=False)
    if not pending:
        return
    _done, still = await asyncio.wait(pending,
                                      timeout=LEADERSHIP_DRAIN_S)
    if still:
        log.warning(
            "shutdown scheduler: %s tugas belum selesai mengurai "
            "sesudah %.0f detik; kepemimpinan dilepas apa adanya",
            len(still), LEADERSHIP_DRAIN_S)


async def _run_scheduler_as_leader(stop: asyncio.Event,
                                   advanced: dict | None) -> None:
    """Jalankan scheduler hanya di proses pemimpin.

    Klaim job SKIP LOCKED aman untuk banyak worker, tetapi jadwal
    berkala tidak: purge/scrub ganda menulis ringkasan activity log
    ganda dan advance rantai ganda hanya ditahan sebagian indeks
    unik (temuan putaran 56). Penantang mencoba lagi tiap menit
    supaya pemimpin yang mati digantikan tanpa campur tangan.
    Pemimpin memverifikasi kunci advisory-nya berkala: kunci yang
    lepas karena koneksi mati membuat proses ini turun (scheduler
    dimatikan SEBELUM kunci dilepas konteks) dan bertanding ulang,
    bukan terus memimpin bersama penantang yang mengambil kunci
    bebas itu."""
    while not stop.is_set():
        try:
            async with scheduler_leadership_session() as (leader, verify):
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
                    while not stop.is_set():
                        try:
                            await asyncio.wait_for(
                                stop.wait(),
                                timeout=LEADERSHIP_REVALIDATE_S)
                        except TimeoutError:
                            pass
                        if stop.is_set():
                            break
                        if not await verify():
                            log.warning(
                                "kunci kepemimpinan scheduler tidak "
                                "lagi terpegang; scheduler dimatikan "
                                "dan kepemimpinan dipertandingkan ulang")
                            break
                finally:
                    await _shutdown_scheduler_drained(scheduler)
                if stop.is_set():
                    return
                # Kepemimpinan hilang di tengah jalan: jeda singkat
                # lalu bertanding ulang lewat koneksi segar.
                try:
                    await asyncio.wait_for(stop.wait(), timeout=5.0)
                except TimeoutError:
                    pass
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

    # Bacaan pengaturan awal ber-batas (putaran 266 C1): engine
    # tanpa command_timeout membuat bacaan ini pada koneksi
    # stall menggantungkan start worker selamanya (loop klaim
    # tidak pernah mulai). Timeout/galats jatuh ke pengaturan
    # bawaan _interval di start_scheduler; pengaturan lanjutan
    # yang berubah memang baru berlaku sesudah restart berikutnya.
    async def _read_advanced():
        async with SessionLocal() as _db:
            return await get_advanced_settings(_db)

    try:
        _advanced = await asyncio.wait_for(_read_advanced(), 30.0)
    except Exception:
        log.warning("bacaan pengaturan awal worker gagal/timeout; "
                    "memakai interval bawaan scheduler", exc_info=True)
        _advanced = {}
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
        # Berbatas (269 C11): koneksi idle yang stall tidak boleh
        # menahan shutdown sampai SIGKILL systemd; job sudah
        # terdrain sebelum titik ini.
        from app.core.db import control_engine

        for _eng in (engine, control_engine):
            try:
                await asyncio.wait_for(_eng.dispose(), 10.0)
            except Exception:
                log.warning("dispose pool gagal/terbatas saat shutdown",
                            exc_info=True)
