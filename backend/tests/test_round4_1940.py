"""Putaran 1940 (area e kinerja, f tes): stream SSE dua fase, filter
rx_warn lewat join PK, dan pemangkasan kolom daftar ONU.

Bukti masalah yang diperbaiki:
- Stream SSE contains baris Job is full (payload/result JSONB) for semua
  job yang berubah dalam jendela overlap 15-minute time limit on tiap tick 1 seconds
  per klien, lalu membuangnya lewat dedupe. Kini fase 1 only membaca
  (id, updated_at) index-only dan fase 2 mengambil baris penuh hanya
  for kunci yang belum terkirim.
- Filter state=rx_warn membaca ambang per OLT lewat subquery skalar
  berkorelasi (SubPlan per baris ONU, di daftar dan di hitungan total).
  Kini join PK ke alias Olt dengan semantik ambang yang sama.
- Daftar Configured dan ekspor CSV menarik seluruh entitas Onu per
  baris (termasuk bytes kredensial terenkripsi dan JSONB port_configs)
  padahal baris daftar only membaca sebagian kolom. Kini load_only
  membatasi kolom entitas on jalur daftar; jalur detail tetap penuh.
"""

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, func, select, text
from sqlalchemy.dialects import postgresql

from app.core.db import SessionLocal, engine
from app.models.job import Job
from app.models.olt import Olt, PonPort
from app.models.onu import Onu
from app.models.user import User
from app.repositories import onu_repo
from app.schemas.onu import OnuRow
from app.services import graph_data_service, job_service, onu_service


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


def _sql(stmt) -> str:
    return str(stmt.compile(dialect=postgresql.dialect(),
                             compile_kwargs={"literal_binds": True}))


# --- SSE dua fase -------------------------------------------------------------

def _job(job_id: int, updated_at: datetime) -> Job:
    return Job(id=job_id, job_type="sync_olt_metrics", status="success",
               priority=0, payload={}, result={"ok": True}, olt_id=1,
               onu_id=None, created_by=None, attempts=1, max_attempts=3,
               created_at=updated_at, started_at=updated_at,
               finished_at=updated_at, duration_ms=5, error_message=None,
               error_code=None, updated_at=updated_at)


async def test_stream_fetches_full_rows_only_for_unseen_keys(monkeypatch):
    base = datetime.now(UTC)
    keys = [(1, base), (2, base + timedelta(seconds=1))]
    fetch_calls: list[list[int]] = []
    tick = {"n": 0}

    async def fake_keys(since, scope):
        tick["n"] += 1
        # Tick kedua mengembalikan kunci yang sama (jendela overlap):
        # tidak boleh ada pengambilan baris penuh lagi.
        return list(keys)

    async def fake_fetch(ids, scope):
        fetch_calls.append(list(ids))
        return [_job(i, t) for i, t in keys if i in ids]

    monkeypatch.setattr(job_service, "_changed_keys", fake_keys)
    monkeypatch.setattr(job_service, "_fetch_jobs", fake_fetch)
    monkeypatch.setattr(job_service, "STREAM_INTERVAL_S", 0.01)
    job_service._shutdown_requested.clear()
    stream = job_service.stream_job_events(scope=None)
    try:
        frames = [await stream.__anext__() for _ in range(3)]
    finally:
        await stream.aclose()
    assert frames[0].startswith("event: job")
    assert '"id":1' in frames[0]
    assert '"id":2' in frames[1]
    assert frames[2].startswith(":")  # tick tanpa perubahan: ping
    assert fetch_calls == [[1, 2]]


async def test_fetch_jobs_chunks_and_orders(monkeypatch):
    base = datetime(2026, 12, 3, tzinfo=UTC)
    total = job_service._STREAM_BATCH + 3
    jobs = {i: _job(i, base + timedelta(seconds=total - i)) for i in range(total)}
    seen_chunks: list[int] = []

    class _Result:
        def __init__(self, rows):
            self._rows = rows

        def scalars(self):
            return self

        def all(self):
            return self._rows

    class _Db:
        async def execute(self, stmt):
            # Ambil id dari klausa IN yang terkompilasi literal.
            import re

            sql = _sql(stmt)
            segment = sql.split("IN (", 1)[-1].split(")", 1)[0]
            ids = [int(n) for n in re.findall(r"\d+", segment)]
            seen_chunks.append(len(ids))
            return _Result([jobs[i] for i in ids])

    class _Session:
        async def __aenter__(self):
            return _Db()

        async def __aexit__(self, *args):
            return False

    monkeypatch.setattr(job_service, "SessionLocal", lambda: _Session())
    out = await job_service._fetch_jobs(list(range(total)), None)
    assert len(seen_chunks) == 2
    assert [j.updated_at for j in out] == sorted(j.updated_at for j in out)
    assert len(out) == total


