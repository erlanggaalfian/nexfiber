"""Klien GenieACS NBI untuk fitur TR-069 (diadaptasi dari SmartOLT
backend/genieacs.php yang berjalan produksi di server yang sama).

Semua akses NBI server-side saja: NBI GenieACS tidak punya auth bawaan
(CVE-2025-56015), URL NBI tidak pernah dikirim ke browser. Kegagalan
transport/HTTP menjadi AcsError jujur, bukan daftar kosong karangan.

Pola kirim parameter mengikuti pengalaman SmartOLT di device nyata:
- edit PPP/WLAN per-field task terpisah (satu batch besar ditolak utuh
  cpeFault 9003 bila satu parameter tidak didukung firmware);
- edit generik satu task setParameterValues (loop N task kehilangan
  field di tengah jalan saat device lambat menjawab).
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import math
import re
import time
from datetime import UTC, datetime
from urllib.parse import quote, urlparse

import httpx

from app.core.db import lock_in_use
from app.core.exceptions import DriverError, short_repr
from app.core.ipv4 import parse_host_ipv4, parse_netmask
from app.core.payload_int import safe_float, strict_int
from app.core.serial import ascii_upper

DEFAULT_NBI_URL = "http://127.0.0.1:7559"
# URL CWMP yang dilihat ONU: operator mengisinya di pengaturan TR-069
# (alamat publik ACS); bawaan loopback hanya penanda belum diatur.
DEFAULT_CWMP_URL = "http://127.0.0.1:7547"

_SERIAL_RE = re.compile(r"[^A-Za-z0-9_-]")


def canonical_ip(value) -> str | None:
    """Bentuk kanonis literal IP, None bila bukan IP.

    Host ConnectionRequestURL bisa hostname (ACS di belakang nama
    DNS) atau IPv6 bentuk expanded. Kolom ip_address INET tidak
    pernah sama dengan hostname, dan Postgres membandingkan INET
    secara semantik, jadi host dikanonikkan sebelum dibandingkan:
    hostname dibuang (tidak pernah cocok, sama seperti
    perbandingan teks lama yang tidak pernah menyamai hostname
    dengan teks INET), IPv6 expanded menyatu ke bentuk kanonis
    yang sama dengan str() nilai INET tersimpan (putaran 93 E).
    Satu definisi untuk pencocokan device daftar (_match_devices)
    dan bukti identitas per device (ip_matches).

    Bentuk interface ber-netmask dinilai host-nya (putaran 661):
    kolom INET ip_address sah menyimpan 10.0.0.5/24 (putaran 622/
    643) dan terbaca IPv4Interface, tetapi ip_address() menolak
    suffix-nya sehingga klaim IP baris itu dan bukti ip_matches
    hilang, padahal host-nya persis IP manajemennya. Hanya bentuk
    ber-suffix yang dinilai ulang lewat ip_interface, pola
    _ip_index pool: teks polos "123" tidak boleh menjadi
    0.0.0.123 karangan."""
    import ipaddress

    if value is None:
        return None
    text = str(value).strip()
    try:
        return str(ipaddress.ip_address(text))
    except ValueError:
        if "/" not in text:
            return None
        try:
            return str(ipaddress.ip_interface(text).ip)
        except ValueError:
            return None


def cr_url_host(url) -> str | None:
    """Host ConnectionRequestURL sebagai IP kanonis, atau None.

    urlsplit membaca host IPv6 berkurung siku dengan benar;
    bentuk lama memotong pada ':' pertama sehingga URL IPv6
    menghasilkan potongan "[2001" yang tidak pernah cocok. Nilai
    tanpa skema jatuh kembali ke pemotongan lama."""
    from urllib.parse import urlsplit

    text = str(url)
    try:
        host = urlsplit(text).hostname
    except ValueError:
        host = None
    if not host:
        host = text.split("://", 1)[-1].split("/")[0].split(":")[0]
    return canonical_ip(host)


class AcsError(DriverError):
    """GenieACS tidak terjangkau atau menolak permintaan NBI.

    transient=True untuk kegagalan sesaat (transport/timeout/5xx
    NBI) yang layak di-retry worker; penolakan deterministik
    (4xx, path/nilai tidak sah) tetap permanen. Tanpa pembedaan
    ini kegagalan per-field sesaat menutup job set-params permanen
    padahal percobaan berikutnya bisa berhasil (putaran 44 C-P3).
    """

    def __init__(self, message: str, *, transient: bool = False,
                 status: int | None = None,
                 fault_code: str | None = None):
        super().__init__(message)
        self.transient = transient
        # Status HTTP NBI bila galatnya dari respons HTTP: pemanggil
        # yang membedakan "tidak ditemukan" (404 pada ambil device
        # langsung) dari NBI rusak tidak perlu mem-parse pesan.
        self.status = status
        # Kode fault CWMP perangkat bila galatnya dari task yang
        # fault di sesi ACS (mis. 9005 instance tidak ada):
        # pemanggil idempoten (deleteObject) membedakan "target
        # sudah tidak ada" dari penolakan lain tanpa parse pesan.
        self.fault_code = fault_code


def _clean_serial(serial: str) -> str:
    # Kanonis huruf besar (putaran 295): serial DB ternormalisasi
    # upper (core.serial), tetapi CPE bisa melaporkan
    # SerialNumber huruf kecil di pohon ACS; tanpa upper di
    # sini serial_matches menolak device yang benar dan
    # cadangan segmen _id yang tidak peka huruf tidak pernah
    # dicoba karena cabang pohon menjawab False lebih dulu.
    # ascii_upper, bukan upper() (putaran 666, pola 654/665).
    return ascii_upper(_SERIAL_RE.sub("", serial or ""))


def _pick_verified_device(
        candidates: list[tuple[int, str, dict]]) -> tuple[str, dict] | None:
    """Pilih satu device terverifikasi serial dari kandidat se-rank.

    Rank terbaik menang (serial langsung mengalahkan bentuk alt).
    Seri se-rank diputus _lastInform terbaru yang terparse: satu
    CPE bisa terdaftar dua kali di ACS (product class berubah
    sesudah firmware), record lama berhenti inform, dan memilih
    _id leksikografis terkecil bisa mengikat record basi sehingga
    reboot/set-params terantre ke device yang tidak pernah inform
    (putaran 104 D6). Seri yang tetap ambigu (timestamp sama atau
    semua tidak terparse) menjawab None supaya fase IP/PPPoE
    berikutnya yang memutuskan, bukan pilihan sembarang."""
    if not candidates:
        return None
    best_rank = min(rank for rank, _cid, _raw in candidates)
    group = [(cid, raw) for rank, cid, raw in candidates
             if rank == best_rank]
    if len(group) == 1:
        return group[0]
    stamped = [(parse_last_inform(raw.get("_lastInform")), cid, raw)
               for cid, raw in group]
    # Cap masa depan bukan bukti inform terbaru (putaran 485,
    # pola online_24h putaran 481): record basi/manual ber-cap
    # besok mengalahkan record yang benar-benar inform sejam
    # lalu dan mengikat aksi ke device yang tidak pernah
    # inform. Cap itu dinilai tidak terbaca untuk penentu
    # seri ini; semua cap masa depan berarti ambigu (None).
    now = datetime.now(UTC)
    parseable = [item for item in stamped
                 if item[0] is not None and item[0] <= now]
    if not parseable:
        return None
    newest = max(item[0] for item in parseable)
    winners = [item for item in parseable if item[0] == newest]
    if len(winners) != 1:
        return None
    return winners[0][1], winners[0][2]


def parse_last_inform(value) -> datetime | None:
    """_lastInform ACS sebagai datetime UTC, None bila tidak sah.

    GenieACS menulis ISO 8601 berzona, tetapi pohon dari NBI
    lain/proksi bisa membawa bentuk tanpa zone: membandingkannya
    dengan datetime berzona meledak TypeError yang tidak
    tertangkap except ValueError dan menjatuhkan pemanggil
    (putaran 104 D15). Bentuk naif dinormalisasi ke UTC (cap ACS
    memang UTC), bentuk rusak menjawab None (tidak terbaca).

    Cap masa depan juga tidak terbaca (putaran 533, pola
    penentu seri 485 dan cap subtree 494): jam ACS melompat
    atau record basi/manual ber-cap besok memenuhi gerbang
    inform >= awal pengiriman pada penantian job ACS, sehingga
    antrean kosong terbaca terkuras/terpasang, reboot terbaca
    sudah boot, dan device terbaca terdaftar ulang padahal
    inform itu belum terjadi; timestamp task masa depan lolos
    saringan task lama dan tidak menahan bukti terkuras.
    Penantian yang berjalan tetap memolling: cap yang hanya
    miring sedikit menjadi terbaca begitu waktunya lewat."""
    if not value:
        return None
    try:
        ts = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=UTC)
    return ts if ts <= datetime.now(UTC) else None


def alt_serial(serial: str) -> str:
    """Huawei GPON HWTCxxxx tampil di TR-069 sebagai hex 48575443xxxx."""
    m = re.fullmatch(r"HWTC([A-F0-9]+)", serial, re.IGNORECASE)
    if not m:
        return ""
    return "HWTC".encode().hex().upper() + m.group(1).upper()


def vendor_serial(serial: str) -> str:
    """Kebalikan alt_serial: hex ACS 48575443xxxx kembali ke HWTCxxxx."""
    m = re.fullmatch(r"48575443([A-F0-9]+)", serial or "", re.IGNORECASE)
    if not m:
        return ""
    return "HWTC" + m.group(1).upper()


def tree_get(device: dict, path: str):
    node = device
    for part in path.split("."):
        if not isinstance(node, dict) or part not in node:
            return None
        node = node[part]
    if isinstance(node, dict):
        return node.get("_value")
    return None


def _optical_power(device: dict) -> float | None:
    """Optical Power ACS sebagai angka finite atau None (putaran 121).

    _value VirtualParameters.OpticalPower diteruskan apa adanya
    sebelumnya (skema object): pohon ACS rusak bisa mengirim
    objek/daftar dan tipe respons berubah bentuk diam-diam.
    Angka dan string angka sah menjadi float finite; bool,
    objek, daftar, dan nilai tak terparse menjadi None (tidak
    terbaca), sama seperti parameter yang belum ter-refresh.
    """
    raw = tree_get(device, "VirtualParameters.OpticalPower")
    # safe_float satu definisi: bool/objek/daftar/non-finite dan
    # int raksasa pohon ACS (float() polos melempar OverflowError)
    # menjadi None tidak terbaca (putaran 148).
    value = safe_float(raw)
    # Daya optik ACS adalah Rx dBm: 0 adalah sentinel belum
    # terukur dan nilai di luar rentang Rx GPON adalah pohon
    # rusak, bukan pengukuran (putaran 179 D14, batas sama
    # dengan dbm_float driver).
    if value is None or not -40.0 <= value <= -0.01:
        return None
    return round(value, 2)


def _instances(node) -> list[tuple[str, dict]]:
    """Instance numerik sebuah objek TR-069 (kunci '_' adalah metadata).

    Hanya kunci digit yang instance sungguhan: kunci lain (metadata
    tanpa garis bawah, sisa pohon aneh dari ACS) bukan instance dan
    tidak boleh menjadi indeks yang mengalir ke path/index ringkasan.

    Alias berawalan nol ("01" di samping "1", putaran 598) adalah
    instance numerik yang sama: kunci dikembalikan kanonis tanpa
    nol awalan supaya path pemanggil menunjuk instance perangkat,
    klaim identik menyatu jadi satu instance, dan klaim berbeda
    untuk indeks yang sama adalah konflik — instance itu tidak
    terbaca, bukan dua entri berindeks sama yang path tulisnya
    bertabrakan.

    Indeks 0 juga bukan instance (putaran 646): nomor instance
    CWMP selalu positif dan jalur tulis menolak indeks di bawah
    1, jadi kunci "0"/"00" dari pohon rusak yang lolos akan
    tampil sebagai kartu yang tidak bisa diubah dan, untuk WAN,
    terurut sebelum instance 1 asli sehingga path tulis bisa
    menunjuk instance yang tidak ada di perangkat.
    """
    if not isinstance(node, dict):
        return []
    by_index: dict[int, dict] = {}
    conflicted: set[int] = set()
    for key, value in node.items():
        # Digit ASCII berbatas: isdigit menerima digit Unicode
        # non-desimal (mis. superscript) yang int() tolak, dan
        # string digit raksasa meledakkan int() batas 4300 digit —
        # kunci aneh dari pohon ACS rusak tidak boleh menggagalkan
        # ringkasan device, ia cukup dilewati sebagai bukan instance.
        if not isinstance(key, str) or not key.isascii()\
                or not key.isdigit() or len(key) > 6\
                or not isinstance(value, dict):
            continue
        index = int(key)
        if index < 1 or index in conflicted:
            continue
        existing = by_index.get(index)
        if existing is not None and existing != value:
            conflicted.add(index)
            by_index.pop(index, None)
        else:
            by_index[index] = value
    return [(str(index), by_index[index])
            for index in sorted(by_index)]


DEVICES_CACHE_TTL_S = 20.0
_devices_cache: dict[tuple, tuple[float, list[dict]]] = {}
_devices_locks: dict[tuple, asyncio.Lock] = {}
# Entri faults: (cap waktu, daftar LENGKAP hasil paginasi). Bentuk
# lama menyimpan plafon unduhan (limit permintaan terbesar) dan
# melayani awalan urutan NBI mentah: total fault di atas plafon
# pemanggil (5000) terpotong diam-diam sehingga hitungan status
# kurang dan fault terbaru di luar awalan tidak pernah tampil
# (putaran 190). Daftar lengkap hasil paginasi skip membuat
# hitungan dan urutan terbaru pemanggil dinilai atas himpunan
# utuh; awalan limit kecil tetap dilayani dari daftar yang sama.
_faults_cache: dict[tuple, tuple[float, list[dict]]] = {}
_faults_locks: dict[tuple, asyncio.Lock] = {}
# Ukuran halaman paginasi faults NBI dan plafon entri cache:
# kunci faults memuat frozenset device ter-scope, jadi tiap
# perubahan himpunan device admin melahirkan kunci baru; tanpa
# sapuan, entri (masing-masing sampai ribuan dict fault) dan
# kuncinya menumpuk selama proses hidup (putaran 190).
FAULTS_PAGE_SIZE = 5000
# Ukuran halaman dan plafon total unduhan daftar device
# (putaran 324 E): bentuk lama mengunduh seluruh device ACS
# dalam satu respons NBI, jadi puncak memori satu muat
# sebesar badan utuh + JSON terurai + daftar dict-nya, dan
# armada yang melewati plafon badan 32 MiB di bawah gagal
# total alih-alih terunduh bertahap. Paginasi skip pola
# faults membatasi tiap respons dan plafon total menolak
# halaman ber-_id baru tanpa ujung dari NBI/proxy rusak.
DEVICES_PAGE_SIZE = 1000
MAX_DEVICES_TOTAL = 100_000
# Plafon total fault satu unduhan paginasi (putaran 311 C1):
# penjaga halaman-tidak-maju (212 D3) hanya menangkap halaman
# penuh tanpa _id baru; NBI/proxy rusak yang terus
# mengembalikan halaman penuh ber-_id baru membuat loop
# berjalan tanpa ujung, cache tidak pernah terisi, dan
# memori daftar fault tumbuh tanpa batas. Melewati plafon,
# himpunan tidak terbukti lengkap: gagal transien jujur,
# bukan daftar parsial. Armada nyata berorde ribuan fault.
MAX_FAULTS_TOTAL = 100_000
# Plafon badan satu respons NBI (putaran 311 C2): keluaran
# CLI dan walk SNMP sudah berbatas (cap_output,
# MAX_WALK_ROWS), tetapi badan HTTP NBI dibaca utuh tanpa
# batas sehingga proxy/NBI rusak yang mengembalikan badan
# raksasa menumpuk memori worker/API. Respons sah terbesar
# (daftar device berproyeksi, pohon satu device) berorde
# megabita; 32 MiB margin besar di atasnya.
MAX_NBI_RESPONSE_BYTES = 32 * 1024 * 1024
_FAULTS_CACHE_MAX = 32
# Plafon entri cache devices (putaran 192): kunci devices memuat
# id transport, jadi transport baru melahirkan entri + kunci
# baru; tanpa sapuan keduanya menumpuk selama proses hidup,
# celah yang sama dengan cache faults sebelum putaran 190.
_DEVICES_CACHE_MAX = 32


def _devices_lock(key: tuple) -> asyncio.Lock:
    lock = _devices_locks.get(key)
    if lock is None:
        lock = _devices_locks[key] = asyncio.Lock()
    return lock


def _faults_lock(key: tuple) -> asyncio.Lock:
    lock = _faults_locks.get(key)
    if lock is None:
        lock = _faults_locks[key] = asyncio.Lock()
    return lock


def _store_devices_cache(key: tuple, devices: list[dict]) -> None:
    """Simpan daftar device dengan sapuan batas cache (putaran 192).

    Pola _store_faults_cache: entri kedaluwarsa dibuang lebih
    dulu; bila masih melewati plafon, entri tertua dibuang
    beserta kuncinya bila kunci itu tidak sedang dipakai.
    Penilaian lock_in_use, bukan locked() polos (putaran 421,
    kelas putaran 375): penunggu yang baru dibangunkan belum
    memegang kunci tetapi seksi kritis berikutnya miliknya,
    dan membuang kuncinya membuat pemanggil berikutnya membuat
    kunci baru dan mengunduh daftar yang sama bersamaan.
    Kunci permintaan ini sendiri sedang dipegang pemanggil,
    jadi tidak ikut terbuang.
    """
    now = time.monotonic()
    expired = [k for k, entry in _devices_cache.items()
               if now - entry[0] > DEVICES_CACHE_TTL_S]
    for stale in expired:
        del _devices_cache[stale]
    _devices_cache[key] = (now, devices)
    while len(_devices_cache) > _DEVICES_CACHE_MAX:
        oldest = min(_devices_cache.items(), key=lambda kv: kv[1][0])[0]
        del _devices_cache[oldest]
    for stale in [k for k in _devices_locks
                  if k not in _devices_cache
                  and not lock_in_use(_devices_locks[k])]:
        del _devices_locks[stale]


def _store_faults_cache(key: tuple, faults: list[dict]) -> None:
    """Simpan daftar faults lengkap dengan sapuan batas cache.

    Entri kedaluwarsa dibuang lebih dulu; bila masih melewati
    plafon, entri tertua dibuang beserta kuncinya bila kunci itu
    tidak sedang dipakai (kunci terpegang/ditunggu tidak pernah
    dibuang: permintaan ketiga akan membuat kunci baru dan
    berjalan bersamaan, pola _onu_lock traffic; penilaian
    lock_in_use putaran 421, kelas putaran 375). Kunci
    permintaan ini sendiri sedang dipegang pemanggil, jadi
    tidak ikut terbuang.
    """
    now = time.monotonic()
    expired = [k for k, entry in _faults_cache.items()
               if now - entry[0] > DEVICES_CACHE_TTL_S]
    for stale in expired:
        del _faults_cache[stale]
    _faults_cache[key] = (now, faults)
    while len(_faults_cache) > _FAULTS_CACHE_MAX:
        oldest = min(_faults_cache.items(), key=lambda kv: kv[1][0])[0]
        del _faults_cache[oldest]
    for stale in [k for k in _faults_locks
                  if k not in _faults_cache
                  and not lock_in_use(_faults_locks[k])]:
        del _faults_locks[stale]


# Klien httpx bersama per (base_url, transport) (putaran 168 E):
# konstruksi httpx.AsyncClient membangun konteks SSL + bundel CA
# certifi, terukur 52-98 ms per konstruksi di server produksi,
# sedangkan permintaan NBI loopback-nya sendiri hanya hitungan
# ms. Bentuk lama membangun klien baru per permintaan (status
# TR-069: tiga probe health + devices + faults = lima konstruksi,
# terukur 181-243 ms hangat), jadi klien dipakai ulang seumur
# proses dan timeout tetap per permintaan lewat parameter
# request(). base_url tetap dipasang di klien supaya semantik
# join path relatif persis bentuk lama; probe health meneruskan
# URL absolut yang mengabaikan base_url. Kunci id(transport)
# sama seperti cache devices/faults: produksi (transport None)
# berbagi satu klien berpool koneksi, tes dengan
# MockTransport-nya sendiri tidak pernah menyentuh klien tes
# lain. Loop dicatat per entri: pool koneksi terikat loop
# pembuatnya, jadi entri dari loop lain (tes per-loop) dibangun
# ulang, bukan dipakai lintas loop.
_shared_clients: dict[tuple, tuple[asyncio.AbstractEventLoop,
                                   httpx.AsyncClient]] = {}
# Batas keras jumlah klien bersama: kunci memuat id(transport),
# jadi transport tes yang berganti-ganti tidak boleh menumpuk
# klien (dan pool koneksinya) tanpa batas seumur proses.
_MAX_SHARED_CLIENTS = 8
_closing_clients: set[asyncio.Task] = set()


def _close_shared_client(
        entry: tuple[asyncio.AbstractEventLoop, httpx.AsyncClient]) -> None:
    """Tutup klien yang diganti/diusir, di loop pemiliknya.

    Putaran 198 E: bentuk lama hanya menimpa entri dict saat
    base_url berubah atau loop berganti, sehingga pool koneksi
    klien lama tidak pernah ditutup (kebocoran socket seumur
    proses, dan klien URL lama tetap hidup diam-diam).
    aclose() httpcore menutup koneksi idle dan menandai pool
    tertutup; permintaan yang sedang berjalan menyelesaikan
    koneksinya lalu ikut tertutup, jadi penutupan tidak
    mematahkan permintaan lama yang masih terbang.
    """
    loop, client = entry
    if client.is_closed or loop.is_closed():
        return

    def _schedule() -> None:
        task = loop.create_task(client.aclose())
        _closing_clients.add(task)
        task.add_done_callback(_closing_clients.discard)

    if loop is asyncio.get_running_loop():
        _schedule()
    else:
        loop.call_soon_threadsafe(_schedule)


def _shared_client(
        base_url: str,
        transport: httpx.AsyncBaseTransport | None) -> httpx.AsyncClient:
    loop = asyncio.get_running_loop()
    key = (base_url, id(transport) if transport else None)
    entry = _shared_clients.get(key)
    if entry is not None and entry[0] is loop and not entry[1].is_closed:
        # Sentuh urutan LRU: klien yang dipakai tidak jadi korban
        # usir duluan saat batas tercapai.
        _shared_clients[key] = _shared_clients.pop(key)
        return entry[1]
    if entry is not None:
        _close_shared_client(entry)
    # URL NBI berubah untuk transport yang sama: klien URL lama
    # tidak akan pernah dipakai lagi (semua pemanggil membaca URL
    # dari pengaturan yang sama), jadi tutup dan usir sekarang,
    # bukan menunggu batas jumlah klien tercapai.
    for stale_key in [k for k in _shared_clients
                      if k[1] == key[1] and k != key]:
        _close_shared_client(_shared_clients.pop(stale_key))
    # trust_env=False: NBI adalah layanan internal server-side;
    # proxy env proses (HTTP_PROXY/NO_PROXY) tidak boleh
    # merutekan atau mematahkan panggilan ini. httpx membaca
    # NO_PROXY saat konstruksi klien dan entri IPv6 berkurung
    # di env membuat konstruksinya melempar InvalidURL sebelum
    # permintaan apa pun (terbukti di lingkungan tes putaran 43).
    client = httpx.AsyncClient(base_url=base_url, timeout=10.0,
                               transport=transport, trust_env=False)
    _shared_clients[key] = (loop, client)
    while len(_shared_clients) > _MAX_SHARED_CLIENTS:
        oldest_key = next(iter(_shared_clients))
        if oldest_key == key:
            break
        _close_shared_client(_shared_clients.pop(oldest_key))
    return client


# Proyeksi pohon WAN untuk jalur derive Detail ONU: derive dan
# verifikasi identitasnya hanya membaca subtree WANDevice,
# SerialNumber DeviceInfo, dan ConnectionRequestURL (kedua akar
# model data) plus cap inform. Pohon penuh device HG8145V5
# produksi 400 KB (VoiceService 149 KB dan LANDevice 146 KB yang
# tidak dibaca derive); proyeksi ini 53 KB dan entri
# WAN/serial/URL hasilnya identik (terukur produksi 2026-12-07,
# putaran 141 E). Panel TR-069 dan jalur job tetap mengambil
# pohon penuh karena ringkasan kartunya membaca subtree lain.
WAN_PROJECTION = (
    "InternetGatewayDevice.WANDevice,"
    "InternetGatewayDevice.DeviceInfo.SerialNumber,"
    "InternetGatewayDevice.ManagementServer.ConnectionRequestURL,"
    "Device.DeviceInfo.SerialNumber,"
    "Device.ManagementServer.ConnectionRequestURL,"
    "_lastInform,_registered")

# Proyeksi panel TR-069 (perintah pemilik 2026-12-09): subtree yang
# benar-benar dibaca device_summary + verifikasi identitas
# (serial/IP/PPPoE) + VirtualParameters.OpticalPower. Terukur
# produksi 2026-12-09: pohon penuh HG8145V5 420.952 B menjadi
# 364.143 B dan ringkasannya identik sesudah ManagementServer
# ikut (periodic_inform_interval). Jalur job tetap pohon penuh:
# set-params dan refresh membaca/menulis subtree di luar daftar
# ini dan tidak boleh menilai keadaan dari potongan.
PANEL_PROJECTION = (
    "InternetGatewayDevice.DeviceInfo,"
    "InternetGatewayDevice.WANDevice,"
    "InternetGatewayDevice.LANDevice.1.WLANConfiguration,"
    "InternetGatewayDevice.LANDevice.1.LANHostConfigManagement,"
    "InternetGatewayDevice.LANDevice.1.LANEthernetInterfaceConfig,"
    "InternetGatewayDevice.LANDevice.1.Hosts,"
    "InternetGatewayDevice.LANDevice.1.WiFi,"
    "InternetGatewayDevice.UserInterface,"
    "InternetGatewayDevice.X_HW_Security,"
    "InternetGatewayDevice.X_FH_ACL,"
    "InternetGatewayDevice.X_FH_WebUserInfo,"
    "InternetGatewayDevice.Services.VoiceService.1.VoiceProfile,"
    "InternetGatewayDevice.ManagementServer,"
    "Device.DeviceInfo.SerialNumber,"
    "Device.ManagementServer.ConnectionRequestURL,"
    "VirtualParameters.OpticalPower,"
    "_lastInform,_registered,_id")

# Path bagian panel yang cap waktu kesegarannya dilaporkan ke
# frontend untuk refresh cerdas: frontend memuat ulang hanya
# bagian yang capnya basi (perintah pemilik 2026-12-09).
PANEL_SECTION_PATHS = (
    "InternetGatewayDevice.DeviceInfo",
    "InternetGatewayDevice.DeviceInfo.DeviceLog",
    "InternetGatewayDevice.WANDevice.1",
    "InternetGatewayDevice.WANDevice.1.WANConnectionDevice",
    "InternetGatewayDevice.LANDevice.1.WLANConfiguration",
    "InternetGatewayDevice.LANDevice.1.LANHostConfigManagement",
    "InternetGatewayDevice.LANDevice.1.LANEthernetInterfaceConfig",
    "InternetGatewayDevice.LANDevice.1.Hosts",
    "InternetGatewayDevice.LANDevice.1.WiFi.NeighboringWiFiDiagnostic",
    "InternetGatewayDevice.UserInterface",
    "InternetGatewayDevice.X_HW_Security",
    "InternetGatewayDevice.X_FH_ACL",
    "InternetGatewayDevice.Services.VoiceService.1",
)


def _timestamp_ms(value: object) -> int | None:
    """Cap waktu node GenieACS (ISO 8601 UTC atau epoch) ke ms.

    Bentuk lain (pohon rusak) menjawab None tidak terbaca, bukan
    galat: kesegaran tidak diketahui berarti frontend memuat
    ulang bagian itu, arah gagal yang aman."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        # NaN/Inf dari pohon rusak (angka JSON 1e400) meledakkan
        # int() menjadi ValueError/OverflowError dan detail
        # TR-069 menjawab 500, berlawanan janji docstring
        # (putaran 265). Int di luar rentang aman JSON klien
        # juga tidak terbaca, sama seperti daun rusak lain.
        if isinstance(value, float) and not math.isfinite(value):
            return None
        # Float negatif finite raksasa (mis. -1e308) masuk cabang
        # detik di bawah dan value * 1000 menjadi -inf sehingga
        # int() melempar OverflowError sebelum cek rentang sempat
        # menolaknya (putaran 539, pola _meters 269 D15: batasi
        # sebelum konversi). Nilai di bawah batas ini hasil
        # ms-nya pasti di luar rentang aman JSON juga.
        if value < -(2 ** 53 - 1) / 1000:
            return None
        result = int(value) if value > 1e11 else int(value * 1000)
        if not -(2 ** 53 - 1) <= result <= 2 ** 53 - 1:
            return None
    elif isinstance(value, str) and value:
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        result = int(parsed.timestamp() * 1000)
    else:
        return None
    # Cap masa depan bukan bukti kesegaran (putaran 494, pola
    # 481/485): satu node ber-cap besok/9999 memenangkan max
    # _subtree_timestamp_ms atas cap sungguhan terbaru, dan
    # pathStale frontend menilai bagian itu segar selamanya
    # sehingga refresh otomatis tidak pernah jalan. Dinilai
    # tidak terbaca: cap sah lain di subtree yang menang, dan
    # semua cap masa depan berarti None (basi, refresh jalan).
    if result > int(time.time() * 1000):
        return None
    return result


