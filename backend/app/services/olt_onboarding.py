"""Rantai sinkron otomatis satu OLT (PRD 3.1 poin 7 + permintaan pemilik: "tambah OLT,
tunggu, semua data muncul tanpa klik").

Urutan tahap dipakai apa adanya dari job yang SUDAH ADA — tidak ada job_type baru
(nilai enum `job_type` di DB butuh migrasi Alembic, dan itu bukan milik file ini):

    test_connection -> sync_olt_metrics -> sync_speed_profiles -> sync_onu_status
                    -> sync_unconfigured -> (metadata ONU, dihitung dari DB)

Tahap berikutnya hanya diantre kalau tahap sebelumnya `success`; satu tahap `failed`
menghentikan rantai dan alasannya tersimpan supaya frontend bisa menampilkannya.
Retry/backoff milik job queue (`job_repo.mark_failed` + `max_attempts`), ditambah
satu kali antre ulang per tahap oleh rantai bila job tahapnya berakhir `failed`
(job sinkron berkala tidak retry di queue, jadi tanpa antre ulang itu satu
kegagalan sesaat membunuh rantai) — rantai tidak pernah mengulang tanpa batas.

Progres disimpan di satu baris `settings` per OLT (`olt_sync:<id>`, JSONB) — tabel itu
sudah ada, jadi fitur ini TIDAK butuh migrasi.

Tahap terakhir (`onu_metadata`) murni baca DB: metadata zone/ODP/alamat/VLAN berasal dari
`onus.name`/`onus.description` yang sudah diadopsi `sync_olt_metrics` dan diparse
`onu_device_metadata` saat dibaca — tidak ada koneksi tambahan ke device.
"""

import asyncio
import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import SessionLocal
from app.core.exceptions import ConflictError
from app.core.payload_int import BIGINT_MAX
from app.drivers.errors import redacted_error_text
from app.models.job import Job
from app.models.olt import Olt
from app.models.onu import Onu
from app.models.setting import Setting
from app.repositories import olt_repo

log = logging.getLogger("nexfiber.onboarding")

KEY_PREFIX = "olt_sync:"
# Rantai ikut di belakang job yang dipicu user (100), tapi di depan sync periodik (200).
CHAIN_PRIORITY = 150
ACTIVE_STATES = ("pending", "running")
# Rantai tidak boleh menggantung selamanya: bila satu rantai masih aktif setelah
# 2 jam (jauh di atas durasi normal seluruh tahap, termasuk retry job 3x), ia
# ditutup sebagai failed supaya UI berhenti polling dan operator bisa sync-all lagi.
CHAIN_TIMEOUT = timedelta(hours=2)
# Batas waktu satu tick pemajuan (insiden 2026-12-08 03:10 WIB:
# satu instans advance_active_chains menggantung 15+ menit dan
# scheduler melewatkan semua tick berikutnya): advance_chain
# mengunci baris OLT FOR UPDATE tanpa batas waktu, jadi transaksi
# fase tulis job yang menggantung sambil memegang baris OLT
# menghentikan pemajuan semua rantai. Pemajuan per OLT kini
# dibatasi wait_for; pembatalannya me-rollback transaksi tick itu
# (record tidak berubah, enqueue tahap yang belum commit ikut
# batal) dan tick berikutnya mencoba lagi.
CHAIN_KEYS_TIMEOUT_S = 10.0
CHAIN_ADVANCE_TIMEOUT_S = 60.0
# Field yang kalau berubah membuat data lama tidak bisa dipercaya lagi -> sinkron ulang.
RECONNECT_FIELDS = frozenset({
    "host", "cli_port", "cli_protocol", "cli_username", "cli_password",
    "cli_enable_password", "snmp_port", "snmp_version", "snmp_community", "snmp_community_rw",
    # Driver berganti (koreksi model putaran 64): data lama dibaca
    # hook model lain, rantai sinkron yang sama membacanya ulang.
    "vendor", "model",
})

# (key, label, job_type) — job_type None = tahap yang dihitung dari DB, bukan job.
STAGES: tuple[tuple[str, str, str | None], ...] = (
    ("test_connection", "Connection check", "test_connection"),
    ("olt_metrics", "Inventory, optics & health", "sync_olt_metrics"),
    ("speed_profiles", "Speed profiles", "sync_speed_profiles"),
    ("onu_status", "Status ONU", "sync_onu_status"),
    ("onu_unconfigured", "Unregistered ONUs", "sync_unconfigured"),
    ("onu_metadata", "Metadata ONU (zone/ODP/VLAN)", None),
)


