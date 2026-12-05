import asyncio
import logging
import zlib
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from app.core.config import settings

# Pool dinaikkan karena setiap job CLI memegang satu koneksi tambahan untuk kunci
# per-OLT (olt_cli_lock) selain koneksi sesi kerjanya.
engine = create_async_engine(settings.database_url, pool_size=20, max_overflow=10)
SessionLocal = async_sessionmaker(engine, expire_on_commit=False)

# Namespace tetap advisory lock per OLT; harus sama di semua proses.
CLI_LOCK_NAMESPACE = 0x6E78  # 'nx'
# Namespace pendaftaran sesi CLI BACA live proses API (kunci shared):
# worker membacanya di pg_locks saat menilai penolakan sesi, supaya
# sesi baca API yang menghabiskan batas sesi perangkat tidak membuat
# job worker dihitung gagal sungguhan.
CLI_READ_LOCK_NAMESPACE = 0x6E79  # 'ny'
# Namespace kunci pemimpin scheduler worker: hanya satu proses yang
# menjalankan jadwal berkala (purge/scrub/advance rantai), proses
# worker lain tetap mengklaim job lewat SKIP LOCKED.
SCHEDULER_LOCK_NAMESPACE = 0x6E7A  # 'nz'

# Kunci SNMP per perangkat dalam satu proses worker: job SNMP mandiri
# dan fase SNMP sync_olt_metrics tidak boleh berjalan bersamaan untuk
# perangkat yang sama (histori sinyal ganda, beban agen berlipat;
# putaran 20). Antar proses sudah dicegah index partial unique job
# sync_*; kunci ini menutup celah antar tipe job di proses yang sama
# (metrik vs optik mandiri adalah tipe berbeda sehingga partial
# unique mengizinkan).
#
# Kunci berbasis host perangkat, bukan id baris OLT (2026-12-05):
# dua baris OLT bisa menunjuk perangkat fisik yang sama (kasus TGR
# dan WNG satu host), dan kunci per id membuat walk SNMP serta sesi
# CLI tulis keduanya berjalan paralel ke agen yang sama sehingga
# semua job melambat berlipat. Host yang sama = perangkat yang sama
# = satu kunci.
_snmp_locks: dict[str, asyncio.Lock] = {}


def device_key(host: str | None, olt_id: int | None,
               cli_port: int | None = None,
               snmp_port: int | None = None) -> str:
    """Kunci perangkat untuk kunci sesi: host+port ternormalisasi, atau id.

    Host dari kolom INET terbaca sebagai IPv4Address, bukan str:
    konversi str wajib sebelum normalisasi. Port ikut membedakan:
    beberapa perangkat fisik bisa berbagi satu IP publik lewat NAT
    dengan port CLI/SNMP berbeda (kasus WNG dan TGR, 2026-12-05),
    dan kunci host-saja akan menserialkan perangkat yang berbeda.
    """
    normalized = str(host or "").strip().lower()
    if not normalized:
        return f"id:{olt_id}"
    return f"{normalized}:{cli_port or ''}/{snmp_port or ''}"


def _advisory_key(dkey: str | int) -> int:
    if isinstance(dkey, int):
        return dkey % 2**31
    return zlib.crc32(dkey.encode()) % 2**31


def snmp_lock_for(dkey: str) -> asyncio.Lock:
    return _snmp_locks.setdefault(dkey, asyncio.Lock())


@asynccontextmanager
async def olt_cli_lock(dkey: str) -> AsyncIterator[bool]:
    """Kunci "satu OLT = satu sesi CLI" lintas proses/worker (PRD 4.3).

    Pakai pg_try_advisory_lock LEVEL SESI pada koneksi khusus, bukan level transaksi:
    handler job (onu_service._record, vlan_service) commit di tengah job, dan kunci
    level transaksi akan ikut terlepas di situ — sesi CLI OLT jadi bisa dobel.
    `try_` (tanpa menunggu) = tidak mungkin deadlock; kalau proses mati, Postgres
    melepas kunci saat koneksinya tutup. Hasil False berarti OLT sedang dipakai.
    """
    key = _advisory_key(dkey)
    async with engine.connect() as conn:
        got = bool(await conn.scalar(
            text("SELECT pg_try_advisory_lock(:ns, :key)"),
            {"ns": CLI_LOCK_NAMESPACE, "key": key},
        ))
        try:
            yield got
        finally:
            if got:
                # Wajib: koneksi kembali ke pool, kunci sesi tidak lepas sendiri.
                try:
                    await conn.exec_driver_sql(
                        f"SELECT pg_advisory_unlock({CLI_LOCK_NAMESPACE}, {key})"
                    )
                except Exception:
                    # Unlock gagal (koneksi DB putus di akhir job) tidak
                    # boleh menggantikan hasil handler: exception di
                    # finally ini menimpa galat perangkat yang sedang
                    # menyebar (penolakan deterministik berubah jadi
                    # galat DB sesaat yang di-retry) atau menggagalkan
                    # job yang sudah sukses. Koneksi di-invalidate
                    # supaya pool menutupnya dan Postgres melepas
                    # kunci sesi; mengembalikannya apa adanya
                    # membocorkan kunci ke pemakai pool berikutnya.
                    logging.getLogger("nexfiber.db").warning(
                        "advisory unlock perangkat %s gagal; koneksi ditutup",
                        dkey, exc_info=True)
                    try:
                        await conn.invalidate()
                    except Exception:
                        pass


