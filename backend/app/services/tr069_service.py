"""Fitur TR-069: profil ACS, status GenieACS, detail per ONU, dan
eksekusi job (dorong profil via CLI OLT + aksi ACS via NBI).

Aturan Nexfiber tetap berlaku: aksi perangkat adalah job (tanpa
optimistic UI), ONU di luar scope menjawab 404, kredensial tidak
pernah keluar di respons/log, dan kegagalan ACS dilaporkan jujur.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import (
    CommandRejectedError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
    ValidationAppError,
)
from app.core.rbac import scope_olt_ids
from app.core.security import decrypt_secret, encrypt_secret
from app.core.config import settings as app_settings
from app.drivers.base import OltDriver
from app.models.job import Job
from app.models.olt import PonPort
from app.models.onu import Onu
from app.models.setting import Setting
from app.models.tr069 import Tr069Profile
from app.models.user import User
from app.repositories.activity_log_repo import log_activity
from app.repositories import onu_repo
from app.services import genieacs_service as acs
from app.services.job_service import enqueue

SETTING_KEY = "tr069"
DEFAULTS = {"enabled": True, "nbi_url": acs.DEFAULT_NBI_URL,
            "cwmp_url": acs.DEFAULT_CWMP_URL}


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
    if not str(current["nbi_url"]).startswith(("http://", "https://")):
        raise ValidationAppError("URL NBI harus http:// atau https://")
    if not str(current["cwmp_url"]).startswith(("http://", "https://")):
        raise ValidationAppError("URL CWMP harus http:// atau https://")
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


def _apply_profile_fields(p: Tr069Profile, body: dict, *, partial: bool) -> None:
    if not partial or "name" in body:
        name = str(body.get("name") or "").strip()
        if not name:
            raise ValidationAppError("Nama profil wajib diisi")
        p.name = name
    if not partial or "acs_url" in body:
        url = str(body.get("acs_url") or "").strip()
        if not url.startswith(("http://", "https://")) or any(
                c.isspace() for c in url):
            raise ValidationAppError("URL ACS harus http(s) tanpa spasi")
        p.acs_url = url
    if not partial or "username" in body:
        p.username = (str(body["username"]).strip() or None) if body.get("username") else None
    if body.get("password"):
        p.password_enc = encrypt_secret(str(body["password"]))
    elif not partial:
        p.password_enc = None
    if not partial or "periodic_inform_interval" in body:
        interval = int(body.get("periodic_inform_interval") or 300)
        if not 30 <= interval <= 86400:
            raise ValidationAppError("Interval inform berkala harus 30..86400 detik")
        p.periodic_inform_interval = interval
    if not partial or "mgmt_vlan" in body:
        vlan = body.get("mgmt_vlan")
        if vlan is not None and not 1 <= int(vlan) <= 4094:
            raise ValidationAppError("VLAN manajemen harus 1..4094")
        p.mgmt_vlan = int(vlan) if vlan is not None else None
    if not partial or "mgmt_priority" in body:
        pri = int(body.get("mgmt_priority") if body.get("mgmt_priority") is not None else 2)
        if not 0 <= pri <= 7:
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
    for d in devices:
        serial = acs.tree_get(d, "InternetGatewayDevice.DeviceInfo.SerialNumber")
        if serial:
            serials[str(serial).upper()] = d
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
        stmt = select(Onu).where(
            Onu.deleted_at.is_(None),
            func.upper(Onu.serial_number).in_(candidates))
        if scope is not None:
            stmt = stmt.where(Onu.olt_id.in_(scope))
        for onu in (await db.execute(stmt)).scalars().all():
            key = (onu.serial_number or "").upper()
            if key in serials:
                matched[key] = onu
            alt = acs.alt_serial(key)
            if alt and alt in serials:
                matched[alt] = onu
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
        summary = acs.device_summary(d)
        serial = str(summary.get("serial_number") or "").upper()
        if serial in matched and summary.get("device_id"):
            ids.add(str(summary["device_id"]))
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
        summary = acs.device_summary(d)
        serial = str(summary.get("serial_number") or "").upper()
        onu = matched.get(serial)
        if scoped and onu is None:
            continue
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
    serial = await onu_repo.get_serial_by_id(db, onu_id, scope_olt_ids(user))
    if serial is None:
        raise NotFoundError(f"ONU {onu_id} tidak ditemukan")
    onu = await onu_repo.get_active(db, onu_id)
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
        device_id, raw = await _verified_device(client, onu)
        if device_id and raw:
            # GET murni baca: id hasil resolusi dipakai lokal untuk
            # ringkasan ini saja. Penyimpanan cache id adalah tugas
            # jalur job (_resolve_device_id), bukan jalur baca.
            device = acs.device_summary(raw)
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
_SECTION_FIELDS = {"ppp": acs.PPP_FIELDS, "wlan": acs.WLAN_FIELDS,
                   "security": acs.SECURITY_FIELDS,
                   "lan_dhcp": acs.LAN_DHCP_FIELDS,
                   "lan_port": acs.LAN_PORT_FIELDS,
                   "voice": acs.VOICE_FIELDS,
                   "general": acs.GENERAL_FIELDS,
                   "port_forward": {**acs.PORT_MAPPING_FIELDS,
                                    "action": ("", "xsd:string", "string"),
                                    "path": ("", "xsd:string", "string"),
                                    "wan_path": ("", "xsd:string", "string")},
                   "ip": acs.IP_FIELDS}


def _strict_int(value) -> int | None:
    """Int ketat: bool dan float ditolak (int(True)=1 dan int(6.9)=6
    adalah jebakan konversi diam-diam), string angka bulat diterima."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and re.fullmatch(r"[+-]?\d+", value.strip()):
        return int(value)
    return None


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
            if typ in ("xsd:unsignedInt", "xsd:int"):
                number = _strict_int(item.get("value", ""))
                if number is None:
                    raise ValidationAppError(f"Nilai {path} harus angka bulat")
                if typ == "xsd:unsignedInt" and number < 0:
                    raise ValidationAppError(
                        f"Nilai {path} tidak boleh negatif")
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
    fields = payload.get("fields") or {}
    if not isinstance(fields, dict):
        raise ValidationAppError("fields harus objek")
    if section == "port_forward":
        action = str(fields.get("action") or "add")
        if action == "delete":
            path = str(fields.get("path") or "")
            if ".PortMapping." not in path or not path.startswith(
                    "InternetGatewayDevice.WANDevice."):
                raise ValidationAppError("path PortMapping tidak valid")
        elif not base or not any(
                _WAN_BASE_RE[s].match(str(base)) for s in ("ppp", "ip")):
            raise ValidationAppError(
                "base_path harus instance WAN PPP atau IP perangkat")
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
            if number < 0:
                raise ValidationAppError(f"Field {key} tidak boleh negatif")
        elif cast == "bool" and not isinstance(value, bool) \
                and value not in (0, 1, "0", "1", "true", "false",
                                  "True", "False"):
            raise ValidationAppError(f"Field {key} harus boolean")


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
                               "lan_dhcp", "lan_port", "voice", "general",
                               "port_forward"):
                raise ValidationAppError(
                    "section harus ppp, wlan, ip, generic, security, "
                    "lan_dhcp, lan_port, voice, general, atau port_forward")
            payload = {"section": section, "fields": body.get("fields") or {},
                       "items": body.get("items") or [],
                       "wlan_index": body.get("wlan_index") or 1,
                       "index": body.get("index") or 1,
                       "base_path": body.get("base_path")}
            _validate_set_params(payload)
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
                if not p.startswith("InternetGatewayDevice") or ".." in p \
                        or any(c in p for c in " \t\n;"):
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
    profile_id = (job.payload or {}).get("profile_id")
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
            raise CommandRejectedError(result.message or "OLT menolak pelepasan TR-069")
        onu.config_method = "omci"
        onu.tr069_profile_id = None
        return {"raw_command": result.raw_command,
                "message": "TR-069 dinonaktifkan, konfigurasi kembali OMCI."}
    profile = await db.get(Tr069Profile, int(profile_id))
    if profile is None:
        raise NotFoundError(f"Profil TR-069 {profile_id} tidak ditemukan")
    if not profile.is_active:
        # Profil dinonaktifkan sesudah job antre: jangan dorong
        # profil yang sudah ditarik operator ke perangkat.
        raise CommandRejectedError(
            f"Profil TR-069 {profile.name} sudah nonaktif")
    password = (decrypt_secret(profile.password_enc)
                if profile.password_enc else None)
    # Mode VLAN push ini: pilihan popup menang atas bawaan profil.
    vlan_mode = (job.payload or {}).get("vlan_mode") or profile.vlan_mode
    internet_vlan = None
    if vlan_mode == "internet" and onu.vlan_id:
        from app.models.vlan import Vlan
        vlan_row = await db.get(Vlan, onu.vlan_id)
        internet_vlan = vlan_row.vlan_id if vlan_row else None
    # VLAN manajemen efektif: profil menang; kosong berarti pakai
    # VLAN manajemen yang sudah terpasang di ONU (IP Manajemen).
    mgmt_vlan = await _resolve_mgmt_vlan(db, onu, profile) \
        if vlan_mode == "management" else profile.mgmt_vlan
    result = await driver.set_tr069_profile(
        pon.slot, pon.port, onu.onu_index, acs_url=profile.acs_url,
        username=profile.username, password=password,
        mgmt_vlan=mgmt_vlan, mgmt_priority=profile.mgmt_priority,
        vlan_mode=vlan_mode, internet_vlan=internet_vlan)
    await log_activity(
        db, action="onu.tr069_push", entity_type="onu",
        entity_id=str(onu.id), success=result.success,
        user_id=job.created_by, job_id=job.id, olt_id=onu.olt_id,
        onu_id=onu.id, raw_command=result.raw_command,
        raw_output=result.raw_output)
    if not result.success:
        await db.commit()
        raise CommandRejectedError(result.message or "OLT menolak profil TR-069")
    onu.config_method = "tr069"
    onu.tr069_profile_id = profile.id
    return {"raw_command": result.raw_command,
            "message": f"Profil TR-069 {profile.name} terpasang; ONU akan inform ke ACS."}


