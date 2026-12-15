"""Tes putaran 291 (rotasi C job/worker + D integrasi perangkat).

D291-1: payload job TR-069 disensor untuk semua pembaca JobOut,
termasuk manager (kata sandi SIP/web/CLI write-only di panel
sebelumnya bocor lewat payload ke manager lain dalam scope).
D291-2: binding ACS dari kandidat PPPoE basi tidak dipersist
panel dan cabang percaya id tersimpan menolak konflik PPPoE
terbukti.
D291-3: id tersimpan cocok-serial dibandingkan dengan record
terbaru hasil pencarian serial.
D291-4: _match_devices tidak mengatribusikan dua device ke
satu ONU (serial + cadangan IP).
D291-5: kegagalan/antre refresh sesudah set-params dicatat
jujur di pesan dan result job.
D291-6: penjaga IP statis generic mengenal VLANID/VLANEnable
dan domain suffix generic (SSID/Channel/IP) dinilai di pintu
masuk.
D291-7: rentang/enum section dan field identitas wajib aksi
buat (port_forward add, FH ACL add/update).
D291-8: Enable string "FALSE" terbaca nonaktif di pemilihan
WAN, sejajar panel.
"""
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.core.exceptions import ValidationAppError
from app.models.job import Job
from app.services import genieacs_service as acs
from app.services import job_service, tr069_service


# ---------------------------------------------------------------- D291-1

def _job291(payload, result=None):
    job = Job(job_type="tr069_set_params", status="running",
              payload=payload, result=result, olt_id=1, onu_id=2,
              created_by=1)
    job.id = 291
    job.priority = 100
    job.attempts = 1
    job.max_attempts = 3
    job.created_at = datetime.now(UTC)
    return job


def _manager():
    return SimpleNamespace(id=9, role="admin")


def test_d291_1_manager_tidak_membaca_rahasia_payload():
    payload = {
        "section": "security",
        "fields": {"sip_password": "rahasia-sip",
                   "cli_password": "rahasia-cli",
                   "web_admin_password": "rahasia-web",
                   "ssh_enable": True},
        "pppoe_password": "rahasia-pppoe",
        "items": [{"path": "InternetGatewayDevice.LANDevice.1"
                           ".WLANConfiguration.1.PreSharedKey.1"
                           ".KeyPassphrase",
                   "value": "rahasia-wifi", "type": "xsd:string"}],
    }
    out = job_service.redact_job(_job291(payload), _manager())
    assert out.payload["fields"]["sip_password"] is None
    assert out.payload["fields"]["cli_password"] is None
    assert out.payload["fields"]["web_admin_password"] is None
    assert out.payload["pppoe_password"] is None
    assert out.payload["items"][0]["value"] is None
    # Struktur dan field bukan rahasia tetap utuh.
    assert out.payload["fields"]["ssh_enable"] is True
    assert out.payload["section"] == "security"


def test_d291_1_manager_tetap_melihat_running_config_result():
    # Keputusan pemilik: config utuh untuk manager tetap berlaku;
    # yang ditutup hanya rahasia payload.
    job = _job291({}, {"running_config": "isi-config"})
    job.job_type = "refresh_onu_detail"
    out = job_service.redact_job(job, _manager())
    assert out.result["running_config"] == "isi-config"


# ---------------------------------------------------------------- D291-8

def test_d291_8_bentuk_enable_false():
    for value in (False, 0, 0.0, "0", "false", "False", "FALSE",
                  " false ", "FaLsE"):
        assert tr069_service._wan_enable_is_false(value), value
    for value in (True, 1, "1", "true", "TRUE", None, "", "banana"):
        assert not tr069_service._wan_enable_is_false(value), value


def _leaf(value):
    return {"_value": value}


def _wan_node(enable, status="Connected", name="INTERNET"):
    return {"Enable": _leaf(enable),
            "ConnectionStatus": _leaf(status),
            "Name": _leaf(name)}


