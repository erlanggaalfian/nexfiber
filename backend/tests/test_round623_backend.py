"""Putaran 623 backend: cakupan titik seri grafik per arah.

_covered_buckets menilai lantai dan onu_measured dari nilai
rata-rata mentah baris agregat, sedangkan _points menyaring
rata-rata artefak sesudahnya (traffic negatif/di atas batas
fisik lewat _safe_bps, signal di luar domain Rx lewat
valid_rx_dbm; jumlah rollup warisan bisa memuat artefak itu,
komentar _points putaran 271/310). Arah artefak karena itu
ikut menentukan onu_measured titik yang arah tampilnya hanya
arah lawan: cakupan arah sah yang penuh dilaporkan sebesar
cakupan arah artefak yang lebih kecil, dan bucket yang kedua
arahnya artefak tetap menjadi titik ber-onu_measured penuh
padahal tidak ada nilai terukur yang tampil (celah jujur
seharusnya tidak menjadi titik, sama seperti bucket
rata-rata NULL per arah putaran 377).
"""

from datetime import UTC, datetime

from app.services import graph_data_service as svc

TS = datetime(2026, 12, 15, tzinfo=UTC)


def test_signal_artefak_tidak_menentukan_onu_measured():
    # Armada 100, lantai 50. Rx rata-rata +5 dBm artefak
    # (terukur 60), OLT Rx sah -20 dBm terukur penuh 100:
    # titik tampil hanya OLT Rx, cakupannya 100, bukan 60.
    points = svc._points(
        "signal", [(TS, 5.0, -20.0, 100, 100, 60, 100)],
        fleet_total=100, fleet_by_bucket={TS: 100})
    assert len(points) == 1
    assert points[0].rx_dbm is None
    assert points[0].olt_rx_dbm == -20.0
    assert points[0].onu_measured == 100
    assert points[0].onu_total == 100


def test_traffic_artefak_tidak_menentukan_onu_measured():
    # Download rata-rata negatif artefak (terukur 60), upload
    # sah terukur penuh 100: cakupan titik adalah 100.
    points = svc._points(
        "traffic", [(TS, -1000.0, 2_000_000.0, 100, 100, 60, 100)],
        fleet_total=100, fleet_by_bucket={TS: 100})
    assert len(points) == 1
    assert points[0].download_bps is None
    assert points[0].upload_bps == 2_000_000
    assert points[0].onu_measured == 100


def test_bucket_kedua_arah_artefak_bukan_titik():
    # Kedua arah artefak walau terukur penuh: tidak ada nilai
    # tampil, bucket adalah celah, bukan titik ber-onu_measured
    # 100 dengan kedua nilai None.
    assert svc._points(
        "signal", [(TS, 5.0, 3.0, 100, 100, 100, 100)],
        fleet_total=100, fleet_by_bucket={TS: 100}) == []
    assert svc._points(
        "traffic", [(TS, -1.0, -2.0, 100, 100, 100, 100)],
        fleet_total=100, fleet_by_bucket={TS: 100}) == []


def test_arah_sah_tetap_dinilai_lantai_per_arah():
    # Penjaga perilaku putaran 377 tidak berubah: arah sah di
    # bawah lantai tetap celah dan tidak menjatuhkan arah
    # lawan yang lolos; onu_measured adalah cakupan arah
    # tampil terkecil.
    points = svc._points(
        "signal", [(TS, -20.0, -21.0, 100, 100, 40, 80)],
        fleet_total=100, fleet_by_bucket={TS: 100})
    assert len(points) == 1
    assert points[0].rx_dbm is None
    assert points[0].olt_rx_dbm == -21.0
    assert points[0].onu_measured == 80
