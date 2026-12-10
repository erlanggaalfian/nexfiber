"""pysnmp async walk wrapper (PRD 4.3, 4.4). One walk = one round-trip per OID
table regardless of ONU count, which is why sync_onu_status can run every 1 minute.

SNMPv2c memakai GETBULK; SNMPv1 tidak punya GETBULK, jadi walk v1 memakai
GETNEXT berurutan (satu round-trip per baris) dengan batas yang sama.
"""

import asyncio
import time

from pysnmp.hlapi.asyncio import (
    CommunityData,
    ContextData,
    ObjectIdentity,
    ObjectType,
    SnmpEngine,
    UdpTransportTarget,
    bulkCmd,
    getCmd,
    nextCmd,
)

from app.core.exceptions import DriverError, SnmpUnreachableError

# Batas kewajaran satu walk: tabel terbesar yang dikenal (optical/provisioning
# OLT 32 PON) berorde ribuan baris. Agen perangkat yang rusak bisa mengulang
# halaman yang sama selamanya; tanpa batas ini loop di bawah tidak pernah
# selesai dan job menggantung sambil menumpuk baris duplikat di memori.
MAX_WALK_ROWS = 200_000
MAX_WALK_ROUNDS = 20_000
# Batas waktu TOTAL satu walk. Batas baris/putaran saja tidak cukup:
# agen yang meneteskan 25 baris tiap ~10 detik (timeout+retry per
# putaran) tetap "maju" tetapi walk-nya berjalan berjam-jam sampai
# batas keras job 30 menit membunuhnya, dan selama itu job sinkron
# menit berikutnya tertahan anti-tumpuk. Walk sah terlama terukur
# ~12 detik (tabel optical WNG); 180 detik margin besar di atasnya.
MAX_WALK_SECONDS = 180.0
MAX_REPETITIONS = 25
# Galat tooBig (kode 1): balasan terlalu besar untuk agen; coba sekali
# dengan maxRepetitions kecil sebelum menyerah.
TOO_BIG_REPETITIONS = 5
# Retry satu putaran walk yang timeout (error_indication, agen
# diam sesudah retry transport 3x3 detik): walk optik TGR sekitar
# 83 putaran dan suksesnya rata-rata 90,8 detik, tetapi 31% job
# optik 7 hari gagal karena satu putaran diam lebih dari 12 detik
# di tengah walk (agen lambat di bawah beban CLI), membuang
# seluruh kemajuan dan siklus berikutnya mengulang dari nol.
# Putaran yang sama dicoba lagi paling banyak 2 kali dengan
# maxRepetitions menurun (permintaan lebih ringan untuk agen
# yang sedang lambat); sesudah itu walk gagal jujur seperti
# sebelumnya. Error-status lain (agen MENJAWAB galat) tidak
# di-retry: deterministik, mengulang putaran yang sama hanya
# membebani agen. Pengecualian genErr (kode 5, putaran 161 D1):
# agen ZTE menjawab genErr saat gagal memproses permintaan di
# bawah beban, bukan penolakan deterministik atas OID-nya, dan
# bukti live 24 jam menunjukkan genErr muncul di antara timeout
# walk yang sama. Putaran genErr memakai anggaran retry yang
# sama dengan timeout (repetisi menurun, batas total 180 detik
# tetap menutup retry berantai); genErr yang deterministik pada
# satu instance tetap gagal jujur sesudah anggaran habis.
ROUND_TIMEOUT_RETRIES = 2
ROUND_TIMEOUT_REPETITIONS = (10, 5)

_EXCEPTION_NAMES = ("EndOfMibView", "NoSuchObject", "NoSuchInstance")


