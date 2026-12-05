"""ONU operations. API side: cached reads from DB + enqueue jobs (one commit). Worker side:
OLT writes, each logged with raw_command/raw_output; ALLOW_WRITE_COMMANDS=false refuses all
of them (PRD X.4).
"""

import csv
import io
import logging
import re
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import delete, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.changes import changed_after, effective_changes
from app.core.config import settings
from app.core.exceptions import (
    AppError,
    CommandRejectedError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
    NotSupportedError,
    ValidationAppError,
    integrity_constraint,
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
from app.core.payload_int import job_payload, payload_id
from app.core.profile_name import clean_profile_name
from app.core.rbac import (
    MANAGERS,
    owner_scope_id,
    require_olt_filter,
    require_olt_filters,
    scope_olt_ids,
    scoped,
)
from app.core.serial import is_valid_cli_token, is_valid_serial
from app.core.serial import normalize_serial as _normalize_serial
from app.core.security import decrypt_secret, encrypt_secret
from app.core.signal import BUCKETS, rx_bucket, valid_rx_dbm
from app.drivers.base import OltDriver
from app.drivers.errors import is_absence_output, result_error
from app.drivers.onu_report import PPPOE_UNREADABLE, parse_management_ip, parse_pppoe, parse_wan_vlan, wan_vlan_not_management
from app.drivers.zte_onu_actions import validate_cli_text
from app.drivers.types import AuthorizeRequest, DriverResult, ModifyRequest
from app.models.job import Job
from app.models.olt import Olt, PonPort, pon_capacity
from app.models.onu import Onu
from app.models.onu_preset import OnuPreset
from app.models.onu_type import OnuType
from app.models.splitter import Splitter
from app.models.zone import Zone
from app.models.speed_profile import SpeedProfile
from app.models.unconfigured_onu import UnconfiguredOnu
from app.models.user import User
from app.models.vlan import Vlan
from app.repositories import job_repo, olt_repo, onu_repo
from app.repositories.activity_log_repo import log_activity
from app.schemas.base import check_coordinate_pair
from app.schemas.onu import (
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
from app.services.onu_device_metadata import classify_service_vlans, parse_device_description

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
# Peringkat keburukan status untuk agregasi bucket: status terburuk
# bucket yang tampil, supaya StatusStrip frontend tetap menampilkan
# LOS pada bucket yang memuat kejadian LOS. dying_gasp di atas
# power_off sebagai penentu seri deterministik di kelompok yang sama.
_SIGNAL_STATUS_RANK = {
    "online": 1, "unknown": 2, "offline": 3,
    "power_off": 4, "dying_gasp": 5, "los": 6,
}
# Nilai sah filter daftar Configured, cermin Literal router
# (state/status): service menegakkannya lagi supaya pemanggil
# non-router tidak bisa menyelundupkan nilai di luar enum ke query.
_SEARCH_STATES = frozenset({"online", "down", "rx_warn", "not_configured"})
_ONU_STATUS_VALUES = frozenset(_SIGNAL_STATUS_RANK)
BULK_MAX = 200  # batas aksi massal tabel Configured; cukup besar untuk satu halaman penuh
CSV_MAX = 50_000  # batas baris export, menjaga memori API tetap terbatas


def normalize_serial(serial: str) -> str:
    """Alias kompatibilitas: definisi kanonisnya di app.core.serial, dipakai
    bersama repository supaya jalur trafik tidak melewatkan normalisasi."""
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
    return "uq_onus_customer_id_active" in constraint \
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
            return ConflictError(f"Customer ID {customer_id} is already used")
        if "uq_onu_olt_serial" in name:
            return ConflictError(f"ONU {serial} is already registered")
        if "uq_onu_ponport_index" in name:
            return ConflictError(f"ONU ID {onu_index} is already used on this PON")
        if "uq_onu_splitter_port" in name:
            return ConflictError(
                f"Port splitter {splitter_port} sudah dipakai ONU lain")
        return None
    if is_fk_violation(exc):
        for token, message in (
            ("splitter_id", "Splitter tidak ditemukan"),
            ("zone_id", "Zone tidak ditemukan"),
            ("vlan_id", "VLAN tidak ditemukan untuk OLT ini"),
            ("speed_profile_id", "Speed profile tidak ditemukan untuk OLT ini"),
            ("preset_id", "Preset tidak ditemukan"),
            ("onu_type_id", "Tipe ONU tidak ditemukan"),
            ("pon_port_id", "Port PON tidak ditemukan"),
            ("olt_id", "OLT tidak ditemukan"),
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
        meta = parse_device_description(onu.description)
        zone_name = zone_name or meta.zone
        splitter_name = splitter_name or meta.splitter
    wanted = fields if fields is not None else OnuDetail.model_fields
    data = {c: getattr(onu, c) for c in wanted if hasattr(onu, c)}
    if "ip_address" in wanted:
        data["ip_address"] = str(onu.ip_address) if onu.ip_address else None
    if "wan_ip_address" in wanted:
        data["wan_ip_address"] = str(onu.wan_ip_address) if onu.wan_ip_address else None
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
                      onu_types: list[str] | None = None) -> tuple[list[OnuRow], int]:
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
        onu_types=onu_types)
    if size is None:
        # Tidak ada hasil tak terbatas: pemanggil tanpa ukuran halaman
        # dibatasi plafon ekspor yang sama.
        size = CSV_MAX
    await _validate_olt_filters(db, user, olt_id=olt_id, olt_ids=olt_ids,
                                pon_port_id=pon_port_id)
    await _validate_master_filters(db, user, filters)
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
                             onu_types: list[str] | None = None) -> dict:
    """Validasi filter pencarian ONU + bentuk dict filter repository.

    Satu definisi untuk daftar Configured (search_onus) dan ekspor CSV
    streaming (open_csv_export): filter yang ditolak di daftar tidak
    boleh lolos di ekspor, dan sebaliknya."""
    # Satu tanda "-" di depan berarti menurun; bentuk lama
    # lstrip("-") menerima "--serial" sebagai menurun diam-diam,
    # padahal kontrak sortir hanya mengenal satu tanda.
    sort_name = sort[1:] if sort.startswith("-") else sort
    if sort_name not in onu_repo.SORT_COLUMNS:
        raise ValidationAppError(f"Urutan sortir tidak dikenal: '{sort}'")
    for bucket in signal or []:
        if bucket not in BUCKETS:
            raise ValidationAppError(f"Bucket sinyal tidak dikenal: '{bucket}'")
    # Router membatasi state/status dengan Literal, tetapi service
    # adalah gerbang terakhir bagi pemanggil non-router: state tak
    # dikenal sebelumnya diabaikan diam-diam (daftar tanpa saringan)
    # dan status di luar enum onu_status meledak DataError 500 saat
    # dibandingkan ke kolom enum Postgres. Keduanya 422 di sini.
    if state is not None and state not in _SEARCH_STATES:
        raise ValidationAppError(f"Filter state tidak dikenal: '{state}'")
    for value in status or []:
        if value not in _ONU_STATUS_VALUES:
            raise ValidationAppError(f"Filter status tidak dikenal: '{value}'")
    # Id tunggal warisan (bukan jalur router multi-nilai) sama-sama
    # wajib muat di BIGINT: nilai di luar rentang sebelumnya lolos
    # ke perbandingan kolom dan meledak DataError 500.
    for label, single in (("olt_id", olt_id), ("pon_port_id", pon_port_id),
                          ("vlan_id", vlan_id), ("zone_id", zone_id),
                          ("splitter_id", splitter_id),
                          ("download_speed_profile_id",
                           download_speed_profile_id),
                          ("upload_speed_profile_id",
                           upload_speed_profile_id)):
        if single is not None and not 1 <= int(single) <= 2**63 - 1:
            raise ValidationAppError(f"Filter {label} tidak sah: '{single}'")
    # Id filter harus muat di BIGINT Postgres: isdigit saja menerima
    # string 30 digit, dan int()-nya meledak DataError 500 saat query
    # IN membandingkannya dengan kolom bigint. Tolak sebagai 422.
    for value in olt_ids or []:
        if not 1 <= int(value) <= 2**63 - 1:
            raise ValidationAppError(f"Filter olt_id tidak sah: '{value}'")
    for label, values in (("vlan_id", vlan_ids), ("zone_id", zone_ids),
                          ("splitter_id", splitter_ids),
                          ("download_speed_profile_id", download_speed_profile_ids),
                          ("upload_speed_profile_id", upload_speed_profile_ids)):
        for value in values or []:
            # isdigit() menerima digit Unicode (mis. "²") yang ditolak
            # int() dengan ValueError 500; batasi ke digit ASCII.
            text = str(value)
            # Panjang dibatasi sebelum int(): string digit di atas
            # 4300 karakter menabrak batas konversi int Python dan
            # meledak ValueError 500 sebelum perbandingan BIGINT.
            if text.lower() != "none" and not (
                    text.isascii() and text.isdigit() and len(text) <= 19
                    and 1 <= int(text) <= 2**63 - 1):
                raise ValidationAppError(f"Filter {label} tidak sah: '{value}'")
    return dict(
        q=clean_search_term(q), olt_id=olt_id, pon_port_id=pon_port_id,
        state=state,
        download_speed_profile_id=download_speed_profile_id,
        upload_speed_profile_id=upload_speed_profile_id,
        signal=signal, status=status, vlan_id=vlan_id,
        zone_id=zone_id, splitter_id=splitter_id, onu_type=onu_type,
        olt_ids=olt_ids, vlan_ids=vlan_ids, zone_ids=zone_ids,
        splitter_ids=splitter_ids,
        download_speed_profile_ids=download_speed_profile_ids,
        upload_speed_profile_ids=upload_speed_profile_ids,
        onu_types=onu_types,
    )


