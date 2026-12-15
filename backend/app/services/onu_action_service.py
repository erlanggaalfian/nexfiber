"""Aksi & konfigurasi ONU (modal SmartOLT) — satu service untuk semua `kind`.

Kontrak API ada di `routers/onu_actions.py`. Aturan tetap di sini:

1. Tiap aksi yang MENULIS ke device wajib `confirm=true` (tanpa itu 400) — dicek di
   `ensure_confirmed`, bukan di UI.
2. Rahasia (password WiFi/PPPoE) TIDAK boleh masuk log, audit, atau field `commands` pada
   respons. `redact_commands` adalah satu-satunya jalan keluar perintah ke luar service.
3. Kind yang sintaksnya belum terbukti di device dijawab 501 (`UNSUPPORTED_KINDS`),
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
from types import SimpleNamespace

from sqlalchemy import (
    Integer, case, cast, func, literal, null, or_, select, text, union_all)
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from app.core.db import cli_read_session, device_key, lock_in_use, olt_cli_lock, onu_write_lock, stamp_cli_write_zombie
from app.core.exceptions import (
    db_safe_text,
    short_names,
    short_repr,
    CommandRejectedError,
    ConflictError,
    DriverError,
    ForbiddenError,
    NotFoundError,
    NotSupportedError,
    OltDeletedDuringJob,
    TooManyRequestsError,
    format_validation_errors,
    is_session_refusal,
    seconds_phrase,
    LockLostError,
)
from app.core.exceptions import ValidationAppError as ValidationError
from app.core.ipv4 import StaticIpv4Error, normalize_ipv4, normalize_static_ipv4
from app.core.payload_int import (
    clean_vlan_numbers, job_payload, payload_id,
    recorded_service_port_indices, strict_int)
from app.core.pppoe import PPPOE_PASS_RE as _PPPOE_PASS_RE
from app.core.pppoe import PPPOE_USER_RE as _PPPOE_USER_RE
from app.core.pppoe import resolve_pppoe_credentials
from app.core.profile_name import clean_profile_name
from app.core.rbac import (
    MANAGERS,
    load_actor,
    owner_scope_id,
    scope_olt_ids,
)
from app.core.security import decrypt_secret, encrypt_secret
from app.core.serial import (
    GPON_SERIAL_HINT, is_valid_gpon_serial, normalize_serial)
from app.drivers import zte_onu_actions as za
from app.drivers.errors import CommandValidationError
from app.drivers.errors import redact_secrets as _redact_secrets
from app.drivers.onu_report import parse_current_ip, parse_wan_ip
from app.drivers.transport.registry import ensure_transport_tracking, zombie_proven_clean
from app.models.olt import Olt, PonPort
from app.models.onu import Onu
from app.models.onu_type import OnuType
from app.models.speed_profile import SpeedProfile
from app.models.splitter import Splitter
from app.models.user import User
from app.models.vlan import Vlan
from app.models.zone import Zone
from app.repositories import job_repo, onu_repo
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

#: Kunci body klien yang sah per kind (selain `confirm` yang sah di
#: semua kind). Body aksi ini bebas per kind, jadi tanpa daftar ini
#: salah ketik field opsional (mis. `upload_profil`) diabaikan
#: diam-diam dan aksi berjalan dengan nilai bawaan/fallback seolah
#: nilai operator yang dipakai; kunci internal job (`_mgmt_*`,
#: `_old_wan_vlan`) dari klien HTTP juga ikut diterima. Daftar ini
#: cermin kunci yang benar-benar dibaca pembangun perintah dan
#: persiapan per kind di berkas ini. voip memuat phone_number/
#: password supaya penolakan khusus builder (tidak ada sintaks SIP
#: terbukti) tetap keluar, bukan pesan field asing generik.
ACTION_BODY_FIELDS: dict[str, frozenset[str]] = {
    "attached-vlans": frozenset({"vlans"}),
    "onu-mode": frozenset({
        "onu_mode", "wan_mode", "wan_vlan", "wan_remote",
        "wan_remote_access", "config_method", "pppoe_username",
        "pppoe_password", "wan_ip", "subnet_mask", "gateway", "dns",
        "nat"}),
    "eth-port": frozenset({
        "port", "enabled", "mode", "vlan_id", "allowed_vlans", "dhcp"}),
    "wifi-port": frozenset({
        "port", "enabled", "mode", "vlan_id", "allowed_vlans", "ssid",
        "auth_mode", "password", "dhcp"}),
    "wifi-clear": frozenset({"port"}),
    "external-id": frozenset({"external_id"}),
    "onu-type": frozenset({"onu_type_id"}),
    "speed-profile": frozenset({"download_profile", "upload_profile"}),
    "move": frozenset({"board", "port"}),
    "replace-sn": frozenset({"new_sn", "onu_type_name"}),
    "mgmt-ip": frozenset({
        "mode", "vlan_id", "ip", "netmask", "gateway", "wan_remote"}),
    "voip-enable": frozenset({"port", "phone_number", "password"}),
    "voip-disable": frozenset({"port", "phone_number", "password"}),
    "reboot": frozenset(),
    "disable": frozenset(),
    "enable": frozenset(),
    "resync-config": frozenset(),
    "delete": frozenset({"reason", "details"}),
}


def _reject_foreign_action_fields(kind: str, body: dict,
                                  *, via_job: bool = False) -> None:
    """Tolak kunci body di luar daftar sah kind-nya (422).

    Jalur worker (via_job) dilewati: payload-nya dibangun server
    dari body klien yang sudah lolos gerbang ini di pintu enqueue
    dan memuat kunci internal sah (`_mgmt_*`, `_old_wan_vlan`).
    Kind di luar ACTION_BODY_FIELDS tidak dinilai di sini: kind
    501 dan kind tidak dikenal sudah dijawab pemanggil sebelum
    gerbang ini, dan menilai kind asing di sini akan mengubah
    jawaban 501/404 yang sudah terkunci menjadi 422."""
    if via_job:
        return
    allowed = ACTION_BODY_FIELDS.get(kind)
    if allowed is None:
        return
    foreign = sorted(set(body) - allowed - {"confirm"})
    if foreign:
        raise ValidationError(
            f"Unknown field for action {kind}: {short_names(foreign)}")

# Redaksi rahasia memakai definisi bersama driver (app.drivers.errors,
# diimpor di atas) supaya regex-nya tidak menyimpang antarlapisan.


def stored_port_configs(onu) -> dict:
    """port_configs tersimpan sebagai dict siap tulis balik.

    Bentuk korup bukan objek (daftar/teks/angka JSONB) berarti
    belum ada konfigurasi tersimpan yang terbaca: dict() polos
    atasnya melempar ValueError/TypeError sesudah device
    berubah, sehingga job tercatat gagal padahal aksi berhasil
    (putaran 145). Isi objeknya disanitasi ke bentuk sah
    penulis yang sama dengan respons Detail ONU
    (onu_service.clean_port_configs, putaran 471 E): tulis
    balik tidak lagi mempertahankan section/port/field asing
    dan kunci rahasia warisan tanpa batas ke baris yang sama."""
    return onu_service.clean_port_configs(
        getattr(onu, "port_configs", None)) or {}


def port_config_section(stored: dict, section_name: str) -> dict:
    """Satu bagian (eth/wifi) port_configs sebagai dict.

    Bagian korup bukan objek diperlakukan sama: belum ada
    konfigurasi terbaca untuk bagian itu (putaran 145)."""
    raw = stored.get(section_name)
    return dict(raw) if isinstance(raw, dict) else {}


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
    if allowed:
        # Simpan bentuk kanonis yang sama dengan yang dikirim builder
        # (dedup + urut via validate_vlans): daftar mentah berduplikat
        # membuat modal menampilkan konfigurasi yang tidak sama
        # dengan perangkat. Builder sudah memvalidasi sebelum entri
        # ini ditulis, jadi kegagalan validasi di sini hanya mungkin
        # dari pemanggil langsung; daftar mentahnya dipertahankan
        # alih-alih meledak sesudah perangkat berubah.
        try:
            allowed = za.validate_vlans(allowed)
        except Exception:  # noqa: BLE001 - pertahanan pemanggil langsung
            allowed = list(allowed)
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


async def _replacement_primary_vlan_id(db: AsyncSession, onu,
                                       vlan_numbers: list[int]) -> int | None:
    """Master primer pengganti sesudah primer lama keluar dari daftar attached.

    Nomor tersisa pertama yang punya master non-management (baris OLT
    ini diutamakan, lalu global). Bentuk lama hanya menilai nomor
    pertama tanpa melihat tipenya: daftar yang tersisa bisa diawali
    VLAN management yang dipertahankan dari device (mis. nomor
    manajemen dari IP Manajemen statis ikut di service_vlan_ids),
    sehingga primer berpindah menunjuk master management, melanggar
    invariant yang dijaga _reject_management_vlan di semua jalur
    pengikatan lain. Master terpilih dikunci FOR SHARE supaya tipenya
    tidak berpindah sebelum commit tulis balik.

    Kandidat semua nomor dibaca dalam SATU query ramping
    (putaran 108 E3): bentuk lama menembak sampai dua query per
    nomor (OLT ini lalu global) sebelum menemukan master pertama,
    padahal urutan pemilihannya murni fungsi (urutan nomor,
    OLT-sendiri-di-atas-global). Kunci FOR SHARE tetap diambil
    atas baris terpilih dan tipenya dinilai ulang sesudah kunci:
    baris yang berubah menjadi management di antara bacaan dan
    kunci dilewati ke kandidat berikutnya, sama seperti bentuk
    lama yang menyaring tipe di dalam query berkuncinya.

    Master nonaktif (belum ter-push ke device) tidak dipilih,
    definisi yang sama dengan _primary_vlan sinkron provisioning:
    jalur authorize menolak VLAN nonaktif sebagai primer, jadi
    tulis balik ini tidak boleh menunjukkannya lalu dibalik diam-
    diam sinkron berikutnya (putaran 205). Status aktif dinilai
    ulang sesudah kunci seperti tipenya."""
    numbers = list(dict.fromkeys(vlan_numbers))
    if not numbers:
        return None
    rows = (await db.execute(
        select(Vlan.id, Vlan.vlan_id, Vlan.olt_id, Vlan.type,
               Vlan.is_active).where(
            Vlan.vlan_id.in_(numbers),
            or_(Vlan.olt_id == onu.olt_id, Vlan.olt_id.is_(None))))).all()
    # Tipe efektif nomor menentukan kelayakan (baris OLT menang
    # atas global, putaran 232): bentuk lama menyaring tipe di
    # SQL lalu mencoba baris global, sehingga nomor yang master
    # OLT-nya management tetap bisa menjadi primer lewat baris
    # global internet-nya. Di dalam nomor yang layak, kandidat
    # tetap baris aktif non-management urutan OLT-sendiri-di-atas-
    # global dengan penilaian ulang sesudah kunci (putaran 205:
    # baris OLT yang nonaktif sesudah kunci dilewati ke global).
    eff = onu_repo.effective_vlan_types(
        [(int(n), o, t) for _pk, n, o, t, _a in rows], onu.olt_id)
    by_number: dict[int, dict[bool, int]] = {}
    for vlan_pk, number, olt_id, type_, active in rows:
        if type_ == "management" or active is not True:
            continue
        by_number.setdefault(int(number), {})[olt_id is not None] = int(vlan_pk)
    for number in numbers:
        if eff.get(number, (None, None))[1] == "management":
            continue
        candidates = by_number.get(number, {})
        for own in (True, False):
            candidate_id = candidates.get(own)
            if candidate_id is None:
                continue
            locked = (await db.execute(select(Vlan.type, Vlan.is_active).where(
                Vlan.id == candidate_id).with_for_update(read=True))).first()
            if locked is not None and locked[0] != "management"\
                    and locked[1] is True:
                return candidate_id
    return None


def redact_commands(commands: list[str]) -> list[str]:
    """Buang nilai setelah kata kunci rahasia. Satu-satunya pintu keluar perintah."""
    return [_redact_secrets(c) for c in commands]


def _reject_unsafe_action_text(body: dict) -> None:
    """Tolak teks ber-NUL/surogat tunggal pada body aksi (putaran 288).

    Body aksi adalah dict bebas dari JSON: escape \\u0000/\\ud800
    lolos json.loads menjadi karakter NUL/surogat tunggal. Jalur
    job sudah menolaknya di gerbang enqueue (putaran 287), tetapi
    kind langsung (eth-port, wifi-port, attached-vlans, dan
    sejenisnya) membangun perintah di pintu HTTP ini: surogat
    tunggal meledak UnicodeEncodeError pada .encode("utf-8")
    validator SSID/kunci WPA menjadi 500, dan NUL lolos validator
    kontrol sebagian field sampai ditolak transport/DB sebagai
    galat generik. Satu gerbang rekursif di pintu bersama memakai
    definisi db_safe_text yang sama dengan jalur job: teks yang
    akan diubah pembersih itu adalah teks yang tidak bisa
    disimpan/dikodekan, jadi jawabannya 422 di sini."""
    stack: list = [body]
    while stack:
        value = stack.pop()
        if isinstance(value, str):
            if db_safe_text(value) is not value:
                raise ValidationError(
                    "Action text contains characters that cannot be stored")
        elif isinstance(value, dict):
            stack.extend(value.keys())
            stack.extend(value.values())
        elif isinstance(value, list | tuple):
            stack.extend(value)


def ensure_confirmed(kind: str, body: dict) -> None:
    writes, _ = za.SUPPORTED_KINDS.get(kind, (False, None))
    if writes and body.get("confirm") is not True:
        raise ValidationError(f"Action {kind} writes to the device: requires confirm=true")


async def _onu_and_pon(db: AsyncSession, onu_id: int, user: User) -> tuple[Onu, PonPort]:
    # Id ketat di pintu bersama semua aksi berkunci id (putaran
    # 121): bool/float/raksasa dari pemanggil non-router dijawab
    # 422, bukan menyamar ONU 1 atau galat tipe parameter bigint.
    onu_id = payload_id(onu_id, "onu_id")
    # Satu query join ter-scope (putaran 57) menggantikan
    # get_serial_by_id + get_active + db.get(PonPort): tiga round
    # trip per permintaan aksi ONU berkunci id.
    found = await onu_repo.get_scoped_onu_with_pon(
        db, onu_id, scope_olt_ids(user))
    if found is None:
        raise NotFoundError(f"ONU {onu_id} not found")
    return found


async def _require_scoped_onu(db: AsyncSession, onu_id: int,
                              user: User) -> None:
    """Gerbang keberadaan saja (putaran 581 E): id ketat dan 404
    yang sama dengan _onu_and_pon, tanpa memuat baris ONU/PonPort
    yang hasilnya dibuang pemanggil."""
    onu_id = payload_id(onu_id, "onu_id")
    if not await onu_repo.scoped_onu_exists(
            db, onu_id, scope_olt_ids(user)):
        raise NotFoundError(f"ONU {onu_id} not found")


def _vlan_numbers(vlans: list[Vlan], ids: list[int]) -> list[int]:
    by_id = {v.id: v.vlan_id for v in vlans}
    missing = [i for i in ids if i not in by_id]
    if missing:
        raise ValidationError(f"Unknown VLAN: {missing}")
    return [by_id[i] for i in ids]


async def list_actions(db: AsyncSession, onu_id: int, user: User) -> dict:
    """Daftar kind + dukungan nyata untuk pemanggil ini.
    `supported:false` = POST akan ditolak (501 belum terbukti,
    atau 403 peran untuk MANAGER_KINDS bagi bukan manager):
    menandai kind manager supported bagi role user membuat
    modalnya tampak bisa dikirim padahal run_action pasti
    menolak 403 sesudah form diisi (putaran 271)."""
    await _require_scoped_onu(db, onu_id, user)
    actions = []
    for kind, (writes, note) in za.SUPPORTED_KINDS.items():
        if kind in MANAGER_KINDS and user.role not in MANAGERS:
            actions.append({"kind": kind, "supported": False,
                            "writes_device": writes,
                            "note": "Requires the manager role"})
        else:
            actions.append({"kind": kind, "supported": True, "writes_device": writes, "note": note})
    for kind, reason in za.UNSUPPORTED_KINDS.items():
        actions.append({"kind": kind, "supported": False, "writes_device": True, "note": reason})
    actions.append({"kind": "location", "supported": True, "writes_device": False,
                    "note": "PUT /api/onus/{id}/location: Nexfiber database only."})
    actions.sort(key=lambda a: a["kind"])
    return {"actions": actions}


async def config_options(db: AsyncSession, onu_id: int, user: User) -> dict:
    """Isi dropdown semua modal dalam satu panggilan (frontend tidak perlu 7 request)."""
    onu, _ = await _onu_and_pon(db, onu_id, user)
    scope = scope_olt_ids(user)
    # Plafon dropdown MASTER_LIST_MAX + penanda truncated
    # (putaran 296, dituntaskan ke VLAN/profil putaran 322):
    # daftar tanpa batas tumbuh linier tanpa tanda ke klien.
    # Ambil baris ekstra untuk tahu terpotong atau tidak;
    # plafon jauh di atas skala master produksi sehingga
    # dropdown utuh tidak berubah.
    from app.core.pagination import MASTER_LIST_MAX

    cap = MASTER_LIST_MAX + 1
    # Proyeksi kolom: dropdown hanya membaca segelintir kolom per
    # master; entitas penuh menghidrasi identity map dan menarik
    # kolom tak terbaca per buka Detail ONU (putaran 159).
    # VLAN diambil 2*cap baris mentah: dalam scope satu OLT tiap
    # nomor paling banyak dua baris (global + baris OLT itu,
    # unik per (olt_id, vlan_id) dan unik global), jadi 2*cap
    # baris mentah selalu memuat cap nomor efektif utuh dan
    # penanda truncated dinilai atas nomor efektif, bukan baris
    # mentah. Urutan repo menaruh baris OLT sebelum global
    # senomor supaya potongan tidak menyisakan global sebagai
    # baris efektif.
    vlans = await onu_repo.list_vlan_options(
        db, onu.olt_id, scope, limit=2 * cap)
    profiles = await onu_repo.list_speed_profile_options(
        db, onu.olt_id, scope, limit=cap)
    speed_profiles_truncated = len(profiles) > MASTER_LIST_MAX
    profiles = profiles[:MASTER_LIST_MAX]
    if speed_profiles_truncated:
        # Profil terpasang aktif tidak boleh terpotong plafon
        # (putaran 484, pola zone/splitter putaran 469): modal
        # Profil Kecepatan mengaku nilai terpilih hilang padahal
        # barisnya aktif dan sah dipilih ulang. Hanya baris yang
        # memang masuk daftar tanpa plafon yang ditempel (aktif,
        # global atau milik OLT ini); profil nonaktif/milik OLT
        # lain tetap tidak ditawarkan.
        installed_profile_ids = {
            pid for pid in (getattr(onu, "download_speed_profile_id", None),
                            getattr(onu, "upload_speed_profile_id", None))
            if pid is not None}
        missing_profile_ids = installed_profile_ids - {
            row[0] for row in profiles}
        if missing_profile_ids:
            profiles = profiles + list(await db.execute(
                select(SpeedProfile.id, SpeedProfile.name,
                       SpeedProfile.direction, SpeedProfile.speed_kbps,
                       SpeedProfile.device_profile_id)
                .where(SpeedProfile.id.in_(missing_profile_ids),
                       SpeedProfile.is_active.is_(True),
                       or_(SpeedProfile.olt_id.is_(None),
                           SpeedProfile.olt_id == onu.olt_id))
                .order_by(SpeedProfile.name, SpeedProfile.id)))
    # Baris efektif per nomor (baris OLT menang atas global bernomor
    # sama, aturan effective_vlan_by_number gerbang aksi): daftar
    # mentah bisa memuat dua baris senomor dan frontend terpaksa
    # menebak mana yang dinilai backend (putaran 280). has_egress
    # meniru putusan require_vlan_egress untuk penambahan ke ONU
    # ini: global, uplink_ports terisi, atau terbukti dipakai ONU
    # aktif lain di OLT yang sama.
    effective_vlans: dict[int, tuple] = {}
    for row in vlans:
        _id, number, _name, _type, row_olt_id, _uplink = row
        current = effective_vlans.get(number)
        if current is None or (row_olt_id is not None
                               and current[4] is None):
            effective_vlans[number] = row
    vlans_truncated = len(effective_vlans) > MASTER_LIST_MAX
    if vlans_truncated:
        effective_vlans = {
            number: effective_vlans[number]
            for number in sorted(effective_vlans)[:MASTER_LIST_MAX]}
        # VLAN primer terpasang tidak boleh terpotong plafon
        # (putaran 492, pola zone/splitter putaran 469 dan
        # profil/tipe putaran 484): nomornya bisa di luar
        # halaman pertama urutan nomor, dan modal VLAN mengaku
        # nilai terpilih hilang padahal barisnya aktif dan sah
        # dipilih ulang. Yang ditempel baris efektif nomor itu
        # (baris OLT ini menang atas global senomor, dedup yang
        # sama dengan daftar di atas); hanya baris aktif global
        # atau milik OLT ini, jadi VLAN nonaktif/milik OLT lain
        # tetap tidak ditawarkan. Nomor terpasang yang sudah di
        # dalam plafon tidak membayar query ekor ini.
        installed_vlan_id = getattr(onu, "vlan_id", None)
        if installed_vlan_id is not None and installed_vlan_id not in {
                row[0] for row in effective_vlans.values()}:
            installed_number = select(Vlan.vlan_id).where(
                Vlan.id == installed_vlan_id).scalar_subquery()
            for row in await db.execute(
                    select(Vlan.id, Vlan.vlan_id, Vlan.name, Vlan.type,
                           Vlan.olt_id, Vlan.uplink_ports)
                    .where(Vlan.vlan_id == installed_number,
                           Vlan.is_active.is_(True),
                           or_(Vlan.olt_id.is_(None),
                               Vlan.olt_id == onu.olt_id))
                    .order_by(Vlan.olt_id.is_(None), Vlan.id)):
                # Nomornya sudah terwakili baris efektif di
                # dalam plafon (FK global terbayang baris OLT
                # senomor): jangan gandakan nomornya.
                if row[1] not in effective_vlans:
                    effective_vlans[row[1]] = row
                break
    # Bukti egress satu definisi dengan gerbang dan VlanOut
    # (putaran 283): intrinsik dari baris efektifnya, sisanya
    # bukti pemakaian ONU aktif lain lewat helper batch
    # onu_service (dua statement, bukan pindai seluruh armada
    # OLT di Python). ONU ini sendiri dikecualikan: pemakaian
    # VLAN oleh ONU yang sedang dinilai tidak membuktikan
    # egress untuk penambahan ke dirinya.
    egress_numbers = {
        number for number, row in effective_vlans.items()
        if onu_service.vlan_egress_intrinsic(row[4], row[5])}
    if len(egress_numbers) < len(effective_vlans):
        candidates = {row[0]: number
                      for number, row in effective_vlans.items()
                      if number not in egress_numbers}
        egress_numbers.update(await onu_service.egress_proven_numbers(
            db, onu.olt_id, candidates, exclude_onu_id=onu.id))
    # Zone/Splitter sebelumnya dikembalikan TANPA filter pemilik (enumerasi lintas
    # tenant): siapa pun dalam scope satu OLT bisa mendaftar nama zone/splitter
    # tenant lain. Sekarang: zone dibatasi owner_id pemanggil (Superadmin = semua),
    # splitter dibatasi lewat zone pemilik — konsisten dengan list_splitters.
    # Splitter tanpa zone yang terikat OLT dalam scope ikut terlihat
    # (putaran 214, cermin owned_splitter): auto-provision odb_ tanpa
    # zone_ menautkannya ke ONU, dan menyembunyikannya membuat
    # splitter terpasang hilang dari dropdown. Splitter terpasang
    # ONU ini juga selalu ikut saringan pemilik, sesuai komentar
    # saringan OLT/PON di bawah. Zone terpasang kini sama
    # (putaran 469): penerima akses bersama OLT mengelola ONU
    # pemilik utama, tetapi zone terpasangnya milik pemilik itu,
    # jadi saringan pemilik-saja membuat modal Lokasi mengaku
    # zone terpilih hilang dan mengunci Simpan. Nama zone itu
    # sudah tampil di Detail ONU pemanggil yang sama, jadi ini
    # bukan enumerasi baru.
    owner = owner_scope_id(user)
    installed_zone_id = getattr(onu, "zone_id", None)

    async def _with_installed(rows, truncated, installed_id, stmt):
        # Plafon dropdown tidak boleh memotong master yang sedang
        # terpasang (putaran 469): namanya bisa di luar halaman
        # pertama urutan nama, dan frontend menahan Simpan sebagai
        # "belum terverifikasi" padahal barisnya ada. Ambil baris
        # terpasang itu eksplisit dan tempel di ekor; penanda
        # truncated tetap jujur untuk sisa daftar.
        if not truncated or installed_id is None \
                or any(row[0] == installed_id for row in rows):
            return rows
        extra = list(await db.execute(stmt))
        return rows + extra[:1]

    # Zones, splitters, dan onu_types adalah tiga daftar master
    # independen: saringan dan plafon tiap daftar final sebelum
    # query-nya dan tidak ada yang membaca hasil daftar lain,
    # jadi ketiganya satu UNION ALL berlabel (putaran 568 E),
    # bukan tiga round trip berurutan per buka Detail ONU.
    # LIMIT plafon tetap per cabang (subquery cabang), urutan
    # nama/id tiap daftar ditegakkan urutan luar, dan penanda
    # truncated dinilai per daftar dari baris cabangnya sendiri.
    # Kolom zone_id/capacity hanya milik splitter; cabang lain
    # mengisinya NULL bertipe integer supaya UNION Postgres sah.
    zone_branch = select(
        literal("zone").label("label"), Zone.id.label("id"),
        Zone.name.label("name"),
        cast(null(), Integer).label("zone_id"),
        cast(null(), Integer).label("capacity"))
    if owner is not None:
        zone_branch = zone_branch.where(or_(
            Zone.owner_id == owner, Zone.id == installed_zone_id))
    splitter_branch = select(
        literal("splitter").label("label"), Splitter.id.label("id"),
        Splitter.name.label("name"), Splitter.zone_id.label("zone_id"),
        Splitter.capacity.label("capacity"))
    if owner is not None:
        # owner terisi berarti bukan Superadmin, jadi scope
        # selalu subquery (kosong untuk user yatim), bukan None.
        # Subquery zone pemilik, bukan daftar zones terplafon
        # di atas: plafon dropdown tidak boleh menyaring
        # splitter zone di luar halaman pertama (putaran 296).
        splitter_branch = splitter_branch.where(or_(
            Splitter.zone_id.in_(
                select(Zone.id).where(Zone.owner_id == owner)),
            Splitter.id == onu.splitter_id,
            Splitter.zone_id.is_(None) & Splitter.olt_id.in_(scope),
        ))
    # Hanya splitter yang benar-benar bisa dipasang ke ONU ini yang
    # ditawarkan: update lokasi menolak splitter milik OLT/PON lain
    # (_update_info_onu), jadi menawarkannya di dropdown hanya
    # menghasilkan 422 saat disimpan. Splitter yang sedang terpasang
    # selalu ikut (baris lama bisa melanggar invariant itu, dan
    # menyaringnya keluar membuat select mengaku "tanpa splitter").
    splitter_branch = splitter_branch.where(or_(
        Splitter.id == onu.splitter_id,
        (Splitter.olt_id.is_(None) | (Splitter.olt_id == onu.olt_id))
        & (Splitter.pon_port_id.is_(None)
           | (Splitter.pon_port_id == onu.pon_port_id)),
    ))
    # Tipe nonaktif tidak boleh ditawarkan/diterapkan lewat modal
    # (konsisten dengan daftar VLAN dan speed profile yang sudah
    # memfilter is_active).
    type_branch = select(
        literal("type").label("label"), OnuType.id.label("id"),
        OnuType.name.label("name"),
        cast(null(), Integer).label("zone_id"),
        cast(null(), Integer).label("capacity")).where(
            OnuType.is_active.is_(True))

    def _capped(branch, name_col, id_col):
        sub = branch.order_by(name_col, id_col).limit(cap).subquery()
        return select(sub.c.label, sub.c.id, sub.c.name,
                      sub.c.zone_id, sub.c.capacity)

    master_union = union_all(
        _capped(zone_branch, Zone.name, Zone.id),
        _capped(splitter_branch, Splitter.name, Splitter.id),
        _capped(type_branch, OnuType.name, OnuType.id),
    ).subquery()
    master_rows = list(await db.execute(
        select(master_union.c.label, master_union.c.id,
               master_union.c.name, master_union.c.zone_id,
               master_union.c.capacity)
        .order_by(master_union.c.label, master_union.c.name,
                  master_union.c.id)))
    zones = [(row_id, name) for label, row_id, name, _z, _c
             in master_rows if label == "zone"]
    splitters = [(row_id, name, zone_id, capacity)
                 for label, row_id, name, zone_id, capacity
                 in master_rows if label == "splitter"]
    onu_types = [(row_id, name) for label, row_id, name, _z, _c
                 in master_rows if label == "type"]
    zones_truncated = len(zones) > MASTER_LIST_MAX
    zones = await _with_installed(
        zones[:MASTER_LIST_MAX], zones_truncated, installed_zone_id,
        select(Zone.id, Zone.name).where(Zone.id == installed_zone_id))
    splitters_truncated = len(splitters) > MASTER_LIST_MAX
    splitters = await _with_installed(
        splitters[:MASTER_LIST_MAX], splitters_truncated, onu.splitter_id,
        select(Splitter.id, Splitter.name, Splitter.zone_id,
               Splitter.capacity)
        .where(Splitter.id == onu.splitter_id))
    onu_types_truncated = len(onu_types) > MASTER_LIST_MAX
    onu_types = await _with_installed(
        onu_types[:MASTER_LIST_MAX], onu_types_truncated,
        getattr(onu, "onu_type_id", None),
        # Hanya tipe aktif: tipe terpasang yang sudah dinonaktifkan
        # tetap tidak ditawarkan/diterapkan lewat modal di atas.
        select(OnuType.id, OnuType.name).where(
            OnuType.id == getattr(onu, "onu_type_id", None),
            OnuType.is_active.is_(True)))
    return {
        "vlans": [{"number": number, "name": row[2],
                   "is_management": row[3] == "management",
                   "has_egress": number in egress_numbers}
                  for number, row in sorted(effective_vlans.items())],
        "zones": [{"id": z_id, "name": name} for z_id, name in zones],
        "splitters": [{"id": s_id, "name": name, "zone_id": zone_id,
                       "ports": capacity}
                      for s_id, name, zone_id, capacity in splitters],
        # Sector belum jadi tabel sendiri di Nexfiber (dipakai zone sebagai sektor).
        "sectors": [{"id": z_id, "name": name} for z_id, name in zones],
        # Nama dibersihkan seperti keluaran speed_profile_service dan Detail
        # ONU: tanpa ini dropdown modal menampilkan awalan SMARTOLT- yang
        # tidak tampil di kartu Profil Kecepatan untuk profil yang sama.
        # pushed: profile aktif yang belum di-push ke OLT ditolak
        # semua jalur apply (tidak ada device_profile_id); penanda
        # ini memberi dropdown data untuk menandai pilihan yang
        # pasti ditolak itu (putaran 148).
        "speed_profiles": [{"id": p_id, "name": clean_profile_name(name) or name,
                             "direction": direction, "speed_kbps": speed_kbps,
                             "pushed": bool(device_profile_id)}
                            for p_id, name, direction, speed_kbps,
                            device_profile_id in profiles],
        "onu_types": [{"id": t_id, "name": name} for t_id, name in onu_types],
        "wan_modes": ["webpage", "dhcp", "static", "pppoe"],
        "vlans_truncated": vlans_truncated,
        "speed_profiles_truncated": speed_profiles_truncated,
        "zones_truncated": zones_truncated,
        "splitters_truncated": splitters_truncated,
        "onu_types_truncated": onu_types_truncated,
    }


async def update_location(db: AsyncSession, onu_id: int, body: dict, user: User):
    """Update location details — HANYA kolom DB, tanpa perintah ke device.

    Pakai `onu_service.update_info` yang sudah ada (DRY). PUT penuh: nilai null
    ikut diteruskan supaya mengosongkan field benar-benar menghapus nilai lama,
    bukan diam-diam dipertahankan.
    """
    from app.schemas.onu import OnuInfoBody

    onu, _ = await _onu_and_pon(db, onu_id, user)
    if not isinstance(body, dict):
        raise ValidationError("ONU location body must be an object")
    unknown = set(body) - set(OnuInfoBody.model_fields)
    if unknown:
        # Kunci asing sebelumnya disaring diam-diam dan PUT
        # menjawab sukses palsu (putaran 139).
        from app.core.exceptions import short_names

        raise ValidationError(
            f"Unknown ONU location field: {short_names(unknown)}")
    fields = {k: v for k, v in body.items() if k in OnuInfoBody.model_fields}
    # LocationBody router tidak membawa validator teks OnuInfoBody
    # (clean_optional_text menolak karakter kontrol): alamat
    # ber-newline lolos router lalu model_validate di sini
    # melempar ValidationError pydantic mentah yang menjawab 500,
    # bukan 422. Bungkus seperti jalur external-id di bawah
    # (putaran 145).
    from pydantic import ValidationError as PydanticValidationError

    try:
        info = OnuInfoBody.model_validate(fields)
    except PydanticValidationError as exc:
        raise ValidationError(format_validation_errors(exc.errors())) from exc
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
# Plafon entri kunci/keadaan refresh-ip (putaran 190): kunci
# per id ONU tanpa sapuan menumpuk selama proses hidup (id ONU
# terhapus tidak pernah kembali, jadi dict hanya tumbuh).
# Keadaan hanya bermakna di dalam jendela cooldown 30 detik,
# jadi entri yang capnya lebih tua dari itu mati dan dibuang
# saat entri baru disimpan; kunci yang sedang dipegang tidak
# pernah dibuang (pola _onu_lock trafik).
_REFRESH_IP_MAX_TRACKED = 5000


def _refresh_ip_lock(onu_id: int) -> asyncio.Lock:
    lock = _refresh_ip_locks.get(onu_id)
    if lock is None:
        if len(_refresh_ip_locks) >= _REFRESH_IP_MAX_TRACKED:
            # lock_in_use, bukan locked() polos: penunggu yang
            # baru dibangunkan belum memegang kunci tetapi seksi
            # kritis berikutnya miliknya (putaran 375 C1).
            for stale_id in [k for k, v in _refresh_ip_locks.items()
                             if not lock_in_use(v)][:64]:
                del _refresh_ip_locks[stale_id]
        lock = _refresh_ip_locks[onu_id] = asyncio.Lock()
    return lock


def _store_refresh_ip_state(onu_id: int, state: dict[str, float]) -> None:
    now = time.monotonic()
    if len(_refresh_ip_state) >= _REFRESH_IP_MAX_TRACKED:
        for stale_id in [
                k for k, v in _refresh_ip_state.items()
                if now - max(v.values(), default=0.0)
                >= REFRESH_IP_COOLDOWN_S][:256]:
            del _refresh_ip_state[stale_id]
    _refresh_ip_state[onu_id] = state


async def refresh_ip(db: AsyncSession, onu_id: int, user: User) -> dict:
    """Ambil IP ONU terbaca dari device (laporan ip-host + pasangan running-config),
    simpan ke DB.

    Read-only ke device. Aturan keras: `onus.ip_address` HANYA IP dari VLAN yang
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
        raise ConflictError(f"OLT {olt.id} is inactive; enable it before queueing a job")
    if olt.vendor != "zte":
        raise NotSupportedError(f"Vendor {olt.vendor} is not supported yet for refresh-ip")
    if onu.onu_index is None:
        # Prasyarat keadaan = 409, sejajar gerbang job dan
        # trafik (putaran 211); 422 khusus isian tidak sah.
        raise ConflictError("ONU has no onu_index on the OLT yet")
    lock = _refresh_ip_lock(onu_id)
    async with lock:
        now = time.monotonic()
        state = _refresh_ip_state.get(onu_id, {})
        last_success = state.get("success_at")
        last_failure = state.get("failure_at")
        if last_success is not None and now - last_success < REFRESH_IP_COOLDOWN_S:
            refresh = getattr(db, "refresh", None)
            if refresh is not None:
                await refresh(onu)
            # Kolom ip_address bertipe INET: sesudah refresh DB
            # nilainya IPv4Address, bukan teks, dan model respons
            # menolaknya sebagai "ip_address: must be text"
            # (item 7 antrean test ONU). Kembalikan teks, pola
            # serialisasi Detail ONU.
            return {"ip_address": str(onu.ip_address) if onu.ip_address else None,
                    "wan_ip_address": str(onu.wan_ip_address) if onu.wan_ip_address else None}
        if last_failure is not None and now - last_failure < REFRESH_IP_COOLDOWN_S:
            retry_after = max(1, math.ceil(
                REFRESH_IP_COOLDOWN_S - (now - last_failure)))
            raise TooManyRequestsError(
                f"Reading this ONU IP just failed; try again in "
                f"{seconds_phrase(retry_after)}",
                headers={"Retry-After": str(retry_after)})
        return await _refresh_ip_from_device(db, onu, pon, olt, user)


