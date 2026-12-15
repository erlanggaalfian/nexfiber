"""Putaran 35 (rotasi C job/worker + D integrasi device).

Yang dikunci di sini:
- derive mode WAN TR-069 memilih koneksi manajemen or nonaktif
  (Management IP bocor ke wan_ip_address, ganti mode tampak batal);
- keadaan DB Mode ONU/Setup WAN ditulis for task ACS yang baru
  terantre (202), NAT dipaksa True walau is not diminta;
- addObject koneksi WAN terantre melempar galat yang diulang worker
  sehingga inform berikutnya membuat koneksi yatim ganda;
- add PortMapping is not idempoten terhadap retry job;
- job ACS berjalan after profil TR-069 dilepas;
- helper VPN tanpa batas waktu dan kegagalan sinkron tanpa log;
- pertahanan worker base PPP/IP dan jalur generik belum setara
  voice; akuntansi VLAN PPP menuntut dua parameter alternatif
  sama-sama sukses; _cast int menerima float pecahan dan bool.
"""

import pytest

from app.core.exceptions import ValidationAppError
from app.services import genieacs_service as acs
from app.services import tr069_service as tr069

_PPP_BASE = ("InternetGatewayDevice.WANDevice.1.WANConnectionDevice.2"
             ".WANPPPConnection.1")
_IP_BASE = ("InternetGatewayDevice.WANDevice.1.WANConnectionDevice.1"
            ".WANIPConnection.1")


def _val(v):
    return {"_value": v}


def _wan_conn(name, enable, status="Connected", **extra):
    node = {"Name": _val(name), "Enable": _val(enable),
            "ConnectionStatus": _val(status)}
    node.update({k: _val(v) for k, v in extra.items()})
    return node


def _device(ppp=None, ip=None):
    wcd = {}
    if ppp:
        wcd["1"] = {"WANPPPConnection": {str(i + 1): n for i, n in enumerate(ppp)}}
    if ip:
        wcd[str(len(wcd) + 1)] = {
            "WANIPConnection": {str(i + 1): n for i, n in enumerate(ip)}}
    return {"InternetGatewayDevice": {"WANDevice": {"1": {
        "WANConnectionDevice": wcd}}}}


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


# ------------------------------------------------- derive memilih WAN

@pytest.mark.asyncio
async def test_derive_melewati_koneksi_ip_manajemen(monkeypatch):
    device = _device(ip=[
        _wan_conn("TR069", True, ExternalIPAddress="10.111.199.172",
                  AddressingType="DHCP", ConnectionType="IP_Routed",
                  X_HW_VLAN=100),
        _wan_conn("INTERNET", True, ExternalIPAddress="172.29.97.35",
                  AddressingType="DHCP", ConnectionType="IP_Routed",
                  X_HW_VLAN=200),
    ])

    class C:
        async def get_device(self, _id):
            return device

    async def resolve(_db, _onu, **_kw):  # putaran 38: terima release_db_before_http
        return C(), "dev1", device

    monkeypatch.setattr(tr069, "_resolve_device_raw", resolve)
    derived = await tr069.derive_wan_modes(_FakeDb(), _FakeOnu())
    assert derived["wan_ip_address"] == "172.29.97.35"
    assert derived["wan_vlan"] == 200


@pytest.mark.asyncio
async def test_derive_hanya_manajemen_menjawab_none(monkeypatch):
    # Semantik diperbarui 2026-12-05: koneksi manajemen saja tidak
    # menghasilkan mode WAN (wan_mode tidak terbaca), tetapi IP
    # manajemennya tetap diturunkan untuk baris Mgmt IP. Item 20
    # menambah penanda _internet_wan_absent: subtree WAN terbaca
    # tanpa koneksi internet aktif, supaya wan_ip PPPoE basi bisa
    # dikosongkan di titik simpan.
    device = _device(ip=[
        _wan_conn("MGMT", True, ExternalIPAddress="10.0.0.5",
                  AddressingType="DHCP", ConnectionType="IP_Routed")])

    class C:
        async def get_device(self, _id):
            return device

    async def resolve(_db, _onu, **_kw):  # putaran 38: terima release_db_before_http
        return C(), "dev1", device

    monkeypatch.setattr(tr069, "_resolve_device_raw", resolve)
    derived = await tr069.derive_wan_modes(_FakeDb(), _FakeOnu())
    # _fetched_at adalah cap kesegaran internal persist (214).
    assert derived.pop("_fetched_at") is not None
    assert derived == {"ip_address": "10.0.0.5", "mgmt_ip_mode": "dhcp",
                       "_internet_wan_absent": True}


