"""ONU operations. API side: cached reads from DB + enqueue jobs (one commit). Worker side:
OLT writes, each logged with raw_command/raw_output; ALLOW_WRITE_COMMANDS=false refuses all
of them (PRD X.4).
"""

import csv
import io
import logging
import math
import re
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from types import SimpleNamespace
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import String, cast, delete, func, literal, or_, select, union_all
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.changes import changed_after, effective_changes
from app.core.config import settings
from app.core.exceptions import (
    short_names,
    short_repr,
    AppError,
    CommandRejectedError,
    ConflictError,
    DriverError,
    ForbiddenError,
    NotFoundError,
    NotSupportedError,
    ValidationAppError,
    integrity_constraint,
    is_deadlock_or_serialization,
    is_fk_violation,
    is_unique_violation,
)
from app.core.like import clean_search_term
from app.core.pagination import (
    require_limit,
    require_limit_offset,
    require_page,
    require_size,
)
from app.core.payload_int import (
    BIGINT_MAX, clean_vlan_numbers, job_payload, payload_id, payload_int,
    safe_float, strict_int)
from app.core.pppoe import PPPOE_PASS_RE, PPPOE_USER_RE, validate_pppoe_credentials
from app.core.profile_name import clean_profile_name
from app.core.rbac import (
    MANAGERS,
    owner_scope_id,
    require_manager,
    require_olt_filter,
    scope_olt_ids,
    scoped,
)
from app.core.serial import is_valid_cli_token, is_valid_serial, require_serial, serial_verdict
from app.core.serial import normalize_serial as _normalize_serial
from app.core.security import decrypt_secret, encrypt_secret
from app.core.signal import (
    BUCKETS, SIGNAL_RANK_STATUS, SIGNAL_STATUS_RANK, clear_optical,
    rx_bucket, valid_rx_dbm)
from app.drivers.base import OltDriver
from app.drivers.errors import is_absence_output, result_error
from app.drivers.onu_report import PPPOE_UNREADABLE, parse_management_ip, parse_pppoe, parse_wan_vlan, wan_vlan_not_management
from app.drivers.zte_onu_actions import validate_cli_text
from app.drivers.types import AuthorizeRequest, DriverResult, ModifyRequest
from app.models.activity_log import ActivityLog
from app.models.job import Job
from app.models.olt import Olt, PonPort, pon_capacity
from app.models.onu import Onu
from app.models.onu_preset import OnuPreset
from app.models.onu_type import OnuType
from app.models.splitter import Splitter
from app.models.zone import Zone
from app.models.speed_profile import SpeedProfile
from app.models.tr069 import Tr069Profile
from app.models.unconfigured_onu import UnconfiguredOnu
from app.models.user import User
from app.models.vlan import Vlan
from app.repositories import job_repo, master_data_repo, olt_repo, onu_repo
from app.repositories.activity_log_repo import log_activity
from app.schemas.base import check_coordinate_pair
from app.schemas.onu import (
    BULK_ACTIONS,
    DEFAULT_ONU_MODE,
    DEFAULT_WAN_MODE,
    AuthorizeBody,
    DeviceMetadataOut,
    OnuDetail,
    OnuInfoBody,
    OnuLog,
    OnuRow,
    OnuServiceVlan,
    PendingOnu,
    SignalPoint,
)
from app.services import job_service, master_data_service
from app.services.onu_device_metadata import (
    classify_service_vlans, parse_device_description, parse_zone_splitter)

logger = logging.getLogger(__name__)

SIGNAL_RANGES = {"24h": timedelta(hours=24), "48h": timedelta(hours=48), "7d": timedelta(days=7), "30d": timedelta(days=30)}
# Lebar bucket histori sinyal per rentang, sama seperti histori trafik
# (onu_traffic_history_service.HISTORY_BUCKETS): 24h mentah, 7d per 30
# menit, 30d per 2 jam. Baris sinyal ditulis per transisi status,
# sehingga ONU yang flap tiap menit menghasilkan puluhan ribu titik
# mentah pada rentang 30d; bucket membatasinya ke <= ~360 titik.
# Keranjang agregasi sinyal mengikuti kepadatan dummy (2026-12-03):
# 2 hari 96 titik, 1 minggu 84 titik, 1 bulan 120 titik. Keranjang
# terlalu rapat membuat garis rentang panjang terlihat bergerigi.
SIGNAL_BUCKETS: dict[str, timedelta | None] = {
    "24h": None, "48h": timedelta(minutes=30),
    "7d": timedelta(hours=2), "30d": timedelta(hours=6),
}
_SIGNAL_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
# Peringkat keburukan status untuk agregasi bucket (status terburuk
# bucket yang tampil, supaya StatusStrip frontend tetap menampilkan
# LOS pada bucket yang memuat kejadian LOS) satu definisi di
# core.signal.SIGNAL_STATUS_RANK, dipakai juga CASE SQL onu_repo.
_SIGNAL_STATUS_RANK = SIGNAL_STATUS_RANK
# Nilai sah filter daftar Configured, cermin Literal router
# (state/status): service menegakkannya lagi supaya pemanggil
# non-router tidak bisa menyelundupkan nilai di luar enum ke query.
_SEARCH_STATES = frozenset({"online", "down", "rx_warn", "not_configured"})
_ONU_STATUS_VALUES = frozenset(_SIGNAL_STATUS_RANK)
# Himpunan tertutup filter layanan/akses Configured (perintah
# pemilik 2026-12-09): nilai di luar himpunan adalah 422, bukan
# daftar kosong diam-diam. "none" pada kolom nullable berarti
# belum terisi, pola filter master.
_CONFIG_METHODS = frozenset({"omci", "tr069"})
_WAN_MODES = frozenset({"pppoe", "dhcp", "static", "bridging", "webpage", "none"})
_ONU_MODES = frozenset({"routing", "bridging", "none"})
_ADMIN_STATES = frozenset({"enabled", "disabled", "none"})
_MGMT_IP_VALUES = frozenset({"present", "none"})
_WAN_REMOTE_VALUES = frozenset({"active", "inactive"})
BULK_MAX = 200  # batas aksi massal tabel Configured; cukup besar untuk satu halaman penuh
CSV_MAX = 50_000  # batas baris export, menjaga memori API tetap terbatas


def normalize_serial(serial: str) -> str:
    """Alias kompatibilitas: definisi kanonisnya di app.core.serial, dipakai
    bersama repository supaya jalur traffic tidak melewatkan normalisasi."""
    return _normalize_serial(serial)


def normalize_customer_id(customer_id: str) -> str:
    """Hanya strip spasi tepi (bukan lower): ID pelanggan ditampilkan apa adanya,
    tapi varian ber-spasi tidak boleh jadi duplikat yang lolos cek eksak."""
    return (customer_id or "").strip()


def _is_customer_id_conflict(exc: IntegrityError) -> bool:
    """True hanya untuk pelanggaran uq_onus_customer_id_active: balapan
    dua authorize/edit bersamaan yang sama-sama lolos cek aplikasi.
    Pelanggaran constraint lain bukan duplikat customer_id dan tidak
    boleh disamarkan jadi pesan itu."""
    if not is_unique_violation(exc):
        return False
    constraint = integrity_constraint(exc) or ""
    msg = str(getattr(exc, "orig", exc))
    return "uq_onus_customer_id_active" in constraint\
        or "uq_onus_customer_id_active" in msg


def _constraint_name(exc: IntegrityError) -> str:
    return integrity_constraint(exc) or str(getattr(exc, "orig", exc))


def _onu_write_conflict(exc: IntegrityError, *, serial: str | None = None,
                        customer_id: str | None = None,
                        onu_index: int | None = None,
                        splitter_port: int | None = None) -> AppError | None:
    """Petakan balapan constraint tulis ONU ke galat klien yang spesifik.

    Cek aplikasi di _check_authorize/_update_info_onu sudah menjawab
    pesan spesifik untuk duplikat yang terlihat saat cek; yang sampai
    ke flush adalah balapan dua request bersamaan. Sebelumnya hanya
    customer_id yang dipetakan, sisanya jatuh ke 409 generik handler
    global ("Data bertentangan...") sehingga operator tidak tahu
    identitas mana yang bentrok. FK yang menabrak di flush berarti
    rujukan (zone/splitter/VLAN/profile/preset/tipe/PON) hilang di
    tengah balapan: jawab 404 seperti cek keberadaan di muka, bukan
    409 "masih dirujuk" yang arahnya terbalik. Constraint tak dikenal
    mengembalikan None: pemanggil melempar ulang supaya handler global
    mencatatnya sebagai galat server, bukan menyamarkannya."""
    name = _constraint_name(exc)
    if is_unique_violation(exc):
        if "uq_onus_customer_id_active" in name:
            return ConflictError(f"Customer ID {customer_id} is already in use")
        if "uq_onu_olt_serial" in name:
            return ConflictError(f"ONU {serial} is already registered")
        if "uq_onu_ponport_index" in name:
            return ConflictError(f"ONU ID {onu_index} is already in use on this PON")
        if "uq_onu_splitter_port" in name:
            return ConflictError(
                f"Port splitter {splitter_port} is already used by another ONU")
        return None
    if is_fk_violation(exc):
        for token, message in (
            ("splitter_id", "Splitter not found"),
            ("zone_id", "Zone not found"),
            ("vlan_id", "VLAN not found for this OLT"),
            ("speed_profile_id", "Speed profile not found for this OLT"),
            ("preset_id", "Preset not found"),
            ("onu_type_id", "ONU type not found"),
            ("pon_port_id", "PON port not found"),
            ("olt_id", "OLT not found"),
        ):
            if token in name:
                return NotFoundError(message)
        return None
    return None


async def _serial_taken(db: AsyncSession, olt_id: int, serial: str,
                        exclude_id: int | None = None) -> bool:
    # Delegasi ke repo (satu sumber query, dan seam yang dipakai tes: monkeypatch
    # onu_repo.exists_serial tetap berlaku untuk jalur replace/authorize).
    return await onu_repo.exists_serial(db, olt_id, serial, exclude_id=exclude_id)

def _row(onu: Onu, olt_name: str, slot: int, port: int, download_profile_name: str | None,
         upload_profile_name: str | None = None, vlan_number: int | None = None,
         zone_name: str | None = None, splitter_name: str | None = None,
         preset_name: str | None = None, registered_by_name: str | None = None,
         download_profile_kbps: int | None = None,
         upload_profile_kbps: int | None = None,
         olt_status: str | None = None,
         olt_last_sync_at=None,
         tr069_profile_name: str | None = None,
         fields: dict | None = None) -> dict:
    # fields membatasi kolom Onu yang dibaca: jalur daftar memuat entitas
    # terpangkas (onu_repo load_only), dan membaca atribut di luar
    # himpunan itu pada sesi async memicu lazy-load sinkron yang gagal.
    # Jalur detail membiarkan fields kosong = seluruh OnuDetail seperti
    # sebelumnya.
    # Nama zona/splitter: master dulu; master kosong -> token hasil parse
    # description perangkat (kontrak SmartOLT zone_/odb_), supaya daftar dan
    # detail menampilkan nilai yang sama (keputusan pemilik 2026-12-01:
    # splitter dari description tampil di daftar, bukan "—"). Ini hanya
    # tampilan: splitter_id/zone_id tidak diubah, filter per master tetap
    # mengikuti FK, dan baris master tidak dibuat dari sini.
    if zone_name is None or splitter_name is None:
        # Parse ringan dua token saja (putaran 117 E): baris daftar
        # tidak membaca alamat/kontak/authd, parse penuh membayar
        # lima pencarian regex tambahan per baris fallback.
        fallback_zone, fallback_splitter = parse_zone_splitter(onu.description)
        zone_name = zone_name or fallback_zone
        splitter_name = splitter_name or fallback_splitter
    wanted = fields if fields is not None else OnuDetail.model_fields
    data = {c: getattr(onu, c) for c in wanted if hasattr(onu, c)}
    if "ip_address" in wanted:
        data["ip_address"] = str(onu.ip_address) if onu.ip_address else None
    if "wan_ip_address" in wanted:
        data["wan_ip_address"] = str(onu.wan_ip_address) if onu.wan_ip_address else None
    if "port_configs" in wanted:
        # JSONB korup bukan objek menggagalkan validasi OnuDetail
        # (dict) dan Detail ONU menjawab 500: nilai bukan dict
        # disajikan sebagai belum ada konfigurasi tersimpan,
        # pola sanitasi JSONB lain (putaran 145).
        raw_configs = getattr(onu, "port_configs", None)
        # Sensor rahasia definisi bersama job (putaran 262):
        # penulis sah memang tidak pernah menyimpan sandi WiFi,
        # tetapi baris JSONB warisan/suntingan manual bisa
        # memuat kunci rahasia dan stored_port_configs
        # mempertahankannya apa adanya saat tulis ulang.
        # scrub_payload_secrets menyensor kunci rahasia di
        # kedalaman mana pun sekaligus menormalkan skalar korup
        # (int raksasa, float non-finite) lewat _json_safe_value
        # yang sama seperti putaran 157. Kunci sah port_configs
        # (enabled/mode/vlan_id/allowed_vlans/dhcp/ssid/
        # auth_mode) tidak tersentuh sensor.
        data["port_configs"] = (
            job_service.scrub_payload_secrets(raw_configs)
            if isinstance(raw_configs, dict) else None)
    out = {**data, "olt_name": olt_name, "slot": slot, "port": port,
            "download_profile_name": clean_profile_name(download_profile_name),
            "upload_profile_name": clean_profile_name(upload_profile_name),
            "download_profile_kbps": download_profile_kbps,
            "upload_profile_kbps": upload_profile_kbps,
            "vlan_number": vlan_number,
            "zone_name": zone_name, "splitter_name": splitter_name,
            "preset_name": preset_name, "registered_by_name": registered_by_name}
    # Hanya OnuDetail yang punya field ini; OnuRow mengabaikan kunci
    # asing. olt_status None (baris lama tanpa kolom ini) tidak
    # ditulis supaya default skema ("online") tetap berlaku, bukan
    # None yang ditolak validasi str.
    if olt_status is not None:
        out["olt_status"] = olt_status
        out["olt_last_sync_at"] = olt_last_sync_at
    # Nama profil TR-069 datang dari join _onu_rows (putaran 57):
    # hanya OnuDetail yang punya field-nya, baris daftar tidak
    # membawanya supaya OnuRow tidak menerima kunci asing.
    if "tr069_profile_name" in wanted:
        out["tr069_profile_name"] = tr069_profile_name
    return out

async def search_onus(db: AsyncSession, user: User, *, q: str | None, olt_id: int | None = None,
                      pon_port_id: int | None = None, state: str | None = None,
                      download_speed_profile_id: int | None = None,
                      upload_speed_profile_id: int | None = None,
                      sort: str, page: int, size: int | None,
                      signal: list[str] | None = None, status: list[str] | None = None,
                      vlan_id: int | None = None, zone_id: int | None = None,
                      splitter_id: int | None = None,
                      onu_type: str | None = None,
                      # Filter multi-nilai dari Configured (UI mengirim berulang).
                      # Bila diisi, daftar ini MENGGANTIKAN nilai tunggal di atas.
                      # Nilai "none" = kolom belum terisi (mis. splitter None).
                      olt_ids: list[int] | None = None,
                      vlan_ids: list[str] | None = None,
                      zone_ids: list[str] | None = None,
                      splitter_ids: list[str] | None = None,
                      download_speed_profile_ids: list[str] | None = None,
                      upload_speed_profile_ids: list[str] | None = None,
                      onu_types: list[str] | None = None,
                      config_methods: list[str] | None = None,
                      tr069_profile_ids: list[str] | None = None,
                      wan_modes: list[str] | None = None,
                      onu_modes: list[str] | None = None,
                      admin_states: list[str] | None = None,
                      pon_port_ids: list[int] | None = None,
                      mgmt_ip: list[str] | None = None,
                      wan_remote: list[str] | None = None) -> tuple[list[OnuRow], int]:
    # Gerbang paginasi cermin router GET /api/onus (page 1..10000,
    # size 1..200): pemanggil non-router dengan page=0 sebelumnya
    # menghasilkan offset negatif yang meledak sebagai galat SQL.
    # size None adalah jalur internal lama dan tetap dibatasi
    # plafon ekspor CSV_MAX di bawah, bukan ukuran halaman router.
    page = require_page(page)
    if size is not None:
        size = require_size(size, size_max=200)
    filters = _validate_search_filters(
        sort=sort, signal=signal, q=q, olt_id=olt_id, pon_port_id=pon_port_id,
        state=state, download_speed_profile_id=download_speed_profile_id,
        upload_speed_profile_id=upload_speed_profile_id, status=status,
        vlan_id=vlan_id, zone_id=zone_id, splitter_id=splitter_id,
        onu_type=onu_type, olt_ids=olt_ids, vlan_ids=vlan_ids,
        zone_ids=zone_ids, splitter_ids=splitter_ids,
        download_speed_profile_ids=download_speed_profile_ids,
        upload_speed_profile_ids=upload_speed_profile_ids,
        onu_types=onu_types, config_methods=config_methods,
        tr069_profile_ids=tr069_profile_ids, wan_modes=wan_modes,
        onu_modes=onu_modes, admin_states=admin_states,
        pon_port_ids=pon_port_ids, mgmt_ip=mgmt_ip,
        wan_remote=wan_remote)
    if size is None:
        # Tidak ada hasil tak terbatas: pemanggil tanpa ukuran halaman
        # dibatasi plafon ekspor yang sama.
        size = CSV_MAX
    # Nilai kanonis dari gerbang filter, bukan argumen mentah:
    # string digit "5" yang sah harus dinilai keberadaannya sebagai
    # id 5 yang sama dengan yang disaring repository.
    await _validate_filter_existence(
        db, user, filters, olt_id=filters["olt_id"],
        olt_ids=filters["olt_ids"], pon_port_id=filters["pon_port_id"])
    rows, total = await onu_repo.search(
        db, scope_olt_ids(user), sort=sort, page=page, size=size, **filters)
    return [OnuRow(**_row(*r, fields=OnuRow.model_fields)) for r in rows], total


def _validate_search_filters(*, sort: str, signal: list[str] | None,
                             q: str | None = None, olt_id: int | None = None,
                             pon_port_id: int | None = None,
                             state: str | None = None,
                             download_speed_profile_id: int | None = None,
                             upload_speed_profile_id: int | None = None,
                             status: list[str] | None = None,
                             vlan_id: int | None = None,
                             zone_id: int | None = None,
                             splitter_id: int | None = None,
                             onu_type: str | None = None,
                             olt_ids: list[int] | None = None,
                             vlan_ids: list[str] | None = None,
                             zone_ids: list[str] | None = None,
                             splitter_ids: list[str] | None = None,
                             download_speed_profile_ids: list[str] | None = None,
                             upload_speed_profile_ids: list[str] | None = None,
                             onu_types: list[str] | None = None,
                             config_methods: list[str] | None = None,
                             tr069_profile_ids: list[str] | None = None,
                             wan_modes: list[str] | None = None,
                             onu_modes: list[str] | None = None,
                             admin_states: list[str] | None = None,
                             pon_port_ids: list[int] | None = None,
                             mgmt_ip: list[str] | None = None,
                             wan_remote: list[str] | None = None) -> dict:
    """Validasi filter pencarian ONU + bentuk dict filter repository.

    Satu definisi untuk daftar Configured (search_onus) dan ekspor CSV
    streaming (open_csv_export): filter yang ditolak di daftar tidak
    boleh lolos di ekspor, dan sebaliknya.

    Router menjamin tipe lewat Query/Pydantic, tetapi service adalah
    gerbang terakhir bagi pemanggil non-router (putaran 82): nilai
    bukan-teks/bukan-daftar, id bool/float/teks non-digit, dan item
    None pada filter multi-id sebelumnya meledak AttributeError/
    ValueError/TypeError 500, menyamar sebagai id 1 (bool), terpotong
    diam-diam (float), atau berubah menjadi token "none" (None).
    Semuanya 422 di sini, dan id sah dikembalikan kanonis sebagai
    int lewat strict_int yang sama dengan gerbang payload/paginasi.
    """
    # Satu tanda "-" di depan berarti menurun; bentuk lama
    # lstrip("-") menerima "--serial" sebagai menurun diam-diam,
    # padahal kontrak sortir hanya mengenal satu tanda.
    if not isinstance(sort, str):
        raise ValidationAppError(f"Unknown sort order: {short_repr(sort)}")
    sort_name = sort[1:] if sort.startswith("-") else sort
    if sort_name not in onu_repo.SORT_COLUMNS:
        raise ValidationAppError(f"Unknown sort order: {short_repr(sort)}")
    if q is not None and not isinstance(q, str):
        raise ValidationAppError("Search term must be text")
    # Router membatasi state/status dengan Literal, tetapi service
    # adalah gerbang terakhir bagi pemanggil non-router: state tak
    # dikenal sebelumnya diabaikan diam-diam (daftar tanpa saringan)
    # dan status di luar enum onu_status meledak DataError 500 saat
    # dibandingkan ke kolom enum Postgres. Keduanya 422 di sini.
    # Tipe diperiksa sebelum keanggotaan frozenset: nilai tak-terhash
    # (list/dict) meledak TypeError pada `in`, dan wadah bukan
    # list/tuple meledak TypeError saat diiterasi.
    if state is not None and (not isinstance(state, str)
                              or state not in _SEARCH_STATES):
        raise ValidationAppError(f"Unknown state filter: {short_repr(state)}")
    if signal is not None and not isinstance(signal, (list, tuple)):
        raise ValidationAppError("Signal filter must be a list")
    for bucket in signal or []:
        if not isinstance(bucket, str) or bucket not in BUCKETS:
            raise ValidationAppError(f"Unknown signal bucket: {short_repr(bucket)}")
    if status is not None and not isinstance(status, (list, tuple)):
        raise ValidationAppError("Status filter must be a list")
    for value in status or []:
        if not isinstance(value, str) or value not in _ONU_STATUS_VALUES:
            raise ValidationAppError(f"Unknown status filter: {short_repr(value)}")
    # Filter layanan/akses himpunan tertutup yang sama polanya
    # dengan status: router membatasi Literal, service gerbang
    # terakhir; nilai tak-terhash tidak boleh meledak TypeError
    # pada pemeriksaan keanggotaan.
    def _closed(values, allowed, label):
        if values is None:
            return None
        if not isinstance(values, (list, tuple)):
            raise ValidationAppError(f"Filter {label} must be a list")
        canon = []
        for value in values:
            if not isinstance(value, str) or value not in allowed:
                raise ValidationAppError(
                    f"Filter {label} is unknown: {short_repr(value)}")
            if value not in canon:
                canon.append(value)
        return canon

    canon_config_methods = _closed(config_methods, _CONFIG_METHODS,
                                   "configuration method")
    canon_wan_modes = _closed(wan_modes, _WAN_MODES, "WAN mode")
    canon_onu_modes = _closed(onu_modes, _ONU_MODES, "ONU mode")
    canon_admin_states = _closed(admin_states, _ADMIN_STATES,
                                 "admin status")
    canon_mgmt_ip = _closed(mgmt_ip, _MGMT_IP_VALUES, "management IP")
    canon_wan_remote = _closed(wan_remote, _WAN_REMOTE_VALUES,
                               "WAN remote access")
    # Id tunggal warisan (bukan jalur router multi-nilai) sama-sama
    # wajib muat di BIGINT: nilai di luar rentang sebelumnya lolos
    # ke perbandingan kolom dan meledak DataError 500. strict_int
    # menolak bool/float/teks bebas dan mengembalikan int kanonis
    # untuk string digit, sama seperti gerbang payload worker.
    singles: dict[str, int | None] = {}
    for label, single in (("olt_id", olt_id), ("pon_port_id", pon_port_id),
                          ("vlan_id", vlan_id), ("zone_id", zone_id),
                          ("splitter_id", splitter_id),
                          ("download_speed_profile_id",
                           download_speed_profile_id),
                          ("upload_speed_profile_id",
                           upload_speed_profile_id)):
        if single is None:
            singles[label] = None
            continue
        number = strict_int(single)
        if number is None or not 1 <= number <= BIGINT_MAX:
            raise ValidationAppError(
                f"Invalid {label} filter: {short_repr(single)}")
        singles[label] = number
    # Id filter harus muat di BIGINT Postgres: isdigit saja menerima
    # string 30 digit, dan int()-nya meledak DataError 500 saat query
    # IN membandingkannya dengan kolom bigint. Tolak sebagai 422.
    if olt_ids is not None and not isinstance(olt_ids, (list, tuple)):
        raise ValidationAppError("olt_id filter must be a list")
    canon_olt_ids: list[int] | None = None
    if olt_ids is not None:
        canon_olt_ids = []
        for value in olt_ids:
            number = strict_int(value)
            if number is None or not 1 <= number <= BIGINT_MAX:
                raise ValidationAppError(f"Invalid olt_id filter: {short_repr(value)}")
            canon_olt_ids.append(number)
    if pon_port_ids is not None and not isinstance(pon_port_ids, (list, tuple)):
        raise ValidationAppError("pon_port_id filter must be a list")
    canon_pon_port_ids: list[int] | None = None
    if pon_port_ids is not None:
        canon_pon_port_ids = []
        for value in pon_port_ids:
            number = strict_int(value)
            if number is None or not 1 <= number <= BIGINT_MAX:
                raise ValidationAppError(
                    f"Invalid pon_port_id filter: {short_repr(value)}")
            if number not in canon_pon_port_ids:
                canon_pon_port_ids.append(number)
    multi: dict[str, list[str] | None] = {}
    for key, label, values in (
            ("vlan_ids", "vlan_id", vlan_ids),
            ("zone_ids", "zone_id", zone_ids),
            ("splitter_ids", "splitter_id", splitter_ids),
            ("download_speed_profile_ids", "download_speed_profile_id",
             download_speed_profile_ids),
            ("upload_speed_profile_ids", "upload_speed_profile_id",
             upload_speed_profile_ids),
            ("tr069_profile_ids", "tr069_profile_id",
             tr069_profile_ids)):
        if values is None:
            multi[key] = None
            continue
        if not isinstance(values, (list, tuple)):
            raise ValidationAppError(f"Filter {label} must be a list")
        canon: list[str] = []
        for value in values:
            # Token "none" hanya dari string "none" (semua huruf):
            # item None sebelumnya berubah menjadi token itu lewat
            # str(None) dan menyaring kolom kosong diam-diam.
            if isinstance(value, str) and value.lower() == "none":
                canon.append("none")
                continue
            number = strict_int(value)
            # strict_int menerima string digit bertanda/ber-spasi;
            # kontrak filter multi-id adalah digit ASCII polos tanpa
            # tanda, sama seperti bentuk yang dikirim UI Configured.
            if number is None or not 1 <= number <= BIGINT_MAX or (
                    isinstance(value, str) and not (
                        value.isascii() and value.isdigit()
                        and len(value) <= 19)):
                # Gema nilai dibatasi short_repr seperti cabang
                # filter lain (putaran 115): item sepanjang batas
                # URL sebelumnya digemakan utuh ke badan 422.
                raise ValidationAppError(
                    f"Invalid {label} filter: {short_repr(value)}")
            canon.append(str(number))
        multi[key] = canon
    # Tipe ONU adalah nama (katalog max 50, kolom string 50):
    # spasi tepi dibuang seperti penyimpanan perangkat (_clip),
    # kosong/kontrol/terlalu panjang tidak akan pernah cocok dan
    # sebelumnya menyaring diam-diam (kosong = tanpa saringan di
    # repository, kontrol = daftar kosong seolah tipe tidak ada).
    # Keberadaannya dinilai _validate_onu_type_filter; di sini
    # bentuknya dikanonisasi dan didedupe case-insensitive
    # (katalog unik per lower(name)), token "none" tetap token.
    def _canon_type(value) -> str:
        if not isinstance(value, str):
            raise ValidationAppError("ONU type filter must be text")
        name = value.strip()
        if not name:
            raise ValidationAppError("ONU type filter must not be empty")
        if len(name) > 50 or any(ord(c) < 32 or ord(c) == 127
                                 for c in name):
            raise ValidationAppError(
                f"Invalid ONU type filter: {short_repr(value)}")
        return "none" if name.lower() == "none" else name

    canon_onu_type = _canon_type(onu_type) if onu_type is not None else None
    canon_onu_types: list[str] | None = None
    if onu_types is not None:
        if not isinstance(onu_types, (list, tuple)):
            raise ValidationAppError("ONU type filter must be a list of text")
        canon_onu_types = []
        seen_types: set[str] = set()
        for value in onu_types:
            name = _canon_type(value)
            if name.lower() not in seen_types:
                seen_types.add(name.lower())
                canon_onu_types.append(name)
    return dict(
        q=clean_search_term(q), olt_id=singles["olt_id"],
        pon_port_id=singles["pon_port_id"],
        state=state,
        download_speed_profile_id=singles["download_speed_profile_id"],
        upload_speed_profile_id=singles["upload_speed_profile_id"],
        signal=list(signal) if signal is not None else None,
        status=list(status) if status is not None else None,
        vlan_id=singles["vlan_id"],
        zone_id=singles["zone_id"], splitter_id=singles["splitter_id"],
        onu_type=canon_onu_type,
        olt_ids=canon_olt_ids, vlan_ids=multi["vlan_ids"],
        zone_ids=multi["zone_ids"],
        splitter_ids=multi["splitter_ids"],
        download_speed_profile_ids=multi["download_speed_profile_ids"],
        upload_speed_profile_ids=multi["upload_speed_profile_ids"],
        onu_types=canon_onu_types,
        config_methods=canon_config_methods,
        tr069_profile_ids=multi["tr069_profile_ids"],
        wan_modes=canon_wan_modes, onu_modes=canon_onu_modes,
        admin_states=canon_admin_states,
        pon_port_ids=canon_pon_port_ids,
        mgmt_ip=canon_mgmt_ip, wan_remote=canon_wan_remote,
    )


def _olt_filter_ids(olt_id: int | None,
                    olt_ids: list[int] | None) -> list[int]:
    """Id filter OLT gabungan tunggal+multi, urut menaik unik.

    Cermin penggabungan _validate_olt_filters lama + require_olt_filters:
    id pertama yang hilang (urut menaik) disebut di pesan 404."""
    ids = {int(i) for i in olt_ids or []}
    if olt_id is not None:
        ids.add(int(olt_id))
    return sorted(ids)