async def _refresh_ip_from_device(db: AsyncSession, onu: Onu, pon: PonPort,
                                  olt: Olt, user: User) -> dict:
    """Satu bacaan CLI refresh-ip (di dalam kunci + cooldown pemanggil)."""
    from app.drivers.factory import build_driver

    iface = f"gpon-onu_1/{pon.slot}/{pon.port}:{onu.onu_index}"
    identity = (getattr(onu, "pon_port_id", None), onu.onu_index,
                getattr(onu, "serial_number", None))
    # Driver dibangun dan transaksi resolusi diakhiri sebelum CLI
    # (putaran 158 C2, pola E-02 jalur trafik/interfaces): sesi
    # request sudah membuka transaksi sejak autentikasi dan
    # resolusi ONU/OLT, jadi tanpa commit ini satu koneksi pool
    # tertahan idle selama sesi CLI refresh-ip (bisa puluhan
    # detik) di samping koneksi kunci cli_read_session.
    # expire_on_commit=False: atribut onu/pon/olt tetap terbaca,
    # dan identitas posisi memang dinilai ulang sesudah CLI.
    driver = build_driver(olt)
    dkey = (device_key(getattr(olt, "host", None), getattr(olt, "id", None), getattr(olt, "cli_port", None), getattr(olt, "snmp_port", None))
            if getattr(olt, "id", None) is not None else None)
    await db.commit()
    try:
        # Sesi baca live didaftarkan (kunci shared) supaya worker
        # melihatnya saat menilai penolakan sesi: batas sesi
        # perangkat yang habis oleh bacaan ini menunda job worker
        # tanpa penalti, bukan menggagalkannya.
        async with cli_read_session(dkey):
            raw = await driver.fetch_onu_ip_host(
                pon.slot, pon.port, onu.onu_index)
    except Exception as exc:
        _store_refresh_ip_state(onu.id, {
            **_refresh_ip_state.get(onu.id, {}),
            "failure_at": time.monotonic(),
        })
        log.warning("refresh-ip ONU %s gagal: %s", onu.id, type(exc).__name__)
        if is_session_refusal(exc):
            raise ConflictError(
                "The OLT rejected a new read session; try again shortly") from exc
        if isinstance(exc, DriverError):
            raise
        if isinstance(exc, (TimeoutError, OSError, EOFError)):
            raise DriverError(
                "Failed to read IP from the OLT: the device did not respond") from exc
        raise
    # Driver baru mengembalikan serial posisi sebagai elemen ketiga;
    # fake lama berpasangan dua elemen dibaca legacy. Serial
    # perangkat wajib cocok sebelum IP posisi ini ditulis ke baris
    # DB: identitas baris yang tidak berubah tidak membuktikan
    # posisi masih dihuni serial yang sama (putaran 107 D2).
    if len(raw) >= 3:
        report, mng_cfg, device_serial = raw[0], raw[1], raw[2]
    else:
        report, mng_cfg, device_serial = raw[0], raw[1], None
    from app.core.serial import serial_verdict
    verdict = serial_verdict(
        device_serial, getattr(onu, "serial_number", None))
    if verdict == "mismatch":
        raise DriverError(
            "The ONU serial at this position differs from the stored data; "
            "run an inventory sync to update the position")
    management_vlans = await onu_repo.management_vlan_numbers(
        db, onu.olt_id)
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
    # Serial posisi tidak terverifikasi menahan tulis DB seperti
    # sinkron optik; nilai lama dipertahankan dan dikembalikan.
    if verdict == "unverified":
        identity_unchanged = False
    ip = parse_current_ip(report, mng_cfg, management_vlans)
    if ip and identity_unchanged:
        onu.ip_address = ip
    wan_ip = parse_wan_ip(report, mng_cfg, management_vlans,
                          wan_vlan=getattr(onu, "wan_vlan", None))
    if wan_ip and identity_unchanged:
        onu.wan_ip_address = wan_ip
    # Dibaca sebelum commit: atribut expire setelah commit.
    # Teks, bukan IPv4Address kolom INET (lihat jalur cooldown).
    saved = str(onu.ip_address) if onu.ip_address else None
    saved_wan = str(onu.wan_ip_address) if onu.wan_ip_address else None
    await log_activity(
        db, action="onu.read_ip_host", entity_type="onu", entity_id=str(onu.id),
        success=True, user_id=user.id, olt_id=onu.olt_id, onu_id=onu.id,
        raw_command=(f"show gpon remote-onu ip-host {iface} ; "
                     f"show onu running config {iface} ; "
                     f"show gpon onu detail-info {iface}"),
    )
    await db.commit()
    _store_refresh_ip_state(onu.id, {"success_at": time.monotonic()})
    return {"ip_address": saved, "wan_ip_address": saved_wan}


