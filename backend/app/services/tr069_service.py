"""Fitur TR-069: profil ACS, status GenieACS, detail per ONU, dan
eksekusi job (dorong profil via CLI OLT + aksi ACS via NBI).

Aturan Nexfiber tetap berlaku: aksi perangkat adalah job (tanpa
optimistic UI), ONU di luar scope menjawab 404, kredensial tidak
pernah keluar di respons/log, dan kegagalan ACS dilaporkan jujur.
"""

from __future__ import annotations

import asyncio
import ipaddress
import re
import time
from datetime import UTC, datetime, timedelta

from sqlalchemy import String, cast, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from app.core.config import settings as app_settings
from app.core.exceptions import (
    CommandRejectedError,
    ConflictError,
    DriverError,
    ForbiddenError,
    NotFoundError,
    ValidationAppError,
)
from app.core.ipv4 import (
    StaticIpv4Error,
    normalize_ipv4,
    normalize_netmask,
    normalize_static_ipv4,
)
from app.core.payload_int import job_payload as _job_payload
from app.core.payload_int import payload_int as _payload_int
from app.core.payload_int import payload_int_or_default as _payload_int_or_default
from app.core.pagination import require_limit
from app.core.payload_int import strict_int as _strict_int
from app.core.rbac import scope_olt_ids
from app.core.security import decrypt_credential, decrypt_secret, encrypt_secret
from app.drivers.base import OltDriver
from app.drivers.errors import result_error
from app.models.job import Job
from app.models.olt import PonPort
from app.models.onu import Onu
from app.models.setting import Setting
from app.models.tr069 import Tr069Profile
from app.models.user import User
from app.repositories import onu_repo
from app.repositories.activity_log_repo import log_activity
from app.services import genieacs_service as acs
from app.services.job_service import enqueue

SETTING_KEY = "tr069"
DEFAULTS = {"enabled": True, "nbi_url": acs.DEFAULT_NBI_URL,
            "cwmp_url": acs.DEFAULT_CWMP_URL}


def _validate_service_url(value: object, label: str) -> None:
    """URL layanan TR-069 wajib bisa dipakai klien HTTP sungguhan.

    Pemeriksaan awalan skema saja meloloskan port di luar rentang
    (mis. :99999) dan host kosong: nilai itu tersimpan lalu setiap
    panggilan NBI meledak InvalidURL. Tolak di pintu simpan (422):
    skema http/https, host terisi, port sah bila ditulis, tanpa
    kredensial tertanam (URL ini tampil di respons pengaturan)."""
    from urllib.parse import urlsplit

    url = str(value or "")
    try:
        parsed = urlsplit(url)
        port = parsed.port  # ValueError bila port di luar 0..65535
    except ValueError:
        raise ValidationAppError(
            f"URL {label} tidak valid: port di luar rentang") from None
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValidationAppError(
            f"URL {label} harus http:// atau https:// dengan host terisi")
    if parsed.username or parsed.password:
        raise ValidationAppError(
            f"URL {label} tidak boleh memuat kredensial tertanam")
    if port is not None and not (1 <= port <= 65535):
        raise ValidationAppError(
            f"URL {label} tidak valid: port di luar rentang")


async def get_settings(db: AsyncSession) -> dict:
    row = await db.get(Setting, SETTING_KEY)
    value = dict(DEFAULTS)
    if row is not None and isinstance(row.value, dict):
        value.update({k: v for k, v in row.value.items() if k in DEFAULTS})
    return value


async def update_settings(db: AsyncSession, body: dict, user: User) -> dict:
    current = await get_settings(db)
    for key in ("enabled", "nbi_url", "cwmp_url"):
        if key in body and body[key] is not None:
            current[key] = body[key]
    _validate_service_url(current["nbi_url"], "NBI")
    _validate_service_url(current["cwmp_url"], "CWMP")
    row = await db.get(Setting, SETTING_KEY)
    if row is None:
        db.add(Setting(key=SETTING_KEY, value=current,
                       description="TR-069 GenieACS", updated_by=user.id))
    else:
        row.value = current
        row.updated_by = user.id
    await db.commit()
    return current


async def _client(db: AsyncSession) -> acs.GenieAcsClient:
    cfg = await get_settings(db)
    if not cfg["enabled"]:
        raise ForbiddenError("Fitur TR-069 dinonaktifkan di pengaturan")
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


async def list_profiles(db: AsyncSession) -> list[dict]:
    rows = (await db.execute(
        select(Tr069Profile).order_by(
            Tr069Profile.is_default.desc(), Tr069Profile.name))).scalars().all()
    return [_profile_out(p) for p in rows]


async def _clear_default(db: AsyncSession, keep_id: int | None) -> None:
    stmt = update(Tr069Profile).values(is_default=False)
    if keep_id is not None:
        stmt = stmt.where(Tr069Profile.id != keep_id)
    await db.execute(stmt)


def _acs_token(value: str, label: str) -> str:
    """Token tunggal perintah tr069-mgmt (cermin _validate_acs_token
    driver): URL/username/password ACS masuk perintah CLI apa adanya,
    jadi nilai ber-spasi, berkarakter kontrol, atau ber-'?' harus
    ditolak 422 saat profil disimpan, bukan baru gagal sebagai job
    push di worker sesudah profil terlanjur tersimpan."""
    value = value.strip()
    if not value or len(value) > 255 or any(
            c.isspace() or ord(c) < 32 or ord(c) == 127
            for c in value) or "?" in value:
        raise ValidationAppError(
            f"{label} tidak valid: tanpa spasi, karakter kontrol, "
            "atau tanda tanya")
    return value


def _apply_profile_fields(p: Tr069Profile, body: dict, *, partial: bool) -> None:
    if not partial or "name" in body:
        name = str(body.get("name") or "").strip()
        if not name:
            raise ValidationAppError("Nama profil wajib diisi")
        p.name = name
    if not partial or "acs_url" in body:
        url = str(body.get("acs_url") or "").strip()
        if not url.startswith(("http://", "https://")):
            raise ValidationAppError("URL ACS harus http(s) tanpa spasi")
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
        p.username = _acs_token(str(raw_user), "Username ACS") \
            if raw_user and str(raw_user).strip() else None
    if body.get("password"):
        p.password_enc = encrypt_secret(
            _acs_token(str(body["password"]), "Password ACS"))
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
            "Username dan kata sandi ACS harus berpasangan: isi "
            "keduanya atau kosongkan keduanya")
    # int() polos menerima bool (True menjadi 1) dan memotong float
    # pecahan diam-diam (2.9 menjadi 2), atau meledak ValueError
    # 500 untuk teks non-angka pada jalur dict mentah (impor).
    # strict_int menolak bool/float dan menjawab ValidationAppError
    # 422 yang jujur (putaran 51).
    if not partial or "periodic_inform_interval" in body:
        raw_interval = body.get("periodic_inform_interval")
        interval = 300 if raw_interval is None else _strict_int(raw_interval)
        if interval is None or not 30 <= interval <= 86400:
            raise ValidationAppError("Interval inform berkala harus 30..86400 detik")
        p.periodic_inform_interval = interval
    if not partial or "mgmt_vlan" in body:
        vlan = body.get("mgmt_vlan")
        vlan_int = _strict_int(vlan) if vlan is not None else None
        if vlan is not None and (vlan_int is None or not 1 <= vlan_int <= 4094):
            raise ValidationAppError("VLAN manajemen harus 1..4094")
        p.mgmt_vlan = vlan_int
    if not partial or "mgmt_priority" in body:
        raw_pri = body.get("mgmt_priority")
        pri = 2 if raw_pri is None else _strict_int(raw_pri)
        if pri is None or not 0 <= pri <= 7:
            raise ValidationAppError("Prioritas VLAN harus 0..7")
        p.mgmt_priority = pri
    if not partial or "vlan_mode" in body:
        mode = str(body.get("vlan_mode") or "management")
        if mode not in ("management", "internet"):
            raise ValidationAppError("Mode VLAN harus management atau internet")
        p.vlan_mode = mode
    if p.vlan_mode == "management" and p.mgmt_vlan is None and body.get("require_vlan"):
        raise ValidationAppError("Mode management butuh VLAN manajemen")
    if not partial or "is_active" in body:
        p.is_active = bool(body.get("is_active", True))
    if not partial or "description" in body:
        p.description = (str(body["description"]).strip() or None) if body.get("description") else None


