"""Putaran 74 (rotasi C job/worker + D integrasi perangkat).

Yang dikunci di sini:
- alur addObject multi-langkah ACS (PortMapping, aturan ACL
  FiberHome, koneksi WAN) yang task-nya hanya terantre (202) atau
  masih pending tidak lagi selesai sebagai sukses terantre:
  fieldnya tidak pernah terkirim sesudah inform. Hasilnya gagal
  sesaat supaya job di-retry dan menyelesaikan urutannya, dengan
  penjaga task pending supaya retry tidak mengantrekan addObject
  kedua;
- pesan galat fase pra-baca metrik dan provisioning tidak lagi
  memuat str(exc) mentah galat tak terduga ke hasil job;
- probe community SNMP: galat tak terduga hanya nama tipe di
  respons dan log aktivitas;
- community SNMP yang sudah ada diuji per kandidat: community
  pertama berview sempit tidak lagi menutupi community berikutnya
  yang terbukti mencakup ZTE;
- parser versi perangkat dan laporan ONU menolak klaim ganda
  yang bertentangan alih-alih memilih baris pertama diam-diam.
"""

from contextlib import asynccontextmanager
from types import SimpleNamespace

import httpx
import pytest

from app.core.exceptions import DriverError, ValidationAppError
from app.drivers import onu_report
from app.drivers.zte_c320 import ZteC320Driver, _parse_software_version
from app.services import genieacs_service as acs
from app.services import olt_service, onboarding_sync, sync_service
from app.services import tr069_service as tr069

MARKER = "penanda-internal-rahasia-74"


# ------------------------------------------------- addObject penjaga

def _nbi_client(handler) -> acs.GenieAcsClient:
    return acs.GenieAcsClient(
        "http://127.0.0.1:7559", transport=httpx.MockTransport(handler))


@pytest.mark.asyncio
async def test_add_object_once_pending_tidak_mengirim_task_baru():
    posts = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            posts.append(request.url.path)
            return httpx.Response(200, json={})
        return httpx.Response(200, json=[
            {"name": "addObject",
             "objectName": "InternetGatewayDevice.X_FH_ACL.Rule"}])

    client = _nbi_client(handler)
    state = await client.add_object_once(
        "DEV", "InternetGatewayDevice.X_FH_ACL.Rule")
    assert state == "pending"
    assert posts == []


@pytest.mark.asyncio
async def test_add_object_once_pending_objek_lain_tidak_menahan():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(202, json={})
        return httpx.Response(200, json=[
            {"name": "addObject",
             "objectName": "InternetGatewayDevice.WANDevice.1"
                           ".WANConnectionDevice.1.WANPPPConnection.1"
                           ".PortMapping"}])

    client = _nbi_client(handler)
    state = await client.add_object_once(
        "DEV", "InternetGatewayDevice.X_FH_ACL.Rule")
    assert state == "queued"


@pytest.mark.asyncio
async def test_add_object_once_sent_dan_queued():
    def make(status):
        def handler(request: httpx.Request) -> httpx.Response:
            if request.method == "POST":
                return httpx.Response(status, json={})
            return httpx.Response(200, json=[])
        return handler

    assert await _nbi_client(make(200)).add_object_once(
        "DEV", "InternetGatewayDevice.X_FH_ACL.Rule") == "sent"
    assert await _nbi_client(make(202)).add_object_once(
        "DEV", "InternetGatewayDevice.X_FH_ACL.Rule") == "queued"


@pytest.mark.asyncio
async def test_has_pending_task_daftar_rusak_tetap_galat_sesaat():
    client = _nbi_client(
        lambda _req: httpx.Response(200, json={"bukan": "daftar"}))
    with pytest.raises(acs.AcsError) as excinfo:
        await client._has_pending_task("DEV", "addObject", "X.Rule")
    assert excinfo.value.transient is True


# ------------------------------------------------- PortMapping antre

_PPP_BASE = ("InternetGatewayDevice.WANDevice.1.WANConnectionDevice.1"
             ".WANPPPConnection.1")


def _pm_device(port_mappings: dict) -> dict:
    return {"InternetGatewayDevice": {"WANDevice": {"1": {
        "WANConnectionDevice": {"1": {"WANPPPConnection": {"1": {
            "Name": {"_value": "INTERNET"},
            "PortMapping": port_mappings,
        }}}}}}}}


