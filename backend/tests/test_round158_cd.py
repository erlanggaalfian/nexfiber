"""Putaran 158 C/D: penolakan sesi fase inventaris, koneksi pool
jalur baca live, dan batas entri flow/vlan-filter parser keadaan ONU.

C158-1: fase inventaris sync_olt_metrics menelan SessionRefusedError
sebagai inventory_failed parsial, sehingga penundaan tanpa penalti
worker (keputusan pemilik 2026-12-02) is not pernah terpicu for job
metrik: CLI yang is rejected karena sesi lain aktif (atau login rusak)
berakhir sukses parsial dan inventaris basi sampai tick 15-minute time limit
berikutnya tanpa jejak kegagalan job.

C158-2: jalur baca live refresh-ip, test-connection, probe community,
dan status TR-069 menahan koneksi pool sesi request selama I/O
device/ACS (sesi autentikasi sudah membuka transaksi on sesi
yang sama), pola yang sudah diperbaiki jalur traffic/interfaces/panel
TR-069 (E-02). Koneksi wajib dilepas (commit) sebelum I/O.

D158-1: parse_onu_running_state menerima pri/vlan flow dan
vlan-filter tanpa batas (pri 0..7, VLAN 1..4094 di definisi bersama
onu_report._pri_vlan_map), lalu builder upsert mengubah nilai
mustahil itu menjadi perintah `no flow ... pri <raksasa>` ke
device. Entri di luar batas adalah stanza unreadable (None),
dan duplikat identik is not boleh menggandakan perintah hapus.
"""

from types import SimpleNamespace

import pytest

from app.core.exceptions import SessionRefusedError
from app.drivers.types import OltHealth
from app.services import olt_service, onu_action_service, sync_service
from app.services import tr069_service


# --- C158-1: penolakan sesi inventaris diteruskan ke worker ---------------

class _MetricsDb:
    async def commit(self):
        pass

    async def rollback(self):
        pass

    async def refresh(self, _obj):
        pass


class _RefusedInventoryDriver:
    async def fetch_inventory(self):
        raise SessionRefusedError("Failed to open a CLI session to the OLT")

    async def fetch_health(self):
        return OltHealth(cpu_pct=10.0, snmp_read=True)

    async def fetch_optical(self, slot, port):
        return []

    async def fetch_provisioning(self):
        from app.drivers.types import OltProvisioning
        return OltProvisioning(profiles=[], onus={})

    async def list_pon_ports(self):
        return []


def _patch_metric_phases(monkeypatch):
    async def fake_optical(db, olt, driver, **_kw):
        return {"olt_marked_ok": True}

    async def fake_metadata(db, olt, driver, **_kw):
        return {}

    async def fake_lock(db, _olt_id, claim=None):
        return None

    async def fake_upsert(db, _olt_id, _ports, _now):
        return None

    async def fake_refresh(db, olt, driver, prefetched=None):
        return 0

    async def fake_pre_fetch(db, olt):
        return {}

    async def fake_apply(db, olt, inv, pre, now, **_kw):
        return {"snapshot_complete": True,
                "description_changed_onu_ids": []}

    monkeypatch.setattr(sync_service, "_adoption_pre_fetch", fake_pre_fetch)
    monkeypatch.setattr(sync_service, "_apply_adoption", fake_apply)
    monkeypatch.setattr(sync_service, "sync_onu_optical", fake_optical)
    monkeypatch.setattr(sync_service.onboarding_sync, "sync_onu_metadata",
                        fake_metadata)
    monkeypatch.setattr(sync_service.olt_repo, "lock_olt_for_write_phase",
                        fake_lock)
    monkeypatch.setattr(sync_service, "_upsert_pon_ports", fake_upsert)
    monkeypatch.setattr(sync_service, "_refresh_pon_oper_states", fake_refresh)
    monkeypatch.setattr(sync_service, "_mark_olt_ok", lambda olt, now: None)


def _metrics_olt():
    return SimpleNamespace(
        id=31, host="192.0.2.31", cli_port=22, snmp_port=161,
        cpu_pct=None, ram_pct=None, temperature_c=None, uptime_seconds=None,
        software_version=None, sys_name=None, sys_location=None,
        cards=None, uplink_ports=None, health_cli_at=None,
        health_snmp_at=None, last_full_inventory_at=None)