def test_d291_8_pick_melewati_ppp_false_besar():
    entries = [
        {"node": _wan_node("FALSE"), "path": "ppp.1"},
        {"node": _wan_node(True), "path": "ppp.2"},
    ]
    picked = tr069_service._pick_internet_wan_entry(entries)
    assert picked["path"] == "ppp.2"


# ---------------------------------------------------------------- D291-4

def _device(device_id, serial, host):
    return {
        "_id": device_id,
        "InternetGatewayDevice": {
            "DeviceInfo": {"SerialNumber": _leaf(serial)},
            "ManagementServer": {
                "ConnectionRequestURL": _leaf(f"http://{host}:7547/")},
        },
    }


class _Scalars:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return self._rows


class _Result:
    def __init__(self, rows):
        self._rows = rows

    def scalars(self):
        return _Scalars(self._rows)


class _FakeDb:
    def __init__(self, onus):
        self._onus = onus

    async def execute(self, _stmt):
        return _Result(self._onus)


def _onu291(**over):
    base = dict(id=1, serial_number="SERA", ip_address="10.0.0.5",
                name="A", config_method="tr069", olt_id=1,
                genieacs_device_id=None, pppoe_username="cust-a",
                wan_mode="pppoe", wan_vlan=100, wan_ip_address=None)
    base.update(over)
    return SimpleNamespace(**base)


@pytest.mark.asyncio
async def test_d291_4_satu_onu_satu_device():
    onu_a = _onu291()
    onu_b = _onu291(id=2, serial_number="SERX", ip_address="10.0.0.9",
                    name="B")
    devices = [
        _device("D1", "SERA", "10.0.0.6"),   # device A cocok serial
        _device("D2", "SERB", "10.0.0.5"),   # CPE asing di IP A
        _device("D3", "SERZ", "10.0.0.9"),   # F660 B lewat IP saja
    ]
    user = SimpleNamespace(id=1, role="superadmin", admin_id=None)
    matched = await tr069_service._match_devices(
        _FakeDb([onu_a, onu_b]), user, devices)
    assert matched["SERA"] is onu_a
    # D2 tidak teratribusi ke A lewat cadangan IP.
    assert "SERB" not in matched
    # Cadangan IP tetap bekerja untuk ONU tanpa device serial.
    assert matched["SERZ"] is onu_b


# ------------------------------------------------------- D291-2 / D291-3

def _raw(serial=None, username=None, host=None):
    igd = {"DeviceInfo": {}, "ManagementServer": {},
           "WANDevice": {"1": {"WANConnectionDevice": {"1": {
               "WANPPPConnection": {"1": {}}}}}}}
    if serial is not None:
        igd["DeviceInfo"]["SerialNumber"] = _leaf(serial)
    if host is not None:
        igd["ManagementServer"]["ConnectionRequestURL"] = _leaf(
            f"http://{host}:7547/")
    if username is not None:
        igd["WANDevice"]["1"]["WANConnectionDevice"]["1"][
            "WANPPPConnection"]["1"]["Username"] = _leaf(username)
    return {"InternetGatewayDevice": igd}


def _client(get_map, find_result=None, find_exc=None):
    client = acs.GenieAcsClient("http://127.0.0.1:7557")

    async def fake_get(device_id, timeout=None, projection=None):
        value = get_map.get(device_id)
        if callable(value):
            return value()
        return value

    async def fake_find(serial, mgmt_ip=None, pppoe_username=None,
                        budget_s=None, allow_stale_refresh=True):
        if find_exc is not None:
            raise find_exc
        return find_result

    client.get_device = fake_get
    client.find_device_id = fake_find
    return client


@pytest.mark.asyncio
async def test_d291_3_record_serial_terbaru_menang():
    onu = _onu291(serial_number="SER1", genieacs_device_id="OLD")
    client = _client(
        {"OLD": _raw(serial="SER1"), "NEW": _raw(serial="SER1")},
        find_result="NEW")
    device_id, _raw_out = await tr069_service._verified_device(
        client, onu, "10.0.0.5")
    assert device_id == "NEW"


