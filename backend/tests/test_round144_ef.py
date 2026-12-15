"""Putaran 144 area E (kinerja) + F (tes).

E144-1: VACUUM onu_graph_rollup after refresh menulis baris.
Refresh menghapus+menulis ulang dua bucket terakhir tiap 15-minute time limit
sehingga halaman bucket terakhir kehilangan bit all-visible dan
seri Graph Data membayar heap fetch per baris sampai autovacuum
lewat (terukur produksi 2026-12-07: agregasi rollup traffic 1d
488 ms/107.996 heap fetch melawan 352 ms/0 after autovacuum).
Vacuum seketika after commit refresh menandai halaman itu;
kegagalannya is not menggagalkan refresh.

E144-2: anti-join cakupan rollup jalur cepat kandidat ekor.
Bentuk penuh memprobe dua EXISTS per ONU cakupan (231 ms dingin
armada 4.674 ONU, cache 10 seconds). Bila probe membuktikan rollup
lengkap sampai bucket terakhirnya, ONU tak tercakup only bisa
ber-sampel on tepi awal [start, ceil(start)) or ekor
[hi, end): kandidat DISTINCT dua jendela itu lalu anti-probe
rollup yang sama. Syarat probe gagal jatuh ke anti-join penuh;
seri PON tetap bentuk penuh.

E144-3: penalaan paralel lokal transaksi for count eksak
stats graph dan jobs (core.db.set_parallel_scan_tuning):
count gabungan stats 538 ms menjadi 269-295 ms, count jobs
tanpa filter 61,6 ms menjadi 26,0 ms (terukur produksi
2026-12-07). Jalur cache-hit stats tetap nol statement.

F144: pin cabang tipis putaran 141-143 yang belum teruji:
require_serial bytes dan batas persis 50 characters,
require_timeout batas persis MAX dan Decimal, sync_stamp_stale
pada tepat ambang 9-minute time limit, dan sapuan klaim AttemptsExhausted
for authorize configuring, replace, job level OLT tanpa ONU,
serta max_attempts 0 warisan.

Tes DB di berkas ini wajib dijalankan di server saat deploy
(Postgres tes lokal is not terjangkau -> skip jujur).
"""

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, select, text, update
from sqlalchemy.dialects import postgresql

from app.core.db import SessionLocal, engine, set_parallel_scan_tuning
from app.core.exceptions import ValidationAppError
from app.core.serial import require_serial
from app.core.signal import SEEN_STAMP_MAX_AGE, sync_stamp_stale
from app.drivers.transport.output import (
    MAX_COMMAND_TIMEOUT_S,
    DriverError,
    require_timeout,
)
from app.models.activity_log import ActivityLog
from app.models.job import Job
from app.models.olt import Olt, PonPort
from app.models.onu import (
    Onu,
    OnuGraphRollup,
    OnuSignalHistory,
    OnuTrafficHistory,
)
from app.models.user import User
from app.repositories import job_repo
from app.services import graph_data_service as svc
from app.services import job_service

BASE = datetime(2026, 12, 6, tzinfo=UTC)


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


def _compile(stmt):
    compiled = stmt.compile(dialect=postgresql.dialect())
    return str(compiled), compiled.params


class _Scalars:
    def __init__(self, values=()):
        self._values = list(values)

    def all(self):
        return list(self._values)


class _Result:
    def __init__(self, rows=None, one_value=None, scalars_values=()):
        self._rows = list(rows or [])
        self._one = one_value
        self._scalars = list(scalars_values)

    def all(self):
        return list(self._rows)

    def one(self):
        return self._one

    def scalars(self):
        return _Scalars(self._scalars)


# --- E144-1: VACUUM rollup sesudah refresh -----------------------------------


class _VacuumConn:
    def __init__(self, record):
        self._record = record

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    # AsyncConnection.execution_options adalah coroutine (SQLAlchemy
    # async): fake sinkron lama menyembunyikan bug rantai tanpa await
    # yang membuat VACUUM tidak pernah jalan di produksi (putaran 154).
    async def execution_options(self, **kwargs):
        self._record["options"] = kwargs
        return self

    async def execute(self, stmt):
        self._record.setdefault("sqls", []).append(str(stmt))
        self._record["sql"] = str(stmt)
        return None


