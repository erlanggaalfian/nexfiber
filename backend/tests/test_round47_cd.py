"""Putaran 47 area C (job/worker) + D (integrasi device).

Fokus pengunci:
- baris SNMP rusak menjadi DriverError, not galat internal yang
  menembus isolasi fase;
- upsert Management IP statis konvergen terhadap bentuk parser;
- reuse PortMapping sadar protokol;
- genieacs_device_id hasil resolusi ter-commit deterministik;
- payload worker TR-069 bertipe salah menjadi ValidationAppError
  permanen, not ValueError/TypeError/AttributeError yang di-retry;
- perintah kosong dan kredensial korup terklasifikasi permanen;
- interval sampler rusak jatuh ke default terjepit;
- cache faults GenieACS is not menyembunyikan kegagalan NBI;
- sisa F7: semua kind ACS is rejected after profil dilepas kecuali
  delete-device, dan akuntansi VLAN PPP dua arah.
"""

from types import SimpleNamespace

import pytest

from app.core.exceptions import DriverError, ValidationAppError
from app.core.security import encrypt_secret
from app.drivers.errors import CommandValidationError
from app.drivers.transport.snmp import SnmpTransport
from app.drivers.zte_c320 import ZteC320Driver
from app.drivers.zte_onu_actions import build_mgmt_ip_host_upsert
from app.models.olt import Olt
from app.services import genieacs_service as acs
from app.services import onu_traffic_history_service as traffic_history
from app.services import tr069_service as tr069
from app.worker.main import PERMANENT_ERRORS


# ------------------------------------------------------------------ SNMP

class _FakeOid:
    def __init__(self, text):
        self._text = text

    def __str__(self):
        return self._text


def _fake_snmp_engine(monkeypatch):
    class FakeDispatcher:
        def closeDispatcher(self):
            pass

    class FakeEngine:
        def __init__(self):
            self.transportDispatcher = FakeDispatcher()

    monkeypatch.setattr(
        "app.drivers.transport.snmp.SnmpEngine", FakeEngine)
    monkeypatch.setattr(
        "app.drivers.transport.snmp.UdpTransportTarget",
        lambda *_a, **_k: None)


@pytest.mark.parametrize("var_binds", [
    [[("1.3.6.1.2.1.1.1.1",)]],
    [[123]],
    [[{"oid": "1.3.6.1.2.1.1.1.1"}]],
    [123],
])
async def test_bulkwalk_baris_rusak_driver_error(monkeypatch, var_binds):
    _fake_snmp_engine(monkeypatch)

    async def fake_bulk(*_a, **_k):
        return (None, 0, 0, var_binds)

    monkeypatch.setattr("app.drivers.transport.snmp.bulkCmd", fake_bulk)
    transport = SnmpTransport("192.0.2.1", "public", 161)
    with pytest.raises(DriverError):
        await transport.bulkwalk("1.3.6.1.2.1.1.1")


async def test_snmp_v1_baris_kosong_driver_error(monkeypatch):
    _fake_snmp_engine(monkeypatch)

    async def fake_next(*_a, **_k):
        return (None, 0, 0, [[]])

    monkeypatch.setattr("app.drivers.transport.snmp.nextCmd", fake_next)
    transport = SnmpTransport("192.0.2.1", "public", 161, "1")
    with pytest.raises(DriverError):
        await transport.bulkwalk("1.3.6.1.2.1.1.1")


# ------------------------------------------------------- Management IP statis

