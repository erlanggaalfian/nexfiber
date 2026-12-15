"""Tab Uplink lengkap: semua interface, LACP, VLAN tag/untag utuh,
status tautan, dan speed terukur (keluhan pemilik 2026-12-08).

Transkrip di bawah adalah bentuk keluaran nyata GBB/TGR
(2026-12-08) dengan deskripsi digenerikkan.
"""

import pytest

from app.drivers import zte_c320 as drv
from app.drivers.zte_c300 import ZteC300Driver

PORT_STATUS = """--------------------------------------------------------------------------------
     Port      hybrid  Native Negotiation  Speed  Duplex Flow-   Admin      Link
               Status  VLAN     auto       (Mbps)        Ctrl    Status
--------------------------------------------------------------------------------
{row}
"""

CARDS_GBB = (
    "Rack Shelf Slot CfgType RealType Port  HardVer SoftVer         Status\n"
    "1    1     1    GTGO    GTGOE    8     V1.0.0  V2.1.0          INSERVICE\n"
    "1    1     3    SMXA    SMXA     3     V1.0.0  V2.1.0          INSERVICE\n"
    "1    1     4    SMXA             3                             OFFLINE\n"
)

CARDS_TGR = (
    "Rack Shelf Slot CfgType RealType Port  HardVer SoftVer         Status\n"
    "1    1     10   SCXN    SCXN     4     V1.0.0  V2.1.0          STANDBY\n"
    "1    1     19   HUVQ    HUVQ     4     V1.0.0  V2.1.0          INSERVICE\n"
    "1    1     20   HUVQ    HUVQ     4     V1.0.0  V2.1.0          INSERVICE\n"
)

STATUS_ROWS = {
    "gei_1/3/1": "gei_1/3/1      optical  1       enable     auto    full  disable activate   down",
    "xgei_1/3/2": "xgei_1/3/2     optical  1       disable    10000   full  disable activate   up",
    "gei_1/3/3": "gei_1/3/3      electric 1       enable     auto    full  disable activate   down",
    "gei_1/4/1": "gei_1/4/1      optical  1       enable     auto    full  disable deactivate down",
    "xgei_1/4/2": "xgei_1/4/2     optical  1       disable    10000   full  disable deactivate down",
    "gei_1/4/3": "gei_1/4/3      electric 1       enable     auto    full  disable deactivate down",
    "gei_1/10/1": "gei_1/10/1     optical  1       disable    1000    full  disable activate   up",
    "gei_1/10/2": "gei_1/10/2     optical  1       disable    1000    full  disable activate   up",
    "xgei_1/19/1": "xgei_1/19/1    optical  1       disable    10000   full  disable activate   up",
    "gei_1/19/3": "gei_1/19/3     optical  1       enable     auto    full  disable deactivate down",
    "xgei_1/20/1": "xgei_1/20/1    optical  1       disable    10000   full  disable deactivate down",
}

STANZAS = {
    "xgei_1/3/2": """interface xgei_1/3/2
  no shutdown
  no negotiation auto
  speed 10000
  description Up_Link
  switchport mode trunk
  switchport vlan 1,15,100 tag
  switchport vlan 200 untag
!
end""",
    "gei_1/10/1": """interface gei_1/10/1
  no shutdown
  no negotiation auto
  speed 1000
  smartgroup 1 mode active
  switchport mode trunk
  switchport vlan 1,200 tag
!
end""",
    "gei_1/10/2": """interface gei_1/10/2
  no shutdown
  no negotiation auto
  speed 1000
  smartgroup 1 mode active
  switchport mode trunk
  switchport vlan 1,200 tag
!
end""",
    "smartgroup1": """interface smartgroup1
  smartgroup load-balance src-ip
  smartgroup mode 802.3ad
  switchport mode trunk
  switchport vlan 1,200 tag
  switchport vlan 300-302 untag
!
end""",
    "xgei_1/19/1": """interface xgei_1/19/1
  no shutdown
  no negotiation auto
  speed 10000
  description Uplink_SFP
  switchport mode trunk
  switchport vlan 1,8,11-15,21 tag
  switchport vlan 30-31,100 tag
!
end""",
}