def _strict_count(value: object) -> int | None:
    """Hitungan tampilan tahap yang sah, atau None (tidak terbaca).

    Count hanya ditulis handler sebagai int hasil len()/hitungan
    baris. Nilai lain dari result job warisan/korup (teks, float,
    bool, negatif, raksasa) bukan angka yang boleh ditampilkan
    atau disimpan ke record rantai: bentuk lama mengembalikan
    result.get("found") apa adanya sehingga count berstring
    membuat _load berikutnya menolak seluruh record rantai, dan
    penjumlahan field berstring meledak TypeError yang mewedgekan
    pemajuan rantai sampai timeout 2 jam (putaran 146 C1). Batas
    1 juta jauh di atas hitungan ONU per OLT mana pun."""
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if 0 <= value <= 1_000_000 else None


def _count(stage_key: str, result: dict | None) -> int | None:
    """Angka yang pantas ditampilkan per tahap, diambil dari result job apa adanya.

    Result bukan objek (baris korup) dan field count korup adalah
    "tidak terbaca" (None), bukan ledakan dan bukan angka karangan.
    Field absen/None menyumbang 0 pada tahap penjumlahan seperti
    sebelumnya; field yang ADA tetapi korup membuat seluruh
    hitungan tidak terbaca, bukan jumlah parsial yang mengarang
    angka lebih kecil."""
    if not isinstance(result, dict) or not result:
        return None
    if stage_key in ("olt_metrics", "onu_status"):
        fields = ("onus_added", "onus_updated")\
            if stage_key == "olt_metrics"\
            else ("changed", "unchanged_online")
        total = 0
        for field in fields:
            raw = result.get(field)
            if raw is None:
                continue
            number = _strict_count(raw)
            if number is None:
                return None
            total += number
        return total
    if stage_key == "onu_unconfigured":
        return _strict_count(result.get("found"))
    if stage_key == "speed_profiles":
        for field in ("found", "added", "profiles"):
            number = _strict_count(result.get(field))
            if number is not None:
                return number
    return None


def _blank(now: datetime, trigger: str, created_by: int | None = None) -> dict:
    return {
        "run_started_at": now.isoformat(),
        "trigger": trigger,
        "created_by": created_by,
        "state": "pending",
        "updated_at": now.isoformat(),
        "stages": [
            {"key": key, "label": label, "job_type": job_type, "status": "pending",
             "job_id": None, "started_at": None, "finished_at": None,
             "error": None, "count": None}
            for key, label, job_type in STAGES
        ],
    }


async def _chain_xact_lock(db: AsyncSession, olt_id: int) -> None:
    """Serialkan mutasi record rantai satu OLT antartransaksi.

    Record rantai adalah satu baris settings yang dibaca-ubah-
    tulis tanpa kunci: tick scheduler yang memajukan rantai lama
    bisa menimpa record rantai BARU yang baru disimpan
    start_chain (klik sinkron ulang operator tepat saat rantai
    lama selesai), dan dua pemimpin scheduler pada jendela
    verifikasi kepemimpinan bisa memajukan rantai yang sama
    bersamaan. Kunci advisory level transaksi per OLT membuat
    baca-ubah-tulis record atomik; kunci lepas saat transaksi
    pemanggil commit/rollback.

    Urutan kunci tunggal OLT -> rantai: pemanggil jalur API
    (hapus/nonaktifkan/reconnect) sudah memegang kunci baris OLT
    sebelum cancel_chain, dan jalur tick/start mengambil kunci
    baris OLT lebih dulu sebelum kunci ini, jadi tidak ada
    inversi urutan yang membuka deadlock. Sesi non-Postgres
    (fake tes) melewatinya seperti kunci advisory lain.
    """
    bind = getattr(db, "bind", None)
    dialect = getattr(bind, "dialect", None)
    if getattr(dialect, "name", None) != "postgresql":
        return
    from sqlalchemy import text

    await db.execute(
        text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
        {"key": f"nexfiber:olt-sync-chain:{olt_id}"},
    )


async def _load(db: AsyncSession, olt_id: int) -> dict | None:
    row = await db.get(Setting, f"{KEY_PREFIX}{olt_id}")
    return parse_chain_record(row.value if row is not None else None)