def test_mgmt_static_upsert_sudah_sesuai_tanpa_perintah():
    iface_state = {
        "tcont": {2: "PROF"},
        "gemport_tcont": {2: 2},
        "gemport_downstream": {2: "PROF"},
        "service_port": {2: {"vport": 2, "user_vlan": 100, "vlan": 100}},
    }
    mng_state = {
        "flow_switch": {2: "switch_0/1"},
        "flow_mode": {2: "tag-filter vlan-filter untag-filter discard"},
        "flow_pri_vlan": {2: [(2, 100)]},
        "gemport_flow": {2: 2},
        "switchport_bind_iphost": {2: "switch_0/1"},
        "vlan_filter_mode": {
            2: "tag-filter vlan-filter untag-filter discard"},
        "vlan_filter": {2: [(2, 100)]},
        "ip_host": {2: {"mode": "static", "ip": "192.168.100.10",
                        "mask": "255.255.255.0",
                        "gateway": "192.168.100.1", "dns": None}},
        "security_mgmt": {1: "discard", 2: "discard"},
    }
    assert build_mgmt_ip_host_upsert(
        1, 1, 5, mode="static", vlan=100, ip="192.168.100.10",
        netmask="255.255.255.0", gateway="192.168.100.1", profile="PROF",
        wan_remote=False, iface_state=iface_state,
        mng_state=mng_state) == []

    mng_state["ip_host"][2]["dns"] = "8.8.8.8"
    cmds = build_mgmt_ip_host_upsert(
        1, 1, 5, mode="static", vlan=100, ip="192.168.100.10",
        netmask="255.255.255.0", gateway="192.168.100.1", profile="PROF",
        wan_remote=False, iface_state=iface_state, mng_state=mng_state)
    assert "ip-host 2 ip 192.168.100.10 mask 255.255.255.0 gateway 192.168.100.1" in cmds


# ------------------------------------------------------------ PortMapping

_WAN = ("InternetGatewayDevice.WANDevice.1.WANConnectionDevice.1"
        ".WANPPPConnection.1")


def _pm_tree(pms: dict[str, dict]) -> dict:
    def v(x):
        return {"_value": x}

    return {"InternetGatewayDevice": {"WANDevice": {"1": {
        "WANConnectionDevice": {"1": {"WANPPPConnection": {"1": {
            "Name": v("Internet"),
            "PortMapping": {
                idx: {k: v(val) for k, val in pm.items()}
                for idx, pm in pms.items()},
        }}}},
    }}}}


class _PortMappingClient:
    def __init__(self, trees):
        self.trees = trees
        self.get_calls = 0
        self.add_calls = 0
        self.set_calls: list[dict] = []

    async def get_device(self, _device_id, **_kw):
        tree = self.trees[min(self.get_calls, len(self.trees) - 1)]
        self.get_calls += 1
        if getattr(self, "_refreshed", False):
            import copy

            tree = copy.deepcopy(tree)
            pms = tree["InternetGatewayDevice"]["WANDevice"]["1"][
                "WANConnectionDevice"]["1"]["WANPPPConnection"]["1"][
                "PortMapping"]
            for node in pms.values():
                for key, val in (("ExternalPort", 0),
                                 ("InternalClient", ""),
                                 ("InternalPort", 0),
                                 ("PortMappingProtocol", "")):
                    node.setdefault(key, {"_value": val})
        return tree

    async def refresh(self, _device_id, _path, timeout=15.0):
        # Refresh memuat parameter yang absen dengan nilai bawaan
        # kosong pada pohon berikutnya (putaran 110).
        self._refreshed = True
        return False

    async def add_object(self, _device_id, _path):
        self.add_calls += 1
        return False

    async def set_params(self, _device_id, params, timeout=10.0):
        self.set_calls.append(params)
        return False


async def test_add_port_mapping_protokol_berbeda_tidak_pakai_ulang():
    before = _pm_tree({"1": {
        "ExternalPort": 8080, "PortMappingProtocol": "TCP",
        "InternalClient": "192.168.1.10", "InternalPort": 80}})
    after = _pm_tree({
        "1": {"ExternalPort": 8080, "PortMappingProtocol": "TCP",
              "InternalClient": "192.168.1.10", "InternalPort": 80},
        "2": {}})
    client = _PortMappingClient([before, after])
    res = await acs.add_port_mapping(client, "d1", _WAN, {
        "enabled": True, "external_port": 8080, "internal_port": 53,
        "internal_client": "192.168.1.20", "protocol": "UDP"})
    assert client.add_calls == 1
    assert res["failed"] == []
    assert all(f"{_WAN}.PortMapping.2." in path
               for call in client.set_calls for path in call)