async def _validate_olt_filters(db: AsyncSession, user: User, *,
                                olt_id: int | None = None,
                                olt_ids: list[int] | None = None,
                                pon_port_id: int | None = None) -> None:
    """Filter OLT/PON eksplisit wajib nyata dalam scope (404).

    _validate_search_filters hanya memeriksa bentuk id (bigint);
    keberadaannya belum pernah dicek, jadi filter OLT hantu atau
    milik tenant lain menjawab daftar/ekspor kosong seolah tidak ada
    ONU yang cocok. Satu definisi untuk daftar Configured dan
    ekspor CSV, pola yang sama dengan daftar VLAN/speed profile.
    PON port dinilai lewat OLT pemiliknya dalam scope yang sama."""
    scope = scope_olt_ids(user)
    ids = list(olt_ids or [])
    if olt_id is not None:
        ids.append(olt_id)
    await require_olt_filters(db, ids, scope)
    if pon_port_id is not None:
        stmt = scoped(select(PonPort.id).where(PonPort.id == pon_port_id),
                      PonPort.olt_id, scope)
        if await db.scalar(stmt) is None:
            raise NotFoundError("PON port tidak ditemukan")


def _master_filter_ids(values, single) -> list[int]:
    """Id numerik satu filter master dari bentuk multi + tunggal.

    Nilai "none" (kolom belum terisi) bukan id dan dilewati; bentuk
    digitnya sudah divalidasi _validate_search_filters, jadi int()
    di sini aman. Urut menaik supaya pesan 404 deterministik."""
    ids = {int(str(v)) for v in values or [] if str(v).lower() != "none"}
    if single is not None:
        ids.add(int(single))
    return sorted(ids)


async def _validate_master_filters(db: AsyncSession, user: User,
                                   filters: dict) -> None:
    """Filter master eksplisit wajib menunjuk baris yang terlihat pemanggil.

    Kelas A1 yang sama dengan filter OLT/PON di atas, untuk filter
    master Configured (VLAN, zone, splitter, profil kecepatan):
    id hantu atau milik tenant lain sebelumnya menjawab daftar/
    ekspor kosong seolah tidak ada ONU yang cocok. Kini 404, sama
    seperti endpoint master satuannya. Visibilitas mengikuti daftar
    master masing-masing (sumber dropdown filter): VLAN/profil
    global-atau-scope tanpa baris zombie OLT terhapus
    (onu_repo._global_or_scoped, tanpa saringan is_active supaya
    profil/VLAN nonaktif yang masih dirujuk ONU tetap bisa
    difilter), zone/splitter owner-scoped. Profil dinilai per arah
    filternya: id profil unggah pada filter unduh bukan profil
    unduh yang ada. Satu query per jenis master yang terisi;
    filter kosong tidak menambah query."""
    scope = scope_olt_ids(user)
    owner = owner_scope_id(user)
    checks: list[tuple[str, list[int], object]] = []
    vlan_ids = _master_filter_ids(filters.get("vlan_ids"),
                                  filters.get("vlan_id"))
    if vlan_ids:
        checks.append(("VLAN", vlan_ids, onu_repo._global_or_scoped(
            select(Vlan.id), Vlan.olt_id, None, scope
        ).where(Vlan.id.in_(vlan_ids))))
    zone_ids = _master_filter_ids(filters.get("zone_ids"),
                                  filters.get("zone_id"))
    if zone_ids:
        stmt = select(Zone.id).where(Zone.id.in_(zone_ids))
        if owner is not None:
            stmt = stmt.where(Zone.owner_id == owner)
        checks.append(("Zone", zone_ids, stmt))
    splitter_ids = _master_filter_ids(filters.get("splitter_ids"),
                                      filters.get("splitter_id"))
    if splitter_ids:
        stmt = (select(Splitter.id)
                .outerjoin(Zone, Splitter.zone_id == Zone.id)
                .where(Splitter.id.in_(splitter_ids)))
        if owner is not None:
            stmt = stmt.where(Zone.owner_id == owner)
        checks.append(("Splitter", splitter_ids, stmt))
    for direction, label, values, single in (
            ("download", "Profil kecepatan unduh",
             filters.get("download_speed_profile_ids"),
             filters.get("download_speed_profile_id")),
            ("upload", "Profil kecepatan unggah",
             filters.get("upload_speed_profile_ids"),
             filters.get("upload_speed_profile_id"))):
        profile_ids = _master_filter_ids(values, single)
        if profile_ids:
            checks.append((label, profile_ids, onu_repo._global_or_scoped(
                select(SpeedProfile.id), SpeedProfile.olt_id, None, scope
            ).where(SpeedProfile.id.in_(profile_ids),
                    SpeedProfile.direction == direction)))
    for label, ids, stmt in checks:
        found = set(await db.scalars(stmt))
        missing = [i for i in ids if i not in found]
        if missing:
            raise NotFoundError(f"{label} {missing[0]} tidak ditemukan")


async def _get_row(db: AsyncSession, serial: str, user: User):
    # Normalisasi di sini (satu tempat) supaya semua pemanggil — satuan, bulk,
    # diagnostik, refresh — membandingkan bentuk kanonis, bukan ejaan mentah.
    row = await onu_repo.get_row_by_serial(db, normalize_serial(serial),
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
    (putaran 54)."""
    return await onu_repo.resolve_enqueue_targets(db, serials, scope_olt_ids(user))


def _enqueue_target_or_raise(targets, ambiguous, serial: str):
    """Target satu serial dari hasil resolusi massal, galat yang sama
    dengan _get_row lama: ambigu ditolak jujur (pesan memakai serial
    kanonis seperti yang diterima get_row_by_serial dari _get_row),
    tidak ditemukan 404 dengan ejaan pemanggil."""
    canonical = normalize_serial(serial)
    if canonical in ambiguous:
        raise ValidationAppError(
            f"Serial {canonical} terdaftar di lebih dari satu OLT; "
            "buka ONU-nya dari daftar Configured (tautan per id)")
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
        raise ConflictError(f"OLT {olt_id} nonaktif; aktifkan dulu sebelum antre job")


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
        raise ConflictError(f"OLT {olt_id} nonaktif; aktifkan dulu sebelum antre job")
    return olt


def _check_onu_job_gate_values(*, config_state: str, onu_index: int | None,
                               authorize_active: bool, job_type: str) -> None:
    """Aturan gerbang config_state per job dari nilai polos (satu definisi).

    Dipisah dari query-nya supaya jalur bulk menilai gerbang dari
    potret resolusi massal (satu query job aktif untuk semua kandidat
    configuring) tanpa menembak exists_active_for_onu per baris, dan
    supaya nilai yang dinilai tidak ikut kedaluwarsa rollback item
    sebelumnya."""
    if job_type == "resync_onu":
        if config_state not in ("success", "failed"):
            raise ConflictError("ONU is not provisioned yet")
    elif job_type == "delete_onu":
        if config_state == "initial":
            raise ConflictError("ONU is not provisioned yet")
        if config_state == "configuring" and authorize_active:
            raise ConflictError("Authorize untuk ONU ini masih berjalan")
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
    """`onus.service_vlan_ids` (nomor VLAN perangkat) + nama/tipe dari master VLAN.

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
    clean = [n for n in numbers
             if isinstance(n, int) and not isinstance(n, bool) and 1 <= n <= 4094]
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
    kosong supaya default tidak pernah tersamar sebagai hasil baca perangkat.
    """
    if detail.onu_mode in (None, ""):
        detail.onu_mode, detail.onu_mode_source = DEFAULT_ONU_MODE, "default"
    if detail.wan_mode in (None, ""):
        detail.wan_mode, detail.wan_mode_source = DEFAULT_WAN_MODE, "default"


async def get_onu_by_id(db: AsyncSession, onu_id: int, user: User) -> OnuDetail:
    """Detail berkunci id DB (pintu masuk halaman Detail ONU).

    Id menentukan baris secara pasti, jadi jalur ini tidak ikut ditolak
    ambiguitas serial kembar antar-OLT seperti jalur berkunci serial."""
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
    # ONU TR-069 aplikasi: Mode ONU dan Setup WAN sinkron dari pohon
    # ACS perangkat (keputusan pemilik 2026-12-04), bukan default.
    # Nilai terbaca disimpan ke DB supaya daftar dan pencarian ikut
    # sinkron; ACS tidak terbaca berarti jatuh ke default jujur.
    if row[0].config_method == "tr069":
        from app.services import tr069_service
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
            if tr069_service.apply_derived_wan(row[0], derived):
                await db.commit()
    _apply_mode_defaults(detail)
    # Password PPPoE = kredensial pelanggan: sama seperti running-config, manager saja.
    if row[0].pppoe_password_enc and user.role in MANAGERS:
        try:
            detail.pppoe_password = decrypt_secret(row[0].pppoe_password_enc)
        except Exception:
            detail.pppoe_password = None
    return detail

def _signal_bucket_start(sampled_at: datetime, bucket: timedelta) -> datetime:
    """Awal bucket selaras epoch (sama seperti date_bin(origin=epoch)
    pada histori trafik): batas bucket stabil antar-refresh."""
    ts = sampled_at if sampled_at.tzinfo is not None \
        else sampled_at.replace(tzinfo=UTC)
    return _SIGNAL_EPOCH + ((ts - _SIGNAL_EPOCH) // bucket) * bucket


def _worst_signal_status(statuses) -> str:
    return max(statuses, key=lambda s: _SIGNAL_STATUS_RANK.get(s, 2))


def aggregate_signal_points(rows: list, bucket: timedelta) -> list[SignalPoint]:
    """Gabung baris histori sinyal mentah menjadi satu titik per bucket.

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
        tx = [float(r.tx_power_dbm) for r in group
              if r.tx_power_dbm is not None]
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
    # 422, bukan KeyError 500 dari SIGNAL_RANGES[range_].
    if range_ not in SIGNAL_RANGES:
        raise ValidationAppError(f"Rentang histori sinyal tidak dikenal: '{range_}'")
    # Hanya id yang dibutuhkan: resolusi ramping satu kolom, bukan
    # baris detail sembilan join (semantik serial sama).
    onu_id = await onu_repo.get_onu_id_by_serial(db, serial, scope_olt_ids(user))
    if onu_id is None:
        raise NotFoundError(f"ONU {serial} not found")
    since = datetime.now(UTC) - SIGNAL_RANGES[range_]
    bucket = SIGNAL_BUCKETS[range_]
    if bucket is None:
        rows = await onu_repo.signal_history(db, onu_id, since)
        return [SignalPoint(sampled_at=r.sampled_at,
                            rx_power_dbm=r.rx_power_dbm,
                            tx_power_dbm=r.tx_power_dbm,
                            olt_rx_power_dbm=r.olt_rx_power_dbm,
                            status=r.status, source=r.source)
                for r in rows]
    # Rentang berbucket (48h/7d/30d) diagregasi date_bin di SQL dengan
    # semantik yang sama seperti aggregate_signal_points; fungsi Python
    # itu tetap ada sebagai rujukan semantik dan dipakai tes kesetaraan.
    rows = await onu_repo.signal_history_bucketed(db, onu_id, since, bucket)
    return [SignalPoint(sampled_at=start, rx_power_dbm=rx, tx_power_dbm=tx,
                        olt_rx_power_dbm=olt_rx, status=status, source=None,
                        sample_count=count)
            for start, rx, tx, olt_rx, status, count in rows]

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
    row = await onu_repo.get_row_by_id(db, onu_id, scope_olt_ids(user))
    if row is None:
        raise NotFoundError(f"ONU {onu_id} not found")
    return await _update_info_onu(db, row[0], body, user)


async def _update_info_onu(db: AsyncSession, onu: Onu, body: OnuInfoBody,
                           user: User) -> OnuDetail:
    values = body.model_dump(exclude_unset=True)
    # Nama dan deskripsi hasil edit dikirim ke perangkat oleh resync:
    # validator CLI yang sama menolak tanda tanya dan karakter kontrol di
    # sini, bukan sesudah job resync dibuat.
    for key, label in (("name", "Nama"), ("description", "Deskripsi")):
        if values.get(key):
            try:
                validate_cli_text(values[key], label)
            except ValueError as exc:
                raise ValidationAppError(str(exc)) from exc
    if "customer_id" in values and values["customer_id"] is not None:
        values["customer_id"] = normalize_customer_id(values["customer_id"])
        if not values["customer_id"]:
            raise ValidationAppError("Customer ID tidak boleh kosong")
    if "customer_id" in values and values["customer_id"] and \
            values["customer_id"] != onu.customer_id and \
            await onu_repo.exists_customer_id(db, values["customer_id"]):
        raise ConflictError(f"Customer ID {values['customer_id']} sudah dipakai ONU lain")
    # Zone/splitter dicek lewat master_data_service: aturan scope pemilik hanya ditulis di sana.
    if values.get("zone_id") is not None:
        await master_data_service.get_zone(db, values["zone_id"], user)
    if values.get("splitter_id") is not None:
        await master_data_service.get_splitter(db, values["splitter_id"], user)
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
            "Zona tidak bisa dikosongkan selama splitter terpasang; "
            "lepas splitter dulu atau pilih zona splitter itu")
    if eff_port is not None and eff_splitter is None:
        raise ValidationAppError("Port splitter diisi tanpa splitter")
    if eff_splitter is not None:
        # Kunci baris splitter sebelum membaca kapasitas: penurunan
        # ratio bersamaan mengambil kunci yang sama, jadi cek
        # kapasitas di bawah tidak membaca nilai yang sedang diganti.
        splitter_row = await db.scalar(select(Splitter).where(
            Splitter.id == eff_splitter).with_for_update())
        if splitter_row is not None:
            if splitter_row.olt_id is not None and splitter_row.olt_id != onu.olt_id:
                raise ValidationAppError("Splitter bukan milik OLT ONU ini")
            if splitter_row.pon_port_id is not None \
                    and splitter_row.pon_port_id != onu.pon_port_id:
                raise ValidationAppError("Splitter terikat PON lain, bukan PON ONU ini")
            if eff_zone is not None and splitter_row.zone_id is not None \
                    and splitter_row.zone_id != eff_zone:
                raise ValidationAppError("Splitter bukan milik zone yang dipilih")
            # Invariant zone mengikuti splitter: PATCH yang memasang
            # splitter pada ONU tanpa zona mengisi zona splitter itu,
            # supaya baris tidak lahir melanggar dan terlewat filter
            # zone. Hanya bila splitter ikut diubah pada permintaan
            # ini: baris lama yang sudah melanggar tidak berubah
            # diam-diam pada PATCH tak terkait.
            if "splitter_id" in values and eff_zone is None \
                    and splitter_row.zone_id is not None:
                values["zone_id"] = splitter_row.zone_id
                eff_zone = splitter_row.zone_id
            if eff_port is not None and splitter_row.capacity is None:
                raise ValidationAppError(
                    "Kapasitas splitter belum diisi; isi dulu ratio splitter")
            if eff_port is not None and splitter_row.capacity is not None \
                    and eff_port > splitter_row.capacity:
                raise ValidationAppError(
                    f"Port splitter melebihi kapasitas {splitter_row.capacity}")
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
            raise ConflictError(f"Port splitter {eff_port} sudah dipakai ONU lain")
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
                    f"Customer ID {values.get('customer_id')} sudah dipakai ONU lain") from exc
            raise mapped from exc
        raise
    # Baca ulang berkunci id: baris yang baru diubah inilah yang harus
    # kembali, bukan hasil pencarian serial yang bisa ambigu antar-OLT.
    return await get_onu_by_id(db, onu.id, user)

