"""ZTE ZXA10 C300/C320 driver (PRD 4.3). MVP's only vendor implementation.

Command templates for authorize/modify/backup_config were built from real running-config
transcripts captured off a production ZTE C320 (gpon-onu interface blocks). Parsers for
list_unconfigured, show card, show processor, show version-running, and pon power
attenuation were VERIFIED against a real live device (OLT "SBI", C300, read-only CLI
session, 2026-10-24) -- confirmed and corrected multiple parser bugs found this way (card
rows with missing RealType, processor column order, version-running multi-row format).
CLI transport also fixed: netmiko device_type="generic_termserver" never logs in to ZXA10
(stuck at Username:/Password: prompt forever) -- switched to "zte_zxros"/"zte_zxros_telnet".
Delete/set_state/reboot/set_onu_vlan syntax comes from the production
sections of NEXFIBER-CLI-REFERENCE and the SmartOLT production driver,
and these paths run as production jobs against the live fleet; the
per-function notes below record the source of each sequence. Only
restore_factory remains unverified and answers 501.
fetch_inventory + optical (Rx ONU/OLT) sekarang TERVERIFIKASI terhadap OLT SBI
(read-only 2026-10-24) — lihat tests/test_olt_inventory_sync.py.
"""

import asyncio
from collections import deque
import inspect
import logging
import math
import re
import time
from contextlib import AsyncExitStack

from app.core.exceptions import DriverError, NotSupportedError, wrap_command_error
from app.core.serial import is_valid_serial, normalize_serial
from app.drivers import onu_report
from app.drivers import zte_onu_actions as za
from app.drivers.base import OltDriver
from app.drivers.errors import (
    WRITE_DONE_RE,
    ZTE_ERROR_PATTERNS,
    CommandValidationError,
    has_confirmation_prompt,
    is_absence_output,
    is_error_output,
    redact_secrets,
)
from app.drivers.transport.output import TRUNCATION_MARKER, cap_output
from app.drivers.transport.snmp import SnmpTransport
from app.drivers.transport.ssh import SshTransport
from app.drivers.transport.telnet import TelnetTransport
from app.drivers.types import (
    AuthorizeRequest,
    ConnectionCheck,
    DriverResult,
    InterfaceStatus,
    ModifyRequest,
    OltCard,
    OltHealth,
    OltInventory,
    OltProvisioning,
    OnuLiveDetail,
    OnuMetadataSample,
    OnuProvisioning,
    OnuReport,
    OnuSnapshot,
    OnuStatusSample,
    OpticalSample,
    PonPortInfo,
    TrafficProfile,
    UnconfiguredOnu,
)

# SNMP OIDs (standard GPON ifTable + ZTE enterprise MIB). Not vendor-secret; pulled from
# public ZTE MIB documentation. ifindex is pon_ports.ifindex, resolved by the caller.
OID_IF_OPER_STATUS = "1.3.6.1.2.1.2.2.1.8"  # ifOperStatus: 1=up, 2=down
OID_IF_DESCR = "1.3.6.1.2.1.2.2.1.2"  # ifDescr; di C320 produksi berisi deskripsi operator port
OID_IF_NAME = "1.3.6.1.2.1.31.1.1.1.1"  # ifName, e.g. "gpon_1/2/1" (terverifikasi WNG 2026-12-02)

# Kesehatan OLT (NEXFIBER-SNMP-OID.md, ditandai terverifikasi di sana).
OID_SYS_UPTIME = "1.3.6.1.2.1.1.3"  # sysUpTime, satuan 1/100 detik
OID_OLT_TEMPERATURE = "1.3.6.1.4.1.3902.1015.2.1.3.2"
OID_SYS_NAME = "1.3.6.1.2.1.1.5"  # sysName
OID_SYS_LOCATION = "1.3.6.1.2.1.1.6"  # sysLocation
# Nama interface uplink ZTE di ifDescr: gei_1/5/1 (GE), xgei_1/5/1 (10GE).
UPLINK_PREFIXES = ("gei_", "xgei_", "gei-", "xgei-")
# Nama port uplink yang sah: gei_<rack>/<slot>/<port> atau xgei_... (dipakai validasi push).
# Pemisah boleh "_" maupun "-" (firmware tertentu melaporkan ifDescr "gei-1/5/1");
# nama selalu dinormalisasi ke bentuk "_" sebelum dipakai di perintah / DB.
UPLINK_PORT_RE = re.compile(r"^(x?gei)[_-](\d+)/(\d+)/(\d+)$", re.I)


def normalize_uplink_name(port: str) -> str:
    """gei-1/5/1 -> gei_1/5/1 (dan xgei-... -> xgei_...); bentuk lain dibiarkan."""
    m = UPLINK_PORT_RE.match((port or "").strip())
    if m is None:
        return (port or "").strip().lower()
    return f"{m.group(1).lower()}_{m.group(2)}/{m.group(3)}/{m.group(4)}"


def validate_uplink_name(port: str) -> str:
    """Satu definisi nama port uplink untuk baca dan tulis.

    Bentuk sah hanya gei/xgei dengan pemisah _ atau - dan tiga angka,
    peka huruf besar kecil; hasil ternormalisasi ke bentuk _. Nama lain
    (deskripsi operator berawalan gei, gpon-olt_..., gei-foo) ditolak,
    bukan disimpan atau dikirim ke perintah interface.
    """
    m = UPLINK_PORT_RE.match((port or "").strip())
    if m is None:
        raise CommandValidationError(f"Nama port uplink tidak valid: {port!r}")
    return f"{m.group(1).lower()}_{m.group(2)}/{m.group(3)}/{m.group(4)}"
PORT_SPEEDS = ("10", "100", "1000", "10000")
DUPLEXES = ("full", "half")

# Optical power OIDs (ZTE enterprise MIB). TERVERIFIKASI di OLT SBI (read-only
# 2026-10-24) dengan silang CLI `show pon power onu-rx|olt-rx gpon-olt_1/6/1`:
#   - ONU Rx (downstream power at the ONU): table indexed by <pon_ifindex>.<onu_index>.1;
#     raw is signed 16-bit, dBm = (raw - 65536 if raw >= 32768 else raw) * 0.002 - 30.0.
#     This decode repeats identically in 3 independent branches of the source script.
#   - OLT Rx (upstream power as received at the OLT, i.e. this ONU's Tx as seen by the
#     OLT): table indexed by <pon_ifindex>.<onu_index>. The source script's own scaling
#     is inconsistent across branches (/100 vs /1000) and its own worked example fails
#     its own sanity-range check — kept anyway per explicit instruction, but the
#     "-60..10 dBm" range filter below rejects obviously-wrong readings like that example.
OID_ONU_RX_POWER = "1.3.6.1.4.1.3902.1082.500.20.2.2.2.1.10"
OID_OLT_RX_POWER = "1.3.6.1.4.1.3902.1082.500.1.2.4.2.1.2"

# ONU phase-state + PON ifindex layout.
#   - phase-state table indexed by <pon_ifindex>.<onu_index>.
#   - pon_ifindex = BASE + slot * SLOT_MUL + port * PORT_MUL (gpon-olt_1/1/1 -> 268501248).
#   - nilai enum: NEXFIBER-SNMP-OID.md "Nilai phase state ZTE" (0 logging, 1 los,
#     2 syncMib, 3 working, 4 dyingGasp, 5 authFailed, 6 offline). BUG NYATA (OLT SBI
#     C300, read-only, 2026-10-24): peta lama {2:los,4:online,5:dying_gasp,7:offline}
#     bergeser satu nilai, jadi SEMUA ONU working (SNMP=3) dibaca "unknown" dan ONU
#     DyingGasp (SNMP=4) dibaca "online". Dibuktikan silang dengan
#     `show gpon onu state gpon-olt_1/6/1`: 1/6/1:7 DyingGasp = SNMP 4, sisanya
#     working = SNMP 3.
#   - logging/syncMib/authFailed transisional -> "unknown".
OID_ONU_PHASE_STATE = "1.3.6.1.4.1.3902.1012.3.28.2.1.4"
# Metadata ONU (tabel 1012.3.28.1, terverifikasi NEXFIBER-SNMP-OID.md dan
# probe live WNG 2026-12-03: 248/248 baris untuk keempatnya). Index sama
# dengan phase state: <pon_ifindex>.<onu_id>.
OID_ONU_TYPE = "1.3.6.1.4.1.3902.1012.3.28.1.1.1"
OID_ONU_NAME = "1.3.6.1.4.1.3902.1012.3.28.1.1.2"
OID_ONU_DESCRIPTION = "1.3.6.1.4.1.3902.1012.3.28.1.1.3"
OID_ONU_SERIAL = "1.3.6.1.4.1.3902.1012.3.28.1.1.5"
# --- Provisioning per ONU lewat SNMP (profil kecepatan + VLAN service-port) ---------
# TERVERIFIKASI read-only di OLT WNG (C320, 246 ONU, 2026-10-25) dengan silang CLI
# `show running-config interface gpon-onu_1/2/1:2|:3`, `1/2/5:1`, `1/2/9:10`,
# `1/2/2:13`: nama profil, arah, dan nomor VLAN tiap service-port sama persis.
#
# Katalog profil perangkat (index = id profil internal, mis. 1879048203):
#   T-CONT (upload):  .26.1.1.2 nama, .26.1.1.5 maximum kbps
#   traffic (download): .26.2.1.2 nama, .26.2.1.3 sir, .26.2.1.4 pir kbps
# Pemakaian per ONU (index = <pon_ifindex>.<onu_id>.<n>):
#   .30.1.1.3 id profil T-CONT yang dipakai tcont <n>
#   .30.2.1.7 id profil traffic (downstream) yang dipakai gemport <n>
# VLAN service-port (index = <pon_ifindex>.<onu_id>.<service_port>.<vlan_raw>):
#   .50.13.3.1.1 nilainya = vlan_raw itu sendiri.
OID_TCONT_PROFILE_NAME = "1.3.6.1.4.1.3902.1012.3.26.1.1.2"
OID_TCONT_PROFILE_MAX_KBPS = "1.3.6.1.4.1.3902.1012.3.26.1.1.5"
OID_TRAFFIC_PROFILE_NAME = "1.3.6.1.4.1.3902.1012.3.26.2.1.2"
OID_TRAFFIC_PROFILE_PIR_KBPS = "1.3.6.1.4.1.3902.1012.3.26.2.1.4"
OID_ONU_TCONT_PROFILE_REF = "1.3.6.1.4.1.3902.1012.3.30.1.1.3"
OID_ONU_GEMPORT_DOWN_PROFILE_REF = "1.3.6.1.4.1.3902.1012.3.30.2.1.7"
OID_ONU_SERVICE_PORT_VLAN = "1.3.6.1.4.1.3902.1012.3.50.13.3.1.1"
# Jarak ONU (meter) — NEXFIBER-SNMP-OID.md, index skema 2 (tabel 1082.500.*).
OID_ONU_DISTANCE = "1.3.6.1.4.1.3902.1082.500.10.2.3.10.1.2"

# Satu-satunya nilai > 4095 yang dibalas tabel VLAN service-port WNG adalah 16484
# (= 0x4064, 185 ONU) dan CLI membuktikan service-port itu `vlan 100`: 12 bit bawah =
# nomor VLAN, bit atas = flag internal perangkat. Nomor di luar 1..4094 setelah masking
# DIBUANG, bukan ditebak.
VLAN_ID_MASK = 0xFFF

PON_IFINDEX_BASE = 268435456
PON_IFINDEX_SLOT_MUL = 65536
PON_IFINDEX_PORT_MUL = 256
PHASE_STATE_TO_STATUS = {1: "los", 3: "online", 4: "dying_gasp", 6: "offline"}

# `show gpon onu state` kolom "Phase State" (teks) -> enum onus.status. Dipakai
# fetch_inventory; peta teks dan peta SNMP di atas harus setuju (sama-sama device nyata).
PHASE_TEXT_TO_STATUS = {
    "working": "online",
    "dyinggasp": "dying_gasp",
    "los": "los",
    "offline": "offline",
    "logging": "unknown",
    "syncmib": "unknown",
    "authfailed": "unknown",
}

def decode_pon_ifindex(ifindex: int) -> tuple[int, int]:
    rest = ifindex - PON_IFINDEX_BASE
    return rest // PON_IFINDEX_SLOT_MUL, (rest % PON_IFINDEX_SLOT_MUL) // PON_IFINDEX_PORT_MUL

def encode_pon_ifindex(slot: int, port: int) -> int:
    """Kebalikan decode_pon_ifindex. Dipakai saat ifDescr SNMP kosong (C300 produksi):
    ifindex dihitung, bukan dibaca. Terverifikasi di OLT SBI — PON 1/6/1 -> 268828928 dan
    1/6/2 -> 268829184 sama dengan index yang dibalas walk phase-state.
    """
    return PON_IFINDEX_BASE + slot * PON_IFINDEX_SLOT_MUL + port * PON_IFINDEX_PORT_MUL

def phase_state_to_status(value: object) -> str:
    try:
        return PHASE_STATE_TO_STATUS.get(int(value), "unknown")
    except (TypeError, ValueError, OverflowError):
        return "unknown"

def _decode_onu_serial(value: object) -> str | None:
    """Serial ONU dari OID 28.1.1.5: 8 byte (4 huruf vendor ASCII + 4 byte hex).

    Contoh nyata WNG: byte 46 48 54 54 C1 9C 44 7C -> "FHTTC19C447C".
    Nilai yang tidak bisa didekode menjawab None (tidak terbaca), bukan
    tebakan, supaya pemanggil melewati verifikasi serial untuk baris itu.
    """
    if value is None:
        return None
    raw: bytes | None = None
    as_octets = getattr(value, "asOctets", None)
    if callable(as_octets):
        try:
            raw = bytes(as_octets())
        except Exception:
            raw = None
    if raw is None:
        try:
            raw = bytes(value)  # bytes/bytearray langsung
        except (TypeError, ValueError, OverflowError):
            text = str(value).strip()
            if text.lower().startswith("0x"):
                try:
                    raw = bytes.fromhex(text[2:])
                except ValueError:
                    return None
            else:
                # Jalur teks hanya sah bila bentuknya memang token serial:
                # teks bebas apa pun (representasi exception SNMP, angka
                # dari tipe yang salah) bukan serial dan harus menjawab
                # None (tidak terbaca), bukan serial karangan yang lalu
                # dibandingkan sinkron sebagai bukti identitas.
                cleaned = text.upper()
                return cleaned if is_valid_serial(cleaned) else None
    if len(raw) != 8:
        return None
    try:
        vendor = raw[:4].decode("ascii")
    except UnicodeDecodeError:
        return None
    if not vendor.isalpha():
        # Vendor GPON empat huruf; vendor digit tidak akan pernah cocok
        # dengan serial inventaris CLI dan sampelnya terlewat diam-diam.
        return None
    return vendor.upper() + raw[4:].hex().upper()


def _decode_onu_rx_dbm(value: object) -> float | None:
    """Rx ONU (dBm) dari raw tabel 1082.500; sentinel "tidak tersedia" -> None.

    BUG NYATA (OLT WNG, read-only 2026-10-25): ONU mati melaporkan raw 65535, yang
    setelah konversi signed 16-bit jadi -1 -> -30.02 dBm, lalu dibulatkan tampil
    sebagai angka Rx yang kelihatan sah. Semua 32 ONU phase 1 (los) dan 4 (dyingGasp)
    di WNG raw-nya TEPAT 65535; 214 ONU working raw-nya nilai nyata. Jadi sentinel
    ditolak SEBELUM konversi signed.

    Ambang bawah -40 (bukan -30): ada ONU working nyata di -30.46 dBm.
    """
    try:
        raw = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    # 2147483647 = sentinel SNMP umum, 65535 = "tidak ada sinyal" ONU ZTE, 0 = belum diukur.
    # -1 adalah bit yang sama dengan 65535 bila agen mengembalikan
    # nilai 16-bit itu sebagai Integer32 bertanda: tanpa penolakan ini
    # sentinel lolos sebagai -30,0 dBm yang kelihatan sah.
    if raw in {2147483647, 65535, 0, -1}:
        return None
    # Raw sah hanya gabungan rentang 16-bit bertanda dan tak
    # bertanda (-32768..65535). Di luar itu pengurangan 65536 di
    # bawah melipat nilai agen rusak menjadi bacaan masuk akal
    # (65536 -> -30,0 dBm, 70000 -> -21,07 dBm): tidak terbaca,
    # bukan pengukuran karangan (putaran 80).
    if not -32768 <= raw <= 65535:
        return None
    if raw >= 32768:
        raw -= 65536
    dbm = round(raw * 0.002 - 30.0, 2)
    # Rx GPON nyata selalu negatif (daya terima sesudah rugi splitter);
    # hasil >= 0 (mis. raw 15000 -> 0,0) adalah artefak "belum terukur",
    # bukan pengukuran: tampil sebagai celah, jangan sebagai lonjakan 0 dBm.
    return dbm if -40 <= dbm < 0 else None

def _decode_olt_rx_dbm(value: object) -> float | None:
    """Tabel 1082.500 melaporkan dBm * 1000 (nilai NEGATIF apa adanya).

    BUG NYATA (OLT SBI, read-only 2026-10-24): rumus lama `(10000 - raw//10)/100`
    mengubah raw -23768 menjadi +337.68 lalu ditolak batas -60..10 -> olt_rx SELALU NULL.
    Silang CLI `show pon power olt-rx gpon-olt_1/6/1`: 1/6/1:1 = -23.768 dBm, raw = -23768.

    Sentinel ditolak eksplisit: -80000 (= -80 dBm, "tidak ada sinyal") dan 0 (belum
    diukur) bukan pengukuran, jadi jangan ditampilkan sebagai angka.
    """
    try:
        raw = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if raw in {2147483647, -80000, 0}:
        return None
    dbm = round(raw / 1000, 2)
    # Sama seperti Rx ONU: daya terima nyata selalu negatif; >= 0 artefak.
    return dbm if -40 <= dbm < 0 else None

def decode_service_port_vlan(raw: object) -> int | None:
    """Nilai tabel VLAN service-port -> nomor VLAN 1..4094, atau None kalau tak masuk akal.

    Perangkat menambahkan flag di bit atas (16484 = 0x4064 -> VLAN 100, dibuktikan CLI).
    """
    # Raw negatif di-AND mask menjadi VLAN karangan (-100 & 0xFFF
    # = 3996) dan bool/float pecahan terpotong int() menjadi VLAN
    # sah: nilai semacam itu bukan nomor VLAN perangkat, melainkan
    # agen rusak, jadi tidak terbaca (putaran 80). Flag bit atas
    # positif (0x4000) tetap ditoleransi mask seperti sebelumnya.
    if isinstance(raw, bool) or (isinstance(raw, float)
                                 and not raw.is_integer()):
        return None
    try:
        parsed = int(raw)
    except (TypeError, ValueError, OverflowError):
        return None
    if parsed < 0:
        return None
    value = parsed & VLAN_ID_MASK
    return value if 1 <= value <= 4094 else None


def pick_profile(by_index: dict[str, str | None]) -> str | None:
    """Profil yang dipakai ONU = milik tcont/gemport bernomor TERKECIL.

    ONU multi-layanan punya tcont 1 (internet) + tcont 2 (VoIP/manajemen, mis.
    `SMARTOLT-VOIPMNG-10M`); paket pelanggan selalu yang pertama (dibuktikan CLI di
    1/2/1:3, 1/2/5:1, 1/2/9:10). Jangan gabung keduanya jadi satu nama karangan.

    Kunci terkecil yang nilainya None berarti baris referensinya ADA tetapi
    namanya tidak teresolusi katalog siklus ini (walk katalog parsial, atau
    profil baru dibuat di antara walk katalog dan walk referensi). Keadaan
    itu menjawab None (tidak terbaca) — TIDAK jatuh ke tcont berikutnya,
    karena tcont 2 adalah profil VoIP/manajemen dan melabelinya sebagai
    paket pelanggan adalah data karangan. Pemanggil membedakan None ini
    dari "tidak ada referensi" lewat keberadaan kunci di dict.
    """
    if not by_index:
        return None
    smallest = min(by_index, key=lambda k: _safe_int(k) if _safe_int(k) is not None else 1 << 30)
    return by_index[smallest] or None


def decode_optical_ifindex(ifindex: int) -> tuple[int, int]:
    """Skema index KEDUA (NEXFIBER-SNMP-OID "Index ZTE" nomor 2), dipakai tabel
    1082.500.*: ifIndex = (1<<28)|(rack<<24)|(shelf<<16)|(slot<<8)|port.

    BUG NYATA (OLT SBI, read-only 2026-10-24): fetch_optical memakai
    decode_pon_ifindex (skema 1012.3.28) pada index tabel 1082.500 sehingga PON 6/1
    terbaca slot=257/port=6 -> tidak ada ONU yang cocok, rx_power_dbm tetap NULL
    untuk semua 39 ONU. ifindex nyata 285279745 = PON 1/6/1.
    """
    return (ifindex >> 8) & 0xFF, ifindex & 0xFF

# Batas kewajaran posisi hasil decode index SNMP perangkat. Di luar batas
# ini baris dianggap rusak dan dilewati: tanpa penjaga ini, ifindex di bawah
# basis skema menghasilkan slot/port negatif yang lalu dibuatkan baris
# PonPort karangan oleh sinkron (slot -3 tidak pernah ada di perangkat).
MAX_SLOT, MAX_PORT, MAX_ONU_ID = 64, 64, 256


def _valid_position(slot: int, port: int, onu_id: int | None = None,
                    *, max_slot: int = MAX_SLOT) -> bool:
    """Posisi sah menurut batas slot model pemanggil.

    max_slot bawaan adalah batas kewajaran parser keluarga (64);
    driver per model meneruskan hook MAX_SLOT-nya (C300: 14, batas
    sasis terverifikasi pemilik) supaya baris perangkat ber-slot
    mustahil untuk model itu ditolak, bukan dibuatkan PonPort
    karangan. Pemanggil tanpa konteks model (parser iface tersimpan
    aplikasi sendiri) tetap memakai batas kewajaran.
    """
    if not (1 <= slot <= max_slot and 1 <= port <= MAX_PORT):
        return False
    return onu_id is None or 1 <= onu_id <= MAX_ONU_ID


def _position_key(slot: str, port: str, onu_id: str,
                  *, max_slot: int = MAX_SLOT) -> tuple[int, int, int] | None:
    """Token posisi mentah regex -> kunci posisi sah, atau None.

    Satu jalur untuk semua parser posisi: token digit raksasa atau
    non-ASCII dari keluaran perangkat rusak menjadi None (baris
    dilewati), bukan ValueError yang menggagalkan job sinkron yang
    sama setiap siklus (R6-1)."""
    s, p, o = _safe_int(slot), _safe_int(port), _safe_int(onu_id)
    if s is None or p is None or o is None \
            or not _valid_position(s, p, o, max_slot=max_slot):
        return None
    return (s, p, o)


def _serial_by_position(rows, max_slot: int = MAX_SLOT) -> dict[tuple[int, int, int], str]:
    """Baris walk OID serial -> {(slot, port, onu_id): serial}.

    Kunci memakai posisi ter-decode (skema 1012.3.28 yang sama
    dengan walk status/metadata) supaya sampel optik yang indexnya
    skema 1082 bisa dicocokkan per posisi. Nilai "" berarti posisi
    ada di walk tetapi serialnya tidak ter-decode atau ambigu
    (duplikat berbeda): tidak terverifikasi, bukan serial kosong
    perangkat. Posisi yang tidak muncul di walk tidak ada di peta;
    pemanggil membedakannya dari "" hanya untuk pelaporan, keduanya
    sama-sama tidak terverifikasi.
    """
    out: dict[tuple[int, int, int], str] = {}
    conflicted: set[tuple[int, int, int]] = set()
    for oid, value in rows:
        suffix = _oid_suffix_ints(oid, OID_ONU_SERIAL, 2)
        if suffix is None:
            continue
        slot, port = decode_pon_ifindex(suffix[0])
        if not _valid_position(slot, port, suffix[1], max_slot=max_slot):
            continue
        key = (slot, port, suffix[1])
        serial = _decode_onu_serial(value) or ""
        if key in out and out[key] != serial:
            conflicted.add(key)
        else:
            out[key] = serial
    for key in conflicted:
        out[key] = ""
    return out


# Batas kewajaran nilai ukur perangkat. Nilai di luar batas adalah
# sentinel/artefak agen rusak, bukan pengukuran: diteruskan sebagai None
# (tidak diketahui jujur). Tanpa penjaga ini nilai sentinel SNMP seperti
# 2147483647 lolos ke kolom Numeric(5,2)/Numeric(6,2) dan meledakkan
# transaksi sinkron (numeric field overflow), sehingga satu bacaan rusak
# menggagalkan seluruh job sinkron OLT itu.
MAX_TEMPERATURE_C = 150.0
MIN_TEMPERATURE_C = -40.0
MAX_VOLTAGE_V = 30.0
MAX_DISTANCE_M = 100_000  # jangkauan logis GPON 60 km; 100 km margin aman
MAX_PROFILE_KBPS = 10_000_000  # jauh di atas kapasitas GPON 2,5 Gbps
MAX_CARD_PORTS = 128  # kartu fisik terbesar berorde puluhan port


def _bounded_float(value: float | None, lo: float, hi: float) -> float | None:
    if value is None or not math.isfinite(value) or not lo <= value <= hi:
        return None
    return value


def _bounded_int(value: int | None, lo: int, hi: int) -> int | None:
    if value is None or not lo <= value <= hi:
        return None
    return value


def _safe_int(token: str | None) -> int | None:
    """int() yang tidak pernah meledak pada token perangkat aneh.

    str.isdigit() menerima digit Unicode non-desimal ('²') yang
    ditolak int(), dan token ribuan digit melewati batas konversi
    int Python. Token di luar ASCII atau lebih dari 10 digit bukan
    angka perangkat yang sah: None, baris dilewati parser.
    """
    if token is None or not token.isascii() or not token.isdigit() \
            or len(token) > 10:
        return None
    return int(token)


def _snmp_text(value: object) -> str:
    """Teks SNMP -> str yang aman disimpan dan dikirim balik ke CLI.

    str(OctetString) pysnmp mendekode byte sebagai latin-1, sehingga teks
    UTF-8 multibyte dari perangkat menjadi mojibake ("Ã©") yang lalu
    diadopsi sinkron sebagai nama pelanggan. Dekode UTF-8 dulu, jatuh ke
    latin-1 (perilaku lama) bila byte-nya bukan UTF-8 sah. Karakter
    kontrol (termasuk baris baru) diganti spasi: nama/deskripsi dari
    perangkat yang memuatnya akan ditolak validator CLI saat resync dan
    mengacaukan tampilan, padahal CLI perangkat sendiri tidak pernah
    menerima nilai semacam itu.
    """
    raw: bytes | None = None
    as_octets = getattr(value, "asOctets", None)
    if callable(as_octets):
        try:
            raw = bytes(as_octets())
        except Exception:
            raw = None
    if raw is None:
        text = "" if value is None else str(value)
    else:
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            text = raw.decode("latin-1")
    return "".join(" " if ord(c) < 32 or ord(c) == 127 else c for c in text).strip()


# Lebar kolom metadata ONU (models/onu.py): teks perangkat melebihi
# lebar kolomnya menggagalkan commit sinkron berulang. Nilai
# berlebih diperlakukan tidak terbaca (None), bukan dipotong diam-diam
# menjadi nama/deskripsi lain.
MAX_ONU_NAME_LEN = 100
MAX_ONU_DESCRIPTION_LEN = 512


def _bounded_text(value: str | None, max_len: int) -> str | None:
    if value is None or len(value) > max_len:
        return None
    return value


def _bounded_onu_type(value: str | None) -> str | None:
    """Nama tipe ONU yang sah disimpan: charset nama tipe dan
    lebar kolom katalog, sama seperti parser baseinfo."""
    if not value or not _BASEINFO_TYPE_RE.match(value) \
            or len(value) > MAX_ONU_TYPE_LEN:
        return None
    return value


def _oid_suffix_ints(oid: str, base_oid: str, count: int) -> tuple[int, ...] | None:
    """Suffix OID sesudah base sebagai tuple int, atau None bila bentuknya
    tidak persis `count` komponen numerik.

    Baris SNMP dengan suffix aneh (agen perangkat rusak, MIB berbeda) harus
    dilewati pemanggil, bukan menjatuhkan seluruh job sinkron dengan
    ValueError dari int() — satu baris rusak tidak boleh mematikan
    pembacaan 248 ONU lain, dan posisinya tidak boleh ditebak.
    """
    prefix = base_oid + "."
    if not oid.startswith(prefix):
        return None
    parts = oid[len(prefix):].split(".")
    # isascii wajib: str.isdigit() menerima digit Unicode non-desimal
    # (mis. "²") yang ditolak int() dengan ValueError — satu suffix
    # aneh lalu menjatuhkan seluruh job, persis yang fungsi ini ada
    # untuk mencegahnya.
    values = tuple(_safe_int(p) for p in parts)
    if len(parts) != count or any(v is None for v in values):
        return None
    return values


# Cache nama port uplink hasil probe `show card` per OLT (kunci host:port
# CLI). Isinya hanya NAMA port; status selalu dibaca live. TTL pendek
# supaya penggantian kartu tetap terlihat tanpa restart proses.
_UPLINK_NAMES_CACHE: dict[str, tuple[float, list[str]]] = {}
_UPLINK_NAMES_TTL_S = 600.0


def _uplink_cache_key(host: str, cli_port: int) -> str:
    return f"{host}:{cli_port}"


def _cached_uplink_names(host: str, cli_port: int) -> list[str]:
    hit = _UPLINK_NAMES_CACHE.get(_uplink_cache_key(host, cli_port))
    if hit is None:
        return []
    stored_at, names = hit
    if time.monotonic() - stored_at > _UPLINK_NAMES_TTL_S:
        return []
    return list(names)


