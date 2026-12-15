"""Putaran 621 backend: safe_float tidak mengarang pengukuran dari
teks angka non-kanonis.

safe_float adalah satu definisi koersi nilai tersimpan/eksternal
(ACS, JSONB, kolom Numeric) menjadi float finite. Jalur stringnya
memakai float() polos, yang menerima underscore pemisah
("-2_1.5" menjadi -21.5) dan digit Unicode ("١٢.٥" menjadi 12.5)
sebagai pengukuran sah. Disiplin yang sama sudah ditutup di
strict_int berkas yang sama (269 D8), _snmp_int driver, dan
dbm_float laporan CLI: teks angka perangkat/JSONB yang sah adalah
desimal ASCII kanonis, bentuk lain tidak terbaca (None), bukan
angka karangan yang tampil sebagai bacaan.
"""

import pytest

from app.core.payload_int import safe_float
from app.services import genieacs_service


@pytest.mark.parametrize("raw", [
    "1_0", "-2_1.5", "1_000.25",  # underscore pemisah float()
    "١٢.٥", "１２", "-٢١.٥",  # digit Unicode float()
    "1_0e1", "1e1_0",
])
def test_safe_float_teks_non_kanonis_none(raw):
    assert safe_float(raw) is None


@pytest.mark.parametrize("raw,expected", [
    ("-25.5", -25.5), (" 3.25 ", 3.25), ("1e2", 100.0),
    ("+5", 5.0), (".5", 0.5), ("5.", 5.0), ("-0", -0.0),
    (5, 5.0), (2.5, 2.5),
])
def test_safe_float_teks_kanonis_tetap_sah(raw, expected):
    assert safe_float(raw) == expected


def test_optical_power_acs_teks_underscore_tidak_terbaca():
    dev = {"VirtualParameters": {"OpticalPower": {"_value": "-2_1.5"}}}
    assert genieacs_service._optical_power(dev) is None
    dev_ok = {"VirtualParameters": {"OpticalPower": {"_value": "-21.5"}}}
    assert genieacs_service._optical_power(dev_ok) == -21.5
