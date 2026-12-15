"""Putaran 33 (audit E kinerja): stats Graph Data tanpa pindai penuh berulang.

count(*) eksak atas histori traffic produksi adalah seq scan ~420 ms
per muat halaman; ujung min/max kini query ujung indeks terpisah dan
hitungan disimpan 60 seconds per cakupan. Tes ini menjaga kontraknya:
angka tetap eksak saat cache dingin, cache benar-benar menahan
hitungan ulang, cakupan kosong jujur nol/None, dan delete_range
mengosongkan cache supaya angka after hapus langsung segar.
"""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import delete, text

from app.core.db import SessionLocal, engine
from app.models.olt import Olt, PonPort
from app.models.onu import Onu, OnuSignalHistory
from app.models.user import User
from app.schemas.graph_data import GraphDeleteRequest
from app.services import graph_data_service as graph_svc


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


@pytest.fixture(autouse=True)
def _clean_stats_cache():
    graph_svc._invalidate_stats_counts()
    yield
    graph_svc._invalidate_stats_counts()


async def _seed(tag: str):
    async with SessionLocal() as db:
        admin = User(username=f"adm{tag}", full_name="Admin",
                     password_hash="x", role="admin", is_active=True)
        db.add(admin)
        await db.flush()
        olt = Olt(name=f"OLT-{tag}", host="192.0.2.1", vendor="zte",
                  model="C320", cli_username="x", cli_password_enc=b"x",
                  snmp_community_enc=b"x", owner_id=admin.id,
                  pon_port_count=16, is_active=True)
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        db.add(pon)
        await db.flush()
        onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                  serial_number=f"SN{tag}".upper(), status="online")
        db.add(onu)
        await db.flush()
        ids = (admin.id, olt.id, pon.id, onu.id)
        await db.commit()
    return ids


async def _cleanup(ids) -> None:
    admin_id, olt_id, pon_id, onu_id = ids
    async with SessionLocal() as db:
        await db.execute(delete(OnuSignalHistory).where(
            OnuSignalHistory.onu_id == onu_id))
        await db.execute(delete(Onu).where(Onu.id == onu_id))
        await db.execute(delete(PonPort).where(PonPort.id == pon_id))
        await db.execute(delete(Olt).where(Olt.id == olt_id))
        await db.execute(delete(User).where(User.id == admin_id))
        await db.commit()


async def _add_signal(onu_id: int, sampled_at: datetime) -> None:
    async with SessionLocal() as db:
        db.add(OnuSignalHistory(onu_id=onu_id, rx_power_dbm=-20.0,
                                status="online", sampled_at=sampled_at))
        await db.commit()


def _signal_stat(stats):
    return next(s for s in stats if s.kind == "signal")


async def test_stats_count_cached_on_postgres_session():
    # Sesi Postgres semu: hitungan kedua dalam TTL tidak menembak
    # count(*) lagi, ujung min/max tetap dibaca tiap panggilan.
    from types import SimpleNamespace

    from sqlalchemy.dialects import postgresql

    count_calls = 0
    edge = datetime(2026, 12, 1, tzinfo=UTC)

    class _Db:
        bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

        async def execute(self, stmt):
            nonlocal count_calls
            sql = str(stmt.compile(dialect=postgresql.dialect()))
            if "pg_total_relation_size" in sql:
                # Ukuran menumpang statement ujung (putaran 565):
                # empat ujung lalu dua ukuran.
                return SimpleNamespace(
                    one=lambda: (edge, edge, edge, edge, 9, 9))
            if "count(*)" in sql:
                # Kedua hitungan satu pernyataan (putaran 114):
                # satu baris dua angka (traffic, signal).
                count_calls += 1
                return SimpleNamespace(one=lambda: (41, 41))
            # Ujung kedua jenis satu pernyataan (putaran 63): satu
            # baris empat ujung (traffic tertua/terbaru, signal
            # tertua/terbaru).
            return SimpleNamespace(one=lambda: (edge, edge, edge, edge))

    user = User(id=1, username="rootcache", full_name="root",
                password_hash="x", role="superadmin")
    first = await graph_svc.stats(_Db(), user)
    second = await graph_svc.stats(_Db(), user)
    assert count_calls == 1  # satu pernyataan gabungan, kedua dari cache
    assert [s.rows for s in first] == [41, 41]
    assert [s.rows for s in second] == [41, 41]
    assert all(s.oldest_at == edge and s.newest_at == edge for s in second)

    graph_svc._invalidate_stats_counts()
    await graph_svc.stats(_Db(), user)
    assert count_calls == 2


