"""Tes putaran 295 (rotasi C job/worker + D integrasi perangkat).

C295-1: commit tulis-balik _run_wan_mode ter-fencing token
klaim; zombie yang klaimnya berpindah tidak menimpa cermin DB
klaim yang berlaku.
C295-2: batch scrub housekeeping yang stale oleh purge
bersamaan (B294-5) di-rollback dan dipilih ulang, bukan
membatalkan seluruh jalan scrub.
"""
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm.exc import StaleDataError

from app.core.exceptions import DriverError
from app.models.onu import OnuStatus as DbOnuStatus
from app.repositories import job_repo, onu_repo
from app.services import housekeeping_service, tr069_service


# ---------------------------------------------------------------- C295-1

def _acs_val(v):
    return {"_value": v}


def _acs_conn(name, enable, **extra):
    node = {"Name": _acs_val(name), "Enable": _acs_val(enable),
            "ConnectionStatus": _acs_val("Connected")}
    node.update({k: _acs_val(v) for k, v in extra.items()})
    return node


def _acs_device(ppp=None, ip=None):
    wcd = {}
    if ppp:
        wcd["1"] = {"WANPPPConnection": {str(i + 1): n for i, n in enumerate(ppp)}}
    if ip:
        wcd[str(len(wcd) + 1)] = {
            "WANIPConnection": {str(i + 1): n for i, n in enumerate(ip)}}
    return {"InternetGatewayDevice": {"WANDevice": {"1": {
        "WANConnectionDevice": wcd}}}}


class _WanDb:
    def __init__(self):
        self.commits = 0
        self.rollbacks = 0

    async def commit(self):
        self.commits += 1

    async def rollback(self):
        self.rollbacks += 1


class _WanOnu:
    id = 7
    olt_id = 3
    config_method = "tr069"
    onu_mode = None
    wan_mode = None
    wan_vlan = None
    wan_ip_address = None
    wan_subnet_mask = None
    wan_gateway = None
    wan_dns = None
    wan_dns_secondary = None
    pppoe_username = "lama"
    pppoe_password_enc = "enc"


class _WanClient:
    def __init__(self, device):
        self.device = device
        self.calls = []

    async def get_device(self, _id):
        return self.device

    async def set_params(self, _id, params, timeout=None):
        self.calls.append(params)
        return False


def _wan_job():
    return SimpleNamespace(id=99, started_at=datetime(2026, 12, 11, tzinfo=UTC))


@pytest.mark.asyncio
async def test_c295_1_wan_mode_zombie_tidak_commit(monkeypatch):
    """Klaim berpindah di tengah _run_wan_mode: tulis-balik DB
    dibuang (rollback + DriverError), bukan commit menimpa
    cermin klaim pengganti."""
    async def _not_owned(db, job_id, started_at):
        return False

    monkeypatch.setattr(job_repo, "claim_owned", _not_owned)
    device = _acs_device(
        ppp=[_acs_conn("INTERNET", True, ConnectionType="IP_Routed")])
    db = _WanDb()
    with pytest.raises(DriverError):
        await tr069_service._run_wan_mode(
            db, _WanOnu(), _WanClient(device), "dev1",
            {"onu_mode": "routing", "wan_mode": "webpage"}, job=_wan_job())
    assert db.commits == 0
    assert db.rollbacks == 1


@pytest.mark.asyncio
async def test_c295_1_wan_mode_klaim_dimiliki_commit(monkeypatch):
    async def _owned(db, job_id, started_at):
        return True

    monkeypatch.setattr(job_repo, "claim_owned", _owned)
    device = _acs_device(
        ppp=[_acs_conn("INTERNET", True, ConnectionType="IP_Routed")])
    db = _WanDb()
    onu = _WanOnu()
    res = await tr069_service._run_wan_mode(
        db, onu, _WanClient(device), "dev1",
        {"onu_mode": "routing", "wan_mode": "webpage"}, job=_wan_job())
    assert not res["failed"]
    assert db.commits == 1
    assert db.rollbacks == 0
    assert onu.wan_mode == "webpage"


# ---------------------------------------------------------------- C295-2

class _ScrubResult:
    def __init__(self, rows):
        self._rows = rows

    def scalars(self):
        return self._rows

    def scalar_one_or_none(self):
        return None


