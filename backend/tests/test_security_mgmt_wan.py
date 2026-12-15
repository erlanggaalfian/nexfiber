"""WAN manajemen belum terklasifikasi tidak boleh disentuh jalur tulis.

Kasus ONU 7266 (2026-12-14): sesudah replace, pohon ACS baru
memuat Enable/IP WAN manajemen TR-069 sedangkan Name dan
X_HW_SERVICELIST belum terbaca. _disable_other_wan menilai
koneksi itu internet lalu menonaktifkannya sesudah PPPoE
dipasang; ONU berhenti inform, refresh Security terantre
terus dan kartu Security kosong.
"""

import pytest

from app.services import tr069_service as tr069


def _val(v):
    return {"_value": v}


def _conn(name=None, enable=True, service=None, **extra):
    node = {"Enable": _val(enable), "ConnectionStatus": _val("Connected")}
    if name is not None:
        node["Name"] = _val(name)
    if service is not None:
        node["X_HW_SERVICELIST"] = _val(service)
    node.update({k: _val(v) for k, v in extra.items()})
    return node


def _device(ppp=None, ip=None):
    wcd = {}
    if ppp:
        wcd["1"] = {"WANPPPConnection": {
            str(i + 1): n for i, n in enumerate(ppp)}}
    if ip:
        wcd[str(len(wcd) + 1)] = {"WANIPConnection": {
            str(i + 1): n for i, n in enumerate(ip)}}
    return {"InternetGatewayDevice": {"WANDevice": {"1": {
        "WANConnectionDevice": wcd}}}}


class _Client:
    def __init__(self, device, refreshed=None, refresh_queued=False):
        self.device = device
        self.refreshed = refreshed
        self.refresh_queued = refresh_queued
        self.calls = []
        self.refresh_calls = []
        self.add_calls = []

    async def get_device(self, _id):
        return self.device

    async def refresh(self, _id, path):
        self.refresh_calls.append(path)
        if self.refreshed is not None:
            self.device = self.refreshed
        return self.refresh_queued

    async def set_params(self, _id, params):
        self.calls.append(params)
        return False

    async def add_object(self, _id, path):
        self.add_calls.append(path)
        # Instance baru muncul sebagai WANIPConnection.2.
        self.device = _device(ip=[
            _conn(enable=True, ExternalIPAddress="10.112.3.57"),
            _conn(enable=False),
        ])
        return False


def _sent_paths(client):
    return [p for call in client.calls for p in call]


@pytest.mark.asyncio
async def test_disable_other_wan_refresh_dulu_lalu_lewati_manajemen():
    before = _device(
        ppp=[_conn("3_INTERNET_R_VID_15", True, "INTERNET")],
        ip=[
            # Manajemen: Name/service belum terbaca.
            _conn(enable=True, ExternalIPAddress="10.112.3.57"),
            _conn("INTERNET", True, "INTERNET"),
        ])
    after = _device(
        ppp=[_conn("3_INTERNET_R_VID_15", True, "INTERNET")],
        ip=[
            _conn("OLT_C_TR069_DHCP_WAN", True, "TR069",
                  ExternalIPAddress="10.112.3.57"),
            _conn("INTERNET", True, "INTERNET"),
        ])
    client = _Client(before, refreshed=after)
    keep = ("InternetGatewayDevice.WANDevice.1.WANConnectionDevice.1"
            ".WANPPPConnection.1")
    res = await tr069._disable_other_wan(
        client, "dev1", "ppp", keep_path=keep)
    assert client.refresh_calls == ["InternetGatewayDevice.WANDevice"]
    assert not res["failed"]
    sent = _sent_paths(client)
    # IP internet lama (WANIPConnection.2) dinonaktifkan,
    # manajemen (WANIPConnection.1) tidak disentuh.
    assert any(p.endswith("WANIPConnection.2.Enable") for p in sent)
    assert not any("WANIPConnection.1." in p for p in sent)


@pytest.mark.asyncio
async def test_disable_other_wan_masih_belum_diketahui_dilewati():
    device = _device(
        ppp=[_conn("3_INTERNET_R_VID_15", True, "INTERNET")],
        ip=[_conn(enable=True, ExternalIPAddress="10.112.3.57")])
    client = _Client(device, refresh_queued=True)
    keep = ("InternetGatewayDevice.WANDevice.1.WANConnectionDevice.1"
            ".WANPPPConnection.1")
    res = await tr069._disable_other_wan(
        client, "dev1", "ppp", keep_path=keep)
    assert not res["failed"]
    assert _sent_paths(client) == []


@pytest.mark.asyncio
async def test_wan_instance_ip_belum_diketahui_buat_baru():
    device = _device(ip=[
        _conn(enable=True, ExternalIPAddress="10.112.3.57")])
    client = _Client(device, refresh_queued=True)
    path, created = await tr069._wan_instance(client, "dev1", "ip")
    assert created is True
    assert client.add_calls
    assert path.endswith("WANIPConnection.2")