# --- rx_warn lewat join -------------------------------------------------------

def _rx_warn_sql(count: bool) -> str:
    base = (select(func.count(Onu.id)).where(Onu.deleted_at.is_(None))
            if count else onu_repo._onu_rows(list_only=True))
    stmt = onu_repo._apply_filters(
        base, q=None, olt_id=None, pon_port_id=None, state="rx_warn",
        download_speed_profile_id=None, upload_speed_profile_id=None)
    return _sql(stmt)


def test_rx_warn_uses_pk_join_not_correlated_subquery():
    for count in (True, False):
        sql = _rx_warn_sql(count)
        # Satu SELECT saja: tidak ada subquery skalar (SELECT ... settings)
        # yang dieksekusi per baris.
        assert sql.count("SELECT") == 1, sql
        assert "JOIN olts" in sql
        assert "signal_warn_dbm" in sql


async def test_rx_warn_broken_settings_fall_back_to_default():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    admin_id = olt_id = None
    try:
        async with SessionLocal() as db:
            admin = User(username=f"p1940_{tag}", full_name=tag,
                         password_hash="x", role="admin")
            db.add(admin)
            await db.flush()
            olt = Olt(name=f"p1940_{tag}", host="192.0.2.70", vendor="zte",
                      model="C320", cli_username="x", cli_password_enc=b"x",
                      snmp_community_enc=b"x", owner_id=admin.id,
                      pon_port_count=16,
                      cli_port=31000 + int(tag, 16) % 10000,
                      settings={"signal_warn_dbm": "abc"})
            db.add(olt)
            await db.flush()
            pon = PonPort(olt_id=olt.id, slot=1, port=1)
            db.add(pon)
            await db.flush()
            # Default ambang -30: Rx -26 tidak masuk, Rx -31 masuk.
            db.add(Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                       serial_number=f"P1940{tag}A", status="online",
                       config_state="success", rx_power_dbm=-26.0))
            db.add(Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=2,
                       serial_number=f"P1940{tag}B", status="online",
                       config_state="success", rx_power_dbm=-31.0))
            await db.commit()
            admin_id, olt_id = admin.id, olt.id
        async with SessionLocal() as db:
            admin = await db.get(User, admin_id)
            items, total = await onu_service.search_onus(
                db, admin, q=None, state="rx_warn", sort="serial",
                page=1, size=50)
        serials = {o.serial_number for o in items}
        assert f"P1940{tag}B" in serials
        assert f"P1940{tag}A" not in serials
        assert total == len(items)
        # Regresi 2026-12-02: rx_power_dbm respons angka, bukan string.
        assert isinstance(items[0].rx_power_dbm, float)
    finally:
        async with SessionLocal() as db:
            if olt_id is not None:
                await db.execute(delete(Onu).where(Onu.olt_id == olt_id))
                await db.execute(delete(PonPort).where(PonPort.olt_id == olt_id))
                await db.execute(delete(Olt).where(Olt.id == olt_id))
            if admin_id is not None:
                await db.execute(delete(User).where(User.id == admin_id))
            await db.commit()


# --- pemangkasan kolom daftar ---------------------------------------------------

def test_list_rows_prune_heavy_onu_columns():
    sql = _sql(onu_repo._onu_rows(list_only=True))
    for heavy in ("auth_password_enc", "pppoe_password_enc",
                  "port_configs", "service_vlan_ids"):
        assert heavy not in sql
    for needed in ("serial_number", "customer_name", "description",
                   "rx_power_dbm", "last_down_reason"):
        assert needed in sql
    # Jalur detail tetap memuat entitas penuh.
    full = _sql(onu_repo._onu_rows())
    assert "auth_password_enc" in full
    assert "port_configs" in full


def test_row_with_list_fields_needs_no_detail_columns():
    # Entitas terpangkas tidak punya atribut detail (ip_address dll):
    # _row jalur daftar tidak boleh menyentuhnya.
    onu = SimpleNamespace(
        id=7, serial_number="P1940X", name="Name", customer_name="Customer",
        customer_id="C-7", olt_id=3, onu_index=9, onu_type="ALL-ONT",
        status="online", config_state="success", admin_state="enabled",
        rx_power_dbm=-21.5, olt_rx_power_dbm=-22.0, last_seen_at=None,
        last_down_at=None, last_down_reason=None,
        description="zone_Selogiri_odb_WNG-01B0102_authd_20260101")
    row = onu_service._row(onu, "OLT-A", 1, 2, None,
                           fields=OnuRow.model_fields)
    item = OnuRow(**row)
    assert item.serial_number == "P1940X"
    # Fallback description tetap jalan dari kolom description yang dimuat.
    assert item.splitter_name == "WNG-01B0102"
    assert item.zone_name == "Selogiri"
    assert isinstance(item.rx_power_dbm, float)