@pytest.mark.asyncio
async def test_d291_3_pencarian_gagal_id_tersimpan_bertahan():
    onu = _onu291(serial_number="SER1", genieacs_device_id="OLD")
    client = _client(
        {"OLD": _raw(serial="SER1")},
        find_exc=acs.AcsError("NBI down", transient=True))
    device_id, _raw_out = await tr069_service._verified_device(
        client, onu, "10.0.0.5")
    assert device_id == "OLD"


@pytest.mark.asyncio
async def test_d291_2_konflik_pppoe_terbukti_menolak_id_tersimpan():
    # Serial pabrik tidak cocok, IP tidak cocok: cabang percaya.
    # Pencarian menemukan konflik bersih (found None) dan pohon
    # segar sesudahnya memuat username pelanggan lain.
    onu = _onu291(serial_number="SER1", genieacs_device_id="OLD",
                  pppoe_username="cust-a")
    reads = {"n": 0}

    def old_raw():
        reads["n"] += 1
        if reads["n"] == 1:
            return _raw(serial="SERLAIN", username="cust-a")
        return _raw(serial="SERLAIN", username="cust-b")

    client = _client({"OLD": old_raw}, find_result=None)
    device_id, raw_out = await tr069_service._verified_device(
        client, onu, "10.0.0.5")
    assert device_id is None
    assert raw_out is None


@pytest.mark.asyncio
async def test_d291_2_tanpa_konflik_id_tersimpan_bertahan():
    # CPE offline: pohon segar tetap memuat username ONU ini,
    # id tersimpan tetap dipercaya (jalur F660 tidak regresi).
    onu = _onu291(serial_number="SER1", genieacs_device_id="OLD",
                  pppoe_username="cust-a")
    client = _client(
        {"OLD": _raw(serial="SERLAIN", username="cust-a")},
        find_result=None)
    device_id, _raw_out = await tr069_service._verified_device(
        client, onu, "10.0.0.5")
    assert device_id == "OLD"


class _PanelDb:
    def __init__(self, onu):
        self._onu = onu
        self.updates = 0
        self.commits = 0

    async def get(self, _model, _id):
        return None

    async def commit(self):
        self.commits += 1

    async def execute(self, _stmt):
        self.updates += 1
        return SimpleNamespace(rowcount=1)

    async def scalar(self, stmt):
        # Penjaga kepemilikan device putaran 316: probe
        # pemegang binding menjawab tidak ada pemegang lain,
        # hitungan ambiguitas global menjawab tepat satu ONU.
        return 1 if "count" in str(stmt).lower() else None


async def _panel_persist(monkeypatch, raw):
    onu = _onu291(id=5, serial_number="SER1", tr069_profile_id=None,
                  ip_address="10.0.0.5")
    db = _PanelDb(onu)

    async def fake_scoped(_db, _onu_id, _user):
        return onu

    async def fake_client(_db):
        client = acs.GenieAcsClient("http://127.0.0.1:7557")

        async def fake_get(device_id, timeout=None, projection=None):
            return raw

        client.get_device = fake_get
        return client

    async def fake_verified(_client, _onu, _ip, **_kw):
        return "DEV9", raw

    async def fake_mgmt_ip(_db, _onu):
        return "10.0.0.5"

    async def fake_lock(_db, _device_id):
        return True

    async def fake_holder(_db, _device_id, _exclude):
        return None

    monkeypatch.setattr(tr069_service, "_scoped_onu", fake_scoped)
    monkeypatch.setattr(tr069_service, "_client", fake_client)
    monkeypatch.setattr(tr069_service, "_verified_device", fake_verified)
    monkeypatch.setattr(tr069_service, "_onu_mgmt_ip", fake_mgmt_ip)
    monkeypatch.setattr(tr069_service, "lock_acs_device", fake_lock)
    monkeypatch.setattr(
        tr069_service, "_active_genieacs_holder", fake_holder)
    monkeypatch.setattr(
        tr069_service, "require_manager", lambda _user: None)
    await tr069_service.onu_detail(db, 5, _manager())
    return db