class ZteGponBaseDriver(OltDriver):
    """Basis bersama keluarga ZTE ZXA10 GPON (C300, C320, dan model
    berikutnya): perintah CLI dan OID SNMP keluarga ini sama,
    perbedaan antar model dinyatakan sebagai atribut/hook kelas
    turunan (VERSION_COMMAND, IFDESCR_RELIABLE, MAX_SLOT) supaya
    model baru cukup menambah kelas turunan kecil, bukan menyalin
    driver. Kelas turunan per model: ZteC320Driver di berkas ini,
    ZteC300Driver di zte_c300.py."""

    vendor = "zte"
    MODEL_NAME = "C320"
    # Perintah versi yang diterima model ini. "show version" ditolak
    # sebagai ambiguous command di C300 (OLT SBI, 2026-10-24);
    # "show version-running" diterima kedua model.
    VERSION_COMMAND = "show version-running"
    # ifDescr SNMP terisi nama port di C320 produksi; di C300
    # produksi seluruhnya kosong sehingga nama uplink jatuh ke
    # probe kartu (fallback generik di fetch_interfaces).
    IFDESCR_RELIABLE = True
    # Batas slot parser posisi per model, diteruskan ke semua
    # parser keluaran perangkat (SNMP dan CLI). Basis memakai
    # batas kewajaran keluarga 64 karena batas sasis C320 belum
    # terverifikasi dari perangkat; C300 menimpanya dengan 14
    # (sasis sampai 14 slot, keputusan pemilik 2026-12-05).
    MAX_SLOT = 64
    model = MODEL_NAME
    port_range = (1, 16)
    capabilities = {"cli_rx", "snmp_rx", "tr069_profile"}

    def __init__(
        self,
        host: str,
        cli_username: str,
        cli_password: str,
        cli_protocol: str,
        cli_port: int,
        snmp_community: str,
        snmp_port: int,
        snmp_version: str = "2c",
        cli_enable_password: str | None = None,
        model: str | None = None,
    ) -> None:
        self._host = host
        # Model kanonis dari registry; kelas turunan per model sudah
        # membawa MODEL_NAME-nya, parameter ini hanya penegasan dari
        # factory dan tidak boleh bertentangan dengan kelasnya.
        self.model = model or self.MODEL_NAME
        self._cli_username = cli_username
        self._cli_password = cli_password
        self._cli_protocol = cli_protocol
        self._cli_port = cli_port
        self._cli_enable_password = cli_enable_password
        self._snmp = SnmpTransport(host, snmp_community, snmp_port, snmp_version)

    def _open_cli(self) -> SshTransport | TelnetTransport:
        # BUG NYATA (ketemu read-only via OLT SBI, 2026-10-24): device_type default
        # "generic_termserver(_telnet)" netmiko tidak tahu login-prompt ZXA10 — tidak
        # pernah mengirim username/password, session macet di "Username:"/"Password:".
        # netmiko punya device_type khusus untuk ZTE ZXROS; pakai itu.
        if self._cli_protocol == "ssh":
            return SshTransport(
                host=self._host, username=self._cli_username, password=self._cli_password,
                port=self._cli_port, secret=self._cli_enable_password,
                device_type="zte_zxros",
            )
        return TelnetTransport(
            host=self._host, username=self._cli_username, password=self._cli_password,
            port=self._cli_port, secret=self._cli_enable_password,
            device_type="zte_zxros_telnet",
        )

    async def _read(self, cli, command: str, read_timeout: float = 60) -> str:
        """Perintah baca-saja menunggu prompt (show), bukan jeda timing.

        send_command_timing berhenti sesudah jeda tanpa data: keluaran
        panjang yang jeda di tengah kembali terpotong tanpa tanda apa pun,
        dan pemanggil yang menghapus/menimpa data berdasarkan daftar itu
        (wipe pending unconfigured, katalog profil, kartu OLT) bertindak
        atas potongan seolah utuh. Pembacaan prompt yang gagal (prompt
        tidak ditemukan) menjawab galat jujur, jadi job gagal tanpa
        mengubah data. Transport/fake tanpa show jatuh ke send_command.
        """
        show = getattr(cli, "show", None)
        try:
            if show is None:
                result = await cli.send_command(command)
            else:
                params = inspect.signature(show).parameters
                if "read_timeout" in params or any(
                        p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
                    result = await show(command, read_timeout=read_timeout)
                else:
                    result = await show(command)
            # Normalisasi di titik baca juga: transport/fake yang
            # mengembalikan None/bytes/bukan teks tidak boleh
            # meneruskan bentuk itu ke parser (None lolos cek marker
            # lama lalu meledak di parser; bytes meledak di cek
            # marker itu sendiri sebagai TypeError yang tidak
            # tertangkap isolasi fase DriverError).
            result = cap_output(result)
            if TRUNCATION_MARKER in result:
                raise DriverError(
                    f"{command} keluarannya terpotong melebihi batas ukuran")
            return result
        except Exception as exc:
            # Timeout/putus di tengah baca menjadi DriverError di titik
            # ini juga (transport/fake yang belum membungkusnya), supaya
            # isolasi fase except DriverError benar-benar bekerja.
            raise wrap_command_error(exc) from exc

    def _result(self, command: str, output: str) -> DriverResult:
        # raw_command/raw_output masuk activity_logs dan job.result: nilai
        # rahasia (kunci WiFi, password) diredaksi di titik hasil dibuat,
        # bukan mengandalkan tiap pemanggil mengingatnya. Deteksi error
        # tetap memakai output asli sebelum redaksi.
        if is_error_output(output, ZTE_ERROR_PATTERNS):
            return DriverResult(success=False, raw_command=redact_secrets(command),
                                 raw_output=redact_secrets(output),
                                 message="OLT rejected command")
        return DriverResult(success=True, raw_command=redact_secrets(command),
                            raw_output=redact_secrets(output))

    async def _run_write(self, cli) -> tuple[str, str | None]:
        """Jalankan `write` (simpan running-config ke startup) dan TUNGGU selesai.

        Mengembalikan (output, jenis_gagal|None): None = tersimpan, "konfirmasi" =
        perangkat menunggu konfirmasi (dijawab "n", kebijakan yang sama dengan
        perintah lain), "ditolak" = output error perangkat, "tidak_selesai" =
        tanda selesai tidak muncul / sesi putus / timeout.

        Sukses HANYA bila output memuat tanda selesai perangkat
        "Writing configuration into flash....[OK]" (terbukti di OLT produksi
        2026-12-01: prompt kembali ~7 dtk sesudah `write`). Cara lama
        (send_command_timing lalu sesi ditutup) kembali pada "Collecting
        configuration into memory..." (~2 dtk) tanpa tanda selesai pernah
        terbaca, jadi keberhasilan simpan tidak pernah terkonfirmasi — dan
        firmware ini tidak menyediakan perintah baca startup-config untuk
        memeriksanya sesudahnya. Pembacaan di sini menunggu prompt kembali
        (transport.show), bukan jeda tetap.
        """
        show = getattr(cli, "show", None)
        try:
            if show is not None:
                # Kembali begitu tanda [OK] terlihat (atau prompt/
                # konfirmasi), bukan menunggu siklus deteksi prompt
                # netmiko sesudahnya: di bawah beban OLT selisihnya
                # bisa puluhan detik.
                if "expect_string" in inspect.signature(show).parameters:
                    out = await show("write", read_timeout=90,
                                     expect_string=WRITE_DONE_RE)
                else:
                    out = await show("write", read_timeout=90)
            else:
                out = await cli.send_command("write")
        except Exception:
            # Prompt konfirmasi membuat pembacaan menunggu prompt perangkat
            # sampai timeout; sesi yang putus di tengah write juga mendarat
            # di sini. Jawab "n" sebisanya supaya tidak ada perintah yang
            # menggantung menunggu jawaban.
            try:
                await cli.send_command("n")
            except Exception:
                pass
            return "", "tidak_selesai"
        if has_confirmation_prompt(out):
            try:
                out += "\n" + await cli.send_command("n")
            except Exception:
                pass
            return out, "konfirmasi"
        if is_error_output(out, ZTE_ERROR_PATTERNS):
            return out, "ditolak"
        if "[OK]" not in out:
            return out, "tidak_selesai"
        return out, None

    async def save_config(self) -> DriverResult:
        """Simpan running-config ke startup-config (`write` mode privileged).

        Dipakai job terjadwal per jam: sukses hanya bila perangkat menjawab
        tanda selesai [OK] (lihat _run_write) — tidak pernah dilaporkan
        tersimpan padahal belum.
        """
        async with self._open_cli() as cli:
            out, fail = await self._run_write(cli)
        messages = {
            "konfirmasi": "'write' menunggu konfirmasi; dibatalkan — "
                          "konfigurasi belum tersimpan ke startup",
            "ditolak": "'write' ditolak OLT — konfigurasi belum tersimpan ke startup",
            "tidak_selesai": "'write' tidak selesai ([OK] tidak muncul) — "
                             "konfigurasi belum tersimpan ke startup",
        }
        return DriverResult(success=fail is None, raw_command="write",
                            raw_output=redact_secrets(out),
                            message=messages.get(fail, ""),
                            # tidak_selesai = timeout/sesi putus: sesaat,
                            # layak dicoba lagi. konfirmasi/ditolak akan
                            # berulang persis sama pada percobaan berikutnya.
                            transient=fail == "tidak_selesai")

    async def _send_config(self, cli, commands: list[str], *, persist: bool = False,
                           absent_ok: frozenset[str] = frozenset(),
                           tolerated_ok: frozenset[str] = frozenset(),
                           ) -> DriverResult:
        """Kirim perintah config SATU PER SATU, berhenti pada error pertama.

        `persist=True` menambah langkah terakhir `write` SETELAH keluar dari mode
        config (persis urutan blok-blok NEXFIBER-CLI-REFERENCE yang berstatus
        produksi: `... exit / exit / write`). Sebelum perubahan ini driver TIDAK
        PERNAH mengirim `write`, jadi semua tulis konfigurasi hanya mengubah
        running-config dan hilang bila OLT reboot. Default False, tapi semua
        pemanggil tulis-konfigurasi (authorize/modify/delete/set_state/VLAN/
        profil/port/set_onu_vlan) kini memakai persist=True; hanya reboot yang
        tetap False karena bukan tulis konfigurasi. Langkah `write` menunggu
        tanda selesai perangkat [OK] lewat _run_write (terbukti di OLT produksi
        2026-12-01); bila `write` menunggu konfirmasi, ditolak, atau tidak
        selesai, hasilnya dilaporkan GAGAL dengan pesan "teraplikasi tapi belum
        tersimpan" — perintah yang sudah terkirim TIDAK di-rollback, dan retry
        akan mengirim ulang perintah yang idempotent.

        Alasan: `send_config_set` netmiko mengirim seluruh daftar lalu mengembalikan
        satu output gabungan — perintah yang ditolak di tengah tetap diikuti perintah
        berikutnya, dan `_result` hanya tahu "ada error di suatu tempat", bukan
        perintah mana yang gagal dan mana yang sudah teraplikasi. Dengan pengiriman
        per perintah, kegagalan menghentikan sisa daftar, dan `raw_command` hanya
        memuat perintah yang benar-benar dikirim (termasuk yang gagal), sehingga
        pemanggil tidak pernah mengira perintah yang belum dikirim sudah jalan.
        Batasan yang didokumentasikan, bukan disembunyikan: `send_command` di sini
        adalah `send_command_timing` netmiko (menunggu jeda, bukan prompt) — sama
        seperti perintah baca yang sudah dipakai driver ini — jadi deteksi error
        per perintah bergantung pada output yang kembali dalam jeda itu, bukan
        pada parsing prompt per perintah. Perintah yang sudah terkirim sebelum
        error tetap teraplikasi di perangkat (tidak ada rollback CLI); yang
        dicegah adalah eksekusi perintah-perintah SESUDAH error.
        "configure terminal"/"exit" di sini bukan sintaks baru: itu persis yang
        dilakukan `send_config_set` netmiko, hanya saja sekarang terlihat eksplisit.
        Prompt konfirmasi (y/n): TIDAK dijawab "y" diam-diam — perintah dijawab "n"
        untuk membatalkan, lalu dilaporkan gagal, supaya perintah yang menunggu
        konfirmasi tidak pernah dilaporkan sukses palsu.

        `absent_ok`: perintah penghapusan (`no ...`) yang kegagalan
        "target tidak ada"-nya berarti keadaan tujuan sudah tercapai
        (is_absence_output). Perintah itu dilewati dan urutan lanjut ke
        perintah berikutnya, supaya retry sesudah kegagalan parsial tidak
        berhenti selamanya pada penghapusan yang targetnya sudah terhapus
        percobaan sebelumnya. Error lain pada perintah yang sama (sintaks
        ditolak, konfirmasi) tetap menghentikan urutan seperti biasa.
        """
        if not commands:
            return DriverResult(success=True, raw_command="", raw_output="")
        # Jaring pengaman terakhir terhadap injeksi perintah: satu perintah
        # yang mengandung baris baru/karakter kontrol adalah beberapa
        # perintah di CLI perangkat. Builder wajib memvalidasi teks bebas
        # (validate_cli_text), tetapi transport tidak percaya builder:
        # perintah semacam itu tidak dikirim sama sekali.
        if any(any(ord(c) < 32 or ord(c) == 127 for c in cmd) for cmd in commands):
            return DriverResult(
                success=False, raw_command="", raw_output="",
                message="Perintah mengandung baris baru atau karakter kontrol; "
                        "tidak dikirim ke OLT")
        outputs: list[str] = []
        sent: list[str] = []
        skipped: list[str] = []

        def _skipped_note(sk: list[str]) -> str:
            if not sk:
                return ""
            return ("Catatan: perintah opsional dilewati karena tidak "
                    f"didukung ONT ini: {'; '.join(sk)}")

        def _done(success: bool, message: str = "", transient: bool = False) -> DriverResult:
            # Satu pintu hasil _send_config: perintah dan keluaran yang
            # disimpan/dikembalikan selalu teredaksi (perintah WiFi/PPPoE
            # memuat rahasia, dan keluaran perangkat menggemakan perintah
            # yang dikirim). Deteksi error/konfirmasi di bawah tetap
            # memakai keluaran asli sebelum redaksi.
            return DriverResult(
                success=success,
                raw_command=redact_secrets(" ; ".join(sent)),
                raw_output=redact_secrets("\n".join(outputs)),
                message=message, transient=transient)

        # Jalur prompt-based bila transport mendukungnya: perintah
        # kembali begitu prompt perangkat terlihat, bukan menunggu jeda
        # sunyi tetap sekitar 2 detik per perintah (urutan IP Manajemen
        # 24 perintah memakan lebih dari semenit sebelum ini). Transport
        # palsu di tes tanpa metode ini jatuh ke send_command timing.
        _send_prompt = getattr(cli, "send_command_prompt", None)

        async def _leave_config() -> str:
            try:
                out = await (_send_prompt("exit") if _send_prompt
                             else cli.send_command("exit"))
            except Exception:
                return ""
            outputs.append(out)
            return out

        async def _send(cmd: str) -> str:
            try:
                if _send_prompt:
                    return await _send_prompt(cmd)
                return await cli.send_command(cmd)
            except Exception as exc:
                raise wrap_command_error(exc) from exc

        first = await _send("configure terminal")
        outputs.append(first)
        if is_error_output(first, ZTE_ERROR_PATTERNS):
            sent.append("configure terminal")
            return _done(False, "OLT menolak masuk mode konfigurasi")
        prev_cmd = ""
        for cmd in commands:
            out = await _send(cmd)
            outputs.append(out)
            sent.append(cmd)
            # Pembacaan timing bisa membuat %Error perintah sebelumnya
            # mendarat di keluaran `exit` berikutnya (terbukti live
            # 2026-12-04: error security-mgmt telnet terbaca pada exit
            # sehingga toleransi perintah opsional tidak kena). Error
            # pada `exit` diatribusikan ke perintah bermakna terakhir.
            effective = prev_cmd if cmd == "exit" and prev_cmd else cmd
            if cmd != "exit":
                prev_cmd = cmd
            if has_confirmation_prompt(out):
                # Batalkan, jangan auto-"y": konfirmasi destruktif tidak boleh
                # dijawab oleh kode tanpa operator yang sedang menunggu.
                try:
                    outputs.append(await cli.send_command("n"))
                except Exception:
                    pass
                await _leave_config()
                return _done(
                    False,
                    f"Perintah '{redact_secrets(cmd)}' menunggu konfirmasi; "
                    "dibatalkan, tidak dilaporkan sukses")
            if is_error_output(out, ZTE_ERROR_PATTERNS):
                if effective in absent_ok and is_absence_output(out):
                    # Target penghapusan sudah tidak ada (mis. percobaan
                    # sebelumnya menghapusnya lalu gagal di langkah
                    # berikutnya): keadaan tujuan tercapai, lanjutkan
                    # urutan alih-alih menggagalkan retry selamanya.
                    continue
                if effective in tolerated_ok:
                    # Perintah opsional yang tidak didukung sebagian ONT
                    # (mis. security-mgmt ingress-type wan): lewati dan
                    # catat, inti operasi tetap dinilai dari perintah lain.
                    skipped.append(effective)
                    continue
                await _leave_config()
                return _done(
                    False,
                    f"OLT menolak perintah '{redact_secrets(effective)}'; perintah "
                    "setelahnya tidak dikirim")
        exit_out = await _leave_config()
        # Keluaran `exit` wajib diperiksa seperti perintah lain: pembacaan
        # timing bisa membuat %Error perintah terakhir mendarat terlambat
        # di keluaran exit, dan tanpa cek ini write [OK] sesudahnya
        # melaporkan sukses palsu untuk perintah yang ditolak perangkat.
        if is_error_output(exit_out, ZTE_ERROR_PATTERNS):
            # Atribusi ke perintah bermakna terakhir, bukan `exit` penutup
            # daftar (error telat perintah opsional tidak boleh gagal palsu).
            last_cmd = next(
                (c for c in reversed(commands) if c != "exit"),
                commands[-1] if commands else "configure terminal")
            if last_cmd in tolerated_ok:
                skipped.append(last_cmd)
            elif not (last_cmd in absent_ok and is_absence_output(exit_out)):
                return _done(
                    False,
                    f"OLT menolak perintah '{redact_secrets(last_cmd)}' "
                    "(error terbaca pada keluaran exit)")
        if has_confirmation_prompt(exit_out):
            return _done(
                False,
                "Keluaran exit menunggu konfirmasi; dibatalkan, "
                "tidak dilaporkan sukses")
        if not persist:
            return _done(True, _skipped_note(skipped))
        # Di luar mode config (privileged) — `write` di dalam mode config akan
        # ditolak perangkat. _run_write menunggu tanda selesai [OK]; prompt
        # konfirmasi TIDAK pernah dijawab "y" diam-diam (kebijakan yang sama
        # dengan perintah lain di atas).
        write_out, write_fail = await self._run_write(cli)
        outputs.append(write_out)
        sent.append("write")
        if write_fail is not None:
            detail = {
                "konfirmasi": "'write' menunggu konfirmasi; dibatalkan",
                "ditolak": "'write' ditolak OLT",
                "tidak_selesai": "'write' tidak selesai ([OK] tidak muncul)",
            }[write_fail]
            return _done(
                False,
                f"Perintah teraplikasi, tapi {detail} — "
                "konfigurasi BELUM tersimpan ke startup "
                "(hilang bila OLT reboot)",
                # write tidak selesai (timeout/sesi putus) bersifat
                # sesaat: job idempoten layak diulang supaya write
                # dicoba lagi, bukan ditutup permanen.
                transient=write_fail == "tidak_selesai")
        return _done(True, _skipped_note(skipped))

    async def _read_snmp_config(
            self, cli) -> tuple[str, str | None, str | None]:
        """Teks konfigurasi SNMP perangkat + community terbaca darinya.

        Satu pembaca untuk fetch dan ensure (putaran 59: ensure
        sebelumnya hanya mencoba dua perintah tanpa toleransi galat
        per perintah, jadi community yang fetch temukan lewat
        running-config penuh bisa terlewat lalu dibuatkan duplikat).
        Perintah dicoba berurutan; keluaran galat berarti perintah
        tidak dikenal di firmware itu dan perintah berikutnya
        dicoba, dan satu perintah timeout bukan bukti perintah
        berikutnya ikut gagal. Keluaran pertama yang memuat
        community langsung dipakai; keluaran layak pertama disimpan
        sebagai teks konfigurasi (sumber parse view) selagi perintah
        berikutnya tetap dicoba mencari community. Tanpa satu pun
        keluaran layak, galat CLI terakhir dilempar: sebab jujurnya
        kegagalan CLI, bukan "community tidak terbaca".
        """
        commands = (
            "show snmp config",
            "show running-config | include snmp-server community",
            "show running-config",
        )
        last_error: DriverError | None = None
        fallback_text: str | None = None
        for command in commands:
            try:
                output = await self._read(cli, command)
            except DriverError as exc:
                last_error = exc
                continue
            if is_error_output(output, ZTE_ERROR_PATTERNS):
                continue
            read_community, write_community = parse_snmp_communities(output)
            if read_community or write_community:
                return output, read_community, write_community
            # Teks konfigurasi untuk parse view: keluaran yang
            # memuat baris view menang atas keluaran layak pertama
            # (include community tidak memuat baris view).
            if fallback_text is None or (
                    "snmp-server view" in output.lower()
                    and "snmp-server view" not in fallback_text.lower()):
                fallback_text = output
        if fallback_text is None and last_error is not None:
            raise last_error
        return fallback_text or "", None, None

    async def fetch_snmp_communities(self) -> tuple[str | None, str | None]:
        """Community SNMP (baca, tulis) dari konfigurasi perangkat via CLI.

        Dipakai deteksi otomatis community pada formulir Tambah OLT:
        operator cukup membuktikan akses CLI (SSH/Telnet), community
        dibaca dari konfigurasi perangkat sendiri, bukan ditebak.
        Keduanya None berarti konfigurasi tidak memuat community
        yang terbaca.
        """
        async with self._open_cli() as cli:
            _config, read_community, write_community = (
                await self._read_snmp_config(cli))
        return read_community, write_community

    async def _verify_snmp_community(
            self, community: str, snmp_port: int,
            snmp_version: str) -> bool:
        """SNMP menjawab dengan community ini DAN view-nya mencakup ZTE.

        sysDescr saja (MIB-2) membuktikan community sah, tetapi view
        sempit yang hanya mencakup MIB-2 lolos uji itu padahal semua
        walk ZTE 3902 aplikasi akan kosong. Walk nama papan
        (3902.1015.2.1.1.3.1.4, tabel papan yang selalu ada pada OLT
        berjalan) harus ikut menjawab: view MIB-2-saja menghasilkan
        walk kosong di sini dan verifikasi gagal jujur. Ini uji baca
        saja; community tulis yang lolos uji ini terbukti sah dan
        view-nya mencakup subtree ZTE, tetapi izin SET-nya tidak
        dibuktikan tanpa menulis ke perangkat (tidak dilakukan).
        """
        transport = SnmpTransport(
            self._host, community, snmp_port, snmp_version)
        try:
            descr_rows, board_rows = await asyncio.gather(
                transport.bulkwalk(OID_SYS_DESCR),
                transport.bulkwalk(OID_BOARD_NAME),
            )
        except Exception:
            return False
        return bool(descr_rows) and bool(board_rows)

    async def ensure_snmp_communities(
            self, snmp_port: int = 161,
            snmp_version: str = "2c") -> tuple[str | None, str | None, bool, bool, bool | None]:
        """Community SNMP perangkat: baca yang ada, buat bila belum ada.

        Mengembalikan (baca, tulis, dibuat, terverifikasi,
        tulis_terverifikasi). Bila
        konfigurasi belum memuat community, community acak dibuat
        lewat CLI (view 1.3 dipakai ulang bila sudah ada, dibuat
        bila belum), disimpan ke startup lewat write, lalu dibaca
        ulang. Community hasil baca ulang dinilai dari daftar penuh
        perangkat: community baru yang terdaftar dipakai apa adanya
        walau community lain mendahuluinya di daftar. Kegagalan
        parsial (perintah teraplikasi tetapi write gagal) terdeteksi
        dari baca ulang dan write dicoba sekali lagi dalam sesi
        yang sama, bukan dilaporkan gagal lalu probe berikutnya
        mengembalikan community yang hilang saat OLT reboot.
        `terverifikasi` adalah hasil uji SNMP sungguhan pada kedua
        jalur (ada maupun baru dibuat): sysDescr menjawab dan view
        mencakup subtree ZTE (walk nama papan). False berarti
        community tertulis di konfigurasi tetapi SNMP belum
        menjawab atau view-nya tidak mencakup ZTE (mis. ACL SNMP
        perangkat atau view MIB-2 saja), bukan kegagalan pembuatan.
        `tulis_terverifikasi` adalah uji baca yang sama dengan
        community tulis: True membuktikan community tulis sah dan
        view-nya mencakup ZTE; izin SET tidak dibuktikan (tidak ada
        penulisan uji ke perangkat). None berarti tidak ada
        community tulis terpisah. Galat CLI dilempar sebagai
        DriverError supaya pemanggil menjawab jujur.
        """
        async with self._open_cli() as cli:
            config, read_community, write_community = (
                await self._read_snmp_config(cli))
            if read_community:
                created = False
            else:
                created = True
                view = parse_snmp_view(config)
                new_read = _generate_community()
                new_write = _generate_community()
                while new_write == new_read:
                    new_write = _generate_community()
                commands = build_snmp_community_commands(
                    new_read, new_write, view)
                applied = await self._send_config(cli, commands, persist=True)
                reread, confirmed_read, confirmed_write = (
                    await self._read_snmp_config(cli))
                read_list, write_list = parse_snmp_community_lists(reread)
                if new_read in read_list:
                    read_community = new_read
                    write_community = (new_write if new_write in write_list
                                       else confirmed_write)
                elif read_list:
                    # Community lain terbaca sesudah pembuatan (mis.
                    # terbaca hanya lewat running-config penuh):
                    # community perangkat yang nyata dipakai, bukan
                    # gagal palsu.
                    read_community, write_community = (
                        confirmed_read, confirmed_write)
                else:
                    raise DriverError(
                        applied.message
                        or "Community SNMP tidak terbaca sesudah dibuat; "
                           "periksa konfigurasi SNMP perangkat")
                if not applied.success:
                    # Perintah teraplikasi (baca ulang membuktikannya)
                    # tetapi langkah write gagal: simpan sekali lagi
                    # sebelum mengaku berhasil.
                    _write_out, write_fail = await self._run_write(cli)
                    if write_fail is not None:
                        raise DriverError(
                            "Community SNMP teraplikasi di running-config "
                            "tetapi belum tersimpan ke startup; coba lagi "
                            "atau simpan konfigurasi perangkat manual")
        # Community yang sudah ada bisa lebih dari satu: yang
        # pertama terbaca belum tentu yang view-nya mencakup ZTE
        # (community lama berview sempit mendahului yang benar).
        # Uji kandidat berurutan dan pakai yang pertama terbukti
        # menjawab; tidak ada yang terbukti berarti kandidat
        # pertama dikembalikan dengan verified False apa adanya,
        # sama seperti sebelumnya. Community rw sah sebagai
        # kandidat baca juga. Batas 4 kandidat per arah menjaga
        # waktu probe tetap wajar pada konfigurasi berisi banyak
        # community warisan.
        if created:
            read_candidates = [read_community]
            write_candidates = [write_community] if write_community else []
        else:
            read_list, write_list = parse_snmp_community_lists(config)
            read_candidates = (read_list
                               + [w for w in write_list
                                  if w not in read_list])[:4]
            write_candidates = write_list[:4]
            if not read_candidates:
                read_candidates = [read_community]
        verified = False
        for candidate in read_candidates:
            if await self._verify_snmp_community(
                    candidate, snmp_port, snmp_version):
                read_community = candidate
                verified = True
                break
        if write_candidates and write_candidates != [read_community]:
            verified_rw = False
            write_community = write_candidates[0]
            for candidate in write_candidates:
                if candidate == read_community:
                    write_community = candidate
                    verified_rw = verified
                    break
                if await self._verify_snmp_community(
                        candidate, snmp_port, snmp_version):
                    write_community = candidate
                    verified_rw = True
                    break
        elif write_candidates:
            write_community = write_candidates[0]
            verified_rw = verified
        else:
            write_community = None
            verified_rw = None
        return read_community, write_community, created, verified, verified_rw

    async def test_connection(self) -> ConnectionCheck:
        """CLI dan SNMP diuji sendiri-sendiri, dua boolean dari dua percobaan nyata.

        DECISIONS "Audit fitur SmartOLT": JANGAN tentukan status SNMP dari teks pesan CLI
        (atau sebaliknya) — bug nyata SmartOLT. Satu protokol gagal tidak membatalkan
        yang lain, jadi tiap percobaan punya try/except sendiri.
        """
        command = self.VERSION_COMMAND
        cli_ok, cli_message, raw_output = False, "", ""
        try:
            async with self._open_cli() as cli:
                raw_output = await self._read(cli, command)
        except Exception as exc:
            # Pesan galat domain (DriverError/AppError) memang untuk
            # operator; galat tak terduga hanya menyebut nama tipenya
            # supaya detail internal/kredensial dari str(exc) mentah
            # tidak masuk hasil job dan last_error OLT.
            detail = str(exc) if isinstance(exc, DriverError) \
                else type(exc).__name__
            cli_message = f"CLI gagal: {detail}"
        else:
            if is_error_output(raw_output, ZTE_ERROR_PATTERNS):
                cli_message = "CLI menolak perintah"
            else:
                cli_ok, cli_message = True, "CLI menjawab"

        snmp_ok, snmp_message = False, ""
        try:
            rows = await self._snmp.bulkwalk(OID_SYS_UPTIME)
        except Exception as exc:
            detail = str(exc) if isinstance(exc, DriverError) \
                else type(exc).__name__
            snmp_message = f"SNMP gagal: {detail}"
        else:
            if not rows:
                snmp_message = "SNMP tidak mengembalikan data"
            else:
                # sysUpTime (MIB-2) saja tidak cukup: view community
                # sempit yang hanya mencakup MIB-2 lolos uji itu
                # padahal semua walk ZTE aplikasi kosong, dan job
                # ini akan menandai OLT online sehat. Walk nama
                # papan ZTE wajib ikut menjawab, standar yang sama
                # dengan verifikasi community probe.
                try:
                    board_rows = await self._snmp.bulkwalk(OID_BOARD_NAME)
                except Exception as exc:
                    detail = str(exc) if isinstance(exc, DriverError) \
                        else type(exc).__name__
                    snmp_message = (
                        "SNMP menjawab MIB-2 tetapi subtree ZTE "
                        f"gagal diperiksa: {detail}")
                else:
                    if board_rows:
                        snmp_ok, snmp_message = True, "SNMP menjawab"
                    else:
                        snmp_message = (
                            "SNMP menjawab MIB-2 tetapi subtree ZTE "
                            "kosong; periksa view community")

        # raw_output masuk job.result: redaksi seperti semua pintu keluar
        # driver lain, walau `show version-running` lazimnya bersih.
        return ConnectionCheck(cli_ok=cli_ok, snmp_ok=snmp_ok, cli_message=cli_message,
                               snmp_message=snmp_message, raw_command=command,
                               raw_output=redact_secrets(raw_output))

    async def fetch_health(self) -> OltHealth:
        """`show card` + `show processor` + `show version-running` (semua terverifikasi di
        NEXFIBER-CLI-REFERENCE), suhu dan uptime lewat SNMP. Satu koneksi CLI untuk ketiga
        perintah — ini yang dibagi dengan optical di job sync_olt_metrics.
        """
        # Tiga perintah CLI diisolasi per perintah: satu perintah yang
        # gagal tidak boleh membatalkan dua perintah lain dan seluruh
        # pembacaan SNMP sesudahnya. cli_read hanya True bila ketiganya
        # terbaca DAN ter-parse menghasilkan nilai, supaya cap
        # health_cli_at tidak maju untuk kelompok field yang basi.
        cards_out = processor_out = version_out = ""
        cli_ok = True
        try:
            async with self._open_cli() as cli:
                for command in ("show card", "show processor", self.VERSION_COMMAND):
                    try:
                        out = await self._read(cli, command)
                        _raise_on_cli_error(command, out)
                    except DriverError:
                        cli_ok = False
                        continue
                    if command == "show card":
                        cards_out = out
                    elif command == "show processor":
                        processor_out = out
                    else:
                        version_out = out
        except DriverError:
            # Kegagalan membuka sesi (connect ditolak, login gagal) sama
            # perlakuannya dengan satu perintah gagal: kelompok CLI
            # ditandai tidak terbaca dan pembacaan SNMP tetap jalan,
            # bukan membatalkan seluruh kesehatan.
            cli_ok = False
        parsed_cards = _parse_cards(cards_out, max_slot=self.MAX_SLOT)
        # show card gagal/kosong: kartu kerangka dari show processor
        # saja tidak boleh menimpa data kartu baik di DB. Beban
        # CPU/RAM kartu kontrol tetap diambil dari processor.
        cards = _merge_card_load(
            parsed_cards,
            _parse_processor(processor_out, max_slot=self.MAX_SLOT)) \
            if parsed_cards else []
        software_version = _parse_software_version(version_out)
        cli_read = cli_ok and bool(cards) and software_version is not None
        # CPU kartu kontrol: SENGAJA tidak diubah ke "kartu kontrol" berdasarkan tebakan
        # nama tipe (SCXN/dll) — tidak ada transkrip `show card` terverifikasi yang
        # membedakan kartu kontrol dari kartu layanan di repo ini, jadi menebak tipe
        # bisa menampilkan CPU kartu yang salah. "Kartu pertama ber-CPU" tetap dipakai
        # sampai ada transkrip yang membuktikan penandanya.
        main = next((c for c in cards if c.cpu_pct is not None), None)
        if main is None:
            load = _parse_processor(processor_out, max_slot=self.MAX_SLOT)
            main_cpu, main_ram = next(
                ((cpu, ram) for _slot, (cpu, ram) in sorted(load.items())
                 if cpu is not None), (None, None))
        else:
            main_cpu, main_ram = main.cpu_pct, main.ram_pct
        temperature_c = await self._snmp_temperature_c()
        uptime_seconds = await self._snmp_uptime_seconds()
        uplink_ports = await self._list_uplink_ports()
        sys_name = await self._snmp_first_str(OID_SYS_NAME)
        sys_location = await self._snmp_first_str(OID_SYS_LOCATION)
        return OltHealth(
            cpu_pct=main_cpu,
            ram_pct=main_ram,
            temperature_c=temperature_c,
            uptime_seconds=uptime_seconds,
            software_version=software_version,
            cards=cards,
            uplink_ports=uplink_ports,
            sys_name=sys_name,
            sys_location=sys_location,
            # Cap per sumber hanya maju bila kelompok field sumber itu
            # benar-benar terbaca: CLI menuntut ketiga perintah ter-parse,
            # SNMP menuntut dua metrik numeriknya (suhu dan uptime).
            # sysName/sysLocation/uplink tetap ditulis bila kembali,
            # tetapi tidak memajukan cap SNMP sendirian.
            cli_read=cli_read,
            snmp_read=temperature_c is not None and uptime_seconds is not None,
        )

    async def _list_uplink_ports(self) -> list[str]:
        """Nama port uplink dari ifDescr (SNMP), bukan parsing CLI: tabel yang sama sudah
        dipakai list_pon_ports, dan nama interface uplink ZTE berawalan gei/xgei.
        """
        try:
            rows = await self._snmp.bulkwalk(OID_IF_DESCR)
        except Exception:
            return []
        # Normalisasi "-" -> "_" supaya daftar uplink yang tersimpan selalu cocok
        # dengan bentuk yang dikirim UI / dipakai perintah (validasi set_port_config
        # membandingkan bentuk ternormalisasi).
        names = set()
        for _oid, v in rows:
            try:
                names.add(validate_uplink_name(_snmp_text(v)))
            except CommandValidationError:
                continue
        return sorted(names)

    async def _snmp_first_str(self, oid: str) -> str | None:
        """Nilai pertama satu OID skalar sebagai teks (sysName/sysLocation).

        Best-effort sama seperti _snmp_first_float: OID tidak dijawab != job gagal.
        """
        try:
            rows = await self._snmp.bulkwalk(oid)
        except Exception:
            return None
        # Potong ke lebar kolom sys_name/sys_location (255) di sumber:
        # teks agen rusak yang lebih panjang menggagalkan commit health.
        value = _snmp_text(rows[0][1])[:255] if rows else ""
        return value or None

    async def _snmp_first_float(self, oid: str) -> float | None:
        try:
            rows = await self._snmp.bulkwalk(oid)
        except Exception:
            return None  # kesehatan bersifat best-effort: OID tak ada != job gagal
        try:
            value = float(str(rows[0][1])) if rows else None
        except ValueError:
            return None
        # float("nan")/float("inf") lolos dari float(): NaN yang tersimpan
        # ke kolom Numeric tampil sebagai angka rusak dan int(nan) pada
        # uptime meledak. Non-finite = tidak terbaca.
        return value if value is not None and math.isfinite(value) else None

    async def _snmp_temperature_c(self) -> float | None:
        return _bounded_float(
            await self._snmp_first_float(OID_OLT_TEMPERATURE),
            MIN_TEMPERATURE_C, MAX_TEMPERATURE_C)

    async def _snmp_uptime_seconds(self) -> int | None:
        ticks = await self._snmp_first_float(OID_SYS_UPTIME)
        # TimeTicks SNMP adalah uint32: nilai di atas 2^32-1 berasal
        # dari agen rusak, bukan uptime sah; tanpa batas ini float
        # raksasa meledakkan kolom BigInteger saat commit health.
        if ticks is None or ticks < 0 or ticks > 4_294_967_295:
            return None
        return int(ticks // 100)  # TimeTicks = 1/100 detik

    async def set_vlan_ports(self, vlan_id: int, ports: dict[str, str],
                             removed_ports: tuple[str, ...] = ()) -> DriverResult:
        """Tagged/untagged VLAN di port uplink (NEXFIBER-CLI-REFERENCE "Ubah — VLAN dan
        uplink", status produksi). `ports` = {nama_port: "tagged"|"untagged"}.

        `removed_ports` = port yang VLAN ini dicabut darinya (`no switchport vlan
        <vlan>`, referensi yang sama). Pencabutan per port: penolakan 60591 (VLAN
        masih PVID port itu) diulangi untuk port itu saja sesudah `no switchport
        default vlan` melepas PVID-nya; port lain tidak ikut kehilangan PVID
        VLAN lain. Port yang ternyata sudah tidak memuat VLAN ini (absent_ok)
        adalah keadaan tujuan yang tercapai, bukan kegagalan.
        """
        za.validate_vlan(vlan_id)
        ports = {validate_uplink_name(name): mode for name, mode in ports.items()}
        removed_ports = tuple(validate_uplink_name(name) for name in removed_ports)
        for port_name in removed_ports:
            if port_name in ports:
                raise CommandValidationError(
                    f"Port {port_name} disebut dipasang dan dicabut sekaligus")
        for mode in ports.values():
            if mode not in ("tagged", "untagged"):
                # Mode tak dikenal tidak boleh diam-diam menjadi tagged:
                # payload job lama/rusak harus gagal jujur sebelum perintah
                # apa pun terkirim.
                raise CommandValidationError(f"Mode port VLAN tidak valid: {mode!r}")
        if not ports and not removed_ports:
            return DriverResult(success=True, raw_command="", raw_output="",
                                message="Tidak ada port uplink yang dipilih")
        removal = f"no switchport vlan {vlan_id}"
        async with self._open_cli() as cli:
            # Keadaan port saat ini menentukan perintah mode dan PVID:
            # untagged harus menetapkan PVID (switchport default vlan)
            # supaya frame tanpa tag terklasifikasi ke VLAN pilihan, dan
            # mode trunk hanya dikirim bila port masih access (memaksa
            # trunk pada port hybrid mengubah semantik VLAN untagged
            # lain). Keadaan tidak terbaca untuk port tagged = gagal
            # jujur sebelum perintah apa pun, bukan menebak mode.
            commands: list[str] = []
            for port_name, mode in sorted(ports.items()):
                state_out = await cli.show(
                    f"show running-config interface {port_name}", read_timeout=60)
                _raise_on_cli_error(f"show running-config interface {port_name}", state_out)
                state = parse_uplink_config(state_out).get(port_name, {})
                current_mode = (state.get("mode") or "").lower() or None
                commands.append(f"interface {port_name}")
                if mode == "untagged":
                    # Kode 60584: `untag` ditolak selama port masih trunk, hybrid dulu.
                    commands += ["switchport mode hybrid",
                                 f"switchport vlan {vlan_id} untag"]
                    if state.get("pvid") != vlan_id:
                        commands.append(f"switchport default vlan {vlan_id}")
                else:
                    if current_mode == "access":
                        commands.append("switchport mode trunk")
                    elif current_mode is None:
                        return DriverResult(
                            success=False, raw_command="",
                            raw_output=redact_secrets(state_out),
                            message=(f"Mode port {port_name} tidak terbaca dari "
                                     f"perangkat; perintah tidak dikirim"))
                    commands.append(f"switchport vlan {vlan_id} tag")
                commands.append("exit")
            results: list[DriverResult] = []

            def combined(success: bool, message: str = "",
                         transient: bool = False) -> DriverResult:
                return DriverResult(
                    success=success,
                    raw_command=" ; ".join(r.raw_command for r in results if r.raw_command),
                    raw_output=redact_secrets(
                        "\n".join(r.raw_output for r in results if r.raw_output)),
                    message=message, transient=transient)

            if commands:
                applied = await self._send_config(cli, commands, persist=False)
                results.append(applied)
                if not applied.success:
                    return combined(False, applied.message, applied.transient)
            for port_name in sorted(removed_ports):
                removed = await self._send_config(
                    cli, [f"interface {port_name}", removal, "exit"],
                    persist=False, absent_ok=frozenset({removal}))
                results.append(removed)
                if not removed.success and "60591" in removed.raw_output:
                    # VLAN ini masih PVID di port tersebut: lepas PVID dulu,
                    # lalu cabut keanggotaannya. Hanya port ini yang disentuh.
                    removed = await self._send_config(
                        cli, [f"interface {port_name}", "no switchport default vlan",
                              removal, "exit"],
                        persist=False,
                        absent_ok=frozenset({"no switchport default vlan", removal}))
                    results.append(removed)
                if not removed.success:
                    return combined(False, removed.message, removed.transient)
            # Satu `write` di akhir untuk seluruh perubahan (pola persist
            # _send_config): sukses hanya bila perangkat menjawab [OK].
            write_out, write_fail = await self._run_write(cli)
            results.append(DriverResult(success=write_fail is None, raw_command="write",
                                        raw_output=redact_secrets(write_out)))
            if write_fail is not None:
                detail = {
                    "konfirmasi": "'write' menunggu konfirmasi; dibatalkan",
                    "ditolak": "'write' ditolak OLT",
                    "tidak_selesai": "'write' tidak selesai ([OK] tidak muncul)",
                }[write_fail]
                return combined(
                    False,
                    f"Perintah teraplikasi, tapi {detail} — "
                    "konfigurasi BELUM tersimpan ke startup "
                    "(hilang bila OLT reboot)",
                    transient=write_fail == "tidak_selesai")
            return combined(True)

    async def fetch_interfaces(self) -> list[InterfaceStatus]:
        """Status live port uplink lewat `show interface port-status <nama>`.

        BUG NYATA (OLT SBI, 2026-10-24): `show interface port-status` TIDAK punya bentuk
        massal — tanpa nama port dijawab "Incomplete command", dan `all` / `xgei_1/19` /
        rentang `1-4` ditolak; hanya `1-2` (sub-rentang yang benar-benar ada) diterima.
        Jadi satu command per port, tidak bisa satu command untuk semua.

        Nama port juga tidak bisa diandalkan dari ifDescr: di perangkat itu seluruh
        ifDescr kosong, jadi `_list_uplink_ports()` (SNMP) dipakai kalau terisi, dan kalau
        kosong nama port ditebak dari `show card` lalu divalidasi ke perangkat — port yang
        dijawab error (mis. xgei_1/19/3 walau kartu melaporkan 4 port) otomatis hilang
        karena baris statusnya tidak pernah ada di output.

        Nama hasil probe di-cache per OLT (TTL 10 menit): nama port hanya
        berubah bila kartu diganti, sedangkan statusnya tetap dibaca live
        tiap panggilan. Tanpa cache, probe semua kartu memakan ~28 detik
        di WNG (terukur 2026-12-03) sehingga tab Uplink lama di skeleton.
        Cache yang menghasilkan nol baris status dibuang dan diprobe ulang
        sekali, supaya kartu yang diganti tidak menyembunyikan port baru.
        """
        names = await self._list_uplink_ports()
        from_cache = False
        if not names:
            names = _cached_uplink_names(self._host, self._cli_port)
            from_cache = bool(names)
        async with self._open_cli() as cli:
            if names:
                output = "\n".join([
                    await self._port_status(cli, n) for n in names
                ])
                rows = _parse_port_status(output)
                if rows:
                    return rows
                # Nama dari SNMP pun bisa tidak menghasilkan baris
                # (ifDescr tidak diterima perangkat, bentuk
                # port-status berubah): daftar kosong bukan jawaban
                # sah, jatuh ke probe kartu seperti jalur cache basi
                # (temuan putaran 56).
                if from_cache:
                    _UPLINK_NAMES_CACHE.pop(_uplink_cache_key(self._host, self._cli_port), None)
            rows = await self._probe_uplink_ports(cli)
            if rows:
                _UPLINK_NAMES_CACHE[_uplink_cache_key(self._host, self._cli_port)] = (
                    time.monotonic(), sorted({r.name for r in rows}),
                )
            return rows

    async def _port_status(self, cli, name: str) -> str:
        """Satu `show interface port-status <nama>`, dibaca menunggu prompt.

        `send_command` transport adalah send_command_timing netmiko: ia
        menunggu jeda tetap sesudah keluaran berhenti, terukur 2,2 detik
        per port di WNG (2026-12-03) sehingga 4 port memakan ~9 detik di
        atas ~3,5 detik connect dan tab Uplink lama di skeleton. Bentuk
        prompt-based (`show`, pola yang sama dengan `write` di _run_write)
        kembali begitu prompt perangkat muncul, terukur 0,5 detik dengan
        keluaran identik. Keluaran port-status hanya beberapa baris
        sehingga tidak ada paging yang bisa menggantung pembacaan prompt.
        Bila pembacaan prompt gagal (prompt tidak dikenali), jatuh ke
        bentuk timing yang lama. Kegagalan prompt meracuni sesi
        transport, jadi bentuk timing di sesi yang sama pasti gagal
        "sesi tidak bisa dipakai lagi": fallback timing membuka sesi
        baru khusus perintah ini (temuan putaran 56).
        """
        command = f"show interface port-status {name}"
        show = getattr(cli, "show", None)
        if show is not None:
            try:
                return await show(command)
            except Exception:
                pass
        try:
            return await cli.send_command(command)
        except Exception:
            async with self._open_cli() as fresh:
                return await fresh.send_command(command)

    async def _probe_uplink_ports(self, cli) -> list[InterfaceStatus]:
        """Cari port uplink dari `show card` saat ifDescr kosong.

        Per kartu: coba port 1 dengan awalan xgei lalu gei; awalan yang dijawab dipakai
        untuk sisa port kartu itu. Kartu PON/kontrol otomatis terlewat karena nama
        gei/xgei-nya ditolak perangkat.
        """
        rows: list[InterfaceStatus] = []
        card_out = await self._read(cli, "show card")
        # %Error bukan "tidak ada kartu": tanpa cek ini probe
        # mengembalikan daftar kosong yang sukses palsu (D-P5).
        _raise_on_cli_error("show card", card_out)
        cards = _parse_cards(card_out, max_slot=self.MAX_SLOT)
        for card in cards:
            if not card.port_count:
                continue
            for prefix in ("xgei", "gei"):
                first = _parse_port_status(
                    await self._port_status(cli, f"{prefix}_1/{card.slot}/1")
                )
                if not first:
                    continue
                rows += first
                for port in range(2, card.port_count + 1):
                    rows += _parse_port_status(await self._port_status(
                        cli, f"{prefix}_1/{card.slot}/{port}"
                    ))
                break
        return rows

    async def set_port_config(self, port: str, auto_nego: str, speed: str | None,
                              duplex: str | None) -> DriverResult:
        """Auto-negotiation / speed / duplex satu port uplink.

        Sintaks ZXROS (mode config-if): `negotiation auto` / `no negotiation auto` +
        `speed <mbps>` + `duplex <full|half>`. Validasi dilakukan di sini supaya tidak ada
        command setengah jadi yang terkirim ke perangkat.
        """
        commands = build_port_config_commands(port, auto_nego, speed, duplex)
        async with self._open_cli() as cli:
            return await self._send_config(cli, commands, persist=True)

    async def list_unconfigured(self) -> list[UnconfiguredOnu]:
        command = "show gpon onu uncfg"
        async with self._open_cli() as cli:
            # Pembacaan prompt: daftar terpotong jeda timing akan me-wipe
            # pending yang tidak terlihat di potongan itu.
            output = await self._read(cli, command, read_timeout=120)
        # Bedakan scan gagal vs scan kosong yang valid SEBELUM pemanggil me-wipe
        # pending: output error (mis. %Error/%Code lain) yang diparse menjadi []
        # sebelumnya tidak bisa dibedakan dari "memang tidak ada ONU unconfigured",
        # sehingga wipe bisa menghapus pending lama karena scan gagal. Baris
        # yang benar-benar terbaca menang atas penanda apa pun; pengecualian
        # yang sah: "%Code 62310 ... No related information to show" adalah
        # jawaban perangkat untuk daftar kosong, bukan error.
        rows = _parse_unconfigured(output, max_slot=self.MAX_SLOT)
        lowered = output.lower()
        # Scan parsial ber-%Error sesudah baris sah tetap scan gagal
        # (D3): mengembalikan rows akan me-wipe pending lain yang
        # tidak terlihat di potongan itu.
        if "no related information" not in lowered and \
                is_error_output(output, ZTE_ERROR_PATTERNS):
            from app.core.exceptions import DriverError

            raise DriverError(
                f"show gpon onu uncfg ditolak perangkat: "
                f"{redact_secrets(output.strip()[:200])}")
        if rows:
            return rows
        if "no related information" in lowered:
            return []
        if is_error_output(output, ZTE_ERROR_PATTERNS):
            from app.core.exceptions import DriverError
            # Pesan ini masuk job.error_message: keluaran perangkat
            # diredaksi dulu seperti semua pintu keluar driver lain.
            raise DriverError(
                f"show gpon onu uncfg ditolak perangkat: "
                f"{redact_secrets(output.strip()[:200])}")
        # Keluaran substantif tanpa satu pun baris terparse bukan
        # bukti daftar kosong: format firmware bisa bergeser, dan
        # mengembalikan [] akan menghapus seluruh pending. Gagal
        # jujur; pemanggil tidak me-wipe apa pun saat driver melempar.
        substantive = [
            line.strip() for line in output.splitlines()
            if line.strip() and line.strip() != command
            and not line.strip().endswith(("#", ">"))
        ]
        if substantive:
            from app.core.exceptions import DriverError

            raise DriverError(
                "show gpon onu uncfg: keluaran perangkat tidak terparse "
                f"({len(substantive)} baris tanpa baris ONU sah); "
                "daftar pending tidak diubah")
        return rows

    async def authorize(self, req: AuthorizeRequest) -> DriverResult:
        """Otorisasi idempoten: entry yang sudah ada bukan kegagalan.

        Bukti produksi 2026-12-03: resync ONU yang sudah terdaftar ditolak
        perangkat dengan `%Code 62391-GPONSRV : The entry is existed. This is
        a re-create operation.` pada perintah `onu <id> type ... sn ...`, dan
        penolakan itu menghentikan seluruh urutan sehingga profil/VLAN/nama
        tidak pernah diterapkan ulang dan ONU sehat ditandai failed. Alur
        kini: blok pembuatan dikirim terpisah; penolakan entry-exists
        diverifikasi serialnya lewat baseinfo (index yang sama harus memang
        serial ini), lalu blok penerapan (nama/deskripsi/tcont/gemport/
        service-port) tetap dikirim. Serial berbeda di index itu = gagal
        jujur, konfigurasi tidak diterapkan ke ONU yang salah.
        """
        async with self._open_cli() as cli:
            created = await self._send_config(
                cli, build_authorize_create_commands(req), persist=False)
            outputs = [created.raw_output]
            sent = [created.raw_command]
            if not created.success:
                if not _is_entry_exists(created.raw_output):
                    return created
                baseinfo_out = await self._read(
                    cli, f"show gpon onu baseinfo gpon-olt_1/{req.slot}/{req.port}",
                    read_timeout=120)
                outputs.append(baseinfo_out)
                if is_error_output(baseinfo_out, ZTE_ERROR_PATTERNS):
                    # Baseinfo ditolak perangkat: serial pemilik index tidak
                    # terbaca, jadi alasannya bukan "serial lain" — jangan
                    # menyamarkan kegagalan baca sebagai konflik serial.
                    return DriverResult(
                        success=False, raw_command=created.raw_command,
                        raw_output=redact_secrets("\n".join(outputs)),
                        message="Entry ONU sudah ada tetapi baseinfo gagal "
                                "dibaca untuk verifikasi serial")
                serial, _onu_type = _parse_onu_baseinfo(baseinfo_out, max_slot=self.MAX_SLOT).get(
                    (req.slot, req.port, req.onu_id), (None, None))
                if not serial or serial.upper() != req.serial_number.upper():
                    return DriverResult(
                        success=False, raw_command=created.raw_command,
                        raw_output=redact_secrets("\n".join(outputs)),
                        message=f"ONU ID {req.onu_id} sudah dipakai serial lain "
                                "di perangkat")
            # Penerapan sebagai upsert: baca keadaan interface saat ini,
            # kirim hanya yang belum ada atau berbeda (konsep pemilik
            # 2026-12-04). Entry yang baru dibuat tetap wajib write
            # walau selisihnya kosong, supaya entry-nya tersimpan.
            running = await self._read_onu_state(
                cli, f"gpon-onu_1/{req.slot}/{req.port}:{req.onu_id}")
            outputs.append(running)
            iface_state, _mng_state = parse_onu_running_state(running)
            if iface_state is None:
                apply_cmds = build_authorize_apply_commands(req)
            else:
                apply_cmds = build_authorize_apply_upsert(req, iface_state)
            if not apply_cmds and not created.success:
                # Entry lama dan perangkat sudah persis seperti diminta.
                return DriverResult(
                    success=True,
                    raw_command=" ; ".join(part for part in sent if part),
                    raw_output=redact_secrets("\n".join(outputs)),
                    message="Konfigurasi sudah sesuai di perangkat; "
                            "tidak ada perintah dikirim")
            if not apply_cmds:
                apply_cmds = [f"interface gpon-onu_1/{req.slot}/{req.port}:{req.onu_id}",
                              "exit"]
            applied = await self._send_config(
                cli, apply_cmds, persist=True,
                absent_ok=frozenset({"no service-port 1"}))
            outputs.append(applied.raw_output)
            sent.append(applied.raw_command)
            raw_command = " ; ".join(part for part in sent if part)
            if not applied.success:
                return DriverResult(success=False, raw_command=raw_command,
                                    raw_output=redact_secrets("\n".join(outputs)),
                                    message=applied.message,
                                    transient=applied.transient)
            return DriverResult(success=True, raw_command=raw_command,
                                raw_output=redact_secrets("\n".join(outputs)))

    async def modify(self, req: ModifyRequest) -> DriverResult:
        # PRD 4.2: ZTE needs delete-then-recreate for active VLAN changes; plain attribute
        # edits (name/profile) can apply in-place via the onu interface block.
        # Pemetaan arah sama persis dengan authorize: upload -> tcont 1, download ->
        # gemport traffic-limit. Tcont adalah arah upload saja; download tidak pernah
        # dikirim sebagai tcont.
        # Validasi token sebelum sesi CLI dibuka: nama/profil tidak sah
        # harus gagal di builder, bukan sesudah koneksi ke OLT.
        if req.name:
            za.validate_cli_text(req.name, "Nama ONU")
        if req.upload_profile:
            za.validate_profile_name(req.upload_profile)
        if req.download_profile:
            za.validate_profile_name(req.download_profile)
        onu_iface = f"gpon-onu_1/{req.slot}/{req.port}:{req.onu_id}"
        async with self._open_cli() as cli:
            # Upsert: baca keadaan interface, kirim hanya selisihnya.
            running = await self._read_onu_state(cli, onu_iface)
            iface_state, _mng_state = parse_onu_running_state(running)
            if iface_state is None:
                commands = [f"interface {onu_iface}"]
                if req.name:
                    commands.append(
                        f"name {za.validate_cli_text(req.name, 'Nama ONU')}")
                if req.upload_profile:
                    commands.append(
                        f"tcont 1 profile {za.validate_profile_name(req.upload_profile)}")
                    commands.append("gemport 1 tcont 1")
                if req.download_profile:
                    commands.append(
                        f"gemport 1 traffic-limit downstream "
                        f"{za.validate_profile_name(req.download_profile)}")
                commands.append("exit")
            else:
                commands = []
                if req.name and iface_state.get("name") != \
                        za.validate_cli_text(req.name, "Nama ONU"):
                    commands.append(
                        f"name {za.validate_cli_text(req.name, 'Nama ONU')}")
                if req.upload_profile:
                    prof = za.validate_profile_name(req.upload_profile)
                    if iface_state.get("tcont", {}).get(1) != prof:
                        commands.append(f"tcont 1 profile {prof}")
                    if iface_state.get("gemport_tcont", {}).get(1) != 1:
                        commands.append("gemport 1 tcont 1")
                if req.download_profile:
                    prof = za.validate_profile_name(req.download_profile)
                    if iface_state.get("gemport_downstream", {}).get(1) != prof:
                        commands.append(
                            f"gemport 1 traffic-limit downstream {prof}")
                if not commands:
                    return DriverResult(
                        success=True, raw_command="",
                        raw_output=redact_secrets(running),
                        message="Konfigurasi sudah sesuai di perangkat; "
                                "tidak ada perintah dikirim")
                commands = [f"interface {onu_iface}", *commands, "exit"]
            return await self._send_config(cli, commands, persist=True)

    async def delete(self, slot: int, port: int, onu_id: int) -> DriverResult:
        # Sintaks `no onu <id>` dari seksi produksi NEXFIBER-CLI-REFERENCE
        # "Ubah — Reboot dan hapus ONU"; jalur ini berjalan sebagai job
        # produksi (hapus operator + auto-hapus ONU hantu berpenjaga).
        iface = f"gpon-olt_1/{slot}/{port}"
        commands = [f"interface {iface}", f"no onu {onu_id}", "exit"]
        async with self._open_cli() as cli:
            # absent_ok: layer service memang menganggap "sudah tidak
            # ada" sebagai sukses, tetapi tanpa toleransi di sini
            # _send_config berhenti pada error itu SEBELUM langkah
            # write — retry sesudah kegagalan write percobaan pertama
            # lalu melaporkan sukses sementara startup-config masih
            # memuat ONU yang terhapus (hidup lagi sesudah OLT reboot).
            return await self._send_config(
                cli, commands, persist=True,
                absent_ok=frozenset({f"no onu {onu_id}"}))

    async def set_state(self, slot: int, port: int, onu_id: int, enabled: bool) -> DriverResult:
        # Sintaks enable/disable terbukti ada di help mode interface
        # gpon-onu perangkat uji (transkrip zte_onu_actions, 2026-10-25)
        # dan sejalan dengan kolom admin `enable`/`disable` pada
        # `show gpon onu state`. Bentuk shutdown/no shutdown lama tidak
        # punya transkrip di repo ini, jadi tidak dipakai.
        commands = za.build_state(slot, port, onu_id, enabled=enabled)
        async with self._open_cli() as cli:
            return await self._send_config(cli, commands, persist=True)

    async def reboot(self, slot: int, port: int, onu_id: int) -> DriverResult:
        """Reboot ONU lewat pon-onu-mng (job produksi reboot_onu).

        Kode lama mengirim satu baris `pon-onu-mng <iface> reset` — bentuk itu
        TIDAK ADA di NEXFIBER-CLI-REFERENCE (tidak ada subperintah `reset` yang
        tercatat untuk `pon-onu-mng`), jadi diganti ke urutan referensi
        "Ubah — Reboot dan hapus ONU":
        `pon-onu-mng <iface>` / `reboot` / `exit`. Satu penyimpangan sadar dari
        referensi: referensi menulis urutan itu TANPA `configure terminal`,
        sedangkan transport repo ini selalu masuk `configure terminal` dulu untuk
        semua perintah `pon-onu-mng` — dan jalur itu yang terbukti live untuk
        eth/wifi/voip (ONU uji 2026-10-25), jadi reboot dikirim lewat
        `_send_config` yang sama. Bukan tulis konfigurasi: tanpa `write`
        (persist=False). Rack dari `za.onu_iface` (lihat RACK di sana).
        """
        commands = [f"pon-onu-mng {za.onu_iface(slot, port, onu_id)}", "reboot", "exit"]
        async with self._open_cli() as cli:
            return await self._send_config(cli, commands, persist=False)

    async def set_tr069_profile(self, slot: int, port: int, onu_id: int, *,
                                acs_url: str | None,
                                username: str | None = None,
                                password: str | None = None,
                                mgmt_vlan: int | None = None,
                                mgmt_priority: int = 2,
                                vlan_mode: str = "management",
                                internet_vlan: int | None = None) -> DriverResult:
        """Profil TR-069 via pon-onu-mng (sintaks produksi SmartOLT C320:
        tr069-mgmt 1 state/acs/tag + veip bind UDP 1232). Tulis
        konfigurasi: persist=True. Pelepasan memakai absent_ok pada
        `no tr069-mgmt 1 acs` supaya retry sesudah lepas sebagian tidak
        berhenti pada target yang sudah tidak ada."""
        commands = za.build_tr069(
            slot, port, onu_id, acs_url=acs_url, username=username,
            password=password, mgmt_vlan=mgmt_vlan,
            mgmt_priority=mgmt_priority, vlan_mode=vlan_mode,
            internet_vlan=internet_vlan)
        absent = frozenset({"no tr069-mgmt 1 acs"}) if not acs_url else frozenset()
        async with self._open_cli() as cli:
            return await self._send_config(
                cli, commands, persist=True, absent_ok=absent)

    async def fetch_inventory(self) -> OltInventory:
        """ONU terdaftar + VLAN perangkat dalam SATU sesi CLI (read-only).

        Terverifikasi di OLT SBI (C300, read-only, 2026-10-24):
        - `show gpon onu state` TANPA argumen memang jalan dan mengembalikan seluruh PON
          (39 baris) — ini sumber posisi + phase state.
        - `show gpon onu baseinfo` tanpa argumen DITOLAK (`%Error 20203: Incomplete
          command`), jadi SN/tipe harus diambil per PON yang benar-benar punya ONU.
        - `show vlan summary` memberi daftar VLAN id perangkat.
        - `show running-config` (satu kali, ~11 detik, 83 KB) memuat stanza
          `interface gpon-onu_<pon>:<id>` dengan baris `name` dan `description` —
          SATU-SATUNYA metadata pelanggan yang ada di perangkat ini (39/39 ONU punya
          keduanya). Dibaca massal supaya tidak ada 39 perintah per-ONU.
        """
        async def _read_config() -> str:
            async with self._open_cli() as cli:
                out = await cli.show("show running-config", read_timeout=300)
            _raise_on_cli_error("show running-config", out)
            return out

        async def _read_state_vlan() -> tuple[str, str]:
            async with self._open_cli() as cli:
                state = await cli.show("show gpon onu state", read_timeout=180)
                _raise_on_cli_error("show gpon onu state", state)
                vlan = await cli.show("show vlan summary", read_timeout=120)
                _raise_on_cli_error("show vlan summary", vlan)
            return state, vlan

        # Tiga cabang baca sejajar (perintah pengguna 2026-12-05,
        # percepatan onboarding OLT besar): running-config adalah
        # bacaan terpanjang (TGR C300 2056 ONU: 157 detik, 3,5 MB)
        # dan tidak bergantung pada state/baseinfo, jadi ketiganya
        # berjalan bersamaan di sesi CLI terpisah (job baca paralel
        # memang diizinkan DECISIONS). Bacaan per-ONU pon-onu-mng
        # bukan pengganti: terukur 1,8+2,2 detik per ONU dan filter
        # section tidak ada di firmware ini, jadi satu bacaan penuh
        # tetap sumber massal termurah (0,08 detik per stanza).
        # Daftar PON untuk baseinfo diambil dari SNMP (0,3 detik)
        # supaya baseinfo mulai sebelum state selesai; SNMP gagal
        # atau kosong berarti PON diambil dari state seperti dulu.
        config_task = asyncio.create_task(_read_config())
        state_task = asyncio.create_task(_read_state_vlan())
        workers: list[asyncio.Task] = []
        try:
            try:
                pon_list = [(p.slot, p.port)
                            for p in await self.list_pon_ports()]
            except asyncio.CancelledError:
                # Pembatalan job (batas keras worker) bukan kegagalan
                # SNMP: menelannya membuat inventaris terus berjalan
                # sesudah batasnya dan sesi cabang yatim tertinggal.
                raise
            except Exception:
                pon_list = []
            if not pon_list:
                state_out, vlan_out = await state_task
                pon_list = sorted({(s.slot, s.port)
                                   for s in _parse_onu_state(state_out, max_slot=self.MAX_SLOT)})
                state_task = None
        except BaseException:
            # Kegagalan cabang mana pun (termasuk state pada jalur
            # cadangan PON di atas) tidak boleh meninggalkan cabang
            # lain yatim: bacaan running-config yang ditinggalkan
            # menahan sesi perangkat sampai 300 detik dan galatnya
            # tidak pernah diambil (kelas kebocoran yang sama dengan
            # pra-baca metrik putaran 62).
            for task in (config_task, state_task):
                if task is not None and not task.done():
                    task.cancel()
            await asyncio.gather(
                *[t for t in (config_task, state_task) if t is not None],
                return_exceptions=True)
            raise
        baseinfo: dict[tuple[int, int, int], tuple[str | None, str | None]] = {}
        # Anggaran bersama fase baseinfo: satu PON lambat tidak boleh
        # menghabiskan tenggat job 30 menit. PON yang melewati
        # anggaran atau timeout dicatat tidak ter-resolve (serial
        # kosong menaikkan state_unresolved, penjaga auto-hapus
        # menahan diri), bukan menggagalkan seluruh inventaris.
        baseinfo_deadline = time.monotonic() + 600
        pon_queue: deque[tuple[int, int]] = deque(sorted(set(pon_list)))

        async def _baseinfo_worker() -> None:
            stack = AsyncExitStack()
            try:
                try:
                    cli = await stack.enter_async_context(self._open_cli())
                except asyncio.CancelledError:
                    raise
                except Exception:
                    # Sesi baseinfo ditolak perangkat (batas sesi
                    # habis oleh cabang config/state/pekerja lain):
                    # PON pekerja ini jujur tidak ter-resolve
                    # (state_unresolved naik, auto-hapus menahan
                    # diri), bukan menggagalkan seluruh inventaris
                    # yang cabang config/state-nya sudah terbaca.
                    return
                retried: set[tuple[int, int]] = set()
                while pon_queue:
                    slot, port = pon_queue.popleft()
                    remaining = baseinfo_deadline - time.monotonic()
                    if remaining < 10:
                        break
                    try:
                        out = await cli.show(
                            f"show gpon onu baseinfo gpon-olt_1/{slot}/{port}",
                            read_timeout=min(120, int(remaining)),
                        )
                    except (DriverError, TimeoutError):
                        # Timeout satu PON (transport membungkusnya menjadi
                        # DriverError; TimeoutError ditangkap juga untuk
                        # transport/fake yang belum) hanya membuat PON itu
                        # tidak ter-resolve, bukan membatalkan inventaris.
                        # Timeout meracuni sesi transport: PON berikutnya
                        # di sesi yang sama pasti gagal "sesi tidak bisa
                        # dipakai lagi", jadi sesi baru dibuka untuk sisa
                        # PON (temuan putaran 56). Gagal membuka sesi
                        # baru mengakhiri pekerja ini; PON sisa jujur
                        # tidak ter-resolve.
                        try:
                            # Sesi beracun ditutup DULU: membiarkannya
                            # terbuka di stack menahan satu slot sesi
                            # perangkat dan membuat sesi pengganti
                            # ikut ditolak batas sesi.
                            await stack.aclose()
                            stack = AsyncExitStack()
                            cli = await stack.enter_async_context(
                                self._open_cli())
                        except asyncio.CancelledError:
                            raise
                        except Exception:
                            break
                        # PON yang timeout dicoba sekali lagi di sesi
                        # segar (putaran 62): timeout sesaat meracuni
                        # sesi, bukan membuktikan PON-nya tidak
                        # ter-resolve. Batas anggaran di kepala loop
                        # tetap menjaga tenggat fase.
                        if (slot, port) not in retried:
                            retried.add((slot, port))
                            pon_queue.appendleft((slot, port))
                        continue
                    # Baseinfo %Error per PON bukan kegagalan total:
                    # serial PON itu tidak ter-resolve dan snapshot
                    # ditandai tidak utuh (state_unresolved), sehingga
                    # penjaga auto-hapus menahan diri. State dan
                    # running-config yang %Error barulah gagal total.
                    baseinfo.update(_parse_onu_baseinfo(out, max_slot=self.MAX_SLOT))
            finally:
                await stack.aclose()

        workers = [asyncio.create_task(_baseinfo_worker())
                   for _ in range(min(2, max(1, len(pon_queue))))]
        try:
            config_out = await config_task
            if state_task is not None:
                state_out, vlan_out = await state_task
            await asyncio.gather(*workers)
        except BaseException:
            for task in (config_task, state_task, *workers):
                if task is not None and not task.done():
                    task.cancel()
            # Task yang dibatalkan wajib diambil: tanpa await ini
            # penutupan sesi baseinfo (finally stack.aclose) bisa
            # belum selesai saat inventaris sudah dilaporkan gagal,
            # dan sesi perangkatnya tertinggal sesaat di belakang
            # job berikutnya.
            await asyncio.gather(
                *[t for t in (config_task, state_task, *workers)
                  if t is not None],
                return_exceptions=True)
            raise
        states = _parse_onu_state(state_out, max_slot=self.MAX_SLOT)
        metadata = _parse_onu_metadata(config_out, max_slot=self.MAX_SLOT)
        sp_indices = _parse_onu_service_port_indices(config_out, max_slot=self.MAX_SLOT)
        pppoe = _parse_onu_pppoe(config_out, max_slot=self.MAX_SLOT)
        wan_vlans = _parse_onu_wan_vlan(config_out, max_slot=self.MAX_SLOT)
        management_ips = _parse_onu_management_ips(config_out, max_slot=self.MAX_SLOT)
        wan_remote = _parse_onu_wan_remote(config_out, max_slot=self.MAX_SLOT)
        mng_positions = {(slot, port, onu_id)
                         for slot, port, onu_id, _body in _mng_stanzas(config_out)}
        onus = []
        # Keutuhan snapshot tidak boleh self-referential: baris state yang
        # berbentuk posisi ONU tetapi gagal diparse penuh (kolom bergeser,
        # posisi mustahil, baris terpotong) tetap dihitung sebagai baris
        # perangkat yang tidak ter-resolve. Tanpa ini state_total menyusut
        # mengikuti kegagalan parse dan auto-hapus bisa menghapus baris DB
        # ONU yang baris state-nya sekadar berubah bentuk.
        state_lines = _state_row_lines(state_out)
        unresolved = max(0, state_lines - len(states))
        for snap in states:
            serial, onu_type = baseinfo.get((snap.slot, snap.port, snap.onu_id), (None, None))
            if not serial:
                unresolved += 1
                continue  # tanpa SN tidak bisa jadi baris onus (kunci uq_onu_olt_serial)
            snap.serial_number, snap.onu_type = serial, onu_type
            snap.name, snap.description = metadata.get(
                (snap.slot, snap.port, snap.onu_id), (None, None)
            )
            snap.pppoe_username, snap.pppoe_password = pppoe.get(
                (snap.slot, snap.port, snap.onu_id), (None, None)
            )
            if snap.pppoe_username == "":
                snap.pppoe_username = None
                snap.pppoe_unreadable = True
            snap.wan_vlan = wan_vlans.get((snap.slot, snap.port, snap.onu_id))
            snap.management_ips = management_ips.get((snap.slot, snap.port, snap.onu_id))
            snap.wan_remote_access = wan_remote.get((snap.slot, snap.port, snap.onu_id))
            snap.mng_read = (snap.slot, snap.port, snap.onu_id) in mng_positions
            snap.service_port_indices = sp_indices.get(
                (snap.slot, snap.port, snap.onu_id))
            onus.append(snap)
        return OltInventory(onus=onus, vlan_ids=_parse_vlan_summary(vlan_out),
                            state_total=max(len(states), state_lines),
                            state_unresolved=unresolved)

    async def fetch_onu_status(self) -> list[OnuStatusSample]:
        # Walk serial sejajar walk phase: sinkron status memverifikasi
        # serial posisi sebelum menulis, supaya menit pertukaran dua
        # ONU tidak menulis status/riwayat ke baris pasangannya
        # selagi metadata belum memutar posisi (putaran 66). Kegagalan
        # walk serial menggagalkan job jujur, sama seperti metadata.
        phase_rows, serial_rows = await asyncio.gather(
            self._snmp.bulkwalk(OID_ONU_PHASE_STATE),
            self._snmp.bulkwalk(OID_ONU_SERIAL),
        )
        serials = _serial_by_position(serial_rows, max_slot=self.MAX_SLOT)
        by_position: dict[tuple[int, int, int], str] = {}
        ambiguous: set[tuple[int, int, int]] = set()
        for oid, value in phase_rows:
            suffix = _oid_suffix_ints(oid, OID_ONU_PHASE_STATE, 2)
            if suffix is None:
                continue
            slot, port = decode_pon_ifindex(suffix[0])
            if not _valid_position(slot, port, suffix[1], max_slot=self.MAX_SLOT):
                continue
            key = (slot, port, suffix[1])
            status = phase_state_to_status(value)
            # Indeks SNMP duplikat (D20): nilai sama = satu sampel;
            # nilai berbeda = ambigu, posisi dilewati siklus ini
            # daripada menulis riwayat flap menurut urutan walk.
            if key in by_position and by_position[key] != status:
                ambiguous.add(key)
            else:
                by_position[key] = status
        return [OnuStatusSample(slot=s, port=p, onu_id=i, status=st,
                                serial_number=serials.get((s, p, i), ""))
                for (s, p, i), st in by_position.items()
                if (s, p, i) not in ambiguous]

    async def fetch_onu_metadata(self) -> list[OnuMetadataSample]:
        """Nama/deskripsi/tipe/serial semua ONU via SNMP (4 bulkwalk, tanpa sesi CLI).

        Terverifikasi identik dengan running-config (NEXFIBER-SNMP-OID.md,
        39/39 di SBI; probe WNG 2026-12-03: 248/248 baris). Basis sinkron
        metadata cepat tiap menit; inventaris CLI 15 menit tetap menjadi
        rekonsiliasi penuh dan cadangan bila pembacaan ini gagal.
        """
        # Empat walk tabel berjalan sejajar (P1): tiap bulkwalk membuat
        # SnmpEngine sendiri (transport per walk), jadi aman bersamaan
        # dan latensi job semenit ini menjadi walk terlama, bukan jumlah
        # keempatnya. Kegagalan walk mana pun tetap menggagalkan job
        # secara jujur, sama seperti urutan berurutan sebelumnya.
        walked = await asyncio.gather(
            self._snmp.bulkwalk(OID_ONU_NAME),
            self._snmp.bulkwalk(OID_ONU_DESCRIPTION),
            self._snmp.bulkwalk(OID_ONU_TYPE),
            self._snmp.bulkwalk(OID_ONU_SERIAL),
        )
        tables: dict[str, dict[tuple[int, int], object]] = {}
        for (label, base_oid), walk_rows in zip(
                (("name", OID_ONU_NAME),
                 ("description", OID_ONU_DESCRIPTION),
                 ("type", OID_ONU_TYPE),
                 ("serial", OID_ONU_SERIAL)), walked, strict=True):
            rows: dict[tuple[int, int], object] = {}
            conflicted: set[tuple[int, int]] = set()
            for oid, value in walk_rows:
                suffix = _oid_suffix_ints(oid, base_oid, 2)
                if suffix is None:
                    continue
                if suffix in rows and rows[suffix] != value:
                    conflicted.add(suffix)
                else:
                    rows[suffix] = value
            for suffix in conflicted:
                rows.pop(suffix, None)
            tables[label] = rows
        raw_samples: list[OnuMetadataSample] = []
        # Sampel dari gabungan kunci keempat tabel (R6): baris nama
        # hilang tidak membuat ONU tak terlihat bagi verifikasi
        # serial provisioning; nama absen = None (tidak terbaca).
        all_keys = set().union(*(rows.keys() for rows in tables.values()))
        for (pon_ifindex, onu_id) in sorted(all_keys):
            slot, port = decode_pon_ifindex(pon_ifindex)
            if not _valid_position(slot, port, onu_id, max_slot=self.MAX_SLOT):
                continue
            raw_samples.append(OnuMetadataSample(
                slot=slot, port=port, onu_id=onu_id,
                name=(_bounded_text(
                    _snmp_text(tables["name"][(pon_ifindex, onu_id)]),
                    MAX_ONU_NAME_LEN)
                    if (pon_ifindex, onu_id) in tables["name"] else None),
                # Baris deskripsi absen dari tabel = tidak terbaca (None),
                # BUKAN deskripsi kosong: menyamakannya dengan "" membuat
                # sinkron mengadopsi kekosongan itu dan melepas turunan
                # deskripsi (zona/splitter/alamat/kontak) hanya karena
                # satu baris tabel tidak kembali. Semantik sama dengan
                # jalur CLI (stanza tidak terbaca = None, terbaca tanpa
                # baris = "") dan dengan onu_type di bawah.
                description=(_bounded_text(
                    _snmp_text(tables["description"][(pon_ifindex, onu_id)]),
                    MAX_ONU_DESCRIPTION_LEN)
                    if (pon_ifindex, onu_id) in tables["description"]
                    else None),
                onu_type=(_bounded_onu_type(
                    _snmp_text(tables["type"][(pon_ifindex, onu_id)]))
                    if (pon_ifindex, onu_id) in tables["type"] else None),
                serial_number=_decode_onu_serial(
                    tables["serial"].get((pon_ifindex, onu_id))),
            ))
        # Dua pon_ifindex mentah bisa ter-decode ke posisi yang sama
        # (bit rendah index berbeda): sampel posisi itu digabung
        # per field — nilai non-None yang sepakat adalah satu nilai
        # sah, dua nilai berbeda pada field yang sama membuat
        # posisi itu tidak terbaca dan sampelnya dikeluarkan,
        # bukan sampel terakhir menang diam-diam di konsumen.
        merged: dict[tuple[int, int, int], OnuMetadataSample] = {}
        conflicted: set[tuple[int, int, int]] = set()
        for sample in raw_samples:
            key = (sample.slot, sample.port, sample.onu_id)
            if key in conflicted:
                continue
            existing = merged.get(key)
            if existing is None:
                merged[key] = sample
                continue
            fields = {}
            for field in ("name", "description", "onu_type", "serial_number"):
                old, new = getattr(existing, field), getattr(sample, field)
                if old is not None and new is not None and old != new:
                    fields = None
                    break
                fields[field] = old if old is not None else new
            if fields is None:
                conflicted.add(key)
                merged.pop(key, None)
            else:
                merged[key] = OnuMetadataSample(
                    slot=sample.slot, port=sample.port,
                    onu_id=sample.onu_id, **fields)
        return [merged[key] for key in sorted(merged)]

    async def fetch_optical(self, slot: int | None, port: int | None) -> list[OpticalSample]:
        # SNMP bulkwalk is the primary path per capabilities; CLI fallback not implemented
        # since "snmp_rx" is declared for this model (PRD 4.3: probe capability, don't guess).
        # slot/port None = all PONs; otherwise rows are filtered to that PON.
        # Walk optik sejajar (P1): engine per walk, latensi menjadi
        # walk terlama. Walk serial ikut sejajar supaya sinkron optik
        # memverifikasi serial posisi sebelum menulis nilai ke baris
        # DB (jendela pertukaran posisi, putaran 66). Kegagalan salah
        # satu tetap menggagalkan job.
        onu_rx_raw, olt_rx_raw, serial_rows = await asyncio.gather(
            self._snmp.bulkwalk(OID_ONU_RX_POWER),
            self._snmp.bulkwalk(OID_OLT_RX_POWER),
            self._snmp.bulkwalk(OID_ONU_SERIAL),
        )
        serials = _serial_by_position(serial_rows, max_slot=self.MAX_SLOT)

        # Rx OLT dikunci posisi ter-decode, bukan index mentah: dua
        # pon_ifindex mentah yang ter-decode ke posisi sama dengan
        # nilai Rx OLT berbeda membuat Rx OLT posisi itu tidak
        # terbaca (None), bukan nilai terakhir menang.
        olt_rx_by_position: dict[tuple[int, int, int], float | None] = {}
        olt_rx_conflicted: set[tuple[int, int, int]] = set()
        for oid, value in olt_rx_raw:
            suffix = _oid_suffix_ints(oid, OID_OLT_RX_POWER, 2)
            if suffix is None:
                continue
            o_slot, o_port = decode_optical_ifindex(suffix[0])
            if not _valid_position(o_slot, o_port, suffix[1],
                                   max_slot=self.MAX_SLOT):
                continue
            o_key = (o_slot, o_port, suffix[1])
            decoded = _decode_olt_rx_dbm(value)
            if o_key in olt_rx_conflicted:
                continue
            if o_key in olt_rx_by_position \
                    and olt_rx_by_position[o_key] != decoded:
                olt_rx_conflicted.add(o_key)
                olt_rx_by_position[o_key] = None
            else:
                olt_rx_by_position[o_key] = decoded

        samples: list[OpticalSample] = []
        # Pasangan (Rx ONU, Rx OLT) per posisi ter-decode: dua
        # pon_ifindex mentah yang ter-decode ke posisi sama dengan
        # pasangan berbeda (termasuk Rx OLT berbeda walau Rx ONU
        # sama) adalah ambigu dan posisi itu dikeluarkan, bukan
        # pasangan pertama menang diam-diam.
        seen_positions: dict[
            tuple[int, int, int], tuple[float | None, float | None]] = {}
        ambiguous_positions: set[tuple[int, int, int]] = set()
        for oid, value in onu_rx_raw:
            suffix = _oid_suffix_ints(oid, OID_ONU_RX_POWER, 3)
            if suffix is None or suffix[2] != 1:
                # Bentuk sah hanya "<pon_ifindex>.<onu_index>.1"; baris
                # sub-index lain bukan bacaan Rx ONU ini dan tidak boleh
                # menjadi sampel kedua untuk posisi yang sama.
                continue
            pon_ifindex, onu_index = suffix[0], suffix[1]
            row_slot, row_port = decode_optical_ifindex(pon_ifindex)
            if not _valid_position(row_slot, row_port, onu_index, max_slot=self.MAX_SLOT):
                continue
            if slot is not None and port is not None and (row_slot, row_port) != (slot, port):
                continue
            pos_key = (row_slot, row_port, onu_index)
            pair = (_decode_onu_rx_dbm(value),
                    olt_rx_by_position.get(pos_key))
            if pos_key in seen_positions and seen_positions[pos_key] != pair:
                ambiguous_positions.add(pos_key)
                continue
            if pos_key in seen_positions:
                continue
            seen_positions[pos_key] = pair
            samples.append(OpticalSample(
                slot=row_slot,
                port=row_port,
                onu_id=onu_index,
                serial_number=serials.get(pos_key, ""),
                rx_power_dbm=pair[0],
                olt_rx_power_dbm=pair[1],
            ))
        return [s for s in samples
                if (s.slot, s.port, s.onu_id) not in ambiguous_positions]

    async def fetch_provisioning(self) -> OltProvisioning:
        """Profil kecepatan + VLAN service-port + jarak SEMUA ONU lewat SNMP saja.

        7 bulkwalk untuk seluruh OLT (bukan per-PON, bukan per-ONU, tanpa sesi CLI) —
        preferensi terkunci user "apapun yang mendukung via SNMP pakai SNMP".
        Terverifikasi di WNG: 246/246 ONU dapat profil UP+DN dan VLAN, sama persis
        dengan `show running-config interface gpon-onu_...`.
        """
        # Katalog dua arah sejajar (P1): engine per walk di dalamnya.
        up_names, dn_names = await asyncio.gather(
            self._snmp_profile_catalog(
                OID_TCONT_PROFILE_NAME, OID_TCONT_PROFILE_MAX_KBPS, "upload"),
            self._snmp_profile_catalog(
                OID_TRAFFIC_PROFILE_NAME, OID_TRAFFIC_PROFILE_PIR_KBPS, "download"),
        )
        onus: dict[tuple[int, int, int], OnuProvisioning] = {}

        def row(pon_ifindex: int, onu_id: int) -> OnuProvisioning | None:
            slot, port = decode_pon_ifindex(pon_ifindex)
            if not _valid_position(slot, port, onu_id, max_slot=self.MAX_SLOT):
                return None
            return onus.setdefault(
                (slot, port, onu_id), OnuProvisioning(slot=slot, port=port, onu_id=onu_id)
            )

        # Empat walk tersisa (referensi profil dua arah, VLAN service-port,
        # jarak) tidak saling bergantung sesudah katalog terbaca: ambil
        # sejajar (P1), lalu terapkan dalam urutan yang sama seperti
        # sebelumnya supaya hasilnya identik.
        (up_ref_raw, dn_ref_raw, vlan_raw, distance_raw) = await asyncio.gather(
            self._snmp.bulkwalk(OID_ONU_TCONT_PROFILE_REF),
            self._snmp.bulkwalk(OID_ONU_GEMPORT_DOWN_PROFILE_REF),
            self._snmp.bulkwalk(OID_ONU_SERVICE_PORT_VLAN),
            self._snmp.bulkwalk(OID_ONU_DISTANCE),
        )
        profile_ref_rows = {"upload": 0, "download": 0}
        # Jangkauan per walk (putaran 24): posisi baris terakhir yang
        # dicapai tiap walk destruktif. Walk SNMP naik per PON lalu
        # ONU, jadi jangkauan ini bukti PON mana yang dilewati utuh;
        # cermin provisioning memakainya supaya truncasi satu walk
        # tidak melepas tautan / mengosongkan VLAN PON ekor yang
        # sebenarnya tidak terbaca walk itu (item gabungan dari walk
        # jarak menutupi truncasi itu pada penjaga hitungan lama).
        walk_reach: dict[str, tuple[int, int, int] | None] = {
            "upload": None, "download": None, "vlan": None}

        def _reach(walk: str, pon_ifindex: int, onu_id: int) -> None:
            slot, port = decode_pon_ifindex(pon_ifindex)
            if not _valid_position(slot, port, onu_id, max_slot=self.MAX_SLOT):
                return
            candidate = (slot, port, onu_id)
            current = walk_reach[walk]
            if current is None or candidate > current:
                walk_reach[walk] = candidate

        # Klaim per posisi ter-decode dikumpulkan dulu, bukan
        # langsung diterapkan: dua pon_ifindex mentah yang
        # ter-decode ke posisi sama dengan klaim berbeda (profil
        # tcont yang sama menunjuk nama lain, daftar VLAN berbeda,
        # jarak berbeda) adalah konflik — posisi itu tidak terbaca
        # untuk klaim tersebut, bukan klaim terakhir menang
        # diam-diam (pola duplikat bertentangan putaran 68).
        for oid_base, catalog, field_name, ref_raw in (
            (OID_ONU_TCONT_PROFILE_REF, up_names, "upload_profile", up_ref_raw),
            (OID_ONU_GEMPORT_DOWN_PROFILE_REF, dn_names, "download_profile", dn_ref_raw),
        ):
            direction = "upload" if field_name == "upload_profile" else "download"
            # pos -> tcont/gemport index -> himpunan nama teresolusi
            ref_claims: dict[tuple[int, int, int], dict[str, set]] = {}
            for oid, value in ref_raw:
                suffix = _oid_suffix_ints(oid, oid_base, 3)
                if suffix is None:
                    continue
                profile_ref_rows[direction] += 1
                _reach(direction, suffix[0], suffix[1])
                entry = row(suffix[0], suffix[1])
                if entry is None:
                    continue
                pos = (entry.slot, entry.port, entry.onu_id)
                ref_claims.setdefault(pos, {}).setdefault(
                    str(suffix[2]), set()).add(catalog[0].get(str(value)))
            for pos, by_index_claims in ref_claims.items():
                entry = onus[pos]
                if any(len(names) > 1 for names in by_index_claims.values()):
                    picked = None
                else:
                    picked = pick_profile({
                        index: next(iter(names))
                        for index, names in by_index_claims.items()})
                setattr(entry, field_name, picked)
                # Referensi ada tetapi nama profil terkecil tidak
                # teresolusi katalog (atau klaimnya bertentangan):
                # tidak terbaca, bukan "profil dicabut". Penanda
                # ini membuat cermin mempertahankan tautan lama
                # alih-alih melepasnya.
                setattr(entry, f"{direction}_unresolved", picked is None)

        vlan_rows_decoded = 0
        # pos -> pon_ifindex mentah -> daftar VLAN terurut klaimnya
        vlan_claims: dict[tuple[int, int, int], dict[int, list[int]]] = {}
        for oid, value in vlan_raw:
            suffix = _oid_suffix_ints(oid, OID_ONU_SERVICE_PORT_VLAN, 4)
            if suffix is None:
                continue
            # Jangkauan dihitung dari posisi OID, bukan hasil decode
            # nilai: baris yang nilainya gagal decode tetap bukti
            # walk mencapai ONU itu.
            _reach("vlan", suffix[0], suffix[1])
            vlan_id = decode_service_port_vlan(value)
            entry = row(suffix[0], suffix[1])
            if entry is not None and vlan_id is not None:
                vlan_rows_decoded += 1
                pos = (entry.slot, entry.port, entry.onu_id)
                claims = vlan_claims.setdefault(pos, {}).setdefault(
                    suffix[0], [])
                if vlan_id not in claims:
                    claims.append(vlan_id)
        vlan_conflicted: set[tuple[int, int, int]] = set()
        for pos, per_raw in vlan_claims.items():
            claim_sets = [set(v) for v in per_raw.values()]
            if len(claim_sets) > 1 and any(
                    s != claim_sets[0] for s in claim_sets[1:]):
                # Dua index mentah mengklaim daftar VLAN berbeda
                # untuk posisi yang sama: posisi itu dikeluarkan
                # dari snapshot provisioning siklus ini. Mengosongkan
                # daftarnya akan dibaca cermin sebagai "semua VLAN
                # dicabut"; mengeluarkan posisinya membuat PON-nya
                # tidak lengkap dan cermin menahan diri.
                vlan_conflicted.add(pos)
                continue
            onus[pos].vlan_ids = list(next(iter(per_raw.values())))

        distance_claims: dict[tuple[int, int, int], set] = {}
        for oid, value in distance_raw:
            suffix = _oid_suffix_ints(oid, OID_ONU_DISTANCE, 2)
            if suffix is None:
                continue
            slot, port = decode_optical_ifindex(suffix[0])
            if not _valid_position(slot, port, suffix[1], max_slot=self.MAX_SLOT):
                continue
            # Baris jarak juga bukti ONU terbaca perangkat: ONU tanpa
            # referensi profil/service-port tetap mendapat jaraknya,
            # bukan dibuang karena belum punya entri provisioning.
            entry = onus.setdefault(
                (slot, port, suffix[1]),
                OnuProvisioning(slot=slot, port=port, onu_id=suffix[1]))
            try:
                # Jarak 0 = ONU belum ter-ranging (perangkat belum
                # mengukur), bukan jarak fisik 0 meter: jujur None
                # supaya jarak terukur terakhir tidak tertimpa 0.
                decoded_distance = _bounded_int(int(value), 1, MAX_DISTANCE_M)
            except (TypeError, ValueError, OverflowError):
                decoded_distance = None
            distance_claims.setdefault(
                (slot, port, suffix[1]), set()).add(decoded_distance)
        for pos, claims in distance_claims.items():
            # Klaim jarak bertentangan: tidak terbaca (None),
            # konsumen hanya menulis jarak non-None.
            onus[pos].distance_m = (
                next(iter(claims)) if len(claims) == 1 else None)

        return OltProvisioning(
            profiles=up_names[1] + dn_names[1],
            onus=[entry for pos, entry in onus.items()
                  if pos not in vlan_conflicted],
            vlan_rows_decoded=vlan_rows_decoded,
            profile_ref_rows=profile_ref_rows,
            walk_reach=walk_reach)

    async def _snmp_profile_catalog(
        self, name_oid: str, kbps_oid: str, direction: str
    ) -> tuple[dict[str, str], list[TrafficProfile]]:
        """Katalog profil perangkat satu arah: ({id_profil: nama}, daftar TrafficProfile)."""
        # Nama dan kbps sejajar (P1): dua walk bebas, engine per walk.
        name_raw, kbps_raw = await asyncio.gather(
            self._snmp.bulkwalk(name_oid),
            self._snmp.bulkwalk(kbps_oid),
        )
        names: dict[str, str] = {}
        for oid, value in name_raw:
            suffix = _oid_suffix_ints(oid, name_oid, 1)
            if suffix is None:
                continue  # baris bukan entri katalog (suffix aneh/skalar)
            # Nama katalog SNMP melewati saringan yang sama seperti
            # parser CLI: nama yang tidak sah tidak masuk master.
            try:
                name = za.validate_profile_name(_snmp_text(value))
            except CommandValidationError:
                continue
            names[str(suffix[0])] = name
        kbps: dict[str, int | None] = {}
        for oid, value in kbps_raw:
            suffix = _oid_suffix_ints(oid, kbps_oid, 1)
            if suffix is None:
                continue
            try:
                # Sentinel agen (mis. 2147483647) bukan kapasitas profil:
                # tanpa batas ini master profil dibuat dengan kbps raksasa
                # dan tampil sebagai kecepatan karangan. Batas bawah 64
                # sama dengan jalur CLI (_kbps_after) dan skema API:
                # 0 kbps bukan profil sah, melainkan tidak terbaca.
                kbps[str(suffix[0])] = _bounded_int(
                    int(value), 64, MAX_PROFILE_KBPS)
            except (TypeError, ValueError, OverflowError):
                kbps[str(suffix[0])] = None
        return names, _dedupe_profiles([
            TrafficProfile(name=name, direction=direction, kbps=kbps.get(index))
            for index, name in names.items()
        ])

    async def backup_config(self) -> str:
        # Prompt-based seperti inventaris: backup terpotong tidak boleh
        # tersimpan sebagai backup sah (checksum-nya pun checksum teks
        # terpotong). Prompt tidak ditemukan = gagal jujur.
        async with self._open_cli() as cli:
            output = await cli.show("show running-config", read_timeout=240)
        _raise_on_cli_error("show running-config", output)
        # Backup sah berakhir baris "end" sebelum prompt: teks %Error
        # atau potongan tanpa terminator tidak boleh tersimpan sebagai
        # backup dan menimpa backup baik terakhir (D2).
        if not any(line.strip() == "end" for line in output.splitlines()):
            raise DriverError(
                "show running-config tidak berakhir terminator end; "
                "backup ditolak sebagai tidak utuh")
        return output

    async def create_vlan(self, vlan_id: int, description: str | None) -> DriverResult:
        # NEXFIBER-CLI-REFERENCE "Ubah — VLAN dan uplink" (status: produksi). Uplink
        # tagged/untagged belongs to Detail OLT tab VLANs, not to this create.
        za.validate_vlan(vlan_id)
        commands = [f"vlan {vlan_id}"]
        if description:
            commands.append(
                f"description {za.validate_cli_text(description, 'Deskripsi VLAN')}")
        commands.append("exit")
        async with self._open_cli() as cli:
            return await self._send_config(cli, commands, persist=True)

    async def delete_vlan(self, vlan_id: int) -> DriverResult:
        za.validate_vlan(vlan_id)
        commands = [f"no vlan {vlan_id}"]
        async with self._open_cli() as cli:
            # absent_ok: retry sesudah percobaan pertama menghapus VLAN
            # di perangkat tetapi gagal sesudahnya (mis. `write` tidak
            # selesai) tidak boleh berhenti permanen pada "vlan does not
            # exist" — keadaan tujuan sudah tercapai, dan langkah write
            # tetap harus jalan supaya startup-config ikut bersih.
            return await self._send_config(
                cli, commands, persist=True,
                absent_ok=frozenset(commands))

    async def create_traffic_profile(
        self, name: str, direction: str, kbps: int
    ) -> DriverResult:
        # NEXFIBER-CLI-REFERENCE "Ubah — Profile kecepatan / Buat profile baru".
        # Nama+suffix divalidasi sebagai token sebelum perintah dibangun:
        # nama ber-spasi menggeser argumen perintah profile di perangkat.
        # Arah dan kbps divalidasi di sini juga: arah tak dikenal tidak
        # boleh diam-diam menjadi download, dan kbps mustahil tidak boleh
        # terkirim sebagai perintah setengah jadi.
        if direction not in ("upload", "download"):
            raise CommandValidationError(f"Arah profil tidak valid: {direction!r}")
        # Batas bawah 64 sama dengan skema katalog (speed_profile
        # ge=64) dan fixed/assured 64 pada profil upload: kbps di
        # bawah itu membuat maximum < assured atau profil 0 kbps
        # karangan dari payload lama.
        if isinstance(kbps, bool) or not isinstance(kbps, int) \
                or not 64 <= kbps <= MAX_PROFILE_KBPS:
            raise CommandValidationError(f"kbps profil tidak valid: {kbps!r}")
        if direction == "upload":
            profile = za.validate_profile_name(f"{name}_UP")
            commands = ["gpon", f"profile tcont {profile} type 5 fixed 64 assured 64 maximum {kbps}", "exit"]
        else:
            profile = za.validate_profile_name(f"{name}_DN")
            commands = ["gpon", f"profile traffic {profile} sir {kbps} pir {kbps}", "exit"]
        async with self._open_cli() as cli:
            return await self._send_config(cli, commands, persist=True)

    async def list_traffic_profiles(self) -> list[TrafficProfile]:
        # `show gpon profile tcont/traffic` menjawab 0,6 detik di
        # TGR; jalur lama `show running-config | include ...`
        # memaksa perangkat membangun konfigurasi penuh dua kali
        # (157 detik lebih per bacaan, timeout 120 detik selalu
        # kalah di OLT besar, kasus TGR 2026-12-05). Include hanya
        # cadangan bila perintah gpon ditolak firmware.
        async with self._open_cli() as cli:
            up = await self._read(cli, "show gpon profile tcont",
                                  read_timeout=60)
            if is_error_output(up or "", ZTE_ERROR_PATTERNS):
                up = await self._read(
                    cli, "show running-config | include profile tcont",
                    read_timeout=300)
                _raise_on_cli_error("show running-config | include profile tcont", up)
                profiles = _parse_traffic_profiles(up)
            else:
                profiles = _parse_gpon_tcont_profiles(up)
            dn = await self._read(cli, "show gpon profile traffic",
                                  read_timeout=60)
            if is_error_output(dn or "", ZTE_ERROR_PATTERNS):
                dn = await self._read(
                    cli, "show running-config | include profile traffic",
                    read_timeout=300)
                _raise_on_cli_error("show running-config | include profile traffic", dn)
                profiles += _parse_traffic_profiles(dn)
            else:
                profiles += _parse_gpon_traffic_profiles(dn)
        return _dedupe_profiles(profiles)

    async def list_pon_ports(self) -> list[PonPortInfo]:
        ports: list[PonPortInfo] = []
        # ifName dulu: di C320 produksi ifDescr port GPON berisi deskripsi
        # operator ("OTB-A.6-..."), bukan nama antarmuka, sehingga jalur
        # ifDescr saja selalu kosong dan setiap siklus jatuh ke sesi CLI
        # tambahan (termasuk scan unconfigured tiap menit). ifName tetap
        # "gpon_1/2/1" (terverifikasi WNG 2026-12-02, sama seperti
        # fetch_pon_oper_states).
        try:
            if_name_rows = await self._snmp.bulkwalk(OID_IF_NAME)
        except Exception:
            if_name_rows = []  # SNMP gagal: jatuh ke fallback CLI (R4)
        for oid, value in if_name_rows:
            m = _PON_IF_NAME_RE.match(_snmp_text(value).lower())
            if not m:
                continue
            slot, port = _safe_int(m.group(1)), _safe_int(m.group(2))
            if slot is None or port is None or not _valid_position(
                    slot, port, max_slot=self.MAX_SLOT):
                continue
            ports.append(PonPortInfo(slot=slot, port=port, ifindex=_ifindex_of(oid)))
        if ports:
            return ports
        try:
            if_descr_rows = await self._snmp.bulkwalk(OID_IF_DESCR)
        except Exception:
            if_descr_rows = []
        for oid, value in if_descr_rows:
            descr = str(value)
            if not descr.startswith("gpon-olt_"):
                continue
            try:
                slot, port = _parse_slot_port(descr)
            except ValueError:
                continue  # ifDescr berawalan gpon-olt_ tapi bentuknya rusak: lewati
            if not _valid_position(slot, port, max_slot=self.MAX_SLOT):
                continue
            ports.append(PonPortInfo(slot=slot, port=port, ifindex=_ifindex_of(oid)))
        if ports:
            return ports
        # BUG NYATA (OLT SBI C300, read-only 2026-10-24): seluruh ifDescr kosong, jadi
        # tak satu pun PON terbaca lewat SNMP dan pon_ports tidak pernah terisi. Fallback
        # CLI: posisi PON dari `show gpon onu state`, ifindex dihitung (encode_pon_ifindex).
        async with self._open_cli() as cli:
            state_out = await self._read(cli, "show gpon onu state", read_timeout=120)
        # %Error pada fallback bukan "tidak ada PON": daftar kosong
        # yang sukses palsu membuat PON tidak pernah terisi tanpa
        # sebab tercatat (D-P5).
        _raise_on_cli_error("show gpon onu state", state_out)
        return [
            PonPortInfo(slot=slot, port=port, ifindex=encode_pon_ifindex(slot, port))
            for slot, port in sorted(
                {(s.slot, s.port) for s in _parse_onu_state(
                    state_out, max_slot=self.MAX_SLOT)})
        ]

    async def fetch_pon_oper_states(self) -> dict[tuple[int, int], str]:
        """ifOperStatus per PON: ifName memetakan ifindex -> gpon_<rack>/<slot>/<port>,
        lalu ifOperStatus memberi 1=up / selain itu down. ifName (bukan ifDescr)
        karena di C320 produksi ifDescr port GPON berisi deskripsi operator
        ("OTB-A.6-..."), sedangkan ifName tetap nama antarmuka; terverifikasi
        read-only di OLT WNG 2026-12-02. ifDescr hanya cadangan bila walk
        ifName kosong (firmware lama yang menaruh nama di ifDescr).
        Best-effort: SNMP gagal -> {} (pemanggil membiarkan oper_state lama,
        bukan menimpa dengan None). Bukan bagian interface OltDriver;
        sync_service memanggilnya lewat getattr."""
        try:
            name_rows = await self._snmp.bulkwalk(OID_IF_NAME)
            oper_rows = await self._snmp.bulkwalk(OID_IF_OPER_STATUS)
        except Exception:
            logger.warning("fetch_pon_oper_states: walk SNMP gagal", exc_info=True)
            return {}
        out = _parse_pon_oper_states(name_rows, oper_rows, max_slot=self.MAX_SLOT)
        if not out:
            # Fallback ifDescr berdasarkan HASIL pemetaan kosong,
            # bukan walk ifName kosong: firmware dengan bentuk
            # ifName lain mengembalikan baris yang tidak terpetakan,
            # dan jalur ifDescr masih bisa bekerja (pola
            # list_pon_ports, temuan putaran 56).
            try:
                descr_rows = await self._snmp.bulkwalk(OID_IF_DESCR)
            except Exception:
                descr_rows = []
            if descr_rows:
                out = _parse_pon_oper_states(descr_rows, oper_rows, max_slot=self.MAX_SLOT)
                name_rows = descr_rows
        if not out:
            # Kosong berarti oper_state tetap NULL dan UI wajib menampilkan
            # "belum diketahui", bukan offline. Catat hitungan barisnya supaya
            # sebabnya (nama tak cocok vs walk kosong) bisa dibedakan dari log.
            logger.warning(
                "fetch_pon_oper_states: tidak ada port PON terpetakan "
                "(nama=%d baris, oper=%d baris)",
                len(name_rows), len(oper_rows),
            )
        return out

    async def list_onu_ids(self, slot: int, port: int) -> list[int]:
        # "onu <id> type <t> sn <sn>" lines match the real running-config transcripts.
        # Bentuk per-interface dijaga ketat di bawah: keluaran tanpa header
        # interface-nya sendiri gagal jujur sebagai DriverError, bukan
        # dibaca sebagai PON kosong.
        command = f"show running-config interface gpon-olt_1/{slot}/{port}"
        async with self._open_cli() as cli:
            output = await self._read(cli, command, read_timeout=120)
        # Perintah ditolak perangkat BUKAN berarti PON kosong: menjawab []
        # membuat authorize memilih index yang mungkin sudah dipakai ONU
        # hasil CLI yang belum terinventaris, lalu gagal permanen sebagai
        # konflik serial. Gagal jujur supaya job diulang/dilaporkan sebagai
        # kegagalan baca perangkat.
        if is_error_output(output, ZTE_ERROR_PATTERNS):
            from app.core.exceptions import DriverError
            raise DriverError(
                f"{command} ditolak perangkat: "
                f"{redact_secrets(output.strip()[:200])}")
        # Keluaran yang tidak terparse bukan PON kosong. Bentuk sah
        # perintah ini (transkrip asli + fixture diagnostik) selalu
        # memuat baris header interface-nya sendiri, lalu nol atau
        # lebih baris "onu <id> type ...". Header hilang berarti
        # keluaran bukan jawaban perintah ini (echo prompt saja,
        # jawaban perintah lain, bentuk firmware berubah), dan baris
        # "onu ..." yang tidak terparse berarti daftarnya terpotong
        # atau bentuknya berubah: keduanya gagal-baca eksplisit,
        # karena menjawab daftar kosong/parsial membuat authorize
        # memilih index yang mungkin sudah dipakai ONU hasil CLI
        # yang belum terinventaris.
        lines = [line.strip() for line in output.splitlines()]
        if f"interface gpon-olt_1/{slot}/{port}" not in lines:
            from app.core.exceptions import DriverError
            raise DriverError(
                f"{command} keluarannya tidak terparse: header "
                f"interface gpon-olt_1/{slot}/{port} tidak ditemukan")
        for line in lines:
            if not line.startswith("onu "):
                continue
            parts = line.split()
            # Baris sah minimal "onu <id> type <tipe> ...": baris
            # yang berhenti tepat sesudah kata "type" terpotong di
            # tengah, bukan entry utuh.
            if len(parts) < 4 or parts[2] != "type" \
                    or _bounded_int(_safe_int(parts[1]), 1, MAX_ONU_ID) is None:
                from app.core.exceptions import DriverError
                raise DriverError(
                    f"{command} keluarannya tidak terparse: baris "
                    f"{redact_secrets(line[:120])!r}")
        return _parse_onu_ids(output)

    # --- Detail ONU (PRD 3.4.6) ---------------------------------------------------

    async def fetch_onu_detail(self, slot: int, port: int, onu_id: int) -> OnuLiveDetail:
        """Baca live satu ONU untuk tab Status/Running config/Info software.

        Keempat perintah ✅ terverifikasi di NEXFIBER-CLI-REFERENCE.md ("Baca — ONU").
        `detail-info` & `attenuation` punya fallback regex yang dikonfirmasi lewat driver
        produksi ZTE C320 lain (2026-10-24); field yang masih tak cocok tetap None, bukan
        bikin job gagal.
        Satu sesi CLI untuk semua perintah (PRD 4.3: satu koneksi per OLT).
        """
        iface = f"gpon-onu_1/{slot}/{port}:{onu_id}"
        commands = [
            f"show gpon onu detail-info {iface}",
            f"show pon power attenuation {iface}",
            f"show gpon remote-onu equip {iface}",
            f"show running-config interface {iface}",
        ]
        async with self._open_cli() as cli:
            detail_out = await self._read(cli, commands[0])
            power_out = await self._read(cli, commands[1])
            equip_out = await self._read(cli, commands[2])
            config_out = await self._read(cli, commands[3], read_timeout=120)
        # %Error pada detail-info / running-config adalah kegagalan
        # baca jujur, bukan detail kosong yang sukses: tanpa cek ini
        # job refresh sukses dengan teks %Error tersimpan sebagai
        # running-config dan phase kosong yang menyamar parser gagal.
        # Atenuasi/equip yang %Error tetap ditoleransi sebagai tidak
        # terbaca (parser menghasilkan None, nilai lama dipertahankan
        # pemanggil): ONU tidak online bisa menolak bacaan optik
        # tanpa membatalkan detail yang sah.
        if is_error_output(detail_out, ZTE_ERROR_PATTERNS):
            raise DriverError(
                f"{commands[0]} ditolak perangkat (%Error)")
        if is_error_output(config_out, ZTE_ERROR_PATTERNS):
            raise DriverError(
                f"{commands[3]} ditolak perangkat (%Error)")
        detail = _parse_onu_detail_info(detail_out)
        detail.rx_power_dbm, detail.tx_power_dbm, detail.olt_rx_power_dbm = _parse_attenuation(
            power_out, detail.rx_power_dbm, detail.tx_power_dbm, detail.olt_rx_power_dbm
        )
        detail.software_version, detail.software_version_standby, detail.hardware_version = (
            _parse_equip(equip_out, detail.hardware_version, detail.software_version)
        )
        detail.running_config = config_out.strip()
        detail.raw_command = " ; ".join(commands)
        return detail

    # --- Diagnostik Detail ONU: tombol Status / Running config / Info SW -------------
    # Semua READ-ONLY. Satu sesi CLI per laporan (PRD 4.3). Perakitan teks di
    # drivers/onu_report.py (satu formatter, tidak ada versi kedua di frontend).

    async def fetch_onu_status_report(self, slot: int, port: int, onu_id: int) -> OnuReport:
        """7 blok tombol `Get Status`, urutan seperti kontrak output.

        Command ip-host / interface eth / `show mac gpon onu` dipakai (bukan wan-info /
        eth-status / `show mac gpon-onu_…` seperti aplikasi referensi) karena bentuk
        referensi terdaftar DITOLAK di NEXFIBER-CLI-REFERENCE §"Ditolak".
        `remote-onu vlan` belum tercatat di CLI-REFERENCE: kalau perangkat menolak,
        blok VLAN dirender N/A per port eth (mode/VLAN per port memang tidak
        dilaporkan), bukan data contoh.
        Perintah `remote-onu catv` dan `remote-onu voip` DIHAPUS 2026-11-30 atas
        perintah pemilik (tidak dipakai; catv selalu ditolak perangkat ini).
        `remote-onu equip` + `show onu running config` ditambah 2026-12-02
        untuk format output contoh pemilik: Vendor/HW/Detected type dari
        equip, blok PPPoE (NAT + username) dari running-config.
        """
        iface = f"gpon-onu_1/{slot}/{port}:{onu_id}"
        commands = [
            f"show pon power attenuation {iface}",
            f"show gpon onu detail-info {iface}",
            f"show gpon remote-onu ip-host {iface}",
            f"show gpon remote-onu interface eth {iface}",
            f"show gpon remote-onu vlan {iface}",
            f"show mac gpon onu {iface}",
            f"show gpon remote-onu equip {iface}",
            f"show onu running config {iface}",
        ]
        async with self._open_cli() as cli:
            # Lewat _read, bukan cli.show langsung: keluaran terpotong
            # cap transport harus gagal jujur, bukan dirender sebagai
            # laporan utuh yang diam-diam kehilangan blok terakhirnya.
            outputs = [await self._read(cli, command) for command in commands]
        attenuation, detail_info, ip_host, eth, vlan, macs, equip, running = outputs
        return OnuReport(
            view="status",
            output=onu_report.status_report(
                attenuation=attenuation, detail_info=detail_info,
                ip_host=ip_host, eth=eth, vlan=vlan, macs=macs,
                equip=equip, running=running,
            ),
            raw_command=" ; ".join(commands),
        )

    async def fetch_onu_ip_host(self, slot: int, port: int, onu_id: int) -> tuple[str, str]:
        """(laporan `show gpon remote-onu ip-host`, `show onu running config`) — sumber IP
        terbaca perangkat + pemetaan VLAN untuk tautan Detail ONU (baris Setup WAN /
        Mgmt IP). Dua perintah, satu sesi CLI, read-only."""
        iface = f"gpon-onu_1/{slot}/{port}:{onu_id}"
        async with self._open_cli() as cli:
            return (
                await self._read(cli, f"show gpon remote-onu ip-host {iface}"),
                await self._read(cli, f"show onu running config {iface}"),
            )

    async def fetch_onu_running_config(self, slot: int, port: int, onu_id: int) -> OnuReport:
        """3 blok tombol `Show running-config`, dipisah `!`.

        Output UTUH tanpa penyamaran (keputusan eksplisit user). Pemanggil wajib sudah
        memastikan role berwenang; isi blok tidak boleh ditulis ke log/DB.
        """
        pon = f"1/{slot}/{port}"
        iface = f"gpon-onu_{pon}:{onu_id}"
        commands = [
            f"show gpon onu detail-info {iface}",
            f"show running-config interface {iface}",
            f"show onu running config {iface}",
        ]
        async with self._open_cli() as cli:
            detail = await self._read(cli, commands[0])
            onu_cfg = await self._read(cli, commands[1])
            mng_cfg = await self._read(cli, commands[2])
        return OnuReport(
            view="running",
            output=onu_report.running_config_report(
                detail_info=detail, onu_iface_config=onu_cfg,
                onu_mng_config=mng_cfg, pon=pon, onu_id=onu_id,
            ),
            raw_command=" ; ".join(commands),
        )

    async def fetch_onu_software_report(self, slot: int, port: int, onu_id: int) -> OnuReport:
        """2 blok tombol `Info SW` + baris Region 1/2 (tidak tersedia via CLI, ditulis
        apa adanya sebagai "tidak dilaporkan perangkat", bukan angka tebakan).
        """
        iface = f"gpon-onu_1/{slot}/{port}:{onu_id}"
        commands = [
            f"show gpon remote-onu equip {iface}",
            f"show gpon remote-onu capability {iface}",
        ]
        async with self._open_cli() as cli:
            equip = await self._read(cli, commands[0])
            capability = await self._read(cli, commands[1])
        return OnuReport(
            view="software",
            output=onu_report.software_report(equip=equip, capability=capability),
            raw_command=" ; ".join(commands),
        )

    async def set_onu_vlan(self, slot: int, port: int, onu_id: int, old_vlan: int | None,
                           new_vlan: int) -> DriverResult:
        """NEXFIBER-CLI-REFERENCE "Ubah — VLAN ONU" (status: 🔧 produksi).
        Urutannya dari driver produksi SmartOLT dan berjalan sebagai job
        produksi set_onu_vlan/modify profil.

        Idempoten (jalan dua kali aman, audit kinerja putaran kedua):
        - Semua perintah `no ...` bersifat absent-toleran (absent_ok):
          kegagalan parsial percobaan pertama (service-port/flow lama
          sudah terhapus, langkah sesudahnya gagal) tidak membuat retry
          berhenti selamanya pada penghapusan yang targetnya sudah
          tidak ada.
        - old == new (jalan kedua sesudah sukses pertama, DB sudah
          mencatat VLAN baru): blok pon-onu-mng dilewati utuh. Menghapus
          lalu menulis ulang flow yang sama adalah churn berisiko —
          `no flow` menghapus definisi flow dan penulisan ulangnya bisa
          dijawab 63953 (zte_onu_actions.build_attached_vlans) —
          padahal keadaan tujuan sudah tercapai. Blok service-port
          tetap dikirim ulang: pola `no service-port` + tulis ulang
          terbukti idempoten di ONU uji (build_attached_vlans).
        """
        za.validate_vlan(new_vlan)
        if old_vlan is not None:
            za.validate_vlan(old_vlan)
        onu_iface = f"gpon-onu_1/{slot}/{port}:{onu_id}"
        async with self._open_cli() as cli:
            # Upsert Setup WAN: keadaan perangkat yang menentukan.
            # Bagian yang sudah menunjuk VLAN tujuan tidak disentuh;
            # catatan DB (old_vlan) hanya cadangan bila keadaan
            # perangkat tidak terbaca.
            running = await self._read_onu_state(cli, onu_iface)
            iface_state, mng_state = parse_onu_running_state(running)
            if iface_state is None or mng_state is None:
                removals = ["no service-port 1"]
                commands = [
                    f"interface {onu_iface}",
                    "no service-port 1",
                    f"service-port 1 vport 1 user-vlan {new_vlan} vlan {new_vlan}",
                    "exit",
                ]
                if old_vlan != new_vlan:
                    commands.append(f"pon-onu-mng {onu_iface}")
                    if old_vlan is not None:
                        removals += [f"no flow 1 pri 0 vlan {old_vlan}",
                                     f"no vlan-filter iphost 1 pri 0 vlan {old_vlan}"]
                        commands += [f"no flow 1 pri 0 vlan {old_vlan}",
                                     f"flow 1 pri 0 vlan {new_vlan}",
                                     f"no vlan-filter iphost 1 pri 0 vlan {old_vlan}"]
                    else:
                        commands.append(f"flow 1 pri 0 vlan {new_vlan}")
                    commands += [f"vlan-filter iphost 1 pri 0 vlan {new_vlan}", "exit"]
                return await self._send_config(cli, commands, persist=True,
                                               absent_ok=frozenset(removals))
            commands = za.build_wan_vlan_upsert(
                slot, port, onu_id, new_vlan=new_vlan, old_vlan=old_vlan,
                iface_state=iface_state, mng_state=mng_state)
            if not commands:
                return DriverResult(
                    success=True, raw_command="",
                    raw_output=redact_secrets(running),
                    message="Setup WAN sudah sesuai di perangkat; "
                            "tidak ada perintah dikirim")
            removals = frozenset(c for c in commands if c.startswith("no "))
            return await self._send_config(cli, commands, persist=True,
                                           absent_ok=removals)

    async def _read_onu_state(self, cli, iface: str) -> str:
        """Dua sumber keadaan terpasang ONU dalam satu sesi.

        `show onu running config` hanya memuat stanza pon-onu-mng;
        stanza interface (tcont/gemport/service-port) ada di
        `show running-config interface`. Keduanya wajib dibaca
        sebelum upsert memutuskan perintah, kalau tidak bagian
        interface dikira belum ada dan penambahan ulang ditolak
        perangkat (66661, terbukti live 2026-12-04).
        """
        iface_cmd = f"show running-config interface {iface}"
        iface_cfg = await self._read(cli, iface_cmd)
        # %Error pada bacaan keadaan adalah kegagalan jujur, bukan
        # keadaan kosong: tanpa cek ini upsert mengira tidak ada yang
        # terpasang dan mode inactive sukses tanpa mengirim apa pun
        # (sukses palsu, putaran 44 D-P1).
        _raise_on_cli_error(iface_cmd, iface_cfg)
        mng_cmd = f"show onu running config {iface}"
        mng_cfg = await self._read(cli, mng_cmd)
        _raise_on_cli_error(mng_cmd, mng_cfg)
        return iface_cfg + "\n" + mng_cfg

    async def set_mgmt_ip_host(self, slot: int, port: int, onu_id: int, *,
                               mode: str, vlan: int | None = None,
                               ip: str | None = None,
                               netmask: str | None = None,
                               gateway: str | None = None,
                               profile: str | None = None,
                               wan_remote: bool = False) -> DriverResult:
        """IP Manajemen upsert: baca keadaan perangkat, kirim selisihnya.

        Tambahkan yang belum ada, perbarui yang berbeda, jangan sentuh
        yang sudah sama (konsep pemilik 2026-12-04). Keadaan tidak
        terbaca (stanza terpotong) jatuh ke urutan penuh lama yang
        membongkar dulu, bukan menebak dari bacaan sebagian.
        """
        iface = f"gpon-onu_1/{slot}/{port}:{onu_id}"
        async with self._open_cli() as cli:
            running = await self._read_onu_state(cli, iface)
            iface_state, mng_state = parse_onu_running_state(running)
            if iface_state is None or mng_state is None:
                commands = za.build_mgmt_ip_host(
                    slot, port, onu_id, mode=mode, vlan=vlan, ip=ip,
                    netmask=netmask, gateway=gateway, profile=profile,
                    wan_remote=wan_remote)
            else:
                commands = za.build_mgmt_ip_host_upsert(
                    slot, port, onu_id, mode=mode, vlan=vlan, ip=ip,
                    netmask=netmask, gateway=gateway, profile=profile,
                    wan_remote=wan_remote, iface_state=iface_state,
                    mng_state=mng_state)
            if not commands:
                return DriverResult(
                    success=True, raw_command="",
                    raw_output=redact_secrets(running),
                    message="IP Manajemen sudah sesuai di perangkat; "
                            "tidak ada perintah dikirim")
            tolerated = frozenset(
                c for c in commands if c.startswith("security-mgmt"))
            absent = frozenset(c for c in commands if c.startswith("no "))
            return await self._send_config(
                cli, commands, persist=True, absent_ok=absent,
                tolerated_ok=tolerated)

    async def set_onu_mode_omci(self, slot: int, port: int, onu_id: int, *,
                                onu_mode: str, wan_mode: str,
                                wan_vlan: int, old_vlan: int | None = None,
                                pppoe_username: str | None = None,
                                pppoe_password: str | None = None,
                                wan_ip: str | None = None,
                                subnet_mask: str | None = None,
                                gateway: str | None = None,
                                dns: str | None = None,
                                wan_remote: bool = False) -> DriverResult:
        """Mode ONU + Setup WAN lewat OMCI upsert.

        Sintaks L3 produksi driver SmartOLT di OLT yang sama (pppoe 1,
        ip-host 1), L2 memakai build_wan_vlan_upsert yang sudah
        terbukti. Keadaan tidak terbaca jatuh ke urutan penuh.
        """
        iface = f"gpon-onu_1/{slot}/{port}:{onu_id}"
        async with self._open_cli() as cli:
            running = await self._read_onu_state(cli, iface)
            iface_state, mng_state = parse_onu_running_state(running)
            full = iface_state is None or mng_state is None
            if full:
                commands = za.build_onu_mode_omci_full(
                    slot, port, onu_id, onu_mode=onu_mode,
                    wan_mode=wan_mode, wan_vlan=wan_vlan,
                    pppoe_username=pppoe_username,
                    pppoe_password=pppoe_password, wan_ip=wan_ip,
                    subnet_mask=subnet_mask, gateway=gateway, dns=dns,
                    wan_remote=wan_remote)
            else:
                commands = za.build_onu_mode_omci_upsert(
                    slot, port, onu_id, onu_mode=onu_mode,
                    wan_mode=wan_mode, wan_vlan=wan_vlan,
                    old_vlan=old_vlan, pppoe_username=pppoe_username,
                    pppoe_password=pppoe_password, wan_ip=wan_ip,
                    subnet_mask=subnet_mask, gateway=gateway, dns=dns,
                    wan_remote=wan_remote, iface_state=iface_state,
                    mng_state=mng_state)
            if not commands:
                return DriverResult(
                    success=True, raw_command="",
                    raw_output=redact_secrets(running),
                    message="Mode ONU sudah sesuai di perangkat; "
                            "tidak ada perintah dikirim")
            tolerated = {c for c in commands
                         if c.startswith("security-mgmt")}
            if full:
                # Urutan penuh tidak tahu entri yang sudah ada: duplikat
                # flow/vlan-filter adalah keadaan tujuan, bukan gagal.
                tolerated |= {c for c in commands
                              if c.startswith(("flow 1 pri",
                                               "vlan-filter iphost 1 pri"))}
            absent = frozenset(c for c in commands if c.startswith("no "))
            result = await self._send_config(
                cli, commands, persist=True, absent_ok=absent,
                tolerated_ok=frozenset(tolerated))
            if not result.success and "63993" in (result.raw_output or "") \
                    and any(c.startswith("pppoe 1") for c in commands):
                # 63993 unknown ME: ONT (mis. Huawei HG8145V5) tidak
                # punya ME PPPoE OMCI. SmartOLT menelan kode ini
                # sebagai benign sehingga kegagalannya senyap; di
                # sini kegagalan dilaporkan apa adanya.
                result.message = (
                    "ONT ini tidak mendukung PPPoE lewat OMCI "
                    "(OLT: 63993 unknown ME). Gunakan metode TR-069 "
                    "atau atur PPPoE dari halaman web ONU.")
            return result

    async def run_onu_commands(self, commands: list[str], *,
                               tolerated: frozenset[str] = frozenset()) -> DriverResult:
        """Blok perintah aksi ONU dari `zte_onu_actions` — satu sesi CLI, satu result.

        Terbukti di OLT TGR (ONU uji gpon-onu_1/4/1:11, 2026-10-25): `send_config_set`
        masuk `configure terminal` sendiri, jadi `commands` mulai dari `interface …`
        atau `pon-onu-mng …` tanpa `configure terminal` manual.

        Aksi langsung dari modal adalah tulis konfigurasi, jadi dikirim dengan
        persist=True (langkah `write` di akhir, lihat `_send_config`): tanpa ini
        perubahan hanya hidup di running-config. Jalur job tulis-konfigurasi
        (authorize/modify/delete/set_state/VLAN/profil/port/set_onu_vlan) kini
        juga memakai persist=True; hanya reboot yang tetap tanpa persist karena
        bukan tulis konfigurasi.
        """
        if not commands:
            # CommandValidationError permanen di worker: daftar kosong
            # adalah masukan pemanggil yang tidak sah, bukan galat
            # internal sesaat yang layak di-retry.
            raise CommandValidationError("commands kosong")
        # Perintah penghapusan (`no service-port N`, `no ssid ctrl ...`,
        # `no vlan port ...`) bersifat absent-toleran seperti set_onu_vlan:
        # target yang sudah tidak ada di perangkat (DB dan perangkat
        # bergeser, atau klik ulang sesudah kegagalan parsial) adalah
        # keadaan tujuan yang tercapai, bukan alasan menggagalkan seluruh
        # aksi selamanya. Error lain pada perintah yang sama tetap gagal.
        absent_ok = frozenset(c for c in commands if c.startswith("no "))
        async with self._open_cli() as cli:
            return await self._send_config(cli, commands, persist=True,
                                           absent_ok=absent_ok,
                                           tolerated_ok=tolerated)

    async def restore_factory(self, slot: int, port: int, onu_id: int) -> DriverResult:
        """Restore factory dijawab 501: sintaksnya belum terbukti di perangkat.

        Tidak ada perintah restore-factory ZTE di NEXFIBER-CLI-REFERENCE.md
        (yang tercatat `ont restore-factory` itu milik CDATA, sintaks
        berbeda), dan tidak ada transkrip ONU uji untuk bentuk
        `restore factory` di mode pon-onu-mng. Mengirim perintah destruktif
        karangan ke OLT produksi melanggar aturan sintaks belum terbukti
        dijawab 501; aktifkan lagi hanya sesudah ada transkrip asli dari
        ONU test (gpon-onu_1/4/1:11).
        """
        raise NotSupportedError(
            "Restore factory ZTE belum terverifikasi di perangkat uji; "
            "butuh transkrip perintah asli sebelum diaktifkan")

# Baris `show interface port-status <nama>` (format nyata ZXROS):
#      Port      hybrid  Native Negotiation  Speed  Duplex Flow-   Admin      Link
#                Status  VLAN     auto       (Mbps)        Ctrl    Status
#     gei_1/3/1      optical  1       enable     auto    full  disable activate   down
PORT_STATUS_RE = re.compile(
    r"^[ \t]*(x?gei[_-]\d+/\d+/\d+)[ \t]+(\S+)[ \t]+(\d+)[ \t]+(\S+)[ \t]+(\S+)"
    r"[ \t]+(\S+)[ \t]+(\S+)[ \t]+(\S+)[ \t]+(\S+)[ \t\r]*$",
    re.M | re.I,
)


def _parse_port_status(output: str) -> list[InterfaceStatus]:
    """Satu baris per port uplink; baris header dan error per-port diabaikan.

    PVID di luar 1..4094 berarti barisnya bukan baris status yang sah
    (kolom bergeser/keluaran rusak): baris dilewati, bukan ditampilkan
    sebagai VLAN karangan.

    Port yang sama dua kali: baris identik adalah satu status sah;
    dua baris berbeda untuk port yang sama adalah konflik dan port
    itu dikeluarkan (tidak terbaca), bukan dua baris bertentangan
    yang tampil bersamaan atau dipilihkan salah satu diam-diam."""
    by_name: dict[str, InterfaceStatus] = {}
    conflicted: set[str] = set()
    for m in PORT_STATUS_RE.finditer(output):
        pvid = _bounded_int(_safe_int(m.group(3)), 1, 4094)
        if pvid is None:
            continue
        row = InterfaceStatus(
            name=normalize_uplink_name(m.group(1)), media=m.group(2).lower(), pvid=pvid,
            auto_nego=m.group(4).lower(), speed=m.group(5).lower(), duplex=m.group(6).lower(),
            flow_ctrl=m.group(7).lower(), admin_status=m.group(8).lower(), link=m.group(9).lower(),
        )
        if row.name in conflicted:
            continue
        existing = by_name.get(row.name)
        if existing is not None and existing != row:
            conflicted.add(row.name)
            by_name.pop(row.name, None)
        else:
            by_name[row.name] = row
    return list(by_name.values())


def build_port_config_commands(port: str, auto_nego: str, speed: str | None,
                               duplex: str | None) -> list[str]:
    """Command auto-nego/speed/duplex satu port uplink; ValueError kalau input tak sah.

    Port gei tidak bisa dipaksa 10000 Mbps — perangkat menolak diam-diam, jadi ditolak
    di sini supaya tidak ada command yang terkirim.
    """
    match = UPLINK_PORT_RE.match((port or "").strip())
    if match is None:
        raise CommandValidationError("Format port tidak valid; gunakan gei_R/S/P atau xgei_R/S/P")
    name = normalize_uplink_name(port)
    if auto_nego not in ("enable", "disable"):
        raise CommandValidationError("Auto negotiation harus enable atau disable")
    if auto_nego == "enable":
        return [f"interface {name}", "negotiation auto", "exit"]
    speed = (speed or "").strip()
    duplex = (duplex or "").strip().lower()
    if speed not in PORT_SPEEDS:
        raise CommandValidationError("Speed harus 10, 100, 1000, atau 10000 Mbps")
    if match.group(1).lower() == "gei" and speed == "10000":
        raise CommandValidationError(f"Port {name} maksimal 1000 Mbps; pakai port xgei untuk 10000 Mbps")
    if duplex not in DUPLEXES:
        raise CommandValidationError("Duplex harus full atau half")
    return [f"interface {name}", "no negotiation auto", f"speed {speed}",
            f"duplex {duplex}", "exit"]


def build_authorize_create_commands(req: AuthorizeRequest) -> list[str]:
    """Blok pembuatan entry ONU. Perangkat menolak blok ini dengan
    `%Code 62391 ... The entry is existed` bila ONU sudah terdaftar —
    penolakan itu idempoten, bukan kegagalan (lihat `authorize`)."""
    # Hanya autentikasi SN yang punya sintaks terbukti di perangkat
    # uji; loid/password belum terbukti dan menjawab 501 jujur,
    # bukan diam-diam dikirim sebagai SN (putaran 44 D-P9).
    if (req.auth_type or "sn").lower() != "sn":
        raise NotSupportedError(
            f"Autentikasi ONU '{req.auth_type}' belum didukung; "
            "hanya SN yang terbukti di perangkat")
    # Tipe dan nomor seri adalah token tunggal pada perintah ini: spasi di
    # dalamnya menggeser argumen, newline menambah perintah. Serial
    # divalidasi bentuk GPON ketat yang sama dengan builder replace-sn,
    # bukan pola nama profil yang longgar: serial cacat harus gagal di
    # builder, bukan ditolak perangkat sesudah entry lama terhapus.
    sn = req.serial_number.strip().upper()
    if not re.match(r"^[A-Z0-9]{8,20}$", sn):
        raise CommandValidationError(f"Serial number tidak valid: {req.serial_number!r}")
    return [
        f"interface gpon-olt_1/{req.slot}/{req.port}",
        f"onu {req.onu_id} type {za.validate_profile_name(req.onu_type)} "
        f"sn {sn}",
        "exit",
    ]


def build_authorize_apply_commands(req: AuthorizeRequest) -> list[str]:
    """Blok penerapan konfigurasi ONU (nama/deskripsi/tcont/gemport/service-port).

    Perintah-perintah ini bisa dikirim ulang ke ONU yang sudah terdaftar,
    jadi resync menerapkannya lagi sesudah blok pembuatan dinyatakan
    entry-exists.
    """
    onu_iface = f"gpon-onu_1/{req.slot}/{req.port}:{req.onu_id}"
    commands = [f"interface {onu_iface}"]
    if req.name:
        commands.append(f"name {za.validate_cli_text(req.name, 'Nama ONU')}")
    if req.description:
        commands.append(
            f"description {za.validate_cli_text(req.description, 'Deskripsi ONU')}")
    if req.upload_profile:
        commands.append(
            f"tcont 1 profile {za.validate_profile_name(req.upload_profile)}")
        commands.append("gemport 1 tcont 1")
    if req.download_profile:
        commands.append(
            f"gemport 1 traffic-limit downstream "
            f"{za.validate_profile_name(req.download_profile)}")
    if req.vlan_id:
        za.validate_vlan(req.vlan_id)
        # Hapus dulu (absent_ok di pemanggil): retry sesudah apply
        # sukses tetapi write gagal tidak boleh berhenti permanen
        # pada service-port duplikat (D9).
        commands.append("no service-port 1")
        commands.append(
            f"service-port 1 vport 1 user-vlan {req.vlan_id} vlan {req.vlan_id}"
        )
    commands.append("exit")
    return commands


def build_authorize_apply_upsert(req: AuthorizeRequest, iface_state: dict) -> list[str]:
    """Blok penerapan authorize sebagai upsert terhadap keadaan interface.

    Tambahkan yang belum ada, perbarui yang berbeda, jangan sentuh
    yang sudah sama (konsep pemilik 2026-12-04). service-port hanya
    diganti bila VLAN-nya berbeda. Daftar kosong berarti perangkat
    sudah persis seperti diminta.
    """
    onu_iface = f"gpon-onu_1/{req.slot}/{req.port}:{req.onu_id}"
    commands: list[str] = []
    if req.name:
        name = za.validate_cli_text(req.name, "Nama ONU")
        if iface_state.get("name") != name:
            commands.append(f"name {name}")
    if req.description:
        descr = za.validate_cli_text(req.description, "Deskripsi ONU")
        if iface_state.get("description") != descr:
            commands.append(f"description {descr}")
    if req.upload_profile:
        prof = za.validate_profile_name(req.upload_profile)
        if iface_state.get("tcont", {}).get(1) != prof:
            commands.append(f"tcont 1 profile {prof}")
        if iface_state.get("gemport_tcont", {}).get(1) != 1:
            commands.append("gemport 1 tcont 1")
    if req.download_profile:
        prof = za.validate_profile_name(req.download_profile)
        if iface_state.get("gemport_downstream", {}).get(1) != prof:
            commands.append(f"gemport 1 traffic-limit downstream {prof}")
    if req.vlan_id:
        za.validate_vlan(req.vlan_id)
        sp = iface_state.get("service_port", {}).get(1)
        if sp is None:
            commands.append(
                f"service-port 1 vport 1 user-vlan {req.vlan_id} vlan {req.vlan_id}")
        elif sp != {"vport": 1, "user_vlan": req.vlan_id, "vlan": req.vlan_id}:
            commands.append("no service-port 1")
            commands.append(
                f"service-port 1 vport 1 user-vlan {req.vlan_id} vlan {req.vlan_id}")
    if not commands:
        return []
    return [f"interface {onu_iface}", *commands, "exit"]


def build_authorize_commands(req: AuthorizeRequest) -> list[str]:
    """Scope MVP otorisasi (DECISIONS "Scope authorize_onu"): onu + type + sn + tcont +
    gemport + service-port. Blok `pon-onu-mng` (flow/switchport-bind/PPPoE) sengaja TIDAK
    dikirim di sini — domainnya Detail ONU. Urutan mengikuti NEXFIBER-CLI-REFERENCE
    "Ubah — Otorisasi ONU": T-CONT dan gemport wajib sebelum `service-port`.

    Pure function supaya bisa diuji tanpa device (fixture test, bukan OLT nyata).
    Gabungan blok pembuatan + penerapan; `authorize` mengirimnya terpisah
    supaya entry-exists pada blok pembuatan tidak menghentikan penerapan.
    """
    return build_authorize_create_commands(req) + build_authorize_apply_commands(req)


_ENTRY_EXISTS_MARKERS = ("62391", "entry is existed", "re-create operation",
                         "already exist")


def _is_entry_exists(output: str) -> bool:
    """Penolakan perangkat karena entry ONU sudah ada (bentuk nyata 62391)."""
    lowered = (output or "").lower()
    return any(marker in lowered for marker in _ENTRY_EXISTS_MARKERS)

logger = logging.getLogger(__name__)


_SLOT_PORT_RE = re.compile(r"^gpon(?:-olt|-onu)?_\d+/(\d+)/(\d+)$")


def _parse_slot_port(iface: str) -> tuple[int, int]:
    # "gpon-olt_1/3/6" -> rack is always 1 in these transcripts; slot=3, port=6.
    # Bentuk lain (ifDescr rusak dari perangkat) -> ValueError yang jelas,
    # bukan IndexError dari split yang tidak terperiksa.
    m = _SLOT_PORT_RE.match((iface or "").strip())
    if m is None:
        raise ValueError(f"Nama interface PON tidak dikenal: {iface!r}")
    slot, port = _safe_int(m.group(1)), _safe_int(m.group(2))
    if slot is None or port is None:
        raise ValueError(f"Nama interface PON tidak dikenal: {iface!r}")
    return slot, port


def _ifindex_of(oid: str) -> int | None:
    try:
        value = _safe_int(str(oid).rstrip(".").rsplit(".", 1)[1])
    except IndexError:
        return None
    # ifIndex SNMP adalah int32 positif; subidentifier di atas
    # 2^31-1 dari agen rusak meledakkan kolom Integer pon_ports.
    if value is None or not 1 <= value <= 2_147_483_647:
        return None
    return value


_PON_IF_NAME_RE = re.compile(r"^gpon(?:-olt)?_\d+/(\d+)/(\d+)$")


def _parse_pon_oper_states(name_rows, oper_rows,
                           max_slot: int = MAX_SLOT) -> dict[tuple[int, int], str]:
    """Petakan hasil walk nama antarmuka + ifOperStatus menjadi {(slot, port): up/down}.

    Nama diterima dalam dua bentuk nyata: ifName "gpon_1/2/1" (C320 WNG)
    dan ifDescr "gpon-olt_1/2/1" (firmware lama). Deskripsi operator
    ("OTB-A.6-...") dan antarmuka non-GPON (gei/xgei/Mng) dilewati.
    Nilai oper boleh "1", "up(1)", atau integer 1. Baris yang tidak bisa
    dipetakan dilewati, bukan ditebak.
    """
    pon_by_ifindex: dict[int, tuple[int, int]] = {}
    conflicted_ifindex: set[int] = set()
    for oid, value in name_rows:
        name = str(value).strip().strip("'\"").lower()
        m = _PON_IF_NAME_RE.match(name)
        if not m:
            continue
        idx = _ifindex_of(oid)
        slot, port = _safe_int(m.group(1)), _safe_int(m.group(2))
        if idx is not None and slot is not None and port is not None \
                and _valid_position(slot, port, max_slot=max_slot):
            # Satu ifindex mengklaim dua PON berbeda: pemetaannya
            # ambigu, buang ifindex itu (pola duplikat bertentangan
            # parser lain), bukan nama terakhir menang.
            if idx in pon_by_ifindex and pon_by_ifindex[idx] != (slot, port):
                conflicted_ifindex.add(idx)
            else:
                pon_by_ifindex[idx] = (slot, port)
    for idx in conflicted_ifindex:
        pon_by_ifindex.pop(idx, None)
    out: dict[tuple[int, int], str] = {}
    conflicted_pon: set[tuple[int, int]] = set()
    for oid, value in oper_rows:
        idx = _ifindex_of(oid)
        key = pon_by_ifindex.get(idx) if idx is not None else None
        if key is None:
            continue
        m = re.search(r"\d+", str(value))
        if not m:
            continue
        # 1=up, 2=down, 7=lowerLayerDown; 3 testing / 4 unknown /
        # 5 dormant / 6 notPresent bukan down: lewati supaya NULL
        # tetap berarti belum diketahui (D16).
        if m.group() == "1":
            state = "up"
        elif m.group() in ("2", "7"):
            state = "down"
        else:
            continue
        # Dua ifindex terpetakan ke PON sama dengan status
        # bertentangan: status PON itu tidak diketahui jujur,
        # bukan baris terakhir menang (putaran 80).
        if key in out and out[key] != state:
            conflicted_pon.add(key)
        else:
            out[key] = state
    for key in conflicted_pon:
        out.pop(key, None)
    return out

_UNCFG_ROW_RE = re.compile(r"(?:gpon-onu_)?(\d+/\d+/\d+):\d+\s+(\S+)(?:\s+(\S+))?")
# Format asli (verifikasi live, driver SmartOLT): "gpon-onu_1/2/1:1  <SN>  <type>" —
# prefiks "gpon-onu_", bukan "gpon-olt_" seperti dugaan lama (parser lama tidak pernah
# match apa pun dari device nyata; Rx tidak ada di baris ini, ONU belum punya SNMP index).

def _parse_unconfigured(output: str, max_slot: int = MAX_SLOT) -> list[UnconfiguredOnu]:
    # Serial yang sama dua kali: baris identik adalah satu pending
    # sah; serial sama di posisi/tipe berbeda adalah konflik dan
    # serial itu dikeluarkan siklus ini (tidak terbaca) — upsert
    # pending per serial akan memilihkan posisi terakhir diam-diam
    # dan authorize bisa diarahkan ke PON yang salah.
    by_serial: dict[str, UnconfiguredOnu] = {}
    conflicted: set[str] = set()
    for line in output.splitlines():
        m = _UNCFG_ROW_RE.search(line)
        if m:
            # Posisi lewat _safe_int per komponen: token posisi
            # raksasa dari baris rusak menjadi baris dilewati, bukan
            # ValueError _parse_slot_port yang menggagalkan job
            # unconfigured tiap siklus (temuan putaran 56).
            parts = m.group(1).split("/")
            slot = _safe_int(parts[1]) if len(parts) == 3 else None
            port = _safe_int(parts[2]) if len(parts) == 3 else None
            if slot is None or port is None \
                    or not _valid_position(slot, port, max_slot=max_slot):
                continue  # posisi karangan dari baris rusak: jangan buat pending palsu
            serial = normalize_serial(m.group(2))
            if not is_valid_serial(serial):
                # Token kedua bukan serial (baris terpotong/kolom bergeser):
                # pending berserial karangan tidak akan pernah bisa
                # diotorisasi dan mengotori daftar Unconfigured.
                continue
            onu_type = m.group(3)
            if onu_type is not None and (
                    not _BASEINFO_TYPE_RE.match(onu_type)
                    or len(onu_type) > MAX_ONU_TYPE_LEN):
                # Tipe di luar bentuk/width kolom katalog: tidak
                # terbaca, serial tetap sah (pola baseinfo).
                onu_type = None
            if serial in conflicted:
                continue
            item = UnconfiguredOnu(slot=slot, port=port,
                                   serial_number=serial,
                                   onu_type=onu_type)
            existing = by_serial.get(serial)
            if existing is not None and existing != item:
                conflicted.add(serial)
                by_serial.pop(serial, None)
            else:
                by_serial[serial] = item
    return list(by_serial.values())

# Baris `show gpon onu state`: "1/6/1:7     enable       disable      DyingGasp    1(GPON)"
# (transkrip nyata OLT SBI C300, read-only 2026-10-24).
_ONU_STATE_ROW_RE = re.compile(
    r"^[^\S\n]*(\d+)/(\d+)/(\d+):(\d+)[^\S\n]+(\S+)[^\S\n]+\S+[^\S\n]+(\S+)", re.M
)
# Baris `show gpon onu baseinfo gpon-olt_<pon>`:
# "gpon-onu_1/6/1:2    HG8145V5    sn      SN:HWTC2FB2BAB2         ready"
_ONU_BASEINFO_ROW_RE = re.compile(
    r"^\s*gpon-onu_(\d+)/(\d+)/(\d+):(\d+)\s+(\S+)\s+\S+\s+SN:(\S+)", re.M
)
_GPON_SERIAL_RE = re.compile(r"^[A-Z]{4}[0-9A-Z]{8,12}$")
# Stanza `interface gpon-onu_<rack>/<slot>/<port>:<id>` di `show running-config`, isinya
# baris-baris berindentasi sampai baris tak berindentasi berikutnya (transkrip nyata
# OLT SBI C300, read-only 2026-10-24).
_ONU_IFACE_STANZA_RE = re.compile(
    r"^interface gpon-onu_(\d+)/(\d+)/(\d+):(\d+)[ \t]*(?:\n|$)((?:[ \t]+.*(?:\n|$))*)", re.M
)
_ONU_MNG_STANZA_RE = re.compile(
    r"^pon-onu-mng gpon-onu_(\d+)/(\d+)/(\d+):(\d+)[ \t]*(?:\n|$)((?:[ \t]+.*(?:\n|$))*)", re.M
)

# Baris tingkat-atas running-config yang sah mengakhiri stanza: stanza
# berikutnya, pemisah, atau prompt. Baris lain sesudah body berarti
# body terpotong (baris wrap tak berindentasi / keluaran berhenti di
# tengah stanza): stanza diperlakukan tidak terbaca, bukan terbaca
# sebagian lalu mengosongkan nilai sah (D4).
_STANZA_TERMINATOR_RE = re.compile(
    r"^(?:!|end\b|exit\b|interface\s|pon-onu-mng\s|gpon\b|vlan\s|hostname\s|"
    r"service\s|aaa\s|snmp-server\s|ntp\s|logging\s|ip\s|ipv6\s|router\s|"
    r"line\s|username\s|enable\s|configure\s|banner\s|clock\s|dhcp\s|mpls\s|"
    r"ospf\s|bgp\s|isis\s|ldp\s|access-list\s|route-map\s|prefix-list\s|"
    r"class-map\s|policy-map\s|port-channel\s|lag\s|profile\s|onu\s|\S+[#>])",
    re.I)


def _stanza_complete(output: str, match_end: int) -> bool:
    # Pindai maju baris demi baris dari match_end tanpa menyalin sisa
    # keluaran: menyalin output[match_end:] untuk tiap stanza membuat
    # parsing running-config kuadratik (ribuan stanza x sisa MB).
    pos = match_end
    end = len(output)
    while pos < end:
        nl = output.find("\n", pos)
        line = output[pos:] if nl == -1 else output[pos:nl]
        if line.strip():
            return bool(_STANZA_TERMINATOR_RE.match(line.strip()))
        if nl == -1:
            break
        pos = nl + 1
    return False  # keluaran berhenti di stanza ini: terpotong
_ONU_CFG_NAME_RE = re.compile(r"^[ \t]+name[ \t]+(\S.*)$", re.M)
_ONU_CFG_DESCR_RE = re.compile(r"^[ \t]+description[ \t]+(\S.*)$", re.M)

# Kata kunci awal baris stanza interface gpon-onu yang dikenal
# (fixture transkrip + builder). Baris body yang token pertamanya
# bukan kata kunci ini adalah lanjutan wrap baris sebelumnya (D14-7).
_IFACE_STANZA_STARTERS = frozenset({
    "name", "description", "tcont", "gemport", "service-port", "flow",
    "switchport", "veip", "traffic", "qos", "igmp", "multicast", "no",
    "shutdown",
})


def _stanza_body_wrap_suspect(body: str, starters: frozenset[str]) -> bool:
    """Body stanza memuat lanjutan wrap (D14-7).

    Terminal yang membungkus baris panjang menyisakan lanjutan
    berindentasi yang token pertamanya bukan kata kunci konfigurasi:
    nilai baris sebelumnya (nama/deskripsi/flow/pppoe) terpotong.
    Stanza seperti itu tidak terbaca (gagal-aman basi, pola yang sama
    dengan _stanza_complete) daripada mengadopsi nilai terpotong lalu
    menghitung ulang turunan deskripsi dari teks rusak.
    """
    for line in body.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.split(None, 1)[0].lower() not in starters:
            return True
    return False

_STATE_POSITION_LINE_RE = re.compile(r"^\s*\d+/\d+/\d+:\d+\b", re.M)


def _state_row_lines(output: str) -> int:
    """Jumlah baris keluaran state yang berbentuk posisi ONU.

    Dipakai penanda keutuhan snapshot: baris posisi yang gagal diparse
    penuh oleh _parse_onu_state (kolom bergeser, posisi mustahil, baris
    terpotong) tetap baris perangkat, jadi selisihnya terhadap hasil
    parse adalah baris tak ter-resolve, bukan baris yang tidak ada.
    """
    return len(_STATE_POSITION_LINE_RE.findall(output or ""))


def _raise_on_cli_error(command: str, output: str) -> None:
    """Keluaran %Error pada perintah baca adalah kegagalan jujur (D2),
    bukan hasil kosong yang sukses: snapshot parsial ber-%Error yang
    diparse sebagai utuh meng-auto-hapus ONU nyata."""
    if TRUNCATION_MARKER in (output or ""):
        # Keluaran terpotong cap transport tidak pernah snapshot utuh:
        # tanpa cek ini state terpotong terhitung unresolved=0 dan
        # auto-hapus ONU nyata terbuka.
        raise DriverError(f"{command} keluarannya terpotong melebihi batas ukuran")
    if is_error_output(output or "", ZTE_ERROR_PATTERNS):
        raise DriverError(
            f"{command} ditolak perangkat: "
            f"{redact_secrets((output or '').strip()[:200])}")


def _parse_onu_state(output: str, max_slot: int = MAX_SLOT) -> list[OnuSnapshot]:
    """`show gpon onu state` (semua PON atau satu PON) -> posisi + status + admin state.
    serial_number diisi belakangan dari baseinfo; command ini tidak memuat SN.
    """
    snapshots: list[OnuSnapshot] = []
    seen: dict[tuple[int, int, int], tuple[str, str | None]] = {}
    conflicted: set[tuple[int, int, int]] = set()
    for m in _ONU_STATE_ROW_RE.finditer(output):
        _rack, slot, port, onu_id, admin, phase = m.groups()
        key = _position_key(slot, port, onu_id, max_slot=max_slot)
        if key is None:
            # Baris berbentuk state tetapi posisinya mustahil (slot/port/id
            # di luar jangkauan perangkat): bukan baris ONU sungguhan.
            # Tanpa saringan ini fallback list_pon_ports membuat baris
            # PonPort karangan dan inventaris mengejar baseinfo PON palsu.
            continue
        status = PHASE_TEXT_TO_STATUS.get(phase.lower(), "unknown")
        admin_state = {"enable": "enabled", "disable": "disabled"}.get(admin.lower())
        previous = seen.get(key)
        if previous is not None:
            # Posisi sama dua kali: nilai sama = satu sampel; nilai
            # bertentangan = tidak ter-resolve (dikeluarkan, selisih
            # baris perangkat membuatnya unresolved) bukan last-wins.
            if previous != (status, admin_state):
                conflicted.add(key)
            continue
        seen[key] = (status, admin_state)
        snapshots.append(OnuSnapshot(
            slot=key[0], port=key[1], onu_id=key[2], serial_number="",
            status=status,
            # Token admin selain enable/disable = tidak terbaca (None):
            # menebaknya "disabled" akan menonaktifkan ONU sehat di DB
            # hanya karena kolom perangkat berubah bentuk. Sinkron
            # mempertahankan nilai lama bila None.
            admin_state=admin_state,
        ))
    if conflicted:
        snapshots = [s for s in snapshots
                     if (s.slot, s.port, s.onu_id) not in conflicted]
    return snapshots

# Fragmen nama tipe baseinfo: charset nama tipe nyata (ALL-ONT,
# HG8145V5, ONU-type-eth-4-pots-2-catv-0, ZTE-F660V5.0). Fragmen di
# luar charset itu bukan lanjutan tipe (D14-13).
_BASEINFO_TYPE_RE = re.compile(r"^[A-Za-z0-9._-]+$")
# Batas panjang tipe hasil gabungan: lebar kolom onus.onu_type dan
# batas skema katalog. Melebihi itu tipe tidak terbaca (None), serial
# tetap ter-resolve; katalog tidak dibuat dari potongan sampah.
MAX_ONU_TYPE_LEN = 50


def _parse_onu_baseinfo(
        output: str, max_slot: int = MAX_SLOT
) -> dict[tuple[int, int, int], tuple[str, str | None]]:
    """`show gpon onu baseinfo gpon-olt_<pon>` -> {(slot, port, onu_id): (SN, tipe)}.

    Nama tipe yang lebih panjang dari lebar kolom Type dipecah perangkat ke
    baris lanjutan berindentasi di bawah baris ONU-nya (transkrip nyata OLT
    WNG 2026-12-02: `ONU-type-et` + `h-4-pots-2-` + `catv-0`). Fragmen itu
    digabung kembali supaya nama tipe tersimpan utuh, bukan terpotong.
    Lanjutan yang sah sejajar persis kolom Type baris induknya dan
    bercharset nama tipe (D14-13): baris satu token berindentasi lain
    bukan fragmen tipe dan memutus penggabungan.
    """
    rows: dict[tuple[int, int, int], tuple[str | None, str | None]] = {}
    lines = output.splitlines()
    for i, line in enumerate(lines):
        m = _ONU_BASEINFO_ROW_RE.match(line)
        if not m:
            continue
        _rack, slot, port, onu_id, onu_type, serial = m.groups()
        key = _position_key(slot, port, onu_id, max_slot=max_slot)
        if key is None:
            continue
        type_col = m.start(5)
        cont_re = re.compile(rf"^ {{{type_col}}}([A-Za-z0-9._-]+)\s*$")
        for cont in lines[i + 1:]:
            cm = cont_re.match(cont)
            if not cm:
                break
            onu_type += cm.group(1)
        if not _BASEINFO_TYPE_RE.match(onu_type) or len(onu_type) > MAX_ONU_TYPE_LEN:
            onu_type = None
        elif onu_type.endswith("-"):
            # Nama tipe berakhir tanda hubung adalah fragmen wrap yang
            # lanjutannya tidak terbaca (mis. "FIBERHOME-" dari tipe
            # FiberHome yang terpotong kolom Type): bukan nama tipe
            # utuh. Perlakukan sebagai tidak terbaca supaya katalog
            # tidak dibuat dari potongan dan string lama tidak ditimpa
            # fragmen; serial tetap ter-resolve.
            onu_type = None
        # Serial perangkat bisa berhuruf campuran; bentuk kanonis
        # (huruf besar) adalah satu-satunya bentuk yang disimpan dan
        # dicari, jadi kanonikkan sejak parser.
        serial = normalize_serial(serial)
        # Bentuk serial GPON sah: 4 huruf vendor + 8 hex (D1). Baris
        # bergeser yang menghasilkan "READY"/"ZTEG12" bukan serial:
        # posisi itu tidak ter-resolve (serial None menaikkan
        # state_unresolved di pemanggil), bukan baris palsu yang
        # teradopsi lalu meng-auto-hapus baris asli.
        if not _GPON_SERIAL_RE.match(serial):
            serial = None
        if key in rows and rows[key][0] != serial:
            # Posisi sama dua serial berbeda: tidak bisa diputuskan
            # mana yang benar, tandai tidak ter-resolve.
            rows[key] = (None, rows[key][1])
        elif key in rows and rows[key][1] != onu_type:
            # Serial sama, tipe berbeda: tipe konflik tidak ter-resolve
            # (pola parser state), serial tetap sah.
            rows[key] = (serial, None)
        elif key not in rows:
            rows[key] = (serial, onu_type)
    return rows

def _parse_onu_metadata(
        output: str, max_slot: int = MAX_SLOT
) -> dict[tuple[int, int, int], tuple[str | None, str | None]]:
    """`show running-config` -> {(slot, port, onu_id): (name, description)}.

    Stanza nyata (OLT SBI C300, read-only 2026-10-24; 39/39 ONU punya kedua baris):

        interface gpon-onu_1/6/2:1
          name <teks bebas>
          description <teks bebas>
          tcont 1 profile ...

    Keduanya teks bebas yang diisi operator — TIDAK diparsing lebih jauh di sini.
    Pemetaan ke nama pelanggan/alamat ditentukan di layer sync, dan zone/splitter TIDAK
    diturunkan dari sini karena perangkat tidak punya field itu (lihat sync_service).

    Stanza ditemukan tetapi barisnya tidak ada -> "" (perangkat memang tidak
    punya nilai; sinkron boleh mengosongkan kolom DB). Stanza tidak ditemukan
    sama sekali -> posisi tidak masuk hasil, pemanggil membaca None (tidak
    terbaca; kolom DB tidak disentuh).
    """
    rows: dict[tuple[int, int, int], tuple[str | None, str | None]] = {}
    conflicted: set[tuple[int, int, int]] = set()
    for m in _ONU_IFACE_STANZA_RE.finditer(output):
        if not _stanza_complete(output, m.end()):
            continue  # stanza terpotong = tidak terbaca, bukan kosong
        _rack, slot, port, onu_id, body = m.groups()
        key = _position_key(slot, port, onu_id, max_slot=max_slot)
        if key is None:
            continue
        if _stanza_body_wrap_suspect(body, _IFACE_STANZA_STARTERS):
            continue  # lanjutan wrap: nama/deskripsi terpotong, tidak terbaca
        names = {v.strip() for v in _ONU_CFG_NAME_RE.findall(body)}
        descs = {v.strip() for v in _ONU_CFG_DESCR_RE.findall(body)}
        if len(names) > 1 or len(descs) > 1:
            # Dua baris name/description berbeda dalam satu stanza:
            # tidak bisa diputuskan mana nilai perangkat, posisi
            # tidak terbaca (turunan deskripsi tidak boleh dihitung
            # dari salah satu secara diam-diam).
            conflicted.add(key)
            continue
        # Nilai melebihi lebar kolom menjadi tidak terbaca (None),
        # bukan dipotong: baris absen tetap "" (perangkat memang
        # tidak punya nilai), nilai berlebih tidak boleh menggagalkan
        # commit inventaris.
        value = (
            _bounded_text(names.pop(), MAX_ONU_NAME_LEN) if names else "",
            _bounded_text(descs.pop(), MAX_ONU_DESCRIPTION_LEN)
            if descs else "",
        )
        if key in rows and rows[key] != value:
            # Stanza posisi sama dua kali dengan nilai berbeda:
            # ambigu, posisi tidak terbaca (pola parser state).
            conflicted.add(key)
        else:
            rows[key] = value
    for key in conflicted:
        rows.pop(key, None)
    return rows

_SP_LINE_RE = re.compile(
    r"^[ \t]*service-port\s+(\d+)\s+vport\s+\d+\s+user-vlan\s+\d+\s+vlan\s+\d+(?:[ \t]+\S.*)?$",
    re.M | re.I,
)


def _parse_onu_service_port_indices(
        output: str, max_slot: int = MAX_SLOT
) -> dict[tuple[int, int, int], list[int]]:
    """`show running-config` -> {(slot, port, onu_id): [indeks service-port]}.

    Indeks nyata diperlukan pengurangan attached-VLAN: service-port
    perangkat bisa tidak kontigu (mis. 1 dan 3), dan mencabut berdasar
    hitungan VLAN meninggalkan indeks 3 meneruskan VLAN lama. Stanza
    terpotong tidak masuk hasil (tidak terbaca, kolom DB tidak disentuh);
    stanza utuh tanpa service-port menghasilkan daftar kosong jujur.
    """
    rows: dict[tuple[int, int, int], list[int]] = {}
    conflicted: set[tuple[int, int, int]] = set()
    for m in _ONU_IFACE_STANZA_RE.finditer(output):
        if not _stanza_complete(output, m.end()):
            continue
        _rack, slot, port, onu_id, body = m.groups()
        key = _position_key(slot, port, onu_id, max_slot=max_slot)
        if key is None:
            continue
        value = [
            v for sp in _SP_LINE_RE.findall(body)
            if (v := _bounded_int(_safe_int(sp), 1, 9999)) is not None
        ]
        if key in rows and rows[key] != value:
            # Stanza duplikat berindeks berbeda: daftar service-port
            # posisi itu tidak terbaca, bukan daftar terakhir menang
            # (pengurangan VLAN terpasang berdasar daftar salah bisa
            # mencabut service-port yang masih dipakai).
            conflicted.add(key)
        else:
            rows[key] = value
    for key in conflicted:
        rows.pop(key, None)
    return rows


def _mng_stanzas(output: str, max_slot: int = MAX_SLOT):
    """(slot, port, onu_id, isi) tiap stanza `pon-onu-mng` di `show running-config`.

    Stanza berlalu wrap (lanjutan berindentasi bukan kata kunci mng)
    dilewati sebagai tidak terbaca (D14-7): nilai flow/pppoe/ip-host
    yang terpotong tidak boleh diadopsi atau dianggap dicabut.

    Posisi yang sama muncul dua kali dengan isi berbeda adalah
    keluaran ambigu: posisi itu tidak terbaca sama sekali (pola
    parser state/baseinfo), bukan stanza terakhir menang diam-diam
    lalu PPPoE/WAN diadopsi atau dicabut dari stanza yang salah.
    Duplikat ber-isi identik tetap satu stanza sah.
    """
    bodies: dict[tuple[int, int, int], str] = {}
    conflicted: set[tuple[int, int, int]] = set()
    for m in _ONU_MNG_STANZA_RE.finditer(output):
        if not _stanza_complete(output, m.end()):
            continue
        _rack, slot, port, onu_id, body = m.groups()
        key = _position_key(slot, port, onu_id, max_slot=max_slot)
        if key is None:
            continue
        if _stanza_body_wrap_suspect(body, onu_report.MNG_STANZA_STARTERS):
            continue
        if key in bodies and bodies[key] != body:
            conflicted.add(key)
        else:
            bodies[key] = body
    for key, body in bodies.items():
        if key not in conflicted:
            yield key[0], key[1], key[2], body

def _parse_onu_pppoe(
        output: str, max_slot: int = MAX_SLOT
) -> dict[tuple[int, int, int], tuple[str, str | None]]:
    """`show running-config` -> {(slot, port, onu_id): (user, password)} dari stanza
    `pon-onu-mng` (baris `pppoe N ... user U password P`). ONU tanpa PPPoE tidak ada di hasil."""
    from app.drivers.onu_report import parse_pppoe

    rows: dict[tuple[int, int, int], tuple[str, str | None]] = {}
    for slot, port, onu_id, body in _mng_stanzas(output, max_slot=max_slot):
        found = parse_pppoe(body)
        if found:
            rows[(slot, port, onu_id)] = found
    return rows

def _parse_onu_wan_vlan(output: str, max_slot: int = MAX_SLOT) -> dict[tuple[int, int, int], int]:
    """`show running-config` -> {(slot, port, onu_id): VLAN WAN} dari `flow 1 ... vlan N`
    di stanza `pon-onu-mng`. ONU tanpa baris itu tidak ada di hasil (bukan 0/None palsu)."""
    from app.drivers.onu_report import parse_wan_vlan

    rows: dict[tuple[int, int, int], int] = {}
    for slot, port, onu_id, body in _mng_stanzas(output, max_slot=max_slot):
        vlan = parse_wan_vlan(body)
        if vlan is not None:
            rows[(slot, port, onu_id)] = vlan
    return rows


def parse_snmp_communities(output: str) -> tuple[str | None, str | None]:
    """(community baca, community tulis) dari teks konfigurasi ZTE.

    Baris sah berbentuk `snmp-server community <nama> ro|rw` (boleh
    diikuti opsi view/acl sesudahnya). Community terenkripsi
    (`snmp-server community encrypt ...`) tidak bisa dipakai apa
    adanya dan dilewati jujur. Bila hanya rw yang ada, rw dipakai
    sebagai baca juga (community rw memang bisa membaca); bila
    hanya ro, tulis None.

    Baris harus diawali perintahnya (spasi tepi boleh): teks bebas
    yang memuat frasa yang sama di tengah baris (deskripsi
    antarmuka/pelanggan pada running-config penuh, baris negasi
    `no snmp-server community ...`, komentar) bukan konfigurasi
    community aktif dan tidak boleh terbaca sebagai community.
    """
    read_list, write_list = parse_snmp_community_lists(output)
    read_community = read_list[0] if read_list else None
    write_community = write_list[0] if write_list else None
    return read_community or write_community, write_community


def parse_snmp_community_lists(
        output: str) -> tuple[list[str], list[str]]:
    """Semua community (baca, tulis) dari teks konfigurasi, urut kemunculan.

    Bentuk baris dan aturan mode sama persis parse_snmp_communities;
    daftar penuh dipakai ensure untuk mengenali community yang baru
    dibuat di antara community lain yang sudah ada di perangkat.
    """
    read_list: list[str] = []
    write_list: list[str] = []
    # Mode ro/rw tidak selalu tepat sesudah nama: perangkat nyata
    # menulis `snmp-server community <nama> view allview rw`
    # (terbukti OLT WNG 2026-12-05), jadi mode dicari sebagai token
    # ro/rw pertama sesudah nama pada baris yang sama. Token mode
    # wajib berdiri sendiri (bukan bagian nama view/acl bertanda
    # hubung seperti `rw-list` atau `ro-view`): \b saja menghitung
    # "rw" pada `acl rw-list ro` sebagai mode tulis padahal mode
    # baris itu ro.
    for match in re.finditer(
            r"^[ \t]*snmp-server\s+community\s+(?!encrypt\b)(\S+)"
            r"[^\n]*?(?<![\w-])(ro|rw)(?![\w-])",
            output or "", re.IGNORECASE | re.MULTILINE):
        name, mode = match.group(1), match.group(2).lower()
        target = write_list if mode == "rw" else read_list
        if name not in target:
            target.append(name)
    return read_list, write_list


OID_SYS_DESCR = "1.3.6.1.2.1.1.1"
# Nama papan ZTE (3902.1015): tabel papan selalu terisi pada OLT
# berjalan, jadi walk-nya membuktikan view community mencakup
# subtree enterprise ZTE, bukan hanya MIB-2 (NEXFIBER-SNMP-OID.md).
OID_BOARD_NAME = "1.3.6.1.4.1.3902.1015.2.1.1.3.1.4"


_SNMP_VIEW_NAME_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]*$")


def parse_snmp_view(output: str) -> str | None:
    """Nama view SNMP yang mencakup subtree 1.3, bila sudah ada.

    View yang mencakup 1.3 melihat seluruh MIB yang dipakai
    Nexfiber (IF-MIB, MIB ZTE 3902); subtree 1.3.6.1 mencakup MIB
    yang sama dan diterima juga. Nama dikembalikan apa adanya dari
    perangkat (huruf besar/kecil dipertahankan) supaya perintah
    community merujuk view yang benar-benar ada, tetapi hanya bila
    bentuknya nama view yang sah: nama dari keluaran perangkat
    disisipkan ke perintah CLI, jadi token berkarakter aneh
    (mis. pemisah perintah) tidak boleh lolos menjadi perintah.
    """
    for match in re.finditer(
            r"snmp-server\s+view\s+(\S+)\s+1\.3(?:\.6\.1)?\s+included\b",
            output or "", re.IGNORECASE):
        name = match.group(1)
        if _SNMP_VIEW_NAME_RE.match(name):
            return name
    return None


def _generate_community() -> str:
    """Community acak 20 karakter alfanumerik (tanpa spasi)."""
    import secrets
    import string

    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(20))


