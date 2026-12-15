"""Tes putaran 293 (rotasi C job/worker + D integrasi perangkat).

D293-1: penanda selesai write "[ok]" huruf kecil diterima
_run_write (sejajar WRITE_DONE_RE tak peka huruf).
D293-2: prompt konfirmasi pada keluaran configure terminal
dijawab "n" dan urutan gagal, bukan perintah pertama terkirim
sebagai jawaban prompt.
C293-1: petunjuk scrub permanen menutupi checkcode/check_code/
check-code, dan setiap bagian kunci rahasia punya petunjuk.
D293-3: fallback VLAN native PPP/IP dinilai satu keadaan
akhir: vlan tepat di satu daftar, kegagalan sesaat tidak
hilang menjadi permanen, dan WAN IP ikut fallback native.
D293-4: penjaga IP statis generic menilai semua klaim
VLAN/IP, hasil tidak bergantung urutan item.
C293-2: commit kegagalan push_port_config/push_pon_admin
ter-fencing token klaim.
D293-5: inversi uplink tag/untag tumpang tindih tidak
terbaca.
D293-6: jalur ifDescr list_pon_ports menerima huruf
besar/spasi tepi.
D293-7: worker push TR-069 menilai ulang URL ACS profil.
D293-8: _verified_device memakai pohon segar memo.
D293-9: derive IP manajemen mengeluarkan kandidat
nonaktif dan IP Connected ganda menjadi tidak terbaca.
D293-10: pembuka WAN FiberHome menuntut aturan ALL/WAN
ber-IP kosong dan refresh terantre tidak diam.
D293-11: builder TR-069 mode internet menolak tanpa
internet_vlan.
"""
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy.dialects import postgresql

from app.core.exceptions import DriverError, ValidationAppError
from app.drivers import zte_c320 as drv
from app.drivers import zte_onu_actions as za
from app.drivers.base import DriverResult
from app.drivers.errors import _SECRET_KEY_PARTS, CommandValidationError
from app.models.onu import OnuStatus as DbOnuStatus
from app.repositories import job_repo, onu_repo
from app.services import genieacs_service as acs
from app.services import housekeeping_service, olt_service, tr069_service


def _bare_driver():
    driver = object.__new__(drv.ZteC320Driver)
    driver._host = "192.0.2.9"
    driver._cli_port = 23
    driver.MAX_SLOT = drv.ZteC320Driver.MAX_SLOT
    return driver


# ---------------------------------------------------------------- D293-1

@pytest.mark.asyncio
async def test_d293_1_write_ok_huruf_kecil_selesai():
    driver = _bare_driver()

    class FakeCli:
        async def show(self, command, read_timeout=60, expect_string=None):
            return "Writing configuration into flash....[ok]\nZXAN#"

        async def send_command(self, command):
            return ""

    out, fail = await driver._run_write(FakeCli())
    assert fail is None
    assert "[ok]" in out


@pytest.mark.asyncio
async def test_d293_1_write_tanpa_penanda_tetap_tidak_selesai():
    driver = _bare_driver()

    class FakeCli:
        async def show(self, command, read_timeout=60, expect_string=None):
            return "Collecting configuration into memory...\nZXAN#"

        async def send_command(self, command):
            return ""

    _out, fail = await driver._run_write(FakeCli())
    assert fail == "tidak_selesai"


# ---------------------------------------------------------------- D293-2

@pytest.mark.asyncio
async def test_d293_2_configure_terminal_konfirmasi_dibatalkan():
    driver = _bare_driver()
    sent = []

    class FakeCli:
        _broken = False
        disconnect_incomplete = False

        async def send_command(self, command):
            sent.append(command)
            if command == "configure terminal":
                return "configure terminal\nEnter configuration mode? (y/n)"
            return "ZXAN(config)#"

    result = await driver._send_config(
        FakeCli(), ["interface gpon-onu_1/4/1:11", "exit"])
    assert result.success is False
    assert "waiting for confirmation" in result.message
    # Perintah pertama daftar tidak terkirim sebagai jawaban prompt.
    assert sent == ["configure terminal", "n"]


