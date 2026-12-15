"""Putaran 365 A/B: status asing di respons baris/detail.

Hitungan dashboard/Detail OLT dan filter Configured status=unknown
sudah mengkanonisasi status di luar enum kode ini menjadi unknown
(putaran 319/335/353), tetapi field status pada respons barisnya
sendiri masih meneruskan nilai asing mentah: baris yang sama
dihitung sebagai unknown tetapi tampil berstatus asing yang tidak
dikenal konsumen himpunan tertutup mana pun. Validator skema
respons memakai definisi kanonis yang sama (canonical_onu_status /
canonical_olt_status) supaya semua permukaan sepakat.
"""

from app.schemas.olt import OltOut, OltQuickSearchOut
from app.schemas.onu import OnuDetail, OnuRow, SignalPoint


def _onu_row(**over):
    data = dict(
        id=1, serial_number="ZTEG12345678", name=None, customer_name=None,
        customer_id=None, olt_id=1, olt_name="WNG", slot=1, port=1,
        onu_index=1, onu_type=None, status="online", config_state="success",
        admin_state="enabled", rx_power_dbm=-20.0, olt_rx_power_dbm=-21.0,
        download_profile_name=None, upload_profile_name=None,
        vlan_number=None, zone_name=None, splitter_name=None,
        last_seen_at=None, last_down_at=None, last_down_reason=None,
    )
    data.update(over)
    return data


def test_status_onu_asing_baris_menjadi_unknown():
    assert OnuRow(**_onu_row(status="status_baru")).status == "unknown"
    assert OnuRow(**_onu_row(status="los")).status == "los"


def test_status_onu_asing_sinyal_menjadi_unknown():
    point = SignalPoint(
        sampled_at="2026-12-12T00:00:00Z", rx_power_dbm=-20.0,
        tx_power_dbm=2.0, olt_rx_power_dbm=-21.0, status="status_baru")
    assert point.status == "unknown"


def test_olt_status_asing_detail_onu_menjadi_unknown():
    detail = OnuDetail(
        **_onu_row(), pon_port_id=1, auth_type="sn", loid=None,
        match_state=None, bias_current_ma=None, last_sync_at=None,
        preset_id=None, preset_name=None, onu_type_id=None,
        registered_by_name=None, description=None, address=None, phone=None,
        contact=None, external_id=None, tx_power_dbm=None,
        temperature_c=None, voltage_v=None, distance_m=None,
        mac_address=None, ip_address=None, vlan_id=None, zone_id=None,
        splitter_id=None, splitter_port=None,
        download_speed_profile_id=None, upload_speed_profile_id=None,
        line_profile_id=None, srv_profile_id=None, software_version=None,
        hardware_version=None, onu_mode=None, wan_mode=None,
        mgmt_ip_mode=None, pppoe_username=None, latitude=None,
        longitude=None, registered_at=None, olt_status="status_baru")
    assert detail.olt_status == "unknown"


def _olt_out(**over):
    data = dict(
        id=1, name="WNG", host="10.0.0.1", vendor="zte", model="C320",
        firmware_version=None, cli_protocol="ssh", cli_port=22,
        cli_username="admin", snmp_port=161, pon_port_count=16,
        max_onu_per_port=128, location=None, status="online",
        last_sync_at=None, last_error=None, is_active=True, owner_id=1,
    )
    data.update(over)
    return data


def test_status_olt_asing_menjadi_unknown():
    assert OltOut(**_olt_out(status="status_baru")).status == "unknown"
    assert OltOut(**_olt_out(status="unreachable")).status == "unreachable"
    quick = OltQuickSearchOut(
        id=1, name="WNG", host="10.0.0.1", model="C320",
        status="status_baru")
    assert quick.status == "unknown"
