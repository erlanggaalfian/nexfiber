"""Job enqueue/status (PRD 4.5.A: callers never know the queue implementation, only call
enqueue()). enqueue() does NOT commit â€” it must ride the caller's transaction so "create ONU
+ enqueue provisioning job" is one atomic commit, per the PRD's core argument for choosing
a DB-table queue over Celery+Redis.
"""

import asyncio
import threading
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import SessionLocal
from app.core.exceptions import (
    ConflictError,
    ForbiddenError,
    NotFoundError,
    ValidationAppError,
    is_unique_violation,
)
from app.core.pagination import require_limit_offset
from app.core.rbac import MANAGERS, Scope, require_olt_filter, scope_olt_ids, scoped
from app.core.security import decode_sse_token, password_token_claim
from app.drivers.errors import redact_secrets
from app.models.job import Job, JobType
from app.models.user import User
from app.repositories import job_repo, olt_repo
from app.schemas.job import JobOut

# Job level OLT yang rawan menumpuk dari klik berulang: satu job aktif per OLT
# sudah cukup; job kedua dengan payload lebih lama tidak boleh mengantre dan
# menang atas job yang lebih baru. Cek ini ada di enqueue pusat supaya semua
# jalur (API, VLAN, speed profile) tertutup tanpa mengubah file-file itu.
OLT_LEVEL_SINGLE_ACTIVE = {
    "set_vlan_ports", "set_port_config", "push_speed_profile",
    "sync_speed_profiles", "test_connection", "backup_olt_config",
    "save_olt_config",
}

# Job yang targetnya satu baris payload, bukan seluruh OLT: satu job aktif
# per (OLT, tipe, nilai payload kunci). create/delete VLAN untuk VLAN
# berbeda tetap boleh antre bersamaan, tetapi klik ganda untuk VLAN yang
# sama tidak mengantrekan job kedua yang pasti gagal sesudah job pertama
# selesai (baris sudah terhapus/terpasang).
PAYLOAD_SINGLE_ACTIVE = {
    "create_vlan": "vlan_db_id",
    "delete_vlan": "vlan_db_id",
}

# Hasil job yang memuat kredensial pelanggan dan hanya boleh dibaca manager:
# refresh_onu_detail mengembalikan running_config utuh, diagnostik running
# mengembalikan output running-config utuh. Pembaca non-manager tetap boleh
# melihat status job dan field lain, tapi bukan isi sensitifnya.
_SENSITIVE_JOB_TYPES = {"refresh_onu_detail", "read_onu_running_config"}

_SECRET_KEY_PARTS = ("password", "keypassphrase", "presharedkey",
                     "preshared", "passphrase", "psk", "secret",
                     "wepkey", "authkey", "auth_key", "wpa_key")


def _is_secret_name(name: object) -> bool:
    text = str(name or "").lower()
    if any(part in text for part in _SECRET_KEY_PARTS):
        return True
    # Segmen path TR-069 berakhiran Key adalah materi kunci
    # (EncryptionKey, PrivateKey, WEPKey): daftar substring di atas
    # tidak menangkapnya karena "key" polos terlalu umum untuk
    # substring. Batas CamelCase/underscore menjaga nama sah
    # berujung "key" tanpa batas kata (mis. "monkey") tidak ikut
    # tersensor; tidak ada field resmi non-rahasia berakhiran Key
    # di peta field ACS (putaran 44 D-P8).
    for segment in str(name or "").split("."):
        if segment == "Key" or segment.endswith("Key") \
                or segment.lower().endswith("_key"):
            return True
    return False


def _scrub_value(value: object) -> object:
    """Sensor rekursif satu nilai payload (dict/list/skalar).

    Bentuk lama hanya menyensor kunci tingkat atas, fields, dan items:
    item generik TR-069 berpath WEPKey (kunci WiFi WEP sah di TR-069)
    tidak memuat satu pun kata kunci lama sehingga nilainya lolos ke
    JobOut non-manager dan bertahan di DB, dan rahasia bersarang di
    dict/list masa depan lolos dengan cara yang sama. Rekursi ini
    menyensor kunci rahasia di kedalaman mana pun dan item berpath
    rahasia, struktur lain dipertahankan apa adanya."""
    if isinstance(value, dict):
        path_secret = _is_secret_name(value.get("path"))
        out = {}
        for key, item in value.items():
            if _is_secret_name(key) or (path_secret and key == "value"):
                out[key] = None
            else:
                out[key] = _scrub_value(item)
        return out
    if isinstance(value, list):
        return [_scrub_value(item) for item in value]
    return value


def scrub_payload_secrets(payload: dict | None) -> dict | None:
    """Salinan payload tanpa nilai rahasia (password PPPoE/WiFi TR-069).

    Payload tr069_set_params membawa fields.password dan items generik
    berpath password; tanpa sensor ini pengguna non-manager membaca
    kredensial pelanggan dari JobOut. Nilai diganti None, struktur
    dipertahankan supaya UI tetap tahu field apa yang dikirim.
    Dipakai redact_job (baca) dan housekeeping (scrub permanen).
    """
    if not payload:
        return payload
    return _scrub_value(payload)