def _int_field(body: dict, key: str, *, lo: int, hi: int) -> int:
    """Field int wajib dengan rentang — menggantikan akses body[...] mentah yang
    sebelumnya jadi KeyError/TypeError (500) bila field hilang atau bertipe salah."""
    v = body.get(key)
    if not isinstance(v, int) or isinstance(v, bool) or not lo <= v <= hi:
        raise ValidationError(f"{key} must be a number {lo}..{hi}, got {short_repr(v)}")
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
    if not isinstance(v, int) or isinstance(v, bool)\
            or not 1 <= v <= BIGINT_MAX:
        raise ValidationError(f"{key} must be an id number, got {short_repr(v)}")
    return v


def _opt_int_field(body: dict, key: str, *, lo: int, hi: int) -> int | None:
    """Field int opsional berentang: None berarti tidak dikirim,
    selain itu wajib int sejati dalam rentang. Field yang hanya
    dipakai sebagian mode (vlan_id pada mode tag/hybrid) tetap
    dinilai di sini: nilai bertipe asing pada mode yang tidak
    memakainya sebelumnya diabaikan diam-diam (putaran 85)."""
    v = body.get(key)
    if v is None:
        return None
    if not isinstance(v, int) or isinstance(v, bool) or not lo <= v <= hi:
        raise ValidationError(f"{key} must be a number {lo}..{hi}, got {short_repr(v)}")
    return v


def _vlan_list_field(body: dict, key: str) -> list[int] | None:
    """Daftar nomor VLAN opsional dari body bebas: None berarti
    tidak dikirim; selain itu wajib daftar int sejati 1..4094.
    Dinilai sebelum builder dan mode apa pun, supaya allowed_vlans
    bertipe asing tidak lolos diam-diam pada mode yang tidak
    memakainya (putaran 85)."""
    v = body.get(key)
    if v is None:
        return None
    if not isinstance(v, list):
        raise ValidationError(f"{key} must be a list of VLAN numbers, got {short_repr(v)}")
    out = []
    for item in v:
        if not isinstance(item, int) or isinstance(item, bool)\
                or not 1 <= item <= 4094:
            raise ValidationError(
                f"{key} must be a list of VLAN numbers 1..4094, got {short_repr(item)}")
        out.append(item)
    return out


def _bool_field(body: dict, key: str, default: bool) -> bool:
    v = body.get(key, default)
    if not isinstance(v, bool):
        raise ValidationError(f"{key} must be boolean, got {short_repr(v)}")
    return v


def _required_bool_field(body: dict, key: str) -> bool:
    """Bool wajib disebut eksplisit (putaran 288).

    enabled pada eth-port/wifi-port sebelumnya ber-bawaan True:
    body yang bermaksud hanya mengubah VLAN port ikut menyalakan
    port yang sengaja dikunci operator. Keadaan port adalah
    keputusan operator, bukan nilai bawaan: absen dijawab 422
    seperti mode yang sudah wajib lewat _str_field."""
    if key not in body:
        raise ValidationError(f"{key} is required")
    return _bool_field(body, key, False)


def _str_field(body: dict, key: str) -> str:
    v = body.get(key)
    if not isinstance(v, str) or v == "":
        raise ValidationError(f"{key} is required")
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
        raise ValidationError(f"{key} must be text, got {type(v).__name__}")
    return v


def _required_str_field(body: dict, key: str) -> str:
    """String wajib disebut eksplisit (putaran 290).

    dhcp eth-port dan auth_mode wifi-port sebelumnya ber-bawaan
    "none"/"wpa2": body yang bermaksud hanya mengubah VLAN port
    ikut memasang dhcp-ip no-ctrl atau auth wpa2-psk ke
    perangkat. Keadaan port adalah keputusan operator, bukan
    nilai bawaan: absen/null dijawab 422 seperti enabled
    (putaran 288). Nilai tak sah tetap ditolak builder."""
    if body.get(key) is None:
        raise ValidationError(f"{key} is required")
    return _opt_str_field(body, key, "")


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
        # Prasyarat keadaan = 409 (putaran 211), bukan 422:
        # isian pemanggil sah, keadaan ONU yang belum siap.
        raise ConflictError("ONU has no onu_index on the OLT yet")
    if kind == "attached-vlans":
        return za.build_attached_vlans(slot, port, idx, vlan_numbers or [],
                                       previous_count=previous_vlan_count,
                                       previous_indices=previous_indices)
    if kind == "eth-port":
        return za.build_eth_port(
            slot, port, idx, eth_port=_int_field(body, "port", lo=1, hi=24),
            enabled=_required_bool_field(body, "enabled"),
            mode=_str_field(body, "mode"),
            vlan_id=_opt_int_field(body, "vlan_id", lo=1, hi=4094),
            allowed_vlans=_vlan_list_field(body, "allowed_vlans"),
            dhcp=_required_str_field(body, "dhcp"))
    if kind == "wifi-port":
        # dhcp WiFi tidak punya sintaks perangkat terbukti dan
        # builder hanya memvalidasinya tanpa mengirim: nilai
        # selain "none" sebelumnya sukses seolah kontrol DHCP
        # terpasang. Tolak jujur (putaran 290, pola putaran 121).
        wifi_dhcp = _opt_str_field(body, "dhcp", "none")
        if wifi_dhcp != "none":
            raise ValidationError(
                "WiFi DHCP control has no proven device syntax; "
                "clear dhcp")
        return za.build_wifi_port(
            slot, port, idx, wifi_port=_int_field(body, "port", lo=1, hi=8),
            enabled=_required_bool_field(body, "enabled"),
            mode=_str_field(body, "mode"),
            vlan_id=_opt_int_field(body, "vlan_id", lo=1, hi=4094),
            allowed_vlans=_vlan_list_field(body, "allowed_vlans"),
            ssid=_opt_str_field(body, "ssid"),
            auth_mode=_required_str_field(body, "auth_mode"),
            password=_opt_str_field(body, "password"),
            dhcp=wifi_dhcp)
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
            old_vlan=body.get("_old_wan_vlan"),
            pppoe_username=_opt_str_field(body, "pppoe_username"),
            pppoe_password=_opt_str_field(body, "pppoe_password"),
            wan_ip=_opt_str_field(body, "wan_ip"),
            subnet_mask=_opt_str_field(body, "subnet_mask"),
            gateway=_opt_str_field(body, "gateway"),
            dns=_opt_str_field(body, "dns"),
            wan_remote=body.get("wan_remote") is True)
    if kind in ("voip-enable", "voip-disable"):
        # port tidak memilih port POTS (protokol berlaku se-ONU,
        # dinyatakan modal), tetapi nilai sampahnya sebelumnya
        # sukses diam-diam karena field ini tidak pernah
        # divalidasi: port bukan int/bool/di luar rentang POTS
        # katalog (voip_ports maks 32) adalah kesalahan bentuk
        # permintaan, bukan perintah sah (putaran 292).
        _opt_int_field(body, "port", lo=1, hi=32)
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
                raise ValidationError(f"VoIP {key} must be text")
            if isinstance(value, str) and value.strip():
                raise ValidationError(
                    f"VoIP {key} cannot be provisioned via the OLT CLI: there is no "
                    "proven SIP account syntax; only the sip/none protocol "
                    "is supported")
        return za.build_voip(slot, port, idx, enabled=kind == "voip-enable")
    if kind == "replace-sn":
        return za.build_replace_sn(slot, port, idx, onu_type=onu.onu_type or "ALL-ONT",
                                   new_sn=_str_field(body, "new_sn"))
    if kind == "move":
        return za.build_replace_sn(_int_field(body, "board", lo=1, hi=64),
                                   _int_field(body, "port", lo=1, hi=64), idx,
                                   onu_type=onu.onu_type or "ALL-ONT",
                                   new_sn=onu.serial_number)
    raise ValidationError(f"kind {kind} has no command builder")


async def _onu_type_conflict(db: AsyncSession, body: dict) -> str | None:
    """Bentrok baris tipe untuk aksi onu-type, baris dikunci
    FOR SHARE. Kunci bertahan sampai commit pemanggil:
    titik pra-CLI di dalam kunci tulis menahannya selama
    CLI dan tulis balik, titik sesudah CLI menahannya
    sampai commit tulis balik (putaran 297)."""
    type_id = body.get("onu_type_id")
    if not isinstance(type_id, int) or isinstance(type_id, bool):
        return None
    locked_type = await db.scalar(
        select(OnuType).where(OnuType.id == type_id)
        .with_for_update(read=True)
        .execution_options(populate_existing=True))
    if locked_type is None:
        return "The selected ONU type no longer exists"
    if locked_type.is_active is False:
        return "The selected ONU type has been disabled"
    sent_name = str(body.get("onu_type_name") or "")
    if sent_name and (locked_type.name or "").lower()\
            != sent_name.lower():
        return ("The selected ONU type was renamed to "
                f"{locked_type.name}")
    return None


async def _identity_conflict(db: AsyncSession, kind: str, onu: Onu, body: dict,
                             target_pon_id: int | None, olt: Olt) -> str | None:
    """Bentrok identitas untuk replace-sn/move, dicek sesudah kunci baris
    diambil dan sekali lagi sesudah CLI sebelum commit (DRY: satu
    definisi bentrok untuk kedua titik). Mengembalikan pesan bentrok
    atau None."""
    if kind == "onu-type":
        # Tipe yang akan terikat dikunci FOR SHARE dan dinilai
        # ulang di kedua titik (putaran 297, sisa B296-2):
        # prepare membaca baris tipe lalu commit log niat
        # melepas kunci apa pun sebelum CLI, jadi ganti nama/
        # nonaktif/hapus tipe bisa mendarat di jendela itu.
        # Tanpa penilaian ulang, tulis balik mengikat nama
        # snapshot basi (atau menabrak FK baris terhapus
        # menjadi 500) sesudah perangkat sudah berubah.
        # Nama dibandingkan case-insensitive: ganti huruf
        # besar/kecil saja adalah identitas yang sama bagi
        # pencocokan sinkron (guard update tipe).
        type_conflict = await _onu_type_conflict(db, body)
        if type_conflict is not None:
            return type_conflict
    if kind == "replace-sn":
        new_sn = normalize_serial(str(body.get("new_sn", "")))
        if new_sn and await onu_repo.exists_serial(
                db, onu.olt_id, new_sn, exclude_id=onu.id):
            return f"ONU {new_sn} is already registered on this OLT"
    if kind == "move" and target_pon_id is not None:
        # Invariant splitter-PON yang sama dengan gerbang enqueue
        # job move (onu_service.splitter_pon_conflict): aksi
        # langsung tidak boleh meninggalkan splitter terikat PON
        # asal pada ONU yang sudah berpindah PON.
        conflict = await onu_service.splitter_pon_conflict(
            db, onu, target_pon_id)
        if conflict is not None:
            return conflict
        # Empat kolom (putaran 595): kapasitas dan label penuh
        # saja yang dibaca; entitas penuh menarik
        # description/ifindex/state yang dibuang.
        target = (await db.execute(select(
            PonPort.id, PonPort.slot, PonPort.port,
            PonPort.max_onus).where(
            PonPort.id == target_pon_id))).first()
        if target is None:
            return "The target PON no longer exists"
        capacity = target.max_onus or olt.max_onu_per_port
        # Hitungan index-only lewat uq_onu_ponport_index (putaran
        # 87 E): count(pon_port_id) atas predikat PON saja,
        # pengecualian diri dihitung di Python. Predikat id !=
        # memaksa heap per ONU karena id tidak ada di indeks itu.
        # ONU pemindah adalah baris aktif (deleted_at None dari
        # resolusi aksi), jadi ia terhitung tepat bila PON-nya
        # sudah PON tujuan; semantik sama dengan filter id lama.
        used = (await db.execute(select(func.count(Onu.pon_port_id)).where(
            Onu.pon_port_id == target.id, Onu.deleted_at.is_(None),
        ))).scalar_one()
        if onu.deleted_at is None and onu.pon_port_id == target.id:
            used -= 1
        if capacity and used >= capacity:
            return f"Target PON {target.slot}/{target.port} is full ({used}/{capacity} ONU)"
        if onu.onu_index is not None and capacity and onu.onu_index > capacity:
            return (f"ONU ID {onu.onu_index} exceeds the target PON capacity "
                    f"{target.slot}/{target.port} ({capacity})")
        if onu.onu_index is not None:
            clash = (await db.execute(select(Onu.id).where(
                Onu.pon_port_id == target.id, Onu.onu_index == onu.onu_index,
                Onu.deleted_at.is_(None), Onu.id != onu.id))).scalars().first()
            if clash is not None:
                return (f"ONU ID {onu.onu_index} is already in use on the target PON "
                        f"{target.slot}/{target.port}")
    return None