def _sensitive_job():
    return SimpleNamespace(
        id=1, job_type="refresh_onu_detail",
        result={"running_config": "pppoe password rahasia"},
        payload={}, error_message=None)


class _ScrubDb:
    """Fake scrub: execute mengembalikan batch dari factory,
    commit meledak StaleDataError sebanyak stale_commits kali
    pertama (purge bersamaan menghapus baris batch)."""

    def __init__(self, rows_factory, stale_commits=0):
        self.rows_factory = rows_factory
        self.stale_commits = stale_commits
        self.commits = 0
        self.rollbacks = 0
        self.executes = 0

    async def get(self, model, key):
        return None

    async def execute(self, stmt):
        self.executes += 1
        return _ScrubResult(self.rows_factory(self.executes))

    async def commit(self):
        self.commits += 1
        if self.commits <= self.stale_commits:
            raise StaleDataError("row deleted by concurrent purge")

    async def rollback(self):
        self.rollbacks += 1


@pytest.mark.asyncio
async def test_c295_2_scrub_batch_stale_tidak_membatalkan_jalan():
    """Batch pertama stale (baris terpurge), batch berikutnya
    kosong: jalan scrub tuntas dan watermark tersimpan,
    bukan StaleDataError membatalkan seluruh jalan."""
    def factory(n):
        return [_sensitive_job()] if n == 1 else []

    db = _ScrubDb(factory, stale_commits=1)
    total = await housekeeping_service.scrub_sensitive_job_results(db)
    assert total == 0
    assert db.rollbacks >= 1
    assert db.commits >= 2


@pytest.mark.asyncio
async def test_c295_2_scrub_normal_tetap_terhitung():
    def factory(n):
        return [_sensitive_job()] if n == 1 else []

    db = _ScrubDb(factory, stale_commits=0)
    total = await housekeeping_service.scrub_sensitive_job_results(db)
    assert total == 1
    assert db.rollbacks == 0


@pytest.mark.asyncio
async def test_c295_2_scrub_stale_berulang_gagal_jujur():
    """Stale tanpa henti (bukan purge yang menyusut) berhenti
    dengan StaleDataError sesudah batas, bukan loop selamanya."""
    def factory(n):
        return [_sensitive_job()]

    db = _ScrubDb(factory, stale_commits=10_000)
    with pytest.raises(StaleDataError):
        await housekeeping_service.scrub_sensitive_job_results(db)
    assert db.commits == housekeeping_service.SCRUB_STALE_LIMIT + 1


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


# ---------------------------------------------------------------- D295-1

def test_d295_1_attached_plan_tidak_menukar_service_port_manajemen():
    from app.drivers.zte_onu_actions import attached_vlans_plan

    current = {1: 200, 2: 100}
    cmds, final = attached_vlans_plan(
        1, 1, 5, [100, 200], current_map=current, management_vlans={100})
    assert cmds == []
    assert final == current

    cmds, final = attached_vlans_plan(
        1, 1, 5, [200, 300], current_map=current, management_vlans={100})
    assert "service-port 3 vport 3 user-vlan 300 vlan 300" in cmds
    assert "no service-port 2" not in cmds
    assert "no service-port 1" not in cmds
    assert final == {1: 200, 2: 100, 3: 300}

    # Item 9: tukar satu-satu memakai ulang indeks/vport lama;
    # indeks 3/vport 3 ditolak OLT (gemport 3 tidak ada).
    cmds, final = attached_vlans_plan(
        1, 1, 5, [300], current_map=current, management_vlans={100})
    assert "no service-port 1" in cmds
    assert "service-port 1 vport 1 user-vlan 300 vlan 300" in cmds
    assert "no service-port 2" not in cmds
    assert final == {1: 300, 2: 100}


# ---------------------------------------------------------------- C295-3