async def test_add_port_mapping_retry_protokol_sama_pakai_ulang():
    tree = _pm_tree({"1": {
        "ExternalPort": 8080, "PortMappingProtocol": "tcp"}})
    client = _PortMappingClient([tree])
    res = await acs.add_port_mapping(client, "d1", _WAN, {
        "enabled": True, "external_port": 8080, "internal_port": 80,
        "internal_client": "192.168.1.10", "protocol": "TCP"})
    assert client.add_calls == 0
    assert res["failed"] == []
    assert all(f"{_WAN}.PortMapping.1." in path
               for call in client.set_calls for path in call)

    empty_client = _PortMappingClient([_pm_tree({"1": {}})])
    await acs.add_port_mapping(empty_client, "d1", _WAN, {
        "enabled": True, "external_port": 8080, "internal_port": 80,
        "internal_client": "192.168.1.10", "protocol": "UDP"})
    assert empty_client.add_calls == 0


# ------------------------------------------------------------- E-01 device id

class _CommitDb:
    def __init__(self):
        self.commits = 0

    async def commit(self):
        self.commits += 1

    async def scalar(self, stmt):
        # Cek pemegang aktif device (putaran 274): device
        # bebas, binding boleh disimpan. Hitungan ambiguitas
        # global penjaga kepemilikan (putaran 316): tepat satu.
        return 1 if "count" in str(stmt).lower() else None


class _ResolveClient:
    def __init__(self, found):
        self.found = found

    async def find_device_id(self, _serial, _mgmt_ip=None, **_kw):
        return self.found

    async def get_device(self, device_id, **_kw):
        return {"_id": device_id}

    def serial_matches(self, _serial, _raw):
        return True

    def ip_matches(self, _mgmt_ip, _raw):
        return False


async def test_resolve_device_raw_commit_id_baru_dan_tidak_ulang(monkeypatch):
    async def fake_client(_db):
        return _ResolveClient("DEV1")

    monkeypatch.setattr(tr069, "_client", fake_client)
    db = _CommitDb()
    onu = SimpleNamespace(id=7, serial_number="ZTE123",
                          ip_address="10.0.0.5", genieacs_device_id=None)
    _client, device_id, _raw = await tr069._resolve_device_raw(db, onu)
    assert device_id == "DEV1"
    assert onu.genieacs_device_id == "DEV1"
    assert db.commits == 1

    await tr069._resolve_device_raw(db, onu)
    assert db.commits == 1


async def test_resolve_device_raw_id_panjang_tidak_disimpan(monkeypatch):
    # Lebar kolom naik ke 255 pada putaran 304 B1; id yang
    # masih melewati lebar kolom tetap tidak disimpan.
    long_id = "X" * 256

    async def fake_client(_db):
        return _ResolveClient(long_id)

    monkeypatch.setattr(tr069, "_client", fake_client)
    db = _CommitDb()
    onu = SimpleNamespace(id=7, serial_number="ZTE123",
                          ip_address="10.0.0.5", genieacs_device_id=None)
    _client, device_id, _raw = await tr069._resolve_device_raw(db, onu)
    assert device_id == long_id
    assert onu.genieacs_device_id is None
    assert db.commits == 0


# ---------------------------------------------------------- payload worker

def test_payload_int_worker_ketat():
    assert tr069._payload_int("3", "wlan_index", 1, 32) == 3
    assert tr069._payload_int(3, "wlan_index", 1, 32) == 3
    for bad in (True, 1.5, "abc", 0, 33, None, [], {}):
        with pytest.raises(ValidationAppError):
            tr069._payload_int(bad, "wlan_index", 1, 32)
    assert ValidationAppError in PERMANENT_ERRORS