class _VacuumDb:
    def __init__(self, fail=False):
        self.record = {}
        self._fail = fail

        def connect():
            if self._fail:
                raise ConnectionError("db putus")
            return _VacuumConn(self.record)

        self.bind = SimpleNamespace(
            dialect=SimpleNamespace(name="postgresql"), connect=connect)


@pytest.mark.asyncio
async def test_vacuum_rollup_autocommit_satu_statement():
    db = _VacuumDb()
    await svc._vacuum_rollup(db)
    # Tingkat kasar (putaran 183) divacuum pada koneksi autocommit
    # yang sama sesudah tingkat halus.
    assert db.record["sqls"] == [
        "VACUUM onu_graph_rollup", "VACUUM onu_graph_rollup_coarse"]
    assert db.record["options"] == {"isolation_level": "AUTOCOMMIT"}


@pytest.mark.asyncio
async def test_vacuum_rollup_sesi_non_postgres_dilewati():
    # Pin keadaan akhir (putaran 334 F): koneksi tidak pernah
    # dibuka, bukan sekadar tidak meledak.
    touched = []
    db = SimpleNamespace(bind=SimpleNamespace(
        dialect=SimpleNamespace(name="sqlite"),
        connect=lambda: touched.append(True)))
    assert await svc._vacuum_rollup(db) is None
    assert touched == []


@pytest.mark.asyncio
async def test_vacuum_rollup_gagal_tidak_menggagalkan_refresh(caplog):
    db = _VacuumDb(fail=True)
    with caplog.at_level("WARNING"):
        assert await svc._vacuum_rollup(db) is None
    # Kegagalan hanya dicatat: tidak ada statement terkirim dan
    # peringatannya menyebut VACUUM rollup (putaran 334 F).
    assert db.record == {}
    assert any("VACUUM rollup" in r.message for r in caplog.records)


class _RefreshDb:
    """DB palsu refresh: penanda kosong, probe segar satu statement."""

    bind = None

    def __init__(self):
        self.lo = BASE - timedelta(days=40)
        self.hi = BASE + timedelta(hours=23, minutes=30)

    async def execute(self, stmt, *args, **kwargs):
        sql, _params = _compile(stmt)
        if "settings" in sql.lower():
            return _Result(rows=[])
        # Delapan probe ujung refresh dalam satu statement:
        # (rollup_hi, raw_min, gap_min, coarse_hi) per jenis
        # (coarse_hi putaran 183).
        return _Result(one_value=(
            self.hi, self.lo, None, self.hi,
            self.hi, self.lo, None, self.hi))

    async def commit(self):
        return None

    async def rollback(self):
        return None

    async def get(self, *_args):
        return None


@pytest.mark.asyncio
async def test_refresh_menulis_baris_memvacuum(monkeypatch):
    calls = []

    async def fake_vacuum(db):
        calls.append(db)

    async def fake_recompute(db, start, end, onu_ids=None,
                             kinds=("traffic", "signal")):
        return 3

    async def fake_ensure(db):
        return False

    monkeypatch.setattr(svc, "_vacuum_rollup", fake_vacuum)
    monkeypatch.setattr(svc, "recompute_rollup", fake_recompute)
    monkeypatch.setattr(svc, "recompute_coarse_rollup", fake_recompute)
    monkeypatch.setattr(svc, "_ensure_rollup_granularity", fake_ensure)
    monkeypatch.setattr(svc, "_ensure_rollup_position", fake_ensure)
    db = _RefreshDb()
    out = await svc.refresh_rollup(db, now=BASE + timedelta(hours=24))
    assert sum(out.values()) > 0
    assert calls == [db]


