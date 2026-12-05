"""Aksi & konfigurasi ONU (modal SmartOLT) — satu service untuk semua `kind`.

Kontrak API ada di `routers/onu_actions.py`. Aturan tetap di sini:

1. Tiap aksi yang MENULIS ke perangkat wajib `confirm=true` (tanpa itu 400) — dicek di
   `ensure_confirmed`, bukan di UI.
2. Rahasia (password WiFi/PPPoE) TIDAK boleh masuk log, audit, atau field `commands` pada
   respons. `redact_commands` adalah satu-satunya jalan keluar perintah ke luar service.
3. Kind yang sintaksnya belum terbukti di perangkat dijawab 501 (`UNSUPPORTED_KINDS`),
   tidak pernah dikarang.
4. Aksi yang sudah punya endpoint sendiri (reboot/delete/state/speed/restore-factory)
   TIDAK diduplikasi: kind-nya hanya pembungkus `enqueue_onu_job` yang sudah ada.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import re
import time

from sqlalchemy import case, func, or_, select, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import cli_read_session, device_key, olt_cli_lock, onu_write_lock
from app.core.exceptions import (
    CommandRejectedError,
    ConflictError,
    DriverError,
    ForbiddenError,
    NotFoundError,
    NotSupportedError,
    TooManyRequestsError,
    format_validation_errors,
    is_session_refusal,
)
from app.core.exceptions import ValidationAppError as ValidationError
from app.core.ipv4 import StaticIpv4Error, normalize_ipv4, normalize_static_ipv4
from app.core.payload_int import job_payload
from app.core.profile_name import clean_profile_name
from app.core.rbac import MANAGERS, owner_scope_id, scope_olt_ids
from app.core.security import encrypt_secret
from app.core.serial import is_valid_serial, normalize_serial
from app.drivers import zte_onu_actions as za
from app.drivers.errors import CommandValidationError
from app.drivers.errors import redact_secrets as _redact_secrets
from app.drivers.onu_report import parse_current_ip, parse_wan_ip
from app.models.olt import Olt, PonPort
from app.models.onu import Onu
from app.models.onu_type import OnuType
from app.models.speed_profile import SpeedProfile
from app.models.splitter import Splitter
from app.models.user import User
from app.models.vlan import Vlan
from app.models.zone import Zone
from app.repositories import onu_repo
from app.repositories.activity_log_repo import log_activity
from app.schemas.base import BIGINT_MAX
from app.services import onu_service

log = logging.getLogger("nexfiber.onu_action")

#: kind -> job_type yang SUDAH ADA. Jangan tulis alur baru untuk ini.
JOB_KINDS: dict[str, str] = {
    "reboot": "reboot_onu",
    "delete": "delete_onu",
    "disable": "set_state",
    "enable": "set_state",
    "speed-profile": "apply_speed_profile",
    # Recreate config = job resync_onu (authorize ulang dari DB), BUKAN perintah
    # `clear` langsung: clear menghapus tcont/gemport/service-port tanpa mengirim
    # ulang apa pun, jadi modal ini tidak boleh lagi memakai jalur perintah langsung.
    "resync-config": "resync_onu",
    # Urutan langsung lama hanya membuat entry baru tanpa menghapus
    # entry asal dan tanpa menerapkan konfigurasi (D7): kedua kind
    # ini kini job urutan penuh hapus lalu otorisasi.
    "replace-sn": "replace_onu",
    "move": "move_onu",
    # IP Manajemen berjalan belasan detik di CLI (24 perintah + write):
    # antre sebagai job supaya popup tidak menahan operator selama itu
    # (perintah pemilik 2026-12-04). Eksekusinya tetap run_action
    # yang sama lewat handler worker (via_job).
    "mgmt-ip": "onu_mgmt_ip",
    # Mode ONU OMCI belasan detik di CLI: antre sebagai job seperti
    # IP Manajemen. Metode TR-069 tetap job tr069_set_params.
    "onu-mode": "onu_mode",
}
#: kind yang butuh role manager (sama dengan endpoint tulis yang sudah ada).
#: replace-sn TIDAK di sini: PRD 3.7 memberi replace ke User (kerja
#: operasional), sama seperti endpoint POST /{serial}/replace.
MANAGER_KINDS = {"delete", "restore-factory", "move"}

# Redaksi rahasia memakai definisi bersama driver (app.drivers.errors,
# diimpor di atas) supaya regex-nya tidak menyimpang antarlapisan.


def port_config_entry(kind: str, body: dict) -> tuple[str, str, dict] | None:
    """Entri port_configs untuk satu aksi port yang sukses: (bagian, kunci port,
    nilai yang boleh disimpan). Dipakai run_action DAN diuji langsung — sandi
    WiFi sengaja tidak pernah masuk nilai (modal selalu meminta sandi baru
    saat auth != open, jadi prefill tidak membutuhkannya). Kind lain -> None."""
    # Simpan hanya nilai yang benar-benar diterapkan builder:
    # allowed_vlans hanya dikirim untuk trunk/hybrid, vlan_id hanya
    # untuk tag (lan/access) dan hybrid. Nilai mentah di luar mode
    # itu tidak pernah sampai perangkat, dan menyimpannya membuat
    # modal menampilkan konfigurasi yang tidak sama dengan perangkat.
    mode = body.get("mode")
    vlan_id = body.get("vlan_id") if mode in ("lan", "access", "hybrid") else None
    allowed = (body.get("allowed_vlans") or []) if mode in ("trunk", "hybrid") else []
    if kind == "eth-port":
        return ("eth", str(body.get("port")), {
            "enabled": body.get("enabled", True),
            "mode": mode,
            "vlan_id": vlan_id,
            "allowed_vlans": allowed,
            "dhcp": body.get("dhcp", "none"),
        })
    if kind == "wifi-port":
        return ("wifi", str(body.get("port")), {
            "enabled": body.get("enabled", True),
            "mode": mode,
            "vlan_id": vlan_id,
            "allowed_vlans": allowed,
            "ssid": body.get("ssid"),
            "auth_mode": body.get("auth_mode", "wpa2"),
        })
    return None


def redact_commands(commands: list[str]) -> list[str]:
    """Buang nilai setelah kata kunci rahasia. Satu-satunya pintu keluar perintah."""
    return [_redact_secrets(c) for c in commands]


def ensure_confirmed(kind: str, body: dict) -> None:
    writes, _ = za.SUPPORTED_KINDS.get(kind, (False, None))
    if writes and body.get("confirm") is not True:
        raise ValidationError(f"Aksi {kind} menulis ke perangkat: butuh confirm=true")


async def _onu_and_pon(db: AsyncSession, onu_id: int, user: User) -> tuple[Onu, PonPort]:
    # Satu query join ter-scope (putaran 57) menggantikan
    # get_serial_by_id + get_active + db.get(PonPort): tiga round
    # trip per permintaan aksi ONU berkunci id.
    found = await onu_repo.get_scoped_onu_with_pon(
        db, onu_id, scope_olt_ids(user))
    if found is None:
        raise NotFoundError(f"ONU {onu_id} not found")
    return found


def _vlan_numbers(vlans: list[Vlan], ids: list[int]) -> list[int]:
    by_id = {v.id: v.vlan_id for v in vlans}
    missing = [i for i in ids if i not in by_id]
    if missing:
        raise ValidationError(f"VLAN tidak dikenal: {missing}")
    return [by_id[i] for i in ids]


async def list_actions(db: AsyncSession, onu_id: int, user: User) -> dict:
    """Daftar kind + dukungan nyata. `supported:false` = POST akan balas 501."""
    await _onu_and_pon(db, onu_id, user)
    actions = []
    for kind, (writes, note) in za.SUPPORTED_KINDS.items():
        actions.append({"kind": kind, "supported": True, "writes_device": writes, "note": note})
    for kind, reason in za.UNSUPPORTED_KINDS.items():
        actions.append({"kind": kind, "supported": False, "writes_device": True, "note": reason})
    actions.append({"kind": "location", "supported": True, "writes_device": False,
                    "note": "PUT /api/onus/{id}/location — hanya DB Nexfiber."})
    actions.sort(key=lambda a: a["kind"])
    return {"actions": actions}


async def config_options(db: AsyncSession, onu_id: int, user: User) -> dict:
    """Isi dropdown semua modal dalam satu panggilan (frontend tidak perlu 7 request)."""
    onu, _ = await _onu_and_pon(db, onu_id, user)
    scope = scope_olt_ids(user)
    vlans = await onu_repo.list_vlans(db, onu.olt_id, scope)
    profiles = await onu_repo.list_speed_profiles(db, onu.olt_id, scope)
    # Zone/Splitter sebelumnya dikembalikan TANPA filter pemilik (enumerasi lintas
    # tenant): siapa pun dalam scope satu OLT bisa mendaftar nama zone/splitter
    # tenant lain. Sekarang: zone dibatasi owner_id pemanggil (Superadmin = semua),
    # splitter dibatasi lewat zone pemilik — konsisten dengan list_splitters yang
    # memakai owned() (splitter tanpa zone tetap tidak terlihat non-Superadmin,
    # karena kepemilikannya hanya bisa diwariskan lewat zone).
    owner = owner_scope_id(user)
    zone_stmt = select(Zone).order_by(Zone.name)
    if owner is not None:
        zone_stmt = zone_stmt.where(Zone.owner_id == owner)
    zones = (await db.execute(zone_stmt)).scalars().all()
    splitter_stmt = select(Splitter).order_by(Splitter.name)
    if owner is not None:
        splitter_stmt = splitter_stmt.where(
            Splitter.zone_id.in_([z.id for z in zones]))
    # Hanya splitter yang benar-benar bisa dipasang ke ONU ini yang
    # ditawarkan: update lokasi menolak splitter milik OLT/PON lain
    # (_update_info_onu), jadi menawarkannya di dropdown hanya
    # menghasilkan 422 saat disimpan. Splitter yang sedang terpasang
    # selalu ikut (baris lama bisa melanggar invariant itu, dan
    # menyaringnya keluar membuat select mengaku "tanpa splitter").
    splitter_stmt = splitter_stmt.where(or_(
        Splitter.id == onu.splitter_id,
        (Splitter.olt_id.is_(None) | (Splitter.olt_id == onu.olt_id))
        & (Splitter.pon_port_id.is_(None)
           | (Splitter.pon_port_id == onu.pon_port_id)),
    ))
    splitters = (await db.execute(splitter_stmt)).scalars().all()
    # Tipe nonaktif tidak boleh ditawarkan/diterapkan lewat modal (konsisten dengan
    # daftar VLAN dan speed profile yang sudah memfilter is_active).
    onu_types = (await db.execute(
        select(OnuType).where(OnuType.is_active.is_(True)).order_by(OnuType.name)
    )).scalars().all()
    return {
        "vlans": [{"number": v.vlan_id, "name": v.name,
                   "is_management": v.type == "management"} for v in vlans],
        "zones": [{"id": z.id, "name": z.name} for z in zones],
        "splitters": [{"id": s.id, "name": s.name, "zone_id": s.zone_id,
                       "ports": s.capacity} for s in splitters],
        # Sector belum jadi tabel sendiri di Nexfiber (dipakai zone sebagai sektor).
        "sectors": [{"id": z.id, "name": z.name} for z in zones],
        # Nama dibersihkan seperti keluaran speed_profile_service dan Detail
        # ONU: tanpa ini dropdown modal menampilkan awalan SMARTOLT- yang
        # tidak tampil di kartu Profil Kecepatan untuk profil yang sama.
        "speed_profiles": [{"id": p.id, "name": clean_profile_name(p.name) or p.name,
                             "direction": p.direction, "speed_kbps": p.speed_kbps}
                            for p in profiles],
        "onu_types": [{"id": t.id, "name": t.name} for t in onu_types],
        "wan_modes": ["webpage", "dhcp", "static", "pppoe"],
    }


async def update_location(db: AsyncSession, onu_id: int, body: dict, user: User):
    """Update location details — HANYA kolom DB, tanpa perintah ke perangkat.

    Pakai `onu_service.update_info` yang sudah ada (DRY). PUT penuh: nilai null
    ikut diteruskan supaya mengosongkan field benar-benar menghapus nilai lama,
    bukan diam-diam dipertahankan.
    """
    from app.schemas.onu import OnuInfoBody

    onu, _ = await _onu_and_pon(db, onu_id, user)
    fields = {k: v for k, v in body.items() if k in OnuInfoBody.model_fields}
    info = OnuInfoBody.model_validate(fields)
    # Berkunci id sampai ke penulisan: menerjemahkan id ke serial lalu
    # menulis per serial bisa mengenai ONU lain ber-serial sama di OLT
    # berbeda (serial hanya unik per OLT).
    return await onu_service.update_info_by_id(db, onu.id, info, user)


# Cooldown refresh-ip per ONU: tiap panggilan membuka sesi CLI dan
# menjalankan dua perintah baca. Tanpa jeda, klik berulang (atau banyak
# tab Detail ONU yang sama) membebani CLI OLT dan berebut batas sesi
# perangkat dengan job worker. Di dalam jendela cooldown: bacaan sukses
# terakhir dikembalikan dari DB (IP tidak berubah dalam hitungan detik),
# sedangkan kegagalan terakhir dijawab 429 + Retry-After supaya OLT yang
# sedang tidak menjawab tidak dihantam ulang. Keadaan disimpan di memori
# proses API; restart proses mengosongkannya (jendela hanya 30 detik).
REFRESH_IP_COOLDOWN_S = 30.0
_refresh_ip_state: dict[int, dict[str, float]] = {}
_refresh_ip_locks: dict[int, asyncio.Lock] = {}


async def refresh_ip(db: AsyncSession, onu_id: int, user: User) -> dict:
    """Ambil IP ONU terbaca dari perangkat (laporan ip-host + pasangan running-config),
    simpan ke DB.

    Read-only ke perangkat. Aturan keras: `onus.ip_address` HANYA IP dari VLAN yang
    ditandai management di master VLAN, `onus.wan_ip_address` HANYA IP dari VLAN
    non-management — keduanya tidak pernah saling mewakili. Yang tidak bisa dipasangkan
    tidak pernah disimpan (nilai lama dibiarkan apa adanya, tidak pernah
    dikosongkan/ditebak).

    Panggilan bersamaan untuk ONU yang sama disatukan kunci per ONU:
    pemanggil kedua menunggu yang pertama selesai, lalu menerima hasil
    segarnya dari DB tanpa sesi CLI kedua.
    """
    onu, pon = await _onu_and_pon(db, onu_id, user)
    olt = await db.get(Olt, onu.olt_id)
    if olt is None or getattr(olt, "deleted_at", None) is not None:
        raise NotFoundError(f"OLT {onu.olt_id} not found")
    if getattr(olt, "is_active", True) is False:
        # Baca live menyentuh perangkat: OLT nonaktif tidak disentuh,
        # sama seperti job baca manual dan tab Interfaces.
        raise ConflictError(f"OLT {olt.id} nonaktif; aktifkan dulu sebelum antre job")
    if olt.vendor != "zte":
        raise NotSupportedError(f"Vendor {olt.vendor} belum didukung untuk refresh-ip")
    if onu.onu_index is None:
        raise ValidationError("ONU belum punya onu_index di OLT")
    lock = _refresh_ip_locks.setdefault(onu_id, asyncio.Lock())
    async with lock:
        now = time.monotonic()
        state = _refresh_ip_state.get(onu_id, {})
        last_success = state.get("success_at")
        last_failure = state.get("failure_at")
        if last_success is not None and now - last_success < REFRESH_IP_COOLDOWN_S:
            refresh = getattr(db, "refresh", None)
            if refresh is not None:
                await refresh(onu)
            return {"ip_address": onu.ip_address,
                    "wan_ip_address": onu.wan_ip_address}
        if last_failure is not None and now - last_failure < REFRESH_IP_COOLDOWN_S:
            retry_after = max(1, math.ceil(
                REFRESH_IP_COOLDOWN_S - (now - last_failure)))
            raise TooManyRequestsError(
                f"Pembacaan IP ONU ini baru saja gagal; coba lagi dalam "
                f"{retry_after} detik",
                headers={"Retry-After": str(retry_after)})
        return await _refresh_ip_from_device(db, onu, pon, olt, user)


async def _refresh_ip_from_device(db: AsyncSession, onu: Onu, pon: PonPort,
                                  olt: Olt, user: User) -> dict:
    """Satu bacaan CLI refresh-ip (di dalam kunci + cooldown pemanggil)."""
    from app.drivers.factory import build_driver

    iface = f"gpon-onu_1/{pon.slot}/{pon.port}:{onu.onu_index}"
    identity = (getattr(onu, "pon_port_id", None), onu.onu_index,
                getattr(onu, "serial_number", None))
    try:
        # Sesi baca live didaftarkan (kunci shared) supaya worker
        # melihatnya saat menilai penolakan sesi: batas sesi
        # perangkat yang habis oleh bacaan ini menunda job worker
        # tanpa penalti, bukan menggagalkannya.
        async with cli_read_session(
                device_key(getattr(olt, "host", None), getattr(olt, "id", None), getattr(olt, "cli_port", None), getattr(olt, "snmp_port", None))
                if getattr(olt, "id", None) is not None else None):
            raw = await build_driver(olt).fetch_onu_ip_host(
                pon.slot, pon.port, onu.onu_index)
    except Exception as exc:
        _refresh_ip_state[onu.id] = {
            **_refresh_ip_state.get(onu.id, {}),
            "failure_at": time.monotonic(),
        }
        log.warning("refresh-ip ONU %s gagal: %s", onu.id, type(exc).__name__)
        if is_session_refusal(exc):
            raise ConflictError(
                "OLT menolak sesi baca baru; coba lagi sesaat lagi") from exc
        if isinstance(exc, DriverError):
            raise
        if isinstance(exc, (TimeoutError, OSError, EOFError)):
            raise DriverError(
                "Gagal membaca IP dari OLT: perangkat tidak menjawab") from exc
        raise
    report, mng_cfg = raw
    management_vlans = {v.vlan_id for v in (await db.execute(select(Vlan).where(
        Vlan.type == "management", or_(Vlan.olt_id == onu.olt_id, Vlan.olt_id.is_(None))
    ))).scalars()}
    # Baris bisa berpindah posisi/serial di tengah CLI (job move atau
    # replace bersamaan): IP posisi lama tidak ditulis ke baris baru.
    fresh = await db.scalar(select(Onu).where(
        Onu.id == onu.id, Onu.deleted_at.is_(None))
        .execution_options(populate_existing=True))
    if fresh is not None:
        onu = fresh
    identity_unchanged = fresh is not None and (
        (getattr(onu, "pon_port_id", None), onu.onu_index,
         getattr(onu, "serial_number", None)) == identity)
    ip = parse_current_ip(report, mng_cfg, management_vlans)
    if ip and identity_unchanged:
        onu.ip_address = ip
    wan_ip = parse_wan_ip(report, mng_cfg, management_vlans)
    if wan_ip and identity_unchanged:
        onu.wan_ip_address = wan_ip
    # Dibaca sebelum commit: atribut expire setelah commit.
    saved, saved_wan = onu.ip_address, onu.wan_ip_address
    await log_activity(
        db, action="onu.read_ip_host", entity_type="onu", entity_id=str(onu.id),
        success=True, user_id=user.id, olt_id=onu.olt_id, onu_id=onu.id,
        raw_command=f"show gpon remote-onu ip-host {iface} ; show onu running config {iface}",
    )
    await db.commit()
    _refresh_ip_state[onu.id] = {"success_at": time.monotonic()}
    return {"ip_address": saved, "wan_ip_address": saved_wan}


def _int_field(body: dict, key: str, *, lo: int, hi: int) -> int:
    """Field int wajib dengan rentang — menggantikan akses body[...] mentah yang
    sebelumnya jadi KeyError/TypeError (500) bila field hilang atau bertipe salah."""
    v = body.get(key)
    if not isinstance(v, int) or isinstance(v, bool) or not lo <= v <= hi:
        raise ValidationError(f"{key} harus angka {lo}..{hi}, dapat {v!r}")
    return v


def _id_field(body: dict, key: str) -> int | None:
    """Field id opsional dari body bebas: None berarti tidak dikirim,
    selain itu wajib int (bukan bool/str/list) dalam rentang bigint
    (IdInt yang sama dengan skema terstruktur). Nilai salah tipe atau
    di atas bigint yang diteruskan ke db.get meledak DataError 500,
    bukan 422."""
    v = body.get(key)
    if v is None:
        return None
    if not isinstance(v, int) or isinstance(v, bool) \
            or not 1 <= v <= BIGINT_MAX:
        raise ValidationError(f"{key} harus angka id, dapat {v!r}")
    return v


def _bool_field(body: dict, key: str, default: bool) -> bool:
    v = body.get(key, default)
    if not isinstance(v, bool):
        raise ValidationError(f"{key} harus boolean, dapat {v!r}")
    return v


def _str_field(body: dict, key: str) -> str:
    v = body.get(key)
    if not isinstance(v, str) or v == "":
        raise ValidationError(f"{key} wajib diisi")
    return v


def _opt_str_field(body: dict, key: str, default: str | None = None) -> str | None:
    """Field string opsional: None berarti tidak dikirim, selain itu
    wajib string. Nilai mentah bertipe lain yang diteruskan ke builder
    meledak AttributeError/TypeError (500), dan password berupa list
    dulu lolos sampai repr list-nya masuk perintah CLI."""
    v = body.get(key)
    if v is None:
        return default
    if not isinstance(v, str):
        raise ValidationError(f"{key} harus teks, dapat {type(v).__name__}")
    return v


def _build_commands(kind: str, onu: Onu, pon: PonPort, body: dict,
                    vlan_numbers: list[int] | None = None,
                    previous_vlan_count: int | None = None,
                    previous_indices: list[int] | None = None) -> list[str]:
    """kind -> perintah vendor. Hanya ZTE (MVP); vendor lain ditolak di caller.

    Semua field wajib divalidasi di sini (bukan di builder yang memakai perbandingan
    mentah) supaya body hilang/salah tipe menjadi 422, bukan 500.
    """
    slot, port, idx = pon.slot, pon.port, onu.onu_index
    if idx is None:
        raise ValidationError("ONU belum punya onu_index di OLT")
    if kind == "attached-vlans":
        return za.build_attached_vlans(slot, port, idx, vlan_numbers or [],
                                       previous_count=previous_vlan_count,
                                       previous_indices=previous_indices)
    if kind == "eth-port":
        return za.build_eth_port(
            slot, port, idx, eth_port=_int_field(body, "port", lo=1, hi=24),
            enabled=_bool_field(body, "enabled", True),
            mode=_str_field(body, "mode"), vlan_id=body.get("vlan_id"),
            allowed_vlans=body.get("allowed_vlans"),
            dhcp=_opt_str_field(body, "dhcp", "none"))
    if kind == "wifi-port":
        return za.build_wifi_port(
            slot, port, idx, wifi_port=_int_field(body, "port", lo=1, hi=8),
            enabled=_bool_field(body, "enabled", True),
            mode=_str_field(body, "mode"), vlan_id=body.get("vlan_id"),
            allowed_vlans=body.get("allowed_vlans"),
            ssid=_opt_str_field(body, "ssid"),
            auth_mode=_opt_str_field(body, "auth_mode", "wpa2"),
            password=_opt_str_field(body, "password"),
            dhcp=_opt_str_field(body, "dhcp", "none"))
    if kind == "wifi-clear":
        return za.build_wifi_clear(slot, port, idx,
                                   wifi_port=_int_field(body, "port", lo=1, hi=8))
    if kind == "onu-type":
        return za.build_onu_type(slot, port, idx,
                                 onu_type=_str_field(body, "onu_type_name"))
    if kind == "mgmt-ip":
        return za.build_mgmt_ip_host(
            slot, port, idx, mode=_str_field(body, "mode"),
            vlan=body.get("_mgmt_vlan_number"),
            ip=_opt_str_field(body, "ip"),
            netmask=_opt_str_field(body, "netmask"),
            gateway=_opt_str_field(body, "gateway"),
            profile=body.get("_mgmt_profile"),
            wan_remote=body.get("wan_remote") is True)
    if kind == "onu-mode":
        # Catatan niat: urutan penuh keadaan tujuan. Eksekusi memakai
        # upsert driver terhadap keadaan perangkat.
        return za.build_onu_mode_omci_full(
            slot, port, idx, onu_mode=_str_field(body, "onu_mode"),
            wan_mode=_opt_str_field(body, "wan_mode") or "webpage",
            wan_vlan=body.get("wan_vlan"),
            pppoe_username=_opt_str_field(body, "pppoe_username"),
            pppoe_password=_opt_str_field(body, "pppoe_password"),
            wan_ip=_opt_str_field(body, "wan_ip"),
            subnet_mask=_opt_str_field(body, "subnet_mask"),
            gateway=_opt_str_field(body, "gateway"),
            dns=_opt_str_field(body, "dns"),
            wan_remote=body.get("wan_remote") is True)
    if kind in ("voip-enable", "voip-disable"):
        # Nomor/sandi SIP TIDAK punya sintaks OLT-CLI yang terbukti (hanya
        # `voip protocol sip|none`). Modal lama mengirim keduanya dan backend
        # membuangnya diam-diam — sekarang ditolak eksplisit (422) supaya tidak
        # ada yang mengira akun SIP sudah diprovisi. Modal baru sudah tidak
        # lagi mengirim field ini; penolakan ini menjaga pemanggil API langsung.
        for key in ("phone_number", "password"):
            value = body.get(key)
            if value is not None and not isinstance(value, str):
                # Nilai bertipe salah tidak boleh diabaikan diam-diam
                # seolah field tidak dikirim.
                raise ValidationError(f"VoIP {key} harus teks")
            if isinstance(value, str) and value.strip():
                raise ValidationError(
                    f"VoIP {key} tidak bisa diprovisi lewat CLI OLT: tidak ada "
                    "sintaks akun SIP yang terbukti; hanya protocol sip/none "
                    "yang didukung")
        return za.build_voip(slot, port, idx, enabled=kind == "voip-enable")
    if kind == "replace-sn":
        return za.build_replace_sn(slot, port, idx, onu_type=onu.onu_type or "ALL-ONT",
                                   new_sn=_str_field(body, "new_sn"))
    if kind == "move":
        return za.build_replace_sn(_int_field(body, "board", lo=1, hi=64),
                                   _int_field(body, "port", lo=1, hi=64), idx,
                                   onu_type=onu.onu_type or "ALL-ONT",
                                   new_sn=onu.serial_number)
    raise ValidationError(f"kind {kind} tidak punya pembangun perintah")


async def _identity_conflict(db: AsyncSession, kind: str, onu: Onu, body: dict,
                             target_pon_id: int | None, olt: Olt) -> str | None:
    """Bentrok identitas untuk replace-sn/move, dicek sesudah kunci baris
    diambil dan sekali lagi sesudah CLI sebelum commit (DRY: satu
    definisi bentrok untuk kedua titik). Mengembalikan pesan bentrok
    atau None."""
    if kind == "replace-sn":
        new_sn = normalize_serial(str(body.get("new_sn", "")))
        if new_sn and await onu_repo.exists_serial(
                db, onu.olt_id, new_sn, exclude_id=onu.id):
            return f"ONU {new_sn} sudah terdaftar di OLT ini"
    if kind == "move" and target_pon_id is not None:
        target = await db.get(PonPort, target_pon_id)
        if target is None:
            return "PON tujuan sudah tidak ada"
        capacity = target.max_onus or olt.max_onu_per_port
        used = (await db.execute(select(func.count(Onu.id)).where(
            Onu.pon_port_id == target.id, Onu.deleted_at.is_(None),
            Onu.id != onu.id))).scalar_one()
        if capacity and used >= capacity:
            return f"PON tujuan {target.slot}/{target.port} penuh ({used}/{capacity} ONU)"
        if onu.onu_index is not None and capacity and onu.onu_index > capacity:
            return (f"ONU ID {onu.onu_index} melebihi kapasitas PON tujuan "
                    f"{target.slot}/{target.port} ({capacity})")
        if onu.onu_index is not None:
            clash = (await db.execute(select(Onu.id).where(
                Onu.pon_port_id == target.id, Onu.onu_index == onu.onu_index,
                Onu.deleted_at.is_(None), Onu.id != onu.id))).scalars().first()
            if clash is not None:
                return (f"ONU ID {onu.onu_index} sudah terpakai di PON tujuan "
                        f"{target.slot}/{target.port}")
    return None


_LOCK_BUSY = object()


async def _lock_onu_row(db, onu_id: int, *, attempts: int):
    """Ambil kunci FOR UPDATE baris ONU dengan percobaan ulang terbatas.

    Mengembalikan baris ONU, None bila baris hilang/terhapus, atau
    _LOCK_BUSY bila kunci tetap dipegang sesudah semua percobaan.
    lock_timeout per percobaan 5 detik, jeda antar percobaan 1,5 detik:
    transaksi sinkron berkala yang memegang baris sebentar terserap,
    aksi bersamaan sungguhan tetap berakhir 409 oleh pemanggil.
    """
    for attempt in range(attempts):
        await db.execute(text("SET LOCAL lock_timeout = '5000'"))
        try:
            row = await db.scalar(select(Onu).where(
                Onu.id == onu_id, Onu.deleted_at.is_(None)).with_for_update())
            return row
        except DBAPIError:
            await db.rollback()
            if attempt + 1 < attempts:
                await asyncio.sleep(1.5)
    return _LOCK_BUSY


def _assert_built_identity(onu, built_identity) -> None:
    """Posisi ONU masih sama dengan yang dipakai membangun perintah?

    Perintah CLI menunjuk gpon-onu_1/<slot>/<port>:<idx> dari identitas
    saat pembangunan. Job move/replace yang selesai sesudahnya
    memindahkan ONU dan posisi lama bisa ditempati ONU lain: kirim
    perintah lama berarti menulis ke perangkat yang salah.
    """
    if (onu.pon_port_id, onu.onu_index, onu.serial_number) != built_identity:
        raise ConflictError(
            "ONU berpindah posisi atau berganti nomor seri; muat ulang lalu coba lagi")


async def _prepare_mgmt_ip(db: AsyncSession, onu, body: dict) -> dict:
    """Validasi + resolusi IP Manajemen (popup SmartOLT).

    VLAN wajib bertipe management di master OLT ini, profil tcont
    manajemen dicari dari katalog profil OLT, subnet boleh prefix atau
    netmask titik. Dipakai pintu enqueue (422 cepat) dan jalur eksekusi
    worker; hasil resolusi (_mgmt_vlan_number, _mgmt_profile) ikut di
    payload job supaya worker tidak menebak ulang.
    """
    mode = body.get("mode")
    if mode not in ("inactive", "dhcp", "static"):
        raise ValidationError("mode harus inactive, dhcp, atau static")
    raw_mask = body.get("netmask")
    if raw_mask is not None:
        if isinstance(raw_mask, int) and not isinstance(raw_mask, bool):
            prefix = raw_mask
        elif isinstance(raw_mask, str) and raw_mask.strip().isdigit():
            prefix = int(raw_mask.strip())
        else:
            prefix = None
        if prefix is not None:
            if not 0 <= prefix <= 32:
                raise ValidationError("prefix subnet harus 0 sampai 32")
            mask_int = (0xFFFFFFFF << (32 - prefix)) & 0xFFFFFFFF if prefix else 0
            body = {**body, "netmask": ".".join(
                str((mask_int >> s) & 0xFF) for s in (24, 16, 8, 0))}
    if mode != "inactive":
        vlan_master_id = _id_field(body, "vlan_id")
        vlan_row = await db.get(Vlan, vlan_master_id) if vlan_master_id else None
        # VLAN nonaktif (dinonaktifkan operator atau push gagal)
        # ditolak seperti semua jalur pemakai VLAN lain: dropdown
        # hanya menawarkan yang aktif, panggilan API langsung tidak
        # boleh memasang infrastruktur manajemen di VLAN mati.
        if vlan_row is None or vlan_row.is_active is False \
                or vlan_row.olt_id not in (None, onu.olt_id):
            raise ValidationError("VLAN manajemen tidak dikenal di OLT ini")
        if vlan_row.type != "management":
            raise ValidationError(
                f"VLAN {vlan_row.vlan_id} belum ditandai management; "
                "tandai dulu di halaman OLT VLAN")
        profile_name = None
        for pattern in ("%voipmng%", "%mgmt%", "%mng%"):
            # Hanya profil aktif (katalog yang sama dengan dropdown
            # otorisasi): profil nonaktif tidak pernah sampai ke
            # perangkat atau sudah dimatikan operator. Pilihan
            # deterministik bila beberapa cocok: arah upload (tcont
            # adalah hulu), khusus OLT ini mengalahkan global, lalu
            # id terkecil; limit(1) tanpa urutan mengikuti urutan
            # fisik baris DB yang bisa berubah sesudah vacuum.
            profile_name = await db.scalar(
                select(SpeedProfile.name).where(
                    SpeedProfile.name.ilike(pattern),
                    SpeedProfile.is_active.is_(True),
                    (SpeedProfile.olt_id == onu.olt_id)
                    | SpeedProfile.olt_id.is_(None))
                .order_by(
                    case((SpeedProfile.direction == "upload", 0), else_=1),
                    case((SpeedProfile.olt_id.is_(None), 1), else_=0),
                    SpeedProfile.id).limit(1))
            if profile_name:
                break
        if not profile_name and onu.download_speed_profile_id:
            profile_name = await db.scalar(
                select(SpeedProfile.name).where(
                    SpeedProfile.id == onu.download_speed_profile_id))
        if not profile_name:
            raise ValidationError(
                "Profil tcont manajemen tidak ditemukan di katalog OLT ini")
        body = {**body, "_mgmt_vlan_number": vlan_row.vlan_id,
                "_mgmt_profile": profile_name}
    if mode == "static":
        # Trio statis dinilai sebagai satu kesatuan sebelum job
        # dibuat (mask kontigu, gateway di subnet bila diisi, IP
        # bukan gateway/jaringan/broadcast) dan disimpan kanonis:
        # builder hanya memeriksa per-field, jadi trio mustahil
        # sebelumnya terpasang sebagai ip-host yang tidak
        # terjangkau sementara job sukses. Gateway kosong tetap
        # sah di sini (builder mengirim 0.0.0.0 = tanpa gateway).
        try:
            ip, netmask, gateway = normalize_static_ipv4(
                body.get("ip"), body.get("netmask") or "255.255.255.0",
                body.get("gateway"), ip_label="IP manajemen",
                gateway_required=False)
        except StaticIpv4Error as exc:
            raise ValidationError(str(exc)) from None
        body = {**body, "ip": ip, "netmask": netmask,
                "gateway": gateway}
        holder = await onu_repo.static_mgmt_ip_holder(
            db, onu.olt_id, ip, body["_mgmt_vlan_number"], onu.id)
        if holder:
            raise ValidationError(
                f"IP manajemen {ip} sudah dipakai ONU {holder} pada "
                f"VLAN manajemen {body['_mgmt_vlan_number']}; "
                "pilih IP lain")
    return body


_PPPOE_USER_RE = re.compile(r"^[A-Za-z0-9@._\-]{1,64}$")
# '?' dilarang: di CLI ZTE '?' membuka bantuan interaktif dan
# memotong perintah pppoe di tengah jalan (putaran 44 D-P2).
# Karakter kontrol eksplisit ditolak di sini juga: \s hanya menutup
# sebagian (tab/newline), sedangkan \x00-\x08, \x0e-\x1f, dan \x7f
# dulu lolos enqueue lalu ditolak builder _validate_cli_token di
# worker, jadi operator menerima job yang pasti gagal alih-alih
# 422 di pintu masuk (putaran 51).
_PPPOE_PASS_RE = re.compile(r"^[^\s;?\x00-\x1f\x7f]{1,64}$")


def _prepare_onu_mode(onu, body: dict) -> dict:
    """Validasi Mode ONU OMCI di pintu masuk (422 cepat di popup).

    Mengembalikan payload teresolusi untuk job onu_mode: wan_vlan
    terisi dari body atau nilai ONU sekarang, old_vlan untuk upsert
    L2, wan_remote boolean dari pilihan akses jarak jauh formulir.
    """
    onu_mode = str(body.get("onu_mode") or "").lower()
    if onu_mode not in ("routing", "bridging"):
        raise ValidationError("onu_mode harus routing atau bridging")
    wan_vlan = body.get("wan_vlan") or onu.wan_vlan
    if not isinstance(wan_vlan, int) or isinstance(wan_vlan, bool) \
            or not 1 <= wan_vlan <= 4094:
        raise ValidationError("WAN VLAN wajib dipilih (1-4094)")
    remote = str(body.get("wan_remote_access")
                 or ("any" if body.get("wan_remote") is True else "disabled")
                 ).lower()
    if remote == "acl":
        raise ValidationError(
            "Akses jarak jauh hanya dari IP di Remote ACL belum "
            "didukung; pilih Mati atau Dari mana saja")
    if remote not in ("disabled", "any"):
        raise ValidationError("wan_remote_access tidak dikenal")
    payload = {
        "onu_mode": onu_mode, "wan_vlan": wan_vlan,
        "_old_wan_vlan": onu.wan_vlan,
        "wan_remote": remote == "any",
        # Metode eksplisit: tanpa ini run_action via_job menebak
        # metode ONU dan job OMCI berbelok ke ACS.
        "config_method": "omci",
    }
    if onu_mode == "bridging":
        return payload
    wan_mode = str(body.get("wan_mode") or "").lower()
    if wan_mode not in ("webpage", "dhcp", "static", "pppoe"):
        raise ValidationError(
            "wan_mode harus webpage, dhcp, static, atau pppoe")
    payload["wan_mode"] = wan_mode
    if wan_mode == "pppoe":
        user = body.get("pppoe_username")
        password = body.get("pppoe_password")
        if not isinstance(user, str) or not _PPPOE_USER_RE.match(user):
            raise ValidationError("Nama pengguna PPPoE tidak valid")
        if not isinstance(password, str) or not _PPPOE_PASS_RE.match(password):
            raise ValidationError("Kata sandi PPPoE tidak valid")
        payload["pppoe_username"] = user
        payload["pppoe_password"] = password
    if wan_mode == "static":
        # Trio dinilai sebagai satu kesatuan (mask kontigu, gateway
        # di subnet, IP bukan gateway/jaringan/broadcast) dan
        # disimpan kanonis: per-field saja meloloskan trio mustahil
        # yang baru gagal di perangkat atau terpasang tidak
        # terjangkau (putaran 55).
        try:
            wan_ip, subnet_mask, gateway = normalize_static_ipv4(
                body.get("wan_ip"), body.get("subnet_mask"),
                body.get("gateway"), ip_label="Alamat IP WAN")
        except StaticIpv4Error as exc:
            raise ValidationError(str(exc)) from None
        payload["wan_ip"] = wan_ip
        payload["subnet_mask"] = subnet_mask
        payload["gateway"] = gateway
        dns = body.get("dns")
        if dns:
            try:
                payload["dns"] = normalize_ipv4(dns, "DNS")
            except StaticIpv4Error as exc:
                raise ValidationError(str(exc)) from None
    return payload


async def _reject_duplicate_static_wan_ip(db: AsyncSession, onu,
                                          payload: dict) -> None:
    """IP WAN statis tidak boleh dipakai dua ONU di VLAN yang sama.

    Dicek di pintu enqueue (422 cepat) dan di jalur eksekusi worker
    sebelum perintah dikirim: job lain bisa memasang IP yang sama
    selagi job ini antre.
    """
    if payload.get("wan_mode") != "static" or not payload.get("wan_ip"):
        return
    holder = await onu_repo.static_wan_ip_holder(
        db, onu.olt_id, payload["wan_ip"], payload["wan_vlan"], onu.id)
    if holder:
        raise ValidationError(
            f"Alamat IP WAN {payload['wan_ip']} sudah dipakai ONU "
            f"{holder} pada VLAN {payload['wan_vlan']}; pilih IP lain")


def _raise_for_failed_result(result: dict, fallback: str) -> None:
    """Kegagalan run_action menjadi galat job dengan sebab yang benar.

    result.transient (kegagalan sesaat driver, mis. write timeout)
    adalah DriverError supaya worker me-retry job idempoten ini
    dengan backoff; hanya penolakan deterministik perangkat yang
    permanen (CommandRejectedError). Pola sama dengan result_error
    di drivers/errors.py untuk DriverResult (putaran 44 C-P1).
    """
    detail = result.get("detail") or fallback
    if result.get("transient"):
        raise DriverError(detail)
    raise CommandRejectedError(detail)


async def run_onu_mode_job(db: AsyncSession, job, driver) -> dict:
    """Handler worker job onu_mode: eksekusi run_action yang sama."""
    user = await db.get(User, job.created_by) if job.created_by else None
    if user is None:
        raise DriverError("Aktor job Mode ONU tidak ditemukan")
    payload = dict(job_payload(job))
    payload["confirm"] = True
    result = await run_action(db, job.onu_id, "onu-mode", payload, user,
                              via_job=True)
    if not result.get("ok"):
        _raise_for_failed_result(result, "Mode ONU gagal")
    return {"ok": True, "detail": result.get("detail", "")}


async def run_mgmt_ip_job(db: AsyncSession, job, driver) -> dict:
    """Handler worker job onu_mgmt_ip: eksekusi run_action yang sama.

    Aktor dari created_by job (operator yang menekan Simpan) supaya
    log aktivitas dan cek cakupan tetap atas nama operator itu.
    Kegagalan aksi menjadi kegagalan job dengan sebab yang sama.
    """
    user = await db.get(User, job.created_by) if job.created_by else None
    if user is None:
        raise DriverError("Aktor job IP Manajemen tidak ditemukan")
    payload = dict(job_payload(job))
    payload["confirm"] = True
    result = await run_action(db, job.onu_id, "mgmt-ip", payload, user,
                              via_job=True)
    if not result.get("ok"):
        # success False tidak selalu penolakan deterministik: hasil
        # driver bertanda transient (write timeout, sesi putus di
        # tengah) adalah kegagalan sesaat yang layak di-retry worker;
        # _raise_for_failed_result membedakan keduanya (C-P1).
        _raise_for_failed_result(result, "IP Manajemen gagal")
    return {"ok": True, "detail": result.get("detail", "")}


async def run_action(db: AsyncSession, onu_id: int, kind: str, body: dict,
                     user: User, *, via_job: bool = False) -> dict:
    """Satu pintu POST /api/onus/{id}/actions/{kind}.

    via_job=True hanya dari handler worker job onu_mgmt_ip: kind yang
    biasanya diantrekan dieksekusi langsung di sini, dan kunci tulis
    OLT tidak diambil ulang karena worker sudah memegangnya.
    """
    # Cakupan dulu: ONU di luar scope menjawab 404 sebelum 501/403
    # membocorkan keberadaan kind untuk id di luar cakupan (R10-3).
    onu, pon = await _onu_and_pon(db, onu_id, user)

    def _conflict(message: str) -> Exception:
        # Bentrok sesaat (kunci baris sibuk, identitas berpindah di
        # tengah aksi): jalur job menerjemahkannya menjadi
        # DriverError supaya worker me-retry dengan backoff, bukan
        # menutup job permanen; jalur HTTP langsung tetap 409
        # ConflictError untuk operator (putaran 44 C-P2).
        return DriverError(message) if via_job else ConflictError(message)
    # Mode ONU/Setup WAN dua jalur (keputusan pemilik 2026-12-04):
    # metode TR-069 mengubah WAN lewat ACS sebagai job set-params
    # section wan_mode; metode OMCI memakai sintaks produksi SmartOLT
    # (pppoe 1, ip-host 1) sebagai job onu_mode di bawah.
    if kind == "onu-mode" and onu.config_method == "tr069" \
            and str(body.get("config_method") or onu.config_method).lower() == "tr069":
        if user.role not in MANAGERS:
            raise ForbiddenError("Aksi onu-mode butuh role manager")
        ensure_confirmed(kind, body)
        from app.services import tr069_service
        fields = {
            "onu_mode": body.get("onu_mode"),
            "wan_mode": body.get("wan_mode"),
            "wan_vlan": body.get("wan_vlan"),
            "pppoe_username": body.get("pppoe_username"),
            "pppoe_password": body.get("pppoe_password"),
            "wan_ip": body.get("wan_ip"),
            "subnet_mask": body.get("subnet_mask"),
            "gateway": body.get("gateway"),
            "dns": body.get("dns"),
        }
        # NAT hanya dikirim bila pemanggil menyebutnya eksplisit:
        # default True memaksa NATEnabled menyala pada setiap
        # penerapan mode walau modal tidak pernah menanyakannya.
        if "nat" in body:
            fields["nat"] = body.get("nat")
        job_id = await tr069_service.enqueue_action(
            db, onu.id, "set-params",
            {"section": "wan_mode", "fields": fields}, user)
        return {"ok": True, "executed": False, "job_id": job_id,
                "detail": f"job tr069_set_params #{job_id} dibuat",
                "commands": []}
    if kind in za.UNSUPPORTED_KINDS:
        raise NotSupportedError(za.UNSUPPORTED_KINDS[kind])
    if kind not in za.SUPPORTED_KINDS:
        raise NotFoundError(f"kind {kind} tidak dikenal")
    if kind in MANAGER_KINDS and user.role not in MANAGERS:
        raise ForbiddenError(f"Aksi {kind} butuh role manager")
    ensure_confirmed(kind, body)

    # external-id: kolom DB saja, tidak menyentuh perangkat.
    if kind == "external-id":
        from pydantic import ValidationError as PydanticValidationError

        from app.schemas.onu import OnuInfoBody
        try:
            info = OnuInfoBody.model_validate({"external_id": body.get("external_id")})
        except PydanticValidationError as exc:
            # Tanpa ini, external_id >50 karakter jadi 500 (bukan AppError).
            # Ringkasan tanpa gema input, sama seperti handler 422 global.
            raise ValidationError(format_validation_errors(exc.errors())) from exc
        await onu_service.update_info_by_id(db, onu.id, info, user)
        return {"ok": True, "executed": False, "detail": "external_id disimpan di DB",
                "commands": []}

    # Kind yang sudah punya job: pakai ulang, jangan duplikasi alur.
    if kind in JOB_KINDS and not via_job:
        payload: dict | None = None
        if kind in ("disable", "enable"):
            payload = {"enabled": kind == "enable"}
        elif kind == "speed-profile":
            payload = {"download_speed_profile_id": _id_field(body, "download_profile"),
                       "upload_speed_profile_id": _id_field(body, "upload_profile")}
        elif kind == "replace-sn":
            new_sn = body.get("new_sn")
            if not isinstance(new_sn, str) or not new_sn.strip():
                raise ValidationError("new_sn wajib diisi")
            payload = {"serial_number": new_sn,
                       "onu_type": body.get("onu_type_name")}
        elif kind == "move":
            board = _int_field(body, "board", lo=1, hi=64)
            port = _int_field(body, "port", lo=1, hi=64)
            target = (await db.execute(select(PonPort).where(
                PonPort.olt_id == onu.olt_id, PonPort.slot == board,
                PonPort.port == port))).scalar_one_or_none()
            if target is None:
                raise NotFoundError(
                    f"PON tujuan {board}/{port} tidak ditemukan di OLT ini")
            payload = {"pon_port_id": target.id}
        elif kind == "delete":
            # Alasan hapus dari popup (prototipe 2026-12-02); divalidasi di
            # _validate_job_payload (other wajib rincian). Tipe dicek di
            # sini: reason berbentuk list meledak TypeError (unhashable)
            # pada cek `in DELETE_REASONS`, bukan 422.
            reason = body.get("reason")
            details = body.get("details")
            if reason is not None and not isinstance(reason, str):
                raise ValidationError("reason harus teks")
            if details is not None and not isinstance(details, str):
                raise ValidationError("details harus teks")
            payload = {"reason": reason, "details": details}
        elif kind == "mgmt-ip":
            # Validasi penuh di pintu masuk (422 cepat di popup), lalu
            # payload teresolusi yang sama dieksekusi worker.
            payload = await _prepare_mgmt_ip(db, onu, body)
        elif kind == "onu-mode":
            payload = _prepare_onu_mode(onu, body)
            await _reject_duplicate_static_wan_ip(db, onu, payload)
        job_id = await onu_service.enqueue_onu_job(
            db, onu.serial_number, JOB_KINDS[kind], user, payload)
        return {"ok": True, "executed": False, "job_id": job_id,
                "detail": f"job {JOB_KINDS[kind]} #{job_id} dibuat", "commands": []}

    olt = await db.get(Olt, onu.olt_id)
    if olt is None or getattr(olt, "deleted_at", None) is not None:
        raise NotFoundError(f"OLT {onu.olt_id} not found")
    if getattr(olt, "is_active", True) is False:
        # Aksi langsung menulis ke perangkat tanpa melewati worker:
        # gate OLT nonaktif harus ada di sini, bukan hanya di enqueue
        # job. Kind berbasis job di atas sudah melewati gate yang sama
        # di enqueue_onu_job.
        raise ConflictError(f"OLT {olt.id} nonaktif; aktifkan dulu sebelum antre job")
    if olt.vendor != "zte":
        raise NotSupportedError(f"Vendor {olt.vendor} belum didukung untuk aksi {kind}")

    # Gate config_state, konsisten dengan jalur job: ONU yang sedang "configuring"
    # (authorize berjalan) tidak boleh ditimpa aksi langsung — perintahnya bisa hilang
    # saat authorize selesai. ONU "failed" tetap diizinkan: aksi langsung justru jalur
    # perbaikan untuk config yang gagal, dan memblokirnya akan mengunci ONU itu.
    if onu.config_state == "configuring":
        raise ValidationError(
            "ONU sedang dikonfigurasi (authorize berjalan); tunggu sampai selesai")

    vlan_numbers = None
    previous_vlan_count = None
    previous_indices = None
    if kind == "attached-vlans":
        # Body bebas: vlans wajib daftar nomor. vlans=5 meledak TypeError
        # saat diiterasi dan anggota [["x"]] meledak TypeError unhashable
        # pada cek `in known` — keduanya 500, harus 422.
        raw_vlans = body.get("vlans")
        if raw_vlans is None:
            wanted: list[int] = []
        elif not isinstance(raw_vlans, list):
            raise ValidationError("vlans harus daftar nomor VLAN")
        else:
            wanted = []
            for n in raw_vlans:
                if isinstance(n, int) and not isinstance(n, bool):
                    wanted.append(n)
                elif isinstance(n, str) and n.isascii() and n.isdigit():
                    wanted.append(int(n))
                else:
                    raise ValidationError("vlans harus daftar nomor VLAN (angka)")
        vlans = await onu_repo.list_vlans(db, onu.olt_id, scope_olt_ids(user))
        # service_vlan_ids adalah JSONB dari sinkron perangkat: anggota
        # korup (string nonangka, null, bool) tidak boleh meledak jadi
        # 500 lewat int(n). Hanya nomor VLAN sah yang dihitung sebagai
        # terpasang; sisanya bukan VLAN yang bisa dipertahankan.
        existing = {n for n in (onu.service_vlan_ids or [])
                    if isinstance(n, int) and not isinstance(n, bool)
                    and 1 <= n <= 4094}
        # VLAN yang sudah terpasang di perangkat boleh dipertahankan walau belum
        # terdaftar di master — kalau tidak, ONU dengan VLAN device-only tidak bisa
        # diubah sama sekali, padahal UI menjanjikan VLAN tersembunyi dipertahankan.
        # Ini TIDAK membuka penambahan VLAN baru sembarangan: yang diizinkan di luar
        # master hanyalah yang memang sudah ada di `service_vlan_ids` ONU ini.
        known = {v.vlan_id for v in vlans} | existing
        unknown = [n for n in wanted if n not in known]
        if unknown:
            raise ValidationError(f"VLAN belum terdaftar di OLT ini: {unknown}")
        # Simpan hasil validate (dedup + urut), bukan wanted mentah, supaya DB persis
        # sama dengan perintah yang dikirim.
        try:
            vlan_numbers = za.validate_vlans(wanted)
        except (ValueError, TypeError) as exc:
            raise ValidationError(str(exc)) from exc
        # VLAN management tidak boleh DITAMBAH lewat API ini, meski UI menyembunyikannya.
        # Pengecualian: yang memang sudah terpasang (hidden preservation) boleh
        # dipertahankan — menolaknya akan membuat modal attached-vlans tidak bisa
        # disimpan sama sekali untuk ONU yang punya VLAN management.
        management = {v.vlan_id for v in vlans if v.type == "management"}
        new_management = [n for n in vlan_numbers if n in management and n not in existing]
        if new_management:
            raise ValidationError(
                f"VLAN management tidak boleh ditambahkan ke ONU: {new_management}")
        # VLAN BARU yang ditambahkan wajib punya jalan keluar uplink
        # (gerbang yang sama dengan authorize): VLAN yang sudah
        # terpasang dipertahankan tanpa gerbang.
        master_by_number = {v.vlan_id: v for v in vlans}
        for n in vlan_numbers:
            if n in existing:
                continue
            master = master_by_number.get(n)
            if master is not None:
                await onu_service.require_vlan_egress(
                    db, master, onu.olt_id, exclude_onu_id=onu.id)
        previous_vlan_count = len(existing)
        # Indeks service-port nyata dari sinkron inventaris. Pengurangan
        # tanpa indeks nyata bisa meninggalkan service-port tidak
        # kontigu meneruskan VLAN lama: tolak jujur sampai sinkron
        # berikutnya mencatat indeksnya.
        raw_indices = onu.service_port_indices
        previous_indices = None
        if isinstance(raw_indices, list):
            previous_indices = [n for n in raw_indices
                                if isinstance(n, int) and not isinstance(n, bool)
                                and 1 <= n <= 512]
        if len(vlan_numbers) < len(existing) and previous_indices is None:
            raise ValidationError(
                "Indeks service-port ONU ini belum tercatat dari perangkat; "
                "sinkronkan OLT dulu sebelum mengurangi VLAN")
    if kind in ("eth-port", "wifi-port"):
        # VLAN port harus dikenal di master OLT ini dan bukan VLAN management.
        # Sebelumnya hanya rentang 1..4094 yang dicek, jadi VLAN management / VLAN
        # OLT lain / VLAN belum terdaftar bisa dipasang lewat API langsung.
        vlans = await onu_repo.list_vlans(db, onu.olt_id, scope_olt_ids(user))
        by_number = {v.vlan_id: v for v in vlans}
        for label, value in (("vlan_id", body.get("vlan_id")),):
            if value is not None:
                if not isinstance(value, int) or isinstance(value, bool):
                    raise ValidationError(f"{label} harus nomor VLAN (angka)")
                row = by_number.get(value)
                if row is None:
                    raise ValidationError(f"VLAN {value} tidak terdaftar di OLT ini")
                if row.type == "management":
                    raise ValidationError(f"VLAN {value} adalah VLAN management")
                await onu_service.require_vlan_egress(db, row, onu.olt_id)
        allowed = body.get("allowed_vlans")
        # allowed_vlans hanya dipakai builder pada mode trunk/hybrid;
        # mode lain mengabaikannya, jadi validasinya pun hanya di sana.
        if allowed is not None and body.get("mode") in ("trunk", "hybrid"):
            if not isinstance(allowed, list):
                raise ValidationError("allowed_vlans harus daftar angka")
            # Trunk/hybrid dengan allowed kosong tidak punya perintah hapus yang
            # terbukti, jadi kirimannya hanya akan diam-diam mempertahankan daftar
            # lama — tolak di sini daripada menyesatkan.
            if len(allowed) == 0:
                raise ValidationError(
                    "Mode trunk/hybrid butuh minimal satu allowed VLAN")
            for n in allowed:
                if not isinstance(n, int) or isinstance(n, bool):
                    raise ValidationError("allowed_vlans harus daftar angka")
            # Dedup + batas 32 SEBELUM loop egress: daftar mentah berisi
            # ratusan ribu duplikat dulu menjalankan query egress per
            # item dan menahan koneksi pool.
            try:
                allowed_numbers = za.validate_vlans(allowed)
            except (ValueError, TypeError) as exc:
                raise ValidationError(str(exc)) from exc
            for n in allowed_numbers:
                row = by_number.get(n)
                if row is None:
                    raise ValidationError(f"VLAN {n} tidak terdaftar di OLT ini")
                if row.type == "management":
                    raise ValidationError(f"VLAN {n} adalah VLAN management")
                await onu_service.require_vlan_egress(db, row, onu.olt_id)
    if kind == "onu-type":
        # onu_type_id "abc"/true diteruskan ke db.get meledak DataError
        # 22P02 / memilih tipe 1 diam-diam; wajib int di sini.
        type_id = _id_field(body, "onu_type_id")
        onu_type = await db.get(OnuType, type_id) if type_id else None
        if onu_type is None:
            raise ValidationError("onu_type_id tidak dikenal")
        # config_options sudah memfilter tipe nonaktif, tapi API langsung bisa
        # melewatinya — tolak di sini seperti speed profile (`is False`, bukan
        # `not`, supaya objek tanpa atribut is_active tidak salah ditolak).
        if onu_type.is_active is False:
            raise ValidationError("Tipe ONU nonaktif tidak bisa diterapkan")
        body = {**body, "onu_type_name": onu_type.name}
    if kind == "mgmt-ip":
        body = await _prepare_mgmt_ip(db, onu, body)
    if kind == "onu-mode":
        body = _prepare_onu_mode(onu, body)
        await _reject_duplicate_static_wan_ip(db, onu, body)
    # Pre-check bentrok SEBELUM perintah dikirim ke perangkat: kalau dicek sesudah,
    # perangkat sudah berubah tapi commit DB gagal (unique index) dan keduanya menyimpang.
    if kind == "replace-sn":
        raw_sn = body.get("new_sn")
        if not isinstance(raw_sn, str) or not is_valid_serial(raw_sn):
            raise ValidationError(
                "Serial number baru tidak valid (alfanumerik 8-20 karakter)")
        new_sn = normalize_serial(raw_sn)
        if new_sn == normalize_serial(onu.serial_number):
            raise ValidationError("Serial number baru sama dengan yang sekarang")
        if new_sn and await onu_repo.exists_serial(db, onu.olt_id, new_sn):
            raise ValidationError(f"ONU {new_sn} sudah terdaftar di OLT ini")
    target_pon_id = None
    if kind == "move":
        board, port = body.get("board"), body.get("port")
        if not isinstance(board, int) or isinstance(board, bool) \
                or not isinstance(port, int) or isinstance(port, bool):
            raise ValidationError("move butuh board dan port (angka PON tujuan)")
        target = (await db.execute(select(PonPort).where(
            PonPort.olt_id == onu.olt_id, PonPort.slot == board, PonPort.port == port
        ))).scalars().first()
        if target is None:
            raise ValidationError("PON tujuan belum tersinkron di database OLT ini")
        # PON tujuan yang tidak aktif atau penuh tidak bisa menerima ONU
        # pindahan: tolak sebelum perintah dikirim, bukan gagal di
        # perangkat sesudah ONU terlanjur dilepas dari PON asalnya.
        if (target.oper_state or "").lower() == "down":
            raise ValidationError(
                f"PON tujuan {board}/{port} tidak aktif di perangkat")
        capacity = target.max_onus or olt.max_onu_per_port
        used = (await db.execute(select(func.count(Onu.id)).where(
            Onu.pon_port_id == target.id, Onu.deleted_at.is_(None)
        ))).scalar_one()
        if capacity and used >= capacity:
            raise ValidationError(
                f"PON tujuan {board}/{port} penuh ({used}/{capacity} ONU)")
        if onu.onu_index is not None and capacity and onu.onu_index > capacity:
            raise ValidationError(
                f"ONU ID {onu.onu_index} melebihi kapasitas PON tujuan {board}/{port} ({capacity})")
        target_pon_id = target.id
        if onu.onu_index is not None:
            clash = (await db.execute(select(Onu).where(
                Onu.pon_port_id == target.id, Onu.onu_index == onu.onu_index,
                Onu.deleted_at.is_(None), Onu.id != onu.id
            ))).scalars().first()
            if clash is not None:
                raise ValidationError(
                    f"ONU ID {onu.onu_index} sudah terpakai di PON tujuan {board}/{port}")

    # Identitas posisi yang dipakai membangun perintah: perintah CLI
    # menunjuk gpon-onu_1/<slot>/<port>:<idx> dari nilai ini. Sesudah
    # kunci baris dan sebelum kirim, identitas wajib sama; job
    # move/replace yang selesai di antaranya memindahkan ONU dan
    # posisi lama bisa sudah ditempati ONU pelanggan lain.
    built_identity = (onu.pon_port_id, onu.onu_index, onu.serial_number)
    try:
        commands = _build_commands(kind, onu, pon, body, vlan_numbers,
                                   previous_vlan_count=previous_vlan_count,
                                   previous_indices=previous_indices)
    except CommandValidationError as exc:
        # Hanya penolakan validasi pembangun perintah yang menjadi 422.
        # ValueError/TypeError/AttributeError lain adalah bug pemrograman:
        # biarkan naik sebagai 500 tercatat, jangan samarkan jadi galat
        # klien (sebelumnya semua disapu ke ValidationError tanpa log).
        raise ValidationError(str(exc)) from exc

    onu_service.ensure_writes_allowed()
    safe = redact_commands(commands)

    # Kunci baris sebelum CLI: akhiri transaksi baca pre-check, lalu ambil
    # FOR UPDATE pada baris ONU (dan PON tujuan untuk move) di transaksi
    # pendek yang hanya menahan kunci selama CLI + cek ulang + commit.
    # Tanpa kunci, job authorize worker bisa mendaftarkan serial baru
    # yang sama atau mengisi slot PON tujuan selama CLI berjalan, lalu
    # commit menabrak indeks unik sesudah perangkat terlanjur berubah.
    await db.commit()
    # Kunci baris dicoba ulang beberapa kali: transaksi sinkron berkala
    # memegang baris ONU sebentar, dan tabrakan sesaat itu tidak layak
    # menjadi 409 untuk operator (terbukti live 2026-12-04). Aksi tulis
    # bersamaan yang sungguhan tetap berakhir 409 sesudah percobaan habis.
    locked = await _lock_onu_row(db, onu.id, attempts=4)
    if locked is _LOCK_BUSY:
        raise _conflict(
            "ONU sedang diubah aksi lain; coba lagi sesaat lagi")
    if locked is None:
        raise _conflict("ONU sudah berubah atau terhapus; muat ulang lalu coba lagi")
    onu = locked
    try:
        _assert_built_identity(onu, built_identity)
    except ConflictError as exc:
        await db.rollback()
        raise _conflict(str(exc)) from exc
    if target_pon_id is not None:
        await db.scalar(select(PonPort.id).where(
            PonPort.id == target_pon_id).with_for_update())
    conflict = await _identity_conflict(db, kind, onu, body, target_pon_id, olt)
    if conflict:
        await db.rollback()
        raise ValidationError(conflict)
    # Log niat sebelum CLI, lalu commit: proses API yang mati sesudah
    # perangkat berubah tetap meninggalkan jejak audit perintah yang
    # dikirim. Commit melepas kunci baris selama CLI; kunci diambil
    # lagi untuk tulis balik dan cek bentrok sesudah CLI menutup
    # jendela balapannya.
    await log_activity(
        db, action=f"onu.action.{kind}.intent", entity_type="onu",
        entity_id=str(onu.id), success=True, user_id=user.id,
        olt_id=onu.olt_id, onu_id=onu.id,
        raw_command=" ; ".join(safe))
    await db.commit()

    from app.drivers.factory import build_driver

    driver = build_driver(olt)
    # Aksi langsung ini menulis konfigurasi perangkat, jadi wajib memegang
    # kunci sesi tulis yang sama dengan job tulis worker (DECISIONS.md:
    # tulis serial satu sesi config). Tanpa kunci, sesi config dari proses
    # API bisa menyisip di tengah sesi config worker ke OLT yang sama.
    # Kunci tulis per ONU ikut wajib (putaran 80): kunci CLI hanya
    # menserialkan kanal CLI, sedangkan job ACS pengubah perangkat
    # (set-params/reboot/reset) berjalan tanpa sesi CLI dan hanya
    # memegang kunci ONU worker — tanpa kunci ONU di sini aksi
    # langsung bisa mengubah WAN/perangkat yang sama bersamaan
    # dengan job ACS itu. Urutan kunci ONU lalu CLI sama dengan
    # worker. via_job: worker sudah memegang kedua kunci selama
    # handler berjalan; mengambil try-lock lagi di sini pasti gagal.
    async with contextlib.AsyncExitStack() as lock_stack:
        if not via_job:
            if not await lock_stack.enter_async_context(
                    onu_write_lock(onu.id)):
                raise _conflict(
                    "ONU sedang diubah aksi lain; coba lagi sesaat lagi")
            if not await lock_stack.enter_async_context(olt_cli_lock(
                    device_key(getattr(olt, "host", None), olt.id,
                               getattr(olt, "cli_port", None),
                               getattr(olt, "snmp_port", None)))):
                raise ConflictError(
                    "OLT sedang dipakai sesi tulis lain; coba lagi sesaat lagi")
        # Commit log niat melepas kunci baris selama menunggu kunci
        # tulis ini: baca ulang identitas di dalam kunci tulis, tepat
        # sebelum kirim. Job tulis worker memegang kunci yang sama
        # selama menulis perangkat, jadi posisi tidak bisa berubah
        # di antara cek ini dan pengiriman.
        fresh = await db.scalar(select(Onu).where(
            Onu.id == onu.id, Onu.deleted_at.is_(None))
            .execution_options(populate_existing=True))
        if fresh is None:
            raise _conflict(
                "ONU berpindah posisi atau berganti nomor seri; muat ulang lalu coba lagi")
        try:
            _assert_built_identity(fresh, built_identity)
        except ConflictError as exc:
            raise _conflict(str(exc)) from exc
        onu = fresh
        try:
            # security-mgmt (Akses Remote WAN) tidak didukung sebagian ONT:
            # kegagalannya dilewati dengan catatan, inti IP Manajemen tetap
            # dinilai dari perintah ip-host/infrastruktur.
            if kind == "mgmt-ip":
                # Upsert terhadap keadaan perangkat: driver membaca
                # running-config ONU dan mengirim selisihnya saja.
                # commands di atas tetap jadi catatan niat (keadaan
                # tujuan penuh) di log intent.
                result = await driver.set_mgmt_ip_host(
                    pon.slot, pon.port, onu.onu_index,
                    mode=body.get("mode"),
                    vlan=body.get("_mgmt_vlan_number"),
                    ip=body.get("ip"), netmask=body.get("netmask"),
                    gateway=body.get("gateway"),
                    profile=body.get("_mgmt_profile"),
                    wan_remote=body.get("wan_remote") is True)
            elif kind == "onu-mode":
                result = await driver.set_onu_mode_omci(
                    pon.slot, pon.port, onu.onu_index,
                    onu_mode=body.get("onu_mode"),
                    wan_mode=body.get("wan_mode") or "webpage",
                    wan_vlan=body.get("wan_vlan"),
                    old_vlan=body.get("_old_wan_vlan"),
                    pppoe_username=body.get("pppoe_username"),
                    pppoe_password=body.get("pppoe_password"),
                    wan_ip=body.get("wan_ip"),
                    subnet_mask=body.get("subnet_mask"),
                    gateway=body.get("gateway"), dns=body.get("dns"),
                    wan_remote=body.get("wan_remote") is True)
            else:
                result = await driver.run_onu_commands(commands)
        except Exception as exc:
            if is_session_refusal(exc):
                if via_job:
                    # Jalur job: biarkan SessionRefusedError naik apa
                    # adanya supaya worker menunda job sampai sesi
                    # lain selesai (keputusan pemilik 2026-12-02).
                    # ConflictError adalah galat permanen di worker.
                    raise
                raise ConflictError(
                    "OLT menolak sesi tulis baru; coba lagi sesaat lagi") from exc
            if isinstance(exc, (TimeoutError, OSError, EOFError)) \
                    and not isinstance(exc, DriverError):
                raise DriverError(
                    "Gagal mengirim perintah ke OLT: perangkat tidak menjawab") from exc
            raise
    # Ambil lagi kunci baris untuk tulis balik (kunci dilepas commit log
    # niat sebelum CLI). Baris hilang sesudah perangkat berubah adalah
    # bentrok jujur 409, bukan tulis balik ke baris yang sudah tidak ada.
    relocked = await _lock_onu_row(db, onu.id, attempts=6)
    if relocked is _LOCK_BUSY:
        # Perangkat sudah berubah: retry job menjalankan upsert yang
        # idempoten (selisih kosong) lalu tulis balik menyusul.
        raise _conflict(
            "Perangkat sudah berubah, tetapi ONU sedang diubah aksi lain; "
            "sinkronkan OLT lalu periksa ONU ini")
    if relocked is None:
        raise _conflict(
            "Perangkat sudah berubah, tetapi ONU sudah terhapus; "
            "sinkronkan OLT lalu periksa ONU ini")
    onu = relocked
    # Cek ulang bentrok sesudah CLI, sebelum tulis balik DB: kunci baris
    # menahan update baris ONU ini, tetapi baris BARU (authorize bersamaan
    # dengan serial yang sama) tidak terhalang kunci itu. Bila bentrok
    # muncul sekarang, perangkat sudah berubah sedangkan DB tidak boleh
    # mengklaim identitas yang bentrok: jawab 409 jujur bahwa perangkat
    # sudah berubah dan perlu sinkron, bukan 409 indeks unik generik.
    if result.success:
        conflict = await _identity_conflict(db, kind, onu, body, target_pon_id, olt)
        if conflict:
            await log_activity(
                db, action=f"onu.action.{kind}", entity_type="onu",
                entity_id=str(onu.id), success=False, user_id=user.id,
                olt_id=onu.olt_id, onu_id=onu.id,
                raw_command=result.raw_command,
                raw_output=_redact_secrets(result.raw_output or ""),
                after={"device_changed": True, "needs_sync": True,
                       "conflict": conflict})
            await db.commit()
            raise _conflict(
                "Perangkat sudah berubah, tetapi data berubah bersamaan "
                f"({conflict}). Sinkronkan OLT lalu periksa ONU ini")
    # Perintah "Update attached VLANs" SUKSES = daftar service-port ONU sekarang persis
    # `vlan_numbers` (build_attached_vlans menulis satu service-port per VLAN). Simpan
    # langsung supaya modal dibuka ulang sudah tercentang benar tanpa menunggu siklus
    # sync 15 menit. Hanya saat sukses — kalau OLT menolak, DB tidak boleh mengklaim.
    if kind == "attached-vlans" and result.success and vlan_numbers is not None:
        onu.service_vlan_ids = list(vlan_numbers)
        onu.service_port_indices = list(range(1, len(vlan_numbers) + 1))
        # Konsistensi dua jalur, arah kebalikan dari set_onu_vlan: bila VLAN
        # primer dihapus dari daftar attached, primer tidak boleh lagi menunjuk
        # VLAN yang sudah tidak terpasang. Aturannya: pakai VLAN pertama yang
        # tersisa di daftar (urutan hasil validate_vlans) bila ada baris masternya
        # (diutamakan OLT ini, lalu global); bila tidak ada baris master yang
        # cocok, kosongkan — jangan mengarang baris master. Bila primer masih ada
        # di daftar, tidak diubah. Daftar kosong tidak mungkin lolos validasi
        # (validate_vlans menolaknya), jadi cabang kosong hanya pertahanan.
        old_primary = await db.get(Vlan, onu.vlan_id) if onu.vlan_id else None
        if old_primary is not None and old_primary.vlan_id not in vlan_numbers:
            new_primary_id = None
            if vlan_numbers:
                candidate = (await db.execute(select(Vlan).where(
                    Vlan.vlan_id == vlan_numbers[0], Vlan.olt_id == onu.olt_id
                ))).scalars().first()
                if candidate is None:
                    candidate = (await db.execute(select(Vlan).where(
                        Vlan.vlan_id == vlan_numbers[0], Vlan.olt_id.is_(None)
                    ))).scalars().first()
                new_primary_id = candidate.id if candidate else None
            onu.vlan_id = new_primary_id
    # Aksi langsung yang mengubah identitas di perangkat wajib ditulis balik ke DB
    # saat sukses — kalau tidak, tampilan (yang membaca DB) dan sync (yang
    # mempertahankan nilai DB lama) akan selamanya menampilkan nilai lama.
    if result.success and kind == "onu-type":
        onu.onu_type_id = body.get("onu_type_id")
        onu.onu_type = body.get("onu_type_name")
    # Port Eth/WiFi sukses wajib ditulis balik (pola sama dengan attached-vlans):
    # tanpa ini modal dibuka ulang menampilkan default, bukan nilai yang baru
    # ditulis. Hanya field non-rahasia yang disimpan (lihat port_config_entry).
    if result.success and (entry := port_config_entry(kind, body)) is not None:
        section_name, port_key, value = entry
        stored = dict(onu.port_configs or {})
        section = dict(stored.get(section_name) or {})
        section[port_key] = value
        stored[section_name] = section
        onu.port_configs = stored
    if result.success and kind == "wifi-clear":
        stored = dict(onu.port_configs or {})
        section = dict(stored.get("wifi") or {})
        section.pop(str(body.get("port")), None)
        stored["wifi"] = section
        onu.port_configs = stored
    # Mgmt-IP sukses wajib ditulis balik: tanpa ini modal dibuka ulang menampilkan
    # mode/IP lama sampai sync berikutnya. DHCP tidak menimpa IP lama karena IP
    # barunya belum diketahui sampai sync berikutnya. Inactive membongkar
    # infrastruktur iphost 2, jadi TR-069 yang menumpang di sana ikut lepas.
    if result.success and kind == "mgmt-ip":
        mode = body.get("mode")
        # Nomor VLAN management tampil dari service_vlan_ids (is_management),
        # jadi daftar itu ikut ditulis supaya modal dibuka ulang benar.
        svc_vlans = list(onu.service_vlan_ids or [])
        if mode == "static":
            onu.mgmt_ip_mode = "static"
            if body.get("ip"):
                onu.ip_address = str(body["ip"]).strip()
            if body.get("_mgmt_vlan_number") not in svc_vlans:
                svc_vlans.append(body["_mgmt_vlan_number"])
        elif mode == "inactive":
            onu.mgmt_ip_mode = "inactive"
            onu.ip_address = None
            mgmt_numbers = set((await db.execute(
                select(Vlan.vlan_id).where(
                    Vlan.type == "management",
                    (Vlan.olt_id == onu.olt_id) | Vlan.olt_id.is_(None))
            )).scalars().all())
            svc_vlans = [n for n in svc_vlans if n not in mgmt_numbers]
            if onu.config_method == "tr069":
                onu.config_method = "omci"
                onu.tr069_profile_id = None
        elif mode == "dhcp":
            onu.mgmt_ip_mode = "dhcp"
            if body.get("_mgmt_vlan_number") not in svc_vlans:
                svc_vlans.append(body["_mgmt_vlan_number"])
        if mode in ("dhcp", "static"):
            onu.wan_remote_access = body.get("wan_remote") is True
        onu.service_vlan_ids = svc_vlans
    if result.success and kind == "onu-mode":
        onu.onu_mode = body.get("onu_mode")
        onu.wan_vlan = body.get("wan_vlan")
        onu.wan_remote_access = body.get("wan_remote") is True
        if body.get("onu_mode") == "bridging":
            onu.wan_mode = "bridging"
        else:
            onu.wan_mode = body.get("wan_mode")
            if body.get("wan_mode") == "pppoe":
                onu.pppoe_username = body.get("pppoe_username")
                onu.pppoe_password_enc = encrypt_secret(
                    body.get("pppoe_password"))
            if body.get("wan_mode") == "static":
                onu.wan_ip_address = body.get("wan_ip")
    await log_activity(
        db, action=f"onu.action.{kind}", entity_type="onu", entity_id=str(onu.id),
        success=result.success, user_id=user.id, olt_id=onu.olt_id, onu_id=onu.id,
        raw_command=result.raw_command,
        raw_output=_redact_secrets(result.raw_output or ""),
    )
    try:
        await db.commit()
    except IntegrityError as exc:
        # Bentrok muncul di commit akhir sesudah perangkat berubah
        # (A4): rollback DB, catat device_changed di transaksi segar,
        # jawab 409 terpetakan, bukan 409 generik tanpa jejak.
        await db.rollback()
        if result.success:
            await log_activity(
                db, action=f"onu.action.{kind}", entity_type="onu",
                entity_id=str(onu.id), success=False, user_id=user.id,
                olt_id=onu.olt_id, onu_id=onu.id,
                raw_command=result.raw_command,
                raw_output=_redact_secrets(result.raw_output or ""),
                after={"device_changed": True, "needs_sync": True,
                       "conflict": "commit akhir bentrok"})
            await db.commit()
            raise _conflict(
                "Perangkat sudah berubah, tetapi data berubah bersamaan. "
                "Sinkronkan OLT lalu periksa ONU ini") from exc
        raise _conflict(
            "Data bertentangan dengan data yang sudah ada") from exc
    # Hanya perintah yang benar-benar terkirim (D23): daftar builder
    # memuat perintah sesudah titik gagal yang tidak pernah jalan.
    sent = [c for c in result.raw_command.split(" ; ") if c]
    return {"ok": result.success, "executed": True,
            "detail": result.message or ("OK" if result.success else "OLT menolak perintah"),
            # transient diteruskan supaya handler job membedakan
            # kegagalan sesaat (retry) dari penolakan deterministik
            # (permanen); jalur HTTP mengabaikan field ini (C-P1).
            "transient": bool(getattr(result, "transient", False)),
            "commands": sent}


async def speed_profile_names(db: AsyncSession, ids: list[int]) -> list[str]:
    """Nama device profile dari id baris speed_profiles (dipakai uji live)."""
    rows = (await db.execute(select(SpeedProfile).where(SpeedProfile.id.in_(ids)))).scalars()
    return [r.device_profile_id or r.name for r in rows]