class _PmClient:
    """addObject pertama terantre; inform di antara percobaan
    membuat instance kosong yang harus diisi retry."""

    def __init__(self):
        self.mappings: dict = {}
        self.add_calls = 0
        self.sent: list[dict] = []

    async def get_device(self, _id):
        return _pm_device(self.mappings)

    async def add_object_once(self, _id, _path):
        self.add_calls += 1
        return "queued"

    async def set_params(self, _id, params, timeout=15.0):
        self.sent.append(params)
        return False


@pytest.mark.asyncio
async def test_port_mapping_add_terantre_retry_mengisi_instance():
    client = _PmClient()
    fields = {"external_port": 8080, "internal_client": "192.168.1.10",
              "internal_port": 80, "protocol": "TCP", "enable": True}
    first = await acs.add_port_mapping(client, "DEV", _PPP_BASE, fields)
    assert first["failed_transient"] == ["port_mapping"]
    assert not first["queued"] and not first["sent"]
    assert client.sent == []
    # Inform berikutnya mengeksekusi task addObject terantre.
    client.mappings = {"1": {}}
    second = await acs.add_port_mapping(client, "DEV", _PPP_BASE, fields)
    assert second["sent"]
    assert client.add_calls == 1
    assert any(p.endswith("PortMapping.1.ExternalPort")
               for call in client.sent for p in call)


# ------------------------------------------------- ACL FiberHome antre

class _FhQueuedClient:
    """addObject pertama terantre; inform mereset aturan lama dan
    membuat instance baru sebelum retry."""

    def __init__(self):
        self.rules = {
            "1": {"Enable": 1, "StartIp": "10.0.0.1", "EndIp": "10.0.0.9",
                  "Protocol": "TCP", "Interface": "WAN"},
        }
        self.add_calls = 0

    def _tree(self):
        return {"InternetGatewayDevice": {"X_FH_ACL": {
            "Enable": {"_value": "1"},
            "Rule": {idx: {k: {"_value": v} for k, v in rule.items()}
                     for idx, rule in self.rules.items()},
        }}}

    async def get_device(self, _id):
        return self._tree()

    async def add_object_once(self, _id, _path):
        self.add_calls += 1
        return "queued"

    async def set_params(self, _id, params, timeout=15.0):
        for path, (value, _typ) in params.items():
            parts = path.split(".")
            self.rules.setdefault(parts[-2], {})[parts[-1]] = value
        return False


@pytest.mark.asyncio
async def test_fh_acl_add_terantre_retry_memulihkan_dan_mengisi():
    client = _FhQueuedClient()
    stored = {}

    async def store(snapshot):
        stored["snapshot"] = [[i, dict(f)] for i, f in snapshot]

    fields = {"action": "add", "enable": True, "start_ip": "10.0.2.1",
              "end_ip": "10.0.2.9", "protocol": "ALL", "interface": "WAN"}
    first = await acs.edit_fh_acl(
        client, "DEV", fields, snapshot_store=store)
    assert first["failed_transient"] == ["acl_rule"]
    assert not first["queued"] and not first["sent"]
    assert stored["snapshot"], "snapshot wajib tersimpan sebelum addObject"
    # Inform mengeksekusi addObject: aturan lama ter-reset, instance
    # baru kosong.
    client.rules = {"1": {}, "2": {}}
    second = await acs.edit_fh_acl(
        client, "DEV", fields,
        saved_snapshot=stored["snapshot"], snapshot_store=store)
    assert second["sent"]
    assert client.add_calls == 1
    assert client.rules["1"]["StartIp"] == "10.0.0.1"
    assert client.rules["2"]["StartIp"] == "10.0.2.1"


# ------------------------------------------------- koneksi WAN antre

def _val(v):
    return {"_value": v}


def _wan_conn(name, enable, **extra):
    node = {"Name": _val(name), "Enable": _val(enable),
            "ConnectionStatus": _val("Connected")}
    node.update({k: _val(v) for k, v in extra.items()})
    return node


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


class _WanRetryClient:
    """Percobaan pertama: hanya koneksi manajemen, addObject
    terantre. Sesudah inform koneksi PPP internet baru ada."""

    def __init__(self):
        self.add_calls = 0
        self.calls: list[dict] = []
        self.informed = False

    async def get_device(self, _id):
        wcd = {"1": {"WANIPConnection": {
            "1": _wan_conn("TR069", True, ConnectionType="IP_Routed")}}}
        if self.informed:
            wcd["2"] = {"WANPPPConnection": {
                "1": _wan_conn("INTERNET", False,
                               ConnectionType="IP_Routed")}}
        return {"InternetGatewayDevice": {"WANDevice": {"1": {
            "WANConnectionDevice": wcd}}}}

    async def add_object_once(self, _id, _path):
        self.add_calls += 1
        return "queued"

    async def set_params(self, _id, params):
        self.calls.append(params)
        return False


