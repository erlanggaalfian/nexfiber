"""Parser status oper port PON dari walk SNMP ifDescr + ifOperStatus.

Fixture meniru bentuk baris bulkwalk: (oid, nilai). ifindex = komponen
terakhir OID. Nilai oper bervariasi antar stack: "1", "up(1)", integer.
"""
from app.drivers.zte_c320 import _parse_pon_oper_states

DESCR = [
    ("1.3.6.1.2.1.2.2.1.2.10", "gpon-olt_1/2/1"),
    ("1.3.6.1.2.1.2.2.1.2.11", "gpon-olt_1/2/2"),
    ("1.3.6.1.2.1.2.2.1.2.12", "GPON-OLT_1/2/3"),
    ("1.3.6.1.2.1.2.2.1.2.13", "gpon-onu_1/2/3:5"),
    ("1.3.6.1.2.1.2.2.1.2.14", "gei_1/19/1"),
]

OPER = [
    ("1.3.6.1.2.1.2.2.1.8.10", "1"),
    ("1.3.6.1.2.1.2.2.1.8.11", "down(2)"),
    ("1.3.6.1.2.1.2.2.1.8.12", 1),
    ("1.3.6.1.2.1.2.2.1.8.99", "1"),
]


def test_parse_pon_oper_states_maps_only_olt_ports():
    assert _parse_pon_oper_states(DESCR, OPER) == {
        (2, 1): "up",
        (2, 2): "down",
        (2, 3): "up",
    }


def test_parse_pon_oper_states_empty_walk_is_empty():
    assert _parse_pon_oper_states([], []) == {}
    assert _parse_pon_oper_states(DESCR, []) == {}
