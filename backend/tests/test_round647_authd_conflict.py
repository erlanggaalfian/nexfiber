"""Putaran 647: token authd ganda yang bertentangan tidak terbaca.

Description terstruktur memuat satu token authd. Bentuk lama
_parse_authd hanya menilai token pertama: dua tanggal berbeda
dipilihkan yang pertama (hasil bergantung urutan), dan token
kedua yang mustahil/masa depan diabaikan diam-diam padahal
urutan sebaliknya menjawab tidak terbaca. Tanggal itu ditulis
ke registered_at dan dipakai logika reject_below, jadi klaim
bertentangan wajib tidak terbaca, pola konflik _field untuk
zone/odb (putaran 618). Klaim identik berulang tetap sah.
"""

from datetime import date

from app.services.onu_device_metadata import parse_device_description


def test_authd_ganda_berbeda_tidak_terbaca_dua_urutan():
    for desc in (
        "zone_A_authd_20250101_authd_20250202",
        "zone_A_authd_20250202_authd_20250101",
    ):
        assert parse_device_description(desc).authorized_on is None


def test_authd_sah_dan_mustahil_tidak_terbaca_dua_urutan():
    for desc in (
        "zone_A_authd_20250101_authd_20261301",
        "zone_A_authd_20261301_authd_20250101",
        "zone_A_authd_20250101_authd_20990101",
        "zone_A_authd_20990101_authd_20250101",
    ):
        assert parse_device_description(desc).authorized_on is None


def test_authd_identik_berulang_tetap_sah():
    meta = parse_device_description(
        "zone_A_authd_20250101_authd_20250101")
    assert meta.authorized_on == date(2025, 1, 1)


def test_authd_tunggal_tidak_berubah():
    meta = parse_device_description("zone_A_odb_X_authd_20250101")
    assert meta.authorized_on == date(2025, 1, 1)
    assert parse_device_description("zone_A").authorized_on is None
