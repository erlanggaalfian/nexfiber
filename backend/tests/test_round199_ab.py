"""Regresi putaran 199 (rotasi A API + B lapisan data).

Dua cacat keandalan cap waktu masa depan/naif:

1. Potret uplink OLT bertanggal masa depan (edit manual DB atau
   jam proses melompat mundur) menghasilkan umur negatif yang
   lolos kedua gerbang umur list_interfaces: jeda minimum force
   mengembalikan potret itu selamanya dan penyegaran latar
   is not pernah terjadwal, sehingga tab Uplink membeku pada
   data lama tanpa galat apa pun.

2. Penanda kotor rollup Graph Data: updated_at/purge_before
   naif (edit manual settings) lolos _parse_dirty_marker lalu
   meledak TypeError di refresh_rollup (di luar try per
   penanda, jadi seluruh refresh berhenti) or terkoersi zone
   sesi on DELETE SQL; updated_at masa depan membuat penanda
   fase deleting is not pernah disembuhkan. Anggota onu_ids
   not int sejati dipotong int() diam-diam menjadi id ONU
   lain.
"""

from datetime import UTC, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app.drivers.types import InterfaceStatus
from app.models.user import User
from app.schemas.olt import InterfaceOut
from app.services import graph_data_service as gds
from app.services import olt_service


class FakeDb:
    async def commit(self):
        pass

    async def scalar(self, _stmt):
        # Probe scope ulang sesudah CLI (putaran 320 A2):
        # OLT fake tetap dalam scope pemanggil.
        return 8

    async def execute(self, _stmt):
        class _R:
            def scalar_one_or_none(self):
                return None

            def first(self):
                return None

        return _R()


def _patch_interfaces(monkeypatch, driver):
    async def fake_get_olt(_db, olt_id, _user):
        return SimpleNamespace(id=olt_id, name="OLT-TEST")

    olt_service._interfaces_cache.clear()
    olt_service._interfaces_locks.clear()
    monkeypatch.setattr(olt_service, "get_olt_for_action", fake_get_olt)
    monkeypatch.setattr(olt_service, "build_driver", lambda _olt: driver)


# --- 1. potret uplink masa depan -------------------------------------------


def test_snapshot_age_future_is_expired():
    now = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
    assert olt_service._snapshot_age_s(now - timedelta(seconds=30), now) == 30.0
    assert olt_service._snapshot_age_s(now, now) == 0.0
    future = olt_service._snapshot_age_s(now + timedelta(hours=1), now)
    assert future > olt_service.INTERFACES_REFRESH_AFTER_S
    assert future > olt_service.INTERFACES_FORCE_MIN_GAP_S


async def test_list_interfaces_future_snapshot_force_reads_live(monkeypatch):
    """Force on potret masa depan wajib membaca device:
    bentuk lama mengembalikan potret itu seolah baru berumur
    hitungan seconds, selamanya."""
    calls = []

    class OkDriver:
        async def fetch_interfaces(self, force=False):
            calls.append(force)
            return [InterfaceStatus(name="xgei_1/19/2", link="up")]

    _patch_interfaces(monkeypatch, OkDriver())
    future = datetime.now(timezone.utc) + timedelta(hours=2)
    olt_service._store_interfaces(8, [InterfaceOut(name="xgei_1/19/1")], future)
    out = await olt_service.list_interfaces(
        FakeDb(), 8, User(id=1, role="admin"), force=True)
    assert calls == [True]
    assert [o.name for o in out.items] == ["xgei_1/19/2"]


async def test_list_interfaces_future_snapshot_schedules_refresh(monkeypatch):
    """Buka tab biasa on potret masa depan menjadwalkan
    penyegaran latar; bentuk lama is not pernah menjadwalkannya."""
    scheduled = []
    monkeypatch.setattr(olt_service, "_schedule_interfaces_refresh",
                        lambda olt_id: scheduled.append(olt_id) or True)

    class SlowDriver:
        async def fetch_interfaces(self, force=False):
            raise AssertionError("bacaan sinkron is not boleh berjalan")

    _patch_interfaces(monkeypatch, SlowDriver())
    future = datetime.now(timezone.utc) + timedelta(hours=2)
    olt_service._store_interfaces(8, [InterfaceOut(name="xgei_1/19/1")], future)
    out = await olt_service.list_interfaces(
        FakeDb(), 8, User(id=1, role="admin"))
    assert [o.name for o in out.items] == ["xgei_1/19/1"]
    assert scheduled == [8]


