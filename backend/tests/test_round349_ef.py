"""Putaran 349 backend E/F.

F349-1: reset terpusat conftest mengosongkan cache modul tetapi
melewatkan dua primitif sinkronisasi asyncio tingkat modul:
job_service._changed_cache_lock (kunci cache tick SSE bersama,
putaran 324) dan worker_main._slots (semaphore slot job paralel).
Keduanya terikat event loop pertama yang membuatnya menunggu
(_LoopBoundMixin): tes yang membuat kunci/semaphore itu
tercontended mengikatnya ke loop tes tersebut, dan tes berikutnya
(new loop per tes) yang ikut tercontended meledak RuntimeError
"bound to a different event loop" bergantung urutan suite, kelas
flake yang sama dengan lock per-kunci yang sudah dikosongkan
reset terpusat. Slot semaphore yang tidak dilepas tes sebelumnya
juga mengurangi konkurensi tes berikutnya diam-diam.
"""

import asyncio

from app.services import job_service
from app.worker import main as worker_main


def _bind_lock_to_this_loop(lock: asyncio.Lock) -> None:
    async def contend() -> None:
        await lock.acquire()
        waiter = asyncio.create_task(lock.acquire())
        await asyncio.sleep(0.01)
        waiter.cancel()
        try:
            await waiter
        except asyncio.CancelledError:
            pass
        lock.release()

    asyncio.run(contend())


def _contended_acquire(lock: asyncio.Lock) -> None:
    async def contend() -> None:
        await lock.acquire()
        waiter = asyncio.create_task(lock.acquire())
        await asyncio.sleep(0.01)
        lock.release()
        await asyncio.wait_for(waiter, 1)
        lock.release()

    asyncio.run(contend())


def test_f349_1_reset_mengganti_semaphore_slot_worker():
    from conftest import reset_module_caches

    slots = worker_main._slots

    async def exhaust_and_contend() -> None:
        for _ in range(worker_main.MAX_PARALLEL_JOBS):
            await slots.acquire()
        waiter = asyncio.create_task(slots.acquire())
        await asyncio.sleep(0.01)
        waiter.cancel()
        try:
            await waiter
        except asyncio.CancelledError:
            pass
        # Satu slot sengaja tidak dilepas: keadaan tes sebelumnya
        # tidak boleh mengurangi slot tes berikutnya.
        for _ in range(worker_main.MAX_PARALLEL_JOBS - 1):
            slots.release()

    asyncio.run(exhaust_and_contend())
    reset_module_caches()
    assert worker_main._slots._value == worker_main.MAX_PARALLEL_JOBS

    async def contend_again() -> None:
        for _ in range(worker_main.MAX_PARALLEL_JOBS):
            await worker_main._slots.acquire()
        waiter = asyncio.create_task(worker_main._slots.acquire())
        await asyncio.sleep(0.01)
        worker_main._slots.release()
        await asyncio.wait_for(waiter, 1)
        for _ in range(worker_main.MAX_PARALLEL_JOBS):
            worker_main._slots.release()

    asyncio.run(contend_again())


def test_f349_1_reset_mengganti_kunci_cache_tick_sse():
    from conftest import reset_module_caches

    _bind_lock_to_this_loop(job_service._changed_cache_lock)
    reset_module_caches()
    # Loop baru + contended: kunci lama meledak terikat loop
    # tes sebelumnya di sini.
    _contended_acquire(job_service._changed_cache_lock)
