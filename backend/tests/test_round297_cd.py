"""Tes putaran 297 (rotasi C job/worker + D integrasi perangkat).

C297-1: profil kecepatan jalur authorize (enqueue, worker,
prasyarat reauthorize) dibaca FOR SHARE; profil/VLAN yang
hilang di bawah kunci gagal jujur sebelum CLI (sisa B296-1).
C297-2: aksi onu-type menilai ulang baris tipe ter-FOR SHARE
di _identity_conflict (ganti nama/nonaktif/hapus di jendela
prepare-tulis balik menjadi bentrok jujur), dan
delete_onu_type mengunci FOR UPDATE seperti update
(sisa B296-2).
C297-3: sync_status VPN commit per tunnel; galat DB satu
tunnel me-rollback tunnel itu saja, bukan meracuni seluruh
siklus (sisa B296-6).
"""
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import SQLAlchemyError

from app.core.exceptions import NotFoundError
from app.models.onu import OnuStatus as DbOnuStatus
from app.repositories import onu_repo
from app.services import master_data_service, onu_action_service, onu_service, vpn_service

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


# ---------------------------------------------------------------- C297-1

class _LockDb:
    def __init__(self, rows=()):
        self.rows = list(rows)
        self.statements = []

    async def execute(self, stmt):
        self.statements.append(stmt)
        rows = self.rows

        class _Result:
            def scalars(self):
                return SimpleNamespace(all=lambda: rows)

        return _Result()


@pytest.mark.asyncio
async def test_c297_1_lock_profiles_share_for_share_urutan_id():
    db = _LockDb([SimpleNamespace(id=9), SimpleNamespace(id=4)])
    locked = await onu_repo.lock_speed_profiles_share(db, (9, 4, 9, None))
    assert set(locked) == {4, 9}
    compiled = str(db.statements[0].compile(
        dialect=postgresql.dialect()))
    assert "FOR SHARE" in compiled
    assert "ORDER BY" in compiled


@pytest.mark.asyncio
async def test_c297_1_lock_profiles_kosong_tanpa_query():
    db = _LockDb()
    assert await onu_repo.lock_speed_profiles_share(db, (None, 0)) == {}
    assert db.statements == []


def _prereq_onu(**over):
    base = dict(id=7, olt_id=3, vlan_id=11, onu_index=5,
                download_speed_profile_id=21,
                upload_speed_profile_id=None)
    base.update(over)
    return SimpleNamespace(**base)


def _prereq_pon():
    return SimpleNamespace(id=2, slot=1, port=4, max_onus=128)


class _PrereqDb:
    """db.get polos menjawab baris sah (perilaku kode lama)."""

    async def get(self, model, key, **kw):
        return SimpleNamespace(
            id=key, is_active=True, olt_id=3, direction="download",
            device_profile_id="PROF-1", vlan_id=200)

    async def execute(self, stmt, *_a, **_kw):
        # Kapasitas default OLT satu kolom (putaran 587).
        return SimpleNamespace(first=lambda: (128,))


@pytest.mark.asyncio
async def test_c297_1_prereq_profil_hilang_di_bawah_kunci_gagal_jujur(
        monkeypatch):
    async def _no_profiles(db, ids):
        return {}

    async def _vlan(db, vlan_id):
        return SimpleNamespace(id=11, is_active=True, olt_id=3,
                               vlan_id=200)

    monkeypatch.setattr(onu_repo, "lock_speed_profiles_share",
                        _no_profiles)
    monkeypatch.setattr(onu_repo, "lock_vlan_share", _vlan)
    with pytest.raises(NotFoundError):
        await onu_service._validate_reauthorize_prereqs(
            _PrereqDb(), _prereq_onu(), _prereq_pon(),
            driver=None, need_free_index=False)