async def test_search_pagination_beyond_end_keeps_total():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    admin_id = olt_id = None
    try:
        async with SessionLocal() as db:
            admin = User(username=f"p1940p_{tag}", full_name=tag,
                         password_hash="x", role="admin")
            db.add(admin)
            await db.flush()
            olt = Olt(name=f"p1940p_{tag}", host="192.0.2.71", vendor="zte",
                      model="C320", cli_username="x", cli_password_enc=b"x",
                      snmp_community_enc=b"x", owner_id=admin.id,
                      pon_port_count=16,
                      cli_port=32000 + int(tag, 16) % 10000)
            db.add(olt)
            await db.flush()
            pon = PonPort(olt_id=olt.id, slot=1, port=1)
            db.add(pon)
            await db.flush()
            for i in range(3):
                db.add(Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=i + 1,
                           serial_number=f"P1940P{tag}{i}", status="online",
                           config_state="success", rx_power_dbm=-20.0 - i))
            await db.commit()
            admin_id, olt_id = admin.id, olt.id
        async with SessionLocal() as db:
            admin = await db.get(User, admin_id)
            page2, total = await onu_service.search_onus(
                db, admin, q=f"P1940P{tag}", sort="serial", page=2, size=2)
            beyond, total_beyond = await onu_service.search_onus(
                db, admin, q=f"P1940P{tag}", sort="serial", page=9, size=2)
        assert total == 3 and len(page2) == 1
        # Halaman melewati akhir: kosong, tetapi total tetap jujur.
        assert beyond == [] and total_beyond == 3
    finally:
        async with SessionLocal() as db:
            if olt_id is not None:
                await db.execute(delete(Onu).where(Onu.olt_id == olt_id))
                await db.execute(delete(PonPort).where(PonPort.olt_id == olt_id))
                await db.execute(delete(Olt).where(Olt.id == olt_id))
            if admin_id is not None:
                await db.execute(delete(User).where(User.id == admin_id))
            await db.commit()

# --- hitungan Graph Data index-only --------------------------------------------

async def test_graph_stats_counts_star_not_id():
    # Bentuk query stats putaran 33: hitungan count(*) terpisah dari
    # ujung min/max (ORDER BY sampled_at LIMIT 1) supaya ujung indeks
    # tidak ikut memindai seluruh tabel bersama count. Kontrak yang
    # dijaga tes ini tetap: count(*) bukan count(id), satu hitungan
    # per kind, dan ujung tertua/terbaru terbaca jujur.
    captured: list[str] = []
    edge = datetime(2026, 12, 1, tzinfo=UTC)

    class _Db:
        async def execute(self, stmt):
            # Putaran 63: ujung kedua jenis satu pernyataan
            # execute().one() berisi empat subquery ORDER BY
            # sampled_at LIMIT 1. Putaran 57: ukuran dua tabel juga
            # satu pernyataan.
            sql = _sql(stmt)
            captured.append(sql)
            from types import SimpleNamespace
            if "pg_total_relation_size" in sql:
                # Ukuran menumpang statement ujung (putaran 565).
                return SimpleNamespace(
                    one=lambda: (edge, edge, edge, edge, 123, 123))
            if "count(*)" in sql:
                # Kedua hitungan satu pernyataan (putaran 114):
                # satu baris (traffic, signal).
                return SimpleNamespace(one=lambda: (7, 7))
            return SimpleNamespace(one=lambda: (edge, edge, edge, edge))

    user = User(id=1, username="root1940", full_name="root",
                password_hash="x", role="superadmin")
    out = await graph_data_service.stats(_Db(), user)
    assert [s.kind for s in out] == ["traffic", "signal"]
    counts = [s for s in captured if "count(*)" in s]
    assert len(counts) == 1
    assert counts[0].count("count(*)") == 2  # satu hitungan per kind
    for sql in counts:
        assert ".id)" not in sql.split("count")[1].split(",")[0]
    edges = [s for s in captured if "ORDER BY" in s and "LIMIT" in s]
    assert len(edges) == 1  # ujung kedua kind satu pernyataan (putaran 63)
    assert edges[0].count("ORDER BY") == 4  # tertua + terbaru x dua kind
    assert all(s.rows == 7 and s.oldest_at == edge and s.newest_at == edge
               for s in out)
