"""VLAN master data + push ke OLT (DECISIONS: fase ini backend-only, UI penuh nanti di
Detail OLT). API side: tulis baris + enqueue job dalam satu commit. Worker side: kirim
command ke OLT lewat driver, hasil mentah dicatat ke activity_logs.
"""

import logging

from sqlalchemy import exists, func, literal, select, text, union_all, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased
from sqlalchemy.orm.exc import ObjectDeletedError

from app.core.changes import changed_after, effective_changes
from app.core.exceptions import (
    short_repr,
    ConflictError,
    DriverError,
    ForbiddenError,
    NotFoundError,
    ValidationAppError,
    is_unique_violation,
)
from app.core.payload_int import job_payload, payload_id, payload_int
from app.core.rbac import (
    MANAGERS,
    SUPERADMIN,
    olt_preset_owner_ids_stmt,
    require_manager,
    scope_olt_ids,
)
from app.drivers.base import OltDriver
from app.drivers.errors import result_error
from app.drivers.zte_onu_actions import validate_cli_text
from app.drivers.types import DriverResult, debug_log
from app.models.job import Job
from app.models.olt import Olt
from app.models.onu import Onu
from app.models.onu_preset import OnuPreset
from app.models.speed_profile import SpeedProfile
from app.models.tr069 import Tr069Profile
from app.models.user import User
from app.models.vlan import Vlan
from app.repositories import job_repo, master_data_repo, olt_repo, onu_repo
from app.repositories.activity_log_repo import log_activity
from app.schemas.master_data import required_text_out
from app.schemas.vlan import VlanCreate, VlanUpdate
from app.services import job_service
from app.services.master_data_service import _optional_text_out
from app.services.onu_service import _require_olt_active, ensure_writes_allowed

logger = logging.getLogger(__name__)


async def _olt_column(db: AsyncSession, olt_id: int, column):
    """Satu kolom OLT tanpa memuat entitas penuh (putaran 583).

    Jalur VLAN di bawah hanya membaca uplink_ports atau
    deleted_at; muat entitas Olt lama ikut membawa empat
    kolom kredensial terenkripsi dan JSONB cards/settings/
    capabilities per panggilan. Mengembalikan (ada, nilai):
    baris tidak ada dibedakan dari nilai kolom NULL, sama
    seperti penilaian keberadaan bentuk lama.
    """
    row = (await db.execute(
        select(Olt.id, column).where(Olt.id == olt_id))).first()
    if row is None:
        return False, None
    return True, row[1]


async def sync_vlan_uplink_ports(
        db: AsyncSession, olt_id: int,
        mapping: dict[int, dict[str, str]],
        port_names: list[str] | None = None) -> int:
    """Sinkron keanggotaan port uplink per VLAN dari device.

    Device adalah sumber kebenaran (pola auto-sinkron
    pemilik 2026-12-03): `vlan.uplink_ports` sebelumnya hanya
    ditulis job set_vlan_ports Nexfiber, jadi VLAN bawaan
    device tampil tanpa port pembawa di tab VLAN (keluhan
    pemilik 2026-12-08). `mapping` adalah hasil inversi
    stanza yang terbaca utuh; VLAN OLT ini yang tidak ada di
    mapping berarti tidak dibawa port uplink mana pun.
    Ditulis hanya bila berubah; peta per VLAN dinormalisasi
    lewat _normalize_ports yang sama dengan jalur job, dan
    VLAN yang petanya tidak sah dilewati (tidak menggagalkan
    sinkron VLAN lain). Nama port fisik terbaca memperbarui
    `olt.uplink_ports` supaya drawer Port dan strip
    kesehatan tidak bergantung nama SNMP ifDescr yang di
    produksi berisi deskripsi PON. Mengembalikan jumlah
    VLAN yang berubah.
    """
    rows = (await db.execute(
        select(Vlan).where(Vlan.olt_id == olt_id))).scalars().all()
    changed = 0
    for vlan in rows:
        raw = mapping.get(vlan.vlan_id, {})
        try:
            ports = _normalize_ports(raw, allow_empty=True)
        except ValidationAppError:
            logger.warning(
                "Peta port uplink VLAN %s dari device tidak sah, dilewati",
                vlan.vlan_id)
            continue
        if _uplink_ports_out(vlan.id, vlan.uplink_ports) != ports:
            vlan.uplink_ports = ports
            changed += 1
    if port_names is not None:
        exists, current = await _olt_column(db, olt_id, Olt.uplink_ports)
        if exists and list(current or []) != list(port_names):
            await db.execute(update(Olt).where(Olt.id == olt_id)
                             .values(uplink_ports=list(port_names)))
    if changed or port_names is not None:
        await db.flush()
    return changed


async def list_vlans_page(db: AsyncSession, olt_id: int | None, user: User,
                          include_inactive: bool = False, *,
                          limit=None, offset=0) -> tuple[list[dict], int]:
    """Halaman daftar VLAN + total ter-scope (putaran 286):
    jalur API terplafon MASTER_LIST_MAX tanpa limit;
    has_egress dan push_state hanya dinilai untuk baris
    halaman."""
    from app.core.pagination import master_limit_offset

    limit, offset = master_limit_offset(limit, offset)
    return await _list_vlans(db, olt_id, user, include_inactive,
                             limit=limit, offset=offset, with_total=True)


async def _list_vlans(db: AsyncSession, olt_id: int | None, user: User,
                      include_inactive: bool = False, *,
                      limit=None, offset=0,
                      with_total: bool = False) -> tuple[list[dict], int]:
    # DRY: query + scope VLAN sudah ada di onu_repo.list_vlans (dipakai dropdown lama).
    # include_inactive hanya untuk manager (tab VLANs Detail OLT): baris yang
    # push-nya gagal tetap terlihat dengan push_state "failed" dan bisa
    # dipush ulang. Dropdown otorisasi memanggil tanpa flag ini (aktif saja),
    # sama seperti pola speed profile.
    if not isinstance(include_inactive, bool):
        # String "false" truthy sebelumnya membuka baris nonaktif
        # diam-diam bagi manager.
        raise ValidationAppError("include_inactive must be true or false")
    if include_inactive and user.role not in MANAGERS:
        # Filter eksplisit yang tidak dihormati diam-diam
        # (putaran 296): bentuk lama menurunkan flag menjadi
        # False dan menjawab 200 baris aktif saja, tidak
        # terbedakan dari permintaan tanpa flag. Tolak 422
        # pola admin_id asing putaran 294; frontend mengirim
        # flag ini hanya dari permukaan manager.
        raise ValidationAppError(
            "include_inactive is only available to Admin and Superadmin")
    # Halaman, probe OLT, push_state, dan has_egress satu
    # snapshot (putaran 328 E328-1): bentuk lama membaca
    # halaman lalu _pending_push_ids dan vlan_egress_map pada
    # snapshot berikutnya, jadi push yang commit di antaranya
    # membuat baris is_active=False lama tampil push_state
    # "failed" padahal push-nya baru saja berhasil.
    from app.core.db import begin_read_snapshot

    user = await begin_read_snapshot(db, user)
    if olt_id is not None:
        # Id kanonis untuk query sesudahnya (putaran 121): string
        # digit sah diterima payload_id, tetapi nilai mentahnya
        # tidak boleh diteruskan ke perbandingan kolom bigint.
        olt_id = payload_id(olt_id, "olt_id")
        # olt_id eksplisit di luar scope / terhapus / tidak ada = 404,
        # bukan 200 berisi baris global saja. Probe keberadaan
        # ramping (putaran 264 E): entitas Olt penuh tidak dibaca.
        if not await olt_repo.exists_active(db, olt_id, scope_olt_ids(user)):
            raise NotFoundError("OLT not found")
    if with_total:
        # Halaman + total satu statement (putaran 321 E321-4).
        rows, total = await onu_repo.list_vlans_with_total(
            db, olt_id, scope_olt_ids(user),
            include_inactive=include_inactive,
            limit=limit, offset=offset)
    else:
        rows = await onu_repo.list_vlans(
            db, olt_id, scope_olt_ids(user),
            include_inactive=include_inactive,
            limit=limit, offset=offset)
        total = len(rows)
    pending_ids = await _pending_push_ids(db, [v.id for v in rows if not v.is_active])
    # has_egress per baris terhadap OLT tujuan daftar ini
    # (putaran 283): dropdown Authorize membaca daftar ber-
    # olt_id ini dan menggerbangi VLAN yang gerbang egress
    # backend pasti tolak, bukan menerima 422 sesudah submit.
    # Satu peta batch (dua statement bukti per OLT), bukan
    # probe per baris.
    from app.services.onu_service import vlan_egress_map

    egress = await vlan_egress_map(db, rows, target_olt_id=olt_id)
    return [_vlan_out(v, pending_ids, egress.get(v.id, False))
            for v in rows], total


async def _pending_push_ids(db: AsyncSession, vlan_ids: list[int]) -> set[int]:
    if not vlan_ids:
        return set()
    # Hanya kunci payload yang dibutuhkan: entitas Job penuh ikut
    # menarik payload dan result JSONB utuh pada tiap daftar VLAN.
    # Operator ->> mengambil vlan_db_id sebagai teks di SQL; payload
    # bukan dict menghasilkan NULL dan tersaring sendiri.
    # Nilai numerik payload (putaran 458): id string numerik
    # atau float payload lama adalah target yang sama.
    vlan_db_id = job_repo.json_number_expr(Job.payload["vlan_db_id"])
    rows = (await db.execute(
        select(vlan_db_id).where(
            Job.job_type == "create_vlan",
            Job.status.in_(("pending", "running")),
            vlan_db_id.in_(vlan_ids)))).scalars().all()
    return {int(v) for v in rows if v is not None}


