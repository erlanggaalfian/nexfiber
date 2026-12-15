"""OLT CRUD + OLT-level jobs. Any contact with the OLT goes through the job queue (PRD 4.2),
except the pre-save connection check, which has no saved credentials to hand the worker.
"""

import asyncio
import logging
import math
import time
from dataclasses import asdict
from types import SimpleNamespace
from datetime import UTC, datetime, timezone

from pydantic import ValidationError as PydanticValidationError
from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from app.core.like import clean_search_term

logger = logging.getLogger(__name__)

from app.core.changes import effective_changes, same_value
from app.core.config import settings
from app.core.db import cli_read_session, device_key, lock_in_use, olt_cli_lock, stamp_cli_write_zombie
from app.core.exceptions import (
    AppError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
    NotSupportedError,
    TooManyRequestsError,
    ValidationAppError,
    is_session_refusal,
    is_unique_violation,
    seconds_phrase,
    short_repr,
    LockLostError,
)
from app.core.payload_int import job_payload, payload_id, payload_int, safe_float
from app.core.rbac import (
    MANAGERS,
    SUPERADMIN,
    owner_scope_id,
    require_manager,
    require_superadmin,
    scope_olt_ids,
)
from app.core.security import decrypt_secret, encrypt_secret
from app.core.serial import ascii_lower, ascii_lower_sql
from app.core.signal import (
    SIGNAL_CRITICAL_DEFAULT_DBM,
    SIGNAL_WARN_DEFAULT_DBM,
    olt_reject_below_dbm,
    olt_signal_critical_dbm,
    olt_signal_warn_dbm,
)
from app.drivers.errors import redact_secrets, result_error
from app.drivers.factory import build_driver
from app.drivers.transport.registry import ensure_transport_tracking, zombie_proven_clean
from app.drivers.transport.snmp import SnmpTransport
from app.drivers.types import debug_log
from app.drivers.zte_c320 import (
    MAX_UPLINK_PORTS,
    OID_BOARD_NAME,
    build_port_config_commands,
    normalize_uplink_name,
    validate_uplink_name,
)
from app.models.job import Job
from app.models.olt import Olt, OltAccess
from app.models.user import User
from app.repositories import job_repo, olt_repo, setting_repo, user_repo
from app.repositories.activity_log_repo import log_activity
from app.schemas.master_data import required_text_out
from app.schemas.olt import (
    InterfaceOut,
    InterfacesOut,
    OltCardOut,
    OltCreate,
    OltDetail,
    OltOut,
    OltQuickSearchOut,
    OltRow,
    OltSyncStatus,
    OltTestRequest,
    OltTestResult,
    OltUpdate,
    PonBulkResult,
    PonPortOut,
    PonPortUpdate,
    PonZoneChange,
    PortConfigRequest,
    SnmpCommunityProbeRequest,
    SnmpCommunityProbeResult,
)
# Satu definisi kunci nama splitter (master_data_service): salinan
# lokal tanpa strip menyimpang dari identitas sinkron sehingga clone
# transfer gagal memakai ulang splitter seidentitas (putaran 115).
from app.services.master_data_service import (
    _clean_optional_text,
    _splitter_name_key,
    normalize_master_name,
    zone_display_and_key,
)
from app.schemas.olt_settings import (
    AdvancedSettingsOut,
    AdvancedSettingsUpdate,
    OltSettingsOut,
    OltSettingsUpdate,
    _ntp_servers,
)
from app.services import job_service, olt_onboarding
from app.services.onu_service import ensure_writes_allowed

SECRET_FIELDS = {
    "cli_password": "cli_password_enc",
    "cli_enable_password": "cli_enable_password_enc",
    "snmp_community": "snmp_community_enc",
    "snmp_community_rw": "snmp_community_rw_enc",
}

# sysDescr (NEXFIBER-SNMP-OID.md, verified on every vendor): cheapest proof SNMP answers.
OID_SYS_DESCR = "1.3.6.1.2.1.1.1"

async def get_olt(db: AsyncSession, olt_id: int, user: User) -> Olt:
    olt_id = payload_id(olt_id, "olt_id")
    olt = await olt_repo.get_active(db, olt_id, scope_olt_ids(user))
    if olt is None:
        raise NotFoundError(f"OLT {olt_id} not found")
    return olt

async def get_olt_gate(db: AsyncSession, olt_id: int, user: User) -> Olt:
    """Gerbang keberadaan OLT ter-scope bentuk ramping (putaran 276 E).

    Pemanggil yang hanya menilai ada/tidak lalu membaca id atau
    max_onu_per_port (gerbang PON, reboot massal, baca-balik
    kapasitas) sebelumnya memuat entitas Olt utuh lewat get_olt:
    JSONB cards/settings/capabilities dan kredensial terenkripsi
    ikut di-detoast per gerbang, termasuk gerbang kedua dalam
    permintaan yang sama (_get_pon sesudah gerbang aksi). Scope,
    404, dan pesan galatnya sama persis dengan get_olt;
    pemanggil yang membaca field lain tetap memakai get_olt."""
    olt_id = payload_id(olt_id, "olt_id")
    olt = await olt_repo.get_active_gate(db, olt_id, scope_olt_ids(user))
    if olt is None:
        raise NotFoundError(f"OLT {olt_id} not found")
    return olt


async def get_olt_cards(db: AsyncSession, olt_id: int, user: User) -> Olt:
    """Gerbang keberadaan OLT ter-scope bentuk kartu (putaran 582).

    card_reboot hanya membaca id dan cards; scope, 404, dan
    pesan galatnya sama persis dengan get_olt."""
    olt_id = payload_id(olt_id, "olt_id")
    olt = await olt_repo.get_active_cards(db, olt_id, scope_olt_ids(user))
    if olt is None:
        raise NotFoundError(f"OLT {olt_id} not found")
    return olt


async def get_olt_for_action(db: AsyncSession, olt_id: int, user: User) -> Olt:
    """get_olt + gate is_active, KHUSUS endpoint aksi manual (antre job, sync ulang,
    set_port_config). Detail/list sengaja tetap pakai get_olt: OLT nonaktif tetap
    harus bisa dilihat dan diaktifkan kembali, bukan 404/409 di halaman detailnya.

    Barisnya bentuk gerbang aksi ramping (olt_repo._OLT_ACTION_LOAD,
    putaran 276 E): pemanggil aksi hanya membaca id, created_at,
    max_onu_per_port, uplink_ports, dan potret uplink; kolom
    driver dimuat terpisah saat bacaan live benar-benar berjalan
    (_load_olt_driver_columns)."""
    olt_id = payload_id(olt_id, "olt_id")
    olt = await olt_repo.get_active_action(db, olt_id, scope_olt_ids(user))
    if olt is None:
        raise NotFoundError(f"OLT {olt_id} not found")
    if getattr(olt, "is_active", True) is False:
        raise ConflictError(f"OLT {olt_id} is inactive; enable it first before queueing a job")
    return olt


async def list_olts_page(db: AsyncSession, user: User, *,
                         limit=None, offset=0) -> tuple[list[Olt], int]:
    """Halaman daftar OLT + total ter-scope (putaran 286):
    jalur API terplafon MASTER_LIST_MAX tanpa limit.
    list_rows jalur Dashboard tidak ikut terplafon: baris
    per-OLT dashboard memang harus utuh."""
    from app.core.pagination import master_limit_offset

    limit, offset = master_limit_offset(limit, offset)
    scope = scope_olt_ids(user)
    return await olt_repo.list_active_with_total(
        db, scope, limit=limit, offset=offset)

async def quick_search(db: AsyncSession, user: User, q: str) -> list[OltQuickSearchOut]:
    # Kata kosong sesudah pangkas spasi bukan pencarian: q=" "
    # lolos min_length router tetapi sebelumnya mencocokkan nama
    # ber-spasi saja. Pencarian cepat tanpa kata = tanpa hasil,
    # bukan daftar semua OLT.
    cleaned = clean_search_term(q, max_length=100)
    if cleaned is None:
        return []
    rows = await olt_repo.quick_search(db, scope_olt_ids(user), cleaned)
    return [OltQuickSearchOut(id=r[0], name=r[1], host=r[2], model=r[3],
                              status=r[4]) for r in rows]


def _access_visibility_kwargs(user: User) -> dict:
    """Visibilitas access_user_ids pemanggil sebagai kwarg repo
    (putaran 601): daftar penerima akses hanya ditampilkan ke
    Superadmin dan pemilik OLT (_rows_out), jadi repo tidak
    perlu menilai subquery-nya untuk baris yang daftarnya
    pasti dibuang. Superadmin tanpa kwarg (bawaan repo menilai
    semua baris, bentuk panggilan lama utuh); Admin hanya
    baris miliknya; role lain tidak membawa daftar apa pun."""
    if user.role == SUPERADMIN:
        return {}
    if user.role in MANAGERS:
        return {"access_viewer_id": user.id}
    return {"include_access": False}


async def list_rows(db: AsyncSession, user: User, search: str | None = None,
                    onu_counts: dict[int, tuple[int, int, int]] | None = None) -> list[OltRow]:
    # onu_counts hanya diteruskan bila terisi (jalur Dashboard):
    # bentuk panggilan lama utuh untuk pemanggil lain.
    if onu_counts is None:
        rows = await olt_repo.list_rows(db, scope_olt_ids(user),
                                       clean_search_term(search, max_length=100))
    else:
        rows = await olt_repo.list_rows(
            db, scope_olt_ids(user),
            clean_search_term(search, max_length=100),
            onu_counts=onu_counts, **_access_visibility_kwargs(user))
    return await _rows_out(db, user, rows)


_OLT_OUT_FIELDS = tuple(OltOut.model_fields)


def _olt_out_fields(olt: Olt) -> dict:
    """Nilai mentah field OltOut dari entitas, untuk skema turunan
    (OltRow/OltDetail) divalidasi sekali saja.

    Bentuk lama OltOut.model_validate(olt).model_dump() lalu
    OltRow(**...) menjalankan seluruh validator OltOut dua kali
    per baris pada tiap polling dashboard dan muat OLT
    Management, termasuk redact_secrets atas last_error warisan
    (terukur lokal putaran 364: 21,0 -> 14,7 us per baris tanpa
    last_error, 179 -> 99 us dengan last_error berrahasia).
    Validator yang sama (host teks, masker cli_username, redaksi
    last_error) tetap berjalan satu kali pada skema turunan
    karena field-nya warisan OltOut; yang dibuang hanya
    validasi + dump antaranya. Atribut yang dibaca persis
    himpunan load_only repo (_OLT_OUT_LOAD + id), sama seperti
    model_validate from_attributes sebelumnya."""
    return {field: getattr(olt, field) for field in _OLT_OUT_FIELDS}


async def _rows_out(db: AsyncSession, user: User, rows) -> list[OltRow]:
    # access_user_ids adalah data pengelolaan akses (siapa saja yang
    # diberi akses ke OLT ini): hanya Superadmin dan pemilik OLT yang
    # melihatnya. Admin penerima akses bersama tidak perlu enumerasi
    # penerima lain, dan role User menerima daftar kosong.
    # Baris jalur Dashboard (putaran 483 E) dan halaman OLT
    # Management (putaran 522 E) membawa daftar itu di ekornya,
    # jadi access_map terpisah hanya dibayar baris bentuk lama
    # yang belum membawanya dan memang terlihat pemanggil;
    # visibilitas dinilai sama di kedua bentuk, daftar bawaan
    # baris tidak pernah bocor ke bukan pemilik.
    visible_ids = [row[0].id for row in rows
                   if (user.role == SUPERADMIN
                       or row[0].owner_id == user.id)
                   and len(row) < 6]
    access = await olt_repo.access_map(db, visible_ids) if visible_ids else {}
    out = []
    for row in rows:
        olt, owner_name, onu_count, onu_online, onu_los = row[:5]
        if user.role == SUPERADMIN or olt.owner_id == user.id:
            access_ids = (list(row[5] or []) if len(row) >= 6
                          else access.get(olt.id, []))
        else:
            access_ids = []
        out.append(OltRow(
            **_olt_out_fields(olt), owner_name=owner_name,
            access_user_ids=access_ids,
            onu_count=onu_count, onu_online=onu_online, onu_los=onu_los,
            cpu_pct=olt.cpu_pct, ram_pct=olt.ram_pct,
            temperature_c=olt.temperature_c))
    return out


async def list_rows_page(db: AsyncSession, user: User,
                         search: str | None = None, *,
                         limit=None, offset=0) -> tuple[list[OltRow], int]:
    """Halaman /api/olts/rows + total (putaran 296): jalur API
    terplafon MASTER_LIST_MAX pola list_olts_page; list_rows
    jalur Dashboard tetap utuh tanpa plafon."""
    from app.core.pagination import master_limit_offset

    limit, offset = master_limit_offset(limit, offset)
    # Satu statement halaman membawa baris, total, dan
    # access_user_ids (putaran 522 E), jadi snapshot REPEATABLE
    # READ putaran 328 yang dulu menyelaraskan statement
    # halaman dengan access_map sesudahnya tidak lagi dibayar:
    # satu statement adalah snapshotnya sendiri, akses yang
    # dicabut/diberi bersamaan tidak bisa tampil tidak sejalan
    # dengan barisnya.
    scope = scope_olt_ids(user)
    cleaned = clean_search_term(search, max_length=100)
    rows, total = await olt_repo.list_rows_with_total(
        db, scope, cleaned, limit=limit, offset=offset,
        **_access_visibility_kwargs(user))
    return await _rows_out(db, user, rows), total

async def _manager(db: AsyncSession, user_id: int) -> User:
    """Hanya Admin/Superadmin aktif boleh memiliki atau diberi akses ke OLT (PRD 3.7).

    "Aktif" di sini dicek dua lapis: tidak soft-delete DAN is_active — sebelumnya
    hanya deleted_at yang dicek, sehingga user yang dinonaktifkan masih bisa
    dijadikan pemilik/penerima akses.
    """
    # Id dinilai ketat sebelum query kunci (putaran 124): lock_user
    # membandingkan User.id == user_id apa adanya, jadi bool True
    # dari pemanggil non-router menyamar baris 1 di sesi longgar
    # atau meledak galat tipe bigint di Postgres, dan id raksasa
    # meledak DataError — keduanya 500, bukan 422/404 jujur.
    user_id = payload_id(user_id, "user_id")
    # Kunci baris penerima sebelum menilai aktifnya: deaktivasi user
    # mengunci baris yang sama dan menghitung ulang OLT sesudah kunci,
    # jadi transfer ke Admin yang sedang dinonaktifkan tidak bisa
    # commit bersamaan meninggalkan Admin nonaktif pemilik OLT.
    return _require_manager(await user_repo.lock_user(db, user_id))


def _require_manager(manager: User | None) -> User:
    """Penilaian manager aktif atas baris yang sudah terkunci.

    Satu definisi untuk _manager satuan dan validasi batch
    _access_wanted: pesan dan syaratnya tidak boleh menyimpang
    antara kedua jalur.
    """
    if manager is None or manager.deleted_at is not None\
            or manager.is_active is not True or manager.role not in MANAGERS:
        raise ValidationAppError("OLT owner/access recipient must be an active Admin or Superadmin")
    return manager

async def _owner_id(db: AsyncSession, owner_id: int | None, user: User) -> int:
    """Superadmin picks the owner; anyone else owns what it touches (PRD 3.7).

    Perubahan perilaku yang disengaja (sebelumnya diam-diam ditulis ulang):
    non-Superadmin yang MENGIRIM owner_id kini DITOLAK, bukan ditulis ulang
    menjadi user.id — penulisan ulang diam-diam menyembunyikan percobaan
    merebut/mengubah kepemilikan dan membuat API berbohong tentang apa yang
    disimpan. Bila owner_id tidak dikirim (None), pemiliknya tetap pemanggil.
    """
    if owner_id is None:
        # Pemilik = pemanggil: kunci barisnya juga, supaya deaktivasi
        # pemanggil yang berjalan bersamaan tidak lolos cek jumlah OLT
        # sebelum OLT baru ini commit.
        return (await _manager(db, user.id)).id
    if user.role != SUPERADMIN:
        raise ForbiddenError("Only a Superadmin can set the OLT owner_id")
    return (await _manager(db, owner_id)).id

def _secret_changed(olt: Olt, field: str, plaintext: str) -> bool:
    """Rahasia PATCH sama dengan tersimpan = bukan perubahan: membandingkan
    ciphertext tidak bisa (enkripsi ber-nonce), jadi bandingkan plaintext
    hasil dekripsi. Tanpa ini form edit yang mengisi ulang kredensial
    yang sama memulai rantai sinkron dan membatalkan job pending."""
    stored = getattr(olt, SECRET_FIELDS[field])
    if stored is None:
        return True
    try:
        return decrypt_secret(stored) != plaintext
    except Exception:
        # Ciphertext korup tidak bisa dibandingkan dan tidak boleh
        # menghalangi operator menyimpan ulang kredensial untuk
        # memperbaikinya: anggap berubah supaya nilai baru menimpa.
        return True


async def _access_wanted(db: AsyncSession, owner_id: int, user_ids: list[int],
                         user: User) -> list[int]:
    """Validasi daftar akses bersama: Superadmin saja, penerima manager
    aktif, pemilik utama tidak perlu baris sendiri."""
    if user.role != SUPERADMIN:
        raise ForbiddenError("Only a Superadmin can manage shared OLT access")
    # Daftar penerima dinilai ketat per item sebelum dedup/kunci
    # (putaran 124): bentuk lama meneruskan item apa adanya ke
    # sorted() dan lock_users, jadi daftar campuran teks/int
    # meledak TypeError, bool True menyamar penerima 1 lewat
    # kesetaraan hash dict, dan id raksasa meledak galat tipe
    # bigint — semuanya 500 bagi pemanggil non-router. Id sah
    # diteruskan kanonis sebagai int, urutan masukan terdedup
    # dan pengecualian pemilik utama sama seperti sebelumnya.
    if not isinstance(user_ids, (list, tuple)):
        raise ValidationAppError("Access recipient list must be a list")
    if len(user_ids) > 200:
        # Skema router membatasi 200; daftar raksasa non-router
        # sebelumnya mengunci ribuan baris pengguna (putaran 139).
        raise ValidationAppError("Access recipient list must have at most 200 entries")
    canon = [payload_id(uid, "user_id") for uid in user_ids]
    wanted = [uid for uid in dict.fromkeys(canon) if uid != owner_id]
    # Kunci penerima dalam urutan id menaik (urutan global jalur user)
    # supaya dua pengaturan akses bersamaan tidak deadlock. Satu
    # statement batch berurutan id mengambil kunci dalam urutan
    # yang sama seperti loop lock_user lama (putaran 102 E);
    # penilaian berjalan dalam urutan menaik yang sama, jadi
    # penerima tidak sah pertama yang dilaporkan tidak berubah.
    locked = await user_repo.lock_users(db, sorted(wanted))
    for uid in sorted(wanted):
        _require_manager(locked.get(uid))
    # Himpunan akhir kanonis terurut user_id seperti
    # access_map (putaran 328 F328-12, pasangan
    # set_user_access): respons pengaturan akses tidak
    # bergantung urutan masukan.
    return sorted(wanted)


def _owner_transfer_access_cleanup(old_owner: int, new_owner: int,
                                   *, access_explicit: bool) -> tuple[int, ...]:
    """Baris olt_access yang wajib dibuang saat pemilik OLT berpindah.

    Pemilik utama tidak pernah perlu baris akses sendiri
    (_access_wanted selalu mengecualikannya), tetapi transfer
    pemilik tanpa daftar akses eksplisit sebelumnya membiarkan
    baris penerima yang kini menjadi pemilik tertinggal:
    daftar akses menampilkan pemilik sebagai penerima, dan
    transfer berikutnya menghidupkan baris basi itu menjadi
    scope penuh pemilik lama tanpa pemberian Superadmin baru
    (putaran 223). Pemilik lama ikut dibersihkan supaya baris
    warisan atas namanya tidak ikut hidup kembali. Daftar
    akses eksplisit pada PATCH yang sama tidak dibersihkan di
    sini: set_access mengganti seluruh daftar dan sudah
    mengecualikan pemilik baru, jadi penerima yang disebut
    eksplisit (termasuk pemilik lama) tetap sah."""
    if access_explicit or old_owner == new_owner:
        return ()
    return tuple(dict.fromkeys((old_owner, new_owner)))


def _transfer_stranded_preset_ids(candidates, *, olt_id: int,
                                  splitter_olts: dict, profiles,
                                  vlans, post_scope_olt_ids) -> set:
    """Preset pemilik lama yang terdampar oleh transfer OLT ini.

    Semesta transfer _transfer_masters semula hanya preset yang
    dirujuk ONU OLT ini, padahal preset pemilik lama juga bisa
    terikat OLT itu lewat splitter-nya (splitter.olt_id), nama
    speed profile per-OLT, atau nomor VLAN per-OLT. Sesudah
    transfer pemilik lama kehilangan scope atas OLT itu (baris
    aksesnya dibersihkan, putaran 223), jadi rujukan yang hanya
    hidup di OLT ini tidak akan pernah cocok lagi saat preset
    dipakai otorisasi, dan pemilik baru tidak menerima preset
    yang memang dibangun untuk OLT itu (cermin A223-2 dari arah
    transfer). Rujukan dinilai hidup sesudah transfer bila
    cocokannya global atau berada di OLT lain dalam scope
    pemilik lama sesudah transfer (post_scope_olt_ids); profile
    dan VLAN nonaktif tidak hidup di mana pun, dan nomor VLAN
    yang di OLT ini hanya management bukan rujukan VLAN utama
    yang sah. Preset terdampar ikut semesta transfer dan
    pindah/gandakan seperti preset rujukan ONU."""
    from app.core.profile_name import clean_profile_name

    stranded = set()
    for preset in candidates:
        if preset.splitter_id is not None\
                and splitter_olts.get(preset.splitter_id) == olt_id:
            stranded.add(preset.id)
            continue
        hit = False
        for field, direction in (("download_profile", "download"),
                                 ("upload_profile", "upload")):
            name = getattr(preset, field)
            if not name:
                continue
            wanted = ascii_lower(clean_profile_name(name) or name)
            matches = [p for p in profiles
                       if p.direction == direction and p.is_active
                       and ascii_lower(clean_profile_name(p.name) or p.name)
                       == wanted]
            if any(p.olt_id == olt_id for p in matches) and not any(
                    p.olt_id is None or p.olt_id in post_scope_olt_ids
                    for p in matches):
                hit = True
        if preset.vlan is not None:
            matches = [v for v in vlans
                       if v.vlan_id == preset.vlan and v.is_active
                       and v.type != "management"]
            if any(v.olt_id == olt_id for v in matches) and not any(
                    v.olt_id is None or v.olt_id in post_scope_olt_ids
                    for v in matches):
                hit = True
        if hit:
            stranded.add(preset.id)
    return stranded


async def _set_access(db: AsyncSession, olt: Olt, user_ids: list[int], user: User) -> list[int]:
    """Daftar akses tambahan dikirim utuh. Pemilik utama tidak perlu baris sendiri.

    Hanya Superadmin yang boleh membagi OLT, sealasan dengan pindah pemilik (PRD 3.7
    aturan “Pindah pemilik OLT: Superadmin”); Admin tidak bisa memperluas akses sendiri.
    """
    wanted = await _access_wanted(db, olt.owner_id, user_ids, user)
    await olt_repo.set_access(db, olt.id, wanted)
    return wanted

async def set_user_access(db: AsyncSession, user_id: int, olt_ids: list[int],
                          actor: User) -> list[int]:
    """Arah balik `_set_access`: satu user, daftar OLT yang dikelolanya (User Management).

    Aturan persis sama — hanya Superadmin boleh mengatur akses OLT, penerima harus
    Admin/Superadmin aktif, dan OLT yang sudah dimiliki sendiri tidak perlu baris akses.
    """
    if actor.role != SUPERADMIN:
        raise ForbiddenError("Only a Superadmin can manage shared OLT access")
    # Daftar OLT dinilai ketat per item sebelum query pemilik
    # (putaran 124, pasangan _access_wanted): item bool/teks/
    # raksasa sebelumnya masuk klausa IN active_owners apa adanya
    # (galat tipe bigint 500) atau menyamar OLT 1 lewat kesetaraan
    # hash pada cek `olt_id not in owners`, lalu wanted berisi
    # bool yang ditolak skema respons sebagai 500. Id sah
    # diteruskan kanonis sebagai int.
    if not isinstance(olt_ids, (list, tuple)):
        raise ValidationAppError("OLT access list must be a list")
    if len(olt_ids) > 200:
        raise ValidationAppError("OLT access list must have at most 200 entries")
    olt_ids = [payload_id(oid, "olt_id") for oid in olt_ids]
    target = await _manager(db, user_id)
    # Keberadaan + pemilik semua OLT dalam satu query ramping
    # (putaran 102 E): loop get_active lama menarik entitas Olt
    # penuh per id, sampai 200 round trip per pengaturan akses.
    # Penilaian tetap dalam urutan masukan terdedup, jadi 404
    # pertama dan pengecualian OLT milik target sendiri sama
    # persis seperti loop lama.
    owners = await olt_repo.active_owners(db, list(dict.fromkeys(olt_ids)))
    wanted = []
    for olt_id in dict.fromkeys(olt_ids):
        if olt_id not in owners:
            raise NotFoundError(f"OLT {olt_id} not found")
        if owners[olt_id] != target.id:
            wanted.append(olt_id)
    # Respons kanonis terurut olt_id seperti GET (putaran 328
    # F328-12): PUT [2,1] sebelumnya menjawab [2,1] sedangkan
    # GET sesudahnya [1,2], jadi respons penggantian penuh
    # bergantung urutan masukan. Penilaian 404 di atas tetap
    # urutan masukan; yang dikanonikkan hanya himpunan akhir
    # (respons, log, dan perbandingan himpunan sama).
    wanted.sort()
    current = await olt_repo.access_olt_ids(db, target.id)
    if set(wanted) == set(current):
        # Aktor disegarkan sesudah rollback (putaran 21, pola putaran
        # 19): rollback mengedaluarsakan semua objek sesi, dan
        # pemanggil yang membaca aktor sesudahnya memicu lazy-load
        # sinkron yang gagal di sesi async.
        await db.rollback()
        await _refresh_actor(db, actor)
        return wanted
    # Kunci baris OLT terdampak FOR UPDATE sebelum menulis
    # akses (putaran 298): jalur ini mengubah keanggotaan
    # scope tanpa menyentuh baris OLT, jadi cek scope tulis
    # master yang menahan FOR SHARE baris OLT tidak
    # terserialisasi terhadap pencabutan akses dari sini.
    await olt_repo.lock_olt_ids(db, set(current) | set(wanted))
    await olt_repo.set_user_access(db, target.id, wanted)
    await log_activity(db, action="olt.set_user_access", entity_type="user",
                       entity_id=str(target.id), success=True, user_id=actor.id,
                       after={"olt_ids": wanted})
    await db.commit()
    return wanted