@pytest.mark.asyncio
async def test_metrik_penolakan_sesi_inventaris_diteruskan(monkeypatch):
    _patch_metric_phases(monkeypatch)
    with pytest.raises(SessionRefusedError):
        await sync_service.sync_olt_metrics(
            _MetricsDb(), _metrics_olt(), _RefusedInventoryDriver(),
            full=True)


@pytest.mark.asyncio
async def test_metrik_gagal_inventaris_biasa_tetap_parsial(monkeypatch):
    # Kegagalan inventaris bukan penolakan sesi (timeout perintah)
    # tetap hasil parsial jujur: fase SNMP sesudahnya berjalan.
    from app.core.exceptions import DriverError

    class _TimeoutDriver(_RefusedInventoryDriver):
        async def fetch_inventory(self):
            raise DriverError("Timeout reading OLT output")

    _patch_metric_phases(monkeypatch)
    out = await sync_service.sync_olt_metrics(
        _MetricsDb(), _metrics_olt(), _TimeoutDriver(), full=True)
    assert out["inventory_failed"] is True


# --- C158-2: koneksi pool dilepas sebelum I/O device -------------------

class _OrderDb:
    """Sesi palsu pencatat urutan commit terhadap I/O device."""

    def __init__(self, order):
        self.order = order
        self._onu_ref = None

    async def commit(self):
        self.order.append("commit")

    async def rollback(self):
        pass

    async def flush(self):
        pass

    def add(self, _obj):
        pass

    async def refresh(self, _obj):
        pass

    async def get(self, _model, _key):
        return SimpleNamespace(vendor="zte")

    async def execute(self, _stmt):
        vlans = [SimpleNamespace(vlan_id=100, olt_id=None,
                                 type="management")]

        class _R:
            def __iter__(self_inner):
                return iter(vlans)

            def scalars(self_inner):
                return iter(vlans)

        return _R()

    async def scalar(self, _stmt):
        return self._onu_ref


@pytest.mark.asyncio
async def test_refresh_ip_melepas_koneksi_sebelum_cli(monkeypatch):
    order = []
    onu = SimpleNamespace(id=5, olt_id=31, onu_index=7,
                          ip_address=None, wan_ip_address=None,
                          pon_port_id=11, serial_number="ZTEG12345678")

    class _Driver:
        async def fetch_onu_ip_host(self, slot, port, onu_id):
            order.append("cli")
            return ("Host ID: 1\nCurrent IP address: 10.31.0.9\n",
                    "pon-onu-mng gpon-onu_1/6/1:7\n"
                    "  ip-host 1 dhcp-enable enable\n!\n"
                    "interface gpon-onu_1/6/1:7\n"
                    "  gemport 1 flow 1\n"
                    "  flow 1 pri 0 vlan 100\n!\n")

    async def _fake_onu_and_pon(db, onu_id, user):
        return onu, SimpleNamespace(slot=6, port=1)

    monkeypatch.setattr(onu_action_service, "_onu_and_pon",
                        _fake_onu_and_pon)
    monkeypatch.setattr("app.drivers.factory.build_driver",
                        lambda olt: _Driver())
    onu_action_service._refresh_ip_state.clear()
    onu_action_service._refresh_ip_locks.clear()
    db = _OrderDb(order)
    db._onu_ref = onu
    await onu_action_service.refresh_ip(db, 5, SimpleNamespace(id=1))
    assert order.index("commit") < order.index("cli"), order


@pytest.mark.asyncio
async def test_test_connection_melepas_koneksi_sebelum_snmp(monkeypatch):
    order = []

    class _Snmp:
        def __init__(self, *_args):
            pass

        async def bulkwalk(self, _oid):
            order.append("snmp")
            return [("1.3.6.1.2.1.1.1.0", "ZTE ZXA10")]

    monkeypatch.setattr(olt_service, "SnmpTransport", _Snmp)
    olt_service._test_conn_failure_at.clear()
    body = SimpleNamespace(host="192.0.2.31", snmp_community="public",
                           snmp_port=161, snmp_version="2c")
    result = await olt_service._test_connection_locked(
        _OrderDb(order), body, SimpleNamespace(id=1), "192.0.2.31")
    assert result.success is True
    assert order.index("commit") < order.index("snmp"), order


