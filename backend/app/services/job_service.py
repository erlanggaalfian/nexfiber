"""Job enqueue/status (PRD 4.5.A: callers never know the queue implementation, only call
enqueue()). enqueue() does NOT commit â€” it must ride the caller's transaction so "create ONU
+ enqueue provisioning job" is one atomic commit, per the PRD's core argument for choosing
a DB-table queue over Celery+Redis.
"""

import asyncio
import json
import logging
import threading
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

from sqlalchemy import literal, select, text, true, union_all, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import SessionLocal
from app.core.exceptions import (
    short_repr,
    ConflictError,
    ForbiddenError,
    NotFoundError,
    ValidationAppError,
    is_unique_violation,
)
from app.core.pagination import require_limit_offset
from app.core.payload_int import payload_id
from app.core.rbac import MANAGERS, Scope, scope_olt_ids, scoped
from app.core.security import decode_sse_token, password_token_claim, token_user_id
from app.drivers.errors import redact_secrets
from app.models.job import Job, JobType
from app.models.olt import Olt
from app.models.user import User
from app.repositories import job_repo, olt_repo
from app.schemas.job import JobOut, JobSummaryOut

log = logging.getLogger("nexfiber.job_service")

# Job level OLT yang rawan menumpuk dari klik berulang: satu job aktif per OLT
# sudah cukup; job kedua dengan payload lebih lama tidak boleh mengantre dan
# menang atas job yang lebih baru. Cek ini ada di enqueue pusat supaya semua
# jalur (API, VLAN, speed profile) tertutup tanpa mengubah file-file itu.
OLT_LEVEL_SINGLE_ACTIVE = {
    "sync_speed_profiles", "test_connection", "backup_olt_config",
    "save_olt_config",
}

# Job yang targetnya satu baris payload, bukan seluruh OLT: satu job aktif
# per (OLT, tipe, nilai payload kunci). create/delete VLAN untuk VLAN
# berbeda tetap boleh antre bersamaan, tetapi klik ganda untuk VLAN yang
# sama tidak mengantrekan job kedua yang pasti gagal sesudah job pertama
# selesai (baris sudah terhapus/terpasang). set_vlan_ports,
# set_port_config, dan push_speed_profile ikut kelas ini (putaran
# 233 C4): targetnya satu VLAN/port/profil payload, jadi anti-tumpuk
# per-OLT penuh menolak pekerjaan sah pada target lain dengan 409
# palsu, sedangkan risiko payload basi menang atas payload baru
# hanya ada pada target yang sama dan sudah ditutup penjaga
# per-target ini.
PAYLOAD_SINGLE_ACTIVE = {
    "create_vlan": "vlan_db_id",
    "delete_vlan": "vlan_db_id",
    "pon_port_admin": "pon_port_id",
    "set_vlan_ports": "vlan_db_id",
    "set_port_config": "port",
    "push_speed_profile": "speed_profile_id",
}

# Hasil job yang memuat kredensial pelanggan dan hanya boleh dibaca manager:
# refresh_onu_detail mengembalikan running_config utuh, diagnostik running
# mengembalikan output running-config utuh. Pembaca non-manager tetap boleh
# melihat status job dan field lain, tapi bukan isi sensitifnya.
_SENSITIVE_JOB_TYPES = {"refresh_onu_detail", "read_onu_running_config"}

_SECRET_KEY_PARTS = ("password", "passwd", "keypassphrase",
                     "presharedkey", "preshared", "passphrase", "psk",
                     "secret", "wepkey", "authkey", "auth_key",
                     "wpa_key", "community", "token",
                     # Bentuk menempel huruf kecil (putaran 188 D3):
                     # segmen berakhiran "Key" CamelCase di bawah
                     # tidak menangkap "apikey"/"privatekey" huruf
                     # kecil, jadi nama panjangnya eksplisit di sini
                     # sama seperti redaksi teks.
                     "apikey", "accesskey", "privatekey",
                     "encryptionkey", "signingkey", "masterkey",
                     "sessionkey", "passcode", "pincode", "pin_code",
                     "pin-code", "credential",
                     # Bentuk header yang dikenali redaksi teks
                     # (putaran 149/188) wajib dikenali sensor
                     # terstruktur juga (putaran 191 D2): nilai
                     # berkunci authorization/bearer/cookie adalah
                     # materi rahasia yang sama, dan tanpa ini ia
                     # lolos ke JobOut non-manager lewat payload.
                     "authorization", "bearer", "cookie")


def _segment_secret_suffix(segment: str) -> bool:
    """Segmen berakhiran Key/PIN/Pass pada batas kata sungguhan.

    Batasnya pemisah [-_] ("api-key", "x-api-key") atau batas
    CamelCase tak peka huruf: huruf kecil/digit ke huruf besar
    ("FooKEY", "DevicePIN") atau run huruf besar ke kata
    berawalan besar ("WEPKey"). Akhiran huruf kecil menempel
    tanpa batas ("monkey", "devicepin") bukan batas kata dan
    tidak ikut tersensor, sama seperti redaksi teks
    _SECRET_GLUED_RE. Bentuk ber-pemisah sebelumnya lolos
    sensor terstruktur walau redaksi teks menangkapnya lewat
    \\b sesudah tanda hubung (putaran 254 D5).
    """
    lower = segment.lower()
    for suffix in ("key", "pin", "pass"):
        if not lower.endswith(suffix) or len(segment) <= len(suffix):
            continue
        boundary = len(segment) - len(suffix)
        before = segment[boundary - 1]
        first = segment[boundary]
        if before in "-_":
            return True
        if first.isupper() and (before.islower() or before.isdigit()):
            return True
        if first.isupper() and before.isupper()\
                and len(segment) > boundary + 1\
                and segment[boundary + 1].islower():
            return True
    return False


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
        # Segmen berakhiran Key/PIN/Pass pada batas kata
        # (CamelCase, pemisah [-_], atau segmen utuh Key/PIN/Pass)
        # adalah materi rahasia; batas itu menjaga "monkey",
        # "ping", "mapping", "passage", dan "compass" tidak ikut
        # tersensor (putaran 110/137, diperluas pemisah tanda
        # hubung dan CamelCase tak peka huruf putaran 254 D5).
        # Segmen utuh dinilai tak peka huruf (induk putaran 254):
        # field bernama persis key/pin/pass dalam kapitalisasi
        # apa pun adalah materi rahasia; bentuk lama hanya
        # mengenal Key/PIN/Pass persis.
        if segment.lower() in ("key", "pin", "pass")\
                or _segment_secret_suffix(segment):
            return True
        # Segmen pwd/otp (putaran 188 D3): nama pendek ini dinilai
        # per segmen utuh atau berawalan/berakhiran garis bawah,
        # bukan substring, supaya "hotspot" tidak ikut tersensor
        # hanya karena memuat "otp".
        seg_lower = segment.lower()
        if seg_lower in ("pwd", "otp")\
                or seg_lower.startswith(("pwd_", "otp_"))\
                or seg_lower.endswith(("_pwd", "_otp")):
            return True
    return False


# Batas kedalaman sensor payload: payload sah bersarang hanya
# beberapa tingkat (fields/items). Payload JSONB bersarang ribuan
# tingkat (suntingan manual/korupsi) membuat rekursi di bawah
# meledak RecursionError pada jalur baca redact_job (daftar job
# 500 untuk halaman yang memuat baris itu) dan mewedgekan scrub
# housekeeping permanen (putaran 146 C2). Melewati batas, subtree
# menjadi None: aman dari kebocoran rahasia dan jujur tidak
# terbaca, bukan ledakan.
_SCRUB_MAX_DEPTH = 32


