"""ZTE ZXA10 C300 driver (PRD 4.3), berkas terpisah penuh dari C320
(perintah pemilik 2026-12-15: benar benar terpisah). Seluruh logika
CLI dan SNMP C300 ada di berkas ini; perubahan di sini tidak
memengaruhi driver C320 di zte_c320.py, dan sebaliknya.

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
import inspect
import logging
import math
import re
import time
from collections import deque
from contextlib import AsyncExitStack
from decimal import Decimal
from fractions import Fraction

from app.core.exceptions import (
    short_repr,
    DriverError,
    NotSupportedError,
    SessionRefusedError,
    wrap_command_error,
)
from app.core.serial import is_valid_serial, normalize_serial
from app.drivers import onu_report
from app.drivers import zte_onu_actions as za
from app.drivers.base import OltDriver
from app.drivers.errors import (
    WRITE_DONE_RE,
    WRITE_OK_RE,
    ZTE_ERROR_PATTERNS,
    CommandValidationError,
    confirmation_answer,
    has_config_prompt,
    has_confirmation_prompt,
    is_absence_output,
    is_error_output,
    is_write_busy_output,
    redact_secrets,
)
from app.drivers.transport.output import cap_output, output_truncated

# Batas baca satu `write` (lihat _run_write): write perangkat
# terlama teramati 117-140 detik di TGR, jadi 240 memberi margin
# sekitar 1,7x tanpa mendekati batas keras job 1800 detik.
WRITE_READ_TIMEOUT_S = 240
from app.drivers.transport.snmp import SnmpTransport, gather_cancel_on_error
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
OID_IF_ADMIN_STATUS = "1.3.6.1.2.1.2.2.1.7"  # ifAdminStatus: 1=up, 2=down
OID_IF_HIGH_SPEED = "1.3.6.1.2.1.31.1.1.1.15"  # ifHighSpeed Mbps; kecepatan terukur port up
OID_IF_DESCR = "1.3.6.1.2.1.2.2.1.2"  # ifDescr; di C320 produksi berisi deskripsi operator port
OID_IF_NAME = "1.3.6.1.2.1.31.1.1.1.1"  # ifName, e.g. "gpon_1/2/1" (terverifikasi WNG 2026-12-02)

# Kesehatan OLT (NEXFIBER-SNMP-OID.md, ditandai terverifikasi di sana).
OID_SYS_UPTIME = "1.3.6.1.2.1.1.3"  # sysUpTime, satuan 1/100 detik
OID_OLT_TEMPERATURE = "1.3.6.1.4.1.3902.1015.2.1.3.2"
OID_SYS_NAME = "1.3.6.1.2.1.1.5"  # sysName
OID_SYS_LOCATION = "1.3.6.1.2.1.1.6"  # sysLocation
# Nama interface uplink ZTE di ifDescr: gei_1/5/1 (GE), xgei_1/5/1 (10GE).
UPLINK_PREFIXES = ("gei_", "xgei_", "gei-", "xgei-")
# Batas kewajaran posisi hasil decode index SNMP perangkat dan
# komponen nama uplink. Di luar batas ini baris/nama dianggap rusak:
# tanpa penjaga ini, ifindex di bawah basis skema menghasilkan
# slot/port negatif yang lalu dibuatkan baris PonPort karangan oleh
# sinkron (slot -3 tidak pernah ada di perangkat). Didefinisikan di
# sini (sebelum validator uplink) karena default argumen fungsi
# dievaluasi saat definisi.
MAX_SLOT, MAX_PORT, MAX_ONU_ID = 64, 64, 256

# Nama port uplink yang sah: gei_<rack>/<slot>/<port> atau xgei_... (dipakai validasi push).
# Pemisah boleh "_" maupun "-" (firmware tertentu melaporkan ifDescr "gei-1/5/1");
# nama selalu dinormalisasi ke bentuk "_" sebelum dipakai di perintah / DB.
# Digit ASCII saja ([0-9], bukan \d): \d Python menerima digit Unicode
# (mis. digit Arab) sehingga nama karangan lolos validator dan terkirim
# ke CLI apa adanya (putaran 146 D3, kelas yang sama dengan _safe_int).
UPLINK_PORT_RE = re.compile(r"^(x?gei)[_-]([0-9]+)/([0-9]+)/([0-9]+)$", re.I)

# Batas kewajaran komponen nama uplink: keluarga batas yang sama
# dengan posisi PON (_valid_position): slot/port maks 64, rack (shelf)
# maks 64. Komponen 0 atau raksasa adalah nama mustahil dari payload
# korup/keluaran perangkat rusak, bukan port yang bisa dikonfigurasi.
MAX_UPLINK_RACK = 64

# Plafon jumlah port uplink satu sasis untuk semua pembaca
# JSONB/potret (putaran 472): nama sah sendiri punya 524.288
# kombinasi rack/slot/port, jadi validasi nama saja tidak
# membatasi respons. 2.048 jauh di atas port uplink plus
# smartgroup sasis mana pun dan sudah dipakai potret
# interfaces sejak putaran 457.
MAX_UPLINK_PORTS = 2048


def _uplink_parts(port: object, *, max_slot: int = MAX_SLOT) -> tuple[str, int, int, int] | None:
    """Nama uplink -> (prefix, rack, slot, port) sah, atau None.

    Satu jalur penilaian untuk normalize/validate/builder/parser:
    bukan teks, digit non-ASCII, token raksasa, dan komponen di luar
    batas kewajaran keluarga semuanya None. Bentuk kanonik dibangun
    dari int hasil parse, jadi nol di depan ("gei_01/05/01") menjadi
    nama yang sama dengan "gei_1/5/1", bukan port berbeda yang
    gagal cocok dengan daftar uplink tersimpan. Pemanggil berkonteks
    model (driver C300/C320) meneruskan hook MAX_SLOT-nya supaya
    slot mustahil untuk sasis itu ditolak di driver, sama seperti
    _valid_position; pemanggil tanpa konteks model memakai batas
    kewajaran keluarga."""
    if not isinstance(port, str):
        return None
    m = UPLINK_PORT_RE.match(port.strip())
    if m is None:
        return None
    rack = _bounded_int(_safe_int(m.group(2)), 1, MAX_UPLINK_RACK)
    slot = _bounded_int(_safe_int(m.group(3)), 1, max_slot)
    port_no = _bounded_int(_safe_int(m.group(4)), 1, MAX_PORT)
    if rack is None or slot is None or port_no is None:
        return None
    return (m.group(1).lower(), rack, slot, port_no)


def _uplink_canonical(parts: tuple[str, int, int, int]) -> str:
    prefix, rack, slot, port_no = parts
    return f"{prefix}_{rack}/{slot}/{port_no}"


def normalize_uplink_name(port: str) -> str:
    """gei-1/5/1 -> gei_1/5/1 (dan xgei-... -> xgei_...); bentuk lain dibiarkan."""
    parts = _uplink_parts(port)
    if parts is not None:
        return _uplink_canonical(parts)
    return port.strip().lower() if isinstance(port, str) else ""


def validate_uplink_name(port: str, *, max_slot: int = MAX_SLOT) -> str:
    """Satu definisi nama port uplink untuk baca dan tulis.

    Bentuk sah hanya gei/xgei dengan pemisah _ atau - dan tiga angka
    ASCII dalam batas kewajaran keluarga, peka huruf besar kecil;
    hasil ternormalisasi kanonik ke bentuk _. Nama lain (deskripsi
    operator berawalan gei, gpon-olt_..., gei-foo, komponen mustahil)
    ditolak, bukan disimpan atau dikirim ke perintah interface.
    Bukan teks juga ditolak sebagai CommandValidationError, bukan
    AttributeError dari .strip() (putaran 146 D3)."""
    parts = _uplink_parts(port, max_slot=max_slot)
    if parts is None:
        raise CommandValidationError(f"Invalid uplink port name: {short_repr(port)}")
    return _uplink_canonical(parts)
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
    # Jalur detail memperlakukan poweroff sebagai fase down pasti
    # (optik dikosongkan); tanpa entri ini inventaris CLI memetakan
    # PowerOff ke unknown sampai sinkron SNMP mengoreksinya, dan
    # enum power_off tidak punya produsen (putaran 109).
    "poweroff": "power_off",
    "logging": "unknown",
    "syncmib": "unknown",
    "authfailed": "unknown",
}

def decode_pon_ifindex(ifindex: int) -> tuple[int, int]:
    # Index di bawah BASE bukan skema ini (putaran 203 D2):
    # slot negatif hasil decode memang ditolak _valid_position
    # pemanggil, tetapi menjawab (0, 0) eksplisit membuat
    # penolakan itu tidak bergantung pada gerbang pemanggil.
    # Byte rendah sengaja tetap diabaikan: dua index mentah
    # berbeda yang ter-decode ke posisi sama adalah konflik
    # yang dinilai penjaga duplikat pemanggil, bukan dipilihkan
    # diam-diam di sini (desain putaran 71/83).
    if not isinstance(ifindex, int) or isinstance(ifindex, bool)\
            or ifindex < PON_IFINDEX_BASE:
        return (0, 0)
    rest = ifindex - PON_IFINDEX_BASE
    return rest // PON_IFINDEX_SLOT_MUL, (rest % PON_IFINDEX_SLOT_MUL) // PON_IFINDEX_PORT_MUL

def encode_pon_ifindex(slot: int, port: int) -> int:
    """Kebalikan decode_pon_ifindex. Dipakai saat ifDescr SNMP kosong (C300 produksi):
    ifindex dihitung, bukan dibaca. Terverifikasi di OLT SBI — PON 1/6/1 -> 268828928 dan
    1/6/2 -> 268829184 sama dengan index yang dibalas walk phase-state.
    """
    return PON_IFINDEX_BASE + slot * PON_IFINDEX_SLOT_MUL + port * PON_IFINDEX_PORT_MUL

def _snmp_int(value: object) -> int | None:
    """Nilai integer SNMP -> int sah, atau None (tidak terbaca).

    bool dan float pecahan bukan bacaan agen: int() polos membuat
    True menjadi 1 (Rx -30,0 dBm yang kelihatan sah, phase los)
    dan memotong 5470.9 menjadi bacaan sah (putaran 83, pola
    decode_service_port_vlan putaran 80). Float bulat tetap sah;
    string angka dan tipe integer pysnmp diteruskan int().
    Decimal/Fraction pecahan kelas yang sama dengan float
    pecahan (putaran 254 D4): int(Decimal("3.9")) memotongnya
    menjadi phase online karangan. String dinilai kanonis
    ASCII (tanda minus opsional + digit, maks 20 digit untuk
    Counter64): int() polos menerima "1_000", "+3", dan digit
    Unicode sebagai bacaan sah. Bytes bukan integer SNMP
    (OctetString bukan bacaan integer). Tipe integer pysnmp
    (bukan subclass int) diteruskan int() lalu diverifikasi
    kesetaraannya supaya objek ber-__int__ pemotong tidak
    lolos sebagai bacaan utuh.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, float):
        return int(value) if math.isfinite(value) and value.is_integer()\
            else None
    if isinstance(value, Decimal):
        return int(value) if value.is_finite()\
            and value == value.to_integral_value() else None
    if isinstance(value, Fraction):
        return int(value) if value.denominator == 1 else None
    if isinstance(value, str):
        text = value.strip()
        if re.fullmatch(r"-?[0-9]{1,20}", text) is None:
            return None
        return int(text)
    if isinstance(value, (bytes, bytearray)):
        return None
    try:
        result = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        return None
    except Exception:
        # Objek pysnmp rusak (mis. Null) melempar PyAsn1Error
        # dari int(), bukan TypeError/ValueError (putaran 323
        # D7): nilai tidak terbaca, bukan galat mentah yang
        # menembus isolasi fase pemanggil.
        return None
    try:
        return result if bool(value == result) else None
    except Exception:
        return None


def phase_state_to_status(value: object) -> str:
    parsed = _snmp_int(value)
    return PHASE_STATE_TO_STATUS.get(parsed, "unknown")\
        if parsed is not None else "unknown"

def _octet_bytes(value: object) -> bytes | None:
    """Oktet mentah varbind teks, atau None bila tipenya bukan oktet.

    Hanya bytes/bytearray/memoryview yang diterima, langsung
    maupun hasil asOctets() (OctetString/DisplayString).
    bytes(value) polos pada integer BUKAN representasi binernya
    melainkan value byte NUL: varbind bertipe salah dari agen
    rusak (Integer32/Counter64 pada OID serial/teks, kelas
    disiplin tipe putaran 320 D1) mengalokasikan memori sebesar
    nilai integernya sebelum pemeriksaan panjang sempat
    menolak, dan pada jalur teks byte NUL itu dibersihkan
    menjadi klaim kosong "" yang diadopsi sinkron (putaran
    369 D1). Tipe lain adalah tidak terbaca, bukan oktet.
    """
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value)
    as_octets = getattr(value, "asOctets", None)
    if callable(as_octets):
        try:
            raw = as_octets()
        except Exception:
            return None
        if isinstance(raw, (bytes, bytearray, memoryview)):
            return bytes(raw)
    return None


def _decode_onu_serial(value: object) -> str | None:
    """Serial ONU dari OID 28.1.1.5: 8 byte (4 huruf vendor ASCII + 4 byte hex).

    Contoh nyata WNG: byte 46 48 54 54 C1 9C 44 7C -> "FHTTC19C447C".
    Nilai yang tidak bisa didekode menjawab None (tidak terbaca), bukan
    tebakan, supaya pemanggil melewati verifikasi serial untuk baris itu.
    """
    if value is None:
        return None
    raw = _octet_bytes(value)
    if raw is None:
        if isinstance(value, bool) or hasattr(value, "__index__"):
            # Varbind integer bertipe salah: bukan serial dan
            # bukan token teks serial (putaran 369 D1).
            return None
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
            # normalize_serial, bukan text.upper() (putaran 663, pola
            # 654/662): str.upper() memetakan ß menjadi SS dan ﬀ
            # menjadi FF, sehingga bacaan agen rusak berubah menjadi
            # serial GPON lain yang sah sebagai bukti identitas.
            cleaned = normalize_serial(text)
            return cleaned if is_valid_serial(cleaned) else None
    if len(raw) != 8:
        return None
    try:
        vendor = raw[:4].decode("ascii")
    except UnicodeDecodeError:
        return None
    if not vendor.isalnum() or vendor.isdigit():
        # Vendor GPON empat karakter alfanumerik: TF2G (Tenda) nyata
        # di inventaris CLI WNG, jadi penjaga isalpha lama membuat
        # 13 ONU vendor itu tidak terverifikasi selamanya — status,
        # optik, dan trafiknya membeku di nilai terakhir (putaran
        # 166). Vendor serba digit tetap ditolak: bukan kode vendor
        # dan hanya muncul dari byte sampah.
        return None
    return vendor.upper() + raw[4:].hex().upper()


# Raw sentinel eksplisit tabel optik: perangkat melaporkan
# "tidak terukur" untuk posisi itu. Dibedakan dari baris walk
# hilang/nilai rusak (tidak diketahui siklus ini, putaran 390
# item 10): sentinel mengosongkan bacaan tersimpan di konsumen,
# tidak diketahui mempertahankannya.
_ONU_RX_SENTINEL_RAW = frozenset({2147483647, 65535, 0, -1})
_OLT_RX_SENTINEL_RAW = frozenset({2147483647, -80000, 0})


def _onu_rx_sentinel(value: object) -> bool:
    return _snmp_int(value) in _ONU_RX_SENTINEL_RAW


def _olt_rx_sentinel(value: object) -> bool:
    return _snmp_int(value) in _OLT_RX_SENTINEL_RAW


def _decode_onu_rx_dbm(value: object) -> float | None:
    """Rx ONU (dBm) dari raw tabel 1082.500; sentinel "tidak tersedia" -> None.

    BUG NYATA (OLT WNG, read-only 2026-10-25): ONU mati melaporkan raw 65535, yang
    setelah konversi signed 16-bit jadi -1 -> -30.02 dBm, lalu dibulatkan tampil
    sebagai angka Rx yang kelihatan sah. Semua 32 ONU phase 1 (los) dan 4 (dyingGasp)
    di WNG raw-nya TEPAT 65535; 214 ONU working raw-nya nilai nyata. Jadi sentinel
    ditolak SEBELUM konversi signed.

    Ambang bawah -40 (bukan -30): ada ONU working nyata di -30.46 dBm.
    """
    raw = _snmp_int(value)
    if raw is None:
        return None
    # 2147483647 = sentinel SNMP umum, 65535 = "tidak ada sinyal" ONU ZTE, 0 = belum diukur.
    # -1 adalah bit yang sama dengan 65535 bila agen mengembalikan
    # nilai 16-bit itu sebagai Integer32 bertanda: tanpa penolakan ini
    # sentinel lolos sebagai -30,0 dBm yang kelihatan sah.
    if raw in _ONU_RX_SENTINEL_RAW:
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

    Sentinel ditolak eksplisit: -80000 (= -80 dBm, "tidak ada signal") dan 0 (belum
    diukur) bukan pengukuran, jadi jangan ditampilkan sebagai angka.
    """
    raw = _snmp_int(value)
    if raw is None:
        return None
    if raw in _OLT_RX_SENTINEL_RAW:
        return None
    dbm = round(raw / 1000, 2)
    # Sama seperti Rx ONU: daya terima nyata selalu negatif; >= 0 artefak.
    return dbm if -40 <= dbm < 0 else None

def decode_service_port_vlan(raw: object) -> int | None:
    """Nilai tabel VLAN service-port -> nomor VLAN 1..4094, atau None kalau tak masuk akal.

    Device menambahkan flag di bit atas (16484 = 0x4064 -> VLAN 100, dibuktikan CLI).
    """
    # Raw negatif di-AND mask menjadi VLAN karangan (-100 & 0xFFF
    # = 3996) dan bool/float pecahan terpotong int() menjadi VLAN
    # sah: nilai semacam itu bukan nomor VLAN perangkat, melainkan
    # agen rusak, jadi tidak terbaca (putaran 80, kini lewat
    # _snmp_int bersama putaran 83). Flag bit atas positif
    # (0x4000) tetap ditoleransi mask seperti sebelumnya.
    parsed = _snmp_int(raw)
    if parsed is None or parsed < 0:
        return None
    # Hanya flag terbukti 0x4000 yang boleh menemani 12 bit VLAN
    # (putaran 291 D11): mask lama menerima bit atas apa pun,
    # jadi nilai agen rusak 65636 (0x10064) ter-decode menjadi
    # VLAN 100 karangan. Bit di luar 0x4FFF bukan nomor VLAN
    # perangkat yang terbukti, jadi tidak terbaca.
    if parsed & ~0x4FFF:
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
    # Indeks tcont/gemport sah 1..512 (putaran 322 D322-4):
    # kunci di luar domain bukan referensi profil dan tidak
    # boleh menang sebagai yang terkecil. fetch_provisioning
    # menandai posisi berindeks luar domain sebagai korup
    # sebelum sampai sini; penjaga ini menjaga fungsi ini
    # jujur untuk pemanggil lain.
    valid = {k: v for k, v in by_index.items()
             if (_safe_int(k) is not None and 1 <= _safe_int(k) <= 512)}
    if not valid:
        return None
    smallest = min(valid, key=lambda k: _safe_int(k))
    return valid[smallest] or None


def decode_optical_ifindex(ifindex: int) -> tuple[int, int]:
    """Skema index KEDUA (NEXFIBER-SNMP-OID "Index ZTE" nomor 2), dipakai tabel
    1082.500.*: ifIndex = (1<<28)|(rack<<24)|(shelf<<16)|(slot<<8)|port.

    BUG NYATA (OLT SBI, read-only 2026-10-24): fetch_optical memakai
    decode_pon_ifindex (skema 1012.3.28) pada index tabel 1082.500 sehingga PON 6/1
    terbaca slot=257/port=6 -> tidak ada ONU yang cocok, rx_power_dbm tetap NULL
    untuk semua 39 ONU. ifindex nyata 285279745 = PON 1/6/1.

    Penanda skema (1<<28) wajib ada: index polos kecil seperti
    ifIndex biasa 1537 sebelumnya terdecode ke PON 6/1 dan
    bacaan optik/jarak baris korup tunggal menempel ke ONU PON
    itu tanpa pesaing yang mengkonflikkannya. Di bawah penanda
    menjawab (0, 0) yang ditolak _valid_position semua
    pemanggil, pola _decode_uplink_ifindex (putaran 203 D2).
    Rack/shelf sengaja tidak dituntut 1: dokumen OID
    terverifikasi menyebutnya "biasanya 1", dan dua index
    mentah berbeda yang ter-decode ke posisi sama tetap dinilai
    konflik oleh penjaga duplikat pemanggil (putaran 71/83).
    Bit di atas penanda (29 ke atas) bukan field skema mana
    pun: mask slot/port satu byte sebelumnya melipatnya hilang
    sehingga index korup tunggal berbit tinggi menempel ke PON
    sah yang sama, sedangkan decode_pon_ifindex menolak bentuk
    yang sama lewat slot mustahil (putaran 491 D1). Domain sah
    skema ini tepat [1<<28, 1<<29).
    """
    if not isinstance(ifindex, int) or isinstance(ifindex, bool)\
            or not (1 << 28) <= ifindex < (1 << 29):
        return (0, 0)
    return (ifindex >> 8) & 0xFF, ifindex & 0xFF


def _valid_position(slot: int, port: int, onu_id: int | None = None,
                    *, max_slot: int = MAX_SLOT) -> bool:
    """Posisi sah menurut batas slot model pemanggil.

    max_slot bawaan adalah batas kewajaran parser keluarga (64);
    driver per model meneruskan hook MAX_SLOT-nya (C300: 14, batas
    sasis terverifikasi pemilik) supaya baris device ber-slot
    mustahil untuk model itu ditolak, bukan dibuatkan PonPort
    karangan. Pemanggil tanpa konteks model (parser iface tersimpan
    aplikasi sendiri) tetap memakai batas kewajaran.
    """
    if not (1 <= slot <= max_slot and 1 <= port <= MAX_PORT):
        return False
    return onu_id is None or 1 <= onu_id <= MAX_ONU_ID


def _require_position(slot: int, port: int, onu_id: int | None = None,
                      *, max_slot: int = MAX_SLOT) -> None:
    """Posisi sah untuk perintah CLI, atau CommandValidationError.

    Titik masuk driver yang membangun nama interface dari
    slot/port/onu_id sebelumnya menginterpolasi nilai apa adanya:
    posisi mustahil dari baris DB korup/warisan (slot 0, onu_id
    999, float/teks dari payload lama) terkirim ke device dan
    ditolak %Error generik, atau meledak TypeError di
    perbandingan batas _valid_position, padahal nilai sah lain di
    titik yang sama (VLAN, nama profil, IP) sudah dijaga
    validator za.* dan dijawab 422 permanen yang jujur. Gerbang
    ini menyamakan posisi dengan nilai-nilai itu (putaran 143
    D2): int sejati dan _valid_position per model pemanggil."""
    for value in (slot, port, onu_id):
        if value is not None and (
                not isinstance(value, int) or isinstance(value, bool)):
            raise CommandValidationError(
                f"Invalid ONU position: {short_repr(value)}")
    if not _valid_position(slot, port, onu_id, max_slot=max_slot):
        raise CommandValidationError(
            f"Invalid ONU position: slot {short_repr(slot)}, "
            f"port {short_repr(port)}, onu_id {short_repr(onu_id)}")


def _position_key(slot: str, port: str, onu_id: str,
                  *, max_slot: int = MAX_SLOT,
                  rack: str | None = None) -> tuple[int, int, int] | None:
    """Token posisi mentah regex -> kunci posisi sah, atau None.

    Satu jalur untuk semua parser posisi: token digit raksasa atau
    non-ASCII dari keluaran device rusak menjadi None (baris
    dilewati), bukan ValueError yang menggagalkan job sinkron yang
    sama setiap siklus (R6-1). Rack device ini selalu 1 (semua
    builder memakai gpon-onu_1/...): baris ber-rack lain adalah
    keluaran bergeser/rusak dan tidak boleh dipetakan ke posisi
    rack 1 (putaran 179 D2)."""
    if rack is not None and _safe_int(rack) != 1:
        return None
    s, p, o = _safe_int(slot), _safe_int(port), _safe_int(onu_id)
    if s is None or p is None or o is None\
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
    device. Posisi yang tidak muncul di walk tidak ada di peta;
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
    """int() yang tidak pernah meledak pada token device aneh.

    str.isdigit() menerima digit Unicode non-desimal ('²') yang
    ditolak int(), dan token ribuan digit melewati batas konversi
    int Python. Token di luar ASCII atau lebih dari 10 digit bukan
    angka device yang sah: None, baris dilewati parser.
    """
    if token is None or not token.isascii() or not token.isdigit()\
            or len(token) > 10:
        return None
    return int(token)


# Pembersihan kontrol teks SNMP (putaran 361 E): _snmp_text
# menilai nama/deskripsi/tipe per ONU tiap sinkron metadata
# semenit, dan bentuk lama membangun ulang seluruh teks dengan
# generator Python per karakter walau teks perangkat hampir
# selalu bersih (terukur lokal 8,9 ms per 2.600 teks campuran).
# Gerbang regex terkompilasi memindai di C: teks bersih langsung
# strip() (1,0 ms per 2.600 teks yang sama), teks berkontrol
# diterjemahkan str.translate yang juga berjalan di C. Himpunan
# kontrolnya persis bentuk lama (ord < 32 atau 127); strip()
# Unicode sesudahnya tidak berubah.
_SNMP_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_SNMP_CONTROL_TABLE = {**{i: " " for i in range(32)}, 127: " "}


def _clean_snmp_text(text: str) -> str:
    if _SNMP_CONTROL_RE.search(text) is None:
        return text.strip()
    return text.translate(_SNMP_CONTROL_TABLE).strip()


def _snmp_text(value: object) -> str | None:
    """Teks SNMP -> str yang aman disimpan dan dikirim balik ke CLI.

    str(OctetString) pysnmp mendekode byte sebagai latin-1, sehingga teks
    UTF-8 multibyte dari device menjadi mojibake ("Ã©") yang lalu
    diadopsi sinkron sebagai nama pelanggan. Dekode UTF-8 dulu, jatuh ke
    latin-1 (perilaku lama) bila byte-nya bukan UTF-8 sah. Karakter
    kontrol (termasuk baris baru) diganti spasi: nama/deskripsi dari
    device yang memuatnya akan ditolak validator CLI saat resync dan
    mengacaukan tampilan, padahal CLI device sendiri tidak pernah
    menerima nilai semacam itu.

    Disiplin tipe varbind (putaran 320 D1, cermin D317-4 arah
    sebaliknya): hanya teks sungguhan (str, bytes, tipe ber-asOctets
    bytes seperti OctetString/DisplayString) yang terbaca. Varbind
    numerik/bool dari agen rusak sebelumnya jatuh ke str() dan
    menjadi nama "123"/deskripsi "0" karangan yang diadopsi
    sinkron; kini tidak terbaca (None), dibedakan dari klaim
    kosong sah OctetString("") yang tetap "".
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, str):
        return _clean_snmp_text(value)
    # Hasil asOctets wajib oktet sungguhan (_octet_bytes,
    # putaran 369 D1): integer hasil asOctets sebelumnya
    # menjadi byte NUL sebesar nilainya lalu klaim kosong "".
    raw = _octet_bytes(value)
    if raw is None:
        return None
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = raw.decode("latin-1")
    return _clean_snmp_text(text)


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


# Token sentinel versi perangkat (putaran 287 D5): nilai ini
# adalah laporan "tidak ada", bukan versi; menyimpannya
# sebagai versi menimpa versi sah tersimpan.
_VERSION_SENTINELS = frozenset({
    "n/a", "na", "--", "-", "unknown", "none", "null",
    "not available", "unavailable", "not reported",
})


def _starts_with_sentinel(text: str) -> bool:
    """Teks diawali frasa sentinel "tidak ada" (289 D4).

    Frasa sentinel berdigit di ekornya ("not available
    (error 404)", "No version information available")
    lolos pemeriksaan digit-di-mana-pun dan exact-match
    sentinel, lalu tersimpan sebagai versi. Versi sah tidak
    pernah diawali kata/frasa ketiadaan ini."""
    lowered = text.strip().lower()
    if lowered in _VERSION_SENTINELS:
        return True
    if any(lowered.startswith(s + " ") or lowered.startswith(s + "(")
           for s in _VERSION_SENTINELS):
        return True
    first = lowered.split(None, 1)[0].strip("():") if lowered else ""
    return first in {"no", "not", "unavailable", "unknown", "none",
                     "n/a", "na"}


def _version_text(value: str | None) -> str | None:
    """Versi firmware yang sah disimpan: berbatas 50, bukan
    sentinel, dan memuat digit (versi firmware selalu
    berdigit). Sentinel/tanpa digit = tidak terbaca."""
    text = _bounded_text(value.strip() if isinstance(value, str)
                         else value, 50)
    if text is None or _starts_with_sentinel(text):
        return None
    return text if any(c.isdigit() for c in text) else None


def _is_version_claim(value: str) -> bool:
    """Nilai label versi ini klaim versi sungguhan (bukan
    sentinel, memuat digit)? Penilaian tanpa batas panjang
    untuk parser yang membandingkan nilai utuh sebelum
    membatasinya (equip, putaran 179 D16)."""
    text = value.strip()
    return bool(text) and not _starts_with_sentinel(text) \
        and any(c.isdigit() for c in text)


def _hardware_text(value: str | None) -> str | None:
    """Versi hardware yang sah disimpan: berbatas 50 dan
    bukan sentinel; digit tidak dituntut (revisi huruf sah)."""
    text = _bounded_text(value.strip() if isinstance(value, str)
                         else value, 50)
    if text is None or _starts_with_sentinel(text):
        return None
    return text


def _bounded_onu_type(value: str | None) -> str | None:
    """Nama tipe ONU yang sah disimpan: charset nama tipe dan
    lebar kolom katalog, sama seperti parser baseinfo.

    Nama berakhir tanda hubung adalah fragmen wrap yang
    lanjutannya tidak terbaca (mis. "FIBERHOME-" dari tipe
    FiberHome yang terpotong kolom Type): bukan nama tipe utuh.
    Satu definisi untuk semua jalur baca tipe (baseinfo,
    metadata SNMP, unconfigured) supaya fragmen tidak lolos
    lewat jalur yang penjaganya tertinggal (putaran 98: jalur
    SNMP dan unconfigured sebelumnya tidak menolak fragmen,
    dan fragmen pending mengalir ke perintah CLI authorize).
    """
    if not value or not _BASEINFO_TYPE_RE.match(value)\
            or len(value) > MAX_ONU_TYPE_LEN\
            or value.endswith("-"):
        return None
    return value


def _oid_suffix_ints(oid: str, base_oid: str, count: int) -> tuple[int, ...] | None:
    """Suffix OID sesudah base sebagai tuple int, atau None bila bentuknya
    tidak persis `count` komponen numerik.

    Baris SNMP dengan suffix aneh (agen device rusak, MIB berbeda) harus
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


def _attributed_position(oid: str, base_oid: str, decode,
                         max_slot: int) -> tuple[int, int, int] | None:
    """Posisi ONU dari dua komponen suffix pertama baris walk rusak.

    Baris yang suffix-nya gagal bentuk persis _oid_suffix_ints
    tetapi dua komponen pertamanya masih ter-decode ke posisi sah
    adalah baris device untuk posisi itu yang tidak terparse,
    bukan baris yang tidak ada (putaran 209 D1, diperluas ke walk
    optik putaran 212 D2). Mengembalikan None untuk baris sampah
    yang posisinya tidak bisa diatribusi (komponen kurang, bukan
    angka, ifindex di bawah basis, posisi mustahil)."""
    prefix = base_oid + "."
    if not oid.startswith(prefix):
        return None
    parts = oid[len(prefix):].split(".")
    if len(parts) < 2:
        return None
    pon_ifindex = _safe_int(parts[0])
    onu_id = _safe_int(parts[1])
    if pon_ifindex is None or onu_id is None:
        return None
    slot, port = decode(pon_ifindex)
    if not _valid_position(slot, port, onu_id, max_slot=max_slot):
        return None
    return slot, port, onu_id


# Cache port uplink hasil penemuan per OLT (kunci host:port CLI):
# (waktu, nama port fisik, id smartgroup LACP). Isinya hanya
# DAFTAR port; status dan stanza selalu dibaca live. TTL pendek
# supaya penggantian kartu tetap terlihat tanpa restart proses.
_UPLINK_NAMES_CACHE: dict[str, tuple[float, list[str], list[int]]] = {}
_UPLINK_NAMES_TTL_S = 600.0
#: Smartgroup yang diprobe saat penemuan (id 1..4): perangkat
#: tanpa LACP menjawab "no such an interface" per id.
_SMARTGROUP_PROBE_MAX = 4
# Cache stanza interface hasil bacaan live per OLT: stanza
# berubah hanya lewat job tulis Nexfiber atau CLI manual
# operator, sedangkan status tautan berubah sendiri. TTL 60
# detik memangkas bacaan tab dari belasan perintah stanza
# (0,6 detik per perintah di TGR) tanpa menyembunyikan
# perubahan lama: Baca ulang (force) selalu membaca stanza
# live, dan job tulis yang selesai memicu Baca ulang di UI.
_UPLINK_STANZA_CACHE: dict[str, tuple[float, dict[str, dict]]] = {}
_UPLINK_STANZA_TTL_S = 60.0
# Batas bacaan kecepatan terukur (SNMP ifHighSpeed/ifOperStatus,
# putaran 201 E): kecepatan hanyalah pengayaan tampilan port up,
# jadi walk lambat tidak boleh menahan bacaan uplink sampai batas
# walk SNMP 180 detik padahal bacaan CLI-nya sudah selesai.
# Melewati batas ini kecepatan menjawab tidak diketahui
# (actual_speed_mbps None), bukan angka karangan. Walk sehat
# selesai 1-2 detik; 30 detik memberi margin agen lambat tanpa
# mendominasi bacaan CLI (7-26 detik terukur).
_UPLINK_SPEED_TIMEOUT_S = 30.0


def _uplink_cache_key(host: str, cli_port: int) -> str:
    return f"{host}:{cli_port}"


# Plafon entri kedua cache uplink di atas (putaran 337 E337-1):
# kunci host:port OLT yang terhapus/berganti tidak pernah dibaca
# lagi, jadi tanpa plafon entri (stanza berisi dict per port)
# menumpuk selama proses hidup, pola plafon cache interfaces dan
# Graph Data (256). Eviksi hanya berarti bacaan berikutnya live.
_UPLINK_CACHE_MAX = 256


def _store_uplink_cache(cache: dict, key: str, entry: tuple,
                        ttl_s: float) -> None:
    """Simpan entri (cap monoton di indeks 0) berplafon keras:
    entri kedaluwarsa disapu lebih dulu, lalu yang tertua."""
    cache[key] = entry
    if len(cache) <= _UPLINK_CACHE_MAX:
        return
    now = time.monotonic()
    for stale in [k for k, e in cache.items()
                  if k != key and now - e[0] > ttl_s]:
        del cache[stale]
    while len(cache) > _UPLINK_CACHE_MAX:
        oldest = min((k for k in cache if k != key),
                     key=lambda k: cache[k][0])
        del cache[oldest]


def _cached_uplinks(host: str, cli_port: int) -> tuple[list[str], list[int]] | None:
    key = _uplink_cache_key(host, cli_port)
    hit = _UPLINK_NAMES_CACHE.get(key)
    if hit is None:
        return None
    stored_at, names, groups = hit
    if time.monotonic() - stored_at > _UPLINK_NAMES_TTL_S:
        # Kedaluwarsa dibuang saat dibaca, bukan ditinggalkan
        # menumpuk untuk host yang tidak pernah kembali.
        _UPLINK_NAMES_CACHE.pop(key, None)
        return None
    return list(names), list(groups)


def _assemble_inventory(config_out: str, state_out: str, vlan_out: str,
                        states: list[OnuSnapshot],
                        baseinfo: dict[tuple[int, int, int], tuple[str | None, str | None]],
                        max_slot: int) -> OltInventory:
    """Parse konfigurasi + rakit inventaris (murni CPU, tanpa I/O).

    Dijalankan lewat asyncio.to_thread dari fetch_inventory
    (putaran 171 E): enam parser memindai running-config penuh
    satu per satu; terukur sekitar 100 ms per 1 MB konfigurasi,
    jadi OLT besar (TGR 3,5 MB) memblokir event loop worker
    sekitar 350 ms tiap inventaris penuh dan menunda klaim job
    serta heartbeat. Fungsi ini hanya membaca teks dan kamus
    baseinfo lalu memutasi snapshot yang dibuat pemanggil,
    jadi aman di thread pekerja.
    """
    metadata = _parse_onu_metadata(config_out, max_slot=max_slot)
    sp_indices = _parse_onu_service_port_indices(config_out, max_slot=max_slot)
    pppoe = _parse_onu_pppoe(config_out, max_slot=max_slot)
    wan_vlans = _parse_onu_wan_vlan(config_out, max_slot=max_slot)
    wan_vlan_unreadable = _wan_vlan_unreadable_positions(
        config_out, max_slot=max_slot)
    management_ips = _parse_onu_management_ips(config_out, max_slot=max_slot)
    wan_remote = _parse_onu_wan_remote(config_out, max_slot=max_slot)
    mng_positions = {(slot, port, onu_id)
                     for slot, port, onu_id, _body in _mng_stanzas(config_out)}
    onus = []
    # Keutuhan snapshot tidak boleh self-referential: baris state yang
    # berbentuk posisi ONU tetapi gagal diparse penuh (kolom bergeser,
    # posisi mustahil, baris terpotong) tetap dihitung sebagai baris
    # perangkat yang tidak ter-resolve. Tanpa ini state_total menyusut
    # mengikuti kegagalan parse dan auto-hapus bisa menghapus baris DB
    # ONU yang baris state-nya sekadar berubah bentuk. Akuntansi per
    # POSISI berbeda, bukan per baris (putaran 134 D3): parser
    # memperlakukan baris duplikat identik sebagai satu sampel
    # ter-resolve, tetapi hitungan baris lama menghitung duplikat itu
    # tidak ter-resolve selamanya sehingga snapshot tidak pernah utuh
    # (auto-hapus tertahan dan rekonsiliasi penuh berjalan tiap siklus).
    state_total, unresolved = _state_accounting(
        state_out, states, max_slot=max_slot)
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
        snap.wan_vlan_unreadable = (
            (snap.slot, snap.port, snap.onu_id) in wan_vlan_unreadable)
        snap.management_ips = management_ips.get((snap.slot, snap.port, snap.onu_id))
        snap.wan_remote_access = wan_remote.get((snap.slot, snap.port, snap.onu_id))
        snap.mng_read = (snap.slot, snap.port, snap.onu_id) in mng_positions
        snap.service_port_indices = sp_indices.get(
            (snap.slot, snap.port, snap.onu_id))
        onus.append(snap)
    # Keanggotaan VLAN per port uplink dari stanza yang sama:
    # tab VLAN menampilkan port pembawa tiap VLAN dari DB, dan
    # DB hanya terisi job set_vlan_ports Nexfiber sebelum ini,
    # jadi VLAN bawaan perangkat tampil tanpa port (keluhan
    # pemilik 2026-12-08). Inversi stanza running-config yang
    # sudah terbaca penuh di sini membuat sinkron inventaris
    # mengisinya dari perangkat.
    inverted = invert_uplink_stanzas(
        parse_uplink_config(config_out, max_slot=max_slot))
    uplink_vlan_ports = inverted[0] if inverted is not None else None
    uplink_port_names = inverted[1] if inverted is not None else None
    return OltInventory(onus=onus, vlan_ids=_parse_vlan_summary(vlan_out),
                        state_total=state_total,
                        state_unresolved=unresolved,
                        uplink_vlan_ports=uplink_vlan_ports,
                        uplink_port_names=uplink_port_names)


class ZteC300Driver(OltDriver):
    """Driver ZTE ZXA10 C300, terpisah penuh dari C320
    (perintah pemilik 2026-12-15). Perintah CLI dan OID SNMP-nya
    saat pemisahan sama dengan C320 (terverifikasi read-only di
    OLT SBI dan TGR produksi), perbedaan yang diketahui: show
    version ambigu di C300, ifDescr SNMP kosong di C300 produksi,
    dan sasis C300 slotnya sampai 20 di produksi (TGR: kartu
    uplink HUVQ slot 19 dan 20, terverifikasi show card
    2026-12-08) sehingga MAX_SLOT=32."""

    vendor = "zte"
    MODEL_NAME = "C300"
    # Perintah versi yang diterima model ini. "show version" ditolak
    # sebagai ambiguous command di C300 (OLT SBI, 2026-10-24);
    # "show version-running" diterima kedua model.
    VERSION_COMMAND = "show version-running"
    # ifDescr SNMP terisi nama port di C320 produksi; di C300
    # produksi seluruhnya kosong sehingga nama uplink jatuh ke
    # probe kartu (fallback generik di fetch_interfaces).
    IFDESCR_RELIABLE = False
    # Batas slot parser posisi per model, diteruskan ke semua
    # parser keluaran perangkat (SNMP dan CLI). Basis memakai
    # batas kewajaran keluarga 64 karena batas sasis C320 belum
    # terverifikasi dari perangkat; C300 menimpanya dengan 14
    # (sasis sampai 14 slot, keputusan pemilik 2026-12-05).
    MAX_SLOT = 32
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

    def _onu_iface(self, slot: int, port: int, onu_id: int) -> str:
        """Nama interface ONU tervalidasi posisi per model ini."""
        _require_position(slot, port, onu_id, max_slot=self.MAX_SLOT)
        return f"gpon-onu_1/{slot}/{port}:{onu_id}"

    def _olt_iface(self, slot: int, port: int) -> str:
        """Nama interface PON tervalidasi posisi per model ini."""
        _require_position(slot, port, max_slot=self.MAX_SLOT)
        return f"gpon-olt_1/{slot}/{port}"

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
        if self._cli_protocol == "telnet":
            return TelnetTransport(
                host=self._host, username=self._cli_username, password=self._cli_password,
                port=self._cli_port, secret=self._cli_enable_password,
                device_type="zte_zxros_telnet",
            )
        # Protokol asing (TolerantEnum meneruskan nilai tak
        # dikenal sesudah rollback deploy) tidak boleh jatuh
        # ke Telnet: itu mengirim password CLI + enable
        # secret plaintext ke port yang terkonfigurasi untuk
        # protokol lain (putaran 320 D4). 501 jujur sebelum
        # sesi apa pun dibuka.
        raise NotSupportedError(
            f"CLI protocol {short_repr(self._cli_protocol)} is not supported")

    @staticmethod
    def _track_poisoned(cli, obj) -> None:
        """Daftarkan hasil/galat ber-sesi teracuni ke transport.

        Hasil dibuat sebelum disconnect berjalan; transport
        memfinalisasi disconnect_incomplete-nya di akhir
        disconnect() (putaran 245). Transport palsu di tes tanpa
        register_poisoned dilewati: nilai bawaannya konservatif
        True, jadi penulis berikutnya tetap ditahan.
        """
        if getattr(obj, "session_poisoned", False):
            register = getattr(cli, "register_poisoned", None)
            if register is not None:
                register(obj)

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
            if output_truncated(result):
                raise DriverError(
                    f"{command} output was truncated beyond the size limit")
            return result
        except Exception as exc:
            # Timeout/putus di tengah baca menjadi DriverError di titik
            # ini juga (transport/fake yang belum membungkusnya), supaya
            # isolasi fase except DriverError benar-benar bekerja.
            raise wrap_command_error(exc) from exc

    async def _read_blocks_isolated(
            self, blocks: list[tuple[str, float]],
            required: frozenset[int]) -> list[str]:
        """Baca blok-blok laporan dengan isolasi per blok (putaran 104 D5).

        Blok opsional yang gagal baca (timeout remote-onu pada ONU
        offline, keluaran terpotong) menjawab string kosong — parser
        perender membacanya sebagai tidak terbaca — bukan
        menggagalkan seluruh laporan padahal blok identitasnya
        terbaca. Sesi yang teracuni kegagalan itu (transport
        menandai _broken) ditutup dan blok berikutnya membaca di
        sesi segar, pola yang sama dengan pekerja baseinfo.
        Blok wajib (`required`) yang gagal tetap gagal jujur.
        SessionRefusedError diteruskan apa adanya supaya penundaan
        tanpa penalti worker tetap bekerja, dan pembatalan job
        tidak pernah tertangkap di sini.
        """
        outputs = [""] * len(blocks)
        stack = AsyncExitStack()
        cli = None
        try:
            for index, (command, read_timeout) in enumerate(blocks):
                if cli is None:
                    cli = await stack.enter_async_context(self._open_cli())
                try:
                    outputs[index] = await self._read(
                        cli, command, read_timeout=read_timeout)
                except SessionRefusedError:
                    raise
                except DriverError:
                    if index in required:
                        raise
                    outputs[index] = ""
                    if getattr(cli, "_broken", False):
                        await stack.aclose()
                        stack = AsyncExitStack()
                        cli = None
            return outputs
        finally:
            await stack.aclose()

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
        device menunggu konfirmasi (dijawab "n", kebijakan yang sama dengan
        perintah lain), "sibuk" = penulisan konfigurasi lain masih berjalan
        di device (%Code 30, sesaat), "ditolak" = output error device
        lain, "tidak_selesai" = tanda selesai tidak muncul / sesi putus /
        timeout.

        Sukses HANYA bila output memuat tanda selesai device
        "Writing configuration into flash....[OK]" (terbukti di OLT produksi
        2026-12-01: prompt kembali ~7 dtk sesudah `write`). Cara lama
        (send_command_timing lalu sesi ditutup) kembali pada "Collecting
        configuration into memory..." (~2 dtk) tanpa tanda selesai pernah
        terbaca, jadi keberhasilan simpan tidak pernah terkonfirmasi — dan
        firmware ini tidak menyediakan perintah baca startup-config untuk
        memeriksanya sesudahnya. Pembacaan di sini menunggu prompt kembali
        (transport.show), bukan jeda tetap.

        Batas baca 240 detik: write WNG selesai ~7 detik, tetapi
        write TGR (C300, running-config 3,5 MB) jauh lebih lama.
        Distribusi 7 hari per 2026-12-07: job save sukses percobaan
        pertama TGR p95 total 145,8 detik, maksimum 214,1 detik,
        dan write device sendiri terukur 117-140 detik (rantai
        timeout -> %Code 30 putaran 125). Batas 150 detik putaran
        125 hanya menyisakan margin sekitar 10 detik di atas write
        terlama teramati, jadi siklus lambat berikutnya mengulang
        rantai timeout -> sibuk -> retry yang sama. 240 detik
        memberi margin sekitar 1,7x write terlama teramati; rantai
        retry terburuk (3 x 240 + backoff) tetap jauh di bawah
        batas keras job 1800 detik, dan write yang benar-benar
        macet tetap gagal jujur, hanya 90 detik lebih lambat
        terdeteksi.
        """
        show = getattr(cli, "show", None)
        try:
            if show is not None:
                # Kembali begitu tanda [OK] terlihat (atau prompt/
                # konfirmasi), bukan menunggu siklus deteksi prompt
                # netmiko sesudahnya: di bawah beban OLT selisihnya
                # bisa puluhan detik.
                if "expect_string" in inspect.signature(show).parameters:
                    out = await show("write", read_timeout=WRITE_READ_TIMEOUT_S,
                                     expect_string=WRITE_DONE_RE)
                else:
                    out = await show("write", read_timeout=WRITE_READ_TIMEOUT_S)
            else:
                out = await cli.send_command("write")
        except asyncio.CancelledError:
            # Dibatalkan di tengah write: jangan kirim "n" atau
            # nilai tidak_selesai seolah kegagalan perangkat —
            # pembatalan diteruskan supaya worker menandai
            # zombie dari bukti transport apa adanya (309 D1).
            raise
        except Exception:
            # Prompt konfirmasi membuat pembacaan menunggu prompt perangkat
            # sampai timeout; sesi yang putus di tengah write juga mendarat
            # di sini. Jawab "n" sebisanya supaya tidak ada perintah yang
            # menggantung menunggu jawaban.
            try:
                await cli.send_command("n")
            except asyncio.CancelledError:
                raise
            except Exception:
                pass
            return "", "tidak_selesai"
        if has_confirmation_prompt(out):
            try:
                out += "\n" + await cli.send_command(
                    confirmation_answer(out, affirmative=False))
            except asyncio.CancelledError:
                raise
            except Exception:
                pass
            return out, "konfirmasi"
        if is_write_busy_output(out):
            # Penulisan lain masih berjalan di perangkat: sesaat,
            # bukan penolakan deterministik. Dicek sebelum galat
            # umum karena keluaran sibuk juga cocok "%code".
            return out, "sibuk"
        if is_error_output(out, ZTE_ERROR_PATTERNS):
            return out, "ditolak"
        # Bukti simpan adalah frasa selesai utuh perangkat
        # (WRITE_OK_RE, tak peka huruf seperti putaran 293),
        # bukan substring "[OK]" di mana pun (putaran 317 D1):
        # [OK] telanjang dari baris lain (baris status lain,
        # [OK] perintah sebelumnya yang mendarat telat) bukan
        # tanda selesai write, dan menilainya sukses mengaku
        # konfigurasi tersimpan tanpa bukti. Pembacaan sendiri
        # berhenti pada prompt kembali (WRITE_DONE_RE), jadi
        # keluaran yang dinilai di sini utuh sampai prompt;
        # prompt kembali tanpa frasa selesai menjawab
        # tidak_selesai (transient) yang diulang idempoten,
        # bukan sukses palsu.
        if not WRITE_OK_RE.search(out):
            return out, "tidak_selesai"
        return out, None

    async def save_config(self) -> DriverResult:
        """Simpan running-config ke startup-config (`write` mode privileged).

        Dipakai job terjadwal per jam: sukses hanya bila device menjawab
        tanda selesai [OK] (lihat _run_write) — tidak pernah dilaporkan
        tersimpan padahal belum.
        """
        async with self._open_cli() as cli:
            out, fail = await self._run_write(cli)
        messages = {
            "konfirmasi": "'write' is waiting for confirmation; cancelled — "
                          "configuration has not been saved to startup",
            "sibuk": "'write' deferred by device: another configuration "
                     "write is still running — configuration has not been saved "
                     "to startup",
            "ditolak": "'write' rejected by OLT — configuration has not been saved to startup",
            "tidak_selesai": "'write' did not complete ([OK] did not appear) — "
                             "configuration has not been saved to startup",
        }
        return DriverResult(success=fail is None, raw_command="write",
                            raw_output=redact_secrets(out),
                            message=messages.get(fail, ""),
                            # tidak_selesai = timeout/sesi putus dan
                            # sibuk = penulisan lain masih berjalan:
                            # keduanya sesaat, layak dicoba lagi
                            # sesudah backoff (penulisan yang berjalan
                            # selesai di antaranya). konfirmasi/ditolak
                            # akan berulang persis sama pada percobaan
                            # berikutnya.
                            transient=fail in ("tidak_selesai", "sibuk"),
                            session_poisoned=bool(
                                getattr(cli, "_broken", False)),
                            # Hasil dibuat sesudah blok async with:
                            # disconnect sudah berjalan dan nilai
                            # finalnya terbaca langsung (putaran 245).
                            disconnect_incomplete=bool(
                                getattr(cli, "disconnect_incomplete",
                                        True)))

    async def _persist_running(self, cli, prior_output: str,
                               message: str,
                               command_prefix: str = "") -> DriverResult:
        """Tulis running-config ke startup untuk jalur upsert tanpa selisih.

        Jalur "sudah sesuai, tidak ada perintah dikirim" membaca
        running-config yang cocok lalu mengaku sukses. Bila
        kecocokan itu lahir dari percobaan sebelumnya yang perintahnya
        teraplikasi tetapi `write`-nya gagal transient, mengaku
        sukses tanpa write meninggalkan startup-config kosong:
        konfigurasi hilang saat OLT reboot padahal DB mengaku
        sukses (putaran 101). Write di sini menutup celah itu;
        kegagalan write transient menjawab transient supaya job
        idempoten diulang, kegagalan deterministik menjawab gagal
        jujur. Sesi pemanggil berada di prompt privileged (jalur
        tanpa selisih hanya membaca), jadi write aman dikirim.
        """
        write_out, write_fail = await self._run_write(cli)
        output = "\n".join(part for part in (prior_output, write_out) if part)
        # raw_command diredaksi di sumber seperti _send_config dan
        # _result (putaran 182 D1): prefix pemanggil hari ini hanya
        # memuat perintah authorize yang sudah teredaksi, tetapi
        # DriverResult mengalir ke job.result persisten dan redaksi
        # jalur baca tidak boleh menjadi satu-satunya penjaga bila
        # prefix masa depan membawa perintah berbenih rahasia.
        raw_command = redact_secrets(" ; ".join(
            part for part in (command_prefix, "write") if part))
        if write_fail is not None:
            detail = {
                "konfirmasi": "'write' is waiting for confirmation; cancelled",
                "sibuk": "'write' deferred by device: another configuration "
                         "write is still running",
                "ditolak": "'write' rejected by OLT",
                "tidak_selesai": "'write' did not complete ([OK] did not appear)",
            }[write_fail]
            result = DriverResult(
                success=False, raw_command=raw_command,
                raw_output=redact_secrets(output),
                message=f"Configuration already matches on the device, but "
                        f"{detail} — configuration has NOT been saved to "
                        "startup (lost if the OLT reboots)",
                transient=write_fail in ("tidak_selesai", "sibuk"),
                session_poisoned=bool(getattr(cli, "_broken", False)))
            self._track_poisoned(cli, result)
            return result
        return DriverResult(success=True, raw_command=raw_command,
                            raw_output=redact_secrets(output),
                            message=message)

    async def _send_config(self, cli, commands: list[str], *, persist: bool = False,
                           absent_ok: frozenset[str] = frozenset(),
                           tolerated_ok: frozenset[str] = frozenset(),
                           unsupported_ok: frozenset[str] = frozenset(),
                           enter_config: bool = True,
                           preconfirmed: frozenset[str] = frozenset(),
                           command_read_timeouts: dict[str, float] | None = None,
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
        tanda selesai device [OK] lewat _run_write (terbukti di OLT produksi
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
        error tetap teraplikasi di device (tidak ada rollback CLI); yang
        dicegah adalah eksekusi perintah-perintah SESUDAH error.
        "configure terminal"/"exit" di sini bukan sintaks baru: itu persis yang
        dilakukan `send_config_set` netmiko, hanya saja sekarang terlihat eksplisit.
        Prompt konfirmasi (y/n): TIDAK dijawab "y" diam-diam — perintah dijawab "n"
        untuk membatalkan, lalu dilaporkan gagal, supaya perintah yang menunggu
        konfirmasi tidak pernah dilaporkan sukses palsu. Pengecualian tunggal
        `preconfirmed` (putaran 384): perintah yang operator sudah konfirmasi
        eksplisit di aplikasi sebelum job dibuat (reboot ONU wajib
        confirm=true) dijawab afirmatif sesuai bentuk promptnya, karena
        konfirmasi perangkat itu pengulangan konfirmasi operator yang sama,
        bukan keputusan baru kode. `enter_config=False` menjalankan urutan
        dari prompt exec tanpa configure terminal (urutan SmartOLT reboot);
        `command_read_timeouts` menaikkan batas baca perintah lambat tertentu.

        `absent_ok`: perintah penghapusan (`no ...`) yang kegagalan
        "target tidak ada"-nya berarti keadaan tujuan sudah tercapai
        (is_absence_output). Perintah itu dilewati dan urutan lanjut ke
        perintah berikutnya, supaya retry sesudah kegagalan parsial tidak
        berhenti selamanya pada penghapusan yang targetnya sudah terhapus
        percobaan sebelumnya. Error lain pada perintah yang sama (sintaks
        ditolak, konfirmasi) tetap menghentikan urutan seperti biasa.
        """
        # Daftar kosong ditangani sesudah _done terdefinisi di
        # bawah: persist=True tetap wajib write (putaran 137 D2).
        # Jaring pengaman terakhir terhadap injeksi perintah: satu perintah
        # yang mengandung baris baru/karakter kontrol adalah beberapa
        # perintah di CLI perangkat. Builder wajib memvalidasi teks bebas
        # (validate_cli_text), tetapi transport tidak percaya builder:
        # perintah semacam itu tidak dikirim sama sekali.
        if any(any(ord(c) < 32 or ord(c) == 127 for c in cmd) for cmd in commands):
            return DriverResult(
                success=False, raw_command="", raw_output="",
                message="Command contains a newline or control character; "
                        "not sent to the OLT")
        # "?" memicu help CLI ZTE seketika: perintah berhenti
        # di sana dan keluaran help tanpa pola error terbaca
        # sukses palsu (D18). Semua builder memvalidasi "?"
        # pada teks bebas/token, tetapi jaring transport yang
        # sama seperti karakter kontrol di atas menutup jalur
        # interpolasi mana pun yang terlewat (269 D11). Tidak
        # ada perintah config sah yang memuat "?".
        if any("?" in cmd for cmd in commands):
            return DriverResult(
                success=False, raw_command="", raw_output="",
                message="Command contains a question mark (triggers "
                        "device CLI help); not sent to the OLT")
        outputs: list[str] = []
        sent: list[str] = []
        skipped: list[str] = []

        def _skipped_note(sk: list[str]) -> str:
            if not sk:
                return ""
            # Message melewati redaksi yang sama dengan
            # raw_command/raw_output _done (putaran 291 D15):
            # perintah tolerated hari ini tidak ber-rahasia,
            # tetapi invarian "tidak ada rahasia di hasil job"
            # tidak boleh bergantung pada daftar tolerated
            # yang kebetulan aman.
            return ("Note: optional command skipped because it is not "
                    "supported by this ONT: "
                    + "; ".join(redact_secrets(s) for s in sk))

        def _done(success: bool, message: str = "", transient: bool = False,
                  session_poisoned: bool = False) -> DriverResult:
            # Satu pintu hasil _send_config: perintah dan keluaran yang
            # disimpan/dikembalikan selalu teredaksi (perintah WiFi/PPPoE
            # memuat rahasia, dan keluaran perangkat menggemakan perintah
            # yang dikirim). Deteksi error/konfirmasi di bawah tetap
            # memakai keluaran asli sebelum redaksi.
            result = DriverResult(
                success=success,
                raw_command=redact_secrets(" ; ".join(sent)),
                raw_output=redact_secrets("\n".join(outputs)),
                message=message, transient=transient,
                # Sesi teracuni dibaca dari keadaan transport juga:
                # _run_write/_leave_config menelan galatnya menjadi
                # jenis gagal/kosong, tetapi _broken transport tetap
                # bukti sesi teracuni (putaran 242). Apakah thread-nya
                # masih zombie difinalisasi transport di akhir
                # disconnect (putaran 245): hasil didaftarkan di
                # bawah dan disconnect_incomplete bawaannya True
                # sampai transport membuktikan thread berakhir.
                session_poisoned=session_poisoned
                or bool(getattr(cli, "_broken", False)))
            self._track_poisoned(cli, result)
            return result

        if not commands:
            if not persist:
                return _done(True)
            # Tidak ada perintah yang dikirim, tetapi persist
            # menjanjikan running-config tersimpan ke startup:
            # mengaku sukses tanpa write meninggalkan startup
            # kosong dan konfigurasi hilang saat OLT reboot
            # padahal DB mengaku sukses (celah putaran 101 yang
            # ditutup _persist_running untuk jalur tanpa selisih;
            # pintu ini menutupnya untuk pemanggil berdaftar
            # kosong mana pun, putaran 137 D2).
            write_out, write_fail = await self._run_write(cli)
            outputs.append(write_out)
            sent.append("write")
            if write_fail is not None:
                detail = {
                    "konfirmasi": "'write' is waiting for confirmation; cancelled",
                    "sibuk": "'write' deferred by device: another configuration "
                             "write is still running",
                    "ditolak": "'write' rejected by OLT",
                    "tidak_selesai": "'write' did not complete ([OK] did not appear)",
                }[write_fail]
                return _done(
                    False,
                    f"No commands sent, but {detail} — "
                    "configuration has NOT been saved to startup "
                    "(lost if the OLT reboots)",
                    transient=write_fail in ("tidak_selesai", "sibuk"))
            return _done(True)

        # Jalur prompt-based bila transport mendukungnya: perintah
        # kembali begitu prompt perangkat terlihat, bukan menunggu jeda
        # sunyi tetap sekitar 2 detik per perintah (urutan IP Manajemen
        # 24 perintah memakan lebih dari semenit sebelum ini). Transport
        # palsu di tes tanpa metode ini jatuh ke send_command timing.
        _send_prompt = getattr(cli, "send_command_prompt", None)

        def _unsupported_rejection(text: str) -> bool:
            # Penolakan ME ONT sendiri, bukan sintaks kita:
            # 63990 command processing error (FiberHome
            # HG6045F3 menolak security-mgmt OMCI seluruhnya)
            # dan 63845 "UNI does not exist" (port ethuni itu
            # tidak dimiliki ONT ini, terbukti live ONU 5202
            # TGR 2026-12-11). Satu definisi untuk cabang
            # per-perintah dan cabang keluaran exit (putaran
            # 307 D5): jawaban yang sama tidak boleh
            # ditoleransi di satu jendela kedatangan dan
            # menggagalkan permanen di jendela lain.
            return ("63990" in text or "ONT return error" in text
                    or "63845" in text or "UNI does not exist" in text)

        # Keadaan submode urutan tanpa configure terminal
        # (reboot): exit penutup daftar sudah keluar dari
        # pon-onu-mng, exit tambahan di prompt exec bisa
        # menurunkan sesi ke mode user. _leave_config hanya
        # mengirim exit bila submode masih terbuka.
        submode_open = False

        async def _leave_config() -> str:
            nonlocal submode_open
            if not enter_config:
                if not submode_open:
                    return ""
                submode_open = False
                try:
                    out = await (_send_prompt("exit") if _send_prompt
                                 else cli.send_command("exit"))
                except asyncio.CancelledError:
                    raise
                except Exception:
                    return ""
                outputs.append(out)
                return out
            # Keluar sampai prompt exec: satu exit hanya naik
            # satu tingkat (interface -> config), dan sesi yang
            # tertinggal di config membuat "configure terminal"
            # berikutnya ditolak %Error 20200 pada C300
            # (terbukti live TGR 2026-12-11: jalur entry-exists
            # authorize meninggalkan sesi di config). Ulangi
            # exit terbatas selama prompt masih (config.
            # SEMUA keluaran exit dikumpulkan (putaran 307 D5):
            # %Error telat perintah terakhir bisa mendarat di
            # exit pertama sementara prompt masih (config,
            # dan menyimpan exit terakhir saja menilai urutan
            # sukses palsu sekaligus menghilangkan keluaran
            # antara dari jejak audit raw_output.
            collected: list[str] = []
            for _ in range(4):
                try:
                    out = await (_send_prompt("exit") if _send_prompt
                                 else cli.send_command("exit"))
                except asyncio.CancelledError:
                    raise
                except Exception:
                    break
                collected.append(out)
                # Prompt penutup yang dinilai, bukan substring
                # "(config" di mana pun (putaran 473): teks itu
                # pada keluaran telat berprompt exec membuat
                # exit tambahan turun ke mode user/logout.
                if not has_config_prompt(out):
                    break
            joined = "\n".join(collected)
            outputs.append(joined)
            return joined

        async def _send(cmd: str) -> str:
            try:
                if _send_prompt:
                    timeout = (command_read_timeouts or {}).get(cmd)
                    if timeout is not None and "read_timeout" in \
                            inspect.signature(_send_prompt).parameters:
                        return await _send_prompt(
                            cmd, read_timeout=timeout)
                    return await _send_prompt(cmd)
                return await cli.send_command(cmd)
            except Exception as exc:
                raise wrap_command_error(exc) from exc

        def _transport_done(exc: DriverError, cmd: str) -> DriverResult:
            # Transport gagal di tengah urutan (timeout/putus sesudah
            # sebagian perintah terkirim): hasilnya DriverResult
            # transient berjejak perintah yang sudah terkirim, bukan
            # pengecualian yang membuang jejak audit perintah yang
            # teraplikasi sebagian di perangkat. SessionRefusedError
            # TIDAK lewat sini: penolakan sesi adalah sinyal tunda
            # tanpa penalti bagi worker, bukan kegagalan urutan ini.
            # Pesan tidak menjanjikan percobaan berikutnya
            # (putaran 384): driver tidak tahu sisa attempt job,
            # dan kelas sekali-percobaan (reboot/reset,
            # max_attempts 1) memang tidak diulang. Hasil
            # perintah ini tidak diketahui apa adanya.
            return _done(
                False,
                f"CLI transport failed while sending "
                f"'{redact_secrets(cmd)}': {redact_secrets(str(exc))} — "
                "the result of this command is unknown and commands "
                "already sent may have been partially applied on the "
                "device; check the device state before retrying",
                transient=True,
                session_poisoned=bool(
                    getattr(exc, "session_poisoned", False)))

        if enter_config:
            sent.append("configure terminal")
            try:
                first = await _send("configure terminal")
            except SessionRefusedError:
                raise
            except DriverError as exc:
                return _transport_done(exc, "configure terminal")
            outputs.append(first)
            if output_truncated(first):
                # Keluaran terpotong cap transport: %Error/prompt
                # konfirmasi sesudah titik potong tidak terlihat, jadi
                # hasil perintah tidak diketahui — bukan sukses
                # (putaran 173 D2, pasangan penolakan marker jalur
                # baca _read). Transient: urutan idempoten diulang.
                return _done(
                    False,
                    "'configure terminal' output was truncated beyond the "
                    "size limit; command result is unknown — "
                    "check the device state before retrying",
                    transient=True)
            if has_confirmation_prompt(first.replace("configure terminal", "", 1)):
                # Prompt konfirmasi pada keluaran configure terminal
                # (putaran 293): tanpa cek ini perintah pertama daftar
                # terkirim sebagai JAWABAN prompt itu, bukan sebagai
                # perintah config, dan urutan berjalan di atas keadaan
                # perangkat yang tidak diketahui. Batalkan seperti
                # jalur per-perintah, jangan auto-"y".
                try:
                    outputs.append(await cli.send_command(
                        confirmation_answer(first, affirmative=False)))
                except asyncio.CancelledError:
                    raise
                except Exception:
                    pass
                return _done(
                    False,
                    "'configure terminal' is waiting for confirmation; "
                    "cancelled, not reported as success")
            if is_error_output(first, ZTE_ERROR_PATTERNS):
                # Sesi sudah di mode config (prompt config
                # menutup keluaran, putaran 473): "configure
                # terminal" ditolak %Error 20200 pada C300,
                # tetapi tujuan masuk config sudah tercapai —
                # lanjutkan urutan, bukan gagal. Teks "(config"
                # pada baris galat berprompt exec bukan bukti itu.
                if not has_config_prompt(first):
                    return _done(False, "OLT refused to enter configuration mode")
        prev_cmd = ""
        for cmd in commands:
            # Perintah dicatat terkirim SEBELUM dikirim: perintah yang
            # timeout tetap sudah mencapai perangkat, dan jejak audit
            # tidak boleh menghilangkannya.
            sent.append(cmd)
            try:
                out = await _send(cmd)
            except SessionRefusedError:
                raise
            except DriverError as exc:
                return _transport_done(exc, cmd)
            outputs.append(out)
            if output_truncated(out):
                # Sama seperti configure terminal di atas: hasil
                # perintah ini tidak diketahui utuh, perintah
                # sesudahnya tidak boleh dikirim di atasnya.
                await _leave_config()
                return _done(
                    False,
                    f"Output of command '{redact_secrets(cmd)}' "
                    "output was truncated beyond the size limit; command "
                    "result is unknown; check the device state "
                    "before retrying",
                    transient=True)
            # Pembacaan timing bisa membuat %Error perintah sebelumnya
            # mendarat di keluaran `exit` berikutnya (terbukti live
            # 2026-12-04: error security-mgmt telnet terbaca pada exit
            # sehingga toleransi perintah opsional tidak kena). Error
            # pada `exit` diatribusikan ke perintah bermakna terakhir.
            effective = prev_cmd if cmd == "exit" and prev_cmd else cmd
            if cmd != "exit":
                prev_cmd = cmd
            # Keluaran memuat echo perintah yang dikirim: nama/SSID sah
            # yang berakhir "(y/n)" membuat baris echo-nya sendiri
            # tampak seperti prompt konfirmasi perangkat. Echo dibuang
            # sebelum menilai; prompt sungguhan datang sesudah echo
            # dan tetap terdeteksi (putaran 86 D2).
            confirm_out = out.replace(cmd, "", 1) if cmd else out
            if has_confirmation_prompt(confirm_out):
                if cmd in preconfirmed:
                    # Operator sudah mengonfirmasi aksi ini di
                    # aplikasi sebelum job dibuat (reboot wajib
                    # confirm=true): prompt perangkat adalah
                    # pengulangan konfirmasi yang sama, dijawab
                    # afirmatif sesuai bentuknya. Sukses hanya
                    # bila jawaban itu kembali ke prompt tanpa
                    # error dan tanpa prompt konfirmasi kedua.
                    answer = confirmation_answer(
                        confirm_out, affirmative=True)
                    sent.append(answer)
                    try:
                        answer_out = await _send(answer)
                    except SessionRefusedError:
                        raise
                    except DriverError as exc:
                        return _transport_done(exc, cmd)
                    outputs.append(answer_out)
                    if output_truncated(answer_out):
                        await _leave_config()
                        return _done(
                            False,
                            f"Output of command '{redact_secrets(cmd)}' "
                            "confirmation was truncated beyond the "
                            "size limit; command result is unknown; "
                            "check the device state before retrying",
                            transient=True)
                    if has_confirmation_prompt(answer_out):
                        try:
                            outputs.append(await cli.send_command(
                                confirmation_answer(
                                    answer_out, affirmative=False)))
                        except asyncio.CancelledError:
                            raise
                        except Exception:
                            pass
                        await _leave_config()
                        return _done(
                            False,
                            f"Command '{redact_secrets(cmd)}' is still "
                            "waiting for confirmation after the "
                            "operator-confirmed answer; cancelled, "
                            "not reported as success")
                    if is_error_output(answer_out, ZTE_ERROR_PATTERNS):
                        await _leave_config()
                        return _done(
                            False,
                            f"OLT rejected command "
                            f"'{redact_secrets(cmd)}' after confirmation; "
                            "commands after it were not sent")
                    out = answer_out
                else:
                    # Batalkan, jangan auto-"y": konfirmasi destruktif tidak boleh
                    # dijawab oleh kode tanpa operator yang sedang menunggu.
                    # Jawaban batal mengikuti bentuk prompt (yes/no
                    # dijawab "no", bukan "n").
                    try:
                        outputs.append(await cli.send_command(
                            confirmation_answer(
                                confirm_out, affirmative=False)))
                    except asyncio.CancelledError:
                        raise
                    except Exception:
                        pass
                    await _leave_config()
                    return _done(
                        False,
                        f"Command '{redact_secrets(cmd)}' is waiting for confirmation; "
                        "cancelled, not reported as success")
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
                if effective in unsupported_ok\
                        and _unsupported_rejection(out):
                    # Penolakan ME ONT sendiri (lihat
                    # _unsupported_rejection): perintahnya
                    # dilewati, inti operasi tetap dinilai
                    # dari perintah lain. Penolakan sintaks
                    # (%Error/%Code lain) tetap menggagalkan
                    # urutan seperti biasa.
                    skipped.append(effective)
                    continue
                await _leave_config()
                return _done(
                    False,
                    f"OLT rejected command '{redact_secrets(effective)}'; commands "
                    "after it were not sent")
            if cmd.startswith(("pon-onu-mng ", "interface ")):
                submode_open = True
            elif cmd == "exit":
                submode_open = False
        exit_out = await _leave_config()
        if output_truncated(exit_out):
            # %Error telat perintah terakhir bisa bersembunyi
            # sesudah titik potong keluaran exit: hasil urutan
            # tidak diketahui, write sesudahnya tidak boleh
            # melaporkannya sukses (putaran 173 D2).
            return _done(
                False,
                "exit output was truncated beyond the size limit; "
                "command result is unknown; check the device "
                "state before retrying",
                transient=True)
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
            if last_cmd in tolerated_ok or (
                    last_cmd in unsupported_ok
                    and _unsupported_rejection(exit_out)):
                skipped.append(last_cmd)
            elif not (last_cmd in absent_ok and is_absence_output(exit_out)):
                return _done(
                    False,
                    f"OLT rejected command '{redact_secrets(last_cmd)}' "
                    "(error seen in exit output)")
        if has_confirmation_prompt(exit_out):
            # Prompt konfirmasi yang baru terbaca pada keluaran exit
            # penutup dijawab "n" seperti jalur per-perintah dan
            # _run_write (putaran 257 D1): tanpa jawaban itu klaim
            # "cancelled" tidak akurat dan perangkat tertinggal di
            # prompt konfirmasi sampai sesi ditutup disconnect.
            try:
                outputs.append(await cli.send_command(
                    confirmation_answer(exit_out, affirmative=False)))
            except asyncio.CancelledError:
                raise
            except Exception:
                pass
            return _done(
                False,
                "exit output is waiting for confirmation; cancelled, "
                "not reported as success")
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
                "konfirmasi": "'write' is waiting for confirmation; cancelled",
                "sibuk": "'write' deferred by device: another configuration "
                         "write is still running",
                "ditolak": "'write' rejected by OLT",
                "tidak_selesai": "'write' did not complete ([OK] did not appear)",
            }[write_fail]
            return _done(
                False,
                f"Commands applied, but {detail} — "
                "configuration has NOT been saved to startup "
                "(lost if the OLT reboots)",
                # write tidak selesai (timeout/sesi putus) dan write
                # sibuk (penulisan lain masih berjalan) bersifat
                # sesaat: job idempoten layak diulang supaya write
                # dicoba lagi, bukan ditutup permanen.
                transient=write_fail in ("tidak_selesai", "sibuk"))
        return _done(True, _skipped_note(skipped))

    async def _read_snmp_config(
            self, cli) -> tuple[str, str | None, str | None]:
        """Teks konfigurasi SNMP device + community terbaca darinya.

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
        # Bukti kosong lengkap (putaran 251 D1): ketiadaan community
        # hanya terbukti oleh keluaran yang cakupannya lengkap,
        # yaitu include yang layak (menyaring seluruh running-config
        # di device) atau running-config utuh berterminator. `show
        # snmp config` yang layak tanpa baris community bukan bukti
        # lengkap (firmware bisa menjawab ringkasan agent tanpa
        # pernah menampilkan community), jadi running-config penuh
        # yang terpotong sesudahnya tetap membatalkan kesimpulan
        # kosong walau fallback_text sudah terisi teks layak itu:
        # bentuk lama membuang last_error terminatornya dan ensure
        # membuat community baru di atas bukti tidak utuh, persis
        # yang dilarang penjaga 131 D3.
        empty_proven = False
        truncated_config = False
        for command in commands:
            try:
                output = await self._read(cli, command)
            except DriverError as exc:
                last_error = exc
                continue
            if is_error_output(output, ZTE_ERROR_PATTERNS):
                # Penolakan perintah adalah galat CLI terakhir
                # (putaran 320 D2): tanpa catatan ini ketiga
                # perintah yang semuanya %Error mengembalikan
                # ("", None, None) seolah konfigurasi terbaca
                # kosong, dan ensure membuat community baru di
                # atas bukti yang tidak utuh. Perintah layak
                # berikutnya tetap menang seperti sebelumnya.
                last_error = DriverError(
                    f"{command} rejected by device")
                continue
            if command == "show running-config"\
                    and not _running_config_complete(output):
                # Konfigurasi penuh terpotong bukan bukti community
                # tidak ada (baris snmp-server bisa sesudah titik
                # potong): jangan jadikan teks layak yang
                # mengizinkan pembuatan community baru di atas
                # community lama yang tidak terlihat (putaran 131
                # D3). Community yang benar-benar terbaca di
                # potongan itu tetap sah, jadi parse dulu.
                read_community, write_community = parse_snmp_communities(output)
                if read_community or write_community:
                    return output, read_community, write_community
                last_error = DriverError(
                    "show running-config does not end with the end terminator; "
                    "SNMP configuration cannot be confirmed complete")
                truncated_config = True
                continue
            if command == "show running-config":
                # Konfigurasi utuh berterminator tanpa community:
                # bukti kosong lengkap.
                empty_proven = True
            elif "include snmp-server community" in command:
                # Include layak menyaring seluruh running-config di
                # device: ketiadaan baris community di keluarannya
                # bukti kosong lengkap walau running-config penuh
                # sesudahnya terpotong.
                empty_proven = True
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
        if truncated_config and not empty_proven:
            # Running-config penuh terpotong tanpa community
            # terbaca dan tidak ada bukti kosong lengkap lain:
            # sebab jujurnya konfigurasi tidak terbukti utuh,
            # bukan "community tidak ada" (putaran 251 D1).
            raise last_error
        if fallback_text is None and last_error is not None:
            raise last_error
        return fallback_text or "", None, None

    async def fetch_snmp_communities(self) -> tuple[str | None, str | None]:
        """Community SNMP (baca, tulis) dari konfigurasi device via CLI.

        Dipakai deteksi otomatis community pada formulir Tambah OLT:
        operator cukup membuktikan akses CLI (SSH/Telnet), community
        dibaca dari konfigurasi device sendiri, bukan ditebak.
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
        dibuktikan tanpa menulis ke device (tidak dilakukan).
        """
        transport = SnmpTransport(
            self._host, community, snmp_port, snmp_version)
        try:
            descr_rows, board_rows = await gather_cancel_on_error(
                transport.bulkwalk(OID_SYS_DESCR),
                transport.bulkwalk(OID_BOARD_NAME),
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            return False
        return bool(descr_rows) and bool(board_rows)

    async def ensure_snmp_communities(
            self, snmp_port: int = 161,
            snmp_version: str = "2c",
            allow_create: bool = True) -> tuple[str | None, str | None, bool, bool, bool | None]:
        """Community SNMP device: baca yang ada, buat bila belum ada.

        Mengembalikan (baca, tulis, dibuat, terverifikasi,
        tulis_terverifikasi). Bila
        konfigurasi belum memuat community, community acak dibuat
        lewat CLI (view 1.3 dipakai ulang bila sudah ada, dibuat
        bila belum), disimpan ke startup lewat write, lalu dibaca
        ulang. Community hasil baca ulang dinilai dari daftar penuh
        device: community baru yang terdaftar dipakai apa adanya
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
        device atau view MIB-2 saja), bukan kegagalan pembuatan.
        `tulis_terverifikasi` adalah uji baca yang sama dengan
        community tulis: True membuktikan community tulis sah dan
        view-nya mencakup ZTE; izin SET tidak dibuktikan (tidak ada
        penulisan uji ke device). None berarti tidak ada
        community tulis terpisah. Galat CLI dilempar sebagai
        DriverError supaya pemanggil menjawab jujur.
        """
        async with self._open_cli() as cli:
            config, read_community, write_community = (
                await self._read_snmp_config(cli))
            if read_community:
                created = False
            elif not allow_create:
                # Beku tulis (putaran 300): jangan kirim perintah
                # konfigurasi; pemanggil menjawab jujur.
                return None, None, False, False, None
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
                    if new_write in write_list:
                        write_community = new_write
                    elif confirmed_write:
                        write_community = confirmed_write
                    else:
                        # Perintah community tulis gagal di tengah
                        # urutan (_send_config berhenti pada error
                        # pertama): kirim ulang perintah tulisnya
                        # sekali dalam sesi yang sama. Mengulang
                        # persist saja membuat community tulis
                        # hilang permanen, karena probe berikutnya
                        # melihat community baca sudah ada dan
                        # jalur pembuatan tidak pernah jalan lagi
                        # (putaran 104 D4).
                        retry = await self._send_config(
                            cli,
                            build_snmp_community_commands(
                                new_read, new_write, view)[-1:],
                            persist=True)
                        reread2, _cr2, confirmed_write2 = (
                            await self._read_snmp_config(cli))
                        _rl2, write_list2 = (
                            parse_snmp_community_lists(reread2))
                        if new_write in write_list2:
                            write_community = new_write
                            applied = retry
                        elif confirmed_write2:
                            write_community = confirmed_write2
                        else:
                            err = DriverError(
                                retry.message or applied.message
                                or "SNMP write community could not be read "
                                   "after creation; check the "
                                   "SNMP device")
                            err.session_poisoned = (
                                retry.session_poisoned
                                or applied.session_poisoned
                                or bool(getattr(cli, "_broken", False)))
                            err.disconnect_incomplete = (
                                bool(getattr(cli, "_broken", False))
                                or any(
                                    r.session_poisoned
                                    and r.disconnect_incomplete
                                    for r in (retry, applied)))
                            self._track_poisoned(cli, err)
                            raise err
                elif read_list:
                    # Community lain terbaca sesudah pembuatan (mis.
                    # terbaca hanya lewat running-config penuh):
                    # community perangkat yang nyata dipakai, bukan
                    # gagal palsu.
                    read_community, write_community = (
                        confirmed_read, confirmed_write)
                else:
                    err = DriverError(
                        applied.message
                        or "SNMP community could not be read after creation; "
                           "check the device SNMP configuration")
                    err.session_poisoned = (
                        applied.session_poisoned
                        or bool(getattr(cli, "_broken", False)))
                    err.disconnect_incomplete = (
                        bool(getattr(cli, "_broken", False))
                        or (applied.session_poisoned
                            and applied.disconnect_incomplete))
                    self._track_poisoned(cli, err)
                    raise err
                if not applied.success:
                    # Perintah teraplikasi (baca ulang membuktikannya)
                    # tetapi langkah write gagal: simpan sekali lagi
                    # sebelum mengaku berhasil.
                    _write_out, write_fail = await self._run_write(cli)
                    if write_fail is not None:
                        err = DriverError(
                            "SNMP community applied in running-config "
                            "but has not been saved to startup yet; try again "
                            "or save the device configuration manually")
                        err.session_poisoned = bool(
                            getattr(cli, "_broken", False))
                        err.disconnect_incomplete = bool(
                            getattr(cli, "_broken", False))
                        self._track_poisoned(cli, err)
                        raise err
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
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            # Pesan galat domain (DriverError/AppError) memang untuk
            # operator; galat tak terduga hanya menyebut nama tipenya
            # supaya detail internal/kredensial dari str(exc) mentah
            # tidak masuk hasil job dan last_error OLT.
            detail = str(exc) if isinstance(exc, DriverError)\
                else type(exc).__name__
            cli_message = f"CLI failed: {detail}"
        else:
            if is_error_output(raw_output, ZTE_ERROR_PATTERNS):
                cli_message = "CLI rejected the command"
            elif not raw_output.strip():
                # Login diterima tetapi perintah dijawab prompt
                # kosong: belum ada satu pun keluaran perintah
                # yang terbaca, jadi jalur CLI belum terbukti
                # (putaran 263 D7; sisi SNMP fungsi ini sudah
                # menuntut baris non-kosong).
                cli_message = "CLI returned no output"
            elif _parse_software_version(raw_output) is None:
                # Keluaran non-kosong bukan bukti ZTE yang
                # menjawab (putaran 291 D12): banner/echo
                # perangkat lain sebelumnya lolos sebagai CLI
                # sehat. Sisi SNMP fungsi ini menuntut walk
                # papan ZTE; sisi CLI menuntut baris versi
                # yang ter-parse, standar yang sama dengan
                # gerbang cli_read fetch_health.
                cli_message = ("CLI output did not contain a "
                               "recognizable software version")
            else:
                cli_ok, cli_message = True, "CLI responded"

        snmp_ok, snmp_message = False, ""
        try:
            rows = await self._snmp.bulkwalk(OID_SYS_UPTIME)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            detail = str(exc) if isinstance(exc, DriverError)\
                else type(exc).__name__
            snmp_message = f"SNMP failed: {detail}"
        else:
            if not rows:
                snmp_message = "SNMP returned no data"
            else:
                # sysUpTime (MIB-2) saja tidak cukup: view community
                # sempit yang hanya mencakup MIB-2 lolos uji itu
                # padahal semua walk ZTE aplikasi kosong, dan job
                # ini akan menandai OLT online sehat. Walk nama
                # papan ZTE wajib ikut menjawab, standar yang sama
                # dengan verifikasi community probe.
                try:
                    board_rows = await self._snmp.bulkwalk(OID_BOARD_NAME)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    detail = str(exc) if isinstance(exc, DriverError)\
                        else type(exc).__name__
                    snmp_message = (
                        "SNMP responded on MIB-2 but the ZTE subtree "
                        f"failed to check: {detail}")
                else:
                    if board_rows:
                        snmp_ok, snmp_message = True, "SNMP responded"
                    else:
                        snmp_message = (
                            "SNMP responded on MIB-2 but the ZTE subtree "
                            "is empty; check the community view")

        # raw_output masuk job.result: redaksi seperti semua pintu keluar
        # driver lain, walau `show version-running` lazimnya bersih.
        return ConnectionCheck(cli_ok=cli_ok, snmp_ok=snmp_ok, cli_message=cli_message,
                               snmp_message=snmp_message, raw_command=command,
                               raw_output=redact_secrets(raw_output))

    async def fetch_health(self) -> OltHealth:
        """`show card` + `show processor` + `show version-running` (semua terverifikasi di
        NEXFIBER-CLI-REFERENCE), temperature dan uptime lewat SNMP. Satu koneksi CLI untuk ketiga
        perintah — ini yang dibagi dengan optical di job sync_olt_metrics.
        """
        # Tiga perintah CLI diisolasi per perintah: satu perintah yang
        # gagal tidak boleh membatalkan dua perintah lain dan seluruh
        # pembacaan SNMP sesudahnya. cli_read hanya True bila ketiganya
        # terbaca DAN ter-parse menghasilkan nilai, supaya cap
        # health_cli_at tidak maju untuk kelompok field yang basi.
        cards_out = processor_out = version_out = ""
        cli_ok = True
        cli_connected = False
        try:
            async with self._open_cli() as cli:
                # Connect diterima perangkat: sesi ini benar-benar
                # dipegang walau perintah di dalamnya nanti ditolak
                # satu per satu (cli_read menilai hasil parse-nya).
                cli_connected = True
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
        if parsed_cards and _card_rows_unresolved(
                cards_out, {c.slot for c in parsed_cards},
                max_slot=self.MAX_SLOT):
            # Baris berbentuk baris kartu yang tidak ter-resolve
            # parser (jumlah port mustahil, token bergeser, slot
            # berkonflik): daftar terparse adalah daftar parsial,
            # dan sinkron menulis kartu non-kosong apa adanya —
            # menimpakan daftar parsial itu menghapus slot kartu
            # nyata dari DB seolah kartunya tidak ada (putaran
            # 209 D2). Perlakukan seperti show card gagal: kartu
            # kosong mempertahankan daftar baik di DB dan cap
            # cli_read tidak maju.
            parsed_cards = []
        # show card gagal/kosong: kartu kerangka dari show processor
        # saja tidak boleh menimpa data kartu baik di DB. Beban
        # CPU/RAM kartu kontrol tetap diambil dari processor.
        load = _parse_processor(processor_out, max_slot=self.MAX_SLOT)
        cards = _merge_card_load(parsed_cards, load) if parsed_cards else []
        software_version = _parse_software_version(version_out)
        # show processor yang menjawab tanpa penanda error tetapi
        # tidak ter-parse menghasilkan satu pun beban (header saja,
        # baris --%, slot berkonflik, persen di luar 0..100) sama
        # tidak terbacanya dengan perintah yang gagal: tanpa gerbang
        # ini cli_read maju dan cap health_cli_at segar padahal
        # CPU/RAM yang tampil basi dan beban per kartu dikosongkan
        # sinkron (putaran 407). Processor parsial tidak dinilai:
        # belum ada transkrip yang membuktikan setiap kartu wajib
        # muncul di show processor.
        processor_read = any(
            cpu is not None and ram is not None for cpu, ram in load.values())
        cli_read = (cli_ok and bool(cards) and software_version is not None
                    and processor_read)
        # CPU kartu kontrol: SENGAJA tidak diubah ke "kartu kontrol" berdasarkan tebakan
        # nama tipe (SCXN/dll) — tidak ada transkrip `show card` terverifikasi yang
        # membedakan kartu kontrol dari kartu layanan di repo ini, jadi menebak tipe
        # bisa menampilkan CPU kartu yang salah. "Kartu pertama ber-CPU" tetap dipakai
        # sampai ada transkrip yang membuktikan penandanya.
        main = next((c for c in cards if c.cpu_pct is not None), None)
        if main is None:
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
            cli_connected=cli_connected,
        )

    async def _list_uplink_ports(self) -> list[str]:
        """Nama port uplink dari SNMP, bukan parsing CLI.

        ifName adalah sumber utama seperti jalur PON (putaran
        291 D10): di produksi ifDescr port berisi deskripsi
        operator ("Uplink utama"), bukan nama interface, jadi
        daftar ifDescr-saja membuang port berdeskripsi dan
        sinkron health menimpakan daftar parsial itu ke
        olt.uplink_ports. ifDescr hanya cadangan bila ifName
        kosong dan model ini menyatakan ifDescr-nya andal
        (C300 IFDESCR_RELIABLE=False: daftar kosong jujur
        mempertahankan daftar inventaris, bukan menimpanya).
        """
        names = await self._uplink_names_from(OID_IF_NAME)
        if not names and self.IFDESCR_RELIABLE:
            names = await self._uplink_names_from(OID_IF_DESCR)
        return sorted(names)

    async def _uplink_names_from(self, oid: str) -> set[str]:
        try:
            rows = await self._snmp.bulkwalk(oid)
        except asyncio.CancelledError:
            raise
        except Exception:
            return set()
        # Normalisasi "-" -> "_" supaya daftar uplink yang tersimpan selalu cocok
        # dengan bentuk yang dikirim UI / dipakai perintah (validasi set_port_config
        # membandingkan bentuk ternormalisasi).
        names = set()
        for _oid, v in rows:
            try:
                names.add(validate_uplink_name(
                    _snmp_text(v), max_slot=self.MAX_SLOT))
            except CommandValidationError:
                continue
        return names

    @staticmethod
    def _scalar_row_value(rows, oid: str):
        """Nilai instance skalar persis "{oid}.0", atau None.

        Skalar MIB-2 (sysUpTime/sysName/sysLocation) hanya sah pada
        instance .0: baris pertama walk bisa instance lebih dalam
        dari agen rusak (mis. .3.0.5 tanpa .3.0) dan nilainya
        bukan bacaan skalar yang diminta (putaran 113, kelas yang
        sama dengan suffix _walk_octets). Instance .0 yang absen
        adalah tidak terbaca, bukan nilai baris lain."""
        target = f"{oid}.0"
        for row_oid, value in rows or []:
            if row_oid == target:
                return value
        return None

    async def _snmp_first_str(self, oid: str) -> str | None:
        """Nilai skalar MIB-2 sebagai teks (sysName/sysLocation).

        Best-effort sama seperti _snmp_first_float: OID tidak dijawab != job gagal.
        """
        try:
            rows = await self._snmp.bulkwalk(oid)
        except asyncio.CancelledError:
            raise
        except Exception:
            return None
        # Teks melebihi lebar kolom sys_name/sys_location (255)
        # menjadi tidak terbaca di sumber, bukan fragmen yang
        # mengaku nama utuh (putaran 179 D16): teks agen rusak
        # yang lebih panjang menggagalkan commit health bila
        # diteruskan apa adanya.
        raw = self._scalar_row_value(rows, oid)
        value = _bounded_text(_snmp_text(raw), 255) if raw is not None else None
        return value or None

    async def _snmp_first_float(self, oid: str, *,
                                scalar: bool = False) -> float | None:
        try:
            rows = await self._snmp.bulkwalk(oid)
        except asyncio.CancelledError:
            raise
        except Exception:
            return None  # kesehatan bersifat best-effort: OID tak ada != job gagal
        # scalar=True (sysUpTime): hanya instance .0 yang sah.
        # Suhu adalah kolom tabel berindeks papan/sensor, jadi
        # baris pertama tetap dipakai seperti sebelumnya.
        raw = self._scalar_row_value(rows, oid) if scalar else (
            rows[0][1] if rows else None)
        # Desimal ASCII polos saja (putaran 307 D2): float()
        # polos menerima notasi ilmiah ("1e2" menjadi 100.0),
        # digit Unicode, dan garis bawah ("1_0" menjadi 10.0)
        # dari agen rusak sebagai pengukuran karangan —
        # disiplin yang sama dengan _snmp_temperature_c
        # (236 D5) dan _as_float (305 D5). bool bukan bacaan
        # agen (str(True) memang gagal regex, dinyatakan
        # eksplisit seperti _snmp_int).
        if raw is None or isinstance(raw, bool) or not re.fullmatch(
                r"[-+]?[0-9]+(?:\.[0-9]+)?", str(raw).strip()):
            return None
        value = float(str(raw).strip())
        # Token digit raksasa menjadi inf lewat float(): NaN
        # yang tersimpan ke kolom Numeric tampil sebagai angka
        # rusak dan int(nan) pada uptime meledak. Non-finite
        # = tidak terbaca.
        return value if math.isfinite(value) else None

    async def _snmp_temperature_c(self) -> float | None:
        # Kolom suhu berindeks papan/sensor: baris pertama walk
        # belum tentu sensor yang dimaksud. Beberapa baris
        # bernilai berbeda berarti sensor ambigu — tidak
        # terbaca jujur, bukan baris pertama menang (putaran
        # 179 D11). Baris-baris sepakat satu nilai tetap sah.
        try:
            rows = await self._snmp.bulkwalk(OID_OLT_TEMPERATURE)
        except asyncio.CancelledError:
            raise
        except Exception:
            return None
        values = set()
        for _oid, raw in rows or []:
            # Disiplin token angka ketat (putaran 236 D5):
            # float() polos menerima notasi ilmiah ("1e2"
            # menjadi 100.0) dari agen rusak sebagai suhu
            # karangan. Bentuk sah hanya desimal polos;
            # nilai persis 0 adalah sentinel belum terukur
            # keluarga DDM yang sama dengan tegangan
            # 0.00/Rx 0.00: sensor OLT yang bekerja tidak
            # pernah tepat 0 C, dan menerimanya menimpa
            # bacaan sah tersimpan.
            if raw is None or (isinstance(raw, str)
                               and not raw.strip()):
                continue  # baris tanpa klaim nilai
            # Disiplin tipe varbind (putaran 317 D4): nilai
            # numerik sah adalah int/float ASN.1 (Integer32,
            # Gauge32, dan kin) atau string numerik kanonis;
            # regex atas str(raw) lama menerima OctetString
            # berteks digit sebagai suhu, varbind bertipe
            # salah dari agen rusak yang disimpan sebagai
            # pengukuran. Desimal tetap sah (pin putaran
            # 113/236: agen mengembalikan suhu pecahan).
            if isinstance(raw, bool):
                return None
            parsed_int = _snmp_int(raw)
            if parsed_int is not None:
                value = float(parsed_int)
            elif isinstance(raw, float) and math.isfinite(raw):
                value = raw
            elif isinstance(raw, str) and re.fullmatch(
                    r"[-+]?[0-9]+(?:\.[0-9]+)?", raw.strip()):
                value = float(raw.strip())
            else:
                # Baris hadir tetapi rusak adalah klaim
                # mustahil, bukan ketiadaan klaim: himpunan
                # sensor tidak terbukti sepakat, jadi suhu
                # tidak terbaca (putaran 301 D6). Melewatinya
                # diam-diam mengklaim nilai sensor lain
                # sebagai suhu OLT.
                return None
            if value == 0:
                continue
            bounded = _bounded_float(value, MIN_TEMPERATURE_C,
                                     MAX_TEMPERATURE_C)
            if bounded is None:
                return None
            values.add(bounded)
        return values.pop() if len(values) == 1 else None

    async def _snmp_uptime_seconds(self) -> int | None:
        try:
            rows = await self._snmp.bulkwalk(OID_SYS_UPTIME)
        except asyncio.CancelledError:
            raise
        except Exception:
            return None
        # TimeTicks adalah bilangan bulat: string pecahan atau
        # notasi ilmiah dari agen rusak bukan ticks sah, dan
        # float() lama memotongnya menjadi uptime karangan
        # (putaran 179 D11). _snmp_int menolak keduanya.
        ticks = _snmp_int(self._scalar_row_value(rows, OID_SYS_UPTIME))
        # TimeTicks SNMP adalah uint32: nilai di atas 2^32-1 berasal
        # dari agen rusak, bukan uptime sah; tanpa batas ini float
        # raksasa meledakkan kolom BigInteger saat commit health.
        if ticks is None or ticks < 0 or ticks > 4_294_967_295:
            return None
        return ticks // 100  # TimeTicks = 1/100 detik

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
        canonical_ports: dict[str, str] = {}
        for name, mode in ports.items():
            canonical = validate_uplink_name(
                name, max_slot=self.MAX_SLOT)
            if canonical in canonical_ports \
                    and canonical_ports[canonical] != mode:
                # Dua ejaan port yang sama (gei-1/5/1 vs
                # gei_1/5/1, beda huruf besar) runtuh ke satu
                # nama kanonis: dict comprehension lama memilih
                # mode terakhir diam-diam dan mode lain hilang
                # tanpa tanda (putaran 305 D2). Mode sama boleh
                # dedupe; mode bertentangan gagal sebelum sesi
                # CLI dibuka.
                raise CommandValidationError(
                    f"Port {canonical} has conflicting VLAN modes: "
                    f"{short_repr(canonical_ports[canonical])} and "
                    f"{short_repr(mode)}")
            canonical_ports[canonical] = mode
        ports = canonical_ports
        removed_ports = tuple(dict.fromkeys(
            validate_uplink_name(name, max_slot=self.MAX_SLOT)
            for name in removed_ports))
        for port_name in removed_ports:
            if port_name in ports:
                raise CommandValidationError(
                    f"Port {port_name} is listed as both added and removed")
        for mode in ports.values():
            if mode not in ("tagged", "untagged"):
                # Mode tak dikenal tidak boleh diam-diam menjadi tagged:
                # payload job lama/rusak harus gagal jujur sebelum perintah
                # apa pun terkirim.
                raise CommandValidationError(f"Invalid VLAN port mode: {short_repr(mode)}")
        if not ports and not removed_ports:
            return DriverResult(success=True, raw_command="", raw_output="",
                                message="No uplink port selected")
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
                state = parse_uplink_config(
                    state_out, max_slot=self.MAX_SLOT).get(port_name, {})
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
                        # Mode tidak terbaca (stanza terpotong/
                        # bergeser) adalah keadaan tidak
                        # diketahui sebelum perintah apa pun
                        # terkirim: retry membaca ulang keadaan
                        # port dan bisa melanjutkan, jadi gagal
                        # permanen hanya memaksa operator
                        # mengulang manual untuk gangguan baca
                        # sesaat (putaran 266 D3).
                        return DriverResult(
                            success=False, transient=True, raw_command="",
                            raw_output=redact_secrets(state_out),
                            message=(f"Port mode {port_name} could not be read from the "
                                     f"device; command not sent"))
                    commands.append(f"switchport vlan {vlan_id} tag")
                commands.append("exit")
            results: list[DriverResult] = []

            def combined(success: bool, message: str = "",
                         transient: bool = False) -> DriverResult:
                result = DriverResult(
                    success=success,
                    raw_command=" ; ".join(r.raw_command for r in results if r.raw_command),
                    raw_output=redact_secrets(
                        "\n".join(r.raw_output for r in results if r.raw_output)),
                    message=message, transient=transient,
                    session_poisoned=bool(
                        getattr(cli, "_broken", False))
                    or any(r.session_poisoned for r in results),
                    # Finalisasi zombie hasil gabungan (putaran
                    # 245): belum terbukti tuntas selama sesi rusak
                    # atau ada hasil bagian yang belum terfinalisasi
                    # bersih; registrasi di bawah membiarkan
                    # transport memfinalisasinya di disconnect.
                    disconnect_incomplete=bool(
                        getattr(cli, "_broken", False))
                    or any(r.session_poisoned
                           and r.disconnect_incomplete
                           for r in results))
                self._track_poisoned(cli, result)
                return result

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
                    "konfirmasi": "'write' is waiting for confirmation; cancelled",
                    "sibuk": "'write' deferred by device: another configuration "
                             "write is still running",
                    "ditolak": "'write' rejected by OLT",
                    "tidak_selesai": "'write' did not complete ([OK] did not appear)",
                }[write_fail]
                return combined(
                    False,
                    f"Commands applied, but {detail} — "
                    "configuration has NOT been saved to startup "
                    "(lost if the OLT reboots)",
                    transient=write_fail in ("tidak_selesai", "sibuk"))
            return combined(True)

    async def fetch_interfaces(self, force: bool = False) -> list[InterfaceStatus]:
        """Status live seluruh port uplink + smartgroup LACP.

        Penemuan port tidak bisa mengandalkan ifDescr: di produksi
        (GBB/WNG C320, TGR C300) ifDescr berisi deskripsi operator
        port PON, bukan nama interface, jadi nama port ditemukan
        dari `show card` lalu diprobe per port. Awalan gei/xgei
        adalah sifat PER PORT, bukan per kartu: kartu SMXA GBB
        port 1/3 gei dan port 2 xgei (uplink 10G yang bekerja),
        kartu HUVQ TGR campuran serupa. Probe lama yang memilih
        satu awalan per kartu membuang port xgei itu sehingga tab
        Uplink hanya menampilkan port mati (keluhan pemilik
        2026-12-08). Nama dari ifDescr yang benar-benar berbentuk
        gei/xgei (firmware lain) tetap digabungkan.

        Tiap port dibaca statusnya (`show interface port-status
        <nama>`; bentuk massal tidak ada di ZXROS) dan stanza
        konfigurasinya live (`show running-config interface
        <nama>`), supaya daftar VLAN tag/untag, mode, dan
        keanggotaan LACP utuh dari device, bukan dari cadangan
        konfigurasi yang bisa basi. Smartgroup ditemukan lewat
        `show interface smartgroup<N>` dan dibaca stanza +
        keadaan protokolnya. Speed terukur port up berasal
        dari SNMP ifHighSpeed (satu walk cepat), bukan kolom
        Speed port-status yang berisi konfigurasi ("auto").

        Bacaan berjalan dalam satu sesi CLI (device
        menserialkan CLI-nya, sesi paralel terukur tidak lebih
        cepat) dan jumlah perintah ditekan lewat port-status
        bentuk rentang per slot/awalan berurutan. Daftar port
        hasil penemuan di-cache 10 menit; status dan stanza
        selalu live. Cache yang tidak menghasilkan baris status
        dibuang dan ditemukan ulang sekali.
        """
        cached = _cached_uplinks(self._host, self._cli_port)
        discovered: dict[str, InterfaceStatus] = {}
        if cached is not None:
            names, groups = cached
            rows = await self._read_uplinks(names, groups, discovered, force=force)
            # Baris penanda port tak terbaca (link None, putaran
            # 236 D3) bukan bukti cache masih sah: cache hanya
            # dipertahankan bila sekurangnya satu port fisik
            # benar-benar terbaca statusnya.
            if any(r.kind == "physical" and r.link is not None
                   for r in rows):
                return rows
            _UPLINK_NAMES_CACHE.pop(
                _uplink_cache_key(self._host, self._cli_port), None)
        names, groups, discovered = await self._discover_uplinks()
        if names or groups:
            _store_uplink_cache(
                _UPLINK_NAMES_CACHE,
                _uplink_cache_key(self._host, self._cli_port),
                (time.monotonic(), list(names), list(groups)),
                _UPLINK_NAMES_TTL_S)
        return await self._read_uplinks(names, groups, discovered, force=force)

    async def _port_status(self, cli, name: str) -> str:
        """Satu `show interface port-status <nama>`, dibaca menunggu prompt.

        `send_command` transport adalah send_command_timing netmiko: ia
        menunggu jeda tetap sesudah keluaran berhenti, terukur 2,2 detik
        per port di WNG (2026-12-03) sehingga 4 port memakan ~9 detik di
        atas ~3,5 detik connect dan tab Uplink lama di skeleton. Bentuk
        prompt-based (`show`, pola yang sama dengan `write` di _run_write)
        kembali begitu prompt device muncul, terukur 0,5 detik dengan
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
            except asyncio.CancelledError:
                # Pembatalan batas keras/shutdown bukan kegagalan
                # prompt: menelannya membuka sesi CLI baru dan
                # mengirim perintah lagi sesudah job dibatalkan
                # (putaran 309 D1; disiplin yang sama dengan
                # cabang inventaris yang sudah meneruskan
                # CancelledError).
                raise
            except Exception:
                pass
        try:
            return await cli.send_command(command)
        except asyncio.CancelledError:
            raise
        except Exception:
            async with self._open_cli() as fresh:
                return await fresh.send_command(command)

    async def _discover_uplinks(
            self) -> tuple[list[str], list[int], dict[str, InterfaceStatus]]:
        """Temukan port uplink fisik + smartgroup dari device.

        Mengembalikan (nama fisik, id smartgroup, baris status
        hasil probe). Baris probe dipakai ulang fase baca supaya
        port-status tidak dibaca dua kali pada panggilan dingin.
        """
        card_out = None
        async with self._open_cli() as cli:
            card_out = await self._read(cli, "show card")
        # %Error bukan "tidak ada kartu": tanpa cek ini penemuan
        # mengembalikan daftar kosong yang sukses palsu (D-P5).
        _raise_on_cli_error("show card", card_out)
        cards = _parse_cards(card_out, max_slot=self.MAX_SLOT)
        if _card_rows_unresolved(
                card_out, {c.slot for c in cards},
                max_slot=self.MAX_SLOT):
            # Baris berbentuk kartu yang tidak ter-resolve
            # parser (port mustahil, token bergeser, slot
            # berkonflik) membuat daftar kartu parsial
            # (putaran 320 D3, cermin fetch_health 209 D2):
            # kartu uplink yang hilang dari daftar tidak
            # pernah diprobe, lalu sinkron VLAN destruktif
            # mengosongkan keanggotaannya dari himpunan
            # parsial itu. Gagal jujur seperti probe
            # unreadable di bawah.
            raise DriverError(
                "Uplink discovery could not resolve every card "
                "row of show card; discovery aborted so VLAN "
                "membership is not cleared from a partial reading")
        candidates: list[tuple[int, int]] = []
        for card in cards:
            if not card.port_count:
                continue
            candidates.extend(
                (card.slot, port) for port in range(1, card.port_count + 1))
        snmp_names = await self._list_uplink_ports()

        found: dict[str, InterfaceStatus] = {}

        async def probe_port(cli, slot: int, port: int) -> str:
            """Probe satu port: "found" | "absent" | "unreadable".

            "absent" hanya bila kedua awalan ditolak sebagai nama
            yang tidak ada (penanda ketiadaan atau %Error 20202
            Invalid input, jawaban perangkat untuk port PON/
            awalan salah). Keluaran lain tanpa baris port yang
            ditanyakan (%Error sesaat, terpotong, kosong, bergeser)
            adalah "unreadable": port itu mungkin ada tetapi
            bacaannya gagal, dan menyamakannya dengan absent
            membuang kartu uplink dari penemuan sehingga sinkron
            VLAN destruktif mengosongkan keanggotaannya (putaran
            263 D6)."""
            absent = True
            for prefix in ("xgei", "gei"):
                asked = f"{prefix}_1/{slot}/{port}"
                out = await self._port_status(cli, asked)
                rows = _parse_port_status(out, max_slot=self.MAX_SLOT)
                # Atribusi (putaran 200 D2, pola 194 D4/197 D2):
                # probe satu port hanya menjawab port itu. Baris
                # port lain pada keluaran bergeser bukan penemuan
                # port tersebut dan tidak membuat kartu ini kartu
                # uplink; port itu ditemukan probe-nya sendiri.
                rows = [row for row in rows if row.name == asked]
                if rows:
                    for row in rows:
                        found[row.name] = row
                    return "found"
                if not (is_error_output(out, ZTE_ERROR_PATTERNS)
                        and (is_absence_output(out)
                             or "invalid input" in out.lower())):
                    absent = False
            return "absent" if absent else "unreadable"

        def _unreadable_card(slot: int, port: int) -> DriverError:
            return DriverError(
                f"Uplink discovery could not read port-status of "
                f"slot {slot} port {port}; discovery aborted so "
                f"VLAN membership is not cleared from a partial "
                f"reading")

        async def probe_card(cli, slot: int, ports: list[int]) -> None:
            # Port 1 kedua awalan ditolak sebagai tidak ada =
            # kartu PON/kontrol: sisa portnya tidak diprobe
            # (hemat belasan perintah). Port 1 tidak terbaca
            # bukan penolakan: port 2 menjadi saksi kedua, dan
            # kartu yang tetap tidak terbaca menggagalkan
            # penemuan jujur alih-alih hilang diam-diam.
            first = await probe_port(cli, slot, ports[0])
            if first == "absent":
                return
            if first == "unreadable":
                if len(ports) == 1:
                    raise _unreadable_card(slot, ports[0])
                second = await probe_port(cli, slot, ports[1])
                if second == "absent":
                    return
                if second == "unreadable":
                    raise _unreadable_card(slot, ports[1])
                # Kartu terbukti uplink lewat port 2: port 1
                # diprobe ulang sekali, dan yang tetap tidak
                # terbaca menggagalkan penemuan (port pembawa
                # tidak boleh hilang dari daftar).
                if await probe_port(cli, slot, ports[0]) == "unreadable":
                    raise _unreadable_card(slot, ports[0])
                rest = ports[2:]
            else:
                rest = ports[1:]
            for port in rest:
                if await probe_port(cli, slot, port) == "unreadable":
                    raise _unreadable_card(slot, port)

        by_card: dict[int, list[int]] = {}
        for slot, port in candidates:
            by_card.setdefault(slot, []).append(port)

        async def probe_extra(cli, name: str) -> None:
            if name in found:
                return
            out = await self._port_status(cli, name)
            for row in _parse_port_status(out, max_slot=self.MAX_SLOT):
                # Atribusi yang sama seperti probe_port (200 D2):
                # hanya baris port yang ditanyakan yang diterima.
                if row.name == name:
                    found[row.name] = row
                    return
            # Nama dari SNMP adalah bukti port itu ada: bacaan
            # yang tidak terbaca (bukan penolakan tidak-ada)
            # menggagalkan penemuan jujur, sama seperti probe
            # kartu, supaya port pembawa tidak hilang dari
            # daftar dan keanggotaan VLAN-nya tidak dikosongkan
            # sinkron destruktif (putaran 263 D6).
            if not (is_error_output(out, ZTE_ERROR_PATTERNS)
                    and (is_absence_output(out)
                         or "invalid input" in out.lower())):
                raise DriverError(
                    f"Uplink discovery could not read port-status "
                    f"of {name}; discovery aborted so VLAN "
                    f"membership is not cleared from a partial "
                    f"reading")

        groups: list[int] = []

        async def probe_groups(cli) -> None:
            # Grup tidak terbaca bukan grup absen (putaran 291
            # D9, pasangan probe_port/probe_extra): bentuk lama
            # menelan semua exception dan menyamakan parse None
            # (absen sah, baris konflik, keluaran rusak) menjadi
            # absen, lalu penemuan parsial itu di-cache 10 menit
            # sehingga grup hilang dari tab Uplink dan sinkron
            # VLAN tertunda tiap siklus yang kebetulan timeout.
            # Penolakan sesi diteruskan apa adanya supaya
            # penundaan tanpa penalti worker tetap bekerja.
            for gid in range(1, _SMARTGROUP_PROBE_MAX + 1):
                try:
                    out = await self._read(cli, f"show interface smartgroup{gid}")
                except SessionRefusedError:
                    raise
                except DriverError as exc:
                    raise DriverError(
                        f"Uplink discovery could not read "
                        f"smartgroup{gid}; discovery aborted so "
                        f"group membership is not cleared from a "
                        f"partial reading: {exc}") from exc
                if _parse_smartgroup_state(out, gid) is not None:
                    groups.append(gid)
                elif not (is_error_output(out, ZTE_ERROR_PATTERNS)
                          and (is_absence_output(out)
                               or "invalid input" in out.lower()
                               # Penanda absen smartgroup GBB
                               # "%Code 1001: Error, no such an
                               # interface exist." tidak memuat
                               # satu pun ABSENCE_MARKERS umum.
                               or "no such an interface"
                               in out.lower())):
                    raise DriverError(
                        f"Uplink discovery could not read "
                        f"smartgroup{gid}; discovery aborted so "
                        f"group membership is not cleared from a "
                        f"partial reading")

        tasks: list = []
        for slot, ports in sorted(by_card.items()):
            tasks.append(lambda cli, s=slot, p=ports: probe_card(cli, s, p))
        for name in snmp_names:
            tasks.append(lambda cli, n=name: probe_extra(cli, n))
        tasks.append(probe_groups)
        await self._run_cli_tasks(tasks)
        names = sorted(found, key=_uplink_sort_key)
        return names, sorted(groups), found

    async def _run_cli_tasks(self, tasks: list) -> None:
        """Jalankan tugas baca CLI berurutan dalam satu sesi.

        Sesi paralel tidak mempercepat bacaan ini: device
        menserialkan pemrosesan CLI-nya (terukur TGR 2026-12-08:
        6 stanza 8,1 detik satu sesi vs 8,5 detik tiga sesi),
        jadi satu sesi menghindari penolakan sesi dan biaya
        connect berulang. Speed datang dari pengurangan
        jumlah perintah (port-status rentang), bukan paralelisme.
        """
        if not tasks:
            return
        async with self._open_cli() as cli:
            for task in tasks:
                await task(cli)

    async def _port_status_range(
            self, cli, names: list[str]) -> dict[str, InterfaceStatus]:
        """Status sekumpulan port se-slot se-awalan berurutan.

        Bentuk rentang `gei_1/10/1-4` dijawab device bila
        seluruh port rentang itu ada dengan awalan sama (TGR);
        rentang campuran gei/xgei ditolak (GBB). Rentang yang
        tidak menghasilkan baris untuk suatu port jatuh ke
        bacaan per port untuk port itu, jadi hasilnya tidak
        pernah lebih sedikit dari bacaan per port."""
        rows: dict[str, InterfaceStatus] = {}
        # Bacaan ini hanya boleh menjawab port yang diminta
        # (putaran 194 D4): baris ekstra dari keluaran rentang
        # (port di luar rentang, awalan lain) bukan port yang
        # ditemukan/diminta pemanggil, dan menerimanya
        # memasukkan port karangan ke daftar uplink akhir.
        # Port yang tidak terjawab rentang tetap jatuh ke
        # bacaan per port di bawah.
        wanted = set(names)
        if len(names) > 1:
            parts = [_uplink_parts(n, max_slot=self.MAX_SLOT) for n in names]
            if all(p is not None for p in parts):
                prefix, rack, slot, first = parts[0]
                last = parts[-1][3]
                command = (f"show interface port-status "
                           f"{prefix}_{rack}/{slot}/{first}-{last}")
                try:
                    out = await self._read(cli, command)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    out = ""
                for row in _parse_port_status(out, max_slot=self.MAX_SLOT):
                    if row.name in wanted:
                        rows[row.name] = row
        for name in names:
            if name not in rows:
                for row in _parse_port_status(
                        await self._port_status(cli, name),
                        max_slot=self.MAX_SLOT):
                    # Bacaan per port hanya boleh menjawab port
                    # yang ditanyakan perintah itu (putaran 197
                    # D2, kelanjutan D194-4): baris port lain yang
                    # masih termasuk wanted pada keluaran perintah
                    # port ini adalah keluaran bergeser/echo, dan
                    # menerimanya mengisi port itu tanpa bacaan
                    # per portnya sendiri lalu melewati bacaan
                    # sahnya. Port itu tetap jatuh ke bacaan per
                    # portnya pada iterasinya sendiri.
                    if row.name == name:
                        rows[row.name] = row
        return rows

    async def _read_uplinks(
            self, names: list[str], groups: list[int],
            discovered: dict[str, InterfaceStatus],
            *, force: bool = False) -> list[InterfaceStatus]:
        """Baca status live tiap port + stanza (cache 60 detik
        kecuali force), rakit baris akhir."""
        rows: dict[str, InterfaceStatus] = dict(discovered)
        cache_key = _uplink_cache_key(self._host, self._cli_port)
        stanzas: dict[str, dict] = {}
        stanza_fresh = False
        if not force:
            hit = _UPLINK_STANZA_CACHE.get(cache_key)
            if hit is not None and time.monotonic() - hit[0] <= _UPLINK_STANZA_TTL_S:
                stanzas = {k: dict(v) for k, v in hit[1].items()}
                stanza_fresh = True
            elif hit is not None:
                _UPLINK_STANZA_CACHE.pop(cache_key, None)
        group_states: dict[int, tuple[str, str]] = {}

        async def read_statuses(cli) -> None:
            missing = [n for n in names if n not in rows]
            for run in _uplink_runs(missing, max_slot=self.MAX_SLOT):
                rows.update(await self._port_status_range(cli, run))

        async def read_stanza(cli, name: str) -> None:
            try:
                text = await self._read(
                    cli, f"show running-config interface {name}")
            except asyncio.CancelledError:
                raise
            except Exception:
                return
            parsed = parse_uplink_config(
                text, max_slot=self.MAX_SLOT).get(name)
            if parsed is not None:
                stanzas[name] = parsed

        async def read_group(cli, gid: int, stanza_cached: bool = False) -> None:
            name = f"smartgroup{gid}"
            try:
                out = await self._read(cli, f"show interface {name}")
            except asyncio.CancelledError:
                raise
            except Exception:
                return
            state = _parse_smartgroup_state(out, gid)
            if state is None:
                return
            group_states[gid] = state
            if stanza_cached:
                return
            try:
                text = await self._read(
                    cli, f"show running-config interface {name}")
            except asyncio.CancelledError:
                raise
            except Exception:
                return
            parsed = parse_uplink_config(
                text, max_slot=self.MAX_SLOT).get(name)
            if parsed is not None:
                stanzas[name] = parsed

        async def read_speeds() -> dict[tuple[int, int], int]:
            # gather_cancel_on_error, bukan gather polos (putaran
            # 201 E, kelas kebocoran putaran 161): walk yang gagal
            # membatalkan walk saudaranya dan menunggunya berhenti,
            # bukan meninggalkannya yatim membebani agen yang baru
            # saja gagal. Batas waktu sendiri (_UPLINK_SPEED_
            # TIMEOUT_S): kecepatan adalah pengayaan, walk lambat
            # tidak boleh menahan bacaan uplink sampai batas walk
            # 180 detik. Gagal/timeout = tidak diketahui ({}),
            # pembatalan pemanggil diteruskan apa adanya.
            try:
                high, oper = await asyncio.wait_for(
                    gather_cancel_on_error(
                        self._snmp.bulkwalk(OID_IF_HIGH_SPEED),
                        self._snmp.bulkwalk(OID_IF_OPER_STATUS)),
                    timeout=_UPLINK_SPEED_TIMEOUT_S)
            except asyncio.CancelledError:
                raise
            except Exception:
                return {}
            return _actual_speeds_from_snmp(
                high, oper, max_slot=self.MAX_SLOT)

        tasks: list = [read_statuses]
        if not stanza_fresh:
            for name in names:
                tasks.append(lambda cli, n=name: read_stanza(cli, n))
        for gid in groups:
            tasks.append(lambda cli, g=gid: read_group(cli, g, stanza_fresh))
        # Cabang yang gagal membatalkan cabang lain (putaran 201
        # E): gather polos meneruskan kegagalan CLI seketika
        # tetapi task kecepatan tetap berjalan yatim di latar.
        speeds, _ = await gather_cancel_on_error(
            read_speeds(), self._run_cli_tasks(tasks))
        if not stanza_fresh and stanzas:
            _store_uplink_cache(
                _UPLINK_STANZA_CACHE, cache_key,
                (time.monotonic(),
                 {k: dict(v) for k, v in stanzas.items()}),
                _UPLINK_STANZA_TTL_S)

        out: list[InterfaceStatus] = []
        # Nama yang diminta (hasil penemuan/cache) tetapi
        # statusnya tidak terparse (mis. port-status menjawab
        # %Error) wajib tetap tampil sebagai baris penanda
        # stanza_read=False (putaran 236 D3): tanpa baris itu
        # konsumen menilai kelengkapan hanya atas baris yang
        # kembali, lalu sinkron destruktif mengosongkan
        # keanggotaan VLAN port yang bacaannya gagal dan
        # membuang port itu dari olt.uplink_ports.
        markers = {name for name in names if name not in rows}
        for name in markers:
            rows[name] = InterfaceStatus(name=name, kind="physical")
        for name in sorted(rows, key=_uplink_sort_key):
            row = rows[name]
            if name in markers:
                # Status tidak terparse berarti keberadaan/
                # keadaan port belum terbukti: stanza yang
                # kebetulan terbaca tidak boleh mengangkat
                # penanda ini menjadi terbaca utuh, dan
                # field stanza-nya tidak ditampilkan sebagai
                # fakta port yang statusnya gagal dibaca.
                row.stanza_read = False
            else:
                stanza = stanzas.get(name) or {}
                _apply_uplink_stanza(row, stanza)
                row.stanza_read = name in stanzas\
                    and not stanza.get("vlan_unknown")
            parts = _uplink_parts(name, max_slot=self.MAX_SLOT)
            if parts is not None:
                actual = speeds.get((parts[2], parts[3]))
                if actual is not None and row.link == "up":
                    row.actual_speed_mbps = actual
            out.append(row)
        members: dict[int, list[str]] = {}
        for row in out:
            if row.lacp_group is not None:
                members.setdefault(row.lacp_group, []).append(row.name)
        # Grup yang diminta tetapi keadaannya tidak terbaca
        # ikut tampil sebagai penanda stanza_read=False,
        # alasan yang sama dengan port fisik di atas (236 D3).
        for gid in groups:
            if gid not in group_states:
                out.append(InterfaceStatus(
                    name=f"smartgroup{gid}", kind="smartgroup",
                    members=members.get(gid, [])))
        for gid in sorted(group_states):
            admin, link = group_states[gid]
            stanza = stanzas.get(f"smartgroup{gid}") or {}
            group_row = InterfaceStatus(
                name=f"smartgroup{gid}", kind="smartgroup",
                admin_status="activate" if admin == "up" else "deactivate",
                link=link, members=members.get(gid, []))
            _apply_uplink_stanza(group_row, stanza)
            group_row.stanza_read = (
                f"smartgroup{gid}" in stanzas
                and not stanza.get("vlan_unknown"))
            # Kecepatan grup hanya terbukti bila SEMUA member
            # up kecepatannya terbaca (putaran 287 D3):
            # menjumlah subset yang terbaca menyajikan
            # kapasitas sebagian sebagai kapasitas agregat
            # utuh. Member up berkecepatan tidak diketahui
            # membuat kecepatan grup tidak diketahui (None),
            # pola jujur yang sama dengan field uplink lain.
            up_members = [r for r in out
                          if r.lacp_group == gid and r.link == "up"]
            if link == "up" and up_members and all(
                    r.actual_speed_mbps is not None for r in up_members):
                group_row.actual_speed_mbps = sum(
                    r.actual_speed_mbps for r in up_members)
            out.append(group_row)
        return out

    async def set_port_config(self, port: str, auto_nego: str, speed: str | None,
                              duplex: str | None) -> DriverResult:
        """Auto-negotiation / speed / duplex satu port uplink.

        Sintaks ZXROS (mode config-if): `negotiation auto` / `no negotiation auto` +
        `speed <mbps>` + `duplex <full|half>`. Validasi dilakukan di sini supaya tidak ada
        command setengah jadi yang terkirim ke device.
        """
        commands = build_port_config_commands(
            port, auto_nego, speed, duplex, max_slot=self.MAX_SLOT)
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
        # Penanda kosong terjangkar baris galat lewat definisi
        # ketiadaan bersama (269 D9): substring bebas atas
        # seluruh keluaran membiarkan frasa itu di luar baris
        # galat sah menekan %Error sungguhan. Jawaban sah
        # "%Code 62310...: No related information to show"
        # tetap lolos karena barisnya berawalan %.
        empty_marker = is_absence_output(output)
        # Scan parsial ber-%Error sesudah baris sah tetap scan gagal
        # (D3): mengembalikan rows akan me-wipe pending lain yang
        # tidak terlihat di potongan itu.
        if not empty_marker and\
                is_error_output(output, ZTE_ERROR_PATTERNS):
            from app.core.exceptions import DriverError

            raise DriverError(
                f"show gpon onu uncfg rejected by device: "
                f"{redact_secrets(output.strip())[:200]}")
        # Scan parsial berbaris tak ter-resolve tetap scan gagal
        # (putaran 206 D2): baris berbentuk uncfg yang serialnya
        # rusak, posisinya mustahil, atau serialnya berkonflik
        # dilewati parser, dan mengembalikan baris sisanya akan
        # me-wipe pending serial itu di sinkron (delete not-in
        # seen) seolah ONU-nya hilang dari perangkat, padahal
        # baris perangkatnya ada tetapi tidak terbaca utuh.
        unresolved = _uncfg_unresolved(
            output, rows, max_slot=self.MAX_SLOT)
        if unresolved:
            from app.core.exceptions import DriverError

            raise DriverError(
                "show gpon onu uncfg: partial scan "
                f"({unresolved} unresolved ONU rows); "
                "pending list unchanged")
        if rows:
            return rows
        if empty_marker:
            return []
        if is_error_output(output, ZTE_ERROR_PATTERNS):
            from app.core.exceptions import DriverError
            # Pesan ini masuk job.error_message: keluaran perangkat
            # diredaksi dulu seperti semua pintu keluar driver lain.
            raise DriverError(
                f"show gpon onu uncfg rejected by device: "
                f"{redact_secrets(output.strip())[:200]}")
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
                "show gpon onu uncfg: device output could not be parsed "
                f"({len(substantive)} rows without a valid ONU row); "
                "pending list unchanged")
        return rows

    async def authorize(self, req: AuthorizeRequest) -> DriverResult:
        """Otorisasi idempoten: entry yang sudah ada bukan kegagalan.

        Bukti produksi 2026-12-03: resync ONU yang sudah terdaftar ditolak
        device dengan `%Code 62391-GPONSRV : The entry is existed. This is
        a re-create operation.` pada perintah `onu <id> type ... sn ...`, dan
        penolakan itu menghentikan seluruh urutan sehingga profil/VLAN/nama
        tidak pernah diterapkan ulang dan ONU sehat ditandai failed. Alur
        kini: blok pembuatan dikirim terpisah; penolakan entry-exists
        diverifikasi serialnya lewat baseinfo (index yang sama harus memang
        serial ini), lalu blok penerapan (nama/deskripsi/tcont/gemport/
        service-port) tetap dikirim. Serial berbeda di index itu = gagal
        jujur, konfigurasi tidak diterapkan ke ONU yang salah.
        """
        # Posisi dinilai terhadap batas slot model ini sebelum
        # sesi dibuka (putaran 257 D3): builder authorize memakai
        # batas keluarga 64, jadi slot 33..64 pada C300 (MAX_SLOT
        # 32) sebelumnya terkirim ke perangkat dan ditolak %Error
        # generik, bukan 422 permanen seperti posisi mustahil
        # lain. _onu_iface meneruskan hook model yang sama dengan
        # modify dan jalur tulis lain.
        self._onu_iface(req.slot, req.port, req.onu_id)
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
                    # Kegagalan baca ini keadaan tidak diketahui
                    # (agen sibuk/keluaran sesaat) dan belum ada
                    # perintah penerapan yang terkirim, jadi
                    # retry bisa memverifikasi serialnya; konflik
                    # serial terparse di bawah tetap permanen
                    # (putaran 266 D4).
                    return DriverResult(
                        success=False, transient=True,
                        raw_command=created.raw_command,
                        raw_output=redact_secrets("\n".join(outputs)),
                        message="ONU entry already exists but baseinfo failed "
                                "to be read for serial verification")
                serial, _onu_type = _parse_onu_baseinfo(baseinfo_out, max_slot=self.MAX_SLOT).get(
                    (req.slot, req.port, req.onu_id), (None, None))
                if not serial:
                    # Serial posisi tidak ter-resolve (baris rusak,
                    # dua serial berkonflik, atau posisi absen dari
                    # keluaran): parser menandainya None = tidak
                    # diketahui, bukan bukti serial lain. Kegagalan
                    # baca sesaat seperti cabang %Error di atas —
                    # transient supaya retry memverifikasi ulang,
                    # bukan konflik permanen karangan (289 D2).
                    # Penerapan tetap tidak dikirim: keamanan
                    # terhadap ONU salah tidak berubah.
                    return DriverResult(
                        success=False, transient=True,
                        raw_command=created.raw_command,
                        raw_output=redact_secrets("\n".join(outputs)),
                        message="ONU entry already exists but its serial "
                                "could not be verified from baseinfo")
                # Perbandingan ternormalisasi kedua sisi
                # (putaran 291 D14): builder create men-strip
                # serial sebelum validasi, jadi baris warisan
                # ber-spasi tepi yang create-nya sukses tidak
                # boleh gagal permanen "serial lain" di
                # verifikasi ini pada tiap retry.
                if normalize_serial(serial) != normalize_serial(
                        req.serial_number):
                    return DriverResult(
                        success=False, raw_command=created.raw_command,
                        raw_output=redact_secrets("\n".join(outputs)),
                        message=f"ONU ID {req.onu_id} is already used by another serial "
                                "on the device")
            # Penerapan sebagai upsert: baca keadaan interface saat ini,
            # kirim hanya yang belum ada atau berbeda (konsep pemilik
            # 2026-12-04). Entry yang baru dibuat tetap wajib write
            # walau selisihnya kosong, supaya entry-nya tersimpan.
            running = await self._read_onu_state(
                cli, f"gpon-onu_1/{req.slot}/{req.port}:{req.onu_id}")
            outputs.append(running)
            iface_state, mng_state = parse_onu_running_state(
                running, expected=(req.slot, req.port, req.onu_id))
            if iface_state is None:
                apply_cmds = build_authorize_apply_commands(req)
            else:
                apply_cmds = build_authorize_apply_upsert(req, iface_state)
            if not apply_cmds and not created.success \
                    and not (req.mgmt_mode == "inactive"
                             or (req.mgmt_vlan and req.mgmt_profile)):
                # Entry lama dan perangkat sudah persis seperti
                # diminta. Tetap write: kecocokan ini bisa lahir dari
                # percobaan sebelumnya yang write-nya gagal. Bila
                # templat penuh diminta, kecocokan interface saja
                # tidak membuktikan blok pon-onu-mng lengkap:
                # lanjut ke pengiriman templat di bawah.
                return await self._persist_running(
                    cli, "\n".join(outputs),
                    "Configuration already matches on the device; "
                    "no commands sent",
                    command_prefix=" ; ".join(
                        part for part in sent if part))
            if not apply_cmds:
                apply_cmds = [f"interface gpon-onu_1/{req.slot}/{req.port}:{req.onu_id}",
                              "exit"]
            applied = await self._send_config(
                cli, apply_cmds, persist=True,
                absent_ok=frozenset({"no service-port 1"}))
            outputs.append(applied.raw_output)
            sent.append(applied.raw_command)
            if applied.success and req.vlan_id and (
                    req.mgmt_mode == "inactive"
                    or (req.mgmt_vlan and req.mgmt_profile)):
                # Templat penuh (2026-12-11): authorize dan
                # replace berakhir dengan konfigurasi manajemen
                # + TR-069 lengkap seperti templat SmartOLT,
                # bukan hanya tcont 1/service-port 1. Kegagalan
                # templat adalah kegagalan authorize yang jujur
                # (retry idempoten lewat bongkar-dulu builder),
                # bukan sukses separuh yang menyembunyikan ONU
                # tanpa jalur manajemen. security-mgmt LAN dan
                # dhcp-ip ethuni di luar port fisik ONT hanya
                # dilewati pada penolakan ME 63990.
                template_cmds = za.build_onu_full_template(
                    req.slot, req.port, req.onu_id,
                    wan_vlan=req.vlan_id,
                    mgmt_vlan=req.mgmt_vlan or req.vlan_id,
                    mgmt_profile=req.mgmt_profile or "default",
                    mgmt_mode=req.mgmt_mode,
                    mgmt_ip=req.mgmt_ip,
                    mgmt_subnet_mask=req.mgmt_subnet_mask,
                    mgmt_gateway=req.mgmt_gateway,
                    wan_remote=req.wan_remote,
                    tr069_url=req.tr069_acs_url,
                    tr069_username=req.tr069_username,
                    tr069_password=req.tr069_password,
                    tr069_priority=req.tr069_priority,
                    eth_port_count=req.eth_port_count,
                    # Keadaan terbaca yang sama dengan upsert
                    # blok penerapan (blok itu tidak menyentuh
                    # service-port 2/pon-onu-mng, jadi bacaan
                    # ini masih berlaku): templat tidak
                    # membongkar target yang terbukti belum
                    # ada (putaran 378, job 232883 TGR C300).
                    iface_state=iface_state, mng_state=mng_state)
                templated = await self._send_config(
                    cli, template_cmds, persist=True,
                    absent_ok=frozenset(
                        c for c in template_cmds
                        if c.startswith("no ")),
                    unsupported_ok=frozenset(
                        c for c in template_cmds
                        if c.startswith(("security-mgmt 998",
                                         "security-mgmt 999",
                                         "security-mgmt 1 ",
                                         "security-mgmt 2 ",
                                         "dhcp-ip ethuni"))))
                outputs.append(templated.raw_output)
                sent.append(templated.raw_command)
                if not templated.success:
                    applied = templated
            raw_command = " ; ".join(part for part in sent if part)
            if not applied.success:
                result = DriverResult(
                    success=False, raw_command=raw_command,
                    raw_output=redact_secrets("\n".join(outputs)),
                    message=applied.message,
                    transient=applied.transient,
                    session_poisoned=applied.session_poisoned,
                    disconnect_incomplete=applied.disconnect_incomplete)
                self._track_poisoned(cli, result)
                return result
            result = DriverResult(success=True, raw_command=raw_command,
                                  raw_output=redact_secrets("\n".join(outputs)))
            return await self._verify_onu_text_fields(
                cli, self._onu_iface(req.slot, req.port, req.onu_id),
                (req.slot, req.port, req.onu_id),
                {"name": req.name, "description": req.description},
                result)

    async def modify(self, req: ModifyRequest) -> DriverResult:
        # PRD 4.2: ZTE needs delete-then-recreate for active VLAN changes; plain attribute
        # edits (name/profile) can apply in-place via the onu interface block.
        # Pemetaan arah sama persis dengan authorize: upload -> tcont 1, download ->
        # gemport traffic-limit. Tcont adalah arah upload saja; download tidak pernah
        # dikirim sebagai tcont.
        # Validasi token sebelum sesi CLI dibuka: nama/profil tidak sah
        # harus gagal di builder, bukan sesudah koneksi ke OLT.
        if req.name:
            za.validate_cli_text(req.name, "ONU Name")
        if req.upload_profile:
            za.validate_profile_name(req.upload_profile)
        if req.download_profile:
            za.validate_profile_name(req.download_profile)
        onu_iface = self._onu_iface(req.slot, req.port, req.onu_id)
        async with self._open_cli() as cli:
            # Upsert: baca keadaan interface, kirim hanya selisihnya.
            running = await self._read_onu_state(cli, onu_iface)
            iface_state, _mng_state = parse_onu_running_state(
                running, expected=(req.slot, req.port, req.onu_id))
            if iface_state is None:
                commands = [f"interface {onu_iface}"]
                if req.name:
                    commands.append(
                        f"name {za.validate_cli_text(req.name, 'ONU Name')}")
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
                if req.name and iface_state.get("name") !=\
                        za.validate_cli_text(req.name, "ONU Name"):
                    commands.append(
                        f"name {za.validate_cli_text(req.name, 'ONU Name')}")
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
                    return await self._persist_running(
                        cli, running,
                        "Configuration already matches on the device; "
                        "no commands sent")
                commands = [f"interface {onu_iface}", *commands, "exit"]
            result = await self._send_config(cli, commands, persist=True)
            if not result.success:
                return result
            return await self._verify_onu_text_fields(
                cli, onu_iface, (req.slot, req.port, req.onu_id),
                {"name": req.name}, result)

    async def delete(self, slot: int, port: int, onu_id: int,
                     expected_serial: str | None = None) -> DriverResult:
        # Sintaks `no onu <id>` dari seksi produksi NEXFIBER-CLI-REFERENCE
        # "Ubah — Reboot dan hapus ONU"; jalur ini berjalan sebagai job
        # produksi (hapus operator + auto-hapus ONU hantu berpenjaga).
        _require_position(slot, port, onu_id, max_slot=self.MAX_SLOT)
        iface = self._olt_iface(slot, port)
        commands = [f"interface {iface}", f"no onu {onu_id}", "exit"]
        async with self._open_cli() as cli:
            if expected_serial is not None:
                # Verifikasi serial posisi dalam sesi yang sama
                # (2026-12-11): gerbang serial terpisah membuka
                # sesi CLI kedua dan membaca baseinfo PON penuh,
                # membuat hapus memakan sekitar 47 detik.
                # Putusan mismatch/unverified gagal sebelum
                # perintah tulis apa pun, sama seperti gerbang
                # _require_position_serial di service.
                output = await self._read(
                    cli, f"show gpon onu baseinfo {iface}",
                    read_timeout=120)
                verdict = self._serial_verdict_from_baseinfo(
                    output, slot, port, onu_id, expected_serial)
                if verdict == "mismatch":
                    from app.core.exceptions import DriverError
                    raise DriverError(
                        "The ONU serial at this position differs from "
                        "the stored data; run an inventory sync to "
                        "update the position")
                if verdict not in ("ok", "absent"):
                    from app.core.exceptions import DriverError
                    raise DriverError(
                        "The ONU serial at this position could not be "
                        "read from the device; write commands are "
                        "held until the position is verified")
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
        _require_position(slot, port, onu_id, max_slot=self.MAX_SLOT)
        commands = za.build_state(slot, port, onu_id, enabled=enabled)
        async with self._open_cli() as cli:
            return await self._send_config(cli, commands, persist=True)

    async def set_pon_admin(self, slot: int, port: int, enabled: bool) -> DriverResult:
        """Aktif/nonaktif admin satu port PON (shutdown/no shutdown).

        Sintaks terverifikasi live 2026-12-09 di WNG C320 port
        1/2/10 dan TGR C300 port 1/5/1 (port tanpa ONU): stanza
        interface memuat baris `shutdown` atau `no shutdown`, dan
        `show interface` menjawab "is deactivate"/"is activate".
        Tulis konfigurasi: persist=True. Sukses hanya diakui
        sesudah stanza terbaca ulang sesuai tujuan; bacaan yang
        tidak cocok atau tidak terbaca adalah kegagalan jujur,
        bukan sukses karangan. Keadaan oper hasil bacaan ulang
        ikut dikembalikan lewat pesan terstruktur di raw_output
        agar pemanggil menyimpan oper_state yang terbukti.
        """
        _require_position(slot, port, None, max_slot=self.MAX_SLOT)
        if not isinstance(enabled, bool):
            raise CommandValidationError(
                f"PON port admin state must be boolean, got {short_repr(enabled)}")
        iface = za.olt_iface(slot, port)
        commands = [f"interface {iface}",
                    "no shutdown" if enabled else "shutdown", "exit"]
        async with self._open_cli() as cli:
            result = await self._send_config(cli, commands, persist=True)
            if not result.success:
                return result
            stanza = await self._read(
                cli, f"show running-config interface {iface}")
            _raise_on_cli_error(
                f"show running-config interface {iface}", stanza)
            # Atribusi ke port ini (putaran 200 D1): stanza port
            # lain pada bacaan bergeser bukan bukti port ini.
            admin = parse_pon_admin_stanza(stanza, slot, port)
            if admin is not enabled:
                # Stanza tidak terbaca (admin None: terpotong/
                # bergeser) adalah keadaan tidak diketahui,
                # bukan bukti perintah ditolak: perintah sudah
                # terkirim dan terpersist, retry idempoten
                # (shutdown/no shutdown yang sama) bisa
                # membuktikan ulang. Stanza terparse yang
                # menunjukkan keadaan berlawanan adalah bukti
                # perangkat tidak menerapkan perintah dan tetap
                # permanen (putaran 266 D2).
                return DriverResult(
                    success=False, transient=admin is None,
                    raw_command=result.raw_command,
                    raw_output=redact_secrets(stanza),
                    message=(f"Admin state of {iface} was not proven "
                             f"{'active' if enabled else 'inactive'} "
                             f"after the command was sent"))
            show = await self._read(cli, f"show interface {iface}")
            oper = parse_pon_oper_state(show, slot, port)
            label = "enabled" if enabled else "disabled"
            return DriverResult(
                success=True, raw_command=result.raw_command,
                raw_output=redact_secrets(show),
                message=f"Port PON {iface} {label}; oper {oper or 'unknown'}")

    async def reboot(self, slot: int, port: int, onu_id: int) -> DriverResult:
        """Reboot ONU lewat pon-onu-mng (job produksi reboot_onu).

        `configure terminal` lalu `pon-onu-mng <iface>` / `reboot` /
        `exit`, jawaban reboot ditunggu sampai 120 detik.
        `pon-onu-mng` hanya sah di mode config pada keluarga ini:
        semua jalur terbukti (authorize, aksi ONU) masuk mode itu
        dulu, dan percobaan tanpa configure terminal ditolak live
        di TGR C300 2026-12-13 (job 238185, item 6 terbuka lagi).
        Urutan SmartOLT tanpa configure terminal bukan bukti:
        reboot_onu SmartOLT mengembalikan sukses tanpa memeriksa
        log sama sekali. Kegagalan awal job 233642 (timeout 30
        detik membaca keluaran reboot) ditangani preconfirmed dan
        timeout 120 detik di bawah, bukan dengan melepas mode
        config.
        Operator sudah mengonfirmasi reboot di aplikasi
        (confirm=true, job sekali-percobaan), jadi prompt
        konfirmasi perangkat dijawab afirmatif (preconfirmed);
        sukses hanya bila prompt kembali tanpa error sesudahnya.
        Bukan tulis konfigurasi: tanpa `write` (persist=False).
        Rack dari `za.onu_iface` (lihat RACK di sana).
        """
        _require_position(slot, port, onu_id, max_slot=self.MAX_SLOT)
        commands = [f"pon-onu-mng {za.onu_iface(slot, port, onu_id)}", "reboot", "exit"]
        async with self._open_cli() as cli:
            return await self._send_config(
                cli, commands, persist=False, enter_config=True,
                preconfirmed=frozenset({"reboot"}),
                command_read_timeouts={"reboot": 120})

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
        _require_position(slot, port, onu_id, max_slot=self.MAX_SLOT)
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
        """ONU terdaftar + VLAN device dalam SATU sesi CLI (read-only).

        Terverifikasi di OLT SBI (C300, read-only, 2026-10-24):
        - `show gpon onu state` TANPA argumen memang jalan dan mengembalikan seluruh PON
          (39 baris) — ini sumber posisi + phase state.
        - `show gpon onu baseinfo` tanpa argumen DITOLAK (`%Error 20203: Incomplete
          command`), jadi SN/tipe harus diambil per PON yang benar-benar punya ONU.
        - `show vlan summary` memberi daftar VLAN id device.
        - `show running-config` (satu kali, ~11 detik, 83 KB) memuat stanza
          `interface gpon-onu_<pon>:<id>` dengan baris `name` dan `description` —
          SATU-SATUNYA metadata pelanggan yang ada di device ini (39/39 ONU punya
          keduanya). Dibaca massal supaya tidak ada 39 perintah per-ONU.
        """
        async def _read_config() -> str:
            async with self._open_cli() as cli:
                out = await cli.show("show running-config", read_timeout=300)
            _raise_on_cli_error("show running-config", out)
            # Bukti keutuhan yang sama dengan backup (putaran 131
            # D3): konfigurasi terpotong di tengah stanza membuat
            # stanza itu terbaca utuh-tanpa-PPPoE/WAN dan adopsi
            # membersihkan kredensial/WAN pelanggan yang masih
            # ada di perangkat. Inventaris gagal jujur; fase SNMP
            # sinkron metrik tetap berjalan.
            if not _running_config_complete(out):
                raise DriverError(
                    "show running-config does not end with the end terminator; "
                    "inventory rejected as incomplete")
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
        # PON yang benar-benar dicoba dibaca baseinfo-nya: daftar
        # SNMP bisa parsial, dan pass kedua sesudah state terbaca
        # menutup PON state yang belum dicoba.
        attempted: set[tuple[int, int]] = set()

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
                    attempted.add((slot, port))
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
                    # Hasil parse disaring ke PON yang diminta dan
                    # digabung berkonflik (putaran 104 D9): baris
                    # PON lain dari keluaran bergeser tidak boleh
                    # menimpa serial posisi PON lain, dan dua
                    # pekerja konkuren tidak boleh last-wins.
                    parsed = _parse_onu_baseinfo(out, max_slot=self.MAX_SLOT)
                    _merge_baseinfo(baseinfo, {
                        key: value for key, value in parsed.items()
                        if (key[0], key[1]) == (slot, port)})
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
        # Daftar PON SNMP bisa parsial (tabel interface terpotong
        # atau PON baru belum terdaftar): PON yang hanya muncul di
        # state tidak pernah dibaca baseinfo-nya, sehingga ONU-nya
        # tidak ter-resolve tiap siklus dan auto-hapus tertahan
        # selamanya. Pass kedua membaca PON state yang belum
        # dicoba, dibatasi anggaran baseinfo yang sama.
        missing_pons = sorted(
            {(s.slot, s.port) for s in states} - attempted)
        if missing_pons and baseinfo_deadline - time.monotonic() >= 10:
            pon_queue.extend(missing_pons)
            workers = [asyncio.create_task(_baseinfo_worker())
                       for _ in range(min(2, len(missing_pons)))]
            try:
                await asyncio.gather(*workers)
            except BaseException:
                for task in workers:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*workers, return_exceptions=True)
                raise
        return await asyncio.to_thread(
            _assemble_inventory, config_out, state_out, vlan_out,
            states, baseinfo, self.MAX_SLOT)

    async def fetch_onu_status(self) -> list[OnuStatusSample]:
        # Walk serial sejajar walk phase: sinkron status memverifikasi
        # serial posisi sebelum menulis, supaya menit pertukaran dua
        # ONU tidak menulis status/riwayat ke baris pasangannya
        # selagi metadata belum memutar posisi (putaran 66). Kegagalan
        # walk serial menggagalkan job jujur, sama seperti metadata.
        phase_rows, serial_rows = await gather_cancel_on_error(
            self._snmp.bulkwalk(OID_ONU_PHASE_STATE),
            self._snmp.bulkwalk(OID_ONU_SERIAL),
        )
        serials = _serial_by_position(serial_rows, max_slot=self.MAX_SLOT)
        by_position: dict[tuple[int, int, int], str] = {}
        ambiguous: set[tuple[int, int, int]] = set()
        for oid, value in phase_rows:
            suffix = _oid_suffix_ints(oid, OID_ONU_PHASE_STATE, 2)
            if suffix is None:
                # Baris rusak yang dua komponen pertamanya masih
                # ter-decode ke posisi sah (putaran 209 D1, pola
                # akuntansi baris rusak provisioning 107 D6):
                # perangkat melaporkan posisi itu, hanya bentuk
                # barisnya yang tidak terparse. Melewatinya
                # diam-diam membuat posisi itu hilang dari sampel
                # dan sinkron status menandainya absent offline
                # padahal baru saja dilaporkan; posisinya menjadi
                # ambigu (unknown) seperti duplikat bertentangan
                # di bawah. Baris sampah yang posisinya tidak
                # bisa diatribusi tetap dilewati.
                key = _attributed_position(
                    oid, OID_ONU_PHASE_STATE, decode_pon_ifindex,
                    self.MAX_SLOT)
                if key is not None:
                    by_position.setdefault(key, "unknown")
                    ambiguous.add(key)
                continue
            slot, port = decode_pon_ifindex(suffix[0])
            if not _valid_position(slot, port, suffix[1], max_slot=self.MAX_SLOT):
                continue
            key = (slot, port, suffix[1])
            status = phase_state_to_status(value)
            # Indeks SNMP duplikat (D20): nilai sama = satu sampel;
            # nilai berbeda = ambigu. Posisi ambigu TIDAK dibuang
            # dari sampel (putaran 164 D1): perangkat melaporkan
            # posisi itu, hanya statusnya yang tidak terbaca, jadi
            # sampelnya berstatus "unknown" — membuangnya membuat
            # sinkron status membaca posisi itu sebagai hilang
            # dari tabel phase dan menandainya offline pasti
            # (optik dikosongkan, last_down absent) padahal
            # perangkat baru saja melaporkannya dua kali.
            if key in by_position and by_position[key] != status:
                ambiguous.add(key)
            else:
                by_position[key] = status
        if ambiguous:
            logger.warning(
                "walk phase-state: %s posisi berstatus bertentangan "
                "atau barisnya rusak; dilaporkan unknown siklus ini",
                len(ambiguous))
        return [OnuStatusSample(
                    slot=s, port=p, onu_id=i,
                    status="unknown" if (s, p, i) in ambiguous else st,
                    serial_number=serials.get((s, p, i), ""))
                for (s, p, i), st in by_position.items()]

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
        walked = await gather_cancel_on_error(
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
        # Filter posisi mustahil menjawab daftar kosong sukses
        # tanpa gerbang ini: pemanggil membaca "PON ini tidak
        # punya bacaan optik" padahal filternya yang rusak.
        if slot is not None or port is not None:
            if slot is None or port is None:
                raise CommandValidationError(
                    "Optical filter must specify both slot and port")
            _require_position(slot, port, max_slot=self.MAX_SLOT)
        # Walk optik sejajar (P1): engine per walk, latensi menjadi
        # walk terlama. Walk serial ikut sejajar supaya sinkron optik
        # memverifikasi serial posisi sebelum menulis nilai ke baris
        # DB (jendela pertukaran posisi, putaran 66). Kegagalan salah
        # satu tetap menggagalkan job.
        onu_rx_raw, olt_rx_raw, serial_rows = await gather_cancel_on_error(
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
        # Baris Rx OLT bernilai rusak (bukan sentinel eksplisit):
        # tidak diketahui siklus ini, bukan tidak terukur
        # (putaran 390 item 10, pola konflik putaran 295).
        olt_rx_unknown_positions: set[tuple[int, int, int]] = set()
        # Posisi yang baris walk-nya rusak tetapi teratribusi
        # (putaran 212 D2, pola 209 D1): perangkat melaporkan
        # posisi itu, hanya bentuk barisnya yang tidak terparse.
        # Melewatinya diam-diam membuat posisi itu dibuatkan
        # sampel sentinel dari walk pasangannya dan sinkron
        # mengosongkan Rx baik yang tersimpan; keadaan jujurnya
        # tidak diketahui siklus ini, jadi posisi dikeluarkan
        # dari sampel seperti pasangan ambigu.
        malformed_positions: set[tuple[int, int, int]] = set()
        for oid, value in olt_rx_raw:
            suffix = _oid_suffix_ints(oid, OID_OLT_RX_POWER, 2)
            if suffix is None:
                attributed = _attributed_position(
                    oid, OID_OLT_RX_POWER, decode_optical_ifindex,
                    self.MAX_SLOT)
                if attributed is not None:
                    malformed_positions.add(attributed)
                continue
            o_slot, o_port = decode_optical_ifindex(suffix[0])
            if not _valid_position(o_slot, o_port, suffix[1],
                                   max_slot=self.MAX_SLOT):
                continue
            o_key = (o_slot, o_port, suffix[1])
            decoded = _decode_olt_rx_dbm(value)
            if decoded is None and not _olt_rx_sentinel(value):
                olt_rx_unknown_positions.add(o_key)
            if o_key in olt_rx_conflicted:
                continue
            if o_key in olt_rx_by_position\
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
            tuple[int, int, int],
            tuple[float | None, float | None, bool, bool]] = {}
        ambiguous_positions: set[tuple[int, int, int]] = set()
        # Posisi yang hanya membawa baris sub-indeks bukan 1
        # (putaran 297): baris itu membuktikan posisi ada di
        # walk Rx ONU tetapi bacaannya tidak terbaca, jadi
        # posisi tanpa baris .1 tidak boleh jatuh ke sampel
        # sentinel OLT-only yang mengosongkan Rx tersimpan.
        subindex_positions: set[tuple[int, int, int]] = set()
        for oid, value in onu_rx_raw:
            suffix = _oid_suffix_ints(oid, OID_ONU_RX_POWER, 3)
            if suffix is None:
                # Suffix rusak (jumlah komponen salah/bukan angka)
                # yang dua komponen pertamanya teratribusi posisi
                # sah: posisi itu tidak diketahui siklus ini
                # (212 D2), bukan hilang dari walk.
                attributed = _attributed_position(
                    oid, OID_ONU_RX_POWER, decode_optical_ifindex,
                    self.MAX_SLOT)
                if attributed is not None:
                    malformed_positions.add(attributed)
                continue
            if suffix[2] != 1:
                # Bentuk sah hanya "<pon_ifindex>.<onu_index>.1"; baris
                # sub-index lain bukan bacaan Rx ONU ini dan tidak boleh
                # menjadi sampel kedua untuk posisi yang sama.
                # Posisinya dicatat: bila baris .1 tidak ada,
                # posisi itu tidak diketahui siklus ini, bukan
                # hilang dari walk (putaran 297).
                sub_slot, sub_port = decode_optical_ifindex(suffix[0])
                if _valid_position(sub_slot, sub_port, suffix[1],
                                   max_slot=self.MAX_SLOT):
                    subindex_positions.add(
                        (sub_slot, sub_port, suffix[1]))
                continue
            pon_ifindex, onu_index = suffix[0], suffix[1]
            row_slot, row_port = decode_optical_ifindex(pon_ifindex)
            if not _valid_position(row_slot, row_port, onu_index, max_slot=self.MAX_SLOT):
                continue
            if slot is not None and port is not None and (row_slot, row_port) != (slot, port):
                continue
            pos_key = (row_slot, row_port, onu_index)
            rx_decoded = _decode_onu_rx_dbm(value)
            # None dari nilai rusak bukan sentinel: tidak
            # diketahui siklus ini (putaran 390 item 10).
            # Sentinel eksplisit tetap tidak terukur.
            rx_unknown = rx_decoded is None\
                and not _onu_rx_sentinel(value)
            # Rx OLT berkonflik (putaran 295), barisnya hilang
            # dari walk, atau nilainya rusak (putaran 390):
            # tidak diketahui, bukan sentinel perangkat, dan
            # tidak boleh mengosongkan Rx OLT tersimpan.
            olt_rx_unknown = pos_key in olt_rx_conflicted\
                or pos_key not in olt_rx_by_position\
                or pos_key in olt_rx_unknown_positions
            pair = (rx_decoded, olt_rx_by_position.get(pos_key),
                    rx_unknown, olt_rx_unknown)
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
                rx_unknown=rx_unknown,
                olt_rx_unknown=olt_rx_unknown,
            ))
        # Posisi bersub-indeks tanpa baris .1 masuk himpunan
        # rusak: dikeluarkan dari sampel sentinel dan sampel
        # akhir, konsumen mempertahankan bacaan tersimpan.
        # Baris .1 yang sah tidak dikonflikkan baris .2
        # pendampingnya.
        malformed_positions.update(
            subindex_positions - set(seen_positions))
        # Posisi yang hanya ada di walk Rx OLT (baris Rx ONU hilang
        # dari walk): konsumen menulis Rx OLT barunya, tetapi Rx
        # ONU-nya tidak diketahui siklus ini, bukan sentinel
        # tidak terukur, jadi Rx tersimpan tidak dikosongkan
        # (putaran 390 item 10; bentuk lama putaran 104 D8
        # mengosongkannya dan menghapus pengukuran sah ONU
        # online yang baris walk-nya hilang sesaat). Posisi
        # ber-Rx OLT konflik dikeluarkan: identitas posisinya
        # sendiri ambigu.
        for pos_key, olt_rx in olt_rx_by_position.items():
            if pos_key in seen_positions or pos_key in olt_rx_conflicted\
                    or pos_key in malformed_positions:
                continue
            row_slot, row_port, onu_index = pos_key
            if slot is not None and port is not None\
                    and (row_slot, row_port) != (slot, port):
                continue
            samples.append(OpticalSample(
                slot=row_slot,
                port=row_port,
                onu_id=onu_index,
                serial_number=serials.get(pos_key, ""),
                rx_power_dbm=None,
                olt_rx_power_dbm=olt_rx,
                rx_unknown=True,
                olt_rx_unknown=pos_key in olt_rx_unknown_positions,
            ))
        if malformed_positions:
            logger.warning(
                "walk optik: %s posisi barisnya rusak; dikeluarkan "
                "dari sampel siklus ini", len(malformed_positions))
        return [s for s in samples
                if (s.slot, s.port, s.onu_id) not in ambiguous_positions
                and (s.slot, s.port, s.onu_id) not in malformed_positions]

    async def fetch_provisioning(self) -> OltProvisioning:
        """Profil speed + VLAN service-port + jarak SEMUA ONU lewat SNMP saja.

        7 bulkwalk untuk seluruh OLT (bukan per-PON, bukan per-ONU, tanpa sesi CLI) —
        preferensi terkunci user "apapun yang mendukung via SNMP pakai SNMP".
        Terverifikasi di WNG: 246/246 ONU dapat profil UP+DN dan VLAN, sama persis
        dengan `show running-config interface gpon-onu_...`.
        """
        # Katalog dua arah sejajar (P1): engine per walk di dalamnya.
        up_names, dn_names = await gather_cancel_on_error(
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
        # Walk serial ikut sejajar (putaran 90, pola fetch_optical):
        # cermin provisioning memverifikasi serial posisi sebelum
        # profil/VLAN ditulis ke baris DB posisi itu, supaya jendela
        # pertukaran/pindah posisi tidak menempelkan provisioning
        # ONU lain. Kegagalan walk serial menggagalkan fetch jujur,
        # sama seperti walk provisioning lain.
        (up_ref_raw, dn_ref_raw, vlan_raw, distance_raw,
         serial_rows) = await gather_cancel_on_error(
            self._snmp.bulkwalk(OID_ONU_TCONT_PROFILE_REF),
            self._snmp.bulkwalk(OID_ONU_GEMPORT_DOWN_PROFILE_REF),
            self._snmp.bulkwalk(OID_ONU_SERVICE_PORT_VLAN),
            self._snmp.bulkwalk(OID_ONU_DISTANCE),
            self._snmp.bulkwalk(OID_ONU_SERIAL),
        )
        serials = _serial_by_position(serial_rows, max_slot=self.MAX_SLOT)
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
        # Baris walk destruktif yang suffix-nya rusak (putaran 107
        # D6): melewatinya diam-diam membuat posisi itu tampak tanpa
        # profil/VLAN padahal baris sah di PON ekor membuktikan walk
        # melewatinya — cermin lalu melepas tautan dan mengosongkan
        # VLAN. Baris rusak yang dua komponen pertamanya masih
        # ter-decode ke posisi sah menandai posisi itu tidak terbaca
        # untuk walk tersebut; baris yang posisinya tidak bisa
        # diatribusi membuat walk itu tidak terbukti lengkap sama
        # sekali (jangkauan dikosongkan di akhir).
        corrupt_walks: set[str] = set()

        def _corrupt_entry(oid: str, base: str, walk: str):
            prefix = base + "."
            parts = oid[len(prefix):].split(".")\
                if oid.startswith(prefix) else []
            if len(parts) >= 2:
                pon_ifindex = _safe_int(parts[0])
                onu_id = _safe_int(parts[1])
                if pon_ifindex is not None and onu_id is not None:
                    entry = row(pon_ifindex, onu_id)
                    if entry is not None:
                        return entry
            corrupt_walks.add(walk)
            return None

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
            corrupt_positions: set[tuple[int, int, int]] = set()
            for oid, value in ref_raw:
                suffix = _oid_suffix_ints(oid, oid_base, 3)
                if suffix is None:
                    entry = _corrupt_entry(oid, oid_base, direction)
                    if entry is not None:
                        corrupt_positions.add(
                            (entry.slot, entry.port, entry.onu_id))
                    continue
                profile_ref_rows[direction] += 1
                _reach(direction, suffix[0], suffix[1])
                entry = row(suffix[0], suffix[1])
                if entry is None:
                    continue
                pos = (entry.slot, entry.port, entry.onu_id)
                if not 1 <= suffix[2] <= 512:
                    # Indeks tcont/gemport perangkat berbasis 1
                    # (semua builder memakai 1/2): baris berindeks
                    # 0 atau raksasa adalah baris agen rusak,
                    # bukan referensi profil (putaran 322
                    # D322-4). Tanpa batas domain ini indeks 0
                    # menang sebagai profil pelanggan di
                    # pick_profile dan cermin menautkan profil
                    # karangan. Posisi menjadi korup/tidak
                    # terbaca seperti baris rusak lain.
                    corrupt_positions.add(pos)
                    continue
                # Referensi profil adalah Integer32 MIB: nilai
                # lewat _snmp_int seperti konsumen numerik lain
                # (putaran 317 D2). str(value) polos meresolusi
                # OctetString berteks digit dari agen/proxy
                # rusak menjadi nama profil katalog, mengarang
                # tautan profil dari varbind bertipe salah.
                # Nilai tak terbaca menjadi klaim None yang
                # sudah ada semantiknya (picked None ->
                # unresolved, cermin mempertahankan tautan
                # lama).
                parsed_ref = _snmp_int(value)
                ref_claims.setdefault(pos, {}).setdefault(
                    str(suffix[2]), set()).add(
                        catalog[0].get(str(parsed_ref))
                        if parsed_ref is not None else None)
            for pos in corrupt_positions:
                # Baris referensi rusak untuk posisi ini: profilnya
                # tidak terbaca siklus ini walau baris sah lain ada —
                # baris rusak bisa jadi tcont terkecil yang menentukan
                # profil pelanggan.
                entry = onus[pos]
                setattr(entry, field_name, None)
                setattr(entry, f"{direction}_unresolved", True)
            for pos, by_index_claims in ref_claims.items():
                if pos in corrupt_positions:
                    continue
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
                entry = _corrupt_entry(oid, OID_ONU_SERVICE_PORT_VLAN, "vlan")
                if entry is not None:
                    entry.vlan_unresolved = True
                continue
            # Jangkauan dihitung dari posisi OID, bukan hasil decode
            # nilai: baris yang nilainya gagal decode tetap bukti
            # walk mencapai ONU itu.
            _reach("vlan", suffix[0], suffix[1])
            vlan_id = decode_service_port_vlan(value)
            # Indeks service-port perangkat berbasis 1 dengan
            # batas builder 1..512 (MAX_SERVICE_PORT_INDEX):
            # baris berindeks 0 atau di atas batas adalah baris
            # agen rusak, bukan service-port yang meneruskan
            # VLAN itu (putaran 482 D, pasangan indeks
            # tcont/gemport putaran 322 dan parser indeks CLI).
            # Tanpa saringan ini indeks 0 menang sebagai VLAN
            # pertama daftar dan cermin mengadopsi VLAN
            # karangan. Barisnya tidak terbaca: cabang vlan_id
            # None di bawah menandai vlan_unresolved.
            if not 1 <= suffix[2] <= za.MAX_SERVICE_PORT_INDEX:
                vlan_id = None
            # Index tabel memuat vlan_raw yang sama dengan
            # nilainya (komentar OID: nilai = vlan_raw itu
            # sendiri): index dan nilai yang tidak sepakat
            # adalah baris agen rusak, bukan VLAN salah satu
            # dari keduanya (putaran 291 D11). Baris seperti
            # itu tidak terbaca (cabang vlan_id None di bawah
            # menandai vlan_unresolved), bukan klaim karangan.
            if vlan_id is not None and decode_service_port_vlan(
                    suffix[3]) != vlan_id:
                vlan_id = None
            entry = row(suffix[0], suffix[1])
            if entry is not None and vlan_id is None:
                # Baris VLAN ada tetapi nilainya tidak ter-decode:
                # daftar posisi ini parsial, bukan kosong sah.
                entry.vlan_unresolved = True
            if entry is not None and vlan_id is not None:
                vlan_rows_decoded += 1
                pos = (entry.slot, entry.port, entry.onu_id)
                claims = vlan_claims.setdefault(pos, {}).setdefault(
                    suffix[0], [])
                if vlan_id not in claims:
                    claims.append(vlan_id)
        vlan_conflicted: set[tuple[int, int, int]] = set()
        for pos, per_raw in vlan_claims.items():
            # Daftar dibandingkan BERURUTAN, bukan sebagai himpunan
            # (putaran 188 D2): VLAN utama ONU adalah VLAN pertama
            # non-management dalam daftar ini (_primary_vlan
            # konsumen), jadi dua klaim sehimpunan tetapi beda
            # urutan mengklaim VLAN utama yang berbeda. Perbandingan
            # himpunan lama meloloskannya dan urutan klaim pertama
            # menang diam-diam.
            claim_lists = list(per_raw.values())
            if len(claim_lists) > 1 and any(
                    claim != claim_lists[0] for claim in claim_lists[1:]):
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
            # Jarak 0 = ONU belum ter-ranging (perangkat belum
            # mengukur), bukan jarak fisik 0 meter: jujur None
            # supaya jarak terukur terakhir tidak tertimpa 0.
            # bool/float pecahan lewat _snmp_int: True bukan 1 meter
            # dan 1500.9 bukan 1500 meter (putaran 83).
            decoded_distance = _bounded_int(
                _snmp_int(value), 1, MAX_DISTANCE_M)
            distance_claims.setdefault(
                (slot, port, suffix[1]), set()).add(decoded_distance)
        for pos, claims in distance_claims.items():
            # Klaim jarak bertentangan: tidak terbaca (None),
            # konsumen hanya menulis jarak non-None.
            onus[pos].distance_m = (
                next(iter(claims)) if len(claims) == 1 else None)

        for pos, entry in onus.items():
            entry.serial_number = serials.get(pos, "")
        # Walk dengan baris rusak yang tidak teratribusi posisinya:
        # jangkauannya tidak membuktikan PON mana pun dilewati utuh,
        # jadi cermin destruktif walk itu ditahan siklus ini.
        for walk in corrupt_walks:
            walk_reach[walk] = None
        return OltProvisioning(
            profiles=up_names[1] + dn_names[1],
            onus=[entry for pos, entry in onus.items()
                  if pos not in vlan_conflicted],
            vlan_rows_decoded=vlan_rows_decoded,
            profile_ref_rows=profile_ref_rows,
            walk_reach=walk_reach,
            profile_catalog_invalid_rows={
                "upload": up_names[2] if len(up_names) > 2 else 0,
                "download": dn_names[2] if len(dn_names) > 2 else 0,
            })

    async def _snmp_profile_catalog(
        self, name_oid: str, kbps_oid: str, direction: str
    ) -> tuple[dict[str, str], list[TrafficProfile], int]:
        """Katalog profil device satu arah: ({id_profil: nama}, daftar
        TrafficProfile, jumlah baris nama tidak sah).

        Baris bersuffix sah dengan nama gagal validasi tetap tidak
        masuk katalog, tetapi dihitung sebagai baris tidak sah
        supaya kepartialan katalog arah ini tercatat di hasil
        sinkron (putaran 305 D7), bukan hilang diam-diam.
        """
        # Nama dan kbps sejajar (P1): dua walk bebas, engine per walk.
        name_raw, kbps_raw = await gather_cancel_on_error(
            self._snmp.bulkwalk(name_oid),
            self._snmp.bulkwalk(kbps_oid),
        )
        names: dict[str, str] = {}
        name_conflicted: set[str] = set()
        invalid_rows = 0
        for oid, value in name_raw:
            suffix = _oid_suffix_ints(oid, name_oid, 1)
            if suffix is None:
                continue  # baris bukan entri katalog (suffix aneh/skalar)
            # Nama katalog SNMP melewati saringan yang sama seperti
            # parser CLI: nama yang tidak sah tidak masuk master.
            try:
                name = za.validate_profile_name(_snmp_text(value))
            except CommandValidationError:
                invalid_rows += 1
                continue
            # Indeks sama bernama berbeda adalah konflik (putaran
            # 191 D1): bentuk lama menimpa dengan klaim terakhir,
            # sehingga referensi profil ONU teresolusi ke nama
            # karangan dari salah satu klaim. Indeks berkonflik
            # tidak terbaca — referensinya menjadi unresolved dan
            # cermin mempertahankan tautan lama (pola duplikat
            # bertentangan parser lain, putaran 68/80).
            index = str(suffix[0])
            if index in names and names[index] != name:
                name_conflicted.add(index)
            else:
                names[index] = name
        for index in name_conflicted:
            names.pop(index, None)
        kbps: dict[str, int | None] = {}
        for oid, value in kbps_raw:
            suffix = _oid_suffix_ints(oid, kbps_oid, 1)
            if suffix is None:
                continue
            # Sentinel agen (mis. 2147483647) bukan kapasitas profil:
            # tanpa batas ini master profil dibuat dengan kbps raksasa
            # dan tampil sebagai kecepatan karangan. Batas bawah 64
            # sama dengan jalur CLI (_kbps_after) dan skema API:
            # 0 kbps bukan profil sah, melainkan tidak terbaca.
            # Float pecahan lewat _snmp_int tidak terpotong menjadi
            # kapasitas karangan (putaran 83).
            decoded = _bounded_int(
                _snmp_int(value), 64, MAX_PROFILE_KBPS)
            # Kapasitas berkonflik untuk indeks yang sama tidak
            # terbaca (putaran 191 D1), sama seperti kbps
            # bertentangan pada _dedupe_profiles: master tidak
            # dibuat dari salah satu klaim karangan.
            index = str(suffix[0])
            if index in kbps and kbps[index] != decoded:
                kbps[index] = None
            else:
                kbps[index] = decoded
        return names, _dedupe_profiles([
            TrafficProfile(name=name, direction=direction, kbps=kbps.get(index))
            for index, name in names.items()
        ]), invalid_rows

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
        if not _running_config_complete(output):
            raise DriverError(
                "show running-config does not end with the end terminator; "
                "backup rejected as incomplete")
        return output

    async def create_vlan(self, vlan_id: int, description: str | None) -> DriverResult:
        # NEXFIBER-CLI-REFERENCE "Ubah — VLAN dan uplink" (status: produksi). Uplink
        # tagged/untagged belongs to Detail OLT tab VLANs, not to this create.
        za.validate_vlan(vlan_id)
        commands = [f"vlan {vlan_id}"]
        if description:
            commands.append(
                f"description {za.validate_cli_text(description, 'VLAN Description')}")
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
            raise CommandValidationError(f"Invalid profile direction: {short_repr(direction)}")
        # Batas bawah 64 sama dengan skema katalog (speed_profile
        # ge=64) dan fixed/assured 64 pada profil upload: kbps di
        # bawah itu membuat maximum < assured atau profil 0 kbps
        # karangan dari payload lama.
        if isinstance(kbps, bool) or not isinstance(kbps, int)\
                or not 64 <= kbps <= MAX_PROFILE_KBPS:
            raise CommandValidationError(f"Invalid profile kbps: {short_repr(kbps)}")
        # Nama dasar divalidasi tipenya lebih dulu: f-string
        # mengubah None/angka menjadi token sah ("None_UP",
        # "123_UP") sehingga validasi nama akhir tidak pernah
        # melihat tipe aslinya (putaran 104 D14).
        base = za.validate_profile_name(name)
        if direction == "upload":
            profile = za.validate_profile_name(f"{base}_UP")
            commands = ["gpon", f"profile tcont {profile} type 5 fixed 64 assured 64 maximum {kbps}", "exit"]
        else:
            profile = za.validate_profile_name(f"{base}_DN")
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
                profiles = _profiles_or_honest_error(
                    "show running-config | include profile tcont", up,
                    _parse_traffic_profiles(up), gpon=False)
            else:
                profiles = _profiles_or_honest_error(
                    "show gpon profile tcont", up,
                    _parse_gpon_tcont_profiles(up), gpon=True)
            dn = await self._read(cli, "show gpon profile traffic",
                                  read_timeout=60)
            if is_error_output(dn or "", ZTE_ERROR_PATTERNS):
                dn = await self._read(
                    cli, "show running-config | include profile traffic",
                    read_timeout=300)
                _raise_on_cli_error("show running-config | include profile traffic", dn)
                profiles += _profiles_or_honest_error(
                    "show running-config | include profile traffic", dn,
                    _parse_traffic_profiles(dn), gpon=False)
            else:
                profiles += _profiles_or_honest_error(
                    "show gpon profile traffic", dn,
                    _parse_gpon_traffic_profiles(dn), gpon=True)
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
        except asyncio.CancelledError:
            raise
        except Exception:
            if_name_rows = []  # SNMP gagal: jatuh ke fallback CLI (R4)
        for oid, value in if_name_rows:
            m = _PON_IF_NAME_RE.match((_snmp_text(value) or "").lower())
            if not m or _safe_int(m.group(1)) != 1:
                continue
            slot, port = _safe_int(m.group(2)), _safe_int(m.group(3))
            if slot is None or port is None or not _valid_position(
                    slot, port, max_slot=self.MAX_SLOT):
                continue
            # Baris bukan instance ifName persis (suffix lebih
            # dalam, putaran 605) bukan klaim PON ini.
            ifindex = _ifindex_of(oid, OID_IF_NAME)
            if ifindex is None:
                continue
            ports.append(PonPortInfo(slot=slot, port=port, ifindex=ifindex))
        if ports:
            return _dedupe_pon_ports(ports)
        try:
            if_descr_rows = await self._snmp.bulkwalk(OID_IF_DESCR)
        except asyncio.CancelledError:
            raise
        except Exception:
            if_descr_rows = []
        for oid, value in if_descr_rows:
            # Normalisasi yang sama dengan jalur ifName (putaran
            # 293): str() mentah peka huruf/spasi tepi menolak
            # "GPON-OLT_1/2/1" dan nilai berspasi, lalu penemuan
            # jatuh ke sesi CLI yang bisa ditolak sesi padahal
            # SNMP terbaca.
            descr = (_snmp_text(value) or "").strip().lower()
            if not descr.startswith("gpon-olt_"):
                continue
            try:
                slot, port = _parse_slot_port(descr)
            except ValueError:
                continue  # ifDescr berawalan gpon-olt_ tapi bentuknya rusak: lewati
            if not _valid_position(slot, port, max_slot=self.MAX_SLOT):
                continue
            ifindex = _ifindex_of(oid, OID_IF_DESCR)
            if ifindex is None:
                continue
            ports.append(PonPortInfo(slot=slot, port=port, ifindex=ifindex))
        if ports:
            return _dedupe_pon_ports(ports)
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

    async def _fetch_pon_states(self, status_oid: str, parser,
                                label: str) -> dict[tuple[int, int], str]:
        """Walk nama + status SNMP per PON (oper/admin satu jalur).

        ifName memetakan ifindex -> gpon_<rack>/<slot>/<port>;
        ifName (bukan ifDescr) karena di C320 produksi ifDescr
        port GPON berisi deskripsi operator ("OTB-A.6-..."),
        sedangkan ifName tetap nama interface; terverifikasi
        read-only di OLT WNG 2026-12-02. ifDescr hanya cadangan
        bila hasil pemetaan ifName kosong. Best-effort: SNMP
        gagal -> {} (pemanggil membiarkan keadaan lama, bukan
        menimpa dengan None). Bukan bagian interface OltDriver;
        sync_service memanggilnya lewat getattr.
        """
        try:
            name_rows = await self._snmp.bulkwalk(OID_IF_NAME)
            status_rows = await self._snmp.bulkwalk(status_oid)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning("%s: walk SNMP gagal", label, exc_info=True)
            return {}
        out = parser(name_rows, status_rows, max_slot=self.MAX_SLOT)
        if not out:
            try:
                descr_rows = await self._snmp.bulkwalk(OID_IF_DESCR)
            except asyncio.CancelledError:
                raise
            except Exception:
                descr_rows = []
            if descr_rows:
                out = parser(descr_rows, status_rows, max_slot=self.MAX_SLOT)
                name_rows = descr_rows
        if not out:
            logger.warning(
                "%s: tidak ada port PON terpetakan (nama=%d baris, status=%d baris)",
                label, len(name_rows), len(status_rows),
            )
        return out

    async def fetch_pon_oper_states(self) -> dict[tuple[int, int], str | None]:
        """ifOperStatus per PON: {(slot, port): up/down/None tidak terbaca}."""
        return await self._fetch_pon_states(
            OID_IF_OPER_STATUS, _parse_pon_oper_states,
            "fetch_pon_oper_states")

    async def fetch_pon_admin_states(self) -> dict[tuple[int, int], str | None]:
        """ifAdminStatus per PON: {(slot, port): enabled/disabled/None}."""
        return await self._fetch_pon_states(
            OID_IF_ADMIN_STATUS, _parse_pon_admin_states,
            "fetch_pon_admin_states")

    async def verify_onu_serial(self, slot: int, port: int, onu_id: int,
                                expected_serial: str) -> str:
        """Serial fisik penghuni posisi dari baseinfo PON (putaran 107 D1).

        "absent" hanya bila keluaran baseinfo terbaca utuh (header
        tabel ada, tanpa %Error, tanpa baris PON lain yang menandakan
        keluaran bergeser) dan posisi tidak ada di dalamnya: bacaan
        yang gagal atau bergeser adalah "unverified", bukan bukti
        posisi kosong. Baris posisi yang serialnya tidak ter-resolve
        parser (None) juga "unverified".

        Kelengkapan tabel dibuktikan akuntansi per baris sesudah
        header (putaran 239 D1): setiap baris tak kosong wajib
        terhitung sebagai pemisah, baris ONU terparse, lanjutan
        wrap tipe, atau prompt. Baris sisa apa pun (potongan
        "gpon-onu_1/6" tanpa titik dua, penanda pager --More--,
        header kedua, sampah sesudah baris terakhir) berarti
        tabel bisa terpotong sebelum posisi target dan "absent"
        tidak terbukti. Akuntansi shaped lama melewatkan sisa
        seperti itu dan baris PON lain yang tidak terparse.
        """
        _require_position(slot, port, onu_id, max_slot=self.MAX_SLOT)
        command = f"show gpon onu baseinfo {self._olt_iface(slot, port)}"
        async with self._open_cli() as cli:
            output = await self._read(cli, command, read_timeout=120)
        return self._serial_verdict_from_baseinfo(
            output, slot, port, onu_id, expected_serial)

    def _serial_verdict_from_baseinfo(
            self, output: str, slot: int, port: int, onu_id: int,
            expected_serial: str) -> str:
        """Putusan serial dari keluaran baseinfo yang sudah dibaca.

        Dipisah dari verify_onu_serial supaya delete bisa
        memverifikasi dan menghapus dalam satu sesi CLI
        (2026-12-11: dua sesi terpisah membuat hapus ONU
        memakan sekitar 47 detik di TGR)."""
        if is_error_output(output, ZTE_ERROR_PATTERNS):
            return "unverified"
        lines = output.splitlines()
        header_at = next(
            (i for i, line in enumerate(lines) if "OnuIndex" in line),
            None)
        if header_at is None:
            return "unverified"
        rows = _parse_onu_baseinfo(output, max_slot=self.MAX_SLOT)
        if any((s, p) != (slot, port) for s, p, _i in rows):
            return "unverified"
        # Akuntansi baris: posisi berbentuk baris baseinfo yang
        # tidak terparse (mis. baris terpotong sebelum SN:) adalah
        # baris perangkat yang tidak ter-resolve, bukan bukti
        # posisi kosong. Tanpa hitungan ini baris target yang
        # rusak tampak absen dan hapus idempoten menyimpulkan
        # posisi kosong (putaran 122, pola state_unresolved).
        # Token digit raksasa (>10 digit) tidak boleh meledakkan
        # int() polos menjadi ValueError (batas konversi Python):
        # _safe_int yang sama dengan parser posisi menolaknya
        # sebagai None. Slot/port raksasa tidak bisa dipastikan
        # bukan PON target (token nol-terpadu raksasa pun None),
        # jadi barisnya dihitung tak ter-resolve; index raksasa
        # pada PON target sama tak ter-resolve-nya. Keduanya
        # membuat shaped != rows -> "unverified", bukan exception
        # yang di-retry worker sebagai kesalahan internal.
        shaped: set[tuple[int, int, int | None]] = set()
        separator_seen = False
        type_col: int | None = None
        for line in lines[header_at + 1:]:
            stripped = line.strip()
            if not stripped:
                continue
            if re.fullmatch(r"-{3,}", stripped):
                separator_seen = True
                type_col = None
                continue
            row_match = _ONU_BASEINFO_ROW_RE.match(line)
            if row_match is not None:
                if not separator_seen:
                    return "unverified"
                _rack, s, p, i = row_match.groups()[:4]
                s_v, p_v = _safe_int(s), _safe_int(p)
                if s_v is None or p_v is None:
                    shaped.add((slot, port, None))
                elif (s_v, p_v) == (slot, port):
                    shaped.add((s_v, p_v, _safe_int(i)))
                else:
                    # Baris PON lain yang terparse sudah ditolak
                    # cek rows di atas; baris PON lain di sini
                    # yang tidak masuk rows (rack/slot di luar
                    # batas parser) tetap bukti keluaran bergeser.
                    return "unverified"
                type_col = row_match.start(5)
                continue
            if type_col is not None and re.match(
                    rf"^ {{{type_col}}}([A-Za-z0-9._-]+)\s*$", line):
                # Lanjutan wrap kolom Type baris sebelumnya,
                # bentuk yang sama dengan yang digabung parser.
                continue
            if re.fullmatch(r"[A-Za-z0-9_.\-()]+[#>] ?", stripped):
                type_col = None
                continue
            # Baris tak terhitung: tabel tidak terbukti utuh.
            return "unverified"
        if not separator_seen:
            return "unverified"
        if shaped != set(rows):
            return "unverified"
        entry = rows.get((slot, port, onu_id))
        if entry is None:
            return "absent"
        serial = entry[0]
        if not serial:
            return "unverified"
        return "ok" if normalize_serial(serial) == normalize_serial(
            expected_serial) else "mismatch"

    async def list_onu_ids(self, slot: int, port: int) -> list[int]:
        # "onu <id> type <t> sn <sn>" lines match the real running-config transcripts.
        # Bentuk per-interface dijaga ketat di bawah: keluaran tanpa header
        # interface-nya sendiri gagal jujur sebagai DriverError, bukan
        # dibaca sebagai PON kosong.
        command = f"show running-config interface {self._olt_iface(slot, port)}"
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
                f"{command} rejected by device: "
                f"{redact_secrets(output.strip())[:200]}")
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
                f"{command} output could not be parsed: header "
                f"interface gpon-olt_1/{slot}/{port} not found")
        # Hanya baris di dalam stanza PON yang ditanyakan yang
        # dinilai (putaran 348 D1, kelas atribusi 345 D2):
        # keluaran bergeser/tergabung yang memuat stanza PON
        # lain sesudahnya sebelumnya mengatribusikan id ONU
        # PON itu ke PON ini, dan stanza PON ini yang kosong
        # terbaca berisi. Badan stanza berindentasi; baris tak
        # berindentasi pertama (header interface lain, "!"/"end",
        # stanza tingkat atas lain) mengakhiri segmen, pola
        # parse_uplink_config putaran 333.
        segment: list[str] = []
        in_stanza = False
        for raw in output.splitlines():
            stripped = raw.strip()
            if stripped == f"interface gpon-olt_1/{slot}/{port}":
                in_stanza = True
                continue
            if in_stanza and stripped and raw[:1] not in (" ", "\t")\
                    and not stripped.startswith("onu "):
                in_stanza = False
            if in_stanza:
                segment.append(stripped)
        for line in segment:
            if not line.startswith("onu "):
                continue
            parts = line.split()
            # Baris sah minimal "onu <id> type <tipe> ...": baris
            # yang berhenti tepat sesudah kata "type" terpotong di
            # tengah, bukan entry utuh.
            if len(parts) < 4 or parts[2] != "type"\
                    or _bounded_int(_safe_int(parts[1]), 1, MAX_ONU_ID) is None:
                from app.core.exceptions import DriverError
                raise DriverError(
                    f"{command} output could not be parsed: row "
                    f"{redact_secrets(line)[:120]!r}")
        return _parse_onu_ids("\n".join(segment))

    # --- Detail ONU (PRD 3.4.6) ---------------------------------------------------

    async def fetch_onu_detail(self, slot: int, port: int, onu_id: int) -> OnuLiveDetail:
        """Baca live satu ONU untuk tab Status/Running config/Info software.

        Keempat perintah ✅ terverifikasi di NEXFIBER-CLI-REFERENCE.md ("Baca — ONU").
        `detail-info` & `attenuation` punya fallback regex yang dikonfirmasi lewat driver
        produksi ZTE C320 lain (2026-10-24); field yang masih tak cocok tetap None, bukan
        bikin job gagal.
        Satu sesi CLI untuk semua perintah (PRD 4.3: satu koneksi per OLT).
        """
        iface = self._onu_iface(slot, port, onu_id)
        commands = [
            f"show gpon onu detail-info {iface}",
            f"show pon power attenuation {iface}",
            f"show gpon remote-onu equip {iface}",
            f"show running-config interface {iface}",
        ]
        # Blok wajib: detail-info (identitas) dan running-config;
        # atenuasi/equip opsional terisolasi (putaran 104 D5).
        detail_out, power_out, equip_out, config_out =\
            await self._read_blocks_isolated(
                [(commands[0], 60), (commands[1], 60),
                 (commands[2], 60), (commands[3], 120)],
                required=frozenset({0, 3}))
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
                f"{commands[0]} rejected by device (%Error)")
        if is_error_output(config_out, ZTE_ERROR_PATTERNS):
            raise DriverError(
                f"{commands[3]} rejected by device (%Error)")
        # Blok config berheader posisi lain adalah keluaran sesi
        # bergeser: tidak boleh tampil sebagai running-config
        # ONU ini (putaran 179 D13, cermin fetch_onu_ip_host).
        _verify_config_position(config_out, "interface", slot, port, onu_id)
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
        `remote-onu vlan` belum tercatat di CLI-REFERENCE: kalau device menolak,
        blok VLAN dirender N/A per port eth (mode/VLAN per port memang tidak
        dilaporkan), bukan data contoh.
        Perintah `remote-onu catv` dan `remote-onu voip` DIHAPUS 2026-11-30 atas
        perintah pemilik (tidak dipakai; catv selalu ditolak device ini).
        `remote-onu equip` + `show onu running config` ditambah 2026-12-02
        untuk format output contoh pemilik: Vendor/HW/Detected type dari
        equip, blok PPPoE (NAT + username) dari running-config.
        """
        iface = self._onu_iface(slot, port, onu_id)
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
        # Lewat _read, bukan cli.show langsung: keluaran terpotong
        # cap transport pada blok wajib gagal jujur, bukan dirender
        # sebagai laporan utuh yang diam-diam kehilangan bloknya.
        # Blok opsional terisolasi per blok (putaran 104 D5):
        # timeout satu blok remote-onu tidak membatalkan laporan.
        outputs = await self._read_blocks_isolated(
            [(command, 60) for command in commands],
            required=frozenset({1}))
        attenuation, detail_info, ip_host, eth, vlan, macs, equip, running = outputs
        # detail-info adalah blok identitas laporan ini: %Error di
        # sana (mis. ONU sudah tidak ada di perangkat) adalah
        # kegagalan baca jujur seperti fetch_onu_detail, bukan
        # laporan N/A yang sukses. Blok lain tetap toleran: ONU
        # tidak online sah menolak bacaan optik/eth tanpa
        # membatalkan laporan.
        if is_error_output(detail_info, ZTE_ERROR_PATTERNS):
            raise DriverError(
                f"{commands[1]} rejected by device (%Error)")
        # Blok running-config berheader posisi lain (keluaran
        # sesi bergeser) tidak boleh menyumbang PPPoE ONU lain
        # ke laporan ini: bloknya dikosongkan jujur, laporan
        # lain tetap sah (putaran 179 D13).
        try:
            _verify_config_position(running, "pon-onu-mng",
                                    slot, port, onu_id)
        except DriverError:
            running = ""
        return OnuReport(
            view="status",
            output=onu_report.status_report(
                attenuation=attenuation, detail_info=detail_info,
                ip_host=ip_host, eth=eth, vlan=vlan, macs=macs,
                equip=equip, running=running,
            ),
            raw_command=" ; ".join(commands),
            serial_number=onu_report.parse_detail_serial(detail_info),
        )

    async def fetch_onu_ip_host(self, slot: int, port: int, onu_id: int) -> tuple[str, str, str]:
        """(laporan ip-host, running config mng, serial posisi) — sumber IP
        terbaca device + pemetaan VLAN untuk tautan Detail ONU (baris
        Setup WAN / Mgmt IP). Tiga perintah, satu sesi CLI, read-only.
        Serial posisi dari detail-info wajib diverifikasi pemanggil
        sebelum IP ditulis ke baris DB: tanpa itu IP ONU pengganti di
        posisi yang sama tertulis ke baris lama (putaran 107 D2).
        detail-info yang ditolak device gagal jujur; label serial
        absen pada firmware ZTE (yang selalu memuatnya) dibaca tidak
        terverifikasi ("") supaya tulis DB tertahan, bukan legacy."""
        iface = self._onu_iface(slot, port, onu_id)
        async with self._open_cli() as cli:
            report = await self._read(cli, f"show gpon remote-onu ip-host {iface}")
            mng_cfg = await self._read(cli, f"show onu running config {iface}")
            detail = await self._read(cli, f"show gpon onu detail-info {iface}")
        if is_error_output(detail, ZTE_ERROR_PATTERNS):
            raise DriverError(
                f"show gpon onu detail-info {iface} rejected by device (%Error)")
        _verify_config_position(mng_cfg, "pon-onu-mng", slot, port, onu_id)
        serial = onu_report.parse_detail_serial(detail)
        return report, mng_cfg, serial if serial is not None else ""

    async def fetch_onu_running_config(self, slot: int, port: int, onu_id: int) -> OnuReport:
        """3 blok tombol `Show running-config`, dipisah `!`.

        Output UTUH tanpa penyamaran (keputusan eksplisit user). Pemanggil wajib sudah
        memastikan role berwenang; isi blok tidak boleh ditulis ke log/DB.
        """
        # Nama interface lewat validator posisi per model yang
        # sama dengan jalur baca lain (putaran 263): interpolasi
        # mentah melewatkan posisi mustahil/non-int ke perintah
        # CLI dan menolaknya generik di perangkat, bukan
        # CommandValidationError yang menunjuk posisinya.
        iface = self._onu_iface(slot, port, onu_id)
        pon = f"1/{slot}/{port}"
        commands = [
            f"show gpon onu detail-info {iface}",
            f"show running-config interface {iface}",
            f"show onu running config {iface}",
        ]
        async with self._open_cli() as cli:
            detail = await self._read(cli, commands[0])
            onu_cfg = await self._read(cli, commands[1])
            mng_cfg = await self._read(cli, commands[2])
        # detail-info adalah sumber serial posisi: penolakannya bukan
        # laporan legacy tanpa serial (verdict legacy ikut menyinkronkan
        # WAN dari blok config), melainkan kegagalan baca jujur seperti
        # fetch_onu_status_report (putaran 107 D2). Blok config yang
        # header stanzanya menunjuk posisi lain adalah keluaran sesi
        # bergeser: outputnya tidak boleh tampil atau tersinkron
        # sebagai laporan ONU ini.
        if is_error_output(detail, ZTE_ERROR_PATTERNS):
            raise DriverError(
                f"{commands[0]} rejected by device (%Error)")
        _verify_config_position(onu_cfg, "interface", slot, port, onu_id)
        _verify_config_position(mng_cfg, "pon-onu-mng", slot, port, onu_id)
        return OnuReport(
            view="running",
            output=onu_report.running_config_report(
                detail_info=detail, onu_iface_config=onu_cfg,
                onu_mng_config=mng_cfg, pon=pon, onu_id=onu_id,
            ),
            raw_command=" ; ".join(commands),
            serial_number=onu_report.parse_detail_serial(detail),
        )

    async def fetch_onu_software_report(self, slot: int, port: int, onu_id: int) -> OnuReport:
        """2 blok tombol `Info SW` + baris Region 1/2 (tidak tersedia via CLI, ditulis
        apa adanya sebagai "tidak dilaporkan device", bukan angka tebakan).
        """
        iface = self._onu_iface(slot, port, onu_id)
        commands = [
            f"show gpon onu detail-info {iface}",
            f"show gpon remote-onu equip {iface}",
            f"show gpon remote-onu capability {iface}",
        ]
        async with self._open_cli() as cli:
            detail = await self._read(cli, commands[0])
            equip = await self._read(cli, commands[1])
            capability = await self._read(cli, commands[2])
        # detail-info adalah blok identitas laporan ini (putaran
        # 275 D1): tanpa serial posisinya, verdict layanan jatuh
        # ke "legacy" dan equip/capability ONU pengganti di
        # posisi yang sama tampil sebagai laporan ONU baris DB
        # ini — jendela pertukaran yang sudah ditutup laporan
        # Status dan Running config (104 D1). SN pada equip
        # tidak dipakai sebagai pengganti: serial pabrik sebagian
        # model (F660) tidak berhubungan dengan serial GPON.
        # %Error detail-info adalah kegagalan baca jujur, bukan
        # laporan sukses berblok error.
        if is_error_output(detail, ZTE_ERROR_PATTERNS):
            raise DriverError(
                f"{commands[0]} rejected by device (%Error)")
        return OnuReport(
            view="software",
            output=onu_report.software_report(equip=equip, capability=capability),
            raw_command=" ; ".join(commands),
            serial_number=onu_report.parse_detail_serial(detail),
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
        onu_iface = self._onu_iface(slot, port, onu_id)
        async with self._open_cli() as cli:
            # Upsert Setup WAN: keadaan perangkat yang menentukan.
            # Bagian yang sudah menunjuk VLAN tujuan tidak disentuh;
            # catatan DB (old_vlan) hanya cadangan bila keadaan
            # perangkat tidak terbaca.
            running = await self._read_onu_state(cli, onu_iface)
            iface_state, mng_state = parse_onu_running_state(
                running, expected=(slot, port, onu_id))
            if iface_state is None or mng_state is None:
                # Keadaan tidak terbaca: urutan penuh + verifikasi
                # keadaan akhir, pola set_onu_mode_omci (putaran
                # 263 D2). Bentuk lama melewati blok pon-onu-mng
                # utuh saat old == new dan mengembalikan sukses
                # _send_config apa adanya: flow perangkat yang
                # sebenarnya menunjuk VLAN lain (diubah manual
                # lewat CLI) tetap 200 sedangkan job sukses dan DB
                # mengklaim 100. Blok pon-onu-mng kini selalu
                # dikirim; saat old == new isinya hanya penambahan
                # entri tujuan (tanpa hapus-tulis-ulang yang churn
                # menurut docstring di atas) dengan toleransi
                # duplikat, dan toleransi itu hanya sah sesudah
                # baca-ulang membuktikan entri tujuan terpasang.
                removals = ["no service-port 1"]
                commands = [
                    f"interface {onu_iface}",
                    "no service-port 1",
                    f"service-port 1 vport 1 user-vlan {new_vlan} vlan {new_vlan}",
                    "exit",
                    f"pon-onu-mng {onu_iface}",
                ]
                if old_vlan is not None and old_vlan != new_vlan:
                    removals += [f"no flow 1 pri 0 vlan {old_vlan}",
                                 f"no vlan-filter iphost 1 pri 0 vlan {old_vlan}"]
                    commands += [f"no flow 1 pri 0 vlan {old_vlan}",
                                 f"flow 1 pri 0 vlan {new_vlan}",
                                 f"no vlan-filter iphost 1 pri 0 vlan {old_vlan}"]
                else:
                    commands.append(f"flow 1 pri 0 vlan {new_vlan}")
                commands += [f"vlan-filter iphost 1 pri 0 vlan {new_vlan}", "exit"]
                tolerated = frozenset({
                    f"flow 1 pri 0 vlan {new_vlan}",
                    f"vlan-filter iphost 1 pri 0 vlan {new_vlan}"})
                result = await self._send_config(
                    cli, commands, persist=True,
                    absent_ok=frozenset(removals), tolerated_ok=tolerated)
                if result.success:
                    result = await self._verify_wan_vlan_installed(
                        cli, onu_iface, (slot, port, onu_id),
                        new_vlan, old_vlan, result)
                return result
            commands = za.build_wan_vlan_upsert(
                slot, port, onu_id, new_vlan=new_vlan, old_vlan=old_vlan,
                iface_state=iface_state, mng_state=mng_state)
            if not commands:
                return await self._persist_running(
                    cli, running,
                    "WAN setup already matches on the device; "
                    "no commands sent")
            removals = frozenset(c for c in commands if c.startswith("no "))
            return await self._send_config(cli, commands, persist=True,
                                           absent_ok=removals)

    async def _verify_wan_vlan_installed(
            self, cli, iface: str, position: tuple[int, int, int],
            new_vlan: int, old_vlan: int | None,
            result: DriverResult) -> DriverResult:
        """Buktikan entri VLAN WAN tujuan terpasang sesudah urutan penuh.

        Urutan penuh (keadaan awal tidak terbaca) menoleransi
        duplikat flow/vlan-filter karena entri tujuan mungkin
        sudah ada; toleransi itu hanya sah bila baca-ulang
        membuktikan entri tujuan (flow 1 dan vlan-filter iphost 1
        pri 0, service-port 1) benar-benar terpasang dan entri
        VLAN lama yang diketahui sudah hilang. Error duplikat
        yang sama juga muncul saat entri pri 0 lama menolak entri
        baru, jadi menelannya tanpa bukti adalah sukses palsu
        (putaran 90, dipakai bersama set_onu_vlan dan
        set_onu_mode_omci sejak putaran 263 D2). Keadaan akhir
        tidak terbaca gagal jujur; kegagalan baca-ulang sendiri
        (DriverError) diteruskan supaya job layak retry."""
        verify_out = await self._read_onu_state(cli, iface)
        v_iface, v_mng = parse_onu_running_state(
            verify_out, expected=position)
        target = (0, za.validate_vlan(new_vlan))
        flow1 = (v_mng or {}).get("flow_pri_vlan", {}).get(1, [])
        vf1 = (v_mng or {}).get("vlan_filter", {}).get(1, [])
        sp1 = (v_iface or {}).get("service_port", {}).get(1)
        verified = (
            v_iface is not None and v_mng is not None
            and target in flow1 and target in vf1
            and sp1 == {"vport": 1, "user_vlan": target[1],
                        "vlan": target[1]})
        if verified and old_vlan is not None\
                and za.validate_vlan(old_vlan) != target[1]:
            stale = (0, za.validate_vlan(old_vlan))
            verified = stale not in flow1 and stale not in vf1
        if verified:
            return result
        # Keadaan akhir tidak terbaca (stanza terpotong/bergeser
        # sehingga parse None) adalah keadaan tidak diketahui,
        # bukan bukti entri tujuan tidak terpasang: perintah
        # sudah terkirim dan terpersist, dan retry upsert yang
        # idempoten bisa membuktikan ulang keadaan akhirnya.
        # Gagal permanen di sini meninggalkan DB dan perangkat
        # menyimpang padahal percobaan berikutnya bisa sukses
        # (putaran 266 D1, pola _verify_space_ssids putaran
        # 263 D3). Keadaan terparse yang membuktikan entri
        # tujuan tidak terpasang tetap permanen.
        unreadable = v_iface is None or v_mng is None
        return DriverResult(
            success=False, transient=unreadable,
            raw_command=result.raw_command,
            raw_output=redact_secrets(
                (result.raw_output or "") + "\n" + verify_out),
            message=(
                "Commands sent, but final-state verification "
                "did not prove the target WAN VLAN "
                f"{target[1]} installed on the device; "
                "sync the OLT then check this ONU"))

    async def _read_onu_state(self, cli, iface: str) -> str:
        """Dua sumber keadaan terpasang ONU dalam satu sesi.

        `show onu running config` hanya memuat stanza pon-onu-mng;
        stanza interface (tcont/gemport/service-port) ada di
        `show running-config interface`. Keduanya wajib dibaca
        sebelum upsert memutuskan perintah, kalau tidak bagian
        interface dikira belum ada dan penambahan ulang ditolak
        device (66661, terbukti live 2026-12-04).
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
        """IP Manajemen upsert: baca keadaan device, kirim selisihnya.

        Tambahkan yang belum ada, perbarui yang berbeda, jangan sentuh
        yang sudah sama (konsep pemilik 2026-12-04). Keadaan tidak
        terbaca (stanza terpotong) jatuh ke urutan penuh lama yang
        membongkar dulu, bukan menebak dari bacaan sebagian.
        """
        iface = self._onu_iface(slot, port, onu_id)
        async with self._open_cli() as cli:
            running = await self._read_onu_state(cli, iface)
            iface_state, mng_state = parse_onu_running_state(
                running, expected=(slot, port, onu_id))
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
                return await self._persist_running(
                    cli, running,
                    "Management IP already matches on the device; "
                    "no commands sent")
            # Hanya aturan telnet yang ditoleransi penuh: sebagian ONT
            # menolak security-mgmt telnet (terbukti ONU 633)
            # sedangkan aturan web indeks 1 adalah inti Akses
            # Remote WAN — penolakannya yang ditoleransi membuat
            # job sukses dan DB mengklaim akses WAN sesuai
            # permintaan tanpa bukti perangkat (putaran 179 D5).
            # Pengecualian sempit: ONT yang menolak ME security-mgmt
            # itu sendiri (63990, terbukti FiberHome HG6045F3
            # 2026-12-11) mengatur akses web lewat ACL TR-069,
            # jadi penolakan 63990 pada aturan web dilewati dan
            # dicatat, bukan menggagalkan IP manajemen yang sudah
            # terpasang; penolakan sintaks tetap gagal.
            tolerated = frozenset(
                c for c in commands
                if c.startswith("security-mgmt")
                and "protocol telnet" in c)
            unsupported = frozenset(
                c for c in commands
                if c.startswith("security-mgmt")
                and "protocol web" in c)
            absent = frozenset(c for c in commands if c.startswith("no "))
            return await self._send_config(
                cli, commands, persist=True, absent_ok=absent,
                tolerated_ok=tolerated, unsupported_ok=unsupported)

    async def _restore_attached_vlans(
            self, cli, iface: str, slot: int, port: int, onu_id: int,
            current_map: dict[int, int], management_vlans,
            result: DriverResult) -> DriverResult:
        """Pulihkan peta asal sesudah attached-VLAN gagal (item 9).

        Penolakan di tengah urutan bisa sudah menghapus
        service-port lama: bentuk lama langsung mengembalikan
        gagal dan DB tetap mengklaim daftar lama success padahal
        internet perangkat hilang. Di sini keadaan aktual dibaca
        ulang; utuh berarti gagal jujur tanpa perubahan, berubah
        berarti rencana pemulihan ke peta asal dikirim dan
        diverifikasi. Pemulihan tidak terbukti ditandai
        attached_partial dengan peta aktual supaya service
        menulis keadaan sebenarnya dan config_state failed.
        """
        def actual_map(out: str):
            state, _ = parse_onu_running_state(
                out, expected=(slot, port, onu_id))
            if state is None:
                return None
            return {idx: entry["vlan"]
                    for idx, entry in state["service_port"].items()}

        try:
            actual = actual_map(await self._read_onu_state(cli, iface))
        except Exception:
            actual = None
        if actual is None:
            result.attached_partial = True
            result.message = (
                (result.message or "Attached VLANs failed")
                + "; the device state could not be read back, "
                "sync the OLT then check this ONU")
            return result
        if actual == current_map:
            result.attached_service_ports = dict(current_map)
            return result
        mgmt = set(management_vlans or ())
        wanted = sorted({v for v in current_map.values() if v not in mgmt})
        try:
            commands, _final = za.attached_vlans_plan(
                slot, port, onu_id, wanted, current_map=actual,
                management_vlans=management_vlans)
            if commands:
                absent = frozenset(
                    c for c in commands if c.startswith("no "))
                restore = await self._send_config(
                    cli, commands, persist=True, absent_ok=absent)
                if not restore.success:
                    raise DriverError(restore.message or "restore rejected")
            verified = actual_map(await self._read_onu_state(cli, iface))
        except Exception:
            verified = None
        if verified == current_map:
            result.attached_service_ports = dict(current_map)
            result.message = (
                (result.message or "Attached VLANs failed")
                + "; the original service-ports were restored")
            return result
        result.attached_service_ports = verified if verified is not None \
            else actual
        result.attached_partial = True
        result.message = (
            (result.message or "Attached VLANs failed")
            + "; the original service-ports could not be restored, "
            "resync this ONU")
        return result

    async def set_attached_vlans(self, slot: int, port: int, onu_id: int, *,
                                 vlans: list[int],
                                 management_vlans=None) -> DriverResult:
        """Attached-VLAN upsert terhadap keadaan perangkat (putaran 295).

        Bentuk lama menulis ulang service-port urut 1..N dari
        daftar VLAN terurut: pada ONU ber-IP Manajemen
        (service-port 2 vport 2 VLAN manajemen), simpan modal
        attached-VLAN menukar ikatan vport WAN dan manajemen
        lalu memutus internet dan jalur TR-069 sekaligus.
        Di sini keadaan interface dibaca dulu: indeks yang
        VLAN-nya manajemen tidak disentuh, VLAN terpasang
        mempertahankan indeksnya, VLAN baru memakai ulang indeks
        yang dibebaskan/lubang terkecil (item 9). Keadaan tidak terbaca ditolak
        jujur (DriverError sesaat): tanpa peta perangkat tidak
        ada cara membuktikan indeks mana milik manajemen, dan
        tulis ulang buta persis cacatnya. Sesudah kirim,
        keadaan dibaca ulang dan peta akhir diverifikasi.
        """
        iface = self._onu_iface(slot, port, onu_id)
        async with self._open_cli() as cli:
            running = await self._read_onu_state(cli, iface)
            iface_state, _mng_state = parse_onu_running_state(
                running, expected=(slot, port, onu_id))
            if iface_state is None:
                raise DriverError(
                    "ONU interface state could not be read; attached "
                    "VLANs were not changed, sync the OLT and try again")
            current_map = {
                idx: entry["vlan"]
                for idx, entry in iface_state["service_port"].items()}
            commands, final = za.attached_vlans_plan(
                slot, port, onu_id, vlans, current_map=current_map,
                management_vlans=management_vlans)
            if not commands:
                result = await self._persist_running(
                    cli, running,
                    "Attached VLANs already match on the device; "
                    "no commands sent")
                result.attached_service_ports = final
                return result
            absent = frozenset(c for c in commands if c.startswith("no "))
            result = await self._send_config(
                cli, commands, persist=True, absent_ok=absent)
            if not result.success:
                return await self._restore_attached_vlans(
                    cli, iface, slot, port, onu_id, current_map,
                    management_vlans, result)
            # Verifikasi peta akhir: perintah diterima prompt
            # belum membuktikan service-port terpasang seperti
            # rencana (mis. indeks ditolak diam-diam firmware).
            verify_out = await self._read_onu_state(cli, iface)
            verify_state, _ = parse_onu_running_state(
                verify_out, expected=(slot, port, onu_id))
            if verify_state is None:
                # Baca-ulang tidak terparse bukan bukti peta
                # akhir cocok (putaran 297): bentuk lama
                # melewati perbandingan dan melaporkan sukses
                # dengan peta rencana, persis sukses palsu
                # yang verifikasi ini ada untuk mencegahnya.
                # Gagal transient seperti _verify_wan_vlan_
                # installed: retry membaca ulang keadaan.
                return DriverResult(
                    success=False,
                    raw_command=result.raw_command,
                    raw_output=result.raw_output,
                    message=(
                        "Attached VLANs could not be verified: the "
                        "final device state could not be read; "
                        "the job will be retried"),
                    transient=True)
            actual = {
                idx: entry["vlan"]
                for idx, entry in verify_state["service_port"].items()}
            if actual != final:
                # Peta akhir menyimpang dari rencana: pulihkan
                # asal atau laporkan sebagian jujur (item 9),
                # bukan gagal transient yang membiarkan DB
                # mengklaim daftar lama.
                mismatch = DriverResult(
                    success=False,
                    raw_command=result.raw_command,
                    raw_output=result.raw_output,
                    message=(
                        "Attached VLANs did not settle as planned "
                        f"(device {actual}, planned {final})"),
                    transient=True)
                restored = await self._restore_attached_vlans(
                    cli, iface, slot, port, onu_id, current_map,
                    management_vlans, mismatch)
                if not restored.attached_partial:
                    restored.transient = False
                return restored
            result.attached_service_ports = final
            return result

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
        iface = self._onu_iface(slot, port, onu_id)
        async with self._open_cli() as cli:
            running = await self._read_onu_state(cli, iface)
            iface_state, mng_state = parse_onu_running_state(
                running, expected=(slot, port, onu_id))
            full = iface_state is None or mng_state is None
            if full:
                commands = za.build_onu_mode_omci_full(
                    slot, port, onu_id, onu_mode=onu_mode,
                    wan_mode=wan_mode, wan_vlan=wan_vlan,
                    old_vlan=old_vlan,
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
                return await self._persist_running(
                    cli, running,
                    "ONU mode already matches on the device; "
                    "no commands sent")
            # Toleransi security-mgmt hanya untuk telnet, sama
            # seperti set_mgmt_ip_host (putaran 179 D5); aturan
            # web hanya dilewati pada penolakan ME 63990 ONT
            # (FiberHome HG6045F3, akses web via ACL TR-069).
            tolerated = {c for c in commands
                         if c.startswith("security-mgmt")
                         and "protocol telnet" in c}
            unsupported = frozenset(
                c for c in commands
                if c.startswith("security-mgmt")
                and "protocol web" in c)
            if full:
                # Urutan penuh tidak tahu entri yang sudah ada: duplikat
                # flow/vlan-filter adalah keadaan tujuan, bukan gagal.
                tolerated |= {c for c in commands
                              if c.startswith(("flow 1 pri",
                                               "vlan-filter iphost 1 pri"))}
            absent = frozenset(c for c in commands if c.startswith("no "))
            result = await self._send_config(
                cli, commands, persist=True, absent_ok=absent,
                tolerated_ok=frozenset(tolerated),
                unsupported_ok=unsupported)
            if result.success and full:
                # Toleransi duplikat flow/vlan-filter di atas hanya
                # sah bila entri tujuan benar-benar terpasang
                # (putaran 90); pembuktiannya satu definisi dengan
                # set_onu_vlan di _verify_wan_vlan_installed.
                result = await self._verify_wan_vlan_installed(
                    cli, iface, (slot, port, onu_id),
                    wan_vlan, old_vlan, result)
            if not result.success and "63993" in (result.raw_output or "")\
                    and any(c.startswith("pppoe 1") for c in commands):
                # 63993 unknown ME: ONT (mis. Huawei HG8145V5) tidak
                # punya ME PPPoE OMCI. SmartOLT menelan kode ini
                # sebagai benign sehingga kegagalannya senyap; di
                # sini kegagalan dilaporkan apa adanya.
                result.message = (
                    "This ONT does not support PPPoE over OMCI "
                    "(OLT: 63993 unknown ME). Use the TR-069 method "
                    "or configure PPPoE from the ONU web page.")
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
            raise CommandValidationError("Command list is empty")
        # Perintah penghapusan (`no service-port N`, `no ssid ctrl ...`,
        # `no vlan port ...`) bersifat absent-toleran seperti set_onu_vlan:
        # target yang sudah tidak ada di perangkat (DB dan perangkat
        # bergeser, atau klik ulang sesudah kegagalan parsial) adalah
        # keadaan tujuan yang tercapai, bukan alasan menggagalkan seluruh
        # aksi selamanya. Error lain pada perintah yang sama tetap gagal.
        absent_ok = frozenset(c for c in commands if c.startswith("no "))
        async with self._open_cli() as cli:
            result = await self._send_config(cli, commands, persist=True,
                                             absent_ok=absent_ok,
                                             tolerated_ok=tolerated)
            if result.success:
                result = await self._verify_space_ssids(
                    cli, commands, result)
            return result

    async def _verify_onu_text_fields(
            self, cli, iface: str, position: tuple[int, int, int],
            expected: dict[str, str | None],
            result: DriverResult) -> DriverResult:
        """Buktikan name/description terpasang utuh sesudah tulis.

        Keluarga perangkat ini bisa memotong nilai WORD diam-diam
        tanpa %Error (preseden 257 D2 pada SSID): name/description
        yang dikirim tanpa baca-ulang bisa mengaku sukses selagi
        perangkat menyimpan teks terpotong, lalu sinkron inventaris
        menimpa DB dengan teks terpotong itu (putaran 305 D4).
        Batas perangkat tidak ditebak; baca-ulang stanza interface
        posisi ini membandingkan nilai terpasang dengan nilai yang
        dikirim. Berbeda berarti gagal jujur; tidak terbaca
        berarti transient karena retry upsert bisa membuktikan
        ulang keadaan akhirnya.
        """
        wanted = {
            field: za.validate_cli_text(value, "ONU Name"
                                        if field == "name"
                                        else "ONU Description").strip()
            for field, value in expected.items() if value}
        if not wanted:
            return result

        def _unproven(verify_out: str, transient: bool = False) -> DriverResult:
            return DriverResult(
                success=False, transient=transient,
                raw_command=result.raw_command,
                raw_output=redact_secrets(
                    (result.raw_output or "") + "\n" + verify_out),
                message=(
                    "Commands sent, but final-state verification did "
                    "not prove the requested ONU name/description "
                    "installed as-is on the device (the OLT may have "
                    "truncated it); sync the OLT then check this ONU"))

        try:
            verify_out = await self._read_onu_state(cli, iface)
        except asyncio.CancelledError:
            raise
        except Exception:
            return _unproven("", transient=True)
        v_iface, _v_mng = parse_onu_running_state(
            verify_out, expected=position)
        if v_iface is None:
            return _unproven(verify_out, transient=True)
        verified = all(v_iface.get(field) == value
                       for field, value in wanted.items())
        return result if verified else _unproven(verify_out)

    async def _verify_space_ssids(self, cli, commands: list[str],
                                  result: DriverResult) -> DriverResult:
        """Buktikan SSID ber-spasi terpasang utuh di perangkat.

        Help perangkat menyatakan `ssid ctrl <wifi> name <WORD
        1-32>` (token tunggal): SSID ber-spasi yang dikirim tak
        terkuotasi bisa ditolak jujur (%Error, tertangkap
        _send_config) atau terpotong diam-diam ke kata pertama
        tanpa %Error, dan bentuk kedua adalah sukses palsu yang
        menulis SSID utuh ke port_configs padahal perangkat
        memasang yang terpotong (putaran 257 D2). SSID satu kata
        mengikuti token WORD persis dan tidak diverifikasi.
        SSID ber-spasi hanya sukses bila baca-ulang stanza
        pon-onu-mng posisi ini membuktikan SSID utuh terpasang;
        terpotong/berbeda/tidak terbaca gagal jujur pola
        verifikasi keadaan akhir set_onu_mode_omci."""
        requested: list[tuple[str, str]] = []
        iface: str | None = None
        position: tuple[int, int, int] | None = None
        for cmd in commands:
            m = re.match(r"ssid ctrl (\S+) name (.+)$", cmd)
            if m and " " in m.group(2).strip():
                requested.append((m.group(1), m.group(2).strip()))
            pm = re.match(
                r"pon-onu-mng (gpon-onu_(\d+)/(\d+)/(\d+):(\d+))$", cmd)
            if pm:
                iface = pm.group(1)
                parts = [_safe_int(pm.group(i)) for i in (2, 3, 4, 5)]
                if all(p is not None for p in parts):
                    position = (parts[1], parts[2], parts[3])
        if not requested:
            return result

        def _unproven(verify_out: str, transient: bool = False) -> DriverResult:
            return DriverResult(
                success=False, transient=transient,
                raw_command=result.raw_command,
                raw_output=redact_secrets(
                    (result.raw_output or "") + "\n" + verify_out),
                message=(
                    "Commands sent, but final-state verification did "
                    "not prove the requested SSID installed as-is "
                    "on the device (the OLT may have truncated it "
                    "at the first space); sync the OLT then check "
                    "this ONU"))

        if iface is None or position is None:
            # Daftar perintah kita sendiri tidak memuat posisi
            # yang bisa diverifikasi: deterministik, retry tidak
            # mengubahnya.
            return _unproven("")
        try:
            verify_out = await self._read_onu_state(cli, iface)
        except asyncio.CancelledError:
            raise
        except Exception:
            # Perintah sudah terkirim dan terpersist sebelum
            # baca-ulang ini: kegagalan baca adalah keadaan
            # tidak diketahui, bukan bukti SSID terpotong.
            # Gagal permanen di sini meninggalkan DB dan
            # perangkat menyimpang padahal retry bisa membuktikan
            # SSID utuh (putaran 263 D3, pola verifikasi omci
            # yang meneruskan galat baca-ulang).
            return _unproven("", transient=True)
        _v_iface, v_mng = parse_onu_running_state(
            verify_out, expected=position)
        if v_mng is None:
            return _unproven(verify_out, transient=True)
        matches = list(_ONU_MNG_STANZA_RE.finditer(verify_out))
        if len(matches) != 1:
            return _unproven(verify_out, transient=True)
        installed: dict[str, str] = {}
        conflicted: set[str] = set()
        for uni, name in re.findall(
                r"^[ \t]*ssid ctrl[ \t]+(\S+)[ \t]+name[ \t]+(.+?)[ \t]*$",
                matches[0].group(5), re.M):
            name = name.strip()
            if uni in installed and installed[uni] != name:
                conflicted.add(uni)
            else:
                installed[uni] = name
        verified = all(
            uni not in conflicted and installed.get(uni) == ssid
            for uni, ssid in requested)
        return result if verified else _unproven(verify_out)

    async def restore_factory(self, slot: int, port: int, onu_id: int) -> DriverResult:
        """Restore factory dijawab 501: sintaksnya belum terbukti di device.

        Tidak ada perintah restore-factory ZTE di NEXFIBER-CLI-REFERENCE.md
        (yang tercatat `ont restore-factory` itu milik CDATA, sintaks
        berbeda), dan tidak ada transkrip ONU uji untuk bentuk
        `restore factory` di mode pon-onu-mng. Mengirim perintah destruktif
        karangan ke OLT produksi melanggar aturan sintaks belum terbukti
        dijawab 501; aktifkan lagi hanya sesudah ada transkrip asli dari
        ONU test (gpon-onu_1/4/1:11).
        """
        raise NotSupportedError(
            "ZTE factory restore is not verified on a test device yet; "
            "a real command transcript is required before enabling it")

# Baris `show interface port-status <nama>` (format nyata ZXROS):
#      Port      hybrid  Native Negotiation  Speed  Duplex Flow-   Admin      Link
#                Status  VLAN     auto       (Mbps)        Ctrl    Status
#     gei_1/3/1      optical  1       enable     auto    full  disable activate   down
PORT_STATUS_RE = re.compile(
    r"^[ \t]*(x?gei[_-][0-9]+/[0-9]+/[0-9]+)[ \t]+(\S+)[ \t]+([0-9]+)[ \t]+(\S+)[ \t]+(\S+)"
    r"[ \t]+(\S+)[ \t]+(\S+)[ \t]+(\S+)[ \t]+(\S+)[ \t\r]*$",
    re.M | re.I,
)


_PON_STANZA_HEADER_RE = re.compile(r"^\s*interface\s+(\S+)", re.M | re.I)


def parse_pon_admin_stanza(config_text: str, slot: int | None = None,
                           port: int | None = None) -> bool | None:
    """Keadaan admin port PON dari stanza interface-nya.

    Baris `no shutdown` berarti aktif, `shutdown` berarti
    nonaktif (terverifikasi live WNG/TGR 2026-12-09). Baris
    dicocokkan utuh sesudah strip supaya `no shutdown` tidak
    terbaca sebagai `shutdown`; stanza tanpa keduanya (atau
    dengan keduanya, keluaran rusak) dijawab None: tidak
    diketahui, bukan tebakan.

    `slot`/`port` mengatribusikan bacaan ke port yang ditanyakan
    (putaran 200 D1, pola parse_pon_oper_state putaran 197):
    hanya segmen di bawah header `interface gpon-olt_1/<slot>/
    <port>` yang dinilai, stanza port lain pada keluaran
    bergeser bukan bukti keadaan port ini. Tanpa slot/port
    seluruh teks dinilai dengan aturan konflik yang sama
    (pemanggil lama/tes).
    """
    text = config_text or ""
    if slot is not None and port is not None:
        wanted = f"gpon-olt_1/{slot}/{port}"
        headers = list(_PON_STANZA_HEADER_RE.finditer(text))
        # Semua segmen port yang ditanyakan dinilai: stanza yang
        # sama dua kali dengan keadaan berbeda adalah konflik,
        # bukan segmen pertama menang.
        segments = []
        for i, header in enumerate(headers):
            if header.group(1).lower() != wanted:
                continue
            end = headers[i + 1].start() if i + 1 < len(headers)\
                else len(text)
            segments.append(text[header.start():end])
        if not segments:
            return None
        text = "\n".join(segments)
    seen: set[bool] = set()
    for line in text.splitlines():
        stripped = line.strip()
        if stripped == "no shutdown":
            seen.add(True)
        elif stripped == "shutdown":
            seen.add(False)
    if len(seen) != 1:
        return None
    return seen.pop()


_PON_OPER_STATE_RE = re.compile(r"line protocol is (up|down)\b", re.I)
_PON_SHOW_HEADER_RE = re.compile(
    r"^\s*gpon-olt_(\d+)/(\d+)/(\d+)\b", re.M | re.I)
# Header seksi `show interface` interface apa pun (uplink
# xgei/gei, smartgroup, PON lain): segmen port yang ditanyakan
# berakhir di header berikutnya jenis apa pun, bukan hanya
# header gpon-olt berikutnya (putaran 345 D2).
_IFACE_SHOW_HEADER_RE = re.compile(
    r"^\s*\S+\s+is\s+(?:up|down|activate|deactivate)\b",
    re.M | re.I)


def parse_pon_oper_state(show_text: str, slot: int | None = None,
                         port: int | None = None) -> str | None:
    """Keadaan oper port PON dari `show interface gpon-olt_...`.

    Device menjawab "line protocol is up/down" (terverifikasi
    live 2026-12-09); bentuk lain dijawab None.

    Dua klaim bertentangan (up dan down pada keluaran yang sama)
    adalah tidak terbaca, bukan "up menang" (putaran 197 D1):
    bentuk substring lama memeriksa up lebih dulu sehingga
    keluaran ganda/bergeser yang memuat kedua frasa selalu
    menjawab up dan oper_state port yang mati tercatat hidup.
    Batas kata sesudah up/down menjaga frasa seperti "line
    protocol is uptime" tidak terbaca sebagai up.

    `slot`/`port` mengatribusikan bacaan ke port yang ditanyakan
    (pola gid _parse_smartgroup_state putaran 194): hanya segmen
    di bawah header `gpon-olt_1/<slot>/<port>` yang dinilai,
    segmen port lain pada keluaran bergeser bukan bukti port
    ini. Tanpa slot/port seluruh teks dinilai dengan aturan
    konflik yang sama (pemanggil lama/tes).
    """
    text = show_text or ""
    if slot is not None and port is not None:
        headers = list(_PON_SHOW_HEADER_RE.finditer(text))
        # Semua segmen port yang ditanyakan dinilai: header yang
        # sama dua kali dengan keadaan berbeda adalah konflik,
        # bukan segmen pertama menang.
        segments = []
        for i, header in enumerate(headers):
            if (_safe_int(header.group(1)), _safe_int(header.group(2)),
                    _safe_int(header.group(3))) != (1, slot, port):
                continue
            end = headers[i + 1].start() if i + 1 < len(headers)\
                else len(text)
            # Segmen juga berakhir di header seksi interface
            # lain (putaran 345 D2): keluaran bergeser yang
            # memuat seksi uplink/smartgroup sesudah header PON
            # ini sebelumnya mengatribusikan "line protocol"
            # interface itu ke port PON ini, atau menenggelamkan
            # klaim PON sendiri menjadi konflik. Pencarian
            # mulai sesudah baris header PON ini sendiri, yang
            # juga cocok pola header interface.
            line_end = text.find("\n", header.start())
            search_from = len(text) if line_end < 0 else line_end + 1
            following = _IFACE_SHOW_HEADER_RE.search(
                text, search_from, end)
            if following is not None:
                end = following.start()
            segments.append(text[header.start():end])
        if not segments:
            return None
        text = "\n".join(segments)
    states = {m.group(1).lower()
              for m in _PON_OPER_STATE_RE.finditer(text)}
    if len(states) != 1:
        return None
    return states.pop()


def _parse_port_status(output: str, *, max_slot: int = MAX_SLOT) -> list[InterfaceStatus]:
    """Satu baris per port uplink; baris header dan error per-port diabaikan.

    PVID di luar 1..4094 berarti barisnya bukan baris status yang sah
    (kolom bergeser/keluaran rusak): baris dilewati, bukan ditampilkan
    sebagai VLAN karangan.

    Port yang sama dua kali: baris identik adalah satu status sah;
    dua baris berbeda untuk port yang sama adalah konflik dan port
    itu dikeluarkan (tidak terbaca), bukan dua baris bertentangan
    yang tampil bersamaan atau dipilihkan salah satu diam-diam.

    `max_slot` adalah hook model pemanggil (putaran 194 D1):
    baris ber-slot di atas batas sasis model itu (C300: 32)
    mustahil untuk device ini dan dilewati seperti komponen
    mustahil lain, bukan ditampilkan sebagai port nyata yang
    jalur tulisnya sendiri menolak. Pemanggil tanpa konteks
    model memakai batas kewajaran keluarga."""
    by_name: dict[str, InterfaceStatus] = {}
    conflicted: set[str] = set()
    for m in PORT_STATUS_RE.finditer(output):
        # Nama ber-komponen mustahil (slot/port 0 atau raksasa dari
        # keluaran rusak) adalah baris rusak: dilewati seperti pvid
        # tak sah, bukan ditampilkan sebagai port karangan yang lalu
        # gagal cocok dengan nama tervalidasi jalur tulis (146 D3).
        parts = _uplink_parts(m.group(1), max_slot=max_slot)
        if parts is None:
            continue
        pvid = _bounded_int(_safe_int(m.group(3)), 1, 4094)
        if pvid is None:
            continue
        # Link di luar kontrak up/down (types.InterfaceStatus)
        # adalah kolom bergeser yang kebetulan menjaga PVID
        # numerik: baris dilewati seperti PVID tak sah, bukan
        # ditampilkan sebagai status karangan (putaran 257 D4).
        if m.group(9).lower() not in ("up", "down"):
            continue
        # Field lain di luar himpunan sahnya adalah kolom
        # bergeser yang sama (putaran 260): auto_nego/flow_ctrl
        # enable|disable, speed auto atau PORT_SPEEDS, duplex
        # DUPLEXES, admin_status activate|deactivate (himpunan
        # jalur tulis build_port_config_commands + transkrip
        # fixture). Baris dilewati seperti link tak sah, bukan
        # ditampilkan sebagai status karangan yang juga bisa
        # memicu konflik dan mengeluarkan baris sah port sama.
        # Media (kolom hybrid) tidak dibatasi: himpunan sahnya
        # belum terverifikasi di luar "optical" fixture.
        if m.group(4).lower() not in ("enable", "disable"):
            continue
        if m.group(5).lower() not in ("auto",) + PORT_SPEEDS:
            continue
        if m.group(6).lower() not in DUPLEXES:
            continue
        if m.group(7).lower() not in ("enable", "disable"):
            continue
        if m.group(8).lower() not in ("activate", "deactivate"):
            continue
        row = InterfaceStatus(
            name=_uplink_canonical(parts), media=m.group(2).lower(), pvid=pvid,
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


_SMARTGROUP_STATE_RE = re.compile(
    r"^(smartgroup[0-9]+)\s+is\s+(up|down),\s+line protocol is\s+(up|down)",
    re.M | re.I)


def _parse_smartgroup_state(output: str,
                            gid: int | None = None) -> tuple[str, str] | None:
    """`show interface smartgroup<N>`: (admin, link) apa adanya.

    Bentuk nyata TGR: "smartgroup1 is up, line protocol is down"
    (admin aktif, protokol mati karena anggota belum tautan).
    Interface tidak ada dijawab "%Code 1001: Error, no such an
    interface exist." (GBB) dan menghasilkan None: grup itu
    memang tidak ada, bukan grup mati.

    `gid` mengatribusikan baris ke grup yang ditanyakan
    (putaran 194 D2): baris smartgroup bernomor lain pada
    keluaran bergeser bukan bukti grup ini ada, dan dua baris
    bertentangan untuk grup yang sama adalah tidak terbaca
    (None), bukan baris pertama menang — pola konflik parser
    port-status/kartu. Baris identik berulang tetap satu
    nilai sah. Tanpa gid, semua baris dinilai dengan aturan
    konflik yang sama."""
    states: set[tuple[str, str]] = set()
    for m in _SMARTGROUP_STATE_RE.finditer(output or ""):
        if gid is not None:
            number = _safe_int(m.group(1)[len("smartgroup"):])
            if number != gid:
                continue
        states.add((m.group(2).lower(), m.group(3).lower()))
    if len(states) != 1:
        return None
    return next(iter(states))


#: Basis ifIndex tabel antarmuka ZTE (ifTable): terverifikasi di
#: GBB/WNG (C320) dan TGR (C300) 2026-12-08: ifIndex =
#: basis + slot*256 + port untuk port PON maupun uplink
#: (xgei_1/3/2 GBB = 285278978, PON 1/2/1 = 285278721).
UPLINK_IFINDEX_BASE = 285278208


def _decode_uplink_ifindex(ifindex: int, *, max_slot: int = MAX_SLOT) -> tuple[int, int] | None:
    """ifIndex ifTable -> (slot, port), atau None bila di luar
    skema (baris agen rusak tidak boleh menjadi port karangan)."""
    if not isinstance(ifindex, int) or isinstance(ifindex, bool):
        return None
    rest = ifindex - UPLINK_IFINDEX_BASE
    if rest < 0:
        return None
    slot, port = rest // 256, rest % 256
    if not (1 <= slot <= max_slot and 1 <= port <= 64):
        return None
    return slot, port


#: Batas kewajaran kecepatan terukur uplink (Mbps): 1 Tbps
#: margin besar di atas uplink OLT tercepat yang dikenal
#: (100G). Sentinel agen 2147483647 bukan pengukuran.
MAX_UPLINK_SPEED_MBPS = 1_000_000


def _actual_speeds_from_snmp(highspeed_rows, oper_rows,
                             *, max_slot: int = MAX_SLOT) -> dict[tuple[int, int], int]:
    """Speed terukur Mbps per (slot, port) dari ifHighSpeed.

    Hanya port ber-oper up(1) yang dipercaya: port mati
    melaporkan speed nominalnya (1000/10/0 di GBB), bukan
    speed terukur. Nilai 0 atau tak terbaca = tidak ada
    bacaan, bukan nol Mbps.

    Speed di luar batas kewajaran adalah sentinel/artefak
    agen rusak, bukan pengukuran (putaran 194 D3): tanpa batas
    ini 2147483647 tampil sebagai speed terukur dan ikut
    dijumlahkan ke speed smartgroup. Duplikat bertentangan
    per posisi (oper up vs down, dua speed berbeda)
    adalah tidak terbaca untuk posisi itu, bukan baris
    terakhir menang — pola konflik parser lain; duplikat
    identik tetap satu nilai sah."""
    oper: dict[tuple[int, int], int] = {}
    oper_conflicted: set[tuple[int, int]] = set()
    for oid, value in oper_rows or []:
        # Instance persis kolomnya saja (putaran 605): suffix
        # lebih dalam bukan bacaan port dari komponen terakhir.
        pos = _decode_uplink_ifindex(
            _ifindex_of(oid, OID_IF_OPER_STATUS), max_slot=max_slot)
        state = _snmp_int(value)
        if pos is None or state is None or pos in oper_conflicted:
            continue
        if pos in oper and oper[pos] != state:
            oper_conflicted.add(pos)
            oper.pop(pos, None)
        else:
            oper[pos] = state
    speeds: dict[tuple[int, int], int] = {}
    speed_conflicted: set[tuple[int, int]] = set()
    for oid, value in highspeed_rows or []:
        pos = _decode_uplink_ifindex(
            _ifindex_of(oid, OID_IF_HIGH_SPEED), max_slot=max_slot)
        speed = _bounded_int(
            _snmp_int(value), 1, MAX_UPLINK_SPEED_MBPS)
        if pos is None or speed is None or pos in speed_conflicted:
            continue
        if pos in speeds and speeds[pos] != speed:
            speed_conflicted.add(pos)
            speeds.pop(pos, None)
        else:
            speeds[pos] = speed
    return {pos: speed for pos, speed in speeds.items()
            if oper.get(pos) == 1}


def _uplink_sort_key(name: str) -> tuple:
    """Urutan tampil port uplink: slot lalu port (bukan leksikal,
    yang menaruh slot 10 sebelum slot 3)."""
    parts = _uplink_parts(name)
    if parts is None:
        return (1, 0, 0, name)
    return (0, parts[2], parts[3], name)


def _uplink_runs(names: list[str], *, max_slot: int = MAX_SLOT) -> list[list[str]]:
    """Kelompokkan nama port menjadi rentang berurutan se-slot
    se-awalan untuk bacaan port-status bentuk rentang."""
    runs: list[list[str]] = []
    current: list[str] = []
    prev: tuple[str, int, int, int] | None = None
    for name in sorted(names, key=_uplink_sort_key):
        parts = _uplink_parts(name, max_slot=max_slot)
        if parts is not None and prev is not None\
                and parts[:3] == prev[:3] and parts[3] == prev[3] + 1:
            current.append(name)
        else:
            if current:
                runs.append(current)
            current = [name]
        prev = parts
    if current:
        runs.append(current)
    return runs


def _apply_uplink_stanza(row: InterfaceStatus, stanza: dict) -> None:
    """Terapkan field stanza live ke baris status (satu definisi
    pemetaan stanza -> InterfaceStatus untuk port fisik dan
    smartgroup). Field stanza None tidak menimpa bacaan status;
    pvid stanza hanya mengisi bila port-status tidak memberi."""
    for key in ("description", "mtu", "mode", "tagged_vlans",
                "untagged_vlans", "lacp_group", "lacp_mode"):
        value = stanza.get(key)
        if value is not None:
            setattr(row, key, value)
    if row.pvid is None and stanza.get("pvid") is not None:
        row.pvid = stanza["pvid"]


def _port_config_text(value: object, label: str) -> str:
    """Nilai speed/duplex payload -> teks ter-strip, atau tolak jujur.

    Payload job lama/korup bisa membawa speed/duplex bukan teks
    (mis. speed=1000 int dari suntingan manual): (speed or "").strip()
    meledak AttributeError yang lolos dari except ValueError worker
    dan tercatat kesalahan internal yang di-retry, padahal sebabnya
    validasi deterministik (putaran 146 D1). None berarti kosong;
    bukan teks bukan None adalah nilai mustahil."""
    if value is None:
        return ""
    if not isinstance(value, str):
        raise CommandValidationError(f"{label} must be text")
    return value.strip()


def build_port_config_commands(port: str, auto_nego: str, speed: str | None,
                               duplex: str | None, *,
                               max_slot: int = MAX_SLOT) -> list[str]:
    """Command auto-nego/speed/duplex satu port uplink; ValueError kalau input tak sah.

    Port gei tidak bisa dipaksa 10000 Mbps — device menolak diam-diam, jadi ditolak
    di sini supaya tidak ada command yang terkirim.
    """
    # Port dinilai validator uplink yang sama dengan jalur VLAN:
    # bukan teks, digit Unicode, dan komponen mustahil menjadi
    # CommandValidationError (permanen), bukan AttributeError atau
    # nama karangan yang terkirim ke interface (putaran 146 D1/D3).
    parts = _uplink_parts(port, max_slot=max_slot)
    if parts is None:
        raise CommandValidationError("Invalid port format; use gei_R/S/P or xgei_R/S/P")
    name = _uplink_canonical(parts)
    if auto_nego not in ("enable", "disable"):
        raise CommandValidationError("Auto negotiation must be enable or disable")
    if auto_nego == "enable":
        # speed/duplex terisi bersama auto-nego enable sebelumnya
        # dibuang diam-diam: job sukses seolah speed operator
        # diterapkan, padahal perintahnya hanya "negotiation auto".
        # Field tak relevan pada mode ini ditolak (pola relevansi
        # putaran 88), bukan diabaikan.
        if _port_config_text(speed, "Speed") or _port_config_text(duplex, "Duplex"):
            raise CommandValidationError(
                "Speed/duplex do not apply while auto negotiation is "
                "enabled; clear speed and duplex or select disable")
        return [f"interface {name}", "negotiation auto", "exit"]
    speed = _port_config_text(speed, "Speed")
    duplex = _port_config_text(duplex, "Duplex").lower()
    if speed not in PORT_SPEEDS:
        raise CommandValidationError("Speed must be 10, 100, 1000, or 10000 Mbps")
    if parts[0] == "gei" and speed == "10000":
        raise CommandValidationError(f"Port {name} supports at most 1000 Mbps; use an xgei port for 10000 Mbps")
    if duplex not in DUPLEXES:
        raise CommandValidationError("Duplex must be full or half")
    return [f"interface {name}", "no negotiation auto", f"speed {speed}",
            f"duplex {duplex}", "exit"]


def build_authorize_create_commands(req: AuthorizeRequest) -> list[str]:
    """Blok pembuatan entry ONU. Device menolak blok ini dengan
    `%Code 62391 ... The entry is existed` bila ONU sudah terdaftar —
    penolakan itu idempoten, bukan kegagalan (lihat `authorize`)."""
    # Hanya autentikasi SN yang punya sintaks terbukti di perangkat
    # uji; loid/password belum terbukti dan menjawab 501 jujur,
    # bukan diam-diam dikirim sebagai SN (putaran 44 D-P9).
    if (req.auth_type or "sn").lower() != "sn":
        raise NotSupportedError(
            f"ONU authentication '{req.auth_type}' is not supported yet; "
            "only SN is proven on the device")
    # Tipe dan nomor seri adalah token tunggal pada perintah ini: spasi di
    # dalamnya menggeser argumen, newline menambah perintah. Serial
    # divalidasi bentuk GPON ketat yang sama dengan builder replace-sn,
    # bukan pola nama profil yang longgar: serial cacat harus gagal di
    # builder, bukan ditolak perangkat sesudah entry lama terhapus.
    # normalize_serial, bukan strip().upper() (putaran 662, pola
    # 654): upper() memetakan ß menjadi SS dan sekeluarganya,
    # sehingga serial non-ASCII berubah menjadi serial sah lain
    # yang tidak pernah diketik operator lalu lolos regex di
    # bawah. Bukan-teks juga gagal di sini sebagai
    # CommandValidationError, bukan AttributeError mentah.
    if not isinstance(req.serial_number, str):
        raise CommandValidationError(
            f"Invalid serial number: {short_repr(req.serial_number)}")
    sn = normalize_serial(req.serial_number)
    if not re.match(r"^[A-Z0-9]{8,20}$", sn):
        raise CommandValidationError(f"Invalid serial number: {short_repr(req.serial_number)}")
    _require_position(req.slot, req.port, req.onu_id)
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
    _require_position(req.slot, req.port, req.onu_id)
    onu_iface = f"gpon-onu_1/{req.slot}/{req.port}:{req.onu_id}"
    commands = [f"interface {onu_iface}"]
    if req.name:
        commands.append(f"name {za.validate_cli_text(req.name, 'ONU Name')}")
    if req.description:
        commands.append(
            f"description {za.validate_cli_text(req.description, 'ONU Description')}")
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
    diganti bila VLAN-nya berbeda. Daftar kosong berarti device
    sudah persis seperti diminta.
    """
    _require_position(req.slot, req.port, req.onu_id)
    onu_iface = f"gpon-onu_1/{req.slot}/{req.port}:{req.onu_id}"
    commands: list[str] = []
    if req.name:
        name = za.validate_cli_text(req.name, "ONU Name")
        if iface_state.get("name") != name:
            commands.append(f"name {name}")
    if req.description:
        descr = za.validate_cli_text(req.description, "ONU Description")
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
    """Penolakan device karena entry ONU sudah ada (bentuk nyata 62391).

    Penanda angka bare "62391" hanya dihitung pada baris galat
    device (diawali %): keluaran blok pembuatan memuat echo
    perintah `onu <id> type ... sn <serial>`, dan serial sah bisa
    memuat potongan 62391, sehingga kegagalan pembuatan lain
    (mis. tipe ditolak device) terbaca entry-exists dan
    operator menerima sebab "serial lain" yang karangan
    (putaran 170). Frasa multi-kata tidak bisa lahir dari echo
    token perintah itu, jadi tetap dihitung di baris mana pun."""
    for line in (output or "").lower().splitlines():
        stripped = line.lstrip()
        if stripped.startswith("%") and any(
                marker in stripped for marker in _ENTRY_EXISTS_MARKERS):
            return True
        if any(marker in stripped for marker in _ENTRY_EXISTS_MARKERS
               if " " in marker):
            return True
    return False

logger = logging.getLogger(__name__)


_SLOT_PORT_RE = re.compile(r"^gpon(?:-olt|-onu)?_(\d+)/(\d+)/(\d+)$")


def _parse_slot_port(iface: str) -> tuple[int, int]:
    # "gpon-olt_1/3/6" -> rack is always 1 in these transcripts; slot=3, port=6.
    # Bentuk lain (ifDescr rusak dari perangkat) -> ValueError yang jelas,
    # bukan IndexError dari split yang tidak terperiksa.
    m = _SLOT_PORT_RE.match((iface or "").strip())
    if m is None:
        raise ValueError(f"Unknown PON interface name: {short_repr(iface)}")
    slot, port = _safe_int(m.group(2)), _safe_int(m.group(3))
    if _safe_int(m.group(1)) != 1 or slot is None or port is None:
        raise ValueError(f"Unknown PON interface name: {short_repr(iface)}")
    return slot, port


def _ifindex_of(oid: object,
                base_oids: str | tuple[str, ...]) -> int | None:
    """ifIndex baris walk kolom ifTable, atau None.

    Instance kolom ifTable (ifName/ifDescr/ifOperStatus/
    ifAdminStatus/ifHighSpeed) adalah tepat satu subidentifier
    sesudah OID kolomnya. Bentuk lama mengambil komponen
    terakhir OID apa pun, jadi baris bersuffix lebih dalam
    dari agen/proxy rusak (mis. ifOperStatus.999.<idx>)
    dinilai instance <idx> dan status/kecepatan/ifindex-nya
    menempel ke port yang tidak pernah melaporkannya
    (putaran 605). Suffix dinilai persis satu komponen
    terhadap OID kolom yang dikenal pemanggil, pola
    _oid_suffix_ints tabel ONU."""
    if not isinstance(oid, str):
        return None
    bases = (base_oids,) if isinstance(base_oids, str) else base_oids
    value = None
    for base in bases:
        suffix = _oid_suffix_ints(oid, base, 1)
        if suffix is not None:
            value = suffix[0]
            break
    # ifIndex SNMP adalah int32 positif; subidentifier di atas
    # 2^31-1 dari agen rusak meledakkan kolom Integer pon_ports.
    if value is None or not 1 <= value <= 2_147_483_647:
        return None
    return value


# Rack ditangkap dan wajib 1 di pemanggil (putaran 203 D1): bentuk
# lama membuang rack, sehingga nama gpon_2/3/4 terpetakan ke PON
# 3/4 rack 1 — jalur ifDescr lewat _parse_slot_port sudah menolak
# rack lain sejak putaran 179, jalur ifName tertinggal.
_PON_IF_NAME_RE = re.compile(r"^gpon(?:-olt)?_(\d+)/(\d+)/(\d+)$")


def _dedupe_pon_ports(ports: list[PonPortInfo]) -> list[PonPortInfo]:
    """Satu baris per PON dari klaim ifName/ifDescr.

    Nama PON yang sama dua kali: klaim ifindex identik adalah satu
    nilai sah; dua ifindex berbeda untuk PON yang sama adalah
    konflik dan ifindex-nya tidak terbaca (None), bukan klaim
    terakhir menang diam-diam di dict konsumen (putaran 83, pola
    _parse_pon_oper_states). Keberadaan PON-nya sendiri tidak
    berkonflik: kedua baris sama-sama mengklaim PON itu ada.
    Urutan kemunculan pertama dipertahankan.
    """
    claims: dict[tuple[int, int], set[int]] = {}
    order: list[tuple[int, int]] = []
    for info in ports:
        key = (info.slot, info.port)
        if key not in claims:
            claims[key] = set()
            order.append(key)
        if info.ifindex is not None:
            claims[key].add(info.ifindex)
    return [
        PonPortInfo(slot=slot, port=port,
                    ifindex=next(iter(claims[(slot, port)]))
                    if len(claims[(slot, port)]) == 1 else None)
        for slot, port in order
    ]


def _pon_ifindex_map(name_rows,
                     max_slot: int = MAX_SLOT) -> dict[int, tuple[int, int]]:
    """ifindex -> (slot, port) PON dari walk nama interface.

    Nama diterima dalam dua bentuk nyata: ifName "gpon_1/2/1"
    (C320 WNG) dan ifDescr "gpon-olt_1/2/1" (firmware lama).
    Satu ifindex yang mengklaim dua PON berbeda dibuang:
    pemetaannya ambigu, bukan nama terakhir menang.
    """
    pon_by_ifindex: dict[int, tuple[int, int]] = {}
    conflicted_ifindex: set[int] = set()
    for oid, value in name_rows:
        # _snmp_text seperti jalur ifName list_pon_ports
        # (putaran 293): str() mentah OctetString mendekode
        # latin-1 dan mempertahankan karakter kontrol.
        name = (_snmp_text(value) or "").strip().strip("'\"").lower()
        m = _PON_IF_NAME_RE.match(name)
        if not m:
            continue
        # Nama datang dari kolom ifName atau cadangan ifDescr;
        # instance persis salah satu kolom itu saja (605).
        idx = _ifindex_of(oid, (OID_IF_NAME, OID_IF_DESCR))
        if _safe_int(m.group(1)) != 1:
            continue
        slot, port = _safe_int(m.group(2)), _safe_int(m.group(3))
        if idx is not None and slot is not None and port is not None\
                and _valid_position(slot, port, max_slot=max_slot):
            if idx in pon_by_ifindex and pon_by_ifindex[idx] != (slot, port):
                conflicted_ifindex.add(idx)
            else:
                pon_by_ifindex[idx] = (slot, port)
    for idx in conflicted_ifindex:
        pon_by_ifindex.pop(idx, None)
    return pon_by_ifindex


def _parse_pon_states(name_rows, status_rows, value_map: dict[int, str],
                      enum_words: str, status_oid: str,
                      max_slot: int = MAX_SLOT) -> dict[tuple[int, int], str | None]:
    """Petakan walk nama + status SNMP menjadi {(slot, port): keadaan}.

    Nilai status boleh "1", "up(1)", atau integer 1; bentuk rusak
    tidak ditebak. PON yang ada di peta nama dan punya baris
    status tetapi nilainya tidak terparse/di luar peta (mis.
    ifOperStatus 6 notPresent sesudah kartu dicabut) ditandai
    None = tidak terbaca (putaran 303 D6): tanpa penanda itu
    refresh tidak menulis apa pun dan keadaan lama ("up")
    bertahan selamanya sebagai fakta basi. PON tanpa baris
    status tetap absen dari hasil (nilai lama dipertahankan:
    walk parsial bukan bukti PON berubah). Dua ifindex
    terpetakan ke PON sama dengan keadaan bertentangan juga
    None: tidak diketahui jujur, bukan baris terakhir menang.
    """
    pon_by_ifindex = _pon_ifindex_map(name_rows, max_slot=max_slot)
    out: dict[tuple[int, int], str | None] = {}
    conflicted_pon: set[tuple[int, int]] = set()
    unreadable_pon: set[tuple[int, int]] = set()
    for oid, value in status_rows:
        idx = _ifindex_of(oid, status_oid)
        key = pon_by_ifindex.get(idx) if idx is not None else None
        if key is None:
            continue
        parsed = _snmp_int(value)
        if parsed is None:
            em = re.fullmatch(
                rf"({enum_words})\((\d+)\)", str(value).strip())
            if em:
                parsed = _safe_int(em.group(2))
                # Kata dan angka yang bertentangan ("up(2)")
                # adalah nilai korup, bukan keadaan dari
                # angkanya saja: urutan enum_words berkoresponden
                # 1..n pada kedua pemanggil (ifOperStatus dan
                # ifAdminStatus), jadi kata ke-k wajib berangka k
                # (putaran 257 D5).
                words = enum_words.split("|")
                word = em.group(1).lower()
                expected = next(
                    (i + 1 for i, w in enumerate(words)
                     if w.lower() == word), None)
                if expected is None or parsed != expected:
                    parsed = None
        if parsed is None:
            unreadable_pon.add(key)
            continue
        state = value_map.get(parsed)
        if state is None:
            unreadable_pon.add(key)
            continue
        if key in out and out[key] != state:
            conflicted_pon.add(key)
        else:
            out[key] = state
    for key in conflicted_pon:
        out.pop(key, None)
        unreadable_pon.add(key)
    for key in unreadable_pon:
        # Baris terbaca sah untuk PON yang sama (ifindex lain)
        # tetap menang atas baris rusak: keadaan terbukti dari
        # baris sah, baris rusak tidak membatalkannya.
        out.setdefault(key, None)
    return out


def _parse_pon_oper_states(name_rows, oper_rows,
                           max_slot: int = MAX_SLOT) -> dict[tuple[int, int], str | None]:
    """Petakan hasil walk nama interface + ifOperStatus menjadi {(slot, port): up/down}.

    1=up, 2=down, 7=lowerLayerDown; 3 testing / 4 unknown /
    5 dormant / 6 notPresent bukan down: ditandai None (tidak
    terbaca, 303 D6) supaya refresh menulis NULL dan keadaan
    lama tidak bertahan sebagai fakta basi (D16).
    """
    return _parse_pon_states(
        name_rows, oper_rows, {1: "up", 2: "down", 7: "down"},
        "up|down|testing|unknown|dormant|notPresent|lowerLayerDown",
        OID_IF_OPER_STATUS, max_slot=max_slot)


def _parse_pon_admin_states(name_rows, admin_rows,
                            max_slot: int = MAX_SLOT) -> dict[tuple[int, int], str | None]:
    """Petakan walk nama + ifAdminStatus menjadi {(slot, port): enabled/disabled}.

    1=up (enabled), 2=down (disabled), 3=testing ditandai
    None (303 D6): keadaan admin tidak diketahui jujur,
    bukan tebakan dan bukan keadaan lama yang basi.
    """
    return _parse_pon_states(
        name_rows, admin_rows, {1: "enabled", 2: "disabled"},
        "up|down|testing", OID_IF_ADMIN_STATUS, max_slot=max_slot)

# (?<!\d) di kedua regex uncfg (putaran 410): pencarian tidak
# berjangkar di dalam rentetan digit raksasa backtracking
# kuadratik (tiap posisi awal di dalam rentetan mengulang
# pemindaian \d+ sampai ujungnya; baris 50 ribu digit terukur
# belasan detik di kedua parser). Posisi baris sah selalu
# diawali awal rentetan digitnya: digit yang menempel di
# depannya adalah bagian komponen rack itu sendiri, dan
# prefiks gpon-onu_ yang didahului digit tetap tertangkap
# lewat komponen posisinya yang berawalan garis bawah.
_UNCFG_ROW_RE = re.compile(
    r"(?<!\d)(?:gpon-onu_)?(\d+/\d+/\d+):\d+\s+(\S+)(?:\s+(\S+))?")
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
            if len(parts) != 3 or _safe_int(parts[0]) != 1\
                    or slot is None or port is None\
                    or not _valid_position(slot, port, max_slot=max_slot):
                continue  # posisi karangan dari baris rusak: jangan buat pending palsu
            serial = normalize_serial(m.group(2))
            if not _GPON_SERIAL_RE.match(serial):
                # Token kedua bukan serial GPON utuh (baris
                # terpotong/kolom bergeser/tipe bergeser ke posisi
                # serial): bentuk longgar 8-20 alfanumerik membaca
                # fragmen terpotong sebagai serial sah, scan
                # mengaku utuh, lalu sinkron menghapus pending
                # asli dan memasukkan pending karangan (putaran
                # 322 D322-1). Satu definisi bentuk serial GPON
                # dengan baseinfo/decoder SNMP; baris ini menjadi
                # tak ter-resolve di akuntansi kelengkapan.
                continue
            # Tipe di luar bentuk/width kolom katalog atau fragmen
            # wrap berakhir tanda hubung: tidak terbaca, serial
            # tetap sah (pola baseinfo, satu definisi
            # _bounded_onu_type). Fragmen yang lolos di sini
            # tersimpan di pending dan mengalir ke perintah CLI
            # authorize sebagai tipe yang pasti ditolak perangkat.
            onu_type = _bounded_onu_type(m.group(3))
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


# Bentuk baris uncfg longgar untuk akuntansi kelengkapan: posisi
# ONU di baris mana pun, token serial sesudahnya bila ada. Baris
# terpotong sesudah posisi tetap berbentuk baris perangkat.
_UNCFG_SHAPED_RE = re.compile(
    r"(?<!\d)(?:gpon-onu_)?(\d+)/(\d+)/(\d+):(\d+)(?:[ \t]+(\S+))?")


def _uncfg_unresolved(output: str, rows: list[UnconfiguredOnu],
                      max_slot: int = MAX_SLOT) -> int:
    """Jumlah baris berbentuk uncfg yang tidak ter-resolve parser.

    Akuntansi kelengkapan pola _state_accounting (putaran 206
    D2): baris berbentuk posisi ONU yang gagal diparse penuh
    (serial terpotong/rusak, posisi mustahil, baris terpotong
    sesudah posisi, serial berkonflik antarposisi) tetap baris
    device, jadi selisihnya terhadap hasil parse adalah
    scan parsial — bukan baris yang tidak ada. Baris duplikat
    identik adalah satu baris ter-resolve yang sama seperti
    penilaian parser, bukan baris tak ter-resolve tambahan."""
    resolved = {(r.slot, r.port, r.serial_number) for r in rows}
    seen: set[tuple[str, str, str, str, str | None]] = set()
    unresolved = 0
    for line in (output or "").splitlines():
        m = _UNCFG_SHAPED_RE.search(line)
        if not m:
            continue
        rack, slot, port, onu_id, serial_token = m.groups()
        key = (rack, slot, port, onu_id, serial_token)
        if key in seen:
            continue
        seen.add(key)
        pos = _position_key(
            slot, port, onu_id, max_slot=max_slot, rack=rack)
        if pos is None or serial_token is None:
            unresolved += 1
            continue
        serial = normalize_serial(serial_token)
        if not _GPON_SERIAL_RE.match(serial)\
                or (pos[0], pos[1], serial) not in resolved:
            unresolved += 1
    return unresolved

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
# Vendor empat karakter alfanumerik (TF2G nyata di WNG), bukan
# huruf saja: bentuk [A-Z]{4} lama menolak serial vendor berdigit
# di baseinfo sehingga posisinya tidak pernah ter-resolve inventaris
# CLI (putaran 166, cermin _decode_onu_serial). Vendor serba digit
# tetap ditolak lewat lookahead negatif.
# Suffix serial GPON adalah 4 byte hex (8 digit hex) persis
# seperti hasil _decode_onu_serial: bentuk longgar 8-12 alnum
# menerima serial mustahil (non-hex, 16 karakter) dari baris
# baseinfo bergeser sebagai identitas posisi (putaran 179 D1).
_GPON_SERIAL_RE = re.compile(r"^(?![0-9]{4})[A-Z0-9]{4}[0-9A-F]{8}$")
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
        first = stripped.split(None, 1)[0].lower()
        if stripped.startswith("!") or first in {"exit", "end"}:
            # Penutup stanza yang sah, bukan lanjutan wrap: regex
            # stanza menangkap baris berindentasi `exit` sebagai
            # bagian body, dan _STANZA_TERMINATOR_RE mengakuinya
            # sebagai akhir stanza.
            return False
        if first not in starters:
            return True
    return False

_STATE_POSITION_LINE_RE = re.compile(r"^\s*\d+/\d+/\d+:\d+\b", re.M)


def _state_row_lines(output: str) -> int:
    """Jumlah baris keluaran state yang berbentuk posisi ONU.

    Dipakai penanda keutuhan snapshot: baris posisi yang gagal diparse
    penuh oleh _parse_onu_state (kolom bergeser, posisi mustahil, baris
    terpotong) tetap baris device, jadi selisihnya terhadap hasil
    parse adalah baris tak ter-resolve, bukan baris yang tidak ada.
    """
    return len(_STATE_POSITION_LINE_RE.findall(output or ""))


_STATE_SHAPED_POSITION_RE = re.compile(
    r"^\s*(\d+)/(\d+)/(\d+):(\d+)\b", re.M)


def _state_accounting(output: str, states: list[OnuSnapshot],
                      max_slot: int = MAX_SLOT) -> tuple[int, int]:
    """(state_total, unresolved) dari posisi berbeda keluaran state.

    Posisi berbentuk baris state yang tidak ter-resolve parser
    (kolom bergeser, posisi mustahil, duplikat bertentangan) adalah
    baris device yang tidak ter-resolve; baris duplikat identik
    adalah satu posisi ter-resolve yang sama seperti penilaian
    parser, bukan baris tak ter-resolve tambahan (putaran 134 D3).
    Posisi mustahil dihitung sekali per posisi mentah berbeda:
    token raksasa/non-ASCII tidak meledakkan int() (_position_key
    menjawab None) dan tetap menahan keutuhan snapshot.
    """
    shaped_valid: set[tuple[int, int, int]] = set()
    shaped_invalid: set[tuple[str, str, str, str]] = set()
    for rack, slot, port, onu_id in _STATE_SHAPED_POSITION_RE.findall(
            output or ""):
        key = _position_key(slot, port, onu_id, max_slot=max_slot, rack=rack)
        if key is None:
            shaped_invalid.add((rack, slot, port, onu_id))
        else:
            shaped_valid.add(key)
    resolved = {(s.slot, s.port, s.onu_id) for s in states}
    unresolved = len(shaped_valid - resolved) + len(shaped_invalid)
    total = max(len(states), len(shaped_valid) + len(shaped_invalid))
    return total, unresolved


def _running_config_complete(output: str) -> bool:
    """`show running-config` utuh berakhir baris "end" sebelum prompt.

    Satu definisi bukti keutuhan untuk semua pembaca konfigurasi
    penuh (backup, inventaris, baca community): bacaan yang
    berhenti di tengah (prompt semu di tengah keluaran, potongan
    tanpa penanda cap) tidak berakhir terminator, dan
    mengonsumsinya sebagai konfigurasi utuh membuat stanza
    terpotong terbaca "tanpa PPPoE/WAN" lalu adopsi membersihkan
    kredensial pelanggan yang sebenarnya masih ada.

    Terminator wajib baris isi TERAKHIR (putaran 161 D2): bentuk
    lama menerima baris "end" di mana pun, jadi keluaran yang
    terpotong sesudah baris "end" lain di tengah konfigurasi
    (teks banner, stanza yang memuat baris itu) tetap terbaca
    utuh padahal stanza sesudahnya hilang. Baris kosong dan
    prompt penutup sesudah "end" dilewati; baris isi lain
    sesudah "end" berarti "end" itu bukan terminator akhir.
    """
    for line in reversed((output or "").splitlines()):
        stripped = line.strip()
        if not stripped:
            continue
        if stripped == "end":
            return True
        if _PROMPT_LINE_RE.match(stripped):
            continue
        return False
    return False


# Prompt CLI penutup keluaran ("OLT#", "OLT(config)#"): satu-
# satunya baris yang sah sesudah terminator "end".
_PROMPT_LINE_RE = re.compile(r"^[\w.\-]+(?:\([^)]*\))?[#>]$")


def _raise_on_cli_error(command: str, output: str) -> None:
    """Keluaran %Error pada perintah baca adalah kegagalan jujur (D2),
    bukan hasil kosong yang sukses: snapshot parsial ber-%Error yang
    diparse sebagai utuh meng-auto-hapus ONU nyata."""
    if output_truncated(output):
        # Keluaran terpotong cap transport tidak pernah snapshot utuh:
        # tanpa cek ini state terpotong terhitung unresolved=0 dan
        # auto-hapus ONU nyata terbuka.
        raise DriverError(f"{command} output was truncated beyond the size limit")
    if is_error_output(output or "", ZTE_ERROR_PATTERNS):
        raise DriverError(
            f"{command} rejected by device: "
            f"{redact_secrets((output or '').strip())[:200]}")


def _parse_onu_state(output: str, max_slot: int = MAX_SLOT) -> list[OnuSnapshot]:
    """`show gpon onu state` (semua PON atau satu PON) -> posisi + status + admin state.
    serial_number diisi belakangan dari baseinfo; command ini tidak memuat SN.
    """
    snapshots: list[OnuSnapshot] = []
    seen: dict[tuple[int, int, int], tuple[str, str | None]] = {}
    conflicted: set[tuple[int, int, int]] = set()
    for m in _ONU_STATE_ROW_RE.finditer(output):
        _rack, slot, port, onu_id, admin, phase = m.groups()
        key = _position_key(slot, port, onu_id, max_slot=max_slot, rack=_rack)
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
# \Z bukan $ (putaran 357 D1, kelas 353): $ cocok sebelum newline
# penutup, jadi "F660\n" lolos _bounded_onu_type dan tersimpan
# mentah mengalir ke perintah CLI authorize.
_BASEINFO_TYPE_RE = re.compile(r"^[A-Za-z0-9._-]+\Z")
# Batas panjang tipe hasil gabungan: lebar kolom onus.onu_type dan
# batas skema katalog. Melebihi itu tipe tidak terbaca (None), serial
# tetap ter-resolve; katalog tidak dibuat dari potongan sampah.
MAX_ONU_TYPE_LEN = 50


def _parse_onu_baseinfo(
        output: str, max_slot: int = MAX_SLOT
) -> dict[tuple[int, int, int], tuple[str, str | None]]:
    """`show gpon onu baseinfo gpon-olt_<pon>` -> {(slot, port, onu_id): (SN, tipe)}.

    Nama tipe yang lebih panjang dari lebar kolom Type dipecah device ke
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
        key = _position_key(slot, port, onu_id, max_slot=max_slot, rack=_rack)
        if key is None:
            continue
        type_col = m.start(5)
        cont_re = re.compile(rf"^ {{{type_col}}}([A-Za-z0-9._-]+)\s*$")
        type_suspect = False
        for cont in lines[i + 1:]:
            cm = cont_re.match(cont)
            if cm:
                onu_type += cm.group(1)
                continue
            indent = len(cont) - len(cont.lstrip(" "))
            if indent >= type_col - 1 and cont.strip() \
                    and not _ONU_BASEINFO_ROW_RE.match(cont):
                # Baris sesudah baris induk yang mulai di
                # sekitar/sesudah kolom Type tetapi bukan
                # lanjutan sah sejajar persis adalah fragmen
                # wrap yang gagal pola persis (bergeser ke
                # kanan, dua token, token berkarakter asing):
                # bentuk lama hanya mencurigai geseran tepat
                # satu spasi satu token, sehingga lanjutan
                # rusak bentuk lain menyimpan fragmen induk
                # (mis. "ONU-type-et") sebagai tipe utuh dan
                # katalog tipe dibuat dari potongan itu
                # (putaran 322 D322-2, memperluas 305 D3).
                # Sampah berindentasi jauh di kiri kolom Type
                # bukan fragmen (D14-13), dan baris tak
                # berindentasi (baris ONU berikutnya, prompt,
                # pemisah) serta baris kosong bukan fragmen:
                # tipe induk berdiri sendiri.
                type_suspect = True
            break
        # Bentuk tidak sah, melebihi lebar katalog, atau fragmen
        # wrap berakhir tanda hubung (mis. "FIBERHOME-"): tipe
        # tidak terbaca supaya katalog tidak dibuat dari potongan
        # dan string lama tidak ditimpa fragmen; serial tetap
        # ter-resolve. Satu definisi _bounded_onu_type.
        onu_type = None if type_suspect else _bounded_onu_type(onu_type)
        # Serial perangkat bisa berhuruf campuran; bentuk kanonis
        # (huruf besar) adalah satu-satunya bentuk yang disimpan dan
        # dicari, jadi kanonikkan sejak parser.
        serial = normalize_serial(serial)
        # Bentuk serial GPON sah: 4 karakter vendor alfanumerik +
        # 8 hex (D1; vendor berdigit seperti TF2G sah, putaran 166). Baris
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

def _merge_baseinfo(
        dst: dict[tuple[int, int, int], tuple[str | None, str | None]],
        src: dict[tuple[int, int, int], tuple[str | None, str | None]],
) -> None:
    """Gabung hasil baseinfo antar keluaran dengan semantik konflik
    parser yang sama: serial berbeda untuk posisi sama menjadi
    tidak ter-resolve (None), tipe berbeda menjadi tipe None.
    Update polos membuat klaim terakhir menang nondeterministik
    di antara pekerja baseinfo konkuren (putaran 104 D9)."""
    for key, (serial, onu_type) in src.items():
        if key not in dst:
            dst[key] = (serial, onu_type)
            continue
        old_serial, old_type = dst[key]
        if old_serial != serial:
            dst[key] = (None, old_type)
        elif old_type != onu_type:
            dst[key] = (serial, None)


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
    diturunkan dari sini karena device tidak punya field itu (lihat sync_service).

    Stanza ditemukan tetapi barisnya tidak ada -> "" (device memang tidak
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
        key = _position_key(slot, port, onu_id, max_slot=max_slot, rack=_rack)
        if key is None:
            continue
        if _stanza_body_wrap_suspect(body, _IFACE_STANZA_STARTERS):
            continue  # lanjutan wrap: nama/deskripsi terpotong, tidak terbaca
        names = {v.strip() for v in _ONU_CFG_NAME_RE.findall(body)}
        descs = {v.strip() for v in _ONU_CFG_DESCR_RE.findall(body)}
        if re.search(r"^[ \t]+(?:name|description)[ \t]*$", body, re.M):
            # Baris name/description telanjang (kata kunci tanpa
            # nilai) adalah baris rusak/terpotong, bukan
            # ketiadaan nilai: membacanya sebagai "" mengosongkan
            # nama pelanggan DB dan memicu hitung ulang turunan
            # dari teks rusak (putaran 236 D2). Posisi tidak
            # terbaca, sama seperti konflik di bawah.
            conflicted.add(key)
            continue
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

_CONFIG_HEADER_RES = {
    "interface": re.compile(
        r"^[ \t]*interface\s+gpon-onu_(\d+)/(\d+)/(\d+):(\d+)\b", re.M),
    "pon-onu-mng": re.compile(
        r"^[ \t]*pon-onu-mng\s+gpon-onu_(\d+)/(\d+)/(\d+):(\d+)\b", re.M),
}


def _verify_config_position(text: str, kind: str, slot: int, port: int,
                            onu_id: int) -> None:
    """Header stanza config wajib menunjuk posisi yang diminta.

    Keluaran sesi yang bergeser bisa mengembalikan stanza posisi
    lain untuk perintah per-ONU: tanpa pemeriksaan ini output ONU
    lain tampil sebagai laporan ONU ini dan sinkron WAN mengadopsi
    PPPoE/VLAN-nya (putaran 107 D2). Header absen (stanza memang
    tidak ada, blok kosong) bukan bukti pergeseran dan dibiarkan;
    header yang ada tetapi berposisi lain gagal jujur.
    """
    for rack, s, p, i in _CONFIG_HEADER_RES[kind].findall(text or ""):
        # _safe_int, bukan int() polos: header berdigit ribuan
        # meledakkan ValueError batas konversi Python, bukan
        # DriverError jujur (putaran 110).
        if (_safe_int(rack), _safe_int(s), _safe_int(p), _safe_int(i))\
                != (1, slot, port, onu_id):
            raise DriverError(
                f"Config block {kind} on the device points to position "
                f"{rack}/{s}/{p}:{i}, not {slot}/{port}:{onu_id}; "
                "session output is inconsistent, try again")


def _parse_onu_service_port_indices(
        output: str, max_slot: int = MAX_SLOT
) -> dict[tuple[int, int, int], list[int]]:
    """`show running-config` -> {(slot, port, onu_id): [indeks service-port]}.

    Indeks nyata diperlukan pengurangan attached-VLAN: service-port
    device bisa tidak kontigu (mis. 1 dan 3), dan mencabut berdasar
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
        key = _position_key(slot, port, onu_id, max_slot=max_slot, rack=_rack)
        if key is None:
            continue
        # Stanza berlalu wrap atau memuat baris service-port yang
        # tidak cocok pola lengkap (terpotong terminal): daftar
        # indeksnya parsial dan tidak boleh mengaku lengkap —
        # pengurangan VLAN berdasar daftar parsial meninggalkan
        # service-port lama meneruskan VLAN yang sudah dicabut
        # (putaran 107 D7). Indeks di luar domain builder (1..512,
        # MAX_SERVICE_PORT_INDEX) juga membuat posisi tidak
        # terbaca, bukan dibuang diam-diam konsumen.
        if _stanza_body_wrap_suspect(body, _IFACE_STANZA_STARTERS):
            continue
        sp_lines = [ln for ln in body.splitlines()
                    if ln.strip().lower().startswith("service-port")]
        matched = _SP_LINE_RE.findall(body)
        if len(matched) != len(sp_lines):
            continue
        value = [_bounded_int(_safe_int(sp), 1, 512) for sp in matched]
        if any(v is None for v in value):
            continue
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
        key = _position_key(slot, port, onu_id, max_slot=max_slot, rack=_rack)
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


def _wan_vlan_unreadable_positions(
        output: str, max_slot: int = MAX_SLOT) -> set[tuple[int, int, int]]:
    """Posisi yang baris `flow 1`-nya ada tetapi VLAN-nya tidak
    ter-resolve: wan_vlan-nya tidak terbaca siklus ini, bukan
    bukti flow 1 dicabut (putaran 212 D1)."""
    from app.drivers.onu_report import flow1_unreadable

    return {(slot, port, onu_id)
            for slot, port, onu_id, body in _mng_stanzas(output, max_slot=max_slot)
            if flow1_unreadable(body)}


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
    interface/pelanggan pada running-config penuh, baris negasi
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
    dibuat di antara community lain yang sudah ada di device.
    """
    read_list: list[str] = []
    write_list: list[str] = []
    # Mode ro/rw tidak selalu tepat sesudah nama: perangkat nyata
    # menulis `snmp-server community <nama> view allview rw`
    # (terbukti OLT WNG 2026-12-05), jadi mode dicari sebagai
    # token ro/rw berdiri sendiri sesudah nama pada baris yang
    # sama (bukan bagian nama view/acl bertanda hubung seperti
    # `rw-list` atau `ro-view`). Baris dinilai per token
    # (putaran 322 D322-6): regex malas lama menyelesaikan dua
    # klaim mode bertentangan ("ro rw") dengan token pertama
    # dan membaca kata kunci struktur pada posisi nama
    # ("community view allview ro") sebagai nama community
    # karangan. Tepat satu token mode sah; selain itu baris
    # tidak terbaca. Nama pada himpunan kata kunci struktur
    # berarti nama hilang/bergeser, bukan community.
    for line in (output or "").splitlines():
        tokens = line.split()
        if len(tokens) < 4 \
                or tokens[0].lower() != "snmp-server" \
                or tokens[1].lower() != "community":
            continue
        name = tokens[2]
        if name.lower() in ("view", "acl", "ro", "rw", "encrypt"):
            continue
        modes = [t.lower() for t in tokens[3:]
                 if t.lower() in ("ro", "rw")]
        if len(modes) != 1:
            continue
        target = write_list if modes[0] == "rw" else read_list
        if name not in target:
            target.append(name)
    return read_list, write_list


OID_SYS_DESCR = "1.3.6.1.2.1.1.1"
# Nama papan ZTE (3902.1015): tabel papan selalu terisi pada OLT
# berjalan, jadi walk-nya membuktikan view community mencakup
# subtree enterprise ZTE, bukan hanya MIB-2 (NEXFIBER-SNMP-OID.md).
OID_BOARD_NAME = "1.3.6.1.4.1.3902.1015.2.1.1.3.1.4"


# \Z bukan $ (putaran 357 D1): nama view diinterpolasi mentah ke
# perintah community, dan "allview\n" lolos $ menjadi dua baris
# perintah di device.
_SNMP_VIEW_NAME_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]*\Z")


# Subtree yang wajib terlihat view community Nexfiber: MIB-2
# (sysDescr/IF-MIB) dan enterprise ZTE 3902 (tabel GPON/papan).
_REQUIRED_SNMP_SUBTREES = ((1, 3, 6, 1, 2, 1), (1, 3, 6, 1, 4, 1, 3902))


def _oid_parts(text: str) -> tuple[int, ...] | None:
    parts = []
    for part in str(text or "").split("."):
        value = _safe_int(part)
        if value is None or value < 0:
            return None
        parts.append(value)
    return tuple(parts) if parts else None


def parse_snmp_view(output: str) -> str | None:
    """Nama view SNMP yang mencakup subtree wajib Nexfiber, bila ada.

    View yang mencakup 1.3 melihat seluruh MIB yang dipakai
    Nexfiber (IF-MIB, MIB ZTE 3902); subtree 1.3.6.1 mencakup MIB
    yang sama dan diterima juga. Baris excluded view yang sama
    dinilai juga (putaran 104 D12): view 1.3 included yang
    mengecualikan 3902 membuat semua walk ZTE kosong, dan
    memilihnya membuat community terlanjur tersimpan di view
    salah tanpa pernah dibuatkan view benar. Baris dijangkar
    awal baris seperti parser community. Nama dikembalikan apa
    adanya dari device (huruf besar/kecil dipertahankan)
    supaya perintah community merujuk view yang benar-benar ada,
    tetapi hanya bila bentuknya nama view yang sah: nama dari
    keluaran device disisipkan ke perintah CLI, jadi token
    berkarakter aneh (mis. pemisah perintah) tidak boleh lolos
    menjadi perintah.
    """
    views: dict[str, dict[str, list[tuple[int, ...]]]] = {}
    order: list[str] = []
    for match in re.finditer(
            r"^[ \t]*snmp-server\s+view\s+(\S+)\s+(\S+)\s+"
            r"(included|excluded)\b",
            output or "", re.IGNORECASE | re.MULTILINE):
        name = match.group(1)
        subtree = _oid_parts(match.group(2))
        if subtree is None or not _SNMP_VIEW_NAME_RE.match(name):
            continue
        if name not in views:
            views[name] = {"included": [], "excluded": []}
            order.append(name)
        views[name][match.group(3).lower()].append(subtree)
    for name in order:
        entry = views[name]

        def covered(root: tuple[int, ...]) -> bool:
            return any(root[:len(inc)] == inc
                       for inc in entry["included"])

        def blocked(root: tuple[int, ...]) -> bool:
            # Excluded tumpang tindih subtree wajib ke arah mana
            # pun (awalan subtree wajib, atau di dalam subtree
            # wajib) memblokir sebagian walk Nexfiber.
            return any(exc[:len(root)] == root
                       or root[:len(exc)] == exc
                       for exc in entry["excluded"])

        if all(covered(root) and not blocked(root)
               for root in _REQUIRED_SNMP_SUBTREES):
            return name
    return None


def _generate_community() -> str:
    """Community acak 20 karakter alfanumerik (tanpa spasi)."""
    import secrets
    import string

    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(20))


# \Z bukan $ (putaran 357 D1): community diinterpolasi mentah ke
# perintah config, dan "roComm\n" lolos $ menjadi dua baris
# perintah, menembus validasi builder putaran 297.
_SNMP_COMMUNITY_RE = re.compile(r"^[A-Za-z0-9]{1,64}\Z")


def build_snmp_community_commands(
        read_community: str, write_community: str,
        view: str | None) -> list[str]:
    """Perintah config membuat community baca+tulis pada view 1.3.

    View dibuat hanya bila belum ada yang mencakup 1.3; community
    selalu merujuk view itu supaya Nexfiber bisa membaca seluruh
    MIB yang dibutuhkannya, bukan view bawaan yang sempit.
    Community divalidasi token alfanumerik di builder
    (putaran 297): pemanggil produksi hanya generator acak,
    tetapi builder publik yang menginterpolasi mentah
    membuka injeksi CLI bagi pemanggil masa depan yang
    meneruskan community dari sumber lain.
    """
    for community in (read_community, write_community):
        if not isinstance(community, str)\
                or not _SNMP_COMMUNITY_RE.match(community):
            raise CommandValidationError(
                "SNMP community must be an alphanumeric token")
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
) -> dict[tuple[int, int, int], list[tuple[int, str, str | None, str | None, str | None, str | None]]]:
    """Semua kandidat flow ber-ip-host; pemilihan VLAN management dilakukan saat sync.

    Stanza terbaca tetapi parse ambigu (bentuk ip-host tidak dikenal) -> posisi
    tidak masuk hasil (sinkron membaca None = tidak disentuh). Stanza terbaca
    dan memang tidak ada pasangan gemport/flow/ip-host -> [] (sinkron boleh
    mengosongkan kolom IP).
    """
    from app.drivers.onu_report import (
        _GEM_FLOW_RE,
        _GEM_FLOW_SHAPED_RE,
        _IPHOST_RE,
        parse_management_ip,
    )

    rows = {}
    for slot, port, onu_id, body in _mng_stanzas(output, max_slot=max_slot):
        found = parse_management_ip(body)
        if found is not None:
            rows[(slot, port, onu_id)] = found
        elif not _IPHOST_RE.search(body) and not _GEM_FLOW_RE.search(body)\
                and not _GEM_FLOW_SHAPED_RE.search(body):
            # Baris gemport berbentuk pasangan yang tidak terparse
            # pola persisnya bukan bukti stanza tanpa kandidat:
            # posisi dilewati (tidak terbaca), bukan [] yang
            # mengizinkan sinkron mengosongkan IP (putaran 212 D1).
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


def _stanza_position(match) -> tuple[int, int, int] | None:
    # Rack selain 1 bukan stanza perangkat ini (putaran 179 D2):
    # posisi None membuat stanza tidak terbaca, bukan dipetakan
    # ke posisi rack 1 yang sama.
    if _safe_int(match.group(1)) != 1:
        return None
    slot, port, onu_id = (_safe_int(match.group(2)),
                          _safe_int(match.group(3)),
                          _safe_int(match.group(4)))
    if slot is None or port is None or onu_id is None:
        return None
    return slot, port, onu_id


# Pasangan (berbentuk, persis) baris subperintah stanza pon-onu-mng
# untuk akuntansi baris rusak parse_onu_running_state (putaran
# 233 D2): baris yang berbentuk subperintahnya tetapi gagal pola
# persis peta-peta di bawah membuat keadaan mng tidak terbaca,
# bukan entri yang tidak ada. Pola persis cermin findall peta
# masing-masing supaya baris yang terparse tidak pernah ditandai.
# Pola persis memakai digit ASCII [0-9] sedangkan pola berbentuk
# tetap \d (putaran 307 D6): baris berdigit Unicode cocok pola
# berbentuk tetapi gagal persis sehingga terbaca tidak terbaca,
# bukan ketiadaan entri yang membuat builder melewatkan
# pencabutan.
_MNG_SHAPED_PAIRS = (
    (re.compile(r"^\s*flow\s+\d+(?:\s+(?:pri|vlan)\b|\s*$)", re.I),
     re.compile(r"^\s*flow\s+([0-9]+)\s+pri\s+([0-9]+)\s+vlan\s+([0-9]+)", re.I)),
    (re.compile(r"^\s*vlan-filter\s+iphost\s+\d+\b", re.I),
     re.compile(r"^\s*vlan-filter\s+iphost\s+([0-9]+)\s+pri\s+([0-9]+)\s+vlan\s+([0-9]+)", re.I)),
    (re.compile(r"^\s*flow\s+\d+\s+switch\b", re.I),
     re.compile(r"^\s*flow\s+([0-9]+)\s+switch\s+(\S+)", re.I)),
    (re.compile(r"^\s*flow\s+mode\s+\d+\b", re.I),
     re.compile(r"^\s*flow\s+mode\s+([0-9]+)\s+(.*)$", re.I)),
    (re.compile(r"^\s*gemport\s+\d+\s+flow\b", re.I),
     re.compile(r"^\s*gemport\s+([0-9]+)\s+flow\s+([0-9]+)", re.I)),
    (re.compile(r"^\s*switchport-bind\s+\S+\s+iphost\b", re.I),
     re.compile(r"^\s*switchport-bind\s+(\S+)\s+iphost\s+([0-9]+)", re.I)),
    (re.compile(r"^\s*vlan-filter-mode\s+iphost\s+\d+\b", re.I),
     re.compile(r"^\s*vlan-filter-mode\s+iphost\s+([0-9]+)\s+(.*)$", re.I)),
    # ingress-type lan (aturan LAN indeks 998/999) adalah baris
    # security-mgmt yang utuh walau peta security di bawah hanya
    # memuat aturan WAN: pola persis pasangan ini menerimanya
    # supaya stanza sehat beraturan LAN tidak jatuh ke urutan
    # penuh hanya karena baris LAN-nya.
    (re.compile(r"^\s*security-mgmt\s+\d+\s+state\b", re.I),
     re.compile(r"^\s*security-mgmt\s+([0-9]+)\s+state\s+(enable|disable)"
                r"(?:\s+mode\s+(forward|discard))?"
                # Kata protocol menuntut batas token + token
                # protokol sesudahnya (putaran 322 D322-9):
                # "protocolx" dan baris terpotong berakhir di
                # "protocol" bukan aturan utuh.
                r"(?:\s+ingress-type\s+(?:wan|lan))?\s+protocol\s+\S+", re.I)),
    (re.compile(r"^\s*ip-host\s+\d", re.I),
     re.compile(r"^\s*ip-host\s+([0-9]+)\s+(.*)$", re.I)),
)

# Pasangan shaped stanza interface gpon-onu (putaran 236 D2):
# cermin _MNG_SHAPED_PAIRS untuk stanza iface. Peta iface
# dibangun findall pola persis, jadi baris berbentuk
# subperintahnya tetapi terpotong (token VLAN hilang, profil
# hilang) sebelumnya terbaca sebagai ketiadaan entri dan
# builder upsert melewatkan pencabutannya (mis. `no
# service-port 2` tidak terkirim selagi DB mengaku inactive).
# Pola persis memakai [ \t]+, bukan \s+: \s menyeberang baris
# sehingga baris terpotong menangkap token baris berikutnya
# sebagai nilai karangan (profil "tcont"/"gemport").
_IFACE_SHAPED_PAIRS = (
    (re.compile(r"^[ \t]*tcont[ \t]+\d+\b", re.I),
     re.compile(r"^[ \t]*tcont[ \t]+([0-9]+)[ \t]+profile[ \t]+(\S+)", re.I)),
    (re.compile(r"^[ \t]*gemport[ \t]+\d+[ \t]+tcont\b", re.I),
     re.compile(r"^[ \t]*gemport[ \t]+([0-9]+)[ \t]+tcont[ \t]+([0-9]+)[ \t]*$",
                re.I)),
    (re.compile(r"^[ \t]*gemport[ \t]+\d+[ \t]+traffic-limit[ \t]+"
                r"downstream\b", re.I),
     re.compile(r"^[ \t]*gemport[ \t]+([0-9]+)[ \t]+traffic-limit[ \t]+"
                r"downstream[ \t]+(\S+)", re.I)),
    (re.compile(r"^[ \t]*service-port[ \t]+\d+\b", re.I),
     re.compile(r"^[ \t]*service-port[ \t]+([0-9]+)[ \t]+vport[ \t]+([0-9]+)"
                r"[ \t]+user-vlan[ \t]+([0-9]+)[ \t]+vlan[ \t]+([0-9]+)", re.I)),
    (re.compile(r"^[ \t]+name\b", re.I), _ONU_CFG_NAME_RE),
    (re.compile(r"^[ \t]+description\b", re.I), _ONU_CFG_DESCR_RE),
)


def parse_onu_running_state(
        output: str,
        expected: tuple[int, int, int] | None = None,
) -> tuple[dict | None, dict | None]:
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

    Posisi stanza wajib cocok dengan `expected` (slot, port,
    onu_id) bila pemanggil memberikannya, dan kedua stanza wajib
    sepakat posisinya (putaran 104 D2): keluaran sesi bergeser
    yang mengembalikan stanza ONU lain sebagai satu-satunya
    stanza sebelumnya dibaca sebagai keadaan ONU target,
    sehingga upsert menyimpulkan sudah sesuai lalu mengaku
    sukses tanpa menerapkan apa pun. Stanza berposisi salah
    menjawab None untuk bagian itu.
    """
    iface: dict | None = None
    # Stanza yang sama dua kali dalam bacaan satu ONU adalah
    # keluaran ambigu: keadaan tidak terbaca (None) supaya builder
    # jatuh ke urutan penuh, bukan stanza pertama menang diam-diam.
    iface_matches = list(_ONU_IFACE_STANZA_RE.finditer(output))
    m = iface_matches[0] if len(iface_matches) == 1 else None
    iface_pos = _stanza_position(m) if m else None
    if m and expected is not None and iface_pos != expected:
        m = None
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
            # [ \t]+, bukan \s+: \s menyeberang baris sehingga
            # baris terpotong menangkap token baris berikutnya
            # sebagai nilai (putaran 236 D2). Akuntansi shaped
            # di bawah membuat baris berbentuk subperintah yang
            # gagal pola persisnya menjadi keadaan tidak
            # terbaca, bukan ketiadaan entri.
            tcont = _unique_or_none(
                (n, p) for i, p in re.findall(
                    r"^[ \t]*tcont[ \t]+(\d+)[ \t]+profile[ \t]+(\S+)",
                    body, re.M)
                if (n := _safe_int(i)) is not None)
            gemport_tcont = _unique_or_none(
                (n, t_n) for i, t in re.findall(
                    r"^[ \t]*gemport[ \t]+(\d+)[ \t]+tcont[ \t]+(\d+)[ \t]*$",
                    body, re.M)
                if (n := _safe_int(i)) is not None
                and (t_n := _safe_int(t)) is not None)
            gemport_downstream = _unique_or_none(
                (n, p) for i, p in re.findall(
                    r"^[ \t]*gemport[ \t]+(\d+)[ \t]+traffic-limit[ \t]+"
                    r"downstream[ \t]+(\S+)",
                    body, re.M)
                if (n := _safe_int(i)) is not None)
            # Domain entri service-port sama dengan builder dan
            # pembaca lain (putaran 651, cermin batas flow/
            # vlan-filter mng putaran 158): indeks dan vport
            # 1..512 (MAX_SERVICE_PORT_INDEX builder; vport
            # tabel MAC onu_report), user-vlan/vlan 1..4094.
            # Entri di luar domain adalah baris korup (keluaran
            # bergeser/wrap): meneruskannya membuat
            # attached_vlans_plan menolak peta perangkat sebagai
            # CommandValidationError permanen dan perbandingan
            # upsert memperlakukannya sebagai fakta, padahal
            # keadaan yang benar adalah tidak terbaca (None di
            # bawah) supaya pemanggil jatuh ke urutan penuh atau
            # gagal transient. Entri korup tidak cukup dilewati:
            # peta parsial mengaku lengkap dan pencabutannya
            # dilewatkan builder. Token yang tidak terparse sama
            # sekali (digit raksasa >10 digit) tetap dilewati
            # seperti semula (kontrak ketahanan parser putaran
            # 29): yang membuat tidak terbaca hanya nilai
            # terparse yang mustahil di domainnya.
            service_port_pairs = []
            service_port_unreadable = False
            for i, vp, uv, v in re.findall(
                    r"^[ \t]*service-port[ \t]+(\d+)[ \t]+vport[ \t]+(\d+)"
                    r"[ \t]+user-vlan[ \t]+(\d+)[ \t]+vlan[ \t]+(\d+)",
                    body, re.M):
                raw = (_safe_int(i), _safe_int(vp),
                       _safe_int(uv), _safe_int(v))
                if any(x is None for x in raw):
                    continue
                n = _bounded_int(raw[0], 1, 512)
                vp_n = _bounded_int(raw[1], 1, 512)
                uv_n = _bounded_int(raw[2], 1, 4094)
                v_n = _bounded_int(raw[3], 1, 4094)
                if n is None or vp_n is None or uv_n is None\
                        or v_n is None:
                    service_port_unreadable = True
                    continue
                service_port_pairs.append(
                    (n, {"vport": vp_n, "user_vlan": uv_n, "vlan": v_n}))
            service_port = None if service_port_unreadable else \
                _unique_or_none(service_port_pairs)
            iface_shaped_unresolved = any(
                onu_report.has_shaped_unresolved_line(body, shaped, strict)
                for shaped, strict in _IFACE_SHAPED_PAIRS)
            if len(names) > 1 or len(descrs) > 1 or tcont is None\
                    or gemport_tcont is None\
                    or gemport_downstream is None\
                    or service_port is None\
                    or iface_shaped_unresolved:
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
    mng_pos = _stanza_position(m) if m else None
    if m and expected is not None and mng_pos != expected:
        mng = None
        m = None
    elif m and iface_pos is not None and mng_pos != iface_pos:
        # Kedua stanza tidak sepakat posisi: keluaran bergeser,
        # tidak satu pun bisa dipercaya sebagai keadaan target.
        iface = None
        mng = None
        m = None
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
            # `state disable` terbaca discard (putaran 206 D3):
            # aturan mati adalah keadaan tertutup yang sama
            # dengan enable+discard untuk diff upsert, bukan
            # ketiadaan aturan. Enable forward yang bertabrakan
            # dengan disable pada indeks sama menjadi konflik
            # _unique_or_none -> keadaan mng tidak terbaca.
            security = _unique_or_none(
                (sec_no, (mode or "forward").lower()
                 if state.lower() == "enable" else "discard")
                for i, state, mode in re.findall(
                    r"security-mgmt\s+(\d+)\s+state\s+(enable|disable)"
                    r"(?:\s+mode\s+(forward|discard))?"
                    r"(?:\s+ingress-type\s+wan)?\s+protocol", body, re.I)
                if (sec_no := _safe_int(i)) is not None)
            # flow/vlan-filter bisa memuat beberapa entri pri/vlan
            # (flow 1 WAN + VLAN terpasang): simpan daftar, bukan satu
            # nilai yang tertimpa entri terakhir. Batas pri 0..7 dan
            # VLAN 1..4094 sama dengan definisi bersama
            # onu_report._pri_vlan_map (putaran 158 D1): entri di
            # luar batas adalah baris korup, dan meneruskannya
            # membuat builder upsert mengirim perintah hapus
            # berpri/VLAN mustahil ke perangkat. Entri korup
            # membuat keadaan mng tidak terbaca (None), pola
            # pppoe_unreadable di bawah; duplikat identik adalah
            # satu entri (perintah hapus tidak digandakan).
            flow_pri_vlan: dict[int, list[tuple[int, int]]] = {}
            flow_unreadable = False
            for i, p, v in re.findall(
                    r"^\s*flow\s+(\d+)\s+pri\s+(\d+)\s+vlan\s+(\d+)", body, re.M):
                flow_no, pri_no, vlan_no = _safe_int(i), _safe_int(p), _safe_int(v)
                if flow_no is None or pri_no is None or vlan_no is None\
                        or not 0 <= pri_no <= 7\
                        or not 1 <= vlan_no <= 4094:
                    flow_unreadable = True
                    continue
                entries = flow_pri_vlan.setdefault(flow_no, [])
                if (pri_no, vlan_no) not in entries:
                    entries.append((pri_no, vlan_no))
            vlan_filter: dict[int, list[tuple[int, int]]] = {}
            for i, p, v in re.findall(
                    r"^\s*vlan-filter\s+iphost\s+(\d+)\s+pri\s+(\d+)\s+vlan\s+(\d+)",
                    body, re.M):
                host_no, pri_no, vlan_no = _safe_int(i), _safe_int(p), _safe_int(v)
                if host_no is None or pri_no is None or vlan_no is None\
                        or not 0 <= pri_no <= 7\
                        or not 1 <= vlan_no <= 4094:
                    flow_unreadable = True
                    continue
                entries = vlan_filter.setdefault(host_no, [])
                if (pri_no, vlan_no) not in entries:
                    entries.append((pri_no, vlan_no))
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
            # Pemisah [ \t], bukan \s: \s menyeberang baris, jadi
            # baris pppoe yang berakhir pada kata password (nilai
            # terpotong/wrap) menangkap token pertama baris stanza
            # berikutnya sebagai kata sandi karangan ("flow") dan
            # builder membongkar PPPoE yang sebenarnya sehat.
            # Kata kunci menggantung dan token raksasa membuat
            # keadaan mng tidak terbaca, pola parse_pppoe
            # onu_report (putaran 122).
            pppoe_pairs = []
            pppoe_unreadable = False
            for line in body.splitlines():
                if not re.match(r"\s*pppoe\s+\d+\b", line, re.I):
                    continue
                pm = re.match(
                    r"\s*pppoe[ \t]+(\d+)[ \t]+nat[ \t]+(\w+)"
                    r"[ \t]+user[ \t]+(\S+)"
                    r"(?:[ \t]+password[ \t]+(\S+))?[ \t]*$",
                    line, re.I)
                if pm is None:
                    # Baris berbentuk pppoe yang tidak terparse
                    # utuh adalah entri PPPoE tidak terbaca,
                    # bukan ketiadaan PPPoE (putaran 230 D1,
                    # pola parse_pppoe onu_report): baris
                    # terpotong tanpa kata user/password
                    # sebelumnya terbaca pppoe kosong, dan
                    # builder upsert mengirim perintah pppoe
                    # baru di atas entri lama yang belum
                    # terhapus.
                    pppoe_unreadable = True
                    continue
                p_no = _safe_int(pm.group(1))
                if p_no is None or len(pm.group(3)) > 100\
                        or (pm.group(4) is not None
                            and len(pm.group(4)) > 128):
                    pppoe_unreadable = True
                    continue
                pppoe_pairs.append((p_no, {
                    "nat": pm.group(2).lower() == "enable",
                    "user": pm.group(3),
                    "password": pm.group(4) or ""}))
            pppoe = None if pppoe_unreadable else _unique_or_none(pppoe_pairs)
            # Baris berbentuk subperintah mng yang gagal pola
            # persisnya (terpotong di akhir stanza, token hilang)
            # adalah entri tidak terbaca, bukan ketiadaan entri
            # (putaran 233 D2, pola pppoe_unreadable di atas dan
            # akuntansi shaped onu_report): peta di atas dibangun
            # findall pola persis, jadi baris rusak dilewati
            # diam-diam dan builder upsert membaca ketiadaannya
            # sebagai "sudah tidak ada" — pencabutan entri lama
            # (no flow/no ip-host/no vlan-filter) tidak terkirim
            # dan perangkat mempertahankan konfigurasi lama
            # selagi DB mengaku sudah diganti/dicabut.
            if any(
                onu_report.has_shaped_unresolved_line(body, shaped, strict)
                for shaped, strict in _MNG_SHAPED_PAIRS
            ):
                flow_unreadable = True
            if ip_host is None or security is None\
                    or flow_switch is None or flow_mode is None\
                    or gemport_flow is None\
                    or switchport_bind_iphost is None\
                    or vlan_filter_mode is None or pppoe is None\
                    or flow_unreadable:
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
        # `state disable` adalah bukti positif aturan mati =
        # akses tertutup (putaran 206 D3): bentuk lama hanya
        # mengenal `state enable`, sehingga aturan yang dimatikan
        # (SmartOLT/manual) terbaca tidak diketahui dan kolom DB
        # basi True tidak pernah dikoreksi sinkron. Disable yang
        # bertabrakan dengan enable forward adalah ambigu yang
        # sama: himpunan nilainya {True, False} dan posisi tidak
        # terbaca.
        values = {
            m.group(1).lower() == "enable"
            and (m.group(2) or "forward").lower() == "forward"
            for m in re.finditer(
                r"security-mgmt\s+1\s+state\s+(enable|disable)"
                r"(?:\s+mode\s+(forward|discard))?"
                # Batas token + token protokol wajib (putaran
                # 322 D322-9, pasangan pola shaped di atas).
                r"(?:\s+ingress-type\s+wan)?\s+protocol\s+\S+", body, re.I)
        }
        if len(values) == 1:
            rows[(slot, port, onu_id)] = values.pop()
    return rows


def _parse_vlan_summary(output: str) -> list[int]:
    """`show vlan summary`: "All created vlan num: 6" lalu baris id "1,15,19,68,100,3045".
    Rentang "10-12" juga diterima (format ZXROS yang sama saat id berurutan).

    Hitungan yang dinyatakan device adalah bukti kelengkapan
    daftarnya: daftar terpotong yang diterima sebagai utuh
    membuat master VLAN yang hilang tidak dibuat tanpa tanda
    apa pun. Hitungan tidak sama dengan jumlah ID terurai
    berarti daftar tidak terbaca utuh — jawab kosong jujur
    (sinkron hanya menambah master, jadi kosong berarti tidak
    ada master dibuat siklus ini), bukan daftar parsial yang
    mengaku lengkap (putaran 179 D12)."""
    # Semua baris hitungan dinilai (putaran 221 D4): hitungan
    # kedua yang berbeda membatalkan daftar, bukan kalah oleh
    # kemunculan pertama yang kebetulan cocok dengan daftar
    # terurai. Hitungan ganda yang sama tetap satu bukti.
    declared_values = set()
    for m in re.finditer(r"All created vlan num:\s*(\S+)",
                         output or "", re.I):
        token = m.group(1)
        value = _safe_int(token)
        if value is None or not re.fullmatch(r"[0-9]+", token):
            # Baris hitungan hadir tetapi tokennya bukan angka
            # ASCII sah (digit Unicode, raksasa): bukti
            # kelengkapan tidak terbaca, bukan ketiadaan bukti
            # yang membiarkan daftar parsial mengaku lengkap
            # (putaran 305 D6).
            return []
        declared_values.add(value)
    if len(declared_values) > 1:
        return []
    declared = declared_values.pop() if declared_values else None
    vlans: set[int] = set()
    corrupt = False
    for line in output.splitlines():
        line = line.strip()
        if not line or ":" in line or line.startswith("%") or line.endswith("#"):
            continue
        if not re.fullmatch(r"[0-9,\s-]+", line):
            if any(ch.isdigit() for ch in line) \
                    and ("," in line or "-" in line):
                # Baris berbentuk daftar (digit + separator)
                # tetapi gagal pola daftar: baris itu klaim
                # daftar yang rusak, bukan sampah asing.
                # Melewatinya membuat baris sah sebelumnya
                # mengaku daftar utuh (putaran 305 D6).
                corrupt = True
            continue
        for token in line.replace(" ", "").split(","):
            if not token:
                continue
            if "-" in token:
                parts = token.split("-")
                if len(parts) != 2:
                    # Rentang berbentuk "2-3-4": partition lama
                    # menghasilkan hi "3-4" yang tidak terparse
                    # lalu token gugur diam-diam (305 D6).
                    corrupt = True
                    continue
                lo, hi = parts
                lo_v, hi_v = _safe_int(lo), _safe_int(hi)
                # Rentang di luar 1..4094 atau terbalik adalah token
                # korup, bukan rentang yang boleh di-clamp: clamp
                # mengarang VLAN yang tidak dinyatakan perangkat
                # ("1-99999999" menjadi 1..4094 seluruhnya) dan
                # adopsi membuatkan baris master untuk tiap vid
                # karangan itu. Token terparse tetapi mustahil
                # menandai daftar tidak utuh (289 D6): melewatinya
                # diam-diam membuat daftar parsial mengaku lengkap
                # persis pada keluaran tanpa baris hitungan yang
                # tidak punya bukti kelengkapan lain. Token yang
                # tidak terparse sama sekali (digit raksasa di luar
                # batas int) bukan vid perangkat yang korup,
                # melainkan sampah yang dilewati seperti semula
                # (kontrak ketahanan parser putaran 11). Rentang
                # sah tetap terbatas 4094 anggota, jadi set
                # raksasa tidak mungkin.
                if lo_v is not None and hi_v is not None:
                    if 1 <= lo_v <= hi_v <= 4094:
                        vlans.update(range(lo_v, hi_v + 1))
                    else:
                        corrupt = True
                elif not lo or not hi:
                    # Rentang berujung kosong ("-5", "5-", "-"):
                    # token berbentuk rentang yang rusak, bukan
                    # sampah digit raksasa yang dilewati di atas.
                    corrupt = True
            else:
                value = _safe_int(token)
                if value is not None:
                    if 1 <= value <= 4094:
                        vlans.add(value)
                    else:
                        corrupt = True
    if corrupt:
        return []
    parsed = sorted(vlans)
    if declared is not None and declared != len(parsed):
        return []
    return parsed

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
    m = re.fullmatch(r"gpon-onu_(\d+)/(\d+)/(\d+):(\d+)", (iface or "").strip())
    if m is None:
        raise ValueError(f"Unknown ONU interface name: {short_repr(iface)}")
    key = _position_key(m.group(2), m.group(3), m.group(4), rack=m.group(1))
    if key is None:
        raise ValueError(f"Unknown ONU interface name: {short_repr(iface)}")
    return key

def _kbps_after(parts: list[str], keyword: str) -> int | None:
    # "... maximum 100000" / "... pir 100000"; absent or non-numeric -> unknown, not 0.
    # Kata kunci dicari sesudah token "profile <jenis> <nama>" (indeks 3):
    # profil bernama persis "maximum"/"pir" tidak boleh membayangi kata
    # kunci sungguhan di belakangnya. Daftar token pendek (panggilan
    # langsung tanpa awalan profil) dicari utuh.
    rest = parts[3:] if len(parts) > 3 and parts[0] == "profile" else parts
    # Semua kemunculan kata kunci dinilai (putaran 221 D1): kata
    # kunci ganda dengan nilai berbeda adalah klaim bertentangan
    # dan kemunculan tanpa nilai sah adalah klaim rusak;
    # keduanya tidak terbaca, bukan memilih kemunculan pertama.
    values: set[int | None] = set()
    for idx, token in enumerate(rest):
        if token != keyword:
            continue
        if idx + 1 >= len(rest):
            return None
        # Di bawah 64 kbps bukan profil sah (skema API minimum
        # 64): nilai 0 dari baris perangkat berarti tidak
        # terbaca, bukan kecepatan 0.
        values.add(_bounded_int(_safe_int(rest[idx + 1]), 64,
                                MAX_PROFILE_KBPS))
    if len(values) != 1:
        return None
    return values.pop()


def _dedupe_profiles(profiles: list[TrafficProfile]) -> list[TrafficProfile]:
    """Profil (nama, arah) duplikat: identik = satu, kbps bertentangan
    = kbps tidak terbaca (None).

    Blok profil yang sama bisa muncul dua kali pada keluaran
    device yang aneh, dan katalog SNMP bisa memuat dua id profil
    bernama sama. Tanpa penjaga ini konsumen memilih diam-diam
    (merge_profiles mengambil yang pertama, peta kbps adopsi
    mengambil yang terakhir) dan master profil bisa dibuat dengan
    speed karangan dari salah satu klaim. kbps None adalah
    keadaan tidak terbaca yang sudah dikenal konsumen: master
    tidak dibuat dan tautan lama dipertahankan."""
    by_key: dict[tuple[str, str], TrafficProfile] = {}
    conflicted: set[tuple[str, str]] = set()
    for profile in profiles:
        # Identitas nama tidak peka huruf (putaran 433 D):
        # indeks unik master lower(name), merge_profiles
        # membandingkan lower(), peta profil device
        # onu_service memakai upper(). Kunci apa adanya
        # meloloskan "PAKET20_UP" dan "paket20_up" sebagai
        # dua profil dan konsumen memilih kbps salah satu
        # diam-diam (yang pertama di merge, yang terakhir
        # di peta upper()).
        key = (profile.name.upper(), profile.direction)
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


def _profiles_or_honest_error(command: str, output: str,
                              profiles: list[TrafficProfile],
                              *, gpon: bool) -> list[TrafficProfile]:
    """Daftar kosong hanya sah bila keluaran memang tidak memuat
    profil (putaran 104 D11, pola list_unconfigured): keluaran
    berpenanda profil tetapi nol terparse berarti format firmware
    bergeser, dan menjawab [] sukses membuat sinkron profil
    mengaku device tidak punya profil."""
    lines = (output or "").splitlines()
    if gpon and profiles:
        # Kelengkapan daftar GPON dinilai dari headernya (pola
        # hitungan _parse_vlan_summary, putaran 179 D12): tiap
        # header bernama sah wajib menghasilkan tepat satu profil
        # terparse. Header sah yang barisnya tidak terparse
        # (kolom bergeser/bertambah) membuat daftar parsial yang
        # mengaku lengkap: sinkron profil melaporkan sukses
        # tanpa master profil yang hilang itu, dan verifikasi
        # push "already exist" gagal permanen padahal profilnya
        # ada di perangkat (putaran 203 D3). Header bernama tidak
        # sah tidak dihitung: parser memang melewatinya jujur.
        valid_headers = 0
        for line in lines:
            hm = _GPON_PROFILE_NAME_RE.match(line.strip())
            if hm is None:
                continue
            try:
                za.validate_profile_name(hm.group(1))
            except CommandValidationError:
                continue
            valid_headers += 1
        if valid_headers != len(profiles):
            raise DriverError(
                f"{command} contains {valid_headers} profiles but "
                f"only {len(profiles)} parsed; the list could not be "
                "read completely; the device format appears to have changed")
        return profiles
    if profiles:
        # Akuntansi yang sama untuk jalur fallback running-config
        # (putaran 260, cermin 203 D3): baris kandidat berpenanda
        # profile tcont/traffic yang namanya sah wajib terparse
        # tepat satu profil, dan baris berpenanda tanpa token
        # nama adalah entri rusak yang tidak terbaca. Tanpa ini
        # daftar parsial mengaku lengkap dan sinkron profil
        # sukses tanpa master profil yang hilang. Nama tidak
        # sah tetap dilewati jujur seperti header GPON: profil
        # semacam itu tidak bisa disimpan/dikirim balik CLI.
        candidates = 0
        for line in lines:
            parts = line.split()
            if len(parts) < 2 or parts[0] != "profile" \
                    or parts[1] not in ("tcont", "traffic"):
                continue
            if len(parts) < 3:
                candidates += 1
                continue
            try:
                za.validate_profile_name(parts[2])
            except CommandValidationError:
                continue
            candidates += 1
        if candidates != len(profiles):
            raise DriverError(
                f"{command} contains {candidates} profiles but "
                f"only {len(profiles)} parsed; the list could not be "
                "read completely; the device format appears to have changed")
        return profiles
    if gpon:
        # Header telanjang "Profile name :" (wrap tepat sesudah
        # titik dua) adalah entri profil yang tidak terbaca,
        # bukan ketiadaan profil: regex nama menuntut token
        # nama sehingga bentuk telanjang lolos penanda lama dan
        # daftar kosong mengaku device tanpa profil (269 D6,
        # cermin akuntansi kandidat jalur terisi di atas).
        marked = any(_GPON_PROFILE_NAME_RE.match(line.strip())
                     or line.strip().lower().startswith("profile name")
                     for line in lines)
    else:
        # Baris telanjang "profile tcont"/"profile traffic"
        # tanpa token nama (wrap sesudah kata kedua) sama
        # tidak terbacanya: penanda lama menuntut spasi sesudah
        # kata kedua sehingga bentuk telanjang menjawab []
        # sukses (269 D6).
        marked = any(
            len(parts := line.split()) >= 2
            and parts[0] == "profile"
            and parts[1] in ("tcont", "traffic")
            for line in lines)
    if marked:
        raise DriverError(
            f"{command} contains profiles that could not be parsed; "
            "the device format appears to have changed")
    return profiles


def _parse_gpon_tcont_profiles(output: str) -> list[TrafficProfile]:
    """Blok `show gpon profile tcont`:

        Profile name :SMARTOLT-40M-UP
         Type           FBW(kbps)   ABW(kbps)   MBW(kbps)   ...
          5             64          64          40000       ...

    kbps = MBW (maximum) bila terisi, selain itu ABW lalu FBW:
    type 1 hanya FBW, type 5 maximum adalah batas yang dirasakan
    pelanggan, sama dengan `maximum` di baris konfigurasi lama.
    """
    # Baris data dikumpulkan per header (putaran 221 D1): baris
    # kedua di bawah header yang sama adalah klaim tambahan,
    # bukan sampah yang dibuang diam-diam. kbps semua baris sama
    # = nilai itu; berbeda (termasuk satu baris tidak terbaca)
    # = None jujur. Satu profil per header tetap dihasilkan
    # supaya hitungan header _profiles_or_honest_error cocok;
    # header bernama sama yang berulang (echo blok utuh) tetap
    # profil terpisah dan diselesaikan _dedupe_profiles.
    profiles: list[TrafficProfile] = []
    name: str | None = None
    rows: list[int | None] = []

    def _flush() -> None:
        if name is not None and rows:
            kbps = rows[0] if len(set(rows)) == 1 else None
            profiles.append(TrafficProfile(name, "upload", kbps))

    for line in output.splitlines():
        m = _GPON_PROFILE_NAME_RE.match(line.strip())
        if m:
            _flush()
            rows = []
            try:
                name = za.validate_profile_name(m.group(1))
            except CommandValidationError:
                name = None
            continue
        row = _GPON_TCONT_ROW_RE.match(line)
        if row and name is not None:
            # Token Type dinilai (putaran 322 D322-5): T-CONT
            # sah hanya 1..5, jadi baris ber-Type 99 adalah
            # baris bergeser/rusak dan kbps-nya tidak terbaca,
            # bukan nilai MBW karangan. Pola baris tidak
            # terbaca 317 D3 di bawah.
            if _bounded_int(_safe_int(row.group(1)), 1, 5) is None:
                rows.append(None)
                continue
            # _safe_int, bukan int() polos: token digit ribuan dari
            # keluaran rusak melewati batas konversi int Python dan
            # menggagalkan sinkron profil setiap siklus.
            fbw, abw, mbw = (_safe_int(row.group(2)), _safe_int(row.group(3)),
                             _safe_int(row.group(4)))
            # Token kandidat pertama yang hadir tetapi tidak
            # terbaca (None dari _safe_int: digit raksasa/
            # Unicode) membuat baris tidak terbaca, bukan
            # jatuh ke kandidat berikutnya (putaran 317 D3):
            # MBW rusak yang diganti ABW mengarang kbps
            # maksimum pelanggan dari kolom assured. Token 0
            # berarti tidak berlaku dan lanjut ke kandidat
            # berikutnya seperti semula; token positif
            # pertama menang.
            picked = None
            for candidate in (mbw, abw, fbw):
                if candidate is None or candidate < 0:
                    picked = None
                    break
                if candidate > 0:
                    picked = candidate
                    break
            rows.append(_bounded_int(picked, 64, MAX_PROFILE_KBPS))
    _flush()
    return profiles


def _parse_gpon_traffic_profiles(output: str) -> list[TrafficProfile]:
    """Blok `show gpon profile traffic`: SIR/PIR per profil.

    kbps = PIR, sama dengan `pir` di baris konfigurasi lama.
    """
    # Pengumpulan per header yang sama dengan tcont (221 D1):
    # baris PIR kedua yang berbeda membuat kbps None jujur.
    profiles: list[TrafficProfile] = []
    name: str | None = None
    rows: list[int | None] = []

    def _flush() -> None:
        if name is not None and rows:
            kbps = rows[0] if len(set(rows)) == 1 else None
            profiles.append(TrafficProfile(name, "download", kbps))

    for line in output.splitlines():
        m = _GPON_PROFILE_NAME_RE.match(line.strip())
        if m:
            _flush()
            rows = []
            try:
                name = za.validate_profile_name(m.group(1))
            except CommandValidationError:
                name = None
            continue
        row = _GPON_TRAFFIC_ROW_RE.match(line)
        if row and name is not None:
            # Token SIR dinilai (putaran 322 D322-5): SIR yang
            # tidak terparse atau melebihi PIR mustahil secara
            # definisi (baris bergeser), jadi kbps baris ini
            # tidak terbaca, bukan PIR karangan.
            sir = _safe_int(row.group(1))
            pir = _safe_int(row.group(2))
            if sir is None or pir is None or sir > pir:
                rows.append(None)
            else:
                rows.append(_bounded_int(pir, 64, MAX_PROFILE_KBPS))
    _flush()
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
    # float() polos menerima digit Unicode dan garis bawah
    # ("٥٠" menjadi 50.0, "1_0" menjadi 10.0): token rusak
    # perangkat terbaca sebagai pengukuran sah, melanggar
    # disiplin token ASCII _snmp_int/_safe_int (putaran 305
    # D5). Bentuk sah hanya desimal ASCII polos.
    text = token.rstrip("%")
    if not re.fullmatch(r"[-+]?[0-9]+(?:\.[0-9]+)?", text):
        return None
    value = float(text)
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
        # Rack/shelf selain 1: baris kartu perangkat lain/
        # bergeser, bukan kartu chassis ini (rack putaran 179
        # D2; shelf putaran 200 D3). Sasis C300/C320 satu shelf
        # dan semua nama interface berbentuk 1/<slot>/<port>,
        # jadi baris shelf lain tidak pernah kartu sasis ini.
        if _safe_int(rack) != 1 or _safe_int(shelf) != 1 or slot_i is None:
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
        real_type = _bounded_text(mid[1], 32) if port_idx == 2 else None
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
        # Sentinel versi kartu (N/A, --, unknown) adalah laporan
        # "tidak ada", bukan versi: helper yang sama dengan jalur
        # ONU menolaknya (289 D4, sisa kelas 287 D5).
        hardware_version = _hardware_text(versions[0]) if len(versions) == 2 else None
        software_version = _version_text(versions[1]) if len(versions) == 2 else None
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


def _card_rows_unresolved(output: str, parsed_slots: set[int],
                          max_slot: int = MAX_SLOT) -> bool:
    """Ada baris berbentuk baris kartu yang tidak ter-resolve parser?

    Baris berbentuk kartu = cocok _CARD_ROW_RE dengan rack/shelf 1
    dan slot sah (0..max_slot, pola gerbang _parse_cards). Slot
    baris semacam itu yang tidak ada di hasil parse berarti baris
    rusak (token bergeser, jumlah port mustahil) atau slot
    berkonflik yang dikeluarkan parser: daftar kartu terparse
    tidak terbukti lengkap (putaran 209 D2). Baris rack/shelf
    lain dan slot mustahil adalah sampah keluaran, bukan kartu
    sasis ini, dan tidak menggagalkan kelengkapan."""
    for line in output.splitlines():
        m = _CARD_ROW_RE.match(line)
        if not m:
            continue
        rack, shelf, slot, _rest = m.groups()
        slot_i = _safe_int(slot)
        if _safe_int(rack) != 1 or _safe_int(shelf) != 1\
                or slot_i is None or not (0 <= slot_i <= max_slot):
            continue
        if slot_i not in parsed_slots:
            return True
    return False

_PROCESSOR_ROW_RE = re.compile(
    # Jangkar akhir baris (putaran 322 D322-7): tanpa jangkar
    # token persen rusak "50%9" dan sisa token sesudah persen
    # terakhir terbaca pengukuran sah. Spasi tepi ditoleransi,
    # pola _CARD_ROW_RE.
    r"^\s*([0-9]+)\s+([0-9]+)\s+([0-9]+)\s+([0-9]+)%\s+([0-9]+)%\s+([0-9]+)%\s+([0-9]+)\s+([0-9]+)%\s*$"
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
        # Shelf selain 1 juga bukan beban slot sasis ini
        # (putaran 200 D3, pasangan penjaga rack di atas).
        if _safe_int(m.group(1)) != 1 or _safe_int(m.group(2)) != 1\
                or slot is None or not 0 <= slot <= max_slot:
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
    # VerType dibandingkan tanpa peka huruf: firmware yang
    # menulis "mvr" kecil tetap baris firmware utama, dan
    # melewatkannya membuat fallback generik di bawah memilih
    # echo perintah sebagai versi (putaran 236 D1). VerTag
    # berbentuk tanggal berarti kolom bergeser (VerTag kosong,
    # BuildTime masuk posisinya): baris itu tidak terbaca,
    # bukan versi "2017-01-17".
    mvr_rows = [parts for line in output.splitlines()
                if len(parts := line.split()) >= 4
                and parts[2].upper() == "MVR"]
    if any(re.fullmatch(r"\d{4}-\d{2}-\d{2}", p[3]) for p in mvr_rows):
        return None
    mvr_tags = {p[3] for p in mvr_rows if _is_version_claim(p[3])}
    if len(mvr_tags) == 1:
        # Versi melebihi lebar kolom tidak terbaca, bukan
        # fragmen 100 karakter yang mengaku versi utuh
        # (putaran 179 D16).
        return _bounded_text(next(iter(mvr_tags)), 100)
    if len(mvr_tags) > 1:
        return None
    candidates = set()
    for line in output.splitlines():
        stripped = line.strip()
        if not stripped or "#" in stripped:  # "#" = prompt CLI, bukan baris data
            continue
        lowered = stripped.lower()
        # Echo perintah telanjang ("show version-running" tanpa
        # prompt, bentuk fixture nyata) bukan baris data: tanpa
        # lewatan ini jawaban kosong terbaca sebagai versi
        # "show version-running" dan menimpa versi sah di DB
        # (putaran 236 D1).
        if lowered.split(None, 1)[0] == "show":
            continue
        if "version" in lowered or stripped.startswith("ZXA10"):
            value = stripped.split(":", 1)[1].strip() if ":" in stripped else stripped
            if stripped.startswith("ZXA10") and ":" not in stripped \
                    and not any(re.match(r"(?i)v?\d+\.\d+", tok)
                                for tok in stripped.split()[2:]):
                # Banner produk "ZXA10 C320" bukan versi: digit
                # model menyamar sebagai digit versi di
                # _is_version_claim dan banner menimpa
                # software_version DB (putaran 322 D322-8).
                # Cabang ZXA10 tanpa label menuntut token versi
                # (V2.1.0/5.10.50.30) sesudah token model.
                continue
            # Versi perangkat selalu memuat digit (V2.1.0,
            # 5.10.50.30): kalimat sentinel bukan versi dan
            # tidak boleh tersimpan sebagai software_version
            # (287 D5), termasuk frasa sentinel berdigit di
            # ekornya seperti "not available (error 404)"
            # (289 D4) — satu definisi _is_version_claim.
            if value and _is_version_claim(value):
                candidates.add(value)
    return _bounded_text(next(iter(candidates)), 100)\
        if len(candidates) == 1 else None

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

_NUMBER_PREFIX_RE = re.compile(r"^\s*([-+]?[0-9]+(?:\.[0-9]+)?)")


def _first_token(value: str) -> str:
    # Angka di awal nilai, satuan boleh menempel ("-22.11dBm", "1832m")
    # atau terpisah ("-22.11 dBm", "-22.106(dbm)"). Nilai aneh seperti
    # "(dbm)" saja menghasilkan "" (bukan IndexError), dan angka yang
    # muncul sesudah teks lain tidak ditebak sebagai nilai field ini.
    # Token harus utuh (putaran 179 D6): sisa sesudah angka hanya
    # satuan atau spasi; "2.5e1" dan "-22.11.99" adalah token
    # rusak, bukan 2.5 dan -22.11. Satuan dibatasi himpunan
    # nyata pemanggil fungsi ini (dbm/db, m/km, c, v; putaran
    # 333 D1): akhiran huruf apa pun sebelumnya menerima token
    # rusak "45abc" sebagai suhu 45 dan "1.83mkm" sebagai
    # jarak 1830 m.
    m = _NUMBER_PREFIX_RE.match(value or "")
    if not m:
        return ""
    rest = (value or "")[m.end():].strip()
    if rest and not re.fullmatch(
            r"\(?(?:dbm|db|km|m|c|v)\)?|°[cf]", rest, re.I):
        return ""
    return m.group(1)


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
    # Nilai negatif raksasa sama berbahayanya (int(-inf)).
    if abs(number) > MAX_DISTANCE_M:
        return None
    # Bulatkan, jangan potong: 1.83 km dalam float adalah
    # 1829.999... sehingga int() menjawab 1829 m untuk jarak
    # yang perangkat laporkan 1830 m (269 D15).
    meters = round(number * 1000) if "km" in value.lower() else round(number)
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
    # Jam >= 24 bersama komponen hari adalah durasi rusak
    # ("1 day 99:00:00" bukan 5 hari lebih); tanpa hari, jam
    # besar adalah total jam yang sah (putaran 179 D17).
    if mnt >= 60 or s >= 60 or days > 36_500 or (days and h >= 24):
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
    # lintas label). Label utama yang KONFLIK bukan label absen
    # (putaran 197 D4): jatuh ke label cadangan menyembunyikan
    # konflik itu dan fase terbaca dari blok keluaran yang sama
    # rusaknya, padahal _kv_map jalur laporan menjawab label
    # konflik sebagai tidak terbaca. Cadangan hanya untuk label
    # berprioritas lebih tinggi yang tidak pernah muncul.
    phase_by_label: dict[str, str] = {}
    phase_conflicted: set[str] = set()
    phase_seen: set[str] = set()
    for line in output.splitlines():
        pair = _kv(line)
        if pair is None:
            continue
        label, value = pair
        if any(word in label for word in ("threshold", "alarm", "limit")):
            continue  # baris ambang bukan nilai ukur
        if label in ("phase state", "onu state", "run state"):
            phase_seen.add(label)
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
        elif "olt tx" in label:
            # Daya kirim OLT bukan Tx ONU (pasangan penjaga "olt rx"
            # di atas dan aturan parse_attenuation): tanpa cabang
            # ini label "OLT Tx optical power" memuat "tx optical
            # power" dan tercatat sebagai Tx ONU, atau mengkonflikkan
            # Tx ONU asli menjadi tidak terbaca (putaran 170).
            continue
        elif "tx optical power" in label or label == "onu tx power":
            offer("tx_power_dbm", _tx_dbm(value))
        elif "temperature" in label:
            # 0.00 C adalah sentinel belum terukur yang sama
            # dengan tegangan 0.00 di bawah (putaran 236 D5):
            # modul ONU yang bekerja tidak pernah tepat
            # 0 C, dan menerimanya menimpa suhu sah tersimpan.
            temperature = _bounded_float(
                _dbm(value), MIN_TEMPERATURE_C, MAX_TEMPERATURE_C)
            offer("temperature_c", temperature if temperature else None)
        elif "voltage" in label:
            # 0.00 V adalah sentinel belum terukur seperti Rx
            # 0.00 dan jarak 0 (putaran 233 D4): ONU yang bekerja
            # tidak pernah bersuplai 0 V, dan menerimanya menimpa
            # bacaan sah tersimpan dengan pengukuran karangan.
            voltage = _bounded_float(_dbm(value), 0.0, MAX_VOLTAGE_V)
            offer("voltage_v", voltage if voltage else None)
        elif label in ("onu distance", "distance", "fiber length"):
            offer("distance_m", _meters(value))
        elif "hardware version" in label:
            offer("hardware_version", _hardware_text(value))
        elif "software version" in label:
            offer("software_version", _version_text(value))
    for label in ("phase state", "onu state", "run state"):
        if label in phase_seen:
            if label in phase_by_label:
                detail.phase_state = phase_by_label[label]
            break
    for field, value in seen.items():
        setattr(detail, field, value)
    # Serial posisi dari definisi bersama onu_report (putaran 104
    # D1): layanan memverifikasinya terhadap baris DB sebelum
    # menulis hasil baca ini ke baris tersebut.
    detail.serial_number = onu_report.parse_detail_serial(output)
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
        # Perbandingan konflik pada nilai utuh: memotong ke 50
        # sebelum membandingkan membuat dua versi yang berbeda
        # sesudah karakter 50 terbaca sama (putaran 179 D16).
        # Nilai melebihi lebar kolom menjadi tidak terbaca di
        # hasil akhir lewat _bounded_text, bukan fragmen.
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
        # Nilai sentinel versi (N/A dkk.) bukan klaim versi:
        # dilewati sebelum offer supaya tidak mengkonflikkan
        # nilai sah dari label lain dan tidak tersimpan
        # sebagai versi (putaran 287 D5).
        if "standby" in label and "version" in label:
            if _is_version_claim(value):
                offer("standby", value)
        elif ("active" in label or "running" in label) and "version" in label:
            if _is_version_claim(value):
                offer("active_specific", value)
        elif label in ("software version", "sw version", "version"):
            if _is_version_claim(value):
                offer("active_generic", value)
        elif "hardware version" in label or label == "hw version":
            if _hardware_text(value) is not None:
                offer("hardware_label", value)
        elif label == "model":
            if _hardware_text(value) is not None:
                offer("model", value)
    # Kelompok spesifik yang konflik bukan kelompok absen
    # (putaran 197 D4, pasangan fase di _parse_onu_detail_info):
    # jatuh ke label generik/model menyembunyikan konflik dua
    # nilai aktif/hardware dari keluaran yang sama rusaknya.
    # Cadangan generik/model hanya bila kelompok spesifiknya
    # tidak pernah muncul; parameter dari detail-info (sumber
    # lain yang sudah ter-resolve) tetap menang seperti semula.
    active = buckets.get("active_specific") or (
        None if "active_specific" in conflicted
        else buckets.get("active_generic")) or software
    resolved_hardware = hardware or buckets.get("hardware_label") or (
        None if "hardware_label" in conflicted
        else buckets.get("model"))
    return (_bounded_text(active, 50), _bounded_text(buckets.get("standby"), 50),
            _bounded_text(resolved_hardware, 50))


_INTERFACE_STANZA_RE = re.compile(
    r"^interface\s+(x?gei[_-][0-9]+/[0-9]+/[0-9]+|smartgroup[0-9]+)\s*$",
    re.M | re.I)
_SMARTGROUP_MEMBER_RE = re.compile(
    r"^smartgroup\s+([0-9]+)\s+mode\s+(active|passive|on)$", re.I)
_SMARTGROUP_MODE_RE = re.compile(r"^smartgroup\s+mode\s+(\S+)$", re.I)
_SMARTGROUP_LB_RE = re.compile(r"^smartgroup\s+load-balance\s+(\S+)$", re.I)


def _vlan_ids_of(text: str | None) -> list[int]:
    """Daftar VLAN hasil parse stanza ("1,15,100") ke id utuh."""
    if not text:
        return []
    out = []
    for token in text.split(","):
        value = _bounded_int(_safe_int(token.strip()), 1, 4094)
        if value is not None:
            out.append(value)
    return out


def invert_uplink_stanzas(
        stanzas: dict[str, dict]) -> tuple[dict[int, dict[str, str]], list[str]] | None:
    """Balik stanza per port menjadi keanggotaan per VLAN.

    Hasil: (vlan_id -> {nama port fisik: "tagged"|"untagged"},
    nama port fisik terbaca). Port anggota smartgroup membawa
    daftar VLAN grupnya (stanza anggota tidak punya baris
    switchport sendiri di device nyata), jadi daftar grup
    digabung ke anggotanya; baris smartgroup sendiri tidak
    menjadi kunci port (nama smartgroup bukan port fisik yang
    bisa diatur set_vlan_ports). Mengembalikan None bila ada
    stanza fisik yang daftar VLAN-nya tidak utuh
    (vlan_unknown): inversi sebagian akan mengklaim port tidak
    membawa VLAN yang sebenarnya belum terbaca.
    """
    physical = {name: s for name, s in stanzas.items()
                if UPLINK_PORT_RE.match(name)}
    if not physical:
        return None
    if any(s.get("vlan_unknown") for s in physical.values()):
        return None
    groups = {name: s for name, s in stanzas.items()
              if name.startswith("smartgroup")}
    if any(s.get("vlan_unknown") for s in groups.values()):
        return None
    # Anggota LACP yang stanza smartgroup-nya absen (putaran
    # 236 D3): daftar VLAN grupnya belum terbaca, jadi inversi
    # tidak boleh mengklaim anggota itu tidak membawa VLAN
    # grupnya. Sama seperti vlan_unknown: jawab None supaya
    # sinkron keanggotaan tidak mengosongkan apa pun.
    if any(s.get("lacp_group") is not None
           and f"smartgroup{s.get('lacp_group')}" not in groups
           for s in physical.values()):
        return None
    mapping: dict[int, dict[str, str]] = {}
    for name in sorted(physical):
        stanza = physical[name]
        tagged = _vlan_ids_of(stanza.get("tagged_vlans"))
        untagged = _vlan_ids_of(stanza.get("untagged_vlans"))
        gid = stanza.get("lacp_group")
        if gid is not None:
            group = groups.get(f"smartgroup{gid}")
            if group is not None:
                tagged = sorted(set(tagged) | set(_vlan_ids_of(group.get("tagged_vlans"))))
                untagged = sorted(set(untagged) | set(_vlan_ids_of(group.get("untagged_vlans"))))
        if set(tagged) & set(untagged):
            # VLAN yang sama diklaim bertag sekaligus tanpa tag
            # pada port yang sama (stanza sendiri atau gabungan
            # anggota+grup) adalah klaim bertentangan (putaran
            # 293): port fisik tidak bisa keduanya, dan memilih
            # salah satu diam-diam membuat sinkron menulis mode
            # yang tidak terbukti lalu set_vlan_ports bekerja di
            # atasnya. Sama seperti vlan_unknown: inversi tidak
            # terbaca, sinkron tidak mengosongkan apa pun.
            return None
        for vid in tagged:
            mapping.setdefault(vid, {})[name] = "tagged"
        for vid in untagged:
            mapping.setdefault(vid, {})[name] = "untagged"
    return mapping, sorted(physical)


def parse_uplink_config(config_text: str, *, max_slot: int = MAX_SLOT) -> dict[str, dict]:
    """Ambil description, mtu, mode, dan tagged VLAN per port uplink dari
    teks running-config. Hanya baris yang benar-benar ada di stanza yang
    dilaporkan; field tanpa baris tetap None, tidak ditebak.

    `max_slot` adalah hook model pemanggil (putaran 194 D1,
    pasangan _parse_port_status): stanza ber-slot di atas batas
    sasis model itu mustahil untuk device ini dan dilewati,
    bukan dikunci sebagai port yang inversi VLAN dan tab
    Uplink lalu tampilkan padahal jalur tulis menolaknya.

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
        # Stanza ber-komponen mustahil (slot/port 0 atau raksasa)
        # bukan port yang bisa dituju jalur tulis tervalidasi:
        # stanza dilewati sebagai tidak terbaca, bukan dikunci
        # dengan nama karangan (putaran 146 D3). Batas blok tetap
        # dihitung dari daftar matches utuh. Stanza smartgroup
        # (LACP) sah dengan id terbatas 1..255.
        raw_name = m.group(1).lower()
        if raw_name.startswith("smartgroup"):
            group_id = _bounded_int(_safe_int(raw_name[len("smartgroup"):]), 1, 255)
            if group_id is None:
                continue
            name = f"smartgroup{group_id}"
        else:
            parts = _uplink_parts(m.group(1), max_slot=max_slot)
            if parts is None:
                continue
            name = _uplink_canonical(parts)
        end = matches[i + 1].start() if i + 1 < len(matches) else len(config_text)
        block = config_text[m.end():end]
        entry: dict = {"description": None, "mtu": None, "mode": None,
                       "tagged_vlans": None, "untagged_vlans": None, "pvid": None,
                       "lacp_group": None, "lacp_mode": None,
                       "lacp_load_balance": None}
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
            if stripped and line[:1] not in (" ", "\t"):
                # Baris tak berindentasi pertama mengakhiri stanza
                # (putaran 333 D2): batas blok lama hanya header
                # uplink berikutnya, jadi stanza non-uplink
                # sesudahnya (interface vlan100 dan kawan-kawannya)
                # terserap ke port uplink ini — description, mtu,
                # dan switchport vlan milik stanza lain tercatat
                # sebagai milik port ini dan inversi VLAN
                # mengklaim port membawa VLAN yang salah. Badan
                # stanza perangkat selalu berindentasi; exit/!
                # tak berindentasi juga berakhir di sini.
                break
            if prev_was_description and stripped:
                # Lanjutan wrap deskripsi (token pertama bukan kata
                # kunci uplink): deskripsi terpotong, kosong jujur.
                first = stripped.split(None, 1)[0].lower()
                if first not in ("description", "mtu", "switchport", "speed",
                                 "duplex", "shutdown", "no", "negotiation",
                                 "smartgroup"):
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
                # Mode hanya sah sebagai satu token himpunan
                # perangkat: sisa baris apa adanya ("trunk extra",
                # potongan wrap "acc") terbaca konsumen sebagai
                # mode dikenal non-access dan perintah tag
                # dikirim ke port yang modenya tidak pernah
                # terbukti (putaran 263 D9). Di luar himpunan =
                # tidak terbaca (None), pola field bounded lain.
                mode_token = stripped[len("switchport mode "):].strip().lower()
                claim("mode", mode_token
                      if mode_token in ("access", "trunk", "hybrid")
                      else None)
            elif (member := _SMARTGROUP_MEMBER_RE.match(stripped)) is not None:
                # Keanggotaan LACP port fisik: `smartgroup 1 mode
                # active` (TGR produksi). Grup dan mode satu unit:
                # dua baris berbeda adalah konflik, bukan pilihan
                # diam-diam.
                claim("lacp_group", _bounded_int(_safe_int(member.group(1)), 1, 255))
                claim("lacp_mode", member.group(2).lower())
            elif (sg_mode := _SMARTGROUP_MODE_RE.match(stripped)) is not None:
                # Mode agregat smartgroup ("802.3ad" terbukti
                # produksi TGR) dan mode anggota active/passive/on
                # adalah himpunan sahnya; token sampah bukan mode
                # LACP yang terbaca.
                sg_token = sg_mode.group(1).lower()
                claim("lacp_mode", sg_token
                      if sg_token in ("802.3ad", "active", "passive", "on")
                      else None)
            elif (sg_lb := _SMARTGROUP_LB_RE.match(stripped)) is not None:
                claim("lacp_load_balance",
                      _bounded_text(sg_lb.group(1).lower(), 50))
            elif stripped.split(None, 1)[0].lower().startswith("smartgroup") \
                    if stripped else False:
                # Baris berbentuk subperintah smartgroup yang
                # gagal ketiga pola persis di atas (mode
                # terpotong, token ekstra, id bukan angka):
                # keanggotaan LACP port ini tidak terbaca,
                # bukan "bukan anggota" (putaran 322 D322-3).
                # Tanpa akuntansi shaped ini inversi VLAN
                # mengklaim port tidak membawa VLAN apa pun
                # dan sinkron mengosongkan keanggotaannya di
                # DB. vlan_unknown membuat inversi menjawab
                # None dan stanza_read False.
                vlan_unknown = True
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
                        # Token tidak sah (bukan angka, di luar
                        # 1..4094, rentang terbalik) membuat daftar
                        # ini tidak terbaca utuh: melewatkannya
                        # diam-diam menampilkan daftar sebagian
                        # sebagai fakta (putaran 104 D13).
                        if "-" in token:
                            lo, _, hi = token.partition("-")
                            lo_i, hi_i = _safe_int(lo), _safe_int(hi)
                            if lo_i is None or hi_i is None\
                                    or not 1 <= lo_i <= hi_i <= 4094:
                                vlan_unknown = True
                                continue
                            target.extend(range(lo_i, hi_i + 1))
                        else:
                            value = _bounded_int(_safe_int(token), 1, 4094)
                            if value is None:
                                vlan_unknown = True
                                continue
                            target.append(value)
            elif stripped == "exit" or stripped == "!":
                break
        if tagged and not vlan_unknown:
            entry["tagged_vlans"] = ",".join(str(v) for v in sorted(set(tagged)))
        if untagged and not vlan_unknown:
            entry["untagged_vlans"] = ",".join(str(v) for v in sorted(set(untagged)))
        if vlan_unknown:
            # Penanda internal: stanza terbaca tetapi daftar
            # VLAN-nya tidak utuh, jadi inversi keanggotaan
            # per VLAN tidak boleh menyimpulkan apa pun dari
            # port ini.
            entry["vlan_unknown"] = True
        if name in conflicted_names:
            continue
        existing = out.get(name)
        if existing is not None and existing != entry:
            # Stanza sama dua kali ber-isi berbeda: port tidak
            # terbaca, tetapi penandanya wajib tinggal di hasil
            # (putaran 236 D3). Mengeluarkannya diam-diam
            # membuat invert_uplink_stanzas mengklaim port itu
            # tidak membawa VLAN apa pun dan sinkron destruktif
            # mengosongkan keanggotaannya di DB. Entri
            # vlan_unknown membuat inversi menjawab None dan
            # stanza_read baris uplink False, sama seperti
            # daftar VLAN tidak utuh di atas.
            conflicted_names.add(name)
            out[name] = {"description": None, "mtu": None, "mode": None,
                         "tagged_vlans": None, "untagged_vlans": None,
                         "pvid": None, "lacp_group": None,
                         "lacp_mode": None, "lacp_load_balance": None,
                         "vlan_unknown": True}
        else:
            out[name] = entry
    return out