@pytest.mark.asyncio
async def test_c297_1_prereq_vlan_hilang_di_bawah_kunci_gagal_jujur(
        monkeypatch):
    async def _profiles(db, ids):
        return {21: SimpleNamespace(
            id=21, is_active=True, olt_id=3, direction="download",
            device_profile_id="PROF-1")}

    async def _no_vlan(db, vlan_id):
        return None

    monkeypatch.setattr(onu_repo, "lock_speed_profiles_share",
                        _profiles)
    monkeypatch.setattr(onu_repo, "lock_vlan_share", _no_vlan)
    with pytest.raises(NotFoundError):
        await onu_service._validate_reauthorize_prereqs(
            _PrereqDb(), _prereq_onu(), _prereq_pon(),
            driver=None, need_free_index=False)


@pytest.mark.asyncio
async def test_c297_1_prereq_profil_sah_lolos(monkeypatch):
    async def _profiles(db, ids):
        return {21: SimpleNamespace(
            id=21, is_active=True, olt_id=3, direction="download",
            device_profile_id="PROF-1")}

    async def _vlan(db, vlan_id):
        return SimpleNamespace(id=11, is_active=True, olt_id=3,
                               vlan_id=200)

    monkeypatch.setattr(onu_repo, "lock_speed_profiles_share",
                        _profiles)
    monkeypatch.setattr(onu_repo, "lock_vlan_share", _vlan)
    used = await onu_service._validate_reauthorize_prereqs(
        _PrereqDb(), _prereq_onu(), _prereq_pon(),
        driver=None, need_free_index=False)
    assert used == set()


# ---------------------------------------------------------------- C297-2

class _TypeDb:
    def __init__(self, row):
        self.row = row
        self.statements = []

    async def scalar(self, stmt):
        self.statements.append(stmt)
        return self.row


def _type_body(name="ALL-ONT"):
    return {"onu_type_id": 5, "onu_type_name": name}


@pytest.mark.asyncio
async def test_c297_2_tipe_hilang_bentrok():
    db = _TypeDb(None)
    conflict = await onu_action_service._identity_conflict(
        db, "onu-type", SimpleNamespace(id=7, olt_id=3),
        _type_body(), None, SimpleNamespace(max_onu_per_port=128))
    assert conflict is not None and "no longer exists" in conflict
    compiled = str(db.statements[0].compile(
        dialect=postgresql.dialect()))
    assert "FOR SHARE" in compiled


@pytest.mark.asyncio
async def test_c297_2_tipe_nonaktif_bentrok():
    db = _TypeDb(SimpleNamespace(id=5, name="ALL-ONT", is_active=False))
    conflict = await onu_action_service._identity_conflict(
        db, "onu-type", SimpleNamespace(id=7, olt_id=3),
        _type_body(), None, SimpleNamespace(max_onu_per_port=128))
    assert conflict is not None and "disabled" in conflict


@pytest.mark.asyncio
async def test_c297_2_tipe_berganti_nama_bentrok():
    db = _TypeDb(SimpleNamespace(id=5, name="F609", is_active=True))
    conflict = await onu_action_service._identity_conflict(
        db, "onu-type", SimpleNamespace(id=7, olt_id=3),
        _type_body(), None, SimpleNamespace(max_onu_per_port=128))
    assert conflict is not None and "renamed" in conflict


@pytest.mark.asyncio
async def test_c297_2_tipe_sama_beda_huruf_lolos():
    db = _TypeDb(SimpleNamespace(id=5, name="all-ont", is_active=True))
    conflict = await onu_action_service._identity_conflict(
        db, "onu-type", SimpleNamespace(id=7, olt_id=3),
        _type_body(), None, SimpleNamespace(max_onu_per_port=128))
    assert conflict is None


@pytest.mark.asyncio
async def test_c297_2_delete_tipe_kunci_for_update(monkeypatch):
    captured = {}

    class _Db:
        async def scalar(self, stmt):
            captured["stmt"] = stmt
            return None

        async def get(self, model, key, **kw):
            captured["get"] = True
            return None

    monkeypatch.setattr(master_data_service, "require_superadmin",
                        lambda user: None)
    with pytest.raises(NotFoundError):
        await master_data_service.delete_onu_type(_Db(), 5, user=None)
    compiled = str(captured["stmt"].compile(
        dialect=postgresql.dialect()))
    assert "FOR UPDATE" in compiled
    assert "get" not in captured


