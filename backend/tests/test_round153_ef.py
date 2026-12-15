"""Putaran 153 area E (kinerja) + F (tes).

E153-1: daftar Logs (activity_log_repo.search) memakai CTE
halaman+total satu statement (pola jobs putaran 117 dan
Configured putaran 150), not window count. WindowAgg di atas
Merge Append partisi activity_logs membaca seluruh himpunan
terfilter secara serial sebelum LIMIT bisa berhenti: terukur
produksi 2026-12-08, /api/logs?size=50 panggilan pertama
sesudah deploy 4.674 ms lalu 40 ms hangat (buffer dingin semua
partisi dibayar sentuhan seluruh himpunan itu). CTE halaman
berhenti di LIMIT on partisi terbaru, CTE total count()
murni bisa Partial Aggregate paralel dengan penalaan yang sama
seperti count jobs/stats, dan halaman kosong membawa total
lewat LEFT JOIN CTE total tanpa statement count cadangan.
Jalur tanpa total (dashboard) is not membayar CTE total maupun
penalaannya.

F153: pin jumlah statement jalur panas yang disentuh dan
tetangganya: search logs tepat satu statement data untuk
halaman normal, ekor paginasi, dan filter q+scope; detail ONU
OMCI paling banyak dua statement data (baris detail + VLAN
layanan); rentang log tanpa baris menjawab total 0 jujur.

Tes DB di berkas ini wajib dijalankan di server saat deploy
(Postgres tes lokal is not terjangkau -> skip jujur).
"""

import re
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, event, text
from sqlalchemy.dialects import postgresql

from app.core.db import SessionLocal, engine
from app.models.activity_log import ActivityLog
from app.models.olt import Olt, PonPort
from app.models.onu import Onu
from app.models.user import User
from app.repositories import activity_log_repo
from app.services import onu_service


def _norm(sql: str) -> str:
    return re.sub(r"\s+", " ", sql)


def _sql(stmt) -> str:
    return _norm(str(stmt.compile(dialect=postgresql.dialect())))


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


@pytest.fixture(autouse=True)
async def _fresh_pool():
    await engine.dispose()
    yield
    await engine.dispose()


class _FakeDb:
    """Sesi palsu non-Postgres: penalaan paralel dilewati, bentuk
    statement dan jumlah eksekusinya yang dinilai."""

    def __init__(self, rows):
        self._rows = rows
        self.execute_stmts: list = []
        self.scalar_stmts: list = []

    async def execute(self, stmt):
        self.execute_stmts.append(stmt)
        return list(self._rows)

    async def scalar(self, stmt):
        self.scalar_stmts.append(stmt)
        return 0


_LOG_ROW = ("log1", "admin", "OLT-A", "SN1", "cmd", "out", True, 7)
_NULL_ROW = (None, None, None, None, None, None, None, 42)


# --- E153-1: logs CTE halaman+total ------------------------------------------


@pytest.mark.asyncio
async def test_e1531_logs_satu_statement_cte_tanpa_window():
    db = _FakeDb([_LOG_ROW])
    found, total = await activity_log_repo.search(
        db, None, q=None, olt_id=None, user_id=None, page=1, size=50)
    assert total == 7
    assert found == [tuple(_LOG_ROW[:7])]
    assert len(db.execute_stmts) == 1
    assert db.scalar_stmts == []
    sql = _sql(db.execute_stmts[0])
    assert "count(*) OVER" not in sql
    assert "page AS" in sql
    assert "total AS" in sql
    # Total adalah count() polos (bisa index-only), bukan
    # count(id) yang memaksa kunjungan heap per baris.
    assert "count(*) AS n" in sql
    # LIMIT hidup di CTE halaman, sebelum join tampilan luar.
    assert sql.index("LIMIT") < sql.index("FROM total")
    assert "LEFT OUTER JOIN activity_logs ON activity_logs.id = page.id" in sql
    # Urutan halaman dan urutan akhir sama: created_at desc, id desc.
    assert sql.count("activity_logs.created_at DESC") >= 1
    assert "page.created_at DESC, page.id DESC" in sql