@pytest.mark.asyncio
async def test_c295_3_batal_job_pernah_mencoba_menandai_divergensi(monkeypatch):
    from unittest.mock import AsyncMock, MagicMock

    from app.models.job import Job
    from app.models.user import User
    from app.services import job_service

    marks = []

    async def fake_mark(db, jobs, **kwargs):
        marks.append((jobs, kwargs))

    async def fake_fail_configuring(db, job):
        return None

    monkeypatch.setattr(job_repo, "_mark_exhausted_onu_effects", fake_mark)
    monkeypatch.setattr(job_repo, "fail_configuring_onu", fake_fail_configuring)
    viewer = User(id=1, username="uji", full_name="Uji",
                  password_hash="x", role="superadmin")

    def make_db():
        db = MagicMock()
        db.execute = AsyncMock(return_value=MagicMock(rowcount=1))
        db.commit = AsyncMock()
        db.rollback = AsyncMock()
        return db

    job = Job(id=11, job_type="set_attached_vlans", status="pending",
              olt_id=3, onu_id=7, created_by=1, attempts=1)
    monkeypatch.setattr(job_service, "get_job", AsyncMock(return_value=job))
    out = await job_service.cancel_job(make_db(), 11, MagicMock(), viewer=viewer)
    assert out.status == "cancelled"
    assert len(marks) == 1
    assert marks[0][1]["write_action"] == "onu.write.cancelled_after_attempt"

    marks.clear()
    job0 = Job(id=12, job_type="set_attached_vlans", status="pending",
               olt_id=3, onu_id=7, created_by=1, attempts=0)
    monkeypatch.setattr(job_service, "get_job", AsyncMock(return_value=job0))
    await job_service.cancel_job(make_db(), 12, MagicMock(), viewer=viewer)
    assert marks == []


# ---------------------------------------------------------------- D295-2

class _ResolveDb:
    def __init__(self):
        self.commits = 0
        self.rollbacks = 0

    async def commit(self):
        self.commits += 1

    async def rollback(self):
        self.rollbacks += 1

    async def scalar(self, stmt):
        # Penjaga kepemilikan putaran 316: probe pemegang
        # menjawab tidak ada pemegang lain, hitungan
        # ambiguitas global menjawab tepat satu ONU.
        return 1 if "count" in str(stmt).lower() else None


class _ResolveClient295:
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


@pytest.mark.asyncio
async def test_d295_2_binding_berpindah_mengantrekan_cleanup_record_lama(monkeypatch):
    cleanups = []

    async def fake_client(_db):
        return _ResolveClient295("DEV2")

    async def fake_cleanup(db, *, olt_id, onu_id, device_id, created_by):
        cleanups.append((olt_id, onu_id, device_id, created_by))

    monkeypatch.setattr(tr069_service, "_client", fake_client)
    monkeypatch.setattr(tr069_service, "enqueue_device_cleanup", fake_cleanup)
    db = _ResolveDb()
    onu = SimpleNamespace(id=7, olt_id=3, serial_number="ZTE123",
                          ip_address="10.0.0.5", genieacs_device_id="DEV1")
    _client, device_id, _raw = await tr069_service._resolve_device_raw(db, onu)
    assert device_id == "DEV2"
    assert onu.genieacs_device_id == "DEV2"
    assert cleanups == [(3, 7, "DEV1", None)]
    assert db.commits == 1


@pytest.mark.asyncio
async def test_d295_2_binding_zombie_tidak_commit_dan_tanpa_cleanup(monkeypatch):
    cleanups = []

    async def fake_client(_db):
        return _ResolveClient295("DEV2")

    async def fake_cleanup(db, **kwargs):
        cleanups.append(kwargs)

    async def not_owned(db, job_id, started_at):
        return False

    monkeypatch.setattr(tr069_service, "_client", fake_client)
    monkeypatch.setattr(tr069_service, "enqueue_device_cleanup", fake_cleanup)
    monkeypatch.setattr(job_repo, "claim_owned", not_owned)
    db = _ResolveDb()
    onu = SimpleNamespace(id=7, olt_id=3, serial_number="ZTE123",
                          ip_address="10.0.0.5", genieacs_device_id="DEV1")
    job = SimpleNamespace(id=99, created_by=5,
                          started_at=datetime(2026, 12, 11, tzinfo=UTC))
    with pytest.raises(DriverError):
        await tr069_service._resolve_device_raw(db, onu, job=job)
    assert db.commits == 0
    assert db.rollbacks == 1
    assert cleanups == []


# ---------------------------------------------------------------- D295-3

