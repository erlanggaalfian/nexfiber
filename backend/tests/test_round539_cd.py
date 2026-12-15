"""Putaran 539 (C/D): cap _timestamp ACS float negatif raksasa.

_timestamp_ms menjanjikan bentuk rusak menjawab None (tidak
terbaca), dan putaran 265 menjaga NaN/Inf serta int di luar
rentang aman JSON. Tetapi float negatif finite raksasa (mis.
-1e308 dari pohon ACS rusak) lolos cek finite, masuk cabang
detik karena tidak > 1e11, lalu value * 1000 menjadi -inf dan
int(-inf) melempar OverflowError yang menembus
_subtree_timestamp_ms ke detail TR-069 (500), bukan None.
Cabang positif aman karena nilai > 1e11 tidak dikalikan.
Pola yang sama sudah diperbaiki di _meters driver (269 D15:
batasi sebelum konversi, nilai negatif raksasa sama
berbahayanya).
"""
from app.services import genieacs_service as acs


def test_timestamp_ms_float_negatif_raksasa_none():
    assert acs._timestamp_ms(-1e308) is None
    assert acs._timestamp_ms(-1e306) is None
    # Tepat di luar rentang aman sesudah dikali 1000 juga None,
    # bukan angka ms di luar 2^53-1.
    assert acs._timestamp_ms(-9.1e12) is None


def test_subtree_timestamp_node_negatif_raksasa_tidak_meledak():
    past_ms = 1_700_000_000_000
    node = {"_timestamp": -1e308,
            "child": {"_timestamp": past_ms}}
    assert acs._subtree_timestamp_ms(node, [10]) == past_ms
    assert acs._subtree_timestamp_ms({"_timestamp": -1e308},
                                     [10]) is None


def test_timestamp_ms_negatif_dalam_rentang_tetap_terbaca():
    # Epoch negatif wajar (sebelum 1970) bukan pohon rusak:
    # semantik lama dipertahankan.
    assert acs._timestamp_ms(-1_700_000_000) == -1_700_000_000_000
    assert acs._timestamp_ms(1_700_000_000) == 1_700_000_000_000
