"""Putaran 37 paket Graph Data backend (audit E-03, E-04, E-11, F4, F13).

- E-03: gerbang rollup satu EXISTS anti-join, tanpa distinct himpunan
  tercakup dan tanpa materialisasi id cakupan ke Python.
- E-04: fleet satu pemindaian mengembalikan peta per bucket + total,
  larik terurut ter-cache 30 seconds per cakupan termaterialisasi;
  penanda kotor tetap dibaca segar tiap panggilan.
- E-11: tepi stats ter-scope satu sweep lateral per jenis (min+max
  sekaligus); purge_expired menginvalidasi cache hitungan stats
  after batch tiap jenis berhasil.
- F4: TTL cache stats, isolasi kunci scope, bentuk edge ter-scope,
  hitungan+ujung traffic dan signal di DB nyata.
- F13: seri 2d/1m (celah bucket absen, not nol), seri per ONU via
  serial + scope, Value sukses pon_traffic_series, definisi indeks
  jalur panas, dan batas jumlah statement seri utuh.
"""

import time
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, select, text
from sqlalchemy.dialects import postgresql

from app.core.db import SessionLocal, engine
from app.core.exceptions import NotFoundError
from app.models.olt import Olt, PonPort
from app.models.onu import (
    Onu,
    OnuGraphRollup,
    OnuSignalHistory,
    OnuTrafficHistory,
)
from app.models.user import User
from app.schemas.graph_data import GraphRetention
from app.services import graph_data_service as svc


@pytest.fixture(autouse=True)
def _clean_caches():
    svc._rollup_probe_cache.clear()
    # getattr: fixture tetap jalan terhadap kode lama saat tes ini
    # dibuktikan gagal di sana (cache fleet belum ada).
    getattr(svc, "_fleet_cache", {}).clear()
    getattr(svc, "_coverage_cache", {}).clear()
    svc._invalidate_stats_counts()
    yield
    svc._rollup_probe_cache.clear()
    getattr(svc, "_fleet_cache", {}).clear()
    getattr(svc, "_coverage_cache", {}).clear()
    svc._invalidate_stats_counts()


def _sql(stmt) -> str:
    try:
        return str(stmt.compile(dialect=postgresql.dialect(),
                                compile_kwargs={"literal_binds": True}))
    except Exception:
        return str(stmt)


def _floor_hour(dt: datetime) -> datetime:
    return dt.replace(minute=0, second=0, microsecond=0)


class _Scalars:
    def __init__(self, values):
        self._values = list(values)

    def all(self):
        return list(self._values)

    def __iter__(self):
        return iter(self._values)


class _Res:
    def __init__(self, rows=None, one=None, scalars=()):
        self._rows = rows or []
        self._one = one
        self._scalars = list(scalars)

    def all(self):
        return self._rows

    def one(self):
        return self._one

    def scalars(self):
        return _Scalars(self._scalars)

    def __iter__(self):
        return iter(self._rows)


# --- E-03: gerbang rollup satu EXISTS anti-join ------------------------------


class _GateDb:
    """DB palsu gerbang: penanda kosong, probe segar, cakupan diatur tes.

    Bind Postgres semu: cache probe only for sesi Postgres
    nyata (putaran 57) dan tes ini mengukur perilaku sesudah
    probe hangat.
    """

    bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

    def __init__(self, uncovered: bool):
        now = datetime.now(UTC)
        self.floor = _floor_hour(now)
        self.uncovered = uncovered
        self.records: list[tuple[str, str]] = []

    async def execute(self, stmt):
        sql = _sql(stmt)
        self.records.append(("execute", sql))
        if "settings" in sql:
            return _Res(rows=[])
        if "EXISTS" in sql:
            # Anti-join cakupan putaran 117 mengembalikan id tak
            # tercakup sebatas plafon hibrida, bukan boolean.
            return _Res(scalars=[101] if self.uncovered else [])
        # Probe satu pernyataan (putaran 57): (lo, hi, raw_min).
        return _Res(one=(self.floor - timedelta(days=40), self.floor,
                         self.floor - timedelta(days=40)))

    async def scalar(self, stmt, *a, **k):
        sql = _sql(stmt)
        self.records.append(("scalar", sql))
        return self.uncovered