def parse_chain_record(value: object) -> dict | None:
    """Record rantai dari nilai settings mentah, atau None.

    Satu definisi validasi untuk _load dan jalur sync-status
    yang membawa nilai settings-nya di statement identitas OLT
    (putaran 528): record yang sama tidak dinilai dua cara."""
    if not isinstance(value, dict):
        # Baris tidak ada atau nilainya rusak (bukan dict hasil
        # suntingan manual/korupsi): tidak ada record yang bisa
        # dipercaya. Bentuk lama dict(row.value) meledak ValueError
        # pada nilai list/string, membuat sync-status 500 dan tick
        # pemajuan rantai macet di OLT ini (putaran 109).
        return None
    record = dict(value)
    stages = record.get("stages")
    if record.get("state") not in _CHAIN_STATES\
            or not isinstance(stages, list) or not stages\
            or not all(_stage_shape_ok(stage) for stage in stages)\
            or len({stage["key"] for stage in stages}) != len(stages):
        # Dict ber-bentuk rusak sama tidak terpakainya: pemakai
        # record mengindeks state/stages dan field tahap
        # (label/job_id/started_at/...) langsung, jadi tahap
        # tanpa field itu atau ber-job_id bukan int lolos cek
        # lama lalu meledakkan status_payload (sync-status 500)
        # dan memajukan rantai (KeyError/DataError tiap tick
        # sampai timeout 2 jam, atau selamanya bila cap
        # run_started_at ikut rusak). Record rusak = tidak ada
        # record: status tampil pending kosong dan start_chain
        # bisa memulai rantai segar (putaran 131 C1).
        return None
    created_by = record.get("created_by")
    if created_by is not None and (isinstance(created_by, bool)
                                   or not isinstance(created_by, int)
                                   or not 1 <= created_by <= BIGINT_MAX):
        # created_by hanya atribusi enqueue tahap: nilai rusak
        # dinormalkan ke None, bukan membuang progres rantai
        # atau meledakkan enqueue tiap tick. Batas bigint sama
        # dengan job_id tahap: id raksasa/negatif lolos cek int
        # lama lalu meledakkan flush FK job tiap tick
        # (putaran 151).
        record["created_by"] = None
    # trigger/updated_at hanya tampil di status_payload: bentuk
    # rusak dinormalkan ke None seperti created_by, bukan
    # meledakkan OltSyncStatus menjadi 422 pada polling
    # sync-status (putaran 151).
    if not isinstance(record.get("trigger"), str):
        record["trigger"] = None
    updated_at = record.get("updated_at")
    if updated_at is not None:
        try:
            datetime.fromisoformat(updated_at)
        except (TypeError, ValueError):
            record["updated_at"] = None
    return record


_CHAIN_STATES = ("pending", "running", "success", "failed")
_STAGE_STATUSES = ("pending", "running", "success", "failed", "skipped")
_STAGE_JOB_TYPES = {key: job_type for key, _label, job_type in STAGES}


def _stage_shape_ok(stage: object) -> bool:
    """Satu tahap record sah: semua field yang diindeks pemakai
    record ada dan bertipe benar (cermin _blank)."""
    if not isinstance(stage, dict):
        return False
    key = stage.get("key")
    # Kunci tahap bukan teks (daftar/objek JSONB korup) diperiksa
    # tipenya dulu: `in` pada dict _STAGE_JOB_TYPES melempar
    # TypeError unhashable, sehingga record korup yang seharusnya
    # dijawab _load sebagai tidak ada record malah meledakkan
    # sync-status 500 dan tick pemajuan tiap 5 detik (putaran 145).
    if not isinstance(key, str) or key not in _STAGE_JOB_TYPES\
            or "job_type" not in stage\
            or stage.get("job_type") != _STAGE_JOB_TYPES[key]\
            or stage.get("status") not in _STAGE_STATUSES\
            or not isinstance(stage.get("label"), str):
        return False
    job_id = stage.get("job_id")
    if job_id is not None and (isinstance(job_id, bool)
                               or not isinstance(job_id, int)
                               or not 1 <= job_id <= BIGINT_MAX):
        # job_id di luar rentang bigint meledakkan db.get di
        # pemajuan rantai tiap tick sampai timeout 2 jam;
        # record seperti itu tidak terpakai sejak awal (146 C1).
        return False
    count = stage.get("count")
    if count is not None and (isinstance(count, bool)
                              or not isinstance(count, int)
                              or not 0 <= count <= 1_000_000):
        # Rentang sama dengan sanitasi _count: hitungan negatif
        # atau raksasa dari suntingan manual bukan angka yang
        # boleh tampil sebagai progres tahap (putaran 151).
        return False
    # Kehadiran kunci wajib: status_payload mengindeks field
    # ini langsung, jadi kunci absen sama meledakkannya dengan
    # tipe salah.
    if not all(field in stage
               and (stage[field] is None
                    or isinstance(stage[field], str))
               for field in ("started_at", "finished_at", "error"))\
            or "job_id" not in stage or "count" not in stage:
        return False
    # Cap tahap wajib ter-parse sebagai datetime: teks bebas
    # lolos cek str lama lalu meledakkan OltSyncStatus menjadi
    # 422 pada GET sync-status yang dipolling tiap 3 detik,
    # bukan status pending jujur dari record tak terpakai
    # (putaran 151).
    for field in ("started_at", "finished_at"):
        value = stage[field]
        if value is None:
            continue
        try:
            datetime.fromisoformat(value)
        except ValueError:
            return False
    # Flag antre-ulang satu kali per tahap (retried/
    # inventory_retried/full_retried) dinilai truthiness-nya
    # oleh _advance_one: nilai bukan bool dari suntingan
    # manual ("false" teks, 1) membalik putusan antre ulang
    # tanpa jejak — tahap gagal sesaat langsung mengakhiri
    # rantai, atau sebaliknya. Flag absen sah (tahap segar
    # _blank tidak membawanya); flag hadir wajib bool
    # (putaran 283).
    for field in ("retried", "inventory_retried", "full_retried"):
        if field in stage and not isinstance(stage[field], bool):
            return False
    return True