@pytest.mark.asyncio
async def test_probe_community_melepas_koneksi_sebelum_cli(monkeypatch):
    order = []

    class _Driver:
        def __init__(self, **_kw):
            pass

        async def ensure_snmp_communities(self, _port, _version):
            order.append("cli")
            return "baca123", "tulis123", False, True, True

    monkeypatch.setattr("app.drivers.registry.get_driver_class",
                        lambda vendor, model: _Driver)
    olt_service._probe_failure_at.clear()
    body = SimpleNamespace(
        host="192.0.2.31", vendor="zte", model="C320",
        cli_protocol="ssh", cli_port=22, cli_username="admin",
        cli_password="rahasia", cli_enable_password=None,
        snmp_port=161, snmp_version="2c")
    result = await olt_service._probe_snmp_community_locked(
        _OrderDb(order), body, SimpleNamespace(id=1), "192.0.2.31")
    assert result.community == "baca123"
    assert order.index("commit") < order.index("cli"), order


@pytest.mark.asyncio
async def test_status_tr069_melepas_koneksi_sebelum_http(monkeypatch):
    order = []

    async def fake_settings(_db):
        return {"enabled": True, "cwmp_url": "http://127.0.0.1:7547",
                "nbi_url": "http://127.0.0.1:7559"}

    class _Client:
        def __init__(self, _url):
            pass

        async def health(self):
            order.append("http")
            return {"services": {}, "nbi_ok": False,
                    "device_count": 0, "devices": []}

    monkeypatch.setattr(tr069_service, "get_settings", fake_settings)
    monkeypatch.setattr(tr069_service.acs, "GenieAcsClient", _Client)
    monkeypatch.setattr(tr069_service, "require_manager", lambda _u: None)

    class _Db(_OrderDb):
        async def scalar(self, _stmt):
            return 0

    out = await tr069_service.status(
        _Db(order), SimpleNamespace(id=1, role="superadmin", admin_id=None))
    assert out["nbi_ok"] is False
    assert order.index("commit") < order.index("http"), order


# --- D158-1: batas entri flow/vlan-filter keadaan ONU ---------------------

from app.drivers.zte_c320 import parse_onu_running_state  # noqa: E402

_IFACE = (
    "interface gpon-onu_1/2/1:3\n"
    "  name Pelanggan\n"
    "  tcont 1 profile 100M\n"
    "  gemport 1 tcont 1\n"
    "  service-port 1 vport 1 user-vlan 100 vlan 100\n"
    "!\n"
)


def _mng(flow_lines: str) -> str:
    return (
        "pon-onu-mng gpon-onu_1/2/1:3\n"
        "  flow 1 switch switch_0/1\n"
        + flow_lines
        + "  gemport 1 flow 1\n"
        "!\n"
    )


def test_keadaan_onu_flow_pri_di_luar_batas_tidak_terbaca():
    _iface, mng = parse_onu_running_state(
        _IFACE + _mng("  flow 1 pri 99 vlan 100\n"),
        expected=(2, 1, 3))
    assert mng is None


def test_keadaan_onu_flow_vlan_di_luar_batas_tidak_terbaca():
    _iface, mng = parse_onu_running_state(
        _IFACE + _mng("  flow 1 pri 0 vlan 99999\n"),
        expected=(2, 1, 3))
    assert mng is None


def test_keadaan_onu_vlan_filter_di_luar_batas_tidak_terbaca():
    _iface, mng = parse_onu_running_state(
        _IFACE + _mng("  flow 1 pri 0 vlan 100\n"
                      "  vlan-filter iphost 1 pri 0 vlan 4095\n"),
        expected=(2, 1, 3))
    assert mng is None


def test_keadaan_onu_flow_duplikat_identik_satu_entri():
    _iface, mng = parse_onu_running_state(
        _IFACE + _mng("  flow 1 pri 0 vlan 100\n"
                      "  flow 1 pri 0 vlan 100\n"),
        expected=(2, 1, 3))
    assert mng is not None
    assert mng["flow_pri_vlan"][1] == [(0, 100)]