def build_snmp_community_commands(
        read_community: str, write_community: str,
        view: str | None) -> list[str]:
    """Perintah config membuat community baca+tulis pada view 1.3.

    View dibuat hanya bila belum ada yang mencakup 1.3; community
    selalu merujuk view itu supaya Nexfiber bisa membaca seluruh
    MIB yang dibutuhkannya, bukan view bawaan yang sempit.
    """
    commands: list[str] = []
    if view is None or not _SNMP_VIEW_NAME_RE.match(view):
        view = "allview"
        commands.append(f"snmp-server view {view} 1.3 included")
    commands.append(
        f"snmp-server community {read_community} view {view} ro")
    commands.append(
        f"snmp-server community {write_community} view {view} rw")
    return commands


def _parse_onu_management_ips(
    output: str, max_slot: int = MAX_SLOT,
) -> dict[tuple[int, int, int], list[tuple[int, str, str | None]]]:
    """Semua kandidat flow ber-ip-host; pemilihan VLAN management dilakukan saat sync.

    Stanza terbaca tetapi parse ambigu (bentuk ip-host tidak dikenal) -> posisi
    tidak masuk hasil (sinkron membaca None = tidak disentuh). Stanza terbaca
    dan memang tidak ada pasangan gemport/flow/ip-host -> [] (sinkron boleh
    mengosongkan kolom IP).
    """
    from app.drivers.onu_report import _GEM_FLOW_RE, _IPHOST_RE, parse_management_ip

    rows = {}
    for slot, port, onu_id, body in _mng_stanzas(output, max_slot=max_slot):
        found = parse_management_ip(body)
        if found is not None:
            rows[(slot, port, onu_id)] = found
        elif not _IPHOST_RE.search(body) and not _GEM_FLOW_RE.search(body):
            rows[(slot, port, onu_id)] = []
    return rows