def test_d295_3_connection_status_tidak_peka_huruf_dan_spasi():
    device = _acs_device(ppp=[
        _acs_conn("INTERNET", True, ConnectionStatus="Disconnected",
                  Username="lama", ConnectionType="IP_Routed"),
        _acs_conn("INTERNET", True, ConnectionStatus=" connected ",
                  Username="baru", ConnectionType="IP_Routed"),
    ])
    derived = tr069_service._derive_from_device(device)
    assert derived is not None
    assert derived.get("pppoe_username") == "baru"

    from app.services import genieacs_service as acs

    entries = acs.find_wan_instances(device)["ppp"]
    picked = tr069_service._pick_internet_wan_entry(entries)
    assert picked["path"].endswith("WANPPPConnection.2")
    assert tr069_service._wan_status_is_connected("Connected") is True
    assert tr069_service._wan_status_is_connected("connected") is True
    assert tr069_service._wan_status_is_connected(None) is False


# ---------------------------------------------------------------- D295-4

def test_d295_4_serial_acs_huruf_kecil_cocok():
    from app.services.genieacs_service import GenieAcsClient

    client = GenieAcsClient("http://127.0.0.1:7559")
    raw = {"_id": "00E0FC-HG8145V5-fhttc19c447c",
           "InternetGatewayDevice": {"DeviceInfo": {
               "SerialNumber": {"_value": "fhttc19c447c"}}}}
    assert client.serial_matches("FHTTC19C447C", raw) is True
    raw_other = {"_id": "00E0FC-HG8145V5-FHTTC0000001",
                 "InternetGatewayDevice": {"DeviceInfo": {
                     "SerialNumber": {"_value": "FHTTC0000001"}}}}
    assert client.serial_matches("FHTTC19C447C", raw_other) is False


@pytest.mark.asyncio
async def test_d295_4_find_device_id_menemukan_serial_huruf_kecil(monkeypatch):
    from app.services.genieacs_service import GenieAcsClient

    client = GenieAcsClient("http://127.0.0.1:7559")
    raw = {"_id": "00E0FC-HG8145V5-fhttc19c447c",
           "InternetGatewayDevice": {"DeviceInfo": {
               "SerialNumber": {"_value": "fhttc19c447c"}}}}

    async def fake_request(method, path, **_kw):
        if "query=" in path:
            return []
        return [{"_id": raw["_id"]}]

    async def fake_get_device(device_id, **_kw):
        return raw if device_id == raw["_id"] else None

    monkeypatch.setattr(client, "_request", fake_request)
    monkeypatch.setattr(client, "get_device", fake_get_device)
    found = await client.find_device_id("FHTTC19C447C")
    assert found == raw["_id"]


# ---------------------------------------------------------------- D295-5

@pytest.mark.asyncio
async def test_d295_5_konflik_rx_olt_ditandai_tidak_diketahui(monkeypatch):
    from app.drivers.zte_c320 import (
        OID_OLT_RX_POWER,
        OID_ONU_RX_POWER,
        OID_ONU_SERIAL,
        ZteC320Driver,
        encode_pon_ifindex,
    )

    driver = ZteC320Driver(
        host="192.0.2.5", cli_username="x", cli_password="y",
        cli_protocol="ssh", cli_port=22, snmp_community="z", snmp_port=161)
    ifx = (1 << 28) | (1 << 24) | (1 << 16) | (6 << 8) | 1
    ifx_shelf2 = (1 << 28) | (1 << 24) | (2 << 16) | (6 << 8) | 1
    pon_ifx = encode_pon_ifindex(6, 1)

    async def fake_bulkwalk(base_oid):
        if base_oid == OID_ONU_SERIAL:
            return [(f"{OID_ONU_SERIAL}.{pon_ifx}.41", "ZTEGC0000041"),
                    (f"{OID_ONU_SERIAL}.{pon_ifx}.42", "ZTEGC0000042"),
                    (f"{OID_ONU_SERIAL}.{pon_ifx}.43", "ZTEGC0000043")]
        if base_oid == OID_OLT_RX_POWER:
            return [
                # Posisi 41: dua baris beda shelf bit, nilai beda.
                (f"{OID_OLT_RX_POWER}.{ifx}.41", -23768),
                (f"{OID_OLT_RX_POWER}.{ifx_shelf2}.41", -25000),
                # Posisi 42: sentinel tunggal sah.
                (f"{OID_OLT_RX_POWER}.{ifx}.42", -80000),
                # Posisi 43: dua baris identik beda shelf bit.
                (f"{OID_OLT_RX_POWER}.{ifx}.43", -24000),
                (f"{OID_OLT_RX_POWER}.{ifx_shelf2}.43", -24000),
            ]
        assert base_oid == OID_ONU_RX_POWER
        return [(f"{OID_ONU_RX_POWER}.{ifx}.41.1", 5470),
                (f"{OID_ONU_RX_POWER}.{ifx}.42.1", 5600),
                (f"{OID_ONU_RX_POWER}.{ifx}.43.1", 5500)]

    monkeypatch.setattr(driver._snmp, "bulkwalk", fake_bulkwalk)
    samples = await driver.fetch_optical(None, None)
    by_pos = {(s.slot, s.port, s.onu_id): s for s in samples}
    # Konflik: sampel Rx ONU tetap ada, Rx OLT ditandai tidak
    # diketahui (bukan sentinel) supaya konsumen tidak
    # mengosongkan Rx OLT tersimpan.
    assert by_pos[(6, 1, 41)].rx_power_dbm is not None
    assert by_pos[(6, 1, 41)].olt_rx_power_dbm is None
    assert by_pos[(6, 1, 41)].olt_rx_unknown is True
    assert by_pos[(6, 1, 42)].olt_rx_power_dbm is None
    assert by_pos[(6, 1, 42)].olt_rx_unknown is False
    assert by_pos[(6, 1, 43)].olt_rx_power_dbm == pytest.approx(-24.0)
    assert by_pos[(6, 1, 43)].olt_rx_unknown is False


