"""LIVE traffic per-ONU — pembacaan SNMP read-only, tanpa CLI dan tanpa tulis ke device.

Lingkup sengaja sempit (pengecualian Fase 2 yang user setujui): satu snapshot counter
octet per ONU. Tidak ada tabel histori baru, tidak ada kolom DB baru, tidak ada job —
endpoint ini membaca OLT langsung karena nilainya hanya berguna kalau segar.

Arah trafik & pemetaan field: lihat docstring `app/schemas/onu_traffic.py` (satu tempat).

Aturan yang dipaku di sini:
- **Tidak ada angka palsu.** Kalau OLT tidak membalas atau baris ONU tidak ada di tabel
  performance, endpoint gagal (502/404) — JANGAN pernah mengirim 0 yang akan digambar
  frontend sebagai trafik nol padahal faktanya tidak diketahui.
- **Beban SNMP per ONU dibatasi koalesensi, bukan 429.** Satu set walk per ONU per
  jendela segar (3 detik trafik, 2 detik LIVE): permintaan bersamaan dan permintaan
  di dalam jendela itu menerima sampel yang sama (`sampled_at`-nya jujur menunjukkan
  umur sampel), jadi banyak operator/tab tidak menggandakan walk ke OLT dan polling
  2 detik frontend tidak lagi berkedip 429 di batas jendela. Kegagalan walk tidak
  mengisi cache: percobaan berikutnya langsung mencoba lagi.
- **Scope OLT** (`rbac.scope_olt_ids`): ONU di luar scope = 404, sama seperti endpoint ONU lain.
"""

import asyncio
import time
from datetime import UTC, datetime
from typing import Literal

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import DriverError, NotFoundError, SnmpUnreachableError
from app.core.rbac import scope_olt_ids
from app.core.security import decrypt_credential
from app.drivers.transport.snmp import SnmpTransport
from app.models.user import User
from app.repositories import onu_repo
from app.schemas.onu_traffic import OnuLiveSample, OnuTrafficSample

# zxAnPonOnuIfCurrPerfTable (NEXFIBER-SNMP-OID.md, ✅ terverifikasi). Nama kolom MIB
# memakai sudut pandang OLT; pemetaan ke arah relatif-ONU dilakukan sekali di bawah.
OID_OLT_RX_OCTETS = "1.3.6.1.4.1.3902.1082.500.4.2.2.2.1.1"   # OLT terima <- ONU = UPLOAD
OID_OLT_TX_OCTETS = "1.3.6.1.4.1.3902.1082.500.4.2.2.2.1.44"  # OLT kirim -> ONU = DOWNLOAD

MIN_INTERVAL_S = 3.0
_MAX_TRACKED = 5000  # batas memori cache koalesensi (proses tunggal, PRD 1 worker/1 API)
_sample_cache: dict[int, tuple[float, OnuTrafficSample]] = {}
_sample_locks: dict[int, asyncio.Lock] = {}


def encode_perf_ifindex(slot: int, port: int, rack: int = 1, shelf: int = 1) -> int:
    """Kebalikan `zte_c320.decode_optical_ifindex` (skema index KEDUA, keluarga 1082.500):
    ifIndex = (1<<28)|(rack<<24)|(shelf<<16)|(slot<<8)|port.

    ponytail: encoder ditulis di sini, bukan di driver, supaya track ini tidak menyentuh
    `zte_c320.py` yang sedang dipegang agent lain. Dites identik dengan
    `decode_optical_ifindex` (tests/test_onu_traffic.py), pindahkan ke driver saat dua
    track sudah merge.
    """
    return (1 << 28) | (rack << 24) | (shelf << 16) | (slot << 8) | port