async def test_rollup_ready_antijoin_terbatas_dan_cache():
    now = datetime.now(UTC)
    start, end = now - timedelta(hours=720), now
    scope = select(Onu.id).where(Onu.olt_id == 7)
    db = _GateDb(uncovered=False)
    # Hangatkan cache probe, lalu ukur panggilan berikutnya.
    assert await svc._rollup_ready(db, "traffic", start, end, scope) is True
    # Panggilan pertama membayar satu anti-join cakupan (putaran
    # 37, bentuk id terbatas putaran 117): id tak tercakup
    # sebatas plafon hibrida. Sejak putaran 144 bentuknya jalur
    # cepat kandidat ekor bila probe membuktikan rollup lengkap:
    # kandidat DISTINCT jendela ekor histori (bukan distinct
    # himpunan tercakup atas seluruh histori seperti bentuk lama
    # yang dilarang putaran 37) + satu anti-probe rollup.
    # Putaran 150 membuang jendela tepi awal kandidatnya: ONU
    # ber-sampel hanya di sana tidak menyumbang baris seri.
    first_sqls = [sql for _m, sql in db.records]
    coverage = [sql for sql in first_sqls if "EXISTS" in sql]
    assert len(coverage) == 1
    assert "NOT (EXISTS" in coverage[0]
    assert "onu_traffic_history" in coverage[0]
    assert "onu_graph_rollup" in coverage[0]
    assert "DISTINCT" in coverage[0]
    # DISTINCT hanya di statement cakupan itu, dan kandidatnya
    # dibatasi satu jendela sampled_at ekor [hi, end), bukan
    # pemindaian distinct seluruh histori.
    assert not any("DISTINCT" in sql for sql in first_sqls
                   if sql is not coverage[0])
    assert coverage[0].count("sampled_at >=") == 1
    db.records.clear()
    assert await svc._rollup_ready(db, "traffic", start, end, scope) is True
    # Sesudah probe + daftar tak tercakup hangat (cache putaran
    # 69) hanya dua statement: penanda kotor (selalu segar) +
    # materialisasi kunci cakupan subquery ini. Anti-join tidak
    # diulang selama TTL cache; pemanggil produksi (series)
    # memasok daftar id termaterialisasi sehingga kunci itu tanpa
    # query tambahan.
    assert len(db.records) == 2
    sqls = [sql for _m, sql in db.records]
    assert not any("EXISTS" in sql for sql in sqls)
    # Semantik gerbang: ada ONU tak tercakup = tidak siap. Vonis
    # tersimpan dikosongkan dulu (setara TTL habis / recompute
    # rollup) supaya anti-join menilai keadaan baru.
    svc._coverage_cache.clear()
    db.uncovered = True
    assert await svc._rollup_ready(db, "traffic", start, end, scope) is False
    # Cakupan kosong tidak pernah memblokir.
    assert await svc._rollup_ready(db, "traffic", start, end, []) is True


# --- E-04: fleet satu pemindaian + cache larik -------------------------------


class _SeriesDb:
    """DB palsu seri utuh (Postgres semu): rollup siap, baris agregat
    dan span armada tetap, semua statement dicatat."""

    bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

    def __init__(self):
        self.floor = _floor_hour(datetime.now(UTC))
        self.records: list[tuple[str, str]] = []
        self.spans = [(self.floor - timedelta(days=40), None),
                      (self.floor - timedelta(days=40), None)]

    async def execute(self, stmt):
        sql = _sql(stmt)
        self.records.append(("execute", sql))
        if "settings" in sql:
            return _Res(rows=[])
        if "EXISTS" in sql:
            # Anti-join cakupan putaran 117: tidak ada ONU tak
            # tercakup pada fake ini (rollup siap murni).
            return _Res(scalars=[])
        if "set_config" in sql:
            return _Res(rows=[])
        if "date_bin" in sql:
            if "'signal'" in sql:
                return _Res(rows=[(self.floor, -20.5, -21.25, 2, 2)])
            return _Res(rows=[(self.floor, 100.0, 50.0, 2, 2)])
        if "created_at" in sql:
            return _Res(rows=list(self.spans))
        if "onu_graph_rollup_coarse" in sql:
            # Probe kasar (putaran 183): (lo, hi) bucket kasar.
            return _Res(one=(self.floor - timedelta(days=40), self.floor))
        # Probe satu pernyataan (putaran 57): (lo, hi, raw_min).
        return _Res(one=(self.floor - timedelta(days=40), self.floor,
                         self.floor - timedelta(days=40)),
                    scalars=[1, 2])

    async def scalar(self, stmt, *a, **k):
        sql = _sql(stmt)
        self.records.append(("scalar", sql))
        if "EXISTS" in sql:
            return False
        return 2