async def _verified_device(
        client: acs.GenieAcsClient, onu: Onu) -> tuple[str | None, dict | None]:
    """(device_id, raw) yang serialnya terbukti milik ONU ini.

    Id tersimpan hanya dipercaya bila serial device cocok dengan
    serial ONU kini: sesudah replace, device lama masih ada di ACS
    dan tidak boleh menerima aksi untuk ONU baru. Tidak cocok atau
    device hilang berarti cari ulang per serial.
    """
    device_id = onu.genieacs_device_id
    if device_id:
        raw = await client.get_device(device_id)
        if raw is not None and client.serial_matches(onu.serial_number, raw):
            return device_id, raw
        device_id = None
    device_id = await client.find_device_id(onu.serial_number)
    if not device_id:
        return None, None
    raw = await client.get_device(device_id)
    if raw is not None and not client.serial_matches(onu.serial_number, raw):
        return None, None
    return device_id, raw


async def _resolve_device(db: AsyncSession, onu: Onu) -> tuple[acs.GenieAcsClient, str]:
    client = await _client(db)
    device_id, _raw = await _verified_device(client, onu)
    if not device_id:
        raise CommandRejectedError(
            f"ONU {onu.serial_number} belum terdaftar di GenieACS; "
            "pasang profil TR-069 dan tunggu inform pertama")
    onu.genieacs_device_id = device_id
    return client, device_id


