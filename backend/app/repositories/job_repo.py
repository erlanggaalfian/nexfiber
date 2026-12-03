"""Pure DB access for the jobs table — no business logic (PRD repository convention). The
SKIP LOCKED claim query is the core of decision 4.5.A: a single worker (today) uses it so
the same code keeps working unchanged if a second worker is ever added.
"""

import random
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.job import Job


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
    stmt = (
        select(Job)
        .where(Job.status == "pending", Job.run_after <= datetime.now(UTC))
        .order_by(Job.priority, Job.id)
        .limit(1)
        .with_for_update(skip_locked=True)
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

async def mark_success(db: AsyncSession, job: Job, result: dict) -> None:
    now = datetime.now(UTC)
    job.status = "success"
    job.result = result
    job.finished_at = now
    job.duration_ms = _duration_ms(job.started_at, now)
    # Job yang berhasil sesudah percobaan gagal/penundaan tidak boleh
    # tetap membawa pesan galat percobaan sebelumnya: JobOut dan halaman
    # Logs akan menampilkan job sukses seolah gagal. Kunci klaim juga
    # dilepas supaya baris terminal tidak tampak masih dipegang worker.
    job.error_message = None
    job.error_code = None
    job.locked_at = None
    job.locked_by = None
    await db.commit()

async def mark_failed(db: AsyncSession, job: Job, error_message: str, error_code: str | None = None) -> None:
    """Exponential backoff (PRD 4.5.A: retry/backoff written by hand). Gives up and marks
    the job permanently failed once max_attempts is reached.
    """
    now = datetime.now(UTC)
    job.error_message = error_message[:1000]
    job.error_code = error_code
    if job.attempts >= job.max_attempts:
        job.status = "failed"
        job.finished_at = now
        job.duration_ms = _duration_ms(job.started_at, now)
    else:
        job.status = "pending"
        job.run_after = now + backoff_delay(job.attempts)
        job.locked_at = None
        job.locked_by = None
    await db.commit()

async def requeue_unpenalized(db: AsyncSession, job: Job, delay: timedelta, reason: str) -> None:
    """Kembalikan job ke pending TANPA menghitung percobaan gagal.

    Dipakai saat job sehat tapi belum boleh jalan (OLT-nya sedang dipakai sesi CLI lain).
    Bukan kegagalan, jadi `attempts` dikurangi lagi supaya retry/backoff tidak terpakai
    dan job tidak pernah habis percobaan hanya karena menunggu antrean OLT.
    """
    job.status = "pending"
    job.attempts = max(0, job.attempts - 1)
    job.run_after = datetime.now(UTC) + delay
    job.locked_at = None
    job.locked_by = None
    job.started_at = None
    job.error_message = reason[:1000]
    await db.commit()

async def release_stale_locks(db: AsyncSession, older_than: timedelta) -> int:
    """Safety net for jobs whose worker died mid-run (PRD 4.5.A "timeout job gantung"):
    requeue anything still 'running' with a locked_at older than the given threshold.

    Job yang sudah habis percobaan TIDAK dikembalikan ke pending — kalau worker-nya mati
    berulang, job seperti itu akan berputar selamanya (claim -> mati -> requeue). Yang
    habis percobaan ditutup sebagai failed supaya antrean bersih dan terlihat di UI.
    """
    cutoff = datetime.now(UTC) - older_than
    now = datetime.now(UTC)
    exhausted = (
        update(Job)
        .where(Job.status == "running", Job.locked_at < cutoff,
               Job.attempts >= Job.max_attempts)
        .values(status="failed", finished_at=now, locked_at=None, locked_by=None,
                error_code="WorkerDied",
                error_message="Worker mati saat job berjalan dan percobaan sudah habis")
    )
    requeued = (
        update(Job)
        .where(Job.status == "running", Job.locked_at < cutoff,
               Job.attempts < Job.max_attempts)
        .values(status="pending", locked_at=None, locked_by=None, started_at=None,
                error_code="WorkerDied",
                error_message="Worker mati saat job berjalan; dijadwalkan ulang")
    )
    dead = (await db.execute(exhausted)).rowcount or 0
    result = (await db.execute(requeued)).rowcount or 0
    await db.commit()
    return result + dead

async def cancel_pending_for_olt(db: AsyncSession, olt_id: int) -> int:
    """Batalkan SEMUA job pending untuk satu OLT (dipakai delete/nonaktifkan OLT).

    Job running sengaja TIDAK disentuh di sini: membatalkan di tengah perintah CLI
    tidak mungkin tanpa cancellation token, dan worker menolak job running milik
    OLT deleted/nonaktif lewat recheck di run_job. Caller yang commit.
    """
    result = await db.execute(
        update(Job)
        .where(Job.olt_id == olt_id, Job.status == "pending")
        .values(status="cancelled", finished_at=datetime.now(UTC),
                locked_at=None, locked_by=None,
                error_message="Dibatalkan: OLT dihapus/dinonaktifkan")
    )
    return result.rowcount or 0

async def exists_other_running_job(db: AsyncSession, olt_id: int, exclude_job_id: int,
                                   exclude_types: tuple[str, ...] = ()) -> bool:
    """Ada job LAIN yang sedang running untuk OLT ini (di proses mana pun)?

    Dipakai worker menilai penolakan sesi: hitungan sesi CLI di memori
    satu proses tidak melihat worker lain. Tipe yang dikecualikan
    (job SNMP saja) tidak memegang sesi CLI, jadi tidak dihitung."""
    stmt = select(Job.id).where(
        Job.olt_id == olt_id,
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

async def refresh_lock(db: AsyncSession, job_id: int) -> None:
    """Heartbeat: perbarui locked_at job yang sedang berjalan, supaya stale-release
    tidak me-requeue job yang masih hidup. Dipakai worker selama eksekusi panjang
    (CLI berdurasi menit). Tanpa commit perantara dari pemanggil, heartbeat ini
    tidak terlihat proses lain — pemanggil harus commit setelah memanggilnya."""
    await db.execute(
        update(Job).where(Job.id == job_id, Job.status == "running")
        .values(locked_at=datetime.now(UTC))
    )

async def exists_active_for_onu(db: AsyncSession, onu_id: int, job_type: str) -> bool:
    """Debounce tombol mahal: ada job tipe sama untuk ONU ini yang masih jalan?

    Dipakai job diagnostik Detail ONU (satu klik = ~8 command CLI); tanpa ini tombol yang
    diklik berulang menumpuk sesi CLI ke OLT yang sama.
    """
    stmt = select(Job.id).where(
        Job.onu_id == onu_id,
        Job.job_type == job_type,
        Job.status.in_(("pending", "running")),
    ).limit(1)
    return await db.scalar(stmt) is not None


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
    return int((finished_at - started_at).total_seconds() * 1000)