async def test_series_fleet_single_scan_cached_across_kinds():
    db = _SeriesDb()
    user = User(id=1, username="root37", full_name="root",
                password_hash="x", role="superadmin")
    traffic = await svc.series(db, user, "traffic", "1m")
    signal = await svc.series(db, user, "signal", "1m")
    assert traffic.points[0].download_bps == 100
    assert traffic.points[0].onu_total == 2
    assert traffic.points[0].onu_measured == 2
    assert signal.points[0].rx_dbm == -20.5

    sqls = [sql for _m, sql in db.records]
    fleet_scans = [s for s in sqls if "created_at" in s]
    # Satu pemindaian fleet untuk dua panggilan seri: panggilan
    # kedua (jenis lain, cakupan sama) memakai cache larik 30 detik.
    # Kode lama memindai dua kali per panggilan (COUNT total +
    # pemindaian bucket) sehingga asersi ini gagal di sana.
    assert len(fleet_scans) == 1
    assert not any("count(*)" in s and "deleted_at IS NULL" in s
                   and "onus" in s for s in sqls)
    # Penanda kotor TIDAK di-cache: dibaca segar pada tiap panggilan,
    # dan sejak kurung validasi seri (putaran 325 B325-6) dibaca
    # sebelum dan sesudah hitungan tiap panggilan: 2 panggilan x
    # (1 bacaan gerbang + 2 bacaan kurung) = 6.
    assert len([s for s in sqls if "settings" in s]) == 6
    # Cakupan rollup satu EXISTS per panggilan, probe per jenis sekali.
    assert len([s for s in sqls if "EXISTS" in s]) == 2
    # Putaran 66 membalik E-13d putaran 42 untuk bucket di atas
    # granularitas rollup: tingkat dalam menggabungkan baris per
    # ONU menjadi puluhan ribu grup dan meluap ke disk pada
    # work_mem bawaan (terukur lokal), jadi jalur rollup 1m kini
    # memasang work_mem lokal sekali per panggilan seri. Bucket
    # 30 menit (1d) tidak memasang apa pun: agregasinya satu
    # tingkat per bucket.
    assert len([s for s in sqls if "set_config('work_mem'" in s]) == 2
    # Putaran 138: seri armada (cakupan None) juga memasang
    # penalaan paralel lokal sekali per panggilan.
    assert len([s for s in sqls
                if "max_parallel_workers_per_gather" in s]) == 2
    # Batas statement seri utuh (F13): 7 panggilan pertama
    # (penanda, probe satu pernyataan, EXISTS, probe kasar
    # putaran 183, set_config penalaan satu statement putaran
    # 507 yang memuat work_mem putaran 66 dan paralel putaran
    # 138, agregat, fleet) + 6 panggilan kedua
    # (fleet dari cache; probe kasar per jenis, jadi jenis kedua
    # membayar probe kasarnya sendiri sekali). Probe satu
    # pernyataan putaran 57 memangkas dua statement dari anggaran
    # lama 11.
    # 13 statement lama + 4 bacaan kurung validasi seri (2 per
    # panggilan, putaran 325 B325-6).
    assert len(db.records) == 17