@pytest.mark.asyncio
async def test_e1531_logs_filter_dan_scope_sama_di_kedua_cte():
    db = _FakeDb([_LOG_ROW])
    await activity_log_repo.search(
        db, [3, 5], q="cari", olt_id=None, user_id=None,
        category="onu", success=True, page=2, size=25, viewer_id=9)
    sql = _sql(db.execute_stmts[0])
    # Cabang q (action/entity ILIKE + ANY username/serial) dinilai
    # SEKALI di CTE filtered termaterialisasi (putaran 312 E)
    # yang melayani CTE halaman DAN CTE total, dari definisi
    # filter yang sama: total tidak bisa menyimpang dari halaman
    # dan saringan tidak dibayar dua kali.
    # Bentuk ANY (array((SELECT ...))) sejak putaran 252: IN dan
    # ANY polos dieksekusi ulang per partisi activity_logs
    # (hashed SubPlan), array menjadi InitPlan sekali.
    assert "MATERIALIZED" in sql
    assert sql.count("activity_logs.user_id = ANY (array((SELECT users.id") == 1
    assert sql.count("activity_logs.onu_id = ANY (array((SELECT onus.id") == 1
    assert sql.count("ILIKE") == 4
    # Scope viewer (baris OLT dalam scope ATAU baris tanpa OLT
    # milik viewer) ikut himpunan terfilter yang sama.
    assert sql.count("activity_logs.olt_id IN") == 1
    assert sql.count("activity_logs.olt_id IS NULL") == 1
    # Filter kategori dan success ikut himpunan yang sama.
    assert sql.count("activity_logs.category =") == 1
    assert sql.count("activity_logs.success IS true") == 1


@pytest.mark.asyncio
async def test_e1531_logs_halaman_kosong_total_tanpa_count_cadangan():
    db = _FakeDb([_NULL_ROW])
    found, total = await activity_log_repo.search(
        db, None, q=None, olt_id=None, user_id=None, page=9, size=50)
    assert (found, total) == ([], 42)
    assert len(db.execute_stmts) == 1
    assert db.scalar_stmts == []
    # Halaman pertama yang memang kosong: baris NULL ber-n 0
    # menjawab total 0 jujur, bukan galat dan bukan count ulang.
    db = _FakeDb([(None, None, None, None, None, None, None, 0)])
    found, total = await activity_log_repo.search(
        db, None, q=None, olt_id=None, user_id=None, page=1, size=50)
    assert (found, total) == ([], 0)
    assert len(db.execute_stmts) == 1
    assert db.scalar_stmts == []


@pytest.mark.asyncio
async def test_e1531_logs_tanpa_total_tanpa_cte_total_dan_penalaan(monkeypatch):
    calls = []

    async def fake_tuning(db):
        calls.append("tuning")

    monkeypatch.setattr(
        "app.core.db.set_parallel_scan_tuning", fake_tuning)
    db = _FakeDb([_LOG_ROW[:7]])
    found, total = await activity_log_repo.search(
        db, None, q=None, olt_id=None, user_id=None, page=1, size=10,
        count_total=False, include_raw=False)
    assert (len(found), total) == (1, 0)
    assert calls == []
    assert len(db.execute_stmts) == 1
    sql = _sql(db.execute_stmts[0])
    assert "total AS" not in sql
    assert "page AS" in sql
    # Mode ramping dashboard: kepala raw tidak diambil; substr
    # yang ada hanya dua irisan satu karakter penanda has_raw
    # (putaran 318 E menggantikan length() pendetoast penuh).
    assert sql.count("substr(activity_logs.raw_command") == 1
    assert sql.count("substr(activity_logs.raw_output") == 1
    assert "length(activity_logs.raw_command)" not in sql


