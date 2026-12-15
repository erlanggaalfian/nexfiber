"""Putaran 120 (E kinerja + F tes): hentikan UPDATE cap-saja on baris ONU.

Bukti produksi 2026-12-07: tabel onus 5,69 juta UPDATE dengan hanya
34 persen HOT (heap 144 MB + indeks 235 MB for 2.305 baris aktif),
73,1 persen sampel optik berurutan identik, dan 2.095 dari 2.106 ONU
online disentuh last_seen_at dalam 90 seconds terakhir. Akar: sinkron
status menulis last_seen_at=now tiap-minute time limit for seluruh ONU online,
dan sinkron optik menulis last_sync_at=now tiap 15-minute time limit walau nilai
optiknya identik (setattr float yang sama dengan Decimal tersimpan
tetap menandai baris kotor di SQLAlchemy).

Perbaikan: tulis only kolom yang Value tersimpannya berubah
(same_numeric_2dp), dan cap kesegaran only ditulis ulang bila baris
berubah or cap menua melewati ambang (SYNC_STAMP_MAX_AGE /
SEEN_STAMP_MAX_AGE di core.signal). Histori signal tetap ditulis tiap
sampel: deret waktu grafik is not berubah.
"""
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

from app.core.signal import (SEEN_STAMP_MAX_AGE, SYNC_STAMP_MAX_AGE,
                             same_numeric_2dp, sync_stamp_stale)
from app.drivers.types import OnuStatusSample, OpticalSample
from app.services import sync_service


def _onu(id_, index, status, **kw):
    base = dict(
        id=id_, onu_index=index, status=status, serial_number=f"S120{id_}",
        rx_power_dbm=Decimal("-22.44"), tx_power_dbm=Decimal("2.10"),
        olt_rx_power_dbm=Decimal("-24.50"), temperature_c=Decimal("45.00"),
        voltage_v=Decimal("3.30"), bias_current_ma=Decimal("12.00"),
        last_down_at=None, last_down_reason=None, last_seen_at=None,
        last_sync_at=None, registered_at=None,
    )
    base.update(kw)
    return SimpleNamespace(**base)


class _Scalars:
    def all(self):
        return []

    def __iter__(self):
        return iter([])


class _Result:
    rowcount = 1

    def scalars(self):
        # Query histori-terkini penjarangan (putaran 177):
        # tidak ada baris histori baru-baru ini.
        return _Scalars()

    def __iter__(self):
        # Probe optik gabungan (putaran 270 E) mengiterasi baris
        # (onu_id, latest_at): kosong berarti tidak ada histori
        # di jendela penjarangan, sama seperti scalars kosong.
        return iter(())


class _SyncDb:
    """Fake session: _onus_by_position dari baris (slot, port, onu),
    query lain dijawab _Result; statement UPDATE onus ditangkap untuk
    asersi bentuk penjaga cap."""

    def __init__(self, rows):
        self.rows = rows
        self.added: list = []
        self.statements: list[str] = []

    async def execute(self, stmt):
        text = str(stmt)
        self.statements.append(text)
        if "JOIN onus" in text:
            return iter(self.rows)
        if "FROM pon_ports" in text:
            return iter([(1, 1, 9)])
        return _Result()

    def add(self, obj):
        self.added.append(obj)


class _OpticalDriver:
    def __init__(self, samples):
        self.samples = samples

    async def fetch_optical(self, slot, port):
        return self.samples


class _StatusDriver:
    async def fetch_onu_status(self):
        return [OnuStatusSample(slot=1, port=1, onu_id=1, status="online")]


def _olt():
    return SimpleNamespace(id=31, status=None, last_sync_at=None,
                           last_error=None, settings=None)


def _identical_sample(onu_id=1):
    return OpticalSample(slot=1, port=1, onu_id=onu_id, rx_power_dbm=-22.44,
                         tx_power_dbm=2.1, olt_rx_power_dbm=-24.5,
                         temperature_c=45.0, voltage_v=3.3,
                         bias_current_ma=12.0)


# --- helper ------------------------------------------------------------

def test_same_numeric_2dp_float_vs_decimal():
    # Inti cacat lama: float -22.44 != Decimal('-22.44') pada == polos,
    # padahal nilai tersimpan Numeric(6,2)-nya sama persis.
    assert same_numeric_2dp(Decimal("-22.44"), -22.44) is True
    assert same_numeric_2dp(Decimal("-22.44"), -22.441) is True
    assert same_numeric_2dp(Decimal("-22.44"), -22.445) is False
    assert same_numeric_2dp(Decimal("-22.44"), -23.10) is False
    assert same_numeric_2dp(None, None) is True
    assert same_numeric_2dp(None, -22.44) is False
    assert same_numeric_2dp(Decimal("-22.44"), None) is False