@pytest.mark.asyncio
async def test_d293_2_configure_terminal_normal_lanjut():
    driver = _bare_driver()
    sent = []

    class FakeCli:
        _broken = False
        disconnect_incomplete = False

        async def send_command(self, command):
            sent.append(command)
            return "ZXAN(config)#"

    result = await driver._send_config(
        FakeCli(), ["interface gpon-onu_1/4/1:11", "exit"])
    assert result.success is True
    assert sent[0] == "configure terminal"
    assert "interface gpon-onu_1/4/1:11" in sent


# ---------------------------------------------------------------- C293-1

def test_c293_1_setiap_bagian_kunci_rahasia_berpetunjuk():
    hints = housekeeping_service.SECRET_HINTS
    uncovered = [part for part in _SECRET_KEY_PARTS
                 if not any(hint in part for hint in hints)]
    assert uncovered == []


def test_c293_1_payload_checkcode_terpilih_saringan():
    text = '{"fields": {"checkcode": "998877"}}'
    assert any(hint in text for hint in housekeeping_service.SECRET_HINTS)


# ---------------------------------------------------------------- D293-3

_PPP_BASE = ("InternetGatewayDevice.WANDevice.1.WANConnectionDevice.1"
             ".WANPPPConnection.1")
_IP_BASE = ("InternetGatewayDevice.WANDevice.1.WANConnectionDevice.1"
            ".WANIPConnection.1")


class _VlanClient:
    """Klien ACS palsu per suffix parameter: perilaku per jalur."""

    def __init__(self, behavior):
        self.behavior = behavior
        self.calls = []

    async def set_params(self, _device_id, params, timeout=15.0):
        self.calls.append(params)
        for path in params:
            for suffix, outcome in self.behavior.items():
                if path.endswith(suffix):
                    if isinstance(outcome, Exception):
                        raise outcome
                    return outcome
        return False


def _vlan_lists(res):
    return [state for state in
            ("sent", "queued", "failed", "failed_transient")
            if "vlan" in res[state]]


@pytest.mark.asyncio
async def test_d293_3_xhw_terantre_native_terkirim_satu_keadaan():
    client = _VlanClient({
        ".X_HW_VLAN": True, ".VLANID": False, ".VLANEnable": False})
    res = await acs.edit_ppp_params(
        client, "d1", {"vlan": 200}, _PPP_BASE)
    assert _vlan_lists(res) == ["sent"]


@pytest.mark.asyncio
async def test_d293_3_xhw_gagal_native_sesaat_tetap_sesaat():
    client = _VlanClient({
        ".X_HW_VLAN": acs.AcsError("9005", transient=False),
        ".VLANID": False,
        ".VLANEnable": acs.AcsError("timeout", transient=True)})
    res = await acs.edit_ppp_params(
        client, "d1", {"vlan": 200}, _PPP_BASE)
    assert _vlan_lists(res) == ["failed_transient"]


@pytest.mark.asyncio
async def test_d293_3_xhw_terkirim_native_terantre_tidak_diturunkan():
    client = _VlanClient({
        ".X_HW_VLAN": False, ".VLANID": True, ".VLANEnable": False})
    res = await acs.edit_ppp_params(
        client, "d1", {"vlan": 200}, _PPP_BASE)
    assert _vlan_lists(res) == ["sent"]


@pytest.mark.asyncio
async def test_d293_3_semua_jalur_gagal_permanen():
    client = _VlanClient({
        ".X_HW_VLAN": acs.AcsError("9005", transient=False),
        ".VLANID": acs.AcsError("9005", transient=False)})
    res = await acs.edit_ppp_params(
        client, "d1", {"vlan": 200}, _PPP_BASE)
    assert _vlan_lists(res) == ["failed"]