@pytest.mark.asyncio
async def test_derive_melewati_ppp_nonaktif(monkeypatch):
    # PPP lama nonaktif + IP internet aktif: mode terbaca DHCP,
    # bukan PPPoE basi.
    device = _device(
        ppp=[_wan_conn("INTERNET", False, Username="lama",
                       ConnectionType="IP_Routed")],
        ip=[_wan_conn("INTERNET", True, ExternalIPAddress="172.29.97.35",
                      AddressingType="DHCP", ConnectionType="IP_Routed")])

    class C:
        async def get_device(self, _id):
            return device

    async def resolve(_db, _onu, **_kw):  # putaran 38: terima release_db_before_http
        return C(), "dev1", device

    monkeypatch.setattr(tr069, "_resolve_device_raw", resolve)
    derived = await tr069.derive_wan_modes(_FakeDb(), _FakeOnu())
    assert derived["wan_mode"] == "dhcp"
    assert derived["pppoe_username"] is None


# --------------------------------------- wan_mode: antre, NAT, ganti mode

class _WanClient:
    """Fake client ACS: pohon dua koneksi, catat set_params."""

    def __init__(self, device, queued=False):
        self.device = device
        self.queued = queued
        self.calls = []
        self.add_calls = 0

    async def get_device(self, _id):
        return self.device

    async def set_params(self, _id, params):
        self.calls.append(params)
        return self.queued

    async def add_object(self, _id, _path):
        self.add_calls += 1
        return True


@pytest.mark.asyncio
async def test_wan_mode_terantre_tidak_menulis_db():
    device = _device(ppp=[_wan_conn("INTERNET", True,
                                     ConnectionType="IP_Routed")])
    client = _WanClient(device, queued=True)
    onu = _FakeOnu()
    res = await tr069._run_wan_mode(_FakeDb(), onu, client, "dev1", {
        "onu_mode": "routing", "wan_mode": "pppoe",
        "pppoe_username": "user1", "pppoe_password": "rahasia",
        "wan_vlan": 200})
    assert res["queued"]
    assert onu.wan_mode is None
    assert onu.pppoe_username is None


@pytest.mark.asyncio
async def test_wan_mode_tanpa_nat_tidak_memaksa_nat():
    device = _device(ppp=[_wan_conn("INTERNET", True,
                                     ConnectionType="IP_Routed")])
    client = _WanClient(device)
    onu = _FakeOnu()
    await tr069._run_wan_mode(_FakeDb(), onu, client, "dev1", {
        "onu_mode": "routing", "wan_mode": "pppoe",
        "pppoe_username": "user1", "pppoe_password": "rahasia"})
    sent_paths = [p for call in client.calls for p in call]
    assert not any(p.endswith(".NATEnabled") for p in sent_paths)
    assert onu.wan_mode == "pppoe"


@pytest.mark.asyncio
async def test_ganti_pppoe_ke_dhcp_menonaktifkan_ppp():
    device = _device(
        ppp=[_wan_conn("INTERNET", True, ConnectionType="IP_Routed")],
        ip=[_wan_conn("INTERNET", True, ConnectionType="IP_Routed")])
    client = _WanClient(device)
    onu = _FakeOnu()
    onu.pppoe_username = "lama"
    onu.pppoe_password_enc = "enc"
    res = await tr069._run_wan_mode(_FakeDb(), onu, client, "dev1", {
        "onu_mode": "routing", "wan_mode": "dhcp"})
    assert not res["failed"]
    disable_calls = [c for c in client.calls
                     if any(p.endswith("WANPPPConnection.1.Enable")
                            and v[0] is False for p, v in c.items())]
    assert disable_calls, "koneksi PPP lama must be dinonaktifkan"
    assert onu.wan_mode == "dhcp"
    assert onu.pppoe_username is None
    assert onu.pppoe_password_enc is None


@pytest.mark.asyncio
async def test_addobject_wan_terantre_sukses_tanpa_retry():
    # Putaran 74: addObject terantre bukan penyelesaian (field
    # mode tidak pernah terkirim sesudah inform), jadi hasilnya
    # failed_transient supaya job di-retry dan mengisi koneksi
    # baru itu; addObject tetap hanya sekali per percobaan.
    device = _device(ip=[_wan_conn("TR069", True,
                                    ConnectionType="IP_Routed")])
    client = _WanClient(device)
    onu = _FakeOnu()
    res = await tr069._run_wan_mode(_FakeDb(), onu, client, "dev1", {
        "onu_mode": "routing", "wan_mode": "pppoe",
        "pppoe_username": "user1", "pppoe_password": "rahasia"})
    assert res["failed_transient"] == ["WAN connection creation"]
    assert not res["queued"]
    assert client.add_calls == 1
    assert onu.wan_mode is None