def redact_job(job: Job, viewer: User | None) -> JobOut:
    """JobOut dengan hasil sensitif disensor untuk non-manager.

    Dipakai di get/list/stream supaya gate role tidak hanya ada saat enqueue
    (diagnostik running) tapi juga saat MEMBACA hasil — sebelumnya user biasa
    cukup menebak job_id job manager untuk membaca running-config.
    """
    out = JobOut.model_validate(job)
    # raw_command pada result disensor untuk SEMUA pembaca, termasuk
    # manager: perintah tulis bisa memuat nilai rahasia (password PPPoE
    # pada `pppoe 1 nat enable ... password ...`) dan kredensial tidak
    # pernah dikembalikan ke frontend (AGENTS.md). Driver sudah
    # meredaksi di titik pembuatan, ini pertahanan berlapis di jalur
    # baca untuk hasil lama/jalur yang lolos. Output running-config
    # manager sengaja tidak disentuh: view=running memang menampilkan
    # config utuh untuk manager (keputusan pemilik).
    if out.result and isinstance(out.result.get("raw_command"), str):
        redacted = redact_secrets(out.result["raw_command"])
        if redacted != out.result["raw_command"]:
            out = out.model_copy(update={
                "result": {**out.result, "raw_command": redacted}})
    # raw_output (hasil test_connection) adalah teks perangkat yang
    # sama kelasnya dengan raw_command: redaksi jalur baca yang sama
    # wajib menutupnya untuk semua pembaca. Jalur log aktivitas
    # sudah meredaksi keduanya (_bounded_raw); tanpa ini baris lama
    # atau jalur driver yang lolos redaksi sumber mengembalikan
    # nilai rahasia lewat JobOut walau raw_command-nya bersih.
    # Kunci `output`/`running_config` diagnostik tidak disentuh di
    # sini: itu tampilan config utuh khusus manager (disensor
    # terpisah untuk non-manager di bawah).
    if out.result and isinstance(out.result.get("raw_output"), str):
        redacted = redact_secrets(out.result["raw_output"])
        if redacted != out.result["raw_output"]:
            out = out.model_copy(update={
                "result": {**out.result, "raw_output": redacted}})
    # Hasil job onu_mode/mgmt_ip membawa daftar `commands` turunan
    # raw_command: pertahanan jalur baca yang sama wajib menutupnya,
    # bukan hanya raw_command, supaya baris lama/jalur yang lolos
    # redaksi sumber tidak mengembalikan rahasia lewat daftar itu.
    if out.result and isinstance(out.result.get("commands"), list):
        commands = [redact_secrets(c) if isinstance(c, str) else c
                    for c in out.result["commands"]]
        if commands != out.result["commands"]:
            out = out.model_copy(update={
                "result": {**out.result, "commands": commands}})
    if viewer is not None and viewer.role in MANAGERS:
        return out
    updates: dict = {}
    if job.job_type in _SENSITIVE_JOB_TYPES and out.result:
        result = dict(out.result)
        result.pop("running_config", None)
        if job.job_type == "read_onu_running_config":
            result["output"] = None
        updates["result"] = result
    # Sensor payload berlaku semua tipe job untuk non-manager, bukan
    # hanya dua tipe yang hari ini membawa rahasia: payload tipe lain
    # tidak memuat kunci rahasia sehingga sensornya no-op, sedangkan
    # tipe masa depan yang membawa rahasia tidak bocor hanya karena
    # belum ditambahkan ke daftar di sini.
    if out.payload:
        scrubbed = scrub_payload_secrets(out.payload)
        if scrubbed != out.payload:
            updates["payload"] = scrubbed
    if updates:
        out = out.model_copy(update=updates)
    return out


async def _single_active_xact_lock(db: AsyncSession, olt_id: int, job_type: str,
                                   discriminator: object = None) -> None:
    """Serialkan cek anti-tumpuk OLT_LEVEL_SINGLE_ACTIVE antartransaksi.

    Hanya Postgres yang punya advisory lock; sesi tanpa dialect
    postgresql (fake sesi di tes unit) melewatinya, karena di sana tidak
    ada transaksi bersamaan yang perlu diserialkan. `discriminator`
    (nilai payload target) membuat kunci per target untuk
    PAYLOAD_SINGLE_ACTIVE, bukan per OLT penuh."""
    bind = getattr(db, "bind", None)
    dialect = getattr(bind, "dialect", None)
    if getattr(dialect, "name", None) != "postgresql":
        return
    key = f"nexfiber:job-single-active:{olt_id}:{job_type}"
    if discriminator is not None:
        key = f"{key}:{discriminator}"
    await db.execute(
        text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
        {"key": key},
    )


async def diagnostic_xact_lock(db: AsyncSession, onu_id: int) -> None:
    """Serialkan debounce diagnostik per ONU antartransaksi (putaran 20).

    Debounce diagnostik berlaku per ONU lintas view, tetapi indeks unik
    hanya per (job_type, onu_id): dua permintaan bersamaan view berbeda
    sama-sama lolos cek aktif dan berjalan bersamaan. Kunci advisory
    transaksi per onu_id membuat cek-lalu-enqueue atomik; kunci lepas
    pada commit/rollback pemanggil. Sesi non-Postgres (fake tes)
    melewatinya seperti _single_active_xact_lock."""
    bind = getattr(db, "bind", None)
    dialect = getattr(bind, "dialect", None)
    if getattr(dialect, "name", None) != "postgresql":
        return
    await db.execute(
        text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
        {"key": f"nexfiber:diagnostic:{onu_id}"},
    )