def _unique_or_none(pairs) -> dict | None:
    """Peta kunci ke nilai dari pasangan (kunci, nilai); duplikat
    identik tetap satu nilai, kunci yang sama dengan nilai berbeda
    adalah ambigu dan mengembalikan None (keadaan tidak terbaca),
    pola konflik parser inventaris."""
    out: dict = {}
    for key, value in pairs:
        if key in out and out[key] != value:
            return None
        out[key] = value
    return out


def parse_onu_running_state(output: str) -> tuple[dict | None, dict | None]:
    """Keadaan terpasang satu ONU dari `show onu running config`.

    Mengembalikan (iface_state, mng_state) untuk stanza pertama yang
    terbaca utuh. Header interface gpon-onu yang absen berarti
    keadaan tidak terbaca (None): ONU terdaftar selalu punya stanza
    interface, jadi ketiadaannya menandakan bacaan gagal/sebagian,
    bukan keadaan kosong; pemanggil jatuh ke urutan penuh lama
    (kontrak DECISIONS.md Mgmt IP upsert). Stanza pon-onu-mng yang
    absen dengan interface terbaca berarti memang belum ada
    konfigurasi mng ({}). Stanza terpotong/wrap berarti tidak
    diketahui (None) supaya pemanggil tidak menebak dari bacaan
    sebagian. Dipakai builder upsert: tambahkan yang belum ada,
    perbarui yang berbeda, jangan sentuh yang sudah sama.
    """
    iface: dict | None = None
    # Stanza yang sama dua kali dalam bacaan satu ONU adalah
    # keluaran ambigu: keadaan tidak terbaca (None) supaya builder
    # jatuh ke urutan penuh, bukan stanza pertama menang diam-diam.
    iface_matches = list(_ONU_IFACE_STANZA_RE.finditer(output))
    m = iface_matches[0] if len(iface_matches) == 1 else None
    if m:
        if not _stanza_complete(output, m.end()) or _stanza_body_wrap_suspect(
                m.group(5), _IFACE_STANZA_STARTERS):
            iface = None
        else:
            body = m.group(5)
            # Duplikat bertentangan di dalam satu stanza (dua tcont 1
            # berbeda, dua name berbeda) tidak boleh diselesaikan
            # first/last-wins: builder upsert bisa mengira keadaan
            # sudah sama menurut klaim yang salah lalu melewati
            # perintah yang perlu. Konflik apa pun membuat keadaan
            # stanza ini tidak terbaca (None), sama seperti stanza
            # ganda di atas (putaran 80).
            names = {v.strip() for v in _ONU_CFG_NAME_RE.findall(body)}
            descrs = {v.strip() for v in _ONU_CFG_DESCR_RE.findall(body)}
            tcont = _unique_or_none(
                (n, p) for i, p in re.findall(
                    r"^\s*tcont\s+(\d+)\s+profile\s+(\S+)", body, re.M)
                if (n := _safe_int(i)) is not None)
            gemport_tcont = _unique_or_none(
                (n, t_n) for i, t in re.findall(
                    r"^\s*gemport\s+(\d+)\s+tcont\s+(\d+)\s*$", body, re.M)
                if (n := _safe_int(i)) is not None
                and (t_n := _safe_int(t)) is not None)
            gemport_downstream = _unique_or_none(
                (n, p) for i, p in re.findall(
                    r"^\s*gemport\s+(\d+)\s+traffic-limit\s+downstream\s+(\S+)",
                    body, re.M)
                if (n := _safe_int(i)) is not None)
            service_port = _unique_or_none(
                (n, {"vport": vp_n, "user_vlan": uv_n, "vlan": v_n})
                for i, vp, uv, v in re.findall(
                    r"^\s*service-port\s+(\d+)\s+vport\s+(\d+)\s+"
                    r"user-vlan\s+(\d+)\s+vlan\s+(\d+)", body, re.M)
                if (n := _safe_int(i)) is not None
                and (vp_n := _safe_int(vp)) is not None
                and (uv_n := _safe_int(uv)) is not None
                and (v_n := _safe_int(v)) is not None)
            if len(names) > 1 or len(descrs) > 1 or tcont is None \
                    or gemport_tcont is None \
                    or gemport_downstream is None \
                    or service_port is None:
                iface = None
            else:
                iface = {
                    "name": names.pop() if names else None,
                    "description": descrs.pop() if descrs else None,
                    "tcont": tcont,
                    "gemport_tcont": gemport_tcont,
                    "gemport_downstream": gemport_downstream,
                    "service_port": service_port,
                }
    mng: dict | None = {}
    mng_matches = list(_ONU_MNG_STANZA_RE.finditer(output))
    if len(mng_matches) > 1:
        mng = None  # stanza mng ganda: ambigu, sama seperti iface di atas
    m = mng_matches[0] if len(mng_matches) == 1 else None
    if m:
        if not _stanza_complete(output, m.end()) or _stanza_body_wrap_suspect(
                m.group(5), onu_report.MNG_STANZA_STARTERS):
            mng = None
        else:
            body = m.group(5)
            # Parser bersama onu_report: kedua bentuk render
            # ip-host terbaca sama di jalur upsert dan jalur
            # kandidat IP manajemen inventaris. Duplikat
            # bertentangan membuat keadaan mng tidak terbaca,
            # sama seperti stanza iface di atas (putaran 80).
            ip_host = _unique_or_none(
                (host_no, onu_report.parse_ip_host_value(rest))
                for i, rest in re.findall(
                    r"^\s*ip-host\s+(\d+)\s+(.*)$", body, re.M)
                if (host_no := _safe_int(i)) is not None)
            security = _unique_or_none(
                (sec_no, (mode or "forward").lower())
                for i, mode in re.findall(
                    r"security-mgmt\s+(\d+)\s+state\s+enable"
                    r"(?:\s+mode\s+(forward|discard))?"
                    r"(?:\s+ingress-type\s+wan)?\s+protocol", body, re.I)
                if (sec_no := _safe_int(i)) is not None)
            # flow/vlan-filter bisa memuat beberapa entri pri/vlan
            # (flow 1 WAN + VLAN terpasang): simpan daftar, bukan satu
            # nilai yang tertimpa entri terakhir.
            flow_pri_vlan: dict[int, list[tuple[int, int]]] = {}
            for i, p, v in re.findall(
                    r"^\s*flow\s+(\d+)\s+pri\s+(\d+)\s+vlan\s+(\d+)", body, re.M):
                flow_no, pri_no, vlan_no = _safe_int(i), _safe_int(p), _safe_int(v)
                if flow_no is None or pri_no is None or vlan_no is None:
                    continue
                flow_pri_vlan.setdefault(flow_no, []).append((pri_no, vlan_no))
            vlan_filter: dict[int, list[tuple[int, int]]] = {}
            for i, p, v in re.findall(
                    r"^\s*vlan-filter\s+iphost\s+(\d+)\s+pri\s+(\d+)\s+vlan\s+(\d+)",
                    body, re.M):
                host_no, pri_no, vlan_no = _safe_int(i), _safe_int(p), _safe_int(v)
                if host_no is None or pri_no is None or vlan_no is None:
                    continue
                vlan_filter.setdefault(host_no, []).append((pri_no, vlan_no))
            flow_switch = _unique_or_none(
                (n, s) for i, s in re.findall(
                    r"^\s*flow\s+(\d+)\s+switch\s+(\S+)", body, re.M)
                if (n := _safe_int(i)) is not None)
            flow_mode = _unique_or_none(
                (n, mode.strip()) for i, mode in re.findall(
                    r"^\s*flow\s+mode\s+(\d+)\s+(.*)$", body, re.M)
                if (n := _safe_int(i)) is not None)
            gemport_flow = _unique_or_none(
                (n, f_n) for i, f in re.findall(
                    r"^\s*gemport\s+(\d+)\s+flow\s+(\d+)", body, re.M)
                if (n := _safe_int(i)) is not None
                and (f_n := _safe_int(f)) is not None)
            switchport_bind_iphost = _unique_or_none(
                (n, s) for s, i in re.findall(
                    r"^\s*switchport-bind\s+(\S+)\s+iphost\s+(\d+)", body, re.M)
                if (n := _safe_int(i)) is not None)
            vlan_filter_mode = _unique_or_none(
                (n, mode.strip()) for i, mode in re.findall(
                    r"^\s*vlan-filter-mode\s+iphost\s+(\d+)\s+(.*)$", body, re.M)
                if (n := _safe_int(i)) is not None)
            pppoe = _unique_or_none(
                (n, {"nat": nat.lower() == "enable",
                     "user": user, "password": password})
                for i, nat, user, password in re.findall(
                    r"^\s*pppoe\s+(\d+)\s+nat\s+(\w+)\s+user\s+(\S+)"
                    r"(?:\s+password\s+(\S+))?", body, re.M)
                if (n := _safe_int(i)) is not None)
            if ip_host is None or security is None \
                    or flow_switch is None or flow_mode is None \
                    or gemport_flow is None \
                    or switchport_bind_iphost is None \
                    or vlan_filter_mode is None or pppoe is None:
                mng = None
            else:
                mng = {
                    "flow_switch": flow_switch,
                    "flow_mode": flow_mode,
                    "flow_pri_vlan": flow_pri_vlan,
                    "gemport_flow": gemport_flow,
                    "switchport_bind_iphost": switchport_bind_iphost,
                    "vlan_filter_mode": vlan_filter_mode,
                    "vlan_filter": vlan_filter,
                    "ip_host": ip_host,
                    "pppoe": pppoe,
                    "security_mgmt": security,
                    "tr069_present": bool(re.search(r"^\s*tr069-mgmt\s+", body, re.M)),
                    "tr069_locked": bool(re.search(
                        r"tr069-mgmt\s+1\s+state\s+lock", body)),
                    "tr069_acs_present": bool(re.search(
                        r"tr069-mgmt\s+1\s+acs\s+", body)),
                }
    return iface, mng


