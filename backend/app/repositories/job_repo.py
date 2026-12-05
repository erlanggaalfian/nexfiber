"""Pure DB access for the jobs table — no business logic (PRD repository convention). The
SKIP LOCKED claim query is the core of decision 4.5.A: a single worker (today) uses it so
the same code keeps working unchanged if a second worker is ever added.
"""

import random
from datetime import UTC, datetime, timedelta

from sqlalchemy import Integer, case, cast, func, inspect, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.job import Job
from app.models.olt import Olt
from app.models.onu import Onu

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


async def _ensure_job_loaded(db: AsyncSession, job: Job) -> None:
    """Muat ulang atribut job yang kedaluwarsa sebelum dibaca.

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
    retry pada detik yang sama dan menghantam perangkat serempak begitu
    ia kembali: sesi CLI bertabrakan, penolakan sesi, lalu antre lagi.
    Jitter menyebar retry dalam separuh atas jendela backoff, jadi jeda
    minimum tetap separuh basis (15 detik pada percobaan pertama) dan
    urutan backoff antar percobaan tidak terbalik.
    """
    base = 30.0 * (2 ** max(0, attempts - 1))
    fraction = random.random() if jitter is None else min(max(jitter, 0.0), 1.0)
    return timedelta(seconds=base / 2 + fraction * (base / 2))


async def claim_next(db: AsyncSession, worker_name: str) -> Job | None:
    """Lock and claim the single highest-priority runnable job, or None if none is ready.
    Caller owns the transaction: commit to keep the claim, rollback to release the lock.
    """
    # Lapis tambahan K2: job milik OLT nonaktif/terhapus tidak pernah
    # diklaim (recheck run_job tetap membatalkannya bila lolos).
    # of=Job wajib: PostgreSQL menolak FOR UPDATE polos pada sisi nullable
    # outer join ("FOR UPDATE cannot be applied to the nullable side of
    # an outer join") — tanpa of=Job setiap klaim gagal dan worker berhenti
    # mengklaim job sama sekali (insiden produksi 2026-12-04 05:07 WIB,
    # terdeteksi jalan 05:20 dari 6 job pending tanpa job berjalan).
    stmt = (
        select(Job)
        .outerjoin(Olt, Job.olt_id == Olt.id)
        .where(Job.status == "pending", Job.run_after <= datetime.now(UTC),
               or_(Job.olt_id.is_(None),
                   (Olt.deleted_at.is_(None)) & (Olt.is_active.is_(True))))
        .order_by(Job.priority, Job.id)
        .limit(1)
        .with_for_update(skip_locked=True, of=Job)
    )
    job = (await db.execute(stmt)).scalar_one_or_none()
    if job is None:
        return None
    job.status = "running"
    job.attempts += 1
    job.locked_at = datetime.now(UTC)
    job.locked_by = worker_name
    job.started_at = datetime.now(UTC)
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
    await db.commit()
    return True

async def mark_failed(db: AsyncSession, job: Job, error_message: str, error_code: str | None = None,
                      started_at=_TOKEN_UNSET) -> bool:
    """Exponential backoff (PRD 4.5.A: retry/backoff written by hand). Gives up and marks
    the job permanently failed once max_attempts is reached.

    Bersyarat token klaim seperti mark_success: kegagalan zombie tidak
    boleh menandai klaim baru gagal atau mengantrekannya ulang. False =
    klaim sudah berpindah; transaksi di-rollback (termasuk penanda status
    OLT yang ditulis pemanggil sebelum ini).
    """
    await _ensure_job_loaded(db, job)
    token = job.started_at if started_at is _TOKEN_UNSET else started_at
    now = datetime.now(UTC)
    # attempts ikut ditulis: _fail menaikkan attempts di memori menjadi
    # max_attempts untuk kegagalan permanen/sync, dan tanpa penulisan
    # ini baris terminal menyimpan hitungan percobaan yang lebih kecil
    # dari kenyataannya (tampil "1/3" untuk job yang sudah ditutup).
    values: dict = {"error_message": error_message[:1000], "error_code": error_code,
                    "attempts": job.attempts}
    if job.attempts >= job.max_attempts:
        # Kunci klaim dilepas seperti mark_success/cancel_claimed:
        # baris terminal tidak boleh tampak masih dipegang worker.
        values.update(status="failed", finished_at=now,
                      duration_ms=_duration_ms(token, now),
                      locked_at=None, locked_by=None)
    else:
        # started_at dibersihkan: job pending tidak boleh menampilkan
        # waktu mulai percobaan sebelumnya.
        values.update(status="pending", run_after=now + backoff_delay(job.attempts),
                      locked_at=None, locked_by=None, started_at=None)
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
    await db.commit()
    return True