def _validate_enqueue(job_type: str, olt_id: int | None, priority: int,
                      max_attempts: int) -> int:
    """Validasi pintu masuk enqueue bersama; mengembalikan max_attempts efektif.

    job_type di luar enum Postgres sebelumnya lolos sampai flush lalu
    meledak DataError 500 (bukan IntegrityError, jadi tidak tertangkap
    pembungkus konflik), dan tipe sah tanpa handler baru gagal
    KeyError di worker sesudah operator mengira job-nya antre. Tolak
    sejak enqueue dengan 422 yang jelas. Batas priority mengikuti
    SmallInteger kolomnya; max_attempts dibatasi supaya retry tidak
    bisa disetel tak berujung oleh pemanggil."""
    if olt_id is None:
        # Semua tipe job saat ini per-OLT; job tanpa OLT baru gagal di
        # worker sebagai NotFound permanen sesudah operator mengira job
        # antre. Tolak di pintu masuk.
        raise ValidationAppError("Job wajib menyebut OLT tujuan")
    if job_type in ("reboot_onu", "tr069_reboot", "tr069_factory_reset"):
        # Retry reboot bisa me-reboot ONU dua kali (R5): satu
        # percobaan, kegagalan dilaporkan apa adanya. Reboot/reset
        # pabrik ACS sama bahayanya (task yang timeout di sisi
        # klien bisa sudah diterima NBI): titik enqueue pusat
        # memaksakan satu percobaan supaya pemanggil masa depan
        # tidak bisa melewatkannya, bukan hanya titik enqueue
        # TR-069 saat ini.
        max_attempts = 1
    if job_type not in JobType.enums:
        raise ValidationAppError(f"Tipe job tidak dikenal: {job_type}")
    # Enum sah tanpa handler worker baru gagal KeyError sesudah
    # operator mengira job antre: tolak sejak enqueue. Impor malas
    # menghindari siklus handlers -> services -> job_service.
    from app.worker.handlers import HANDLERS

    if job_type not in HANDLERS:
        raise ValidationAppError(f"Tipe job {job_type} belum punya handler worker")
    if not 0 <= priority <= 32767:
        raise ValidationAppError(f"Prioritas job di luar rentang: {priority}")
    if not 1 <= max_attempts <= 10:
        raise ValidationAppError(f"max_attempts job di luar rentang: {max_attempts}")
    return max_attempts


