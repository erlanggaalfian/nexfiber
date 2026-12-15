"""Putaran 207 backend (rotasi E kinerja + F tes).

E207-1: jendela refresh rollup macet oleh bucket masa depan.
        refresh_rollup menurunkan awal jendela dari bucket
        rollup terakhir (last - ROLLUP_BUCKET) tanpa batas atas.
        Satu bucket masa depan (refresh yang berjalan saat jam
        server miring maju, lalu jam dikoreksi mundur) membuat
        awal jendela berada after akhir jendela sehingga
        gelung recompute is not pernah berjalan: bucket berjalan
        is not pernah ter-rollup lagi sampai waktu nyata melewati
        bucket masa depan itu, dan seri rollup menyajikan jumlah
        basi bucket berjalan (ekor mentah hibrida mulai dari hi
        masa depan, jadi sampel terbaru is not ikut). Kini awal
        jendela halus dan kasar dijepit ke bucket berjalan.
E207-2: gerbang kesegaran rollup lolos trivial oleh hi masa
        depan. _rollup_gates/_coarse_gates membuktikan "refresh
        segar sampai dekat akhir rentang" dari hi >= tepi akhir
        - toleransi; hi adalah max(hour_start) sehingga bucket
        masa depan memenangkan max() dan bukti itu lolos walau
        rantai refresh sebenarnya sudah berhenti. Kini hi juga
        wajib is not melewati bucket berjalan (bucket dari
        max(end, sekarang) supaya akhir historis tetap sah).
F207-1: kedua jalur di atas sebelumnya tanpa tes cap masa
        depan (tes refresh/gates lama only memakai cap lampau);
        tes ini menutupnya dengan sesi palsu tanpa DB.
"""

from datetime import UTC, datetime, timedelta

import pytest

from app.services import graph_data_service as svc

NOW = datetime(2026, 12, 9, 3, 7, tzinfo=UTC)
START = NOW - timedelta(hours=24)


# --- E207-2: gerbang kesegaran menolak hi masa depan -----------------------

async def _gates(monkeypatch, lo, hi, raw_min):
    async def _probe(db, kind):
        return lo, hi, raw_min

    async def _no_markers(db):
        return []

    monkeypatch.setattr(svc, "_rollup_probe", _probe)
    monkeypatch.setattr(svc, "_dirty_markers", _no_markers)
    return await svc._rollup_gates(None, "traffic", START, NOW)


@pytest.mark.asyncio
async def test_rollup_gates_menolak_hi_masa_depan(monkeypatch):
    # hi dua jam di masa depan: bukti kesegaran lama lolos
    # trivial (hi >= tepi akhir - 1 jam), padahal bucket itu
    # tidak membuktikan refresh apa pun sudah berjalan.
    monkeypatch.setattr(svc, "datetime", _FrozenDatetime)
    ok = await _gates(monkeypatch, START, NOW + timedelta(hours=2),
                      START)
    assert ok is False


@pytest.mark.asyncio
async def test_rollup_gates_hi_bucket_berjalan_lolos(monkeypatch):
    monkeypatch.setattr(svc, "datetime", _FrozenDatetime)
    ok = await _gates(monkeypatch, START, svc._floor_bucket(NOW), START)
    assert ok is True


@pytest.mark.asyncio
async def test_rollup_gates_hi_historis_melewati_end_lolos(monkeypatch):
    # Akhir historis: hi sah melewati end (rollup dibangun lebih
    # jauh dari akhir rentang yang diminta) tetapi tidak
    # melewati sekarang; gerbang tidak boleh menolaknya.
    monkeypatch.setattr(svc, "datetime", _FrozenDatetime)
    end_hist = NOW - timedelta(days=2)
    start_hist = end_hist - timedelta(hours=24)

    async def _probe(db, kind):
        return start_hist, end_hist + timedelta(hours=1), start_hist

    async def _no_markers(db):
        return []

    monkeypatch.setattr(svc, "_rollup_probe", _probe)
    monkeypatch.setattr(svc, "_dirty_markers", _no_markers)
    assert await svc._rollup_gates(None, "traffic", start_hist,
                                   end_hist) is True


@pytest.mark.asyncio
async def test_coarse_gates_menolak_hi_masa_depan(monkeypatch):
    monkeypatch.setattr(svc, "datetime", _FrozenDatetime)

    async def _coarse_probe(db, kind):
        return START, NOW + timedelta(hours=8)

    async def _fine_probe(db, kind):
        return START, svc._floor_bucket(NOW), START

    monkeypatch.setattr(svc, "_coarse_probe", _coarse_probe)
    monkeypatch.setattr(svc, "_rollup_probe", _fine_probe)
    assert await svc._coarse_gates(None, "traffic", START, NOW) is False


