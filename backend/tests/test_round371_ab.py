"""Putaran 371 A/B: angka potret uplink di luar domain parser.

Baris tab Uplink hidup di JSONB olts.uplink_snapshot tanpa
constraint isi, dan InterfaceOut menerimanya sebagai int polos.
Parser driver membingkai pvid 1..4094, mtu 1..16384, grup LACP
1..255, dan kecepatan terukur per port 1..1.000.000 Mbps (0 =
tanpa bacaan), tetapi potret warisan atau suntingan manual
dengan pvid 99999, mtu -5, actual_speed_mbps -100, atau
lacp_group 9999 lolos apa adanya dan tampil sebagai fakta port.
Bool true pun menjadi pvid 1 lewat koersi int longgar, dan mtu
pecahan menggagalkan validasi sehingga seluruh potret dibuang.
Nilai di luar domain bukan pengukuran: field itu menjadi tanpa
bacaan (None), pola PercentFloat putaran 368, dan baris serta
potretnya tetap tampil karena identitas portnya sah. Plafon
kecepatan 16.000.000 memberi ruang jumlah smartgroup (member
aktif dijumlahkan) jauh di atas plafon per port parser.
"""

from datetime import datetime, timezone
from types import SimpleNamespace

from app.schemas.olt import InterfaceOut
from app.services import olt_service


def test_angka_uplink_mustahil_menjadi_tanpa_bacaan():
    row = InterfaceOut(
        name="xgei_1/19/1", pvid=99999, mtu=-5,
        actual_speed_mbps=-100, lacp_group=9999)
    assert row.name == "xgei_1/19/1"
    assert row.pvid is None
    assert row.mtu is None
    assert row.actual_speed_mbps is None
    assert row.lacp_group is None


def test_angka_uplink_nol_dan_batas_atas_lebih():
    row = InterfaceOut(
        name="gei_1/3/1", pvid=0, mtu=16385,
        actual_speed_mbps=0, lacp_group=256)
    assert row.pvid is None
    assert row.mtu is None
    assert row.actual_speed_mbps is None
    assert row.lacp_group is None
    row = InterfaceOut(name="smartgroup1", kind="smartgroup",
                       actual_speed_mbps=2147483647)
    assert row.actual_speed_mbps is None


def test_angka_uplink_batas_dan_sah_tetap():
    row = InterfaceOut(
        name="xgei_1/19/1", pvid=4094, mtu=16384,
        actual_speed_mbps=10000, lacp_group=255)
    assert row.pvid == 4094
    assert row.mtu == 16384
    assert row.actual_speed_mbps == 10000
    assert row.lacp_group == 255
    # Jumlah smartgroup sah di atas plafon per port parser tetap.
    row = InterfaceOut(name="smartgroup1", kind="smartgroup",
                       actual_speed_mbps=2000000, pvid=1, mtu=1,
                       lacp_group=1)
    assert row.actual_speed_mbps == 2000000
    assert row.pvid == 1
    assert row.mtu == 1
    assert row.lacp_group == 1
    row = InterfaceOut(name="gei_1/3/1", pvid="100")
    assert row.pvid == 100


def test_angka_uplink_bool_dan_pecahan_tanpa_bacaan():
    row = InterfaceOut(
        name="gei_1/3/1", pvid=True, mtu=1500.9,
        actual_speed_mbps=1000.0, lacp_group="1_0")
    assert row.pvid is None
    assert row.mtu is None
    assert row.actual_speed_mbps is None
    assert row.lacp_group is None


def test_potret_uplink_korup_tidak_dibuang_seluruhnya():
    olt_id = 371001
    olt_service._interfaces_cache.pop(olt_id, None)
    olt = SimpleNamespace(
        id=olt_id,
        uplink_snapshot=[{
            "name": "xgei_1/19/1", "pvid": 99999, "mtu": 1500.9,
            "actual_speed_mbps": -100, "lacp_group": 1,
            "link": "up",
        }],
        uplink_snapshot_at=datetime.now(timezone.utc))
    try:
        snapshot = olt_service._snapshot_interfaces(olt)
    finally:
        olt_service._interfaces_cache.pop(olt_id, None)
    assert snapshot is not None
    rows, _at = snapshot
    assert rows[0].name == "xgei_1/19/1"
    assert rows[0].link == "up"
    assert rows[0].pvid is None
    assert rows[0].mtu is None
    assert rows[0].actual_speed_mbps is None
    assert rows[0].lacp_group == 1


def test_angka_uplink_string_digit_raksasa_tanpa_bacaan():
    # Putaran 406: string digit di atas batas konversi int Python
    # (4300 digit) sebelumnya melempar ValueError dari int() yang
    # menjadi ValidationError, sehingga _snapshot_interfaces
    # membuang seluruh potret uplink. Di luar domain berarti
    # tanpa bacaan dan barisnya tetap tampil, termasuk bentuk
    # nol di depan yang nilainya kecil tetapi digitnya raksasa.
    row = InterfaceOut(
        name="gei_1/1", pvid="9" * 5000, mtu="-" + "9" * 5000,
        actual_speed_mbps="0" * 5000 + "1", lacp_group="9" * 5000)
    assert row.pvid is None
    assert row.mtu is None
    assert row.actual_speed_mbps is None
    assert row.lacp_group is None
    row = InterfaceOut(name="gei_1/1", pvid="100")
    assert row.pvid == 100


def test_potret_uplink_digit_raksasa_tidak_dibuang_seluruhnya():
    olt_id = 406001
    olt_service._interfaces_cache.pop(olt_id, None)
    olt = SimpleNamespace(
        id=olt_id,
        uplink_snapshot=[{
            "name": "xgei_1/19/1", "pvid": "9" * 5000, "mtu": 1500,
            "actual_speed_mbps": 10000, "lacp_group": 1,
            "link": "up",
        }],
        uplink_snapshot_at=datetime.now(timezone.utc))
    try:
        snapshot = olt_service._snapshot_interfaces(olt)
    finally:
        olt_service._interfaces_cache.pop(olt_id, None)
    assert snapshot is not None
    rows, _at = snapshot
    assert rows[0].name == "xgei_1/19/1"
    assert rows[0].pvid is None
    assert rows[0].mtu == 1500