@pytest.mark.asyncio
async def test_d293_3_ip_fallback_native_terkirim():
    client = _VlanClient({
        ".X_HW_VLAN": acs.AcsError("9005", transient=False),
        ".VLANID": False, ".VLANEnable": False})
    res = await acs.edit_ip_params(
        client, "d1", {"vlan": 200}, _IP_BASE)
    assert _vlan_lists(res) == ["sent"]


# ---------------------------------------------------------------- D293-4

@pytest.mark.asyncio
async def test_d293_4_klaim_vlan_ganda_dinilai_semua(monkeypatch):
    calls = []

    async def fake_holder(_db, _onu, ip, vlan, *, lock=False):
        calls.append((ip, vlan))

    monkeypatch.setattr(
        tr069_service, "_reject_static_wan_ip_holder", fake_holder)
    onu = SimpleNamespace(id=5, olt_id=2, wan_mode="static",
                          wan_vlan=100, wan_ip_address=None)
    for order in (("VLANID", "X_HW_VLAN"), ("X_HW_VLAN", "VLANID")):
        calls.clear()
        items = [
            {"path": f"{_IP_BASE}.ExternalIPAddress",
             "value": "203.0.113.7"},
            {"path": f"{_IP_BASE}.AddressingType", "value": "Static"},
        ]
        values = {"VLANID": 200, "X_HW_VLAN": 999}
        items += [{"path": f"{_IP_BASE}.{suffix}",
                   "value": values[suffix]} for suffix in order]
        await tr069_service._reject_duplicate_static_generic(
            None, onu, items)
        assert sorted(calls) == [("203.0.113.7", 200),
                                 ("203.0.113.7", 999)]


# ---------------------------------------------------------------- C293-2

class _FenceDb:
    def __init__(self):
        self.commits = 0
        self.rollbacks = 0
        self.pon = SimpleNamespace(
            id=3, olt_id=2, slot=1, port=2,
            admin_state="enabled", oper_state="up")

    async def commit(self):
        self.commits += 1

    async def rollback(self):
        self.rollbacks += 1

    async def get(self, _model, _id):
        return self.pon

    async def scalar(self, _stmt):
        # Bacaan load_only PON push_pon_admin (putaran 595).
        return self.pon


def _failed_result():
    return DriverResult(success=False, raw_command="cmd",
                        raw_output="out", message="ditolak")


@pytest.mark.asyncio
async def test_c293_2_push_port_config_zombie_tidak_menimpa(
        monkeypatch):
    async def not_owned(_db, _job_id, _token):
        return False

    logs = []

    async def fake_log(_db, **kw):
        logs.append(kw)

    monkeypatch.setattr(job_repo, "claim_owned", not_owned)
    monkeypatch.setattr(olt_service, "log_activity", fake_log)

    class Driver:
        async def set_port_config(self, *_a):
            return _failed_result()

    db = _FenceDb()
    job = SimpleNamespace(
        id=7, olt_id=2, created_by=1, result={"ok": True},
        started_at=datetime(2026, 12, 11, tzinfo=UTC),
        payload={"port": "gei_1/3/1", "auto_nego": "enable",
                 "speed": None, "duplex": None})
    with pytest.raises(DriverError):
        await olt_service.push_port_config(db, job, Driver())
    # Rollback fenced membuang mutasi job.result zombie;
    # objek job di sesi palsu ini tetap memuat nilai lama
    # hanya bila commit zombie tidak terjadi: bukti fencing
    # adalah rollback + relog, bukan commit polos.
    assert db.rollbacks == 1
    assert logs and logs[-1]["success"] is False