class _AcsDb:
    def __init__(self, onu):
        self.onu = onu
        self.commits = 0

    async def get(self, _model, _id):
        return self.onu

    async def scalar(self, stmt):
        # Penjaga kepemilikan device (putaran 316): tidak ada
        # pemegang lain, ambiguitas global tepat satu ONU.
        return 1 if "count" in str(stmt).lower() else None

    async def commit(self):
        self.commits += 1


def _acs_onu(**overrides):
    data = {
        "id": 7, "olt_id": 3, "deleted_at": None,
        "config_method": "tr069", "serial_number": "ZTE123",
        "genieacs_device_id": "dev1", "status": "online",
        "rx_power_dbm": -20.0, "onu_mode": None, "wan_mode": None,
        "wan_vlan": None, "wan_ip_address": None,
        "pppoe_username": None, "pppoe_password_enc": None,
    }
    data.update(overrides)
    return SimpleNamespace(**data)


def _acs_job(job_type, payload):
    return SimpleNamespace(job_type=job_type, onu_id=7, id=5,
                           created_by=1, payload=payload)


class _RecordingAcsClient:
    def __init__(self):
        self.calls: list[str] = []

    async def set_params(self, _device_id, _params, timeout=10.0):
        self.calls.append("set_params")
        return False

    async def refresh(self, _device_id, _path=""):
        self.calls.append("refresh")
        return False

    async def refresh_interfaces(self, _device_id):
        self.calls.append("refresh_interfaces")
        return False

    async def reboot(self, _device_id):
        self.calls.append("reboot")
        return False

    async def factory_reset(self, _device_id):
        self.calls.append("factory_reset")
        return False


async def _run_acs_with_client(monkeypatch, client, job, onu=None):
    onu = onu or _acs_onu()

    async def fake_resolve(_db, _onu, **_kw):  # putaran 295: terima job fencing
        return client, "dev1"

    async def fake_record(*_a, **_kw):
        return None

    monkeypatch.setattr(tr069, "_resolve_device", fake_resolve)
    monkeypatch.setattr(tr069, "_record_acs", fake_record)
    return await tr069.run_acs_action(_AcsDb(onu), job)


async def test_run_acs_action_wlan_index_rusak_validation(monkeypatch):
    client = _RecordingAcsClient()
    job = _acs_job("tr069_set_params", {
        "section": "wlan", "wlan_index": "abc",
        "fields": {"ssid": "Rumah"}})
    with pytest.raises(ValidationAppError):
        await _run_acs_with_client(monkeypatch, client, job)
    assert client.calls == []


async def test_run_acs_action_refresh_paths_rusak_validation(monkeypatch):
    client = _RecordingAcsClient()
    job = _acs_job("tr069_refresh", {"paths": [123]})
    with pytest.raises(ValidationAppError):
        await _run_acs_with_client(monkeypatch, client, job)
    assert client.calls == []

    job = _acs_job("tr069_refresh", {"paths": "InternetGatewayDevice.DeviceInfo"})
    with pytest.raises(ValidationAppError):
        await _run_acs_with_client(monkeypatch, client, job)
    assert client.calls == []


async def test_run_acs_action_fields_bukan_objek_validation(monkeypatch):
    client = _RecordingAcsClient()
    job = _acs_job("tr069_set_params", {
        "section": "port_forward", "fields": "rusak"})
    with pytest.raises(ValidationAppError):
        await _run_acs_with_client(monkeypatch, client, job)
    assert client.calls == []


async def test_generic_items_rusak_worker_acs_error():
    class Client:
        async def set_params(self, *_a, **_kw):
            raise AssertionError("set_params is not boleh terpanggil")

    with pytest.raises(acs.AcsError):
        await acs.edit_generic_params(Client(), "d1", ["bukan-objek"])
    with pytest.raises(acs.AcsError):
        await acs.edit_generic_params(Client(), "d1", "bukan-daftar")