def _driver(cards: str, groups: dict[int, str] | None = None,
            speeds: dict[tuple[int, int], int] | None = None):
    driver = object.__new__(drv.ZteC320Driver)
    driver._host = "192.0.2.9"
    driver._cli_port = 23
    driver.MAX_SLOT = 64
    seen: list[str] = []

    class FakeCli:
        async def show(self, command: str) -> str:
            seen.append(command)
            if command == "show card":
                return cards
            if command.startswith("show interface port-status "):
                name = command.rsplit(" ", 1)[-1]
                row = STATUS_ROWS.get(name)
                if row is None:
                    return "%Error 20202: Invalid input detected at '^' marker."
                return PORT_STATUS.format(row=row)
            if command.startswith("show running-config interface "):
                name = command.rsplit(" ", 1)[-1]
                body = STANZAS.get(name)
                if body is None:
                    return f"interface {name}\n!\nend"
                return body
            if command.startswith("show interface smartgroup"):
                gid = int(command.rsplit("smartgroup", 1)[-1])
                state = (groups or {}).get(gid)
                if state is None:
                    return "%Code 1001: Error, no such an interface exist."
                return state
            return "%Error 20202: Invalid input detected at '^' marker."

        async def send_command(self, command: str) -> str:
            return await self.show(command)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return None

    class FakeSnmp:
        async def bulkwalk(self, oid: str):
            base = drv.UPLINK_IFINDEX_BASE
            rows = []
            for (slot, port), speed in (speeds or {}).items():
                idx = base + slot * 256 + port
                if oid == drv.OID_IF_HIGH_SPEED:
                    rows.append((f"{oid}.{idx}", str(speed)))
                elif oid == drv.OID_IF_OPER_STATUS:
                    rows.append((f"{oid}.{idx}", "1"))
            return rows

    driver._open_cli = lambda: FakeCli()
    driver._snmp = FakeSnmp()
    drv._UPLINK_NAMES_CACHE.clear()
    return driver, seen


@pytest.mark.asyncio
async def test_semua_interface_terbaca_termasuk_xgei_dan_status():
    """Kartu SMXA campuran: port 2 xgei adalah uplink yang bekerja;
    probe per kartu lama membuangnya."""
    driver, _seen = _driver(CARDS_GBB, speeds={(3, 2): 10000})
    rows = await driver.fetch_interfaces()
    by_name = {r.name: r for r in rows}
    assert sorted(by_name) == [
        "gei_1/3/1", "gei_1/3/3", "gei_1/4/1", "gei_1/4/3",
        "xgei_1/3/2", "xgei_1/4/2"]
    up = by_name["xgei_1/3/2"]
    assert up.link == "up"
    assert up.actual_speed_mbps == 10000
    assert up.description == "Up_Link"
    assert up.mode == "trunk"
    assert up.tagged_vlans == "1,15,100"
    assert up.untagged_vlans == "200"
    assert by_name["gei_1/3/1"].link == "down"
    assert by_name["gei_1/3/1"].actual_speed_mbps is None


@pytest.mark.asyncio
async def test_lacp_smartgroup_dan_anggota_terbaca():
    driver, _seen = _driver(
        CARDS_TGR,
        groups={1: "smartgroup1 is up,  line protocol is up,  detect status is OK\n"},
        speeds={(10, 1): 1000, (10, 2): 1000, (19, 1): 10000})
    rows = await driver.fetch_interfaces()
    by_name = {r.name: r for r in rows}
    # Kartu HUVQ slot 19/20 (C300 MAX_SLOT) ikut terbaca.
    assert "xgei_1/19/1" in by_name and "xgei_1/20/1" in by_name
    member = by_name["gei_1/10/1"]
    assert member.lacp_group == 1 and member.lacp_mode == "active"
    assert member.actual_speed_mbps == 1000
    group = by_name["smartgroup1"]
    assert group.kind == "smartgroup"
    assert group.link == "up"
    assert group.members == ["gei_1/10/1", "gei_1/10/2"]
    assert group.actual_speed_mbps == 2000
    assert group.lacp_mode == "802.3ad"
    assert group.tagged_vlans == "1,200"
    assert group.untagged_vlans == "300,301,302"
    assert by_name["xgei_1/19/1"].tagged_vlans == \
        "1,8,11,12,13,14,15,21,30,31,100"


def test_parse_smartgroup_state():
    assert drv._parse_smartgroup_state(
        "smartgroup1 is up,  line protocol is down,  detect status is OK"
    ) == ("up", "down")
    assert drv._parse_smartgroup_state(
        "%Code 1001: Error, no such an interface exist.") is None