async def _record_acs(db: AsyncSession, job: Job, onu: Onu, action: str,
                      success: bool, message: str) -> None:
    await log_activity(
        db, action=action, entity_type="onu", entity_id=str(onu.id),
        success=success, user_id=job.created_by, job_id=job.id,
        olt_id=onu.olt_id, onu_id=onu.id, raw_output=message[:2000])


def _section_refresh_path(section: str, payload: dict) -> str | None:
    """Subtree yang dimuat ulang sesudah set-params satu kartu."""
    paths = {
        "ppp": payload.get("base_path"),
        "ip": payload.get("base_path"),
        "port_forward": payload.get("base_path"),
        "wlan": f"InternetGatewayDevice.LANDevice.1.WLANConfiguration.{int(payload.get('wlan_index') or 1)}",
        "security": "InternetGatewayDevice.UserInterface",
        "lan_dhcp": "InternetGatewayDevice.LANDevice.1.LANHostConfigManagement",
        "lan_port": "InternetGatewayDevice.LANDevice.1.LANEthernetInterfaceConfig",
        "voice": "InternetGatewayDevice.Services.VoiceService.1",
        "general": "InternetGatewayDevice.DeviceInfo",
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
        client, device_id = await _resolve_device(db, onu)
        device = await client.get_device(device_id)
    except Exception:
        return None
    if not device:
        return None
    summary = acs.device_summary(device)
    ppp_list = summary.get("ppp") or []
    ip_list = summary.get("ip") or []
    ppp = next((p for p in ppp_list if p.get("connection_status") == "Connected"),
               ppp_list[0] if ppp_list else None)
    if ppp:
        bridged = "bridg" in str(ppp.get("connection_type") or "").lower()
        return {
            "onu_mode": "bridging" if bridged else "routing",
            "wan_mode": "pppoe",
            "pppoe_username": ppp.get("username"),
            "wan_ip_address": ppp.get("external_ip"),
            "wan_vlan": _as_vlan(ppp.get("vlan")),
        }
    ip = next((p for p in ip_list if p.get("connection_status") == "Connected"),
              ip_list[0] if ip_list else None)
    if ip:
        bridged = "bridg" in str(ip.get("connection_type") or "").lower()
        addressing = str(ip.get("addressing_type") or "").lower()
        wan_mode = "static" if addressing == "static" else "dhcp"
        return {
            "onu_mode": "bridging" if bridged else "routing",
            "wan_mode": "bridging" if bridged else wan_mode,
            "pppoe_username": None,
            "wan_ip_address": ip.get("external_ip"),
            "wan_vlan": _as_vlan(ip.get("vlan")),
        }
    return None


def _as_vlan(value) -> int | None:
    try:
        vlan = int(value)
    except (TypeError, ValueError):
        return None
    return vlan if 1 <= vlan <= 4094 else None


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
        device_id, _raw = await _verified_device(client, onu)
        if not device_id:
            onu.genieacs_device_id = None
            message = "Device sudah tidak ada di GenieACS."
            await _record_acs(db, job, onu, "onu.tr069_delete_device",
                              True, message)
            return {"message": message, "queued": False}
    else:
        client, device_id = await _resolve_device(db, onu)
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
            paths = (job.payload or {}).get("paths") or []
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
            payload = job.payload or {}
            section = payload.get("section")
            fields = payload.get("fields") or {}
            if section == "ppp":
                base = payload.get("base_path")
                res = await acs.edit_ppp_params(client, device_id, fields, base)
            elif section == "wlan":
                res = await acs.edit_wlan_params(
                    client, device_id, fields, int(payload.get("wlan_index") or 1))
            elif section == "ip":
                base = payload.get("base_path")
                if not base:
                    raise ValidationAppError("base_path WAN IP wajib diisi")
                res = await acs.edit_ip_params(client, device_id, fields, base)
            elif section == "generic":
                res = await acs.edit_generic_params(
                    client, device_id, payload.get("items") or [])
            elif section in ("security", "lan_dhcp", "lan_port", "voice", "general"):
                res = await acs.edit_section_params(
                    client, device_id, section, fields,
                    index=int(payload.get("index") or payload.get("wlan_index") or 1),
                    base=payload.get("base_path"))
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
            queued_fields = res.get("queued") or []
            queued = bool(queued_fields)
            if not sent and not queued_fields and not failed:
                raise ValidationAppError("Tidak ada field untuk diubah")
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
        raise
    await _record_acs(db, job, onu, f"onu.{kind}", True, message)
    return {"message": message, "device_id": device_id, "queued": queued}