async def test_run_tr069_push_profile_id_rusak_validation(monkeypatch):
    monkeypatch.setattr(tr069.app_settings, "allow_write_commands", True)
    onu = _acs_onu()
    pon = SimpleNamespace(slot=1, port=1)

    async def fake_load(_db, _job):
        return onu, pon

    monkeypatch.setattr(tr069, "_load_onu_pon", fake_load)
    job = _acs_job("tr069_push", {"profile_id": "abc"})
    with pytest.raises(ValidationAppError):
        await tr069.run_tr069_push(_AcsDb(onu), job, SimpleNamespace())


async def test_run_wan_mode_vlan_bool_validation_tanpa_device():
    class Client:
        async def get_device(self, _device_id, **_kw):
            raise AssertionError("get_device is not boleh terpanggil")

    with pytest.raises(ValidationAppError):
        await tr069._run_wan_mode(
            _CommitDb(), _acs_onu(), Client(), "dev1",
            {"onu_mode": "bridging", "wan_mode": "bridging",
             "wan_vlan": True})


# ------------------------------------------------------ klasifikasi permanen

async def test_run_onu_commands_kosong_command_validation():
    driver = ZteC320Driver("192.0.2.44", "u", "p", "ssh", 22, "c", 161)
    with pytest.raises(CommandValidationError):
        await driver.run_onu_commands([])
    assert CommandValidationError in PERMANENT_ERRORS


def test_build_driver_kredensial_rusak_validation():
    from app.drivers.factory import build_driver

    olt = Olt(name="r47", host="192.0.2.9", vendor="zte", model="C320",
              cli_username="oper", cli_password_enc=b"rusak",
              snmp_community_enc=encrypt_secret("komunitas"),
              cli_enable_password_enc=None, owner_id=1, pon_port_count=8)
    with pytest.raises(ValidationAppError) as exc:
        build_driver(olt)
    assert "could not be decrypted" in exc.value.message
    assert "rusak" not in exc.value.message


def test_secret_changed_ciphertext_rusak_dianggap_berubah():
    from app.services.olt_service import _secret_changed

    olt = SimpleNamespace(cli_password_enc=b"rusak")
    assert _secret_changed(olt, "cli_password", "baru") is True


def test_traffic_interval_rusak_jatuh_default_dan_jepit():
    interval = traffic_history.traffic_interval_minutes
    assert interval({}) == 5
    assert interval({"traffic_sample_minutes": "21"}) == 21
    assert interval({"traffic_sample_minutes": "abc"}) == 5
    assert interval({"traffic_sample_minutes": True}) == 5
    assert interval({"traffic_sample_minutes": 21.9}) == 5
    assert interval({"traffic_sample_minutes": 0}) == 1
    assert interval({"traffic_sample_minutes": 90}) == 60


# --------------------------------------------------------------- cache faults

async def test_faults_cache_ttl_dan_gagal_tidak_dicache(monkeypatch):
    client = acs.GenieAcsClient("http://acs47.test")
    calls: list[str] = []

    async def fake_request(_method, path, _body=None, timeout=10.0):
        calls.append(path)
        if len(calls) == 1:
            raise acs.AcsError("NBI down", transient=True)
        return [{"_id": "f1"}]

    monkeypatch.setattr(client, "_request", fake_request)
    with pytest.raises(acs.AcsError):
        await client.faults(50)
    assert await client.faults(50) == [{"_id": "f1"}]
    assert await client.faults(50) == [{"_id": "f1"}]
    assert len(calls) == 2
    # Putaran 190: cache menyimpan himpunan lengkap hasil
    # paginasi, jadi limit lebih besar dilayani cache yang sama
    # tanpa download ulang (kontrak lama download ulang).
    assert await client.faults(1000) == [{"_id": "f1"}]
    assert len(calls) == 2


# ------------------------------------------------------------------ sisa F7