@pytest.mark.asyncio
async def test_refresh_tanpa_tulisan_tidak_memvacuum(monkeypatch):
    calls = []

    async def fake_vacuum(db):
        calls.append(db)

    async def fake_recompute(db, start, end, onu_ids=None,
                             kinds=("traffic", "signal")):
        return 0

    async def fake_ensure(db):
        return False

    monkeypatch.setattr(svc, "_vacuum_rollup", fake_vacuum)
    monkeypatch.setattr(svc, "recompute_rollup", fake_recompute)
    monkeypatch.setattr(svc, "recompute_coarse_rollup", fake_recompute)
    monkeypatch.setattr(svc, "_ensure_rollup_granularity", fake_ensure)
    monkeypatch.setattr(svc, "_ensure_rollup_position", fake_ensure)
    out = await svc.refresh_rollup(
        _RefreshDb(), now=BASE + timedelta(hours=24))
    assert sum(out.values()) == 0
    assert calls == []


# --- E144-2: anti-join cakupan jalur cepat kandidat ekor ----------------------


class _TailDb:
    """DB palsu Postgres anti-join: probe, kandidat DISTINCT, dan
    anti-probe dibedakan dari bentuk SQL-nya."""

    bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

    def __init__(self, hi=None, candidates=(11, 12, 13), uncovered=(12,)):
        self.lo = BASE - timedelta(days=40)
        self.hi = hi or BASE + timedelta(hours=23, minutes=30)
        self.raw_min = self.lo
        self.candidates = list(candidates)
        self.uncovered = list(uncovered)
        self.statements: list[str] = []
        self.params: list[dict] = []

    async def execute(self, stmt, *args, **kwargs):
        sql, params = _compile(stmt)
        lower = sql.lower()
        self.statements.append(sql)
        self.params.append(params)
        if "min(" in lower and "max(" in lower:
            return _Result(one_value=(self.lo, self.hi, self.raw_min))
        if "distinct" in lower and "exists" in lower:
            # Statement gabungan jalur ekor: semi-join kandidat
            # DISTINCT + anti-probe rollup satu statement.
            return _Result(scalars_values=self.uncovered)
        if "exists" in lower:
            return _Result(scalars_values=self.uncovered)
        return _Result(rows=[])


@pytest.mark.asyncio
async def test_uncovered_jalur_ekor_kandidat_distinct_lalu_antiprobe():
    svc._coverage_cache.clear()
    svc._rollup_probe_cache.clear()
    db = _TailDb()
    start = BASE + timedelta(minutes=10)
    end = BASE + timedelta(hours=24)
    assert await svc._uncovered_onu_ids(
        db, "traffic", start, end, [11, 12, 13, 14]) == [12]
    assert len(db.statements) == 2  # probe + statement gabungan
    sql = db.statements[1].lower()
    assert "distinct" in sql
    assert "onu_traffic_history" in sql
    assert "onu_graph_rollup" in sql
    # Hanya anti-probe rollup yang ber-EXISTS; probe mentah
    # berkorelasi per ONU (bentuk penuh) tidak ada.
    assert sql.count("exists") == 1
    assert "onu_traffic_history.onu_id = onus.id" not in sql
    params = db.params[1]
    # Satu jendela ekor [hi, end) untuk kandidat (putaran 150:
    # jendela tepi awal [start, ceil(start)) tidak lagi dibaca,
    # ONU ber-sampel hanya di sana tidak menyumbang baris
    # rollup/hibrida). ceil(start) tetap batas anti-probe
    # rollup; start mentah tidak menjadi batas apa pun.
    assert start not in params.values()
    assert BASE + timedelta(minutes=30) in params.values()
    assert db.hi in params.values()
    assert end in params.values()


@pytest.mark.asyncio
async def test_uncovered_probe_basi_jatuh_antijoin_penuh():
    svc._coverage_cache.clear()
    svc._rollup_probe_cache.clear()
    # hi jauh dari akhir rentang: kelengkapan not proven.
    db = _TailDb(hi=BASE + timedelta(hours=2))
    assert await svc._uncovered_onu_ids(
        db, "traffic", BASE, BASE + timedelta(hours=24), [12]) == [12]
    assert len(db.statements) == 2  # probe + anti-join penuh
    full_sql = db.statements[1].lower()
    # Anti-join penuh: dua EXISTS (mentah + rollup) satu statement.
    assert full_sql.count("exists") == 2
    assert "distinct" not in full_sql