_LOCK_BUSY = object()


def _is_lock_busy(exc: DBAPIError) -> bool:
    """Galat kunci yang layak dicoba ulang: lock timeout (55P03)
    dan deadlock (40P01). DBAPIError lain (koneksi putus, galat
    sintaks) bukan "sibuk": menelannya sebagai 409 menyamarkan
    kegagalan DB sungguhan (putaran 110)."""
    orig = getattr(exc, "orig", None)
    code = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
    return code in ("55P03", "40P01")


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
            # lock_timeout hanya untuk percobaan kunci ini
            # (304 B4): pernyataan berikutnya dalam transaksi
            # yang sama (insert log niat, tulis balik) tidak
            # boleh ikut terbatasi 5 detik.
            await db.execute(text("SET LOCAL lock_timeout = '0'"))
            return row
        except DBAPIError as exc:
            await db.rollback()
            if not _is_lock_busy(exc):
                raise
            if attempt + 1 < attempts:
                await asyncio.sleep(1.5)
    return _LOCK_BUSY


async def _lock_onu_and_target_pon(db, onu_id: int, target_pon_id: int,
                                   *, attempts: int):
    """Kunci baris move dengan urutan tunggal PonPort -> ONU.

    Fase tulis sinkron mengunci OLT lalu menulis PonPort sebelum
    baris ONU; prepare move lama mengunci ONU dulu lalu PonPort
    tujuan sehingga keduanya bisa deadlock 40P01 (putaran 110).
    Urutan di sini disamakan: PonPort tujuan dulu, baru ONU.
    Percobaan ulang mengunci ulang keduanya sesudah rollback.
    """
    for attempt in range(attempts):
        await db.execute(text("SET LOCAL lock_timeout = '5000'"))
        try:
            await db.scalar(select(PonPort.id).where(
                PonPort.id == target_pon_id).with_for_update())
            row = await db.scalar(select(Onu).where(
                Onu.id == onu_id, Onu.deleted_at.is_(None)).with_for_update())
            # Sama seperti _lock_onu_row (304 B4).
            await db.execute(text("SET LOCAL lock_timeout = '0'"))
            return row
        except DBAPIError as exc:
            await db.rollback()
            if not _is_lock_busy(exc):
                raise
            if attempt + 1 < attempts:
                await asyncio.sleep(1.5)
    return _LOCK_BUSY


def _assert_built_identity(onu, built_identity) -> None:
    """Posisi ONU masih sama dengan yang dipakai membangun perintah?

    Perintah CLI menunjuk gpon-onu_1/<slot>/<port>:<idx> dari identitas
    saat pembangunan. Job move/replace yang selesai sesudahnya
    memindahkan ONU dan posisi lama bisa ditempati ONU lain: kirim
    perintah lama berarti menulis ke device yang salah.
    """
    if (onu.pon_port_id, onu.onu_index, onu.serial_number) != built_identity:
        raise ConflictError(
            "The ONU moved position or changed serial number; refresh and try again")


async def _mgmt_tcont_profile_name(db: AsyncSession, olt_id: int) -> str | None:
    """Nama profil tcont manajemen dari katalog: satu scalar.

    Peringkat pola voipmng > mgmt > mng adalah urutan pertama,
    lalu arah upload (tcont adalah hulu), khusus OLT ini
    mengalahkan global, lalu id terkecil. Bentuk lama menembak
    satu scalar per pola berurutan (sampai tiga round trip per
    enqueue IP manajemen); peringkat CASE di sini memilih baris
    yang sama persis karena pola yang lebih khusus selalu
    dinilai sebelum pola yang lebih umum yang juga cocok
    dengannya (nama ber-voipmng juga cocok %mng%, nama ber-mgmt
    dan ber-mng dinilai mgmt). Hanya profil aktif (katalog yang
    sama dengan dropdown otorisasi): profil nonaktif tidak
    pernah sampai ke device atau sudah dimatikan operator."""
    rank = case(
        (SpeedProfile.name.ilike("%voipmng%"), 0),
        (SpeedProfile.name.ilike("%mgmt%"), 1),
        else_=2)
    row = (await db.execute(
        select(SpeedProfile.name, SpeedProfile.device_profile_id).where(
            or_(SpeedProfile.name.ilike("%voipmng%"),
                SpeedProfile.name.ilike("%mgmt%"),
                SpeedProfile.name.ilike("%mng%")),
            SpeedProfile.is_active.is_(True),
            (SpeedProfile.olt_id == olt_id)
            | SpeedProfile.olt_id.is_(None))
        .order_by(
            rank,
            case((SpeedProfile.direction == "upload", 0), else_=1),
            case((SpeedProfile.olt_id.is_(None), 1), else_=0),
            SpeedProfile.id).limit(1))).first()
    if row is None:
        return None
    # Nama tcont di perangkat bukan selalu nama katalog:
    # baris warisan SmartOLT bernama VOIPMNG-10M menunjuk
    # profil perangkat SMARTOLT-VOIPMNG-10M (terbukti GBB
    # dan TGR 2026-12-11: tcont 2 profile VOIPMNG-10M
    # ditolak perangkat). device_profile_id membawa nama
    # perangkat dengan akhiran arah _UP/_DN dari push profil
    # kecepatan; profil tcont manajemen adalah nama dasarnya.
    device_name = row.device_profile_id or row.name
    for suffix in ("_UP", "_DN"):
        if device_name.endswith(suffix):
            device_name = device_name[:-len(suffix)]
            break
    return device_name


async def _prepare_mgmt_ip(db: AsyncSession, onu, body: dict) -> dict:
    """Validasi + resolusi IP Manajemen (popup SmartOLT).

    VLAN wajib bertipe management di master OLT ini, profil tcont
    manajemen dicari dari katalog profil OLT, subnet boleh prefix atau
    netmask titik. Dipakai pintu enqueue (422 cepat) dan jalur eksekusi
    worker; hasil resolusi (_mgmt_vlan_number, _mgmt_profile) ikut di
    payload job supaya worker tidak menebak ulang.
    """
    # wan_remote bukan-bool ("true", 1) sebelumnya dinilai False
    # diam-diam oleh `is True` di builder/driver: akses jarak jauh
    # tetap mati padahal operator mengira menyala (putaran 85).
    if body.get("wan_remote") is not None\
            and not isinstance(body.get("wan_remote"), bool):
        raise ValidationError(
            f"wan_remote must be boolean, got {short_repr(body.get('wan_remote'))}")
    mode = body.get("mode")
    if mode not in ("inactive", "dhcp", "static"):
        raise ValidationError("mode must be inactive, dhcp, or static")
    # wan_remote wajib disebut eksplisit pada mode aktif
    # (putaran 290): absen/null sebelumnya dinilai False oleh
    # `is True` di builder sehingga panggilan yang hanya
    # mengubah VLAN/IP manajemen ikut mematikan akses jarak
    # jauh manajemen. Inactive tetap boleh absen (UI mengirim
    # hanya {mode} dan wan_remote true di sana sudah ditolak).
    if mode in ("dhcp", "static")\
            and not isinstance(body.get("wan_remote"), bool):
        raise ValidationError(
            "wan_remote is required (true/false) for dhcp/static "
            "management IP")
    # Field terisi yang tidak diterapkan mode ditolak jujur
    # (putaran 121): dhcp dengan ip/gateway terisi sebelumnya
    # sukses seolah trio statis ikut terpasang, dan inactive
    # membuang vlan_id/ip/wan_remote tanpa 422. UI mengirim ip
    # hanya pada static dan hanya {mode} pada inactive, jadi
    # penolakan ini hanya menjaga pemanggil API langsung.
    def _filled(key: str) -> bool:
        value = body.get(key)
        return value is not None and not (
            isinstance(value, str) and not value.strip())

    if mode == "inactive":
        for key in ("vlan_id", "ip", "netmask", "gateway"):
            if _filled(key):
                raise ValidationError(
                    f"Inactive mode does not apply {key}; clear {key}")
        if body.get("wan_remote") is True:
            raise ValidationError(
                "Inactive mode does not apply wan_remote; remote "
                "access requires an active management IP")
    elif mode == "dhcp":
        for key in ("ip", "netmask", "gateway"):
            if _filled(key):
                raise ValidationError(
                    f"DHCP mode does not apply {key}; clear {key} "
                    "or use static mode")
    raw_mask = body.get("netmask")
    if raw_mask is not None:
        if isinstance(raw_mask, int) and not isinstance(raw_mask, bool):
            prefix = raw_mask
        elif isinstance(raw_mask, str) and raw_mask.strip().isascii()\
                and raw_mask.strip().isdigit():
            # strict_int, bukan int() polos: isdigit() menerima digit
            # Unicode non-ASCII (mis. superskrip) yang membuat int()
            # melempar ValueError, dan string digit di atas batas
            # konversi Python (4300 digit) meledak dengan cara yang
            # sama. Keduanya harus jatuh ke prefix=None lalu ditolak
            # builder sebagai 422, bukan 500.
            prefix = strict_int(raw_mask)
        else:
            prefix = None
        if prefix is not None:
            if not 0 <= prefix <= 32:
                raise ValidationError("subnet prefix must be 0 to 32")
            mask_int = (0xFFFFFFFF << (32 - prefix)) & 0xFFFFFFFF if prefix else 0
            body = {**body, "netmask": ".".join(
                str((mask_int >> s) & 0xFF) for s in (24, 16, 8, 0))}
    if mode != "inactive":
        vlan_master_id = _id_field(body, "vlan_id")
        # Gerbang empat kolom (putaran 594): yang dinilai hanya
        # is_active/olt_id/type dan nomor vlan_id untuk payload;
        # db.get entitas penuh ikut menarik JSONB uplink_ports
        # dan nama/deskripsi tanpa pernah dibaca. Baris hilang
        # tetap None, pesan penolakan tidak berubah.
        vlan_row = (await db.execute(
            select(Vlan.is_active, Vlan.olt_id, Vlan.type,
                   Vlan.vlan_id)
            .where(Vlan.id == vlan_master_id))).first() \
            if vlan_master_id else None
        # VLAN nonaktif (dinonaktifkan operator atau push gagal)
        # ditolak seperti semua jalur pemakai VLAN lain: dropdown
        # hanya menawarkan yang aktif, panggilan API langsung tidak
        # boleh memasang infrastruktur manajemen di VLAN mati.
        if vlan_row is None or vlan_row.is_active is False\
                or vlan_row.olt_id not in (None, onu.olt_id):
            raise ValidationError("Unknown management VLAN on this OLT")
        if vlan_row.type != "management":
            raise ValidationError(
                f"VLAN {vlan_row.vlan_id} is not marked as management yet; "
                "mark it first on the OLT VLAN page")
        profile_name = await _mgmt_tcont_profile_name(db, onu.olt_id)
        if not profile_name and onu.download_speed_profile_id:
            profile_name = await db.scalar(
                select(SpeedProfile.name).where(
                    SpeedProfile.id == onu.download_speed_profile_id))
        if not profile_name:
            raise ValidationError(
                "Management tcont profile not found in this OLT catalog")
        body = {**body, "_mgmt_vlan_number": vlan_row.vlan_id,
                "_mgmt_profile": profile_name}
    if mode == "static":
        # Trio statis dinilai sebagai satu kesatuan sebelum job
        # dibuat (mask kontigu, gateway di subnet bila diisi, IP
        # bukan gateway/jaringan/broadcast) dan disimpan kanonis:
        # builder hanya memeriksa per-field, jadi trio mustahil
        # sebelumnya terpasang sebagai ip-host yang tidak
        # terjangkau sementara job sukses. Gateway wajib
        # (putaran 179 D3): bentuk ip-host tanpa gateway belum
        # terbukti di perangkat, dan komentar lama yang
        # menyatakan builder mengirim 0.0.0.0 bertentangan
        # dengan builder yang menolaknya — permintaan lolos
        # prepare lalu gagal permanen di worker. Kontrak kini
        # satu: trio lengkap dinilai di sini dan di builder.
        # Netmask wajib eksplisit (putaran 163): mask kosong
        # sebelumnya ditebak /24 diam-diam sehingga trio dinilai
        # terhadap subnet karangan dan mask salah terpasang
        # sementara job sukses; WAN static menolak mask kosong
        # lewat normalize yang sama. Prefix int/digit sudah
        # diubah ke bentuk titik di atas.
        try:
            ip, netmask, gateway = normalize_static_ipv4(
                body.get("ip"), body.get("netmask"),
                body.get("gateway"), ip_label="management IP")
        except StaticIpv4Error as exc:
            raise ValidationError(str(exc)) from None
        body = {**body, "ip": ip, "netmask": netmask,
                "gateway": gateway}
        await _reject_duplicate_static_mgmt_ip(db, onu, body)
    return body


async def _reject_duplicate_static_mgmt_ip(db: AsyncSession, onu,
                                           body: dict, *,
                                           lock: bool = False) -> None:
    """IP manajemen statis tidak boleh dipakai dua ONU di VLAN yang sama.

    Dicek di pintu masuk (422 cepat) dan dicek ulang di dalam kunci
    tulis sebelum CLI dengan kunci advisory per (olt, vlan, ip)
    sampai commit tulis balik (pola _reject_duplicate_static_wan_ip):
    tanpa cek ulang berkunci, aksi langsung bersamaan bisa lolos cek
    prepare selagi aksi pertama masih CLI lalu memasang IP yang sama.
    """
    if body.get("mode") != "static" or not body.get("ip")\
            or not body.get("_mgmt_vlan_number"):
        return
    if lock:
        await onu_repo.lock_static_mgmt_ip(
            db, onu.olt_id, body["_mgmt_vlan_number"], body["ip"])
    holder = await onu_repo.static_mgmt_ip_holder(
        db, onu.olt_id, body["ip"], body["_mgmt_vlan_number"], onu.id)
    if holder:
        raise ValidationError(
            f"Management IP {body['ip']} is already used by ONU {holder} on "
            f"management VLAN {body['_mgmt_vlan_number']}; "
            "choose another IP")


# Bentuk kredensial PPPoE satu definisi di core.pppoe (impor di
# atas), dipakai juga gerbang authorize dan validasi wan_mode
# TR-069 supaya kredensial yang tersimpan selalu bisa
# diterapkan di kedua jalur.


def _parse_wan_remote(body: dict) -> bool:
    """Pilihan akses jarak jauh WAN formulir Mode ONU -> boolean.

    Satu definisi untuk jalur OMCI (_prepare_onu_mode) dan jalur
    TR-069 (run_action): wan_remote bukan-bool ditolak 422
    (dinilai False diam-diam oleh `is True` tanpa cek ini,
    putaran 85), "acl" belum didukung, nilai asing ditolak."""
    if body.get("wan_remote") is not None\
            and not isinstance(body.get("wan_remote"), bool):
        raise ValidationError(
            f"wan_remote must be boolean, got {short_repr(body.get('wan_remote'))}")
    access = body.get("wan_remote_access")
    if access is not None and not isinstance(access, str):
        raise ValidationError(
            f"wan_remote_access must be text, got {type(access).__name__}")
    # Pilihan akses jarak jauh wajib disebut eksplisit (putaran
    # 290): keduanya absen/null sebelumnya dinilai "disabled"
    # sehingga panggilan yang hanya mengubah WAN VLAN ikut
    # mematikan akses jarak jauh yang sengaja dinyalakan
    # operator. Payload job dari _prepare_onu_mode selalu
    # membawa wan_remote bool, jadi jalur worker tidak pecah.
    if not access and body.get("wan_remote") is None:
        raise ValidationError(
            "wan_remote_access is required: choose Off or From anywhere")
    remote = str(access
                 or ("any" if body.get("wan_remote") is True else "disabled")
                 ).lower()
    if remote == "acl":
        raise ValidationError(
            "Remote access only from IPs in the Remote ACL is not "
            "supported yet; choose Off or From anywhere")
    if remote not in ("disabled", "any"):
        raise ValidationError("unknown wan_remote_access")
    return remote == "any"