@pytest.mark.asyncio
async def test_bridging_tidak_menyentuh_ppp_manajemen():
    device = _device(ppp=[
        _wan_conn("TR069", True, ConnectionType="IP_Routed"),
        _wan_conn("INTERNET", True, ConnectionType="IP_Routed")])
    client = _WanClient(device)
    onu = _FakeOnu()
    await tr069._run_wan_mode(_FakeDb(), onu, client, "dev1", {
        "onu_mode": "bridging", "wan_mode": "bridging"})
    sent_paths = [p for call in client.calls for p in call]
    assert any("WANPPPConnection.2.ConnectionType" in p for p in sent_paths)
    assert not any("WANPPPConnection.1." in p for p in sent_paths)


# --------------------------------------------- job ACS sesudah lepas profil

@pytest.mark.asyncio
async def test_run_acs_action_menolak_sesudah_profil_dilepas(monkeypatch):
    onu = _FakeOnu()
    onu.config_method = "omci"
    onu.deleted_at = None

    class Db:
        async def get(self, _model, _id):
            return onu

    class Job:
        onu_id = 7
        job_type = "tr069_set_params"
        payload = {}

    async def resolve(_db, _onu, **_kw):  # putaran 38: terima release_db_before_http
        return object(), "dev1"

    monkeypatch.setattr(tr069, "_resolve_device", resolve)
    with pytest.raises(ValidationAppError):
        await tr069.run_acs_action(Db(), Job())


# ------------------------------------------------- pertahanan worker ACS

@pytest.mark.asyncio
async def test_base_ppp_managementserver_ditolak_worker():
    with pytest.raises(acs.AcsError):
        await acs.edit_ppp_params(
            object(), "dev1", {"enable": True},
            "InternetGatewayDevice.ManagementServer")


@pytest.mark.asyncio
async def test_base_ip_bebas_ditolak_worker():
    with pytest.raises(acs.AcsError):
        await acs.edit_ip_params(
            object(), "dev1", {"enable": True},
            "InternetGatewayDevice.LANDevice.1")


@pytest.mark.asyncio
async def test_generic_managementserver_ditolak_worker():
    class C:
        async def set_params(self, _id, params):
            raise AssertionError("tidak boleh terkirim")

    with pytest.raises(acs.AcsError):
        await acs.edit_generic_params(C(), "dev1", [{
            "path": "InternetGatewayDevice.ManagementServer.Enable",
            "value": True, "type": "xsd:boolean"}])


@pytest.mark.asyncio
async def test_vlan_ppp_salah_satu_parameter_cukup():
    class C:
        async def set_params(self, _id, params):
            if any(p.endswith(".X_HW_VLAN") for p in params):
                raise acs.AcsError("fault")
            return False

    res = await acs.edit_ppp_params(C(), "dev1", {"vlan": 200}, _PPP_BASE)
    assert "vlan" in res["sent"]
    assert "vlan" not in res["failed"]


def test_cast_int_menolak_bool_dan_float_pecahan():
    with pytest.raises(ValueError):
        acs._cast(True, "int")
    with pytest.raises(ValueError):
        acs._cast(6.9, "int")
    assert acs._cast(6.0, "int") == 6
    assert acs._cast("7", "int") == 7


# --------------------------------------------- port mapping idempoten

@pytest.mark.asyncio
async def test_port_mapping_memakai_ulang_instance_kosong():
    pm = {"Enable": _val(False), "ExternalPort": _val(0),
          "InternalClient": _val(""), "InternalPort": _val(0),
          "PortMappingProtocol": _val("")}
    ppp_node = _wan_conn("INTERNET", True, ConnectionType="IP_Routed")
    ppp_node["PortMapping"] = {"1": pm}
    device = _device(ppp=[ppp_node])

    class C:
        async def get_device(self, _id):
            return device

        async def add_object(self, _id, _path):
            raise AssertionError("addObject is not boleh dipanggil lagi")

        async def refresh(self, _id, _path, timeout=15.0):
            return False

        async def set_params(self, _id, params):
            return False

    res = await acs.add_port_mapping(C(), "dev1", _PPP_BASE.replace(
        "WANConnectionDevice.2", "WANConnectionDevice.1"), {
        "external_port": 8080, "internal_client": "192.168.1.10",
        "internal_port": 80, "protocol": "TCP", "enabled": True})
    assert not res["failed"]


# ------------------------------------------------- helper VPN berbatas

@pytest.mark.asyncio
async def test_run_vpn_timeout_membunuh_proses():
    from app.core.exceptions import DriverError
    from app.services import vpn_service as vpn

    with pytest.raises(DriverError):
        await vpn._run(["sleep", "5"], timeout=0.2)