async def _validate_filter_existence(db: AsyncSession, user: User,
                                     filters: dict, *,
                                     olt_id: int | None = None,
                                     olt_ids: list[int] | None = None,
                                     pon_port_id: int | None = None) -> None:
    """Semua filter eksplisit Configured/ekspor wajib nyata dalam scope (404).

    _validate_search_filters hanya memeriksa bentuk id (bigint);
    keberadaannya belum pernah dicek, jadi filter hantu atau milik
    tenant lain menjawab daftar/ekspor kosong seolah tidak ada ONU
    yang cocok. Satu definisi untuk daftar Configured dan ekspor
    CSV. PON port dinilai lewat OLT pemiliknya dalam scope yang
    sama; master mengikuti visibilitas daftarnya (lihat
    _master_filter_checks).

    Semua jenis filter yang terisi dinilai dalam SATU statement
    UNION ALL berlabel (putaran 108 E2): bentuk lama membayar
    sampai tiga round trip berurutan (probe OLT, probe PON, UNION
    master putaran 84) pada tiap muat Configured dan ekspor CSV
    berfilter, padahal tiap cabang hanya probe PK/indeks atas
    segelintir id. Urutan penilaian galat tidak berubah: OLT
    (id hilang terkecil), lalu PON, lalu master dalam urutan
    checks (VLAN, Zone, Splitter, download, upload), persis seperti
    rangkaian lama. Filter kosong tidak menambah query."""
    scope = scope_olt_ids(user)
    checks: list[tuple[str, list[int], object]] = []
    olt_filter_ids = _olt_filter_ids(olt_id, olt_ids)
    if olt_filter_ids:
        checks.append(("OLT", olt_filter_ids, scoped(
            select(literal("OLT").label("label"), Olt.id.label("id"))
            .where(Olt.id.in_(olt_filter_ids)), Olt.id, scope)))
    pon_filter_ids = sorted({int(i) for i in filters.get("pon_port_ids") or []}
                            | ({int(pon_port_id)} if pon_port_id is not None else set()))
    if pon_filter_ids:
        checks.append(("PON", pon_filter_ids, scoped(
            select(literal("PON").label("label"), PonPort.id.label("id"))
            .where(PonPort.id.in_(pon_filter_ids)), PonPort.olt_id, scope)))
    checks.extend(_master_filter_checks(user, filters, scope))
    # Cabang tipe ONU ikut statement yang sama (putaran 219 E):
    # bentuk lama membayar statement kedua khusus tipe pada tiap
    # muat Configured/ekspor berfilter tipe, padahal cabangnya
    # hanya dua probe indeks berlabel yang sama seperti cabang
    # id. Penilaian galatnya tetap terakhir (putaran 160):
    # cabang id dinilai dan dilaporkan lebih dulu di bawah,
    # baru ketiadaan tipe dinilai dari nama yang kembali.
    type_plan = _onu_type_filter_plan(filters)
    stmt = _existence_union(checks, type_plan, scope)
    if stmt is not None:
        found, found_names = await _run_existence_union(db, stmt)
        for label, ids, _branch in checks:
            missing = [i for i in ids if i not in found.get(label, set())]
            if not missing:
                continue
            if label == "PON":
                raise NotFoundError("PON port not found")
            raise NotFoundError(f"{label} {missing[0]} not found")
        if type_plan is not None:
            _apply_onu_type_filter_result(filters, type_plan[0],
                                          found_names)


_ONU_TYPE_LABEL = "ONU Type"


def _onu_type_filter_plan(filters: dict):
    """(wanted, lowers) filter tipe ONU, atau None bila tidak ada
    yang perlu dinilai (filter kosong atau hanya "none")."""
    wanted: list[str] = []
    seen: set[str] = set()
    raw_values = ([filters["onu_type"]] if filters.get("onu_type")
                  else []) + list(filters.get("onu_types") or [])
    for raw in raw_values:
        if raw.lower() == "none" or raw.lower() in seen:
            continue
        seen.add(raw.lower())
        wanted.append(raw)
    if not wanted:
        return None
    return wanted, [name.lower() for name in wanted]


def _onu_type_branches(scope, lowers: list[str]) -> list:
    """Dua cabang UNION ALL berlabel keberadaan tipe ONU:
    katalog global dan string device ONU aktif ter-scope,
    bentuk (label, nama) yang sama dengan cabang id
    _validate_filter_existence supaya ketiganya bisa satu
    statement (putaran 219 E)."""
    return [
        select(literal(_ONU_TYPE_LABEL).label("label"),
               OnuType.name.label("id")).where(
            func.lower(OnuType.name).in_(lowers)),
        scoped(
            select(literal(_ONU_TYPE_LABEL).label("label"),
                   Onu.onu_type.label("id")).distinct().where(
                Onu.deleted_at.is_(None),
                func.lower(Onu.onu_type).in_(lowers)),
            Onu.olt_id, scope),
    ]


def _existence_union(checks, type_plan, scope):
    """UNION ALL cabang id + cabang tipe dalam satu statement,
    atau None bila tidak ada cabang sama sekali.

    Kolom kedua cabang id bertipe integer dan cabang tipe teks:
    UNION Postgres menolak campuran itu, jadi cabang id dibungkus
    cast ke String hanya bila cabang tipe ikut (bentuk tanpa
    tipe persis seperti sebelumnya)."""
    branches = [branch for _label, _ids, branch in checks]
    if type_plan is None:
        return union_all(*branches) if branches else None
    wrapped = []
    for branch in branches:
        sub = branch.subquery()
        wrapped.append(select(sub.c.label,
                              cast(sub.c.id, String).label("id")))
    wrapped.extend(_onu_type_branches(scope, type_plan[1]))
    return union_all(*wrapped)


async def _run_existence_union(db: AsyncSession, stmt):
    """Jalankan UNION keberadaan: (peta label->id, nama tipe)."""
    found: dict[str, set[int]] = {}
    found_names: list[str] = []
    for label, found_value in await db.execute(stmt):
        if str(label) == _ONU_TYPE_LABEL:
            found_names.append(str(found_value))
        else:
            found.setdefault(str(label), set()).add(int(found_value))
    return found, found_names


def _apply_onu_type_filter_result(filters: dict, wanted: list[str],
                                  found_names: list[str]) -> None:
    """Nilai hasil cabang tipe: nama hantu 404, ejaan tersimpan
    ditulis balik ke filters (kanonisasi putaran 160)."""
    found_lower = {name.lower() for name in found_names}
    missing = [name for name in wanted if name.lower() not in found_lower]
    if missing:
        raise NotFoundError(f"ONU type {missing[0]} not found")
    canon: list[str] = []
    for name in wanted:
        canon.extend(sorted({stored for stored in found_names
                             if stored.lower() == name.lower()}))
    if filters.get("onu_types") is not None:
        has_none = any(str(v).lower() == "none"
                       for v in filters["onu_types"])
        filters["onu_types"] = (["none"] if has_none else []) + canon
    if filters.get("onu_type"):
        # Bentuk tunggal warisan: semua ejaan tersimpan ikut
        # lewat daftar multi supaya tidak ada baris yang lolos
        # hanya karena hurufnya berbeda.
        filters["onu_types"] = canon
        filters["onu_type"] = None


async def _validate_onu_type_filter(db: AsyncSession, scope,
                                    filters: dict) -> None:
    """Filter tipe ONU wajib nyata (404) dan ejaannya dikanonisasi.

    Filter ini satu-satunya filter Configured yang belum dicek
    keberadaannya (sisa A/B putaran 157): nama hantu menjawab
    daftar kosong seolah tidak ada ONU bertipe itu, dan ejaan
    huruf berbeda ("f609" untuk "F609") tidak pernah cocok
    padahal katalog unik per lower(name). Keberadaan dinilai dari
    katalog global (dibaca semua peran, tanpa saringan is_active
    seperti filter master lain) ATAU string device ONU aktif
    dalam scope pemanggil (tipe device belum tentu masuk
    katalog). Filter kosong atau hanya "none" tidak menambah
    query.

    Nama tersimpan yang cocok ditulis balik ke filters supaya
    repository menyaring dengan ejaan persis (indeks string
    tetap terpakai) dan semua ejaan device yang berbeda
    huruf ikut cocok.

    Pembungkus mandiri ini dipertahankan untuk pemanggil yang
    hanya menilai tipe; jalur Configured/ekspor menggabungkan
    cabang yang sama ke UNION ALL keberadaan id-nya
    (_validate_filter_existence, putaran 219 E) supaya muat
    berfilter tipe tidak membayar statement kedua."""
    plan = _onu_type_filter_plan(filters)
    if plan is None:
        return
    wanted, lowers = plan
    found_names = [str(row[1]) for row in await db.execute(
        union_all(*_onu_type_branches(scope, lowers)))]
    _apply_onu_type_filter_result(filters, wanted, found_names)


def _master_filter_ids(values, single) -> list[int]:
    """Id numerik satu filter master dari bentuk multi + tunggal.

    Nilai "none" (kolom belum terisi) bukan id dan dilewati; bentuk
    digitnya sudah divalidasi _validate_search_filters, jadi int()
    di sini aman. Urut menaik supaya pesan 404 deterministik."""
    ids = {int(str(v)) for v in values or [] if str(v).lower() != "none"}
    if single is not None:
        ids.add(int(single))
    return sorted(ids)


def _master_filter_checks(user: User, filters: dict,
                          scope) -> list[tuple[str, list[int], object]]:
    """Cabang UNION ALL keberadaan filter master, urut penilaian galat.

    Visibilitas mengikuti daftar master masing-masing (sumber
    dropdown filter): VLAN/profil global-atau-scope tanpa baris
    zombie OLT terhapus (onu_repo._global_or_scoped, tanpa
    saringan is_active supaya profil/VLAN nonaktif yang masih
    dirujuk ONU tetap bisa difilter), zone owner-scoped, splitter
    lewat owned_splitter (pemilik zone atau tanpa zone ber-OLT
    dalam scope).
    Profil dinilai per arah filternya: id upload profile pada
    filter download bukan download profile yang ada. Urutan cabang
    adalah urutan penilaian galat (VLAN, Zone, Splitter, download,
    upload) dengan id hilang terkecil per label yang dilaporkan."""
    owner = owner_scope_id(user)
    checks: list[tuple[str, list[int], object]] = []
    vlan_ids = _master_filter_ids(filters.get("vlan_ids"),
                                  filters.get("vlan_id"))
    if vlan_ids:
        checks.append(("VLAN", vlan_ids, onu_repo._global_or_scoped(
            select(literal("VLAN").label("label"), Vlan.id.label("id")),
            Vlan.olt_id, None, scope
        ).where(Vlan.id.in_(vlan_ids))))
    zone_ids = _master_filter_ids(filters.get("zone_ids"),
                                  filters.get("zone_id"))
    if zone_ids:
        stmt = (select(literal("Zone").label("label"), Zone.id.label("id"))
                .where(Zone.id.in_(zone_ids)))
        if owner is not None:
            stmt = stmt.where(Zone.owner_id == owner)
        checks.append(("Zone", zone_ids, stmt))
    splitter_ids = _master_filter_ids(filters.get("splitter_ids"),
                                      filters.get("splitter_id"))
    if splitter_ids:
        # Visibilitas splitter satu definisi owned_splitter (putaran
        # 217, cermin daftar/detail/config-options putaran 214):
        # cabang lama hanya menilai pemilik zone, sehingga splitter
        # auto-provision tanpa zone yang terikat OLT dalam scope —
        # yang tampil di daftar splitter dan dropdown — dijawab
        # 404 "Splitter tidak ditemukan" saat dipakai sebagai
        # filter Configured/ekspor, padahal ONU-nya nyata dan
        # filter FK-nya sendiri akan cocok.
        stmt = master_data_repo.owned_splitter(
            select(literal("Splitter").label("label"),
                   Splitter.id.label("id"))
            .outerjoin(Zone, Splitter.zone_id == Zone.id)
            .where(Splitter.id.in_(splitter_ids)),
            owner, scope)
        checks.append(("Splitter", splitter_ids, stmt))
    for direction, label, values, single in (
            ("download", "Download speed profile",
             filters.get("download_speed_profile_ids"),
             filters.get("download_speed_profile_id")),
            ("upload", "Upload speed profile",
             filters.get("upload_speed_profile_ids"),
             filters.get("upload_speed_profile_id"))):
        profile_ids = _master_filter_ids(values, single)
        if profile_ids:
            checks.append((label, profile_ids, onu_repo._global_or_scoped(
                select(literal(label).label("label"),
                       SpeedProfile.id.label("id")),
                SpeedProfile.olt_id, None, scope
            ).where(SpeedProfile.id.in_(profile_ids),
                    SpeedProfile.direction == direction)))
    tr069_profile_ids = _master_filter_ids(
        filters.get("tr069_profile_ids"), None)
    if tr069_profile_ids:
        # Profil TR-069 daftarnya global (dibaca Detail ONU semua
        # peran), jadi keberadaannya dinilai global tanpa scope
        # OLT, sama seperti katalog tipe ONU.
        checks.append(("TR-069 Profile", tr069_profile_ids,
                       select(literal("TR-069 Profile").label("label"),
                              Tr069Profile.id.label("id"))
                       .where(Tr069Profile.id.in_(tr069_profile_ids))))
    return checks


async def _validate_master_filters(db: AsyncSession, user: User,
                                   filters: dict) -> None:
    """Filter master eksplisit wajib menunjuk baris yang terlihat pemanggil.

    Kelas A1 yang sama dengan filter OLT/PON di atas, untuk filter
    master Configured (VLAN, zone, splitter, speed profile):
    id hantu atau milik tenant lain sebelumnya menjawab daftar/
    ekspor kosong seolah tidak ada ONU yang cocok. Kini 404, sama
    seperti endpoint master satuannya. Semua jenis master yang
    terisi dinilai dalam SATU statement UNION ALL berlabel
    (putaran 84 E) dari cabang _master_filter_checks; jalur
    Configured/ekspor memakai _validate_filter_existence yang
    menggabungkan cabang ini dengan OLT/PON dalam statement yang
    sama. Filter kosong tidak menambah query."""
    scope = scope_olt_ids(user)
    checks = _master_filter_checks(user, filters, scope)
    # Cabang tipe ikut statement yang sama, dinilai terakhir
    # (putaran 219 E, pola _validate_filter_existence).
    type_plan = _onu_type_filter_plan(filters)
    stmt = _existence_union(checks, type_plan, scope)
    if stmt is not None:
        found, found_names = await _run_existence_union(db, stmt)
        for label, ids, _branch in checks:
            missing = [i for i in ids if i not in found.get(label, set())]
            if missing:
                raise NotFoundError(f"{label} {missing[0]} not found")
        if type_plan is not None:
            _apply_onu_type_filter_result(filters, type_plan[0],
                                          found_names)


async def _get_row(db: AsyncSession, serial: str, user: User):
    # Gerbang serial di sini (satu tempat) supaya semua pemanggil —
    # satuan, bulk, diagnostik, refresh — membandingkan bentuk
    # kanonis, bukan ejaan mentah, dan nilai bukan-teks/raksasa/
    # berkarakter kontrol dari pemanggil non-router dijawab 422,
    # bukan AttributeError 500 di normalize_serial (putaran 142).
    canonical = require_serial(serial)
    row = await onu_repo.get_row_by_serial(db, canonical,
                                           scope_olt_ids(user))
    if row is None:
        raise NotFoundError(f"ONU {serial} not found")
    return row


async def _resolve_enqueue_targets(db: AsyncSession, serials: list[str], user: User):
    """Resolusi serial -> target enqueue ramping dalam scope pemanggil.

    Satu query untuk semua serial (onu_repo.resolve_enqueue_targets);
    mengembalikan (targets, ambiguous) dengan kunci serial kanonis.
    Scope dihitung dari user di sini, sebelum loop enqueue mana pun
    commit/rollback: sesudah rollback objek User kedaluwarsa dan
    scope_olt_ids(user) meledak DetachedInstanceError, yang pada
    bentuk lama bulk meracuni semua item sesudah item konflik pertama
    (putaran 54).

    Gerbang serial sebelum query resolusi (putaran 193): jalur
    enqueue satuan dan massal tidak melewati _get_row, jadi
    require_serial di _enqueue_target_or_raise baru berjalan
    SESUDAH query resolusi. Serial bukan-teks meledak
    AttributeError di normalize_serial repository, serial
    berkarakter kontrol (NUL dari %00 pada path) mengalir ke
    query IN sebagai galat Postgres 22021, dan serial raksasa
    membebani query serta gema pesan — ketiganya 500, bukan 422
    seperti semua jalur serial lain (putaran 142). Kini tiap
    serial dikanonisasi gerbang yang sama di sini, satu definisi
    untuk enqueue satuan maupun massal."""
    canonicals = [require_serial(serial) for serial in serials]
    return await onu_repo.resolve_enqueue_targets(
        db, canonicals, scope_olt_ids(user))


def _enqueue_target_or_raise(targets, ambiguous, serial: str):
    """Target satu serial dari hasil resolusi massal, galat yang sama
    dengan _get_row lama: ambigu ditolak jujur (pesan memakai serial
    kanonis seperti yang diterima get_row_by_serial dari _get_row),
    tidak ditemukan 404 dengan ejaan pemanggil."""
    canonical = require_serial(serial)
    if canonical in ambiguous:
        raise ValidationAppError(
            f"Serial {canonical} is registered on more than one OLT; "
            "open the ONU from the Configured list (per-id link)")
    target = targets.get(canonical)
    if target is None:
        raise NotFoundError(f"ONU {serial} not found")
    return target


async def _olt_states(db: AsyncSession, olt_ids) -> dict[int, tuple]:
    """{olt_id: (is_active, deleted_at)} untuk gerbang OLT aktif enqueue.

    Satu query ramping untuk semua OLT tujuan: bentuk lama bulk
    menembak db.get entitas Olt penuh (JSONB cards/settings +
    kredensial terenkripsi) per item hanya untuk dua nilai ini.
    Gerbang otoritatif tetap kunci+cek di job_service.enqueue;
    potret ini hanya penolakan cepat per item dengan pesan yang sama
    seperti _require_olt_active."""
    ids = sorted({int(i) for i in olt_ids})
    if not ids:
        return {}
    rows = await db.execute(
        select(Olt.id, Olt.is_active, Olt.deleted_at).where(Olt.id.in_(ids)))
    return {int(olt_id): (is_active, deleted_at)
            for olt_id, is_active, deleted_at in rows}


def _require_olt_state(states: dict[int, tuple], olt_id: int) -> None:
    """Gerbang is_active dari potret _olt_states; pesan persis
    _require_olt_active (404 untuk OLT hilang/terhapus, 409 untuk
    nonaktif)."""
    state = states.get(olt_id)
    if state is None or state[1] is not None:
        raise NotFoundError(f"OLT {olt_id} not found")
    if state[0] is not True:
        raise ConflictError(f"OLT {olt_id} is inactive; enable it before queueing a job")


async def _require_olt_active(db: AsyncSession, olt_id: int) -> Olt:
    """Gate is_active OLT untuk enqueue job (409 di enqueue, bukan job cancelled
    + baris configuring yang buntu di worker).

    Catatan nama yang menyesatkan: `olt_repo.get_active` hanya memfilter
    `deleted_at` (OLT "aktif" = belum soft-delete), BUKAN `is_active`. Karena
    olt_repo di luar kepemilikan putaran ini, gate `is_active` dicek eksplisit
    di sini, bukan dengan mengubah semantik get_active diam-diam di semua
    pemanggilnya (detail/list OLT nonaktif memang harus tetap bisa dibaca).
    """
    olt = await db.get(Olt, olt_id)
    if olt is None or olt.deleted_at is not None:
        raise NotFoundError(f"OLT {olt_id} not found")
    if olt.is_active is not True:
        raise ConflictError(f"OLT {olt_id} is inactive; enable it before queueing a job")
    return olt


def _check_onu_job_gate_values(*, config_state: str, onu_index: int | None,
                               authorize_active: bool, job_type: str) -> None:
    """Aturan gerbang config_state per job dari nilai polos (satu definisi).

    Dipisah dari query-nya supaya jalur bulk menilai gerbang dari
    potret resolusi massal (satu query job aktif untuk semua kandidat
    configuring) tanpa menembak exists_active_for_onu per baris, dan
    supaya nilai yang dinilai tidak ikut kedaluwarsa rollback item
    sebelumnya."""
    if job_type == "refresh_onu_detail":
        # Diagnostik baca-saja (DECISIONS): cukup posisi terbukti
        # (onu_index). Handler-nya sendiri hanya menuntut posisi;
        # gerbang umum success membuat ONU failed yang online di
        # perangkat tidak bisa didiagnostik (putaran 110).
        if onu_index is None:
            raise ConflictError("ONU is not provisioned yet")
    elif job_type == "resync_onu":
        if config_state not in ("success", "failed"):
            raise ConflictError("ONU is not provisioned yet")
    elif job_type == "delete_onu":
        if config_state == "initial":
            raise ConflictError("ONU is not provisioned yet")
        if config_state == "configuring" and authorize_active:
            raise ConflictError("Authorize for this ONU is still running")
    elif job_type in ("replace_onu", "move_onu"):
        # Cabang sendiri: replace ulang setelah gagal harus boleh jalan dari
        # `failed` (baris kembali ke serial lama + failed setelah replace gagal),
        # persis seperti resync. Sebelumnya replace jatuh ke cabang umum yang
        # menuntut success + onu_index, sehingga replace ulang setelah gagal
        # buntu tanpa jalan keluar selain hapus baris.
        if config_state not in ("success", "failed"):
            raise ConflictError("ONU is not provisioned yet")
    elif onu_index is None or config_state != "success":
        raise ConflictError("ONU is not provisioned yet")


async def _check_onu_job_gate(db: AsyncSession, onu, job_type: str) -> None:
    """Gate enqueue bersama untuk enqueue satuan + bulk (DRY, R5): satu tempat
    untuk aturan config_state per job, supaya satuan dan bulk tidak menyimpang
    lagi saat aturan berubah. Dipakai enqueue_onu_job dan enqueue_bulk; replace
    punya cabang sendiri (lihat di bawah) karena boleh dari `failed`.

    `onu` cukup membawa config_state/onu_index/id (entitas Onu maupun
    EnqueueTarget resolusi ramping); query job authorize aktif hanya
    ditembak untuk cabang delete+configuring yang membutuhkannya.
    """
    authorize_active = False
    if job_type == "delete_onu" and onu.config_state == "configuring":
        authorize_active = await job_repo.exists_active_for_onu(
            db, onu.id, "authorize_onu")
    _check_onu_job_gate_values(
        config_state=onu.config_state, onu_index=onu.onu_index,
        authorize_active=authorize_active, job_type=job_type)

async def _service_vlans(db: AsyncSession, onu: Onu) -> list[OnuServiceVlan] | None:
    """`onus.service_vlan_ids` (nomor VLAN device) + nama/tipe dari master VLAN.

    `None` diteruskan apa adanya: "belum pernah disinkron" bukan "tidak punya VLAN".
    Pencocokan master dibatasi OLT ONU ini plus VLAN global (`olt_id IS NULL`) —
    nomor VLAN sama di OLT berbeda adalah VLAN berbeda.
    """
    numbers = onu.service_vlan_ids
    if numbers is None:
        return None
    # Hanya nomor yang benar-benar terpasang di ONU ini, dan baris master
    # milik OLT ini menang atas baris global bernomor sama: urutan
    # nulls_first membuat dict di bawah ditimpa baris OLT (pola yang sama
    # dengan management_vlans di sync_service). Tanpa urutan ini pemenang
    # dict bergantung urutan DB dan label management bisa salah.
    # Anggota daftar JSONB yang bukan nomor VLAN sah (data korup dari
    # jalur tulis lama) disaring, bukan meledakkan Detail ONU menjadi
    # 500 lewat int() pada string/None (pola saringan yang sama dengan
    # jalur attached-vlans di onu_action_service).
    clean = clean_vlan_numbers(numbers)
    if not clean:
        # Daftar kosong (atau seluruhnya anggota korup): tidak ada
        # nomor yang bisa dicocokkan ke master, jadi query IN kosong
        # hanya membayar satu statement per muat Detail ONU.
        return []
    # Hanya tiga kolom yang dibaca classify_service_vlans: entitas
    # Vlan penuh ikut menarik kolom lain per muat Detail ONU.
    rows = await db.execute(select(Vlan.vlan_id, Vlan.name, Vlan.type).where(
        or_(Vlan.olt_id == onu.olt_id, Vlan.olt_id.is_(None)),
        Vlan.vlan_id.in_(clean),
    ).order_by(Vlan.olt_id.nulls_first()))
    master = {vlan_id: (name, type_) for vlan_id, name, type_ in rows}
    return [
        OnuServiceVlan(vlan_id=v.vlan_id, name=v.name, is_management=v.is_management,
                       in_master=v.in_master)
        for v in classify_service_vlans(clean, master)
    ]

def _apply_mode_defaults(detail: OnuDetail) -> None:
    """Isi mode efektif + penanda sumber. Kolom DB kosong = tidak terbaca di CLI, maka
    pakai default pemilik (Routing / Setup via ONU webpage) HANYA di respons; DB tetap
    kosong supaya default tidak pernah tersamar sebagai hasil baca device.
    """
    if detail.onu_mode in (None, ""):
        detail.onu_mode, detail.onu_mode_source = DEFAULT_ONU_MODE, "default"
    if detail.wan_mode in (None, ""):
        detail.wan_mode, detail.wan_mode_source = DEFAULT_WAN_MODE, "default"


async def _persist_derived_wan(db: AsyncSession, onu, derived: dict) -> str | None:
    """Simpan hasil derive WAN TR-069 dari jalur baca Detail ONU.

    Penyimpanan ini cache best-effort: nilai tampil respons sudah
    dibangun dari `derived`, jadi konflik kunci sesaat dengan
    penulis lain baris yang sama (sinkron inventaris, penyelesaian
    derive latar belakang) tidak boleh menggagalkan GET menjadi
    409 — terbukti produksi 2026-12-09 04:44 WIB: satu 409 sesaat
    di antara 27 jawaban 200 pada GET by-id yang sama, dari commit
    derive yang menjadi korban deadlock/serialisasi. Percobaan
    pertama seperti sebelumnya; korban konflik kunci diulang
    sekali di bawah kunci baris dengan cek identitas ulang (pola
    _derive_finish_background), dan kegagalan kedua menyerah
    diam-diam: baris di-refresh, respons tetap nilai device,
    derive/sinkron berikutnya yang menyimpan.

    Mengembalikan pppoe_password_enc sesudah apply (sebelum
    commit) untuk tampilan: rollback sesudah commit gagal
    mengembalikan kolom DB ke nilai lama, sedangkan pasangan
    username/password tampil wajib tetap pasangan device
    yang sama. Galat DB selain konflik kunci diteruskan apa
    adanya — itu bukan balapan sesaat.
    """
    from app.services import tr069_service

    serial = getattr(onu, "serial_number", None)
    device_id = getattr(onu, "genieacs_device_id", None)
    enc_after_apply = getattr(onu, "pppoe_password_enc", None)

    async def _refresh_onu() -> None:
        refresh = getattr(db, "refresh", None)
        if refresh is not None:
            try:
                await refresh(onu)
            except Exception:
                pass

    async def _write_hit(fetched_at) -> bool:
        hit = await db.scalar(
            select(Job.id).where(
                Job.onu_id == onu.id,
                Job.job_type.in_(job_repo.DEVICE_WRITE_JOB_TYPES),
                Job.finished_at.is_not(None),
                Job.finished_at > fetched_at).limit(1))
        if hit is None:
            hit = await db.scalar(
                select(ActivityLog.id).where(
                    ActivityLog.onu_id == onu.id,
                    ActivityLog.action.like("onu.action.%"),
                    ActivityLog.created_at > fetched_at).limit(1))
        return hit is not None

    def _identity_ok(locked) -> bool:
        return locked is not None and locked.deleted_at is None\
            and locked.config_method == "tr069"\
            and locked.serial_number == serial\
            and (device_id is None
                 or locked.genieacs_device_id == device_id)

    # Kesegaran fetch (putaran 214): job tulis perangkat yang
    # selesai sesudah pohon ACS dibaca sudah menulis write-back
    # keadaan baru ke baris ini; menyimpan hasil derive lama di
    # atasnya memundurkan DB ke mode/kredensial pra-ubah sampai
    # derive berikutnya. Cek kesegaran wajib di bawah kunci baris
    # (putaran 265): bentuk lama menilai write-hit lalu commit
    # tanpa kunci, sehingga job tulis yang selesai di antara cek
    # dan commit tetap tertimpa hasil derive basi, dan jalur
    # ulang deadlock tidak menilai kesegaran sama sekali. Di
    # bawah kunci, penulis write-back menunggu persist ini
    # selesai lalu menulis keadaan barunya sesudahnya, atau
    # sudah commit lebih dulu dan terlihat cek kesegaran.
    # Persist yang dilewati tetap menangkap pasangan kredensial
    # tampil dari apply di memori, lalu rollback membuangnya.
    fetched_at = derived.get("_fetched_at") if isinstance(derived, dict) else None
    if fetched_at is not None and getattr(db, "scalar", None) is not None\
            and getattr(onu, "id", None) is not None:
        for _attempt in (1, 2):
            try:
                locked = await db.scalar(
                    select(Onu).where(Onu.id == onu.id)
                    .with_for_update()
                    .execution_options(populate_existing=True))
                if not _identity_ok(locked) or await _write_hit(fetched_at):
                    if locked is not None and tr069_service.apply_derived_wan(
                            locked, derived):
                        enc_after_apply = getattr(
                            locked, "pppoe_password_enc", None)
                    await db.rollback()
                    await _refresh_onu()
                    return enc_after_apply
                if not tr069_service.apply_derived_wan(locked, derived):
                    await db.rollback()
                    return enc_after_apply
                enc_after_apply = getattr(locked, "pppoe_password_enc", None)
                await db.commit()
                return enc_after_apply
            except DBAPIError as exc:
                if not is_deadlock_or_serialization(exc):
                    raise
                await db.rollback()
        await _refresh_onu()
        return enc_after_apply
    if not tr069_service.apply_derived_wan(onu, derived):
        return enc_after_apply
    enc_after_apply = getattr(onu, "pppoe_password_enc", None)
    try:
        await db.commit()
        return enc_after_apply
    except DBAPIError as exc:
        if not is_deadlock_or_serialization(exc):
            raise
    await db.rollback()
    try:
        locked = await db.scalar(
            select(Onu).where(Onu.id == onu.id).with_for_update())
        if locked is not None:
            # Rollback mengedaluarsakan atribut: muat ulang
            # eksplisit supaya cek identitas dan apply membaca
            # nilai DB, bukan sisa apply percobaan pertama.
            refresh_locked = getattr(db, "refresh", None)
            if refresh_locked is not None:
                await refresh_locked(locked)
        if locked is not None and locked.deleted_at is None\
                and locked.config_method == "tr069"\
                and locked.serial_number == serial\
                and (device_id is None
                     or locked.genieacs_device_id == device_id)\
                and tr069_service.apply_derived_wan(locked, derived):
            enc_after_apply = getattr(locked, "pppoe_password_enc", None)
            await db.commit()
            return enc_after_apply
        # Identitas berubah atau tidak ada lagi yang berubah:
        # tidak ada yang perlu disimpan; lepas kunci baris.
        await db.rollback()
    except DBAPIError as exc:
        if not is_deadlock_or_serialization(exc):
            raise
        await db.rollback()
    # Rollback mengedaluarsakan atribut baris request: muat ulang
    # supaya pembacaan sesudah ini tidak meledak lazy-load.
    refresh = getattr(db, "refresh", None)
    if refresh is not None:
        try:
            await refresh(onu)
        except Exception:
            pass
    return enc_after_apply


async def get_onu_by_id(db: AsyncSession, onu_id: int, user: User) -> OnuDetail:
    """Detail berkunci id DB (pintu masuk halaman Detail ONU).

    Id menentukan baris secara pasti, jadi jalur ini tidak ikut ditolak
    ambiguitas serial kembar antar-OLT seperti jalur berkunci serial."""
    # Id ketat seperti gerbang service lain (putaran 121).
    onu_id = payload_id(onu_id, "onu_id")
    row = await onu_repo.get_row_by_id(db, onu_id, scope_olt_ids(user))
    if row is None:
        raise NotFoundError(f"ONU {onu_id} not found")
    return await _detail_from_row(db, row, user)


async def get_onu(db: AsyncSession, serial: str, user: User) -> OnuDetail:
    row = await _get_row(db, serial, user)
    return await _detail_from_row(db, row, user)