def _resolve_config_method(body: dict, onu) -> str:
    """Metode konfigurasi Mode ONU: "omci" atau "tr069".

    Nilai eksplisit tidak sah (teks sampah, bukan-teks) sebelumnya
    jatuh diam-diam ke jalur OMCI lewat perbandingan == "tr069"
    (putaran 163): operator yang salah ketik metode mengira WAN
    diubah lewat ACS padahal CLI OLT yang menulis. Hanya nilai
    hilang/null yang memakai metode ONU sekarang; metode hanya
    memilih cara kirim WAN (keputusan pemilik 2026-12-04).
    """
    raw = body.get("config_method")
    explicit = raw is not None
    if raw is None:
        raw = onu.config_method
    if not isinstance(raw, str) or raw.lower() not in ("omci", "tr069"):
        raise ValidationError("config_method must be omci or tr069")
    method = raw.lower()
    if explicit and method == "tr069"\
            and str(onu.config_method or "").lower() != "tr069":
        # Pilihan kirim TR-069 eksplisit pada ONU yang belum
        # terdaftar TR-069 sebelumnya jatuh diam-diam ke jalur
        # OMCI (cabang TR-069 run_action mensyaratkan ONU tr069
        # juga): operator mengira WAN diubah lewat ACS padahal
        # CLI OLT yang menulis. Kirim lewat ACS mustahil tanpa
        # profil/device TR-069, jadi tolak jujur (putaran 292).
        # Arah sebaliknya tetap sah: omci eksplisit pada ONU
        # tr069 hanya memilih cara kirim WAN (DECISIONS
        # 2026-12-04).
        raise ValidationError(
            "ONU is not registered for TR-069; install a TR-069 "
            "profile first or choose the OMCI method")
    return method


def _prepare_onu_mode(onu, body: dict) -> dict:
    """Validasi Mode ONU OMCI di pintu masuk (422 cepat di popup).

    Mengembalikan payload teresolusi untuk job onu_mode: wan_vlan
    terisi dari body atau nilai ONU sekarang, old_vlan untuk upsert
    L2, wan_remote boolean dari pilihan akses jarak jauh formulir.
    """
    onu_mode = str(body.get("onu_mode") or "").lower()
    if onu_mode not in ("routing", "bridging"):
        raise ValidationError("onu_mode must be routing or bridging")
    # Field terisi yang tidak diterapkan mode terpilih sebelumnya
    # dibuang diam-diam (cermin gerbang TR-069 wan_mode putaran
    # 139): UI mengirim null untuk field tak terpakai dan
    # "webpage" untuk bridging.
    def _filled(key: str) -> bool:
        value = body.get(key)
        return value is not None and not (
            isinstance(value, str) and not value.strip())

    _creds = ("pppoe_username", "pppoe_password")
    _trio = ("wan_ip", "subnet_mask", "gateway")
    # NAT jalur OMCI (putaran 290): builder PPPoE selalu
    # mengirim `pppoe 1 nat enable` dan ip-host tidak punya
    # saklar NAT terbukti, jadi nat false tidak bisa diterapkan
    # dan nat pada mode lain tidak dipakai. Bentuk lama
    # menerima nat apa pun (termasuk bukan bool) lalu
    # mengabaikannya sambil menjawab sukses.
    if body.get("nat") is not None\
            and not isinstance(body.get("nat"), bool):
        raise ValidationError(
            f"nat must be boolean, got {short_repr(body.get('nat'))}")
    _wan_mode_raw = str(body.get("wan_mode") or "").lower()
    if onu_mode == "bridging":
        if _wan_mode_raw not in ("", "webpage", "bridging"):
            raise ValidationError(
                "Bridging mode does not use a service WAN mode")
        _unused = _creds + _trio + ("dns", "nat")
    elif _wan_mode_raw == "webpage":
        _unused = _creds + _trio + ("dns", "nat")
    elif _wan_mode_raw == "dhcp":
        _unused = _creds + _trio + ("dns", "nat")
    elif _wan_mode_raw == "pppoe":
        _unused = _trio + ("dns",)
        if body.get("nat") is False:
            raise ValidationError(
                "NAT cannot be disabled via OMCI ONU Mode: the "
                "proven PPPoE syntax always enables NAT; use the "
                "TR-069 WAN settings to disable NAT")
    elif _wan_mode_raw == "static":
        _unused = _creds + ("nat",)
    else:
        _unused = ()
    for _key in _unused:
        if _filled(_key):
            raise ValidationError(
                f"Field {_key} is not used by this mode; clear it")
    # Hanya wan_vlan hilang/null yang jatuh ke nilai ONU sekarang
    # (payload teresolusi): nilai eksplisit tidak sah (0, False,
    # "") sebelumnya ditelan fallback `or` sehingga job berjalan
    # dengan VLAN sekarang seolah operator memilihnya, bukan 422
    # (putaran 163). UI mengirim null untuk isian kosong.
    wan_vlan = body.get("wan_vlan")
    if wan_vlan is None:
        wan_vlan = onu.wan_vlan
    if not isinstance(wan_vlan, int) or isinstance(wan_vlan, bool)\
            or not 1 <= wan_vlan <= 4094:
        raise ValidationError("WAN VLAN must be selected (1-4094)")
    remote = _parse_wan_remote(body)
    payload = {
        "onu_mode": onu_mode, "wan_vlan": wan_vlan,
        "_old_wan_vlan": onu.wan_vlan,
        "wan_remote": remote,
        # Metode eksplisit: tanpa ini run_action via_job menebak
        # metode ONU dan job OMCI berbelok ke ACS.
        "config_method": "omci",
    }
    if onu_mode == "bridging":
        return payload
    wan_mode = str(body.get("wan_mode") or "").lower()
    if wan_mode not in ("webpage", "dhcp", "static", "pppoe"):
        raise ValidationError(
            "wan_mode must be webpage, dhcp, static, or pppoe")
    payload["wan_mode"] = wan_mode
    if wan_mode == "pppoe":
        # Pertahankan-kredensial (putaran 282): password null
        # memakai password tersimpan, username null memakai
        # username tersimpan. Role User tidak melihat password
        # tersimpan di Detail ONU, jadi mengubah WAN VLAN saja
        # tidak boleh menuntutnya mengarang password baru.
        # Password dipertahankan tetap dinilai pola token CLI:
        # perintah pppoe OMCI memang tidak bisa mengirim token
        # lain, jadi password warisan di luar pola ditolak 422
        # di sini dengan sebab yang sama seperti password
        # ketikan. Payload job membawa pasangan teresolusi
        # (tersensor redact_job seperti password ketikan).
        stored_password = None
        if body.get("pppoe_password") is None:
            enc = getattr(onu, "pppoe_password_enc", None)
            if enc:
                try:
                    stored_password = decrypt_secret(enc)
                except Exception:
                    raise ValidationError(
                        "Stored PPPoE password cannot be read; "
                        "type the password again") from None
        try:
            user, password, _kept = resolve_pppoe_credentials(
                body.get("pppoe_username"), body.get("pppoe_password"),
                getattr(onu, "pppoe_username", None), stored_password,
                enforce_password_pattern=True)
        except ValueError as exc:
            raise ValidationError(str(exc)) from exc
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
                body.get("gateway"), ip_label="WAN IP address")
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
                                          payload: dict, *,
                                          lock: bool = False) -> None:
    """IP WAN statis tidak boleh dipakai dua ONU di VLAN yang sama.

    Dicek di pintu enqueue (422 cepat) dan di jalur eksekusi worker
    sebelum perintah dikirim: job lain bisa memasang IP yang sama
    selagi job ini antre. Jalur eksekusi (lock=True) memegang kunci
    advisory per (olt, vlan, ip) sebelum cek sampai commit tulis
    DB (putaran 91): tanpa kunci, dua job paralel bisa sama-sama
    lolos cek sebelum salah satu menulis DB.
    """
    if payload.get("wan_mode") != "static" or not payload.get("wan_ip"):
        return
    if lock:
        await onu_repo.lock_static_wan_ip(
            db, onu.olt_id, payload["wan_vlan"], payload["wan_ip"])
    holder = await onu_repo.static_wan_ip_holder(
        db, onu.olt_id, payload["wan_ip"], payload["wan_vlan"], onu.id)
    if holder:
        raise ValidationError(
            f"WAN IP address {payload['wan_ip']} is already used by ONU "
            f"{holder} on VLAN {payload['wan_vlan']}; choose another IP")


def _raise_for_failed_result(result: dict, fallback: str) -> None:
    """Kegagalan run_action menjadi galat job dengan sebab yang benar.

    result.transient (kegagalan sesaat driver, mis. write timeout)
    adalah DriverError supaya worker me-retry job idempoten ini
    dengan backoff; hanya penolakan deterministik device yang
    permanen (CommandRejectedError). Pola sama dengan result_error
    di drivers/errors.py untuk DriverResult (putaran 44 C-P1).
    """
    detail = result.get("detail") or fallback
    err = (DriverError(detail) if result.get("transient")
           else CommandRejectedError(detail))
    # Sinyal sesi teracuni diteruskan pada kedua cabang (putaran
    # 461, pasangan result_error): penolakan deterministik bisa
    # tetap ber-sesi teracuni bila exit penutup sesudahnya timeout,
    # dan cap zombie worker dinilai dari sinyal galat ini.
    err.session_poisoned = bool(result.get("session_poisoned"))
    # Finalisasi zombie (putaran 245): kunci hilang pada
    # payload lama berarti belum terbukti disconnect tuntas.
    err.disconnect_incomplete = bool(
        result.get("disconnect_incomplete", True))
    raise err


async def run_onu_mode_job(db: AsyncSession, job, driver) -> dict:
    """Handler worker job onu_mode: eksekusi run_action yang sama.

    Job ini adalah rantai WAN authorize/resync/replace/move
    (TR-069 mati: OMCI langsung; TR-069 aktif: delegasi
    wan_mode) sekaligus aksi Mode ONU manual. Kegagalan
    terminalnya menandai config_state failed (item 16, definisi
    bersama item 14 di onu_service): bentuk lama membiarkan
    authorize PPPoE TR-069 mati yang rantai OMCI-nya ditolak
    ONT tampil success penuh padahal WAN belum terpasang.
    Keberhasilan eksekusi OMCI menyembuhkan tanda itu; sukses
    delegasi tidak, penyembuhan milik anak wan_mode-nya.
    """
    onu_id = job.onu_id
    job_id_plain = getattr(job, "id", None)
    started_at_plain = getattr(job, "started_at", None)
    attempts_plain = getattr(job, "attempts", None)
    max_attempts_plain = getattr(job, "max_attempts", None)
    try:
        # Aktor lima kolom (putaran 593): run_action kind onu-mode
        # hanya membaca id/role/admin_id aktor (scope, gerbang
        # peran, log/created_by); entitas penuh ikut menarik
        # password_hash tanpa pernah dibaca.
        user = await load_actor(db, job.created_by) \
            if job.created_by else None
        if user is None:
            raise DriverError("ONU Mode job actor not found")
        payload = dict(job_payload(job))
        payload["confirm"] = True
        result = await run_action(
            db, onu_id, "onu-mode", payload, user,
            via_job=True, job=job)
        if not result.get("ok"):
            _raise_for_failed_result(result, "ONU Mode failed")
    except (asyncio.CancelledError, OltDeletedDuringJob):
        # Pembatalan worker (timeout/shutdown) dan OLT terhapus
        # di tengah job bukan kegagalan terminal rantai WAN:
        # worker yang menentukan retry/penutupannya.
        raise
    except Exception as exc:
        # Rollback dulu: sesi bisa teracuni kegagalan aslinya dan
        # baris ONU wajib dibaca segar sebelum penanda menilai
        # config_state-nya. Galat penanda sendiri (DB tidak
        # terjangkau) naik apa adanya: worker me-retry job
        # idempoten ini dan penanda dicoba lagi, bukan ditelan
        # di balik sukses palsu.
        if job_id_plain is not None:
            await db.rollback()
            # Penanda terminal hanya membaca id/deleted_at/
            # config_state (putaran 594): db.get entitas penuh
            # ikut menarik auth/pppoe password_enc dan JSONB
            # port_configs sesudah rollback, padahal penanda
            # menulisnya lewat UPDATE bersyarat dan hanya
            # menyinkronkan config_state pada objek ini.
            onu = None
            if onu_id:
                row = (await db.execute(
                    select(Onu.id, Onu.deleted_at, Onu.config_state)
                    .where(Onu.id == onu_id))).first()
                if row is not None:
                    onu = SimpleNamespace(
                        id=row.id, deleted_at=row.deleted_at,
                        config_state=row.config_state)
            await onu_service.mark_wan_chain_failed_if_terminal(
                db, job_id=job_id_plain, started_at=started_at_plain,
                attempts=attempts_plain,
                max_attempts=max_attempts_plain, onu=onu, exc=exc)
        raise
    if result.get("executed") is not False:
        # Penyembuhan tanda failed hanya membaca deleted_at/
        # config_state dan memutasi config_state (putaran 594):
        # load_only tiga kolom menjaga mutasi ORM dan commit
        # mark_success worker apa adanya, tanpa menarik
        # kredensial terenkripsi/JSONB entitas penuh. Entitas
        # yang sudah ada di identity map dari run_action tetap
        # dipakai apa adanya, sama seperti db.get lama.
        onu = await db.scalar(
            select(Onu).options(load_only(
                Onu.id, Onu.deleted_at, Onu.config_state))
            .where(Onu.id == onu_id)) if onu_id else None
        if onu is not None and getattr(onu, "deleted_at", None) is None \
                and getattr(onu, "config_state", None) == "failed":
            # WAN terbukti terpasang OMCI: tanda failed dari
            # kegagalan rantai sebelumnya sembuh. Commit ikut
            # mark_success worker yang ter-fencing token klaim.
            onu.config_state = "success"
    out = {"ok": True, "detail": result.get("detail", "")}
    if result.get("executed") is False:
        # Delegasi TR-069 (putaran 299 C5): job ini hanya
        # mengantrekan tr069_set_params dan tidak membuka sesi
        # CLI, jadi suksesnya bukan bukti sesi/kredensial CLI.
        # Penanda ini dibaca saringan bukti sesi worker dan
        # exists_cli_job_finished_since; tanpa penanda, sukses
        # delegasi menunda pengakuan kegagalan kredensial/CLI
        # berikutnya seolah login baru saja diterima.
        out["delegated"] = True
        out["delegated_job_id"] = result.get("job_id")
    return out


async def run_mgmt_ip_job(db: AsyncSession, job, driver) -> dict:
    """Handler worker job onu_mgmt_ip: eksekusi run_action yang sama.

    Aktor dari created_by job (operator yang menekan Simpan) supaya
    log aktivitas dan cek cakupan tetap atas nama operator itu.
    Kegagalan aksi menjadi kegagalan job dengan sebab yang sama.
    """
    # Aktor lima kolom, alasan sama dengan run_onu_mode_job
    # (putaran 593): kind mgmt-ip hanya membaca id/role/admin_id.
    user = await load_actor(db, job.created_by) if job.created_by else None
    if user is None:
        raise DriverError("Management IP job actor not found")
    payload = dict(job_payload(job))
    payload["confirm"] = True
    result = await run_action(db, job.onu_id, "mgmt-ip", payload, user,
                              via_job=True, job=job)
    if not result.get("ok"):
        # success False tidak selalu penolakan deterministik: hasil
        # driver bertanda transient (write timeout, sesi putus di
        # tengah) adalah kegagalan sesaat yang layak di-retry worker;
        # _raise_for_failed_result membedakan keduanya (C-P1).
        _raise_for_failed_result(result, "Management IP failed")
    out = {"ok": True, "detail": result.get("detail", "")}
    if result.get("chained_job_id") is not None:
        # Rantai pemulihan TR-069 sesudah DHCP/static (item 12):
        # id job push ikut hasil supaya pemantauan job mgmt-ip
        # bisa mengikuti pemulihannya, bukan mengira selesai.
        out["chained_job_id"] = result["chained_job_id"]
    if result.get("executed") is False:
        # Cermin penanda delegasi onu_mode (299 C5): hasil tanpa
        # eksekusi perangkat tidak membuka sesi CLI dan tidak
        # boleh terhitung bukti sesi/kredensial.
        out["delegated"] = True
        out["delegated_job_id"] = result.get("job_id")
    return out


