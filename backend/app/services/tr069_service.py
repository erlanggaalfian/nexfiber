"""Fitur TR-069: profil ACS, status GenieACS, detail per ONU, dan
eksekusi job (dorong profil via CLI OLT + aksi ACS via NBI).

Aturan Nexfiber tetap berlaku: aksi device adalah job (tanpa
optimistic UI), ONU di luar scope menjawab 404, kredensial tidak
pernah keluar di respons/log, dan kegagalan ACS dilaporkan jujur.
"""

from __future__ import annotations

import asyncio
import ipaddress
import math
import re
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from sqlalchemy import func, or_, select, true, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from app.core.config import settings as app_settings
from app.core.exceptions import (
    short_names,
    short_repr,
    CommandRejectedError,
    ConflictError,
    DriverError,
    ForbiddenError,
    NotFoundError,
    ValidationAppError,
    integrity_constraint,
    is_fk_violation,
    is_unique_violation,
)
from app.core.ipv4 import (
    StaticIpv4Error,
    normalize_ipv4,
    normalize_netmask,
    normalize_static_ipv4,
    parse_host_ipv4,
)
from app.core.payload_int import clean_vlan_numbers as _clean_vlan_numbers
from app.core.payload_int import job_payload as _job_payload
from app.core.payload_int import payload_int as _payload_int
from app.core.payload_int import payload_int_or_default as _payload_int_or_default
from app.core.pagination import require_limit, require_limit_offset
from app.core.payload_int import payload_id as _payload_id
from app.core.payload_int import strict_int as _strict_int
from app.core.pppoe import resolve_pppoe_credentials, validate_pppoe_credentials
from app.core.rbac import require_manager, require_superadmin, scope_olt_ids
from app.core.security import decrypt_credential, decrypt_secret, encrypt_secret
from app.core.serial import ascii_upper
from app.drivers.base import OltDriver
from app.drivers.errors import result_error
from app.models.job import Job
from app.models.olt import PonPort
from app.models.onu import GENIEACS_DEVICE_ID_MAX_LEN, Onu
from app.models.setting import Setting
from app.models.tr069 import Tr069Profile
from app.models.user import User
from app.repositories import master_data_repo, onu_repo, setting_repo
from app.core.db import lock_acs_device
from app.repositories import job_repo
from app.repositories.activity_log_repo import log_activity
from app.services import genieacs_service as acs
from app.services.job_service import enqueue

SETTING_KEY = "tr069"
DEFAULTS = {"enabled": True, "nbi_url": acs.DEFAULT_NBI_URL,
            "cwmp_url": acs.DEFAULT_CWMP_URL}

# Penantian task set-params yang hanya terantre di ACS (putaran
# 387, item 8 antrean test ONU): job menunggu inform + terkurasnya
# antrean maks 90 detik (pola penantian inform tr069_push), lalu
# gagal sesaat supaya retry worker memberi jendela inform berkala
# berikutnya (periodic inform 300 detik) tanpa menggantung job
# tanpa batas. Percobaan habis = job failed jujur, bukan success
# untuk perubahan yang belum sampai ke perangkat.
ACS_QUEUED_WAIT_S = 90.0
ACS_QUEUED_POLL_S = 5.0
# Penantian bukti segar WAN tersimpan sesudah push-profile
# (item 17 antrean test ONU): refresh WANDevice yang hanya
# terantre menunggu inform bergerak maks 30 detik; sesudah itu
# bukti pohon basi tidak menahan rantai pemasangan ulang.
PUSH_WAN_FRESH_WAIT_S = 30.0
PUSH_WAN_FRESH_POLL_S = 2.0
# Penantian inform boot sesudah reboot ACS (item 20 antrean
# test ONU): job reboot lama selesai begitu perintah terkirim,
# padahal WAN PPPoE bisa hilang dari perangkat sesudah boot
# dan tidak ada yang menilai niat WAN tersimpan terhadap pohon
# ACS segar. Boot terukur kasus 26 sekitar 80 detik sesudah
# perintah terkirim; task yang hanya terantre menunggu inform
# berkala berikutnya (300 detik) yang mengeksekusinya lalu boot
# lagi, jadi batasnya menutup kedua jalur. Job reboot
# sekali-percobaan (max_attempts=1 dipaksa enqueue), jadi
# penantian ini satu-satunya jendela pembuktiannya: inform
# boot tidak terlihat berarti job gagal jujur, bukan retry.
REBOOT_BOOT_WAIT_S = 420.0
REBOOT_BOOT_POLL_S = 5.0
# Inform sesi connection-request yang mengeksekusi reboot
# bertimestamp awal sesi, dalam hitungan detik dari pengiriman;
# inform yang jauh sesudah pengiriman selesai hanya bisa
# inform boot (perangkat mati di antaranya).
REBOOT_BOOT_MIN_S = 20.0
# Penantian inform pendaftaran ulang sesudah delete-device
# (item 21 antrean test ONU): device yang dihapus dari ACS
# mendaftar ulang pada inform berikutnya (berkala 300 detik;
# kasus 27 sekitar 3 menit) dengan pohon terpotong, PPP WAN
# tidak tampil sampai refresh WANDevice manual. Batasnya
# menutup satu siklus inform berkala plus margin, sama dengan
# penantian boot reboot item 20.
DELETE_DEVICE_REREGISTER_WAIT_S = 420.0
DELETE_DEVICE_REREGISTER_POLL_S = 5.0
# Penantian instance WAN baru sesudah addObject terantre (item 23
# antrean test ONU): addObject yang hanya terantre (connection
# request tidak memicu sesi, inform berkala diam) dulu langsung
# failed_transient, dan backoff worker 15-60 detik membakar
# 3 attempts jauh sebelum inform berkala berikutnya (300 detik)
# mengeksekusi task itu, jadi pembuatan WAN PPP tidak pernah
# sampai ke pengisian field. Job kini menunggu instance-nya
# benar-benar muncul di pohon ACS maks satu siklus inform
# berkala plus margin, pola reboot/delete-device; belum muncul
# berarti gagal sesaat jujur untuk retry berikutnya.
WAN_CREATE_WAIT_S = 420.0
WAN_CREATE_POLL_S = 5.0
# Task ACS yang mengubah perangkat: antrean terkuras dinilai dari
# task-task ini saja; refreshObject yang ikut terantre tidak
# mengubah nilai dan tidak menahan keberhasilan set-params.
_ACS_WRITE_TASK_NAMES = frozenset({
    "setParameterValues", "addObject", "deleteObject",
    "reboot", "factoryReset"})


async def _await_acs_queue_drain(client, device_id: str,
                                 sent_from: datetime,
                                 sent_until: datetime) -> bool:
    """True bila ONU inform dan task tulis lama sudah terkuras.

    Bukti terpasang adalah dua-duanya: _lastInform bergerak
    sesudah pengiriman dimulai DAN tidak ada lagi task tulis
    bertimestamp sebelum/sama dengan akhir pengiriman di antrean
    ACS. Antrean kosong tanpa inform bisa berarti task dihapus
    operator di ACS; inform tanpa antrean terkuras bisa berarti
    sesi berakhir di tengah (fault session_terminated terbukti
    live). NBI sesaat tidak terbaca bukan bukti apa pun: penantian
    lanjut ke poll berikutnya sampai tenggat, lalu False supaya
    job di-retry worker. Klien tanpa pembaca antrean/inform tidak
    bisa membuktikan apa pun: False.
    """
    pending_tasks = getattr(client, "pending_tasks", None)
    get_device = getattr(client, "get_device", None)
    if pending_tasks is None or get_device is None:
        return False
    deadline = asyncio.get_running_loop().time() + ACS_QUEUED_WAIT_S
    while True:
        try:
            pending = await pending_tasks(device_id)
            raw = await get_device(device_id, projection="_lastInform")
        except acs.AcsError:
            pending, raw = None, None
        if pending is not None and isinstance(raw, dict):
            inform_at = acs.parse_last_inform(raw.get("_lastInform"))
            drained = not any(
                task.get("name") in _ACS_WRITE_TASK_NAMES
                and (acs.parse_last_inform(task.get("timestamp"))
                     is None
                     or acs.parse_last_inform(task.get("timestamp"))
                     <= sent_until)
                for task in pending)
            if drained and inform_at is not None \
                    and inform_at >= sent_from:
                return True
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            return False
        await asyncio.sleep(min(ACS_QUEUED_POLL_S, remaining))


async def _await_reboot_boot(client, device_id: str,
                             sent_from: datetime,
                             sent_until: datetime,
                             *, queued: bool) -> bool:
    """True bila inform boot sesudah reboot terbukti terlihat.

    Dua inform dibedakan: inform sesi yang mengeksekusi task
    reboot (connection-request untuk perintah terkirim, inform
    berkala berikutnya untuk task terantre) dan inform boot
    sesudah perangkat menyala lagi. Bukti boot adalah inform
    yang bergerak melewati inform sesi itu selagi tidak ada
    lagi task reboot lama di antrean ACS; pada jalur terkirim,
    inform yang jauh sesudah pengiriman selesai juga bukti
    boot karena inform sesi bertimestamp awal sesi. Inform
    sesi saja bukan bukti perangkat sudah menyala lagi, dan
    pohon ACS saat itu masih pohon pra-reboot. NBI sesaat
    tidak terbaca bukan bukti apa pun: penantian lanjut ke
    poll berikutnya sampai tenggat, lalu False. Klien tanpa
    pembaca antrean/inform tidak bisa membuktikan apa pun:
    False, pola _await_acs_queue_drain.
    """
    pending_tasks = getattr(client, "pending_tasks", None)
    get_device = getattr(client, "get_device", None)
    if pending_tasks is None or get_device is None:
        return False
    deadline = asyncio.get_running_loop().time() + REBOOT_BOOT_WAIT_S
    session_inform = None
    while True:
        try:
            pending = await pending_tasks(device_id)
            raw = await get_device(device_id,
                                   projection="_lastInform")
        except acs.AcsError:
            pending, raw = None, None
        if pending is not None and isinstance(raw, dict):
            inform_at = acs.parse_last_inform(raw.get("_lastInform"))
            reboot_pending = any(
                task.get("name") == "reboot"
                and (acs.parse_last_inform(task.get("timestamp"))
                     is None
                     or acs.parse_last_inform(task.get("timestamp"))
                     <= sent_until)
                for task in pending)
            if inform_at is not None and not reboot_pending:
                if session_inform is not None \
                        and inform_at > session_inform:
                    return True
                if not queued and inform_at >= sent_from \
                        and (inform_at - sent_until).total_seconds() \
                        > REBOOT_BOOT_MIN_S:
                    return True
                if inform_at >= sent_from and session_inform is None:
                    session_inform = inform_at
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            return False
        await asyncio.sleep(min(REBOOT_BOOT_POLL_S, remaining))


async def _await_device_reregistration(
        client, device_id: str, deleted_from: datetime) -> bool:
    """True bila device terdaftar ulang sesudah delete-device.

    Bukti pendaftaran ulang adalah device yang sama muncul lagi
    di ACS dengan inform sesudah DELETE dimulai: inform itulah
    yang mendaftarkannya kembali. Device yang belum muncul
    atau inform-nya masih inform lama bukan bukti, dan pohon
    pendaftaran ulang itu sendiri terpotong (item 21), jadi
    pemanggil wajib me-refresh WANDevice sebelum menilai WAN
    tersimpan. NBI sesaat tidak terbaca bukan bukti apa pun:
    penantian lanjut ke poll berikutnya sampai tenggat, lalu
    False. Klien tanpa pembaca device tidak bisa membuktikan
    apa pun: False, pola _await_reboot_boot.
    """
    get_device = getattr(client, "get_device", None)
    if get_device is None:
        return False
    deadline = asyncio.get_running_loop().time() \
        + DELETE_DEVICE_REREGISTER_WAIT_S
    while True:
        try:
            raw = await get_device(device_id,
                                   projection="_lastInform")
        except acs.AcsError:
            raw = None
        if isinstance(raw, dict):
            inform_at = acs.parse_last_inform(raw.get("_lastInform"))
            if inform_at is not None and inform_at >= deleted_from:
                return True
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            return False
        await asyncio.sleep(
            min(DELETE_DEVICE_REREGISTER_POLL_S, remaining))


def _validate_service_url(value: object, label: str, *,
                          allow_loopback: bool = True) -> None:
    """URL layanan TR-069 wajib bisa dipakai klien HTTP sungguhan.

    Pemeriksaan awalan skema saja meloloskan port di luar rentang
    (mis. :99999) dan host kosong: nilai itu tersimpan lalu setiap
    panggilan NBI meledak InvalidURL. Tolak di pintu simpan (422):
    skema http/https, host terisi, port sah bila ditulis, tanpa
    kredensial tertanam (URL ini tampil di respons pengaturan),
    tanpa spasi/karakter kontrol (urlsplit membuang sebagian diam-
    diam sehingga URL tersimpan berbeda dari yang dinilai), dan
    tanpa query/fragment (URL dasar layanan; query pada base URL
    merusak penggabungan path klien NBI dan fragment tidak pernah
    terkirim ke server mana pun).

    Hostnya sendiri dinilai juga (putaran 184): urlsplit menerima
    999.999.999.999, 224.0.0.5, 0.0.0.0, a;b, -bad-, dan a..b
    sebagai hostname terisi, padahal tidak satu pun bisa
    diresolusi atau menjawab. Bentuk IPv4 wajib unicast sah dan
    nama host dinilai per label lewat definisi bersama
    core.ipv4.normalize_host_token; host IPv6 dinilai ipaddress
    (unspecified/multicast ditolak). allow_loopback=False untuk
    URL ACS profil yang dikirim ke ONU: loopback dan link-local
    menunjuk ONU itu sendiri atau segmennya, bukan server ACS.
    URL pengaturan NBI/CWMP tetap menerima loopback (NBI
    server-side sah di 127.0.0.1 dan CWMP bawaan adalah
    placeholder loopback)."""
    from urllib.parse import urlsplit

    url = str(value or "")
    if any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in url):
        raise ValidationAppError(
            f"URL {label} is invalid: no spaces or control characters")
    try:
        parsed = urlsplit(url)
        port = parsed.port  # ValueError bila port di luar 0..65535
    except ValueError:
        raise ValidationAppError(
            f"URL {label} is invalid: port out of range") from None
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValidationAppError(
            f"URL {label} must be http:// or https:// with a host filled in")
    if parsed.username or parsed.password:
        raise ValidationAppError(
            f"URL {label} must not contain embedded credentials")
    if parsed.query or parsed.fragment:
        raise ValidationAppError(
            f"URL {label} must not contain a query or fragment")
    if port is not None and not (1 <= port <= 65535):
        raise ValidationAppError(
            f"URL {label} is invalid: port out of range")
    # Penilaian host satu definisi dengan builder CLI
    # (core.ipv4.validate_url_host, putaran 372), path-nya juga
    # (validate_url_path, putaran 656).
    from app.core.ipv4 import validate_url_host, validate_url_path

    try:
        validate_url_host(parsed.hostname, label,
                          allow_loopback=allow_loopback)
        validate_url_path(parsed.path, label)
    except StaticIpv4Error as exc:
        raise ValidationAppError(str(exc)) from exc


def _coerce_settings(stored: dict) -> dict:
    """Pengaturan TR-069 tersimpan -> nilai sah per kunci.

    Satu definisi koersi untuk GET pengaturan/status dan konsumen
    _client, pola _coerce_advanced pengaturan lanjutan: enabled
    hanya bool sejati (string "false" suntingan manual sebelumnya
    truthy di _client sehingga fitur berjalan padahal respons
    pengaturan mengkoersinya False), URL hanya teks yang lolos
    validator simpan yang sama (nilai bukan-teks sebelumnya
    menjatuhkan GET pengaturan/status dengan galat validasi
    respons 500). Nilai korup jatuh ke default, bukan diteruskan.
    """
    out = dict(DEFAULTS)
    enabled = stored.get("enabled")
    if isinstance(enabled, bool):
        out["enabled"] = enabled
    for key, label in (("nbi_url", "NBI"), ("cwmp_url", "CWMP")):
        value = stored.get(key)
        if isinstance(value, str):
            try:
                _validate_service_url(value, label)
            except ValidationAppError:
                continue
            out[key] = value
    return out


async def get_settings(db: AsyncSession) -> dict:
    # Hanya kolom value yang dinilai koersi (pola
    # get_advanced_settings putaran 270): entitas Setting penuh
    # ikut menarik description/updated_by/cap waktu pada tiap
    # permintaan TR-069 yang membangun klien ACS (putaran 276 E).
    value = await db.scalar(
        select(Setting.value).where(Setting.key == SETTING_KEY))
    stored = value if isinstance(value, dict) else {}
    return _coerce_settings(stored)


async def update_settings(db: AsyncSession, body: dict, user: User) -> dict:
    # Gerbang peran service cermin router superadmin (putaran 115).
    require_superadmin(user)
    if not isinstance(body, dict):
        raise ValidationAppError("TR-069 settings body must be an object")
    unknown = set(body) - {"enabled", "nbi_url", "cwmp_url"}
    if unknown:
        # Kunci salah ketik sebelumnya diabaikan diam-diam dan API
        # menjawab sukses seolah pengaturan berubah (putaran 139).
        from app.core.exceptions import short_names

        raise ValidationAppError(
            f"Unknown TR-069 settings field: {short_names(unknown)}")
    # Kunci advisory per kunci settings membungkus baca-ubah-tulis:
    # dua PATCH bersamaan (enabled dan nbi_url) sebelumnya saling
    # menimpa dict utuh dan satu perubahan hilang diam-diam
    # (putaran 109).
    await setting_repo.lock_setting(db, SETTING_KEY)
    current = await get_settings(db)
    for key in ("enabled", "nbi_url", "cwmp_url"):
        if key in body:
            # Null eksplisit bukan "tidak mengubah": skema PatchModel
            # menolaknya di pintu API, dan gerbang yang sama di sini
            # menjaga pemanggil non-router dari sukses palsu yang sama.
            if body[key] is None:
                raise ValidationAppError(
                    f"Field '{key}' must not be null; "
                    "omit that field if you do not want to change it")
            # enabled hanya bool sungguhan (putaran 115): string
            # "false" tersimpan truthy sehingga _client membaca
            # fitur aktif berlawanan dengan tampilan pengaturan.
            if key == "enabled":
                body[key] = _profile_bool(body[key], "enabled")
            elif not isinstance(body[key], str):
                raise ValidationAppError(f"Field '{key}' must be text")
            current[key] = body[key]
    _validate_service_url(current["nbi_url"], "NBI")
    _validate_service_url(current["cwmp_url"], "CWMP")
    await setting_repo.upsert_setting(
        db, SETTING_KEY, current, description="TR-069 GenieACS",
        updated_by=user.id)
    await db.commit()
    return current


async def _client(db: AsyncSession) -> acs.GenieAcsClient:
    cfg = await get_settings(db)
    if not cfg["enabled"]:
        raise ForbiddenError("TR-069 feature is disabled in settings")
    return acs.GenieAcsClient(str(cfg["nbi_url"]))


# ---------------------------------------------------------------- profil

def _description_out(value) -> str | None:
    """Description tersimpan -> bentuk kanonis jalur tulis profil.

    Domain tulis _apply_profile_body: spasi tepi dibuang, kosong
    menjadi None, panjang bentuk tersimpan maks 255, kontrol
    selain newline/tab ditolak. Baris warisan/suntingan manual
    di luar domain itu menjadi None (putaran 529, pola note
    putaran 514), bukan tampil apa adanya lalu ditolak 422 saat
    form menyimpannya kembali. Newline/tab di dalam teks tetap
    sah, jadi definisi teks opsional master yang menolak semua
    kontrol tidak dipakai di sini."""
    if not isinstance(value, str):
        return None
    desc = value.strip()
    if not desc or len(desc) > 255 or any(
            (ord(c) < 32 and c not in "\n\t") or ord(c) == 127
            for c in desc):
        return None
    return desc


def _profile_name_out(value):
    """Name tersimpan -> strip bila sah (domain tulis maks 100
    tanpa kontrol); di luar domain tampil apa adanya, teks wajib
    tidak dikarang (pola required_text_out putaran 541)."""
    if not isinstance(value, str):
        return value
    name = value.strip()
    if not name or len(name) > 100 or any(
            ord(c) < 32 or ord(c) == 127 for c in name):
        return value
    return name


def _acs_username_out(value) -> str | None:
    """Username ACS tersimpan -> token kanonis jalur tulis
    (_acs_token maks 100); opsional di luar domain menjadi None,
    bukan tampil lalu ditolak 422 saat form disimpan kembali."""
    if not isinstance(value, str):
        return None
    username = value.strip()
    if not username or len(username) > 100 or any(
            c.isspace() or ord(c) < 32 or ord(c) == 127
            for c in username) or "?" in username\
            or '"' in username or ";" in username:
        return None
    return username


def _acs_url_out(value) -> str:
    """acs_url tersimpan -> bentuk aman untuk respons profil.

    Jalur tulis menolak kredensial tertanam, query, dan fragment
    karena URL ini tampil ke manager (daftar profil, detail ONU),
    tetapi baris warisan/suntingan manual meneruskannya mentah:
    password tertanam ikut bocor (putaran 544). Nilai tanpa
    bagian rahasia tampil sesudah strip apa adanya (baris warisan
    tidak hilang); nilai berbagian rahasia/kontrol/melebihi kolom
    dibangun ulang dari skema, host, port, dan path yang aman
    saja, atau kosong bila originnya tidak bisa dinilai."""
    if not isinstance(value, str):
        return ""
    url = value.strip()
    from urllib.parse import urlsplit, urlunsplit

    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        return ""
    rahasia = parsed.username or parsed.password\
        or parsed.query or parsed.fragment
    from app.core.ipv4 import validate_url_host, validate_url_path

    try:
        # Hanya URL http/https berhost yang dinilai path-nya:
        # nilai warisan bukan URL ("acs.example:7547") tampil apa
        # adanya seperti sebelumnya, barisnya tidak hilang.
        if parsed.scheme in ("http", "https") and parsed.hostname:
            validate_url_path(parsed.path, "ACS")
        path_sah = True
    except StaticIpv4Error:
        # Path bukan URI sah (putaran 656): tampil apa adanya
        # membuat form yang menyimpannya kembali tertahan 422
        # validator simpan, jadi path rusak dibuang di bawah
        # seperti path berkontrol/quote/semicolon.
        path_sah = False
    if not rahasia and path_sah and len(url) <= 255 and '"' not in url\
            and ";" not in url and not any(
                c.isspace() or ord(c) < 32 or ord(c) == 127
                for c in url):
        return url
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return ""

    try:
        # Loopback dibiarkan tampil: yang dibuang bagian
        # rahasianya, bukan penilaian jalur tulisnya.
        validate_url_host(parsed.hostname, "ACS", allow_loopback=True)
    except StaticIpv4Error:
        return ""
    host = f"[{parsed.hostname}]" if ":" in parsed.hostname\
        else parsed.hostname
    netloc = f"{host}:{port}" if port is not None else host
    path = parsed.path
    if not path_sah or any(c.isspace() or ord(c) < 32 or ord(c) == 127
           for c in path) or '"' in path or ";" in path:
        path = ""
    out = urlunsplit((parsed.scheme, netloc, path, "", ""))
    if len(out) > 255:
        out = urlunsplit((parsed.scheme, netloc, "", "", ""))
    return out if len(out) <= 255 else ""


def _profile_out(p: Tr069Profile) -> dict:
    # has_password dari bacaan kolom gerbang/detail (putaran
    # 594) yang hanya menilai keberadaan password_enc di SQL;
    # entitas penuh jalur daftar/simpan tidak membawa atribut
    # itu dan dinilai dari nilainya seperti sebelumnya.
    has_password = getattr(p, "has_password", None)
    if has_password is None:
        has_password = p.password_enc is not None
    return {
        "id": p.id, "name": _profile_name_out(p.name),
        "acs_url": _acs_url_out(p.acs_url),
        "username": _acs_username_out(p.username),
        "has_password": has_password,
        "periodic_inform_interval": p.periodic_inform_interval,
        "mgmt_vlan": p.mgmt_vlan, "mgmt_priority": p.mgmt_priority,
        "vlan_mode": p.vlan_mode, "is_default": p.is_default,
        "is_active": p.is_active, "description": _description_out(p.description),
        "created_at": p.created_at, "updated_at": p.updated_at,
    }


async def list_profiles_page(db: AsyncSession, user: User, *,
                             limit=None, offset=0) -> tuple[list[dict], int]:
    """Halaman daftar profil TR-069 + total (putaran 286):
    jalur API terplafon MASTER_LIST_MAX tanpa limit,
    gerbang manager yang sama dengan list_profiles."""
    from app.core.pagination import master_limit_offset

    require_manager(user)
    limit, offset = master_limit_offset(limit, offset)
    # Halaman + total satu statement CTE (putaran 308 B2, pola
    # list_jobs_with_total): count terpisah membaca snapshot
    # lain dari halamannya, jadi profil yang dibuat/dihapus di
    # antara keduanya membuat X-Total-Count tidak menjumlah
    # ke baris yang disajikan. Ekor paginasi tetap membawa
    # total lewat baris berprofil NULL dari LEFT JOIN total.
    page = (select(Tr069Profile.id)
            .order_by(Tr069Profile.is_default.desc(),
                      Tr069Profile.name, Tr069Profile.id)
            .limit(limit).offset(offset).cte("page"))
    total_cte = (select(func.count().label("n"))
                 .select_from(Tr069Profile).cte("total"))
    stmt = (select(Tr069Profile, total_cte.c.n)
            .select_from(total_cte)
            .outerjoin(page, true())
            .outerjoin(Tr069Profile,
                       Tr069Profile.id == page.c.id)
            .order_by(Tr069Profile.is_default.desc(),
                      Tr069Profile.name, Tr069Profile.id))
    rows = list(await db.execute(stmt))
    if not rows:
        return [], 0
    total = int(rows[0][1] or 0)
    return [_profile_out(row[0]) for row in rows
            if row[0] is not None], total


async def _clear_default(db: AsyncSession, keep_id: int | None) -> None:
    stmt = update(Tr069Profile).values(is_default=False)
    if keep_id is not None:
        stmt = stmt.where(Tr069Profile.id != keep_id)
    await db.execute(stmt)


def _acs_token(value: str, label: str, max_len: int = 255) -> str:
    """Token tunggal perintah tr069-mgmt (cermin _validate_acs_token
    driver): URL/username/password ACS masuk perintah CLI apa adanya,
    jadi nilai ber-spasi, berkarakter kontrol, ber-'?', ber-'"',
    atau ber-';' harus ditolak 422 saat profil disimpan, bukan
    baru gagal sebagai job push di worker sesudah profil
    terlanjur tersimpan (paritas driver putaran 299 D2: builder
    menolak '"' dan ';', lapisan simpan lama meloloskannya).
    Batas panjang per kolom (username String(100), sisanya 255): batas seragam 255
    lama meloloskan username 101-255 karakter menjadi DataError
    kolom, bukan 422 berlabel field (putaran 115)."""
    value = value.strip()
    # Surogat tunggal bukan spasi/kontrol sehingga lolos cek di
    # bawah, tetapi tidak bisa dikodekan UTF-8: password ACS
    # meledak UnicodeEncodeError di encrypt_secret dan username
    # ditolak kolom Postgres, keduanya 500 bukan 422 berlabel
    # (paritas validator SSID/WPA putaran 288, putaran 613).
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise ValidationAppError(
            f"{label} is invalid: contains characters that "
            "cannot be encoded") from None
    if not value or len(value) > max_len or any(
            c.isspace() or ord(c) < 32 or ord(c) == 127
            for c in value) or "?" in value or '"' in value\
            or ";" in value:
        raise ValidationAppError(
            f"{label} is invalid: no spaces, control characters, "
            "question marks, quotes, or semicolons")
    return value


def _profile_bool(value, label: str) -> bool:
    """Bool sungguhan saja: bool("false") lama menjadi True sehingga
    profil yang diminta nonaktif tersimpan aktif (putaran 115)."""
    if not isinstance(value, bool):
        raise ValidationAppError(f"{label} must be true or false")
    return value


def _apply_profile_fields(p: Tr069Profile, body: dict, *, partial: bool) -> None:
    if not partial or "name" in body:
        # Gerbang terakhir service (putaran 115): nama di atas kolom
        # String(100) atau berkarakter kontrol sebelumnya tersimpan
        # apa adanya (DataError kolom atau nama berbaris baru yang
        # merusak daftar/log), padahal skema router membatasinya.
        raw_name = body.get("name")
        if not isinstance(raw_name, str):
            raise ValidationAppError("Profile name is required")
        name = raw_name.strip()
        if not name or len(name) > 100 or any(
                ord(c) < 32 or ord(c) == 127 for c in name):
            raise ValidationAppError(
                "Profile name must be 1-100 characters without control characters")
        p.name = name
    if not partial or "acs_url" in body:
        url = str(body.get("acs_url") or "").strip()
        # Cek awalan skema saja meloloskan host kosong dan port di
        # luar rentang (http://:99999): profil tersimpan lalu push
        # mengirim URL ACS yang tidak bisa dipakai ONU. Kredensial
        # tertanam juga ditolak validator yang sama: acs_url tampil
        # di respons profil, jadi password di dalam URL akan bocor
        # ke pembaca profil (putaran 97).
        # URL ini dikirim ke ONU (tr069-mgmt acs): loopback/
        # link-local dari ONU menunjuk ONU itu sendiri.
        _validate_service_url(url, "ACS", allow_loopback=False)
        p.acs_url = _acs_token(url, "URL ACS")
    # Pasangan kredensial ACS dinilai dari keadaan AKHIR: builder
    # hanya mengirim klausa validate bila username DAN password ada,
    # jadi pasangan pincang (salah satu saja) sebelumnya tersimpan
    # lalu push melaporkan sukses tanpa autentikasi terpasang.
    # Update yang tidak menyentuh kredensial pada profil pincang
    # lama (impor SmartOLT) tetap boleh: penolakan hanya untuk
    # pasangan pincang yang DIBUAT oleh simpan ini. Password null
    # eksplisit mengosongkan kata sandi (jalan keluar pasangan);
    # password kosong/absen berarti pertahankan yang tersimpan.
    old_username, old_has_password = p.username, p.password_enc is not None
    if not partial or "username" in body:
        raw_user = body.get("username")
        if raw_user is not None and not isinstance(raw_user, str):
            # str() koersi sebelumnya mengubah 123/True menjadi
            # kredensial "123"/"True" yang terkirim ke perangkat
            # (putaran 139).
            raise ValidationAppError("ACS Username must be text")
        p.username = _acs_token(raw_user, "Username ACS", 100)\
            if raw_user and raw_user.strip() else None
    if body.get("password") is not None\
            and not isinstance(body.get("password"), str):
        raise ValidationAppError("ACS Password must be text")
    if body.get("password"):
        p.password_enc = encrypt_secret(
            _acs_token(body["password"], "Password ACS"))
    elif partial and "password" in body and body["password"] is None:
        p.password_enc = None
    elif not partial:
        p.password_enc = None
    new_pair = (bool(p.username), p.password_enc is not None)
    old_pair = (bool(old_username), old_has_password)
    credentials_touched = (
        not partial or p.username != old_username
        or bool(body.get("password"))
        or (partial and "password" in body and body["password"] is None))
    if new_pair[0] != new_pair[1] and (credentials_touched
                                       or new_pair != old_pair):
        raise ValidationAppError(
            "ACS Username and Password must be paired: fill in "
            "both or clear both")
    # int() polos menerima bool (True menjadi 1) dan memotong float
    # pecahan diam-diam (2.9 menjadi 2), atau meledak ValueError
    # 500 untuk teks non-angka pada jalur dict mentah (impor).
    # strict_int menolak bool/float dan menjawab ValidationAppError
    # 422 yang jujur (putaran 51).
    if not partial or "periodic_inform_interval" in body:
        raw_interval = body.get("periodic_inform_interval")
        if partial and raw_interval is None:
            # Null eksplisit pada update sebelumnya mereset interval
            # ke 300 diam-diam; skema patch menolak null (field ini
            # bukan CLEARABLE).
            raise ValidationAppError(
                "Periodic inform interval must not be null")
        interval = 300 if raw_interval is None else _strict_int(raw_interval)
        if interval is None or not 30 <= interval <= 86400:
            raise ValidationAppError("Periodic inform interval must be 30..86400 seconds")
        p.periodic_inform_interval = interval
    if not partial or "mgmt_vlan" in body:
        vlan = body.get("mgmt_vlan")
        vlan_int = _strict_int(vlan) if vlan is not None else None
        if vlan is not None and (vlan_int is None or not 1 <= vlan_int <= 4094):
            raise ValidationAppError("Management VLAN must be 1..4094")
        p.mgmt_vlan = vlan_int
    if not partial or "mgmt_priority" in body:
        raw_pri = body.get("mgmt_priority")
        if partial and raw_pri is None:
            raise ValidationAppError("VLAN priority must not be null")
        pri = 2 if raw_pri is None else _strict_int(raw_pri)
        if pri is None or not 0 <= pri <= 7:
            raise ValidationAppError("VLAN priority must be 0..7")
        p.mgmt_priority = pri
    if not partial or "vlan_mode" in body:
        raw_mode = body.get("vlan_mode")
        if raw_mode is None and "vlan_mode" in body:
            raise ValidationAppError("VLAN mode must not be null")
        if raw_mode is not None and not isinstance(raw_mode, str):
            raise ValidationAppError(
                "VLAN mode must be management or internet")
        # ""/None pada create sebelumnya menjadi management
        # diam-diam; absen (kunci tidak ada) tetap default.
        mode = raw_mode if raw_mode is not None else "management"
        if mode not in ("management", "internet"):
            raise ValidationAppError("VLAN mode must be management or internet")
        p.vlan_mode = mode
    if p.vlan_mode == "management" and p.mgmt_vlan is None and body.get("require_vlan"):
        raise ValidationAppError("Management mode requires a management VLAN")
    if not partial or "is_active" in body:
        p.is_active = _profile_bool(body.get("is_active", True), "is_active")
    if not partial or "description" in body:
        raw_desc = body.get("description")
        if raw_desc is not None and not isinstance(raw_desc, str):
            raise ValidationAppError("Profile description must be text")
        desc = raw_desc.strip() if isinstance(raw_desc, str) else None
        # Batas kolom String(255) dan karakter kontrol dinilai di
        # service: deskripsi raksasa/NUL sebelumnya menjadi
        # DataError kolom, bukan 422 berlabel field (putaran 115).
        if desc and (len(desc) > 255 or any(
                (ord(c) < 32 and c not in "\n\t") or ord(c) == 127
                for c in desc)):
            raise ValidationAppError(
                "Profile description is at most 255 characters without "
                "control characters")
        p.description = desc or None


def _profile_conflict(exc: IntegrityError) -> ConflictError | None:
    """Pelanggaran unik/FK profil TR-069 menjadi 409 spesifik
    (putaran 91): sebelumnya flush/commit yang menabrak indeks
    unik nama/default jatuh ke handler global sebagai 409 generik
    "data bertentangan", operator tidak tahu field mana yang
    bentrok. SQLSTATE lain bukan konflik klien: kembalikan None
    supaya galat aslinya naik sebagai galat server."""
    constraint = integrity_constraint(exc) or ""
    if is_unique_violation(exc) and "uq_tr069_profiles_name" in constraint:
        return ConflictError("TR-069 profile name is already in use")
    if is_unique_violation(exc) and "uq_tr069_profiles_default" in constraint:
        return ConflictError(
            "Default TR-069 profile changed concurrently; refresh and try again")
    if is_fk_violation(exc):
        return ConflictError("TR-069 profile is still used by an ONU and cannot be deleted")
    if is_unique_violation(exc):
        return ConflictError("TR-069 profile conflicts with existing data")
    return None


_PROFILE_KEYS = {
    "name", "acs_url", "username", "password",
    "periodic_inform_interval", "mgmt_vlan", "mgmt_priority",
    "vlan_mode", "is_active", "is_default", "description",
    "require_vlan"}


def _require_profile_body(body) -> None:
    if not isinstance(body, dict):
        raise ValidationAppError("TR-069 profile body must be an object")
    unknown = set(body) - _PROFILE_KEYS
    if unknown:
        from app.core.exceptions import short_names

        raise ValidationAppError(
            f"Unknown TR-069 profile field: {short_names(unknown)}")
    if "require_vlan" in body\
            and not isinstance(body["require_vlan"], bool):
        raise ValidationAppError("require_vlan must be true or false")


def _reject_default_inactive(p: Tr069Profile) -> None:
    """Profil bawaan wajib aktif (putaran 181).

    Bawaan adalah profil yang ditawarkan pertama ke operator
    (urutan daftar + lencana Bawaan), tetapi push menolak profil
    nonaktif di enqueue maupun worker: bawaan yang nonaktif
    adalah janji yang tidak bisa dipakai. Ditolak 422 dari
    keadaan akhir simpan ini; baris lama yang sudah terlanjur
    bawaan+nonaktif tetap bisa diperbaiki (mengaktifkannya
    mengakhiri keadaan itu) dan edit tak terkait tidak
    ditolak, pola pasangan kredensial pincang di atas."""
    if p.is_default and not p.is_active:
        raise ValidationAppError(
            "The default profile must be active; activate this profile or "
            "make another profile the default")


async def create_profile(db: AsyncSession, body: dict, user: User) -> dict:
    require_superadmin(user)
    _require_profile_body(body)
    p = Tr069Profile()
    _apply_profile_fields(p, body, partial=False)
    p.is_default = _profile_bool(body.get("is_default", False), "is_default")
    # Dinilai SEBELUM default lama dibersihkan: create yang
    # ditolak tidak boleh ikut mematikan bawaan yang berjalan.
    _reject_default_inactive(p)
    # Indeks unik parsial satu-default: default lama dibersihkan
    # SEBELUM flush insert, kalau tidak INSERT kedua is_default=True
    # melanggar indeks dan menjawab 409 generik (pola VoIP
    # network_master_service, putaran 25).
    if p.is_default:
        await _clear_default(db, None)
    db.add(p)
    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        mapped = _profile_conflict(exc)
        if mapped is not None:
            raise mapped from exc
        raise
    await log_activity(db, action="tr069.profile_create", entity_type="tr069_profile",
                       entity_id=str(p.id), success=True, user_id=user.id)
    await db.commit()
    return _profile_out(p)


async def update_profile(db: AsyncSession, profile_id: int, body: dict,
                         user: User) -> dict:
    require_superadmin(user)
    _require_profile_body(body)
    profile_id = _payload_id(profile_id, "profile_id")
    # Kunci FOR UPDATE sejak baca tulis (pola speed profile):
    # push yang sedang CLI memegang FOR SHARE, jadi edit menunggu
    # lalu menilai keadaan segar, bukan menulis di tengah push.
    p = await db.scalar(
        select(Tr069Profile).where(Tr069Profile.id == profile_id)
        .with_for_update().execution_options(populate_existing=True))
    if p is None:
        raise NotFoundError(f"TR-069 profile {profile_id} not found")
    # Potret sebelum ubah untuk menekan log palsu (putaran 115):
    # PATCH tanpa perubahan efektif sebelumnya tetap menulis log
    # "tr069.profile_update" seolah ada perubahan, berlawanan
    # dengan definisi bersama core/changes yang dipakai service
    # lain. Password yang dikirim selalu dihitung perubahan
    # (ciphertext baru tidak bisa dibandingkan nilainya).
    before = {field: getattr(p, field) for field in (
        "name", "acs_url", "username", "periodic_inform_interval",
        "mgmt_vlan", "mgmt_priority", "vlan_mode", "is_active",
        "is_default", "description")}
    had_password = p.password_enc is not None
    was_default_inactive = bool(before["is_default"])\
        and not before["is_active"]
    _apply_profile_fields(p, body, partial=True)
    if "is_default" in body:
        # Nilai bukan bool ditolak, bukan diabaikan diam-diam
        # (putaran 115): "false" lama tidak mengubah apa pun
        # seolah PATCH berhasil.
        if _profile_bool(body["is_default"], "is_default"):
            # Keadaan akhir dinilai sebelum bawaan lain
            # dibersihkan (putaran 181): menjadikan profil
            # nonaktif bawaan ditolak tanpa mematikan bawaan
            # yang berjalan.
            if not p.is_active:
                raise ValidationAppError(
                    "The default profile must be active; activate this profile "
                    "or make another profile the default")
            await _clear_default(db, p.id)
            p.is_default = True
        else:
            p.is_default = False
    if not was_default_inactive:
        # Menonaktifkan profil bawaan yang berjalan juga
        # menciptakan keadaan yang sama (putaran 181).
        _reject_default_inactive(p)
    changed = any(getattr(p, field) != old for field, old in before.items())\
        or bool(body.get("password"))\
        or (p.password_enc is not None) != had_password
    if not changed:
        out = _profile_out(p)
        await db.rollback()
        return out
    await log_activity(db, action="tr069.profile_update", entity_type="tr069_profile",
                       entity_id=str(p.id), success=True, user_id=user.id)
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        mapped = _profile_conflict(exc)
        if mapped is not None:
            raise mapped from exc
        raise
    # updated_at adalah onupdate server: sesudah flush/commit
    # atributnya kedaluwarsa, dan _profile_out yang membacanya
    # memicu lazy-load sinkron di sesi async (MissingGreenlet
    # 500 sesudah perubahan terlanjur tersimpan, putaran 181).
    # Muat ulang barisnya supaya respons membaca nilai segar.
    await db.refresh(p)
    return _profile_out(p)


async def delete_profile(db: AsyncSession, profile_id: int, user: User) -> None:
    require_superadmin(user)
    profile_id = _payload_id(profile_id, "profile_id")
    # Kunci baris FOR UPDATE sebelum cek pemakaian: handler push
    # mengunci FOR SHARE baris yang sama selama CLI, jadi hapus
    # menunggu push selesai lalu menilai pemakaian dari keadaan
    # segar (409) alih-alih lolos sebelum tulis balik push commit
    # dan membuat commit worker menabrak FK sesudah perangkat berubah.
    p = await db.scalar(
        select(Tr069Profile).where(Tr069Profile.id == profile_id)
        .with_for_update().execution_options(populate_existing=True))
    if p is None:
        raise NotFoundError(f"TR-069 profile {profile_id} not found")
    in_use = await db.scalar(
        select(Onu.id).where(Onu.tr069_profile_id == profile_id,
                             Onu.deleted_at.is_(None)).limit(1))
    if in_use is not None:
        raise ConflictError(
            "Profile is still used by an active ONU; detach it from that ONU first")
    # FK tanpa ON DELETE SET NULL sejak migrasi e2130a000022
    # (putaran 91): rujukan baris ONU ter-soft-delete dikosongkan
    # dalam transaksi yang sama (pola detach master lain), dan
    # balapan push-profil yang menempelkan profil ke ONU aktif
    # sesudah cek di atas menabrak FK menjadi 409 jujur, bukan
    # terlepas diam-diam oleh SET NULL.
    detached = await master_data_repo.detach_deleted_onu_refs(
        db, Onu.tr069_profile_id, profile_id)
    try:
        await db.delete(p)
        await log_activity(db, action="tr069.profile_delete", entity_type="tr069_profile",
                           entity_id=str(profile_id), success=True, user_id=user.id,
                           after=({"detached_deleted_onu_refs": detached}
                                  if detached else None))
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        mapped = _profile_conflict(exc)
        if mapped is not None:
            raise mapped from exc
        raise


# ---------------------------------------------------------------- status

def _ip_serial_map(devices: list[dict]) -> dict[str, str]:
    """Peta IP manajemen -> serial ACS, hanya yang tak ambigu.

    Host ConnectionRequestURL yang diperebutkan lebih dari satu
    serial device dibuang: IP manajemen sewaan bisa berpindah
    pelanggan sementara device lama masih terdaftar di ACS, dan
    memilih serial terakhir membuat device pelanggan lama
    teratribusi ke ONU pelanggan baru (aksi reboot/refresh dari
    daftar menyasar CPE yang salah). Semantik sama dengan
    penjaga ambiguitas kunci ONU di _match_devices dan bukti
    PPPoE find_device_id (putaran 92)."""
    by_host: dict[str, set[str]] = {}
    for d in devices:
        _device_id, serial = acs.device_identity(d)
        if not serial:
            continue
        for root in ("InternetGatewayDevice", "Device"):
            url = acs.tree_get(
                d, f"{root}.ManagementServer.ConnectionRequestURL")
            if url:
                host = acs.cr_url_host(url)
                if host:
                    by_host.setdefault(host, set()).add(
                        ascii_upper(str(serial)))
                break
    return {host: next(iter(serials))
            for host, serials in by_host.items() if len(serials) == 1}


async def _match_devices(db: AsyncSession, user: User,
                         devices: list[dict]) -> dict[str, Onu]:
    """Cocokkan serial number ACS ke ONU dalam scope pengguna.

    Mengembalikan peta serial-terbaca (huruf besar, termasuk bentuk
    alt) ke ONU. Device ACS yang ONU-nya di luar scope tidak masuk
    peta, jadi pemanggil non-Superadmin tidak pernah melihatnya.

    Ambiguitas dinilai GLOBAL, bukan hanya dalam scope pemanggil
    (putaran 316): serial yang sama sah terdaftar di OLT dua
    Admin, dan bentuk lama menyaring kandidat ke scope lebih
    dulu sehingga penjaga ambigu hanya melihat satu kandidat
    dan device tenant lain teratribusi ke ONU pemanggil.
    Atribusi kini binding dulu: device terikat ke ONU aktif X
    hanya teratribusi ke X (dan hanya tampil bila X dalam
    scope); device tak terikat hanya teratribusi bila tepat
    satu ONU aktif di seluruh DB cocok dengan kuncinya.
    """
    scope = scope_olt_ids(user)
    # Keanggotaan scope pemenang atribusi dinilai kolom boolean
    # in_scope pada statement kandidat di bawah (putaran 578 E),
    # bukan materialisasi id scope sebagai statement tersendiri
    # di depan (putaran 316): subquery scope yang sama persis
    # dinilai per baris kandidat global, jadi status/daftar/
    # faults TR-069 ter-scope kehilangan satu round trip dan
    # daftar tanpa serial tidak membayar statement apa pun.
    # Peta diisi dari baris kandidat; Superadmin (scope None)
    # tanpa batas seperti sebelumnya.
    in_scope_by_id: dict[int, bool] = {}

    def _in_scope(onu: Onu) -> bool:
        return scope is None or in_scope_by_id.get(onu.id, False)

    # Kunci serial dilipat ASCII saja (putaran 665, pola 654):
    # str.upper() memetakan ß menjadi SS sehingga device ACS
    # ber-serial non-ASCII teratribusi ke ONU pelanggan lain.
    serials = {}
    for d in devices:
        # Identitas serial satu definisi dengan device_identity
        # (kedua akar model data), bukan bacaan IGD terpisah di sini.
        _device_id, serial = acs.device_identity(d)
        if serial:
            serials[ascii_upper(str(serial))] = d
    # Cadangan IP manajemen (keputusan 2026-12-05): serial pabrik
    # sebagian ONT tidak berhubungan dengan serial GPON, jadi host
    # ConnectionRequestURL yang persis IP manajemen ONU ikut
    # menjadi bukti kecocokan, selama IP itu tidak diperebutkan
    # lebih dari satu device.
    ip_to_serial = _ip_serial_map(devices)
    matched: dict[str, Onu] = {}
    if serials:
        # Saring serial di SQL (termasuk bentuk alt hex/vendor),
        # jangan muat semua entitas ONU ter-scope per permintaan.
        candidates = set(serials)
        for s in serials:
            # Dua arah: serial ACS bisa bentuk hex Huawei sedangkan
            # serial ONU bentuk HWTC (dan sebaliknya).
            for variant in (acs.alt_serial(s), acs.vendor_serial(s)):
                if variant:
                    candidates.add(variant)
        cond = func.upper(Onu.serial_number).in_(candidates)
        if ip_to_serial:
            # Host INET atas IP kanonis (putaran 661): kolom
            # ip_address sah ber-netmask (10.0.0.5/24) dan
            # kesamaan INET polos menilai netmask juga, jadi
            # baris pemegang ber-netmask tidak termuat dan
            # device-nya tak teratribusi atau teratribusi ke
            # pemegang polos saja. Indeks ekspresi
            # ix_onus_ip_host_active memberi cabang ini probe
            # indeks yang sama (BitmapOr cabang serial),
            # berbeda dengan CAST teks lama yang memaksa
            # pemindaian penuh.
            cond = or_(cond, func.host(Onu.ip_address).in_(
                set(ip_to_serial)))
        # Hanya kolom yang dibaca pencocokan dan daftar device
        # (id, serial, IP manajemen, nama, metode konfigurasi,
        # binding device): entitas penuh ikut menarik bytes
        # kredensial terenkripsi dan JSONB tiap ONU cocok pada
        # tiap muat status/daftar/faults TR-069 (putaran 57).
        # Kandidat dibaca GLOBAL tanpa saringan scope (putaran
        # 316): hitungan ambiguitas dan pemegang binding harus
        # melihat ONU tenant lain supaya device-nya tidak
        # teratribusi ke pemanggil; scope hanya menentukan
        # apakah pemenang atribusi boleh tampil.
        stmt = (select(Onu)
                .options(load_only(Onu.serial_number, Onu.ip_address,
                                   Onu.name, Onu.config_method, Onu.olt_id,
                                   Onu.genieacs_device_id))
                .where(Onu.deleted_at.is_(None), cond))
        if scope is not None:
            stmt = stmt.add_columns(
                Onu.olt_id.in_(scope).label("in_scope"))
        # Kunci ambigu (serial sama di dua OLT dalam scope, atau IP
        # manajemen sama dipakai dua ONU) tidak boleh memilih ONU
        # sembarang menurut urutan baris DB: device akan teratribusi
        # ke pelanggan yang salah. Kunci dengan lebih dari satu ONU
        # kandidat dibuang dari peta (device tampil tak teratribusi,
        # semantik sama dengan resolusi serial batch histori).
        by_key: dict[str, dict[int, Onu]] = {}
        ip_claims: list[tuple[str, Onu]] = []
        bound_onu_by_device: dict[str, Onu] = {}
        if scope is None:
            rows = (await db.execute(stmt)).scalars().all()
        else:
            rows = []
            for onu, in_scope in await db.execute(stmt):
                in_scope_by_id[onu.id] = bool(in_scope)
                rows.append(onu)
        for onu in rows:
            bound_id = getattr(onu, "genieacs_device_id", None)
            if bound_id:
                bound_onu_by_device[str(bound_id)] = onu
        device_ids_by_key: dict[str, list[str]] = {}
        for d in devices:
            dev_id, dev_serial = acs.device_identity(d)
            if dev_id and dev_serial:
                device_ids_by_key.setdefault(
                    ascii_upper(str(dev_serial)), []).append(str(dev_id))

        def _bound_winner(k: str) -> Onu | None:
            # Device terikat menentukan atribusi kuncinya: pemegang
            # binding aktif adalah pemiliknya, bukan kandidat
            # serial mana pun. Pemegang di luar scope berarti
            # kunci ini tidak teratribusi ke pemanggil sama sekali.
            for dev_id in device_ids_by_key.get(k, []):
                holder = bound_onu_by_device.get(dev_id)
                if holder is not None:
                    return holder if _in_scope(holder) else None
            return None

        def _key_has_bound_device(k: str) -> bool:
            return any(dev_id in bound_onu_by_device
                       for dev_id in device_ids_by_key.get(k, []))

        for onu in rows:
            key = ascii_upper(onu.serial_number or "")
            keys = [key] if key in serials else []
            # Pemetaan hasil juga dua arah: ONU berserial hex harus
            # menemukan device ACS berserial HWTC lewat vendor_serial,
            # bukan hanya alt_serial (cacat putaran 40: arah ini
            # hilang sehingga Admin kehilangan device-nya sendiri).
            for variant in (acs.alt_serial(key), acs.vendor_serial(key)):
                if variant and variant in serials:
                    keys.append(variant)
            for k in keys:
                by_key.setdefault(k, {})[onu.id] = onu
            onu_ip = acs.canonical_ip(onu.ip_address) or ""
            if onu_ip and onu_ip in ip_to_serial:
                ip_claims.append((ip_to_serial[onu_ip], onu))
        serial_matched_ids: set[int] = set()
        for k, candidates in by_key.items():
            if _key_has_bound_device(k):
                winner = _bound_winner(k)
                if winner is not None:
                    matched[k] = winner
                    serial_matched_ids.add(winner.id)
            elif len(candidates) == 1:
                only = next(iter(candidates.values()))
                if _in_scope(only):
                    matched[k] = only
                    serial_matched_ids.add(only.id)
        # Cadangan IP hanya untuk ONU yang tidak punya device
        # cocok-serial dan hanya ke kunci serial yang tidak
        # diklaim jalur serial (putaran 291 D4): bentuk lama
        # menambahkan kunci IP ke ONU yang sama dengan kunci
        # serialnya, sehingga device tak dikenal yang host IP
        # manajemennya kebetulan IP ONU ini (lease berpindah)
        # teratribusi ke ONU ini juga — daftar device/faults
        # menampilkan CPE pelanggan lain sebagai miliknya dan
        # scope-nya bocor ke admin ter-scope ONU ini.
        # Kunci yang diklaim jalur serial dinilai dari potret
        # sebelum klaim IP masuk: kunci IP yang sama dari dua
        # ONU harus tetap ambigu dan dibuang di bawah, bukan
        # dimenangkan klaim IP pertama yang kebetulan masuk.
        serial_keys = set(by_key)
        for k, onu in ip_claims:
            if onu.id in serial_matched_ids or k in serial_keys:
                continue
            by_key.setdefault(k, {})[onu.id] = onu
        for k, candidates in by_key.items():
            if k in matched:
                continue
            if _key_has_bound_device(k):
                winner = _bound_winner(k)
                if winner is not None:
                    matched[k] = winner
            elif len(candidates) == 1:
                only = next(iter(candidates.values()))
                if _in_scope(only):
                    matched[k] = only
    return matched


def _winning_device_ids(devices: list[dict],
                        matched: dict[str, Onu]) -> set[str]:
    """Device pemenang per kunci serial teratribusi (putaran 316).

    Satu CPE bisa terdaftar dua kali di ACS (product class
    berubah sesudah firmware): record basi tidak boleh ikut
    teratribusi ke ONU yang sama di daftar/faults/status.
    Pemenang adalah device terikat ONU cocoknya; tanpa binding,
    aturan _pick_verified_device jalur aksi (rank serial lalu
    _lastInform terbaru, seri ambigu tanpa pemenang)."""
    # Kelompok per serial kanonis (putaran 316): record CPE
    # yang sama bisa melaporkan bentuk hex 48575443xxxx pada
    # satu record dan HWTCxxxx pada record lain; mengelompokkan
    # bentuk mentahnya membuat keduanya menang sendiri-sendiri
    # dan cek binding tidak menolong karena device terikat
    # berada di kelompok bentuk satunya. vendor_serial
    # memetakan kedua bentuk ke identitas yang sama, sama
    # seperti penilaian _match_devices.
    def _canon(serial: str) -> str:
        return acs.vendor_serial(serial) or serial

    matched_canon = {_canon(k): onu for k, onu in matched.items()}
    by_serial: dict[str, list[tuple[str, str, dict]]] = {}
    for d in devices:
        device_id, serial_raw = acs.device_identity(d)
        serial = ascii_upper(str(serial_raw or ""))
        if serial and device_id:
            by_serial.setdefault(_canon(serial), []).append(
                (str(device_id), serial, d))
    winners: set[str] = set()
    for canon, group in by_serial.items():
        onu = matched_canon.get(canon)
        if onu is None:
            continue
        bound = str(getattr(onu, "genieacs_device_id", None) or "")
        ids = [dev_id for dev_id, _serial, _raw in group]
        if bound and bound in ids:
            winners.add(bound)
            continue
        if len(group) == 1:
            winners.add(group[0][0])
            continue
        onu_serial = ascii_upper(onu.serial_number or "")
        picked = acs._pick_verified_device([
            (0 if serial == onu_serial else 1, dev_id, raw)
            for dev_id, serial, raw in group])
        if picked is not None:
            winners.add(picked[0])
    return winners


async def _scoped_device_ids(db: AsyncSession, user: User,
                             devices: list[dict]) -> set[str] | None:
    """ID device ACS yang boleh dilihat pengguna; None = tanpa batas
    (Superadmin). Non-Superadmin hanya device yang cocok ke ONU
    dalam scope-nya; device tak dikenal tetap wilayah Superadmin."""
    if scope_olt_ids(user) is None:
        return None
    matched = await _match_devices(db, user, devices)
    # Hanya device pemenang per serial (putaran 316): record
    # basi berserial sama tidak ikut masuk scope faults/status.
    return _winning_device_ids(devices, matched)


async def status(db: AsyncSession, user: User) -> dict:
    # Gerbang peran service cermin router manager (putaran 121).
    require_manager(user)
    cfg = await get_settings(db)
    client = acs.GenieAcsClient(str(cfg["nbi_url"]))
    # Transaksi baca diakhiri sebelum HTTP NBI (putaran 158 C2,
    # pola E-02/E-15 panel TR-069): probe layanan + unduhan
    # device health() dan faults() sesudahnya tidak boleh
    # menahan koneksi pool sesi request selama ACS lambat.
    await db.commit()
    health = await client.health()
    online_24h = 0
    faults_count = 0
    device_count = health["device_count"]
    if health["nbi_ok"]:
        try:
            devices = health.get("devices") or []
            allowed = await _scoped_device_ids(db, user, devices)
            if allowed is not None:
                devices = [d for d in devices
                           if str(d.get("_id") or "") in allowed]
                device_count = len(devices)
            # Umur dinilai dua sisi (putaran 481, pola heartbeat
            # worker putaran 426): cap _lastInform masa depan
            # (jam ACS melompat, record basi/manual) berumur
            # negatif dan lolos batas bawah saja selamanya
            # sampai cap itu lewat, mengklaim device online
            # dalam 24 jam padahal capnya belum terjadi.
            now = datetime.now(UTC)
            cutoff = now - timedelta(hours=24)
            for d in devices:
                ts = acs.parse_last_inform(d.get("_lastInform"))
                if ts is not None and cutoff < ts <= now:
                    online_24h += 1
            # Hitungan faults eksak dari himpunan lengkap hasil
            # paginasi klien (putaran 190): plafon 5000 lama
            # membuat hitungan di atas plafon itu kurang diam-
            # diam, kelas ketidakjujuran yang sama dengan plafon
            # 200 sebelum putaran 25. Jalur ter-scope menanyakan
            # ACS per device (putaran 121) supaya paginasi
            # berlaku atas himpunan ter-scope.
            # _scoped_device_ids di atas membuka transaksi baca
            # baru; akhiri lagi sebelum HTTP faults supaya
            # koneksi pool tidak tertahan selama unduhannya.
            await db.commit()
            if allowed is not None:
                faults = (await client.faults(None, device_ids=allowed)
                          if allowed else [])
            else:
                faults = await client.faults(None)
            faults_count = len(faults)
        except acs.AcsError:
            health["nbi_ok"] = False
    # count() bukan count(id): hasil sama (PK non-null), dan
    # indeks parsial ix_onus_tr069_method_active menjawabnya
    # index-only tanpa kunjungan heap per baris TR-069.
    count_stmt = select(func.count()).select_from(Onu).where(
        Onu.config_method == "tr069", Onu.deleted_at.is_(None))
    scope = scope_olt_ids(user)
    if scope is not None:
        count_stmt = count_stmt.where(Onu.olt_id.in_(scope))
    tr069_count = await db.scalar(count_stmt)
    return {
        "enabled": cfg["enabled"], "cwmp_url": cfg["cwmp_url"],
        "nbi_url": cfg["nbi_url"], "services": health["services"],
        "nbi_ok": health["nbi_ok"], "device_count": device_count,
        "online_24h": online_24h, "faults_count": faults_count,
        "tr069_onu_count": tr069_count or 0,
    }


async def _device_candidates(db: AsyncSession, user: User) -> list[tuple]:
    """Kandidat daftar device ter-scope terurut, tanpa ringkasan baris.

    Penyaringan scope dan pengurutan hanya butuh identitas device
    (device_id + serial dari device_identity) dan ONU cocoknya;
    ringkasan baris (device_list_row) dibangun pemanggil hanya
    untuk baris yang benar-benar tampil (B256-2). Kunci urutan
    sama persis dengan bentuk lama yang mengurutkan baris jadi:
    (ONU kosong, serial ringkasan, device id ringkasan), dan
    ringkasan mengambil keduanya dari device_identity lewat
    _text_or_none yang sama.
    """
    # Gerbang peran service cermin router manager (putaran 121).
    require_manager(user)
    client = await _client(db)
    # Transaksi baca diakhiri sebelum HTTP NBI (pola status()
    # putaran 158): _client membaca settings pada sesi ini, dan
    # unduhan daftar device ter-paginasi tidak boleh menahan
    # koneksi pool sesi request selama ACS lambat.
    # expire_on_commit=False: tidak ada atribut yang dibutuhkan
    # dari bacaan settings sesudah titik ini.
    await db.commit()
    devices = await client.list_devices()
    matched = await _match_devices(db, user, devices)
    # Non-Superadmin hanya melihat device yang cocok ke ONU dalam
    # scope-nya (putaran 28): device tenant lain dan device tak
    # dikenal tidak bocor nomor seri dan device id-nya.
    scoped = scope_olt_ids(user) is not None
    # Record basi berserial sama tidak teratribusi (putaran
    # 316): hanya device pemenang per serial yang membawa ONU
    # cocoknya; record lain tampil tanpa atribusi (Superadmin)
    # atau tersaring keluar (ter-scope).
    winners = _winning_device_ids(devices, matched)
    candidates = []
    for d in devices:
        # Saring scope dari identitas dulu (putaran 57): ringkasan
        # penuh hanya dibangun untuk device yang benar-benar tampil,
        # bukan untuk device tenant lain yang akan dibuang.
        device_id, serial_raw = acs.device_identity(d)
        serial = ascii_upper(str(serial_raw or ""))
        onu = matched.get(serial) if str(device_id or "") in winners\
            else None
        if scoped and onu is None:
            continue
        candidates.append((d, onu, serial_raw, device_id))
    # Penentu seri device_id (putaran 238): dua device berserial
    # sama (terdaftar ulang di ACS) atau sama-sama tanpa serial
    # sebelumnya berurutan mengikuti urutan kembalian ACS yang
    # tidak berparameter sort, jadi urutan daftar bisa berganti
    # walau datanya sama.
    candidates.sort(key=lambda c: (
        c[1] is None,
        str(acs._text_or_none(c[2]) or ""),
        str(acs._text_or_none(c[3]) or "")))
    return candidates


def _device_row(d, onu) -> dict:
    # Baris daftar hanya menampilkan skalar identitas/DeviceInfo:
    # ringkasan penuh membangun seluruh kartu per device yang
    # langsung dibuang (putaran 102 E, nilai identik).
    summary = acs.device_list_row(d)
    return {
        # Skema respons mewajibkan str: device tanpa _id
        # terbaca menjadi string kosong, bukan ValidationError
        # yang menjatuhkan daftar (putaran 154).
        "device_id": summary["device_id"] or "",
        "serial_number": summary["serial_number"],
        "manufacturer": summary["manufacturer"],
        "model": summary["model"] or summary["product_class"],
        "software_version": summary["software_version"],
        "last_inform": summary["last_inform"],
        "optical_power": summary["optical_power"],
        "onu_id": onu.id if onu else None,
        "onu_name": onu.name if onu else None,
        "config_method": onu.config_method if onu else None,
    }


async def list_devices_page(db: AsyncSession, user: User,
                            limit=None, offset=0) -> tuple[list[dict], int]:
    """Halaman daftar device + total ter-scope (B256-2).

    Bentuk lama router memotong daftar sesudah service membangun
    ringkasan semua device ter-scope, jadi limit=50 tetap
    membayar ringkasan ribuan device. Kini halaman dipotong dari
    kandidat terurut dan device_list_row hanya berjalan untuk
    baris halaman; total adalah jumlah kandidat ter-scope.
    limit None = seluruh daftar seperti sebelumnya (A253-4),
    kini terplafon MASTER_LIST_MAX pada jalur API
    (putaran 286); total tetap jumlah kandidat ter-scope.
    """
    from app.core.pagination import master_limit_offset

    limit, offset = master_limit_offset(limit, offset, explicit_max=1000)
    candidates = await _device_candidates(db, user)
    page = candidates[offset:offset + limit]
    return ([_device_row(d, onu) for d, onu, _s, _i in page],
            len(candidates))


async def list_faults_page(db: AsyncSession, user: User,
                           limit: int = 50,
                           offset: int = 0) -> tuple[list[dict], int]:
    # Cermin router GET /api/settings/tr069/faults (limit 1..200)
    # sebelum klien ACS dibuat: limit negatif sebelumnya memotong
    # daftar ter-scope dari ujung yang salah ([: -1] membuang fault
    # terakhir) dan limit 0 menjawab daftar kosong diam-diam,
    # sedangkan jalur Superadmin meneruskannya ke cache faults
    # GenieACS yang memotong dengan cara yang sama.
    limit, offset = require_limit_offset(limit, offset, limit_max=200)
    # Gerbang peran service cermin router manager (putaran 121).
    require_manager(user)
    client = await _client(db)
    # Transaksi baca diakhiri sebelum HTTP NBI (pola status()
    # putaran 158): _client membaca settings pada sesi ini, dan
    # unduhan faults ter-paginasi tidak boleh menahan koneksi
    # pool sesi request selama ACS lambat.
    await db.commit()
    # Ambil himpunan lengkap lalu urutkan menurun menurut
    # timestamp sebelum memotong (putaran 121, dilengkapi
    # paginasi putaran 190): bentuk lama meneruskan limit ke
    # NBI/cache yang melayani awalan urutan ACS mentah, sehingga
    # fault terbaru berhenti tampil begitu total fault melewati
    # limit, dan plafon 5000 sesudahnya tetap memotong himpunan
    # secara diam-diam di atas plafon itu. Query per device
    # membuat himpunan lengkap berlaku atas cakupan ter-scope.
    # Timestamp tak terbaca jatuh ke ujung (epoch) tanpa
    # meledakkan pengurutan.
    if scope_olt_ids(user) is None:
        faults = await client.faults(None)
    else:
        devices = await client.list_devices()
        allowed = await _scoped_device_ids(db, user, devices) or set()
        # _scoped_device_ids membuka transaksi baca baru; akhiri
        # lagi sebelum HTTP faults (pola status()).
        await db.commit()
        faults = (await client.faults(None, device_ids=allowed)
                  if allowed else [])
    epoch = datetime.min.replace(tzinfo=UTC)
    # Penentu seri _id (putaran 238): fault ber-timestamp sama
    # (satu siklus inform, atau timestamp tak terbaca yang jatuh
    # ke epoch) sebelumnya berurutan mengikuti urutan mentah NBI
    # tanpa parameter sort, sehingga himpunan yang masuk
    # potongan [:limit] bisa berganti sesudah cache kedaluwarsa
    # walau datanya sama. _id menurun searah timestamp.
    faults = sorted(
        faults,
        key=lambda f: (
            acs.parse_last_inform(f.get("timestamp")) or epoch,
            str(f.get("_id") or "")),
        reverse=True)
    # Total sebelum pemotongan halaman (putaran 296): bentuk
    # lama memotong [:limit] tanpa menyampaikan total, jadi
    # fault lebih tua dari limit tidak terjangkau dan klien
    # tidak bisa membedakan ACS bersih dari daftar terpotong.
    total = len(faults)
    faults = faults[offset:offset + limit]
    # Skalar baris dinilai bentuknya di sini (putaran 154):
    # nilai mentah ACS (code int 9007, timestamp int, retries
    # float/bool) sebelumnya meneruskan ke skema respons dan
    # satu fault rusak menjatuhkan seluruh daftar dengan
    # ValidationError 500, atau bool menyamar retries 1.
    def _text(value):
        # Batas yang sama dengan _acs_text skema (putaran 277):
        # float inf/NaN menjadi teks "inf" dan int raksasa
        # menjadi string tanpa batas adalah nilai karangan,
        # bukan teks perangkat.
        if isinstance(value, str):
            return value
        if isinstance(value, bool):
            return None
        if isinstance(value, int):
            return str(value) if abs(value) < 10 ** 18 else None
        if isinstance(value, float):
            return str(value) if math.isfinite(value) else None
        return None

    def _retries(value):
        # Batas AcsCounter yang sama dengan penghitung ACS lain
        # (putaran 277): retries negatif atau di atas 2^53-1
        # (termasuk float integral 1e300 menjadi int 300 digit)
        # tidak terbaca, bukan angka mustahil di panel.
        if isinstance(value, bool):
            return None
        if isinstance(value, int):
            number = value
        elif isinstance(value, float) and math.isfinite(value) \
                and value.is_integer():
            number = int(value)
        else:
            return None
        return number if 0 <= number <= 2 ** 53 - 1 else None

    # Pesan dan detail fault adalah teks perangkat: fault
    # setParameterValues 9007 bisa menggemakan nilai yang
    # ditolak (kunci WiFi, password PPPoE). Jalur task sudah
    # meredaksi teks fault yang sama (putaran 152 D1); daftar
    # fault UI meneruskannya mentah ke respons (putaran 212
    # D4). Redaksi mendahului pemotongan, dan detail diredaksi
    # rekursif supaya struktur nilai parameter tidak lolos
    # lewat objek mentahnya.
    from app.drivers.errors import (
        is_secret_key_name,
        pair_name_is_secret,
        redact_secrets,
    )

    def _redacted_detail(value, depth: int = 0):
        if isinstance(value, str):
            return redact_secrets(value)[:500]
        if isinstance(value, dict) and depth < 4:
            # Kunci ikut diredaksi dan dipotong (putaran 265):
            # kunci dict dari pohon rusak bisa membawa teks
            # rahasia atau panjang tanpa batas ke respons.
            # Nilai berkunci rahasia disensor sensor nama kunci
            # terstruktur yang sama dengan payload job
            # (putaran 287 D2): redaksi teks bebas tidak
            # mengenali nilai telanjang {"Password": "x"}
            # karena tidak ada kata kunci/pemisah di nilainya.
            # Pasangan {path, value} berpath rahasia disensor
            # dengan pola _scrub_value yang sama.
            path_secret = is_secret_key_name(value.get("path"))
            # Kunci nama selain "path" dinilai definisi
            # bersama yang sama (342 C342-1).
            path_secret = path_secret or pair_name_is_secret(value)
            out = {}
            for k, v in list(value.items())[:20]:
                key = redact_secrets(str(k))[:200]
                if is_secret_key_name(k) or (path_secret and k == "value"):
                    out[key] = None
                else:
                    out[key] = _redacted_detail(v, depth + 1)
            return out
        if isinstance(value, list) and depth < 4:
            # Tripel parameterValues GenieACS [path, value, type]:
            # elemen nilai tripel berpath rahasia disensor
            # (putaran 287 D2); daftar lain diredaksi per elemen.
            if len(value) >= 2 and isinstance(value[0], str) \
                    and is_secret_key_name(value[0]):
                return [_redacted_detail(value[0], depth + 1), None] + [
                    _redacted_detail(v, depth + 1) for v in value[2:20]]
            return [_redacted_detail(v, depth + 1) for v in value[:20]]
        if isinstance(value, bool) or value is None:
            return value
        if isinstance(value, int):
            # Batas aman JSON klien yang sama dengan _acs_int
            # (putaran 265): int raksasa kehilangan presisi di
            # JSON.parse frontend dan tampil bergeser.
            return value if -(2 ** 53 - 1) <= value <= 2 ** 53 - 1 else None
        if isinstance(value, float):
            # inf/NaN dari NBI rusak meledakkan render JSON
            # Starlette (allow_nan=False) dan menjatuhkan
            # seluruh daftar fault menjadi 500.
            return value if math.isfinite(value) else None
        return redact_secrets(str(value))[:500]

    def _message(value):
        text = _text(value)
        return redact_secrets(text)[:500] if text is not None else None

    def _field(value):
        # Field identitas baris fault adalah teks perangkat
        # juga: redaksi dan potongan yang sama dengan kunci
        # detail (putaran 265/277), bukan string tanpa batas.
        text = _text(value)
        return redact_secrets(text)[:200] if text is not None else None

    return [{
        "id": _field(f.get("_id")), "device_id": _field(f.get("device")),
        "code": _field(f.get("code")), "message": _message(f.get("message")),
        "detail": _redacted_detail(f.get("detail")),
        "timestamp": _field(f.get("timestamp")),
        "retries": _retries(f.get("retries")),
    } for f in faults], total


# ---------------------------------------------------------------- per ONU

async def _scoped_onu(db: AsyncSession, onu_id: int, user: User) -> Onu:
    # Id ketat di pintu bersama detail dan aksi TR-069 (putaran 121).
    onu_id = _payload_id(onu_id, "onu_id")
    # Satu query ter-scope (putaran 57): pasangan get_serial_by_id +
    # get_active lama membayar dua round trip per permintaan detail
    # dan aksi TR-069 untuk baris yang sama.
    onu = await onu_repo.get_scoped_onu(db, onu_id, scope_olt_ids(user))
    if onu is None:
        raise NotFoundError(f"ONU {onu_id} not found")
    return onu


async def _active_genieacs_holder(
        db: AsyncSession, device_id: str,
        exclude_onu_id: int) -> int | None:
    """Id ONU aktif lain pemegang device GenieACS ini, atau None.

    Satu device hanya boleh terikat ke satu ONU aktif
    (putaran 274): penulis binding memeriksa pemegang lain di
    bawah lock_acs_device yang sama, dan indeks unik parsial
    ix_onus_genieacs_device_active menjadi penegak terakhir
    balapan antartransaksi. Tanpa pemeriksaan ini binding
    kedua menimpa makna binding pertama dan aksi ACS satu
    baris menyasar CPE pelanggan baris lain.
    """
    return await db.scalar(
        select(Onu.id).where(
            Onu.genieacs_device_id == device_id,
            Onu.deleted_at.is_(None),
            Onu.id != exclude_onu_id).limit(1))


async def _device_foreign(db: AsyncSession, onu: Onu, device_id: str,
                          raw: dict, client: acs.GenieAcsClient,
                          mgmt_ip: str | None) -> str | None:
    """Alasan device ter-resolusi bukan milik ONU ini, atau None.

    Resolusi _verified_device membuktikan kecocokan serial/IP/
    PPPoE terhadap ONU ini, tetapi serial yang sama sah
    terdaftar di OLT Admin lain (putaran 316): tanpa penjaga
    ini panel TR-069 ONU tenant B menampilkan pohon CPE tenant
    A lengkap dengan kredensial PPPoE/WiFi-nya, dan aksi tulis
    B menyasar CPE A. Alasan "holder": terikat ke ONU aktif
    lain. Alasan "ambiguous": tak terikat dan bukti
    kecocokannya ambigu secara global (lebih dari satu ONU
    aktif cocok dengan bukti yang sama: varian serial, IP
    manajemen, atau username PPPoE), atau bukti PPPoE positif
    milik pelanggan lain. Device terikat ke ONU ini sendiri
    tidak asing. Panel dan hapus-device memperlakukan semua
    alasan sebagai belum terdaftar; jalur tulis mempertahankan
    pesan panduan lama khusus alasan holder."""
    if await _active_genieacs_holder(db, device_id, onu.id) is not None:
        return "holder"
    if onu.genieacs_device_id == device_id:
        return None
    serial_matches = getattr(client, "serial_matches", None)
    if serial_matches is None:
        # Klien palsu tes lama tanpa pencocokan serial (pola
        # toleransi _verified_device): bukti holder di atas
        # adalah satu-satunya penilaian yang bisa dibuat.
        return None
    # Bukti positif milik pelanggan PPPoE lain menolak device
    # walau serialnya cocok (fase serial find_device_id tidak
    # menilai konflik ini; fase IP/PPPoE-nya menilai sesudah
    # refresh). Device terikat ke ONU ini sudah lolos di atas,
    # jadi username basi pohon terikat tidak ikut tertolak.
    pppoe_conflicts = getattr(client, "pppoe_conflicts", None)
    if pppoe_conflicts is not None and pppoe_conflicts(
            getattr(onu, "pppoe_username", None), raw):
        return "ambiguous"
    if serial_matches(onu.serial_number, raw):
        serial = ascii_upper(onu.serial_number or "")
        variants = {serial}
        for variant in (acs.alt_serial(serial), acs.vendor_serial(serial)):
            if variant:
                variants.add(ascii_upper(variant))
        count = await db.scalar(
            select(func.count()).select_from(Onu).where(
                Onu.deleted_at.is_(None),
                func.upper(Onu.serial_number).in_(variants)))
        return None if int(count or 0) == 1 else "ambiguous"
    ip_matches = getattr(client, "ip_matches", None)
    if mgmt_ip and ip_matches is not None and ip_matches(mgmt_ip, raw):
        # Host INET, bukan kesamaan INET polos (putaran 661):
        # pemegang ber-netmask (10.0.0.5/24) tidak terhitung
        # bentuk lama, jadi IP yang diperebutkan dua ONU
        # terhitung satu dan device asing dinilai tak ambigu.
        count = await db.scalar(
            select(func.count()).select_from(Onu).where(
                Onu.deleted_at.is_(None),
                func.host(Onu.ip_address) == mgmt_ip))
        return None if int(count or 0) == 1 else "ambiguous"
    username = getattr(onu, "pppoe_username", None)
    pppoe_matches = getattr(client, "pppoe_matches", None)
    if username and pppoe_matches is not None\
            and pppoe_matches(username, raw):
        count = await db.scalar(
            select(func.count()).select_from(Onu).where(
                Onu.deleted_at.is_(None),
                Onu.pppoe_username == username))
        return None if int(count or 0) == 1 else "ambiguous"
    return "ambiguous"


async def onu_detail(db: AsyncSession, onu_id: int, user: User) -> dict:
    # Gerbang peran service cermin router manager (putaran 121).
    require_manager(user)
    onu = await _scoped_onu(db, onu_id, user)
    profile = None
    if onu.tr069_profile_id:
        # Panel hanya menampilkan profil (putaran 594): kolom
        # _profile_out dibaca langsung dan keberadaan password
        # dinilai di SQL, nilai password_enc tidak ikut termuat
        # seperti db.get entitas penuh sebelumnya. Baris hilang
        # tetap profile None.
        row = (await db.execute(
            select(Tr069Profile.id, Tr069Profile.name,
                   Tr069Profile.acs_url, Tr069Profile.username,
                   Tr069Profile.password_enc.is_not(None)
                   .label("has_password"),
                   Tr069Profile.periodic_inform_interval,
                   Tr069Profile.mgmt_vlan,
                   Tr069Profile.mgmt_priority,
                   Tr069Profile.vlan_mode, Tr069Profile.is_default,
                   Tr069Profile.is_active, Tr069Profile.description,
                   Tr069Profile.created_at, Tr069Profile.updated_at)
            .where(Tr069Profile.id == onu.tr069_profile_id))).first()
        profile = _profile_out(SimpleNamespace(
            id=row.id, name=row.name, acs_url=row.acs_url,
            username=row.username, has_password=row.has_password,
            periodic_inform_interval=row.periodic_inform_interval,
            mgmt_vlan=row.mgmt_vlan, mgmt_priority=row.mgmt_priority,
            vlan_mode=row.vlan_mode, is_default=row.is_default,
            is_active=row.is_active, description=row.description,
            created_at=row.created_at, updated_at=row.updated_at)) \
            if row is not None else None
    device = None
    section_ts: dict[str, int | None] = {}
    acs_error = None
    # Potret keadaan sebelum resolusi NBI: tulisan id sesudah
    # resolusi hanya sah bila metode dan id belum berubah dari
    # potret ini (guard di bawah).
    snap_method = onu.config_method
    snap_device_id = onu.genieacs_device_id
    try:
        client = await _client(db)
        mgmt_ip = await _onu_mgmt_ip(db, onu)
        # E-02/E-15: transaksi baca diakhiri sebelum HTTP NBI
        # supaya sesi tidak menahan koneksi pool selama ACS lambat
        # atau mati (pola release_db_before_http jalur derive).
        # expire_on_commit=False: atribut onu tetap terbaca sesudah
        # commit untuk pencocokan serial di _verified_device.
        await db.commit()
        # Jalur request panel TR-069: resolusi berbatas total 8
        # detik; NBI lambat menjawab acs_error jujur, bukan
        # menahan GET puluhan detik. Cabang refresh device basi
        # dimatikan di jalur ini (putaran 72 E): ia mengirim POST
        # refreshObject ke CPE lain, efek samping tulis yang tidak
        # boleh dipicu GET panel; jalur job/derive tetap
        # menjalankannya.
        # Proyeksi panel (perintah pemilik 2026-12-09): panel hanya
        # membaca subtree ringkasannya, jadi pohon penuh 420 KB
        # tidak perlu diunduh dan diparse per buka panel; cap
        # waktu per bagian ikut dilaporkan untuk refresh cerdas
        # frontend. Jalur temuan pencarian yang mengembalikan
        # pohon penuh lewat memo tetap superset yang sah.
        device_id, raw = await _verified_device(
            client, onu, mgmt_ip, budget_s=8.0,
            allow_stale_refresh=False,
            projection=acs.PANEL_PROJECTION)
        if device_id and raw and await _device_foreign(
                db, onu, device_id, raw, client, mgmt_ip):
            # Device milik ONU aktif lain / bukti ambigu global
            # (putaran 316): panel menjawab belum terdaftar,
            # bukan menampilkan pohon CPE tenant lain.
            device_id, raw = None, None
        if device_id and raw:
            device = acs.device_summary(raw)
            section_ts = acs.section_timestamps(raw)
            # Id terverifikasi disimpan (putaran 72 E), sama
            # seperti jalur derive Detail ONU yang sudah
            # memersist id hasil resolusinya: tanpa ini tiap buka
            # panel mengulang pencarian device penuh karena id
            # hasil pencarian panel dibuang. UPDATE bersyarat
            # serial yang sama dengan yang diverifikasi: replace
            # yang commit di tengah resolusi mengganti serial dan
            # mengosongkan id, dan tulisan panel tidak boleh
            # menghidupkan id perangkat lama pada baris berserial
            # baru. Guard potret metode+id (putaran 214): detach
            # yang commit di tengah resolusi mengosongkan id dan
            # mengubah metode ke omci tanpa mengganti serial,
            # dan id yang hidup lagi membuat push berikutnya
            # menganggap ONU sudah pernah terdaftar sehingga
            # pembukaan akses WAN bawaan pendaftaran pertama
            # FiberHome terlewat. Guard potret (bukan menuntut
            # tr069) mempertahankan perilaku lama untuk ONU
            # OMCI yang device-nya memang terdaftar di ACS:
            # metode dan id-nya tidak berubah selama resolusi,
            # jadi id hasil pencarian tetap disimpan.
            # ID ACS melebihi lebar kolom tidak disimpan,
            # pola _resolve_device_raw.
            # Binding hanya dipersist dari bukti serial/IP
            # (putaran 291 D2): resolusi panel menerima kandidat
            # PPPoE dari pohon tersimpan tanpa bukti segar untuk
            # tampilan (allow_stale_refresh False), dan
            # mempersist kandidat seperti itu mengubah penerimaan
            # tampilan menjadi binding permanen yang cabang
            # percaya jalur tulis perlakukan sebagai terverifikasi
            # — pohon basi ber-username lama bisa mengikat CPE
            # pelanggan lain. Kandidat PPPoE saja tetap tampil di
            # panel; bindingnya menunggu jalur job/derive yang
            # me-refresh dan membuktikan username segar.
            if len(device_id) <= GENIEACS_DEVICE_ID_MAX_LEN\
                    and (client.serial_matches(onu.serial_number, raw)
                         or client.ip_matches(mgmt_ip, raw))\
                    and onu.genieacs_device_id != device_id\
                    and await lock_acs_device(db, device_id)\
                    and await client.get_device(device_id) is not None\
                    and await _active_genieacs_holder(
                        db, device_id, onu.id) is None:
                # synchronize_session=False (putaran 300): sinkronisasi
                # bawaan mengedaluarsakan atribut instance cocok,
                # dan bacaan onu.* di return sesudahnya meledak
                # MissingGreenlet pada sesi async. Objek sesi
                # dikelola manual di bawah (genieacs_device_id
                # diset bila rowcount).
                result = await db.execute(
                    update(Onu).execution_options(
                        synchronize_session=False).where(
                        Onu.id == onu.id,
                        Onu.serial_number == onu.serial_number,
                        Onu.config_method == snap_method,
                        Onu.genieacs_device_id.is_(None)
                        if snap_device_id is None
                        else Onu.genieacs_device_id == snap_device_id,
                        Onu.deleted_at.is_(None),
                    ).values(genieacs_device_id=device_id))
                if result.rowcount:
                    # Record lama yang terdisplace binding baru
                    # dibersihkan dalam transaksi yang sama
                    # (putaran 295); guard potret UPDATE di atas
                    # membuktikan snap_device_id adalah id yang
                    # benar-benar tergantikan.
                    await _enqueue_displaced_cleanup(
                        db, onu, snap_device_id, device_id,
                        created_by=getattr(user, "id", None))
                await db.commit()
                if result.rowcount:
                    onu.genieacs_device_id = device_id
    except (acs.AcsError, ForbiddenError) as exc:
        acs_error = exc.message if hasattr(exc, "message") else str(exc)
    return {
        "onu_id": onu.id, "serial_number": onu.serial_number,
        "config_method": onu.config_method, "profile": profile,
        "device": device, "acs_error": acs_error,
        "section_timestamps": section_ts,
    }


_WAN_BASE_RE = {
    "ppp": re.compile(
        r"^InternetGatewayDevice\.WANDevice\.[0-9]+\.WANConnectionDevice\.[0-9]+"
        r"\.WANPPPConnection\.[0-9]+$"),
    "ip": re.compile(
        r"^InternetGatewayDevice\.WANDevice\.[0-9]+\.WANConnectionDevice\.[0-9]+"
        r"\.WANIPConnection\.[0-9]+$"),
}
WAN_MODE_FIELDS = {
    "onu_mode": ("", "xsd:string", "string"),
    "wan_mode": ("", "xsd:string", "string"),
    "wan_vlan": ("", "xsd:unsignedInt", "int"),
    "pppoe_username": ("", "xsd:string", "string"),
    "pppoe_password": ("", "xsd:string", "string"),
    "wan_ip": ("", "xsd:string", "string"),
    "subnet_mask": ("", "xsd:string", "string"),
    "gateway": ("", "xsd:string", "string"),
    "dns": ("", "xsd:string", "string"),
    "nat": ("", "xsd:boolean", "bool"),
}

_SECTION_FIELDS = {"ppp": acs.PPP_FIELDS, "wlan": acs.WLAN_FIELDS,
                   "wan_mode": WAN_MODE_FIELDS,
                   "security": acs.SECURITY_FIELDS,
                   "security_fh": {**acs.FH_ACL_RULE_FIELDS,
                                   "action": ("", "xsd:string", "string"),
                                   "acl_enable": ("", "xsd:boolean", "bool"),
                                   "remote_access": ("", "xsd:boolean", "bool"),
                                   "index": ("", "xsd:unsignedInt", "int")},
                   "lan_dhcp": acs.LAN_DHCP_FIELDS,
                   "lan_port": acs.LAN_PORT_FIELDS,
                   "voice": acs.VOICE_FIELDS,
                   "general": acs.GENERAL_FIELDS,
                   "port_forward": {**acs.PORT_MAPPING_FIELDS,
                                    "action": ("", "xsd:string", "string"),
                                    "path": ("", "xsd:string", "string"),
                                    "wan_path": ("", "xsd:string", "string")},
                   "ip": acs.IP_FIELDS}


def _refresh_paths(payload: dict) -> list[str]:
    """Path refresh worker dengan aturan yang sama seperti enqueue:
    daftar maks 8 path subtree IGD. Elemen bukan teks ditolak sebelum
    refresh apa pun terkirim, bukan sesudah sebagian path ter-refresh
    lalu labelnya meledak AttributeError."""
    paths = payload.get("paths")
    if paths is None:
        return []
    if not isinstance(paths, list) or len(paths) > 8:
        raise ValidationAppError("refresh paths must be a list of at most 8 paths")
    clean: list[str] = []
    for path in paths:
        if not isinstance(path, str) or not path:
            raise ValidationAppError("invalid refresh path")
        if path == "InternetGatewayDevice":
            clean.append(path)
            continue
        # Validator segmen yang sama dengan worker ACS: subtree
        # boleh berakhir instance atau titik penutup objek, dan
        # refresh baca-saja boleh memuat ManagementServer. Daftar
        # karakter terlarang lama melewatkan \\r dan karakter
        # kontrol lain (putaran 97).
        try:
            acs._require_igd_path(
                path, allow_instance=True, allow_object=True,
                block_management=False)
        except acs.AcsError:
            raise ValidationAppError("invalid refresh path") from None
        # Dedup urutan-terjaga: path ganda (mis. Refresh semua
        # yang subtree-nya tumpang tindih dengan per kartu)
        # sebelumnya terkirim sebagai tugas ACS ganda dan label
        # job mengulang segmen yang sama.
        if path not in clean:
            clean.append(path)
    return clean


def _resolve_refresh_paths(body: dict) -> list[str]:
    """Path refresh dari body enqueue: paths (daftar) atau path
    (tunggal warisan), tidak keduanya. Keduanya terkirim bersama
    sebelumnya mengabaikan path diam-diam; ambiguitas ditolak 422
    supaya operator tahu persis subtree yang di-refresh. Kosong
    tetap kosong (refresh interfaces WAN, perilaku warisan)."""
    paths = body.get("paths")
    single = body.get("path")
    if paths and single:
        raise ValidationAppError(
            "paths and path must not be sent together")
    raw = paths or ([single] if single else [])
    return _refresh_paths({"paths": raw})


_BOOL_VALUES = {"0": False, "1": True, "true": True, "false": False,
                "True": True, "False": False}


def _strict_bool(value) -> bool | None:
    """Bool ketat: float 1.0 menyamar 1 lewat `in (0, 1)` Python,
    jadi tipe dicek eksplisit sebelum nilai."""
    if isinstance(value, bool):
        return value
    if type(value) is int and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        return _BOOL_VALUES.get(value)
    return None


def _has_control_chars(value: str) -> bool:
    """Karakter kontrol (NUL, newline, DEL) tidak pernah sah di
    nilai set-params: device menolaknya sebagai fault, jadi
    pintu masuk menjawab 422 (putaran 157; SSID sudah menolaknya
    lebih dulu)."""
    return any(ord(c) < 0x20 or ord(c) == 0x7F for c in value)


# Rentang field int yang lebih sempit dari xsd:unsignedInt: port di
# atas 65535 tidak pernah sah di perangkat mana pun.
_PORT_FIELDS = {"external_port": (0, 65535), "internal_port": (1, 65535),
                "telnet_port": (1, 65535)}
# Rentang domain int section lain (putaran 291 D7): Channel
# TR-098 0 (auto) sampai 255 (sejajar _acs_channel skema panel),
# TransmitPower adalah persen, MaxMRUSize PPP adalah nilai
# 16-bit dengan lantai praktis 128. Di luar rentang ini nilai
# tidak pernah diterima perangkat dan sebelumnya baru gagal
# sebagai fault perangkat sesudah job antre.
_INT_RANGES = {"channel": (0, 255), "tx_power": (0, 100),
               "max_mru": (128, 65535)}
_UINT_MAX = 4_294_967_295

# Domain enum TR-098 untuk field teks section: nilai di luar daftar
# ini tidak pernah diterima perangkat mana pun, jadi ditolak di
# enqueue (422) alih-alih menjadi job yang gagal sebagai fault
# perangkat per field. Daftarnya sama persis dengan pilihan select
# frontend (OnuTr069Card) supaya nilai sah operator tidak ikut
# tertolak. Field vendor (X_HW_*, RegulatoryDomain, Standard)
# sengaja tidak dibatasi: domainnya berbeda per perangkat dan
# perangkat menolaknya per field secara jujur.
_WLAN_BEACON_TYPES = ("None", "Basic", "WPA", "11i", "WPAand11i")
_WLAN_SECURITY_MODES = ("TKIPEncryption", "AESEncryption",
                        "TKIPandAESEncryption")
_PORT_FORWARD_PROTOCOLS = ("TCP", "UDP", "TCP/UDP")
_LAN_MAX_BIT_RATES = ("Auto", "10", "100", "1000")
_LAN_DUPLEX_MODES = ("Auto", "Full", "Half")
_IP_ADDRESSING_TYPES = ("DHCP", "Static")
_IP_CONNECTION_TYPES = ("Unconfigured", "IP_Routed", "IP_Bridged")
_PPP_TRIGGERS = ("AlwaysOn", "OnDemand", "Manual")
_PPP_CONNECTION_TYPES = ("Unconfigured", "IP_Routed", "PPPoE_Bridged")


def _ipv4_field(value, label: str) -> str:
    """IPv4 kanonis untuk field section, atau ValidationAppError.

    Satu pembungkus untuk normalize_ipv4 supaya semua field alamat
    di semua section (ip, lan_dhcp, ppp, port_forward) menolak
    bentuk mustahil dengan pesan dan kode yang sama.
    """
    try:
        return normalize_ipv4(value, label)
    except StaticIpv4Error as exc:
        raise ValidationAppError(str(exc)) from None


def _enum_field(key: str, value, allowed: tuple[str, ...]) -> None:
    if value not in allowed:
        raise ValidationAppError(
            f"Field {key} must be one of " + ", ".join(allowed))
_VOICE_BASE_RE = re.compile(
    r"^InternetGatewayDevice\.Services\.VoiceService\.[0-9]+"
    r"\.VoiceProfile\.[0-9]+\.Line\.[0-9]+$")
_PORT_MAPPING_PATH_RE = re.compile(
    r"^InternetGatewayDevice\.WANDevice\.[0-9]+\.WANConnectionDevice\.[0-9]+"
    r"\.WAN(?:PPP|IP)Connection\.[0-9]+\.PortMapping\.[0-9]+$")
# Satu definisi dengan pertahanan worker di genieacs_service:
# validator enqueue dan worker tidak boleh menyimpang daftar tipe
# atau batas itemnya (putaran 104 D3).
_GENERIC_TYPES = acs.GENERIC_TYPES


def _valid_datetime(value: str) -> bool:
    # Satu definisi dengan pertahanan worker (putaran 348 D3):
    # bentuk bukan xsd:dateTime ditolak di pintu masuk, bukan
    # menjadi fault perangkat sesudah job antre.
    return acs.valid_xsd_datetime(value)


def _validate_generic_domain(path: str, value) -> None:
    """Domain nilai generic per suffix path yang dikenal.

    Hanya suffix yang validator section-nya sudah menegakkan
    domain yang sama; suffix lain tetap bebas (jalur generic
    memang untuk parameter di luar kartu panel)."""
    suffix = path.rsplit(".", 1)[-1]
    if suffix == "SSID":
        # Domain section wlan yang sama (putaran 348 D2):
        # SSID kosong atau bukan teks (tipe xsd lain) dan
        # SSID di atas batas 802.11 32 byte UTF-8 sebelumnya
        # lolos jalur generic ke ACS sebagai fault perangkat.
        if not isinstance(value, str) or not 1 <= len(
                value.encode("utf-8", "surrogatepass")) <= 32:
            raise ValidationAppError(
                f"Value {path} must be 1-32 bytes")
    elif suffix == "KeyPassphrase":
        # Frasa WPA section wlan yang sama: 8-63 byte ASCII
        # tercetak atau PSK mentah 64 heksa.
        if not isinstance(value, str):
            raise ValidationAppError(
                f"Value {path} must be text")
        is_psk_hex = len(value) == 64 and all(
            c in "0123456789abcdefABCDEF" for c in value)
        try:
            passphrase_bytes = len(value.encode("utf-8"))
        except UnicodeEncodeError:
            passphrase_bytes = -1
        is_passphrase = 8 <= passphrase_bytes <= 63\
            and all(0x20 <= ord(c) <= 0x7E for c in value)
        if not (is_passphrase or is_psk_hex):
            raise ValidationAppError(
                f"Value {path} must be 8-63 printable ASCII bytes "
                "(or 64 hex for a raw PSK)")
    elif suffix in ("TransmitPower", "MaxMRUSize", "TelnetPort",
                    "ExternalPortEndRange"):
        # Rentang section yang sama (_INT_RANGES/_PORT_FIELDS
        # putaran 291 D7): persen tx_power, MRU 16-bit lantai
        # 128, port telnet, dan ujung rentang port eksternal
        # (0 = sama dengan ExternalPort) sebelumnya hanya
        # dinilai xsd:unsignedInt di jalur generic.
        lo, hi = {"TransmitPower": (0, 100),
                  "MaxMRUSize": (128, 65535),
                  "TelnetPort": (1, 65535),
                  "ExternalPortEndRange": (0, 65535)}[suffix]
        number = _strict_int(value)
        if number is None or not lo <= number <= hi:
            raise ValidationAppError(
                f"Value {path} must be a number {lo}-{hi}")
    elif suffix == "Channel":
        number = _strict_int(value)
        if number is None or not 0 <= number <= 255:
            raise ValidationAppError(
                f"Value {path} must be a number 0-255")
    elif suffix in ("ExternalIPAddress", "DefaultGateway",
                    "InternalClient"):
        if not isinstance(value, str):
            raise ValidationAppError(
                f"Value {path} must be a valid IPv4 address")
        _ipv4_field(value.strip(), f"Value {path}")
    elif suffix == "SubnetMask":
        if not isinstance(value, str):
            raise ValidationAppError(
                f"Value {path} must be a valid subnet mask")
        try:
            normalize_netmask(value.strip())
        except StaticIpv4Error:
            raise ValidationAppError(
                f"Value {path} must be a valid subnet mask") from None
    elif suffix == "DNSServers":
        parts = [p.strip() for p in str(value).split(",") if p.strip()]
        if not parts:
            raise ValidationAppError(
                f"Value {path} must be comma-separated IPv4 addresses")
        for part in parts:
            _ipv4_field(part, f"Value {path}")
    elif suffix in ("ExternalPort", "InternalPort"):
        number = _strict_int(value)
        lo = 0 if suffix == "ExternalPort" else 1
        if number is None or not lo <= number <= 65535:
            raise ValidationAppError(
                f"Value {path} must be a number {lo}-65535")
    elif suffix in ("VLANID", "X_HW_VLAN"):
        number = _strict_int(value)
        if number is None or not 1 <= number <= 4094:
            raise ValidationAppError(
                f"Value {path} must be a number 1-4094")


def _validate_set_params(payload: dict, *,
                         pppoe_password_kept: bool = False) -> None:
    """Validasi set-params saat enqueue, bukan sesudah job antre.

    Tanpa ini kunci field salah ketik diam-diam diabaikan worker,
    VLAN di luar 1-4094 dan int negatif baru gagal sebagai task
    device, base_path bebas bisa menunjuk keluar seksi WAN, dan
    payload kosong menjadi job yang pasti gagal. Semuanya kini 422
    di pintu masuk.
    """
    section = payload["section"]
    # Bentuk silang fields/items dan base_path tak relevan
    # (putaran 292): worker hanya menjalankan satu jalur
    # (generic membaca items, section lain membaca fields) dan
    # base tetap dipakai section non-WAN, jadi bentuk lain yang
    # ikut terkirim sebelumnya dibuang diam-diam sementara job
    # sukses. Pola relevansi yang sama dengan
    # TR069_ACTION_FIELDS per kind di router, diturunkan ke
    # tingkat section.
    if section == "generic":
        _cross_fields = payload.get("fields")
        if _cross_fields:
            if not isinstance(_cross_fields, dict):
                raise ValidationAppError("fields must be an object")
            if acs.present_fields(_cross_fields):
                raise ValidationAppError(
                    "fields is not used by section generic; use items")
    elif payload.get("items"):
        raise ValidationAppError(
            f"items is not used by section {section}; use fields")
    if payload.get("base_path") and section not in (
            "ppp", "ip", "voice", "port_forward"):
        raise ValidationAppError(
            f"base_path is not used by section {section}")
    if section == "generic":
        items = payload.get("items") or []
        if not isinstance(items, list) or any(
                not isinstance(item, dict) for item in items):
            # items bukan daftar/item bukan objek sebelumnya
            # meledak AttributeError pada item.get (putaran 139).
            raise ValidationAppError(
                "set-params items must be a list of parameter objects")
        if not items:
            raise ValidationAppError("No fields to change")
        # Satu task setParameterValues per job: daftar tanpa batas
        # berarti satu request bisa mengantre ribuan parameter ke
        # perangkat. Panel hanya mengirim field satu kartu (belasan
        # parameter), jadi 64 longgar untuk pemakaian sah.
        if len(items) > acs.GENERIC_MAX_ITEMS:
            raise ValidationAppError(
                f"Maximum {acs.GENERIC_MAX_ITEMS} parameter per set-params")
        seen_paths: set[str] = set()
        for item in items:
            item = item or {}
            path = str(item.get("path") or "")
            # Satu validator segmen dengan worker ACS
            # (acs._require_igd_path): segmen kosong/spasi/karakter
            # kontrol dan segmen ManagementServer (kendali ACS atas
            # CPE; menulis URL-nya lewat jalur generik mengalihkan
            # ONU dari ACS terkelola) ditolak 422 di pintu masuk,
            # bukan gagal sebagai task perangkat. Ubah ACS hanya
            # lewat profil TR-069.
            try:
                acs._require_igd_path(path)
            except acs.AcsError:
                raise ValidationAppError(
                    f"Invalid TR-069 path: {short_repr(path)}") from None
            if path in seen_paths:
                raise ValidationAppError(f"Duplicate path: {short_repr(path)}")
            seen_paths.add(path)
            # value wajib hadir (putaran 290): item tanpa value
            # sebelumnya dinilai string kosong dan mengosongkan
            # parameter teks perangkat diam-diam.
            if "value" not in item:
                raise ValidationAppError(
                    f"Value {path} is required")
            typ = str(item.get("type") or "xsd:string")
            if typ not in _GENERIC_TYPES:
                raise ValidationAppError(
                    f"Unknown TR-069 type for {short_repr(path)}: "
                    f"{short_repr(typ)}")
            value = item.get("value", "")
            if typ in ("xsd:unsignedInt", "xsd:int"):
                number = _strict_int(value)
                if number is None:
                    raise ValidationAppError(f"Value {path} must be an integer")
                if typ == "xsd:unsignedInt" and not 0 <= number <= _UINT_MAX:
                    raise ValidationAppError(
                        f"Value {path} is out of xsd:unsignedInt range")
                if typ == "xsd:int" and not -2_147_483_648 <= number <= 2_147_483_647:
                    raise ValidationAppError(
                        f"Value {path} is out of xsd:int range")
            elif typ == "xsd:boolean":
                # Tanpa ini "banana" diterjemahkan worker jadi False
                # diam-diam dan terkirim ke perangkat.
                if _strict_bool(value) is None:
                    raise ValidationAppError(f"Value {path} must be boolean")
            elif typ == "xsd:dateTime":
                if not isinstance(value, str) or not _valid_datetime(value):
                    raise ValidationAppError(
                        f"Value {path} must be an ISO 8601 date-time")
            elif not isinstance(value, str) or isinstance(value, bool):
                raise ValidationAppError(f"Value {path} must be text")
            elif _has_control_chars(value):
                raise ValidationAppError(
                    f"Value {path} must not contain control characters")
            if isinstance(value, str) and len(value) > 4096:
                # Nilai teks raksasa hanya membebani task ACS dan
                # perangkat; parameter TR-069 sah (URL, kunci, nama)
                # jauh di bawah batas ini.
                raise ValidationAppError(f"Value {path} is too long")
            # Domain per suffix yang dikenal (putaran 291 D6):
            # jalur generic sebelumnya hanya menilai tipe xsd,
            # jadi SSID 33 byte, Channel 99999, dan
            # ExternalIPAddress "banana" terkirim ke ACS dan baru
            # gagal sebagai fault perangkat — atau lebih buruk,
            # trio statis tidak sah terpasang sebagian. Suffix
            # yang sama dinilai validator section; nilai di sini
            # sudah lolos cek tipe di atas.
            _validate_generic_domain(path, value)
        return
    base = payload.get("base_path")
    if section in _WAN_BASE_RE:
        # PPP juga wajib base_path eksplisit: bawaan worker
        # WANPPPConnection.1 bisa jadi koneksi manajemen/VoIP,
        # bukan koneksi internet ONU ini.
        if not base:
            raise ValidationAppError(
                "base_path WAN "
                f"{'PPP' if section == 'ppp' else 'IP'} is required")
        if base and not _WAN_BASE_RE[section].fullmatch(str(base)):
            raise ValidationAppError(
                "base_path must be a WAN "
                f"{'PPP' if section == 'ppp' else 'IP'} device instance")
    if section == "voice" and base and not _VOICE_BASE_RE.fullmatch(str(base)):
        # Worker memakai base_path voice apa adanya sebagai awalan
        # path: base bebas (mis. ManagementServer) menulis suffix
        # voice seperti Enable ke subtree lain dan menembus larangan
        # ManagementServer jalur generik.
        raise ValidationAppError(
            "voice base_path must be a VoiceService Line device instance")
    if section in ("lan_port", "voice"):
        # None/absen berarti bawaan 1 (enqueue selalu mengisinya);
        # 0 tetap ditolak, bukan diam-diam jadi 1.
        raw_index = payload.get("index")
        index = 1 if raw_index is None else _strict_int(raw_index)
        if index is None or not 1 <= index <= 64:
            raise ValidationAppError("index must be a number 1-64")
    if section == "wlan":
        raw_wlan = payload.get("wlan_index")
        wlan_index = 1 if raw_wlan is None else _strict_int(raw_wlan)
        if wlan_index is None or not 1 <= wlan_index <= 32:
            raise ValidationAppError("wlan_index must be a number 1-32")
    fields = payload.get("fields") or {}
    if not isinstance(fields, dict):
        raise ValidationAppError("fields must be an object")
    if any(not isinstance(key, str) for key in fields):
        # Kunci bukan teks meledak TypeError di short_names saat
        # pesan field asing dibangun (putaran 139).
        raise ValidationAppError("set-params field names must be text")
    if section == "port_forward":
        action = str(fields.get("action") or "add")
        if action not in ("add", "delete", "update"):
            # Action asing sebelumnya diperlakukan sebagai add
            # diam-diam sampai worker (putaran 139).
            raise ValidationAppError("unknown port forward action")
        # Field lintas-action (putaran 292): worker add membuang
        # path sebelum kirim dan worker delete hanya meneruskan
        # path, jadi field action lain yang ikut terkirim
        # sebelumnya diabaikan diam-diam sementara job sukses —
        # add ber-path mapping lama tidak mengubah mapping itu,
        # delete ber-external_port lain tetap menghapus berdasar
        # path saja.
        _pf_present = acs.present_fields(fields)
        if action == "delete":
            _pf_foreign = sorted(set(_pf_present) & (
                set(acs.PORT_MAPPING_FIELDS) | {"wan_path"}))
            if _pf_foreign:
                raise ValidationAppError(
                    "Field is not used by port forward delete: "
                    + short_names(_pf_foreign))
            if base:
                raise ValidationAppError(
                    "base_path is not used by port forward delete")
            path = str(fields.get("path") or "")
            if not _PORT_MAPPING_PATH_RE.fullmatch(path):
                raise ValidationAppError("invalid PortMapping path")
        elif action == "update":
            # Toggle/sunting aturan existing (item 19): sasaran
            # hanya path instance, wan_path/base_path milik add
            # dan tidak boleh ikut terabaikan diam-diam.
            if "wan_path" in _pf_present:
                raise ValidationAppError(
                    "Field wan_path is not used by port forward update")
            if base:
                raise ValidationAppError(
                    "base_path is not used by port forward update")
            path = str(fields.get("path") or "")
            if not _PORT_MAPPING_PATH_RE.fullmatch(path):
                raise ValidationAppError("invalid PortMapping path")
            if not any(key in _pf_present
                       for key in acs.PORT_MAPPING_FIELDS):
                raise ValidationAppError(
                    "Port forward update requires at least one "
                    "mapping field")
        else:
            if "path" in _pf_present:
                raise ValidationAppError(
                    "Field path is not used by port forward add")
            # UI mengirim WAN terpilih sebagai fields.wan_path,
            # worker menerimanya sebagai cadangan base_path:
            # validator harus menilai base efektif yang sama,
            # bukan menolak setiap tambah port forward dari UI.
            effective_base = base or fields.get("wan_path")
            if not effective_base or not any(
                    _WAN_BASE_RE[s].fullmatch(str(effective_base))
                    for s in ("ppp", "ip")):
                raise ValidationAppError(
                    "base_path must be a WAN PPP or IP device instance")
            # Identitas mapping wajib lengkap (putaran 291 D7):
            # add hanya external_port sebelumnya membuat instance
            # PortMapping tanpa InternalClient dan job menjawab
            # sukses "sent" untuk mapping yang tidak pernah
            # meneruskan apa pun.
            missing = [key for key in ("external_port", "internal_port",
                                       "internal_client")
                       if key not in _pf_present]
            if missing:
                raise ValidationAppError(
                    "Port forward add requires "
                    + ", ".join(missing))
    if section == "security_fh":
        action = str(fields.get("action") or "set_master")
        if action not in ("set_master", "add", "update", "delete"):
            raise ValidationAppError("unknown FiberHome ACL action")
        # Field lintas-action (putaran 292): worker set_master
        # hanya membaca acl_enable/remote_access, delete hanya
        # index, add/update hanya field aturan, jadi field
        # action lain yang ikut terkirim sebelumnya diabaikan
        # diam-diam — add ber-remote_access=false menambah
        # aturan tanpa mematikan akses web WAN sementara job
        # sukses menyembunyikan saklar yang tidak diterapkan.
        _fh_allowed = {
            "set_master": {"action", "acl_enable", "remote_access"},
            "add": {"action", *acs.FH_ACL_RULE_FIELDS},
            "update": {"action", "index", *acs.FH_ACL_RULE_FIELDS},
            "delete": {"action", "index"},
        }[action]
        _fh_foreign = sorted(
            set(acs.present_fields(fields)) - _fh_allowed)
        if _fh_foreign:
            raise ValidationAppError(
                f"Field is not used by FiberHome ACL action {action}: "
                + short_names(_fh_foreign))
        if action == "set_master" and _strict_bool(fields.get("acl_enable")) is None\
                and _strict_bool(fields.get("remote_access")) is None:
            raise ValidationAppError("acl_enable or remote_access must be boolean")
        if action in ("update", "delete"):
            index = _strict_int(fields.get("index"))
            if index is None or not 1 <= index <= 64:
                raise ValidationAppError("rule index must be a number 1-64")
        if action in ("add", "update"):
            # Aturan tanpa satu pun field aturan bukan suntingan
            # (putaran 291 D7): add hanya action sebelumnya
            # menjalankan addObject yang mereset aturan lama di
            # firmware lalu gagal "No fields to change" sesudah
            # perangkat berubah; update hanya index tidak
            # mengubah apa pun. Nilai bawaan protocol/interface
            # di bawah hanya menilai field yang memang dikirim
            # sebagian, bukan mengarang aturan dari ketiadaan.
            present = acs.present_fields(fields)
            if not any(key in present
                       for key in acs.FH_ACL_RULE_FIELDS):
                raise ValidationAppError(
                    "ACL rule add/update requires at least one rule field")
            # ascii_upper, bukan upper() (putaran 668, pola
            # 654): "ıcmp" tidak boleh lolos sebagai ICMP.
            protocol = ascii_upper(
                str(fields.get("protocol") or "ALL"))
            if protocol not in acs.FH_ACL_PROTOCOLS:
                raise ValidationAppError(
                    "ACL protocol must be one of "
                    + ", ".join(acs.FH_ACL_PROTOCOLS))
            interface = ascii_upper(
                str(fields.get("interface") or "WAN"))
            if interface not in acs.FH_ACL_INTERFACES:
                raise ValidationAppError("ACL interface must be WAN or LAN")
            start = str(fields.get("start_ip") or "").strip()
            end = str(fields.get("end_ip") or "").strip()
            for label, value in (("Source IP start", start), ("Source IP end", end)):
                if value:
                    try:
                        ipaddress.IPv4Address(value)
                    except ValueError:
                        raise ValidationAppError(f"{label} must be a valid IPv4 address")
            if start and end and int(ipaddress.IPv4Address(start))\
                    > int(ipaddress.IPv4Address(end)):
                raise ValidationAppError("Source IP start must not be greater than source IP end")
    field_map = _SECTION_FIELDS[section]
    unknown = sorted(set(fields) - set(field_map))
    if unknown:
        raise ValidationAppError(
            f"Unknown field for section {section}: "
            + short_names(unknown))
    # Definisi field terkirim yang sama dengan worker
    # (acs.present_fields): string kosong adalah pengosongan
    # field teks yang sah untuk cast string dan dinilai validator
    # spesifik di bawah; cast int/bool atas "" ditolak di sini.
    effective = acs.present_fields(fields)
    if not effective:
        raise ValidationAppError("No fields to change")
    for key, value in effective.items():
        _, _, cast = field_map[key]
        if key == "vlan":
            vlan = _strict_int(value)
            if vlan is None or not 1 <= vlan <= 4094:
                raise ValidationAppError("VLAN must be a number 1-4094")
        elif cast == "int":
            number = _strict_int(value)
            if number is None:
                raise ValidationAppError(f"Field {key} must be an integer")
            if key in _PORT_FIELDS or key in _INT_RANGES:
                lo, hi = _PORT_FIELDS.get(key) or _INT_RANGES[key]
                if not lo <= number <= hi:
                    raise ValidationAppError(
                        f"Field {key} must be a number {lo}-{hi}")
            elif key == "lease_time":
                # xsd:int TR-098: -1 berarti lease tak terbatas.
                if not -1 <= number <= 2_147_483_647:
                    raise ValidationAppError(
                        "Field lease_time must be a number from -1 to 2147483647")
            elif not 0 <= number <= _UINT_MAX:
                raise ValidationAppError(
                    f"Field {key} is out of xsd:unsignedInt range")
        elif cast == "bool" and _strict_bool(value) is None:
            raise ValidationAppError(f"Field {key} must be boolean")
        elif cast == "string" and not isinstance(value, str):
            # Objek/angka untuk field teks lolos sampai worker lalu
            # gagal sebagai task perangkat; tolak di pintu masuk.
            raise ValidationAppError(f"Field {key} must be text")
        elif cast == "string" and _has_control_chars(value):
            raise ValidationAppError(
                f"Field {key} must not contain control characters")
        elif cast == "string" and len(value) > 1024:
            # Field seksi adalah nama/SSID/kata sandi/alamat: teks
            # raksasa tidak pernah sah di perangkat dan hanya
            # membebani task ACS.
            raise ValidationAppError(f"Field {key} is too long")
        if cast == "string" and key in acs.NONEMPTY_STRING_FIELDS\
                and value == "":
            # Kredensial/identitas kosong bukan pengosongan field
            # teks sah (definisi bersama worker, putaran 104 D10).
            raise ValidationAppError(f"Field {key} must not be empty")
        # Field alamat kartu IP adalah IPv4, bukan teks bebas:
        # "banana" atau mask tidak kontigu sebelumnya terkirim ke
        # ACS dan baru gagal sebagai fault perangkat. Suntingan
        # parsial tidak bisa menilai trio penuh terhadap keadaan
        # perangkat, jadi yang dijaga di sini bentuk tiap alamat
        # (kanonis, mask kontigu); trio penuh dijaga jalur wan_mode.
        # Aturan yang sama berlaku untuk field alamat section lain
        # (lan_dhcp, dmz ppp, port_forward): domain mustahil ditolak
        # di pintu masuk, bukan sesudah menjadi job.
        if section == "ip" and key in ("external_ip", "gateway"):
            fields[key] = _ipv4_field(value, f"Field {key}")
        elif section == "ip" and key == "subnet_mask":
            try:
                fields[key] = normalize_netmask(value)
            except StaticIpv4Error as exc:
                raise ValidationAppError(str(exc)) from None
        elif section == "ip" and key == "dns":
            # DNSServers TR-098 adalah daftar koma; tiap entri
            # harus IPv4 sah dan disimpan kanonis.
            fields[key] = ",".join(
                _ipv4_field(part, "Field dns")
                for part in str(value).split(",") if part.strip())
            if not fields[key]:
                raise ValidationAppError("Field dns must be a valid IPv4 address")
        elif section == "ip" and key == "addressing_type":
            _enum_field(key, value, _IP_ADDRESSING_TYPES)
        elif section == "ip" and key == "connection_type":
            _enum_field(key, value, _IP_CONNECTION_TYPES)
        elif section == "lan_dhcp" and key in (
                "dhcp_start", "dhcp_end", "lan_ip"):
            fields[key] = _ipv4_field(value, f"Field {key}")
        elif section == "lan_dhcp" and key == "lan_subnet":
            try:
                fields[key] = normalize_netmask(value)
            except StaticIpv4Error as exc:
                raise ValidationAppError(str(exc)) from None
        elif section == "lan_dhcp" and key == "dns_servers":
            fields[key] = ",".join(
                _ipv4_field(part, "Field dns_servers")
                for part in str(value).split(",") if part.strip())
            if not fields[key]:
                raise ValidationAppError(
                    "Field dns_servers must be a valid IPv4 address")
        elif section == "ppp" and key == "dmz_ip":
            fields[key] = _ipv4_field(value, f"Field {key}")
        elif section == "ppp" and key == "trigger":
            _enum_field(key, value, _PPP_TRIGGERS)
        elif section == "ppp" and key == "connection_type":
            _enum_field(key, value, _PPP_CONNECTION_TYPES)
        elif section == "port_forward" and key == "internal_client":
            fields[key] = _ipv4_field(value, f"Field {key}")
        elif section == "port_forward" and key == "remote_host":
            # RemoteHost kosong adalah nilai TR-098 yang sah
            # (semua host): pengosongan pembatasan host sumber
            # terkirim apa adanya, nilai terisi wajib IPv4 sah.
            fields[key] = "" if value == "" else _ipv4_field(
                value, f"Field {key}")
        elif section == "port_forward" and key == "protocol":
            _enum_field(key, value, _PORT_FORWARD_PROTOCOLS)
        elif section == "wlan" and key == "ssid":
            # SSID 802.11 dibatasi 32 byte; batas karakter saja
            # meloloskan SSID multibyte yang pasti ditolak
            # perangkat. Karakter kontrol tidak pernah sah di
            # SSID (aturan yang sama dengan pembangun CLI ZTE).
            if _has_control_chars(value):
                raise ValidationAppError(
                    "Field ssid must not contain control characters")
            # Surogat tunggal tidak bisa dikodekan UTF-8:
            # UnicodeEncodeError bukan ValidationAppError sehingga
            # sebelumnya menjadi 500 (putaran 288).
            try:
                ssid_bytes = len(value.encode("utf-8"))
            except UnicodeEncodeError:
                raise ValidationAppError(
                    "Field ssid contains characters that cannot be "
                    "encoded") from None
            if not 1 <= ssid_bytes <= 32:
                raise ValidationAppError(
                    "Field ssid must be 1-32 bytes")
        elif section == "wlan" and key == "password":
            # KeyPassphrase WPA: frasa 8-63 karakter, atau PSK
            # mentah tepat 64 heksa (TR-098). Di luar itu perangkat
            # menolaknya sebagai fault; tolak di pintu masuk.
            is_psk_hex = len(value) == 64 and all(
                c in "0123456789abcdefABCDEF" for c in value)
            # Frasa WPA dihitung byte ASCII tercetak (802.11):
            # 63 karakter multibyte bisa 252 byte dan pasti
            # ditolak perangkat (putaran 157).
            try:
                passphrase_bytes = len(value.encode("utf-8"))
            except UnicodeEncodeError:
                passphrase_bytes = -1
            is_passphrase = 8 <= passphrase_bytes <= 63\
                and all(0x20 <= ord(c) <= 0x7E for c in value)
            if not (is_passphrase or is_psk_hex):
                raise ValidationAppError(
                    "Field password must be 8-63 printable ASCII bytes "
                    "(or 64 hex for a raw PSK)")
        elif section == "wlan" and key == "beacon_type":
            _enum_field(key, value, _WLAN_BEACON_TYPES)
        elif section == "wlan" and key == "security":
            _enum_field(key, value, _WLAN_SECURITY_MODES)
        elif section == "lan_port" and key == "max_bit_rate":
            _enum_field(key, value, _LAN_MAX_BIT_RATES)
        elif section == "lan_port" and key == "duplex_mode":
            _enum_field(key, value, _LAN_DUPLEX_MODES)
    if section == "lan_dhcp" and "dhcp_start" in effective\
            and "dhcp_end" in effective:
        # Rentang terbalik tidak pernah sah; suntingan parsial yang
        # hanya mengirim satu ujung tidak bisa dinilai terhadap
        # ujung perangkat, jadi cek hanya bila keduanya dikirim
        # (bentuk kanonisnya sudah ditulis loop di atas).
        if int(ipaddress.IPv4Address(fields["dhcp_start"]))\
                > int(ipaddress.IPv4Address(fields["dhcp_end"])):
            raise ValidationAppError(
                "DHCP range start must not be greater "
                "than the range end")
    # Trio statis dinilai sebagai kesatuan, sama dengan jalur
    # wan_mode static (putaran 178): per-field saja meloloskan
    # gateway di luar subnet, IP sama gateway, dan IP broadcast
    # ke ACS sebagai task yang pasti ditolak perangkat. Suntingan
    # parsial (mask/IP tidak dikirim) tidak bisa dinilai dan
    # tetap lolos per-field.
    if section == "ip" and "external_ip" in effective\
            and "subnet_mask" in effective:
        try:
            normalize_static_ipv4(
                fields["external_ip"], fields["subnet_mask"],
                fields.get("gateway"), ip_label="Field external_ip",
                gateway_required=False)
        except StaticIpv4Error as exc:
            raise ValidationAppError(str(exc)) from None
    if section == "lan_dhcp" and "lan_ip" in effective\
            and "lan_subnet" in effective:
        try:
            normalize_static_ipv4(
                fields["lan_ip"], fields["lan_subnet"], None,
                ip_label="Field lan_ip", gateway_required=False)
        except StaticIpv4Error as exc:
            raise ValidationAppError(str(exc)) from None
        if "dhcp_start" in effective and "dhcp_end" in effective:
            lan_net = ipaddress.IPv4Network(
                f"{fields['lan_ip']}/{fields['lan_subnet']}",
                strict=False)
            for _key in ("dhcp_start", "dhcp_end"):
                _addr = ipaddress.IPv4Address(fields[_key])
                if _addr not in lan_net or (
                        lan_net.prefixlen < 31 and _addr in (
                            lan_net.network_address,
                            lan_net.broadcast_address)):
                    raise ValidationAppError(
                        f"Field {_key} must be a host address in the subnet "
                        f"LAN {lan_net}")
    if section == "wan_mode":
        normalized = _validate_wan_mode_fields(
            effective, pppoe_password_kept=pppoe_password_kept)
        if normalized:
            # Payload job menyimpan bentuk kanonis, bukan teks mentah
            # operator (spasi tepi/nol di depan tidak sampai ACS).
            fields.update(normalized)


def _validate_wan_mode_fields(fields: dict, *,
                              pppoe_password_kept: bool = False) -> dict | None:
    """Mode ONU/Setup WAN via TR-069: enum dan isian wajib per mode.

    Mengembalikan field statis terkanonisasi untuk mode static
    (None selain itu) supaya pemanggil menyimpan bentuk bersih ke
    payload job.
    """
    onu_mode = fields.get("onu_mode")
    if onu_mode not in ("routing", "bridging"):
        raise ValidationAppError("onu_mode must be routing or bridging")
    # wan_vlan null/absen berarti pertahankan VLAN WAN perangkat
    # sekarang (worker menerapkan edit tanpa vlan dan tidak menimpa
    # onu.wan_vlan). Jalur enqueue menilai fields efektif tanpa
    # None, tetapi payload job menyimpan fields mentah dan worker
    # menilai ulang fields itu: menolak None di sini membuat job
    # yang lolos enqueue gagal permanen di worker (putaran 172).
    # Nilai eksplisit tidak sah tetap ditolak; nilai sah
    # dikanonisasi ke int lewat normalized supaya payload job tidak
    # menyimpan teks mentah operator.
    vlan = None
    if fields.get("wan_vlan") is not None:
        vlan = _strict_int(fields["wan_vlan"])
        if vlan is None or not 1 <= vlan <= 4094:
            raise ValidationAppError("wan_vlan must be a number 1-4094")
    # Field terisi yang tidak diterapkan mode terpilih sebelumnya
    # dibuang diam-diam dan job menjawab sukses seolah operator
    # mengosongkannya (putaran 139). UI mengirim null untuk field
    # tak terpakai dan "webpage" untuk bridging, jadi penolakan
    # ini tidak mematahkan jalur sah.
    def _filled(key: str) -> bool:
        value = fields.get(key)
        return value is not None and not (
            isinstance(value, str) and not value.strip())

    _creds = ("pppoe_username", "pppoe_password")
    _trio = ("wan_ip", "subnet_mask", "gateway")
    if onu_mode == "bridging":
        # "bridging" adalah penanda internal worker untuk mode
        # yang sama (payload job lama); "webpage" bentuk UI.
        if fields.get("wan_mode") not in (None, "webpage", "bridging"):
            raise ValidationAppError(
                "Bridging mode does not use a WAN service mode")
        _unused = _creds + _trio + ("dns", "nat")
    elif fields.get("wan_mode") == "webpage":
        _unused = _creds + _trio + ("dns", "nat")
    elif fields.get("wan_mode") == "dhcp":
        _unused = _creds + _trio + ("dns",)
    elif fields.get("wan_mode") == "pppoe":
        _unused = _trio + ("dns",)
    elif fields.get("wan_mode") == "static":
        _unused = _creds
    else:
        _unused = ()
    for _key in _unused:
        if _filled(_key):
            raise ValidationAppError(
                f"Field {_key} is not used by this mode; clear it")
    if onu_mode == "bridging":
        return {"wan_vlan": vlan} if vlan is not None else None
    wan_mode = fields.get("wan_mode")
    if wan_mode not in ("webpage", "dhcp", "static", "pppoe"):
        raise ValidationAppError(
            "wan_mode must be webpage, dhcp, static, or pppoe")
    normalized: dict = {}
    if vlan is not None:
        normalized["wan_vlan"] = vlan
    if fields.get("nat") is not None:
        # NAT wajib terkanonisasi di sini: worker dulu memakai
        # bool() polos sehingga "false"/"0" (bentuk sah _strict_bool
        # di enqueue) terkirim sebagai NATEnabled=True, berlawanan
        # maksud operator dengan job sukses (putaran 110).
        nat = _strict_bool(fields["nat"])
        if nat is None:
            raise ValidationAppError("Field nat must be boolean")
        normalized["nat"] = nat
    if wan_mode == "pppoe":
        # Bentuk kredensial satu definisi dengan gerbang authorize
        # dan penerapan OMCI (core.pppoe): kredensial yang hanya
        # sah lewat ACS tetapi ditolak OMCI membuat ONU yang sama
        # tidak bisa berpindah metode konfigurasi. Pengecualian
        # sempit pertahankan-kredensial (putaran 282): password
        # yang dipertahankan dari simpanan dan sudah hidup di
        # perangkat lewat ACS tidak dipaksa pola token CLI,
        # cukup bisa dikirim ACS; password ketikan tetap pola
        # penuh. Resolusi simpanan terjadi di enqueue/worker
        # yang memegang baris ONU; di sini fields sudah membawa
        # pasangan teresolusi.
        try:
            if pppoe_password_kept:
                resolve_pppoe_credentials(
                    fields.get("pppoe_username"), None,
                    fields.get("pppoe_username"),
                    fields.get("pppoe_password"),
                    enforce_password_pattern=False)
            else:
                validate_pppoe_credentials(fields.get("pppoe_username"),
                                           fields.get("pppoe_password"))
        except ValueError as exc:
            raise ValidationAppError(str(exc)) from exc
    if wan_mode == "static":
        # Trio dinilai sebagai satu kesatuan, sama dengan jalur
        # OMCI: per-field saja meloloskan gateway di luar subnet,
        # mask tidak kontigu, dan IP sama dengan gateway ke ACS
        # (putaran 55). Pemeriksaan per-field lama juga menerima
        # nol di depan yang bisa ditafsir oktal perangkat.
        try:
            wan_ip, subnet_mask, gateway = normalize_static_ipv4(
                fields.get("wan_ip"), fields.get("subnet_mask"),
                fields.get("gateway"), ip_label="WAN IP Address")
        except StaticIpv4Error as exc:
            raise ValidationAppError(str(exc)) from None
        normalized.update({"wan_ip": wan_ip, "subnet_mask": subnet_mask,
                           "gateway": gateway})
        if fields.get("dns"):
            try:
                normalized["dns"] = normalize_ipv4(fields["dns"], "DNS")
            except StaticIpv4Error as exc:
                raise ValidationAppError(str(exc)) from None
        return normalized
    return normalized or None


async def _reject_static_wan_ip_holder(db: AsyncSession, onu: Onu,
                                       ip: str, vlan: int | None, *,
                                       lock: bool = False) -> None:
    """Tolak IP WAN statis yang sudah dipegang ONU statis lain.

    VLAN dikenal: bentrok hanya pemegang di VLAN yang sama. VLAN
    tidak dikenal: dinilai konservatif se-OLT (putaran 265) —
    bentuk lama melewatkan cek seluruhnya, sehingga dua ONU yang
    VLAN device-nya sama tetapi wan_vlan DB-nya kosong sama-sama
    lolos dan berebut ARP. Kunci advisory per (olt, ip) membuat
    cek tak-dikenal terserialkan dengan cek ber-VLAN eksplisit.
    """
    if lock:
        await onu_repo.lock_static_wan_ip(db, onu.olt_id, vlan or 0, ip)
    if vlan:
        holder = await onu_repo.static_wan_ip_holder(
            db, onu.olt_id, ip, vlan, onu.id)
        scope = f"on VLAN {vlan}"
    else:
        holder = await onu_repo.static_wan_ip_holder_any_vlan(
            db, onu.olt_id, ip, onu.id)
        scope = "on this OLT (WAN VLAN unknown)"
    if holder:
        raise ValidationAppError(
            f"WAN IP Address {ip} is already used by ONU "
            f"{holder} {scope}; choose another IP")


async def _reject_duplicate_static_wan_ip(db: AsyncSession, onu: Onu,
                                          fields: dict, *,
                                          lock: bool = False) -> None:
    """IP WAN statis TR-069 tidak boleh bentrok dengan pemegang statis lain.

    VLAN efektif: wan_vlan field bila dikirim, selain itu VLAN WAN
    ONU sekarang (worker mempertahankan VLAN device). Dicek di
    enqueue dan di worker sebelum task ACS dikirim. Jalur
    eksekusi worker (lock=True) memegang kunci advisory per
    (olt, ip) sebelum cek sampai commit tulis DB (putaran 91):
    job set-params berjalan paralel tanpa kunci CLI, jadi cek
    saja tidak atomik antarjob.
    """
    if fields.get("wan_mode") != "static" or not fields.get("wan_ip"):
        return
    vlan = _strict_int(fields.get("wan_vlan")) or onu.wan_vlan
    await _reject_static_wan_ip_holder(
        db, onu, fields["wan_ip"], vlan, lock=lock)


def _ip_section_static(fields: dict, onu: Onu) -> bool:
    """Suntingan section ip menghasilkan klaim IP statis.

    addressing_type yang dikirim menentukan; absen berarti mode
    device sekarang dipertahankan, yang dibaca dari wan_mode
    hasil derive ONU ini.
    """
    addressing = fields.get("addressing_type")
    if addressing is not None:
        return str(addressing).strip().lower() == "static"
    return onu.wan_mode == "static"


async def _reject_duplicate_static_ip_section(
        db: AsyncSession, onu: Onu, fields: dict, *,
        lock: bool = False) -> None:
    """Penjaga IP statis ganda untuk suntingan kartu PPP/IP (section ip).

    Kartu ini menulis ExternalIPAddress/AddressingType langsung
    ke device tanpa melewati gerbang Mode ONU (putaran 265):
    tanpa cek ini operator bisa memasang IP pemegang statis lain
    dan derive mencatatnya sebagai pemegang sah. IP efektif:
    external_ip yang dikirim, atau IP device sekarang
    (wan_ip_address hasil derive) bila addressing diubah menjadi
    static tanpa IP baru. IP tak sah bukan urusan penjaga ini:
    validasi field/ACS yang menolaknya. Lingkup VLAN: field vlan
    bila dikirim, selain itu wan_vlan ONU, selain itu se-OLT.
    """
    if not isinstance(fields, dict) or not _ip_section_static(fields, onu):
        return
    raw_ip = fields.get("external_ip") or onu.wan_ip_address
    if not raw_ip:
        return
    try:
        ip = normalize_ipv4(raw_ip, "WAN IP Address")
    except StaticIpv4Error:
        return
    # _vlan_scope_wide (generic VLANEnable false): VLAN tidak
    # diterapkan, jadi lingkup se-OLT; jatuh ke wan_vlan lama
    # menilai lingkup yang salah.
    vlan = None if fields.get("_vlan_scope_wide") else (
        _strict_int(fields.get("vlan")) or onu.wan_vlan)
    await _reject_static_wan_ip_holder(db, onu, ip, vlan, lock=lock)


async def _reject_duplicate_static_generic(
        db: AsyncSession, onu: Onu, items, *,
        lock: bool = False) -> None:
    """Penjaga yang sama untuk jalur generic: item path
    WANIPConnection ExternalIPAddress/AddressingType/X_HW_VLAN
    adalah suntingan section ip yang sama lewat path mentah.
    VLANID native TR-098 ikut dinilai (putaran 291 D6): bentuk
    lama hanya mengenal X_HW_VLAN, jadi generic yang memasang
    IP pemegang statis lain bersama VLANID VLAN pemegang itu
    dinilai pada lingkup wan_vlan ONU ini dan lolos. VLANEnable
    false eksplisit berarti VLAN tidak diterapkan: lingkup
    penilaian melebar ke se-OLT, bukan wan_vlan lama."""
    # Klaim per base dikumpulkan sebagai himpunan, bukan
    # ditimpa per item (putaran 293): X_HW_VLAN dan VLANID
    # memetakan kunci vlan yang sama, dan vendor device
    # menentukan mana yang diterapkan (Huawei membaca
    # X_HW_VLAN, FiberHome membaca VLANID), jadi klaim
    # bertentangan yang diselesaikan urutan item membuat
    # penjaga menilai VLAN yang salah dan IP duplikat
    # terpasang di VLAN pemegangnya. Setiap klaim IP x VLAN
    # yang berbeda dinilai; hasil tidak bergantung urutan.
    by_base: dict[str, dict[str, set]] = {}
    for item in items or []:
        if not isinstance(item, dict):
            continue
        path = str(item.get("path") or "")
        if ".WANIPConnection." not in path:
            continue
        for suffix, key in (("ExternalIPAddress", "external_ip"),
                            ("AddressingType", "addressing_type"),
                            ("X_HW_VLAN", "vlan"),
                            ("VLANID", "vlan"),
                            ("VLANEnable", "vlan_enable")):
            if path.endswith("." + suffix):
                base = path[:-(len(suffix) + 1)]
                value = item.get("value")
                by_base.setdefault(base, {}).setdefault(key, set()).add(
                    value if isinstance(value, str | int | float | bool)
                    or value is None else repr(value))
    for claims in by_base.values():
        addressing = claims.get("addressing_type") or set()
        base_fields: dict = {}
        if addressing:
            # Klaim addressing bertentangan dinilai konservatif:
            # ada klaim static berarti penjaga berlaku.
            base_fields["addressing_type"] = (
                "static" if any(
                    str(v).strip().lower() == "static" for v in addressing)
                else next(iter(addressing)))
        scope_wide = any(
            _strict_bool(v) is False
            for v in (claims.get("vlan_enable") or set()))
        ips = sorted({str(v) for v in (claims.get("external_ip") or set())
                      if v not in (None, "")}) or [None]
        vlans = sorted({v for v in (
            _strict_int(v) for v in (claims.get("vlan") or set()))
            if v is not None})
        for ip in ips:
            if scope_wide or not vlans:
                fields = dict(base_fields)
                if ip is not None:
                    fields["external_ip"] = ip
                if scope_wide:
                    fields["_vlan_scope_wide"] = True
                await _reject_duplicate_static_ip_section(
                    db, onu, fields, lock=lock)
                continue
            for vlan in vlans:
                fields = dict(base_fields)
                if ip is not None:
                    fields["external_ip"] = ip
                fields["vlan"] = vlan
                await _reject_duplicate_static_ip_section(
                    db, onu, fields, lock=lock)


async def _installed_mgmt_vlan(db: AsyncSession, onu: Onu) -> int | None:
    """VLAN manajemen yang benar-benar terpasang di ONU ini.

    Bukti pemasangan adalah infrastruktur IP Manajemen (ip-host 2
    beserta service-port/flow-nya): nomor di service_vlan_ids yang
    master VLAN-nya bertipe management, baris OLT menang atas
    global bernomor sama (pola _service_vlans). Tanpa bukti ini
    veip host 2 tidak punya IP dan klien TR-069 tidak bisa inform.
    """
    numbers = _clean_vlan_numbers(getattr(onu, "service_vlan_ids", None))
    if not numbers:
        return None
    from sqlalchemy import or_

    from app.models.vlan import Vlan
    # Tipe efektif per nomor (baris OLT menang atas global,
    # putaran 232): bentuk lama hanya memilih baris management,
    # sehingga nomor yang master OLT-nya internet tetap terpilih
    # dari baris global management-nya dan push memasang
    # infrastruktur manajemen di VLAN pelanggan.
    # Tiga kolom (putaran 595): tipe efektif per nomor saja.
    rows = (await db.execute(select(
        Vlan.vlan_id, Vlan.olt_id, Vlan.type).where(
        or_(Vlan.olt_id == onu.olt_id, Vlan.olt_id.is_(None)),
        Vlan.vlan_id.in_(numbers),
    ))).all()
    eff = onu_repo.effective_vlan_types(
        [(int(r.vlan_id), r.olt_id, r.type) for r in rows], onu.olt_id)
    return _pick_installed_mgmt_vlan(numbers, eff)


def _pick_installed_mgmt_vlan(numbers, eff) -> int | None:
    """Nomor management terpasang dari tipe efektif per nomor.

    Kandidat adalah nomor di service_vlan_ids yang master
    efektifnya management; yang baris pemenangnya milik OLT ini
    didahulukan atas yang hanya global, dan di dalam kelompok
    yang sama urutan service_vlan_ids (urutan service-port
    device) yang menentukan — deterministik, tidak bergantung
    urutan baris query."""
    candidates = [n for n in numbers
                  if eff.get(n, (None, None))[1] == "management"]
    if not candidates:
        return None
    for n in candidates:
        if eff[n][0] is not None:
            return n
    return candidates[0]


async def _wan_vlan_context(db, onu, internet_vlan=None):
    """Konteks VLAN klasifikasi WAN: (mgmt terpasang, internet).

    VLAN internet tujuan baru menang atas simpanan baris ONU.
    Kegagalan membaca VLAN manajemen terpasang bukan bukti
    apa pun: konteks manajemen kosong dan klasifikasi jatuh
    ke nama/service, unknown tetap dilewati jalur tulis.
    """
    internet = _as_vlan(internet_vlan) or _as_vlan(
        getattr(onu, "wan_vlan", None))
    try:
        mgmt = await _installed_mgmt_vlan(db, onu)
    except Exception:
        mgmt = None
    return mgmt, internet


async def _resolve_mgmt_vlan(db: AsyncSession, onu: Onu,
                             profile: Tr069Profile) -> int | None:
    """VLAN manajemen efektif untuk push mode management.

    mgmt_vlan profil menang. Kosong berarti pakai VLAN manajemen
    yang sudah terpasang di ONU ini (dari IP Manajemen).
    """
    if profile.mgmt_vlan is not None:
        return profile.mgmt_vlan
    return await _installed_mgmt_vlan(db, onu)


async def _validate_tr069_push_path(db: AsyncSession, onu: Onu,
                                    profile: Tr069Profile,
                                    vlan_mode: str) -> None:
    """Jalur inform push harus benar-benar ada sebelum CLI dikirim.

    Builder mode management hanya memasang tag VLAN dan veip
    host 2; infrastruktur ip-host 2 (service-port, flow,
    vlan-filter, ip-host) dibangun jalur IP Manajemen, bukan push
    TR-069. mgmt_vlan profil yang belum terpasang di ONU membuat
    job lama sukses dan config_method berubah tr069 padahal ONU
    tidak akan pernah inform ke ACS (putaran 169). Mode internet
    menumpang host 1: tanpa VLAN utama ONU tidak ada tag dan
    host 1 belum tentu ber-IP. Gerbang yang sama di enqueue
    (422 sebelum job antre) dan di worker (permanen, IP
    Manajemen bisa dilepas selagi job antre).
    """
    if vlan_mode == "management":
        installed = await _installed_mgmt_vlan(db, onu)
        if profile.mgmt_vlan is not None and profile.mgmt_vlan != installed:
            raise ValidationAppError(
                f"The profile specifies management VLAN {profile.mgmt_vlan}, "
                "but this ONU does not yet have a Management IP installed on "
                f"that VLAN; install a Management IP on VLAN "
                f"{profile.mgmt_vlan} first, clear mgmt_vlan "
                "in the profile, or choose internet mode")
        if installed is None:
            raise ValidationAppError(
                "Management-mode profiles require a management VLAN; "
                "fill in mgmt_vlan in the profile, install a Management IP "
                "on the ONU, or choose internet mode")
        return
    if not getattr(onu, "vlan_id", None):
        raise ValidationAppError(
            "Internet mode requires a primary VLAN on the ONU; set the "
            "ONU VLAN first or choose management mode")
    from app.models.vlan import Vlan
    # Hanya keberadaan baris master yang dinilai (putaran
    # 594): probe id, bukan entitas penuh ber-JSONB
    # uplink_ports.
    vlan_exists = await db.scalar(
        select(Vlan.id).where(Vlan.id == onu.vlan_id))
    if vlan_exists is None:
        raise ValidationAppError(
            "Primary ONU VLAN was not found in the VLAN master; "
            "fix the ONU VLAN first or choose management mode")


async def enqueue_action(db: AsyncSession, onu_id: int, kind: str,
                         body: dict, user: User, *,
                         allow_user_wan_mode: bool = False) -> int:
    if not isinstance(body, dict):
        # body bukan objek sebelumnya meledak AttributeError pada
        # body.get pertama (putaran 139).
        raise ValidationAppError("TR-069 action body must be an object")
    # Gerbang peran service cermin router manager (putaran 121),
    # dengan satu pengecualian sempit (putaran 214): set-params
    # section wan_mode yang berasal dari aksi onu-mode boleh
    # diantrekan role User, karena PRD 3.7 memberi User hak ubah
    # mode dan metode kirim (OMCI/TR-069) tidak boleh menentukan
    # hak atas aksi yang sama. Penanda allow_user_wan_mode hanya
    # dipasang jalur internal onu-mode, tidak pernah dari body
    # router TR-069; aksi TR-069 lain tetap manager-only dan
    # scope OLT tetap dinilai _scoped_onu di bawah.
    user_wan_mode = allow_user_wan_mode and kind == "set-params"\
        and str(body.get("section") or "") == "wan_mode"
    if not user_wan_mode:
        require_manager(user)
    onu = await _scoped_onu(db, onu_id, user)
    # Aksi destruktif wajib konfirmasi server (putaran 265,
    # invariant yang sama dengan aksi ONU satuan): dialog UI
    # saja tidak menghentikan panggilan API keliru. Dinilai
    # sesudah scope supaya ONU di luar cakupan tetap 404.
    # reboot ikut wajib confirm (putaran 300).
    if kind in ("factory-reset", "delete-device", "reboot") \
            and body.get("confirm") is not True:
        raise ValidationAppError(
            f"Action {kind} writes to the device: requires confirm=true")
    if kind == "push-profile":
        # Push menulis ke OLT lewat CLI: sakelar tulis dicek di pintu
        # masuk, bukan sesudah job antre dan pasti gagal di worker.
        if not app_settings.allow_write_commands:
            raise ForbiddenError(
                "ALLOW_WRITE_COMMANDS=false: write commands to the OLT are "
                "disabled")
        profile_id = body.get("profile_id")
        if profile_id is not None:
            # payload_id, bukan int() polos (putaran 136): int(True)=1
            # memilih profil 1 diam-diam lalu push menulis ke OLT,
            # int("abc") meledak ValueError 500, dan id raksasa meledak
            # galat tipe bigint. Id digit sah dikanonikkan menjadi int
            # supaya payload job menyimpan satu bentuk.
            profile_id = _payload_id(profile_id, "profile_id")
            # Gerbang enqueue hanya menilai is_active, pasangan
            # username/password, name untuk pesan, vlan_mode,
            # dan mgmt_vlan di _validate_tr069_push_path
            # (putaran 594): keberadaan password dinilai di SQL
            # supaya nilai password_enc tidak ikut termuat
            # seperti db.get entitas penuh. Worker push tetap
            # memuat entitas terkunci karena passwordnya memang
            # didekripsi untuk builder.
            row = (await db.execute(
                select(Tr069Profile.is_active, Tr069Profile.username,
                       Tr069Profile.password_enc.is_not(None)
                       .label("has_password"),
                       Tr069Profile.name, Tr069Profile.vlan_mode,
                       Tr069Profile.mgmt_vlan)
                .where(Tr069Profile.id == profile_id))).first()
            p = SimpleNamespace(
                is_active=row.is_active, username=row.username,
                has_password=row.has_password, name=row.name,
                vlan_mode=row.vlan_mode, mgmt_vlan=row.mgmt_vlan) \
                if row is not None else None
            if p is None or not p.is_active:
                raise NotFoundError("TR-069 profile not found or inactive")
            # Pasangan kredensial pincang (profil lama sebelum
            # validasi pasangan): builder hanya mengirim klausa
            # validate bila keduanya ada, jadi push akan melaporkan
            # sukses tanpa autentikasi. Tolak 422 di pintu masuk
            # dengan jalan perbaikan yang jelas, bukan job sukses
            # palsu yang ONU-nya tidak bisa inform ke ACS ber-auth.
            if bool(getattr(p, "username", None)) != bool(p.has_password):
                raise ValidationAppError(
                    f"TR-069 profile {p.name} username/password is "
                    "unpaired; fill in both or "
                    "clear both in the profile before pushing")
        # Popup pemilih profil boleh menimpa mode VLAN profil untuk push ini
        # (Manajemen atau Ikut Internet), seperti popup SmartOLT.
        vlan_mode = body.get("vlan_mode")
        if vlan_mode is not None and vlan_mode not in ("management", "internet"):
            raise ValidationAppError("vlan_mode must be management or internet")
        if profile_id is None and vlan_mode is not None:
            # Lepas profil tidak punya mode VLAN: menerima lalu
            # mengabaikannya diam-diam membuat 202 berbohong
            # seolah mode ikut diterapkan (putaran 211).
            raise ValidationAppError(
                "vlan_mode only applies when installing a profile; "
                "clear vlan_mode to detach the profile")
        # Jalur inform harus sudah ada sebelum job antre (putaran
        # 169): mgmt_vlan profil yang belum terpasang IP
        # Manajemennya di ONU dan mode internet tanpa VLAN utama
        # ditolak 422 di sini, bukan job sukses yang ONU-nya tidak
        # pernah inform (kelas putaran 25, diperluas dari sekadar
        # keduanya kosong).
        if profile_id is not None:
            effective_mode = vlan_mode or p.vlan_mode
            await _validate_tr069_push_path(db, onu, p, effective_mode)
        job = await enqueue(db, "tr069_push", olt_id=onu.olt_id, onu_id=onu.id,
                            payload={"profile_id": profile_id,
                                     "vlan_mode": vlan_mode},
                            created_by=user.id)
    elif kind in ("reboot", "factory-reset", "refresh", "delete-device", "set-params"):
        # Aksi ACS hanya untuk ONU yang profil TR-069-nya dipasang dari
        # aplikasi (config_method tr069); ONU OMCI harus memasang profil
        # dulu lewat push-profile (keputusan pemilik 2026-12-04).
        if onu.config_method != "tr069":
            # Prasyarat keadaan ONU, bukan bentuk isian: 409
            # mengikuti taksonomi repo (putaran 214).
            raise ConflictError(
                "ONU is not yet using TR-069 from the application; install a TR-069 profile first")
        if kind == "set-params":
            section = str(body.get("section") or "")
            if section not in ("ppp", "wlan", "ip", "generic", "security",
                               "security_fh",
                               "lan_dhcp", "lan_port", "voice", "general",
                               "port_forward", "wan_mode"):
                raise ValidationAppError(
                    "section must be ppp, wlan, ip, generic, security, "
                    "security_fh, lan_dhcp, lan_port, voice, general, "
                    "port_forward, or wan_mode")
            # `or 1` mengubah index 0 menjadi 1 diam-diam (salah
            # sasaran port LAN); hanya None yang berarti bawaan.
            payload = {"section": section, "fields": body.get("fields") or {},
                       "items": body.get("items") or [],
                       "wlan_index": body.get("wlan_index")
                       if body.get("wlan_index") is not None else 1,
                       "index": body.get("index")
                       if body.get("index") is not None else 1,
                       "base_path": body.get("base_path")}
            if section == "port_forward" and not payload["base_path"]:
                # Samakan base efektif dengan yang dipakai worker
                # supaya refresh sesudah set-params ikut jalan.
                payload["base_path"] = (
                    (payload["fields"] or {}).get("wan_path") or None)
            # Pertahankan-kredensial wan_mode (putaran 282):
            # password null memakai password tersimpan, username
            # null memakai username tersimpan, supaya role User
            # (password tersimpan tidak ditampilkan kepadanya)
            # bisa mengubah WAN VLAN saja. Pasangan teresolusi
            # masuk payload job (tersensor seperti password
            # ketikan) dan penanda _pppoe_password_kept membuat
            # validasi ulang worker menilai password warisan
            # sebagai password ACS yang hidup, bukan token CLI.
            pppoe_password_kept = False
            if section == "wan_mode":
                _fields = payload["fields"]
                if isinstance(_fields, dict)\
                        and _fields.get("wan_mode") == "pppoe"\
                        and _fields.get("pppoe_password") is None:
                    _stored_password = None
                    _enc = getattr(onu, "pppoe_password_enc", None)
                    if _enc:
                        try:
                            _stored_password = decrypt_secret(_enc)
                        except Exception:
                            raise ValidationAppError(
                                "Stored PPPoE password cannot be "
                                "read; type the password again") from None
                    try:
                        _user, _password, pppoe_password_kept = \
                            resolve_pppoe_credentials(
                                _fields.get("pppoe_username"), None,
                                getattr(onu, "pppoe_username", None),
                                _stored_password,
                                enforce_password_pattern=False)
                    except ValueError as exc:
                        raise ValidationAppError(str(exc)) from exc
                    _fields["pppoe_username"] = _user
                    _fields["pppoe_password"] = _password
            _validate_set_params(
                payload, pppoe_password_kept=pppoe_password_kept)
            if pppoe_password_kept:
                payload["fields"]["_pppoe_password_kept"] = True
            if section == "wan_mode":
                await _reject_duplicate_static_wan_ip(
                    db, onu, payload["fields"])
            elif section == "ip":
                await _reject_duplicate_static_ip_section(
                    db, onu, payload["fields"])
            elif section == "generic":
                await _reject_duplicate_static_generic(
                    db, onu, payload["items"])
            job = await enqueue(db, "tr069_set_params", olt_id=onu.olt_id,
                                onu_id=onu.id, payload=payload, created_by=user.id)
            await db.commit()
            return job.id
        job_type = {"reboot": "tr069_reboot",
                    "factory-reset": "tr069_factory_reset",
                    "refresh": "tr069_refresh",
                    "delete-device": "tr069_delete_device"}[kind]
        payload = {}
        if kind == "refresh":
            # Refresh per kartu: path subtree IGD yang dimuat ulang
            # dari perangkat (kosong = refresh interfaces WAN).
            # Satu validator dengan worker (_refresh_paths) supaya
            # aturan enqueue dan eksekusi tidak berpisah.
            payload = {"paths": _resolve_refresh_paths(body)}
        job = await enqueue(db, job_type, olt_id=onu.olt_id, onu_id=onu.id,
                            payload=payload, created_by=user.id,
                            max_attempts=1 if kind in ("reboot", "factory-reset") else 3)
    else:
        raise ValidationAppError(f"Unknown TR-069 action: {kind}")
    await db.commit()
    return job.id


# ---------------------------------------------------------------- eksekusi job

async def _load_onu_pon(db: AsyncSession, job: Job) -> tuple[Onu, PonPort]:
    onu = await db.get(Onu, job.onu_id) if job.onu_id else None
    if onu is None or onu.deleted_at is not None:
        raise NotFoundError(f"ONU {job.onu_id} not found")
    pon = await db.get(PonPort, onu.pon_port_id)
    if pon is None:
        raise NotFoundError(f"PON port {onu.pon_port_id} not found")
    if onu.onu_index is None:
        raise ValidationAppError(
            f"ONU {onu.serial_number} does not yet have an ONU ID on the device")
    return onu, pon


def _stored_wan_fields(onu) -> dict | None:
    """Fields wan_mode dari niat WAN tersimpan baris ONU, atau None.

    None berarti tidak ada WAN yang wajib dipasang ulang:
    wan_mode kosong/webpage (halaman web ONU mengelola WAN-nya
    sendiri, tidak ada koneksi ACS yang dipasang) atau nilai
    warisan tak dikenal. Password PPPoE sengaja tidak ikut
    fields: worker wan_mode meresolusinya dari simpanan
    terenkripsi baris yang sama, jadi rantai ini tidak
    menyalin rahasia ke payload job baru.
    """
    onu_mode = getattr(onu, "onu_mode", None)
    wan_mode = getattr(onu, "wan_mode", None)
    wan_vlan = getattr(onu, "wan_vlan", None)
    if onu_mode == "bridging" or wan_mode == "bridging":
        return {"onu_mode": "bridging", "wan_mode": "webpage",
                "wan_vlan": wan_vlan}
    if wan_mode not in ("dhcp", "static", "pppoe"):
        return None
    fields: dict = {"onu_mode": "routing", "wan_mode": wan_mode,
                    "wan_vlan": wan_vlan}
    if wan_mode == "pppoe":
        fields["pppoe_username"] = getattr(
            onu, "pppoe_username", None)
        fields["pppoe_password"] = None
    elif wan_mode == "static":
        fields["wan_ip"] = getattr(onu, "wan_ip_address", None)
        fields["subnet_mask"] = getattr(onu, "wan_subnet_mask", None)
        fields["gateway"] = getattr(onu, "wan_gateway", None)
        fields["dns"] = getattr(onu, "wan_dns", None)
    return fields


def _stored_wan_proven(fields: dict, derived: dict | None) -> bool:
    """Niat WAN tersimpan terbukti terpasang di pohon ACS.

    Dinilai dari derive yang sama dengan Detail: mode dan VLAN
    wajib cocok, PPPoE wajib username yang sama, statis wajib
    IP + mask + gateway terbaca sama (trio absen di pohon
    adalah belum terbukti, keluarga item 14). Pohon tidak
    terbaca atau mode tidak terbaca bukan bukti terpasang.
    """
    if not derived:
        return False
    if fields.get("wan_vlan") is not None and derived.get(
            "wan_vlan") != fields["wan_vlan"]:
        return False
    if fields["onu_mode"] == "bridging":
        return derived.get("onu_mode") == "bridging" \
            and derived.get("wan_mode") == "bridging"
    if derived.get("wan_mode") != fields["wan_mode"]:
        return False
    if fields["wan_mode"] == "pppoe":
        return bool(fields.get("pppoe_username")) and derived.get(
            "pppoe_username") == fields["pppoe_username"]
    if fields["wan_mode"] == "static":
        return derived.get("wan_ip_address") == fields.get("wan_ip") \
            and derived.get("wan_subnet_mask") == fields.get(
                "subnet_mask") \
            and derived.get("wan_gateway") == fields.get("gateway")
    return True


async def _fresh_derived_after_push(
        client, device_id: str, derived: dict | None,
        initial_inform, evidence_not_before,
) -> dict | None:
    """Derive dari pohon segar sesudah push, atau None.

    Item 17 antrean test ONU: push-profile ulang menghilangkan
    WANPPPConnection dari perangkat, tetapi penilaian item 16
    membaca pohon ACS apa adanya. Pohon pra-push masih
    menampilkan PPP (registrasi serial cocok seketika, CLI
    berjalan sesudahnya, inform yang membuktikan penghapusan
    baru bergerak belakangan), jadi WAN dinilai terbukti dan
    rantai tidak terpicu. Bukti terpasang karena itu wajib
    segar: refresh WANDevice.1 sesudah push lalu baca ulang.
    Refresh yang hanya terantre menunggu inform bergerak
    terbatas lalu refresh diulang; kesegaran yang tidak
    terbukti menjawab None supaya pemanggil merantai
    pemasangan ulang, bukan percaya pohon basi. Klien tanpa
    refresh (fake tes lama) mempertahankan penilaian lama.
    """
    refresh = getattr(client, "refresh", None)
    if refresh is None:
        return derived
    deadline = asyncio.get_running_loop().time() \
        + PUSH_WAN_FRESH_WAIT_S
    while True:
        try:
            queued = await refresh(
                device_id, "InternetGatewayDevice.WANDevice.1")
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - kesegaran tak terbukti
            queued = True
        if not queued:
            try:
                return _derive_from_device(
                    await client.get_device(device_id))
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - pohon tak terbaca
                return None
        # Refresh terantre: tunggu inform bergerak melewati awal
        # push (atau dari inform awal bila jangkar tidak ada),
        # lalu ulangi refresh pada sesi inform itu.
        moved = False
        while asyncio.get_running_loop().time() < deadline:
            remaining = deadline \
                - asyncio.get_running_loop().time()
            await asyncio.sleep(
                min(PUSH_WAN_FRESH_POLL_S, remaining))
            try:
                raw = await client.get_device(device_id)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - lanjut menunggu
                continue
            inform_at = acs.parse_last_inform(
                raw.get("_lastInform")) \
                if isinstance(raw, dict) else None
            if inform_at is None:
                continue
            if evidence_not_before is not None:
                moved = inform_at >= evidence_not_before
            else:
                moved = initial_inform is None \
                    or inform_at > initial_inform
            if moved:
                break
        if not moved:
            return None


async def _chain_stored_wan(
        db: AsyncSession, job: Job, onu, client,
        device_id: str | None, registered: bool,
        evidence_not_before=None, *, refresh_unproven: bool = False,
) -> tuple[int | None, str | None, str | None]:
    """Rantai pemasangan ulang WAN tersimpan yang belum terbukti.

    Item 16 antrean test ONU: authorize TR-069 mati meninggalkan
    WAN PPPoE tersimpan yang rantai OMCI-nya ditolak ONT;
    menyalakan TR-069 dari Detail (push-profile) memasang profil
    tetapi tidak memasang ulang WAN itu, ACS PPP tetap kosong
    sampai pemulihan manual. Item 20 pemicu yang sama lewat
    reboot ACS: WAN PPPoE hilang dari perangkat sesudah boot.
    Item 21 pemicu delete-device: pohon pendaftaran ulang
    terpotong dan PPP tidak terbaca sampai refresh WANDevice.
    Ketiga pemanggil menilai niat WAN tersimpan terhadap pohon
    ACS segar: sudah terbukti terpasang tidak dirantai
    (idempoten, WAN operator tidak ditulis ulang), belum
    terbukti dirantai sebagai job tr069_set_params section
    wan_mode dalam transaksi yang sama dengan tulis balik job
    pemanggil (commit mark_success worker ter-fencing token
    klaim, jadi hasil pemanggil dan rantai mendarat atomik).
    refresh_unproven (jalur reboot dan delete-device)
    me-refresh WANDevice dulu sebelum ketiadaan PPP di pohon
    inform boot/pendaftaran ulang dipercaya: pohon itu bisa
    terpotong, dan refresh yang membuktikan PPP ada
    menghindarkan pemasangan ulang yang tidak perlu.

    Kegagalan membangun/mengantrekan rantai tidak membatalkan
    profil yang terbukti terpasang: config_state ditandai
    failed dan sebabnya disebut di hasil job (chained_error +
    catatan pesan), bukan sukses diam. Job wan_mode aktif yang
    isinya sama adalah rantai percobaan sebelumnya dan
    diadopsi; job set-params aktif bagian lain tidak diadopsi.
    """
    fields = _stored_wan_fields(onu)
    if fields is None:
        return None, None, None
    derived = None
    initial_inform = None
    if registered and client is not None and device_id:
        try:
            raw = await client.get_device(device_id)
            derived = _derive_from_device(
                raw, internet_vlan=getattr(onu, "wan_vlan", None))
            initial_inform = acs.parse_last_inform(
                raw.get("_lastInform")) \
                if isinstance(raw, dict) else None
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - pohon tak terbaca = belum terbukti
            derived = None
    if _stored_wan_proven(fields, derived) \
            and registered and client is not None and device_id:
        # Terbukti di pohon yang mungkin basi pra-push belum
        # cukup (item 17): nilai ulang dari pohon segar
        # sesudah refresh WANDevice, atau rantai bila
        # kesegaran tidak terbukti.
        derived = await _fresh_derived_after_push(
            client, device_id, derived, initial_inform,
            evidence_not_before)
    if _stored_wan_proven(fields, derived):
        if getattr(onu, "config_state", None) == "failed":
            # WAN terbukti terpasang di pohon ACS: tanda failed
            # dari kegagalan rantai sebelumnya sembuh, sama
            # seperti keberhasilan wan_mode berikutnya.
            onu.config_state = "success"
        return None, None, None
    if refresh_unproven and registered and client is not None \
            and device_id:
        # Ketiadaan di pohon inform boot belum tentu ketiadaan
        # di perangkat (item 20): refresh WANDevice membuktikan
        # ulang sebelum rantai dipicu. Kesegaran tidak terbukti
        # (refresh terantre, inform diam) menjawab None dan
        # rantai tetap terpicu, arah aman yang sama item 17.
        derived = await _fresh_derived_after_push(
            client, device_id, derived, initial_inform,
            evidence_not_before)
        if _stored_wan_proven(fields, derived):
            if getattr(onu, "config_state", None) == "failed":
                onu.config_state = "success"
            return None, None, None
    if fields["wan_mode"] == "pppoe":
        # PPP belum terbukti: IP WAN simpanan (kasus item 20
        # persis IP management) adalah sisa basi sampai PPP
        # terbukti lagi, keadaan antara selama rantai berjalan
        # tampil kosong jujur, bukan IP management.
        onu.wan_ip_address = None
    try:
        validate_fields = dict(fields)
        if fields["wan_mode"] == "pppoe":
            # Pasangan kredensial tersimpan dinilai utuh sebelum
            # rantai diantrekan; password hanya untuk validasi
            # ini, payload rantai tetap tanpa password.
            enc = getattr(onu, "pppoe_password_enc", None)
            stored_password = None
            if enc:
                try:
                    stored_password = decrypt_secret(enc)
                except Exception:
                    raise ValidationAppError(
                        "Stored PPPoE password cannot be read; "
                        "type the password again") from None
            try:
                resolve_pppoe_credentials(
                    fields.get("pppoe_username"), None,
                    fields.get("pppoe_username"), stored_password,
                    enforce_password_pattern=False)
            except ValueError as exc:
                raise ValidationAppError(str(exc)) from exc
            validate_fields["pppoe_password"] = stored_password
        normalized = _validate_wan_mode_fields(
            validate_fields,
            pppoe_password_kept=fields["wan_mode"] == "pppoe")
        if normalized:
            fields = {**fields, **normalized}
            if fields["wan_mode"] == "pppoe":
                fields["pppoe_password"] = None
        await _reject_duplicate_static_wan_ip(db, onu, fields)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - dicatat jujur di bawah
        onu.config_state = "failed"
        reason = getattr(exc, "message", None) or type(exc).__name__
        return None, type(exc).__name__, (
            "Stored WAN could not be reinstalled automatically "
            f"({reason}); configuration marked failed, reinstall "
            "it via ONU Mode or Resync.")
    try:
        chained = await enqueue(
            db, "tr069_set_params", olt_id=onu.olt_id,
            onu_id=onu.id,
            payload={"section": "wan_mode", "fields": fields},
            created_by=job.created_by)
    except ConflictError as exc:
        active_id = (getattr(exc, "extra", None) or {}).get(
            "active_job_id")
        # Hanya tipe + payload yang dibandingkan di bawah;
        # db.get entitas penuh ikut menarik result JSONB job
        # aktif hanya untuk dibuang (putaran 597).
        active = (await db.execute(
            select(Job.job_type, Job.payload)
            .where(Job.id == active_id))).first() \
            if isinstance(active_id, int) \
            and not isinstance(active_id, bool) else None
        active_fields = ((active.payload or {}).get("fields")
                         if active is not None else None)
        core = ("onu_mode", "wan_mode", "wan_vlan",
                "pppoe_username", "wan_ip", "subnet_mask",
                "gateway", "dns")

        def _same(k):
            if k == "wan_mode" and fields["onu_mode"] == "bridging":
                # webpage/bridging/None satu arti pada bridging:
                # bentuk UI, bentuk rantai authorize, dan bentuk
                # rantai push ini.
                return active_fields.get(k) in (
                    None, "webpage", "bridging")
            return active_fields.get(k) == fields.get(k)

        if active is not None \
                and active.job_type == "tr069_set_params" \
                and (active.payload or {}).get("section") == "wan_mode" \
                and isinstance(active_fields, dict) \
                and all(_same(k) for k in core):
            return active_id, None, (
                "Stored WAN reinstall already queued "
                f"(job {active_id}).")
        onu.config_state = "failed"
        return None, type(exc).__name__, (
            "Stored WAN could not be queued for reinstall "
            "because another TR-069 change is still active; "
            "configuration marked failed, reinstall it via "
            "ONU Mode or Resync.")
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - dicatat jujur di bawah
        onu.config_state = "failed"
        return None, type(exc).__name__, (
            "Stored WAN could not be queued for reinstall "
            f"({type(exc).__name__}); configuration marked "
            "failed, reinstall it via ONU Mode or Resync.")
    return chained.id, None, (
        f"Stored WAN reinstall queued (job {chained.id}).")


async def run_tr069_push(db: AsyncSession, job: Job, driver: OltDriver) -> dict:
    if not app_settings.allow_write_commands:
        raise ForbiddenError(
            "ALLOW_WRITE_COMMANDS=false: write commands to the OLT are disabled")
    onu, pon = await _load_onu_pon(db, job)
    payload = _job_payload(job)
    profile_id = payload.get("profile_id")
    if profile_id is None:
        from app.services import onu_service
        await onu_service._require_position_serial(driver, pon, onu)
        result = await driver.set_tr069_profile(
            pon.slot, pon.port, onu.onu_index, acs_url=None)

        async def _remove_log():
            await log_activity(
                db, action="onu.tr069_remove", entity_type="onu",
                entity_id=str(onu.id), success=result.success,
                user_id=job.created_by, job_id=job.id, olt_id=onu.olt_id,
                onu_id=onu.id, raw_command=result.raw_command,
                raw_output=result.raw_output)

        await _remove_log()
        if not result.success:
            # Commit log ter-fencing token klaim (287 C4, pola
            # 269 C5): commit polos zombie ikut mempersistensikan
            # mutasi pending-nya sesudah klaim pengganti selesai.
            await job_repo.fenced_log_commit(
                db, job.id, getattr(job, "started_at", None),
                _remove_log)
            # transient (write timeout dsb.) di-retry worker, bukan
            # ditutup permanen (putaran 44 C-P1).
            raise result_error(result, "OLT rejected TR-069 detachment")
        # Device ACS lama dibersihkan seperti jalur hapus
        # (putaran 236 C4): mengosongkan genieacs_device_id tanpa
        # cleanup melupakan id-nya, sehingga hapus/auto-hapus ONU
        # sesudah lepas profil tidak pernah membersihkan device
        # yatim itu. Penjaga adopsi ulang handler cleanup
        # melindungi push ulang yang mendaftar device yang sama
        # sebelum cleanup berjalan.
        old_device_id = onu.genieacs_device_id
        onu.config_method = "omci"
        onu.tr069_profile_id = None
        onu.genieacs_device_id = None
        if old_device_id:
            await enqueue_device_cleanup(
                db, olt_id=onu.olt_id, onu_id=onu.id,
                device_id=old_device_id, created_by=job.created_by)
        return {"raw_command": result.raw_command,
                "message": "TR-069 disabled, configuration returned to OMCI."}
    profile_id = _payload_int(
        profile_id, "profile_id", 1, 9_223_372_036_854_775_807)
    # Kunci FOR SHARE sampai commit worker: hapus/edit profil
    # (FOR UPDATE) menunggu, jadi CLI tidak berjalan di atas profil
    # yang barisnya hilang sebelum tulis balik FK mendarat.
    profile = await db.scalar(
        select(Tr069Profile).where(Tr069Profile.id == profile_id)
        .with_for_update(read=True)
        .execution_options(populate_existing=True))
    if profile is None:
        raise NotFoundError(f"TR-069 profile {profile_id} not found")
    if not profile.is_active:
        # Profil dinonaktifkan sesudah job antre: jangan dorong
        # profil yang sudah ditarik operator ke perangkat.
        raise CommandRejectedError(
            f"TR-069 profile {profile.name} is already inactive")
    # URL ACS dinilai ulang di worker (putaran 293): validator
    # simpan profil menolak host rusak/loopback, tetapi baris
    # warisan/impor lama yang lolos validator masa kini tetap
    # terkirim builder (yang hanya menilai skema/userinfo/
    # port/fragment), job sukses, dan ONU tidak pernah inform.
    # ValidationAppError permanen sebelum CLI apa pun.
    _validate_service_url(profile.acs_url, "ACS", allow_loopback=False)
    password = (decrypt_credential(
        profile.password_enc, "TR-069 profile password")
        if profile.password_enc else None)
    # Mode VLAN push ini: pilihan popup menang atas bawaan profil.
    vlan_mode = payload.get("vlan_mode") or profile.vlan_mode
    # Jalur inform dinilai ulang di worker (putaran 169): IP
    # Manajemen bisa dilepas atau VLAN utama diganti selagi job
    # antre, dan push tanpa jalur inform tidak boleh berakhir
    # sukses palsu. ValidationAppError permanen di worker.
    await _validate_tr069_push_path(db, onu, profile, vlan_mode)
    internet_vlan = None
    if vlan_mode == "internet" and onu.vlan_id:
        from app.models.vlan import Vlan
        # Hanya nomor VLAN internet yang diteruskan builder
        # (putaran 594): skalar vlan_id, bukan entitas penuh
        # ber-JSONB uplink_ports. Baris hilang tetap None.
        internet_vlan = await db.scalar(
            select(Vlan.vlan_id).where(Vlan.id == onu.vlan_id))
    # VLAN manajemen efektif: profil menang; kosong berarti pakai
    # VLAN manajemen yang sudah terpasang di ONU (IP Manajemen).
    mgmt_vlan = await _resolve_mgmt_vlan(db, onu, profile)\
        if vlan_mode == "management" else profile.mgmt_vlan
    # Serial posisi diverifikasi sebelum perintah acs pertama dan
    # sebelum penantian inform dimulai: profil tidak boleh terdorong
    # ke ONU pengganti di posisi yang sama (putaran 107 D1).
    from app.services import onu_service
    await onu_service._require_position_serial(driver, pon, onu)
    # Pencarian device ACS berjalan BERSAMAAN dengan CLI: ONU inform
    # beberapa detik sesudah perintah acs terkirim, jauh sebelum
    # `write` selesai di bawah beban OLT. Menunggu inform sesudah CLI
    # selesai menumpuk dua penantian jadi satu job lambat (kasus
    # 2026-12-05: inform 5 detik, job selesai 85 detik).
    # Klien ACS dan IP manajemen disiapkan dulu secara berurutan:
    # task penantian hanya memakai HTTP NBI, tidak menyentuh sesi DB
    # yang sama dengan jalur utama (AsyncSession tidak aman konkuren).
    try:
        acs_client = await _client(db)
    except ForbiddenError:
        # Fitur TR-069 dinonaktifkan sesudah job antre: push tidak
        # boleh tetap mendorong profil ke ONU. ForbiddenError
        # permanen di worker, job ditutup jujur.
        raise
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 - tanpa klien ACS penantian dilewati
        acs_client = None
    mgmt_ip = None
    if acs_client is not None:
        try:
            mgmt_ip = await _onu_mgmt_ip(db, onu)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - IP manajemen hanya cadangan pencocokan
            mgmt_ip = None
    # Jangkar kesegaran bukti WAN (item 17): inform yang
    # membuktikan keadaan sesudah push wajib bergerak sesudah
    # titik ini; pohon sebelum titik ini bisa menampilkan WAN
    # yang push ini sendiri hapus dari perangkat.
    push_started_at = datetime.now(UTC)
    registration = asyncio.create_task(
        _await_registration(
            acs_client, onu.serial_number, mgmt_ip,
            pppoe_username=getattr(onu, "pppoe_username", None)))\
        if acs_client is not None else None
    try:
        result = await driver.set_tr069_profile(
            pon.slot, pon.port, onu.onu_index, acs_url=profile.acs_url,
            username=profile.username, password=password,
            mgmt_vlan=mgmt_vlan, mgmt_priority=profile.mgmt_priority,
            vlan_mode=vlan_mode, internet_vlan=internet_vlan)
    except BaseException:
        if registration is not None:
            registration.cancel()
        raise
    async def _push_log():
        await log_activity(
            db, action="onu.tr069_push", entity_type="onu",
            entity_id=str(onu.id), success=result.success,
            user_id=job.created_by, job_id=job.id, olt_id=onu.olt_id,
            onu_id=onu.id, raw_command=result.raw_command,
            raw_output=result.raw_output)

    try:
        await _push_log()
    except BaseException:
        # Pembatalan job di titik tunggu log meninggalkan
        # task registrasi polling ACS sampai batasnya
        # sendiri (putaran 297): batalkan seperti jalur
        # galat CLI di atas. Penantian `await registration`
        # di bawah meneruskan pembatalan ke task itu
        # sendiri, jadi titik ini satu-satunya celah.
        if registration is not None:
            registration.cancel()
        raise
    if not result.success:
        if registration is not None:
            registration.cancel()
        # Commit log ter-fencing token klaim (287 C4, pola
        # 269 C5).
        await job_repo.fenced_log_commit(
            db, job.id, getattr(job, "started_at", None), _push_log)
        raise result_error(result, "OLT rejected the TR-069 profile")
    onu.config_method = "tr069"
    onu.tr069_profile_id = profile.id
    # Tunggu inform pertama di dalam job (maks 90 detik sejak CLI
    # mulai, cek tiap 2 detik) supaya panel TR-069 langsung menemukan
    # device-nya begitu job selesai, bukan menjawab "belum terdaftar"
    # sampai pencarian berikutnya. Pencocokan memakai serial dan IP
    # manajemen (serial pabrik F660 tidak berhubungan dengan serial
    # GPON). Tidak terdaftar dalam 90 detik bukan kegagalan job:
    # profil sudah terpasang, inform berkala menyusul.
    device_id = await registration if registration is not None else None
    registered = device_id is not None
    # Pendaftaran pertama dinilai per record, bukan per
    # keberadaan id tersimpan (putaran 295): CPE yang
    # terdaftar ulang sebagai record baru (product class
    # berubah) adalah pendaftaran pertama record itu, jadi
    # pembukaan akses WAN bawaan FiberHome tidak terlewat
    # hanya karena record lamanya pernah terikat.
    was_registered = registered and onu.genieacs_device_id == device_id
    if registered and len(device_id) <= GENIEACS_DEVICE_ID_MAX_LEN:
        # Binding disimpan di bawah kunci device (269 C6):
        # cleanup device yatim yang memegang kunci bisa sedang
        # menghapus device ini; sesudah kunci didapat
        # keberadaannya diverifikasi ulang supaya binding
        # tidak menunjuk device yang baru terhapus.
        if not await lock_acs_device(db, device_id):
            raise DriverError(
                "The GenieACS device is being cleaned up; "
                "the push will be retried")
        if acs_client is not None\
                and await acs_client.get_device(device_id) is None:
            registered = False
        elif await _active_genieacs_holder(
                db, device_id, onu.id) is not None:
            # Device yang sama masih terikat ONU aktif lain
            # (mis. CPE pindah OLT dan baris lama belum
            # dihapus): mengikatnya juga membuat aksi ACS
            # kedua baris menyasar CPE yang sama. Gagal jujur
            # supaya operator melepas baris lama dulu.
            raise CommandRejectedError(
                "The GenieACS device is already bound to another "
                "active ONU; detach or delete the old ONU first")
        else:
            displaced = onu.genieacs_device_id
            onu.genieacs_device_id = device_id
            await _enqueue_displaced_cleanup(
                db, onu, displaced, device_id,
                created_by=job.created_by)
    message = f"TR-069 profile {profile.name} installed"\
        + ("; ONU is already registered in GenieACS." if registered
           else "; ONU will inform to the ACS.")
    # Pendaftaran pertama FiberHome: buka akses WAN bawaan (ACL
    # aktif + aturan ALL/WAN) supaya ONU langsung bisa diakses
    # remote (keputusan pemilik 2026-12-05). Idempoten dan hanya
    # pendaftaran pertama: push ulang tidak membuka lagi ACL yang
    # sengaja ditutup operator. Gagal membuka tidak menggagalkan
    # push; sebabnya disebut di pesan hasil.
    if registered and not was_registered and acs_client is not None:
        note = await _open_fh_wan_default(acs_client, device_id)
        if note:
            message += f" {note}"
    # WAN tersimpan yang belum terbukti di ACS dipasang ulang
    # sebagai rantai wan_mode (item 16): menyalakan TR-069 dari
    # Detail sesudah authorize TR-069 mati tidak boleh berakhir
    # profil terpasang tetapi internet pelanggan kosong diam.
    chained_job_id, chained_error, chain_note = \
        await _chain_stored_wan(
            db, job, onu, acs_client, device_id, registered,
            evidence_not_before=push_started_at)
    if chain_note:
        message += f" {chain_note}"
    return {"raw_command": result.raw_command, "message": message,
            "chained_job_id": chained_job_id,
            "chained_error": chained_error}


async def _open_fh_wan_default(client, device_id: str) -> str | None:
    """Buka akses WAN bawaan FiberHome sesudah pendaftaran pertama.

    Mengembalikan catatan hasil untuk pesan job, atau None bila
    device bukan FiberHome / bawaan sudah terbuka. Keadaan yang
    dituju sama dengan bawaan kartu Security: saklar utama ACL
    aktif dan satu aturan aktif ALL dari WAN (IP kosong = semua).
    """
    try:
        # Hasil refresh dinilai (putaran 293): refresh terantre
        # berarti pohon di bawah adalah pohon inform terakhir,
        # bukan bacaan ACL segar; penilaian "sudah terbuka"
        # dari pohon itu tidak boleh diam sebagai None.
        refresh_queued = bool(
            await client.refresh(device_id, acs.FH_ACL_BASE))
        device = await client.get_device(device_id)
        if not device:
            return None
        fh = acs.fh_acl_of(device)
        if fh is None:
            return None
        changed = []
        queued_notes = []
        if fh.get("enable") is not True:
            fields: dict = {"action": "set_master", "acl_enable": True}
            if fh.get("remote_access") is not None:
                fields["remote_access"] = True
            res = await acs.edit_fh_acl(client, device_id, fields)
            if res.get("failed"):
                return ("Default WAN access failed to open: "
                        "the ACL master switch was rejected by the device.")
            if res.get("failed_transient"):
                return ("Default WAN access is not yet open: "
                        "the ACL master switch failed temporarily.")
            if res.get("queued"):
                queued_notes.append("master switch")
            changed.append("master switch")
        rules = fh.get("rules") or []
        # Terbuka berarti keadaan bawaan yang diputuskan:
        # aturan aktif ALL/WAN ber-IP kosong terbukti termuat
        # (putaran 293). Aturan WAN terbatas (TCP saja atau
        # rentang IP terisi) dan field belum termuat (None)
        # bukan bukti akses web WAN terbuka.
        has_open_wan = any(
            r.get("enable") is True
            and str(r.get("interface") or "").upper() == "WAN"
            and str(r.get("protocol") or "").upper() == "ALL"
            and r.get("start_ip") == ""
            and r.get("end_ip") == ""
            for r in rules)
        if not has_open_wan:
            res = await acs.edit_fh_acl(client, device_id, {
                "action": "add", "enable": True, "start_ip": "",
                "end_ip": "", "protocol": "ALL", "interface": "WAN"})
            if res.get("failed"):
                return ("Default WAN access failed to open: "
                        "the ALL/WAN rule was rejected by the device.")
            if res.get("failed_transient"):
                return ("Default WAN access is not yet open: "
                        "the ALL/WAN rule failed temporarily.")
            if res.get("queued"):
                queued_notes.append("ALL/WAN rule")
            changed.append("ALL/WAN rule")
        if changed:
            note = ("FiberHome WAN access opened by default ("
                    + ", ".join(changed) + ").")
            if queued_notes:
                # Task terantre belum diterima perangkat: pesan job
                # tidak boleh mengklaim akses sudah terbuka.
                note = ("FiberHome WAN access queued to open by default ("
                        + ", ".join(changed)
                        + "); it takes effect after the next inform.")
            return note
        if refresh_queued:
            return ("Default WAN access is not yet verified: "
                    "the ACL refresh is queued until the next inform.")
        return None
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - bawaan tidak menggagalkan push
        return f"Default WAN access failed to open: {exc}"


async def _await_registration(client, serial_number: str,
                              mgmt_ip: str | None,
                              pppoe_username: str | None = None) -> str | None:
    """Cari device ONU ini di GenieACS tiap 2 detik, maks 90 detik.

    Berjalan sebagai task bersamaan dengan CLI push; hanya HTTP NBI,
    tidak menyentuh sesi DB. NBI sesaat tidak terbaca bukan bukti ONU
    belum inform: penantian lanjut ke cek berikutnya. Galat apa pun
    menjawab None (penantian inform tidak menggagalkan push yang
    CLI-nya sudah berhasil).

    Username PPPoE diteruskan ke pencarian sama seperti jalur
    resolusi _verified_device: tanpa itu penjaga pppoe_conflicts
    pada cadangan IP manajemen tidak pernah berlaku di jalur push,
    dan device basi pelanggan lain yang masih memegang IP sewa
    yang sama bisa terikat ke ONU ini lalu dibuka akses WAN-nya
    (putaran 92).
    """
    try:
        wait_started_at = datetime.now(UTC)
        deadline = asyncio.get_running_loop().time() + 90
        while True:
            try:
                # Anggaran pencarian adalah sisa tenggat penantian
                # ini: satu pencarian lambat tidak boleh melewati
                # 90 detik lalu menunda penyelesaian job push.
                device_id = await client.find_device_id(
                    serial_number, mgmt_ip,
                    pppoe_username=pppoe_username,
                    budget_s=max(
                        deadline - asyncio.get_running_loop().time(), 0.0))
            except acs.AcsError:
                device_id = None
            if device_id:
                # Kecocokan serial langsung diterima; kecocokan
                # berbasis IP saja wajib inform sesudah penantian
                # dimulai (putaran 214): device basi pelanggan
                # lama yang IP manajemennya dipakai ulang sudah
                # ada sebelum push ini dan inform terakhirnya
                # mendahului penantian, sedangkan ONU ini inform
                # sesudah perintah acs terkirim. Tanpa gerbang
                # ini poll pertama mengikat ONU baru ke device
                # lama dan menyatakan terdaftar.
                raw = _memoized_raw(client, device_id)
                if raw is None:
                    get_device = getattr(client, "get_device", None)
                    if get_device is not None:
                        try:
                            raw = await get_device(device_id)
                        except asyncio.CancelledError:
                            raise
                        except Exception:  # noqa: BLE001 - temuan diterima apa adanya
                            raw = None
                if raw is None:
                    # Pohon tidak terbaca: temuan pencarian
                    # diterima apa adanya (perilaku lama) —
                    # pencarian itu sendiri sudah memverifikasi
                    # identitas di sisi klien nyata.
                    return device_id
                serial_matches = getattr(client, "serial_matches", None)
                if serial_matches is None:
                    return device_id
                if serial_matches(serial_number, raw):
                    return device_id
                inform_at = acs.parse_last_inform(
                    raw.get("_lastInform"))\
                    if isinstance(raw, dict) else None
                if inform_at is not None and inform_at >= wait_started_at:
                    return device_id
                device_id = None
            if asyncio.get_running_loop().time() >= deadline:
                return None
            await asyncio.sleep(2)
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 - penantian inform tidak menggagalkan push
        return None


async def _onu_mgmt_ip(db: AsyncSession, onu: Onu) -> str | None:
    """IP manajemen ONU untuk pencocokan device ACS.

    Objek ONU dari jalur baca bisa membawa ip_address belum termuat
    (identity map dari query serial), jadi nilai kosong dibaca ulang
    eksplisit dari DB, bukan dipercaya sebagai tidak ada IP.
    """
    if getattr(onu, "ip_address", None):
        return str(onu.ip_address)
    # ip_address yang sudah termuat dan kosong adalah jawaban
    # sah "tidak ada IP": membaca ulang DB hanya untuk
    # mengonfirmasi kekosongan yang sama membayar satu round
    # trip per permintaan TR-069 ONU tanpa IP manajemen
    # (putaran 276 E). Bacaan ulang di bawah hanya untuk
    # objek yang kolomnya memang belum termuat (identity map
    # query serial/load_only) atau bukan instans ORM.
    from sqlalchemy import inspect as _sa_inspect

    state = _sa_inspect(onu, raiseerr=False)
    if state is not None and "ip_address" not in state.unloaded:
        return None
    scalar = getattr(db, "scalar", None)
    if scalar is None or getattr(onu, "id", None) is None:
        return None
    value = await scalar(
        select(Onu.ip_address).where(Onu.id == onu.id))
    return str(value) if value else None


def _memoized_raw(client, device_id: str) -> dict | None:
    """Raw terverifikasi dari memo klien pencarian, bila klien punya.

    Klien palsu tes yang hanya menyediakan find_device_id tidak
    punya memo: jawabannya None dan pemanggil mengambil pohonnya
    lewat get_device seperti bentuk lama."""
    verified_raw = getattr(client, "verified_raw", None)
    if verified_raw is None:
        return None
    return verified_raw(device_id)


async def _verified_device(
        client: acs.GenieAcsClient, onu: Onu,
        mgmt_ip: str | None = None,
        budget_s: float = 30.0,
        allow_stale_refresh: bool = True,
        projection: str | None = None) -> tuple[str | None, dict | None]:
    """(device_id, raw) yang terbukti milik ONU ini.

    Id tersimpan yang serial dan IP-nya tidak cocok tidak langsung
    ditolak: ONT yang serial pabriknya tidak berhubungan dengan
    serial GPON (F660) hanya bisa diverifikasi lewat IP manajemen,
    dan IP itu justru diisi derive dari device ini, lingkaran yang
    membuat ONU 621 tidak pernah terderive (2026-12-05). Penolakan
    sesudah replace dipertahankan lewat pencarian ulang: bila
    serial kini menemukan device LAIN, device lain itu yang
    dipakai; bila pencarian tidak menemukan apa-apa, id tersimpan
    (yang hanya disimpan sesudah verifikasi push/resolusi dan
    dikosongkan replace) tetap dipercaya.

    Seluruh resolusi berbatas waktu total budget_s: tiap permintaan
    NBI sendiri berbatas 10 detik, tetapi rangkaiannya (get_device,
    pencarian, get_device lagi) tanpa batas total menahan jalur
    request puluhan detik saat NBI lambat. Kehabisan anggaran
    menjawab AcsError sesaat, bukan None "belum terdaftar".
    """
    deadline = time.monotonic() + budget_s

    def _remaining() -> float:
        left = deadline - time.monotonic()
        if left <= 0:
            raise acs.AcsError(
                "GenieACS device resolution timed out; "
                "try again in a moment", transient=True)
        return left

    async def _fetch(target_id: str):
        # Proyeksi hanya diteruskan bila diminta pemanggil (derive):
        # klien palsu tes lama yang tidak mengenal kwarg projection
        # tetap bekerja pada jalur pohon penuh.
        kw: dict = {"timeout": min(10.0, _remaining())}
        if projection:
            kw["projection"] = projection
        return await client.get_device(target_id, **kw)

    device_id = onu.genieacs_device_id
    if device_id:
        raw = await _fetch(device_id)
        if raw is not None:
            if client.serial_matches(onu.serial_number, raw):
                # Kecocokan serial id tersimpan tidak cukup bila
                # CPE terdaftar ulang (product class berubah
                # sesudah firmware): record lama berhenti inform
                # dan pencarian serial memilih _lastInform
                # terbaru di antara record berserial sama
                # (_pick_verified_device), tetapi cabang ini
                # sebelumnya mengembalikan record lama langsung
                # sehingga panel menampilkan pohon basi dan
                # reboot/set-params terantre ke device mati
                # (putaran 291 D3). Bandingkan dengan pencarian;
                # kegagalan pencarian tidak membantah bukti
                # serial positif pohon tersimpan, jadi galatnya
                # menahan id tersimpan, bukan menggagalkannya.
                finder = getattr(client, "find_device_id", None)
                if finder is None:
                    # Klien palsu tes lama tanpa pencarian
                    # (pola toleransi _memoized_raw): bukti
                    # serial pohon tersimpan berdiri sendiri.
                    return device_id, raw
                try:
                    found = await finder(
                        onu.serial_number, mgmt_ip,
                        pppoe_username=getattr(
                            onu, "pppoe_username", None),
                        budget_s=_remaining(),
                        allow_stale_refresh=allow_stale_refresh)
                except acs.AcsError:
                    return device_id, raw
                if found and found != device_id:
                    fresh = _memoized_raw(client, found)
                    if fresh is None:
                        fresh = await _fetch(found)
                    if fresh is not None and client.serial_matches(
                            onu.serial_number, fresh):
                        return found, fresh
                if found == device_id:
                    # Pencarian memverifikasi device yang sama dan
                    # fase IP/PPPoE-nya me-refresh subtree WAN:
                    # pohon segar memo menang atas pohon pra-
                    # refresh dari _fetch awal (putaran 293),
                    # kalau tidak derive satu siklus menulis
                    # mode/IP/kredensial basi.
                    fresh = _memoized_raw(client, device_id)
                    if fresh is not None:
                        return device_id, fresh
                return device_id, raw
            if client.ip_matches(mgmt_ip, raw):
                # Kecocokan IP saja (serial pabrik tak berhubungan,
                # kelas F660) tidak cukup membuktikan device ini
                # milik ONU ini bila device lain berbagi host yang
                # sama: device basi pelanggan lama yang IP
                # manajemennya dipakai ulang akan lolos ip_matches
                # selamanya. Pencarian penuh menolak ambiguitas IP
                # itu; id tersimpan hanya dipercaya bila pencarian
                # menunjuk device yang sama (putaran 214).
                found = await client.find_device_id(
                    onu.serial_number, mgmt_ip,
                    pppoe_username=getattr(onu, "pppoe_username", None),
                    budget_s=_remaining(),
                    allow_stale_refresh=allow_stale_refresh)
                if found == device_id:
                    # Pohon segar memo sesudah refresh pencarian
                    # menang atas pohon pra-refresh (putaran 293).
                    fresh = _memoized_raw(client, device_id)
                    return device_id, fresh if fresh is not None else raw
                if not found:
                    return None, None
                device_id = found
                raw = _memoized_raw(client, device_id)
                if raw is None:
                    raw = await _fetch(device_id)
                if raw is None:
                    # Pohon tidak terbaca sesudah temuan pencarian:
                    # identitas kandidat tidak terbukti pada bacaan
                    # ini, dan jalur tulis tidak boleh berjalan di
                    # atas id yang belum terbukti (putaran 266 D6).
                    return None, None
                if not client.serial_matches(
                        onu.serial_number, raw)\
                        and not client.ip_matches(mgmt_ip, raw)\
                        and not client.pppoe_matches(
                            getattr(onu, "pppoe_username", None), raw):
                    return None, None
                return device_id, raw
            found = await client.find_device_id(
                onu.serial_number, mgmt_ip,
                pppoe_username=getattr(onu, "pppoe_username", None),
                budget_s=_remaining(),
                allow_stale_refresh=allow_stale_refresh)
            if found == device_id:
                # Pohon segar memo sesudah refresh pencarian
                # menang atas pohon pra-refresh (putaran 293).
                fresh = _memoized_raw(client, device_id)
                return device_id, fresh if fresh is not None else raw
            if not found:
                # Pencarian tidak menemukan apa-apa bukan bukti
                # id tersimpan masih milik ONU ini bila pohon
                # segar sesudah pencarian membuktikan username
                # PPPoE pelanggan lain: fase PPPoE pencarian
                # me-refresh kandidat dan menolaknya sebagai konflik
                # bersih (found None), dan bentuk lama
                # mengembalikan device itu juga dari cabang
                # percaya ini sehingga reboot/set-params
                # mengenai CPE pelanggan lain (putaran 291 D2).
                # Nilai ulang pohon sesudah pencarian: konflik
                # terbukti atau device hilang menolak id
                # tersimpan; tanpa konflik (mis. CPE F660
                # offline, refresh terantre) id tersimpan tetap
                # dipercaya seperti sebelumnya.
                fresh = await _fetch(device_id)
                if fresh is None or client.pppoe_conflicts(
                        getattr(onu, "pppoe_username", None), fresh):
                    return None, None
                return device_id, fresh
            device_id = found
            # Raw terverifikasi pencarian dipakai ulang lewat memo
            # klien (putaran 72 E): bentuk lama membuangnya lalu
            # membayar get_device kedua untuk pohon yang sama.
            # Jalur temuan tanpa memo (cadangan PPPoE, klien palsu
            # tes) tetap mengambil pohonnya.
            raw = _memoized_raw(client, device_id)
            if raw is None:
                raw = await _fetch(device_id)
            if raw is None:
                return None, None
            if not client.serial_matches(
                    onu.serial_number, raw)\
                    and not client.ip_matches(mgmt_ip, raw)\
                    and not client.pppoe_matches(
                        getattr(onu, "pppoe_username", None), raw):
                return None, None
            return device_id, raw
        device_id = None
    device_id = await client.find_device_id(
        onu.serial_number, mgmt_ip,
        pppoe_username=getattr(onu, "pppoe_username", None),
        budget_s=_remaining(),
        allow_stale_refresh=allow_stale_refresh)
    if not device_id:
        return None, None
    raw = _memoized_raw(client, device_id)
    if raw is None:
        raw = await _fetch(device_id)
    if raw is None:
        # Pohon tidak terbaca sesudah temuan pencarian: identitas
        # kandidat tidak terbukti pada bacaan ini, dan jalur
        # tulis tidak boleh berjalan di atas id yang belum
        # terbukti (putaran 266 D6).
        return None, None
    if not client.serial_matches(onu.serial_number, raw)\
            and not client.ip_matches(mgmt_ip, raw)\
            and not client.pppoe_matches(
                getattr(onu, "pppoe_username", None), raw):
        return None, None
    return device_id, raw


async def _resolve_device_raw(
        db: AsyncSession, onu: Onu, *,
        release_db_before_http: bool = False,
        projection: str | None = None,
        job=None,
        ) -> tuple[acs.GenieAcsClient, str, dict | None]:
    """Seperti _resolve_device, plus pohon device yang sudah diambil
    saat verifikasi serial: pemanggil yang butuh pohonnya (derive)
    tidak membayar get_device kedua untuk data yang sama.

    release_db_before_http (E-02, jalur derive Detail ONU): sesudah
    dua bacaan DB (pengaturan ACS dan IP manajemen) transaksi
    diakhiri sebelum HTTP NBI dimulai, supaya sesi tidak menahan
    koneksi pool selama ACS lambat atau mati. Hanya untuk pemanggil
    yang belum punya tulisan tertunda; jalur job ACS tidak memakainya
    karena commit dini di sana bisa memersist tulisan job sebelum
    aksi ACS terbukti."""
    client = await _client(db)
    mgmt_ip = await _onu_mgmt_ip(db, onu)
    if release_db_before_http:
        await db.commit()
    else:
        # Jalur job: lepaskan transaksi baca sebelum HTTP NBI
        # yang bisa memakan anggaran 30 detik, tetapi hanya
        # bila sesi bersih (putaran 271). Sesi kotor tetap
        # menahan transaksinya: commit di sana akan
        # mempersist tulisan job sebelum aksi ACS terbukti,
        # persis alasan flag ini dulu tidak dipakai jalur job.
        from app.core.db import release_db_if_clean

        await release_db_if_clean(db)
    device_id, raw = await _verified_device(
        client, onu, mgmt_ip, projection=projection)
    if device_id and raw is not None:
        foreign = await _device_foreign(
            db, onu, device_id, raw, client, mgmt_ip)
        if foreign == "holder":
            raise CommandRejectedError(
                "The GenieACS device is already bound to another "
                "active ONU; detach or delete the old ONU first")
        if foreign is not None:
            # Bukti ambigu global (putaran 316): aksi tulis dan
            # derive tidak boleh menyasar CPE tenant lain;
            # jawab belum terdaftar tanpa menyebut pemegangnya.
            device_id, raw = None, None
    if not device_id:
        raise CommandRejectedError(
            f"ONU {onu.serial_number} is not yet registered in GenieACS; "
            "install a TR-069 profile and wait for the first inform")
    # ID ACS melebihi lebar kolom tidak disimpan: menulisnya
    # meledakkan flush dan menggagalkan aksi yang sebenarnya sah;
    # pencarian berikutnya tetap menemukan device lewat serial.
    # ID terverifikasi yang berubah di-commit deterministik di sini:
    # jalur derive Detail ONU hanya commit bila field WAN turunan
    # berubah, jadi tanpa commit ini id baru hilang saat sesi baca
    # ditutup dan pencarian serial mahal berulang pada buka berikut.
    # Pada titik resolusi belum ada tulisan job lain yang tertunda,
    # dan menyimpan identitas terverifikasi tidak mengklaim aksi ACS
    # berikutnya berhasil.
    if len(device_id) <= GENIEACS_DEVICE_ID_MAX_LEN and onu.genieacs_device_id != device_id:
        # Simpan binding di bawah kunci device (269 C6) dan
        # verifikasi ulang keberadaannya: cleanup yang memegang
        # kunci bisa menghapus device ini sesudah verifikasi di
        # atas. Kunci tidak didapat = galat sesaat untuk retry
        # (putaran 316, kontrak lock_acs_device): bentuk lama
        # melewati penyimpanan tetapi tetap mengembalikan
        # device untuk dieksekusi aksi, sehingga cek pemegang
        # binding tidak pernah berjalan pada jalur itu.
        # Device hilang = belum terdaftar, sama seperti
        # pencarian tidak menemukan.
        if not await lock_acs_device(db, device_id):
            raise DriverError(
                "The GenieACS device is busy with another "
                "operation; try again in a moment")
        if await client.get_device(device_id) is None:
            raise CommandRejectedError(
                f"ONU {onu.serial_number} is not yet registered in GenieACS; "
                "install a TR-069 profile and wait for the first inform")
        if await _active_genieacs_holder(
                db, device_id, onu.id) is not None:
            raise CommandRejectedError(
                "The GenieACS device is already bound to another "
                "active ONU; detach or delete the old ONU first")
        # Fencing klaim jalur job (putaran 295): zombie yang
        # klaimnya berpindah tidak boleh mempersist ulang
        # record lama sesudah klaim pengganti/panel commit
        # record baru. Pola _fenced_wan_commit.
        if job is not None and not await job_repo.claim_owned(
                db, job.id, getattr(job, "started_at", None)):
            await db.rollback()
            raise DriverError(
                "The job was superseded by a newer claim; the "
                "device binding was discarded")
        displaced = onu.genieacs_device_id
        onu.genieacs_device_id = device_id
        await _enqueue_displaced_cleanup(
            db, onu, displaced, device_id,
            created_by=getattr(job, "created_by", None))
        await db.commit()
    return client, device_id, raw


async def _enqueue_displaced_cleanup(db: AsyncSession, onu: Onu,
                                     old_id: str | None, new_id: str,
                                     created_by: int | None) -> None:
    """Antrekan cleanup record ACS yang terdisplace binding baru.

    CPE yang terdaftar ulang (product class berubah, factory
    reset) membuat record GenieACS baru; binding berpindah ke
    record baru dan record lama yatim tanpa batas, membesarkan
    permukaan ambiguitas fallback IP/PPPoE dan membuat binding
    berflip-flop bila record lama inform lagi (putaran 295).
    Cleanup handler menjaga adopsi ulang: bila binding kembali
    ke record lama sebelum cleanup berjalan, penghapusan
    dilewati; record yang terhapus selagi CPE hidup dibuat
    ulang GenieACS pada inform berikutnya. Caller yang commit
    (enqueue tidak commit), jadi binding dan cleanup-nya
    atomik dalam satu transaksi.
    """
    if old_id and old_id != new_id:
        await enqueue_device_cleanup(
            db, olt_id=onu.olt_id, onu_id=onu.id, device_id=old_id,
            created_by=created_by)


async def _resolve_device(db: AsyncSession, onu: Onu,
                          job=None) -> tuple[acs.GenieAcsClient, str]:
    client, device_id, _raw = await _resolve_device_raw(db, onu, job=job)
    return client, device_id


async def _record_acs(db: AsyncSession, job: Job, onu: Onu, action: str,
                      success: bool, message: str) -> None:
    await log_activity(
        db, action=action, entity_type="onu", entity_id=str(onu.id),
        success=success, user_id=job.created_by, job_id=job.id,
        olt_id=onu.olt_id, onu_id=onu.id, raw_output=message[:2000])


def _section_refresh_path(section: str, payload: dict) -> str | None:
    """Subtree yang di-refresh sesudah set-params satu kartu.

    Refresh sesudah set-params bersifat best-effort: payload lama
    dengan wlan_index/base_path bertipe salah tidak boleh menggagalkan
    job sesudah field benar-benar terkirim, jadi path tidak sah
    menjawab None (tanpa refresh) alih-alih meledak int()/refresh
    dengan path bukan teks."""
    if section == "wlan":
        wlan_index = _strict_int(payload.get("wlan_index"))
        if wlan_index is None or not 1 <= wlan_index <= 32:
            return None
        return ("InternetGatewayDevice.LANDevice.1.WLANConfiguration."
                f"{wlan_index}")
    if section in ("ppp", "ip"):
        base_path = payload.get("base_path")
        return base_path if isinstance(base_path, str) and base_path else None
    if section == "port_forward":
        base_path = payload.get("base_path")
        if isinstance(base_path, str) and base_path:
            return base_path
        # Update/delete tidak membawa base_path (validator
        # menolaknya): turunkan subtree WAN dari path instance
        # supaya panel menampilkan keadaan aturan terbaru
        # sesudah toggle/hapus, bukan nilai lama.
        fields = payload.get("fields")
        path = fields.get("path") if isinstance(fields, dict) else None
        if isinstance(path, str) and _PORT_MAPPING_PATH_RE.fullmatch(path):
            return path.rsplit(".PortMapping.", 1)[0]
        return None
    paths = {
        "security": "InternetGatewayDevice.UserInterface",
        "security_fh": "InternetGatewayDevice.X_FH_ACL",
        "lan_dhcp": "InternetGatewayDevice.LANDevice.1.LANHostConfigManagement",
        "lan_port": "InternetGatewayDevice.LANDevice.1.LANEthernetInterfaceConfig",
        "voice": "InternetGatewayDevice.Services.VoiceService.1",
        "general": "InternetGatewayDevice.DeviceInfo",
        "wan_mode": "InternetGatewayDevice.WANDevice.1",
    }
    return paths.get(section)


# Field WLAN yang nilai terbaca-baliknya sebanding langsung
# dengan kiriman (kunci ringkasan device_summary sama dengan
# kunci field): field lain (password, security, bandwidth,
# wireless_mode, vlan, beacon_type, standard, wmm) tidak punya
# bacaan sebanding yang jujur, jadi tidak dinilai di sini.
_WLAN_READBACK_KINDS = {
    "ssid": "string", "enable": "bool", "auto_channel": "bool",
    "channel": "int", "tx_power": "int",
    "ssid_broadcast": "bool", "regulatory_domain": "string",
    "radio_enabled": "bool", "mac_filter": "bool",
    "max_devices": "int",
}


async def _verify_wlan_readback(
        client, device_id: str, payload: dict, fields: dict,
        sent: list[str]) -> tuple[list[str], list[str]]:
    """(field terbaca-balik berbeda, field belum terverifikasi).

    Item 18 antrean test ONU: FiberHome HG6045F3 menerima
    setParameterValues AutoChannelEnable false dan
    TransmitPower 60 tanpa fault (fault per parameter memang
    tidak ditelan _send_per_field), tetapi tidak menerapkannya
    pada WLAN 2; channel dalam kiriman yang sama terpasang.
    Job yang hanya menilai penerimaan ACS berakhir success
    diam. Sesudah kiriman diterima, subtree WLAN di-refresh
    dan field sebanding dibandingkan dengan bacaan perangkat:
    berbeda (termasuk tidak terbaca) adalah kegagalan per
    field yang jujur. Refresh yang hanya terantre/gagal atau
    entri WLAN absen berarti belum terverifikasi, dicatat apa
    adanya, bukan diklaim terpasang (pola refresh_pending
    putaran 291). Channel tidak dinilai bila auto_channel
    aktif atau channel 0 terkirim: perangkat memilih channel
    sendiri pada keadaan itu.
    """
    comparable = []
    for key in sent:
        if key not in _WLAN_READBACK_KINDS:
            continue
        if key == "channel" and (
                _strict_bool(fields.get("auto_channel")) is True
                or _strict_int(fields.get("channel")) == 0):
            continue
        comparable.append(key)
    if not comparable:
        return [], []
    index = _payload_int_or_default(
        payload.get("wlan_index"), "wlan_index", 1, 32)
    refresh = getattr(client, "refresh", None)
    get_device = getattr(client, "get_device", None)
    if refresh is None or get_device is None:
        return [], comparable
    try:
        queued = await refresh(
            device_id,
            "InternetGatewayDevice.LANDevice.1.WLANConfiguration."
            f"{index}")
        if queued:
            return [], comparable
        raw = await get_device(device_id)
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 - belum terverifikasi
        return [], comparable
    entry = next(
        (w for w in (acs.device_summary(raw).get("wlan") or [])
         if w.get("index") == index), None) \
        if isinstance(raw, dict) else None
    if entry is None:
        return [], comparable
    mismatch = []
    for key in comparable:
        kind = _WLAN_READBACK_KINDS[key]
        want = fields.get(key)
        got = entry.get(key)
        if kind == "bool":
            want, got = _strict_bool(want), _strict_bool(got)
        elif kind == "int":
            want, got = _strict_int(want), _strict_int(got)
        if want is None or got is None or want != got:
            mismatch.append(key)
    return mismatch, []


async def derive_wan_modes(db: AsyncSession, onu: Onu) -> dict | None:
    """Mode ONU + Setup WAN dari pohon ACS untuk ONU TR-069 aplikasi.

    Sumber kebenaran device: koneksi PPP berarti PPPoE routing
    (kecuali tipe bridged), koneksi IP berarti DHCP/statis mengikuti
    AddressingType, IP_Bridged berarti bridging. Mengembalikan None
    bila device tidak terbaca, pemanggil jatuh ke default jujur.
    """
    # Cap awal fetch: persist hasil derive wajib tahu apakah job
    # tulis perangkat selesai selama pohon dibaca (putaran 214).
    fetched_at = datetime.now(UTC)
    try:
        # Proyeksi WAN (putaran 141 E): derive hanya membaca
        # subtree WAN + identitas serial/IP manajemen, jadi pohon
        # penuh 400 KB tidak perlu diunduh per buka Detail ONU
        # TR-069. Raw memo pencarian (pohon penuh yang sudah
        # terlanjur diambil find_device_id) tetap dipakai apa
        # adanya sebagai superset yang sah.
        client, device_id, device = await _resolve_device_raw(
            db, onu, release_db_before_http=True,
            projection=acs.WAN_PROJECTION)
        if device is None:
            # Bacaan susulan ikut anggaran resolusi 30 detik yang
            # sama (putaran 265): tanpa timeout eksplisit ia
            # menambah 10 detik bawaan klien sesudah anggaran
            # _verified_device habis, sehingga derive latar
            # belakang bisa berjalan 40 detik. Anggaran habis =
            # tidak terbaca siklus ini, bukan bacaan baru.
            remaining = 30.0 - (datetime.now(UTC) - fetched_at).total_seconds()
            if remaining <= 0:
                return None
            device = await client.get_device(
                device_id,
                timeout=min(10.0, remaining),
                projection=acs.WAN_PROJECTION)
    except asyncio.CancelledError:
        raise
    except Exception:
        return None
    derived = _derive_from_device(
        device, internet_vlan=getattr(onu, "wan_vlan", None))
    if derived:
        derived["_fetched_at"] = fetched_at
    return derived


# Status koneksi TR-098 yang membuktikan koneksi tidak memegang
# IP saat ini (putaran 215 D2): Disconnected/Unconfigured adalah
# keadaan akhir, bukan transisi. Status transisi
# (Connecting/Authenticating/PendingDisconnect/Disconnecting)
# dan status absen/tak dikenal adalah tidak diketahui: IP lama
# bertahan sampai derive berikutnya membuktikan keadaan akhir.
_WAN_IP_ABSENT_STATUSES = frozenset({"disconnected", "unconfigured"})


def _wan_ip_proven_absent(entry) -> bool:
    """Koneksi terpilih membuktikan IP-nya tidak terpasang lagi.

    IP WAN/manajemen lama yang tidak pernah dikosongkan tampil
    sebagai tautan http://<ip> ke alamat yang bisa sudah milik
    pelanggan lain sesudah DHCP memindahkannya (putaran 215 D2):
    apply_derived_wan hanya menulis nilai terbaca, jadi
    ExternalIPAddress 0.0.0.0/absen pada koneksi yang terbukti
    terputus harus mengosongkan kolom, bukan membiarkannya basi.
    Hanya status akhir terputus yang membuktikannya; pohon
    sebagian (status absen) bukan bukti penghapusan."""
    status = str(entry.get("connection_status") or "").strip().lower()
    return status in _WAN_IP_ABSENT_STATUSES


def _wan_vlan_proven_absent(entry) -> bool:
    """Koneksi terpilih membuktikan WAN-nya tanpa tag VLAN.

    X_HW_VLAN/VLANID 0 yang dilaporkan device adalah laporan
    sah "tanpa tag" (genieacs_service menandainya vlan_untagged,
    putaran 216 D), berbeda dari parameter absen pada pohon
    sebagian yang sama-sama terbaca vlan None sesudah
    _vlan_or_none/_as_vlan. Tanpa pembeda ini wan_vlan lama
    bertahan selamanya sesudah operator melepas tag di
    device: Detail ONU menampilkan VLAN WAN yang sudah
    tidak ada, dan jalur tulis WAN berikutnya memakai VLAN
    basi itu sebagai nilai efektif. Hanya laporan 0 eksplisit
    yang membuktikannya; nilai rusak/di luar rentang adalah
    tidak diketahui, bukan bukti penghapusan."""
    return entry.get("vlan_untagged") is True


def _static_trio_state(ip, entry) -> tuple[str | None, str | None, bool]:
    """Keadaan trio statis ACS: (mask, gateway, terbukti).

    Mask/gateway entri wan_entries sudah tervalidasi per-field
    (mask kontigu, gateway IPv4 host), tetapi kesatuan trio
    (gateway di subnet, IP bukan jaringan/broadcast/gateway)
    belum: trio mustahil dari pohon sebagian tidak boleh
    disimpan sebagai trio perangkat (putaran 282).

    Gateway/mask yang dilaporkan kosong eksplisit (penanda
    gateway_absent/mask_absent dari wan_entries, putaran 285)
    adalah bukti perangkat tidak memasangnya: mask sah
    ber-gateway terbukti absen disimpan dengan gateway kosong,
    dan mask terbukti absen mengosongkan keduanya. Bentuk lama
    menjawab tidak terbukti untuk kedua keadaan itu sehingga
    mask/gateway simpanan lama bertahan menempel pada IP baru
    dan modal Mode ONU/Mgmt IP mem-prefill trio yang tidak ada
    di perangkat (paritas perbaikan CLI putaran 284).
    Parameter absen atau token rusak tetap tidak terbukti:
    simpanan lama bertahan.
    """
    if not ip:
        return None, None, False
    if entry.get("mask_absent") is True:
        return None, None, True
    subnet_mask = entry.get("subnet_mask")
    if not subnet_mask:
        return None, None, False
    if entry.get("gateway_absent") is True:
        try:
            _ip, mask, _gw = normalize_static_ipv4(
                ip, subnet_mask, None, ip_label="IP Address",
                gateway_required=False)
        except StaticIpv4Error:
            return None, None, False
        return mask, None, True
    gateway = entry.get("gateway")
    if not gateway:
        return None, None, False
    try:
        _ip, mask, gw = normalize_static_ipv4(
            ip, subnet_mask, gateway, ip_label="IP Address")
    except StaticIpv4Error:
        return None, None, False
    return mask, gw, True


def _connection_request_ip(device) -> str | None:
    """Host ConnectionRequestURL sebagai IP, None bila tidak terbaca."""
    for root in ("InternetGatewayDevice", "Device"):
        url = acs.tree_get(
            device, f"{root}.ManagementServer.ConnectionRequestURL")
        if url:
            host = str(url).split("://", 1)[-1].split("/")[0].split(":")[0]
            ip = _as_wan_ip(host)
            if ip:
                return ip
    return None


def _derive_mgmt_ip(device, summary) -> dict:
    """IP manajemen dari pohon ACS: koneksi manajemen (TR069/MGMT)
    lebih dulu, host ConnectionRequestURL sebagai cadangan.

    Kolom ip_address ONU TR-069 tidak diisi sinkron CLI (IP host
    manajemen dibaca OLT hanya sebagai mode/VLAN), jadi tanpa
    derive ini baris Mgmt IP Detail ONU tidak pernah menampilkan
    IP padahal device melaporkannya (keluhan pemilik
    2026-12-05, ONU 823).
    """
    cands = []
    for e in summary.get("ip") or []:
        text = f"{e.get('name') or ''} {e.get('service_list') or ''}".upper()
        if any(m in text for m in ("TR069", "TR-069", "MGMT", "MANAGEMENT")):
            cands.append(e)
    # Kandidat layak: Enable eksplisit false mengeluarkan
    # koneksi seperti pick() WAN (putaran 293) — koneksi
    # manajemen nonaktif berstatus Connected basi di pohon
    # tidak memegang IP, dan IP-nya tidak boleh menyumbang
    # ip_address. IP pada koneksi berstatus akhir terputus
    # juga sisa basi pohon sebagian (289 D1).
    eligible = [e for e in cands
                if not _wan_enable_is_false(e.get("enable"))
                and not _wan_ip_proven_absent(e)]
    with_ip = [(e, _as_wan_ip(e.get("external_ip"))) for e in eligible]
    with_ip = [(e, ip) for e, ip in with_ip if ip]
    connected = [(e, ip) for e, ip in with_ip
                 if _wan_status_is_connected(e.get("connection_status"))]
    chosen = connected or with_ip
    # Nama koneksi bukan bukti layanan manajemen (item 23
    # antrean test ONU): koneksi WAN internet statis bisa
    # bernama 1_TR069_R_VID_<vlan internet> sesudah VLAN-nya
    # diganti, dan IP statisnya lalu disajikan sebagai
    # ip_address manajemen padahal ACS menjangkau perangkat
    # lewat host ConnectionRequestURL yang berbeda. Host
    # privat ConnectionRequestURL adalah alamat manajemen
    # yang benar-benar dipakai ACS: kandidat ber-IP lain
    # bukan koneksi manajemen, mode/trio-nya tidak ikut
    # diambil. Host publik bisa hasil NAT, jadi tidak dipakai
    # menolak kandidat.
    conn_req_ip = _connection_request_ip(device)
    if conn_req_ip and ipaddress.ip_address(conn_req_ip).is_private:
        matching = [(e, ip) for e, ip in chosen if ip == conn_req_ip]
        if chosen and not matching:
            return {"ip_address": conn_req_ip}
        chosen = matching or chosen
    if len({ip for _e, ip in chosen}) > 1:
        # Dua kandidat ber-IP berbeda: yang pertama menang
        # tanpa penanda ambiguitas menulis IP yang mungkin
        # milik koneksi lain (putaran 293). Tidak terbaca:
        # DB dipertahankan, ConnectionRequestURL yang sama
        # basinya tidak dipakai menebak.
        return {}
    for e, ip in chosen:
        addressing = str(e.get("addressing_type") or "").strip().lower()
        out = {"ip_address": ip}
        if addressing in ("dhcp", "static"):
            out["mgmt_ip_mode"] = addressing
        if addressing == "static":
            # Trio manajemen terbaca perangkat (putaran 282):
            # hanya keadaan trio terbukti yang disimpan,
            # termasuk mask/gateway terbukti absen (285);
            # trio mustahil dari pohon sebagian bukan bukti
            # trio perangkat.
            mask, gw, proven = _static_trio_state(ip, e)
            if proven:
                out["mgmt_subnet_mask"] = mask
                out["mgmt_gateway"] = gw
                out["_mgmt_trio_proven"] = True
        return out
    if cands and all(
            _wan_enable_is_false(e.get("enable"))
            or _wan_ip_proven_absent(e) for e in cands):
        # WAN manajemen nonaktif/terputus tetapi ACS masih tahu
        # IP terakhirnya: IP itu tetap tampil sebagai last
        # known berpenanda basi, bukan dikosongkan (perintah
        # pemilik 2026-12-14, ONU 7266: ACS tahu IP manajemen
        # tetapi chip Mgmt IP kosong karena Enable=False).
        # Ketiadaan di satu sumber tidak menghapus IP yang
        # diketahui sumber lain (CLI ip-host atau ACS).
        stale = [(e, _as_wan_ip(e.get("external_ip"))) for e in cands]
        stale = [(e, ip) for e, ip in stale if ip]
        if len({ip for _e, ip in stale}) == 1:
            e, ip = stale[0]
            out = {"ip_address": ip, "_mgmt_ip_stale": True,
                   "_mgmt_ip_proven_absent": True}
            addressing = str(
                e.get("addressing_type") or "").strip().lower()
            if addressing in ("dhcp", "static"):
                out["mgmt_ip_mode"] = addressing
            return out
        return {"_mgmt_ip_proven_absent": True}
    conn_req_ip = _connection_request_ip(device)
    if conn_req_ip:
        return {"ip_address": conn_req_ip}
    return {}


def _derive_from_device(device, mgmt_vlan=None,
                        internet_vlan=None) -> dict | None:
    if not device:
        return None
    # Derive hanya membaca entri PPP/IP: ringkasan penuh ikut
    # membangun kartu WLAN/hosts/voice per buka Detail ONU TR-069
    # (putaran 102 E). Entri wan_entries identik dengan kunci
    # ppp/ip ringkasan, jadi hasil derive tidak berubah.
    summary = acs.wan_entries(device)
    mgmt = _derive_mgmt_ip(device, summary)
    # Koneksi bukan-internet (manajemen, VOIP, IPTV) tidak pernah
    # sumber mode WAN internet: memilihnya menulis IP/VLAN layanan
    # itu ke kolom WAN (melanggar aturan wt7). Koneksi nonaktif juga
    # bukan mode aktif: utamakan enabled+Connected, lalu enabled;
    # hanya bukan-internet atau hanya nonaktif berarti mode tidak
    # terbaca (None jujur).
    # VLAN manajemen bisa dibuktikan pohon itu sendiri:
    # koneksi manajemen terbukti (nama/service) membawa
    # VLAN-nya, koneksi unknown ber-VLAN sama ikut manajemen.
    if mgmt_vlan is None:
        proven_mgmt_vlans = {
            _as_vlan(e.get("vlan"))
            for e in (summary.get("ppp") or []) + (summary.get("ip") or [])
            if _is_non_internet_wan(e.get("name"), e.get("service_list"))
            and _as_vlan(e.get("vlan")) is not None}
        if len(proven_mgmt_vlans) == 1:
            mgmt_vlan = proven_mgmt_vlans.pop()

    def classify(entry, kind=None):
        return acs.wan_classification(
            entry.get("name"), entry.get("service_list"),
            entry.get("vlan"), mgmt_vlan, internet_vlan,
            username=entry.get("username"), kind=kind)

    def pick(entries, kind=None):
        # Hanya internet terbukti yang jadi sumber mode/IP/
        # VLAN WAN. Unknown bisa WAN manajemen yang nama dan
        # service list-nya belum terbaca; mengadopsinya
        # menulis IP/VLAN manajemen ke kolom WAN (ONU 7266).
        cands = [e for e in entries if classify(e, kind) == "internet"]
        # Enable belum terbaca (None) bukan nonaktif: pohon ACS yang
        # belum di-refresh tidak memuat nilainya. Hanya nilai False
        # eksplisit yang mengeluarkan koneksi dari pilihan.
        enabled = [e for e in cands
                   if not _wan_enable_is_false(e.get("enable"))]
        if not enabled:
            return None
        return next((e for e in enabled
                     if _wan_status_is_connected(e.get("connection_status"))), enabled[0])

    def onu_mode_of(entry) -> str | None:
        # Mode ONU hanya terbaca dari ConnectionType yang dikenal
        # (IP_Routed/IP_Bridged/PPPoE_Bridged): tipe absen atau tak
        # dikenal berarti mode tidak terbaca (None), bukan routing
        # karangan — pohon ACS yang belum di-refresh tidak memuat
        # parameternya, dan menulis routing dari ketiadaan itu
        # menimpa mode bridging sah di DB.
        ctype = str(entry.get("connection_type") or "").strip().lower()
        if "bridg" in ctype:
            return "bridging"
        if "rout" in ctype:
            return "routing"
        return None

    ppp = pick(summary.get("ppp") or [], "ppp")
    if ppp:
        # Koneksi PPP sendiri membuktikan mode PPPoE; routing vs
        # bridging tetap butuh ConnectionType terbaca. PPP bridged
        # (PPPoE_Bridged) bukan WAN PPPoE aktif: username/password
        # lama yang masih tersimpan di entry-nya tidak boleh hidup
        # lagi sebagai kredensial WAN sesudah operator mengubah ONU
        # ke bridging (putaran 107 D5, semantik cabang IP).
        onu_mode = onu_mode_of(ppp)
        if onu_mode == "bridging":
            # Bridging terbukti: koneksi bridged tidak memegang IP
            # WAN ONU ini, jadi IP WAN lama dari mode routing
            # sebelumnya terbukti basi (215 D2).
            out = {
                "onu_mode": "bridging",
                "wan_mode": "bridging",
                "pppoe_username": None,
                # IP terakhir diketahui tetap tampil berpenanda
                # basi, tidak dikosongkan (perintah pemilik
                # 2026-12-14: IP dari CLI/ACS harus tampil).
                "wan_ip_address": _as_wan_ip(ppp.get("external_ip")),
                "_wan_ip_stale": True,
                "wan_vlan": _as_vlan(ppp.get("vlan")),
                **mgmt,
            }
            if _wan_vlan_proven_absent(ppp):
                out["_wan_vlan_proven_absent"] = True
            return out
        # IP pada koneksi berstatus akhir terputus adalah sisa
        # basi (289 D1): status membuktikan IP tidak terpasang,
        # jadi IP-nya tidak dipercaya dan kolom lama dikosongkan
        # lewat penanda proven-absent, bukan hanya bila IP absen.
        wan_ip = _as_wan_ip(ppp.get("external_ip"))
        wan_ip_stale = _wan_ip_proven_absent(ppp) and bool(wan_ip)
        out = {
            "onu_mode": onu_mode,
            "wan_mode": "pppoe",
            "pppoe_username": _as_pppoe_username(ppp.get("username")),
            "pppoe_password": _as_pppoe_password(ppp.get("password")),
            "wan_ip_address": wan_ip,
            "wan_vlan": _as_vlan(ppp.get("vlan")),
            **mgmt,
        }
        if wan_ip_stale:
            out["_wan_ip_stale"] = True
        if _wan_vlan_proven_absent(ppp):
            out["_wan_vlan_proven_absent"] = True
        return out
    ip = pick(summary.get("ip") or [], "ip")
    if ip:
        onu_mode = onu_mode_of(ip)
        addressing = str(ip.get("addressing_type") or "").strip().lower()
        # AddressingType adalah satu-satunya bukti dhcp vs static:
        # nilai absen/tak dikenal (pohon belum di-refresh) berarti
        # mode WAN tidak terbaca, bukan dhcp karangan. Bentuk lama
        # mengarang dhcp, dan apply_derived_wan lalu membersihkan
        # kredensial PPPoE tersimpan karena mode terbaca bukan
        # pppoe — pohon ACS sebagian menghapus kredensial sah.
        if onu_mode == "bridging":
            wan_mode = "bridging"
        elif addressing in ("dhcp", "static"):
            wan_mode = addressing
        else:
            wan_mode = None
        # IP basi pada status akhir terputus tidak dipercaya
        # (289 D1, cermin cabang PPP).
        wan_ip = _as_wan_ip(ip.get("external_ip"))
        wan_ip_stale = _wan_ip_proven_absent(ip) and bool(wan_ip)
        # Lease DHCP terbukti dari mask/gateway/DNS yang ikut
        # dilaporkan koneksi (item 13 antrean test ONU): sesudah
        # authorize Routing DHCP, satu-satunya WANIPConnection
        # VLAN internet membawa ExternalIPAddress persis IP
        # management tanpa mask/gateway/DNS, yaitu sisa alamat
        # manajemen lama di pohon ACS, bukan lease VLAN WAN.
        # Penjaga sempit: hanya DHCP yang IP-nya sama dengan IP
        # management terbaca dan tanpa bukti lease yang ditolak
        # (wan_ip kosong jujur + proven-absent membersihkan
        # simpanan basi). IP berbeda tanpa mask/gateway adalah
        # pohon sebagian dan tetap dipercaya; statis/PPPoE yang
        # IP-nya memang sama tidak disentuh. Penanda lease
        # terbukti ikut derived supaya titik simpan
        # apply_derived_wan bisa membedakan lease sah yang
        # kebetulan sama dari sisa basi cache lama.
        lease_proven = bool(ip.get("subnet_mask")
                            or ip.get("gateway") or ip.get("dns"))
        # Penjaga yang sama berlaku saat AddressingType tidak
        # terbaca (item 15): authorize Bridging management
        # static menyisakan satu WANIPConnection ber-external_ip
        # IP management dengan addressing/mask/gateway/DNS/VLAN
        # kosong, dan syarat wan_mode dhcp item 13 tidak pernah
        # terpenuhi sehingga IP management disajikan sebagai
        # WAN. Tabrakan dinilai dari buktinya, bukan label
        # modenya: IP sama dengan management tanpa bukti
        # lease/trio bukan WAN terbukti pada mode apa pun di
        # cabang IP ini (statis bertrio terbukti lolos lewat
        # lease_proven, PPPoE cabang terpisah tidak disentuh).
        mgmt_collision = (
            wan_ip is not None
            and wan_ip == mgmt.get("ip_address")
            and not lease_proven)
        if mgmt_collision:
            wan_ip = None
        out = {
            "onu_mode": onu_mode,
            "wan_mode": wan_mode,
            "pppoe_username": None,
            # Bridging terbukti mengosongkan IP WAN lama seperti
            # cabang PPP (koneksi bridged tidak memegang IP WAN
            # ONU ini); mode lain pada status akhir terputus,
            # IP basi di pohon pun tidak menahannya (289 D1).
            "wan_ip_address": wan_ip,
            "wan_vlan": _as_vlan(ip.get("vlan")),
            **mgmt,
        }
        if wan_mode == "static":
            # Trio WAN terbaca perangkat (putaran 282): hanya
            # keadaan trio terbukti yang disimpan, termasuk
            # mask/gateway terbukti absen (285); DNS primer
            # adalah token pertama daftar DNSServers
            # tervalidasi (kolom wan_dns satu DNS, cermin
            # primary-dns OMCI).
            mask, gw, proven = _static_trio_state(wan_ip, ip)
            if proven:
                out["wan_subnet_mask"] = mask
                out["wan_gateway"] = gw
                out["_wan_trio_proven"] = True
                dns = ip.get("dns")
                if isinstance(dns, str) and dns:
                    # DNSServers adalah daftar: primer masuk
                    # wan_dns, sisanya wan_dns_secondary (putaran
                    # 284). Daftar hanya terbukti utuh bila
                    # semua token mentah perangkat sah
                    # (dns_complete, putaran 287 D4): token
                    # rusak/IPv6 yang dibuang saringan
                    # _dns_or_none menggeser posisi sekunder,
                    # jadi daftar tersaring tidak boleh diklaim
                    # terbukti dan mengosongkan simpanan.
                    # Token pertama sah membuktikan primernya
                    # saja; sekunder simpanan bertahan.
                    parts = [p.strip() for p in dns.split(",")
                             if p.strip()]
                    if parts and ip.get("dns_complete") is True:
                        out["wan_dns"] = parts[0]
                        out["wan_dns_secondary"] = (
                            ",".join(parts[1:]) or None)
                        out["_wan_dns_list_proven"] = True
                    elif parts and ip.get("dns_first_valid") is True:
                        out["wan_dns"] = parts[0]
                elif ip.get("dns_absent") is True:
                    # Daftar DNS kosong terbukti (285): primer
                    # dan sekunder simpanan lama sama-sama basi.
                    out["wan_dns"] = None
                    out["wan_dns_secondary"] = None
                    out["_wan_dns_list_proven"] = True
        if wan_mode == "dhcp" and lease_proven:
            out["_wan_lease_proven"] = True
        if wan_mode == "bridging" or wan_ip_stale:
            out["_wan_ip_stale"] = True
        if mgmt_collision:
            out["_wan_ip_proven_absent"] = True
        if _wan_vlan_proven_absent(ip):
            out["_wan_vlan_proven_absent"] = True
        return out
    entries_all = (summary.get("ppp") or []) + (summary.get("ip") or [])
    if entries_all and not any(
            classify(e) == "unknown"
            and not _wan_enable_is_false(e.get("enable"))
            for e in entries_all):
        # Subtree WAN terbaca tetapi tidak ada koneksi internet
        # aktif di dalamnya, hanya koneksi non-internet
        # (management/VOIP/IPTV) atau yang nonaktif: PPP/IP
        # internet terbukti kosong di pohon ini (item 20,
        # sesudah reboot hanya 1_TR069_R_VID_100 yang terbaca).
        # Penanda terpisah dari _wan_ip_proven_absent karena
        # pengosongan wan_ip bergantung mode tersimpan di titik
        # simpan: PPPoE yang PPP-nya hilang IP-nya basi, IP
        # statis adalah niat operator yang tidak boleh dihapus
        # pohon ini. Pohon tanpa entri WAN sama sekali adalah
        # pohon sebagian dan tidak membuktikan apa pun.
        return {**mgmt, "_internet_wan_absent": True}
    return mgmt or None


# Derive WAN untuk Detail ONU tidak boleh menahan respons GET:
# get_device NBI pernah 21,9 detik pada ONU 652 (2026-12-05) dan
# halaman tampil skeleton "Memuat detail ONU..." selama itu.
# Hasil derive di-cache per ONU (TTL 60 detik); fetch yang melewati
# batas tunggu 2 detik diteruskan di latar belakang (cache + tulis
# DB), respons memakai nilai cache basi/DB dan menandai pending
# supaya frontend mengambil ulang.
_DERIVE_CACHE: dict[int, tuple[float, str | None, dict | None]] = {}
_DERIVE_TASKS: dict[int, asyncio.Task] = {}
# Derive yang sedang berjalan dalam jendela tunggu awal, berkunci
# identitas penuh (id, device_id, serial): pendaftaran hanya
# sesudah batas tunggu lewat (bentuk lama) membuat dua buka
# Detail ONU bersamaan sama-sama menembak NBI untuk CPE yang
# sama (putaran 334 E). Kunci identitas mencegah pemanggil
# sesudah replace ikut memakai derive CPE lama.
_DERIVE_INFLIGHT: dict[tuple, asyncio.Task] = {}
_DERIVE_CACHE_MAX = 256
_DERIVE_TTL_S = 60.0
_DERIVE_WAIT_S = 2.0


def clear_derive_cache() -> None:
    _DERIVE_CACHE.clear()


def _store_derive_cache(onu_id: int, device_id: str | None,
                        derived: dict | None) -> None:
    """Simpan hasil derive ke cache tanpa password PPPoE-nya.

    Salinan tersimpan tidak membawa `pppoe_password`: password
    pelanggan tidak boleh tinggal di memori proses selama cache
    hidup. Pemanggil segera tetap menerima dict aslinya (jalur
    bounded mengembalikan hasil task apa adanya dan jalur latar
    belakang menerapkan dict task sebelum menyimpan), jadi adopsi
    kredensial pertama tidak berubah; pembacaan cache berikutnya
    hanya melewatkan adopsi ulang password yang sudah tersimpan
    terenkripsi di DB oleh derive pertama itu. Kunci per ONU juga
    tidak boleh tumbuh tanpa batas mengikuti ONU yang pernah
    dibuka (termasuk yang sudah terhapus): sapu entri kedaluwarsa
    saat melewati ambang, pola cache armada/stats graph_data.
    Entri basi yang tersapu hanya kehilangan jalan pintas basi
    pada derive lambat; respons jatuh ke nilai DB yang memang
    disinkronkan derive sebelumnya."""
    import time as _time

    stored = derived
    if isinstance(derived, dict) and "pppoe_password" in derived:
        stored = {k: v for k, v in derived.items()
                  if k != "pppoe_password"}
    if len(_DERIVE_CACHE) > _DERIVE_CACHE_MAX:
        now_mono = _time.monotonic()
        expired = [k for k, (ts, _d, _v) in _DERIVE_CACHE.items()
                   if now_mono - ts >= _DERIVE_TTL_S]
        for k in expired:
            del _DERIVE_CACHE[k]
    _DERIVE_CACHE[onu_id] = (_time.monotonic(), device_id, stored)
    # Plafon keras (putaran 334 E): sapuan kedaluwarsa saja
    # tidak membuang apa pun selagi semua entri masih segar,
    # jadi membuka banyak ONU berbeda dalam satu jendela TTL
    # menumbuhkan cache melewati ambang tanpa batas. Entri
    # tertua terbuang pola cache devices/faults GenieACS;
    # yang terbuang hanya kehilangan jalan pintas basi.
    while len(_DERIVE_CACHE) > _DERIVE_CACHE_MAX:
        oldest = min(
            (kv for kv in _DERIVE_CACHE.items() if kv[0] != onu_id),
            key=lambda kv: kv[1][0])[0]
        del _DERIVE_CACHE[oldest]


def _derive_session_factory():
    from app.core.db import SessionLocal
    return SessionLocal


def apply_derived_wan(onu: Onu, derived: dict) -> bool:
    """Tulis hasil derive ke kolom ONU (tanpa commit).

    Device sumber kebenaran: mode bukan PPPoE berarti kredensial
    PPPoE lama tidak berlaku lagi dan dibersihkan. Mengembalikan
    True bila ada kolom berubah.
    """
    changed = False
    # Mode dan trio manajemen milik OMCI ip-host 2 (tulis balik
    # mgmt-ip + sinkron CLI), bukan AddressingType ACS (putaran
    # 391, item 11 test ONU): FiberHome HG6045F3 mengubah
    # AddressingType menjadi Static saat ip-host 2 statis, tetapi
    # kembali ke dhcp-enable tidak mengubahnya kembali, jadi
    # derive menimpa mode dhcp hasil job sukses menjadi static
    # beserta trio lama tiap Detail dibuka. ACS hanya sumber IP
    # lease manajemen; mode/trio derive hanya mengisi baris yang
    # modenya belum dikenal.
    mgmt_mode_known = getattr(onu, "mgmt_ip_mode", None) in (
        "dhcp", "static", "inactive")
    # Penjaga tabrakan IP management di titik simpan (item 13
    # dan 15): derived bisa datang dari cache sebelum penjaga
    # derive ada. WAN tanpa bukti lease/trio yang IP-nya persis
    # IP management (derived maupun simpanan) adalah sisa
    # alamat manajemen, bukan WAN VLAN internet, termasuk saat
    # wan_mode tidak terbaca pada Bridging management static:
    # jangan ditulis, dan simpanan yang sama dibersihkan di
    # bawah. PPPoE tidak disentuh; statis bertrio terbukti
    # lolos lewat penanda trio/mask/gateway/DNS derived.
    _derived_wan_ip = derived.get("wan_ip_address")
    _mgmt_ips = {str(v) for v in (derived.get("ip_address"),
                                  getattr(onu, "ip_address", None)) if v}
    _wan_proven = bool(
        derived.get("_wan_lease_proven")
        or derived.get("_wan_trio_proven")
        or derived.get("wan_subnet_mask")
        or derived.get("wan_gateway")
        or derived.get("wan_dns"))
    mgmt_collision = (
        derived.get("wan_mode") != "pppoe" and bool(_derived_wan_ip)
        and str(_derived_wan_ip) in _mgmt_ips
        and not _wan_proven)
    for field in ("onu_mode", "wan_mode", "pppoe_username",
                  "wan_ip_address", "wan_vlan",
                  "ip_address", "mgmt_ip_mode",
                  "wan_subnet_mask", "wan_gateway", "wan_dns",
                  "mgmt_subnet_mask", "mgmt_gateway"):
        if mgmt_mode_known and field in (
                "mgmt_ip_mode", "mgmt_subnet_mask", "mgmt_gateway"):
            continue
        if mgmt_collision and field == "wan_ip_address":
            continue
        value = derived.get(field)
        if value and getattr(onu, field, None) != value:
            setattr(onu, field, value)
            changed = True
    # Keadaan trio terbukti (putaran 285): mask/gateway mengikuti
    # perangkat persis, termasuk kosong terbukti; tanpa penanda
    # terbukti simpanan lama bertahan (pohon sebagian bukan
    # bukti trio dilepas).
    if derived.get("_wan_trio_proven"):
        for field in ("wan_subnet_mask", "wan_gateway"):
            if getattr(onu, field, None) != derived.get(field):
                setattr(onu, field, derived.get(field))
                changed = True
    if derived.get("_mgmt_trio_proven") and not mgmt_mode_known:
        for field in ("mgmt_subnet_mask", "mgmt_gateway"):
            if getattr(onu, field, None) != derived.get(field):
                setattr(onu, field, derived.get(field))
                changed = True
    # Daftar DNS terbaca utuh (putaran 284): primer dan sekunder
    # mengikuti daftar perangkat persis, termasuk daftar kosong
    # terbukti (285) dan sekunder kosong pada daftar satu
    # token; tanpa penanda terbukti simpanan lama bertahan
    # (pohon sebagian bukan bukti DNS hilang).
    if derived.get("_wan_dns_list_proven"):
        for field in ("wan_dns", "wan_dns_secondary"):
            if getattr(onu, field, None) != derived.get(field):
                setattr(onu, field, derived.get(field))
                changed = True
    # Trio statis hanya hidup pada mode static terbukti
    # (putaran 282): mode WAN terbaca bukan static membuktikan
    # trio lama bukan lagi konfigurasi perangkat; mode tidak
    # terbaca (None) bukan bukti penghapusan.
    if derived.get("wan_mode") and derived.get("wan_mode") != "static":
        for field in ("wan_subnet_mask", "wan_gateway", "wan_dns",
                      "wan_dns_secondary"):
            if getattr(onu, field, None) is not None:
                setattr(onu, field, None)
                changed = True
    if getattr(onu, "mgmt_ip_mode", None) in ("dhcp", "inactive")\
            or (not mgmt_mode_known
                and derived.get("mgmt_ip_mode") in ("dhcp", "inactive"))\
            or derived.get("_mgmt_ip_proven_absent"):
        for field in ("mgmt_subnet_mask", "mgmt_gateway"):
            if getattr(onu, field, None) is not None:
                setattr(onu, field, None)
                changed = True
    # IP terakhir diketahui tidak dikosongkan oleh ketiadaan
    # di satu sumber (perintah pemilik 2026-12-14): ACS
    # menyatakan WAN terputus/nonaktif atau CLI kosong tidak
    # menghapus IP yang diketahui sumber lain. Penanda basi
    # derive (_wan_ip_stale/_mgmt_ip_stale) membuat Detail
    # menampilkannya sebagai last known. Tabrakan IP
    # manajemen tetap dikosongkan di bawah: itu IP salah
    # klasifikasi, bukan IP WAN terakhir.
    if mgmt_collision and getattr(onu, "wan_ip_address", None) \
            is not None and str(onu.wan_ip_address) in _mgmt_ips:
        onu.wan_ip_address = None
        changed = True
    # PPP terbukti kosong dan wan_ip persis IP manajemen:
    # itu IP salah klasifikasi, bukan WAN terakhir, tetap
    # dikosongkan (item 20). IP WAN berbeda bertahan.
    if derived.get("_internet_wan_absent") \
            and getattr(onu, "wan_mode", None) != "static" \
            and getattr(onu, "wan_ip_address", None) is not None \
            and str(onu.wan_ip_address) in _mgmt_ips:
        onu.wan_ip_address = None
        changed = True
    # Simpanan WAN persis IP manajemen sedangkan derive membuktikan
    # tidak ada IP WAN (item 13 dan 15): itu sisa salah klasifikasi
    # lama, bukan last known WAN. IP WAN berbeda tetap bertahan.
    if derived.get("_wan_ip_proven_absent") \
            and not _derived_wan_ip and not _wan_proven \
            and derived.get("wan_mode") != "static" \
            and getattr(onu, "wan_ip_address", None) is not None \
            and str(onu.wan_ip_address) in _mgmt_ips:
        onu.wan_ip_address = None
        changed = True
    # VLAN WAN terbukti tanpa tag dikosongkan (putaran 216 D):
    # penanda hanya lahir dari laporan X_HW_VLAN/VLANID 0
    # eksplisit, bukan dari parameter absen, jadi pohon
    # sebagian tidak pernah mengosongkan wan_vlan sah.
    if derived.get("_wan_vlan_proven_absent")\
            and not derived.get("wan_vlan")\
            and getattr(onu, "wan_vlan", None) is not None:
        onu.wan_vlan = None
        changed = True
    # Kredensial PPPoE hanya dibersihkan bila mode WAN terbaca dan
    # memang bukan PPPoE; derive yang hanya membawa IP manajemen
    # tidak boleh menghapus kredensial.
    if derived.get("wan_mode") and derived.get("wan_mode") != "pppoe":
        if onu.pppoe_username is not None:
            onu.pppoe_username = None
            changed = True
        if onu.pppoe_password_enc is not None:
            onu.pppoe_password_enc = None
            changed = True
    # Penjaga yang sama di titik simpan (269 D2): derived bisa
    # datang dari cache/pemanggil lain, bukan hanya derive
    # yang sudah menjaga.
    derived_pass = _as_pppoe_password(derived.get("pppoe_password"))
    # Pasangan kredensial diadopsi utuh atau tidak sama sekali:
    # username tidak terbaca dari perangkat menahan adopsi password
    # juga, supaya DB tidak memuat campuran username lama dan
    # password baru dari dua keadaan berbeda.
    if derived_pass and derived.get("pppoe_username"):
        stored_pass = None
        if onu.pppoe_password_enc:
            try:
                stored_pass = decrypt_secret(onu.pppoe_password_enc)
            except Exception:
                # Ciphertext korup tidak boleh membuat Detail ONU
                # 500 tiap dibuka; nilai perangkat yang sah
                # menimpanya di bawah.
                stored_pass = None
        if stored_pass != derived_pass:
            onu.pppoe_password_enc = encrypt_secret(str(derived_pass))
            changed = True
    return changed


async def _derive_finish_background(
        onu_id: int, device_id: str | None, serial: str | None,
        derive_task) -> None:
    try:
        derived = await derive_task
    except Exception:
        derived = None
    _store_derive_cache(onu_id, device_id, derived)
    if not derived:
        return
    try:
        async with _derive_session_factory()() as db:
            # Kunci baris ONU sebelum cek identitas (putaran 154):
            # cek lalu commit tanpa kunci menyisakan jendela
            # replace commit di antaranya dan hasil derive CPE
            # lama menimpa baris pengganti. Dengan kunci, replace
            # menunggu commit derive ini (lalu menulis keadaan
            # barunya sesudahnya) atau commit lebih dulu dan cek
            # identitas di bawah melihat serial baru.
            onu = await db.scalar(
                select(Onu).where(Onu.id == onu_id).with_for_update())
            # ONU bisa ter-soft-delete selagi derive berjalan di
            # latar belakang: baris terhapus tidak boleh ditulis
            # lagi oleh penyelesaian derive yang basi. Identitas
            # juga wajib sama dengan saat derive dimulai: replace
            # di tengah derive mengganti serial dan mengosongkan
            # genieacs_device_id, dan hasil derive CPE lama tidak
            # boleh menimpa baris pengganti (putaran 110).
            if onu is not None and onu.deleted_at is None\
                    and onu.config_method == "tr069"\
                    and onu.serial_number == serial\
                    and (device_id is None
                         or onu.genieacs_device_id == device_id):
                if apply_derived_wan(onu, derived):
                    await db.commit()
    except Exception:
        pass


async def _derive_own_session(onu_id: int, fallback_db, fallback_onu):
    """Derive pada sesi DB sendiri, bukan sesi request.

    Bentuk lama menjalankan derive sebagai task di atas sesi request:
    sesudah batas tunggu 2 detik respons kembali dan sesi request
    ditutup dependensi, sedangkan task latar belakang masih memakai
    sesi itu untuk commit id device. Balapan tutup sesi membuat
    derive gagal diam-diam (cache terisi None), jadi buka berikutnya
    mengulang derive penuh dan halaman terasa lambat lagi
    (keluhan pemilik 2026-12-05, beberapa ONU lambat dibuka).
    Sesi sendiri menutup balapan itu; pasangan request hanya
    cadangan bila sesi sendiri tidak bisa memuat ONU (mis. tes
    tanpa DB)."""
    try:
        async with _derive_session_factory()() as db:
            # Derive hanya membaca identitas/IP manajemen/WAN
            # dan memutasi genieacs_device_id saat binding
            # terverifikasi berubah (putaran 594): load_only
            # delapan kolom itu menjaga mutasi+commit binding
            # apa adanya, tanpa menarik auth/pppoe
            # password_enc dan JSONB port_configs entitas
            # penuh pada tiap buka Detail ONU TR-069.
            onu = await db.scalar(
                select(Onu).options(load_only(
                    Onu.id, Onu.olt_id, Onu.deleted_at,
                    Onu.serial_number, Onu.genieacs_device_id,
                    Onu.pppoe_username, Onu.ip_address,
                    Onu.wan_vlan))
                .where(Onu.id == onu_id))
            if onu is not None and onu.deleted_at is None:
                return await derive_wan_modes(db, onu)
    except asyncio.CancelledError:
        raise
    except Exception:
        pass
    return await derive_wan_modes(fallback_db, fallback_onu)


async def _derive_sync_finish(db, onu, device_id, serial, derived):
    """Ekor jalur sinkron derive: nilai ulang identitas baris
    sesudah derive selesai, lalu simpan cache. Satu definisi
    untuk pemanggil pembuat derive dan pemanggil bersamaan
    yang ikut menunggu derive yang sama (putaran 334 E)."""
    # Baris bisa diganti replace (sesi lain) selagi derive
    # berjalan; muat ulang identitas sebelum hasil dipakai
    # pemanggil untuk menulis kolom WAN/kredensial.
    refresh = getattr(db, "refresh", None)
    if refresh is not None:
        try:
            await refresh(onu, ["serial_number", "genieacs_device_id",
                                "deleted_at"])
        except asyncio.CancelledError:
            raise
        except Exception:
            pass
    # Kunci baris ONU sesudah refresh (putaran 154): pemanggil
    # menerapkan hasil derive dan commit pada sesi yang sama,
    # jadi kunci menahan replace sampai commit itu; identitas
    # dinilai ulang sesudah kunci terpegang supaya replace yang
    # commit sebelum kunci diperoleh tetap terlihat.
    try:
        await db.execute(
            select(Onu.id).where(Onu.id == onu.id).with_for_update())
        if refresh is not None:
            await refresh(onu, ["serial_number", "genieacs_device_id",
                                "deleted_at"])
    except asyncio.CancelledError:
        raise
    except Exception:
        pass
    if getattr(onu, "deleted_at", None) is not None\
            or getattr(onu, "serial_number", None) != serial\
            or (device_id is not None
                and getattr(onu, "genieacs_device_id", None) != device_id):
        return None, False
    _store_derive_cache(onu.id, device_id, derived)
    return derived, False


async def derive_wan_modes_bounded(
        db: AsyncSession, onu: Onu) -> tuple[dict | None, bool]:
    """Derive WAN berbatas tunggu untuk jalur GET Detail ONU.

    Mengembalikan (derived, pending): pending True berarti derive
    masih berjalan di latar belakang dan respons ini memakai nilai
    cache basi (bila ada) atau nilai DB apa adanya. Derive berjalan
    sebagai task pada sesi DB sendiri (lihat _derive_own_session),
    dan derive yang sedang berjalan untuk ONU yang sama dipakai
    ulang: refetch frontend tiap 3 detik selama pending tidak
    menumpuk derive baru yang berebut NBI dan sesi.
    """
    import logging as _logging
    import time as _time
    now = _time.monotonic()
    # Kunci cache ikut device_id: ONU diganti (device ACS berubah)
    # tidak boleh membaca derive perangkat lama.
    device_id = getattr(onu, "genieacs_device_id", None)
    # Identitas saat derive dimulai: hasil derive hanya sah untuk
    # CPE ini. Replace di tengah derive mengganti serial/device;
    # menerapkan hasil lama ke baris pengganti menulis WAN dan
    # kredensial CPE lama ke ONU baru (putaran 110).
    serial = getattr(onu, "serial_number", None)
    cached = _DERIVE_CACHE.get(onu.id)
    if cached and cached[1] == device_id and now - cached[0] < _DERIVE_TTL_S:
        return cached[2], False
    stale = cached[2] if cached and cached[1] == device_id else None
    running = _DERIVE_TASKS.get(onu.id)
    if running is not None and not running.done():
        done, _p = await asyncio.wait({running}, timeout=_DERIVE_WAIT_S)
        if done:
            cached = _DERIVE_CACHE.get(onu.id)
            if cached and cached[1] == device_id:
                return cached[2], False
        return stale, True
    # Derive bersamaan untuk identitas yang sama dipakai ulang
    # sejak jendela tunggu awal (putaran 334 E), bukan hanya
    # sesudah pembuatnya melewati batas tunggu dan mendaftarkan
    # task latar belakang.
    inflight_key = (onu.id, device_id, serial)
    inflight = _DERIVE_INFLIGHT.get(inflight_key)
    if inflight is not None and not inflight.done():
        done, _p = await asyncio.wait({inflight}, timeout=_DERIVE_WAIT_S)
        if not done:
            return stale, True
        try:
            derived = inflight.result()
        except Exception:
            return stale, False
        return await _derive_sync_finish(
            db, onu, device_id, serial, derived)
    derive_task = asyncio.ensure_future(
        _derive_own_session(onu.id, db, onu))
    _DERIVE_INFLIGHT[inflight_key] = derive_task

    def _forget_inflight(_t, _key=inflight_key, _task=derive_task):
        if _DERIVE_INFLIGHT.get(_key) is _task:
            _DERIVE_INFLIGHT.pop(_key, None)

    derive_task.add_done_callback(_forget_inflight)
    done, _pending = await asyncio.wait({derive_task}, timeout=_DERIVE_WAIT_S)
    if not done:
        _logging.getLogger("nexfiber.tr069").info(
            "derive WAN ONU %s melewati batas tunggu %.1fs; "
            "diteruskan di latar belakang", onu.id, _DERIVE_WAIT_S)
        task = asyncio.ensure_future(
            _derive_finish_background(onu.id, device_id, serial,
                                      derive_task))
        _DERIVE_TASKS[onu.id] = task

        def _forget_task(_t, _id=onu.id, _task=task):
            # Hanya buang entri task ini sendiri: entri yang
            # sudah diganti task derive berikutnya tidak boleh
            # ikut terbuang callback task lama.
            if _DERIVE_TASKS.get(_id) is _task:
                _DERIVE_TASKS.pop(_id, None)

        task.add_done_callback(_forget_task)
        return stale, True
    try:
        derived = derive_task.result()
    except Exception:
        return stale, False
    return await _derive_sync_finish(db, onu, device_id, serial, derived)


def _as_pppoe_username(value) -> str | None:
    """Username PPPoE dari pohon ACS dibatasi lebar kolom (100).

    Nilai lebih panjang tidak bisa disimpan utuh dan memotongnya
    menyimpan kredensial salah (pola jalur inventaris CLI):
    perlakukan tidak terbaca, kolom lama bertahan. Tanpa batas ini
    commit Detail ONU meledak StringDataRightTruncation dan halaman
    menjawab 500 tiap dibuka."""
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value if 1 <= len(value) <= 100 else None


def _as_pppoe_password(value) -> str | None:
    """Password PPPoE dari pohon ACS, cermin _as_pppoe_username
    (269 D2): nilai bukan teks tidak boleh dipaksa str() menjadi
    kredensial tersimpan, dan karakter kontrol/newline membuat
    push CLI berikutnya ditolak validator token dengan sebab
    yang tidak menunjuk sumbernya. Nilai tidak sah berarti
    tidak terbaca: kolom lama bertahan. Tanpa strip: spasi
    tepi bisa bagian sah password, berbeda dari username."""
    if not isinstance(value, str) or not value:
        return None
    if any(ord(c) < 32 or ord(c) == 127 for c in value):
        return None
    return value if len(value) <= 128 else None


def _as_wan_ip(value) -> str | None:
    """IP WAN/manajemen dari pohon ACS harus IPv4 unicast terpasang.

    Nilai mentah device bisa 0.0.0.0 (belum terpasang), teks
    bukan IP, IPv6, multicast, reserved, atau loopback;
    menyimpannya membuat tautan http://<ip> Detail ONU menunjuk
    alamat mustahil. Satu definisi dengan jalur ip-host CLI
    (core.ipv4.parse_host_ipv4, putaran 176 D1): ExternalIPAddress
    TR-098 adalah IPv4, dan IP manajemen ONU yang ditautkan
    operator juga IPv4."""
    return parse_host_ipv4(value)


def _as_vlan(value) -> int | None:
    # strict_int, bukan int() polos: int(True)=1 mengadopsi VLAN 1
    # dari bool rusak dan int(100.9)=100 memotong float diam-diam.
    vlan = _strict_int(value)
    return vlan if vlan is not None and 1 <= vlan <= 4094 else None


def _is_non_internet_wan(name=None, service_list=None, vlan=None,
                         mgmt_vlan=None, internet_vlan=None) -> bool:
    """Terbukti bukan internet (manajemen/VOIP/IPTV).

    Definisi klasifikasi satu-satunya di
    genieacs_service.wan_classification; unknown bukan
    non-internet terbukti dan juga bukan internet terbukti.
    """
    return acs.wan_classification(
        name, service_list, vlan, mgmt_vlan,
        internet_vlan) == "non_internet"


def _wan_node_is_non_internet(node, mgmt_vlan=None,
                              internet_vlan=None) -> bool:
    return _wan_node_classification(
        node, mgmt_vlan, internet_vlan) == "non_internet"


def _wan_node_classification(node, mgmt_vlan=None,
                             internet_vlan=None) -> str:
    """internet terbukti, non_internet terbukti, atau unknown.

    Jalur tulis hanya boleh menyentuh internet terbukti;
    unknown wajib dibaca ulang dulu dan tetap dilewati bila
    masih belum terbukti (ONU 7266, 2026-12-14).
    """
    return acs.wan_node_classification(node, mgmt_vlan, internet_vlan)


async def _wan_instances_classified(client, device_id: str,
                                    mgmt_vlan=None,
                                    internet_vlan=None) -> dict:
    """Instance WAN dengan klasifikasi terbukti sebisa mungkin.

    Bila ada koneksi belum diketahui, refresh subtree WAN
    sekali lalu baca ulang: Name/X_HW_SERVICELIST yang baru
    terbaca membedakan manajemen dari internet sebelum
    jalur tulis memilih atau menonaktifkan apa pun. Refresh
    terantre/gagal bukan bukti apa pun; pemanggil tetap
    melewati koneksi yang masih belum diketahui.
    """
    device = await client.get_device(device_id)
    wan = acs.find_wan_instances(device or {})
    entries = [e for kind in ("ppp", "ip") for e in wan[kind]]
    if not any(_wan_node_classification(
            e["node"], mgmt_vlan, internet_vlan) == "unknown"
               for e in entries):
        return wan
    refresh = getattr(client, "refresh", None)
    if refresh is None:
        return wan
    try:
        queued = await refresh(
            device_id, "InternetGatewayDevice.WANDevice")
    except acs.AcsError:
        return wan
    if queued:
        return wan
    device = await client.get_device(device_id)
    return acs.find_wan_instances(device or {})


def _wan_enable_is_false(value) -> bool:
    """Enable pohon ACS terbukti nonaktif, satu definisi dengan
    panel (_acs_bool di schemas.tr069): pohon vendor/proksi bisa
    membawa string "FALSE"/" false " untuk parameter bertipe
    string, dan keanggotaan tuple lama ("false"/"False" saja)
    menilai bentuk itu aktif sehingga derive mengadopsi koneksi
    nonaktif sebagai mode internet dan menulis kredensial PPPoE
    basi ke DB selagi panel menampilkan koneksi yang sama mati
    (putaran 291 D8). Nilai tak terbaca (None) bukan nonaktif:
    semantik derive memperlakukannya kandidat aktif."""
    if isinstance(value, bool):
        return not value
    if isinstance(value, (int, float)):
        return value == 0
    if isinstance(value, str):
        return value.strip().lower() in ("0", "false")
    return False


def _wan_status_is_connected(value) -> bool:
    """ConnectionStatus terbukti Connected, tidak peka huruf/spasi.

    Pohon vendor/proksi yang sama yang membawa Enable "FALSE"
    (291 D8) bisa membawa status "connected"/" Connected ";
    perbandingan persis "Connected" melewatkan koneksi hidup
    itu dan memilih koneksi basi pertama, lalu derive menulis
    username lama dan mengosongkan IP WAN yang sah
    (putaran 295). Nilai bukan teks bukan Connected."""
    return isinstance(value, str) and value.strip().lower() == "connected"


def _pick_internet_wan_entry(entries, mgmt_vlan=None,
                             internet_vlan=None):
    """Koneksi internet terbukti terpilih dari entri mentah.

    Hanya klasifikasi internet terbukti yang boleh dipilih:
    unknown bisa WAN manajemen yang Name/X_HW_SERVICELIST-nya
    belum terbaca (ONU 7266). Di antara yang terbukti,
    utamakan enabled+Connected, lalu enabled, lalu entri
    pertama bila semuanya nonaktif eksplisit, jalur tulis
    mengaktifkannya.
    """
    cands = [e for e in entries
             if _wan_node_classification(
                 e["node"], mgmt_vlan, internet_vlan) == "internet"]
    if not cands:
        return None
    enabled = [e for e in cands
               if not _wan_enable_is_false(acs._val(e["node"], "Enable"))]
    if enabled:
        return next((e for e in enabled
                     if _wan_status_is_connected(acs._val(e["node"], "ConnectionStatus"))),
                    enabled[0])
    return cands[0]


def _wan_node_is_blank(node, mgmt_vlan=None, internet_vlan=None) -> bool:
    """Instance WAN kosong sisa addObject yang aman diisi.

    Unknown tanpa nama, service list, IP eksternal, VLAN, dan
    username, serta tidak Connected: bukan WAN manajemen yang
    sedang memegang IP/VLAN, jadi mengisinya tidak memutus
    inform. Bentuk lain unknown tetap tidak boleh disentuh.
    """
    if _wan_node_classification(
            node, mgmt_vlan, internet_vlan) != "unknown":
        return False
    if str(acs._val(node, "Name") or "").strip():
        return False
    if acs._wan_service_tokens(acs._val(node, "X_HW_SERVICELIST")):
        return False
    if acs.wan_node_vlan(node) is not None:
        return False
    if str(acs._val(node, "ExternalIPAddress") or "").strip() \
            not in ("", "0.0.0.0"):
        return False
    if str(acs._val(node, "Username") or "").strip():
        return False
    return not _wan_status_is_connected(
        acs._val(node, "ConnectionStatus"))


def _pick_new_or_blank_wan_entry(entries, before_paths, mgmt_vlan=None,
                                 internet_vlan=None):
    """Instance hasil addObject: baru muncul atau kosong terbukti.

    Instance yang baru muncul dibanding potret sebelum
    addObject adalah buatan kita sendiri walau klasifikasinya
    masih unknown; instance lama unknown yang memegang
    IP/VLAN tidak pernah dipilih. Non-internet terbukti tidak
    dipilih walau baru muncul.
    """
    for entry in entries:
        if entry["path"] not in before_paths and \
                _wan_node_classification(
                    entry["node"], mgmt_vlan,
                    internet_vlan) != "non_internet":
            return entry
    for entry in entries:
        if _wan_node_is_blank(entry["node"], mgmt_vlan, internet_vlan):
            return entry
    return None


async def _await_wan_instance(client, device_id: str, kind: str,
                              before_paths=frozenset(),
                              mgmt_vlan=None, internet_vlan=None):
    """Tunggu instance WAN `kind` hasil addObject muncul.

    Yang diterima: koneksi internet terbukti, instance yang
    baru muncul dibanding potret sebelum addObject (buatan
    kita, walau masih unknown dan kosong), atau instance
    kosong terbukti sisa addObject. Instance lama unknown
    yang memegang IP/VLAN, bisa jadi WAN manajemen, tidak
    pernah diterima. Klien tanpa pembaca antrean task tidak
    bisa membuktikan penantian ini (fake tes lama): langsung
    None supaya pemanggil jatuh ke jalur retry worker.
    """
    if getattr(client, "pending_tasks", None) is None:
        return None
    deadline = asyncio.get_running_loop().time() + WAN_CREATE_WAIT_S
    while True:
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            return None
        await asyncio.sleep(min(WAN_CREATE_POLL_S, remaining))
        try:
            device = await client.get_device(device_id)
        except acs.AcsError:
            continue
        entries = acs.find_wan_instances(device or {})[kind]
        picked = _pick_internet_wan_entry(
            entries, mgmt_vlan, internet_vlan) or \
            _pick_new_or_blank_wan_entry(
                entries, before_paths, mgmt_vlan, internet_vlan)
        if picked is not None:
            return picked["path"]


async def _wan_instance(client, device_id: str, kind: str,
                        mgmt_vlan=None, internet_vlan=None):
    """Instance WAN internet device; buat baru bila belum ada.

    Hanya koneksi internet terbukti, instance kosong terbukti
    sisa addObject, atau instance yang baru muncul sesudah
    addObject kita yang boleh diisi. Koneksi unknown lama
    yang memegang IP/VLAN bisa WAN manajemen: menimpanya
    memutus kendali ACS atas ONU ini.
    """
    wan = await _wan_instances_classified(
        client, device_id, mgmt_vlan, internet_vlan)
    picked = _pick_internet_wan_entry(
        wan[kind], mgmt_vlan, internet_vlan)
    if picked is not None:
        return picked["path"], False
    blank = _pick_new_or_blank_wan_entry(
        wan[kind], {e["path"] for e in wan[kind]},
        mgmt_vlan, internet_vlan)
    if blank is not None:
        return blank["path"], True
    before_paths = {e["path"] for e in wan[kind]}
    parent = ("InternetGatewayDevice.WANDevice.1.WANConnectionDevice.1."
              + ("WANPPPConnection" if kind == "ppp" else "WANIPConnection"))
    add_state = await acs.add_object_guarded(client, device_id, parent)
    if add_state != "sent":
        # addObject terantre/pending bukan penyelesaian: task
        # itu hanya membuat koneksi kosong saat inform
        # berikutnya, field mode tidak pernah terkirim.
        # Tunggu instance barunya muncul dalam job yang sama
        # (item 23); belum muncul berarti gagal sesaat untuk
        # retry, dan penjaga pending mencegah addObject kedua.
        waited = await _await_wan_instance(
            client, device_id, kind, before_paths,
            mgmt_vlan, internet_vlan)
        if waited is not None:
            return waited, True
        raise _WanQueued()
    device = await client.get_device(device_id)
    entries = acs.find_wan_instances(device or {})[kind]
    picked = _pick_internet_wan_entry(
        entries, mgmt_vlan, internet_vlan) or \
        _pick_new_or_blank_wan_entry(
            entries, before_paths, mgmt_vlan, internet_vlan)
    if picked is None:
        # Pohon belum ter-update dan yang terbaca hanya
        # koneksi lama unknown/non-internet: gagal transien
        # jujur untuk retry, jangan menimpa yang itu.
        raise acs.new_instance_unread_error(
            "New WAN connection was not read from the device")
    return picked["path"], True


class _WanQueued(Exception):
    """addObject koneksi WAN terantre/pending di ACS: job di-retry
    worker (failed_transient) supaya field mode diisi sesudah
    koneksi baru benar-benar ada, bukan selesai sebagai terantre."""


async def _disable_other_wan(client, device_id: str, keep_kind: str,
                             keep_path: str | None = None,
                             mgmt_vlan=None,
                             internet_vlan=None) -> dict:
    """Nonaktifkan koneksi internet lain sesudah ganti mode.

    Tanpa ini koneksi lama tetap enabled dan derive membaca mode
    lama kembali, sehingga ganti PPPoE ke DHCP (atau sebaliknya)
    tampak batal sendiri pada pembukaan Detail ONU berikutnya.
    Koneksi sejenis lain selain keep_path ikut dinonaktifkan
    (putaran 107 D4): dua koneksi internet enabled sejenis berebut
    sesi dan derive bisa memilih yang basi. Enable belum terbaca
    (None) bukan nonaktif — derive memperlakukannya kandidat
    aktif, jadi entri seperti itu wajib dinonaktifkan eksplisit,
    bukan dilewati. Koneksi bukan-internet (manajemen, VOIP, IPTV)
    tidak pernah disentuh. Koneksi yang klasifikasinya
    belum diketahui juga dilewati sesudah satu refresh WAN:
    menonaktifkan WAN manajemen yang Name/X_HW_SERVICELIST-nya
    belum terbaca memutus inform TR-069 (ONU 7266).
    """
    wan = await _wan_instances_classified(
        client, device_id, mgmt_vlan, internet_vlan)
    sent: list[str] = []
    failed: list[str] = []
    failed_transient: list[str] = []
    queued: list[str] = []
    for kind in ("ppp", "ip"):
        for entry in wan[kind]:
            if kind == keep_kind and entry["path"] == keep_path:
                continue
            if _wan_node_classification(
                    entry["node"], mgmt_vlan,
                    internet_vlan) != "internet":
                continue
            if _wan_enable_is_false(acs._val(entry["node"], "Enable")):
                continue
            edit_fn = acs.edit_ip_params if kind == "ip" else acs.edit_ppp_params
            res = await edit_fn(client, device_id, {"enable": False}, entry["path"])
            sent.extend(res.get("sent") or [])
            failed.extend(res.get("failed") or [])
            failed_transient.extend(res.get("failed_transient") or [])
            queued.extend(res.get("queued") or [])
    return {"sent": sent, "failed": failed,
            "failed_transient": failed_transient, "queued": queued}


_WAN_INSTANCE_PATH_RE = re.compile(
    r"^(InternetGatewayDevice\.WANDevice\.[0-9]+"
    r"\.WANConnectionDevice\.[0-9]+"
    r"\.(?:WANPPPConnection|WANIPConnection)\.[0-9]+)"
    r"(?:\.(.+))?$")

_WAN_DANGEROUS_GENERIC_FIELDS = frozenset({
    "Enable", "X_HW_VLAN", "VLANID", "VLANEnable",
    "X_HW_SERVICELIST", "ConnectionType", "AddressingType"})


async def _require_internet_wan_base(db, onu, client, device_id,
                                     base_path) -> None:
    """Tolak tulis langsung ke WAN manajemen atau unknown.

    base_path dari panel bisa menunjuk WAN manajemen (kartu
    IP menampilkan semua koneksi) atau koneksi yang nama dan
    service list-nya belum terbaca. Node tujuan dinilai dari
    pohon ACS segar dengan konteks VLAN ONU sebelum edit
    apa pun dikirim; hanya internet terbukti yang lolos.
    """
    device = await client.get_device(device_id)
    wan = acs.find_wan_instances(device or {})
    entry = next((e for e in wan["ppp"] + wan["ip"]
                  if e["path"] == base_path), None)
    mgmt_vlan, internet_vlan = await _wan_vlan_context(db, onu)
    classification = _wan_node_classification(
        entry["node"], mgmt_vlan, internet_vlan) \
        if entry is not None else "unknown"
    if classification == "internet":
        return
    if classification == "non_internet":
        raise ValidationAppError(
            "This WAN connection is a management or other "
            "non-internet connection and cannot be edited as "
            "the internet WAN")
    raise ValidationAppError(
        "This WAN connection has not been classified yet; "
        "refresh the WAN card and wait for the ONU inform "
        "before editing it")


async def _require_generic_wan_safe(db, onu, client, device_id,
                                    items) -> None:
    """Blokir field berbahaya generik pada WAN non-internet/unknown.

    Jalur generik bisa menulis Enable/VLAN/service list
    langsung ke instance WAN manajemen dan memutus inform
    (kelas kendala ONU 7266); ManagementServer sudah
    diblokir validator path. Field lain dan subtree lain
    tidak berubah perilakunya.
    """
    targets = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        match = _WAN_INSTANCE_PATH_RE.match(str(item.get("path") or ""))
        if match and match.group(2) in _WAN_DANGEROUS_GENERIC_FIELDS:
            targets.append(match.group(1))
    for base_path in dict.fromkeys(targets):
        await _require_internet_wan_base(
            db, onu, client, device_id, base_path)


async def _fenced_wan_commit(db: AsyncSession, job) -> None:
    """Commit tulis-balik WAN ter-fencing token klaim (putaran 295).

    Cermin _store_fh_acl_snapshot (289 C2): commit tengah
    _run_wan_mode sebelumnya polos, jadi eksekusi zombie yang
    klaimnya sudah berpindah (heartbeat hilang, stale-release,
    klaim pengganti atau job ACS lain mengubah WAN perangkat
    di antaranya) menimpa cermin DB klaim yang berlaku dengan
    nilai payload-nya sendiri, dan rollback mark_success tidak
    bisa menarik commit yang sudah mendarat. Klaim tidak
    dimiliki = mutasi pending dibuang dan eksekusi berhenti;
    job=None (pemanggil tes/internal tanpa klaim) commit biasa
    karena tidak ada klaim yang bisa berpindah."""
    if job is not None and not await job_repo.claim_owned(
            db, job.id, getattr(job, "started_at", None)):
        await db.rollback()
        raise DriverError(
            "The job was superseded by a newer claim; the "
            "WAN write-back was discarded")
    await db.commit()


def _apply_wan_mode_writeback(onu, onu_mode, wan_mode, fields, vlan) -> None:
    """Cermin DB mode WAN TR-069 yang terbukti terpasang.

    Dipakai _run_wan_mode saat semua field terkirim langsung, dan
    pemanggil sesudah antrean ACS terkuras terbukti (item 27):
    bentuk lama hanya menulis pada kiriman langsung, sehingga
    perubahan terantre yang kemudian terpasang (inform bergerak,
    job success) tidak pernah memperbarui baris ONU dan Detail
    menampilkan nilai lama, mis. pppoe_username sebelum ganti.
    """
    if onu_mode == "routing" and wan_mode == "webpage":
        onu.onu_mode = "routing"
        onu.wan_mode = "webpage"
    elif onu_mode == "bridging":
        onu.onu_mode = "bridging"
        onu.wan_mode = "bridging"
    elif wan_mode == "pppoe":
        onu.onu_mode = "routing"
        onu.wan_mode = "pppoe"
        onu.pppoe_username = fields.get("pppoe_username")
        if fields.get("pppoe_password"):
            from app.core.security import encrypt_secret
            onu.pppoe_password_enc = encrypt_secret(
                str(fields["pppoe_password"]))
    else:  # dhcp / static
        onu.onu_mode = "routing"
        onu.wan_mode = wan_mode
    if wan_mode != "pppoe" or onu_mode == "bridging":
        onu.pppoe_username = None
        onu.pppoe_password_enc = None
    if wan_mode == "static" and onu_mode != "bridging":
        onu.wan_ip_address = fields.get("wan_ip")
        onu.wan_subnet_mask = fields.get("subnet_mask")
        onu.wan_gateway = fields.get("gateway")
        if fields.get("dns"):
            if fields["dns"] != onu.wan_dns:
                onu.wan_dns_secondary = None
            onu.wan_dns = fields.get("dns")
    else:
        onu.wan_subnet_mask = None
        onu.wan_gateway = None
        onu.wan_dns = None
        onu.wan_dns_secondary = None
    if vlan is not None and wan_mode != "webpage":
        onu.wan_vlan = vlan


async def _run_wan_mode(db: AsyncSession, onu: Onu, client,
                        device_id: str, fields: dict, job=None) -> dict:
    """Mode ONU/Setup WAN via TR-069 (keputusan pemilik 2026-12-04).

    OMCI tetap 501 (sintaks belum terbukti); ONU TR-069 aplikasi
    mengubah koneksi WAN-nya lewat ACS: PPPoE pada WANPPPConnection,
    DHCP/statis pada WANIPConnection internet, bridging lewat
    ConnectionType bridged pada koneksi utama.
    """
    # Validasi ulang penuh sebelum panggilan perangkat apa pun:
    # payload job lama (antre sebelum validasi trio statis ada)
    # tidak boleh mengirim konfigurasi mustahil ke ACS, dan IP
    # statis bisa sudah dipasang job lain selagi job ini antre.
    # Pertahankan-kredensial (putaran 282): payload teresolusi
    # enqueue membawa penanda _pppoe_password_kept; payload yang
    # masih berpassword null (pemanggil internal lama) diresolusi
    # dari simpanan baris ONU yang sama di sini.
    pppoe_password_kept = fields.get("_pppoe_password_kept") is True
    if fields.get("wan_mode") == "pppoe"\
            and fields.get("pppoe_password") is None:
        _stored_password = None
        _enc = getattr(onu, "pppoe_password_enc", None)
        if _enc:
            try:
                _stored_password = decrypt_secret(_enc)
            except Exception:
                raise ValidationAppError(
                    "Stored PPPoE password cannot be read; "
                    "type the password again") from None
        try:
            _user, _password, pppoe_password_kept = \
                resolve_pppoe_credentials(
                    fields.get("pppoe_username"), None,
                    getattr(onu, "pppoe_username", None),
                    _stored_password, enforce_password_pattern=False)
        except ValueError as exc:
            raise ValidationAppError(str(exc)) from exc
        fields = {**fields, "pppoe_username": _user,
                  "pppoe_password": _password}
    normalized = _validate_wan_mode_fields(
        fields, pppoe_password_kept=pppoe_password_kept)
    if normalized:
        fields = {**fields, **normalized}
    await _reject_duplicate_static_wan_ip(db, onu, fields, lock=True)
    onu_mode = fields.get("onu_mode")
    wan_mode = fields.get("wan_mode")
    vlan = fields.get("wan_vlan")
    if vlan is not None:
        # Validasi sebelum panggilan perangkat apa pun: int(True)=1
        # dan int(6.9)=6 adalah jebakan konversi diam-diam, dan
        # ValueError polos di tengah jalur sesudah sebagian field
        # terkirim akan di-retry sebagai galat internal.
        vlan = _payload_int(vlan, "wan_vlan", 1, 4094)
    mgmt_vlan, internet_vlan = await _wan_vlan_context(db, onu, vlan)
    sent: list[str] = []
    failed: list[str] = []
    failed_transient: list[str] = []
    queued: list[str] = []

    def collect(res: dict) -> None:
        sent.extend(res.get("sent") or [])
        failed.extend(res.get("failed") or [])
        failed_transient.extend(res.get("failed_transient") or [])
        queued.extend(res.get("queued") or [])

    # Keadaan DB hanya ditulis bila semua field benar-benar terkirim:
    # field terantre (202) belum diterima perangkat dan bisa ditolak
    # fault sesudah inform; derive menyinkronkan DB sesudah task
    # diterapkan. Pola sama dengan reboot terantre yang tidak menulis
    # status ONU.
    try:
        if onu_mode == "routing" and wan_mode == "webpage":
            # Halaman web ONU mengelola WAN-nya sendiri: koneksi
            # internet ACS harus benar-benar dinonaktifkan di
            # perangkat, bukan hanya dicatat di DB. Cabang lama
            # menulis DB dan menjawab terkirim tanpa panggilan
            # ACS apa pun, sehingga koneksi PPPoE lama tetap hidup
            # dan derive berikutnya membatalkan mode ini diam-diam
            # (putaran 122). Koneksi manajemen tidak disentuh
            # _disable_other_wan.
            collect(await _disable_other_wan(
                client, device_id, "ppp", mgmt_vlan=mgmt_vlan,
                internet_vlan=internet_vlan))
            if not failed and not failed_transient and not queued:
                _apply_wan_mode_writeback(onu, onu_mode, wan_mode, fields, vlan)
                await _fenced_wan_commit(db, job)
            return {"sent": sent, "failed": failed,
                    "failed_transient": failed_transient, "queued": queued,
                    "deferred_writeback": (
                        {"onu_mode": onu_mode, "wan_mode": wan_mode,
                         "fields": fields, "vlan": vlan}
                        if queued and not failed
                        and not failed_transient else None)}

        if onu_mode == "bridging":
            wan = await _wan_instances_classified(
                client, device_id, mgmt_vlan, internet_vlan)
            picked = _pick_internet_wan_entry(
                wan["ppp"], mgmt_vlan, internet_vlan)
            if picked is not None:
                base = picked["path"]
                edit = {"connection_type": "PPPoE_Bridged", "enable": True}
                if vlan is not None:
                    edit["vlan"] = vlan
                collect(await acs.edit_ppp_params(client, device_id, edit, base))
                collect(await _disable_other_wan(
                    client, device_id, "ppp", keep_path=base,
                    mgmt_vlan=mgmt_vlan,
                    internet_vlan=internet_vlan))
            else:
                base, _ = await _wan_instance(
                    client, device_id, "ip", mgmt_vlan, internet_vlan)
                edit = {"connection_type": "IP_Bridged", "enable": True}
                if vlan is not None:
                    edit["vlan"] = vlan
                collect(await acs.edit_ip_params(client, device_id, edit, base))
                collect(await _disable_other_wan(
                    client, device_id, "ip", keep_path=base,
                    mgmt_vlan=mgmt_vlan,
                    internet_vlan=internet_vlan))
            if not failed and not failed_transient and not queued:
                _apply_wan_mode_writeback(onu, onu_mode, wan_mode, fields, vlan)
                await _fenced_wan_commit(db, job)
            return {"sent": sent, "failed": failed,
                    "failed_transient": failed_transient, "queued": queued,
                    "deferred_writeback": (
                        {"onu_mode": onu_mode, "wan_mode": wan_mode,
                         "fields": fields, "vlan": vlan}
                        if queued and not failed
                        and not failed_transient else None)}

        if wan_mode == "pppoe":
            base, _ = await _wan_instance(
                client, device_id, "ppp", mgmt_vlan, internet_vlan)
            edit = {
                "enable": True,
                "connection_type": "IP_Routed",
                "username": fields.get("pppoe_username"),
                "password": fields.get("pppoe_password"),
            }
            if fields.get("nat") is not None:
                nat = _strict_bool(fields["nat"])
                if nat is None:
                    raise acs.AcsError("Field nat is invalid")
                edit["nat"] = nat
            if vlan is not None:
                edit["vlan"] = vlan
            collect(await acs.edit_ppp_params(client, device_id, edit, base))
            collect(await _disable_other_wan(
                client, device_id, "ppp", keep_path=base,
                mgmt_vlan=mgmt_vlan, internet_vlan=internet_vlan))
            if not failed and not failed_transient and not queued:
                _apply_wan_mode_writeback(onu, onu_mode, wan_mode, fields, vlan)
                await _fenced_wan_commit(db, job)
            return {"sent": sent, "failed": failed,
                    "failed_transient": failed_transient, "queued": queued,
                    "deferred_writeback": (
                        {"onu_mode": onu_mode, "wan_mode": wan_mode,
                         "fields": fields, "vlan": vlan}
                        if queued and not failed
                        and not failed_transient else None)}

        # dhcp / static pada koneksi IP internet.
        base, _ = await _wan_instance(
            client, device_id, "ip", mgmt_vlan, internet_vlan)
        edit = {
            "enable": True,
            "connection_type": "IP_Routed",
            "addressing_type": "Static" if wan_mode == "static" else "DHCP",
        }
        if fields.get("nat") is not None:
            nat = _strict_bool(fields["nat"])
            if nat is None:
                raise acs.AcsError("Field nat is invalid")
            edit["nat"] = nat
        if vlan is not None:
            edit["vlan"] = vlan
        if wan_mode == "static":
            edit["external_ip"] = fields.get("wan_ip")
            edit["subnet_mask"] = fields.get("subnet_mask")
            edit["gateway"] = fields.get("gateway")
            if fields.get("dns"):
                # DNS sekunder dipertahankan (putaran 284):
                # payload hanya membawa primer (modal satu
                # isian DNS). Primer yang sama dengan simpanan
                # berarti operator tidak mengganti DNS, jadi
                # daftar perangkat utuh dikirim kembali;
                # primer berbeda adalah daftar baru operator
                # dan sekunder lama memang diganti.
                edit["dns"] = fields["dns"]
                if fields["dns"] == getattr(onu, "wan_dns", None)\
                        and getattr(onu, "wan_dns_secondary", None):
                    edit["dns"] = (
                        f"{fields['dns']},{onu.wan_dns_secondary}")
        collect(await acs.edit_ip_params(client, device_id, edit, base))
        collect(await _disable_other_wan(
            client, device_id, "ip", keep_path=base,
            mgmt_vlan=mgmt_vlan, internet_vlan=internet_vlan))
        if not failed and not failed_transient and not queued:
            _apply_wan_mode_writeback(onu, onu_mode, wan_mode, fields, vlan)
            await _fenced_wan_commit(db, job)
        return {"sent": sent, "failed": failed,
                    "failed_transient": failed_transient, "queued": queued,
                    "deferred_writeback": (
                        {"onu_mode": onu_mode, "wan_mode": wan_mode,
                         "fields": fields, "vlan": vlan}
                        if queued and not failed
                        and not failed_transient else None)}
    except _WanQueued:
        return {"sent": sent, "failed": failed,
                "failed_transient": failed_transient
                + ["WAN connection creation"],
                "queued": queued}


def _mark_acs_offline(db: AsyncSession, onu: Onu, reason: str) -> None:
    """Tandai ONU offline sesudah reboot/reset ACS benar-benar terkirim.

    Penanda yang sama dengan jalur sinkron status (sync_service):
    history status_change menyimpan angka optik terakhir lebih
    dulu, lalu last_down_at/last_down_reason ditulis dan seluruh
    kolom optik dikosongkan. Bentuk lama hanya menulis
    status=offline + rx=None: Tx/OLT Rx/temperature lama tetap tampil
    seolah bacaan kini, dan karena status sudah offline, sinkron
    status menit berikutnya tidak melihat perubahan sehingga
    kejadian down ini tidak pernah tercatat (last_down_at tetap
    menunjuk kejadian lama, tanpa baris history). ONU yang sudah
    offline tidak menulis kejadian down kedua; optiknya tetap
    dikosongkan supaya tidak ada sisa bacaan lama.
    """
    # Efek transisi satu definisi di sync_service (riwayat
    # status_change, last_down, pengosongan optik); impor lokal
    # menghindari siklus impor antar-service saat modul dimuat.
    from app.services.sync_service import apply_status_transition

    apply_status_transition(db, onu, "offline", datetime.now(UTC),
                            down_reason=reason)


# Jeda retry konflik kunci cleanup (303 D7): kunci advisory
# per device berbatas 5 detik dipegang transaksi pendek
# cek-lalu-enqueue, jadi satu retry sesudah jeda singkat
# menutup jendela kontensi sesaatnya.
_CLEANUP_RETRY_DELAY_S = 0.25


async def _enqueue_cleanup_with_retry(db, attempt) -> bool:
    """Jalankan satu percobaan antre cleanup; True bila terantre.

    ConflictError ber-active_job_id adalah dedup (job cleanup
    device yang sama sudah aktif): selesai tanpa retry.
    ConflictError tanpa active_job_id adalah kontensi batas
    kunci (kunci advisory per device 5 detik): percobaan
    diulang sekali sesudah jeda singkat, karena record
    terdisplace/replace tidak dirujuk baris DB mana pun
    sesudah binding berpindah dan sapuan pemulihan tidak
    pernah menemukannya (303 D7). Percobaan berjalan di
    savepoint bila sesi mendukungnya: lock_timeout Postgres
    mengabort transaksi, dan rollback ke savepoint
    memulihkan transaksi pemanggil sebelum retry/commit.
    False = konflik menetap, pemanggil mencatat peringatan.
    """
    import asyncio as _asyncio

    begin_nested = getattr(db, "begin_nested", None)
    for round_no in range(2):
        try:
            if callable(begin_nested):
                async with begin_nested():
                    await attempt()
            else:
                await attempt()
            return True
        except ConflictError as exc:
            if (getattr(exc, "extra", None) or {}).get("active_job_id"):
                return True
            if round_no == 0:
                await _asyncio.sleep(_CLEANUP_RETRY_DELAY_S)
                continue
            return False
    return False


async def enqueue_device_cleanup(db: AsyncSession, *, olt_id: int,
                                 onu_id: int, device_id: str | None,
                                 created_by: int | None) -> None:
    """Antrekan penghapusan device ACS yatim sesudah ONU dihapus,
    diganti, ter-auto-hapus, atau OLT-nya dihapus (putaran 214).

    Device yang tertinggal di ACS dengan IP manajemen lama bisa
    terikat ke ONU berikutnya yang menerima IP sewa yang sama
    (pencocokan cadangan IP), menulis kredensial pelanggan lama
    ke baris baru. Job pembersihan membawa device_id langsung
    dan tidak menuntut baris ONU hidup; enqueue pusat memberi
    pengecualian untuk payload ini.

    Job diantre tanpa onu_id (putaran 236 C2): indeks anti-numpuk
    per ONU hanya mengizinkan satu tr069_delete_device aktif per
    ONU, jadi cleanup device kedua yang berbeda (replace lalu
    hapus berurutan) tertelan ConflictError dan device-nya tidak
    pernah dibersihkan. Tanpa onu_id indeks itu tidak berlaku
    (predikatnya onu_id IS NOT NULL) dan tiap device mendapat
    jobnya sendiri; handler idempoten terhadap duplikat device
    yang sama. Id ONU asal dibawa payload cleanup_onu_id untuk
    penjaga adopsi ulang dan kunci tulis ONU worker.
    """
    if not device_id:
        return
    from app.services.job_service import enqueue

    async def _attempt() -> None:
        await enqueue(db, "tr069_delete_device", olt_id=olt_id,
                      onu_id=None,
                      payload={"cleanup_device_id": device_id,
                               "cleanup_onu_id": onu_id},
                      created_by=created_by)

    if not await _enqueue_cleanup_with_retry(db, _attempt):
        # Konflik menetap sesudah retry (303 D7): dicatat
        # supaya device yang gagal terantre tidak hilang
        # diam-diam; sapuan pemulihan menutup baris ONU
        # terhapus yang masih memegang binding-nya.
        import logging as _logging

        _logging.getLogger("nexfiber.tr069").warning(
            "cleanup device ACS %s (ONU %s, OLT %s) gagal terantre "
            "karena konflik; device bisa tertinggal di GenieACS",
            device_id, onu_id, olt_id)


async def enqueue_device_cleanups(
        db: AsyncSession, *, olt_id: int,
        cleanups: list[tuple[int, str | None]],
        created_by: int | None) -> None:
    """Bentuk massal enqueue_device_cleanup untuk jalur berloop
    (hapus OLT, auto-hapus sinkron inventaris): satu kunci OLT +
    satu INSERT multi-baris lewat job_service.enqueue_acs_
    cleanups, bukan enqueue() satuan per ONU (putaran 238).
    Item berdevice kosong dilewati seperti bentuk satuan;
    konflik dicatat peringatan yang sama, bukan ditelan."""
    pairs = [(onu_id, device_id) for onu_id, device_id in cleanups
             if device_id]
    if not pairs:
        return
    from app.services.job_service import enqueue_acs_cleanups

    async def _attempt() -> None:
        await enqueue_acs_cleanups(
            db, olt_id=olt_id, cleanups=pairs, created_by=created_by)

    if not await _enqueue_cleanup_with_retry(db, _attempt):
        import logging as _logging

        _logging.getLogger("nexfiber.tr069").warning(
            "cleanup massal %d device ACS (OLT %s) gagal terantre "
            "karena konflik; device bisa tertinggal di GenieACS",
            len(pairs), olt_id)


async def _store_fh_acl_snapshot(db: AsyncSession, job: Job,
                                 snapshot) -> None:
    """Persist snapshot aturan ACL FiberHome ke payload job.

    Ter-fencing token klaim (289 C2, pola 269 C5): commit
    penanda payload zombie menimpa snapshot dan penanda
    penundaan klaim pengganti, dan retry sesudah addObject
    mereset aturan firmware bisa memulihkan himpunan aturan
    yang salah. Klaim tidak dimiliki = mutasi pending dibuang
    dan eksekusi berhenti sebelum perubahan ACS berikutnya.
    """
    if not await job_repo.claim_owned(
            db, job.id, getattr(job, "started_at", None)):
        await db.rollback()
        raise DriverError(
            "The job was superseded by a newer claim; this "
            "execution stopped before changing anything else")
    # Payload bukan objek dinilai {} (488 C/D): spread
    # list/string/angka korup meledak TypeError di tengah
    # handler sesudah perubahan ACS berjalan.
    raw = getattr(job, "payload", None)
    job.payload = {
        **(raw if isinstance(raw, dict) else {}),
        "fh_acl_snapshot": [[i, f] for i, f in snapshot],
    }
    await db.commit()


async def run_acs_action(db: AsyncSession, job: Job) -> dict:
    kind = job.job_type
    cleanup_device_id = _job_payload(job).get("cleanup_device_id")\
        if kind == "tr069_delete_device" else None
    if cleanup_device_id:
        # Pembersihan device yatim: baris ONU boleh sudah
        # terhapus. Guard adopsi ulang: ONU yang hidup lagi
        # (dipulihkan) dan menunjuk device yang sama berarti
        # device itu dipakai lagi — jangan hapus. Id ONU asal
        # dibaca dari payload cleanup_onu_id (putaran 236 C2:
        # job cleanup tidak lagi membawa onu_id supaya cleanup
        # device berbeda tidak saling menelan di indeks
        # anti-numpuk); job lama ber-onu_id tetap terbaca.
        cleanup_onu_id = job.onu_id or _payload_int_or_default(
            _job_payload(job).get("cleanup_onu_id"), "cleanup_onu_id",
            0, 9_223_372_036_854_775_807) or None
        # Cleanup hanya menilai id/deleted_at/genieacs_device_id
        # baris asal dan baris hidup pengadopsi, mengosongkan
        # binding basi, dan mencatat log id/olt_id (putaran
        # 594): load_only empat kolom menjaga mutasi binding
        # apa adanya tanpa menarik kredensial/JSONB entitas
        # penuh.
        onu = await db.scalar(
            select(Onu).options(load_only(
                Onu.id, Onu.olt_id, Onu.deleted_at,
                Onu.genieacs_device_id))
            .where(Onu.id == cleanup_onu_id)) \
            if cleanup_onu_id else None

        async def _live_onu_using_device() -> Onu | None:
            # Penjaga adopsi ulang menilai SEMUA ONU hidup yang
            # menunjuk device ini, bukan hanya baris asal
            # (putaran 263 C1): ONU fisik yang ditambahkan ulang
            # lahir sebagai baris baru dan push-nya mengadopsi
            # device GenieACS yang sama (id berbasis serial),
            # jadi cleanup lama yang hanya memeriksa baris asal
            # yang sudah terhapus menghapus device yang sedang
            # dipakai baris baru itu.
            live_id = (await db.execute(
                select(Onu.id).where(
                    Onu.genieacs_device_id == cleanup_device_id,
                    Onu.deleted_at.is_(None)).limit(1))).scalar()
            if live_id is None:
                return None
            return await db.scalar(
                select(Onu).options(load_only(
                    Onu.id, Onu.olt_id, Onu.deleted_at,
                    Onu.genieacs_device_id))
                .where(Onu.id == live_id))

        live_onu = await _live_onu_using_device()
        if live_onu is not None:
            message = ("Device is in use again by a live ONU; "
                       "cleanup skipped.")
            # Binding baris asal yang sudah terhapus adalah
            # sisa basi sesudah device diadopsi baris hidup
            # lain: kosongkan supaya sapuan pemulihan tidak
            # menilai baris asal itu lagi (putaran 301 C3).
            if onu is not None and onu.id != live_onu.id\
                    and onu.deleted_at is not None\
                    and onu.genieacs_device_id == cleanup_device_id:
                onu.genieacs_device_id = None
            await _record_acs(db, job, live_onu,
                              "onu.tr069_delete_device", True, message)
            return {"message": message, "queued": False}
        client = await _client(db)
        raw = await client.get_device(cleanup_device_id)
        if raw is None:
            message = "Device no longer exists in GenieACS."
        else:
            # Kunci transaksi per device (269 C6): pemeriksaan
            # ulang di bawah hanya atomik terhadap penyimpanan
            # binding bila keduanya memegang kunci device yang
            # sama; tanpa itu push bisa commit binding di
            # jendela recheck->DELETE. Kunci bertahan sampai
            # commit worker sesudah DELETE.
            if not await lock_acs_device(db, cleanup_device_id):
                raise DriverError(
                    "The GenieACS device is being bound by another "
                    "action; cleanup will be retried")
            # Periksa ulang tepat sebelum DELETE: push ONU baru
            # bisa menyimpan id device ini di antara penjaga di
            # atas dan get_device (kunci tulis cleanup atas ONU
            # asal, bukan device-nya), dan menghapusnya di
            # tengah push itu memutus manajemen TR-069 ONU baru.
            live_onu = await _live_onu_using_device()
            if live_onu is not None:
                message = ("Device is in use again by a live ONU; "
                           "cleanup skipped.")
                if onu is not None and onu.id != live_onu.id\
                        and onu.deleted_at is not None\
                        and onu.genieacs_device_id == cleanup_device_id:
                    onu.genieacs_device_id = None
                await _record_acs(db, job, live_onu,
                                  "onu.tr069_delete_device", True, message)
                return {"message": message, "queued": False}
            await client.delete_device(cleanup_device_id)
            message = f"Device {cleanup_device_id} deleted from GenieACS."
        # Bukti selesai yang tahan purge job (299 C8): baris
        # asal yang masih menunjuk device ini dikosongkan
        # sesudah device terbukti hilang, supaya sapuan
        # pemulihan tidak mengantre cleanup yang sama lagi
        # sesudah job suksesnya terpurge retensi.
        if onu is not None and onu.genieacs_device_id == cleanup_device_id:
            onu.genieacs_device_id = None
        if onu is not None:
            await _record_acs(db, job, onu,
                              "onu.tr069_delete_device", True, message)
        return {"message": message, "queued": False}
    onu = await db.get(Onu, job.onu_id) if job.onu_id else None
    if onu is None or onu.deleted_at is not None:
        raise NotFoundError(f"ONU {job.onu_id} not found")
    if kind == "tr069_delete_device":
        # Idempoten: tujuan job adalah device tidak ada di ACS.
        # Worker yang mati sesudah DELETE berhasil tetapi sebelum
        # commit membuat retry menemukan device sudah hilang;
        # itu sukses, bukan kegagalan permanen.
        client = await _client(db)
        # IP manajemen ikut diverifikasi seperti jalur resolusi
        # lain: tanpa itu ONU yang serial pabriknya tidak
        # berhubungan dengan serial GPON (F660) tidak ditemukan
        # pencarian serial, dan job menjawab "sudah tidak ada"
        # padahal device masih ada di ACS (atau menghapus device
        # tersimpan yang salah sesudah replace).
        mgmt_ip = await _onu_mgmt_ip(db, onu)
        # Sesi bersih (hanya bacaan di atas): lepaskan sebelum
        # HTTP verifikasi, pola _resolve_device_raw (271).
        from app.core.db import release_db_if_clean

        await release_db_if_clean(db)
        device_id, _raw = await _verified_device(client, onu, mgmt_ip)
        if device_id and _raw is not None and await _device_foreign(
                db, onu, device_id, _raw, client, mgmt_ip):
            # Device milik ONU aktif lain (putaran 316): hapus
            # device ONU ini tidak boleh menghapus CPE tenant
            # lain; dari sudut ONU ini device-nya tidak ada.
            device_id = None
        if not device_id:
            onu.genieacs_device_id = None
            message = "Device no longer exists in GenieACS."
            await _record_acs(db, job, onu, "onu.tr069_delete_device",
                              True, message)
            return {"message": message, "queued": False}
    else:
        client, device_id = await _resolve_device(db, onu, job=job)
    if kind in ("tr069_reboot", "tr069_factory_reset", "tr069_refresh",
                "tr069_set_params") and onu.config_method != "tr069":
        # Pemeriksaan ulang di worker: profil bisa dilepas sesudah
        # job terantre; menerapkan aksi ACS ke ONU yang sudah kembali
        # OMCI mengubah perangkat di luar kendali aplikasi.
        # delete-device dikecualikan sebagai pembersihan.
        raise ValidationAppError(
            "ONU no longer uses TR-069 from the application; ACS action cancelled")
    queued = False
    refresh_pending = False
    chained_job_id = None
    chained_error = None
    # Rantai WAN authorize/resync adalah job ini section wan_mode
    # (item 14 antrean test ONU): kegagalan terminalnya berarti
    # WAN operator belum terkonfirmasi perangkat, jadi config_state
    # tidak boleh tetap success penuh dari authorize OLT saja.
    is_wan_mode = (
        kind == "tr069_set_params"
        and _job_payload(job).get("section") == "wan_mode")

    # Nilai polos job ditangkap sebelum eksekusi: rollback jalur
    # kegagalan mengedaluarsakan objek ORM-nya.
    _job_id_plain = getattr(job, "id", None)
    _started_at_plain = getattr(job, "started_at", None)
    _attempts_plain = getattr(job, "attempts", None)
    _max_attempts_plain = getattr(job, "max_attempts", None)

    async def _mark_wan_mode_terminal(exc: Exception) -> None:
        # Definisi terminal + fencing satu tempat dengan rantai
        # onu_mode OMCI (item 16): lihat
        # onu_service.mark_wan_chain_failed_if_terminal.
        if not is_wan_mode:
            return
        from app.services import onu_service

        await onu_service.mark_wan_chain_failed_if_terminal(
            db, job_id=_job_id_plain,
            started_at=_started_at_plain,
            attempts=_attempts_plain,
            max_attempts=_max_attempts_plain, onu=onu, exc=exc)

    try:
        if kind == "tr069_reboot":
            # Niat WAN tersimpan dinilai sebelum reboot dikirim
            # (item 20): sesudah boot, WAN PPPoE bisa hilang
            # dari perangkat dan job lama sudah selesai sukses
            # tanpa ada yang memasangnya ulang. Bridging tanpa
            # VLAN tidak punya WAN yang dipasang ulang; tanpa
            # niat WAN reboot cukup terkirim/terantre jujur
            # seperti sebelumnya, tanpa penantian boot.
            intent = _stored_wan_fields(onu)
            if intent is not None and intent["onu_mode"] == "bridging" \
                    and intent.get("wan_vlan") is None:
                intent = None
            sent_from = datetime.now(UTC)
            queued = await client.reboot(device_id)
            sent_until = datetime.now(UTC)
            if not queued:
                _mark_acs_offline(db, onu, "reboot")
            if intent is None:
                if queued:
                    # Task baru terantre di ACS (HTTP 202):
                    # perangkat belum menerima perintah, status
                    # ONU tidak ditulis.
                    message = ("Reboot command queued in ACS; waiting "
                               "for the next inform from the ONU.")
                else:
                    message = "Reboot command sent via TR-069."
            elif await _await_reboot_boot(
                    client, device_id, sent_from, sent_until,
                    queued=queued):
                # Boot terbukti: nilai niat WAN tersimpan
                # terhadap pohon ACS segar dan rantai pemasangan
                # ulang bila belum terbukti, mekanisme yang sama
                # dengan push-profile item 16/17. Jangkar
                # kesegaran None: inform awal penilaian adalah
                # inform boot itu sendiri, refresh terantre
                # menunggu inform sesudahnya. Kegagalan terminal
                # rantai wan_mode menandai config_state failed
                # lewat penanda bersama di jalurnya sendiri;
                # suksesnya menyembuhkan.
                chained_job_id, chained_error, chain_note = \
                    await _chain_stored_wan(
                        db, job, onu, client, device_id, True,
                        refresh_unproven=True)
                queued = False
                message = ("Reboot command sent via TR-069; ONU boot "
                           "inform received.")
                if chain_note:
                    message += f" {chain_note}"
            else:
                # Inform boot tidak terlihat dalam batas tunggu:
                # reboot sekali-percobaan tidak di-retry worker,
                # jadi job gagal jujur menyebut belum terbukti
                # dan config_state ditandai failed sebagai jalan
                # pemulihan, bukan success yang mengklaim WAN
                # utuh padahal tidak pernah dinilai sesudah boot.
                # Task terantre bisa saja masih tereksekusi pada
                # inform berikutnya; tanda failed itu tetap
                # jujur sampai WAN terbukti lagi.
                onu.config_state = "failed"
                message = (
                    "Reboot command "
                    + ("queued in ACS" if queued
                       else "sent via TR-069")
                    + f", but the ONU boot inform was not seen "
                      f"within {int(REBOOT_BOOT_WAIT_S)} seconds; "
                      "the stored WAN could not be verified after "
                      "reboot, configuration marked failed, verify "
                      "the ONU and reinstall via ONU Mode or Resync "
                      "if needed")
                async def _relog_reboot_unproven():
                    await _record_acs(
                        db, job, onu, "onu.tr069_reboot",
                        False, message)

                await _relog_reboot_unproven()
                await job_repo.fenced_log_commit(
                    db, job.id, getattr(job, "started_at", None),
                    _relog_reboot_unproven)
                raise DriverError(message)
        elif kind == "tr069_factory_reset":
            queued = await client.factory_reset(device_id)
            if queued:
                message = ("Factory reset command queued in ACS; waiting for the "
                           "next inform from the ONU.")
            else:
                message = "Factory reset command sent via TR-069."
                _mark_acs_offline(db, onu, "factory_reset")
        elif kind == "tr069_refresh":
            paths = _refresh_paths(_job_payload(job))
            if paths:
                queued = False
                for path in paths:
                    queued = await client.refresh(device_id, path) or queued
                # Label memakai segmen non-angka terakhir: path
                # instance koneksi berakhir angka (WANPPPConnection.1)
                # dan label "1" tidak menjelaskan apa pun.
                label = ", ".join(
                    next((seg for seg in reversed(p.split("."))
                          if not seg.isdigit()), p)
                    for p in paths)
                message = (f"Refresh {label} queued in ACS; waiting for the "
                           "next inform from the ONU." if queued
                           else f"Refresh {label} sent via TR-069.")
            else:
                queued = await client.refresh_interfaces(device_id)
                message = ("Refresh interfaces queued in ACS; waiting for the "
                           "next inform from the ONU." if queued
                           else "Refresh interfaces sent via TR-069.")
        elif kind == "tr069_delete_device":
            # Niat WAN tersimpan dinilai sebelum DELETE (item 21):
            # device mendaftar ulang pada inform berikutnya dengan
            # pohon terpotong (PPP kosong, hanya IP management),
            # dan job lama sudah selesai sukses tanpa ada yang
            # me-refresh bacaan WAN atau memasangnya ulang.
            # Bridging tanpa VLAN dan profil yang sudah dilepas
            # tidak punya WAN yang dipulihkan: DELETE adalah
            # pembersihan dan selesai seperti sebelumnya, tanpa
            # penantian inform yang memang tidak diharapkan.
            intent = _stored_wan_fields(onu) \
                if onu.config_method == "tr069" else None
            if intent is not None and intent["onu_mode"] == "bridging" \
                    and intent.get("wan_vlan") is None:
                intent = None
            deleted_from = datetime.now(UTC)
            await client.delete_device(device_id)
            onu.genieacs_device_id = None
            message = f"Device {device_id} deleted from GenieACS."
            if intent is not None:
                if await _await_device_reregistration(
                        client, device_id, deleted_from):
                    # Pendaftaran ulang terbukti: nilai niat WAN
                    # tersimpan terhadap pohon segar, mekanisme
                    # yang sama dengan push-profile item 16/17
                    # dan reboot item 20. refresh_unproven
                    # me-refresh WANDevice dulu sebelum ketiadaan
                    # PPP di pohon terpotong dipercaya, persis
                    # refresh manual yang memulihkan kasus 27;
                    # PPP yang tetap tidak terbukti dirantai
                    # pasang ulang dan kegagalan terminal rantai
                    # menandai config_state failed di jalurnya.
                    chained_job_id, chained_error, chain_note = \
                        await _chain_stored_wan(
                            db, job, onu, client, device_id, True,
                            refresh_unproven=True)
                    message += (
                        " ONU re-registered in GenieACS; the stored "
                        "WAN was verified against a refreshed "
                        "WANDevice reading.")
                    if chain_note:
                        message += f" {chain_note}"
                    elif intent["wan_mode"] == "pppoe" \
                            and onu.wan_ip_address is not None \
                            and str(onu.wan_ip_address) == str(
                                onu.ip_address):
                        # PPP terbukti terpasang tetapi IP WAN
                        # simpanan persis IP management adalah
                        # sisa pohon terpotong, bukan lease PPP:
                        # kosong jujur sampai PPP melaporkan IP.
                        onu.wan_ip_address = None
                else:
                    # Inform pendaftaran ulang tidak terlihat
                    # dalam batas tunggu: DELETE memang tercapai
                    # (mengulang job hanya menghapus device yang
                    # mungkin baru terdaftar ulang), tetapi WAN
                    # tersimpan belum terverifikasi dan tidak
                    # boleh disajikan success tanpa tanda, jadi
                    # config_state ditandai failed sebagai jalan
                    # pemulihan dan wan_ip PPPoE yang belum
                    # terbukti dikosongkan.
                    onu.config_state = "failed"
                    message += (
                        " The ONU re-registration inform was not "
                        f"seen within "
                        f"{int(DELETE_DEVICE_REREGISTER_WAIT_S)} "
                        "seconds; the stored WAN could not be "
                        "verified, configuration marked failed, "
                        "verify the ONU and reinstall via ONU Mode "
                        "or Resync if needed.")
        elif kind == "tr069_set_params":
            payload = _job_payload(job)
            section = payload.get("section")
            fields = payload.get("fields")
            if fields is None:
                fields = {}
            if not isinstance(fields, dict):
                raise ValidationAppError("fields must be an object")
            # Jangkar penantian antrean (putaran 387): inform yang
            # membuktikan task terantre tereksekusi wajib sesudah
            # pengiriman dimulai.
            sent_from = datetime.now(UTC)
            if section == "ppp":
                base = payload.get("base_path")
                await _require_internet_wan_base(
                    db, onu, client, device_id, base)
                res = await acs.edit_ppp_params(client, device_id, fields, base)
            elif section == "wlan":
                res = await acs.edit_wlan_params(
                    client, device_id, fields,
                    _payload_int_or_default(
                        payload.get("wlan_index"), "wlan_index", 1, 32))
            elif section == "ip":
                base = payload.get("base_path")
                if not base:
                    raise ValidationAppError("WAN IP base_path is required")
                # Penjaga IP statis ganda di bawah kunci (putaran
                # 265): payload lama yang antre sebelum penjaga
                # enqueue ada tetap dinilai sebelum task ACS.
                await _reject_duplicate_static_ip_section(
                    db, onu, fields, lock=True)
                await _require_internet_wan_base(
                    db, onu, client, device_id, base)
                res = await acs.edit_ip_params(client, device_id, fields, base)
            elif section == "generic":
                items = payload.get("items")
                if items is None:
                    items = []
                if not isinstance(items, list):
                    raise ValidationAppError("items must be a list")
                await _reject_duplicate_static_generic(
                    db, onu, items, lock=True)
                await _require_generic_wan_safe(
                    db, onu, client, device_id, items)
                res = await acs.edit_generic_params(
                    client, device_id, items)
            elif section in ("security", "lan_dhcp", "lan_port", "voice", "general"):
                raw_index = payload.get("index")
                if raw_index is None:
                    raw_index = payload.get("wlan_index")
                res = await acs.edit_section_params(
                    client, device_id, section, fields,
                    index=_payload_int_or_default(raw_index, "index", 1, 64),
                    base=payload.get("base_path"))
            elif section == "wan_mode":
                res = await _run_wan_mode(db, onu, client, device_id, fields,
                                          job=job)
            elif section == "security_fh":
                # Snapshot aturan ACL lama dipersist ke payload job
                # sebelum addObject meresetnya di firmware, supaya
                # retry job memulihkan isi asli, bukan membaca
                # instance yang sudah kosong.
                async def _store_fh_snapshot(snapshot):
                    await _store_fh_acl_snapshot(db, job, snapshot)

                res = await acs.edit_fh_acl(
                    client, device_id, fields,
                    saved_snapshot=payload.get("fh_acl_snapshot"),
                    snapshot_store=_store_fh_snapshot)
            elif section == "port_forward":
                action = str(fields.get("action") or "add")
                if action == "delete":
                    res = await acs.delete_port_mapping(
                        client, device_id, str(fields.get("path") or ""))
                elif action == "update":
                    res = await acs.edit_port_mapping(
                        client, device_id, str(fields.get("path") or ""),
                        fields)
                elif action != "add":
                    # Pertahanan worker payload lama: action asing
                    # tidak diperlakukan sebagai add diam-diam.
                    raise ValidationAppError(
                        "unknown port forward action")
                else:
                    wan_base = payload.get("base_path") or str(fields.get("wan_path") or "")
                    if not wan_base:
                        raise ValidationAppError("WAN base_path is required for port forward")
                    await _require_internet_wan_base(
                        db, onu, client, device_id, wan_base)
                    res = await acs.add_port_mapping(
                        client, device_id, wan_base, fields)
            else:
                raise ValidationAppError(f"Unknown section: {section}")
            # Sesudah perubahan diterima ACS, muat ulang subtree kartu
            # ini supaya panel menampilkan nilai perangkat terbaru.
            # Hasil refresh dicatat jujur (putaran 291 D5): bentuk
            # lama menelan galatnya dan mengabaikan status antre,
            # sehingga job menjawab sukses polos selagi panel
            # menampilkan nilai lama tanpa penanda apa pun.
            refresh_pending = False
            refresh_path = _section_refresh_path(section, payload)
            if refresh_path and (res["sent"] or res.get("queued")):
                try:
                    refresh_pending = bool(
                        await client.refresh(device_id, refresh_path))
                except acs.AcsError:
                    refresh_pending = True
            sent, failed = res["sent"], res["failed"]
            failed_transient = res.get("failed_transient") or []
            queued_fields = res.get("queued") or []
            queued = bool(queued_fields)
            if not sent and not queued_fields and not failed\
                    and not failed_transient:
                raise ValidationAppError("No fields to change")
            if failed_transient:
                # Kegagalan sesaat (transport/timeout/5xx NBI): job
                # di-retry worker; field yang sudah terkirim aman
                # dikirim ulang karena set-params idempoten (C-P3).
                # Janji retry hanya bila attempts masih tersisa
                # (item 23): percobaan terakhir yang gagal
                # terminal tidak boleh menjanjikan retry yang
                # tidak akan terjadi, pola cabang queued item 8.
                attempts = getattr(job, "attempts", None)
                max_attempts = getattr(job, "max_attempts", None)
                retry_note = (
                    "; the job will be retried"
                    if isinstance(attempts, int)
                    and isinstance(max_attempts, int)
                    and attempts < max_attempts
                    else "; no attempts remain, verify the device "
                         "values before retrying manually")
                message = (
                    f"Transient send failure: {', '.join(failed_transient)}"
                    + (f"; permanently rejected: {', '.join(failed)}" if failed else "")
                    + retry_note)
                async def _relog_transient():
                    await _record_acs(db, job, onu, "onu.tr069_set_params", False, message)

                await _relog_transient()
                await job_repo.fenced_log_commit(
                    db, job.id, getattr(job, "started_at", None),
                    _relog_transient)
                raise DriverError(message)
            if failed:
                accepted = sent + queued_fields
                message = (f"Some sends failed: {', '.join(failed)}"
                           + (f" (accepted by ACS: {', '.join(accepted)})" if accepted else ""))
                async def _relog_failed():
                    await _record_acs(db, job, onu, "onu.tr069_set_params", False, message)

                await _relog_failed()
                await job_repo.fenced_log_commit(
                    db, job.id, getattr(job, "started_at", None),
                    _relog_failed)
                raise CommandRejectedError(message)
            if queued_fields:
                # Task hanya terantre di ACS (HTTP 202) bukan bukti
                # terpasang (putaran 387, item 8): bentuk lama
                # menandai job success selagi ONU tidak inform
                # berbelas menit dan nilai perangkat tidak berubah.
                # Tunggu terbatas inform + antrean terkuras; belum
                # terbukti berarti gagal sesaat supaya worker
                # me-retry (set-params idempoten dan task identik
                # pending tidak diduplikat klien ACS), dan percobaan
                # habis berakhir failed jujur dengan sebab ini.
                drained = await _await_acs_queue_drain(
                    client, device_id, sent_from, datetime.now(UTC))
                if not drained:
                    attempts = getattr(job, "attempts", None)
                    max_attempts = getattr(job, "max_attempts", None)
                    retry_note = (
                        "; the job will be retried"
                        if isinstance(attempts, int)
                        and isinstance(max_attempts, int)
                        and attempts < max_attempts
                        else "; the queued change may still apply "
                             "at the next inform, verify the device "
                             "values before retrying manually")
                    message = (
                        "TR-069 changes queued in ACS ("
                        + ", ".join(queued_fields)
                        + "); the ONU has not informed yet, so the "
                          "change is not applied on the device"
                        + retry_note)
                    async def _relog_queued():
                        await _record_acs(
                            db, job, onu, "onu.tr069_set_params",
                            False, message)

                    await _relog_queued()
                    await job_repo.fenced_log_commit(
                        db, job.id, getattr(job, "started_at", None),
                        _relog_queued)
                    raise DriverError(message)
                sent = sent + queued_fields
                queued_fields = []
                queued = False
                # Antrean terkuras terbukti terpasang: tulis balik
                # WAN yang ditunda _run_wan_mode kini diterapkan
                # (item 27), ter-fencing seperti kiriman langsung.
                deferred = res.get("deferred_writeback")
                if deferred:
                    _apply_wan_mode_writeback(
                        onu, deferred["onu_mode"], deferred["wan_mode"],
                        deferred["fields"], deferred["vlan"])
                    await _fenced_wan_commit(db, job)
            # Verifikasi baca-balik WLAN (item 18): penerimaan
            # ACS bukan bukti perangkat menerapkan field radio;
            # terbaca-balik berbeda sesudah refresh segar adalah
            # kegagalan per field, belum terverifikasi dicatat.
            wlan_unverified: list[str] = []
            if section == "wlan" and sent:
                mismatch, wlan_unverified = \
                    await _verify_wlan_readback(
                        client, device_id, payload, fields, sent)
                if mismatch:
                    message = (
                        "WLAN changes not applied by the device "
                        "(read back differs: "
                        + ", ".join(mismatch)
                        + f"; accepted by ACS: {', '.join(sent)})")
                    async def _relog_mismatch():
                        await _record_acs(
                            db, job, onu, "onu.tr069_set_params",
                            False, message)

                    await _relog_mismatch()
                    await job_repo.fenced_log_commit(
                        db, job.id,
                        getattr(job, "started_at", None),
                        _relog_mismatch)
                    raise CommandRejectedError(message)
                if not wlan_unverified:
                    # Refresh baca-balik tereksekusi: panel
                    # menampilkan nilai segar, bukan basi.
                    refresh_pending = False
            parts = []
            if sent:
                parts.append(f"sent ({', '.join(sent)})")
            if queued_fields:
                parts.append(f"queued in ACS waiting for the next inform "
                             f"({', '.join(queued_fields)})")
            message = "TR-069 changes " + "; ".join(parts) + "."
            if wlan_unverified:
                refresh_pending = True
                message += (
                    " Read-back not verified for "
                    + ", ".join(wlan_unverified)
                    + "; shown values may be stale until the "
                      "next inform.")
            elif refresh_pending:
                message += (" Panel refresh is still pending; shown values "
                            "may be stale until the next inform.")
        else:
            raise ValidationAppError(f"Unknown ACS job type: {kind}")
    except acs.AcsError as exc:
        async def _relog_acs_error():
            await _record_acs(db, job, onu, f"onu.{kind}", False, exc.message)

        await _relog_acs_error()
        await job_repo.fenced_log_commit(
            db, job.id, getattr(job, "started_at", None),
            _relog_acs_error)
        if not getattr(exc, "transient", False):
            # Penolakan deterministik ACS (4xx, path/nilai tidak
            # sah) permanen; yang sesaat tetap DriverError untuk
            # retry worker (C-P3).
            rejected = CommandRejectedError(exc.message)
            await _mark_wan_mode_terminal(rejected)
            raise rejected from exc
        await _mark_wan_mode_terminal(exc)
        raise
    except Exception as exc:
        # Kegagalan terminal section wan_mode menandai
        # config_state failed (item 14): authorize OLT yang sukses
        # hanya membuktikan templat service-port, bukan WAN CPE
        # terpasang; trio statis DB adalah niat operator sampai
        # rantai ini terbukti. Permanen = penolakan deterministik
        # yang tidak di-retry worker; sesaat (termasuk task antre
        # ACS belum inform) baru terminal saat attempts habis,
        # selagi retry masih mungkin memasangnya keadaan tidak
        # ditandai. Section kartu lain tidak menyentuh
        # config_state. Banner Configuration failed + Resync di
        # Detail adalah jalan pemulihannya, dan sinkron inventaris
        # menahan penyembuhan selagi niat WAN belum terbukti di
        # perangkat (putaran 382).
        await _mark_wan_mode_terminal(exc)
        raise
    if is_wan_mode and getattr(onu, "config_state", None) == "failed":
        # WAN terbukti terpasang (terkirim atau antrean terkuras
        # sesudah inform): tanda failed dari kegagalan rantai
        # sebelumnya sembuh tanpa menunggu resync penuh.
        onu.config_state = "success"
    await _record_acs(db, job, onu, f"onu.{kind}", True, message)
    return {"message": message, "device_id": device_id, "queued": queued,
            "refresh_pending": refresh_pending,
            "chained_job_id": chained_job_id,
            "chained_error": chained_error}