@pytest.mark.asyncio
async def test_coarse_gates_hi_bucket_berjalan_lolos(monkeypatch):
    monkeypatch.setattr(svc, "datetime", _FrozenDatetime)

    async def _coarse_probe(db, kind):
        return START, svc._floor_coarse(NOW)

    async def _fine_probe(db, kind):
        return START, svc._floor_bucket(NOW), START

    monkeypatch.setattr(svc, "_coarse_probe", _coarse_probe)
    monkeypatch.setattr(svc, "_rollup_probe", _fine_probe)
    assert await svc._coarse_gates(None, "traffic", START, NOW) is True


class _FrozenDatetime(datetime):
    """datetime.now(UTC) membeku di NOW for gerbang."""

    @classmethod
    def now(cls, tz=None):
        return NOW if tz is not None else NOW.replace(tzinfo=None)


# --- E207-1: jendela refresh tidak macet oleh bucket masa depan -----------

class _ProbeResult:
    def __init__(self, row):
        self._row = row

    def one(self):
        return self._row


class _FakeDb:
    """Sesi palsu refresh: only menjawab statement probe ujung."""

    def __init__(self, probe_row):
        self.probe_row = probe_row

    async def execute(self, stmt, *args, **kwargs):
        return _ProbeResult(self.probe_row)

    async def commit(self):
        pass

    async def rollback(self):
        pass


def _probe_row(last, raw_min, gap_min, coarse_last):
    # Urutan probe refresh_rollup per jenis: max rollup, min
    # mentah, celah ONU baru, max kasar; dua jenis berurutan.
    row = []
    for _kind in svc.MODELS:
        row += [last, raw_min, gap_min, coarse_last]
    return tuple(row)


async def _run_refresh(monkeypatch, probe_row):
    fine_calls = []
    coarse_calls = []

    async def _noop(db):
        return None

    async def _no_markers(db):
        return []

    async def _recompute(db, start, end, onu_ids=None, kinds=()):
        fine_calls.append((start, end, kinds))
        return 0

    async def _recompute_coarse(db, start, end, onu_ids=None, kinds=()):
        coarse_calls.append((start, end, kinds))
        return 0

    monkeypatch.setattr(svc, "_ensure_rollup_granularity", _noop)
    monkeypatch.setattr(svc, "_ensure_rollup_position", _noop)
    monkeypatch.setattr(svc, "_ensure_rollup_bps_cap", _noop)
    monkeypatch.setattr(svc, "_dirty_markers", _no_markers)
    monkeypatch.setattr(svc, "recompute_rollup", _recompute)
    monkeypatch.setattr(svc, "recompute_coarse_rollup",
                        _recompute_coarse)
    out = await svc.refresh_rollup(_FakeDb(probe_row), now=NOW)
    return out, fine_calls, coarse_calls


@pytest.mark.asyncio
async def test_refresh_bucket_masa_depan_tidak_macet(monkeypatch):
    # Bucket rollup terakhir dua jam di masa depan (jam miring
    # yang sudah dikoreksi): bucket berjalan wajib tetap
    # dihitung ulang pada refresh ini.
    row = _probe_row(last=NOW + timedelta(hours=2),
                     raw_min=NOW - timedelta(days=3),
                     gap_min=None,
                     coarse_last=NOW + timedelta(hours=8))
    _out, fine, coarse = await _run_refresh(monkeypatch, row)
    floor_now = svc._floor_bucket(NOW)
    assert any(start <= floor_now < end for start, end, _k in fine), fine
    floor_coarse = svc._floor_coarse(NOW)
    assert any(start <= floor_coarse < end
               for start, end, _k in coarse), coarse


@pytest.mark.asyncio
async def test_refresh_backfill_raw_min_masa_depan_tidak_macet(monkeypatch):
    # Belum ada rollup dan sampel mentah tertua pun ber-cap masa
    # depan: jendela backfill tidak boleh kosong selamanya.
    row = _probe_row(last=None,
                     raw_min=NOW + timedelta(hours=2),
                     gap_min=None,
                     coarse_last=None)
    _out, fine, _coarse = await _run_refresh(monkeypatch, row)
    assert fine, "recompute is not pernah dipanggil"


@pytest.mark.asyncio
async def test_refresh_normal_jendela_tidak_berubah(monkeypatch):
    # Penjaga: last lampau biasa mempertahankan awal jendela
    # last - satu bucket tumpang tindih persis seperti lama.
    last = svc._floor_bucket(NOW) - timedelta(hours=1)
    row = _probe_row(last=last,
                     raw_min=NOW - timedelta(days=3),
                     gap_min=None,
                     coarse_last=svc._floor_coarse(NOW)
                     - svc.COARSE_BUCKET)
    _out, fine, coarse = await _run_refresh(monkeypatch, row)
    assert fine[0][0] == last - svc.ROLLUP_BUCKET
    # Awal kasar lama: coarse_last - satu bucket kasar, ditarik
    # mundur ke lantai kasar awal jendela halus bila lebih awal.
    expected_coarse = min(
        svc._floor_coarse(NOW) - 2 * svc.COARSE_BUCKET,
        svc._floor_coarse(last - svc.ROLLUP_BUCKET))
    assert coarse[0][0] == expected_coarse