class _FleetPgDb:
    bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

    def __init__(self, base):
        self.base = base
        self.scans = 0

    async def execute(self, stmt):
        sql = _sql(stmt)
        self.scans += 1
        # Putaran 81: cakupan termaterialisasi menjadi ANY(ARRAY[...])
        # di Postgres, bukan IN daftar bind parameter.
        if "IN (1, 2)" in sql or "ARRAY[1, 2]" in sql:
            return _Res(rows=[(self.base - timedelta(hours=1), None),
                              (self.base - timedelta(hours=1), None)])
        return _Res(rows=[(self.base - timedelta(hours=1), None),
                          (self.base - timedelta(hours=2),
                           self.base + timedelta(hours=1))])


async def test_fleet_arrays_cached_ttl_and_scope_isolation():
    base = datetime(2026, 12, 1, tzinfo=UTC)
    db = _FleetPgDb(base)
    rows = [(base, 1.0, 2.0, 1, 1), (base + timedelta(hours=1), 1.0, 2.0, 1, 1)]
    fleet, total = await svc._fleet_by_bucket(db, [1, 2], rows, timedelta(hours=1))
    assert total == 2
    assert fleet == {base: 2, base + timedelta(hours=1): 2}
    # Panggilan kedua cakupan sama: tanpa pemindaian baru.
    fleet2, total2 = await svc._fleet_by_bucket(
        db, [2, 1], rows[:1], timedelta(hours=1))
    assert (fleet2, total2) == ({base: 2}, 2)
    assert db.scans == 1
    # Cakupan lain tidak menerima larik cakupan pertama.
    _fleet3, total3 = await svc._fleet_by_bucket(db, [3], rows, timedelta(hours=1))
    assert total3 == 1
    assert db.scans == 2
    # Sesudah TTL 30 detik larik dibaca ulang.
    stamp, epoch, arrays = svc._fleet_cache[(1, 2)]
    svc._fleet_cache[(1, 2)] = (time.monotonic() - 31, epoch, arrays)
    await svc._fleet_by_bucket(db, [1, 2], rows, timedelta(hours=1))
    assert db.scans == 3


# --- E-11 + F4: tepi stats lateral, TTL, isolasi scope -----------------------


class _StatsDb:
    """DB palsu stats Admin: scope satu OLT, hitungan per scope."""

    bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

    def __init__(self, scope_ids, counts):
        self.scope_ids = scope_ids
        self.counts = counts  # olt_id -> hitungan
        self.edge = (datetime(2026, 12, 1, tzinfo=UTC),
                     datetime(2026, 12, 4, tzinfo=UTC))
        self.records: list[tuple[str, str]] = []

    async def execute(self, stmt):
        sql = _sql(stmt)
        self.records.append(("execute", sql))
        if "FROM olts" in sql:
            return _Res(scalars=list(self.scope_ids))
        if "count(*)" in sql:
            # Kedua hitungan satu pernyataan (putaran 114): satu
            # baris (traffic, signal) untuk scope pernyataan ini.
            for olt_id, n in self.counts.items():
                if str(olt_id) in sql:
                    return _Res(one=(n, n))
            return _Res(one=(0, 0))
        # Ujung kedua jenis satu pernyataan (putaran 63): satu baris
        # (traffic tertua, traffic terbaru, signal tertua, signal terbaru).
        return _Res(one=(self.edge[0], self.edge[1],
                         self.edge[0], self.edge[1]))

    async def scalar(self, stmt, *a, **k):
        sql = _sql(stmt)
        self.records.append(("scalar", sql))
        return self.edge[0]


def _admin(uid: int) -> User:
    return User(id=uid, username=f"adm37_{uid}", full_name="Admin",
                password_hash="x", role="admin", is_active=True)


