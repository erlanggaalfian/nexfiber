"""Putaran 374 A/B: Tx di luar domain penulis tampil sebagai fakta.

Semua penulis Tx membatasi -10..15 dBm (parser _tx_dbm driver,
sinkron optik, refresh detail), dan kolom optik sengaja tanpa check
constraint rentang karena artefak warisan harus ditoleransi jalur
baca (models/onu.py putaran 184). Rx sudah disanitasi di semua
permukaan baca lewat valid_rx_dbm, tetapi Tx hanya FiniteFloat:
artefak warisan/suntingan manual 999,99 dBm tampil apa adanya di
Detail ONU, titik histori sinyal, dan baris PON, serta ikut
rata-rata bucket histori (agregat Python dan SQL hanya menyaring
non-finite) sehingga satu artefak menggeser rata-rata bucket
menjadi angka karangan. Nilai di luar domain penulis bukan
pengukuran: respons dan agregat menyajikannya sebagai tanpa
bacaan, pola valid_rx_dbm, definisi bersama core.signal.
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

from sqlalchemy.dialects import postgresql

from app.repositories import onu_repo
from app.schemas.olt import PonPortOut
from app.schemas.onu import OnuDetail, SignalPoint
from app.services import onu_service


def _detail(tx):
    return OnuDetail(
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
        external_id=None, tx_power_dbm=tx, temperature_c=None,
        voltage_v=None, distance_m=None, mac_address=None,
        ip_address=None, vlan_id=None, zone_id=None, splitter_id=None,
        splitter_port=None, download_speed_profile_id=None,
        upload_speed_profile_id=None, line_profile_id=None,
        srv_profile_id=None, software_version=None, hardware_version=None,
        onu_mode=None, wan_mode=None, mgmt_ip_mode=None,
        pppoe_username=None, latitude=None, longitude=None,
        registered_at=None)


def test_tx_mustahil_detail_onu_menjadi_tanpa_bacaan():
    assert _detail(Decimal("999.99")).tx_power_dbm is None
    assert _detail(-50.0).tx_power_dbm is None
    assert _detail(True).tx_power_dbm is None


def test_tx_sah_detail_onu_tidak_berubah():
    assert _detail(-10.0).tx_power_dbm == -10.0
    assert _detail(2.5).tx_power_dbm == 2.5
    assert _detail(15.0).tx_power_dbm == 15.0
    assert _detail(None).tx_power_dbm is None


def test_tx_mustahil_titik_sinyal_dan_pon_menjadi_tanpa_bacaan():
    point = SignalPoint(
        sampled_at="2026-12-12T00:00:00Z", rx_power_dbm=-20.0,
        tx_power_dbm=999.99, olt_rx_power_dbm=-21.0, status="online")
    assert point.tx_power_dbm is None
    pon = PonPortOut(
        id=1, slot=1, port=1, ifindex=None, oper_state="up",
        onu_count=1, capacity=128, last_sync_at=None,
        tx_power_dbm=-50.0)
    assert pon.tx_power_dbm is None


def test_rata_rata_bucket_tx_tidak_diracuni_artefak():
    start = datetime(2026, 12, 12, tzinfo=UTC)
    rows = [
        SimpleNamespace(sampled_at=start, rx_power_dbm=-20.0,
                        tx_power_dbm=2.0, olt_rx_power_dbm=-21.0,
                        status="online", source=None),
        SimpleNamespace(sampled_at=start + timedelta(minutes=1),
                        rx_power_dbm=-20.0, tx_power_dbm=999.99,
                        olt_rx_power_dbm=-21.0, status="online",
                        source=None),
    ]
    points = onu_service.aggregate_signal_points(rows, timedelta(hours=1))
    assert len(points) == 1
    assert points[0].tx_power_dbm == 2.0


def test_bucket_sql_tx_dibingkai_domain_penulis():
    import asyncio

    captured = {}

    class _Db:
        async def execute(self, stmt):
            captured["sql"] = str(stmt.compile(
                dialect=postgresql.dialect(),
                compile_kwargs={"literal_binds": True}))
            return []

    asyncio.run(onu_repo.signal_history_bucketed(
        _Db(), 1, datetime(2026, 12, 12, tzinfo=UTC), timedelta(hours=1)))
    sql = captured["sql"]
    assert "tx_power_dbm >= -10" in sql
    assert "tx_power_dbm <= 15" in sql