@pytest.mark.asyncio
async def test_d291_2_panel_tidak_mempersist_kandidat_pppoe_basi(
        monkeypatch):
    # Bukti hanya username PPPoE pohon tersimpan: tampil boleh,
    # binding permanen tidak.
    db = await _panel_persist(
        monkeypatch, _raw(serial="SERLAIN", username="cust-a"))
    assert db.updates == 0


@pytest.mark.asyncio
async def test_d291_2_panel_mempersist_bukti_serial(monkeypatch):
    db = await _panel_persist(monkeypatch, _raw(serial="SER1"))
    assert db.updates == 1


# ---------------------------------------------------------------- D291-6

@pytest.mark.asyncio
async def test_d291_6_generic_vlanid_menentukan_lingkup(monkeypatch):
    calls = []

    async def fake_holder(_db, _onu, ip, vlan, *, lock=False):
        calls.append((ip, vlan))

    monkeypatch.setattr(
        tr069_service, "_reject_static_wan_ip_holder", fake_holder)
    onu = _onu291(wan_mode="static", wan_vlan=100)
    base = ("InternetGatewayDevice.WANDevice.1.WANConnectionDevice.1"
            ".WANIPConnection.1")
    await tr069_service._reject_duplicate_static_generic(None, onu, [
        {"path": f"{base}.ExternalIPAddress", "value": "203.0.113.7"},
        {"path": f"{base}.AddressingType", "value": "Static"},
        {"path": f"{base}.VLANID", "value": 200},
    ])
    assert calls == [("203.0.113.7", 200)]


@pytest.mark.asyncio
async def test_d291_6_generic_vlanenable_false_lingkup_se_olt(
        monkeypatch):
    calls = []

    async def fake_holder(_db, _onu, ip, vlan, *, lock=False):
        calls.append((ip, vlan))

    monkeypatch.setattr(
        tr069_service, "_reject_static_wan_ip_holder", fake_holder)
    onu = _onu291(wan_mode="static", wan_vlan=100)
    base = ("InternetGatewayDevice.WANDevice.1.WANConnectionDevice.1"
            ".WANIPConnection.1")
    await tr069_service._reject_duplicate_static_generic(None, onu, [
        {"path": f"{base}.ExternalIPAddress", "value": "203.0.113.7"},
        {"path": f"{base}.VLANID", "value": 200},
        {"path": f"{base}.VLANEnable", "value": False},
    ])
    assert calls == [("203.0.113.7", None)]


def _generic(items):
    return {"section": "generic", "items": items}


def test_d291_6_domain_generic():
    wlan = ("InternetGatewayDevice.LANDevice.1.WLANConfiguration.1")
    with pytest.raises(ValidationAppError):
        tr069_service._validate_set_params(_generic([
            {"path": f"{wlan}.SSID", "value": "x" * 33,
             "type": "xsd:string"}]))
    with pytest.raises(ValidationAppError):
        tr069_service._validate_set_params(_generic([
            {"path": f"{wlan}.Channel", "value": 99999,
             "type": "xsd:unsignedInt"}]))
    wan = ("InternetGatewayDevice.WANDevice.1.WANConnectionDevice.1"
           ".WANIPConnection.1")
    with pytest.raises(ValidationAppError):
        tr069_service._validate_set_params(_generic([
            {"path": f"{wan}.ExternalIPAddress", "value": "banana",
             "type": "xsd:string"}]))
    with pytest.raises(ValidationAppError):
        tr069_service._validate_set_params(_generic([
            {"path": f"{wan}.SubnetMask", "value": "255.255.0.255",
             "type": "xsd:string"}]))
    # Nilai sah lolos.
    tr069_service._validate_set_params(_generic([
        {"path": f"{wlan}.SSID", "value": "Rumah-2.4G",
         "type": "xsd:string"},
        {"path": f"{wlan}.Channel", "value": 11,
         "type": "xsd:unsignedInt"},
        {"path": f"{wan}.ExternalIPAddress", "value": "203.0.113.7",
         "type": "xsd:string"},
    ]))