async def _save(db: AsyncSession, olt_id: int, record: dict) -> None:
    record["updated_at"] = datetime.now(UTC).isoformat()
    stmt = insert(Setting).values(
        key=f"{KEY_PREFIX}{olt_id}", value=record,
        description="Progres rantai sinkron otomatis OLT",
    )
    await db.execute(stmt.on_conflict_do_update(
        index_elements=[Setting.key],
        set_={"value": record, "updated_at": datetime.now(UTC)},
    ))


async def _existing_job_id(db: AsyncSession, olt_id: int, job_type: str) -> int | None:
    return await db.scalar(
        select(Job.id).where(Job.olt_id == olt_id, Job.job_type == job_type,
                             Job.status.in_(ACTIVE_STATES)).order_by(Job.id.desc()).limit(1)
    )


async def _adoptable(db: AsyncSession, stage: dict, job_id: int) -> bool:
    """Job aktif ini boleh menjadi pemenuh tahap?

    Tahap metrik hanya terikat pada job berpayload penuh: job
    metrik ringan melewati inventaris CLI, jadi mengadopsinya
    membuat tahap "Inventaris" sukses tanpa inventaris terbaca
    (putaran 92). Tahap lain mengadopsi job sejenis apa adanya.
    Job yang hilang di antara dua bacaan tidak diadopsi; tick
    berikutnya mengantre job penuh begitu tidak ada lagi job
    aktif."""
    if stage["job_type"] != "sync_olt_metrics":
        return True
    # Hanya payload yang dinilai (penanda full); db.get entitas
    # penuh ikut menarik result JSONB dan kolom klaim tiap tick
    # rantai hanya untuk dibuang (putaran 597). Job hilang
    # menjawab None sama seperti sebelumnya.
    payload = await db.scalar(
        select(Job.payload).where(Job.id == job_id))
    return isinstance(payload, dict) and payload.get("full") is True


async def _enqueue_stage(db: AsyncSession, olt_id: int, stage: dict,
                         created_by: int | None) -> bool:
    """Antre job satu tahap. Kalau job sejenis untuk OLT ini masih pending/running, pakai
    job itu dan jangan bikin kedua — itu yang membuat rantai idempoten saat dipanggil
    dobel. (`test_connection` dan `sync_speed_profiles` TIDAK tercakup partial unique
    index `uq_jobs_sync_pending_per_olt`, jadi pemeriksaannya harus di sini.)

    Mengembalikan False bila tahap metrik harus menunggu: job
    metrik non-penuh masih aktif dan indeks unik parsial melarang
    job metrik kedua, jadi tahap tetap pending tanpa job sampai
    job ringan itu selesai, lalu tick berikutnya mengantre job
    penuhnya. True berarti tahap terikat pada satu job dan
    berstatus running.
    """
    from app.services import job_service

    existing = await _existing_job_id(db, olt_id, stage["job_type"])
    if existing is not None:
        if not await _adoptable(db, stage, existing):
            return False
        stage["job_id"] = existing
    else:
        try:
            job = await job_service.enqueue(
                db, stage["job_type"], olt_id=olt_id, priority=CHAIN_PRIORITY,
                created_by=created_by,
                # Tahap metrik onboarding selalu inventaris penuh.
                payload={"full": True} if stage["job_type"] == "sync_olt_metrics" else None,
            )
            stage["job_id"] = job.id
        except ConflictError:
            existing = await _existing_job_id(db, olt_id, stage["job_type"])
            if existing is None:
                # Konflik tanpa job aktif bukan "job sejenis sedang
                # jalan" (mis. OLT dinonaktifkan di tengah pemajuan:
                # enqueue menolak OLT nonaktif). Menandai tahap
                # running berjob_id kosong membuat _advance_one
                # mengantre ulang tanpa akhir dan tick scheduler
                # berputar di rantai ini selamanya (putaran 89).
                # Lempar ulang: pemanggil membatalkan rantai jujur.
                raise
            if not await _adoptable(db, stage, existing):
                # Job yang memenangkan balapan adalah job metrik
                # ringan scheduler: tunggu dia selesai, jangan
                # adopsi sebagai pemenuh inventaris.
                return False
            stage["job_id"] = existing
    stage["status"] = "running"
    stage["started_at"] = datetime.now(UTC).isoformat()
    return True