@pytest.mark.parametrize("job_type,payload", [
    ("tr069_reboot", {}),
    ("tr069_factory_reset", {}),
    ("tr069_refresh", {"paths": ["InternetGatewayDevice.DeviceInfo"]}),
    ("tr069_set_params", {"section": "wlan", "fields": {"ssid": "x"}}),
])
async def test_run_acs_action_kind_lain_ditolak_sesudah_lepas_profil(
        monkeypatch, job_type, payload):
    client = _RecordingAcsClient()
    onu = _acs_onu(config_method="omci")
    with pytest.raises(ValidationAppError):
        await _run_acs_with_client(
            monkeypatch, client, _acs_job(job_type, payload), onu)
    assert client.calls == []


async def test_delete_device_tetap_boleh_sesudah_lepas_profil(monkeypatch):
    onu = _acs_onu(config_method="omci")

    class Client:
        def __init__(self):
            self.deleted: list[str] = []

        async def get_device(self, device_id, **_kw):
            return {"_id": device_id}

        def serial_matches(self, _serial, _raw):
            return True

        def ip_matches(self, _mgmt_ip, _raw):
            return False

        async def delete_device(self, device_id):
            self.deleted.append(device_id)
            return {}

    client = Client()

    async def fake_client(_db):
        return client

    async def fake_record(*_a, **_kw):
        return None

    monkeypatch.setattr(tr069, "_client", fake_client)
    monkeypatch.setattr(tr069, "_record_acs", fake_record)
    result = await tr069.run_acs_action(
        _AcsDb(onu), _acs_job("tr069_delete_device", {}))
    assert client.deleted == ["dev1"]
    assert onu.genieacs_device_id is None
    assert "deleted" in result["message"]


async def test_vlan_ppp_native_gagal_xhw_berhasil_tetap_terkirim():
    class Client:
        async def set_params(self, _device_id, params, timeout=10.0):
            if any(p.endswith(".VLANID") for p in params):
                raise acs.AcsError("VLANID is not didukung")
            return False

    res = await acs.edit_ppp_params(Client(), "d1", {"vlan": 200}, _WAN)
    assert "vlan" in res["sent"]
    assert "vlan" not in res["failed"]


async def test_vlan_ppp_bool_dan_di_luar_rentang_tidak_terkirim():
    class Client:
        def __init__(self):
            self.calls: list[dict] = []

        async def set_params(self, _device_id, params, timeout=10.0):
            self.calls.append(params)
            return False

    for bad in (True, 6.9, 0, 4095, 5000):
        client = Client()
        res = await acs.edit_ppp_params(client, "d1", {"vlan": bad}, _WAN)
        assert res["failed"] == ["vlan"]
        assert client.calls == []


async def test_vlan_ip_di_luar_rentang_gagal_field_lain_terkirim():
    class Client:
        def __init__(self):
            self.calls: list[dict] = []

        async def set_params(self, _device_id, params, timeout=10.0):
            self.calls.append(params)
            return False

    client = Client()
    base = _WAN.replace("WANPPPConnection.1", "WANIPConnection.1")
    res = await acs.edit_ip_params(
        client, "d1", {"vlan": 5000, "enable": True}, base)
    assert res["failed"] == ["vlan"]
    assert res["sent"] == ["enable"]
    assert all("X_HW_VLAN" not in path
               for call in client.calls for path in call)


async def test_worker_payload_id_rusak_validation_tanpa_db_target(monkeypatch):
    from app.services import speed_profile_service, vlan_service

    class Db:
        def __init__(self):
            self.get_calls = 0

        async def get(self, *_a):
            self.get_calls += 1
            raise AssertionError("db.get target is not boleh terpanggil")

    db = Db()
    with pytest.raises(ValidationAppError):
        await vlan_service._load(
            db, SimpleNamespace(payload={"vlan_db_id": True}))
    assert db.get_calls == 0

    monkeypatch.setattr(
        speed_profile_service, "ensure_writes_allowed", lambda: None)
    with pytest.raises(ValidationAppError):
        await speed_profile_service.push_to_olt(
            db, SimpleNamespace(payload={"speed_profile_id": "abc"}),
            SimpleNamespace())
    assert db.get_calls == 0