def _apply_mgmt_ip_writeback(onu, body: dict, mgmt_numbers: set) -> None:
    """Tulis balik hasil mgmt-ip sukses ke baris ONU.

    Inactive mengunci TR-069 di perangkat (builder mengirim
    tr069-mgmt lock + no acs karena TR-069 menumpang ip-host 2),
    jadi config_method kembali omci dan genieacs_device_id
    dikosongkan supaya push berikutnya membaca pendaftaran
    pertama dan membuka akses WAN bawaan FiberHome (putaran 119,
    sisa D1 putaran 106). Tetapi tr069_profile_id adalah niat
    operator dan TIDAK ikut dihapus (item 12 antrean test ONU):
    bentuk lama mengosongkannya diam-diam, sehingga aktif lagi
    DHCP tidak tahu profil apa yang harus dipasang ulang,
    config_method tetap omci, derive ACS Detail tidak berjalan,
    dan IP lease DHCP tidak pernah terbaca padahal inform jalan.
    Lepas profil yang sesungguhnya tetap jalur tr069_remove.
    mgmt_numbers hanya dipakai mode inactive (nomor VLAN
    management yang dicabut dari service_vlan_ids)."""
    mode = body.get("mode")
    # Nomor VLAN management tampil dari service_vlan_ids (is_management),
    # jadi daftar itu ikut ditulis supaya modal dibuka ulang benar.
    # Daftar tersimpan disaring satu definisi (clean_vlan_numbers):
    # bentuk bukan daftar meledak list() TypeError dan anggota
    # korup ikut tertulis kembali permanen (putaran 145).
    svc_vlans = clean_vlan_numbers(onu.service_vlan_ids)
    if mode == "static":
        onu.mgmt_ip_mode = "static"
        if body.get("ip"):
            onu.ip_address = str(body["ip"]).strip()
        # Trio statis ikut disimpan (putaran 282): body sudah
        # terkanonisasi _prepare_mgmt_ip sebagai kesatuan, jadi
        # modal berikutnya bisa prefill mask/gateway yang sama.
        onu.mgmt_subnet_mask = body.get("netmask")
        onu.mgmt_gateway = body.get("gateway")
        if body.get("_mgmt_vlan_number") not in svc_vlans:
            svc_vlans.append(body["_mgmt_vlan_number"])
    elif mode == "inactive":
        onu.mgmt_ip_mode = "inactive"
        onu.ip_address = None
        onu.mgmt_subnet_mask = None
        onu.mgmt_gateway = None
        svc_vlans = [n for n in svc_vlans if n not in mgmt_numbers]
        if onu.config_method == "tr069":
            onu.config_method = "omci"
            onu.genieacs_device_id = None
            # tr069_profile_id dipertahankan: niat operator untuk
            # dipasang ulang saat management aktif lagi (item 12).
    elif mode == "dhcp":
        onu.mgmt_ip_mode = "dhcp"
        # Mask/gateway sewa DHCP tidak terbaca CLI: trio statis
        # lama bukan lagi konfigurasi perangkat.
        onu.mgmt_subnet_mask = None
        onu.mgmt_gateway = None
        if body.get("_mgmt_vlan_number") not in svc_vlans:
            svc_vlans.append(body["_mgmt_vlan_number"])
    if mode in ("dhcp", "static"):
        onu.wan_remote_access = body.get("wan_remote") is True
    onu.service_vlan_ids = svc_vlans


def _tr069_restore_profile_id(onu, body: dict) -> int | None:
    """Profil TR-069 yang wajib dipasang ulang sesudah mgmt-ip aktif.

    Hanya mode dhcp/static sukses pada baris yang menyimpan niat
    profil (tr069_profile_id terisi, dipertahankan inactive) tetapi
    config_method-nya bukan tr069 lagi. ONU OMCI murni tanpa profil
    tidak dikarang niatnya, dan ONU yang sudah tr069 aktif tidak
    di-push ulang. Id bool/bukan int dari baris korup bukan niat.
    """
    if body.get("mode") not in ("dhcp", "static"):
        return None
    if getattr(onu, "config_method", None) == "tr069":
        return None
    profile_id = getattr(onu, "tr069_profile_id", None)
    if not isinstance(profile_id, int) or isinstance(profile_id, bool) \
            or profile_id <= 0:
        return None
    return profile_id


async def _enqueue_tr069_restore(db: AsyncSession, *, onu_id: int,
                                 olt_id: int, profile_id: int,
                                 user_id: int, job=None) -> int:
    """Antrekan rantai tr069_push profil tersimpan (item 12).

    Builder DHCP/static hanya membangun ulang ip-host 2; tanpa
    push ini tr069-mgmt tetap terkunci/tanpa acs di perangkat dan
    config_method tetap omci sehingga derive ACS tidak membaca
    IP lease. Push yang sukses mengembalikan config_method tr069
    dan ikatan device (run_tr069_push), sesudah itu derive Detail
    mengisi ip_address dari pohon ACS. Commit di sini: tulis balik
    mgmt-ip pemanggil sudah commit, transaksi ini hanya job rantai.
    Push aktif yang sudah ada untuk ONU ini adalah pemulihan yang
    sama, id-nya dikembalikan alih-alih gagal konflik. Kegagalan
    enqueue lain naik apa adanya: job mgmt-ip di-retry worker dan
    upsert-nya idempoten, jadi rantai dicoba lagi, bukan ditelan.
    """
    if job is not None and not await job_repo.claim_owned(
            db, job.id, getattr(job, "started_at", None)):
        # Enqueue rantai ter-fencing token klaim (pola rantai
        # authorize putaran 327): zombie tidak mengantrekan push
        # di atas keadaan yang ditutup klaim pengganti.
        await db.rollback()
        raise DriverError(
            "The job was superseded by a newer claim; the TR-069 "
            "profile restore was not queued")
    from app.services.job_service import enqueue
    try:
        chained = await enqueue(
            db, "tr069_push", olt_id=olt_id, onu_id=onu_id,
            payload={"profile_id": profile_id, "vlan_mode": None},
            created_by=user_id)
    except ConflictError as exc:
        active_id = (getattr(exc, "extra", None) or {}).get(
            "active_job_id")
        await db.rollback()
        if isinstance(active_id, int) and not isinstance(active_id, bool):
            return active_id
        raise
    except BaseException:
        await db.rollback()
        raise
    await db.commit()
    return chained.id


def _apply_onu_mode_writeback(onu, body: dict) -> None:
    """Tulis balik hasil onu-mode sukses ke baris ONU.

    Cermin keadaan device yang baru terpasang (putaran 205):
    mode bukan PPPoE berarti stanza pppoe device sudah
    dilepas, jadi kredensial lama tidak boleh bertahan di DB
    sampai sinkron penuh berikutnya (definisi yang sama dengan
    cermin sinkron dan apply_derived_wan TR-069). Bridging dan
    webpage melepas ip-host 1 dan PPPoE melepas IP statis lama,
    jadi IP WAN lama bukan lagi milik ONU ini dan chip/link WAN
    tidak boleh menunjukkannya; DHCP mempertahankan IP lama
    sampai sewa baru terbaca, preseden tulis balik mgmt-ip."""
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
            # Trio + DNS ikut disimpan (putaran 282): body sudah
            # terkanonisasi _prepare_onu_mode sebagai kesatuan.
            # DNS absen berarti builder tidak mengirim
            # primary-dns, jadi DNS perangkat memang kosong.
            onu.wan_subnet_mask = body.get("subnet_mask")
            onu.wan_gateway = body.get("gateway")
            onu.wan_dns = body.get("dns")
            # OMCI hanya mengirim primary-dns: DNS sekunder
            # TR-069 lama tidak lagi ada di perangkat sesudah
            # simpan ini (putaran 284).
            onu.wan_dns_secondary = None
    if onu.wan_mode != "pppoe":
        onu.pppoe_username = None
        onu.pppoe_password_enc = None
    if onu.wan_mode in ("bridging", "webpage", "pppoe"):
        onu.wan_ip_address = None
    if onu.wan_mode != "static":
        # Trio statis lama bukan lagi konfigurasi perangkat
        # (DHCP mempertahankan wan_ip sampai sewa terbaca,
        # tetapi mask/gateway/DNS-nya kini milik sewa DHCP).
        onu.wan_subnet_mask = None
        onu.wan_gateway = None
        onu.wan_dns = None
        onu.wan_dns_secondary = None