# ---------------------------------------------------------------- D291-7

def test_d291_7_rentang_dan_enum_section():
    with pytest.raises(ValidationAppError):
        tr069_service._validate_set_params(
            {"section": "wlan", "fields": {"channel": 9999}})
    with pytest.raises(ValidationAppError):
        tr069_service._validate_set_params(
            {"section": "wlan", "fields": {"tx_power": 101}})
    ppp_base = ("InternetGatewayDevice.WANDevice.1.WANConnectionDevice.1"
                ".WANPPPConnection.1")
    with pytest.raises(ValidationAppError):
        tr069_service._validate_set_params(
            {"section": "ppp", "base_path": ppp_base,
             "fields": {"max_mru": 100}})
    with pytest.raises(ValidationAppError):
        tr069_service._validate_set_params(
            {"section": "ppp", "base_path": ppp_base,
             "fields": {"connection_type": "Bogus"}})
    # Nilai sah lolos.
    tr069_service._validate_set_params(
        {"section": "wlan", "fields": {"channel": 36, "tx_power": 80}})
    tr069_service._validate_set_params(
        {"section": "ppp", "base_path": ppp_base,
         "fields": {"max_mru": 1492, "connection_type": "IP_Routed"}})


def test_d291_7_port_forward_add_wajib_identitas():
    wan_base = ("InternetGatewayDevice.WANDevice.1.WANConnectionDevice.1"
                ".WANPPPConnection.1")
    with pytest.raises(ValidationAppError):
        tr069_service._validate_set_params(
            {"section": "port_forward", "base_path": wan_base,
             "fields": {"action": "add", "external_port": 8080}})
    tr069_service._validate_set_params(
        {"section": "port_forward", "base_path": wan_base,
         "fields": {"action": "add", "external_port": 8080,
                    "internal_port": 80,
                    "internal_client": "192.168.1.50"}})


def test_d291_7_fh_acl_add_wajib_field_aturan():
    with pytest.raises(ValidationAppError):
        tr069_service._validate_set_params(
            {"section": "security_fh", "fields": {"action": "add"}})
    with pytest.raises(ValidationAppError):
        tr069_service._validate_set_params(
            {"section": "security_fh",
             "fields": {"action": "update", "index": 2}})
    tr069_service._validate_set_params(
        {"section": "security_fh",
         "fields": {"action": "add", "protocol": "TCP",
                    "interface": "WAN", "start_ip": "203.0.113.0",
                    "end_ip": "203.0.113.255"}})


# ---------------------------------------------------------------- D291-5

@pytest.mark.asyncio
async def test_d291_5_refresh_gagal_dicatat_jujur(monkeypatch):
    onu = _onu291(id=5, deleted_at=None)
    job = SimpleNamespace(
        id=77, onu_id=5, started_at=datetime.now(UTC),
        payload={"section": "wlan", "fields": {"ssid": "Baru"},
                 "wlan_index": 1},
        job_type="tr069_set_params")

    class _Db:
        async def get(self, _model, _id):
            return onu

        async def commit(self):
            pass

        async def rollback(self):
            pass

    async def fake_resolve(_db, _onu, **_kw):  # putaran 295: terima job fencing
        client = acs.GenieAcsClient("http://127.0.0.1:7557")

        async def fake_refresh(device_id, path, timeout=None):
            raise acs.AcsError("refresh gagal", transient=True)

        client.refresh = fake_refresh
        return client, "DEV1"

    async def fake_edit_wlan(_client, _device_id, _fields, _index):
        return {"sent": ["ssid"], "failed": [],
                "failed_transient": [], "queued": []}

    async def fake_record(*_a, **_kw):
        pass

    monkeypatch.setattr(tr069_service, "_resolve_device", fake_resolve)
    monkeypatch.setattr(acs, "edit_wlan_params", fake_edit_wlan)
    monkeypatch.setattr(tr069_service, "_record_acs", fake_record)
    result = await tr069_service.run_acs_action(_Db(), job)
    assert result["refresh_pending"] is True
    assert "stale" in result["message"]