def _apply(olt: Olt, values: dict) -> None:
    for field, value in values.items():
        if field in SECRET_FIELDS:
            setattr(olt, SECRET_FIELDS[field], encrypt_secret(value) if value else None)
        elif field == "host":
            olt.host = str(value)
        else:
            setattr(olt, field, value)

async def _refresh_actor(db: AsyncSession, user: User) -> None:
    """Segarkan aktor sesudah rollback jalur no-op (putaran 21).

    Rollback mengedaluarsakan objek yang persisten di sesi ini,
    termasuk aktor yang dibaca cek scope panggilan berikutnya.
    Aktor lepas dari sesi lain (mis. objek seed tes) tidak ikut
    kedaluwarsa dan refresh() padanya justru meledak
    InvalidRequestError, jadi hanya aktor persisten sesi ini yang
    disegarkan."""
    from sqlalchemy import inspect as sa_inspect

    state = sa_inspect(user)
    if state.persistent and state.session is db.sync_session:
        await db.refresh(user)


async def _flush(db: AsyncSession) -> None:
    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        if is_unique_violation(exc):
            raise ConflictError("An OLT with this host and CLI port already exists") from exc
        raise

async def _commit(db: AsyncSession, olt: Olt) -> Olt:
    try:
        await db.commit()
    except IntegrityError as exc:
        # Balapan duplikat host/port yang lolos _flush (dua request
        # bersamaan) baru meledak di commit; tanpa ini hasilnya 500,
        # bukan 409 seperti jalur flush. SQLSTATE lain tetap galat server.
        await db.rollback()
        if is_unique_violation(exc):
            raise ConflictError("An OLT with this host and CLI port already exists") from exc
        raise
    await db.refresh(olt)
    return olt

def _validate_olt_conn_values(values: dict, *, create: bool) -> None:
    """Gerbang terakhir service untuk field koneksi OLT (putaran 115).

    Skema router membatasi semuanya, tetapi pemanggil non-router
    (objek dimutasi/model_construct) sebelumnya bisa menyimpan
    secret kosong menjadi IntegrityError NOT NULL 500, host bukan
    IPv4 menjadi DataError mentah, dan port/max_onu di luar
    rentang apa adanya. Nilai dinormalisasi di tempat (host
    kanonis, community ter-strip) seperti validator skema."""
    from app.core.payload_int import payload_int

    for field, max_len in (("name", 100), ("model", 50),
                           ("cli_username", 100)):
        if field in values:
            value = values[field]
            if not isinstance(value, str) or not value.strip()\
                    or len(value.strip()) > max_len or any(
                        ord(c) < 32 or ord(c) == 127 for c in value):
                raise ValidationAppError(
                    f"{field} must be text of 1-{max_len} characters without "
                    "control characters")
            # Username CLI adalah token tanpa spasi (putaran 175,
            # cermin validator skema): spasi tengah tersimpan lalu
            # setiap login CLI gagal menyesatkan.
            if field == "cli_username" and any(
                    c.isspace() for c in value.strip()):
                raise ValidationAppError(
                    "cli_username must not contain spaces")
            values[field] = value.strip()
    if "host" in values:
        # Host wajib unicast yang sah (putaran 175): 0.0.0.0/
        # multicast/reserved bukan perangkat, dan probe ke
        # 0.0.0.0 menyambung ke localhost server sendiri. Satu
        # definisi core.ipv4 dengan validator skema.
        from app.core.ipv4 import StaticIpv4Error, normalize_ipv4

        try:
            values["host"] = normalize_ipv4(
                str(values["host"]), "OLT host")
        except StaticIpv4Error as exc:
            raise ValidationAppError(str(exc)) from exc
    if "cli_protocol" in values and values["cli_protocol"] not in ("ssh", "telnet"):
        raise ValidationAppError("CLI protocol must be ssh or telnet")
    if "snmp_version" in values and values["snmp_version"] not in ("1", "2c"):
        raise ValidationAppError("SNMP version must be 1 or 2c")
    for field, hi in (("cli_port", 65535), ("snmp_port", 65535),
                      ("max_onu_per_port", 256)):
        if field in values:
            # None eksplisit sebelumnya lolos guard lalu setattr
            # None menjadi IntegrityError NOT NULL mentah pada
            # update (putaran 139); kolomnya tidak nullable.
            values[field] = payload_int(values[field], field, 1, hi)
    for field in ("cli_password", "snmp_community"):
        if create or values.get(field):
            value = values.get(field)
            if not isinstance(value, str) or not value.strip():
                raise ValidationAppError(f"{field} is required")
            if field == "snmp_community":
                if len(value.strip()) > 255 or any(
                        ord(c) < 32 or ord(c) == 127 for c in value):
                    raise ValidationAppError(
                        "snmp_community must be at most 255 characters without control characters")
                values[field] = value.strip()
            elif len(value) > 1024 or any(
                    ord(c) < 32 or ord(c) == 127 for c in value):
                # Kata sandi CLI ber-newline tidak pernah cocok
                # apa adanya di prompt login per baris, dan baris
                # sesudahnya berpeluang terkirim terpisah pada
                # sesi telnet (putaran 288). Spasi tetap sah dan
                # nilai tidak di-strip.
                raise ValidationAppError(
                    "cli_password must be at most 1024 characters "
                    "without control characters")
    for field in ("cli_enable_password", "snmp_community_rw"):
        if values.get(field) is not None:
            if not isinstance(values[field], str):
                raise ValidationAppError(f"{field} must be text")
            if field == "snmp_community_rw":
                if len(values[field].strip()) > 255 or any(
                        ord(c) < 32 or ord(c) == 127
                        for c in values[field]):
                    raise ValidationAppError(
                        "snmp_community_rw must be at most 255 characters without control characters")
                values[field] = values[field].strip()
            elif len(values[field]) > 1024 or any(
                    ord(c) < 32 or ord(c) == 127
                    for c in values[field]):
                raise ValidationAppError(
                    "cli_enable_password must be at most 1024 characters "
                    "without control characters")
    if "location" in values and values["location"] is not None:
        # Gerbang kontrol yang sama dengan lokasi splitter
        # (306 A3): bentuk lama hanya menolak NUL dan
        # menjawabnya dengan pesan panjang yang salah,
        # sedangkan kontrol lain (newline, \x01) tersimpan.
        if not isinstance(values["location"], str):
            raise ValidationAppError("OLT location must be text")
        if len(values["location"]) > 255 or any(
                ord(c) < 32 or ord(c) == 127
                for c in values["location"]):
            raise ValidationAppError(
                "OLT location must be at most 255 characters "
                "without control characters")
        # Kanonis seperti location splitter dan teks opsional
        # lain (clean_optional_text): spasi tepi bukan bagian
        # lokasi dan spasi-saja berarti tidak ada lokasi, bukan
        # nilai ketiga yang tampil kosong tetapi non-null dan
        # memicu log perubahan palsu pada PATCH berikutnya
        # (putaran 496).
        values["location"] = values["location"].strip() or None
    if "is_active" in values and not isinstance(values["is_active"], bool):
        raise ValidationAppError("is_active must be true or false")
    if "vendor" in values:
        # Vendor asing sebelumnya jatuh ke registry driver dan
        # dijawab 501 seolah sintaks belum terbukti, padahal skema
        # router menolaknya 422; cdata tetap 501 lewat registry.
        # Bentuk kanonis huruf kecil seperti pola skema.
        vendor = values["vendor"]
        if not isinstance(vendor, str)\
                or vendor.strip().lower() not in ("zte", "cdata"):
            raise ValidationAppError("OLT vendor must be zte or cdata")
        values["vendor"] = vendor.strip().lower()


async def create_olt(db: AsyncSession, body: OltCreate, user: User) -> Olt:
    # Gerbang peran service cermin router admin (putaran 115):
    # role user dalam scope sebelumnya bisa menulis OLT lewat
    # service langsung.
    require_manager(user)
    # Vendor/model tanpa driver (mis. cdata, Phase 2) ditolak 501 di sini,
    # bukan diterima lalu rantai onboarding dan job berkala-nya gagal 501
    # selamanya: OLT seperti itu tidak bisa dipakai sama sekali, dan
    # kegagalan berulangnya hanya mengotori antrean + log. Registry adalah
    # satu sumber kebenaran kombinasi yang didukung (DRY).
    from app.drivers.registry import canonical_model, get_driver_class

    if not isinstance(body.vendor, str) or not body.vendor.strip():
        raise ValidationAppError("OLT vendor is required")
    values = body.model_dump(exclude={"owner_id", "access_user_ids"})
    _validate_olt_conn_values(values, create=True)
    # Model disimpan kanonis ("ZXA10 C300" -> "C300") supaya label,
    # registry, dan driver selalu menyebut bentuk yang sama.
    # Vendor yang dinilai adalah bentuk kanonis hasil gerbang di
    # atas, bukan body.vendor mentah (putaran 181): pemanggil
    # non-router dengan vendor "ZTE" sebelumnya dijawab 501
    # seolah modelnya tidak didukung, padahal gerbang yang sama
    # baru saja menerima vendor itu sebagai "zte".
    values["model"] = canonical_model(values["vendor"], values["model"])
    get_driver_class(values["vendor"], values["model"])
    olt = Olt(owner_id=await _owner_id(db, body.owner_id, user))
    _apply(olt, values)
    # Jumlah port PON hasil scan aplikasi, bukan isian: mulai 0,
    # rantai onboarding memindai port dan menulis hitungannya.
    olt.pon_port_count = 0
    db.add(olt)
    await _flush(db)
    if body.access_user_ids:
        await _set_access(db, olt, body.access_user_ids, user)
    await _flush(db)
    await log_activity(db, action="olt.create", entity_type="olt", entity_id=str(olt.id),
                       success=True, user_id=user.id, olt_id=olt.id)
    # Tanpa klik apa pun: rantai sinkron penuh diantre sendiri (olt_onboarding.STAGES).
    await olt_onboarding.start_chain(db, olt.id, trigger="create", created_by=user.id)
    return await _commit(db, olt)

def _preset_splitter_after_transfer(splitter_id, splitter_row, *,
                                    olt_id: int, remapped_ids: set,
                                    zone_remap: dict,
                                    preset_zone_id,
                                    splitter_targets: dict | None = None
                                    ) -> int | None:
    """Splitter yang boleh dipertahankan preset sesudah transfer.

    Splitter preset dipertahankan hanya bila sesudah transfer ia
    terlihat pemilik baru dan konsisten dengan zone preset
    (pasangan yang dituntut validasi preset: splitter berada di
    zone preset). Splitter bersama yang digandakan/dipakai ulang
    (splitter_targets: id lama -> (id target, zone target))
    diganti targetnya selama zone target konsisten. Splitter
    hilang atau milik OLT lain tanpa target dilepas, sama seperti
    perilaku lama. Splitter yang zone-nya ikut remap berakhir di
    zone hasil remap; splitter lain tetap di zone-nya, jadi ia
    hanya sah bila zone itu berpindah pemilik dengan id sama
    atau zone preset hasil remap memang zone itu. Preset tanpa
    zone: splitter harus terlihat pemilik baru, yaitu zone-nya
    ikut berpindah/remap."""
    if splitter_id is None or splitter_row is None:
        return None
    if splitter_targets and splitter_id in splitter_targets:
        target_id, target_zone = splitter_targets[splitter_id]
        if preset_zone_id is not None:
            new_zone = zone_remap.get(preset_zone_id, preset_zone_id)
            return target_id if target_zone == new_zone else None
        return target_id
    sp_olt, sp_zone = splitter_row
    if sp_olt is not None and sp_olt != olt_id:
        return None
    if sp_zone is None:
        return splitter_id
    zone_after = zone_remap.get(sp_zone, sp_zone)\
        if splitter_id in remapped_ids else sp_zone
    if preset_zone_id is not None:
        new_zone = zone_remap.get(preset_zone_id, preset_zone_id)
        return splitter_id if zone_after == new_zone else None
    if splitter_id in remapped_ids:
        return splitter_id
    if sp_zone in zone_remap and zone_remap[sp_zone] == sp_zone:
        return splitter_id
    return None


async def _clone_shared_splitters(db: AsyncSession, splitters: dict,
                                  shared_ids: set, zone_remap: dict,
                                  olt_id: int) -> dict[int, tuple[int, int | None]]:
    """Gandakan splitter bersama transfer ke pemilik baru.

    Mengembalikan peta id lama -> (id target, zone target).
    Splitter seidentitas yang sudah ada di pemilik baru dipakai
    ulang (manual: zone+nama ternormalisasi; berkode: OLT+code+
    nama, cermin dua indeks unik splitter) supaya clone tidak
    menabrak indeks uniknya. PON hanya dipertahankan bila PON
    itu milik OLT yang ditransfer; parent mengikuti target
    parent-nya bila parent ikut transfer, dipertahankan bila
    parent terlihat pemilik baru sesudah transfer, selain itu
    dilepas."""
    from sqlalchemy import or_, select

    from app.models.olt import PonPort
    from app.models.splitter import Splitter

    shared = [splitters[sid] for sid in shared_ids]
    target_zones = {zone_remap.get(s.zone_id, s.zone_id)
                    for s in shared if s.zone_id}

    async def _read_candidates():
        # Kolom identitas + kapasitas saja (putaran 596):
        # kandidat dinilai name/code/zone_id/olt_id dan target
        # pakai-ulang dibaca capacity/name/zone_id; segarkan
        # populate_existing sesudah kunci tetap entitas penuh.
        return list((await db.execute(
            select(Splitter).options(load_only(
                Splitter.id, Splitter.name, Splitter.code,
                Splitter.zone_id, Splitter.olt_id,
                Splitter.capacity)).where(or_(
                Splitter.zone_id.in_(target_zones or {0}),
                Splitter.olt_id == olt_id)))).scalars())

    # Kunci baris splitter sumber DAN kandidat target pakai-ulang
    # sebelum membaca port/kapasitas (putaran 214): authorize dan
    # edit info mengambil kunci FOR UPDATE yang sama pada baris
    # splitter sebelum cek port/kapasitasnya, jadi tanpa kunci di
    # sini ONU baru bisa masuk ke target di antara _check_reuse_fit
    # dan pengalihan massal pemanggil — kapasitas terlampaui
    # diam-diam (port bebas/port kosong) atau remap menabrak
    # uq_onu_splitter_port dengan pesan generik. Urutan id menaik
    # satu query supaya dua transfer bersamaan tidak saling
    # menunggu melingkar. Kandidat dibaca ulang sesudah kunci:
    # splitter seidentitas yang ter-commit transaksi lain di
    # antara bacaan pertama dan kunci harus ikut terkunci dan
    # terlihat sebagai target pakai-ulang, bukan ditabrak clone.
    locked_ids: set[int] = set()

    async def _lock_splitters(ids) -> None:
        fresh = sorted(set(ids) - locked_ids)
        if not fresh:
            return
        await db.execute(select(Splitter.id).where(
            Splitter.id.in_(fresh)).order_by(Splitter.id)
            .with_for_update())
        locked_ids.update(fresh)

    existing = await _read_candidates()
    await _lock_splitters(
        list(shared_ids) + [row.id for row in existing])
    existing = await _read_candidates()
    await _lock_splitters([row.id for row in existing])
    # Nilai kapasitas/nama target dinilai dari baris terkunci:
    # segarkan objek kandidat dan sumber dari DB supaya nilai
    # yang diubah transaksi lain sebelum kunci tidak basi.
    await db.execute(select(Splitter).where(
        Splitter.id.in_(locked_ids or {0}))
        .execution_options(populate_existing=True))
    manual_map: dict[tuple[int, str], Splitter] = {}
    coded_map: dict[tuple[int, str, str], Splitter] = {}
    # Ember tanpa zone dan tanpa code (putaran 290): identitasnya
    # (olt, nama ternormalisasi) cermin indeks uq_splitter_nz_name;
    # tanpa peta ini clone splitter auto-provision menabrak
    # indeks itu dan transfer gagal 409 selamanya.
    nz_map: dict[tuple[int | None, str], Splitter] = {}
    for row in existing:
        if row.id in shared_ids:
            continue
        if row.code is None and row.zone_id is not None:
            manual_map[(row.zone_id, _splitter_name_key(row.name))] = row
        elif row.code is None and row.zone_id is None:
            nz_map[(row.olt_id, _splitter_name_key(row.name))] = row
        elif row.code is not None and row.olt_id is not None:
            coded_map[(row.olt_id, row.code,
                       _splitter_name_key(row.name))] = row
    pon_olt: dict[int, int] = {}
    pon_ids = {s.pon_port_id for s in shared if s.pon_port_id}
    if pon_ids:
        pon_olt = {pid: p_olt for pid, p_olt in await db.execute(
            select(PonPort.id, PonPort.olt_id).where(
                PonPort.id.in_(pon_ids)))}
    parent_zone: dict[int, int | None] = {}
    parent_ids = {s.parent_id for s in shared
                  if s.parent_id and s.parent_id not in splitters}
    if parent_ids:
        parent_zone = {pid: zid for pid, zid in await db.execute(
            select(Splitter.id, Splitter.zone_id).where(
                Splitter.id.in_(parent_ids)))}

    # Kesesuaian pakai-ulang (putaran 178): pengalihan massal di
    # pemanggil mempertahankan splitter_port, jadi target yang
    # portnya sudah terpakai dulu membuat transfer gagal 409
    # generik dari indeks unik, dan target berkapasitas lebih
    # kecil menerima ONU di atas kapasitasnya diam-diam. Nilai
    # muatnya di sini dan tolak dengan sebab eksplisit; clone
    # seidentitas tidak bisa dibuat sebagai jalan keluar karena
    # menabrak indeks unik yang sama.
    from app.models.onu import Onu

    moving_ports: dict[int, list[int | None]] = {}
    for sid, port in await db.execute(select(
            Onu.splitter_id, Onu.splitter_port).where(
                Onu.splitter_id.in_(shared_ids or {0}),
                Onu.olt_id == olt_id, Onu.deleted_at.is_(None))):
        moving_ports.setdefault(sid, []).append(port)
    target_state: dict[int, tuple[set[int], int]] = {}

    clone_alloc: dict[int, list[int | None]] = {}

    async def _check_reuse_fit(sp, target) -> None:
        moving = moving_ports.get(sp.id, [])
        if not moving:
            return
        if target.id is None:
            # Clone transfer ini yang belum di-flush: isinya
            # hanya alokasi sumber-sumber sebelumnya.
            prior = clone_alloc.get(id(target), [])
            used_ports = {p for p in prior if p is not None}
            used_count = len(prior)
        else:
            if target.id not in target_state:
                rows = list(await db.execute(
                    select(Onu.splitter_port).where(
                        Onu.splitter_id == target.id,
                        Onu.deleted_at.is_(None))))
                target_state[target.id] = (
                    {p for (p,) in rows if p is not None}, len(rows))
            used_ports, used_count = target_state[target.id]
        for port in moving:
            if port is None:
                continue
            if target.capacity is not None and port > target.capacity:
                raise ConflictError(
                    f"Transfer rejected: ONU on port {port} of splitter "
                    f"{sp.name} exceeds destination splitter capacity "
                    f"{target.capacity}")
            if port in used_ports:
                raise ConflictError(
                    f"Transfer rejected: port {port} of destination splitter "
                    f"{sp.name} is already used by another ONU")
        if target.capacity is not None\
                and used_count + len(moving) > target.capacity:
            raise ConflictError(
                f"Transfer rejected: destination splitter {sp.name} "
                f"with capacity {target.capacity} cannot hold "
                f"{used_count} existing ONUs + {len(moving)} moving ONUs")
        used_ports.update(p for p in moving if p is not None)
        if target.id is None:
            clone_alloc[id(target)] = [
                *clone_alloc.get(id(target), []), *moving]
        else:
            target_state[target.id] = (
                used_ports, used_count + len(moving))

    targets: dict[int, tuple[int, int | None]] = {}
    clones: dict[int, Splitter] = {}
    for sp in shared:
        target_zone = zone_remap.get(sp.zone_id, sp.zone_id)\
            if sp.zone_id else None
        clone_olt = sp.olt_id if sp.olt_id == olt_id else None
        # Identitas clone sama persis dengan sumber (putaran
        # 292): coded ber-olt_id OLT ini, nz berjangkar OLT
        # ini/global, dan manual yang zonanya sudah milik
        # pemilik baru membuat clone menabrak indeks uniknya
        # sendiri karena sumber dikecualikan dari peta
        # pakai-ulang — satu-satunya baris seidentitas adalah
        # sumber itu sendiri, jadi transfer menjawab 409
        # deterministik selamanya. Sumber adalah target
        # pakai-ulang yang benar HANYA bila zone-nya ikut
        # terlihat pemilik baru: zone NULL terlihat lewat
        # scope OLT dan zone yang berpindah pemilik dengan id
        # sama tetap terlihat, tetapi coded berzone lama yang
        # zone-nya digandakan ke pemilik baru (target_zone
        # berbeda) tidak terlihat pemilik baru (owned_splitter
        # menuntut pemilik zone sama) dan ONU berpindah yang
        # zone-nya diremap melanggar invariant zone-splitter
        # pada edit berikutnya (putaran 293). Keadaan itu
        # ditolak eksplisit di cabang same_identity di bawah,
        # bukan dibiarkan menjadi splitter yatim. Cek muat
        # dilewati: ONU berpindah sudah duduk di splitter
        # itu, portnya tidak berubah.
        same_identity = (
            (sp.code is None and target_zone is not None
             and target_zone == sp.zone_id)
            or (sp.code is None and target_zone is None
                and clone_olt == sp.olt_id)
            or (sp.code is not None and clone_olt is not None
                and clone_olt == sp.olt_id))
        reuse = None
        if sp.code is None and target_zone is not None:
            reuse = manual_map.get(
                (target_zone, _splitter_name_key(sp.name)))
        elif sp.code is None and target_zone is None:
            reuse = nz_map.get(
                (clone_olt, _splitter_name_key(sp.name)))
        elif sp.code is not None and clone_olt is not None:
            reuse = coded_map.get(
                (clone_olt, sp.code, _splitter_name_key(sp.name)))
        if reuse is None and same_identity:
            if sp.code is not None and sp.zone_id is not None\
                    and target_zone != sp.zone_id:
                # Coded bersama berzone lama (putaran 293):
                # clone seidentitas mustahil (indeks unik
                # OLT+code+nama tanpa zone), memindah zone
                # sumber merusak rujukan pemilik lama, dan
                # memakai sumber apa adanya meninggalkan ONU
                # berpindah berzone clone menunjuk splitter
                # berzone lama yang tidak terlihat pemilik
                # baru. Tolak eksplisit: sesudah kaitan
                # bersama dilepas (ONU OLT lain, preset tidak
                # berpindah, atau anak di luar transfer),
                # splitter mengikuti remap zone seperti biasa.
                raise ConflictError(
                    f"Transfer rejected: coded splitter {sp.name} "
                    "is still shared with the previous owner "
                    "through its zone; detach the shared ONU, "
                    "preset, or child splitter links first, "
                    "then transfer again")
            # Tidak ada baris seidentitas lain: sumber sendiri
            # targetnya (baris seidentitas pemilik baru tetap
            # menang lewat peta di atas bila ada).
            targets[sp.id] = (sp.id, sp.zone_id)
            continue
        if reuse is not None:
            await _check_reuse_fit(sp, reuse)
            targets[sp.id] = (reuse.id, reuse.zone_id)
            continue
        clone = Splitter(
            parent_id=None, olt_id=clone_olt,
            pon_port_id=sp.pon_port_id
            if pon_olt.get(sp.pon_port_id) == olt_id else None,
            zone_id=target_zone, name=sp.name, code=sp.code,
            type=sp.type, ratio=sp.ratio, capacity=sp.capacity,
            location=sp.location, latitude=sp.latitude,
            longitude=sp.longitude,
            insertion_loss_db=sp.insertion_loss_db, notes=sp.notes)
        db.add(clone)
        clones[sp.id] = clone
        clone_alloc[id(clone)] = list(moving_ports.get(sp.id, []))
        # Salinan berikutnya seidentitas memakai ulang salinan ini.
        if sp.code is None and target_zone is not None:
            manual_map[(target_zone, _splitter_name_key(sp.name))] = clone
        elif sp.code is None and target_zone is None:
            nz_map[(clone_olt, _splitter_name_key(sp.name))] = clone
        elif sp.code is not None and clone_olt is not None:
            coded_map[(clone_olt, sp.code,
                       _splitter_name_key(sp.name))] = clone
    if clones:
        try:
            await db.flush()
        except IntegrityError as exc:
            # Splitter seidentitas yang dibuat transaksi lain dan
            # belum ter-commit saat kandidat dibaca tidak terlihat
            # kunci di atas; clone-nya baru menabrak indeks unik
            # splitter di flush ini. Itu konflik balapan yang bisa
            # dicoba lagi (percobaan berikutnya memakai ulang
            # baris itu), bukan galat server dan bukan pesan
            # generik handler global.
            await db.rollback()
            if is_unique_violation(exc):
                raise ConflictError(
                    "Transfer rejected: a splitter with the same identity was "
                    "just created at the same time under the destination owner; "
                    "try the transfer again") from exc
            raise
        for old_id, clone in clones.items():
            targets[old_id] = (clone.id, clone.zone_id)
    for old_id, clone in clones.items():
        parent_id = splitters[old_id].parent_id
        if parent_id is None:
            continue
        if parent_id in targets:
            clone.parent_id = targets[parent_id][0]
        elif parent_id in splitters:
            clone.parent_id = parent_id
        else:
            zone = parent_zone.get(parent_id)
            if zone is not None and zone_remap.get(zone, zone) == zone\
                    and zone in zone_remap:
                clone.parent_id = parent_id
    return targets