@asynccontextmanager
async def cli_read_session(dkey: str | None) -> AsyncIterator[None]:
    """Daftarkan satu sesi CLI baca live selama konteks berjalan.

    Kunci advisory SHARED level sesi pada koneksi khusus: banyak
    pembaca boleh memegangnya bersamaan (bacaan paralel memang
    diizinkan), yang penting keberadaannya terlihat worker lewat
    pg_locks saat menilai penolakan sesi. Pendaftaran bersifat
    best-effort: gagal mendaftar (DB sesaat bermasalah) tidak boleh
    menggagalkan bacaan itu sendiri — perilaku kembali seperti
    sebelum pendaftaran ada, dan bacaan tetap menjawab jujur."""
    if dkey is None:
        yield
        return
    key = _advisory_key(dkey)
    conn = None
    locked = False
    try:
        conn = await engine.connect()
        await conn.exec_driver_sql(
            f"SELECT pg_advisory_lock_shared({CLI_READ_LOCK_NAMESPACE}, {key})")
        locked = True
    except Exception:
        logging.getLogger("nexfiber.db").warning(
            "pendaftaran sesi baca CLI perangkat %s gagal; bacaan jalan tanpa "
            "terdaftar", dkey, exc_info=True)
    try:
        yield
    finally:
        if conn is not None:
            if locked:
                try:
                    await conn.exec_driver_sql(
                        f"SELECT pg_advisory_unlock_shared("
                        f"{CLI_READ_LOCK_NAMESPACE}, {key})")
                except Exception:
                    # Sama seperti olt_cli_lock: koneksi di-invalidate
                    # supaya kunci sesi tidak bocor ke pemakai pool
                    # berikutnya; Postgres melepasnya saat koneksi tutup.
                    try:
                        await conn.invalidate()
                    except Exception:
                        pass
            await conn.close()


async def cli_read_lock_held(session: AsyncSession, dkey: str) -> bool:
    """True bila ada sesi CLI baca live terdaftar untuk perangkat ini.

    Pasangan cli_read_session: kunci dua-int shared tercatat di
    pg_locks sebagai locktype advisory, classid=namespace baca,
    objid=key, objsubid=2, mode ShareLock."""
    key = _advisory_key(dkey)
    found = await session.scalar(
        text(
            "SELECT 1 FROM pg_locks WHERE locktype = 'advisory' AND granted "
            "AND classid = :ns AND objid = :key AND objsubid = 2 LIMIT 1"
        ),
        {"ns": CLI_READ_LOCK_NAMESPACE, "key": key},
    )
    return found is not None


@asynccontextmanager
async def scheduler_leadership() -> AsyncIterator[bool]:
    """Coba pegang kepemimpinan scheduler selama konteks berjalan.

    Yield True bila proses ini pemimpin (boleh menjalankan jadwal
    berkala), False bila proses lain sudah memimpin. Kunci level
    sesi pada koneksi khusus yang dipegang selama konteks: pemimpin
    yang mati melepas kunci lewat penutupan koneksi, dan penantang
    yang mencoba lagi berkala mengambil alih tanpa campur tangan."""
    async with engine.connect() as conn:
        got = bool(await conn.scalar(
            text("SELECT pg_try_advisory_lock(:ns, 1)"),
            {"ns": SCHEDULER_LOCK_NAMESPACE},
        ))
        try:
            yield got
        finally:
            if got:
                try:
                    await conn.exec_driver_sql(
                        f"SELECT pg_advisory_unlock({SCHEDULER_LOCK_NAMESPACE}, 1)")
                except Exception:
                    try:
                        await conn.invalidate()
                    except Exception:
                        pass


async def olt_write_lock_held(session: AsyncSession, dkey: str) -> bool:
    """True bila kunci sesi tulis perangkat sedang dipegang proses mana pun.

    Dipakai worker menilai penolakan sesi: sesi tulis dari proses API
    (aksi langsung modal ONU) atau worker lain tidak terlihat hitungan
    sesi di memori proses ini, tetapi kunci advisory-nya terlihat di
    pg_locks. Kunci dua-int pg_try_advisory_lock(ns, key) tercatat
    sebagai locktype advisory, classid=ns, objid=key, objsubid=2."""
    key = _advisory_key(dkey)
    found = await session.scalar(
        text(
            "SELECT 1 FROM pg_locks WHERE locktype = 'advisory' AND granted "
            "AND classid = :ns AND objid = :key AND objsubid = 2 LIMIT 1"
        ),
        {"ns": CLI_LOCK_NAMESPACE, "key": key},
    )
    return found is not None


class Base(DeclarativeBase):
    pass


async def get_db() -> AsyncIterator[AsyncSession]:
    async with SessionLocal() as session:
        yield session
