"""Putaran 69 area E (kinerja) + F (tes).

Dua perbaikan jalur panas:

1. Vonis cakupan anti-join `_rollup_ready` di-cache 10 seconds per
   (jenis, cakupan, bucket tepi rentang) on sesi Postgres nyata.
   Anti-join memprobe dua indeks per ONU cakupan; seri agregat
   armada membayar ribuan probe on tiap panggilan seri, dan
   halaman Graph Data menembak seri traffic + signal sekaligus.
   Penanda kotor tetap dibaca segar tiap panggilan dan
   recompute_rollup mengosongkan vonis tersimpan.

2. `attention_onus` memilih halaman perhatian sebagai subquery atas
   onus saja (peringkat + saringan + LIMIT), baru men-join nama OLT
   dan slot/port PON for baris teratas lewat PK. Bentuk lama
   men-join kedua tabel tampilan ke seluruh himpunan perhatian
   sebelum LIMIT berhenti; saat satu OLT mati himpunan itu sebesar
   armada padahal dashboard menampilkan 8 baris.
"""

import time
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, select, text
from sqlalchemy.dialects import postgresql

from app.core.db import SessionLocal, engine
from app.models.olt import Olt, PonPort
from app.models.onu import Onu, OnuStatus
from app.models.user import User
from app.repositories import onu_repo
from app.services import graph_data_service as svc


class _ReadyDb:
    """DB palsu _rollup_ready: probe (lo, hi, raw_min), penanda
    kotor opsional, dan daftar tak tercakup anti-join yang bisa
    diatur (putaran 117: anti-join mengembalikan id, not boolean).

    Bind Postgres semu supaya cache daftar berlaku; bind None
    menguji jalur tanpa cache.
    """

    def __init__(self, *, uncovered=False, markers=(), postgres=True):
        now = datetime.now(UTC)
        self.lo = now - timedelta(days=40)
        self.hi = now
        self.raw_min = self.lo
        self.uncovered = uncovered
        self.markers = list(markers)
        self.scalar_calls = 0
        self.execute_calls = 0
        self.coverage_calls = 0
        self.bind = (SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))
                     if postgres else None)

    async def execute(self, stmt, *args, **kwargs):
        self.execute_calls += 1
        lo, hi, raw_min = self.lo, self.hi, self.raw_min
        markers = self.markers
        uncovered = self.uncovered
        sql = str(stmt)
        is_settings = "settings" in sql
        if "EXISTS" in sql:
            self.coverage_calls += 1

        class _Scalars:
            def all(self_inner):
                return [101] if uncovered else []

            def __iter__(self_inner):
                return iter(self_inner.all())

        class _R:
            def one(self_inner):
                return (lo, hi, raw_min)

            def all(self_inner):
                return markers if is_settings else []

            def scalars(self_inner):
                return _Scalars()

        return _R()

    async def scalar(self, stmt, *args, **kwargs):
        self.scalar_calls += 1
        return self.uncovered


@pytest.fixture(autouse=True)
def _clear_caches():
    svc._rollup_probe_cache.clear()
    svc._coverage_cache.clear()
    yield
    svc._rollup_probe_cache.clear()
    svc._coverage_cache.clear()


def _range():
    now = datetime.now(UTC)
    return now - timedelta(hours=24), now


async def test_coverage_verdict_cached_across_calls():
    db = _ReadyDb(uncovered=False)
    start, end = _range()
    assert await svc._rollup_ready(db, "traffic", start, end) is True
    assert await svc._rollup_ready(db, "traffic", start, end) is True
    # Anti-join hanya jalan sekali; panggilan kedua memakai vonis
    # tersimpan (probe lo/hi juga ter-cache, penanda tetap segar).
    assert db.coverage_calls == 1


async def test_uncovered_verdict_cached_and_still_not_ready():
    db = _ReadyDb(uncovered=True)
    start, end = _range()
    assert await svc._rollup_ready(db, "traffic", start, end) is False
    assert await svc._rollup_ready(db, "traffic", start, end) is False
    assert db.coverage_calls == 1


async def test_coverage_cache_separates_kind_and_scope():
    db = _ReadyDb(uncovered=False)
    start, end = _range()
    assert await svc._rollup_ready(db, "traffic", start, end) is True
    assert await svc._rollup_ready(db, "signal", start, end) is True
    assert await svc._rollup_ready(db, "traffic", start, end,
                                   onu_ids=[1, 2]) is True
    assert await svc._rollup_ready(db, "traffic", start, end,
                                   onu_ids=[3]) is True
    # Empat kunci berbeda (jenis/cakupan): empat anti-join.
    assert db.coverage_calls == 4


async def test_coverage_cache_expires_after_ttl():
    db = _ReadyDb(uncovered=False)
    start, end = _range()
    assert await svc._rollup_ready(db, "traffic", start, end) is True
    # Mundurkan cap waktu entri melewati TTL: daftar dihitung ulang.
    key = next(iter(svc._coverage_cache))
    ts, gen, verdict = svc._coverage_cache[key]
    svc._coverage_cache[key] = (ts - svc._COVERAGE_CACHE_TTL_S - 1, gen, verdict)
    assert await svc._rollup_ready(db, "traffic", start, end) is True
    assert db.coverage_calls == 2


async def test_coverage_not_cached_on_non_postgres():
    db = _ReadyDb(uncovered=False, postgres=False)
    start, end = _range()
    assert await svc._rollup_ready(db, "traffic", start, end) is True
    assert await svc._rollup_ready(db, "traffic", start, end) is True
    assert db.coverage_calls == 2
    assert svc._coverage_cache == {}


