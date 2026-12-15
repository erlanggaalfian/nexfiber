"""Putaran 664 backend: lipat huruf serial massal non-ASCII.

get_onu_ids_by_serials dan resolve_enqueue_targets mengelompokkan
fallback lipat-huruf dengan str.upper() di Python, yang memetakan
karakter non-ASCII menjadi huruf ASCII (ß -> SS, ﬀ -> FF, ſ -> S,
ı -> I). Baris warisan ber-serial ßHT12345678 terlipat menjadi
SSHT12345678, sehingga permintaan massal untuk serial SSHT12345678
yang tidak pernah ada ter-resolusi ke ONU lain itu, termasuk gerbang
enqueue job massal. Pola sama putaran 654/660/662/663 yang belum
sampai ke pengelompokan ini. Lipat huruf wajib ASCII saja
(ascii_upper bersama); serial ASCII huruf kecil tetap ter-resolusi.
"""

import pytest

from app.repositories.onu_repo import (
    get_onu_ids_by_serials, resolve_enqueue_targets)


class _FakeDb:
    """execute mengembalikan baris tetap, seolah query prefilter SQL
    upper() ikut mengembalikan baris warisan non-ASCII."""

    def __init__(self, rows):
        self._rows = rows

    async def execute(self, stmt):
        return list(self._rows)


@pytest.mark.asyncio
@pytest.mark.parametrize("stored,canonical", [
    ("ßHT12345678", "SSHT12345678"),   # ß -> SS
    ("ﬀHT12345678", "FFHT12345678"),   # ﬀ -> FF
    ("ſHTT12345678", "SHTT12345678"),   # ſ -> S
    ("ıHTT12345678", "IHTT12345678"),   # ı -> I
])
async def test_ids_serial_non_ascii_tidak_terlipat_ke_serial_lain(
        stored, canonical):
    db = _FakeDb([(7, stored)])
    assert await get_onu_ids_by_serials(db, [canonical], None) == {}


@pytest.mark.asyncio
async def test_ids_serial_ascii_huruf_kecil_tetap_ter_resolusi():
    db = _FakeDb([(7, "fhttc19c447c")])
    assert await get_onu_ids_by_serials(
        db, ["FHTTC19C447C"], None) == {"FHTTC19C447C": 7}


def _target_row(onu_id, serial):
    return (onu_id, 1, 1, 21, "success", None, serial, None,
            "enabled", "routing", 68)


@pytest.mark.asyncio
@pytest.mark.parametrize("stored,canonical", [
    ("ßHT12345678", "SSHT12345678"),
    ("ﬀHT12345678", "FFHT12345678"),
    ("ſHTT12345678", "SHTT12345678"),
    ("ıHTT12345678", "IHTT12345678"),
])
async def test_enqueue_serial_non_ascii_tidak_terlipat_ke_serial_lain(
        stored, canonical):
    db = _FakeDb([_target_row(7, stored)])
    targets, ambiguous = await resolve_enqueue_targets(
        db, [canonical], None)
    assert targets == {}
    assert ambiguous == set()


@pytest.mark.asyncio
async def test_enqueue_serial_ascii_huruf_kecil_tetap_ter_resolusi():
    db = _FakeDb([_target_row(7, "fhttc19c447c")])
    targets, ambiguous = await resolve_enqueue_targets(
        db, ["FHTTC19C447C"], None)
    assert targets["FHTTC19C447C"].id == 7
    assert ambiguous == set()