def _parse_onu_wan_remote(
        output: str, max_slot: int = MAX_SLOT
) -> dict[tuple[int, int, int], bool]:
    """Akses Remote WAN per ONU dari `security-mgmt 1` stanza pon-onu-mng:
    mode forward ingress-type wan = terbuka (True), discard = tertutup
    (False). ONU tanpa baris security-mgmt tidak masuk hasil (tidak
    diketahui, kolom DB tidak disentuh)."""
    rows: dict[tuple[int, int, int], bool] = {}
    for slot, port, onu_id, body in _mng_stanzas(output, max_slot=max_slot):
        # Perangkat merender aturan WAN tanpa `ingress-type wan`, dan
        # mode forward sebagai bawaan bahkan tanpa kata mode sama sekali
        # (terbukti live 2026-12-04 pada ONU 633: "security-mgmt 1 state
        # enable protocol web"; bacaan sesaat sesudah tulis sempat
        # menampilkan "mode forward"). Aturan LAN selalu menulis
        # ingress-type lan eksplisit di indeks 998/999, jadi indeks 1
        # tanpa ingress-type adalah aturan WAN, dan tanpa mode berarti
        # forward.
        # Dua baris security-mgmt 1 bertentangan (forward dan
        # discard) adalah ambigu: posisi itu tidak terbaca, bukan
        # baris pertama menang (putaran 80). Duplikat identik tetap
        # satu nilai sah.
        values = {
            (m.group(1) or "forward").lower() == "forward"
            for m in re.finditer(
                r"security-mgmt\s+1\s+state\s+enable"
                r"(?:\s+mode\s+(forward|discard))?"
                r"(?:\s+ingress-type\s+wan)?\s+protocol", body, re.I)
        }
        if len(values) == 1:
            rows[(slot, port, onu_id)] = values.pop()
    return rows


