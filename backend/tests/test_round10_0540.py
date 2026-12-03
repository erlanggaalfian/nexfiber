"""Tes putaran 10 (2026-12-04 05:40 WIB): pencabutan VLAN uplink (D22),
batas previous_count attached-VLAN (P3), jarak 0 belum terukur (D24).

Semua lewat driver/transport palsu, tidak menyentuh perangkat nyata.
"""

import pytest

from app.core.exceptions import ValidationAppError
from app.drivers import zte_onu_actions as za
from app.drivers.errors import CommandValidationError
from app.drivers.types import DriverResult
from app.drivers.zte_c320 import (
    OID_ONU_DISTANCE,
    ZteC320Driver,
    _meters,
)
from app.schemas.onu import OnuDetail
from app.services import vlan_service


class ScriptedCli:
    """CLI palsu: keluaran per perintah dari skrip, `write` selalu [OK]."""

    def __init__(self, script=None):
        self.script = script or {}
        self.sent: list[str] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False

    async def send_command(self, command):
        self.sent.append(command)
        return self.script.get(command, "")

    async def show(self, command, read_timeout=None):
        self.sent.append(command)
        if command.startswith("show running-config interface"):
            name = command.rsplit(" ", 1)[-1]
            return (f"interface {name}\n switchport mode trunk\n"
                    f" switchport default vlan 1\n exit\n")
        return "Writing configuration into flash....[OK]"


def _driver(cli) -> ZteC320Driver:
    driver = ZteC320Driver(host="192.0.2.1", cli_username="u", cli_password="p",
                           cli_protocol="ssh", cli_port=22, snmp_community="c",
                           snmp_port=161)
    driver._open_cli = lambda: cli  # noqa: SLF001 - test seam
    return driver


# --- D22: pencabutan VLAN uplink -------------------------------------------

async def test_set_vlan_ports_cabut_port():
    cli = ScriptedCli()
    result = await _driver(cli).set_vlan_ports(
        100, {"gei_1/5/1": "tagged"}, removed_ports=("gei_1/5/2",))
    assert result.success
    assert cli.sent == [
        "show running-config interface gei_1/5/1",
        "configure terminal", "interface gei_1/5/1",
        "switchport vlan 100 tag", "exit", "exit",
        "configure terminal", "interface gei_1/5/2", "no switchport vlan 100",
        "exit", "exit",
        "write",
    ]


async def test_set_vlan_ports_60591_lepas_pvid_port_itu_saja():
    cli = ScriptedCli({
        "no switchport vlan 100": "%Code 60591 : VLAN is the default VLAN",
    })
    # Panggilan pertama per port gagal 60591; ulangan sesudah lepas PVID
    # harus lolos, jadi skrip diganti sesudah perintah default terkirim.
    original = cli.send_command

    async def send(command):
        out = await original(command)
        if command == "no switchport default vlan":
            cli.script["no switchport vlan 100"] = ""
        return out

    cli.send_command = send
    result = await _driver(cli).set_vlan_ports(
        100, {}, removed_ports=("gei_1/5/2", "gei_1/5/3"))
    assert result.success
    # Port pertama: cabut gagal, lepas PVID, cabut ulang. Port kedua
    # sesudahnya tidak kehilangan PVID-nya (tidak ada default vlan kedua).
    assert cli.sent.count("no switchport default vlan") == 1
    assert cli.sent.count("no switchport vlan 100") == 3
    assert cli.sent[-1] == "write"


async def test_set_vlan_ports_cabut_yang_sudah_tidak_ada_ditoleransi():
    cli = ScriptedCli({
        "no switchport vlan 100": "%Error 20200: The VLAN does not exist on port",
    })
    result = await _driver(cli).set_vlan_ports(
        100, {"gei_1/5/1": "untagged"}, removed_ports=("gei_1/5/2",))
    assert result.success


async def test_set_vlan_ports_port_dipasang_dan_dicabut_ditolak():
    cli = ScriptedCli()
    with pytest.raises(CommandValidationError):
        await _driver(cli).set_vlan_ports(
            100, {"gei_1/5/1": "tagged"}, removed_ports=("gei_1/5/1",))
    assert cli.sent == []


class PortsDriver:
    def __init__(self, success=True):
        self.success, self.calls = success, []

    async def set_vlan_ports(self, vlan_id, ports, removed_ports=()):
        self.calls.append((vlan_id, ports, removed_ports))
        return DriverResult(success=self.success, raw_command="switchport",
                            raw_output="", message="" if self.success else "ditolak")