@pytest.mark.asyncio
async def test_c293_2_push_pon_admin_klaim_dimiliki_menyimpan(
        monkeypatch):
    async def owned(_db, _job_id, _token):
        return True

    async def fake_log(_db, **_kw):
        return None

    monkeypatch.setattr(job_repo, "claim_owned", owned)
    monkeypatch.setattr(olt_service, "log_activity", fake_log)

    class Driver:
        async def set_pon_admin(self, *_a):
            return _failed_result()

    db = _FenceDb()
    job = SimpleNamespace(
        id=8, olt_id=2, created_by=1, result=None,
        started_at=datetime(2026, 12, 11, tzinfo=UTC),
        payload={"pon_port_id": 3, "enabled": False})
    with pytest.raises(DriverError):
        await olt_service.push_pon_admin(db, job, Driver())
    assert db.rollbacks == 0 and db.commits == 1
    assert job.result is not None and "debug_log" in job.result


# ---------------------------------------------------------------- D293-5

def test_d293_5_inversi_tag_untag_tumpang_tindih_tidak_terbaca():
    stanzas = {"gei_1/3/1": {
        "tagged_vlans": "100,200", "untagged_vlans": "200",
        "lacp_group": None}}
    assert drv.invert_uplink_stanzas(stanzas) is None


def test_d293_5_inversi_anggota_tag_grup_untag_tidak_terbaca():
    stanzas = {
        "gei_1/3/1": {"tagged_vlans": "100", "untagged_vlans": "",
                      "lacp_group": 1},
        "smartgroup1": {"tagged_vlans": "", "untagged_vlans": "100"},
    }
    assert drv.invert_uplink_stanzas(stanzas) is None


def test_d293_5_inversi_tanpa_tumpang_tindih_tetap_sah():
    stanzas = {"gei_1/3/1": {
        "tagged_vlans": "100", "untagged_vlans": "200",
        "lacp_group": None}}
    inverted = drv.invert_uplink_stanzas(stanzas)
    assert inverted is not None
    mapping, _names = inverted
    assert mapping[100]["gei_1/3/1"] == "tagged"
    assert mapping[200]["gei_1/3/1"] == "untagged"


# ---------------------------------------------------------------- D293-6

@pytest.mark.asyncio
async def test_d293_6_ifdescr_huruf_besar_spasi_terbaca_snmp():
    driver = _bare_driver()

    class FakeSnmp:
        async def bulkwalk(self, oid):
            if oid == drv.OID_IF_NAME:
                return []
            return [(f"{drv.OID_IF_DESCR}.268435457",
                     " GPON-OLT_1/2/1 ")]

    driver._snmp = FakeSnmp()

    def _no_cli():
        raise AssertionError("sesi CLI tidak boleh dibuka")

    driver._open_cli = _no_cli
    ports = await driver.list_pon_ports()
    assert [(p.slot, p.port) for p in ports] == [(2, 1)]


# ---------------------------------------------------------------- D293-7

@pytest.mark.asyncio
async def test_d293_7_url_acs_loopback_ditolak_worker(monkeypatch):
    onu = SimpleNamespace(id=42, olt_id=9, onu_index=3,
                          serial_number="SER1",
                          genieacs_device_id=None,
                          config_method="omci", tr069_profile_id=None)
    pon = SimpleNamespace(slot=1, port=2)

    async def fake_load(_db, _job):
        return onu, pon

    async def fake_path(_db, _onu, _profile, _mode):
        return None

    async def fake_mgmt_vlan(_db, _onu, _profile):
        return 100

    async def fake_verify(_driver, _pon, _onu):
        return None

    async def fake_client(_db):
        raise RuntimeError("ACS tidak dipakai di tes ini")

    async def fake_log(_db, **_kw):
        return None

    monkeypatch.setattr(tr069_service, "_load_onu_pon", fake_load)
    monkeypatch.setattr(
        tr069_service, "_validate_tr069_push_path", fake_path)
    monkeypatch.setattr(
        tr069_service, "_resolve_mgmt_vlan", fake_mgmt_vlan)
    monkeypatch.setattr(
        "app.services.onu_service._require_position_serial",
        fake_verify)
    monkeypatch.setattr(tr069_service, "_client", fake_client)
    monkeypatch.setattr(tr069_service, "log_activity", fake_log)
    profile = SimpleNamespace(
        id=5, name="warisan", is_active=True, password_enc=None,
        acs_url="http://127.0.0.1:7547", username=None,
        vlan_mode="management", mgmt_vlan=100, mgmt_priority=2)

    class _Db:
        async def scalar(self, _stmt):
            return profile

    driver_calls = []

    class _Driver:
        async def set_tr069_profile(self, *_a, **_kw):
            driver_calls.append(True)
            return DriverResult(success=True, raw_command="cmd",
                                raw_output="ok")

    job = SimpleNamespace(id=7, onu_id=42, created_by=1,
                          payload={"profile_id": 5})
    with pytest.raises(ValidationAppError):
        await tr069_service.run_tr069_push(_Db(), job, _Driver())
    assert driver_calls == []