def _parse_vlan_summary(output: str) -> list[int]:
    """`show vlan summary`: "All created vlan num: 6" lalu baris id "1,15,19,68,100,3045".
    Rentang "10-12" juga diterima (format ZXROS yang sama saat id berurutan).
    """
    vlans: set[int] = set()
    for line in output.splitlines():
        line = line.strip()
        if not line or ":" in line or line.startswith("%") or line.endswith("#"):
            continue
        if not re.fullmatch(r"[\d,\s-]+", line):
            continue
        for token in line.replace(" ", "").split(","):
            if not token:
                continue
            if "-" in token:
                lo, _, hi = token.partition("-")
                lo_v, hi_v = _safe_int(lo), _safe_int(hi)
                if lo_v is not None and hi_v is not None:
                    # Clamp SEBELUM ekspansi rentang: keluaran perangkat
                    # rusak seperti "1-99999999" tidak boleh membuat
                    # worker membangun set raksasa dan menggantung job.
                    lo_i, hi_i = max(1, lo_v), min(4094, hi_v)
                    if lo_i <= hi_i:
                        vlans.update(range(lo_i, hi_i + 1))
            else:
                value = _safe_int(token)
                if value is not None:
                    vlans.add(value)
    return sorted(v for v in vlans if 1 <= v <= 4094)

