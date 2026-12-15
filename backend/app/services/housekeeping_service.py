"""Housekeeping terjadwal: purge baris yang sudah melewati retensi.

Yang SUDAH jalan sebelum file ini ada: purge data graph (traffic/signal) tiap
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
- Bukan job queue: seperti purge graph, housekeeping tidak menyentuh device,
  jadi scheduler APScheduler memanggilnya langsung (lihat schedules.py).
"""

from datetime import UTC, datetime, timedelta

from sqlalchemy import Text, and_, cast, delete, exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only
from sqlalchemy.orm.exc import StaleDataError

from app.drivers.errors import redact_secrets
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

# Petunjuk teks saringan scrub payload: payload yang mungkin
# memuat kunci rahasia. "pass" menutupi password/passphrase/
# passwd/user_pass sekaligus (putaran 137 D3: petunjuk lama
# password/passphrase melewatkan payload ber-passwd saja sehingga
# scrub permanen tidak pernah memprosesnya). Saringan hanya
# penyempit; scrub_payload_secrets yang memutuskan nilai mana
# yang benar-benar rahasia.
SECRET_HINTS = ("pass", "preshared", "psk", "secret", "key",
                "community", "pin", "token",
                # Kunci rahasia terstruktur tanpa potongan di atas
                # (putaran 191 D2): payload berkunci credential/
                # authorization/bearer/cookie/pwd/otp saja tidak
                # memuat satu pun petunjuk lama, sehingga scrub
                # permanen tidak pernah memprosesnya dan rahasianya
                # bertahan sampai purge 180 hari walau sensor
                # jalur baca mengenalinya.
                "credential", "authorization", "bearer", "cookie",
                "pwd", "otp",
                # Bentuk teredaksi tanpa kata kunci rahasia
                # (putaran 224 C1): saringan ini juga memilih
                # baris loop redaksi teks permanen, dan bentuk
                # userinfo URL (://), token community baris
                # snmp-server host, nilai auth/priv
                # beralgoritme, dan session=<nilai> tidak memuat
                # satu pun petunjuk di atas — barisnya tidak
                # pernah diproses scrub walau redact_secrets
                # mengenalinya.
                "auth", "priv", "session", "snmp-server", "://",
                # checkcode/check_code/check-code adalah bagian
                # kunci rahasia _SECRET_KEY_PARTS tanpa potongan
                # petunjuk mana pun di atas (putaran 293):
                # payload/error/result yang hanya memuat kunci
                # itu tidak pernah masuk scrub permanen walau
                # jalur baca mengenalinya sebagai rahasia.
                "checkcode", "check_code", "check-code",
                # Bentuk ber-spasi check code (396 D1): "check"
                # polos menutup spasi/tab berapa pun, cermin
                # pemicu _REDACT_TRIGGERS.
                "check",
                # Bentuk securityname Huawei (putaran 317 C1):
                # `params securityname <community>` dan
                # `security-name [cipher] <nilai>` diredaksi
                # redact_secrets sejak 311 D1, tetapi
                # "securityname" tidak memuat petunjuk di atas
                # (bukan secret/auth/key), jadi baris yang
                # satu-satunya penanda rahasianya bentuk itu
                # tidak pernah terpilih scrub permanen dan
                # community-nya bertahan sampai purge 180 hari.
                # "security" polos (putaran 402 D1, pola "check"
                # 396 D1) menutup semua pemisahnya sekaligus,
                # termasuk bentuk ber-spasi "security name"
                # yang petunjuk securityname/-/_ lewatkan;
                # saringan hanya penyempit, scrub/redaksi yang
                # memutuskan nilai mana yang benar-benar rahasia.
                "security",
                # Label Indonesia kata sandi (577 D1):
                # redact_secrets dan sensor terstruktur
                # mengenalnya, tetapi "sandi" tidak memuat
                # petunjuk di atas sehingga baris lamanya
                # tidak pernah terpilih scrub permanen.
                "sandi")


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
    cursor = None
    swept = False
    while True:
        # Kursor id (putaran 325 B325-2): bentuk subquery tanpa
        # kursor memindai ulang awalan yang cocok pada tiap
        # batch dan melintasi entri mati batch sebelumnya;
        # kursor membuat batch berikutnya mulai sesudah id
        # terakhir. Sapuan ulang sekali sesudah kursor habis
        # menangkap baris yang disisipkan di belakang kursor
        # (atau yang baru memenuhi conds) selama purge berjalan.
        stmt_ids = select(model.id).where(*conds)
        if cursor is not None:
            stmt_ids = stmt_ids.where(model.id > cursor)
        ids = (await db.execute(
            stmt_ids.order_by(model.id).limit(BATCH))).scalars().all()
        if not ids:
            if cursor is not None and not swept:
                cursor = None
                swept = True
                continue
            return total
        stmt = delete(model).where(model.id.in_(ids), *(outer_conds or []))
        result = await db.execute(stmt)
        removed = result.rowcount or 0
        total += removed
        await db.commit()
        cursor = ids[-1]
        if len(ids) < BATCH:
            if not swept:
                cursor = None
                swept = True
                continue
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
    Job pending/running TIDAK PERNAH dihapus (menghapusnya merusak queue).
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