@pytest.mark.asyncio
async def test_uncovered_pon_tetap_antijoin_penuh():
    svc._coverage_cache.clear()
    svc._rollup_probe_cache.clear()
    db = _TailDb()
    await svc._uncovered_onu_ids(
        db, "traffic", BASE, BASE + timedelta(hours=24), [12],
        pon=(1, 2, [12]))
    # Tanpa probe ekor: satu statement anti-join berpredikat posisi.
    assert len(db.statements) == 1
    sql = db.statements[0].lower()
    assert "onu_traffic_history.slot" in sql
    assert "onu_graph_rollup.slot" in sql


@pytest.mark.asyncio
async def test_db_uncovered_ekor_setara_penuh_pada_keadaan_produksi():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    svc._coverage_cache.clear()
    svc._rollup_probe_cache.clear()
    try:
        async with SessionLocal() as db:
            admin = User(username=f"r144_{tag}", full_name=tag,
                         password_hash="x", role="admin", is_active=True)
            db.add(admin)
            await db.flush()
            olt = Olt(name=f"r144_{tag}", host="192.0.2.144",
                      vendor="zte", model="C320", cli_username="x",
                      cli_password_enc=b"x", snmp_community_enc=b"x",
                      owner_id=admin.id, pon_port_count=16,
                      is_active=True,
                      cli_port=31000 + int(tag, 16) % 20000)
            db.add(olt)
            await db.flush()
            pon = PonPort(olt_id=olt.id, slot=1, port=1)
            db.add(pon)
            await db.flush()
            onus = {}
            for idx, key in enumerate(
                    ("covered", "tail", "edge", "straggler"), start=1):
                onu = Onu(olt_id=olt.id, pon_port_id=pon.id,
                          onu_index=idx,
                          serial_number=f"R144{tag}{idx}",
                          status="online")
                db.add(onu)
                onus[key] = onu
            await db.flush()
            ids = {k: o.id for k, o in onus.items()}
            # Basis jauh di masa depan per tag: probe rollup
            # bersifat global, jadi hi basis ini harus menjadi
            # maksimum global supaya jendela ekor tes tidak
            # digeser sisa rollup tes lain.
            base = datetime(2027, 3, 1, tzinfo=UTC) + timedelta(
                days=int(tag[:2], 16))
            # covered/tail bersampel tiap 30 menit selama 4 jam;
            # edge hanya satu sampel pada tepi awal rentang tak
            # selaras (base+12m, bucket rollup-nya base).
            for key in ("covered", "tail"):
                for step in range(8):
                    db.add(OnuSignalHistory(
                        onu_id=ids[key], status="online",
                        rx_power_dbm=-20.0, olt_rx_power_dbm=-30.0,
                        sampled_at=base + timedelta(minutes=30 * step),
                        source="optical"))
            db.add(OnuSignalHistory(
                onu_id=ids["edge"], status="online",
                rx_power_dbm=-20.0, olt_rx_power_dbm=-30.0,
                sampled_at=base + timedelta(minutes=12),
                source="optical"))
            await db.commit()
            admin_id, olt_id = admin.id, olt.id
            pon_id = pon.id
        end = base + timedelta(hours=4)
        async with SessionLocal() as db:
            # Refresh produksi: rollup semua ONU sampai hi
            # (bucket base+3:30).
            await svc.recompute_rollup(db, base, end, kinds=("signal",))
            await db.commit()
            # Sesudah refresh: straggler baru bersampel pada ekor
            # [hi, end) tanpa rollup; tail bersampel lagi pada
            # bucket hi yang rollup-nya sudah ada (tetap tercakup).
            db.add(OnuSignalHistory(
                onu_id=ids["straggler"], status="online",
                rx_power_dbm=-21.0, olt_rx_power_dbm=-30.0,
                sampled_at=base + timedelta(hours=3, minutes=45),
                source="optical"))
            db.add(OnuSignalHistory(
                onu_id=ids["tail"], status="online",
                rx_power_dbm=-21.0, olt_rx_power_dbm=-30.0,
                sampled_at=base + timedelta(hours=3, minutes=50),
                source="optical"))
            await db.commit()
        start = base + timedelta(minutes=10)
        scope = sorted(ids.values())
        expected = sorted([ids["edge"], ids["straggler"]])
        async with SessionLocal() as db:
            full = await svc._uncovered_onu_ids_full(
                db, "signal", start, end, scope, None, True,
                tuple(scope))
            tail = await svc._uncovered_onu_ids_tail(
                db, "signal", start, end, tuple(scope))
            assert full == expected
            # Putaran 150: edge ber-sampel hanya pada tepi awal
            # [start, ceil(start)) tidak ikut daftar ekor; ia
            # tidak menyumbang baris hibrida/rollup (keduanya
            # mulai dari ceil(start)), jadi baris seri hibrida
            # dari kedua daftar sama persis.
            assert tail == [ids["straggler"]]
            rows_full = await svc._series_rows_hybrid(
                db, "signal", start, end, scope, 30, full)
            rows_tail = await svc._series_rows_hybrid(
                db, "signal", start, end, scope, 30, tail)
            assert rows_tail == rows_full
            assert rows_tail  # straggler menyumbang titik ekor
            # Rollup basi (bucket >= base+3:00 hilang, refresh
            # tertinggal): syarat hi probe gagal, jalur ekor
            # menjawab None dan anti-join penuh tetap menjawab
            # himpunan yang sama.
            await db.execute(delete(OnuGraphRollup).where(
                OnuGraphRollup.onu_id.in_(scope),
                OnuGraphRollup.kind == "signal",
                OnuGraphRollup.hour_start
                >= base + timedelta(hours=3)))
            await db.commit()
            svc._rollup_probe_cache.clear()
            assert await svc._uncovered_onu_ids_tail(
                db, "signal", start, end, tuple(scope)) is None
            assert await svc._uncovered_onu_ids_full(
                db, "signal", start, end, scope, None, True,
                tuple(scope)) == expected
    finally:
        async with SessionLocal() as db:
            onu_ids = list(ids.values())
            await db.execute(delete(OnuGraphRollup).where(
                OnuGraphRollup.onu_id.in_(onu_ids)))
            await db.execute(delete(OnuSignalHistory).where(
                OnuSignalHistory.onu_id.in_(onu_ids)))
            await db.execute(delete(OnuTrafficHistory).where(
                OnuTrafficHistory.onu_id.in_(onu_ids)))
            await db.execute(delete(Onu).where(Onu.id.in_(onu_ids)))
            await db.execute(delete(PonPort).where(
                PonPort.id == pon_id))
            await db.execute(delete(Olt).where(Olt.id == olt_id))
            await db.execute(delete(User).where(User.id == admin_id))
            await db.commit()


