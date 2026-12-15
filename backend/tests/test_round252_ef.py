"""Putaran 252 E/F — kinerja jalur panas + tes.

E252-1: cabang q Logs username/serial berbentuk = ANY (ARRAY
(SELECT ...)). EXPLAIN produksi 2026-12-10 (sisa verifikasi
putaran 249) membuktikan bentuk ANY (SELECT ...) polos putaran
249 masih hashed SubPlan loops=13 per CTE di activity_logs
berpartisi: bentuk halaman+total q=HWTC 142,7 ms (jit mati) dan
679 ms (jit hidup, JIT 494 ms karena biaya rencana melewati
jit_above_cost). ARRAY (SELECT ...) menjadi InitPlan loops=1
per CTE: bentuk yang sama 26-43 ms tanpa JIT, total identik
(512) dan selisih halaman 0. Semantik IN dipertahankan:
himpunan kosong tidak cocok, FK NULL tidak cocok, log ONU
ter-soft-delete tetap bisa dicari per serial.

E249-2 terverifikasi di produksi pada putaran ini (bukti di
laporan): CTE halaman state=down dan rx_warn Index Only Scan
ix_onus_serial_olt_active, bentuk utuh state=down 5,8 ms dan
rx_warn 3,9 ms; hitungan dashboard dan halaman attention ikut
Index Only Scan.
"""

import re
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, select, text
from sqlalchemy.dialects import postgresql

from app.core.db import SessionLocal, engine
from app.models.activity_log import ActivityLog
from app.models.olt import Olt, PonPort
from app.models.onu import Onu
from app.models.user import User
from app.repositories import activity_log_repo


def _sql(stmt) -> str:
    return re.sub(r"\s+", " ", str(stmt.compile(dialect=postgresql.dialect())))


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


# ------------------------------------------------------------------- E252-1

@pytest.mark.asyncio
async def test_cabang_q_logs_array_initplan_bukan_hashed_subplan():
    """Cabang username/serial wajib berbentuk = ANY (array
    ((SELECT ...))) (InitPlan sekali), dinilai SEKALI di CTE
    filtered termaterialisasi yang melayani halaman DAN total
    (putaran 312 E; sebelumnya dua kemunculan per cabang),
    tanpa sisa bentuk ANY (SELECT ...) polos atau
    IN (SELECT ...) yang dieksekusi ulang per partisi
    activity_logs."""
    db = _FakeDb([_LOG_ROW])
    await activity_log_repo.search(
        db, None, q="cari", olt_id=None, user_id=None, page=1, size=50)
    sql = _sql(db.execute_stmts[0])
    assert "MATERIALIZED" in sql
    assert sql.count(
        "activity_logs.user_id = ANY (array((SELECT users.id") == 1
    assert sql.count(
        "activity_logs.onu_id = ANY (array((SELECT onus.id") == 1
    # Bentuk polos hashed SubPlan tidak boleh tersisa.
    assert "= ANY (SELECT users.id" not in sql
    assert "= ANY (SELECT onus.id" not in sql
    assert "IN (SELECT users.id" not in sql
    assert "IN (SELECT onus.id" not in sql
    # Cabang ILIKE action/entity ada di himpunan terfilter.
    assert sql.count("activity_logs.action ILIKE") == 1
    assert sql.count("activity_logs.entity_id ILIKE") == 1
    # Subquery serial tidak menyaring deleted_at: log ONU
    # ter-soft-delete tetap bisa dicari per serial.
    assert "onus.deleted_at" not in sql


@pytest.mark.asyncio
async def test_cabang_q_logs_tanpa_q_tidak_membawa_array_subquery():
    """Tanpa q tidak ada cabang array/subquery sama sekali."""
    db = _FakeDb([_LOG_ROW])
    await activity_log_repo.search(
        db, None, q=None, olt_id=None, user_id=None, page=1, size=50)
    sql = _sql(db.execute_stmts[0])
    assert "array((SELECT" not in sql
    assert "ANY (SELECT" not in sql
    assert "ILIKE" not in sql


def test_bentuk_array_terkompilasi_postgres():
    """Bentuk terkompilasi literal: ANY (array((SELECT ...)))
    untuk kedua cabang FK, satu-satunya bentuk yang Postgres
    nilai sebagai InitPlan di atas tabel berpartisi."""
    stmt = activity_log_repo._apply_filters(
        select(ActivityLog.id).select_from(ActivityLog),
        q="HWTC", olt_id=None, user_id=None, actions=None,
        category=None, since=None, until=None)
    sql = str(stmt.compile(dialect=postgresql.dialect()))
    assert sql.count("= ANY (array((SELECT") == 2
    assert "= ANY (SELECT" not in sql


async def _seed_q_logs(tag: str):
    async with SessionLocal() as db:
        admin = User(username=f"r252_{tag}", full_name=tag,
                     password_hash="x", role="superadmin", is_active=True)
        db.add(admin)
        await db.flush()
        olt = Olt(name=f"r252_{tag}", host="192.0.2.252", vendor="zte",
                  model="C320", cli_username="x", cli_password_enc=b"x",
                  snmp_community_enc=b"x", owner_id=admin.id,
                  pon_port_count=16,
                  cli_port=36000 + int(tag, 16) % 9000)
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        db.add(pon)
        await db.flush()
        serial = f"R252{tag.upper()}01"
        onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                  serial_number=serial, status="online",
                  config_state="success", rx_power_dbm=-21.5,
                  deleted_at=datetime.now(UTC))
        db.add(onu)
        await db.flush()
        now = datetime.now(UTC)
        logs = [
            # Cocok lewat cabang serial (ONU ter-soft-delete).
            ActivityLog(created_at=now, action=f"r252.{tag}.serial",
                        entity_type="onu", entity_id=str(onu.id),
                        success=True, user_id=admin.id, onu_id=onu.id,
                        olt_id=olt.id),
            # Cocok lewat cabang username saja.
            ActivityLog(created_at=now, action=f"r252.{tag}.aktor",
                        entity_type="onu", entity_id="x",
                        success=True, user_id=admin.id, onu_id=None,
                        olt_id=olt.id),
            # FK NULL dua-duanya dan action tidak memuat tag
            # pencarian serial: tidak boleh cocok.
            ActivityLog(created_at=now, action="r252.lain.aksi",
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
async def test_semantik_array_q_logs_sama_dengan_in():
    """Semantik ARRAY sama persis IN: fragmen serial menemukan
    log ONU ter-soft-delete, username menemukan log aktor, FK
    NULL tidak cocok, q tanpa hasil menjawab ([], 0)."""
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    ids = await _seed_q_logs(uuid.uuid4().hex[:6])
    try:
        async with SessionLocal() as db:
            rows, total = await activity_log_repo.search(
                db, None, q=ids.serial[:8], olt_id=None,
                user_id=None, page=1, size=50)
            assert total == 1
            assert rows[0][0].action == f"r252.{ids.tag}.serial"
            rows, total = await activity_log_repo.search(
                db, None, q=f"r252_{ids.tag}", olt_id=None,
                user_id=None, page=1, size=50)
            assert total == 2
            assert {r[0].action for r in rows} == {
                f"r252.{ids.tag}.serial", f"r252.{ids.tag}.aktor"}
            rows, total = await activity_log_repo.search(
                db, None, q="tidak-ada-yang-cocok-252", olt_id=None,
                user_id=None, page=1, size=50)
            assert (rows, total) == ([], 0)
    finally:
        await _cleanup_q_logs(ids)