def _scrub_value(value: object, _depth: int = 0) -> object:
    """Sensor rekursif satu nilai payload (dict/list/skalar).

    Bentuk lama hanya menyensor kunci tingkat atas, fields, dan items:
    item generik TR-069 berpath WEPKey (kunci WiFi WEP sah di TR-069)
    tidak memuat satu pun kata kunci lama sehingga nilainya lolos ke
    JobOut non-manager dan bertahan di DB, dan rahasia bersarang di
    dict/list masa depan lolos dengan cara yang sama. Rekursi ini
    menyensor kunci rahasia di kedalaman mana pun dan item berpath
    rahasia, struktur lain dipertahankan apa adanya."""
    if _depth > _SCRUB_MAX_DEPTH:
        return None
    if isinstance(value, dict):
        path_secret = _is_secret_name(value.get("path"))
        out = {}
        for key, item in value.items():
            if _is_secret_name(key) or (path_secret and key == "value"):
                out[key] = None
            else:
                out[key] = _scrub_value(item, _depth + 1)
        return out
    if isinstance(value, list):
        return [_scrub_value(item, _depth + 1) for item in value]
    # Skalar di luar batas serialisasi JSON (int raksasa dari
    # baris JSONB suntingan manual) menjadi None lewat definisi
    # bersama job_repo: mengembalikannya apa adanya meledakkan
    # serialisasi respons JobOut untuk semua pembaca halaman itu
    # (putaran 152 C1, pasangan sanitasi result jalur tulis).
    return job_repo._json_safe_value(value)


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
    # Bentuk payload/result dijaga sebelum validasi: baris korup
    # non-objek (list/string warisan atau suntingan manual) membuat
    # JobOut melempar ValidationError, dan satu baris seperti itu
    # mematahkan daftar job serta stream SSE untuk semua pembaca
    # pada halaman yang memuatnya (putaran 107 C4). Isi korup tidak
    # bisa dipakai UI; normalkan ke bentuk aman yang sama dengan
    # scrub housekeeping.
    data = {name: getattr(job, name, None) for name in JobOut.model_fields}
    if not isinstance(data.get("payload"), dict):
        data["payload"] = {}
    if data.get("result") is not None\
            and not isinstance(data.get("result"), dict):
        data["result"] = {"sensitive_scrubbed": True}
    # Sanitasi skalar universal untuk semua peran (putaran 157):
    # _scrub_value hanya menyentuh payload non-manager dan result
    # tidak pernah disanitasi skalar, jadi int raksasa/float
    # non-finite di baris JSONB korup meledakkan serialisasi
    # JobOut manager dan result semua peran. Redaksi rahasia
    # tetap per peran di bawah; ini hanya menormalkan skalar.
    data["payload"] = job_repo._json_safe_value(data["payload"])
    if data.get("result") is not None:
        data["result"] = job_repo._json_safe_value(data["result"])
    out = JobOut.model_validate(data)
    # error_message disensor untuk SEMUA pembaca (putaran 140 D4):
    # titik tulis worker kini meredaksinya, tetapi baris lama dari
    # sebelum redaksi itu bisa memuat gema teks perangkat berbenih
    # rahasia, dan kolom ini tampil ke semua peran dalam cakupan.
    if out.error_message:
        redacted = redact_secrets(out.error_message)
        if redacted != out.error_message:
            out = out.model_copy(update={"error_message": redacted})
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
    # debug_log (jejak CLI job push VLAN/port) adalah teks CLI
    # kelas yang sama: debug_log() meredaksi saat pembuatan,
    # tetapi pertahanan jalur baca yang sama wajib menutupnya
    # untuk semua pembaca, supaya baris lama/jalur yang lolos
    # redaksi sumber tidak mengembalikan rahasia lewat kunci
    # bersarang ini (putaran 131 D2).
    if out.result and isinstance(out.result.get("debug_log"), dict):
        debug = out.result["debug_log"]
        redacted_debug = {
            key: (redact_secrets(value) if isinstance(value, str) else value)
            if key in ("command", "output") else value
            for key, value in debug.items()}
        if redacted_debug != debug:
            out = out.model_copy(update={
                "result": {**out.result, "debug_log": redacted_debug}})
    # Kunci teks bebas result lain (cli_message/snmp_message
    # test_connection, message/detail handler) kelasnya sama:
    # produsen hari ini hanya menulis pesan statis/nama tipe
    # galat, tetapi pertahanan jalur baca yang sama menutup
    # produsen masa depan yang menyisipkan teks perangkat
    # (putaran 269 C3).
    if out.result:
        text_updates = {
            key: redact_secrets(out.result[key])
            for key in ("cli_message", "snmp_message", "message", "detail")
            if isinstance(out.result.get(key), str)
            and redact_secrets(out.result[key]) != out.result[key]}
        if text_updates:
            out = out.model_copy(update={
                "result": {**out.result, **text_updates}})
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


XACT_LOCK_TIMEOUT_MS = 5000


async def _bounded_xact_lock(db: AsyncSession, key: str,
                             timeout_ms: int = XACT_LOCK_TIMEOUT_MS) -> None:
    """Kunci advisory transaksi berbatas waktu (269 C11).

    pg_advisory_xact_lock tanpa lock_timeout menunggu tanpa
    batas di belakang transaksi pemegang yang stall: enqueue
    API menggantung sampai klien putus. Batas 5 detik lalu
    ConflictError jujur; transaksi pemegang kunci ini pendek
    (cek-lalu-enqueue), jadi menunggu lebih lama hanya menunda
    jawaban yang sama. lock_timeout dikembalikan ke tak
    terbatas sesudah kunci didapat supaya pernyataan berikutnya
    dalam transaksi yang sama tidak ikut terbatasi.
    """
    from sqlalchemy.exc import DBAPIError

    await db.execute(text(f"SET LOCAL lock_timeout = '{int(timeout_ms)}ms'"))
    try:
        await db.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
            {"key": key},
        )
    except DBAPIError as exc:
        if getattr(exc.orig, "sqlstate", None) != "55P03":
            raise
        raise ConflictError(
            "Another request for the same target is still being "
            "processed; try again shortly") from exc
    await db.execute(text("SET LOCAL lock_timeout = '0'"))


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
    await _bounded_xact_lock(db, key)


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
    await _bounded_xact_lock(db, f"nexfiber:diagnostic:{onu_id}")


_PAYLOAD_UNSET = object()


