"""Putaran 421 C/D: pemangkasan kunci cache GenieACS membuang kunci
yang penunggunya baru dibangunkan.

Putaran 375 memperbaiki empat registry kunci koalesensi yang
memangkas entri hanya dengan syarat `not locked()`: asyncio.Lock
yang baru di-release pemiliknya menjawab locked() False selagi
penunggu yang dibangunkan belum berjalan lagi, jadi pemangkasan
pada jendela itu membuang kunci dari registry dan pemanggil
berikutnya membuat kunci baru, dua seksi kritis berjalan bersamaan.

Dua registry yang sama di genieacs_service luput dari perbaikan
itu: `_store_devices_cache` dan `_store_faults_cache` membuang
kunci yang kuncinya tidak ada di cache dan `not locked()`. Urutan
nyata: pemegang kunci K gagal mengambil daftar dari NBI (tidak
ada entri cache yang disimpan, atau entri lamanya kedaluwarsa),
melepas kunci, penunggu K dibangunkan tetapi belum berjalan;
penyimpanan cache kunci lain pada jendela itu menyapu entri
kedaluwarsa K lalu memangkas kunci K; pemanggil K berikutnya
membuat kunci baru dan mengunduh daftar paginasi penuh dari NBI
bersamaan dengan penunggu, dan unduhan yang lebih lama bisa
menyimpan hasilnya sesudah yang lebih baru sehingga data basi
mendapat TTL segar. Perbaikan: penilaian yang sama dengan
putaran 375, `lock_in_use` (terpegang ATAU masih punya penunggu
yang tidak dibatalkan), untuk kedua pemangkasan.
"""

import asyncio

from app.services import genieacs_service as ga


async def _lock_with_woken_waiter():
    """Kunci yang pemiliknya baru release, penunggunya belum jalan."""
    lock = asyncio.Lock()
    await lock.acquire()
    waiter = asyncio.create_task(lock.acquire())
    await asyncio.sleep(0)
    lock.release()
    assert not lock.locked()
    return lock, waiter


async def test_devices_lock_with_woken_waiter_not_pruned():
    lock, waiter = await _lock_with_woken_waiter()
    saved_locks = dict(ga._devices_locks)
    saved_cache = dict(ga._devices_cache)
    target = ("http://nbi-target", None)
    try:
        ga._devices_locks.clear()
        ga._devices_cache.clear()
        ga._devices_locks[target] = lock
        # Penyimpanan kunci lain memicu sapuan kunci tak-tercache.
        ga._store_devices_cache(("http://nbi-lain", None), [])
        # Kunci target masih terdaftar dan objek yang sama:
        # pemanggil berikutnya menunggu kunci yang sama dengan
        # penunggu yang sedang dibangunkan, bukan kunci baru.
        assert ga._devices_lock(target) is lock
    finally:
        ga._devices_locks.clear()
        ga._devices_locks.update(saved_locks)
        ga._devices_cache.clear()
        ga._devices_cache.update(saved_cache)
        await waiter
        lock.release()


async def test_faults_lock_with_woken_waiter_not_pruned():
    lock, waiter = await _lock_with_woken_waiter()
    saved_locks = dict(ga._faults_locks)
    saved_cache = dict(ga._faults_cache)
    target = ("http://nbi-target", None, None)
    try:
        ga._faults_locks.clear()
        ga._faults_cache.clear()
        ga._faults_locks[target] = lock
        ga._store_faults_cache(("http://nbi-lain", None, None), [])
        assert ga._faults_lock(target) is lock
    finally:
        ga._faults_locks.clear()
        ga._faults_locks.update(saved_locks)
        ga._faults_cache.clear()
        ga._faults_cache.update(saved_cache)
        await waiter
        lock.release()


async def test_free_devices_and_faults_locks_still_pruned():
    """Kunci bebas tanpa penunggu tetap dipangkas: registry tidak
    bocor hanya karena penilaian penunggu ditambahkan."""
    saved_dlocks = dict(ga._devices_locks)
    saved_dcache = dict(ga._devices_cache)
    saved_flocks = dict(ga._faults_locks)
    saved_fcache = dict(ga._faults_cache)
    try:
        ga._devices_locks.clear()
        ga._devices_cache.clear()
        ga._devices_locks[("http://nbi-bebas", None)] = asyncio.Lock()
        ga._store_devices_cache(("http://nbi-lain", None), [])
        assert ("http://nbi-bebas", None) not in ga._devices_locks

        ga._faults_locks.clear()
        ga._faults_cache.clear()
        ga._faults_locks[("http://nbi-bebas", None, None)] = \
            asyncio.Lock()
        ga._store_faults_cache(("http://nbi-lain", None, None), [])
        assert ("http://nbi-bebas", None, None) not in ga._faults_locks
    finally:
        ga._devices_locks.clear()
        ga._devices_locks.update(saved_dlocks)
        ga._devices_cache.clear()
        ga._devices_cache.update(saved_dcache)
        ga._faults_locks.clear()
        ga._faults_locks.update(saved_flocks)
        ga._faults_cache.clear()
        ga._faults_cache.update(saved_fcache)