@pytest.mark.asyncio
async def test_e1531_logs_menala_sebelum_cte_total(monkeypatch):
    calls = []

    async def fake_tuning(db):
        calls.append("tuning")

    monkeypatch.setattr(
        "app.core.db.set_parallel_scan_tuning", fake_tuning)
    db = _FakeDb([_LOG_ROW])
    found, total = await activity_log_repo.search(
        db, None, q=None, olt_id=None, user_id=None, page=1, size=50)
    assert (len(found), total) == (1, 7)
    assert calls == ["tuning"]
    assert len(db.execute_stmts) == 1


# --- F153: pin jumlah statement jalur panas -----------------------------------


@pytest.mark.asyncio
async def test_f1531_logs_satu_statement_semua_bentuk_panggilan():
    # Pin plafon: halaman normal, ekor paginasi, filter q, dan
    # scope viewer semuanya tepat satu statement data dan nol
    # scalar cadangan. Regresi ke window+count cadangan atau
    # count terpisah menaikkan hitungan ini.
    for kwargs, rows in (
            (dict(page=1, size=50), [_LOG_ROW]),
            (dict(page=40, size=50), [_NULL_ROW]),
            (dict(page=1, size=50, q="SN1"), [_LOG_ROW]),
            (dict(page=3, size=10, category="job"), [_LOG_ROW])):
        db = _FakeDb(rows)
        await activity_log_repo.search(
            db, [1, 2], q=kwargs.pop("q", None), olt_id=None,
            user_id=None, viewer_id=4, **kwargs)
        assert len(db.execute_stmts) == 1, kwargs
        assert db.scalar_stmts == [], kwargs


class _QueryCounter:
    """Counters statement data (pola putaran 111): transaksi
    dan penalaan set_config putaran 144 not statement data."""

    def __init__(self):
        self.count = 0
        self.statements: list[str] = []

    def __enter__(self):
        def _count(_conn, _cursor, _statement, _params, _ctx, _many):
            head = _statement.strip().upper()
            if head.startswith(("BEGIN", "COMMIT", "ROLLBACK",
                                "SAVEPOINT", "RELEASE", "SET ")):
                return
            if "set_config" in _statement.lower():
                return
            self.count += 1
            self.statements.append(_statement)

        self._fn = _count
        event.listen(engine.sync_engine, "before_cursor_execute", _count)
        return self

    def __exit__(self, *_exc):
        event.remove(engine.sync_engine, "before_cursor_execute",
                     self._fn)
        return False


async def _seed_logs(tag: str):
    async with SessionLocal() as db:
        admin = User(username=f"r153_{tag}", full_name=tag,
                     password_hash="x", role="superadmin", is_active=True)
        db.add(admin)
        await db.flush()
        now = datetime.now(UTC)
        logs = []
        for i in range(5):
            log = ActivityLog(
                created_at=now - timedelta(minutes=i),
                action=f"r153.{tag}.aksi{i}", entity_type="onu",
                entity_id=str(i), success=i % 2 == 0,
                user_id=admin.id)
            db.add(log)
            logs.append(log)
        await db.commit()
        return SimpleNamespace(admin_id=admin.id,
                               log_ids=[log.id for log in logs], now=now)


async def _cleanup_logs(ids) -> None:
    async with SessionLocal() as db:
        await db.execute(delete(ActivityLog).where(
            ActivityLog.id.in_(ids.log_ids)))
        await db.execute(delete(User).where(User.id == ids.admin_id))
        await db.commit()