def _validate_enqueue(job_type: str, olt_id: int | None, priority: int,
                      max_attempts: int, payload=_PAYLOAD_UNSET) -> int:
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
        raise ValidationAppError("Job must specify a target OLT")
    if job_type in job_repo.SINGLE_ATTEMPT_JOB_TYPES:
        # Retry reboot bisa me-reboot ONU dua kali (R5): satu
        # percobaan, kegagalan dilaporkan apa adanya. Reboot/reset
        # pabrik ACS sama bahayanya (task yang timeout di sisi
        # klien bisa sudah diterima NBI): titik enqueue pusat
        # memaksakan satu percobaan supaya pemanggil masa depan
        # tidak bisa melewatkannya, bukan hanya titik enqueue
        # TR-069 saat ini. restore_factory (reset pabrik lewat CLI)
        # kelas yang sama: retry buta sesudah reset pertama berhasil
        # di perangkat bisa menghapus konfigurasi hasil resync
        # manual yang dipasang di antaranya, dan tidak ada penanda
        # perangkat yang membedakan keduanya (putaran 83).
        max_attempts = 1
    if job_type not in JobType.enums:
        raise ValidationAppError(f"Unknown job type: {job_type}")
    # Enum sah tanpa handler worker baru gagal KeyError sesudah
    # operator mengira job antre: tolak sejak enqueue. Impor malas
    # menghindari siklus handlers -> services -> job_service.
    from app.worker.handlers import HANDLERS

    if job_type not in HANDLERS:
        raise ValidationAppError(f"Job type {job_type} has no worker handler yet")
    # int sejati: bool (True == 1) dan float pecahan lolos
    # perbandingan rentang di bawah lalu meledak di flush kolom
    # SmallInteger/Integer sebagai galat DB, bukan 422 pintu masuk
    # (putaran 83). String angka pun ditolak: pemanggil enqueue
    # selalu membawa int dari skema/konstanta.
    if isinstance(priority, bool) or not isinstance(priority, int):
        raise ValidationAppError(f"Job priority must be an integer: {short_repr(priority)}")
    if isinstance(max_attempts, bool) or not isinstance(max_attempts, int):
        raise ValidationAppError(f"Job max_attempts must be an integer: {short_repr(max_attempts)}")
    if not 0 <= priority <= 32767:
        raise ValidationAppError(f"Job priority out of range: {priority}")
    if not 1 <= max_attempts <= 10:
        raise ValidationAppError(f"Job max_attempts out of range: {max_attempts}")
    if payload is not _PAYLOAD_UNSET and payload is not None:
        # Payload bukan objek sebelumnya lolos ke cabang
        # PAYLOAD_SINGLE_ACTIVE lalu meledak AttributeError pada
        # payload.get (500, bukan 422 pintu masuk), atau tersimpan
        # sebagai baris korup yang baru gagal permanen di worker
        # sesudah operator menerima 202. Nilai tak ter-serialisasi
        # JSON (Decimal/datetime/set dari bug pemanggil) meledak
        # TypeError di flush JSONB dengan akibat yang sama.
        # Gerbang pusat menolak ketiganya di sini (putaran 134 C1);
        # kunci non-string ditolak karena JSONB menyimpannya
        # sebagai string sehingga handler tidak pernah menemukannya.
        if not isinstance(payload, dict):
            raise ValidationAppError("Job payload must be an object")
        # Kunci non-teks dinilai di SEMUA kedalaman (putaran 191
        # C1): json.dumps mengubah kunci int bersarang menjadi
        # string diam-diam, jadi payload {"fields": {1: "x"}}
        # lolos gerbang tingkat atas lalu tersimpan JSONB sebagai
        # "1" dan handler tidak pernah menemukan kunci aslinya —
        # persis alasan penolakan tingkat atas putaran 134.
        # Penelusuran iteratif (tumpukan), bukan rekursi: payload
        # bersarang ribuan tingkat tidak boleh meledak di gerbang
        # ini sebelum json.dumps di bawah menangkapnya sebagai
        # RecursionError yang sama.
        # Node yang sudah dikunjungi tidak ditelusuri ulang
        # (putaran 194 C1): payload sirkular (dict/list yang
        # memuat dirinya, bug pemanggil) membuat tumpukan tanpa
        # penanda berputar selamanya di gerbang ini, padahal
        # json.dumps di bawah menolak sirkular dengan
        # ValueError yang sama seperti payload tak
        # ter-serialisasi lain. Melewati kunjungan ulang aman
        # untuk penilaian kunci (kunci node bersama sudah
        # dinilai pada kunjungan pertama) dan membiarkan
        # json.dumps memutuskan: sirkular menjadi 422,
        # subdict bersama yang sah tetap lolos.
        stack: list[object] = [payload]
        visited: set[int] = set()
        while stack:
            node = stack.pop()
            if isinstance(node, (dict, list, tuple)):
                if id(node) in visited:
                    continue
                visited.add(id(node))
            if isinstance(node, dict):
                if any(not isinstance(k, str) for k in node):
                    raise ValidationAppError(
                        "Job payload keys must be text")
                stack.extend(node.values())
            elif isinstance(node, (list, tuple)):
                stack.extend(node)
        try:
            # allow_nan=False: json.dumps bawaan menulis float
            # NaN/Infinity sebagai token NaN/Infinity yang bukan
            # JSON sah, sehingga gerbang ini meloloskannya lalu
            # JSONB Postgres menolaknya di flush sebagai galat DB
            # 500, bukan 422 pintu masuk (putaran 137 C1).
            json.dumps(payload, allow_nan=False)
        except (TypeError, ValueError, RecursionError) as exc:
            # Payload bersarang ribuan tingkat dari bug pemanggil
            # meledak RecursionError di json.dumps (bukan
            # TypeError/ValueError): tanpa tangkapan ini gerbang
            # pintu masuk menjawab 500, bukan 422 yang sama
            # seperti payload tak ter-serialisasi lain
            # (putaran 188 C2, pola sanitasi result 146 C2).
            raise ValidationAppError(
                "Job payload cannot be stored as JSON") from exc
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
    max_attempts = _validate_enqueue(
        job_type, olt_id, priority, max_attempts, payload)
    # Id dinilai ketat di titik pusat (putaran 124): olt_id bool/
    # teks/raksasa sebelumnya masuk lock_olt dan perbandingan
    # pasangan ONU apa adanya (galat tipe bigint 500 atau
    # menyamar baris 1), dan onu_id/created_by yang sama baru
    # meledak di flush FK. Semua pemanggil sah membawa int DB;
    # string digit kanonis diterima dan diteruskan sebagai int,
    # sama seperti gerbang payload_id lain.
    olt_id = payload_id(olt_id, "olt_id")
    if onu_id is not None:
        onu_id = payload_id(onu_id, "onu_id")
    if created_by is not None:
        created_by = payload_id(created_by, "created_by")
    # Pembersihan device ACS yatim (putaran 214): job
    # tr069_delete_device ber-payload cleanup_device_id justru
    # lahir dari penghapusan ONU/OLT, jadi penolakan OLT
    # nonaktif/terhapus dan ONU terhapus di bawah tidak berlaku
    # untuknya — tanpa pengecualian ini device milik ONU yang
    # sudah dihapus tidak pernah bisa dibersihkan. Pasangan
    # (onu_id, olt_id) tetap dinilai konsisten.
    # Predikat yang sama dengan sapuan/klaim/recheck worker
    # (job_repo.is_acs_cleanup_job, putaran 227 C1): id device
    # wajib teks tak-kosong, bukan sekadar truthy.
    is_acs_cleanup = job_type == "tr069_delete_device"\
        and isinstance(payload, dict)\
        and isinstance(payload.get("cleanup_device_id"), str)\
        and bool(payload.get("cleanup_device_id"))
    if olt_id is not None:
        # Kunci baris OLT + cek aktif di titik pusat (K2): semua jalur
        # enqueue sudah menuntut OLT aktif di pemanggilnya, kunci ini
        # menyerialkannya dengan nonaktifkan/hapus OLT yang memegang
        # kunci yang sama, jadi tidak ada 202 palsu untuk job yang
        # OLT-nya baru saja dimatikan.
        # Batas tunggu kunci: enqueue operator tidak boleh menggantung
        # selama transaksi sinkron berkala memegang baris OLT.
        # state_only: enqueue hanya menilai deleted_at/is_active
        # baris terkunci ini (273 E).
        olt = await olt_repo.lock_olt(db, olt_id, timeout_ms=1000,
                                      state_only=True)
        if not is_acs_cleanup and (olt is None
                or getattr(olt, "deleted_at", None) is not None
                or not getattr(olt, "is_active", True)):
            raise ConflictError(f"OLT {olt_id} is inactive; enable it before queueing a job")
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
        # nyata selalu punya get.
        from app.models.onu import Onu

        if isinstance(db, AsyncSession):
            # FOR SHARE atas baris ONU menutup balapan enqueue vs
            # auto-hapus sinkron inventaris (putaran 109): UPDATE
            # berpenjaga auto-hapus menunggu kunci ini lalu menilai
            # ulang NOT EXISTS job aktif, dan enqueue yang kalah
            # membaca deleted_at segar sesudah UPDATE commit lalu
            # menolak di pintu. Tanpa kunci, resync yang diantre di
            # antara cek K7 dan commit adopsi menerima 202 lalu
            # gagal permanen "ONU tidak ditemukan" di _load.
            # Baris ter-soft-delete ditolak untuk semua tipe kecuali
            # delete_onu: handler lain menolaknya di _load, sedangkan
            # delete_onu mengakuinya sukses idempoten. Hanya dua
            # kolom yang dibaca: db.get entitas penuh menarik bytes
            # kredensial terenkripsi dan JSONB per enqueue (200x
            # pada bulk) untuk dua nilai.
            row = (await db.execute(
                select(Onu.olt_id, Onu.deleted_at).where(Onu.id == onu_id)
                .with_for_update(read=True))).first()
            if row is None:
                raise ValidationAppError(f"ONU {onu_id} not found")
            owner_olt_id, owner_deleted_at = row
            if owner_olt_id != olt_id:
                raise ValidationAppError(
                    f"ONU {onu_id} belongs to OLT {owner_olt_id}, not OLT {olt_id}")
            if owner_deleted_at is not None and job_type != "delete_onu"\
                    and not is_acs_cleanup:
                raise ValidationAppError(f"ONU {onu_id} not found")
        else:
            get = getattr(db, "get", None)
            if get is not None:
                onu = await get(Onu, onu_id)
                if onu is None:
                    raise ValidationAppError(f"ONU {onu_id} not found")
                if onu.olt_id != olt_id:
                    raise ValidationAppError(
                        f"ONU {onu_id} belongs to OLT {onu.olt_id}, not OLT {olt_id}")
                if getattr(onu, "deleted_at", None) is not None\
                        and job_type != "delete_onu"\
                        and not is_acs_cleanup:
                    raise ValidationAppError(f"ONU {onu_id} not found")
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
                f"Job {job_type} for this OLT is still pending/running",
                extra={"active_job_id": active_id})
    payload_key = PAYLOAD_SINGLE_ACTIVE.get(job_type)
    if payload_key is not None and olt_id is not None:
        discriminator = payload.get(payload_key) if payload else None
        if discriminator is not None:
            # Anti-tumpuk per target payload (create/delete VLAN satu baris):
            # kunci advisory + cek yang sama seperti di atas, tetapi kunci dan
            # ceknya per nilai payload supaya operasi VLAN berbeda tidak ikut
            # tertolak.
            await _single_active_xact_lock(db, olt_id, job_type, discriminator)
            active_id = await job_repo.active_id_for_olt_payload(
                db, olt_id, job_type, payload_key, discriminator)
            if active_id is not None:
                raise ConflictError(
                    f"Job {job_type} for this target is still pending/running",
                    extra={"active_job_id": active_id})
        else:
            # Diskriminator target absen (payload warisan/jalur
            # manual): target tidak bisa dibedakan, jadi
            # anti-tumpuk jatuh ke per-OLT penuh — gagal-tertutup
            # seperti sebelum kelas per-target ada, bukan tanpa
            # penjaga sama sekali (putaran 233 C4).
            await _single_active_xact_lock(db, olt_id, job_type)
            active_id = await job_repo.active_id_for_olt(db, olt_id, job_type)
            if active_id is not None:
                raise ConflictError(
                    f"Job {job_type} for this OLT is still pending/running",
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
                f"Job {job_type} for this target is still pending/running",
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
    # Prioritas massal di bawah aksi satuan operator (100)
    # dan di atas rantai onboarding (150), putaran 257 C4:
    # reboot slot 2.048 job tidak boleh mengunci antrean
    # tulis se-OLT dari aksi satuan mendesak di tier muda
    # klaim. Tier aged tetap FIFO murni (keputusan putaran
    # 107 C2: prioritas di tier aged membuat berkala
    # kelaparan), jadi aksi satuan yang tiba sesudah bulk
    # menua tetap menunggu sisa bulk yang lebih tua.
    priority: int = 120,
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
    max_attempts = _validate_enqueue(
        job_type, olt_id, priority, max_attempts, payload)
    # Id dinilai ketat seperti enqueue() satuan (putaran 124):
    # item bool/teks/raksasa sebelumnya masuk dedup dan query
    # pasangan apa adanya. Urutan masukan terdedup dipertahankan.
    olt_id = payload_id(olt_id, "olt_id")
    if created_by is not None:
        created_by = payload_id(created_by, "created_by")
    if not isinstance(onu_ids, (list, tuple)):
        raise ValidationAppError("ONU list must be a list")
    unique_ids = list(dict.fromkeys(
        payload_id(oid, "onu_id") for oid in onu_ids))
    if not unique_ids:
        return []
    payload_key = PAYLOAD_SINGLE_ACTIVE.get(job_type)
    if job_type in OLT_LEVEL_SINGLE_ACTIVE or payload_key is not None:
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
    olt = await olt_repo.lock_olt(db, olt_id, timeout_ms=1000,
                                  state_only=True)
    if olt is None or getattr(olt, "deleted_at", None) is not None\
            or not getattr(olt, "is_active", True):
        raise ConflictError(f"OLT {olt_id} is inactive; enable it before queueing a job")
    # Cek pasangan (onu_id, olt_id) semua ONU dalam satu query:
    # pasangan yang tidak cocok mengirim perintah CLI ke OLT fisik
    # yang salah, jadi satu penyimpangan menggagalkan batch dengan
    # pesan yang sama seperti enqueue() satuan (ONU pertama yang
    # menyimpang menurut urutan masukan yang dilaporkan).
    from app.models.onu import Onu

    # FOR SHARE + penolakan baris terhapus yang sama dengan
    # enqueue() satuan (putaran 109): batch tidak boleh mengantre
    # job untuk baris yang sedang di-auto-hapus sinkron inventaris.
    owners = {row_id: (owner, deleted) for row_id, owner, deleted in
              (await db.execute(
                  select(Onu.id, Onu.olt_id, Onu.deleted_at)
                  .where(Onu.id.in_(unique_ids))
                  .order_by(Onu.id)
                  .with_for_update(read=True))).all()}
    for onu_id in unique_ids:
        found = owners.get(onu_id)
        if found is None:
            raise ValidationAppError(f"ONU {onu_id} not found")
        owner_olt_id, owner_deleted_at = found
        if owner_olt_id != olt_id:
            raise ValidationAppError(
                f"ONU {onu_id} belongs to OLT {owner_olt_id}, not OLT {olt_id}")
        if owner_deleted_at is not None and job_type != "delete_onu":
            raise ValidationAppError(f"ONU {onu_id} not found")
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


async def enqueue_acs_cleanups(
    db: AsyncSession,
    *,
    olt_id: int,
    cleanups: list[tuple[int, str]],
    created_by: int | None = None,
) -> list[int]:
    """Antre job tr069_delete_device cleanup banyak device dalam
    statement konstan (putaran 238).

    Bentuk lama memanggil enqueue() satuan per ONU pada hapus
    OLT dan auto-hapus sinkron inventaris: tiap panggilan
    mengulang kunci baris OLT (SET LOCAL + SELECT FOR UPDATE +
    SET LOCAL pengembali), savepoint, dan INSERT, sekitar 5-6
    statement per ONU di dalam transaksi pemanggil yang sama.
    OLT 2.000 ONU TR-069 berarti belasan ribu statement sebelum
    commit sambil menahan kunci baris OLT. Fungsi ini
    mempertahankan semantik cleanup enqueue() satuan dengan
    jumlah statement tetap: validasi bersama sekali, kunci OLT
    sekali, cek pasangan (onu_id, olt_id) semua ONU dalam satu
    query FOR SHARE, lalu satu INSERT multi-baris.

    Semantik cleanup (putaran 214/236 C2) dipertahankan persis:
    OLT nonaktif/terhapus dan ONU ter-soft-delete tidak ditolak
    (job ini justru lahir dari penghapusan itu), job diantre
    tanpa onu_id supaya indeks anti-numpuk per ONU tidak menelan
    cleanup device kedua, dan id ONU asal dibawa payload
    cleanup_onu_id. Device yang sama dari dua ONU hanya diantre
    sekali (handler idempoten per device; ONU pertama menurut
    urutan masukan yang dicatat). Pasangan (onu_id, olt_id)
    yang tidak cocok menggagalkan seluruh batch dengan pesan
    yang sama seperti enqueue() satuan. Mengembalikan id job
    yang terantre mengikuti urutan masukan terdedup. Tidak
    commit: transaksi pemanggil yang memutuskan.
    """
    max_attempts = _validate_enqueue(
        "tr069_delete_device", olt_id, 100, 3,
        {"cleanup_device_id": "x", "cleanup_onu_id": 1})
    olt_id = payload_id(olt_id, "olt_id")
    if created_by is not None:
        created_by = payload_id(created_by, "created_by")
    if not isinstance(cleanups, (list, tuple)):
        raise ValidationAppError("Cleanup list must be a list")
    pairs: list[tuple[int, str]] = []
    seen_devices: set[str] = set()
    for item in cleanups:
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            raise ValidationAppError(
                "Cleanup item must be a (onu_id, device_id) pair")
        onu_id_raw, device_id = item
        onu_id = payload_id(onu_id_raw, "onu_id")
        if not isinstance(device_id, str) or not device_id:
            raise ValidationAppError(
                "cleanup_device_id must be non-empty text")
        if device_id in seen_devices:
            continue
        seen_devices.add(device_id)
        pairs.append((onu_id, device_id))
    if not pairs:
        return []
    # Kunci baris OLT sekali (K2): transaksi pemanggil memegangnya
    # sampai commit, jadi pengulangan per ONU tidak menambah
    # jaminan apa pun. Cek aktif dilewati seperti pengecualian
    # cleanup di enqueue() satuan.
    await olt_repo.lock_olt(db, olt_id, timeout_ms=1000,
                            state_only=True)
    from app.models.onu import Onu

    onu_ids = list(dict.fromkeys(onu_id for onu_id, _ in pairs))
    owners = {row_id: owner for row_id, owner in
              (await db.execute(
                  select(Onu.id, Onu.olt_id)
                  .where(Onu.id.in_(onu_ids))
                  .order_by(Onu.id)
                  .with_for_update(read=True))).all()}
    for onu_id in onu_ids:
        owner_olt_id = owners.get(onu_id)
        if owner_olt_id is None:
            raise ValidationAppError(f"ONU {onu_id} not found")
        if owner_olt_id != olt_id:
            raise ValidationAppError(
                f"ONU {onu_id} belongs to OLT {owner_olt_id}, not OLT {olt_id}")
    now = datetime.now(UTC)
    from sqlalchemy.dialects.postgresql import insert as pg_insert

    stmt = pg_insert(Job).values([
        {"job_type": "tr069_delete_device", "olt_id": olt_id,
         "onu_id": None,
         "payload": {"cleanup_device_id": device_id,
                     "cleanup_onu_id": onu_id},
         "priority": 100, "created_by": created_by,
         "max_attempts": max_attempts, "run_after": now}
        for onu_id, device_id in pairs
    ]).returning(Job.id, Job.payload)
    # Savepoint seperti enqueue(): kegagalan INSERT batch tidak
    # boleh menghapus pekerjaan pemanggil yang sudah ter-flush
    # dalam transaksi yang sama (hapus OLT menulis deleted_at dan
    # pembatalan job sebelum titik ini).
    async with db.begin_nested():
        inserted = (await db.execute(stmt)).all()
    by_device = {payload["cleanup_device_id"]: job_id
                 for job_id, payload in inserted}
    return [by_device[device_id] for _onu_id, device_id in pairs
            if device_id in by_device]


async def get_job(db: AsyncSession, job_id: int, scope: Scope,
                  viewer: User | None = None) -> Job:
    # Id ketat seperti filter daftar job (putaran 121): bool True
    # menyamar sebagai job 1 dan id raksasa meledak galat tipe di
    # parameter bigint bagi pemanggil non-router; router PathId
    # sudah menjaga jalur HTTP. cancel_job lewat sini juga.
    job_id = payload_id(job_id, "job_id")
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
        # Gema nilai dibatasi short_repr: status raksasa dari
        # pemanggil non-router sebelumnya terkirim utuh ke badan
        # 422 (putaran 142). Keanggotaan tuple aman dari TypeError.
        raise ValidationAppError(
            f"Unknown job status: {short_repr(status)}. Options: {', '.join(JOB_STATUSES)}")
    from sqlalchemy import func

    # count() bukan count(id): PK non-null, hasil sama, index-only
    # lebih mudah (indeks status/olt tidak memuat id). select_from
    # eksplisit: tanpa filter apa pun count() tidak menunjuk tabel.
    if count:
        base = select(func.count().label("n")).select_from(Job)
    elif id_only:
        base = select(Job.id)
    else:
        base = select(Job)
    stmt = scoped(base, Job.olt_id, scope)
    if status:
        stmt = stmt.where(Job.status == status)
    # is not None, bukan truthiness (putaran 196): id 0 dari
    # pemanggil langsung sebelumnya dilewati diam-diam.
    if olt_id is not None:
        stmt = stmt.where(Job.olt_id == olt_id)
    if onu_id is not None:
        stmt = stmt.where(Job.onu_id == onu_id)
    return stmt


async def _validate_job_filters(db: AsyncSession, scope: Scope, *,
                                olt_id: int | None,
                                onu_id: int | None) -> tuple[int | None, int | None]:
    """Filter olt_id/onu_id eksplisit wajib nyata dalam scope.

    Mengembalikan pasangan id kanonis (hasil payload_id): pemanggil
    wajib memakai nilai kembalian ini untuk statement-nya, bukan
    nilai aslinya. Bentuk lama membuang hasil kanonisasi sehingga
    string digit pemanggil non-router ("5") lolos probe lalu tiba
    mentah di perbandingan kolom bigint _jobs_stmt (galat encoding
    parameter), pola yang sudah ditutup putaran 121/151 di daftar
    lain (putaran 154).

    Tanpa ini `GET /api/jobs?olt_id=<hantu>` menjawab daftar kosong
    seolah OLT itu tidak pernah punya job, padahal id-nya yang salah
    atau milik tenant lain (di luar cakupan = 404, pola yang sama
    dengan daftar VLAN/speed profile). ONU ter-soft-delete tetap
    lolos: history job-nya memang masih ada dan terfilter per onu_id
    dari Detail ONU arsip.

    Kedua probe dinilai dalam satu statement UNION ALL berlabel
    (putaran 117 E, pola _validate_filter_existence putaran 108):
    bentuk lama membayar dua round trip berurutan pada tiap muat
    daftar job berfilter ganda. Urutan galat tidak berubah: bentuk
    olt_id dinilai dulu (422), lalu keberadaan OLT (404), lalu
    bentuk onu_id (422), lalu keberadaan ONU (404) — galat bentuk
    onu_id ditunda sampai keberadaan OLT dinilai, persis rangkaian
    lama."""
    checks: list[tuple[str, object]] = []
    onu_shape_error: Exception | None = None
    if olt_id is not None:
        olt_id = payload_id(olt_id, "olt_id")
        checks.append(("OLT", scoped(
            select(literal("OLT").label("label"), Olt.id.label("id"))
            .where(Olt.id == olt_id), Olt.id, scope)))
    if onu_id is not None:
        from app.models.onu import Onu

        # Id ketat seperti filter log: bool/float/raksasa dari
        # pemanggil non-router dijawab 422, bukan galat tipe di
        # parameter bigint (putaran 115).
        try:
            onu_id = payload_id(onu_id, "onu_id")
        except Exception as exc:  # diteruskan sesudah probe OLT
            onu_shape_error = exc
        else:
            checks.append(("ONU", scoped(
                select(literal("ONU").label("label"), Onu.id.label("id"))
                .where(Onu.id == onu_id), Onu.olt_id, scope)))
    found: set[str] = set()
    if checks:
        for label, _found_id in await db.execute(
                union_all(*[branch for _label, branch in checks])):
            found.add(str(label))
    if olt_id is not None and "OLT" not in found:
        raise NotFoundError("OLT not found")
    if onu_shape_error is not None:
        raise onu_shape_error
    if onu_id is not None and "ONU" not in found:
        raise NotFoundError("ONU not found")
    return olt_id, onu_id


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
    olt_id, onu_id = await _validate_job_filters(
        db, scope, olt_id=olt_id, onu_id=onu_id)
    stmt = _jobs_stmt(scope, status=status, olt_id=olt_id, onu_id=onu_id)\
        .order_by(Job.id.desc()).limit(limit).offset(offset)
    return list((await db.execute(stmt)).scalars().all())


async def count_jobs(db: AsyncSession, scope: Scope, *, status: str | None = None,
                     olt_id: int | None = None, onu_id: int | None = None) -> int:
    olt_id, onu_id = await _validate_job_filters(
        db, scope, olt_id=olt_id, onu_id=onu_id)
    # Count eksak atas ~147 ribu baris jobs adalah pemindaian
    # index-only penuh (terukur produksi 2026-12-07: 61,6 ms
    # tanpa filter menjadi 26,0 ms, status=failed 25,9 ms
    # menjadi 17,6 ms dengan penalaan paralel lokal transaksi):
    # penalaan bersama core.db, filter sempit per ONU tetap
    # serial karena biaya gather-nya masih di atas probe
    # indeksnya (putaran 144).
    from app.core.db import set_parallel_scan_tuning

    await set_parallel_scan_tuning(db)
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
    """Halaman job + totalnya dalam satu statement CTE.

    Router sebelumnya menembak list_jobs lalu count_jobs: dua scan
    atas tabel jobs (retensi 180 hari, ratusan ribu baris) per muat
    daftar. Bentuk window count sesudahnya menahan seluruh himpunan
    terfilter dalam tuplestore WindowAgg sebelum LIMIT bisa
    berhenti: terukur produksi 2026-12-07 halaman 50 tanpa filter
    135,9 ms dengan temp spill 310 halaman (status=failed 51,4 ms,
    ter-scope satu OLT 16,5 ms). CTE halaman+total mengalirkan
    agregat count atas indeks yang sama dan berhenti pada LIMIT
    halaman dalam statement yang sama (51,3 / 19,1 / 3,9 ms), jadi
    total tetap konsisten dengan halaman (satu snapshot statement)
    tanpa materialisasi window.

    Entitas Job penuh (payload/result JSONB) hanya diambil untuk
    baris halaman lewat join PK ke CTE halaman. Ekor paginasi
    (halaman kosong pada offset > 0) tetap membawa total: LEFT
    JOIN dari CTE total menghasilkan satu baris berjob NULL,
    jadi tidak ada hitungan cadangan terpisah dan filter tidak
    divalidasi kedua kalinya (putaran 117 E)."""
    page, total_cte = await _jobs_page_ctes(
        db, scope, status=status, olt_id=olt_id, onu_id=onu_id,
        limit=limit, offset=offset)
    stmt = (select(Job, total_cte.c.n)
            .select_from(total_cte)
            .outerjoin(page, true())
            .outerjoin(Job, Job.id == page.c.id)
            .order_by(Job.id.desc()))
    rows = list(await db.execute(stmt))
    if not rows:
        return [], 0
    total = int(rows[0][1] or 0)
    return [row[0] for row in rows if row[0] is not None], total


async def _jobs_page_ctes(db: AsyncSession, scope: Scope, *,
                          status: str | None, olt_id: int | None,
                          onu_id: int | None, limit: int, offset: int):
    """CTE halaman + total daftar job (satu definisi untuk daftar
    penuh dan daftar ringkas): gerbang paginasi, validasi filter,
    penalaan paralel CTE total, dan kedua CTE-nya hidup di sini
    supaya kedua bentuk daftar tidak pernah menyimpang filternya."""
    # Cermin router GET /api/jobs (limit 1..200, offset 0..1_000_000)
    # sebelum filter apa pun menyentuh DB.
    limit, offset = require_limit_offset(limit, offset, limit_max=200)
    olt_id, onu_id = await _validate_job_filters(
        db, scope, olt_id=olt_id, onu_id=onu_id)
    # CTE total adalah count eksak yang sama dengan count_jobs:
    # penalaan paralel lokal transaksi yang sama (putaran 144)
    # membuat CTE total memakai Partial Aggregate paralel,
    # sedangkan CTE halaman tetap pemindaian indeks LIMIT
    # serial karena planner tidak memparalelkan jalur LIMIT
    # pendek itu.
    from app.core.db import set_parallel_scan_tuning

    await set_parallel_scan_tuning(db)
    page = (_jobs_stmt(scope, status=status, olt_id=olt_id, onu_id=onu_id,
                       id_only=True)
            .order_by(Job.id.desc()).limit(limit).offset(offset)
            .cte("page"))
    total_cte = _jobs_stmt(scope, status=status, olt_id=olt_id,
                           onu_id=onu_id, count=True).cte("total")
    return page, total_cte


# Kolom daftar ringkas: persis field JobSummaryOut, tanpa payload
# dan result. Urutan mengikuti skema supaya pemetaan baris di
# bawah terbaca satu-satu.
_SUMMARY_COLUMNS = (
    Job.id, Job.job_type, Job.status, Job.priority, Job.olt_id,
    Job.onu_id, Job.created_by, Job.attempts, Job.max_attempts,
    Job.created_at, Job.started_at, Job.finished_at,
    Job.duration_ms, Job.error_message, Job.error_code,
)


async def list_job_summaries_with_total(
    db: AsyncSession,
    scope: Scope,
    *,
    status: str | None = None,
    olt_id: int | None = None,
    onu_id: int | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[JobSummaryOut], int]:
    """Halaman daftar job ringkas + totalnya (putaran 162 E).

    Bentuk daftar yang dipakai GET /api/jobs: CTE halaman+total
    yang sama dengan list_jobs_with_total, tetapi join PK hanya
    mengambil kolom JobSummaryOut. Payload dan result JSONB tidak
    pernah dibaca, didetoast, disanitasi, atau diserialisasi
    untuk halaman daftar — isi keduanya dibaca per job lewat
    detail/stream (JobOut penuh). Terukur produksi 2026-12-08:
    halaman 50 penuh 25,9 ms menjadi 24,4 ms (sisanya count CTE
    total) dan byte baris halaman turun ~65 persen (payload+result
    11,9 KB dari 18,2 KB); keuntungan utamanya adalah isi result
    (keluaran device) tidak lagi ikut ke setiap respons daftar
    dan halaman tetap ramping bila result masa depan membesar.
    error_message tetap disensor seperti redact_job: kolom itu
    tampil ke semua peran dalam cakupan."""
    page, total_cte = await _jobs_page_ctes(
        db, scope, status=status, olt_id=olt_id, onu_id=onu_id,
        limit=limit, offset=offset)
    stmt = (select(*_SUMMARY_COLUMNS, total_cte.c.n)
            .select_from(total_cte)
            .outerjoin(page, true())
            .outerjoin(Job, Job.id == page.c.id)
            .order_by(Job.id.desc()))
    rows = list(await db.execute(stmt))
    if not rows:
        return [], 0
    total = int(rows[0][-1] or 0)
    summaries = []
    for row in rows:
        if row[0] is None:
            continue
        summary = JobSummaryOut.model_validate(
            {column.key: value for column, value
             in zip(_SUMMARY_COLUMNS, row[:-1], strict=True)})
        if summary.error_message:
            redacted = redact_secrets(summary.error_message)
            if redacted != summary.error_message:
                summary = summary.model_copy(
                    update={"error_message": redacted})
        summaries.append(summary)
    return summaries, total

async def cancel_job(db: AsyncSession, job_id: int, scope: Scope,
                     viewer: User | None = None) -> Job:
    job = await get_job(db, job_id, scope)
    # Pembuat job, atau manager/superadmin. Job sistem (created_by IS NULL)
    # HANYA boleh dibatalkan manager: sebelumnya siapa saja dalam scope bisa
    # membatalkan job sistem (scheduler/sinkronisasi), karena created_by None
    # lolos dari cek "bukan pembuat".
    if viewer is not None and viewer.role not in MANAGERS\
            and (job.created_by is None or job.created_by != viewer.id):
        raise ForbiddenError("Only the job creator or a manager can cancel it")
    if job.status not in ("pending",):
        raise ConflictError(f"Job with status '{job.status}' cannot be cancelled")
    # UPDATE bersyarat status='pending', bukan tulis ORM biasa: worker
    # bisa mengklaim job ini (pending -> running) di antara pembacaan
    # get_job di atas dan commit di sini. Tulis tanpa syarat akan
    # menimpa running menjadi cancelled, lalu worker tetap mengeksekusi
    # perintah perangkatnya dan penyelesaian job menimpa cancelled itu
    # lagi — operator mengira job batal padahal perintah terkirim.
    # Pola yang sama dengan cancel_pending_for_olt di job_repo.
    now = datetime.now(UTC)
    # Tangkap error_code sebelum UPDATE inti: sinkronisasi sesi
    # bawaan UPDATE ORM mengedaluarsakan atribut instance yang
    # cocok, dan membaca job.error_code sesudahnya di sesi async
    # meledak MissingGreenlet (putaran 240: pembatalan job
    # pending-retry timeout selalu 500, dibuktikan tes DB
    # round230). synchronize_session=False menjaga atribut
    # ter-muat tetap sah untuk fail_configuring_onu di bawah;
    # kolom yang berubah ditulis ulang ke instance secara
    # eksplisit sesudah UPDATE, sama seperti sebelumnya.
    preserved_error_code = ("JobTimeoutError"
                            if job.error_code == "JobTimeoutError"
                            else None)
    result = await db.execute(
        update(Job)
        .where(Job.id == job.id, Job.status == "pending")
        # Alasan tercatat supaya toast hasil job dan jejak job menyebut
        # sebabnya, sama seperti pembatalan sistem (cancel_pending_for_olt).
        # error_code percobaan sebelumnya dibersihkan: baris terminal
        # batal tidak boleh tampil membawa kode galat retry-nya.
        # Pengecualian JobTimeoutError (putaran 230 C1): kode itu
        # bukti thread transport eksekusi timeout masih mungkin
        # hidup, dan membatalkannya tidak boleh menghapus
        # jendela zombie bagi job tulis berikutnya.
        # Penanda klaim dibersihkan (putaran 224 C2): job
        # pending yang dibatalkan operator tidak menjalankan
        # klaim terakhirnya, dan penanda warisan percobaan
        # sebelumnya tidak boleh menjadikannya bukti sesi
        # CLI aktif bagi penilaian penolakan sesi job lain.
        .values(status="cancelled",
                error_message=job_repo.OPERATOR_CANCEL_MESSAGE,
                error_code=job_repo.cancel_preserved_error_code(),
                finished_at=now,
                started_at=None, handler_started_at=None)
        .execution_options(synchronize_session=False)
    )
    if not result.rowcount:
        await db.rollback()
        raise ConflictError("Job status just changed; cancellation rejected")
    job.status = "cancelled"
    job.error_message = job_repo.OPERATOR_CANCEL_MESSAGE
    job.error_code = preserved_error_code
    job.finished_at = now
    job.started_at = None
    job.handler_started_at = None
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
# the cursor. Re-read this window each tick and dedupe. The window must cover the longest
# handler transaction, which is the worker's hard job cap (30 minutes): a write handler
# reads the DB, runs minutes of CLI inside the same transaction, and commits mark_success
# with updated_at = transaction start. The old 15-minute window (matched to STALE_AFTER,
# which heartbeat defeats) let a >15-minute transaction commit already outside the window,
# so its success event never reached even connected clients (round 104 C1). 35 minutes =
# job cap + margin.
STREAM_OVERLAP = timedelta(minutes=35)
# Tick pertama stream menandai kunci lama yang sudah terlihat
# sebagai terkirim tanpa meng-yield-nya, supaya (re)koneksi tidak
# memutar ulang riwayat overlap sebagai ledakan invalidasi/toast.
# Batas tandanya BUKAN waktu mulai stream: transaksi yang mulai
# sebelum stream dibuka tetapi commit sesudahnya membawa
# updated_at (cap transaksi) lebih tua dari waktu mulai, dan
# kunci seperti itu baru terlihat pada tick berikutnya — ia tidak
# ikut tertandai dan tetap ter-stream. Jendela 120 detik di
# belakang waktu mulai menutup balapan ambil-daftar-lalu-sambung
# klien: perubahan yang commit tepat sebelum stream tersambung
# tetap terkirim sekali.
#
# Seed tick pertama tidak boleh murni berbasis updated_at
# (putaran 104 C1): transaksi handler tulis berumur 2-4 menit
# commit dengan updated_at jauh di belakang seed_before, padahal
# daftar klien (diambil sesaat sebelum stream dibuka) belum
# memuat hasil akhirnya. Kandidat seed karena itu dibaca penuh
# sekali per koneksi: job terminal yang finished_at-nya segar
# (commit sesudah daftar klien diambil) tetap di-yield, yang
# non-terminal atau selesai sebelum jendela grace ditandai.
STREAM_SEED_GRACE = timedelta(seconds=120)
_STREAM_TERMINAL = ("success", "failed", "cancelled")
# Batas fase DB satu tick stream (putaran 266 C2): engine tanpa
# command_timeout membuat query tick pada koneksi stall tidak
# pernah kembali; generator berhenti yield (tanpa frame, tanpa
# ping) selagi koneksi HTTP tetap terbuka, sehingga klien tidak
# pernah dipicu menyambung ulang dan tampilan status job membeku
# diam-diam. Tick sehat selesai jauh di bawah 1 detik; timeout
# melewati tick itu saja (ping tetap ter-yield, sesi segar tick
# berikutnya berpeluang sehat, jendela overlap menjaga tidak ada
# perubahan yang hilang).
STREAM_TICK_TIMEOUT_S = 10.0

_STREAM_BATCH = 500


async def _changed_keys(since: datetime, scope: Scope) -> list[tuple[int, datetime]]:
    # Fresh short session per tick: a stream must not hold one transaction open for hours.
    # Fase 1 hanya membaca (id, updated_at): indeks ix_jobs_updated_id
    # melayani pemindaian jendela overlap ini secara index-only,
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


async def _fetch_seed_rows(ids: list[int], scope: Scope) -> list:
    """Baris ramping fase seed stream: hanya kolom penentu seed.

    Seed tick pertama menilai kandidat jendela overlap (produksi
    2026-12-10: 382 job per sambungan) hanya dari id,
    updated_at, status, dan finished_at, tetapi bentuk lama
    memuat entitas Job penuh lewat _fetch_jobs: payload+result
    JSONB 117 KB ikut di-detoast dan 382 entitas terhidrasi pada
    tiap (re)koneksi SSE hanya untuk dibuang sesudah penandaan.
    Statement ini memilih empat kolom itu saja (probe PK yang
    sama, tanpa JSONB); baris hasil mendukung akses atribut per
    nama kolom seperti entitasnya. Jalur yield tetap _fetch_jobs
    penuh karena frame SSE memang JobOut utuh."""
    from types import SimpleNamespace

    out: list = []
    async with SessionLocal() as db:
        for start in range(0, len(ids), _STREAM_BATCH):
            chunk = ids[start:start + _STREAM_BATCH]
            stmt = scoped(
                select(Job.id, Job.updated_at, Job.status,
                       Job.finished_at).where(Job.id.in_(chunk)),
                Job.olt_id, scope)
            out.extend(
                SimpleNamespace(id=job_id, updated_at=updated_at,
                                status=status, finished_at=finished_at)
                for job_id, updated_at, status, finished_at
                in await db.execute(stmt))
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
        user_id = token_user_id(payload)
        if user_id is None:
            raise ValueError("Invalid token sub claim")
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
        frames: list[str] = []
        revalidating = False
        try:
            if viewer is not None and ticks % 60 == 1 and ticks > 1:
                revalidating = True
                if token:
                    fresh, fresh_scope = await asyncio.wait_for(
                        _revalidate_stream_token(token),
                        STREAM_TICK_TIMEOUT_S)
                    if fresh is None:
                        return
                    viewer, scope = fresh, fresh_scope
                else:
                    fresh = await asyncio.wait_for(
                        _stream_viewer(viewer.id), STREAM_TICK_TIMEOUT_S)
                    if fresh is None or not fresh.is_active or fresh.deleted_at is not None:
                        return
                    # Scope dihitung ulang dari user segar, sama seperti jalur
                    # token: tanpa ini, perubahan kepemilikan/akses OLT di
                    # tengah koneksi tidak berlaku dan stream fallback terus
                    # mengirim job OLT yang sudah bukan cakupan viewer.
                    viewer, scope = fresh, scope_olt_ids(fresh)
                revalidating = False
            cutoff = datetime.now(UTC) - STREAM_OVERLAP
            new = False
            # Jendela dibaca penuh sejak tick pertama: sejak =
            # max(started, cutoff) mengalahkan overlap pada awal stream
            # dan membuang commit yang menyeberangi pembukaan stream
            # (updated_at cap transaksi < started) selamanya. Riwayat
            # lama yang sudah terlihat pada tick pertama ditandai
            # terkirim tanpa yield (STREAM_SEED_GRACE); commit
            # penyeberang baru terlihat tick berikutnya, tidak
            # tertandai, dan tetap terkirim.
            keys = await asyncio.wait_for(
                _changed_keys(cutoff, scope), STREAM_TICK_TIMEOUT_S)
            if ticks == 1:
                seed_before = started - STREAM_SEED_GRACE
                candidates = [job_id for job_id, updated_at in keys
                              if updated_at <= seed_before]
                if candidates:
                    phase1 = {job_id: updated_at for job_id, updated_at in keys
                              if job_id in set(candidates)}
                    seeded_ids: set[int] = set()
                    for job in await asyncio.wait_for(
                            _fetch_seed_rows(candidates, scope),
                            STREAM_TICK_TIMEOUT_S):
                        seeded_ids.add(job.id)
                        if job.updated_at != phase1.get(job.id):
                            # Berubah di antara fase 1 dan fase 2 (mis.
                            # pending menjadi running tepat saat stream
                            # dibuka): menandai kunci fase 2 membuat
                            # fetch unseen di bawah melewatinya dan
                            # transisi itu tidak pernah ter-yield
                            # (putaran 107 C6). Jangan tandai kunci mana
                            # pun; unseen fase 1 mengambil keadaan
                            # terbarunya di bawah.
                            continue
                        finished = getattr(job, "finished_at", None)
                        if (job.status in _STREAM_TERMINAL
                                and finished is not None
                                and finished > seed_before):
                            # Baru selesai sesudah daftar klien diambil:
                            # updated_at-nya tua (cap awal transaksi
                            # handler) tetapi hasil akhirnya belum
                            # terlihat klien — jangan ditandai, biar
                            # ter-yield di bawah.
                            continue
                        sent[(job.id, job.updated_at)] = job.updated_at
                    candidate_set = set(candidates)
                    for job_id, updated_at in keys:
                        if job_id in candidate_set and job_id not in seeded_ids:
                            # Baris tidak kembali dari fase 2 (scope
                            # berubah di tengah tick): tandai kunci fase
                            # 1 supaya tidak diambil ulang tiap tick
                            # sampai keluar jendela overlap.
                            sent[(job_id, updated_at)] = updated_at
            unseen = [job_id for job_id, updated_at in keys
                      if (job_id, updated_at) not in sent]
            if unseen:
                for job in await asyncio.wait_for(
                        _fetch_jobs(unseen, scope), STREAM_TICK_TIMEOUT_S):
                    if (job.id, job.updated_at) in sent:
                        continue
                    sent[(job.id, job.updated_at)] = job.updated_at
                    new = True
                    frames.append(
                        f"event: job\ndata: {redact_job(job, viewer).model_dump_json()}\n\n")
            sent = {k: t for k, t in sent.items() if t > cutoff}
        except TimeoutError:
            # Tick stall dibatalkan batasnya (putaran 266 C2):
            # ping tetap ter-yield supaya klien tahu stream hidup,
            # dan tick berikutnya membaca ulang jendela overlap
            # yang sama sehingga tidak ada perubahan yang hilang.
            # Timeout pada seed tick pertama mengulang seed tick
            # berikutnya (ticks dikembalikan ke 0); timeout pada
            # revalidasi mengulang revalidasi tick berikutnya,
            # bukan menunggu 60 tick lagi.
            log.warning(
                "tick stream job melewati batas %.0f detik; "
                "tick dilewati", STREAM_TICK_TIMEOUT_S)
            if revalidating:
                ticks -= 1
            elif ticks == 1:
                ticks = 0
            yield ": ping\n\n"
            await asyncio.sleep(STREAM_INTERVAL_S)
            continue
        for frame in frames:
            yield frame
        if not frames:
            yield ": ping\n\n"
        await asyncio.sleep(STREAM_INTERVAL_S)