async def requeue_unpenalized(db: AsyncSession, job: Job, delay: timedelta, reason: str,
                              started_at=_TOKEN_UNSET) -> bool:
    """Kembalikan job ke pending TANPA menghitung percobaan gagal.

    Dipakai saat job sehat tapi belum boleh jalan (OLT-nya sedang dipakai sesi CLI lain).
    Bukan kegagalan, jadi `attempts` dikurangi lagi supaya retry/backoff tidak terpakai
    dan job tidak pernah habis percobaan hanya karena menunggu antrean OLT.
    Bersyarat token klaim: requeue zombie tidak boleh menarik klaim baru
    kembali ke pending. False = klaim sudah berpindah, transaksi rollback.
    """
    await _ensure_job_loaded(db, job)
    token = job.started_at if started_at is _TOKEN_UNSET else started_at
    values = {
        "status": "pending",
        "attempts": max(0, job.attempts - 1),
        "run_after": datetime.now(UTC) + delay,
        "locked_at": None, "locked_by": None, "started_at": None,
        "error_message": reason[:1000], "error_code": None,
    }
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
    """
    await _ensure_job_loaded(db, job)
    token = job.started_at if started_at is _TOKEN_UNSET else started_at
    now = datetime.now(UTC)
    values = {"status": "cancelled", "finished_at": now,
              "duration_ms": _duration_ms(token, now),
              "error_message": reason[:1000], "error_code": None,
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
    await db.commit()
    return True

def _duration_ms_sql(now: datetime):
    """Durasi klaim terakhir sebagai ekspresi SQL, dijepit 0..int32.

    Cast epoch*1000 ke Integer tanpa jepitan atas meledak overflow
    Postgres untuk started_at lebih tua dari sekitar 24,8 hari
    (worker mati lama, klaim zombie tua): UPDATE penanda terminal
    gagal seluruhnya dan stale-release tidak pernah memulihkan
    antrean. Jepitan least dilakukan pada nilai numerik SEBELUM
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
    habis percobaan ditutup sebagai failed supaya antrean bersih dan terlihat di UI.
    """
    cutoff = datetime.now(UTC) - older_than
    now = datetime.now(UTC)
    # Job running dengan locked_at NULL (klaim lama sebelum kolom itu
    # selalu diisi, atau baris rusak) tidak pernah memenuhi
    # `locked_at < cutoff` dan akan running selamanya. Nilai efektif
    # kunci adalah locked_at, jatuh ke started_at bila kosong; keduanya
    # kosong berarti tidak ada bukti klaim hidup sama sekali.
    stale = or_(func.coalesce(Job.locked_at, Job.started_at) < cutoff,
                Job.locked_at.is_(None) & Job.started_at.is_(None))
    exhausted = (
        update(Job)
        .where(Job.status == "running", stale,
               Job.attempts >= Job.max_attempts)
        .values(status="failed", finished_at=now, locked_at=None, locked_by=None,
                # Durasi dari started_at klaim terakhir, sama seperti
                # mark_failed jalur biasa: tanpa ini baris terminal
                # worker-mati tampil tanpa durasi padahal waktu
                # mulainya tercatat. Jepitan 0..int32 di
                # _duration_ms_sql menjaga skew jam dan klaim tua.
                duration_ms=_duration_ms_sql(now),
                error_code="WorkerDied",
                error_message="Worker mati saat job berjalan dan percobaan sudah habis")
    )
    requeued = (
        update(Job)
        .where(Job.status == "running", stale,
               Job.attempts < Job.max_attempts)
        .values(status="pending", locked_at=None, locked_by=None, started_at=None,
                run_after=now,
                error_code="WorkerDied",
                error_message="Worker mati saat job berjalan; dijadwalkan ulang")
    )
    # Job authorize yang ditutup failed di sini juga menutup baris
    # configuring-nya (K1): kumpulkan ONU-nya sebelum UPDATE massal.
    _dead_result = await db.execute(select(Job.onu_id).where(
        Job.status == "running", stale, Job.attempts >= Job.max_attempts,
        Job.job_type == "authorize_onu", Job.onu_id.is_not(None)))
    _dead_scalars = getattr(_dead_result, "scalars", None)
    dead_onu_ids = list(_dead_scalars()) if _dead_scalars is not None else []
    # Replace/move yang worker-nya mati kehabisan percobaan:
    # langkah hapus/otorisasi bisa sudah teraplikasi sebagian di
    # perangkat, tetapi blok pemulihan handler (yang menandai
    # failed + last_sync_at kosong) tidak pernah jalan karena
    # prosesnya mati. Kumpulkan ONU-nya sebelum UPDATE massal,
    # sama seperti authorize di atas.
    _replaced_result = await db.execute(select(Job.onu_id).where(
        Job.status == "running", stale, Job.attempts >= Job.max_attempts,
        Job.job_type.in_(("replace_onu", "move_onu")), Job.onu_id.is_not(None)))
    _replaced_scalars = getattr(_replaced_result, "scalars", None)
    replaced_onu_ids = list(_replaced_scalars()) if _replaced_scalars is not None else []
    # Job tulis konfigurasi ONU lain yang worker-nya mati kehabisan
    # percobaan (temuan putaran 56): perangkat bisa sudah menerapkan
    # sebagian (profil TR-069 terpasang, IP manajemen berubah, ONU
    # terhapus) sementara baris DB tetap success ber-last_sync_at
    # lama tanpa penanda apa pun, dan sinkron inventaris tidak
    # membaca metode TR-069/IP manajemen sehingga divergensinya
    # bertahan diam-diam. Kumpulkan barisnya sebelum UPDATE massal
    # untuk ditandai last_sync_at kosong + activity log peringatan
    # sesudahnya. Reboot tidak masuk: ia tidak mengubah konfigurasi.
    _write_result = await db.execute(select(
        Job.id, Job.onu_id, Job.job_type, Job.olt_id,
        Job.created_by).where(
        Job.status == "running", stale, Job.attempts >= Job.max_attempts,
        Job.job_type.in_(_ONU_WRITE_DIVERGENCE_TYPES),
        Job.onu_id.is_not(None)))
    _write_all = getattr(_write_result, "all", None)
    write_rows = list(_write_all()) if _write_all is not None else []
    dead = (await db.execute(exhausted)).rowcount or 0
    result = (await db.execute(requeued)).rowcount or 0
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
        # terhadap perangkat (dan menahan auto-hapus sinkron sampai
        # operator memutuskan, sama seperti replace/move);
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
        for row in write_rows:
            await log_activity(
                db, action="onu.write.worker_died", entity_type="onu",
                entity_id=str(row.onu_id), success=False,
                user_id=row.created_by, job_id=row.id,
                olt_id=row.olt_id, onu_id=row.onu_id,
                after={"reason": "worker mati saat job tulis berjalan "
                                 "dan percobaan habis; keadaan perangkat "
                                 "belum tentu sama dengan DB",
                       "needs_sync": True, "job_type": row.job_type})
    await db.commit()
    return result + dead

async def cancel_pending_for_olt(db: AsyncSession, olt_id: int) -> int:
    """Batalkan SEMUA job pending untuk satu OLT (dipakai delete/nonaktifkan OLT).

    Job running sengaja TIDAK disentuh di sini: membatalkan di tengah perintah CLI
    tidak mungkin tanpa cancellation token, dan worker menolak job running milik
    OLT deleted/nonaktif lewat recheck di run_job. Caller yang commit.
    """
    # Job authorize pending yang ikut batal menutup baris
    # configuring-nya menjadi failed (K1), bukan meninggalkannya
    # terkunci sesudah OLT dinonaktifkan/dihapus.
    _auth_result = await db.execute(select(Job.onu_id).where(
        Job.olt_id == olt_id, Job.status == "pending",
        Job.job_type == "authorize_onu", Job.onu_id.is_not(None)))
    _auth_scalars = getattr(_auth_result, "scalars", None)
    auth_onu_ids = list(_auth_scalars()) if _auth_scalars is not None else []
    result = await db.execute(
        update(Job)
        .where(Job.olt_id == olt_id, Job.status == "pending")
        .values(status="cancelled", finished_at=datetime.now(UTC),
                locked_at=None, locked_by=None,
                # Baris terminal tidak membawa kode galat percobaan
                # sebelumnya (pola cancel_running_for_olt): job
                # pending hasil retry membawa error_code percobaan
                # gagalnya, dan membiarkannya membuat job batal
                # tampil seolah gagal dengan kode itu.
                error_code=None,
                error_message="Dibatalkan: OLT dihapus/dinonaktifkan")
    )
    if auth_onu_ids:
        await db.execute(
            update(Onu).where(Onu.id.in_(auth_onu_ids),
                              Onu.config_state == "configuring",
                              Onu.deleted_at.is_(None))
            .values(config_state="failed"))
    return result.rowcount or 0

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
    "set_vlan_ports", "set_port_config",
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


async def running_jobs_for_olt(db: AsyncSession, olt_id: int) -> list[Job]:
    """Job running satu OLT (id + tipe), urut id."""
    result = await db.execute(
        select(Job).where(Job.olt_id == olt_id, Job.status == "running")
        .order_by(Job.id))
    return list(result.scalars())


async def cancel_running_for_olt(db: AsyncSession, olt_id: int,
                                 job_ids: list[int],
                                 reason: str = "Dibatalkan: OLT dihapus") -> int:
    """Batalkan job running terpilih milik satu OLT (hapus/nonaktifkan OLT).

    Aman untuk job baca: penanda sukses/gagal worker bersyarat token
    klaim, jadi sesudah status dibatalkan dan kunci dilepas, worker
    yang menyelesaikan handlernya tidak bisa menimpa status ini,
    transaksi handler yang belum commit di-rollback, dan fase tulis
    handler berhenti di kunci fase OLT (lock_olt_for_write_phase)
    begitu penghapusan ter-commit. Job pengubah perangkat tidak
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
                # terminal lain (pola release_stale_locks).
                error_code=None,
                duration_ms=_duration_ms_sql(now),
                error_message=reason[:1000]))
    return result.rowcount or 0