def _parse_onu_ids(output: str) -> list[int]:
    ids: list[int] = []
    for line in output.splitlines():
        parts = line.split()
        if len(parts) >= 3 and parts[0] == "onu" and parts[2] == "type":
            onu_id = _bounded_int(_safe_int(parts[1]), 1, MAX_ONU_ID)
            if onu_id is not None:
                ids.append(onu_id)
    return ids

def _parse_onu_iface(iface: str) -> tuple[int, int, int]:
    # "gpon-onu_1/3/6:59" -> slot=3, port=6, onu_id=59.
    m = re.fullmatch(r"gpon-onu_\d+/(\d+)/(\d+):(\d+)", (iface or "").strip())
    if m is None:
        raise ValueError(f"Nama interface ONU tidak dikenal: {iface!r}")
    key = _position_key(m.group(1), m.group(2), m.group(3))
    if key is None:
        raise ValueError(f"Nama interface ONU tidak dikenal: {iface!r}")
    return key

def _kbps_after(parts: list[str], keyword: str) -> int | None:
    # "... maximum 100000" / "... pir 100000"; absent or non-numeric -> unknown, not 0.
    # Kata kunci dicari sesudah token "profile <jenis> <nama>" (indeks 3):
    # profil bernama persis "maximum"/"pir" tidak boleh membayangi kata
    # kunci sungguhan di belakangnya. Daftar token pendek (panggilan
    # langsung tanpa awalan profil) dicari utuh.
    rest = parts[3:] if len(parts) > 3 and parts[0] == "profile" else parts
    if keyword not in rest:
        return None
    value = rest[rest.index(keyword) + 1 :]
    if not value:
        return None
    # Di bawah 64 kbps bukan profil sah (skema API minimum 64): nilai 0
    # dari baris perangkat berarti tidak terbaca, bukan kecepatan 0.
    return _bounded_int(_safe_int(value[0]), 64, MAX_PROFILE_KBPS)