async def load_chain(db: AsyncSession, olt_id: int) -> dict | None:
    """Baca record rantai tanpa memajukannya (jalur GET murni baca).

    Pemajuan rantai hanya dari tick worker (advance_active_chains tiap
    5 detik di worker/schedules.py), bukan dari permintaan HTTP.
    """
    return await _load(db, olt_id)


async def start_chain(db: AsyncSession, olt_id: int, *, trigger: str,
                      created_by: int | None = None) -> dict:
    """Mulai (atau lanjutkan) rantai untuk satu OLT. Idempoten: panggilan kedua saat
    rantai masih jalan tidak membuat job baru, hanya mengembalikan progres yang ada.
    Caller yang commit.
    """
    # Urutan kunci OLT -> rantai (lihat _chain_xact_lock): kunci
    # baris OLT dulu supaya baca-ubah-tulis record di bawah tidak
    # balapan dengan start_chain/cancel_chain transaksi lain.
    olt = await olt_repo.lock_olt(db, olt_id, state_only=True)
    await _chain_xact_lock(db, olt_id)
    record = await _load(db, olt_id)
    if record and record.get("state") in ACTIVE_STATES:
        return record
    if olt is None or olt.deleted_at is not None or not olt.is_active:
        raise ConflictError(f"OLT {olt_id} is inactive; the sync chain cannot be started")
    record = _blank(datetime.now(UTC), trigger, created_by)
    record["state"] = "running"
    await _enqueue_stage(db, olt_id, record["stages"][0], created_by)
    await _save(db, olt_id, record)
    return record


async def _metadata_count(db: AsyncSession, olt_id: int) -> int:
    """ONU yang punya teks metadata device (name/description) — sumber zone/ODP/alamat."""
    return await db.scalar(
        select(func.count(Onu.id)).where(
            Onu.olt_id == olt_id, Onu.deleted_at.is_(None),
            or_(Onu.name.isnot(None), Onu.description.isnot(None)),
        )
    ) or 0