# --- E144-3: penalaan paralel count ------------------------------------------


class _TuningDb:
    bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

    def __init__(self):
        self.statements: list[str] = []

    async def execute(self, stmt, *args, **kwargs):
        sql, _params = _compile(stmt)
        self.statements.append(sql)
        if "count(*)" in sql.lower():
            return _Result(one_value=(41, 41))
        return _Result(one_value=(BASE, BASE, BASE, BASE))


@pytest.mark.asyncio
async def test_penalaan_paralel_satu_statement_tiga_set_config():
    db = _TuningDb()
    await set_parallel_scan_tuning(db)
    assert len(db.statements) == 1
    sql = db.statements[0].lower()
    assert sql.count("set_config") == 3
    assert "max_parallel_workers_per_gather" in sql
    assert "parallel_setup_cost" in sql
    assert "parallel_tuple_cost" in sql


@pytest.mark.asyncio
async def test_penalaan_paralel_non_postgres_dilewati():
    class _Fake:
        bind = None

        async def execute(self, stmt, *args, **kwargs):
            raise AssertionError("tidak boleh menembak statement")

    await set_parallel_scan_tuning(_Fake())


@pytest.mark.asyncio
async def test_stats_count_dingin_menala_cache_hit_tidak():
    svc._invalidate_stats_counts()
    db = _TuningDb()
    counts = await svc._stats_counts(db, None)
    assert counts == {"traffic": 41, "signal": 41}
    assert len(db.statements) == 2
    assert "set_config" in db.statements[0].lower()
    assert "count(*)" in db.statements[1].lower()
    # Panggilan kedua dalam TTL: nol statement, penalaan ikut nol.
    counts = await svc._stats_counts(db, None)
    assert counts == {"traffic": 41, "signal": 41}
    assert len(db.statements) == 2
    svc._invalidate_stats_counts()