async def enqueue(
    db: AsyncSession,
    job_type: str,
    *,
    olt_id: int | None = None,
    onu_id: int | None = None,
    payload: dict | None = None,
    priority: int = 100,
    created_by: int | None = None,
    max_attempts: int = 3,
) -> Job:
    """Insert a pending job. Does not commit â€” caller's transaction decides.

    For sync_* job types the partial unique index (uq_jobs_sync_pending_per_olt) is the only
    anti-pileup check (PRD 4.4: "scheduler tidak membuat job baru bila job sejenis ... masih
    pending/running") — we don't duplicate that check here, we just surface the resulting
    unique violation as a ConflictError so the scheduler can skip it quietly. Index kedua
    (uq_jobs_active_per_onu) melakukan hal sama untuk job per ONU, jadi dua proses yang
    menekan tombol sama bersamaan tetap menghasilkan tepat satu job.
    """
    max_attempts = _validate_enqueue(job_type, olt_id, priority, max_attempts)
    if olt_id is not None:
        # Kunci baris OLT + cek aktif di titik pusat (K2): semua jalur
        # enqueue sudah menuntut OLT aktif di pemanggilnya, kunci ini
        # menyerialkannya dengan nonaktifkan/hapus OLT yang memegang
        # kunci yang sama, jadi tidak ada 202 palsu untuk job yang
        # OLT-nya baru saja dimatikan.
        # Batas tunggu kunci: enqueue operator tidak boleh menggantung
        # selama transaksi sinkron berkala memegang baris OLT.
        olt = await olt_repo.lock_olt(db, olt_id, timeout_ms=1000)
        if olt is None or getattr(olt, "deleted_at", None) is not None \
                or not getattr(olt, "is_active", True):
            raise ConflictError(f"OLT {olt_id} nonaktif; aktifkan dulu sebelum antre job")
    if onu_id is not None:
        # Pasangan (onu_id, olt_id) wajib konsisten di titik pusat:
        # worker membangun driver dari job.olt_id tetapi handler
        # membaca posisi (PON/index) dari baris ONU, jadi pasangan
        # yang tidak cocok mengirim perintah CLI ke OLT fisik yang
        # salah. Semua pemanggil saat ini meneruskan onu.olt_id,
        # tetapi tanpa cek pusat satu pemanggil baru yang keliru
        # cukup untuk menggerakkan perangkat pelanggan lain. Sesi
        # palsu unit tanpa get tidak bisa membuktikan pasangan ini
        # (pola toleransi yang sama dengan olt_repo.lock_olt); sesi
        # nyata selalu punya get. Baris ter-soft-delete tidak
        # ditolak di sini: gerbang config_state pemanggil yang
        # menentukan job untuk baris semacam itu sah atau tidak.
        from app.models.onu import Onu

        if isinstance(db, AsyncSession):
            # Hanya olt_id pemilik yang dibutuhkan cek pasangan ini:
            # db.get entitas penuh menarik bytes kredensial terenkripsi
            # dan JSONB per enqueue (200x pada bulk) untuk satu angka.
            # olt_id kolom NOT NULL, jadi None berarti baris tidak ada;
            # baris ter-soft-delete tetap terbaca seperti get lama.
            owner_olt_id = await db.scalar(
                select(Onu.olt_id).where(Onu.id == onu_id))
            if owner_olt_id is None:
                raise ValidationAppError(f"ONU {onu_id} tidak ditemukan")
            if owner_olt_id != olt_id:
                raise ValidationAppError(
                    f"ONU {onu_id} milik OLT {owner_olt_id}, bukan OLT {olt_id}")
        else:
            get = getattr(db, "get", None)
            if get is not None:
                onu = await get(Onu, onu_id)
                if onu is None:
                    raise ValidationAppError(f"ONU {onu_id} tidak ditemukan")
                if onu.olt_id != olt_id:
                    raise ValidationAppError(
                        f"ONU {onu_id} milik OLT {onu.olt_id}, bukan OLT {olt_id}")
    if job_type in OLT_LEVEL_SINGLE_ACTIVE and olt_id is not None:
        # Cek eksplisit sebelum INSERT: index partial hanya menutupi sync_* dan
        # job per ONU, sedangkan tipe-tipe ini sebelumnya bisa menumpuk tanpa batas.
        # Cek-lalu-INSERT saja bisa dilewati dua transaksi bersamaan (keduanya
        # melihat kosong, keduanya INSERT), jadi cek diserialkan kunci advisory
        # level transaksi per (olt_id, job_type): transaksi kedua menunggu
        # commit pertama, lalu ceknya melihat job yang baru masuk. Kunci
        # dilepas otomatis saat transaksi pemanggil commit/rollback.
        await _single_active_xact_lock(db, olt_id, job_type)
        active_id = await job_repo.active_id_for_olt(db, olt_id, job_type)
        if active_id is not None:
            raise ConflictError(
                f"Job {job_type} untuk OLT ini masih pending/running",
                extra={"active_job_id": active_id})
    payload_key = PAYLOAD_SINGLE_ACTIVE.get(job_type)
    if payload_key is not None and olt_id is not None and payload is not None \
            and payload.get(payload_key) is not None:
        # Anti-tumpuk per target payload (create/delete VLAN satu baris):
        # kunci advisory + cek yang sama seperti di atas, tetapi kunci dan
        # ceknya per nilai payload supaya operasi VLAN berbeda tidak ikut
        # tertolak.
        await _single_active_xact_lock(db, olt_id, job_type, payload[payload_key])
        active_id = await job_repo.active_id_for_olt_payload(
            db, olt_id, job_type, payload_key, payload[payload_key])
        if active_id is not None:
            raise ConflictError(
                f"Job {job_type} untuk target ini masih pending/running",
                extra={"active_job_id": active_id})
    job = Job(
        job_type=job_type,
        olt_id=olt_id,
        onu_id=onu_id,
        payload=payload or {},
        priority=priority,
        created_by=created_by,
        max_attempts=max_attempts,
        run_after=datetime.now(UTC),
    )
    try:
        # Savepoint, BUKAN rollback penuh: konflik anti-numpuk satu job
        # tidak boleh menghapus pekerjaan pemanggil yang sudah ter-flush
        # dalam transaksi yang sama. Rollback penuh di sini membuat
        # reboot massal kehilangan job-job sebelum titik konflik tanpa
        # tanda gagal (job_ids pemanggil tetap memuat id yang sudah
        # tidak ada). Rollback ke savepoint membuang hanya INSERT job
        # ini dan sesi pemanggil tetap bisa dipakai.
        async with db.begin_nested():
            db.add(job)
            await db.flush()
    except IntegrityError as exc:
        if job in db:
            db.expunge(job)
        if is_unique_violation(exc):
            # Sertakan id job aktif yang menabrak supaya UI menonton job
            # itu (toast hasil akhir) alih-alih menampilkan galat mentah
            # "masih pending/running" ke pengguna.
            active_id = None
            if onu_id is not None:
                active_id = await job_repo.active_id_for_onu(db, onu_id, job_type)
            elif olt_id is not None:
                active_id = await job_repo.active_id_for_olt(db, olt_id, job_type)
            raise ConflictError(
                f"Job {job_type} untuk target ini masih pending/running",
                extra={"active_job_id": active_id} if active_id else None,
            ) from exc
        # FK rusak (OLT/ONU terhapus dalam balapan) dan IntegrityError
        # lain bukan konflik anti-numpuk: naik apa adanya supaya handler
        # global memetakannya jujur, bukan pesan "masih pending" palsu.
        raise
    return job


