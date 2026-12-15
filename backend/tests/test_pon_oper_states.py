"""Parser status oper port PON dari walk SNMP nama interface + ifOperStatus.

Fixture meniru bentuk nyata OLT WNG (C320, probe read-only 2026-12-02):
ifName "gpon_1/2/1" dengan ifindex 285278721, uplink "xgei_1/3/2",
manajemen "Mng1". Bentuk lama ifDescr "gpon-olt_1/2/1" juga diterima;
deskripsi operator ("OTB-A.6-...") is not boleh ikut terpetakan.
"""
from app.drivers.zte_c320 import _parse_pon_oper_states

IFNAME = [
    ("1.3.6.1.2.1.31.1.1.1.1.285278721", "gpon_1/2/1"),
    ("1.3.6.1.2.1.31.1.1.1.1.285278722", "gpon_1/2/2"),
    ("1.3.6.1.2.1.31.1.1.1.1.285278978", "xgei_1/3/2"),
    ("1.3.6.1.2.1.31.1.1.1.1.654311425", "Mng1"),
]

IFDESCR_LAMA = [
    ("1.3.6.1.2.1.2.2.1.2.10", "gpon-olt_1/2/1"),
    ("1.3.6.1.2.1.2.2.1.2.11", "OTB-A.08-to Blimbing Niru"),
]

OPER = [
    ("1.3.6.1.2.1.2.2.1.8.285278721", "1"),
    ("1.3.6.1.2.1.2.2.1.8.285278722", "down(2)"),
    ("1.3.6.1.2.1.2.2.1.8.285278978", "1"),
    ("1.3.6.1.2.1.2.2.1.8.654311425", "2"),
    ("1.3.6.1.2.1.2.2.1.8.99", "1"),
]


def test_parse_pon_oper_states_from_ifname():
    assert _parse_pon_oper_states(IFNAME, OPER) == {(2, 1): "up", (2, 2): "down"}


def test_parse_pon_oper_states_from_legacy_ifdescr():
    oper = [("1.3.6.1.2.1.2.2.1.8.10", 1), ("1.3.6.1.2.1.2.2.1.8.11", "1")]
    assert _parse_pon_oper_states(IFDESCR_LAMA, oper) == {(2, 1): "up"}


def test_parse_pon_oper_states_empty_walk_is_empty():
    assert _parse_pon_oper_states([], []) == {}
    assert _parse_pon_oper_states(IFNAME, []) == {}
