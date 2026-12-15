"""Putaran 614 backend: anak gather yang batal sendiri.

gather_cancel_on_error menjanjikan kegagalan pertama membatalkan
saudara yang belum selesai (putaran 161), tetapi asyncio.wait
FIRST_EXCEPTION tidak pernah kembali untuk task yang batal:
CancelledError bukan "exception" bagi wait. Anak yang batal
sendiri (mis. cabang yang dibatalkan batas waktu internalnya)
karena itu tidak membatalkan saudaranya; gather menunggu
saudara selesai alami (walk SNMP lambat, irisan Graph Data
memegang koneksi pool) sebelum akhirnya melempar
CancelledError, dan saudara yang tidak pernah selesai
menggantungkan gather selamanya padahal hasilnya sudah pasti
gagal.
"""

import asyncio

import pytest

from app.core.async_utils import gather_cancel_on_error


@pytest.mark.asyncio
async def test_anak_batal_sendiri_membatalkan_saudara():
    cancelled = asyncio.Event()

    async def self_cancel():
        raise asyncio.CancelledError()

    async def slow():
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    # wait_for hanya penjaga tes: sebelum perbaikan gather
    # menunggu slow() alami sehingga batas ini yang meledak
    # sebagai TimeoutError, bukan CancelledError dari anak.
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(
            gather_cancel_on_error(self_cancel(), slow()), timeout=5)
    assert cancelled.is_set()


@pytest.mark.asyncio
async def test_anak_batal_dan_gagal_urutan_masukan_menang():
    cancelled = asyncio.Event()

    async def boom():
        raise ValueError("walk gagal")

    async def self_cancel():
        raise asyncio.CancelledError()

    async def slow():
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    # Kegagalan pertama menurut urutan masukan yang dilempar,
    # sama seperti kegagalan biasa: ValueError mendahului
    # pembatalan anak kedua, dan saudara lambat tetap dibatalkan.
    with pytest.raises(ValueError, match="walk gagal"):
        await asyncio.wait_for(
            gather_cancel_on_error(boom(), self_cancel(), slow()),
            timeout=5)
    assert cancelled.is_set()


@pytest.mark.asyncio
async def test_saudara_dibatalkan_tidak_menutupi_kegagalan_asli():
    cancelled = asyncio.Event()

    async def slow():
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    async def boom():
        raise ValueError("walk gagal")

    # Saudara lambat urutan pertama dibatalkan gather sendiri;
    # pembatalan buatannya tidak boleh menggantikan ValueError
    # anak kedua yang benar-benar gagal.
    with pytest.raises(ValueError, match="walk gagal"):
        await asyncio.wait_for(
            gather_cancel_on_error(slow(), boom()), timeout=5)
    assert cancelled.is_set()