async def enqueue_many_onu(
    db: AsyncSession,
    job_type: str,
    *,
    olt_id: int,
    onu_ids: list[int],
    payload: dict | None = None,
    priority: int = 100,
    created_by: int | None = None,
    max_attempts: int = 3,
) -> list[int]:
    """Antre job per-ONU yang sama untuk banyak ONU dalam statement konstan.

    Jalur massal (reboot PON/slot) sebelumnya memanggil enqueue()
    per ONU: tiap panggilan mengulang kunci baris OLT (SET LOCAL +
    savepoint + SELECT FOR UPDATE + RELEASE + SET LOCAL), probe
    pasangan ONU-OLT, dan INSERT dalam savepoint sendiri, sekitar 9
    statement per ONU. Slot penuh 2.048 ONU berarti belasan ribu
    statement berurutan dalam satu permintaan HTTP, semuanya di
    bawah kunci baris OLT yang sama. Fungsi ini mempertahankan
    semantik enqueue() per item dengan jumlah statement tetap:
    validasi bersama sekali, kunci OLT sekali, cek pasangan semua
    ONU dalam satu query, lalu satu INSERT multi-baris yang
    melewati ONU berjob aktif lewat indeks anti-numpuk
    uq_jobs_active_per_onu (ON CONFLICT DO NOTHING). ONU yang
    dilewati tidak mengembalikan id, sama seperti ConflictError
    yang ditangkap pemanggil loop lama. Pasangan (onu_id, olt_id)
    yang tidak cocok tetap menggagalkan seluruh permintaan dengan
    ValidationAppError yang sama seperti enqueue() satuan.

    Mengembalikan id job yang benar-benar terantre, mengikuti
    urutan onu_ids masukan (duplikat masukan hanya diantrekan
    sekali). Tidak commit: transaksi pemanggil yang memutuskan,
    sama seperti enqueue(). Tipe job beranti-numpuk level OLT atau
    per payload tidak memakai jalur ini: semantiknya satu job aktif
    per OLT/target, jadi ia jatuh ke loop enqueue() satuan supaya
    cek advisory-nya tetap persis.
    """
    max_attempts = _validate_enqueue(job_type, olt_id, priority, max_attempts)
    unique_ids = list(dict.fromkeys(onu_ids))
    if not unique_ids:
        return []
    payload_key = PAYLOAD_SINGLE_ACTIVE.get(job_type)
    if job_type in OLT_LEVEL_SINGLE_ACTIVE or (
            payload_key is not None and payload is not None
            and payload.get(payload_key) is not None):
        job_ids: list[int] = []
        for onu_id in unique_ids:
            try:
                job = await enqueue(
                    db, job_type, olt_id=olt_id, onu_id=onu_id,
                    payload=payload, priority=priority,
                    created_by=created_by, max_attempts=max_attempts)
                job_ids.append(job.id)
            except ConflictError:
                continue
        return job_ids
    # Kunci baris OLT + cek aktif sekali untuk seluruh batch (K2,
    # sama seperti enqueue): transaksi ini memegang kunci sampai
    # commit pemanggil, jadi pengulangan per ONU tidak menambah
    # jaminan apa pun.
    olt = await olt_repo.lock_olt(db, olt_id, timeout_ms=1000)
    if olt is None or getattr(olt, "deleted_at", None) is not None \
            or not getattr(olt, "is_active", True):
        raise ConflictError(f"OLT {olt_id} nonaktif; aktifkan dulu sebelum antre job")
    # Cek pasangan (onu_id, olt_id) semua ONU dalam satu query:
    # pasangan yang tidak cocok mengirim perintah CLI ke OLT fisik
    # yang salah, jadi satu penyimpangan menggagalkan batch dengan
    # pesan yang sama seperti enqueue() satuan (ONU pertama yang
    # menyimpang menurut urutan masukan yang dilaporkan).
    from app.models.onu import Onu

    owners = dict((await db.execute(
        select(Onu.id, Onu.olt_id).where(Onu.id.in_(unique_ids)))).all())
    for onu_id in unique_ids:
        owner_olt_id = owners.get(onu_id)
        if owner_olt_id is None:
            raise ValidationAppError(f"ONU {onu_id} tidak ditemukan")
        if owner_olt_id != olt_id:
            raise ValidationAppError(
                f"ONU {onu_id} milik OLT {owner_olt_id}, bukan OLT {olt_id}")
    now = datetime.now(UTC)
    from sqlalchemy.dialects.postgresql import insert as pg_insert

    stmt = pg_insert(Job).values([
        {"job_type": job_type, "olt_id": olt_id, "onu_id": onu_id,
         "payload": payload or {}, "priority": priority,
         "created_by": created_by, "max_attempts": max_attempts,
         "run_after": now}
        for onu_id in unique_ids
    ]).on_conflict_do_nothing(
        index_elements=[Job.job_type, Job.onu_id],
        index_where=text(
            "status IN ('pending','running') AND onu_id IS NOT NULL"),
    ).returning(Job.id, Job.onu_id)
    try:
        # Savepoint seperti enqueue(): kegagalan INSERT batch tidak
        # boleh menghapus pekerjaan pemanggil yang sudah ter-flush
        # dalam transaksi yang sama.
        async with db.begin_nested():
            inserted = (await db.execute(stmt)).all()
    except IntegrityError as exc:
        if not is_unique_violation(exc):
            raise
        # Balapan dengan transaksi lain yang mengantrekan ONU yang
        # sama di antara cek dan INSERT batch (ON CONFLICT seharusnya
        # menelan tabrakan indeks anti-numpuk; pelanggaran unik lain
        # yang lolos ke sini jatuh ke loop satuan yang semantiknya
        # sudah terbukti, bukan gagal total).
        job_ids = []
        for onu_id in unique_ids:
            try:
                job = await enqueue(
                    db, job_type, olt_id=olt_id, onu_id=onu_id,
                    payload=payload, priority=priority,
                    created_by=created_by, max_attempts=max_attempts)
                job_ids.append(job.id)
            except ConflictError:
                continue
        return job_ids
    # RETURNING tidak menjamin urutan: susun mengikuti masukan.
    by_onu = {onu_id: job_id for job_id, onu_id in inserted}
    return [by_onu[onu_id] for onu_id in unique_ids if onu_id in by_onu]


async def get_job(db: AsyncSession, job_id: int, scope: Scope,
                  viewer: User | None = None) -> Job:
    job = await db.scalar(scoped(select(Job).where(Job.id == job_id), Job.olt_id, scope))
    if job is None:
        raise NotFoundError("Job not found")
    return job

JOB_STATUSES = ("pending", "running", "success", "failed", "cancelled")


def _jobs_stmt(scope: Scope, *, status: str | None, olt_id: int | None,
               onu_id: int | None, count: bool = False, id_only: bool = False):
    """Filter daftar job, dipakai bersama baris dan hitungan total (DRY)
    supaya total selalu memakai filter yang sama dengan barisnya."""
    if status is not None and status not in JOB_STATUSES:
        raise ValidationAppError(
            f"Status job tidak dikenal: {status}. Pilihan: {', '.join(JOB_STATUSES)}")
    from sqlalchemy import func

    # count() bukan count(id): PK non-null, hasil sama, index-only
    # lebih mudah (indeks status/olt tidak memuat id). select_from
    # eksplisit: tanpa filter apa pun count() tidak menunjuk tabel.
    if count:
        base = select(func.count()).select_from(Job)
    elif id_only:
        base = select(Job.id)
    else:
        base = select(Job)
    stmt = scoped(base, Job.olt_id, scope)
    if status:
        stmt = stmt.where(Job.status == status)
    if olt_id:
        stmt = stmt.where(Job.olt_id == olt_id)
    if onu_id:
        stmt = stmt.where(Job.onu_id == onu_id)
    return stmt