def _onu_lock(locks: dict[int, asyncio.Lock], onu_id: int) -> asyncio.Lock:
    """Kunci per ONU untuk koalesensi; dict dibatasi seperti cache-nya.

    Kunci yang sedang dipegang tidak pernah dibuang: membuangnya selagi
    permintaan lain menunggu di kunci yang sama akan membuat permintaan
    ketiga membuat kunci baru dan berjalan bersamaan (koalesensi bocor)."""
    lock = locks.get(onu_id)
    if lock is None:
        if len(locks) >= _MAX_TRACKED:
            for stale_id in [k for k, v in locks.items() if not v.locked()][:64]:
                del locks[stale_id]
        lock = locks[onu_id] = asyncio.Lock()
    return lock


def _fresh(cache: dict, onu_id: int, interval: float,
           now: float | None = None):
    """Sampel cache yang masih di dalam jendela segar, atau None."""
    entry = cache.get(onu_id)
    if entry is None:
        return None
    ts, sample = entry
    if (time.monotonic() if now is None else now) - ts < interval:
        return sample
    return None


def _store(cache: dict, onu_id: int, sample, now: float | None = None) -> None:
    if len(cache) >= _MAX_TRACKED and onu_id not in cache:
        # Buang entri tertua supaya dict tidak tumbuh tanpa batas.
        oldest = min(cache.items(), key=lambda kv: kv[1][0])[0]
        del cache[oldest]
    cache[onu_id] = (time.monotonic() if now is None else now, sample)


def counter_bits(value: object) -> Literal[32, 64]:
    """32 vs 64 dari tipe SNMP yang benar-benar dibalas OLT (Counter64 -> 64).

    Frontend butuh ini untuk modulus wrap. Tidak ditebak dari besar nilai: counter
    64-bit yang baru di-reset juga kecil.
    """
    return 64 if "64" in type(value).__name__ else 32


def _counter_value(oid: str, value: object) -> tuple[int, Literal[32, 64]]:
    """Counter octet yang sah: bilangan bulat 0..2^bits-1.

    Agen rusak bisa membalas Integer negatif atau nilai melebihi lebar
    counter-nya; mengirimnya apa adanya membuat frontend menghitung
    laju karangan dari delta modulo. Nilai mustahil = galat jujur."""
    try:
        number = int(str(value))
    except (TypeError, ValueError) as exc:
        raise DriverError(f"Counter {oid} tidak berupa angka") from exc
    bits = counter_bits(value)
    if number < 0 or number >= (1 << bits):
        raise DriverError(f"Counter {oid} di luar rentang Counter{bits}: {number}")
    return number, bits


# Cache negatif daun per (host, port, tabel): agen yang menjawab GET
# daun dengan exception varbind (instance tidak ada) akan menjawab
# sama pada polling berikutnya, jadi GET-nya dilewati selama TTL dan
# langsung memakai walk cadangan yang berhenti di daun target. Walk
# tetap otoritatif (baris yang baru muncul tetap ditemukan walk),
# jadi cache ini hanya mengubah jalur, bukan kebenaran hasil.
_LEAF_UNSUPPORTED_TTL_S = 300.0
_leaf_unsupported: dict[tuple[str, int, str], float] = {}


def _leaf_unsupported_fresh(key: tuple[str, int, str]) -> bool:
    ts = _leaf_unsupported.get(key)
    return ts is not None and time.monotonic() - ts < _LEAF_UNSUPPORTED_TTL_S


def _mark_leaf_unsupported(key: tuple[str, int, str]) -> None:
    if len(_leaf_unsupported) >= _MAX_TRACKED and key not in _leaf_unsupported:
        oldest = min(_leaf_unsupported, key=_leaf_unsupported.get)
        del _leaf_unsupported[oldest]
    _leaf_unsupported[key] = time.monotonic()