def _uplink_ports_out(vlan_id: int, raw: object) -> dict[str, str]:
    """Sanitasi JSONB uplink_ports VLAN: hanya port uplink sah
    bermode tagged/untagged, dalam bentuk nama kanonis.

    Baris korup hasil edit manual DB (nilai angka, kunci bukan teks,
    atau bentuk bukan dict) sebelumnya membuat VlanOut.model_validate
    gagal sehingga seluruh daftar VLAN menjawab 422. Pasangan rusak
    dilewati dengan log peringatan, pola _cards_out OLT.

    Kunci bukan nama port dan mode asing juga pasangan rusak
    (putaran 420): sanitasi ini dipakai bersama jalur tampil,
    set_ports, dan push_ports, jadi pasangan teks->teks yang
    korup tampil sebagai keadaan perangkat di respons lalu
    menjadi removed_ports yang ditolak validator worker/driver
    dan menggagalkan job set_vlan_ports permanen. Nama dinilai
    validator uplink yang sama dengan jalur tulis; dua ejaan
    port yang sama runtuh ke satu kunci kanonis dan entri
    pertama dipertahankan, bukan ditimpa diam-diam.

    Jumlah dan panjang kunci JSONB tidak dibatasi constraint DB
    (ck_vlans_uplink_ports hanya membatasi nilai), jadi entri
    yang dilewati diringkas satu warning berhitungan dengan
    contoh pertama short_repr, bukan satu warning ber-repr utuh
    per entri: baris korup raksasa tidak boleh membanjiri
    journal pada tiap GET daftar VLAN (putaran 441 E, pola
    pembaca JSONB OLT putaran 437). Pasangan sah pun
    berplafon MAX_UPLINK_PORTS (putaran 472, batas yang sama
    dengan daftar uplink OLT dan potret interfaces):
    kombinasi nama sah jauh melampaui jumlah port fisik
    sasis mana pun, jadi tanpa plafon tiap baris daftar
    VLAN dan removed_ports jalur tulis tumbuh mengikuti
    JSONB korup. Ekor sesudah plafon tidak dinilai lagi
    karena keluaran tidak bisa berubah."""
    if not isinstance(raw, dict):
        if raw:
            logger.warning(
                "Peta port uplink VLAN %s tidak berbentuk dict, diabaikan",
                vlan_id)
        return {}
    from app.drivers.zte_c320 import MAX_UPLINK_PORTS, validate_uplink_name

    out: dict[str, str] = {}
    invalid = duplicate = overflow = 0
    first_skipped = None
    for index, (key, value) in enumerate(raw.items()):
        if len(out) >= MAX_UPLINK_PORTS:
            overflow = len(raw) - index
            if first_skipped is None:
                first_skipped = (key, value)
            break
        if not isinstance(key, str) or value not in ("tagged", "untagged"):
            invalid += 1
            if first_skipped is None:
                first_skipped = (key, value)
            continue
        try:
            canonical = validate_uplink_name(key)
        except ValueError:
            invalid += 1
            if first_skipped is None:
                first_skipped = (key, value)
            continue
        if canonical in out:
            duplicate += 1
            if first_skipped is None:
                first_skipped = (key, value)
            continue
        out[canonical] = value
    if invalid or duplicate or overflow:
        logger.warning(
            "Port uplink VLAN %s dilewati: %s pasangan tidak sah, "
            "%s ganda sesudah kanonisasi, %s melewati plafon "
            "(contoh pertama: %s)",
            vlan_id, invalid, duplicate, overflow,
            short_repr(first_skipped))
    return out


def _vlan_out(vlan: Vlan, pending_ids: set[int],
              has_egress: bool = False) -> dict:
    # Dict mentah tanpa VlanOut.model_validate().model_dump() per
    # baris (putaran 370 E, pola putaran 364): daftar VLAN sampai
    # 5.000 baris divalidasi lagi oleh response_model=list[VlanOut]
    # di router (dan VlanCreated pada jalur buat), jadi validasi
    # di sini murni ganda. Default atribut opsional meniru default
    # skema VlanOut untuk baris yang tidak membawa kolomnya.
    is_active = getattr(vlan, "is_active", True)
    if is_active or vlan.olt_id is None:
        push_state = "active"
    elif vlan.id in pending_ids:
        push_state = "pending"
    else:
        push_state = "failed"
    return {
        "id": vlan.id,
        "olt_id": vlan.olt_id,
        "vlan_id": vlan.vlan_id,
        # Nama kanonis domain tulisnya (putaran 554, cermin
        # validator VlanOut): dict ini juga dibaca pemanggil
        # non-router, jadi bentuknya tidak menunggu response_model.
        "name": required_text_out(100)(vlan.name),
        "type": vlan.type,
        # Description kanonis domain tulisnya (putaran 529, pola
        # note putaran 514): baris warisan ber-spasi tepi,
        # spasi-saja, berkontrol, atau melebihi kolom menjadi
        # bentuk tulisnya atau None, bukan nilai ketiga yang
        # ditolak 422 saat form menyimpannya kembali.
        "description": _optional_text_out(
            vlan.description, "VLAN description", 255),
        "gemport": getattr(vlan, "gemport", None),
        "tag_action": getattr(vlan, "tag_action", "tag"),
        "user_vlan": getattr(vlan, "user_vlan", None),
        "uplink_ports": _uplink_ports_out(
            vlan.id, getattr(vlan, "uplink_ports", None)),
        "is_active": is_active,
        "push_state": push_state,
        # has_egress bukan kolom model: putusannya dihitung
        # pemanggil lewat vlan_egress_map (satu definisi dengan
        # gerbang require_vlan_egress), bukan ditebak dari baris.
        "has_egress": has_egress,
    }


async def vlan_out(db: AsyncSession, vlan: Vlan) -> dict:
    from app.services.onu_service import vlan_egress_map

    egress = await vlan_egress_map(db, [vlan])
    return _vlan_out(vlan, await _pending_push_ids(db, [vlan.id]),
                     egress.get(vlan.id, False))


async def push_vlan(db: AsyncSession, vlan_db_id: int, user: User) -> int:
    """Antre ulang create_vlan untuk baris nonaktif yang push-nya gagal.

    Idempoten: baris yang sudah aktif dijawab 409 (tidak ada yang perlu
    dipush), dan bila job create_vlan untuk baris ini masih pending/running
    job yang sama dikembalikan tanpa membuat job baru.
    """
    vlan = await _get_scoped(db, vlan_db_id, user, lock_olt=True)
    # Gerbang manager cermin router (putaran 154): push antre job
    # tulis perangkat; _require_global_write hanya menambah syarat
    # superadmin untuk VLAN global, bukan pengganti peran manager.
    require_manager(user)
    _require_global_write(vlan, user)
    if vlan.olt_id is None:
        raise ConflictError("A global VLAN is not pushed to an OLT")
    if vlan.is_active:
        raise ConflictError(f"VLAN {vlan.vlan_id} is already active on the OLT")
    # Baris lama bertanda tanya (lolos sebelum gerbang create
    # ada) ditolak di sini dengan sebabnya, bukan diantrekan
    # menjadi job yang pasti gagal permanen lagi.
    _validate_vlan_cli_texts(vlan.name, vlan.description)
    ensure_writes_allowed()
    # OLT nonaktif ditolak di enqueue (409), bukan job 202 yang lalu
    # dibatalkan worker: pola yang sama dengan enqueue ONU/OLT.
    await _require_olt_active(db, vlan.olt_id)
    # Job aktif dicari di SQL lewat kunci payload (pola
    # _pending_push_ids): bentuk lama memuat entitas Job penuh
    # (payload + result JSONB) untuk SEMUA job create_vlan aktif
    # OLT ini lalu memindainya di Python, padahal hanya id job
    # untuk VLAN ini yang dibutuhkan. astext menyamakan payload
    # int dan string lama; urutan id menurun memilih job aktif
    # terbaru secara deterministik bila ada lebih dari satu.
    active_id = await db.scalar(
        select(Job.id).where(
            Job.job_type == "create_vlan", Job.olt_id == vlan.olt_id,
            Job.status.in_(("pending", "running")),
            job_repo.json_number_expr(
                Job.payload["vlan_db_id"]) == vlan.id)
        .order_by(Job.id.desc()).limit(1))
    if active_id is not None:
        return int(active_id)
    try:
        job = await job_service.enqueue(db, "create_vlan", olt_id=vlan.olt_id,
                                        payload={"vlan_db_id": vlan.id},
                                        created_by=user.id)
    except ConflictError as exc:
        # Balapan dua push bersamaan: keduanya lolos bacaan di atas,
        # enqueue kedua ditolak anti-tumpuk payload. Idempotensi
        # yang dijanjikan docstring berarti pemanggil kedua menerima
        # job aktif yang sama, bukan 409 (putaran 55). Konflik lain
        # (mis. OLT baru saja dinonaktifkan) tidak membawa
        # active_job_id dan tetap diteruskan.
        active_id = exc.extra.get("active_job_id") or\
            await job_repo.active_id_for_olt_payload(
                db, vlan.olt_id, "create_vlan", "vlan_db_id", vlan.id)
        if active_id is None:
            raise
        return int(active_id)
    await log_activity(db, action="vlan.push_requested", entity_type="vlan",
                       entity_id=str(vlan.id), success=True, user_id=user.id,
                       olt_id=vlan.olt_id, job_id=job.id)
    await db.commit()
    return job.id


