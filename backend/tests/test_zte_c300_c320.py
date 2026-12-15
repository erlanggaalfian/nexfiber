"""Persiapan ZTE C300 dan C320 (perintah pemilik 2026-12-05).

Kedua model kini berkas driver yang terpisah penuh (perintah
pemilik 2026-12-15: benar benar terpisah, menggantikan basis
bersama 2026-12-05): zte_c300.py dan zte_c320.py masing masing
memuat seluruh logika CLI dan SNMP modelnya, tidak saling
mewarisi dan tidak saling mengimpor. Perbedaan yang diketahui:
show version ambigu di C300, ifDescr kosong di C300, slot C300
sampai 20 di produksi. Yang dijaga di sini: isian model operator terkanonisasi
supaya "c300"/"ZXA10 C300" is not is rejected 501, tiap model
menyelesaikan ke kelas drivernya sendiri, dan kapasitas port PON
C300 is full (224) diterima skema.
"""
import pytest

from app.core.exceptions import NotSupportedError
from app.drivers.registry import canonical_model, get_driver_class
from app.drivers.zte_c300 import ZteC300Driver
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


@pytest.mark.parametrize("raw,expected", [
    ("C300", ZteC300Driver), ("c300", ZteC300Driver),
    ("ZXA10 C300", ZteC300Driver), ("C320", ZteC320Driver),
    ("c320", ZteC320Driver),
])
def test_registry_menyelesaikan_kedua_model(raw, expected):
    assert get_driver_class("zte", raw) is expected


def test_driver_per_model_berkas_terpisah_penuh():
    # Berkas terpisah penuh: tidak ada basis bersama, tidak ada
    # pewarisan antar model, dan tidak ada impor antar berkas.
    import inspect

    from app.drivers import zte_c300, zte_c320

    assert ZteC300Driver.__bases__ == ZteC320Driver.__bases__
    assert not issubclass(ZteC300Driver, ZteC320Driver)
    assert not issubclass(ZteC320Driver, ZteC300Driver)
    assert ZteC300Driver is not ZteC320Driver
    assert "zte_c320" not in inspect.getsource(zte_c300).split("class ZteC300Driver")[0].replace(
        "driver C320 di zte_c320.py", "")
    assert "from app.drivers.zte_c320" not in inspect.getsource(zte_c300)
    assert "from app.drivers.zte_c300" not in inspect.getsource(zte_c320)
    assert ZteC300Driver.MODEL_NAME == "C300"
    assert ZteC320Driver.MODEL_NAME == "C320"
    assert ZteC300Driver.IFDESCR_RELIABLE is False
    assert ZteC320Driver.IFDESCR_RELIABLE is True
    assert ZteC300Driver.VERSION_COMMAND == "show version-running"


def test_registry_model_tidak_dikenal_tetap_501():
    with pytest.raises(NotSupportedError):
        get_driver_class("zte", "C600")


def test_driver_menyimpan_model_kanonis():
    driver = ZteC300Driver(
        host="192.0.2.1", cli_username="u", cli_password="p",
        cli_protocol="ssh", cli_port=22, snmp_community="public",
        snmp_port=161, model="C300")
    assert driver.model == "C300"
    driver320 = ZteC320Driver(
        host="192.0.2.1", cli_username="u", cli_password="p",
        cli_protocol="ssh", cli_port=22, snmp_community="public",
        snmp_port=161)
    assert driver320.model == "C320"


def _create_body(**over):
    body = {
        "name": "SMG", "host": "192.0.2.2", "vendor": "zte",
        "model": "C300", "cli_username": "u", "cli_password": "p",
        "snmp_community": "public",
    }
    body.update(over)
    return OltCreate(**body)


def test_jumlah_port_pon_bukan_isian_operator():
    """Jumlah port PON hasil scan aplikasi (keputusan pemilik
    2026-12-05): skema mulai 0, Value klien lama tetap diterima
    (diabaikan service) supaya is not is rejected extra=forbid."""
    assert _create_body().pon_port_count == 0
    assert _create_body(pon_port_count=224).pon_port_count == 224


def test_skema_menolak_port_pon_di_atas_batas():
    with pytest.raises(Exception):
        _create_body(pon_port_count=257)


@pytest.mark.asyncio
async def test_upsert_port_menulis_jumlah_hasil_scan():
    """Sesudah port terdeteksi terdaftar, pon_port_count OLT ditulis
    dari hitungan baris PonPort, not dari isian operator."""
    from datetime import UTC, datetime

    from app.services import sync_service

    executed = []

    class FakeSession:
        async def execute(self, stmt):
            executed.append(stmt)

    await sync_service._upsert_pon_ports(
        FakeSession(), 7, {(2, 1): 101, (2, 2): 102}, datetime.now(UTC))
    assert len(executed) == 2
    update_sql = str(executed[1].compile(
        compile_kwargs={"literal_binds": True}))
    assert "UPDATE olts" in update_sql
    assert "pon_port_count" in update_sql
    assert "count" in update_sql.lower()