# ------------------------------------------------- parser D291-9..D291-16

from app.core.exceptions import DriverError as _DriverError
from app.drivers.errors import CommandValidationError as _CVE
from app.drivers import onu_report
from app.drivers import zte_c320 as drv
from app.drivers import zte_onu_actions as za
from app.drivers.zte_c300 import ZteC300Driver

_CARDS = (
    "Rack Shelf Slot CfgType RealType Port  HardVer SoftVer         Status\n"
    "1    1     3    SMXA    SMXA     3     V1.0.0  V2.1.0          INSERVICE\n"
)
_PORT_STATUS = (
    "--------------------------------------------------------------------------------\n"
    "     Port      hybrid  Native Negotiation  Speed  Duplex Flow-   Admin      Link\n"
    "               Status  VLAN     auto       (Mbps)        Ctrl    Status\n"
    "--------------------------------------------------------------------------------\n"
    "{row}\n")
_STATUS_ROWS = {
    "gei_1/3/1": "gei_1/3/1      optical  1       enable     auto    full  disable activate   down",
    "xgei_1/3/2": "xgei_1/3/2     optical  1       disable    10000   full  disable activate   up",
    "gei_1/3/3": "gei_1/3/3      electric 1       enable     auto    full  disable activate   down",
}


def _uplink_driver(group_behavior):
    driver = object.__new__(drv.ZteC320Driver)
    driver._host = "192.0.2.9"
    driver._cli_port = 23
    driver.MAX_SLOT = 64

    class FakeCli:
        async def show(self, command: str) -> str:
            if command == "show card":
                return _CARDS
            if command.startswith("show interface port-status "):
                name = command.rsplit(" ", 1)[-1]
                row = _STATUS_ROWS.get(name)
                if row is None:
                    return "%Error 20202: Invalid input detected at '^' marker."
                return _PORT_STATUS.format(row=row)
            if command.startswith("show interface smartgroup"):
                return group_behavior(
                    int(command.rsplit("smartgroup", 1)[-1]))
            return "%Error 20202: Invalid input detected at '^' marker."

        async def send_command(self, command: str) -> str:
            return await self.show(command)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return None

    class FakeSnmp:
        async def bulkwalk(self, oid: str):
            return []

    driver._open_cli = lambda: FakeCli()
    driver._snmp = FakeSnmp()
    drv._UPLINK_NAMES_CACHE.clear()
    return driver


@pytest.mark.asyncio
async def test_d291_9_grup_timeout_menggagalkan_penemuan():
    def behavior(gid):
        if gid == 1:
            raise _DriverError("command timed out")
        return "%Code 1001: Error, no such an interface exist."

    driver = _uplink_driver(behavior)
    with pytest.raises(_DriverError):
        await driver._discover_uplinks()


@pytest.mark.asyncio
async def test_d291_9_grup_keluaran_rusak_menggagalkan_penemuan():
    driver = _uplink_driver(lambda gid: "keluaran tanpa baris state")
    with pytest.raises(_DriverError):
        await driver._discover_uplinks()


@pytest.mark.asyncio
async def test_d291_9_grup_absen_sah_tetap_absen():
    driver = _uplink_driver(
        lambda gid: "%Code 1001: Error, no such an interface exist.")
    names, groups, _found = await driver._discover_uplinks()
    assert groups == []
    assert "xgei_1/3/2" in names