# ---------------------------------------------------------------- D295-6

def test_d295_6_mgmt_ip_upsert_mencabut_primary_dns_lama():
    from app.drivers.zte_onu_actions import build_mgmt_ip_host_upsert

    base_iface = {
        "tcont": {2: "PROF"},
        "gemport_tcont": {2: 2},
        "gemport_downstream": {2: "PROF"},
        "service_port": {2: {"vport": 2, "user_vlan": 100, "vlan": 100}},
    }
    base_mng = {
        "flow_switch": {2: "switch_0/1"},
        "flow_mode": {2: "tag-filter vlan-filter untag-filter discard"},
        "flow_pri_vlan": {2: [(2, 100)]},
        "gemport_flow": {2: 2},
        "switchport_bind_iphost": {2: "switch_0/1"},
        "vlan_filter_mode": {2: "tag-filter vlan-filter untag-filter discard"},
        "vlan_filter": {2: [(2, 100)]},
        "security_mgmt": {1: "forward", 2: "forward"},
    }
    mng = {**base_mng, "ip_host": {2: {
        "mode": "static", "ip": "10.0.0.10", "mask": "255.255.255.0",
        "gateway": "10.0.0.1", "dns": "8.8.8.8"}}}
    cmds = build_mgmt_ip_host_upsert(
        1, 1, 5, mode="static", vlan=100, ip="10.0.0.10",
        netmask="255.255.255.0", gateway="10.0.0.1", profile="PROF",
        wan_remote=True, iface_state=base_iface, mng_state=mng)
    assert "no ip-host 2" in cmds
    assert cmds.index("no ip-host 2") < cmds.index(
        "ip-host 2 ip 10.0.0.10 mask 255.255.255.0 gateway 10.0.0.1")

    mng_same = {**base_mng, "ip_host": {2: {
        "mode": "static", "ip": "10.0.0.10", "mask": "255.255.255.0",
        "gateway": "10.0.0.1", "dns": None}}}
    assert build_mgmt_ip_host_upsert(
        1, 1, 5, mode="static", vlan=100, ip="10.0.0.10",
        netmask="255.255.255.0", gateway="10.0.0.1", profile="PROF",
        wan_remote=True, iface_state=base_iface,
        mng_state=mng_same) == []

    mng_other = {**base_mng, "ip_host": {2: {
        "mode": "static", "ip": "10.0.0.11", "mask": "255.255.255.0",
        "gateway": "10.0.0.1", "dns": None}}}
    cmds = build_mgmt_ip_host_upsert(
        1, 1, 5, mode="static", vlan=100, ip="10.0.0.10",
        netmask="255.255.255.0", gateway="10.0.0.1", profile="PROF",
        wan_remote=True, iface_state=base_iface, mng_state=mng_other)
    assert "no ip-host 2" in cmds


# ---------------------------------------------------------------- D295-7