async def _detail_from_row(db: AsyncSession, row, user: User) -> OnuDetail:
    detail = OnuDetail(**_row(*row))
    meta = parse_device_description(row[0].description)
    detail.device_metadata = DeviceMetadataOut(
        zone=meta.zone, address=meta.address, splitter=meta.splitter,
        contact=meta.contact, external_id=meta.external_id,
        authorized_on=meta.authorized_on.isoformat() if meta.authorized_on else None,
        structured=meta.structured)
    detail.service_vlans = await _service_vlans(db, row[0])
    # olt_status/olt_last_sync_at datang dari join _onu_rows lewat
    # _row; tidak ada lagi db.get(Olt) entitas penuh di jalur ini.
    detail.mgmt_vlan = next((v.vlan_id for v in detail.service_vlans or [] if v.is_management), None)
    # Nama profil TR-069 terpasang datang dari join _onu_rows lewat
    # _row (putaran 57): tidak ada lagi scalar terpisah per muat
    # Detail ONU TR-069.
    pppoe_enc_display = row[0].pppoe_password_enc
    # ONU TR-069 aplikasi: Mode ONU dan Setup WAN sinkron dari pohon
    # ACS perangkat (keputusan pemilik 2026-12-04), bukan default.
    # Nilai terbaca disimpan ke DB supaya daftar dan pencarian ikut
    # sinkron; ACS tidak terbaca berarti jatuh ke default jujur.
    if row[0].config_method == "tr069":
        from app.services import tr069_service
        # Transaksi baca sesi request diakhiri sebelum menunggu
        # derive (putaran 262): detail dan service_vlans sudah
        # termaterialisasi, sedangkan derive berjalan di sesi
        # sendiri dan menunggu sampai _DERIVE_WAIT_S. Tanpa
        # commit ini sesi request menahan satu koneksi pool
        # idle-in-transaction selama tunggu itu pada tiap buka
        # Detail ONU TR-069. Commit, bukan rollback, supaya
        # atribut row[0] tidak kedaluarsa (expire_on_commit=False);
        # _persist_derived_wan sesudahnya bekerja di transaksi
        # baru dengan penjaga kesegaran dan kunci barisnya sendiri.
        await db.commit()
        # Berbatas tunggu: fetch ACS lambat tidak menahan respons
        # (pernah 21,9 detik); sisanya selesai di latar belakang dan
        # frontend mengambil ulang saat wan_derive_pending.
        derived, derive_pending = await tr069_service.derive_wan_modes_bounded(
            db, row[0])
        detail.wan_derive_pending = derive_pending
        if derived:
            if derived.get("onu_mode"):
                detail.onu_mode = derived["onu_mode"]
                detail.onu_mode_source = "tr069"
            if derived.get("wan_mode"):
                detail.wan_mode = derived["wan_mode"]
                detail.wan_mode_source = "tr069"
            if derived.get("pppoe_username"):
                detail.pppoe_username = derived["pppoe_username"]
            if derived.get("wan_ip_address"):
                detail.wan_ip_address = derived["wan_ip_address"]
            if derived.get("wan_vlan"):
                detail.wan_vlan = derived["wan_vlan"]
            if derived.get("ip_address"):
                detail.ip_address = derived["ip_address"]
            if derived.get("mgmt_ip_mode"):
                detail.mgmt_ip_mode = derived["mgmt_ip_mode"]
            if derived.get("wan_mode") and derived["wan_mode"] != "pppoe":
                # Respons pertama pun harus bersih: detail dibangun
                # dari baris sebelum derive, jadi username basi di
                # detail ikut dibersihkan, bukan hanya kolom DB.
                detail.pppoe_username = None
            # IP terbukti absen (putaran 215 D2): detail dibangun
            # dari baris sebelum derive, jadi IP basi di detail
            # ikut dikosongkan pada respons ini juga, bukan hanya
            # kolom DB sesudah persist.
            if derived.get("_wan_ip_proven_absent")\
                    and not derived.get("wan_ip_address"):
                detail.wan_ip_address = None
            if derived.get("_mgmt_ip_proven_absent")\
                    and not derived.get("ip_address"):
                detail.ip_address = None
            # Simpan best-effort berpenjaga konflik kunci
            # (putaran 212 C1): commit derive yang menjadi
            # korban deadlock/serialisasi penulis lain tidak
            # boleh mengubah GET ini menjadi 409 sesaat.
            pppoe_enc_display = await _persist_derived_wan(
                db, row[0], derived)
    _apply_mode_defaults(detail)
    # Password PPPoE = kredensial pelanggan: sama seperti running-config, manager saja.
    # Enkripsi tampil ditangkap sesudah apply derive: bila commit
    # derive gagal konflik kunci dan di-rollback, kolom DB kembali
    # lama tetapi pasangan kredensial tampil tetap pasangan
    # perangkat dari derive ini.
    if pppoe_enc_display and user.role in MANAGERS:
        try:
            detail.pppoe_password = decrypt_secret(pppoe_enc_display)
        except Exception:
            detail.pppoe_password = None
    return detail