def _parse_scrub_watermark(value: object,
                           now: datetime | None = None) -> datetime | None:
    """Watermark dari nilai Setting; bentuk tak dikenal = None (pindai penuh).

    Watermark sesudah sekarang juga rusak (putaran 200 C2):
    jendela scrub-nya melompati semua baris yang selesai sebelum
    masa depan itu, jadi isi sensitif tidak di-scrub sampai masa
    depan tersebut lewat. Pindai penuh memperbaikinya dan
    watermark ditulis ulang sah sesudah jalan tuntas."""
    if not isinstance(value, dict):
        return None
    raw = value.get("finished_before")
    if not isinstance(raw, str):
        return None
    try:
        parsed = datetime.fromisoformat(raw)
        if parsed.tzinfo is None:
            return None
        parsed = parsed.astimezone(UTC)
    except (ValueError, OverflowError):
        # Cap ekstrem ber-offset (tahun 0001/9999) sah ISO tetapi
        # konversi UTC-nya keluar rentang datetime: watermark
        # rusak yang sama dengan bentuk tak dikenal, jatuh ke
        # pindai penuh, bukan menggagalkan scrub per jam sebelum
        # memindai apa pun (putaran 464).
        return None
    if parsed > (now or datetime.now(UTC)):
        return None
    return parsed


def _scrub_lower_bound(watermark: datetime | None) -> datetime | None:
    """Batas bawah finished_at jendela scrub; None = tanpa batas (pindai penuh)."""
    if watermark is None:
        return None
    return watermark - SCRUB_WINDOW_OVERLAP


async def _load_scrub_watermark(db: AsyncSession,
                                now: datetime | None = None) -> datetime | None:
    from app.models.setting import Setting

    row = await db.get(Setting, SCRUB_WATERMARK_KEY)
    return _parse_scrub_watermark(row.value if row is not None else None,
                                  now=now)


async def _store_scrub_watermark(db: AsyncSession, cutoff: datetime,
                                 previous: datetime | None) -> None:
    """Majukan watermark ke cutoff jalan ini (monoton: tidak pernah mundur).

    Nilai DB dibaca ulang di bawah kunci baris saat menyimpan
    (putaran 263 C5): scrub per jam dan scrub di dalam purge
    harian adalah dua job scheduler berbeda yang bisa
    tumpang tindih, dan `previous` milik jalan yang dimuat di
    awal jalannya tidak melihat watermark lebih baru yang
    disimpan jalan lain di antaranya — upsert tanpa baca
    ulang memundurkan watermark dan mengulang pemindaian
    jendela yang sudah tuntas. Kunci baris menyerialkan dua
    penyimpanan yang bersamaan."""
    from sqlalchemy.dialects.postgresql import insert as pg_insert

    from app.models.setting import Setting

    row = (await db.execute(
        select(Setting).where(Setting.key == SCRUB_WATERMARK_KEY)
        .with_for_update())).scalar_one_or_none()
    current = _parse_scrub_watermark(
        row.value if row is not None else None)
    candidates = [c for c in (previous, current, cutoff)
                  if c is not None]
    target = max(candidates)
    stmt = pg_insert(Setting).values(
        key=SCRUB_WATERMARK_KEY,
        value={"finished_before": target.isoformat()})
    stmt = stmt.on_conflict_do_update(
        index_elements=[Setting.key],
        # updated_at eksplisit, pola setting_repo putaran 362:
        # onupdate ORM tidak berlaku untuk klausa DO UPDATE.
        set_={"value": {"finished_before": target.isoformat()},
              "updated_at": datetime.now(UTC)})
    await db.execute(stmt)
    await db.commit()