@pytest.mark.asyncio
async def test_count_jobs_menala_sebelum_count(monkeypatch):
    # Total daftar job kini hanya dari CTE total
    # list_jobs_with_total (putaran 328 F328-4): penalaan
    # paralel berjalan sebelum statement CTE dieksekusi dan
    # total terbaca dari baris pembawa total.
    calls = []

    async def fake_tuning(db):
        calls.append("tuning")

    monkeypatch.setattr(
        "app.core.db.set_parallel_scan_tuning", fake_tuning)

    class _Db:
        async def execute(self, stmt):
            calls.append("cte")
            return [(object(), 7)]

    _rows, total = await job_service.list_jobs_with_total(_Db(), None)
    assert total == 7
    assert calls == ["tuning", "cte"]


@pytest.mark.asyncio
async def test_list_jobs_with_total_menala_sebelum_cte(monkeypatch):
    calls = []

    async def fake_tuning(db):
        calls.append("tuning")

    monkeypatch.setattr(
        "app.core.db.set_parallel_scan_tuning", fake_tuning)

    class _Db:
        async def execute(self, stmt):
            calls.append("cte")
            return []

    jobs, total = await job_service.list_jobs_with_total(_Db(), None)
    assert (jobs, total) == ([], 0)
    assert calls == ["tuning", "cte"]


# --- F144: pin cabang tipis putaran 141-143 -----------------------------------


@pytest.mark.parametrize("bad", [b"ZTEG12345678", bytearray(b"ZTEG1")])
def test_require_serial_bytes_422(bad):
    with pytest.raises(ValidationAppError):
        require_serial(bad)


def test_require_serial_batas_persis_50_sah():
    assert require_serial("Z" * 50) == "Z" * 50
    # Spasi tepi tidak ikut dihitung sesudah strip kanonis, tetapi
    # batas 50 menilai teks mentah sebelum strip.
    assert require_serial(" " + "Z" * 49) == "Z" * 49
    with pytest.raises(ValidationAppError):
        require_serial(" " + "Z" * 50)


def test_require_timeout_batas_persis_max_dan_decimal():
    assert require_timeout(MAX_COMMAND_TIMEOUT_S) == MAX_COMMAND_TIMEOUT_S
    with pytest.raises(DriverError):
        require_timeout(MAX_COMMAND_TIMEOUT_S + 0.5)
    with pytest.raises(DriverError):
        require_timeout(Decimal("30"))
    with pytest.raises(DriverError):
        require_timeout(-0.0)


def test_sync_stamp_stale_tepat_ambang_tidak_stale():
    now = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
    # Tepat max_age: stamp == now - max_age bukan "<", jadi cap
    # belum ditulis ulang; satu mikrodetik lebih tua stale.
    assert sync_stamp_stale(
        now - SEEN_STAMP_MAX_AGE, now, SEEN_STAMP_MAX_AGE) is False
    assert sync_stamp_stale(
        now - SEEN_STAMP_MAX_AGE - timedelta(microseconds=1),
        now, SEEN_STAMP_MAX_AGE) is True