# ---------------------------------------------------------------- C297-3

def _tunnel(tid, username, status="disconnected"):
    return SimpleNamespace(
        id=tid, username=username, status=status,
        client_ip=None, tunnel_ip=None, last_seen_at=None,
        routes=["10.0.0.0/24"], password_enc="enc")


class _VpnDb:
    def __init__(self, tunnels):
        self.tunnels = tunnels
        self.commits = 0
        self.rollbacks = 0

    async def execute(self, stmt):
        rows = self.tunnels

        class _Result:
            def scalars(self):
                return SimpleNamespace(all=lambda: rows)

        return _Result()

    async def commit(self):
        self.commits += 1

    async def rollback(self):
        self.rollbacks += 1


def _vpn_patches(monkeypatch, *, lock=None, apply_routes=None):
    async def _live():
        return {"t1": {"client_ip": "1.2.3.4", "tunnel_ip": "10.8.0.2"},
                "t2": {"client_ip": "1.2.3.5", "tunnel_ip": "10.8.0.3"}}

    async def _noop_apply(t, *, remove=False):
        return None

    async def _noop_ccd(username, routes, *, reconcile=False):
        return None

    async def _noop_sweep(db, tunnels):
        return None

    async def _noop_chap(db, tunnels=None):
        return []

    monkeypatch.setattr(vpn_service, "_read_live_status", _live)
    monkeypatch.setattr(vpn_service, "_apply_routes",
                        apply_routes or _noop_apply)
    monkeypatch.setattr(vpn_service, "_ccd_write", _noop_ccd)
    monkeypatch.setattr(vpn_service, "_sweep_orphan_routes", _noop_sweep)
    monkeypatch.setattr(vpn_service, "_sync_chap_secrets", _noop_chap)
    if lock is not None:
        monkeypatch.setattr(vpn_service, "_lock_tunnel", lock)


@pytest.mark.asyncio
async def test_c297_3_galat_db_satu_tunnel_tidak_meracuni_siklus(
        monkeypatch):
    tunnels = [_tunnel(1, "t1"), _tunnel(2, "t2")]
    by_id = {t.id: t for t in tunnels}
    state = {"failed_once": False}

    async def _lock(db, tid):
        if tid == 1 and not state["failed_once"]:
            state["failed_once"] = True
            raise SQLAlchemyError("koneksi putus")
        return by_id[tid]

    _vpn_patches(monkeypatch, lock=_lock)
    db = _VpnDb(tunnels)
    result = await vpn_service.sync_status(db)
    # Tunnel 1 gagal DB: rollback tunnel itu saja; tunnel 2
    # tetap diproses dan ter-commit; sapuan dilewati karena
    # himpunan terkunci tidak utuh.
    assert db.rollbacks == 1
    assert tunnels[1].status == "connected"
    assert result["route_failures"] == ["t1"]
    assert db.commits >= 1


@pytest.mark.asyncio
async def test_c297_3_gagal_helper_status_tetap_persist(monkeypatch):
    tunnels = [_tunnel(1, "t1"), _tunnel(2, "t2")]
    by_id = {t.id: t for t in tunnels}

    async def _lock(db, tid):
        return by_id[tid]

    async def _apply(t, *, remove=False):
        if t.username == "t1":
            raise RuntimeError("helper route gagal")

    _vpn_patches(monkeypatch, lock=_lock, apply_routes=_apply)
    db = _VpnDb(tunnels)
    result = await vpn_service.sync_status(db)
    assert tunnels[0].status == "connected"
    assert tunnels[1].status == "connected"
    assert result["route_failures"] == ["t1"]
    # Commit per tunnel + commit sapuan: lebih dari satu.
    assert db.commits >= 3
    assert db.rollbacks == 0


# ---------------------------------------------------------------- D297-1