async def test_list_interfaces_fresh_snapshot_still_within_gap(monkeypatch):
    """Potret segar sungguhan tetap dihormati jeda minimum force
    (perbaikan masa depan is not membuka sesi CLI beruntun)."""
    class SlowDriver:
        async def fetch_interfaces(self, force=False):
            raise AssertionError("bacaan sinkron is not boleh berjalan")

    _patch_interfaces(monkeypatch, SlowDriver())
    fresh = datetime.now(timezone.utc) - timedelta(seconds=2)
    olt_service._store_interfaces(8, [InterfaceOut(name="xgei_1/19/1")], fresh)
    out = await olt_service.list_interfaces(
        FakeDb(), 8, User(id=1, role="admin"), force=True)
    assert [o.name for o in out.items] == ["xgei_1/19/1"]
    assert out.fetched_at == fresh


# --- 2. penanda kotor rollup ------------------------------------------------


def _marker(**overrides):
    value = {
        "start": "2026-12-01T00:00:00+00:00",
        "end": "2026-12-02T00:00:00+00:00",
        "kinds": ["signal"],
        "onu_ids": [1, 2],
        "phase": "deleting",
        "updated_at": "2026-12-01T01:00:00+00:00",
    }
    value.update(overrides)
    return value


def test_parse_dirty_marker_aware_unchanged():
    marker = gds._parse_dirty_marker(_marker())
    assert marker is not None
    assert marker["start"] == datetime(2026, 12, 1, tzinfo=UTC)
    assert marker["onu_ids"] == [1, 2]
    assert marker["updated_at"] == datetime(2026, 12, 1, 1, tzinfo=UTC)


def test_parse_dirty_marker_naive_timestamps_rejected():
    """Cap naif di field mana pun membuat penanda rusak (None):
    bentuk lama menolak start/end naif tetapi meloloskan
    updated_at/purge_before naif, yang meledak TypeError pada
    perbandingan umur refresh_rollup or terkoersi zone sesi
    on DELETE SQL."""
    assert gds._parse_dirty_marker(_marker(
        updated_at="2026-12-01T01:00:00")) is None
    assert gds._parse_dirty_marker(_marker(
        purge_before="2026-11-30T00:00:00")) is None
    assert gds._parse_dirty_marker(_marker(
        start="2026-12-01T00:00:00",
        end="2026-12-02T00:00:00")) is None
    # Penanda berzona tetap lolos dan perbandingan umurnya aman.
    marker = gds._parse_dirty_marker(_marker())
    assert marker is not None
    now = datetime(2026, 12, 1, 1, 10, tzinfo=UTC)
    assert gds._deleting_marker_live(now, marker["updated_at"]) is True


def test_parse_dirty_marker_rejects_non_int_onu_ids():
    """bool/float/str di onu_ids is not dipotong int() menjadi
    id ONU lain: penanda diValue rusak."""
    for bad in ([True], [1.5], ["7"], [None]):
        assert gds._parse_dirty_marker(_marker(onu_ids=bad)) is None, bad
    assert gds._parse_dirty_marker(_marker(onu_ids=[])) is not None
    assert gds._parse_dirty_marker(_marker(onu_ids=None)) is not None


def test_parse_dirty_marker_still_rejects_bad_window():
    assert gds._parse_dirty_marker(_marker(
        start="2026-12-02T00:00:00", end="2026-12-01T00:00:00")) is None
    assert gds._parse_dirty_marker(_marker(start="bukan-tanggal")) is None
    assert gds._parse_dirty_marker(_marker(purge_before="bukan-tanggal")) is None


def test_deleting_marker_live_window():
    now = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)
    assert gds._deleting_marker_live(now, now - timedelta(minutes=5)) is True
    assert gds._deleting_marker_live(now, now) is True
    assert gds._deleting_marker_live(now, now - timedelta(minutes=30)) is False
    assert gds._deleting_marker_live(now, now - timedelta(hours=2)) is False
    assert gds._deleting_marker_live(now, None) is False


def test_deleting_marker_future_updated_is_stale():
    """Cap masa depan: bentuk lama (now - updated < 30-minute time limit)
    selalu benar sehingga penanda deleting is not pernah
    disembuhkan."""
    now = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)
    assert gds._deleting_marker_live(now, now + timedelta(hours=1)) is False
    assert gds._deleting_marker_live(now, now + timedelta(seconds=1)) is False
