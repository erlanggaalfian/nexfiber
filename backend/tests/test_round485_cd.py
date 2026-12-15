"""Putaran 485 (area C/D): cap _lastInform masa depan pada
pemilihan device ACS duplikat.

Satu CPE bisa terdaftar dua kali di ACS; seri se-rank diputus
_lastInform terbaru (putaran 104 D6). Cap masa depan (jam ACS
melompat, record basi/manual bertanggal besok) bukan bukti
inform baru saja terjadi, pola yang sama dengan online_24h
putaran 481 dan progres masa depan worker putaran 200/203.
Bentuk lama memilih record ber-cap masa depan itu di atas
record yang benar-benar inform sejam lalu, sehingga
reboot/set-params terantre ke record basi yang tidak pernah
inform.
"""

from datetime import UTC, datetime, timedelta

from app.services import genieacs_service as acs


def _raw(last_inform):
    return {"_id": "X", "_lastInform": last_inform}


def test_cap_masa_depan_tidak_mengalahkan_inform_nyata():
    now = datetime.now(UTC)
    fresh = _raw((now - timedelta(hours=1)).isoformat())
    future = _raw((now + timedelta(days=1)).isoformat())
    picked = acs._pick_verified_device(
        [(0, "stale-future", future), (0, "fresh", fresh)])
    assert picked is not None
    assert picked[0] == "fresh"


def test_semua_cap_masa_depan_ambigu_menjawab_none():
    now = datetime.now(UTC)
    a = _raw((now + timedelta(days=1)).isoformat())
    b = _raw((now + timedelta(days=2)).isoformat())
    assert acs._pick_verified_device(
        [(0, "AAAA", a), (0, "CCCC", b)]) is None