@pytest.mark.asyncio
async def test_db_klaim_sapuan_authorize_replace_dan_level_olt():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    now = datetime.now(UTC)
    user_id = olt_id = pon_id = None
    onu_ids: list[int] = []
    job_ids: list[int] = []
    deferred: list[tuple[int, datetime]] = []
    try:
        async with SessionLocal() as db:
            user = User(username=f"r144_{tag}", full_name=tag,
                        password_hash="x", role="admin")
            db.add(user)
            await db.flush()
            user_id = user.id
            olt = Olt(
                name=f"r144{tag}", host="192.0.2.144", vendor="zte",
                model="C320", cli_username="x", cli_password_enc=b"x",
                snmp_community_enc=b"x", owner_id=user_id,
                pon_port_count=16,
                cli_port=21000 + (int(tag[:4], 16) % 20000),
                snmp_port=None, is_active=True)
            db.add(olt)
            await db.flush()
            olt_id = olt.id
            pon = PonPort(olt_id=olt.id, slot=1, port=1)
            db.add(pon)
            await db.flush()
            pon_id = pon.id
            configuring = Onu(
                olt_id=olt.id, pon_port_id=pon.id, onu_index=3,
                serial_number=f"HWTC{tag.upper()}A",
                config_state="configuring")
            replaced = Onu(
                olt_id=olt.id, pon_port_id=pon.id, onu_index=4,
                serial_number=f"HWTC{tag.upper()}B",
                config_state="success",
                last_sync_at=now - timedelta(hours=1))
            db.add_all([configuring, replaced])
            await db.flush()
            onu_ids = [configuring.id, replaced.id]
            cfg_id, rep_id = configuring.id, replaced.id

            def make_job(job_type, attempts, max_attempts, onu_id=None):
                return Job(
                    job_type=job_type, status="pending", olt_id=olt.id,
                    onu_id=onu_id, payload={}, attempts=attempts,
                    max_attempts=max_attempts,
                    run_after=now - timedelta(minutes=1))

            jobs = [
                # Authorize beranggaran habis: baris configuring
                # wajib tertutup failed oleh sapuan klaim.
                make_job("authorize_onu", 3, 3, cfg_id),
                # Replace beranggaran habis: failed + last_sync kosong.
                make_job("replace_onu", 5, 3, rep_id),
                # Job level OLT tanpa ONU: tertutup tanpa efek ONU.
                make_job("sync_olt_metrics", 2, 2, None),
                # max_attempts 0 warisan: attempts 0 sudah >= 0.
                make_job("sync_unconfigured", 0, 0, None),
                # Job sehat yang benar-benar diklaim.
                make_job("resync_onu", 0, 3, rep_id),
            ]
            db.add_all(jobs)
            await db.commit()
            job_ids = [j.id for j in jobs]
            auth_id, repl_id, oltjob_id, zero_id, healthy_id = job_ids

        async with SessionLocal() as db:
            rows = (await db.execute(
                select(Job.id, Job.run_after).where(
                    Job.status == "pending",
                    Job.run_after <= now,
                    Job.id.notin_(job_ids)))).all()
            deferred = [(r.id, r.run_after) for r in rows]
            if deferred:
                await db.execute(
                    update(Job)
                    .where(Job.id.in_([d[0] for d in deferred]))
                    .values(run_after=now + timedelta(days=1)))
                await db.commit()

        async with SessionLocal() as db:
            claimed = await job_repo.claim_next(db, "r144-test")
            await db.commit()
            assert claimed is not None
            assert claimed.id == healthy_id

        async with SessionLocal() as db:
            rows = {j.id: j for j in (await db.execute(
                select(Job).where(Job.id.in_(
                    [auth_id, repl_id, oltjob_id, zero_id])))).scalars()}
            for job in rows.values():
                assert job.status == "failed"
                assert job.error_code == "AttemptsExhausted"
                assert job.finished_at is not None
            cfg = await db.get(Onu, cfg_id)
            assert cfg.config_state == "failed"
            rep = await db.get(Onu, rep_id)
            assert rep.config_state == "failed"
            assert rep.last_sync_at is None
    finally:
        async with SessionLocal() as db:
            for jid, run_after in deferred:
                await db.execute(
                    update(Job).where(Job.id == jid)
                    .values(run_after=run_after))
            if job_ids:
                await db.execute(
                    delete(ActivityLog).where(
                        ActivityLog.job_id.in_(job_ids)))
                await db.execute(
                    delete(Job).where(Job.id.in_(job_ids)))
            if onu_ids:
                await db.execute(
                    delete(Onu).where(Onu.id.in_(onu_ids)))
            if pon_id:
                await db.execute(delete(PonPort).where(
                    PonPort.id == pon_id))
            if olt_id:
                await db.execute(delete(Olt).where(Olt.id == olt_id))
            if user_id:
                await db.execute(delete(User).where(User.id == user_id))
            await db.commit()