async def _get_scoped(db: AsyncSession, vlan_db_id: int, user: User,
                      *, allow_deleted_olt: bool = False,
                      lock_olt: bool = False) -> Vlan:
    vlan_db_id = payload_id(vlan_db_id, "vlan_id")
    vlan = await db.get(Vlan, vlan_db_id)
    if vlan is None:
        raise NotFoundError(f"VLAN {vlan_db_id} not found")
    if vlan.olt_id is not None:
        if allow_deleted_olt:
            # Jalur hapus cleanup: baris zombie OLT terhapus boleh
            # dijangkau pemilik scope-nya supaya bisa dibersihkan;
            # tenant lain tetap 404.
            exists, deleted_at = await _olt_column(
                db, vlan.olt_id, Olt.deleted_at)
            if exists and deleted_at is not None:
                scope = scope_olt_ids(user)
                if scope is not None and await db.scalar(
                        select(Olt.id).where(Olt.id == vlan.olt_id,
                                             Olt.id.in_(scope))) is None:
                    raise NotFoundError(f"VLAN {vlan_db_id} not found")
                return vlan
        # Di luar cakupan OLT = 404, sama seperti endpoint lain (PRD 3.7).
        await _get_olt(db, vlan.olt_id, user, lock=lock_olt)
    return vlan


def _require_global_write(vlan: Vlan, user: User) -> None:
    """VLAN global (olt_id NULL) berlaku untuk semua OLT: tulis hanya
    Superadmin (PRD 3.7: Admin mengelola OLT miliknya). Baca tetap terbuka
    untuk dropdown semua manager."""
    if vlan.olt_id is None and user.role != SUPERADMIN:
        raise ForbiddenError("Only a Superadmin can change a global VLAN")


async def _get_olt(db: AsyncSession, olt_id: int, user: User,
                   *, lock: bool = False):
    # Kedua pemanggilnya hanya menilai keberadaan (hasilnya
    # dibuang): probe ramping exists_active menggantikan muat
    # entitas Olt penuh per cek rujukan VLAN (putaran 264 E).
    # Scope dan 404-nya sama dengan get_active. Jalur tulis
    # (lock=True, putaran 298) menahan baris OLT FOR SHARE
    # sampai commit: cek tanpa kunci membiarkan hapus/transfer
    # OLT commit di antara cek dan tulis VLAN/job push-nya.
    olt_id = payload_id(olt_id, "olt_id")
    probe = olt_repo.exists_active_share if lock else olt_repo.exists_active
    if not await probe(db, olt_id, scope_olt_ids(user)):
        raise NotFoundError(f"OLT {olt_id} not found")
    return None


def _validate_vlan_cli_texts(name: str | None,
                             description: str | None) -> None:
    """Nama/deskripsi VLAN OLT masuk perintah config push_create
    (deskripsi, atau nama sebagai cadangan): validator CLI yang
    sama dengan pembangun perintah dipakai di pintu masuk supaya
    tanda tanya/karakter kontrol ditolak 422 sebelum baris dan
    job dibuat, bukan gagal permanen di worker (cermin gerbang
    nama/deskripsi ONU di _check_authorize)."""
    for value, label in ((name, "VLAN name"),
                         (description, "VLAN description")):
        if value:
            try:
                validate_cli_text(value, label)
            except ValueError as exc:
                raise ValidationAppError(str(exc)) from exc


def _validate_vlan_values(values: dict, *, create: bool) -> dict:
    """Gerbang terakhir service untuk field VLAN (putaran 136).

    Skema router membatasi semuanya, tetapi pemanggil non-router
    (objek dimutasi/model_construct) sebelumnya bisa menyimpan
    vlan_id bool/4095 (baris lahir lalu job push gagal permanen),
    type/tag_action asing (DataError enum 500 saat commit),
    gemport negatif, dan nama spasi-saja. Nilai sah dikanonikkan
    (digit string menjadi int, nama di-strip seperti validator
    skema) supaya yang tersimpan satu bentuk. Tanda tanya tetap
    sah di sini: gerbang CLI _validate_vlan_cli_texts yang menolak
    untuk VLAN OLT, VLAN global tidak pernah di-push.
    """
    out = dict(values)
    if create:
        out["vlan_id"] = payload_int(out.get("vlan_id"), "vlan_id", 1, 4094)
        if out.get("olt_id") is not None:
            out["olt_id"] = payload_id(out["olt_id"], "olt_id")
    if "name" in out:
        name = out["name"]
        if not isinstance(name, str) or not name.strip()\
                or len(name.strip()) > 100\
                or any(ord(c) < 32 or ord(c) == 127 for c in name):
            raise ValidationAppError(
                "VLAN name must be 1-100 characters without control characters")
        out["name"] = name.strip()
    if "type" in out and out["type"] not in (
            "internet", "management", "voip", "iptv", "other"):
        raise ValidationAppError(
            "VLAN type must be internet, management, voip, iptv, or other")
    if "tag_action" in out and out["tag_action"] not in (
            "transparent", "translate", "tag"):
        raise ValidationAppError(
            "VLAN tag action must be transparent, translate, or tag")
    if "gemport" in out and out["gemport"] is not None:
        out["gemport"] = payload_int(
            out["gemport"], "gemport", 1, 2147483647)
    if "user_vlan" in out and out["user_vlan"] is not None:
        out["user_vlan"] = payload_int(
            out["user_vlan"], "user_vlan", 1, 4094)
    if "description" in out and out["description"] is not None:
        desc = out["description"]
        if not isinstance(desc, str) or any(
                ord(c) < 32 or ord(c) == 127 for c in desc):
            raise ValidationAppError(
                "VLAN description must be at most 255 characters without control characters")
        # Kanonis seperti clean_optional_text skema (putaran
        # 359): spasi tepi dibuang, kosong menjadi None, batas
        # kolom dinilai pada bentuk tersimpan. Description
        # spasi saja sebelumnya truthy sehingga cadangan nama
        # VLAN pada push_create tidak pernah dipakai dan
        # perintah description kosong terkirim ke perangkat.
        desc = desc.strip() or None
        if desc is not None and len(desc) > 255:
            raise ValidationAppError(
                "VLAN description must be at most 255 characters without control characters")
        out["description"] = desc
    return out


def _validate_tag_pair(tag_action: str, user_vlan: int | None,
                       own_vlan_id: int) -> None:
    """Pasangan tag_action/user_vlan dinilai sebagai kesatuan (putaran 187).

    user_vlan adalah target translate: translate tanpa target (atau
    target = nomor sendiri, yang berarti tanpa translasi) menyimpan
    master yang mengaku menerjemahkan padahal tidak, dan user_vlan
    pada tag/transparent adalah rujukan hantu — _ensure_unused
    memperlakukannya sebagai rujukan nyata sehingga VLAN targetnya
    tidak bisa dihapus padahal tidak ada translasi yang memakainya.
    Cermin validator skema VlanCreate dan check constraint DB
    ck_vlans_tag_action_user_vlan; service adalah gerbang terakhir
    bagi pemanggil non-router dan menilai keadaan akhir PATCH.
    """
    if tag_action == "translate":
        if user_vlan is None or user_vlan == own_vlan_id:
            raise ValidationAppError(
                "Tag action translate needs a target user VLAN "
                "different from this VLAN")
    elif user_vlan is not None:
        raise ValidationAppError(
            "User VLAN only applies to tag action translate; "
            "clear the user VLAN or select translate")


async def _validate_user_vlan_target(db: AsyncSession, olt_id: int | None,
                                     own_vlan_id: int,
                                     user_vlan: int | None,
                                     exclude_id: int | None = None) -> None:
    """user_vlan adalah rujukan nomor ke baris VLAN target translate.

    Penjaga hapus (_ensure_unused) sudah memperlakukannya sebagai
    rujukan, tetapi jalur tulis sebelumnya menerima nomor apa pun
    1..4094 sehingga baris bisa menunjuk target yang tidak ada dan
    rujukannya menggantung sejak lahir. Target sah: baris global
    dengan nomor itu, atau baris OLT yang sama untuk VLAN OLT;
    VLAN global hanya menunjuk target global. user_vlan sama dengan
    nomor sendiri tidak lagi mencapai sini: pasangan translate
    menuntut target berbeda (_validate_tag_pair, putaran 187). Baris
    target dikunci FOR SHARE sampai commit pemanggil supaya hapus
    bersamaan (yang mengunci FOR UPDATE baris yang sama di
    delete_vlan/push_delete) tidak bisa mencabut target di antara
    cek ini dan commit."""
    if user_vlan is None or user_vlan == own_vlan_id:
        return
    # Target wajib aktif (putaran 322): semua jalur pengikatan
    # VLAN lain (authorize, set VLAN, attached, reauthorize)
    # menolak baris nonaktif, dan dropdown hanya menawarkan
    # baris aktif. Tanpa saringan ini API langsung bisa
    # menunjuk target yang dinonaktifkan operator atau baris
    # OLT yang push-nya belum pernah sukses (belum ada di
    # perangkat), dan baris OLT nonaktif membayangi baris
    # global aktif senomor pada urutan efektif di bawah.
    stmt = select(Vlan.id).where(
        Vlan.vlan_id == user_vlan, Vlan.is_active.is_(True))
    if olt_id is None:
        stmt = stmt.where(Vlan.olt_id.is_(None))
    else:
        stmt = stmt.where((Vlan.olt_id == olt_id) | Vlan.olt_id.is_(None))
    if exclude_id is not None:
        stmt = stmt.where(Vlan.id != exclude_id)
    # Baris efektif dikunci lebih dulu (putaran 313 B313-1):
    # untuk VLAN OLT, target translate yang berlaku adalah
    # baris OLT-nya sendiri bila ada (baris OLT menang atas
    # global bernomor sama, effective_vlan_types), jadi urutan
    # id polos bisa mengunci baris global ber-id lebih kecil
    # dan membiarkan hapus baris OLT efektif berjalan tanpa
    # terserialisasi terhadap penulisan rujukan ini.
    target_id = await db.scalar(
        stmt.order_by(Vlan.olt_id.is_(None), Vlan.id).limit(1))
    locked = await onu_repo.lock_vlan_share(db, int(target_id))\
        if target_id is not None else None
    # Nilai aktif dinilai ulang pada baris terkunci: bacaan id
    # di atas tidak terkunci, jadi penonaktifan bersamaan bisa
    # mendarat di antaranya (FOR SHARE menunggu FOR UPDATE
    # penonaktif lalu membaca nilai akhirnya).
    if locked is None or locked.is_active is False:
        raise ValidationAppError(
            f"User VLAN {user_vlan} not found; create the target VLAN first")


