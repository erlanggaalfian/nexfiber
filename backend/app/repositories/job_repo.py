"""Pure DB access for the jobs table — no business logic (PRD repository convention). The
SKIP LOCKED claim query is the core of decision 4.5.A: a single worker (today) uses it so
the same code keeps working unchanged if a second worker is ever added.
"""

import json
import logging
import math
import random
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from sqlalchemy import Float, Integer, Numeric, String, and_, case, cast, column, exists, func, inspect, or_, select, update
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.core.exceptions import db_safe_text
from app.core.payload_int import strict_int
from app.core.serial import ascii_lower_sql
from app.models.job import Job
from app.models.olt import Olt
from app.models.onu import Onu

log = logging.getLogger("nexfiber.job_repo")


def json_number_expr(expr):
    """Nilai angka JSONB sebagai Numeric, atau NULL bila bukan angka.

    Satu definisi untuk semua perbandingan target payload
    (gerbang FIFO lintas level, target ACS, anti-tumpuk per
    target): JSON number dan string numerik kanonis yang
    diterima payload_id handler ("100", "0100", "+100", spasi
    tepi) dinilai nilai numeriknya, bukan representasi
    teksnya. Bentuk astext persis lama membuat 100 vs 100.0
    dan 100 vs "100" terbaca target berbeda padahal handler
    mengeksekusi target yang sama (putaran 458, kelas cabang
    ACS putaran 327). Cast dijaga CASE + regex: AND tidak
    menjamin urutan evaluasi Postgres, dan cast teks
    non-angka ke Numeric meledakkan query klaim."""
    return case(
        (func.jsonb_typeof(expr) == "number",
         cast(expr.astext, Numeric)),
        (and_(func.jsonb_typeof(expr) == "string",
              expr.astext.op("~")(r"^\s*[+-]?[0-9]+\s*$")),
         cast(expr.astext, Numeric)),
        else_=None)


