"""Putaran 632 backend: Rx bertipe asing di OnuRow/SignalPoint.

AttentionRow Dashboard sudah menilai Rx lewat safe_float dulu
(putaran 624) supaya bool/teks rusak/int raksasa menjadi tanpa
bacaan, bukan galat perbandingan. Validator OnuRow dan
SignalPoint masih memanggil valid_rx_dbm mentah: nilai bukan
angka (teks rusak, daftar, objek dari baris/pemanggil korup)
meledak TypeError pada perbandingan -40 <= v < 0 dan mengubah
respons daftar/detail/histori menjadi 500, padahal Tx di
SignalPoint yang sama sudah aman lewat valid_tx_dbm/safe_float.
Satu definisi domain Rx di core.signal wajib menilai tipe
asing sebagai tanpa bacaan seperti validator optik lain.
"""

from datetime import UTC, datetime
from decimal import Decimal

from app.core.signal import rx_bucket, valid_rx_dbm
from app.schemas.onu import OnuRow, SignalPoint


def _row(rx):
    return OnuRow(
        id=1, serial_number="FHTT0123ABCD", olt_id=1,
        olt_name="OLT A", slot=1, port=1, onu_index=1,
        onu_type=None, status="online", config_state="success",
        admin_state="enabled", rx_power_dbm=rx,
        olt_rx_power_dbm=rx, download_profile_name=None,
        upload_profile_name=None, vlan_number=None,
        zone_name=None, splitter_name=None, last_seen_at=None,
        last_down_at=None)


def _point(rx):
    return SignalPoint(
        sampled_at=datetime(2026, 12, 15, tzinfo=UTC),
        rx_power_dbm=rx, tx_power_dbm=None, olt_rx_power_dbm=rx,
        status="online")


def test_rx_tipe_asing_tanpa_bacaan_bukan_type_error():
    for bad in ("rusak", ["-22.5"], {"dbm": -22.5}, True, object()):
        assert valid_rx_dbm(bad) is None
        assert rx_bucket(bad) == "los"
        row = _row(bad)
        assert row.rx_power_dbm is None
        assert row.olt_rx_power_dbm is None
        point = _point(bad)
        assert point.rx_power_dbm is None
        assert point.olt_rx_power_dbm is None


def test_rx_teks_angka_kanonis_sama_dengan_dashboard():
    # safe_float menerima teks desimal kanonis (jalur astext
    # JSONB), sama seperti AttentionRow putaran 624; teks
    # non-kanonis tetap tanpa bacaan.
    assert valid_rx_dbm("-22.50") == -22.5
    assert _row("-22.50").rx_power_dbm == -22.5
    assert valid_rx_dbm("-2_2.5") is None
    assert valid_rx_dbm(" -22.5 ") == -22.5


def test_rx_sah_tipe_asli_tidak_berubah():
    # Decimal kolom Numeric tetap Decimal (kontrak tes lama),
    # float/int sah apa adanya, artefak tetap tanpa bacaan.
    assert valid_rx_dbm(Decimal("-24.70")) == Decimal("-24.70")
    assert valid_rx_dbm(-22.5) == -22.5
    assert valid_rx_dbm(-22) == -22
    assert valid_rx_dbm(Decimal("NaN")) is None
    assert valid_rx_dbm(float("nan")) is None
    assert valid_rx_dbm(0) is None
    assert valid_rx_dbm(None) is None
