"""Percepatan onboarding + metrik (perintah pemilik 2026-12-05).

Yang dijaga:
- Handler sync_olt_metrics memutuskan mode penuh/ringan: payload
  full (onboarding/manual) selalu penuh; siklus berkala penuh hanya
  bila inventaris penuh terakhir belum ada or berumur > 1 jam.
- Mode ringan is not menyentuh inventaris CLI dan hasilnya jujur
  inventory_skipped; mode penuh mencatat last_full_inventory_at.
- fetch_inventory membaca running-config, state, dan baseinfo
  sejajar di sesi terpisah (running-config 157 seconds di TGR tidak
  lagi menunggu bacaan lain).
"""

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.drivers.types import OltHealth, PonPortInfo
from app.drivers.zte_c300 import ZteC300Driver
from app.services import sync_service
from app.worker import handlers

NOW = datetime(2026, 12, 5, 17, 0, tzinfo=UTC)


# --- keputusan mode handler --------------------------------------------------

async def _handler_full(monkeypatch, *, payload, last_full):
    captured = {}

    async def fake_metrics(db, olt, driver, *, full=True, claim=None):
        captured["full"] = full
        return {}

    monkeypatch.setattr(sync_service, "sync_olt_metrics", fake_metrics)
    job = SimpleNamespace(payload=payload)
    olt = SimpleNamespace(last_full_inventory_at=last_full)
    await handlers.sync_olt_metrics(None, job, olt, None)
    return captured["full"]


@pytest.mark.asyncio
async def test_handler_payload_full_selalu_penuh(monkeypatch):
    assert await _handler_full(monkeypatch, payload={"full": True},
                               last_full=NOW) is True


@pytest.mark.asyncio
async def test_handler_belum_pernah_penuh(monkeypatch):
    assert await _handler_full(monkeypatch, payload={},
                               last_full=None) is True


@pytest.mark.asyncio
async def test_handler_siklus_berkala_ringan(monkeypatch):
    recent = datetime.now(UTC) - timedelta(minutes=20)
    assert await _handler_full(monkeypatch, payload={},
                               last_full=recent) is False


@pytest.mark.asyncio
async def test_handler_rekonsiliasi_sejam_penuh(monkeypatch):
    old = datetime.now(UTC) - timedelta(hours=2)
    assert await _handler_full(monkeypatch, payload=None,
                               last_full=old) is True


# --- mode ringan/penuh sync_olt_metrics --------------------------------------

class _MetricsDb:
    async def commit(self):
        pass

    async def rollback(self):
        pass

    async def refresh(self, _obj):
        pass


class _HealthDriver:
    async def fetch_health(self):
        return OltHealth(cpu_pct=10.0, snmp_read=True)

    async def fetch_optical(self, slot, port):
        return []

    async def fetch_provisioning(self):
        from app.drivers.types import OltProvisioning
        return OltProvisioning(profiles=[], onus={})

    async def list_pon_ports(self):
        return []

    async def fetch_inventory(self):
        from app.drivers.types import OltInventory
        return OltInventory(onus=[], vlan_ids=[], state_total=0,
                            state_unresolved=0)


def _patch_phases(monkeypatch, adopt):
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
        return await adopt(db, olt, None, now)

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


def _olt():
    return SimpleNamespace(
        id=31, host="192.0.2.31", cli_port=22, snmp_port=161,
        cpu_pct=None, ram_pct=None, temperature_c=None, uptime_seconds=None,
        software_version=None, sys_name=None, sys_location=None,
        cards=None, uplink_ports=None, health_cli_at=None,
        health_snmp_at=None, last_full_inventory_at=None)


@pytest.mark.asyncio
async def test_metrik_ringan_melewati_inventaris_cli(monkeypatch):
    async def adopt_terlarang(db, olt, driver, now):
        raise AssertionError("mode ringan is not boleh membaca inventaris CLI")

    _patch_phases(monkeypatch, adopt_terlarang)
    olt = _olt()
    out = await sync_service.sync_olt_metrics(
        _MetricsDb(), olt, _HealthDriver(), full=False)
    assert out["inventory_skipped"] is True
    assert olt.last_full_inventory_at is None


@pytest.mark.asyncio
async def test_metrik_penuh_mencatat_cap_inventaris(monkeypatch):
    async def adopt_ok(db, olt, driver, now):
        return {"onus_added": 1, "snapshot_complete": True,
                "description_changed_onu_ids": []}

    _patch_phases(monkeypatch, adopt_ok)
    olt = _olt()
    out = await sync_service.sync_olt_metrics(
        _MetricsDb(), olt, _HealthDriver(), full=True)
    assert out["onus_added"] == 1
    assert olt.last_full_inventory_at is not None


# --- inventaris paralel -------------------------------------------------------