async def test_worker_onu_payload_id_rusak_validation(monkeypatch):
    from app.services import onu_service

    monkeypatch.setattr(onu_service, "ensure_writes_allowed", lambda: None)
    onu = SimpleNamespace(id=7, olt_id=3, onu_index=1, vlan_id=None,
                          deleted_at=None)
    pon = SimpleNamespace(slot=1, port=1)

    async def fake_load_positioned(_db, _job):
        return onu, pon

    monkeypatch.setattr(onu_service, "_load_positioned", fake_load_positioned)

    class Db:
        async def get(self, *_a):
            raise AssertionError("db.get target is not boleh terpanggil")

    class Driver:
        async def modify(self, _req):
            raise AssertionError("driver is not boleh terpanggil")

        async def set_onu_vlan(self, *_a):
            raise AssertionError("driver is not boleh terpanggil")

    with pytest.raises(ValidationAppError):
        await onu_service.apply_speed_profile(
            Db(), SimpleNamespace(payload={}), Driver())
    with pytest.raises(ValidationAppError):
        await onu_service.set_onu_vlan(
            Db(), SimpleNamespace(payload={"vlan_id": True}), Driver())


async def test_delete_onu_alasan_rusak_validation_sebelum_driver(monkeypatch):
    from app.services import onu_service

    monkeypatch.setattr(onu_service, "ensure_writes_allowed", lambda: None)
    onu = SimpleNamespace(id=7, olt_id=3, onu_index=1, deleted_at=None)

    class Db:
        async def get(self, *_a):
            return onu

        async def execute(self, _stmt):
            # Cek idempoten deleted_at saja (putaran 594).
            return SimpleNamespace(first=lambda: (None,))

    class Driver:
        async def delete(self, *_a):
            raise AssertionError("driver is not boleh terpanggil")

    job = SimpleNamespace(onu_id=7, payload={"reason": "tidak-dikenal"})
    with pytest.raises(ValidationAppError):
        await onu_service.delete_onu(Db(), job, Driver())


async def test_push_port_config_payload_rusak_validation(monkeypatch):
    from app.services import olt_service

    monkeypatch.setattr(olt_service, "ensure_writes_allowed", lambda: None)

    class Driver:
        async def set_port_config(self, *_a):
            raise AssertionError("driver is not boleh terpanggil")

    job = SimpleNamespace(payload={"port": 123, "auto_nego": True})
    with pytest.raises(ValidationAppError):
        await olt_service.push_port_config(SimpleNamespace(), job, Driver())

    job = SimpleNamespace(payload={"port": "gei_1/1/1", "auto_nego": "false"})
    with pytest.raises(ValidationAppError):
        await olt_service.push_port_config(SimpleNamespace(), job, Driver())


async def test_run_onu_mode_job_payload_bukan_objek_validation(monkeypatch):
    from app.services import onu_action_service as oas

    class Db:
        async def get(self, *_a):
            return SimpleNamespace(id=1)

        async def execute(self, *_a, **_kw):
            # Aktor lima kolom load_actor (putaran 593).
            row = (1, "admin", None, None, True)
            return SimpleNamespace(first=lambda: row)

    async def fake_run_action(*_a, **_kw):
        raise AssertionError("run_action is not boleh terpanggil")

    monkeypatch.setattr(oas, "run_action", fake_run_action)
    job = SimpleNamespace(created_by=1, onu_id=7, payload="rusak")
    with pytest.raises(ValidationAppError):
        await oas.run_onu_mode_job(Db(), job, SimpleNamespace())


async def test_vlan_ppp_keduanya_gagal_masuk_failed():
    class Client:
        async def set_params(self, _device_id, params, timeout=10.0):
            if any(p.endswith((".X_HW_VLAN", ".VLANID")) for p in params):
                raise acs.AcsError("VLAN is not didukung")
            return False

    res = await acs.edit_ppp_params(Client(), "d1", {"vlan": 200}, _WAN)
    assert res["failed"] == ["vlan"]
    assert "vlan" not in res["sent"]