async def _transfer_masters(db: AsyncSession, olt_id: int, old_owner: int,
                            new_owner: int, *,
                            old_owner_retains_access: bool = False) -> dict:
    """Pindahkan master per-pemilik (zone, preset) mengikuti transfer OLT.

    Zone dan preset dimiliki Admin, sedangkan ONU menautkannya. Tanpa
    pemindahan ini, pemilik baru tidak melihat zone/preset yang dipakai
    ONU OLT-nya (dropdown kosong, sinkron membuat duplikat nama di bawah
    pemilik baru sementara tautan lama tetap ke master pemilik lama).
    Master yang hanya dipakai OLT ini berpindah pemilik; master yang
    masih dipakai OLT lain digandakan di bawah pemilik baru dan hanya
    tautan OLT ini yang dialihkan. Nama yang sudah ada di pemilik baru
    dipakai ulang, tidak digandakan.
    """
    from sqlalchemy import case, func, or_, select, update

    from app.models.onu import Onu
    from app.models.onu_preset import OnuPreset
    from app.models.splitter import Splitter
    from app.models.zone import Zone

    if old_owner == new_owner:
        return {}
    # Seluruh pembacaan dibatch (putaran 96): bentuk lama menembak
    # tiga pemindaian kolom ONU, satu probe shared per preset,
    # sampai empat query per zona, dan satu lookup + update per
    # preset, jadi transfer OLT berzona/preset banyak membayar
    # ratusan round trip. Bentuk ini konstan: himpunan id dari satu
    # query tuple DISTINCT, shared dari tiga query DISTINCT,
    # master pemilik baru dari dua query peta nama (zone berkunci
    # normalize_master_name, preset lower(name)), dan penulisan ulang tautan lewat
    # UPDATE CASE tunggal. Keputusan per zona/preset (pakai ulang,
    # pindah, gandakan) dinilai dari peta yang sama dan peta itu
    # diperbarui saat zona/preset berpindah atau tergandakan,
    # persis seperti lookup DB lama menemukan baris yang baru
    # berpindah/tergandakan untuk nama yang sama berikutnya.
    id_rows = (await db.execute(
        select(Onu.zone_id, Onu.preset_id, Onu.splitter_id).distinct()
        .where(Onu.olt_id == olt_id, Onu.deleted_at.is_(None),
               or_(Onu.zone_id.is_not(None), Onu.preset_id.is_not(None),
                   Onu.splitter_id.is_not(None))))).all()
    onu_zone_ids = {z for z, _p, _s in id_rows if z is not None}
    preset_ids = {p for _z, p, _s in id_rows if p is not None}
    splitter_ids = {s for _z, _p, s in id_rows if s is not None}
    presets = {p.id: p for p in (await db.execute(
        select(OnuPreset).where(OnuPreset.id.in_(preset_ids)))).scalars()}\
        if preset_ids else {}
    # Preset pemilik lama yang tidak dirujuk ONU OLT ini tetapi
    # terikat OLT ini lewat splitter/profile/VLAN ikut semesta
    # transfer (putaran 226): tanpa ini transfer mendamparkannya
    # di pemilik lama yang kehilangan scope atas OLT itu.
    # Pemilik lama yang akses eksplisitnya dipertahankan pada
    # PATCH yang sama, dan Superadmin yang scope-nya seluruh
    # armada, tidak kehilangan rujukan apa pun.
    stranded_preset_ids: set[int] = set()
    if not old_owner_retains_access:
        # Hanya role pemilik lama yang dinilai (putaran 593):
        # satu kolom, bukan entitas penuh ber-password_hash.
        # Role NOT NULL, jadi None persis berarti baris hilang,
        # paritas pemeriksaan old_user is not None bentuk lama.
        old_role = await db.scalar(
            select(User.role).where(User.id == old_owner))
        if old_role is not None and old_role != SUPERADMIN:
            candidates = [p for p in (await db.execute(
                select(OnuPreset).where(
                    OnuPreset.owner_id == old_owner))).scalars()
                if p.id not in presets]
            if candidates:
                from app.models.speed_profile import SpeedProfile
                from app.models.vlan import Vlan

                post_scope = set(await db.scalars(
                    select(Olt.id).where(
                        Olt.deleted_at.is_(None), Olt.id != olt_id,
                        or_(Olt.owner_id == old_owner,
                            Olt.id.in_(select(OltAccess.olt_id).where(
                                OltAccess.user_id == old_owner))))))
                splitter_ids_needed = {
                    p.splitter_id for p in candidates
                    if p.splitter_id is not None}
                splitter_olts = {sid: s_olt for sid, s_olt in
                                 await db.execute(
                                     select(Splitter.id, Splitter.olt_id)
                                     .where(Splitter.id.in_(
                                         splitter_ids_needed)))}\
                    if splitter_ids_needed else {}
                profiles = list((await db.execute(select(
                    SpeedProfile.name, SpeedProfile.direction,
                    SpeedProfile.olt_id, SpeedProfile.is_active))).all())
                vlans = list((await db.execute(select(
                    Vlan.vlan_id, Vlan.type, Vlan.olt_id,
                    Vlan.is_active))).all())
                stranded_preset_ids = _transfer_stranded_preset_ids(
                    candidates, olt_id=olt_id,
                    splitter_olts=splitter_olts, profiles=profiles,
                    vlans=vlans, post_scope_olt_ids=post_scope)
                for p in candidates:
                    if p.id in stranded_preset_ids:
                        presets[p.id] = p
                        preset_ids.add(p.id)
    # Semesta splitter transfer: terikat OLT ini, terikat ONU OLT
    # ini, atau dirujuk preset yang ikut dinilai. Splitter preset
    # ikut dinilai sejak awal (bukan hanya olt_id-nya di akhir):
    # zonanya harus masuk himpunan zona transfer, kalau tidak
    # preset tanpa zone_id menyimpan splitter di zone pemilik
    # lama yang tidak terlihat pemilik baru.
    preset_splitter_ids = {p.splitter_id for p in presets.values()
                           if p.splitter_id is not None}
    # id/olt_id/zone_id saja (putaran 596): bacaan awal hanya
    # menentukan semesta kunci + zone; sesudah kunci baris
    # dibaca ulang populate_existing entitas penuh di bawah.
    splitters = {s.id: s for s in (await db.execute(
        select(Splitter).options(load_only(
            Splitter.id, Splitter.olt_id, Splitter.zone_id)).where(or_(
            Splitter.olt_id == olt_id,
            Splitter.id.in_(splitter_ids or {0}),
            Splitter.id.in_(preset_splitter_ids or {0}))))).scalars()}
    preset_splitters = {sid: (splitters[sid].olt_id,
                              splitters[sid].zone_id)
                        for sid in preset_splitter_ids
                        if sid in splitters}
    zone_ids = set(onu_zone_ids)
    zone_ids |= {p.zone_id for p in presets.values() if p.zone_id}
    zone_ids |= {s.zone_id for s in splitters.values() if s.zone_id}

    # Kunci baris master semesta transfer SEBELUM probe shared
    # (putaran 294 B294-1): bentuk lama menghitung himpunan
    # shared dari potret tanpa kunci, jadi penempelan asing
    # (authorize/edit info/preset zone-saja di OLT lain) yang
    # commit di antara probe dan commit transfer tidak terlihat
    # probe — master yang sebenarnya shared diperlakukan tidak
    # shared, zone/preset berpindah pemilik sementara rujukan
    # tenant lama menempel padanya. Urutan kunci splitter ->
    # preset -> zone, terurut id per tabel, sama dengan urutan
    # jalur penempelan (splitter dulu, lalu zone/preset), jadi
    # tidak ada siklus deadlock. Sesudah kunci, entitas dibaca
    # ulang (populate_existing) dan zone_ids dihitung ulang
    # dari keadaan terkunci sebelum zone dikunci; probe shared
    # di bawah lalu menilai keadaan yang tidak bisa berubah
    # sampai commit transfer. Baris ONU OLT ini sendiri sudah
    # terserialisasi kunci baris OLT pemanggil.
    if splitters:
        await db.execute(select(Splitter.id).where(
            Splitter.id.in_(sorted(splitters))
        ).order_by(Splitter.id).with_for_update())
        splitters = {s.id: s for s in (await db.execute(
            select(Splitter).where(Splitter.id.in_(sorted(splitters)))
            .execution_options(populate_existing=True))).scalars()}
        preset_splitters = {sid: (splitters[sid].olt_id,
                                  splitters[sid].zone_id)
                            for sid in preset_splitter_ids
                            if sid in splitters}
    if presets:
        await db.execute(select(OnuPreset.id).where(
            OnuPreset.id.in_(sorted(presets))
        ).order_by(OnuPreset.id).with_for_update())
        presets = {p.id: p for p in (await db.execute(
            select(OnuPreset).where(OnuPreset.id.in_(sorted(presets)))
            .execution_options(populate_existing=True))).scalars()}
        preset_ids = set(presets)
    zone_ids = set(onu_zone_ids)
    zone_ids |= {p.zone_id for p in presets.values() if p.zone_id}
    zone_ids |= {s.zone_id for s in splitters.values() if s.zone_id}
    if zone_ids:
        await db.execute(select(Zone.id).where(
            Zone.id.in_(sorted(zone_ids))
        ).order_by(Zone.id).with_for_update())

    shared_preset_ids: set[int] = set()
    if preset_ids:
        shared_preset_ids = {pid for (pid,) in await db.execute(
            select(Onu.preset_id).distinct().where(
                Onu.preset_id.in_(preset_ids), Onu.olt_id != olt_id,
                Onu.deleted_at.is_(None)))}
    moving_presets = {pid for pid, p in presets.items()
                      if p.owner_id == old_owner
                      and pid not in shared_preset_ids}

    # Splitter bersama: masih dirujuk ONU OLT lain, preset yang
    # tidak ikut berpindah, atau splitter anak di luar semesta.
    # Splitter bersama
    # tidak boleh dicuri transfer ini: zonanya diremap ke pemilik
    # baru membuat pemilik lama kehilangan master dan detail
    # splitter pemilik baru menampilkan ONU tenant lama. Ia
    # digandakan/dipakai ulang di bawah; splitter tidak bersama
    # mengikuti remap zone seperti sebelumnya. Satu UNION untuk
    # tiga sumber rujukan supaya anggaran SELECT tetap konstan.
    from sqlalchemy import union as _union

    shared_splitter_ids: set[int] = set()
    foreign_splitter_ids: set[int] = set()
    if splitters:
        universe_ids = set(splitters)
        shared_splitter_ids = {sid for (sid,) in await db.execute(
            _union(
                select(Onu.splitter_id).where(
                    Onu.splitter_id.in_(universe_ids),
                    Onu.olt_id != olt_id, Onu.deleted_at.is_(None)),
                select(OnuPreset.splitter_id).where(
                    OnuPreset.splitter_id.in_(universe_ids),
                    OnuPreset.id.notin_(moving_presets or {0})),
                select(Splitter.parent_id).where(
                    Splitter.parent_id.in_(universe_ids),
                    Splitter.id.notin_(universe_ids)),
            ))}
        # Splitter ber-olt_id OLT lain bukan milik transfer ini:
        # tidak diremap dan tidak digandakan (preset yang
        # menunjuknya sudah jalan buntu sebelum transfer dan
        # tetap dilepas helper preset). Rujukan bersama hanya
        # menilai splitter global dan splitter OLT ini.
        shared_splitter_ids = {
            sid for sid in shared_splitter_ids
            if splitters[sid].olt_id is None
            or splitters[sid].olt_id == olt_id}
        foreign_splitter_ids = {
            sid for sid, s in splitters.items()
            if s.olt_id is not None and s.olt_id != olt_id}
    remapped_splitter_ids = set(splitters) - shared_splitter_ids\
        - foreign_splitter_ids

    # Kolom yang dimutasi/disalin clone saja (putaran 596):
    # owner_id/name berpindah, external_id/koordinat disalin.
    zones = list((await db.execute(
        select(Zone).options(load_only(
            Zone.id, Zone.owner_id, Zone.name, Zone.external_id,
            Zone.latitude, Zone.longitude))
        .where(Zone.id.in_(zone_ids)))).scalars())\
        if zone_ids else []
    existing_zones: dict[str, Zone] = {}
    shared_zone_ids: set[int] = set()
    if zones:
        # Kunci identitas zone satu definisi dengan get_or_create_zone
        # (normalize_master_name: underscore menjadi spasi, spasi
        # dirapatkan, huruf kecil). Kunci lower() lama gagal memakai
        # ulang zone warisan bergaya underscore milik pemilik baru
        # ("Kecamatan_Selogiri" vs "Kecamatan Selogiri") sehingga
        # transfer menggandakan zone yang identitas sinkronnya sama.
        # Urutan id membuat pilihan deterministik bila pemilik baru
        # terlanjur punya dua varian gaya nama yang sama.
        zone_keys = {normalize_master_name(z.name) for z in zones}
        # id/name saja (putaran 596): zone pemilik baru hanya
        # dipetakan per kunci nama dan targetnya dibaca id-nya.
        for zid, zname in await db.execute(
                select(Zone.id, Zone.name).where(
                    Zone.owner_id == new_owner,
                    ascii_lower_sql(func.btrim(func.regexp_replace(
                        Zone.name, r"[_\s]+", " ", "g"))).in_(zone_keys))
                .order_by(Zone.id)):
            existing_zones.setdefault(
                normalize_master_name(zname),
                SimpleNamespace(id=zid, name=zname))
        # Tiga sumber shared lama sebagai tiga himpunan DISTINCT:
        # ONU OLT lain, splitter di luar himpunan OLT ini, preset
        # yang tidak ikut berpindah. Gabungannya adalah OR ketiga
        # probe LIMIT 1 lama per zona.
        shared_zone_ids |= {zid for (zid,) in await db.execute(
            select(Onu.zone_id).distinct().where(
                Onu.zone_id.in_(zone_ids), Onu.olt_id != olt_id,
                Onu.deleted_at.is_(None)))}
        # Splitter yang zonanya ikut remap (semesta tidak bersama)
        # tidak menggandakan zonanya sendiri; splitter bersama
        # tetap tinggal di zone lama sehingga zonanya shared.
        # Ikatan preset tidak berpindah ke splitter bersama sudah
        # tercakup penilaian splitter bersama di atas.
        shared_zone_ids |= {zid for (zid,) in await db.execute(
            select(Splitter.zone_id).distinct().where(
                Splitter.zone_id.in_(zone_ids),
                Splitter.id.notin_(remapped_splitter_ids or {0})))}
        shared_zone_ids |= {zid for (zid,) in await db.execute(
            select(OnuPreset.zone_id).distinct().where(
                OnuPreset.zone_id.in_(zone_ids),
                OnuPreset.id.notin_(moving_presets or {0})))}
    zone_targets: dict[int, Zone] = {}
    zones_moved = zones_cloned = 0
    for zone in zones:
        if zone.owner_id == new_owner:
            zone_targets[zone.id] = zone
            continue
        existing = existing_zones.get(normalize_master_name(zone.name))
        if existing is not None:
            zone_targets[zone.id] = existing
            continue
        # Nama pindah/kloning dikanonikkan ke bentuk display
        # (putaran 316): nama warisan bergaris bawah yang
        # berpindah apa adanya tidak tertangkap indeks unik
        # translate(name, ...) bila create_zone bersamaan membuat bentuk
        # spasinya, sehingga pemilik baru berakhir dengan dua
        # zone beridentitas ternormalisasi sama. Bentuk kanonis
        # membuat balapan itu menabrak indeks unik dan dijawab
        # konflik yang bisa diulang di flush bawah.
        display_name = zone_display_and_key(zone.name)[0] or zone.name
        if zone.id not in shared_zone_ids and zone.owner_id == old_owner:
            zone.owner_id = new_owner
            zone.name = display_name
            zone_targets[zone.id] = zone
            existing_zones[normalize_master_name(zone.name)] = zone
            zones_moved += 1
        else:
            clone = Zone(owner_id=new_owner, name=display_name,
                         external_id=zone.external_id,
                         latitude=zone.latitude, longitude=zone.longitude)
            db.add(clone)
            zone_targets[zone.id] = clone
            existing_zones[normalize_master_name(zone.name)] = clone
            zones_cloned += 1
    if zones_moved or zones_cloned:
        try:
            await db.flush()
        except IntegrityError as exc:
            # Zone seidentitas yang dibuat transaksi lain sesudah
            # probe existing di atas menabrak indeks unik nama
            # kanonis di flush ini: konflik balapan yang bisa
            # dicoba lagi (percobaan berikutnya memakai ulang
            # baris itu), pola flush kloning splitter.
            await db.rollback()
            if is_unique_violation(exc):
                raise ConflictError(
                    "Transfer rejected: a zone with the same identity was "
                    "just created at the same time under the destination owner; "
                    "try the transfer again") from exc
            raise
    zone_remap = {old_id: target.id
                  for old_id, target in zone_targets.items()}
    zone_pairs = [(o, n) for o, n in zone_remap.items() if o != n]
    if zone_pairs:
        olds = [o for o, _n in zone_pairs]
        await db.execute(update(Onu).where(
            Onu.olt_id == olt_id, Onu.zone_id.in_(olds)).values(
                zone_id=case(*[(Onu.zone_id == o, n)
                               for o, n in zone_pairs])))
        await db.execute(update(Splitter).where(
            Splitter.id.in_(remapped_splitter_ids or {0}),
            Splitter.zone_id.in_(olds)).values(
                zone_id=case(*[(Splitter.zone_id == o, n)
                               for o, n in zone_pairs])))

    # Splitter bersama digandakan di bawah pemilik baru (atau
    # memakai ulang splitter seidentitas yang sudah ada di sana,
    # cermin pakai-ulang zona/preset), lalu hanya tautan OLT ini
    # yang dialihkan. Splitter asli tetap di zone pemilik lama
    # untuk ONU/preset/anak yang tidak ikut transfer.
    splitter_targets: dict[int, tuple[int, int | None]] = {}
    # Splitter ber-olt_id OLT lain yang hanya dirujuk preset
    # tidak digandakan: rujukan preset ke splitter OLT lain
    # memang jalan buntu yang dilepas helper preset (perilaku
    # lama), dan salinan tanpa zone hanya akan menjadi splitter
    # tak terlihat yang tetap dirujuk preset. Splitter asing
    # yang terikat ONU OLT ini tetap digandakan supaya ONU-nya
    # tidak kehilangan splitter.
    clone_ids = {sid for sid in shared_splitter_ids
                 if splitters[sid].olt_id in (None, olt_id)
                 or sid in splitter_ids}
    if clone_ids:
        splitter_targets = await _clone_shared_splitters(
            db, splitters, clone_ids, zone_remap, olt_id)
        if splitter_targets:
            pairs = [(o, t[0]) for o, t in splitter_targets.items()]
            await db.execute(update(Onu).where(
                Onu.olt_id == olt_id,
                Onu.splitter_id.in_([o for o, _n in pairs])).values(
                    splitter_id=case(*[(Onu.splitter_id == o, n)
                                       for o, n in pairs])))

    presets_moved = presets_cloned = 0
    preset_targets: dict[int, int] = {}
    if presets:
        # Identitas nama preset ber-btrim seperti preset_name_taken
        # (putaran 445): preset tujuan ber-spasi tepi adalah preset
        # yang sama, bukan alasan membuat klon kedua.
        # ascii_lower, bukan lower(): K menjadi k menyatukan preset
        # "Kantor" milik pemilik baru dengan "Kantor" yang dipindah
        # (putaran 671, pola preset_name_taken).
        existing_presets = {ascii_lower(p.name.strip()): p
                            for p in (await db.execute(
            select(OnuPreset).where(
                OnuPreset.owner_id == new_owner,
                ascii_lower_sql(func.btrim(OnuPreset.name)).in_(
                    {ascii_lower(p.name.strip())
                     for p in presets.values()})))).scalars()}
        # Keputusan akhir per preset satu helper murni: splitter
        # tidak bersama mengikuti remap zone, splitter bersama
        # diganti salinan/target pakai-ulangnya.
        preset_clones: list[tuple[int, OnuPreset]] = []
        for preset in presets.values():
            if preset.owner_id == new_owner:
                continue
            existing = existing_presets.get(ascii_lower(preset.name.strip()))
            if existing is not None:
                preset_targets[preset.id] = existing.id
                continue
            splitter_id = _preset_splitter_after_transfer(
                preset.splitter_id,
                preset_splitters.get(preset.splitter_id)
                if preset.splitter_id is not None else None,
                olt_id=olt_id, remapped_ids=remapped_splitter_ids,
                zone_remap=zone_remap, preset_zone_id=preset.zone_id,
                splitter_targets=splitter_targets)
            new_zone = zone_remap.get(preset.zone_id, preset.zone_id)\
                if preset.zone_id else None
            if preset.id in moving_presets:
                preset.owner_id = new_owner
                preset.zone_id = new_zone
                preset.splitter_id = splitter_id
                existing_presets[ascii_lower(preset.name.strip())] = preset
                presets_moved += 1
            else:
                clone = OnuPreset(
                    owner_id=new_owner, name=preset.name,
                    onu_type_id=preset.onu_type_id, vlan=preset.vlan,
                    download_profile=preset.download_profile,
                    upload_profile=preset.upload_profile,
                    onu_mode=preset.onu_mode, wan_mode=preset.wan_mode,
                    zone_id=new_zone, splitter_id=splitter_id)
                db.add(clone)
                preset_clones.append((preset.id, clone))
                existing_presets[ascii_lower(preset.name.strip())] = clone
                presets_cloned += 1
        if preset_clones:
            await db.flush()
            for old_id, clone in preset_clones:
                preset_targets[old_id] = clone.id
        if preset_targets:
            pairs = list(preset_targets.items())
            await db.execute(update(Onu).where(
                Onu.olt_id == olt_id,
                Onu.preset_id.in_([o for o, _n in pairs])).values(
                    preset_id=case(*[(Onu.preset_id == o, n)
                                     for o, n in pairs])))
    await db.flush()
    return {"zones_moved": zones_moved, "zones_cloned": zones_cloned,
            "presets_moved": presets_moved, "presets_cloned": presets_cloned,
            "presets_stranded": len(stranded_preset_ids)}


def _require_locked_olt_alive(locked, olt_id: int) -> None:
    """Nilai ulang baris OLT sesudah kunci diambil (putaran 211).

    get_olt menilai deleted_at sebelum kunci; DELETE bersamaan
    yang menang kunci dan commit lebih dulu membuat baris
    terkunci yang dibaca ulang (populate_existing) sudah
    ter-soft-delete. Tanpa penilaian ulang ini PATCH lanjut di
    atas baris terhapus dan menjawab sukses palsu (log
    olt.update sesudah olt.delete), dan DELETE kedua menjawab
    204 dengan log hapus ganda. Baris terkunci yang terhapus
    adalah 404 yang sama dengan get_olt. locked None (baris
    tidak ada/sesi fake lama) dibiarkan ke penilaian pemanggil
    yang sudah ada."""
    if locked is not None and getattr(locked, "deleted_at", None) is not None:
        raise NotFoundError(f"OLT {olt_id} not found")