def test_decode_uplink_ifindex_dan_kecepatan_terukur():
    base = drv.UPLINK_IFINDEX_BASE
    assert drv._decode_uplink_ifindex(base + 3 * 256 + 2) == (3, 2)
    assert drv._decode_uplink_ifindex(base - 1) is None
    assert drv._decode_uplink_ifindex(base + 999 * 256) is None
    high = [(f"1.3.6.1.2.1.31.1.1.1.15.{base + 3 * 256 + 2}", "10000"),
            (f"1.3.6.1.2.1.31.1.1.1.15.{base + 3 * 256 + 1}", "1000")]
    oper = [(f"1.3.6.1.2.1.2.2.1.8.{base + 3 * 256 + 2}", "1"),
            (f"1.3.6.1.2.1.2.2.1.8.{base + 3 * 256 + 1}", "2")]
    # Port mati melaporkan speed nominal: tidak dipercaya.
    assert drv._actual_speeds_from_snmp(high, oper) == {(3, 2): 10000}


def test_c300_max_slot_mencakup_kartu_uplink_19_20():
    assert ZteC300Driver.MAX_SLOT >= 20
    cards = drv._parse_cards(CARDS_TGR, max_slot=ZteC300Driver.MAX_SLOT)
    assert {c.slot for c in cards} == {10, 19, 20}


def test_parse_stanza_smartgroup_dan_anggota():
    config = STANZAS["gei_1/10/1"] + "\n" + STANZAS["smartgroup1"]
    parsed = drv.parse_uplink_config(config)
    assert parsed["gei_1/10/1"]["lacp_group"] == 1
    assert parsed["gei_1/10/1"]["lacp_mode"] == "active"
    assert parsed["smartgroup1"]["lacp_mode"] == "802.3ad"
    assert parsed["smartgroup1"]["lacp_load_balance"] == "src-ip"
    assert parsed["smartgroup1"]["tagged_vlans"] == "1,200"


def test_inversi_stanza_ke_keanggotaan_vlan():
    """Inversi stanza TGR: anggota smartgroup membawa VLAN
    grupnya, smartgroup sendiri not kunci port, port tanpa
    switchport is not muncul."""
    config = "\n".join([STANZAS["gei_1/10/1"], STANZAS["gei_1/10/2"],
                        STANZAS["smartgroup1"], STANZAS["xgei_1/19/1"]])
    inverted = drv.invert_uplink_stanzas(drv.parse_uplink_config(config))
    assert inverted is not None
    mapping, names = inverted
    assert names == ["gei_1/10/1", "gei_1/10/2", "xgei_1/19/1"]
    assert mapping[200] == {"gei_1/10/1": "tagged", "gei_1/10/2": "tagged"}
    # Rentang untag grup (300-302) diwarisi kedua anggota.
    assert mapping[301] == {"gei_1/10/1": "untagged", "gei_1/10/2": "untagged"}
    assert mapping[12] == {"xgei_1/19/1": "tagged"}
    assert mapping[1] == {"gei_1/10/1": "tagged", "gei_1/10/2": "tagged",
                          "xgei_1/19/1": "tagged"}


def test_inversi_stanza_tidak_utuh_dilewati():
    """Token VLAN rusak membuat inversi None: sinkron tidak
    boleh menyimpulkan port is not membawa VLAN."""
    rusak = ("interface gei_1/3/1\n"
             " switchport mode trunk\n"
             " switchport vlan 100,abc tag\n"
             "!\n")
    assert drv.invert_uplink_stanzas(drv.parse_uplink_config(rusak)) is None


def test_inventaris_membawa_keanggotaan_vlan_uplink():
    """_assemble_inventory menginversi stanza running-config
    yang sama dengan yang diparse for ONU."""
    config = STANZAS["xgei_1/3/2"]
    inv = drv._assemble_inventory(config, "", "1 15 100 200", [], {}, 64)
    assert inv.uplink_port_names == ["xgei_1/3/2"]
    assert inv.uplink_vlan_ports == {
        1: {"xgei_1/3/2": "tagged"},
        15: {"xgei_1/3/2": "tagged"},
        100: {"xgei_1/3/2": "tagged"},
        200: {"xgei_1/3/2": "untagged"},
    }


@pytest.mark.asyncio
async def test_stanza_cache_dan_force():
    """Bacaan kedua tanpa force memakai stanza cache (tanpa
    perintah stanza); force membaca stanza live lagi. Status
    tetap live di kedua bacaan."""
    driver, seen = _driver(CARDS_GBB, speeds={(3, 2): 10000})
    await driver.fetch_interfaces()
    seen.clear()
    rows = await driver.fetch_interfaces()
    assert not any(c.startswith("show running-config interface") for c in seen)
    assert any(c.startswith("show interface port-status") for c in seen)
    by_name = {r.name: r for r in rows}
    assert by_name["xgei_1/3/2"].tagged_vlans == "1,15,100"
    seen.clear()
    await driver.fetch_interfaces(force=True)
    assert any(c.startswith("show running-config interface") for c in seen)