class _SnmpByOid:
    def __init__(self, rows_by_oid):
        self._rows = rows_by_oid

    async def bulkwalk(self, oid: str):
        return self._rows.get(oid, [])


def _bare_driver(cls=drv.ZteC320Driver):
    driver = object.__new__(cls)
    driver._host = "192.0.2.9"
    driver._cli_port = 23
    driver.MAX_SLOT = cls.MAX_SLOT
    return driver


@pytest.mark.asyncio
async def test_d291_10_ifname_mengalahkan_ifdescr_deskripsi():
    driver = _bare_driver()
    driver._snmp = _SnmpByOid({
        drv.OID_IF_NAME: [("1.3.6.1.2.1.31.1.1.1.1.7", "xgei_1/3/2")],
        drv.OID_IF_DESCR: [("1.3.6.1.2.1.2.2.1.2.7", "Uplink utama")],
    })
    assert await driver._list_uplink_ports() == ["xgei_1/3/2"]


@pytest.mark.asyncio
async def test_d291_10_c300_ifdescr_tidak_dipakai():
    driver = _bare_driver(ZteC300Driver)
    driver._snmp = _SnmpByOid({
        drv.OID_IF_NAME: [],
        drv.OID_IF_DESCR: [("1.3.6.1.2.1.2.2.1.2.7", "gei_1/3/1")],
    })
    assert await driver._list_uplink_ports() == []


def test_d291_11_decode_vlan_bit_atas():
    assert drv.decode_service_port_vlan(100) == 100
    assert drv.decode_service_port_vlan(16484) == 100
    assert drv.decode_service_port_vlan(65636) is None
    assert drv.decode_service_port_vlan(0x8000 | 100) is None
    assert drv.decode_service_port_vlan(0x2000 | 100) is None


@pytest.mark.asyncio
async def test_d291_11_index_nilai_vlan_tidak_sepakat():
    pon = drv.encode_pon_ifindex(1, 2)
    base = drv.OID_ONU_SERVICE_PORT_VLAN

    async def run(index_vlan, value):
        driver = _bare_driver()
        driver._snmp = _SnmpByOid({
            base: [(f"{base}.{pon}.3.1.{index_vlan}", str(value))],
        })
        result = await driver.fetch_provisioning()
        entry = next(e for e in result.onus
                     if (e.slot, e.port, e.onu_id) == (1, 2, 3))
        return entry

    mismatch = await run(100, 200)
    assert mismatch.vlan_unresolved is True
    assert mismatch.vlan_ids == []
    matched = await run(16484, 16484)
    assert matched.vlan_ids == [100]
    assert matched.vlan_unresolved is False


@pytest.mark.asyncio
async def test_d291_12_test_connection_butuh_bukti_versi():
    async def run(version_out):
        driver = _bare_driver()

        class FakeCli:
            async def show(self, command: str) -> str:
                return version_out

            async def send_command(self, command: str) -> str:
                return version_out

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_exc):
                return None

        driver._open_cli = lambda: FakeCli()
        driver._snmp = _SnmpByOid({})
        return await driver.test_connection()

    banner = await run("Welcome to some other device\nlogin ok")
    assert banner.cli_ok is False
    version = await run(
        "PhyLoc FileType VerType VerTag BuildTime VerLength\n"
        "1/1/1  MVR      MVR     V2.1.0 2026-01-01 12345")
    assert version.cli_ok is True


def test_d291_13_build_tr069_tolak_url_userinfo_dan_tanpa_host():
    for bad in ("http://user:pass@192.0.2.1:7547",
                "http://:99999",
                "http://192.0.2.1:99999",
                "http://192.0.2.1:7547#frag"):
        with pytest.raises(_CVE):
            za.build_tr069(1, 2, 3, acs_url=bad, mgmt_vlan=100)
    cmds = za.build_tr069(
        1, 2, 3, acs_url="http://10.198.198.1:7547", mgmt_vlan=100)
    assert any("10.198.198.1:7547" in c for c in cmds)


