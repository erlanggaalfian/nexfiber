"""Periodic OLT -> DB sync (PRD 4.4), called by the worker. Each function takes an open
session + built driver, does the work, and leaves committing to the caller.
"""

import asyncio
import hashlib
import ipaddress
import logging
from dataclasses import asdict
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, exists, func, or_, select, tuple_, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only
from sqlalchemy.orm.attributes import set_committed_value

from app.core.config import settings
from app.core.db import device_key, id_in, snmp_device_lock, snmp_lock_for
from app.core.exceptions import DriverError, ForbiddenError, SessionRefusedError
from app.core.payload_int import safe_float
from app.core.security import decrypt_secret, encrypt_secret, encrypt_secret_if_changed
from app.core.serial import normalize_serial, serial_verdict
from app.core.signal import (OPTICAL_COLUMNS, SEEN_STAMP_MAX_AGE,
                             SYNC_STAMP_MAX_AGE, clear_optical,
                             olt_reject_below_dbm, same_numeric_2dp,
                             stamp_stale_clause, sync_stamp_stale,
                             valid_rx_dbm)
from app.drivers.base import OltDriver
from app.drivers.errors import redacted_error_text, result_error
from app.drivers.onu_report import wan_vlan_not_management
from app.drivers.types import OltHealth
from app.models.activity_log import ActivityLog
from app.models.job import Job
from app.models.olt import Olt, OltConfigBackup, PonPort
from app.models.onu import Onu, OnuAdminState, OnuSignalHistory, OnuStatus
from app.models.splitter import Splitter
from app.models.unconfigured_onu import UnconfiguredOnu
from app.models.vlan import Vlan
from app.repositories import activity_log_repo, job_repo, olt_repo, onu_repo
from app.repositories.activity_log_repo import log_activity
from app.services import master_data_service, onboarding_sync

log = logging.getLogger("nexfiber.sync")

# Celah minimum antarbaris histori optik satu ONU (putaran 177 E):
# rancangan sinyal optik 15 menit (AGENTS.md); siklus yang lebih
# rapat tetap memperbarui baris ONU, histori mengikuti rancangan.
OPTICAL_HISTORY_MIN_GAP = timedelta(minutes=15)


def _candidate_static_trio(row) -> tuple[str, str | None, str | None] | None:
    """Trio statis kandidat ip-host yang siap disimpan, atau None.

    Kandidat bentuk lama (tuple 3) dan kandidat bukan static
    menjawab None. Parser perangkat sudah memvalidasi trio
    sebagai kesatuan, tetapi snapshot dari driver/fixture lain
    tidak boleh menyimpan trio mustahil: mask/gateway dinilai
    ulang di sini, DNS tidak sah menjadi None tanpa membatalkan
    trio (DNS bukan anggota kesatuan subnet).

    Gateway sentinel 0.0.0.0 atau absen pada kandidat static
    ber-mask sah adalah bukti perangkat tidak punya gateway
    (render ip-host perangkat, putaran 284): mask disimpan dan
    gateway dikosongkan. Bentuk lama menjawab None untuk trio
    itu sehingga gateway simpanan lama bertahan menempel pada
    IP baru dan modal Mode ONU/Mgmt IP mem-prefill gateway
    yang tidak ada di perangkat.
    """
    if not row or len(row) < 5 or row[1] != "static" or not row[2]:
        return None
    from app.core.ipv4 import (
        StaticIpv4Error,
        normalize_ipv4,
        normalize_netmask,
        normalize_static_ipv4,
        parse_host_ipv4,
    )

    dns = None
    if len(row) > 5 and row[5]:
        try:
            dns = normalize_ipv4(row[5], "DNS")
        except StaticIpv4Error:
            dns = None
    gateway_token = row[4].strip() if isinstance(row[4], str) else row[4]
    if gateway_token in (None, "", "0.0.0.0"):
        ip = parse_host_ipv4(row[2])
        if ip is None:
            return None
        try:
            mask = normalize_netmask(row[3])
        except StaticIpv4Error:
            return None
        network = ipaddress.IPv4Network(f"{ip}/{mask}", strict=False)
        addr = ipaddress.IPv4Address(ip)
        if network.prefixlen < 31 and addr in (
                network.network_address, network.broadcast_address):
            return None
        return mask, None, dns
    try:
        _ip, mask, gateway = normalize_static_ipv4(
            row[2], row[3], row[4], ip_label="IP Address")
    except StaticIpv4Error:
        return None
    return mask, gateway, dns


def _indices_snapshot(value):
    """Potret service_port_indices untuk perbandingan berubah/tidak.

    Salinan daftar supaya mutasi sesudahnya tidak mengaburkan
    perbandingan _before/_after; bentuk bukan daftar (JSONB korup
    hasil suntingan manual) dipertahankan apa adanya sebagai
    nilai pembanding, bukan list() yang meledak TypeError dan
    menggagalkan seluruh adopsi inventaris OLT tiap siklus
    (putaran 145)."""
    return list(value) if isinstance(value, (list, tuple)) else value


# Kolom yang benar-benar dibaca/ditulis tiga pemakai _onus_by_position
# (sync_onu_status, sync_onu_metadata_snmp, sync_onu_optical) plus
# onboarding_sync.sync_onu_metadata yang memakai ulang instans yang
# sama dari identity map pada jalur metadata (turunan deskripsi +
# provisioning SNMP). Kolom berat/rahasia (port_configs JSONB,
# *_password_enc, IP, koordinat, WAN/PPPoE) tidak pernah disentuh
# jalur-jalur ini, jadi tidak dimuat tiap menit untuk seluruh armada.
# DAFTAR INI WAJIB mencakup setiap atribut yang diakses pemakai:
# atribut di luar load_only pada sesi async memicu lazy-load sinkron
# yang gagal (MissingGreenlet), bukan query tambahan yang diam-diam
# benar.
_POSITION_ONU_COLUMNS = (
    Onu.id, Onu.olt_id, Onu.pon_port_id, Onu.onu_index, Onu.serial_number,
    Onu.status, Onu.config_state,
    Onu.rx_power_dbm, Onu.tx_power_dbm, Onu.olt_rx_power_dbm,
    Onu.temperature_c, Onu.voltage_v, Onu.bias_current_ma,
    Onu.last_down_at, Onu.last_down_reason, Onu.last_seen_at,
    Onu.last_sync_at, Onu.registered_at, Onu.deleted_at,
    Onu.name, Onu.customer_name, Onu.device_name,
    Onu.description, Onu.device_description,
    Onu.onu_type, Onu.onu_type_id,
    Onu.zone_id, Onu.splitter_id, Onu.splitter_port,
    Onu.address, Onu.contact, Onu.external_id,
    Onu.vlan_id, Onu.service_vlan_ids,
    Onu.download_speed_profile_id, Onu.upload_speed_profile_id,
    Onu.line_profile_id, Onu.srv_profile_id, Onu.distance_m,
)


async def _detach_splitter_if_pon_mismatch(db: AsyncSession, onu) -> bool:
    """Lepas splitter terpasang yang terikat PON lain dari posisi ONU.

    Device adalah sumber kebenaran posisi: ONU yang terbukti
    berpindah PON di device tidak bisa tetap ditempeli splitter
    yang terikat PON asal (invariant splitter-PON yang dijaga
    _update_info_onu/_check_authorize). Mempertahankannya membuat
    port splitter tampil terpakai ONU di pohon PON lain dan setiap
    edit info berikutnya ditolak. Splitter tanpa ikatan PON tetap
    sah di PON mana pun. Mengembalikan True bila dilepas."""
    splitter_id = getattr(onu, "splitter_id", None)
    if splitter_id is None:
        return False
    # pon_port_id saja (putaran 596): gerbang ini hanya menilai
    # ikatan PON splitter; baris hilang dan pon_port_id NULL
    # sama-sama berarti tidak melepas, persis bentuk lama.
    pon_port_id = await db.scalar(select(Splitter.pon_port_id).where(
        Splitter.id == splitter_id))
    if pon_port_id is None or pon_port_id == onu.pon_port_id:
        return False
    onu.splitter_id = None
    onu.splitter_port = None
    return True


async def _onus_by_position(db: AsyncSession, olt_id: int) -> dict[tuple[int, int, int], Onu]:
    # Baris tanpa onu_index (authorize menunggu ID, atau posisi dipakai ulang
    # serial baru) tidak punya posisi perangkat: tidak akan pernah cocok
    # dengan sampel, dan kunci None-nya membuat sorted() di sync_onu_status
    # meledak ('<' int vs NoneType) — insiden produksi 2026-12-01 19:23-22:23,
    # poll status gagal tiap menit sampai barisnya ter-auto-hapus. Pola guard
    # sama dengan onboarding_sync._onus_by_position.
    rows = await db.execute(
        select(PonPort.slot, PonPort.port, Onu)
        .join(Onu, Onu.pon_port_id == PonPort.id)
        .where(Onu.olt_id == olt_id, Onu.deleted_at.is_(None),
               Onu.onu_index.is_not(None))
        .options(load_only(*_POSITION_ONU_COLUMNS))
    )
    return {(slot, port, onu.onu_index): onu for slot, port, onu in rows}

async def _pon_ports_by_position(db: AsyncSession, olt_id: int) -> dict[tuple[int, int], int]:
    rows = await db.execute(
        select(PonPort.slot, PonPort.port, PonPort.id).where(PonPort.olt_id == olt_id)
    )
    return {(slot, port): pon_id for slot, port, pon_id in rows}

async def _lock_olt_row_before_pon_writes(db: AsyncSession, olt_id: int) -> None:
    """Kunci baris OLT FOR UPDATE sebelum tulisan baris PonPort apa pun.

    Urutan kunci global fase tulis sinkron adalah OLT lalu PonPort
    lalu ONU (lock_olt_for_write_phase). Pemanggil yang sudah
    memegang kunci itu tidak berubah perilakunya (kunci baris yang
    sama dalam transaksi yang sama tidak menunggu), tetapi jalur
    refresh PON metrik memanggil _upsert_pon_ports SESUDAH commit
    fase health melepas kunci OLT-nya: transaksi barunya mengunci
    baris PonPort lebih dulu lalu menunggu baris OLT pada UPDATE
    pon_port_count, melawan sync_unconfigured yang memegang OLT
    dan menunggu PonPort — deadlock ShareLock terukur di produksi
    2026-12-07 (OLT 158, job 142324 dan berulang). Mengunci OLT di
    titik choke ini membuat urutannya tunggal untuk semua
    pemanggil, termasuk pemanggil masa depan. Sesi non-Postgres
    (fake tes) melewatinya: tidak ada transaksi bersamaan di sana.
    """
    bind = getattr(db, "bind", None)
    dialect = getattr(bind, "dialect", None)
    if getattr(dialect, "name", None) != "postgresql":
        return
    await db.execute(
        select(Olt.id).where(Olt.id == olt_id).with_for_update())


async def _upsert_pon_ports(
    db: AsyncSession, olt_id: int, ports: dict[tuple[int, int], int | None], now: datetime
) -> None:
    """Auto-register PON ports seen on the OLT; never deletes (user decision).

    Jumlah port PON adalah hasil scan aplikasi, bukan isian operator
    (keputusan pemilik 2026-12-05): sesudah upsert, pon_port_count
    OLT ditulis dari hitungan baris PonPort yang terdeteksi, supaya
    kapasitas yang tampil selalu mengikuti device nyata.
    """
    await _lock_olt_row_before_pon_writes(db, olt_id)
    if ports:
        stmt = insert(PonPort).values([
            {"olt_id": olt_id, "slot": slot, "port": port, "ifindex": ifindex, "last_sync_at": now}
            for (slot, port), ifindex in sorted(ports.items())
        ])
        # DO UPDATE berpenjaga (putaran 231 E): sync_unconfigured
        # memanggil upsert ini tiap menit dengan seluruh port
        # perangkat, dan bentuk lama meng-UPDATE setiap baris
        # PonPort tiap menit hanya untuk menggeser last_sync_at
        # (terukur produksi 2026-12-09: 481.967 UPDATE, 136
        # baris). Baris kini hanya ditulis bila ifindex hasil
        # coalesce benar-benar berubah atau cap last_sync_at
        # menua melewati SYNC_STAMP_MAX_AGE (ambang cap sinkron
        # yang sama dengan jalur ONU); cap PON hanya dibaca
        # tampilan PonPortOut, jadi kesegaran sebatas ambang itu
        # tidak mengubah makna apa pun. INSERT port baru tidak
        # berubah.
        await db.execute(stmt.on_conflict_do_update(
            constraint="uq_ponport_olt_slot_port",
            set_={"ifindex": func.coalesce(stmt.excluded.ifindex, PonPort.ifindex),
                  "last_sync_at": now},
            where=or_(
                PonPort.ifindex.is_distinct_from(
                    func.coalesce(stmt.excluded.ifindex, PonPort.ifindex)),
                stamp_stale_clause(
                    PonPort.last_sync_at, now, SYNC_STAMP_MAX_AGE)),
        ))
    # IS DISTINCT FROM: sinkron status semenit memanggil fungsi ini
    # walau tidak ada port baru; tanpa penjaga ini baris OLT ditulis
    # ulang tiap menit (WAL dan updated_at bergerak tanpa perubahan
    # makna, pola yang sama dihindari _refresh_pon_oper_states).
    detected = select(func.count()).where(
        PonPort.olt_id == olt_id).scalar_subquery()
    await db.execute(
        update(Olt).where(
            Olt.id == olt_id,
            Olt.pon_port_count.is_distinct_from(detected)).values(
            pon_port_count=detected))

def _mark_olt_ok(olt: Olt, now: datetime) -> None:
    olt.status = "online"
    olt.last_sync_at = now
    olt.last_error = None


async def _pon_admin_busy_pairs(db: AsyncSession, olt_id: int) -> set[tuple[int, int]]:
    """(slot, port) yang job pon_port_admin-nya pending/running.

    Payload job membawa pon_port_id; nilai bukan int sejati
    (bool/teks dari payload rusak) dilewati, bukan ditebak.
    Jumlah job admin aktif kecil, jadi pemetaan id ke pasangan
    cukup dua query ramping per siklus sinkron."""
    payloads = (await db.execute(
        select(Job.payload).where(
            Job.job_type == "pon_port_admin",
            Job.olt_id == olt_id,
            Job.status.in_(("pending", "running"))))).scalars().all()
    busy_ids = {
        payload["pon_port_id"] for payload in payloads
        if isinstance(payload, dict)
        and type(payload.get("pon_port_id")) is int
        and payload["pon_port_id"] > 0
    }
    if not busy_ids:
        return set()
    rows = (await db.execute(
        select(PonPort.slot, PonPort.port).where(
            PonPort.olt_id == olt_id,
            PonPort.id.in_(busy_ids)))).all()
    return {(int(slot), int(port)) for slot, port in rows}


async def _fetch_pon_states(driver: OltDriver):
    """(oper_states, admin_states) dari SNMP; (None, None) bila
    driver tidak menyediakan bacaan oper. Dipisah dari penulisan
    supaya pemanggil bisa pra-baca sebelum kunci fase tulis
    (putaran 265): kunci OLT+Job tidak ditahan selama walk SNMP."""
    fetch = getattr(driver, "fetch_pon_oper_states", None)
    if fetch is None:
        return None, None
    states = await fetch()
    fetch_admin = getattr(driver, "fetch_pon_admin_states", None)
    admin_states = await fetch_admin() if fetch_admin is not None else None
    return states, admin_states


async def _refresh_pon_oper_states(db: AsyncSession, olt: Olt, driver: OltDriver,
                                   prefetched=None) -> int:
    """Tulis PonPort.oper_state dari SNMP ifOperStatus (driver ZTE).

    Dipanggil lewat getattr karena metodenya belum ada di interface OltDriver
    (types.py di luar kepemilikan Area 2): driver/fake yang tidak menyediakannya
    dilewati diam-diam. Dict kosong (SNMP gagal) membiarkan nilai lama, bukan
    menimpa dengan None — itu yang membuat semua port tampil offline selama ini.

    prefetched: hasil _fetch_pon_states pra-baca pemanggil sebelum
    kunci fase tulis; tanpa itu fungsi ini membaca sendiri (tetap
    sebelum kunci OLT-nya sendiri, tetapi kunci pemanggil yang
    sudah terpegang tidak bisa dilepas dari sini).
    """
    if prefetched is None:
        states, admin_states = await _fetch_pon_states(driver)
    else:
        states, admin_states = prefetched
    if states is None:
        return 0
    # Kunci OLT sebelum UPDATE baris PonPort (urutan global
    # OLT -> PonPort, lihat _lock_olt_row_before_pon_writes):
    # diambil sesudah kedua fetch supaya kunci tidak ditahan
    # selama bacaan SNMP, dan pemanggil yang sudah memegangnya
    # tidak menunggu kunci sendiri.
    await _lock_olt_row_before_pon_writes(db, olt.id)
    # Port dengan job pon_port_admin aktif dilewati: bacaan SNMP
    # sinkron bisa mendahului shutdown perangkat, dan UPDATE-nya
    # yang mendarat sesudah job menulis keadaan terbukti akan
    # menimpanya dengan bacaan basi (port tampil enabled lagi
    # sampai sinkron berikutnya). Job itu sendiri menulis
    # admin_state/oper_state sesudah verifikasi perangkat.
    busy_pairs = await _pon_admin_busy_pairs(db, olt.id)
    # Kelompokkan per state: satu UPDATE per kelompok (praktisnya up
    # dan down), bukan satu per port tiap siklus 60 detik. Penjaga
    # IS DISTINCT FROM membuat port yang statusnya sama tidak ditulis
    # ulang (WAL dan updated_at tidak bergerak tanpa perubahan makna),
    # dan rowcount kini menghitung baris yang benar-benar berubah.
    groups: dict[str, list[tuple[int, int]]] = {}
    clear_pairs: list[tuple[int, int]] = []
    for (slot, port), state in states.items():
        if (slot, port) in busy_pairs:
            continue
        # None = PON ada tetapi statusnya tidak terbaca agen
        # (303 D6): tulis NULL supaya keadaan lama tidak
        # bertahan sebagai fakta basi. State asing lain
        # (driver masa depan) tetap dilewati seperti putaran
        # 211: bukan bukti port berubah.
        if state is None:
            clear_pairs.append((slot, port))
        elif state in ("up", "down"):
            groups.setdefault(state, []).append((slot, port))
    written = 0
    for state, pairs in groups.items():
        result = await db.execute(
            update(PonPort)
            .where(PonPort.olt_id == olt.id,
                   tuple_(PonPort.slot, PonPort.port).in_(pairs),
                   PonPort.oper_state.is_distinct_from(state))
            .values(oper_state=state)
        )
        written += result.rowcount or 0
    if clear_pairs:
        result = await db.execute(
            update(PonPort)
            .where(PonPort.olt_id == olt.id,
                   tuple_(PonPort.slot, PonPort.port).in_(clear_pairs),
                   PonPort.oper_state.is_not(None))
            .values(oper_state=None)
        )
        written += result.rowcount or 0
    # Keadaan admin ikut disegarkan dari ifAdminStatus supaya
    # perubahan shutdown langsung di perangkat tidak membuat
    # PonPort.admin_state basi (job pon_port_admin menulisnya
    # saat aksi, sinkron ini menjaga kejujurannya sesudahnya).
    # Bacaan admin ikut pra-baca sebelum kunci (putaran 265):
    # bentuk lama mengambilnya sesudah UPDATE oper di dalam
    # kunci, menahan kunci OLT+Job selama walk kedua.
    if admin_states is not None:
        admin_groups: dict[str, list[tuple[int, int]]] = {}
        admin_clear: list[tuple[int, int]] = []
        for (slot, port), state in admin_states.items():
            if (slot, port) in busy_pairs:
                continue
            if state is None:
                admin_clear.append((slot, port))
            elif state in ("enabled", "disabled"):
                admin_groups.setdefault(state, []).append((slot, port))
        for state, pairs in admin_groups.items():
            result = await db.execute(
                update(PonPort)
                .where(PonPort.olt_id == olt.id,
                       tuple_(PonPort.slot, PonPort.port).in_(pairs),
                       PonPort.admin_state.is_distinct_from(state))
                .values(admin_state=state)
            )
            written += result.rowcount or 0
        if admin_clear:
            result = await db.execute(
                update(PonPort)
                .where(PonPort.olt_id == olt.id,
                       tuple_(PonPort.slot, PonPort.port).in_(admin_clear),
                       PonPort.admin_state.is_not(None))
                .values(admin_state=None)
            )
            written += result.rowcount or 0
    return written

# Definisi kolom optik + pengosongannya satu sumber di core.signal
# (dipakai juga penanda offline reboot/reset ACS di tr069_service);
# nama lama dipertahankan untuk pemanggil/tes modul ini.
_clear_optical = clear_optical

# Status down PASTI: hanya status ini yang membuktikan ONU tidak lagi
# terukur optiknya. `unknown` (phase transien syncMib/logging/authFailed
# atau nilai phase tak dikenal) BUKAN bukti ONU mati: mengosongkan optik
# karenanya menghapus Rx sah ONU online yang sekadar flap sesaat, dan
# pengisian ulang baru datang pada siklus metrik 15 menit berikutnya
# (gejala produksi ONU 702, 2026-12-03: online, riwayat -22,44 dBm,
# Rx kini kosong).
DEFINITE_DOWN_STATUSES = frozenset({"los", "dying_gasp", "offline", "power_off"})

# Nilai sah kolom enum onu_status (satu definisi dari model):
# penulis status tunggal di bawah menolak nilai di luar himpunan
# ini menjadi "unknown" (putaran 121). Pemetaan driver saat ini
# memang selalu jatuh ke "unknown" untuk phase tak dikenal,
# tetapi kolom enum Postgres menolak nilai asing dengan
# DataError saat flush: satu sumber sampel baru yang lupa
# memetakan akan menggagalkan seluruh siklus sinkron OLT,
# bukan hanya baris ONU itu. "unknown" adalah keadaan jujur
# untuk status yang tidak terbaca, sama seperti default driver.
_ONU_STATUS_VALUES = frozenset(OnuStatus.enums)