_STATE = (
    "OnuIndex            Admin State   OMCC State   Phase State\n"
    "1/2/1:1    enable        enable       working\n"
    "1/2/1:2    enable        enable       working\n"
)
_BASEINFO = (
    "OnuIndex            Type        Mode    AuthInfo                State\n"
    "gpon-onu_1/2/1:1    ZTEG-F609   sn      SN:ZTEGAAA00001         ready\n"
    "gpon-onu_1/2/1:2    ZTEG-F609   sn      SN:ZTEGAAA00002         ready\n"
)
_CONFIG = (
    "interface gpon-onu_1/2/1:1\n  name Pelanggan_Satu\n!\n"
    "interface gpon-onu_1/2/1:2\n  name Pelanggan_Dua\n!\nend\n"
)


class _SlowCli:
    """CLI palsu yang membuktikan tumpang tindih: bacaan config
    menunggu bacaan state dimulai; berurutan = timeout."""

    def __init__(self, shared):
        self.shared = shared

    async def show(self, command, read_timeout=60):
        self.shared["sent"].append(command)
        if command == "show running-config":
            await asyncio.wait_for(self.shared["state_started"].wait(), 5)
            return _CONFIG
        if command == "show gpon onu state":
            self.shared["state_started"].set()
            return _STATE
        if command == "show vlan summary":
            return "VLAN 1\nVLAN 100\n"
        if command.startswith("show gpon onu baseinfo"):
            return _BASEINFO
        return ""


class _Ctx:
    def __init__(self, cli):
        self._cli = cli

    async def __aenter__(self):
        return self._cli

    async def __aexit__(self, *_exc):
        return None


@pytest.mark.asyncio
async def test_fetch_inventory_cabang_sejajar(monkeypatch):
    shared = {"sent": [], "state_started": asyncio.Event()}
    sessions = []

    def open_cli():
        sessions.append(1)
        return _Ctx(_SlowCli(shared))

    drv = ZteC300Driver("192.0.2.44", "u", "p", "telnet", 23, "c", 161)
    monkeypatch.setattr(drv, "_open_cli", open_cli)

    async def fake_pons():
        return [PonPortInfo(slot=2, port=1, ifindex=1)]

    monkeypatch.setattr(drv, "list_pon_ports", fake_pons)
    inv = await asyncio.wait_for(drv.fetch_inventory(), 10)
    assert {o.serial_number for o in inv.onus} == {"ZTEGAAA00001", "ZTEGAAA00002"}
    # Config, state/vlan, dan baseinfo berjalan di sesi terpisah.
    assert len(sessions) >= 3
    assert "show running-config" in shared["sent"]


# --- speed profile tanpa membangun running-config --------------------------

_TCONT_OUT = """show gpon profile tcont
Profile name :default
 Type           FBW(kbps)   ABW(kbps)   MBW(kbps)   PRIORITY   WEIGHT
 1              10000       0           0           N/A         N/A

Profile name :SMARTOLT-40M-UP
 Type           FBW(kbps)   ABW(kbps)   MBW(kbps)   PRIORITY   WEIGHT
 5              64          64          40000       N/A         N/A
"""

_TRAFFIC_OUT = """show gpon profile traffic
Profile name  :default
  SIR(kbps)           PIR(kbps)           CBS(kbytes)         PBS(kbytes)
 9953280             9953280             default             default

Profile name  :SMARTOLT-40M-DOWN
  SIR(kbps)           PIR(kbps)           CBS(kbytes)         PBS(kbytes)
 40000               40000               default             default
"""


def test_parse_gpon_profile_tcont_traffic():
    from app.drivers.zte_c320 import (
        _parse_gpon_tcont_profiles, _parse_gpon_traffic_profiles)
    up = _parse_gpon_tcont_profiles(_TCONT_OUT)
    assert [(p.name, p.kbps) for p in up] == [
        ("default", 10000), ("SMARTOLT-40M-UP", 40000)]
    dn = _parse_gpon_traffic_profiles(_TRAFFIC_OUT)
    assert [(p.name, p.kbps) for p in dn] == [
        ("default", 9953280), ("SMARTOLT-40M-DOWN", 40000)]


@pytest.mark.asyncio
async def test_list_traffic_profiles_tanpa_include(monkeypatch):
    shared = {"sent": [], "state_started": asyncio.Event()}

    class _ProfileCli(_SlowCli):
        async def show(self, command, read_timeout=60):
            self.shared["sent"].append(command)
            return {"show gpon profile tcont": _TCONT_OUT,
                    "show gpon profile traffic": _TRAFFIC_OUT}.get(command, "")

    drv = ZteC300Driver("192.0.2.44", "u", "p", "telnet", 23, "c", 161)
    monkeypatch.setattr(drv, "_open_cli", lambda: _Ctx(_ProfileCli(shared)))
    profiles = await drv.list_traffic_profiles()
    assert len(profiles) == 4
    assert not any("include" in c for c in shared["sent"])
