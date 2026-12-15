"""Putaran 377 backend rotasi A (API) + B (lapisan data).

B377-1: lantai cakupan grafik hanya menilai gabungan dua arah.
measured menghitung ONU dengan n_a>0 ATAU n_b>0, jadi bucket
armada 10 ONU yang download-nya terukur penuh tetapi upload-nya
hanya dari 1 ONU lolos lantai separuh armada: rata-rata upload
satu ONU tampil sebagai rata-rata armada dan onu_measured=10
mengklaim cakupan penuh untuk kedua arah. Sama untuk signal
(rx penuh, olt_rx segelintir). Lantai kini per arah: arah di
bawah lantai menjadi celah jujur (None), arah yang lolos tetap
tampil, dan onu_measured adalah cakupan terkecil arah yang
tampil (tidak pernah melebihkan cakupan arah mana pun).
Baris seri: (bucket, rata_a, rata_b, terukur_gabungan, total,
terukur_a, terukur_b).
"""

from datetime import UTC, datetime

TS = datetime(2026, 12, 12, 10, 0, tzinfo=UTC)


def test_b377_1_upload_segelintir_jadi_celah_download_tetap():
    from app.services import graph_data_service as svc

    # Armada 10: download 10 ONU, upload hanya 1 ONU.
    rows = [(TS, 1_000_000.0, 9_000_000.0, 10, 10, 10, 1)]
    points = svc._points("traffic", rows, fleet_total=10)
    assert len(points) == 1
    assert points[0].download_bps == 1_000_000
    assert points[0].upload_bps is None
    assert points[0].onu_measured == 10
    assert points[0].onu_total == 10


def test_b377_1_olt_rx_segelintir_jadi_celah_rx_tetap():
    from app.services import graph_data_service as svc

    rows = [(TS, -22.0, -20.0, 10, 10, 10, 2)]
    points = svc._points("signal", rows, fleet_total=10)
    assert len(points) == 1
    assert points[0].rx_dbm == -22.0
    assert points[0].olt_rx_dbm is None
    assert points[0].onu_measured == 10


def test_b377_1_kedua_arah_di_bawah_lantai_bucket_gugur():
    from app.services import graph_data_service as svc

    # Gabungan 6 dari 10 lolos lantai lama, tetapi tiap arah
    # hanya 3 ONU: tidak ada rata-rata armada yang jujur.
    rows = [(TS, 1_000_000.0, 500_000.0, 6, 10, 3, 3)]
    assert svc._points("traffic", rows, fleet_total=10) == []


def test_b377_1_onu_measured_tidak_melebihkan_arah_tersempit():
    from app.services import graph_data_service as svc

    # Kedua arah lolos lantai (6 dan 9 dari 10, gabungan 10):
    # onu_measured tidak boleh mengklaim 10 untuk upload yang
    # hanya terukur 9 dan download yang hanya terukur 6.
    rows = [(TS, 1_000_000.0, 500_000.0, 10, 10, 6, 9)]
    points = svc._points("traffic", rows, fleet_total=10)
    assert len(points) == 1
    assert points[0].download_bps == 1_000_000
    assert points[0].upload_bps == 500_000
    assert points[0].onu_measured == 6
    assert points[0].onu_total == 10


def test_b377_1_arah_kosong_total_tidak_menjatuhkan_arah_lain():
    from app.services import graph_data_service as svc

    # olt_rx memang tidak ada sama sekali (0 terukur, rata-rata
    # NULL): rx penuh tetap tampil seperti sebelumnya.
    rows = [(TS, -22.0, None, 10, 10, 10, 0)]
    points = svc._points("signal", rows, fleet_total=10)
    assert len(points) == 1
    assert points[0].rx_dbm == -22.0
    assert points[0].olt_rx_dbm is None
    assert points[0].onu_measured == 10


def test_b377_1_baris_lama_tanpa_cakupan_per_arah_tetap():
    from app.services import graph_data_service as svc

    rows = [(TS, 1_000_000.0, 500_000.0, 8, 10)]
    points = svc._points("traffic", rows, fleet_total=10)
    assert len(points) == 1
    assert points[0].download_bps == 1_000_000
    assert points[0].upload_bps == 500_000
    assert points[0].onu_measured == 8