async def create_vlan(db: AsyncSession, body: VlanCreate, user: User) -> tuple[Vlan, int | None]:
    """Baris VLAN + job push dalam satu commit. olt_id NULL = VLAN global, tanpa job."""
    require_manager(user)
    values = _validate_vlan_values(body.model_dump(), create=True)
    if values["olt_id"] is not None:
        _validate_vlan_cli_texts(values["name"], values["description"])
        await _get_olt(db, values["olt_id"], user, lock=True)
        ensure_writes_allowed()
        await _require_olt_active(db, values["olt_id"])
    elif user.role != SUPERADMIN:
        raise ForbiddenError("Only a Superadmin can create a global VLAN")
    _validate_tag_pair(values["tag_action"], values["user_vlan"],
                       values["vlan_id"])
    await _validate_user_vlan_target(db, values["olt_id"], values["vlan_id"],
                                     values["user_vlan"])
    vlan = Vlan(**values)
    # VLAN OLT dibuat TIDAK AKTIF sampai push_create sukses di worker (yang
    # mengeset is_active=True). Sebelumnya default model True membuat baris
    # tampil aktif padahal perintah belum tentu sampai ke perangkat. VLAN
    # global tanpa job tetap aktif langsung (tidak ada push yang ditunggu).
    if vlan.olt_id is not None:
        vlan.is_active = False
    db.add(vlan)
    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        if is_unique_violation(exc):
            from app.core.exceptions import integrity_constraint

            if "global" in (integrity_constraint(exc) or ""):
                raise ConflictError(
                    f"VLAN {values['vlan_id']} already exists as a global VLAN") from exc
            raise ConflictError(f"VLAN {values['vlan_id']} already exists on this OLT") from exc
        raise
    job_id = None
    if vlan.olt_id is not None:
        job = await job_service.enqueue(db, "create_vlan", olt_id=vlan.olt_id,
                                        payload={"vlan_db_id": vlan.id}, created_by=user.id)
        job_id = job.id
    await log_activity(db, action="vlan.create", entity_type="vlan", entity_id=str(vlan.id),
                       success=True, user_id=user.id, olt_id=vlan.olt_id)
    await db.commit()
    await db.refresh(vlan)
    return vlan, job_id


async def update_vlan(db: AsyncSession, vlan_db_id: int, body: VlanUpdate, user: User) -> Vlan:
    """Edit atribut VLAN di DB saja.

    JUJUR soal device: untuk VLAN yang SUDAH ADA, tidak ada perintah push yang
    mengirim ulang description/gemport/tag_action/user_vlan — `push_ports` hanya
    mengirim perintah switchport per port uplink, dan `push_create` (yang memang
    mengirim description) hanya terjadi sekali saat pembuatan. Jadi perubahan
    field-field itu di sini hanya tersimpan di DB sampai VLAN dihapus dan dibuat
    ulang; UI wajib menyampaikan hal itu, bukan mengklaim device ikut berubah.
    """
    require_manager(user)
    vlan = await _get_scoped(db, vlan_db_id, user, lock_olt=True)
    _require_global_write(vlan, user)
    # Kunci baris FOR UPDATE sejak baca tulis: cek pemakaian untuk ubah
    # tipe di bawah dan UPDATE-nya harus atomik terhadap penugasan VLAN
    # bersamaan (authorize/set VLAN/attached mengunci FOR SHARE baris
    # yang sama). Tanpa kunci, _ensure_unused membaca keadaan sebelum
    # penugasan commit lalu tipe berpindah menjadi management di bawah
    # ONU yang baru terikat. Kunci yang sama menutup balapan hapus:
    # push_delete memegang FOR UPDATE sampai commit, jadi bacaan terkunci
    # di sini menunggu lalu menjawab None (404) alih-alih UPDATE atas
    # baris terhapus meledak StaleDataError 500.
    locked = await db.scalar(
        select(Vlan).where(Vlan.id == vlan.id).with_for_update()
        .execution_options(populate_existing=True))
    if locked is None:
        raise NotFoundError(f"VLAN {vlan_db_id} not found")
    vlan = locked
    values = _validate_vlan_values(
        body.model_dump(exclude_unset=True), create=False)
    # Keputusan pemilik 2026-12-09: perubahan `type` BOLEH selama rujukan
    # yang ada tetap koheren dengan tipe baru. Tipe adalah klasifikasi
    # aplikasi atas peran VLAN (perangkat tidak menyimpan tipe), jadi
    # mengoreksi label yang salah (VLAN manajemen perangkat yang master-nya
    # bertipe internet) menyelaraskan DB dengan kenyataan perangkat,
    # bukan mengklaim perubahan perangkat. Rujukan service-port
    # (service_vlan_ids) dan primer tidak menghalangi: primer dihitung
    # ulang dalam transaksi yang sama. Yang tetap ditolak hanya rujukan
    # yang menjadi tidak koheren: VLAN WAN/preset/profil kecepatan pada
    # tipe management, dan profil TR-069 saat tipe meninggalkan
    # management (_ensure_type_change_coherent).
    type_changed = ("type" in values and values["type"] is not None
                    and values["type"] != vlan.type)
    if type_changed:
        await _ensure_type_change_coherent(db, vlan, values["type"])
    if "tag_action" in values or "user_vlan" in values:
        # Pasangan dinilai pada keadaan akhir (lama + patch): PATCH
        # yang hanya mengganti tag_action menjadi translate tanpa
        # user_vlan, atau mengisi user_vlan pada baris tag, ditolak
        # di sini. PATCH yang tidak menyentuh pasangan tidak
        # terperangkap baris lama yang tidak konsisten.
        _validate_tag_pair(values.get("tag_action", vlan.tag_action),
                           values.get("user_vlan", vlan.user_vlan),
                           vlan.vlan_id)
    if "user_vlan" in values:
        await _validate_user_vlan_target(
            db, vlan.olt_id, vlan.vlan_id, values["user_vlan"],
            exclude_id=vlan.id)
    changed = effective_changes(vlan, values)
    if not changed:
        return vlan
    if vlan.olt_id is not None and (
            "name" in changed or "description" in changed):
        # Nilai akhir yang akan dipakai push ulang: teks bertanda
        # tanya ditolak sekarang, bukan saat job push berikutnya
        # gagal permanen di perangkat.
        _validate_vlan_cli_texts(
            changed.get("name", vlan.name),
            changed.get("description", vlan.description))
    for field, value in changed.items():
        setattr(vlan, field, value)
    primary_recomputed = 0
    if type_changed:
        # Primer ONU yang menunjuk baris ini (atau yang daftar
        # layanannya memuat nomor ini) dinilai ulang terhadap tipe
        # baru dalam transaksi yang sama: primer tidak boleh tetap
        # menunjuk master management, dan ONU yang primernya baru
        # layak sesudah tipe meninggalkan management mendapatkannya
        # sekarang, bukan menunggu sinkron berikutnya.
        await db.flush()
        primary_recomputed = await _recompute_primaries_after_type_change(
            db, vlan)
    after = changed_after(
        {**body.model_dump(exclude_unset=True, mode="json"), **values},
        changed)
    if type_changed:
        after["primary_recomputed"] = primary_recomputed
    await log_activity(db, action="vlan.update", entity_type="vlan", entity_id=str(vlan.id),
                       success=True, user_id=user.id, olt_id=vlan.olt_id,
                       after=after)
    await db.commit()
    try:
        await db.refresh(vlan)
    except ObjectDeletedError:
        # Hapus bersamaan mendarat di antara commit dan refresh:
        # barisnya sudah tidak ada, jawab 404 jujur bukan 500.
        raise NotFoundError(f"VLAN {vlan_db_id} not found") from None
    return vlan