async def _walk_octets(snmp: SnmpTransport, base_oid: str, ifindex: int,
                       onu_index: int) -> tuple[int, Literal[32, 64]]:
    """Counter satu ONU: GET daun persis dulu, bulkwalk PON sebagai cadangan.

    OID daun `{base}.{ifindex}.{onu_index}` diketahui persis, jadi GET
    satu round-trip cukup (putaran 20: walk subtree PON penuh per baca
    LIVE membebani agen bila banyak popup terbuka). GET yang menjawab
    exception varbind (instance tidak ada di agen ini) jatuh ke
    bulkwalk per-PON yang berhenti di daun target (putaran 21), dan
    ketidakdukungan daun itu diingat per agen+ tabel selama TTL supaya
    polling 1 detik tidak membayar GET gagal yang sama berulang.
    Agen yang tidak menjawab sama sekali (SnmpUnreachableError)
    TIDAK jatuh ke walk: walk ke agen mati yang sama hanya mengulang
    timeout retry yang sama dan menggandakan waktu tunggu popup.
    Galat lain dari GET (agen menjawab galat) tetap jatuh ke walk,
    yang menjadi jalur penentu "OLT tidak melaporkan counter".
    """
    leaf = f"{base_oid}.{ifindex}.{onu_index}"
    key = (str(getattr(snmp, "host", "")), int(getattr(snmp, "port", 161)),
           base_oid)
    value = None
    if not _leaf_unsupported_fresh(key):
        try:
            value = await snmp.get(leaf)
        except SnmpUnreachableError:
            raise
        except DriverError:
            value = None
        else:
            if value is None:
                _mark_leaf_unsupported(key)
    if value is not None:
        return _counter_value(leaf, value)
    prefix = f"{base_oid}.{ifindex}"
    for oid, value in await snmp.bulkwalk(prefix, stop_oid=leaf):
        # Transport sudah menyaring subtree, tetapi suffix hanya boleh
        # dipotong dari OID yang benar-benar di bawah prefix pada batas
        # komponen: OID tabel sebelah yang lolos akan terbaca sebagai
        # posisi karangan.
        if not oid.startswith(prefix + "."):
            continue
        suffix = oid[len(prefix) + 1:].split(".")
        if suffix and suffix[0].isascii() and suffix[0].isdigit() \
                and int(suffix[0]) == onu_index:
            return _counter_value(oid, value)
    raise DriverError(
        f"OLT tidak melaporkan counter trafik untuk ONU index {onu_index} di {base_oid}"
    )


class _Target:
    """Nilai resolusi trafik/LIVE: hanya yang benar-benar dipakai
    pembacaan SNMP (id/serial/index ONU, posisi PON, host+community
    OLT). Bentuknya meniru atribut onu/olt lama supaya pemanggil tidak
    berubah, tetapi datanya datang dari satu query ramping repo
    (get_traffic_target), bukan baris detail sembilan join + entitas
    Olt penuh per polling."""

    def __init__(self, row):
        (self.id, self.serial_number, self.onu_index, self.olt_id,
         self.slot, self.port, self.host, self.snmp_port,
         self.snmp_community_enc, self.is_active,
         self.olt_deleted_at, *rest) = row
        self.snmp_version = rest[0] if rest else "2c"


async def _resolve(db: AsyncSession, serial: str, user: User):
    """(target, slot, port, target) dalam scope, atau 404. Resolusi
    mendahului cache supaya ONU yang baru terhapus/keluar scope tidak
    dilayani dari cache dan kegagalan resolusi tidak mengonsumsi
    jendela koalesensi. Gate OLT sama seperti _get_olt lama: OLT
    ter-soft-delete = 404, OLT nonaktif = 409 (SNMP langsung ke
    perangkat tidak menyentuh OLT nonaktif)."""
    from app.core.exceptions import ConflictError

    row = await onu_repo.get_traffic_target(db, serial, scope_olt_ids(user))
    if row is None:
        raise NotFoundError(f"ONU {serial} not found")
    target = _Target(row)
    if target.onu_index is None:
        raise NotFoundError(f"ONU {serial} belum punya index di PON, tidak bisa dibaca")
    if target.olt_deleted_at is not None:
        raise NotFoundError(f"OLT {target.olt_id} not found")
    if target.is_active is False:
        raise ConflictError(
            f"OLT {target.olt_id} nonaktif; aktifkan dulu sebelum antre job")
    return target, target.slot, target.port, target