async def update_olt(db: AsyncSession, olt_id: int, body: OltUpdate, user: User) -> Olt:
    require_manager(user)
    olt = await get_olt(db, olt_id, user)
    olt_id = olt.id
    # Kunci baris OLT sebelum hitung job running + cancel pending
    # (K2): enqueue dan recheck worker memegang kunci yang sama,
    # jadi tidak ada job yang lolos di antara hitung dan batal.
    _require_locked_olt_alive(await olt_repo.lock_olt(db, olt_id), olt_id)
    was_active = olt.is_active
    old_owner = olt.owner_id
    values = body.model_dump(exclude_unset=True)
    _validate_olt_conn_values(values, create=False)
    if "owner_id" in values:
        if values["owner_id"] is None:
            # PATCH owner_id null = tidak mengubah pemilik. _owner_id
            # memetakan None ke pemanggil (semantik create); memakai itu di
            # sini membuat Admin berakses-bersama merebut kepemilikan OLT
            # Admin lain hanya dengan mengirim {"owner_id": null}.
            del values["owner_id"]
        else:
            values["owner_id"] = await _owner_id(db, values["owner_id"], user)
    # Nonaktifkan mengikuti gerbang delete_olt (putaran 59): job
    # pengubah perangkat yang running mengunci, job baca dibatalkan
    # sesudah is_active jatuh (fase tulisnya berhenti di kunci fase
    # OLT). Menghitung semua job running membuat OLT aktif praktis
    # tidak bisa dinonaktifkan karena sinkron berkala selalu
    # menyisakan job running, persis kasus hapus TGR.
    deactivate_running: list = []
    if was_active and values.get("is_active") is False:
        running = await job_repo.running_jobs_for_olt(db, olt_id)
        write_running = [j for j in running
                         if j.job_type in job_repo.DEVICE_WRITE_JOB_TYPES]
        if write_running:
            names = ", ".join(f"{j.job_type} #{j.id}" for j in write_running)
            raise ConflictError(
                f"OLT is running a device write job ({names}); "
                "wait for that job to finish, then disable it again")
        deactivate_running = running
    # Lantai kapasitas hanya dinilai bila nilainya benar-benar
    # berubah (putaran 115): form mengirim ulang nilai yang sama,
    # dan PON hasil adopsi perangkat bisa berisi ONU di atas
    # default (perangkat sumber kebenaran) — PATCH ganti nama
    # tidak boleh ditolak seolah operator menurunkan kapasitas.
    if values.get("max_onu_per_port") is not None and not same_value(
            olt.max_onu_per_port, values["max_onu_per_port"]):
        await _check_pon_capacity_floor(
            db, olt, new_default=values["max_onu_per_port"])
    # Jumlah port PON hasil scan aplikasi: nilai dari klien lama
    # diabaikan, bukan ditolak, dan tidak pernah menimpa hitungan
    # hasil pindaian.
    values.pop("pon_port_count", None)
    if "model" in values or "vendor" in values:
        from app.drivers.registry import canonical_model, get_driver_class

        # Pasangan vendor/model efektif divalidasi seperti create
        # (kanonisasi + driver terdaftar) SEBELUM _apply: pasangan
        # tanpa driver dijawab 501 dan tidak ada field lain PATCH
        # ini yang ikut tertulis.
        eff_vendor = values.get("vendor", olt.vendor)
        eff_model = canonical_model(
            eff_vendor, values.get("model", olt.model))
        get_driver_class(eff_vendor, eff_model)
        if "model" in values:
            values["model"] = eff_model
    access = values.pop("access_user_ids", None)
    # OltOut kini memasker cli_username (S6): form edit lama yang mengisi
    # ulang nilai masker itu tidak boleh menimpanya menjadi username asli.
    if values.get("cli_username") == "********":
        del values["cli_username"]
    # Empty secret = field left blank in the form = keep the stored credential (PRD 3.4.8).
    values = {k: v for k, v in values.items() if not (k in SECRET_FIELDS and not v)}
    # Perubahan efektif dihitung dari NILAI, bukan kunci yang dikirim:
    # form edit mengisi ulang host dan kredensial yang sama persis, dan
    # sebelumnya itu tetap memulai rantai sinkron, membatalkan job
    # pending, dan menulis log "olt.update" tanpa perubahan nyata.
    changed = effective_changes(
        olt, {k: v for k, v in values.items() if k not in SECRET_FIELDS})
    for field in SECRET_FIELDS:
        if field in values and _secret_changed(olt, field, values[field]):
            changed[field] = values[field]
    wanted_access: list[int] | None = None
    access_changed = False
    if access is not None:
        wanted_access = await _access_wanted(
            db, values.get("owner_id", olt.owner_id), access, user)
        access_changed = set(wanted_access) != set(
            await olt_repo.access_user_ids(db, olt.id))
    if not changed and not access_changed:
        # Pengguna ikut disegarkan (putaran 21): rollback
        # mengedaluarsakan aktor juga, dan panggilan service
        # berikutnya dengan sesi+aktor yang sama membaca user.role
        # di cek scope (kegagalan tes s6 masked-username).
        await db.rollback()
        await _refresh_actor(db, user)
        await db.refresh(olt)
        return olt
    _apply(olt, changed)
    if "model" in changed or "vendor" in changed:
        # Driver berganti: rekonsiliasi inventaris berikutnya
        # wajib penuh dengan hook model yang benar, bukan ringan
        # menunggu cap sejam dari driver lama.
        olt.last_full_inventory_at = None
    await _flush(db)
    transferred: dict = {}
    if olt.owner_id != old_owner:
        transferred = await _transfer_masters(
            db, olt.id, old_owner, olt.owner_id,
            old_owner_retains_access=bool(
                wanted_access and old_owner in wanted_access))
        # Baris akses pemilik lama/baru dibuang kecuali daftar
        # akses eksplisit dikirim pada PATCH ini (set_access di
        # bawah mengganti seluruh daftar): tanpa ini penerima
        # yang menjadi pemilik menyisakan baris basi yang hidup
        # kembali sebagai scope penuh sesudah transfer
        # berikutnya (putaran 223).
        cleanup_ids = _owner_transfer_access_cleanup(
            old_owner, olt.owner_id, access_explicit=access is not None)
        if cleanup_ids:
            await db.execute(delete(OltAccess).where(
                OltAccess.olt_id == olt.id,
                OltAccess.user_id.in_(cleanup_ids)))
        await _flush(db)
    if access_changed and wanted_access is not None:
        await olt_repo.set_access(db, olt.id, wanted_access)
        await _flush(db)
    # Nonaktifkan = hentikan pekerjaan yang masih antre untuk OLT ini dan rantai
    # onboardingnya, supaya job lama tidak berjalan di OLT yang sudah dimatikan.
    cancelled_running = 0
    if was_active and not olt.is_active:
        cancelled_running = await job_repo.cancel_running_for_olt(
            db, olt.id, [j.id for j in deactivate_running],
            reason="Cancelled: OLT disabled")
        await job_repo.cancel_pending_for_olt(db, olt.id)
        await olt_onboarding.cancel_chain(db, olt.id, reason="olt_deactivated")
    after = OltUpdate(**changed).model_dump(
        exclude_unset=True, exclude=set(SECRET_FIELDS), mode="json")
    if cancelled_running:
        after["running_read_jobs_cancelled"] = cancelled_running
    if access_changed:
        after["access_user_ids"] = wanted_access
    if transferred:
        after["masters_transferred"] = transferred
    await log_activity(db, action="olt.update", entity_type="olt", entity_id=str(olt.id),
                       success=True, user_id=user.id, olt_id=olt.id, after=after)
    # Alamat/port/kredensial berubah, atau OLT dinyalakan kembali = data lama tidak bisa
    # dipercaya; sinkron ulang sendiri dengan rantai yang sama.
    reconnected = bool(olt_onboarding.RECONNECT_FIELDS & changed.keys())
    if olt.is_active and (reconnected or not was_active):
        await olt_onboarding.start_chain(
            db, olt.id, trigger="reconnect" if reconnected else "reactivate",
            created_by=user.id)
    return await _commit(db, olt)

async def delete_olt(db: AsyncSession, olt_id: int, user: User, confirm_name: str | None) -> None:
    """Blocked while ONUs exist unless the OLT name is typed back (PRD 3.4.8)."""
    require_manager(user)
    olt = await get_olt(db, olt_id, user)
    olt_id = olt.id
    # DELETE kedua yang menunggu kunci DELETE pertama menilai
    # ulang baris terkunci: sudah terhapus = 404, bukan 204
    # dengan log olt.delete ganda (putaran 211).
    _require_locked_olt_alive(await olt_repo.lock_olt(db, olt_id), olt_id)
    # Job tulis yang sedang running tidak bisa dibatalkan di tengah
    # perintah CLI: menghapus OLT selagi job itu berjalan membuat
    # perintah tulis tetap terkirim ke perangkat yang operator kira
    # sudah berhenti disentuh. Job baca (sinkron, backup, cek) aman
    # dibatalkan: penanda akhir worker bersyarat token klaim, jadi
    # handler yang selesai sesudah pembatalan tidak menimpa status
    # dan tulisannya yang belum commit di-rollback. Tanpa pembedaan
    # ini OLT aktif praktis tidak pernah bisa dihapus karena sinkron
    # berkala selalu menyisakan job running (kasus TGR 2026-12-05).
    running = await job_repo.running_jobs_for_olt(db, olt_id)
    # Gerbangnya job pengubah perangkat lewat jalur mana pun (CLI
    # dan ACS): pembatalan DB tidak menghentikan handler ACS yang
    # sedang mengubah perangkat (putaran 59).
    write_running = [j for j in running
                     if j.job_type in job_repo.DEVICE_WRITE_JOB_TYPES]
    if write_running:
        names = ", ".join(f"{j.job_type} #{j.id}" for j in write_running)
        raise ConflictError(
            f"OLT is running a device write job ({names}); "
            "wait for that job to finish, then delete it again")
    onu_count = await olt_repo.count_onus(db, olt_id)
    # Nama yang dinilai adalah nama kanonis yang tampil di
    # OltOut (required_text_out, putaran 541), bukan olt.name
    # mentah: nama warisan ber-spasi tepi tampil terpangkas,
    # jadi mengetik persis nama tampil sebelumnya tetap 409
    # dan OLT ber-ONU itu tidak pernah bisa dihapus. Kedua
    # sisi lewat definisi yang sama; nama di luar domain tulis
    # tampil apa adanya dan tetap dinilai apa adanya.
    _canonical_name = required_text_out(100)
    if onu_count and _canonical_name(confirm_name) \
            != _canonical_name(olt.name):
        raise ConflictError(f"OLT still has {onu_count} ONUs; type the OLT name to confirm")
    now = datetime.now(UTC)
    olt.deleted_at = now
    olt.is_active = False
    # Hapus = hentikan juga job pending + rantai onboarding OLT ini;
    # job baca yang running dibatalkan di sini, job tulis sudah
    # ditolak di atas.
    cancelled_running = await job_repo.cancel_running_for_olt(
        db, olt.id, [j.id for j in running])
    await job_repo.cancel_pending_for_olt(db, olt.id)
    await olt_onboarding.cancel_chain(db, olt.id, reason="olt_deleted")
    # Device ACS semua ONU OLT ini dibersihkan (putaran 214):
    # antrekan sesudah sapuan cancel_pending supaya job
    # pembersihannya tidak ikut dibatalkan; enqueue pusat
    # memberi pengecualian OLT/ONU terhapus untuk payload
    # cleanup_device_id.
    from sqlalchemy import select

    from app.models.onu import Onu as _Onu
    from app.services import tr069_service

    # Massal (putaran 238): bentuk lama memanggil enqueue()
    # satuan per ONU (kunci baris OLT + savepoint + INSERT,
    # sekitar 5-6 statement per ONU) di transaksi DELETE yang
    # sama; OLT ribuan ONU TR-069 membayar belasan ribu
    # statement sambil menahan kunci baris OLT. Satu kunci +
    # satu INSERT multi-baris, semantik cleanup sama.
    _cleanups = [(int(_onu_id), _device_id) for _onu_id, _device_id
                 in await db.execute(select(
                     _Onu.id, _Onu.genieacs_device_id).where(
                         _Onu.olt_id == olt_id,
                         _Onu.genieacs_device_id.is_not(None),
                         _Onu.deleted_at.is_(None)))]
    await tr069_service.enqueue_device_cleanups(
        db, olt_id=olt_id, cleanups=_cleanups, created_by=user.id)
    deleted = await olt_repo.soft_delete_onus(db, olt_id, now)
    await log_activity(db, action="olt.delete", entity_type="olt", entity_id=str(olt.id),
                       success=True, user_id=user.id, olt_id=olt.id,
                       after={"onus_soft_deleted": deleted,
                              "running_read_jobs_cancelled": cancelled_running})
    await db.commit()

# Uji koneksi pra-simpan membuka sesi SNMP ke host pilihan pemanggil
# dengan community pilihan pemanggil: tanpa jeda, endpoint ini menjadi
# penguat tebakan community SNMP (satu tebakan per panggilan, tanpa
# batas) dan penghantam agen SNMP perangkat yang sama beruntun.
# Penjaga yang sama dengan probe community (putaran 58): sesi ke
# endpoint yang sama diserialkan per proses API, dan kegagalan
# berikutnya dalam 30 detik dijawab 429 + Retry-After tanpa membuka
# sesi baru. Kunci kegagalan per (pengguna, host, port, versi) —
# community sengaja TIDAK ikut kunci supaya mengganti tebakan
# community tidak menghindarkan cooldown. Keberhasilan membersihkan
# cooldown. Keadaan di memori proses API; restart mengosongkannya.
TEST_CONN_FAILURE_COOLDOWN_S = 30.0
_test_conn_locks: dict[tuple[str, int, str], asyncio.Lock] = {}
_test_conn_failure_at: dict[tuple[int, str, int, str], float] = {}

# Plafon keras entri peta cooldown kegagalan (putaran 195):
# ambang sapuan lama 256 dipertahankan sebagai plafonnya.
_COOLDOWN_MAX_ENTRIES = 256


def _record_cooldown_failure(store: dict, key, cooldown_s: float) -> None:
    """Catat kegagalan cooldown dengan plafon keras entri.

    Satu definisi untuk cooldown uji koneksi dan probe community
    (sebelumnya dua salinan logika sapuan yang sama). Bentuk lama
    hanya menyapu entri kedaluwarsa saat peta melewati 256 entri,
    sehingga entri segar menumpuk tanpa batas selama proses hidup
    (kunci memuat host isian operator: kegagalan ke banyak
    endpoint berbeda dalam satu jendela cooldown tidak pernah
    terbuang, pola cacat cache Graph Data putaran 192) dan tiap
    simpan di atas ambang memindai seluruh dict. Kini sesudah
    sapuan kedaluwarsa, entri tertua dibuang sampai plafon.
    Mengusir entri cooldown tertua hanya berarti endpoint itu
    boleh dicoba lagi lebih awal: cooldown adalah penjaga
    anti-hantam terbaik-usaha, bukan gerbang kebenaran, dan 256
    kegagalan segar serentak jauh di atas pemakaian operator.
    """
    now = time.monotonic()
    store[key] = now
    if len(store) > _COOLDOWN_MAX_ENTRIES:
        expired = [k for k, ts in store.items()
                   if now - ts >= cooldown_s]
        for k in expired:
            del store[k]
        while len(store) > _COOLDOWN_MAX_ENTRIES:
            oldest = min(store.items(), key=lambda kv: kv[1])[0]
            del store[oldest]


def _bounded_lock(locks: dict, key) -> asyncio.Lock:
    """Kunci koalesensi per kunci dengan plafon entri (putaran 190).

    Dict kunci per host/OLT tanpa sapuan menumpuk selama proses
    hidup (host hasil ketikan operator dan id OLT terhapus tidak
    pernah kembali). Kunci yang sedang dipegang tidak pernah
    dibuang: membuangnya selagi permintaan lain menunggu di
    kunci yang sama membuat permintaan ketiga membuat kunci
    baru dan berjalan bersamaan (pola _onu_lock traffic).
    """
    lock = locks.get(key)
    if lock is None:
        if len(locks) >= 5000:
            # lock_in_use, bukan locked() polos: penunggu yang
            # baru dibangunkan belum memegang kunci tetapi seksi
            # kritis berikutnya miliknya (putaran 375 C1).
            for stale_id in [k for k, v in locks.items()
                             if not lock_in_use(v)][:64]:
                del locks[stale_id]
        lock = locks[key] = asyncio.Lock()
    return lock


def _test_conn_lock(host: str, snmp_port: int, snmp_version: str) -> asyncio.Lock:
    return _bounded_lock(_test_conn_locks, (host, snmp_port, snmp_version))


_PROBE_FIELDS = ("host", "vendor", "model", "cli_protocol", "cli_port",
                 "cli_username", "cli_password", "cli_enable_password",
                 "snmp_community", "snmp_port", "snmp_version")


def _probe_body_values(body) -> dict:
    """Nilai form probe/uji sebagai dict dari atribut body: badan
    pydantic maupun objek atribut polos (pemanggil non-router)
    dinilai gerbang yang sama."""
    return {field: getattr(body, field) for field in _PROBE_FIELDS
            if hasattr(body, field)}


def _apply_probe_values(body, values: dict) -> None:
    for field, value in values.items():
        if hasattr(body, field):
            setattr(body, field, value)


async def test_connection(db: AsyncSession, body: OltTestRequest, user: User) -> OltTestResult:
    """SNMP sysDescr get against the values in the form; no row needed, nothing written.

    Batasan yang didokumentasikan, bukan disembunyikan: form pra-simpan ini TIDAK
    membawa kredensial CLI (hanya host + SNMP), jadi uji CLI penuh tidak mungkin di
    endpoint ini tanpa menambah field form + halaman (di luar kepemilikan Area 2).
    Yang diperbaiki: walk KOSONG tidak lagi dilaporkan sukses — sysDescr kosong
    berarti SNMP tidak benar-benar menjawab, bukan "SNMP menjawab". Sukses juga
    menuntut walk nama papan ZTE menjawab: sysDescr (MIB-2) saja membuktikan
    community sah, tetapi view sempit MIB-2-saja membuat OLT tersimpan lalu
    semua walk ZTE aplikasi kosong. Uji ini baca saja, tanpa penulisan ke
    device, standar yang sama dengan verifikasi community probe.
    """
    # Gerbang peran service cermin router manager (putaran 121).
    require_manager(user)
    # Nilai form dinilai sebelum perangkat disentuh (putaran 139):
    # host bukan IPv4/port/protokol rusak sebelumnya terdegradasi
    # menjadi "gagal koneksi" alih-alih 422 yang jujur.
    _probe_values = _probe_body_values(body)
    # vendor/model opsional pada uji koneksi: None berarti tidak
    # dikirim, bukan nilai yang dinilai gerbang koneksi.
    for _opt in ("vendor", "model"):
        if _probe_values.get(_opt) is None:
            _probe_values.pop(_opt, None)
    _validate_olt_conn_values(_probe_values, create=False)
    _apply_probe_values(body, _probe_values)
    if "vendor" in _probe_values:
        # Pasangan vendor/model form dinilai registry yang sama
        # dengan create (putaran 181): tanpa ini vendor cdata
        # atau model ZTE tanpa driver diuji terhadap subtree ZTE
        # lalu dijawab "subtree kosong/periksa view" atau bahkan
        # sukses SNMP, padahal simpan sesudahnya pasti 501.
        from app.drivers.registry import canonical_model, get_driver_class

        if not _probe_values.get("model"):
            raise ValidationAppError(
                "model is required when vendor is set")
        get_driver_class(_probe_values["vendor"], canonical_model(
            _probe_values["vendor"], _probe_values["model"]))
    elif "model" in _probe_values:
        # Arah sebaliknya juga dinilai (putaran 292): model
        # tanpa vendor sebelumnya tidak pernah dibaca, uji
        # berjalan sebagai subtree ZTE dan bisa sukses untuk
        # model yang simpan sesudahnya pasti ditolak, sehingga
        # operator mengira pasangan vendor/modelnya terverifikasi.
        raise ValidationAppError(
            "vendor is required when model is set")
    host = str(body.host)
    async with _test_conn_lock(host, body.snmp_port, body.snmp_version):
        return await _test_connection_locked(db, body, user, host)


async def _test_connection_locked(db: AsyncSession, body: OltTestRequest,
                                  user: User, host: str) -> OltTestResult:
    """Satu uji koneksi (di dalam kunci per endpoint pemanggil)."""
    fail_key = (user.id, host, body.snmp_port, body.snmp_version)
    last_failure = _test_conn_failure_at.get(fail_key)
    if last_failure is not None:
        remaining = TEST_CONN_FAILURE_COOLDOWN_S - (time.monotonic() - last_failure)
        if remaining > 0:
            retry_after = max(1, math.ceil(remaining))
            raise TooManyRequestsError(
                f"Connection test to {host} just failed; "
                f"try again in {seconds_phrase(retry_after)}",
                headers={"Retry-After": str(retry_after)})

    def _mark_failure() -> None:
        _record_cooldown_failure(
            _test_conn_failure_at, fail_key, TEST_CONN_FAILURE_COOLDOWN_S)

    snmp = SnmpTransport(host, body.snmp_community, body.snmp_port, body.snmp_version)
    # Transaksi request diakhiri sebelum walk SNMP (putaran 158
    # C2, pola E-02): autentikasi sudah membuka transaksi pada
    # sesi ini, dan agen yang diam menahan satu koneksi pool
    # selama timeout+retry walk. Log aktivitas sesudahnya membuka
    # transaksi baru seperti biasa.
    await db.commit()
    try:
        rows = await snmp.bulkwalk(OID_SYS_DESCR)
    except AppError as exc:
        message = exc.message
    except Exception as exc:  # pysnmp surfaces socket/engine errors as plain exceptions
        # Galat tak terduga hanya menyebut nama tipenya: str(exc)
        # mentah bisa memuat detail internal dan pesan ini tampil
        # ke operator serta tersimpan di log aktivitas.
        message = f"SNMP failed: {type(exc).__name__}"
    else:
        if not rows:
            message = "SNMP did not return sysDescr (empty walk)"
        else:
            descr = str(rows[0][1]) if rows else ""
            try:
                board_rows = await snmp.bulkwalk(OID_BOARD_NAME)
            except AppError as exc:
                message = ("SNMP answered sysDescr but the ZTE subtree "
                           f"could not be checked: {exc.message}")
            except Exception as exc:
                message = ("SNMP answered sysDescr but the ZTE subtree "
                           f"could not be checked: {type(exc).__name__}")
            else:
                if not board_rows:
                    message = ("SNMP answered sysDescr but the ZTE subtree "
                               "is empty; check the community view")
                else:
                    # Host ikut dicatat: log uji pra-simpan tanpa host tidak
                    # bisa ditelusur perangkat mana yang diuji (putaran 58).
                    await log_activity(db, action="olt.test_connection", entity_type="olt", success=True,
                                       user_id=user.id,
                                       raw_command=f"snmpget {OID_SYS_DESCR} @{body.host}",
                                       raw_output=descr[:500])
                    await db.commit()
                    _test_conn_failure_at.pop(fail_key, None)
                    return OltTestResult(success=True, message=descr[:200] or "SNMP answered")
    _mark_failure()
    await log_activity(db, action="olt.test_connection", entity_type="olt", success=False,
                       user_id=user.id, raw_command=f"snmpget {OID_SYS_DESCR} @{body.host}",
                       raw_output=message[:500])
    await db.commit()
    return OltTestResult(success=False, message=message[:200])

# Probe community membuka sesi CLI ke host yang dipilih pemanggil
# (perangkat belum tersimpan, jadi tidak ada scope OLT yang bisa
# dicek). Dua penjaga supaya endpoint ini tidak menjadi penguat
# tebakan kata sandi CLI dan tidak menghantam batas sesi perangkat
# (pola cooldown refresh-ip, putaran 58):
# - kunci per endpoint (host+port+protokol): sesi CLI ke perangkat
#   yang sama diserialkan antar pemanggil proses API ini;
# - cooldown kegagalan per (pengguna, endpoint): percobaan gagal
#   berikutnya dalam 30 detik dijawab 429 + Retry-After tanpa
#   membuka sesi baru. Keberhasilan membersihkan cooldown.
# Keadaan di memori proses API; restart mengosongkannya.
PROBE_FAILURE_COOLDOWN_S = 30.0
_probe_locks: dict[tuple[str, int, str], asyncio.Lock] = {}
_probe_failure_at: dict[tuple[int, str, int, str], float] = {}


def _probe_lock(host: str, cli_port: int, cli_protocol: str) -> asyncio.Lock:
    return _bounded_lock(_probe_locks, (host, cli_port, cli_protocol))