@pytest.mark.asyncio
async def test_wan_mode_add_terantre_retry_mengisi_koneksi_baru():
    client = _WanRetryClient()
    onu = _FakeOnu()
    fields = {"onu_mode": "routing", "wan_mode": "pppoe",
              "pppoe_username": "user1", "pppoe_password": "rahasia"}
    first = await tr069._run_wan_mode(_FakeDb(), onu, client, "dev1", fields)
    assert first["failed_transient"] == ["pembuatan koneksi WAN"]
    assert onu.wan_mode is None
    client.informed = True
    second = await tr069._run_wan_mode(_FakeDb(), onu, client, "dev1", fields)
    assert second["sent"]
    assert client.add_calls == 1
    assert onu.wan_mode == "pppoe"
    assert onu.pppoe_username == "user1"


# ------------------------------------------------- pesan galat fase

def test_prefetch_phase_error_tak_terduga_hanya_nama_tipe():
    err = sync_service._prefetch_phase_error(
        RuntimeError(f"token {MARKER}"), "Pra-baca optik")
    assert isinstance(err, DriverError)
    assert err.message == "Pra-baca optik gagal: RuntimeError"
    assert MARKER not in err.message


def test_prefetch_phase_error_driver_diteruskan():
    original = DriverError("SNMP walk gagal: timeout")
    assert sync_service._prefetch_phase_error(
        original, "Pra-baca optik") is original


class _MetaDb:
    async def execute(self, _stmt):
        return SimpleNamespace(scalars=lambda: [])

    async def get(self, _model, _id):
        return SimpleNamespace(id=1, deleted_at=None)


@pytest.mark.asyncio
async def test_provisioning_error_prabaca_tak_terduga_hanya_nama_tipe():
    olt = SimpleNamespace(id=1)
    stats = await onboarding_sync.sync_onu_metadata(
        _MetaDb(), olt, driver=None,
        prefetched_provisioning=RuntimeError(f"token {MARKER}"))
    assert stats["provisioning_failed"] is True
    assert stats["provisioning_error"] == \
        "Pra-baca provisioning gagal: RuntimeError"
    assert MARKER not in str(stats)


@pytest.mark.asyncio
async def test_provisioning_error_prabaca_driver_diteruskan():
    olt = SimpleNamespace(id=1)
    stats = await onboarding_sync.sync_onu_metadata(
        _MetaDb(), olt, driver=None,
        prefetched_provisioning=DriverError("SNMP walk gagal: timeout"))
    assert stats["provisioning_error"] == "SNMP walk gagal: timeout"


# ------------------------------------------------- probe community

class _ProbeDb:
    def __init__(self):
        self.added = []

    def add(self, obj):
        self.added.append(obj)

    async def commit(self):
        pass

    async def rollback(self):
        pass

    async def flush(self):
        pass


@pytest.mark.asyncio
async def test_probe_galat_tak_terduga_hanya_nama_tipe(monkeypatch):
    class _BoomDriver:
        def __init__(self, **_kw):
            pass

        async def ensure_snmp_communities(self, _port, _version):
            raise RuntimeError(f"detail {MARKER}")

    monkeypatch.setattr(
        "app.drivers.registry.get_driver_class",
        lambda _vendor, _model: _BoomDriver)
    db = _ProbeDb()
    body = SimpleNamespace(
        host="192.0.2.74", cli_port=22, cli_protocol="ssh",
        cli_username="op", cli_password="x", cli_enable_password=None,
        snmp_port=161, snmp_version="2c", vendor="ZTE", model="C320")
    user = SimpleNamespace(id=74)
    with pytest.raises(ValidationAppError) as excinfo:
        await olt_service.probe_snmp_community(db, body, user)
    assert "galat tak terduga (RuntimeError)" in excinfo.value.message
    assert MARKER not in excinfo.value.message
    assert db.added and MARKER not in (db.added[0].raw_output or "")


@pytest.mark.asyncio
async def test_probe_galat_driver_tetap_teredaksi(monkeypatch):
    class _DriverErrorDriver:
        def __init__(self, **_kw):
            pass

        async def ensure_snmp_communities(self, _port, _version):
            raise DriverError("Login CLI ditolak perangkat")

    monkeypatch.setattr(
        "app.drivers.registry.get_driver_class",
        lambda _vendor, _model: _DriverErrorDriver)
    db = _ProbeDb()
    body = SimpleNamespace(
        host="192.0.2.75", cli_port=22, cli_protocol="ssh",
        cli_username="op", cli_password="x", cli_enable_password=None,
        snmp_port=161, snmp_version="2c", vendor="ZTE", model="C320")
    user = SimpleNamespace(id=75)
    with pytest.raises(ValidationAppError) as excinfo:
        await olt_service.probe_snmp_community(db, body, user)
    assert "Login CLI ditolak perangkat" in excinfo.value.message


