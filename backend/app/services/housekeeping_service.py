"""Housekeeping terjadwal: purge baris yang sudah melewati retensi.

Yang SUDAH jalan sebelum file ini ada: purge data graph (trafik/sinyal) tiap
03:00 oleh scheduler (`worker/schedules.py::purge_graph_data`), mengikuti
retensi per jenis dari Settings -> Graph Data. File ini menutup sisanya yang
ditinggalkan audit putaran 4 (Area 5) sebagai "belum diimplementasikan":
`activity_logs`, `jobs` terminal, dan `olt_config_backups`.

Asal tiap periode (jangan diubah diam-diam — menghapus log audit adalah
keputusan produk):
- `activity_logs`: 365 hari — ADA di PRD (halaman Logs: "dibersihkan otomatis
  oleh retensi (default 365 hari)"; raw_command/raw_output retensi 1 tahun)
  dan di docstring model ActivityLog ("Retention 1 year").
- `jobs`: 180 hari — PROVISIONAL, PRD diam. Konservatif (menyimpan lebih lama
  daripada log) karena job adalah jejak eksekusi; hanya job terminal yang
  dihapus, dan hanya bila tidak dirujuk activity_log mana pun (FK
  activity_logs.job_id -> jobs.id akan menolak penghapusan bila tidak dicek).
  Periode ini MASIH BUTUH konfirmasi pemilik sebelum dianggap final.
- `olt_config_backups`: 90 hari — PROVISIONAL, PRD diam (PRD hanya bilang
  backup disimpan bila checksum berubah). Backup terbaru tiap OLT TIDAK PERNAH
  dihapus, berapapun umurnya, supaya purge tidak pernah meninggalkan OLT tanpa
  backup sama sekali. Periode ini MASIH BUTUH konfirmasi pemilik.
  Enkripsi isi backup adalah area terpisah dan TIDAK diubah di sini.

Aturan keras untuk semua purge di sini:
- Hanya baris yang LEBIH TUA dari cutoff (`< cutoff`, bukan `<=`) yang dihapus;
  baris di dalam retensi tidak pernah disentuh.
- Hapus BERBATCH (pola yang sama dengan graph_data_service._delete_batched:
  DELETE ... WHERE id IN (SELECT ... LIMIT n) + commit per batch) supaya lock
  cepat dilepas. Helper lokal karena helper graph bersifat privat modul itu.
- Setiap jalan purge mencatat SATU baris activity log ringkas
  (action `housekeeping.purge`, jumlah baris per tabel, tanpa isi baris),
  supaya purge itu sendiri bisa diaudit. Baris ringkasan itu dibuat SETELAH
  purge log, dengan created_at = sekarang, jadi tidak ikut terhapus.
- Bukan job queue: seperti purge graph, housekeeping tidak menyentuh perangkat,
  jadi scheduler APScheduler memanggilnya langsung (lihat schedules.py).
"""

from datetime import UTC, datetime, timedelta

from sqlalchemy import Text, and_, cast, delete, exists, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.activity_log import ActivityLog
from app.models.job import Job
from app.models.olt import OltConfigBackup
from app.repositories import activity_log_repo
from app.services.job_service import scrub_payload_secrets

# Lihat docstring modul untuk asal tiap angka.
ACTIVITY_LOG_RETENTION_DAYS = 365
JOB_RETENTION_DAYS = 180  # PROVISIONAL — PRD diam, butuh konfirmasi pemilik.
BACKUP_RETENTION_DAYS = 90  # PROVISIONAL — PRD diam, butuh konfirmasi pemilik.

BATCH = 20_000


async def _delete_batched(db: AsyncSession, model, conds: list,
                          outer_conds: list | None = None) -> int:
    """Hapus per BATCH baris. outer_conds (opsional) diulang pada DELETE
    luar di samping id IN (...): secara logis redundan karena subquery
    sudah menyaring conds yang sama, tetapi pada tabel terpartisi
    predikat kolom partisi di DELETE luarlah yang memungkinkan
    partition pruning — tanpa itu Postgres harus memeriksa setiap
    partisi untuk tiap batch. Pemanggil tanpa outer_conds berperilaku
    persis seperti sebelumnya."""
    total = 0
    while True:
        ids = select(model.id).where(*conds).limit(BATCH).scalar_subquery()
        stmt = delete(model).where(model.id.in_(ids), *(outer_conds or []))
        result = await db.execute(stmt)
        removed = result.rowcount or 0
        total += removed
        await db.commit()
        if removed < BATCH:
            return total