async def test_stats_exact_edges_and_cache():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    ids = await _seed(uuid.uuid4().hex[:6])
    admin_id, _olt_id, _pon_id, onu_id = ids
    try:
        now = datetime.now(UTC)
        await _add_signal(onu_id, now - timedelta(hours=3))
        await _add_signal(onu_id, now - timedelta(hours=1))
        async with SessionLocal() as db:
            admin = await db.get(User, admin_id)
            stat = _signal_stat(await graph_svc.stats(db, admin))
        assert stat.rows == 2
        assert stat.oldest_at == now - timedelta(hours=3)
        assert stat.newest_at == now - timedelta(hours=1)

        # Cache menahan hitungan ulang: baris baru belum terhitung,
        # tetapi ujung terbaru (tanpa cache) langsung bergerak.
        await _add_signal(onu_id, now)
        async with SessionLocal() as db:
            admin = await db.get(User, admin_id)
            stat = _signal_stat(await graph_svc.stats(db, admin))
        assert stat.rows == 2
        assert stat.newest_at == now

        # Sesudah invalidasi hitungan eksak lagi.
        graph_svc._invalidate_stats_counts()
        async with SessionLocal() as db:
            admin = await db.get(User, admin_id)
            stat = _signal_stat(await graph_svc.stats(db, admin))
        assert stat.rows == 3
    finally:
        await _cleanup(ids)


async def test_stats_empty_scope_is_honest_zero():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    # Admin tanpa OLT: cakupan kosong menghasilkan nol dan None,
    # bukan galat dan bukan angka cakupan lain.
    tag = uuid.uuid4().hex[:6]
    async with SessionLocal() as db:
        admin = User(username=f"adm{tag}", full_name="Admin",
                     password_hash="x", role="admin", is_active=True)
        db.add(admin)
        await db.commit()
        admin_id = admin.id
    try:
        async with SessionLocal() as db:
            admin = await db.get(User, admin_id)
            out = await graph_svc.stats(db, admin)
        assert [(s.kind, s.rows, s.oldest_at, s.newest_at) for s in out] == [
            ("traffic", 0, None, None), ("signal", 0, None, None)]
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(User).where(User.id == admin_id))
            await db.commit()


async def test_delete_range_invalidates_stats_cache():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    ids = await _seed(uuid.uuid4().hex[:6])
    admin_id, olt_id, _pon_id, onu_id = ids
    try:
        now = datetime.now(UTC)
        await _add_signal(onu_id, now - timedelta(hours=2))
        async with SessionLocal() as db:
            admin = await db.get(User, admin_id)
            assert _signal_stat(await graph_svc.stats(db, admin)).rows == 1

        today = datetime.now(graph_svc.WIB).date()
        body = GraphDeleteRequest(
            kinds=["signal"], date_from=today - timedelta(days=1),
            date_to=today, olt_id=olt_id, confirm=True)
        async with SessionLocal() as db:
            admin = await db.get(User, admin_id)
            result = await graph_svc.delete_range(db, body, admin)
        assert result.total == 1

        # Tanpa invalidasi manual angka langsung nol.
        async with SessionLocal() as db:
            admin = await db.get(User, admin_id)
            stat = _signal_stat(await graph_svc.stats(db, admin))
        assert stat.rows == 0
        assert stat.oldest_at is None and stat.newest_at is None
    finally:
        await _cleanup(ids)


async def test_stats_count_cache_sweeps_expired_scopes():
    # Kunci cache adalah tuple cakupan OLT: cakupan lama (akses OLT
    # berubah) tidak pernah dibaca lagi, jadi entri kedaluwarsa
    # disapu saat cache melewati ambang, pola cache armada/cakupan
    # rollup. Entri segar cakupan lain tidak ikut terbuang.
    import time
    from types import SimpleNamespace

    class _Db:
        bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

        async def execute(self, _stmt):
            # _stats_count kini delegasi hitungan gabungan
            # (putaran 114): satu baris dua angka (traffic, signal).
            return SimpleNamespace(one=lambda: (7, 7))

    now = time.monotonic()
    expired_at = now - graph_svc._STATS_COUNT_TTL_S - 1
    for i in range(300):
        graph_svc._stats_count_cache[("signal", (i,))] = (expired_at, i)
    fresh_key = ("traffic", (999,))
    graph_svc._stats_count_cache[fresh_key] = (now, 5)

    rows = await graph_svc._stats_count(
        _Db(), "signal", graph_svc.MODELS["signal"], (42,))
    assert rows == 7
    assert graph_svc._stats_count_cache[("signal", (42,))][1] == 7
    assert graph_svc._stats_count_cache[fresh_key][1] == 5
    assert ("signal", (0,)) not in graph_svc._stats_count_cache
    # Hitungan gabungan (putaran 114) ikut menyimpan jenis traffic
    # cakupan yang sama: tersisa traffic segar (999,), signal (42,),
    # dan traffic (42,).
    assert len(graph_svc._stats_count_cache) == 3