class FakeJob:
    def __init__(self, payload):
        self.payload = payload
        self.id = 1
        self.created_by = 1
        self.result = None


class PortsDb:
    def __init__(self, obj):
        self.obj = obj

    async def get(self, _model, _pk):
        return self.obj

    async def commit(self):
        pass


async def _noop_log(*_a, **_kw):
    return None


@pytest.fixture(autouse=True)
def _allow_writes(monkeypatch):
    monkeypatch.setattr("app.services.onu_service.settings.allow_write_commands", True)
    monkeypatch.setattr(vlan_service, "log_activity", _noop_log)


async def test_push_ports_cabut_port_dihitung_dari_db():
    from app.models.vlan import Vlan

    vlan = Vlan(id=3, olt_id=8, vlan_id=100, name="INTERNET",
                uplink_ports={"gei_1/5/1": "tagged", "gei_1/5/2": "untagged"})
    driver = PortsDriver()
    out = await vlan_service.push_ports(
        PortsDb(vlan),
        FakeJob({"vlan_db_id": 3, "ports": {"gei_1/5/1": "tagged"}}), driver)
    assert driver.calls == [(100, {"gei_1/5/1": "tagged"}, ("gei_1/5/2",))]
    assert vlan.uplink_ports == {"gei_1/5/1": "tagged"}
    assert out["removed_ports"] == ["gei_1/5/2"]


async def test_push_ports_cabut_semua_port():
    from app.models.vlan import Vlan

    vlan = Vlan(id=3, olt_id=8, vlan_id=100, name="INTERNET",
                uplink_ports={"gei_1/5/1": "tagged"})
    driver = PortsDriver()
    out = await vlan_service.push_ports(
        PortsDb(vlan),
        FakeJob({"vlan_db_id": 3, "ports": {}, "removed_ports": ["gei_1/5/1"]}),
        driver)
    assert driver.calls == [(100, {}, ("gei_1/5/1",))]
    assert vlan.uplink_ports == {}
    assert out["removed_ports"] == ["gei_1/5/1"]


async def test_push_ports_kosong_tanpa_cabut_tetap_ditolak():
    from app.models.vlan import Vlan

    vlan = Vlan(id=3, olt_id=8, vlan_id=100, name="INTERNET")
    driver = PortsDriver()
    with pytest.raises(ValidationAppError):
        await vlan_service.push_ports(
            PortsDb(vlan), FakeJob({"vlan_db_id": 3, "ports": {}}), driver)
    assert driver.calls == []


# --- P3: batas previous_count attached-VLAN --------------------------------

def test_attached_vlans_previous_count_menghapus_sisa():
    cmds = za.build_attached_vlans(4, 1, 11, [15], previous_count=3)
    assert cmds.count("no service-port 1") == 1
    assert "no service-port 2" in cmds
    assert "no service-port 3" in cmds
    assert "service-port 1 vport 1 user-vlan 15 vlan 15" in cmds
    assert not [c for c in cmds if c.startswith("service-port 2")]


@pytest.mark.parametrize("previous", [129, 100000, -1, "3", True, 1.5])
def test_attached_vlans_previous_count_mustahil_ditolak(previous):
    with pytest.raises(CommandValidationError):
        za.build_attached_vlans(4, 1, 11, [15], previous_count=previous)


# --- D24: jarak 0 = belum terukur ------------------------------------------

def test_meters_nol_bukan_jarak():
    assert _meters("0 m") is None
    assert _meters("0.00(km)") is None
    assert _meters("1832 m") == 1832
    assert _meters("1.83(km)") == 1830


async def test_distance_snmp_nol_jadi_none(monkeypatch):
    driver = _driver(ScriptedCli())

    async def fake_bulkwalk(base_oid):
        if base_oid == OID_ONU_DISTANCE:
            return [(f"{OID_ONU_DISTANCE}.285279745.40", 0),
                    (f"{OID_ONU_DISTANCE}.285279745.41", 2500)]
        return []

    monkeypatch.setattr(driver._snmp, "bulkwalk", fake_bulkwalk)
    prov = await driver.fetch_provisioning()
    by_id = {o.onu_id: o.distance_m for o in prov.onus}
    assert by_id == {40: None, 41: 2500}


def test_onu_detail_distance_nol_tersaji_none():
    assert OnuDetail._jarak_sah(0) is None
    assert OnuDetail._jarak_sah(-5) is None
    assert OnuDetail._jarak_sah(None) is None
    assert OnuDetail._jarak_sah(True) is None
    assert OnuDetail._jarak_sah(1832) == 1832