def _normalize_ports(ports: object, *, allow_empty: bool = False) -> dict[str, str]:
    """Normalisasi map port uplink satu bentuk untuk enqueue + worker.

    Map kosong/bukan dict/mode tidak sah ditolak: menerima payload
    kosong tanpa pencabutan berarti job sukses palsu tanpa mengubah
    device. Map kosong SAH hanya bila ada port yang dicabut
    (allow_empty: operator mengosongkan semua port VLAN ini). Dua
    bentuk nama yang menormalisasi ke port sama (gei-1/1/1 dan
    gei_1/1/1) dengan mode bertentangan ditolak, bukan diam-diam
    salah satu menang. Plafon 64 entri cermin skema router
    VlanPorts (putaran 649): gerbang ini juga melayani pemanggil
    non-router dan payload job lama, dan tanpa plafon map sah
    berukuran berapa pun menjadi payload job yang membuat driver
    menjalankan show + perintah interface per port ke kombinasi
    rack/slot/port mustahil jauh melampaui sasis mana pun."""
    from app.drivers.zte_c320 import validate_uplink_name

    if not isinstance(ports, dict) or (not ports and not allow_empty):
        raise ValidationAppError("Uplink port list is empty")
    if len(ports) > 64:
        raise ValidationAppError(
            "Uplink port list must contain at most 64 ports")
    out: dict[str, str] = {}
    for name, mode in ports.items():
        if mode not in ("tagged", "untagged"):
            raise ValidationAppError(f"Invalid port mode: {short_repr(mode)}")
        try:
            key = validate_uplink_name(str(name))
        except ValueError as exc:
            raise ValidationAppError(str(exc)) from exc
        if key in out and out[key] != mode:
            raise ValidationAppError(
                f"Port {key} is listed twice with conflicting modes")
        out[key] = mode
    return out


async def set_ports(db: AsyncSession, vlan_db_id: int, ports: dict[str, str],
                    user: User) -> int:
    """Konfigurasi tagged/untagged port uplink: enqueue job push, TANPA menulis DB dulu.

    Dulu `vlan.uplink_ports` ditulis saat enqueue, jadi job yang gagal pun membuat DB
    mengklaim konfigurasi yang tidak pernah sampai ke device. Sekarang yang
    ditulis saat enqueue hanya niat di payload job; `push_ports` (worker) yang
    menulis `uplink_ports` setelah driver sukses.

    Port yang DIHILANGKAN dari map dicabut dari device oleh driver
    (`no switchport vlan <vlan>` di `zte_c320.set_vlan_ports`, termasuk lepas
    PVID saat device menjawab 60591). Worker menghitung ulang port yang
    dicabut dari keadaan DB saat eksekusi, bukan hanya niat payload, lalu
    menulis `uplink_ports` persis map baru sesudah driver sukses.
    """
    require_manager(user)
    vlan = await _get_scoped(db, vlan_db_id, user, lock_olt=True)
    if vlan.olt_id is None:
        raise ConflictError("A global VLAN has no uplink ports; select a VLAN belonging to an OLT")
    if vlan.is_active is False:
        # VLAN belum terpasang di perangkat (push gagal/masih antre):
        # perintah switchport untuk VLAN yang belum ada hanya gagal di
        # perangkat. Push VLAN-nya dulu sampai aktif.
        raise ConflictError(
            f"VLAN {vlan.vlan_id} is not active on the OLT yet; push the VLAN first before configuring ports")
    ensure_writes_allowed()
    await _require_olt_active(db, vlan.olt_id)
    # Normalisasi selalu berjalan (bukan hanya saat daftar uplink
    # dikenal): payload job dan DB menyimpan bentuk kanonik yang sama
    # dengan perintah perangkat. Validasi terhadap daftar uplink OLT
    # menolak salah ketik 422 di muka; daftar kosong (belum pernah
    # tersinkron) mempertahankan perilaku longgar yang ada.
    # JSONB tersimpan disaring sanitasi yang sama dengan jalur
    # tampil (_uplink_ports_out): bentuk korup bukan dict membuat
    # sorted() di bawah meledak TypeError atas anggota campuran,
    # dan teks terurai menjadi karakter yang terkirim sebagai
    # port tercabut karangan ke worker (putaran 145).
    old = _uplink_ports_out(vlan.id, vlan.uplink_ports)
    # Map kosong sah hanya sebagai pencabutan semua port yang terpasang.
    ports = _normalize_ports(ports, allow_empty=bool(old))
    _exists, olt_uplink_ports = await _olt_column(
        db, vlan.olt_id, Olt.uplink_ports)
    # Daftar uplink OLT disaring sanitasi tampil yang sama
    # (olt_service._uplink_ports_out, putaran 423): teks korup
    # bukan nama port sebelumnya membuat known tidak kosong
    # sehingga port sah mana pun ditolak Unknown ports.
    from app.services.olt_service import (
        _uplink_ports_out as _olt_uplink_ports_out,
    )

    known = set(_olt_uplink_ports_out(
        vlan.olt_id, olt_uplink_ports))
    if known:
        unknown = sorted(p for p in ports if p not in known)
        if unknown:
            raise ValidationAppError(
                f"Unknown ports on this OLT: {', '.join(unknown)}")
    removed = sorted(p for p in old if p not in ports)
    job = await job_service.enqueue(db, "set_vlan_ports", olt_id=vlan.olt_id,
                                    payload={"vlan_db_id": vlan.id, "ports": ports,
                                             "removed_ports": removed},
                                    created_by=user.id)
    await log_activity(db, action="vlan.set_ports", entity_type="vlan", entity_id=str(vlan.id),
                       success=True, user_id=user.id, olt_id=vlan.olt_id, job_id=job.id,
                       after={"ports": ports, "removed_ports": removed})
    await db.commit()
    return job.id


async def delete_vlan(db: AsyncSession, vlan_db_id: int, user: User) -> int | None:
    """Global VLAN: hapus baris langsung. VLAN milik OLT: job hapus di device dulu,
    baris dihapus oleh worker setelah OLT menerima command."""
    require_manager(user)
    vlan = await _get_scoped(db, vlan_db_id, user, allow_deleted_olt=True, lock_olt=True)
    _require_global_write(vlan, user)
    # Kunci baris FOR UPDATE sebelum cek pemakaian (cermin
    # push_delete worker dan update_vlan): pengikat user_vlan
    # memegang FOR SHARE baris target sampai commit, jadi cek
    # pemakaian di sini membaca keadaan sesudah pengikat itu
    # commit dan tidak bisa melewatkan rujukan yang baru lahir.
    locked = await db.scalar(
        select(Vlan).where(Vlan.id == vlan.id).with_for_update()
        .execution_options(populate_existing=True))
    if locked is None:
        raise NotFoundError(f"VLAN {vlan_db_id} not found")
    vlan = locked
    await _ensure_unused(db, vlan)
    olt_deleted = False
    if vlan.olt_id is not None:
        exists, deleted_at = await _olt_column(
            db, vlan.olt_id, Olt.deleted_at)
        olt_deleted = exists and deleted_at is not None
    if vlan.olt_id is None or olt_deleted:
        # Zombie OLT terhapus: tidak ada perangkat untuk menerima job
        # hapus, baris dibersihkan langsung seperti VLAN global.
        # _ensure_unused hanya menghitung ONU aktif; FK dari baris ONU
        # ter-soft-delete menabrak delete keras selamanya. Kosongkan
        # rujukan baris terhapus dalam transaksi yang sama.
        detached = await master_data_repo.detach_deleted_onu_refs(
            db, Onu.vlan_id, vlan.id)
        # Nomor VLAN ditangkap sebelum try: rollback di handler
        # galat mengedaluarsakan atribut non-PK, dan membaca
        # vlan.vlan_id sesudahnya meledak MissingGreenlet
        # menjadi 500 alih-alih 409 yang dimaksud (putaran 214).
        vlan_number = vlan.vlan_id
        try:
            await db.delete(vlan)
            await log_activity(db, action="vlan.delete", entity_type="vlan", entity_id=str(vlan_db_id),
                               success=True, user_id=user.id,
                               after=({"detached_deleted_onu_refs": detached}
                                      if detached else None))
            await db.commit()
        except IntegrityError as exc:
            # Guard di atas seharusnya sudah menolak, tapi race tetap mungkin:
            # FK yang menabrak di sini harus jadi 409 yang bisa dibaca operator,
            # bukan 500.
            await db.rollback()
            raise ConflictError(f"VLAN {vlan_number} is still in use and cannot be deleted") from exc
        return None
    ensure_writes_allowed()
    await _require_olt_active(db, vlan.olt_id)
    # is_active TIDAK diubah saat enqueue: baris tetap tampil aktif sampai
    # worker sukses menghapusnya (lalu baris dihapus). Bila worker gagal, baris
    # tetap aktif apa adanya — tidak perlu "mengembalikan" nilai, karena nilai
    # aslinya tidak pernah diubah. Mengeset False saat enqueue adalah klaim
    # palsu yang sama seperti kasus buat VLAN di atas, hanya arah sebaliknya.
    job = await job_service.enqueue(db, "delete_vlan", olt_id=vlan.olt_id,
                                    payload={"vlan_db_id": vlan.id}, created_by=user.id)
    # Jejak permintaan hapus di sisi API (sebelumnya hanya ada jejak worker, jadi
    # permintaan hapus yang job-nya tidak pernah dieksekusi tidak punya jejak audit).
    await log_activity(db, action="vlan.delete_requested", entity_type="vlan",
                       entity_id=str(vlan.id), success=True, user_id=user.id,
                       olt_id=vlan.olt_id, job_id=job.id)
    await db.commit()
    return job.id