def _signal_bucket_start(sampled_at: datetime, bucket: timedelta) -> datetime:
    """Awal bucket selaras epoch (sama seperti date_bin(origin=epoch)
    pada histori traffic): batas bucket stabil antar-refresh."""
    ts = sampled_at if sampled_at.tzinfo is not None\
        else sampled_at.replace(tzinfo=UTC)
    return _SIGNAL_EPOCH + ((ts - _SIGNAL_EPOCH) // bucket) * bucket


def _worst_signal_status(statuses) -> str:
    # Kanonisasi lewat peta balik peringkat yang sama dengan jalur
    # SQL (SIGNAL_RANK_STATUS): status tak terpetakan berperingkat
    # "unknown" dan wajib tampil sebagai "unknown", bukan teks
    # mentahnya, supaya titik Python dan titik SQL identik
    # (putaran 175).
    rank = max(_SIGNAL_STATUS_RANK.get(s, 2) for s in statuses)
    return SIGNAL_RANK_STATUS.get(rank, "unknown")


def aggregate_signal_points(rows: list, bucket: timedelta) -> list[SignalPoint]:
    """Gabung baris histori signal mentah menjadi satu titik per bucket.

    Rata-rata rx/olt_rx hanya dari nilai sah (`valid_rx_dbm`) pada baris
    pengukuran: artefak Rx >= 0 pada baris lama tidak menarik rata-rata
    ke atas, dan baris source='status_change' tidak ikut dirata-rata
    karena Rx-nya salinan bacaan terakhir sebelum status berubah,
    bukan pengukuran baru. Tx dirata-rata dari nilai tak-kosong apa
    adanya (Tx memang positif, sama seperti perlakuan SignalPoint).
    Status titik adalah status terburuk bucket dari semua baris
    (termasuk status_change, yang memang mencatat perubahan statusnya)
    dan sample_count menghitung semua baris mentah bucket; bucket yang
    semua sampelnya LOS menghasilkan rx null + status los. Bucket
    tanpa sampel tidak dibuat.
    """
    groups: dict[datetime, list] = {}
    for row in rows:
        groups.setdefault(_signal_bucket_start(row.sampled_at, bucket),
                          []).append(row)
    points: list[SignalPoint] = []
    for start in sorted(groups):
        group = groups[start]
        measured = [r for r in group
                    if getattr(r, "source", None) != "status_change"]
        rx = [v for v in (valid_rx_dbm(float(r.rx_power_dbm))
                          if r.rx_power_dbm is not None else None
                          for r in measured) if v is not None]
        olt_rx = [v for v in (valid_rx_dbm(float(r.olt_rx_power_dbm))
                              if r.olt_rx_power_dbm is not None else None
                              for r in measured) if v is not None]
        # Tx NaN warisan tidak ikut rata-rata: satu NaN membuat
        # rata-rata bucket NaN dan JSON respons tidak sah, sama
        # seperti penjaga finite_case pada jalur bucket SQL.
        tx = [value for r in group if r.tx_power_dbm is not None
              for value in (float(r.tx_power_dbm),)
              if math.isfinite(value)]
        points.append(SignalPoint(
            sampled_at=start,
            rx_power_dbm=round(sum(rx) / len(rx), 2) if rx else None,
            tx_power_dbm=round(sum(tx) / len(tx), 2) if tx else None,
            olt_rx_power_dbm=round(sum(olt_rx) / len(olt_rx), 2)
            if olt_rx else None,
            status=_worst_signal_status([r.status for r in group]),
            source=None,
            sample_count=len(group),
        ))
    return points


async def signal_history(db: AsyncSession, serial: str, range_: str, user: User) -> list:
    # Rentang di luar Literal router (pemanggil non-router) dijawab
    # 422, bukan KeyError 500 dari SIGNAL_RANGES[range_]. Nilai
    # tak-terhash diperiksa tipenya dulu: `in` pada dict melempar
    # TypeError sebelum pesan short_repr tercapai (putaran 142).
    if not isinstance(range_, str) or range_ not in SIGNAL_RANGES:
        raise ValidationAppError(f"Unknown signal history range: {short_repr(range_)}")
    canonical = require_serial(serial)
    # Hanya id yang dibutuhkan: resolusi ramping satu kolom, bukan
    # baris detail sembilan join (semantik serial sama).
    onu_id = await onu_repo.get_onu_id_by_serial(db, canonical, scope_olt_ids(user))
    if onu_id is None:
        raise NotFoundError(f"ONU {serial} not found")
    # Satu cap "sekarang" untuk kedua tepi rentang (putaran 204 E):
    # batas atas until membuang sampel ber-cap masa depan dari
    # titik histori, sama seperti seri Graph Data dan histori
    # trafik per ONU.
    end = datetime.now(UTC)
    since = end - SIGNAL_RANGES[range_]
    bucket = SIGNAL_BUCKETS[range_]
    if bucket is None:
        rows = await onu_repo.signal_history(db, onu_id, since, until=end)
        # Status dikanonisasi peta peringkat yang sama dengan
        # jalur bucket (putaran 265): nilai enum yang belum
        # terpetakan tampil "unknown" di kedua jalur, bukan teks
        # mentahnya di rentang 24h dan "unknown" di rentang
        # berbucket untuk titik yang sama.
        return [SignalPoint(sampled_at=r.sampled_at,
                            rx_power_dbm=r.rx_power_dbm,
                            tx_power_dbm=r.tx_power_dbm,
                            olt_rx_power_dbm=r.olt_rx_power_dbm,
                            status=_worst_signal_status([r.status]),
                            source=r.source)
                for r in rows]
    # Rentang berbucket (48h/7d/30d) diagregasi date_bin di SQL dengan
    # semantik yang sama seperti aggregate_signal_points; fungsi Python
    # itu tetap ada sebagai rujukan semantik dan dipakai tes kesetaraan.
    rows = await onu_repo.signal_history_bucketed(db, onu_id, since, bucket,
                                                  until=end)
    points = [SignalPoint(sampled_at=start, rx_power_dbm=rx, tx_power_dbm=tx,
                          olt_rx_power_dbm=olt_rx, status=status, source=None,
                          sample_count=count)
              for start, rx, tx, olt_rx, status, count in rows]
    # Label bucket pertama dijepit ke awal rentang (sama seperti
    # seri agregat Graph Data): bucket date_bin pertama bisa
    # berlabel sebelum `since` walau hanya berisi sampel sejak
    # `since`. Nilai bucket tidak berubah. aggregate_signal_points
    # tetap rujukan semantik mentah untuk tes kesetaraan repo;
    # jepitan label adalah urusan penyajian rentang di sini
    # (putaran 97).
    if points and points[0].sampled_at < since:
        points[0] = points[0].model_copy(update={"sampled_at": since})
    return points

async def update_info(db: AsyncSession, serial: str, body: OnuInfoBody, user: User) -> OnuDetail:
    """Simpan data pelanggan/lokasi ONU. Tidak menyentuh OLT (kolom DB saja), jadi tidak
    lewat job dan tidak terpengaruh ALLOW_WRITE_COMMANDS. Tetap dicatat ke activity_logs.
    """
    onu = (await _get_row(db, serial, user))[0]
    return await _update_info_onu(db, onu, body, user)


async def update_info_by_id(db: AsyncSession, onu_id: int, body: OnuInfoBody,
                            user: User) -> OnuDetail:
    """Varian berkunci id DB untuk endpoint /{onu_id}/location dan aksi
    external-id: id menentukan baris secara pasti, jadi edit tidak ikut
    ditolak (atau salah sasaran) saat serial yang sama terdaftar di OLT
    lain dalam scope."""
    onu_id = payload_id(onu_id, "onu_id")
    row = await onu_repo.get_row_by_id(db, onu_id, scope_olt_ids(user))
    if row is None:
        raise NotFoundError(f"ONU {onu_id} not found")
    return await _update_info_onu(db, row[0], body, user)


async def _update_info_onu(db: AsyncSession, onu: Onu, body: OnuInfoBody,
                           user: User) -> OnuDetail:
    values = body.model_dump(exclude_unset=True)
    # Kanonisasi gerbang service (putaran 139): teks pelanggan,
    # customer_id, id master, dan splitter_port sebelumnya
    # diteruskan mentah ke setattr/perbandingan kapasitas, jadi
    # int/melebihi kolom menjadi 500 mentah, True menjadi port 1,
    # dan customer_id null eksplisit menghapus identitas diam-diam.
    # Batas sama dengan skema OnuInfoBody dan kolom model.
    for _key, _max in (("customer_name", 255), ("name", 100),
                       ("description", 128), ("address", 500),
                       ("phone", 30), ("contact", 100),
                       ("external_id", 50)):
        if _key in values and values[_key] is not None:
            _raw = values[_key]
            if not isinstance(_raw, str):
                raise ValidationAppError(f"{_key} must be text")
            _cleaned = _raw.strip()
            if any(ord(c) < 32 or ord(c) == 127 for c in _cleaned):
                raise ValidationAppError(
                    f"{_key} contains control characters")
            if len(_cleaned) > _max:
                raise ValidationAppError(
                    f"{_key} maximum {_max} characters")
            values[_key] = _cleaned or None
    if "customer_id" in values and values["customer_id"] is None:
        raise ValidationAppError("Customer ID must not be null")
    if "customer_id" in values:
        if not isinstance(values["customer_id"], str):
            raise ValidationAppError("Customer ID must be text")
        _cid = values["customer_id"].strip()
        if any(ord(c) < 32 or ord(c) == 127 for c in _cid)\
                or len(_cid) > 50:
            raise ValidationAppError(
                "Customer ID must be at most 50 characters without control characters")
    for _key in ("zone_id", "splitter_id"):
        if values.get(_key) is not None:
            values[_key] = payload_id(values[_key], _key)
    if values.get("splitter_port") is not None:
        values["splitter_port"] = payload_int(
            values["splitter_port"], "splitter_port", 1, 2147483647)
    # Nama dan deskripsi hasil edit dikirim ke perangkat oleh resync:
    # validator CLI yang sama menolak tanda tanya dan karakter kontrol di
    # sini, bukan sesudah job resync dibuat.
    for key, label in (("name", "Name"), ("description", "Description")):
        if values.get(key):
            try:
                validate_cli_text(values[key], label)
            except ValueError as exc:
                raise ValidationAppError(str(exc)) from exc
    if "customer_id" in values and values["customer_id"] is not None:
        values["customer_id"] = normalize_customer_id(values["customer_id"])
        if not values["customer_id"]:
            raise ValidationAppError("Customer ID must not be empty")
    # Kunci OLT lalu baris ONU dan nilai ulang keadaan segar
    # (putaran 238), sesudah validasi murni di atas supaya isian
    # rusak tetap 422 sebelum DB disentuh: tanpa kunci, UPDATE
    # edit yang menunggu kunci baris dari soft-delete/transfer
    # bersamaan mendarat sesudah commit hapus/transfer — tulis
    # + log onu.update_info persisten ke baris terhapus (atau
    # zona/splitter pemilik lama sesudah remap transfer), lalu
    # baca-balik menjawab 404 seolah edit gagal. Urutan kunci
    # OLT->ONU->splitter sama dengan hapus/transfer OLT yang
    # memegang kunci baris OLT lebih dulu, jadi tepat satu
    # urutan yang menang: edit commit sebelum hapus (sah), atau
    # hapus commit lebih dulu dan edit menjawab 404 di sini
    # tanpa menulis apa pun. Sesi palsu unit (bukan AsyncSession)
    # tidak punya transaksi bersamaan, jadi kunci dilewati
    # seperti cek pasangan enqueue().
    if isinstance(db, AsyncSession):
        olt_row = await olt_repo.lock_olt(db, onu.olt_id,
                                          state_only=True)
        if olt_row is None or olt_row.deleted_at is not None:
            raise NotFoundError(f"ONU {onu.id} not found")
        locked_onu = await db.scalar(
            select(Onu).where(Onu.id == onu.id).with_for_update()
            .execution_options(populate_existing=True))
        if locked_onu is None or locked_onu.deleted_at is not None:
            raise NotFoundError(f"ONU {onu.id} not found")
        # Scope berbentuk subquery (rbac.scope_olt_ids), bukan
        # daftar: nilai ulang lewat EXISTS ter-scope, bukan `in`.
        in_scope = await db.scalar(scoped(
            select(Olt.id).where(Olt.id == locked_onu.olt_id),
            Olt.id, scope_olt_ids(user)))
        if in_scope is None:
            raise NotFoundError(f"ONU {onu.id} not found")
        onu = locked_onu
    if "customer_id" in values and values["customer_id"] and\
            values["customer_id"] != onu.customer_id and\
            await onu_repo.exists_customer_id(db, values["customer_id"]):
        raise ConflictError(f"Customer ID {values['customer_id']} is already used by another ONU")
    # Zone/splitter dicek lewat master_data_service: aturan scope pemilik hanya ditulis di sana.
    # Bentuk require_* (putaran 99 E): validasi ini hanya butuh
    # keberadaan + scope, sedangkan get_zone membayar agregasi
    # hitungan dan get_splitter memuat seluruh ONU terpasang
    # splitter yang tidak pernah dibaca di sini.
    if values.get("zone_id") is not None:
        await master_data_service.require_zone(db, values["zone_id"], user)
    if values.get("splitter_id") is not None:
        await master_data_service.require_splitter(db, values["splitter_id"], user)
    # Kecocokan zone-splitter / kapasitas / OLT-PON, disalin dari _check_authorize
    # (aturan yang sama harus berlaku saat edit data ONU, bukan hanya saat
    # authorize — sebelumnya update_info hanya cek duplikat port).
    eff_splitter = values.get("splitter_id", onu.splitter_id)
    eff_port = values.get("splitter_port", onu.splitter_port)
    eff_zone = values.get("zone_id", onu.zone_id)
    # zone_id null eksplisit saat splitter terpasang (atau ikut dipasang
    # pada permintaan yang sama) membuat zona ONU kosong tak konsisten
    # dengan zona splitter-nya. Dulu cek zona di bawah dilewati diam-diam
    # karena eff_zone None; sekarang ditolak eksplisit.
    if "zone_id" in values and values["zone_id"] is None and eff_splitter is not None:
        raise ValidationAppError(
            "Zone cannot be cleared while a splitter is attached; "
            "detach the splitter first or select that splitter zone")
    if eff_port is not None and eff_splitter is None:
        raise ValidationAppError("Splitter port is filled in without a splitter")
    if eff_splitter is not None:
        # Kunci baris splitter sebelum membaca kapasitas: penurunan
        # ratio bersamaan mengambil kunci yang sama, jadi cek
        # kapasitas di bawah tidak membaca nilai yang sedang diganti.
        splitter_row = await db.scalar(select(Splitter).where(
            Splitter.id == eff_splitter).with_for_update())
        if splitter_row is not None:
            if splitter_row.olt_id is not None and splitter_row.olt_id != onu.olt_id:
                raise ValidationAppError("The splitter does not belong to this ONU OLT")
            if splitter_row.pon_port_id is not None\
                    and splitter_row.pon_port_id != onu.pon_port_id:
                raise ValidationAppError("The splitter is bound to another PON, not this ONU PON")
            if eff_zone is not None and splitter_row.zone_id is not None\
                    and splitter_row.zone_id != eff_zone:
                raise ValidationAppError("The splitter does not belong to the selected zone")
            # Invariant zone mengikuti splitter: PATCH yang memasang
            # splitter pada ONU tanpa zona mengisi zona splitter itu,
            # supaya baris tidak lahir melanggar dan terlewat filter
            # zone. Hanya bila splitter ikut diubah pada permintaan
            # ini: baris lama yang sudah melanggar tidak berubah
            # diam-diam pada PATCH tak terkait.
            if "splitter_id" in values and eff_zone is None\
                    and splitter_row.zone_id is not None:
                values["zone_id"] = splitter_row.zone_id
                eff_zone = splitter_row.zone_id
            # Tempelan baru ke splitter berkapasitas NULL ditolak
            # seperti authorize (putaran 268), termasuk tanpa port:
            # bentuk lama hanya menolak bila port ikut diisi,
            # sehingga memindah ONU ke splitter auto-provision
            # tanpa port lolos tanpa batas jumlah. ONU yang sudah
            # menempel dari sinkron perangkat tidak ikut ditolak
            # pada PATCH tak terkait (eff_splitter sama dengan
            # splitter ONU saat ini dan port tidak berubah).
            if splitter_row.capacity is None and (
                    eff_port is not None
                    or eff_splitter != onu.splitter_id):
                raise ValidationAppError(
                    "Splitter capacity is not filled in yet; fill in the splitter ratio first")
            if eff_port is not None and splitter_row.capacity is not None\
                    and eff_port > splitter_row.capacity:
                raise ValidationAppError(
                    f"Splitter port exceeds capacity {splitter_row.capacity}")
            # Kapasitas = batas keras jumlah ONU menempel
            # (putaran 178). Hanya dinilai saat splitter ONU ini
            # berubah ke splitter ini: perubahan port saja pada
            # splitter yang sama tidak mengubah hitungan, dan
            # baris lama di atas kapasitas tidak menghalangi
            # PATCH tak terkait.
            if splitter_row.capacity is not None\
                    and eff_splitter != onu.splitter_id:
                attached = await db.scalar(
                    select(func.count()).select_from(Onu).where(
                        Onu.splitter_id == eff_splitter,
                        Onu.deleted_at.is_(None),
                        Onu.id != onu.id)) or 0
                if attached >= splitter_row.capacity:
                    # Keadaan splitter, bukan bentuk isian: 409
                    # sejajar bentrok port dan PON penuh
                    # (putaran 214).
                    raise ConflictError(
                        f"Splitter is full: {attached} ONUs "
                        f"attached out of capacity "
                        f"{splitter_row.capacity}")
    # Pasangan koordinat terhadap keadaan akhir: PATCH yang hanya
    # mengosongkan satu sisi (atau hanya mengisi satu sisi) meninggalkan
    # lokasi separuh yang tidak bisa dibentuk tautan petanya.
    try:
        check_coordinate_pair(values.get("latitude", onu.latitude),
                              values.get("longitude", onu.longitude))
    except ValueError as exc:
        raise ValidationAppError(str(exc)) from exc
    # Port splitter yang sama tidak boleh dipakai dua ONU (cek aplikasi; unique DB
    # diserahkan ke agen model — lihat laporan).
    if eff_splitter is not None and eff_port is not None:
        clash = await db.scalar(select(Onu.id).where(
            Onu.splitter_id == eff_splitter, Onu.splitter_port == eff_port,
            Onu.deleted_at.is_(None), Onu.id != onu.id))
        if clash is not None:
            raise ConflictError(f"Port splitter {eff_port} is already used by another ONU")
    changed = effective_changes(onu, values)
    if not changed:
        # Id ditangkap sebelum rollback dan pengguna disegarkan:
        # rollback mengedaluarsakan semua objek sesi, membaca
        # atributnya sesudah itu memicu lazy-load sinkron.
        onu_id = onu.id
        await db.rollback()
        await db.refresh(user)
        return await get_onu_by_id(db, onu_id, user)
    for field, value in changed.items():
        setattr(onu, field, value)
    # Dibaca sebelum commit/rollback: rollback mengedaluarsakan objek
    # onu, dan membaca atributnya sesudah itu memicu lazy-load sinkron
    # yang gagal di sesi async.
    onu_serial, onu_customer_id, onu_index = onu.serial_number, onu.customer_id, onu.onu_index
    # Log `after` jujur memuat zona yang terisi otomatis dari
    # splitter: field itu berubah walau tidak ada di body PATCH.
    log_after = changed_after(
        body.model_dump(exclude_unset=True, mode="json"), changed)
    for field, value in changed.items():
        log_after.setdefault(field, value)
    try:
        await log_activity(db, action="onu.update_info", entity_type="onu", entity_id=str(onu.id),
                           success=True, user_id=user.id, olt_id=onu.olt_id, onu_id=onu.id,
                           after=log_after)
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        mapped = _onu_write_conflict(
            exc, serial=onu_serial,
            customer_id=values.get("customer_id") or onu_customer_id,
            onu_index=onu_index, splitter_port=eff_port)
        if mapped is not None:
            # Pesan customer_id jalur edit memakai redaksi Indonesia yang
            # sama dengan cek di muka fungsi ini.
            if _is_customer_id_conflict(exc):
                raise ConflictError(
                    f"Customer ID {values.get('customer_id')} is already used by another ONU") from exc
            raise mapped from exc
        raise
    # Baca ulang berkunci id: baris yang baru diubah inilah yang harus
    # kembali, bukan hasil pencarian serial yang bisa ambigu antar-OLT.
    return await get_onu_by_id(db, onu.id, user)

async def onu_logs(db: AsyncSession, serial: str, limit: int, user: User) -> list[OnuLog]:
    # Cermin router GET /api/onus/{serial}/logs (limit 1..500);
    # endpoint ini tidak punya offset.
    limit = require_limit(limit, limit_max=500)
    canonical = require_serial(serial)
    onu_id = await onu_repo.get_onu_id_by_serial(db, canonical, scope_olt_ids(user))
    if onu_id is None:
        raise NotFoundError(f"ONU {serial} not found")
    # Daftar ramping: panel log Detail ONU hanya membaca aksi/waktu/
    # hasil; transkrip utuh diambil per id lewat GET /api/logs/{id}.
    return [
        OnuLog(id=log.id, created_at=log.created_at, username=username, action=log.action,
               success=log.success, job_id=log.job_id, raw_command=None,
               raw_output=None, has_raw=bool(has_raw))
        for log, username, has_raw in await onu_repo.logs(db, onu_id, limit)
    ]

async def list_pending(db: AsyncSession, olt_id: int | None, user: User,
                       limit: int = 1000, offset: int = 0) -> list[PendingOnu]:
    rows, _ = await list_pending_with_total(db, olt_id, user,
                                            limit=limit, offset=offset)
    return rows


async def list_pending_with_total(db: AsyncSession, olt_id: int | None,
                                  user: User, limit: int = 1000,
                                  offset: int = 0) -> tuple[list[PendingOnu], int]:
    """Daftar pending + total dalam satu statement CTE repo:
    router tidak lagi menembak count_pending terpisah sesudahnya."""
    # Cermin router GET /api/onus/pending (limit 1..1000,
    # offset 0..1_000_000).
    limit, offset = require_limit_offset(limit, offset, limit_max=1000)
    if olt_id is not None:
        # OLT hantu/di luar scope = 404, bukan daftar pending kosong
        # seolah OLT itu bersih dari ONU belum terkonfigurasi.
        # Id kanonis diteruskan ke repo (putaran 121): penilaian
        # require_olt_filter saja membuang hasil payload_id-nya.
        olt_id = payload_id(olt_id, "olt_id")
        await require_olt_filter(db, olt_id, scope_olt_ids(user))
    rows, total = await onu_repo.list_pending_with_total(
        db, olt_id, scope_olt_ids(user), limit=limit, offset=offset)
    return [
        PendingOnu(id=u.id, olt_id=u.olt_id, olt_name=name, pon_port_id=u.pon_port_id,
                   slot=slot, port=port, serial_number=u.serial_number, onu_type=u.onu_type,
                   first_seen_at=u.first_seen_at, last_seen_at=u.last_seen_at)
        for u, name, slot, port in rows
    ], total


async def count_pending(db: AsyncSession, olt_id: int | None, user: User) -> int:
    if olt_id is not None:
        olt_id = payload_id(olt_id, "olt_id")
        await require_olt_filter(db, olt_id, scope_olt_ids(user))
    return await onu_repo.count_pending_filtered(db, olt_id, scope_olt_ids(user))

async def customer_id_taken(db: AsyncSession, customer_id: str,
                            user: User | None = None) -> bool:
    # Cermin router Query(max_length=50): nilai bukan-teks dari
    # pemanggil non-router sebelumnya meledak AttributeError di
    # normalize_customer_id, dan karakter kontrol mengalir ke
    # query sebagai galat 22021. Kosong tetap False jujur di bawah.
    if customer_id is not None:
        if not isinstance(customer_id, str) or len(customer_id) > 50\
                or any(ord(c) < 32 or ord(c) == 127 for c in customer_id):
            raise ValidationAppError(
                f"Invalid customer ID: {short_repr(customer_id)}")
    customer_id = normalize_customer_id(customer_id)
    if not customer_id:
        return False
    if user is None:
        return await onu_repo.exists_customer_id(db, customer_id)
    return await onu_repo.exists_customer_id_scoped(db, customer_id, scope_olt_ids(user))

async def require_vlan_egress(db: AsyncSession, vlan: Vlan, olt_id: int,
                              exclude_onu_id: int | None = None) -> None:
    """Tolak pemakaian VLAN milik OLT yang belum punya jalan keluar.

    VLAN yang baru dibuat lewat Nexfiber hanya dibuat di device
    (`create_vlan` tidak memasang switchport uplink). Mengotorisasi
    ONU ke VLAN itu sebelum port uplink diatur menghasilkan
    config_state sukses tetapi traffic pelanggan ter-blackhole.
    Gerbang ini meniru gerbang speed profile belum ter-push.

    Pengecualian jujur: VLAN global (egress-nya tidak dicatat per
    OLT di Nexfiber) dan VLAN yang sudah terbukti dipakai ONU lain
    di OLT ini (VLAN hasil adopsi device yang tagging uplink-nya
    belum pernah dicatat Nexfiber, tetapi layanannya sudah berjalan)
    tidak ditolak.
    """
    if vlan.olt_id is None or getattr(vlan, "uplink_ports", None):
        return
    stmt = select(Onu.id).where(
        Onu.olt_id == olt_id, Onu.vlan_id == vlan.id,
        Onu.deleted_at.is_(None)).limit(1)
    if exclude_onu_id is not None:
        stmt = stmt.where(Onu.id != exclude_onu_id)
    if await db.scalar(stmt) is not None:
        return
    # Bukti pemakaian dari daftar service VLAN ONU lain dicari di SQL
    # (contains JSONB berjangkar olt_id; indeks GIN-nya dibuang
    # putaran 123 karena pemindaian per OLT sudah sempit), bukan
    # memindai seluruh armada OLT di Python setiap panggilan.
    stmt = select(Onu.id).where(
        Onu.olt_id == olt_id, Onu.deleted_at.is_(None),
        Onu.service_vlan_ids.contains([vlan.vlan_id])).limit(1)
    if exclude_onu_id is not None:
        stmt = stmt.where(Onu.id != exclude_onu_id)
    if await db.scalar(stmt) is not None:
        return
    raise ValidationAppError(
        f"VLAN {vlan.vlan_id} has no uplink port on this OLT yet; "
        "set the VLAN uplink port first in the OLT Detail VLAN tab")


def _reject_management_vlan(vlan: Vlan) -> None:
    """VLAN bertipe management tidak pernah menjadi VLAN utama pelanggan.

    Jalur saudara (attached-vlans, port eth/wifi) sudah menolaknya;
    authorize dan set_onu_vlan dulu tidak, sehingga panggilan API
    langsung bisa memasang service-port pelanggan pada VLAN management
    dan sinkron berikutnya menghitung ulang VLAN utama menjadi
    non-management, membuat DB dan device menyimpang.
    """
    if vlan.type == "management":
        raise ValidationAppError(
            f"VLAN {vlan.vlan_id} is a management VLAN, "
            "cannot become the ONU primary VLAN")


def _canonicalize_authorize_body(body: AuthorizeBody) -> None:
    """Gerbang terakhir service untuk badan authorize (putaran 136).

    Skema router membatasi semuanya, tetapi pemanggil non-router
    (objek dimutasi/model_construct) sebelumnya meneruskan id
    bool/teks ke query (galat tipe 500 atau menyamar id 1), id 0
    yang diam-diam dibaca tidak diisi, mode ONU/WAN karangan yang
    tersimpan apa adanya, koordinat pincang, dan nama spasi-saja
    yang baru gagal sebagai perintah CLI tanpa argumen di
    device. Nilai sah dikanonikkan (digit string menjadi int,
    teks opsional spasi-saja menjadi None seperti validator
    skema) supaya cek berikutnya dan baris yang disimpan memakai
    satu bentuk.
    """
    if not isinstance(body.serial_number, str)\
            or not isinstance(body.customer_id, str):
        raise ValidationAppError("Serial Number and Customer ID must be text")
    # Karakter kontrol pada identitas: skema menolaknya lewat
    # clean_name, gerbang service sebelumnya hanya menilai tipe
    # sehingga customer_id ber-newline tersimpan (putaran 154).
    if any(ord(c) < 32 or ord(c) == 127 for c in body.serial_number)\
            or any(ord(c) < 32 or ord(c) == 127
                   for c in body.customer_id):
        raise ValidationAppError(
            "Serial Number and Customer ID must not contain "
            "control characters")
    # Tipe ONU string: skema membatasinya pola token CLI; nilai
    # bukan teks sebelumnya meledak AttributeError saat
    # resolved_type.endswith dinilai, dan teks bertanda bahaya
    # tersimpan menjadi job yang pasti gagal di perangkat.
    if body.onu_type is not None:
        if not isinstance(body.onu_type, str)\
                or not is_valid_cli_token(body.onu_type)\
                or body.onu_type.endswith("-"):
            raise ValidationAppError(
                "ONU type must be a CLI token of at most 50 characters "
                "without a trailing hyphen")
    # Tipe kredensial PPPoE dinilai di sini juga: cabang
    # wan_mode bukan pppoe menilai regex langsung atas nilai
    # mentah dan meledak TypeError untuk bukan teks.
    for field in ("pppoe_username", "pppoe_password"):
        value = getattr(body, field)
        if value is not None and not isinstance(value, str):
            raise ValidationAppError(f"{field} must be text")
    if not isinstance(body.customer_name, str)\
            or not body.customer_name.strip()\
            or len(body.customer_name.strip()) > 255\
            or any(ord(c) < 32 or ord(c) == 127
                   for c in body.customer_name):
        raise ValidationAppError(
            "Customer name must be 1-255 characters without control characters")
    body.customer_name = body.customer_name.strip()
    for field, limit in (("name", 100), ("description", 128),
                         ("address", 500), ("phone", 30),
                         ("contact", 100), ("external_id", 50)):
        value = getattr(body, field)
        if value is None:
            continue
        if not isinstance(value, str) or len(value.strip()) > limit\
                or any(ord(c) < 32 or ord(c) == 127 for c in value):
            raise ValidationAppError(
                f"{field} must be text of at most {limit} characters "
                "without control characters")
        setattr(body, field, value.strip() or None)
    body.olt_id = payload_id(body.olt_id, "olt_id")
    for field in ("zone_id", "splitter_id", "preset_id", "onu_type_id",
                  "vlan_id", "download_speed_profile_id",
                  "upload_speed_profile_id"):
        value = getattr(body, field)
        if value is not None:
            setattr(body, field, payload_id(value, field))
    if body.splitter_port is not None:
        body.splitter_port = payload_int(
            body.splitter_port, "splitter_port", 1, 2147483647)
    if body.onu_index is not None:
        body.onu_index = payload_int(body.onu_index, "onu_index", 1, 256)
    if body.onu_mode is not None and body.onu_mode not in (
            "routing", "bridging"):
        raise ValidationAppError("ONU mode must be routing or bridging")
    if body.wan_mode is not None and body.wan_mode not in (
            "webpage", "dhcp", "static", "pppoe"):
        raise ValidationAppError(
            "WAN mode must be webpage, dhcp, static, or pppoe")
    try:
        check_coordinate_pair(body.latitude, body.longitude)
    except ValueError as exc:
        raise ValidationAppError(str(exc)) from exc


async def _check_authorize(db: AsyncSession, body: AuthorizeBody, user: User) -> UnconfiguredOnu:
    _canonicalize_authorize_body(body)
    # Kanonisasi SEBELUM semua cek, supaya cek duplikat dan baris yang disimpan
    # memakai bentuk yang sama dengan yang dipakai sync perangkat (uppercase).
    body.serial_number = normalize_serial(body.serial_number)
    body.customer_id = normalize_customer_id(body.customer_id)
    if not body.customer_id:
        # Schema min_length=1 menghitung spasi, jadi "   " lolos Pydantic tapi
        # menjadi "" setelah normalisasi — tolak di sini, jangan simpan kosong.
        raise ValidationAppError("Customer ID must not be empty")
    # Probe keberadaan ramping (putaran 264 E): entitas Olt penuh
    # get_active tidak dibaca di sini selain ada/tidaknya, dan
    # keadaan otoritatif sesudahnya datang dari baris terkunci
    # try_lock_olt di bawah. Probe satu kolom menjaga urutan
    # galat lama: OLT di luar scope/terhapus menjawab 404 sebelum
    # kunci dicoba, tanpa detoast kredensial+JSONB per authorize.
    if not await olt_repo.exists_active(db, body.olt_id, scope_olt_ids(user)):
        raise NotFoundError(f"OLT {body.olt_id} not found")
    # Kunci baris OLT wajib terpegang sampai commit sisipan ONU
    # (putaran 121): enqueue memang mengunci baris yang sama,
    # tetapi jalur cadangannya membaca tanpa kunci bila kunci
    # sibuk melewati percobaan ulang. Untuk job biasa itu cukup
    # (recheck worker membatalkan antreannya), tetapi authorize
    # juga menyisipkan baris ONU: hapus/nonaktifkan OLT yang
    # commit di jendela itu meninggalkan baris configuring aktif
    # di bawah OLT terhapus yang jobnya dibatalkan worker,
    # sedangkan soft_delete_onus penghapus sudah lewat. Kunci
    # tidak terpegang berarti transaksi pengubah OLT sedang
    # berjalan: jawab 409 yang bisa dicoba lagi, bukan lanjut
    # tanpa jaminan serialisasi. Keadaan dinilai ulang dari
    # baris terkunci (populate_existing), bukan potret
    # get_active sebelum kunci.
    locked_olt, lock_held = await olt_repo.try_lock_olt(
        db, body.olt_id, timeout_ms=1000, state_only=True)
    if not lock_held:
        raise ConflictError(
            f"OLT {body.olt_id} is being changed by another process; try again shortly")
    if locked_olt is None or getattr(locked_olt, "deleted_at", None) is not None:
        raise NotFoundError(f"OLT {body.olt_id} not found")
    # Keadaan dinilai dari baris terkunci saja (putaran 264 E):
    # potret pra-kunci lama bisa menolak OLT yang baru diaktifkan
    # ulang tepat sebelum kunci didapat, padahal baris terkunci
    # adalah keadaan ter-commit terbaru. `is not True` menutup
    # False dan nilai korup sekaligus: OLT nonaktif ditolak di
    # enqueue (409), bukan jadi job cancelled + baris configuring
    # yang buntu di worker.
    if getattr(locked_olt, "is_active", None) is not True:
        raise ConflictError(f"OLT {body.olt_id} is inactive; enable it before authorizing")
    olt = locked_olt
    pending = await onu_repo.get_pending(db, body.olt_id, body.serial_number)
    if pending is None:
        raise NotFoundError(f"{body.serial_number} is not in the unconfigured list of this OLT")
    if await _serial_taken(db, body.olt_id, body.serial_number):
        raise ConflictError(f"ONU {body.serial_number} is already registered")
    if await onu_repo.exists_customer_id(db, body.customer_id):
        raise ConflictError(f"Customer ID {body.customer_id} is already in use")
    # Zone/splitter/preset/tipe: dulu tidak divalidasi sama sekali, sehingga id
    # tak dikenal hanya meledak sebagai IntegrityError FK (500) saat flush.
    # Scope pemilik dipakai supaya tenant lain tidak bisa ditempel ke ONU sendiri.
    owner = owner_scope_id(user)
    if body.zone_id is not None:
        zone = await db.get(Zone, body.zone_id)
        if zone is None or (owner is not None and zone.owner_id != owner):
            raise NotFoundError(f"Zone {body.zone_id} not found")
    # Port tanpa splitter adalah port yatim: jalur edit menolaknya
    # eksplisit (_update_info_onu), authorize harus sama — nilai itu
    # tersimpan apa adanya ke baris ONU di bawah.
    if body.splitter_port is not None and body.splitter_id is None:
        raise ValidationAppError("Splitter port is filled in without a splitter")
    splitter = None
    if body.splitter_id is not None:
        # Kunci baris splitter: cek kapasitas/bentrok port di bawah
        # harus serial terhadap penurunan ratio bersamaan (kunci yang
        # sama di update_splitter).
        splitter = await db.scalar(select(Splitter).where(
            Splitter.id == body.splitter_id).with_for_update())
        # Splitter tidak punya owner_id sendiri: pemiliknya adalah pemilik zonenya.
        splitter_owner = None
        if splitter is not None and splitter.zone_id is not None:
            szone = await db.get(Zone, splitter.zone_id)
            splitter_owner = szone.owner_id if szone is not None else None
        # Splitter tanpa zone (auto-provision odb_ tanpa zone_)
        # terlihat lewat OLT-nya (putaran 214): sah dirujuk bila
        # terikat OLT yang diotorisasi, yang scope-nya sudah
        # dinilai jalur pending di atas. Tanpa zone dan tanpa
        # ikatan OLT ini tetap 404.
        if splitter is None or (
                owner is not None and splitter.zone_id is not None
                and splitter_owner != owner) or (
                owner is not None and splitter is not None
                and splitter.zone_id is None
                and splitter.olt_id != body.olt_id):
            raise NotFoundError(f"Splitter {body.splitter_id} not found")
        if splitter.olt_id is not None and splitter.olt_id != body.olt_id:
            raise NotFoundError(f"Splitter {body.splitter_id} does not belong to this OLT")
        if splitter.pon_port_id is not None and splitter.pon_port_id != pending.pon_port_id:
            raise ValidationAppError(
                "The splitter is bound to another PON, not the PON of the ONU being authorized")
        if body.zone_id is not None and splitter.zone_id is not None\
                and splitter.zone_id != body.zone_id:
            raise ValidationAppError("The splitter does not belong to the selected zone")
        # Kapasitas NULL = belum diketahui (splitter auto-provision), bukan
        # tak terbatas: otorisasi ke splitter itu ditolak sampai operator
        # mengisi ratio-nya (kebijakan kapasitas master_data_service),
        # termasuk otorisasi tanpa port — bentuk lama hanya menolak
        # bila port ikut dikirim, sehingga tempelan tanpa port lolos
        # dan cek jumlah menempel di bawah tidak pernah berjalan
        # (putaran 268).
        if splitter.capacity is None:
            raise ValidationAppError(
                "Splitter capacity is not filled in yet; fill in the splitter ratio first")
        if body.splitter_port is not None:
            if body.splitter_port > splitter.capacity:
                raise ValidationAppError(
                    f"Splitter port exceeds capacity {splitter.capacity}")
            clash = await db.scalar(select(Onu.id).where(
                Onu.splitter_id == body.splitter_id, Onu.splitter_port == body.splitter_port,
                Onu.deleted_at.is_(None)))
            if clash is not None:
                raise ConflictError(
                    f"Port splitter {body.splitter_port} is already used by another ONU")
        if splitter.capacity is not None:
            # Kapasitas adalah batas keras jumlah ONU menempel,
            # bukan hanya nomor port terbesar (putaran 178): ONU
            # tanpa port dan port bebas di splitter yang sudah
            # penuh oleh ONU tanpa port dulu lolos. Authorize
            # selalu ONU baru, jadi semua ONU aktif terhitung.
            attached = await db.scalar(
                select(func.count()).select_from(Onu).where(
                    Onu.splitter_id == body.splitter_id,
                    Onu.deleted_at.is_(None))) or 0
            if attached >= splitter.capacity:
                # Keadaan splitter, bukan bentuk isian: 409
                # sejajar bentrok port dan PON penuh
                # (putaran 214).
                raise ConflictError(
                    f"Splitter is full: {attached} ONUs attached "
                    f"out of capacity {splitter.capacity}")
        # Invariant zone mengikuti splitter: authorize ber-splitter
        # tanpa zone menyimpan zona splitter itu, bukan zona kosong
        # yang terlewat filter zone. Zone eksplisit yang tidak cocok
        # sudah ditolak di atas; zone splitter sudah lolos cek scope
        # pemilik lewat splitter_owner.
        if body.zone_id is None and splitter.zone_id is not None:
            body.zone_id = splitter.zone_id
    if body.preset_id is not None:
        preset = await db.get(OnuPreset, body.preset_id)
        if preset is None or (owner is not None and preset.owner_id != owner):
            raise NotFoundError(f"Preset {body.preset_id} not found")
    if body.onu_type_id is not None:
        # Kunci FOR SHARE sampai commit sisipan ONU di pemanggil
        # (pola lock_vlan_share): nama katalog menjadi string
        # tipe yang dikirim ke perangkat, jadi ganti nama/hapus
        # tipe (FOR UPDATE di master_data_service) tidak boleh
        # mendarat di antara cek ini dan FK yang mengikat ONU
        # baru ke baris itu (putaran 208 A).
        catalog_type = await db.scalar(
            select(OnuType).where(OnuType.id == body.onu_type_id)
            .with_for_update(read=True)
            .execution_options(populate_existing=True))
        if catalog_type is None or catalog_type.is_active is False:
            raise NotFoundError(f"ONU type {body.onu_type_id} not found")
    # Batas index adalah kapasitas efektif PON (override operator
    # menang), bukan default OLT: PON override 8 menolak index 9
    # walau default OLT 128, dan override di atas default tetap
    # terjangkau authorize eksplisit. Baris PON dikunci FOR UPDATE
    # sampai sisipan ONU commit di pemanggil: cek lantai
    # kapasitas mengunci baris yang sama, jadi penurunan default
    # tidak bisa commit di antara cek ini dan sisipan. Kunci kini
    # juga untuk jalur pilih-otomatis (putaran 181): PON yang
    # indeks DB-nya sudah menutupi 1..capacity pasti gagal pick
    # di worker, jadi ditolak 409 di sini sebelum baris ONU
    # configuring dibuat, bukan sesudah 202 sebagai job gagal.
    pon = await db.scalar(select(PonPort).where(
        PonPort.id == pending.pon_port_id).with_for_update()
        .execution_options(populate_existing=True))
    # Default kapasitas dibaca dari baris OLT terkunci di awal
    # fungsi (putaran 264 E): kunci FOR UPDATE baris OLT itu
    # terpegang sampai commit sisipan pemanggil, jadi PATCH
    # settings yang menurunkan default tidak bisa commit di
    # antara kunci OLT dan titik ini, dan bacaan terkunci sudah
    # keadaan ter-commit terbaru saat kunci didapat. Baca ulang
    # entitas Olt penuh di bawah kunci PON (bentuk lama, warisan
    # potret get_active pra-kunci) tidak bisa melihat nilai lain
    # dan hanya membayar satu SELECT entitas penuh per authorize.
    capacity = pon_capacity(pon, olt) if pon is not None else olt.max_onu_per_port
    if body.onu_index is not None:
        if body.onu_index > capacity:
            raise ValidationAppError(f"ONU ID must be 1..{capacity}")
        if await onu_repo.exists_index(db, pending.pon_port_id, body.onu_index):
            raise ConflictError(f"ONU ID {body.onu_index} is already in use on this PON")
    elif pon is not None and await _pon_index_full(db, pon.id, capacity):
        raise _pon_full_error(pon, capacity)
    # VLAN/profile harus milik OLT ini atau global (olt_id NULL). Tanpa cek ini,
    # pemanggilan API langsung bisa memakai baris OLT lain (nomor VLAN / device
    # profile yang salah) walau dropdown UI hanya menampilkan item OLT ini.
    if body.vlan_id:
        # Kunci FOR SHARE sampai commit sisipan ONU di pemanggil:
        # tipe master tidak bisa berpindah menjadi management di
        # antara cek ini dan FK yang mendarat (ubah tipe mengunci
        # FOR UPDATE baris yang sama di vlan_service.update_vlan).
        vlan = await onu_repo.lock_vlan_share(db, body.vlan_id)
        if vlan is None or vlan.is_active is False\
                or (vlan.olt_id is not None and vlan.olt_id != body.olt_id):
            raise NotFoundError(f"VLAN {body.vlan_id} not found for this OLT")
        _reject_management_vlan(vlan)
        await require_vlan_egress(db, vlan, body.olt_id)
    _chosen_profiles: dict[str, object] = {}
    for pid, direction in ((body.download_speed_profile_id, "download"),
                           (body.upload_speed_profile_id, "upload")):
        if not pid:
            continue
        profile = await db.get(SpeedProfile, pid)
        if profile is None or profile.is_active is False\
                or (profile.olt_id is not None and profile.olt_id != body.olt_id):
            raise NotFoundError(f"Speed profile {pid} not found for this OLT")
        if profile.direction != direction:
            # Arah tertukar (profile download dipakai sebagai upload) akan
            # menghasilkan tcont/gemport yang salah di perangkat; tolak di sini,
            # jangan kirim diam-diam ke slot yang salah.
            raise ValidationAppError(
                f"Speed profile {pid} direction is {profile.direction}, "
                f"not {direction}")
        if not profile.device_profile_id:
            # Profil belum ter-push tidak punya nama perangkat: authorize
            # akan mengomit blok traffic-limit diam-diam dan menandai
            # sukses, sama seperti yang ditolak apply-speed-profile.
            raise ValidationAppError(
                f"Speed profile {pid} has not been pushed to the OLT "
                f"(no device_profile_id)")
        _chosen_profiles[direction] = profile
    # String line/srv dari klien adalah salinan device_profile_id
    # profil terpilih (form mengisinya dari profil download/upload).
    # Worker mengisi string dari baris profil DB, jadi string klien
    # yang tidak cocok dulu dibuang diam-diam dan authorize sukses
    # dengan profil lain dari yang diminta pemanggil API
    # (putaran 178). Nilai kosong berarti tidak terisi.
    for _field, _direction, _sent in (
            ("line_profile_id", "download", body.line_profile_id),
            ("srv_profile_id", "upload", body.srv_profile_id)):
        _sent = (_sent or "").strip()
        if not _sent:
            continue
        _profile = _chosen_profiles.get(_direction)
        if _profile is None:
            raise ValidationAppError(
                f"{_field} is filled in but the {_direction} profile is not "
                f"selected; select a profile or clear {_field}")
        if _profile.device_profile_id != _sent:
            raise ValidationAppError(
                f"{_field} does not match the selected {_direction} "
                f"profile ({_profile.device_profile_id})")
    # Preset yang berdiri sendiri: DIPUTUSKAN TIDAK DITOLAK, dengan alasan yang
    # didokumentasikan di sini (bukan diabaikan diam-diam). Preset di Nexfiber
    # adalah template pengisi form (nama profile/VLAN per nama, dicocokkan ulang
    # ke baris OLT ini saat dipakai di AuthorizeOnu), bukan otorisasi perangkat
    # tersendiri: authorize tetap memakai VLAN/profile eksplisit dari body
    # (form wajib memilih ketiganya), jadi preset_id yang tidak cocok tidak
    # mengubah perintah apa pun ke OLT. Menolaknya akan memutus pemakaian preset
    # lama yang field-nya sengaja tidak lagi cocok dengan katalog saat ini.
    # Pasangan mode dan kredensial dinilai dengan aturan penerapan
    # yang sama (core.pppoe): authorize yang menyimpan kredensial
    # di luar bentuk penerapan membuat Mode ONU PPPoE menolaknya
    # belakangan, dan bridging+wan_mode layanan menyimpan pasangan
    # yang diabaikan kedua jalur penerapan.
    if body.onu_mode == "bridging" and body.wan_mode in (
            "dhcp", "static", "pppoe"):
        raise ValidationAppError(
            "Bridging mode does not use a service WAN mode; "
            "clear the WAN mode or choose Routing")
    if body.wan_mode == "pppoe":
        try:
            validate_pppoe_credentials(body.pppoe_username,
                                       body.pppoe_password)
        except ValueError as exc:
            raise ValidationAppError(str(exc)) from exc
    elif body.pppoe_username or body.pppoe_password:
        # Kredensial tersimpan untuk penerapan berikutnya: bentuk
        # per-field yang tidak bisa diterapkan ditolak sekarang,
        # bukan saat operator menerapkannya dari modal Mode ONU.
        # Pasangan tidak diwajibkan di sini: username saja sah
        # sebagai isian awal modal, kata sandinya menyusul.
        if body.pppoe_username and not PPPOE_USER_RE.match(
                body.pppoe_username):
            raise ValidationAppError("PPPoE username is invalid")
        if body.pppoe_password and not PPPOE_PASS_RE.match(
                body.pppoe_password):
            raise ValidationAppError("PPPoE password is invalid")
    # Nama dan deskripsi masuk perintah config perangkat: validator CLI yang
    # sama dengan builder dipakai di enqueue supaya teks bertanda tanya atau
    # berkarakter kontrol ditolak 422 sebelum baris ONU dibuat, bukan gagal
    # permanen di worker.
    for value, label in ((body.name, "Name"), (body.description, "Description")):
        if value:
            try:
                validate_cli_text(value, label)
            except ValueError as exc:
                raise ValidationAppError(str(exc)) from exc
    return pending

async def create_and_enqueue_authorize(db: AsyncSession, body: AuthorizeBody, user: User) -> int:
    """ONU row + authorize job in one commit (PRD 4.5.A atomicity argument)."""
    ensure_writes_allowed()
    pending = await _check_authorize(db, body, user)
    # Tipe ONU: pilihan katalog (onu_type_id) lebih otoritatif daripada string
    # deteksi pending; string itu hanya fallback, lalu ALL-ONT di worker.
    resolved_type = body.onu_type or pending.onu_type
    if resolved_type and resolved_type.endswith("-"):
        # Fragmen wrap dari data perangkat (mis. "FIBERHOME-"
        # pending lama sebelum penjaga parser ada) adalah tipe
        # tidak terbaca, bukan pilihan operator: jatuhkan ke
        # fallback ALL-ONT worker alih-alih mengirim perintah
        # CLI bertipe yang pasti ditolak perangkat. Nama katalog
        # tidak berakhir tanda hubung (dijaga API katalog).
        resolved_type = None
    if body.onu_type_id is not None:
        catalog = await db.get(OnuType, body.onu_type_id)
        if catalog is not None:
            resolved_type = catalog.name
    # PPPoE password tidak pernah disimpan polos (PRD 3.4.4): kolom *_enc saja.
    # String profil perangkat kiriman klien tidak disimpan: field itu hanya
    # boleh terisi dari device_profile_id profil DB sesudah authorize
    # sukses atau dari sinkron perangkat, bukan dari payload.
    values = body.model_dump(exclude={"onu_type", "pppoe_password",
                                      "line_profile_id", "srv_profile_id"})
    onu = Onu(
        **values,
        pon_port_id=pending.pon_port_id, onu_type=resolved_type,
        auth_type="sn", status="unknown", config_state="configuring", admin_state="enabled",
        pppoe_password_enc=(encrypt_secret(body.pppoe_password)
                            if body.pppoe_password else None),
    )
    db.add(onu)
    try:
        await db.flush()
        job = await job_service.enqueue(db, "authorize_onu", olt_id=onu.olt_id, onu_id=onu.id,
                                        created_by=user.id)
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        mapped = _onu_write_conflict(
            exc, serial=body.serial_number, customer_id=body.customer_id,
            onu_index=body.onu_index, splitter_port=body.splitter_port)
        if mapped is not None:
            raise mapped from exc
        raise
    return job.id

DELETE_REASONS = {"pelanggan_berhenti", "perangkat_rusak", "pindah_layanan", "duplikat", "other"}


def _validate_delete_reason(payload: dict) -> tuple[str | None, str | None]:
    """Satu definisi validasi alasan hapus ONU untuk semua gerbang.

    Dipakai validasi enqueue, pra-cek bulk, dan worker delete_onu.
    Tipe dicek sebelum keanggotaan himpunan: reason berbentuk
    list/dict dari pemanggil non-router atau payload tersimpan
    meledak TypeError unhashable pada `reason not in DELETE_REASONS`
    (500/gagal job misterius), bukan 422 yang jujur. Alasan
    opsional, tetapi "other" wajib membawa rincian supaya catatan
    hapus tidak kosong makna; rincian dibatasi 500 karakter sama
    seperti skema bulk/satuan."""
    reason = payload.get("reason")
    if reason is not None and (not isinstance(reason, str)
                               or reason not in DELETE_REASONS):
        raise ValidationAppError("Unknown delete reason")
    details = payload.get("details")
    if details is not None and (not isinstance(details, str)
                                or len(details) > 500):
        raise ValidationAppError("Delete reason details must be at most 500 characters")
    if reason == "other" and not str(details or "").strip():
        raise ValidationAppError("The Other reason requires details")
    return reason, details


async def splitter_pon_conflict(db: AsyncSession, onu,
                                target_pon_id: int) -> str | None:
    """Pesan bentrok bila splitter terpasang terikat PON selain tujuan.

    Invariant splitter-PON (dijaga _update_info_onu dan
    _check_authorize): splitter yang terikat satu PON hanya boleh
    ditempeli ONU di PON itu. Pindah PON yang mempertahankan
    splitter terikat PON asal meninggalkan baris yang melanggar
    invariant itu: port splitter tampil terpakai ONU yang kini di
    pohon PON lain, dan setiap edit info sesudahnya ditolak
    "Splitter terikat PON lain" sampai splitter dilepas. Splitter
    tanpa ikatan PON (pon_port_id NULL) dan splitter yang sudah
    terikat PON tujuan tidak bentrok. Satu definisi untuk gerbang
    enqueue move, cek ulang worker sebelum entry asal dihapus, dan
    cek bentrok aksi langsung (onu_action_service)."""
    splitter_id = getattr(onu, "splitter_id", None)
    if splitter_id is None:
        return None
    splitter = await db.get(Splitter, splitter_id)
    if splitter is None or splitter.pon_port_id is None\
            or splitter.pon_port_id == target_pon_id:
        return None
    bound = await db.get(PonPort, splitter.pon_port_id)
    target = await db.get(PonPort, target_pon_id)
    bound_label = f"{bound.slot}/{bound.port}" if bound is not None\
        else str(splitter.pon_port_id)
    target_label = f"{target.slot}/{target.port}" if target is not None\
        else str(target_pon_id)
    return (f"Splitter {splitter.name} is bound to PON {bound_label}, "
            f"not the target PON {target_label}; detach the splitter from "
            "this ONU or move its splitter binding first "
            "before moving the ONU")


def pon_move_down_error(target) -> str | None:
    """Pesan penolakan move ke PON ber-oper_state down, atau None.

    Satu definisi untuk gerbang enqueue move, cek ulang worker
    sebelum entry asal dihapus, dan pra-cek aksi langsung
    (onu_action_service). Hanya "down" eksplisit yang menolak:
    oper_state kosong/belum tersinkron bukan bukti PON mati.
    Move menghapus entry asal dulu, jadi provisioning yang
    ditolak device di PON down sesudah penghapusan membuat
    pelanggan putus sampai resync manual; menolak di muka
    mempertahankan entry asal utuh. Authorize ONU baru tidak
    digerbangi ini: entry-nya bisa disiapkan selagi PON mati
    dan ONU mendaftar saat serat pulih, tanpa menghapus apa pun.
    """
    if (getattr(target, "oper_state", None) or "").lower() == "down":
        return (f"Target PON {target.slot}/{target.port} is not "
                "active on the device")
    return None


async def _pon_index_full(db: AsyncSession, pon_id: int, capacity: int,
                          *, exclude_onu_id: int | None = None) -> bool:
    """True bila indeks DB aktif PON ini sudah menutupi 1..capacity.

    Worker memilih indeks bebas dari gabungan indeks device dan
    indeks yang diklaim DB (authorize_onu/move_onu): bila klaim DB
    saja sudah menutupi seluruh rentang, pick pasti None apa pun
    keadaan device-nya, jadi penolakan di enqueue adalah kepastian,
    bukan tebakan (putaran 181). Indeks unik parsial
    uq_onu_ponport_index membuat hitungan baris sama dengan hitungan
    indeks berbeda. Indeks di atas capacity (kapasitas diturunkan
    sesudahnya) tidak memakan slot 1..capacity dan tidak dihitung."""
    if capacity <= 0:
        return True
    stmt = select(func.count()).select_from(Onu).where(
        Onu.pon_port_id == pon_id, Onu.deleted_at.is_(None),
        Onu.onu_index >= 1, Onu.onu_index <= capacity)
    if exclude_onu_id is not None:
        stmt = stmt.where(Onu.id != exclude_onu_id)
    claimed = await db.scalar(stmt) or 0
    return claimed >= capacity


def _pon_full_error(pon, capacity: int) -> ConflictError:
    """409 PON penuh di enqueue: keadaan data, bukan bentuk masukan,
    jadi konflik yang bisa dicoba lagi sesudah ada ONU dilepas."""
    return ConflictError(
        f"PON {pon.slot}/{pon.port} is full (capacity {capacity}); "
        "no free ONU index")


async def _pon_full_verdicts(db: AsyncSession, pon_ids) -> dict:
    """{pon_id: (slot, port, capacity)} untuk PON penuh saja,
    dari SATU statement berkelompok (putaran 264 E).

    Bulk resync menilai hingga 200 ONU ber-index kosong yang
    bisa berbagi PON yang sama: bentuk per item
    _reject_if_pon_full menembak satu count per item atas PON
    yang sama (200 statement untuk putusan yang identik),
    karena enqueue tidak menyisipkan baris ONU sehingga
    hitungan klaim tidak berubah antar item bulk. Putusan per
    PON memang tidak bergantung item: ONU ber-index kosong
    tidak terhitung klaim (saringan onu_index >= 1), jadi
    pengecualian diri _pon_index_full tidak mengubah hitungan
    untuk item yang dinilai di sini. Kapasitas efektif per PON
    (override max_onus, bukan default OLT) dinilai di statement
    yang sama lewat coalesce, setara pon_capacity untuk nilai
    sah DB (max_onus 1..256 atau NULL per check constraint).
    PON/OLT yang barisnya hilang absen dari peta: pemanggil
    memperlakukannya sama seperti _reject_if_pon_full yang
    kembali diam saat PON/OLT tidak ditemukan. Worker tetap
    otoritatif di bawah kunci PON-nya; potret ini hanya
    penolakan cepat per item, pola egress_provers bulk."""
    ids = sorted({int(i) for i in pon_ids if i is not None})
    if not ids:
        return {}
    capacity = func.coalesce(PonPort.max_onus, Olt.max_onu_per_port)
    stmt = (
        select(PonPort.id, PonPort.slot, PonPort.port,
               capacity.label("cap"), func.count(Onu.id).label("claimed"))
        .join(Olt, Olt.id == PonPort.olt_id)
        .outerjoin(Onu, (Onu.pon_port_id == PonPort.id)
                   & Onu.deleted_at.is_(None)
                   & (Onu.onu_index >= 1) & (Onu.onu_index <= capacity))
        .where(PonPort.id.in_(ids))
        .group_by(PonPort.id, PonPort.slot, PonPort.port, capacity))
    verdicts: dict[int, tuple[int, int, int]] = {}
    for pon_id, slot, port, cap, claimed in await db.execute(stmt):
        cap = int(cap or 0)
        if cap <= 0 or int(claimed or 0) >= cap:
            verdicts[int(pon_id)] = (int(slot), int(port), cap)
    return verdicts


async def _reject_if_pon_full(db: AsyncSession, onu) -> None:
    """Tolak enqueue yang masuk jalur pick worker bila PON ONU ini
    sudah penuh menurut klaim DB (putaran 181).

    Tanpa kunci PON: jalur bulk memanggil validasi per item dalam
    satu transaksi, mengunci banyak PON melintasi loop mengundang
    deadlock urutan kunci; hitungan saja cukup untuk menolak yang
    pasti gagal, worker memeriksa ulang secara otoritatif di bawah
    kunci PON-nya sendiri."""
    pon = await db.get(PonPort, onu.pon_port_id)
    if pon is None:
        return
    pon_olt = await db.get(Olt, pon.olt_id)
    if pon_olt is None:
        return
    capacity = pon_capacity(pon, pon_olt)
    if await _pon_index_full(db, pon.id, capacity,
                             exclude_onu_id=onu.id):
        raise _pon_full_error(pon, capacity)


#: Tipe job yang sah lewat pintu enqueue per-ONU (putaran 160).
#: job_service.enqueue hanya memeriksa enum + handler, jadi tipe
#: level-OLT (sync_olt_metrics, create_vlan, ...) sebelumnya bisa
#: diantrekan berkunci ONU dengan payload tak tervalidasi dan
#: baru gagal/menyimpang di worker. Daftar ini cermin pemanggil
#: sahnya: endpoint per-serial onus.py dan JOB_KINDS aksi per-id.
ONU_JOB_TYPES = frozenset({
    "refresh_onu_detail", "resync_onu", "set_onu_vlan",
    "replace_onu", "restore_factory", "reboot_onu", "set_state",
    "apply_speed_profile", "delete_onu", "move_onu",
    "onu_mgmt_ip", "onu_mode",
})

#: Kunci payload sah per tipe job ONU. onu_mgmt_ip/onu_mode
#: membawa payload teresolusi persiapan aksi (termasuk kunci
#: internal _mgmt_*/_old_wan_vlan dan confirm jalur worker).
_JOB_PAYLOAD_FIELDS: dict[str, frozenset[str]] = {
    "refresh_onu_detail": frozenset(),
    "resync_onu": frozenset(),
    "reboot_onu": frozenset(),
    "restore_factory": frozenset(),
    "set_state": frozenset({"enabled"}),
    "apply_speed_profile": frozenset({
        "download_speed_profile_id", "upload_speed_profile_id"}),
    "delete_onu": frozenset({"reason", "details"}),
    "set_onu_vlan": frozenset({"vlan_id"}),
    "replace_onu": frozenset({"serial_number", "onu_type"}),
    "move_onu": frozenset({"pon_port_id"}),
    "onu_mgmt_ip": frozenset({
        "mode", "vlan_id", "ip", "netmask", "gateway", "wan_remote",
        "_mgmt_vlan_number", "_mgmt_profile", "confirm"}),
    "onu_mode": frozenset({
        "onu_mode", "wan_mode", "wan_vlan", "_old_wan_vlan",
        "wan_remote", "config_method", "pppoe_username",
        "pppoe_password", "wan_ip", "subnet_mask", "gateway",
        "dns", "confirm"}),
}


async def _validate_job_payload(db: AsyncSession, onu, job_type: str,
                                payload: dict | None, *,
                                profiles: dict | None = None,
                                vlan=None,
                                egress_provers: dict | None = None,
                                pon_full: dict | None = None) -> None:
    """Validasi di sisi API supaya kesalahan input ketahuan sebelum jadi job gagal.

    `onu` cukup membawa olt_id/vlan_id/id/serial_number/pon_port_id
    (entitas Onu maupun EnqueueTarget). Parameter opsional adalah
    potret bulk yang sudah dimuat sekali sebelum loop: profiles
    {kunci payload: potret SpeedProfile}, vlan potret Vlan, dan
    egress_provers {olt_id: {onu_id pembukti egress}}, dan
    pon_full {pon_id: (slot, port, capacity)} putusan PON penuh
    resync. Bila terisi,
    cabang terkait menilai dari potret itu tanpa db.get per item dan
    tanpa query egress per item; nilai potret adalah nilai polos
    lepas sesi sehingga rollback item sebelumnya tidak
    mengedaluarsakannya. Tanpa potret (jalur satuan) perilaku persis
    seperti sebelumnya."""
    # Payload hanya membawa kunci milik tipenya (putaran 160):
    # kunci asing sebelumnya ikut tersimpan di job dan diabaikan
    # worker diam-diam, seolah nilai operator ikut diterapkan
    # (reboot + vlan_id menjawab 202 tanpa VLAN berubah). Bentuk
    # bukan-dict/kunci bukan-teks juga 422 di sini, bukan
    # AttributeError 500 pada payload.get pertama.
    if payload is not None and (not isinstance(payload, dict)
                                or any(not isinstance(k, str)
                                       for k in payload)):
        raise ValidationAppError("Job payload must be an object")
    payload = payload or {}
    allowed_fields = _JOB_PAYLOAD_FIELDS.get(job_type, frozenset())
    foreign = sorted(set(payload) - allowed_fields)
    if foreign:
        raise ValidationAppError(
            f"Payload field not relevant for job {job_type}: "
            f"{short_names(foreign)}")
    if job_type == "set_state":
        # Dulu tidak ada cabang ini: bulk tanpa `enabled` lolos enqueue lalu gagal
        # misterius di worker (KeyError/TypeError), bukan ditolak saat enqueue.
        if not isinstance(payload.get("enabled"), bool):
            raise ValidationAppError("set_state requires the enabled field (true/false)")
    elif job_type == "apply_speed_profile":
        seen_any = False
        for key, direction in (("download_speed_profile_id", "download"),
                               ("upload_speed_profile_id", "upload")):
            raw_pid = payload.get(key)
            if raw_pid is None:
                continue
            # payload_id yang sama dengan pembaca worker: bool True
            # sebelumnya mengambil profil id 1 lewat db.get(True) dan
            # teks bebas meledak galat tipe 500; string digit diterima
            # dan dikanonisasi persis seperti di worker (putaran 82).
            pid = payload_id(raw_pid, key)
            seen_any = True
            profile = profiles.get(key) if profiles is not None\
                else await db.get(SpeedProfile, pid)
            if profile is None or profile.is_active is False\
                    or (profile.olt_id is not None and profile.olt_id != onu.olt_id):
                raise NotFoundError(f"Speed profile {pid} not found for this OLT")
            if profile.direction != direction:
                raise ValidationAppError(
                    f"Speed profile {pid} direction is {profile.direction}, not {direction}")
            if not profile.device_profile_id:
                raise ValidationAppError(
                    f"Speed profile {pid} has not been pushed to the OLT (no device_profile_id)")
        if not seen_any:
            raise ValidationAppError("Select at least one profile (download/upload)")
    elif job_type == "delete_onu":
        # Alasan hapus (prototipe 2026-12-02): satu helper bersama
        # dengan pra-cek bulk dan worker, tipe dicek sebelum
        # keanggotaan DELETE_REASONS.
        _validate_delete_reason(payload)
    elif job_type == "set_onu_vlan":
        if payload.get("vlan_id") is None:
            raise ValidationAppError("set_onu_vlan requires vlan_id")
        # payload_id yang sama dengan pembaca worker (putaran 82):
        # bool/float/teks bebas ditolak 422 sebelum db.get, bukan
        # mengambil VLAN id 1 atau meledak galat tipe 500.
        vlan_id = payload_id(payload["vlan_id"], "vlan_id")
        if vlan is None:
            vlan = await db.get(Vlan, vlan_id)
        if vlan is None or vlan.is_active is False\
                or (vlan.olt_id is not None and vlan.olt_id != onu.olt_id):
            raise NotFoundError(f"VLAN {vlan_id} not found for this OLT")
        if vlan.id == onu.vlan_id:
            raise ConflictError("The ONU VLAN is already the selected one")
        _reject_management_vlan(vlan)
        if egress_provers is None:
            await require_vlan_egress(db, vlan, onu.olt_id, exclude_onu_id=onu.id)
        elif not any(p != onu.id for p in egress_provers.get(onu.olt_id, ())):
            # Semantik require_vlan_egress dari potret pembukti per OLT:
            # lolos hanya bila ada ONU LAIN di OLT ini yang membuktikan
            # egress VLAN (vlan_id utama atau daftar service VLAN).
            raise ValidationAppError(
                f"VLAN {vlan.vlan_id} has no uplink port on this OLT yet; "
                "set the VLAN uplink port first in the OLT Detail VLAN tab")
    elif job_type == "replace_onu":
        # Kanonisasi di sini supaya validasi dan worker memakai bentuk yang sama;
        # payload asli tidak diubah (worker menormalisasi ulang sebelum menyimpan).
        raw_serial = payload.get("serial_number")
        serial = normalize_serial(raw_serial) if isinstance(raw_serial, str) else ""
        if not serial:
            raise ValidationAppError("replace_onu requires serial_number")
        if not is_valid_serial(serial):
            raise ValidationAppError("New serial number is invalid (token without spaces)")
        new_type = payload.get("onu_type")
        if new_type is not None and (not isinstance(new_type, str)
                                     or not is_valid_cli_token(new_type)
                                     or new_type.endswith("-")):
            # Berakhir tanda hubung = fragmen wrap, bukan nama tipe
            # utuh (pola skema ReplaceOnuBody): gerbang kedua untuk
            # jalur enqueue yang tidak melewati skema itu.
            raise ValidationAppError("ONU type is invalid (token without spaces)")
        if serial == normalize_serial(onu.serial_number):
            raise ConflictError("New serial number is the same as the current one")
        if await _serial_taken(db, onu.olt_id, serial, exclude_id=onu.id):
            raise ConflictError(f"ONU {serial} is already registered on this OLT")
        if getattr(onu, "onu_index", None) is None:
            # Replace baris gagal ber-index kosong masuk jalur pick
            # authorize worker: PON penuh pasti menggagalkannya
            # sesudah 202 (putaran 181, pola cabang resync di bawah).
            await _reject_if_pon_full(db, onu)
    elif job_type == "move_onu":
        if payload.get("pon_port_id") is None:
            raise ValidationAppError("move_onu requires pon_port_id")
        # payload_id yang sama dengan pembaca worker dan cabang
        # speed/VLAN di atas: gerbang int polos sebelumnya
        # meneruskan id di atas bigint ke db.get (galat encoding
        # parameter 500) dan id nol/negatif menjadi 404
        # menyesatkan, bukan 422 pintu masuk (putaran 151).
        target_id = payload_id(payload["pon_port_id"], "pon_port_id")
        target = await db.get(PonPort, target_id)
        if target is None or target.olt_id != onu.olt_id:
            raise NotFoundError("Target PON not found on this OLT")
        if target.id == onu.pon_port_id:
            raise ConflictError("The target PON is the same as the current PON")
        # PON down ditolak di enqueue seperti jalur aksi langsung:
        # job yang antre ke PON down baru gagal di worker sesudah
        # entry asal berisiko terhapus, padahal penolakan ini bisa
        # dijawab 422 sekarang (pon_move_down_error).
        down_error = pon_move_down_error(target)
        if down_error is not None:
            raise ValidationAppError(down_error)
        # Splitter terikat PON asal tidak bisa ikut pindah: menolak
        # di enqueue membuat operator melepas/memindah ikatan
        # splitter dulu, bukan menemukan baris tak konsisten
        # sesudah job selesai (splitter_pon_conflict).
        conflict = await splitter_pon_conflict(db, onu, target.id)
        if conflict is not None:
            raise ValidationAppError(conflict)
        # PON tujuan penuh ditolak di enqueue (putaran 181): worker
        # memang memeriksa ulang sebelum entry asal dihapus, jadi
        # tidak ada putus layanan, tetapi 202 yang pasti gagal di
        # pick indeks adalah janji kosong. Baris PON tujuan dikunci
        # FOR UPDATE dan OLT dibaca ulang di bawahnya, pola yang
        # sama dengan authorize: penurunan kapasitas bersamaan
        # tidak terbaca basi. Worker tetap otoritatif (keadaan bisa
        # berubah antara antre dan eksekusi).
        locked = await db.scalar(select(PonPort).where(
            PonPort.id == target.id).with_for_update()
            .execution_options(populate_existing=True))
        if locked is not None:
            target = locked
        target_olt = await db.scalar(select(Olt).where(
            Olt.id == target.olt_id).execution_options(populate_existing=True))
        capacity = pon_capacity(target, target_olt)\
            if target_olt is not None else (target.max_onus or 0)
        if await _pon_index_full(db, target.id, capacity,
                                 exclude_onu_id=onu.id):
            raise _pon_full_error(target, capacity)
    elif job_type == "resync_onu"\
            and getattr(onu, "onu_index", None) is None:
        # Baris ber-index kosong (authorize gagal) yang di-resync
        # masuk jalur pick worker yang sama dengan authorize: PON
        # penuh pasti menggagalkannya lagi sesudah 202 (putaran 181).
        # Bulk meneruskan putusan berkelompok pon_full (putaran
        # 264 E): PON yang tidak ada di peta berarti tidak penuh
        # atau baris PON/OLT hilang, dua-duanya lolos seperti
        # _reject_if_pon_full. Jalur satuan (pon_full None)
        # mempertahankan probe per ONU lama.
        if pon_full is not None:
            verdict = pon_full.get(getattr(onu, "pon_port_id", None))
            if verdict is not None:
                slot, port, capacity = verdict
                raise _pon_full_error(
                    SimpleNamespace(slot=slot, port=port), capacity)
        else:
            await _reject_if_pon_full(db, onu)

def _profile_snapshot(profile: SpeedProfile):
    """Potret polos SpeedProfile untuk validasi bulk (lepas sesi)."""
    from types import SimpleNamespace

    return SimpleNamespace(
        id=profile.id, is_active=profile.is_active,
        direction=profile.direction,
        device_profile_id=profile.device_profile_id, olt_id=profile.olt_id)


def _vlan_snapshot(vlan: Vlan):
    """Potret polos Vlan untuk validasi bulk (lepas sesi)."""
    from types import SimpleNamespace

    return SimpleNamespace(
        id=vlan.id, is_active=vlan.is_active, olt_id=vlan.olt_id,
        type=vlan.type, vlan_id=vlan.vlan_id,
        uplink_ports=getattr(vlan, "uplink_ports", None))


async def _egress_provers(db: AsyncSession, vlan, olt_ids) -> dict[int, set[int]]:
    """{olt_id: {onu_id pembukti egress VLAN}} untuk bulk set_onu_vlan.

    Satu pernyataan window untuk semua OLT tujuan (putaran 93 E):
    bentuk sebelumnya menembak satu query LIMIT 2 per OLT, jadi
    jumlah statement tumbuh mengikuti jumlah OLT tujuan bulk.
    row_number per partisi OLT membatasi dua pembukti per OLT dalam
    statement yang sama. Pembukti adalah ONU aktif di OLT itu yang
    vlan_id utamanya VLAN ini ATAU daftar service VLAN-nya memuat
    nomor VLAN ini, persis gabungan dua query require_vlan_egress.
    Dua pembukti cukup untuk menilai pengecualian diri: dua
    pembukti berarti setiap item punya pembukti lain; satu
    pembukti berarti hanya item itu sendiri yang tidak lolos; nol
    berarti tidak ada yang lolos. Urutan id membuat dua pembukti
    yang dipilih deterministik (bentuk lama LIMIT 2 tanpa urutan
    memilih baris sembarang, cukup untuk penilaian yang sama)."""
    ids = sorted({int(i) for i in olt_ids})
    if not ids:
        return {}
    ranked = (
        select(Onu.olt_id, Onu.id,
               func.row_number().over(
                   partition_by=Onu.olt_id, order_by=Onu.id).label("rn"))
        .where(Onu.olt_id.in_(ids), Onu.deleted_at.is_(None),
               or_(Onu.vlan_id == vlan.id,
                   Onu.service_vlan_ids.contains([vlan.vlan_id])))
        .subquery())
    stmt = select(ranked.c.olt_id, ranked.c.id).where(ranked.c.rn <= 2)
    provers: dict[int, set[int]] = {}
    for olt_id, onu_id in await db.execute(stmt):
        provers.setdefault(int(olt_id), set()).add(int(onu_id))
    return provers


async def enqueue_onu_job(db: AsyncSession, serial: str, job_type: str, user: User,
                          payload: dict | None = None) -> int:
    # Cakupan dulu: serial di luar scope menjawab 404, bukan 501 yang
    # membocorkan keberadaan job_type (R10-3). Resolusi ramping satu
    # query: baris detail sembilan join tidak dibutuhkan gerbang ini.
    targets, ambiguous = await _resolve_enqueue_targets(db, [serial], user)
    onu = _enqueue_target_or_raise(targets, ambiguous, serial)
    return await _enqueue_for_onu(db, onu, job_type, user, payload)


async def enqueue_onu_job_by_id(db: AsyncSession, onu_id: int, job_type: str,
                                user: User,
                                payload: dict | None = None) -> int:
    """Enqueue berkunci id untuk aksi per-id (putaran 157).

    Serial aktif yang sama di dua OLT dalam satu scope sah (unik
    serial hanya per-OLT): resolusi ulang per serial menolaknya
    422 ambigu, padahal pemanggil per-id sudah menunjuk barisnya
    persis. Jalur ini menyelesaikan baris ter-scope per id dan
    mengantre untuk baris itu; endpoint per-serial tetap 422.
    """
    found = await onu_repo.get_scoped_onu_with_pon(
        db, payload_id(onu_id, "onu_id"), scope_olt_ids(user))
    if found is None:
        raise NotFoundError(f"ONU {onu_id} not found")
    onu, _pon = found
    return await _enqueue_for_onu(db, onu, job_type, user, payload)


async def _enqueue_for_onu(db: AsyncSession, onu, job_type: str, user: User,
                           payload: dict | None = None) -> int:
    # Allowlist tipe job pintu ini (putaran 160): scope sudah
    # terselesaikan pemanggil (serial/id), jadi tipe asing
    # dijawab 422 di sini tanpa membocorkan keberadaan ONU.
    if not isinstance(job_type, str) or job_type not in ONU_JOB_TYPES:
        raise ValidationAppError(
            f"Unknown ONU job type: {short_repr(job_type)}")
    # Gerbang peran service cermin router (MANAGERS: delete ONU,
    # restore factory) dan MANAGER_KINDS jalur aksi langsung
    # (delete/restore-factory/move): router DELETE dan
    # restore-factory menahan peran user di API, tetapi service
    # adalah gerbang terakhir — pemanggil non-router berperan user
    # sebelumnya bisa mengantre delete_onu/move_onu sungguhan lewat
    # fungsi ini. Sesudah resolusi scope supaya serial luar scope
    # tetap 404, bukan 403 yang membocorkan keberadaannya.
    if job_type in ("delete_onu", "restore_factory", "move_onu"):
        require_manager(user)
    if job_type == "restore_factory":
        # Sintaks belum terbukti: 501 sebelum job dibuat, bukan sesudah
        # antre (D10). Driver tetap menolak sebagai penjaga terakhir.
        raise NotSupportedError(
            "Factory restore is not proven on a test device yet; "
            "command evidence from a test device is required")
    # refresh_onu_detail baca-saja ke perangkat: ALLOW_WRITE_COMMANDS
    # mati tidak boleh menolak diagnostik (handler-nya pun tidak
    # lewat ensure_writes_allowed).
    if job_type != "refresh_onu_detail":
        ensure_writes_allowed()
    _require_olt_state(await _olt_states(db, {onu.olt_id}), onu.olt_id)
    # Resync adalah perbaikan untuk config yang gagal/hilang, jadi ia justru harus
    # boleh jalan saat config_state == "failed" — termasuk kasus PON penuh, di mana
    # onu_index masih None dan worker authorize akan memilih index baru. Yang
    # tetap diblokir: belum pernah di-provision (initial) dan sedang
    # "configuring" (authorize sedang berjalan, resync akan balapan dengannya).
    # Delete adalah jalan keluar untuk baris buntu (failed/configuring): diizinkan
    # kecuali authorize sedang berjalan, supaya tidak balapan dengan job itu.
    # Replace punya cabang sendiri di _check_onu_job_gate (boleh dari failed).
    await _check_onu_job_gate(db, onu, job_type)
    await _validate_job_payload(db, onu, job_type, payload)
    job = await job_service.enqueue(db, job_type, olt_id=onu.olt_id, onu_id=onu.id,
                                    payload=payload, created_by=user.id)
    await db.commit()
    return job.id

async def _master_olt_visible(db: AsyncSession, user: User,
                              olt_id: int | None) -> bool:
    """Master per-OLT (speed profile/VLAN) terlihat pemanggil?

    Visibilitas yang sama dengan daftar master (_global_or_scoped):
    baris global (olt_id kosong) terlihat semua; baris per-OLT
    hanya bila OLT-nya belum soft-delete dan berada dalam scope
    pemanggil. Di luar itu master menjawab tidak ditemukan, sama
    seperti jalur satuan _validate_job_payload yang menilai
    profile/VLAN milik OLT lain sebagai NotFound sebelum memeriksa
    arah/tipe/device_profile_id-nya."""
    if olt_id is None:
        return True
    stmt = scoped(
        select(Olt.id).where(Olt.id == olt_id, Olt.deleted_at.is_(None)),
        Olt.id, scope_olt_ids(user))
    return await db.scalar(stmt) is not None


async def enqueue_bulk(db: AsyncSession, serials: list[str], job_type: str, user: User,
                       payload: dict | None = None) -> list[dict]:
    """Bulk action tabel Configured: satu job per ONU (PRD 3.4.5).

    Tidak atomik lintas ONU dengan sengaja — satu ONU bermasalah tidak boleh membatalkan
    sisanya. Hasil per-serial dikembalikan supaya UI bisa menampilkan yang gagal,
    tanpa optimistic update (AGENTS.md).
    """
    # Allowlist aksi massal cermin skema BulkActionBody
    # (BULK_ACTIONS satu definisi): tipe di luarnya sebelumnya
    # dinilai per item dan menjawab 202 berisi galat identik,
    # menyamarkan kesalahan bentuk permintaan (putaran 160).
    if not isinstance(job_type, str) or job_type not in BULK_ACTIONS:
        raise ValidationAppError(
            f"Unknown bulk action: {short_repr(job_type)}")
    ensure_writes_allowed()
    # Wadah serial wajib daftar (putaran 193): string tunggal dari
    # pemanggil non-router sebelumnya lolos len() lalu diiterasi
    # per karakter menjadi serial satu huruf, dan wadah lain
    # (dict/int) meledak TypeError di len()/iterasi. Cermin gerbang
    # batch histori trafik; pesan kosong/maksimal tidak berubah.
    if not isinstance(serials, (list, tuple)):
        raise ValidationAppError("Serial number list must be a list")
    if not serials:
        raise ValidationAppError("No ONU selected")
    if len(serials) > BULK_MAX:
        raise ValidationAppError(f"Maximum {BULK_MAX} ONUs per bulk action")
    # Validasi payload yang tidak bergantung ONU mana pun gagal cepat
    # sebagai 422 satu permintaan, sama seperti enqueue satuan:
    # sebelumnya payload global yang salah (set_state tanpa enabled,
    # apply_speed_profile tanpa profile, set_onu_vlan tanpa vlan_id,
    # alasan hapus tidak sah) menjawab 202 dengan galat identik di
    # semua item, menyamarkan kesalahan bentuk permintaan sebagai
    # kegagalan per ONU. Validasi per-OLT/per-ONU (profile milik OLT
    # lain, VLAN sama, config_state) tetap per item di bawah.
    payload = payload or {}
    if not isinstance(payload, dict) or any(
            not isinstance(k, str) for k in payload):
        raise ValidationAppError("Job payload must be an object")
    foreign = sorted(set(payload) - _JOB_PAYLOAD_FIELDS.get(
        job_type, frozenset()))
    if foreign:
        raise ValidationAppError(
            f"Payload field not relevant for job {job_type}: "
            f"{short_names(foreign)}")
    if job_type == "set_state" and not isinstance(payload.get("enabled"), bool):
        raise ValidationAppError("set_state requires the enabled field (true/false)")
    if job_type == "apply_speed_profile" and not payload.get("download_speed_profile_id")\
            and not payload.get("upload_speed_profile_id"):
        raise ValidationAppError("Select at least one profile (download/upload)")
    if job_type == "set_onu_vlan" and payload.get("vlan_id") is None:
        raise ValidationAppError("set_onu_vlan requires vlan_id")
    # Keberadaan global profile/VLAN gagal cepat satu permintaan
    # (D9): profile tidak ada/nonaktif/arah salah/belum di-push dan
    # VLAN tidak ada/nonaktif akan gagal identik di semua item.
    # Kecocokan per OLT tetap per item di loop.
    profiles: dict | None = None
    if job_type == "apply_speed_profile":
        profiles = {}
        for key, direction in (("download_speed_profile_id", "download"),
                               ("upload_speed_profile_id", "upload")):
            raw_pid = payload.get(key)
            if raw_pid is None:
                continue
            # Gerbang payload_id yang sama dengan _validate_job_payload
            # (putaran 82): id asing ditolak 422 sebelum db.get di sini
            # maupun per item di loop.
            pid = payload_id(raw_pid, key)
            profile = await db.get(SpeedProfile, pid)
            # Visibilitas scope dinilai SEBELUM arah/device_profile:
            # bentuk lama memeriksa arah dan status push atas baris
            # db.get tanpa scope, jadi profil milik OLT tenant lain
            # menjawab 422 berisi arah/status push-nya — oracle
            # keberadaan + metadata profil di luar scope, padahal
            # jalur satuan menjawab 404 untuk profil OLT lain
            # (AGENTS.md: di luar cakupan = 404).
            if profile is None or profile.is_active is False or not (
                    await _master_olt_visible(db, user, profile.olt_id)):
                raise NotFoundError(f"Speed profile {pid} not found")
            if profile.direction != direction:
                raise ValidationAppError(
                    f"Speed profile {pid} direction is {profile.direction}, not {direction}")
            if not profile.device_profile_id:
                raise ValidationAppError(
                    f"Speed profile {pid} has not been pushed to the OLT (no device_profile_id)")
            profiles[key] = _profile_snapshot(profile)
    vlan = None
    if job_type == "set_onu_vlan":
        vlan_id = payload_id(payload["vlan_id"], "vlan_id")
        vlan_row = await db.get(Vlan, vlan_id)
        # Sama seperti profil di atas: VLAN per-OLT di luar scope
        # menjawab 404 sebelum penolakan VLAN management
        # membocorkan tipe VLAN tenant lain.
        if vlan_row is None or vlan_row.is_active is False or not (
                await _master_olt_visible(db, user, vlan_row.olt_id)):
            raise NotFoundError(f"VLAN {vlan_id} not found")
        _reject_management_vlan(vlan_row)
        vlan = _vlan_snapshot(vlan_row)
    if job_type == "delete_onu":
        _validate_delete_reason(payload)
        # Cermin gerbang peran router bulk (delete massal butuh
        # manager, sama seperti DELETE satuan): service adalah
        # gerbang terakhir bagi pemanggil non-router (lihat
        # enqueue_onu_job). Sesudah validasi bentuk payload:
        # urutan yang sama dengan API (422 skema/alasan sebelum
        # 403 peran), jadi alasan hapus yang salah tetap 422.
        require_manager(user)
    results: list[dict] = []
    # Normalisasi serial SEBELUM banding dan dedup: "zteg..." dan " ZTEG... "
    # adalah ONU yang sama; tanpa ini bulk bisa mengantre job ganda untuk satu
    # ONU yang sama dengan ejaan berbeda.
    # Gerbang per item yang sama dengan _resolve_enqueue_targets
    # (putaran 193): normalize_serial polos meledak AttributeError
    # pada item bukan-teks dan meneruskan karakter kontrol ke
    # query resolusi (500), sedangkan item kosong/spasi saja
    # menjadi galat per item "ONU  tidak ditemukan" yang
    # menyamarkan kesalahan bentuk permintaan. Item bentuk-rusak
    # gagal cepat 422 satu permintaan seperti payload global di
    # atas; serial sah yang tidak ditemukan tetap galat per item.
    canonicals: list[str] = []
    for serial in serials:
        canonical = require_serial(serial)
        if not canonical:
            raise ValidationAppError("Serial Number must not be empty")
        canonicals.append(canonical)
    ordered = list(dict.fromkeys(canonicals))  # dedupe, urutan tetap
    # Semua bacaan gerbang diselesaikan SEBELUM loop sebagai nilai
    # polos lepas sesi (target per serial, keadaan OLT, himpunan job
    # authorize aktif, pembukti egress): satu query per kelompok,
    # bukan per item. Loop sesudahnya hanya menilai nilai polos itu
    # dan menembak enqueue pusat, jadi rollback+expunge sesudah item
    # konflik tidak lagi mengedaluarsakan objek User/ONU item
    # berikutnya. Bentuk lama membaca baris detail sembilan join +
    # entitas Olt penuh per item, dan satu konflik enqueue (job aktif
    # sudah ada) meracuni sisa bulk menjadi "Gagal tak terduga"
    # (DetachedInstanceError pada scope_olt_ids(user) sesudah
    # expunge_all), padahal item-item itu sah (putaran 54).
    user_id = user.id
    targets, ambiguous = await _resolve_enqueue_targets(db, ordered, user)
    olt_states = await _olt_states(db, {t.olt_id for t in targets.values()})
    authorize_active: set[int] = set()
    if job_type == "delete_onu":
        configuring = [t.id for t in targets.values()
                       if t.config_state == "configuring"]
        if configuring:
            authorize_active = await job_repo.active_onu_ids(
                db, configuring, "authorize_onu")
    egress_provers: dict | None = None
    if job_type == "set_onu_vlan" and vlan is not None\
            and vlan.olt_id is not None and not vlan.uplink_ports:
        egress_provers = await _egress_provers(
            db, vlan, {t.olt_id for t in targets.values()})
    # Putusan PON penuh resync berkelompok (putaran 264 E):
    # satu statement untuk semua PON target ber-index kosong,
    # bukan satu count per item atas PON yang sama. Dict kosong
    # (bukan None) diteruskan supaya cabang resync menilai dari
    # peta ini dan tidak jatuh ke probe per item.
    pon_full: dict | None = None
    if job_type == "resync_onu":
        pon_full = await _pon_full_verdicts(
            db, {t.pon_port_id for t in targets.values()
                 if t.onu_index is None})
    for serial in ordered:
        try:
            onu = _enqueue_target_or_raise(targets, ambiguous, serial)
            _require_olt_state(olt_states, onu.olt_id)
            # Gate sama dengan enqueue satuan (definisi bersama, DRY).
            _check_onu_job_gate_values(
                config_state=onu.config_state, onu_index=onu.onu_index,
                authorize_active=onu.id in authorize_active,
                job_type=job_type)
            await _validate_job_payload(
                db, onu, job_type, payload, profiles=profiles, vlan=vlan,
                egress_provers=egress_provers, pon_full=pon_full)
        except AppError as exc:
            # Gagal validasi = belum ada tulisan apa pun, jadi TIDAK perlu rollback.
            results.append({"serial_number": serial, "job_id": None, "error": exc.message})
            continue
        except Exception:
            # Galat tak terduga pada satu serial (mis. IntegrityError FK
            # karena ONU/OLT terhapus dalam balapan) tidak boleh
            # membatalkan kontrak hasil-per-serial: serial sebelumnya
            # sudah ter-commit, dan 500 tanpa daftar hasil membuat
            # operator mengirim ulang seluruh bulk tanpa tahu mana yang
            # sudah antre. Catat sebagai gagal per item dan lanjut.
            logger.exception("bulk %s gagal tak terduga untuk serial %s",
                             job_type, serial)
            await db.rollback()
            db.expunge_all()
            results.append({"serial_number": serial, "job_id": None,
                            "error": "Unexpected failure, try again"})
            continue
        try:
            job = await job_service.enqueue(db, job_type, olt_id=onu.olt_id, onu_id=onu.id,
                                            payload=payload, created_by=user_id)
            await db.commit()
            results.append({"serial_number": serial, "job_id": job.id, "error": None})
        except AppError as exc:
            await db.rollback()
            db.expunge_all()  # buang objek kedaluwarsa supaya serial berikutnya tetap bisa dibaca
            results.append({"serial_number": serial, "job_id": None, "error": exc.message})
        except Exception:
            logger.exception("bulk %s enqueue gagal tak terduga untuk serial %s",
                             job_type, serial)
            await db.rollback()
            db.expunge_all()
            results.append({"serial_number": serial, "job_id": None,
                            "error": "Unexpected failure, try again"})
    return results

CSV_COLUMNS = [
    ("serial_number", "Serial Number"), ("name", "Name"), ("customer_id", "Customer ID"),
    ("customer_name", "Customer"), ("olt_name", "OLT"), ("pon", "PON"),
    ("onu_index", "ONU ID"), ("onu_type", "Type"), ("status", "Status"),
    ("admin_state", "Admin"), ("rx_power_dbm", "RX ONU (dBm)"),
    ("olt_rx_power_dbm", "RX OLT (dBm)"), ("signal", "Signal"),
    ("download_profile_name", "Download Package"), ("upload_profile_name", "Upload Package"),
    ("vlan_number", "VLAN"), ("zone_name", "Zone"),
    ("splitter_name", "Splitter"), ("last_seen_at", "Last Online"),
    ("last_down_reason", "Down Reason"),
]

_CSV_NUMBER = re.compile(r"^[+-]?\d+([.,]\d+)?$")


def _csv_safe(cell: str) -> str:
    """Netralkan injeksi formula spreadsheet: sel yang diawali =, +, -, @
    dijalankan sebagai formula oleh Excel/Sheets. Excel/Sheets membuang
    spasi, tab, dan CR di awal sel sebelum menilai isinya, jadi deteksi
    wajib melewati karakter-karakter itu juga: sel " =cmd|..." lolos
    dari deteksi lama yang hanya melewati tab/CR lalu tetap dieksekusi
    sebagai formula saat berkas dibuka (putaran 46). Newline, vertical
    tab, dan form feed di awal sel (sel dikutip CSV bisa memuatnya dari
    teks bebas operator) juga whitespace yang dibuang penilai formula,
    jadi ketiganya ikut dilewati deteksi (putaran 97). Nama pelanggan
    dan alamat adalah teks bebas operator, jadi sel semacam itu diberi
    awalan apostrof supaya tampil sebagai teks. Angka polos (mis. Rx
    -22,8) bukan formula dan tidak diubah."""
    stripped = cell.lstrip(" \t\r\n\v\f")
    if stripped[:1] in ("=", "+", "-", "@") and not _CSV_NUMBER.match(stripped):
        return "'" + cell
    return cell


_CSV_WIB = ZoneInfo("Asia/Jakarta")


def _csv_cell(value) -> str:
    """Satu nilai sel CSV sebagai teks.

    Datetime ditulis ISO 8601 pada zone Asia/Jakarta (jam yang sama
    dengan yang dilihat operator di UI), bukan str() mentah UTC
    ber-mikrodetik: berkas ekspor harus terbaca sama dengan layar
    (paritas F11), dan offset +07:00 eksplisit membuatnya tetap tak
    ambigu untuk pembaca mesin. Datetime naive (tidak ada di jalur
    ini: kolom DB timestamptz) ditulis apa adanya tanpa zone."""
    if value is None:
        return ""
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            value = value.astimezone(_CSV_WIB)
        return value.isoformat(timespec="seconds")
    return str(value)


def csv_rows(rows: list[OnuRow], *, include_header: bool = True) -> Iterator[list[str]]:
    """Baris CSV export (header dulu bila include_header). Kolom 'Signal' pakai
    rx_bucket() — satu definisi bucket untuk seluruh aplikasi (DECISIONS.md),
    jangan bandingkan dBm di sini. Nilai diambil per kolom CSV saja, bukan
    model_dump() seluruh OnuRow per baris."""
    if include_header:
        yield [label for _, label in CSV_COLUMNS]
    for row in rows:
        values = {key: getattr(row, key, None) for key, _ in CSV_COLUMNS
                  if key not in ("pon", "signal")}
        values["pon"] = f"{row.slot}/{row.port}"
        values["signal"] = rx_bucket(row.rx_power_dbm)
        yield [_csv_safe(_csv_cell(values[key])) for key, _ in CSV_COLUMNS]


def _csv_rx_cell(value) -> str:
    """Sel Rx CSV: nilai sah sebagai float polos, selain itu kosong.

    Jalur lama melewati validator OnuRow (valid_rx_dbm lalu koersi
    pydantic Decimal menjadi float) sehingga Decimal('-22.80')
    tertulis '-22.8' dan artefak >= 0 / NaN menjadi kosong. Sel ini
    menerapkan dua langkah yang sama tanpa membangun model per
    baris: valid_rx_dbm (satu definisi) lalu float()."""
    rx = valid_rx_dbm(value)
    return _csv_cell(float(rx) if rx is not None else None)


def _clean_profile_cached(name, cache: dict):
    """clean_profile_name dengan memo per potong ekspor: nama profil
    yang sama berulang di ribuan baris satu ekspor, pembersihannya
    (regex) cukup dihitung sekali per nama berbeda. Hasilnya persis
    clean_profile_name; cache hanya hidup selama satu potong."""
    if name not in cache:
        cache[name] = clean_profile_name(name)
    return cache[name]


def _csv_cells_from_export_row(row, profile_cache: dict | None = None) -> list[str]:
    """Sel CSV satu baris ekspor repo (urutan _export_rows_stmt).

    Transformasinya persis jalur lama OnuRow + csv_rows: nama
    zone/splitter master dulu lalu token description device
    (aturan _row), nama profil dibersihkan clean_profile_name, Rx
    lewat _csv_rx_cell, Signal rx_bucket atas nilai mentah, sel
    formula dinetralkan _csv_safe. Urutan sel mengikuti
    CSV_COLUMNS, bukan urutan tuple repo (customer_id sebelum
    customer_name di berkas)."""
    (serial, name, customer_id, customer_name, olt_name, slot, port,
     onu_index, onu_type, status, admin_state, rx, olt_rx,
     download_name, upload_name, vlan_number, zone_name,
     splitter_name, last_seen_at, last_down_reason,
     description) = row
    if zone_name is None or splitter_name is None:
        fallback_zone, fallback_splitter = parse_zone_splitter(description)
        zone_name = zone_name or fallback_zone
        splitter_name = splitter_name or fallback_splitter
    values = {
        "serial_number": serial, "name": name,
        "customer_id": customer_id, "customer_name": customer_name,
        "olt_name": olt_name, "pon": f"{slot}/{port}",
        "onu_index": onu_index, "onu_type": onu_type,
        "status": status, "admin_state": admin_state,
        "download_profile_name": _clean_profile_cached(
            download_name, profile_cache if profile_cache is not None else {}),
        "upload_profile_name": _clean_profile_cached(
            upload_name, profile_cache if profile_cache is not None else {}),
        "vlan_number": vlan_number, "zone_name": zone_name,
        "splitter_name": splitter_name,
        "last_seen_at": last_seen_at,
        "last_down_reason": last_down_reason,
    }
    cells = []
    for key, _label in CSV_COLUMNS:
        if key == "rx_power_dbm":
            cells.append(_csv_safe(_csv_rx_cell(rx)))
        elif key == "olt_rx_power_dbm":
            cells.append(_csv_safe(_csv_rx_cell(olt_rx)))
        elif key == "signal":
            cells.append(_csv_safe(rx_bucket(rx)))
        else:
            cells.append(_csv_safe(_csv_cell(values[key])))
    return cells


def csv_chunk_bytes_from_export(rows, *, include_header: bool,
                                bom: bool) -> bytes:
    """Satu potong CSV dari baris ekspor repo, tanpa OnuRow per baris.

    Byte-nya identik dengan csv_chunk_bytes atas OnuRow baris yang
    sama (dipaku tes putaran 114): header, BOM, terminator, dan
    urutan sel sama; yang dibuang hanya hidrasi entitas dan
    validasi model 50.000 baris pada jalur ekspor HTTP."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\r\n")
    if include_header:
        writer.writerow([label for _, label in CSV_COLUMNS])
    profile_cache: dict = {}
    writer.writerows(
        _csv_cells_from_export_row(r, profile_cache) for r in rows)
    return buffer.getvalue().encode("utf-8-sig" if bom else "utf-8")


def csv_chunk_bytes(rows: list[OnuRow], *, include_header: bool,
                    bom: bool) -> bytes:
    """Satu potong CSV (satu partisi baris) sebagai bytes.

    BOM UTF-8 hanya pada potong pertama supaya Excel di Windows tidak
    merusak karakter non-ASCII; potong berikutnya utf-8 polos.
    Gabungan semua potong identik byte-per-byte dengan csv_bytes()
    atas seluruh baris: encoding utf-8 menyambung per codepoint dan
    potong selalu berakhir di batas baris utuh."""
    buffer = io.StringIO()
    csv.writer(buffer, lineterminator="\r\n").writerows(
        csv_rows(rows, include_header=include_header))
    return buffer.getvalue().encode("utf-8-sig" if bom else "utf-8")


def csv_bytes(rows: list[OnuRow]) -> bytes:
    """Seluruh CSV dalam satu bytes (jalur kecil/tes). Ekspor HTTP
    memakai open_csv_export() yang mengambil semua partisi dulu."""
    return csv_chunk_bytes(rows, include_header=True, bom=True)


#: Baris per partisi ekspor CSV: puncak memori ekspor sebesar satu
#: partisi OnuRow + satu potong bytes, bukan 50.000 baris tiga salinan.
CSV_CHUNK_ROWS = 1000


@dataclass
class CsvExport:
    """Ekspor CSV terbuka: total hasil filter (untuk header respons)
    + aliran potong bytes yang siap di-StreamingResponse. Bytes
    sudah diambil penuh dari DB sebelum respons dibuka (putaran
    124), jadi aliran ini tidak lagi menahan koneksi/snapshot."""

    total: int
    chunks: AsyncIterator[bytes]


async def open_csv_export(db: AsyncSession, user: User, *, q: str | None,
                          pon_port_id: int | None, state: str | None,
                          sort: str, signal: list[str] | None = None,
                          status: list[str] | None = None,
                          olt_ids: list[int] | None = None,
                          vlan_ids: list[str] | None = None,
                          zone_ids: list[str] | None = None,
                          splitter_ids: list[str] | None = None,
                          download_speed_profile_ids: list[str] | None = None,
                          upload_speed_profile_ids: list[str] | None = None,
                          onu_types: list[str] | None = None,
                          config_methods: list[str] | None = None,
                          tr069_profile_ids: list[str] | None = None,
                          wan_modes: list[str] | None = None,
                          onu_modes: list[str] | None = None,
                          admin_states: list[str] | None = None,
                          pon_port_ids: list[int] | None = None,
                          mgmt_ip: list[str] | None = None,
                          wan_remote: list[str] | None = None) -> CsvExport:
    """Buka ekspor CSV mengikuti filter Configured.

    Semua partisi diambil dan diserialisasi SEBELUM respons
    dibuka (putaran 124): bentuk lama mengalirkan partisi dari
    cursor server selama klien download, jadi satu koneksi pool
    + snapshot transaksi tertahan sepanjang download — klien
    lambat/berhenti menahan horizon vacuum tabel onus yang
    churn-nya jutaan update, dan kegagalan DB di tengah stream
    menghasilkan berkas CSV terpotong yang tampak selesai.
    Ambil-dulu menukar itu dengan memori sebesar berkasnya
    (terikat CSV_MAX baris) dan kegagalan ambil menjawab galat
    sebelum satu byte terkirim. Total (CTE total statement
    yang sama) tetap terbaca dari partisi pertama untuk header
    X-Total-Count/X-Truncated router."""
    filters = _validate_search_filters(
        sort=sort, signal=signal, q=q, pon_port_id=pon_port_id, state=state,
        status=status, olt_ids=olt_ids, vlan_ids=vlan_ids,
        zone_ids=zone_ids, splitter_ids=splitter_ids,
        download_speed_profile_ids=download_speed_profile_ids,
        upload_speed_profile_ids=upload_speed_profile_ids,
        onu_types=onu_types, config_methods=config_methods,
        tr069_profile_ids=tr069_profile_ids, wan_modes=wan_modes,
        onu_modes=onu_modes, admin_states=admin_states,
        pon_port_ids=pon_port_ids, mgmt_ip=mgmt_ip,
        wan_remote=wan_remote)
    # Filter OLT/PON hantu ditolak sebelum stream dibuka: ekspor
    # kosong bertanda X-Truncated false atas filter yang salah
    # terbaca berkas lengkap yang memang tidak berisi apa-apa.
    await _validate_filter_existence(
        db, user, filters, olt_ids=filters["olt_ids"],
        pon_port_id=filters["pon_port_id"])
    stream = onu_repo.search_export(
        db, scope_olt_ids(user), sort=sort, limit=CSV_MAX,
        chunk_size=CSV_CHUNK_ROWS, filters=filters)
    parts: list[bytes] = []
    total = 0
    try:
        async for rows, part_total in stream:
            if not parts:
                total = part_total
                parts.append(csv_chunk_bytes_from_export(
                    rows, include_header=True, bom=True))
            else:
                parts.append(csv_chunk_bytes_from_export(
                    rows, include_header=False, bom=False))
    finally:
        await stream.aclose()
    if not parts:
        parts.append(csv_chunk_bytes_from_export(
            [], include_header=True, bom=True))

    async def _chunks() -> AsyncIterator[bytes]:
        for part in parts:
            yield part

    return CsvExport(total=total, chunks=_chunks())

def ensure_writes_allowed() -> None:
    if not settings.allow_write_commands:
        raise ForbiddenError("ALLOW_WRITE_COMMANDS=false: write commands to the OLT are disabled")

async def _load(db: AsyncSession, job: Job) -> tuple[Onu, PonPort]:
    onu = await db.get(Onu, job.onu_id) if job.onu_id else None
    if onu is None or onu.deleted_at is not None:
        raise NotFoundError(f"ONU {job.onu_id} not found")
    pon = await db.get(PonPort, onu.pon_port_id)
    if pon is None:
        # Deterministik, bukan AttributeError di pemanggil lalu retry 3x:
        # PON port baris ONU ini hilang dari DB.
        raise NotFoundError(f"PON port {onu.pon_port_id} for ONU {onu.id} not found")
    return onu, pon


async def _load_positioned(db: AsyncSession, job: Job) -> tuple[Onu, PonPort]:
    """_load + wajib punya posisi di device (K6).

    Handler berposisi yang memakai onu_index kosong mengirim perintah
    `:None` ke device dan gagal permanen dengan log tak masuk akal.
    Index kosong = gagal deterministik sebelum CLI. Authorize/resync/
    delete/replace tidak memakai varian ini: authorize memilih index,
    delete menghapus baris DB saja, replace melewati delete."""
    onu, pon = await _load(db, job)
    if onu.onu_index is None:
        raise ValidationAppError(
            f"ONU {onu.serial_number} has no ONU ID on the device yet")
    return onu, pon


def _position_identity(onu: Onu) -> tuple:
    """Identitas posisi yang dibaca jalur baca berbasis posisi."""
    return (onu.pon_port_id, onu.onu_index, onu.serial_number)


async def _identity_unchanged(db: AsyncSession, onu: Onu, identity: tuple) -> bool:
    """Baca ulang baris sesudah CLI: identitas posisi masih sama?

    Job baca dan job move/replace untuk ONU yang sama boleh berjalan
    bersamaan (indeks anti-numpuk hanya per job_type). Hasil baca di
    posisi lama tidak boleh ditulis ke baris yang sudah berpindah
    posisi atau berganti serial di tengah CLI; laporan bacaannya
    tetap dikembalikan pemanggil, hanya tulis DB yang dilewati.
    """
    fresh = await db.scalar(select(Onu).where(
        Onu.id == onu.id, Onu.deleted_at.is_(None))
        .execution_options(populate_existing=True))
    if fresh is None:
        return False
    return _position_identity(fresh) == identity


def _position_serial_verdict(device_serial: str | None, onu: Onu) -> str:
    """Putusan identitas serial hasil baca berbasis posisi (putaran 104 D1).

    ONU fisik bisa diganti di posisi yang sama sebelum inventaris
    menyadarinya: tanpa verifikasi ini, refresh detail menulis
    Rx/versi/jarak ONU pengganti ke baris lama dan diagnostik
    running mengadopsi VLAN/PPPoE pengganti ke baris lama.
    "mismatch" gagal jujur tanpa output dan tanpa tulis DB —
    output running-config ONU lain memuat kredensial pelanggan
    lain. "unverified" menahan tulis DB seperti sinkron optik,
    laporan tetap dikembalikan. "legacy"/"ok" berjalan seperti
    sebelumnya. Satu definisi untuk refresh detail dan diagnostik.
    """
    verdict = serial_verdict(device_serial, onu.serial_number)
    if verdict == "mismatch":
        raise DriverError(
            "The ONU serial at this position differs from the stored data; "
            "run an inventory sync to update the position")
    return verdict


async def _require_position_serial(driver: OltDriver, pon: PonPort, onu: Onu,
                                   *, allow_absent: bool = False) -> str:
    """Gerbang serial posisi sebelum perintah tulis pertama (107 D1).

    Jalur tulis berbasis posisi (delete, reboot, set_state, modify,
    set_vlan, restore, aksi ONU, TR-069 push) sebelumnya hanya
    memastikan baris DB dan onu_index ada: ONU fisik yang diganti di
    posisi yang sama sebelum inventaris menyadarinya membuat perintah
    untuk baris lama mengenai ONU pengganti. "mismatch" dan
    "unverified" gagal jujur sebelum tulis; "absent" hanya sah untuk
    hapus idempoten (allow_absent). "legacy" (driver tanpa
    verifikasi) berjalan seperti sebelumnya.
    """
    verify = getattr(driver, "verify_onu_serial", None)
    verdict = await verify(
        pon.slot, pon.port, onu.onu_index, onu.serial_number or "")\
        if verify is not None else "legacy"
    if verdict == "mismatch":
        raise DriverError(
            "The ONU serial at this position differs from the stored data; "
            "run an inventory sync to update the position")
    if verdict == "unverified":
        raise DriverError(
            "The ONU serial at this position could not be read from the device; "
            "write commands are held until the position is verified")
    if verdict == "absent" and not allow_absent:
        raise DriverError(
            "No ONU found at this position on the device; "
            "run an inventory sync to update the position")
    if verdict not in ("ok", "absent", "legacy"):
        # Putusan di luar kontrak driver (ok/absent/mismatch/
        # unverified/legacy) adalah keadaan tidak diketahui:
        # gerbang tulis tidak boleh meloloskannya seolah "ok"
        # (putaran 239 D2).
        raise DriverError(
            "The ONU serial at this position could not be read from the device; "
            "write commands are held until the position is verified")
    return verdict

async def _record(db: AsyncSession, job: Job, onu: Onu, action: str, result: DriverResult) -> None:
    """Log the raw exchange and commit it before raising, so a rejected command is still
    in activity_logs after the worker rolls back.
    """
    if not result.success and not await job_repo.claim_owned(
            db, job.id, getattr(job, "started_at", None)):
        # Klaim sudah berpindah (zombie kehilangan heartbeat,
        # klaim pengganti sudah jalan/selesai): commit biasa di
        # bawah akan menimpa config_state hasil klaim pengganti
        # dan ikut meng-commit mutasi pending eksekusi basi ini
        # (putaran 269 C2). Buang mutasi pending, simpan hanya
        # log pertukaran perangkat yang memang terjadi, lalu
        # naikkan galat yang sama — pencatatan kegagalan worker
        # ter-fencing token akan membuang hasilnya.
        onu_id, olt_id = onu.id, onu.olt_id
        job_id, created_by = job.id, job.created_by
        await db.rollback()
        await log_activity(
            db, action=action, entity_type="onu", entity_id=str(onu_id),
            success=False, user_id=created_by, job_id=job_id,
            olt_id=olt_id, onu_id=onu_id,
            raw_command=result.raw_command, raw_output=result.raw_output,
        )
        await db.commit()
        raise result_error(result, "OLT rejected command")
    await log_activity(
        db, action=action, entity_type="onu", entity_id=str(onu.id), success=result.success,
        user_id=job.created_by, job_id=job.id, olt_id=onu.olt_id, onu_id=onu.id,
        raw_command=result.raw_command, raw_output=result.raw_output,
    )
    if not result.success:
        # Hanya otorisasi awal yang gagal menandai baris failed. Resync yang
        # gagal tidak boleh meracuni ONU yang konfigurasinya sudah jalan di
        # perangkat (bukti produksi 2026-12-03: resync ditolak entry-exists
        # membuat ONU online tidak bisa Get Status); replace mengelola
        # penandaan failed-nya sendiri. Sinkron inventaris menyembuhkan
        # config_state dari bukti keberadaan di perangkat.
        if action == "onu.authorize" and job.job_type == "authorize_onu":
            onu.config_state = "failed"
        await db.commit()
        raise result_error(result, "OLT rejected command")

def _result(result: DriverResult) -> dict:
    return {"raw_command": result.raw_command}


async def _require_claim_owned(db: AsyncSession, job: Job) -> None:
    """Fencing commit tengah handler ke token klaim (269 C5).

    Commit handler yang tidak melewati _record (klaim index,
    penanda payload, log delete replace) ikut mempersistensikan
    mutasi pending eksekusi ini: zombie yang klaimnya sudah
    berpindah menimpa hasil klaim pengganti. Klaim tidak
    dimiliki = mutasi pending dibuang dan eksekusi berhenti
    sebelum perintah berikutnya; pencatatan kegagalan worker
    ter-fencing membuang galat ini.
    """
    if not await job_repo.claim_owned(
            db, job.id, getattr(job, "started_at", None)):
        await db.rollback()
        raise DriverError(
            "The job was superseded by a newer claim; this "
            "execution stopped before changing anything else")


async def _recover_onu_after_failure(db: AsyncSession, onu_id: int,
                                     restore: dict, *, extra=None,
                                     job: Job | None = None):
    """Pulihkan baris ONU sesudah kegagalan handler, tahan sesi teracuni.

    Blok pemulihan lama menulis field ke objek lalu commit langsung:
    bila kegagalan aslinya IntegrityError autoflush/commit (balapan
    indeks unik serial/index), transaksi sesi sudah gugur dan commit
    itu meledak PendingRollbackError — pemulihan hilang, galat
    aslinya tertutup, dan worker me-retry job yang seharusnya
    permanen (putaran 182 C1). Di sini rollback dulu (membersihkan
    transaksi gugur maupun mutasi belum commit), baris di-refresh
    segar, field pemulihan diterapkan, lalu commit. `extra` adalah
    hook async opsional yang berjalan di transaksi pemulihan yang
    sama sebelum commit (mis. mencatat ulang log delete yang ikut
    ter-rollback). Mengembalikan baris segar, atau None bila baris
    sudah hilang (tidak ada yang dipulihkan).

    `job` mem-fencing commit pemulihan ke token klaim (269 C5,
    perluasan C269-2): eksekusi zombie yang gagal sesudah klaim
    pengganti sukses tidak boleh memulihkan serial lama +
    failed menimpa hasil klaim pengganti. Klaim berpindah =
    pemulihan dilewati (None), galat asli pemanggil tetap naik
    dan pencatatan kegagalan worker ter-fencing membuangnya."""
    # Token ditangkap sebelum rollback: rollback mengedaluarsakan
    # atribut ORM dan membacanya sesudahnya bisa meledak
    # MissingGreenlet di sesi async.
    job_id = job.id if job is not None else None
    token = getattr(job, "started_at", None) if job is not None else None
    await db.rollback()
    if job_id is not None and not await job_repo.claim_owned(
            db, job_id, token):
        await db.rollback()
        return None
    onu = await db.get(Onu, onu_id, populate_existing=True)
    if onu is None:
        return None
    for field, value in restore.items():
        setattr(onu, field, value)
    if extra is not None:
        await extra(onu)
    await db.commit()
    return onu


def _recovery_conflict(exc: Exception, **identity) -> AppError | None:
    """Galat konflik deterministik untuk kegagalan pemulihan, atau None.

    IntegrityError unik yang lolos sampai blok pemulihan (balapan
    sesudah cek dini authorize) adalah konflik identitas permanen:
    petakan ke ConflictError spesifik yang sama dengan jalur tulis
    API supaya worker menutup job permanen dengan pesan operator,
    bukan galat internal yang di-retry. Constraint tak dikenal
    menjawab None: galat aslinya dilempar ulang apa adanya."""
    if isinstance(exc, IntegrityError):
        return _onu_write_conflict(exc, **identity)
    return None

def pick_free_onu_index(used: list[int], max_index: int) -> int | None:
    taken = set(used)
    return next((i for i in range(1, max_index + 1) if i not in taken), None)

async def authorize_onu(db: AsyncSession, job: Job, driver: OltDriver) -> dict:
    ensure_writes_allowed()
    # Muat + cek bentrok identitas di bawah no_autoflush (putaran
    # 182 C1): jalur replace menulis serial baru ke objek
    # sementara sebelum authorize, dan query pertama sesudahnya —
    # termasuk db.get PonPort di _load, bukan hanya kunci PON di
    # bawah — meng-autoflush mutasi itu menabrak indeks unik
    # serial bila baris balapan sudah commit. IntegrityError
    # autoflush meracuni sesi, sehingga blok pemulihan replace
    # gagal PendingRollbackError: ConflictError yang diharapkan
    # berubah galat internal, pemulihan serial lama hilang
    # ter-rollback worker, dan job di-retry alih-alih ditutup
    # permanen (flake test_t8 putaran 181). SELECT di bawah
    # no_autoflush melihat baris balapan yang sudah commit dan
    # menjawab ConflictError bersih dengan sesi sehat; indeks
    # unik tetap penjaga akhir untuk balapan yang mendarat
    # sesudah cek ini, dan blok pemulihan replace/move kini
    # tahan sesi teracuni.
    with db.no_autoflush:
        onu, pon = await _load(db, job)
        olt = await db.get(Olt, onu.olt_id)
        if await _serial_taken(db, onu.olt_id, onu.serial_number,
                               exclude_id=onu.id):
            raise ConflictError(
                f"ONU {onu.serial_number} is already registered on this OLT")
        if onu.onu_index is not None and await onu_repo.exists_index(
                db, pon.id, onu.onu_index, exclude_id=onu.id):
            raise ConflictError(
                f"ONU ID {onu.onu_index} is already in use on this PON")
    capacity = pon_capacity(pon, olt) if olt is not None else getattr(pon, "max_onus", None) or 0
    if onu.onu_index is not None:
        # Index eksplisit: kapasitas dinilai di bawah kunci baris
        # PON, dan default OLT dibaca ulang di bawah kunci yang
        # sama. Tanpa ini kapasitas dinilai dari potret sebelum
        # kunci, dan penurunan kapasitas yang commit bersamaan
        # lolos di bawah index yang baru saja menjadi
        # over-capacity. Kunci hanya ditahan selama penilaian
        # (putaran 262): bentuk lama menahan FOR UPDATE PonPort
        # sampai commit _record sesudah CLI authorize, sehingga
        # enqueue move dan konfigurasi kapasitas PON yang
        # mengunci baris yang sama menunggu tanpa lock_timeout
        # selama CLI berjalan. Sesudah cek lolos kunci tidak lagi
        # dibutuhkan: index eksplisit sudah tersimpan di baris
        # ONU, dan penjaga lantai kapasitas menghitung index
        # terdaftar yang sama di bawah kunci PON-nya sendiri,
        # jadi kapasitas tidak bisa diturunkan melewati index
        # ini. Kunci diambil di dalam savepoint dan dilepas
        # dengan rollback savepoint, bukan commit transaksi:
        # commit di sini ikut memersist mutasi sementara replace
        # (serial baru) sebelum CLI dan melepas kunci PON tujuan
        # yang sengaja ditahan move sampai klaim pick-nya
        # ter-commit (putaran 109). Bacaan skalar Core, bukan
        # refresh entitas: rollback savepoint mengedaluarsakan
        # instance yang dimuat di dalamnya, sedangkan pon/olt
        # dari _load tetap sah untuk slot/port di bawah.
        # Flush eksplisit sebelum savepoint meniru autoflush
        # select kunci bentuk lama (mutasi replace ter-flush di
        # transaksi luar, bukan di dalam savepoint yang akan
        # di-rollback).
        await db.flush()
        nested = await db.begin_nested()
        try:
            pon_row = (await db.execute(select(
                PonPort.id, PonPort.max_onus).where(
                PonPort.id == pon.id).with_for_update())).first()
            olt_row = None
            if olt is not None:
                olt_row = (await db.execute(select(
                    Olt.id, Olt.max_onu_per_port).where(
                    Olt.id == olt.id))).first()
        finally:
            await nested.rollback()
        # Baris yang hilang bersamaan (PON/OLT terhapus di antara
        # _load dan kunci) mempertahankan potret _load, sama
        # seperti bentuk lama yang hanya mengganti pon/olt bila
        # bacaan terkuncinya tidak None.
        eff_max_onus = pon_row[1] if pon_row is not None\
            else getattr(pon, "max_onus", None)
        if olt is not None:
            eff_default = olt_row[1] if olt_row is not None\
                else olt.max_onu_per_port
            capacity = eff_max_onus or eff_default
        else:
            capacity = eff_max_onus or 0
    if onu.onu_index is not None and capacity and onu.onu_index > capacity:
        # Index eksplisit bisa menjadi tidak sah antara antre dan
        # eksekusi (kapasitas PON diturunkan sesudah enqueue): gagalkan
        # sebelum CLI. Hanya otorisasi awal yang menandai failed;
        # resync ONU yang sudah jalan di perangkat tidak boleh
        # meracuni config_state-nya (aturan yang sama dengan _record).
        if job.job_type == "authorize_onu":
            onu.config_state = "failed"
            # Commit ter-fencing (269 C5): zombie tidak boleh
            # mempersistensikan failed + mutasi sementara replace
            # di atas hasil klaim pengganti.
            if await job_repo.claim_owned(
                    db, job.id, getattr(job, "started_at", None)):
                await db.commit()
            else:
                await db.rollback()
        raise CommandRejectedError(
            f"ONU ID {onu.onu_index} exceeds the capacity of PON {pon.slot}/{pon.port} ({capacity})")
    if onu.onu_index is None:
        # Read live from the OLT inside the job, TAPI gabungkan dengan index yang
        # sudah diklaim DB: baris authorize gagal tetap menyimpan index hasil pick-nya,
        # jadi pick dari perangkat saja bisa memilih index yang sama lalu menabrak
        # partial unique di commit worker. Index yang sudah ada di DB untuk PON ini
        # dianggap terpakai juga.
        # Lepas transaksi baca sebelum CLI list_onu_ids bila
        # sesi bersih (putaran 271): kunci PON memang baru
        # diambil sesudah CLI, jadi transaksi terbuka di sini
        # hanya menahan koneksi pool selama perangkat dibaca.
        from app.core.db import release_db_if_clean

        await release_db_if_clean(db)
        used = set(await driver.list_onu_ids(pon.slot, pon.port))
        # Kunci baris PON selama pick + klaim (sesudah baca perangkat,
        # supaya kunci tidak ditahan selama panggilan CLI): dua worker
        # authorize PON yang sama tidak memilih index yang sama, dan
        # klaim di-commit sebelum CLI supaya request API bersamaan
        # melihat index itu terpakai (bukan tertahan di indeks unik
        # sampai CLI selesai).
        locked_pon = await db.scalar(select(PonPort).where(
            PonPort.id == pon.id).with_for_update()
            .execution_options(populate_existing=True))
        if locked_pon is not None:
            pon = locked_pon
            # Default OLT dibaca ulang di bawah kunci PON (cek lantai
            # penurunan default mengunci baris yang sama): potret olt
            # dari sebelum kunci bisa membawa kapasitas lama.
            if olt is not None:
                fresh_olt = await db.scalar(select(Olt).where(
                    Olt.id == olt.id).execution_options(populate_existing=True))
                if fresh_olt is not None:
                    olt = fresh_olt
            capacity = pon_capacity(pon, olt) if olt is not None else capacity
        db_used = (await db.execute(select(Onu.onu_index).where(
            Onu.pon_port_id == pon.id, Onu.onu_index.is_not(None),
            Onu.deleted_at.is_(None)))).scalars().all()
        used.update(i for i in db_used if i is not None)
        onu.onu_index = pick_free_onu_index(sorted(used), capacity)
        if onu.onu_index is None:
            onu.config_state = "failed"
            if await job_repo.claim_owned(
                    db, job.id, getattr(job, "started_at", None)):
                await db.commit()
            else:
                await db.rollback()
            raise CommandRejectedError(f"PON {pon.slot}/{pon.port} full")
        # Klaim index ter-fencing (269 C5): zombie berhenti di
        # sini, sebelum CLI, bukan meng-commit index + mutasi
        # sementara replace di atas klaim pengganti.
        await _require_claim_owned(db, job)
        await db.commit()
    # Validasi ulang di worker (bukan hanya di enqueue): baris bisa berubah
    # antara antre dan eksekusi (dinonaktifkan/dipindah OLT). Bila tidak valid,
    # GAGALKAN job sebelum perintah dikirim — jangan kirim perintah dengan
    # profile/VLAN yang salah, dan jangan mengganti profile tidak valid dengan
    # None diam-diam (None hanya untuk kasus yang memang didokumentasikan:
    # profile belum di-push, lihat di bawah).
    # Baca VLAN di bawah kunci FOR SHARE sampai commit _record
    # (putaran 262): bacaan polos membuka celah ubah tipe menjadi
    # management mendarat di antara cek _reject_management_vlan
    # dan CLI, lalu service-port terikat ke VLAN management di
    # perangkat. Jalur pengikat lain (enqueue authorize,
    # set_onu_vlan) sudah memakai kunci yang sama; worker ini
    # satu-satunya yang belum.
    vlan = await onu_repo.lock_vlan_share(db, onu.vlan_id)\
        if onu.vlan_id else None
    if vlan is not None and (vlan.is_active is False
                             or (vlan.olt_id is not None and vlan.olt_id != onu.olt_id)):
        raise NotFoundError(f"VLAN {vlan.id} is not valid for this OLT")
    if vlan is not None:
        # Tipe VLAN bisa berubah menjadi management antara enqueue dan
        # eksekusi; tolak sebelum perintah dikirim.
        _reject_management_vlan(vlan)
        # Gerbang egress dicek ulang di worker: port uplink bisa
        # dicabut antara enqueue dan eksekusi.
        await require_vlan_egress(db, vlan, onu.olt_id, exclude_onu_id=onu.id)
    dn_profile = await db.get(SpeedProfile, onu.download_speed_profile_id)\
        if onu.download_speed_profile_id else None
    up_profile = await db.get(SpeedProfile, onu.upload_speed_profile_id)\
        if onu.upload_speed_profile_id else None
    for profile, direction in ((dn_profile, "download"), (up_profile, "upload")):
        if profile is None:
            continue
        if profile.is_active is False\
                or (profile.olt_id is not None and profile.olt_id != onu.olt_id):
            raise NotFoundError(f"Speed profile {profile.id} is not valid for this OLT")
        if profile.direction != direction:
            raise ValidationAppError(
                f"Speed profile {profile.id} direction is {profile.direction}, "
                f"not {direction}")
        if not profile.device_profile_id:
            # Job lama yang profilnya belum ter-push saat eksekusi gagal
            # jujur, bukan sukses tanpa blok traffic-limit.
            raise ValidationAppError(
                f"Speed profile {profile.id} has not been pushed to the OLT "
                f"(no device_profile_id)")
    # JANGAN pakai string line/srv_profile_id kiriman klien sebagai fallback device
    # profile: itu celah yang sudah ditutup di apply_speed_profile. Profile yang
    # belum di-push (device_profile_id null) ditolak di atas, sama seperti
    # apply-speed-profile, supaya authorize tidak sukses tanpa blok profile.
    req = AuthorizeRequest(
        slot=pon.slot, port=pon.port, onu_id=onu.onu_index, serial_number=onu.serial_number,
        auth_type=onu.auth_type, onu_type=onu.onu_type or "ALL-ONT", name=onu.name or "",
        description=onu.description, loid=onu.loid,
        upload_profile=up_profile.device_profile_id if up_profile else None,
        download_profile=dn_profile.device_profile_id if dn_profile else None,
        vlan_id=vlan.vlan_id if vlan else None,
    )
    # Idempotensi authorize: bila serial ini sudah terdaftar di perangkat pada index
    # yang sama, driver authorize yang idempoten tetap boleh jalan; tapi bila index
    # yang dipilih ternyata sudah dipakai baris DB lain (balapan), tolak sebelum
    # perintah dikirim, bukan menabrak unique di commit.
    if await _serial_taken(db, onu.olt_id, onu.serial_number, exclude_id=onu.id):
        raise ConflictError(f"ONU {onu.serial_number} is already registered on this OLT")
    if await onu_repo.exists_index(db, pon.id, onu.onu_index, exclude_id=onu.id):
        raise ConflictError(f"ONU ID {onu.onu_index} is already in use on this PON")
    result = await driver.authorize(req)
    # Idempotensi entry-exists (62391) SEPENUHNYA milik driver: driver ZTE
    # memverifikasi serial di index itu lewat baseinfo lalu tetap mengirim
    # blok penerapan, dan mengembalikan sukses hanya bila keduanya terbukti.
    # Kegagalan yang sampai di sini sesudah driver menangani entry-exists
    # adalah kegagalan yang sudah dinilai driver (serial lain di index itu,
    # atau blok penerapan ditolak perangkat) dan raw_output-nya tetap memuat
    # penanda 62391 dari blok pembuatan. Mengubahnya menjadi sukses hanya
    # karena index ada di perangkat (perilaku lama) menandai ONU success
    # padahal konfigurasinya tidak pernah diterapkan atau index itu milik
    # serial lain — sukses palsu yang dilarang DECISIONS.md.
    await _record(db, job, onu, "onu.authorize", result)
    onu.line_profile_id = dn_profile.device_profile_id if dn_profile else None
    onu.srv_profile_id = up_profile.device_profile_id if up_profile else None
    onu.config_state = "success"
    # Tanggal dan pendaftar registrasi hanya ditulis pada authorize
    # pertama. authorize_onu juga dipakai resync, move, dan replace:
    # menulis ulang di sana mengubah riwayat registrasi menjadi
    # resync/pindah terakhir dan memicu ulang peringatan tolak-bawah
    # Rx yang memakai registered_at sebagai awal jendela bukti.
    if job.job_type == "authorize_onu" or onu.registered_at is None:
        onu.registered_at = datetime.now(UTC)
        onu.registered_by = job.created_by
    await db.execute(delete(UnconfiguredOnu).where(
        UnconfiguredOnu.olt_id == onu.olt_id,
        func.upper(UnconfiguredOnu.serial_number)
        == normalize_serial(onu.serial_number)
    ))
    return _result(result)

async def delete_onu(db: AsyncSession, job: Job, driver: OltDriver) -> dict:
    ensure_writes_allowed()
    # Idempotensi terhadap eksekusi ulang klaim kedua: bila percobaan
    # sebelumnya sudah meng-soft-delete baris ini tetapi mark_success
    # kalah klaim (worker membeku > STALE_AFTER), tujuan hapus sudah
    # tercapai. _load akan menjawab NotFound dan job berakhir failed
    # padahal penghapusan berhasil — akui sukses di sini.
    existing = await db.get(Onu, job.onu_id) if job.onu_id else None
    if existing is not None and existing.deleted_at is not None:
        return {"raw_command": "", "idempotent": True}
    payload = job_payload(job)
    reason, details = _validate_delete_reason(payload)
    onu, pon = await _load(db, job)
    if onu.onu_index is None:
        # Baris buntu (mis. PON penuh saat authorize): tidak ada ONU di perangkat
        # yang bisa dihapus, jadi hapus baris DB saja tanpa perintah perangkat.
        onu.deleted_at = datetime.now(UTC)
        await log_activity(db, action="onu.delete", entity_type="onu",
                           entity_id=str(onu.id), success=True, user_id=job.created_by,
                           job_id=job.id, olt_id=onu.olt_id, onu_id=onu.id,
                           after={"reason": "onu_index empty, deleted from the database only"})
        await _enqueue_acs_cleanup(db, onu, job.created_by)
        return {"raw_command": ""}
    verdict = await _require_position_serial(
        driver, pon, onu, allow_absent=True)
    if verdict == "absent":
        # Posisi terbukti kosong dari baseinfo yang terbaca utuh:
        # tujuan hapus sudah tercapai tanpa perintah delete yang
        # bisa mengenai penghuni posisi berikutnya.
        result = DriverResult(
            success=True,
            raw_command=f"show gpon onu baseinfo gpon-olt_1/{pon.slot}/{pon.port}",
            raw_output="", message="Already gone from the device (idempotent)")
    else:
        result = await driver.delete(pon.slot, pon.port, onu.onu_index)
    if not result.success:
        # Idempotensi delete: tujuan akhirnya ONU tidak ada di perangkat. Bila
        # perangkat menjawab ONU sudah tidak ada, itu sukses, bukan gagal permanen
        # yang memaksa retry menghadapi ONU yang sudah hilang.
        if is_absence_output(result.raw_output or ""):
            result = DriverResult(success=True, raw_command=result.raw_command,
                                  raw_output=result.raw_output,
                                  message="Already gone from the device (idempotent)")
    await _record(db, job, onu, "onu.delete", result)
    if reason:
        await log_activity(db, action="onu.delete_reason", entity_type="onu",
                           entity_id=str(onu.id), success=True, user_id=job.created_by,
                           job_id=job.id, olt_id=onu.olt_id, onu_id=onu.id,
                           after={"reason": reason, "details": details})
    onu.deleted_at = datetime.now(UTC)
    await _enqueue_acs_cleanup(db, onu, job.created_by)
    return _result(result)


async def _enqueue_acs_cleanup(db: AsyncSession, onu, created_by) -> None:
    """Pembersihan device ACS ONU yang baru dihapus (putaran 214):
    device yatim ber-IP manajemen lama tidak boleh terikat ke
    ONU berikutnya yang menerima IP sewa yang sama."""
    device_id = getattr(onu, "genieacs_device_id", None)
    if not device_id:
        return
    from app.services import tr069_service

    await tr069_service.enqueue_device_cleanup(
        db, olt_id=onu.olt_id, onu_id=onu.id, device_id=device_id,
        created_by=created_by)

async def reboot_onu(db: AsyncSession, job: Job, driver: OltDriver) -> dict:
    ensure_writes_allowed()
    onu, pon = await _load_positioned(db, job)
    await _require_position_serial(driver, pon, onu)
    result = await driver.reboot(pon.slot, pon.port, onu.onu_index)
    await _record(db, job, onu, "onu.reboot", result)
    return _result(result)

async def set_state(db: AsyncSession, job: Job, driver: OltDriver) -> dict:
    ensure_writes_allowed()
    onu, pon = await _load_positioned(db, job)
    # JANGAN bool() mentah: bool("false") == True di Python, jadi payload
    # string "false" dari klien nakal/lama akan mengaktifkan ONU yang
    # dimaksudkan nonaktif. Hanya bool asli yang diterima; sisanya gagal
    # deterministik (permanen, bukan retry).
    payload = job_payload(job)
    if not isinstance(payload.get("enabled"), bool):
        raise ValidationAppError("set_state requires the enabled field (true/false)")
    enabled = payload["enabled"]
    await _require_position_serial(driver, pon, onu)
    result = await driver.set_state(pon.slot, pon.port, onu.onu_index, enabled)
    await _record(db, job, onu, "onu.set_state", result)
    onu.admin_state = "enabled" if enabled else "disabled"
    return _result(result)

async def apply_speed_profile(db: AsyncSession, job: Job, driver: OltDriver) -> dict:
    ensure_writes_allowed()
    onu, pon = await _load_positioned(db, job)
    payload = job_payload(job)
    dn_raw = payload.get("download_speed_profile_id")
    up_raw = payload.get("upload_speed_profile_id")
    dn_id = payload_id(dn_raw, "download_speed_profile_id")\
        if dn_raw is not None else None
    up_id = payload_id(up_raw, "upload_speed_profile_id")\
        if up_raw is not None else None
    if dn_id is None and up_id is None:
        raise ValidationAppError("Select at least one profile (download/upload)")
    # Kunci FOR SHARE kedua profil (urutan id) sampai commit worker:
    # hapus/edit profil mengunci FOR UPDATE baris yang sama, jadi
    # profil tidak hilang/berubah di antara CLI dan tulis balik FK
    # (tanpa kunci commit worker menabrak FK sesudah perangkat
    # berubah dan log sukses ikut rollback).
    locked_profiles = {}
    profile_ids = sorted({i for i in (dn_id, up_id) if i})
    if profile_ids:
        locked_profiles = {p.id: p for p in (await db.execute(
            select(SpeedProfile).where(SpeedProfile.id.in_(profile_ids))
            .order_by(SpeedProfile.id).with_for_update(read=True)
            .execution_options(populate_existing=True))).scalars().all()}
    dn_profile = locked_profiles.get(dn_id) if dn_id else None
    up_profile = locked_profiles.get(up_id) if up_id else None
    if dn_id and (dn_profile is None or dn_profile.is_active is False
                  or (dn_profile.olt_id is not None and dn_profile.olt_id != onu.olt_id)):
        raise NotFoundError(f"Speed profile {dn_id} not found for this OLT")
    if dn_profile is not None and dn_profile.direction != "download":
        raise ValidationAppError(f"Speed profile {dn_id} is not a download profile")
    if up_id and (up_profile is None or up_profile.is_active is False
                  or (up_profile.olt_id is not None and up_profile.olt_id != onu.olt_id)):
        raise NotFoundError(f"Speed profile {up_id} not found for this OLT")
    if up_profile is not None and up_profile.direction != "upload":
        raise ValidationAppError(f"Speed profile {up_id} is not an upload profile")
    if dn_profile and not dn_profile.device_profile_id:
        raise ValidationAppError(
            f"Speed profile {dn_id} has not been pushed to the OLT (no device_profile_id)")
    if up_profile and not up_profile.device_profile_id:
        raise ValidationAppError(
            f"Speed profile {up_id} has not been pushed to the OLT (no device_profile_id)")
    req = ModifyRequest(
        slot=pon.slot, port=pon.port, onu_id=onu.onu_index,
        upload_profile=up_profile.device_profile_id if up_profile else None,
        download_profile=dn_profile.device_profile_id if dn_profile else None,
    )
    await _require_position_serial(driver, pon, onu)
    result = await driver.modify(req)
    await _record(db, job, onu, "onu.apply_speed_profile", result)
    if dn_profile:
        onu.download_speed_profile_id = dn_profile.id
        onu.line_profile_id = dn_profile.device_profile_id or onu.line_profile_id
    if up_profile:
        onu.upload_speed_profile_id = up_profile.id
        onu.srv_profile_id = up_profile.device_profile_id or onu.srv_profile_id
    return _result(result)

# --- Aksi Detail ONU (PRD 3.4.6) ---------------------------------------------------

async def refresh_onu_detail(db: AsyncSession, job: Job, driver: OltDriver) -> dict:
    """Baca live ONU (RX/TX/jarak/versi/running-config) dan simpan ke baris onus.

    Read-only ke OLT, jadi tidak lewat ensure_writes_allowed(). Hasil running-config
    dikembalikan di job.result supaya UI tab "Running config" menampilkannya apa
    adanya; jobs.result adalah kolom persisten, jadi housekeeping mengosongkan
    field sensitifnya sesudah 24 jam (K9).
    """
    onu, pon = await _load_positioned(db, job)
    identity = _position_identity(onu)
    detail = await driver.fetch_onu_detail(pon.slot, pon.port, onu.onu_index)
    verdict = _position_serial_verdict(
        getattr(detail, "serial_number", None), onu)
    if verdict == "unverified" or not await _identity_unchanged(db, onu, identity):
        # Baris berpindah posisi/serial di tengah CLI (move/replace
        # bersamaan), atau serial posisi tidak terverifikasi:
        # nilai perangkat tidak ditulis ke baris ini. Laporan tetap
        # dikembalikan apa adanya.
        await log_activity(
            db, action="onu.refresh_detail", entity_type="onu", entity_id=str(onu.id),
            success=True, user_id=job.created_by, job_id=job.id,
            olt_id=onu.olt_id, onu_id=onu.id, raw_command=detail.raw_command)
        return {
            "raw_command": detail.raw_command,
            "running_config": detail.running_config,
            "phase_state": detail.phase_state,
            "online_duration_s": detail.online_duration_s,
            "software_version": detail.software_version,
            "software_version_standby": detail.software_version_standby,
            "hardware_version": detail.hardware_version,
            "rx_power_dbm": detail.rx_power_dbm,
            "tx_power_dbm": detail.tx_power_dbm,
            "olt_rx_power_dbm": detail.olt_rx_power_dbm,
            "temperature_c": detail.temperature_c,
            "voltage_v": detail.voltage_v,
            "distance_m": detail.distance_m,
        }
    # ONU tidak online tidak punya nilai optik: kolomnya DIKOSONGKAN apa adanya (termasuk
    # None), jangan biarkan angka lama hidup di baris ONU — itu yang membuat UI menampilkan
    # "Rx -30 dBm" palsu untuk ONU dying-gasp/LOS. Angka terakhir tetap ada di
    # onu_signal_history. phase_state kosong = parser gagal, bukan bukti ONU mati, jadi
    # nilai lama dipertahankan (sama seperti versi software/hardware).
    phase = (detail.phase_state or "").strip().lower()
    # Hanya phase down pasti yang mengosongkan optik: phase transien
    # (logging/syncmib/authfailed) dan phase tak dikenal bukan bukti ONU
    # mati, sama seperti DEFINITE_DOWN_STATUSES di sync_service.
    offline = phase in ("los", "dyinggasp", "dying_gasp", "offline",
                        "poweroff", "power_off")
    # Batas di titik tulis (pertahanan lapis kedua sesudah parser):
    # nilai di luar rentang fisik/kolom adalah artefak tidak
    # terbaca, bukan pengukuran; satu driver yang melanggar
    # kontrak batas tidak boleh meledakkan commit job ini.
    def _bounded(value, lo, hi):
        # safe_float: nilai non-numerik/raksasa/bool melanggar
        # kontrak driver dibaca sebagai tidak terbaca, bukan
        # ValueError/OverflowError yang meledakkan job ini
        # (putaran 148).
        number = safe_float(value)
        return number if number is not None and lo <= number <= hi else None

    def _field(name):
        return getattr(detail, name, None)

    def _rx_bounded(value):
        return valid_rx_dbm(safe_float(value))

    bounded = {
        "rx_power_dbm": _rx_bounded(_field("rx_power_dbm")),
        "tx_power_dbm": _bounded(_field("tx_power_dbm"), -10.0, 15.0),
        "olt_rx_power_dbm": _rx_bounded(_field("olt_rx_power_dbm")),
        "temperature_c": _bounded(_field("temperature_c"), -40.0, 125.0),
        "voltage_v": _bounded(_field("voltage_v"), 0.0, 30.0),
        "bias_current_ma": _bounded(_field("bias_current_ma"), 0.0, 200.0),
    }
    if offline:
        # Fase down pasti: seluruh kolom optik dikosongkan lewat
        # definisi bersama clear_optical, sama seperti transisi
        # status sinkron SNMP. Nilai optik non-None yang ikut
        # terbawa detail pada fase ini (mis. atenuasi mencetak
        # bacaan terakhir ONU yang sudah LOS) bukan pengukuran
        # kini: bentuk lama menulisnya apa adanya sehingga UI
        # menampilkan Rx/Tx seolah bacaan segar pada ONU mati —
        # persis Rx palsu yang komentar di atas ada untuk
        # mencegah (putaran 185 D2).
        clear_optical(onu)
    else:
        for field, value in bounded.items():
            if value is not None:
                setattr(onu, field, value)
    distance = _bounded(_field("distance_m"), 1, 100_000)
    if distance is not None:
        onu.distance_m = int(distance)
    for field in ("software_version", "hardware_version"):
        value = getattr(detail, field)
        if value is not None:
            setattr(onu, field, value)
    # last_sync_at hanya maju bila Rx segar benar-benar tertulis:
    # pada fase down pasti Rx dikosongkan, jadi cap kesegaran
    # tidak boleh ikut maju seolah ada bacaan baru.
    if not offline and bounded["rx_power_dbm"] is not None:
        onu.last_sync_at = datetime.now(UTC)
    await log_activity(
        db, action="onu.refresh_detail", entity_type="onu", entity_id=str(onu.id), success=True,
        user_id=job.created_by, job_id=job.id, olt_id=onu.olt_id, onu_id=onu.id,
        raw_command=detail.raw_command,
        # raw_output SENGAJA tidak diisi: `show running-config interface …` memuat
        # kredensial pelanggan (PPPoE/ACS/WiFi/SNMP ONU) dan activity_logs ikut ke backup.
        # Isinya tetap sampai ke UI lewat job.result, yang retensinya terbatas.
    )
    return {
        "raw_command": detail.raw_command,
        "running_config": detail.running_config,
        "phase_state": detail.phase_state,
        "online_duration_s": detail.online_duration_s,
        "software_version": detail.software_version,
        "software_version_standby": detail.software_version_standby,
        "hardware_version": detail.hardware_version,
        "rx_power_dbm": detail.rx_power_dbm,
        "tx_power_dbm": detail.tx_power_dbm,
        "olt_rx_power_dbm": detail.olt_rx_power_dbm,
        "temperature_c": detail.temperature_c,
        "voltage_v": detail.voltage_v,
        "distance_m": detail.distance_m,
    }

async def resync_onu(db: AsyncSession, job: Job, driver: OltDriver) -> dict:
    """"Resync config": kirim ulang konfigurasi dari DB ke OLT (idempoten).

    Dipakai kalau config di OLT hilang/berbeda dari DB. Pakai ulang authorize_onu karena
    urutan perintahnya sama; idempotensinya kini nyata di driver: entry yang
    sudah ada (penolakan 62391) diverifikasi serialnya lalu blok penerapan
    (nama/profil/service-port) tetap dikirim, bukan berhenti sebagai gagal.
    Menulis ulang alur yang sama di sini akan menduplikasi logika (dilarang di AGENTS.md).
    """
    return await authorize_onu(db, job, driver)

async def set_onu_vlan(db: AsyncSession, job: Job, driver: OltDriver) -> dict:
    # UNVERIFIED: uji di ONU test — urutan perintah ubah VLAN belum pernah dijalankan
    # dari Nexfiber ke perangkat nyata.
    ensure_writes_allowed()
    onu, pon = await _load_positioned(db, job)
    vlan_id = payload_id(job_payload(job).get("vlan_id"), "vlan_id")
    # Kunci FOR SHARE sampai commit worker: ubah tipe menjadi
    # management tidak bisa mendarat di antara cek di bawah, CLI,
    # dan penugasan onu.vlan_id (pola kunci push_delete).
    vlan = await onu_repo.lock_vlan_share(db, vlan_id)
    if vlan is None or vlan.is_active is False\
            or (vlan.olt_id is not None and vlan.olt_id != onu.olt_id):
        raise NotFoundError(f"VLAN {vlan_id} not found for this OLT")
    _reject_management_vlan(vlan)
    await require_vlan_egress(db, vlan, onu.olt_id, exclude_onu_id=onu.id)
    old = await db.get(Vlan, onu.vlan_id) if onu.vlan_id else None
    await _require_position_serial(driver, pon, onu)
    result = await driver.set_onu_vlan(pon.slot, pon.port, onu.onu_index,
                                       old.vlan_id if old else None, vlan.vlan_id)
    onu_id_plain = onu.id
    try:
        await _record(db, job, onu, "onu.set_vlan", result)
    except Exception:
        # Kegagalan parsial bisa sudah mengubah service-port di
        # perangkat sementara DB masih VLAN lama: tandai failed
        # supaya keadaan tidak diklaim sehat; sinkron menyembuhkan
        # dari bukti perangkat (D12). Penandaan lewat pemulihan
        # tahan sesi teracuni (182 C1): _record yang gagal di
        # flush log-nya meracuni sesi dan commit langsung di sini
        # akan meledak PendingRollbackError menutupi galat aslinya.
        await _recover_onu_after_failure(
            db, onu_id_plain, {"config_state": "failed"}, job=job)
        raise
    onu.vlan_id = vlan.id
    # Konsistensi dua jalur VLAN: daftar attached (service_vlan_ids) adalah VLAN
    # yang terpasang di perangkat. Bila daftar itu sudah tersinkron (bukan None),
    # ganti VLAN primer lama dengan yang baru di daftar itu — kalau tidak, kolom
    # VLAN di Configured dan daftar attached akan menampilkan VLAN yang berbeda
    # sampai metadata sync berikutnya. Bila daftar belum pernah tersinkron (None),
    # jangan mengarangnya.
    if onu.service_vlan_ids is not None:
        # Daftar tersimpan disaring dulu (clean_vlan_numbers):
        # bentuk bukan daftar meledak iterasi, teks terurai menjadi
        # karakter yang tertulis kembali, dan anggota tak-terhash
        # meledak dedup di bawah (putaran 145).
        stored_vlans = clean_vlan_numbers(onu.service_vlan_ids)
        if old is not None:
            onu.service_vlan_ids = [
                vlan.vlan_id if n == old.vlan_id else n for n in stored_vlans
            ]
        elif vlan.vlan_id not in stored_vlans:
            # old None = VLAN primer belum pernah tercatat: tambahkan yang baru
            # bila belum ada, jangan duplikat bila sudah ada di daftar.
            onu.service_vlan_ids = [*stored_vlans, vlan.vlan_id]
        else:
            onu.service_vlan_ids = stored_vlans
        # Dedup pertahanan terakhir: daftar tidak boleh memuat VLAN yang sama
        # dua kali (perintah service-port per indeks akan bentrok).
        seen: set[int] = set()
        onu.service_vlan_ids = [
            n for n in onu.service_vlan_ids if not (n in seen or seen.add(n))
        ]
    return _result(result)

async def _delete_for_reauthorize(db: AsyncSession, onu: Onu, driver: OltDriver,
                                  slot: int, port: int, onu_index: int,
                                  job: Job | None = None) -> DriverResult:
    """Langkah hapus replace/move: galat transport di tengah hapus
    berarti keadaan entry device TIDAK PASTI (perintah `no onu`
    bisa sudah teraplikasi sebelum sesi putus).

    Tanpa penanda ini, kegagalan semacam itu lolos dari blok
    pemulihan authorize: baris tetap config_state success dengan
    last_sync_at lama, lalu sinkron inventaris berikutnya menganggap
    serial yang hilang dari snapshot sebagai pelanggan yang dicabut
    dan meng-auto-hapus barisnya. Tandai failed + kosongkan
    last_sync_at (penjaga auto-hapus yang sama dengan jalur
    authorize gagal) dan commit sebelum melempar ulang. Penolakan
    device yang terbaca sebagai DriverResult gagal TIDAK masuk
    sini: entry terbukti masih ada, pemanggil mencatatnya lewat
    _record seperti biasa."""
    # Serial posisi diverifikasi terhadap serial LAMA baris ini
    # sebelum delete replace/move: posisi yang sudah dipakai ONU
    # lain tidak boleh terhapus atas nama baris ini (107 D1).
    # Posisi terbukti kosong berarti langkah hapus sudah tercapai.
    # Kegagalan transport pada fase verifikasi ini (sesi ditolak,
    # bacaan baseinfo timeout) membuktikan perintah delete TIDAK
    # terkirim dan entry perangkat utuh: menandai failed +
    # mengosongkan last_sync_at di sana menghukum baris sehat
    # untuk kegagalan yang oleh worker justru ditunda tanpa
    # penalti (SessionRefusedError), dan baris tampil failed
    # sepanjang jendela penundaan (putaran 182 C4). Galat fase
    # verifikasi dilempar apa adanya tanpa penandaan; hanya
    # verdict perangkat (mismatch/unverified) dan kegagalan
    # driver.delete sendiri yang menandai, karena di sana
    # keadaan entry memang tidak pasti atau posisi terbukti
    # tidak selaras.
    verify = getattr(driver, "verify_onu_serial", None)
    verdict = await verify(
        slot, port, onu_index, onu.serial_number or "")\
        if verify is not None else "legacy"
    onu_id_plain = onu.id
    try:
        if verdict == "mismatch":
            raise DriverError(
                "The ONU serial at this position differs from the stored data; "
                "run an inventory sync to update the position")
        if verdict == "unverified":
            raise DriverError(
                "The ONU serial at this position could not be read from the device; "
                "write commands are held until the position is verified")
        if verdict not in ("ok", "absent", "legacy"):
            # Putusan di luar kontrak driver bukan bukti posisi
            # aman dihapus (239 D2, cermin _require_position_serial).
            raise DriverError(
                "The ONU serial at this position could not be read from the device; "
                "write commands are held until the position is verified")
        if verdict == "absent":
            return DriverResult(
                success=True,
                raw_command=f"show gpon onu baseinfo gpon-olt_1/{slot}/{port}",
                raw_output="",
                message="Already gone from the device (idempotent)")
        return await driver.delete(slot, port, onu_index)
    except Exception:
        await _recover_onu_after_failure(db, onu_id_plain, {
            "config_state": "failed", "last_sync_at": None}, job=job)
        raise


async def _validate_reauthorize_prereqs(db: AsyncSession, onu: Onu, pon: PonPort,
                                        driver: OltDriver, *,
                                        need_free_index: bool) -> set[int]:
    """Prasyarat authorize ulang untuk move dan replace, dicek SEBELUM
    perintah delete dikirim: kegagalan di sini menghentikan job dengan
    entry device lama utuh, bukan layanan putus lalu DB failed.

    Mengembalikan index terpakai sisi device (kosong bila
    need_free_index False): pemanggil move memakainya ulang di bawah
    kunci PON tanpa membaca device lagi."""
    olt = await db.get(Olt, onu.olt_id)
    try:
        capacity = pon_capacity(pon, olt) if olt is not None else getattr(pon, "max_onus", None) or 0
    except AttributeError:
        capacity = getattr(pon, "max_onus", None) or 0
    device_used: set[int] = set()
    if need_free_index:
        # Lepas transaksi baca sebelum CLI bila sesi bersih
        # (putaran 271): jalur replace membawa mutasi serial
        # tertunda, sesi kotornya melewatkan pelepasan ini
        # supaya mutasi itu tidak ter-persist sebelum CLI
        # terbukti.
        from app.core.db import release_db_if_clean

        await release_db_if_clean(db)
        device_used = set(await driver.list_onu_ids(pon.slot, pon.port))
        used = set(device_used)
        db_used = (await db.execute(select(Onu.onu_index).where(
            Onu.pon_port_id == pon.id, Onu.onu_index.is_not(None),
            Onu.deleted_at.is_(None), Onu.id != onu.id))).scalars().all()
        used.update(i for i in db_used if i is not None)
        if pick_free_onu_index(sorted(used), capacity) is None:
            raise CommandRejectedError(f"PON {pon.slot}/{pon.port} full")
    elif onu.onu_index is not None and capacity and onu.onu_index > capacity:
        raise CommandRejectedError(
            f"ONU ID {onu.onu_index} exceeds the capacity of PON {pon.slot}/{pon.port} ({capacity})")
    vlan = await db.get(Vlan, onu.vlan_id) if onu.vlan_id else None
    if vlan is not None and (vlan.is_active is False
                             or (vlan.olt_id is not None and vlan.olt_id != onu.olt_id)):
        raise NotFoundError(f"VLAN {vlan.id} is not valid for this OLT")
    for pid, direction in ((onu.download_speed_profile_id, "download"),
                           (onu.upload_speed_profile_id, "upload")):
        if not pid:
            continue
        profile = await db.get(SpeedProfile, pid)
        if profile is None or profile.is_active is False\
                or (profile.olt_id is not None and profile.olt_id != onu.olt_id):
            raise NotFoundError(f"Speed profile {pid} is not valid for this OLT")
        if profile.direction != direction:
            raise ValidationAppError(
                f"Speed profile {pid} direction is {profile.direction}, not {direction}")
        if not profile.device_profile_id:
            raise ValidationAppError(
                f"Speed profile {pid} has not been pushed to the OLT "
                f"(no device_profile_id)")
    return device_used


async def replace_onu(db: AsyncSession, job: Job, driver: OltDriver) -> dict:
    """Ganti SN: hapus ONU lama di OLT lalu authorize SN baru di ONU ID yang sama.

    # UNVERIFIED: uji di ONU test — urutan delete+authorize ini belum dijalankan ke
    # device nyata. Baris DB (pelanggan, paket, VLAN) tetap, hanya serial_number ganti,
    # sehingga history signal dan log pelanggan tidak terputus (PRD 3.4.6).
    """
    ensure_writes_allowed()
    onu, pon = await _load(db, job)
    payload = job_payload(job)
    raw_serial = payload.get("serial_number")
    new_serial = normalize_serial(raw_serial) if isinstance(raw_serial, str) else ""
    if not new_serial:
        raise ValidationAppError("replace_onu requires serial_number")
    # Validasi token SEBELUM delete: serial tidak sah yang baru gagal di
    # builder authorize sesudah entry lama terhapus memutus layanan
    # pelanggan tanpa jalan pulih otomatis.
    if not is_valid_serial(new_serial):
        raise ValidationAppError("New serial number is invalid (token without spaces)")
    new_type = payload.get("onu_type")
    if new_type is not None and (not isinstance(new_type, str)
                                 or not is_valid_cli_token(new_type)):
        raise ValidationAppError("ONU type is invalid (token without spaces)")
    if await _serial_taken(db, onu.olt_id, new_serial, exclude_id=onu.id):
        raise ConflictError(f"ONU {new_serial} is already registered on this OLT")
    await _validate_reauthorize_prereqs(db, onu, pon, driver, need_free_index=False)
    old_serial = onu.serial_number
    if onu.onu_index is None:
        # Baris gagal ber-index kosong (mis. PON penuh saat authorize):
        # tidak ada entry perangkat yang dihapus, authorize memilih
        # index-nya sendiri (K6). Mengirim delete `:None` hanya
        # menghasilkan penolakan perangkat yang tak masuk akal.
        delete_result = DriverResult(
            success=True, raw_command="",
            raw_output="", message="ONU ID empty, delete step skipped")
    else:
        delete_result = await _delete_for_reauthorize(
            db, onu, driver, pon.slot, pon.port, onu.onu_index, job=job)
    if not delete_result.success:
        # Idempotensi yang sama seperti delete_onu: tujuan langkah hapus adalah
        # ONU tidak ada di perangkat. Bila perangkat menjawab sudah tidak ada,
        # itu sukses untuk langkah ini, bukan alasan menggagalkan replace.
        if is_absence_output(delete_result.raw_output or ""):
            delete_result = DriverResult(
                success=True, raw_command=delete_result.raw_command,
                raw_output=delete_result.raw_output,
                message="Already gone from the device (idempotent)")
    await _record(db, job, onu, "onu.replace.delete", delete_result)
    # Log delete di-commit di sini sebelum serial dimutasi (putaran
    # 182 C1): _record jalur sukses tidak commit, jadi tanpa commit
    # ini log delete hanya hidup di transaksi yang sama dengan
    # mutasi serial — kegagalan authorize yang meracuni sesi lalu
    # memaksa rollback pemulihan ikut membuang log delete, padahal
    # entry perangkat sudah terhapus dan jejaknya wajib bertahan.
    # Serial baru tetap belum ditulis: commit ini hanya memersist
    # log (baris ONU belum dimutasi pada titik ini). Ter-fencing
    # (269 C5): zombie berhenti sebelum mutasi serial; log
    # delete klaim pengganti adalah jejak yang berlaku.
    await _require_claim_owned(db, job)
    await db.commit()
    old_type = onu.onu_type
    old_mac, old_sw, old_hw = onu.mac_address, onu.software_version, onu.hardware_version
    # Id device ACS lama dipersist ke payload job sebelum
    # authorize (putaran 236 C3, pola fh_acl_snapshot): jalur
    # pick index authorize meng-commit serial baru +
    # genieacs_device_id=None, jadi worker yang mati sesudah
    # commit itu membuat retry membaca id lama sebagai None dan
    # cleanup device lama tidak pernah terantre. Penanda payload
    # bertahan melewati retry job yang sama; job replace baru
    # membaca id dari baris DB seperti biasa.
    _marker = payload.get("replace_old_genieacs_device_id")
    old_genieacs = _marker if isinstance(_marker, str) and _marker\
        else onu.genieacs_device_id
    if old_genieacs and _marker != old_genieacs:
        job.payload = {**payload,
                       "replace_old_genieacs_device_id": old_genieacs}
        # Ter-fencing (269 C5): commit zombie menimpa payload
        # klaim pengganti termasuk penanda penundaan/timeout-nya.
        await _require_claim_owned(db, job)
        await db.commit()
    onu_id_plain = onu.id
    onu.onu_type = payload.get("onu_type") or onu.onu_type
    try:
        # authorize_onu memakai onu.serial_number untuk perintah perangkat, jadi
        # serial baru dipakai SEMENTARA di objek (belum commit) selama authorize.
        onu.serial_number = new_serial
        onu.mac_address = None  # perangkat baru: MAC/versi lama tidak berlaku lagi
        onu.software_version = None
        onu.hardware_version = None
        # Device ACS lama milik ONU fisik lama: id-nya tidak boleh
        # menempel ke serial baru (aksi TR-069 bisa mengenai perangkat
        # lama). Resolusi berikutnya mencari ulang per serial baru.
        onu.genieacs_device_id = None
        onu.config_state = "configuring"
        authorize_result = await authorize_onu(db, job, driver)
    except Exception as exc:
        # Kembalikan serial lama DAN commit pemulihan ini. Dua jalur gagal harus
        # ditutup: (a) _record authorize sudah commit serial baru + failed —
        # pemulihan di sini menimpa kembali ke serial lama; (b) authorize gagal
        # sebelum _record (exception driver) sehingga belum ada commit — pemulihan
        # di sini menulis serial lama + failed sebagai keadaan buntu yang bisa
        # diperbaiki (resync meng-authorize ulang serial lama, delete menghapus
        # barisnya). Tanpa pemulihan ini, rollback worker di _fail akan membatalkan
        # pemulihan dan baris tetap terkunci serial baru. Pemulihan berjalan
        # lewat _recover_onu_after_failure (rollback + muat ulang + commit):
        # kegagalan IntegrityError balapan unik meracuni sesi, dan commit
        # langsung pada objek lama meledak PendingRollbackError (182 C1).
        # MAC/versi/tipe lama dipulihkan juga: perangkat lama masih
        # terpasang (authorize gagal), jadi datanya tetap berlaku dan
        # tidak boleh hilang permanen hanya karena replace gagal.
        # Entry perangkat bisa setengah terbuat ber-serial baru:
        # last_sync_at dikosongkan supaya auto-hapus tidak membuang
        # baris pelanggan ini sebelum operator memutuskan (D8).
        await _recover_onu_after_failure(db, onu_id_plain, {
            "serial_number": old_serial,
            "mac_address": old_mac,
            "software_version": old_sw,
            "hardware_version": old_hw,
            "genieacs_device_id": old_genieacs,
            "onu_type": old_type,
            "config_state": "failed",
            "last_sync_at": None,
        }, job=job)
        conflict = _recovery_conflict(exc, serial=new_serial)
        if conflict is not None:
            raise conflict from exc
        raise
    # Replace menghapus entry lama termasuk blok pon-onu-mng-nya:
    # konfigurasi perangkat turunan (port/WiFi/PPPoE/VoIP/mgmt-IP)
    # tidak terbawa oleh otorisasi baru, jadi kolom DB yang
    # mengklaimnya dikosongkan jujur dan dicatat (D8).
    onu.port_configs = None
    onu.pppoe_username = None
    onu.pppoe_password_enc = None
    onu.wan_mode = None
    onu.wan_ip_address = None
    onu.wan_vlan = None
    onu.mgmt_ip_mode = None
    onu.ip_address = None
    onu.service_vlan_ids = None
    onu.service_port_indices = None
    await log_activity(
        db, action="onu.replace.config_cleared", entity_type="onu",
        entity_id=str(onu.id), success=True, user_id=job.created_by,
        job_id=job.id, olt_id=onu.olt_id, onu_id=onu.id,
        after={"detail": "The old device configuration (port, WiFi, PPPoE, VoIP, "
               "management IP) is not carried over by replace and must be reapplied"})
    await db.execute(delete(UnconfiguredOnu).where(
        UnconfiguredOnu.olt_id == onu.olt_id,
        func.upper(UnconfiguredOnu.serial_number) == new_serial
    ))
    # Device ACS ONU fisik lama dibersihkan (putaran 214): id-nya
    # sudah dikosongkan dari baris, tetapi device-nya tertinggal
    # di ACS ber-IP manajemen lama dan bisa terikat ke ONU
    # berikutnya yang menerima IP yang sama.
    if old_genieacs:
        from app.services import tr069_service

        await tr069_service.enqueue_device_cleanup(
            db, olt_id=onu.olt_id, onu_id=onu.id,
            device_id=old_genieacs, created_by=job.created_by)
    # Flush eksplisit di dalam handler (A4): bentrok unik di sini
    # masuk pemetaan permanen _fail, bukan commit mark_success generik.
    await db.flush()
    return {"raw_command": f"{delete_result.raw_command} ; {authorize_result['raw_command']}"}

async def move_onu(db: AsyncSession, job: Job, driver: OltDriver) -> dict:
    """Pindah PON: hapus entry di PON asal lalu otorisasi serial yang
    sama di PON tujuan (urutan penuh yang sama dengan replace, D7).
    Urutan langsung lama hanya membuat entry tujuan tanpa menghapus
    asal dan tanpa menerapkan konfigurasi.

    # UNVERIFIED: uji di ONU test, sama seperti replace.
    """
    ensure_writes_allowed()
    onu, old_pon = await _load(db, job)
    target_id = payload_id(job_payload(job).get("pon_port_id"), "pon_port_id")
    target = await db.get(PonPort, target_id)
    if target is None or target.olt_id != onu.olt_id:
        raise NotFoundError("Target PON not found on this OLT")
    # Target == PON sekarang pada EKSEKUSI bukan konflik operator:
    # enqueue sudah menolak target yang sama dengan PON saat antre,
    # jadi keadaan ini hanya muncul bila baris DB sudah berpindah —
    # percobaan job ini sebelumnya yang mati sesudah commit pemilihan
    # index (pon_port_id + index + configuring ter-commit sebelum CLI
    # authorize selesai) atau move lain yang menyelesaikan tujuan
    # yang sama. Menjawab ConflictError permanen di sini membuat job
    # gagal padahal tujuannya tercapai/tercapai sebagian, dan baris
    # configuring ber-last_sync lama lalu di-auto-hapus sinkron
    # inventaris. Perlakukan sebagai lanjutkan: langkah hapus asal
    # dilewati (entry di target adalah entry kita sendiri, menghapus
    # berdasarkan index sekarang akan menghapus entry tujuan), dan
    # authorize idempoten memastikan entry di target benar-benar ada.
    resumed = target.id == onu.pon_port_id
    if not resumed:
        # Cek ulang PON down sebelum entry asal dihapus: oper_state
        # bisa berubah sesudah enqueue, dan provisioning yang
        # ditolak perangkat di PON down sesudah penghapusan membuat
        # pelanggan putus sampai resync manual. Kegagalan di sini
        # permanen dengan entry asal utuh; operator mengulang
        # move sesudah PON hidup. Jalur resumed tidak diblokir:
        # baris sudah di PON tujuan dan authorize idempotennya
        # adalah kelanjutan, bukan penghapusan baru.
        down_error = pon_move_down_error(target)
        if down_error is not None:
            raise CommandRejectedError(down_error)
        # Cek ulang invariant splitter-PON sebelum entry asal
        # dihapus: ikatan splitter bisa berubah sesudah enqueue
        # (update_splitter mengunci baris yang sama), dan pindah
        # yang mempertahankannya meninggalkan baris tak konsisten
        # yang ditolak setiap edit info berikutnya. Kegagalan di
        # sini permanen dengan entry perangkat utuh, sama seperti
        # prasyarat authorize ulang di bawah.
        conflict = await splitter_pon_conflict(db, onu, target.id)
        if conflict is not None:
            raise CommandRejectedError(conflict)
    device_used = await _validate_reauthorize_prereqs(
        db, onu, target, driver, need_free_index=not resumed)
    old_pon_id, old_index = onu.pon_port_id, onu.onu_index
    if not resumed and old_index is not None:
        # Kunci baris PON tujuan SEBELUM entry asal dihapus dan tahan
        # sampai klaim pick authorize ter-commit (authorize_onu
        # mengunci ulang baris yang sama dalam transaksi ini lalu
        # commit klaimnya; _record sukses tidak commit). Tanpa kunci
        # ini authorize ber-index eksplisit bisa mengklaim slot bebas
        # terakhir selagi CLI delete berjalan, atau kapasitas
        # diturunkan di jendela yang sama: pick gagal sesudah entry
        # asal terhapus dan pelanggan putus sampai resync manual
        # (putaran 109). Index bebas dihitung ulang di bawah kunci
        # dari sisi DB; sisi perangkat hanya berubah lewat job tulis
        # lain yang klaim DB-nya terlihat di hitungan ini.
        locked = await db.scalar(select(PonPort).where(
            PonPort.id == target.id).with_for_update()
            .execution_options(populate_existing=True))
        if locked is not None:
            target = locked
        fresh_olt = await db.scalar(select(Olt).where(
            Olt.id == onu.olt_id).execution_options(populate_existing=True))
        capacity = pon_capacity(target, fresh_olt)\
            if fresh_olt is not None else getattr(target, "max_onus", None) or 0
        db_used = (await db.execute(select(Onu.onu_index).where(
            Onu.pon_port_id == target.id, Onu.onu_index.is_not(None),
            Onu.deleted_at.is_(None), Onu.id != onu.id))).scalars().all()
        used = set(device_used)
        used.update(i for i in db_used if i is not None)
        if pick_free_onu_index(sorted(used), capacity) is None:
            raise CommandRejectedError(
                f"PON {target.slot}/{target.port} full")
    if resumed:
        delete_result = DriverResult(
            success=True, raw_command="", raw_output="",
            message="The row is already on the target PON; delete step skipped, "
                    "authorization continued")
    elif old_index is None:
        delete_result = DriverResult(
            success=True, raw_command="", raw_output="",
            message="ONU ID empty, delete step skipped")
    else:
        delete_result = await _delete_for_reauthorize(
            db, onu, driver, old_pon.slot, old_pon.port, old_index, job=job)
    if not delete_result.success:
        if is_absence_output(delete_result.raw_output or ""):
            delete_result = DriverResult(
                success=True, raw_command=delete_result.raw_command,
                raw_output=delete_result.raw_output,
                message="Already gone from the device (idempotent)")
        else:
            await _record(db, job, onu, "onu.move.delete", delete_result)
    await _record(db, job, onu, "onu.move.delete", delete_result)
    onu_id_plain = onu.id
    job_id_plain = job.id
    job_created_by = job.created_by
    try:
        onu.pon_port_id = target.id
        if not resumed:
            onu.onu_index = None
        # Lanjut: index hasil pilihan percobaan sebelumnya dipertahankan
        # supaya authorize menverifikasi entry pada index yang sama
        # (entry-exists ber-serial cocok), bukan memilih index baru dan
        # membuat entry kedua untuk serial yang sama.
        onu.config_state = "configuring"
        authorize_result = await authorize_onu(db, job, driver)
    except Exception as exc:
        # Pemulihan tahan sesi teracuni (182 C1, pola replace): commit
        # langsung pada objek lama meledak PendingRollbackError bila
        # authorize gagal IntegrityError balapan unik index pada
        # commit klaimnya, dan baris tertinggal configuring di PON
        # tujuan ber-last_sync lama — persis keadaan yang di-auto-
        # hapus sinkron inventaris. Rollback pemulihan membuang log
        # delete yang belum commit (kunci PON tujuan menahan commit
        # awal di jalur ini, putaran 109), jadi log itu dicatat ulang
        # di transaksi pemulihan bila belum ada untuk job ini:
        # entry asal sudah terhapus di perangkat dan jejaknya wajib
        # bertahan. Bila _record authorize sudah commit log delete
        # itu, hitungannya mencegah duplikat.
        async def _relog_delete(fresh_onu):
            existing = await db.scalar(select(func.count(ActivityLog.id)).where(
                ActivityLog.job_id == job_id_plain,
                ActivityLog.action == "onu.move.delete"))
            if not existing:
                await log_activity(
                    db, action="onu.move.delete", entity_type="onu",
                    entity_id=str(fresh_onu.id),
                    success=delete_result.success,
                    user_id=job_created_by, job_id=job_id_plain,
                    olt_id=fresh_onu.olt_id, onu_id=fresh_onu.id,
                    raw_command=delete_result.raw_command,
                    raw_output=delete_result.raw_output)

        await _recover_onu_after_failure(db, onu_id_plain, {
            "pon_port_id": old_pon_id,
            "onu_index": old_index,
            "config_state": "failed",
            "last_sync_at": None,
        }, extra=_relog_delete, job=job)
        conflict = _recovery_conflict(exc, onu_index=old_index)
        if conflict is not None:
            raise conflict from exc
        raise
    onu.port_configs = None
    onu.pppoe_username = None
    onu.pppoe_password_enc = None
    onu.wan_mode = None
    onu.wan_ip_address = None
    onu.wan_vlan = None
    onu.mgmt_ip_mode = None
    onu.ip_address = None
    onu.service_vlan_ids = None
    onu.service_port_indices = None
    await log_activity(
        db, action="onu.move.config_cleared", entity_type="onu",
        entity_id=str(onu.id), success=True, user_id=job.created_by,
        job_id=job.id, olt_id=onu.olt_id, onu_id=onu.id,
        after={"detail": "The old device configuration (port, WiFi, PPPoE, VoIP, "
               "management IP) is not carried over by the PON move and must be reapplied"})
    await db.flush()
    return {"raw_command": f"{delete_result.raw_command} ; {authorize_result['raw_command']}"}


async def restore_factory(db: AsyncSession, job: Job, driver: OltDriver) -> dict:
    # UNVERIFIED: uji di ONU test — tidak ada transkrip CLI restore-factory ZTE di repo,
    # perintahnya disusun mengikuti pola pon-onu-mng. JANGAN dijalankan ke OLT produksi
    # sebelum diverifikasi di ONU test.
    ensure_writes_allowed()
    onu, pon = await _load_positioned(db, job)
    await _require_position_serial(driver, pon, onu)
    result = await driver.restore_factory(pon.slot, pon.port, onu.onu_index)
    await _record(db, job, onu, "onu.restore_factory", result)
    # Perangkat sudah kembali ke setelan pabrik: DB tidak boleh lagi mengklaim
    # config success dengan paket/VLAN seolah masih terpasang. Tandai failed
    # supaya operator jelas harus resync, dan sync tidak menganggapnya sehat.
    # (Retry restore sendiri TIDAK dibuat idempoten: tidak ada penanda perangkat
    # yang membedakan "restore job ini sudah jalan" dari "restore manual di
    # antaranya", jadi retry buta bisa menghapus hasil resync manual — lihat laporan.)
    onu.config_state = "failed"
    onu.service_vlan_ids = []
    # Setelan pabrik menghapus konfigurasi port perangkat: catatan terakhir
    # ditulis Nexfiber tidak boleh lagi diklaim sebagai konfigurasi saat ini.
    onu.port_configs = None
    return _result(result)

# --- Diagnostik Detail ONU: Status / Running config / Info SW -----------------------
# Read-only ke OLT (tidak lewat ensure_writes_allowed) tapi tetap lewat job karena setiap
# aksi yang menyentuh OLT = job (AGENTS.md) dan satu sesi CLI per OLT dijaga worker.

DIAGNOSTIC_JOBS = {
    "status": "read_onu_status",
    "running": "read_onu_running_config",
    "software": "read_onu_software",
}
# Hanya view "running" yang memuat kredensial pelanggan (PPPoE/ACS/WiFi/SNMP ONU) —
# dibatasi role manager pada OLT dalam scope-nya. Dua view lain tidak memuat kredensial.
MANAGER_ONLY_VIEWS = {"running"}


async def enqueue_diagnostic(db: AsyncSession, serial: str, view: str, user: User) -> int:
    """POST /api/onus/{serial}/diagnostics — debounce PER-ONU, bukan per view.

    Sebelumnya hanya view yang sama yang di-debounce, sehingga view berbeda bisa
    berjalan bersamaan lewat tab kedua/API langsung dan menumpuk sesi CLI ke OLT
    yang sama. Sekarang: bila ada SATU PUN job diagnostik (status/running/software)
    yang masih pending/running untuk ONU ini, permintaan view yang SAMA
    mengembalikan job aktif itu (UI menontonnya sampai selesai), sedangkan view
    BERBEDA dijawab 409 sampai job pertama selesai.
    Risiko yang disadari: view berbeda yang sah ikut tertahan sampai job pertama
    selesai — itu diniatkan (frontend sudah memblokir semua tombol diagnostik
    selama satu diagnostik berjalan; backend kini selaras, bukan lebih ketat dari
    UI). Job aktif ketiga tipe dibaca satu query `active_for_onu`.
    RBAC dicek DI SINI (bukan hanya di router) supaya aturannya ikut ke semua pemanggil:
    scope OLT lewat resolusi ramping (di luar scope = 404), lalu role untuk
    view sensitif (403).
    """
    if view not in DIAGNOSTIC_JOBS:
        raise ValidationAppError(f"Diagnostic view {short_repr(view)} is unknown")
    # Resolusi ramping satu query (putaran 54): diagnostik hanya butuh
    # id/olt_id/onu_index, bukan baris detail sembilan join + entitas
    # Olt penuh yang dulu dibaca _get_row + _require_olt_active per klik.
    targets, ambiguous = await _resolve_enqueue_targets(db, [serial], user)
    onu = _enqueue_target_or_raise(targets, ambiguous, serial)
    _require_olt_state(await _olt_states(db, {onu.olt_id}), onu.olt_id)
    if view in MANAGER_ONLY_VIEWS and user.role not in MANAGERS:
        raise ForbiddenError("Your role may not open the ONU running-config")
    # Diagnostik baca-saja hanya butuh posisi ONU di perangkat (onu_index).
    # config_state failed tidak boleh memblokir pembacaan ONU yang terbukti
    # ada di perangkat (bukti produksi 2026-12-03: resync gagal membuat ONU
    # online tidak bisa Get Status); gate tulis tetap menuntut success.
    if onu.onu_index is None:
        raise ConflictError(f"ONU {serial} is not provisioned yet")
    job_type = DIAGNOSTIC_JOBS[view]
    # Debounce per ONU dibuat atomik (putaran 20): kunci advisory
    # transaksi per onu_id menahan permintaan bersamaan sampai yang
    # pertama commit, jadi cek aktif di bawah tidak bisa dilewati dua
    # transaksi sekaligus untuk view berbeda.
    await job_service.diagnostic_xact_lock(db, onu.id)
    active = await job_repo.active_for_onu(db, onu.id, tuple(DIAGNOSTIC_JOBS.values()))
    if active is not None:
        active_id, active_type = active
        if active_type == job_type:
            # View sama masih antre/berjalan (klik ulang, tab kedua, atau
            # halaman dimuat ulang sehingga UI kehilangan id job): kembalikan
            # job aktif itu untuk ditonton UI, pola yang sama dengan pemicu
            # manual job sinkron di olt_service. Tanpa ini operator menerima
            # 409 berulang tanpa jalan melihat hasil bacaan yang sedang jalan
            # (terukur produksi 2026-12-03: 8 kali POST 409 dalam 2 menit).
            await db.rollback()
            return active_id
        raise ConflictError("A diagnostic request for this ONU is still being processed")
    # max_attempts=1: pembacaan ini dipicu manual dan read-only, jadi retry otomatis tidak
    # berguna — penggunanya ada di depan layar dan bisa klik lagi. Dengan 3 percobaan
    # (backoff 30s + 60s) satu klik yang gagal menahan tombol ~90 detik dan sepanjang itu
    # klik berikutnya dijawab 409 "Pembacaan untuk ONU ini masih berjalan" (terukur: job
    # 6082/6085, 91 detik antre, 3 percobaan). Kegagalan nyata lebih baik tampil langsung.
    try:
        job = await job_service.enqueue(db, job_type, olt_id=onu.olt_id, onu_id=onu.id,
                                        payload={"view": view}, created_by=user.id,
                                        max_attempts=1)
    except ConflictError:
        # Kalah balapan indeks unik (jalur tanpa kunci advisory):
        # kembalikan job aktif view yang sama untuk ditonton, bukan 409.
        await db.rollback()
        active = await job_repo.active_for_onu(db, onu.id, tuple(DIAGNOSTIC_JOBS.values()))
        if active is not None and active[1] == job_type:
            return active[0]
        raise ConflictError("A diagnostic request for this ONU is still being processed") from None
    await db.commit()
    return job.id


async def _run_diagnostic(db: AsyncSession, job: Job, driver: OltDriver, view: str) -> dict:
    onu, pon = await _load_positioned(db, job)
    identity = _position_identity(onu)
    fetch = {
        "status": driver.fetch_onu_status_report,
        "running": driver.fetch_onu_running_config,
        "software": driver.fetch_onu_software_report,
    }[view]
    report = await fetch(pon.slot, pon.port, onu.onu_index)
    # Verifikasi serial posisi sebelum output ditampilkan atau
    # disinkronkan (putaran 104 D1): mismatch gagal jujur tanpa
    # output, unverified menahan sinkron WAN di bawah.
    verdict = _position_serial_verdict(
        getattr(report, "serial_number", None), onu)
    # Jejak akses dicatat (siapa membuka apa, kapan) TANPA isi output: running-config
    # memuat kredensial pelanggan dan activity_logs ikut ke backup.
    await log_activity(
        db, action=f"onu.read_{view}", entity_type="onu", entity_id=str(onu.id), success=True,
        user_id=job.created_by, job_id=job.id, olt_id=onu.olt_id, onu_id=onu.id,
        raw_command=report.raw_command,
        after={"lines": report.output.count("\n") + 1 if report.output else 0},
    )
    # Sinkron WAN hanya pada serial terverifikasi cocok: verdict
    # legacy (label serial absen) bukan bukti blok config milik ONU
    # ini, dan mengadopsi PPPoE/VLAN-nya bisa menulis kredensial
    # pelanggan lain ke baris ini (putaran 107 D2). Laporan tetap
    # dikembalikan untuk legacy/unverified.
    if view == "running" and verdict == "ok"\
            and await _identity_unchanged(db, onu, identity):
        management = await onu_repo.management_vlan_numbers(
            db, onu.olt_id)
        _sync_wan_from_running(onu, report.output, management)
    return {"view": report.view, "output": report.output, "raw_command": report.raw_command}


def _sync_wan_from_running(onu: Onu, output: str, management: set[int]) -> None:
    """Sinkronkan kolom WAN ONU dari running-config yang baru dibaca (DB jadi cache terbaru).

    Dua hal yang diambil: VLAN WAN (`flow 1 ... vlan N`) dan PPPoE. Masing-masing hanya
    menulis bila device memang melaporkannya; yang tidak ada dibiarkan apa adanya
    (bukan di-NULL-kan, bukan ditebak). Aturan: WAN = VLAN yang BUKAN ditandai management.
    """
    found = parse_pppoe(output)
    vlan = wan_vlan_not_management(parse_wan_vlan(output), parse_management_ip(output), management)
    if vlan is not None:
        onu.wan_vlan = vlan
    if found is None or found == PPPOE_UNREADABLE:
        # Baris PPPoE ada tetapi pasangan tidak terbaca utuh: kolom
        # PPPoE lama dipertahankan utuh. Sentinel tidak boleh menulis
        # username kosong atau memaksa mode PPPoE.
        return
    user, password = found
    if len(user) > 100:
        # Username melebihi lebar kolom tidak bisa disimpan utuh:
        # memotongnya menyimpan kredensial yang salah. Tahan pasangan
        # seperti tidak terbaca utuh, sama seperti jalur inventaris.
        return
    onu.wan_mode, onu.onu_mode, onu.pppoe_username = "pppoe", "routing", user
    # Username perangkat tanpa token password berarti pasangan lama
    # tidak dipertahankan: username baru tidak dicampur password lama.
    onu.pppoe_password_enc = encrypt_secret(password) if password else None


async def read_onu_status(db: AsyncSession, job: Job, driver: OltDriver) -> dict:
    return await _run_diagnostic(db, job, driver, "status")


async def read_onu_running_config(db: AsyncSession, job: Job, driver: OltDriver) -> dict:
    """Output utuh tanpa penyamaran, hanya untuk role manager (dicek saat enqueue).

    Dicek ulang di sisi job supaya job yang dibuat lewat jalur lain tetap tunduk.
    """
    creator = await db.get(User, job.created_by) if job.created_by else None
    if creator is None or creator.role not in MANAGERS:
        raise ForbiddenError("The job creator role may not open the ONU running-config")
    return await _run_diagnostic(db, job, driver, "running")


async def read_onu_software(db: AsyncSession, job: Job, driver: OltDriver) -> dict:
    return await _run_diagnostic(db, job, driver, "software")