async def _advance_one(db: AsyncSession, olt_id: int, record: dict) -> bool:
    """Satu langkah maju. True kalau record berubah dan perlu disimpan."""
    mutated = False
    for stage in record["stages"]:
        if stage["status"] in ("success", "skipped"):
            continue
        if stage["status"] == "failed":
            return mutated
        if stage["job_type"] is None:  # tahap metadata: cukup baca DB
            stage["count"] = await _metadata_count(db, olt_id)
            stage["status"] = "success"
            stage["finished_at"] = datetime.now(UTC).isoformat()
            mutated = True
            continue
        if stage["job_id"] is None:
            bound = await _enqueue_stage(db, olt_id, stage, record.get("created_by"))
            # Menunggu job ringan (bound False) bukan perubahan,
            # tetapi tahap sebelumnya yang baru ditandai success
            # pada pemajuan ini tetap harus tersimpan.
            return bound or mutated
        # Hanya kolom tahap yang dinilai di bawah (ikatan
        # olt/tipe, status, galat, selesai, result hitungan);
        # db.get entitas penuh ikut menarik payload JSONB, yang
        # bisa membawa kata sandi write-only, tiap tick rantai
        # 5 detik hanya untuk dibuang (putaran 597).
        job = (await db.execute(
            select(Job.olt_id, Job.job_type, Job.status,
                   Job.error_message, Job.finished_at, Job.result)
            .where(Job.id == stage["job_id"]))).first()
        if job is None:  # job hilang (dihapus manual): anggap tahap gagal, jangan diam
            stage["status"], stage["error"] = "failed", "Job not found"
            record["state"] = "failed"
            return True
        # Atribut hilang (fake tes lama tanpa kolom itu) dibaca
        # cocok seperti pola sentinel _handler_actually_started
        # worker: baris Job nyata selalu membawa kedua kolom,
        # jadi ketidakcocokan hanya dinilai dari nilai yang
        # benar-benar ada.
        bound_olt_id = getattr(job, "olt_id", olt_id)
        bound_job_type = getattr(job, "job_type", stage["job_type"])
        if bound_olt_id != olt_id or bound_job_type != stage["job_type"]:
            # Ikatan tahap menunjuk job OLT/tipe lain (record
            # suntingan manual/korup): sukses job itu bukan
            # bukti tahap OLT ini pernah berjalan, dan
            # mempercayainya menandai onboarding tuntas tanpa
            # sinkron apa pun (putaran 227 C2). Lepas ikatannya
            # dan antre job yang benar pada tick berikutnya;
            # record tersimpan tanpa ikatan palsu itu.
            stage["job_id"] = None
            stage["status"] = "pending"
            stage["started_at"] = None
            stage["finished_at"] = None
            stage["error"] = None
            return True
        if job.status in ACTIVE_STATES:
            return mutated
        if job.status != "success":
            # Satu kali antre ulang tahap yang job-nya failed: job sinkron
            # berkala tidak retry di antrean (tick berikutnya retry-nya)
            # dan job yang diadopsi rantai bisa jadi job scheduler yang
            # gagal sesaat (OLT blip) — tanpa antre ulang ini, satu
            # kegagalan sesaat membunuh seluruh rantai padahal percobaan
            # segar sesudahnya lazim berhasil. Batasnya satu kali per
            # tahap (flag retried di record) supaya rantai tetap berakhir
            # failed pada kegagalan sungguhan, bukan berputar tanpa batas;
            # timeout rantai 2 jam tetap jaring terakhirnya. Job cancelled
            # (operator/OLT nonaktif) tidak diantre ulang.
            if job.status == "failed" and not stage.get("retried"):
                stage["retried"] = True
                stage["job_id"] = None
                stage["status"] = "pending"
                stage["error"] = None
                stage["started_at"] = None
                stage["finished_at"] = None
                return True
            stage["status"] = "failed"
            stage["error"] = redacted_error_text(job.error_message or job.status)
            stage["finished_at"] = (job.finished_at or datetime.now(UTC)).isoformat()
            record["state"] = "failed"
            return True
        if stage["key"] == "olt_metrics" and isinstance(job.result, dict)\
                and job.result.get("inventory_failed"):
            # Job metrik penuh bisa sukses parsial (optik/health
            # terbaca) sementara fase inventaris CLI-nya gagal:
            # tahap "Inventaris" belum membaca inventaris, sama
            # seperti hasil inventory_skipped di bawah. Antre ulang
            # satu kali; kegagalan inventaris kedua mengakhiri
            # tahap sebagai failed dengan sebab inventarisnya,
            # bukan success yang membuat onboarding tampak tuntas
            # padahal ONU belum teradopsi (rekonsiliasi berkala
            # tetap mengejarnya karena cap inventaris penuh tidak
            # maju pada snapshot gagal).
            if not stage.get("inventory_retried"):
                stage["inventory_retried"] = True
                stage["job_id"] = None
                stage["status"] = "pending"
                stage["started_at"] = None
                stage["finished_at"] = None
                return True
            stage["status"] = "failed"
            stage["error"] = redacted_error_text(
                job.result.get("inventory_error")
                or "OLT inventory could not be read")
            stage["finished_at"] = (
                job.finished_at or datetime.now(UTC)).isoformat()
            record["state"] = "failed"
            return True
        if stage["key"] == "olt_metrics"\
                and isinstance(job.result, dict)\
                and job.result.get("inventory_skipped"):
            # Jaring pengaman: sejak putaran 92 tahap ini hanya
            # terikat pada job berpayload penuh, jadi hasil
            # inventory_skipped tidak lagi datang dari adopsi job
            # ringan. Bila job penuh pun menjawab inventaris
            # dilewati, tahap "Inventaris" belum benar-benar membaca
            # inventaris, padahal rantai reconnect ada untuk itu
            # sesudah kredensial/host berubah. Antre ulang satu kali
            # (antrean berikutnya juga hanya terikat job penuh);
            # skipped kedua berakhir failed jujur seperti cabang
            # inventory_failed di atas, bukan jatuh ke success
            # padahal inventaris tidak pernah terbaca pada kedua
            # percobaan (putaran 567).
            if not stage.get("full_retried"):
                stage["full_retried"] = True
                stage["job_id"] = None
                stage["status"] = "pending"
                stage["started_at"] = None
                stage["finished_at"] = None
                return True
            stage["status"] = "failed"
            stage["error"] = redacted_error_text(
                "OLT inventory was skipped; the inventory was not read")
            stage["finished_at"] = (
                job.finished_at or datetime.now(UTC)).isoformat()
            record["state"] = "failed"
            return True
        stage["status"] = "success"
        stage["count"] = _count(stage["key"], job.result)
        stage["finished_at"] = (job.finished_at or datetime.now(UTC)).isoformat()
        mutated = True
    record["state"] = "failed" if any(
        s["status"] == "failed" for s in record["stages"]) else "success"
    return True


