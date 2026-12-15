"""Pengerasan kelas kendala ONU 7266 (2026-12-14).

WAN manajemen TR-069 ikut dinonaktifkan karena klasifikasinya
belum terbaca di ACS sesudah replace. Perbaikan pertama
(5714b5f2) menutup _disable_other_wan; berkas ini mengunci
lima lubang sisanya: pemilihan sesudah addObject, bukti VLAN,
derive, tulis langsung panel/generik/port-forward, dan
classification pada ringkasan device untuk panel.
"""

from types import SimpleNamespace

import pytest

from app.core.exceptions import ValidationAppError
from app.schemas.tr069 import Tr069IpOut
from app.services import genieacs_service as acs
from app.services import tr069_service as tr069


def _val(v):
    return {"_value": v}


def _conn(name=None, enable=True, service=None, **extra):
    node = {"Enable": _val(enable),
            "ConnectionStatus": _val("Connected")}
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


_MGMT_UNKNOWN = lambda: _conn(  # noqa: E731
    enable=True, ExternalIPAddress="10.112.3.57", X_HW_VLAN=100)


class _Client:
    def __init__(self, device, after_add=None, refresh_queued=True):
        self.device = device
        self.after_add = after_add
        self.refresh_queued = refresh_queued
        self.calls = []
        self.add_calls = []
        self.get_calls = 0

    async def get_device(self, _id):
        self.get_calls += 1
        return self.device

    async def refresh(self, _id, _path):
        return self.refresh_queued

    async def set_params(self, _id, params, timeout=None):
        self.calls.append(params)
        return False

    async def add_object(self, _id, path):
        self.add_calls.append(path)
        if self.after_add is not None:
            self.device = self.after_add
        return False

    async def pending_tasks(self, _id):
        return []


def _onu():
    return SimpleNamespace(wan_vlan=15, service_vlan_ids=None,
                           olt_id=1)


# --- 1. Pemilihan sesudah addObject -------------------------------------

@pytest.mark.asyncio
async def test_add_object_pohon_belum_update_tidak_menimpa_unknown():
    # addObject terkirim tetapi pohon ACS belum memuat instance
    # baru; yang terbaca hanya WAN manajemen unknown ber-IP.
    client = _Client(_device(ip=[_MGMT_UNKNOWN()]))
    with pytest.raises(acs.AcsError) as exc:
        await tr069._wan_instance(client, "dev1", "ip", 100, 15)
    assert exc.value.transient is True
    assert client.add_calls
    assert client.calls == []


@pytest.mark.asyncio
async def test_add_object_instance_baru_kosong_dipilih():
    after = _device(ip=[
        _MGMT_UNKNOWN(),
        _conn(enable=False, ConnectionStatus="Disconnected"),
    ])
    client = _Client(_device(ip=[_MGMT_UNKNOWN()]), after_add=after)
    path, created = await tr069._wan_instance(
        client, "dev1", "ip", 100, 15)
    assert created is True
    assert path.endswith("WANIPConnection.2")


@pytest.mark.asyncio
async def test_instance_kosong_sisa_add_object_dipakai_ulang():
    device = _device(ip=[
        _MGMT_UNKNOWN(),
        _conn(enable=False, ConnectionStatus="Disconnected"),
    ])
    client = _Client(device)
    path, created = await tr069._wan_instance(
        client, "dev1", "ip", 100, 15)
    assert created is True
    assert path.endswith("WANIPConnection.2")
    assert client.add_calls == []


@pytest.mark.asyncio
async def test_await_menerima_instance_baru_kosong(monkeypatch):
    monkeypatch.setattr(tr069, "WAN_CREATE_WAIT_S", 1.0)
    monkeypatch.setattr(tr069, "WAN_CREATE_POLL_S", 0.01)
    device = _device(ip=[
        _MGMT_UNKNOWN(),
        _conn(enable=False, ConnectionStatus="Disconnected"),
    ])
    client = _Client(device)
    before = {device["InternetGatewayDevice"]["WANDevice"]["1"]
              ["WANConnectionDevice"]["1"]["WANIPConnection"]
              and "InternetGatewayDevice.WANDevice.1."
              "WANConnectionDevice.1.WANIPConnection.1"}
    path = await tr069._await_wan_instance(
        client, "dev1", "ip", before, 100, 15)
    assert path.endswith("WANIPConnection.2")


