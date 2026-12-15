"""Putaran 375 C/D: pemangkasan registry kunci koalesensi membuang
kunci yang penunggunya baru dibangunkan.

Empat registry kunci per perangkat/ONU (kunci SNMP core.db, kunci
traffic, kunci refresh-ip, kunci koalesensi probe OLT) memangkas
entri lama saat plafon 5000 tercapai dengan syarat hanya kunci
`not locked()`. Komentar ketiganya menjanjikan kunci yang ditunggu
permintaan lain tidak pernah dibuang, tetapi asyncio.Lock yang
baru di-release pemiliknya menjawab locked() False selagi
penunggu yang dibangunkan belum sempat berjalan lagi (future
penunggu sudah selesai, _locked belum dipasang penunggu).
Pemangkasan pada jendela itu membuang entri kunci dari registry,
permintaan ketiga untuk kunci yang sama membuat kunci baru, dan
dua seksi kritis berjalan bersamaan: walk SNMP ganda ke agen yang
sama, sesi baca refresh-ip ganda, atau probe community tulis
ganda, persis yang kunci koalesensi itu ada untuk mencegah.
Registry penuh bukan keadaan mustahil: plafonnya 5000 dan armada
produksi berorde ribuan ONU, jadi entri kunci per ONU memang
mencapai plafon selama proses hidup.

Perbaikan: satu definisi `lock_in_use` di core.db (terpegang ATAU
masih punya penunggu yang tidak dibatalkan) dipakai keempat
pemangkasan registry.
"""

import asyncio

from app.core import db as core_db
from app.services import olt_service, onu_action_service, onu_traffic_service


async def _lock_with_woken_waiter():
    """Kunci yang pemiliknya baru release, penunggunya belum jalan.

    Tanpa await sesudah release, penunggu yang dibangunkan belum
    berkesempatan memasang _locked: locked() False padahal seksi
    kritis berikutnya sudah pasti milik penunggu itu.
    """
    lock = asyncio.Lock()
    await lock.acquire()
    waiter = asyncio.create_task(lock.acquire())
    await asyncio.sleep(0)
    lock.release()
    assert not lock.locked()
    return lock, waiter


async def test_snmp_lock_registry_keeps_lock_with_woken_waiter():
    lock, waiter = await _lock_with_woken_waiter()
    saved = dict(core_db._snmp_locks)
    try:
        core_db._snmp_locks.clear()
        core_db._snmp_locks["device-target"] = lock
        for i in range(core_db._SNMP_LOCKS_MAX - 1):
            core_db._snmp_locks[f"device-{i}"] = asyncio.Lock()
        # Permintaan kunci baru memicu pemangkasan registry penuh.
        core_db.snmp_lock_for("device-baru")
        # Kunci target masih terdaftar dan objek yang sama:
        # permintaan berikutnya untuk device itu menunggu kunci
        # yang sama dengan penunggu yang sedang dibangunkan.
        assert core_db.snmp_lock_for("device-target") is lock
    finally:
        core_db._snmp_locks.clear()
        core_db._snmp_locks.update(saved)
        await waiter
        lock.release()


async def test_refresh_ip_lock_registry_keeps_lock_with_woken_waiter():
    lock, waiter = await _lock_with_woken_waiter()
    saved = dict(onu_action_service._refresh_ip_locks)
    try:
        onu_action_service._refresh_ip_locks.clear()
        onu_action_service._refresh_ip_locks[424242] = lock
        for i in range(onu_action_service._REFRESH_IP_MAX_TRACKED - 1):
            onu_action_service._refresh_ip_locks[i] = asyncio.Lock()
        onu_action_service._refresh_ip_lock(999999)
        assert onu_action_service._refresh_ip_lock(424242) is lock
    finally:
        onu_action_service._refresh_ip_locks.clear()
        onu_action_service._refresh_ip_locks.update(saved)
        await waiter
        lock.release()


async def test_traffic_lock_registry_keeps_lock_with_woken_waiter():
    lock, waiter = await _lock_with_woken_waiter()
    locks = {("target",): lock}
    for i in range(onu_traffic_service._MAX_TRACKED - 1):
        locks[(i,)] = asyncio.Lock()
    try:
        onu_traffic_service._onu_lock(locks, ("baru",))
        assert onu_traffic_service._onu_lock(locks, ("target",)) is lock
    finally:
        await waiter
        lock.release()


async def test_bounded_lock_registry_keeps_lock_with_woken_waiter():
    lock, waiter = await _lock_with_woken_waiter()
    locks = {"target": lock}
    for i in range(4999):
        locks[i] = asyncio.Lock()
    try:
        olt_service._bounded_lock(locks, "baru")
        assert olt_service._bounded_lock(locks, "target") is lock
    finally:
        await waiter
        lock.release()


async def test_lock_in_use_free_lock_with_only_cancelled_waiter():
    """Penunggu yang dibatalkan bukan pemakai: kunci bebas tetap
    bisa dipangkas, registry tidak bocor oleh waiter batal."""
    lock = asyncio.Lock()
    await lock.acquire()
    waiter = asyncio.create_task(lock.acquire())
    await asyncio.sleep(0)
    waiter.cancel()
    lock.release()
    # Future penunggu batal belum tentu dibersihkan dari antrean
    # lock sampai task-nya berjalan; penilaian tidak boleh
    # menganggapnya pemakai.
    assert core_db.lock_in_use(lock) is False
    try:
        await waiter
    except asyncio.CancelledError:
        pass