_RUNNING_297 = """show onu running config gpon-onu_1/2/3:46
interface gpon-onu_1/2/3:46
  name Pelanggan
  tcont 1 profile 50M
  service-port 1 vport 1 user-vlan 15 vlan 15
  service-port 2 vport 2 user-vlan 100 vlan 100
!
pon-onu-mng gpon-onu_1/2/3:46
  ip-host 2 dhcp-enable enable
!
"""

_RUNNING_297_FINAL = _RUNNING_297.replace(
    "  service-port 2 vport 2 user-vlan 100 vlan 100\n",
    "  service-port 2 vport 2 user-vlan 100 vlan 100\n"
    "  service-port 3 vport 3 user-vlan 300 vlan 300\n")

_RUNNING_297_TRUNCATED = """show onu running config gpon-onu_1/2/3:46
interface gpon-onu_1/2/3:46
  service-port 1 vport"""


def _attached_driver(monkeypatch, reads):
    from app.drivers.types import DriverResult
    from app.drivers.zte_c320 import ZteC320Driver

    driver = ZteC320Driver(
        host="10.0.0.1", cli_username="a", cli_password="b",
        cli_protocol="ssh", cli_port=22, snmp_community="public",
        snmp_port=161)
    queue = list(reads)

    class _Cli:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return None

    async def _read(cli, iface):
        return queue.pop(0)

    async def _send(cli, commands, *, persist=True, absent_ok=frozenset()):
        return DriverResult(success=True, raw_command=";".join(commands),
                            raw_output="")

    monkeypatch.setattr(driver, "_open_cli", lambda: _Cli())
    monkeypatch.setattr(driver, "_read_onu_state", _read)
    monkeypatch.setattr(driver, "_send_config", _send)
    return driver


@pytest.mark.asyncio
async def test_d297_1_verifikasi_terpotong_gagal_transient(monkeypatch):
    driver = _attached_driver(
        monkeypatch, [_RUNNING_297, _RUNNING_297_TRUNCATED])
    result = await driver.set_attached_vlans(
        2, 3, 46, vlans=[15, 300], management_vlans={100})
    assert result.success is False
    assert result.transient is True
    assert result.attached_service_ports is None


@pytest.mark.asyncio
async def test_d297_1_verifikasi_utuh_cocok_sukses(monkeypatch):
    driver = _attached_driver(
        monkeypatch, [_RUNNING_297, _RUNNING_297_FINAL])
    result = await driver.set_attached_vlans(
        2, 3, 46, vlans=[15, 300], management_vlans={100})
    assert result.success is True
    assert result.attached_service_ports == {1: 15, 2: 100, 3: 300}


# ---------------------------------------------------------------- D297-2

@pytest.mark.asyncio
async def test_d297_2_subindeks_tanpa_baris_satu_tidak_mengosongkan_rx(
        monkeypatch):
    from app.drivers.zte_c320 import (
        OID_OLT_RX_POWER,
        OID_ONU_RX_POWER,
        ZteC320Driver,
    )

    driver = ZteC320Driver(
        host="10.0.0.1", cli_username="a", cli_password="b",
        cli_protocol="ssh", cli_port=22, snmp_community="public",
        snmp_port=161)
    pon_ifindex = 285279745  # slot 1 port 1 skema optik

    async def _walk(base):
        if base == OID_ONU_RX_POWER:
            return [(f"{base}.{pon_ifindex}.5.2", 5470)]
        if base == OID_OLT_RX_POWER:
            return [(f"{base}.{pon_ifindex}.5", 2400)]
        return []

    monkeypatch.setattr(driver._snmp, "bulkwalk", _walk)
    samples = await driver.fetch_optical(None, None)
    # Posisi hanya bersub-indeks .2: tidak ada sampel sentinel
    # yang mengosongkan Rx tersimpan.
    assert samples == []


