"""Putaran 348 backend C/D.

D348-1: list_onu_ids mengatribusikan baris onu stanza PON lain
pada keluaran bergeser ke PON yang ditanyakan.
D348-2: domain generic TR-069 melewatkan suffix yang domain
section-nya sudah ditegakkan (SSID kosong/bukan teks,
KeyPassphrase, TransmitPower, MaxMRUSize, TelnetPort,
ExternalPortEndRange).
D348-3: xsd:dateTime menerima bentuk bukan dateTime XSD
(tanggal saja, pemisah spasi, offset tanpa titik dua) di
gerbang enqueue dan pertahanan worker.
"""

import pytest

from app.core.exceptions import ValidationAppError
from app.drivers.zte_c320 import ZteC320Driver
from app.services import genieacs_service as acs
from app.services import tr069_service as tr069


def _driver_with_output(output: str) -> ZteC320Driver:
    driver = ZteC320Driver.__new__(ZteC320Driver)

    class _CliCM:
        async def __aenter__(self):
            return object()

        async def __aexit__(self, exc_type, exc, tb):
            return False

    async def fake_read(cli, command, read_timeout=60):
        return output

    driver._open_cli = lambda: _CliCM()
    driver._read = fake_read
    return driver


@pytest.mark.asyncio
async def test_d348_list_onu_ids_hanya_stanza_pon_diminta():
    output = (
        "interface gpon-olt_1/4/1\n"
        " onu 10 type ALL-ONT sn TESTSN000010\n"
        "!\n"
        "interface gpon-olt_1/4/2\n"
        " onu 11 type ALL-ONT sn TESTSN000011\n"
        " onu 12 type ALL-ONT sn TESTSN000012\n"
        "!\nend\n")
    assert await _driver_with_output(output).list_onu_ids(4, 1) == [10]


@pytest.mark.asyncio
async def test_d348_list_onu_ids_pon_kosong_stanza_lain_berisi():
    output = (
        "interface gpon-olt_1/4/2\n"
        " onu 11 type ALL-ONT sn TESTSN000011\n"
        "!\n"
        "interface gpon-olt_1/4/1\n"
        " linktrap disable\n"
        "!\nend\n")
    assert await _driver_with_output(output).list_onu_ids(4, 1) == []


def _generic_item(path, value, typ="xsd:string"):
    return {"section": "generic",
            "items": [{"path": path, "value": value, "type": typ}]}


_IGD = "InternetGatewayDevice."
_WLAN = _IGD + "LANDevice.1.WLANConfiguration.1."


@pytest.mark.parametrize("path,value,typ", [
    (_WLAN + "SSID", "", "xsd:string"),
    (_WLAN + "SSID", 123, "xsd:unsignedInt"),
    (_WLAN + "PreSharedKey.1.KeyPassphrase", "pendek", "xsd:string"),
    (_WLAN + "TransmitPower", 999, "xsd:unsignedInt"),
    (_IGD + "WANDevice.1.WANConnectionDevice.1."
     "WANPPPConnection.1.MaxMRUSize", 10, "xsd:unsignedInt"),
    (_IGD + "UserInterface.X_HW_CLITelnetAccess.TelnetPort",
     99999, "xsd:unsignedInt"),
    (_IGD + "WANDevice.1.WANConnectionDevice.1."
     "WANIPConnection.1.PortMapping.1.ExternalPortEndRange",
     99999, "xsd:unsignedInt"),
])
def test_d348_domain_generic_suffix_dikenal_ditolak(path, value, typ):
    with pytest.raises(ValidationAppError):
        tr069._validate_set_params(_generic_item(path, value, typ))


@pytest.mark.parametrize("path,value,typ", [
    (_WLAN + "SSID", "Rumah", "xsd:string"),
    (_WLAN + "PreSharedKey.1.KeyPassphrase", "kata-sandi-kuat",
     "xsd:string"),
    (_WLAN + "TransmitPower", 100, "xsd:unsignedInt"),
    (_IGD + "WANDevice.1.WANConnectionDevice.1."
     "WANPPPConnection.1.MaxMRUSize", 1492, "xsd:unsignedInt"),
    (_IGD + "UserInterface.X_HW_CLITelnetAccess.TelnetPort",
     23, "xsd:unsignedInt"),
])
def test_d348_domain_generic_suffix_dikenal_sah(path, value, typ):
    tr069._validate_set_params(_generic_item(path, value, typ))


@pytest.mark.parametrize("value", [
    "2026-01-01",
    "2026-01-01 10:00:00",
    "2026-01-01T10:00",
    "2026-01-01T10:00:00+07",
    "2026-W01-1T10:00:00",
    "2026-02-30T10:00:00Z",
    "2026-01-01T10:00:00+15:00",
    " 2026-01-01T10:00:00Z\n",
])
def test_d348_datetime_bukan_xsd_ditolak_enqueue(value):
    with pytest.raises(ValidationAppError):
        tr069._validate_set_params(_generic_item(
            _IGD + "DeviceInfo.X", value, "xsd:dateTime"))


@pytest.mark.parametrize("value", [
    "2026-01-01T10:00:00Z",
    "2026-01-01T10:00:00.123+07:00",
    "2026-01-01T10:00:00",
])
def test_d348_datetime_xsd_sah(value):
    tr069._validate_set_params(_generic_item(
        _IGD + "DeviceInfo.X", value, "xsd:dateTime"))


class _GenericClient:
    def __init__(self):
        self.calls = []

    async def set_params(self, device_id, param_values, timeout=25.0):
        self.calls.append(param_values)
        return False


@pytest.mark.asyncio
async def test_d348_datetime_bukan_xsd_ditolak_worker():
    client = _GenericClient()
    with pytest.raises(acs.AcsError):
        await acs.edit_generic_params(client, "d1", [{
            "path": _IGD + "DeviceInfo.X", "value": "2026-01-01",
            "type": "xsd:dateTime"}])
    assert client.calls == []