async def read_sample(db: AsyncSession, serial: str, user: User) -> OnuTrafficSample:
    onu, slot, port, olt = await _resolve(db, serial, user)
    # E-02: target sudah tersalin ke objek polos _Target dan resolusi
    # murni baca, jadi transaksi diakhiri di sini. Tanpa ini satu
    # koneksi pool tertahan idle selama walk SNMP (agen mati bisa
    # sekitar 12 detik) dan selama menunggu kunci per ONU. Commit
    # aman: tidak ada tulisan tertunda, dan expire_on_commit=False
    # membuat nilai yang sudah termuat tetap terbaca.
    await db.commit()
    cached = _fresh(_sample_cache, onu.id, MIN_INTERVAL_S)
    if cached is not None:
        return cached
    async with _onu_lock(_sample_locks, onu.id):
        cached = _fresh(_sample_cache, onu.id, MIN_INTERVAL_S)
        if cached is not None:
            return cached
        snmp = SnmpTransport(str(olt.host), decrypt_credential(olt.snmp_community_enc, "Komunitas SNMP OLT"), olt.snmp_port, olt.snmp_version)
        ifindex = encode_perf_ifindex(slot, port)
        # Dua walk sejajar: engine SNMP dibuat per walk, jadi aman dan
        # latensinya separuh; jumlah paket ke OLT sama.
        (upload, up_bits), (download, down_bits) = await asyncio.gather(
            _walk_octets(snmp, OID_OLT_RX_OCTETS, ifindex, onu.onu_index),
            _walk_octets(snmp, OID_OLT_TX_OCTETS, ifindex, onu.onu_index),
        )
        sample = OnuTrafficSample(
            serial_number=onu.serial_number,
            sampled_at=datetime.now(UTC),
            in_octets=str(download),   # masuk ke ONU = download pelanggan
            out_octets=str(upload),    # keluar dari ONU = upload pelanggan
            # counter_bits dipertahankan untuk klien lama (wrap terjadi pada
            # counter tersempit); per arah kini juga dikirim apa adanya.
            counter_bits=min(up_bits, down_bits),
            in_counter_bits=down_bits,  # masuk ke ONU = download
            out_counter_bits=up_bits,  # keluar dari ONU = upload
        )
        _store(_sample_cache, onu.id, sample)
        return sample


# --- LIVE trafik (popup LIVE; hanya trafik sejak keputusan pemilik 2026-12-03) ---
# Satu sesi SNMP membaca dua counter satu ONU: download dan upload.
# Koalesensi 1 detik per ONU (popup memolling tiap 1 detik); laju dihitung
# dari sampel LIVE segar sebelumnya di memori proses. Panggilan pertama
# tanpa sampel pembanding membaca counter dua kali berjarak 1 detik supaya
# respons pertama sudah membawa laju, bukan menunggu polling berikutnya.
LIVE_MIN_INTERVAL_S = 1.0
LIVE_COLD_READ_GAP_S = 1.0
_live_cache: dict[int, tuple[float, OnuLiveSample]] = {}
_live_locks: dict[int, asyncio.Lock] = {}
_live_prev: dict[int, tuple[float, int, int, int, int]] = {}


# Batas laju fisik satu ONU (GPON 2,5 Gbps, XGS-PON 10 Gbps): delta di
# atas ini adalah counter melompat, bukan trafik. Satu definisi dipakai
# jalur LIVE di sini dan sampler histori (onu_traffic_history_service).
MAX_PLAUSIBLE_BPS = 10_000_000_000


def _bps(prev: int, cur: int, bits: int, dt: float) -> int | None:
    """Laju bps dari dua counter; None bila reset/wrap tidak masuk akal."""
    if dt <= 0 or dt > 120:
        return None
    delta = (cur - prev) % (1 << bits)
    if delta > (1 << 42):  # > 4,4 TB dalam satu jeda: counter reset, bukan trafik
        return None
    bps = int(delta * 8 / dt)
    if bps > MAX_PLAUSIBLE_BPS:
        return None
    return bps


