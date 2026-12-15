"""Putaran 346 backend E/F.

E346-1: stats Graph Data ter-scope membaca epoch graph yang
sama dua kali per muat, sekali di _stats_edges_scoped untuk
menilai hit ujung tertua dan sekali lagi di _stats_counts
untuk menilai hit hitungan, padahal keduanya menilai cache
terhadap epoch yang sama dalam respons yang sama. Satu
bacaan epoch di stats() melayani keduanya; bacaan epoch
sesudah hitung pada jalur miss hitungan dipertahankan
(penjaga purge di tengah pemindaian putaran 328).

F346-1: reset cache terpusat conftest melewatkan potret
interval boot sampler traffic (_boot_interval_minutes,
putaran 305). start_scheduler memasangnya pada tiap tes
scheduler, jadi tes sampler berikutnya menilai jendela
delta dari interval tes scheduler sebelumnya, bukan dari
pengaturan yang diberikannya sendiri, bergantung urutan
suite.
"""

import time
from datetime import UTC, datetime
from types import SimpleNamespace

from app.models.user import User
from app.services import graph_data_service as gd
from app.services import onu_traffic_history_service as th


class _ScopeDb:
    """Sesi Postgres semu: statement cakupan menjawab id OLT
    ter-scope; statement lain tidak boleh datang pada jalur
    hit penuh ini."""

    bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

    async def execute(self, _stmt):
        return SimpleNamespace(scalars=lambda: [101])


async def test_e346_1_stats_ter_scope_satu_bacaan_epoch(monkeypatch):
    scope_ids = (101,)
    now_mono = time.monotonic()
    oldest = datetime(2026, 12, 1, tzinfo=UTC)
    newest = datetime(2026, 12, 12, tzinfo=UTC)
    for kind in gd.MODELS:
        gd._stats_count_cache[(kind, scope_ids)] = (now_mono, 42)
        gd._stats_count_epoch[(kind, scope_ids)] = 7
        gd._stats_oldest_cache[(kind, scope_ids)] = (
            now_mono, gd._cache_generation, oldest)
        gd._stats_oldest_epoch[(kind, scope_ids)] = 7
    calls = {"epoch": 0}

    async def counting_epoch(_db):
        calls["epoch"] += 1
        return 7

    async def fake_edges_compute(_db, _scope_ids, wanted):
        # Ujung tertua ter-cache: hanya ujung terbaru yang
        # diminta hidup.
        assert wanted == [(kind, True) for kind in gd.MODELS]
        return {key: newest for key in wanted}

    monkeypatch.setattr(gd, "_graph_epoch", counting_epoch)
    monkeypatch.setattr(gd, "_stats_edges_compute", fake_edges_compute)
    user = User(id=5, username="uji346", full_name="Uji", role="admin")
    out = await gd.stats(_ScopeDb(), user)
    assert [row.rows for row in out] == [42, 42]
    assert [row.oldest_at for row in out] == [oldest, oldest]
    assert [row.newest_at for row in out] == [newest, newest]
    # Satu epoch untuk penilaian hit ujung tertua DAN hitungan.
    assert calls["epoch"] == 1


def test_f346_1_reset_conftest_mengosongkan_interval_boot():
    from conftest import reset_module_caches

    th.set_boot_traffic_interval({"traffic_sample_minutes": 60})
    reset_module_caches()
    assert th._boot_interval_minutes is None
    assert th.effective_traffic_interval_minutes(
        {"traffic_sample_minutes": 1}) == 1