@pytest.mark.asyncio
async def test_d297_2_baris_satu_dan_dua_baris_satu_tetap_sah(monkeypatch):
    from app.drivers.zte_c320 import (
        OID_OLT_RX_POWER,
        OID_ONU_RX_POWER,
        ZteC320Driver,
    )

    driver = ZteC320Driver(
        host="10.0.0.1", cli_username="a", cli_password="b",
        cli_protocol="ssh", cli_port=22, snmp_community="public",
        snmp_port=161)
    pon_ifindex = 285279745

    async def _walk(base):
        if base == OID_ONU_RX_POWER:
            return [(f"{base}.{pon_ifindex}.5.1", 5470),
                    (f"{base}.{pon_ifindex}.5.2", 9999)]
        if base == OID_OLT_RX_POWER:
            return [(f"{base}.{pon_ifindex}.5", 2400)]
        return []

    monkeypatch.setattr(driver._snmp, "bulkwalk", _walk)
    samples = await driver.fetch_optical(None, None)
    assert len(samples) == 1
    assert samples[0].rx_power_dbm is not None


# ---------------------------------------------------------------- D297-3/4

def _acs_device_297(lan_port=None, host_cfg=None, wlan=None, hosts=None):
    def v(x):
        return {"_value": x}

    lan = {}
    if lan_port is not None:
        lan["LANEthernetInterfaceConfig"] = {"1": lan_port}
    if host_cfg is not None:
        lan["LANHostConfigManagement"] = host_cfg
    if wlan is not None:
        lan["WLANConfiguration"] = {"1": wlan}
    if hosts is not None:
        lan["Hosts"] = {"Host": {"1": hosts}}
    return {"_id": "dev-297", "InternetGatewayDevice": {
        "DeviceInfo": {"Manufacturer": v("Huawei")},
        "LANDevice": {"1": lan}}}


def test_d297_3_speed_tidak_jatuh_ke_maxbitrate_mentah():
    from app.services.genieacs_service import device_summary

    def v(x):
        return {"_value": x}

    s = device_summary(_acs_device_297(lan_port={
        "Name": v("eth0"), "MaxBitRate": v(2147483647)}))
    assert s["lan_ports"][0]["speed"] is None
    assert s["lan_ports"][0]["max_bit_rate"] is None

    s = device_summary(_acs_device_297(lan_port={
        "Name": v("eth0"), "MaxBitRate": v(-5)}))
    assert s["lan_ports"][0]["speed"] is None
    assert s["lan_ports"][0]["max_bit_rate"] is None

    s = device_summary(_acs_device_297(lan_port={
        "Name": v("eth0"), "MaxBitRate": v(1000)}))
    assert s["lan_ports"][0]["speed"] is None
    assert s["lan_ports"][0]["max_bit_rate"] == 1000

    s = device_summary(_acs_device_297(lan_port={
        "Name": v("eth0"), "X_HW_Speed": v(100), "MaxBitRate": v(1000)}))
    assert s["lan_ports"][0]["speed"] == 100
    assert s["lan_ports"][0]["max_bit_rate"] == 1000


def test_d297_4_mac_ip_mask_lan_divalidasi():
    from app.services.genieacs_service import device_summary

    def v(x):
        return {"_value": x}

    s = device_summary(_acs_device_297(
        lan_port={"Name": v("eth0"),
                  "MACAddress": v("ff:ff:ff:ff:ff:ff")},
        host_cfg={
            "MinAddress": v("999.999.1.1"),
            "MaxAddress": v("192.168.100.254"),
            "DNSServers": v("8.8.8.8,bukan-ip"),
            "IPInterface": {"1": {
                "IPInterfaceIPAddress": v("999.999.1.1"),
                "IPInterfaceSubnetMask": v("255.0.255.0")}},
        },
        wlan={"SSID": v("Rumah"), "BSSID": v("bukan-mac"),
              "AssociatedDevice": {"1": {
                  "AssociatedDeviceMACAddress": v("zz:zz:zz:zz:zz:zz"),
                  "AssociatedDeviceIPAddress": v("999.999.1.1")}}},
        hosts={"MACAddress": v("ff:ff:ff:ff:ff:ff"),
               "IPAddress": v("999.999.1.1")},
    ))
    assert s["lan_ports"][0]["mac"] is None
    assert s["lan"]["ip"] is None
    assert s["lan"]["subnet"] is None
    assert s["lan"]["dhcp_start"] is None
    assert s["lan"]["dhcp_end"] == "192.168.100.254"
    assert s["lan"]["dns_servers"] == "8.8.8.8"
    assert s["wlan"][0]["bssid"] is None
    assert s["wlan"][0]["associated"][0]["mac"] is None
    assert s["wlan"][0]["associated"][0]["ip"] is None
    assert s["hosts"][0]["mac"] is None
    assert s["hosts"][0]["ip"] is None