def _chain_timed_out(record: dict, now: datetime) -> bool:
    """Rantai melewati batas macet CHAIN_TIMEOUT dari run_started_at?

    Cap rusak (bukan string, tanpa zone) tidak boleh meledakkan
    pemajuan rantai tiap tick: fromisoformat pada nilai bukan
    string melempar TypeError dan pengurangan aware-naive
    meledak juga, sehingga rantai itu macet selamanya sambil
    mencatat exception tiap 5 detik. Cap tanpa zone dibaca UTC
    (cap ini selalu ditulis UTC), cap tak terbaca berarti
    timeout tidak bisa dibuktikan dan rantai tetap dimajukan.

    Jendela dinilai dua sisi (putaran 206 C1, pola jendela
    zombie 203 C3): cap mulai masa depan membuat selisih umur
    negatif sehingga batas bawah saja tidak pernah tercapai
    sampai masa depan itu ditambah jendela lewat — rantai
    macet ber-cap suntingan manual/korupsi tidak pernah
    ditutup. Cap masa depan dalam satu jendela timeout tetap
    menunggu sampai cap+jendela (skew jam kecil sesudah cap
    ditulis tidak membunuh rantai sehat; penundaan timeoutnya
    terbatas dua kali jendela), cap masa depan jauh bukan
    bukti rantai baru mulai dan langsung kedaluwarsa."""
    try:
        started = datetime.fromisoformat(record.get("run_started_at", ""))
    except (TypeError, ValueError):
        return False
    if started.tzinfo is None:
        started = started.replace(tzinfo=UTC)
    if started > now + CHAIN_TIMEOUT:
        return True
    return now - started > CHAIN_TIMEOUT


async def cancel_chain(db: AsyncSession, olt_id: int, reason: str) -> None:
    """Hentikan rantai yang masih jalan (dipakai delete/nonaktifkan OLT).

    State yang ditulis adalah "failed" dengan pesan alasan, BUKAN "cancelled":
    kontrak frontend (oltSyncStages.ts SyncState) hanya mengenal
    pending/running/success/failed, dan "failed" sudah menghentikan polling.
    Tahap yang masih pending/running ditandai failed supaya tidak ada tahap yang
    tampak jalan selamanya. Caller yang commit."""
    # Pemanggil jalur API memegang kunci baris OLT sebelum ini
    # (urutan OLT -> rantai); kunci rantai menahan tick yang
    # sedang memajukan record yang sama.
    await _chain_xact_lock(db, olt_id)
    record = await _load(db, olt_id)
    if record is None or record["state"] not in ACTIVE_STATES:
        return
    for stage in record["stages"]:
        if stage["status"] in ("pending", "running"):
            stage["status"] = "failed"
            stage["error"] = redacted_error_text(reason)
            stage["finished_at"] = datetime.now(UTC).isoformat()
    record["state"] = "failed"
    await _save(db, olt_id, record)


async def advance_chain(db: AsyncSession, olt_id: int) -> dict | None:
    """Majukan rantai satu OLT sejauh mungkin dalam satu panggilan. Caller yang commit."""
    # Urutan kunci OLT -> rantai (lihat _chain_xact_lock): tanpa
    # kunci ini tick yang memajukan rantai lama menimpa record
    # rantai baru yang disimpan start_chain bersamaan.
    olt = await olt_repo.lock_olt(db, olt_id, state_only=True)
    await _chain_xact_lock(db, olt_id)
    record = await _load(db, olt_id)
    if record is None or record["state"] not in ACTIVE_STATES:
        return record
    # OLT deleted/nonaktif tidak boleh lagi dimajukan rantainya.
    if olt is None or olt.deleted_at is not None or not olt.is_active:
        await cancel_chain(db, olt_id, "OLT deleted/deactivated")
        return await _load(db, olt_id)
    # Timeout rantai macet: jangan biarkan satu rantai "running" selamanya.
    # Penilaian capnya satu definisi di _chain_timed_out.
    if _chain_timed_out(record, datetime.now(UTC)):
        await cancel_chain(db, olt_id, "Sync chain stuck (exceeded 2 hours)")
        return await _load(db, olt_id)
    changed = False
    # Batas iterasi jaring pengaman: tiap _advance_one yang True
    # harus mengubah record menuju akhir (tahap selesai/gagal/
    # diantre). Bila suatu jalur kelak mengembalikan True tanpa
    # kemajuan, loop berhenti dan rantai dibatalkan jujur, bukan
    # memutar tick scheduler tanpa akhir (putaran 89).
    max_steps = 4 * len(record["stages"]) + 8
    try:
        for _ in range(max_steps):
            if not await _advance_one(db, olt_id, record):
                break
            changed = True
            if record["state"] not in ACTIVE_STATES:
                break
        else:
            await cancel_chain(db, olt_id, "Sync chain made no progress")
            return await _load(db, olt_id)
    except ConflictError:
        # Enqueue tahap ditolak tanpa job aktif (OLT dinonaktifkan/
        # dihapus di tengah pemajuan): rantai berakhir failed,
        # bukan berputar mengantre ulang tiap tick.
        await cancel_chain(db, olt_id, "OLT deleted/deactivated")
        return await _load(db, olt_id)
    if changed:
        await _save(db, olt_id, record)
    return record