async def _validate_job_filters(db: AsyncSession, scope: Scope, *,
                                olt_id: int | None, onu_id: int | None) -> None:
    """Filter olt_id/onu_id eksplisit wajib nyata dalam scope.

    Tanpa ini `GET /api/jobs?olt_id=<hantu>` menjawab daftar kosong
    seolah OLT itu tidak pernah punya job, padahal id-nya yang salah
    atau milik tenant lain (di luar cakupan = 404, pola yang sama
    dengan daftar VLAN/speed profile). ONU ter-soft-delete tetap
    lolos: riwayat job-nya memang masih ada dan terfilter per onu_id
    dari Detail ONU arsip."""
    if olt_id is not None:
        await require_olt_filter(db, olt_id, scope)
    if onu_id is not None:
        from app.models.onu import Onu

        stmt = scoped(select(Onu.id).where(Onu.id == onu_id), Onu.olt_id, scope)
        if await db.scalar(stmt) is None:
            raise NotFoundError("ONU tidak ditemukan")


async def list_jobs(
    db: AsyncSession,
    scope: Scope,
    *,
    status: str | None = None,
    olt_id: int | None = None,
    onu_id: int | None = None,
    limit: int = 50,
    offset: int = 0,
) -> list[Job]:
    # Cermin router GET /api/jobs (limit 1..200, offset 0..1_000_000)
    # sebelum filter apa pun menyentuh DB.
    limit, offset = require_limit_offset(limit, offset, limit_max=200)
    # Status tak dikenal sebelumnya lolos sebagai filter kesetaraan dan
    # menjawab daftar kosong: salah ketik terbaca "tidak ada job". Tolak
    # dengan 422 seperti filter status ONU yang sudah Literal.
    await _validate_job_filters(db, scope, olt_id=olt_id, onu_id=onu_id)
    stmt = _jobs_stmt(scope, status=status, olt_id=olt_id, onu_id=onu_id) \
        .order_by(Job.id.desc()).limit(limit).offset(offset)
    return list((await db.execute(stmt)).scalars().all())


async def count_jobs(db: AsyncSession, scope: Scope, *, status: str | None = None,
                     olt_id: int | None = None, onu_id: int | None = None) -> int:
    await _validate_job_filters(db, scope, olt_id=olt_id, onu_id=onu_id)
    stmt = _jobs_stmt(scope, status=status, olt_id=olt_id, onu_id=onu_id,
                      count=True)
    return int(await db.scalar(stmt) or 0)


async def list_jobs_with_total(
    db: AsyncSession,
    scope: Scope,
    *,
    status: str | None = None,
    olt_id: int | None = None,
    onu_id: int | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[Job], int]:
    """Halaman job + totalnya dalam satu query (window count).

    Router sebelumnya menembak list_jobs lalu count_jobs: dua scan
    atas tabel jobs (retensi 180 hari, ratusan ribu baris) per muat
    daftar. count() OVER() menghitung total atas himpunan terfilter
    yang sama di query daftar itu sendiri. Halaman kosong di
    offset > 0 tidak membawa baris window, jadi totalnya jatuh
    kembali ke count_jobs (kasus langka di ekor paginasi).

    Window count dihitung di subquery id saja, entitas Job penuh
    (payload/result JSONB) hanya diambil untuk baris halaman:
    bentuk lama menaruh WindowAgg di atas entitas penuh sehingga
    Postgres membaca tuple utuh SELURUH himpunan terfilter sebelum
    LIMIT bisa berhenti (terukur produksi 2026-12-04: 357 ms untuk
    halaman 50 dari 122 ribu job; bentuk subquery ini 56 ms, sisa
    biayanya hitungan index-only atas himpunan yang sama)."""
    from sqlalchemy import func

    # Cermin router GET /api/jobs (limit 1..200, offset 0..1_000_000)
    # sebelum filter apa pun menyentuh DB.
    limit, offset = require_limit_offset(limit, offset, limit_max=200)
    await _validate_job_filters(db, scope, olt_id=olt_id, onu_id=onu_id)
    page = (_jobs_stmt(scope, status=status, olt_id=olt_id, onu_id=onu_id,
                       id_only=True)
            .add_columns(func.count().over().label("total"))
            .order_by(Job.id.desc()).limit(limit).offset(offset)
            .subquery())
    stmt = (select(Job, page.c.total)
            .join(page, Job.id == page.c.id)
            .order_by(Job.id.desc()))
    rows = list(await db.execute(stmt))
    if rows:
        return [row[0] for row in rows], int(rows[0][1])
    if offset == 0:
        return [], 0
    return [], await count_jobs(db, scope, status=status, olt_id=olt_id,
                                onu_id=onu_id)