def apply_status_transition(db: AsyncSession, onu, new_status: str,
                            now: datetime, *,
                            down_reason: str | None = None) -> bool:
    """Satu definisi efek transisi status ONU untuk semua penulis.

    Dipakai sinkron status SNMP, penanda absent, adopsi inventaris
    CLI, eviksi posisi, dan penanda offline ACS. Bentuk lama tiap
    jalur menulis efeknya sendiri dan adopsi inventaris hanya
    mengganti status: ONU yang pertama terlihat LOS oleh
    rekonsiliasi CLI mempertahankan Rx basi seolah bacaan kini,
    last_down_at menunjuk kejadian lama, dan karena status DB
    sudah sama, sinkron status berikutnya tidak pernah menulis
    kejadian down itu.

    Semantik: status sama bukan transisi (tanpa history; optik
    sisa tetap dikosongkan pada down pasti supaya tidak ada bacaan
    lama yang tertinggal). Masuk down pasti dari status yang belum
    down pasti mencatat last_down_at/reason; down ke down lain
    menulis history tanpa menggeser last_down_at. History
    status_change menyimpan angka optik terakhir lebih dulu, baru
    kolom ONU dikosongkan pada down pasti; unknown mempertahankan
    nilai terakhir (phase transien bukan bukti ONU mati). Kembali
    online menulis last_seen_at. Mengembalikan True bila status
    berubah."""
    if not isinstance(new_status, str)\
            or new_status not in _ONU_STATUS_VALUES:
        log.warning("Status ONU tidak dikenal %r; dicatat unknown",
                    str(new_status)[:50])
        new_status = "unknown"
    if onu.status == new_status:
        if new_status in DEFINITE_DOWN_STATUSES:
            _clear_optical(onu)
        return False
    if new_status in DEFINITE_DOWN_STATUSES\
            and onu.status not in DEFINITE_DOWN_STATUSES:
        onu.last_down_at = now
        onu.last_down_reason = down_reason or new_status
    if new_status == "online":
        onu.last_seen_at = now
    onu.status = new_status
    # Baris persisten selalu ber-id; penjaga ini hanya untuk
    # objek uji/parsial tanpa PK yang tidak bisa memiliki
    # riwayat FK.
    if getattr(onu, "id", None) is not None:
        # Angka optik terakhir yang disalin ke histori dinilai
        # valid_rx_dbm yang sama dengan jalur optik (putaran
        # 243): baris warisan berartefak rx=0,00 (Nov 2026)
        # sebelumnya ikut tersalin apa adanya ke histori
        # status_change, mengabadikan artefak "belum terukur"
        # sebagai titik histori baru pada tiap transisi status.
        # Nilai sah diteruskan apa adanya; artefak menjadi
        # tanpa bacaan, sama seperti bacaan optiknya.
        db.add(OnuSignalHistory(
            onu_id=onu.id, status=new_status, sampled_at=now,
            rx_power_dbm=valid_rx_dbm(getattr(onu, "rx_power_dbm", None)),
            olt_rx_power_dbm=valid_rx_dbm(
                getattr(onu, "olt_rx_power_dbm", None)),
            source="status_change",
        ))
    if new_status in DEFINITE_DOWN_STATUSES:
        _clear_optical(onu)
    return True

async def _enqueue_optical_refresh(db: AsyncSession, olt_id: int) -> bool:
    """Antrekan pembacaan optik SNMP ringan sesudah ONU kembali online
    dengan optik kosong, supaya Rx tidak menunggu siklus metrik 15 menit.
    Dilewati bila job optik/metrik OLT ini sudah pending/running."""
    active = await db.scalar(select(Job.id).where(
        Job.olt_id == olt_id,
        Job.job_type.in_(("sync_onu_optical", "sync_olt_metrics")),
        Job.status.in_(("pending", "running"))).limit(1))
    if active is not None:
        return False
    from app.core.exceptions import ConflictError
    from app.services import job_service
    try:
        await job_service.enqueue(db, "sync_onu_optical", olt_id=olt_id, priority=150)
    except ConflictError:
        return False
    return True

def _serial_verdict(sample_serial: str | None, onu_serial: str | None) -> str:
    """Alias definisi bersama di core.serial (putaran 90): satu
    putusan verifikasi serial untuk status, optik, dan cermin
    provisioning, supaya ketiganya tidak menyimpang diam-diam."""
    return serial_verdict(sample_serial, onu_serial)