async def test_stats_edges_scoped_single_lateral_sweep():
    db = _StatsDb([101], {101: 7})
    out = await svc.stats(db, _admin(9))
    assert [s.rows for s in out] == [7, 7]
    assert all(s.oldest_at == db.edge[0] and s.newest_at == db.edge[1]
               for s in out)
    edge_sqls = [sql for _m, sql in db.records
                 if ("onu_traffic_history" in sql or "onu_signal_history" in sql)
                 and ("min(" in sql or "ORDER BY" in sql)]
    # Satu sweep gabungan untuk kedua jenis (putaran 63), bukan satu
    # sweep per jenis: empat probe ujung LIMIT 1 (tertua/terbaru x
    # traffic/signal) dalam pernyataan yang sama, bukan agregat
    # min/max per ONU yang bisa memindai seluruh rentang indeksnya.
    assert len(edge_sqls) == 1
    sql = edge_sqls[0]
    assert "onu_traffic_history" in sql and "onu_signal_history" in sql
    assert sql.count("LIMIT 1") == 4
    assert "ORDER BY" in sql


async def test_stats_cache_scope_isolation():
    db_a = _StatsDb([101], {101: 11, 202: 22})
    db_b = _StatsDb([202], {101: 11, 202: 22})
    out_a = await svc.stats(db_a, _admin(9))
    out_b = await svc.stats(db_b, _admin(10))
    assert [s.rows for s in out_a] == [11, 11]
    # Admin kedua tidak menerima hitungan Admin pertama: hitungan
    # dijalankan lagi untuk scope-nya sendiri (satu pernyataan
    # gabungan per scope, putaran 114).
    assert [s.rows for s in out_b] == [22, 22]
    counts = [sql for db in (db_a, db_b) for _m, sql in db.records
              if "count(*)" in sql]
    assert len(counts) == 2


async def test_stats_cache_expires_after_ttl():
    count_calls = 0
    edge = datetime(2026, 12, 1, tzinfo=UTC)

    class _Db:
        bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

        async def execute(self, stmt, *a, **k):
            nonlocal count_calls
            sql = _sql(stmt)
            if "pg_total_relation_size" in sql:
                # Ukuran menumpang statement ujung (putaran 565).
                return SimpleNamespace(
                    one=lambda: (edge, edge, edge, edge, 9, 9))
            if "count(*)" in sql:
                # Kedua hitungan satu pernyataan (putaran 114).
                count_calls += 1
                return SimpleNamespace(one=lambda: (41, 41))
            # Ujung kedua jenis satu pernyataan (putaran 63): satu
            # baris empat ujung (traffic tertua/terbaru, signal
            # tertua/terbaru).
            return SimpleNamespace(one=lambda: (edge, edge, edge, edge))

    user = User(id=1, username="root37ttl", full_name="root",
                password_hash="x", role="superadmin")
    await svc.stats(_Db(), user)
    await svc.stats(_Db(), user)
    assert count_calls == 1  # panggilan kedua dari cache
    # Mundurkan stempel cache melewati TTL (300 detik sejak
    # putaran 126): hitungan wajib dijalankan lagi tanpa
    # invalidasi manual.
    for key, (_stamp, value) in list(svc._stats_count_cache.items()):
        svc._stats_count_cache[key] = (
            time.monotonic() - svc._STATS_COUNT_TTL_S - 1, value)
    await svc.stats(_Db(), user)
    assert count_calls == 2


async def test_purge_expired_invalidates_stats_cache(monkeypatch):
    async def _retention(_db):
        return GraphRetention(traffic=30, signal=0)

    async def _batched(_db, _model, _conds, progress=None, heartbeat=None):
        if progress is not None:
            progress["total"] = 5
        return 5

    async def _recompute_fails(*_a, **_k):
        raise RuntimeError("recompute gagal")

    monkeypatch.setattr(svc, "get_retention", _retention)
    monkeypatch.setattr(svc, "_delete_batched", _batched)
    monkeypatch.setattr(svc, "recompute_rollup", _recompute_fails)

    class _Db:
        def add(self, _obj):
            pass

        async def flush(self):
            pass

        async def commit(self):
            pass

        async def rollback(self):
            pass

        async def get(self, _model, _key):
            return None

        async def execute(self, _stmt):
            return SimpleNamespace(rowcount=0)

    svc._stats_count_cache[("traffic", None)] = (time.monotonic(), 99)
    svc._stats_count_cache[("signal", None)] = (time.monotonic(), 88)
    purged = await svc.purge_expired(_Db(), now=datetime.now(UTC))
    assert purged == {"traffic": 5, "signal": 0}
    # Batch traffic berhasil ter-commit: cache stats kosong walau
    # recompute rollup sesudahnya gagal. Kode lama tidak
    # menginvalidasi di jalur purge sehingga asersi ini gagal.
    assert svc._stats_count_cache == {}


