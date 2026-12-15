"""Putaran 249 backend (rotasi E kinerja + F tes).

E249-1: pencarian q Logs (activity_log_repo._apply_filters)
memakai cabang username/serial berbentuk IN (SELECT ...).
activity_logs berpartisi bulanan (13 partisi hidup), dan
Postgres menempelkan SubPlan IN ke SETIAP pemindaian partisi:
subquery serial (Bitmap Heap Scan onus 1.180 baris untuk
'%HWTC%') dieksekusi ulang 13 partisi x 2 CTE (halaman+total)
per pencarian. Terukur produksi 2026-12-10 (EXPLAIN ANALYZE
bentuk search utuh, halaman 50): q=HWTC 3.110 ms dingin,
q langka 76 ms; bentuk sederhana halaman+total yang sama
675 ms hangat. Bentuk = ANY (SELECT ...) dinilai sebagai
InitPlan sekali per statement lalu diprobe sebagai array:
bentuk sederhana yang sama 35 ms hangat, hasil baris sama.
Semantik tidak berubah: himpunan kosong tidak cocok, FK NULL
tidak cocok, ONU ter-soft-delete tetap ikut cabang serial.

E249-2: CTE halaman Configured berjalan di
ix_onus_serial_olt_active (urutan serial, berhenti di LIMIT),
tetapi saringan status/signal/state/rx_warn menilai
status/rx_power_dbm di luar indeks itu sehingga tiap kandidat
membayar kunjungan heap sebelum LIMIT berhenti. Terukur
produksi 2026-12-10 (2.604 ONU aktif): halaman state=down
memindai 728 kandidat dengan 1.320 buffer (596 baca disk),
7,5 ms pada CTE halamannya saja, totalnya Bitmap Heap Scan
1.318 blok; bentuk utuh state=down 33,7 ms, rx_warn 24,8 ms,
sedangkan halaman tanpa saringan kolom luar 0,3 ms
index-only dari indeks yang sama. INCLUDE indeks diperlebar
(id) menjadi (id, status, rx_power_dbm) lewat migrasi
e2130a000049: saringan itu dinilai dari entri indeks pada
sapuan berurutan yang sama, dan CTE total, halaman attention
Dashboard, serta hitungan dashboard (olt_id, status, bucket
rx) mendapat jalur index-only. Kedua kolom sudah kolom kunci
indeks lain, jadi UPDATE-nya sudah non-HOT sebelum pelebaran.

F249: paritas cabang q Logs halaman=total dikunci pada bentuk
ANY (dua kemunculan per cabang, nol bentuk IN subquery),
semantik cabang serial/username dibuktikan di DB tes
(termasuk ONU ter-soft-delete tetap cocok dan FK NULL tidak
cocok), dan kolom saringan halaman Configured dikunci hidup
di indeks serial yang diperlebar supaya CTE halaman tidak
kembali ke heap-fetch per kandidat.
"""

import re
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, text
from sqlalchemy.dialects import postgresql

from app.core.db import SessionLocal, engine
from app.models.activity_log import ActivityLog
from app.models.olt import Olt, PonPort
from app.models.onu import Onu
from app.models.user import User
from app.repositories import activity_log_repo, onu_repo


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


# ------------------------------------------------------------------- E249-1

@pytest.mark.asyncio
async def test_cabang_q_logs_any_sekali_per_cte_bukan_in_subquery():
    """Cabang username/serial wajib berbentuk = ANY
    (array((SELECT ...))) (InitPlan sekali sejak putaran 252;
    bentuk ANY polos putaran 249 terbukti masih hashed SubPlan
    per partisi), dinilai SEKALI di CTE filtered
    termaterialisasi yang melayani halaman DAN total (putaran
    312 E; sebelumnya dinilai kedua CTE), tanpa sisa bentuk
    IN (SELECT ...) yang dieksekusi ulang per partisi
    activity_logs."""
    db = _FakeDb([_LOG_ROW])
    await activity_log_repo.search(
        db, None, q="cari", olt_id=None, user_id=None, page=1, size=50)
    sql = _sql(db.execute_stmts[0])
    assert "MATERIALIZED" in sql
    assert sql.count("activity_logs.user_id = ANY (array((SELECT users.id") == 1
    assert sql.count("activity_logs.onu_id = ANY (array((SELECT onus.id") == 1
    assert "IN (SELECT users.id" not in sql
    assert "IN (SELECT onus.id" not in sql
    # Cabang ILIKE action/entity ada di himpunan terfilter.
    assert sql.count("activity_logs.action ILIKE") == 1
    assert sql.count("activity_logs.entity_id ILIKE") == 1
    # Subquery serial tidak menyaring deleted_at: log ONU
    # ter-soft-delete tetap bisa dicari per serial.
    assert "onus.deleted_at" not in sql


