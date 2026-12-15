"""Putaran 171 E/F: parse+rakit inventaris berjalan di thread pekerja.

Enam parser konfigurasi memindai running-config penuh satu per
satu di event loop worker (terukur sekitar 100 ms per 1 MB;
OLT besar 3,5 MB memblokir loop sekitar 350 ms tiap inventaris
penuh). _assemble_inventory kini murni CPU dan dipanggil lewat
asyncio.to_thread; tes ini mengunci dua hal: hasil rakitan sama
dengan jalur lama (paritas fixture nyata) dan perakitan memang
terjadi di luar thread event loop.
"""

import threading
from pathlib import Path

from app.drivers.zte_c320 import (
    ZteC320Driver,
    _assemble_inventory,
    _parse_onu_baseinfo,
    _parse_onu_state,
)

FIXTURES = Path(__file__).parent / "fixtures" / "cli"


def _driver() -> ZteC320Driver:
    return ZteC320Driver(
        host="10.0.0.1", cli_username="a", cli_password="b",
        cli_protocol="ssh", cli_port=22,
        snmp_community="public", snmp_port=161,
    )


def _fixture_inputs():
    state_text = (FIXTURES / "zte_show_gpon_onu_state.txt").read_text()
    config_text = (FIXTURES / "zte_show_running_config_inventory.txt").read_text()
    vlan_text = (FIXTURES / "zte_show_vlan_summary.txt").read_text()
    baseinfo = _parse_onu_baseinfo(
        (FIXTURES / "zte_show_gpon_onu_baseinfo.txt").read_text())
    states = _parse_onu_state(state_text)
    return config_text, state_text, vlan_text, states, baseinfo


def test_assemble_inventory_parity_with_fixtures():
    config_text, state_text, vlan_text, states, baseinfo = _fixture_inputs()
    assert states and baseinfo
    inv = _assemble_inventory(
        config_text, state_text, vlan_text, states, baseinfo, 16)
    assert inv.state_total == len(states)
    resolved = [s for s in states
                if baseinfo.get((s.slot, s.port, s.onu_id), (None, None))[0]]
    assert len(inv.onus) == len(resolved)
    assert inv.state_unresolved == inv.state_total - len(resolved)
    assert inv.vlan_ids
    for snap in inv.onus:
        assert snap.serial_number
        assert snap.serial_number == baseinfo[
            (snap.slot, snap.port, snap.onu_id)][0]


def test_assemble_inventory_unresolved_without_baseinfo():
    config_text, state_text, vlan_text, states, _baseinfo = _fixture_inputs()
    inv = _assemble_inventory(config_text, state_text, vlan_text, states, {}, 16)
    assert inv.onus == []
    assert inv.state_unresolved == inv.state_total == len(states)


async def test_fetch_inventory_assembles_off_event_loop(monkeypatch):
    driver = _driver()

    async def _empty_walk(_oid):
        return []

    monkeypatch.setattr(driver._snmp, "bulkwalk", _empty_walk)
    state_text = (FIXTURES / "zte_show_gpon_onu_state.txt").read_text()
    baseinfo_text = (FIXTURES / "zte_show_gpon_onu_baseinfo.txt").read_text()

    class FakeCli:
        async def show(self, command: str, read_timeout: float = 60) -> str:
            if command == "show gpon onu state":
                return state_text
            if command == "show vlan summary":
                return (FIXTURES / "zte_show_vlan_summary.txt").read_text()
            if command == "show running-config":
                return (FIXTURES
                        / "zte_show_running_config_inventory.txt").read_text()
            if command.endswith("gpon-olt_1/6/1"):
                return baseinfo_text
            return "%Error 20202: Invalid input detected at '^' marker."

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return None

    monkeypatch.setattr(driver, "_open_cli", lambda: FakeCli())

    import app.drivers.zte_c320 as mod

    seen: dict[str, int] = {}
    real = mod._assemble_inventory

    def spy(*args):
        seen["tid"] = threading.get_ident()
        return real(*args)

    monkeypatch.setattr(mod, "_assemble_inventory", spy)
    inv = await driver.fetch_inventory()
    assert inv.state_total > 0
    assert seen["tid"] != threading.get_ident()
