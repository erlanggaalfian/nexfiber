"""Putaran 665 backend: atribusi serial TR-069 non-ASCII.

_match_devices dan _ip_serial_map di tr069_service melipat huruf
kunci serial dengan str.upper() di Python, yang memetakan karakter
non-ASCII menjadi huruf ASCII (ß -> SS, ﬀ -> FF, ſ -> S, ı -> I).
Device ACS ber-serial ßHT12345678 terlipat menjadi SSHT12345678 dan
teratribusi ke ONU pelanggan lain yang serialnya memang itu,
termasuk lolos penjaga ambiguitas IP manajemen karena dua serial
berbeda terlipat jadi satu. Keluarga putaran 654 (normalize_serial),
660, 662, 663, 664 yang belum sampai ke atribusi TR-069 ini. Lipat
huruf wajib ASCII saja (ascii_upper bersama); serial ASCII huruf
kecil tetap teratribusi.
"""

from types import SimpleNamespace

import pytest

from app.models.user import User
from app.services import tr069_service


def _device(serial, cr_url=None):
    igd = {"DeviceInfo": {"SerialNumber": {"_value": serial}}}
    if cr_url:
        igd["ManagementServer"] = {
            "ConnectionRequestURL": {"_value": cr_url}}
    return {"_id": f"dev-{serial}", "InternetGatewayDevice": igd}


def _onu(serial):
    return SimpleNamespace(
        id=7, olt_id=1, serial_number=serial, ip_address=None,
        name="ONU7", config_method="tr069", genieacs_device_id=None,
        pppoe_username=None)


class _MatchDb:
    """Fake DB kandidat global pola putaran 316: baris tetap,
    seolah prefilter SQL upper() ikut mengembalikannya."""

    def __init__(self, onus):
        self._onus = onus

    async def execute(self, stmt):
        rows = self._onus

        class _R:
            def scalars(self_inner):
                return SimpleNamespace(all=lambda: list(rows))

            def __iter__(self_inner):
                return iter(rows)
        return _R()


_SUPERADMIN = User(id=1, username="root", role="superadmin")

_PAIRS = [
    ("ßHT12345678", "SSHT12345678"),   # ß -> SS
    ("ﬀHT12345678", "FFHT12345678"),   # ﬀ -> FF
    ("ſHTT12345678", "SHTT12345678"),   # ſ -> S
    ("ıHTT12345678", "IHTT12345678"),   # ı -> I
]


@pytest.mark.asyncio
@pytest.mark.parametrize("acs_serial,onu_serial", _PAIRS)
async def test_device_non_ascii_tidak_teratribusi_ke_onu_lain(
        acs_serial, onu_serial):
    matched = await tr069_service._match_devices(
        _MatchDb([_onu(onu_serial)]), _SUPERADMIN,
        [_device(acs_serial)])
    assert matched == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("onu_serial,acs_serial", _PAIRS)
async def test_onu_warisan_non_ascii_tidak_mengklaim_device_lain(
        onu_serial, acs_serial):
    matched = await tr069_service._match_devices(
        _MatchDb([_onu(onu_serial)]), _SUPERADMIN,
        [_device(acs_serial)])
    assert matched == {}


@pytest.mark.parametrize("acs_serial,canonical", _PAIRS)
def test_ip_serial_map_dua_serial_berbeda_tetap_ambigu(
        acs_serial, canonical):
    # Dua device berbeda berebut IP manajemen yang sama: penjaga
    # ambiguitas wajib membuangnya, bukan melipat keduanya jadi
    # satu serial kanonis yang tampak tak ambigu.
    devices = [
        _device(acs_serial, "http://10.0.0.5:7547/"),
        _device(canonical, "http://10.0.0.5:7547/"),
    ]
    assert tr069_service._ip_serial_map(devices) == {}


@pytest.mark.asyncio
async def test_serial_ascii_huruf_kecil_tetap_teratribusi():
    onu = _onu("FHTTC19C447C")
    matched = await tr069_service._match_devices(
        _MatchDb([onu]), _SUPERADMIN, [_device("fhttc19c447c")])
    assert matched == {"FHTTC19C447C": onu}
    assert tr069_service._ip_serial_map(
        [_device("fhttc19c447c", "http://10.0.0.5:7547/")]) == {
            "10.0.0.5": "FHTTC19C447C"}