async def create_profile(db: AsyncSession, body: dict, user: User) -> dict:
    p = Tr069Profile()
    _apply_profile_fields(p, body, partial=False)
    p.is_default = bool(body.get("is_default"))
    # Indeks unik parsial satu-default: default lama dibersihkan
    # SEBELUM flush insert, kalau tidak INSERT kedua is_default=True
    # melanggar indeks dan menjawab 409 generik (pola VoIP
    # network_master_service, putaran 25).
    if p.is_default:
        await _clear_default(db, None)
    db.add(p)
    await db.flush()
    await log_activity(db, action="tr069.profile_create", entity_type="tr069_profile",
                       entity_id=str(p.id), success=True, user_id=user.id)
    await db.commit()
    return _profile_out(p)


async def update_profile(db: AsyncSession, profile_id: int, body: dict,
                         user: User) -> dict:
    p = await db.get(Tr069Profile, profile_id)
    if p is None:
        raise NotFoundError(f"Profil TR-069 {profile_id} tidak ditemukan")
    _apply_profile_fields(p, body, partial=True)
    if body.get("is_default") is True:
        await _clear_default(db, p.id)
        p.is_default = True
    elif body.get("is_default") is False:
        p.is_default = False
    await log_activity(db, action="tr069.profile_update", entity_type="tr069_profile",
                       entity_id=str(p.id), success=True, user_id=user.id)
    await db.commit()
    return _profile_out(p)


async def delete_profile(db: AsyncSession, profile_id: int, user: User) -> None:
    p = await db.get(Tr069Profile, profile_id)
    if p is None:
        raise NotFoundError(f"Profil TR-069 {profile_id} tidak ditemukan")
    in_use = await db.scalar(
        select(Onu.id).where(Onu.tr069_profile_id == profile_id,
                             Onu.deleted_at.is_(None)).limit(1))
    if in_use is not None:
        raise ConflictError(
            "Profil masih dipakai ONU aktif; lepas dulu dari ONU tersebut")
    await db.delete(p)
    await log_activity(db, action="tr069.profile_delete", entity_type="tr069_profile",
                       entity_id=str(profile_id), success=True, user_id=user.id)
    await db.commit()


# ---------------------------------------------------------------- status

