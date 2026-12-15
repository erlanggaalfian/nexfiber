"""Putaran 494 C/D: cap _timestamp ACS masa depan bukan bukti segar.

_timestamp_ms meneruskan cap masa depan (epoch maupun ISO) apa
adanya; _subtree_timestamp_ms mengambil max sehingga satu node
ber-cap besok/9999 mengalahkan cap sungguhan terbaru, dan
pathStale frontend (Date.now() - v > STALE_MS) menilai bagian
itu segar selamanya: refresh otomatis per bagian tidak pernah
jalan dan data basi tampil sebagai segar. Pola cap masa depan
putaran 481/485 pada permukaan kesegaran bagian panel.
"""
import time
from datetime import UTC, datetime, timedelta

from app.services import genieacs_service as acs


def _iso(dt):
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def test_timestamp_ms_masa_depan_epoch_none():
    future_ms = int((time.time() + 86400) * 1000)
    assert acs._timestamp_ms(future_ms) is None
    assert acs._timestamp_ms(future_ms // 1000) is None


def test_timestamp_ms_masa_depan_iso_none():
    future = datetime.now(UTC) + timedelta(days=1)
    assert acs._timestamp_ms(_iso(future)) is None
    assert acs._timestamp_ms("9999-12-31T23:59:59.000Z") is None


def test_timestamp_ms_lampau_sah_tetap_terbaca():
    past = (datetime.now(UTC) - timedelta(minutes=2)).replace(microsecond=0)
    past_ms = int(past.timestamp() * 1000)
    assert acs._timestamp_ms(past_ms) == past_ms
    assert acs._timestamp_ms(_iso(past)) == past_ms


def test_section_timestamps_cap_masa_depan_tidak_mengalahkan_sah():
    past = (datetime.now(UTC) - timedelta(minutes=2)).replace(microsecond=0)
    past_ms = int(past.timestamp() * 1000)
    device = {"InternetGatewayDevice": {"DeviceInfo": {
        "_timestamp": _iso(datetime.now(UTC) + timedelta(days=30)),
        "ModelName": {"_value": "HG8145V5", "_timestamp": _iso(past)},
    }}}
    ts = acs.section_timestamps(device)
    assert ts["InternetGatewayDevice.DeviceInfo"] == past_ms


def test_section_timestamps_semua_masa_depan_none_basi():
    device = {"InternetGatewayDevice": {"DeviceInfo": {
        "_timestamp": int((time.time() + 86400) * 1000),
    }}}
    ts = acs.section_timestamps(device)
    # None = basi di frontend, arah gagal yang aman (refresh jalan).
    assert ts["InternetGatewayDevice.DeviceInfo"] is None