@pytest.mark.asyncio
async def test_cabang_q_logs_tanpa_q_tidak_membawa_subquery():
    """Tanpa q tidak ada cabang ANY/subquery sama sekali:
    halaman Logs bawaan tidak membayar probe himpunan cocok."""
    db = _FakeDb([_LOG_ROW])
    await activity_log_repo.search(
        db, None, q=None, olt_id=None, user_id=None, page=1, size=50)
    sql = _sql(db.execute_stmts[0])
    assert "ANY (SELECT" not in sql
    assert "ILIKE" not in sql


async def _seed_q_logs(tag: str):
    async with SessionLocal() as db:
        admin = User(username=f"r249_{tag}", full_name=tag,
                     password_hash="x", role="superadmin", is_active=True)
        db.add(admin)
        await db.flush()
        olt = Olt(name=f"r249_{tag}", host="192.0.2.249", vendor="zte",
                  model="C320", cli_username="x", cli_password_enc=b"x",
                  snmp_community_enc=b"x", owner_id=admin.id,
                  pon_port_count=16,
                  cli_port=36000 + int(tag, 16) % 9000)
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        db.add(pon)
        await db.flush()
        serial = f"R249{tag.upper()}01"
        onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                  serial_number=serial, status="online",
                  config_state="success", rx_power_dbm=-21.5,
                  deleted_at=datetime.now(UTC))
        db.add(onu)
        await db.flush()
        now = datetime.now(UTC)
        logs = [
            # Cocok lewat cabang serial (ONU ter-soft-delete).
            ActivityLog(created_at=now, action=f"r249.{tag}.serial",
                        entity_type="onu", entity_id=str(onu.id),
                        success=True, user_id=admin.id, onu_id=onu.id,
                        olt_id=olt.id),
            # Cocok lewat cabang username saja.
            ActivityLog(created_at=now, action=f"r249.{tag}.aktor",
                        entity_type="onu", entity_id="x",
                        success=True, user_id=admin.id, onu_id=None,
                        olt_id=olt.id),
            # FK NULL dua-duanya dan action tidak memuat tag
            # pencarian serial: tidak boleh cocok.
            ActivityLog(created_at=now, action="r249.lain.aksi",
                        entity_type="onu", entity_id="y",
                        success=True, user_id=None, onu_id=None,
                        olt_id=olt.id),
        ]
        db.add_all(logs)
        await db.commit()
        return SimpleNamespace(
            admin_id=admin.id, olt_id=olt.id, pon_id=pon.id,
            onu_id=onu.id, serial=serial, tag=tag,
            log_ids=[log.id for log in logs])


async def _cleanup_q_logs(ids) -> None:
    async with SessionLocal() as db:
        await db.execute(delete(ActivityLog).where(
            ActivityLog.id.in_(ids.log_ids)))
        await db.execute(delete(Onu).where(Onu.id == ids.onu_id))
        await db.execute(delete(PonPort).where(PonPort.id == ids.pon_id))
        await db.execute(delete(Olt).where(Olt.id == ids.olt_id))
        await db.execute(delete(User).where(User.id == ids.admin_id))
        await db.commit()


@pytest.mark.asyncio
async def test_db_cabang_q_logs_semantik_any_sama_dengan_in():
    """Semantik cabang q sesudah ANY: pencarian fragmen serial
    menemukan log ONU ter-soft-delete, pencarian username
    menemukan log aktornya, dan baris ber-FK NULL tidak ikut
    cocok oleh cabang mana pun."""
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    ids = await _seed_q_logs(uuid.uuid4().hex[:6])
    try:
        async with SessionLocal() as db:
            rows, total = await activity_log_repo.search(
                db, None, q=ids.serial[:8], olt_id=None,
                user_id=None, page=1, size=50)
            assert total == 1
            assert rows[0][0].action == f"r249.{ids.tag}.serial"
            rows, total = await activity_log_repo.search(
                db, None, q=f"r249_{ids.tag}", olt_id=None,
                user_id=None, page=1, size=50)
            assert total == 2
            assert {r[0].action for r in rows} == {
                f"r249.{ids.tag}.serial", f"r249.{ids.tag}.aktor"}
            rows, total = await activity_log_repo.search(
                db, None, q="tidak-ada-yang-cocok-249", olt_id=None,
                user_id=None, page=1, size=50)
            assert (rows, total) == ([], 0)
    finally:
        await _cleanup_q_logs(ids)