async def purge_activity_logs(db: AsyncSession, now: datetime | None = None) -> int:
    """Hapus log aktivitas lebih tua dari 365 hari (PRD). Tabel terpartisi per
    bulan: DELETE pada tabel induk berlaku ke semua partisi, dan predikat
    created_at < cutoff diulang di DELETE luar supaya pruning partisi
    membatasi pemindaian ke partisi yang benar-benar melewati cutoff."""
    now = now or datetime.now(UTC)
    cutoff = now - timedelta(days=ACTIVITY_LOG_RETENTION_DAYS)
    return await _delete_batched(
        db, ActivityLog, [ActivityLog.created_at < cutoff],
        outer_conds=[ActivityLog.created_at < cutoff])


async def purge_jobs(db: AsyncSession, now: datetime | None = None) -> int:
    """Hapus job TERMINAL (success/failed/cancelled) lebih tua dari 180 hari.
    Job pending/running TIDAK PERNAH dihapus (menghapusnya merusak antrean).
    Job yang masih dirujuk activity_log juga dilewati (FK menolak hapus)."""
    now = now or datetime.now(UTC)
    cutoff = now - timedelta(days=JOB_RETENTION_DAYS)
    finished = or_(
        Job.finished_at < cutoff,
        and_(Job.finished_at.is_(None), Job.updated_at < cutoff),
    )
    referenced = exists().where(ActivityLog.job_id == Job.id)
    return await _delete_batched(
        db, Job,
        [Job.status.in_(("success", "failed", "cancelled")), finished, ~referenced],
    )


async def purge_backups(db: AsyncSession, now: datetime | None = None) -> int:
    """Hapus backup config OLT lebih tua dari 90 hari, KECUALI backup terbaru
    tiap OLT (backup terbaru tidak pernah dihapus, berapapun umurnya)."""
    now = now or datetime.now(UTC)
    cutoff = now - timedelta(days=BACKUP_RETENTION_DAYS)
    b2 = OltConfigBackup.__table__.alias("b2")
    newer_exists = exists().where(
        and_(
            b2.c.olt_id == OltConfigBackup.olt_id,
            or_(
                b2.c.taken_at > OltConfigBackup.taken_at,
                and_(b2.c.taken_at == OltConfigBackup.taken_at,
                     b2.c.id > OltConfigBackup.id),
            ),
        )
    )
    # Yang dihapus adalah backup tua yang SUDAH tergantikan (ada backup
    # lebih baru untuk OLT yang sama). Backup tanpa penerus adalah yang
    # terbaru dan tidak pernah dihapus. (Kondisi ini pernah terbalik:
    # ~newer_exists menghapus backup terbaru tiap OLT dan menyimpan yang
    # lama selamanya; tertangkap tes DB 2026-12-03.)
    return await _delete_batched(
        db, OltConfigBackup,
        [OltConfigBackup.taken_at < cutoff, newer_exists],
    )


SENSITIVE_JOB_TYPES = ("refresh_onu_detail", "read_onu_running_config")
SENSITIVE_RESULT_KEYS = ("running_config", "output")
# UI hanya membutuhkan isi sensitif hitungan menit sesudah job selesai
# (JobTrace sesi yang sama); 1 jam memberi margin besar tanpa membiarkan
# kredensial PPPoE/WiFi berhari-hari di DB dan backup (R9-3).
SENSITIVE_SCRUB_AFTER_HOURS = 1