def _subtree_timestamp_ms(node: object, budget: list[int]) -> int | None:
    """Cap waktu terbesar di subtree (node objek dan parameter
    sama-sama membawa _timestamp di GenieACS). Anggaran node
    menjaga pohon rusak raksasa tidak menahan jalur request."""
    best: int | None = None
    stack = [node]
    while stack:
        if budget[0] <= 0:
            break
        budget[0] -= 1
        current = stack.pop()
        if isinstance(current, dict):
            ts = _timestamp_ms(current.get("_timestamp"))
            if ts is not None and (best is None or ts > best):
                best = ts
            stack.extend(current.values())
        elif isinstance(current, list):
            stack.extend(current)
    return best


def section_timestamps(device: dict) -> dict[str, int | None]:
    """Cap waktu kesegaran per bagian panel dari pohon device.

    Nilai None berarti bagian itu belum pernah dimuat ACS atau
    capnya tidak terbaca: frontend memperlakukannya sebagai basi
    dan memuat ulangnya, bukan menganggapnya segar."""
    out: dict[str, int | None] = {}
    budget = [200_000]
    for path in PANEL_SECTION_PATHS:
        node: object = device
        for segment in path.split("."):
            if not isinstance(node, dict):
                node = None
                break
            node = node.get(segment)
        out[path] = _subtree_timestamp_ms(node, budget)\
            if node is not None else None
    return out