@pytest.mark.asyncio
async def test_db_f1531_logs_cte_total_dan_anggaran_statement():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    ids = await _seed_logs(tag)
    try:
        async with SessionLocal() as db:
            with _QueryCounter() as counter:
                rows, total = await activity_log_repo.search(
                    db, None, q=f"r153.{tag}", olt_id=None,
                    user_id=None, page=1, size=2)
            assert total == 5
            assert len(rows) == 2
            # Urutan terbaru dulu dan kolom total terpotong dari
            # baris tampilan (7 kolom, total terpisah).
            assert rows[0][0].action == f"r153.{tag}.aksi0"
            assert all(len(r) == 7 for r in rows)
            assert counter.count <= 1, counter.statements
            # Ekor paginasi: total tetap 5 dari statement yang sama.
            with _QueryCounter() as counter:
                rows, total = await activity_log_repo.search(
                    db, None, q=f"r153.{tag}", olt_id=None,
                    user_id=None, page=4, size=2)
            assert (rows, total) == ([], 5)
            assert counter.count <= 1, counter.statements
            # Celah data jujur: rentang tanpa log menjawab total 0
            # dan daftar kosong, bukan galat.
            rows, total = await activity_log_repo.search(
                db, None, q=f"r153.{tag}", olt_id=None, user_id=None,
                since=ids.now + timedelta(days=1),
                until=ids.now + timedelta(days=2), page=1, size=2)
            assert (rows, total) == ([], 0)
            # Filter success menilai himpunan yang sama di total:
            # 3 dari 5 baris seed sukses.
            rows, total = await activity_log_repo.search(
                db, None, q=f"r153.{tag}", olt_id=None, user_id=None,
                success=True, page=1, size=50)
            assert total == 3
            assert len(rows) == 3
            assert all(r[0].success for r in rows)
    finally:
        await _cleanup_logs(ids)


async def _seed_onu(tag: str):
    async with SessionLocal() as db:
        admin = User(username=f"r153o_{tag}", full_name=tag,
                     password_hash="x", role="superadmin", is_active=True)
        db.add(admin)
        await db.flush()
        olt = Olt(name=f"r153o_{tag}", host="192.0.2.153", vendor="zte",
                  model="C320", cli_username="x", cli_password_enc=b"x",
                  snmp_community_enc=b"x", owner_id=admin.id,
                  pon_port_count=16,
                  cli_port=35000 + int(tag, 16) % 9000)
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        db.add(pon)
        await db.flush()
        serial = f"R153{tag.upper()}01"
        onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                  serial_number=serial, status="online",
                  config_state="success", rx_power_dbm=-21.5,
                  service_vlan_ids=[100])
        db.add(onu)
        await db.commit()
        return SimpleNamespace(admin_id=admin.id, olt_id=olt.id,
                               pon_id=pon.id, onu_id=onu.id, serial=serial)


async def _cleanup_onu(ids) -> None:
    async with SessionLocal() as db:
        await db.execute(delete(Onu).where(Onu.id == ids.onu_id))
        await db.execute(delete(PonPort).where(PonPort.id == ids.pon_id))
        await db.execute(delete(Olt).where(Olt.id == ids.olt_id))
        await db.execute(delete(User).where(User.id == ids.admin_id))
        await db.commit()


@pytest.mark.asyncio
async def test_db_f1532_detail_onu_anggaran_statement():
    """Pin plafon Detail ONU OMCI: baris detail satu statement
    join + VLAN layanan satu statement. Jalur TR-069 derive ACS
    is not ikut (ONU seed OMCI); regresi N+1 per field menaikkan
    hitungan melewati plafon ini."""
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    ids = await _seed_onu(uuid.uuid4().hex[:6])
    try:
        async with SessionLocal() as db:
            viewer = await db.get(User, ids.admin_id)
            with _QueryCounter() as counter:
                detail = await onu_service.get_onu(db, ids.serial, viewer)
        assert detail.serial_number == ids.serial
        # rx_power_dbm respons angka, bukan string Decimal
        # (bug 2026-12-02).
        assert isinstance(detail.rx_power_dbm, float)
        assert detail.rx_power_dbm == -21.5
        assert counter.count <= 2, counter.statements
    finally:
        await _cleanup_onu(ids)