# Watermark jendela scrub (putaran 72 E): tanpa batas bawah, kedua loop
# scrub mengevaluasi saringan JSONB (has_key hasil, cast teks + ILIKE
# payload) atas SELURUH job terminal yang lebih tua dari cutoff pada
# setiap jalan per jam. Payload polos sengaja tidak ditandai
# sensitive_scrubbed (semantik putaran 56: payload yang tidak pernah
# memuat rahasia tidak diubah dan tidak terhitung scrubbed), jadi
# baris-baris itu dievaluasi ulang tiap jam sampai terpurge pada
# retensi 180 hari; biaya jalan per jam tumbuh sebanding ukuran tabel
# jobs (job berkala per menit per OLT membuat tabel ini besar).
# Watermark menyimpan cutoff jalan scrub terakhir yang tuntas; jalan
# berikutnya hanya memindai finished_at di (watermark - tumpang
# tindih, cutoff]. finished_at selalu ditulis ~sekarang pada transisi
# terminal, jadi baris yang baru terminal tidak pernah lahir di
# belakang jendela; tumpang tindih 7 hari menutup baris yang selesai
# selagi jalan sebelumnya memindai batch-nya (batch berurutan id bisa
# melewati job lama yang baru selesai) dan selisih jam kecil.
# Watermark hanya maju sesudah kedua loop tuntas: jalan yang gagal di
# tengah memindai ulang jendelanya, dan baris yang sudah di-scrub
# tersaring keluar oleh has_key/penanda seperti sebelumnya. Watermark
# hilang atau rusak berarti pindai penuh (perilaku lama), bukan
# melewatkan scrub diam-diam.
SCRUB_WATERMARK_KEY = "housekeeping_scrub_watermark"
SCRUB_WINDOW_OVERLAP = timedelta(days=7)


def _parse_scrub_watermark(value: object) -> datetime | None:
    """Watermark dari nilai Setting; bentuk tak dikenal = None (pindai penuh)."""
    if not isinstance(value, dict):
        return None
    raw = value.get("finished_before")
    if not isinstance(raw, str):
        return None
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(UTC)


def _scrub_lower_bound(watermark: datetime | None) -> datetime | None:
    """Batas bawah finished_at jendela scrub; None = tanpa batas (pindai penuh)."""
    if watermark is None:
        return None
    return watermark - SCRUB_WINDOW_OVERLAP


async def _load_scrub_watermark(db: AsyncSession) -> datetime | None:
    from app.models.setting import Setting

    row = await db.get(Setting, SCRUB_WATERMARK_KEY)
    return _parse_scrub_watermark(row.value if row is not None else None)


async def _store_scrub_watermark(db: AsyncSession, cutoff: datetime,
                                 previous: datetime | None) -> None:
    """Majukan watermark ke cutoff jalan ini (monoton: tidak pernah mundur)."""
    from sqlalchemy.dialects.postgresql import insert as pg_insert

    from app.models.setting import Setting

    target = cutoff if previous is None else max(previous, cutoff)
    stmt = pg_insert(Setting).values(
        key=SCRUB_WATERMARK_KEY,
        value={"finished_before": target.isoformat()})
    stmt = stmt.on_conflict_do_update(
        index_elements=[Setting.key],
        set_={"value": {"finished_before": target.isoformat()}})
    await db.execute(stmt)
    await db.commit()