async def test_dirty_marker_still_blocks_despite_cached_verdict():
    start, end = _range()
    marker = ("graph_rollup_dirty:test", {
        "start": start.isoformat(), "end": end.isoformat(),
        "kinds": ["traffic"], "onu_ids": None, "phase": "ready",
        "updated_at": datetime.now(UTC).isoformat()})
    db = _ReadyDb(uncovered=False)
    assert await svc._rollup_ready(db, "traffic", start, end) is True
    assert db.coverage_calls == 1
    # Penanda muncul sesudah vonis tersimpan: panggilan berikutnya
    # tetap tidak siap, tanpa menunggu TTL daftar habis.
    db.markers = [marker]
    assert await svc._rollup_ready(db, "traffic", start, end) is False
    assert db.coverage_calls == 1


async def test_recompute_rollup_clears_coverage_cache():
    svc._coverage_cache[("traffic", None, None, None, None)] = (time.monotonic(), svc._cache_generation, [])

    class _Db:
        async def execute(self, stmt, *args, **kwargs):
            return SimpleNamespace(rowcount=0)

    now = datetime.now(UTC)
    await svc.recompute_rollup(_Db(), now - timedelta(hours=1), now)
    assert svc._coverage_cache == {}


# --- attention_onus dua fase -------------------------------------------------


async def test_attention_statement_limits_before_display_joins():
    captured = {}

    class _Db:
        async def execute(self, stmt, *args, **kwargs):
            captured["stmt"] = stmt
            return []

    rows, total, _ = await onu_repo.attention_onus(
        _Db(), None, limit=8, by_kind={"los": 3})
    assert rows == [] and total == 3
    sql = str(captured["stmt"].compile(dialect=postgresql.dialect()))
    # LIMIT hidup di subquery halaman; join tampilan di luar.
    assert "LIMIT" in sql
    assert sql.index("LIMIT") < sql.index("JOIN olts")
    assert "JOIN pon_ports" in sql


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


async def test_attention_order_limit_and_rx_type_real_db():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    ids = None
    try:
        async with SessionLocal() as db:
            admin = User(username=f"r69_{tag}", full_name=tag,
                         password_hash="x", role="admin", is_active=True)
            db.add(admin)
            await db.flush()
            olt = Olt(name=f"r69_{tag}", host="192.0.2.69", vendor="zte",
                      model="C320", cli_username="x", cli_password_enc=b"x",
                      snmp_community_enc=b"x", owner_id=admin.id,
                      pon_port_count=16, cli_port=44000 + int(tag, 16) % 9000,
                      status="online", is_active=True)
            db.add(olt)
            await db.flush()
            pon = PonPort(olt_id=olt.id, slot=1, port=1)
            db.add(pon)
            await db.flush()
            specs = [
                ("LOS", "los", None),
                ("OFF", "offline", None),
                ("DGA", "dying_gasp", None),
                ("PWR", "power_off", None),
                ("CRT", "online", -29.5),
                ("WEK", "online", -27.5),
                ("FAI", "online", -26.0),
                ("GUD", "online", -20.0),
            ]
            onu_ids = []
            for idx, (suffix, status, rx) in enumerate(specs, start=1):
                onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=idx,
                          serial_number=f"R69{tag.upper()}{suffix}",
                          customer_name=f"Pelanggan {suffix}",
                          status=status, rx_power_dbm=rx)
                db.add(onu)
                await db.flush()
                onu_ids.append(onu.id)
            ids = (admin.id, olt.id, [pon.id], onu_ids)
            await db.commit()

        scope = select(Olt.id).where(Olt.id == ids[1])
        async with SessionLocal() as db:
            rows, total, by_kind = await onu_repo.attention_onus(db, scope)
            limited, limited_total, _ = await onu_repo.attention_onus(
                db, scope, limit=2)

        # Urutan peringkat: los, down, powerdown (dying_gasp dan
        # power_off seri peringkat, rx kosong seri -> id menaik),
        # critical, weak. Fair/good bukan perhatian.
        assert [r["kind"] for r in rows] == [
            "los", "down", "powerdown", "powerdown", "critical", "weak"]
        assert total == 6
        assert by_kind == {"los": 1, "down": 1, "powerdown": 2,
                           "critical": 1, "weak": 1}
        assert sum(by_kind.values()) == total
        # Regresi 2026-12-02: rx_power_dbm angka (float), bukan
        # string Decimal; status perhatian anggota enum sah.
        by_serial = {r["serial_number"]: r for r in rows}
        assert isinstance(by_serial[f"R69{tag.upper()}CRT"]["rx_power_dbm"], float)
        assert by_serial[f"R69{tag.upper()}CRT"]["rx_power_dbm"] == -29.5
        assert by_serial[f"R69{tag.upper()}LOS"]["rx_power_dbm"] is None
        assert set(onu_repo.ATTENTION_DOWN_STATUSES) <= set(OnuStatus.enums)
        # Limit memotong baris tampil, bukan totalnya.
        assert len(limited) == 2 and limited_total == 6
        assert [r["kind"] for r in limited] == ["los", "down"]
        # Nama OLT dan posisi PON tetap terbawa join tampilan.
        assert rows[0]["olt_name"] == f"r69_{tag}"
        assert (rows[0]["slot"], rows[0]["port"]) == (1, 1)
    finally:
        if ids is not None:
            admin_id, olt_id, pon_ids, onu_ids = ids
            async with SessionLocal() as db:
                await db.execute(delete(Onu).where(Onu.id.in_(onu_ids)))
                await db.execute(delete(PonPort).where(PonPort.id.in_(pon_ids)))
                await db.execute(delete(Olt).where(Olt.id == olt_id))
                await db.execute(delete(User).where(User.id == admin_id))
                await db.commit()