async def probe_snmp_community(
        db: AsyncSession, body: SnmpCommunityProbeRequest,
        user: User) -> SnmpCommunityProbeResult:
    """Baca community SNMP dari konfigurasi device lewat CLI.

    Community adalah kredensial device: hasil hanya dikembalikan
    ke operator yang baru saja membuktikan akses CLI ke device
    itu, tidak pernah ditulis ke log aktivitas (log hanya mencatat
    berhasil atau gagal beserta sebabnya dan host yang diuji).
    """
    # Gerbang peran service cermin router manager (putaran 121):
    # probe bisa menulis konfigurasi perangkat, jadi pemanggil
    # non-router berperan user tidak boleh mencapainya.
    require_manager(user)
    # Nilai form dinilai sebelum sesi CLI dibuka (putaran 139):
    # probe bisa menulis konfigurasi perangkat, jadi host/port/
    # kredensial rusak tidak boleh mencapai perangkat.
    _probe_values = _probe_body_values(body)
    _validate_olt_conn_values(_probe_values, create=False)
    _apply_probe_values(body, _probe_values)
    host = str(body.host)
    async with _probe_lock(host, body.cli_port, body.cli_protocol):
        # Probe bisa MENULIS konfigurasi perangkat (ensure membuat
        # community baru dan mempersistensikannya ke startup), jadi
        # ia wajib memegang kunci tulis advisory yang sama dengan
        # job tulis worker dan aksi langsung API: kunci lokal proses
        # saja membiarkan sesi config probe menyisip di tengah sesi
        # config worker dan write probe mempersistensikan urutan
        # worker yang baru teraplikasi sebagian (putaran 107 C1).
        # Kunci advisory juga membuat sesi probe terlihat penilaian
        # penolakan sesi worker.
        async with olt_cli_lock(device_key(
                host, None, body.cli_port, body.snmp_port)) as got:
            if not got:
                raise ConflictError(
                    "OLT is in use by another write session; try again in a moment")
            # Jendela zombie batas keras (182 C3, pola aksi
            # langsung ONU): probe bisa menulis konfigurasi dan
            # write-nya mempersistensikan urutan thread zombie
            # yang baru teraplikasi sebagian. Probe form OLT baru
            # tanpa baris job sehost menjawab tidak aktif.
            if await job_repo.timeout_zombie_write_active(
                    db, host=host, cli_port=body.cli_port,
                    snmp_port=body.snmp_port):
                raise ConflictError(
                    "The previous OLT write session just passed its "
                    "timeout and may still be running; try again in "
                    "a moment")
            # Job tulis running tidak dinilai probe zombie (269
            # C4, pola aksi langsung): koneksi kunci job itu
            # bisa mati selagi handler-nya lanjut, dan write
            # probe mempersistensikan urutan parsialnya.
            if await job_repo.active_write_job_id(
                    db, -1, job_repo.WRITE_JOB_TYPES, -1,
                    host=host, cli_port=body.cli_port,
                    snmp_port=body.snmp_port) is not None:
                raise ConflictError(
                    "A write job for this OLT is still running; "
                    "try again in a moment")
            try:
                return await _probe_snmp_community_locked(db, body, user, host)
            except LockLostError as exc:
                # Kunci hilang di tengah probe yang bisa menulis
                # konfigurasi: cap zombie menahan penulis
                # berikutnya selama jendela thread (269 C4).
                await stamp_cli_write_zombie(device_key(
                    host, None, body.cli_port, body.snmp_port))
                raise ConflictError(
                    "The write session lock was lost during the "
                    "probe; try again in a moment") from exc


async def _probe_snmp_community_locked(
        db: AsyncSession, body: SnmpCommunityProbeRequest,
        user: User, host: str) -> SnmpCommunityProbeResult:
    """Satu probe community (di dalam kunci per endpoint pemanggil)."""

    fail_key = (user.id, host, body.cli_port, body.cli_protocol)
    last_failure = _probe_failure_at.get(fail_key)
    if last_failure is not None:
        remaining = PROBE_FAILURE_COOLDOWN_S - (time.monotonic() - last_failure)
        if remaining > 0:
            retry_after = max(1, math.ceil(remaining))
            raise TooManyRequestsError(
                f"Community detection for {host} just failed; "
                f"try again in {seconds_phrase(retry_after)}",
                headers={"Retry-After": str(retry_after)})

    def _mark_failure() -> None:
        # Entri kedaluwarsa hanya dibuang saat kuncinya berhasil
        # (pop di jalur sukses): probe gagal ke banyak endpoint
        # berbeda menumpuk entri mati selamanya di proses API.
        # Pembantu bersama menyapu kedaluwarsa lalu membuang
        # tertua sampai plafon keras (putaran 195).
        _record_cooldown_failure(
            _probe_failure_at, fail_key, PROBE_FAILURE_COOLDOWN_S)

    from app.drivers.registry import canonical_model, get_driver_class

    try:
        driver_cls = get_driver_class(body.vendor, body.model)
    except NotSupportedError as exc:
        await log_activity(
            db, action="olt.probe_snmp_community", entity_type="olt",
            success=False, user_id=user.id,
            raw_output=f"Driver not supported yet for probing {host}: "
                       f"{redact_secrets(exc.message)}"[:500])
        await db.commit()
        raise
    driver = driver_cls(
        host=host,
        cli_username=body.cli_username,
        cli_password=body.cli_password,
        cli_protocol=body.cli_protocol,
        cli_port=body.cli_port,
        # Community belum diketahui: itulah yang sedang dicari.
        # Transport SNMP tidak dipakai jalur CLI ini.
        snmp_community="public",
        snmp_port=161,
        snmp_version="2c",
        # String kosong berarti tidak ada kata sandi enable (sama
        # seperti penyimpanan create yang menyimpannya None), bukan
        # percobaan enable dengan kata sandi kosong.
        cli_enable_password=body.cli_enable_password or None,
        model=canonical_model(body.vendor, body.model),
    )
    # Transaksi request diakhiri sebelum sesi CLI probe (putaran
    # 158 C2, pola E-02): autentikasi sudah membuka transaksi
    # pada sesi ini, dan probe CLI (baca running-config, mungkin
    # menulis community + write) berjalan puluhan detik. Kunci
    # tulis advisory pemanggil memakai koneksi khususnya sendiri
    # dan tetap terlihat worker selama probe; log aktivitas
    # sesudahnya membuka transaksi baru.
    await db.commit()
    # Registrasi transport probe ini (putaran 248): bukti zombie
    # cap di bawah dinilai dari transport probe ini sendiri.
    ensure_transport_tracking()
    try:
        # Beku tulis (putaran 300): probe tidak boleh membuat
        # community baru ke perangkat saat ALLOW_WRITE_COMMANDS
        # mati; driver hanya membaca yang sudah ada. Driver lama
        # tanpa parameter allow_create dipanggil seperti dulu
        # (mereka menjawab tanpa community, bukan menulis).
        import inspect as _inspect

        _ensure_kwargs = {}
        if "allow_create" in _inspect.signature(
                driver.ensure_snmp_communities).parameters:
            _ensure_kwargs["allow_create"] = (
                settings.allow_write_commands)
        community, community_rw, created, verified, verified_rw = (
            await driver.ensure_snmp_communities(
                body.snmp_port, body.snmp_version, **_ensure_kwargs))
    except asyncio.CancelledError as exc:
        # Probe bisa sudah menulis community + write ke perangkat
        # saat request dibatalkan: kunci advisory lepas selagi
        # thread transport masih bisa mengirim perintah. Cap
        # zombie menahan penulis berikutnya (239 C1, pola
        # run_action). Handler mendahului except Exception
        # karena CancelledError subclass-nya. Pembatalan yang
        # transport-nya disconnect tuntas tidak dicap
        # (putaran 248).
        if not zombie_proven_clean(exc):
            await stamp_cli_write_zombie(device_key(
                host, None, body.cli_port, body.snmp_port))
        raise
    except Exception as exc:
        _mark_failure()
        if (getattr(exc, "session_poisoned", False)
                or isinstance(exc, (TimeoutError, OSError, EOFError)))\
                and not zombie_proven_clean(exc):
            # Probe bisa sudah menulis community + write saat sesi
            # teracuni timeout/putus (putaran 242): cap zombie
            # menahan penulis berikutnya selama jendela thread,
            # pola pembatalan di atas. Timeout mentah ikut dicap
            # bila zombie belum terbukti tuntas (putaran 248):
            # bentuk lama hanya menilai session_poisoned sehingga
            # timeout mentah probe tidak meninggalkan bukti apa
            # pun; yang transport-nya tuntas tidak dicap.
            await stamp_cli_write_zombie(device_key(
                host, None, body.cli_port, body.snmp_port))
        # Teks galat transport bisa membawa nilai rahasia dari
        # keluaran perangkat: redaksi yang sama seperti DriverResult
        # sebelum masuk log maupun respons (AGENTS.md: kredensial
        # tidak pernah masuk log). Galat tak terduga hanya nama
        # tipenya: str(exc) mentahnya bisa memuat detail internal
        # di luar pola redaksi (pola test_connection putaran 71).
        detail = (redact_secrets(str(exc)) if isinstance(exc, AppError)
                  else f"unexpected error ({type(exc).__name__})")
        await log_activity(
            db, action="olt.probe_snmp_community", entity_type="olt",
            success=False, user_id=user.id,
            raw_output=f"CLI to {host} failed: {detail}"[:500])
        await db.commit()
        raise ValidationAppError(
            f"CLI to the device failed: {detail}. "
            "Check the address, protocol, and CLI credentials, "
            "or enter the community manually") from exc
    if not community:
        _mark_failure()
        await log_activity(
            db, action="olt.probe_snmp_community", entity_type="olt",
            success=False, user_id=user.id,
            raw_output=f"SNMP community could not be read and could not be created for {host}")
        await db.commit()
        if not settings.allow_write_commands:
            raise ValidationAppError(
                "SNMP community could not be read from the device "
                "configuration and write commands are disabled, so "
                "no community was created; enter the community "
                "manually or enable write commands")
        raise ValidationAppError(
            "SNMP community could not be read from the device configuration "
            "and could not be created automatically; enter the community manually")
    _probe_failure_at.pop(fail_key, None)
    # Keadaan verifikasi disebut apa adanya di log (tanpa nilai
    # community): community tulis yang belum terbukti menjawab
    # tidak boleh terbaca seolah terverifikasi penuh.
    verify_note = "" if verified else "; SNMP has not answered yet or the view does not cover ZTE"
    if community_rw and community_rw != community and verified_rw is False:
        verify_note += "; write community not verified yet"
    await log_activity(
        db, action="olt.probe_snmp_community", entity_type="olt",
        success=True, user_id=user.id,
        raw_output=(
            f"SNMP community created automatically on device {host}{verify_note}"
            if created else
            f"SNMP community read from device configuration {host}{verify_note}"))
    await db.commit()
    return SnmpCommunityProbeResult(
        community=community,
        community_rw=community_rw if community_rw != community else None,
        created=created, verified=verified,
        verified_rw=(verified_rw if community_rw != community else None))

# Tab Uplink tampil seketika dari potret bacaan terakhir
# (keluhan pemilik 2026-12-08: bacaan CLI penuh 7-60 detik
# karena perangkat menserialkan CLI dan worker ikut memakai
# CPU-nya). Potret disimpan di DB (olts.uplink_snapshot) dan
# dicerminkan ke memori proses; tab dibuka mengembalikan
# potret beserta cap waktunya, dan bacaan live berjalan di
# latar belakang bila potret lebih tua dari
# INTERFACES_REFRESH_AFTER_S. Baca ulang (force) tetap
# sinkron membaca perangkat, tunduk jeda minimum antar
# bacaan live (putaran 133) supaya loop force tidak membuka
# sesi CLI beruntun dan menghabiskan batas sesi perangkat.
INTERFACES_FORCE_MIN_GAP_S = 10.0
INTERFACES_REFRESH_AFTER_S = 60.0
_interfaces_cache: dict[int, tuple[float, list[InterfaceOut], datetime]] = {}
_interfaces_locks: dict[int, asyncio.Lock] = {}
_interfaces_refreshing: set[int] = set()
_interfaces_tasks: set[asyncio.Task] = set()
# Parse konfigurasi uplink dari backup config tidak berubah selama
# backup-nya sama: simpan per id backup, bukan parse ulang tiap
# panggilan (config_text bisa ratusan KB).


def _interfaces_lock(olt_id: int) -> asyncio.Lock:
    return _bounded_lock(_interfaces_locks, olt_id)


def _store_interfaces(olt_id: int, out: list[InterfaceOut],
                      fetched_at: datetime) -> None:
    """Cerminkan potret bacaan ke memori proses dengan sapuan batas.

    Entri per id OLT tanpa sapuan menumpuk selama proses hidup
    (id OLT terhapus tidak pernah kembali, putaran 190): entri
    berumur lebih dari sejam dibuang saat entri baru disimpan,
    dan plafon entri membuang yang tertua. Potret DB tetap
    sumber sesudah proses restart.
    """
    now = time.monotonic()
    if len(_interfaces_cache) >= 256:
        expired = [k for k, entry in _interfaces_cache.items()
                   if now - entry[0] > 3600.0]
        for stale in expired:
            del _interfaces_cache[stale]
        while len(_interfaces_cache) >= 256:
            oldest = min(_interfaces_cache.items(),
                         key=lambda kv: kv[1][0])[0]
            del _interfaces_cache[oldest]
    _interfaces_cache[olt_id] = (now, out, fetched_at)


def _snapshot_interfaces(olt: Olt) -> tuple[list[InterfaceOut], datetime] | None:
    """Potret bacaan terakhir OLT ini: cermin memori lebih dulu
    (paling segar di proses ini), lalu potret DB. Potret DB
    yang bentuknya rusak hasil edit manual dianggap tidak ada
    (bacaan pertama sinkron menggantikannya), pola sanitasi
    JSONB lain di aplikasi ini."""
    entry = _interfaces_cache.get(olt.id)
    if entry is not None:
        return [row.model_copy() for row in entry[1]], entry[2]
    raw = getattr(olt, "uplink_snapshot", None)
    at = getattr(olt, "uplink_snapshot_at", None)
    if not isinstance(raw, list) or at is None:
        return None
    # Baris dinilai satu-satu (putaran 457, pola _cards_parsed):
    # bentuk lama memvalidasi seluruh daftar sekaligus, jadi
    # satu baris korup (nama bukan-teks, kind asing) membuang
    # seluruh potret dan memaksa baca live CLI 7-60 detik
    # padahal baris lain sah. Baris rusak dan duplikat nama
    # (satu port satu baris, kemunculan pertama menang)
    # dilewati berhitungan dalam satu warning, dan daftar
    # berplafon MAX_UPLINK_PORTS baris (jauh di atas port
    # uplink plus smartgroup sasis mana pun) supaya respons
    # tidak tumbuh mengikuti array JSONB korup. Semua baris rusak berarti
    # potret tidak terbaca (None, baca live), bukan daftar
    # kosong yang mengklaim OLT tanpa port uplink; daftar
    # kosong tersimpan tetap kosong yang jujur.
    rows: list[InterfaceOut] = []
    seen: set[str] = set()
    invalid = duplicate = overflow = 0
    for item in raw:
        if len(rows) >= MAX_UPLINK_PORTS:
            overflow += 1
            continue
        try:
            row = InterfaceOut.model_validate(item)
        except Exception:
            invalid += 1
            continue
        if row.name in seen:
            duplicate += 1
            continue
        seen.add(row.name)
        rows.append(row)
    if invalid or duplicate or overflow:
        logger.warning(
            "Baris potret uplink OLT %s dilewati: %s tidak "
            "valid, %s duplikat nama, %s melewati plafon",
            olt.id, invalid, duplicate, overflow)
    if raw and not rows:
        return None
    if at.tzinfo is None:
        at = at.replace(tzinfo=timezone.utc)
    _store_interfaces(olt.id, rows, at)
    return [row.model_copy() for row in rows], at


def _snapshot_age_s(snap_at: datetime, now: datetime) -> float:
    """Umur potret dalam detik; cap masa depan dinilai kedaluwarsa.

    Cap potret ditulis aplikasi (datetime.now UTC), jadi cap di
    masa depan hanya lahir dari edit manual DB atau jam proses
    yang melompat mundur. Umur negatif mentah sebelumnya lolos
    kedua gerbang umur: jeda minimum force mengembalikan potret
    itu selamanya dan penyegaran latar tidak pernah terjadwal,
    sehingga tab Uplink membeku pada data lama tanpa galat apa
    pun (putaran 199). Umur negatif diperlakukan kedaluwarsa:
    force membaca live dan buka tab biasa menjadwalkan
    penyegaran, yang menulis cap segar dan menyembuhkan keadaan.
    """
    age = (now - snap_at).total_seconds()
    return age if age >= 0 else float("inf")


def _interfaces_envelope(olt_id: int, rows: list[InterfaceOut],
                         fetched_at: datetime | None) -> InterfacesOut:
    return InterfacesOut(
        items=rows, fetched_at=fetched_at,
        refreshing=olt_id in _interfaces_refreshing)


def _schedule_interfaces_refresh(olt_id: int) -> bool:
    """Jadwalkan bacaan live latar belakang (satu per OLT)."""
    if olt_id in _interfaces_refreshing:
        return False
    _interfaces_refreshing.add(olt_id)
    task = asyncio.create_task(_refresh_interfaces_bg(olt_id))
    _interfaces_tasks.add(task)
    task.add_done_callback(_interfaces_tasks.discard)
    return True


async def _refresh_interfaces_bg(olt_id: int) -> None:
    """Bacaan live latar belakang tab Uplink: sesi DB sendiri,
    kunci per OLT yang sama dengan bacaan sinkron. Kegagalan
    (device menolak sesi, OLT dinonaktifkan) hanya dicatat:
    potret lama tetap tampil dan buka tab berikutnya mencoba
    lagi, bukan galat yang menghentikan tab."""
    from app.core.db import SessionLocal

    try:
        async with SessionLocal() as db:
            # Kolom driver + potret saja (putaran 276 E): db.get
            # entitas penuh ikut men-detoast cards/settings/
            # capabilities yang tidak dibaca bacaan live.
            olt = await olt_repo.get_driver_columns(db, olt_id)
            if olt is None or not getattr(olt, "is_active", True):
                return
            async with _interfaces_lock(olt_id):
                await _list_interfaces_live(db, olt, force=False)
    except Exception:
        logger.warning(
            "Penyegaran latar belakang uplink OLT %s gagal",
            olt_id, exc_info=True)
    finally:
        _interfaces_refreshing.discard(olt_id)


async def list_interfaces(db: AsyncSession, olt_id: int, user: User,
                          force: bool = False) -> InterfacesOut:
    """Baris tab Uplink: potret bacaan terakhir tampil seketika,
    bacaan live menyusul di latar belakang (PRD 3.4.7).

    Bacaan CLI penuh memakan 7-60 detik (device
    menserialkan CLI), jadi tab tidak lagi menunggu sesi CLI
    setiap dibuka: potret terakhir dikembalikan beserta cap
    waktunya dan penyegaran berjalan di latar belakang bila
    potret lebih tua dari INTERFACES_REFRESH_AFTER_S. Baca
    ulang (force) tetap sinkron, tunduk jeda minimum antar
    bacaan live. OLT yang belum pernah terbaca membaca sinkron
    sekali. Scope selalu diperiksa sebelum potret dibaca.
    """
    # Baca live menyentuh perangkat: OLT nonaktif tidak disentuh sama
    # sekali (pola yang sama dengan job baca manual), dijawab 409.
    olt = await get_olt_for_action(db, olt_id, user)
    # Gerbang manager cermin router admin (putaran 154): bacaan
    # live membuka sesi CLI ke perangkat, bukan aksi role user.
    require_manager(user)
    # force bukan-bool ditolak di service (putaran 163, cermin
    # gerbang active_only/include_inactive): force="false" dari
    # pemanggil non-router adalah string truthy yang sebelumnya
    # melewati TTL cache seolah operator meminta bacaan paksa.
    if not isinstance(force, bool):
        raise ValidationAppError("force must be a boolean")
    snap = _snapshot_interfaces(olt)
    now = datetime.now(timezone.utc)
    # Scope pemanggil dibangun sekarang, sebelum bacaan live
    # meng-commit transaksi (putaran 320 A2): sesudah CLI 7-60
    # detik scope dinilai ulang dari objek Select ini, bukan
    # dari objek user yang sudah kedaluwarsa oleh commit.
    caller_scope = scope_olt_ids(user)
    if force:
        # Jeda minimum antar bacaan live (putaran 133): potret
        # yang baru berumur hitungan detik dikembalikan apa
        # adanya, loop force tidak membuka sesi CLI beruntun.
        if snap is not None and _snapshot_age_s(snap[1], now)\
                < INTERFACES_FORCE_MIN_GAP_S:
            return _interfaces_envelope(olt.id, snap[0], snap[1])
        async with _interfaces_lock(olt.id):
            snap = _snapshot_interfaces(olt)
            if snap is not None and _snapshot_age_s(
                    snap[1], datetime.now(timezone.utc))\
                    < INTERFACES_FORCE_MIN_GAP_S:
                return _interfaces_envelope(olt.id, snap[0], snap[1])
            return await _list_interfaces_live(
                db, olt, force=True, caller_scope=caller_scope,
                has_caller=True)
    if snap is not None:
        if _snapshot_age_s(snap[1], now) > INTERFACES_REFRESH_AFTER_S:
            _schedule_interfaces_refresh(olt.id)
        return _interfaces_envelope(olt.id, snap[0], snap[1])
    async with _interfaces_lock(olt.id):
        snap = _snapshot_interfaces(olt)
        if snap is not None:
            return _interfaces_envelope(olt.id, snap[0], snap[1])
        return await _list_interfaces_live(
            db, olt, force=False, caller_scope=caller_scope,
            has_caller=True)


async def _load_olt_driver_columns(db: AsyncSession, olt: Olt) -> Olt:
    """Baris OLT berkolom driver untuk bacaan live tab Uplink.

    Gerbang aksi (get_olt_for_action) sengaja tidak memuat
    kredensial driver: buka tab yang dilayani potret tidak
    boleh men-detoast kolom kredensial terenkripsi. Kolom
    driver baru dimuat di sini, sesaat sebelum bacaan live
    benar-benar berjalan (putaran 276 E). Baris yang tidak
    kembali (fake tes, baris hilang di antara gerbang dan
    bacaan) mempertahankan objek gerbang apa adanya, sama
    seperti bentuk lama yang meneruskan objek yang sama.
    Objek yang kolom drivernya sudah termuat (penyegaran latar
    memuatnya di muka) tidak dibaca ulang."""
    from sqlalchemy import inspect as _sa_inspect

    state = _sa_inspect(olt, raiseerr=False)
    if state is not None and "cli_password_enc" not in state.unloaded:
        return olt
    loaded = await olt_repo.get_driver_columns(db, olt.id)
    return loaded if loaded is not None else olt


async def _list_interfaces_live(db: AsyncSession, olt: Olt, force: bool = False,
                                caller_scope=None,
                                has_caller: bool = False) -> InterfacesOut:
    """Satu bacaan live Interfaces; pemanggil memegang kunci per OLT.

    Sesudah CLI selesai scope dinilai ulang sebelum potret
    disimpan/dikembalikan (putaran 320 A2): cek scope di awal
    list_interfaces mendahului sesi CLI 7-60 detik, jadi admin
    yang aksesnya dicabut, OLT-nya ditransfer, atau OLT-nya
    dihapus di tengah bacaan sebelumnya tetap menerima topologi
    uplink dan menulis potret+sinkron VLAN atas OLT yang sudah
    bukan miliknya. Jalur pemanggil user menilai ulang
    exists_active_share atas scope pemanggil; jalur latar tanpa
    pemanggil menilai OLT masih hidup dan aktif."""
    # Driver dibangun dari baris OLT (menyalin kredensial), lalu
    # transaksi murni baca ini diakhiri sebelum I/O perangkat
    # supaya koneksi pool tidak tertahan selama sesi CLI (E-02).
    # Stanza VLAN/mode/LACP dibaca live oleh driver pada bacaan
    # yang sama (2026-12-08): penggabungan cadangan konfigurasi
    # lama dibuang karena daftar VLAN dari cadangan bisa basi
    # dan tidak lengkap.
    olt = await _load_olt_driver_columns(db, olt)
    driver = build_driver(olt)
    await db.commit()
    # Baca live ini job baca: berjalan paralel tanpa kunci sesi tulis
    # (keputusan pemilik 2026-12-02, sama seperti job CLI baca di worker).
    # Sebelumnya endpoint ini mengambil kunci tulis advisory, sehingga tab
    # Uplink menjawab 409 setiap ada sesi tulis berjalan padahal bacaan
    # paralel aman. Perangkat yang menentukan batas sesinya: penolakan sesi
    # dijawab 409 yang jelas supaya UI mencoba lagi, bukan 502 generik.
    try:
        # Didaftarkan sebagai sesi baca live (kunci shared) supaya
        # worker melihatnya saat menilai penolakan sesi, sama
        # seperti refresh-ip. Kuncinya device_key perangkat yang
        # sama dengan probe worker: id mentah menghasilkan kunci
        # advisory berbeda sehingga pendaftaran ini tidak pernah
        # terlihat worker (terlewat saat kunci per perangkat
        # diperkenalkan).
        async with cli_read_session(device_key(
                getattr(olt, "host", None), getattr(olt, "id", None),
                getattr(olt, "cli_port", None),
                getattr(olt, "snmp_port", None))):
            rows = await driver.fetch_interfaces(force=force)
    except Exception as exc:
        if is_session_refusal(exc):
            raise ConflictError(
                "OLT refused a new read session; try again in a moment") from exc
        raise
    # Nilai ulang hak atas OLT ini sesudah CLI, sebelum potret
    # apa pun disimpan atau dikembalikan (putaran 320 A2).
    if has_caller:
        still_allowed = await olt_repo.exists_active_share(
            db, olt.id, caller_scope)
    else:
        still_allowed = await db.scalar(
            select(Olt.id).where(Olt.id == olt.id,
                                 Olt.deleted_at.is_(None),
                                 Olt.is_active.is_(True))) is not None
    if not still_allowed:
        raise NotFoundError(f"OLT {olt.id} not found")
    out = [InterfaceOut(**asdict(row)) for row in rows]
    fetched_at = datetime.now(timezone.utc)
    _store_interfaces(olt.id, out, fetched_at)
    # Potret persisten untuk buka tab berikutnya (termasuk
    # sesudah restart proses): ditulis dan di-commit lebih
    # dulu supaya kegagalan sinkron VLAN di bawah tidak
    # membuang potret yang sudah terbaca.
    olt.uplink_snapshot = [row.model_dump(mode="json") for row in out]
    olt.uplink_snapshot_at = fetched_at
    await db.commit()
    # Bacaan live yang stanzanya utuh sekalian menyinkronkan
    # keanggotaan port per VLAN ke DB (perangkat sumber
    # kebenaran): tab VLAN menampilkan port pembawa dari DB,
    # dan tanpa ini VLAN bawaan perangkat tampil kosong.
    # Stanza sebagian tidak menyimpulkan apa pun. Kegagalan
    # sinkron tidak menggagalkan bacaan tab Uplink itu
    # sendiri; sinkron inventaris berkala tetap mengejarnya.
    physical = [r for r in rows if r.kind == "physical"]
    if physical and all(r.stanza_read for r in rows):
        try:
            from app.drivers.zte_c320 import invert_uplink_stanzas
            from app.services.vlan_service import sync_vlan_uplink_ports

            stanzas = {
                r.name: {"tagged_vlans": r.tagged_vlans,
                         "untagged_vlans": r.untagged_vlans,
                         "lacp_group": r.lacp_group}
                for r in rows}
            inverted = invert_uplink_stanzas(stanzas)
            if inverted is not None:
                await sync_vlan_uplink_ports(
                    db, olt.id, inverted[0], inverted[1])
                await db.commit()
        except Exception:
            await db.rollback()
            logger.exception(
                "Sinkron port uplink VLAN OLT %s gagal; bacaan "
                "interfaces tetap dikembalikan", olt.id)
    return _interfaces_envelope(olt.id, [row.model_copy() for row in out],
                                fetched_at)