def test_d297_4_nilai_sah_tetap_lolos():
    from app.services.genieacs_service import device_summary

    def v(x):
        return {"_value": x}

    s = device_summary(_acs_device_297(
        lan_port={"Name": v("eth0"),
                  "MACAddress": v("AA:BB:CC:DD:EE:FF")},
        hosts={"MACAddress": v("AA:BB:CC:DD:EE:FF"),
               "IPAddress": v("192.168.100.9")},
    ))
    assert s["lan_ports"][0]["mac"] == "AA:BB:CC:DD:EE:FF"
    assert s["hosts"][0]["ip"] == "192.168.100.9"


# ---------------------------------------------------------------- D297-5

def test_d297_5_community_snmp_divalidasi_builder():
    from app.drivers.zte_c320 import build_snmp_community_commands
    from app.drivers.zte_onu_actions import CommandValidationError

    with pytest.raises(CommandValidationError):
        build_snmp_community_commands("ro comm", "rwcomm", None)
    with pytest.raises(CommandValidationError):
        build_snmp_community_commands("rocomm", "rw\ncomm", None)
    cmds = build_snmp_community_commands("roComm123", "rwComm456", None)
    assert any("snmp-server community roComm123" in c for c in cmds)


# ---------------------------------------------------------------- C297-4

@pytest.mark.asyncio
async def test_c297_4_tipe_berganti_nama_di_kunci_tulis_tidak_ke_perangkat(
        monkeypatch):
    from contextlib import asynccontextmanager

    from app.core.exceptions import ConflictError
    from app.drivers.types import DriverResult

    onu = SimpleNamespace(
        id=3, olt_id=8, pon_port_id=2, onu_index=46,
        serial_number="ZTEGC0000046", config_state="success",
        config_method="omci", deleted_at=None, port_configs={},
        onu_type_id=5, onu_type="ALL-ONT")
    pon = SimpleNamespace(slot=2, port=3)
    olt = SimpleNamespace(id=8, deleted_at=None, is_active=True,
                          vendor="zte", host="192.0.2.1",
                          cli_port=22, snmp_port=161)
    type_calls = {"n": 0}

    class _Db:
        async def get(self, model, ident, **_kw):
            if model.__name__ == "Olt":
                return olt
            if model.__name__ == "OnuType":
                return SimpleNamespace(id=5, name="ALL-ONT",
                                       is_active=True)
            return None

        async def execute(self, stmt, *_a, **_kw):
            # name/is_active saja (putaran 596): fase siapkan aksi.
            row = SimpleNamespace(name="ALL-ONT", is_active=True)
            return SimpleNamespace(first=lambda: row)

        async def scalar(self, stmt, *_a, **_kw):
            text_stmt = str(stmt)
            if "jobs" in text_stmt:
                return None
            if "onu_types" in text_stmt:
                type_calls["n"] += 1
                if type_calls["n"] == 1:
                    return SimpleNamespace(id=5, name="ALL-ONT",
                                           is_active=True)
                return SimpleNamespace(id=5, name="F609",
                                       is_active=True)
            return onu

        async def commit(self):
            return None

        async def rollback(self):
            return None

    async def _onu_pon(_db, _id, _user):
        return onu, pon

    async def _lock(_db, _id, attempts):
        return onu

    async def _log(*_a, **_kw):
        return None

    async def _no_zombie(*_a, **_kw):
        return False

    async def _none(*_a, **_kw):
        return None

    @asynccontextmanager
    async def _lock_ctx(*_a, **_kw):
        yield True

    driver_calls = []

    class _Driver:
        async def run_onu_commands(self, commands):
            driver_calls.append(list(commands))
            return DriverResult(success=True,
                                raw_command=" ; ".join(commands),
                                raw_output="ok")

    oas = onu_action_service
    monkeypatch.setattr(oas, "_onu_and_pon", _onu_pon)
    monkeypatch.setattr(oas, "_lock_onu_row", _lock)
    monkeypatch.setattr(oas, "_build_commands",
                        lambda *_a, **_kw: ["onu 46 type ALL-ONT"])
    monkeypatch.setattr(oas, "log_activity", _log)
    monkeypatch.setattr(oas.onu_service, "ensure_writes_allowed",
                        lambda: None)
    monkeypatch.setattr(oas, "onu_write_lock", _lock_ctx)
    monkeypatch.setattr(oas, "olt_cli_lock", _lock_ctx)
    monkeypatch.setattr(oas.job_repo, "timeout_zombie_write_active",
                        _no_zombie)
    monkeypatch.setattr(oas.job_repo, "active_write_job_id", _none)
    monkeypatch.setattr(oas.job_repo, "active_onu_write_job_id", _none)
    monkeypatch.setattr(onu_service, "_require_position_serial", _none)
    monkeypatch.setattr("app.drivers.factory.build_driver",
                        lambda _olt: _Driver())
    user = SimpleNamespace(id=1, role="admin")
    with pytest.raises(ConflictError):
        await oas.run_action(
            _Db(), onu.id, "onu-type",
            {"confirm": True, "onu_type_id": 5}, user)
    # Ganti nama mendarat sesudah penilaian pra-commit:
    # penilaian ulang di dalam kunci tulis menolaknya
    # sebelum perintah apa pun mencapai perangkat.
    assert driver_calls == []
    assert type_calls["n"] >= 2


