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

from sqlalchemy import func, or_, select, update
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
from app.core.pagination import require_limit
from app.core.payload_int import payload_id as _payload_id
from app.core.payload_int import strict_int as _strict_int
from app.core.pppoe import validate_pppoe_credentials
from app.core.rbac import require_manager, require_superadmin, scope_olt_ids
from app.core.security import decrypt_credential, decrypt_secret, encrypt_secret
from app.drivers.base import OltDriver
from app.drivers.errors import result_error
from app.models.job import Job
from app.models.olt import PonPort
from app.models.onu import Onu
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
    host = parsed.hostname
    if ":" in host:
        import ipaddress

        try:
            addr = ipaddress.ip_address(host)
        except ValueError:
            raise ValidationAppError(
                f"URL {label} is invalid: invalid IPv6 host") from None
        if addr.is_unspecified or addr.is_multicast or (
                not allow_loopback
                and (addr.is_loopback or addr.is_link_local)):
            raise ValidationAppError(
                f"URL {label} is invalid: host must be a valid unicast address")
    else:
        from app.core.ipv4 import StaticIpv4Error, normalize_host_token

        try:
            normalize_host_token(host, f"Host URL {label}",
                                 allow_loopback=allow_loopback)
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
    row = await db.get(Setting, SETTING_KEY)
    stored = row.value if row is not None and isinstance(row.value, dict) else {}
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

def _profile_out(p: Tr069Profile) -> dict:
    return {
        "id": p.id, "name": p.name, "acs_url": p.acs_url,
        "username": p.username, "has_password": p.password_enc is not None,
        "periodic_inform_interval": p.periodic_inform_interval,
        "mgmt_vlan": p.mgmt_vlan, "mgmt_priority": p.mgmt_priority,
        "vlan_mode": p.vlan_mode, "is_default": p.is_default,
        "is_active": p.is_active, "description": p.description,
        "created_at": p.created_at, "updated_at": p.updated_at,
    }


async def list_profiles(db: AsyncSession, user: User) -> list[dict]:
    # Gerbang peran service cermin router manager (putaran 160):
    # daftar profil memuat username ACS tiap profil.
    require_manager(user)
    rows = (await db.execute(
        select(Tr069Profile).order_by(
            Tr069Profile.is_default.desc(), Tr069Profile.name, Tr069Profile.id))).scalars().all()
    return [_profile_out(p) for p in rows]


async def _clear_default(db: AsyncSession, keep_id: int | None) -> None:
    stmt = update(Tr069Profile).values(is_default=False)
    if keep_id is not None:
        stmt = stmt.where(Tr069Profile.id != keep_id)
    await db.execute(stmt)


def _acs_token(value: str, label: str, max_len: int = 255) -> str:
    """Token tunggal perintah tr069-mgmt (cermin _validate_acs_token
    driver): URL/username/password ACS masuk perintah CLI apa adanya,
    jadi nilai ber-spasi, berkarakter kontrol, atau ber-'?' harus
    ditolak 422 saat profil disimpan, bukan baru gagal sebagai job
    push di worker sesudah profil terlanjur tersimpan. Batas panjang
    per kolom (username String(100), sisanya 255): batas seragam 255
    lama meloloskan username 101-255 karakter menjadi DataError
    kolom, bukan 422 berlabel field (putaran 115)."""
    value = value.strip()
    if not value or len(value) > max_len or any(
            c.isspace() or ord(c) < 32 or ord(c) == 127
            for c in value) or "?" in value:
        raise ValidationAppError(
            f"{label} is invalid: no spaces, control characters, "
            "or question marks")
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
                        str(serial).upper())
                break
    return {host: next(iter(serials))
            for host, serials in by_host.items() if len(serials) == 1}


async def _match_devices(db: AsyncSession, user: User,
                         devices: list[dict]) -> dict[str, Onu]:
    """Cocokkan serial number ACS ke ONU dalam scope pengguna.

    Mengembalikan peta serial-terbaca (huruf besar, termasuk bentuk
    alt) ke ONU. Device ACS yang ONU-nya di luar scope tidak masuk
    peta, jadi pemanggil non-Superadmin tidak pernah melihatnya.
    """
    scope = scope_olt_ids(user)
    serials = {}
    for d in devices:
        # Identitas serial satu definisi dengan device_identity
        # (kedua akar model data), bukan bacaan IGD terpisah di sini.
        _device_id, serial = acs.device_identity(d)
        if serial:
            serials[str(serial).upper()] = d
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
            # Perbandingan INET langsung atas IP kanonis: cabang
            # ini bisa dijawab indeks ix_onus_ip_active dan
            # digabung BitmapOr dengan cabang serial, berbeda
            # dengan CAST teks lama yang memaksa pemindaian penuh.
            cond = or_(cond, Onu.ip_address.in_(set(ip_to_serial)))
        # Hanya kolom yang dibaca pencocokan dan daftar device
        # (id, serial, IP manajemen, nama, metode konfigurasi):
        # entitas penuh ikut menarik bytes kredensial terenkripsi
        # dan JSONB tiap ONU cocok pada tiap muat status/daftar/
        # faults TR-069 (putaran 57).
        stmt = (select(Onu)
                .options(load_only(Onu.serial_number, Onu.ip_address,
                                   Onu.name, Onu.config_method, Onu.olt_id))
                .where(Onu.deleted_at.is_(None), cond))
        if scope is not None:
            stmt = stmt.where(Onu.olt_id.in_(scope))
        # Kunci ambigu (serial sama di dua OLT dalam scope, atau IP
        # manajemen sama dipakai dua ONU) tidak boleh memilih ONU
        # sembarang menurut urutan baris DB: device akan teratribusi
        # ke pelanggan yang salah. Kunci dengan lebih dari satu ONU
        # kandidat dibuang dari peta (device tampil tak teratribusi,
        # semantik sama dengan resolusi serial batch histori).
        by_key: dict[str, dict[int, Onu]] = {}
        for onu in (await db.execute(stmt)).scalars().all():
            key = (onu.serial_number or "").upper()
            keys = [key] if key in serials else []
            # Pemetaan hasil juga dua arah: ONU berserial hex harus
            # menemukan device ACS berserial HWTC lewat vendor_serial,
            # bukan hanya alt_serial (cacat putaran 40: arah ini
            # hilang sehingga Admin kehilangan device-nya sendiri).
            for variant in (acs.alt_serial(key), acs.vendor_serial(key)):
                if variant and variant in serials:
                    keys.append(variant)
            onu_ip = acs.canonical_ip(onu.ip_address) or ""
            if onu_ip and onu_ip in ip_to_serial:
                keys.append(ip_to_serial[onu_ip])
            for k in keys:
                by_key.setdefault(k, {})[onu.id] = onu
        for k, candidates in by_key.items():
            if len(candidates) == 1:
                matched[k] = next(iter(candidates.values()))
    return matched