async def set_port_config(db: AsyncSession, olt_id: int, port: str, body: PortConfigRequest,
                          user: User) -> int:
    """Push auto-nego/speed/duplex satu port uplink lewat job (AGENTS.md: menyentuh
    device selalu lewat job, sama seperti VLAN uplink ports).

    Validasi DI ENQUEUE, bukan di worker: format port + kombinasi speed/duplex
    dicek dengan builder perintah driver yang sama (satu sumber aturan, DRY), dan
    port harus ada di daftar uplink terakhir yang diketahui device bila daftar
    itu sudah pernah tersinkron. Gagal validasi di sini = ValidationAppError, yang
    tidak pernah masuk queue — bukan job gagal yang di-retry.
    """
    olt = await get_olt_for_action(db, olt_id, user)
    olt_id = olt.id
    # Gerbang manager service cermin router admin (putaran 154):
    # cakupan 404 dinilai lebih dulu, lalu peran user ditolak 403
    # sebelum job tulis perangkat apa pun antre.
    require_manager(user)
    # Celah gate sebelumnya: set_port_config (enqueue maupun worker) tidak memanggil
    # ensure_writes_allowed, sehingga ALLOW_WRITE_COMMANDS=false tidak memblokirnya
    # padahal semua push VLAN/speed-profile diblokir. Diselaraskan dengan keduanya.
    ensure_writes_allowed()
    if not isinstance(port, str):
        # normalize_uplink_name atas bukan teks meledak
        # AttributeError 500 (putaran 139).
        raise ValidationAppError("Uplink port must be text")
    # Normalisasi hyphen/underscore di sisi enqueue: "gei-1/5/1" dan "gei_1/5/1"
    # adalah port yang sama; tanpa ini, port hyphen ditolak perbandingan daftar
    # uplink yang tersimpan (selalu bentuk "_"), padahal driver akan
    # menormalisasinya juga saat membangun perintah.
    port = normalize_uplink_name(port)
    try:
        build_port_config_commands(port, body.auto_nego, body.speed, body.duplex)
    except ValueError as exc:
        raise ValidationAppError(str(exc)) from exc
    # Daftar uplink tersimpan disaring sanitasi tampil yang sama
    # (_uplink_ports_out): bentuk korup bukan daftar terurai
    # menjadi kunci/karakter dan anggota bukan teks menjadi nama
    # port karangan pada pesan penolakan (putaran 145).
    known_uplinks = [normalize_uplink_name(p)
                     for p in _uplink_ports_out(olt.id, olt.uplink_ports)]
    if known_uplinks and port not in known_uplinks:
        raise ValidationAppError(
            f"Port {port} is not in this OLT's uplink list ({', '.join(known_uplinks)})")
    job = await job_service.enqueue(
        db, "set_port_config", olt_id=olt_id, created_by=user.id,
        payload={"port": port, "auto_nego": body.auto_nego, "speed": body.speed,
                 "duplex": body.duplex},
    )
    await log_activity(db, action="olt.set_port_config", entity_type="olt",
                       entity_id=str(olt_id), success=True, user_id=user.id, olt_id=olt_id,
                       job_id=job.id, after=body.model_dump(mode="json") | {"port": port})
    await db.commit()
    return job.id


async def push_port_config(db: AsyncSession, job: Job, driver) -> dict:
    """Worker: kirim konfigurasi port ke OLT, catat command mentah ke activity_logs.

    Pola sama vlan_service.push_ports: jejak CLI ikut ke job.result supaya tab Interfaces
    bisa menampilkannya baik saat sukses maupun gagal.
    """
    payload = job_payload(job)
    # Gate yang sama di worker: job yang antre sebelum gate enqueue ada (atau
    # flag dimatikan setelah enqueue) tetap tidak boleh menyentuh perangkat.
    ensure_writes_allowed()
    port = payload.get("port")
    if not isinstance(port, str) or not port.strip():
        raise ValidationAppError("uplink port must be text")
    if payload.get("auto_nego") not in ("enable", "disable"):
        raise ValidationAppError("auto_nego must be enable or disable")
    # Normalisasi sisi worker juga (job lama yang antre sebelum normalisasi
    # enqueue ada, atau payload dikirim API langsung dengan hyphen).
    payload = {**payload, "port": normalize_uplink_name(port)}
    # Validasi ulang di worker untuk job lama yang antre sebelum validasi enqueue
    # ada: ValueError di sini menjadi ValidationAppError (permanen, bukan retry).
    try:
        build_port_config_commands(payload["port"], payload["auto_nego"],
                                   payload.get("speed"), payload.get("duplex"))
    except ValueError as exc:
        raise ValidationAppError(str(exc)) from exc
    result = await driver.set_port_config(
        payload["port"], payload["auto_nego"], payload.get("speed"), payload.get("duplex")
    )
    await log_activity(db, action="olt.push_port_config", entity_type="olt",
                       entity_id=str(job.olt_id), success=result.success,
                       user_id=job.created_by, job_id=job.id, olt_id=job.olt_id,
                       raw_command=result.raw_command, raw_output=result.raw_output)
    if not result.success:
        # Commit kegagalan ter-fencing token klaim (putaran 293,
        # pola vlan_service._record): commit polos ikut
        # mempersistensikan job.result eksekusi zombie dan
        # menimpa result sukses klaim pengganti yang sudah
        # terminal. Nilai polos ditangkap sebelum rollback
        # fenced_log_commit supaya relog tidak membaca atribut
        # ORM kedaluwarsa.
        job_id, olt_id, created_by = job.id, job.olt_id, job.created_by

        async def _relog() -> None:
            await log_activity(
                db, action="olt.push_port_config", entity_type="olt",
                entity_id=str(olt_id), success=False,
                user_id=created_by, job_id=job_id, olt_id=olt_id,
                raw_command=result.raw_command,
                raw_output=result.raw_output)

        job.result = {"debug_log": debug_log(result)}
        await job_repo.fenced_log_commit(
            db, job_id, getattr(job, "started_at", None), _relog)
        raise result_error(result, "OLT rejected the command")
    return {"debug_log": debug_log(result), "port": payload["port"]}


async def set_pon_admin(db: AsyncSession, olt_id: int, slot: int, port: int,
                        enabled: bool, user: User,
                        confirm: bool = False) -> int:
    """Aktif/nonaktif admin port PON lewat job pon_port_admin.

    Perintah pemilik 2026-12-09. Validasi di enqueue: cakupan
    dan keberadaan port lewat _get_pon (404 jujur), peran
    manager, gerbang tulis, dan enabled boolean sejati (teks
    "true" dari payload langsung tidak boleh menjadi perintah
    shutdown karangan).
    """
    olt = await get_olt_for_action(db, olt_id, user)
    olt_id = olt.id
    require_manager(user)
    # Keberadaan PON dinilai sebelum gerbang tulis (putaran
    # 325 A325-5): bentuk lama menjawab PON hantu 403 berisi
    # keadaan konfigurasi global saat tulis mati, padahal
    # endpoint PON lain menjawab 404 untuk port yang sama.
    pon = await _get_pon(db, olt_id, slot, port, user)
    if not isinstance(enabled, bool):
        raise ValidationAppError("PON port admin state must be a boolean")
    ensure_writes_allowed()
    # Shutdown PON memutus seluruh ONU di port itu:
    # konfirmasi server wajib sesudah cakupan/keberadaan
    # dinilai (putaran 274), sama seperti reboot massal PON.
    if enabled is False and confirm is not True:
        raise ValidationAppError(
            "PON shutdown writes to the device: requires confirm=true")
    job = await job_service.enqueue(
        db, "pon_port_admin", olt_id=olt_id, created_by=user.id,
        payload={"pon_port_id": pon.id, "enabled": enabled},
    )
    await log_activity(db, action="olt.pon_admin", entity_type="olt",
                       entity_id=str(olt_id), success=True, user_id=user.id,
                       olt_id=olt_id, job_id=job.id,
                       after={"slot": pon.slot, "port": pon.port,
                              "enabled": enabled})
    await db.commit()
    return job.id


async def push_pon_admin(db: AsyncSession, job: Job, driver) -> dict:
    """Worker: shutdown/no shutdown port PON, simpan keadaan terbukti.

    admin_state dan oper_state baris PonPort hanya ditulis
    sesudah driver membuktikan keadaan dari bacaan ulang
    device; kegagalan driver tidak mengubah baris.
    """
    payload = job_payload(job)
    ensure_writes_allowed()
    pon_port_id = payload_id(payload.get("pon_port_id"), "pon_port_id")
    enabled = payload.get("enabled")
    if not isinstance(enabled, bool):
        raise ValidationAppError("PON port enabled must be a boolean")
    from sqlalchemy.orm import load_only

    from app.models.olt import PonPort

    # load_only (putaran 595): admin_state/oper_state dimutasi
    # ORM di bawah, kolom lain yang dibaca hanya identitas
    # OLT/slot/port; description/ifindex/max_onus dibuang.
    pon = await db.scalar(select(PonPort).options(load_only(
        PonPort.id, PonPort.olt_id, PonPort.slot, PonPort.port,
        PonPort.admin_state, PonPort.oper_state)).where(
        PonPort.id == pon_port_id))
    if pon is None or pon.olt_id != job.olt_id:
        raise NotFoundError(f"Port PON {pon_port_id} not found on this OLT")
    result = await driver.set_pon_admin(pon.slot, pon.port, enabled)
    await log_activity(db, action="olt.push_pon_admin", entity_type="olt",
                       entity_id=str(job.olt_id), success=result.success,
                       user_id=job.created_by, job_id=job.id, olt_id=job.olt_id,
                       raw_command=result.raw_command, raw_output=result.raw_output,
                       after={"slot": pon.slot, "port": pon.port,
                              "enabled": enabled})
    if not result.success:
        # Commit kegagalan ter-fencing token klaim (putaran 293,
        # pola push_port_config di atas): result zombie tidak
        # boleh menimpa result klaim pengganti.
        job_id, olt_id, created_by = job.id, job.olt_id, job.created_by
        slot, port_no = pon.slot, pon.port

        async def _relog() -> None:
            await log_activity(
                db, action="olt.push_pon_admin", entity_type="olt",
                entity_id=str(olt_id), success=False,
                user_id=created_by, job_id=job_id, olt_id=olt_id,
                raw_command=result.raw_command,
                raw_output=result.raw_output,
                after={"slot": slot, "port": port_no,
                       "enabled": enabled})

        job.result = {"debug_log": debug_log(result)}
        await job_repo.fenced_log_commit(
            db, job_id, getattr(job, "started_at", None), _relog)
        raise result_error(result, "OLT rejected the PON port admin command")
    from app.drivers.zte_c320 import parse_pon_oper_state

    pon.admin_state = "enabled" if enabled else "disabled"
    oper = parse_pon_oper_state(result.raw_output or "", pon.slot, pon.port)
    if oper is not None:
        pon.oper_state = oper
    elif not enabled:
        # Port nonaktif admin pasti protocol down (terverifikasi
        # live); bacaan oper yang tidak terparse tidak boleh
        # membiarkan oper_state lama "up" yang kini bohong.
        pon.oper_state = "down"
    return {"debug_log": debug_log(result), "slot": pon.slot,
            "port": pon.port, "enabled": enabled,
            "oper_state": pon.oper_state}


# Pemicu manual per-OLT idempoten (putaran 328 F328-2):
# klik kedua saat job sejenis masih antre/berjalan sudah
# memenuhi maksud operator (aksi yang diminta sedang
# berjalan), jadi job aktif itu dikembalikan untuk ditonton
# UI, bukan ditolak 409 yang menampilkan galat seolah aksi
# gagal dimulai. Berlaku semua tipe manual single-active:
# sinkron berkala, backup, test koneksi, dan simpan
# konfigurasi — job tulis per OLT memang serial, jadi save
# yang sedang berjalan menangkap running-config saat ia
# dieksekusi dan klik kedua tidak membutuhkan job kedua.
_REUSE_ACTIVE_SYNC = {
    "sync_unconfigured", "sync_onu_status", "sync_onu_optical", "sync_olt_metrics",
    "test_connection", "save_olt_config", "backup_olt_config",
}


# Tipe job OLT yang di router hanya boleh manager (olts.py admin);
# sync_unconfigured/sync_onu_status boleh role user (onus.py).
# Gerbang per tipe di service cermin onu_service.enqueue_onu_job
# (putaran 154).
MANAGER_OLT_JOBS = frozenset({
    "test_connection", "sync_olt_metrics", "save_olt_config",
    "backup_olt_config"})

# Allowlist tipe job pintu manual per-OLT (putaran 160):
# job_service.enqueue hanya memeriksa enum + handler, jadi tipe
# per-ONU (delete_onu, authorize_onu, ...) sebelumnya bisa
# diantrekan tanpa onu_id lewat fungsi ini dan baru gagal di
# worker. Job berkala scheduler tidak lewat pintu ini.
OLT_JOB_TYPES = frozenset({
    "sync_unconfigured", "sync_onu_status",
}) | MANAGER_OLT_JOBS


async def enqueue_olt_job(db: AsyncSession, olt_id: int, job_type: str, user: User) -> int:
    # Aksi manual (test/refresh/backup) ditolak untuk OLT nonaktif; anti-pileup
    # untuk tipe yang sama ada di job_service.enqueue.
    olt = await get_olt_for_action(db, olt_id, user)
    olt_id = olt.id
    # Sesudah resolusi scope supaya OLT di luar cakupan tetap
    # 404, bukan 422 yang membocorkan daftar tipe job.
    if not isinstance(job_type, str) or job_type not in OLT_JOB_TYPES:
        raise ValidationAppError(
            f"Unknown OLT job type: {short_repr(job_type)}")
    if job_type in MANAGER_OLT_JOBS:
        require_manager(user)
    # Gerbang tulis save-config sesudah scope, allowlist, dan
    # peran (putaran 324 F): bentuk lama menilai
    # allow_write_commands sebelum get_olt_for_action,
    # sehingga OLT hantu/tenant lain menjawab 403 berisi
    # keadaan konfigurasi global, bukan 404 kontrak scope,
    # dan urutan galatnya menyimpang dari jalur tulis
    # saudara (set_pon_admin menilai scope+peran dulu).
    if job_type == "save_olt_config" and not settings.allow_write_commands:
        raise ForbiddenError(
            "ALLOW_WRITE_COMMANDS=false: write commands to the OLT are disabled")
    try:
        # Sinkron manual operator = rekonsiliasi penuh (mode ringan
        # hanya untuk siklus berkala).
        payload = {"full": True} if job_type == "sync_olt_metrics" else None
        job = await job_service.enqueue(db, job_type, olt_id=olt_id, created_by=user.id,
                                        payload=payload)
    except ConflictError:
        if job_type not in _REUSE_ACTIVE_SYNC:
            raise
        # Pakai-ulang hanya untuk konflik anti-tumpuk. Enqueue juga
        # bisa konflik karena OLT dinonaktifkan/dihapus di bawah
        # kunci sesudah cek awal: mengembalikan job sinkron lama di
        # sana berarti menjawab 202 untuk OLT nonaktif. Verifikasi
        # ulang gerbang yang sama sebelum memakai ulang (putaran 55).
        await get_olt_for_action(db, olt_id, user)
        if job_type == "save_olt_config" and not settings.allow_write_commands:
            # Gerbang tulis dimatikan di antara cek awal dan
            # konflik: jangan jawab 202 menunjuk job save
            # untuk pemanggil yang kini tidak boleh menulis.
            raise ForbiddenError(
                "ALLOW_WRITE_COMMANDS=false: write commands to the OLT are disabled")
        active_id = await job_repo.active_id_for_olt(db, olt_id, job_type)
        if active_id is None:
            raise
        if job_type == "sync_olt_metrics":
            # Klik manual meminta rekonsiliasi penuh: job metrik
            # ringan aktif tidak memenuhinya (putaran 110). Job
            # penuh aktif dipakai ulang; job ringan yang masih
            # pending dinaikkan payload-nya menjadi penuh; job
            # ringan yang sudah running tidak bisa diubah, jadi
            # konflik jujur ber-active_job_id, bukan 202 sukses
            # palsu menunjuk job ringan.
            # Hanya payload + status yang dinilai di bawah;
            # db.get entitas penuh ikut menarik result JSONB
            # job aktif hanya untuk dibuang (putaran 597).
            active = (await db.execute(
                select(Job.payload, Job.status)
                .where(Job.id == active_id))).first()
            payload = getattr(active, "payload", None)
            if isinstance(payload, dict) and payload.get("full") is True:
                return active_id
            if getattr(active, "status", None) == "pending":
                upgraded = {**(payload if isinstance(payload, dict)
                               else {}), "full": True}
                result = await db.execute(
                    update(Job).where(Job.id == active_id,
                                      Job.status == "pending")
                    .values(payload=upgraded))
                if result.rowcount:
                    await db.commit()
                    return active_id
            raise ConflictError(
                "A light metrics job is running; the full sync "
                "has not started yet, try again after that job finishes",
                extra={"active_job_id": active_id})
        return active_id
    await db.commit()
    return job.id

async def sync_status(db: AsyncSession, olt_id: int, user: User) -> OltSyncStatus:
    """Progres rantai sinkron otomatis, murni baca: GET tidak menulis dan
    tidak mengantre job. Pemajuan rantai hanya dari tick worker
    (advance_active_chains tiap 5 detik), jadi peran baca pun tidak bisa
    mengubah keadaan lewat endpoint ini.
    """
    # Id ketat seperti get_olt (putaran 121): jalur ini membaca
    # repo langsung tanpa melewati get_olt.
    olt_id = payload_id(olt_id, "olt_id")
    # Hanya (id, created_at) yang dibaca status_payload: entitas
    # penuh per poll 3 detik adalah kerja buang (putaran 72 E).
    # Record rantai ikut statement identitas yang sama lewat
    # outer join settings (putaran 528): poll tidak lagi
    # membayar db.get(Setting) kedua sesudahnya. Scope/404
    # sama dengan get_olt, validasi record satu definisi
    # parse_chain_record dengan jalur _load worker.
    identity = await olt_repo.get_active_identity_with_setting(
        db, olt_id, scope_olt_ids(user),
        f"{olt_onboarding.KEY_PREFIX}{olt_id}")
    if identity is None:
        raise NotFoundError(f"OLT {olt_id} not found")
    record = olt_onboarding.parse_chain_record(identity[2])
    return OltSyncStatus(**olt_onboarding.status_payload(
        identity[0], identity[1], record))

async def sync_all(db: AsyncSession, olt_id: int, user: User) -> OltSyncStatus:
    """Tombol "Sinkron ulang semua": rantai yang sama, idempoten (rantai yang masih
    jalan dikembalikan apa adanya, tanpa job kedua).
    """
    olt = await get_olt_for_action(db, olt_id, user)
    olt_id = olt.id
    # Gerbang manager cermin router admin (putaran 154): rantai
    # sinkron penuh bukan aksi role user.
    require_manager(user)
    record = await olt_onboarding.start_chain(db, olt_id, trigger="manual",
                                              created_by=user.id)
    await log_activity(db, action="olt.sync_all", entity_type="olt", entity_id=str(olt_id),
                       success=True, user_id=user.id, olt_id=olt_id,
                       after={"state": record["state"]})
    await db.commit()
    return OltSyncStatus(**olt_onboarding.status_payload(
        olt.id, olt.created_at, record))

async def list_pon_ports(db: AsyncSession, olt_id: int, user: User) -> list[PonPortOut]:
    # Gerbang keberadaan/scope dan agregat PON satu statement
    # (putaran 537 E, pola sync-status 528/olt-access 534):
    # gerbang lama hanya membaca max_onu_per_port dari baris OLT
    # yang sudah di-join agregatnya. Id dinilai ketat payload_id
    # yang sama dengan get_olt_gate (putaran 154).
    olt_id = payload_id(olt_id, "olt_id")
    found = await olt_repo.list_pon_ports_scoped(
        db, olt_id, scope_olt_ids(user))
    if found is None:
        raise NotFoundError(f"OLT {olt_id} not found")
    max_onu_per_port, rows = found
    return _pon_ports(max_onu_per_port, rows)

def _pon_ports(max_onu_per_port: int, rows) -> list[PonPortOut]:
    return [
        PonPortOut(id=pon.id, slot=pon.slot, port=pon.port, ifindex=pon.ifindex,
                   oper_state=pon.oper_state, onu_count=count,
                   capacity=pon.max_onus or max_onu_per_port,
                   last_sync_at=pon.last_sync_at,
                   description=pon.description, admin_state=pon.admin_state,
                   tx_power_dbm=float(pon.tx_power_dbm) if pon.tx_power_dbm is not None else None,
                   temperature_c=float(pon.temperature_c) if pon.temperature_c is not None else None,
                   online_count=online, avg_rx_dbm=avg_rx, max_onus=pon.max_onus,
                   used_index_count=used)
        for pon, count, online, avg_rx, used in rows
    ]


async def _get_pon(db: AsyncSession, olt_id: int, slot: int, port: int, user: User):
    olt = await get_olt_gate(db, olt_id, user)
    olt_id = olt.id
    # slot/port mentah sebelumnya masuk query apa adanya: True
    # menyamar slot 1 dan teks meledak galat tipe (putaran 139);
    # update_pon_port sudah menggerbang, jalur lain belum.
    slot = payload_int(slot, "slot", 0, 2147483647)
    port = payload_int(port, "port", 0, 2147483647)
    pon = await olt_repo.get_pon_port(db, olt_id, slot, port)
    if pon is None:
        raise NotFoundError(f"Port PON {slot}/{port} not found on this OLT")
    return pon


async def _pon_capacity_facts(db: AsyncSession, pon_id: int) -> tuple[int, int | None]:
    """(jumlah ONU aktif, ONU ID terbesar) satu PON dalam satu query:
    cek lantai kapasitas override dulu menembak count lalu max
    sebagai dua query atas himpunan baris yang sama persis (E-12
    sisa putaran 48). Kedua agregat membaca saringan yang sama
    (pon_port_id + belum terhapus), jadi hasilnya identik."""
    from sqlalchemy import func, select

    from app.models.onu import Onu

    # count(pon_port_id) bukan count(id): indeks unik parsial
    # uq_onu_ponport_index (pon_port_id, onu_index) WHERE
    # deleted_at IS NULL melayani hitungan dan max sekaligus
    # secara index-only, sedangkan count(id) memaksa kunjungan
    # heap per ONU PON (putaran 87 E).
    count, max_index = (await db.execute(
        select(func.count(Onu.pon_port_id), func.max(Onu.onu_index)).where(
            Onu.pon_port_id == pon_id, Onu.deleted_at.is_(None)))).one()
    return int(count or 0), (int(max_index) if max_index is not None else None)