def _redact_terminal_job_text(job) -> bool:
    """Redaksi permanen teks bebas job terminal (putaran 221 C1).

    Cermin permanen pertahanan jalur baca redact_job: jalur baca
    meredaksi error_message dan kunci teks mentah result untuk
    semua pembaca karena baris warisan bisa memuat rahasia,
    tetapi salinan mentahnya bertahan 180 hari di DB dan backup
    bila scrub permanen tidak ikut menyentuhnya. Kunci
    output/running_config diagnostik sengaja tidak disentuh di
    sini: kunci sensitifnya sudah dikosongkan loop pertama dan
    tampilan config utuh manager adalah keputusan pemilik.
    """
    changed = False
    if isinstance(job.error_message, str) and job.error_message:
        redacted = redact_secrets(job.error_message)
        if redacted != job.error_message:
            job.error_message = redacted
            changed = True
    if isinstance(job.result, dict):
        # Redaksi rekursif satu definisi dengan titik tulis
        # mark_success dan jalur baca redact_job (putaran 278
        # D1): bentuk lama hanya menutup kunci tingkat atas yang
        # dikenal, jadi rahasia bersarang warisan
        # (steps[].command, nested.password) bertahan mentah
        # 180 hari di DB/backup walau jalur baca menutupnya.
        # output/running_config job sensitif dipertahankan
        # definisi itu di sini; loop pertama scrub sudah
        # mengosongkannya sesudah 1 jam.
        from app.repositories import job_repo

        redacted = job_repo._redact_result_value(
            job.result, getattr(job, "job_type", None))
        if redacted != job.result:
            job.result = redacted
            changed = True
    return changed


# Batas kegagalan stale berurutan per loop scrub (putaran 295):
# tiap StaleDataError berarti sekurang-kurangnya satu baris batch
# dihapus purge bersamaan, jadi batch berikutnya menyusut dan
# loop maju; batas ini hanya menghentikan loop yang stale tanpa
# henti karena sebab lain, dengan kegagalan jujur (watermark
# tidak maju, jalan berikutnya memindai ulang jendelanya).
SCRUB_STALE_LIMIT = 10