async def gather_cancel_on_error(*awaitables):
    """asyncio.gather yang membatalkan saudara saat satu gagal.

    gather polos meneruskan pengecualian pertama seketika tetapi
    task saudara tetap berjalan di latar (terbukti eksperimen
    putaran 161: task lambat masih pending sesudah gather
    melempar): walk SNMP saudara terus membebani agen yang baru
    saja gagal menjawab walk pertama, memegang engine/socket-nya
    sampai batas walk-nya sendiri, dan pengecualiannya tidak
    pernah diambil siapa pun. Di sini kegagalan pertama
    membatalkan saudara yang belum selesai, menunggu mereka
    benar-benar berhenti (hasilnya dibuang), lalu melempar
    pengecualian pertama itu. Pembatalan pemanggil (batas keras
    job) membatalkan semua dan diteruskan sebagai CancelledError.
    Hasil sukses mempertahankan urutan masukan seperti gather."""
    tasks = [asyncio.ensure_future(a) for a in awaitables]
    if not tasks:
        return []
    try:
        done, pending = await asyncio.wait(
            tasks, return_when=asyncio.FIRST_EXCEPTION)
    except asyncio.CancelledError:
        for task in tasks:
            task.cancel()
        await asyncio.wait(tasks)
        raise
    failed = [t for t in done if not t.cancelled() and t.exception() is not None]
    if failed:
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.wait(pending)
        # Pengecualian saudara yang ikut gagal sebelum pembatalan
        # mendarat diambil supaya tidak menjadi "exception was
        # never retrieved"; yang dilempar tetap kegagalan pertama
        # menurut urutan masukan, bukan urutan selesai.
        for task in tasks:
            if task.done() and not task.cancelled():
                exc = task.exception()
                if exc is not None:
                    raise exc
    return [task.result() for task in tasks]


def _in_subtree(oid: str, base_oid: str) -> bool:
    """OID berada di bawah base_oid pada batas komponen.

    Perbandingan awalan string polos salah: base "...1.1.4" adalah awalan
    string dari "...1.1.40.1" padahal itu tabel lain. Baris dari tabel
    sebelah yang lolos akan dipotong suffix-nya oleh pemanggil menjadi
    posisi karangan. Perbandingan tuple komponen menutup celah itu.
    """
    tup, base = _oid_tuple(oid), _oid_tuple(base_oid)
    return tup is not None and base is not None\
        and tup[:len(base)] == base


def _oid_tuple(oid: object) -> tuple[int, ...] | None:
    # ObjectIdentity pysnmp terurai menjadi komponen int bila
    # diiterasi, dan str()-nya tidak selalu bentuk bertitik polos
    # pada semua bentuk balasan: komponen int adalah bentuk
    # kanonisnya. Bytes dikecualikan (iterasinya byte mentah,
    # bukan komponen OID).
    if not isinstance(oid, (str, bytes, bytearray)):
        try:
            parts = tuple(oid)  # type: ignore[arg-type]
        except TypeError:
            parts = ()
        if parts and all(isinstance(p, int) and not isinstance(p, bool)
                         and 0 <= p <= 4294967295 for p in parts):
            return parts
    # Jalur teks dinilai ketat (putaran 227 D2): int() polos
    # menerima komponen negatif ("-1.2.3" terurai sah lalu
    # dinilai di luar subtree sehingga walk berakhir seolah
    # tabel kosong yang utuh), tanda plus, spasi tepi, digit
    # Unicode, dan segmen kosong ("1..2" dikanonikkan diam-diam).
    # OID perangkat sah adalah komponen desimal ASCII 32-bit;
    # bentuk lain adalah agen rusak dan wajib menjawab None
    # supaya pemanggil gagal jujur, bukan mengarang akhir tabel.
    # Satu titik di depan ditoleransi (bentuk kanonis sebagian
    # pustaka); titik di tengah/akhir tidak.
    text = str(oid)
    raw_parts = text.split(".")
    if raw_parts and raw_parts[0] == "":
        raw_parts = raw_parts[1:]
    if not raw_parts or any(
            not part or len(part) > 10 or not part.isascii()
            or not part.isdigit() for part in raw_parts):
        return None
    values = tuple(int(part) for part in raw_parts)
    if any(v > 4294967295 for v in values):
        return None
    return values


def _make_engine(context: str) -> SnmpEngine:
    """Engine SNMP per operasi, kegagalan konstruksinya DriverError.

    SnmpEngine() membuka socket UDP dan memuat MIB: pada fd
    exhaustion (insiden produksi 2026-10-26 di docstring bulkwalk)
    konstruksinya meledak sebelum try pemanggil, dan galat mentah
    itu menembus isolasi fase pemanggil yang menangkap DriverError
    (putaran 104 D1)."""
    try:
        return SnmpEngine()
    except Exception as exc:
        raise DriverError(
            f"SNMP {context} engine failed to be created: "
            f"{type(exc).__name__}") from exc


