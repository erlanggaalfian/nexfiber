"""Putaran 495 (E kinerja, F tes): kegagalan satu irisan seri
Graph Data membatalkan irisan saudaranya.

_run_series_path mengiris agregasi seri armada menjadi empat
subrentang sejajar pada sesi DB terpisah. Bentuk lama memakai
asyncio.gather polos: pengecualian irisan pertama diteruskan
seketika, tetapi tiga irisan lain tetap berjalan di latar
memegang koneksi pool dan membayar agregasi beratnya sampai
selesai, padahal permintaan seri itu sudah gagal dan hasilnya
tidak akan pernah dibaca. Pola yang sama sudah ditutup di
jalur walk SNMP (gather_cancel_on_error, putaran 161).
"""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from app.services import graph_data_service as svc


class _FakeSync:
    new = dirty = deleted = frozenset()


class _FakeDb:
    sync_session = _FakeSync()


async def test_failed_series_slice_cancels_sibling_slices(monkeypatch):
    monkeypatch.setattr(svc, "_is_postgres", lambda db: True)
    import app.core.db as core_db

    closed = []

    class _SliceSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            closed.append(self)
            return False

    monkeypatch.setattr(core_db, "SessionLocal", lambda: _SliceSession())

    end = datetime(2026, 12, 13, 2, 47, tzinfo=UTC)
    start = end - timedelta(hours=24)
    windows = svc._slice_windows(start, end, 30)
    assert windows is not None and len(windows) == svc._SERIES_SLICES

    release = asyncio.Event()
    cancelled = []

    async def fake_path(sdb, s, e):
        if s == start:
            raise RuntimeError("irisan pertama gagal")
        try:
            await release.wait()
        except asyncio.CancelledError:
            cancelled.append(s)
            raise
        return [(s, 1.0, 2.0, 3, 3)]

    try:
        with pytest.raises(RuntimeError, match="irisan pertama gagal"):
            await asyncio.wait_for(
                svc._run_series_path(
                    _FakeDb(), "traffic", start, end, None, 30, None,
                    fake_path),
                timeout=5)
        # Saat kegagalan diteruskan, semua irisan saudara sudah
        # dibatalkan dan sesinya tertutup: tidak ada agregasi
        # yatim yang masih memegang koneksi pool di latar.
        assert sorted(cancelled) == [w[0] for w in windows[1:]]
        assert len(closed) == len(windows)
    finally:
        release.set()
        await asyncio.sleep(0.05)