async def onu_logs(db: AsyncSession, serial: str, limit: int, user: User) -> list[OnuLog]:
    # Cermin router GET /api/onus/{serial}/logs (limit 1..500);
    # endpoint ini tidak punya offset.
    limit = require_limit(limit, limit_max=500)
    onu_id = await onu_repo.get_onu_id_by_serial(db, serial, scope_olt_ids(user))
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
    """Daftar pending + total dalam satu query repo (window count):
    router tidak lagi menembak count_pending terpisah sesudahnya."""
    # Cermin router GET /api/onus/pending (limit 1..1000,
    # offset 0..1_000_000).
    limit, offset = require_limit_offset(limit, offset, limit_max=1000)
    if olt_id is not None:
        # OLT hantu/di luar scope = 404, bukan daftar pending kosong
        # seolah OLT itu bersih dari ONU belum terkonfigurasi.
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
        await require_olt_filter(db, olt_id, scope_olt_ids(user))
    return await onu_repo.count_pending_filtered(db, olt_id, scope_olt_ids(user))

async def customer_id_taken(db: AsyncSession, customer_id: str,
                            user: User | None = None) -> bool:
    customer_id = normalize_customer_id(customer_id)
    if not customer_id:
        return False
    if user is None:
        return await onu_repo.exists_customer_id(db, customer_id)
    return await onu_repo.exists_customer_id_scoped(db, customer_id, scope_olt_ids(user))

