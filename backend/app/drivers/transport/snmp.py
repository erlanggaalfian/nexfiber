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

_EXCEPTION_NAMES = ("EndOfMibView", "NoSuchObject", "NoSuchInstance")


def _in_subtree(oid: str, base_oid: str) -> bool:
    """OID berada di bawah base_oid pada batas komponen.

    Perbandingan awalan string polos salah: base "...1.1.4" adalah awalan
    string dari "...1.1.40.1" padahal itu tabel lain. Baris dari tabel
    sebelah yang lolos akan dipotong suffix-nya oleh pemanggil menjadi
    posisi karangan. Perbandingan tuple komponen menutup celah itu.
    """
    tup, base = _oid_tuple(oid), _oid_tuple(base_oid)
    return tup is not None and base is not None \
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
                         and p >= 0 for p in parts):
            return parts
    try:
        return tuple(int(part) for part in str(oid).split(".") if part != "")
    except ValueError:
        return None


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
            f"SNMP walk {base_oid} OID lanjutan tidak sah") from exc


def _is_too_big(error_status: object) -> bool:
    try:
        return int(error_status) == 1  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return "tooBig" in str(error_status)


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
        return UdpTransportTarget((self._host, self._port), timeout=3, retries=3)

    async def get(self, oid: str) -> object | None:
        """Satu GET pada OID daun persis: nilai, atau None bila agen
        menjawab exception varbind (tidak ada instance). Galat transport
        menjadi DriverError seperti walk. Satu round-trip, dipakai jalur
        LIVE/sampel yang OID daunnya diketahui persis (putaran 20)."""
        engine = SnmpEngine()
        try:
            try:
                error_indication, error_status, _idx, var_binds = await getCmd(
                    engine, self._auth, self._target(), ContextData(),
                    ObjectType(ObjectIdentity(oid)),
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                raise DriverError(f"SNMP get {oid} gagal: {type(exc).__name__}") from exc
            if error_indication:
                # Agen tidak menjawab sesudah semua retry: walk cadangan
                # ke agen yang sama hanya mengulang timeout yang sama
                # (putaran 21), jadi pemanggil boleh menyerah langsung.
                raise SnmpUnreachableError(
                    f"SNMP get {oid} failed: {error_indication}")
            if error_status:
                raise DriverError(f"SNMP get {oid} failed: {error_status}")
            if var_binds is not None \
                    and not isinstance(var_binds, (list, tuple)):
                # Bentuk di luar kontrak pysnmp (bukan daftar varbind)
                # adalah kegagalan transport perangkat, bukan
                # TypeError yang menembus isolasi fase pemanggil.
                raise DriverError(
                    f"SNMP get {oid} balasan tidak dikenal")
            requested = _oid_tuple(oid)
            saw_varbind = False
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
                        f"SNMP get {oid} balasan tidak dikenal") from exc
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
                    return None
                return value
            if saw_varbind:
                raise DriverError(
                    f"SNMP get {oid} dijawab OID yang tidak cocok")
            return None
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
        engine = SnmpEngine()
        try:
            target = self._target()
            results: list[tuple[str, object]] = []
            deadline = time.monotonic() + MAX_WALK_SECONDS
            prev_tuple: tuple[int, ...] | None = None

            stop_tuple = _oid_tuple(stop_oid) if stop_oid else None

            def accept(oid: object, value: object) -> bool:
                """True bila baris diterima dan walk lanjut; False bila
                walk selesai (baris terakhir yang diterima ikut masuk
                hasil sebelum False dikembalikan pada stop_oid)."""
                nonlocal prev_tuple
                if type(value).__name__ in _EXCEPTION_NAMES:
                    # Agen menandai akhir tabel dengan varbind exception
                    # ber-OID sama seperti baris terakhir: tanpa saringan
                    # ini baris exception ikut terkumpul sebagai data.
                    return False
                # Bentuk kanonis dari komponen OID: str() ObjectIdentity
                # tidak selalu bertitik polos, dan pemeriksaan subtree
                # wajib pada batas komponen (base "...1.1.4" bukan
                # leluhur "...1.1.40.1" walau awalan stringnya cocok).
                tup = _oid_tuple(oid)
                if tup is None:
                    raise DriverError(
                        f"SNMP walk {base_oid} OID tidak terbaca; "
                        "agen perangkat diduga rusak")
                oid_s = ".".join(str(p) for p in tup)
                if not _in_subtree(oid_s, base_oid):
                    return False
                if prev_tuple is not None and tup <= prev_tuple:
                    raise DriverError(
                        f"SNMP walk {base_oid} OID tidak naik tegas di {oid_s}; "
                        "agen perangkat diduga rusak")
                if stop_tuple is not None and tup > stop_tuple:
                    # Target sudah terlewati dan OID naik tegas: baris
                    # berikutnya tidak mungkin memuatnya.
                    return False
                prev_tuple = tup
                results.append((oid_s, value))
                if len(results) > MAX_WALK_ROWS:
                    raise DriverError(
                        f"SNMP walk {base_oid} melebihi {MAX_WALK_ROWS} baris; "
                        "agen perangkat diduga rusak")
                return stop_tuple is None or tup != stop_tuple

            if self._version == "1":
                await self._walk_v1(engine, target, base_oid, deadline, accept)
                return results

            obj = _next_obj(base_oid, base_oid)
            max_rep = MAX_REPETITIONS
            too_big_retried = False
            for _round in range(MAX_WALK_ROUNDS):
                if time.monotonic() > deadline:
                    raise DriverError(
                        f"SNMP walk {base_oid} melebihi {MAX_WALK_SECONDS:.0f} detik; "
                        "agen perangkat diduga rusak")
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
                        f"SNMP walk {base_oid} gagal: {type(exc).__name__}") from exc
                if error_indication or error_status:
                    if error_status and _is_too_big(error_status) and not too_big_retried:
                        too_big_retried = True
                        max_rep = TOO_BIG_REPETITIONS
                        continue
                    # Raise, not break: an unreachable OLT must fail the job, not look like
                    # "0 ONUs".
                    reason = error_indication or error_status
                    raise DriverError(f"SNMP walk {base_oid} failed: {reason}")
                if var_binds is not None \
                        and not isinstance(var_binds, (list, tuple)):
                    raise DriverError(
                        f"SNMP walk {base_oid} balasan tidak dikenal; "
                        "agen perangkat diduga rusak")
                if not var_binds:
                    break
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
                            f"SNMP walk {base_oid} balasan baris tidak "
                            "dikenal; agen perangkat diduga rusak") from exc
                    if not accept(oid, value):
                        done = True
                        break
                    last = oid
                if done or last is None:
                    break
                obj = _next_obj(last, base_oid)
            else:
                raise DriverError(
                    f"SNMP walk {base_oid} melebihi {MAX_WALK_ROUNDS} putaran; "
                    "agen perangkat diduga rusak")
            return results
        finally:
            dispatcher = engine.transportDispatcher
            if dispatcher is not None:
                dispatcher.closeDispatcher()

    async def _walk_v1(self, engine, target, base_oid, deadline, accept) -> None:
        """Walk SNMPv1 lewat GETNEXT berurutan (GETBULK tidak ada di v1),
        dengan batas baris/waktu dan kewajiban OID naik yang sama."""
        obj = _next_obj(base_oid, base_oid)
        for _round in range(MAX_WALK_ROUNDS):
            if time.monotonic() > deadline:
                raise DriverError(
                    f"SNMP walk {base_oid} melebihi {MAX_WALK_SECONDS:.0f} detik; "
                    "agen perangkat diduga rusak")
            try:
                error_indication, error_status, _idx, var_binds = await nextCmd(
                    engine, self._auth, target, ContextData(), obj,
                )
            except asyncio.CancelledError:
                raise
            except DriverError:
                raise
            except Exception as exc:
                raise DriverError(
                    f"SNMP walk {base_oid} gagal: {type(exc).__name__}") from exc
            if error_indication or error_status:
                reason = error_indication or error_status
                raise DriverError(f"SNMP walk {base_oid} failed: {reason}")
            if not var_binds:
                return
            try:
                oid, value = var_binds[0][0]
            except (TypeError, ValueError, IndexError, KeyError,
                    AttributeError) as exc:
                raise DriverError(
                    f"SNMP walk {base_oid} balasan baris tidak dikenal; "
                    "agen perangkat diduga rusak") from exc
            if not accept(oid, value):
                return
            obj = _next_obj(oid, base_oid)
        raise DriverError(
            f"SNMP walk {base_oid} melebihi {MAX_WALK_ROUNDS} putaran; "
            "agen perangkat diduga rusak")