async def _check_pon_capacity_floor(db: AsyncSession, olt: Olt,
                                    pon=None, new_max_onus: int | None = None,
                                    new_default: int | None = None) -> None:
    """Kapasitas PON tidak boleh diturunkan di bawah ONU yang sudah ada.

    Pola yang sama dengan guard ratio splitter: kapasitas adalah batas
    keras penempatan (authorize/move menolak PON penuh), jadi
    menurunkannya di bawah isi saat ini diam-diam membuat PON
    over-capacity dan tampilan beban berbohong. `pon`+`new_max_onus`
    untuk override satu PON; `new_default` untuk max_onu_per_port OLT
    (hanya PON tanpa override yang diatur default itu)."""
    if pon is not None:
        if new_max_onus is None:
            return
        # Satu query untuk jumlah + ONU ID terbesar; urutan cek
        # dipertahankan (jumlah dulu) supaya pesan galat yang sama
        # yang dilaporkan bila keduanya melanggar.
        count, max_index = await _pon_capacity_facts(db, pon.id)
        if count > new_max_onus:
            raise ConflictError(
                f"PON capacity {pon.slot}/{pon.port} ({new_max_onus}) is smaller "
                f"than {count} ONUs already on this PON; "
                "move the ONUs first before lowering the capacity")
        # Jumlah saja tidak cukup: satu ONU di index 100 lolos
        # penurunan ke 50 bila hanya jumlah yang dibandingkan.
        if max_index is not None and max_index > new_max_onus:
            raise ConflictError(
                f"PON capacity {pon.slot}/{pon.port} ({new_max_onus}) is smaller "
                f"than the largest existing ONU ID ({max_index}); "
                "move the ONUs first before lowering the capacity")
        return
    if new_default is None:
        return
    # Kunci semua baris PON OLT ini berurutan id sebelum menghitung:
    # klaim index authorize (enqueue eksplisit dan worker auto-pick)
    # mengunci baris PON yang sama, jadi hitungan lantai tidak bisa
    # membaca keadaan sebelum klaim bersamaan commit lalu menurunkan
    # default di bawah klaim itu.
    from sqlalchemy import select

    from app.models.olt import PonPort as _PonPort

    await db.execute(select(_PonPort.id).where(_PonPort.olt_id == olt.id)
                     .order_by(_PonPort.id).with_for_update())
    # Satu query gabungan (jumlah + ONU ID terbesar per PON)
    # menggantikan list_pon_ports + _pon_max_indexes; urutan
    # slot/port dan urutan cek per PON tidak berubah.
    rows = await olt_repo.pon_capacity_rows(db, olt.id)
    for row_pon, count, max_index in rows:
        if row_pon.max_onus is None and count > new_default:
            raise ConflictError(
                f"max_onu_per_port ({new_default}) is smaller than {count} ONU "
                f"on PON {row_pon.slot}/{row_pon.port}; move the ONUs first "
                "or give that PON its own capacity before lowering the default")
        if row_pon.max_onus is None:
            if max_index is not None and max_index > new_default:
                raise ConflictError(
                    f"max_onu_per_port ({new_default}) is smaller than the largest ONU ID "
                    f"({max_index}) on PON {row_pon.slot}/{row_pon.port}; "
                    "move the ONUs first or give that PON its own "
                    "capacity before lowering the default")


async def update_pon_port(db: AsyncSession, olt_id: int, slot: int, port: int,
                          body: PonPortUpdate, user: User) -> PonPortOut:
    """Configure port PON: max_onus disimpan sebagai metadata aplikasi;
    field device dijawab 501 (perintah CLI belum terverifikasi)."""
    # Cakupan dicek lebih dulu: OLT di luar scope / PON tidak ada harus
    # menjawab 404, bukan 501 yang membocorkan keberadaan endpoint untuk
    # sumber daya yang tidak boleh dilihat pemanggil. OLT diambil
    # sekali di sini dan dipakai ulang cabang max_onus (putaran 72
    # E: bentuk lama mengambilnya tiga kali dalam satu permintaan
    # lewat _get_pon, cabang max_onus, dan baca-balik akhir).
    olt = await get_olt_gate(db, olt_id, user)
    olt_id = olt.id
    slot = payload_int(slot, "slot", 0, 2147483647)
    port = payload_int(port, "port", 0, 2147483647)
    pon = await olt_repo.get_pon_port(db, olt_id, slot, port)
    if pon is None:
        raise NotFoundError(f"Port PON {slot}/{port} not found on this OLT")
    # Gerbang manager sesudah cek cakupan/keberadaan (urutan
    # 404-sebelum-501 yang sudah ada): OLT di luar scope dan PON
    # tidak ada tetap 404, PON nyata milik role user dijawab 403
    # cermin router admin, bukan 501 (putaran 115).
    require_manager(user)
    if body.admin_state is not None:
        # Admin state kini terverifikasi CLI-nya (2026-12-09) tetapi
        # mengubah perangkat selalu lewat job: PATCH sinkron ini
        # menunjuk endpoint job-nya, bukan mengantre diam-diam.
        raise NotSupportedError(
            "PON port admin state is changed via POST "
            "/olts/{id}/pon-ports/{slot}/{port}/admin (job pon_port_admin)")
    if body.range_m is not None or body.rogue_detect is not None:
        raise NotSupportedError(
            "PON port device configuration (range, rogue ONU detect) "
            "has not been verified against CLI commands on a real device")
    if "max_onus" in body.model_fields_set and body.max_onus is not None:
        # max_onus dinilai ketat sebelum kunci/perbandingan lantai:
        # True menjadi 1, 9999 tersimpan, dan teks meledak
        # TypeError pada perbandingan kapasitas (putaran 139).
        body.max_onus = payload_int(body.max_onus, "max_onus", 1, 256)
    if "max_onus" in body.model_fields_set:
        # null eksplisit = kembali ke kapasitas default OLT; field
        # tidak dikirim = tidak berubah. Keduanya dulu sama-sama
        # diam-diam mempertahankan nilai lama.
        # Kunci baris OLT dulu lalu baris PON selama cek lantai +
        # tulis (urutan yang sama dengan jalur settings, jadi tidak
        # deadlock): worker authorize mengunci baris PON yang sama
        # saat pick index, dan mengosongkan override menilai lantai
        # terhadap default OLT yang dibaca ulang di bawah kunci
        # OLT. Bentuk lama mengambil default dari potret get_olt
        # sebelum kunci: penurunan default yang commit di antaranya
        # (cek lantainya melewati PON ber-override ini) membuat
        # pengosongan lolos terhadap default basi dan PON diam-diam
        # over-capacity (putaran 109).
        from sqlalchemy import select as _select

        from app.models.olt import PonPort as _PonPort

        locked_olt = await olt_repo.lock_olt(db, olt_id)
        _require_locked_olt_alive(locked_olt, olt_id)
        if locked_olt is not None:
            olt = locked_olt
        locked = await db.scalar(_select(_PonPort).where(
            _PonPort.id == pon.id).with_for_update()
            .execution_options(populate_existing=True))
        if locked is not None:
            pon = locked
        # Mengosongkan override berarti kapasitas efektif menjadi
        # default OLT: lantai dicek terhadap nilai efektif itu, bukan
        # dilewati, supaya PON tidak diam-diam over-capacity. Nilai
        # yang tidak berubah tidak dinilai (putaran 115): PON hasil
        # adopsi di atas kapasitasnya tidak memblokir PATCH no-op.
        effective = body.max_onus if body.max_onus is not None else olt.max_onu_per_port
        if pon.max_onus != body.max_onus:
            await _check_pon_capacity_floor(db, olt, pon=pon, new_max_onus=effective)
        if pon.max_onus == body.max_onus:
            # Pengguna disegarkan: get_olt di bawah membaca
            # user.role lewat cek scope sesudah rollback ini.
            await db.rollback()
            await _refresh_actor(db, user)
        else:
            pon.max_onus = body.max_onus
            await log_activity(db, action="olt.pon_max_onus", entity_type="olt",
                               entity_id=str(olt_id), success=True, user_id=user.id,
                               olt_id=olt_id, after={"slot": slot, "port": port,
                                                     "max_onus": body.max_onus})
            await db.commit()
    olt = await get_olt_gate(db, olt_id, user)
    # Baca-balik satu PON saja (putaran 72 E): agregat semua PON
    # OLT untuk mengembalikan satu PonPortOut adalah kerja buang.
    row = await olt_repo.pon_port_row(db, olt_id, slot, port)
    if row is None:
        raise NotFoundError(f"Port PON {slot}/{port} not found on this OLT")
    return _pon_ports(olt.max_onu_per_port, [row])[0]


async def pon_change_zone(db: AsyncSession, olt_id: int, slot: int, port: int,
                          body: PonZoneChange, user: User) -> PonBulkResult:
    """Pindahkan semua ONU aktif di satu port PON ke zone lain (data aplikasi;
    zone adalah master Nexfiber, bukan konfigurasi device)."""
    from sqlalchemy import func, select, update

    from app.models.onu import Onu
    from app.models.zone import Zone

    pon = await _get_pon(db, olt_id, slot, port, user)
    # Nilai kanonis dari baris PON terverifikasi cakupan: kunci
    # OLT dan log di bawah tidak memakai slot/port/olt_id mentah
    # pemanggil (putaran 154). Gerbang manager cermin router
    # admin sesudah cakupan 404 dinilai.
    olt_id, slot, port = pon.olt_id, pon.slot, pon.port
    require_manager(user)
    # Kunci baris OLT lebih dulu (urutan global OLT -> PonPort ->
    # splitter -> ONU, sama dengan fase tulis sinkron): tanpa ini
    # transaksi ini mengunci PonPort/splitter/ONU lalu bisa
    # menunggu baris OLT yang dipegang fase sinkron yang menunggu
    # baris PonPort ini (kelas deadlock produksi 2026-12-07).
    # Sesudah _get_pon supaya cakupan 404 tetap dinilai lebih dulu.
    _require_locked_olt_alive(await olt_repo.lock_olt(db, olt_id), olt_id)
    # Kunci baris PON + splitter terpasang selama cek invariant +
    # update massal (D5): update_splitter mengunci baris splitter
    # yang sama, jadi zone splitter tidak bisa berpindah di antara
    # cek mismatched dan UPDATE ONU di bawah.
    from app.models.olt import PonPort as _PonPort

    await db.scalar(select(_PonPort.id).where(
        _PonPort.id == pon.id).with_for_update())
    from app.models.splitter import Splitter as _Splitter

    await db.execute(
        select(_Splitter.id).join(Onu, Onu.splitter_id == _Splitter.id)
        .where(Onu.pon_port_id == pon.id, Onu.deleted_at.is_(None))
        .with_for_update())
    # Zone tidak punya kolom deleted_at (hapus zone = hard-delete setelah
    # cek pemakaian di master_data_service); cek lama `zone.deleted_at`
    # meledak AttributeError sehingga endpoint ini selalu 500. Scope
    # pemilik sama dengan master_data_service._zone_for_write: Admin hanya
    # boleh memindahkan ONU ke zone miliknya, di luar scope = 404.
    if body.zone_id is not None:
        # True sebelumnya memindahkan semua ONU PON ke zone 1 dan
        # teks meledak galat tipe (putaran 139).
        body.zone_id = payload_id(body.zone_id, "zone_id")
        # Zone dikunci FOR SHARE sesudah kunci OLT/PonPort/
        # splitter di atas (putaran 320 A5, pola
        # master_data_service._zone_for_write): db.get tanpa
        # kunci membiarkan hapus zone bersamaan (FOR UPDATE +
        # probe pemakaian) commit di antara cek ini dan UPDATE
        # ONU, sehingga UPDATE menabrak FK dan menjawab 409
        # generik yang menyesatkan. delete_zone hanya mengunci
        # baris zone, jadi kunci SHARE sesudah kunci PON ini
        # tidak membentuk siklus; yang menunggu menilai ulang
        # keberadaan/pemilik dari baris terkunci (404 jujur).
        zone = await db.scalar(
            select(Zone).where(Zone.id == body.zone_id)
            .with_for_update(read=True)
            .execution_options(populate_existing=True))
        owner = owner_scope_id(user)
        if zone is None or (owner is not None and zone.owner_id != owner):
            raise NotFoundError("Zone not found")
    # ONU yang splitter-nya ber-zone lain tidak boleh ikut berpindah:
    # sesudah pindah, zone ONU dan zone splitter-nya menyimpang
    # (invariant yang sama dijaga update_splitter dari arah sebaliknya).
    # Melepas zone (null) sama: splitter ber-zone apa pun menghalangi.
    from app.models.splitter import Splitter

    mismatch_cond = (Splitter.zone_id.is_not(None) if body.zone_id is None
                     else Splitter.zone_id != body.zone_id)
    mismatched = await db.scalar(
        select(func.count(Onu.id)).join(Splitter, Onu.splitter_id == Splitter.id)
        .where(Onu.pon_port_id == pon.id, Onu.deleted_at.is_(None),
               Splitter.zone_id.is_not(None), mismatch_cond))
    if mismatched:
        raise ConflictError(
            f"{mismatched} ONUs on this PON use a splitter in another zone; "
            "move the splitter or the ONUs first before changing the PON zone")
    # Hanya baris yang zone-nya benar-benar berubah yang dihitung:
    # rowcount UPDATE polos menghitung baris cocok walau zone sudah
    # sama, sehingga affected dan log mengklaim perpindahan yang
    # tidak terjadi untuk ONU yang memang sudah di zone tujuan.
    changed_cond = (Onu.zone_id.is_not(None) if body.zone_id is None
                    else Onu.zone_id.is_distinct_from(body.zone_id))
    result = await db.execute(
        update(Onu).where(Onu.pon_port_id == pon.id, Onu.deleted_at.is_(None),
                          changed_cond)
        .values(zone_id=body.zone_id))
    await log_activity(db, action="olt.pon_change_zone", entity_type="olt",
                       entity_id=str(olt_id), success=True, user_id=user.id,
                       olt_id=olt_id, after={"slot": slot, "port": port,
                                             "zone_id": body.zone_id,
                                             "affected": result.rowcount or 0})
    await db.commit()
    return PonBulkResult(affected=result.rowcount or 0,
                         updated_onus=result.rowcount or 0)


async def _reboot_onus(db: AsyncSession, olt_id: int, user: User,
                       slot: int | None, port: int | None,
                       confirm: bool = False) -> PonBulkResult:
    """Antre job reboot_onu yang sudah ada untuk ONU aktif terpilih; job per
    ONU yang sudah antre dilewati (indeks anti-numpuk), bukan gagal total."""
    # Konfirmasi server sesudah scope/keberadaan dinilai pemanggil
    # (putaran 265): reboot massal tanpa confirm=true tidak
    # mengantre job apa pun.
    if confirm is not True:
        raise ValidationAppError(
            "Bulk reboot writes to the devices: requires confirm=true")
    from sqlalchemy import select

    from app.models.olt import PonPort
    from app.models.onu import Onu

    # Gate yang sama dengan reboot satuan: writes mati menolak di
    # muka, dan hanya ONU ter-provisioning (config_state success +
    # index) yang diantrekan. ONU online ber-config_state failed
    # ditolak gate satuan, jadi massal tidak boleh meloloskannya.
    ensure_writes_allowed()
    # Antre job reboot untuk OLT nonaktif ditolak di muka (409), bukan
    # job yang lalu dibatalkan worker satu per satu.
    olt = await get_olt_for_action(db, olt_id, user)
    olt_id = olt.id
    # Reboot massal satu PON/slot adalah aksi manager (router
    # admin); reboot satuan tetap boleh role user lewat jalur
    # ONU-nya sendiri (putaran 154).
    require_manager(user)
    if slot is not None:
        slot = payload_int(slot, "slot", 0, 2147483647)
    if port is not None:
        port = payload_int(port, "port", 0, 2147483647)
    # Hanya id yang dipakai antrean di bawah: entitas penuh ikut
    # menarik kredensial terenkripsi dan JSONB per ONU untuk satu
    # slot/PON penuh (putaran 21).
    stmt = (select(Onu.id).join(PonPort, Onu.pon_port_id == PonPort.id)
            .where(PonPort.olt_id == olt_id, Onu.deleted_at.is_(None),
                   Onu.status == "online", Onu.onu_index.is_not(None),
                   Onu.config_state == "success"))
    if slot is not None:
        stmt = stmt.where(PonPort.slot == slot)
    if port is not None:
        stmt = stmt.where(PonPort.port == port)
    onus = list((await db.execute(stmt)).scalars().all())
    # Antre massal dalam statement konstan (putaran 72 E): loop
    # enqueue() per ONU mengulang kunci OLT + probe pasangan +
    # savepoint INSERT per ONU (sekitar 9 statement x sampai 2.048
    # ONU satu slot). enqueue_many_onu mempertahankan semantiknya:
    # ONU berjob reboot aktif dilewati, pasangan menyimpang
    # menggagalkan permintaan.
    # Penanda bulk di payload (putaran 236 C5): reboot massal
    # adalah aksi manager, reboot satuan boleh User, dan keduanya
    # bertipe reboot_onu yang sama. Tanpa penanda, recheck peran
    # worker tidak bisa membedakannya dan reboot massal milik
    # Admin yang turun peran berjalan dengan wewenang basi.
    job_ids = await job_service.enqueue_many_onu(
        db, "reboot_onu", olt_id=olt_id, onu_ids=onus,
        payload={"bulk": True},
        created_by=user.id)
    await log_activity(db, action="olt.pon_reboot_onus", entity_type="olt",
                       entity_id=str(olt_id), success=True, user_id=user.id,
                       olt_id=olt_id, after={"slot": slot, "port": port,
                                             "jobs": len(job_ids)})
    await db.commit()
    return PonBulkResult(affected=len(job_ids), job_ids=job_ids,
                         queued=len(job_ids),
                         skipped=len(onus) - len(job_ids))


async def pon_reboot_onus(db: AsyncSession, olt_id: int, slot: int, port: int,
                          user: User, confirm: bool = False) -> PonBulkResult:
    pon = await _get_pon(db, olt_id, slot, port, user)
    return await _reboot_onus(db, pon.olt_id, user, pon.slot, pon.port,
                              confirm=confirm)


async def slot_reboot_onus(db: AsyncSession, olt_id: int, slot: int,
                           user: User, confirm: bool = False) -> PonBulkResult:
    # Slot yang tidak ada adalah 404, bukan sukses 0 job: varian PON
    # sudah mengecek keberadaan port lewat _get_pon.
    olt = await get_olt_gate(db, olt_id, user)
    olt_id = olt.id
    slot = payload_int(slot, "slot", 0, 2147483647)
    from sqlalchemy import func, select

    from app.models.olt import PonPort

    exists = await db.scalar(select(func.count(PonPort.id)).where(
        PonPort.olt_id == olt_id, PonPort.slot == slot))
    if not exists:
        raise NotFoundError(f"Slot {slot} not found on this OLT")
    return await _reboot_onus(db, olt_id, user, slot, None, confirm=confirm)


async def card_reboot(db: AsyncSession, olt_id: int, slot: int, user: User) -> None:
    olt = await get_olt_cards(db, olt_id, user)
    slot = payload_int(slot, "slot", 0, 2147483647)
    # Slot yang tidak ada adalah 404, bukan 501 (putaran 211,
    # pola slot_reboot_onus dan update_pon_port): 501 berarti
    # "kartu ada, sintaksnya belum terbukti". Keberadaan dinilai
    # dari baris PonPort slot itu atau daftar kartu perangkat
    # (kartu kontrol tidak punya PonPort).
    from sqlalchemy import func, select

    from app.models.olt import PonPort

    pon_exists = await db.scalar(select(func.count(PonPort.id)).where(
        PonPort.olt_id == olt.id, PonPort.slot == slot))
    card_exists = any(
        card.slot == slot for card in _cards_out(olt.id, olt.cards))
    if not pon_exists and not card_exists:
        raise NotFoundError(f"Slot {slot} not found on this OLT")
    raise NotSupportedError(
        "OLT card reboot has not been verified against CLI commands on a real device")


async def create_lag(db: AsyncSession, olt_id: int, user: User) -> None:
    await get_olt_gate(db, olt_id, user)
    raise NotSupportedError(
        "Uplink LAG creation has not been verified against CLI commands on a real device")

def _uplink_ports_out(olt_id: int, raw: object) -> list[str]:
    """Sanitasi JSONB uplink_ports: hanya nama port uplink sah.

    Pola _cards_out: baris korup hasil edit manual DB (item angka/
    null/objek, atau bentuk bukan list) sebelumnya diteruskan mentah
    ke OltDetail list[str] sehingga Detail OLT menjawab 422 untuk
    OLT yang sehat. Item rusak dilewati dengan log peringatan.

    Teks bukan nama port juga item rusak (putaran 423, pola map
    VLAN putaran 420): driver hanya menyimpan hasil
    validate_uplink_name, jadi deskripsi operator/kosong/perintah
    dari baris korup tampil sebagai port uplink dan membuat
    known_uplinks set_port_config/set_vlan_ports tidak kosong
    sehingga port sah mana pun ditolak 422. Nama dinilai validator
    yang sama dengan jalur tulis/driver; dua ejaan port yang sama
    runtuh ke satu bentuk kanonis.

    Panjang array JSONB tidak dibatasi constraint DB, jadi
    pemeriksaan duplikat memakai set (bukan `in` atas list yang
    kuadratik) dan entri yang dilewati diringkas satu warning
    berhitungan, bukan satu warning ber-repr utuh per entri:
    baris korup raksasa tidak boleh membanjiri journal pada
    tiap GET Detail OLT (putaran 437 E). Nama sah pun
    berplafon MAX_UPLINK_PORTS (putaran 472, batas yang sama
    dengan potret interfaces): kombinasi nama sah jauh
    melampaui jumlah port fisik sasis mana pun, jadi tanpa
    plafon respons Detail OLT dan set known_uplinks tumbuh
    mengikuti JSONB korup. Ekor sesudah plafon tidak dinilai
    lagi karena keluaran tidak bisa berubah."""
    if not isinstance(raw, list):
        if raw:
            logger.warning(
                "Daftar port uplink OLT %s tidak berbentuk list, diabaikan",
                olt_id)
        return []
    out: list[str] = []
    seen: set[str] = set()
    invalid = duplicate = overflow = 0
    first_skipped = None
    for index, item in enumerate(raw):
        if len(out) >= MAX_UPLINK_PORTS:
            overflow = len(raw) - index
            if first_skipped is None:
                first_skipped = item
            break
        try:
            canonical = validate_uplink_name(item)
        except ValueError:
            invalid += 1
            if first_skipped is None:
                first_skipped = item
            continue
        if canonical in seen:
            duplicate += 1
            if first_skipped is None:
                first_skipped = item
            continue
        seen.add(canonical)
        out.append(canonical)
    if invalid or duplicate or overflow:
        logger.warning(
            "Port uplink OLT %s dilewati: %s bukan nama port sah, "
            "%s ganda sesudah kanonisasi, %s melewati plafon "
            "(contoh pertama: %s)",
            olt_id, invalid, duplicate, overflow,
            short_repr(first_skipped))
    return out


def _cards_parsed(olt_id: int, cards: object) -> tuple[list[OltCardOut], int]:
    """Validasi kartu JSONB satu-satu; kartu rusak dilewati, bukan 500.

    Mengembalikan (kartu sah, jumlah yang dilewati) supaya
    pemanggil bisa membedakan daftar kosong karena belum
    terbaca dari daftar kosong karena semua kartu terbaca
    tidak valid (putaran 322). Bentuk bukan list yang berisi
    dihitung satu yang dilewati: isinya tidak bisa dinilai
    per kartu, tetapi jelas ada data kartu yang tidak sah.

    Satu slot hanya memuat satu kartu fisik (slot sah 0..64),
    jadi entri sah kedua untuk slot yang sama adalah duplikat
    korup: dilewati dan terhitung pada jumlah yang dilewati,
    entri pertama dipertahankan. Tanpa itu respons Detail OLT
    tumbuh mengikuti panjang array JSONB yang tidak dibatasi
    constraint, bukan jumlah slot (maks 65). Warning entri
    yang dilewati diringkas satu berhitungan, bukan satu per
    entri (putaran 437 E, pola _uplink_ports_out)."""
    if not isinstance(cards, list):
        if cards:
            logger.warning("Daftar kartu OLT %s tidak berbentuk list, diabaikan", olt_id)
            return [], 1
        return [], 0
    out: list[OltCardOut] = []
    seen_slots: set[int] = set()
    invalid = duplicate = 0
    first_errors = None
    for card in cards:
        try:
            parsed = OltCardOut.model_validate(card)
        except PydanticValidationError as exc:
            invalid += 1
            if first_errors is None:
                first_errors = [(err["loc"], err["type"])
                                for err in exc.errors()]
            continue
        if parsed.slot in seen_slots:
            duplicate += 1
            continue
        seen_slots.add(parsed.slot)
        out.append(parsed)
    if invalid or duplicate:
        logger.warning(
            "Kartu OLT %s dilewati: %s tidak valid, %s duplikat "
            "slot (galat pertama: %s)",
            olt_id, invalid, duplicate, first_errors)
    return out, invalid + duplicate


def _cards_out(olt_id: int, cards: object) -> list[OltCardOut]:
    return _cards_parsed(olt_id, cards)[0]