def _discriminator_number(value: object) -> int | None:
    """Nilai diskriminator target sebagai int, atau None.

    Cermin bentuk yang diterima payload_id handler ditambah
    float bulat JSON: bool bukan angka target."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if math.isfinite(value) \
            and value.is_integer() else None
    if isinstance(value, str):
        return strict_int(value)
    return None


def payload_discriminator_text(value: object) -> str:
    """Bentuk kanonis diskriminator target payload.

    Kunci advisory anti-tumpuk dan perbandingan teks target
    wajib memakai bentuk yang sama untuk target yang sama:
    100, 100.0, "100", "0100", dan "+100" adalah satu target,
    kunci berbeda membiarkan dua transaksi bersamaan sama-sama
    lolos cek anti-tumpuk (putaran 458). Bool memakai bentuk
    astext JSONB-nya ("true"/"false")."""
    number = _discriminator_number(value)
    if number is not None:
        return str(number)
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)

# Job yang mengubah konfigurasi perangkat untuk satu ONU (CLI tulis
# worker + tulis ACS): worker yang mati di tengahnya sesudah
# perangkat menerapkan sebagian meninggalkan divergensi DB vs
# perangkat. Dipakai release_stale_locks menandai baris ONU job
# yang habis percobaan. authorize/replace/move punya penanda
# khususnya sendiri di fungsi yang sama; reboot tidak mengubah
# konfigurasi sehingga tidak masuk.
_ONU_WRITE_DIVERGENCE_TYPES = (
    "set_state", "apply_speed_profile", "resync_onu", "set_onu_vlan",
    "restore_factory", "delete_onu", "tr069_push", "onu_mgmt_ip",
    "onu_mode", "tr069_set_params", "tr069_factory_reset",
    "tr069_delete_device",
)

# Kelas sekali-percobaan: retry bisa mengaplikasikan perintah dua
# kali (reboot/reset). Enqueue memaksa max_attempts=1, dan shutdown
# worker tidak boleh mengembalikan job kelas ini yang handlernya
# sudah mulai ke antrean (putaran 110): perintah bisa sudah sampai
# perangkat, jadi job ditutup gagal jujur, bukan dijalankan ulang.
SINGLE_ATTEMPT_JOB_TYPES = (
    "reboot_onu", "tr069_reboot", "tr069_factory_reset",
    "restore_factory",
)


def is_acs_cleanup_job(job) -> bool:
    """Job ini pembersihan device ACS yatim (putaran 214)?

    Payload cleanup_device_id hanya ditulis jalur sistem
    enqueue_device_cleanup (ONU/OLT dihapus, replace, auto-hapus),
    tidak pernah oleh aksi operator delete-device biasa. Job ini
    menyasar device di GenieACS berdasarkan id-nya, bukan OLT/ONU
    yang masih hidup: pengecualian enqueue putaran 214 untuk
    OLT/ONU terhapus tidak ada gunanya bila sapuan pembatalan,
    klaim, dan recheck worker tetap memperlakukannya seperti job
    OLT biasa (putaran 227 C1)."""
    if getattr(job, "job_type", None) != "tr069_delete_device":
        return False
    payload = getattr(job, "payload", None)
    if not isinstance(payload, dict):
        return False
    device_id = payload.get("cleanup_device_id")
    return isinstance(device_id, str) and bool(device_id)


def prior_attempt_may_have_touched_device(row) -> bool:
    """Percobaan sebelumnya job ini bisa sudah menyentuh perangkat?

    Bukti persistennya kolom device_may_be_touched (putaran 299
    C2), diisi titik berakhirnya klaim yang handlernya sudah
    berjalan dengan kegagalan bukan pra-device. attempts BUKAN
    bukti: ia terhitung untuk kegagalan validasi pra-device dan
    dikembalikan requeue shutdown di tengah handler, jadi
    penilaian attempts menghasilkan penanda divergensi palsu
    dan penanda hilang pada dua arah sekaligus. Baris tanpa
    kolom (fake tes lama) jatuh ke penilaian attempts lama
    supaya kontrak fake tidak berubah diam-diam.
    """
    touched = getattr(row, "device_may_be_touched", None)
    if touched is None:
        return (getattr(row, "attempts", 0) or 0) >= 1
    return bool(touched)


def _acs_cleanup_condition():
    """Predikat SQL is_acs_cleanup_job untuk sapuan/klaim.

    jsonb_typeof wajib 'string': nilai bukan-teks (angka/objek
    dari baris korup) bukan id device yang bisa dihapus handler,
    jadi baris seperti itu tidak ikut pengecualian."""
    return and_(
        Job.job_type == "tr069_delete_device",
        func.jsonb_typeof(Job.payload["cleanup_device_id"]) == "string",
        Job.payload["cleanup_device_id"].astext != "",
    )


async def _ensure_job_loaded(db: AsyncSession, job: Job) -> None:
    """Refresh atribut job yang kedaluwarsa sebelum dibaca.

    Handler yang rollback di tengah jalan meng-expire objek job;
    membaca atributnya sesudah itu (job.id pada penanda akhir)
    memicu lazy-load sinkron di luar greenlet dan autoflush
    tulisan handler yang tertunda meledak MissingGreenlet
    (kasus metrik TGR 2026-12-05: job gagal internal di
    mark_success padahal handler selesai). Refresh async memuat
    ulang dengan aman; mutasi attempts di memori oleh _fail
    dipertahankan.
    """
    from sqlalchemy.exc import NoInspectionAvailable

    try:
        state = inspect(job)
    except NoInspectionAvailable:
        return
    if not state.expired_attributes:
        return
    loaded = dict(state.dict)
    await db.refresh(job)
    if "attempts" in loaded:
        job.attempts = loaded["attempts"]


async def fail_configuring_onu(db: AsyncSession, job: Job) -> None:
    """Job authorize terminal (gagal habis percobaan/batal) menutup baris
    ONU `configuring` menjadi `failed` dalam transaksi yang sama.

    Tanpa ini baris authorize yang jobnya mati di luar _record (gagal
    koneksi sampai habis, dibatalkan operator, OLT dinonaktifkan)
    terkunci `configuring` selamanya: resync ditolak gate, serial dan
    customer_id terkunci unique. Hanya bila tidak ada job authorize
    aktif lain untuk ONU itu (unique partial sebenarnya sudah menjamin
    satu, cek ini menjaga jalur bulk yang membatalkan banyak job)."""
    if job.job_type != "authorize_onu" or not job.onu_id:
        return
    other = await db.scalar(select(Job.id).where(
        Job.onu_id == job.onu_id, Job.job_type == "authorize_onu",
        Job.status.in_(("pending", "running")), Job.id != job.id).limit(1))
    if other is not None:
        return
    await db.execute(
        update(Onu).where(Onu.id == job.onu_id,
                          Onu.config_state == "configuring",
                          Onu.deleted_at.is_(None))
        .values(config_state="failed"))


def backoff_delay(attempts: int, jitter: float | None = None) -> timedelta:
    """Jeda retry eksponensial dengan jitter separuh (equal jitter).

    Tanpa jitter, semua job yang gagal bersamaan (mis. OLT mati sesaat)
    retry pada detik yang sama dan menghantam device serempak begitu
    ia kembali: sesi CLI bertabrakan, penolakan sesi, lalu antre lagi.
    Jitter menyebar retry dalam separuh atas jendela backoff, jadi jeda
    minimum tetap separuh basis (15 detik pada percobaan pertama) dan
    urutan backoff antar percobaan tidak terbalik.
    """
    # Eksponen dijepit pada percobaan sah terbesar (max_attempts
    # dibatasi 10 di enqueue): baris warisan/suntingan manual
    # ber-attempts raksasa membuat 2**(attempts-1) meledak
    # OverflowError di mark_failed, pencatatan kegagalan gagal di
    # jalur utama dan cadangan, dan job tertinggal running sampai
    # stale-release menjalankannya lagi (putaran 137 C2).
    base = 30.0 * (2 ** min(max(0, attempts - 1), 9))
    fraction = random.random() if jitter is None else min(max(jitter, 0.0), 1.0)
    return timedelta(seconds=base / 2 + fraction * (base / 2))


async def cancel_pending_for_inactive_olts(db: AsyncSession) -> int:
    """Batalkan job pending milik OLT nonaktif/terhapus (sapuan K2).

    Enqueue yang kalah balapan kunci melawan nonaktifkan/hapus bisa
    ter-commit sesudah cancel_pending_for_olt berjalan (baca tanpa
    kunci saat kunci sibuk, olt_repo.lock_olt). Job semacam itu
    tidak pernah diklaim (klaim mengecualikan OLT nonaktif) dan
    tidak pernah mencapai recheck run_job, jadi tanpa sapuan ini ia
    tertinggal pending selamanya, atau berjalan basi sesudah OLT
    diaktifkan lagi. Dipanggil di awal claim_next dalam transaksi
    yang sama. Sesi palsu tes tanpa scalars() melewati sapuan.
    """
    # Satu UPDATE untuk semua OLT nonaktif/terhapus (putaran 121):
    # bentuk lama memilih daftar OLT lalu membayar 1-2 UPDATE per
    # OLT pada jalur klaim. Syarat EXISTS menilai keadaan OLT pada
    # statement yang sama (semantik only_if_inactive per baris:
    # OLT yang diaktifkan lagi tidak ikut dibatalkan), dan
    # penutupan baris configuring authorize diturunkan dari baris
    # yang benar-benar dibatalkan UPDATE ini, sama seperti
    # cancel_pending_for_olt.
    stmt = (
        update(Job)
        .where(Job.status == "pending",
               # Pembersihan device ACS yatim dikecualikan
               # (putaran 227 C1): job ini justru lahir dari
               # penghapusan OLT/ONU dan menyasar GenieACS, jadi
               # sapuan OLT nonaktif tidak boleh membatalkannya.
               ~_acs_cleanup_condition(),
               exists(select(Olt.id).where(
                   Olt.id == Job.olt_id,
                   or_(Olt.deleted_at.is_not(None),
                       Olt.is_active.is_(False)))))
        .values(status="cancelled", finished_at=datetime.now(UTC),
                locked_at=None, locked_by=None,
                # Penanda klaim dibersihkan (putaran 224 C2):
                # job pending yang dibatalkan tidak pernah
                # menjalankan klaim terakhirnya, dan penanda
                # warisan percobaan sebelumnya tidak boleh
                # menjadikannya bukti sesi CLI aktif. error_code
                # JobTimeoutError dipertahankan sebagai bukti
                # zombie (putaran 230 C1).
                started_at=None, handler_started_at=None,
                error_code=cancel_preserved_error_code(),
                error_message="Cancelled: OLT deleted/disabled")
        .returning(Job.id, Job.onu_id, Job.job_type, Job.attempts,
                   Job.created_by, Job.olt_id,
                   Job.device_may_be_touched)
    )
    result = await db.execute(stmt)
    rows = result.all() if hasattr(result, "all") else []
    auth_onu_ids = [row.onu_id for row in rows
                    if row.job_type == "authorize_onu"
                    and row.onu_id is not None]
    if auth_onu_ids:
        await db.execute(
            update(Onu).where(Onu.id.in_(auth_onu_ids),
                              Onu.config_state == "configuring",
                              Onu.deleted_at.is_(None))
            .values(config_state="failed"))
    # Job tulis yang percobaan sebelumnya bisa sudah menyentuh
    # perangkat lalu dibatalkan sapuan ini membawa penanda
    # divergensi yang sama dengan pembatalan operator (putaran
    # 295); buktinya kolom device_may_be_touched, bukan
    # attempts (299 C2).
    attempted = [row for row in rows
                 if prior_attempt_may_have_touched_device(row)]
    if attempted:
        await _mark_exhausted_onu_effects(
            db, attempted,
            write_action="onu.write.cancelled_after_attempt",
            write_reason=(
                "a write job was cancelled after an earlier "
                "attempt may have partially applied; the device "
                "state may not match the DB"))
    return len(rows) if rows else (getattr(result, "rowcount", 0) or 0)


# Aging klaim: job pending yang sudah menunggu selama ini sejak
# dibuat naik ke tier klaim pertama, mendahului prioritas murni.
# Tanpa aging, ledakan job operator prioritas 100 yang datang
# terus-menerus (bulk authorize/reboot ribuan ONU) menunda job
# berkala prioritas 200 tanpa batas selama ledakan itu berjalan:
# anti-tumpuk membatasi jumlah pending per tipe, tetapi tidak
# menjamin job yang sudah pending pernah diklaim. Di dalam tier
# aged urutan adalah FIFO (created_at lalu id), bukan prioritas:
# prioritas di dalam tier aged membiarkan job prioritas 100 yang
# baru menua melompat mendahului job 200 yang sudah menunggu lebih
# lama, sehingga arus 100 berkelanjutan tetap membuat job berkala
# kelaparan tanpa batas (putaran 107 C2). Prioritas hanya
# menentukan urutan di tier belum aged. Dengan FIFO di tier aged,
# job runnable tertua selalu diklaim lebih dulu sesudah
# CLAIM_AGING_AFTER, apa pun prioritasnya.
CLAIM_AGING_AFTER = timedelta(minutes=10)


def _claim_stmts(now: datetime):
    """Dua statement klaim: tier aged dulu, lalu tier muda.

    Semantiknya persis urutan CASE lama (aged FIFO
    created_at/priority/id mendahului tier muda priority/id),
    tetapi tiap langkah adalah urutan indeks murni yang bisa
    dilayani indeks parsial pending (putaran 279 E, migrasi
    e2130a000057): bentuk CASE lama tidak bisa dilayani indeks
    mana pun sehingga planner mengurutkan seluruh himpunan
    pending runnable pada tiap klaim — terukur EXPLAIN produksi
    2026-12-10 sebagai Sort di atas Index Scan status, dan
    ledakan bulk ribuan job pending membayar sortir itu berulang
    per klaim. Langkah aged memindai ix_jobs_claim_aged dalam
    urutan created_at dan berhenti pada baris cocok pertama;
    langkah muda memindai ix_jobs_claim_young dalam urutan
    priority. `now` diteruskan pemanggil supaya satu klaim
    menilai tier dan run_after terhadap cap waktu yang sama.

    Kesetaraan SKIP LOCKED dengan bentuk satu-query lama: baris
    aged yang terkunci klaim konkuren dilewati langkah aged ke
    baris aged berikutnya, dan bila semua baris aged terkunci
    langkah aged kosong lalu langkah muda berjalan — hasil yang
    sama dengan satu query CASE yang melewati baris terkunci
    yang sama."""
    cutoff = now - CLAIM_AGING_AFTER
    runnable = (
        Job.status == "pending", Job.run_after <= now,
        # Anggaran percobaan ditegakkan di predikat klaim
        # sendiri (putaran 323 C7): sapuan _fail_exhausted_pending
        # menutup barisnya, tetapi klaim tidak boleh bergantung
        # pada sapuan yang bisa gagal — job sekali-percobaan
        # yang anggarannya habis tidak pernah runnable lagi.
        Job.attempts < Job.max_attempts,
        ~and_(Job.job_type.in_(SINGLE_ATTEMPT_JOB_TYPES),
              Job.attempts >= 1),
        # Pembersihan device ACS yatim tetap bisa diklaim
        # walau OLT-nya terhapus/nonaktif (putaran 227 C1):
        # sasarannya GenieACS, dan menahannya berarti
        # device yatim tidak pernah dibersihkan.
        or_(Job.olt_id.is_(None),
            (Olt.deleted_at.is_(None)) & (Olt.is_active.is_(True)),
            _acs_cleanup_condition()),
        _write_busy_condition(now),
        _fifo_gate_condition(),
        _onu_zombie_hold_condition(now))

    def _base(tier_cond, order):
        return (
            select(Job)
            .outerjoin(Olt, Job.olt_id == Olt.id)
            .where(*runnable, tier_cond)
            .order_by(*order)
            .limit(1)
            .with_for_update(skip_locked=True, of=Job))

    aged_stmt = _base(Job.created_at <= cutoff,
                      (Job.created_at, Job.priority, Job.id))
    young_stmt = _base(Job.created_at > cutoff,
                       (Job.priority, Job.id))
    return aged_stmt, young_stmt


# Jendela thread transport zombie sesudah batas keras job:
# pembatalan meracuni sesi dan disconnect berbatas 10 detik,
# tetapi thread netmiko yang disconnect-nya timeout hidup
# sampai batas perintahnya (read_timeout+30) sementara kunci
# tulis CLI sudah dilepas. Derivasi (putaran 257 C1): batas
# baca terpanjang adalah perintah `write` 240 detik
# (WRITE_READ_TIMEOUT_S, dinaikkan putaran 125 dari 120),
# jadi thread bisa hidup 270 detik sejak perintah dimulai
# dan kegagalan dicatat ~10 detik sesudah pembatalan;
# jendela lama 180 detik (derivasi maks 150 detik) membuka
# klaim/retry selagi thread write masih mungkin menulis
# flash. 300 = 240 + 30 (batas thread) + 10 (disconnect) +
# margin pencatatan. Lantai retry JOB_TIMEOUT_RETRY_FLOOR
# worker menutup retry job yang sama; jendela ini menutup
# klaim job tulis BERIKUTNYA pada perangkat yang sama selama
# thread itu mungkin masih hidup (putaran 179 C1). Satu
# definisi: worker mengimpor konstanta ini untuk lantai
# retry-nya.
TIMEOUT_THREAD_WINDOW = timedelta(seconds=300)

# Batas keras satu eksekusi job (detik): satu definisi untuk
# worker (asyncio.timeout handler) dan jendela zombie
# WorkerDied di bawah. Worker mengimpor konstanta ini.
JOB_TIMEOUT_S = 1800.0

# Jendela zombie bukti WorkerDied (putaran 323 C1): handler
# yang stale-release-nya menang balapan melawan heartbeat
# (DB tak terjangkau selagi proses hidup) TIDAK dibatalkan
# oleh stale-release — ia hidup sampai batas kerasnya dari
# handler_started_at, lalu thread transportnya sampai
# TIMEOUT_THREAD_WINDOW sesudahnya. Jendela 300 detik dari
# pencatatan stale-release membuka klaim tulis berikutnya
# selagi urutan zombie masih mengirim perintah. zombie_until
# baris diisi handler_started_at + jendela ini di titik
# berakhirnya klaim; predikat jendela menilai kolom itu.
WORKER_DIED_ZOMBIE_WINDOW = timedelta(seconds=JOB_TIMEOUT_S) \
    + TIMEOUT_THREAD_WINDOW


def _zombie_until_active(column, now):
    """Predikat zombie_until masih berlaku pada `now`.

    Batas atas dua sisi seperti jangkar jendela lama (203
    C3): cap masa depan jauh (jam bergeser/suntingan manual)
    bukan bukti thread hidup dan tidak boleh memblokir tanpa
    batas; zombie_until sah paling jauh satu
    WORKER_DIED_ZOMBIE_WINDOW + satu TIMEOUT_THREAD_WINDOW
    di depan penilaian.
    """
    return and_(
        column.is_not(None),
        column > now,
        column < now + WORKER_DIED_ZOMBIE_WINDOW + TIMEOUT_THREAD_WINDOW,
    )

# Alasan pembatalan operator (cancel_job): satu-satunya penanda
# yang membedakan keputusan operator dari pembatalan sistem
# (OLT dinonaktifkan/dihapus, reconnect). Catch-up backup
# harian membacanya supaya backup yang sengaja dibatalkan
# operator hari ini tidak dibangkitkan lagi per jam
# (putaran 272 C1), jadi penulis dan pembacanya berbagi
# konstanta ini, bukan literal masing-masing.
OPERATOR_CANCEL_MESSAGE = "Cancelled by operator"


# Kode galat yang membuktikan thread transport eksekusi
# sebelumnya masih mungkin hidup selama TIMEOUT_THREAD_WINDOW
# (putaran 179 C1, 230 C1, 281 C1). JobTimeoutError: batas keras
# worker membatalkan handler selagi thread netmiko-nya belum
# terbukti berakhir. WorkerDied: stale-release menutup klaim
# ber-handler terisi yang heartbeat-nya berhenti — proses worker
# bisa mati (thread ikut mati), tetapi bisa juga DB tak
# terjangkau selagi proses hidup, dan urutan CLI handler terus
# mengirim perintah tanpa menyentuh DB di antara perintah
# selagi kunci advisory-nya lepas bersama koneksi yang mati.
# Satu definisi untuk predikat jendela klaim, probe tulis
# langsung, dan semua jalur pembatalan yang mempertahankan
# buktinya.
ZOMBIE_EVIDENCE_ERROR_CODES = ("JobTimeoutError", "WorkerDied")


def preserved_zombie_error_code(code: object) -> str | None:
    """error_code bukti zombie yang dipertahankan pembatalan."""
    return code if code in ZOMBIE_EVIDENCE_ERROR_CODES else None


def cancel_preserved_error_code():
    """error_code sesudah pembatalan: bukti zombie dipertahankan.

    Pembatalan membersihkan error_code percobaan sebelumnya
    supaya baris terminal tidak tampil membawa kode galat
    retry-nya (putaran 224 C2), tetapi kode bukti zombie bukan
    sekadar tampilan: ia bukti thread transport eksekusi
    sebelumnya masih mungkin hidup selama TIMEOUT_THREAD_WINDOW
    (putaran 179 C1, 281 C1). Mengosongkannya saat operator/
    sapuan membatalkan retry menghapus bukti itu, sehingga job
    tulis berikutnya langsung diklaim dan membuka sesi config
    kedua di tengah thread zombie (putaran 230 C1). Penanda
    klaim started_at/handler_started_at tetap dibersihkan
    pembatalan, jadi baris batal ini tidak menjadi bukti sesi
    CLI aktif; yang dipertahankan hanya bukti zombie-nya,
    dinilai predikat jendela dari finished_at.
    """
    return case((Job.error_code.in_(ZOMBIE_EVIDENCE_ERROR_CODES),
                 Job.error_code),
                else_=None)


def _fifo_gate_condition():
    """Job tulis tidak menyalip job tulis lebih tua yang pending.

    Urutan antre operator adalah urutan maksudnya: job tulis
    yang ditunda (kunci sibuk, backoff kegagalan sesaat)
    membawa run_after masa depan, dan tanpa gerbang ini job
    tulis lebih baru untuk ONU yang sama diklaim dan
    dieksekusi lebih dulu; job tua lalu berjalan sesudahnya
    dan menerapkan konfigurasi basi di atas maksud terakhir
    operator (putaran 299 C3). Gerbangnya per ONU untuk job
    pengubah perangkat ber-onu_id (CLI maupun ACS), dan per
    OLT untuk job tulis level OLT tanpa onu_id (create_vlan
    sebelum set_vlan_ports dan kawan-kawannya). Job baca dan
    sinkron berkala tidak digerbang (baca paralel tetap
    bebas), pembersihan ACS yatim dikecualikan (sasarannya
    GenieACS, urutannya terhadap tulis OLT tidak bermakna),
    dan job tua yang pending selalu berakhir (kedaluwarsa
    penundaan, habis percobaan, dibatalkan), jadi gerbang
    tidak mengunci antrean selamanya. Probe per kandidat
    dilayani ix_jobs_onu_created dan ix_jobs_olt_id_id.
    """
    older = aliased(Job)
    per_onu = exists(select(older.id).where(
        older.id < Job.id,
        older.status == "pending",
        older.onu_id == Job.onu_id,
        older.job_type.in_(DEVICE_WRITE_JOB_TYPES)))
    per_olt = exists(select(older.id).where(
        older.id < Job.id,
        older.status == "pending",
        older.onu_id.is_(None),
        older.olt_id == Job.olt_id,
        older.job_type.in_(WRITE_JOB_TYPES)))
    # Pasangan lintas level bertarget sama (putaran 301 C5):
    # cabang per-ONU dan per-OLT di atas tidak menilai
    # pasangan job level-OLT melawan job per-ONU, padahal
    # urutan maksud operator mengikat keduanya — delete_vlan
    # yang tertunda disalip set_onu_vlan ke VLAN yang sama
    # lalu gagal permanen di recheck pemakaian, dan
    # push_speed_profile yang tertunda disalip
    # apply_speed_profile yang menerapkan snapshot lama.
    # Target VLAN: vlan_db_id (level OLT) melawan vlan_id
    # (set_onu_vlan), keduanya id baris Vlan. Target speed:
    # speed_profile_id (push) melawan
    # download/upload_speed_profile_id (apply). Perbandingan
    # hanya sah untuk nilai JSON number di kedua sisi.
    def _num_eq(left, right):
        # Nilai numerik, bukan representasi teks (putaran
        # 458): payload lama/manual ber-id string numerik
        # atau float 100.0 mengeksekusi target yang sama
        # lewat payload_id handler, jadi gerbang FIFO wajib
        # mengenalinya sebagai target yang sama.
        return json_number_expr(left) == json_number_expr(right)

    cross_target = or_(
        _num_eq(older.payload["vlan_db_id"], Job.payload["vlan_id"]),
        _num_eq(older.payload["vlan_id"], Job.payload["vlan_db_id"]),
        _num_eq(older.payload["speed_profile_id"],
                Job.payload["download_speed_profile_id"]),
        _num_eq(older.payload["speed_profile_id"],
                Job.payload["upload_speed_profile_id"]),
        _num_eq(Job.payload["speed_profile_id"],
                older.payload["download_speed_profile_id"]),
        _num_eq(Job.payload["speed_profile_id"],
                older.payload["upload_speed_profile_id"]),
    )
    cross = exists(select(older.id).where(
        older.id < Job.id,
        older.status == "pending",
        older.olt_id == Job.olt_id,
        older.job_type.in_(WRITE_JOB_TYPES),
        or_(older.onu_id.is_(None), Job.onu_id.is_(None)),
        cross_target))
    # Pasangan lintas level berpayload kosong (putaran 305
    # C1): job per-ONU authorize/resync/replace/move tidak
    # membawa target VLAN/profil di payload; handlernya
    # membaca Onu.vlan_id dan profil dari baris ONU, jadi
    # cabang payload di atas tidak pernah cocok untuknya.
    # delete_vlan tertunda disalip authorize ke VLAN yang
    # sama lalu gagal permanen di recheck pemakaian, persis
    # kegagalan yang 301 C5 tutup untuk set_onu_vlan; arah
    # sebaliknya authorize mendahului create_vlan yang masih
    # tertunda dan gagal di perangkat. Target baris ONU
    # dibandingkan ke payload level-OLT kedua arah.
    def _num_eq_col(payload_expr, col):
        # Definisi angka JSONB bersama (putaran 458): id
        # string numerik payload lama sama targetnya dengan
        # FK baris ONU, bukan hanya JSON number.
        return json_number_expr(payload_expr) == col

    older_onu = aliased(Onu)
    job_onu = aliased(Onu)
    cross_onu = exists(
        select(older.id)
        .outerjoin(older_onu, older_onu.id == older.onu_id)
        .outerjoin(job_onu, job_onu.id == Job.onu_id)
        .where(
            older.id < Job.id,
            older.status == "pending",
            older.olt_id == Job.olt_id,
            older.job_type.in_(WRITE_JOB_TYPES),
            or_(
                and_(
                    older.onu_id.is_(None),
                    Job.job_type.in_(ONU_ROW_TARGET_JOB_TYPES),
                    or_(
                        _num_eq_col(older.payload["vlan_db_id"],
                                    job_onu.vlan_id),
                        _num_eq_col(older.payload["speed_profile_id"],
                                    job_onu.download_speed_profile_id),
                        _num_eq_col(older.payload["speed_profile_id"],
                                    job_onu.upload_speed_profile_id),
                    )),
                and_(
                    Job.onu_id.is_(None),
                    older.job_type.in_(ONU_ROW_TARGET_JOB_TYPES),
                    or_(
                        _num_eq_col(Job.payload["vlan_db_id"],
                                    older_onu.vlan_id),
                        _num_eq_col(Job.payload["speed_profile_id"],
                                    older_onu.download_speed_profile_id),
                        _num_eq_col(Job.payload["speed_profile_id"],
                                    older_onu.upload_speed_profile_id),
                    )),
            )))
    # Target templat authorize dan nomor WAN onu_mode
    # (putaran 307 C3): cabang di atas hanya membandingkan
    # FK baris Onu dan id baris payload. Templat penuh
    # authorize/resync/replace juga menyasar VLAN
    # manajemen efektif OLT dan profil tcont manajemen
    # katalog (dipilih handler dari baris Vlan bertipe
    # management dan peringkat nama profil, bukan FK
    # Onu), dan onu_mode membawa targetnya sebagai NOMOR
    # VLAN wan_vlan, bukan id baris. Tanpa cabang ini
    # authorize menyalip create_vlan manajemen /
    # push_speed_profile tcont manajemen yang tertunda
    # lalu templatnya ditolak permanen perangkat, dan
    # onu_mode menyalip create_vlan WAN-nya dengan
    # kegagalan yang sama — kelas yang 305 C1 tutup
    # untuk target FK. Penilaian baris Vlan/profil
    # adalah aproksimasi aman (tipe management dan pola
    # nama yang sama dengan pemilihan handler, lingkup
    # OLT kandidat atau global): gerbang berlebih hanya
    # menunda kandidat sampai job level-OLT yang lebih
    # tua berakhir, urutan maksud operator tetap.
    from app.models.speed_profile import SpeedProfile
    from app.models.vlan import Vlan

    # Baris Vlan/profil digabung langsung di FROM cabang
    # (putaran 339 C339-1, sisa 336): helper exists bersarang
    # lama yang merujuk payload kandidat tidak terkorelasi
    # sehingga subquery-nya cross-join semua baris jobs dan
    # payload job lain yang sudah selesai (vlan_db_id menunjuk
    # VLAN manajemen) ikut menahan kandidat non-manajemen
    # selama job templat lama masih pending, kelas yang sama
    # dengan cross_mgmt_ip 336 dan cross_delete_vlan 330.
    mgmt_vlan_row = aliased(Vlan)
    cross_mgmt_vlan = exists(
        select(older.id)
        .join(mgmt_vlan_row, and_(
            mgmt_vlan_row.type == "management",
            or_(mgmt_vlan_row.olt_id == Job.olt_id,
                mgmt_vlan_row.olt_id.is_(None)),
            or_(
                and_(older.onu_id.is_(None),
                     older.job_type.in_(
                         ("create_vlan", "delete_vlan")),
                     Job.job_type.in_(ONU_ROW_TARGET_JOB_TYPES),
                     _num_eq_col(older.payload["vlan_db_id"],
                                 mgmt_vlan_row.id)),
                and_(Job.onu_id.is_(None),
                     Job.job_type.in_(
                         ("create_vlan", "delete_vlan")),
                     older.job_type.in_(ONU_ROW_TARGET_JOB_TYPES),
                     _num_eq_col(Job.payload["vlan_db_id"],
                                 mgmt_vlan_row.id)),
            )))
        .where(older.id < Job.id, older.status == "pending",
               older.olt_id == Job.olt_id,
               older.job_type.in_(WRITE_JOB_TYPES)))
    mgmt_profile_row = aliased(SpeedProfile)
    cross_mgmt_profile = exists(
        select(older.id)
        .join(mgmt_profile_row, and_(
            mgmt_profile_row.is_active.is_(True),
            or_(mgmt_profile_row.olt_id == Job.olt_id,
                mgmt_profile_row.olt_id.is_(None)),
            or_(mgmt_profile_row.name.ilike("%voipmng%"),
                mgmt_profile_row.name.ilike("%mgmt%"),
                mgmt_profile_row.name.ilike("%mng%")),
            or_(
                and_(older.onu_id.is_(None),
                     older.job_type == "push_speed_profile",
                     Job.job_type.in_(ONU_ROW_TARGET_JOB_TYPES),
                     _num_eq_col(older.payload["speed_profile_id"],
                                 mgmt_profile_row.id)),
                and_(Job.onu_id.is_(None),
                     Job.job_type == "push_speed_profile",
                     older.job_type.in_(ONU_ROW_TARGET_JOB_TYPES),
                     _num_eq_col(Job.payload["speed_profile_id"],
                                 mgmt_profile_row.id)),
            )))
        .where(older.id < Job.id, older.status == "pending",
               older.olt_id == Job.olt_id,
               older.job_type.in_(WRITE_JOB_TYPES)))
    # push_speed_profile melawan _mgmt_profile onu_mgmt_ip
    # (putaran 336 C336-1, sisa 333): cabang cross_mgmt_profile di
    # atas hanya menilai job templat ONU_ROW_TARGET, padahal
    # onu_mgmt_ip membawa target profil tcont manajemennya
    # eksplisit di payload (_mgmt_profile, hasil resolusi
    # _prepare_mgmt_ip). Push profil itu yang tertunda
    # disalip onu_mgmt_ip lalu tcont-nya ditolak permanen
    # perangkat karena profil belum ada; arah sebaliknya
    # urutan maksud operator juga putus. _mgmt_profile adalah
    # nama PERANGKAT (device_profile_id tanpa akhiran arah
    # _UP/_DN, atau nama katalog pada fallback profil
    # unduhan), jadi baris profil yang di-push dinilai dari
    # ketiga bentuk namanya, tak peka huruf. Pencocokan
    # eksak, bukan pola nama manajemen: push profil lain dan
    # onu_mgmt_ip inactive (tanpa _mgmt_profile) tidak ikut
    # tertahan. Tipe JSON string dijaga supaya payload korup
    # tidak cocok dengan nama digit.
    # Baris profil digabung langsung di FROM cabang ini,
    # bukan exists bersarang yang merujuk payload kandidat:
    # rujukan kandidat di dalam exists bersarang tidak
    # terkorelasi sehingga subquery-nya cross-join semua
    # baris jobs dan _mgmt_profile job lain (bahkan yang
    # sudah selesai) ikut menahan kandidat inactive
    # (terbukti di DB tes putaran 336, kelas catatan
    # cross_delete_vlan putaran 330).
    def _mgmt_ip_name_match(row, mgmt_payload):
        name = mgmt_payload["_mgmt_profile"].astext
        return and_(
            func.jsonb_typeof(
                mgmt_payload["_mgmt_profile"]) == "string",
            or_(
                # ascii_lower_sql, bukan func.lower (putaran 676):
                # lower() Postgres menyatukan K dengan k, jadi
                # penahan job mgmt ikut menahan profil beda nama.
                ascii_lower_sql(row.name) == ascii_lower_sql(name),
                ascii_lower_sql(row.device_profile_id)
                == ascii_lower_sql(name),
                ascii_lower_sql(row.device_profile_id)
                == ascii_lower_sql(func.concat(name, "_UP")),
                ascii_lower_sql(row.device_profile_id)
                == ascii_lower_sql(func.concat(name, "_DN")),
            ))

    profile_row = aliased(SpeedProfile)
    cross_mgmt_ip = exists(
        select(older.id)
        .join(profile_row, or_(
            and_(
                older.job_type == "push_speed_profile",
                Job.job_type == "onu_mgmt_ip",
                _num_eq_col(older.payload["speed_profile_id"],
                            profile_row.id),
                _mgmt_ip_name_match(profile_row, Job.payload)),
            and_(
                Job.job_type == "push_speed_profile",
                older.job_type == "onu_mgmt_ip",
                _num_eq_col(Job.payload["speed_profile_id"],
                            profile_row.id),
                _mgmt_ip_name_match(profile_row, older.payload)),
        ))
        .where(
            older.id < Job.id,
            older.status == "pending",
            older.olt_id == Job.olt_id,
            or_(profile_row.olt_id == Job.olt_id,
                profile_row.olt_id.is_(None))))
    # Nomor wan_vlan onu_mode melawan nomor VLAN baris
    # vlan_db_id job level-OLT (create/delete/set ports):
    # perbandingan id-ke-id cabang payload tidak pernah
    # cocok untuk nomor.
    # Join langsung seperti cross_mgmt_vlan (339 C339-1):
    # exists bersarang lama cross-join jobs sehingga baris
    # VLAN dari payload job selesai lain ikut menahan
    # kandidat yang nomornya sebenarnya beda.
    wan_vlan_row = aliased(Vlan)
    cross_wan_num = exists(
        select(older.id)
        .join(wan_vlan_row, or_(
            and_(older.onu_id.is_(None),
                 Job.job_type == "onu_mode",
                 _num_eq_col(older.payload["vlan_db_id"],
                             wan_vlan_row.id),
                 _num_eq_col(Job.payload["wan_vlan"],
                             wan_vlan_row.vlan_id)),
            and_(Job.onu_id.is_(None),
                 older.job_type == "onu_mode",
                 _num_eq_col(Job.payload["vlan_db_id"],
                             wan_vlan_row.id),
                 _num_eq_col(older.payload["wan_vlan"],
                             wan_vlan_row.vlan_id)),
        ))
        .where(older.id < Job.id, older.status == "pending",
               older.olt_id == Job.olt_id,
               older.job_type.in_(WRITE_JOB_TYPES)))
    # Target VLAN job ACS tr069_set_params (putaran 327):
    # cabang lintas level di atas hanya menilai job lama
    # WRITE_JOB_TYPES, sedangkan tr069_set_params hanya ada
    # di DEVICE_WRITE_JOB_TYPES. Job ACS membawa target
    # VLAN nyata (wan_mode: fields.wan_vlan; ppp/ip/wlan:
    # fields.vlan; generic: item path berakhiran VLANID
    # atau X_HW_VLAN), dan onu_mode ONU TR-069
    # mendelegasikan pekerjaannya ke job ACS itu lalu
    # selesai, jadi perlindungan cross_wan_num hilang
    # selagi job ACS hasil delegasi masih pending.
    # delete_vlan baru bisa menyalip job ACS lama, menghapus
    # VLAN yang belum ditunjuk DB, lalu job ACS memasang
    # WAN ONU ke VLAN yang sudah tidak ada. Nomor ACS
    # dibandingkan ke nomor VLAN baris vlan_db_id job
    # level-OLT kedua arah, pola cross_wan_num. Ekstraksi
    # angka dijaga CASE dan regex menerima JSON number
    # maupun string numerik kanonis, supaya payload korup
    # tidak meledakkan query klaim saat cast. Section ACS
    # tanpa target VLAN tidak ikut tertahan.
    # Definisi bersama json_number_expr (putaran 458).
    _json_number = json_number_expr

    def _acs_vlan_match(payload, row, tag):
        section = payload["section"].astext
        fields = payload["fields"]
        fields_num = case(
            (section == "wan_mode", _json_number(fields["wan_vlan"])),
            (section.in_(("ppp", "ip", "wlan")),
             _json_number(fields["vlan"])),
            else_=None)
        items = func.jsonb_array_elements(case(
            (func.jsonb_typeof(payload["items"]) == "array",
             payload["items"]),
            else_=func.jsonb_build_array())).table_valued(
                column("value", JSONB),
                name=f"acs_items_{tag}").lateral()
        generic = exists(select(1).select_from(items).where(
            items.c.value["path"].astext.op("~")(
                r"(^|\.)(VLANID|X_HW_VLAN)$"),
            _json_number(items.c.value["value"]) == row.vlan_id))
        return or_(
            fields_num == row.vlan_id,
            and_(section == "generic", generic))

    # Join langsung seperti cross_mgmt_vlan (339 C339-1).
    acs_vlan_row = aliased(Vlan)
    cross_acs_vlan = exists(
        select(older.id)
        .join(acs_vlan_row, or_(
            and_(older.onu_id.is_(None),
                 older.job_type.in_(WRITE_JOB_TYPES),
                 Job.job_type == "tr069_set_params",
                 _num_eq_col(older.payload["vlan_db_id"],
                             acs_vlan_row.id),
                 _acs_vlan_match(Job.payload, acs_vlan_row, "job")),
            and_(Job.onu_id.is_(None),
                 Job.job_type.in_(WRITE_JOB_TYPES),
                 older.job_type == "tr069_set_params",
                 _num_eq_col(Job.payload["vlan_db_id"],
                             acs_vlan_row.id),
                 _acs_vlan_match(older.payload, acs_vlan_row,
                                 "older")),
        ))
        .where(older.id < Job.id, older.status == "pending",
               older.olt_id == Job.olt_id))
    # delete_vlan melawan job per-ONU yang membebaskan rujukan
    # VLAN-nya (putaran 330 C1): cabang payload di atas menilai
    # target TUJUAN job per-ONU (vlan_id/wan_vlan baru), bukan
    # rujukan baris ONU saat ini. delete_vlan yang lebih baru
    # menyalip delete_onu/set_onu_vlan/onu_mode/onu_mgmt_ip
    # inactive yang tertunda lalu gagal permanen di recheck
    # _ensure_unused padahal job lama itu akan membebaskan
    # rujukannya — cermin kegagalan yang 301 C5 tutup untuk
    # arah sebaliknya. Rujukan baris dinilai dari kolom yang
    # sama dengan probe _ensure_unused (FK primer, nomor WAN,
    # nomor layanan); arah sebaliknya (job per-ONU lebih baru
    # melawan delete_vlan lama) digerbang simetris supaya
    # urutan maksud operator utuh. Baris ONU ter-soft-delete
    # tidak menghalangi hapus (probe primer _ensure_unused),
    # jadi tidak ikut menahan gerbang.
    # Baris Vlan digabung langsung di FROM cabang ini, bukan
    # exists bersarang yang merujuk alias ONU outerjoin:
    # alias outerjoin tidak terkorelasi ke dalam exists
    # bersarang sehingga subquery-nya cross-join semua baris
    # ONU dan rujukan ONU asing ikut menahan gerbang
    # (terbukti di DB tes putaran 330).
    def _onu_refs_row(onu_alias, row):
        return and_(
            onu_alias.deleted_at.is_(None),
            or_(onu_alias.vlan_id == row.id,
                onu_alias.wan_vlan == row.vlan_id,
                onu_alias.service_vlan_ids.op("@>")(
                    func.jsonb_build_array(row.vlan_id))))

    vlan_row = aliased(Vlan)
    cross_delete_vlan = exists(
        select(older.id)
        .outerjoin(older_onu, older_onu.id == older.onu_id)
        .outerjoin(job_onu, job_onu.id == Job.onu_id)
        .join(vlan_row, or_(
            and_(Job.job_type == "delete_vlan",
                 _num_eq_col(Job.payload["vlan_db_id"], vlan_row.id)),
            and_(older.job_type == "delete_vlan",
                 _num_eq_col(older.payload["vlan_db_id"], vlan_row.id)),
        ))
        .where(
            older.id < Job.id,
            older.status == "pending",
            older.olt_id == Job.olt_id,
            or_(vlan_row.olt_id == Job.olt_id,
                vlan_row.olt_id.is_(None)),
            or_(
                and_(
                    Job.job_type == "delete_vlan",
                    older.onu_id.is_not(None),
                    older.job_type.in_(DEVICE_WRITE_JOB_TYPES),
                    _onu_refs_row(older_onu, vlan_row)),
                and_(
                    older.job_type == "delete_vlan",
                    Job.onu_id.is_not(None),
                    _onu_refs_row(job_onu, vlan_row)),
            )))
    return or_(
        _acs_cleanup_condition(),
        ~Job.job_type.in_(DEVICE_WRITE_JOB_TYPES),
        and_(Job.onu_id.is_not(None), ~per_onu, ~cross, ~cross_onu,
             ~cross_mgmt_vlan, ~cross_mgmt_profile,
             ~cross_mgmt_ip, ~cross_wan_num,
             ~cross_acs_vlan, ~cross_delete_vlan),
        and_(Job.onu_id.is_(None), ~per_olt, ~cross, ~cross_onu,
             ~cross_mgmt_vlan, ~cross_mgmt_profile,
             ~cross_mgmt_ip, ~cross_wan_num,
             ~cross_acs_vlan, ~cross_delete_vlan),
    )


def _onu_zombie_hold_condition(now):
    """Job pengubah perangkat ditahan selama jendela zombie ONU-nya.

    Jendela thread transport zombie (179 C1) menahan klaim job
    tulis CLI berikutnya lewat _write_busy_condition, tetapi
    kandidat ACS pengubah perangkat (tr069_set_params dan
    kawan-kawannya) lolos predikat itu karena bukan
    WRITE_JOB_TYPES: kunci tulis ONU worker lepas saat job CLI
    timeout dicatat gagal, selagi thread netmiko-nya bisa
    masih mengirim perintah ke ONU yang sama sampai
    TIMEOUT_THREAD_WINDOW. Set-params ACS yang terklaim di
    jendela itu mengubah perangkat bersamaan dengan perintah
    zombie dan keadaan akhir menjadi campuran dua kanal
    (putaran 299 C7). Tahanannya per ONU: thread zombie
    mengirim perintah ke ONU job asalnya, jadi job ONU lain
    tidak ikut ditahan. Dua celah per-onu_id ditutup putaran
    301 C1: zombie job tulis level OLT tanpa onu_id (mis.
    set_vlan_ports yang timeout) thread-nya mengirim perintah
    config ke OLT yang sama, jadi kandidat pengubah perangkat
    se-OLT ikut ditahan (kandidat CLI-nya sudah ditahan
    _write_busy_condition, celahnya kandidat ACS); dan
    kandidat tanpa onu_id (pembersihan ACS yatim) ditahan
    selagi zombie se-OLT hidup, karena thread zombie job
    hapus/tulis ONU asalnya bisa masih mengirim perintah
    selagi cleanup menghapus device ACS-nya — penundaan
    klaim paling lama satu jendela zombie dan cleanup punya
    sapuan pemulihan, jadi menahan lebih aman daripada
    balapan dua kanal. Jangkar jendela sama dengan predikat
    sibuk-tulis: failed dari finished_at, pending dari
    updated_at, batal dari finished_at, batas dua sisi
    (203 C3, 230 C1, 260).
    """
    zombie = aliased(Job)
    anchor = func.coalesce(
        case((zombie.status == "failed", zombie.finished_at),
             else_=None),
        zombie.updated_at)
    # Saudara seperangkat fisik ikut dinilai (putaran 305
    # C4): predikat sibuk-tulis menilai host+port, tetapi
    # tahanan ini hanya kesetaraan olt_id, jadi kandidat ACS
    # baris OLT saudara (perangkat fisik sama, baris beda)
    # lolos selagi thread zombie CLI baris asalnya masih
    # mungkin mengirim perintah. ONU fisik yang sama di
    # baris saudara adalah baris Onu lain ber-id beda:
    # kesamaan serialnya yang mengikat, bukan onu_id.
    sibling = aliased(Olt)
    zombie_onu = aliased(Onu)
    job_onu = aliased(Onu)
    zombie_exists = exists(
        select(zombie.id)
        .join(sibling, zombie.olt_id == sibling.id)
        .outerjoin(zombie_onu, zombie_onu.id == zombie.onu_id)
        .outerjoin(job_onu, job_onu.id == Job.onu_id)
        .where(
        zombie.id != Job.id,
        or_(
            zombie.olt_id == Job.olt_id,
            and_(
                sibling.host == Olt.host,
                sibling.cli_port.is_not_distinct_from(Olt.cli_port),
                sibling.snmp_port.is_not_distinct_from(Olt.snmp_port),
            ),
        ),
        or_(
            zombie.onu_id == Job.onu_id,
            zombie.onu_id.is_(None),
            Job.onu_id.is_(None),
            and_(
                zombie_onu.serial_number.is_not(None),
                func.length(zombie_onu.serial_number) > 0,
                func.upper(zombie_onu.serial_number)
                == func.upper(job_onu.serial_number),
            ),
        ),
        zombie.error_code.in_(ZOMBIE_EVIDENCE_ERROR_CODES),
        or_(
            and_(zombie.status.in_(("pending", "failed")),
                 anchor > now - TIMEOUT_THREAD_WINDOW,
                 anchor < now + TIMEOUT_THREAD_WINDOW),
            and_(zombie.status == "cancelled",
                 zombie.finished_at > now - TIMEOUT_THREAD_WINDOW,
                 zombie.finished_at < now + TIMEOUT_THREAD_WINDOW),
            # Jendela zombie WorkerDied dari zombie_until
            # (putaran 323 C1), cermin _write_busy_condition.
            _zombie_until_active(zombie.zombie_until, now),
        )))
    # Cap zombie tulis sinkron ikut menahan (putaran 307
    # C1): thread zombie fase tulis langsung API tidak
    # meninggalkan baris Job ber-error_code zombie, jadi
    # zombie_exists di atas buta terhadapnya dan kandidat
    # ACS pengubah perangkat terklaim di dalam jendela cap
    # selagi thread itu masih mungkin mengirim perintah.
    # Capnya per device fisik, lingkup yang sama dengan
    # cabang zombie se-OLT di atas; kandidat tulis CLI
    # sudah ditahan cap yang sama lewat
    # _write_busy_condition.
    return or_(
        ~Job.job_type.in_(DEVICE_WRITE_JOB_TYPES),
        and_(~zombie_exists, ~_cli_write_zombie_exists(now)),
    )


def _write_busy_condition(now=None):
    """Kandidat klaim boleh diambil dari sisi kesibukan tulis device.

    Job tulis CLI tidak diklaim selagi job tulis lain berstatus
    running pada device fisik yang sama (putaran 104 C5):
    sebelumnya kandidat seperti itu diklaim hanya untuk ditunda
    3-8 detik oleh kunci tulis worker, dan siklus klaim-tunda itu
    (±10 statement DB + recheck penuh per siklus) membuat backlog
    tulis massal satu OLT memonopoli slot klaim — tier aging
    mendahulukan job massal tua sehingga job operator OLT lain
    kelaparan slot sampai backlog menyusut. Predikat device
    sama mengikuti _device_olt_condition (host + port CLI/SNMP,
    port kosong hanya cocok port kosong lewat IS NOT DISTINCT
    FROM). Penundaan pasca-klaim tetap menjadi fallback untuk
    kunci tulis yang dipegang aksi langsung API tanpa baris job.

    Jendela zombie batas keras ikut memblokir (putaran 179 C1):
    job tulis yang baru gagal JobTimeoutError (pending-retry
    atau failed terminal) meninggalkan thread transport yang
    bisa masih mengirim perintah sampai TIMEOUT_THREAD_WINDOW
    sesudah kegagalannya dicatat (updated_at barisnya), walau
    statusnya sudah bukan running dan kunci tulis sudah lepas.
    Tanpa jendela ini job tulis berikutnya langsung diklaim dan
    membuka sesi config kedua selagi thread zombie hidup —
    persis tumpang tindih yang serialisasi tulis ada untuk
    mencegah; lantai retry hanya menunda job yang sama.
    Kandidat tidak memblokir dirinya sendiri.
    """
    if now is None:
        now = datetime.now(UTC)
    running = aliased(Job)
    sibling = aliased(Olt)
    # Saudara seperangkat dinilai lewat JOIN di dalam EXISTS, bukan
    # subquery IN bersarang dua lapis: bentuk IN lama membuat
    # SQLAlchemy menarik tabel olts luar ke FROM subquery terdalam
    # (cross join "olts_1, olts"), sehingga himpunan saudara menjadi
    # semua OLT yang punya kembaran host/port di mana pun dan satu
    # job tulis berjalan memblokir klaim tulis di semua OLT
    # (terbukti di DB tes putaran 105: kandidat OLT lain ikut
    # terblokir). JOIN satu lapis berkorelasi benar ke Olt kandidat.
    busy = exists(
        select(running.id)
        .join(sibling, running.olt_id == sibling.id)
        .where(
            running.job_type.in_(WRITE_JOB_TYPES),
            or_(
                running.status == "running",
                and_(
                    running.id != Job.id,
                    running.error_code.in_(ZOMBIE_EVIDENCE_ERROR_CODES),
                    or_(
                        and_(
                            running.status.in_(("pending", "failed")),
                            # Jangkar jendela: baris failed dinilai
                            # dari finished_at (waktu pencatatan
                            # terminal), bukan updated_at — scrub
                            # housekeeping menulis ulang baris
                            # terminal berpayload rahasia ~1 jam
                            # sesudah gagal dan onupdate menaikkan
                            # updated_at, sehingga jendela zombie
                            # hidup lagi dan memblokir tulis 5
                            # menit tanpa thread apa pun (putaran
                            # 260). Baris pending tetap updated_at
                            # (scrub tidak menyentuhnya; finished_at
                            # pending bisa sisa percobaan lama).
                            # coalesce menjaga baris failed warisan
                            # ber-finished_at NULL tetap terblokir
                            # seperti sebelumnya.
                            func.coalesce(
                                case((running.status == "failed",
                                      running.finished_at),
                                     else_=None),
                                running.updated_at)
                            > now - TIMEOUT_THREAD_WINDOW,
                            # Batas atas jendela (putaran 203 C3):
                            # cap masa depan memenuhi batas bawah
                            # pada setiap klaim sampai masa depan
                            # itu ditambah jendela lewat, sehingga
                            # satu cap masa depan memblokir klaim
                            # tulis perangkat itu tanpa batas.
                            # Jendela dinilai dari umur absolut cap:
                            # cap masa depan dalam satu jendela tetap
                            # memblokir sampai cap+jendela (thread
                            # bisa baru saja gagal dengan jam
                            # bergeser), cap masa depan jauh bukan
                            # bukti thread hidup.
                            func.coalesce(
                                case((running.status == "failed",
                                      running.finished_at),
                                     else_=None),
                                running.updated_at)
                            < now + TIMEOUT_THREAD_WINDOW,
                        ),
                        # Retry timeout yang dibatalkan (putaran 230
                        # C1): error_code dipertahankan pembatalan
                        # sebagai bukti zombie, dan jendelanya
                        # dinilai dari finished_at (waktu batal,
                        # tidak ikut maju oleh sentuhan
                        # housekeeping sesudahnya) dengan batas dua
                        # sisi yang sama.
                        and_(
                            running.status == "cancelled",
                            running.finished_at > now - TIMEOUT_THREAD_WINDOW,
                            running.finished_at < now + TIMEOUT_THREAD_WINDOW,
                        ),
                        # Jendela zombie WorkerDied dari
                        # zombie_until (putaran 323 C1): handler
                        # zombie hidup sampai batas kerasnya,
                        # melewati jangkar 300 detik di atas.
                        _zombie_until_active(running.zombie_until, now),
                    ),
                ),
            ),
            or_(
                running.olt_id == Job.olt_id,
                and_(
                    sibling.host == Olt.host,
                    sibling.cli_port.is_not_distinct_from(Olt.cli_port),
                    sibling.snmp_port.is_not_distinct_from(Olt.snmp_port),
                ),
            ),
        )
    )
    return or_(Job.job_type.notin_(WRITE_JOB_TYPES),
               and_(~busy, ~_cli_write_zombie_exists(now)))


def _cli_write_zombie_exists(now):
    """EXISTS cap zombie tulis sinkron untuk device kandidat.

    Fase tulis sinkron (aksi langsung API, probe community) yang
    dibatalkan di tengah CLI melepas kunci advisory selagi thread
    transport-nya masih bisa mengirim perintah, dan tidak punya
    baris job JobTimeoutError yang menahan klaim berikutnya
    (putaran 239 C1). Cap settings per device (db.
    stamp_cli_write_zombie) adalah buktinya: kunci settings
    dihitung ulang di SQL dari kolom Olt kandidat dengan rumus
    device_key yang sama (host ternormalisasi + port, atau
    id:<olt_id> bila host kosong), lalu jendela epoch-nya dinilai
    dua sisi seperti jendela JobTimeoutError (203 C3). Nilai cap
    yang bukan angka dijaga regex sebelum cast: cap korup tidak
    boleh meledakkan query klaim dan menghentikan worker."""
    from app.models.setting import Setting

    # host() membuang netmask: CAST inet ke teks memberi akhiran
    # /32 yang tidak ada pada str(IPv4Address) Python, sehingga
    # kunci SQL tidak akan pernah sama dengan kunci penulis cap.
    host_text = func.coalesce(func.trim(func.host(Olt.host)), "")
    dkey = case(
        (host_text == "", "id:" + cast(Olt.id, String)),
        else_=func.lower(host_text) + ":" +
        func.coalesce(cast(Olt.cli_port, String), "") + "/" +
        func.coalesce(cast(Olt.snmp_port, String), ""))
    key = "cli_write_zombie:" + func.substr(
        func.encode(func.sha256(func.convert_to(dkey, "UTF8")), "hex"),
        1, 32)
    epoch_text = Setting.value.op("->>")("zombie_epoch")
    # Regex bentuk saja tidak cukup (putaran 262): teks numerik
    # di luar rentang float8 ("1e400", ratusan digit) lolos regex
    # lalu cast-nya meledakkan query klaim dengan galat out of
    # range, persis yang penjaga ini ada untuk mencegah. Batas
    # panjang menutupnya: epoch sah dari time.time() tidak
    # pernah melewati 32 karakter. jsonb_typeof menyamakan
    # penilaian dengan cli_write_zombie_epoch_active di Python
    # (hanya angka JSON; epoch berbentuk string hasil edit
    # manual adalah cap korup, bukan bukti zombie, di kedua
    # jalur). CASE bersarang: cast hanya dievaluasi di cabang
    # yang kedua penjaganya lolos.
    epoch = case(
        (and_(
            func.jsonb_typeof(Setting.value["zombie_epoch"]) == "number",
            func.length(epoch_text) <= 32,
            epoch_text.op("~")(
                r"^-?[0-9]+(\.[0-9]+)?([eE][+-]?[0-9]+)?$")),
         cast(epoch_text, Float)),
        else_=None)
    now_epoch = now.timestamp()
    window = TIMEOUT_THREAD_WINDOW.total_seconds()
    return exists(
        select(Setting.key).where(
            Setting.key == key,
            epoch > now_epoch - window,
            epoch < now_epoch + window))


async def _mark_exhausted_onu_effects(
        db: AsyncSession, transitioned, *,
        write_action: str = "onu.write.worker_died",
        write_reason: str = (
            "worker died while a write job was running "
            "and attempts are exhausted; the device state "
            "may not match the DB")) -> None:
    """Penanda ONU untuk job yang ditutup failed karena percobaan habis.

    Satu definisi untuk stale-release (job running yang worker-nya
    mati), sapuan klaim (job pending yang anggarannya sudah
    habis), dan kegagalan terminal jalur _fail worker (putaran
    161): ketiganya berarti eksekusi sebelumnya bisa sudah
    menerapkan sebagian perintah ke device, jadi baris ONU-nya
    wajib membawa penanda yang sama (configuring authorize ditutup
    failed, replace/move failed + last_sync_at kosong, job tulis
    lain last_sync_at kosong + activity log peringatan). Caller
    yang commit; di sini hanya flush log sapuan."""
    # Job authorize yang ditutup failed juga menutup baris
    # configuring-nya (K1).
    dead_onu_ids = [row.onu_id for row in transitioned
                    if row.job_type == "authorize_onu"
                    and row.onu_id is not None]
    # Replace/move yang percobaannya habis: langkah hapus/
    # otorisasi bisa sudah teraplikasi sebagian di perangkat,
    # tetapi blok pemulihan handler (yang menandai failed +
    # last_sync_at kosong) tidak pernah jalan.
    replaced_onu_ids = [row.onu_id for row in transitioned
                        if row.job_type in ("replace_onu", "move_onu")
                        and row.onu_id is not None]
    # Job tulis konfigurasi ONU lain yang percobaannya habis
    # (temuan putaran 56): perangkat bisa sudah menerapkan
    # sebagian (profil TR-069 terpasang, IP manajemen berubah,
    # ONU terhapus) sementara baris DB tetap success
    # ber-last_sync_at lama tanpa penanda apa pun, dan sinkron
    # inventaris tidak membaca metode TR-069/IP manajemen
    # sehingga divergensinya bertahan diam-diam. Barisnya
    # ditandai last_sync_at kosong + activity log peringatan.
    # Reboot tidak masuk: ia tidak mengubah konfigurasi.
    write_rows = [row for row in transitioned
                  if row.job_type in _ONU_WRITE_DIVERGENCE_TYPES
                  and row.onu_id is not None]
    if dead_onu_ids:
        await db.execute(
            update(Onu).where(Onu.id.in_(dead_onu_ids),
                              Onu.config_state == "configuring",
                              Onu.deleted_at.is_(None))
            .values(config_state="failed"))
    # Tanpa penanda ini baris replace/move di atas tetap
    # config_state success ber-last_sync_at lama dan sinkron
    # inventaris berikutnya meng-auto-hapus baris pelanggan yang
    # serialnya hilang dari snapshot. Penanda yang sama dengan
    # jalur gagal handler: failed + last_sync_at kosong menahan
    # auto-hapus sampai operator memutuskan (resync/hapus).
    if replaced_onu_ids:
        await db.execute(
            update(Onu).where(Onu.id.in_(replaced_onu_ids),
                              Onu.deleted_at.is_(None))
            .values(config_state="failed", last_sync_at=None))
    if write_rows:
        # last_sync_at kosong menandai baris belum terverifikasi
        # terhadap perangkat (dan menahan auto-hapus sinkron
        # sampai operator memutuskan, sama seperti replace/move);
        # config_state sengaja tidak diubah menjadi failed karena
        # penerapan sebagian bisa saja justru berhasil penuh di
        # perangkat — yang jujur adalah "belum terverifikasi",
        # bukan "gagal". Activity log per job memberi operator
        # jejak divergensi yang harus diperiksa/dijalankan ulang.
        from app.repositories.activity_log_repo import log_activity

        await db.execute(
            update(Onu).where(
                Onu.id.in_([row.onu_id for row in write_rows]),
                Onu.deleted_at.is_(None))
            .values(last_sync_at=None))
        # Satu flush untuk seluruh baris log sapuan (putaran 121):
        # bentuk lama membayar INSERT+flush per job di dalam
        # transaksi yang memegang kunci baris hasil UPDATE di atas.
        for row in write_rows:
            await log_activity(
                db, action=write_action, entity_type="onu",
                entity_id=str(row.onu_id), success=False,
                user_id=row.created_by, job_id=row.id,
                olt_id=row.olt_id, onu_id=row.onu_id,
                after={"reason": write_reason,
                       "needs_sync": True, "job_type": row.job_type},
                flush=False)
        await db.flush()


async def _fail_exhausted_pending(db: AsyncSession) -> int:
    """Tutup failed job pending yang anggaran percobaannya sudah habis.

    Jalur normal tidak pernah menyisakan pending seperti itu
    (mark_failed menutup failed pada attempts >= max_attempts,
    requeue menurunkan attempts), tetapi baris warisan/suntingan
    manual bisa: tanpa sapuan ini klaim menjalankannya melewati
    anggarannya, dan untuk kelas sekali-percobaan (reboot/reset
    ber-attempts >= 1, max_attempts warisan > 1) itu berarti
    perintah yang bisa sudah terkirim dijalankan kedua kalinya —
    invarian kelas yang ditegakkan enqueue, jalur gagal, shutdown,
    dan stale-release (putaran 110/122/140) masih bolong di titik
    klaim (putaran 143 C2). Penanda ONU-nya sama dengan
    stale-release lewat _mark_exhausted_onu_effects. Caller yang
    commit (satu transaksi dengan klaim sesudahnya)."""
    now = datetime.now(UTC)
    stmt = (
        update(Job)
        .where(Job.status == "pending",
               or_(Job.attempts >= Job.max_attempts,
                   and_(Job.job_type.in_(SINGLE_ATTEMPT_JOB_TYPES),
                        Job.attempts >= 1)))
        .values(status="failed", finished_at=now,
                locked_at=None, locked_by=None,
                duration_ms=_duration_ms_sql(now),
                # Kode bukti zombie dipertahankan seperti jalur
                # pembatalan (230 C1): baris pending anggaran
                # habis ber-WorkerDied/JobTimeoutError dan
                # zombie_until aktif yang kodenya diganti
                # AttemptsExhausted kehilangan bukti thread
                # transport lamanya, sehingga penulis berikutnya
                # langsung terklaim di tengah jendela zombie
                # (putaran 333 C2). Pesan tetap menyatakan
                # anggaran habis.
                error_code=case(
                    (Job.error_code.in_(ZOMBIE_EVIDENCE_ERROR_CODES),
                     Job.error_code),
                    else_="AttemptsExhausted"),
                error_message="Job attempts were already exhausted before "
                              "the claim; the job was not run again")
        .returning(Job.id, Job.onu_id, Job.job_type, Job.olt_id,
                   Job.created_by)
    )
    result = await db.execute(stmt)
    rows = result.all() if hasattr(result, "all") else []
    if rows:
        await _mark_exhausted_onu_effects(db, rows)
    return len(rows) if rows else (getattr(result, "rowcount", 0) or 0)


# Plafon seberapa jauh run_after job pending boleh berada di masa
# depan. Tidak ada jalur kode yang menjadwalkan job lebih jauh
# dari ini: backoff retry terbesar ~4,3 jam (30*2^9 detik) dan
# requeue_unpenalized menjepit jedanya ke plafon yang sama. Baris
# pending ber-run_after melewati plafon (suntingan manual, baris
# warisan, jam proses yang sempat melompat) tidak pernah diklaim,
# tidak pernah dinilai _defer_expired (penilaian itu hanya jalan
# sesudah klaim), dan tidak terhitung macet oleh metrik sistem
# (macet mensyaratkan run_after sudah lewat): job berkala yang
# tertimpa baris seperti itu berhenti selamanya karena indeks
# anti-tumpuk menganggapnya masih pending (putaran 215 C1).
MAX_RUN_AFTER_AHEAD = timedelta(days=1)


async def clamp_far_future_run_after(db: AsyncSession, now: datetime) -> int:
    """Tarik run_after pending yang melewati plafon kembali ke now.

    Satu UPDATE pada jalur klaim, pola cancel_pending_for_inactive_olts:
    baris yang tertarik menjadi bisa diklaim pada siklus ini juga,
    dan penilaian penundaan sesudah klaim (batas absolut
    _defer_expired) yang memutuskan nasibnya secara jujur.
    run_after di dalam plafon (backoff/penundaan sah) tidak
    disentuh."""
    stmt = (
        update(Job)
        .where(Job.status == "pending",
               Job.run_after > now + MAX_RUN_AFTER_AHEAD)
        .values(run_after=now)
    )
    result = await db.execute(stmt)
    return getattr(result, "rowcount", 0) or 0


async def _sweep_isolated(db: AsyncSession, label: str, sweep) -> None:
    """Jalankan satu sapuan pra-klaim dalam savepoint sendiri.

    Kegagalan sapuan di-rollback ke savepoint dan dicatat,
    bukan diteruskan menghentikan klaim (putaran 323 C7).
    Sesi tanpa begin_nested (fake tes) menjalankan sapuan
    langsung dengan penangkapan yang sama. Pembatalan tidak
    ditelan: penghentian tetap penghentian.
    """
    begin_nested = getattr(db, "begin_nested", None)
    try:
        if callable(begin_nested):
            async with begin_nested():
                await sweep()
        else:
            await sweep()
    except Exception:
        log.warning("sapuan pra-klaim %s gagal; klaim dilanjutkan "
                    "dan sapuan dicoba lagi klaim berikut",
                    label, exc_info=True)


async def claim_next(db: AsyncSession, worker_name: str) -> Job | None:
    """Lock and claim the single highest-priority runnable job, or None if none is ready.
    Caller owns the transaction: commit to keep the claim, rollback to release the lock.
    """
    # Sapuan pra-klaim terisolasi savepoint (putaran 323 C7):
    # satu baris racun yang membuat sapuan melempar galat
    # deterministik sebelumnya menghentikan SELURUH antrean —
    # setiap claim_one gagal di sapuan yang sama sebelum
    # sempat memilih job, selagi heartbeat worker tetap
    # hidup. Kegagalan sapuan kini dicatat dan klaim lanjut;
    # keamanan tidak bergantung sapuan karena predikat
    # runnable sendiri mengecualikan OLT nonaktif dan
    # anggaran habis, dan sapuan dicoba lagi klaim berikut.
    await _sweep_isolated(db, "inactive-olt",
                          lambda: cancel_pending_for_inactive_olts(db))
    # Sapuan run_after masa depan jauh (putaran 215 C1): baris
    # pending yang run_after-nya melewati plafon sah ditarik ke
    # now supaya bisa diklaim dan dinilai, bukan tertinggal
    # pending selamanya di luar jangkauan klaim maupun metrik
    # macet.
    await _sweep_isolated(db, "far-future-run-after",
                          lambda: clamp_far_future_run_after(
                              db, datetime.now(UTC)))
    # Sapuan anggaran habis: pending yang attempts-nya sudah
    # mencapai max_attempts (atau kelas sekali-percobaan yang
    # sudah pernah dicoba) ditutup failed, bukan diklaim dan
    # dijalankan melewati anggarannya.
    await _sweep_isolated(db, "exhausted-pending",
                          lambda: _fail_exhausted_pending(db))
    # Lapis tambahan K2: job milik OLT nonaktif/terhapus tidak pernah
    # diklaim (recheck run_job tetap membatalkannya bila lolos).
    # of=Job wajib: PostgreSQL menolak FOR UPDATE polos pada sisi nullable
    # outer join ("FOR UPDATE cannot be applied to the nullable side of
    # an outer join") — tanpa of=Job setiap klaim gagal dan worker berhenti
    # mengklaim job sama sekali (insiden produksi 2026-12-04 05:07 WIB,
    # terdeteksi jalan 05:20 dari 6 job pending tanpa job berjalan).
    now = datetime.now(UTC)
    # Dua langkah tier (putaran 279 E): aged dulu, muda hanya
    # bila aged kosong. Semantik urutan sama dengan CASE lama,
    # tiap langkah dilayani indeks parsial pending-nya.
    aged_stmt, young_stmt = _claim_stmts(now)
    job = (await db.execute(aged_stmt)).scalar_one_or_none()
    if job is None:
        job = (await db.execute(young_stmt)).scalar_one_or_none()
    if job is None:
        return None
    job.status = "running"
    job.attempts += 1
    job.locked_at = datetime.now(UTC)
    job.locked_by = worker_name
    job.started_at = datetime.now(UTC)
    # Klaim pertama dicatat sekali dan tidak pernah dibersihkan
    # requeue: jangkar batas penundaan worker (putaran 122).
    if getattr(job, "first_claimed_at", None) is None:
        job.first_claimed_at = job.started_at
    # Penanda handler-mulai milik klaim ini saja: dibersihkan
    # tiap klaim baru supaya stale-release menilai klaim yang
    # sedang berjalan, bukan sisa percobaan sebelumnya
    # (putaran 179 C3).
    job.handler_started_at = None
    # Pesan/kode galat percobaan sebelumnya dibersihkan klaim
    # (putaran 257 C6): job retry yang sedang running tampil
    # membawa sebab percobaan pertamanya seolah keadaan
    # percobaan yang berjalan. Aman terhadap bukti zombie:
    # gerbang klaim menilai baris pending sebelum klaim
    # (cabang zombie mengecualikan kandidat sendiri), dan
    # selama running cabang running yang memblokir penulis
    # lain.
    job.error_message = None
    job.error_code = None
    # Jendela zombie percobaan sebelumnya berakhir pada klaim
    # ini (putaran 323 C1): gerbang klaim sudah menilai baris
    # pending sebelum klaim, dan selama running cabang
    # running yang memblokir penulis lain.
    job.zombie_until = None
    await db.flush()
    return job

_TOKEN_UNSET = object()


def _claim_condition(job_id: int, started_at: datetime | None):
    """Syarat fencing penyelesaian job: baris harus masih `running` pada
    klaim yang sama persis (started_at token klaim).

    Tanpa syarat ini, worker yang dianggap mati (stale-release me-requeue
    job-nya, worker lain mengklaim dan menjalankannya) lalu hidup lagi
    akan menimpa hasil klaim baru dengan hasil basi-nya: sukses zombie
    menghapus kegagalan klaim baru, gagal zombie mengantrekan ulang job
    yang sedang berjalan. started_at adalah token yang tepat: ditulis
    tiap klaim, tidak disentuh heartbeat, dan di-NULL-kan requeue.
    """
    cond = [Job.id == job_id, Job.status == "running"]
    cond.append(Job.started_at.is_(None) if started_at is None
                else Job.started_at == started_at)
    return cond


async def mark_handler_started(db: AsyncSession, job_id: int,
                               started_at: datetime | None) -> bool:
    """Catat handler klaim ini mulai jalan; commit di sini.

    Dipanggil worker tepat sebelum handler dipanggil, ter-fencing
    token klaim: False berarti klaim sudah berpindah (stale-release
    mengambilnya) dan handler tidak boleh jalan. Commit membuat
    penanda persisten sebelum perintah device apa pun terkirim,
    jadi stale-release sesudahnya bisa membedakan klaim yatim
    pra-handler dari worker mati di tengah handler (putaran 179
    C3). Galat DB merambat: handler tidak jalan tanpa penanda,
    karena menjalankan handler kelas sekali-percobaan tanpa
    penanda mengembalikan risiko reboot ganda yang penanda ini
    ada untuk mencegah."""
    outcome = await db.execute(
        update(Job).where(*_claim_condition(job_id, started_at))
        .values(handler_started_at=datetime.now(UTC))
    )
    if not outcome.rowcount:
        await db.rollback()
        return False
    await db.commit()
    return True


# Batas kedalaman sanitasi result: result handler sah bersarang
# hanya beberapa tingkat. Struktur sirkular atau bersarang ribuan
# tingkat dari bug handler membuat rekursi Python di bawah
# meledak RecursionError yang lolos dari penjaga 140 C2 dan
# membalik job yang sudah sukses di perangkat menjadi gagal +
# retry (putaran 146 C2). Melewati batas, nilai menjadi None
# (tidak terbaca), bukan ledakan.
_JSON_SAFE_MAX_DEPTH = 32

# Batas int yang masih bisa diserialisasi JSON: konversi int ke
# teks Python menolak lebih dari 4300 digit, jadi int di luar
# batas ini membuat json.dumps hasil sanitasi tetap meledak di
# flush mark_success (putaran 152 C1). Nilai sah handler (id,
# hitungan, counter) jauh di bawah batas ini.
_JSON_SAFE_INT_LIMIT = 10 ** 4300


def bounded_json_int(value: int) -> int | None:
    """Int yang pasti bisa diserialisasi JSON, atau None.

    Satu definisi untuk sanitasi result jalur tulis (di sini) dan
    sensor payload jalur baca (job_service._scrub_value): int
    raksasa dari bug handler atau baris JSONB suntingan manual
    tidak boleh meledakkan serialisasi respons/penanda sukses."""
    return value if -_JSON_SAFE_INT_LIMIT < value < _JSON_SAFE_INT_LIMIT\
        else None


def _json_safe_key(key: object) -> str:
    # Kunci teks ASCII bersih adalah bentuk sahnya sendiri:
    # tanpa NUL ia tidak mungkin ber-surogat, jadi encode
    # db_safe_text per kunci pada lintasan scrub/redaksi
    # (putaran 465 E) dilewati. Kunci non-ASCII tetap dinilai
    # db_safe_text utuh di bawah.
    if isinstance(key, str) and key.isascii() and "\x00" not in key:
        return key
    try:
        return db_safe_text(str(key))
    except Exception:
        # Kunci int raksasa meledak ValueError pada str(), kunci
        # objek aneh bisa meledak apa pun: kunci tidak terbaca
        # lebih jujur daripada sanitasi yang ikut meledak.
        return "<unreadable key>"


def _json_safe_value(value: object, _depth: int = 0) -> object:
    """Salinan nilai yang pasti bisa disimpan JSONB.

    float non-finite menjadi None (token NaN/Infinity bukan JSON
    sah dan ditolak Postgres di flush), Decimal menjadi float
    (non-finite menjadi None), tanggal/waktu menjadi ISO, tuple/
    set menjadi list, kunci dict bukan-teks menjadi teksnya, dan
    tipe lain menjadi teksnya. Nilai yang sudah aman JSON tidak
    berubah. Int di luar batas serialisasi dan nilai yang
    konversi teksnya meledak menjadi None (putaran 152 C1):
    sanitasi adalah jaring terakhir penanda sukses dan tidak
    boleh gagal karena bentuk masukannya sendiri."""
    if _depth > _JSON_SAFE_MAX_DEPTH:
        return None
    if isinstance(value, str):
        # NUL/surogat tunggal lolos json.dumps tetapi ditolak
        # JSONB Postgres (putaran 287 C1): jaminan "pasti bisa
        # disimpan" fungsi ini wajib menutupnya.
        return db_safe_text(value)
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int):
        return bounded_json_int(value)
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, Decimal):
        try:
            as_float = float(value)
        except (OverflowError, ValueError):
            return None
        return as_float if math.isfinite(as_float) else None
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, dict):
        return {_json_safe_key(k): _json_safe_value(v, _depth + 1)
                for k, v in value.items()}
    if isinstance(value, list | tuple | set | frozenset):
        return [_json_safe_value(v, _depth + 1) for v in value]
    try:
        return db_safe_text(str(value))[:10_000]
    except Exception:
        return None


def _has_db_unsafe_text(value: object, _depth: int = 0) -> bool:
    """Ada string ber-NUL/surogat tunggal di nilai ini (kunci ikut)?

    Pindaian pendamping jalur cepat _json_safe_result: dumps
    yang lolos tidak membuktikan JSONB menerima teksnya.
    Melewati batas kedalaman menjawab True supaya sanitasi
    (yang memotong subtree itu menjadi None) yang memutuskan,
    dan struktur siklik tidak membuat pindaian ini berputar."""
    if _depth > _JSON_SAFE_MAX_DEPTH:
        return True
    if isinstance(value, str):
        return db_safe_text(value) is not value
    if isinstance(value, dict):
        return any(
            (isinstance(k, str) and db_safe_text(k) is not k)
            or _has_db_unsafe_text(v, _depth + 1)
            for k, v in value.items())
    if isinstance(value, list | tuple | set | frozenset):
        return any(_has_db_unsafe_text(v, _depth + 1) for v in value)
    return False


def _json_safe_result(result: object) -> object:
    """Result handler yang aman disimpan ke kolom JSONB.

    Handler sudah sukses dan tulisan device-nya teraplikasi saat
    mark_success dipanggil: result berfloat NaN/Infinity atau
    bertipe tak ter-serialisasi (Decimal/datetime dari bug handler)
    yang meledak di flush mengubah job sukses menjadi gagal dan
    me-retry pekerjaan yang sudah selesai (putaran 140 C2).
    Result bersih diteruskan apa adanya; result rusak disanitasi
    seperlunya dan dicatat, bukan menggagalkan penandaan sukses."""
    # Result tingkat atas wajib dict (putaran 277): kolom
    # result ber-CHECK objek dan JobOut.result dict | None,
    # jadi result list/string/angka dari handler menyimpang
    # sebelumnya tersimpan lalu meledakkan pembacaan job
    # menjadi 500. Bentuk itu tidak terbaca (None), sama
    # seperti result yang gagal disanitasi di bawah, supaya
    # penandaan sukses tidak pernah gagal karenanya.
    if result is not None and not isinstance(result, dict):
        log.warning(
            "result handler bukan dict; disimpan sebagai "
            "tidak terbaca (tipe %s)", type(result).__name__)
        return None
    try:
        json.dumps(result, allow_nan=False)
        if not _has_db_unsafe_text(result):
            return result
        # dumps lolos tetapi ada teks ber-NUL/surogat tunggal:
        # JSONB Postgres menolaknya di flush (putaran 287 C1),
        # jadi result tetap wajib lewat sanitasi.
        log.warning(
            "result handler memuat teks yang ditolak JSONB; "
            "disanitasi sebelum disimpan (tipe %s)",
            type(result).__name__)
    except (TypeError, ValueError, RecursionError):
        log.warning(
            "result handler tidak aman JSON; disanitasi sebelum "
            "disimpan (tipe %s)", type(result).__name__)
    # Hasil sanitasi diverifikasi ulang (putaran 152 C1): jaminan
    # fungsi ini adalah keluaran yang benar-benar bisa
    # diserialisasi, bukan sekadar "sudah melewati sanitasi".
    # Bila sanitasi sendiri gagal atau keluarannya tetap tidak
    # sah, result menjadi None (kolom JSONB nullable: tidak
    # terbaca) alih-alih meledakkan penanda sukses job yang
    # pekerjaannya sudah selesai di perangkat.
    try:
        sanitized = _json_safe_value(result)
        json.dumps(sanitized, allow_nan=False)
        return sanitized
    except Exception:
        log.warning(
            "result handler gagal disanitasi; disimpan sebagai "
            "tidak terbaca (tipe %s)", type(result).__name__)
        return None


# Tipe job yang result-nya memang permukaan manager khusus:
# output/running_config-nya config utuh keputusan pemilik,
# digerbang peran di jalur baca redact_job dan di-scrub
# housekeeping sesudah 1 jam. Redaksi titik tulis di bawah
# mempertahankan dua kunci itu hanya untuk tipe ini.
_RESULT_SENSITIVE_JOB_TYPES = frozenset(
    {"refresh_onu_detail", "read_onu_running_config"})
_RESULT_PRESERVED_KEYS = frozenset({"output", "running_config"})


def _redact_result_value(value: object, job_type: str | None,
                         _depth: int = 0, _top: bool = True) -> object:
    """Salinan result tanpa rahasia, untuk disimpan mark_success.

    Redaksi jalur baca redact_job hanya menutup kunci tingkat
    atas yang dikenal; rahasia bersarang (steps[].command,
    nested.password) sebelumnya tersimpan utuh di DB dan keluar
    ke semua pembaca JobOut (putaran 275 D2). Di sini setiap
    string melewati redact_secrets dan nilai berkunci rahasia
    (is_secret_key_name, definisi bersama sensor payload)
    menjadi None pada kedalaman berapa pun. Struktur dan nilai
    non-rahasia dipertahankan. Melewati batas kedalaman subtree
    menjadi None, pola sanitasi JSON di atas.
    """
    from app.drivers.errors import (
        is_secret_key_name,
        pair_name_is_secret,
        redact_secrets,
    )

    if _depth > _JSON_SAFE_MAX_DEPTH:
        return None
    if isinstance(value, dict):
        # Pasangan {path, value} berpath rahasia: kunci "value"
        # sendiri tidak rahasia dan nilai telanjangnya tidak
        # dikenali redact_secrets, jadi pasangan ini disensor
        # pola _scrub_value/_redacted_detail (289 D5).
        path_secret = is_secret_key_name(value.get("path"))
        # Kunci nama selain "path" dinilai definisi bersama
        # yang sama dengan sensor payload (342 C342-1).
        path_secret = path_secret or pair_name_is_secret(value)
        out = {}
        for key, item in value.items():
            # Kunci disanitasi di lintasan yang sama (putaran
            # 465 E): redact_job tidak lagi membayar lintasan
            # _json_safe_value terpisah atas seluruh result
            # sebelum redaksi ini, jadi kunci bukan-teks/korup
            # dan skalar korup dinormalkan di sini, definisi
            # yang sama dengan sanitasi result jalur tulis.
            # Penilaian rahasia tetap atas kunci aslinya.
            # Kunci ikut diredaksi sebagai teks (putaran 509
            # D1, cermin _scrub_value dan detail fault TR-069
            # putaran 265): kunci berbentuk teks perintah
            # perangkat ("wifi key <nilai>") sebelumnya
            # tersimpan utuh di DB dan keluar ke JobOut walau
            # nilainya sudah disensor sensor nama kunci.
            out_key = redact_secrets(_json_safe_key(key))
            if _top and key in _RESULT_PRESERVED_KEYS\
                    and job_type in _RESULT_SENSITIVE_JOB_TYPES:
                # Config utuh dipertahankan, tetapi tetap aman
                # JSON: teks ber-NUL/surogat tunggal dari baris
                # korup tidak boleh meledakkan serialisasi.
                out[out_key] = _json_safe_value(item)
            elif is_secret_key_name(key) or (path_secret and key == "value"):
                out[out_key] = None
            else:
                out[out_key] = _redact_result_value(
                    item, job_type, _depth + 1, _top=False)
        return out
    if isinstance(value, (list, tuple, set, frozenset)):
        # Set/frozenset ikut direkursi (putaran 506 D1): sanitasi
        # _json_safe_value mendukungnya sebagai list, jadi bentuk
        # itu yang jatuh ke sanitasi di bawah berubah menjadi list
        # string utuh tanpa redact_secrets dan rahasia di dalamnya
        # tersimpan/keluar apa adanya.
        # Tripel parameterValues GenieACS [path, value, type]:
        # elemen nilai tripel berpath rahasia disensor (289 D5,
        # cermin _redacted_detail 287 D2). Set tidak berurutan,
        # jadi penilaian tripel hanya untuk list/tuple.
        if isinstance(value, (list, tuple)) and len(value) >= 2 \
                and isinstance(value[0], str) \
                and is_secret_key_name(value[0]):
            return [_redact_result_value(value[0], job_type,
                                         _depth + 1, _top=False),
                    None] + [
                        _redact_result_value(item, job_type,
                                             _depth + 1, _top=False)
                        for item in value[2:]]
        return [_redact_result_value(item, job_type, _depth + 1,
                                     _top=False)
                for item in value]
    if isinstance(value, str):
        # db_safe_text dulu, pola _scrub_value: redaksi di atas
        # salinan yang aman JSONB/respons (putaran 465 E).
        return redact_secrets(db_safe_text(value))
    # Skalar korup (int raksasa, float non-finite, Decimal,
    # tanggal) dinormalkan definisi sanitasi yang sama, bukan
    # diteruskan apa adanya ke serialisasi JobOut/mark_success.
    return _json_safe_value(value)


async def mark_success(db: AsyncSession, job: Job, result: dict,
                       started_at=_TOKEN_UNSET) -> bool:
    """Tandai sukses HANYA bila klaim pemanggil masih klaim yang aktif.

    Mengembalikan False (dan rollback transaksi yang BELUM commit) bila
    job sudah di-requeue/diklaim ulang di tengah jalan: penanda sukses
    zombie tidak boleh menimpa klaim baru. Catatan jujur: handler
    commit di tengah jalan (_record menulis log dan config_state),
    jadi tulisan handler yang sudah commit TIDAK bisa ditarik kembali
    oleh rollback ini — klaim kedua menjalankan ulang handler, dan
    handler wajib idempoten terhadap eksekusi ulang itu (delete
    mengakui baris yang sudah ter-soft-delete, authorize disembuhkan
    sinkron inventaris, reboot bisa terulang sekali).
    """
    await _ensure_job_loaded(db, job)
    token = job.started_at if started_at is _TOKEN_UNSET else started_at
    result = _json_safe_result(result)
    # Redaksi rahasia di titik tulis (putaran 275 D2): result
    # yang tersimpan tidak boleh bergantung pada redaksi
    # produsen dan daftar kunci jalur baca saja.
    result = _redact_result_value(
        result, getattr(job, "job_type", None))
    now = datetime.now(UTC)
    outcome = await db.execute(
        update(Job).where(*_claim_condition(job.id, token)).values(
            status="success", result=result, finished_at=now,
            duration_ms=_duration_ms(token, now),
            # Job yang berhasil sesudah percobaan gagal/penundaan tidak boleh
            # tetap membawa pesan galat percobaan sebelumnya: JobOut dan
            # halaman Logs akan menampilkan job sukses seolah gagal. Kunci
            # klaim juga dilepas supaya baris terminal tidak tampak masih
            # dipegang worker.
            error_message=None, error_code=None, locked_at=None, locked_by=None,
            # Sukses supersede bukti sentuh percobaan sebelumnya
            # (299 C2): baris terminal tidak lagi menunggu
            # pembatalan retry.
            device_may_be_touched=False,
            zombie_until=None,
        )
    )
    if not outcome.rowcount:
        await db.rollback()
        return False
    job.status = "success"
    job.result = result
    job.finished_at = now
    job.duration_ms = _duration_ms(token, now)
    job.error_message = None
    job.error_code = None
    job.locked_at = None
    job.locked_by = None
    job.device_may_be_touched = False
    await db.commit()
    return True

def _bounded_error_text(error_message: object, error_code: object) -> tuple[str, str | None]:
    """Pesan/kode galat yang pasti muat kolomnya (putaran 143 C3).

    Kolom error_code String(50): kode lebih panjang dari pemanggil
    mana pun meledak DataError di flush UPDATE penanda akhir,
    pencatatan kegagalan gagal di jalur utama dan cadangan
    (_fail_fallback mengulang kode yang sama), dan job tertinggal
    running sampai stale-release menutupnya sebagai WorkerDied
    dengan sebab aslinya hilang. Pesan non-teks (None dari
    pemanggil masa depan) meledak TypeError pada slice [:1000]
    dengan akibat yang sama. Penanda akhir adalah jaring
    terakhir pencatatan kegagalan: ia tidak boleh gagal karena
    bentuk masukannya sendiri."""
    message = error_message if isinstance(error_message, str)\
        else str(error_message or "")
    # NUL/surogat tunggal dari teks perangkat ditolak kolom
    # text Postgres: penanda akhir yang gagal flush karena
    # bentuk pesannya sendiri mengulang kelas putaran 143 C3
    # (putaran 287 C1).
    message = db_safe_text(message)
    code = None
    if error_code is not None:
        code = db_safe_text(str(error_code))[:50] or None
    return message[:1000], code


async def mark_failed(db: AsyncSession, job: Job, error_message: str, error_code: str | None = None,
                      started_at=_TOKEN_UNSET, min_delay: timedelta | None = None,
                      mark_onu_divergence: bool = False) -> bool:
    """Exponential backoff (PRD 4.5.A: retry/backoff written by hand). Gives up and marks
    the job permanently failed once max_attempts is reached.

    Bersyarat token klaim seperti mark_success: kegagalan zombie tidak
    boleh menandai klaim baru gagal atau mengantrekannya ulang. False =
    klaim sudah berpindah; transaksi di-rollback (termasuk penanda status
    OLT yang ditulis pemanggil sebelum ini).

    `min_delay` adalah lantai jeda retry di atas backoff biasa:
    kegagalan batas keras worker memakainya supaya retry job tulis
    tidak mulai selagi thread transport eksekusi sebelumnya yang
    dibatalkan masih bisa hidup (putaran 104 C8).

    `mark_onu_divergence` (putaran 161 C1): pemanggil menyatakan
    handler sudah berjalan dan kegagalannya bukan validasi pra-
    device, jadi pada penutupan terminal baris ONU menerima
    penanda divergensi yang sama dengan stale-release
    (_mark_exhausted_onu_effects): replace/move failed +
    last_sync_at kosong, job tulis lain last_sync_at kosong +
    activity log peringatan. Tanpa ini job tulis yang habis
    percobaan lewat _fail biasa (timeout di tengah urutan CLI
    sesudah sebagian perintah teraplikasi) meninggalkan baris DB
    success ber-last_sync_at lama seolah device sama dengan
    DB, dan sinkron inventaris tidak membaca metode TR-069/IP
    manajemen sehingga divergensinya bertahan diam-diam.
    """
    await _ensure_job_loaded(db, job)
    token = job.started_at if started_at is _TOKEN_UNSET else started_at
    now = datetime.now(UTC)
    # attempts ikut ditulis: _fail menaikkan attempts di memori menjadi
    # max_attempts untuk kegagalan permanen/sync, dan tanpa penulisan
    # ini baris terminal menyimpan hitungan percobaan yang lebih kecil
    # dari kenyataannya (tampil "1/3" untuk job yang sudah ditutup).
    message, code = _bounded_error_text(error_message, error_code)
    values: dict = {"error_message": message, "error_code": code,
                    "attempts": job.attempts,
                    # Bukti percobaan bisa sudah menyentuh
                    # perangkat (299 C2): penanda divergensi
                    # kegagalan ini ATAU bukti percobaan
                    # sebelumnya yang belum tersupersede sukses.
                    # Pembatalan retry menilai kolom ini.
                    "device_may_be_touched": bool(
                        getattr(job, "device_may_be_touched", False)
                        or mark_onu_divergence),
                    # Akhir jendela zombie klaim ini (putaran
                    # 323 C1): timeout batas keras mencatat
                    # pembatalan handler, thread-nya hidup
                    # sampai TIMEOUT_THREAD_WINDOW sesudahnya;
                    # WorkerDied dinilai dari mulai handler.
                    # Kode lain bukan bukti zombie: kolom
                    # dikosongkan supaya jendela lama tidak
                    # hidup lagi.
                    "zombie_until": (
                        now + TIMEOUT_THREAD_WINDOW
                        if code == "JobTimeoutError"
                        else (getattr(job, "handler_started_at", None)
                              or token or now) + WORKER_DIED_ZOMBIE_WINDOW
                        if code == "WorkerDied"
                        else None)}
    if job.attempts >= job.max_attempts:
        # Kunci klaim dilepas seperti mark_success/cancel_claimed:
        # baris terminal tidak boleh tampak masih dipegang worker.
        values.update(status="failed", finished_at=now,
                      duration_ms=_duration_ms(token, now),
                      locked_at=None, locked_by=None)
    else:
        # started_at dibersihkan: job pending tidak boleh menampilkan
        # waktu mulai percobaan sebelumnya.
        delay = backoff_delay(job.attempts)
        if min_delay is not None and min_delay > delay:
            delay = min_delay
        # handler_started_at ikut dibersihkan (putaran 224 C2):
        # penanda itu milik klaim yang berakhir di sini, pola
        # cabang requeue release_stale_locks. Membiarkannya
        # membuat baris pending hasil retry membawa penanda
        # percobaan sebelumnya, dan pembatalan retry itu
        # menghasilkan baris cancelled yang terhitung bukti
        # sesi CLI aktif oleh exists_cli_job_finished_since.
        # first_claimed_at ikut dikosongkan (putaran 233 C5):
        # jangkar batas penundaan milik percobaan yang berakhir
        # sungguhan di sini; waktu handler dan backoff percobaan
        # ini bukan penundaan percobaan berikutnya (prinsip
        # putaran 122), jadi klaim berikutnya mengjangkar ulang
        # dari started_at-nya sendiri. Penundaan di dalam satu
        # percobaan memakai requeue_unpenalized dan tidak
        # menyentuh jangkar ini.
        values.update(status="pending", run_after=now + delay,
                      locked_at=None, locked_by=None, started_at=None,
                      handler_started_at=None, first_claimed_at=None)
    outcome = await db.execute(
        update(Job).where(*_claim_condition(job.id, token)).values(**values)
    )
    if not outcome.rowcount:
        await db.rollback()
        return False
    for key, value in values.items():
        setattr(job, key, value)
    if job.status == "failed":
        await fail_configuring_onu(db, job)
        # Penanda divergensi menilai bukti sentuh perangkat
        # keseluruhan (putaran 323 C2): percobaan ini bisa gagal
        # pra-device (mark_onu_divergence False) sesudah
        # percobaan sebelumnya menyentuh perangkat sebagian, dan
        # penutupan terminalnya tetap wajib menandai divergensi
        # — syarat lama hanya penanda percobaan ini membuat
        # baris ONU tampak sama dengan perangkat padahal
        # perintah percobaan sebelumnya bisa sudah teraplikasi.
        if values["device_may_be_touched"] and getattr(job, "onu_id", None):
            # Baris transisi bentuk yang sama dengan RETURNING
            # stale-release: satu definisi penanda untuk semua
            # penutupan terminal job tulis.
            from types import SimpleNamespace

            await _mark_exhausted_onu_effects(
                db,
                [SimpleNamespace(
                    id=job.id, onu_id=job.onu_id,
                    job_type=job.job_type, olt_id=job.olt_id,
                    created_by=getattr(job, "created_by", None))],
                write_action="onu.write.failed_terminal",
                write_reason=(
                    "write job failed terminally after the handler "
                    "ran; some commands may already have been "
                    "applied and the device state may not "
                    "match the DB"))
    await db.commit()
    return True

async def requeue_unpenalized(db: AsyncSession, job: Job, delay: timedelta, reason: str,
                              started_at=_TOKEN_UNSET,
                              reset_anchor: bool = False,
                              device_may_be_touched: bool = False,
                              error_code: str | None = None) -> bool:
    """Kembalikan job ke pending TANPA menghitung percobaan gagal.

    Dipakai saat job sehat tapi belum boleh jalan (OLT-nya sedang dipakai sesi CLI lain).
    Bukan kegagalan, jadi `attempts` dikurangi lagi supaya retry/backoff tidak terpakai
    dan job tidak pernah habis percobaan hanya karena menunggu queue OLT.
    Bersyarat token klaim: requeue zombie tidak boleh menarik klaim baru
    kembali ke pending. False = klaim sudah berpindah, transaksi rollback.

    reset_anchor (putaran 236 C6): jangkar batas absolut penundaan
    (first_claimed_at) dikosongkan bila klaim ini berakhir bukan
    karena penundaan — shutdown worker atau batas fase recheck.
    Klaim yang tidak pernah dieksekusi atau percobaan yang sudah
    berakhir bukan penundaan (prinsip putaran 233 C5 yang sama
    dengan mark_failed cabang pending dan stale-release): tanpa
    reset, waktu worker mati ikut menghabiskan anggaran penundaan
    dan klaim berikutnya langsung ditutup DeferExpiredError
    dengan sebab yang salah. Penundaan sungguhan (kunci/sesi
    sibuk) mempertahankan jangkarnya.
    """
    await _ensure_job_loaded(db, job)
    token = job.started_at if started_at is _TOKEN_UNSET else started_at
    message, code = _bounded_error_text(reason, error_code)
    # Jeda di luar akal (negatif dari hitungan pemanggil yang
    # rusak, timedelta raksasa yang meledak OverflowError pada
    # penjumlahan datetime) tidak boleh menggagalkan penandaan
    # penundaan itu sendiri: jepit ke 0..1 hari, pola jepitan
    # backoff_delay.
    if not isinstance(delay, timedelta):
        delay = timedelta(0)
    delay = min(max(delay, timedelta(0)), MAX_RUN_AFTER_AHEAD)
    values = {
        "status": "pending",
        "attempts": max(0, job.attempts - 1),
        "run_after": datetime.now(UTC) + delay,
        # handler_started_at dibersihkan bersama started_at
        # (putaran 224 C2, pola mark_failed cabang pending):
        # penanda handler milik klaim yang berakhir, bukan
        # baris pending hasil penundaan.
        "locked_at": None, "locked_by": None, "started_at": None,
        "handler_started_at": None,
        # Bukti sentuh perangkat (299 C2): requeue shutdown di
        # tengah handler mengembalikan attempts, jadi tanpa
        # kolom ini pembatalan retry-nya kehilangan penanda
        # divergensi padahal perintah bisa sudah terkirim.
        # Bukti percobaan sebelumnya tidak pernah dihapus
        # penundaan berikutnya.
        "device_may_be_touched": bool(
            getattr(job, "device_may_be_touched", False)
            or device_may_be_touched),
        # error_code bawaan None (penundaan bukan kegagalan);
        # pemanggil requeue shutdown job tulis handler-started
        # memasang WorkerDied supaya predikat jendela zombie
        # klaim melihat bukti thread yang belum terbukti
        # berakhir (putaran 320 C1, pola stale-release).
        "error_message": message, "error_code": code,
        # Jendela zombie WorkerDied dari mulai handler
        # (putaran 323 C1): shutdown membatalkan handler,
        # tetapi thread transportnya hidup sampai batas
        # perintahnya; handler yang belum terbukti berakhir
        # dinilai sampai batas kerasnya seperti stale-release.
        "zombie_until": (
            (getattr(job, "handler_started_at", None) or token
             or datetime.now(UTC)) + WORKER_DIED_ZOMBIE_WINDOW
            if code == "WorkerDied" else None),
    }
    if reset_anchor:
        values["first_claimed_at"] = None
    outcome = await db.execute(
        update(Job).where(*_claim_condition(job.id, token)).values(**values)
    )
    if not outcome.rowcount:
        await db.rollback()
        return False
    for key, value in values.items():
        setattr(job, key, value)
    await db.commit()
    return True

async def cancel_claimed(db: AsyncSession, job: Job, reason: str,
                         started_at=_TOKEN_UNSET) -> bool:
    """Batalkan job yang masih running pada klaim ini (pra-eksekusi).

    Bersyarat token klaim seperti mark_success/mark_failed: pembatalan
    eksekusi zombie (klaimnya sudah di-stale-release dan diklaim ulang)
    tidak boleh membatalkan klaim baru yang sedang berjalan. False =
    klaim sudah berpindah; transaksi di-rollback.

    started_at dikosongkan (putaran 176 C1): pembatalan ini
    pra-eksekusi — handler belum berjalan dan sesi CLI belum
    pernah dibuka — jadi token klaim tidak boleh tertinggal
    sebagai bukti sesi pada baris terminal
    (exists_cli_job_finished_since menghitung cancelled
    ber-started_at sebagai sesi yang sempat berjalan, kelas
    bukti semu putaran 167/170). Durasi tetap dihitung dari
    token sebelum dikosongkan, pola requeue yang juga
    mengosongkan started_at saat klaim berakhir tanpa eksekusi.
    """
    await _ensure_job_loaded(db, job)
    token = job.started_at if started_at is _TOKEN_UNSET else started_at
    now = datetime.now(UTC)
    message, _code = _bounded_error_text(reason, None)
    values = {"status": "cancelled", "finished_at": now,
              "started_at": None,
              "duration_ms": _duration_ms(token, now),
              "error_message": message,
              # Bukti zombie percobaan sebelumnya dipertahankan
              # (putaran 230 C1, 281 C1, pola
              # cancel_preserved_error_code); klaim ini memang
              # pra-eksekusi, tetapi thread percobaan sebelumnya
              # dinilai dari finished_at baris ini.
              "error_code": preserved_zombie_error_code(
                  getattr(job, "error_code", None)),
              "locked_at": None, "locked_by": None}
    outcome = await db.execute(
        update(Job).where(*_claim_condition(job.id, token)).values(**values)
    )
    if not outcome.rowcount:
        await db.rollback()
        return False
    for key, value in values.items():
        setattr(job, key, value)
    await fail_configuring_onu(db, job)
    # Pembatalan pra-eksekusi klaim ini tidak menyentuh
    # perangkat, tetapi percobaan sebelumnya bisa sudah
    # menyentuhnya sebagian (putaran 323 C2): penanda
    # divergensi yang sama dengan pembatalan operator
    # (job_service.cancel_job) wajib lahir di sini juga,
    # kalau tidak recheck yang membatalkan retry tersentuh
    # meninggalkan baris ONU success ber-last_sync_at lama.
    if prior_attempt_may_have_touched_device(job) \
            and getattr(job, "onu_id", None):
        from types import SimpleNamespace

        await _mark_exhausted_onu_effects(
            db,
            [SimpleNamespace(
                id=job.id, onu_id=job.onu_id, job_type=job.job_type,
                olt_id=job.olt_id,
                created_by=getattr(job, "created_by", None))],
            write_action="onu.write.cancelled_after_attempt",
            write_reason=(
                "a write job was cancelled before execution after "
                "an earlier attempt may have partially applied; "
                "the device state may not match the DB"))
    await db.commit()
    return True

def _duration_ms_sql(now: datetime):
    """Durasi klaim terakhir sebagai ekspresi SQL, dijepit 0..int32.

    Cast epoch*1000 ke Integer tanpa jepitan atas meledak overflow
    Postgres untuk started_at lebih tua dari sekitar 24,8 hari
    (worker mati lama, klaim zombie tua): UPDATE penanda terminal
    gagal seluruhnya dan stale-release tidak pernah memulihkan
    queue. Jepitan least dilakukan pada nilai numerik SEBELUM
    cast, pola yang sama dengan _duration_ms jalur Python."""
    return case(
        (Job.started_at.is_not(None),
         cast(func.least(
             func.greatest(
                 func.extract("epoch", now - Job.started_at) * 1000, 0),
             2_147_483_647), Integer)),
        else_=None)


async def release_stale_locks(db: AsyncSession, older_than: timedelta) -> int:
    """Safety net for jobs whose worker died mid-run (PRD 4.5.A "timeout job gantung"):
    requeue anything still 'running' with a locked_at older than the given threshold.

    Job yang sudah habis percobaan TIDAK dikembalikan ke pending — kalau worker-nya mati
    berulang, job seperti itu akan berputar selamanya (claim -> mati -> requeue). Yang
    habis percobaan ditutup sebagai failed supaya queue bersih dan terlihat di UI.
    """
    cutoff = datetime.now(UTC) - older_than
    now = datetime.now(UTC)
    # Job running dengan locked_at NULL (klaim lama sebelum kolom itu
    # selalu diisi, atau baris rusak) tidak pernah memenuhi
    # `locked_at < cutoff` dan akan running selamanya. Nilai efektif
    # kunci adalah locked_at, jatuh ke started_at bila kosong; keduanya
    # kosong berarti tidak ada bukti klaim hidup sama sekali.
    # Cap kunci masa depan dinilai dua sisi (putaran 212 C2, pola
    # jendela zombie 203 C3): locked_at jauh di masa depan (jam
    # mundur sesudah heartbeat terakhir menulis, suntingan manual)
    # memenuhi `>= cutoff` pada setiap sapuan sampai masa depan itu
    # ditambah ambang lewat, sehingga job yang worker-nya benar-
    # benar mati tertinggal running tanpa batas — dan cabang
    # running _write_busy_condition ikut memblokir klaim tulis
    # perangkat itu selama itu. Masa depan dalam satu jendela
    # basi tetap menunggu (heartbeat job hidup menulis ulang cap
    # yang masuk akal dalam 60 detik sesudah langkah jam kecil);
    # masa depan melewati satu jendela bukan bukti klaim hidup.
    _effective_lock = func.coalesce(Job.locked_at, Job.started_at)
    stale = or_(_effective_lock < cutoff,
                _effective_lock > now + older_than,
                Job.locked_at.is_(None) & Job.started_at.is_(None))
    # Klaim yatim pra-handler (putaran 179 C3): baris basi
    # berpenanda handler_started_at NULL berarti handler klaim
    # ini tidak pernah dipanggil — commit klaim mendarat tetapi
    # task eksekusi tidak pernah dibuat (pembatalan batas klaim
    # worker), atau worker berhenti sebelum handler jalan.
    # Perintah perangkat tidak mungkin terkirim, jadi attempts
    # klaim itu dikembalikan dan job dijadwalkan ulang untuk
    # semua kelas, termasuk sekali-percobaan. Tanpa cabang ini
    # job reboot ditutup failed WorkerDied padahal worker hidup
    # dan reboot tidak pernah terkirim. Cabang ini berjalan
    # pertama; cabang habis/requeue di bawah mensyaratkan
    # penanda terisi supaya baris yang sama tidak dinilai dua
    # kali dalam satu sapuan.
    orphaned = (
        update(Job)
        .where(Job.status == "running", stale,
               Job.handler_started_at.is_(None))
        .values(status="pending", locked_at=None, locked_by=None,
                started_at=None, run_after=now,
                # Jangkar penundaan ikut dikosongkan (233 C5):
                # klaim ini tidak pernah dieksekusi, jadi umurnya
                # bukan penundaan percobaan berikutnya.
                first_claimed_at=None,
                attempts=func.greatest(Job.attempts - 1, 0),
                error_code=None,
                error_message="Job claim was never executed "
                              "(worker stopped before the handler ran); "
                              "rescheduled without penalty")
    )
    # Kelas sekali-percobaan selalu habis di sini, apa pun
    # max_attempts barisnya: worker yang mati di tengah reboot/
    # reset bisa sudah mengirim perintahnya, dan requeue akan
    # menjalankannya dua kali. Enqueue memang memaksa
    # max_attempts=1 untuk kelas ini, tetapi invarian kelas tidak
    # boleh bergantung pada data baris saja (putaran 122, pasangan
    # penegakan _requeue_on_shutdown di worker).
    exhausted = (
        update(Job)
        .where(Job.status == "running", stale,
               Job.handler_started_at.is_not(None),
               or_(Job.attempts >= Job.max_attempts,
                   Job.job_type.in_(SINGLE_ATTEMPT_JOB_TYPES)))
        .values(status="failed", finished_at=now, locked_at=None, locked_by=None,
                # Durasi dari started_at klaim terakhir, sama seperti
                # mark_failed jalur biasa: tanpa ini baris terminal
                # worker-mati tampil tanpa durasi padahal waktu
                # mulainya tercatat. Jepitan 0..int32 di
                # _duration_ms_sql menjaga skew jam dan klaim tua.
                duration_ms=_duration_ms_sql(now),
                # Akhir jendela zombie dari mulai handler klaim
                # ini (putaran 323 C1): handler zombie bisa
                # hidup sampai batas kerasnya sesudah pencatatan
                # ini, bukan hanya 300 detik.
                zombie_until=func.coalesce(
                    Job.handler_started_at, Job.started_at)
                + WORKER_DIED_ZOMBIE_WINDOW,
                error_code="WorkerDied",
                error_message="Worker died while the job was running and attempts are exhausted")
        # RETURNING: penanda ONU di bawah diturunkan dari baris yang
        # BENAR-BENAR bertransisi pada UPDATE ini, bukan dari SELECT
        # pendahuluan. Bentuk lama mengumpulkan ONU dari SELECT lalu
        # meng-UPDATE massal: heartbeat yang mendarat di antara
        # keduanya membuat job tidak lagi stale (UPDATE melewatkannya)
        # tetapi baris ONU-nya tetap ditandai failed/belum
        # terverifikasi seolah jobnya mati (putaran 101).
        .returning(Job.id, Job.onu_id, Job.job_type, Job.olt_id,
                   Job.created_by)
    )
    requeued = (
        update(Job)
        .where(Job.status == "running", stale,
               Job.handler_started_at.is_not(None),
               Job.attempts < Job.max_attempts,
               Job.job_type.notin_(SINGLE_ATTEMPT_JOB_TYPES))
        .values(status="pending", locked_at=None, locked_by=None, started_at=None,
                handler_started_at=None,
                # Percobaan ini berakhir karena worker mati;
                # jangkar penundaan percobaan berikutnya mulai
                # dari klaimnya sendiri (233 C5, pola mark_failed).
                first_claimed_at=None,
                # Retry job tulis membawa lantai jendela zombie
                # yang sama dengan retry timeout (putaran 281
                # C1): handler klaim ini sudah berjalan dan
                # thread transport-nya belum terbukti berakhir
                # (DB tak terjangkau selagi proses hidup
                # meninggalkan urutan CLI yang terus berjalan),
                # jadi retry-nya sendiri tidak boleh membuka
                # sesi config kedua seketika. Job tulis LAIN
                # ditahan predikat jendela atas error_code
                # WorkerDied baris ini. Job non-tulis segera
                # seperti sebelumnya: thread bacanya tidak
                # mengirim perintah config.
                # Retry job tulis menunggu akhir jendela
                # zombie WorkerDied (putaran 323 C1): handler
                # klaim ini hidup sampai batas kerasnya dari
                # handler_started_at, jadi lantai 300 detik
                # dari pencatatan membuka sesi config kedua di
                # tengah urutan zombie. greatest menjaga
                # lantai lama bila handler baru saja mulai.
                zombie_until=func.coalesce(
                    Job.handler_started_at, Job.started_at)
                + WORKER_DIED_ZOMBIE_WINDOW,
                run_after=case(
                    (Job.job_type.in_(WRITE_JOB_TYPES),
                     func.greatest(
                         now + TIMEOUT_THREAD_WINDOW,
                         func.coalesce(
                             Job.handler_started_at, Job.started_at)
                         + WORKER_DIED_ZOMBIE_WINDOW)),
                    else_=now),
                error_code="WorkerDied",
                # Handler klaim ini terbukti sudah berjalan
                # (syarat handler_started_at terisi cabang ini):
                # bukti sentuh perangkat untuk pembatalan
                # retry-nya (299 C2).
                device_may_be_touched=True,
                error_message="Worker died while the job was running; rescheduled")
    )
    orphaned_count = (await db.execute(orphaned)).rowcount or 0
    _exhausted_result = await db.execute(exhausted)
    _exhausted_all = getattr(_exhausted_result, "all", None)
    transitioned = list(_exhausted_all()) if _exhausted_all is not None else []
    # Baris RETURNING adalah hitungan transisi yang otoritatif;
    # rowcount hanya cadangan untuk sesi palsu tanpa RETURNING.
    dead = len(transitioned) if transitioned else (
        getattr(_exhausted_result, "rowcount", 0) or 0)
    result = (await db.execute(requeued)).rowcount or 0
    # Penanda ONU baris yang ditutup failed: satu definisi
    # bersama sapuan klaim (_mark_exhausted_onu_effects).
    await _mark_exhausted_onu_effects(db, transitioned)
    await db.commit()
    return result + dead + orphaned_count

async def cancel_pending_for_olt(db: AsyncSession, olt_id: int,
                                 *, only_if_inactive: bool = False) -> int:
    """Batalkan SEMUA job pending untuk satu OLT (dipakai delete/nonaktifkan OLT).

    Job running sengaja TIDAK disentuh di sini: membatalkan di tengah perintah CLI
    tidak mungkin tanpa cancellation token, dan worker menolak job running milik
    OLT deleted/nonaktif lewat recheck di run_job. Caller yang commit.

    Satu UPDATE dengan RETURNING (putaran 110): bentuk lama memilih
    auth_onu_ids dalam SELECT terpisah sebelum UPDATE, sehingga
    enqueue authorize yang menyisip di antaranya ikut batal tetapi
    baris configuring-nya tidak ditutup failed. Penutupan kini
    diturunkan dari baris yang benar-benar dibatalkan UPDATE ini.
    only_if_inactive (jalur sapuan klaim) menambah syarat EXISTS
    OLT masih nonaktif/terhapus pada UPDATE yang sama: OLT yang
    diaktifkan lagi sesudah sapuan memilihnya tidak ikut dibatalkan
    job barunya. Jalur API memegang kunci OLT dan reconnect
    membatalkan job OLT aktif, jadi syarat itu tidak dipasang di
    sana.
    """
    stmt = (
        update(Job)
        # Pembersihan device ACS yatim tidak ikut batal
        # (putaran 227 C1): sasarannya device di GenieACS,
        # bukan perangkat OLT ini, jadi hapus/nonaktifkan/
        # reconnect OLT tidak membatalkan pembersihannya.
        .where(Job.olt_id == olt_id, Job.status == "pending",
               ~_acs_cleanup_condition())
        .values(status="cancelled", finished_at=datetime.now(UTC),
                locked_at=None, locked_by=None,
                # Penanda klaim dibersihkan (putaran 224 C2,
                # pola cancel_pending_for_inactive_olts): baris
                # cancelled dari job pending bukan bukti sesi
                # CLI pernah berjalan di jendela penilai.
                started_at=None, handler_started_at=None,
                # Baris terminal tidak membawa kode galat percobaan
                # sebelumnya (pola cancel_running_for_olt): job
                # pending hasil retry membawa error_code percobaan
                # gagalnya, dan membiarkannya membuat job batal
                # tampil seolah gagal dengan kode itu. Pengecualian
                # JobTimeoutError: kode itu bukti zombie thread
                # timeout, bukan sekadar tampilan (putaran 230 C1).
                error_code=cancel_preserved_error_code(),
                error_message="Cancelled: OLT deleted/disabled")
        .returning(Job.id, Job.onu_id, Job.job_type, Job.attempts,
                   Job.created_by, Job.olt_id,
                   Job.device_may_be_touched)
    )
    if only_if_inactive:
        stmt = stmt.where(exists(
            select(Olt.id).where(
                Olt.id == olt_id,
                or_(Olt.deleted_at.is_not(None),
                    Olt.is_active.is_(False)))))
    result = await db.execute(stmt)
    rows = result.all() if hasattr(result, "all") else []
    # Job authorize pending yang ikut batal menutup baris
    # configuring-nya menjadi failed (K1), bukan meninggalkannya
    # terkunci sesudah OLT dinonaktifkan/dihapus.
    auth_onu_ids = [row.onu_id for row in rows
                    if row.job_type == "authorize_onu"
                    and row.onu_id is not None]
    if auth_onu_ids:
        await db.execute(
            update(Onu).where(Onu.id.in_(auth_onu_ids),
                              Onu.config_state == "configuring",
                              Onu.deleted_at.is_(None))
            .values(config_state="failed"))
    # Job tulis yang percobaan sebelumnya bisa sudah menyentuh
    # perangkat lalu ikut batal membawa penanda divergensi yang
    # sama dengan pembatalan operator (putaran 295); buktinya
    # kolom device_may_be_touched, bukan attempts (299 C2).
    attempted = [row for row in rows
                 if prior_attempt_may_have_touched_device(row)]
    if attempted:
        await _mark_exhausted_onu_effects(
            db, attempted,
            write_action="onu.write.cancelled_after_attempt",
            write_reason=(
                "a write job was cancelled after an earlier "
                "attempt may have partially applied; the device "
                "state may not match the DB"))
    # Baris RETURNING adalah hitungan otoritatif; hasil chunked
    # asyncpg tidak punya rowcount (putaran 141: hapus/nonaktifkan
    # OLT tanpa job pending meledak AttributeError). rowcount hanya
    # cadangan untuk sesi palsu tanpa RETURNING, pola baris 163.
    return len(rows) if rows else (getattr(result, "rowcount", 0) or 0)

async def count_running_for_olt(db: AsyncSession, olt_id: int) -> int:
    """Jumlah job yang sedang running untuk satu OLT.

    Dipakai delete_olt menolak penghapusan selagi job berjalan: job
    running tidak bisa dibatalkan di tengah perintah CLI, dan membiarkan
    hapus berjalan bersamaan membuat job yang selesai sesudahnya menulis
    hasil (mis. authorize menandai ONU sukses) ke OLT yang sudah terhapus.
    """
    stmt = select(func.count()).select_from(Job).where(
        Job.olt_id == olt_id, Job.status == "running")
    return int(await db.scalar(stmt) or 0)


# Job CLI yang menulis ke perangkat: diserialkan satu sesi config
# oleh worker dan tidak boleh dibatalkan di tengah perintah CLI.
# Sumber kebenaran tunggal serialisasi tulis worker.
WRITE_JOB_TYPES = frozenset({
    "authorize_onu", "delete_onu", "reboot_onu", "set_state",
    "apply_speed_profile", "resync_onu", "set_onu_vlan", "replace_onu", "move_onu",
    "restore_factory", "create_vlan", "delete_vlan", "push_speed_profile",
    "set_vlan_ports", "set_port_config", "pon_port_admin",
    "save_olt_config", "tr069_push", "onu_mgmt_ip", "onu_mode",
})

# Job yang mengubah keadaan perangkat lewat jalur mana pun (CLI
# maupun ACS/NBI): gerbang hapus/nonaktifkan OLT. Pembatalan di DB
# tidak menghentikan handler yang sedang berjalan, jadi job ACS
# pengubah perangkat (reboot, reset pabrik, set-params, hapus
# device) tetap mengunci hapus seperti job tulis CLI; hanya
# tr069_refresh (baca ulang subtree, tanpa ubah konfigurasi) yang
# aman dibatalkan bersama job baca lain (putaran 59).
DEVICE_WRITE_JOB_TYPES = WRITE_JOB_TYPES | frozenset({
    "tr069_reboot", "tr069_factory_reset", "tr069_set_params",
    "tr069_delete_device",
})

# Job per-ONU yang target VLAN/profilnya dibaca handler dari
# baris Onu, bukan payload (putaran 305 C1): gerbang FIFO
# lintas level membandingkan target baris itu melawan
# payload job level-OLT. Job per-ONU lain membawa targetnya
# di payload (set_onu_vlan, apply_speed_profile) atau tidak
# menyasar VLAN/profil sama sekali (reboot, set_state).
ONU_ROW_TARGET_JOB_TYPES = frozenset({
    "authorize_onu", "resync_onu", "replace_onu", "move_onu",
})


async def running_jobs_for_olt(db: AsyncSession, olt_id: int) -> list:
    """Job running satu OLT (id + tipe), urut id.

    Hanya dua kolom itu yang dinilai pemanggil (gerbang hapus/
    nonaktifkan OLT: tipe pengubah perangkat + id untuk dibatalkan);
    entitas penuh ikut menarik payload/result JSONB tiap job
    running, payload bisa membawa kata sandi write-only, hanya
    untuk dibuang (putaran 597). Baris hasil mendukung akses
    atribut id/job_type seperti entitasnya.
    """
    result = await db.execute(
        select(Job.id, Job.job_type)
        .where(Job.olt_id == olt_id, Job.status == "running")
        .order_by(Job.id))
    return list(result.all())


async def cancel_running_for_olt(db: AsyncSession, olt_id: int,
                                 job_ids: list[int],
                                 reason: str = "Cancelled: OLT deleted") -> int:
    """Batalkan job running terpilih milik satu OLT (hapus/nonaktifkan OLT).

    Aman untuk job baca: penanda sukses/gagal worker bersyarat token
    klaim, jadi sesudah status dibatalkan dan kunci dilepas, worker
    yang menyelesaikan handlernya tidak bisa menimpa status ini,
    transaksi handler yang belum commit di-rollback, dan fase tulis
    handler berhenti di kunci fase OLT (lock_olt_for_write_phase)
    begitu penghapusan ter-commit. Job pengubah device tidak
    pernah masuk daftar ini (gerbang hapus menolaknya lebih dulu).
    Caller yang commit.
    """
    if not job_ids:
        return 0
    now = datetime.now(UTC)
    result = await db.execute(
        update(Job)
        .where(Job.olt_id == olt_id, Job.status == "running",
               Job.id.in_(job_ids))
        .values(status="cancelled", finished_at=now,
                locked_at=None, locked_by=None,
                # Baris terminal tidak membawa kode galat percobaan
                # sebelumnya dan durasinya terbaca seperti penanda
                # terminal lain (pola release_stale_locks);
                # JobTimeoutError dipertahankan sebagai bukti
                # zombie (putaran 230 C1).
                error_code=cancel_preserved_error_code(),
                duration_ms=_duration_ms_sql(now),
                error_message=reason[:1000]))
    return result.rowcount or 0


def _device_olt_condition(olt_id: int, host=None, cli_port=None, snmp_port=None):
    """Predikat "job milik device fisik yang sama".

    Identitas device mengikuti core.db.device_key: host plus port
    CLI/SNMP. Dua baris OLT bisa menunjuk device fisik yang sama
    (host dan port sama), tetapi device berbeda juga bisa berbagi
    satu IP publik lewat NAT dengan port berbeda (kasus WNG dan TGR
    2026-12-05), jadi host saja tidak cukup. Probe penundaan dan
    penolakan sesi yang hanya melihat olt_id sendiri melewatkan job
    saudara seperangkat di worker lain, sehingga sinkron berkala
    tidak ditunda di belakang job tulis saudara dan penolakan sesi
    karena sesi saudara dihitung kegagalan sungguhan. Host sah ->
    baris OLT sehost dan seport (port kosong hanya cocok dengan
    port kosong); host kosong/tidak sah -> baris ini saja
    (perilaku lama).
    """
    sibling = sibling_olt_ids_select(olt_id, host, cli_port, snmp_port)
    if sibling is not None:
        return Job.olt_id.in_(sibling)
    return Job.olt_id == olt_id


def sibling_olt_ids_select(olt_id: int, host=None, cli_port=None,
                           snmp_port=None):
    """Subquery id baris OLT seperangkat fisik dengan baris ini.

    Definisi saudara yang sama dengan _device_olt_condition (host
    sah + port CLI/SNMP sama, port kosong hanya cocok dengan port
    kosong), untuk probe yang menyaring kolom olt_id tabel lain
    (mis. activity_logs) dan tidak bisa memakai predikat Job.
    Host kosong/tidak sah menjawab None: pemanggil memakai baris
    ini saja (perilaku lama).
    """
    if host:
        import ipaddress

        try:
            addr = ipaddress.ip_address(str(host))
        except ValueError:
            addr = None
        if addr is not None:
            cli = Olt.cli_port.is_(None) if cli_port is None else Olt.cli_port == cli_port
            snmp = Olt.snmp_port.is_(None) if snmp_port is None else Olt.snmp_port == snmp_port
            return select(Olt.id).where(Olt.host == addr, cli, snmp)
    return None


# Nama publik untuk probe di luar modul ini (tenggat penundaan
# worker): predikat perangkat yang sama, satu definisi.
device_olt_condition = _device_olt_condition


async def exists_other_running_job(db: AsyncSession, olt_id: int, exclude_job_id: int,
                                   exclude_types: tuple[str, ...] = (),
                                   host=None, cli_port=None, snmp_port=None) -> bool:
    """Ada job LAIN yang sedang running untuk device ini (di proses mana pun)?

    Dipakai worker menilai penolakan sesi: hitungan sesi CLI di memori
    satu proses tidak melihat worker lain. Tipe yang dikecualikan
    (job SNMP saja) tidak memegang sesi CLI, jadi tidak dihitung.
    `host` dan port memperluas cakupan ke baris OLT saudara
    seperangkat (host dan port sama, _device_olt_condition).

    Hanya klaim yang handlernya sudah mulai (handler_started_at
    terisi, penanda 179 C3) yang bisa memegang sesi CLI: klaim
    pra-handler (masih recheck, menunggu kunci, atau yatim karena
    task eksekusinya tidak pernah dibuat) belum membuka sesi apa
    pun, jadi ia tidak bisa menjadi penyebab penolakan sesi yang
    sedang dinilai. Menghitungnya membuat penolakan yang
    sebenarnya kegagalan sungguhan (CLI device mati,
    kredensial berotasi) ditunda tanpa penalti dan penanda
    unreachable jalur _fail tertahan sampai stale-release
    mengambil klaim yatim itu — cermin persis syarat yang sama
    pada exists_cli_job_finished_since (putaran 182 C2), yang
    probe running ini sebelumnya tertinggal (putaran 185 C2)."""
    stmt = select(Job.id).where(
        _device_olt_condition(olt_id, host, cli_port, snmp_port),
        Job.status == "running",
        Job.handler_started_at.is_not(None),
        Job.id != exclude_job_id,
    ).limit(1)
    if exclude_types:
        stmt = stmt.where(Job.job_type.notin_(exclude_types))
    return await db.scalar(stmt) is not None


# Kode galat kegagalan pra-perangkat: job gagal sebelum perintah
# perangkat apa pun terkirim (validasi payload/prasyarat, target
# tidak ditemukan, gerbang peran, konflik keadaan DB, sintaks
# belum terbukti, penundaan kedaluwarsa), jadi job itu tidak
# pernah memegang sesi CLI. Nama kelasnya cermin
# _PRE_DEVICE_ERRORS di worker/main.py (keselarasan dijaga tes
# putaran 167) ditambah AttemptsExhausted dari sapuan klaim
# _fail_exhausted_pending, yang menutup job pending tanpa
# menjalankannya.
PRE_DEVICE_ERROR_CODES = (
    "ValidationAppError", "CommandValidationError", "NotFoundError",
    "ForbiddenError", "ConflictError", "NotSupportedError",
    "NotImplementedPhase2", "DeferExpiredError", "AttemptsExhausted",
)

# Tipe job yang membuka lebih dari satu sesi CLI berurutan atau
# sejajar dalam satu eksekusi: SessionRefusedError pada sesi
# keduanya (atau salah satu sesi sejajar) tidak membuktikan
# sesi pertama tidak pernah terbuka, jadi kegagalan
# SessionRefusedError tipe ini tetap bukti sesi sah di
# exists_cli_job_finished_since. Tipe satu-sesi lain:
# SessionRefusedError hanya dibangkitkan transport pada fase
# connect (core/exceptions), jadi job itu tidak pernah
# memegang sesi dan tidak membuktikan sesi lain aktif
# (putaran 179 C6).
#
# Daftar ini sebelumnya hanya memuat replace/move/metrics
# (putaran 233 C1): handler tulis ONU membuka sesi verifikasi
# serial posisi (_require_position_serial) lalu sesi tulis
# drivernya, authorize/resync membuka sesi list_onu_ids lalu
# sesi authorize, tr069_push dan aksi mgmt-ip/mode pola yang
# sama, dan laporan detail/status membuka sesi segar sesudah
# sesi blok sebelumnya teracuni (_read_blocks_isolated).
# Job-job itu yang gagal SessionRefusedError pada sesi
# keduanya memang memegang sesi selama jendela penilai,
# tetapi tidak terhitung bukti sehingga penolakan sesi job
# berikutnya dinilai kegagalan sungguhan (attempts terhitung,
# OLT bisa ditandai unreachable) padahal sesi job inilah
# penyebabnya. restore_factory SENGAJA tidak masuk: driver
# menjawab 501 sebelum membuka sesi tulis, jadi
# SessionRefusedError-nya hanya bisa lahir dari sesi
# verifikasi pertama dan tidak membuktikan sesi apa pun.
MULTI_SESSION_JOB_TYPES = (
    "replace_onu", "move_onu", "sync_olt_metrics",
    "authorize_onu", "resync_onu", "delete_onu", "reboot_onu",
    "set_state", "apply_speed_profile", "set_onu_vlan",
    "tr069_push", "onu_mgmt_ip", "onu_mode",
    "refresh_onu_detail", "read_onu_status",
    # push_speed_profile membuka sesi create, lalu sesi
    # verifikasi daftar (269 D5), lalu sesi save_config
    # (266 D5): penolakan pada sesi sesudah yang pertama
    # tetap membuktikan sesi pertamanya berjalan (287 C2).
    "push_speed_profile",
    # sync_unconfigured membuka sesi list_unconfigured, lalu
    # list_pon_ports yang jatuh ke sesi CLI kedua bila walk
    # SNMP ifDescr/ifName kosong (keadaan nyata C300 SBI):
    # penolakan pada sesi fallback itu membuktikan sesi
    # pertamanya berjalan (289 C4).
    "sync_unconfigured",
)


async def exists_cli_job_finished_since(db: AsyncSession, olt_id: int,
                                        exclude_job_id: int, since,
                                        exclude_types: tuple[str, ...] = (),
                                        host=None, cli_port=None,
                                        snmp_port=None,
                                        now=None) -> bool:
    """Ada job CLI lain yang SELESAI sejak `since` untuk device ini?

    Sesi yang baru saja berakhir tetap bisa menjadi penyebab
    penolakan sesi job penilai: job A memegang sesi terakhir
    device, job B ditolak, lalu A selesai (sukses atau gagal)
    sepersekian detik sebelum B menilai penolakannya. Probe sesi
    aktif saja menjawab tidak ada sesi lain dan B dihitung
    kegagalan sungguhan padahal sesi A yang baru berakhir adalah
    penyebabnya (putaran 122). Job yang selesai di dalam jendela
    eksekusi penilai (finished_at >= started_at klaim penilai)
    membuktikan sesi CLI device itu aktif selama jendela itu
    HANYA bila job itu benar-benar membuka sesi (putaran 167):
    job cancelled yang belum pernah diklaim (sapuan
    cancel_pending saat OLT dinonaktifkan/dihapus), job failed
    pra-device (PRE_DEVICE_ERROR_CODES), dan sukses tanpa
    sesi CLI (test_connection cli_ok=false, delete_onu tanpa
    perintah device — penjaga yang sama dengan
    _last_progress_at worker) tidak membuktikan sesi apa pun.
    Sukses sync_olt_metrics mode ringan yang connect CLI fase
    health-nya ditolak juga tidak membuka sesi (putaran 170):
    hasil jobnya membawa penanda cli_session, dan hanya nilai
    false eksplisit yang mengecualikannya (baris warisan tanpa
    penanda tetap dihitung seperti sebelumnya).
    Bukti semu dari job semacam itu membuat penolakan sesi yang
    sebenarnya kegagalan sungguhan (kredensial berotasi, CLI
    device mati) ditunda tanpa penalti seolah sesi lain
    aktif, dan penanda unreachable jalur _fail tidak pernah
    tercapai sampai tenggat penundaan habis. Cancelled yang
    handlernya sempat berjalan (handler_started_at terisi:
    cancel_running_for_olt) tetap bukti sah karena sesinya
    memang berjalan di jendela itu; cancelled pra-eksekusi
    (cancel_claimed) mengosongkan started_at-nya sehingga
    tidak ikut menjadi bukti semu (putaran 176 C1), dan klaim
    pra-handler yang dibatalkan cancel_running_for_olt kini
    tersaring penanda yang sama (putaran 182 C2). `since`
    None (klaim tanpa cap) menjawab False."""
    if since is None:
        return False
    # Batas atas finished_at (putaran 203 C2): tanpa batas ini
    # baris terminal ber-finished_at masa depan memenuhi
    # `finished_at >= since` pada setiap penilaian sampai masa
    # depan itu lewat, membuktikan "sesi lain aktif" tanpa
    # batas dan menunda penolakan sesi sungguhan tanpa penalti.
    # Job yang selesai di jendela penilai selalu selesai tidak
    # sesudah penilaian ini berjalan, jadi cap sesudah sekarang
    # bukan bukti sesi apa pun (pola putaran 200 C1).
    if now is None:
        now = datetime.now(UTC)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    stmt = select(Job.id).where(
        _device_olt_condition(olt_id, host, cli_port, snmp_port),
        or_(
            and_(Job.status == "success",
                 or_(Job.job_type != "test_connection",
                     Job.result["cli_ok"].astext == "true"),
                 or_(Job.job_type != "delete_onu",
                     and_(Job.result["raw_command"].astext.is_not(None),
                          Job.result["raw_command"].astext != "")),
                 or_(Job.job_type != "sync_olt_metrics",
                     Job.result["cli_session"].astext.is_(None),
                     Job.result["cli_session"].astext != "false"),
                 # Sukses delegasi onu_mode/onu_mgmt_ip ke TR-069
                 # (299 C5) tidak membuka sesi CLI; penanda
                 # delegated mengecualikannya dari bukti sesi
                 # lain aktif (cermin _last_progress_at worker).
                 or_(and_(Job.job_type != "onu_mode",
                          Job.job_type != "onu_mgmt_ip"),
                     Job.result["delegated"].astext.is_distinct_from("true"))),
            and_(Job.status == "failed",
                 # Handler wajib benar-benar mulai (putaran 182 C2):
                 # kegagalan pra-handler (build_driver gagal
                 # dekripsi/vendor, galat tak terduga sebelum
                 # mark_handler_started) tidak pernah membuka sesi,
                 # tetapi error_code tak terduganya lolos daftar
                 # PRE_DEVICE dan sebelumnya terhitung bukti sesi.
                 # Penanda persisten 179 C3 membedakannya persis;
                 # baris warisan tanpa penanda selesai jauh di luar
                 # jendela penilaian (finished_at >= klaim penilai),
                 # jadi syarat ini tidak mengubah bukti sah.
                 Job.handler_started_at.is_not(None),
                 or_(Job.error_code.is_(None),
                     Job.error_code.notin_(PRE_DEVICE_ERROR_CODES)),
                 # SessionRefusedError fase connect pada job
                 # satu-sesi berarti sesi tidak pernah terbuka:
                 # CLI perangkat yang mati total tidak boleh
                 # membuktikan "sesi lain aktif" bagi penilai
                 # berikutnya (putaran 179 C6). Tipe multi-sesi
                 # dikecualikan: sesi pertamanya bisa sudah
                 # berjalan sebelum sesi berikutnya ditolak.
                 or_(Job.error_code != "SessionRefusedError",
                     Job.error_code.is_(None),
                     Job.job_type.in_(MULTI_SESSION_JOB_TYPES))),
            and_(Job.status == "cancelled",
                 # Cancelled yang handlernya sempat berjalan adalah
                 # bukti sah; started_at saja tidak cukup karena
                 # cancel_running_for_olt juga membatalkan klaim
                 # pra-handler yang sesinya belum pernah dibuka
                 # (182 C2). cancel_claimed pra-eksekusi sudah
                 # mengosongkan started_at (176 C1) dan penandanya
                 # memang kosong, jadi kedua gerbang sepakat.
                 Job.handler_started_at.is_not(None)),
        ),
        Job.finished_at.is_not(None),
        Job.finished_at >= since,
        Job.finished_at <= now,
        Job.id != exclude_job_id,
    ).limit(1)
    if exclude_types:
        stmt = stmt.where(Job.job_type.notin_(exclude_types))
    return await db.scalar(stmt) is not None


async def zombie_cli_session_active(db: AsyncSession, olt_id: int,
                                    exclude_job_id: int,
                                    exclude_types=(),
                                    host=None, cli_port=None,
                                    snmp_port=None, now=None) -> bool:
    """Thread transport zombie job CLI device ini masih mungkin hidup?

    Bukti untuk penilaian penolakan sesi (putaran 323 C3):
    job CLI yang gagal JobTimeoutError/WorkerDied sebelum
    klaim penilai mulai tidak tertangkap probe finished-since
    (finished_at-nya mendahului klaim) dan slot sesi proses
    sudah dilepas, padahal thread zombie-nya masih memegang
    slot sesi terakhir perangkat sampai jendela zombie-nya
    berakhir. Penolakan sesi dalam jendela itu disebabkan
    sesi zombie, bukan kegagalan sungguhan. Jendela sama
    dengan predikat klaim: zombie_until (WorkerDied) atau
    jangkar 300 detik dua sisi.
    """
    if now is None:
        now = datetime.now(UTC)
    anchor = func.coalesce(
        case((Job.status == "failed", Job.finished_at), else_=None),
        Job.updated_at)
    stmt = select(Job.id).where(
        Job.id != exclude_job_id,
        _device_olt_condition(olt_id, host, cli_port, snmp_port),
        Job.error_code.in_(ZOMBIE_EVIDENCE_ERROR_CODES),
        or_(
            _zombie_until_active(Job.zombie_until, now),
            and_(
                Job.status.in_(("pending", "failed")),
                anchor > now - TIMEOUT_THREAD_WINDOW,
                anchor < now + TIMEOUT_THREAD_WINDOW,
            ),
            and_(
                Job.status == "cancelled",
                Job.finished_at > now - TIMEOUT_THREAD_WINDOW,
                Job.finished_at < now + TIMEOUT_THREAD_WINDOW,
            ),
        ),
    ).limit(1)
    if exclude_types:
        stmt = stmt.where(Job.job_type.notin_(exclude_types))
    return await db.scalar(stmt) is not None


async def timeout_zombie_write_active(db: AsyncSession, *,
                                      olt_id: int | None = None,
                                      host=None, cli_port=None,
                                      snmp_port=None,
                                      now=None) -> bool:
    """Thread transport zombie job tulis masih mungkin hidup?

    Cermin jendela klaim _write_busy_condition (putaran 179 C1)
    untuk jalur tulis yang tidak melewati klaim job: aksi langsung
    API dan probe community yang bisa menulis memegang kunci
    advisory CLI yang sama, tetapi kunci itu sudah lepas saat job
    batas-keras dicatat gagal, selagi thread netmiko-nya masih
    bisa mengirim perintah sampai TIMEOUT_THREAD_WINDOW. Tanpa
    probe ini jalur langsung membuka sesi config kedua di tengah
    thread zombie — tumpang tindih yang serialisasi tulis ada
    untuk mencegah (putaran 182 C3). Device dinilai dengan
    predikat seperangkat yang sama (_device_olt_condition);
    pemanggil tanpa baris OLT (probe form OLT baru) dinilai dari
    host+port terhadap baris OLT yang ada."""
    if now is None:
        now = datetime.now(UTC)
    stmt = select(Job.id).where(
        Job.job_type.in_(WRITE_JOB_TYPES),
        Job.error_code.in_(ZOMBIE_EVIDENCE_ERROR_CODES),
        or_(
            and_(
                Job.status.in_(("pending", "failed")),
                # Jangkar sama dengan jendela klaim (putaran
                # 260): failed dari finished_at supaya scrub
                # housekeeping yang menaikkan updated_at tidak
                # menghidupkan lagi jendela zombie baris ini.
                func.coalesce(
                    case((Job.status == "failed", Job.finished_at),
                         else_=None),
                    Job.updated_at)
                > now - TIMEOUT_THREAD_WINDOW,
                # Batas atas yang sama dengan jendela klaim
                # (putaran 203 C3): cap masa depan jauh tidak
                # memblokir jalur tulis langsung tanpa batas.
                func.coalesce(
                    case((Job.status == "failed", Job.finished_at),
                         else_=None),
                    Job.updated_at)
                < now + TIMEOUT_THREAD_WINDOW,
            ),
            # Retry timeout yang dibatalkan ikut menahan jalur
            # tulis langsung (putaran 230 C1, cermin jendela
            # klaim): dinilai dari finished_at waktu batal.
            and_(
                Job.status == "cancelled",
                Job.finished_at > now - TIMEOUT_THREAD_WINDOW,
                Job.finished_at < now + TIMEOUT_THREAD_WINDOW,
            ),
            # Jendela zombie WorkerDied dari zombie_until
            # (putaran 323 C1), cermin jendela klaim.
            _zombie_until_active(Job.zombie_until, now),
        ),
    ).limit(1)
    job_evidence = True
    if olt_id is not None:
        stmt = stmt.where(
            _device_olt_condition(olt_id, host, cli_port, snmp_port))
    elif host:
        sibling = sibling_olt_ids_select(0, host, cli_port, snmp_port)
        if sibling is None:
            # Tanpa baris OLT sehost tidak ada baris job yang bisa
            # jadi bukti, tetapi cap zombie probe form OLT baru
            # tetap bisa ada: lanjut ke probe cap di bawah.
            job_evidence = False
        else:
            stmt = stmt.where(Job.olt_id.in_(sibling))
    else:
        return False
    if job_evidence and await db.scalar(stmt) is not None:
        return True
    # Cermin cap zombie tulis sinkron (putaran 239 C1): thread
    # zombie fase tulis langsung tidak meninggalkan baris job,
    # cap settings-nya yang menahan jalur tulis langsung
    # berikutnya. Kunci perangkat rumus device_key yang sama
    # dengan penulis cap; probe yang gagal bukan bukti zombie
    # (pola _other_cli_activity), jadi galatnya menjawab tidak
    # aktif alih-alih memblokir tulis tanpa akhir.
    from app.core.db import cli_write_zombie_active, device_key

    try:
        return await cli_write_zombie_active(
            db, device_key(host, olt_id, cli_port, snmp_port),
            now_epoch=now.timestamp())
    except Exception:
        return False


async def active_id_for_olt(db: AsyncSession, olt_id: int, job_type: str) -> int | None:
    """Id job aktif (pending/running) tipe sama untuk OLT ini, atau None.

    Dipakai pemicu manual job sinkron berkala (Scan ulang, Sync pelanggan,
    Perbarui metrik): job terjadwal yang sedang antre sudah memenuhi maksud
    klik operator, jadi id-nya dikembalikan untuk ditonton UI, bukan
    ditolak sebagai konflik."""
    stmt = select(Job.id).where(
        Job.olt_id == olt_id,
        Job.job_type == job_type,
        Job.status.in_(("pending", "running")),
    ).order_by(Job.id.desc()).limit(1)
    return await db.scalar(stmt)



async def active_id_for_olt_payload(db: AsyncSession, olt_id: int, job_type: str,
                                    payload_key: str, payload_value: object) -> int | None:
    # Target angka dinilai numerik (putaran 458): baris aktif
    # ber-payload "0100"/100.0 adalah target yang sama dengan
    # enqueue 100, astext persis lama tidak melihatnya dan
    # job kedua ikut antre. Target teks (nama port) tetap
    # perbandingan teks kanonis.
    number = _discriminator_number(payload_value)
    target = (json_number_expr(Job.payload[payload_key]) == number
              if number is not None
              else Job.payload[payload_key].astext
              == payload_discriminator_text(payload_value))
    stmt = select(Job.id).where(
        Job.olt_id == olt_id,
        Job.job_type == job_type,
        Job.status.in_(("pending", "running")),
        target,
    ).order_by(Job.id.desc()).limit(1)
    return await db.scalar(stmt)


async def exists_active_for_olt_payload(db: AsyncSession, olt_id: int, job_type: str,
                                        payload_key: str, payload_value: object) -> bool:
    """Anti-tumpuk per target payload: ada job tipe sama untuk OLT ini yang
    masih pending/running DENGAN nilai payload yang sama?

    Dipakai create_vlan/delete_vlan: anti-tumpuk per OLT penuh akan menolak
    operasi VLAN berbeda yang sah (buat VLAN 100 lalu 200), sedangkan tanpa
    penjaga sama sekali klik hapus ganda mengantrekan dua delete_vlan untuk
    baris yang sama dan job kedua berakhir failed "VLAN not found" sesudah
    job pertama menghapus barisnya. Perbandingan lewat teks JSONB supaya
    nilai int payload cocok tanpa bergantung tipe JSON-nya."""
    return await active_id_for_olt_payload(
        db, olt_id, job_type, payload_key, payload_value) is not None

async def refresh_lock(db: AsyncSession, job_id: int,
                       started_at=_TOKEN_UNSET) -> None:
    """Heartbeat: perbarui locked_at job yang sedang berjalan, supaya stale-release
    tidak me-requeue job yang masih hidup. Dipakai worker selama eksekusi panjang
    (CLI berdurasi menit). Tanpa commit perantara dari pemanggil, heartbeat ini
    tidak terlihat proses lain — pemanggil harus commit setelah memanggilnya.

    Dengan token klaim (started_at), heartbeat zombie tidak memperpanjang
    kunci klaim baru: tanpa syarat itu, worker lama yang hidup lagi sesudah
    stale-release terus menyegarkan locked_at klaim penggantinya, sehingga
    klaim pengganti yang worker-nya benar-benar mati tidak pernah stale
    selama zombie masih berjalan."""
    cond = [Job.id == job_id, Job.status == "running"]
    if started_at is not _TOKEN_UNSET:
        cond.append(Job.started_at.is_(None) if started_at is None
                    else Job.started_at == started_at)
    # updated_at ditahan pada nilai lamanya (putaran 72 E): onupdate
    # ORM menaikkan updated_at pada UPDATE ini, dan stream SSE
    # mengunci perubahan pada (id, updated_at), jadi heartbeat 60
    # detik mengirim ulang baris penuh job running yang sama ke
    # semua klien tiap menit padahal statusnya tidak berubah.
    # locked_at bukan bagian JobOut, jadi tidak ada perubahan yang
    # perlu di-stream dari heartbeat.
    await db.execute(
        update(Job).where(*cond).values(
            locked_at=datetime.now(UTC), updated_at=Job.updated_at)
    )

async def claim_owned(db: AsyncSession, job_id: int,
                      started_at) -> bool:
    """True bila klaim (job_id, started_at) masih klaim aktif.

    Pagar commit tengah handler (putaran 269 C2): mark_success/
    mark_failed bersyarat token, tetapi commit _record di tengah
    handler sebelumnya tidak — eksekusi zombie yang kehilangan
    heartbeat >5 menit bisa commit config_state/job.result
    sesudah klaim pengganti selesai dan menimpa hasilnya.
    UPDATE bersyarat yang sama dengan refresh_lock membuktikan
    kepemilikan sekaligus menyegarkan locked_at; rowcount 0
    berarti klaim sudah berpindah/terminal. Token None (job
    tanpa cap klaim, pemanggil non-worker/tes lama) dinilai
    milik pemanggil: tidak ada klaim yang bisa berpindah.
    """
    if started_at is None:
        return True
    outcome = await db.execute(
        update(Job).where(
            Job.id == job_id, Job.status == "running",
            Job.started_at == started_at).values(
            locked_at=datetime.now(UTC), updated_at=Job.updated_at)
    )
    return bool(outcome.rowcount)


async def fenced_log_commit(db: AsyncSession, job_id: int,
                            started_at, relog) -> None:
    """Commit log kegagalan tengah handler ter-fencing token klaim.

    Handler mencatat log pertukaran lalu commit sebelum raise
    supaya log bertahan melewati rollback worker. Commit polos
    ikut mempersistensikan mutasi pending eksekusi itu: zombie
    yang klaimnya berpindah menimpa hasil klaim pengganti (269
    C5, perluasan pola _record C269-2). Klaim dimiliki: commit
    biasa. Klaim berpindah: mutasi pending dibuang, `relog`
    (callable async tanpa argumen) mencatat ulang log yang sama
    saja, lalu commit — jejak pertukaran perangkat yang memang
    terjadi bertahan tanpa tulisan basi.
    """
    if await claim_owned(db, job_id, started_at):
        await db.commit()
        return
    await db.rollback()
    await relog()
    await db.commit()

async def active_write_job_id(db: AsyncSession, olt_id: int,
                              write_types, exclude_id: int,
                              host=None, cli_port=None, snmp_port=None) -> int | None:
    """Id job tulis CLI yang sedang running untuk device ini, atau None.
    Dipakai worker menunda sinkron berkala selagi aksi tulis operator
    berjalan: beban CLI/SNMP sinkron memperlambat prompt OLT dan
    membuat aksi pengguna terasa lambat. `host` dan port memperluas cakupan
    ke baris OLT saudara seperangkat: job tulis saudara memakai prompt
    device fisik yang sama, jadi sinkron baris ini tetap harus
    menunggu di belakangnya (_device_olt_condition)."""
    stmt = select(Job.id).where(
        _device_olt_condition(olt_id, host, cli_port, snmp_port),
        Job.job_type.in_(tuple(write_types)),
        Job.status == "running",
        Job.id != exclude_id,
    ).order_by(Job.id.desc()).limit(1)
    return await db.scalar(stmt)


async def active_onu_write_job_id(db: AsyncSession, onu_id: int,
                                  write_types) -> int | None:
    """Id job pengubah device yang sedang running untuk ONU ini.

    Pasangan active_write_job_id untuk kunci ONU: aksi tulis
    langsung memegang kunci ONU + CLI, tetapi kunci sesi bisa
    lepas diam-diam bila koneksi kuncinya mati selagi job ACS
    pengubah device (tanpa sesi CLI) berjalan; cek baris running
    di dalam kunci menutup jendela itu (269 C4).
    """
    stmt = select(Job.id).where(
        Job.onu_id == onu_id,
        Job.job_type.in_(tuple(write_types)),
        Job.status == "running",
    ).order_by(Job.id.desc()).limit(1)
    return await db.scalar(stmt)


async def active_id_for_onu(db: AsyncSession, onu_id: int, job_type: str) -> int | None:
    """Id job aktif (pending/running) tipe ini untuk ONU ini, atau None.
    Dipakai konflik enqueue supaya respons 409 membawa job yang sedang
    berjalan dan UI bisa menontonnya."""
    stmt = select(Job.id).where(
        Job.onu_id == onu_id,
        Job.job_type == job_type,
        Job.status.in_(("pending", "running")),
    ).order_by(Job.id.desc()).limit(1)
    return await db.scalar(stmt)


async def active_onu_ids(db: AsyncSession, onu_ids, job_type: str) -> set[int]:
    """Himpunan onu_id dari daftar yang punya job aktif tipe ini, satu query.

    Pasangan massal exists_active_for_onu untuk gerbang hapus bulk:
    gerbang per ONU menembak satu query per baris configuring, padahal
    pertanyaannya sama untuk semua kandidat. Status aktifnya definisi
    yang sama dengan active_id_for_onu (pending/running)."""
    ids = [int(i) for i in onu_ids]
    if not ids:
        return set()
    stmt = select(Job.onu_id).where(
        Job.onu_id.in_(ids),
        Job.job_type == job_type,
        Job.status.in_(("pending", "running")),
    )
    return {int(i) for i in (await db.execute(stmt)).scalars() if i is not None}


async def exists_active_for_onu(db: AsyncSession, onu_id: int, job_type: str) -> bool:
    """Debounce tombol mahal: ada job tipe sama untuk ONU ini yang masih jalan?

    Dipakai job diagnostik Detail ONU (satu klik = ~8 command CLI); tanpa ini tombol yang
    diklik berulang menumpuk sesi CLI ke OLT yang sama.
    """
    return await active_id_for_onu(db, onu_id, job_type) is not None


async def active_for_onu(db: AsyncSession, onu_id: int,
                         job_types: tuple[str, ...]) -> tuple[int, str] | None:
    """(id, job_type) job aktif pertama dari tipe-tipe ini untuk ONU ini, atau None.

    Dipakai diagnostik Detail ONU: klik ulang view yang sama saat job-nya
    masih antre/berjalan (mis. sesudah halaman di-refresh, UI kehilangan
    id job) mengembalikan job aktif itu untuk ditonton, bukan 409 berulang.
    """
    stmt = select(Job.id, Job.job_type).where(
        Job.onu_id == onu_id,
        Job.job_type.in_(job_types),
        Job.status.in_(("pending", "running")),
    ).order_by(Job.id.desc()).limit(1)
    row = (await db.execute(stmt)).first()
    return (row[0], row[1]) if row else None

def _duration_ms(started_at: datetime | None, finished_at: datetime) -> int | None:
    if started_at is None:
        return None
    if started_at.tzinfo is None:
        # Token klaim naif dibaca sebagai UTC, pola yang sama
        # dengan save_config_due/_defer_expired (putaran 155
        # C2): menguranginya dengan cap sadar zona melempar
        # TypeError dan menggagalkan penandaan terminal job.
        started_at = started_at.replace(tzinfo=UTC)
    # Skew jam antara proses yang mengklaim dan yang menyelesaikan
    # tidak boleh menghasilkan durasi negatif yang tampil di Logs.
    # Batas atas int32 kolom duration_ms: token klaim sangat lama
    # (zombie yang baru membatalkan) menghasilkan durasi melewati
    # 24,8 hari dalam ms dan membuat UPDATE penanda akhir meledak
    # DataError, sehingga job tidak pernah terminal. Durasi di
    # atas batas itu dijepit, bukan menggagalkan penandaan.
    return min(2_147_483_647,
               max(0, int((finished_at - started_at).total_seconds() * 1000)))