# --- F13: definisi indeks jalur panas ----------------------------------------


def test_graph_hot_path_index_definitions():
    def cols(model, name):
        idx = next(i for i in model.__table__.indexes if i.name == name)
        return [c.name for c in idx.columns], idx.unique

    # Kunci unik rollup memuat slot/port sejak putaran 109 (P6):
    # ONU yang pindah PON di tengah bucket punya dua baris bucket.
    rollup_uq, unique = cols(OnuGraphRollup, "uq_onu_graph_rollup_onu_kind_hour_pos")
    assert rollup_uq == ["onu_id", "kind", "hour_start", "slot", "port"] and unique
    rollup_kind, _ = cols(OnuGraphRollup, "ix_onu_graph_rollup_kind_hour_onu")
    assert rollup_kind == ["kind", "hour_start", "onu_id"]
    traffic, _ = cols(OnuTrafficHistory, "ix_onu_traffic_onu_sampled_v2")
    assert traffic == ["onu_id", "sampled_at"]
    signal, _ = cols(OnuSignalHistory, "ix_onu_signal_onu_sampled_v2")
    assert signal == ["onu_id", "sampled_at"]


# --- DB nyata -----------------------------------------------------------------


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


async def _seed(tag: str, onus_per_pon: int = 1, pons: int = 1):
    """Admin + OLT + PON(s) + ONU(s). Mengembalikan (admin, olt, pons, onus)."""
    async with SessionLocal() as db:
        admin = User(username=f"r37_{tag}", full_name=tag, password_hash="x",
                     role="admin", is_active=True)
        db.add(admin)
        await db.flush()
        olt = Olt(name=f"r37_{tag}", host="192.0.2.37", vendor="zte",
                  model="C320", cli_username="x", cli_password_enc=b"x",
                  snmp_community_enc=b"x", owner_id=admin.id,
                  pon_port_count=16, cli_port=43000 + int(tag, 16) % 9000,
                  status="online", is_active=True)
        db.add(olt)
        await db.flush()
        pon_rows, onu_rows = [], []
        idx = 0
        for p in range(1, pons + 1):
            pon = PonPort(olt_id=olt.id, slot=1, port=p)
            db.add(pon)
            await db.flush()
            pon_rows.append(pon)
            for _ in range(onus_per_pon):
                idx += 1
                onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=idx,
                          serial_number=f"R37{tag.upper()}{idx}", status="online")
                db.add(onu)
                onu_rows.append(onu)
        await db.flush()
        ids = (admin.id, olt.id, [p.id for p in pon_rows],
               [o.id for o in onu_rows],
               [o.serial_number for o in onu_rows])
        await db.commit()
    return ids


async def _cleanup(ids, extra_users=()) -> None:
    admin_id, olt_id, pon_ids, onu_ids, _serials = ids
    async with SessionLocal() as db:
        await db.execute(delete(OnuGraphRollup).where(
            OnuGraphRollup.onu_id.in_(onu_ids)))
        await db.execute(delete(OnuTrafficHistory).where(
            OnuTrafficHistory.onu_id.in_(onu_ids)))
        await db.execute(delete(OnuSignalHistory).where(
            OnuSignalHistory.onu_id.in_(onu_ids)))
        await db.execute(delete(Onu).where(Onu.id.in_(onu_ids)))
        await db.execute(delete(PonPort).where(PonPort.id.in_(pon_ids)))
        await db.execute(delete(Olt).where(Olt.id == olt_id))
        await db.execute(delete(User).where(
            User.id.in_([admin_id, *extra_users])))
        await db.commit()


