"""Putaran 615 backend: token authd rusak tidak menjadi tanggal karangan.

_parse_authd mengambil 8 digit pertama sesudah ``authd_`` tanpa
menilai sisa tokennya: ``authd_202601011`` (9 digit) dan
``authd_20260101x`` sama-sama terbaca 2026-01-01, dan digit
Unicode (``authd_`` + digit Arab) ikut terparse int(). Padahal
kontrak description adalah token ``authd_YYYYMMDD`` persis
(delimiter berikutnya ``_`` atau akhir teks) dan docstring
parsernya sendiri: tanggal tidak valid diabaikan, bukan ditebak.
Tanggal karangan itu menjadi registered_at ONU warisan dan
menggeser logika bacaan-pertama yang membandingkannya.
"""

from datetime import date

from app.services.onu_device_metadata import _parse_authd, parse_device_description

TODAY = date(2026, 12, 15)


def test_authd_sembilan_digit_ditolak():
    assert _parse_authd("zone_A_authd_202601011", today=TODAY) is None


def test_authd_berakhiran_huruf_ditolak():
    assert _parse_authd("zone_A_authd_20260101x", today=TODAY) is None


def test_authd_digit_unicode_ditolak():
    assert _parse_authd("zone_A_authd_٢٠٢٦٠١٠١", today=TODAY) is None


def test_authd_sah_tetap_terbaca():
    # Akhir teks, delimiter field berikutnya, dan spasi sesudah
    # token adalah bentuk sah yang sudah berjalan.
    assert _parse_authd("zone_A_authd_20260101", today=TODAY) == date(2026, 1, 1)
    assert _parse_authd(
        "zone_A_authd_20260101_contact_0812", today=TODAY) == date(2026, 1, 1)
    assert parse_device_description(
        "zone_A_odb_WNG-01B0102_authd_20260101").authorized_on == date(2026, 1, 1)