async def cancel_job(db: AsyncSession, job_id: int, scope: Scope,
                     viewer: User | None = None) -> Job:
    job = await get_job(db, job_id, scope)
    # Pembuat job, atau manager/superadmin. Job sistem (created_by IS NULL)
    # HANYA boleh dibatalkan manager: sebelumnya siapa saja dalam scope bisa
    # membatalkan job sistem (scheduler/sinkronisasi), karena created_by None
    # lolos dari cek "bukan pembuat".
    if viewer is not None and viewer.role not in MANAGERS \
            and (job.created_by is None or job.created_by != viewer.id):
        raise ForbiddenError("Hanya pembuat job atau manager yang bisa membatalkannya")
    if job.status not in ("pending",):
        raise ConflictError(f"Cannot cancel a job in status '{job.status}'")
    # UPDATE bersyarat status='pending', bukan tulis ORM biasa: worker
    # bisa mengklaim job ini (pending -> running) di antara pembacaan
    # get_job di atas dan commit di sini. Tulis tanpa syarat akan
    # menimpa running menjadi cancelled, lalu worker tetap mengeksekusi
    # perintah perangkatnya dan penyelesaian job menimpa cancelled itu
    # lagi — operator mengira job batal padahal perintah terkirim.
    # Pola yang sama dengan cancel_pending_for_olt di job_repo.
    now = datetime.now(UTC)
    result = await db.execute(
        update(Job)
        .where(Job.id == job.id, Job.status == "pending")
        # Alasan tercatat supaya toast hasil job dan jejak job menyebut
        # sebabnya, sama seperti pembatalan sistem (cancel_pending_for_olt).
        # error_code percobaan sebelumnya dibersihkan: baris terminal
        # batal tidak boleh tampil membawa kode galat retry-nya.
        .values(status="cancelled", error_message="Dibatalkan operator",
                error_code=None, finished_at=now)
    )
    if not result.rowcount:
        await db.rollback()
        raise ConflictError("Job baru saja berubah status; pembatalan ditolak")
    job.status = "cancelled"
    job.error_message = "Dibatalkan operator"
    job.error_code = None
    job.finished_at = now
    # Authorize yang dibatalkan menutup baris configuring menjadi
    # failed supaya resync/hapus tetap punya jalan (K1).
    await job_repo.fail_configuring_onu(db, job)
    await db.commit()
    return job


STREAM_INTERVAL_S = 1.0

# Penanda berhenti proses untuk stream SSE. Uvicorn menunggu koneksi aktif
# selesai sebelum shutdown tuntas; stream SSE tidak pernah selesai sendiri,
# jadi tanpa penanda ini `systemctl stop` menggantung di "Waiting for
# connections to close" sampai systemd membunuh proses (insiden deploy
# 2026-12-03 16:35 WIB, downtime ±2 menit 20 detik). Penanda disetel
# handler sinyal berantai di main.py (lifespan startup) tepat saat SIGTERM/
# SIGINT tiba — BUKAN di lifespan shutdown, yang baru jalan sesudah koneksi
# terkuras. Stream memeriksa penanda tiap tick (≤1 detik) lalu menutup
# dirinya; klien EventSource menyambung ulang dengan token baru seperti
# dirancang. threading.Event: bebas ikatan event loop dan aman disetel
# dari handler sinyal.

_shutdown_requested = threading.Event()


def request_shutdown() -> None:
    """Tandai proses akan berhenti: stream SSE menutup pada tick berikut."""
    _shutdown_requested.set()
# updated_at = now() = transaction START, so a row can commit with a timestamp already behind
# the cursor. Re-read this window each tick and dedupe. Matches the worker's STALE_AFTER:
# a job running longer than that is requeued anyway.
STREAM_OVERLAP = timedelta(minutes=15)

_STREAM_BATCH = 500


async def _changed_keys(since: datetime, scope: Scope) -> list[tuple[int, datetime]]:
    # Fresh short session per tick: a stream must not hold one transaction open for hours.
    # Fase 1 hanya membaca (id, updated_at): indeks ix_jobs_updated_id
    # melayani pemindaian jendela overlap 15 menit ini secara index-only,
    # tanpa menarik payload/result JSONB tiap job berubah pada tiap tick
    # per klien. Baris penuh hanya diambil fase 2 untuk kunci yang belum
    # pernah dikirim stream ini (kasus umum tick tanpa perubahan: nol
    # baris penuh). Paginasi keyset (updated_at, id): satu LIMIT 500 urut
    # naik mengembalikan 500 baris tertua yang sama tiap tick, sehingga
    # perubahan ke-501 dst dalam jendela overlap tidak pernah ter-stream
    # dan hilang diam-diam begitu menua keluar jendela. Loop batch sampai
    # batch terakhir tidak penuh; kursor tuple membuat baris
    # ber-updated_at sama tidak terlewat maupun terduplikat di batas batch.
    out: list[tuple[int, datetime]] = []
    cursor: tuple[datetime, int] | None = None
    async with SessionLocal() as db:
        while True:
            stmt = select(Job.id, Job.updated_at).where(Job.updated_at > since)
            if cursor is not None:
                stmt = stmt.where(
                    (Job.updated_at > cursor[0])
                    | ((Job.updated_at == cursor[0]) & (Job.id > cursor[1])))
            stmt = scoped(stmt.order_by(Job.updated_at, Job.id).limit(_STREAM_BATCH),
                          Job.olt_id, scope)
            batch = [(int(job_id), updated_at)
                     for job_id, updated_at in await db.execute(stmt)]
            out.extend(batch)
            if len(batch) < _STREAM_BATCH:
                return out
            cursor = (batch[-1][1], batch[-1][0])