async def _scoped_device_ids(db: AsyncSession, user: User,
                             devices: list[dict]) -> set[str] | None:
    """ID device ACS yang boleh dilihat pengguna; None = tanpa batas
    (Superadmin). Non-Superadmin hanya device yang cocok ke ONU
    dalam scope-nya; device tak dikenal tetap wilayah Superadmin."""
    if scope_olt_ids(user) is None:
        return None
    matched = await _match_devices(db, user, devices)
    ids = set()
    for d in devices:
        # Identitas saja (putaran 57): ringkasan penuh per device
        # membangun semua kartu hanya untuk membaca serial dan id.
        device_id, serial_raw = acs.device_identity(d)
        serial = str(serial_raw or "").upper()
        if serial in matched and device_id:
            ids.add(str(device_id))
    return ids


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
            cutoff = datetime.now(UTC) - timedelta(hours=24)
            for d in devices:
                ts = acs.parse_last_inform(d.get("_lastInform"))
                if ts is not None and ts > cutoff:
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
    candidates = []
    for d in devices:
        # Saring scope dari identitas dulu (putaran 57): ringkasan
        # penuh hanya dibangun untuk device yang benar-benar tampil,
        # bukan untuk device tenant lain yang akan dibuang.
        device_id, serial_raw = acs.device_identity(d)
        serial = str(serial_raw or "").upper()
        onu = matched.get(serial)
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
    limit None = seluruh daftar seperti sebelumnya (A253-4).
    """
    from app.core.pagination import require_limit, require_offset

    if limit is not None:
        limit = require_limit(limit, limit_max=1000)
    offset = require_offset(offset)
    candidates = await _device_candidates(db, user)
    page = (candidates[offset:] if limit is None
            else candidates[offset:offset + limit])
    return ([_device_row(d, onu) for d, onu, _s, _i in page],
            len(candidates))


async def list_devices(db: AsyncSession, user: User) -> list[dict]:
    rows, _total = await list_devices_page(db, user)
    return rows


async def list_faults(db: AsyncSession, user: User,
                      limit: int = 50) -> list[dict]:
    # Cermin router GET /api/settings/tr069/faults (limit 1..200)
    # sebelum klien ACS dibuat: limit negatif sebelumnya memotong
    # daftar ter-scope dari ujung yang salah ([: -1] membuang fault
    # terakhir) dan limit 0 menjawab daftar kosong diam-diam,
    # sedangkan jalur Superadmin meneruskannya ke cache faults
    # GenieACS yang memotong dengan cara yang sama.
    limit = require_limit(limit, limit_max=200)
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
        reverse=True)[:limit]
    # Skalar baris dinilai bentuknya di sini (putaran 154):
    # nilai mentah ACS (code int 9007, timestamp int, retries
    # float/bool) sebelumnya meneruskan ke skema respons dan
    # satu fault rusak menjatuhkan seluruh daftar dengan
    # ValidationError 500, atau bool menyamar retries 1.
    def _text(value):
        if isinstance(value, str):
            return value
        if isinstance(value, bool):
            return None
        if isinstance(value, int | float):
            return str(value)
        return None

    def _retries(value):
        if isinstance(value, bool):
            return None
        if isinstance(value, int):
            return value
        if isinstance(value, float) and value.is_integer():
            return int(value)
        return None

    # Pesan dan detail fault adalah teks perangkat: fault
    # setParameterValues 9007 bisa menggemakan nilai yang
    # ditolak (kunci WiFi, password PPPoE). Jalur task sudah
    # meredaksi teks fault yang sama (putaran 152 D1); daftar
    # fault UI meneruskannya mentah ke respons (putaran 212
    # D4). Redaksi mendahului pemotongan, dan detail diredaksi
    # rekursif supaya struktur nilai parameter tidak lolos
    # lewat objek mentahnya.
    from app.drivers.errors import redact_secrets

    def _redacted_detail(value, depth: int = 0):
        if isinstance(value, str):
            return redact_secrets(value)[:500]
        if isinstance(value, dict) and depth < 4:
            # Kunci ikut diredaksi dan dipotong (putaran 265):
            # kunci dict dari pohon rusak bisa membawa teks
            # rahasia atau panjang tanpa batas ke respons.
            return {redact_secrets(str(k))[:200]:
                    _redacted_detail(v, depth + 1)
                    for k, v in list(value.items())[:20]}
        if isinstance(value, list) and depth < 4:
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

    return [{
        "id": _text(f.get("_id")), "device_id": _text(f.get("device")),
        "code": _text(f.get("code")), "message": _message(f.get("message")),
        "detail": _redacted_detail(f.get("detail")),
        "timestamp": _text(f.get("timestamp")),
        "retries": _retries(f.get("retries")),
    } for f in faults]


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


async def onu_detail(db: AsyncSession, onu_id: int, user: User) -> dict:
    # Gerbang peran service cermin router manager (putaran 121).
    require_manager(user)
    onu = await _scoped_onu(db, onu_id, user)
    profile = None
    if onu.tr069_profile_id:
        p = await db.get(Tr069Profile, onu.tr069_profile_id)
        profile = _profile_out(p) if p else None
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
            # ID ACS melebihi lebar kolom (100) tidak disimpan,
            # pola _resolve_device_raw.
            if len(device_id) <= 100\
                    and onu.genieacs_device_id != device_id\
                    and await lock_acs_device(db, device_id)\
                    and await client.get_device(device_id) is not None\
                    and await _active_genieacs_holder(
                        db, device_id, onu.id) is None:
                result = await db.execute(
                    update(Onu).where(
                        Onu.id == onu.id,
                        Onu.serial_number == onu.serial_number,
                        Onu.config_method == snap_method,
                        Onu.genieacs_device_id.is_(None)
                        if snap_device_id is None
                        else Onu.genieacs_device_id == snap_device_id,
                        Onu.deleted_at.is_(None),
                    ).values(genieacs_device_id=device_id))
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
        r"^InternetGatewayDevice\.WANDevice\.\d+\.WANConnectionDevice\.\d+"
        r"\.WANPPPConnection\.\d+$"),
    "ip": re.compile(
        r"^InternetGatewayDevice\.WANDevice\.\d+\.WANConnectionDevice\.\d+"
        r"\.WANIPConnection\.\d+$"),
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
    r"^InternetGatewayDevice\.Services\.VoiceService\.\d+"
    r"\.VoiceProfile\.\d+\.Line\.\d+$")
_PORT_MAPPING_PATH_RE = re.compile(
    r"^InternetGatewayDevice\.WANDevice\.\d+\.WANConnectionDevice\.\d+"
    r"\.WAN(?:PPP|IP)Connection\.\d+\.PortMapping\.\d+$")
# Satu definisi dengan pertahanan worker di genieacs_service:
# validator enqueue dan worker tidak boleh menyimpang daftar tipe
# atau batas itemnya (putaran 104 D3).
_GENERIC_TYPES = acs.GENERIC_TYPES


def _valid_datetime(value: str) -> bool:
    try:
        datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return False
    return True


def _validate_set_params(payload: dict) -> None:
    """Validasi set-params saat enqueue, bukan sesudah job antre.

    Tanpa ini kunci field salah ketik diam-diam diabaikan worker,
    VLAN di luar 1-4094 dan int negatif baru gagal sebagai task
    device, base_path bebas bisa menunjuk keluar seksi WAN, dan
    payload kosong menjadi job yang pasti gagal. Semuanya kini 422
    di pintu masuk.
    """
    section = payload["section"]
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
        if base and not _WAN_BASE_RE[section].match(str(base)):
            raise ValidationAppError(
                "base_path must be a WAN "
                f"{'PPP' if section == 'ppp' else 'IP'} device instance")
    if section == "voice" and base and not _VOICE_BASE_RE.match(str(base)):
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
        if action not in ("add", "delete"):
            # Action asing sebelumnya diperlakukan sebagai add
            # diam-diam sampai worker (putaran 139).
            raise ValidationAppError("unknown port forward action")
        if action == "delete":
            path = str(fields.get("path") or "")
            if not _PORT_MAPPING_PATH_RE.match(path):
                raise ValidationAppError("invalid PortMapping path")
        else:
            # UI mengirim WAN terpilih sebagai fields.wan_path,
            # worker menerimanya sebagai cadangan base_path:
            # validator harus menilai base efektif yang sama,
            # bukan menolak setiap tambah port forward dari UI.
            effective_base = base or fields.get("wan_path")
            if not effective_base or not any(
                    _WAN_BASE_RE[s].match(str(effective_base))
                    for s in ("ppp", "ip")):
                raise ValidationAppError(
                    "base_path must be a WAN PPP or IP device instance")
    if section == "security_fh":
        action = str(fields.get("action") or "set_master")
        if action not in ("set_master", "add", "update", "delete"):
            raise ValidationAppError("unknown FiberHome ACL action")
        if action == "set_master" and _strict_bool(fields.get("acl_enable")) is None\
                and _strict_bool(fields.get("remote_access")) is None:
            raise ValidationAppError("acl_enable or remote_access must be boolean")
        if action in ("update", "delete"):
            index = _strict_int(fields.get("index"))
            if index is None or not 1 <= index <= 64:
                raise ValidationAppError("rule index must be a number 1-64")
        if action in ("add", "update"):
            protocol = str(fields.get("protocol") or "ALL").upper()
            if protocol not in acs.FH_ACL_PROTOCOLS:
                raise ValidationAppError(
                    "ACL protocol must be one of "
                    + ", ".join(acs.FH_ACL_PROTOCOLS))
            interface = str(fields.get("interface") or "WAN").upper()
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
            if key in _PORT_FIELDS:
                lo, hi = _PORT_FIELDS[key]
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
            if not 1 <= len(value.encode("utf-8")) <= 32:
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
            is_passphrase = 8 <= len(value.encode("utf-8")) <= 63\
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
        normalized = _validate_wan_mode_fields(effective)
        if normalized:
            # Payload job menyimpan bentuk kanonis, bukan teks mentah
            # operator (spasi tepi/nol di depan tidak sampai ACS).
            fields.update(normalized)


def _validate_wan_mode_fields(fields: dict) -> dict | None:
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
        # tidak bisa berpindah metode konfigurasi.
        try:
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
    vlan = _strict_int(fields.get("vlan")) or onu.wan_vlan
    await _reject_static_wan_ip_holder(db, onu, ip, vlan, lock=lock)


async def _reject_duplicate_static_generic(
        db: AsyncSession, onu: Onu, items, *,
        lock: bool = False) -> None:
    """Penjaga yang sama untuk jalur generic: item path
    WANIPConnection ExternalIPAddress/AddressingType/X_HW_VLAN
    adalah suntingan section ip yang sama lewat path mentah."""
    by_base: dict[str, dict] = {}
    for item in items or []:
        if not isinstance(item, dict):
            continue
        path = str(item.get("path") or "")
        if ".WANIPConnection." not in path:
            continue
        for suffix, key in (("ExternalIPAddress", "external_ip"),
                            ("AddressingType", "addressing_type"),
                            ("X_HW_VLAN", "vlan")):
            if path.endswith("." + suffix):
                base = path[:-(len(suffix) + 1)]
                by_base.setdefault(base, {})[key] = item.get("value")
    for fields in by_base.values():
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
    rows = (await db.execute(select(Vlan).where(
        or_(Vlan.olt_id == onu.olt_id, Vlan.olt_id.is_(None)),
        Vlan.vlan_id.in_(numbers),
    ))).scalars()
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
    vlan_row = await db.get(Vlan, onu.vlan_id)
    if vlan_row is None:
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
    if kind in ("factory-reset", "delete-device") \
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
            p = await db.get(Tr069Profile, profile_id)
            if p is None or not p.is_active:
                raise NotFoundError("TR-069 profile not found or inactive")
            # Pasangan kredensial pincang (profil lama sebelum
            # validasi pasangan): builder hanya mengirim klausa
            # validate bila keduanya ada, jadi push akan melaporkan
            # sukses tanpa autentikasi. Tolak 422 di pintu masuk
            # dengan jalan perbaikan yang jelas, bukan job sukses
            # palsu yang ONU-nya tidak bisa inform ke ACS ber-auth.
            if bool(getattr(p, "username", None)) != (
                    getattr(p, "password_enc", None) is not None):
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
            _validate_set_params(payload)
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
        await log_activity(
            db, action="onu.tr069_remove", entity_type="onu",
            entity_id=str(onu.id), success=result.success,
            user_id=job.created_by, job_id=job.id, olt_id=onu.olt_id,
            onu_id=onu.id, raw_command=result.raw_command,
            raw_output=result.raw_output)
        if not result.success:
            await db.commit()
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
        vlan_row = await db.get(Vlan, onu.vlan_id)
        internet_vlan = vlan_row.vlan_id if vlan_row else None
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
    except Exception:  # noqa: BLE001 - tanpa klien ACS penantian dilewati
        acs_client = None
    mgmt_ip = None
    if acs_client is not None:
        try:
            mgmt_ip = await _onu_mgmt_ip(db, onu)
        except Exception:  # noqa: BLE001 - IP manajemen hanya cadangan pencocokan
            mgmt_ip = None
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
    await log_activity(
        db, action="onu.tr069_push", entity_type="onu",
        entity_id=str(onu.id), success=result.success,
        user_id=job.created_by, job_id=job.id, olt_id=onu.olt_id,
        onu_id=onu.id, raw_command=result.raw_command,
        raw_output=result.raw_output)
    if not result.success:
        if registration is not None:
            registration.cancel()
        await db.commit()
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
    was_registered = onu.genieacs_device_id is not None
    if registered and len(device_id) <= 100:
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
            onu.genieacs_device_id = device_id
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
    return {"raw_command": result.raw_command, "message": message}


async def _open_fh_wan_default(client, device_id: str) -> str | None:
    """Buka akses WAN bawaan FiberHome sesudah pendaftaran pertama.

    Mengembalikan catatan hasil untuk pesan job, atau None bila
    device bukan FiberHome / bawaan sudah terbuka. Keadaan yang
    dituju sama dengan bawaan kartu Security: saklar utama ACL
    aktif dan satu aturan aktif ALL dari WAN (IP kosong = semua).
    """
    try:
        await client.refresh(device_id, acs.FH_ACL_BASE)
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
        has_open_wan = any(
            r.get("enable") and str(r.get("interface") or "").upper() == "WAN"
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
        return None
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
                    return device_id, raw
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
            if not found or found == device_id:
                return device_id, raw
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
    if not device_id:
        raise CommandRejectedError(
            f"ONU {onu.serial_number} is not yet registered in GenieACS; "
            "install a TR-069 profile and wait for the first inform")
    # ID ACS melebihi lebar kolom (100) tidak disimpan: menulisnya
    # meledakkan flush dan menggagalkan aksi yang sebenarnya sah;
    # pencarian berikutnya tetap menemukan device lewat serial.
    # ID terverifikasi yang berubah di-commit deterministik di sini:
    # jalur derive Detail ONU hanya commit bila field WAN turunan
    # berubah, jadi tanpa commit ini id baru hilang saat sesi baca
    # ditutup dan pencarian serial mahal berulang pada buka berikut.
    # Pada titik resolusi belum ada tulisan job lain yang tertunda,
    # dan menyimpan identitas terverifikasi tidak mengklaim aksi ACS
    # berikutnya berhasil.
    if len(device_id) <= 100 and onu.genieacs_device_id != device_id:
        # Simpan binding di bawah kunci device (269 C6) dan
        # verifikasi ulang keberadaannya: cleanup yang memegang
        # kunci bisa menghapus device ini sesudah verifikasi di
        # atas. Kunci tidak didapat = lewati penyimpanan (resolusi
        # berikutnya menyimpannya); device hilang = belum
        # terdaftar, sama seperti pencarian tidak menemukan.
        if await lock_acs_device(db, device_id):
            if await client.get_device(device_id) is None:
                raise CommandRejectedError(
                    f"ONU {onu.serial_number} is not yet registered in GenieACS; "
                    "install a TR-069 profile and wait for the first inform")
            if await _active_genieacs_holder(
                    db, device_id, onu.id) is not None:
                raise CommandRejectedError(
                    "The GenieACS device is already bound to another "
                    "active ONU; detach or delete the old ONU first")
            onu.genieacs_device_id = device_id
            await db.commit()
    return client, device_id, raw


async def _resolve_device(db: AsyncSession, onu: Onu) -> tuple[acs.GenieAcsClient, str]:
    client, device_id, _raw = await _resolve_device_raw(db, onu)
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
    if section in ("ppp", "ip", "port_forward"):
        base_path = payload.get("base_path")
        return base_path if isinstance(base_path, str) and base_path else None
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
    except Exception:
        return None
    derived = _derive_from_device(device)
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
    cands.sort(key=lambda e: e.get("connection_status") != "Connected")
    for e in cands:
        ip = _as_wan_ip(e.get("external_ip"))
        if ip:
            addressing = str(e.get("addressing_type") or "").lower()
            out = {"ip_address": ip}
            if addressing in ("dhcp", "static"):
                out["mgmt_ip_mode"] = addressing
            return out
    if cands and all(_wan_ip_proven_absent(e) for e in cands):
        # Semua koneksi manajemen terbukti terputus dan tidak
        # membawa IP: IP manajemen lama terbukti basi.
        # ConnectionRequestURL tidak dipakai sebagai cadangan di
        # sini: host-nya adalah alamat terakhir yang diketahui
        # ACS, persis nilai basi yang harus dikosongkan.
        return {"_mgmt_ip_proven_absent": True}
    for root in ("InternetGatewayDevice", "Device"):
        url = acs.tree_get(
            device, f"{root}.ManagementServer.ConnectionRequestURL")
        if url:
            host = str(url).split("://", 1)[-1].split("/")[0].split(":")[0]
            ip = _as_wan_ip(host)
            if ip:
                return {"ip_address": ip}
    return {}


def _derive_from_device(device) -> dict | None:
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
    def pick(entries):
        cands = [e for e in entries
                 if not _is_non_internet_wan(e.get("name"),
                                             e.get("service_list"))]
        # Enable belum terbaca (None) bukan nonaktif: pohon ACS yang
        # belum di-refresh tidak memuat nilainya. Hanya nilai False
        # eksplisit yang mengeluarkan koneksi dari pilihan.
        enabled = [e for e in cands
                   if e.get("enable") not in _WAN_FALSE_FORMS]
        if not enabled:
            return None
        return next((e for e in enabled
                     if e.get("connection_status") == "Connected"), enabled[0])

    def onu_mode_of(entry) -> str | None:
        # Mode ONU hanya terbaca dari ConnectionType yang dikenal
        # (IP_Routed/IP_Bridged/PPPoE_Bridged): tipe absen atau tak
        # dikenal berarti mode tidak terbaca (None), bukan routing
        # karangan — pohon ACS yang belum di-refresh tidak memuat
        # parameternya, dan menulis routing dari ketiadaan itu
        # menimpa mode bridging sah di DB.
        ctype = str(entry.get("connection_type") or "").lower()
        if "bridg" in ctype:
            return "bridging"
        if "rout" in ctype:
            return "routing"
        return None

    ppp = pick(summary.get("ppp") or [])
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
                "wan_ip_address": None,
                "_wan_ip_proven_absent": True,
                "wan_vlan": _as_vlan(ppp.get("vlan")),
                **mgmt,
            }
            if _wan_vlan_proven_absent(ppp):
                out["_wan_vlan_proven_absent"] = True
            return out
        wan_ip = _as_wan_ip(ppp.get("external_ip"))
        out = {
            "onu_mode": onu_mode,
            "wan_mode": "pppoe",
            "pppoe_username": _as_pppoe_username(ppp.get("username")),
            "pppoe_password": _as_pppoe_password(ppp.get("password")),
            "wan_ip_address": wan_ip,
            "wan_vlan": _as_vlan(ppp.get("vlan")),
            **mgmt,
        }
        if wan_ip is None and _wan_ip_proven_absent(ppp):
            out["_wan_ip_proven_absent"] = True
        if _wan_vlan_proven_absent(ppp):
            out["_wan_vlan_proven_absent"] = True
        return out
    ip = pick(summary.get("ip") or [])
    if ip:
        onu_mode = onu_mode_of(ip)
        addressing = str(ip.get("addressing_type") or "").lower()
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
        wan_ip = _as_wan_ip(ip.get("external_ip"))
        out = {
            "onu_mode": onu_mode,
            "wan_mode": wan_mode,
            "pppoe_username": None,
            # Bridging terbukti mengosongkan IP WAN lama seperti
            # cabang PPP (koneksi bridged tidak memegang IP WAN
            # ONU ini); mode lain hanya pada status akhir
            # terputus tanpa IP terbaca (215 D2).
            "wan_ip_address": None if wan_mode == "bridging" else wan_ip,
            "wan_vlan": _as_vlan(ip.get("vlan")),
            **mgmt,
        }
        if wan_mode == "bridging" or (
                wan_ip is None and _wan_ip_proven_absent(ip)):
            out["_wan_ip_proven_absent"] = True
        if _wan_vlan_proven_absent(ip):
            out["_wan_vlan_proven_absent"] = True
        return out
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
    if len(_DERIVE_CACHE) > 256:
        now_mono = _time.monotonic()
        expired = [k for k, (ts, _d, _v) in _DERIVE_CACHE.items()
                   if now_mono - ts >= _DERIVE_TTL_S]
        for k in expired:
            del _DERIVE_CACHE[k]
    _DERIVE_CACHE[onu_id] = (_time.monotonic(), device_id, stored)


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
    for field in ("onu_mode", "wan_mode", "pppoe_username",
                  "wan_ip_address", "wan_vlan",
                  "ip_address", "mgmt_ip_mode"):
        value = derived.get(field)
        if value and getattr(onu, field, None) != value:
            setattr(onu, field, value)
            changed = True
    # IP terbukti absen dikosongkan (putaran 215 D2): penanda
    # hanya lahir dari bukti perangkat (bridging terbukti atau
    # status akhir terputus tanpa IP), bukan dari pohon sebagian,
    # jadi pengosongan ini tidak mengarang ketiadaan. IP basi
    # yang bertahan menautkan operator ke alamat yang bisa sudah
    # milik pelanggan lain.
    if derived.get("_wan_ip_proven_absent")\
            and not derived.get("wan_ip_address")\
            and getattr(onu, "wan_ip_address", None) is not None:
        onu.wan_ip_address = None
        changed = True
    if derived.get("_mgmt_ip_proven_absent")\
            and not derived.get("ip_address")\
            and getattr(onu, "ip_address", None) is not None:
        onu.ip_address = None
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
            onu = await db.get(Onu, onu_id)
            if onu is not None and onu.deleted_at is None:
                return await derive_wan_modes(db, onu)
    except Exception:
        pass
    return await derive_wan_modes(fallback_db, fallback_onu)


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
    derive_task = asyncio.ensure_future(
        _derive_own_session(onu.id, db, onu))
    done, _pending = await asyncio.wait({derive_task}, timeout=_DERIVE_WAIT_S)
    if not done:
        _logging.getLogger("nexfiber.tr069").info(
            "derive WAN ONU %s melewati batas tunggu %.1fs; "
            "diteruskan di latar belakang", onu.id, _DERIVE_WAIT_S)
        task = asyncio.ensure_future(
            _derive_finish_background(onu.id, device_id, serial,
                                      derive_task))
        _DERIVE_TASKS[onu.id] = task
        task.add_done_callback(lambda _t: _DERIVE_TASKS.pop(onu.id, None))
        return stale, True
    try:
        derived = derive_task.result()
    except Exception:
        return stale, False
    # Jalur sinkron: baris bisa diganti replace (sesi lain) selagi
    # derive berjalan; muat ulang identitas sebelum hasil dipakai
    # pemanggil untuk menulis kolom WAN/kredensial.
    refresh = getattr(db, "refresh", None)
    if refresh is not None:
        try:
            await refresh(onu, ["serial_number", "genieacs_device_id",
                                "deleted_at"])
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
    except Exception:
        pass
    if getattr(onu, "deleted_at", None) is not None\
            or getattr(onu, "serial_number", None) != serial\
            or (device_id is not None
                and getattr(onu, "genieacs_device_id", None) != device_id):
        return None, False
    _store_derive_cache(onu.id, device_id, derived)
    return derived, False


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


_NON_INTERNET_NAME_MARKERS = ("TR069", "TR-069", "MGMT", "MANAGEMENT",
                              "VOIP", "IPTV")


def _is_non_internet_wan(name=None, service_list=None) -> bool:
    """Klasifikasi tunggal koneksi WAN bukan-internet.

    Daftar layanan device (X_HW_SERVICELIST) menentukan bila ada:
    koneksi bukan internet bila daftarnya tidak memuat INTERNET,
    jadi TR069/VOIP/IPTV murni tersaring sedangkan gabungan yang
    memuat INTERNET tetap kandidat internet. Daftar layanan kosong
    atau belum terbaca jatuh ke pola nama (substring huruf besar),
    yang mempertahankan perilaku lama untuk manajemen murni.
    Dipakai derive_wan_modes, _wan_instance, _disable_other_wan,
    dan jalur bridging supaya klasifikasinya tidak menyimpang.
    """
    tokens: set[str] = set()
    if isinstance(service_list, str):
        tokens = {t for t in re.split(r"[^A-Z0-9]+", service_list.upper()) if t}
    elif isinstance(service_list, (list, tuple, set, frozenset)):
        for item in service_list:
            tokens.update(t for t in re.split(r"[^A-Z0-9]+", str(item).upper())
                          if t)
    if tokens:
        return "INTERNET" not in tokens
    text = str(name or "").upper()
    return any(marker in text for marker in _NON_INTERNET_NAME_MARKERS)


def _wan_node_is_non_internet(node) -> bool:
    """Klasifikasi bukan-internet untuk node mentah pohon ACS."""
    return _is_non_internet_wan(acs._val(node, "Name"),
                                acs._val(node, "X_HW_SERVICELIST"))


_WAN_FALSE_FORMS = (False, 0, "0", "false", "False")


def _pick_internet_wan_entry(entries):
    """Koneksi internet terpilih dari entri mentah find_wan_instances.

    Satu definisi pemilihan untuk jalur tulis dan derive
    (putaran 107 D4): utamakan enabled+Connected, lalu enabled
    (Enable belum terbaca bukan nonaktif, semantik derive), lalu
    entri internet pertama bila semuanya nonaktif eksplisit — jalur
    tulis mengaktifkannya, derive tetap menahan diri lewat pick
    ringkasannya sendiri. Memilih entri pertama tanpa menilai
    Enable/ConnectionStatus membuat tulis mengenai koneksi basi
    selagi koneksi aktif lain tetap enabled, lalu derive membaca
    mode lama kembali.
    """
    cands = [e for e in entries if not _wan_node_is_non_internet(e["node"])]
    if not cands:
        return None
    enabled = [e for e in cands
               if acs._val(e["node"], "Enable") not in _WAN_FALSE_FORMS]
    if enabled:
        return next((e for e in enabled
                     if acs._val(e["node"], "ConnectionStatus") == "Connected"),
                    enabled[0])
    return cands[0]


async def _wan_instance(client, device_id: str, kind: str):
    """Instance WAN internet device; buat baru bila belum ada.

    Koneksi bukan-internet (manajemen, VOIP, IPTV) tidak pernah
    dipilih: mengubah koneksi manajemen memutus kendali ACS atas
    ONU ini, mengubah koneksi suara/gambar merusak layanan itu.
    """
    device = await client.get_device(device_id)
    wan = acs.find_wan_instances(device or {})
    picked = _pick_internet_wan_entry(wan[kind])
    if picked is not None:
        return picked["path"], False
    parent = ("InternetGatewayDevice.WANDevice.1.WANConnectionDevice.1."
              + ("WANPPPConnection" if kind == "ppp" else "WANIPConnection"))
    add_state = await acs.add_object_guarded(client, device_id, parent)
    if add_state != "sent":
        # addObject terantre/pending bukan penyelesaian: task itu
        # hanya membuat koneksi kosong saat inform berikutnya,
        # field mode (kredensial, ConnectionType, VLAN) tidak
        # pernah terkirim. Job wajib di-retry supaya sesudah
        # inform retry menemukan koneksi baru itu dan mengisinya;
        # penjaga pending di add_object_guarded mencegah retry
        # mengantrekan addObject kedua (putaran 74).
        raise _WanQueued()
    device = await client.get_device(device_id)
    entries = acs.find_wan_instances(device or {})[kind]
    fresh = [e for e in entries if not _wan_node_is_non_internet(e["node"])]
    if not fresh:
        raise acs.new_instance_unread_error(
            "New WAN connection was not read from the device")
    return fresh[-1]["path"], True


class _WanQueued(Exception):
    """addObject koneksi WAN terantre/pending di ACS: job di-retry
    worker (failed_transient) supaya field mode diisi sesudah
    koneksi baru benar-benar ada, bukan selesai sebagai terantre."""


async def _disable_other_wan(client, device_id: str, keep_kind: str,
                             keep_path: str | None = None) -> dict:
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
    tidak pernah disentuh.
    """
    device = await client.get_device(device_id)
    wan = acs.find_wan_instances(device or {})
    sent: list[str] = []
    failed: list[str] = []
    failed_transient: list[str] = []
    queued: list[str] = []
    for kind in ("ppp", "ip"):
        for entry in wan[kind]:
            if kind == keep_kind and entry["path"] == keep_path:
                continue
            if _wan_node_is_non_internet(entry["node"]):
                continue
            if acs._val(entry["node"], "Enable") in _WAN_FALSE_FORMS:
                continue
            edit_fn = acs.edit_ip_params if kind == "ip" else acs.edit_ppp_params
            res = await edit_fn(client, device_id, {"enable": False}, entry["path"])
            sent.extend(res.get("sent") or [])
            failed.extend(res.get("failed") or [])
            failed_transient.extend(res.get("failed_transient") or [])
            queued.extend(res.get("queued") or [])
    return {"sent": sent, "failed": failed,
            "failed_transient": failed_transient, "queued": queued}