async def _scrub_commit(db: AsyncSession) -> bool:
    """Commit satu batch scrub; False bila batch stale (putaran 295).

    Scrub per jam dan purge harian adalah job scheduler berbeda
    yang bisa tumpang tindih, dan baris terminal warisan
    ber-finished_at NULL masuk kedua himpunan sekaligus (cabang
    NULL jendela scrub dan cabang updated_at purge_jobs).
    Purge yang menghapus baris di antara SELECT batch scrub
    dan commit-nya membuat UPDATE ORM mengenai 0 baris:
    StaleDataError membatalkan seluruh jalan scrub, watermark
    tidak maju, dan rahasia baris lain menunggu jalan
    berikutnya (B294-5). Di sini batch stale di-rollback dan
    pemanggil memilih ulang batch-nya; baris yang terhapus
    tidak lagi terpilih, jadi loop tetap maju."""
    try:
        await db.commit()
    except StaleDataError:
        await db.rollback()
        return False
    return True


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
    watermark = await _load_scrub_watermark(db, now=now)
    lower = _scrub_lower_bound(watermark)
    # Baris terminal ber-finished_at NULL (baris lama/rusak, diakui
    # purge_jobs lewat cabang updated_at) tidak pernah memenuhi
    # finished_at < cutoff dan rahasianya bertahan sampai purge 180
    # hari. Cabang NULL memakai updated_at sebagai cap terminalnya.
    # Cap terminal jauh di masa depan ikut berumur (putaran
    # 427): finished_at/updated_at sesudah sekarang (jam
    # melompat mundur sesudah job selesai, suntingan manual)
    # tidak pernah memenuhi batas cutoff sampai masa depannya
    # ditambah jendela scrub lewat, jadi rahasia bertahan jauh
    # melewati janji 1 jam mengikuti jauhnya cap — kelas yang
    # sama dengan watermark masa depan (200 C2). Toleransi satu
    # jendela scrub menjaga selisih jam kecil: job yang baru
    # selesai ber-cap beberapa menit di depan tetap menunggu
    # jendelanya.
    future_bound = now + timedelta(hours=SENSITIVE_SCRUB_AFTER_HOURS)
    aged = or_(Job.finished_at < cutoff,
               Job.finished_at > future_bound,
               and_(Job.finished_at.is_(None),
                    or_(Job.updated_at < cutoff,
                        Job.updated_at > future_bound)))
    # Cabang NULL pada jendela TANPA batas bawah (putaran 104 C2):
    # baris warisan ber-finished_at NULL punya updated_at jauh di
    # belakang watermark produksi yang sudah monoton, jadi syarat
    # updated_at > lower mengecualikannya selamanya dan perbaikan
    # cabang aged di atas tidak pernah mencapainya. Biaya cabang
    # tanpa batas ini padam sendiri: baris NULL terminal hanya
    # warisan, dan sesudah ter-scrub keduanya tersaring keluar oleh
    # has_key/penanda sensitive_scrubbed.
    window = [or_(Job.finished_at > lower,
                  Job.finished_at.is_(None))] if lower is not None else []
    total = 0
    stale = 0
    while True:
        # Saring di SQL hanya baris yang masih memuat kunci sensitif:
        # tanpa saringan ini batch pertama berisi baris yang sudah
        # di-scrub, changed == 0 menghentikan loop, dan job yang lebih
        # baru dari satu batch tidak pernah di-scrub (R9-2).
        rows = list((await db.execute(
            # load_only per loop (putaran 273 E): batch 20.000
            # entitas Job penuh ikut men-detoast JSONB yang tidak
            # dibaca loop ini (payload di sini; result berisi
            # running_config megabita di loop payload), padahal
            # tiap loop hanya membaca/menulis satu-dua kolom.
            select(Job).options(load_only(Job.result)).where(
                Job.status.in_(("success", "failed", "cancelled")),
                aged,
                *window,
                Job.result.is_not(None),
                # Result bukan objek dinormalkan untuk SEMUA tipe
                # (putaran 107 C4): baris racun tipe non-sensitif
                # sebelumnya tidak pernah masuk saringan has_key
                # dan mematahkan jalur baca JobOut sampai purge.
                or_(
                    and_(Job.job_type.in_(SENSITIVE_JOB_TYPES),
                         or_(*(Job.result.has_key(k)
                               for k in SENSITIVE_RESULT_KEYS))),
                    func.jsonb_typeof(Job.result) != "object",
                ),
            ).order_by(Job.id).limit(BATCH)
        )).scalars())
        changed = 0
        for job in rows:
            if not isinstance(job.result, dict):
                # Result bukan objek (baris korup: has_key JSONB pada
                # array berisi nama kunci sensitif menjawab True,
                # lalu dict(...) meledak TypeError dan mewedgekan
                # scrub permanen — putaran 104 C3). Isi korup job
                # terminal >1 jam tidak bisa dipakai UI; ganti
                # penanda scrub supaya baris ini tidak menabrak
                # jalan berikutnya.
                job.result = {"sensitive_scrubbed": True}
                changed += 1
                continue
            result = dict(job.result)
            if any(k in result for k in SENSITIVE_RESULT_KEYS):
                for k in SENSITIVE_RESULT_KEYS:
                    result.pop(k, None)
                result["sensitive_scrubbed"] = True
                job.result = result
                changed += 1
        if changed:
            if not await _scrub_commit(db):
                # Batch stale: baris batch ini dihapus purge
                # bersamaan; pilih ulang batch tanpa baris itu
                # (putaran 295). Batas stale berurutan menjaga
                # loop dari sebab stale lain yang tidak maju.
                stale += 1
                if stale > SCRUB_STALE_LIMIT:
                    raise StaleDataError(
                        "scrub batch stale berulang; jalan "
                        "berikutnya memindai ulang jendelanya")
                continue
            stale = 0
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
        payload_text.ilike(f"%{hint}%") for hint in SECRET_HINTS))
    stale = 0
    while True:
        rows = list((await db.execute(
            select(Job).options(load_only(Job.payload)).where(
                Job.status.in_(("success", "failed", "cancelled")),
                aged,
                *window,
                Job.payload.is_not(None),
                ~Job.payload.has_key("sensitive_scrubbed"),
                # Payload bukan objek tanpa kata petunjuk rahasia
                # ikut dinormalkan (putaran 107 C4): saringan teks
                # saja membiarkannya mematahkan JobOut sampai purge.
                or_(secret_hint,
                    func.jsonb_typeof(Job.payload) != "object"),
            ).order_by(Job.id).limit(BATCH)
        )).scalars())
        processed = 0
        scrubbed = 0
        for job in rows:
            payload = scrub_payload_secrets(job.payload)
            if payload is None:
                continue
            if not isinstance(payload, dict):
                # Payload bukan objek (list/string korup yang lolos
                # saringan secret_hint): penugasan penanda di bawah
                # meledak TypeError, watermark tidak maju, dan jalan
                # per jam berikutnya menabrak baris yang sama —
                # scrub macet permanen (putaran 104 C3). Job
                # terminal >1 jam tidak membutuhkan payload-nya
                # lagi; ganti penanda scrub saja.
                job.payload = {"sensitive_scrubbed": True}
                scrubbed += 1
                processed += 1
                continue
            if payload != job.payload:
                scrubbed += 1
            payload["sensitive_scrubbed"] = True
            job.payload = payload
            processed += 1
        if processed:
            if not await _scrub_commit(db):
                stale += 1
                if stale > SCRUB_STALE_LIMIT:
                    raise StaleDataError(
                        "scrub batch stale berulang; jalan "
                        "berikutnya memindai ulang jendelanya")
                continue
            stale = 0
            total += scrubbed
        if len(rows) < BATCH or processed == 0:
            break
    # Normalisasi baris racun non-objek untuk SEMUA tipe job
    # (putaran 107 C4): kedua loop di atas hanya menormalkan
    # non-objek yang lolos saringan tipe sensitif/petunjuk rahasia,
    # jadi result list pada job sync atau payload string tanpa kata
    # petunjuk bertahan sampai purge 180 hari dan mematahkan jalur
    # baca JobOut. Saringan jsonb_typeof membuat lintasan ini
    # padam sendiri sesudah baris dinormalkan.
    stale = 0
    while True:
        rows = list((await db.execute(
            select(Job).options(
                load_only(Job.payload, Job.result)).where(
                Job.status.in_(("success", "failed", "cancelled")),
                aged,
                *window,
                or_(
                    func.jsonb_typeof(Job.payload) != "object",
                    and_(Job.result.is_not(None),
                         func.jsonb_typeof(Job.result) != "object"),
                ),
            ).order_by(Job.id).limit(BATCH)
        )).scalars())
        changed = 0
        for job in rows:
            if not isinstance(job.payload, dict):
                job.payload = {"sensitive_scrubbed": True}
                changed += 1
            if job.result is not None and not isinstance(job.result, dict):
                job.result = {"sensitive_scrubbed": True}
                changed += 1
        if changed:
            if not await _scrub_commit(db):
                # Batch stale: baris batch ini dihapus purge
                # bersamaan; pilih ulang batch tanpa baris itu
                # (putaran 295). Batas stale berurutan menjaga
                # loop dari sebab stale lain yang tidak maju.
                stale += 1
                if stale > SCRUB_STALE_LIMIT:
                    raise StaleDataError(
                        "scrub batch stale berulang; jalan "
                        "berikutnya memindai ulang jendelanya")
                continue
            stale = 0
            total += changed
        if len(rows) < BATCH or changed == 0:
            break
    # Redaksi permanen teks bebas (putaran 221 C1): error_message
    # dan kunci teks mentah result diredaksi jalur baca untuk
    # semua pembaca, tetapi salinan mentahnya bertahan 180 hari
    # di DB/backup bila hanya jalur baca yang menutupinya.
    # Saringan petunjuk yang sama dengan payload membatasi
    # pemindaian; baris yang sudah teredaksi tetap cocok dengan
    # petunjuknya ("password <REDACTED>"), jadi lintasan memakai
    # paginasi keyset id dan bukan berhenti pada batch tanpa
    # perubahan (pola R9-2 tidak boleh terulang di sini).
    error_hint = or_(*(
        Job.error_message.ilike(f"%{hint}%") for hint in SECRET_HINTS))
    result_text = cast(Job.result, Text)
    # Tanpa syarat has_key tingkat atas (putaran 278 D1):
    # rahasia bersarang saja (steps[].command, nested.password)
    # tidak memuat satu pun kunci tingkat atas yang dikenal,
    # sehingga barisnya tidak pernah masuk loop redaksi
    # permanen ini. Saringan petunjuk teks tetap penyempitnya;
    # _redact_terminal_job_text yang memutuskan perubahan.
    result_hint = and_(
        Job.result.is_not(None),
        or_(*(result_text.ilike(f"%{hint}%") for hint in SECRET_HINTS)))
    last_id = 0
    stale = 0
    while True:
        rows = list((await db.execute(
            # job_type ikut dimuat (putaran 300):
            # _redact_terminal_job_text membacanya untuk redaksi
            # rekursif, dan kolom tertunda pada sesi async
            # meledak MissingGreenlet saat diakses.
            select(Job).options(load_only(
                Job.error_message, Job.result, Job.job_type)).where(
                Job.status.in_(("success", "failed", "cancelled")),
                aged,
                *window,
                Job.id > last_id,
                or_(error_hint, result_hint),
            ).order_by(Job.id).limit(BATCH)
        )).scalars())
        if not rows:
            break
        batch_start = last_id
        changed = 0
        for job in rows:
            last_id = job.id
            if _redact_terminal_job_text(job):
                changed += 1
        if changed:
            if not await _scrub_commit(db):
                # Rollback membuang redaksi batch ini; keyset
                # kembali ke awal batch supaya baris yang tidak
                # terhapus dinilai ulang, bukan terlewati
                # (putaran 295).
                stale += 1
                if stale > SCRUB_STALE_LIMIT:
                    raise StaleDataError(
                        "scrub batch stale berulang; jalan "
                        "berikutnya memindai ulang jendelanya")
                last_id = batch_start
                continue
            stale = 0
            total += changed
        if len(rows) < BATCH:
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