# ---------------------------------------------------------------- D293-8

@pytest.mark.asyncio
async def test_d293_8_pohon_segar_memo_menang():
    stale = {"marker": "basi"}
    fresh = {"marker": "segar"}

    class Client:
        async def get_device(self, _device_id, timeout=10.0):
            return stale

        def serial_matches(self, _serial, _raw):
            return False

        def ip_matches(self, _ip, _raw):
            return True

        def pppoe_matches(self, _user, _raw):
            return False

        def pppoe_conflicts(self, _user, _raw):
            return False

        async def find_device_id(self, *_a, **_kw):
            return "dev-1"

        def verified_raw(self, _device_id):
            return fresh

    onu = SimpleNamespace(
        serial_number="SER1", genieacs_device_id="dev-1",
        pppoe_username=None)
    device_id, raw = await tr069_service._verified_device(
        Client(), onu, "10.0.0.5")
    assert device_id == "dev-1"
    assert raw is fresh


# ---------------------------------------------------------------- D293-9

def _mgmt_entry(**kw):
    entry = {"name": "TR069", "service_list": "TR069",
             "enable": True, "connection_status": "Connected",
             "external_ip": "10.0.0.5", "addressing_type": "DHCP"}
    entry.update(kw)
    return entry


def test_d293_9_mgmt_nonaktif_tidak_menyumbang_ip():
    # Semantik baru perintah pemilik 2026-12-14: IP terakhir ACS
    # tetap tampil berpenanda basi walau WAN manajemen nonaktif.
    out = tr069_service._derive_mgmt_ip(
        {}, {"ip": [_mgmt_entry(enable=False)]})
    assert out.get("ip_address") == "10.0.0.5"
    assert out.get("_mgmt_ip_stale") is True
    assert out.get("_mgmt_ip_proven_absent") is True


def test_d293_9_mgmt_ip_connected_ganda_tidak_terbaca():
    out = tr069_service._derive_mgmt_ip({}, {"ip": [
        _mgmt_entry(external_ip="10.0.0.5"),
        _mgmt_entry(external_ip="10.0.0.6"),
    ]})
    assert out == {}


def test_d293_9_mgmt_ip_sama_ganda_tetap_terbaca():
    out = tr069_service._derive_mgmt_ip({}, {"ip": [
        _mgmt_entry(), _mgmt_entry(),
    ]})
    assert out.get("ip_address") == "10.0.0.5"


# ---------------------------------------------------------------- D293-10

def _fh_device293(rules=None, enable="1"):
    acl = {"Enable": {"_value": enable}, "AclMode": {"_value": "0"}}
    if rules:
        acl["Rule"] = rules
    return {"_id": "dev-1", "InternetGatewayDevice": {
        "DeviceInfo": {
            "Manufacturer": {"_value": "FiberHome"},
            "ModelName": {"_value": "HG6045F3"}},
        "X_FH_ACL": acl}}


class _FhClient293:
    def __init__(self, device, refresh_queued=False):
        self.device = device
        self.refresh_queued = refresh_queued

    async def refresh(self, _device_id, _object_name=""):
        return self.refresh_queued

    async def get_device(self, _device_id):
        return self.device