def _pm_node295(ext, client_ip, internal_port, protocol="TCP", end=None):
    node = {
        "ExternalPort": {"_value": ext},
        "InternalClient": {"_value": client_ip},
        "InternalPort": {"_value": internal_port},
        "PortMappingProtocol": {"_value": protocol},
    }
    if end is not None:
        node["ExternalPortEndRange"] = {"_value": end}
    return node


def _pm_device295(mappings):
    node = _acs_conn("INTERNET", True, X_HW_SERVICELIST="INTERNET")
    node["PortMapping"] = {str(i + 1): m for i, m in enumerate(mappings)}
    return _acs_device(ppp=[node])


class _PmClient295:
    def __init__(self, device):
        self.device = device
        self.calls = []

    async def get_device(self, _id, **_kw):
        return self.device

    async def set_params(self, _id, params, **_kw):
        self.calls.append(params)
        return False

    async def refresh(self, _id, _path, **_kw):
        return False


@pytest.mark.asyncio
async def test_d295_7_port_mapping_wildcard_dan_rentang_konflik():
    from app.services import genieacs_service as acs

    wan_base = ("InternetGatewayDevice.WANDevice.1.WANConnectionDevice.1"
                ".WANPPPConnection.1")
    wanted = {"external_port": 8080, "internal_client": "192.168.1.20",
              "internal_port": 80, "protocol": "TCP", "enabled": True}

    client = _PmClient295(_pm_device295([_pm_node295(0, "192.168.1.10", 80)]))
    with pytest.raises(acs.AcsError):
        await acs.add_port_mapping(client, "dev1", wan_base, wanted)
    assert client.calls == []

    client = _PmClient295(_pm_device295([
        _pm_node295(8000, "192.168.1.10", 80, end=8010)]))
    with pytest.raises(acs.AcsError):
        await acs.add_port_mapping(
            client, "dev1", wan_base, {**wanted, "external_port": 8005})
    assert client.calls == []

    # Sisa addObject kosong tetap dipakai ulang.
    client = _PmClient295(_pm_device295([_pm_node295(0, "", 0)]))
    result = await acs.add_port_mapping(client, "dev1", wan_base, wanted)
    assert not result["failed"]
    sent = [p for call in client.calls for p in call]
    assert any("PortMapping.1.InternalClient" in p for p in sent)

    # InternalPort 0 = sama dengan eksternal: identitas sama
    # idempoten, bukan konflik.
    client = _PmClient295(_pm_device295([_pm_node295(8080, "192.168.1.20", 0)]))
    result = await acs.add_port_mapping(
        client, "dev1", wan_base, {**wanted, "internal_port": 8080})
    assert not result["failed"]


@pytest.mark.asyncio
async def test_d295_5_sinkron_mempertahankan_rx_olt_saat_konflik(monkeypatch):
    from app.drivers.types import OpticalSample
    from app.services import sync_service

    async def _noop_lock(*_a, **_k):
        return None

    monkeypatch.setattr(
        sync_service.olt_repo, "lock_olt_for_write_phase", _noop_lock)

    class _Db:
        async def execute(self, _stmt):
            class _R:
                def scalars(self):
                    return self

                def all(self):
                    return []

                def __iter__(self):
                    return iter(())

            return _R()

        def add(self, _obj):
            pass

    async def run(unknown):
        onu = SimpleNamespace(
            id=7, status="online", serial_number="TEST00000007",
            rx_power_dbm=-20.0, tx_power_dbm=2.0, olt_rx_power_dbm=-22.0,
            temperature_c=45.0, voltage_v=3.3, bias_current_ma=12.0,
            last_sync_at=None, registered_at=None)

        async def _positions(_db, _olt_id):
            return {(1, 1, 1): onu}

        monkeypatch.setattr(sync_service, "_onus_by_position", _positions)
        olt = SimpleNamespace(id=31, settings=None)
        samples = [OpticalSample(
            slot=1, port=1, onu_id=1, serial_number="TEST00000007",
            rx_power_dbm=-19.0, olt_rx_power_dbm=None,
            olt_rx_unknown=unknown)]
        await sync_service.sync_onu_optical(_Db(), olt, None, samples=samples)
        return onu

    onu = await run(True)
    assert onu.rx_power_dbm == pytest.approx(-19.0)
    assert onu.olt_rx_power_dbm == pytest.approx(-22.0)

    onu = await run(False)
    assert onu.olt_rx_power_dbm is None