def test_sync_stamp_stale_boundaries():
    now = datetime(2026, 12, 7, 5, 0, tzinfo=UTC)
    assert sync_stamp_stale(None, now, SYNC_STAMP_MAX_AGE) is True
    assert sync_stamp_stale(now - timedelta(minutes=10), now,
                            SYNC_STAMP_MAX_AGE) is False
    assert sync_stamp_stale(now - timedelta(hours=2), now,
                            SYNC_STAMP_MAX_AGE) is True
    # Cap naive (objek uji) dibaca UTC, tidak meledak TypeError.
    assert sync_stamp_stale(datetime(2026, 12, 7, 1, 0), now,
                            SYNC_STAMP_MAX_AGE) is True
    assert sync_stamp_stale(now - timedelta(minutes=2), now,
                            SEEN_STAMP_MAX_AGE) is False


# --- sinkron optik -----------------------------------------------------

async def test_optical_identical_sample_skips_row_write_but_keeps_history():
    stamp = datetime.now(UTC) - timedelta(minutes=10)
    onu = _onu(1, 1, "online", last_sync_at=stamp)
    db = _SyncDb([(1, 1, onu)])
    out = await sync_service.sync_onu_optical(
        db, _olt(), _OpticalDriver([_identical_sample()]))
    assert out["updated"] == 1
    # Sampel identik: cap tidak digeser (baris tidak ter-UPDATE),
    # tetapi histori tetap menerima titik sampel siklus ini.
    assert onu.last_sync_at == stamp
    assert len(db.added) == 1
    assert float(db.added[0].rx_power_dbm) == -22.44


async def test_optical_changed_sample_writes_and_stamps():
    stamp = datetime.now(UTC) - timedelta(minutes=10)
    onu = _onu(1, 1, "online", last_sync_at=stamp)
    db = _SyncDb([(1, 1, onu)])
    sample = _identical_sample()
    sample.rx_power_dbm = -23.10
    out = await sync_service.sync_onu_optical(
        db, _olt(), _OpticalDriver([sample]))
    assert out["updated"] == 1
    assert onu.rx_power_dbm == -23.10
    assert onu.last_sync_at > stamp


async def test_optical_stale_stamp_refreshed_even_when_identical():
    stamp = datetime.now(UTC) - timedelta(hours=2)
    onu = _onu(1, 1, "online", last_sync_at=stamp)
    db = _SyncDb([(1, 1, onu)])
    await sync_service.sync_onu_optical(
        db, _olt(), _OpticalDriver([_identical_sample()]))
    # Cap menua melewati ambang: disegarkan walau nilai identik,
    # supaya "terkonfirmasi di device" tidak berbohong > 1 jam.
    assert onu.last_sync_at > stamp


async def test_optical_down_onu_already_clear_is_not_restamped():
    stamp = datetime.now(UTC) - timedelta(minutes=10)
    onu = _onu(1, 1, "los", rx_power_dbm=None, tx_power_dbm=None,
               olt_rx_power_dbm=None, temperature_c=None, voltage_v=None,
               bias_current_ma=None, last_sync_at=stamp)
    db = _SyncDb([(1, 1, onu)])
    out = await sync_service.sync_onu_optical(
        db, _olt(), _OpticalDriver([_identical_sample()]))
    assert out["skipped_offline"] == 1
    assert onu.last_sync_at == stamp
    assert db.added == []


async def test_optical_down_onu_stamps_when_clearing_values():
    stamp = datetime.now(UTC) - timedelta(minutes=10)
    onu = _onu(1, 1, "los", last_sync_at=stamp)
    db = _SyncDb([(1, 1, onu)])
    out = await sync_service.sync_onu_optical(
        db, _olt(), _OpticalDriver([_identical_sample()]))
    assert out["skipped_offline"] == 1
    assert onu.rx_power_dbm is None
    assert onu.last_sync_at > stamp


# --- sinkron status ----------------------------------------------------

async def test_status_touch_update_carries_age_guard():
    seen = _onu(1, 1, "online")
    db = _SyncDb([(1, 1, seen)])
    out = await sync_service.sync_onu_status(db, _olt(), _StatusDriver())
    assert out["changed"] == 0
    updates = [s for s in db.statements
               if s.startswith("UPDATE onus") and "last_seen_at" in s]
    assert updates, "UPDATE sentuhan last_seen_at not found"
    # Penjaga umur cap: hanya baris ber-cap kosong/menua yang disentuh.
    assert "last_seen_at IS NULL" in updates[0]
    assert "last_seen_at <" in updates[0]
