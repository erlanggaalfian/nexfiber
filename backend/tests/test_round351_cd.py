"""Putaran 351 backend C/D.

D351-1: regex validasi TR-069 memakai \\d yang pada str Python
menerima digit desimal Unicode (Arab-Indic dan kawan-kawan).
Nilai xsd:dateTime berdigit Unicode lolos gerbang enqueue dan
pertahanan worker lalu terkirim mentah ke ACS sebagai fault
perangkat, dan segmen instance path WAN/Voice/PortMapping
berdigit Unicode lolos validator enqueue maupun worker lalu
terkirim sebagai path yang tidak pernah ada di perangkat.
Digit sah TR-069/XSD hanya ASCII [0-9], disiplin yang sama
dengan _snmp_int/_small_int/strict_int di jalur lain.
"""

import pytest

from app.core.exceptions import ValidationAppError
from app.services import genieacs_service as acs
from app.services import tr069_service as tr069

AR = "١"  # Arabic-Indic digit one


@pytest.mark.parametrize("value", [
    f"{AR}026-01-01T00:00:00Z",
    f"2026-01-01T00:00:00.{AR}23Z",
    f"2026-01-01T00:00:00+0{AR}:00",
    "2026-01-01T00:00:00Z",
])
def test_d351_xsd_datetime_hanya_digit_ascii(value):
    expected = value == "2026-01-01T00:00:00Z"
    assert acs.valid_xsd_datetime(value) is expected


def test_d351_enqueue_base_path_digit_unicode_ditolak():
    base = ("InternetGatewayDevice.WANDevice." + AR +
            ".WANConnectionDevice.1.WANPPPConnection.1")
    with pytest.raises(ValidationAppError):
        tr069._validate_set_params(
            {"section": "ppp", "base_path": base,
             "fields": {"enable": True}})


def test_d351_enqueue_port_mapping_path_digit_unicode_ditolak():
    path = ("InternetGatewayDevice.WANDevice.1.WANConnectionDevice.1"
            ".WANPPPConnection.1.PortMapping." + AR)
    with pytest.raises(ValidationAppError):
        tr069._validate_set_params(
            {"section": "port_forward",
             "fields": {"action": "delete", "path": path}})


class _Client:
    def __init__(self):
        self.calls = []

    async def set_params(self, device_id, values, timeout=15.0):
        self.calls.append((device_id, values))
        return False

    async def delete_object(self, device_id, path):
        self.calls.append((device_id, path))
        return False


@pytest.mark.asyncio
async def test_d351_worker_base_path_digit_unicode_ditolak():
    client = _Client()
    base = ("InternetGatewayDevice.WANDevice." + AR +
            ".WANConnectionDevice.1.WANPPPConnection.1")
    with pytest.raises(acs.AcsError):
        await acs.edit_ppp_params(client, "dev1", {"enable": True}, base)
    assert client.calls == []


@pytest.mark.asyncio
async def test_d351_worker_voice_base_digit_unicode_ditolak():
    client = _Client()
    base = ("InternetGatewayDevice.Services.VoiceService." + AR +
            ".VoiceProfile.1.Line.1")
    with pytest.raises(acs.AcsError):
        await acs.edit_section_params(
            client, "dev1", "voice", {"enable": True}, base=base)
    assert client.calls == []


@pytest.mark.asyncio
async def test_d351_worker_port_mapping_digit_unicode_ditolak():
    client = _Client()
    path = ("InternetGatewayDevice.WANDevice.1.WANConnectionDevice.1"
            ".WANIPConnection.1.PortMapping." + AR)
    with pytest.raises(acs.AcsError):
        await acs.delete_port_mapping(client, "dev1", path)
    assert client.calls == []


@pytest.mark.asyncio
async def test_d351_worker_base_ascii_tetap_jalan():
    client = _Client()
    base = ("InternetGatewayDevice.WANDevice.1.WANConnectionDevice.1"
            ".WANPPPConnection.1")
    result = await acs.edit_ppp_params(
        client, "dev1", {"enable": True}, base)
    assert result["sent"] == ["enable"]
    assert len(client.calls) == 1