def _vlan_onu_scope(vlan: Vlan) -> list:
    """Saringan ONU untuk probe rujukan nomor VLAN: ONU hidup, dan
    untuk VLAN milik OLT hanya ONU OLT itu (VLAN global berlaku
    semua OLT). Satu bentuk untuk hapus dan ubah tipe."""
    scope = [Onu.deleted_at.is_(None)]
    if vlan.olt_id is not None:
        scope.append(Onu.olt_id == vlan.olt_id)
    return scope


def _shadow_olt_scope(vlan: Vlan) -> list:
    """Pengecualian OLT berbayang untuk probe rujukan nomor
    VLAN global (putaran 313 B313-1).

    Nomor yang sama bisa hidup sebagai baris global dan baris
    per-OLT; klasifikasi ONU di OLT berbayang mengikuti baris
    OLT-nya (effective_vlan_types, baris OLT menang), jadi
    rujukan nomor dari ONU di OLT itu bukan rujukan ke baris
    global: menghapus atau mengubah tipe baris global tidak
    mengubah apa pun bagi ONU tersebut. Probe nomor (layanan,
    WAN, port_configs) karena itu mengecualikan OLT yang
    punya baris sendiri bernomor sama — baris apa pun, aktif
    atau tidak, selaras effective_vlan_types yang tidak
    menyaring is_active. Probe FK ke id baris persis (primer,
    profil) dan rujukan tak-ber-OLT (preset, TR-069) tidak
    memakai pengecualian ini."""
    if vlan.olt_id is not None:
        return []
    return [Onu.olt_id.notin_(
        select(Vlan.olt_id).where(
            Vlan.vlan_id == vlan.vlan_id,
            Vlan.olt_id.is_not(None)))]


async def _ensure_type_change_coherent(
        db: AsyncSession, vlan: Vlan, new_type: str) -> None:
    """Tolak perubahan tipe hanya bila rujukan menjadi tidak koheren.

    Ke management: VLAN WAN ONU, preset, speed profile, dan
    konfigurasi port (port_configs) memakai nomor ini sebagai
    VLAN layanan — semuanya ditolak jalur pengikatan sesudah
    tipe menjadi management (_reject_management_vlan dan
    gerbang port aksi ONU), jadi mengubah tipe di bawahnya
    meninggalkan rujukan yang diam-diam rusak dan tidak bisa
    disimpan ulang. Dari management: profil TR-069 menunjuk
    nomor ini sebagai VLAN manajemen, atau ONU ber-IP
    manajemen aktif memasangnya sebagai VLAN manajemen
    terpasang (kandidat terpilih _installed_mgmt_vlan);
    mengubah tipenya membuat sinkron berhenti mengenali VLAN
    itu dan IP manajemen berpindah klasifikasi menjadi WAN.
    Rujukan service-port murni dan primer tidak ditolak:
    service_vlan_ids adalah kebenaran device dan primer
    dihitung ulang sesudah perubahan.
    """
    scope = _vlan_onu_scope(vlan)
    # Rujukan nomor dari OLT berbayang mengikuti baris OLT-nya
    # sendiri, bukan baris global ini (B313-1): mengubah tipe
    # baris global tidak mengubah klasifikasi ONU di sana.
    shadow_scope = _shadow_olt_scope(vlan)
    if new_type == "management":
        # Konfigurasi port eth/wifi terakhir (port_configs)
        # mengikat nomor ini di luar service-port: cermin
        # jsonpath _ensure_unused (putaran 290).
        port_ref = func.jsonb_path_exists(
            Onu.port_configs,
            text("'$.** ? (@.vlan_id == $n || @.allowed_vlans[*] == $n)'"),
            func.jsonb_build_object("n", vlan.vlan_id))
        if await db.scalar(select(Onu.id).where(
                port_ref, *scope, *shadow_scope).limit(1)) is not None:
            raise ConflictError(
                f"VLAN {vlan.vlan_id} is still bound to an ONU port "
                "configuration (port_configs) and cannot be changed "
                "to type management; change that port configuration "
                "first")
        wan_count = await db.scalar(select(func.count()).select_from(Onu).where(
            Onu.wan_vlan == vlan.vlan_id, *scope, *shadow_scope))
        if wan_count:
            raise ConflictError(
                f"VLAN {vlan.vlan_id} is still used as a WAN VLAN by "
                f"{wan_count} ONUs and cannot be changed to type "
                "management; change those ONUs' WAN VLAN first")
        preset_stmt = select(func.count()).select_from(OnuPreset).where(
            OnuPreset.vlan == vlan.vlan_id)
        if vlan.olt_id is not None:
            preset_stmt = preset_stmt.where(
                OnuPreset.owner_id.in_(olt_preset_owner_ids_stmt(vlan.olt_id)))
        if await db.scalar(preset_stmt):
            raise ConflictError(
                f"VLAN {vlan.vlan_id} is still used by an ONU preset (VLAN number "
                "in the preset) and cannot be changed to type management; "
                "change that preset first")
        if await db.scalar(select(func.count()).select_from(SpeedProfile).where(
                SpeedProfile.vlan_db_id == vlan.id)):
            raise ConflictError(
                f"VLAN {vlan.vlan_id} is still used by a speed profile and cannot "
                "be changed to type management; change that profile first")
    if vlan.type == "management" and new_type != "management":
        if await db.scalar(select(func.count()).select_from(Tr069Profile).where(
                Tr069Profile.mgmt_vlan == vlan.vlan_id)):
            raise ConflictError(
                f"VLAN {vlan.vlan_id} is still used by a TR-069 profile as a "
                "management VLAN and cannot be changed from type management")
        # VLAN manajemen terpasang ONU ber-IP manajemen aktif
        # (putaran 290): nomor terpilih _installed_mgmt_vlan
        # (kandidat management efektif, baris OLT menang atas
        # global, lalu urutan service-port) adalah bukti
        # pemasangan ip-host manajemen. Mengubah tipenya
        # membuat sinkron mengklasifikasi ulang IP manajemen
        # ONU itu menjadi WAN.
        installed = await _installed_mgmt_onu_count(db, vlan, scope)
        if installed:
            raise ConflictError(
                f"VLAN {vlan.vlan_id} is still the installed "
                f"management VLAN of {installed} ONUs with an "
                "active management IP and cannot be changed from "
                "type management; move those ONUs' management IP "
                "first")


async def _installed_mgmt_onu_count(db: AsyncSession, vlan: Vlan,
                                    scope: list) -> int:
    """ONU ber-IP manajemen aktif yang VLAN manajemen terpasangnya
    adalah nomor ini (definisi _installed_mgmt_vlan TR-069)."""
    from app.services.onu_service import clean_vlan_numbers

    candidates = (await db.execute(select(
        Onu.id, Onu.olt_id, Onu.service_vlan_ids).where(
            Onu.mgmt_ip_mode.in_(("dhcp", "static")),
            Onu.service_vlan_ids.contains([vlan.vlan_id]),
            *scope))).all()
    if not candidates:
        return 0
    by_olt: dict[int, list] = {}
    for row in candidates:
        by_olt.setdefault(row.olt_id, []).append(row)
    count = 0
    for olt_id, rows in by_olt.items():
        numbers = {n for row in rows
                   for n in clean_vlan_numbers(row.service_vlan_ids)}
        master_rows = (await db.execute(select(
            Vlan.vlan_id, Vlan.olt_id, Vlan.type).where(
                Vlan.vlan_id.in_(numbers),
                (Vlan.olt_id == olt_id) | Vlan.olt_id.is_(None)))).all()
        eff = onu_repo.effective_vlan_types(
            [(int(n), o, t) for n, o, t in master_rows], olt_id)
        for row in rows:
            picked = None
            mgmt = [n for n in clean_vlan_numbers(row.service_vlan_ids)
                    if eff.get(n, (None, None))[1] == "management"]
            for n in mgmt:
                if eff[n][0] is not None:
                    picked = n
                    break
            if picked is None and mgmt:
                picked = mgmt[0]
            # Nomor terpilih hanya terpasang dari baris ini
            # bila sumber efektifnya baris ini (B313-1):
            # nomor sama yang bersumber baris OLT tidak
            # berubah klasifikasinya saat baris global
            # meninggalkan management, dan sebaliknya.
            if picked == vlan.vlan_id \
                    and eff[picked][0] == vlan.olt_id:
                count += 1
    return count