@pytest.mark.asyncio
async def test_d293_10_aturan_tcp_terbatas_bukan_terbuka(monkeypatch):
    calls = []

    async def fake_edit(_client, _device_id, fields):
        calls.append(fields)
        return {"sent": ["x"], "queued": [], "failed": [],
                "failed_transient": []}

    monkeypatch.setattr(acs, "edit_fh_acl", fake_edit)
    rules = {"1": {
        "Enable": {"_value": 1}, "StartIp": {"_value": "10.0.0.1"},
        "EndIp": {"_value": "10.0.0.9"}, "Protocol": {"_value": "TCP"},
        "Interface": {"_value": "WAN"}}}
    client = _FhClient293(_fh_device293(rules=rules))
    note = await tr069_service._open_fh_wan_default(client, "dev-1")
    assert note is not None and "opened by default" in note
    assert calls and calls[0]["action"] == "add"
    assert calls[0]["protocol"] == "ALL"


@pytest.mark.asyncio
async def test_d293_10_refresh_terantre_tidak_diam(monkeypatch):
    async def fake_edit(_client, _device_id, _fields):
        raise AssertionError("tidak boleh mengubah dari pohon basi")

    monkeypatch.setattr(acs, "edit_fh_acl", fake_edit)
    rules = {"1": {
        "Enable": {"_value": 1}, "StartIp": {"_value": ""},
        "EndIp": {"_value": ""}, "Protocol": {"_value": "ALL"},
        "Interface": {"_value": "WAN"}}}
    client = _FhClient293(
        _fh_device293(rules=rules), refresh_queued=True)
    note = await tr069_service._open_fh_wan_default(client, "dev-1")
    assert note is not None and "not yet verified" in note


# ---------------------------------------------------------------- D293-11

def test_d293_11_builder_internet_tanpa_vlan_ditolak():
    with pytest.raises(CommandValidationError):
        za.build_tr069(
            1, 2, 3, acs_url="http://10.0.0.1:7547",
            vlan_mode="internet", internet_vlan=None)


def test_d293_11_builder_internet_dengan_vlan_sah():
    commands = za.build_tr069(
        1, 2, 3, acs_url="http://10.0.0.1:7547",
        vlan_mode="internet", internet_vlan=100)
    assert any("vlan 100" in c for c in commands)
    assert any("host 1" in c for c in commands)


# --- Pin tiga bug 2026-12-02 ---------------------------------------------------

def test_pin_status_perhatian_enum_sah():
    assert set(onu_repo.ATTENTION_DOWN_STATUSES) <= set(DbOnuStatus.enums)


def test_pin_rx_power_dbm_angka_bukan_string_decimal():
    from app.schemas.onu import OnuRow

    row = OnuRow(
        id=1, serial_number="ABC123", name=None, customer_name=None,
        customer_id=None, olt_id=1, olt_name="OLT", slot=1, port=1,
        onu_index=1, onu_type=None, status="online",
        config_state="success", admin_state="enabled",
        rx_power_dbm=Decimal("-20.50"), olt_rx_power_dbm=None,
        download_profile_name=None, upload_profile_name=None,
        vlan_number=None, zone_name=None, splitter_name=None,
        last_seen_at=None, last_down_at=None, last_down_reason=None)
    assert isinstance(row.rx_power_dbm, float)
    assert '"rx_power_dbm":-20.5' in row.model_dump_json()


@pytest.mark.asyncio
async def test_pin_date_bin_interval_timedelta():
    captured = {}

    class _Db:
        async def execute(self, stmt):
            captured["stmt"] = stmt
            return iter([])

    await onu_repo.signal_history_bucketed(
        _Db(), 1, datetime(2026, 12, 9, tzinfo=UTC),
        timedelta(minutes=30),
        until=datetime(2026, 12, 10, tzinfo=UTC))
    compiled = captured["stmt"].compile(dialect=postgresql.dialect())
    assert "date_bin" in str(compiled)
    assert timedelta(minutes=30) in compiled.params.values()