async def read_live(db: AsyncSession, serial: str, user: User) -> OnuLiveSample:
    onu, slot, port, olt = await _resolve(db, serial, user)
    # E-02: sama seperti read_sample, transaksi resolusi (murni baca,
    # target sudah polos) diakhiri sebelum SNMP dan sebelum tidur
    # jalur dingin, supaya popup LIVE yang banyak tidak menghabiskan
    # pool API selama I/O perangkat.
    await db.commit()
    cached = _fresh(_live_cache, onu.id, LIVE_MIN_INTERVAL_S)
    if cached is not None:
        return cached
    async with _onu_lock(_live_locks, onu.id):
        cached = _fresh(_live_cache, onu.id, LIVE_MIN_INTERVAL_S)
        if cached is not None:
            return cached
        snmp = SnmpTransport(str(olt.host), decrypt_credential(olt.snmp_community_enc, "Komunitas SNMP OLT"), olt.snmp_port, olt.snmp_version)
        ifindex = encode_perf_ifindex(slot, port)

        async def read_counters():
            return await asyncio.gather(
                _walk_octets(snmp, OID_OLT_RX_OCTETS, ifindex, onu.onu_index),
                _walk_octets(snmp, OID_OLT_TX_OCTETS, ifindex, onu.onu_index),
            )

        (upload, up_bits), (download, down_bits) = await read_counters()
        # Cap waktu diambil SESUDAH counter terbaca (putaran 21):
        # cap sebelum pembacaan ikut menghitung latensi SNMP (pada
        # jalur cadangan walk bisa 1-2 detik) ke dalam jeda laju,
        # sehingga bps bacaan dingin terbaca jauh di bawah laju
        # sebenarnya.
        now = time.monotonic()

        download_bps = upload_bps = None
        prev = _live_prev.get(onu.id)
        usable = prev is not None and prev[3] == down_bits and prev[4] == up_bits \
            and 0 < now - prev[0] <= 120
        if usable:
            p_now, p_down, p_up, _pdb, _pub = prev
            download_bps = _bps(p_down, download, down_bits, now - p_now)
            upload_bps = _bps(p_up, upload, up_bits, now - p_now)
        else:
            # Dingin (popup baru dibuka / jeda panjang / counter berganti
            # lebar): baca ulang sesudah jeda pendek supaya respons pertama
            # sudah membawa laju terukur, bukan null menunggu polling kedua.
            await asyncio.sleep(LIVE_COLD_READ_GAP_S)
            (upload2, up_bits2), (download2, down_bits2) = await read_counters()
            now2 = time.monotonic()
            if down_bits2 == down_bits:
                download_bps = _bps(download, download2, down_bits, now2 - now)
            if up_bits2 == up_bits:
                upload_bps = _bps(upload, upload2, up_bits, now2 - now)
            download, upload, down_bits, up_bits, now = download2, upload2, down_bits2, up_bits2, now2
        # _live_prev dibatasi seperti cache lain (P2): penugasan langsung
        # sebelumnya membiarkan dict tumbuh tanpa batas mengikuti ONU
        # yang pernah membuka popup LIVE. Entri tertua dibuang; bentuk
        # tuple datar (cap waktu, unduh, unggah, bit unduh, bit unggah)
        # dipertahankan persis seperti pembacaan prev di atas.
        if len(_live_prev) >= _MAX_TRACKED and onu.id not in _live_prev:
            oldest = min(_live_prev.items(), key=lambda kv: kv[1][0])[0]
            del _live_prev[oldest]
        _live_prev[onu.id] = (now, download, upload, down_bits, up_bits)

        sample = OnuLiveSample(
            serial_number=onu.serial_number,
            sampled_at=datetime.now(UTC),
            rx_power_dbm=None,
            olt_rx_power_dbm=None,
            in_octets=str(download),
            out_octets=str(upload),
            in_counter_bits=down_bits,
            out_counter_bits=up_bits,
            download_bps=download_bps,
            upload_bps=upload_bps,
        )
        _store(_live_cache, onu.id, sample, now=now)
        return sample