async def _recompute_primaries_after_type_change(
        db: AsyncSession, vlan: Vlan) -> int:
    """Hitung ulang primer ONU yang terpengaruh perubahan tipe.

    Kandidat: ONU dalam cakupan yang daftar layanannya memuat nomor
    ini atau primernya menunjuk baris ini. Primer baru = nomor
    layanan pertama yang tipe efektifnya bukan management dan punya
    baris aktif non-management (baris OLT sendiri diutamakan atas
    global), definisi yang sama dengan _primary_vlan sinkron dan
    _replacement_primary_vlan_id. Mengembalikan jumlah ONU yang
    primernya berubah."""
    scope = _vlan_onu_scope(vlan)
    # Kunci baris kandidat ONU FOR UPDATE terurut id sebelum
    # menghitung primer (putaran 294 B294-4): bentuk lama
    # membaca daftar layanan tanpa kunci lalu UPDATE primer per
    # daftar id dari potret itu, jadi sinkron metadata yang
    # commit daftar layanan + primer baru di antara SELECT dan
    # UPDATE tertimpa primer hasil hitungan daftar lama.
    # Bacaan terkunci menunggu UPDATE sinkron yang sedang
    # berjalan lalu membaca daftar ter-commit terbaru; sinkron
    # berikutnya yang menunggu kunci ini menghitung ulang
    # primer dari daftar perangkatnya sesudah commit kita.
    candidates = (await db.execute(select(
        Onu.id, Onu.olt_id, Onu.vlan_id, Onu.service_vlan_ids).where(
            (Onu.service_vlan_ids.contains([vlan.vlan_id]))
            | (Onu.vlan_id == vlan.id), *scope)
        .order_by(Onu.id).with_for_update())).all()
    if not candidates:
        return 0
    changed = 0
    by_olt: dict[int, list] = {}
    for row in candidates:
        by_olt.setdefault(row.olt_id, []).append(row)
    for olt_id, rows in by_olt.items():
        numbers = {int(n) for row in rows
                   for n in (row.service_vlan_ids or [])}
        master_rows = (await db.execute(select(
            Vlan.id, Vlan.vlan_id, Vlan.olt_id, Vlan.type,
            Vlan.is_active).where(
                Vlan.vlan_id.in_(numbers),
                (Vlan.olt_id == olt_id) | Vlan.olt_id.is_(None)))).all()
        eff = onu_repo.effective_vlan_types(
            [(int(n), o, t) for _pk, n, o, t, _a in master_rows], olt_id)
        candidate_pk: dict[int, dict[bool, int]] = {}
        for pk, number, row_olt_id, type_, active in master_rows:
            if type_ == "management" or active is not True:
                continue
            candidate_pk.setdefault(int(number), {})[row_olt_id is not None] = int(pk)
        # Kelompokkan per primer baru: nilai hasilnya hanya
        # segelintir PK master, jadi satu UPDATE per kelompok
        # menggantikan UPDATE per baris (kandidat VLAN global
        # bisa sebesar seluruh ONU pemakai nomor itu, B253-1).
        by_primary: dict[int | None, list[int]] = {}
        for row in rows:
            new_primary = None
            for number in row.service_vlan_ids or []:
                number = int(number)
                if eff.get(number, (None, None))[1] == "management":
                    continue
                picks = candidate_pk.get(number, {})
                new_primary = picks.get(True, picks.get(False))
                if new_primary is not None:
                    break
            if new_primary != row.vlan_id:
                by_primary.setdefault(new_primary, []).append(row.id)
        for new_primary, onu_ids in by_primary.items():
            result = await db.execute(update(Onu).where(
                Onu.id.in_(onu_ids)).values(vlan_id=new_primary))
            changed += result.rowcount or 0
    return changed


async def _ensure_unused(db: AsyncSession, vlan: Vlan, reason: str = "deleted") -> None:
    """Tolak bila VLAN masih dirujuk — sebagai FK, angka, maupun JSONB.

    Perhatian kolom (bug lama): `Onu.vlan_id` adalah FK ke `vlans.id` (id baris),
    BUKAN nomor VLAN. Membandingkannya dengan `vlan.vlan_id` (nomor 1-4094) membuat
    guard hampir selalu lolos. Untuk VLAN global (`olt_id` NULL) rujukan nomor
    dari OLT mana pun menghalangi hapus, kecuali OLT berbayang yang baris
    VLAN-nya sendiri adalah master efektif nomor itu (B313-1).
    `reason` hanya mengubah kata kerja di pesan error (hapus vs mengubah tipe).
    """
    # Tujuh probe rujukan murah (LIMIT 1 terindeks) dalam satu
    # pernyataan UNION ALL berlabel, pola _validate_master_filters:
    # bentuk lama membayar sampai tujuh round trip berurutan pada
    # tiap hapus/ubah tipe VLAN yang lolos. Label dinilai di Python
    # menurut urutan prioritas yang sama persis, jadi pesan yang
    # terlempar untuk rujukan ganda tidak berubah. Probe jsonpath
    # port_configs di bawah tetap terpisah dan terakhir: ia yang
    # mahal, dan hanya perlu jalan bila ketujuh probe ini bersih.
    # Referensi non-FK (angka VLAN perangkat, bukan id baris): preset, service-port
    # yang terpasang, dan VLAN WAN. Untuk VLAN milik OLT, batasi ke ONU OLT itu;
    # untuk VLAN global, berlaku untuk semua OLT.
    onu_scope = _vlan_onu_scope(vlan)
    preset_stmt = select(literal("preset").label("label"),
                         OnuPreset.id.label("id")).where(
                             OnuPreset.vlan == vlan.vlan_id)
    if vlan.olt_id is not None:
        # Hanya preset pemilik yang boleh menargetkan OLT ini
        # (pemilik + penerima akses bersama) yang menghalangi —
        # preset tenant tanpa akses tidak boleh memblokir hapus
        # VLAN tenant ini. Subquery menjaga probe tetap satu
        # pernyataan UNION (putaran 115).
        preset_stmt = preset_stmt.where(
            OnuPreset.owner_id.in_(olt_preset_owner_ids_stmt(vlan.olt_id)))
    # Baris VLAN lain bisa menunjuk nomor ini sebagai user_vlan
    # (target translate): menghapus targetnya meninggalkan rujukan
    # menggantung. Target translate berlaku per OLT, jadi untuk
    # VLAN OLT hanya baris OLT yang sama yang menghalangi. Untuk
    # VLAN global, perujuk di OLT yang punya baris sendiri
    # bernomor target menunjuk baris OLT itu sebagai target
    # efektifnya (B313-1), jadi hanya perujuk global atau
    # perujuk di OLT tak berbayang yang menghalangi.
    user_vlan_stmt = select(literal("user_vlan").label("label"),
                            Vlan.id.label("id")).where(
                                Vlan.user_vlan == vlan.vlan_id,
                                Vlan.id != vlan.id)
    if vlan.olt_id is not None:
        user_vlan_stmt = user_vlan_stmt.where(Vlan.olt_id == vlan.olt_id)
    else:
        eff_target = aliased(Vlan, name="vlan_eff_target")
        user_vlan_stmt = user_vlan_stmt.where(~exists(
            select(eff_target.id).where(
                eff_target.vlan_id == vlan.vlan_id,
                eff_target.olt_id == Vlan.olt_id)))
    # Probe nomor mengecualikan OLT berbayang (B313-1).
    shadow_scope = _shadow_olt_scope(vlan)
    branches = [
        ("primer", select(literal("primer").label("label"),
                          Onu.id.label("id")).where(
                              Onu.vlan_id == vlan.id,
                              Onu.deleted_at.is_(None)).limit(1)),
        ("profil", select(literal("profil").label("label"),
                          SpeedProfile.id.label("id")).where(
                              SpeedProfile.vlan_db_id == vlan.id).limit(1)),
        ("preset", preset_stmt.limit(1)),
        ("layanan", select(literal("layanan").label("label"),
                           Onu.id.label("id")).where(
                               Onu.service_vlan_ids.contains([vlan.vlan_id]),
                               *onu_scope, *shadow_scope).limit(1)),
        ("wan", select(literal("wan").label("label"),
                       Onu.id.label("id")).where(
                           Onu.wan_vlan == vlan.vlan_id,
                           *onu_scope, *shadow_scope).limit(1)),
        # Profil TR-069 merujuk VLAN manajemen lewat nomor
        # (mgmt_vlan), bukan FK: menghapus baris master atau
        # mengubah tipenya dari management membuat sinkron IP
        # manajemen berhenti mengenali VLAN itu sebagai manajemen,
        # padahal push profil tetap memasangnya di perangkat.
        # Profil bersifat global (tanpa pemilik/OLT), jadi
        # rujukannya menghalangi VLAN global maupun VLAN OLT mana
        # pun, pola sama dengan preset untuk VLAN global.
        ("tr069", select(literal("tr069").label("label"),
                         Tr069Profile.id.label("id")).where(
                             Tr069Profile.mgmt_vlan == vlan.vlan_id).limit(1)),
        ("user_vlan", user_vlan_stmt.limit(1)),
    ]
    found = {str(label) for label, _id in await db.execute(
        union_all(*[branch for _label, branch in branches]))}
    messages = {
        "primer": f"VLAN {vlan.vlan_id} is still used by an ONU as its primary VLAN and cannot be {reason}",
        "profil": f"VLAN {vlan.vlan_id} is still used by a speed profile and cannot be {reason}",
        "preset": f"VLAN {vlan.vlan_id} is still used by an ONU preset (VLAN number in the preset), "
                  f"cannot be {reason}",
        "layanan": f"VLAN {vlan.vlan_id} is still installed on an ONU device (service VLAN), "
                   f"cannot be {reason}",
        "wan": f"VLAN {vlan.vlan_id} is still used as an ONU WAN VLAN and cannot be {reason}",
        "tr069": f"VLAN {vlan.vlan_id} is still used by a TR-069 profile as a "
                 f"management VLAN and cannot be {reason}",
        "user_vlan": f"VLAN {vlan.vlan_id} is still the user VLAN of another VLAN row, "
                     f"cannot be {reason}",
    }
    for label, _branch in branches:
        if label in found:
            raise ConflictError(messages[label])
    # Konfigurasi port eth/wifi terakhir yang ditulis Nexfiber
    # (port_configs) mengikat nomor VLAN per port (vlan_id port
    # access/hybrid dan allowed_vlans trunk/hybrid) di luar
    # service-port yang sudah dicek lewat service_vlan_ids di atas.
    # jsonpath lax: kunci yang tidak ada pada objek lain di pohon
    # menghasilkan himpunan kosong, bukan galat.
    port_ref = func.jsonb_path_exists(
        Onu.port_configs,
        text("'$.** ? (@.vlan_id == $n || @.allowed_vlans[*] == $n)'"),
        func.jsonb_build_object("n", vlan.vlan_id))
    if await db.scalar(select(Onu.id).where(
            port_ref, *onu_scope, *shadow_scope).limit(1)) is not None:
        raise ConflictError(
            f"VLAN {vlan.vlan_id} is still bound to an ONU port configuration "
            f"(port_configs) and cannot be {reason}")
    # Keanggotaan port uplink VLAN itu sendiri (uplink_ports,
    # terisi job set_vlan_ports dan sinkron stanza perangkat):
    # menghapus VLAN yang masih dibawa port uplink menyerahkan
    # nasib keanggotaan switchport-nya ke penolakan perangkat
    # atas `no vlan` (job gagal generik) atau pelepasan diam-
    # diam di perangkat, padahal rujukan lain ditolak eksplisit
    # di muka. Hanya hapus yang ditolak: ganti tipe master
    # tidak terhalang keanggotaan uplink. Map dibaca lewat
    # sanitasi tampil yang sama, jadi JSONB korup bukan bukti
    # keanggotaan (putaran 196).
    if reason == "deleted":
        carried = _uplink_ports_out(vlan.id, vlan.uplink_ports)
        if carried:
            raise ConflictError(
                f"VLAN {vlan.vlan_id} is still carried by uplink ports "
                f"({', '.join(sorted(carried))}) and cannot be deleted; "
                "remove its ports first via the uplink port settings")