async def get_detail(db: AsyncSession, olt_id: int, user: User) -> OltDetail:
    """Semua yang dibutuhkan halaman Detail OLT dalam satu query set (PRD 3.4.7).

    Dibaca dari DB saja — nilai kesehatan ditulis job sync_olt_metrics tiap 15 menit,
    halaman tidak pernah menghubungi OLT sendiri.
    """
    olt_id = payload_id(olt_id, "olt_id")
    # Satu snapshot REPEATABLE READ untuk kedua statement di
    # bawah (putaran 560 A/B, pola dashboard/vlan): tanpa ini
    # baris OLT ter-scope dan agregat PON/status membaca
    # snapshot READ COMMITTED berbeda, jadi OLT yang dihapus/
    # berpindah pemilik/aksesnya dicabut di antaranya tetap
    # menyajikan hitungan PON/ONU-nya dan onu_count bisa
    # menilai saat lain dari baris OLT pada respons yang sama.
    # Viewer salinan lepas dipakai sesudahnya karena rollback
    # snapshot meng-expire objek user sesi.
    from app.core.db import begin_read_snapshot

    user = await begin_read_snapshot(db, user)
    # Dua query gabungan (E-12 putaran 46): OLT+nama pemilik dalam satu
    # join PK, dan baris PON + hitungan status dalam satu GROUP BY
    # (PON, status). Bentuk lama menembak empat query terpisah
    # (get_olt, owner_name, onu_count_by_status, list_pon_ports) untuk
    # data yang sama. access_user_ids ikut statement pertama sejak
    # putaran 525 (pola Dashboard 483/OLT Management 522), bukan
    # query ketiga sesudahnya untuk Superadmin/pemilik.
    found = await olt_repo.get_active_with_owner(db, olt_id, scope_olt_ids(user))
    if found is None:
        raise NotFoundError(f"OLT {olt_id} not found")
    olt, owner, access_ids = found
    pon_rows, by_status = await olt_repo.pon_ports_with_status(db, olt_id)
    cards_out, cards_invalid = _cards_parsed(olt.id, olt.cards)
    return OltDetail(
        **_olt_out_fields(olt),
        owner_name=owner,
        # Sama seperti list_rows: daftar akses hanya untuk Superadmin
        # dan pemilik OLT; daftar bawaan statement pertama tidak
        # bocor ke penerima akses bersama/role User.
        access_user_ids=access_ids
        if user.role == SUPERADMIN or olt.owner_id == user.id else [],
        onu_count=sum(by_status.values()),
        onu_by_status=by_status,
        cpu_pct=olt.cpu_pct,
        ram_pct=olt.ram_pct,
        temperature_c=olt.temperature_c,
        uptime_seconds=olt.uptime_seconds,
        software_version=olt.software_version,
        sys_name=olt.sys_name,
        sys_location=olt.sys_location,
        cards=cards_out,
        cards_invalid_count=cards_invalid,
        pon_ports=_pon_ports(olt.max_onu_per_port, pon_rows),
        uplink_ports=_uplink_ports_out(olt.id, olt.uplink_ports),
    )


# --- Pengaturan OLT dan lanjutan (prototipe 2026-12-02) ---

OLT_SETTINGS_DEFAULTS = {
    "connection_note": None,
    "signal_warn_dbm": SIGNAL_WARN_DEFAULT_DBM,
    "signal_critical_dbm": SIGNAL_CRITICAL_DEFAULT_DBM,
    "reject_below_dbm": None,
    "ntp_servers": [],
    "iptv_enabled": True,
    "max_igmp_channels": None,
    "snmp_traps_enabled": True,
}

ADVANCED_DEFAULTS = {
    "polling_status_seconds": 60,
    "polling_metadata_seconds": 60,
    "polling_optical_seconds": 900,
    "polling_unconfigured_seconds": 60,
    "traffic_sample_minutes": 5,
    "auto_save_config_enabled": True,
    "auto_save_config_minutes": 60,
    "auto_delete_missing_enabled": True,
}
ADVANCED_KEY = "advanced_settings"


# Batas interval pengaturan lanjutan, cermin AdvancedSettingsUpdate:
# nilai tersimpan di luar batas ini (suntingan manual/korupsi JSONB)
# jatuh ke default, bukan diteruskan ke skema Out yang menjawab 422
# pada GET tanpa body atau ke scheduler yang membaca intervalnya.
_ADVANCED_INT_BOUNDS = {
    "polling_status_seconds": (30, 3600),
    "polling_metadata_seconds": (30, 3600),
    "polling_optical_seconds": (60, 86400),
    "polling_unconfigured_seconds": (30, 3600),
    "traffic_sample_minutes": (1, 60),
    "auto_save_config_minutes": (5, 1440),
}


def _coerce_advanced(stored: dict) -> dict:
    """Pengaturan lanjutan tersimpan -> nilai sah per kunci.

    Satu definisi koersi untuk GET, PATCH (keadaan berjalan), dan
    konsumen scheduler: int sejati (bukan bool) dalam batas skema
    update, bool sejati untuk saklar; selain itu default. Bentuk
    lama menggabungkan JSONB mentah ke AdvancedSettingsOut sehingga
    satu nilai korup bertipe salah menjawab 422 menyesatkan pada
    GET dan nilai negatif lolos tanpa batas (putaran 109)."""
    out = dict(ADVANCED_DEFAULTS)
    for key, (lo, hi) in _ADVANCED_INT_BOUNDS.items():
        value = stored.get(key)
        if isinstance(value, int) and not isinstance(value, bool)\
                and lo <= value <= hi:
            out[key] = value
    for key in ("auto_save_config_enabled", "auto_delete_missing_enabled"):
        value = stored.get(key)
        if isinstance(value, bool):
            out[key] = value
    return out


def _ntp_servers_out(olt_id: int, raw: object) -> list[str]:
    """Sanitasi JSONB ntp_servers: hanya server NTP sah.

    Pola _uplink_ports_out (putaran 423): jalur tulis menilai
    tiap token lewat _ntp_servers (host/IP unicast sah, bukan
    loopback, maks 255 karakter, daftar maks 8), tetapi jalur
    baca sebelumnya hanya menyaring isinstance str. Token
    warisan/suntingan manual yang tidak sah (999.999.999.999,
    a;b, 127.0.0.1, string raksasa), duplikat ejaan, dan
    daftar melebihi plafon tampil apa adanya sebagai server
    NTP, lalu form Settings yang menyimpannya kembali
    menjawab 422 sehingga perubahan lain ikut tertahan.
    Tiap item dinilai validator tulis yang sama; yang tidak
    sah atau ganda sesudah kanonisasi dilewati. Semua korup
    berarti daftar kosong jujur.

    Sesudah plafon 8 tercapai keluaran tidak bisa berubah
    lagi, jadi ekor daftar tidak dinilai sama sekali: bentuk
    lama tetap memvalidasi dan mencatat satu warning per
    entri ekor, sehingga array korup raksasa membanjiri
    journal pada tiap GET Settings. Entri yang dilewati
    diringkas satu warning berhitungan (putaran 437 E, pola
    _uplink_ports_out)."""
    if not isinstance(raw, list):
        if raw:
            logger.warning(
                "Daftar server NTP OLT %s tidak berbentuk list, diabaikan",
                olt_id)
        return []
    out: list[str] = []
    seen: set[str] = set()
    invalid = duplicate = tail = 0
    first_skipped = None
    for index, item in enumerate(raw):
        if len(out) >= 8:
            tail = len(raw) - index
            break
        try:
            cleaned = _ntp_servers([item])
        except (ValueError, TypeError, AttributeError):
            invalid += 1
            if first_skipped is None:
                first_skipped = item
            continue
        token = cleaned[0]
        if token in seen:
            duplicate += 1
            if first_skipped is None:
                first_skipped = item
            continue
        seen.add(token)
        out.append(token)
    if invalid or duplicate or tail:
        logger.warning(
            "Server NTP OLT %s dilewati: %s bukan host/IP sah, "
            "%s ganda sesudah kanonisasi, %s entri ekor sesudah "
            "plafon 8 tidak dinilai (contoh pertama: %s)",
            olt_id, invalid, duplicate, tail,
            short_repr(first_skipped))
    return out


def _connection_note_out(note) -> str | None:
    """Catatan koneksi JSONB -> bentuk kanonis jalur tulis.

    Satu definisi teks opsional master (_clean_optional_text):
    spasi tepi dibuang, kosong menjadi None, kontrol/panjang
    berlebih/bukan-teks di luar domain menjadi None (putaran
    499, menuntaskan domain tulis putaran 460 yang hanya
    menilai NUL dan panjang mentah)."""
    try:
        return _clean_optional_text(note, "Connection note", 255)
    except ValidationAppError:
        return None


def _credential_present(olt, flag: str, value: str) -> bool:
    """Penanda keberadaan kredensial untuk _settings_out.

    Jalur baca settings (putaran 584) membawa has_* yang dinilai
    di SQL tanpa nilai kredensialnya; jalur tulis membawa
    entitas terkunci utuh dan dinilai dari kolomnya langsung.
    Satu definisi untuk kelima kredensial."""
    flagged = getattr(olt, flag, None)
    if flagged is not None:
        return bool(flagged)
    return bool(getattr(olt, value, None))


def _settings_out(olt: Olt) -> OltSettingsOut:
    stored = olt.settings if isinstance(olt.settings, dict) else {}
    merged = {**OLT_SETTINGS_DEFAULTS, **stored}
    # Koersi per kunci seperti ambang sinyal (_coerce_dbm): nilai
    # JSONB korup tidak boleh membuat GET settings menjawab 422
    # atau mengubah string menjadi daftar karakter.
    note = merged["connection_note"]
    igmp = merged["max_igmp_channels"]
    return OltSettingsOut(
        olt_id=olt.id, name=olt.name, host=str(olt.host), vendor=str(olt.vendor),
        model=olt.model, cli_protocol=str(olt.cli_protocol), cli_port=olt.cli_port,
        cli_username_masked="********" if _credential_present(
            olt, "has_cli_username", "cli_username") else "",
        has_cli_password=_credential_present(
            olt, "has_cli_password", "cli_password_enc"),
        has_cli_enable_password=_credential_present(
            olt, "has_cli_enable_password", "cli_enable_password_enc"),
        snmp_version=olt.snmp_version, snmp_port=olt.snmp_port,
        has_snmp_community=_credential_present(
            olt, "has_snmp_community", "snmp_community_enc"),
        has_snmp_community_rw=_credential_present(
            olt, "has_snmp_community_rw", "snmp_community_rw_enc"),
        max_onu_per_port=olt.max_onu_per_port,
        software_version=olt.software_version, hardware_version=olt.firmware_version,
        # Domain tulis yang sama (maks 255, tanpa kontrol,
        # kanonis strip-atau-None putaran 499): catatan
        # warisan/suntingan manual di luar itu sebelumnya tampil
        # apa adanya lalu form Settings yang menyimpannya kembali
        # menjawab 422 dan menahan perubahan lain (putaran 460,
        # pola ntp_servers putaran 429). Di luar domain bukan
        # catatan sah, jadi None, bukan teks terpotong karangan;
        # spasi tepi warisan dikanonisasi, spasi-saja kosong.
        connection_note=_connection_note_out(note),
        signal_warn_dbm=olt_signal_warn_dbm(olt.settings),
        signal_critical_dbm=olt_signal_critical_dbm(olt.settings),
        reject_below_dbm=olt_reject_below_dbm(olt.settings),
        ntp_servers=_ntp_servers_out(olt.id, merged["ntp_servers"]),
        iptv_enabled=merged["iptv_enabled"]
        if isinstance(merged["iptv_enabled"], bool) else True,
        max_igmp_channels=igmp if isinstance(igmp, int)
        and not isinstance(igmp, bool) and 1 <= igmp <= 1024 else None,
        snmp_traps_enabled=merged["snmp_traps_enabled"]
        if isinstance(merged["snmp_traps_enabled"], bool) else True,
    )


async def get_olt_settings(db: AsyncSession, olt_id: int, user: User) -> OltSettingsOut:
    # Bentuk ramping settings (putaran 584): kolom tampilan +
    # keberadaan kredensial saja, bukan entitas penuh get_olt.
    # Id ketat, scope, 404, dan pesan galat sama persis.
    olt_id = payload_id(olt_id, "olt_id")
    olt = await olt_repo.get_active_settings(
        db, olt_id, scope_olt_ids(user))
    if olt is None:
        raise NotFoundError(f"OLT {olt_id} not found")
    # Gerbang manager cermin router admin (putaran 154), sesudah
    # cakupan 404: isinya penanda kredensial dan ambang OLT.
    require_manager(user)
    return _settings_out(olt)


async def update_olt_settings(db: AsyncSession, olt_id: int, body: OltSettingsUpdate,
                              user: User) -> OltSettingsOut:
    require_manager(user)
    olt = await get_olt(db, olt_id, user)
    olt_id = olt.id
    # Kunci baris OLT sejak baca tulis (pola update_olt): settings
    # ditulis sebagai dict utuh dari potret yang dibaca di sini, jadi
    # dua PATCH bersamaan beda kunci tanpa kunci saling menimpa dan
    # perubahan pertama hilang diam-diam walau keduanya menjawab
    # sukses. lock_olt membaca ulang baris segar di bawah kunci
    # (populate_existing), sehingga pasangan ambang dan lantai
    # kapasitas dinilai dari keadaan akhir yang sebenarnya.
    locked = await olt_repo.lock_olt(db, olt_id)
    if locked is None:
        raise NotFoundError(f"OLT {olt_id} not found")
    _require_locked_olt_alive(locked, olt_id)
    # lock_olt membaca dengan populate_existing: objek `olt` dari
    # get_olt di atas adalah instance identity-map yang sama dan
    # ikut tersegar di bawah kunci, jadi tidak perlu ditukar.
    data = body.model_dump(exclude_unset=True)
    _validate_olt_conn_values(data, create=False)
    # Field pengaturan di luar validator koneksi dinilai di sini
    # (putaran 139): ambang dBm/IGMP/NTP/bool rusak sebelumnya
    # tersimpan ke JSONB lalu tampilan mengkoersinya ke default,
    # jadi API menjawab sukses atas nilai yang tidak pernah
    # berlaku; null eksplisit diam-diam diabaikan padahal skema
    # PatchModel menolaknya (pengosongan lewat flag clear_*).
    for _key, _value in data.items():
        if _value is None:
            raise ValidationAppError(
                f"{_key} must not be null; clear it via the clear flag")
    for _key in ("signal_warn_dbm", "signal_critical_dbm",
                 "reject_below_dbm"):
        if _key in data:
            _raw = data[_key]
            # safe_float: int raksasa dari pemanggil non-router
            # melempar OverflowError pada float() polos, bukan 422
            # (putaran 148). Gerbang tipe dipertahankan: teks angka
            # tetap ditolak seperti sebelumnya.
            _num = safe_float(_raw) if isinstance(_raw, (int, float))\
                else None
            if _num is None or not -40 <= _num < 0:
                raise ValidationAppError(
                    f"{_key} must be a number from -40 to below 0 dBm")
            data[_key] = _num
    if "max_igmp_channels" in data:
        data["max_igmp_channels"] = payload_int(
            data["max_igmp_channels"], "max_igmp_channels", 1, 1024)
    if "ntp_servers" in data:
        if not isinstance(data["ntp_servers"], (list, tuple)):
            # String tunggal sebelumnya diiterasi per karakter
            # menjadi daftar server satu huruf.
            raise ValidationAppError(
                "ntp_servers must be a list of NTP servers")
        try:
            data["ntp_servers"] = _ntp_servers(list(data["ntp_servers"]))
        except (ValueError, TypeError, AttributeError) as exc:
            raise ValidationAppError(str(exc)) from exc
    for _key in ("iptv_enabled", "snmp_traps_enabled",
                 "clear_reject_below", "clear_max_igmp_channels",
                 "clear_cli_enable_password", "clear_snmp_community_rw"):
        if _key in data and not isinstance(data[_key], bool):
            raise ValidationAppError(f"{_key} must be true or false")
    if "connection_note" in data:
        # Kanonis seperti teks opsional lain (putaran 499,
        # definisi bersama _clean_optional_text): spasi tepi
        # dibuang, kosong/spasi-saja menjadi None (pengosongan
        # catatan), kontrol selain NUL ikut ditolak. Bentuk
        # lama hanya menolak NUL dan panjang mentah, jadi
        # catatan spasi-saja dan ber-newline tersimpan apa
        # adanya. Null eksplisit sudah ditolak loop di atas,
        # jadi None hasil kanonisasi di sini hanya berarti
        # operator mengosongkan catatan.
        data["connection_note"] = _clean_optional_text(
            data["connection_note"], "Connection note", 255)
    # Pasangan nilai + flag clear_* yang kontradiktif ditolak sebelum
    # tulis apa pun (putaran 91): sebelumnya salah satu menang
    # diam-diam tergantung keadaan lama — nilai baru terhapus flag
    # clear bila nilai lama terisi, atau flag clear diabaikan bila
    # nilai lama kosong — sementara API menjawab sukses seolah
    # kedua instruksi operator dijalankan. Frontend tidak pernah
    # mengirim keduanya (else-if di form Settings).
    for value_field, clear_field, label in (
            ("reject_below_dbm", "clear_reject_below", "reject threshold"),
            ("max_igmp_channels", "clear_max_igmp_channels",
             "max IGMP channels"),
            ("cli_enable_password", "clear_cli_enable_password",
             "CLI enable password"),
            ("snmp_community_rw", "clear_snmp_community_rw",
             "SNMP write community")):
        if data.get(clear_field) and data.get(value_field):
            raise ValidationAppError(
                f"{label} cannot be set and cleared at the same time; "
                f"choose one ({value_field} or {clear_field})")
    # Nilai masker username (S6) berarti tidak berubah, bukan username baru.
    if data.get("cli_username") == "********":
        del data["cli_username"]
    # Perubahan dihitung dari nilai efektif, bukan kunci yang dikirim:
    # tab Settings mengisi ulang seluruh form, jadi PATCH bernilai sama
    # sebelumnya tetap menulis log, membatalkan job pending, dan
    # memulai rantai sinkron untuk "perubahan" yang tidak terjadi.
    changed: list[str] = []
    conn_fields = ("host", "cli_protocol", "cli_port", "cli_username",
                   "snmp_version", "snmp_port")
    # Sama seperti update_olt: nilai yang tidak berubah tidak
    # dinilai lantainya (putaran 115).
    if data.get("max_onu_per_port") is not None and not same_value(
            olt.max_onu_per_port, data["max_onu_per_port"]):
        await _check_pon_capacity_floor(
            db, olt, new_default=data["max_onu_per_port"])
    for field in ("name", "host", "cli_protocol", "cli_port", "cli_username",
                  "snmp_version", "snmp_port", "max_onu_per_port"):
        if field in data and data[field] is not None\
                and not same_value(getattr(olt, field), data[field]):
            setattr(olt, field, data[field])
            changed.append(field)
    secret_changed = False
    for field, column in SECRET_FIELDS.items():
        if data.get(field) and _secret_changed(olt, field, data[field]):
            setattr(olt, column, encrypt_secret(data[field]))
            changed.append(field)
            secret_changed = True
    reconnected = any(f in changed for f in conn_fields) or secret_changed
    # Penjaga yang sama dengan jalur baca _settings_out: settings
    # JSONB bukan objek (suntingan manual) berarti settings kosong,
    # bukan ValueError/TypeError 500 dari dict() (putaran 148).
    settings = dict(olt.settings) if isinstance(olt.settings, dict) else {}
    effective_settings = {**OLT_SETTINGS_DEFAULTS, **settings}
    for key in OLT_SETTINGS_DEFAULTS:
        # connection_note None hasil kanonisasi adalah
        # pengosongan yang sah (putaran 499), bukan null
        # eksplisit yang sudah ditolak di atas; kunci lain
        # tetap melewati None seperti sebelumnya.
        if key in data and (data[key] is not None
                            or key == "connection_note")\
                and not same_value(effective_settings.get(key), data[key]):
            settings[key] = data[key]
            changed.append(key)
    if data.get("clear_reject_below") and effective_settings.get("reject_below_dbm") is not None:
        settings["reject_below_dbm"] = None
        changed.append("reject_below_dbm")
    if data.get("clear_max_igmp_channels") and effective_settings.get("max_igmp_channels") is not None:
        settings["max_igmp_channels"] = None
        changed.append("max_igmp_channels")
    # Mengosongkan kredensial opsional adalah perubahan koneksi:
    # job pending lama dibangun dengan kredensial itu, jadi rantai
    # sinkron dimulai ulang sama seperti mengganti kredensial.
    cleared_secret = False
    for flag, field in (("clear_cli_enable_password", "cli_enable_password"),
                        ("clear_snmp_community_rw", "snmp_community_rw")):
        if data.get(flag) and getattr(olt, SECRET_FIELDS[field]) is not None:
            setattr(olt, SECRET_FIELDS[field], None)
            changed.append(field)
            cleared_secret = True
    reconnected = reconnected or cleared_secret
    # Urutan ambang terhadap keadaan AKHIR (lama + patch): kritis harus
    # lebih negatif dari peringatan. Pasangan terbalik (mis. warn -32,
    # critical -30) membuat label kritis tidak pernah lebih parah dari
    # peringatan dan menyesatkan operator; skema per-field tidak bisa
    # melihat pasangan ini karena PATCH parsial. Pasangan yang tidak
    # disentuh patch ini dilewati: baris lama terbalik (hanya mungkin
    # dari edit manual DB, jalur ini selalu menolaknya) tidak boleh
    # memblokir PATCH no-op atau perubahan field lain (putaran 55).
    threshold_touched = {"signal_warn_dbm", "signal_critical_dbm"} & set(changed)
    if threshold_touched and\
            olt_signal_critical_dbm(settings) >= olt_signal_warn_dbm(settings):
        raise ValidationAppError(
            "Critical threshold must be lower (more negative) than the warning threshold")
    if not changed:
        await db.rollback()
        await _refresh_actor(db, user)
        await db.refresh(olt)
        return _settings_out(olt)
    olt.settings = settings
    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        if is_unique_violation(exc):
            raise ConflictError("Host and CLI port are already used by another active OLT") from exc
        raise
    await log_activity(db, action="olt.settings_update", entity_type="olt",
                       entity_id=str(olt_id), success=True, user_id=user.id,
                       olt_id=olt_id, after={"changed": sorted(set(changed))})
    if reconnected and olt.is_active:
        # Job pending lama dibangun untuk perangkat lama; batalkan supaya
        # tidak berjalan ke host baru, lalu mulai rantai sinkron yang sama
        # seperti jalur update_olt.
        await job_repo.cancel_pending_for_olt(db, olt.id)
        await olt_onboarding.cancel_chain(db, olt.id, reason="reconnect")
        await olt_onboarding.start_chain(db, olt.id, trigger="reconnect",
                                         created_by=user.id)
    await db.commit()
    return _settings_out(olt)


async def get_advanced_settings(db: AsyncSession) -> dict:
    from sqlalchemy import select

    from app.models.setting import Setting

    # Hanya kolom value yang dibaca: entitas Setting penuh ikut
    # menarik description/updated_by dan menghidrasi satu
    # entitas pada tiap bacaan (sampler traffic per OLT per
    # siklus, tick save 5 menit, GET pengaturan) padahal
    # koersinya hanya menilai value (putaran 270 E).
    stored_value = await db.scalar(
        select(Setting.value).where(Setting.key == ADVANCED_KEY))
    stored = stored_value if isinstance(stored_value, dict) else {}
    return _coerce_advanced(stored)


async def advanced_settings_out(db: AsyncSession) -> AdvancedSettingsOut:
    return AdvancedSettingsOut(**await get_advanced_settings(db))


async def update_advanced_settings(db: AsyncSession, body: AdvancedSettingsUpdate,
                                   user: User) -> AdvancedSettingsOut:
    # Gerbang peran service cermin router Superadmin (putaran 121).
    require_superadmin(user)
    from app.models.setting import Setting

    # Kunci advisory per kunci setting (D7, definisi bersama
    # setting_repo): baca-ubah-tulis dua request bersamaan tidak
    # saling menimpa kunci yang berbeda, dan balapan
    # buat-baris-pertama tidak meledak unique 500.
    await setting_repo.lock_setting(db, ADVANCED_KEY)
    current = await get_advanced_settings(db)
    data = body.model_dump(exclude_unset=True)
    # Nilai lanjutan dinilai sebelum tersimpan (putaran 139):
    # interval di luar batas/bool/teks sebelumnya tersimpan lalu
    # GET berikutnya mengkoersinya ke default, jadi respons PATCH
    # berbohong sukses; teks bisa meledak ValidationError saat
    # membangun AdvancedSettingsOut.
    for _key, _value in data.items():
        if _value is None:
            raise ValidationAppError(f"{_key} must not be null")
        if _key in _ADVANCED_INT_BOUNDS:
            _lo, _hi = _ADVANCED_INT_BOUNDS[_key]
            data[_key] = payload_int(_value, _key, _lo, _hi)
        elif not isinstance(_value, bool):
            raise ValidationAppError(f"{_key} must be true or false")
    # Hanya interval yang dibaca sekali saat worker mulai
    # (start_scheduler) yang menuntut restart.
    # auto_save_config_minutes tidak termasuk: tick
    # save_olt_config tetap 5 menit dan gerbangnya membaca
    # interval pengaturan segar tiap tick, jadi perubahan
    # menit auto-save berlaku langsung seperti sakelarnya
    # (putaran 523); penanda restart untuknya menyala palsu.
    boot_interval_keys = {"polling_status_seconds",
                          "polling_metadata_seconds",
                          "polling_optical_seconds",
                          "polling_unconfigured_seconds",
                          "traffic_sample_minutes"}
    changed = {k: v for k, v in data.items()
               if v is not None and not same_value(current.get(k), v)}
    if not changed:
        await db.rollback()
        await _refresh_actor(db, user)
        return AdvancedSettingsOut(**current, requires_worker_restart=False)
    restart = any(k in changed for k in boot_interval_keys)
    current.update(changed)

    from sqlalchemy.dialects.postgresql import insert as _pg_insert

    stmt = _pg_insert(Setting).values(
        key=ADVANCED_KEY, value=current, updated_by=user.id,
        description="Advanced settings: polling intervals and automation",
    ).on_conflict_do_update(
        index_elements=[Setting.key],
        # updated_at eksplisit, pola setting_repo putaran 362:
        # onupdate ORM tidak berlaku untuk klausa DO UPDATE.
        set_={"value": current, "updated_by": user.id,
              "updated_at": datetime.now(UTC)})
    await db.execute(stmt)
    await log_activity(db, action="settings.advanced_update", entity_type="setting",
                       entity_id=ADVANCED_KEY, success=True, user_id=user.id,
                       after={"changed": sorted(changed)})
    await db.commit()
    return AdvancedSettingsOut(**current, requires_worker_restart=restart)