def _dedupe_profiles(profiles: list[TrafficProfile]) -> list[TrafficProfile]:
    """Profil (nama, arah) duplikat: identik = satu, kbps bertentangan
    = kbps tidak terbaca (None).

    Blok profil yang sama bisa muncul dua kali pada keluaran
    perangkat yang aneh, dan katalog SNMP bisa memuat dua id profil
    bernama sama. Tanpa penjaga ini konsumen memilih diam-diam
    (merge_profiles mengambil yang pertama, peta kbps adopsi
    mengambil yang terakhir) dan master profil bisa dibuat dengan
    kecepatan karangan dari salah satu klaim. kbps None adalah
    keadaan tidak terbaca yang sudah dikenal konsumen: master
    tidak dibuat dan tautan lama dipertahankan."""
    by_key: dict[tuple[str, str], TrafficProfile] = {}
    conflicted: set[tuple[str, str]] = set()
    for profile in profiles:
        key = (profile.name, profile.direction)
        if key in conflicted:
            continue
        existing = by_key.get(key)
        if existing is None:
            by_key[key] = profile
        elif existing.kbps != profile.kbps:
            conflicted.add(key)
            by_key[key] = TrafficProfile(
                name=profile.name, direction=profile.direction, kbps=None)
    return list(by_key.values())


_GPON_PROFILE_NAME_RE = re.compile(r"^Profile name\s*:\s*(\S+)\s*$")
_GPON_TCONT_ROW_RE = re.compile(
    r"^\s*(\d+)\s+(\d+)\s+(\d+)\s+(\d+)\s+\S+\s+\S+\s*$")
_GPON_TRAFFIC_ROW_RE = re.compile(r"^\s*(\d+)\s+(\d+)\s+\S+\s+\S+\s*$")


def _parse_gpon_tcont_profiles(output: str) -> list[TrafficProfile]:
    """Blok `show gpon profile tcont`:

        Profile name :SMARTOLT-40M-UP
         Type           FBW(kbps)   ABW(kbps)   MBW(kbps)   ...
          5             64          64          40000       ...

    kbps = MBW (maximum) bila terisi, selain itu ABW lalu FBW:
    type 1 hanya FBW, type 5 maximum adalah batas yang dirasakan
    pelanggan, sama dengan `maximum` di baris konfigurasi lama.
    """
    profiles: list[TrafficProfile] = []
    name: str | None = None
    for line in output.splitlines():
        m = _GPON_PROFILE_NAME_RE.match(line.strip())
        if m:
            try:
                name = za.validate_profile_name(m.group(1))
            except CommandValidationError:
                name = None
            continue
        row = _GPON_TCONT_ROW_RE.match(line)
        if row and name is not None:
            # _safe_int, bukan int() polos: token digit ribuan dari
            # keluaran rusak melewati batas konversi int Python dan
            # menggagalkan sinkron profil setiap siklus.
            fbw, abw, mbw = (_safe_int(row.group(2)), _safe_int(row.group(3)),
                             _safe_int(row.group(4)))
            kbps = _bounded_int(mbw or abw or fbw, 64, MAX_PROFILE_KBPS)
            profiles.append(TrafficProfile(name, "upload", kbps))
            name = None
    return profiles


def _parse_gpon_traffic_profiles(output: str) -> list[TrafficProfile]:
    """Blok `show gpon profile traffic`: SIR/PIR per profil.

    kbps = PIR, sama dengan `pir` di baris konfigurasi lama.
    """
    profiles: list[TrafficProfile] = []
    name: str | None = None
    for line in output.splitlines():
        m = _GPON_PROFILE_NAME_RE.match(line.strip())
        if m:
            try:
                name = za.validate_profile_name(m.group(1))
            except CommandValidationError:
                name = None
            continue
        row = _GPON_TRAFFIC_ROW_RE.match(line)
        if row and name is not None:
            profiles.append(TrafficProfile(
                name, "download",
                _bounded_int(_safe_int(row.group(2)), 64, MAX_PROFILE_KBPS)))
            name = None
    return profiles

def _parse_traffic_profiles(output: str) -> list[TrafficProfile]:
    """Lines of `show running-config | include profile tcont|traffic`:
        profile tcont PAKET20_UP type 5 fixed 64 assured 64 maximum 20000
        profile traffic PAKET20_DN sir 1000 pir 20000
    """
    profiles: list[TrafficProfile] = []
    for line in output.splitlines():
        parts = line.split()
        if len(parts) < 3 or parts[0] != "profile":
            continue
        # Nama profil adalah token yang kelak dikirim balik ke CLI dan
        # disimpan ke kolom sempit: nama yang tidak lolos
        # validate_profile_name (terlalu panjang/karakter asing dari
        # keluaran rusak) dilewati, bukan menggagalkan sinkron profil.
        try:
            name = za.validate_profile_name(parts[2])
        except CommandValidationError:
            continue
        if parts[1] == "tcont":
            profiles.append(TrafficProfile(name, "upload", _kbps_after(parts, "maximum")))
        elif parts[1] == "traffic":
            profiles.append(TrafficProfile(name, "download", _kbps_after(parts, "pir")))
    return profiles

# --- Kesehatan OLT -----------------------------------------------------------------
# Format kolom dikonfirmasi lewat driver produksi ZTE C320 lain (/var/www/smartolt.*,
# 2026-10-24), bukan dugaan dokumentasi publik lagi. `show version-running` masih belum
# punya sumber verifikasi kedua, tetap toleran: baris yang tak cocok dilewati saja.

def _as_float(token: str) -> float | None:
    try:
        value = float(token.rstrip("%"))
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def _pct(token: str) -> float | None:
    """Persen beban 0..100. Di luar itu bukan pengukuran: kolom
    Numeric(5,2) meledak pada >= 1000 dan 999% tampil sebagai beban
    karangan, jadi nilai mustahil menjawab None (tidak terbaca)."""
    return _bounded_float(_as_float(token), 0.0, 100.0)

_CARD_ROW_RE = re.compile(r"^\s*(\d+)\s+(\d+)\s+(\d+)\s+(\S.*\S)\s*$")
# Transkrip nyata (OLT SBI, 2026-10-24, read-only, lihat NEXFIBER-CLI-REFERENCE.md):
# kolom RealType/HardVer/SoftVer masing-masing BISA kosong SENDIRI-SENDIRI (tidak
# selalu bareng), dan Port tetap ada walau RealType kosong. Makanya diparse dari token
# tengah secara posisional, bukan regex kolom tetap seperti dugaan sebelumnya.

def _parse_cards(output: str, max_slot: int = MAX_SLOT) -> list[OltCard]:
    """`show card`, kolom: Rack Shelf Slot CfgType [RealType] Port [HardVer] [SoftVer] Status.

    Slot yang sama dua kali (keluaran rusak/ganda): baris identik
    adalah satu kartu sah; dua baris berbeda untuk slot yang sama
    adalah konflik dan slot itu dikeluarkan (tidak terbaca), pola
    _parse_processor — jumlah port kartu ini menggerakkan probe
    uplink per port, jadi klaim port yang bertentangan tidak boleh
    dipilihkan salah satu diam-diam."""
    by_slot: dict[int, OltCard] = {}
    conflicted: set[int] = set()
    for line in output.splitlines():
        m = _CARD_ROW_RE.match(line)
        if not m:
            continue
        rack, shelf, slot, rest = m.groups()
        slot_i = _safe_int(slot)
        if _safe_int(rack) is None or _safe_int(shelf) is None or slot_i is None:
            continue
        if slot_i in conflicted:
            continue
        tokens = rest.split()
        if len(tokens) < 2:
            continue
        # Status kartu berbentuk kata (INSERVICE/OFFLINE/online):
        # token terakhir berdigit adalah versi, bukan status (D14-6).
        # Baris terpotong tanpa kolom Status tidak boleh memfabrikasi
        # SoftVer menjadi status; token itu kembali ke ekor versi dan
        # status kosong jujur. Status alfabet tak dikenal tetap
        # diteruskan apa adanya demi format perangkat baru.
        if re.fullmatch(r"[A-Za-z][A-Za-z_-]*", tokens[-1]):
            status = tokens[-1]
            mid = tokens[:-1]
        else:
            status = None
            mid = tokens
        if not mid:
            continue
        cfg_type = mid[0]
        # Token teks dibatasi panjangnya sebelum masuk JSONB: token
        # raksasa dari keluaran rusak bukan tipe/status kartu sah.
        # CfgType numerik = kolom bergeser, bukan nama tipe.
        if len(cfg_type) > 32 or _safe_int(cfg_type) is not None:
            continue
        if status is not None and len(status) > 32:
            continue
        port_idx = next(
            (i for i, t in enumerate(mid[1:], start=1) if _safe_int(t) is not None),
            None)
        if port_idx is None:
            continue
        real_type = mid[1][:32] if port_idx == 2 else None
        port_count = _safe_int(mid[port_idx])
        if port_count is None or not (0 <= slot_i <= max_slot and port_count <= MAX_CARD_PORTS):
            # Slot/jumlah port mustahil: baris rusak (slot 0 sah: kartu
            # kontrol). Jumlah port tanpa
            # batas membuat probe uplink mengirim satu perintah CLI per
            # port karangan dan menggantung tab Uplink berjam-jam.
            continue
        versions = mid[port_idx + 1:]
        # HardVer/SoftVer hanya bisa ditetapkan posisional bila tepat
        # dua token hadir: satu token tidak bisa dibedakan hardware
        # atau software, tiga token atau lebih bentuknya tidak dikenal.
        # Selain tepat dua, keduanya kosong jujur.
        hardware_version = versions[0][:50] if len(versions) == 2 else None
        software_version = versions[1][:50] if len(versions) == 2 else None
        card = OltCard(
            slot=slot_i, cfg_type=cfg_type, real_type=real_type,
            port_count=port_count, hardware_version=hardware_version,
            software_version=software_version,
            status=status.lower() if status is not None else None,
        )
        existing = by_slot.get(slot_i)
        if existing is not None and existing != card:
            conflicted.add(slot_i)
            by_slot.pop(slot_i, None)
        else:
            by_slot[slot_i] = card
    return list(by_slot.values())

_PROCESSOR_ROW_RE = re.compile(
    r"^\s*(\d+)\s+(\d+)\s+(\d+)\s+(\d+)%\s+(\d+)%\s+(\d+)%\s+(\d+)\s+(\d+)%"
)
# Transkrip nyata (OLT SBI, 2026-10-24, read-only): Rack Shelf Slot CPU(5s) CPU(1m)
# CPU(5m) PhyMem(MB) Memory(%) — CPU "sekarang" = CPU(5s), RAM = kolom Memory terakhir.

def _parse_processor(output: str, max_slot: int = MAX_SLOT) -> dict[int, tuple[float | None, float | None]]:
    """`show processor` -> {slot: (cpu_pct, ram_pct)}."""
    load: dict[int, tuple[float | None, float | None]] = {}
    conflicted: set[int] = set()
    for line in output.splitlines():
        m = _PROCESSOR_ROW_RE.match(line)
        if not m:
            continue
        slot = _safe_int(m.group(3))
        if slot is None or not 0 <= slot <= max_slot:
            continue  # slot karangan akan menjadi kartu hantu di tab Kartu OLT
        value = (_pct(m.group(4)), _pct(m.group(8)))
        if slot in load and load[slot] != value:
            # Baris slot sama dua kali dengan beban berbeda: beban
            # slot itu tidak diketahui jujur, bukan baris terakhir
            # menang (pola parser state).
            conflicted.add(slot)
        else:
            load[slot] = value
    for slot in conflicted:
        load.pop(slot, None)
    return load

def _merge_card_load(
    cards: list[OltCard], load: dict[int, tuple[float | None, float | None]]
) -> list[OltCard]:
    for card in cards:
        card.cpu_pct, card.ram_pct = load.get(card.slot, (None, None))
    # Slot yang hanya muncul di `show processor` tetap ditampilkan, biar CPU/RAM main
    # control tidak hilang kalau parsing `show card` meleset.
    known = {c.slot for c in cards}
    for slot, (cpu, ram) in sorted(load.items()):
        if slot not in known:
            cards.append(OltCard(slot=slot, cpu_pct=cpu, ram_pct=ram))
    return sorted(cards, key=lambda c: c.slot)

def _parse_software_version(output: str) -> str | None:
    """`show version-running`: kolom nyata PhyLoc FileType VerType VerTag BuildTime
    VerLength (transkrip OLT SBI, 2026-10-24, read-only) — bukan satu baris "Version
    full name:" seperti dugaan lama. Ambil VerTag dari baris VerType=MVR pertama
    (firmware utama slot); kalau tidak ada format itu, coba pola lama sebagai fallback.
    """
    # Klaim versi yang bertentangan tidak dipilihkan diam-diam:
    # version-running memuat baris per slot, dan dua VerTag MVR
    # berbeda berarti versi OLT tidak bisa dinyatakan satu angka
    # jujur (slot berjalan versi berbeda). Tag identik berulang
    # tetap satu nilai sah. Pola yang sama untuk fallback generik.
    mvr_tags = {parts[3][:100] for line in output.splitlines()
                if len(parts := line.split()) >= 4 and parts[2] == "MVR"}
    if len(mvr_tags) == 1:
        return next(iter(mvr_tags))
    if len(mvr_tags) > 1:
        return None
    candidates = set()
    for line in output.splitlines():
        stripped = line.strip()
        if not stripped or "#" in stripped:  # "#" = prompt CLI, bukan baris data
            continue
        lowered = stripped.lower()
        if "version" in lowered or stripped.startswith("ZXA10"):
            value = stripped.split(":", 1)[1].strip() if ":" in stripped else stripped
            if value:
                candidates.add(value[:100])
    return next(iter(candidates)) if len(candidates) == 1 else None

# --- Detail ONU: parser keluaran CLI ------------------------------------------------
# UNVERIFIED: perintahnya ✅ terverifikasi di NEXFIBER-CLI-REFERENCE.md, tapi `detail-info`
# dan `attenuation` masih belum ada transkrip nyata di repo ini (equip SUDAH, lihat
# tests/fixtures/cli/zte_show_gpon_remote_onu_equip.txt, OLT SBI 2026-10-24). Parser di
# bawah mencari "Label : value" apa adanya dan melewati baris yang tidak cocok — ganti
# dengan parsing berdasarkan transkrip nyata dari ONU test sebelum dipercaya penuh.

def _kv(line: str) -> tuple[str, str] | None:
    """"Phase state        : working" -> ("phase state", "working")."""
    if ":" not in line:
        return None
    label, _, value = line.partition(":")
    label, value = label.strip().lower(), value.strip()
    return (label, value) if label and value else None

_NUMBER_PREFIX_RE = re.compile(r"^\s*([-+]?\d+(?:\.\d+)?)")


def _first_token(value: str) -> str:
    # Angka di awal nilai, satuan boleh menempel ("-22.11dBm", "1832m")
    # atau terpisah ("-22.11 dBm", "-22.106(dbm)"). Nilai aneh seperti
    # "(dbm)" saja menghasilkan "" (bukan IndexError), dan angka yang
    # muncul sesudah teks lain tidak ditebak sebagai nilai field ini.
    m = _NUMBER_PREFIX_RE.match(value or "")
    return m.group(1) if m else ""


def _dbm(value: str) -> float | None:
    # "-22.106(dbm)" / "-22.11 dBm" / "-22.11"
    try:
        number = float(_first_token(value))
    except ValueError:
        return None
    # float("nan")/float("inf") lolos dari float(): NaN tersimpan ke
    # Numeric tampil rusak, int(inf) di _meters meledak. Non-finite =
    # tidak terbaca.
    return round(number, 2) if math.isfinite(number) else None

def _rx_dbm(value: str) -> float | None:
    """Rx dari teks CLI: daya terima GPON nyata selalu negatif.

    CLI mencetak 0.00 saat tidak ada bacaan; nilai >= 0 adalah artefak
    "belum terukur" (sama seperti decoder SNMP), jadi None. Batas bawah
    -40 sama dengan decoder SNMP: di bawah itu sentinel, dan nilai
    seperti -12345 meledakkan kolom Numeric(6,2) saat disimpan. Tx
    tidak lewat sini karena daya kirim memang positif. Batas satu
    sumber di onu_report.dbm_float (D14-8/9)."""
    return onu_report.dbm_float(value, "rx")

def _tx_dbm(value: str) -> float | None:
    """Tx dari teks CLI: daya kirim laser GPON berorde 0..+5 dBm.
    Batas longgar -10..+15 menolak sentinel tanpa menolak laser sah."""
    return onu_report.dbm_float(value, "tx")

def _meters(value: str) -> int | None:
    # "1832 m" / "1.83(km)"
    try:
        number = float(_first_token(value))
    except ValueError:
        return None
    if not math.isfinite(number):
        return None
    # Token km raksasa (1e307) membuat number*1000 inf dan int(inf)
    # OverflowError: batasi sebelum konversi, bukan sesudahnya.
    if number > MAX_DISTANCE_M:
        return None
    meters = int(number * 1000) if "km" in value.lower() else int(number)
    # 0 m = belum terukur, bukan jarak fisik (sama seperti jalur SNMP).
    return _bounded_int(meters, 1, MAX_DISTANCE_M)

ONU_DETAIL_FIELDS = {
    "phase state": "phase_state",
    "onu state": "status",
    "run state": "status",
    "online duration": None,  # format jam:menit:detik tidak seragam, lihat _duration_seconds
}

_DURATION_DAYS_RE = re.compile(r"^\s*(\d+)\s*days?\b\s*(.*)$", re.I)


def _duration_seconds(value: str) -> int | None:
    """"12 day 04:31:22" / "12 days 04:31:22" / "04:31:22" -> detik.

    Format lain -> None. Total dibatasi 100 tahun: durasi mustahil dari
    keluaran rusak tidak boleh tampil sebagai lama online karangan.
    """
    days = 0
    rest = value or ""
    m = _DURATION_DAYS_RE.match(rest)
    if m:
        parsed_days = _safe_int(m.group(1))
        if parsed_days is None:
            return None
        days = parsed_days
        rest = m.group(2)
    parts = rest.strip().split(":")
    if len(parts) != 3:
        return None
    hms = [_safe_int(p.strip()) for p in parts]
    if any(v is None for v in hms):
        return None
    h, mnt, s = hms
    if mnt >= 60 or s >= 60 or days > 36_500:
        return None  # bukan jam:menit:detik yang sah; jangan karang durasi
    total = days * 86400 + h * 3600 + mnt * 60 + s
    return total if total <= 100 * 365 * 86400 else None

def _parse_onu_detail_info(output: str) -> OnuLiveDetail:
    """`show gpon onu detail-info gpon-onu_<pon>:<id>`.

    Label duplikat (D14-12): nilai sah pertama per field menang, tetapi
    nilai sah kedua yang BERBEDA membuat field tidak ter-resolve (None),
    pola yang sama dengan duplikat state inventaris (D14-4) — konflik
    tidak diselesaikan diam-diam first/last-wins, dan duplikat rusak
    tidak pernah menimpa nilai sah dengan None atau sampah.
    """
    detail = OnuLiveDetail()
    seen: dict[str, object] = {}
    conflicted: set[str] = set()

    def offer(field: str, value: object) -> None:
        if value is None or field in conflicted:
            return
        if field in seen and seen[field] != value:
            conflicted.add(field)
            seen.pop(field, None)
            return
        seen[field] = value

    # phase_state: label "phase state" adalah sumber utama; "onu state"
    # dan "run state" hanya cadangan bila label utama absen (kosakata
    # ketiganya bisa berbeda, jadi konflik dinilai per label, bukan
    # lintas label).
    phase_by_label: dict[str, str] = {}
    phase_conflicted: set[str] = set()
    for line in output.splitlines():
        pair = _kv(line)
        if pair is None:
            continue
        label, value = pair
        if any(word in label for word in ("threshold", "alarm", "limit")):
            continue  # baris ambang bukan nilai ukur
        if label in ("phase state", "onu state", "run state"):
            if label in phase_by_label and phase_by_label[label] != value:
                phase_conflicted.add(label)
                phase_by_label.pop(label, None)
            elif label not in phase_conflicted:
                phase_by_label[label] = value
        elif "online duration" in label or label == "uptime":
            offer("online_duration_s", _duration_seconds(value))
        elif "olt rx" in label:
            # Dicek sebelum pola Rx umum: label "OLT Rx optical power"
            # memuat "rx optical power" tetapi nilainya daya terima OLT,
            # bukan Rx ONU.
            offer("olt_rx_power_dbm", _rx_dbm(value))
        elif "rx optical power" in label or label == "onu rx power":
            offer("rx_power_dbm", _rx_dbm(value))
        elif "tx optical power" in label or label == "onu tx power":
            offer("tx_power_dbm", _tx_dbm(value))
        elif "temperature" in label:
            offer("temperature_c", _bounded_float(
                _dbm(value), MIN_TEMPERATURE_C, MAX_TEMPERATURE_C))
        elif "voltage" in label:
            offer("voltage_v", _bounded_float(_dbm(value), 0.0, MAX_VOLTAGE_V))
        elif label in ("onu distance", "distance", "fiber length"):
            offer("distance_m", _meters(value))
        elif "hardware version" in label:
            offer("hardware_version", value[:50])
        elif "software version" in label:
            offer("software_version", value[:50])
    for label in ("phase state", "onu state", "run state"):
        if label in phase_by_label:
            detail.phase_state = phase_by_label[label]
            break
    for field, value in seen.items():
        setattr(detail, field, value)
    return detail

def _parse_attenuation(output: str, rx: float | None, tx: float | None,
                       olt_rx: float | None) -> tuple[float | None, float | None, float | None]:
    """`show pon power attenuation`: isi hanya yang masih kosong dari detail-info.

    Parsing satu sumber di onu_report.parse_attenuation (D14-8/9), sama
    dengan tabel laporan Status: baris up/down dan 1310nm/1490nm urutan
    Rx/Tx bebas, label `OltRxOnuTx`/`OnuRxOltTx` pengisi cadangan, Tx
    OLT tidak pernah menjadi Tx ONU. Nilai dari detail-info selalu
    menang atas atenuasi.
    """
    reading = onu_report.parse_attenuation(output)
    return (
        rx if rx is not None else reading.rx,
        tx if tx is not None else reading.tx,
        olt_rx if olt_rx is not None else reading.olt_rx,
    )

def _parse_equip(output: str, hardware: str | None,
                 software: str | None = None) -> tuple[str | None, str | None, str | None]:
    """`show gpon remote-onu equip`: versi SW aktif + versi HW.

    Transkrip nyata OLT SBI (C300, 2026-10-24) tidak punya label "software version"/
    "standby version" sama sekali — field yang ada: "Version" (firmware aktif ONU) dan
    "Model"/"Equipment ID" (tipe hardware). OLT ini tidak melaporkan versi standby lewat
    command ini, jadi standby selalu None.

    Label duplikat (D14-12): nilai pertama per kelompok menang, nilai
    berbeda kedua membuat kelompok itu tidak ter-resolve (None). Label
    aktif spesifik (active/running) mengalahkan label generik
    (software version/version) tanpa peduli urutan. Equip tanpa label
    versi tidak menghapus versi dari detail-info (parameter software),
    sama seperti hardware yang sudah dilindungi.
    """
    buckets: dict[str, str] = {}
    conflicted: set[str] = set()

    def offer(bucket: str, value: str) -> None:
        value = value[:50]
        if bucket in conflicted:
            return
        if bucket in buckets and buckets[bucket] != value:
            conflicted.add(bucket)
            buckets.pop(bucket, None)
            return
        buckets[bucket] = value

    for line in output.splitlines():
        pair = _kv(line)
        if pair is None:
            continue
        label, value = pair
        if "standby" in label and "version" in label:
            offer("standby", value)
        elif ("active" in label or "running" in label) and "version" in label:
            offer("active_specific", value)
        elif label in ("software version", "sw version", "version"):
            offer("active_generic", value)
        elif "hardware version" in label or label == "hw version":
            offer("hardware_label", value)
        elif label == "model":
            offer("model", value)
    active = buckets.get("active_specific") or buckets.get("active_generic") or software
    resolved_hardware = hardware or buckets.get("hardware_label") or buckets.get("model")
    return active, buckets.get("standby"), resolved_hardware


_INTERFACE_STANZA_RE = re.compile(r"^interface\s+(x?gei[_-]\d+/\d+/\d+)\s*$", re.M | re.I)


def parse_uplink_config(config_text: str) -> dict[str, dict]:
    """Ambil description, mtu, mode, dan tagged VLAN per port uplink dari
    teks running-config. Hanya baris yang benar-benar ada di stanza yang
    dilaporkan; field tanpa baris tetap None, tidak ditebak.

    Field skalar (description/mtu/mode/pvid) yang muncul dua kali
    dengan nilai berbeda adalah konflik: field itu tidak terbaca
    (None), bukan baris terakhir menang — mode dan PVID hasil parse
    ini menentukan perintah set_vlan_ports berikutnya, jadi klaim
    mode access-vs-trunk yang bertentangan tidak boleh dipilihkan
    salah satu diam-diam. Stanza interface yang sama dua kali
    dengan isi berbeda membuat port itu tidak terbaca seluruhnya;
    stanza identik adalah satu nilai sah. Daftar VLAN tag/untag
    tetap akumulatif (banyak baris switchport vlan memang
    menambahkan VLAN)."""
    out: dict[str, dict] = {}
    conflicted_names: set[str] = set()
    matches = list(_INTERFACE_STANZA_RE.finditer(config_text or ""))
    for i, m in enumerate(matches):
        name = normalize_uplink_name(m.group(1))
        end = matches[i + 1].start() if i + 1 < len(matches) else len(config_text)
        block = config_text[m.end():end]
        entry: dict = {"description": None, "mtu": None, "mode": None,
                       "tagged_vlans": None, "untagged_vlans": None, "pvid": None}
        claims: dict[str, object] = {}
        field_conflicts: set[str] = set()

        def claim(field: str, value: object) -> None:
            if field in field_conflicts:
                return
            if field in claims and claims[field] != value:
                field_conflicts.add(field)
                entry[field] = None
                return
            claims[field] = value
            entry[field] = value

        tagged: list[int] = []
        untagged: list[int] = []
        vlan_unknown = False
        prev_was_description = False
        for line in block.splitlines():
            stripped = line.strip()
            if prev_was_description and stripped:
                # Lanjutan wrap deskripsi (token pertama bukan kata
                # kunci uplink): deskripsi terpotong, kosong jujur.
                first = stripped.split(None, 1)[0].lower()
                if first not in ("description", "mtu", "switchport", "speed",
                                 "duplex", "shutdown", "no", "negotiation"):
                    field_conflicts.add("description")
                    entry["description"] = None
            prev_was_description = stripped.startswith("description ")
            if stripped.startswith("description "):
                claim("description",
                      stripped[len("description "):].strip() or None)
            elif stripped.startswith("mtu "):
                parts = stripped.split()
                if len(parts) >= 2:
                    claim("mtu", _bounded_int(_safe_int(parts[1]), 1, 16384))
            elif stripped.startswith("switchport mode "):
                claim("mode",
                      stripped[len("switchport mode "):].strip() or None)
            elif stripped.startswith("switchport default vlan "):
                # PVID hanya dari baris default vlan; daftar untag bukan
                # PVID (port hybrid bisa punya beberapa VLAN untagged).
                claim("pvid", _bounded_int(
                    _safe_int(stripped.split()[-1]), 1, 4094))
            elif stripped.startswith("switchport vlan "):
                rest = stripped[len("switchport vlan "):].strip()
                parts = rest.split()
                if not (len(parts) >= 2 and parts[-1] in ("tag", "untag")):
                    # Baris switchport vlan tanpa tag/untag penutup
                    # (terbungkus terminal): arah daftar ini tidak
                    # diketahui, jadi kedua daftar tidak terbaca
                    # (None), bukan daftar sebagian yang diklaim utuh.
                    vlan_unknown = True
                if len(parts) >= 2 and parts[-1] in ("tag", "untag"):
                    target = tagged if parts[-1] == "tag" else untagged
                    for token in " ".join(parts[:-1]).split(","):
                        token = token.strip()
                        if "-" in token:
                            lo, _, hi = token.partition("-")
                            lo_i, hi_i = _safe_int(lo), _safe_int(hi)
                            if lo_i is None or hi_i is None:
                                continue
                            if 1 <= lo_i <= hi_i <= 4094 and hi_i - lo_i <= 4094:
                                target.extend(range(lo_i, hi_i + 1))
                        else:
                            value = _bounded_int(_safe_int(token), 1, 4094)
                            if value is not None:
                                target.append(value)
            elif stripped == "exit" or stripped == "!":
                break
        if tagged and not vlan_unknown:
            entry["tagged_vlans"] = ",".join(str(v) for v in sorted(set(tagged)))
        if untagged and not vlan_unknown:
            entry["untagged_vlans"] = ",".join(str(v) for v in sorted(set(untagged)))
        if name in conflicted_names:
            continue
        existing = out.get(name)
        if existing is not None and existing != entry:
            conflicted_names.add(name)
            out.pop(name, None)
        else:
            out[name] = entry
    return out


class ZteC320Driver(ZteGponBaseDriver):
    """ZTE ZXA10 C320: ifDescr SNMP terisi nama port uplink."""

    MODEL_NAME = "C320"
    model = "C320"
    IFDESCR_RELIABLE = True