async def require_vlan_egress(db: AsyncSession, vlan: Vlan, olt_id: int,
                              exclude_onu_id: int | None = None) -> None:
    """Tolak pemakaian VLAN milik OLT yang belum punya jalan keluar.

    VLAN yang baru dibuat lewat Nexfiber hanya dibuat di perangkat
    (`create_vlan` tidak memasang switchport uplink). Mengotorisasi
    ONU ke VLAN itu sebelum port uplink diatur menghasilkan
    config_state sukses tetapi trafik pelanggan ter-blackhole.
    Gerbang ini meniru gerbang speed profile belum ter-push.

    Pengecualian jujur: VLAN global (egress-nya tidak dicatat per
    OLT di Nexfiber) dan VLAN yang sudah terbukti dipakai ONU lain
    di OLT ini (VLAN hasil adopsi perangkat yang tagging uplink-nya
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
    # (contains JSONB + indeks GIN), bukan memindai seluruh armada OLT
    # di Python setiap panggilan gerbang ini.
    stmt = select(Onu.id).where(
        Onu.olt_id == olt_id, Onu.deleted_at.is_(None),
        Onu.service_vlan_ids.contains([vlan.vlan_id])).limit(1)
    if exclude_onu_id is not None:
        stmt = stmt.where(Onu.id != exclude_onu_id)
    if await db.scalar(stmt) is not None:
        return
    raise ValidationAppError(
        f"VLAN {vlan.vlan_id} belum punya port uplink di OLT ini; "
        "atur port uplink VLAN dulu di tab VLAN Detail OLT")


def _reject_management_vlan(vlan: Vlan) -> None:
    """VLAN bertipe management tidak pernah menjadi VLAN utama pelanggan.

    Jalur saudara (attached-vlans, port eth/wifi) sudah menolaknya;
    authorize dan set_onu_vlan dulu tidak, sehingga panggilan API
    langsung bisa memasang service-port pelanggan pada VLAN management
    dan sinkron berikutnya menghitung ulang VLAN utama menjadi
    non-management, membuat DB dan perangkat menyimpang.
    """
    if vlan.type == "management":
        raise ValidationAppError(
            f"VLAN {vlan.vlan_id} adalah VLAN management, "
            "tidak bisa menjadi VLAN utama ONU")


async def _check_authorize(db: AsyncSession, body: AuthorizeBody, user: User) -> UnconfiguredOnu:
    # Kanonisasi SEBELUM semua cek, supaya cek duplikat dan baris yang disimpan
    # memakai bentuk yang sama dengan yang dipakai sync perangkat (uppercase).
    body.serial_number = normalize_serial(body.serial_number)
    body.customer_id = normalize_customer_id(body.customer_id)
    if not body.customer_id:
        # Schema min_length=1 menghitung spasi, jadi "   " lolos Pydantic tapi
        # menjadi "" setelah normalisasi — tolak di sini, jangan simpan kosong.
        raise ValidationAppError("Customer ID tidak boleh kosong")
    olt = await olt_repo.get_active(db, body.olt_id, scope_olt_ids(user))
    if olt is None:
        raise NotFoundError(f"OLT {body.olt_id} not found")
    # get_active hanya memfilter soft-delete (lihat _require_olt_active): OLT
    # nonaktif harus ditolak di enqueue (409), bukan jadi job cancelled + baris
    # configuring yang buntu di worker.
    if olt.is_active is not True:
        raise ConflictError(f"OLT {body.olt_id} nonaktif; aktifkan dulu sebelum authorize")
    pending = await onu_repo.get_pending(db, body.olt_id, body.serial_number)
    if pending is None:
        raise NotFoundError(f"{body.serial_number} is not in the unconfigured list of this OLT")
    if await _serial_taken(db, body.olt_id, body.serial_number):
        raise ConflictError(f"ONU {body.serial_number} is already registered")
    if await onu_repo.exists_customer_id(db, body.customer_id):
        raise ConflictError(f"Customer ID {body.customer_id} is already used")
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
        raise ValidationAppError("Port splitter diisi tanpa splitter")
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
        if splitter is None or (owner is not None and splitter_owner != owner):
            raise NotFoundError(f"Splitter {body.splitter_id} not found")
        if splitter.olt_id is not None and splitter.olt_id != body.olt_id:
            raise NotFoundError(f"Splitter {body.splitter_id} bukan milik OLT ini")
        if splitter.pon_port_id is not None and splitter.pon_port_id != pending.pon_port_id:
            raise ValidationAppError(
                "Splitter terikat PON lain, bukan PON ONU yang diotorisasi")
        if body.zone_id is not None and splitter.zone_id is not None \
                and splitter.zone_id != body.zone_id:
            raise ValidationAppError("Splitter bukan milik zone yang dipilih")
        if body.splitter_port is not None:
            # Kapasitas NULL = belum diketahui (splitter auto-provision), bukan
            # tak terbatas: tolak sampai operator mengisi ratio splitter.
            if splitter.capacity is None:
                raise ValidationAppError(
                    "Kapasitas splitter belum diisi; isi dulu ratio splitter")
            if body.splitter_port > splitter.capacity:
                raise ValidationAppError(
                    f"Port splitter melebihi kapasitas {splitter.capacity}")
            clash = await db.scalar(select(Onu.id).where(
                Onu.splitter_id == body.splitter_id, Onu.splitter_port == body.splitter_port,
                Onu.deleted_at.is_(None)))
            if clash is not None:
                raise ConflictError(
                    f"Port splitter {body.splitter_port} sudah dipakai ONU lain")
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
        catalog_type = await db.get(OnuType, body.onu_type_id)
        if catalog_type is None or catalog_type.is_active is False:
            raise NotFoundError(f"ONU type {body.onu_type_id} not found")
    if body.onu_index is not None:
        # Batas index adalah kapasitas efektif PON (override operator
        # menang), bukan default OLT: PON override 8 menolak index 9
        # walau default OLT 128, dan override di atas default tetap
        # terjangkau authorize eksplisit.
        pon = await db.get(PonPort, pending.pon_port_id)
        capacity = pon_capacity(pon, olt) if pon is not None else olt.max_onu_per_port
        if body.onu_index > capacity:
            raise ValidationAppError(f"ONU ID must be 1..{capacity}")
        if await onu_repo.exists_index(db, pending.pon_port_id, body.onu_index):
            raise ConflictError(f"ONU ID {body.onu_index} is already used on this PON")
    # VLAN/profile harus milik OLT ini atau global (olt_id NULL). Tanpa cek ini,
    # pemanggilan API langsung bisa memakai baris OLT lain (nomor VLAN / device
    # profile yang salah) walau dropdown UI hanya menampilkan item OLT ini.
    if body.vlan_id:
        vlan = await db.get(Vlan, body.vlan_id)
        if vlan is None or vlan.is_active is False \
                or (vlan.olt_id is not None and vlan.olt_id != body.olt_id):
            raise NotFoundError(f"VLAN {body.vlan_id} not found for this OLT")
        _reject_management_vlan(vlan)
        await require_vlan_egress(db, vlan, body.olt_id)
    for pid, direction in ((body.download_speed_profile_id, "download"),
                           (body.upload_speed_profile_id, "upload")):
        if not pid:
            continue
        profile = await db.get(SpeedProfile, pid)
        if profile is None or profile.is_active is False \
                or (profile.olt_id is not None and profile.olt_id != body.olt_id):
            raise NotFoundError(f"Speed profile {pid} not found for this OLT")
        if profile.direction != direction:
            # Arah tertukar (profile download dipakai sebagai upload) akan
            # menghasilkan tcont/gemport yang salah di perangkat; tolak di sini,
            # jangan kirim diam-diam ke slot yang salah.
            raise ValidationAppError(
                f"Speed profile {pid} arahnya {profile.direction}, "
                f"bukan {direction}")
        if not profile.device_profile_id:
            # Profil belum ter-push tidak punya nama perangkat: authorize
            # akan mengomit blok traffic-limit diam-diam dan menandai
            # sukses, sama seperti yang ditolak apply-speed-profile.
            raise ValidationAppError(
                f"Speed profile {pid} belum di-push ke OLT "
                f"(tidak ada device_profile_id)")
    # Preset yang berdiri sendiri: DIPUTUSKAN TIDAK DITOLAK, dengan alasan yang
    # didokumentasikan di sini (bukan diabaikan diam-diam). Preset di Nexfiber
    # adalah template pengisi form (nama profile/VLAN per nama, dicocokkan ulang
    # ke baris OLT ini saat dipakai di AuthorizeOnu), bukan otorisasi perangkat
    # tersendiri: authorize tetap memakai VLAN/profile eksplisit dari body
    # (form wajib memilih ketiganya), jadi preset_id yang tidak cocok tidak
    # mengubah perintah apa pun ke OLT. Menolaknya akan memutus pemakaian preset
    # lama yang field-nya sengaja tidak lagi cocok dengan katalog saat ini.
    if body.wan_mode == "pppoe" and not body.pppoe_username:
        raise ValidationAppError("Mode WAN PPPoE butuh username PPPoE")
    # Nama dan deskripsi masuk perintah config perangkat: validator CLI yang
    # sama dengan builder dipakai di enqueue supaya teks bertanda tanya atau
    # berkarakter kontrol ditolak 422 sebelum baris ONU dibuat, bukan gagal
    # permanen di worker.
    for value, label in ((body.name, "Nama"), (body.description, "Deskripsi")):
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


async def _validate_job_payload(db: AsyncSession, onu, job_type: str,
                                payload: dict | None, *,
                                profiles: dict | None = None,
                                vlan=None,
                                egress_provers: dict | None = None) -> None:
    """Validasi di sisi API supaya kesalahan input ketahuan sebelum jadi job gagal.

    `onu` cukup membawa olt_id/vlan_id/id/serial_number/pon_port_id
    (entitas Onu maupun EnqueueTarget). Parameter opsional adalah
    potret bulk yang sudah dimuat sekali sebelum loop: profiles
    {kunci payload: potret SpeedProfile}, vlan potret Vlan, dan
    egress_provers {olt_id: {onu_id pembukti egress}}. Bila terisi,
    cabang terkait menilai dari potret itu tanpa db.get per item dan
    tanpa query egress per item; nilai potret adalah nilai polos
    lepas sesi sehingga rollback item sebelumnya tidak
    mengedaluarsakannya. Tanpa potret (jalur satuan) perilaku persis
    seperti sebelumnya."""
    payload = payload or {}
    if job_type == "set_state":
        # Dulu tidak ada cabang ini: bulk tanpa `enabled` lolos enqueue lalu gagal
        # misterius di worker (KeyError/TypeError), bukan ditolak saat enqueue.
        if not isinstance(payload.get("enabled"), bool):
            raise ValidationAppError("set_state butuh field enabled (true/false)")
    elif job_type == "apply_speed_profile":
        for key, direction in (("download_speed_profile_id", "download"),
                               ("upload_speed_profile_id", "upload")):
            pid = payload.get(key)
            if not pid:
                continue
            profile = profiles.get(key) if profiles is not None \
                else await db.get(SpeedProfile, pid)
            if profile is None or profile.is_active is False \
                    or (profile.olt_id is not None and profile.olt_id != onu.olt_id):
                raise NotFoundError(f"Speed profile {pid} not found for this OLT")
            if profile.direction != direction:
                raise ValidationAppError(
                    f"Speed profile {pid} arahnya {profile.direction}, bukan {direction}")
            if not profile.device_profile_id:
                raise ValidationAppError(
                    f"Speed profile {pid} belum di-push ke OLT (tidak ada device_profile_id)")
        if not payload.get("download_speed_profile_id") and not payload.get("upload_speed_profile_id"):
            raise ValidationAppError("Pilih minimal satu profile (download/upload)")
    elif job_type == "delete_onu":
        # Alasan hapus (prototipe 2026-12-02): opsional, tetapi "other"
        # wajib membawa rincian supaya catatan hapus tidak kosong makna.
        reason = payload.get("reason")
        if reason is not None and reason not in DELETE_REASONS:
            raise ValidationAppError("Alasan hapus tidak dikenal")
        # Batas panjang yang sama dengan skema bulk/satuan: payload dari
        # jalur mana pun tidak boleh menyimpan rincian tak terbatas ke
        # job dan log.
        details = payload.get("details")
        if details is not None and (not isinstance(details, str)
                                    or len(details) > 500):
            raise ValidationAppError("Rincian alasan hapus maks 500 karakter")
        if reason == "other" and not str(details or "").strip():
            raise ValidationAppError("Alasan Other wajib diisi rinciannya")
    elif job_type == "set_onu_vlan":
        if payload.get("vlan_id") is None:
            raise ValidationAppError("set_onu_vlan butuh vlan_id")
        if vlan is None:
            vlan = await db.get(Vlan, payload["vlan_id"])
        if vlan is None or vlan.is_active is False \
                or (vlan.olt_id is not None and vlan.olt_id != onu.olt_id):
            raise NotFoundError(f"VLAN {payload['vlan_id']} not found for this OLT")
        if vlan.id == onu.vlan_id:
            raise ConflictError("VLAN ONU sudah sama dengan yang dipilih")
        _reject_management_vlan(vlan)
        if egress_provers is None:
            await require_vlan_egress(db, vlan, onu.olt_id, exclude_onu_id=onu.id)
        elif not any(p != onu.id for p in egress_provers.get(onu.olt_id, ())):
            # Semantik require_vlan_egress dari potret pembukti per OLT:
            # lolos hanya bila ada ONU LAIN di OLT ini yang membuktikan
            # egress VLAN (vlan_id utama atau daftar service VLAN).
            raise ValidationAppError(
                f"VLAN {vlan.vlan_id} belum punya port uplink di OLT ini; "
                "atur port uplink VLAN dulu di tab VLAN Detail OLT")
    elif job_type == "replace_onu":
        # Kanonisasi di sini supaya validasi dan worker memakai bentuk yang sama;
        # payload asli tidak diubah (worker menormalisasi ulang sebelum menyimpan).
        raw_serial = payload.get("serial_number")
        serial = normalize_serial(raw_serial) if isinstance(raw_serial, str) else ""
        if not serial:
            raise ValidationAppError("replace_onu butuh serial_number")
        if not is_valid_serial(serial):
            raise ValidationAppError("Serial number baru tidak valid (token tanpa spasi)")
        new_type = payload.get("onu_type")
        if new_type is not None and (not isinstance(new_type, str)
                                     or not is_valid_cli_token(new_type)):
            raise ValidationAppError("Tipe ONU tidak valid (token tanpa spasi)")
        if serial == normalize_serial(onu.serial_number):
            raise ConflictError("Serial number baru sama dengan yang sekarang")
        if await _serial_taken(db, onu.olt_id, serial, exclude_id=onu.id):
            raise ConflictError(f"ONU {serial} sudah terdaftar di OLT ini")
    elif job_type == "move_onu":
        target_id = payload.get("pon_port_id")
        if not isinstance(target_id, int) or isinstance(target_id, bool):
            raise ValidationAppError("move_onu butuh pon_port_id")
        target = await db.get(PonPort, target_id)
        if target is None or target.olt_id != onu.olt_id:
            raise NotFoundError("PON tujuan tidak ditemukan di OLT ini")
        if target.id == onu.pon_port_id:
            raise ConflictError("PON tujuan sama dengan PON sekarang")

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

    Satu query per OLT tujuan menggantikan dua query
    require_vlan_egress per item (200 item = sampai 400 query).
    Pembukti adalah ONU aktif di OLT itu yang vlan_id utamanya VLAN
    ini ATAU daftar service VLAN-nya memuat nomor VLAN ini, persis
    gabungan dua query require_vlan_egress. LIMIT 2 cukup untuk
    menilai pengecualian diri: dua pembukti berarti setiap item
    punya pembukti lain; satu pembukti berarti hanya item itu
    sendiri yang tidak lolos; nol berarti tidak ada yang lolos."""
    provers: dict[int, set[int]] = {}
    for olt_id in sorted({int(i) for i in olt_ids}):
        stmt = select(Onu.id).where(
            Onu.olt_id == olt_id, Onu.deleted_at.is_(None),
            or_(Onu.vlan_id == vlan.id,
                Onu.service_vlan_ids.contains([vlan.vlan_id]))).limit(2)
        provers[olt_id] = {int(i) for i in (await db.execute(stmt)).scalars()}
    return provers