# --- worker handlers ---------------------------------------------------------

async def _load(db: AsyncSession, job: Job) -> Vlan:
    vlan_id = payload_id(job_payload(job).get("vlan_db_id"), "vlan_db_id")
    vlan = await db.get(Vlan, vlan_id)
    if vlan is None:
        raise NotFoundError(f"VLAN {vlan_id} not found")
    return vlan


def _payload_removed_ports(payload: dict) -> list[str]:
    """Port tercabut dari payload worker: daftar nama uplink sah.

    Payload lama/rusak berbentuk teks akan terurai menjadi karakter
    oleh set comprehension dan mengalir ke driver sebagai nama port
    karangan; validasi bentuknya di worker sebelum driver dipanggil."""
    from app.drivers.zte_c320 import validate_uplink_name

    raw = payload.get("removed_ports")
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValidationAppError("removed_ports must be a list")
    removed: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            raise ValidationAppError("removed_ports must be a list of port names")
        removed.append(validate_uplink_name(item))
    return removed


async def _record(db: AsyncSession, job: Job, vlan: Vlan, action: str,
                  result: DriverResult) -> None:
    # Pola sama dengan onu_service._record: log command mentah, commit sebelum raise.
    if not await job_repo.claim_owned(
            db, job.id, getattr(job, "started_at", None)):
        # Klaim berpindah (zombie): job.result di bawah ditulis
        # lewat flush ORM tanpa syarat token dan akan menimpa
        # result klaim pengganti yang sudah terminal. Jalur
        # sukses sama berbahayanya: mutasi sesudah _record
        # (is_active, uplink_ports, delete baris) ikut
        # ter-commit worker di atas hasil klaim pengganti
        # (putaran 327, pola onu_service._record). Buang
        # mutasi pending, simpan hanya log pertukarannya
        # (putaran 269 C2).
        vlan_id, olt_id = vlan.id, vlan.olt_id
        job_id, created_by = job.id, job.created_by
        await db.rollback()
        await log_activity(db, action=action, entity_type="vlan",
                           entity_id=str(vlan_id), success=result.success,
                           user_id=created_by, job_id=job_id, olt_id=olt_id,
                           raw_command=result.raw_command,
                           raw_output=result.raw_output)
        await db.commit()
        if not result.success:
            raise result_error(result, "OLT rejected command")
        raise DriverError(
            "The job was superseded by a newer claim; this "
            "execution stopped before changing anything else")
    await log_activity(db, action=action, entity_type="vlan", entity_id=str(vlan.id),
                       success=result.success, user_id=job.created_by, job_id=job.id,
                       olt_id=vlan.olt_id, raw_command=result.raw_command,
                       raw_output=result.raw_output)
    if not result.success:
        # mark_failed tidak menulis job.result, dan worker me-rollback sebelum menandai
        # gagal — jadi jejak CLI harus ikut commit di sini supaya UI tetap bisa
        # menampilkannya saat aksi gagal.
        job.result = {"debug_log": debug_log(result)}
        await db.commit()
        raise result_error(result, "OLT rejected command")


async def push_create(db: AsyncSession, job: Job, driver: OltDriver) -> dict:
    ensure_writes_allowed()
    vlan = await _load(db, job)
    # Baris warisan berdescription spasi saja (sebelum kanonisasi
    # putaran 359) tetap jatuh ke cadangan nama: description
    # kosong bukan deskripsi yang bisa dipasang perangkat.
    description = (vlan.description or "").strip() or vlan.name
    result = await driver.create_vlan(vlan.vlan_id, description)
    await _record(db, job, vlan, "vlan.push_create", result)
    vlan.is_active = True
    return {"debug_log": debug_log(result)}


async def push_delete(db: AsyncSession, job: Job, driver: OltDriver) -> dict:
    ensure_writes_allowed()
    # Kunci baris VLAN FOR UPDATE sebelum cek pemakaian dan tahan sampai
    # CLI + delete + commit selesai (commit dilakukan worker sesudah
    # handler kembali). Tanpa kunci, penugasan VLAN ke ONU yang bersamaan
    # selama jendela CLI membuat commit hapus menabrak FK SESUDAH VLAN
    # hilang di perangkat: job gagal generik dan DB menampilkan VLAN
    # yang perangkatnya sudah tidak punya. Kunci FOR UPDATE menahan
    # KEY SHARE penugasan FK baru sampai transaksi ini selesai.
    vlan_id = payload_id(job_payload(job).get("vlan_db_id"), "vlan_db_id")
    vlan = await db.scalar(
        select(Vlan).where(Vlan.id == vlan_id).with_for_update())
    if vlan is None:
        raise NotFoundError(f"VLAN {vlan_id} not found")
    # Cek ulang pemakaian di worker: menutup race enqueue->eksekusi (VLAN yang
    # tadinya tidak terpakai bisa dipakai ONU/profile/preset baru selama job
    # mengantre). Bila guard ini menolak, perintah TIDAK dikirim dan job gagal
    # dengan ConflictError — baris tetap ada, perangkat tidak disentuh.
    await _ensure_unused(db, vlan)
    result = await driver.delete_vlan(vlan.vlan_id)
    await _record(db, job, vlan, "vlan.push_delete", result)
    # Cek ulang sesudah CLI (pertahanan berlapis): rujukan yang terlanjur
    # ada harus menggagalkan penghapusan DB secara jujur, bukan menabrak
    # FK sebagai galat generik.
    await _ensure_unused(db, vlan)
    # Rujukan FK dari baris ONU ter-soft-delete tidak menghalangi cek aktif
    # di atas, tetapi menabrak FK saat delete keras. Kosongkan FK baris
    # terhapus itu sesudah CLI sukses dan sebelum delete, dalam transaksi
    # yang sama dengan delete-nya.
    await db.execute(
        update(Onu).where(Onu.vlan_id == vlan.id, Onu.deleted_at.is_not(None))
        .values(vlan_id=None))
    await db.delete(vlan)
    return {"debug_log": debug_log(result)}


async def push_ports(db: AsyncSession, job: Job, driver: OltDriver) -> dict:
    ensure_writes_allowed()
    vlan = await _load(db, job)
    if vlan.is_active is False:
        # Job lama yang antre sebelum gate enqueue ada: VLAN yang belum
        # terpasang tidak boleh menerima perintah switchport.
        raise ConflictError(
            f"VLAN {vlan.vlan_id} is not active on the OLT yet; push the VLAN first before configuring ports")
    # Payload job lama bisa kosong atau belum ternormalisasi (antre
    # sebelum validasi enqueue ada): validasi ulang di worker supaya
    # job kosong gagal permanen, bukan sukses palsu dari driver.
    # Port yang dicabut dihitung dari DB saat eksekusi (keadaan perangkat
    # terakhir yang tercatat), bukan hanya payload: job yang antre lama
    # tidak boleh melewatkan port yang terpasang sesudah enqueue. Payload
    # `removed_ports` tetap dihormati sebagai niat operator. Map port
    # kosong sah hanya bila pencabutan itu ada (cabut semua port).
    old = _uplink_ports_out(vlan.id, vlan.uplink_ports)
    payload = job_payload(job)
    payload_removed = _payload_removed_ports(payload)
    ports = _normalize_ports(payload.get("ports", {}),
                             allow_empty=bool(old or payload_removed))
    removed = sorted({p for p in old if p not in ports}
                     | {p for p in payload_removed if p not in ports})
    result = await driver.set_vlan_ports(vlan.vlan_id, ports,
                                         removed_ports=tuple(removed))
    await _record(db, job, vlan, "vlan.push_ports", result)
    # BARU ditulis di sini (setelah driver sukses), bukan saat enqueue.
    # Driver sudah mencabut port yang dihilangkan dari perangkat, jadi DB
    # kini persis map baru: tidak ada lagi port hantu yang diklaim masih
    # terpasang padahal operator sudah menghilangkannya.
    vlan.uplink_ports = dict(ports)
    out: dict = {"debug_log": debug_log(result), "ports": len(ports)}
    if removed:
        out["removed_ports"] = removed
    return out
