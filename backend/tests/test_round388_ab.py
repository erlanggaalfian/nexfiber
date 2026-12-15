"""Putaran 388 A/B: suhu/tegangan/arus di luar domain penulis tampil
sebagai fakta.

Saudara putaran 374 (Tx): semua penulis kolom optik pendamping
membatasi domainnya, sinkron optik dan refresh detail menulis suhu
-40..125 C (0.0 sentinel belum terukur menjadi None), tegangan
0..10 V di sinkron dan 0..30 V di refresh detail (0.0 sentinel
menjadi None), arus bias 0..200 mA; kesehatan OLT menulis suhu
-40..125 C dan produsen SNMP-nya menilai tepat 0 C sebagai sentinel.
Kolomnya sengaja tanpa check constraint rentang (artefak warisan
ditoleransi jalur baca, putaran 184), tetapi jalur baca hanya
menyaring finite: artefak 999 C, -3 V, atau 9999 mA tampil apa
adanya di Detail ONU, baris/detail OLT, dan baris PON sebagai
pengukuran nyata. Nilai di luar domain penulis bukan pengukuran:
respons menyajikannya sebagai tanpa bacaan, pola valid_tx_dbm,
definisi bersama core.signal.
"""

from decimal import Decimal

from app.schemas.olt import OltDetail, OltRow, PonPortOut
from app.schemas.onu import OnuDetail


def _detail(**over):
    data = dict(
        id=1, serial_number="ZTEG12345678", name=None, customer_name=None,
        customer_id=None, olt_id=1, olt_name="WNG", slot=1, port=1,
        onu_index=1, onu_type=None, status="online", config_state="success",
        admin_state="enabled", rx_power_dbm=-20.0, olt_rx_power_dbm=-21.0,
        download_profile_name=None, upload_profile_name=None,
        vlan_number=None, zone_name=None, splitter_name=None,
        last_seen_at=None, last_down_at=None, last_down_reason=None,
        pon_port_id=1, auth_type="sn", loid=None, match_state=None,
        bias_current_ma=None, last_sync_at=None, preset_id=None,
        preset_name=None, onu_type_id=None, registered_by_name=None,
        description=None, address=None, phone=None, contact=None,
        external_id=None, tx_power_dbm=None, temperature_c=None,
        voltage_v=None, distance_m=None, mac_address=None,
        ip_address=None, vlan_id=None, zone_id=None, splitter_id=None,
        splitter_port=None, download_speed_profile_id=None,
        upload_speed_profile_id=None, line_profile_id=None,
        srv_profile_id=None, software_version=None, hardware_version=None,
        onu_mode=None, wan_mode=None, mgmt_ip_mode=None,
        pppoe_username=None, latitude=None, longitude=None,
        registered_at=None)
    data.update(over)
    return OnuDetail(**data)


def test_suhu_onu_mustahil_menjadi_tanpa_bacaan():
    assert _detail(temperature_c=Decimal("999.99")).temperature_c is None
    assert _detail(temperature_c=-50.0).temperature_c is None
    # Tepat 0 C adalah sentinel belum terukur keluarga DDM: kedua
    # penulis mengubahnya menjadi None, baris warisan 0.00 bukan
    # pengukuran.
    assert _detail(temperature_c=0.0).temperature_c is None
    assert _detail(temperature_c=True).temperature_c is None


def test_suhu_onu_sah_tidak_berubah():
    assert _detail(temperature_c=-40.0).temperature_c == -40.0
    assert _detail(temperature_c=45.5).temperature_c == 45.5
    assert _detail(temperature_c=125.0).temperature_c == 125.0
    assert _detail(temperature_c=None).temperature_c is None


def test_tegangan_onu_mustahil_menjadi_tanpa_bacaan():
    assert _detail(voltage_v=-3.0).voltage_v is None
    assert _detail(voltage_v=0.0).voltage_v is None
    assert _detail(voltage_v=Decimal("99.99")).voltage_v is None


def test_tegangan_onu_sah_tidak_berubah():
    assert _detail(voltage_v=3.3).voltage_v == 3.3
    # Batas atas gabungan kedua penulis: refresh detail menerima
    # sampai 30 V (parser MAX_VOLTAGE_V), sinkron sampai 10 V.
    assert _detail(voltage_v=30.0).voltage_v == 30.0
    assert _detail(voltage_v=None).voltage_v is None


def test_arus_bias_onu_mustahil_menjadi_tanpa_bacaan():
    assert _detail(bias_current_ma=-1.0).bias_current_ma is None
    assert _detail(bias_current_ma=Decimal("9999.99")).bias_current_ma is None


def test_arus_bias_onu_sah_tidak_berubah():
    # 0 mA ditulis apa adanya kedua penulis (tanpa sentinel), jadi
    # jalur baca mempertahankannya.
    assert _detail(bias_current_ma=0.0).bias_current_ma == 0.0
    assert _detail(bias_current_ma=12.5).bias_current_ma == 12.5
    assert _detail(bias_current_ma=200.0).bias_current_ma == 200.0
    assert _detail(bias_current_ma=None).bias_current_ma is None


def _olt_row(**over):
    data = dict(
        id=1, name="WNG", host="10.0.0.1", vendor="zte", model="C320",
        firmware_version=None, cli_protocol="ssh", cli_port=22,
        cli_username="admin", snmp_port=161, pon_port_count=16,
        max_onu_per_port=128, location=None, status="online",
        last_sync_at=None, last_error=None, is_active=True, owner_id=1,
        owner_name="Admin", onu_count=0, onu_online=0,
    )
    data.update(over)
    return data


def test_suhu_olt_dan_pon_mustahil_menjadi_tanpa_bacaan():
    assert OltRow(**_olt_row(temperature_c=999.0)).temperature_c is None
    assert OltRow(**_olt_row(temperature_c=0.0)).temperature_c is None
    assert OltRow(**_olt_row(temperature_c=55.0)).temperature_c == 55.0
    detail = OltDetail(
        **_olt_row(), onu_by_status={}, cpu_pct=20, ram_pct=30,
        temperature_c=-50.0, uptime_seconds=None, software_version=None,
        cards=[], pon_ports=[], uplink_ports=[])
    assert detail.temperature_c is None
    pon = PonPortOut(
        id=1, slot=1, port=1, ifindex=None, oper_state="up",
        onu_count=1, capacity=128, last_sync_at=None,
        temperature_c=999.0)
    assert pon.temperature_c is None