async def enqueue_onu_job(db: AsyncSession, serial: str, job_type: str, user: User,
                          payload: dict | None = None) -> int:
    # Cakupan dulu: serial di luar scope menjawab 404, bukan 501 yang
    # membocorkan keberadaan job_type (R10-3). Resolusi ramping satu
    # query: baris detail sembilan join tidak dibutuhkan gerbang ini.
    targets, ambiguous = await _resolve_enqueue_targets(db, [serial], user)
    onu = _enqueue_target_or_raise(targets, ambiguous, serial)
    if job_type == "restore_factory":
        # Sintaks belum terbukti: 501 sebelum job dibuat, bukan sesudah
        # antre (D10). Driver tetap menolak sebagai penjaga terakhir.
        raise NotSupportedError(
            "Restore factory belum terbukti di perangkat uji; "
            "butuh bukti perintah dari perangkat uji")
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

async def enqueue_bulk(db: AsyncSession, serials: list[str], job_type: str, user: User,
                       payload: dict | None = None) -> list[dict]:
    """Bulk action tabel Configured: satu job per ONU (PRD 3.4.5).

    Tidak atomik lintas ONU dengan sengaja — satu ONU bermasalah tidak boleh membatalkan
    sisanya. Hasil per-serial dikembalikan supaya UI bisa menampilkan yang gagal,
    tanpa optimistic update (AGENTS.md).
    """
    ensure_writes_allowed()
    if not serials:
        raise ValidationAppError("Tidak ada ONU dipilih")
    if len(serials) > BULK_MAX:
        raise ValidationAppError(f"Maksimal {BULK_MAX} ONU per aksi massal")
    # Validasi payload yang tidak bergantung ONU mana pun gagal cepat
    # sebagai 422 satu permintaan, sama seperti enqueue satuan:
    # sebelumnya payload global yang salah (set_state tanpa enabled,
    # apply_speed_profile tanpa profile, set_onu_vlan tanpa vlan_id,
    # alasan hapus tidak sah) menjawab 202 dengan galat identik di
    # semua item, menyamarkan kesalahan bentuk permintaan sebagai
    # kegagalan per ONU. Validasi per-OLT/per-ONU (profile milik OLT
    # lain, VLAN sama, config_state) tetap per item di bawah.
    payload = payload or {}
    if job_type == "set_state" and not isinstance(payload.get("enabled"), bool):
        raise ValidationAppError("set_state butuh field enabled (true/false)")
    if job_type == "apply_speed_profile" and not payload.get("download_speed_profile_id") \
            and not payload.get("upload_speed_profile_id"):
        raise ValidationAppError("Pilih minimal satu profile (download/upload)")
    if job_type == "set_onu_vlan" and payload.get("vlan_id") is None:
        raise ValidationAppError("set_onu_vlan butuh vlan_id")
    # Keberadaan global profile/VLAN gagal cepat satu permintaan
    # (D9): profile tidak ada/nonaktif/arah salah/belum di-push dan
    # VLAN tidak ada/nonaktif akan gagal identik di semua item.
    # Kecocokan per OLT tetap per item di loop.
    profiles: dict | None = None
    if job_type == "apply_speed_profile":
        profiles = {}
        for key, direction in (("download_speed_profile_id", "download"),
                               ("upload_speed_profile_id", "upload")):
            pid = payload.get(key)
            if not pid:
                continue
            profile = await db.get(SpeedProfile, pid)
            if profile is None or profile.is_active is False:
                raise NotFoundError(f"Speed profile {pid} tidak ditemukan")
            if profile.direction != direction:
                raise ValidationAppError(
                    f"Speed profile {pid} arahnya {profile.direction}, bukan {direction}")
            if not profile.device_profile_id:
                raise ValidationAppError(
                    f"Speed profile {pid} belum di-push ke OLT (tidak ada device_profile_id)")
            profiles[key] = _profile_snapshot(profile)
    vlan = None
    if job_type == "set_onu_vlan":
        vlan_row = await db.get(Vlan, payload["vlan_id"])
        if vlan_row is None or vlan_row.is_active is False:
            raise NotFoundError(f"VLAN {payload['vlan_id']} tidak ditemukan")
        _reject_management_vlan(vlan_row)
        vlan = _vlan_snapshot(vlan_row)
    if job_type == "delete_onu":
        reason = payload.get("reason")
        if reason is not None and reason not in DELETE_REASONS:
            raise ValidationAppError("Alasan hapus tidak dikenal")
        if reason == "other" and not str(payload.get("details") or "").strip():
            raise ValidationAppError("Alasan Other wajib diisi rinciannya")
    results: list[dict] = []
    # Normalisasi serial SEBELUM banding dan dedup: "zteg..." dan " ZTEG... "
    # adalah ONU yang sama; tanpa ini bulk bisa mengantre job ganda untuk satu
    # ONU yang sama dengan ejaan berbeda.
    serials = [normalize_serial(s) for s in serials]
    ordered = list(dict.fromkeys(serials))  # dedupe, urutan tetap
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
    if job_type == "set_onu_vlan" and vlan is not None \
            and vlan.olt_id is not None and not vlan.uplink_ports:
        egress_provers = await _egress_provers(
            db, vlan, {t.olt_id for t in targets.values()})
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
                egress_provers=egress_provers)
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
                            "error": "Gagal tak terduga, coba lagi"})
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
                            "error": "Gagal tak terduga, coba lagi"})
    return results

CSV_COLUMNS = [
    ("serial_number", "Serial Number"), ("name", "Nama"), ("customer_id", "ID Pelanggan"),
    ("customer_name", "Pelanggan"), ("olt_name", "OLT"), ("pon", "PON"),
    ("onu_index", "ONU ID"), ("onu_type", "Tipe"), ("status", "Status"),
    ("admin_state", "Admin"), ("rx_power_dbm", "RX ONU (dBm)"),
    ("olt_rx_power_dbm", "RX OLT (dBm)"), ("signal", "Sinyal"),
    ("download_profile_name", "Paket Download"), ("upload_profile_name", "Paket Upload"),
    ("vlan_number", "VLAN"), ("zone_name", "Zona"),
    ("splitter_name", "Splitter"), ("last_seen_at", "Terakhir Online"),
    ("last_down_reason", "Alasan Down"),
]

_CSV_NUMBER = re.compile(r"^[+-]?\d+([.,]\d+)?$")


def _csv_safe(cell: str) -> str:
    """Netralkan injeksi formula spreadsheet: sel yang diawali =, +, -, @
    dijalankan sebagai formula oleh Excel/Sheets. Excel/Sheets membuang
    spasi, tab, dan CR di awal sel sebelum menilai isinya, jadi deteksi
    wajib melewati karakter-karakter itu juga: sel " =cmd|..." lolos
    dari deteksi lama yang hanya melewati tab/CR lalu tetap dieksekusi
    sebagai formula saat berkas dibuka (putaran 46). Nama pelanggan
    dan alamat adalah teks bebas operator, jadi sel semacam itu diberi
    awalan apostrof supaya tampil sebagai teks. Angka polos (mis. Rx
    -22,8) bukan formula dan tidak diubah."""
    stripped = cell.lstrip(" \t\r")
    if stripped[:1] in ("=", "+", "-", "@") and not _CSV_NUMBER.match(stripped):
        return "'" + cell
    return cell


_CSV_WIB = ZoneInfo("Asia/Jakarta")


def _csv_cell(value) -> str:
    """Satu nilai sel CSV sebagai teks.

    Datetime ditulis ISO 8601 pada zona Asia/Jakarta (jam yang sama
    dengan yang dilihat operator di UI), bukan str() mentah UTC
    ber-mikrodetik: berkas ekspor harus terbaca sama dengan layar
    (paritas F11), dan offset +07:00 eksplisit membuatnya tetap tak
    ambigu untuk pembaca mesin. Datetime naive (tidak ada di jalur
    ini: kolom DB timestamptz) ditulis apa adanya tanpa zona."""
    if value is None:
        return ""
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            value = value.astimezone(_CSV_WIB)
        return value.isoformat(timespec="seconds")
    return str(value)


def csv_rows(rows: list[OnuRow], *, include_header: bool = True) -> Iterator[list[str]]:
    """Baris CSV export (header dulu bila include_header). Kolom 'Sinyal' pakai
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
    memakai open_csv_export() yang men-stream per partisi."""
    return csv_chunk_bytes(rows, include_header=True, bom=True)