def _next_obj(oid: object, base_oid: str) -> ObjectType:
    """Objek permintaan walk berikutnya dari OID baris terakhir.

    ObjectIdentity pysnmp menolak komponen OID di luar rentang
    (mis. komponen raksasa dari agen rusak) dengan SmiError;
    konstruksi ini berada di luar try bulkCmd, jadi tanpa
    pembungkus galat itu menembus isolasi fase pemanggil yang
    menangkap DriverError."""
    try:
        return ObjectType(ObjectIdentity(oid))
    except Exception as exc:
        raise DriverError(
            f"SNMP walk {base_oid} next OID is invalid") from exc


def _is_too_big(error_status: object) -> bool:
    try:
        return int(error_status) == 1  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return "tooBig" in str(error_status)


def _is_no_such_name(error_status: object) -> bool:
    # SNMPv1 menyatakan instance tidak ada dan ujung MIB view lewat
    # error-status noSuchName (2), bukan exception varbind seperti
    # v2c: GET daun yang absen dan GETNEXT melewati ujung view
    # sama-sama dijawab status ini (putaran 86 D1).
    try:
        return int(error_status) == 2  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return "noSuchName" in str(error_status)


def _is_gen_err(error_status: object) -> bool:
    # genErr (kode 5): agen gagal memproses permintaan (di bawah
    # beban agen ZTE menjawab ini di antara timeout), bukan
    # penolakan deterministik atas OID/instance yang diminta
    # seperti noSuchName/tooBig. Putaran walk yang genErr layak
    # anggaran retry yang sama dengan putaran timeout (161 D1).
    try:
        return int(error_status) == 5  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return "genErr" in str(error_status)


def _error_detail(error_indication: object, error_status: object,
                  error_index: object) -> str:
    """Sebab galat SNMP untuk pesan DriverError, jujur dan utuh.

    error_index menunjuk varbind penyebab pada balasan agen:
    tanpa itu operator tidak bisa membedakan genErr pada
    varbind pertama (agen menolak permintaan) dari genErr di
    tengah halaman (satu instance bermasalah). Indeks 0/absen
    tidak disebut (agen tidak menunjuk varbind mana pun)."""
    reason = error_indication or error_status
    try:
        index = int(error_index)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        index = 0
    if index > 0:
        return f"{reason} (error-index {index})"
    return str(reason)


