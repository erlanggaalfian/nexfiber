import asyncio
import logging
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

# Kunci SNMP per OLT dalam satu proses worker: job SNMP mandiri dan fase
# SNMP sync_olt_metrics tidak boleh berjalan bersamaan untuk OLT yang
# sama (histori sinyal ganda, beban agen berlipat; putaran 20). Antar
# proses sudah dicegah index partial unique job sync_*; kunci ini
# menutup celah antar tipe job di proses yang sama (metrik vs optik
# mandiri adalah tipe berbeda sehingga partial unique mengizinkan).
_snmp_locks: dict[int, asyncio.Lock] = {}


def snmp_lock_for(olt_id: int) -> asyncio.Lock:
    return _snmp_locks.setdefault(olt_id, asyncio.Lock())


@asynccontextmanager
async def olt_cli_lock(olt_id: int) -> AsyncIterator[bool]:
    """Kunci "satu OLT = satu sesi CLI" lintas proses/worker (PRD 4.3).

    Pakai pg_try_advisory_lock LEVEL SESI pada koneksi khusus, bukan level transaksi:
    handler job (onu_service._record, vlan_service) commit di tengah job, dan kunci
    level transaksi akan ikut terlepas di situ — sesi CLI OLT jadi bisa dobel.
    `try_` (tanpa menunggu) = tidak mungkin deadlock; kalau proses mati, Postgres
    melepas kunci saat koneksinya tutup. Hasil False berarti OLT sedang dipakai.
    """
    key = olt_id % 2**31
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
                        "advisory unlock OLT %s gagal; koneksi ditutup",
                        olt_id, exc_info=True)
                    try:
                        await conn.invalidate()
                    except Exception:
                        pass


async def olt_write_lock_held(session: AsyncSession, olt_id: int) -> bool:
    """True bila kunci sesi tulis per OLT sedang dipegang proses mana pun.

    Dipakai worker menilai penolakan sesi: sesi tulis dari proses API
    (aksi langsung modal ONU) atau worker lain tidak terlihat hitungan
    sesi di memori proses ini, tetapi kunci advisory-nya terlihat di
    pg_locks. Kunci dua-int pg_try_advisory_lock(ns, key) tercatat
    sebagai locktype advisory, classid=ns, objid=key, objsubid=2."""
    key = olt_id % 2**31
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