#: Baris per partisi ekspor CSV: puncak memori ekspor sebesar satu
#: partisi OnuRow + satu potong bytes, bukan 50.000 baris tiga salinan.
CSV_CHUNK_ROWS = 1000


@dataclass
class CsvExport:
    """Ekspor CSV terbuka: total hasil filter (untuk header respons)
    + aliran potong bytes yang siap di-StreamingResponse."""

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
                          onu_types: list[str] | None = None) -> CsvExport:
    """Buka ekspor CSV streaming mengikuti filter Configured.

    Partisi pertama diambil di muka supaya total (window count pada
    statement yang sama) diketahui sebelum header respons dikirim;
    partisi berikutnya mengalir dari cursor server per CSV_CHUNK_ROWS
    baris. Batas CSV_MAX tetap berlaku sebagai limit statement, dan
    pemotongan dilaporkan router lewat X-Truncated dari total ini."""
    filters = _validate_search_filters(
        sort=sort, signal=signal, q=q, pon_port_id=pon_port_id, state=state,
        status=status, olt_ids=olt_ids, vlan_ids=vlan_ids,
        zone_ids=zone_ids, splitter_ids=splitter_ids,
        download_speed_profile_ids=download_speed_profile_ids,
        upload_speed_profile_ids=upload_speed_profile_ids,
        onu_types=onu_types)
    # Filter OLT/PON hantu ditolak sebelum stream dibuka: ekspor
    # kosong bertanda X-Truncated false atas filter yang salah
    # terbaca berkas lengkap yang memang tidak berisi apa-apa.
    await _validate_olt_filters(db, user, olt_ids=olt_ids,
                                pon_port_id=pon_port_id)
    await _validate_master_filters(db, user, filters)
    stream = onu_repo.search_export(
        db, scope_olt_ids(user), sort=sort, limit=CSV_MAX,
        chunk_size=CSV_CHUNK_ROWS, filters=filters)
    try:
        first_rows, total = await stream.__anext__()
    except StopAsyncIteration:
        first_rows, total = [], 0
    first_chunk = csv_chunk_bytes(
        [OnuRow(**_row(*r, fields=OnuRow.model_fields)) for r in first_rows],
        include_header=True, bom=True)

    async def _chunks() -> AsyncIterator[bytes]:
        try:
            yield first_chunk
            async for rows, _total in stream:
                yield csv_chunk_bytes(
                    [OnuRow(**_row(*r, fields=OnuRow.model_fields)) for r in rows],
                    include_header=False, bom=False)
        finally:
            await stream.aclose()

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
        raise NotFoundError(f"PON port {onu.pon_port_id} untuk ONU {onu.id} tidak ditemukan")
    return onu, pon


async def _load_positioned(db: AsyncSession, job: Job) -> tuple[Onu, PonPort]:
    """_load + wajib punya posisi di perangkat (K6).

    Handler berposisi yang memakai onu_index kosong mengirim perintah
    `:None` ke perangkat dan gagal permanen dengan log tak masuk akal.
    Index kosong = gagal deterministik sebelum CLI. Authorize/resync/
    delete/replace tidak memakai varian ini: authorize memilih index,
    delete menghapus baris DB saja, replace melewati delete."""
    onu, pon = await _load(db, job)
    if onu.onu_index is None:
        raise ValidationAppError(
            f"ONU {onu.serial_number} belum punya ONU ID di perangkat")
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

async def _record(db: AsyncSession, job: Job, onu: Onu, action: str, result: DriverResult) -> None:
    """Log the raw exchange and commit it before raising, so a rejected command is still
    in activity_logs after the worker rolls back.
    """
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

def pick_free_onu_index(used: list[int], max_index: int) -> int | None:
    taken = set(used)
    return next((i for i in range(1, max_index + 1) if i not in taken), None)

async def authorize_onu(db: AsyncSession, job: Job, driver: OltDriver) -> dict:
    ensure_writes_allowed()
    onu, pon = await _load(db, job)
    olt = await db.get(Olt, onu.olt_id)
    capacity = pon_capacity(pon, olt) if olt is not None else getattr(pon, "max_onus", None) or 0
    if onu.onu_index is not None and capacity and onu.onu_index > capacity:
        # Index eksplisit bisa menjadi tidak sah antara antre dan
        # eksekusi (kapasitas PON diturunkan sesudah enqueue): gagalkan
        # sebelum CLI. Hanya otorisasi awal yang menandai failed;
        # resync ONU yang sudah jalan di perangkat tidak boleh
        # meracuni config_state-nya (aturan yang sama dengan _record).
        if job.job_type == "authorize_onu":
            onu.config_state = "failed"
            await db.commit()
        raise CommandRejectedError(
            f"ONU ID {onu.onu_index} melebihi kapasitas PON {pon.slot}/{pon.port} ({capacity})")
    if onu.onu_index is None:
        # Read live from the OLT inside the job, TAPI gabungkan dengan index yang
        # sudah diklaim DB: baris authorize gagal tetap menyimpan index hasil pick-nya,
        # jadi pick dari perangkat saja bisa memilih index yang sama lalu menabrak
        # partial unique di commit worker. Index yang sudah ada di DB untuk PON ini
        # dianggap terpakai juga.
        used = set(await driver.list_onu_ids(pon.slot, pon.port))
        # Kunci baris PON selama pick + klaim (sesudah baca perangkat,
        # supaya kunci tidak ditahan selama panggilan CLI): dua worker
        # authorize PON yang sama tidak memilih index yang sama, dan
        # klaim di-commit sebelum CLI supaya request API bersamaan
        # melihat index itu terpakai (bukan tertahan di indeks unik
        # sampai CLI selesai).
        locked_pon = await db.scalar(select(PonPort).where(
            PonPort.id == pon.id).with_for_update())
        if locked_pon is not None:
            pon = locked_pon
            capacity = pon_capacity(pon, olt) if olt is not None else capacity
        db_used = (await db.execute(select(Onu.onu_index).where(
            Onu.pon_port_id == pon.id, Onu.onu_index.is_not(None),
            Onu.deleted_at.is_(None)))).scalars().all()
        used.update(i for i in db_used if i is not None)
        onu.onu_index = pick_free_onu_index(sorted(used), capacity)
        if onu.onu_index is None:
            onu.config_state = "failed"
            await db.commit()
            raise CommandRejectedError(f"PON {pon.slot}/{pon.port} full")
        await db.commit()
    # Validasi ulang di worker (bukan hanya di enqueue): baris bisa berubah
    # antara antre dan eksekusi (dinonaktifkan/dipindah OLT). Bila tidak valid,
    # GAGALKAN job sebelum perintah dikirim — jangan kirim perintah dengan
    # profile/VLAN yang salah, dan jangan mengganti profile tidak valid dengan
    # None diam-diam (None hanya untuk kasus yang memang didokumentasikan:
    # profile belum di-push, lihat di bawah).
    vlan = await db.get(Vlan, onu.vlan_id) if onu.vlan_id else None
    if vlan is not None and (vlan.is_active is False
                             or (vlan.olt_id is not None and vlan.olt_id != onu.olt_id)):
        raise NotFoundError(f"VLAN {vlan.id} tidak valid untuk OLT ini")
    if vlan is not None:
        # Tipe VLAN bisa berubah menjadi management antara enqueue dan
        # eksekusi; tolak sebelum perintah dikirim.
        _reject_management_vlan(vlan)
        # Gerbang egress dicek ulang di worker: port uplink bisa
        # dicabut antara enqueue dan eksekusi.
        await require_vlan_egress(db, vlan, onu.olt_id, exclude_onu_id=onu.id)
    dn_profile = await db.get(SpeedProfile, onu.download_speed_profile_id) \
        if onu.download_speed_profile_id else None
    up_profile = await db.get(SpeedProfile, onu.upload_speed_profile_id) \
        if onu.upload_speed_profile_id else None
    for profile, direction in ((dn_profile, "download"), (up_profile, "upload")):
        if profile is None:
            continue
        if profile.is_active is False \
                or (profile.olt_id is not None and profile.olt_id != onu.olt_id):
            raise NotFoundError(f"Speed profile {profile.id} tidak valid untuk OLT ini")
        if profile.direction != direction:
            raise ValidationAppError(
                f"Speed profile {profile.id} arahnya {profile.direction}, "
                f"bukan {direction}")
        if not profile.device_profile_id:
            # Job lama yang profilnya belum ter-push saat eksekusi gagal
            # jujur, bukan sukses tanpa blok traffic-limit.
            raise ValidationAppError(
                f"Speed profile {profile.id} belum di-push ke OLT "
                f"(tidak ada device_profile_id)")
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
        raise ConflictError(f"ONU {onu.serial_number} sudah terdaftar di OLT ini")
    if await onu_repo.exists_index(db, pon.id, onu.onu_index, exclude_id=onu.id):
        raise ConflictError(f"ONU ID {onu.onu_index} sudah dipakai di PON ini")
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
    reason = payload.get("reason")
    details = payload.get("details")
    if reason is not None and reason not in DELETE_REASONS:
        raise ValidationAppError("Alasan hapus tidak dikenal")
    if details is not None and (not isinstance(details, str)
                                or len(details) > 500):
        raise ValidationAppError("Rincian alasan hapus maks 500 karakter")
    if reason == "other" and not str(details or "").strip():
        raise ValidationAppError("Alasan Other wajib diisi rinciannya")
    onu, pon = await _load(db, job)
    if onu.onu_index is None:
        # Baris buntu (mis. PON penuh saat authorize): tidak ada ONU di perangkat
        # yang bisa dihapus, jadi hapus baris DB saja tanpa perintah perangkat.
        onu.deleted_at = datetime.now(UTC)
        await log_activity(db, action="onu.delete", entity_type="onu",
                           entity_id=str(onu.id), success=True, user_id=job.created_by,
                           job_id=job.id, olt_id=onu.olt_id, onu_id=onu.id,
                           after={"reason": "onu_index kosong, hapus DB saja"})
        return {"raw_command": ""}
    result = await driver.delete(pon.slot, pon.port, onu.onu_index)
    if not result.success:
        # Idempotensi delete: tujuan akhirnya ONU tidak ada di perangkat. Bila
        # perangkat menjawab ONU sudah tidak ada, itu sukses, bukan gagal permanen
        # yang memaksa retry menghadapi ONU yang sudah hilang.
        if is_absence_output(result.raw_output or ""):
            result = DriverResult(success=True, raw_command=result.raw_command,
                                  raw_output=result.raw_output,
                                  message="Sudah tidak ada di perangkat (idempoten)")
    await _record(db, job, onu, "onu.delete", result)
    if reason:
        await log_activity(db, action="onu.delete_reason", entity_type="onu",
                           entity_id=str(onu.id), success=True, user_id=job.created_by,
                           job_id=job.id, olt_id=onu.olt_id, onu_id=onu.id,
                           after={"reason": reason, "details": details})
    onu.deleted_at = datetime.now(UTC)
    return _result(result)