async def sync_onu_status(db: AsyncSession, olt: Olt, driver: OltDriver,
                          claim=None) -> dict:
    """Write only on status change (PRD 4.4); unchanged online ONUs get one bulk
    last_seen_at touch instead of a per-row UPDATE every minute.
    """
    now = datetime.now(UTC)
    samples = await driver.fetch_onu_status()
    # Status di luar enum onu_status (decoder perangkat yang berubah /
    # agen rusak) tidak boleh menggagalkan seluruh siklus menit ini di
    # flush enum: sampelnya dilewati dan dihitung, ONU lain tetap
    # tersinkron. Status tak dikenal bukan bukti ONU offline, jadi
    # barisnya juga tidak ikut penandaan absent di bawah.
    valid_samples = [s for s in samples if s.status in OnuStatus.enums]
    invalid_status = len(samples) - len(valid_samples)
    # Posisi sampel berstatus tak dikenal tetap "terlihat perangkat":
    # perangkat melaporkan ONU-nya, hanya statusnya yang tidak terbaca.
    reported_keys = {(s.slot, s.port, s.onu_id) for s in samples}
    # Serial yang dilaporkan siklus ini di posisi mana pun: ONU yang
    # berpindah posisi (sampelnya mendarat di posisi lain, metadata
    # belum memutar barisnya) terlihat perangkat dan tidak boleh
    # ditandai absent di posisi lamanya (putaran 101).
    reported_serials = {normalized for s in samples
                        if (normalized := normalize_serial(
                            getattr(s, "serial_number", None)))}
    samples = valid_samples
    # States PON pra-baca sebelum query DB dan kunci fase tulis
    # (putaran 265, pola sampel status di atas): walk SNMP PON
    # tidak menahan kunci OLT+Job maupun koneksi pool idle.
    pon_states = await _fetch_pon_states(driver)
    known = await _pon_ports_by_position(db, olt.id)
    missing = {(s.slot, s.port): None for s in samples if (s.slot, s.port) not in known}
    # Kunci fase tulis: hapus OLT di tengah siklus menghentikan
    # tulisan di sini, bukan sesudah commit (putaran 59).
    await olt_repo.lock_olt_for_write_phase(db, olt.id, claim=claim)
    await _upsert_pon_ports(db, olt.id, missing, now)
    pon_oper_written = await _refresh_pon_oper_states(
        db, olt, driver, prefetched=pon_states)
    onus = await _onus_by_position(db, olt.id)
    changed, still_online = 0, []
    serial_mismatch_skipped = serial_unverified_skipped = 0
    returned_online_without_optical = False
    # Urut posisi: dua proses menulis baris dalam urutan sama -> tidak ada deadlock.
    for sample in sorted(samples, key=lambda s: (s.slot, s.port, s.onu_id)):
        onu = onus.get((sample.slot, sample.port, sample.onu_id))
        if onu is None:
            continue
        # Verifikasi serial posisi (putaran 66): pada menit
        # pertukaran/pindah posisi, urutan job tidak lagi menentukan
        # kebenaran — sampel yang serialnya bukan baris ini dilewati
        # (status, riwayat status_change, dan pengosongan optik
        # tidak menyentuh baris pasangan), metadata memutar posisi
        # siklusnya dan status siklus berikutnya menulis ke baris
        # yang benar. Posisi tetap ada di reported_keys sehingga
        # baris ini tidak ikut ditandai absent.
        verdict = _serial_verdict(getattr(sample, "serial_number", None),
                                  getattr(onu, "serial_number", None))
        if verdict == "mismatch":
            serial_mismatch_skipped += 1
            continue
        if verdict == "unverified":
            serial_unverified_skipped += 1
            continue
        if onu.status == sample.status:
            if sample.status == "online":
                still_online.append(onu.id)
            continue
        if sample.status == "online" and onu.rx_power_dbm is None:
            returned_online_without_optical = True
        # Efek transisi satu definisi bersama adopsi inventaris
        # dan penanda offline lain: riwayat status_change,
        # last_down_at/reason, pengosongan optik down pasti.
        apply_status_transition(db, onu, sample.status, now)
        changed += 1
    if still_online:
        # Sentuh last_seen_at hanya baris yang capnya sudah menua
        # (core.signal SEEN_STAMP_MAX_AGE): UPDATE massal tiap menit
        # untuk seluruh ONU online adalah churn tulis terbesar
        # onus, terukur 2026-12-07 2.095 dari 2.106 ONU online
        # disentuh dalam 90 detik terakhir. last_seen_at hanya
        # dibaca tampilan/sortir/ekspor, jadi kesegaran sebatas
        # SEEN_STAMP_MAX_AGE tidak mengubah makna apa pun selain
        # menekan UPDATE.
        # Daftar id sebesar armada satu OLT sebagai ANY(array)
        # satu bind parameter (core.db.id_in, putaran 123): IN
        # ribuan parameter di-parse ulang tiap siklus dan bentuk
        # statement-nya berubah mengikuti panjang daftar.
        await db.execute(update(Onu).where(
            id_in(db, Onu.id, still_online, "still_online_ids"),
            stamp_stale_clause(
                Onu.last_seen_at, now, SEEN_STAMP_MAX_AGE),
        ).values(last_seen_at=now))
    absent_marked = 0
    absent_skipped_mass = 0
    if samples:
        # ONU yang hilang dari sampel perangkat tidak boleh tetap "online" di DB:
        # barisnya TIDAK dihapus, statusnya jadi offline dengan alasan hilang dari
        # tabel phase perangkat. Hanya ONU yang tadinya online yang ditandai —
        # ONU yang sudah offline/los mempertahankan status spesifiknya, dan walk
        # kosong (gagal baca sesaat) TIDAK menandai apa pun, supaya satu SNMP
        # gagal tidak mematikan seluruh OLT di UI.
        # Walk PARSIAL (agen menjawab sebagian PON saja) sama berbahayanya:
        # semua ONU online di PON yang hilang akan ditandai offline lalu
        # online lagi semenit kemudian, mengotori riwayat dan menghapus
        # optiknya. Putus serat massal sungguhan tetap melaporkan baris
        # status (los/dying_gasp), bukan menghilangkan barisnya, jadi
        # kandidat absent massal (> max(10, 20% ONU online)) dilewati
        # siklus ini — pola penjaga yang sama dengan auto-hapus inventaris.
        seen_keys = reported_keys
        online_total = sum(1 for o in onus.values() if o.status == "online")
        # Hanya PON yang terwakili walk ini yang boleh menandai absent:
        # walk parsial yang kehilangan satu PON kecil tidak boleh
        # menghukum ONU PON itu (penjaga massal global saja tidak cukup).
        represented_pons = {(slot, port) for (slot, port, _idx) in reported_keys}
        # Kandidat absent dinilai murni dari sampel dan baris DB
        # lebih dulu; himpunan job aktif hanya dibaca bila ada
        # kandidat yang bisa disaringnya (putaran 270 E). Keadaan
        # tunak semenit — semua ONU online terlihat sampel —
        # sebelumnya tetap membayar satu statement job aktif per
        # OLT per menit untuk menyaring himpunan kosong.
        candidates = {key for key, o in onus.items()
                      if key not in seen_keys and o.status == "online"
                      and normalize_serial(
                          getattr(o, "serial_number", None))
                      not in reported_serials
                      and (key[0], key[1]) in represented_pons}
        if candidates:
            # Hanya job OLT ini: kandidat absent di atas seluruhnya
            # ONU OLT ini, jadi job aktif OLT lain tidak pernah
            # mengubah hasilnya.
            _active_result = await db.execute(
                select(Job.onu_id).where(
                    Job.olt_id == olt.id,
                    Job.onu_id.is_not(None),
                    Job.status.in_(("pending", "running"))))
            _scalars = getattr(_active_result, "scalars", None)
            active_job_onu_ids = \
                set(_scalars()) if _scalars is not None else set()
            candidates = {key for key in candidates
                          if onus[key].id not in active_job_onu_ids}
        if len(candidates) > max(10, online_total // 5):
            absent_skipped_mass = len(candidates)
            candidates = set()
        # Kelengkapan per PON (D6): walk terpotong di tengah satu PON
        # lolos penjaga global bila PON lain utuh. PON yang kandidat
        # absent-nya melebihi sepertiga ONU dikenalnya (min 2) dilewati
        # siklus ini: penghapusan sungguhan satu-dua ONU tetap jalan,
        # potongan walk tidak menghukum sisanya.
        if candidates:
            known_per_pon: dict[tuple[int, int], int] = {}
            for key in onus:
                known_per_pon[(key[0], key[1])] =\
                    known_per_pon.get((key[0], key[1]), 0) + 1
            cand_per_pon: dict[tuple[int, int], int] = {}
            for key in candidates:
                cand_per_pon[(key[0], key[1])] =\
                    cand_per_pon.get((key[0], key[1]), 0) + 1
            skipped_pons = {pon for pon, n in cand_per_pon.items()
                            if n > max(2, known_per_pon.get(pon, 0) // 3)}
            if skipped_pons:
                absent_skipped_mass += sum(
                    cand_per_pon[pon] for pon in skipped_pons)
                candidates = {k for k in candidates
                              if (k[0], k[1]) not in skipped_pons}
        for (slot, port, onu_id), onu in sorted(onus.items()):
            if (slot, port, onu_id) not in candidates:
                continue
            apply_status_transition(
                db, onu, "offline", now,
                down_reason="absent_from_device_sample")
            absent_marked += 1
        _mark_olt_ok(olt, now)
    optical_refresh_enqueued = False
    # Antre ulang juga bila ONU online masih ber-optik kosong
    # tanpa transisi siklus ini: job optik sebelumnya bisa gagal
    # sesaat, dan menunggu transisi berikutnya membuat Rx kosong
    # sampai metrik 15 menit (putaran 110). Anti-tumpuk ada di
    # _enqueue_optical_refresh.
    online_without_optical = returned_online_without_optical or any(
        o.status == "online" and o.rx_power_dbm is None
        for o in onus.values())
    if online_without_optical:
        optical_refresh_enqueued = await _enqueue_optical_refresh(db, olt.id)
    return {"changed": changed, "unchanged_online": len(still_online),
            "optical_refresh_enqueued": optical_refresh_enqueued,
            "absent_marked_offline": absent_marked,
            "absent_skipped_empty_sample": not samples,
            "absent_skipped_mass": absent_skipped_mass,
            "invalid_status_samples": invalid_status,
            "serial_mismatch_skipped": serial_mismatch_skipped,
            "serial_unverified_skipped": serial_unverified_skipped,
            "pon_oper_written": pon_oper_written}

async def sync_onu_metadata_snmp(db: AsyncSession, olt: Olt, driver: OltDriver,
                                 claim=None) -> dict:
    """Sinkron metadata cepat via SNMP (nama, deskripsi, tipe) tiap menit.

    Keputusan pemilik 2026-12-03: nama/deskripsi/ODP dan turunan deskripsi
    (zone, alamat, kontak, ID eksternal) tidak menunggu siklus CLI 15 menit.
    OID 1012.3.28.1 terbukti identik dengan running-config, jadi jalur ini
    membaca SNMP; inventaris CLI 15 menit tetap rekonsiliasi penuh dan
    cadangan bila SNMP gagal (job ini gagal jujur tanpa mengubah apa pun,
    siklus CLI berikutnya menyusul). Semantik adopsi sama persis dengan
    inventaris: nilai device diadopsi hanya bila berubah dari baseline
    terakhir yang terlihat, suntingan aplikasi bertahan selama device
    tidak berubah. Serial dari SNMP dicocokkan dengan baris DB sebelum
    menerapkan apa pun, supaya posisi yang dipakai ulang serial lain tidak
    menerima metadata ONU yang salah.
    """
    samples = await driver.fetch_onu_metadata()
    if not samples:
        return {"samples": 0, "matched": 0, "names_adopted": 0,
                "descriptions_adopted": 0, "descriptions_unread_skipped": 0,
                "types_adopted": 0,
                "serial_mismatch_skipped": 0, "serial_unverified_skipped": 0,
                "unmatched": 0, "inserted": 0, "moved": 0, "moved_skipped": 0,
                "swapped": 0}
    onus = await _onus_by_position(db, olt.id)
    matched = names_adopted = descriptions_adopted = types_adopted = 0
    # Serial yang cocok di posisi tersimpannya siklus ini: sampel
    # serial yang sama di posisi lain adalah duplikat perangkat,
    # bukan bukti pindah (penjaga adopsi pindah di bawah).
    matched_serials: set[str] = set()
    descriptions_unread = 0
    serial_mismatch = serial_unverified = unmatched = 0
    description_changed: set[int] = set()
    # Posisi yang serialnya tidak cocok/tidak terverifikasi: provisioning
    # SNMP yang ikut jalan lewat turunan deskripsi tidak boleh mencerminkan
    # profil/VLAN ONU perangkat yang salah ke baris posisi ini.
    unverified_positions: set[tuple[int, int, int]] = set()
    # Cache katalog tipe per siklus (pola type_cache jalur inventaris):
    # armada satu OLT hampir selalu berbagi segelintir tipe, jadi
    # get_or_create_onu_type per ONU mengulang query yang sama ratusan
    # kali tiap menit.
    type_cache: dict[str, int | None] = {}
    # Bentrok serial kanonis diperiksa SATU query sebelum loop
    # (putaran 21): pola lama menjalankan satu scalar per baris
    # berhuruf campuran tiap menit, dan baris yang bentrok sungguhan
    # tidak pernah sembuh sehingga query-nya berulang selamanya.
    # Kandidat = sampel yang serialnya cocok dengan barisnya tetapi
    # bentuk tersimpan belum kanonis; hasilnya peta serial kanonis ->
    # id baris aktif pemegangnya (termasuk baris tanpa onu_index yang
    # tidak ada di peta posisi, sama seperti query lama).
    heal_candidates: set[str] = set()
    for sample in samples:
        candidate_onu = onus.get((sample.slot, sample.port, sample.onu_id))
        if candidate_onu is None or not sample.serial_number:
            continue
        # normalize_serial, bukan upper() dua sisi (putaran 666,
        # pola 654/665): upper penuh memetakan ß menjadi SS
        # sehingga sampel serial asing cocok dengan baris ini.
        if normalize_serial(sample.serial_number) != normalize_serial(
                candidate_onu.serial_number or ""):
            continue
        canonical = normalize_serial(sample.serial_number)
        if candidate_onu.serial_number != canonical:
            heal_candidates.add(canonical)
    canonical_holders: dict[str, set[int]] = {}
    if heal_candidates:
        for holder_id, holder_serial in await db.execute(
                select(Onu.id, func.upper(Onu.serial_number)).where(
                    Onu.olt_id == olt.id,
                    func.upper(Onu.serial_number).in_(sorted(heal_candidates)),
                    Onu.deleted_at.is_(None))):
            canonical_holders.setdefault(holder_serial, set()).add(holder_id)
    await olt_repo.lock_olt_for_write_phase(db, olt.id, claim=claim)
    unmatched_samples = []
    # Sampel mismatch (posisi berpenghuni serial lain) dikumpulkan
    # dulu, belum dihitung: pertukaran posisi dua ONU (serial A di
    # posisi lama B dan sebaliknya) terbukti dari pasangan sampel
    # mismatch ini dan diselesaikan siklus ini juga di bawah;
    # mismatch yang tidak ter-resolve barulah dihitung jujur.
    mismatch_samples = []
    for sample in sorted(samples, key=lambda s: (s.slot, s.port, s.onu_id)):
        onu = onus.get((sample.slot, sample.port, sample.onu_id))
        if onu is None:
            unmatched += 1
            if sample.serial_number:
                unmatched_samples.append(sample)
            continue
        if not sample.serial_number:
            # Serial tidak terbaca (decode gagal / baris hilang dari walk
            # parsial) = tidak terverifikasi: metadata tidak diterapkan
            # murni dari posisi, sesuai keputusan "cocokkan serial sebelum
            # menerapkan apa pun". Posisi yang dipakai ulang serial lain
            # tidak boleh menerima nama/deskripsi ONU yang salah.
            serial_unverified += 1
            unverified_positions.add((sample.slot, sample.port, sample.onu_id))
            continue
        if normalize_serial(sample.serial_number) != normalize_serial(
                onu.serial_number or ""):
            mismatch_samples.append(sample)
            continue
        matched += 1
        matched_serials.add(normalize_serial(sample.serial_number))
        if sample.serial_number:
            canonical = normalize_serial(sample.serial_number)
            if onu.serial_number != canonical:
                # Sembuhkan baris lama berhuruf campuran ke bentuk
                # kanonis (serial SNMP sudah cocok tanpa peduli huruf
                # di atas), kecuali baris aktif lain di OLT ini sudah
                # memegang bentuk kanonis itu: duplikat nyata tidak
                # ditabrak diam-diam.
                clash = any(holder_id != onu.id for holder_id
                            in canonical_holders.get(canonical, ()))
                if not clash:
                    onu.serial_number = canonical
        # Potong ke lebar kolom seperti jalur inventaris CLI: satu nama
        # atau tipe perangkat yang kepanjangan tidak boleh menggagalkan
        # job metadata seluruh OLT tiap siklus (StringDataRightTruncation
        # saat flush). Baseline device_* menyimpan bentuk terpotong yang
        # sama supaya perbandingan siklus berikutnya stabil.
        if sample.name is None:
            # Baris nama absen dari tabel = tidak terbaca: nama dan
            # baseline tidak disentuh (semantik sama deskripsi).
            dev_name = onu.device_name if onu.device_name is not None\
                else (onu.name or "")
        else:
            dev_name = _clip(sample.name, 100) or ""
        if sample.name is not None and dev_name != (
                onu.device_name if onu.device_name is not None
                else (onu.name or "")):
            onu.name = dev_name or None
            # Nama pelanggan mengikuti perubahan nama perangkat termasuk
            # pengosongannya (sama seperti jalur inventaris CLI): tanpa
            # ini customer_name lama bertahan selamanya karena baseline
            # device_name sudah diperbarui di sini dan CLI tidak pernah
            # mengadopsi ulang kekosongan itu.
            onu.customer_name = onu.name
            names_adopted += 1
        onu.device_name = dev_name
        if sample.description is None:
            # Baris deskripsi absen dari tabel SNMP = tidak terbaca:
            # kolom dan baseline tidak disentuh. Mengadopsinya sebagai
            # "" akan mengosongkan deskripsi dan melepas turunan
            # zona/splitter/alamat/kontak hanya karena satu baris
            # tabel tidak kembali (semantik None jalur inventaris CLI).
            descriptions_unread += 1
        else:
            clipped_desc, desc_truncated = _clip_marked(sample.description, 512)
            dev_desc = clipped_desc or ""
            # Baseline NULL = deskripsi perangkat belum pernah
            # teramati (baris authorize yang form-nya tanpa
            # deskripsi, item 22 antrean test ONU): perangkat
            # menyajikan deskripsi bawaannya sendiri (mis.
            # ONU-6:106) yang tidak pernah dikirim authorize.
            # Observasi pertama itu bukan perubahan luar, jadi
            # teksnya diadopsi sebagai baseline tanpa menandai
            # description_changed; bentuk lama menandainya dan
            # turunan deskripsi mengosongkan zone, splitter,
            # port, dan external_id pilihan operator form.
            # Deteksi perubahan mulai siklus berikutnya, dari
            # baseline yang kini teramati.
            first_observation = onu.device_description is None
            if dev_desc != (onu.device_description
                            if onu.device_description is not None
                            else (onu.description or "")):
                onu.description = dev_desc or None
                if not desc_truncated and not first_observation:
                    description_changed.add(onu.id)
                descriptions_adopted += 1
            onu.device_description = dev_desc
        dev_type = _clip(sample.onu_type, 50)
        # Tipe berakhir tanda hubung adalah fragmen terpotong (mis.
        # "FIBERHOME-" dari agen SNMP): tidak diadopsi dan tidak dibuatkan
        # katalog, supaya string utuh dari inventaris CLI tidak ditimpa
        # potongan tiap menit. Siklus berikutnya dengan nama utuh
        # mengadopsinya saat itu.
        if dev_type and dev_type.endswith("-"):
            dev_type = None
        if dev_type and dev_type != onu.onu_type:
            onu.onu_type = dev_type
            key = dev_type.lower()
            if key not in type_cache:
                type_row = await master_data_service.get_or_create_onu_type(
                    db, dev_type)
                type_cache[key] = type_row.id if type_row else None
            onu.onu_type_id = type_cache[key]
            types_adopted += 1
    # ONU baru dan ONU berpindah dari SNMP (putaran 62, pindah
    # putaran 64): mode metrik ringan melewati inventaris CLI
    # sampai rekonsiliasi sejam, dan keputusan metrik
    # ringan/penuh menyatakan ONU baru muncul lewat sinkron
    # metadata semenit ini. Sampel ber-serial terverifikasi yang
    # posisinya belum punya baris DB diadopsi di sini (status
    # unknown sampai siklus status semenit berikutnya mengisinya,
    # detail CLI menyusul rekonsiliasi penuh). Serial yang sudah
    # punya baris aktif di posisi LAIN adalah ONU berpindah
    # (dicabut lalu dipasang di index/PON lain): barisnya
    # dipindahkan ke posisi terbukti perangkat siklus ini juga,
    # bukan dibiarkan offline di posisi lama sampai rekonsiliasi
    # sejam; metadata dan statusnya menyusul siklus semenit
    # berikutnya yang kini cocok per posisi. Pindah ditahan bila
    # serial juga cocok di posisi tersimpannya (duplikat
    # perangkat), barisnya berjob aktif (job tulis pemilik
    # posisinya), atau posisi tujuan ternyata sudah berpenghuni
    # pada bacaan segar sesudah kunci (inventaris yang
    # merekonsiliasi bentrok itu). Posisi yang pemiliknya serial
    # lain sudah tertahan jalur mismatch di atas dan tidak masuk
    # sini.
    inserted = moved = moved_skipped = swapped = 0
    moved_ids: list[int] = []
    now = datetime.now(UTC)
    pon_map: dict[tuple[int, int], int] = {}
    if unmatched_samples or mismatch_samples:
        await _upsert_pon_ports(
            db, olt.id,
            {(s.slot, s.port): None
             for s in (*unmatched_samples, *mismatch_samples)}, now)
        pon_map = await _pon_ports_by_position(db, olt.id)
    if mismatch_samples:
        # Pertukaran posisi (swap/siklus permutasi) dari sampel
        # mismatch: serial A terbaca di posisi lama B dan serial B
        # di posisi lama A. Tanpa penyelesaian di sini kedua baris
        # bertahan di posisi salah sampai rekonsiliasi inventaris
        # sejam, dan sinkron status/optik berbasis posisi menulis
        # status serta Rx ONU yang salah ke baris pasangannya
        # selama itu. Siklus permutasi yang terbukti penuh (tiap
        # serial terbaca tepat sekali di posisi tujuan, posisi
        # tujuan persis himpunan posisi asal siklusnya, tidak ada
        # job aktif pada baris mana pun) diputar siklus ini juga:
        # index semua baris siklus dilepas dulu (pola adopsi
        # inventaris), baru posisi final ditulis. Mismatch di luar
        # siklus utuh (posisi dipakai ulang serial baru, serial
        # duplikat, baris berjob aktif) tetap wilayah inventaris
        # dan dihitung jujur sesudahnya.
        swap_serials = {
            normalize_serial(s.serial_number) for s in mismatch_samples}
        swap_rows: dict[str, tuple[int, int, int | None]] = {}
        swap_dup_serials: set[str] = set()
        for row_id, row_serial, row_pon, row_idx in await db.execute(
                select(Onu.id, Onu.serial_number, Onu.pon_port_id,
                       Onu.onu_index).where(
                    Onu.olt_id == olt.id,
                    func.upper(Onu.serial_number).in_(
                        sorted(swap_serials)),
                    Onu.deleted_at.is_(None))):
            key = normalize_serial(row_serial)
            if key in swap_rows:
                swap_dup_serials.add(key)
            else:
                swap_rows[key] = (row_id, row_pon, row_idx)
        swap_target_pons = sorted({
            pon_map[(s.slot, s.port)] for s in mismatch_samples
            if (s.slot, s.port) in pon_map})
        occupants: dict[tuple[int, int], tuple[int, str]] = {}
        if swap_target_pons:
            for occ_id, occ_serial, occ_pon, occ_idx in await db.execute(
                    select(Onu.id, Onu.serial_number, Onu.pon_port_id,
                           Onu.onu_index).where(
                        Onu.olt_id == olt.id,
                        Onu.pon_port_id.in_(swap_target_pons),
                        Onu.onu_index.is_not(None),
                        Onu.deleted_at.is_(None))):
                occupants[(occ_pon, occ_idx)] = (
                    occ_id, normalize_serial(occ_serial))
        swap_active_ids: set[int] = set()
        swap_row_ids = [r[0] for r in swap_rows.values()]
        swap_row_ids += [o[0] for o in occupants.values()]
        if swap_row_ids:
            swap_active_ids = set((await db.execute(
                select(Job.onu_id).where(
                    Job.olt_id == olt.id,
                    Job.status.in_(("pending", "running")),
                    Job.onu_id.in_(sorted(set(swap_row_ids))),
                )
            )).scalars())
        sample_count: dict[str, int] = {}
        for s in mismatch_samples:
            k = normalize_serial(s.serial_number)
            sample_count[k] = sample_count.get(k, 0) + 1
        # want[row_id] = (posisi tujuan, row_id penghuni tujuan)
        want: dict[int, tuple[tuple[int, int], int]] = {}
        want_serial: dict[int, str] = {}
        for sample in mismatch_samples:
            serial = normalize_serial(sample.serial_number)
            if serial in matched_serials or serial in swap_dup_serials\
                    or sample_count.get(serial, 0) != 1:
                continue
            row = swap_rows.get(serial)
            pon_port_id = pon_map.get((sample.slot, sample.port))
            if row is None or pon_port_id is None:
                continue
            target = (pon_port_id, sample.onu_id)
            occupant = occupants.get(target)
            if occupant is None or occupant[0] == row[0]:
                continue
            want[row[0]] = (target, occupant[0])
            want_serial[row[0]] = serial
        resolved_positions: set[tuple[int, int, int]] = set()
        visited: set[int] = set()
        for start in sorted(want):
            if start in visited:
                continue
            path: list[int] = []
            node = start
            while node in want and node not in visited\
                    and node not in path:
                path.append(node)
                node = want[node][1]
            if node not in path:
                visited.update(path)
                continue
            cycle = path[path.index(node):]
            visited.update(path)
            if len(cycle) < 2:
                continue
            if any(r in swap_active_ids for r in cycle):
                continue
            # Siklus wajib permutasi tertutup: posisi asal tiap
            # baris adalah posisi tujuan baris lain di siklus.
            origins = {
                (swap_rows[want_serial[r]][1], swap_rows[want_serial[r]][2])
                for r in cycle}
            targets = {want[r][0] for r in cycle}
            if origins != targets or len(targets) != len(cycle):
                continue
            try:
                async with db.begin_nested():
                    released = True
                    for r in cycle:
                        _rid, cur_pon, cur_idx = swap_rows[want_serial[r]]
                        res = await db.execute(
                            update(Onu).where(
                                Onu.id == r,
                                Onu.deleted_at.is_(None),
                                Onu.pon_port_id == cur_pon,
                                Onu.onu_index == cur_idx)
                            .values(onu_index=None))
                        if not res.rowcount:
                            released = False
                            break
                    if released:
                        for r in cycle:
                            target = want[r][0]
                            res = await db.execute(
                                update(Onu).where(
                                    Onu.id == r,
                                    Onu.deleted_at.is_(None),
                                    Onu.onu_index.is_(None))
                                .values(pon_port_id=target[0],
                                        onu_index=target[1]))
                            if not res.rowcount:
                                released = False
                                break
                    if not released:
                        raise IntegrityError(
                            "swap posisi berubah di tengah jalan",
                            None, None)
            except IntegrityError:
                continue
            swapped += len(cycle)
            moved += len(cycle)
            moved_ids.extend(cycle)
            for r in cycle:
                target = want[r][0]
                for s in mismatch_samples:
                    if normalize_serial(s.serial_number) == want_serial[r]\
                            and pon_map.get((s.slot, s.port)) == target[0]\
                            and s.onu_id == target[1]:
                        resolved_positions.add(
                            (s.slot, s.port, s.onu_id))
        for sample in mismatch_samples:
            if (sample.slot, sample.port, sample.onu_id)\
                    in resolved_positions:
                continue
            serial_mismatch += 1
            unverified_positions.add(
                (sample.slot, sample.port, sample.onu_id))
    if unmatched_samples:
        candidate_serials = {
            normalize_serial(s.serial_number) for s in unmatched_samples}
        # Baris kandidat dibaca segar sesudah kunci fase tulis:
        # peta posisi di atas dibaca sebelum kunci dan inventaris
        # bersamaan bisa sudah memindahkan/menghapus barisnya.
        candidate_rows: dict[str, tuple[int, int, int | None]] = {}
        duplicate_candidate_serials: set[str] = set()
        for row_id, row_serial, row_pon, row_idx in await db.execute(
                select(Onu.id, Onu.serial_number, Onu.pon_port_id,
                       Onu.onu_index).where(
                    Onu.olt_id == olt.id,
                    func.upper(Onu.serial_number).in_(
                        sorted(candidate_serials)),
                    Onu.deleted_at.is_(None))):
            key = normalize_serial(row_serial)
            if key in candidate_rows:
                # Dua baris aktif ber-serial kanonis sama (duplikat
                # warisan berhuruf campuran): memilih salah satu
                # secara diam-diam bisa memindahkan baris pelanggan
                # yang salah. Pindah ditahan, inventaris/operator
                # yang menyelesaikan duplikatnya.
                duplicate_candidate_serials.add(key)
            else:
                candidate_rows[key] = (row_id, row_pon, row_idx)
        active_candidate_ids: set[int] = set()
        if candidate_rows:
            active_candidate_ids = set((await db.execute(
                select(Job.onu_id).where(
                    Job.olt_id == olt.id,
                    Job.status.in_(("pending", "running")),
                    Job.onu_id.in_([r[0] for r in candidate_rows.values()]),
                )
            )).scalars())
        occupied: set[tuple[int, int]] = set()
        target_pon_ids = sorted({
            pon_map[(s.slot, s.port)] for s in unmatched_samples
            if (s.slot, s.port) in pon_map})
        if target_pon_ids:
            occupied = {
                (pon_id, idx) for pon_id, idx in await db.execute(
                    select(Onu.pon_port_id, Onu.onu_index).where(
                        Onu.olt_id == olt.id,
                        Onu.pon_port_id.in_(target_pon_ids),
                        Onu.onu_index.is_not(None),
                        Onu.deleted_at.is_(None)))}
        new_rows: list[dict] = []
        seen_new: set[str] = set()
        moved_serials: set[str] = set()
        for sample in unmatched_samples:
            serial = normalize_serial(sample.serial_number)
            pon_port_id = pon_map.get((sample.slot, sample.port))
            row = candidate_rows.get(serial)
            if row is not None:
                row_id, row_pon, row_idx = row
                if serial in matched_serials or serial in moved_serials\
                        or serial in duplicate_candidate_serials\
                        or row_id in active_candidate_ids\
                        or pon_port_id is None\
                        or (pon_port_id, sample.onu_id) in occupied\
                        or (row_pon, row_idx) == (pon_port_id, sample.onu_id):
                    moved_skipped += 1
                    continue
                # UPDATE bersyarat penuh, bukan hanya id: kandidat,
                # job aktif, dan penghuni tujuan dibaca sesaat
                # sebelumnya, dan job operator bisa antre (jalur
                # enqueue tanpa kunci sesudah timeout kunci) atau
                # baris tujuan terisi di antara baca dan tulis.
                # Syarat posisi asal + NOT EXISTS job aktif +
                # NOT EXISTS penghuni tujuan membuat balapan itu
                # berakhir rowcount 0 (pindah ditahan jujur), dan
                # savepoint menahan pelanggaran unik sisa balapan
                # antartransaksi supaya satu pindah yang kalah
                # balapan tidak menggagalkan seluruh siklus
                # metadata semenit ini.
                move_conditions = [
                    Onu.id == row_id,
                    Onu.deleted_at.is_(None),
                    Onu.pon_port_id == row_pon,
                    Onu.onu_index.is_(None) if row_idx is None
                    else Onu.onu_index == row_idx,
                    ~exists(select(Job.id).where(
                        Job.onu_id == row_id,
                        Job.status.in_(("pending", "running")))),
                    ~exists(select(Onu.id).where(
                        Onu.olt_id == olt.id,
                        Onu.pon_port_id == pon_port_id,
                        Onu.onu_index == sample.onu_id,
                        Onu.deleted_at.is_(None),
                        Onu.id != row_id)),
                ]
                try:
                    async with db.begin_nested():
                        res = await db.execute(
                            update(Onu).where(*move_conditions)
                            .values(pon_port_id=pon_port_id,
                                    onu_index=sample.onu_id))
                except IntegrityError:
                    moved_skipped += 1
                    continue
                if not res.rowcount:
                    moved_skipped += 1
                    continue
                moved_serials.add(serial)
                occupied.add((pon_port_id, sample.onu_id))
                moved += 1
                moved_ids.append(row_id)
                continue
            if serial in seen_new:
                continue
            if pon_port_id is None:
                continue
            seen_new.add(serial)
            dev_type = _clip(sample.onu_type, 50)
            if dev_type and dev_type.endswith("-"):
                dev_type = None
            type_id = None
            if dev_type:
                key = dev_type.lower()
                if key not in type_cache:
                    type_row = await master_data_service.get_or_create_onu_type(
                        db, dev_type)
                    type_cache[key] = type_row.id if type_row else None
                type_id = type_cache[key]
            new_rows.append(dict(
                olt_id=olt.id, pon_port_id=pon_port_id,
                onu_index=sample.onu_id, serial_number=serial,
                auth_type="sn", onu_type=dev_type, onu_type_id=type_id,
                name=_clip(sample.name, 100),
                customer_name=_clip(sample.name, 100),
                description=_clip_marked(sample.description, 512)[0],
                device_name=_clip(sample.name, 100),
                device_description=_clip_marked(sample.description, 512)[0],
                status="unknown", config_state="success",
                last_sync_at=now, registered_at=now))
        if new_rows:
            # Per 500 baris seperti INSERT adopsi inventaris: OLT
            # besar yang baru ditambah bisa membawa ribuan sampel
            # tak cocok pada siklus metadata pertama, dan satu
            # INSERT multi-baris tanpa batas menabrak batas
            # parameter protokol Postgres.
            inserted_ids: list[int] = []
            adopted: list[tuple[int, str]] = []
            for _start in range(0, len(new_rows), 500):
                _chunk = new_rows[_start:_start + 500]
                res = await db.execute(
                    insert(Onu).values(_chunk)
                    .on_conflict_do_nothing()
                    .returning(Onu.id, Onu.serial_number))
                for _row in res.all():
                    inserted_ids.append(_row[0])
                    adopted.append((_row[0], _row[1]))
            inserted = len(inserted_ids)
            # Otorisasi adopsi tercatat: Riwayat ONU baru harus
            # menampilkan peristiwa otorisasinya, bukan kosong.
            await activity_log_repo.log_adopted_onus(
                db, olt_id=olt.id, adopted=adopted, created_at=now)
            # Turunan deskripsi ONU baru dihitung siklus ini juga.
            description_changed.update(inserted_ids)
    # Posisi baru terbukti perangkat: splitter terpasang yang
    # terikat PON asal tidak lagi sah menempeli ONU yang berpindah
    # (invariant splitter-PON). Lepas tautannya siklus ini juga;
    # turunan deskripsi di bawah boleh menautkan splitter lain
    # bila token odb_ perangkat memang menunjuknya.
    splitter_detached = 0
    if moved_ids:
        moved_rows = (await db.execute(
            select(Onu).where(Onu.id.in_(moved_ids)))).scalars().all()
        for moved_onu in moved_rows:
            if await _detach_splitter_if_pon_mismatch(db, moved_onu):
                splitter_detached += 1
    derived: dict = {}
    if description_changed:
        derived = await onboarding_sync.sync_onu_metadata(
            db, olt, driver, create_master=True,
            description_changed_ids=description_changed,
            provisioning_exclude_positions=unverified_positions,
            claim=claim,
        )
    return {"samples": len(samples), "matched": matched,
            "names_adopted": names_adopted,
            "descriptions_adopted": descriptions_adopted,
            "descriptions_unread_skipped": descriptions_unread,
            "types_adopted": types_adopted,
            "serial_mismatch_skipped": serial_mismatch,
            "serial_unverified_skipped": serial_unverified,
            "unmatched": unmatched, "inserted": inserted,
            "moved": moved, "moved_skipped": moved_skipped,
            "swapped": swapped, "splitter_detached": splitter_detached,
            "relinked_zone": derived.get("relinked_zone", 0),
            "relinked_splitter": derived.get("relinked_splitter", 0),
            "splitter_pon_skipped": derived.get("splitter_pon_skipped", 0),
            "splitter_owner_skipped": derived.get("splitter_owner_skipped", 0),
            "provisioning_failed": bool(derived.get("provisioning_failed"))}


async def sync_onu_optical(db: AsyncSession, olt: Olt, driver: OltDriver,
                           samples=None, sampled_at=None, claim=None) -> dict:
    """ONU yang tidak online dilewati (nilai optiknya dikosongkan): polling 15 menit
    tidak boleh menghidupkan lagi Rx/Tx lama untuk ONU yang sudah down.

    `sampled_at` (pra-baca sejajar inventaris, putaran 62): sampel
    dibaca sebelum fase tulisnya berjalan, jadi histori dicap waktu
    baca yang jujur dan ONU yang sudah menerima bacaan optik lebih
    segar sesudah waktu itu (job optik mandiri yang berjalan di
    tengah jendela pra-baca) dilewati: sampel tua tidak menimpa
    bacaan segar dan tidak menggandakan histori signal-nya.
    """
    # Sampel dibaca DULU, armada dimuat sesudahnya (putaran 273 E,
    # pola sync_onu_status/metadata/unconfigured): bentuk lama
    # memuat _onus_by_position lebih dulu sehingga SELECT itu
    # membuka transaksi yang lalu tertahan idle-in-transaction
    # selama bulkwalk optik berjalan (menahan koneksi pool dan
    # horizon xmin), dan potret status ONU-nya menua selama walk
    # (ONU yang turun di tengah walk tetap menerima optik dari
    # potret pra-walk). Cap `now` sesudah fetch juga menyamakan
    # cap histori jalur mandiri dengan jalur pra-baca metrik,
    # yang mencap waktu selesai fetch (_prefetch). Jalur
    # pra-baca (samples terisi) tidak berubah: tidak ada walk
    # di sini dan history_at tetap sampled_at pra-baca.
    if samples is None:
        optical_samples = await driver.fetch_optical(None, None)
    else:
        optical_samples = samples
    now = datetime.now(UTC)
    history_at = sampled_at or now
    onus = await _onus_by_position(db, olt.id)
    updated = skipped_offline = 0
    # reject_below_dbm per OLT diterapkan pada bacaan optik PERTAMA
    # sesudah authorize: job authorize sendiri tidak membaca optik, jadi
    # titik paling jujur adalah sampel optik pertama dengan
    # sampled_at >= registered_at. Peringatan dicatat sekali per
    # authorize (penandanya adalah belum adanya baris histori optik
    # sejak registered_at); ONU tidak di-deauthorize otomatis.
    reject_below = olt_reject_below_dbm(getattr(olt, "settings", None))
    reject_warnings: list[str] = []
    # ONU yang sudah punya bacaan optik pertama sejak registered_at
    # diambil SATU query sebelum loop (putaran 21): pola lama
    # menjalankan satu scalar per ONU di bawah ambang tolak, jadi
    # siklus pertama sesudah otorisasi massal membayar satu query
    # per ONU. Query-nya berjalan sebelum baris histori siklus ini
    # ditambahkan, sama seperti scalar lama yang mendahului penambahan
    # histori ONU yang sama.
    has_first_reading: set[int] = set()
    if reject_below is not None:
        registered_ids = [onu.id for onu in onus.values()
                          if onu.registered_at is not None]
        if registered_ids:
            has_first_reading = set((await db.execute(
                select(OnuSignalHistory.onu_id)
                .join(Onu, Onu.id == OnuSignalHistory.onu_id)
                .where(id_in(db, OnuSignalHistory.onu_id, registered_ids,
                             "first_reading_ids"),
                       OnuSignalHistory.source == "optical",
                       OnuSignalHistory.sampled_at >= Onu.registered_at)
                .distinct())).scalars().all())
    # Penjarangan histori optik (putaran 177 E): baris ONU tetap
    # diperbarui tiap siklus, tetapi baris histori hanya ditulis
    # bila baris optik terakhir ONU itu sudah berumur sekurang-
    # kurangnya OPTICAL_HISTORY_MIN_GAP. Siklus optik produksi
    # berjalan jauh lebih rapat dari rancangan 15 menit (job
    # optik mandiri sesudah ONU kembali online + fase optik
    # metrik: terukur 2026-12-08, 1,52 jt baris histori optik
    # per hari untuk 2.377 ONU, 64,5 persennya duplikat persis
    # baris sebelumnya), sehingga retensi 30 hari menumpuk
    # puluhan juta baris dan payload sinyal 24 jam membengkak
    # (1.281 titik/213 KB satu ONU). Penjarangan waktu yang
    # seragam menjaga rata-rata bucket tetap rata-rata sampel
    # berkala (bukan bobot run nilai seperti dedup duplikat),
    # dan celah maksimum 15 menit + satu interval siklus tetap
    # di bawah bucket rollup/grafik terkecil 30 menit.
    # Probe basi (sampel pra-baca yang sudah dilampaui bacaan
    # lebih segar) dan probe penjarangan keduanya adalah
    # pertanyaan yang sama atas baris optik terakhir per ONU —
    # "sampled_at terbesar melewati ambang X" — jadi satu
    # statement GROUP BY max() atas jendela penjarangan
    # menjawab keduanya (putaran 270 E): recent = ONU yang
    # kembali dari statement itu, stale = yang max-nya
    # melewati sampled_at pra-baca (history_at == sampled_at
    # pada jalur itu, jadi jendelanya selalu mencakup
    # ambangnya). Bentuk lama menjalankan dua pemindaian
    # distinct indeks (onu_id, sampled_at) atas armada yang
    # sama pada tiap siklus optik pra-baca metrik.
    stale_ids: set[int] = set()
    recent_history_ids: set[int] = set()
    if optical_samples and onus:
        latest_rows = await db.execute(
            select(OnuSignalHistory.onu_id,
                   func.max(OnuSignalHistory.sampled_at)).where(
                id_in(db, OnuSignalHistory.onu_id,
                      [o.id for o in onus.values()],
                      "optical_latest_ids"),
                OnuSignalHistory.source == "optical",
                OnuSignalHistory.sampled_at
                > history_at - OPTICAL_HISTORY_MIN_GAP,
            ).group_by(OnuSignalHistory.onu_id))
        for latest_onu_id, latest_at in latest_rows:
            recent_history_ids.add(int(latest_onu_id))
            if sampled_at is not None and latest_at is not None \
                    and latest_at > sampled_at:
                stale_ids.add(int(latest_onu_id))
    # Bacaan pertama sesudah authorize tidak boleh terjarang:
    # penanda "sudah pernah ada bacaan pertama" adalah baris
    # histori itu sendiri, jadi melewatkannya membuat peringatan
    # ambang tolak berulang tiap siklus. Potret himpunan sebelum
    # loop (has_first_reading bertambah di dalam loop).
    first_reading_pending = frozenset(
        o.id for o in onus.values()
        if reject_below is not None and o.registered_at is not None
        and o.id not in has_first_reading)
    skipped_stale = 0
    serial_mismatch_skipped = serial_unverified_skipped = 0
    await olt_repo.lock_olt_for_write_phase(db, olt.id, claim=claim)
    for sample in sorted(optical_samples,
                         key=lambda s: (s.slot, s.port, s.onu_id)):
        onu = onus.get((sample.slot, sample.port, sample.onu_id))
        if onu is None:
            continue
        # Verifikasi serial posisi yang sama dengan sinkron status
        # (putaran 66): sampel optik posisi yang serialnya bukan
        # baris ini tidak menulis nilai/histori dan tidak
        # mengosongkan optik baris pasangan pada jendela
        # pertukaran/pindah posisi.
        verdict = _serial_verdict(getattr(sample, "serial_number", None),
                                  getattr(onu, "serial_number", None))
        if verdict == "mismatch":
            serial_mismatch_skipped += 1
            continue
        if verdict == "unverified":
            serial_unverified_skipped += 1
            continue
        if onu.id in stale_ids:
            skipped_stale += 1
            continue
        if onu.status in DEFINITE_DOWN_STATUSES:
            had_optical = any(getattr(onu, c, None) is not None
                              for c in OPTICAL_COLUMNS)
            _clear_optical(onu)
            # Cap hanya bila ada optik yang benar-benar dikosongkan
            # atau capnya menua: bentuk lama meng-UPDATE setiap ONU
            # down tiap siklus optik walau optiknya sudah kosong.
            if had_optical or sync_stamp_stale(
                    onu.last_sync_at, now, SYNC_STAMP_MAX_AGE):
                onu.last_sync_at = now
            skipped_offline += 1
            continue
        # Status unknown dengan sampel optik sah: sampel itu sendiri bukti
        # pengukuran, jadi nilainya ditulis (bukan dikosongkan). Status
        # down pasti tetap dikosongkan di atas.
        # Nilai ditulis hanya sesudah validasi rentang (D24): sampel
        # rusak (mis. Rx 12345.67) tidak boleh meledakkan Numeric(6,2)
        # dan menggagalkan job metrik seluruh OLT.
        def _number(value):
            """(angka|None, tidak_sah) untuk nilai sampel driver.

            Kontrak driver menjanjikan float|None, tetapi float()
            polos pada nilai menyimpang (teks, objek, bool, NaN)
            meledakkan siklus optik seluruh OLT atau menyamar
            sebagai bacaan (True menjadi 1.0 dBm). Nilai tidak
            sah menjadi tanpa bacaan; pemanggil mencatatnya
            (putaran 51).
            """
            if value is None:
                return None, False
            # safe_float satu definisi: bool, non-numerik,
            # non-finite, dan int raksasa (OverflowError pada
            # float() polos) semuanya tidak sah (putaran 148).
            number = safe_float(value)
            if number is None:
                return None, True
            return number, False

        def _bounded(value, lo, hi):
            number, _invalid = _number(value)
            return number if number is not None and lo <= number <= hi else None

        rx_number, rx_invalid = _number(sample.rx_power_dbm)
        olt_rx_number, olt_rx_invalid = _number(sample.olt_rx_power_dbm)
        if rx_invalid or olt_rx_invalid:
            log.warning(
                "Sampel optik tidak sah dari driver OLT %s ONU %s: "
                "rx_power_dbm=%s olt_rx_power_dbm=%s; diperlakukan "
                "sebagai tanpa bacaan",
                olt.id, onu.serial_number,
                type(sample.rx_power_dbm).__name__ if rx_invalid else "ok",
                type(sample.olt_rx_power_dbm).__name__ if olt_rx_invalid else "ok")
        # Sampel tidak sah = tanpa bacaan siklus ini: sentinel di
        # bawah membersihkan nilai lama ONU online seperti bacaan
        # None dari perangkat, bukan mempertahankan nilai basi
        # dengan cap waktu segar.
        rx_write = valid_rx_dbm(rx_number)
        olt_rx_write = valid_rx_dbm(olt_rx_number)
        writes = {
            "rx_power_dbm": rx_write,
            "tx_power_dbm": _bounded(sample.tx_power_dbm, -10.0, 15.0),
            "olt_rx_power_dbm": olt_rx_write,
            # 0.0 suhu/tegangan adalah sentinel belum terukur
            # keluarga DDM (produsen menyaringnya, putaran 233
            # D4/236 D5): konsumen pertahanan lapis kedua ini
            # menilai 0.0 sebagai tanpa bacaan, bukan menulis
            # 0.00 bercap segar menimpa bacaan sah (299 D5).
            "temperature_c": _bounded(
                sample.temperature_c, -40.0, 125.0) or None,
            "voltage_v": _bounded(sample.voltage_v, 0.0, 10.0) or None,
            "bias_current_ma": _bounded(sample.bias_current_ma, 0.0, 200.0),
        }
        # Tulis hanya kolom yang nilai tersimpannya benar-benar
        # berubah: 73,1 persen sampel optik berurutan identik
        # (terukur produksi 2026-12-07), dan setattr float yang
        # sama dengan Decimal tersimpan tetap menandai baris kotor
        # di SQLAlchemy sehingga UPDATE non-HOT terkirim untuk
        # nilai yang tidak berubah (same_numeric_2dp).
        changed = False
        for column, value in writes.items():
            if value is not None and not same_numeric_2dp(
                    getattr(onu, column, None), value):
                setattr(onu, column, value)
                changed = True
        # Sentinel segar pada ONU online (D15): baris sampel ada
        # tetapi Rx ter-decode None berarti perangkat melaporkan
        # tidak terukur SEKARANG. Nilai lama tidak boleh bertahan
        # dengan cap waktu segar seolah bacaan sehat. Status
        # unknown yang sampelnya hadir dan lolos verifikasi serial
        # posisi adalah bukti pengukuran siklus ini yang sama:
        # ONU macet di authFailed/logging berminggu-minggu tidak
        # boleh menampilkan Rx lama seolah bacaan kini (putaran
        # 266 D8). Transisi unknown TANPA sampel tetap
        # mempertahankan optik lewat apply_status_transition;
        # status down pasti sudah dikosongkan di atas.
        # Sentinel dinilai dari nilai tulis tervalidasi, bukan
        # sampel mentah (269 D4): Rx numerik di luar rentang
        # sah menghasilkan rx_write None tetapi rx_sample
        # bukan None, sehingga nilai basi bertahan dengan cap
        # segar. Kolom pendamping di bawah sudah memakai
        # writes[...] is None dengan alasan yang sama.
        # Dua pengecualian pengosongan sentinel (putaran 390
        # item 10): bacaan tidak diketahui siklus ini (baris
        # walk hilang/rusak, rx_unknown/olt_rx_unknown) bukan
        # sentinel perangkat, dan pengukuran sah yang baru saja
        # tercatat (titik histori optik di dalam jendela satu
        # siklus, mis. refresh CLI yang mengukur Rx ONU online)
        # tidak dihapus sentinel yang menyusul sesaat
        # sesudahnya. Sentinel berikutnya sesudah jendela itu
        # lewat tetap mengosongkan seperti aturan D15, dan
        # status down pasti tetap mengosongkan di atas tanpa
        # pengecualian ini.
        fresh_measurement = onu.id in recent_history_ids
        sentinel_cleared = False
        if rx_write is None and onu.status in ("online", "unknown")\
                and onu.rx_power_dbm is not None\
                and not getattr(sample, "rx_unknown", False)\
                and not fresh_measurement:
            onu.rx_power_dbm = None
            sentinel_cleared = True
        # Rx OLT tidak diketahui siklus ini (bacaan berkonflik,
        # putaran 295, atau baris walk hilang/rusak putaran 390)
        # bukan sentinel perangkat: nilai tersimpan
        # dipertahankan, hanya sentinel sah yang mengosongkan.
        if olt_rx_write is None and onu.status in ("online", "unknown")\
                and onu.olt_rx_power_dbm is not None\
                and not getattr(sample, "olt_rx_unknown", False)\
                and not fresh_measurement:
            onu.olt_rx_power_dbm = None
            sentinel_cleared = True
        # Kolom optik pendamping mengikuti aturan sentinel yang
        # sama (putaran 178): Tx/suhu/tegangan/arus yang tidak
        # dilaporkan siklus ini (atau di luar batas _bounded)
        # tidak boleh bertahan basi tanpa batas di samping Rx
        # yang sudah dibersihkan.
        if onu.status in ("online", "unknown"):
            for _column in ("tx_power_dbm", "temperature_c",
                            "voltage_v", "bias_current_ma"):
                if writes[_column] is None\
                        and getattr(onu, _column) is not None:
                    setattr(onu, _column, None)
                    sentinel_cleared = True
        # Cap sinkron hanya bila ada nilai berubah atau cap menua
        # (SYNC_STAMP_MAX_AGE): cap baru tiap siklus membuat baris
        # yang sampelnya identik tetap ter-UPDATE tiap 15 menit.
        if not sentinel_cleared and (
                changed or sync_stamp_stale(
                    onu.last_sync_at, now, SYNC_STAMP_MAX_AGE)):
            onu.last_sync_at = now
        rx_valid = rx_write
        if reject_below is not None and rx_valid is not None\
                and rx_valid < reject_below and onu.registered_at is not None:
            if onu.id not in has_first_reading:
                has_first_reading.add(onu.id)
                # Tanpa flush per baris (putaran 267 E, pola sapuan
                # putaran 121/154): flush log_activity bawaan
                # memaksa INSERT + flush seluruh perubahan ORM
                # tertunda loop optik per ONU peringatan, padahal
                # tidak ada iterasi berikutnya yang membaca baris
                # log itu dan pemanggil commit di akhir siklus.
                # Peristiwa massal (PON menurun: banyak bacaan
                # pertama di bawah ambang dalam satu siklus) tidak
                # lagi membayar round trip flush per baris di fase
                # tulis yang memegang kunci OLT.
                await log_activity(
                    db, action="onu.signal_below_reject_threshold",
                    entity_type="onu", entity_id=str(onu.id), success=False,
                    olt_id=olt.id, onu_id=onu.id,
                    after={"rx_power_dbm": rx_valid,
                           "reject_below_dbm": reject_below,
                           "warning": "First Rx reading after authorization is below the "
                                      "OLT reject threshold; ONU remains authorized, "
                                      "check path attenuation"},
                    flush=False)
                reject_warnings.append(onu.serial_number)
        # Histori menyimpan nilai yang SAMA dengan yang ditulis ke
        # baris ONU (hasil validasi di atas), bukan nilai mentah
        # sampel: nilai mentah di luar rentang yang lolos ke kolom
        # Numeric(6,2) histori menggagalkan flush seluruh siklus
        # atau tergambar sebagai pengukuran sah di grafik padahal
        # baris ONU-nya sendiri menolak nilai itu.
        if any(writes[k] is not None for k in
               ("rx_power_dbm", "tx_power_dbm", "olt_rx_power_dbm"))\
                and (onu.id not in recent_history_ids
                     or onu.id in first_reading_pending):
            db.add(OnuSignalHistory(onu_id=onu.id, status=onu.status, sampled_at=history_at,
                                    rx_power_dbm=writes["rx_power_dbm"],
                                    tx_power_dbm=writes["tx_power_dbm"],
                                    olt_rx_power_dbm=writes["olt_rx_power_dbm"],
                                    source="optical"))
        updated += 1
    # SNMP-only sync tidak boleh menghidupkan status OLT dari walk kosong: walk
    # kosong = tidak ada bukti perangkat terbaca, jadi status dibiarkan apa adanya
    # (bukan "online"). Bila ada sampel, pembacaan SNMP berhasil -> tandai ok.
    # Batasan yang tersisa: sukses SNMP saja tetap menandai online walau CLI mati;
    # status "online" di sini berarti "terjangkau lewat SNMP", bukan "CLI sehat" —
    # kesehatan CLI hanya dibuktikan job test_connection / aksi CLI.
    if optical_samples:
        _mark_olt_ok(olt, now)
    return {"updated": updated, "skipped_offline": skipped_offline,
            "skipped_stale": skipped_stale,
            "serial_mismatch_skipped": serial_mismatch_skipped,
            "serial_unverified_skipped": serial_unverified_skipped,
            "reject_below_warnings": reject_warnings,
            "olt_marked_ok": bool(optical_samples)}

def _clip(value: str | None, limit: int) -> str | None:
    """Teks bebas dari device bisa lebih panjang dari kolomnya; potong, jangan gagalkan
    seluruh job sync karena satu description panjang."""
    if value is None:
        return None
    value = value.strip()
    return value[:limit] or None


def _clip_marked(value: str | None, limit: int) -> tuple[str | None, bool]:
    """Seperti _clip, plus penanda terpotong.

    Deskripsi yang terpotong di tengah token (mis. odb_WNG-01B0) tidak
    boleh dipakai membuat master atau relink: token terakhirnya belum
    tentu utuh. Pemanggil mengadopsi teksnya untuk tampilan, tetapi
    menahan turunan token saat penanda ini menyala. Penanda ikut
    tersimpan sebagai elipsis di ujung teks supaya jalur turunan
    berikutnya (fill-empty metadata, insert) tetap tahu teks ini
    terpotong tanpa perlu penanda terpisah di DB.
    """
    if value is None:
        return None, False
    stripped = value.strip()
    if len(stripped) > limit:
        return stripped[:limit - 1] + "…", True
    return (stripped or None), False


def _heal_blocked_by_missing_template(onu, snap,
                                      management_vlans=frozenset()) -> bool:
    """Bukti snapshot bahwa templat provisioning operator belum
    terpasang, menahan penyembuhan config_state (putaran 382).

    Keputusan 2026-12-03 menyembuhkan failed/initial/configuring
    hanya dari kehadiran baris ONU di perangkat, cukup untuk resync
    entry-exists. Sejak authorize mengirim templat penuh, baris onu
    yang terdaftar belum membuktikan service-port/ip-host/PPPoE
    terpasang: authorize yang gagal di tengah templat (mis. flow 1
    ditolak) meninggalkan baris terdaftar tanpa templat, dan
    penyembuhan lama mengklaimnya success.

    Aturan minimal, dinilai dari niat baris SEBELUM mutasi
    WAN/management siklus ini:
    - stanza interface terbaca tanpa service-port
      (service_port_indices == []) plus niat provisioning apa pun;
    - stanza pon-onu-mng terbaca tanpa kandidat ip-host
      (mng_read dan management_ips == []) plus niat
      management/WAN/TR-069;
    - stanza terbaca tanpa username PPPoE (dan bukan
      pppoe_unreadable) plus niat PPPoE tersimpan;
    - kandidat terklasifikasi per sisi (putaran 383): niat WAN
      dhcp/static tanpa kandidat non-management, atau niat
      management dhcp/static/TR-069 tanpa kandidat management,
      padahal master VLAN management ada sehingga kandidat bisa
      diklasifikasi. Kandidat satu sisi tidak membuktikan sisi
      lain terpasang. Bridging/webpage tidak memakai ip-host WAN
      dan management inactive memang tanpa ip-host, jadi
      ketiadaannya bukan bukti lawan; mode kandidat yang berbeda
      dari niat juga bukan (perangkat menang, diadopsi sinkron).
    Snapshot tidak terbaca (None) bukan bukti lawan dan tidak
    menahan apa pun. Baris tanpa niat provisioning (adopsi
    warisan) tidak pernah ditahan. config_method bawaan "omci"
    bukan niat; hanya "tr069" yang dihitung.
    """
    wan_mode = getattr(onu, "wan_mode", None)
    mgmt_ip_mode = getattr(onu, "mgmt_ip_mode", None)
    tr069_intent = (
        getattr(onu, "tr069_profile_id", None) is not None
        or getattr(onu, "config_method", None) == "tr069")
    pppoe_intent = bool(getattr(onu, "pppoe_username", None)) \
        or wan_mode == "pppoe"
    wan_ip_intent = wan_mode in ("dhcp", "static") \
        and getattr(onu, "onu_mode", None) != "bridging"
    mgmt_ip_intent = mgmt_ip_mode in ("dhcp", "static")
    any_intent = bool(
        wan_mode or mgmt_ip_intent or pppoe_intent or tr069_intent
        or getattr(onu, "vlan_id", None) is not None)
    if not any_intent:
        return False
    if getattr(snap, "service_port_indices", None) == []:
        return True
    if not getattr(snap, "mng_read", False):
        return False
    candidates = getattr(snap, "management_ips", None)
    if candidates == [] and (
            wan_ip_intent or mgmt_ip_intent or tr069_intent
            or pppoe_intent):
        return True
    if candidates and management_vlans:
        has_mgmt = any(row[0] in management_vlans
                       for row in candidates)
        has_wan = any(row[0] not in management_vlans
                      for row in candidates)
        if wan_ip_intent and not has_wan:
            return True
        if (mgmt_ip_intent or tr069_intent) and not has_mgmt:
            return True
    if pppoe_intent and not getattr(snap, "pppoe_username", None) \
            and not getattr(snap, "pppoe_unreadable", False):
        return True
    return False


async def _wan_chain_heal_blocked_ids(db, candidate_ids) -> set[int]:
    """ONU kandidat penyembuhan yang rantai WAN-nya terminal gagal
    tanpa bukti sukses sesudahnya (putaran 438, item 28).

    Penilaian templat putaran 382/383 hanya membaca niat baris saat
    ini. Niat WAN operator yang gagal terminal bisa hanya ada di
    payload job rantainya (mis. wan_mode PPPoE) karena write-back
    baris hanya sesudah sukses: baris tetap DHCP, kandidat ip-host
    dua sisi hadir, lalu sinkron menyembuhkan failed menjadi
    success padahal WAN operator belum terpasang. Job failed di
    tabel adalah terminal (retry worker mempertahankan pending),
    jadi kegagalan rantai WAN terakhir menahan penyembuhan sampai
    ada sukses yang lebih baru dari jalur yang membuktikan WAN/
    provisioning: wan_mode TR-069, onu_mode, resync, atau authorize
    (rantai sesudah authorize/resync yang masih aktif menahan lewat
    active_onu_ids, yang gagal terminal lebih baru menahan di sini).
    Kegagalan di luar rantai WAN tidak menahan.

    Satu query untuk kandidat failed/initial/configuring OLT ini
    saja, bukan per ONU: DISTINCT ON mengambil baris terakhir per
    (onu, tipe, status, section) sehingga hasil terikat enam baris
    per kandidat, dan saringan onu_id memakai ix_jobs_onu_created.
    """
    if not candidate_ids:
        return set()
    section = Job.payload["section"].astext
    stamp = func.coalesce(Job.finished_at, Job.created_at)
    rows = await db.execute(
        select(Job.onu_id, Job.job_type, Job.status, section,
               stamp, Job.id)
        .where(
            Job.onu_id.in_(sorted(candidate_ids)),
            Job.job_type.in_(("tr069_set_params", "onu_mode",
                              "resync_onu", "authorize_onu")),
            Job.status.in_(("failed", "success")),
        )
        .distinct(Job.onu_id, Job.job_type, Job.status, section)
        .order_by(Job.onu_id, Job.job_type, Job.status, section,
                  stamp.desc(), Job.id.desc()))
    latest_failed: dict[int, tuple] = {}
    latest_success: dict[int, tuple] = {}
    for onu_id, job_type, status, job_section, job_stamp, job_id \
            in rows:
        wan_chain = job_type == "onu_mode" or (
            job_type == "tr069_set_params"
            and job_section == "wan_mode")
        key = (job_stamp or datetime.min.replace(tzinfo=UTC),
               job_id or 0)
        if status == "failed" and wan_chain:
            if key > latest_failed.get(onu_id, ()):
                latest_failed[onu_id] = key
        elif status == "success" and (
                wan_chain
                or job_type in ("resync_onu", "authorize_onu")):
            if key > latest_success.get(onu_id, ()):
                latest_success[onu_id] = key
    return {
        onu_id for onu_id, failed_key in latest_failed.items()
        if latest_success.get(onu_id, ()) <= failed_key
    }


async def _adoption_pre_fetch(db: AsyncSession, olt: Olt) -> dict:
    """Potret status/baseline nama-deskripsi sebelum fetch inventaris
    yang lama: baris yang berubah selama fetch (job SNMP semenit
    menulis yang lebih segar) tidak boleh ditimpa snapshot tua."""
    return {
        normalize_serial(row.serial_number): (
            row.status, getattr(row, "device_name", None),
            getattr(row, "device_description", None))
        for row in (await db.execute(
            select(Onu).where(
                Onu.olt_id == olt.id, Onu.deleted_at.is_(None))
            .options(load_only(
                Onu.serial_number, Onu.status,
                Onu.device_name, Onu.device_description)))).scalars()
    }

async def _adopt_inventory(db: AsyncSession, olt: Olt, driver: OltDriver, now: datetime,
                           claim=None) -> dict:
    """Adopsi isi NYATA OLT ke DB dari pembacaan read-only (PRD 3.1 poin 7: ONU existing
    masuk lewat discovery, metadata pelanggan diisi manual kemudian).

    BUG NYATA (OLT SBI, 2026-10-24): `fetch_inventory()` punya handler/driver tapi TIDAK
    PERNAH dipanggil job apa pun, jadi 39 ONU terdaftar dan 6 VLAN di device tidak
    pernah masuk DB; Detail OLT selalu "Belum ada ...". sync_onu_status hanya meng-update
    baris yang sudah ada, tidak pernah membuat.

    Metadata yang ADA di device cuma dua baris teks bebas per interface ONU:
    `name` dan `description` (39/39 ONU di OLT SBI punya keduanya). Keduanya
    auto-sinkron dari device (keputusan pemilik 2026-12-03, membalikkan
    aturan lama "isian operator tidak pernah ditimpa"): nilai device
    diadopsi ke `onus.name` / `onus.description` bila berbeda dari potret
    terakhir terlihat (`device_name`/`device_description`), jadi perubahan
    lewat CLI langsung masuk pada sinkron berikutnya, sedangkan edit kolom
    DB lewat aplikasi bertahan selama device tidak berubah. Nama
    pelanggan mengikuti perubahan nama device (display
    `customer_name ?? name` tidak menahan nama lama).

    TIDAK ADA di device: zone dan splitter/ODP. ZTE C300/C320 tidak punya field untuk
    itu; relasinya diturunkan dari token `zone_`/`odb_` di `description` oleh
    `sync_onu_metadata` (dipanggil sesudah adopsi di job metrics), yang sejak
    2026-12-02 membuat baris master Zone/Splitter otomatis bila belum ada lalu
    menautkan ONU-nya. Adopsi sendiri tidak menulis zone_id/splitter_id.

    Aman untuk dua proses menulis bersamaan: baris ONU baru dibuat dengan
    `INSERT ... ON CONFLICT DO NOTHING` pada unique (olt_id, serial_number) — kalau proses
    lain sudah membuatnya, kita lewati (siklus berikutnya yang meng-update), tidak ada
    baris ganda dan tidak ada job yang gagal karena IntegrityError. Urutan iterasi
    diurutkan serial supaya dua proses mengunci baris dalam urutan sama (anti-deadlock).

    INSERT/UPDATE seperti dulu, DITAMBAH auto-hapus (keputusan pemilik 2026-12-01,
    membalikkan sikap lama "tidak ada delete supaya data pelanggan aman"): baris DB
    yang serialnya tidak ada lagi di snapshot inventaris di-soft-delete
    (`deleted_at`), supaya pelanggan yang sudah dicabut dari OLT tidak tinggal
    sebagai baris hantu. Soft-delete = bisa dipulihkan dan serial/posisinya bebas
    dipakai ulang (partial unique). Penjaga supaya pembacaan sebagian tidak
    menghapus data yang sah — auto-hapus hanya jalan bila SEMUA terpenuhi:
    snapshot utuh (state device terbaca >0 baris dan setiap baris state
    ter-resolve serialnya; satu baseinfo PON gagal = seluruh auto-hapus siklus
    ini dilewati), jumlah kandidat tidak massal (<= max(10, 20% baris DB OLT
    ini) — hilang massal hampir pasti gangguan baca/kartu, bukan churn), ONU
    pernah terkonfirmasi di device (`last_sync_at` terisi; baris authorize
    yang belum pernah terlihat tidak disentuh), dan tidak ada job
    pending/running untuk ONU itu. Setiap penghapusan dicatat ke activity log
    (aksi `onu.delete`, aktor sistem) dan dihitung di hasil job.
    """
    # Potret pra-fetch: fetch inventaris CLI memakan waktu lama
    # (state, running-config, baseinfo berurutan), dan job SNMP
    # semenit menulis status serta baseline nama/deskripsi yang
    # lebih segar di tengah jendela itu. Baris yang berubah selama
    # fetch tidak boleh ditimpa snapshot yang lebih tua.
    # load_only empat kolom yang benar-benar disalin ke potret:
    # bentuk lama menarik entitas Onu utuh (JSONB port_configs,
    # bytes kredensial terenkripsi, telemetri) untuk seluruh armada
    # hanya untuk membaca empat nilai ini, lalu muatan `existing`
    # sesudah fetch menariknya sekali lagi. Nilai disalin ke tuple
    # polos di sini juga, jadi atribut tak termuat tidak pernah
    # disentuh sesudahnya.
    pre_fetch = await _adoption_pre_fetch(db, olt)
    # Lepas transaksi baca pra-fetch sebelum fetch CLI yang
    # bisa memakan ratusan detik (putaran 271): potret sudah
    # tuple polos dan fase tulis membaca ulang di bawah kunci
    # _apply_adoption, jadi koneksi tidak perlu tertahan
    # idle-in-transaction (menahan pool dan horizon xmin)
    # selama perangkat dibaca. release_db_if_clean, bukan
    # commit polos: sesi bersih adalah syaratnya, dan fake
    # tes tanpa sync_session mempertahankan perilaku lama.
    from app.core.db import release_db_if_clean

    await release_db_if_clean(db)
    fetch_started_at = datetime.now(UTC)
    inv = await driver.fetch_inventory()
    return await _apply_adoption(db, olt, inv, pre_fetch, now,
                                 fetch_started_at=fetch_started_at,
                                 claim=claim)


async def _apply_adoption(db: AsyncSession, olt: Olt, inv, pre_fetch: dict,
                          now: datetime,
                          fetch_started_at: datetime | None = None,
                          claim=None) -> dict:
    """Terapkan snapshot inventaris yang sudah terbaca ke DB.

    Dipisah dari fetch supaya sync_olt_metrics bisa membaca optik,
    provisioning, dan kesehatan device sejajar selama fetch CLI
    berjalan (bacaan device saja; tulisan DB tetap berurutan).
    """
    await olt_repo.lock_olt_for_write_phase(db, olt.id, claim=claim)
    await _upsert_pon_ports(db, olt.id, {(s.slot, s.port): None for s in inv.onus}, now)
    pon_ports = await _pon_ports_by_position(db, olt.id)
    # Kunci dict bentuk kanonis: baris lama berhuruf campuran harus tetap
    # cocok dengan snapshot kanonis, bukan dianggap hilang lalu
    # ter-auto-hapus. Dua baris aktif yang kanonisnya sama adalah
    # duplikat nyata: baris yang tersimpan kanonis menjadi wakil, dan
    # kunci itu tidak disembuhkan diam-diam (operator/migrasi yang
    # menyelesaikan duplikatnya).
    existing: dict[str, Onu] = {}
    serial_collisions: set[str] = set()
    for onu in (await db.execute(
            select(Onu).where(Onu.olt_id == olt.id,
                              Onu.deleted_at.is_(None)))).scalars():
        key = normalize_serial(onu.serial_number)
        if key in existing:
            serial_collisions.add(key)
            if existing[key].serial_number != key and onu.serial_number == key:
                existing[key] = onu
        else:
            existing[key] = onu
    # Himpunan management efektif (baris OLT menang atas global
    # bernomor sama, onu_repo.management_vlan_numbers): bentuk
    # lama hanya memilih baris management sehingga nomor yang
    # master OLT-nya internet tetap terklasifikasi management
    # dari baris globalnya (putaran 232).
    management_vlans: set[int] = set()
    if any(s.management_ips is not None for s in inv.onus):
        management_vlans = await onu_repo.management_vlan_numbers(
            db, olt.id)
    added = updated = skipped = 0
    # Tulisan massal (percepatan 2026-12-05): INSERT baris baru
    # dikumpulkan lalu dieksekusi executemany per 500 baris, dan
    # last_sync_at baris yang tidak berubah lain ditulis satu
    # UPDATE massal. Bentuk lama menulis 2056 UPDATE per siklus
    # hanya karena last_sync_at selalu maju.
    pending_inserts: list[dict] = []
    # Serial/posisi yang sudah antre INSERT siklus ini: snapshot
    # dengan serial sama di dua posisi (ONU berpindah di antara
    # bacaan state dan baseinfo yang sejajar) atau dua serial di
    # posisi sama tidak boleh antre dua kali. ON CONFLICT DO
    # NOTHING memang membuang duplikatnya di DB, tetapi eviksi
    # pemilik posisi untuk duplikat kedua sudah terlanjur jalan
    # sebelum INSERT dan baris yang dieviksi bisa ikut ter-auto-
    # hapus siklus ini padahal insert-nya tidak pernah terjadi.
    pending_serials: set[str] = set()
    pending_positions: set[tuple[int, int]] = set()
    dup_skipped = 0
    unchanged_seen_ids: list[int] = []
    online_unchanged_ids: list[int] = []
    with_name = with_descr = with_pppoe = with_wan_vlan = with_management = 0
    names_adopted = descriptions_adopted = wan_cleared = config_healed = 0
    splitter_detached = 0
    description_changed: set[int] = set()
    # ONU dengan job aktif tidak disentuh penyembuhan config_state di bawah:
    # job tulis yang sedang berjalan adalah pemilik keadaan konfigurasinya.
    active_onu_ids = set((await db.execute(
        select(Job.onu_id).where(
            Job.olt_id == olt.id,
            Job.status.in_(("pending", "running")),
            Job.onu_id.is_not(None),
        )
    )).scalars())
    # Job tulis yang SELESAI selama fetch berjalan tidak lagi
    # aktif saat apply, tetapi snapshot yang terbaca sebelum
    # tulisnya tidak boleh diterapkan di atas write-back job
    # itu (putaran 214): himpunan beku diperluas dengan ONU
    # yang tulis perangkatnya selesai sesudah fetch dimulai
    # (job tulis + aksi langsung onu.action.*), pola
    # _device_write_finished_after jalur provisioning pra-baca.
    # Himpunan yang sama menggerbangi pembekuan posisi/WAN,
    # eviksi pemilik posisi INSERT, dan penyembuhan
    # config_state; siklus berikutnya merekonsiliasi dari
    # snapshot segar.
    if fetch_started_at is not None:
        active_onu_ids |= set((await db.execute(
            select(Job.onu_id).where(
                Job.olt_id == olt.id,
                Job.job_type.in_(job_repo.DEVICE_WRITE_JOB_TYPES),
                Job.finished_at.is_not(None),
                Job.finished_at > fetch_started_at,
                Job.onu_id.is_not(None),
            )
        )).scalars())
        active_onu_ids |= set((await db.execute(
            select(ActivityLog.onu_id).where(
                ActivityLog.olt_id == olt.id,
                ActivityLog.action.like("onu.action.%"),
                ActivityLog.created_at > fetch_started_at,
                ActivityLog.onu_id.is_not(None),
            )
        )).scalars())
    # Kandidat penyembuhan config_state yang rantai WAN-nya
    # terminal gagal tanpa sukses sesudahnya (putaran 438):
    # dinilai sekali di sini untuk kandidat OLT ini, bukan query
    # per ONU di loop utama.
    wan_chain_blocked_ids = await _wan_chain_heal_blocked_ids(
        db, {
            onu.id for onu in existing.values()
            if getattr(onu, "config_state", None)
            in ("failed", "initial", "configuring")
            and getattr(onu, "id", None) is not None
            and onu.id not in active_onu_ids
        })
    # Katalog Tipe ONU: tipe yang dilaporkan perangkat adalah master yang sah;
    # baris katalog dibuat otomatis saat ada ONU yang memakainya (keputusan
    # pemilik 2026-12-02). Cache per nama supaya satu siklus tidak query berulang.
    type_cache: dict[str, int | None] = {}
    types_linked = 0
    # Pertukaran posisi dua ONU (serial A kini di index lama B dan
    # sebaliknya, mis. dua ONU fisik tertukar port lewat CLI) menabrak
    # unique (pon_port_id, onu_index) bila posisi baru ditulis satu per
    # satu: UPDATE pertama melanggar karena pasangannya masih memegang
    # posisi itu, dan seluruh job metrik gagal berulang. Lepas index
    # semua baris yang berpindah lebih dulu, flush, baru loop utama
    # menulis posisi finalnya.
    # Status inventaris di luar enum onu_status (decoder driver lain /
    # perangkat berubah) tidak boleh menggagalkan seluruh siklus metrik
    # di flush enum: snapshotnya dilewati dan dihitung, sama seperti
    # jalur status per menit. Serialnya tetap terlihat perangkat
    # (seen_serials di bawah memakai inv.onus utuh), jadi barisnya
    # tidak ikut auto-hapus; admin_state tak sah diperlakukan tidak
    # terbaca (None), bukan ditulis apa adanya.
    invalid_status = 0
    moved = False
    # Posisi asal baris yang index-nya dilepas: bila penulisan
    # posisi barunya ternyata bertabrakan dengan pemilik yang
    # tidak boleh digeser siklus ini (job aktif / masih di
    # perangkat tanpa pelepasan), posisi asalnya dipulihkan dan
    # penulisan dibekukan, bukan menabrak unique (pon, index)
    # dan menggagalkan seluruh job metrik.
    # Kunci id() objek, bukan onu.id: baris existing jalur ini
    # selalu ORM nyata ber-id, tetapi pemanggil lama/fake tanpa
    # atribut id tidak boleh meledak di titik ini (pola getattr
    # yang sama dengan pemeriksaan active_onu_ids di bawah).
    released_originals: dict[int, tuple[int, int | None]] = {}
    for snap in inv.onus:
        if snap.status not in OnuStatus.enums:
            continue
        onu = existing.get(normalize_serial(snap.serial_number))
        pon_port_id = pon_ports.get((snap.slot, snap.port))
        if onu is not None and getattr(onu, "id", None) not in active_onu_ids and pon_port_id is not None and (
                onu.pon_port_id != pon_port_id or onu.onu_index != snap.onu_id):
            released_originals[id(onu)] = (onu.pon_port_id, onu.onu_index)
            onu.onu_index = None
            moved = True
    if moved:
        await db.flush()
    # Indeks posisi (pon_port_id, onu_index) -> baris pemiliknya,
    # dibangun sekali sesudah pelepasan index baris berpindah di
    # atas. Bentuk lama memindai seluruh `existing.values()` untuk
    # setiap serial baru (dan memindai ulang `inv.onus` untuk
    # memeriksa pemilik posisi masih ada di perangkat): pada
    # armada 2.056 ONU TGR siklus dengan banyak serial baru
    # membayar O(armada x serial-baru) perbandingan Python.
    # setdefault menjaga pemilik pertama dalam urutan iterasi yang
    # sama seperti pemindaian lama. `seen_serials` dihitung sekali
    # di sini dan dipakai ulang pemeriksaan pemilik posisi maupun
    # auto-hapus di bawah.
    position_owners: dict[tuple[int, int], Onu] = {}
    for _owner in existing.values():
        if _owner.onu_index is not None:
            position_owners.setdefault(
                (_owner.pon_port_id, _owner.onu_index), _owner)
    seen_serials = {normalize_serial(s.serial_number) for s in inv.onus}
    for snap in sorted(inv.onus, key=lambda s: s.serial_number):
        # Bentuk kanonis sejak titik simpan: snapshot dari driver lain
        # (atau fixture) yang berhuruf campuran tidak boleh menjadi
        # baris yang tidak ditemukan lookup berkunci serial.
        serial = normalize_serial(snap.serial_number)
        if snap.status not in OnuStatus.enums:
            invalid_status += 1
            continue
        snap_admin_state = snap.admin_state if snap.admin_state in OnuAdminState.enums else None
        if snap.name:
            with_name += 1
        if snap.description:
            with_descr += 1
        pon_port_id = pon_ports.get((snap.slot, snap.port))
        if pon_port_id is None:
            skipped += 1
            continue
        # Hanya kandidat VLAN management (aturan keras: chip "Mgmt IP" tidak boleh pernah
        # menampilkan IP di luar VLAN management). Pilih deterministik: kandidat pertama
        # yang membawa IP, urutan seperti dilaporkan perangkat; tanpa kandidat ber-IP,
        # mode kandidat pertama tetap dipakai dan kolom IP dibiarkan apa adanya.
        management = [row for row in snap.management_ips or [] if row[0] in management_vlans]
        mgmt = next((row for row in management if row[2]), management[0] if management else None)
        # Kebalikannya: IP WAN = kandidat PERTAMA di luar VLAN management yang membawa IP
        # (aturan keras: `ip_address` dan `wan_ip_address` tidak pernah saling mewakili).
        # Master tanpa VLAN management = tidak ada dasar memastikan "non-management" -> None.
        wan_ip = next((row[2] for row in snap.management_ips or []
                       if row[0] not in management_vlans and row[2]), None)\
            if management_vlans else None
        wan_candidate = next(
            (row for row in snap.management_ips or [] if row[0] not in management_vlans),
            None,
        ) if management_vlans else None
        # Kandidat ip-host hanya bisa diklasifikasi management/non-management
        # bila master management ada; tanpa master, daftar kandidat kosong
        # (stanza terbaca, memang tidak ada ip-host) tetap bukti sah,
        # sedangkan kandidat yang ada tidak bisa dinilai.
        candidates_classifiable = bool(management_vlans) or snap.management_ips == []
        if mgmt:
            with_management += 1
        type_id: int | None = None
        # Fragmen tipe berakhir tanda hubung (wrap tak terbaca) diperlakukan
        # tidak terbaca di seluruh jalur inventaris: string dan tautan
        # katalog lama tidak ditimpa potongan, katalog tidak dibuat darinya.
        snap_type = snap.onu_type if snap.onu_type and not snap.onu_type.endswith("-") else None
        if snap_type:
            key = snap_type.lower()
            if key not in type_cache:
                type_row = await master_data_service.get_or_create_onu_type(db, snap_type)
                type_cache[key] = type_row.id if type_row else None
            type_id = type_cache[key]
        onu = existing.get(serial)
        if onu is None:
            if serial in pending_serials\
                    or (pon_port_id, snap.onu_id) in pending_positions:
                # Duplikat snapshot (lihat pending_serials di atas):
                # lewati sebelum eviksi apa pun dan hitung jujur,
                # bukan diam-diam dibuang ON CONFLICT di DB.
                dup_skipped += 1
                continue
            # Bentrok posisi PON yang dipakai ulang: serial baru menempati posisi
            # yang masih diklaim baris DB lain (serial lama) — DO NOTHING diam-diam
            # akan membuat ONU baru ini tidak pernah teradopsi. Baris lama yang
            # sudah tidak ada di perangkat ditandai offline + posisinya dilepas
            # (onu_index=None) supaya INSERT baru bisa jalan; kalau baris lama
            # ternyata masih ada di perangkat (konflik nyata), lewati dengan
            # alasan, bukan diam.
            position_owner = position_owners.get((pon_port_id, snap.onu_id))
            if position_owner is not None:
                if position_owner.id in active_onu_ids:
                    # Job tulis pemilik posisi sedang berjalan (mis.
                    # replace): snapshot bisa menangkap keadaan tengah
                    # jalan. Eviksi ditunda siklus berikutnya (D19).
                    skipped += 1
                    continue
                if normalize_serial(position_owner.serial_number) in seen_serials:
                    skipped += 1
                    continue
                apply_status_transition(
                    db, position_owner, "offline", now,
                    down_reason="position_reused_by_new_serial")
                position_owner.onu_index = None
                # Posisi bebas sesudah eviksi: serial baru berikutnya
                # di posisi yang sama tidak boleh menemukan pemilik
                # yang sama lagi (pemindaian lama tidak menemukannya
                # karena onu_index-nya sudah None).
                position_owners.pop((pon_port_id, snap.onu_id), None)
            # Baris baru menerima keadaan WAN perangkat yang sama seperti
            # jalur update: tanpa ini ONU hasil adopsi tampil tanpa
            # PPPoE/VLAN WAN sampai siklus metrik berikutnya (15 menit).
            insert_wan_mode = insert_onu_mode = None
            # Pasangan PPPoE hanya dipakai bila username muat utuh di
            # kolomnya: username kepanjangan yang dibuang diam-diam
            # sambil passwordnya tetap disimpan meninggalkan password
            # tanpa username dan mode pppoe tanpa kredensial sah.
            pppoe_usable = bool(snap.pppoe_username)\
                and len(snap.pppoe_username) <= 100\
                and not snap.pppoe_unreadable
            if pppoe_usable:
                insert_wan_mode, insert_onu_mode = "pppoe", "routing"
                with_pppoe += 1
            elif snap.mng_read and wan_candidate is not None\
                    and wan_candidate[1] in ("dhcp", "static"):
                insert_wan_mode, insert_onu_mode = wan_candidate[1], "routing"
            insert_wan_vlan = None
            if snap.wan_vlan is not None:
                insert_wan_vlan = wan_vlan_not_management(
                    snap.wan_vlan, snap.management_ips, set(management_vlans))
                with_wan_vlan += 1
            # Trio statis baris baru (putaran 282): kandidat
            # management untuk trio mgmt, kandidat WAN terpilih
            # untuk trio WAN; hanya trio kesatuan yang masuk.
            mgmt_trio = _candidate_static_trio(mgmt)
            wan_trio = _candidate_static_trio(wan_candidate)\
                if insert_wan_mode == "static" else None
            pending_inserts.append(dict(
                olt_id=olt.id, pon_port_id=pon_port_id, onu_index=snap.onu_id,
                serial_number=serial, auth_type="sn", onu_type=_clip(snap_type, 50),
                onu_type_id=type_id,
                name=_clip(snap.name, 100), customer_name=_clip(snap.name, 100),
                description=_clip_marked(snap.description, 512)[0],
                device_name=_clip(snap.name, 100),
                device_description=_clip_marked(snap.description, 512)[0],
                status=snap.status, config_state="success",
                admin_state=snap_admin_state,
                mgmt_ip_mode=mgmt[1] if mgmt else None,
                ip_address=mgmt[2] if mgmt else None,
                mgmt_subnet_mask=mgmt_trio[0] if mgmt_trio else None,
                mgmt_gateway=mgmt_trio[1] if mgmt_trio else None,
                wan_ip_address=wan_ip,
                wan_subnet_mask=wan_trio[0] if wan_trio else None,
                wan_gateway=wan_trio[1] if wan_trio else None,
                wan_dns=wan_trio[2] if wan_trio else None,
                wan_mode=insert_wan_mode, onu_mode=insert_onu_mode,
                pppoe_username=snap.pppoe_username if pppoe_usable else None,
                pppoe_password_enc=encrypt_secret(snap.pppoe_password)
                if pppoe_usable and snap.pppoe_password else None,
                wan_vlan=insert_wan_vlan,
                service_port_indices=list(snap.service_port_indices)
                if snap.service_port_indices is not None else None,
                last_seen_at=now if snap.status == "online" else None,
                last_sync_at=now, registered_at=now,
            ))
            pending_serials.add(serial)
            pending_positions.add((pon_port_id, snap.onu_id))
            continue
        _before = (getattr(onu, "serial_number", None),
                   getattr(onu, "pon_port_id", None),
                   getattr(onu, "onu_index", None),
                   getattr(onu, "status", None),
                   getattr(onu, "config_state", None),
                   getattr(onu, "onu_type", None),
                   getattr(onu, "onu_type_id", None),
                   getattr(onu, "name", None),
                   getattr(onu, "customer_name", None),
                   getattr(onu, "description", None),
                   getattr(onu, "device_name", None),
                   getattr(onu, "device_description", None),
                   getattr(onu, "admin_state", None),
                   getattr(onu, "mgmt_ip_mode", None),
                   getattr(onu, "ip_address", None),
                   getattr(onu, "wan_ip_address", None),
                   getattr(onu, "wan_subnet_mask", None),
                   getattr(onu, "wan_gateway", None),
                   getattr(onu, "wan_dns", None),
                   getattr(onu, "wan_dns_secondary", None),
                   getattr(onu, "mgmt_subnet_mask", None),
                   getattr(onu, "mgmt_gateway", None),
                   getattr(onu, "wan_mode", None),
                   getattr(onu, "onu_mode", None),
                   getattr(onu, "pppoe_username", None),
                   getattr(onu, "pppoe_password_enc", None),
                   getattr(onu, "wan_vlan", None),
                   _indices_snapshot(getattr(onu, "service_port_indices", None)),
                   getattr(onu, "wan_remote_access", None))
        if onu.serial_number != serial and serial not in serial_collisions:
            # Sembuhkan baris lama berhuruf campuran ke bentuk kanonis
            # supaya lookup berkunci serial (yang menormalisasi masukan
            # ke huruf besar) menemukannya lagi, bukan 404.
            onu.serial_number = serial
        # Baris berubah selama fetch (job SNMP semenit menulis
        # status/baseline lebih segar): status dan adopsi
        # nama/deskripsi siklus ini dilewati, posisi tetap dari
        # inventaris karena hanya CLI yang membuktikan posisi.
        changed_during_fetch = pre_fetch.get(serial) is not None and\
            pre_fetch[serial] != (onu.status,
                                  getattr(onu, "device_name", None),
                                  getattr(onu, "device_description", None))
        # Tabrakan posisi tujuan dengan pemilik lain (putaran 65):
        # pelepasan index di atas hanya membebaskan posisi baris
        # yang berpindah dan tidak berjob aktif. Baris yang
        # berpindah KE posisi pemilik berjob aktif (pertukaran
        # dengan pasangan yang sedang di-move/replace operator),
        # atau ke posisi pemilik yang masih di perangkat tetapi
        # index-nya tidak dilepas (status snapshot tak sah),
        # sebelumnya menulis posisi itu apa adanya dan flush
        # commit menabrak unique (pon_port_id, onu_index):
        # seluruh job metrik gagal IntegrityError dan fase
        # optik/kesehatan siklus itu ikut hilang. Pemilik yang
        # sudah tidak ada di snapshot dieviksi dulu seperti jalur
        # INSERT (offline + index dilepas + flush) sebelum posisi
        # ditulis; pemilik lain membekukan penulisan posisi
        # baris ini siklus ini (posisi asal dipulihkan).
        position_frozen = getattr(onu, "id", None) in active_onu_ids
        if not position_frozen\
                and (onu.pon_port_id, onu.onu_index) != (pon_port_id, snap.onu_id):
            target_owner = position_owners.get((pon_port_id, snap.onu_id))
            if target_owner is not None and target_owner is not onu:
                if id(target_owner) in released_originals:
                    pass  # index pemilik sudah dilepas + ter-flush
                elif getattr(target_owner, "id", None) in active_onu_ids\
                        or normalize_serial(
                            target_owner.serial_number) in seen_serials:
                    position_frozen = True
                else:
                    apply_status_transition(
                        db, target_owner, "offline", now,
                        down_reason="position_reused_by_new_serial")
                    target_owner.onu_index = None
                    position_owners.pop((pon_port_id, snap.onu_id), None)
                    await db.flush()
        if position_frozen:
            # Job tulis aktif adalah pemilik posisi dan status baris
            # ini: snapshot inventaris tidak atomik (state,
            # running-config, baseinfo dibaca berurutan) dan bisa
            # menangkap keadaan sebelum move/replace commit, jadi
            # tulis posisi dan status dibekukan siklus ini seperti
            # mutasi WAN di bawah. last_sync_at tetap maju karena
            # snapshot memang melihat serial ini di perangkat.
            original = released_originals.get(id(onu))
            if original is not None:
                onu.pon_port_id, onu.onu_index = original
                if original[1] is not None:
                    # Posisi asal berpenghuni lagi: serial baru
                    # berikutnya di posisi itu harus menemukan
                    # pemiliknya dan dilewati jujur, bukan INSERT
                    # yang dibuang diam-diam ON CONFLICT.
                    position_owners[original] = onu
            pass  # last_sync_at ditulis massal sesudah loop
        else:
            # Indeks posisi mengikuti perpindahan baris ini dalam
            # siklus yang sama: serial baru berikutnya di posisi
            # lama tidak boleh menemukan pemilik yang sudah pindah
            # (pemindaian lama membaca onu_index terkini per snap).
            old_position = (onu.pon_port_id, onu.onu_index)
            onu.pon_port_id, onu.onu_index = pon_port_id, snap.onu_id
            if old_position[0] != pon_port_id and\
                    await _detach_splitter_if_pon_mismatch(db, onu):
                # Posisi terbukti perangkat berpindah PON: splitter
                # terikat PON asal dilepas supaya baris tidak
                # melanggar invariant splitter-PON (pola jalur
                # metadata semenit).
                splitter_detached += 1
            if position_owners.get(old_position) is onu:
                del position_owners[old_position]
            position_owners[(pon_port_id, snap.onu_id)] = onu
            if not changed_during_fetch:
                # Transisi status adopsi menulis efek yang sama
                # dengan sinkron status (riwayat, last_down,
                # pengosongan optik): penugasan status polos
                # meninggalkan Rx basi dan kejadian down yang
                # tidak pernah tercatat sinkron berikutnya.
                apply_status_transition(db, onu, snap.status, now)
        heal_blocked = False
        if getattr(onu, "config_state", None) in ("failed", "initial", "configuring")\
                and getattr(onu, "id", None) not in active_onu_ids:
            # Snapshot membuktikan ONU ini terdaftar di perangkat pada
            # posisinya: provisioning-nya nyata, config_state
            # failed/initial/configuring adalah sisa kegagalan lama
            # (mis. resync ditolak entry-exists, authorize terminal di
            # luar _record) yang tidak boleh terus memblokir
            # diagnostik dan job tulis. Configuring hanya disembuhkan
            # bila tidak ada job aktif pemiliknya (active_onu_ids).
            # Pengecualian putaran 382: snapshot yang membuktikan
            # templat provisioning operator belum terpasang menahan
            # penyembuhan; baris terdaftar saja bukan bukti templat
            # authorize penuh selesai. Pengecualian putaran 438:
            # rantai WAN terminal gagal tanpa sukses sesudahnya
            # menahan juga, karena niat WAN operator bisa hanya ada
            # di payload job gagal itu dan tidak terbaca dari baris.
            heal_blocked = _heal_blocked_by_missing_template(
                onu, snap, management_vlans) \
                or getattr(onu, "id", None) in wan_chain_blocked_ids
            if not heal_blocked:
                onu.config_state = "success"
                config_healed += 1
        if snap_type:
            # Tipe perangkat = sumber kebenaran: string disegarkan (memperbaiki
            # nama terpotong dari parser lama) dan tautan katalog mengikuti
            # tipe yang dilaporkan, termasuk re-type lewat CLI.
            if type_id is not None and onu.onu_type_id != type_id:
                types_linked += 1
            onu.onu_type = _clip(snap_type, 50)
            onu.onu_type_id = type_id
        # Auto-sinkron perubahan luar (keputusan pemilik 2026-12-03): nilai
        # perangkat diadopsi bila berbeda dari potret terakhir terlihat.
        # Perangkat tidak berubah -> edit kolom DB lewat aplikasi bertahan.
        # snap None = stanza tidak terbaca, kolom tidak disentuh.
        if snap.name is not None and not changed_during_fetch:
            device_name = _clip(snap.name, 100)
            # Baseline NULL (baris authorize yang belum pernah
            # tersinkron): bandingkan dengan nama aplikasi yang
            # memang dikirim authorize, bukan dengan NULL. Bentuk
            # lama menilai nama perangkat yang sama sebagai
            # perubahan luar pada sinkron pertama (pola jalur
            # metrik SNMP).
            name_baseline = getattr(onu, "device_name", None)
            if name_baseline is None:
                name_baseline = _clip(getattr(onu, "name", None), 100)
            if device_name != name_baseline:
                onu.name = device_name
                # Nama pelanggan mengikuti perubahan nama perangkat supaya
                # display `customer_name ?? name` tidak menahan nama lama.
                onu.customer_name = device_name
                names_adopted += 1
            onu.device_name = device_name
        if snap.description is not None and not changed_during_fetch:
            device_description, desc_truncated = _clip_marked(snap.description, 512)
            # Baseline NULL (baris authorize sukses yang belum
            # pernah tersinkron, item 7 dan 22 antrean test
            # ONU): deskripsi perangkat belum pernah teramati,
            # jadi observasi pertama bukan perubahan luar,
            # termasuk deskripsi bawaan perangkat (mis.
            # ONU-6:106) saat form authorize tanpa deskripsi
            # sehingga tidak ada perintah deskripsi terkirim.
            # Bentuk lama membandingkannya dengan NULL atau
            # deskripsi aplikasi kosong sehingga sinkron pertama
            # menandai description_changed dan turunan deskripsi
            # mengosongkan zone, splitter, port, dan
            # external_id pilihan operator. Teks pertama
            # diadopsi sebagai baseline; deteksi perubahan
            # mulai siklus berikutnya. Pola jalur metrik SNMP.
            first_observation = getattr(
                onu, "device_description", None) is None
            desc_baseline = getattr(onu, "device_description", None)
            if desc_baseline is None:
                desc_baseline = _clip_marked(
                    getattr(onu, "description", None), 512)[0]
            if device_description != desc_baseline:
                onu.description = device_description
                if getattr(onu, "id", None) is not None \
                        and not desc_truncated \
                        and not first_observation:
                    description_changed.add(onu.id)
                descriptions_adopted += 1
            onu.device_description = device_description
        if snap_admin_state:
            onu.admin_state = snap_admin_state
        # ONU berjob tulis aktif: snapshot bisa menangkap keadaan
        # tengah jalan aksi (mis. PPPoE di tengah urutan hapus-tulis),
        # jadi mutasi WAN/management siklus ini dilewati seluruhnya
        # dan direkonsiliasi siklus berikutnya (D19). Baris yang
        # penyembuhannya tertahan bukti templat kosong (putaran 382)
        # atau rantai WAN terminal gagal (putaran 438)
        # dibekukan sama: mutasi perangkat-menang siklus ini akan
        # menghapus niat WAN/management yang menahan penyembuhan,
        # lalu siklus berikutnya menyembuhkan baris yang sama tanpa
        # templat. Niat operator bertahan sampai resync/authorize
        # memasang templatnya; snapshot yang membuktikan templat
        # terpasang membuka bekunya pada siklus itu juga.
        wan_frozen = getattr(onu, "id", None) in active_onu_ids \
            or heal_blocked
        # WAN: perangkat sumber kebenaran penuh. Stanza `pon-onu-mng` terbaca
        # (mng_read) membuat ketiadaan PPPoE/flow berarti konfigurasi memang
        # dicabut di perangkat, jadi kolom ikut dikosongkan. Stanza tidak
        # terbaca atau parse management ambigu (management_ips None) bukan
        # bukti penghapusan — kolom lama dipertahankan.
        wan_candidate = next(
            (row for row in snap.management_ips or [] if row[0] not in management_vlans),
            None,
        ) if management_vlans else None
        # Username PPPoE melebihi lebar kolom (100) tidak bisa disimpan
        # utuh: menulisnya apa adanya meledakkan flush
        # (StringDataRightTruncation bukan DriverError, jadi seluruh
        # job metrik gagal tiap siklus), dan memotongnya menyimpan
        # kredensial yang salah. Perlakukan seperti pasangan tidak
        # terbaca utuh: tahan adopsi dan pengosongan.
        pppoe_unusable = snap.pppoe_unreadable or (
            bool(snap.pppoe_username) and len(snap.pppoe_username) > 100)
        if wan_frozen or pppoe_unusable:
            # Pasangan PPPoE tidak terbaca utuh: tahan adopsi dan
            # pengosongan supaya username baru tidak berpasangan dengan
            # password lama dan PPPoE tidak diklaim dicabut.
            pass
        elif snap.pppoe_username:
            # Perangkat = sumber kebenaran WAN: PPPoE di running-config menimpa kolom DB.
            onu.wan_mode, onu.onu_mode = "pppoe", "routing"
            onu.pppoe_username = snap.pppoe_username
            # Sama seperti jalur running-config: username tanpa token
            # password tidak dicampur password lama.
            onu.pppoe_password_enc = encrypt_secret_if_changed(
                onu.pppoe_password_enc, snap.pppoe_password)
            with_pppoe += 1
        elif snap.mng_read:
            if onu.pppoe_username or onu.pppoe_password_enc:
                wan_cleared += 1
            onu.pppoe_username = None
            onu.pppoe_password_enc = None
            if wan_candidate is not None and wan_candidate[1] in ("dhcp", "static"):
                onu.wan_mode, onu.onu_mode = wan_candidate[1], "routing"
            elif candidates_classifiable and snap.management_ips is not None:
                # Parse ambigu atau master management kosong bukan
                # bukti WAN dicabut (D5): wan_mode lama dipertahankan.
                onu.wan_mode = None
        if not wan_frozen and snap.service_port_indices is not None:
            # Indeks service-port nyata dari stanza interface: sumber
            # pencabutan attached-VLAN. None berarti stanza tidak
            # terbaca, kolom lama dipertahankan. Di luar gerbang
            # wan_frozen snapshot tengah aksi menimpa indeks hasil
            # write-back job dan pengurangan attached-VLAN
            # berikutnya melewatkan pencabutan satu service-port
            # (putaran 266 D7).
            onu.service_port_indices = list(snap.service_port_indices)
        if wan_frozen:
            pass
        elif snap.wan_vlan is not None:
            # Sama alasannya: VLAN WAN di `flow 1` perangkat menimpa kolom DB.
            # Aturan: WAN = VLAN yang BUKAN ditandai management.
            onu.wan_vlan = wan_vlan_not_management(
                snap.wan_vlan, snap.management_ips, set(management_vlans))
            with_wan_vlan += 1
        elif snap.mng_read and not getattr(snap, "wan_vlan_unreadable", False):
            # Flow 1 berbentuk flow tetapi tidak ter-resolve bukan
            # bukti VLAN WAN dicabut (putaran 212 D1): kolom lama
            # dipertahankan, pola pppoe_unreadable.
            onu.wan_vlan = None
        if wan_frozen:
            pass
        elif mgmt:
            # Perangkat + master VLAN = sumber kebenaran management; timpa hasil aksi manual.
            # `onus.vlan_id` TIDAK disentuh di sini: itu VLAN utama dari provisioning
            # SNMP (lihat onboarding_sync), bukan milik management. Nomor VLAN
            # management tampil dari `service_vlans` (is_management) di detail,
            # lihat `OnuDetail.mgmt_vlan`. Kandidat terbaca apa adanya: mode
            # dhcp/inactive berarti tidak ada IP statis, kolom IP dikosongkan.
            onu.mgmt_ip_mode = mgmt[1]
            # IP sewa DHCP tidak terbaca CLI (mgmt[2] kosong): untuk
            # ONU TR-069 IP itu diisi derive dari ACS, jadi jangan
            # dikosongkan sinkron CLI tiap siklus.
            if mgmt[2] is not None or\
                    getattr(onu, "config_method", None) != "tr069":
                onu.ip_address = mgmt[2]
            # Trio manajemen (putaran 282): static ber-trio
            # kesatuan menimpa simpanan; static ber-trio tidak
            # terbaca mempertahankan simpanan (bukan bukti trio
            # berubah); dhcp/inactive membuktikan trio lama
            # bukan lagi konfigurasi perangkat.
            mgmt_trio = _candidate_static_trio(mgmt)
            if mgmt_trio is not None:
                onu.mgmt_subnet_mask, onu.mgmt_gateway = mgmt_trio[:2]
            elif mgmt[1] in ("dhcp", "inactive"):
                onu.mgmt_subnet_mask = None
                onu.mgmt_gateway = None
        elif snap.mng_read and candidates_classifiable\
                and snap.management_ips is not None:
            onu.mgmt_ip_mode = None
            onu.ip_address = None
            onu.mgmt_subnet_mask = None
            onu.mgmt_gateway = None
        if not wan_frozen and snap.wan_remote_access is not None:
            # Sama seperti field WAN lain di fungsi ini: snapshot
            # tengah aksi job tulis tidak menimpa hasil write-back
            # job (putaran 266 D7).
            onu.wan_remote_access = snap.wan_remote_access
        if wan_frozen:
            pass
        elif wan_ip:
            # IP non-management hanya masuk kolom WAN.
            onu.wan_ip_address = wan_ip
        elif snap.mng_read and candidates_classifiable\
                and snap.management_ips is not None:
            onu.wan_ip_address = None
        # Trio WAN (putaran 282): kandidat static ber-trio
        # kesatuan menimpa simpanan; mode WAN terbukti bukan
        # static (kandidat dhcp, PPPoE terbaca, atau stanza
        # terbaca tanpa kandidat WAN) mengosongkannya; kandidat
        # static ber-trio tidak terbaca dan snapshot tidak
        # terbaca mempertahankan simpanan.
        if wan_frozen or pppoe_unusable:
            pass
        else:
            wan_trio = _candidate_static_trio(wan_candidate)
            if wan_trio is not None and not snap.pppoe_username:
                (onu.wan_subnet_mask, onu.wan_gateway,
                 onu.wan_dns) = wan_trio
                # Render CLI ip-host hanya mengenal
                # primary-dns: trio CLI terbukti berarti tidak
                # ada DNS sekunder di perangkat (putaran 284).
                onu.wan_dns_secondary = None
            elif snap.pppoe_username:
                onu.wan_subnet_mask = None
                onu.wan_gateway = None
                onu.wan_dns = None
                onu.wan_dns_secondary = None
            elif snap.mng_read and candidates_classifiable\
                    and snap.management_ips is not None\
                    and not (wan_candidate is not None
                             and wan_candidate[1] == "static"):
                onu.wan_subnet_mask = None
                onu.wan_gateway = None
                onu.wan_dns = None
                onu.wan_dns_secondary = None
        _after = (getattr(onu, "serial_number", None),
                   getattr(onu, "pon_port_id", None),
                   getattr(onu, "onu_index", None),
                   getattr(onu, "status", None),
                   getattr(onu, "config_state", None),
                   getattr(onu, "onu_type", None),
                   getattr(onu, "onu_type_id", None),
                   getattr(onu, "name", None),
                   getattr(onu, "customer_name", None),
                   getattr(onu, "description", None),
                   getattr(onu, "device_name", None),
                   getattr(onu, "device_description", None),
                   getattr(onu, "admin_state", None),
                   getattr(onu, "mgmt_ip_mode", None),
                   getattr(onu, "ip_address", None),
                   getattr(onu, "wan_ip_address", None),
                   getattr(onu, "wan_subnet_mask", None),
                   getattr(onu, "wan_gateway", None),
                   getattr(onu, "wan_dns", None),
                   getattr(onu, "wan_dns_secondary", None),
                   getattr(onu, "mgmt_subnet_mask", None),
                   getattr(onu, "mgmt_gateway", None),
                   getattr(onu, "wan_mode", None),
                   getattr(onu, "onu_mode", None),
                   getattr(onu, "pppoe_username", None),
                   getattr(onu, "pppoe_password_enc", None),
                   getattr(onu, "wan_vlan", None),
                   _indices_snapshot(getattr(onu, "service_port_indices", None)),
                   getattr(onu, "wan_remote_access", None))
        if _after != _before:
            onu.last_sync_at = now
            if snap.status == "online":
                onu.last_seen_at = now
        elif getattr(onu, "id", None) is not None:
            unchanged_seen_ids.append(onu.id)
            if snap.status == "online":
                online_unchanged_ids.append(onu.id)
        updated += 1
    # Eksekusi tulisan massal: INSERT ON CONFLICT DO NOTHING per
    # 500 baris (balapan antar proses adopsi tetap aman; posisi
    # sudah dibersihkan di loop dan autoflush mengeksekusi eviksi
    # sebelum INSERT pertama), lalu satu UPDATE last_sync_at untuk
    # baris terlihat yang tidak berubah lain.
    adopted: list[tuple[int, str]] = []
    for _start in range(0, len(pending_inserts), 500):
        _chunk = pending_inserts[_start:_start + 500]
        _res = await db.execute(
            insert(Onu).values(_chunk).on_conflict_do_nothing()
            .returning(Onu.id, Onu.serial_number))
        _rows = _res.all()
        added += len(_rows)
        adopted.extend((_row[0], _row[1]) for _row in _rows)
    # Otorisasi adopsi tercatat per ONU baru (Riwayat menampilkan
    # peristiwa otorisasinya; keputusan pemilik 2026-12-08).
    await activity_log_repo.log_adopted_onus(
        db, olt_id=olt.id, adopted=adopted, created_at=now)
    # Cap massal baris tak berubah hanya untuk cap yang menua
    # (ambang core.signal yang sama dengan jalur status/optik):
    # baris yang baru saja dicap siklus lain tidak perlu di-UPDATE
    # lagi hanya untuk menggeser capnya beberapa menit. Penjaga
    # auto-hapus membaca terisi/tidaknya last_sync_at, dan cap
    # segar (< ambang) sudah terisi, jadi semantiknya utuh.
    # ANY(array) satu bind parameter untuk kedua cap massal ini
    # (core.db.id_in, putaran 123): daftarnya sebesar baris tak
    # berubah satu OLT pada tiap rekonsiliasi penuh.
    if unchanged_seen_ids:
        await db.execute(
            update(Onu).where(
                id_in(db, Onu.id, unchanged_seen_ids, "unchanged_seen_ids"),
                stamp_stale_clause(
                    Onu.last_sync_at, now, SYNC_STAMP_MAX_AGE))
            .values(last_sync_at=now))
    if online_unchanged_ids:
        await db.execute(
            update(Onu).where(
                id_in(db, Onu.id, online_unchanged_ids, "online_unchanged_ids"),
                stamp_stale_clause(
                    Onu.last_seen_at, now, SEEN_STAMP_MAX_AGE))
            .values(last_seen_at=now))
    # Keutuhan snapshot satu definisi untuk auto-hapus DAN cap
    # rekonsiliasi penuh: state terbaca >0 baris, semua baris
    # ter-resolve serialnya, dan jumlah serial unik terlihat sama
    # dengan total baris state perangkat. state_total=0 (bacaan
    # state kosong/terpotong jadi header saja) atau serial ganda
    # antarposisi (seen menyusut dari total) bukan rekonsiliasi
    # tuntas, walau state_unresolved-nya 0.
    snapshot_complete = (
        inv.state_total > 0
        and inv.state_unresolved == 0
        and len(seen_serials) == inv.state_total
    )
    # Auto-hapus baris DB yang sudah tidak ada di OLT (keputusan pemilik
    # 2026-12-01): pelanggan dicabut dari perangkat -> barisnya ikut hilang
    # dari aplikasi pada sinkron inventaris berikutnya. Semua penjaga di
    # docstring fungsi ini; kegagalan penjaga = lewati, bukan hapus sebagian.
    missing = [onu for serial, onu in existing.items() if serial not in seen_serials]
    auto_deleted = 0
    auto_delete_skipped: dict[str, int] = {}

    def _skip_auto_delete(reason: str, count: int = 1) -> None:
        auto_delete_skipped[reason] = auto_delete_skipped.get(reason, 0) + count

    if missing:
        from app.services.olt_service import get_advanced_settings

        if not (await get_advanced_settings(db))["auto_delete_missing_enabled"]:
            _skip_auto_delete("dimatikan_pengaturan", len(missing))
            missing = []
    if missing:
        if not snapshot_complete:
            _skip_auto_delete("snapshot_tidak_utuh", len(missing))
        else:
            # Cek ulang job aktif tepat sebelum penghapusan (K7):
            # potret active_onu_ids di awal adopsi bisa basi oleh
            # resync yang diantre operator selama loop berjalan, dan
            # resync adalah jalur pemulihan yang sah untuk baris ini.
            fresh_active = set((await db.execute(
                select(Job.onu_id).where(
                    Job.olt_id == olt.id,
                    Job.status.in_(("pending", "running")),
                    Job.onu_id.is_not(None),
                )
            )).scalars())
            candidates = []
            for onu in missing:
                if onu.id in fresh_active:
                    _skip_auto_delete("job_berjalan")
                elif onu.id in active_onu_ids:
                    # Tulis perangkat selesai selama fetch atau
                    # aksi langsung tercatat selama fetch
                    # (299 C6): snapshot yang terbaca sebelum
                    # tulis itu tidak membuktikan ONU dicabut,
                    # dan job-nya sudah terminal sehingga
                    # fresh_active tidak lagi melihatnya.
                    # Siklus berikutnya merekonsiliasi dari
                    # snapshot segar.
                    _skip_auto_delete("tulis_selama_fetch")
                elif onu.last_sync_at is None:
                    # Belum pernah terkonfirmasi di perangkat (mis. authorize
                    # gagal/belum selesai): bukan "sudah tidak ada di OLT".
                    # Snapshot utuh membuktikan authorize-nya tidak
                    # terdaftar: configuring yatim ditutup failed (K1).
                    if getattr(onu, "config_state", None) == "configuring":
                        onu.config_state = "failed"
                        config_healed += 1
                    _skip_auto_delete("belum_pernah_terlihat")
                else:
                    candidates.append(onu)
            if len(candidates) > max(10, len(existing) // 5):
                _skip_auto_delete("hilang_massal", len(candidates))
                candidates = []
            # Satu UPDATE berpenjaga untuk semua kandidat (putaran
            # 240 E): bentuk lama membayar satu UPDATE per kandidat
            # (sampai batas hilang-massal, ratusan round trip di
            # fase tulis yang memegang kunci OLT). Semantik K7
            # tidak berubah: NOT EXISTS tetap dinilai per baris
            # pada saat baris itu terkunci (EvalPlanQual sesudah
            # kunci FOR SHARE enqueue lepas), dan RETURNING
            # menyebut baris yang benar-benar terhapus; kandidat
            # yang kalah balapan dilewati jujur seperti sebelumnya.
            deleted_ids: set[int] = set()
            if candidates:
                # Penjaga balapan yang sama pada UPDATE (299 C6):
                # job tulis yang selesai atau aksi langsung yang
                # tercatat sesudah fetch dimulai tetapi sesudah
                # saringan kandidat di atas tetap menahan
                # barisnya pada saat baris terkunci.
                fetch_guards = []
                if fetch_started_at is not None:
                    fetch_guards = [
                        ~exists(select(Job.id).where(
                            Job.onu_id == Onu.id,
                            Job.job_type.in_(
                                job_repo.DEVICE_WRITE_JOB_TYPES),
                            Job.finished_at.is_not(None),
                            Job.finished_at > fetch_started_at)),
                        ~exists(select(ActivityLog.id).where(
                            ActivityLog.onu_id == Onu.id,
                            ActivityLog.action.like("onu.action.%"),
                            ActivityLog.created_at > fetch_started_at)),
                    ]
                res = await db.execute(update(Onu).where(
                    Onu.id.in_([o.id for o in candidates]),
                    Onu.deleted_at.is_(None),
                    ~exists(select(Job.id).where(
                        Job.onu_id == Onu.id,
                        Job.status.in_(("pending", "running")))),
                    *fetch_guards,
                ).values(deleted_at=now).returning(Onu.id)
                    .execution_options(synchronize_session=False))
                deleted_ids = {int(i) for i in res.scalars()}
            _acs_cleanups: list[tuple[int, str]] = []
            for onu in sorted(candidates, key=lambda o: o.serial_number):
                if onu.id not in deleted_ids:
                    _skip_auto_delete("job_berjalan")
                    continue
                # Nilai ter-commit tanpa menandai kotor: penetapan
                # biasa membuat flush ORM mengulang UPDATE
                # per baris yang baru saja dibatch (putaran 240).
                if isinstance(onu, Onu):
                    set_committed_value(onu, "deleted_at", now)
                else:  # baris fake tes bukan instans ORM
                    onu.deleted_at = now
                auto_deleted += 1
                # Device ACS ONU ter-auto-hapus dibersihkan
                # (putaran 214): device yatim ber-IP manajemen
                # lama tidak boleh terikat ke ONU berikutnya.
                # Dikumpulkan dan diantre massal sesudah loop
                # (putaran 238): enqueue() satuan per kandidat
                # mengulang kunci baris OLT + savepoint + INSERT
                # di fase tulis yang memegang kunci OLT.
                if getattr(onu, "genieacs_device_id", None):
                    _acs_cleanups.append(
                        (onu.id, onu.genieacs_device_id))
                # Log tanpa flush per baris (putaran 154): INSERT
                # log-nya satu flush sesudah loop seperti
                # sapuan stale-release job; kandidat ratusan tidak
                # lagi membayar round trip flush per baris di fase
                # tulis yang memegang kunci OLT.
                await log_activity(
                    db, action="onu.delete", entity_type="onu",
                    entity_id=str(onu.id), success=True,
                    olt_id=olt.id, onu_id=onu.id,
                    before={"serial_number": onu.serial_number,
                            "customer_name": onu.customer_name,
                            "name": onu.name, "status": onu.status},
                    after={"reason": "auto: not present on the OLT during inventory sync"},
                    flush=False,
                )
            if _acs_cleanups:
                from app.services import tr069_service

                await tr069_service.enqueue_device_cleanups(
                    db, olt_id=olt.id, cleanups=_acs_cleanups,
                    created_by=None)
            if auto_deleted:
                await db.flush()
    vlans_added = 0
    unique_vids = list(dict.fromkeys(inv.vlan_ids))
    if unique_vids:
        # Satu INSERT multi-baris (pola _upsert_pon_ports, putaran
        # 21): sebelumnya satu execute per VLAN perangkat tiap siklus
        # metrik. on_conflict_do_nothing: nama/tipe yang sudah diisi
        # operator tidak ditimpa; rowcount Postgres = baris benar-benar
        # masuk, sama dengan jumlah per-baris sebelumnya.
        stmt = insert(Vlan).values([
            {"olt_id": olt.id, "vlan_id": vid, "name": f"VLAN{vid}"}
            for vid in unique_vids])
        res = await db.execute(stmt.on_conflict_do_nothing(constraint="uq_vlan_olt_vlanid"))
        vlans_added = res.rowcount or 0
    # Keanggotaan port uplink per VLAN dari stanza perangkat
    # (inversi di driver): tab VLAN menampilkan port pembawa
    # dari DB, dan tanpa sinkron ini VLAN bawaan perangkat
    # tampil kosong karena DB hanya terisi job Nexfiber.
    vlan_ports_synced = 0
    if inv.uplink_vlan_ports is not None:
        from app.services.vlan_service import sync_vlan_uplink_ports

        vlan_ports_synced = await sync_vlan_uplink_ports(
            db, olt.id, inv.uplink_vlan_ports, inv.uplink_port_names)
    return {"onus_added": added, "onus_updated": updated,
            # Keutuhan snapshot untuk cap rekonsiliasi penuh
            # (putaran 62): snapshot dengan baris state tak
            # ter-resolve bukan rekonsiliasi tuntas, jadi cap
            # last_full_inventory_at tidak boleh maju karenanya.
            "state_total": inv.state_total,
            "state_unresolved": inv.state_unresolved,
            "snapshot_complete": snapshot_complete,
            "onus_skipped_unknown_port": skipped,
            "onus_skipped_duplicate_snapshot": dup_skipped,
            "onus_skipped_invalid_status": invalid_status, "vlans_added": vlans_added,
            "onu_types_linked": types_linked,
            "onu_types_resolved": len([v for v in type_cache.values() if v is not None]),
            "onus_auto_deleted": auto_deleted,
            "splitter_detached": splitter_detached,
            "auto_delete_skipped": auto_delete_skipped,
            "vlans_on_device": len(inv.vlan_ids),
            "vlan_uplink_ports_synced": vlan_ports_synced,
            # Bukti seberapa banyak metadata yang MEMANG dibaca dari perangkat (bukan tebakan).
            "onus_with_device_name": with_name, "onus_with_device_description": with_descr,
            "onus_with_pppoe": with_pppoe, "onus_with_wan_vlan": with_wan_vlan,
            "onus_with_management_ip": with_management,
            # Auto-sinkron perubahan luar: berapa nilai perangkat yang diadopsi
            # siklus ini, dan ONU mana yang description-nya berubah (turunan
            # zone/splitter/alamatnya dihitung ulang onboarding_sync).
            "names_adopted": names_adopted,
            "descriptions_adopted": descriptions_adopted,
            "description_changed_onu_ids": sorted(description_changed),
            "wan_cleared": wan_cleared, "config_healed": config_healed}

def _prefetch_phase_error(result, label: str) -> DriverError:
    """Kegagalan pra-baca fase metrik sebagai DriverError jujur.

    DriverError diteruskan apa adanya (pesannya sudah aman dari
    sumber driver). Galat tak terduga hanya menyebut nama tipenya:
    pesan ini masuk hasil job yang tampil ke pengguna dalam
    cakupan, dan str(exc) mentah bisa memuat detail internal atau
    token keluaran device (pola putaran 71 D2).
    """
    if isinstance(result, DriverError):
        return result
    log.warning("%s gagal karena galat tak terduga: %s",
                label, type(result).__name__)
    return DriverError(f"{label} failed: {type(result).__name__}")


async def _device_write_finished_after(db: AsyncSession, olt_id: int,
                                       since: datetime, *, host=None,
                                       cli_port=None,
                                       snmp_port=None) -> bool:
    """Ada tulis device OLT ini yang selesai sesudah `since`?

    Bukti dari job tulis device yang finished_at-nya lewat dan
    log aksi langsung operator (onu.action.*): keduanya mengubah
    provisioning device sesudah pra-baca metrik diambil, jadi
    snapshot pra-baca tidak lagi boleh dicerminkan (putaran 110).
    Lingkupnya device fisik, bukan satu baris OLT (putaran 149
    C1): dua baris OLT bisa menunjuk device yang sama
    (host+port sama), dan tulis lewat baris saudara mengubah
    provisioning yang sama; probe satu baris melewatkannya dan
    cermin pra-baca memundurkan tautan profil/VLAN ke nilai
    pra-tulis. Sesi palsu tes tanpa scalar() tidak bisa
    membuktikan tulis: jawab False seperti penjaga fake lain di
    codebase.
    """
    scalar = getattr(db, "scalar", None)
    if scalar is None:
        return False
    sibling = job_repo.sibling_olt_ids_select(
        olt_id, host, cli_port, snmp_port)
    job_hit = await scalar(
        select(Job.id).where(
            job_repo.device_olt_condition(
                olt_id, host, cli_port, snmp_port),
            Job.job_type.in_(job_repo.DEVICE_WRITE_JOB_TYPES),
            Job.finished_at.is_not(None),
            Job.finished_at > since).limit(1))
    if job_hit is not None:
        return True
    act_scope = (ActivityLog.olt_id.in_(sibling) if sibling is not None
                 else ActivityLog.olt_id == olt_id)
    act_hit = await scalar(
        select(ActivityLog.id).where(
            act_scope,
            ActivityLog.action.like("onu.action.%"),
            ActivityLog.created_at > since).limit(1))
    return act_hit is not None


async def sync_olt_metrics(db: AsyncSession, olt: Olt, driver: OltDriver,
                           *, full: bool = True, claim=None) -> dict:
    """Optical ONU + kesehatan OLT + adopsi inventory dalam SATU job per OLT
    (DECISIONS "Job & scheduling": gabung ke job optical, jangan bikin job terpisah) —
    satu siklus koneksi ke OLT tiap 15 menit.

    Mode ringan (full=False, perintah pengguna 2026-12-05):
    inventaris CLI dilewati; fase SNMP (optik, metadata,
    kesehatan, PON) tetap jalan. Inventaris penuh hanya saat
    onboarding, sinkron manual, atau rekonsiliasi berkala
    (handler memutuskan dari last_full_inventory_at). ONU baru
    tetap muncul di mode ringan lewat sinkron metadata SNMP
    semenit; detail CLI-nya (PPPoE, VLAN WAN, management)
    menyusul pada rekonsiliasi penuh berikutnya, dan auto-hapus
    hanya berjalan pada mode penuh.
    """
    async def _refresh_olt() -> None:
        # Rollback fase meng-expire atribut olt; membaca olt.id
        # sesudahnya memicu lazy-load di luar greenlet
        # (MissingGreenlet, kasus TGR 2026-12-05: fase optik gagal,
        # rollback, lalu metadata membaca olt.id dan job gagal
        # internal). Muat ulang eksplisit sesudah tiap rollback.
        refresh = getattr(db, "refresh", None)
        if refresh is None:
            return
        try:
            await refresh(olt)
        except Exception as exc:
            raise DriverError(
                "OLT row could not be refreshed after phase rollback"
            ) from exc

    # Pra-baca perangkat sejajar (percepatan 2026-12-05): bacaan
    # optik, provisioning, dan kesehatan adalah bacaan perangkat
    # murni tanpa tulisan DB, jadi berjalan bersamaan dengan fetch
    # inventaris CLI yang panjang (running-config 157 detik di
    # TGR). Tulisan DB tiap fase tetap berurutan sesudahnya dengan
    # isolasi kegagalan yang sama; kegagalan pra-baca menjadi
    # kegagalan fasenya, bukan kegagalan seluruh siklus.
    async def _prefetch(method, args):
        # Semua kegagalan bacaan menjadi kegagalan fasenya (bukan
        # hanya DriverError): galat transport/parser lain yang
        # lolos dari bungkus DriverError sebelumnya meledak di titik
        # await fase dan menggagalkan seluruh siklus, atau tidak
        # pernah diambil bila fase inventaris gagal lebih dulu
        # (task exception was never retrieved). Pembatalan tetap
        # diteruskan supaya drain di finally benar-benar berhenti.
        # Korutina metode dibuat DI SINI, bukan sebelum task
        # dibuat (putaran 201 F): task yang dibatalkan drain
        # sebelum sempat berjalan tidak lagi meninggalkan
        # korutina metode yang tidak pernah di-await
        # (RuntimeWarning "coroutine was never awaited" pada fase
        # inventaris yang gagal tanpa yield, mis. penolakan sesi).
        try:
            return await method(*args), datetime.now(UTC)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            return exc, datetime.now(UTC)

    def _prefetch_task(method_name: str, *args):
        method = getattr(driver, method_name, None)
        if method is None:
            return None
        return asyncio.create_task(_prefetch(method, args))

    optical_prefetch = _prefetch_task("fetch_optical", None, None)
    provisioning_prefetch = _prefetch_task("fetch_provisioning")
    health_prefetch = _prefetch_task("fetch_health")
    _prefetch_tasks = [t for t in (optical_prefetch, provisioning_prefetch,
                                   health_prefetch) if t is not None]

    async def _drain_prefetches() -> None:
        # Task pra-baca tidak boleh hidup sesudah job ini selesai
        # atau gagal: bacaan yatim menahan sesi CLI/SNMP perangkat
        # dan galatnya tidak pernah diambil. Yang belum selesai
        # dibatalkan; yang sudah selesai diambil hasilnya di sini
        # bila fasenya tidak sempat mengonsumsinya.
        for task in _prefetch_tasks:
            if not task.done():
                task.cancel()
        if _prefetch_tasks:
            await asyncio.gather(*_prefetch_tasks, return_exceptions=True)

    def _phase_error(result, label: str) -> DriverError:
        return _prefetch_phase_error(result, label)
    try:
        if not full:
            inventory = {"inventory_skipped": True,
                         "description_changed_onu_ids": []}
        else:
            try:
                pre_fetch = await _adoption_pre_fetch(db, olt)
                # Lepas transaksi baca sebelum fetch CLI panjang
                # (putaran 271, pola jalur adopsi di atas).
                from app.core.db import release_db_if_clean

                await release_db_if_clean(db)
                fetch_started_at = datetime.now(UTC)
                inv = await driver.fetch_inventory()
                inventory = await _apply_adoption(
                    db, olt, inv, pre_fetch, datetime.now(UTC),
                    fetch_started_at=fetch_started_at, claim=claim)
            except DriverError as exc:
                # Inventaris CLI gagal (mis. timeout satu perintah): fase
                # SNMP sesudahnya (optik, metadata, health) tetap jalan.
                # Adopsi tidak terjadi siklus ini dan auto-hapus tidak
                # berjalan karena snapshot tidak terbukti utuh.
                await db.rollback()
                if isinstance(exc, SessionRefusedError):
                    # Penolakan sesi bukan kegagalan fase biasa
                    # (putaran 158 C1): menelannya sebagai hasil
                    # parsial membuat job metrik sukses selagi CLI
                    # ditolak perangkat, sehingga penundaan tanpa
                    # penalti worker (keputusan pemilik 2026-12-02:
                    # OLT menolak sesi selagi sesi lain aktif ->
                    # tunda sampai ada yang selesai) tidak pernah
                    # terpicu dan inventaris basi sampai tick 15
                    # menit berikutnya; login CLI yang rusak pun
                    # tidak pernah menjadi kegagalan job. Fase
                    # inventaris adalah fase pertama dan belum ada
                    # fase yang ter-commit, jadi meneruskannya
                    # bersih: worker menunda (sesi lain aktif /
                    # kredensial terbukti) atau menggagalkan dengan
                    # retry biasa (kegagalan sungguhan).
                    raise
                await _refresh_olt()
                inventory = {"inventory_failed": True,
                             "inventory_error": redacted_error_text(exc),
                             "description_changed_onu_ids": []}
            else:
                # Commit tahap inventaris CLI tersendiri (K5): adopsi yang sudah
                # terbukti dari perangkat tidak boleh ikut rollback hanya karena
                # bulkwalk optik SNMP sesudahnya gagal sesaat. Kegagalan optik
                # menjadi hasil parsial jujur (optical_failed), bukan kegagalan
                # seluruh siklus.
                # Cap rekonsiliasi penuh hanya maju bila snapshot
                # utuh (putaran 62, diperketat putaran 64): baseinfo
                # sebagian yang timeout meninggalkan ONU tak
                # ter-resolve, bacaan state kosong membuktikan apa
                # pun, dan serial ganda antarposisi menyusutkan
                # seen dari total state; cap yang maju karenanya
                # menunda rekonsiliasi berikutnya sejam penuh
                # padahal siklus 15 menit berikutnya bisa
                # menuntaskannya. Predikatnya satu definisi di
                # _apply_adoption (snapshot_complete).
                if inventory.get("snapshot_complete"):
                    olt.last_full_inventory_at = datetime.now(UTC)
                await db.commit()
        # Fase SNMP (optik, metadata/provisioning, health, refresh PON)
        # memegang kunci SNMP per perangkat yang sama dengan job SNMP
        # mandiri: tanpa kunci ini metrik dan sync_onu_optical mandiri
        # bisa menulis histori sinyal ganda bersamaan (putaran 20).
        # Kunci advisory Postgres di luar kunci memori menutup celah
        # antar proses (indeks partial unique hanya per tipe); urutan
        # advisory lalu memori sama dengan jalur job SNMP mandiri di
        # worker supaya tidak deadlock. Fase inventaris CLI di atas
        # tetap di luar kunci. Metrik menunggu kunci (bukan antre
        # ulang): durasi optik terukur belasan detik, dan batas keras
        # job membatalkan penantian yang tidak wajar.
        _dkey = device_key(getattr(olt, "host", None), olt.id,
                           getattr(olt, "cli_port", None),
                           getattr(olt, "snmp_port", None))
        async with snmp_device_lock(_dkey, wait=True), snmp_lock_for(_dkey):
            optical_samples, optical_fetched_at = (
                await optical_prefetch if optical_prefetch is not None
                else (None, None))
            try:
                if isinstance(optical_samples, Exception):
                    raise _phase_error(optical_samples, "Optical pre-read")
                optical = await sync_onu_optical(
                    db, olt, driver, samples=optical_samples,
                    sampled_at=optical_fetched_at, claim=claim)
            except DriverError as exc:
                await db.rollback()
                await _refresh_olt()
                optical = {"optical_failed": True, "optical_error": redacted_error_text(exc),
                           "olt_marked_ok": False}
            else:
                # Fase optik yang berhasil di-commit sendiri: rollback fase
                # metadata sesudahnya tidak boleh membuang sampel optik dan
                # histori sinyal yang sudah terbukti terbaca.
                await db.commit()
            # Provisioning per-ONU (VLAN layanan, profil kecepatan, jarak) — SNMP, 7 bulkwalk untuk
            # seluruh OLT. Tanpa langkah ini `onus.service_vlan_ids` tidak pernah terisi dan modal
            # "Update attached VLANs" selalu terbuka tanpa centang: `sync_onu_metadata` sudah ada
            # dan sudah diuji, tapi TIDAK PERNAH dipanggil dari job manapun (grep kosong).
            # `create_master=True` (keputusan pemilik 2026-12-02, membalikkan aturan
            # lama): token `zone_`/`odb_` di description perangkat adalah master yang
            # sah — baris Zone/Splitter dibuat otomatis saat ada pelanggan yang
            # memakainya, lalu ONU ditautkan. Speed profile dan VLAN sudah lebih dulu
            # berperilaku sama lewat provisioning/adopsi.
            # Isolasi fase: kegagalan metadata tidak membuang hasil inventaris
            # dan optik yang sudah tercommit, dan kegagalan health tidak
            # membuang metadata. Tiap fase yang berhasil di-commit sendiri;
            # kegagalan menjadi hasil parsial jujur di hasil job.
            try:
                provisioning_value, provisioning_fetched_at = (
                    await provisioning_prefetch
                    if provisioning_prefetch is not None
                    else (None, None))
                if provisioning_value is not None\
                        and not isinstance(provisioning_value, Exception)\
                        and provisioning_fetched_at is not None\
                        and await _device_write_finished_after(
                            db, olt.id, provisioning_fetched_at,
                            host=getattr(olt, "host", None),
                            cli_port=getattr(olt, "cli_port", None),
                            snmp_port=getattr(olt, "snmp_port", None)):
                    # Snapshot pra-baca mendahului tulis perangkat
                    # yang selesai di tengah inventaris: cermin
                    # darinya memundurkan tautan profil/VLAN DB ke
                    # nilai pra-tulis. Baca ulang segar di dalam
                    # kunci SNMP ini (putaran 110); gagal baca
                    # ulang menjadi metadata_failed jujur.
                    provisioning_value = await driver.fetch_provisioning()
                metadata = await onboarding_sync.sync_onu_metadata(
                    db, olt, driver, create_master=True,
                    description_changed_ids=set(inventory["description_changed_onu_ids"]),
                    prefetched_provisioning=provisioning_value,
                    claim=claim,
                )
                await db.commit()
            except DriverError as exc:
                await db.rollback()
                await _refresh_olt()
                metadata = {"metadata_failed": True, "metadata_error": redacted_error_text(exc)}
            now = datetime.now(UTC)
            try:
                if health_prefetch is not None:
                    health, health_fetched_at = await health_prefetch
                else:
                    health = await driver.fetch_health()
                    health_fetched_at = datetime.now(UTC)
                if isinstance(health, Exception):
                    raise _phase_error(health, "Health pre-read")
            except DriverError as exc:
                await db.rollback()
                await _refresh_olt()
                health = OltHealth()
                metadata = {**metadata, "health_failed": True,
                            "health_error": redacted_error_text(exc)}
            await olt_repo.lock_olt_for_write_phase(db, olt.id, claim=claim)
            # Jangan timpa data baik dengan None/[] saat SNMP gagal sesaat: fetch_health
            # mengembalikan None/[] bila walk gagal, dan nilai lama lebih berguna daripada
            # kosong. Hanya nilai yang benar-benar ada yang ditulis.
            # Batas di titik tulis: persen 0-100 dan suhu fisik; nilai
            # mustahil dari driver mana pun tidak meledakkan Numeric(5,2).
            if health.cpu_pct is not None and 0 <= health.cpu_pct <= 100:
                olt.cpu_pct = health.cpu_pct
            if health.ram_pct is not None and 0 <= health.ram_pct <= 100:
                olt.ram_pct = health.ram_pct
            if health.temperature_c is not None\
                    and -40 <= health.temperature_c <= 125:
                olt.temperature_c = health.temperature_c
            # Uptime dalam detik dari TimeTicks uint32 dibagi 100
            # (putaran 466): batas lama 4.294.967.295 mencampur
            # ticks dan detik, meloloskan 136 tahun ke kolom.
            if health.uptime_seconds is not None\
                    and 0 <= health.uptime_seconds <= 42_949_672:
                olt.uptime_seconds = health.uptime_seconds
            # Teks bebas perangkat dipotong ke lebar kolom seperti jalur
            # inventaris: satu sysName kepanjangan tidak boleh
            # meledakkan flush dan menggagalkan fase health seluruh OLT.
            for column, value, limit in (
                    ("software_version", health.software_version, 100),
                    ("sys_name", health.sys_name, 255),
                    ("sys_location", health.sys_location, 255)):
                clipped = _clip(value, limit)
                if clipped:
                    setattr(olt, column, clipped)
            if health.cards:
                olt.cards = [asdict(card) for card in health.cards]
            if health.uplink_ports:
                olt.uplink_ports = health.uplink_ports
            # Cap waktu adalah waktu bacaan perangkat, bukan waktu
            # fase ini berjalan: pra-baca kesehatan selesai di awal
            # siklus, dan fase inventaris/optik/metadata sesudahnya
            # bisa berjalan menit-menitan (pola sampled_at optik).
            if health.cli_read:
                olt.health_cli_at = health_fetched_at
            if health.snmp_read:
                olt.health_snmp_at = health_fetched_at
            # Commit fase health sebelum refresh PON: rollback refresh PON
            # hanya membuang tulisan PON fase itu, bukan cap waktu dan nilai
            # health yang sudah berhasil dibaca.
            await db.commit()
            try:
                # States PON pra-baca sebelum _upsert_pon_ports
                # mengunci baris OLT (putaran 265): walk SNMP
                # tidak berjalan di bawah kunci OLT+Job.
                pon_states = await _fetch_pon_states(driver)
                await _upsert_pon_ports(
                    db, olt.id, {(p.slot, p.port): p.ifindex for p in await driver.list_pon_ports()}, now
                )
                pon_oper_written = await _refresh_pon_oper_states(
                    db, olt, driver, prefetched=pon_states)
            except DriverError as exc:
                await db.rollback()
                await _refresh_olt()
                pon_oper_written = 0
                metadata = {**metadata, "pon_refresh_failed": True,
                            "pon_refresh_error": redacted_error_text(exc)}
        # _mark_olt_ok hanya bila minimal satu pembacaan PERANGKAT terbukti
        # berhasil: sebelumnya selalu ditandai online di akhir job ini, bahkan
        # bila semua pembacaan (optik, inventory, health) gagal/kosong — OLT
        # yang tidak terjangkau tampil online karena job-nya "selesai".
        # Bukti perangkat (putaran 20): fase metadata saja tidak cukup karena
        # turunan deskripsinya bekerja dari DB tanpa menyentuh perangkat, jadi
        # klausa metadata wajib provisioning SNMP-nya juga berhasil; sukses
        # inventaris CLI adalah bukti walau tidak ada ONU yang berubah.
        has_data = bool(optical.get("olt_marked_ok")) or any(
            v is not None for v in (health.cpu_pct, health.ram_pct, health.temperature_c,
                                    health.uptime_seconds, health.software_version,
                                    health.sys_name, health.sys_location)
        ) or bool(health.cards) or bool(health.uplink_ports)\
            or bool(inventory.get("onus_added")) or bool(inventory.get("onus_updated"))\
            or (full and not inventory.get("inventory_failed"))\
            or (not metadata.get("metadata_failed")
                and not metadata.get("provisioning_failed"))\
            or not metadata.get("pon_refresh_failed")
        if has_data:
            _mark_olt_ok(olt, now)
        else:
            # Semua fase gagal: job harus failed, bukan success kosong
            # yang membuat OLT tak terjangkau tampak tersinkron. Fase
            # parsial sudah tercommit per fase di atas; kegagalan
            # dicatat sebagai sebab job (putaran 44 C-P4).
            reasons = [str(v) for v in (
                inventory.get("inventory_error"), optical.get("optical_error"),
                metadata.get("metadata_error"), metadata.get("health_error"),
                metadata.get("pon_refresh_error")) if v]
            raise DriverError(
                "OLT metrics sync failed in all phases"
                + (f": {'; '.join(reasons)}" if reasons else ""))
        return {**optical, **inventory, **metadata,
                "cards": len(health.cards), "uplink_ports": health.uplink_ports,
                "pon_oper_written": pon_oper_written, "olt_marked_ok": has_data,
                # Bukti sesi CLI siklus ini untuk probe penolakan sesi
                # worker (putaran 170): mode penuh yang inventarisnya
                # tidak gagal pasti membuka sesi (connect yang
                # ditolak meneruskan SessionRefusedError dan job
                # gagal, bukan sukses); mode ringan dan inventaris
                # gagal hanya membuktikan sesi bila fase health
                # benar-benar terhubung. Tanpa penanda ini siklus
                # ringan yang connect CLI-nya ditolak tetapi fase
                # SNMP-nya sukses dihitung bukti sesi aktif oleh
                # exists_cli_job_finished_since.
                "cli_session": bool(
                    health.cli_connected
                    or (full and not inventory.get("inventory_failed")))}
    finally:
        await _drain_prefetches()

async def sync_unconfigured(db: AsyncSession, olt: Olt, driver: OltDriver,
                            claim=None) -> dict:
    """UPSERT what the scan saw, then drop rows it didn't. Only reached when the scan
    succeeded — a driver exception skips this, so a failed scan never wipes old data.

    Tambahan: scan KOSONG tidak lagi menghapus semua pending. Scan kosong yang valid
    (OLT memang tidak punya ONU unconfigured) hanya terjadi bila daftar PON
    device terbaca (list_pon_ports non-kosong) — bila PON pun tidak terbaca,
    hasil scan tidak bisa dipercaya dan penghapusan dilewati. Ini membedakan
    "kosong yang valid" dari "output error yang kebetulan kosong".
    """
    now = datetime.now(UTC)
    found = await driver.list_unconfigured()
    pon_ports_for_check = await driver.list_pon_ports()
    if not found and not pon_ports_for_check:
        # Tidak ada bukti perangkat benar-benar terbaca: jangan hapus pending lama,
        # dan jangan tandai OLT online dari hasil yang meragukan ini.
        return {"found": 0, "skipped_unknown_port": 0, "wipe_skipped_empty_untrusted": True}
    ports: dict[tuple[int, int], int | None] = {(i.slot, i.port): None for i in found}
    ports.update({(p.slot, p.port): p.ifindex for p in pon_ports_for_check})
    await olt_repo.lock_olt_for_write_phase(db, olt.id, claim=claim)
    await _upsert_pon_ports(db, olt.id, ports, now)
    pon_ports = await _pon_ports_by_position(db, olt.id)
    seen, skipped = [], 0
    # Satu upsert multi-baris untuk seluruh scan (putaran 84 E,
    # pola _upsert_pon_ports): bentuk lama membayar satu execute
    # per pending pada tiap siklus semenit, jadi scan berisi
    # ratusan ONU belum terkonfigurasi (mis. sesudah OLT baru
    # dipasang) membayar ratusan round trip untuk satu siklus.
    # Serial kembar dalam satu scan didedupe di dict dengan
    # kemunculan terakhir menang, persis hasil upsert berurutan
    # lama (ON CONFLICT multi-baris menolak menyentuh baris yang
    # sama dua kali dalam satu statement). `seen` tetap diisi per
    # item supaya hitungan found tidak berubah.
    upserts: dict[str, dict] = {}
    for item in sorted(found, key=lambda i: i.serial_number):
        pon_port_id = pon_ports.get((item.slot, item.port))
        if pon_port_id is None:
            skipped += 1  # PON port not registered in DB yet
            continue
        # Kanonikkan sejak titik simpan: get_pending menormalisasi
        # masukan ke huruf besar, jadi pending berhuruf campuran tidak
        # akan pernah ditemukan authorize.
        serial = normalize_serial(item.serial_number)
        # onu_type kolom String(50): tipe perangkat yang lebih panjang
        # dipotong di titik simpan, bukan menggagalkan scan unconfigured.
        # Fragmen berakhir tanda hubung (termasuk hasil potongan di
        # sini) adalah tipe tidak terbaca, pola jalur sinkron lain:
        # pending berfragmen mengalir ke authorize sebagai tipe yang
        # pasti ditolak perangkat.
        onu_type = item.onu_type[:50] if item.onu_type else item.onu_type
        if onu_type and onu_type.endswith("-"):
            onu_type = None
        upserts[serial] = {
            "olt_id": olt.id, "pon_port_id": pon_port_id,
            "serial_number": serial, "onu_type": onu_type,
            "first_seen_at": now, "last_seen_at": now,
        }
        seen.append(serial)
    # Per 500 baris seperti INSERT massal adopsi inventaris:
    # scan raksasa tidak menabrak batas parameter Postgres
    # (65535) dalam satu statement.
    rows = list(upserts.values())
    for start in range(0, len(rows), 500):
        stmt = insert(UnconfiguredOnu).values(rows[start:start + 500])
        # DO UPDATE berpenjaga (putaran 231 E, pola _upsert_pon_ports
        # di atas): scan semenit yang melihat pending yang sama di
        # posisi dan tipe yang sama tidak lagi meng-UPDATE barisnya
        # hanya untuk menggeser last_seen_at (terukur produksi
        # 2026-12-09: 11.404 UPDATE, 5 baris, 0 persen HOT).
        # last_seen_at pending hanya dibaca tampilan, jadi
        # kesegaran sebatas SEEN_STAMP_MAX_AGE (ambang cap terlihat
        # yang sama dengan Onu.last_seen_at) tidak mengubah makna;
        # pending yang hilang dari scan tetap dihapus DELETE di
        # bawah, bukan dinilai dari cap ini.
        await db.execute(stmt.on_conflict_do_update(
            constraint="uq_unconfigured_olt_serial",
            set_={"pon_port_id": stmt.excluded.pon_port_id,
                  "onu_type": stmt.excluded.onu_type,
                  "last_seen_at": now},
            where=or_(
                UnconfiguredOnu.pon_port_id.is_distinct_from(
                    stmt.excluded.pon_port_id),
                UnconfiguredOnu.onu_type.is_distinct_from(
                    stmt.excluded.onu_type),
                stamp_stale_clause(
                    UnconfiguredOnu.last_seen_at, now,
                    SEEN_STAMP_MAX_AGE)),
        ))
    await db.execute(
        delete(UnconfiguredOnu).where(UnconfiguredOnu.olt_id == olt.id,
                                      UnconfiguredOnu.serial_number.not_in(seen))
    )
    # Anti-join: pending yang serialnya sudah terdaftar (mis. muncul lagi di scan
    # setelah restore-factory) dihapus dari pending walau masih terlihat di scan,
    # supaya Unconfigured tidak menawarkan authorize yang pasti ditolak.
    await db.execute(
        delete(UnconfiguredOnu).where(
            UnconfiguredOnu.olt_id == olt.id,
            # Tahan huruf: baris lama berhuruf campuran di kedua tabel
            # tidak boleh lolos anti-join hanya karena ejaannya beda.
            func.upper(UnconfiguredOnu.serial_number).in_(
                select(func.upper(Onu.serial_number)).where(
                    Onu.olt_id == olt.id, Onu.deleted_at.is_(None))),
        )
    )
    _mark_olt_ok(olt, now)
    return {"found": len(seen), "skipped_unknown_port": skipped}

def decrypt_backup_config(stored: str) -> str:
    """Kembalikan isi backup ke plaintext untuk restore.

    Baris baru tersimpan terenkripsi (awalan "enc:" + token Fernet dari
    encrypt_secret, kunci yang sama dengan kredensial OLT). Baris lama
    (plaintext tanpa awalan) dikembalikan apa adanya — fallback kompatibilitas
    yang disengaja, bukan tebak-tebakan: awalan "enc:" adalah penanda eksplisit,
    dan token yang rusak tetap gagal dekripsi (InvalidToken), tidak pernah
    dikembalikan sebagai plaintext. Jalur restore APA PUN yang membaca
    OltConfigBackup.config_text wajib lewat fungsi ini, bukan membaca kolom
    mentah. Saat ini belum ada endpoint restore yang membaca backup (backup
    hanya ditulis worker + scheduler); fungsi ini adalah kontrak restore-nya.
    """
    if stored.startswith("enc:"):
        return decrypt_secret(stored[4:].encode())
    return stored


async def backup_olt_config(
    db: AsyncSession, olt: Olt, driver: OltDriver, triggered_by: str
) -> dict:
    now = datetime.now(UTC)
    config = await driver.backup_config()
    data = config.encode()
    checksum = hashlib.sha256(data).hexdigest()
    # Konfigurasi tidak berubah sejak backup terakhir: kembalikan
    # backup lama tanpa baris duplikat baru (putaran 44 C-P7).
    # Hanya (id, checksum, size_bytes) yang dibaca dedupe ini:
    # entitas penuh ikut men-detoast config_text terenkripsi
    # (~4,5 MB per backup TGR produksi) pada tiap job backup
    # hanya untuk membandingkan checksum (putaran 141 E).
    latest = (await db.execute(
        select(OltConfigBackup.id, OltConfigBackup.checksum,
               OltConfigBackup.size_bytes)
        .where(OltConfigBackup.olt_id == olt.id)
        .order_by(OltConfigBackup.taken_at.desc(), OltConfigBackup.id.desc())
        .limit(1))).first()
    if latest is not None and latest.checksum == checksum:
        _mark_olt_ok(olt, now)
        return {"backup_id": latest.id, "size_bytes": latest.size_bytes,
                "unchanged": True}
    # Backup config OLT memuat kredensial perangkat (PPPoE/SNMP/ACS di dalam
    # running-config), jadi tidak boleh lagi tersimpan plaintext di DB:
    # enkripsi dengan kunci yang sama dengan kredensial OLT. checksum dan
    # size_bytes tetap mengacu PLAINTEXT (semantik lama untuk operator, dan
    # verifikasi integritas saat restore: sha256(decrypt) harus sama).
    backup = OltConfigBackup(
        olt_id=olt.id, config_text="enc:" + encrypt_secret(config).decode(),
        checksum=checksum,
        size_bytes=len(data), taken_at=now, triggered_by=triggered_by,
    )
    db.add(backup)
    await db.flush()
    _mark_olt_ok(olt, now)
    return {"backup_id": backup.id, "size_bytes": backup.size_bytes}


async def save_olt_config(db: AsyncSession, olt: Olt, driver: OltDriver,
                          job=None) -> dict:
    """Simpan running-config OLT ke startup-config (`write`), terjadwal per jam
    (keputusan pemilik 2026-12-01): perubahan dari jalur mana pun — termasuk
    aplikasi lain di luar Nexfiber — tidak hilang bila OLT reboot.

    Job GAGAL bila device tidak menjawab tanda selesai [OK] (driver
    save_config): save per jam yang diam-diam tidak menyimpan lebih berbahaya
    daripada job merah yang terlihat. Log aktivitas ditulis dan di-commit
    SEBELUM raise: _fail worker melakukan rollback lebih dulu, jadi log yang
    belum commit akan hilang persis pada kegagalan yang paling perlu dicatat
    (jebakan yang sama dengan penanda test_connection).
    """
    if not settings.allow_write_commands:
        raise ForbiddenError(
            "ALLOW_WRITE_COMMANDS=false: write commands to the OLT are disabled")
    result = await driver.save_config()

    async def _save_log():
        await log_activity(
            db, action="olt.save_config", entity_type="olt",
            entity_id=str(olt.id),
            success=result.success, olt_id=olt.id,
            raw_command=result.raw_command, raw_output=result.raw_output,
            after={"saved": result.success},
        )

    await _save_log()
    if not result.success:
        # Commit log ter-fencing token klaim bila dipanggil
        # sebagai job (287 C4, pola 269 C5): commit polos
        # zombie ikut mempersistensikan mutasi pending-nya.
        # Pemanggil non-job (job None) tetap commit biasa.
        if job is not None:
            await job_repo.fenced_log_commit(
                db, job.id, getattr(job, "started_at", None), _save_log)
        else:
            await db.commit()
        raise result_error(result, "'write' failed")
    _mark_olt_ok(olt, datetime.now(UTC))
    return {"saved": True}
