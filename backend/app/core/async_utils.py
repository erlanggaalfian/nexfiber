"""Utilitas asyncio bersama lintas lapisan."""

import asyncio


async def gather_cancel_on_error(*awaitables):
    """asyncio.gather yang membatalkan saudara saat satu gagal.

    gather polos meneruskan pengecualian pertama seketika tetapi
    task saudara tetap berjalan di latar (terbukti eksperimen
    putaran 161: task lambat masih pending sesudah gather
    melempar): walk SNMP saudara terus membebani agen yang baru
    saja gagal menjawab walk pertama, dan irisan seri Graph
    Data saudara (putaran 495) terus memegang koneksi pool
    membayar agregasi yang hasilnya tidak akan pernah dibaca.
    Di sini kegagalan pertama membatalkan saudara yang belum
    selesai, menunggu mereka benar-benar berhenti (hasilnya
    dibuang), lalu melempar pengecualian pertama itu.
    Pembatalan pemanggil (batas keras job) membatalkan semua
    dan diteruskan sebagai CancelledError. Hasil sukses
    mempertahankan urutan masukan seperti gather.

    Anak yang batal sendiri adalah kegagalan yang sama
    (putaran 614): asyncio.wait FIRST_EXCEPTION tidak pernah
    kembali untuk task batal (CancelledError bukan exception
    bagi wait), jadi bentuk lama menunggu saudara selesai
    alami sebelum melempar pembatalan itu dan saudara yang
    tidak pernah selesai menggantungkan gather selamanya.
    Penantian karena itu berputar FIRST_COMPLETED dan menilai
    task batal sebagai gagal."""
    tasks = [asyncio.ensure_future(a) for a in awaitables]
    if not tasks:
        return []

    def _failure(task):
        """Pengecualian task selesai, atau None bila sukses."""
        if task.cancelled():
            return asyncio.CancelledError()
        return task.exception()

    pending = set(tasks)
    try:
        while pending:
            done, pending = await asyncio.wait(
                pending, return_when=asyncio.FIRST_COMPLETED)
            if any(_failure(task) is not None for task in done):
                break
    except asyncio.CancelledError:
        for task in tasks:
            task.cancel()
        await asyncio.wait(tasks)
        raise
    # Task yang dibatalkan gather sendiri di bawah bukan
    # kegagalan asal: pembatalan buatannya tidak boleh
    # menggantikan pengecualian anak yang benar-benar gagal
    # hanya karena urutan masukannya lebih awal.
    cancelled_by_us = set(pending)
    if pending:
        for task in pending:
            task.cancel()
        try:
            await asyncio.wait(pending)
        except asyncio.CancelledError:
            # Pembatalan pemanggil yang mendarat selagi menunggu
            # saudara berhenti: batalkan lagi dan tunggu mereka
            # benar-benar berhenti sebelum meneruskannya, pola
            # jalur pembatalan di atas.
            for task in pending:
                task.cancel()
            await asyncio.wait(pending)
            raise
    # Pengecualian saudara yang ikut gagal sebelum pembatalan
    # mendarat diambil supaya tidak menjadi "exception was
    # never retrieved"; yang dilempar tetap kegagalan pertama
    # menurut urutan masukan, bukan urutan selesai.
    for task in tasks:
        exc = _failure(task)
        if exc is not None and not (
                task in cancelled_by_us and task.cancelled()):
            raise exc
    return [task.result() for task in tasks]