# ---------------------------------------------------------------- C297-5

@pytest.mark.asyncio
async def test_c297_5_penjaga_reauthorize_menahan_kunci_sesi_terpisah(
        monkeypatch):
    from app.core import db as core_db

    events = []

    class _GuardDb:
        async def rollback(self):
            events.append("rollback")

    class _GuardSession:
        async def __aenter__(self):
            events.append("enter")
            return _GuardDb()

        async def __aexit__(self, *_exc):
            events.append("exit")
            return None

    async def _check(guard_db, onu):
        events.append(("check", type(guard_db).__name__, onu.id))

    monkeypatch.setattr(core_db, "is_postgres_session", lambda db: True)
    monkeypatch.setattr(core_db, "SessionLocal", lambda: _GuardSession())
    monkeypatch.setattr(onu_service, "_check_reauthorize_rows", _check)
    onu = SimpleNamespace(id=7)
    async with onu_service._reauthorize_lock_guard(object(), onu):
        events.append("inside")
    assert events == [
        "enter", ("check", "_GuardDb", 7), "inside", "rollback", "exit"]


# ---------------------------------------------------------------- C297-6

@pytest.mark.asyncio
async def test_c297_6_chap_kunci_advisory_dan_baca_segar(monkeypatch):
    statements = []
    fresh = [_tunnel(2, "t2")]
    stale = [_tunnel(1, "t1")]

    class _Db:
        bind = SimpleNamespace(
            dialect=SimpleNamespace(name="postgresql"))

        async def execute(self, stmt):
            statements.append(str(stmt))
            rows = fresh

            class _Result:
                def scalars(self):
                    return SimpleNamespace(all=lambda: rows)

            return _Result()

    written = {}

    async def _write(key, args, content, *, reconcile):
        written["content"] = content

    monkeypatch.setattr(vpn_service, "_write_helper_file", _write)
    monkeypatch.setattr(vpn_service, "decrypt_credential",
                        lambda enc, label: "pw")
    failed = await vpn_service._sync_chap_secrets(_Db(), stale)
    assert failed == []
    assert any("pg_advisory_xact_lock" in s for s in statements)
    # Baris segar di bawah kunci menang atas potret basi
    # pemanggil: tunnel baru t2 tertulis, t1 basi tidak.
    assert "t2" in written["content"]
    assert "t1" not in written["content"]