class SnmpTransport:
    def __init__(self, host: str, community: str, port: int = 161, version: str = "2c") -> None:
        self._version = "1" if str(version) == "1" else "2c"
        self._auth = CommunityData(community, mpModel=1 if self._version == "2c" else 0)
        self._host = host
        self._port = port
        # Cermin publik untuk kunci cache pemanggil (mis. cache negatif
        # daun LIVE): identitas agen, bukan kredensial.
        self.host = host
        self.port = port

    def _target(self) -> UdpTransportTarget:
        # Default pysnmp (timeout=1s, retries=5) terlalu galak untuk OLT produksi:
        # terukur di OLT WNG (247 ONU, 2026-10-26) satu bulkwalk tabel optical butuh
        # 9-12 detik untuk ~10 round-trip, dan agen SNMP C320 kadang menjawab > 1 detik
        # per permintaan -> job sync_olt_metrics gagal "No SNMP response received before
        # timeout" dan histori sinyal berhenti terisi. 3 detik memberi ruang jeda agen
        # tanpa menggantung job; retries diturunkan supaya total waktu buruk tidak naik.
        # Konstruksi target bisa meledak (host/port warisan di luar
        # rentang, resolusi gagal): bungkus DriverError di sini
        # supaya kedua pemanggil (get di dalam try-nya, bulkwalk di
        # try cleanup-nya) sama-sama terisolasi (putaran 104 D1).
        try:
            return UdpTransportTarget((self._host, self._port), timeout=3, retries=3)
        except Exception as exc:
            raise DriverError(
                f"SNMP target {self._host}:{self._port} is invalid: "
                f"{type(exc).__name__}") from exc

    async def get(self, oid: str) -> object | None:
        """Satu GET pada OID daun persis: nilai, atau None bila agen
        menjawab exception varbind (tidak ada instance). Galat transport
        menjadi DriverError seperti walk. Satu round-trip, dipakai jalur
        LIVE/sampel yang OID daunnya diketahui persis (putaran 20)."""
        engine = _make_engine(f"get {oid}")
        try:
            # genErr (kode 5) adalah agen gagal memproses
            # permintaan di bawah beban, bukan penolakan
            # deterministik atas OID-nya: GET yang sama dicoba
            # lagi dengan anggaran retry putaran walk
            # (ROUND_TIMEOUT_RETRIES, putaran 161 D1) sebelum
            # menyerah ke walk cadangan pemanggil, yang membayar
            # walk subtree PON penuh untuk kegagalan sesaat yang
            # satu GET ulang bisa selesaikan (putaran 167 D1).
            # Galat deterministik lain dan timeout transport
            # (error_indication, sudah di-retry target 3x3 detik)
            # tidak di-retry di sini.
            gen_err_retries = 0
            while True:
                try:
                    error_indication, error_status, error_index, var_binds = await getCmd(
                        engine, self._auth, self._target(), ContextData(),
                        ObjectType(ObjectIdentity(oid)),
                    )
                except asyncio.CancelledError:
                    raise
                except DriverError:
                    raise
                except Exception as exc:
                    raise DriverError(f"SNMP get {oid} failed: {type(exc).__name__}") from exc
                if error_status and _is_gen_err(error_status)\
                        and gen_err_retries < ROUND_TIMEOUT_RETRIES:
                    gen_err_retries += 1
                    continue
                break
            if error_indication:
                # Agen tidak menjawab sesudah semua retry: walk cadangan
                # ke agen yang sama hanya mengulang timeout yang sama
                # (putaran 21), jadi pemanggil boleh menyerah langsung.
                raise SnmpUnreachableError(
                    f"SNMP get {oid} failed: {error_indication}")
            if error_status:
                if _is_no_such_name(error_status):
                    # Agen v1 menjawab GET instance yang tidak ada
                    # dengan noSuchName: bukti instance absen (None),
                    # sama seperti exception varbind v2c.
                    return None
                raise DriverError(
                    f"SNMP get {oid} failed: "
                    f"{_error_detail(None, error_status, error_index)}")
            if var_binds is not None\
                    and not isinstance(var_binds, (list, tuple)):
                # Bentuk di luar kontrak pysnmp (bukan daftar varbind)
                # adalah kegagalan transport perangkat, bukan
                # TypeError yang menembus isolasi fase pemanggil.
                raise DriverError(
                    f"SNMP get {oid} unrecognized response")
            requested = _oid_tuple(oid)
            saw_varbind = False
            # Varbind ber-OID yang diminta dinilai semuanya
            # (putaran 197 D3): agen rusak bisa menjawab dua
            # varbind untuk OID yang sama dengan nilai berbeda
            # (atau satu exception dan satu nilai), dan bentuk
            # lama mengembalikan yang pertama diam-diam — counter
            # LIVE bisa terbaca dari klaim yang salah hanya
            # karena urutan. Klaim identik adalah satu nilai
            # sah; klaim bertentangan adalah tidak diketahui
            # (DriverError, pemanggil jatuh ke walk cadangan),
            # pola konflik parser walk lain.
            matched: list[object] = []
            matched_absent = False
            for item in var_binds or []:
                if not item:
                    continue
                # getCmd mengembalikan daftar DATAR ObjectType (item
                # langsung pasangan oid/nilai), sedangkan bulkCmd dan
                # nextCmd mengembalikan daftar baris berisi ObjectType.
                # Mengambil item[0] pada ObjectType datar menghasilkan
                # ObjectIdentity yang terurai menjadi komponen OID dan
                # meledak ValueError (insiden LIVE 500, 2026-12-04).
                try:
                    pair = item[0] if isinstance(item, (list, tuple)) else item
                    _oid, value = pair
                except (TypeError, ValueError, IndexError, KeyError,
                        AttributeError) as exc:
                    raise DriverError(
                        f"SNMP get {oid} unrecognized response") from exc
                saw_varbind = True
                if requested is None or _oid_tuple(_oid) != requested:
                    # Agen menjawab OID lain dari yang diminta: nilai
                    # itu bukan bacaan daun ini dan tidak boleh
                    # diterima sebagai fakta daun yang diminta (mis.
                    # counter LIVE ONU lain). Exception varbind pun
                    # hanya berarti "instance tidak ada" bila OID-nya
                    # memang OID yang diminta.
                    continue
                if type(value).__name__ in _EXCEPTION_NAMES:
                    matched_absent = True
                else:
                    matched.append(value)
            if matched and matched_absent:
                raise DriverError(
                    f"SNMP get {oid} answered with both a value and an exception "
                    "at the same time; the device agent appears faulty")
            if matched:
                first = matched[0]
                for other in matched[1:]:
                    try:
                        same = bool(other == first)
                    except Exception:
                        same = False
                    if not same:
                        raise DriverError(
                            f"SNMP get {oid} answered with two "
                            "different values; the device agent appears faulty")
                return first
            if matched_absent:
                return None
            if saw_varbind:
                raise DriverError(
                    f"SNMP get {oid} answered with a mismatched OID")
            # Daftar varbind kosong di luar kontrak pysnmp (balasan
            # GET selalu membawa varbind yang diminta, mungkin
            # exception): keadaan tidak diketahui, bukan bukti
            # instance absen (putaran 110).
            raise DriverError(f"SNMP get {oid} empty response")
        finally:
            dispatcher = engine.transportDispatcher
            if dispatcher is not None:
                dispatcher.closeDispatcher()

    async def bulkwalk(self, base_oid: str,
                       stop_oid: str | None = None) -> list[tuple[str, object]]:
        """Walk every OID under base_oid, returning (oid_string, value) pairs.

        `stop_oid` (putaran 21): berhenti begitu baris stop_oid diterima
        atau baris pertama melewatinya (OID walk wajib naik tegas, jadi
        baris sesudahnya tidak mungkin lagi memuat target). Pemanggil
        yang hanya butuh satu daun (cadangan LIVE) tidak lagi membayar
        walk seluruh subtree sesudah daunnya ditemukan.

        BUG NYATA (worker produksi, 26-10-2026): SnmpEngine dibuat sekali di __init__ dan
        membuka satu socket UDP yang TIDAK PERNAH ditutup. build_driver() memanggil
        SnmpTransport() untuk SETIAP job, jadi tiap job sync (≥2 per menit) membocorkan 1 fd.
        Setelah ~1 hari proses worker menyentuh batas 1024 fd (terukur: 1021 fd, 1012 socket
        UDP) dan SEJAK ITU setiap job gagal: SnmpEngine() tidak bisa lagi membuka file MIB
        -> "No module __SNMP-FRAMEWORK-MIB loaded". Dampak ke UI: job diagnostik Detail ONU
        gagal, pesan 409 "Pembacaan untuk ONU ini masih berjalan" bertahan lama karena job
        menggantung di retry/backoff.
        Karena itu engine dibuat PER walk dan dispatcher-nya ditutup di `finally` — socket
        dilepas walau walk gagal/di-cancel. Engine tidak bisa dipakai ulang setelah
        closeDispatcher() (pysnmp: "No suitable transport domain"), jadi jangan di-cache.

        Kemajuan walk wajib OID naik tegas (putaran 20): pemeriksaan lama
        hanya menangkap halaman identik persis, jadi agen yang berputar
        A,B,A,B menumpuk duplikat sampai deadline. Exception pysnmp mentah
        (BER rusak, galat engine) dibungkus DriverError supaya isolasi
        fase pemanggil yang menangkap DriverError tidak tertembus.
        """
        engine = _make_engine(f"walk {base_oid}")
        try:
            target = self._target()
            results: list[tuple[str, object]] = []
            deadline = time.monotonic() + MAX_WALK_SECONDS
            prev_tuple: tuple[int, ...] | None = None

            stop_tuple = _oid_tuple(stop_oid) if stop_oid else None
            base_tuple = _oid_tuple(base_oid)

            def accept(oid: object, value: object) -> bool:
                """True bila baris diterima dan walk lanjut; False bila
                walk selesai (baris terakhir yang diterima ikut masuk
                hasil sebelum False dikembalikan pada stop_oid)."""
                nonlocal prev_tuple
                # Bentuk kanonis dari komponen OID: str() ObjectIdentity
                # tidak selalu bertitik polos, dan pemeriksaan subtree
                # wajib pada batas komponen (base "...1.1.4" bukan
                # leluhur "...1.1.40.1" walau awalan stringnya cocok).
                # OID dinilai SEBELUM cabang exception (putaran 188
                # D1): bentuk lama mengembalikan "walk selesai" untuk
                # varbind exception ber-OID apa pun, termasuk OID
                # rusak dan OID yang MENURUN dari baris sebelumnya,
                # sehingga walk terpotong dari agen rusak diklaim
                # utuh persis seperti baris menurun yang ditolak
                # putaran 179 D10.
                tup = _oid_tuple(oid)
                if tup is None:
                    raise DriverError(
                        f"SNMP walk {base_oid} OID unreadable; "
                        "the device agent appears faulty")
                if type(value).__name__ in _EXCEPTION_NAMES:
                    # Agen menandai akhir tabel dengan varbind exception
                    # ber-OID sama seperti baris terakhir: tanpa saringan
                    # ini baris exception ikut terkumpul sebagai data.
                    # OID exception yang menurun dari baris sebelumnya
                    # bukan akhir tabel yang sah melainkan bukti agen
                    # rusak; OID sama/naik adalah akhir normalnya.
                    if prev_tuple is not None and tup < prev_tuple:
                        raise DriverError(
                            f"SNMP walk {base_oid} exception OID decreases "
                            f"at {'.'.join(str(p) for p in tup)}; "
                            "the device agent appears faulty")
                    # Varbind exception ber-OID sebelum subtree yang
                    # diminta (putaran 254 D1): akhir tabel yang sah
                    # ber-OID sama/naik dari permintaan, jadi OID
                    # yang lebih kecil dari base adalah agen rusak,
                    # bukan bukti tabel kosong yang utuh.
                    if base_tuple is not None and tup < base_tuple:
                        raise DriverError(
                            f"SNMP walk {base_oid} exception OID is before "
                            f"the requested subtree at "
                            f"{'.'.join(str(p) for p in tup)}; "
                            "the device agent appears faulty")
                    return False
                oid_s = ".".join(str(p) for p in tup)
                # Kenaikan tegas dinilai sebelum akhir subtree
                # (putaran 179 D10): akhir walk normal adalah OID
                # pertama sesudah subtree yang LEBIH BESAR dari
                # baris sebelumnya. OID menurun keluar subtree
                # adalah bukti agen rusak; bentuk lama
                # memperlakukannya sebagai akhir tabel normal
                # sehingga walk terpotong diklaim utuh.
                if prev_tuple is not None and tup <= prev_tuple:
                    raise DriverError(
                        f"SNMP walk {base_oid} OID does not strictly increase at {oid_s}; "
                        "the device agent appears faulty")
                # Baris pertama sebelum subtree yang diminta
                # (putaran 254 D1): GETBULK/GETNEXT menjawab OID
                # sesudah permintaan, jadi baris yang lebih kecil
                # dari base adalah agen rusak. Bentuk lama
                # membacanya sebagai akhir walk normal (di luar
                # subtree) dan mengembalikan tabel kosong seolah
                # utuh; baris sesudah subtree yang lebih besar
                # tetap akhir normalnya.
                if base_tuple is not None and tup < base_tuple:
                    raise DriverError(
                        f"SNMP walk {base_oid} OID is before the "
                        f"requested subtree at {oid_s}; "
                        "the device agent appears faulty")
                if not _in_subtree(oid_s, base_oid):
                    return False
                if stop_tuple is not None and tup > stop_tuple:
                    # Target sudah terlewati dan OID naik tegas: baris
                    # berikutnya tidak mungkin memuatnya.
                    return False
                prev_tuple = tup
                results.append((oid_s, value))
                if len(results) > MAX_WALK_ROWS:
                    raise DriverError(
                        f"SNMP walk {base_oid} exceeds {MAX_WALK_ROWS} rows; "
                        "the device agent appears faulty")
                return stop_tuple is None or tup != stop_tuple

            if self._version == "1":
                await self._walk_v1(engine, target, base_oid, deadline, accept)
                return results

            obj = _next_obj(base_oid, base_oid)
            max_rep = MAX_REPETITIONS
            too_big_retried = False
            round_retries = 0
            for _round in range(MAX_WALK_ROUNDS):
                if time.monotonic() > deadline:
                    raise DriverError(
                        f"SNMP walk {base_oid} exceeds {MAX_WALK_SECONDS:.0f} seconds; "
                        "the device agent appears faulty")
                try:
                    error_indication, error_status, _error_index, var_binds = await bulkCmd(
                        engine,
                        self._auth,
                        target,
                        ContextData(),
                        0,
                        max_rep,
                        obj,
                        lexicographicMode=False,
                    )
                except asyncio.CancelledError:
                    raise
                except DriverError:
                    raise
                except Exception as exc:
                    raise DriverError(
                        f"SNMP walk {base_oid} failed: {type(exc).__name__}") from exc
                if error_indication or error_status:
                    if error_status and _is_too_big(error_status) and not too_big_retried:
                        too_big_retried = True
                        max_rep = TOO_BIG_REPETITIONS
                        continue
                    if ((error_indication and not error_status)
                            or _is_gen_err(error_status))\
                            and round_retries < ROUND_TIMEOUT_RETRIES\
                            and time.monotonic() <= deadline:
                        # Agen diam satu putaran (timeout transport)
                        # atau menjawab genErr di bawah beban: coba
                        # putaran yang sama lagi dengan repetisi
                        # lebih kecil, jangan buang kemajuan walk.
                        # obj tidak berubah: putaran ini belum
                        # menghasilkan baris apa pun.
                        max_rep = min(
                            max_rep,
                            ROUND_TIMEOUT_REPETITIONS[round_retries])
                        round_retries += 1
                        continue
                    # Raise, not break: an unreachable OLT must fail the job, not look like
                    # "0 ONUs".
                    raise DriverError(
                        f"SNMP walk {base_oid} failed: "
                        f"{_error_detail(error_indication, error_status, _error_index)}")
                if var_binds is not None\
                        and not isinstance(var_binds, (list, tuple)):
                    raise DriverError(
                        f"SNMP walk {base_oid} unrecognized response; "
                        "the device agent appears faulty")
                if not var_binds:
                    # Halaman kosong di luar kontrak pysnmp (akhir
                    # MIB dijawab varbind exception, bukan daftar
                    # kosong): membacanya sebagai akhir walk sah
                    # mengembalikan tabel terpotong seolah utuh dan
                    # pemanggil menandai ONU absent dari sampel
                    # yang tidak lengkap. Keadaan tidak diketahui,
                    # sama seperti balasan kosong pada get()
                    # (putaran 140 D3).
                    raise DriverError(
                        f"SNMP walk {base_oid} empty response; "
                        "the device agent appears faulty")
                # pysnmp 6.x bulkCmd: var_binds = list baris, tiap baris list berisi 1 tuple
                # (oid, value). Pakai SEMUA baris balasan (25 per round-trip), bukan hanya baris
                # pertama -- tabel besar (WNG, 32 PON) jadi ratusan kali lebih cepat.
                done = False
                last = None
                for row in var_binds:
                    if not row:
                        continue
                    try:
                        oid, value = row[0]
                    except (TypeError, ValueError, IndexError, KeyError,
                            AttributeError) as exc:
                        # Bentuk baris di luar kontrak pysnmp adalah
                        # kegagalan transport perangkat, bukan bug
                        # internal: pemanggil mengisolasi fase dengan
                        # menangkap DriverError.
                        raise DriverError(
                            f"SNMP walk {base_oid} row response not "
                            "recognized; the device agent appears faulty") from exc
                    if not accept(oid, value):
                        done = True
                        break
                    last = oid
                if last is None and not done:
                    # Semua baris halaman ini kosong: bentuk yang
                    # sama di luar kontraknya dengan halaman
                    # kosong di atas, bukan akhir walk sah.
                    raise DriverError(
                        f"SNMP walk {base_oid} empty response; "
                        "the device agent appears faulty")
                if done:
                    break
                # Putaran berhasil: anggaran retry putaran berikutnya
                # segar lagi (max_rep tidak dinaikkan kembali: agen
                # sudah membuktikan lambat pada walk ini).
                round_retries = 0
                obj = _next_obj(last, base_oid)
            else:
                raise DriverError(
                    f"SNMP walk {base_oid} exceeds {MAX_WALK_ROUNDS} rounds; "
                    "the device agent appears faulty")
            return results
        finally:
            dispatcher = engine.transportDispatcher
            if dispatcher is not None:
                dispatcher.closeDispatcher()

    async def _walk_v1(self, engine, target, base_oid, deadline, accept) -> None:
        """Walk SNMPv1 lewat GETNEXT berurutan (GETBULK tidak ada di v1),
        dengan batas baris/waktu dan kewajiban OID naik yang sama."""
        obj = _next_obj(base_oid, base_oid)
        round_retries = 0
        for _round in range(MAX_WALK_ROUNDS):
            if time.monotonic() > deadline:
                raise DriverError(
                    f"SNMP walk {base_oid} exceeds {MAX_WALK_SECONDS:.0f} seconds; "
                    "the device agent appears faulty")
            try:
                error_indication, error_status, error_index, var_binds = await nextCmd(
                    engine, self._auth, target, ContextData(), obj,
                )
            except asyncio.CancelledError:
                raise
            except DriverError:
                raise
            except Exception as exc:
                raise DriverError(
                    f"SNMP walk {base_oid} failed: {type(exc).__name__}") from exc
            if error_indication or error_status:
                if error_status and _is_no_such_name(error_status)\
                        and not error_indication:
                    # GETNEXT v1 melewati ujung MIB view dijawab
                    # noSuchName: akhir walk yang sah, baris yang
                    # sudah terkumpul adalah hasilnya.
                    return
                if ((error_indication and not error_status)
                        or _is_gen_err(error_status))\
                        and round_retries < ROUND_TIMEOUT_RETRIES\
                        and time.monotonic() <= deadline:
                    # Timeout atau genErr satu GETNEXT: coba lagi
                    # OID yang sama (obj tidak berubah), sama
                    # seperti putaran GETBULK v2c.
                    round_retries += 1
                    continue
                raise DriverError(
                    f"SNMP walk {base_oid} failed: "
                    f"{_error_detail(error_indication, error_status, error_index)}")
            if var_binds is not None\
                    and not isinstance(var_binds, (list, tuple)):
                raise DriverError(
                    f"SNMP walk {base_oid} unrecognized response; "
                    "the device agent appears faulty")
            if not var_binds:
                # Sama seperti jalur GETBULK: balasan kosong di
                # luar kontrak pysnmp (ujung view v1 dijawab
                # noSuchName di atas), bukan akhir walk sah
                # (putaran 140 D3).
                raise DriverError(
                    f"SNMP walk {base_oid} empty response; "
                    "the device agent appears faulty")
            # nextCmd pysnmp mengembalikan daftar DATAR ObjectType
            # (tuple[ObjectType], sama seperti getCmd), BUKAN daftar
            # baris seperti bulkCmd: mengurai var_binds[0][0]
            # mengambil ObjectIdentity lalu mengiterasi komponen
            # OID-nya menjadi ValueError, sehingga setiap walk v1
            # ke agen nyata gagal "balasan baris tidak dikenal"
            # (putaran 113). Bentuk baris berlapis tetap diterima
            # untuk transport/fake yang mengembalikannya.
            try:
                item = var_binds[0]
                try:
                    oid, value = item
                except (TypeError, ValueError, IndexError, KeyError,
                        AttributeError):
                    oid, value = item[0]
            except (TypeError, ValueError, IndexError, KeyError,
                    AttributeError) as exc:
                raise DriverError(
                    f"SNMP walk {base_oid} unrecognized row response; "
                    "the device agent appears faulty") from exc
            if not accept(oid, value):
                return
            round_retries = 0
            obj = _next_obj(oid, base_oid)
        raise DriverError(
            f"SNMP walk {base_oid} exceeds {MAX_WALK_ROUNDS} rounds; "
            "the device agent appears faulty")
