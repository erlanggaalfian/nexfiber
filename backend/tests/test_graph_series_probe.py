"""Probe kesiapan rollup Graph Data + jalur seri PON (audit 2026-12-03).

Seri trafik 1m terukur sekitar 0,94 detik: jalur rollup-nya sendiri
ringan (indeks kind+jam), tetapi tiap panggilan seri mengulang tiga
query probe kesiapan, dan halaman Graph Data menembak banyak panggilan
seri sekaligus. Probe kini di-cache 30 detik per jenis. Selain itu
pon_traffic_series mengimpor app.models.pon_port yang tidak ada
(PonPort tinggal di app.models.olt), sehingga pemanggil pertamanya
akan meledak 500; tes di bawah mengunci jalur impornya.
"""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.core.exceptions import NotFoundError
from app.services import graph_data_service as svc


class _ProbeDb:
    """DB palsu probe: execute -> (lo, hi) rollup, scalar -> raw_min."""

    def __init__(self, lo, hi, raw_min):
        self.lo, self.hi, self.raw_min = lo, hi, raw_min
        self.execute_calls = 0
        self.scalar_calls = 0

    async def execute(self, stmt):
        self.execute_calls += 1
        lo, hi = self.lo, self.hi

        class _R:
            def one(self_inner):
                return (lo, hi)

            def all(self_inner):
                return []  # tidak ada penanda jendela kotor

            def scalars(self_inner):
                # Cek cakupan bentuk kandidat (putaran 27): himpunan
                # tercakup rollup dan himpunan cakupan sama, jadi
                # tidak ada kandidat yang perlu diprobe.
                return iter([1, 2, 3])
        return _R()

    async def scalar(self, stmt, *args, **kwargs):
        self.scalar_calls += 1
        # Probe raw_min memakai min(sampled_at); probe kandidat
        # cakupan memakai count() dan hanya jalan bila ada kandidat.
        return self.raw_min if "min(" in str(stmt) else 0

    async def scalars(self, stmt, *args, **kwargs):
        # Cek penanda jendela kotor rollup: tidak ada penanda.
        class _S:
            def all(self_inner):
                return []
        return _S()


@pytest.fixture(autouse=True)
def _clear_probe_cache():
    svc._rollup_probe_cache.clear()
    yield
    svc._rollup_probe_cache.clear()


async def test_rollup_probe_cached_across_series_calls():
    now = datetime.now(UTC)
    floor = now.replace(minute=0, second=0, microsecond=0)
    db = _ProbeDb(lo=floor - timedelta(days=40), hi=floor,
                  raw_min=floor - timedelta(days=40))
    start, end = now - timedelta(hours=720), now
    assert await svc._rollup_ready(db, "traffic", start, end) is True
    assert await svc._rollup_ready(db, "traffic", start, end) is True
    # Probe (lo/hi + raw_min) hanya jalan sekali untuk dua panggilan
    # seri; cek penanda jendela kotor tetap jalan tiap panggilan
    # (satu query settings murah, tidak di-cache supaya seri tidak
    # membaca rollup basi sesudah hapus manual gagal recompute).
    # Cek cakupan per ONU bentuk kandidat (putaran 27) juga jalan
    # tiap panggilan: dua execute per panggilan (himpunan tercakup
    # rollup + himpunan cakupan), dan scalar probe kandidat hanya
    # bila ada ONU tanpa baris rollup (di fake ini tidak ada).
    # Execute: panggilan 1 = penanda + probe + tercakup + cakupan,
    # panggilan 2 = penanda + tercakup + cakupan (probe ter-cache).
    assert db.execute_calls == 7
    assert db.scalar_calls == 1


async def test_rollup_not_ready_when_backfill_short():
    now = datetime.now(UTC)
    floor = now.replace(minute=0, second=0, microsecond=0)
    db = _ProbeDb(lo=floor - timedelta(days=2), hi=floor,
                  raw_min=floor - timedelta(days=40))
    assert await svc._rollup_ready(
        db, "traffic", now - timedelta(hours=720), now) is False


async def test_pon_traffic_series_reaches_pon_lookup_not_import_error():
    """PON tidak ditemukan harus 404 jujur, bukan ModuleNotFoundError
    dari impor model yang salah."""

    class _Db:
        async def scalar(self, stmt, *args, **kwargs):
            return 31  # OLT ada dalam cakupan

        async def execute(self, stmt):
            class _R:
                def scalar_one_or_none(self_inner):
                    return None  # PON tidak ada
            return _R()

    user = SimpleNamespace(id=1, role="superadmin", admin_id=None)
    with pytest.raises(NotFoundError):
        await svc.pon_traffic_series(_Db(), user, 31, 1, 1, "1m")