async def reboot_onu(db: AsyncSession, job: Job, driver: OltDriver) -> dict:
    ensure_writes_allowed()
    onu, pon = await _load_positioned(db, job)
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
        raise ValidationAppError("set_state butuh field enabled (true/false)")
    enabled = payload["enabled"]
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
    dn_id = payload_id(dn_raw, "download_speed_profile_id") \
        if dn_raw is not None else None
    up_id = payload_id(up_raw, "upload_speed_profile_id") \
        if up_raw is not None else None
    if dn_id is None and up_id is None:
        raise ValidationAppError("Pilih minimal satu profile (download/upload)")
    dn_profile = await db.get(SpeedProfile, dn_id) if dn_id else None
    up_profile = await db.get(SpeedProfile, up_id) if up_id else None
    if dn_id and (dn_profile is None or dn_profile.is_active is False
                  or (dn_profile.olt_id is not None and dn_profile.olt_id != onu.olt_id)):
        raise NotFoundError(f"Speed profile {dn_id} not found for this OLT")
    if dn_profile is not None and dn_profile.direction != "download":
        raise ValidationAppError(f"Speed profile {dn_id} bukan profile download")
    if up_id and (up_profile is None or up_profile.is_active is False
                  or (up_profile.olt_id is not None and up_profile.olt_id != onu.olt_id)):
        raise NotFoundError(f"Speed profile {up_id} not found for this OLT")
    if up_profile is not None and up_profile.direction != "upload":
        raise ValidationAppError(f"Speed profile {up_id} bukan profile upload")
    if dn_profile and not dn_profile.device_profile_id:
        raise ValidationAppError(
            f"Speed profile {dn_id} belum di-push ke OLT (tidak ada device_profile_id)")
    if up_profile and not up_profile.device_profile_id:
        raise ValidationAppError(
            f"Speed profile {up_id} belum di-push ke OLT (tidak ada device_profile_id)")
    req = ModifyRequest(
        slot=pon.slot, port=pon.port, onu_id=onu.onu_index,
        upload_profile=up_profile.device_profile_id if up_profile else None,
        download_profile=dn_profile.device_profile_id if dn_profile else None,
    )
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
    if not await _identity_unchanged(db, onu, identity):
        # Baris berpindah posisi/serial di tengah CLI (move/replace
        # bersamaan): nilai perangkat lama tidak ditulis ke baris
        # baru. Laporan tetap dikembalikan apa adanya.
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
        if value is None:
            return None
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None
        return number if lo <= number <= hi else None

    def _field(name):
        return getattr(detail, name, None)

    def _rx_bounded(value):
        # float() polos pada nilai non-numerik meledakkan job ini
        # dengan ValueError, padahal maksud batas titik tulis adalah
        # nilai melanggar kontrak dibaca sebagai tidak terbaca.
        if value is None:
            return None
        try:
            return valid_rx_dbm(float(value))
        except (TypeError, ValueError):
            return None

    bounded = {
        "rx_power_dbm": _rx_bounded(_field("rx_power_dbm")),
        "tx_power_dbm": _bounded(_field("tx_power_dbm"), -10.0, 15.0),
        "olt_rx_power_dbm": _rx_bounded(_field("olt_rx_power_dbm")),
        "temperature_c": _bounded(_field("temperature_c"), -40.0, 125.0),
        "voltage_v": _bounded(_field("voltage_v"), 0.0, 30.0),
        "bias_current_ma": _bounded(_field("bias_current_ma"), 0.0, 200.0),
    }
    for field, value in bounded.items():
        if value is not None or offline:
            setattr(onu, field, value)
    distance = _bounded(_field("distance_m"), 1, 100_000)
    if distance is not None:
        onu.distance_m = int(distance)
    for field in ("software_version", "hardware_version"):
        value = getattr(detail, field)
        if value is not None:
            setattr(onu, field, value)
    if bounded["rx_power_dbm"] is not None:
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
    vlan = await db.get(Vlan, vlan_id)
    if vlan is None or vlan.is_active is False \
            or (vlan.olt_id is not None and vlan.olt_id != onu.olt_id):
        raise NotFoundError(f"VLAN {vlan_id} not found for this OLT")
    _reject_management_vlan(vlan)
    await require_vlan_egress(db, vlan, onu.olt_id, exclude_onu_id=onu.id)
    old = await db.get(Vlan, onu.vlan_id) if onu.vlan_id else None
    result = await driver.set_onu_vlan(pon.slot, pon.port, onu.onu_index,
                                       old.vlan_id if old else None, vlan.vlan_id)
    try:
        await _record(db, job, onu, "onu.set_vlan", result)
    except Exception:
        # Kegagalan parsial bisa sudah mengubah service-port di
        # perangkat sementara DB masih VLAN lama: tandai failed
        # supaya keadaan tidak diklaim sehat; sinkron menyembuhkan
        # dari bukti perangkat (D12).
        onu.config_state = "failed"
        await db.commit()
        raise
    onu.vlan_id = vlan.id
    # Konsistensi dua jalur VLAN: daftar attached (service_vlan_ids) adalah VLAN
    # yang terpasang di perangkat. Bila daftar itu sudah tersinkron (bukan None),
    # ganti VLAN primer lama dengan yang baru di daftar itu — kalau tidak, kolom
    # VLAN di Configured dan daftar attached akan menampilkan VLAN yang berbeda
    # sampai metadata sync berikutnya. Bila daftar belum pernah tersinkron (None),
    # jangan mengarangnya.
    if onu.service_vlan_ids is not None:
        if old is not None:
            onu.service_vlan_ids = [
                vlan.vlan_id if n == old.vlan_id else n for n in onu.service_vlan_ids
            ]
        elif vlan.vlan_id not in onu.service_vlan_ids:
            # old None = VLAN primer belum pernah tercatat: tambahkan yang baru
            # bila belum ada, jangan duplikat bila sudah ada di daftar.
            onu.service_vlan_ids = [*onu.service_vlan_ids, vlan.vlan_id]
        # Dedup pertahanan terakhir: daftar tidak boleh memuat VLAN yang sama
        # dua kali (perintah service-port per indeks akan bentrok).
        seen: set[int] = set()
        onu.service_vlan_ids = [
            n for n in onu.service_vlan_ids if not (n in seen or seen.add(n))
        ]
    return _result(result)

async def _delete_for_reauthorize(db: AsyncSession, onu: Onu, driver: OltDriver,
                                  slot: int, port: int, onu_index: int) -> DriverResult:
    """Langkah hapus replace/move: galat transport di tengah hapus
    berarti keadaan entry perangkat TIDAK PASTI (perintah `no onu`
    bisa sudah teraplikasi sebelum sesi putus).

    Tanpa penanda ini, kegagalan semacam itu lolos dari blok
    pemulihan authorize: baris tetap config_state success dengan
    last_sync_at lama, lalu sinkron inventaris berikutnya menganggap
    serial yang hilang dari snapshot sebagai pelanggan yang dicabut
    dan meng-auto-hapus barisnya. Tandai failed + kosongkan
    last_sync_at (penjaga auto-hapus yang sama dengan jalur
    authorize gagal) dan commit sebelum melempar ulang. Penolakan
    perangkat yang terbaca sebagai DriverResult gagal TIDAK masuk
    sini: entry terbukti masih ada, pemanggil mencatatnya lewat
    _record seperti biasa."""
    try:
        return await driver.delete(slot, port, onu_index)
    except Exception:
        onu.config_state = "failed"
        onu.last_sync_at = None
        await db.commit()
        raise


async def _validate_reauthorize_prereqs(db: AsyncSession, onu: Onu, pon: PonPort,
                                        driver: OltDriver, *, need_free_index: bool) -> None:
    """Prasyarat authorize ulang untuk move dan replace, dicek SEBELUM
    perintah delete dikirim: kegagalan di sini menghentikan job dengan
    entry perangkat lama utuh, bukan layanan putus lalu DB failed."""
    olt = await db.get(Olt, onu.olt_id)
    try:
        capacity = pon_capacity(pon, olt) if olt is not None else getattr(pon, "max_onus", None) or 0
    except AttributeError:
        capacity = getattr(pon, "max_onus", None) or 0
    if need_free_index:
        used = set(await driver.list_onu_ids(pon.slot, pon.port))
        db_used = (await db.execute(select(Onu.onu_index).where(
            Onu.pon_port_id == pon.id, Onu.onu_index.is_not(None),
            Onu.deleted_at.is_(None), Onu.id != onu.id))).scalars().all()
        used.update(i for i in db_used if i is not None)
        if pick_free_onu_index(sorted(used), capacity) is None:
            raise CommandRejectedError(f"PON {pon.slot}/{pon.port} full")
    elif onu.onu_index is not None and capacity and onu.onu_index > capacity:
        raise CommandRejectedError(
            f"ONU ID {onu.onu_index} melebihi kapasitas PON {pon.slot}/{pon.port} ({capacity})")
    vlan = await db.get(Vlan, onu.vlan_id) if onu.vlan_id else None
    if vlan is not None and (vlan.is_active is False
                             or (vlan.olt_id is not None and vlan.olt_id != onu.olt_id)):
        raise NotFoundError(f"VLAN {vlan.id} tidak valid untuk OLT ini")
    for pid, direction in ((onu.download_speed_profile_id, "download"),
                           (onu.upload_speed_profile_id, "upload")):
        if not pid:
            continue
        profile = await db.get(SpeedProfile, pid)
        if profile is None or profile.is_active is False \
                or (profile.olt_id is not None and profile.olt_id != onu.olt_id):
            raise NotFoundError(f"Speed profile {pid} tidak valid untuk OLT ini")
        if profile.direction != direction:
            raise ValidationAppError(
                f"Speed profile {pid} arahnya {profile.direction}, bukan {direction}")
        if not profile.device_profile_id:
            raise ValidationAppError(
                f"Speed profile {pid} belum di-push ke OLT "
                f"(tidak ada device_profile_id)")