async def _fetch_jobs(ids: list[int], scope: Scope) -> list[Job]:
    """Fase 2 stream: baris Job penuh hanya untuk id yang belum terkirim.

    Job bisa berubah lagi di antara fase 1 dan fase 2; baris yang
    dikembalikan membawa updated_at terbarunya, dan stream menandai
    kunci (id, updated_at) itu sebagai terkirim, jadi perubahan
    berikutnya tetap tertangkap tick sesudahnya. Urutan (updated_at, id)
    sama dengan urutan fase 1."""
    out: list[Job] = []
    async with SessionLocal() as db:
        for start in range(0, len(ids), _STREAM_BATCH):
            chunk = ids[start:start + _STREAM_BATCH]
            stmt = scoped(select(Job).where(Job.id.in_(chunk)), Job.olt_id, scope)
            out.extend((await db.execute(stmt)).scalars().all())
    out.sort(key=lambda job: (job.updated_at, job.id))
    return out


async def _stream_viewer(user_id: int) -> User | None:
    """Validasi ulang pemilik token SSE secara berkala (fallback tanpa token).

    Dipakai bila stream dipanggil tanpa token mentah: user dibaca ulang dari
    DB; bila sudah tidak aktif/terhapus, stream berhenti. Bila token mentah
    tersedia, _revalidate_stream_token dipakai sebagai gantinya (lebih ketat).
    Sisa risiko yang TIDAK tertutup di sini: token tetap dikirim lewat query
    string URL (masuk access log/proxy) — itu keterbatasan EventSource yang
    tidak bisa mengirim header Authorization, dan butuh token SSE khusus
    berumur pendek untuk benar-benar menutupnya.
    """
    async with SessionLocal() as db:
        return await db.get(User, user_id)


async def _revalidate_stream_token(token: str) -> tuple[User | None, Scope]:
    """Validasi ulang stream yang SEDANG berjalan: decode token SSE (typ=sse,
    TANPA memeriksa exp), user dari DB, klaim ph.

    Mengembalikan (user_segara, scope_segara) atau (None, scope_lama) bila
    validasi gagal — pemanggil harus menghentikan stream. Scope dihitung ulang
    dari user segar, supaya perubahan kepemilikan/akses OLT di tengah koneksi
    langsung berlaku, bukan scope saat koneksi dibuka. Sengaja TIDAK memeriksa
    "terpakai" DAN tidak memeriksa exp: token ini sudah ditandai terpakai saat
    koneksi dibuka, dan exp hanya gerbang pembuka koneksi (jobs.py) — kalau
    keduanya diperiksa di sini, stream yang sedang berjalan akan berhenti
    sendiri (exp: tiap 120 detik; terpakai: seketika). Yang menghentikan
    stream dari sini adalah user nonaktif/dihapus, password diubah
    (klaim ph tidak cocok), atau logout sesudah token diterbitkan (epoch
    pencabutan T5). Token akses biasa ditolak di sini
    (decode_sse_token memeriksa typ).
    """
    try:
        payload = decode_sse_token(token, verify_exp=False)
        user_id = int(payload["sub"])
    except Exception:
        return None, None
    async with SessionLocal() as db:
        user = await db.get(User, user_id)
        if user is None or not user.is_active or user.deleted_at is not None:
            return None, None
        # Epoch pencabutan logout (T5): stream yang sedang berjalan
        # berhenti pada validasi ulang berikutnya sesudah logout,
        # bukan hidup tanpa batas waktu.
        from app.services import auth_service
        epoch = await auth_service.revocation_epoch(db, user.id)
    ph = payload.get("ph")
    if ph is not None and ph != password_token_claim(user.password_hash):
        return None, None
    if auth_service.token_revoked_by_epoch(payload, epoch):
        return None, None
    return user, scope_olt_ids(user)


async def stream_job_events(scope: Scope, viewer: User | None = None,
                            token: str | None = None) -> AsyncIterator[str]:
    """SSE frames for every job whose row changed (PRD 4.5.C). DB polling, no LISTEN/NOTIFY."""
    started = datetime.now(UTC)
    sent: dict[tuple[int, datetime], datetime] = {}
    ticks = 0
    while True:
        if _shutdown_requested.is_set():
            # Proses berhenti: tutup stream supaya uvicorn bisa menguras
            # koneksi dan shutdown selesai tanpa menunggu timeout systemd.
            return
        ticks += 1
        if viewer is not None and ticks % 60 == 1 and ticks > 1:
            if token:
                fresh, fresh_scope = await _revalidate_stream_token(token)
                if fresh is None:
                    return
                viewer, scope = fresh, fresh_scope
            else:
                fresh = await _stream_viewer(viewer.id)
                if fresh is None or not fresh.is_active or fresh.deleted_at is not None:
                    return
                # Scope dihitung ulang dari user segar, sama seperti jalur
                # token: tanpa ini, perubahan kepemilikan/akses OLT di
                # tengah koneksi tidak berlaku dan stream fallback terus
                # mengirim job OLT yang sudah bukan cakupan viewer.
                viewer, scope = fresh, scope_olt_ids(fresh)
        cutoff = datetime.now(UTC) - STREAM_OVERLAP
        new = False
        keys = await _changed_keys(max(started, cutoff), scope)
        unseen = [job_id for job_id, updated_at in keys
                  if (job_id, updated_at) not in sent]
        if unseen:
            for job in await _fetch_jobs(unseen, scope):
                if (job.id, job.updated_at) in sent:
                    continue
                sent[(job.id, job.updated_at)] = job.updated_at
                new = True
                yield f"event: job\ndata: {redact_job(job, viewer).model_dump_json()}\n\n"
        sent = {k: t for k, t in sent.items() if t > cutoff}
        if not new:
            yield ": ping\n\n"
        await asyncio.sleep(STREAM_INTERVAL_S)