async def run_action(db: AsyncSession, onu_id: int, kind: str, body: dict,
                     user: User, *, via_job: bool = False,
                     job=None) -> dict:
    """Satu pintu POST /api/onus/{id}/actions/{kind}.

    via_job=True hanya dari handler worker job onu_mgmt_ip: kind yang
    biasanya diantrekan dieksekusi langsung di sini, dan kunci tulis
    OLT tidak diambil ulang karena worker sudah memegangnya.
    """
    # Cakupan dulu: ONU di luar scope menjawab 404 sebelum 501/403
    # membocorkan keberadaan kind untuk id di luar cakupan (R10-3).
    onu, pon = await _onu_and_pon(db, onu_id, user)
    if not isinstance(kind, str) or not isinstance(body, dict) or any(
            not isinstance(key, str) for key in body):
        # kind list unhashable/body bukan objek/kunci bukan teks
        # sebelumnya meledak TypeError 500 (putaran 139).
        raise ValidationError("ONU action body must be an object")
    _reject_unsafe_action_text(body)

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
    # Metode dinilai untuk setiap onu-mode, bukan hanya ONU
    # TR-069: config_method sampah pada ONU OMCI juga tidak boleh
    # lolos diam-diam seolah operator memilih OMCI.
    _onu_mode_method = _resolve_config_method(body, onu)\
        if kind == "onu-mode" else None
    if kind == "onu-mode" and onu.config_method == "tr069"\
            and _onu_mode_method == "tr069":
        # Hak atas Mode ONU mengikuti aksinya, bukan metode
        # kirimnya (putaran 214): jalur OMCI di bawah tidak
        # menggerbang peran untuk onu-mode (MANAGER_KINDS tidak
        # memuatnya, PRD 3.7 memberi User hak ubah mode), jadi
        # jalur TR-069 tidak boleh menolak User yang sama.
        # Pengecualian diteruskan sempit ke enqueue set-params
        # wan_mode; aksi TR-069 lain tetap manager-only.
        _reject_foreign_action_fields(kind, body, via_job=via_job)
        ensure_confirmed(kind, body)
        # Akses jarak jauh WAN tidak diterapkan jalur wan_mode
        # TR-069 (per vendor ia milik kartu Security: ACL
        # FiberHome, AclServices Huawei). Perubahan pilihan di
        # modal ini ditolak jujur alih-alih dibuang diam-diam
        # sambil menjawab sukses; pilihan yang sama dengan
        # keadaan sekarang adalah no-op yang sah karena formulir
        # selalu mengirim nilai awalnya.
        if "wan_remote_access" in body or "wan_remote" in body:
            if _parse_wan_remote(body) != bool(onu.wan_remote_access):
                raise ValidationError(
                    "TR-069 ONU WAN remote access is changed via the "
                    "Security card in ONU Detail, not ONU Mode; "
                    "save the access change there")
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
        try:
            job_id = await tr069_service.enqueue_action(
                db, onu.id, "set-params",
                {"section": "wan_mode", "fields": fields}, user,
                allow_user_wan_mode=True)
        except ConflictError as exc:
            # Delegasi idempoten terhadap retry induknya
            # (putaran 301 C6): enqueue_action commit di dalam
            # handler, jadi worker yang restart di antara
            # commit delegasi dan mark_success induk membuat
            # induk di-requeue dan mendelegasi ulang. Anak
            # aktif yang isinya sama adalah delegasi percobaan
            # sebelumnya — induk sukses sebagai delegasi ke
            # anak itu, bukan gagal terminal ConflictError
            # padahal perubahan sedang diterapkan. Anak aktif
            # ber-isi berbeda tetap konflik jujur.
            active_id = (exc.extra or {}).get("active_job_id")
            if not via_job or not active_id:
                raise
            from app.models.job import Job as _Job

            active = await db.get(_Job, active_id)
            active_fields = ((active.payload or {}).get("fields")
                             if active is not None else None)
            core = ("onu_mode", "wan_mode", "wan_vlan",
                    "pppoe_username", "wan_ip", "subnet_mask",
                    "gateway", "dns")
            # Password PPPoE dan NAT ikut dinilai (putaran 309
            # C1): perbandingan inti lama mengecualikan
            # keduanya, jadi simpan kedua yang hanya mengubah
            # password/NAT selagi anak pertama masih aktif
            # mengadopsi anak lama dan perubahan operator
            # hilang diam-diam di balik sukses delegasi.
            # Password kosong di induk berarti "pakai password
            # tersimpan": anak yang sama menandai resolusinya
            # dengan _pppoe_password_kept, jadi bentuk itu
            # setara; password eksplisit wajib sama persis.
            parent_pw = fields.get("pppoe_password")
            child_pw = (active_fields.get("pppoe_password")
                        if isinstance(active_fields, dict) else None)
            child_kept = isinstance(active_fields, dict)\
                and active_fields.get("_pppoe_password_kept") is True
            password_same = (parent_pw == child_pw) or (
                parent_pw is None and child_kept)
            # NAT dinilai sesudah kanonisasi yang sama dengan
            # validasi enqueue anak (fields anak sudah
            # terkanonisasi _strict_bool; induk membawa nilai
            # mentah modal).
            nat_same = isinstance(active_fields, dict)\
                and tr069_service._strict_bool(
                    active_fields.get("nat"))\
                == tr069_service._strict_bool(fields.get("nat"))
            if active is None or active.job_type != "tr069_set_params"\
                    or (active.payload or {}).get("section") != "wan_mode"\
                    or not isinstance(active_fields, dict)\
                    or not password_same or not nat_same\
                    or any(active_fields.get(k) != fields.get(k)
                           for k in core):
                raise
            job_id = active_id
        return {"ok": True, "executed": False, "job_id": job_id,
                "detail": f"job tr069_set_params #{job_id} created",
                "commands": []}
    if kind in za.UNSUPPORTED_KINDS:
        raise NotSupportedError(za.UNSUPPORTED_KINDS[kind])
    if kind not in za.SUPPORTED_KINDS:
        raise NotFoundError(f"kind {kind} is unknown")
    if kind in MANAGER_KINDS and user.role not in MANAGERS:
        raise ForbiddenError(f"Action {kind} requires the manager role")
    _reject_foreign_action_fields(kind, body, via_job=via_job)
    ensure_confirmed(kind, body)

    # external-id: kolom DB saja, tidak menyentuh perangkat.
    if kind == "external-id":
        # Kunci wajib disebut (putaran 288): body {} sebelumnya
        # mengosongkan external_id diam-diam karena body.get
        # menjawab None dan field itu boleh dikosongkan. Null
        # eksplisit tetap perintah kosongkan yang sah.
        if "external_id" not in body:
            raise ValidationError(
                "external_id is required (send null to clear it)")
        from pydantic import ValidationError as PydanticValidationError

        from app.schemas.onu import OnuInfoBody
        try:
            info = OnuInfoBody.model_validate({"external_id": body.get("external_id")})
        except PydanticValidationError as exc:
            # Tanpa ini, external_id >50 karakter jadi 500 (bukan AppError).
            # Ringkasan tanpa gema input, sama seperti handler 422 global.
            raise ValidationError(format_validation_errors(exc.errors())) from exc
        await onu_service.update_info_by_id(db, onu.id, info, user)
        return {"ok": True, "executed": False, "detail": "external_id saved to the database",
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
                raise ValidationError("new_sn is required")
            onu_type_name = body.get("onu_type_name")
            if onu_type_name is not None\
                    and not isinstance(onu_type_name, str):
                # Bukan teks sebelumnya masuk payload job apa
                # adanya (putaran 139).
                raise ValidationError("onu_type_name must be text")
            payload = {"serial_number": new_sn,
                       "onu_type": onu_type_name}
        elif kind == "move":
            board = _int_field(body, "board", lo=1, hi=64)
            port = _int_field(body, "port", lo=1, hi=64)
            # id saja (putaran 595): payload hanya membawa id PON.
            target_id = (await db.execute(select(PonPort.id).where(
                PonPort.olt_id == onu.olt_id, PonPort.slot == board,
                PonPort.port == port))).scalar_one_or_none()
            if target_id is None:
                raise NotFoundError(
                    f"Target PON {board}/{port} not found on this OLT")
            payload = {"pon_port_id": target_id}
        elif kind == "delete":
            # Alasan hapus dari popup (prototipe 2026-12-02); divalidasi di
            # _validate_job_payload (other wajib rincian). Tipe dicek di
            # sini: reason berbentuk list meledak TypeError (unhashable)
            # pada cek `in DELETE_REASONS`, bukan 422.
            reason = body.get("reason")
            details = body.get("details")
            if reason is not None and not isinstance(reason, str):
                raise ValidationError("reason must be text")
            if details is not None and not isinstance(details, str):
                raise ValidationError("details must be text")
            payload = {"reason": reason, "details": details}
        elif kind == "mgmt-ip":
            # Validasi penuh di pintu masuk (422 cepat di popup), lalu
            # payload teresolusi yang sama dieksekusi worker.
            payload = await _prepare_mgmt_ip(db, onu, body)
        elif kind == "onu-mode":
            payload = _prepare_onu_mode(onu, body)
            await _reject_duplicate_static_wan_ip(db, onu, payload)
        # Konfirmasi sudah dinilai ensure_confirmed di atas:
        # teruskan ke gerbang destruktif satuan _enqueue_for_onu
        # (putaran 294) untuk kind yang mewajibkannya. delete dan
        # restore-factory ikut wajib confirm sejak putaran 300,
        # tetapi penerusannya tertinggal: payload delete tanpa
        # confirm ditolak gerbang enqueue walau operator sudah
        # mengetik serial di dialog (2026-12-11).
        if kind in ("reboot", "disable", "delete", "restore-factory",
                    "replace-sn"):
            payload = {**(payload or {}), "confirm": True}
        # Berkunci id: serial kembar antar-OLT dalam satu scope
        # tidak boleh membuntukan aksi per-id ini (putaran 157).
        job_id = await onu_service.enqueue_onu_job_by_id(
            db, onu.id, JOB_KINDS[kind], user, payload)
        return {"ok": True, "executed": False, "job_id": job_id,
                "detail": f"job {JOB_KINDS[kind]} #{job_id} created", "commands": []}

    olt = await db.get(Olt, onu.olt_id)
    if olt is None or getattr(olt, "deleted_at", None) is not None:
        raise NotFoundError(f"OLT {onu.olt_id} not found")
    if getattr(olt, "is_active", True) is False:
        # Aksi langsung menulis ke perangkat tanpa melewati worker:
        # gate OLT nonaktif harus ada di sini, bukan hanya di enqueue
        # job. Kind berbasis job di atas sudah melewati gate yang sama
        # di enqueue_onu_job.
        raise ConflictError(f"OLT {olt.id} is inactive; enable it before queueing a job")
    if olt.vendor != "zte":
        raise NotSupportedError(f"Vendor {olt.vendor} is not supported yet for action {kind}")

    # Gate config_state, konsisten dengan jalur job: ONU yang sedang "configuring"
    # (authorize berjalan) tidak boleh ditimpa aksi langsung — perintahnya bisa hilang
    # saat authorize selesai. ONU "failed" tetap diizinkan: aksi langsung justru jalur
    # perbaikan untuk config yang gagal, dan memblokirnya akan mengunci ONU itu.
    if onu.config_state == "configuring":
        # 409 sejajar gerbang job untuk keadaan yang sama
        # (putaran 211); komentar di atas memang menjanjikan
        # konsistensi itu.
        raise ConflictError(
            "The ONU is being configured (authorize running); wait until it completes")

    vlan_numbers = None
    previous_vlan_count = None
    previous_indices = None
    # Master VLAN yang akan terikat aksi ini dan wajib tetap
    # non-management sampai commit tulis balik: dikunci FOR SHARE
    # dan dicek ulang di dalam kunci tulis sebelum CLI (pola cek
    # ulang identitas/IP statis sesudah commit log niat).
    bound_vlan_master_ids: list[int] = []
    if kind == "attached-vlans":
        # Body bebas: vlans wajib daftar nomor. vlans=5 meledak TypeError
        # saat diiterasi dan anggota [["x"]] meledak TypeError unhashable
        # pada cek `in known` — keduanya 500, harus 422.
        # Field vlans wajib disebut (putaran 288): absen/null
        # sebelumnya diperlakukan persis daftar kosong eksplisit,
        # sehingga body cacat {"confirm": true} tanpa vlans
        # melepas SELURUH VLAN layanan pelanggan dari perangkat
        # alih-alih menjawab 422. Daftar kosong eksplisit []
        # tetap perintah lepas-semua yang sah.
        if "vlans" not in body or body.get("vlans") is None:
            raise ValidationError(
                "vlans is required: send the full list of VLAN numbers "
                "(an empty list detaches every service VLAN)")
        raw_vlans = body.get("vlans")
        if not isinstance(raw_vlans, list):
            raise ValidationError("vlans must be a list of VLAN numbers")
        else:
            if len(raw_vlans) > 512:
                # Daftar tanpa batas sebelumnya diiterasi penuh dan
                # digemakan utuh ke pesan galat (putaran 139).
                raise ValidationError(
                    "vlans allows at most 512 numbers per request")
            wanted = []
            for n in raw_vlans:
                if isinstance(n, int) and not isinstance(n, bool):
                    wanted.append(n)
                elif isinstance(n, str) and n.isascii() and n.isdigit():
                    # strict_int, bukan int() polos: string digit di
                    # atas batas konversi Python (4300 digit) membuat
                    # int() melempar ValueError menjadi 500; nilai
                    # semacam itu bukan nomor VLAN sah dan harus 422.
                    parsed = strict_int(n)
                    if parsed is None:
                        raise ValidationError(
                            "vlans must be a list of VLAN numbers (numeric)")
                    wanted.append(parsed)
                else:
                    raise ValidationError("vlans must be a list of VLAN numbers (numeric)")
        vlans = await onu_repo.list_vlans(db, onu.olt_id, scope_olt_ids(user))
        # service_vlan_ids adalah JSONB dari sinkron perangkat: anggota
        # korup (string nonangka, null, bool) tidak boleh meledak jadi
        # 500 lewat int(n). Hanya nomor VLAN sah yang dihitung sebagai
        # terpasang; sisanya bukan VLAN yang bisa dipertahankan.
        existing = set(clean_vlan_numbers(onu.service_vlan_ids))
        # VLAN yang sudah terpasang di perangkat boleh dipertahankan walau belum
        # terdaftar di master — kalau tidak, ONU dengan VLAN device-only tidak bisa
        # diubah sama sekali, padahal UI menjanjikan VLAN tersembunyi dipertahankan.
        # Ini TIDAK membuka penambahan VLAN baru sembarangan: yang diizinkan di luar
        # master hanyalah yang memang sudah ada di `service_vlan_ids` ONU ini.
        known = {v.vlan_id for v in vlans} | existing
        unknown = [n for n in wanted if n not in known]
        if unknown:
            from app.core.exceptions import short_repr

            raise ValidationError(
                f"VLAN not registered on this OLT: {short_repr(unknown)}")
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
        # Master efektif per nomor (baris OLT menang atas global
        # bernomor sama, putaran 232): himpunan management dan
        # peta baris dari daftar urutan id bisa memenangkan baris
        # global, sehingga nomor yang master OLT-nya internet
        # ditolak sebagai management dan gerbang egress/kunci
        # menilai baris yang salah.
        master_by_number = onu_repo.effective_vlan_by_number(
            vlans, onu.olt_id)
        management = {n for n, v in master_by_number.items()
                      if v.type == "management"}
        # Himpunan manajemen diteruskan ke eksekusi driver
        # (putaran 295): indeks service-port ber-VLAN manajemen
        # tidak boleh disentuh attached-VLAN.
        body["_attached_management_vlans"] = sorted(management)
        new_management = [n for n in vlan_numbers if n in management and n not in existing]
        if new_management:
            raise ValidationError(
                f"Management VLAN cannot be added to an ONU: {new_management}")
        # VLAN BARU yang ditambahkan wajib punya jalan keluar uplink
        # (gerbang yang sama dengan authorize): VLAN yang sudah
        # terpasang dipertahankan tanpa gerbang. Putusan egress
        # dibaca sekali untuk seluruh kandidat (putaran 290),
        # kegagalan pertama menurut urutan vlan_numbers.
        new_masters = []
        for n in vlan_numbers:
            if n in existing:
                continue
            master = master_by_number.get(n)
            if master is not None:
                bound_vlan_master_ids.append(master.id)
                new_masters.append(master)
        await onu_service.require_vlans_egress(
            db, new_masters, onu.olt_id, exclude_onu_id=onu.id)
        previous_vlan_count = len(existing)
        # Indeks service-port nyata dari sinkron inventaris. Pengurangan
        # tanpa indeks nyata bisa meninggalkan service-port tidak
        # kontigu meneruskan VLAN lama: tolak jujur sampai sinkron
        # berikutnya mencatat indeksnya.
        previous_indices = recorded_service_port_indices(
            onu.service_port_indices)
        # Daftar tersimpan yang memuat entri di luar domain builder
        # (1..512) adalah daftar tidak terbaca, bukan daftar parsial
        # hasil saringan diam-diam: menyaringnya membuat pengurangan
        # VLAN meninggalkan service-port di luar domain tetap
        # meneruskan VLAN lama (putaran 107 D7). previous_indices
        # None menahan pengurangan sampai sinkron berikutnya.
        if len(vlan_numbers) < len(existing) and previous_indices is None:
            raise ValidationError(
                "This ONU service-port index is not recorded from the device yet; "
                "sync the OLT first before removing VLANs")
    if kind in ("eth-port", "wifi-port"):
        # VLAN port harus dikenal di master OLT ini dan bukan VLAN management.
        # Sebelumnya hanya rentang 1..4094 yang dicek, jadi VLAN management / VLAN
        # OLT lain / VLAN belum terdaftar bisa dipasang lewat API langsung.
        vlans = await onu_repo.list_vlans(db, onu.olt_id, scope_olt_ids(user))
        # Peta efektif yang sama dengan attached-vlans: baris OLT
        # menang atas global bernomor sama (putaran 232).
        by_number = onu_repo.effective_vlan_by_number(vlans, onu.olt_id)
        for label, value in (("vlan_id", body.get("vlan_id")),):
            if value is not None:
                if not isinstance(value, int) or isinstance(value, bool):
                    raise ValidationError(f"{label} must be a VLAN number (numeric)")
                row = by_number.get(value)
                if row is None:
                    raise ValidationError(f"VLAN {value} is not registered on this OLT")
                if row.type == "management":
                    raise ValidationError(f"VLAN {value} is a management VLAN")
                bound_vlan_master_ids.append(row.id)
                await onu_service.require_vlan_egress(db, row, onu.olt_id)
        allowed = body.get("allowed_vlans")
        # allowed_vlans hanya dipakai builder pada mode trunk/hybrid;
        # mode lain mengabaikannya, jadi validasinya pun hanya di sana.
        # Absen (None) pada trunk/hybrid sama bahayanya dengan daftar
        # kosong: builder tidak mengirim perintah daftar dan daftar
        # lama perangkat bertahan diam-diam (putaran 110).
        if body.get("mode") in ("trunk", "hybrid"):
            if allowed is None:
                raise ValidationError(
                    "Trunk/hybrid mode requires at least one allowed VLAN")
            if not isinstance(allowed, list):
                raise ValidationError("allowed_vlans must be a list of numbers")
            # Trunk/hybrid dengan allowed kosong tidak punya perintah hapus yang
            # terbukti, jadi kirimannya hanya akan diam-diam mempertahankan daftar
            # lama — tolak di sini daripada menyesatkan.
            if len(allowed) == 0:
                raise ValidationError(
                    "Trunk/hybrid mode requires at least one allowed VLAN")
            for n in allowed:
                if not isinstance(n, int) or isinstance(n, bool):
                    raise ValidationError("allowed_vlans must be a list of numbers")
            # Dedup + batas 32 SEBELUM loop egress: daftar mentah berisi
            # ratusan ribu duplikat dulu menjalankan query egress per
            # item dan menahan koneksi pool.
            try:
                allowed_numbers = za.validate_vlans(allowed)
            except (ValueError, TypeError) as exc:
                raise ValidationError(str(exc)) from exc
            # Baris dinilai dalam urutan daftar: galat keberadaan/
            # management dan galat egress sama-sama dilaporkan
            # pada nomor pertama yang gagal (urutan loop lama),
            # tetapi bukti egress dibaca sekali untuk seluruh
            # kandidat (putaran 290).
            allowed_rows = []
            allowed_error: ValidationError | None = None
            for n in allowed_numbers:
                row = by_number.get(n)
                if row is None:
                    allowed_error = ValidationError(
                        f"VLAN {n} is not registered on this OLT")
                    break
                if row.type == "management":
                    allowed_error = ValidationError(
                        f"VLAN {n} is a management VLAN")
                    break
                bound_vlan_master_ids.append(row.id)
                allowed_rows.append(row)
            await onu_service.require_vlans_egress(
                db, allowed_rows, onu.olt_id)
            if allowed_error is not None:
                raise allowed_error
    if kind == "onu-type":
        # onu_type_id "abc"/true diteruskan ke db.get meledak DataError
        # 22P02 / memilih tipe 1 diam-diam; wajib int di sini.
        type_id = _id_field(body, "onu_type_id")
        # name/is_active saja (putaran 596): gerbang aktif dan
        # nama yang dikirim ke perangkat, bukan layout katalog.
        onu_type = (await db.execute(select(
            OnuType.name, OnuType.is_active).where(
            OnuType.id == type_id))).first() if type_id else None
        if onu_type is None:
            raise ValidationError("unknown onu_type_id")
        # config_options sudah memfilter tipe nonaktif, tapi API langsung bisa
        # melewatinya — tolak di sini seperti speed profile (`is False`, bukan
        # `not`, supaya objek tanpa atribut is_active tidak salah ditolak).
        if onu_type.is_active is False:
            raise ValidationError("An inactive ONU type cannot be applied")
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
        if not isinstance(raw_sn, str) or not is_valid_gpon_serial(raw_sn):
            raise ValidationError(GPON_SERIAL_HINT)
        new_sn = normalize_serial(raw_sn)
        if new_sn == normalize_serial(onu.serial_number):
            raise ValidationError("New serial number is the same as the current one")
        if new_sn and await onu_repo.exists_serial(db, onu.olt_id, new_sn):
            raise ValidationError(f"ONU {new_sn} is already registered on this OLT")
    target_pon_id = None
    if kind == "move":
        board, port = body.get("board"), body.get("port")
        if not isinstance(board, int) or isinstance(board, bool)\
                or not isinstance(port, int) or isinstance(port, bool):
            raise ValidationError("move requires board and port (target PON numbers)")
        # Kolom gerbang saja (putaran 595): down/kapasitas/label.
        target = (await db.execute(select(
            PonPort.id, PonPort.slot, PonPort.port,
            PonPort.oper_state, PonPort.max_onus).where(
            PonPort.olt_id == onu.olt_id, PonPort.slot == board, PonPort.port == port
        ))).first()
        if target is None:
            raise ValidationError("The target PON is not synced in this OLT database yet")
        # PON tujuan yang tidak aktif atau penuh tidak bisa menerima ONU
        # pindahan: tolak sebelum perintah dikirim, bukan gagal di
        # perangkat sesudah ONU terlanjur dilepas dari PON asalnya.
        # Definisi down yang sama dengan gerbang enqueue/worker move.
        down_error = onu_service.pon_move_down_error(target)
        if down_error is not None:
            raise ValidationError(down_error)
        capacity = target.max_onus or olt.max_onu_per_port
        # count(pon_port_id): index-only lewat uq_onu_ponport_index
        # parsial, count(id) memaksa heap per ONU (putaran 87 E).
        used = (await db.execute(select(func.count(Onu.pon_port_id)).where(
            Onu.pon_port_id == target.id, Onu.deleted_at.is_(None)
        ))).scalar_one()
        if capacity and used >= capacity:
            raise ValidationError(
                f"Target PON {board}/{port} is full ({used}/{capacity} ONU)")
        if onu.onu_index is not None and capacity and onu.onu_index > capacity:
            raise ValidationError(
                f"ONU ID {onu.onu_index} exceeds the target PON capacity {board}/{port} ({capacity})")
        target_pon_id = target.id
        if onu.onu_index is not None:
            clash = (await db.execute(select(Onu).where(
                Onu.pon_port_id == target.id, Onu.onu_index == onu.onu_index,
                Onu.deleted_at.is_(None), Onu.id != onu.id
            ))).scalars().first()
            if clash is not None:
                raise ValidationError(
                    f"ONU ID {onu.onu_index} is already in use on the target PON {board}/{port}")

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
    # Move mengunci PonPort tujuan sebelum ONU (urutan tunggal
    # yang sama dengan fase tulis sinkron, putaran 110); aksi lain
    # cukup kunci ONU.
    if target_pon_id is not None:
        locked = await _lock_onu_and_target_pon(
            db, onu.id, target_pon_id, attempts=4)
    else:
        locked = await _lock_onu_row(db, onu.id, attempts=4)
    if locked is _LOCK_BUSY:
        raise _conflict(
            "The ONU is being changed by another action; try again shortly")
    if locked is None:
        raise _conflict("The ONU has changed or been deleted; refresh and try again")
    onu = locked
    try:
        _assert_built_identity(onu, built_identity)
    except ConflictError as exc:
        await db.rollback()
        raise _conflict(str(exc)) from exc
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

    # Registrasi transport aksi ini (putaran 248): bukti zombie
    # cap di bawah dinilai dari transport yang benar-benar
    # dipakai aksi ini; di dalam job worker daftar worker yang
    # aktif dipakai apa adanya.
    ensure_transport_tracking()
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
                    "The ONU is being changed by another action; try again shortly")
            if not await lock_stack.enter_async_context(olt_cli_lock(
                    device_key(getattr(olt, "host", None), olt.id,
                               getattr(olt, "cli_port", None),
                               getattr(olt, "snmp_port", None)))):
                raise ConflictError(
                    "The OLT is in use by another write session; try again shortly")
            # Jendela zombie batas keras (182 C3): kunci advisory
            # sudah lepas saat job tulis dicatat JobTimeoutError,
            # selagi thread transport-nya masih bisa mengirim
            # perintah. Jalur job tertahan jendela klaim 179 C1;
            # aksi langsung ini membuka sesi config kedua di
            # tengah thread itu tanpa probe yang sama. Dicek di
            # dalam kunci supaya job yang timeout di antara cek
            # awal dan perolehan kunci tetap tertangkap.
            if await job_repo.timeout_zombie_write_active(
                    db, olt_id=olt.id,
                    host=getattr(olt, "host", None),
                    cli_port=getattr(olt, "cli_port", None),
                    snmp_port=getattr(olt, "snmp_port", None)):
                raise ConflictError(
                    "The previous OLT write session just passed its "
                    "timeout and may still be running; try again "
                    "shortly")
            # Job tulis yang sedang running tidak dinilai probe
            # zombie (269 C4): kunci advisory normalnya menahan
            # jalur ini, tetapi koneksi kunci job itu bisa mati
            # (restart DB) selagi handler-nya lanjut mengirim
            # perintah dan heartbeat-nya pulih sebelum stale.
            # Cek baris running di dalam kunci menutup jendela
            # itu untuk sesi CLI perangkat dan job pengubah
            # device ONU ini (ACS tanpa sesi CLI).
            if await job_repo.active_write_job_id(
                    db, olt.id, job_repo.WRITE_JOB_TYPES, -1,
                    host=getattr(olt, "host", None),
                    cli_port=getattr(olt, "cli_port", None),
                    snmp_port=getattr(olt, "snmp_port", None)) is not None\
                    or await job_repo.active_onu_write_job_id(
                        db, onu.id,
                        job_repo.DEVICE_WRITE_JOB_TYPES) is not None:
                raise ConflictError(
                    "A write job for this OLT or ONU is still "
                    "running; try again shortly")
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
                "The ONU moved position or changed serial number; refresh and try again")
        try:
            _assert_built_identity(fresh, built_identity)
        except ConflictError as exc:
            raise _conflict(str(exc)) from exc
        onu = fresh
        if kind == "onu-type":
            # Tipe dinilai ulang dan dikunci FOR SHARE di
            # dalam kunci tulis, tepat sebelum perintah
            # dikirim (putaran 297): penilaian pra-commit
            # log niat kehilangan kuncinya pada commit itu,
            # jadi ganti nama/nonaktif/hapus tipe selagi
            # menunggu kunci tulis atau selama CLI tidak
            # boleh lagi mengirim nama snapshot lama ke
            # perangkat. Kunci ini bertahan sampai commit
            # tulis balik sesudah CLI, menahan FOR UPDATE
            # ganti nama/hapus yang penjaga pemakaiannya
            # lalu melihat ikatan ini.
            type_conflict = await _onu_type_conflict(db, body)
            if type_conflict is not None:
                await db.rollback()
                raise _conflict(type_conflict)
        if kind == "onu-mode":
            # Cek ulang IP statis di dalam kunci tulis, sesudah commit
            # log niat: kunci advisory per (olt, vlan, ip) diambil di
            # sini dan lepas pada commit akhir run_action, jadi
            # cek-push-tulis atomik terhadap job TR-069/OMCI lain yang
            # memasang IP yang sama (putaran 91). Cek prepare sebelum
            # log niat tetap ada sebagai penolakan cepat.
            await _reject_duplicate_static_wan_ip(
                db, onu, body, lock=True)
        if kind == "mgmt-ip":
            # Cek ulang pemegang IP manajemen statis di dalam kunci
            # tulis, pola yang sama dengan IP WAN di atas: cek
            # prepare sebelum commit log niat tidak atomik terhadap
            # aksi langsung bersamaan untuk ONU lain.
            await _reject_duplicate_static_mgmt_ip(
                db, onu, body, lock=True)
        if bound_vlan_master_ids:
            # Master yang akan terikat dikunci FOR SHARE dan dicek
            # ulang di sini: commit log niat melepas bacaan validasi
            # awal, dan ubah tipe menjadi management yang mendarat
            # sesudahnya tidak boleh ikut terikat oleh aksi ini.
            # Kunci bertahan sampai commit tulis balik sesudah CLI,
            # jadi ubah tipe bersamaan menunggu lalu ditolak
            # _ensure_unused karena rujukannya sudah ada.
            locked_vlans = await onu_repo.lock_vlans_share(
                db, bound_vlan_master_ids)
            for master_id in bound_vlan_master_ids:
                row = locked_vlans.get(master_id)
                if row is None or row.is_active is False:
                    raise _conflict(
                        "The VLAN changed concurrently; refresh and try again")
                if row.type == "management":
                    raise _conflict(
                        f"VLAN {row.vlan_id} changed to management "
                        "concurrently; refresh and try again")
        try:
            # Serial fisik penghuni posisi diverifikasi di dalam kunci
            # tulis sebelum perintah pertama: identitas DB yang tidak
            # berubah tidak membuktikan posisi masih dihuni serial
            # yang sama (putaran 107 D1).
            await onu_service._require_position_serial(driver, pon, onu)
            # security-mgmt (Akses Remote WAN) tidak didukung sebagian ONT:
            # kegagalannya dilewati dengan catatan, inti IP Manajemen tetap
            # dinilai dari perintah ip-host/infrastruktur.
            if kind == "attached-vlans":
                # Upsert terhadap keadaan perangkat (putaran
                # 295): driver membaca peta service-port dan
                # melindungi indeks manajemen; commands di atas
                # tetap catatan niat di log intent.
                result = await driver.set_attached_vlans(
                    pon.slot, pon.port, onu.onu_index,
                    vlans=vlan_numbers or [],
                    management_vlans=set(
                        body.get("_attached_management_vlans") or []))
            elif kind == "mgmt-ip":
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
        except asyncio.CancelledError as exc:
            if not via_job and not zombie_proven_clean(exc):
                # Request dibatalkan di tengah CLI: kunci advisory
                # lepas saat konteks keluar selagi thread transport
                # masih bisa mengirim perintah, dan jalur sinkron
                # ini tidak punya baris job yang menahan penulis
                # berikutnya. Cap zombie adalah fencing-nya
                # (239 C1); penulisan cap ter-shield di latar.
                # Pembatalan yang semua transport-nya disconnect
                # tuntas membuktikan thread berakhir (finalisasi
                # putaran 245, dinilai dari registrasi aksi ini
                # putaran 248) dan tidak dicap.
                # Handler ini wajib mendahului except Exception:
                # CancelledError adalah subclass Exception.
                await stamp_cli_write_zombie(device_key(
                    getattr(olt, "host", None), olt.id,
                    getattr(olt, "cli_port", None),
                    getattr(olt, "snmp_port", None)))
            raise
        except LockLostError as exc:
            # Kunci sesi tulis hilang di tengah perintah (269
            # C4): thread transport bisa masih mengirim selagi
            # penulis berikutnya melihat kunci bebas. Jalur job
            # meneruskannya apa adanya (worker mencap zombie +
            # lantai retry lewat _fail); jalur langsung mencap
            # sendiri lalu menjawab 409 yang jujur.
            if via_job:
                raise
            if not zombie_proven_clean(exc):
                await stamp_cli_write_zombie(device_key(
                    getattr(olt, "host", None), olt.id,
                    getattr(olt, "cli_port", None),
                    getattr(olt, "snmp_port", None)))
            raise ConflictError(
                "The write session lock was lost while the "
                "command was running; the device state is "
                "uncertain, sync the OLT and try again") from exc
        except Exception as exc:
            if is_session_refusal(exc):
                if via_job:
                    # Jalur job: biarkan SessionRefusedError naik apa
                    # adanya supaya worker menunda job sampai sesi
                    # lain selesai (keputusan pemilik 2026-12-02).
                    # ConflictError adalah galat permanen di worker.
                    raise
                raise ConflictError(
                    "The OLT rejected a new write session; try again shortly") from exc
            if isinstance(exc, (TimeoutError, OSError, EOFError))\
                    and not isinstance(exc, DriverError):
                if not via_job and not zombie_proven_clean(exc):
                    # Timeout mentah: thread transport bisa masih
                    # mengirim perintah selagi kunci advisory lepas
                    # di bawah. Cap zombie menahan penulis
                    # berikutnya selama jendela thread (239 C1);
                    # jalur job ditahan baris JobTimeoutError-nya.
                    # Timeout mentah yang transport-nya terbukti
                    # disconnect tuntas tidak dicap (putaran 248):
                    # galat mentah tidak membawa finalisasi
                    # putaran 245, registrasi aksi ini buktinya.
                    await stamp_cli_write_zombie(device_key(
                        getattr(olt, "host", None), olt.id,
                        getattr(olt, "cli_port", None),
                        getattr(olt, "snmp_port", None)))
                raise DriverError(
                    "Failed to send the command to the OLT: the device did not respond") from exc
            if isinstance(exc, DriverError)\
                    and getattr(exc, "session_poisoned", False)\
                    and getattr(exc, "disconnect_incomplete", True)\
                    and not via_job:
                # DriverError bungkus timeout/putus transport
                # (putaran 242): sesi teracuni dan disconnect-nya
                # tidak tuntas (difinalisasi transport, putaran
                # 245), thread-nya bisa masih hidup sesudah kunci
                # lepas, sama seperti timeout mentah di atas.
                # Jalur job dicap worker saat kegagalan dicatat.
                await stamp_cli_write_zombie(device_key(
                    getattr(olt, "host", None), olt.id,
                    getattr(olt, "cli_port", None),
                    getattr(olt, "snmp_port", None)))
            raise
    if not via_job and getattr(result, "session_poisoned", False)\
            and getattr(result, "disconnect_incomplete", True):
        # Hasil gagal ber-sesi teracuni yang disconnect-nya tidak
        # tuntas jalur sinkron (putaran 242, difinalisasi 245):
        # thread transport bisa masih mengirim perintah sesudah
        # kunci advisory lepas di bawah. Cap zombie menahan
        # penulis berikutnya; jalur job dicap worker.
        await stamp_cli_write_zombie(device_key(
            getattr(olt, "host", None), olt.id,
            getattr(olt, "cli_port", None),
            getattr(olt, "snmp_port", None)))
    # Ambil lagi kunci baris untuk tulis balik (kunci dilepas commit log
    # niat sebelum CLI). Baris hilang sesudah perangkat berubah adalah
    # bentrok jujur 409, bukan tulis balik ke baris yang sudah tidak ada.
    relocked = await _lock_onu_row(db, onu.id, attempts=6)
    if relocked is _LOCK_BUSY:
        # Perangkat sudah berubah: retry job menjalankan upsert yang
        # idempoten (selisih kosong) lalu tulis balik menyusul.
        raise _conflict(
            "The device has changed, but the ONU is being changed by another action; "
            "sync the OLT, then check this ONU")
    if relocked is None:
        raise _conflict(
            "The device has changed, but the ONU has been deleted; "
            "sync the OLT, then check this ONU")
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
                "The device has changed, but the data changed concurrently "
                f"({conflict}). Sync the OLT, then check this ONU")
    # Perintah "Update attached VLANs" SUKSES = daftar service-port ONU sekarang persis
    # `vlan_numbers` (build_attached_vlans menulis satu service-port per VLAN). Simpan
    # langsung supaya modal dibuka ulang sudah tercentang benar tanpa menunggu siklus
    # sync 15 menit. Sukses menulis peta tujuan; gagal yang driver
    # laporkan petanya (terpulihkan utuh atau sebagian aktual,
    # item 9) menulis peta itu juga, supaya DB tidak tetap
    # mengklaim daftar lama success sesudah service-port hilang.
    if kind == "attached-vlans" and vlan_numbers is not None and (
            result.success
            or getattr(result, "attached_service_ports", None) is not None):
        # Peta akhir driver adalah kebenaran tulis balik
        # (putaran 295): indeks manajemen yang dipertahankan
        # dan indeks tambahan di atas maksimum tidak berbentuk
        # rentang 1..N, dan VLAN manajemen yang tidak masuk
        # daftar tujuan tetap terpasang di perangkat.
        final_map = getattr(result, "attached_service_ports", None)
        if final_map is not None:
            onu.service_vlan_ids = sorted(set(final_map.values()))
            onu.service_port_indices = sorted(final_map)
        else:
            onu.service_vlan_ids = list(vlan_numbers)
            onu.service_port_indices = list(range(1, len(vlan_numbers) + 1))
        effective_numbers = list(onu.service_vlan_ids)
        if getattr(result, "attached_partial", False):
            # Pemulihan tidak terbukti: keadaan konfigurasi
            # memang gagal, banner Detail menawarkan resync.
            onu.config_state = "failed"
        # Konsistensi dua jalur, arah kebalikan dari set_onu_vlan: bila VLAN
        # primer dihapus dari daftar attached, primer tidak boleh lagi menunjuk
        # VLAN yang sudah tidak terpasang. Penggantinya dari
        # _replacement_primary_vlan_id: nomor tersisa pertama yang punya
        # master non-management (diutamakan OLT ini, lalu global); bila tidak
        # ada, kosongkan, jangan mengarang baris master dan jangan menunjuk
        # master management yang kebetulan dipertahankan dari perangkat.
        # Bila primer masih ada di daftar, tidak diubah. Daftar kosong tidak
        # mungkin lolos validasi (validate_vlans menolaknya), jadi cabang
        # kosong hanya pertahanan.
        # Hanya nomor VLAN primer lama yang dinilai (putaran
        # 594): skalar vlan_id, bukan entitas penuh ber-JSONB
        # uplink_ports. Nomor NOT NULL, jadi None persis berarti
        # baris master hilang, sama seperti db.get lama.
        old_primary_number = await db.scalar(
            select(Vlan.vlan_id).where(Vlan.id == onu.vlan_id)) \
            if onu.vlan_id else None
        if old_primary_number is not None \
                and old_primary_number not in effective_numbers:
            onu.vlan_id = await _replacement_primary_vlan_id(
                db, onu, effective_numbers)
    # Aksi langsung yang mengubah identitas di perangkat wajib ditulis balik ke DB
    # saat sukses — kalau tidak, tampilan (yang membaca DB) dan sync (yang
    # mempertahankan nilai DB lama) akan selamanya menampilkan nilai lama.
    if result.success and kind == "onu-type":
        onu.onu_type_id = body.get("onu_type_id")
        onu.onu_type = body.get("onu_type_name")
    # Port Eth/WiFi sukses wajib ditulis balik (pola sama dengan attached-vlans):
    # tanpa ini modal dibuka ulang menampilkan default, bukan nilai yang baru
    # ditulis. Hanya field non-rahasia yang disimpan (lihat port_config_entry).
    # Tulis balik sesudah perangkat sukses memakai sanitasi
    # stored_port_configs/port_config_section: JSONB korup tidak
    # boleh meledakkan job yang aksinya sudah berhasil di
    # perangkat (putaran 145).
    if result.success and (entry := port_config_entry(kind, body)) is not None:
        section_name, port_key, value = entry
        stored = stored_port_configs(onu)
        section = port_config_section(stored, section_name)
        section[port_key] = value
        stored[section_name] = section
        onu.port_configs = stored
    if result.success and kind == "wifi-clear":
        stored = stored_port_configs(onu)
        section = port_config_section(stored, "wifi")
        section.pop(str(body.get("port")), None)
        stored["wifi"] = section
        onu.port_configs = stored
    # Mgmt-IP sukses wajib ditulis balik: tanpa ini modal dibuka ulang menampilkan
    # mode/IP lama sampai sync berikutnya. DHCP tidak menimpa IP lama karena IP
    # barunya belum diketahui sampai sync berikutnya. Inactive membongkar
    # infrastruktur iphost 2 dan mengunci TR-069 yang menumpang di sana,
    # tetapi niat profil operator dipertahankan (item 12).
    tr069_restore_profile_id = None
    if result.success and kind == "mgmt-ip":
        mgmt_numbers: set = set()
        if body.get("mode") == "inactive":
            mgmt_numbers = await onu_repo.management_vlan_numbers(
                db, onu.olt_id)
        _apply_mgmt_ip_writeback(onu, body, mgmt_numbers)
        tr069_restore_profile_id = _tr069_restore_profile_id(onu, body)
    if result.success and kind == "onu-mode":
        _apply_onu_mode_writeback(onu, body)
    await log_activity(
        db, action=f"onu.action.{kind}", entity_type="onu", entity_id=str(onu.id),
        success=result.success, user_id=user.id, olt_id=onu.olt_id, onu_id=onu.id,
        raw_command=result.raw_command,
        raw_output=_redact_secrets(result.raw_output or ""),
    )
    if job is not None and not await job_repo.claim_owned(
            db, job.id, getattr(job, "started_at", None)):
        # Commit tulis balik jalur job ter-fencing (269 C5):
        # zombie job lama tidak boleh menimpa tulis balik klaim
        # pengganti untuk ONU yang sama. Perangkat sudah
        # diubah kedua eksekusi secara idempoten (upsert
        # selisih); DB klaim pengganti yang berlaku.
        await db.rollback()
        raise DriverError(
            "The job was superseded by a newer claim; the "
            "write-back was discarded")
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
                       "conflict": "final commit conflict"})
            await db.commit()
            raise _conflict(
                "The device has changed, but the data changed concurrently. "
                "Sync the OLT, then check this ONU") from exc
        raise _conflict(
            "The data conflicts with existing data") from exc
    # Aktif lagi DHCP/static dengan niat TR-069 tersimpan wajib
    # memasang ulang profilnya sebagai job rantai (item 12):
    # tulis balik mgmt-ip sudah commit di atas, jadi kegagalan
    # enqueue tidak membatalkan management yang terbukti, tetapi
    # naik sebagai galat supaya job mgmt-ip di-retry (upsert
    # idempoten) dan rantainya dicoba lagi, bukan sukses diam
    # dengan TR-069 tetap terkunci.
    chained_job_id = None
    if tr069_restore_profile_id is not None:
        chained_job_id = await _enqueue_tr069_restore(
            db, onu_id=onu.id, olt_id=onu.olt_id,
            profile_id=tr069_restore_profile_id,
            user_id=user.id, job=job)
    # Hanya perintah yang benar-benar terkirim (D23): daftar builder
    # memuat perintah sesudah titik gagal yang tidak pernah jalan.
    sent = [c for c in result.raw_command.split(" ; ") if c]
    detail = result.message or ("OK" if result.success else "The OLT rejected the command")
    if chained_job_id is not None:
        detail = (f"{detail}; TR-069 profile restore queued "
                  f"(job {chained_job_id})")
    if result.success and kind == "wifi-clear" and not result.message:
        # Sukses parsial wajib mengaku parsial (putaran 233 D6):
        # firmware tidak bisa menghapus auth/key WPA lama (bukti
        # docstring build_wifi_clear), jadi "OK" polos membuat
        # operator mengira WiFi bersih padahal kunci lama tetap
        # mengunci SSID hasil restore.
        detail = ("WiFi partially reset: the SSID name, port VLAN, and state "
                  "were restored, but the old WPA auth/key cannot be "
                  "removed by the firmware and stays active until overwritten by the "
                  "next WiFi settings")
    return {"ok": result.success, "executed": True,
            "detail": detail,
            # transient diteruskan supaya handler job membedakan
            # kegagalan sesaat (retry) dari penolakan deterministik
            # (permanen); jalur HTTP mengabaikan field ini (C-P1).
            "transient": bool(getattr(result, "transient", False)),
            "session_poisoned": bool(
                getattr(result, "session_poisoned", False)),
            "disconnect_incomplete": bool(
                getattr(result, "disconnect_incomplete", True)),
            "chained_job_id": chained_job_id,
            "commands": sent}