async def _match_devices(db: AsyncSession, user: User,
                         devices: list[dict]) -> dict[str, Onu]:
    """Cocokkan nomor seri ACS ke ONU dalam scope pengguna.

    Mengembalikan peta serial-terbaca (huruf besar, termasuk bentuk
    alt) ke ONU. Device ACS yang ONU-nya di luar scope tidak masuk
    peta, jadi pemanggil non-Superadmin tidak pernah melihatnya.
    """
    scope = scope_olt_ids(user)
    serials = {}
    ip_to_serial: dict[str, str] = {}
    for d in devices:
        # Identitas serial satu definisi dengan device_identity
        # (kedua akar model data), bukan bacaan IGD terpisah di sini.
        _device_id, serial = acs.device_identity(d)
        if serial:
            serials[str(serial).upper()] = d
            # Cadangan IP manajemen (keputusan 2026-12-05): serial
            # pabrik sebagian ONT tidak berhubungan dengan serial
            # GPON, jadi host ConnectionRequestURL yang persis IP
            # manajemen ONU ikut menjadi bukti kecocokan.
            for root in ("InternetGatewayDevice", "Device"):
                url = acs.tree_get(
                    d, f"{root}.ManagementServer.ConnectionRequestURL")
                if url:
                    host = (str(url).split("://", 1)[-1]
                            .split("/")[0].split(":")[0])
                    if host:
                        ip_to_serial[host] = str(serial).upper()
                    break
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
            cond = or_(cond, cast(Onu.ip_address, String).in_(
                set(ip_to_serial)))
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
            onu_ip = str(onu.ip_address) if onu.ip_address else ""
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
    cfg = await get_settings(db)
    client = acs.GenieAcsClient(str(cfg["nbi_url"]))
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
                last = d.get("_lastInform")
                if last:
                    try:
                        ts = datetime.fromisoformat(str(last).replace("Z", "+00:00"))
                        if ts > cutoff:
                            online_24h += 1
                    except ValueError:
                        pass
            # Plafon 200 lama membuat hitungan di atas 200 tampil
            # tidak jujur; faults per device kecil, 5000 menutup
            # armada saat ini dengan longgar (putaran 25).
            faults = await client.faults(5000)
            if allowed is not None:
                faults = [f for f in faults
                          if str(f.get("device") or "") in allowed]
            faults_count = len(faults)
        except acs.AcsError:
            health["nbi_ok"] = False
    count_stmt = select(func.count(Onu.id)).where(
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


async def list_devices(db: AsyncSession, user: User) -> list[dict]:
    client = await _client(db)
    devices = await client.list_devices()
    matched = await _match_devices(db, user, devices)
    # Non-Superadmin hanya melihat device yang cocok ke ONU dalam
    # scope-nya (putaran 28): device tenant lain dan device tak
    # dikenal tidak bocor nomor seri dan device id-nya.
    scoped = scope_olt_ids(user) is not None
    out = []
    for d in devices:
        # Saring scope dari identitas dulu (putaran 57): ringkasan
        # penuh hanya dibangun untuk device yang benar-benar tampil,
        # bukan untuk device tenant lain yang akan dibuang.
        _device_id, serial_raw = acs.device_identity(d)
        serial = str(serial_raw or "").upper()
        onu = matched.get(serial)
        if scoped and onu is None:
            continue
        summary = acs.device_summary(d)
        out.append({
            "device_id": summary["device_id"],
            "serial_number": summary["serial_number"],
            "manufacturer": summary["manufacturer"],
            "model": summary["model"] or summary["product_class"],
            "software_version": summary["software_version"],
            "last_inform": summary["last_inform"],
            "optical_power": summary["optical_power"],
            "onu_id": onu.id if onu else None,
            "onu_name": onu.name if onu else None,
            "config_method": onu.config_method if onu else None,
        })
    out.sort(key=lambda r: (r["onu_id"] is None, str(r["serial_number"] or "")))
    return out


async def list_faults(db: AsyncSession, user: User,
                      limit: int = 50) -> list[dict]:
    # Cermin router GET /api/settings/tr069/faults (limit 1..200)
    # sebelum klien ACS dibuat: limit negatif sebelumnya memotong
    # daftar ter-scope dari ujung yang salah ([: -1] membuang fault
    # terakhir) dan limit 0 menjawab daftar kosong diam-diam,
    # sedangkan jalur Superadmin meneruskannya ke cache faults
    # GenieACS yang memotong dengan cara yang sama.
    limit = require_limit(limit, limit_max=200)
    client = await _client(db)
    if scope_olt_ids(user) is None:
        faults = await client.faults(limit)
    else:
        # Saring ke device dalam scope sesudah ambil lebih banyak,
        # supaya halaman tidak kosong hanya karena fault teratas
        # milik tenant lain.
        devices = await client.list_devices()
        allowed = await _scoped_device_ids(db, user, devices) or set()
        faults = [f for f in await client.faults(1000)
                  if str(f.get("device") or "") in allowed][:limit]
    return [{
        "id": f.get("_id"), "device_id": f.get("device"),
        "code": f.get("code"), "message": f.get("message"),
        "detail": f.get("detail"), "timestamp": f.get("timestamp"),
        "retries": f.get("retries"),
    } for f in faults]


# ---------------------------------------------------------------- per ONU

async def _scoped_onu(db: AsyncSession, onu_id: int, user: User) -> Onu:
    # Satu query ter-scope (putaran 57): pasangan get_serial_by_id +
    # get_active lama membayar dua round trip per permintaan detail
    # dan aksi TR-069 untuk baris yang sama.
    onu = await onu_repo.get_scoped_onu(db, onu_id, scope_olt_ids(user))
    if onu is None:
        raise NotFoundError(f"ONU {onu_id} tidak ditemukan")
    return onu


async def onu_detail(db: AsyncSession, onu_id: int, user: User) -> dict:
    onu = await _scoped_onu(db, onu_id, user)
    profile = None
    if onu.tr069_profile_id:
        p = await db.get(Tr069Profile, onu.tr069_profile_id)
        profile = _profile_out(p) if p else None
    device = None
    acs_error = None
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
        device_id, raw = await _verified_device(
            client, onu, mgmt_ip, budget_s=8.0,
            allow_stale_refresh=False)
        if device_id and raw:
            device = acs.device_summary(raw)
            # Id terverifikasi disimpan (putaran 72 E), sama
            # seperti jalur derive Detail ONU yang sudah
            # memersist id hasil resolusinya: tanpa ini tiap buka
            # panel mengulang pencarian device penuh karena id
            # hasil pencarian panel dibuang. UPDATE bersyarat
            # serial yang sama dengan yang diverifikasi: replace
            # yang commit di tengah resolusi mengganti serial dan
            # mengosongkan id, dan tulisan panel tidak boleh
            # menghidupkan id perangkat lama pada baris berserial
            # baru. ID ACS melebihi lebar kolom (100) tidak
            # disimpan, pola _resolve_device_raw.
            if len(device_id) <= 100 \
                    and onu.genieacs_device_id != device_id:
                await db.execute(
                    update(Onu).where(
                        Onu.id == onu.id,
                        Onu.serial_number == onu.serial_number,
                        Onu.deleted_at.is_(None),
                    ).values(genieacs_device_id=device_id))
                await db.commit()
                onu.genieacs_device_id = device_id
    except (acs.AcsError, ForbiddenError) as exc:
        acs_error = exc.message if hasattr(exc, "message") else str(exc)
    return {
        "onu_id": onu.id, "serial_number": onu.serial_number,
        "config_method": onu.config_method, "profile": profile,
        "device": device, "acs_error": acs_error,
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
        raise ValidationAppError("paths refresh harus daftar maks 8 path")
    clean: list[str] = []
    for path in paths:
        if not isinstance(path, str) or not path \
                or (path != "InternetGatewayDevice"
                    and not path.startswith("InternetGatewayDevice.")) \
                or ".." in path or any(c in path for c in " \t\n;"):
            raise ValidationAppError("path refresh tidak valid")
        clean.append(path)
    return clean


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


# Rentang field int yang lebih sempit dari xsd:unsignedInt: port di
# atas 65535 tidak pernah sah di perangkat mana pun.
_PORT_FIELDS = {"external_port": (0, 65535), "internal_port": (1, 65535),
                "telnet_port": (1, 65535)}
_UINT_MAX = 4_294_967_295
_VOICE_BASE_RE = re.compile(
    r"^InternetGatewayDevice\.Services\.VoiceService\.\d+"
    r"\.VoiceProfile\.\d+\.Line\.\d+$")
_PORT_MAPPING_PATH_RE = re.compile(
    r"^InternetGatewayDevice\.WANDevice\.\d+\.WANConnectionDevice\.\d+"
    r"\.WAN(?:PPP|IP)Connection\.\d+\.PortMapping\.\d+$")
_GENERIC_TYPES = {"xsd:string", "xsd:boolean", "xsd:unsignedInt",
                  "xsd:int", "xsd:dateTime"}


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
    perangkat, base_path bebas bisa menunjuk keluar seksi WAN, dan
    payload kosong menjadi job yang pasti gagal. Semuanya kini 422
    di pintu masuk.
    """
    section = payload["section"]
    if section == "generic":
        items = payload.get("items") or []
        if not items:
            raise ValidationAppError("Tidak ada field untuk diubah")
        # Satu task setParameterValues per job: daftar tanpa batas
        # berarti satu request bisa mengantre ribuan parameter ke
        # perangkat. Panel hanya mengirim field satu kartu (belasan
        # parameter), jadi 64 longgar untuk pemakaian sah.
        if len(items) > 64:
            raise ValidationAppError("Maksimal 64 parameter per set-params")
        seen_paths: set[str] = set()
        for item in items:
            item = item or {}
            path = str(item.get("path") or "")
            if not path.startswith("InternetGatewayDevice.") \
                    or path.rsplit(".", 1)[-1].isdigit():
                raise ValidationAppError(f"Path TR-069 tidak valid: {path}")
            # ManagementServer adalah kendali ACS atas CPE: menulis
            # URL-nya lewat jalur generik mengalihkan ONU dari ACS
            # terkelola. Ubah ACS hanya lewat profil TR-069.
            if path.startswith("InternetGatewayDevice.ManagementServer"):
                raise ValidationAppError(
                    "Path ManagementServer tidak boleh diubah lewat "
                    "set-params generik; gunakan profil TR-069")
            if path in seen_paths:
                raise ValidationAppError(f"Path duplikat: {path}")
            seen_paths.add(path)
            typ = str(item.get("type") or "xsd:string")
            if typ not in _GENERIC_TYPES:
                raise ValidationAppError(
                    f"Tipe TR-069 tidak dikenal untuk {path}: {typ}")
            value = item.get("value", "")
            if typ in ("xsd:unsignedInt", "xsd:int"):
                number = _strict_int(value)
                if number is None:
                    raise ValidationAppError(f"Nilai {path} harus angka bulat")
                if typ == "xsd:unsignedInt" and not 0 <= number <= _UINT_MAX:
                    raise ValidationAppError(
                        f"Nilai {path} di luar rentang xsd:unsignedInt")
                if typ == "xsd:int" and not -2_147_483_648 <= number <= 2_147_483_647:
                    raise ValidationAppError(
                        f"Nilai {path} di luar rentang xsd:int")
            elif typ == "xsd:boolean":
                # Tanpa ini "banana" diterjemahkan worker jadi False
                # diam-diam dan terkirim ke perangkat.
                if _strict_bool(value) is None:
                    raise ValidationAppError(f"Nilai {path} harus boolean")
            elif typ == "xsd:dateTime":
                if not isinstance(value, str) or not _valid_datetime(value):
                    raise ValidationAppError(
                        f"Nilai {path} harus tanggal-waktu ISO 8601")
            elif not isinstance(value, str) or isinstance(value, bool):
                raise ValidationAppError(f"Nilai {path} harus teks")
            if isinstance(value, str) and len(value) > 4096:
                # Nilai teks raksasa hanya membebani task ACS dan
                # perangkat; parameter TR-069 sah (URL, kunci, nama)
                # jauh di bawah batas ini.
                raise ValidationAppError(f"Nilai {path} terlalu panjang")
        return
    base = payload.get("base_path")
    if section in _WAN_BASE_RE:
        # PPP juga wajib base_path eksplisit: bawaan worker
        # WANPPPConnection.1 bisa jadi koneksi manajemen/VoIP,
        # bukan koneksi internet ONU ini.
        if not base:
            raise ValidationAppError(
                "base_path WAN "
                f"{'PPP' if section == 'ppp' else 'IP'} wajib diisi")
        if base and not _WAN_BASE_RE[section].match(str(base)):
            raise ValidationAppError(
                "base_path harus instance WAN "
                f"{'PPP' if section == 'ppp' else 'IP'} perangkat")
    if section == "voice" and base and not _VOICE_BASE_RE.match(str(base)):
        # Worker memakai base_path voice apa adanya sebagai awalan
        # path: base bebas (mis. ManagementServer) menulis suffix
        # voice seperti Enable ke subtree lain dan menembus larangan
        # ManagementServer jalur generik.
        raise ValidationAppError(
            "base_path voice harus instance Line VoiceService perangkat")
    if section in ("lan_port", "voice"):
        # None/absen berarti bawaan 1 (enqueue selalu mengisinya);
        # 0 tetap ditolak, bukan diam-diam jadi 1.
        raw_index = payload.get("index")
        index = 1 if raw_index is None else _strict_int(raw_index)
        if index is None or not 1 <= index <= 64:
            raise ValidationAppError("index harus angka 1-64")
    if section == "wlan":
        raw_wlan = payload.get("wlan_index")
        wlan_index = 1 if raw_wlan is None else _strict_int(raw_wlan)
        if wlan_index is None or not 1 <= wlan_index <= 32:
            raise ValidationAppError("wlan_index harus angka 1-32")
    fields = payload.get("fields") or {}
    if not isinstance(fields, dict):
        raise ValidationAppError("fields harus objek")
    if section == "port_forward":
        action = str(fields.get("action") or "add")
        if action == "delete":
            path = str(fields.get("path") or "")
            if not _PORT_MAPPING_PATH_RE.match(path):
                raise ValidationAppError("path PortMapping tidak valid")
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
                    "base_path harus instance WAN PPP atau IP perangkat")
    if section == "security_fh":
        action = str(fields.get("action") or "set_master")
        if action not in ("set_master", "add", "update", "delete"):
            raise ValidationAppError("action ACL FiberHome tidak dikenal")
        if action == "set_master" and _strict_bool(fields.get("acl_enable")) is None \
                and _strict_bool(fields.get("remote_access")) is None:
            raise ValidationAppError("acl_enable atau remote_access harus boolean")
        if action in ("update", "delete"):
            index = _strict_int(fields.get("index"))
            if index is None or not 1 <= index <= 64:
                raise ValidationAppError("index aturan harus angka 1-64")
        if action in ("add", "update"):
            protocol = str(fields.get("protocol") or "ALL").upper()
            if protocol not in acs.FH_ACL_PROTOCOLS:
                raise ValidationAppError(
                    "Protokol ACL harus salah satu dari "
                    + ", ".join(acs.FH_ACL_PROTOCOLS))
            interface = str(fields.get("interface") or "WAN").upper()
            if interface not in acs.FH_ACL_INTERFACES:
                raise ValidationAppError("Antarmuka ACL harus WAN atau LAN")
            start = str(fields.get("start_ip") or "").strip()
            end = str(fields.get("end_ip") or "").strip()
            for label, value in (("IP sumber awal", start), ("IP sumber akhir", end)):
                if value:
                    try:
                        ipaddress.IPv4Address(value)
                    except ValueError:
                        raise ValidationAppError(f"{label} harus alamat IPv4 valid")
            if start and end and int(ipaddress.IPv4Address(start)) \
                    > int(ipaddress.IPv4Address(end)):
                raise ValidationAppError("IP sumber awal tidak boleh lebih besar dari IP sumber akhir")
    field_map = _SECTION_FIELDS[section]
    unknown = sorted(set(fields) - set(field_map))
    if unknown:
        raise ValidationAppError(
            f"Field tidak dikenal untuk section {section}: "
            + ", ".join(unknown))
    effective = {k: v for k, v in fields.items() if v not in (None, "")}
    if not effective:
        raise ValidationAppError("Tidak ada field untuk diubah")
    for key, value in effective.items():
        _, _, cast = field_map[key]
        if key == "vlan":
            vlan = _strict_int(value)
            if vlan is None or not 1 <= vlan <= 4094:
                raise ValidationAppError("VLAN harus angka 1-4094")
        elif cast == "int":
            number = _strict_int(value)
            if number is None:
                raise ValidationAppError(f"Field {key} harus angka bulat")
            if key in _PORT_FIELDS:
                lo, hi = _PORT_FIELDS[key]
                if not lo <= number <= hi:
                    raise ValidationAppError(
                        f"Field {key} harus angka {lo}-{hi}")
            elif key == "lease_time":
                # xsd:int TR-098: -1 berarti lease tak terbatas.
                if not -1 <= number <= 2_147_483_647:
                    raise ValidationAppError(
                        "Field lease_time harus angka -1 sampai 2147483647")
            elif not 0 <= number <= _UINT_MAX:
                raise ValidationAppError(
                    f"Field {key} di luar rentang xsd:unsignedInt")
        elif cast == "bool" and _strict_bool(value) is None:
            raise ValidationAppError(f"Field {key} harus boolean")
        elif cast == "string" and not isinstance(value, str):
            # Objek/angka untuk field teks lolos sampai worker lalu
            # gagal sebagai task perangkat; tolak di pintu masuk.
            raise ValidationAppError(f"Field {key} harus teks")
        elif cast == "string" and len(value) > 1024:
            # Field seksi adalah nama/SSID/kata sandi/alamat: teks
            # raksasa tidak pernah sah di perangkat dan hanya
            # membebani task ACS.
            raise ValidationAppError(f"Field {key} terlalu panjang")
        # Field alamat kartu IP adalah IPv4, bukan teks bebas:
        # "banana" atau mask tidak kontigu sebelumnya terkirim ke
        # ACS dan baru gagal sebagai fault perangkat. Suntingan
        # parsial tidak bisa menilai trio penuh terhadap keadaan
        # perangkat, jadi yang dijaga di sini bentuk tiap alamat
        # (kanonis, mask kontigu); trio penuh dijaga jalur wan_mode.
        if section == "ip" and key in ("external_ip", "gateway"):
            try:
                fields[key] = normalize_ipv4(value, f"Field {key}")
            except StaticIpv4Error as exc:
                raise ValidationAppError(str(exc)) from None
        elif section == "ip" and key == "subnet_mask":
            try:
                fields[key] = normalize_netmask(value)
            except StaticIpv4Error as exc:
                raise ValidationAppError(str(exc)) from None
        elif section == "ip" and key == "dns":
            # DNSServers TR-098 adalah daftar koma; tiap entri
            # harus IPv4 sah dan disimpan kanonis.
            try:
                fields[key] = ",".join(
                    normalize_ipv4(part, "Field dns")
                    for part in str(value).split(",") if part.strip())
            except StaticIpv4Error as exc:
                raise ValidationAppError(str(exc)) from None
            if not fields[key]:
                raise ValidationAppError("Field dns harus alamat IPv4 sah")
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
        raise ValidationAppError("onu_mode harus routing atau bridging")
    if "wan_vlan" in fields:
        vlan = _strict_int(fields["wan_vlan"])
        if vlan is None or not 1 <= vlan <= 4094:
            raise ValidationAppError("wan_vlan harus angka 1-4094")
    if onu_mode == "bridging":
        return
    wan_mode = fields.get("wan_mode")
    if wan_mode not in ("webpage", "dhcp", "static", "pppoe"):
        raise ValidationAppError(
            "wan_mode harus webpage, dhcp, static, atau pppoe")
    if wan_mode == "pppoe":
        if not str(fields.get("pppoe_username") or "").strip():
            raise ValidationAppError("Nama pengguna PPPoE wajib diisi")
        if not fields.get("pppoe_password"):
            raise ValidationAppError("Kata sandi PPPoE wajib diisi")
        # Karakter kontrol tidak pernah sah pada kredensial PPPoE:
        # lewat ACS ia tersimpan sebagai kredensial rusak di
        # perangkat, lewat OMCI builder CLI menolaknya belakangan.
        # Tolak di pintu enqueue (putaran 51).
        for key, label in (("pppoe_username", "Nama pengguna PPPoE"),
                           ("pppoe_password", "Kata sandi PPPoE")):
            value = fields.get(key)
            if isinstance(value, str) and any(
                    ord(c) < 32 or ord(c) == 127 for c in value):
                raise ValidationAppError(
                    f"{label} tidak boleh memuat karakter kontrol")
    if wan_mode == "static":
        # Trio dinilai sebagai satu kesatuan, sama dengan jalur
        # OMCI: per-field saja meloloskan gateway di luar subnet,
        # mask tidak kontigu, dan IP sama dengan gateway ke ACS
        # (putaran 55). Pemeriksaan per-field lama juga menerima
        # nol di depan yang bisa ditafsir oktal perangkat.
        try:
            wan_ip, subnet_mask, gateway = normalize_static_ipv4(
                fields.get("wan_ip"), fields.get("subnet_mask"),
                fields.get("gateway"), ip_label="Alamat IP WAN")
        except StaticIpv4Error as exc:
            raise ValidationAppError(str(exc)) from None
        normalized = {"wan_ip": wan_ip, "subnet_mask": subnet_mask,
                      "gateway": gateway}
        if fields.get("dns"):
            try:
                normalized["dns"] = normalize_ipv4(fields["dns"], "DNS")
            except StaticIpv4Error as exc:
                raise ValidationAppError(str(exc)) from None
        return normalized
    return None


async def _reject_duplicate_static_wan_ip(db: AsyncSession, onu: Onu,
                                          fields: dict) -> None:
    """IP WAN statis TR-069 tidak boleh bentrok dengan pemegang statis lain.

    VLAN efektif: wan_vlan field bila dikirim, selain itu VLAN WAN
    ONU sekarang (worker mempertahankan VLAN perangkat). Tanpa
    VLAN efektif bentrok tidak bisa dilingkupi, jadi cek dilewati
    daripada menolak membabi buta. Dicek di enqueue dan di worker
    sebelum task ACS dikirim.
    """
    if fields.get("wan_mode") != "static" or not fields.get("wan_ip"):
        return
    vlan = _strict_int(fields.get("wan_vlan")) or onu.wan_vlan
    if not vlan:
        return
    holder = await onu_repo.static_wan_ip_holder(
        db, onu.olt_id, fields["wan_ip"], vlan, onu.id)
    if holder:
        raise ValidationAppError(
            f"Alamat IP WAN {fields['wan_ip']} sudah dipakai ONU "
            f"{holder} pada VLAN {vlan}; pilih IP lain")


async def _resolve_mgmt_vlan(db: AsyncSession, onu: Onu,
                             profile: Tr069Profile) -> int | None:
    """VLAN manajemen efektif untuk push mode management.

    mgmt_vlan profil menang. Kosong berarti pakai VLAN manajemen
    yang sudah terpasang di ONU ini (dari IP Manajemen): nomor di
    service_vlan_ids yang master VLAN-nya bertipe management,
    baris OLT menang atas global bernomor sama (pola _service_vlans).
    """
    if profile.mgmt_vlan is not None:
        return profile.mgmt_vlan
    numbers = [n for n in (onu.service_vlan_ids or [])
               if isinstance(n, int) and not isinstance(n, bool)
               and 1 <= n <= 4094]
    if not numbers:
        return None
    from sqlalchemy import or_

    from app.models.vlan import Vlan
    rows = await db.execute(select(Vlan.vlan_id).where(
        or_(Vlan.olt_id == onu.olt_id, Vlan.olt_id.is_(None)),
        Vlan.vlan_id.in_(numbers),
        Vlan.type == "management",
    ).order_by(Vlan.olt_id.nulls_first()))
    found = [v for (v,) in rows]
    return found[-1] if found else None


async def enqueue_action(db: AsyncSession, onu_id: int, kind: str,
                         body: dict, user: User) -> int:
    onu = await _scoped_onu(db, onu_id, user)
    if kind == "push-profile":
        # Push menulis ke OLT lewat CLI: sakelar tulis dicek di pintu
        # masuk, bukan sesudah job antre dan pasti gagal di worker.
        if not app_settings.allow_write_commands:
            raise ForbiddenError(
                "ALLOW_WRITE_COMMANDS=false: perintah tulis ke OLT "
                "dinonaktifkan")
        profile_id = body.get("profile_id")
        if profile_id is not None:
            p = await db.get(Tr069Profile, int(profile_id))
            if p is None or not p.is_active:
                raise NotFoundError("Profil TR-069 tidak ditemukan atau nonaktif")
            # Pasangan kredensial pincang (profil lama sebelum
            # validasi pasangan): builder hanya mengirim klausa
            # validate bila keduanya ada, jadi push akan melaporkan
            # sukses tanpa autentikasi. Tolak 422 di pintu masuk
            # dengan jalan perbaikan yang jelas, bukan job sukses
            # palsu yang ONU-nya tidak bisa inform ke ACS ber-auth.
            if bool(getattr(p, "username", None)) != (
                    getattr(p, "password_enc", None) is not None):
                raise ValidationAppError(
                    f"Profil TR-069 {p.name} username/kata sandinya "
                    "tidak berpasangan; lengkapi keduanya atau "
                    "kosongkan keduanya pada profil sebelum push")
        # Popup pemilih profil boleh menimpa mode VLAN profil untuk push ini
        # (Manajemen atau Ikut Internet), seperti popup SmartOLT.
        vlan_mode = body.get("vlan_mode")
        if vlan_mode is not None and vlan_mode not in ("management", "internet"):
            raise ValidationAppError("vlan_mode harus management atau internet")
        # Mode efektif management: VLAN manajemen dari profil, atau
        # VLAN manajemen yang sudah terpasang di ONU (IP Manajemen
        # DHCP/Static, mis. VLAN 100) supaya TR-069 lewat jalur yang
        # sudah ada. Tolak 422 hanya bila keduanya kosong, bukan job
        # yang gagal di worker sesudah unlock terkirim (putaran 25).
        if profile_id is not None:
            effective_mode = vlan_mode or p.vlan_mode
            if effective_mode == "management" and \
                    await _resolve_mgmt_vlan(db, onu, p) is None:
                raise ValidationAppError(
                    "Profil mode management butuh VLAN manajemen; "
                    "isi mgmt_vlan pada profil, pasang IP Manajemen "
                    "di ONU, atau pilih mode internet")
        job = await enqueue(db, "tr069_push", olt_id=onu.olt_id, onu_id=onu.id,
                            payload={"profile_id": profile_id,
                                     "vlan_mode": vlan_mode},
                            created_by=user.id)
    elif kind in ("reboot", "factory-reset", "refresh", "delete-device", "set-params"):
        # Aksi ACS hanya untuk ONU yang profil TR-069-nya dipasang dari
        # aplikasi (config_method tr069); ONU OMCI harus memasang profil
        # dulu lewat push-profile (keputusan pemilik 2026-12-04).
        if onu.config_method != "tr069":
            raise ValidationAppError(
                "ONU belum memakai TR-069 dari aplikasi; pasang profil TR-069 dulu")
        if kind == "set-params":
            section = str(body.get("section") or "")
            if section not in ("ppp", "wlan", "ip", "generic", "security",
                               "security_fh",
                               "lan_dhcp", "lan_port", "voice", "general",
                               "port_forward", "wan_mode"):
                raise ValidationAppError(
                    "section harus ppp, wlan, ip, generic, security, "
                    "security_fh, lan_dhcp, lan_port, voice, general, "
                    "port_forward, atau wan_mode")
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
            paths = body.get("paths") or ([body["path"]] if body.get("path") else [])
            if not isinstance(paths, list) or len(paths) > 8:
                raise ValidationAppError("paths refresh harus daftar maks 8 path")
            clean_paths = []
            for p in paths:
                p = str(p or "")
                if (p != "InternetGatewayDevice"
                        and not p.startswith("InternetGatewayDevice.")) \
                        or ".." in p or any(c in p for c in " \t\n;"):
                    raise ValidationAppError(f"path refresh tidak valid: {p}")
                clean_paths.append(p)
            payload = {"paths": clean_paths}
        job = await enqueue(db, job_type, olt_id=onu.olt_id, onu_id=onu.id,
                            payload=payload, created_by=user.id,
                            max_attempts=1 if kind in ("reboot", "factory-reset") else 3)
    else:
        raise ValidationAppError(f"Aksi TR-069 tidak dikenal: {kind}")
    await db.commit()
    return job.id


# ---------------------------------------------------------------- eksekusi job

async def _load_onu_pon(db: AsyncSession, job: Job) -> tuple[Onu, PonPort]:
    onu = await db.get(Onu, job.onu_id) if job.onu_id else None
    if onu is None or onu.deleted_at is not None:
        raise NotFoundError(f"ONU {job.onu_id} tidak ditemukan")
    pon = await db.get(PonPort, onu.pon_port_id)
    if pon is None:
        raise NotFoundError(f"PON port {onu.pon_port_id} tidak ditemukan")
    if onu.onu_index is None:
        raise ValidationAppError(
            f"ONU {onu.serial_number} belum punya ONU ID di perangkat")
    return onu, pon


async def run_tr069_push(db: AsyncSession, job: Job, driver: OltDriver) -> dict:
    if not app_settings.allow_write_commands:
        raise ForbiddenError(
            "ALLOW_WRITE_COMMANDS=false: perintah tulis ke OLT dinonaktifkan")
    onu, pon = await _load_onu_pon(db, job)
    payload = _job_payload(job)
    profile_id = payload.get("profile_id")
    if profile_id is None:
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
            raise result_error(result, "OLT menolak pelepasan TR-069")
        onu.config_method = "omci"
        onu.tr069_profile_id = None
        onu.genieacs_device_id = None
        return {"raw_command": result.raw_command,
                "message": "TR-069 dinonaktifkan, konfigurasi kembali OMCI."}
    profile_id = _payload_int(
        profile_id, "profile_id", 1, 9_223_372_036_854_775_807)
    profile = await db.get(Tr069Profile, profile_id)
    if profile is None:
        raise NotFoundError(f"Profil TR-069 {profile_id} tidak ditemukan")
    if not profile.is_active:
        # Profil dinonaktifkan sesudah job antre: jangan dorong
        # profil yang sudah ditarik operator ke perangkat.
        raise CommandRejectedError(
            f"Profil TR-069 {profile.name} sudah nonaktif")
    password = (decrypt_credential(
        profile.password_enc, "Kata sandi profil TR-069")
        if profile.password_enc else None)
    # Mode VLAN push ini: pilihan popup menang atas bawaan profil.
    vlan_mode = payload.get("vlan_mode") or profile.vlan_mode
    internet_vlan = None
    if vlan_mode == "internet" and onu.vlan_id:
        from app.models.vlan import Vlan
        vlan_row = await db.get(Vlan, onu.vlan_id)
        internet_vlan = vlan_row.vlan_id if vlan_row else None
    # VLAN manajemen efektif: profil menang; kosong berarti pakai
    # VLAN manajemen yang sudah terpasang di ONU (IP Manajemen).
    mgmt_vlan = await _resolve_mgmt_vlan(db, onu, profile) \
        if vlan_mode == "management" else profile.mgmt_vlan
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
        _await_registration(acs_client, onu.serial_number, mgmt_ip)) \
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
        raise result_error(result, "OLT menolak profil TR-069")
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
        onu.genieacs_device_id = device_id
    message = f"Profil TR-069 {profile.name} terpasang" \
        + ("; ONU sudah terdaftar di GenieACS." if registered
           else "; ONU akan inform ke ACS.")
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
        fh = acs.device_summary(device).get("fh_acl")
        if fh is None:
            return None
        changed = []
        if fh.get("enable") is not True:
            fields: dict = {"action": "set_master", "acl_enable": True}
            if fh.get("remote_access") is not None:
                fields["remote_access"] = True
            res = await acs.edit_fh_acl(client, device_id, fields)
            if res.get("failed"):
                return ("Akses WAN bawaan gagal dibuka: "
                        "saklar utama ACL ditolak perangkat.")
            changed.append("saklar utama")
        rules = fh.get("rules") or []
        has_open_wan = any(
            r.get("enable") and str(r.get("interface") or "").upper() == "WAN"
            for r in rules)
        if not has_open_wan:
            res = await acs.edit_fh_acl(client, device_id, {
                "action": "add", "enable": True, "start_ip": "",
                "end_ip": "", "protocol": "ALL", "interface": "WAN"})
            if res.get("failed"):
                return ("Akses WAN bawaan gagal dibuka: "
                        "aturan ALL/WAN ditolak perangkat.")
            changed.append("aturan ALL/WAN")
        if changed:
            return ("Akses WAN FiberHome dibuka bawaan ("
                    + ", ".join(changed) + ").")
        return None
    except Exception as exc:  # noqa: BLE001 - bawaan tidak menggagalkan push
        return f"Akses WAN bawaan gagal dibuka: {exc}"


async def _await_registration(client, serial_number: str,
                              mgmt_ip: str | None) -> str | None:
    """Cari device ONU ini di GenieACS tiap 2 detik, maks 90 detik.

    Berjalan sebagai task bersamaan dengan CLI push; hanya HTTP NBI,
    tidak menyentuh sesi DB. NBI sesaat tidak terbaca bukan bukti ONU
    belum inform: penantian lanjut ke cek berikutnya. Galat apa pun
    menjawab None (penantian inform tidak menggagalkan push yang
    CLI-nya sudah berhasil).
    """
    try:
        deadline = asyncio.get_running_loop().time() + 90
        while True:
            try:
                # Anggaran pencarian adalah sisa tenggat penantian
                # ini: satu pencarian lambat tidak boleh melewati
                # 90 detik lalu menunda penyelesaian job push.
                device_id = await client.find_device_id(
                    serial_number, mgmt_ip,
                    budget_s=max(
                        deadline - asyncio.get_running_loop().time(), 0.0))
            except acs.AcsError:
                device_id = None
            if device_id:
                return device_id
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
        allow_stale_refresh: bool = True) -> tuple[str | None, dict | None]:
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
                "Resolusi device GenieACS melewati batas waktu; "
                "coba lagi sesaat lagi", transient=True)
        return left

    device_id = onu.genieacs_device_id
    if device_id:
        raw = await client.get_device(
            device_id, timeout=min(10.0, _remaining()))
        if raw is not None:
            if client.serial_matches(onu.serial_number, raw) \
                    or client.ip_matches(mgmt_ip, raw):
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
                raw = await client.get_device(
                    device_id, timeout=min(10.0, _remaining()))
            if raw is not None and not client.serial_matches(
                    onu.serial_number, raw) \
                    and not client.ip_matches(mgmt_ip, raw) \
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
        raw = await client.get_device(
            device_id, timeout=min(10.0, _remaining()))
    if raw is not None and not client.serial_matches(onu.serial_number, raw) \
            and not client.ip_matches(mgmt_ip, raw) \
            and not client.pppoe_matches(
                getattr(onu, "pppoe_username", None), raw):
        return None, None
    return device_id, raw


async def _resolve_device_raw(
        db: AsyncSession, onu: Onu, *,
        release_db_before_http: bool = False,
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
    device_id, raw = await _verified_device(client, onu, mgmt_ip)
    if not device_id:
        raise CommandRejectedError(
            f"ONU {onu.serial_number} belum terdaftar di GenieACS; "
            "pasang profil TR-069 dan tunggu inform pertama")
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
    """Subtree yang dimuat ulang sesudah set-params satu kartu.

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

    Sumber kebenaran perangkat: koneksi PPP berarti PPPoE routing
    (kecuali tipe bridged), koneksi IP berarti DHCP/statis mengikuti
    AddressingType, IP_Bridged berarti bridging. Mengembalikan None
    bila device tidak terbaca, pemanggil jatuh ke default jujur.
    """
    try:
        client, device_id, device = await _resolve_device_raw(
            db, onu, release_db_before_http=True)
        if device is None:
            device = await client.get_device(device_id)
    except Exception:
        return None
    return _derive_from_device(device)


def _derive_mgmt_ip(device, summary) -> dict:
    """IP manajemen dari pohon ACS: koneksi manajemen (TR069/MGMT)
    lebih dulu, host ConnectionRequestURL sebagai cadangan.

    Kolom ip_address ONU TR-069 tidak diisi sinkron CLI (IP host
    manajemen dibaca OLT hanya sebagai mode/VLAN), jadi tanpa
    derive ini baris Mgmt IP Detail ONU tidak pernah menampilkan
    IP padahal perangkat melaporkannya (keluhan pemilik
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
    summary = acs.device_summary(device)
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
                   if e.get("enable") not in (False, 0, "0", "false", "False")]
        if not enabled:
            return None
        return next((e for e in enabled
                     if e.get("connection_status") == "Connected"), enabled[0])

    ppp = pick(summary.get("ppp") or [])
    if ppp:
        bridged = "bridg" in str(ppp.get("connection_type") or "").lower()
        return {
            "onu_mode": "bridging" if bridged else "routing",
            "wan_mode": "pppoe",
            "pppoe_username": _as_pppoe_username(ppp.get("username")),
            "pppoe_password": ppp.get("password") or None,
            "wan_ip_address": _as_wan_ip(ppp.get("external_ip")),
            "wan_vlan": _as_vlan(ppp.get("vlan")),
            **mgmt,
        }
    ip = pick(summary.get("ip") or [])
    if ip:
        bridged = "bridg" in str(ip.get("connection_type") or "").lower()
        addressing = str(ip.get("addressing_type") or "").lower()
        wan_mode = "static" if addressing == "static" else "dhcp"
        return {
            "onu_mode": "bridging" if bridged else "routing",
            "wan_mode": "bridging" if bridged else wan_mode,
            "pppoe_username": None,
            "wan_ip_address": _as_wan_ip(ip.get("external_ip")),
            "wan_vlan": _as_vlan(ip.get("vlan")),
            **mgmt,
        }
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
    """Simpan hasil derive ke cache tanpa kata sandi PPPoE-nya.

    Salinan tersimpan tidak membawa `pppoe_password`: kata sandi
    pelanggan tidak boleh tinggal di memori proses selama cache
    hidup. Pemanggil segera tetap menerima dict aslinya (jalur
    bounded mengembalikan hasil task apa adanya dan jalur latar
    belakang menerapkan dict task sebelum menyimpan), jadi adopsi
    kredensial pertama tidak berubah; pembacaan cache berikutnya
    hanya melewatkan adopsi ulang kata sandi yang sudah tersimpan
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

    Perangkat sumber kebenaran: mode bukan PPPoE berarti kredensial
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
    derived_pass = derived.get("pppoe_password")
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
        onu_id: int, device_id: str | None, derive_task) -> None:
    try:
        derived = await derive_task
    except Exception:
        derived = None
    _store_derive_cache(onu_id, device_id, derived)
    if not derived:
        return
    try:
        async with _derive_session_factory()() as db:
            onu = await db.get(Onu, onu_id)
            # ONU bisa ter-soft-delete selagi derive berjalan di
            # latar belakang: baris terhapus tidak boleh ditulis
            # lagi oleh penyelesaian derive yang basi.
            if onu is not None and onu.deleted_at is None \
                    and onu.config_method == "tr069":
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
            _derive_finish_background(onu.id, device_id, derive_task))
        _DERIVE_TASKS[onu.id] = task
        task.add_done_callback(lambda _t: _DERIVE_TASKS.pop(onu.id, None))
        return stale, True
    try:
        derived = derive_task.result()
    except Exception:
        return stale, False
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


def _as_wan_ip(value) -> str | None:
    """IP WAN dari pohon ACS harus IP sah yang terpasang.

    Nilai mentah perangkat bisa 0.0.0.0 (belum terpasang) atau teks
    bukan IP; menyimpannya membuat tautan http://<ip> Detail ONU
    menunjuk alamat mustahil."""
    if not isinstance(value, str):
        return None
    try:
        ip = ipaddress.ip_address(value.strip())
    except ValueError:
        return None
    # 255.255.255.255 sama seperti 0.0.0.0: penanda belum
    # terpasang perangkat (DECISIONS), bukan IP WAN terpasang.
    if ip.is_unspecified or str(ip) == "255.255.255.255":
        return None
    return str(ip)


def _as_vlan(value) -> int | None:
    try:
        vlan = int(value)
    except (TypeError, ValueError):
        return None
    return vlan if 1 <= vlan <= 4094 else None


_NON_INTERNET_NAME_MARKERS = ("TR069", "TR-069", "MGMT", "MANAGEMENT",
                              "VOIP", "IPTV")


def _is_non_internet_wan(name=None, service_list=None) -> bool:
    """Klasifikasi tunggal koneksi WAN bukan-internet.

    Daftar layanan perangkat (X_HW_SERVICELIST) menentukan bila ada:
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


async def _wan_instance(client, device_id: str, kind: str):
    """Instance WAN internet perangkat; buat baru bila belum ada.

    Koneksi bukan-internet (manajemen, VOIP, IPTV) tidak pernah
    dipilih: mengubah koneksi manajemen memutus kendali ACS atas
    ONU ini, mengubah koneksi suara/gambar merusak layanan itu.
    """
    device = await client.get_device(device_id)
    wan = acs.find_wan_instances(device or {})
    entries = wan[kind]
    for entry in entries:
        if not _wan_node_is_non_internet(entry["node"]):
            return entry["path"], False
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
        raise acs.AcsError("Koneksi WAN baru tidak terbaca dari perangkat")
    return fresh[-1]["path"], True


class _WanQueued(Exception):
    """addObject koneksi WAN terantre/pending di ACS: job di-retry
    worker (failed_transient) supaya field mode diisi sesudah
    koneksi baru benar-benar ada, bukan selesai sebagai terantre."""


async def _disable_other_wan(client, device_id: str, keep_kind: str) -> dict:
    """Nonaktifkan koneksi internet tipe lain sesudah ganti mode.

    Tanpa ini koneksi lama tetap enabled dan derive membaca mode
    lama kembali, sehingga ganti PPPoE ke DHCP (atau sebaliknya)
    tampak batal sendiri pada pembukaan Detail ONU berikutnya.
    Koneksi bukan-internet (manajemen, VOIP, IPTV) tidak pernah
    disentuh.
    """
    device = await client.get_device(device_id)
    wan = acs.find_wan_instances(device or {})
    other = "ip" if keep_kind == "ppp" else "ppp"
    sent: list[str] = []
    failed: list[str] = []
    failed_transient: list[str] = []
    queued: list[str] = []
    for entry in wan[other]:
        if _wan_node_is_non_internet(entry["node"]):
            continue
        if acs._val(entry["node"], "Enable") not in (True, 1, "1", "true", "True"):
            continue
        edit_fn = acs.edit_ip_params if other == "ip" else acs.edit_ppp_params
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
    await _reject_duplicate_static_wan_ip(db, onu, fields)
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

    if onu_mode == "routing" and wan_mode == "webpage":
        onu.onu_mode = "routing"
        onu.wan_mode = "webpage"
        await db.commit()
        return {"sent": ["mode halaman web ONU"], "failed": [], "queued": []}

    # Keadaan DB hanya ditulis bila semua field benar-benar terkirim:
    # field terantre (202) belum diterima perangkat dan bisa ditolak
    # fault sesudah inform; derive menyinkronkan DB sesudah task
    # diterapkan. Pola sama dengan reboot terantre yang tidak menulis
    # status ONU.
    try:
        if onu_mode == "bridging":
            device = await client.get_device(device_id)
            wan = acs.find_wan_instances(device or {})
            ppp_inet = [e for e in wan["ppp"]
                        if not _wan_node_is_non_internet(e["node"])]
            if ppp_inet:
                base = ppp_inet[0]["path"]
                edit = {"connection_type": "PPPoE_Bridged", "enable": True}
                if vlan is not None:
                    edit["vlan"] = vlan
                collect(await acs.edit_ppp_params(client, device_id, edit, base))
                collect(await _disable_other_wan(client, device_id, "ppp"))
            else:
                base, _ = await _wan_instance(client, device_id, "ip")
                edit = {"connection_type": "IP_Bridged", "enable": True}
                if vlan is not None:
                    edit["vlan"] = vlan
                collect(await acs.edit_ip_params(client, device_id, edit, base))
                collect(await _disable_other_wan(client, device_id, "ip"))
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
            if "nat" in fields:
                edit["nat"] = bool(fields["nat"])
            if vlan is not None:
                edit["vlan"] = vlan
            collect(await acs.edit_ppp_params(client, device_id, edit, base))
            collect(await _disable_other_wan(client, device_id, "ppp"))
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
        if "nat" in fields:
            edit["nat"] = bool(fields["nat"])
        if vlan is not None:
            edit["vlan"] = vlan
        if wan_mode == "static":
            edit["external_ip"] = fields.get("wan_ip")
            edit["subnet_mask"] = fields.get("subnet_mask")
            edit["gateway"] = fields.get("gateway")
            if fields.get("dns"):
                edit["dns"] = fields["dns"]
        collect(await acs.edit_ip_params(client, device_id, edit, base))
        collect(await _disable_other_wan(client, device_id, "ip"))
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
                + ["pembuatan koneksi WAN"],
                "queued": queued}


async def run_acs_action(db: AsyncSession, job: Job) -> dict:
    onu = await db.get(Onu, job.onu_id) if job.onu_id else None
    if onu is None or onu.deleted_at is not None:
        raise NotFoundError(f"ONU {job.onu_id} tidak ditemukan")
    kind = job.job_type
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
        device_id, _raw = await _verified_device(client, onu, mgmt_ip)
        if not device_id:
            onu.genieacs_device_id = None
            message = "Device sudah tidak ada di GenieACS."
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
            "ONU tidak lagi memakai TR-069 dari aplikasi; aksi ACS dibatalkan")
    queued = False
    try:
        if kind == "tr069_reboot":
            queued = await client.reboot(device_id)
            if queued:
                # Task baru terantre di ACS (HTTP 202): perangkat
                # belum menerima perintah, status ONU tidak ditulis.
                message = ("Perintah reboot terantre di ACS; menunggu "
                           "inform berikutnya dari ONU.")
            else:
                message = "Perintah reboot terkirim via TR-069."
                onu.status = "offline"
                onu.rx_power_dbm = None
        elif kind == "tr069_factory_reset":
            queued = await client.factory_reset(device_id)
            if queued:
                message = ("Perintah reset pabrik terantre di ACS; menunggu "
                           "inform berikutnya dari ONU.")
            else:
                message = "Perintah reset pabrik terkirim via TR-069."
                onu.status = "offline"
                onu.rx_power_dbm = None
        elif kind == "tr069_refresh":
            paths = _refresh_paths(_job_payload(job))
            if paths:
                queued = False
                for path in paths:
                    queued = await client.refresh(device_id, path) or queued
                label = ", ".join(p.rsplit(".", 1)[-1] for p in paths)
                message = (f"Refresh {label} terantre di ACS; menunggu "
                           "inform berikutnya dari ONU." if queued
                           else f"Refresh {label} terkirim via TR-069.")
            else:
                queued = await client.refresh_interfaces(device_id)
                message = ("Refresh interfaces terantre di ACS; menunggu "
                           "inform berikutnya dari ONU." if queued
                           else "Refresh interfaces terkirim via TR-069.")
        elif kind == "tr069_delete_device":
            await client.delete_device(device_id)
            onu.genieacs_device_id = None
            message = f"Device {device_id} dihapus dari GenieACS."
        elif kind == "tr069_set_params":
            payload = _job_payload(job)
            section = payload.get("section")
            fields = payload.get("fields")
            if fields is None:
                fields = {}
            if not isinstance(fields, dict):
                raise ValidationAppError("fields harus objek")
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
                    raise ValidationAppError("base_path WAN IP wajib diisi")
                res = await acs.edit_ip_params(client, device_id, fields, base)
            elif section == "generic":
                items = payload.get("items")
                if items is None:
                    items = []
                if not isinstance(items, list):
                    raise ValidationAppError("items harus daftar")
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
                        raise ValidationAppError("base_path WAN wajib diisi untuk port forward")
                    res = await acs.add_port_mapping(
                        client, device_id, wan_base, fields)
            else:
                raise ValidationAppError(f"section tidak dikenal: {section}")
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
            if not sent and not queued_fields and not failed \
                    and not failed_transient:
                raise ValidationAppError("Tidak ada field untuk diubah")
            if failed_transient:
                # Kegagalan sesaat (transport/timeout/5xx NBI): job
                # di-retry worker; field yang sudah terkirim aman
                # dikirim ulang karena set-params idempoten (C-P3).
                message = (
                    f"Gagal sesaat terkirim: {', '.join(failed_transient)}"
                    + (f"; ditolak permanen: {', '.join(failed)}" if failed else "")
                    + "; job akan dicoba lagi")
                await _record_acs(db, job, onu, "onu.tr069_set_params", False, message)
                await db.commit()
                raise DriverError(message)
            if failed:
                accepted = sent + queued_fields
                message = (f"Sebagian gagal terkirim: {', '.join(failed)}"
                           + (f" (diterima ACS: {', '.join(accepted)})" if accepted else ""))
                await _record_acs(db, job, onu, "onu.tr069_set_params", False, message)
                await db.commit()
                raise CommandRejectedError(message)
            parts = []
            if sent:
                parts.append(f"terkirim ({', '.join(sent)})")
            if queued_fields:
                parts.append(f"terantre di ACS menunggu inform berikutnya "
                             f"({', '.join(queued_fields)})")
            message = "Perubahan TR-069 " + "; ".join(parts) + "."
        else:
            raise ValidationAppError(f"Tipe job ACS tidak dikenal: {kind}")
    except acs.AcsError as exc:
        await _record_acs(db, job, onu, f"onu.{kind}", False, exc.message)
        await db.commit()
        if not getattr(exc, "transient", False):
            # Penolakan deterministik ACS (4xx, path/nilai tidak
            # sah) permanen; yang sesaat tetap DriverError untuk
            # retry worker (C-P3).
            raise CommandRejectedError(exc.message) from exc
        raise
    await _record_acs(db, job, onu, f"onu.{kind}", True, message)
    return {"message": message, "device_id": device_id, "queued": queued}