# ------------------------------------------------- kandidat community

def _ensure_driver(config: str, verify_map: dict) -> ZteC320Driver:
    driver = ZteC320Driver.__new__(ZteC320Driver)

    @asynccontextmanager
    async def fake_cli():
        yield object()

    async def fake_read(_cli):
        from app.drivers.zte_c320 import parse_snmp_communities
        read, write = parse_snmp_communities(config)
        return config, read, write

    async def fake_verify(community, _port, _version):
        return verify_map.get(community, False)

    driver._open_cli = fake_cli
    driver._read_snmp_config = fake_read
    driver._verify_snmp_community = fake_verify
    return driver


@pytest.mark.asyncio
async def test_ensure_memilih_community_berikutnya_yang_terverifikasi():
    config = ("snmp-server community sempit view mib2 ro\n"
              "snmp-server community bagus view allview ro\n"
              "snmp-server community tulis view allview rw\n")
    driver = _ensure_driver(
        config, {"sempit": False, "bagus": True, "tulis": True})
    read, write, created, verified, verified_rw = \
        await driver.ensure_snmp_communities()
    assert (read, write, created) == ("bagus", "tulis", False)
    assert verified is True and verified_rw is True


@pytest.mark.asyncio
async def test_ensure_tanpa_kandidat_terverifikasi_jujur_false():
    config = ("snmp-server community sempit view mib2 ro\n"
              "snmp-server community bagus view allview ro\n")
    driver = _ensure_driver(config, {})
    read, write, created, verified, verified_rw = \
        await driver.ensure_snmp_communities()
    assert read == "sempit"
    assert verified is False
    assert write is None and verified_rw is None


@pytest.mark.asyncio
async def test_ensure_rw_jadi_baca_bila_ro_gagal_verifikasi():
    config = ("snmp-server community sempit view mib2 ro\n"
              "snmp-server community tulis view allview rw\n")
    driver = _ensure_driver(config, {"sempit": False, "tulis": True})
    read, write, _created, verified, verified_rw = \
        await driver.ensure_snmp_communities()
    assert read == "tulis" and verified is True
    assert write == "tulis" and verified_rw is True


# ------------------------------------------------- parser konflik

def test_versi_mvr_berkonflik_tidak_terbaca():
    text = ("1/1/6 GTGOG MVR V2.1.0 2017-01-17\n"
            "1/1/10 GTGOG MVR V2.2.0 2018-01-17\n")
    assert _parse_software_version(text) is None


def test_versi_mvr_identik_berulang_satu_nilai():
    text = ("1/1/6 GTGOG MVR V2.1.0 2017-01-17\n"
            "1/1/10 GTGOG MVR V2.1.0 2017-01-17\n")
    assert _parse_software_version(text) == "V2.1.0"


def test_versi_generik_berkonflik_tidak_terbaca():
    text = "Version: V1.0\nSoftware Version: V2.0\n"
    assert _parse_software_version(text) is None


_IP_HOST_DUP = """Host ID: 1
Current IP address: 192.168.1.10
Current mask: 255.255.255.0
Current gateway: 192.168.1.1
Host ID: 1
Current IP address: 192.168.1.10
Current gateway: 192.168.1.254
"""


def test_wan_block_gateway_berkonflik_tidak_ditampilkan():
    block = onu_report.wan_block(_IP_HOST_DUP)
    assert "192.168.1.10" in block
    assert "Default gateway" not in block
    assert "192.168.1.254" not in block
    assert "255.255.255.0" in block


def test_wan_block_offline_host_ganda_satu_baris():
    block = onu_report.wan_block_offline(_IP_HOST_DUP)
    assert block.count("WAN ID:") == 1


def test_registration_block_serial_berkonflik_tidak_terbaca():
    detail = ("Type: F609\nSerial number: ZTEG00000001\n"
              "Type: F609\nSerial number: ZTEG00000002\n")
    assert onu_report.registration_block(detail, "1/2/3", 5) == \
        onu_report.NOT_REPORTED


def test_registration_block_identik_berulang_sah():
    detail = ("Type: F609\nSerial number: ZTEG00000001\n"
              "Type: F609\nSerial number: ZTEG00000001\n")
    assert "sn ZTEG00000001" in onu_report.registration_block(
        detail, "1/2/3", 5)