# --- 2. Bukti VLAN -------------------------------------------------------

def test_klasifikasi_bukti_vlan():
    assert acs.wan_classification(None, None, 100, 100, 15) \
        == "non_internet"
    assert acs.wan_classification(None, None, 15, 100, 15) \
        == "internet"
    # VLAN sama untuk manajemen dan internet bukan pembeda.
    assert acs.wan_classification(None, None, 100, 100, 100) \
        == "unknown"
    # Service list dan nama menang atas VLAN.
    assert acs.wan_classification(None, "TR069", 15, 100, 15) \
        == "non_internet"
    assert acs.wan_classification("2_INTERNET_R_VID_15", None,
                                  100, 100, 15) == "internet"
    assert acs.wan_classification(None, None, None, 100, 15) \
        == "unknown"


@pytest.mark.asyncio
async def test_disable_other_wan_bukti_vlan():
    device = _device(
        ppp=[_conn("3_INTERNET_R_VID_15", True, "INTERNET")],
        ip=[
            _conn(enable=True, ExternalIPAddress="10.112.3.57",
                  X_HW_VLAN=100),
            _conn(enable=True, ExternalIPAddress="172.29.1.2",
                  X_HW_VLAN=15),
        ])
    client = _Client(device)
    keep = ("InternetGatewayDevice.WANDevice.1.WANConnectionDevice.1"
            ".WANPPPConnection.1")
    res = await tr069._disable_other_wan(
        client, "dev1", "ppp", keep_path=keep,
        mgmt_vlan=100, internet_vlan=15)
    assert not res["failed"]
    sent = [p for call in client.calls for p in call]
    assert any(p.endswith("WANIPConnection.2.Enable") for p in sent)
    assert not any("WANIPConnection.1." in p for p in sent)


# --- 3. Derive -----------------------------------------------------------

def test_derive_hanya_unknown_tidak_mengadopsi():
    derived = tr069._derive_from_device(
        _device(ip=[_MGMT_UNKNOWN()]), internet_vlan=15)
    assert derived is None or "wan_mode" not in derived
    assert derived is None or "_internet_wan_absent" not in derived


def test_derive_vlan_internet_terbukti():
    device = _device(ip=[_conn(
        enable=True, ExternalIPAddress="172.29.1.2", X_HW_VLAN=15,
        ConnectionType="IP_Routed", AddressingType="DHCP")])
    derived = tr069._derive_from_device(
        device, mgmt_vlan=100, internet_vlan=15)
    assert derived["wan_mode"] == "dhcp"
    assert derived["wan_ip_address"] == "172.29.1.2"
    assert derived["wan_vlan"] == 15


def test_derive_vlan_manajemen_dari_pohon():
    device = _device(ip=[
        _conn("OLT_C_TR069_DHCP_WAN", True, "TR069",
              ExternalIPAddress="10.112.3.57", X_HW_VLAN=100,
              ConnectionType="IP_Routed", AddressingType="DHCP"),
        _conn(enable=True, ExternalIPAddress="10.112.3.58",
              X_HW_VLAN=100, ConnectionType="IP_Routed",
              AddressingType="DHCP"),
    ])
    derived = tr069._derive_from_device(device, internet_vlan=15)
    assert "wan_mode" not in derived


# --- 4. Tulis langsung ---------------------------------------------------

@pytest.mark.asyncio
async def test_require_base_tolak_manajemen_dan_unknown():
    mgmt = _device(ip=[_conn(
        "OLT_C_TR069_DHCP_WAN", True, "TR069",
        ExternalIPAddress="10.112.3.57", X_HW_VLAN=100)])
    base = ("InternetGatewayDevice.WANDevice.1.WANConnectionDevice.1"
            ".WANIPConnection.1")
    with pytest.raises(ValidationAppError, match="non-internet"):
        await tr069._require_internet_wan_base(
            None, _onu(), _Client(mgmt), "dev1", base)
    unknown = _device(ip=[_conn(
        enable=True, ExternalIPAddress="10.112.3.57")])
    with pytest.raises(ValidationAppError, match="not been classified"):
        await tr069._require_internet_wan_base(
            None, _onu(), _Client(unknown), "dev1", base)