def _device_olt_condition(olt_id: int, host=None, cli_port=None, snmp_port=None):
    """Predikat "job milik perangkat fisik yang sama".

    Identitas perangkat mengikuti core.db.device_key: host plus port
    CLI/SNMP. Dua baris OLT bisa menunjuk perangkat fisik yang sama
    (host dan port sama), tetapi perangkat berbeda juga bisa berbagi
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
    if host:
        import ipaddress

        try:
            addr = ipaddress.ip_address(str(host))
        except ValueError:
            addr = None
        if addr is not None:
            cli = Olt.cli_port.is_(None) if cli_port is None else Olt.cli_port == cli_port
            snmp = Olt.snmp_port.is_(None) if snmp_port is None else Olt.snmp_port == snmp_port
            return Job.olt_id.in_(
                select(Olt.id).where(Olt.host == addr, cli, snmp))
    return Job.olt_id == olt_id


# Nama publik untuk probe di luar modul ini (tenggat penundaan
# worker): predikat perangkat yang sama, satu definisi.
device_olt_condition = _device_olt_condition


async def exists_other_running_job(db: AsyncSession, olt_id: int, exclude_job_id: int,
                                   exclude_types: tuple[str, ...] = (),
                                   host=None, cli_port=None, snmp_port=None) -> bool:
    """Ada job LAIN yang sedang running untuk perangkat ini (di proses mana pun)?

    Dipakai worker menilai penolakan sesi: hitungan sesi CLI di memori
    satu proses tidak melihat worker lain. Tipe yang dikecualikan
    (job SNMP saja) tidak memegang sesi CLI, jadi tidak dihitung.
    `host` dan port memperluas cakupan ke baris OLT saudara
    seperangkat (host dan port sama, _device_olt_condition)."""
    stmt = select(Job.id).where(
        _device_olt_condition(olt_id, host, cli_port, snmp_port),
        Job.status == "running",
        Job.id != exclude_job_id,
    ).limit(1)
    if exclude_types:
        stmt = stmt.where(Job.job_type.notin_(exclude_types))
    return await db.scalar(stmt) is not None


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

async def exists_active_for_olt(db: AsyncSession, olt_id: int, job_type: str) -> bool:
    """Anti-pileup job level OLT: ada job tipe sama untuk OLT ini yang masih
    pending/running? Dipakai enqueue job level OLT (set_port_config, test,
    backup, push/set_vlan_ports, push/sync_speed_profiles) supaya klik berulang
    tidak menumpuk job dan payload basi tidak menang atas yang baru."""
    return await active_id_for_olt(db, olt_id, job_type) is not None


async def active_id_for_olt_payload(db: AsyncSession, olt_id: int, job_type: str,
                                    payload_key: str, payload_value: object) -> int | None:
    stmt = select(Job.id).where(
        Job.olt_id == olt_id,
        Job.job_type == job_type,
        Job.status.in_(("pending", "running")),
        Job.payload[payload_key].astext == str(payload_value),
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

async def active_write_job_id(db: AsyncSession, olt_id: int,
                              write_types, exclude_id: int,
                              host=None, cli_port=None, snmp_port=None) -> int | None:
    """Id job tulis CLI yang sedang running untuk perangkat ini, atau None.
    Dipakai worker menunda sinkron berkala selagi aksi tulis operator
    berjalan: beban CLI/SNMP sinkron memperlambat prompt OLT dan
    membuat aksi pengguna terasa lambat. `host` dan port memperluas cakupan
    ke baris OLT saudara seperangkat: job tulis saudara memakai prompt
    perangkat fisik yang sama, jadi sinkron baris ini tetap harus
    menunggu di belakangnya (_device_olt_condition)."""
    stmt = select(Job.id).where(
        _device_olt_condition(olt_id, host, cli_port, snmp_port),
        Job.job_type.in_(tuple(write_types)),
        Job.status == "running",
        Job.id != exclude_id,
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
    masih antre/berjalan (mis. sesudah halaman dimuat ulang, UI kehilangan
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
    # Skew jam antara proses yang mengklaim dan yang menyelesaikan
    # tidak boleh menghasilkan durasi negatif yang tampil di Logs.
    # Batas atas int32 kolom duration_ms: token klaim sangat lama
    # (zombie yang baru membatalkan) menghasilkan durasi melewati
    # 24,8 hari dalam ms dan membuat UPDATE penanda akhir meledak
    # DataError, sehingga job tidak pernah terminal. Durasi di
    # atas batas itu dijepit, bukan menggagalkan penandaan.
    return min(2_147_483_647,
               max(0, int((finished_at - started_at).total_seconds() * 1000)))