async def test_stats_traffic_and_signal_real_db():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    ids = await _seed(uuid.uuid4().hex[:6])
    admin_id, _olt_id, _pon_ids, onu_ids, _serials = ids
    onu_id = onu_ids[0]
    root_id = None
    try:
        now = datetime.now(UTC)
        async with SessionLocal() as db:
            for hours_ago in (5, 2):
                db.add(OnuTrafficHistory(
                    onu_id=onu_id, in_octets=1, out_octets=2,
                    in_bps=1_000_000, out_bps=500_000,
                    sampled_at=now - timedelta(hours=hours_ago)))
            for hours_ago in (3, 1):
                db.add(OnuSignalHistory(
                    onu_id=onu_id, rx_power_dbm=-20.0, status="online",
                    sampled_at=now - timedelta(hours=hours_ago)))
            root = User(username=f"r37root{uuid.uuid4().hex[:6]}",
                        full_name="root", password_hash="x",
                        role="superadmin", is_active=True)
            db.add(root)
            await db.flush()
            root_id = root.id
            await db.commit()
        async with SessionLocal() as db:
            admin = await db.get(User, admin_id)
            out = {s.kind: s for s in await svc.stats(db, admin)}
        assert out["traffic"].rows == 2
        assert out["traffic"].oldest_at == now - timedelta(hours=5)
        assert out["traffic"].newest_at == now - timedelta(hours=2)
        assert out["signal"].rows == 2
        assert out["signal"].oldest_at == now - timedelta(hours=3)
        assert out["signal"].newest_at == now - timedelta(hours=1)
        # Superadmin melihat superset global (data tes lain mungkin
        # ada): hitungan dan ujungnya tidak boleh lebih sempit.
        async with SessionLocal() as db:
            root = await db.get(User, root_id)
            out_root = {s.kind: s for s in await svc.stats(db, root)}
        for kind in ("traffic", "signal"):
            assert out_root[kind].rows >= out[kind].rows
            assert out_root[kind].oldest_at <= out[kind].oldest_at
            assert out_root[kind].newest_at >= out[kind].newest_at
    finally:
        await _cleanup(ids, extra_users=[root_id] if root_id else ())


async def test_rollup_ready_list_scope_real_db():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    ids = await _seed(uuid.uuid4().hex[:6], onus_per_pon=3)
    _admin_id, _olt_id, _pon_ids, onu_ids, _serials = ids
    base = _floor_hour(datetime.now(UTC)) - timedelta(days=2)
    try:
        async with SessionLocal() as db:
            for onu_id in onu_ids[:2]:  # ONU ketiga sengaja tanpa sampel
                for hour in range(10):
                    db.add(OnuTrafficHistory(
                        onu_id=onu_id, in_octets=1, out_octets=2,
                        in_bps=1_000_000, out_bps=500_000,
                        sampled_at=base + timedelta(hours=hour)))
            await db.commit()
        start, end = base, base + timedelta(hours=10)
        async with SessionLocal() as db:
            await svc.recompute_rollup(
                db, start, end,
                onu_ids=select(Onu.id).where(Onu.id == onu_ids[0]))
            await db.commit()
            # ONU kedua ber-sampel mentah tanpa rollup: tidak siap,
            # untuk scope daftar maupun subquery.
            assert not await svc._rollup_ready(
                db, "traffic", start, end, [onu_ids[0], onu_ids[1]])
            assert not await svc._rollup_ready(
                db, "traffic", start, end,
                select(Onu.id).where(Onu.id.in_(onu_ids[:2])))
            # ONU tanpa sampel tidak memblokir; scope kosong siap.
            assert await svc._rollup_ready(
                db, "traffic", start, end, [onu_ids[0], onu_ids[2]])
            assert await svc._rollup_ready(db, "traffic", start, end, [])
    finally:
        await _cleanup(ids)