@pytest.mark.asyncio
async def test_require_base_internet_lolos():
    device = _device(ip=[_conn(
        "INTERNET", True, "INTERNET",
        ExternalIPAddress="172.29.1.2", X_HW_VLAN=15)])
    base = ("InternetGatewayDevice.WANDevice.1.WANConnectionDevice.1"
            ".WANIPConnection.1")
    await tr069._require_internet_wan_base(
        None, _onu(), _Client(device), "dev1", base)


@pytest.mark.asyncio
async def test_generic_berbahaya_pada_manajemen_ditolak():
    device = _device(ip=[_conn(
        "OLT_C_TR069_DHCP_WAN", True, "TR069",
        ExternalIPAddress="10.112.3.57", X_HW_VLAN=100)])
    base = ("InternetGatewayDevice.WANDevice.1.WANConnectionDevice.1"
            ".WANIPConnection.1")
    for field in ("Enable", "X_HW_VLAN", "VLANID", "VLANEnable",
                  "X_HW_SERVICELIST", "ConnectionType",
                  "AddressingType"):
        with pytest.raises(ValidationAppError):
            await tr069._require_generic_wan_safe(
                None, _onu(), _Client(device), "dev1",
                [{"path": f"{base}.{field}", "value": False,
                  "type": "xsd:boolean"}])
    # Field aman dan subtree lain tidak dinilai.
    client = _Client(device)
    await tr069._require_generic_wan_safe(
        None, _onu(), client, "dev1",
        [{"path": f"{base}.NATEnabled", "value": True,
          "type": "xsd:boolean"},
         {"path": "InternetGatewayDevice.LANDevice.1."
                  "LANHostConfigManagement.DHCPServerEnable",
          "value": True, "type": "xsd:boolean"}])
    assert client.get_calls == 0


# --- 5. Ringkasan device untuk panel ------------------------------------

def test_ringkasan_classification_dan_skema():
    device = _device(ip=[
        _conn("OLT_C_TR069_DHCP_WAN", False, "TR069",
              ExternalIPAddress="10.112.3.57", X_HW_VLAN=100),
        _conn(enable=True, ExternalIPAddress="10.112.3.58"),
        _conn("INTERNET", True, "INTERNET", X_HW_VLAN=15),
    ])
    entries = acs.wan_entries(device)["ip"]
    assert [e["classification"] for e in entries] == [
        "non_internet", "unknown", "internet"]
    out = Tr069IpOut.model_validate(entries[0])
    assert out.classification == "non_internet"
    assert out.enable is False
    assert Tr069IpOut.model_validate(
        {"classification": "asing"}).classification == "unknown"


# --- 6. Gabungan IP CLI dan ACS -----------------------------------------

def _onu_ip(ip=None, wan=None):
    return SimpleNamespace(
        onu_mode=None, wan_mode=None, pppoe_username=None,
        pppoe_password_enc=None, wan_ip_address=wan, wan_vlan=15,
        ip_address=ip, mgmt_ip_mode="dhcp", wan_subnet_mask=None,
        wan_gateway=None, wan_dns=None, wan_dns_secondary=None,
        mgmt_subnet_mask=None, mgmt_gateway=None)


def test_acs_mgmt_nonaktif_ip_terakhir_tetap_tampil():
    device = _device(ip=[_conn(
        "OLT_C_TR069_DHCP_WAN", False, "TR069",
        ExternalIPAddress="10.112.3.57", X_HW_VLAN=100,
        ConnectionType="IP_Routed", AddressingType="DHCP")])
    derived = tr069._derive_from_device(device, internet_vlan=15)
    assert derived["ip_address"] == "10.112.3.57"
    assert derived["_mgmt_ip_stale"] is True
    onu = _onu_ip()
    tr069.apply_derived_wan(onu, derived)
    assert onu.ip_address == "10.112.3.57"