# ------------------------------------------------------------------- E249-2

def test_indeks_serial_include_status_rx_terdaftar_di_model():
    index = next(i for i in Onu.__table__.indexes
                 if i.name == "ix_onus_serial_olt_active")
    assert [c.name for c in index.columns] == ["serial_number", "olt_id"]
    include = list(index.dialect_options["postgresql"]["include"])
    assert include == ["id", "status", "rx_power_dbm"]
    where = str(index.dialect_options["postgresql"]["where"])
    assert "deleted_at IS NULL" in where


def test_indeks_serial_menutupi_saringan_halaman_configured():
    """Kolom yang dinilai CTE halaman Configured untuk saringan
    status/signal/state/rx_warn wajib hidup di indeks serial
    (kunci atau INCLUDE): kunci sortir serial_number + id
    tiebreaker, scope olt_id, dan status/rx_power_dbm untuk
    saringannya, supaya sapuan berurutan berhenti di LIMIT
    tanpa heap-fetch per kandidat."""
    index = next(i for i in Onu.__table__.indexes
                 if i.name == "ix_onus_serial_olt_active")
    covered = {c.name for c in index.columns} | set(
        index.dialect_options["postgresql"]["include"])
    assert {"serial_number", "olt_id", "id", "status",
            "rx_power_dbm"} <= covered


def test_migrasi_049_satu_head_dan_downgrade_memulihkan():
    versions = Path(__file__).resolve().parent.parent / "alembic" / "versions"
    revisions = {}
    downs = set()
    for path in versions.glob("*.py"):
        revision = down = None
        for line in path.read_text().splitlines():
            if line.startswith("revision") and "=" in line:
                revision = line.split("=", 1)[1].strip().strip("\"'")
            if line.startswith("down_revision") and "=" in line:
                down = line.split("=", 1)[1].strip().strip("\"'")
        if revision:
            revisions[revision] = down
            if down and down != "None":
                downs.add(down)
    assert revisions.get("e2130a000049") == "e2130a000048"
    heads = set(revisions) - downs
    assert heads == {"e2130a000085"}, heads  # head indeks nama speed profile ASCII putaran 676
    migration = (versions
                 / "e2130a000049_onus_serial_index_status_rx_include.py")
    text = migration.read_text()
    assert 'postgresql_include=["id", "status", "rx_power_dbm"]' in text
    # Downgrade memulihkan bentuk INCLUDE (id) persis.
    assert 'postgresql_include=["id"]' in text
    assert text.count('op.drop_index("ix_onus_serial_olt_active"') == 2


# ------------------------------------------------------------------- F249

_BASE = dict(q=None, olt_id=None, pon_port_id=None, state=None,
             download_speed_profile_id=None,
             upload_speed_profile_id=None)


def _search_sql(filters, scope=None):
    page_cte, total_cte = onu_repo._search_ctes(
        scope, filters, "serial", 0, 50)
    stmt = onu_repo._search_rows_cte_stmt(page_cte, total_cte, "serial")
    return _norm(str(stmt.compile(
        dialect=postgresql.dialect(),
        compile_kwargs={"literal_binds": True})))


def test_saringan_status_rx_paritas_halaman_dan_total():
    """Predikat status/signal/state dinilai CTE halaman DAN
    total (dua kemunculan) dari definisi _apply_filters yang
    sama, dan halaman tetap berhenti di LIMIT: pelebaran
    indeks tidak mengubah semantik saringan, hanya jalur
    bacanya."""
    cases = [
        ({**_BASE, "status": ["los"]}, "onus.status IN"),
        ({**_BASE, "state": "down"}, "onus.status IN"),
        ({**_BASE, "state": "online"}, "onus.status ="),
        ({**_BASE, "signal": ["weak"]}, "rx_power_dbm >"),
    ]
    for filters, fragment in cases:
        sql = _search_sql(filters)
        assert sql.count(fragment) == 2, (fragment, sql.count(fragment))
        assert "LIMIT 50" in sql
        assert "count(*) AS n" in sql