class GenieAcsClient:
    def __init__(self, base_url: str = DEFAULT_NBI_URL,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._base = base_url.rstrip("/")
        self._transport = transport

    async def _request(self, method: str, path: str, body=None,
                       timeout: float = 10.0):
        _status, payload = await self._request_status(
            method, path, body, timeout=timeout)
        return payload

    async def _request_status(self, method: str, path: str, body=None,
                              timeout: float = 10.0):
        # Timeout tidak sah tidak boleh mencapai httpx: None
        # berarti tanpa batas (panggilan NBI menggantung sampai
        # batas keras job), nilai negatif/NaN meledak ValueError
        # konstruksi httpx.Timeout yang bukan HTTPError sehingga
        # lolos sebagai kesalahan internal permanen, dan inf
        # bentuk yang sama. Keadaan ACS tidak diketahui (sesaat),
        # sama seperti URL tidak valid di bawah (putaran 143 D3).
        # safe_float: timeout int raksasa melempar OverflowError
        # pada float() polos, bukan AcsError transien (putaran 148).
        timeout_value = safe_float(timeout)\
            if isinstance(timeout, (int, float)) else None
        if timeout_value is None or not (0 < timeout_value <= 300.0):
            raise AcsError(
                "Invalid GenieACS NBI request timeout; "
                "check the GenieACS service", transient=True)
        timeout = timeout_value
        # Pesan galat hanya memuat path tanpa query (269 D13):
        # query pencarian memuat Username PPPoE pelanggan dalam
        # JSON ter-encode yang tidak tersensor redact_secrets,
        # dan pesan itu mengalir ke job.error_message/log.
        shown_path = path.split("?", 1)[0] if isinstance(path, str) else path
        # Port di luar rentang lolos parse httpx tetapi meledak
        # OverflowError saat connect (bukan HTTPError/InvalidURL):
        # tolak di sini sebagai keadaan ACS tidak diketahui.
        try:
            port = httpx.URL(self._base).port
        except httpx.InvalidURL as exc:
            raise AcsError(
                "Invalid GenieACS NBI URL; check the TR-069 settings") from exc
        if port is not None and not (1 <= port <= 65535):
            raise AcsError(
                "Invalid GenieACS NBI URL; check the TR-069 settings")
        try:
            # Klien bersama per base_url (putaran 168 E): path
            # relatif di-join base_url klien persis bentuk lama,
            # timeout per permintaan menimpa bawaan klien.
            client = _shared_client(self._base, self._transport)
            # Badan dibaca streaming berbatas (putaran 311 C2):
            # client.request memuat seluruh badan ke memori
            # sebelum kode mana pun bisa menilai ukurannya.
            async with client.stream(
                    method, path, json=body, timeout=timeout) as resp:
                content = bytearray()
                async for chunk in resp.aiter_bytes():
                    content += chunk
                    if len(content) > MAX_NBI_RESPONSE_BYTES:
                        raise AcsError(
                            "GenieACS NBI response exceeds the "
                            f"{MAX_NBI_RESPONSE_BYTES // (1024 * 1024)} "
                            "MiB size limit; check the GenieACS service",
                            transient=True, status=resp.status_code)
                status_code = resp.status_code
                encoding = resp.encoding or "utf-8"
        except (httpx.InvalidURL, OverflowError) as exc:
            # URL NBI tersimpan rusak (port di luar rentang dsb.):
            # keadaan ACS tidak diketahui secara jujur, bukan 500.
            raise AcsError(
                "Invalid GenieACS NBI URL; check the TR-069 settings") from exc
        except httpx.HTTPError as exc:
            raise AcsError(
                f"GenieACS NBI unreachable: {type(exc).__name__}",
                transient=True) from exc
        if 300 <= status_code < 400:
            # Redirect bukan bukti permintaan diproses NBI: proxy di
            # depan NBI yang menjawab 301/302 membuat task tidak
            # pernah dibuat, tetapi status <400 sebelumnya dibaca
            # sukses terkirim. Keadaan ACS tidak diketahui, sesaat.
            raise AcsError(
                f"GenieACS NBI responded with an HTTP redirect {status_code} "
                f"for {method} {shown_path}; check the GenieACS service",
                transient=True, status=status_code)
        if status_code >= 400:
            # 408/429 adalah galat sesaat menurut semantik HTTP
            # (timeout permintaan / rate limit proxy di depan NBI):
            # memperlakukannya deterministik menutup job permanen
            # untuk keadaan yang sembuh sendiri (putaran 104 D2).
            raise AcsError(
                f"GenieACS NBI responded with HTTP {status_code} for {method} {shown_path}",
                transient=status_code >= 500
                or status_code in (408, 429),
                status=status_code)
        if not content:
            return status_code, ""
        try:
            return status_code, json.loads(bytes(content))
        except (ValueError, RecursionError):
            # RecursionError: JSON bersarang melampaui batas
            # rekursi parser (badan kecil lolos plafon ukuran)
            # adalah balasan tidak terbaca yang sama dengan
            # badan bukan JSON (putaran 527, pola jalur body
            # API): jatuh ke teks supaya pemanggil menjawab
            # AcsError transien/format tidak dikenal, bukan
            # galat mentah yang tercatat "Internal error".
            try:
                return status_code, bytes(content).decode(
                    encoding, errors="replace")
            except (LookupError, UnicodeError):
                # Charset header codec non-teks Python (zip,
                # base64) melempar LookupError dan codec yang
                # menolak errors="replace" (idna) melempar
                # UnicodeError (putaran 530): balasan tidak
                # terbaca yang sama, didekode utf-8 pengganti
                # supaya pemanggil tetap menjawab AcsError
                # transien, bukan galat mentah.
                return status_code, bytes(content).decode(
                    "utf-8", errors="replace")

    @staticmethod
    def _require_dict_list(data, what: str) -> list[dict]:
        """Balasan daftar NBI wajib JSON array berisi objek.

        HTTP 200 berbody bukan JSON (halaman galat proxy, layanan lain
        di port NBI) atau array berisi bukan objek sebelumnya dibaca
        sebagai daftar kosong: status ACS menampilkan nol device dan
        nol fault seolah ACS sehat, dan daftar kosong itu ikut
        ter-cache. Bentuk tak dikenal adalah keadaan ACS tidak
        diketahui (AcsError), bukan bukti tidak ada device/fault."""
        if not isinstance(data, list) or any(
                not isinstance(item, dict) for item in data):
            raise AcsError(
                f"GenieACS NBI response for {what} has an unrecognized "
                "format; check the GenieACS service",
                transient=True)
        return data

    async def list_devices(self) -> list[dict]:
        # Cache bersama status/list_devices/list_faults (putaran 44
        # E-15): daftar device penuh diunduh sekali per TTL, bukan
        # per endpoint per permintaan. Kunci memuat identitas
        # transport supaya klien tes bertransport berbeda tidak
        # berbagi cache; produksi (transport None) berbagi per URL.
        key = (self._base, id(self._transport) if self._transport else None)
        entry = _devices_cache.get(key)
        if entry is not None and time.monotonic() - entry[0] <= DEVICES_CACHE_TTL_S:
            return entry[1]
        async with _devices_lock(key):
            entry = _devices_cache.get(key)
            if entry is not None\
                    and time.monotonic() - entry[0] <= DEVICES_CACHE_TTL_S:
                return entry[1]
            proj = ("InternetGatewayDevice.DeviceInfo.Manufacturer,"
                    "InternetGatewayDevice.DeviceInfo.ModelName,"
                    "InternetGatewayDevice.DeviceInfo.ProductClass,"
                    "InternetGatewayDevice.DeviceInfo.SerialNumber,"
                    "InternetGatewayDevice.DeviceInfo.SoftwareVersion,"
                    "InternetGatewayDevice.ManagementServer.ConnectionRequestURL,"
                    "Device.ManagementServer.ConnectionRequestURL,"
                    "VirtualParameters.OpticalPower,_lastInform,_registered")
            # Paginasi skip sampai halaman pendek (putaran
            # 324 E, pola faults putaran 190/212/311): satu
            # respons utuh menahan badan + JSON terurai +
            # daftar dict sekaligus dan armada di atas plafon
            # badan 32 MiB gagal total. Duplikat antarhalaman
            # (device berubah di tengah paginasi) dibuang per
            # _id; halaman penuh tanpa _id baru berarti
            # NBI/proxy mengabaikan skip dan himpunan tidak
            # terbukti lengkap; melewati plafon total juga
            # gagal transien jujur, bukan daftar parsial yang
            # menyamar utuh (pencocokan scope dan hitungan
            # status menilai daftar ini sebagai himpunan
            # lengkap).
            devices: list[dict] = []
            seen_ids: set[str] = set()
            skip = 0
            q = quote(json.dumps({}))
            while True:
                data = await self._request(
                    "GET", f"/devices/?query={q}&projection={proj}"
                    f"&limit={DEVICES_PAGE_SIZE}&skip={skip}")
                page = self._require_dict_list(data, "device list")
                new_ids = 0
                for device in page:
                    device_id = str(device.get("_id") or "")
                    if device_id and device_id in seen_ids:
                        continue
                    if device_id:
                        seen_ids.add(device_id)
                        new_ids += 1
                    devices.append(device)
                if len(devices) > MAX_DEVICES_TOTAL:
                    raise AcsError(
                        "GenieACS device pagination exceeds the "
                        f"{MAX_DEVICES_TOTAL} device limit; the "
                        "complete device set could not be read",
                        transient=True)
                if len(page) < DEVICES_PAGE_SIZE:
                    break
                if new_ids == 0:
                    raise AcsError(
                        "GenieACS device pagination is not "
                        "advancing: a full page with no new "
                        "devices",
                        transient=True)
                skip += DEVICES_PAGE_SIZE
            _store_devices_cache(key, devices)
            return devices

    # Proyeksi pohon WAN jalur derive: konstanta modul
    # WAN_PROJECTION di bawah kelas ini (tes mengganti kelas
    # klien dengan fake, jadi pemanggil membaca konstanta modul,
    # bukan atribut kelas).
    WAN_PROJECTION = WAN_PROJECTION

    async def get_device(self, device_id: str,
                         timeout: float = 10.0,
                         projection: str | None = None) -> dict | None:
        q = quote(json.dumps({"_id": device_id}))
        path = f"/devices/?query={q}"
        if projection:
            path += f"&projection={projection}"
        try:
            data = await self._request(
                "GET", path, timeout=timeout)
        except AcsError as exc:
            # 404 = device memang tidak ada (bukti bersih ketiadaan,
            # sama seperti array kosong); galat lain tetap galat.
            if exc.status == 404:
                return None
            raise
        # Array kosong = device memang tidak ada; bentuk lain adalah
        # balasan NBI rusak dan tidak boleh menyamar sebagai "device
        # belum terdaftar" (panel dan job ACS akan menyimpulkan ONU
        # tidak inform padahal ACS-nya yang tidak terbaca).
        rows = self._require_dict_list(data, "device")
        if not rows:
            return None
        # Baris wajib menunjuk device yang diminta (putaran 137 D1):
        # NBI/proxy rusak yang mengabaikan query _id mengembalikan
        # device lain, dan baris pertama apa adanya membuat panel
        # dan aksi ACS membaca/mengubah device pelanggan lain.
        # Pola yang sama dengan verifikasi payload _task dan OID
        # SNMP get: baris tak cocok adalah keadaan ACS tidak
        # diketahui, bukan device ini.
        for row in rows:
            if str(row.get("_id") or "") == str(device_id):
                return row
        raise AcsError(
            "GenieACS NBI response for the device does not point to the "
            "requested device; check the GenieACS service",
            transient=True)

    def serial_matches(self, serial: str, raw: dict | None) -> bool:
        """Device ACS ini benar milik serial number ONU tersebut?

        Serial device dibaca dari DeviceInfo.SerialNumber; _id GenieACS
        (OUI-ProductClass-Serial) jadi cadangan bila parameter belum
        terisi. Bentuk hex Huawei (alt_serial) ikut dicocokkan dua arah.
        Tanpa kecocokan serial penuh, id device tidak boleh dipercaya:
        sesudah replace ONU, device lama masih terdaftar di ACS dan
        aksi reboot/set-params tidak boleh mengenainya.
        """
        if not raw:
            return False
        want = {_clean_serial(serial)}
        alt = alt_serial(serial)
        if alt:
            want.add(_clean_serial(alt))
        want.discard("")
        if not want:
            return False
        for root in ("InternetGatewayDevice", "Device"):
            got = tree_get(raw, f"{root}.DeviceInfo.SerialNumber")
            if got:
                got_clean = _clean_serial(str(got))
                if got_clean in want or _clean_serial(alt_serial(str(got))) in want:
                    return True
                return False
        # ascii_upper, bukan upper() (putaran 666): segmen serial
        # ßHT... terlipat upper penuh menjadi SSHT... dan device
        # asing terverifikasi sebagai milik ONU lain.
        device_id = ascii_upper(str(raw.get("_id") or ""))
        # Kecocokan token persis pada segmen serial _id
        # (OUI-ProductClass-Serial), bukan substring bebas:
        # substring meloloskan serial yang lebih panjang yang
        # kebetulan memuat serial ONU ini (mis. serial "12345678"
        # di dalam "XX123456789"), dan id device itu dipakai
        # untuk aksi tulis ke perangkat pelanggan lain
        # (putaran 51). Segmen serial adalah sisa sesudah dua
        # pemisah pertama; _id tanpa pemisah dibandingkan utuh.
        # Bentuk yang tidak dikenali gagal tertutup (False).
        parts = device_id.split("-", 2)
        serial_segment = parts[2] if len(parts) == 3 else device_id
        return any(w and w == serial_segment for w in want)

    def pppoe_matches(self, pppoe_username: str | None,
                      raw: dict | None) -> bool:
        """Device ACS ini memegang username PPPoE ONU tersebut?

        Cadangan identitas ketiga sesudah serial dan IP manajemen:
        username PPPoE unik per pelanggan dan diketahui dari
        sinkron CLI, jadi kecocokan persis membuktikan device ini
        milik ONU yang sama walau serial pabriknya berbeda dan IP
        manajemennya belum tersimpan.
        """
        if not pppoe_username or not raw:
            return False
        # Hanya entri PPP yang dibaca: ringkasan penuh membangun
        # seluruh kartu per pencocokan (putaran 102 E).
        for entry in wan_entries(raw)["ppp"]:
            if entry.get("username") == pppoe_username:
                return True
        return False

    def pppoe_conflicts(self, pppoe_username: str | None,
                        raw: dict | None) -> bool:
        """Device ini terbukti milik pelanggan PPPoE lain?

        Kebalikan pppoe_matches yang hanya True pada bukti positif
        bertentangan: username PPPoE ONU diketahui, device
        memuat sekurang-kurangnya satu username PPP, dan tidak
        satu pun cocok. Device tanpa username termuat (belum
        di-refresh, WAN DHCP) tidak berkonflik: ketiadaan bukti
        bukan bukti kepemilikan lain. Dipakai cadangan IP
        manajemen: IP sewa DHCP bisa berpindah ke ONU lain sesudah
        device lama hilang dari ACS, dan satu-satunya device
        ber-host IP itu lalu adalah milik pelanggan lain; tanpa
        penolakan ini reboot/set-params panel ONU lama mengenai
        pelanggan yang salah.
        """
        if not pppoe_username or not raw:
            return False
        usernames = [entry.get("username")
                     for entry in wan_entries(raw)["ppp"]]
        usernames = [name for name in usernames if name]
        return bool(usernames) and pppoe_username not in usernames

    def ip_matches(self, mgmt_ip: str | None, raw: dict | None) -> bool:
        """Device ACS ini berada di IP manajemen ONU tersebut?

        Cadangan identitas untuk ONT yang serial pabriknya tidak
        berhubungan dengan serial GPON di OLT (terbukti live
        2026-12-05: F660 serial ZTENQCPG2G19054 untuk OLT serial
        ZTEGC18DB646). Host ConnectionRequestURL harus persis IP
        manajemen ONU dari sinkron OLT; IP manajemen unik per ONU
        di VLAN manajemen, jadi kecocokan host adalah bukti kuat.
        """
        wanted = canonical_ip(mgmt_ip)
        if wanted is None or not raw:
            return False
        for root in ("InternetGatewayDevice", "Device"):
            url = tree_get(raw, f"{root}.ManagementServer.ConnectionRequestURL")
            if url:
                return cr_url_host(url) == wanted
        return False

    # Batas waktu TOTAL satu pencarian device: tiap permintaan NBI
    # sendiri berbatas 10 detik, tetapi pencarian menjalankan
    # belasan permintaan berurutan (kandidat serial, dua akar
    # query, suffix, IP manajemen), jadi NBI yang menerima koneksi
    # tetapi tidak pernah menjawab menahan jalur pemanggil
    # (panel TR-069, resolusi job ACS) sampai dua menit lebih.
    # Pola yang sama dengan derive berbatas 2 detik di Detail ONU
    # (ea76f5a): pencarian yang kehabisan anggaran menjawab
    # AcsError sesaat (keadaan ACS tidak diketahui, job di-retry),
    # bukan None yang menyamar sebagai "belum terdaftar".
    FIND_DEVICE_BUDGET_S = 30.0

    # Memo raw terverifikasi pencarian terakhir (putaran 72 E):
    # find_device_id memverifikasi pohon kandidat sebelum
    # mengembalikan id-nya; pemanggil yang butuh pohon yang sama
    # (_verified_device) mengambilnya dari memo ini alih-alih
    # membayar get_device kedua. Memo per instance klien (satu
    # resolusi memakai satu klien), TTL pendek hanya menutup
    # rangkaian resolusi yang sama.
    _RAW_MEMO_TTL_S = 15.0

    def _memoize_raw(self, device_id: str, raw: dict) -> None:
        memo = getattr(self, "_raw_memo", None)
        if memo is None:
            memo = self._raw_memo = {}
        memo[device_id] = (time.monotonic(), raw)

    def verified_raw(self, device_id: str) -> dict | None:
        """Raw terverifikasi pencarian baru-baru ini, atau None."""
        memo = getattr(self, "_raw_memo", None) or {}
        entry = memo.get(device_id)
        if entry is None or time.monotonic() - entry[0] > self._RAW_MEMO_TTL_S:
            return None
        return entry[1]

    async def find_device_id(self, serial: str,
                             mgmt_ip: str | None = None,
                             pppoe_username: str | None = None,
                             budget_s: float | None = None,
                             allow_stale_refresh: bool = True) -> str | None:
        """Id device ACS milik serial/IP/PPPoE ini, terverifikasi.

        allow_stale_refresh False melewati cabang refresh subtree
        WAN device basi: cabang itu mengirim POST refreshObject ke
        hingga 15 CPE lain, efek samping tulis yang tidak boleh
        dipicu jalur GET panel (putaran 72 E). Jalur job dan derive
        tetap mengizinkannya.
        """
        serial = _clean_serial(serial)
        if not serial:
            return None
        budget = self.FIND_DEVICE_BUDGET_S if budget_s is None else budget_s
        deadline = time.monotonic() + max(budget, 0.0)

        def _remaining() -> float:
            left = deadline - time.monotonic()
            if left <= 0:
                exc = AcsError(
                    "GenieACS device search timed out; "
                    "ACS state is unknown, try again",
                    transient=True)
                # Penanda supaya penangkap galat strategi di bawah
                # meneruskan galat anggaran ini apa adanya, bukan
                # mencatatnya lalu melanjutkan strategi berikutnya
                # yang anggaran waktunya sudah habis juga.
                exc.budget_exceeded = True  # type: ignore[attr-defined]
                raise exc
            return min(left, 10.0)
        candidates = [serial]
        alt = alt_serial(serial)
        if alt and alt != serial:
            candidates.append(alt)
        # Varian huruf kecil untuk query $in eksak (putaran
        # 295): pohon ACS ber-SerialNumber huruf kecil tidak
        # cocok dengan kandidat upper; cadangan suffix tetap
        # menutup bentuk campuran huruf.
        candidates += [c.lower() for c in list(candidates)
                       if c.lower() != c]
        # Kejujuran pencarian (putaran 52): kegagalan satu strategi
        # karena NBI rusak (transport/5xx/bentuk balasan tak dikenal)
        # dicatat, strategi cadangan tetap dicoba, dan device yang
        # terverifikasi dari strategi mana pun tetap menang. Tetapi
        # pencarian yang berakhir tanpa temuan PADAHAL ada strategi
        # yang tidak terbaca bukanlah bukti "belum terdaftar":
        # galatnya diteruskan supaya panel/job menjawab ACS tidak
        # terbaca dan job di-retry, bukan menyimpulkan ONU belum
        # inform. Bukti bersih tidak ditemukan adalah 404 ambil
        # langsung, daftar query kosong, dan kandidat yang serial/IP
        # penuhnya terbukti bukan milik ONU ini.
        search_error: AcsError | None = None

        def _note_error(exc: AcsError) -> None:
            nonlocal search_error
            if search_error is None or (
                    exc.transient and not search_error.transient):
                search_error = exc

        async def _query_rows(path: str, what: str) -> list[dict]:
            try:
                data = await self._request(
                    "GET", path, timeout=_remaining())
                return self._require_dict_list(data, what)
            except AcsError as exc:
                if getattr(exc, "budget_exceeded", False):
                    raise
                _note_error(exc)
                return []

        async def _verified_raw(device_id: str) -> dict | None:
            try:
                return await self.get_device(
                    device_id, timeout=_remaining())
            except AcsError as exc:
                if getattr(exc, "budget_exceeded", False):
                    raise
                _note_error(exc)
                return None

        # Fase serial satu query gabungan (putaran 72 E): bentuk
        # lama menembak get_device(serial) per kandidat (query
        # _id == serial polos, yang tidak pernah cocok karena _id
        # GenieACS berbentuk OUI-ProductClass-Serial) lalu query
        # SerialNumber per kandidat per akar, sampai 6 GET sebelum
        # cadangan suffix. Satu query $or atas kedua akar dengan
        # $in kandidat menggantikannya; kasus SerialNumber belum
        # terisi tetap ditutup cadangan suffix di bawah. Hasil
        # query projection hanya membawa _id: verifikasi serial
        # penuh device-nya sebelum dipercaya, sama seperti jalur
        # suffix. Query SerialNumber seharusnya eksak, tetapi
        # jawaban ACS tidak boleh dipercaya buta untuk aksi tulis
        # ke perangkat.
        serial_q = quote(json.dumps({"$or": [
            {f"{root}.DeviceInfo.SerialNumber._value":
                 {"$in": candidates}}
            for root in ("InternetGatewayDevice", "Device")]}))
        def _serial_rank(raw: dict) -> int:
            # Kecocokan serial langsung mengalahkan bentuk alt.
            rank = 2
            for root in ("InternetGatewayDevice", "Device"):
                got = tree_get(raw, f"{root}.DeviceInfo.SerialNumber")
                if not got:
                    continue
                got_clean = _clean_serial(str(got))
                if got_clean == serial:
                    return 0
                if got_clean in candidates\
                        or _clean_serial(alt_serial(str(got))) == serial:
                    rank = min(rank, 1)
            return rank

        verified: list[tuple[int, str, dict]] = []
        for row in await _query_rows(
                f"/devices/?query={serial_q}&projection=_id",
                "serial search"):
            candidate = str(row.get("_id") or "")
            if not candidate:
                continue
            raw = await _verified_raw(candidate)
            if raw is None or not self.serial_matches(serial, raw):
                continue
            verified.append((_serial_rank(raw), candidate, raw))
        picked = _pick_verified_device(verified)
        if picked is not None:
            self._memoize_raw(picked[0], picked[1])
            return picked[0]
        # Cadangan terakhir: kandidat dari 8 karakter ekor nomor seri
        # pada _id, tetapi kandidat hanya diterima sesudah serial penuh
        # device terbukti cocok. Kecocokan substring saja bisa mengenai
        # device pelanggan lain yang ekor serialnya sama. Kegagalan
        # jalur suffix tidak menutup cadangan IP manajemen di bawah.
        suffix = serial[-8:].upper()
        suffix_verified: list[tuple[int, str, dict]] = []
        for dev in await _query_rows("/devices/?projection=_id", "device list"):
            candidate = str(dev.get("_id", ""))
            if candidate and suffix in candidate.upper():
                raw = await _verified_raw(candidate)
                if raw is not None and self.serial_matches(serial, raw):
                    suffix_verified.append(
                        (_serial_rank(raw), candidate, raw))
        picked = _pick_verified_device(suffix_verified)
        if picked is not None:
            self._memoize_raw(picked[0], picked[1])
            return picked[0]
        # Cadangan IP manajemen: serial pabrik sebagian ONT (ZTE
        # F660) tidak berhubungan dengan serial GPON, jadi pencarian
        # serial tidak akan pernah menemukan device-nya. Host
        # ConnectionRequestURL device harus persis IP manajemen ONU.
        if mgmt_ip:
            # Kumpulkan SEMUA device ber-host IP manajemen ini:
            # alamat manajemen privat bisa dipakai ulang antar-OLT,
            # jadi dua device ber-IP sama berarti bukti IP tidak
            # lagi menentukan satu device. Memilih yang pertama
            # bisa mengarahkan reboot/set-params ke pelanggan lain;
            # ambigu dijawab None (panel jujur belum terdaftar).
            ip_found: list[tuple[str, dict]] = []
            # Regex kandidat: IP di-escape (titik IPv4 bukan
            # wildcard) dan kurung siku IPv6 opsional; verifikasi
            # akhir tetap ip_matches atas host kanonis, regex ini
            # hanya menyaring kandidat.
            q = quote(json.dumps({"$or": [
                {f"{root}.ManagementServer.ConnectionRequestURL._value":
                     {"$regex": rf"://\[?{re.escape(str(mgmt_ip))}[\]:/]"}}
                for root in ("InternetGatewayDevice", "Device")]}))
            rows = await _query_rows(
                f"/devices/?query={q}&projection=_id", "management IP search")
            for dev in rows:
                candidate = str(dev.get("_id") or "")
                if not candidate\
                        or candidate in [c for c, _r in ip_found]:
                    continue
                raw = await _verified_raw(candidate)
                if raw is None or not self.ip_matches(mgmt_ip, raw)\
                        or self.pppoe_conflicts(pppoe_username, raw):
                    continue
                # Penguatan bukti (sisa D2 putaran 77): kandidat
                # lolos hanya karena pohonnya belum memuat nama
                # pengguna PPP apa pun, padahal nama pengguna ONU
                # diketahui. Device pelanggan lain pada IP sewa
                # yang berpindah tampak persis seperti itu sebelum
                # subtree WAN-nya pernah di-refresh. Muat subtree
                # WAN sekali lalu nilai ulang: nama pengguna yang
                # kini terbaca dan berkonflik menolak kandidat,
                # yang cocok atau tetap tidak terbaca (WAN DHCP
                # sungguhan) menerima seperti sebelumnya. Refresh
                # gagal bukan bukti apa pun: kandidat dinilai dari
                # pohon semula, perilaku lama dipertahankan.
                # Jalur GET panel (allow_stale_refresh False) tidak
                # memicu refresh ke CPE pelanggan lain.
                if pppoe_username and allow_stale_refresh\
                        and isinstance(raw.get("InternetGatewayDevice"), dict)\
                        and not any(
                            e.get("username")
                            for e in wan_entries(raw)["ppp"]):
                    try:
                        await self.refresh(
                            candidate, "InternetGatewayDevice.WANDevice",
                            timeout=_remaining())
                    except AcsError as exc:
                        if getattr(exc, "budget_exceeded", False):
                            raise
                    else:
                        fresh = await _verified_raw(candidate)
                        if fresh is not None:
                            if not self.ip_matches(mgmt_ip, fresh)\
                                    or self.pppoe_conflicts(
                                        pppoe_username, fresh):
                                continue
                            raw = fresh
                ip_found.append((candidate, raw))
            if len(ip_found) == 1:
                self._memoize_raw(ip_found[0][0], ip_found[0][1])
                return ip_found[0][0]
        # Cadangan nama pengguna PPPoE: serial pabrik tidak
        # berhubungan dan IP manajemen belum tersimpan (id device
        # terhapus + IP sewa DHCP belum terderive, kasus ONU 621
        # 2026-12-05) membuat dua cadangan di atas tidak pernah
        # menemukan device-nya. Nama pengguna PPPoE unik per
        # pelanggan dan diketahui dari sinkron CLI, jadi kecocokan
        # tunggal adalah bukti identitas yang kuat; ambigu dijawab
        # None sama seperti cadangan IP.
        if pppoe_username:
            # Sembilan path Username dalam satu query $or (putaran
            # 72 E): bentuk lama menembak 9 GET berurutan untuk
            # himpunan kandidat yang sama.
            q = quote(json.dumps({"$or": [
                {"InternetGatewayDevice.WANDevice.1"
                 f".WANConnectionDevice.{wcd}"
                 f".WANPPPConnection.{idx}.Username._value":
                     pppoe_username}
                for wcd in (1, 2, 3) for idx in (1, 2, 3)]}))
            user_candidates: list[str] = []
            for dev in await _query_rows(
                    f"/devices/?query={q}&projection=_id",
                    "PPPoE username search"):
                candidate = str(dev.get("_id") or "")
                if candidate and candidate not in user_candidates:
                    user_candidates.append(candidate)
            if len(user_candidates) == 1:
                candidate = user_candidates[0]
                # Query di atas mencocokkan Username TERSIMPAN di
                # pohon ACS: pohon basi CPE lama yang nama
                # penggunanya sudah berpindah pemilik tetap lolos
                # query, dan id-nya dipakai aksi tulis ke perangkat
                # pelanggan lain (dugaan warisan putaran 113). Pada
                # jalur yang mengizinkan refresh (job/derive/push,
                # yaitu jalur yang bisa menulis atau mengikat
                # device), kandidat hanya diterima dengan bukti
                # positif segar (putaran 266 D6): refresh subtree
                # WAN harus benar-benar tereksekusi di CPE (bukan
                # hanya terantre) dan pohon sesudahnya memuat nama
                # pengguna ini. Refresh terantre/gagal atau pohon
                # segar tanpa nama pengguna terbaca adalah keadaan
                # tidak diketahui, bukan bukti kepemilikan: pohon
                # tersimpan yang cocok persis adalah pohon basi
                # yang dicurigai. Jalur GET panel
                # (allow_stale_refresh False) tidak memicu refresh
                # ke CPE dan menerima kandidat apa adanya untuk
                # tampilan.
                if allow_stale_refresh:
                    # Penolakan kandidat dibedakan (269 D1):
                    # pohon segar yang membuktikan username
                    # pelanggan lain (konflik) adalah bukti
                    # bersih bukan milik ONU ini -> None jujur.
                    # Refresh terantre/gagal, pohon tidak
                    # terbaca, atau pohon segar tanpa username
                    # terbaca adalah keadaan TIDAK DIKETAHUI:
                    # dicatat sebagai search_error transient
                    # supaya pemanggil tulis me-retry dan
                    # delete-device tidak sukses palsu, bukan
                    # runtuh menjadi "belum terdaftar"
                    # permanen (CPE F660 offline persis di
                    # keadaan ini).
                    def _unknown_candidate() -> None:
                        _note_error(AcsError(
                            "PPPoE candidate device could not be "
                            "verified yet (refresh not executed or "
                            "username unreadable); retry after the "
                            "CPE informs",
                            transient=True))

                    try:
                        queued = await self.refresh(
                            candidate, "InternetGatewayDevice.WANDevice",
                            timeout=_remaining())
                    except AcsError as exc:
                        if getattr(exc, "budget_exceeded", False):
                            raise
                        _unknown_candidate()
                        candidate = ""
                    else:
                        if queued:
                            _unknown_candidate()
                            candidate = ""
                        else:
                            fresh = await _verified_raw(candidate)
                            if fresh is not None and self.pppoe_matches(
                                    pppoe_username, fresh):
                                self._memoize_raw(candidate, fresh)
                            elif fresh is not None and \
                                    self.pppoe_conflicts(
                                        pppoe_username, fresh):
                                # Terbukti milik pelanggan lain:
                                # jangan kembalikan id-nya, dan
                                # ini bukti bersih, bukan galat.
                                candidate = ""
                            else:
                                _unknown_candidate()
                                candidate = ""
                if candidate:
                    return candidate
            if not user_candidates and allow_stale_refresh:
                # Pohon device lama bisa belum memuat Username
                # (parameter belum pernah di-refresh, kasus F660
                # ONU 621): query di atas tidak menemukannya.
                # Device yang koneksi PPP-nya terbaca (IP eksternal
                # ada) tetapi Username-nya belum termuat di-refresh
                # subtree WAN-nya sekali (maks 15 device; terukur
                # 12 device basi di ACS produksi 2026-12-05), lalu
                # Username dibaca ulang dari pohon penuhnya.
                proj_paths = []
                for wcd in (1, 2):
                    for idx in (1, 2):
                        base = ("InternetGatewayDevice.WANDevice.1"
                                f".WANConnectionDevice.{wcd}"
                                f".WANPPPConnection.{idx}")
                        proj_paths += [f"{base}.Username",
                                       f"{base}.ExternalIPAddress"]
                rows = await _query_rows(
                    "/devices/?projection=_id," + ",".join(proj_paths),
                    "device list for username refresh")
                stale: list[str] = []
                for dev in rows:
                    candidate = str(dev.get("_id") or "")
                    if not candidate:
                        continue
                    # Pemindaian basi hanya membaca username/IP
                    # eksternal PPP dari proyeksi ramping: ringkasan
                    # penuh per device daftar adalah kerja sia-sia
                    # (putaran 102 E).
                    ppp = wan_entries(dev)["ppp"]
                    if any(e.get("external_ip") for e in ppp) and\
                            not any(e.get("username") for e in ppp):
                        stale.append(candidate)
                matched: list[tuple[str, dict]] = []
                for candidate in stale[:15]:
                    # Timeout refresh mengikuti sisa anggaran
                    # pencarian: bentuk lama memakai timeout task
                    # baku 15 detik tanpa sisa anggaran, jadi satu
                    # refresh bisa melewati anggaran pemanggil
                    # (panel 8 detik) belasan detik. _remaining
                    # melempar galat anggaran yang diteruskan apa
                    # adanya, bukan ditelan sebagai kegagalan
                    # refresh biasa.
                    timeout = _remaining()
                    try:
                        await self.refresh(
                            candidate, "InternetGatewayDevice.WANDevice",
                            timeout=timeout)
                    except AcsError:
                        continue
                    raw = await _verified_raw(candidate)
                    if raw is not None and self.pppoe_matches(
                            pppoe_username, raw):
                        matched.append((candidate, raw))
                if len(matched) == 1:
                    self._memoize_raw(matched[0][0], matched[0][1])
                    return matched[0][0]
        if search_error is not None:
            raise search_error
        return None

    # Kode fault CWMP yang layak di-retry dengan payload yang sama:
    # 9001 request denied dan 9004 resources exceeded bisa sembuh
    # sendiri, 9002 internal error perangkat sesaat. Kode lain
    # (9000/9003/9005/9006/9007/9008/9009) deterministik untuk
    # payload ini; kode hilang/tak dikenal diperlakukan sesaat
    # karena keadaannya tidak diketahui, bukan terbukti ditolak.
    _FAULT_TRANSIENT_CODES = frozenset({"9001", "9002", "9004"})
    _FAULT_DETERMINISTIC_CODES = frozenset(
        {"9000", "9003", "9005", "9006", "9007", "9008", "9009"})

    async def _task_fault(self, device_id: str,
                          task_id: str) -> dict | None:
        """Fault task ini di ACS, atau None bila tidak ada.

        GenieACS menjawab task yang fault di sesi connection
        request dengan HTTP 202 "Task faulted", status yang sama
        dengan task terantre biasa: tanpa pemeriksaan fault ini,
        penolakan deterministik device (9007 nilai tidak sah,
        terbukti banyak di ACS produksi) terbaca "terantre menunggu
        inform berikutnya" dan job sukses palsu. Fault task
        tercatat ber-_id "{device}:task_{task_id}" (semantik NBI
        GenieACS). Daftar fault tidak terbaca bukan bukti tidak
        ada fault: galat diteruskan sebagai AcsError sesaat.
        """
        q = quote(json.dumps({"_id": f"{device_id}:task_{task_id}"}))
        data = await self._request("GET", f"/faults/?query={q}")
        rows = self._require_dict_list(data, "fault task")
        if not rows:
            return None
        # Fault wajib menunjuk task ini (putaran 137 D1, pasangan
        # verifikasi get_device): fault task lain yang lolos query
        # rusak menutup job ini dengan kode fault yang bukan
        # miliknya, termasuk penolakan deterministik palsu.
        want = f"{device_id}:task_{task_id}"
        for row in rows:
            if str(row.get("_id") or "") == want:
                return row
        raise AcsError(
            "GenieACS NBI response for the fault task does not point to the "
            "submitted task; check the GenieACS service",
            transient=True)

    async def _task_still_pending(self, task_id: str) -> bool:
        """Task ini masih ada di queue ACS?

        GenieACS menghapus task yang sudah tereksekusi; task yang
        masih tercatat sesudah sesi connection request berakhir
        berarti sesi itu berakhir tanpa mengeksekusinya (device
        putus di tengah sesi sebelum RPC task ini), jadi HTTP 200
        saja bukan bukti terkirim. Daftar tidak terbaca bukan
        bukti task sudah jalan: galat diteruskan sesaat.
        """
        q = quote(json.dumps({"_id": task_id}))
        data = await self._request("GET", f"/tasks/?query={q}")
        rows = self._require_dict_list(data, "status task")
        if any(str(r.get("_id")) == str(task_id) for r in rows):
            return True
        if rows:
            # Baris ada tetapi tidak ada yang menunjuk task ini
            # (pola verifikasi _task_fault/_has_pending_task):
            # NBI/proxy yang mengabaikan query menjawab daftar
            # task lain, dan membacanya sebagai "task ini sudah
            # tereksekusi" membuat balasan rusak menyamar sebagai
            # bukti perintah terkirim pada jalur HTTP 200
            # (putaran 146 D2). Keadaan ACS tidak diketahui.
            raise AcsError(
                "GenieACS NBI response for task status does not "
                "point to the submitted task; check the "
                "GenieACS", transient=True)
        return False

    async def _task(self, device_id: str, task: dict, timeout: float = 15.0) -> bool:
        """Kirim task; kembalikan True bila task hanya TERANTRE.

        NBI GenieACS menjawab 202 bila connection request tidak
        menghasilkan sesi (device tidak menjawab) dan task baru
        menunggu inform berikutnya; 200 berarti task tereksekusi
        dalam sesi itu. Keduanya bukan kegagalan, tetapi hanya 200
        yang boleh dilaporkan sebagai perintah terkirim.

        202 juga jawaban untuk task yang FAULT di sesi ("Task
        faulted"): hasil akhir diverifikasi ke fault task dan
        keberadaan task di queue, bukan hanya status HTTP.
        Fault deterministik menjadi AcsError permanen ber-fault_code,
        fault sesaat menjadi AcsError transient, task 200 yang
        masih terantre dibaca terantre (True).
        """
        status, payload = await self._request_status(
            "POST",
            f"/devices/{quote(device_id, safe='')}/tasks?connection_request",
            task, timeout=timeout)
        # Hanya 200/202 berobjek task yang membuktikan task diterima
        # NBI: 204 kosong, 201 JSON bukan task, atau 200 HTML dari
        # proxy/layanan lain di port NBI sebelumnya dibaca terkirim
        # dan jalur WAN menulis DB seolah perangkat berubah
        # (putaran 107 D3). Bentuk tak dikenal adalah keadaan ACS
        # tidak diketahui (transient), bukan sukses.
        if status not in (200, 202) or not isinstance(payload, dict)\
                or not isinstance(payload.get("_id"), str)\
                or not payload["_id"].strip():
            raise AcsError(
                "GenieACS NBI response for task creation has an "
                "unrecognized format; check the GenieACS service",
                transient=True, status=status)
        if "name" in payload and payload.get("name") != task.get("name"):
            raise AcsError(
                "GenieACS NBI response for task creation does not "
                "point to the submitted task; check the GenieACS service",
                transient=True, status=status)
        if "device" in payload and payload.get("device") != device_id:
            raise AcsError(
                "GenieACS NBI response for task creation points to a "
                "different device; check the GenieACS service",
                transient=True, status=status)
        task_id = payload["_id"]
        if status == 200:
            # Pemeriksaan fault dan antrean independen (keduanya
            # GET baca atas task yang sama): jalankan sejajar,
            # bukan dua round trip berurutan per task terkirim
            # (putaran 111 E). Prioritas penilaian tidak berubah:
            # fault (atau kegagalan membaca fault) dinilai lebih
            # dulu, kegagalan membaca antrean hanya dinilai bila
            # fault terbaca bersih, sama seperti urutan lama.
            fault, pending = await asyncio.gather(
                self._task_fault(device_id, task_id),
                self._task_still_pending(task_id),
                return_exceptions=True)
            if isinstance(fault, BaseException):
                raise fault
            if fault is None and isinstance(pending, BaseException):
                raise pending
        else:
            fault = await self._task_fault(device_id, task_id)
            pending = True
        if fault is not None:
            # Hanya kode CWMP kanonis 9000-9009 (str/int ACS) yang
            # diakui (putaran 354 D): bentuk lama str(...).isdigit()
            # membaca digit Unicode dan angka di luar daftar CWMP
            # sebagai penolakan deterministik permanen, dan
            # menggemakan kode malformed (objek/teks bebas/raksasa
            # dari pohon ACS rusak, bisa berbenih kredensial) ke
            # pesan galat dan fault_code. Kode tak dikenal adalah
            # keadaan tidak diketahui: sesaat, tanpa gema mentah.
            raw_code = fault.get("code")
            code = str(raw_code).strip() if isinstance(
                raw_code, (str, int)) and not isinstance(
                raw_code, bool) else ""
            if code not in (self._FAULT_TRANSIENT_CODES
                            | self._FAULT_DETERMINISTIC_CODES):
                code = ""
            from app.drivers.errors import redact_secrets

            # Redaksi mendahului pemotongan (putaran 152 D1, pola
            # _bounded_raw log aktivitas): potongan 200 yang jatuh
            # di tengah frasa rahasia terkuotasi tidak boleh
            # meninggalkan kata sesudah kata pertamanya.
            detail = redact_secrets(
                str(fault.get("message") or "").strip())[:200]

            raise AcsError(
                f"Task {task.get('name')} faulted on the device"
                + (f" (code {code})" if code else "")
                + (f": {detail}" if detail else ""),
                transient=code not in self._FAULT_DETERMINISTIC_CODES,
                status=status, fault_code=code or None)
        if status == 202:
            return True
        # 200 tetapi task masih di antrean: sesi berakhir tanpa
        # mengeksekusi task ini, jadi belum terkirim.
        return pending

    async def set_params(self, device_id: str, param_values: dict,
                         timeout: float = 15.0):
        """param_values: {path: (value, xsd_type)} dalam satu task.

        Task identik yang masih pending tidak diduplikat (putaran
        387, pola reboot/addObject putaran 38/74): ONU yang tidak
        inform membuat setiap retry job mengantrekan salinan task
        yang sama, dan antrean ACS membengkak tanpa pernah
        tereksekusi (terbukti live 31 task pending untuk satu ONU
        test). Task identik hanya dipakai ulang bila tidak ada
        task pending LEBIH BARU yang menulis path yang sama dengan
        nilai berbeda: tanpa syarat itu nilai lama yang dipakai
        ulang kalah oleh penulisan baru di antrean, tetapi job ini
        mengaku nilainya yang terpasang. Daftar pending tidak
        terbaca diteruskan sebagai AcsError sesaat (pola
        _has_pending_task), bukan lanjut kirim duplikat.
        """
        values = [[path, val, typ] for path, (val, typ) in param_values.items()]

        def _norm(rows) -> tuple | None:
            if not isinstance(rows, list):
                return None
            out = []
            for row in rows:
                if not isinstance(row, (list, tuple)) or len(row) != 3:
                    return None
                path, val, typ = row
                # bool dan int dibedakan eksplisit: 1 == True di
                # Python, padahal Enable=1 dan Enable=true bukan
                # task yang sama.
                out.append((str(path), type(val).__name__, val, str(typ)))
            return tuple(sorted(out, key=lambda r: r[0]))

        wanted = _norm(values)
        pending = await self.pending_tasks(device_id)
        for index, task in enumerate(pending):
            if task.get("name") != "setParameterValues" \
                    or _norm(task.get("parameterValues")) != wanted:
                continue
            wanted_paths = {row[0] for row in wanted}
            superseded = False
            for later in pending[index + 1:]:
                if later.get("name") != "setParameterValues":
                    continue
                later_rows = _norm(later.get("parameterValues"))
                if later_rows and any(
                        row[0] in wanted_paths for row in later_rows):
                    superseded = True
                    break
            if not superseded:
                return True
        return await self._task(
            device_id,
            {"name": "setParameterValues", "parameterValues": values},
            timeout=timeout)

    async def _has_pending_task(self, device_id: str, name: str,
                                object_name: str | None = None) -> bool:
        """True bila task bernama sama sudah terantre untuk device ini.

        Penjaga idempotensi reboot/reset pabrik (putaran 38): POST
        task yang timeout di sisi klien bisa saja sudah diterima NBI
        (task dibuat sebelum connection request menunggu sesi), dan
        retry job lalu membuat task kedua yang sama. Untuk reset
        pabrik, task kedua yang terantre akan mengeksekusi reset lagi
        sesudah device inform kembali dan bisa menghapus
        konfigurasi yang baru dipasang sesudah reset pertama. Daftar
        task pending adalah bukti server-side-nya. Daftar tidak
        terbaca BUKAN bukti tidak ada duplikat: menjawab False di
        sana membuat retry mengirim reset kedua tepat pada keadaan
        NBI sedang bermasalah. Galat diteruskan sebagai AcsError
        sesaat supaya job dicoba lagi, bukan lanjut kirim.

        `object_name` menyempitkan kecocokan ke task addObject untuk
        objek yang sama (putaran 74): task addObject PortMapping
        yang masih terantre tidak boleh membuat addObject Rule ACL
        ikut tertahan, dan sebaliknya.
        """
        mine = await self.pending_tasks(device_id)
        return any(t.get("name") == name
                   and (object_name is None
                        or t.get("objectName") == object_name)
                   for t in mine)

    async def pending_tasks(self, device_id: str) -> list[dict]:
        """Task yang masih terantre di ACS untuk device ini.

        Satu-satunya pembaca daftar task pending (putaran 387):
        penjaga idempotensi _has_pending_task, dedupe set_params,
        dan penantian terkurasnya antrean di job set-params semua
        menilai daftar yang sama dengan verifikasi identitas yang
        sama, bukan tiga salinan query yang bisa menyimpang.
        """
        q = quote(json.dumps({"device": device_id}))
        data = await self._request("GET", f"/tasks/?query={q}")
        # Entri bukan objek adalah balasan tidak dikenal, bukan
        # bukti tidak ada task pending: melewatkannya membuat
        # retry reset pabrik mengirim task kedua (putaran 104
        # D15), bertentangan dengan docstring fungsi ini.
        data = self._require_dict_list(data, "task list")
        # Baris wajib menunjuk device ini (putaran 140 D1, pola
        # verifikasi identitas D137-1): NBI/proxy rusak yang
        # mengabaikan query device membuat task reboot device
        # lain terbaca "sudah terantre" untuk device ini, sehingga
        # reboot() mengaku terantre tanpa mengirim task dan
        # add_object_once tertahan selamanya. Baris ada tetapi
        # tidak ada yang menunjuk device ini berarti query
        # diabaikan: keadaan ACS tidak diketahui (sesaat), bukan
        # bukti tidak ada task pending.
        mine = [t for t in data
                if str(t.get("device") or "") == str(device_id)]
        if data and not mine:
            raise AcsError(
                "GenieACS NBI response for the task list does not "
                "point to the requested device; check the "
                "GenieACS", transient=True)
        return mine

    async def add_object_once(self, device_id: str,
                              object_name: str) -> str:
        """addObject tanpa duplikat antre: "sent", "queued", "pending".

        Alur multi-langkah (buat instance lalu isi fieldnya) tidak
        boleh mengantrekan addObject kedua selagi yang pertama
        belum tereksekusi: inform berikutnya membuat instance
        yatim ganda. "pending" berarti task yang sama sudah ada di
        queue ACS; pemanggil menunggu lewat retry job, bukan
        mengirim task baru.
        """
        if await self._has_pending_task(device_id, "addObject",
                                        object_name):
            return "pending"
        queued = await self.add_object(device_id, object_name)
        return "queued" if queued else "sent"

    async def reboot(self, device_id: str):
        if await self._has_pending_task(device_id, "reboot"):
            return True
        return await self._task(device_id, {"name": "reboot"})

    async def factory_reset(self, device_id: str):
        if await self._has_pending_task(device_id, "factoryReset"):
            return True
        return await self._task(device_id, {"name": "factoryReset"})

    async def refresh(self, device_id: str, object_name: str = "",
                      timeout: float = 45.0):
        # 45 detik setoken add/delete_object dan set_params:
        # POST task ?connection_request menunggu sesi CPE
        # mengeksekusi refreshObject, dan pemindaian subtree
        # besar di perangkat bisa melewati 15 detik (terukur
        # LANDevice.1 FiberHome ONU 1701 22,4 detik 2026-12-09;
        # batas 15 detik lama menjawab ReadTimeout dan job
        # refresh gagal walau ACS dan perangkat sehat).
        return await self._task(
            device_id, {"name": "refreshObject", "objectName": object_name},
            timeout=timeout)

    async def refresh_interfaces(self, device_id: str):
        return await self._task(
            device_id,
            {"name": "refreshObject",
             "objectName": "InternetGatewayDevice.WANDevice"},
            timeout=45.0)

    async def add_object(self, device_id: str, object_name: str):
        _require_igd_path(object_name, allow_object=True)
        return await self._task(
            device_id, {"name": "addObject", "objectName": object_name},
            timeout=45.0)

    async def delete_object(self, device_id: str, object_name: str):
        _require_igd_path(object_name, allow_instance=True)
        try:
            return await self._task(
                device_id, {"name": "deleteObject", "objectName": object_name},
                timeout=45.0)
        except AcsError as exc:
            # Fault 9005 pada DeleteObject berarti nama objek
            # tidak sah di perangkat: biasanya instance target
            # memang tidak ada (tujuan hapus tercapai, mis.
            # percobaan sebelumnya menghapusnya tetapi
            # responsnya hilang), tetapi sebagian firmware
            # menjawab 9005 juga untuk instance yang ada namun
            # tidak bisa dihapus lewat DeleteObject. Menerima
            # 9005 tanpa verifikasi membuat job mengaku
            # terhapus padahal aturan ACL/port mapping masih
            # aktif (269 D3). Buktikan ketiadaan instance dari
            # pohon segar: masih ada berarti gagal jujur,
            # tidak terbaca berarti transient.
            if getattr(exc, "fault_code", None) == "9005":
                parent = object_name.rsplit(".", 1)[0]
                queued = await self.refresh(device_id, parent)
                if queued:
                    raise AcsError(
                        "DeleteObject answered 9005 but the "
                        "instance could not be verified absent "
                        "yet (refresh queued); retry after the "
                        "CPE informs", transient=True) from exc
                raw = await self.get_device(device_id)
                if raw is None:
                    raise AcsError(
                        "DeleteObject answered 9005 but the "
                        "device tree could not be read to verify "
                        "the instance is gone",
                        transient=True) from exc
                if _instance_present(raw, object_name):
                    raise AcsError(
                        "Device answered 9005 to DeleteObject "
                        "but the instance still exists; it was "
                        "not deleted") from exc
                return False
            raise

    async def delete_device(self, device_id: str):
        try:
            return await self._request(
                "DELETE", f"/devices/{quote(device_id, safe='')}")
        except AcsError as exc:
            # 404 = device sudah tidak ada: tujuan DELETE tercapai
            # (terhapus di antara verifikasi dan DELETE, atau
            # DELETE pertama berhasil tetapi responsnya hilang dan
            # job di-retry). Bukan kegagalan permanen (putaran 83).
            if exc.status == 404:
                return ""
            raise

    async def faults(self, limit: int | None = 50,
                     device_ids=None) -> list[dict]:
        # Cache berbagi antar-limit dengan TTL yang sama seperti
        # daftar device (E-01, diperluas putaran 57): halaman
        # Settings TR-069 memuat status dan daftar faults dalam
        # jendela polling yang sama, dan cache per-limit lama
        # mengunduh daftar yang sama dua kali.
        # Unduhan kini dipaginasi skip sampai halaman pendek
        # (putaran 190): bentuk lama mengambil satu awalan
        # sebesar limit pemanggil (5000), jadi total fault di
        # atas plafon itu membuat hitungan status kurang diam-
        # diam dan fault terbaru di luar awalan urutan NBI
        # mentah tidak pernah tampil walau pemanggil sudah
        # mengurutkan menurun sebelum memotong. limit=None
        # berarti himpunan lengkap; limit angka dilayani awalan
        # daftar lengkap yang sama (urutan NBI mentah, bukan
        # terbaru: pemanggil yang menampilkan "terbaru" wajib
        # meminta himpunan lengkap lalu mengurutkan sendiri,
        # pola list_faults). Duplikat antarhalaman (fault
        # berubah di tengah paginasi) dibuang per _id.
        # device_ids membatasi query NBI ke device itu ($in, pola
        # yang sama dengan query serial): paginasi berlaku atas
        # himpunan ter-scope, bukan himpunan global, sehingga
        # fault ter-scope sesudah 1000 fault tenant lain tetap
        # terlihat. Kegagalan NBI tidak di-cache dan tidak
        # diganti daftar kosong atau data basi: AcsError
        # diteruskan supaya pemanggil menandai ACS tidak
        # terjangkau secara jujur.
        limit_int = None if limit is None else int(limit)
        device_key = (frozenset(str(d) for d in device_ids)
                      if device_ids is not None else None)
        key = (self._base,
               id(self._transport) if self._transport else None,
               device_key)
        entry = _faults_cache.get(key)
        if entry is not None\
                and time.monotonic() - entry[0] <= DEVICES_CACHE_TTL_S:
            return list(entry[1]) if limit_int is None\
                else entry[1][:limit_int]
        async with _faults_lock(key):
            entry = _faults_cache.get(key)
            if entry is not None\
                    and time.monotonic() - entry[0] <= DEVICES_CACHE_TTL_S:
                return list(entry[1]) if limit_int is None\
                    else entry[1][:limit_int]
            query = ({"device": {"$in": sorted(device_key)}}
                     if device_key is not None else {})
            q = quote(json.dumps(query))
            faults: list[dict] = []
            seen_ids: set[str] = set()
            skip = 0
            while True:
                data = await self._request(
                    "GET", f"/faults/?query={q}"
                    f"&limit={FAULTS_PAGE_SIZE}&skip={skip}")
                page = self._require_dict_list(data, "fault list")
                new_ids = 0
                for fault in page:
                    fault_id = str(fault.get("_id") or "")
                    if fault_id and fault_id in seen_ids:
                        continue
                    if fault_id:
                        seen_ids.add(fault_id)
                        new_ids += 1
                    faults.append(fault)
                if len(faults) > MAX_FAULTS_TOTAL:
                    # Plafon total (putaran 311 C1): halaman
                    # terus maju ber-_id baru melewati batas
                    # wajar armada; himpunan tidak terbukti
                    # lengkap dan daftar parsial tidak boleh
                    # menyamar sebagai himpunan utuh.
                    raise AcsError(
                        "GenieACS fault pagination exceeds the "
                        f"{MAX_FAULTS_TOTAL} fault limit; the "
                        "complete fault set could not be read",
                        transient=True)
                if len(page) < FAULTS_PAGE_SIZE:
                    break
                if new_ids == 0:
                    # Halaman penuh tanpa satu pun _id baru:
                    # NBI/proxy mengabaikan skip (model ancaman
                    # penjaga query-diabaikan 137 D1/140 D1/D2)
                    # dan halaman yang sama kembali selamanya.
                    # Syarat berhenti lama hanya ukuran halaman,
                    # jadi loop menghantam NBI tanpa ujung dan
                    # cache tidak pernah terisi (putaran 212 D3).
                    # Himpunan tidak terbukti lengkap: gagal
                    # transien jujur, bukan daftar parsial.
                    raise AcsError(
                        "GenieACS fault pagination is not advancing: "
                        "a full page with no new faults",
                        transient=True)
                skip += FAULTS_PAGE_SIZE
            if device_key is not None:
                # Cakupan ditegakkan di sisi klien juga (putaran
                # 140 D2): NBI/proxy rusak yang mengabaikan query
                # $in mengembalikan fault device di luar cakupan
                # pengguna, dan pemanggil ter-scope menampilkannya
                # apa adanya. Query hanya penyaring kandidat;
                # baris di luar himpunan ter-scope dibuang di sini
                # sebelum masuk cache.
                faults = [f for f in faults
                          if str(f.get("device") or "") in device_key]
            _store_faults_cache(key, faults)
            return list(faults) if limit_int is None\
                else faults[:limit_int]

    async def health(self) -> dict:
        """Tiga layanan GenieACS + hitungan device dari NBI.

        Host probe mengikuti host NBI yang dikonfigurasi (self._base):
        GenieACS yang berjalan di host lain tidak boleh dilaporkan
        down hanya karena port loopback lokal kosong, dan sebaliknya
        layanan lokal lain di port yang sama tidak boleh menyamar
        GenieACS sehat. Port NBI mengikuti base_url; CWMP/FS adalah
        port baku GenieACS pada host yang sama."""
        parsed = urlparse(self._base)
        scheme = parsed.scheme or "http"
        host = parsed.hostname or "127.0.0.1"
        port_invalid = False
        try:
            nbi_port = parsed.port or 7559
        except ValueError:
            # Port terkonfigurasi di luar rentang: NBI yang
            # dikonfigurasi tidak bisa diprobe. Jatuh ke port baku
            # 7559 membuat layanan GenieACS lain di port itu tampil
            # "running" untuk konfigurasi yang rusak (terbukti di
            # server putaran 51), jadi port baku hanya untuk URL
            # tanpa port. Angka port mentah tetap dilaporkan apa
            # adanya supaya operator melihat konfigurasi rusaknya.
            port_invalid = True
            raw_port = parsed.netloc.rsplit(":", 1)[-1]\
                if ":" in parsed.netloc else ""
            # strict_int: port mentah berdigit raksasa dari URL
            # warisan tidak boleh meledak batas konversi int().
            nbi_port = strict_int(raw_port) or 7559
        # Tiga probe berjalan paralel (E-15): berurutan, layanan
        # yang mati menahan status sampai 3x timeout 3 detik.
        # "running" menuntut jawaban khas GenieACS, bukan kode
        # HTTP apa pun (putaran 119): layanan lain yang kebetulan
        # mendengarkan di port itu atau GenieACS yang menjawab
        # 5xx tidak boleh tampil sehat. Jawaban khas terverifikasi
        # live di server 2026-12-07: CWMP HEAD / -> 405 (hanya
        # POST), NBI HEAD / -> 404 berheader GenieACS-Version,
        # FS HEAD / -> 404 (tidak ada dokumen root).
        def _is_running(key: str, code: int, headers) -> bool:
            if key == "cwmp":
                return code == 405
            if key == "nbi":
                return code < 500 and bool(
                    headers.get("genieacs-version"))
            return code == 404

        async def _probe(key: str, name: str, port: int) -> tuple[str, dict]:
            code = 0
            headers = {}
            try:
                resp = await _shared_client(
                    self._base, self._transport).head(
                    f"{scheme}://{host}:{port}/", timeout=3.0)
                code = resp.status_code
                headers = resp.headers
            except (httpx.HTTPError, httpx.InvalidURL):
                code = 0
            return key, {"name": name, "port": port,
                         "status": "running"
                         if _is_running(key, code, headers) else "down",
                         "http_code": code}

        if port_invalid:
            services = dict(await asyncio.gather(
                _probe("cwmp", "CWMP", 7547),
                _probe("fs", "File Server", 7567)))
            services["nbi"] = {"name": "NBI API", "port": nbi_port,
                               "status": "down", "http_code": 0}
        else:
            services = dict(await asyncio.gather(
                _probe("cwmp", "CWMP", 7547),
                _probe("nbi", "NBI API", nbi_port),
                _probe("fs", "File Server", 7567)))
        devices: list[dict] = []
        nbi_ok = services["nbi"]["status"] == "running"
        if nbi_ok:
            try:
                devices = await self.list_devices()
            except AcsError:
                nbi_ok = False
        # devices disertakan supaya pemanggil (status) tidak
        # mengunduh daftar device yang sama dua kali per permintaan.
        return {"services": services, "nbi_ok": nbi_ok,
                "device_count": len(devices), "devices": devices}


async def add_object_guarded(client, device_id: str,
                             object_name: str) -> str:
    """addObject untuk alur multi-langkah: "sent"/"queued"/"pending".

    Klien nyata memakai add_object_once (penjaga task pending);
    klien tanpa metode itu di kelasnya (fake tes lama) jatuh ke
    add_object biasa dengan pemetaan hasil yang sama. Pemeriksaan
    lewat tipe, bukan atribut instance, supaya MagicMock tidak
    mengarang metode yang tidak ada.
    """
    if getattr(type(client), "add_object_once", None) is not None:
        return await client.add_object_once(device_id, object_name)
    queued = await client.add_object(device_id, object_name)
    return "queued" if queued else "sent"


_IGD_SEGMENT_RE = re.compile(r"^[A-Za-z0-9_]+$")


# Tipe xsd yang boleh ditulis jalur generik dan batas item per
# task: satu definisi untuk validator enqueue (tr069_service)
# dan pertahanan worker (edit_generic_params). Worker tidak boleh
# lebih longgar dari pintu masuk: job lama/korup yang tidak
# melewati validator enqueue tidak boleh mengirim tipe asing atau
# path duplikat ke ACS (putaran 104 D3).
GENERIC_TYPES = frozenset({"xsd:string", "xsd:boolean",
                           "xsd:unsignedInt", "xsd:int", "xsd:dateTime"})
GENERIC_MAX_ITEMS = 64

_XSD_DATETIME_RE = re.compile(
    r"^([0-9]{4})-([0-9]{2})-([0-9]{2})T([0-9]{2}):([0-9]{2}):([0-9]{2})"
    r"(?:\.[0-9]+)?(Z|[+-][0-9]{2}:[0-9]{2})?$")


def valid_xsd_datetime(value: object) -> bool:
    """Nilai xsd:dateTime yang sah, satu definisi gerbang
    enqueue dan pertahanan worker (putaran 348 D3).

    datetime.fromisoformat menerima bentuk yang bukan
    xsd:dateTime (tanggal saja, pemisah spasi, jam tanpa
    detik, offset tanpa titik dua, tanggal minggu ISO) dan
    bentuk ber-spasi tepi yang sesudah strip lolos lalu
    terkirim mentah ke ACS sebagai fault perangkat. Bentuk
    sah hanya YYYY-MM-DDTHH:MM:SS[.pecahan][Z|+HH:MM] dengan
    tanggal kalender sungguhan dan offset zona XSD
    (-14:00..+14:00). Digitnya ASCII [0-9], bukan \\d:
    \\d pada str menerima digit desimal Unicode dan int()
    menerjemahkannya, jadi nilai berdigit Arab-Indic lolos
    lalu terkirim mentah ke ACS sebagai fault (putaran 351
    D1, kelas yang sama pada regex segmen instance path
    WAN/Voice/PortMapping di berkas ini dan tr069_service)."""
    if not isinstance(value, str):
        return False
    match = _XSD_DATETIME_RE.fullmatch(value)
    if match is None:
        return False
    year, month, day, hour, minute, second = (
        int(part) for part in match.groups()[:6])
    try:
        datetime(year, month, day, hour, minute, second)
    except ValueError:
        return False
    zone = match.group(7)
    if zone and zone != "Z":
        zone_hour, zone_minute = int(zone[1:3]), int(zone[4:6])
        if zone_hour > 14 or (zone_hour == 14 and zone_minute):
            return False
        if zone_minute > 59:
            return False
    return True


def _require_igd_path(path: str, *, allow_instance: bool = False,
                      allow_object: bool = False,
                      block_management: bool = True) -> None:
    """Path TR-069 wajib segmen demi segmen sah, bukan hanya berawalan
    InternetGatewayDevice.

    Pemeriksaan awalan saja meloloskan segmen kosong
    ("InternetGatewayDevice." , "..WANDevice"), spasi, dan karakter
    kontrol: path seperti itu tersimpan sebagai job lalu gagal
    sebagai task device, bukan 422 di pintu masuk. Segmen sah
    TR-069 hanya alfanumerik dan garis bawah (nama parameter dan
    nomor instance). ManagementServer dinilai per segmen utuh:
    segmen itu adalah kendali ACS atas CPE dan tidak boleh disentuh
    jalur tulis generik; refresh baca-saja boleh memuatnya
    (block_management=False).

    allow_object menerima satu titik penutup (path objek addObject);
    allow_instance menerima segmen akhir angka (deleteObject
    menarget instance, mis. X_FH_ACL.Rule.2). Tanpa keduanya path
    harus berakhir nama field (setParameterValues)."""
    if not isinstance(path, str):
        raise AcsError("Invalid TR-069 path: not text")
    # Path sah TR-069 jauh di bawah batas ini; path raksasa dari
    # payload lama/korup ditolak tanpa menggemakan seluruhnya ke
    # pesan galat job (putaran 122).
    if len(path) > 512:
        raise AcsError(
            f"Invalid TR-069 path (too long): {short_repr(path)}")
    segments = path.split(".")
    if allow_object and segments[-1] == "":
        segments.pop()
    if len(segments) < 2 or segments[0] != "InternetGatewayDevice"\
            or any(not _IGD_SEGMENT_RE.fullmatch(seg) for seg in segments):
        raise AcsError(f"Invalid TR-069 path: {short_repr(path)}")
    if block_management and "ManagementServer" in segments:
        raise AcsError(f"Invalid TR-069 path: {short_repr(path)}")
    # deleteObject sah menarget instance (berakhir angka, mis.
    # X_FH_ACL.Rule.2); penjaga nama-field hanya untuk set/add.
    if segments[-1].isdigit() and not allow_instance:
        raise AcsError(
            f"Incomplete TR-069 path (missing field name): "
            f"{short_repr(path)}")


_XSD_INT_RANGES = {
    "xsd:unsignedInt": (0, 4294967295),
    "xsd:int": (-2147483648, 2147483647),
}


def _validate_xsd_int(value: int, typ: str) -> int:
    """Rentang tipe integer XSD: nilai di luar rentang ditolak ACS
    atau device sebagai fault; gagal jujur per field di sini
    lebih baik daripada task yang pasti ditolak (putaran 44 F7)."""
    bounds = _XSD_INT_RANGES.get(typ)
    if bounds is not None and not bounds[0] <= value <= bounds[1]:
        raise ValueError(
            f"Nilai {typ} di luar rentang {bounds[0]}..{bounds[1]}: {value}")
    return value


# Field teks kredensial/identitas: string kosong tidak pernah
# sah (mengosongkan username/kata sandi bukan pengosongan field
# teks biasa; perangkat menolaknya atau, lebih buruk,
# menerimanya sebagai kredensial kosong). Satu definisi untuk
# validator enqueue dan worker (putaran 104 D10).
NONEMPTY_STRING_FIELDS = frozenset({
    "username", "password", "pppoe_username", "pppoe_password",
    "cli_username", "cli_password", "web_user_name",
    "web_user_password", "web_admin_name", "web_admin_password",
    "sip_username", "sip_password",
})


def present_fields(fields: dict) -> dict:
    """Field yang benar-benar dikirim: kunci hadir, nilai bukan None.

    String kosong adalah nilai sah untuk cast string (pengosongan
    field teks oleh operator); cast int/bool atas "" gagal per
    field lewat _cast ketat. Satu definisi untuk validator
    enqueue dan worker supaya pengosongan tidak ditelan diam-diam
    di satu sisi (putaran 104 D10).
    """
    return {k: v for k, v in fields.items() if v is not None}


def _cast(value, cast: str):
    if cast == "int":
        # Sama ketatnya dengan jalur bool: bool dan float pecahan
        # adalah nilai rusak, bukan 1 dan 6 diam-diam (job lama di
        # antrean tidak melewati validator enqueue).
        if isinstance(value, bool):
            raise ValueError(f"Invalid int value: {short_repr(value)}")
        if isinstance(value, float):
            if not value.is_integer():
                raise ValueError(f"Invalid int value: {short_repr(value)}")
            return int(value)
        # int() polos menerima "1_0" dan digit Unicode (269
        # D8): string hanya sah lewat strict_int ASCII yang
        # sama dengan validator enqueue.
        number = strict_int(value)
        if number is None:
            raise ValueError(f"Invalid int value: {short_repr(value)}")
        return number
    if cast == "bool":
        # Nilai tak dikenal harus gagal jujur per field, bukan
        # diterjemahkan False diam-diam lalu terkirim ke perangkat
        # (job lama di antrean tidak melewati validator enqueue).
        if value in (True, 1, "1", "true", "True")\
                and not isinstance(value, float):
            return True
        if value in (False, 0, "0", "false", "False")\
                and not isinstance(value, float):
            return False
        raise ValueError(f"Unknown boolean value: {short_repr(value)}")
    # Cast string: nilai bukan teks (angka/objek dari payload lama)
    # gagal per field, bukan terkirim sebagai xsd:string karangan.
    if not isinstance(value, str):
        raise ValueError(f"Invalid text value: {short_repr(value)}")
    return value


# Peta field PPP/WLAN dari SmartOLT: kunci UI -> (path, tipe XSD, cast).
# Urutan dict = urutan task (auto_channel sebelum channel, dsb).
PPP_FIELDS = {
    "enable": ("Enable", "xsd:boolean", "bool"),
    "connection_type": ("ConnectionType", "xsd:string", "string"),
    "conn_name": ("Name", "xsd:string", "string"),
    "vlan": ("X_HW_VLAN", "xsd:unsignedInt", "int"),
    "max_mru": ("MaxMRUSize", "xsd:unsignedInt", "int"),
    "username": ("Username", "xsd:string", "string"),
    "password": ("Password", "xsd:string", "string"),
    "svc_name": ("PPPoEServiceName", "xsd:string", "string"),
    "trigger": ("ConnectionTrigger", "xsd:string", "string"),
    "nat": ("NATEnabled", "xsd:boolean", "bool"),
    "lcp": ("PPPLCPEcho", "xsd:boolean", "bool"),
    "mac_clone": ("MACAddressOverride", "xsd:boolean", "bool"),
    "dmz": ("X_HW_DMZ.Enable", "xsd:boolean", "bool"),
    "dmz_ip": ("X_HW_DMZ.HostIPAddress", "xsd:string", "string"),
}

WLAN_FIELDS = {
    "ssid": ("SSID", "xsd:string", "string"),
    "enable": ("Enable", "xsd:boolean", "bool"),
    "password": ("PreSharedKey.1.KeyPassphrase", "xsd:string", "string"),
    "security": ("WPAEncryptionModes", "xsd:string", "string"),
    "auto_channel": ("AutoChannelEnable", "xsd:boolean", "bool"),
    "channel": ("Channel", "xsd:unsignedInt", "int"),
    "regulatory_domain": ("RegulatoryDomain", "xsd:string", "string"),
    "ssid_broadcast": ("SSIDAdvertisementEnabled", "xsd:boolean", "bool"),
    "tx_power": ("TransmitPower", "xsd:unsignedInt", "int"),
    "bandwidth": ("X_HW_HT20", "xsd:boolean", "bool"),
    "wireless_mode": ("X_HW_Standard", "xsd:string", "string"),
    "max_devices": ("X_HW_AssociateNum", "xsd:unsignedInt", "int"),
    "mac_filter": ("MACAddressControlEnabled", "xsd:boolean", "bool"),
    "wmm": ("WMMEnable", "xsd:boolean", "bool"),
    "vlan": ("X_HW_VLAN", "xsd:string", "string"),
    "radio_enabled": ("RadioEnabled", "xsd:boolean", "bool"),
    "beacon_type": ("BeaconType", "xsd:string", "string"),
    "standard": ("Standard", "xsd:string", "string"),
}

# Kartu Security (UserInterface X_HW_* Huawei; device lain yang tidak
# punya path ini menjawab gagal per field, jujur per field).
# Base security = InternetGatewayDevice: field UserInterface dan
# X_HW_Security (ACL akses WAN/LAN per layanan, pola halaman device
# ACS; terverifikasi di HG8145V5 2026-12-04).
SECURITY_FIELDS = {
    "ftp_wan": ("X_HW_Security.AclServices.FTPWanEnable", "xsd:boolean", "bool"),
    "ftp_lan": ("X_HW_Security.AclServices.FTPLanEnable", "xsd:boolean", "bool"),
    "http_wan": ("X_HW_Security.AclServices.HTTPWanEnable", "xsd:boolean", "bool"),
    "http_lan": ("X_HW_Security.AclServices.HTTPLanEnable", "xsd:boolean", "bool"),
    "ssh_wan": ("X_HW_Security.AclServices.SSHWanEnable", "xsd:boolean", "bool"),
    "ssh_lan": ("X_HW_Security.AclServices.SSHLanEnable", "xsd:boolean", "bool"),
    "samba_wan": ("X_HW_Security.AclServices.SamBaWanEnable", "xsd:boolean", "bool"),
    "samba_lan": ("X_HW_Security.AclServices.SamBaLanEnable", "xsd:boolean", "bool"),
    "telnet_wan": ("X_HW_Security.AclServices.TELNETWanEnable", "xsd:boolean", "bool"),
    "telnet_lan": ("X_HW_Security.AclServices.TELNETLanEnable", "xsd:boolean", "bool"),
    "icmp_echo": ("X_HW_Security.Dosfilter.IcmpEchoReplyEn", "xsd:boolean", "bool"),
    "firewall_level": ("X_HW_Security.X_HW_FirewallLevel", "xsd:string", "string"),
    "ssh_enable": ("UserInterface.X_HW_CLISSHControl.Enable", "xsd:boolean", "bool"),
    "telnet_access": ("UserInterface.X_HW_CLITelnetAccess.Access", "xsd:boolean", "bool"),
    "telnet_port": ("UserInterface.X_HW_CLITelnetAccess.TelnetPort", "xsd:unsignedInt", "int"),
    "telnet_wan_security": ("UserInterface.X_HW_CLITelnetAccess.X_HW_WanSecurityEnable", "xsd:boolean", "bool"),
    "cli_username": ("UserInterface.X_HW_CLIUserInfo.1.Username", "xsd:string", "string"),
    "cli_password": ("UserInterface.X_HW_CLIUserInfo.1.Userpassword", "xsd:string", "string"),
    "web_user_enable": ("UserInterface.X_HW_WebUserInfo.1.Enable", "xsd:boolean", "bool"),
    "web_user_name": ("UserInterface.X_HW_WebUserInfo.1.UserName", "xsd:string", "string"),
    "web_user_password": ("UserInterface.X_HW_WebUserInfo.1.Password", "xsd:string", "string"),
    "web_admin_enable": ("UserInterface.X_HW_WebUserInfo.2.Enable", "xsd:boolean", "bool"),
    "web_admin_name": ("UserInterface.X_HW_WebUserInfo.2.UserName", "xsd:string", "string"),
    "web_admin_password": ("UserInterface.X_HW_WebUserInfo.2.Password", "xsd:string", "string"),
}

LAN_DHCP_FIELDS = {
    "dhcp_enable": ("DHCPServerEnable", "xsd:boolean", "bool"),
    "dhcp_start": ("MinAddress", "xsd:string", "string"),
    "dhcp_end": ("MaxAddress", "xsd:string", "string"),
    "lease_time": ("DHCPLeaseTime", "xsd:int", "int"),
    "dns_servers": ("DNSServers", "xsd:string", "string"),
    "domain_name": ("DomainName", "xsd:string", "string"),
    "lan_ip": ("IPInterface.1.IPInterfaceIPAddress", "xsd:string", "string"),
    "lan_subnet": ("IPInterface.1.IPInterfaceSubnetMask", "xsd:string", "string"),
}

LAN_PORT_FIELDS = {
    "enable": ("Enable", "xsd:boolean", "bool"),
    "max_bit_rate": ("MaxBitRate", "xsd:string", "string"),
    "duplex_mode": ("DuplexMode", "xsd:string", "string"),
    "l3_enable": ("X_HW_L3Enable", "xsd:boolean", "bool"),
    "flow_control": ("X_HW_FlowCtrlEnable", "xsd:boolean", "bool"),
}

VOICE_FIELDS = {
    "enable": ("Enable", "xsd:boolean", "bool"),
    "directory_number": ("DirectoryNumber", "xsd:string", "string"),
    "sip_username": ("SIP.AuthUserName", "xsd:string", "string"),
    "sip_password": ("SIP.AuthPassword", "xsd:string", "string"),
}

GENERAL_FIELDS = {
    "provisioning_code": ("ProvisioningCode", "xsd:string", "string"),
    "led_switch": ("X_HW_LedSwitch", "xsd:boolean", "bool"),
}

PORT_MAPPING_FIELDS = {
    "enabled": ("PortMappingEnabled", "xsd:boolean", "bool"),
    "description": ("PortMappingDescription", "xsd:string", "string"),
    "external_port": ("ExternalPort", "xsd:unsignedInt", "int"),
    "internal_port": ("InternalPort", "xsd:unsignedInt", "int"),
    "internal_client": ("InternalClient", "xsd:string", "string"),
    "protocol": ("PortMappingProtocol", "xsd:string", "string"),
    "remote_host": ("RemoteHost", "xsd:string", "string"),
}

IP_FIELDS = {
    "enable": ("Enable", "xsd:boolean", "bool"),
    "conn_name": ("Name", "xsd:string", "string"),
    "connection_type": ("ConnectionType", "xsd:string", "string"),
    "addressing_type": ("AddressingType", "xsd:string", "string"),
    "external_ip": ("ExternalIPAddress", "xsd:string", "string"),
    "subnet_mask": ("SubnetMask", "xsd:string", "string"),
    "gateway": ("DefaultGateway", "xsd:string", "string"),
    "dns": ("DNSServers", "xsd:string", "string"),
    "nat": ("NATEnabled", "xsd:boolean", "bool"),
    "vlan": ("X_HW_VLAN", "xsd:unsignedInt", "int"),
}


async def _send_per_field(client: GenieAcsClient, device_id: str,
                          base: str, field_map: dict, fields: dict) -> dict:
    """Kirim tiap field sebagai task terpisah; kumpulkan yang terkirim/gagal.

    Field yang task-nya hanya terantre di ACS (HTTP 202) masuk
    daftar queued, bukan sent: device belum menerimanya.
    """
    if not isinstance(fields, dict):
        raise AcsError("fields must be an object")
    sent: list[str] = []
    queued: list[str] = []
    failed: list[str] = []
    failed_transient: list[str] = []
    for key, (suffix, typ, cast) in field_map.items():
        # Definisi field terkirim yang sama dengan validator
        # enqueue (present_fields): string kosong terkirim untuk
        # cast string, gagal per field untuk cast int/bool.
        if key not in fields or fields[key] is None:
            continue
        if cast == "string" and key in NONEMPTY_STRING_FIELDS\
                and fields[key] == "":
            failed.append(key)
            continue
        try:
            value = _cast(fields[key], cast)
            if cast == "int":
                value = _validate_xsd_int(value, typ)
        except (TypeError, ValueError):
            failed.append(key)
            continue
        try:
            if await client.set_params(device_id, {f"{base}.{suffix}": (value, typ)}):
                queued.append(key)
            else:
                sent.append(key)
        except AcsError as exc:
            # Sebab sesaat (transport/timeout/5xx) dipisah dari
            # penolakan deterministik: pemanggil me-retry yang
            # sesaat, bukan menutup job permanen (C-P3).
            if getattr(exc, "transient", False):
                failed_transient.append(key)
            else:
                failed.append(key)
    # Kunci tak dikenal pada payload lama (job antre sebelum
    # validator enqueue ada) gagal per field, bukan diabaikan
    # diam-diam seolah terkirim.
    for key in fields:
        if key not in field_map and fields[key] is not None:
            failed.append(key)
    return {"sent": sent, "queued": queued, "failed": failed,
            "failed_transient": failed_transient}


_WAN_PPP_BASE = re.compile(
    r"^InternetGatewayDevice\.WANDevice\.[0-9]+\.WANConnectionDevice\.[0-9]+"
    r"\.WANPPPConnection\.[0-9]+$")
_WAN_IP_BASE = re.compile(
    r"^InternetGatewayDevice\.WANDevice\.[0-9]+\.WANConnectionDevice\.[0-9]+"
    r"\.WANIPConnection\.[0-9]+$")


def _validated_vlan_field(fields: dict) -> tuple[dict, bool]:
    """Salinan fields dengan VLAN WAN tervalidasi ketat, plus penanda
    VLAN tidak sah. Pertahanan worker sesudah validator enqueue:
    int(True)=1 dan int(6.9)=6 tidak boleh lolos lewat parameter
    native, dan VLAN di atas 4094 tidak pernah sah di device.
    Field lain tetap dikirim per-field; hanya vlan yang gagal."""
    if not isinstance(fields, dict):
        raise AcsError("fields must be an object")
    cleaned = dict(fields)
    if cleaned.get("vlan") in (None, ""):
        return cleaned, False
    try:
        vlan = _validate_xsd_int(_cast(cleaned["vlan"], "int"),
                                 "xsd:unsignedInt")
        if not 1 <= vlan <= 4094:
            raise ValueError("VLAN di luar 1-4094")
    except (TypeError, ValueError):
        cleaned.pop("vlan", None)
        return cleaned, True
    cleaned["vlan"] = vlan
    return cleaned, False


async def edit_ppp_params(client: GenieAcsClient, device_id: str,
                          fields: dict, base: str | None = None) -> dict:
    base = base or ("InternetGatewayDevice.WANDevice.1.WANConnectionDevice.1"
                    ".WANPPPConnection.1")
    if not isinstance(base, str) or not _WAN_PPP_BASE.fullmatch(base):
        # Pertahanan kedua sesudah validator enqueue (pola voice):
        # base bebas menulis suffix PPP ke subtree lain, mis.
        # ManagementServer.Enable.
        raise AcsError(f"Invalid PPP base_path: {short_repr(base)}")
    fields, vlan_invalid = _validated_vlan_field(fields)
    result = await _send_per_field(client, device_id, base, PPP_FIELDS, fields)
    if vlan_invalid:
        result["failed"].append("vlan")
        return result
    if fields.get("vlan") not in (None, ""):
        await _vlan_native_fallback(
            client, device_id, base, fields["vlan"], result)
    return result


async def _vlan_native_fallback(client: GenieAcsClient, device_id: str,
                                base: str, vlan: int, result: dict) -> None:
    """Kirim VLAN juga ke parameter native VLANID/VLANEnable dan
    nilai hasil VLAN sebagai SATU keadaan akhir.

    Device non-Huawei (FiberHome) tidak membaca X_HW_VLAN, hanya
    parameter native; dua jalur itu alternatif untuk device yang
    berbeda, bukan pasangan yang sama-sama wajib. Hasil akhir
    (putaran 293): terkirim bila satu jalur utuh terkirim;
    sesaat bila ada kegagalan sesaat dan tidak ada yang
    terkirim (retry mengulang urutan idempoten); terantre bila
    jalur terbaik terantre; gagal hanya bila semua jalur
    deterministik. Bentuk lama memutasi daftar bersama per
    cabang: X_HW terantre + native terkirim meninggalkan vlan
    di sent DAN queued sekaligus, X_HW terkirim + native
    terantre menurunkan vlan menjadi queued, dan kegagalan
    sesaat native hilang menjadi permanen bila X_HW sudah
    tercatat failed. vlan dikeluarkan dari semua daftar
    sebelum keadaan akhir ditetapkan."""
    xhw = next(
        (state for state in ("sent", "queued", "failed_transient", "failed")
         if "vlan" in result[state]), None)
    try:
        queued_id = await client.set_params(
            device_id, {f"{base}.VLANID": (vlan, "xsd:unsignedInt")})
        queued_en = await client.set_params(
            device_id, {f"{base}.VLANEnable": (True, "xsd:boolean")})
        native = "queued" if (queued_id or queued_en) else "sent"
    except (AcsError, TypeError, ValueError) as exc:
        native = "failed_transient"\
            if getattr(exc, "transient", False) else "failed"
    states = {state for state in (xhw, native) if state}
    final = ("sent" if "sent" in states else
             "failed_transient" if "failed_transient" in states else
             "queued" if "queued" in states else "failed")
    for state in ("sent", "queued", "failed", "failed_transient"):
        if "vlan" in result[state]:
            result[state].remove("vlan")
    result[final].append("vlan")


async def edit_wlan_params(client: GenieAcsClient, device_id: str,
                           fields: dict, wlan_index: int = 1) -> dict:
    base = f"InternetGatewayDevice.LANDevice.1.WLANConfiguration.{wlan_index}"
    # VLAN WLAN melewati validasi yang sama dengan PPP/IP
    # (269 D10): peta WLAN mengirim X_HW_VLAN sebagai
    # xsd:string, jadi tanpa _validated_vlan_field payload
    # lama ber-vlan 99999/"abc" terkirim apa adanya ke
    # perangkat alih-alih gagal per-field di worker. Nilai
    # sah dikembalikan ke string untuk cast peta WLAN.
    fields, vlan_invalid = _validated_vlan_field(fields)
    if fields.get("vlan") not in (None, ""):
        fields["vlan"] = str(fields["vlan"])
    result = await _send_per_field(client, device_id, base, WLAN_FIELDS, fields)
    if vlan_invalid:
        result["failed"].append("vlan")
    return result


async def edit_ip_params(client: GenieAcsClient, device_id: str,
                         fields: dict, base: str) -> dict:
    if not isinstance(base, str) or not base or not _WAN_IP_BASE.fullmatch(base):
        raise AcsError(f"Invalid IP base_path: {short_repr(base)}")
    fields, vlan_invalid = _validated_vlan_field(fields)
    result = await _send_per_field(client, device_id, base, IP_FIELDS, fields)
    if vlan_invalid:
        result["failed"].append("vlan")
        return result
    # Fallback native yang sama dengan PPP (putaran 293):
    # wan_entries membaca VLANID pada WANIPConnection juga,
    # jadi ganti VLAN WAN IP di FiberHome tidak boleh berhenti
    # pada penolakan X_HW_VLAN saja.
    if fields.get("vlan") not in (None, ""):
        await _vlan_native_fallback(
            client, device_id, base, fields["vlan"], result)
    return result


async def edit_section_params(client: GenieAcsClient, device_id: str,
                              section: str, fields: dict,
                              index: int = 1, base: str | None = None) -> dict:
    """Ubah field satu kartu panel TR-069 (security/lan_dhcp/dll)."""
    maps = {
        "security": ("InternetGatewayDevice", SECURITY_FIELDS),
        "lan_dhcp": ("InternetGatewayDevice.LANDevice.1.LANHostConfigManagement",
                     LAN_DHCP_FIELDS),
        "lan_port": (f"InternetGatewayDevice.LANDevice.1.LANEthernetInterfaceConfig.{index}",
                     LAN_PORT_FIELDS),
        "voice": (base or ("InternetGatewayDevice.Services.VoiceService.1"
                           f".VoiceProfile.1.Line.{index}"), VOICE_FIELDS),
        "general": ("InternetGatewayDevice.DeviceInfo", GENERAL_FIELDS),
    }
    if section not in maps:
        raise AcsError(f"Unknown section: {section}")
    if section == "voice" and base and (not isinstance(base, str)
            or not re.fullmatch(
            r"InternetGatewayDevice\.Services\.VoiceService\.[0-9]+"
            r"\.VoiceProfile\.[0-9]+\.Line\.[0-9]+", base)):
        # Pertahanan kedua sesudah validator enqueue: base voice
        # bebas menulis suffix voice ke subtree lain (mis.
        # ManagementServer.Enable).
        raise AcsError(f"Invalid voice base_path: {short_repr(base)}")
    section_base, field_map = maps[section]
    return await _send_per_field(client, device_id, section_base, field_map, fields)


async def add_port_mapping(client: GenieAcsClient, device_id: str,
                           wan_base: str, fields: dict) -> dict:
    """Tambah PortMapping: addObject lalu isi field instance baru."""
    if not isinstance(wan_base, str) or not (
            _WAN_PPP_BASE.fullmatch(wan_base) or _WAN_IP_BASE.fullmatch(wan_base)):
        raise AcsError(f"Invalid WAN base_path: {short_repr(wan_base)}")
    # Kunci kendali payload (action/path/wan_path) bukan field
    # perangkat: buang di batas ini supaya penjaga kunci tak
    # dikenal _send_per_field tidak menandainya gagal, sementara
    # kunci field salah ketik tetap gagal per field.
    fields = {k: v for k, v in fields.items()
              if k not in ("action", "path", "wan_path")}
    if fields.get("enabled") is None:
        # Aturan yang ditambah operator harus aktif (item 19
        # antrean test ONU): form Add tidak mengirim enabled,
        # dan instance PortMapping baru bawaan perangkat
        # PortMappingEnabled false, jadi tanpa kiriman ini job
        # sukses dengan aturan Inactive yang tidak bisa
        # diaktifkan dari web. Enabled eksplisit (termasuk
        # false) dihormati apa adanya; nilai tidak sah tetap
        # gagal per field lewat _cast _send_per_field, bukan
        # diterjemahkan diam-diam.
        fields["enabled"] = True
    before = await client.get_device(device_id)
    if before is None:
        raise AcsError("Device not found in ACS")
    wan = find_wan_instances(before)
    node = next((e["node"] for e in wan["ppp"] + wan["ip"]
                 if e["path"] == wan_base), None)
    if node is None:
        raise AcsError("WAN connection not found in the device tree")
    # Retry job sesudah addObject sukses tetapi pengisian field gagal
    # meninggalkan instance kosong atau terisi sebagian: pakai ulang
    # instance itu, jangan membuat PortMapping kedua (idempotensi
    # terhadap retry). Pakai ulang hanya sah untuk instance kosong/
    # parsial sisa addObject atau mapping yang identitasnya sama
    # persis (protokol, ExternalPort, InternalClient, InternalPort):
    # ExternalPort sama saja sebelumnya cukup untuk memakai ulang
    # mapping AKTIF lain lalu menimpa InternalClient-nya, sehingga
    # port forward pelanggan berpindah diam-diam (putaran 107 D8).
    # ExternalPort+protokol yang sudah dipakai mapping lengkap
    # berinternal berbeda adalah konflik jujur, bukan pakai ulang.
    # Protokol ikut menentukan kecocokan: ExternalPort yang sama
    # untuk TCP dan UDP adalah dua mapping sah yang berbeda.
    def _same_port(actual, wanted) -> bool:
        # int() polos memotong float 80.9 menjadi 80 dan bool
        # True menjadi 1 (269 D8): pohon ACS rusak ber-
        # ExternalPort 80.9 dinilai cocok dengan port tujuan
        # 80 lalu instance mapping aktif dipakai ulang dan
        # InternalClient-nya ditimpa. strict_int menolak
        # float/bool/underscore/digit Unicode; string angka
        # sah dari pohon tetap diterima.
        actual_n = strict_int(actual)
        wanted_n = strict_int(wanted)
        return actual_n is not None and wanted_n is not None\
            and actual_n == wanted_n

    def _present(pm_node, key) -> bool:
        # Parameter belum termuat di pohon ACS (absen) berbeda dari
        # nilai kosong sah: _val mengembalikan None untuk keduanya,
        # dan menyamakan keduanya membuat mapping AKTIF yang
        # InternalPort-nya belum ter-refresh dinilai sisa addObject
        # lalu ditimpa (putaran 110; pola _fh_rule_from_node).
        item = pm_node.get(key) if isinstance(pm_node, dict) else None
        return isinstance(item, dict) and "_value" in item

    def _protocol_compatible(pm_node) -> bool:
        wanted = str(fields.get("protocol") or "").strip().lower()
        actual = str(_val(pm_node, "PortMappingProtocol") or "").strip().lower()
        return not wanted or not actual or wanted == actual

    def _port_value(pm_node, key):
        return strict_int(_val(pm_node, key))

    def _is_partial_instance(pm_node) -> bool:
        # Sisa addObject yang pengisiannya gagal di tengah: salah
        # satu field identitas ADA tetapi belum terisi, jadi
        # instance ini bukan mapping yang berfungsi dan aman
        # dipakai ulang. Field absen bukan bukti parsial.
        # ExternalPort 0 adalah wildcard sah TR-098 (semua port
        # eksternal) dan InternalPort 0 berarti port internal
        # sama dengan eksternal: keduanya hanya belum terisi
        # bila field identitas lain juga kosong (putaran 295);
        # bentuk lama menilai mapping wildcard aktif sebagai
        # sisa addObject lalu menimpanya diam-diam.
        client_empty = _present(pm_node, "InternalClient") and not str(
            _val(pm_node, "InternalClient") or "").strip()
        if client_empty:
            return True
        ext = _port_value(pm_node, "ExternalPort")
        internal = _port_value(pm_node, "InternalPort")
        # Nilai port rusak (bukan angka sah) bukan identitas
        # mapping yang berfungsi: instance-nya sisa parsial.
        if (_present(pm_node, "ExternalPort") and ext is None)\
                or (_present(pm_node, "InternalPort") and internal is None):
            return True
        ext_empty = _present(pm_node, "ExternalPort") and ext == 0
        internal_empty = _present(pm_node, "InternalPort")\
            and internal in (None, 0)
        if ext_empty and internal_empty:
            return True
        if ext_empty:
            # Wildcard lengkap menuntut InternalClient terisi;
            # client kosong sudah tertangkap di atas, client
            # absen bukan bukti parsial (refresh di atas).
            # Protokol kosong eksplisit bukan mapping berfungsi:
            # instance sisa percobaan add yang ExternalPort-nya
            # belum terkirim (retry putaran 44) tetap dipakai
            # ulang, sedangkan wildcard aktif berprotokol
            # TCP/UDP terisi dan dinilai konflik di bawah.
            protocol_empty = _present(pm_node, "PortMappingProtocol")\
                and not str(_val(pm_node, "PortMappingProtocol")
                            or "").strip()
            if protocol_empty:
                return True
            return _present(pm_node, "InternalClient") is False\
                and internal_empty
        if internal_empty:
            return ext_empty
        return False

    def _range_conflicts(pm_node) -> bool:
        """Port tujuan jatuh di rentang mapping lengkap ini?

        Rentang [ExternalPort, ExternalPortEndRange] dan
        wildcard ExternalPort 0 adalah mapping aktif yang
        menempati port tujuan walau ExternalPort-nya tidak
        sama persis (putaran 295): menambah mapping baru di
        dalamnya membuat presedensi trafik tidak terdefinisi.
        """
        wanted = strict_int(fields.get("external_port"))
        if wanted is None:
            return False
        ext = _port_value(pm_node, "ExternalPort")
        if ext is None:
            return False
        if ext == 0:
            return True
        end = _port_value(pm_node, "ExternalPortEndRange")
        hi = max(ext, end) if end is not None else ext
        return ext <= wanted <= hi

    def _identity_absent(pm_node) -> bool:
        return any(not _present(pm_node, key) for key in (
            "ExternalPort", "InternalClient", "InternalPort",
            "PortMappingProtocol"))

    instances = list(_instances(node.get("PortMapping")))
    if any(_identity_absent(pm_node) for _idx, pm_node in instances):
        # Keadaan instance tidak terbaca utuh: refresh subtree
        # sekali lalu nilai ulang. Masih absen sesudah refresh
        # berarti keadaan tidak diketahui; gagal sesaat (retry
        # sesudah inform) daripada menimpa mapping yang mungkin
        # aktif atau membuat duplikat ExternalPort.
        queued = await client.refresh(device_id, f"{wan_base}.PortMapping")
        if queued:
            raise AcsError(
                "PortMapping instance is not yet fully read in ACS; "
                "refresh is queued, try again after the inform",
                transient=True)
        before = await client.get_device(device_id)
        if before is None:
            raise AcsError("Device not found in ACS")
        wan = find_wan_instances(before)
        node = next((e["node"] for e in wan["ppp"] + wan["ip"]
                     if e["path"] == wan_base), None)
        if node is None:
            raise AcsError("WAN connection not found in the device tree")
        instances = list(_instances(node.get("PortMapping")))
        if any(_identity_absent(pm_node) for _idx, pm_node in instances):
            raise AcsError(
                "PortMapping instance is not yet fully read in ACS "
                "after refresh; try again after the inform",
                transient=True)

    for idx, pm_node in instances:
        if not _protocol_compatible(pm_node):
            continue
        ext = _val(pm_node, "ExternalPort")
        # InternalPort 0 berarti sama dengan ExternalPort
        # (konvensi TR-098, putaran 295): identitas efektifnya
        # dinilai dari port eksternal, bukan 0 mentah.
        internal_eff = _port_value(pm_node, "InternalPort")
        if internal_eff == 0:
            internal_eff = _port_value(pm_node, "ExternalPort")
        same_identity = (
            _same_port(ext, fields.get("external_port"))
            and str(_val(pm_node, "InternalClient") or "")
            == str(fields.get("internal_client") or "")
            and _same_port(internal_eff,
                           fields.get("internal_port")))
        if _is_partial_instance(pm_node) or same_identity:
            return await _send_per_field(
                client, device_id, f"{wan_base}.PortMapping.{idx}",
                PORT_MAPPING_FIELDS, fields)
        if _range_conflicts(pm_node):
            raise AcsError(
                f"PortMapping ExternalPort {fields.get('external_port')} "
                "is already used by another mapping with a different internal "
                "destination; edit or delete that mapping first")
    before_idx = {i for i, _n in _instances(node.get("PortMapping"))}
    # addObject terantre (202) atau task yang sama masih pending
    # BUKAN selesai: task itu hanya membuat instance kosong saat
    # inform berikutnya, field mapping tidak pernah terkirim.
    # Jawab gagal sesaat supaya job di-retry; retry menemukan
    # instance kosong itu lewat jalur pakai-ulang di atas dan
    # mengisinya (putaran 74). Penjaga pending mencegah retry
    # mengantrekan addObject kedua selagi yang pertama belum jalan.
    add_state = await add_object_guarded(
        client, device_id, f"{wan_base}.PortMapping")
    if add_state != "sent":
        return {"sent": [], "queued": [], "failed": [],
                "failed_transient": ["port_mapping"]}
    after = await client.get_device(device_id)
    wan_after = find_wan_instances(after or {})
    node_after = next((e["node"] for e in wan_after["ppp"] + wan_after["ip"]
                       if e["path"] == wan_base), None)
    new_idx = [i for i, _n in _instances((node_after or {}).get("PortMapping"))
               if i not in before_idx]
    if not new_idx:
        raise new_instance_unread_error(
            "New PortMapping instance was not read after addObject")
    base = f"{wan_base}.PortMapping.{new_idx[0]}"
    return await _send_per_field(client, device_id, base, PORT_MAPPING_FIELDS, fields)


_PORT_MAPPING_PATH_RE = re.compile(
    r"^InternetGatewayDevice\.WANDevice\.[0-9]+\.WANConnectionDevice\.[0-9]+"
    r"\.(?:WANPPPConnection|WANIPConnection)\.[0-9]+\.PortMapping\.[0-9]+$")


async def delete_port_mapping(client: GenieAcsClient, device_id: str,
                              path: str) -> dict:
    # Path harus instance PortMapping WAN yang persis: cek substring
    # ".PortMapping." saja meloloskan path karangan seperti
    # ManagementServer.PortMapping.1 ke deleteObject (F7).
    if not isinstance(path, str) or not _PORT_MAPPING_PATH_RE.fullmatch(path):
        raise AcsError("Path is not a PortMapping instance")
    queued = await client.delete_object(device_id, path)
    return {"sent": [] if queued else ["port_mapping"],
            "queued": ["port_mapping"] if queued else [], "failed": [],
            "failed_transient": []}


async def edit_port_mapping(client: GenieAcsClient, device_id: str,
                            path: str, fields: dict) -> dict:
    """Ubah field aturan PortMapping existing (action update).

    Jalur toggle aturan lama (item 19): aturan Inactive hasil
    add sebelum perbaikan enabled-bawaan bisa diaktifkan tanpa
    hapus-tambah ulang. Path wajib instance PortMapping WAN
    yang persis, sama ketatnya dengan delete; kunci kendali
    payload (action/path/wan_path) bukan field perangkat.
    Tanpa satu pun field aturan tidak ada yang diubah, jadi
    ditolak jujur alih-alih job sukses kosong.
    """
    if not isinstance(path, str) or not _PORT_MAPPING_PATH_RE.fullmatch(path):
        raise AcsError("Path is not a PortMapping instance")
    if not isinstance(fields, dict):
        raise AcsError("fields must be an object")
    fields = {k: v for k, v in fields.items()
              if k not in ("action", "path", "wan_path")}
    if not any(key in present_fields(fields)
               for key in PORT_MAPPING_FIELDS):
        raise AcsError(
            "No fields to change: port forward update requires "
            "at least one mapping field")
    return await _send_per_field(
        client, device_id, path, PORT_MAPPING_FIELDS, fields)


# ACL FiberHome (X_FH_ACL, terverifikasi live HG6045F3 2026-12-05):
# Enable saklar utama (string "1"/"0"), Rule.{i} berisi Enable
# (unsignedInt), StartIp/EndIp (kosong = semua IP), Protocol,
# Interface, Direction (1 = akses masuk), WanPort (0 = semua port).
# Rule ALL/WAN kosong terbukti membuka web ONU dari IP WAN (HTTP 200).
FH_ACL_BASE = "InternetGatewayDevice.X_FH_ACL"
FH_ACL_RULE_FIELDS = {
    "enable": ("Enable", "xsd:unsignedInt", "bool"),
    "start_ip": ("StartIp", "xsd:string", "string"),
    "end_ip": ("EndIp", "xsd:string", "string"),
    "protocol": ("Protocol", "xsd:string", "string"),
    "interface": ("Interface", "xsd:string", "string"),
}
FH_ACL_PROTOCOLS = ("ALL", "TCP", "UDP", "ICMP")
FH_ACL_INTERFACES = ("WAN", "LAN")


async def _send_fh_rule(client: GenieAcsClient, device_id: str,
                        index, rule_fields: dict, *,
                        include_defaults: bool) -> dict:
    """Kirim semua field aturan dalam SATU task setParameterValues.

    Per-field terpisah membuat task pertama terantre (202) selagi
    sesi CWMP belum terbentuk sementara task berikutnya terkirim,
    sehingga aturan terpasang sebagian (kasus live 2026-12-05:
    Enable terantre, field lain terkirim). Satu task atomik: semua
    terkirim atau semua terantre. IP kosong tetap terkirim karena
    kosong berarti semua IP.
    """
    # Validasi ulang di worker (pertahanan berlapis): payload job
    # lama/korup tidak melewati validator enqueue versi kini, dan
    # nilai mustahil tidak boleh terkirim ke CPE (putaran 110).
    for key in ("protocol", "interface"):
        if key in rule_fields:
            value = rule_fields[key]
            domain = FH_ACL_PROTOCOLS if key == "protocol"\
                else FH_ACL_INTERFACES
            # ascii_upper, bukan upper() (putaran 668, pola
            # 654): upper penuh memetakan ı menjadi I sehingga
            # protokol "ıcmp" lolos domain sebagai ICMP.
            if not isinstance(value, str)\
                    or ascii_upper(value.strip()) not in domain:
                raise AcsError(f"Value {key} of the ACL rule is invalid")
            rule_fields = {**rule_fields,
                           key: ascii_upper(value.strip())}
    parsed_ips: dict[str, object] = {}
    for key in ("start_ip", "end_ip"):
        if key in rule_fields:
            value = rule_fields[key]
            if not isinstance(value, str):
                raise AcsError(f"Value {key} of the ACL rule is invalid")
            text = value.strip()
            if text:
                try:
                    parsed_ips[key] = ipaddress.IPv4Address(text)
                except ValueError:
                    raise AcsError(
                        f"Value {key} of the ACL rule is invalid") from None
            rule_fields = {**rule_fields, key: text}
    if "start_ip" in parsed_ips and "end_ip" in parsed_ips\
            and parsed_ips["start_ip"] > parsed_ips["end_ip"]:
        raise AcsError("ACL rule IP range is reversed")
    params: dict[str, tuple] = {}
    sent: list[str] = []
    for key, (suffix, typ, cast) in FH_ACL_RULE_FIELDS.items():
        if key not in rule_fields:
            continue
        value = rule_fields[key]
        if cast == "bool":
            parsed = _fh_bool(value)
            if parsed is None:
                # Nilai tak dikenal tidak boleh diam-diam menjadi 0:
                # aturan aktif berubah nonaktif tanpa bukti.
                raise AcsError(
                    f"Unknown boolean value for field {key}")
            value = 1 if parsed else 0
        params[f"{FH_ACL_BASE}.Rule.{index}.{suffix}"] = (value, typ)
        sent.append(key)
    # Direction/WanPort tangkapan snapshot dikirim apa adanya;
    # bawaan (masuk/semua port) hanya untuk aturan baru yang
    # memang belum punya nilai. Menimpa tangkapan dengan bawaan
    # melebarkan aturan spesifik-port menjadi semua port
    # (putaran 104 D3).
    direction = rule_fields.get(
        "direction", 1 if include_defaults else None)
    wan_port = rule_fields.get(
        "wan_port", 0 if include_defaults else None)
    for label, value, hi in (("Direction", direction, 4_294_967_295),
                             ("WanPort", wan_port, 65_535)):
        if value is None:
            continue
        if type(value) is not int or not 0 <= value <= hi:
            raise AcsError(f"Value {label} of the ACL rule is invalid")
        params[f"{FH_ACL_BASE}.Rule.{index}.{label}"] = (
            value, "xsd:unsignedInt")
    if not params:
        return {"sent": [], "queued": [], "failed": [], "failed_transient": []}
    try:
        queued = await client.set_params(device_id, params, timeout=45.0)
    except AcsError as exc:
        if getattr(exc, "transient", False):
            return {"sent": [], "queued": [], "failed": [],
                    "failed_transient": sent}
        return {"sent": [], "queued": [], "failed": sent,
                "failed_transient": []}
    return {"sent": [] if queued else sent,
            "queued": sent if queued else [],
            "failed": [], "failed_transient": []}


_FH_RULE_IDENTITY_FIELDS = ("Protocol", "StartIp", "EndIp")
_FH_RULE_ALL_FIELDS = ("Enable", "StartIp", "EndIp", "Protocol",
                       "Interface", "Direction", "WanPort")


def _fh_field_loaded(node, key) -> bool:
    item = node.get(key) if isinstance(node, dict) else None
    return isinstance(item, dict) and "_value" in item


def _fh_rule_empty(node) -> bool:
    """Instance Rule kosong = tidak ada aturan yang bisa hilang.

    Field identitas yang belum termuat di pohon ACS menjawab
    None lewat _val, sama seperti string kosong sah: menilai
    aturan termuat sebagian (Enable/Direction ada, Protocol/
    StartIp/EndIp belum ter-refresh) sebagai kosong membuat
    snapshot melewatkannya dan addObject firmware menghapusnya
    permanen (putaran 263 D5). Kosong hanya bila ketiga field
    identitas termuat dan kosong, atau tidak ada satu pun field
    aturan yang termuat (instance placeholder); sisanya aturan
    nyata yang belum terbaca utuh dan snapshot menghentikan
    tambah lewat jalur unreadable."""
    if not isinstance(node, dict) or not node:
        return True
    if all(_fh_field_loaded(node, key)
           for key in _FH_RULE_IDENTITY_FIELDS):
        return not _val(node, "Protocol") and not _val(node, "StartIp")\
            and not _val(node, "EndIp")
    return not any(_fh_field_loaded(node, key)
                   for key in _FH_RULE_ALL_FIELDS)


def _fh_rule_from_node(node) -> dict:
    """Baca satu aturan ACL dari node pohon ACS, jujur per field.

    Satu definisi untuk snapshot pemulihan dan ringkasan kartu:
    field yang belum termuat di pohon menjawab None (tidak
    terbaca), dibedakan dari string kosong sah (StartIp/EndIp
    kosong = semua IP). Nilai karangan "ALL"/"WAN" untuk field
    hilang membuat pemulihan dan form edit melebarkan aturan
    lama diam-diam (putaran 104 D3).
    """
    def text(key):
        item = node.get(key) if isinstance(node, dict) else None
        if not isinstance(item, dict) or "_value" not in item:
            return None
        value = item.get("_value")
        return value if isinstance(value, str) else None

    def uint(key, hi):
        # strict_int, bukan int() polos: string digit ACS sepanjang
        # >4300 digit melempar ValueError batas konversi Python dan
        # membuat ringkasan ACL 500, padahal field tak terbaca wajib
        # menjawab None. Tanda minus ditolak rentang 0..hi di bawah.
        number = strict_int(_val(node, key))
        return number if number is not None and 0 <= number <= hi else None

    return {
        "enable": _fh_bool(_val(node, "Enable")),
        "start_ip": text("StartIp"),
        "end_ip": text("EndIp"),
        "protocol": text("Protocol"),
        "interface": text("Interface"),
        "direction": uint("Direction", 4_294_967_295),
        "wan_port": uint("WanPort", 65_535),
    }


def _fh_snapshot_from_device(acl) -> list[tuple[str, dict]]:
    """Snapshot aturan ACL yang benar-benar ada di device.

    Instance kosong bukan aturan dan tidak masuk snapshot. Field
    aturan yang tidak terbaca atau tidak sah menghentikan tambah
    SEBELUM addObject meresetnya: aturan yang tidak bisa
    dipulihkan persis (termasuk Direction/WanPort-nya) tidak
    boleh dihancurkan lebih dulu."""
    snapshot = []
    for idx, node in _instances(acl.get("Rule")):
        if _fh_rule_empty(node):
            continue
        rule = _fh_rule_from_node(node)

        def unreadable(field: str):
            raise AcsError(
                f"Value {field} of ACL rule {idx} could not be read; "
                "adding the rule was cancelled so the old rules are not lost")

        if rule["enable"] is None:
            unreadable("Enable")
        for field, label in (("start_ip", "StartIp"), ("end_ip", "EndIp")):
            if rule[field] is None:
                unreadable(label)
            if rule[field]:
                try:
                    ipaddress.IPv4Address(rule[field])
                except ValueError:
                    unreadable(label)
        protocol = ascii_upper(rule["protocol"] or "")
        if protocol not in FH_ACL_PROTOCOLS:
            unreadable("Protocol")
        interface = ascii_upper(rule["interface"] or "")
        if interface not in FH_ACL_INTERFACES:
            unreadable("Interface")
        if rule["direction"] is None:
            unreadable("Direction")
        if rule["wan_port"] is None:
            unreadable("WanPort")
        snapshot.append((idx, {
            "enable": rule["enable"],
            "start_ip": rule["start_ip"],
            "end_ip": rule["end_ip"],
            "protocol": protocol,
            "interface": interface,
            "direction": rule["direction"],
            "wan_port": rule["wan_port"],
        }))
    return snapshot


async def _fh_restore_snapshot(client: GenieAcsClient, device_id: str,
                               snapshot: list[tuple[str, dict]]) -> dict:
    """Pasang ulang semua aturan snapshot; kegagalan satu aturan
    tidak menghentikan pemulihan aturan lain. Hasil kosong berarti
    seluruh snapshot pulih."""
    failed: list[str] = []
    failed_transient: list[str] = []
    queued: list[str] = []
    for idx, old_fields in snapshot:
        res = await _send_fh_rule(
            client, device_id, idx, old_fields, include_defaults=True)
        failed.extend(res["failed"])
        failed_transient.extend(res["failed_transient"])
        queued.extend(res["queued"])
    # Task pemulihan terantre (202) belum diterima perangkat dan
    # bisa fault saat inform berikutnya tanpa pernah diperiksa
    # lagi: perlakukan sebagai gagal sesaat supaya job di-retry
    # dan pemulihan dinilai ulang, bukan lanjut mengisi aturan
    # baru lalu menjawab sukses di atas snapshot yang belum pulih
    # (putaran 122). Pola sama dengan addObject terantre di bawah.
    failed_transient.extend(queued)
    return {"sent": [], "queued": queued, "failed": failed,
            "failed_transient": failed_transient}


async def edit_fh_acl(client: GenieAcsClient, device_id: str,
                      fields: dict, *, saved_snapshot=None,
                      snapshot_store=None) -> dict:
    """Saklar utama + CRUD aturan ACL FiberHome.

    action: set_master (acl_enable), add, update (index), delete
    (index). Tambah aturan memakai ulang instance kosong sisa
    addObject yang pengisiannya gagal (idempoten terhadap retry,
    pola add_port_mapping).

    saved_snapshot/snapshot_store: snapshot aturan lama yang
    dipersist pemanggil (payload job) SEBELUM addObject pertama.
    Firmware mereset aturan lama saat addObject; bila pemulihan
    gagal sesaat, retry membaca device yang aturannya sudah
    kosong dan snapshot dari device tidak lagi memuat isi
    aslinya — tanpa snapshot tersimpan, retry mengisi instance
    kosong dengan aturan baru dan aturan lama hilang diam-diam
    (temuan putaran 56).
    """
    action = str(fields.get("action") or "set_master")
    if action == "set_master":
        # ACL.Enable dan RemoteAccess adalah gerbang berlapis akses
        # web WAN: dikirim bersama dalam satu task supaya tidak ada
        # keadaan setengah (ACL izin tapi web-server WAN mati).
        params: dict[str, tuple] = {}
        sent: list[str] = []
        # _fh_bool, bukan isinstance(bool): enqueue menerima bentuk
        # _strict_bool ("true"/1) dan payload seperti itu dulu lolos
        # enqueue lalu gagal permanen di sini (putaran 110). Kunci
        # yang ada tetapi tak terbaca gagal jujur, tidak dilewati.
        for key, path in (
                ("acl_enable", f"{FH_ACL_BASE}.Enable"),
                ("remote_access",
                 "InternetGatewayDevice.UserInterface"
                 ".X_FH_WebUserInfo.RemoteAccess")):
            if key not in fields:
                continue
            parsed = _fh_bool(fields[key])
            if parsed is None:
                raise AcsError(f"{key} must be boolean")
            params[path] = ("1" if parsed else "0", "xsd:string")
            sent.append(key)
        if not params:
            raise AcsError("acl_enable or remote_access must be boolean")
        try:
            queued = await client.set_params(device_id, params, timeout=45.0)
        except AcsError as exc:
            if getattr(exc, "transient", False):
                return {"sent": [], "queued": [], "failed": [],
                        "failed_transient": sent}
            return {"sent": [], "queued": [], "failed": sent,
                    "failed_transient": []}
        return {"sent": [] if queued else sent,
                "queued": sent if queued else [],
                "failed": [], "failed_transient": []}
    if action == "delete":
        index = fields.get("index")
        if type(index) is not int or not 1 <= index <= 64:
            raise AcsError("invalid rule index")
        queued = await client.delete_object(
            device_id, f"{FH_ACL_BASE}.Rule.{index}")
        return {"sent": [] if queued else ["acl_rule"],
                "queued": ["acl_rule"] if queued else [],
                "failed": [], "failed_transient": []}
    if action not in ("add", "update"):
        raise AcsError(f"Unknown ACL action: {action}")
    rule_fields = {k: fields[k] for k in FH_ACL_RULE_FIELDS if k in fields}
    for key in ("protocol", "interface"):
        if isinstance(rule_fields.get(key), str):
            rule_fields[key] = ascii_upper(rule_fields[key])
    if action == "update":
        index = fields.get("index")
        if type(index) is not int or not 1 <= index <= 64:
            raise AcsError("invalid rule index")
        return await _send_fh_rule(
            client, device_id, index, rule_fields, include_defaults=False)
    # add: firmware HG6045F3 me-RESET semua rule lama jadi kosong
    # saat addObject (bug terkonfirmasi SmartOLT live), jadi snapshot
    # aturan lama dipasang ulang sesudah addObject sebelum aturan
    # baru diisi.
    if saved_snapshot is None:
        # Snapshot hanya seutuh pohon ACS saat dibaca: aturan
        # yang dibuat lewat web UI CPE atau subtree yang belum
        # ter-refresh tidak terlihat, lalu addObject meresetnya
        # dan pemulihan tidak pernah memasangnya kembali —
        # aturan keamanan hilang diam-diam dengan job sukses
        # (289 D3). Refresh subtree ACL dulu seperti
        # _open_fh_wan_default; refresh terantre berarti keadaan
        # belum terbukti utuh, gagal sesaat supaya retry
        # membaca pohon sesudah inform. Retry ber-snapshot
        # tersimpan tidak perlu refresh: snapshotnya sudah
        # keadaan pra-addObject yang otoritatif.
        queued = await client.refresh(device_id, FH_ACL_BASE)
        if queued:
            return {"sent": [], "queued": [], "failed": [],
                    "failed_transient": ["acl_rule"]}
    before = await client.get_device(device_id)
    if before is None:
        raise AcsError("Device not found in ACS")
    acl = (before.get("InternetGatewayDevice") or {}).get("X_FH_ACL") or {}
    instances = _instances(acl.get("Rule"))
    empties = [idx for idx, node in instances if _fh_rule_empty(node)]
    if saved_snapshot is not None:
        snapshot = [(str(idx), dict(old)) for idx, old in saved_snapshot]
    else:
        snapshot = _fh_snapshot_from_device(acl)
    snapshot_idx = {idx for idx, _old in snapshot}
    extra_empties = [idx for idx in empties if idx not in snapshot_idx]
    if saved_snapshot is not None:
        # Retry sesudah addObject pernah jalan: pulihkan snapshot
        # tersimpan dulu (aturan ter-reset kembali utuh), baru isi
        # instance kosong di luar snapshot. Pemulihan belum tuntas
        # berarti aturan baru belum boleh diisi.
        res = await _fh_restore_snapshot(client, device_id, snapshot)
        if res["failed"] or res["failed_transient"]:
            return res
        if extra_empties:
            return await _send_fh_rule(
                client, device_id, extra_empties[0], rule_fields,
                include_defaults=True)
        # Instance baru belum ada (addObject sebelumnya masih
        # terantre): lanjut ke addObject di bawah, snapshot yang
        # sama dipasang ulang sesudahnya.
    elif len(extra_empties) == 1:
        # Satu instance kosong sisa addObject yang pemulihannya
        # tuntas: pakai ulang (idempoten terhadap retry).
        return await _send_fh_rule(
            client, device_id, extra_empties[0], rule_fields,
            include_defaults=True)
    elif len(extra_empties) > 1 and snapshot:
        # Banyak instance kosong di samping aturan utuh tanpa
        # snapshot tersimpan: pemulihan percobaan lama (sebelum
        # snapshot dipersist) mungkin belum tuntas dan isi aturan
        # ter-reset sudah tidak ada di perangkat. Mengisi satu
        # kosong lalu menjawab sukses akan menyembunyikan kehilangan
        # itu; gagal jujur supaya operator memeriksa tabel ACL.
        raise AcsError(
            "Found multiple empty ACL rule instances; the old rules "
            "may have been reset by a previous attempt, check the "
            "ACL table before adding a rule")
    # Persist snapshot SEBELUM addObject mereset aturan lama.
    if snapshot_store is not None and saved_snapshot is None and snapshot:
        await snapshot_store(snapshot)
    before_idx = {i for i, _n in instances}
    # addObject terantre (202) atau task yang sama masih pending
    # BUKAN selesai: task itu mereset aturan lama dan membuat
    # instance kosong saat inform berikutnya, sedangkan pemulihan
    # snapshot dan pengisian aturan baru tidak pernah jalan.
    # Jawab gagal sesaat supaya job di-retry; retry memulihkan
    # snapshot tersimpan lalu mengisi instance kosongnya
    # (putaran 74). Penjaga pending mencegah addObject kedua
    # selagi yang pertama belum tereksekusi.
    add_state = await add_object_guarded(
        client, device_id, f"{FH_ACL_BASE}.Rule")
    if add_state != "sent":
        return {"sent": [], "queued": [], "failed": [],
                "failed_transient": ["acl_rule"]}
    after = await client.get_device(device_id)
    acl_after = ((after or {}).get("InternetGatewayDevice") or {})\
        .get("X_FH_ACL") or {}
    new_idx = [i for i, _n in _instances(acl_after.get("Rule"))
               if i not in before_idx]
    if not new_idx:
        raise new_instance_unread_error(
            "New ACL rule instance not found after addObject")
    # Pasang ulang aturan lama yang ter-reset addObject; aturan
    # baru hanya diisi sesudah pemulihan tuntas.
    res = await _fh_restore_snapshot(client, device_id, snapshot)
    if res["failed"] or res["failed_transient"]:
        return res
    return await _send_fh_rule(
        client, device_id, new_idx[0], rule_fields, include_defaults=True)


def new_instance_unread_error(message: str) -> AcsError:
    """Instance baru belum terbaca sesudah addObject terkirim.

    Pohon ACS bisa belum konsisten sesaat sesudah task addObject
    selesai (HTTP 200) sehingga get_device berikutnya belum
    memuat instance-nya. Itu keadaan sesaat, bukan penolakan
    device: retry job menemukan instance kosong itu lewat
    jalur pakai-ulang dan mengisinya. AcsError permanen di titik
    ini menutup job padahal percobaan berikutnya berhasil
    (putaran 104 D7). Penolakan nyata device (mis. batas
    instance) tetap berakhir gagal sesudah retry habis dengan
    pesan yang sama."""
    return AcsError(message, transient=True)


async def edit_generic_params(client: GenieAcsClient, device_id: str,
                              items: list[dict]) -> dict:
    """Satu task untuk semua field generik (path divalidasi whitelist).

    Pertahanan kedua sesudah validator enqueue, dengan aturan yang
    sama (GENERIC_TYPES/GENERIC_MAX_ITEMS satu definisi): job
    lama/korup yang tidak melewati validator enqueue tidak boleh
    mengirim path duplikat (sebelumnya item terakhir menang
    diam-diam), tipe xsd asing, atau nilai bukan teks untuk tipe
    teks ke ACS (putaran 104 D3)."""
    if not isinstance(items, list):
        raise AcsError("generic items must be a list")
    if len(items) > GENERIC_MAX_ITEMS:
        raise AcsError(
            f"Maximum {GENERIC_MAX_ITEMS} parameter per set-params")
    param_values: dict = {}
    failed: list[str] = []
    seen_paths: set[str] = set()
    for item in items:
        if not isinstance(item, dict):
            failed.append("(invalid item)")
            continue
        path = str(item.get("path") or "")
        try:
            # Segmen ManagementServer (kendali ACS atas ONU)
            # ditolak _require_igd_path per segmen utuh.
            _require_igd_path(path)
        except AcsError:
            failed.append(path or "(empty path)")
            continue
        if path in seen_paths:
            failed.append(path)
            continue
        seen_paths.add(path)
        typ = str(item.get("type") or "xsd:string")
        if typ not in GENERIC_TYPES:
            failed.append(path)
            continue
        raw = item.get("value", "")
        try:
            if typ in ("xsd:unsignedInt", "xsd:int"):
                # int() polos menerima bool (True -> 1) dan memotong
                # float pecahan (1.5 -> 1) diam-diam, dan tidak
                # memeriksa rentang unsignedInt: pakai _cast ketat
                # yang sama dengan jalur per-field (F7).
                value = _validate_xsd_int(_cast(raw, "int"), typ)
            elif typ == "xsd:boolean":
                value = _cast(raw, "bool")
            elif not isinstance(raw, str) or len(raw) > 4096:
                # Tipe teks (xsd:string/xsd:dateTime) wajib teks:
                # nilai dict/list/angka dari payload korup
                # sebelumnya terkirim apa adanya ke NBI.
                failed.append(path)
                continue
            elif typ == "xsd:dateTime":
                if not valid_xsd_datetime(raw):
                    failed.append(path)
                    continue
                value = raw
            else:
                value = raw
        except (TypeError, ValueError):
            failed.append(path)
            continue
        param_values[path] = (value, typ)
    if failed:
        raise AcsError("Invalid generic parameters: " + ", ".join(failed))
    if not param_values:
        raise AcsError("No fields to change.")
    queued = await client.set_params(device_id, param_values, timeout=25.0)
    if queued:
        return {"sent": [], "queued": sorted(param_values), "failed": [],
                "failed_transient": []}
    return {"sent": sorted(param_values), "queued": [], "failed": [],
            "failed_transient": []}


_NON_INTERNET_NAME_MARKERS = ("TR069", "TR-069", "MGMT", "MANAGEMENT",
                              "VOIP", "IPTV")


def _wan_service_tokens(service_list) -> set[str]:
    tokens: set[str] = set()
    if isinstance(service_list, str):
        tokens = {t for t in re.split(
            r"[^A-Z0-9]+", ascii_upper(service_list)) if t}
    elif isinstance(service_list, (list, tuple, set, frozenset)):
        for item in service_list:
            tokens.update(t for t in re.split(
                r"[^A-Z0-9]+", ascii_upper(str(item))) if t)
    return tokens


def _vlan_number(value) -> int | None:
    number = strict_int(value)
    return number if number is not None and 1 <= number <= 4094 else None


def _name_has_vid(text: str, vlan: int) -> bool:
    """Nama WAN menyatakan VID persis vlan ini?

    Token VID_<angka> diurai utuh lalu dibandingkan numerik
    (putaran 561): substring "VID_15" juga cocok di dalam
    "VID_150", sehingga koneksi OTHER VLAN 150 terbaca bukti
    internet VLAN 15 dan jalur tulis boleh menyentuh koneksi
    bukan-internet. Awalan nol (VID_015) tetap angka yang sama.

    Digitnya ASCII [0-9] dan dinilai sesudah nol awalan dibuang
    (putaran 658): \\d + int() menerima digit desimal Unicode
    (VID_١٥ terbaca VID_15) dan meledakkan ValueError batas
    konversi int pada token berdigit ribuan dari nama pohon
    ACS rusak, termasuk nol awalan panjang bernilai sah.
    Sisa digit di atas empat tidak pernah VLAN sah (<= 4094),
    jadi int() hanya berjalan pada sisa yang pendek itu.
    """
    for match in re.findall(r"VID_([0-9]+)", text):
        digits = match.lstrip("0")
        if len(digits) <= 4 and int(digits or "0") == vlan:
            return True
    return False


def wan_classification(name=None, service_list=None, vlan=None,
                       mgmt_vlan=None, internet_vlan=None,
                       username=None, kind=None) -> str:
    """Klasifikasi koneksi WAN: internet, non_internet, atau unknown.

    Satu definisi untuk jalur tulis, derive, dan panel. Bukti
    terkuat lebih dulu: X_HW_SERVICELIST, lalu pola nama, lalu
    VLAN. Sesudah replace/authorize pohon ACS bisa baru memuat
    Enable/IP WAN manajemen sedangkan Name dan service list
    belum terbaca; bentuk itu unknown, bukan internet, dan
    jalur tulis tidak boleh menyentuhnya (ONU 7266,
    2026-12-14). VLAN hanya bukti pembeda bila VLAN manajemen
    dan internet berbeda: sama dengan manajemen berarti
    non_internet, sama dengan internet berarti internet hanya
    bila nama/service tidak memberi bukti lawan (keduanya
    sudah dinilai lebih dulu di atas).
    """
    # ascii_upper, bukan upper() (putaran 668, pola 654):
    # upper penuh memetakan ı menjadi I sehingga nama/token
    # "ınternet"/"voıp" terbaca INTERNET/VOIP dan koneksi
    # bukan-internet diklasifikasi dari bukti karangan.
    text = ascii_upper(str(name or ""))
    node_vlan = _vlan_number(vlan)
    mgmt = _vlan_number(mgmt_vlan)
    internet = _vlan_number(internet_vlan)
    tokens = _wan_service_tokens(service_list)
    if tokens:
        if "INTERNET" in tokens:
            return "internet"
        if tokens & {"TR069", "TR-069", "MGMT", "MANAGEMENT",
                     "VOIP", "IPTV"}:
            return "non_internet"
        if "OTHER" in tokens:
            # Huawei hasil setup SmartOLT (ONU 7266, 2026-12-14):
            # PPPoE internet sah bernama 3_OTHER_R_VID_15 dengan
            # service list OTHER. Username PPPoE terbaca plus VLAN
            # internet (atau VID VLAN itu di nama) membuktikan
            # internet; tanpa bukti VLAN itu unknown, bukan
            # non_internet, supaya jalur tulis tetap melewatinya.
            has_user = bool(str(username or "").strip())
            if kind == "ppp" and has_user:
                if internet is not None and internet != mgmt and (
                        node_vlan == internet
                        or _name_has_vid(text, internet)):
                    return "internet"
                if internet is None and node_vlan is not None \
                        and node_vlan != mgmt \
                        and _name_has_vid(text, node_vlan):
                    return "internet"
                return "unknown"
            return "non_internet"
        return "non_internet"
    if any(marker in text for marker in _NON_INTERNET_NAME_MARKERS):
        return "non_internet"
    if "INTERNET" in text:
        return "internet"
    if node_vlan is not None and mgmt is not None and mgmt != internet:
        if node_vlan == mgmt:
            return "non_internet"
        if internet is not None and node_vlan == internet:
            return "internet"
    return "unknown"


def wan_node_vlan(node) -> int | None:
    """VLAN terbaca node WAN mentah (X_HW_VLAN menang atas VLANID)."""
    return _vlan_number(_first_present(
        _val(node, "X_HW_VLAN"), _val(node, "VLANID")))


def wan_node_classification(node, mgmt_vlan=None,
                            internet_vlan=None, kind=None) -> str:
    if kind is None and isinstance(node, dict) \
            and "Username" in node:
        kind = "ppp"
    return wan_classification(
        _val(node, "Name"), _val(node, "X_HW_SERVICELIST"),
        wan_node_vlan(node), mgmt_vlan, internet_vlan,
        username=_val(node, "Username"), kind=kind)


def find_wan_instances(device: dict) -> dict:
    """Semua instance WAN PPP/IP di pohon device (indeks apa pun)."""
    igd = device.get("InternetGatewayDevice") if isinstance(device, dict) else None
    if not isinstance(igd, dict):
        igd = {}
    ppp_list, ip_list = [], []
    for wd_key, wd in _instances(igd.get("WANDevice")):
        for wcd_key, wcd in _instances(wd.get("WANConnectionDevice")):
            for idx, conn in _instances(wcd.get("WANPPPConnection")):
                ppp_list.append({
                    "index": int(wcd_key) if str(wcd_key).isdigit() else wcd_key,
                    "path": (f"InternetGatewayDevice.WANDevice.{wd_key}"
                             f".WANConnectionDevice.{wcd_key}.WANPPPConnection.{idx}"),
                    "node": conn,
                })
            for idx, conn in _instances(wcd.get("WANIPConnection")):
                ip_list.append({
                    "index": int(wcd_key) if str(wcd_key).isdigit() else wcd_key,
                    "path": (f"InternetGatewayDevice.WANDevice.{wd_key}"
                             f".WANConnectionDevice.{wcd_key}.WANIPConnection.{idx}"),
                    "node": conn,
                })
    return {"ppp": ppp_list, "ip": ip_list}


def _acs_scalar(value):
    """Skalar CWMP yang sah dari _value pohon ACS, atau None.

    _value parameter TR-069 selalu skalar (teks/angka/bool):
    dict/list adalah pohon rusak, dan float non-finite (token
    NaN/Infinity yang diterima parser JSON Python) bukan
    pengukuran. Keduanya tidak terbaca (None), pola yang sama
    dengan _text_or_none untuk baris daftar (putaran 154) —
    sebelumnya dict mengalir ke ringkasan sebagai objek pada
    field teks dan NaN menjadi token JSON tidak sah pada
    respons panel (putaran 259)."""
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    return None


def _val(node, key):
    # Node bukan dict (pohon ACS rusak/sebagian): nilai tidak
    # terbaca (None), bukan AttributeError yang menggagalkan
    # seluruh ringkasan device — pola yang sama dengan _sub.
    # _value bukan skalar finite juga tidak terbaca (_acs_scalar).
    if not isinstance(node, dict):
        return None
    item = node.get(key)
    return _acs_scalar(item.get("_value")) if isinstance(item, dict) else None


def _text_or_none(value):
    """Skalar teks dari pohon ACS: str apa adanya, angka menjadi
    teksnya, bentuk lain (bool/dict/list) tidak terbaca.

    _value xsd:string normalnya str; pohon rusak yang membawa
    angka/dict sebelumnya meneruskan nilai mentah ke skema
    respons str sehingga satu device menjatuhkan seluruh daftar
    dengan ValidationError 500 (putaran 154). Float non-finite
    bukan teks pengukuran ("nan"/"inf" adalah karangan) dan
    int raksasa meledakkan str() pada batas digit Python:
    keduanya tidak terbaca (putaran 259)."""
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return str(value) if abs(value) < 10 ** 18 else None
    if isinstance(value, float):
        return str(value) if math.isfinite(value) else None
    return None


def _first_present(*values):
    """Nilai pertama yang benar-benar dilaporkan device.

    None dan string kosong berarti parameter absen; 0 adalah
    laporan sah (CPU 0%, port tanpa link, VLAN tanpa tag) dan
    tidak boleh jatuh ke fallback seperti pola `or` lama
    (putaran 179 D2)."""
    for value in values:
        if value is not None and value != "":
            return value
    return None


def _bounded_pct(value):
    """Persen beban 0..100 dari pohon ACS, atau None.

    CPUUsage 999/-5/bool sebelumnya tampil sebagai beban karangan
    di panel (PctValue hanya menolak non-finite); batas sama
    dengan _pct driver OLT. Nilai di luar batas = tidak terbaca."""
    number = safe_float(value)
    if number is None or not 0 <= number <= 100:
        return None
    return int(number) if number.is_integer() else number


def _counter_or_none(value):
    """Counter device >= 0, atau None bila mustahil.

    Counter negatif/bool/pecahan dari pohon ACS rusak tampil
    sebagai angka karangan (Number(true)=1 di frontend);
    counter sah adalah int unsigned (string angka diterima)."""
    number = strict_int(value)
    if number is None:
        as_float = safe_float(value)
        if as_float is not None and as_float.is_integer():
            number = int(as_float)
    if number is None or not 0 <= number <= 2 ** 64 - 1:
        return None
    return number


def _uptime_or_none(value):
    """Uptime detik 0..100 tahun, atau None (pola _duration_seconds
    driver: durasi mustahil tidak tampil sebagai lama online)."""
    number = _counter_or_none(value)
    if number is None or number > 100 * 365 * 86400:
        return None
    return number


def _vlan_or_none(value):
    """Nomor VLAN 1..4094 dari pohon ACS (sama dengan _as_vlan
    jalur derive): 0 berarti tanpa tag, bukan VLAN 0."""
    number = strict_int(value)
    return number if number is not None and 1 <= number <= 4094 else None


def _mru_or_none(value):
    """MRU PPP 128..65535 (RFC 1661): 0 berarti belum ternegosiasi,
    bukan MRU yang boleh diganti MaxMRUSize diam-diam."""
    number = strict_int(value)
    return number if number is not None and 128 <= number <= 65535 else None


_MAC_RE = re.compile(
    r"^(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}$"
    r"|^(?:[0-9A-Fa-f]{4}\.){2}[0-9A-Fa-f]{4}$")


def _mac_or_none(value):
    """MAC unicast sah dari pohon ACS atau None (putaran 179 D14).

    Bentuk rusak ("zz:zz"), broadcast, multicast (bit I/G
    oktet pertama), dan MAC nol bukan MAC host: menampilkannya
    sebagai MAC WAN mengarang identitas interface."""
    if not isinstance(value, str) or not _MAC_RE.fullmatch(value.strip()):
        return None
    digits = re.sub(r"[^0-9A-Fa-f]", "", value)
    first = int(digits[:2], 16)
    if first & 1 or digits.lower() == "0" * 12:
        return None
    return value.strip()


def _mask_or_none(value):
    """Subnet mask kontigu kanonis dari pohon ACS atau None.

    parse_netmask bersama (putaran 497 D1): token prefix
    polos "24" bukan mask titik render perangkat dan tidak
    boleh dikarang menjadi 255.255.255.0.
    """
    return parse_netmask(value)


def _dns_or_none(value):
    """Daftar DNS ACS: hanya token IPv4 host sah yang tampil."""
    if not isinstance(value, str):
        return None
    valid = [p for token in value.replace(";", ",").split(",")
             if (p := parse_host_ipv4(token.strip())) is not None]
    return ",".join(valid) if valid else None


def _ipv4_report_absent(value) -> bool:
    """Parameter IPv4 dilaporkan device sebagai kosong terbukti.

    String kosong dan sentinel 0.0.0.0 yang benar-benar ada di
    pohon ACS adalah laporan perangkat "tidak terpasang",
    berbeda dari parameter absen (pohon sebagian, _val None)
    dan token rusak (999.999.999.999, multicast) yang sama-sama
    terbaca None sesudah parse_host_ipv4/_mask_or_none. Tanpa
    pembeda ini derive WAN tidak bisa membedakan gateway/mask
    yang memang dilepas di perangkat dari parameter yang belum
    ter-refresh (putaran 285 D, pola vlan_untagged 216)."""
    return isinstance(value, str) and value.strip() in ("", "0.0.0.0")


def _dns_list_state(value) -> tuple[bool, bool]:
    """(daftar utuh, token pertama sah) untuk DNSServers mentah.

    _dns_or_none membuang token yang bukan IPv4 host sah
    (IPv6, token rusak, sentinel campuran) tanpa penanda:
    daftar hasil saringan itu bukan daftar perangkat yang
    terbaca utuh, dan token sah pertama sesudah token buangan
    bukan DNS primer perangkat (putaran 287 D4). Daftar utuh
    hanya bila setiap token tak kosong adalah IPv4 host sah;
    token pertama sah berarti primer hasil saringan memang
    primer perangkat walau token berikutnya rusak."""
    if not isinstance(value, str):
        return False, False
    tokens = [t.strip() for t in value.replace(";", ",").split(",")
              if t.strip()]
    if not tokens:
        return False, False
    first_valid = parse_host_ipv4(tokens[0]) is not None
    complete = all(parse_host_ipv4(t) is not None for t in tokens)
    return complete, first_valid


def _dns_report_absent(value) -> bool:
    """DNSServers dilaporkan device sebagai daftar kosong terbukti.

    String kosong atau daftar yang seluruh tokennya sentinel
    0.0.0.0 adalah laporan "tanpa DNS"; token rusak lain
    adalah tidak diketahui, bukan bukti daftar kosong."""
    if not isinstance(value, str):
        return False
    tokens = [t.strip() for t in value.replace(";", ",").split(",")
              if t.strip()]
    return not tokens or all(t == "0.0.0.0" for t in tokens)


def _speed_or_none(value):
    """Speed negosiasi LAN (Mbps) 0..100000, atau None.

    0 adalah laporan port tanpa link dan dipertahankan apa
    adanya; nilai bukan angka adalah tidak terbaca."""
    number = _counter_or_none(value)
    return number if number is not None and number <= 100_000 else None


def _sub(node, *keys):
    for key in keys:
        if not isinstance(node, dict):
            return None
        node = node.get(key)
    return node


def _instance_present(device: dict, object_name: str) -> bool:
    """Instance TR-069 ini masih ada di pohon device?

    Ada berarti node instance memuat sekurang-kurangnya satu
    parameter bernilai (descendant ber-`_value`): placeholder
    kosong {} yang ditinggalkan reset firmware (aturan
    FiberHome, putaran 263 D5) bukan instance yang hidup."""
    node = _sub(device, *object_name.split("."))
    if not isinstance(node, dict):
        return False
    stack = [node]
    while stack:
        current = stack.pop()
        if isinstance(current, dict):
            if "_value" in current:
                return True
            stack.extend(current.values())
    return False


def _wlan_password(node: dict):
    def _v(parent, key):
        child = parent.get(key) if isinstance(parent, dict) else None
        return child.get("_value") if isinstance(child, dict) else None
    # Subpohon PreSharedKey rusak (bukan dict) adalah kata sandi
    # tidak terbaca, bukan AttributeError yang menggagalkan
    # seluruh ringkasan device (putaran 263 D11).
    psk_parent = node.get("PreSharedKey") if isinstance(node, dict) else None
    psk = psk_parent.get("1") if isinstance(psk_parent, dict) else None
    value = _v(psk, "KeyPassphrase") or _v(node, "KeyPassphrase")
    if not isinstance(value, str) or not value:
        return None
    if len(value) == 64 and all(c in "0123456789abcdefABCDEF" for c in value):
        return None
    return value


def _port_mappings(node, base_path: str) -> list[dict]:
    out = []
    for idx, pm in _instances(node.get("PortMapping")):
        out.append({
            "index": int(idx) if idx.isdigit() else idx,
            "path": f"{base_path}.PortMapping.{idx}",
            "enabled": _val(pm, "PortMappingEnabled"),
            "description": _val(pm, "PortMappingDescription"),
            "external_port": _val(pm, "ExternalPort"),
            "external_port_end": _val(pm, "ExternalPortEndRange"),
            "internal_port": _val(pm, "InternalPort"),
            "internal_client": _val(pm, "InternalClient"),
            "protocol": _val(pm, "PortMappingProtocol"),
            "remote_host": _val(pm, "RemoteHost"),
            "lease_duration": _val(pm, "PortMappingLeaseDuration"),
        })
    return out


def _fh_acl_summary(igd: dict, info: dict) -> dict | None:
    """ACL FiberHome (X_FH_ACL) untuk kartu Security varian FiberHome.

    None bila device bukan FiberHome. Device FiberHome yang subtree
    ACL-nya belum pernah di-refresh menjawab enable None + rules
    kosong supaya kartu tetap tampil dan tombol refresh memuatnya,
    bukan menyamar sebagai kartu Security Huawei yang serba kosong.
    """
    acl = igd.get("X_FH_ACL")
    # Manufacturer/ModelName adalah parameter teks: daun rusak
    # bertipe angka/bool atau spasi saja bukan manufacturer
    # terbaca (putaran 631). str() lama mengubahnya menjadi
    # teks bukan-Huawei sehingga HG6 Huawei terklasifikasi
    # FiberHome dan edit ACL FiberHome bisa terkirim ke device
    # yang bukan FiberHome. Spasi tepi teks sah dibuang supaya
    # model terbaca tetap terklasifikasi.
    raw_manufacturer = _val(info, "Manufacturer")
    manufacturer = raw_manufacturer.strip() \
        if isinstance(raw_manufacturer, str) else ""
    raw_model = _val(info, "ModelName")
    model = raw_model.strip() if isinstance(raw_model, str) else ""
    # Awalan model HG6 saja tidak cukup: Huawei HG6245/HG6302
    # juga berawalan HG6. Klasifikasi FiberHome menuntut subtree
    # ACL, manufacturer FiberHome, atau model HG6 dengan
    # manufacturer terbaca yang bukan Huawei (putaran 104 D3).
    hg6_non_huawei = model.upper().startswith("HG6")\
        and bool(manufacturer)\
        and "huawei" not in manufacturer.lower()
    is_fh = isinstance(acl, dict)\
        or "fiberhome" in manufacturer.lower() or hg6_non_huawei
    if not is_fh:
        return None
    if not isinstance(acl, dict):
        return {"enable": None, "mode": None, "remote_access": None,
                "rules": []}
    rules = []
    for idx, node in _instances(acl.get("Rule")):
        # Field belum termuat menjawab None, bukan "ALL"/"WAN"/"":
        # form edit yang mengirim ringkasan apa adanya tidak
        # boleh melebarkan aturan yang belum terbaca.
        rule = _fh_rule_from_node(node)
        rules.append({
            "index": int(idx) if idx.isdigit() else idx,
            "enable": rule["enable"],
            "start_ip": rule["start_ip"],
            "end_ip": rule["end_ip"],
            "protocol": rule["protocol"],
            "interface": rule["interface"],
            "direction": rule["direction"],
            "wan_port": rule["wan_port"],
        })
    rules.sort(key=lambda r: r["index"] if isinstance(r["index"], int) else 0)
    return {
        "enable": _fh_bool(_val(acl, "Enable")),
        "mode": _val(acl, "AclMode"),
        # Gerbang ketiga akses web WAN FiberHome: switch web-server
        # sisi WAN, terpisah dari ACL (terbukti SmartOLT live:
        # ACL benar tapi RemoteAccess=0 membuat port 80/443 tertutup).
        "remote_access": _fh_bool(_val(
            _sub(igd, "UserInterface", "X_FH_WebUserInfo"), "RemoteAccess")),
        "rules": rules,
    }


def _fh_bool(value) -> bool | None:
    """Bool TR-069 yang terbaca pasti; bentuk lain None (tidak
    terbaca), tidak pernah ditebak."""
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in ("1", "true"):
            return True
        if lowered in ("0", "false"):
            return False
        return None
    if value in (1, True):
        return True
    if value in (0, False):
        return False
    return None


def device_identity(device: dict) -> tuple:
    """(device_id, serial_number) device ACS tanpa ringkasan penuh.

    Satu definisi ekstraksi identitas yang sama dengan
    device_summary: penyaringan scope dan pencocokan daftar device
    hanya butuh dua nilai ini, sedangkan device_summary membangun
    seluruh kartu (PPP, LAN, hosts, security, voice) per device.
    Membangun ringkasan penuh untuk device tenant lain yang akan
    dibuang penyaring scope adalah kerja sia-sia di jalur status
    dan faults (putaran 57).
    """
    # Serial dibaca dari kedua akar model data: device TR-181
    # (Device.) tidak punya InternetGatewayDevice, dan membaca
    # akar IGD saja membuat device itu tidak pernah cocok ke ONU
    # mana pun (tidak terlihat pengguna ter-scope, tanpa atribusi
    # untuk Superadmin) padahal pencarian device per serial di
    # jalur lain sudah memeriksa kedua akar.
    serial = tree_get(device, "InternetGatewayDevice.DeviceInfo.SerialNumber")
    if not serial:
        serial = tree_get(device, "Device.DeviceInfo.SerialNumber")
    device_id = device.get("_id") if isinstance(device, dict) else None
    # Identitas adalah teks: _id/serial bukan skalar teks (pohon
    # rusak) tidak terbaca, bukan objek yang mengalir ke
    # pencocokan scope dan field teks ringkasan (putaran 259).
    return _text_or_none(device_id), _text_or_none(serial)


def wan_entries(device: dict) -> dict:
    """Entri WAN PPP/IP persis seperti kunci "ppp"/"ip" device_summary.

    Satu definisi konstruksi entri WAN: device_summary memakainya
    untuk kartu PPP/IP, sedangkan jalur yang hanya membaca entri
    WAN (pencocokan username PPPoE, derive mode WAN Detail
    ONU, pemindaian device basi) tidak lagi membayar pembangunan
    seluruh kartu ringkasan (WLAN, hosts, voice, security, survey)
    per device. Terukur lokal putaran 102: device_summary penuh
    0,20 ms/device pada pohon realistis (24 host, 4 WLAN, 8 port
    mapping), jadi daftar device Settings membangun ratusan kartu
    yang langsung dibuang hanya untuk membaca tujuh skalar, dan
    tiap pencocokan PPPoE membangun ulang ringkasan yang sama.
    Nilai entri identik byte-per-byte dengan device_summary karena
    konstruksinya memang dipindah ke sini, bukan ditulis ulang.
    """
    wan = find_wan_instances(device if isinstance(device, dict) else {})
    ppp_out = []
    for entry in wan["ppp"]:
        node = entry["node"]
        ppp_out.append({
            "index": entry["index"],
            "path": entry["path"],
            "name": _val(node, "Name"),
            "enable": _val(node, "Enable"),
            "username": _val(node, "Username"),
            # Kata sandi PPPoE terbaca di Huawei; pemilik mengizinkan
            # tampil di panel TR-069 (2026-12-04). Endpoint manajer.
            "password": _val(node, "Password") or None,
            "connection_status": _val(node, "ConnectionStatus"),
            "connection_type": _val(node, "ConnectionType"),
            "external_ip": parse_host_ipv4(_val(node, "ExternalIPAddress")),
            "mac": _mac_or_none(_val(node, "MACAddress")),
            # X_HW_VLAN yang dilaporkan (termasuk 0 = tanpa tag)
            # menang atas VLANID: fallback `or` lama mengadopsi
            # VLANID basi saat perangkat menyatakan tanpa tag.
            # Laporan 0 yang eksplisit ikut ditandai vlan_untagged
            # (putaran 216 D): _vlan_or_none menyamakan 0 dan
            # parameter absen menjadi None, jadi tanpa penanda
            # ini derive WAN tidak bisa membedakan "perangkat
            # menyatakan tanpa tag" (wan_vlan lama terbukti basi)
            # dari pohon sebagian (wan_vlan lama harus bertahan).
            "vlan": _vlan_or_none(_first_present(
                _val(node, "X_HW_VLAN"), _val(node, "VLANID"))),
            "vlan_untagged": strict_int(_first_present(
                _val(node, "X_HW_VLAN"), _val(node, "VLANID"))) == 0,
            "nat": _val(node, "NATEnabled"),
            "service_list": _val(node, "X_HW_SERVICELIST"),
            "classification": wan_node_classification(node, kind="ppp"),
            "uptime": _uptime_or_none(_val(node, "Uptime")),
            "service_name": _val(node, "PPPoEServiceName"),
            "trigger": _val(node, "ConnectionTrigger"),
            # CurrentMRUSize yang dilaporkan tetapi mustahil (0)
            # adalah tidak terbaca, bukan alasan memakai Max.
            "mru": _mru_or_none(_first_present(
                _val(node, "CurrentMRUSize"), _val(node, "MaxMRUSize"))),
            "max_mru": _mru_or_none(_val(node, "MaxMRUSize")),
            "port_mappings": _port_mappings(node, entry["path"]),
        })
    ip_out = []
    for entry in wan["ip"]:
        node = entry["node"]
        dns_complete, dns_first_valid = _dns_list_state(
            _val(node, "DNSServers"))
        ip_out.append({
            "index": entry["index"],
            "path": entry["path"],
            "name": _val(node, "Name"),
            "enable": _val(node, "Enable"),
            "connection_type": _val(node, "ConnectionType"),
            "addressing_type": _val(node, "AddressingType"),
            "external_ip": parse_host_ipv4(_val(node, "ExternalIPAddress")),
            "subnet_mask": _mask_or_none(_val(node, "SubnetMask")),
            "gateway": parse_host_ipv4(_val(node, "DefaultGateway")),
            "dns": _dns_or_none(_val(node, "DNSServers")),
            # Penanda kosong terbukti trio statis (putaran 285 D):
            # mask/gateway/DNS yang dilaporkan kosong eksplisit
            # membuktikan simpanan lama basi, sedangkan parameter
            # absen atau token rusak adalah tidak diketahui.
            "mask_absent": _ipv4_report_absent(_val(node, "SubnetMask")),
            "gateway_absent": _ipv4_report_absent(
                _val(node, "DefaultGateway")),
            "dns_absent": _dns_report_absent(_val(node, "DNSServers")),
            # Kelengkapan daftar DNS (putaran 287 D4): daftar
            # hasil saringan _dns_or_none hanya terbukti utuh
            # bila semua token mentah sah; token pertama sah
            # membuktikan primernya walau daftar tidak utuh.
            "dns_complete": dns_complete,
            "dns_first_valid": dns_first_valid,
            "mac": _mac_or_none(_val(node, "MACAddress")),
            "connection_status": _val(node, "ConnectionStatus"),
            "vlan": _vlan_or_none(_first_present(
                _val(node, "X_HW_VLAN"), _val(node, "VLANID"))),
            # Penanda tanpa-tag yang sama dengan cabang PPP di
            # atas (putaran 216 D).
            "vlan_untagged": strict_int(_first_present(
                _val(node, "X_HW_VLAN"), _val(node, "VLANID"))) == 0,
            "nat": _val(node, "NATEnabled"),
            "service_list": _val(node, "X_HW_SERVICELIST"),
            "classification": wan_node_classification(node, kind="ip"),
            "port_mappings": _port_mappings(node, entry["path"]),
        })
    return {"ppp": ppp_out, "ip": ip_out}


def device_list_row(device: dict) -> dict:
    """Skalar baris daftar device Settings TR-069 tanpa ringkasan penuh.

    Nilai identik dengan subset device_summary yang dibaca
    list_devices (identitas dari device_identity, skalar
    DeviceInfo akar IGD yang sama, _lastInform, dan
    VirtualParameters.OpticalPower): daftar device tidak lagi
    membangun kartu PPP/WLAN/hosts/voice/security per device
    hanya untuk menampilkan tujuh kolom ini (putaran 102 E).
    """
    if not isinstance(device, dict):
        device = {}
    igd = device.get("InternetGatewayDevice")
    if not isinstance(igd, dict):
        igd = {}
    info = igd.get("DeviceInfo")
    if not isinstance(info, dict):
        info = {}
    device_id, serial = device_identity(device)
    return {
        # device_id bukan teks menjadi teks angkanya atau None
        # (identik subset device_summary); pemanggil daftar
        # mengisi string kosong untuk skema respons wajib str.
        "device_id": _text_or_none(device_id),
        "manufacturer": _text_or_none(_val(info, "Manufacturer")),
        "model": _text_or_none(_val(info, "ModelName")),
        "product_class": _text_or_none(_val(info, "ProductClass")),
        "serial_number": _text_or_none(serial),
        "software_version": _text_or_none(_val(info, "SoftwareVersion")),
        "last_inform": _text_or_none(device.get("_lastInform")),
        "optical_power": _optical_power(device),
    }


def fh_acl_of(device: dict) -> dict | None:
    """Bagian fh_acl device_summary saja (ACL FiberHome).

    Pembuka akses WAN bawaan sesudah pendaftaran pertama hanya
    membaca fh_acl; membangun seluruh ringkasan untuk itu adalah
    kerja sia-sia yang sama dengan device_list_row. Penjaga akar
    rusak sama seperti device_summary.
    """
    if not isinstance(device, dict):
        device = {}
    igd = device.get("InternetGatewayDevice")
    if not isinstance(igd, dict):
        igd = {}
    info = igd.get("DeviceInfo")
    if not isinstance(info, dict):
        info = {}
    return _fh_acl_summary(igd, info)


def device_summary(device: dict) -> dict:
    """Ringkasan device ACS untuk API panel TR-069 manager.

    Memuat password PPPoE dan WiFi atas izin pemilik
    (2026-12-04) untuk panel manager; docstring lama yang
    mengklaim tanpa password dibetulkan putaran 121 supaya
    pemanggil berikutnya tidak mengira ringkasan ini aman
    diteruskan ke peran non-manager.

    Bentuk mengikuti kartu-kartu halaman device SmartOLT: General,
    PPP/IP Interface, Port Forward, LAN DHCP, LAN Ports + Counters,
    Wireless LAN + Counters, Hosts, Security, Voice, Device Log.
    Nilai yang belum pernah di-refresh di ACS tampil None (jujur),
    frontend menawarkan refresh per kartu.
    """
    # Akar pohon bukan dict (balasan NBI rusak/sebagian) berarti
    # tidak ada yang terbaca, bukan AttributeError: ringkasan
    # menjawab serba None dan panel menawarkan refresh.
    if not isinstance(device, dict):
        device = {}
    igd = device.get("InternetGatewayDevice")
    if not isinstance(igd, dict):
        igd = {}
    info = igd.get("DeviceInfo")
    if not isinstance(info, dict):
        info = {}

    def val(node, key):
        return _val(node, key)

    # Entri WAN satu definisi dengan wan_entries (putaran 102 E):
    # jalur ringan pencocokan/derive memakai konstruksi yang sama,
    # bukan salinan kedua yang bisa menyimpang diam-diam.
    wan = wan_entries(device)
    ppp_out = wan["ppp"]
    ip_out = wan["ip"]

    # LANDevice.1 bukan dict (pohon ACS rusak/sebagian) berarti
    # WLAN tidak terbaca, bukan AttributeError 500 (putaran 104
    # D15): pola yang sama dengan penjaga akar di atas.
    lan = _sub(igd, "LANDevice", "1")
    if not isinstance(lan, dict):
        lan = {}
    wlan_out = []
    for idx, node in _instances(lan.get("WLANConfiguration")):
        associated = []
        for _ai, an in _instances(node.get("AssociatedDevice")):
            associated.append({
                # MAC/IP divalidasi seperti jalur WAN (putaran
                # 297): nilai mustahil dari pohon ACS rusak
                # tampil tidak terbaca, bukan sebagai fakta.
                "mac": _mac_or_none(val(an, "AssociatedDeviceMACAddress")),
                "ip": parse_host_ipv4(
                    val(an, "AssociatedDeviceIPAddress")),
                "signal": val(an, "X_HW_RSSI") or val(an, "SignalStrength"),
                "authenticated": val(an, "AssociatedDeviceAuthenticationState"),
            })
        wlan_out.append({
            "index": int(idx) if idx.isdigit() else idx,
            "ssid": val(node, "SSID"),
            "bssid": _mac_or_none(val(node, "BSSID")),
            "status": val(node, "Status"),
            "enable": val(node, "Enable"),
            "radio_enabled": val(node, "RadioEnabled"),
            "channel": val(node, "Channel"),
            "auto_channel": val(node, "AutoChannelEnable"),
            "standard": val(node, "Standard") or val(node, "X_HW_Standard"),
            "rf_band": val(node, "X_HW_RFBand"),
            "channel_width": val(node, "X_HW_CurrentOperatingChannelBandwidth"),
            "ssid_broadcast": val(node, "SSIDAdvertisementEnabled"),
            "beacon_type": val(node, "BeaconType"),
            "wpa_encryption": val(node, "IEEE11iEncryptionModes") or val(node, "WPAEncryptionModes"),
            "regulatory_domain": val(node, "RegulatoryDomain"),
            "tx_power": _bounded_pct(val(node, "TransmitPower")),
            "tx_power_supported": val(node, "TransmitPowerSupported"),
            "max_devices": val(node, "X_HW_AssociateNum"),
            "wmm": val(node, "WMMEnable"),
            "mac_filter": val(node, "MACAddressControlEnabled"),
            # Kata sandi WiFi terbaca di Huawei (keputusan pemilik
            # 2026-12-04: boleh ditampilkan di panel). Nilai 64 hex
            # adalah PSK turunan, bukan kata sandi: jangan tampilkan.
            "password": _wlan_password(node),
            "total_associations": _counter_or_none(
                val(node, "TotalAssociations")),
            "associated": associated,
            "counters": {
                "bytes_sent": _counter_or_none(val(node, "TotalBytesSent")),
                "bytes_received": _counter_or_none(val(node, "TotalBytesReceived")),
                "packets_sent": _counter_or_none(val(node, "TotalPacketsSent")),
                "packets_received": _counter_or_none(val(node, "TotalPacketsReceived")),
                "psk_failures": _counter_or_none(val(node, "TotalPSKFailures")),
                "integrity_failures": _counter_or_none(val(node, "TotalIntegrityFailures")),
            },
        })

    host_cfg = lan.get("LANHostConfigManagement")
    if not isinstance(host_cfg, dict):
        host_cfg = {}
    ip_iface = {}
    for _idx, node in _instances(host_cfg.get("IPInterface")):
        ip_iface = {"ip": parse_host_ipv4(
                        val(node, "IPInterfaceIPAddress")),
                    "subnet": _mask_or_none(
                        val(node, "IPInterfaceSubnetMask"))}
        break

    lan_ports = []
    for idx, node in _instances(lan.get("LANEthernetInterfaceConfig")):
        stats = node.get("Stats") or {}
        lan_ports.append({
            "index": int(idx) if idx.isdigit() else idx,
            "name": val(node, "Name"),
            "enable": val(node, "Enable"),
            "status": val(node, "Status"),
            "mac": _mac_or_none(val(node, "MACAddress")),
            # Speed hanya dari X_HW_Speed ternegosiasi
            # (putaran 297): X_HW_Speed absen berarti speed
            # tidak diketahui, bukan kapasitas MaxBitRate —
            # bentuk lama menyajikan kapasitas sebagai speed
            # tautan dan melewati batas _speed_or_none
            # (sentinel 2147483647 dan negatif lolos mentah).
            # MaxBitRate dibatasi helper yang sama; -1
            # (auto) menjadi tidak terbaca.
            "speed": _speed_or_none(val(node, "X_HW_Speed")),
            "max_bit_rate": _speed_or_none(val(node, "MaxBitRate")),
            "duplex": val(node, "X_HW_DuplexMode") or val(node, "DuplexMode"),
            "duplex_mode": val(node, "DuplexMode"),
            "l3_enable": val(node, "X_HW_L3Enable"),
            "flow_control": val(node, "X_HW_FlowCtrlEnable"),
            "counters": {
                "bytes_sent": _counter_or_none(val(stats, "BytesSent")),
                "bytes_received": _counter_or_none(val(stats, "BytesReceived")),
                "packets_sent": _counter_or_none(val(stats, "PacketsSent")),
                "packets_received": _counter_or_none(val(stats, "PacketsReceived")),
                "errors_sent": _counter_or_none(val(stats, "ErrorsSent")),
                "errors_received": _counter_or_none(val(stats, "ErrorsReceived")),
                "discard_sent": _counter_or_none(val(stats, "DiscardPacketsSent")),
                "discard_received": _counter_or_none(val(stats, "DiscardPacketsReceived")),
            },
        })

    hosts = []
    for _idx, node in _instances(_sub(lan, "Hosts", "Host")):
        hosts.append({
            "mac": _mac_or_none(val(node, "MACAddress")),
            "ip": parse_host_ipv4(val(node, "IPAddress")),
            "hostname": val(node, "HostName"),
            "interface_type": val(node, "InterfaceType"),
            "active": val(node, "Active"),
            "address_source": val(node, "AddressSource"),
        })

    ui = igd.get("UserInterface")
    if not isinstance(ui, dict):
        ui = {}
    web_users = []
    for idx, node in _instances(ui.get("X_HW_WebUserInfo")):
        web_users.append({
            "index": int(idx) if idx.isdigit() else idx,
            "enable": val(node, "Enable"),
            "username": val(node, "UserName"),
        })
    acl = _sub(igd, "X_HW_Security", "AclServices") or {}
    security = {
        "ftp_wan": val(acl, "FTPWanEnable"),
        "ftp_lan": val(acl, "FTPLanEnable"),
        "http_wan": val(acl, "HTTPWanEnable"),
        "http_lan": val(acl, "HTTPLanEnable"),
        "ssh_wan": val(acl, "SSHWanEnable"),
        "ssh_lan": val(acl, "SSHLanEnable"),
        "samba_wan": val(acl, "SamBaWanEnable"),
        "samba_lan": val(acl, "SamBaLanEnable"),
        "telnet_wan": val(acl, "TELNETWanEnable"),
        "telnet_lan": val(acl, "TELNETLanEnable"),
        "icmp_echo": val(_sub(igd, "X_HW_Security", "Dosfilter"),
                         "IcmpEchoReplyEn"),
        "firewall_level": val(_sub(igd, "X_HW_Security"),
                              "X_HW_FirewallLevel"),
        "ssh_enable": val(_sub(ui, "X_HW_CLISSHControl"), "Enable"),
        "telnet_access": val(_sub(ui, "X_HW_CLITelnetAccess"), "Access"),
        "telnet_port": val(_sub(ui, "X_HW_CLITelnetAccess"), "TelnetPort"),
        "telnet_wan_security": val(_sub(ui, "X_HW_CLITelnetAccess"), "X_HW_WanSecurityEnable"),
        "cli_username": val(_sub(ui, "X_HW_CLIUserInfo", "1"), "Username"),
        "web_users": web_users,
        # Filter MAC WiFi dibaca dari WLAN pertama yang terbaca.
        "mac_filter": next(
            (val(n, "MACAddressControlEnabled")
             for _i, n in _instances(lan.get("WLANConfiguration"))), None),
    }

    voice = []
    voice_svc = _sub(igd, "Services", "VoiceService", "1")
    if not isinstance(voice_svc, dict):
        voice_svc = {}
    for pidx, profile in _instances(voice_svc.get("VoiceProfile")):
        for lidx, line in _instances(profile.get("Line")):
            voice.append({
                "profile_index": int(pidx) if pidx.isdigit() else pidx,
                "line_index": int(lidx) if lidx.isdigit() else lidx,
                "path": (f"InternetGatewayDevice.Services.VoiceService.1"
                         f".VoiceProfile.{pidx}.Line.{lidx}"),
                "status": val(line, "Status"),
                "enable": val(line, "Enable"),
                "directory_number": val(line, "DirectoryNumber"),
                "sip_username": val(_sub(line, "SIP"), "AuthUserName"),
                "sip_server": val(_sub(profile, "SIP"), "ProxyServer"),
                "sip_port": val(_sub(profile, "SIP"), "ProxyServerPort"),
                "registrar": val(_sub(profile, "SIP"), "RegistrarServer"),
            })

    survey = []
    diag = _sub(lan, "WiFi", "NeighboringWiFiDiagnostic")
    if not isinstance(diag, dict):
        diag = {}
    for _idx, node in _instances(diag.get("Result")):
        survey.append({
            "ssid": val(node, "SSID"),
            "bssid": _mac_or_none(val(node, "BSSID")),
            "channel": val(node, "Channel"),
            "signal": val(node, "SignalStrength"),
            "security": val(node, "SecurityModeEnabled"),
            "standard": val(node, "OperatingStandards"),
        })

    mem_total = _counter_or_none(val(_sub(info, "MemoryStatus"), "Total"))
    mem_free = _counter_or_none(val(_sub(info, "MemoryStatus"), "Free"))
    if mem_total is not None and mem_free is not None\
            and mem_free > mem_total:
        # Pasangan mustahil (bebas melebihi total): nilai bebas
        # tidak terbaca, total tetap laporan perangkat.
        mem_free = None
    mgmt = igd.get("ManagementServer") or {}
    _device_id, _serial = device_identity(device)
    return {
        "device_id": _device_id,
        "manufacturer": val(info, "Manufacturer"),
        "model": val(info, "ModelName"),
        "product_class": val(info, "ProductClass"),
        "serial_number": _serial,
        "software_version": val(info, "SoftwareVersion"),
        "hardware_version": val(info, "HardwareVersion"),
        # Cap waktu metadata device adalah teks ISO: bentuk lain
        # dari pohon rusak tidak terbaca, bukan objek mentah pada
        # field teks ringkasan (putaran 259).
        "last_inform": _text_or_none(device.get("_lastInform")),
        "registered": _text_or_none(device.get("_registered")),
        "connection_request_url": val(mgmt, "ConnectionRequestURL"),
        "periodic_inform_interval": val(mgmt, "PeriodicInformInterval"),
        "optical_power": _optical_power(device),
        "general": {
            "manufacturer": val(info, "Manufacturer"),
            "manufacturer_oui": val(info, "ManufacturerOUI"),
            "model": val(info, "ModelName"),
            "software_version": val(info, "SoftwareVersion"),
            "hardware_version": val(info, "HardwareVersion"),
            "provisioning_code": val(info, "ProvisioningCode"),
            "serial_number": _serial,
            "gpon_serial": val(info, "X_HW_SerialNumber"),
            "cpu_usage": _bounded_pct(_first_present(
                val(_sub(info, "ProcessStatus"), "CPUUsage"),
                val(info, "X_HW_CpuUsed"))),
            "ram_total_kb": mem_total,
            "ram_free_kb": mem_free,
            "uptime": _uptime_or_none(val(info, "UpTime")),
            "data_model": "TR-098 (InternetGatewayDevice)",
            "device_type": val(info, "DeviceType"),
            "access_type": val(info, "AccessType"),
            "led_switch": val(info, "X_HW_LedSwitch"),
            "device_log": val(info, "DeviceLog"),
        },
        "ppp": ppp_out,
        "ip": ip_out,
        "wlan": wlan_out,
        "lan": {
            "ip": ip_iface.get("ip"),
            "subnet": ip_iface.get("subnet"),
            "dhcp_enable": val(host_cfg, "DHCPServerEnable"),
            "dhcp_start": parse_host_ipv4(val(host_cfg, "MinAddress")),
            "dhcp_end": parse_host_ipv4(val(host_cfg, "MaxAddress")),
            "lease_time": val(host_cfg, "DHCPLeaseTime"),
            "dns_servers": _dns_or_none(val(host_cfg, "DNSServers")),
            "ip_routers": _dns_or_none(val(host_cfg, "IPRouters")),
            "domain_name": val(host_cfg, "DomainName"),
            "dhcp_relay": val(host_cfg, "DHCPRelay"),
        },
        "lan_ports": lan_ports,
        "hosts": hosts,
        "security": security,
        "fh_acl": _fh_acl_summary(igd, info),
        "voice": voice,
        "site_survey": survey,
    }