def test_cli_tahu_acs_kosong_ip_tidak_dikosongkan():
    # CLI refresh-ip sudah menulis ip_address/wan_ip_address;
    # derive ACS kosong/absen tidak menghapusnya.
    onu = _onu_ip(ip="10.112.3.57", wan="172.29.100.240")
    tr069.apply_derived_wan(onu, {
        "_mgmt_ip_proven_absent": True,
        "_internet_wan_absent": True, "wan_mode": "pppoe"})
    assert onu.ip_address == "10.112.3.57"
    assert onu.wan_ip_address == "172.29.100.240"


def test_acs_tahu_wan_cli_kosong_tampil():
    device = _device(ppp=[_conn(
        "3_INTERNET_R_VID_15", True, "INTERNET",
        ExternalIPAddress="172.29.100.240", X_HW_VLAN=15,
        ConnectionType="IP_Routed", Username="pelanggan")])
    derived = tr069._derive_from_device(device, internet_vlan=15)
    onu = _onu_ip()
    tr069.apply_derived_wan(onu, derived)
    assert onu.wan_ip_address == "172.29.100.240"


def test_wan_terputus_ip_terakhir_basi_tidak_kosong():
    device = _device(ppp=[_conn(
        "3_INTERNET_R_VID_15", True, "INTERNET",
        ExternalIPAddress="172.29.100.240", X_HW_VLAN=15,
        ConnectionType="IP_Routed", Username="pelanggan",
        ConnectionStatus="Disconnected")])
    derived = tr069._derive_from_device(device, internet_vlan=15)
    assert derived["wan_ip_address"] == "172.29.100.240"
    assert derived["_wan_ip_stale"] is True


# --- 7. PPPoE service list OTHER (pemulihan ONU 7266) -------------------

def _other_ppp():
    return _conn("3_OTHER_R_VID_15", True, "OTHER",
                 ExternalIPAddress="172.29.100.240", X_HW_VLAN=15,
                 ConnectionType="IP_Routed", Username="pelanggan")


def test_other_pppoe_derive_terbaca_internet():
    device = _device(
        ppp=[_other_ppp()],
        ip=[_conn("OLT_C_TR069_DHCP_WAN", True, "TR069",
                  ExternalIPAddress="10.112.3.57", X_HW_VLAN=100,
                  ConnectionType="IP_Routed", AddressingType="DHCP")])
    derived = tr069._derive_from_device(device, internet_vlan=15)
    assert derived["wan_mode"] == "pppoe"
    assert derived["wan_ip_address"] == "172.29.100.240"
    assert derived["wan_vlan"] == 15
    assert derived["ip_address"] == "10.112.3.57"
    entries = acs.wan_entries(device)
    assert entries["ppp"][0]["classification"] == "internet"
    assert entries["ip"][0]["classification"] == "non_internet"


@pytest.mark.asyncio
async def test_other_pppoe_wan_instance_dipakai_ulang():
    client = _Client(_device(ppp=[_other_ppp()]))
    path, created = await tr069._wan_instance(
        client, "dev1", "ppp", 100, 15)
    assert created is False
    assert path.endswith("WANPPPConnection.1")
    assert client.add_calls == []


@pytest.mark.asyncio
async def test_other_pppoe_disable_other_tidak_menyentuh_mgmt():
    device = _device(
        ppp=[_other_ppp()],
        ip=[_conn("OLT_C_TR069_DHCP_WAN", True, "TR069",
                  ExternalIPAddress="10.112.3.57", X_HW_VLAN=100)])
    client = _Client(device)
    await tr069._disable_other_wan(
        client, "dev1", "ip", mgmt_vlan=100, internet_vlan=15)
    # PPPoE OTHER terbukti internet ikut dinonaktifkan saat mode
    # IP dipilih, WAN manajemen TR069 tidak pernah disentuh.
    sent = [p for params in client.calls for p in params]
    assert any("WANPPPConnection.1.Enable" in p for p in sent)
    assert not any("WANIPConnection" in p for p in sent)