async def _run_wan_mode(db: AsyncSession, onu: Onu, client,
                        device_id: str, fields: dict) -> dict:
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
    normalized = _validate_wan_mode_fields(fields)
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
            collect(await _disable_other_wan(client, device_id, "ppp"))
            if not failed and not failed_transient and not queued:
                onu.onu_mode = "routing"
                onu.wan_mode = "webpage"
                onu.pppoe_username = None
                onu.pppoe_password_enc = None
                await db.commit()
            return {"sent": sent, "failed": failed,
                    "failed_transient": failed_transient, "queued": queued}

        if onu_mode == "bridging":
            device = await client.get_device(device_id)
            wan = acs.find_wan_instances(device or {})
            picked = _pick_internet_wan_entry(wan["ppp"])
            if picked is not None:
                base = picked["path"]
                edit = {"connection_type": "PPPoE_Bridged", "enable": True}
                if vlan is not None:
                    edit["vlan"] = vlan
                collect(await acs.edit_ppp_params(client, device_id, edit, base))
                collect(await _disable_other_wan(
                    client, device_id, "ppp", keep_path=base))
            else:
                base, _ = await _wan_instance(client, device_id, "ip")
                edit = {"connection_type": "IP_Bridged", "enable": True}
                if vlan is not None:
                    edit["vlan"] = vlan
                collect(await acs.edit_ip_params(client, device_id, edit, base))
                collect(await _disable_other_wan(
                    client, device_id, "ip", keep_path=base))
            if not failed and not failed_transient and not queued:
                onu.onu_mode = "bridging"
                onu.wan_mode = "bridging"
                onu.pppoe_username = None
                onu.pppoe_password_enc = None
                if vlan is not None:
                    onu.wan_vlan = vlan
                await db.commit()
            return {"sent": sent, "failed": failed,
                    "failed_transient": failed_transient, "queued": queued}

        if wan_mode == "pppoe":
            base, _ = await _wan_instance(client, device_id, "ppp")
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
                client, device_id, "ppp", keep_path=base))
            if not failed and not failed_transient and not queued:
                onu.onu_mode = "routing"
                onu.wan_mode = "pppoe"
                onu.pppoe_username = fields.get("pppoe_username")
                if fields.get("pppoe_password"):
                    from app.core.security import encrypt_secret
                    onu.pppoe_password_enc = encrypt_secret(
                        str(fields["pppoe_password"]))
                if vlan is not None:
                    onu.wan_vlan = vlan
                await db.commit()
            return {"sent": sent, "failed": failed,
                    "failed_transient": failed_transient, "queued": queued}

        # dhcp / static pada koneksi IP internet.
        base, _ = await _wan_instance(client, device_id, "ip")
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
                edit["dns"] = fields["dns"]
        collect(await acs.edit_ip_params(client, device_id, edit, base))
        collect(await _disable_other_wan(
            client, device_id, "ip", keep_path=base))
        if not failed and not failed_transient and not queued:
            onu.onu_mode = "routing"
            onu.wan_mode = wan_mode
            onu.pppoe_username = None
            onu.pppoe_password_enc = None
            if wan_mode == "static":
                onu.wan_ip_address = fields.get("wan_ip")
            if vlan is not None:
                onu.wan_vlan = vlan
            await db.commit()
        return {"sent": sent, "failed": failed,
                    "failed_transient": failed_transient, "queued": queued}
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

    try:
        await enqueue(db, "tr069_delete_device", olt_id=olt_id,
                      onu_id=None,
                      payload={"cleanup_device_id": device_id,
                               "cleanup_onu_id": onu_id},
                      created_by=created_by)
    except ConflictError:
        # Indeks anti-numpuk per ONU tidak lagi menjadi sumber
        # konflik jalur ini; konflik yang tersisa (mis. OLT
        # berubah di tengah transaksi pemanggil) dicatat supaya
        # device yang gagal terantre tidak hilang diam-diam.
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

    try:
        await enqueue_acs_cleanups(
            db, olt_id=olt_id, cleanups=pairs, created_by=created_by)
    except ConflictError:
        import logging as _logging

        _logging.getLogger("nexfiber.tr069").warning(
            "cleanup massal %d device ACS (OLT %s) gagal terantre "
            "karena konflik; device bisa tertinggal di GenieACS",
            len(pairs), olt_id)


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
        onu = await db.get(Onu, cleanup_onu_id) if cleanup_onu_id else None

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
            return await db.get(Onu, live_id)

        live_onu = await _live_onu_using_device()
        if live_onu is not None:
            message = ("Device is in use again by a live ONU; "
                       "cleanup skipped.")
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
                await _record_acs(db, job, live_onu,
                                  "onu.tr069_delete_device", True, message)
                return {"message": message, "queued": False}
            await client.delete_device(cleanup_device_id)
            message = f"Device {cleanup_device_id} deleted from GenieACS."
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
        if not device_id:
            onu.genieacs_device_id = None
            message = "Device no longer exists in GenieACS."
            await _record_acs(db, job, onu, "onu.tr069_delete_device",
                              True, message)
            return {"message": message, "queued": False}
    else:
        client, device_id = await _resolve_device(db, onu)
    if kind in ("tr069_reboot", "tr069_factory_reset", "tr069_refresh",
                "tr069_set_params") and onu.config_method != "tr069":
        # Pemeriksaan ulang di worker: profil bisa dilepas sesudah
        # job terantre; menerapkan aksi ACS ke ONU yang sudah kembali
        # OMCI mengubah perangkat di luar kendali aplikasi.
        # delete-device dikecualikan sebagai pembersihan.
        raise ValidationAppError(
            "ONU no longer uses TR-069 from the application; ACS action cancelled")
    queued = False
    try:
        if kind == "tr069_reboot":
            queued = await client.reboot(device_id)
            if queued:
                # Task baru terantre di ACS (HTTP 202): perangkat
                # belum menerima perintah, status ONU tidak ditulis.
                message = ("Reboot command queued in ACS; waiting for the "
                           "next inform from the ONU.")
            else:
                message = "Reboot command sent via TR-069."
                _mark_acs_offline(db, onu, "reboot")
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
            await client.delete_device(device_id)
            onu.genieacs_device_id = None
            message = f"Device {device_id} deleted from GenieACS."
        elif kind == "tr069_set_params":
            payload = _job_payload(job)
            section = payload.get("section")
            fields = payload.get("fields")
            if fields is None:
                fields = {}
            if not isinstance(fields, dict):
                raise ValidationAppError("fields must be an object")
            if section == "ppp":
                base = payload.get("base_path")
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
                res = await acs.edit_ip_params(client, device_id, fields, base)
            elif section == "generic":
                items = payload.get("items")
                if items is None:
                    items = []
                if not isinstance(items, list):
                    raise ValidationAppError("items must be a list")
                await _reject_duplicate_static_generic(
                    db, onu, items, lock=True)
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
                res = await _run_wan_mode(db, onu, client, device_id, fields)
            elif section == "security_fh":
                # Snapshot aturan ACL lama dipersist ke payload job
                # sebelum addObject meresetnya di firmware, supaya
                # retry job memulihkan isi asli, bukan membaca
                # instance yang sudah kosong.
                async def _store_fh_snapshot(snapshot):
                    job.payload = {
                        **payload,
                        "fh_acl_snapshot": [[i, f] for i, f in snapshot],
                    }
                    await db.commit()

                res = await acs.edit_fh_acl(
                    client, device_id, fields,
                    saved_snapshot=payload.get("fh_acl_snapshot"),
                    snapshot_store=_store_fh_snapshot)
            elif section == "port_forward":
                action = str(fields.get("action") or "add")
                if action == "delete":
                    res = await acs.delete_port_mapping(
                        client, device_id, str(fields.get("path") or ""))
                else:
                    wan_base = payload.get("base_path") or str(fields.get("wan_path") or "")
                    if not wan_base:
                        raise ValidationAppError("WAN base_path is required for port forward")
                    res = await acs.add_port_mapping(
                        client, device_id, wan_base, fields)
            else:
                raise ValidationAppError(f"Unknown section: {section}")
            # Sesudah perubahan diterima ACS, muat ulang subtree kartu
            # ini supaya panel menampilkan nilai perangkat terbaru.
            refresh_path = _section_refresh_path(section, payload)
            if refresh_path and (res["sent"] or res.get("queued")):
                try:
                    await client.refresh(device_id, refresh_path)
                except acs.AcsError:
                    pass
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
                message = (
                    f"Transient send failure: {', '.join(failed_transient)}"
                    + (f"; permanently rejected: {', '.join(failed)}" if failed else "")
                    + "; the job will be retried")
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
            parts = []
            if sent:
                parts.append(f"sent ({', '.join(sent)})")
            if queued_fields:
                parts.append(f"queued in ACS waiting for the next inform "
                             f"({', '.join(queued_fields)})")
            message = "TR-069 changes " + "; ".join(parts) + "."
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
            raise CommandRejectedError(exc.message) from exc
        raise
    await _record_acs(db, job, onu, f"onu.{kind}", True, message)
    return {"message": message, "device_id": device_id, "queued": queued}
