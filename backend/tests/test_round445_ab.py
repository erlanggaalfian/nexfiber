"""Putaran 445 A/B: identitas nama master (tipe ONU, preset) tanpa btrim.

get_or_create_onu_type memotong nama device ke 100 karakter hanya
dengan rstrip("-"): potongan yang jatuh tepat sesudah spasi menyimpan
nama ber-spasi-ekor. Semua cek identitas sesudah itu (pencarian
sinkron, onu_type_name_taken, preset_name_taken, cek preset update)
membandingkan lower(name) tanpa btrim, padahal filter type-options
putaran 442 sudah menilai lower(btrim(...)). Akibatnya nama bersih
yang sama lolos sebagai baris katalog/preset kedua, dan sinkron
berikutnya tidak menemukan baris ber-spasi itu.
"""
from contextlib import asynccontextmanager

import pytest

from app.repositories import master_data_repo as repo
from app.services import master_data_service


class _CaptureDb:
    def __init__(self):
        self.seen: list[str] = []
        self.added = []

    async def scalar(self, stmt):
        self.seen.append(str(stmt.compile(
            compile_kwargs={"literal_binds": True})))
        return None

    def begin_nested(self):
        @asynccontextmanager
        async def _ctx():
            yield

        return _ctx()

    def add(self, obj):
        self.added.append(obj)

    async def flush(self):
        pass

    async def rollback(self):
        pass


@pytest.mark.asyncio
async def test_get_or_create_onu_type_potongan_spasi_ekor_dibuang():
    db = _CaptureDb()
    created = await master_data_service.get_or_create_onu_type(
        db, "A" * 99 + " B")
    assert created is not None
    assert created.name == "A" * 99


@pytest.mark.asyncio
async def test_get_or_create_onu_type_cari_btrim():
    db = _CaptureDb()
    await master_data_service.get_or_create_onu_type(db, "HG8145V5")
    assert "translate(btrim(onu_types.name)" in db.seen[0]  # ascii 673
    assert "'hg8145v5'" in db.seen[0]


@pytest.mark.asyncio
async def test_onu_type_name_taken_btrim():
    db = _CaptureDb()
    assert await repo.onu_type_name_taken(db, " HG8145V5 ", None) is False
    assert "translate(btrim(onu_types.name)" in db.seen[0]  # ascii 673
    assert "'hg8145v5'" in db.seen[0]


@pytest.mark.asyncio
async def test_preset_name_taken_btrim():
    db = _CaptureDb()
    assert await repo.preset_name_taken(db, 7, " Paket Rumahan ") is False
    # translate ASCII, bukan lower (putaran 671).
    assert "translate(btrim(onu_presets.name)" in db.seen[0]
    assert "'paket rumahan'" in db.seen[0]