async def test_series_2d_gap_absent_1m_and_per_onu_scope_real_db():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    ids = await _seed(uuid.uuid4().hex[:6], onus_per_pon=2)
    admin_id, olt_id, _pon_ids, onu_ids, serials = ids
    base = _floor_hour(datetime.now(UTC)) - timedelta(hours=30)
    other_id = None
    try:
        async with SessionLocal() as db:
            for onu_id, bps in zip(onu_ids, (1_000_000, 2_000_000), strict=True):
                for hour in list(range(6)) + list(range(12, 18)):
                    db.add(OnuTrafficHistory(
                        onu_id=onu_id, in_octets=1, out_octets=2,
                        in_bps=bps, out_bps=bps // 2,
                        sampled_at=base + timedelta(hours=hour)))
            other = User(username=f"r37oth{uuid.uuid4().hex[:6]}",
                         full_name="other", password_hash="x",
                         role="admin", is_active=True)
            db.add(other)
            await db.flush()
            other_id = other.id
            await db.commit()
        async with SessionLocal() as db:
            await svc.refresh_rollup(db)
            admin = await db.get(User, admin_id)
            result = await svc.series(db, admin, "traffic", "2d", olt_id)
            gap_start, gap_end = base + timedelta(hours=6), base + timedelta(hours=12)
            assert result.points
            # Bucket celah 6 jam absen (garis putus), bukan titik nol.
            assert not any(gap_start <= p.sampled_at < gap_end
                           for p in result.points)
            assert all(p.download_bps not in (0, None) for p in result.points)
            mid = next(p for p in result.points
                       if p.sampled_at == base + timedelta(hours=3))
            assert mid.download_bps == 1_500_000
            assert mid.onu_measured == 2 and mid.onu_total == 2
            # 1m: bucket 12 jam, nilai sama, tanpa titik nol.
            result_1m = await svc.series(db, admin, "traffic", "1m", olt_id)
            assert result_1m.points
            assert all(p.download_bps == 1_500_000 and p.onu_measured == 2
                       and p.onu_total == 2 for p in result_1m.points)
            stamps = [p.sampled_at for p in result_1m.points]
            assert stamps == sorted(set(stamps))
            # Seri per ONU lewat serial: rata-rata satu ONU saja.
            single = await svc.series(
                db, admin, "traffic", "2d", onu_serial=serials[0])
            assert single.points
            assert all(p.download_bps == 1_000_000 and p.onu_total == 1
                       for p in single.points)
            # Serial milik Admin lain: 404, bukan titik bocor.
            other = await db.get(User, other_id)
            with pytest.raises(NotFoundError):
                await svc.series(db, other, "traffic", "2d",
                                 onu_serial=serials[0])
    finally:
        await _cleanup(ids, extra_users=[other_id] if other_id else ())


async def test_pon_traffic_series_success_values_real_db():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    ids = await _seed(uuid.uuid4().hex[:6], onus_per_pon=1, pons=2)
    admin_id, olt_id, _pon_ids, onu_ids, _serials = ids
    base = _floor_hour(datetime.now(UTC)) - timedelta(hours=5)
    other_id = None
    try:
        async with SessionLocal() as db:
            for onu_id, bps in zip(onu_ids, (1_000_000, 3_000_000), strict=True):
                for hour in range(4):
                    db.add(OnuTrafficHistory(
                        onu_id=onu_id, in_octets=1, out_octets=2,
                        in_bps=bps, out_bps=bps // 2,
                        sampled_at=base + timedelta(hours=hour)))
            other = User(username=f"r37pon{uuid.uuid4().hex[:6]}",
                         full_name="other", password_hash="x",
                         role="admin", is_active=True)
            db.add(other)
            await db.flush()
            other_id = other.id
            await db.commit()
        async with SessionLocal() as db:
            admin = await db.get(User, admin_id)
            result = await svc.pon_traffic_series(db, admin, olt_id, 1, 1, "1d")
            assert result.points
            # Hanya ONU PON 1 yang terhitung: laju dan penyebutnya.
            assert all(p.download_bps == 1_000_000 and p.onu_total == 1
                       and p.onu_measured == 1 for p in result.points)
            with pytest.raises(NotFoundError):
                await svc.pon_traffic_series(db, admin, olt_id, 1, 9, "1d")
            other = await db.get(User, other_id)
            with pytest.raises(NotFoundError):
                await svc.pon_traffic_series(db, other, olt_id, 1, 1, "1d")
    finally:
        await _cleanup(ids, extra_users=[other_id] if other_id else ())