def test_d291_15_skipped_note_teredaksi():
    # _skipped_note adalah closure _send_config; uji lewat
    # perilaku: perintah tolerated ber-token rahasia tidak
    # boleh muncul utuh di message hasil. Diuji langsung pada
    # redaksi yang dipakai note (satu definisi redact_secrets).
    from app.drivers.errors import redact_secrets

    note_cmd = "security-mgmt 1 state enable password rahasia123"
    assert "rahasia123" not in redact_secrets(note_cmd)


def test_d291_16_pppoe_status_tiga_keadaan():
    running = (
        "pon-onu-mng gpon-onu_1/2/1:3\n"
        "  pppoe 1 nat enable user pelanggan1 password rahasia\n"
        "  exit\n")
    host_tpl = (
        "Host ID : {hid}\n"
        "Current IP address: {ip}\n"
        "Current mask : 255.255.255.0\n"
        "Gateway : 203.0.113.1\n")
    connected = onu_report.wan_block(
        host_tpl.format(hid=1, ip="203.0.113.7"), running)
    assert "Status:           connected" in connected
    disconnected = onu_report.wan_block(
        host_tpl.format(hid=1, ip="0.0.0.0"), running)
    assert "Status:           disconnected" in disconnected
    # Dua klaim IP berbeda untuk Host ID sama: tidak terbaca.
    conflicted = onu_report.wan_block(
        host_tpl.format(hid=1, ip="203.0.113.7")
        + host_tpl.format(hid=1, ip="203.0.113.8"), running)
    assert "Status:           unreadable" in conflicted
    # Host WAN absen dari laporan ip-host: tidak terbaca.
    absent = onu_report.wan_block(
        host_tpl.format(hid=2, ip="203.0.113.7"), running)
    assert "Status:           unreadable" in absent


@pytest.mark.asyncio
async def test_d291_14_authorize_serial_spasi_tepi():
    from app.drivers.types import AuthorizeRequest

    class FakeCli:
        def __init__(self):
            self.sent = []
            self.applied_name = None

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        async def send_command(self, cmd):
            self.sent.append(cmd)
            if cmd.startswith("onu "):
                return ("%Code 62391-GPONSRV : The entry is existed. "
                        "This is a re-create operation.")
            if cmd.startswith("show gpon onu baseinfo"):
                return ("gpon-onu_1/6/1:40    ALL-ONT     sn      "
                        "SN:TEST00000001       ready\n")
            if cmd.startswith("name "):
                self.applied_name = cmd[len("name "):]
                return ""
            if cmd.startswith("show running-config interface"):
                # Stanza untuk upsert + verifikasi nama sesudah
                # tulis (putaran 305 D4).
                if self.applied_name:
                    return (f"interface gpon-onu_1/6/1:40\n"
                            f" name {self.applied_name}\n"
                            " tcont 1 profile UP1\n"
                            " gemport 1 tcont 1\n"
                            " service-port 1 vport 1 user-vlan 15 "
                            "vlan 15\n!\n")
                return "interface gpon-onu_1/6/1:40\n!\n"
            if cmd == "write":
                return "Writing configuration into flash....[OK]"
            return ""

    cli = FakeCli()
    driver = drv.ZteC320Driver(
        host="192.0.2.1", cli_username="u", cli_password="p",
        cli_protocol="telnet", cli_port=23, snmp_community="c",
        snmp_port=161)
    driver._open_cli = lambda: cli
    req = AuthorizeRequest(
        slot=6, port=1, onu_id=40, serial_number=" TEST00000001 ",
        auth_type="sn", onu_type="ALL-ONT", name="Pelanggan Uji",
        upload_profile="UP1", vlan_id=15)
    result = await driver.authorize(req)
    assert result.success
    assert "write" in cli.sent