# Jeda sapuan cleanup ACS sesudah cleanup terminal gagal/batal:
# gangguan NBI panjang tidak boleh melahirkan satu job gagal
# baru per jam per device; sapuan berikutnya mencoba lagi
# sesudah jeda ini lewat.
ACS_CLEANUP_SWEEP_COOLDOWN = timedelta(hours=1)
ACS_CLEANUP_SWEEP_LIMIT = 200


async def sweep_orphan_acs_cleanups(
        db: AsyncSession, now: datetime | None = None) -> int:
    """Antre ulang cleanup device ACS yatim yang gagal terminal.

    Cleanup diantre max_attempts=3 dengan backoff total sekitar
    dua menit; gangguan NBI yang lebih lama menutupnya sebagai
    failed terminal dan sebelumnya tidak ada pemulihan apa pun
    (putaran 299 C8): device yatim bertahan di GenieACS dan ONU
    berikutnya yang menerima IP manajemen sama bisa terikat ke
    device lama lewat pencocokan cadangan IP. Baris ONU
    ter-soft-delete mempertahankan genieacs_device_id sampai
    cleanup sukses mengosongkannya, jadi sapuan ini menilai
    baris terhapus ber-device tanpa cleanup aktif dan tanpa
    cleanup terminal yang baru saja selesai (jeda
    ACS_CLEANUP_SWEEP_COOLDOWN). Sukses cleanup lama BUKAN
    bukti device hilang (putaran 301 C3): cleanup yang
    menemukan device dipakai ONU hidup kembali sukses tanpa
    menghapus, dan memperlakukannya sebagai bukti selesai
    meracuni pemulihan selamanya sesudah pemakai itu ikut
    terhapus dan cleanup-nya gagal terminal. Konvergensi
    datang dari handler: sukses hapus/absen mengosongkan
    binding baris asal, jadi baris itu keluar dari himpunan
    sapuan; baris lain ber-device sama diantre sapuan
    berikutnya dan dikosongkan gilirannya. Device yang
    dipakai ONU hidup tidak disentuh: baris hidupnya bukan
    sasaran sapuan, dan handler cleanup sendiri memeriksa
    ulang pemakaian hidup sebelum DELETE. Baris dinilai
    dengan paginasi keyset sampai batas terantre tercapai
    atau baris habis (putaran 301 C4): jendela 800 baris
    pertama yang terblokir tidak lagi membuat orphan
    ber-id lebih besar kelaparan selamanya. Mengembalikan
    jumlah job cleanup yang terantre; commit di sini karena
    pemanggil scheduler tidak memegang transaksi lain.
    """
    if now is None:
        now = datetime.now(UTC)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    from app.models.onu import Onu
    from app.services.job_service import enqueue_acs_cleanups

    by_olt: dict[int, list[tuple[int, str]]] = {}
    seen: set[str] = set()
    last_id = 0
    while len(seen) < ACS_CLEANUP_SWEEP_LIMIT:
        rows = (await db.execute(
            select(Onu.id, Onu.olt_id, Onu.genieacs_device_id).where(
                Onu.deleted_at.is_not(None),
                Onu.genieacs_device_id.is_not(None),
                Onu.genieacs_device_id != "",
                Onu.id > last_id,
            ).order_by(Onu.id)
            .limit(ACS_CLEANUP_SWEEP_LIMIT * 4))).all()
        if not rows:
            break
        last_id = rows[-1][0]
        devices = list(dict.fromkeys(
            device for _id, _olt, device in rows))
        # Saringan SQL mencerminkan persis penilaian di bawah
        # (putaran 453 E): hanya cleanup aktif dan cleanup
        # non-sukses yang selesai di dalam jendela jeda dua sisi
        # yang memengaruhi keputusan. Tanpa saringan ini seluruh
        # riwayat cleanup device halaman ini (diantre ulang tiap
        # jam selama retensi job 180 hari) ikut terangkut dan
        # diiterasi tiap sapuan walau tidak pernah dinilai.
        # Indeks parsial ix_jobs_cleanup_device INCLUDE
        # (status, finished_at) melayani saringan ini index-only.
        cleanup_jobs = (await db.execute(
            select(Job.payload["cleanup_device_id"].astext, Job.status,
                   Job.finished_at).where(
                Job.job_type == "tr069_delete_device",
                Job.payload["cleanup_device_id"].astext.in_(devices),
                or_(
                    Job.status.in_(("pending", "running")),
                    and_(
                        Job.status != "success",
                        Job.finished_at
                        > now - ACS_CLEANUP_SWEEP_COOLDOWN,
                        Job.finished_at
                        < now + ACS_CLEANUP_SWEEP_COOLDOWN,
                    ),
                ),
            ))).all()
        active: set[str] = set()
        cooling: set[str] = set()
        for device, status, finished_at in cleanup_jobs:
            if status in ("pending", "running"):
                active.add(device)
            elif status != "success" and finished_at is not None:
                finished = finished_at if finished_at.tzinfo is not None\
                    else finished_at.replace(tzinfo=UTC)
                # Jendela dua sisi (putaran 307 C4, pola 203
                # C3): cap finished_at masa depan jauh (jam
                # mundur sesudah cap ditulis, suntingan
                # manual) memenuhi batas bawah pada setiap
                # sapuan sampai masa depan itu ditambah jeda
                # lewat, sehingga cleanup yatim tidak pernah
                # diantre ulang. Cap masa depan dalam satu
                # jeda tetap mendinginkan (kegagalan bisa
                # baru saja tercatat dengan jam bergeser).
                if now - ACS_CLEANUP_SWEEP_COOLDOWN < finished\
                        < now + ACS_CLEANUP_SWEEP_COOLDOWN:
                    cooling.add(device)
        for onu_id, olt_id, device in rows:
            if device in seen or device in active or device in cooling:
                continue
            seen.add(device)
            by_olt.setdefault(olt_id, []).append((onu_id, device))
            if len(seen) >= ACS_CLEANUP_SWEEP_LIMIT:
                break
    queued = 0
    for olt_id, pairs in by_olt.items():
        queued += len(await enqueue_acs_cleanups(
            db, olt_id=olt_id, cleanups=pairs, created_by=None))
    if queued:
        await db.commit()
    return queued