# ---------------------------------------------------------------- C297-7

@pytest.mark.asyncio
async def test_c297_7_helper_vpn_dibunuh_saat_pembatalan(monkeypatch):
    import asyncio

    state = {"killed": False}

    class _Proc:
        returncode = None

        async def communicate(self, _input=None):
            await asyncio.sleep(60)
            return b"", b""

        def kill(self):
            state["killed"] = True

        async def wait(self):
            self.returncode = -9
            return -9

    async def _spawn(*_a, **_kw):
        return _Proc()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _spawn)
    task = asyncio.create_task(
        vpn_service._run(["sudo", "helper", "route"]))
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert state["killed"] is True


# ---------------------------------------------------------------- C297-8

@pytest.mark.asyncio
async def test_c297_8_task_registrasi_dibatalkan_saat_log_dibatalkan(
        monkeypatch):
    import asyncio

    from app.drivers.types import DriverResult
    from app.services import tr069_service

    state = {"cancelled": False, "task": None}
    onu = SimpleNamespace(
        id=3, olt_id=8, onu_index=46, serial_number="ZTEGC0000046",
        config_method="omci", vlan_id=None, genieacs_device_id=None,
        pppoe_username=None, tr069_profile_id=None)
    pon = SimpleNamespace(slot=2, port=3)
    profile = SimpleNamespace(
        id=7, name="ACS", is_active=True,
        acs_url="http://acs.example:7547", password_enc=None,
        username=None, mgmt_priority=0, vlan_mode="management",
        mgmt_vlan=100)

    class _Db:
        async def scalar(self, *_a, **_kw):
            return profile

        async def get(self, *_a, **_kw):
            return None

    async def _load(_db, _job):
        return onu, pon

    async def _noop(*_a, **_kw):
        return None

    async def _mgmt_vlan(*_a, **_kw):
        return 100

    async def _client(_db):
        return object()

    async def _await_registration(*_a, **_kw):
        state["task"] = asyncio.current_task()
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            state["cancelled"] = True
            raise
        return None

    async def _log_cancel(*_a, **_kw):
        raise asyncio.CancelledError

    class _Driver:
        async def set_tr069_profile(self, *_a, **_kw):
            # Beri task registrasi kesempatan mulai, seperti
            # CLI nyata yang berjalan detik-an.
            await asyncio.sleep(0)
            return DriverResult(success=True, raw_command="acs",
                                raw_output="ok")

    monkeypatch.setattr(tr069_service, "_load_onu_pon", _load)
    monkeypatch.setattr(tr069_service, "_validate_tr069_push_path",
                        _noop)
    monkeypatch.setattr(tr069_service, "_resolve_mgmt_vlan", _mgmt_vlan)
    monkeypatch.setattr(tr069_service, "_validate_service_url",
                        lambda *_a, **_kw: None)
    monkeypatch.setattr(tr069_service, "_client", _client)
    monkeypatch.setattr(tr069_service, "_onu_mgmt_ip", _noop)
    monkeypatch.setattr(tr069_service, "_await_registration",
                        _await_registration)
    monkeypatch.setattr(tr069_service, "log_activity", _log_cancel)
    monkeypatch.setattr(onu_service, "_require_position_serial", _noop)
    job = SimpleNamespace(payload={"profile_id": 7}, created_by=1,
                          id=9, started_at=None)
    try:
        with pytest.raises(asyncio.CancelledError):
            await tr069_service.run_tr069_push(_Db(), job, _Driver())
        for _ in range(5):
            await asyncio.sleep(0)
            if state["cancelled"]:
                break
        assert state["cancelled"] is True
    finally:
        if state["task"] is not None and not state["task"].done():
            state["task"].cancel()
