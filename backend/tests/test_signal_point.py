"""Histori signal: artefak Rx >= 0 (belum terukur) disajikan sebagai
tanpa bacaan, supaya grafik 30 hari is not melonjak ke 0 dBm."""

from datetime import UTC, datetime

from app.core.signal import valid_rx_dbm
from app.schemas.onu import SignalPoint


def test_valid_rx_dbm_only_negative():
    assert valid_rx_dbm(-22.6) == -22.6
    assert valid_rx_dbm(-0.5) == -0.5
    assert valid_rx_dbm(0.0) is None
    assert valid_rx_dbm(3.2) is None
    assert valid_rx_dbm(None) is None


def test_signal_point_nulls_non_negative_rx():
    p = SignalPoint(
        sampled_at=datetime.now(UTC),
        rx_power_dbm=0.0,
        tx_power_dbm=2.1,
        olt_rx_power_dbm=0.0,
        status="online",
    )
    assert p.rx_power_dbm is None
    assert p.olt_rx_power_dbm is None
    assert p.tx_power_dbm == 2.1  # Tx memang positif, tidak disentuh

    p2 = SignalPoint(
        sampled_at=datetime.now(UTC),
        rx_power_dbm=-22.6,
        tx_power_dbm=None,
        olt_rx_power_dbm=-29.5,
        status="online",
    )
    assert (p2.rx_power_dbm, p2.olt_rx_power_dbm) == (-22.6, -29.5)