async def replace_onu(db: AsyncSession, job: Job, driver: OltDriver) -> dict:
    """Ganti SN: hapus ONU lama di OLT lalu authorize SN baru di ONU ID yang sama.

    # UNVERIFIED: uji di ONU test — urutan delete+authorize ini belum dijalankan ke
    # perangkat nyata. Baris DB (pelanggan, paket, VLAN) tetap, hanya serial_number ganti,
    # sehingga riwayat sinyal dan log pelanggan tidak terputus (PRD 3.4.6).
    """
    ensure_writes_allowed()
    onu, pon = await _load(db, job)
    payload = job_payload(job)
    raw_serial = payload.get("serial_number")
    new_serial = normalize_serial(raw_serial) if isinstance(raw_serial, str) else ""
    if not new_serial:
        raise ValidationAppError("replace_onu butuh serial_number")
    # Validasi token SEBELUM delete: serial tidak sah yang baru gagal di
    # builder authorize sesudah entry lama terhapus memutus layanan
    # pelanggan tanpa jalan pulih otomatis.
    if not is_valid_serial(new_serial):
        raise ValidationAppError("Serial number baru tidak valid (token tanpa spasi)")
    new_type = payload.get("onu_type")
    if new_type is not None and (not isinstance(new_type, str)
                                 or not is_valid_cli_token(new_type)):
        raise ValidationAppError("Tipe ONU tidak valid (token tanpa spasi)")
    if await _serial_taken(db, onu.olt_id, new_serial, exclude_id=onu.id):
        raise ConflictError(f"ONU {new_serial} sudah terdaftar di OLT ini")
    await _validate_reauthorize_prereqs(db, onu, pon, driver, need_free_index=False)
    old_serial = onu.serial_number
    if onu.onu_index is None:
        # Baris gagal ber-index kosong (mis. PON penuh saat authorize):
        # tidak ada entry perangkat yang dihapus, authorize memilih
        # index-nya sendiri (K6). Mengirim delete `:None` hanya
        # menghasilkan penolakan perangkat yang tak masuk akal.
        delete_result = DriverResult(
            success=True, raw_command="",
            raw_output="", message="ONU ID kosong, langkah hapus dilewati")
    else:
        delete_result = await _delete_for_reauthorize(
            db, onu, driver, pon.slot, pon.port, onu.onu_index)
    if not delete_result.success:
        # Idempotensi yang sama seperti delete_onu: tujuan langkah hapus adalah
        # ONU tidak ada di perangkat. Bila perangkat menjawab sudah tidak ada,
        # itu sukses untuk langkah ini, bukan alasan menggagalkan replace.
        if is_absence_output(delete_result.raw_output or ""):
            delete_result = DriverResult(
                success=True, raw_command=delete_result.raw_command,
                raw_output=delete_result.raw_output,
                message="Sudah tidak ada di perangkat (idempoten)")
    await _record(db, job, onu, "onu.replace.delete", delete_result)
    # JANGAN commit serial baru di sini: _record di atas hanya commit LOG (bila
    # authorize gagal, _record authorize akan commit config_state failed — tapi
    # serial lama tetap utuh, lihat di bawah). Serial baru hanya ditulis ke baris
    # setelah authorize terbukti, supaya kegagalan tidak mengunci baris dengan
    # serial yang tidak ada di perangkat.
    old_type = onu.onu_type
    old_mac, old_sw, old_hw = onu.mac_address, onu.software_version, onu.hardware_version
    old_genieacs = onu.genieacs_device_id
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
    except Exception:
        # Kembalikan serial lama DAN commit pemulihan ini. Dua jalur gagal harus
        # ditutup: (a) _record authorize sudah commit serial baru + failed —
        # commit di sini menimpa kembali ke serial lama; (b) authorize gagal
        # sebelum _record (exception driver) sehingga belum ada commit — commit
        # di sini menulis serial lama + failed sebagai keadaan buntu yang bisa
        # diperbaiki (resync meng-authorize ulang serial lama, delete menghapus
        # barisnya). Tanpa commit ini, rollback worker di _fail akan membatalkan
        # pemulihan dan baris tetap terkunci serial baru.
        onu.serial_number = old_serial
        # MAC/versi/tipe lama dipulihkan juga: perangkat lama masih
        # terpasang (authorize gagal), jadi datanya tetap berlaku dan
        # tidak boleh hilang permanen hanya karena replace gagal.
        onu.mac_address, onu.software_version, onu.hardware_version = old_mac, old_sw, old_hw
        onu.genieacs_device_id = old_genieacs
        onu.onu_type = old_type
        onu.config_state = "failed"
        # Entry perangkat bisa setengah terbuat ber-serial baru:
        # last_sync_at dikosongkan supaya auto-hapus tidak membuang
        # baris pelanggan ini sebelum operator memutuskan (D8).
        onu.last_sync_at = None
        await db.commit()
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
        after={"detail": "Konfigurasi perangkat lama (port, WiFi, PPPoE, VoIP, "
               "mgmt-IP) tidak terbawa replace dan perlu diterapkan ulang"})
    await db.execute(delete(UnconfiguredOnu).where(
        UnconfiguredOnu.olt_id == onu.olt_id,
        func.upper(UnconfiguredOnu.serial_number) == new_serial
    ))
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
        raise NotFoundError("PON tujuan tidak ditemukan di OLT ini")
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
    await _validate_reauthorize_prereqs(db, onu, target, driver,
                                        need_free_index=not resumed)
    old_pon_id, old_index = onu.pon_port_id, onu.onu_index
    if resumed:
        delete_result = DriverResult(
            success=True, raw_command="", raw_output="",
            message="Baris sudah di PON tujuan; langkah hapus dilewati, "
                    "otorisasi dilanjutkan")
    elif old_index is None:
        delete_result = DriverResult(
            success=True, raw_command="", raw_output="",
            message="ONU ID kosong, langkah hapus dilewati")
    else:
        delete_result = await _delete_for_reauthorize(
            db, onu, driver, old_pon.slot, old_pon.port, old_index)
    if not delete_result.success:
        if is_absence_output(delete_result.raw_output or ""):
            delete_result = DriverResult(
                success=True, raw_command=delete_result.raw_command,
                raw_output=delete_result.raw_output,
                message="Sudah tidak ada di perangkat (idempoten)")
        else:
            await _record(db, job, onu, "onu.move.delete", delete_result)
    await _record(db, job, onu, "onu.move.delete", delete_result)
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
    except Exception:
        onu.pon_port_id = old_pon_id
        onu.onu_index = old_index
        onu.config_state = "failed"
        onu.last_sync_at = None
        await db.commit()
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
        after={"detail": "Konfigurasi perangkat lama (port, WiFi, PPPoE, VoIP, "
               "mgmt-IP) tidak terbawa pindah PON dan perlu diterapkan ulang"})
    await db.flush()
    return {"raw_command": f"{delete_result.raw_command} ; {authorize_result['raw_command']}"}


async def restore_factory(db: AsyncSession, job: Job, driver: OltDriver) -> dict:
    # UNVERIFIED: uji di ONU test — tidak ada transkrip CLI restore-factory ZTE di repo,
    # perintahnya disusun mengikuti pola pon-onu-mng. JANGAN dijalankan ke OLT produksi
    # sebelum diverifikasi di ONU test.
    ensure_writes_allowed()
    onu, pon = await _load_positioned(db, job)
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
        raise ValidationAppError(f"View diagnostik '{view}' tidak dikenal")
    # Resolusi ramping satu query (putaran 54): diagnostik hanya butuh
    # id/olt_id/onu_index, bukan baris detail sembilan join + entitas
    # Olt penuh yang dulu dibaca _get_row + _require_olt_active per klik.
    targets, ambiguous = await _resolve_enqueue_targets(db, [serial], user)
    onu = _enqueue_target_or_raise(targets, ambiguous, serial)
    _require_olt_state(await _olt_states(db, {onu.olt_id}), onu.olt_id)
    if view in MANAGER_ONLY_VIEWS and user.role not in MANAGERS:
        raise ForbiddenError("Peran Anda tidak boleh membuka running-config ONU")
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
        raise ConflictError("Permintaan diagnostik untuk ONU ini masih diproses")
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
        raise ConflictError("Permintaan diagnostik untuk ONU ini masih diproses") from None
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
    # Jejak akses dicatat (siapa membuka apa, kapan) TANPA isi output: running-config
    # memuat kredensial pelanggan dan activity_logs ikut ke backup.
    await log_activity(
        db, action=f"onu.read_{view}", entity_type="onu", entity_id=str(onu.id), success=True,
        user_id=job.created_by, job_id=job.id, olt_id=onu.olt_id, onu_id=onu.id,
        raw_command=report.raw_command,
        after={"lines": report.output.count("\n") + 1 if report.output else 0},
    )
    if view == "running" and await _identity_unchanged(db, onu, identity):
        management = set((await db.execute(select(Vlan.vlan_id).where(
            Vlan.type == "management", or_(Vlan.olt_id == onu.olt_id, Vlan.olt_id.is_(None))
        ))).scalars())
        _sync_wan_from_running(onu, report.output, management)
    return {"view": report.view, "output": report.output, "raw_command": report.raw_command}


def _sync_wan_from_running(onu: Onu, output: str, management: set[int]) -> None:
    """Sinkronkan kolom WAN ONU dari running-config yang baru dibaca (DB jadi cache terbaru).

    Dua hal yang diambil: VLAN WAN (`flow 1 ... vlan N`) dan PPPoE. Masing-masing hanya
    menulis bila perangkat memang melaporkannya; yang tidak ada dibiarkan apa adanya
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
        raise ForbiddenError("Peran pembuat job tidak boleh membuka running-config ONU")
    return await _run_diagnostic(db, job, driver, "running")


async def read_onu_software(db: AsyncSession, job: Job, driver: OltDriver) -> dict:
    return await _run_diagnostic(db, job, driver, "software")
