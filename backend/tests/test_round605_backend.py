"""Putaran 605 (rotasi integrasi perangkat): instance ifTable adalah
tepat satu subidentifier sesudah OID kolomnya (ifName/ifDescr/
ifOperStatus/ifAdminStatus/ifHighSpeed.<ifindex>). Baris walk yang
suffix-nya lebih dalam dari itu (agen/proxy rusak, MIB bergeser)
bukan instance kolom tersebut: komponen terakhirnya tidak boleh
dinilai sebagai ifindex, karena status, kecepatan terukur, dan
ifindex PON lalu menempel ke port yang tidak pernah melaporkannya.
"""

from app.drivers import zte_c320 as zc
from app.drivers.zte_c320 import ZteC320Driver

PON_IDX = 285278721  # gpon_1/2/1 pada fixture WNG
UPLINK_IDX = zc.UPLINK_IFINDEX_BASE + 3 * 256 + 2  # slot 3 port 2


def test_deeper_ifname_row_does_not_map_pon():
    name = [(f"{zc.OID_IF_NAME}.999.{PON_IDX}", "gpon_1/2/1")]
    oper = [(f"{zc.OID_IF_OPER_STATUS}.{PON_IDX}", 1)]
    assert zc._parse_pon_oper_states(name, oper) == {}


def test_deeper_ifdescr_row_does_not_map_pon():
    name = [(f"{zc.OID_IF_DESCR}.999.10", "gpon-olt_1/2/1")]
    oper = [(f"{zc.OID_IF_OPER_STATUS}.10", 1)]
    assert zc._parse_pon_oper_states(name, oper) == {}


def test_deeper_status_row_does_not_claim_pon_state():
    name = [(f"{zc.OID_IF_NAME}.{PON_IDX}", "gpon_1/2/1")]
    oper = [(f"{zc.OID_IF_OPER_STATUS}.999.{PON_IDX}", 2)]
    assert zc._parse_pon_oper_states(name, oper) == {}
    admin = [(f"{zc.OID_IF_ADMIN_STATUS}.999.{PON_IDX}", 2)]
    assert zc._parse_pon_admin_states(name, admin) == {}


def test_deeper_status_row_does_not_conflict_exact_row():
    name = [(f"{zc.OID_IF_NAME}.{PON_IDX}", "gpon_1/2/1")]
    oper = [(f"{zc.OID_IF_OPER_STATUS}.{PON_IDX}", 1),
            (f"{zc.OID_IF_OPER_STATUS}.999.{PON_IDX}", 2)]
    assert zc._parse_pon_oper_states(name, oper) == {(2, 1): "up"}


def test_exact_rows_still_map_pon_state():
    name = [(f"{zc.OID_IF_NAME}.{PON_IDX}", "gpon_1/2/1")]
    oper = [(f"{zc.OID_IF_OPER_STATUS}.{PON_IDX}", 1)]
    assert zc._parse_pon_oper_states(name, oper) == {(2, 1): "up"}


def test_deeper_highspeed_row_is_not_measured_speed():
    high = [(f"{zc.OID_IF_HIGH_SPEED}.999.{UPLINK_IDX}", "10000")]
    oper = [(f"{zc.OID_IF_OPER_STATUS}.{UPLINK_IDX}", "1")]
    assert zc._actual_speeds_from_snmp(high, oper) == {}


def test_deeper_oper_row_does_not_prove_uplink_up():
    high = [(f"{zc.OID_IF_HIGH_SPEED}.{UPLINK_IDX}", "10000")]
    oper = [(f"{zc.OID_IF_OPER_STATUS}.999.{UPLINK_IDX}", "1")]
    assert zc._actual_speeds_from_snmp(high, oper) == {}


def test_exact_speed_rows_still_accepted():
    high = [(f"{zc.OID_IF_HIGH_SPEED}.{UPLINK_IDX}", "10000")]
    oper = [(f"{zc.OID_IF_OPER_STATUS}.{UPLINK_IDX}", "1")]
    assert zc._actual_speeds_from_snmp(high, oper) == {(3, 2): 10000}


async def test_list_pon_ports_ignores_deeper_ifname_row(monkeypatch):
    driver = ZteC320Driver(
        host="192.0.2.1", cli_username="u", cli_password="p",
        cli_protocol="ssh", cli_port=22, snmp_community="c",
        snmp_port=161,
    )

    async def fake_bulkwalk(base_oid):
        if base_oid == zc.OID_IF_NAME:
            return [
                (f"{zc.OID_IF_NAME}.{PON_IDX}.7", "gpon_1/2/1"),
                (f"{zc.OID_IF_NAME}.285278722", "gpon_1/2/2"),
            ]
        return []

    monkeypatch.setattr(driver._snmp, "bulkwalk", fake_bulkwalk)
    ports = await driver.list_pon_ports()
    assert [(p.slot, p.port, p.ifindex) for p in ports] == [
        (2, 2, 285278722)]
