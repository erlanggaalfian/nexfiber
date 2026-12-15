"""Putaran 415: batas masa depan token authd memakai hari WIB.

Token authd ditulis operator pada hari WIB. Penilaian lama memakai
date.today() zona host: pada host UTC, authd hari WIB yang sah ditolak
sebagai masa depan pada 00:00-06:59 WIB, sehingga registered_at hilang
sampai sinkron berikutnya sesudah jam 07:00 WIB.
"""

from datetime import date, datetime, timezone

from app.services import onu_device_metadata as meta


def test_authd_today_wib_accepted_even_when_host_date_is_yesterday(monkeypatch):
    # 2026-12-13 02:30 WIB = 2026-12-12 19:30 UTC: hari host UTC masih
    # kemarin, authd hari WIB harus tetap diterima.
    fixed = datetime(2026, 12, 12, 19, 30, tzinfo=timezone.utc)

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return fixed.astimezone(tz) if tz is not None else fixed

    monkeypatch.setattr(meta, "datetime", FixedDateTime)
    assert meta._parse_authd("zone_A_authd_20261213") == date(2026, 12, 13)
    # Besok WIB tetap masa depan dan ditolak.
    assert meta._parse_authd("zone_A_authd_20261214") is None


def test_authd_explicit_today_bounds():
    assert meta._parse_authd(
        "zone_A_authd_20261213", today=date(2026, 12, 13)) == date(2026, 12, 13)
    assert meta._parse_authd(
        "zone_A_authd_20261213", today=date(2026, 12, 12)) is None
    assert meta._parse_authd(
        "zone_A_authd_19991231", today=date(2026, 12, 13)) is None
