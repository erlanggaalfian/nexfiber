"""Putaran 405, item 23 antrean test ONU.

Resync/onu-mode PPPoE gagal terminal "WAN connection creation"
saat satu-satunya WANIPConnection adalah WAN internet statis
bernama 1_TR069_R_VID_68 dan addObject WANPPPConnection hanya
terantre di ACS: backoff worker membakar attempts sebelum
inform berkala mengeksekusi task, ip_address Detail menyajikan
IP WAN statis sebagai IP manajemen, dan pesan galat menjanjikan
retry padahal attempts habis.
"""
import pytest

from app.services import tr069_service as tr069


def _v(value):
    return {"_value": value}


def _device_static_tr069_name():
    return {
        "_id": "000AC2-HG6045F3-TESTSERIAL01",
        "InternetGatewayDevice": {
            "ManagementServer": {
                "ConnectionRequestURL": _v("http://10.0.0.148:30005/0"),
            },
            "WANDevice": {"1": {"WANConnectionDevice": {"1": {
                "WANIPConnection": {"1": {
                    "Name": _v("1_TR069_R_VID_68"),
                    "Enable": _v(True),
                    "ConnectionStatus": _v("Connected"),
                    "ConnectionType": _v("IP_Routed"),
                    "AddressingType": _v("Static"),
                    "ExternalIPAddress": _v("192.0.2.2"),
                    "SubnetMask": _v("255.255.255.248"),
                    "DefaultGateway": _v("192.0.2.1"),
                    "DNSServers": _v("8.8.8.8"),
                    "VLANID": _v(68),
                }},
            }}}},
        },
    }


def test_ip_manajemen_dari_connection_request_bukan_wan_statis_bernama_tr069():
    derived = tr069._derive_from_device(_device_static_tr069_name())
    # Koneksi bernama TR069 bukan kandidat WAN internet derive;
    # yang dikunci di sini label ip_address-nya.
    assert derived.get("wan_ip_address") != "192.0.2.2"
    assert derived["ip_address"] == "10.0.0.148"
    # Mode/trio koneksi WAN statis tidak boleh jadi mode/trio
    # manajemen.
    assert derived.get("mgmt_ip_mode") != "static"
    assert not derived.get("_mgmt_trio_proven")


def test_kandidat_manajemen_cocok_connection_request_tetap_dipakai():
    device = _device_static_tr069_name()
    conn = device["InternetGatewayDevice"]["WANDevice"]["1"][
        "WANConnectionDevice"]["1"]["WANIPConnection"]["1"]
    conn["Name"] = _v("1_TR069_R_VID_100")
    conn["AddressingType"] = _v("DHCP")
    conn["ExternalIPAddress"] = _v("10.0.0.148")
    conn["VLANID"] = _v(100)
    derived = tr069._derive_from_device(device)
    assert derived["ip_address"] == "10.0.0.148"
    assert derived["mgmt_ip_mode"] == "dhcp"


class _FakeDb:
    async def commit(self):
        pass


class _FakeOnu:
    id = 7
    olt_id = 3
    config_method = "tr069"
    onu_mode = None
    wan_mode = None
    wan_vlan = None
    wan_ip_address = None
    pppoe_username = None
    pppoe_password_enc = None
    wan_subnet_mask = None
    wan_gateway = None
    wan_dns = None
    wan_dns_secondary = None


def _wan_conn(name, enable, **extra):
    node = {"Name": _v(name), "Enable": _v(enable),
            "ConnectionStatus": _v("Connected")}
    node.update({k: _v(v) for k, v in extra.items()})
    return node


class _QueuedThenInformClient:
    """addObject terantre; instance PPP muncul sesudah inform
    berkala beberapa poll kemudian."""

    def __init__(self):
        self.add_calls = 0
        self.calls = []
        self.reads = 0

    async def pending_tasks(self, _id):
        return [{"name": "addObject", "device": _id}]

    async def get_device(self, _id, projection=None):
        self.reads += 1
        wcd = {"1": {"WANIPConnection": {
            "1": _wan_conn("1_TR069_R_VID_68", True,
                           ConnectionType="IP_Routed",
                           AddressingType="Static",
                           ExternalIPAddress="192.0.2.2")}}}
        if self.reads >= 4:
            wcd["1"]["WANPPPConnection"] = {
                "1": _wan_conn("2_INTERNET_R_VID_68", False,
                               ConnectionType="IP_Routed")}
        return {"InternetGatewayDevice": {"WANDevice": {"1": {
            "WANConnectionDevice": wcd}}}}

    async def add_object_once(self, _id, _path):
        self.add_calls += 1
        return "queued"

    async def set_params(self, _id, params):
        self.calls.append(params)
        return False


@pytest.mark.asyncio
async def test_add_object_terantre_ditunggu_dalam_job_yang_sama(monkeypatch):
    monkeypatch.setattr(tr069, "WAN_CREATE_WAIT_S", 5.0)
    monkeypatch.setattr(tr069, "WAN_CREATE_POLL_S", 0.01)
    client = _QueuedThenInformClient()
    onu = _FakeOnu()
    fields = {"onu_mode": "routing", "wan_mode": "pppoe",
              "pppoe_username": "user1", "pppoe_password": "rahasia",
              "wan_vlan": 68}
    res = await tr069._run_wan_mode(_FakeDb(), onu, client, "dev1", fields)
    assert not res["failed_transient"]
    assert res["sent"]
    assert client.add_calls == 1
    assert onu.wan_mode == "pppoe"
    assert onu.pppoe_username == "user1"


@pytest.mark.asyncio
async def test_add_object_tidak_muncul_tetap_gagal_sesaat(monkeypatch):
    monkeypatch.setattr(tr069, "WAN_CREATE_WAIT_S", 0.05)
    monkeypatch.setattr(tr069, "WAN_CREATE_POLL_S", 0.01)
    client = _QueuedThenInformClient()
    client.reads = -100  # instance tidak pernah muncul
    onu = _FakeOnu()
    fields = {"onu_mode": "routing", "wan_mode": "pppoe",
              "pppoe_username": "user1", "pppoe_password": "rahasia"}
    res = await tr069._run_wan_mode(_FakeDb(), onu, client, "dev1", fields)
    assert res["failed_transient"] == ["WAN connection creation"]
    assert onu.wan_mode is None