async def scrub_sensitive_job_results(db: AsyncSession, now: datetime | None = None) -> int:
    """Kosongkan isi sensitif jobs.result sesudah 1 jam (K9).

    Running-config memuat kredensial PPPoE pelanggan; UI hanya
    membutuhkannya hitungan menit sesudah job selesai, tetapi baris
    job hidup 180 hari dan ikut backup. Status dan field hasil lain
    dipertahankan; hanya kunci sensitif yang dibuang."""
    now = now or datetime.now(UTC)
    cutoff = now - timedelta(hours=SENSITIVE_SCRUB_AFTER_HOURS)
    # Jendela watermark (lihat SCRUB_WATERMARK_KEY): kedua loop di
    # bawah hanya memindai finished_at sesudah batas bawah jendela.
    # Tanpa watermark (jalan pertama, baris pengaturan hilang/rusak)
    # batasnya None dan pemindaian penuh seperti perilaku lama.
    watermark = await _load_scrub_watermark(db)
    lower = _scrub_lower_bound(watermark)
    window = [Job.finished_at > lower] if lower is not None else []
    total = 0
    while True:
        # Saring di SQL hanya baris yang masih memuat kunci sensitif:
        # tanpa saringan ini batch pertama berisi baris yang sudah
        # di-scrub, changed == 0 menghentikan loop, dan job yang lebih
        # baru dari satu batch tidak pernah di-scrub (R9-2).
        rows = list((await db.execute(
            select(Job).where(
                Job.job_type.in_(SENSITIVE_JOB_TYPES),
                Job.status.in_(("success", "failed", "cancelled")),
                Job.finished_at.is_not(None), Job.finished_at < cutoff,
                *window,
                Job.result.is_not(None),
                or_(*(Job.result.has_key(k) for k in SENSITIVE_RESULT_KEYS)),
            ).order_by(Job.id).limit(BATCH)
        )).scalars())
        changed = 0
        for job in rows:
            result = dict(job.result or {})
            if any(k in result for k in SENSITIVE_RESULT_KEYS):
                for k in SENSITIVE_RESULT_KEYS:
                    result.pop(k, None)
                result["sensitive_scrubbed"] = True
                job.result = result
                changed += 1
        if changed:
            await db.commit()
            total += changed
        if len(rows) < BATCH or changed == 0:
            break
    # Payload job bisa memuat password PPPoE/WiFi mentah
    # (tr069_set_params, onu_mode): sesudah job terminal melewati
    # ambang yang sama, nilai rahasia dikosongkan permanen dari DB
    # (worker tidak lagi membutuhkannya). Berlaku SEMUA tipe job,
    # bukan daftar tipe: scrub_payload_secrets hanya menyentuh
    # kunci rahasia sehingga payload tipe lain tidak berubah isinya
    # selain penanda, sedangkan tipe masa depan yang membawa
    # rahasia tidak bertahan 180 hari hanya karena belum
    # ditambahkan ke daftar di sini (filosofi yang sama dengan
    # sensor payload redact_job). Penanda sensitive_scrubbed di
    # payload menghentikan pemrosesan ulang. Saringan teks SQL
    # membatasi pemrosesan ke payload yang mungkin memuat kunci
    # rahasia (potongan nama yang sama dengan _SECRET_KEY_PARTS
    # job_service plus "key" untuk segmen path berakhiran Key):
    # tanpa saringan ini setiap payload job terminal ikut ditandai
    # dan terhitung scrubbed walau tidak pernah memuat rahasia.
    # Saringan hanya penyempit; scrub_payload_secrets yang
    # memutuskan nilai mana yang benar-benar rahasia.
    payload_text = cast(Job.payload, Text)
    secret_hint = or_(*(
        payload_text.ilike(f"%{hint}%")
        for hint in ("password", "passphrase", "preshared", "psk",
                     "secret", "key")))
    while True:
        rows = list((await db.execute(
            select(Job).where(
                Job.status.in_(("success", "failed", "cancelled")),
                Job.finished_at.is_not(None), Job.finished_at < cutoff,
                *window,
                Job.payload.is_not(None),
                ~Job.payload.has_key("sensitive_scrubbed"),
                secret_hint,
            ).order_by(Job.id).limit(BATCH)
        )).scalars())
        processed = 0
        scrubbed = 0
        for job in rows:
            payload = scrub_payload_secrets(job.payload)
            if payload is None:
                continue
            if payload != job.payload:
                scrubbed += 1
            payload["sensitive_scrubbed"] = True
            job.payload = payload
            processed += 1
        if processed:
            await db.commit()
            total += scrubbed
        if len(rows) < BATCH or processed == 0:
            break
    # Kedua loop tuntas: watermark maju ke cutoff jalan ini. Jalan
    # yang gagal sebelum titik ini tidak memajukan watermark, jadi
    # jendelanya dipindai ulang jalan berikutnya.
    await _store_scrub_watermark(db, cutoff, watermark)
    return total


async def purge_all(db: AsyncSession, now: datetime | None = None) -> dict[str, int]:
    """Jalankan ketiga purge + catat satu baris ringkasan di activity log.
    Urutan penting: log dipurge dulu, ringkasan ditulis terakhir (created_at =
    sekarang) sehingga ringkasan tidak ikut terhapus. Commit ringkasan di sini;
    purge batch sudah commit per batch di jalurnya masing-masing."""
    purged = {
        "activity_logs": await purge_activity_logs(db, now),
        "jobs": await purge_jobs(db, now),
        "backups": await purge_backups(db, now),
        "sensitive_results_scrubbed": await scrub_sensitive_job_results(db, now),
    }
    await activity_log_repo.log_activity(
        db, action="housekeeping.purge", entity_type="housekeeping", success=True,
        after={"purged": purged, "total": sum(purged.values())},
    )
    await db.commit()
    return purged
