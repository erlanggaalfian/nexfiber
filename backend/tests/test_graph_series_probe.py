"""Probe kesiapan rollup Graph Data + jalur seri PON (audit 2026-12-03).

Seri traffic 1m terukur sekitar 0,94 second limit: jalur rollup-nya sendiri
ringan (indeks kind+jam), tetapi tiap panggilan seri mengulang tiga
query probe kesiapan, dan halaman Graph Data menembak banyak panggilan
seri sekaligus. Probe kini di-cache 30 seconds per jenis. Selain itu
pon_traffic_series mengimpor app.models.pon_port yang is not ada
(PonPort tinggal di app.models.olt), sehingga pemanggil pertamanya
akan meledak 500; tes di bawah mengunci jalur impornya.
"""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.core.exceptions import NotFoundError
from app.services import graph_data_service as svc


class _ProbeDb:
    """DB palsu probe: satu pernyataan probe -> (lo, hi, raw_min).

    Bind Postgres semu: cache probe only berlaku for sesi
    Postgres nyata (putaran 57), jadi fake yang menguji perilaku
    cache must be mengaku Postgres seperti fake stats.
    """

    bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

    def __init__(self, lo, hi, raw_min):
        self.lo, self.hi, self.raw_min = lo, hi, raw_min
        self.execute_calls = 0
        self.scalar_calls = 0

    async def execute(self, stmt):
        self.execute_calls += 1
        lo, hi, raw_min = self.lo, self.hi, self.raw_min

        class _Scalars:
            def all(self_inner):
                # Anti-join cakupan putaran 117 mengembalikan id
                # tak tercakup: kosong berarti tercakup penuh.
                return []

            def __iter__(self_inner):
                return iter([])

        class _R:
            def one(self_inner):
                return (lo, hi, raw_min)

            def all(self_inner):
                return []  # tidak ada penanda jendela kotor

            def scalars(self_inner):
                return _Scalars()
        return _R()

    async def scalar(self, stmt, *args, **kwargs):
        self.scalar_calls += 1
        return False

    async def scalars(self, stmt, *args, **kwargs):
        # Cek penanda jendela kotor rollup: tidak ada penanda.
        class _S:
            def all(self_inner):
                return []
        return _S()


@pytest.fixture(autouse=True)
def _clear_probe_cache():
    svc._rollup_probe_cache.clear()
    svc._coverage_cache.clear()
    yield
    svc._rollup_probe_cache.clear()
    svc._coverage_cache.clear()


async def test_rollup_probe_cached_across_series_calls():
    now = datetime.now(UTC)
    floor = now.replace(minute=0, second=0, microsecond=0)
    db = _ProbeDb(lo=floor - timedelta(days=40), hi=floor,
                  raw_min=floor - timedelta(days=40))
    start, end = now - timedelta(hours=720), now
    assert await svc._rollup_ready(db, "traffic", start, end) is True
    assert await svc._rollup_ready(db, "traffic", start, end) is True
    # Probe (lo/hi + raw_min, satu pernyataan sejak putaran 57)
    # hanya jalan sekali untuk dua panggilan seri; cek penanda
    # jendela kotor tetap jalan tiap panggilan (satu query settings
    # murah, tidak di-cache supaya seri tidak membaca rollup basi
    # sesudah hapus manual gagal recompute).
    # Cek cakupan per ONU putaran 117 adalah satu execute anti-join
    # yang mengembalikan id tak tercakup sebatas plafon hibrida
    # (tanpa distinct himpunan tercakup); daftarnya di-cache
    # 10 detik per (jenis, cakupan, bucket tepi rentang) pada sesi
    # Postgres (putaran 69), jadi panggilan kedua tidak mengulang
    # probe per ONU.
    # Execute: panggilan 1 = penanda + probe + anti-join,
    # panggilan 2 = penanda saja (probe + daftar ter-cache).
    # Scalar tidak in use again; raw_min ikut pernyataan probe.
    assert db.execute_calls == 4
    assert db.scalar_calls == 0


async def test_rollup_not_ready_when_backfill_short():
    now = datetime.now(UTC)
    floor = now.replace(minute=0, second=0, microsecond=0)
    db = _ProbeDb(lo=floor - timedelta(days=2), hi=floor,
                  raw_min=floor - timedelta(days=40))
    assert await svc._rollup_ready(
        db, "traffic", now - timedelta(hours=720), now) is False


async def test_pon_traffic_series_reaches_pon_lookup_not_import_error():
    """PON not found must be 404 jujur, not ModuleNotFoundError
    dari impor model yang salah."""

    class _Db:
        async def scalar(self, stmt, *args, **kwargs):
            return 31  # OLT ada dalam cakupan

        async def execute(self, stmt):
            class _R:
                def __iter__(self_inner):
                    # Gerbang OLT + daftar id satu statement outer
                    # join (putaran 531): baris (onu_id, olt_id)
                    # sebelum lookup PON.
                    return iter([(1, 31)])

                def scalar_one_or_none(self_inner):
                    return None  # PON tidak ada

                def scalars(self_inner):
                    class _S:
                        def all(self_s):
                            return [1]
                    return _S()
            return _R()

    user = SimpleNamespace(id=1, role="superadmin", admin_id=None)
    with pytest.raises(NotFoundError):
        await svc.pon_traffic_series(_Db(), user, 31, 1, 1, "1m")
