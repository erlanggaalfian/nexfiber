"""Putaran 110 area C/D: task GenieACS fault is not menyamar terantre,
task 200 yang masih terantre is not menyamar terkirim, deleteObject
9005 idempoten, dan mutasi record rantai onboarding terserialkan
kunci advisory per OLT dengan urutan OLT -> rantai.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from app.services import genieacs_service as acs
from app.services import olt_onboarding


def _client(handler) -> acs.GenieAcsClient:
    return acs.GenieAcsClient(
        "http://127.0.0.1:7559", transport=httpx.MockTransport(handler))


def _task_handler(*, post_status=202, faults=(), tasks=()):
    def handler(request):
        path = request.url.path
        if request.method == "GET" and path.startswith("/faults"):
            return httpx.Response(200, json=list(faults))
        if request.method == "GET" and path.startswith("/tasks"):
            return httpx.Response(200, json=list(tasks))
        if request.method == "GET":
            return httpx.Response(200, json=[])
        return httpx.Response(post_status, json={
            "_id": "t1", "name": "setParameterValues", "device": "dev1"})

    return handler


# --- D110-1: task fault (202 "Task faulted") bukan terantre ------------------

@pytest.mark.asyncio
async def test_task_fault_9007_deterministik_bukan_terantre():
    handler = _task_handler(faults=[{
        "_id": "dev1:task_t1", "code": "9007",
        "message": "Invalid parameter value"}])
    with pytest.raises(acs.AcsError) as excinfo:
        await _client(handler).set_params(
            "dev1", {"InternetGatewayDevice.X": ("v", "xsd:string")})
    assert excinfo.value.transient is False
    assert excinfo.value.fault_code == "9007"
    assert "9007" in str(excinfo.value)


@pytest.mark.asyncio
async def test_task_fault_9002_sesaat():
    handler = _task_handler(faults=[{
        "_id": "dev1:task_t1", "code": "9002",
        "message": "Internal error"}])
    with pytest.raises(acs.AcsError) as excinfo:
        await _client(handler).set_params(
            "dev1", {"InternetGatewayDevice.X": ("v", "xsd:string")})
    assert excinfo.value.transient is True
    assert excinfo.value.fault_code == "9002"


@pytest.mark.asyncio
async def test_task_202_tanpa_fault_tetap_terantre():
    handler = _task_handler(faults=[], tasks=[{"_id": "t1", "device": "dev1",
                  "name": "setParameterValues",
                  "parameterValues": [["InternetGatewayDevice.Y",
                                       "lain", "xsd:string"]]}])
    assert await _client(handler).set_params(
        "dev1", {"InternetGatewayDevice.X": ("v", "xsd:string")}) is True


@pytest.mark.asyncio
async def test_task_fault_field_masuk_failed_bukan_queued():
    handler = _task_handler(faults=[{
        "_id": "dev1:task_t1", "code": "9007",
        "message": "Invalid parameter value"}])
    res = await acs._send_per_field(
        _client(handler), "dev1", "InternetGatewayDevice.X",
        {"ssid": ("SSID", "xsd:string", "string")}, {"ssid": "baru"})
    assert res["failed"] == ["ssid"]
    assert res["queued"] == []
    assert res["sent"] == []


# --- D110-2: 200 tetapi task masih terantre bukan terkirim -------------------

@pytest.mark.asyncio
async def test_task_200_masih_terantre_dibaca_terantre():
    handler = _task_handler(
        post_status=200, faults=[], tasks=[{"_id": "t1", "device": "dev1",
                  "name": "setParameterValues",
                  "parameterValues": [["InternetGatewayDevice.Y",
                                       "lain", "xsd:string"]]}])
    assert await _client(handler).set_params(
        "dev1", {"InternetGatewayDevice.X": ("v", "xsd:string")}) is True


@pytest.mark.asyncio
async def test_task_200_task_hilang_dibaca_terkirim():
    handler = _task_handler(post_status=200, faults=[], tasks=[])
    assert await _client(handler).set_params(
        "dev1", {"InternetGatewayDevice.X": ("v", "xsd:string")}) is False


@pytest.mark.asyncio
async def test_pemeriksaan_fault_gagal_adalah_sesaat_bukan_sukses():
    def handler(request):
        if request.method == "GET" and request.url.path.startswith("/faults"):
            return httpx.Response(500, json={"error": "nbi down"})
        if request.method == "GET":
            return httpx.Response(200, json=[])
        return httpx.Response(202, json={
            "_id": "t1", "name": "setParameterValues", "device": "dev1"})

    with pytest.raises(acs.AcsError) as excinfo:
        await _client(handler).set_params(
            "dev1", {"InternetGatewayDevice.X": ("v", "xsd:string")})
    assert excinfo.value.transient is True


# --- D110-3: deleteObject 9005 = instance sudah tidak ada --------------------

@pytest.mark.asyncio
async def test_delete_object_9005_idempoten_sukses():
    # Putaran 269 D3: 9005 diverifikasi dari pohon segar;
    # fake menjawab refresh tereksekusi dan pohon tanpa
    # PortMapping.2 sehingga ketiadaan terbukti.
    import json as _json

    fault_checks = {"n": 0}

    def handler(request):
        if request.method == "GET" and request.url.path.startswith("/faults"):
            fault_checks["n"] += 1
            if fault_checks["n"] > 1:
                return httpx.Response(200, json=[])
            return httpx.Response(200, json=[{
                "_id": "dev1:task_t1", "code": "9005",
                "message": "Invalid parameter name"}])
        if request.method == "GET" and request.url.path.startswith("/devices"):
            return httpx.Response(200, json=[{
                "_id": "dev1",
                "InternetGatewayDevice": {"WANDevice": {"1": {
                    "WANConnectionDevice": {"1": {
                        "WANPPPConnection": {"1": {
                            "PortMapping": {}}}}}}}}}] )
        if request.method == "GET":
            return httpx.Response(200, json=[])
        body = _json.loads(request.content or b"{}")
        status = 200 if body.get("name") == "refreshObject" else 202
        return httpx.Response(status, json={
            "_id": "t1", "name": body.get("name", "deleteObject"),
            "device": "dev1"})

    queued = await _client(handler).delete_object(
        "dev1",
        "InternetGatewayDevice.WANDevice.1.WANConnectionDevice.1"
        ".WANPPPConnection.1.PortMapping.2")
    assert queued is False


@pytest.mark.asyncio
async def test_delete_object_fault_lain_tetap_gagal():
    def handler(request):
        if request.method == "GET" and request.url.path.startswith("/faults"):
            return httpx.Response(200, json=[{
                "_id": "dev1:task_t1", "code": "9002",
                "message": "Internal error"}])
        if request.method == "GET":
            return httpx.Response(200, json=[])
        return httpx.Response(202, json={
            "_id": "t1", "name": "deleteObject", "device": "dev1"})

    with pytest.raises(acs.AcsError) as excinfo:
        await _client(handler).delete_object(
            "dev1",
            "InternetGatewayDevice.WANDevice.1.WANConnectionDevice.1"
            ".WANPPPConnection.1.PortMapping.2")
    assert excinfo.value.fault_code == "9002"
    assert excinfo.value.transient is True


# --- C110-1: kunci rantai onboarding -----------------------------------------

class _PgDb:
    """Sesi Postgres palsu: mencatat SQL kunci advisory."""

    def __init__(self):
        self.bind = SimpleNamespace(
            dialect=SimpleNamespace(name="postgresql"))
        self.executed = []

    async def execute(self, stmt, params=None):
        self.executed.append((str(stmt), params))
        return SimpleNamespace()

    async def get(self, _model, _ident):
        return SimpleNamespace(deleted_at=None, is_active=True)


@pytest.mark.asyncio
async def test_kunci_rantai_memakai_advisory_xact_per_olt():
    db = _PgDb()
    await olt_onboarding._chain_xact_lock(db, 7)
    assert len(db.executed) == 1
    sql, params = db.executed[0]
    assert "pg_advisory_xact_lock" in sql
    assert params == {"key": "nexfiber:olt-sync-chain:7"}


@pytest.mark.asyncio
async def test_kunci_rantai_dilewati_sesi_non_postgres():
    db = SimpleNamespace(get=AsyncMock())
    await olt_onboarding._chain_xact_lock(db, 7)
    db.get.assert_not_called()


@pytest.mark.asyncio
async def test_advance_chain_mengunci_olt_dulu_lalu_rantai(monkeypatch):
    urutan = []

    async def fake_lock_olt(_db, _olt_id, **_kw):
        urutan.append("olt")
        return SimpleNamespace(deleted_at=None, is_active=True)

    async def fake_chain_lock(_db, _olt_id):
        urutan.append("rantai")

    record = olt_onboarding._blank(
        __import__("datetime").datetime.now(
            __import__("datetime").timezone.utc), "uji", None)
    record["state"] = "running"

    async def fake_load(_db, _olt_id):
        urutan.append("load")
        return record

    monkeypatch.setattr(olt_onboarding.olt_repo, "lock_olt", fake_lock_olt)
    monkeypatch.setattr(olt_onboarding, "_chain_xact_lock", fake_chain_lock)
    monkeypatch.setattr(olt_onboarding, "_load", fake_load)
    monkeypatch.setattr(olt_onboarding, "_advance_one",
                        AsyncMock(return_value=False))
    monkeypatch.setattr(olt_onboarding, "_save", AsyncMock())

    out = await olt_onboarding.advance_chain(_PgDb(), 7)
    assert out is record
    assert urutan == ["olt", "rantai", "load"]


@pytest.mark.asyncio
async def test_cancel_chain_mengunci_rantai_sebelum_baca(monkeypatch):
    urutan = []

    async def fake_chain_lock(_db, _olt_id):
        urutan.append("rantai")

    record = olt_onboarding._blank(
        __import__("datetime").datetime.now(
            __import__("datetime").timezone.utc), "uji", None)
    record["state"] = "running"

    async def fake_load(_db, _olt_id):
        urutan.append("load")
        return record

    monkeypatch.setattr(olt_onboarding, "_chain_xact_lock", fake_chain_lock)
    monkeypatch.setattr(olt_onboarding, "_load", fake_load)
    monkeypatch.setattr(olt_onboarding, "_save", AsyncMock())

    await olt_onboarding.cancel_chain(_PgDb(), 7, "uji")
    assert urutan == ["rantai", "load"]
    assert record["state"] == "failed"


# --- D110-4: NAT "false"/"0" tidak terbalik menjadi True ---------------------

def test_nat_string_false_terkanonisasi():
    from app.services import tr069_service as tr069

    fields = {"onu_mode": "routing", "wan_mode": "pppoe",
              "pppoe_username": "user1", "pppoe_password": "secret",
              "nat": "false"}
    normalized = tr069._validate_wan_mode_fields(fields)
    assert normalized["nat"] is False
    fields["nat"] = "0"
    assert tr069._validate_wan_mode_fields(fields)["nat"] is False
    fields["nat"] = "true"
    assert tr069._validate_wan_mode_fields(fields)["nat"] is True


def test_nat_tidak_sah_ditolak():
    from app.core.exceptions import ValidationAppError
    from app.services import tr069_service as tr069

    with pytest.raises(ValidationAppError):
        tr069._validate_wan_mode_fields(
            {"onu_mode": "routing", "wan_mode": "dhcp", "nat": "banana"})


@pytest.mark.asyncio
async def test_worker_wan_mode_nat_false_terkirim_false(monkeypatch):
    from app.services import tr069_service as tr069

    captured = {}

    async def fake_edit_ppp(_client, _device_id, edit, _base=None):
        captured.update(edit)
        return {"sent": ["nat"], "failed": [], "failed_transient": [],
                "queued": []}

    async def fake_wan_instance(_client, _device_id, _kind, *_args):
        return "InternetGatewayDevice.WANDevice.1", {}

    async def fake_disable_other(*_a, **_kw):
        return {"sent": [], "failed": [], "failed_transient": [],
                "queued": []}

    monkeypatch.setattr(acs, "edit_ppp_params", fake_edit_ppp)
    monkeypatch.setattr(tr069, "_wan_instance", fake_wan_instance)
    monkeypatch.setattr(tr069, "_disable_other_wan", fake_disable_other)
    monkeypatch.setattr(tr069, "_reject_duplicate_static_wan_ip",
                        AsyncMock())
    onu = SimpleNamespace(onu_mode=None, wan_mode=None,
                          pppoe_username=None, wan_vlan=None,
                          pppoe_password_enc=None)
    db = SimpleNamespace(commit=AsyncMock())
    await tr069._run_wan_mode(
        db, onu, SimpleNamespace(), "dev1",
        {"onu_mode": "routing", "wan_mode": "pppoe",
         "pppoe_username": "user1", "pppoe_password": "secret",
         "nat": "false"})
    assert captured["nat"] is False


# --- D110-5: derive latar belakang tidak menimpa ONU hasil replace -----------

@pytest.mark.asyncio
async def test_derive_latar_belakang_serial_berubah_tidak_menulis(monkeypatch):
    from contextlib import asynccontextmanager

    from app.services import tr069_service as tr069

    onu = SimpleNamespace(
        deleted_at=None, config_method="tr069",
        serial_number="SERIALBARU1", genieacs_device_id=None,
        onu_mode=None, wan_mode=None, pppoe_username=None,
        wan_ip_address=None, wan_vlan=None, ip_address=None,
        mgmt_ip_mode=None, pppoe_password_enc=None)
    commits = []

    class FakeDb:
        async def get(self, _model, _ident):
            return onu

        async def scalar(self, _stmt):
            # Jalur derive kini membaca baris dengan FOR UPDATE
            # (putaran 154), bukan db.get.
            return onu

        async def commit(self):
            commits.append(True)

    @asynccontextmanager
    async def fake_session():
        yield FakeDb()

    monkeypatch.setattr(tr069, "_derive_session_factory",
                        lambda: fake_session)

    async def derive():
        return {"wan_mode": "pppoe", "pppoe_username": "pelanggan-lama",
                "pppoe_password": "secret-lama", "wan_ip_address": "192.0.2.9"}

    await tr069._derive_finish_background(
        7, None, "SERIALLAMA1", derive())
    assert onu.wan_mode is None
    assert onu.pppoe_username is None
    assert commits == []


@pytest.mark.asyncio
async def test_derive_latar_belakang_identitas_sama_menulis(monkeypatch):
    from contextlib import asynccontextmanager

    from app.services import tr069_service as tr069

    onu = SimpleNamespace(
        deleted_at=None, config_method="tr069",
        serial_number="SERIALSAMA1", genieacs_device_id="dev1",
        onu_mode=None, wan_mode=None, pppoe_username=None,
        wan_ip_address=None, wan_vlan=None, ip_address=None,
        mgmt_ip_mode=None, pppoe_password_enc=None)
    commits = []

    class FakeDb:
        async def get(self, _model, _ident):
            return onu

        async def scalar(self, _stmt):
            return onu

        async def commit(self):
            commits.append(True)

    @asynccontextmanager
    async def fake_session():
        yield FakeDb()

    monkeypatch.setattr(tr069, "_derive_session_factory",
                        lambda: fake_session)

    async def derive():
        return {"wan_mode": "dhcp", "wan_ip_address": "192.0.2.9"}

    await tr069._derive_finish_background(
        7, "dev1", "SERIALSAMA1", derive())
    assert onu.wan_mode == "dhcp"
    assert onu.wan_ip_address == "192.0.2.9"
    assert commits == [True]


# --- D110-6: trunk/hybrid tanpa allowed_vlans ditolak ------------------------

def test_builder_eth_trunk_tanpa_allowed_ditolak():
    from app.drivers import zte_onu_actions as za

    with pytest.raises(za.CommandValidationError):
        za.build_eth_port(1, 1, 1, eth_port=1, enabled=True,
                          mode="trunk", vlan_id=None,
                          allowed_vlans=None, dhcp="none")
    with pytest.raises(za.CommandValidationError):
        za.build_eth_port(1, 1, 1, eth_port=1, enabled=True,
                          mode="hybrid", vlan_id=100,
                          allowed_vlans=[], dhcp="none")
    cmds = za.build_eth_port(1, 1, 1, eth_port=1, enabled=True,
                             mode="trunk", vlan_id=None,
                             allowed_vlans=[100], dhcp="none")
    assert any("vlan 100" in c for c in cmds)


def test_builder_wifi_trunk_tanpa_allowed_ditolak():
    from app.drivers import zte_onu_actions as za

    with pytest.raises(za.CommandValidationError):
        za.build_wifi_port(1, 1, 1, wifi_port=1, enabled=True,
                           mode="trunk", vlan_id=None,
                           allowed_vlans=None, ssid="X",
                           auth_mode="wpa2", password="secret123",
                           dhcp="none")


# --- D110-7: PortMapping parameter absen bukan parsial -----------------------

def _pm_node(ext, client_ip, internal_port, protocol="TCP",
             absent=()):
    node = {
        "ExternalPort": {"_value": ext},
        "InternalClient": {"_value": client_ip},
        "InternalPort": {"_value": internal_port},
        "PortMappingProtocol": {"_value": protocol},
    }
    for key in absent:
        del node[key]
    return node


def _pm_device110(mappings):
    conn = {
        "Name": {"_value": "INTERNET"},
        "Enable": {"_value": True},
        "X_HW_SERVICELIST": {"_value": "INTERNET"},
        "PortMapping": {str(i + 1): m for i, m in enumerate(mappings)},
    }
    return {"InternetGatewayDevice": {"WANDevice": {"1": {
        "WANConnectionDevice": {"1": {"WANPPPConnection": {"1": conn}}}}}}}


_WAN_BASE110 = ("InternetGatewayDevice.WANDevice.1.WANConnectionDevice.1"
                ".WANPPPConnection.1")


class _PmClient:
    def __init__(self, device, refreshed_device=None):
        self.device = device
        self.refreshed_device = refreshed_device
        self.refreshes = 0
        self.calls = []

    async def get_device(self, _id):
        if self.refreshes and self.refreshed_device is not None:
            return self.refreshed_device
        return self.device

    async def refresh(self, _id, _path, timeout=15.0):
        self.refreshes += 1
        return False

    async def set_params(self, _id, params, timeout=15.0):
        self.calls.append(params)
        return False


@pytest.mark.asyncio
async def test_port_mapping_internal_port_absen_tidak_ditimpa():
    aktif = _pm_node(8080, "192.0.2.50", 80, absent=("InternalPort",))
    client = _PmClient(_pm_device110([aktif]))
    with pytest.raises(acs.AcsError) as excinfo:
        await acs.add_port_mapping(client, "dev1", _WAN_BASE110, {
            "external_port": 8080, "internal_client": "192.0.2.60",
            "internal_port": 81, "protocol": "TCP", "enabled": True})
    assert excinfo.value.transient is True
    assert client.refreshes == 1
    assert client.calls == []


@pytest.mark.asyncio
async def test_port_mapping_absen_sembuh_sesudah_refresh_konflik():
    aktif_absen = _pm_node(8080, "192.0.2.50", 80,
                           absent=("InternalPort",))
    aktif_utuh = _pm_node(8080, "192.0.2.50", 80)
    client = _PmClient(_pm_device110([aktif_absen]),
                       refreshed_device=_pm_device110([aktif_utuh]))
    with pytest.raises(acs.AcsError) as excinfo:
        await acs.add_port_mapping(client, "dev1", _WAN_BASE110, {
            "external_port": 8080, "internal_client": "192.0.2.60",
            "internal_port": 81, "protocol": "TCP", "enabled": True})
    assert excinfo.value.transient is False
    assert client.calls == []


@pytest.mark.asyncio
async def test_port_mapping_parsial_ada_tetapi_kosong_dipakai_ulang():
    parsial = _pm_node(0, "", 0)
    client = _PmClient(_pm_device110([parsial]))
    result = await acs.add_port_mapping(client, "dev1", _WAN_BASE110, {
        "external_port": 8080, "internal_client": "192.0.2.60",
        "internal_port": 81, "protocol": "TCP", "enabled": True})
    assert not result["failed"]
    assert client.refreshes == 0
    sent = [p for call in client.calls for p in call]
    assert any("PortMapping.1.InternalClient" in p for p in sent)


# --- D110-8: IP status log VPN tidak sah menjadi None ------------------------

def test_status_log_ip_rusak_tidak_menggagalkan_parse():
    from app.services import vpn_service

    text = (
        "CLIENT_LIST,mikrotik-1," + "x" * 60 + ":1194,999.1.1.1,,100,200\n"
        "CLIENT_LIST,mikrotik-2,203.0.113.7:1194,10.198.198.3,,300,400\n"
        "ROUTING_TABLE,10.198.198.3,mikrotik-2\n")
    live = vpn_service.parse_status_log(text)
    assert live["mikrotik-1"]["client_ip"] is None
    assert live["mikrotik-1"]["tunnel_ip"] is None
    assert live["mikrotik-1"]["bytes_in"] == 100
    assert live["mikrotik-2"]["client_ip"] == "203.0.113.7"
    assert live["mikrotik-2"]["tunnel_ip"] == "10.198.198.3"


@pytest.mark.asyncio
async def test_chap_sync_satu_tunnel_korup_tidak_menahan_lain(monkeypatch):
    from app.services import vpn_service

    rows = [SimpleNamespace(username="tunnel-baik", password_enc=b"ok"),
            SimpleNamespace(username="tunnel-korup", password_enc=b"rusak")]

    class FakeDb:
        async def execute(self, _stmt):
            return SimpleNamespace(
                scalars=lambda: SimpleNamespace(all=lambda: rows))

    def fake_decrypt(value, _label):
        if value == b"rusak":
            raise ValueError("ciphertext korup")
        return "secret-baik"

    written = {}

    async def fake_run(_args, *, stdin=None, timeout=30.0):
        written["stdin"] = stdin

    monkeypatch.setattr(vpn_service, "decrypt_credential", fake_decrypt)
    monkeypatch.setattr(vpn_service, "_run", fake_run)
    failed = await vpn_service._sync_chap_secrets(FakeDb())
    assert failed == ["tunnel-korup"]
    assert "tunnel-baik" in written["stdin"]
    assert "tunnel-korup" not in written["stdin"]


# --- D110-9: worker ACL FiberHome memvalidasi ulang --------------------------

@pytest.mark.asyncio
async def test_fh_acl_protokol_bogus_ditolak_worker():
    client = SimpleNamespace(set_params=AsyncMock(return_value=False))
    with pytest.raises(acs.AcsError):
        await acs.edit_fh_acl(client, "dev1", {
            "action": "update", "index": 1, "enable": True,
            "protocol": "BOGUS", "interface": "WAN",
            "start_ip": "", "end_ip": ""})
    client.set_params.assert_not_called()


@pytest.mark.asyncio
async def test_fh_acl_ip_rusak_dan_rentang_terbalik_ditolak():
    client = SimpleNamespace(set_params=AsyncMock(return_value=False))
    with pytest.raises(acs.AcsError):
        await acs.edit_fh_acl(client, "dev1", {
            "action": "update", "index": 1, "enable": True,
            "protocol": "TCP", "interface": "WAN",
            "start_ip": "bukan-ip", "end_ip": ""})
    with pytest.raises(acs.AcsError):
        await acs.edit_fh_acl(client, "dev1", {
            "action": "update", "index": 1, "enable": True,
            "protocol": "TCP", "interface": "WAN",
            "start_ip": "192.0.2.20", "end_ip": "192.0.2.10"})
    client.set_params.assert_not_called()


@pytest.mark.asyncio
async def test_fh_acl_set_master_bentuk_string_diterima():
    client = SimpleNamespace(set_params=AsyncMock(return_value=False))
    res = await acs.edit_fh_acl(client, "dev1", {
        "action": "set_master", "acl_enable": "true"})
    assert res["sent"] == ["acl_enable"]
    params = client.set_params.call_args.args[1]
    assert params[f"{acs.FH_ACL_BASE}.Enable"] == ("1", "xsd:string")


# --- D110-10: builder OMCI enum tak dikenal tidak menghapus L3 ---------------

def test_builder_omci_wan_mode_salah_ketik_ditolak():
    from app.drivers import zte_onu_actions as za

    with pytest.raises(za.CommandValidationError):
        za.build_onu_mode_omci_full(
            1, 1, 1, onu_mode="routing", wan_mode="ppoe", wan_vlan=100)
    with pytest.raises(za.CommandValidationError):
        za.build_onu_mode_omci_full(
            1, 1, 1, onu_mode="route", wan_mode="pppoe", wan_vlan=100)
    cmds = za.build_onu_mode_omci_full(
        1, 1, 1, onu_mode="bridging", wan_mode="", wan_vlan=100)
    assert isinstance(cmds, list)


# --- D110-11: sisa pengerasan parser/redaksi ---------------------------------

def test_as_vlan_bool_dan_float_ditolak():
    from app.services import tr069_service as tr069

    assert tr069._as_vlan(True) is None
    assert tr069._as_vlan(100.9) is None
    assert tr069._as_vlan(100) == 100
    assert tr069._as_vlan("1_0") is None


def test_meters_negatif_raksasa_tidak_meledak():
    from app.drivers import zte_c320

    assert zte_c320._meters("-1e307 km") is None
    assert zte_c320._meters("1832 m") == 1832


def test_verify_config_position_digit_raksasa_driver_error():
    from app.core.exceptions import DriverError
    from app.drivers import zte_c320

    text = "interface gpon-onu_1/" + "9" * 5000 + "/1:1\n"
    with pytest.raises(DriverError):
        zte_c320._verify_config_position(text, "interface", 1, 1, 1)


def test_nama_rahasia_community_dan_pin():
    from app.services import job_service

    assert job_service._is_secret_name("SNMPCommunity") is True
    assert job_service._is_secret_name(
        "InternetGatewayDevice.WPS.DevicePIN") is True
    assert job_service._is_secret_name("PingResponse") is False
    assert job_service._is_secret_name("PortMapping") is False


# --- C110-2: shutdown tidak me-reboot dua kali -------------------------------

@pytest.mark.asyncio
async def test_shutdown_reboot_handler_mulai_ditutup_gagal(monkeypatch):
    from contextlib import asynccontextmanager

    from app.repositories import job_repo
    from app.worker import main as worker

    job = SimpleNamespace(status="running", started_at="tok",
                          job_type="reboot_onu")

    class FakeDb:
        async def get(self, _model, _ident, **_kw):
            return job

    @asynccontextmanager
    async def fake_session():
        yield FakeDb()

    monkeypatch.setattr(worker, "SessionLocal", fake_session)
    mark_failed = AsyncMock()
    requeue = AsyncMock()
    monkeypatch.setattr(job_repo, "mark_failed", mark_failed)
    monkeypatch.setattr(job_repo, "requeue_unpenalized", requeue)

    await worker._requeue_on_shutdown(
        5, "tok", handler_started=True, job_type="reboot_onu")
    mark_failed.assert_awaited_once()
    requeue.assert_not_called()

    await worker._requeue_on_shutdown(
        5, "tok", handler_started=False, job_type="reboot_onu")
    requeue.assert_awaited_once()

    job.job_type = "sync_onu_status"
    await worker._requeue_on_shutdown(
        5, "tok", handler_started=True, job_type="sync_onu_status")
    assert requeue.await_count == 2
    assert mark_failed.await_count == 1


def test_shutdown_reap_melebihi_batas_settle_job():
    from app.worker import main as worker

    assert worker.SHUTDOWN_REAP_S >= 6.0


# --- C110-3: cancel_pending_for_olt atomik -----------------------------------

@pytest.mark.asyncio
async def test_cancel_pending_returning_menutup_configuring():
    from sqlalchemy.dialects import postgresql

    from app.repositories import job_repo

    stmts = []

    class FakeResult:
        def all(self):
            return [SimpleNamespace(onu_id=5, job_type="authorize_onu"),
                    SimpleNamespace(onu_id=6, job_type="sync_onu_status")]

        rowcount = 2

    class FakeDb:
        async def execute(self, stmt):
            stmts.append(stmt)
            return FakeResult()

    count = await job_repo.cancel_pending_for_olt(FakeDb(), 3)
    assert count == 2
    sql = str(stmts[0].compile(dialect=postgresql.dialect()))
    assert "RETURNING" in sql
    assert "EXISTS" not in sql
    # UPDATE penutup configuring menyusul dari baris RETURNING.
    assert len(stmts) == 2
    assert "configuring" in str(
        stmts[1].compile(dialect=postgresql.dialect(),
                         compile_kwargs={"literal_binds": True}))


@pytest.mark.asyncio
async def test_cancel_pending_sapuan_bersyarat_olt_nonaktif():
    from sqlalchemy.dialects import postgresql

    from app.repositories import job_repo

    stmts = []

    class FakeResult:
        def all(self):
            return []

        rowcount = 0

    class FakeDb:
        async def execute(self, stmt):
            stmts.append(stmt)
            return FakeResult()

    await job_repo.cancel_pending_for_olt(
        FakeDb(), 3, only_if_inactive=True)
    sql = str(stmts[0].compile(dialect=postgresql.dialect()))
    assert "EXISTS" in sql
    assert "is_active" in sql


# --- C110-4: refresh metrik manual tidak memakai job ringan ------------------

@pytest.mark.asyncio
async def test_metrik_manual_pending_ringan_dinaikkan_penuh(monkeypatch):
    from app.core.exceptions import ConflictError
    from app.services import olt_service

    active = SimpleNamespace(status="pending", payload={"full": False})
    executed = {}

    class FakeDb:
        async def get(self, _model, _ident):
            return active

        async def execute(self, stmt):
            if str(stmt).lstrip().upper().startswith("SELECT"):
                # Bacaan payload/status aktif (putaran 597).
                return SimpleNamespace(first=lambda: active)
            executed["stmt"] = stmt
            return SimpleNamespace(rowcount=1)

        async def commit(self):
            executed["committed"] = True

    monkeypatch.setattr(
        olt_service.job_service, "enqueue",
        AsyncMock(side_effect=ConflictError("aktif")))
    monkeypatch.setattr(olt_service, "get_olt_for_action", AsyncMock())
    monkeypatch.setattr(olt_service.job_repo, "active_id_for_olt",
                        AsyncMock(return_value=9))
    job_id = await olt_service.enqueue_olt_job(
        FakeDb(), 3, "sync_olt_metrics", SimpleNamespace(id=1, role="admin"))
    assert job_id == 9
    assert executed["committed"] is True
    params = executed["stmt"].compile().params
    assert params["payload"] == {"full": True}


@pytest.mark.asyncio
async def test_metrik_manual_running_ringan_konflik_jujur(monkeypatch):
    from app.core.exceptions import ConflictError
    from app.services import olt_service

    active = SimpleNamespace(status="running", payload={})

    class FakeDb:
        async def get(self, _model, _ident):
            return active

        async def execute(self, stmt):
            # Bacaan payload/status aktif (putaran 597).
            return SimpleNamespace(first=lambda: active)

        async def commit(self):
            pass

    monkeypatch.setattr(
        olt_service.job_service, "enqueue",
        AsyncMock(side_effect=ConflictError("aktif")))
    monkeypatch.setattr(olt_service, "get_olt_for_action", AsyncMock())
    monkeypatch.setattr(olt_service.job_repo, "active_id_for_olt",
                        AsyncMock(return_value=9))
    with pytest.raises(ConflictError) as excinfo:
        await olt_service.enqueue_olt_job(
            FakeDb(), 3, "sync_olt_metrics", SimpleNamespace(id=1, role="admin"))
    assert excinfo.value.extra.get("active_job_id") == 9


@pytest.mark.asyncio
async def test_adoptable_full_harus_boolean_sungguhan():
    job = SimpleNamespace(payload={"full": "false"})

    class FakeDb:
        async def get(self, _model, _ident):
            return job

        async def scalar(self, _stmt):
            # _adoptable membaca payload saja (putaran 597).
            return job.payload

    stage = {"job_type": "sync_olt_metrics"}
    assert await olt_onboarding._adoptable(FakeDb(), stage, 1) is False
    job.payload = {"full": True}
    assert await olt_onboarding._adoptable(FakeDb(), stage, 1) is True


# --- C110-5: urutan kunci move PonPort -> ONU --------------------------------

@pytest.mark.asyncio
async def test_kunci_move_ponport_dulu_lalu_onu():
    from app.services import onu_action_service as oas

    urutan = []
    onu_row = SimpleNamespace(id=7)

    class FakeDb:
        async def execute(self, _stmt):
            return SimpleNamespace()

        async def scalar(self, stmt):
            sql = str(stmt)
            if "pon_ports" in sql:
                urutan.append("ponport")
                return 11
            urutan.append("onu")
            return onu_row

        async def rollback(self):
            pass

    row = await oas._lock_onu_and_target_pon(FakeDb(), 7, 11, attempts=1)
    assert row is onu_row
    assert urutan == ["ponport", "onu"]


def test_is_lock_busy_hanya_kode_kunci():
    from sqlalchemy.exc import DBAPIError

    from app.services import onu_action_service as oas

    class Orig(Exception):
        def __init__(self, code):
            self.sqlstate = code

    busy = DBAPIError("x", None, Orig("55P03"))
    deadlock = DBAPIError("x", None, Orig("40P01"))
    other = DBAPIError("x", None, Orig("23505"))
    assert oas._is_lock_busy(busy) is True
    assert oas._is_lock_busy(deadlock) is True
    assert oas._is_lock_busy(other) is False


# --- C110-6: gerbang refresh detail baca-saja --------------------------------

def test_gate_refresh_detail_cukup_onu_index():
    from app.core.exceptions import ConflictError
    from app.services import onu_service

    onu_service._check_onu_job_gate_values(
        config_state="failed", onu_index=3, authorize_active=False,
        job_type="refresh_onu_detail")
    with pytest.raises(ConflictError):
        onu_service._check_onu_job_gate_values(
            config_state="failed", onu_index=None,
            authorize_active=False, job_type="refresh_onu_detail")


@pytest.mark.asyncio
async def test_enqueue_refresh_detail_melewati_gerbang_tulis(monkeypatch):
    from app.core.exceptions import ForbiddenError
    from app.services import onu_service

    target = SimpleNamespace(id=1, olt_id=2, config_state="failed",
                             onu_index=3)

    async def fake_resolve(_db, _serials, _user):
        return [target], False

    def writes_off():
        raise ForbiddenError("tulis mati")

    monkeypatch.setattr(onu_service, "_resolve_enqueue_targets",
                        fake_resolve)
    monkeypatch.setattr(onu_service, "_enqueue_target_or_raise",
                        lambda targets, _amb, _serial: targets[0])
    monkeypatch.setattr(onu_service, "ensure_writes_allowed", writes_off)
    monkeypatch.setattr(onu_service, "_olt_states",
                        AsyncMock(return_value={2: "active"}))
    monkeypatch.setattr(onu_service, "_require_olt_state",
                        lambda _states, _olt_id: None)
    monkeypatch.setattr(onu_service, "_validate_job_payload", AsyncMock())
    monkeypatch.setattr(onu_service.job_service, "enqueue",
                        AsyncMock(return_value=SimpleNamespace(id=42)))
    db = SimpleNamespace(commit=AsyncMock())
    job_id = await onu_service.enqueue_onu_job(
        db, "SERIAL1", "refresh_onu_detail", SimpleNamespace(id=1))
    assert job_id == 42


# --- C110-8: penjaga basi pra-baca provisioning ------------------------------

@pytest.mark.asyncio
async def test_device_write_finished_after_bukti_job_dan_aksi():
    from datetime import UTC, datetime

    from app.services import sync_service

    since = datetime(2026, 12, 6, tzinfo=UTC)

    class FakeDb:
        def __init__(self, results):
            self.results = list(results)

        async def scalar(self, _stmt):
            return self.results.pop(0)

    assert await sync_service._device_write_finished_after(
        FakeDb([5]), 3, since) is True
    assert await sync_service._device_write_finished_after(
        FakeDb([None, 9]), 3, since) is True
    assert await sync_service._device_write_finished_after(
        FakeDb([None, None]), 3, since) is False


# --- C110-9: refresh optik diantre ulang tanpa transisi ----------------------

@pytest.mark.asyncio
async def test_status_online_optik_kosong_tanpa_transisi_antre_optik(
        monkeypatch):
    from app.services import sync_service

    onu = SimpleNamespace(
        id=7, status="online", rx_power_dbm=None,
        serial_number="SERIAL1", onu_index=1, pon_port_id=11,
        last_seen_at=None, last_sync_at=None, registered_at=None,
        deleted_at=None, config_state="success")
    olt = SimpleNamespace(id=3, host="192.0.2.1", cli_port=22,
                          snmp_port=161, status="online",
                          last_seen_at=None, last_sync_at=None)
    sample = SimpleNamespace(slot=1, port=1, onu_id=1, status="online",
                             serial_number="SERIAL1")

    class FakeDriver:
        async def fetch_onu_status(self):
            return [sample]

    async def fake_pon_ports(_db, _olt_id):
        return {(1, 1): 11}

    async def fake_onus(_db, _olt_id):
        return {(1, 1, 1): onu}

    enqueued = []

    async def fake_enqueue(_db, olt_id):
        enqueued.append(olt_id)
        return True

    class FakeDb:
        async def execute(self, _stmt):
            return SimpleNamespace(scalars=lambda: [])

        async def commit(self):
            pass

    monkeypatch.setattr(sync_service, "_pon_ports_by_position",
                        fake_pon_ports)
    monkeypatch.setattr(sync_service, "_onus_by_position", fake_onus)
    monkeypatch.setattr(sync_service, "_upsert_pon_ports", AsyncMock())
    monkeypatch.setattr(sync_service, "_refresh_pon_oper_states",
                        AsyncMock(return_value=0))
    monkeypatch.setattr(sync_service.olt_repo,
                        "lock_olt_for_write_phase", AsyncMock())
    monkeypatch.setattr(sync_service, "_enqueue_optical_refresh",
                        fake_enqueue)
    result = await sync_service.sync_onu_status(FakeDb(), olt, FakeDriver())
    assert result["optical_refresh_enqueued"] is True
    assert enqueued == [3]
