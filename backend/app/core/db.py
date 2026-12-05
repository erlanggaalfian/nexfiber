import asyncio
import logging
import zlib
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager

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
# Namespace kunci SNMP per perangkat lintas proses: serialisasi
# walk SNMP antar tipe job (status/metadata/optik/trafik/metrik)
# tidak cukup dijaga kunci memori satu proses dan indeks partial
# unique per tipe (tipe berbeda boleh running bersamaan di proses
# berbeda), jadi kunci advisory sesi Postgres yang memutuskannya.
SNMP_LOCK_NAMESPACE = 0x6E7B  # 'n{'
# Namespace kunci tulis perangkat per ONU: job pengubah perangkat
# untuk ONU yang sama (CLI maupun ACS/NBI) tidak boleh berjalan
# bersamaan. Kunci CLI per perangkat hanya menserialkan job CLI;
# job ACS berjalan tanpa kunci apa pun, jadi set-params ACS bisa
# menyisip di tengah job tulis CLI ONU yang sama (dua kanal
# mengubah WAN yang sama, tulisan DB-nya balapan). Indeks partial
# unique per ONU hanya mencegah tipe yang sama.
ONU_WRITE_LOCK_NAMESPACE = 0x6E7C  # 'n|'

# Kunci SNMP per perangkat dalam satu proses worker: job SNMP mandiri
# dan fase SNMP sync_olt_metrics tidak boleh berjalan bersamaan untuk
# perangkat yang sama (histori sinyal ganda, beban agen berlipat;
# putaran 20). Indeks partial unique hanya mencegah tipe yang sama
# antar proses; antar tipe (metrik vs optik mandiri) kunci memori
# ini menutup celah di proses yang sama dan snmp_device_lock
# (advisory Postgres) menutup celah antar prosesnya.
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
async def _session_advisory_lock(namespace: int, key: int,
                                 label: str,
                                 wait: bool = False,
                                 best_effort: bool = False) -> AsyncIterator[bool]:
    """Kunci advisory level sesi pada koneksi khusus.

    Level sesi, bukan transaksi: handler job commit di tengah job,
    dan kunci level transaksi akan ikut terlepas di situ. `try_`
    (tanpa menunggu) = tidak mungkin deadlock; kalau proses mati,
    Postgres melepas kunci saat koneksinya tutup. `wait=True`
    mengulang try tiap detik sampai dapat (pembatalan asyncio
    menutup koneksi lewat konteks engine.connect, jadi tidak ada
    kunci yang tertinggal). Hasil False berarti kunci sedang
    dipegang proses lain.

    `best_effort=True` (hanya kunci SNMP): DB tidak terjangkau saat
    mengakuisisi berarti pekerjaan DB job itu sendiri akan gagal
    jujur di langkah berikutnya, jadi kunci dilewati dengan
    peringatan alih-alih menggagalkan bacaan perangkat yang masih
    bisa berjalan; kunci tulis CLI tidak pernah best-effort.
    """
    held = False
    proceed = False
    # Pembukaan koneksi ikut di dalam best-effort: kegagalan connect
    # (DB restart, pool habis, jaringan putus) adalah bentuk paling
    # umum "DB tidak terjangkau saat mengakuisisi", dan bentuk lama
    # membiarkannya lolos sebagai OSError sebelum try best-effort
    # sempat berjalan, sehingga fase SNMP metrik dan job SNMP worker
    # runtuh alih-alih jalan tanpa kunci seperti rancangannya
    # (pola yang sama sudah benar di cli_read_session). Kunci
    # non-best-effort tetap melempar: kunci tulis CLI tidak boleh
    # dilewati diam-diam.
    async with AsyncExitStack() as stack:
        try:
            conn = await stack.enter_async_context(engine.connect())
        except asyncio.CancelledError:
            raise
        except Exception:
            if not best_effort:
                raise
            logging.getLogger("nexfiber.db").warning(
                "advisory lock %s tidak bisa diambil; jalan tanpa kunci "
                "lintas proses", label, exc_info=True)
            yield True
            return
        try:
            while True:
                held = bool(await conn.scalar(
                    text("SELECT pg_try_advisory_lock(:ns, :key)"),
                    {"ns": namespace, "key": key},
                ))
                if held or not wait:
                    break
                await asyncio.sleep(1.0)
            proceed = held
        except asyncio.CancelledError:
            # Pembatalan job tidak boleh tertelan best-effort:
            # konteks engine.connect menutup koneksi (melepas kunci
            # sesi bila sempat terpegang) dan pembatalan diteruskan.
            raise
        except Exception:
            if not best_effort:
                raise
            logging.getLogger("nexfiber.db").warning(
                "advisory lock %s tidak bisa diambil; jalan tanpa kunci "
                "lintas proses", label, exc_info=True)
            proceed = True
        try:
            yield proceed
        finally:
            if held:
                # Wajib: koneksi kembali ke pool, kunci sesi tidak lepas sendiri.
                try:
                    await conn.exec_driver_sql(
                        f"SELECT pg_advisory_unlock({namespace}, {key})"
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
                        "advisory unlock %s gagal; koneksi ditutup",
                        label, exc_info=True)
                    try:
                        await conn.invalidate()
                    except Exception:
                        pass


@asynccontextmanager
async def olt_cli_lock(dkey: str) -> AsyncIterator[bool]:
    """Kunci "satu OLT = satu sesi CLI" lintas proses/worker (PRD 4.3)."""
    async with _session_advisory_lock(
            CLI_LOCK_NAMESPACE, _advisory_key(dkey),
            f"perangkat {dkey}") as got:
        yield got


@asynccontextmanager
async def snmp_device_lock(dkey: str,
                           wait: bool = False) -> AsyncIterator[bool]:
    """Kunci walk SNMP satu perangkat lintas proses dan antar tipe job.

    Pasangan kunci memori snmp_lock_for: kunci memori menserialkan
    tipe berbeda di satu proses, kunci ini menserialkannya antar
    proses (indeks partial unique hanya per tipe). Job SNMP mandiri
    memakainya tanpa menunggu (gagal = antre ulang tanpa penalti,
    pola kunci memori); fase SNMP sync_olt_metrics memakainya
    dengan wait=True (menunggu seperti kunci memorinya, dibatasi
    batas keras job pemanggil).
    """
    async with _session_advisory_lock(
            SNMP_LOCK_NAMESPACE, _advisory_key(dkey),
            f"SNMP perangkat {dkey}", wait=wait,
            best_effort=True) as got:
        yield got


@asynccontextmanager
async def onu_write_lock(onu_id: int) -> AsyncIterator[bool]:
    """Kunci "satu ONU = satu job pengubah perangkat" lintas proses.

    Tanpa menunggu (try): pemanggil menunda job tanpa penalti bila
    kunci dipegang, pola yang sama dengan kunci tulis CLI. Tidak
    best-effort: kunci tulis tidak boleh dilewati diam-diam saat DB
    tidak terjangkau, jobnya gagal jujur dan di-retry.
    """
    async with _session_advisory_lock(
            ONU_WRITE_LOCK_NAMESPACE, _advisory_key(onu_id),
            f"ONU {onu_id}") as got:
        yield got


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