def _active_chain_keys_stmt():
    """Query kunci rantai yang masih aktif untuk tick pemajuan.

    Rantai terminal (success/failed) record-nya dipertahankan
    untuk tampilan sync-status, tetapi tick tidak pernah
    memajukannya: advance_chain menjawab tanpa aksi untuk
    state di luar ACTIVE_STATES maupun record korup. Bentuk
    lama memuat semua kunci tiap 5 detik lalu membuka sesi +
    kunci baris OLT FOR UPDATE + kunci advisory per rantai
    terminal hanya untuk membaca record dan commit kosong
    (produksi 2026-12-09: 5 rantai terminal, 0 aktif, sekitar
    103 ribu siklus sesi+kunci per hari, dan kunci baris
    OLT-nya bersaing dengan fase tulis sinkron). State disaring
    di SQL dari JSONB (value->>'state'); nilai bukan objek /
    state bukan teks menghasilkan NULL dan tidak termuat,
    sama seperti _load yang menolaknya sebagai tanpa record.
    Awalan memakai startswith ter-escape: LIKE lama
    membiarkan '_' pada 'olt_sync:' menjadi wildcard sehingga
    kunci asing 'olt-sync:5' ikut termuat dan diperingatkan
    tiap tick."""
    return select(Setting.key).where(
        Setting.key.startswith(KEY_PREFIX, autoescape=True),
        Setting.value["state"].astext.in_(ACTIVE_STATES),
    )


async def advance_active_chains() -> None:
    """Dipanggil scheduler worker tiap beberapa detik: majukan semua rantai yang jalan."""
    async def _load_keys() -> list:
        async with SessionLocal() as db:
            return (await db.execute(
                _active_chain_keys_stmt()
            )).scalars().all()

    try:
        keys = await asyncio.wait_for(_load_keys(), CHAIN_KEYS_TIMEOUT_S)
    except TimeoutError:
        log.warning("memuat kunci rantai sinkron melewati batas %.0f "
                    "detik; tick dilewati", CHAIN_KEYS_TIMEOUT_S)
        return
    for key in keys:
        # Kunci berprefix sama dengan suffix bukan angka (baris rusak/
        # asing) dilewati, bukan menghentikan pemajuan semua rantai
        # tiap tick (K8).
        try:
            olt_id = int(key.removeprefix(KEY_PREFIX))
        except ValueError:
            log.warning("kunci rantai sinkron tidak sah dilewati: %s", key)
            continue
        async with SessionLocal() as db:
            try:
                async def _advance_and_commit() -> None:
                    await advance_chain(db, olt_id)
                    await db.commit()

                await asyncio.wait_for(_advance_and_commit(),
                                       CHAIN_ADVANCE_TIMEOUT_S)
            except TimeoutError:
                # Pemajuan yang dibatalkan batas waktu me-rollback
                # transaksinya: record rantai tidak berubah dan
                # enqueue tahap yang belum commit ikut batal, jadi
                # tick berikutnya memajukan dari keadaan yang sama
                # tanpa job tahap ganda.
                await db.rollback()
                log.warning("memajukan rantai sinkron OLT %s melewati "
                            "batas %.0f detik; dicoba lagi tick "
                            "berikutnya", olt_id, CHAIN_ADVANCE_TIMEOUT_S)
            except asyncio.CancelledError:
                # Pembatalan tick (shutdown) bukan kegagalan satu
                # OLT: menelannya melanjutkan pemajuan rantai
                # berikutnya selagi proses sedang berhenti
                # (putaran 309 C2). Sesi ditutup konteksnya
                # dengan rollback.
                raise
            except Exception:  # satu OLT bermasalah tidak boleh menghentikan yang lain
                await db.rollback()
                log.exception("gagal memajukan rantai sinkron OLT %s", olt_id)


def status_payload(olt_id: int, created_at: datetime | None,
                   record: dict | None) -> dict:
    """Bentuk jawaban GET /api/olts/{id}/sync-status (kontrak frontend oltSync.ts).

    Hanya id + created_at OLT yang dibutuhkan: sync_status yang
    dipolling 3 detik tidak lagi menarik entitas Olt penuh untuk
    dua kolom ini (putaran 72 E)."""
    if record is None:
        record = _blank(created_at or datetime.now(UTC), "none")
        record["state"] = "pending"
        record["updated_at"] = None
    return {
        "olt_id": olt_id,
        "state": record["state"],
        "trigger": record.get("trigger"),
        "updated_at": record.get("updated_at"),
        "stages": [
            {"key": s["key"], "label": s["label"], "status": s["status"],
             "started_at": s["started_at"], "finished_at": s["finished_at"],
             "error": s["error"], "count": s["count"], "job_id": s["job_id"]}
            for s in record["stages"]
        ],
    }
