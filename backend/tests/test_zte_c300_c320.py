"""Persiapan ZTE C300 dan C320 (perintah pemilik 2026-12-05).

Kedua model memakai satu driver: himpunan perintah CLI dan OID SNMP
sama, perbedaan yang diketahui (show version ambigu di C300, ifDescr
kosong di C300, slot C300 sampai 14) ditangani generik di driver.
Yang dijaga di sini: isian model operator terkanonisasi supaya
"c300"/"ZXA10 C300" tidak ditolak 501, driver terbangun untuk C300,
dan kapasitas port PON C300 penuh (224) diterima skema.
"""
import pytest

from app.core.exceptions import NotSupportedError
from app.drivers.registry import canonical_model, get_driver_class
from app.drivers.zte_c320 import ZteC320Driver
from app.schemas.olt import OltCreate


@pytest.mark.parametrize("raw,expected", [
    ("C320", "C320"),
    ("C300", "C300"),
    ("c300", "C300"),
    (" c320 ", "C320"),
    ("ZXA10 C300", "C300"),
    ("ZXA10-C320", "C320"),
    ("C-300", "C300"),
    ("C 320", "C320"),
])
def test_canonical_model_zte(raw, expected):
    assert canonical_model("zte", raw) == expected


@pytest.mark.parametrize("raw", ["C300", "c300", "ZXA10 C300", "C320", "c320"])
def test_registry_menyelesaikan_kedua_model(raw):
    assert get_driver_class("zte", raw) is ZteC320Driver


def test_registry_model_tidak_dikenal_tetap_501():
    with pytest.raises(NotSupportedError):
        get_driver_class("zte", "C600")


def test_driver_menyimpan_model_kanonis():
    driver = ZteC320Driver(
        host="192.0.2.1", cli_username="u", cli_password="p",
        cli_protocol="ssh", cli_port=22, snmp_community="public",
        snmp_port=161, model="C300")
    assert driver.model == "C300"


def _create_body(**over):
    body = {
        "name": "SMG", "host": "192.0.2.2", "vendor": "zte",
        "model": "C300", "cli_username": "u", "cli_password": "p",
        "snmp_community": "public", "pon_port_count": 224,
    }
    body.update(over)
    return OltCreate(**body)


def test_skema_menerima_port_pon_c300_penuh():
    assert _create_body().pon_port_count == 224


def test_skema_menolak_port_pon_di_atas_batas():
    with pytest.raises(Exception):
        _create_body(pon_port_count=257)
