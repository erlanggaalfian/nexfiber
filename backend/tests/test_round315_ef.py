"""Putaran 315 area E (kinerja) + F (tes).

E315-1: kunci advisory per device pada batch cleanup ACS
(301 C2) memanggil _bounded_xact_lock per device: SET LOCAL +
savepoint + SELECT kunci + lepas savepoint + SET LOCAL
pengembali = 5 statement per device. Hapus OLT 2.000 ONU
TR-069 membayar 10.000 statement kunci saja, menghidupkan
lagi biaya per-ONU yang putaran 238 hapus (terukur tes
238: 30 ONU tambahan = 150 statement). Kini semua kunci
batch diambil satu putaran _bounded_xact_locks: satu SELECT
unnest+LATERAL pg_advisory_xact_lock berurutan array
terurut, di bawah satu lock_timeout dan satu savepoint.
Semantik dedup lintas OLT 301 C2 utuh: semua kunci
terpegang sebelum cek cleanup aktif dibaca.

F315-1: tes 230/260 menilai _write_busy_condition tanpa
join Olt kandidat. Referensi Olt di dalam EXISTS predikat
lalu menjadi eksistensial atas semua baris OLT, sehingga
job tulis running atau cap zombie milik tes lain di DB
bersama ikut menahan kandidat. Tes penjaga di berkas ini
mengunci bentuk join produksi: job asing di OLT lain tidak
menahan, zombie se-device menahan.
"""

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import event, select, text

from app.core.db import SessionLocal, engine
from app.models.job import Job
from app.models.olt import Olt, PonPort
from app.models.onu import Onu
from app.models.user import User
from app.repositories import job_repo
from app.services import job_service

NOW = datetime(2026, 12, 11, 20, 0, tzinfo=UTC)


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


@pytest.fixture(autouse=True)
async def _require_db():
    if not await _db_up():
        pytest.skip("Postgres unreachable")


class _AllCounter:
    """Hitung semua statement termasuk SET/SAVEPOINT (pola 238)."""

    def __init__(self):
        self.count = 0
        self.statements: list[str] = []

    def __enter__(self):
        def _count(_conn, _cursor, _statement, _params, _ctx, _many):
            self.count += 1
            self.statements.append(_statement)

        self._fn = _count
        event.listen(engine.sync_engine, "before_cursor_execute", _count)
        return self

    def __exit__(self, *_exc):
        event.remove(engine.sync_engine, "before_cursor_execute",
                     self._fn)
        return False


def _tag() -> str:
    return uuid.uuid4().hex[:8]


async def _seed_olt_onus(db, tag: str, suffix: str, n_onus: int):
    admin = User(username=f"r315_{tag}{suffix}", full_name=tag,
                 password_hash="x", role="superadmin", is_active=True)
    db.add(admin)
    await db.flush()
    olt = Olt(name=f"r315_{tag}{suffix}", host="192.0.2.55",
              vendor="zte", model="C320", cli_username="x",
              cli_password_enc=b"x", snmp_community_enc=b"x",
              owner_id=admin.id, pon_port_count=16,
              cli_port=35000 + int(tag, 16) % 8000
              + (0 if suffix == "a" else 1))
    db.add(olt)
    await db.flush()
    pon = PonPort(olt_id=olt.id, slot=1, port=1)
    db.add(pon)
    await db.flush()
    pairs = []
    for i in range(n_onus):
        onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=i + 1,
                  serial_number=f"R315{tag}{suffix}{i:04d}".upper()[:50],
                  status="online", config_state="success",
                  config_method="tr069",
                  genieacs_device_id=f"dev315-{tag}{suffix}-{i}")
        db.add(onu)
        await db.flush()
        pairs.append((onu.id, onu.genieacs_device_id))
    await db.commit()
    return admin, olt, pairs


async def _cleanup(olt_ids, user_ids):
    from conftest import purge_test_graph

    await purge_test_graph(olt_ids=olt_ids, user_ids=user_ids)


# --- E315-1: kunci batch satu putaran, statement rata -----------------------

async def test_cleanup_batch_statement_rata_dan_dedup_utuh():
    tag = _tag()
    olt_ids, user_ids = [], []
    try:
        async with SessionLocal() as db:
            admin_a, olt_a, pairs_a = await _seed_olt_onus(
                db, tag, "a", 3)
            admin_b, olt_b, pairs_b = await _seed_olt_onus(
                db, tag, "b", 30)
            olt_ids = [olt_a.id, olt_b.id]
            user_ids = [admin_a.id, admin_b.id]
        async with SessionLocal() as db:
            with _AllCounter() as small:
                ids_small = await job_service.enqueue_acs_cleanups(
                    db, olt_id=olt_a.id, cleanups=pairs_a,
                    created_by=admin_a.id)
            await db.commit()
        async with SessionLocal() as db:
            with _AllCounter() as big:
                ids_big = await job_service.enqueue_acs_cleanups(
                    db, olt_id=olt_b.id, cleanups=pairs_b,
                    created_by=admin_b.id)
            await db.commit()
        assert len(ids_small) == 3 and len(ids_big) == 30
        # 27 device tambahan tidak boleh menambah puluhan
        # statement: kunci batch satu putaran (bentuk lama:
        # 5 statement kunci per device).
        assert big.count - small.count < 10, (small.count, big.count)
        lock_stmts = [s for s in big.statements
                      if "pg_advisory_xact_lock" in s]
        assert len(lock_stmts) == 1, lock_stmts
        assert "unnest" in lock_stmts[0]
        # Dedup antar-panggilan utuh: batch kedua device sama
        # tidak menggandakan cleanup aktif.
        async with SessionLocal() as db:
            again = await job_service.enqueue_acs_cleanups(
                db, olt_id=olt_b.id, cleanups=pairs_b,
                created_by=admin_b.id)
            assert again == []
            await db.commit()
            active = (await db.execute(
                select(Job).where(
                    Job.job_type == "tr069_delete_device",
                    Job.olt_id == olt_b.id,
                    Job.status.in_(("pending", "running"))))
            ).scalars().all()
            assert len(active) == 30
        # Dedup lintas OLT utuh (301 C2): device yang cleanup
        # aktifnya milik OLT lain dilewati, device lain tetap
        # terantre.
        async with SessionLocal() as db:
            onu_x, dev_x = pairs_a[0]
            onu_y, dev_y = pairs_a[1]
            await db.execute(
                Job.__table__.update()
                .where(Job.id == ids_small[0])
                .values(status="success"))
            await db.execute(
                Job.__table__.update()
                .where(Job.id == ids_small[1])
                .values(status="success"))
            await db.commit()
            got = await job_service.enqueue_acs_cleanups(
                db, olt_id=olt_a.id,
                cleanups=[(onu_x, dev_x), (onu_y, pairs_b[0][1])],
                created_by=admin_a.id)
            await db.commit()
            # dev_x bebas lagi (cleanup lamanya sukses): terantre.
            # Device pairs_b[0] masih aktif di OLT B: dilewati.
            assert len(got) == 1
            row = await db.get(Job, got[0])
            assert row.payload["cleanup_device_id"] == dev_x
    finally:
        await _cleanup(olt_ids, user_ids)


async def test_kunci_batch_menahan_transaksi_lain():
    # Kunci batch sungguh terpegang: transaksi kedua yang
    # meminta kunci device yang sama melewati batas waktu
    # dan dijawab ConflictError jujur (semantik 269 C11).
    tag = _tag()
    device = f"dev315-lock-{tag}"
    async with SessionLocal() as db1:
        await job_service._acs_cleanup_xact_locks(db1, [device])
        async with SessionLocal() as db2:
            with pytest.raises(job_service.ConflictError):
                await job_service._bounded_xact_locks(
                    db2, [f"nexfiber:acs-cleanup:{device}"],
                    timeout_ms=300)
            await db2.rollback()
        await db1.rollback()
    # Sesudah transaksi pertama lepas, kunci bebas lagi.
    async with SessionLocal() as db3:
        await asyncio.wait_for(
            job_service._acs_cleanup_xact_locks(db3, [device]),
            timeout=5)
        await db3.rollback()


class _FakeBind:
    class dialect:
        name = "postgresql"


class _FakeLockDb:
    """Sesi palsu pencatat statement kunci (tanpa DB)."""

    bind = _FakeBind()

    def __init__(self):
        self.calls: list[tuple[str, dict]] = []

    async def execute(self, stmt, params=None):
        self.calls.append((str(stmt), params or {}))

    def begin_nested(self):
        db = self

        class _CM:
            async def __aenter__(self):
                db.calls.append(("SAVEPOINT", {}))
                return db

            async def __aexit__(self, *_exc):
                db.calls.append(("RELEASE", {}))
                return False

        return _CM()


async def test_kunci_batch_satu_select_terurut():
    db = _FakeLockDb()
    await job_service._acs_cleanup_xact_locks(
        db, ["dev-b", "dev-a", "dev-b", "dev-c"])
    lock_calls = [(s, p) for s, p in db.calls
                  if "pg_advisory_xact_lock" in s]
    assert len(lock_calls) == 1, db.calls
    stmt, params = lock_calls[0]
    assert "unnest" in stmt
    assert params["keys"] == [
        "nexfiber:acs-cleanup:dev-a",
        "nexfiber:acs-cleanup:dev-b",
        "nexfiber:acs-cleanup:dev-c",
    ]
    # Satu putaran penuh: SET LOCAL, savepoint, SELECT,
    # lepas, SET LOCAL pengembali.
    assert [s.split()[0] for s, _p in db.calls] == [
        "SET", "SAVEPOINT", "SELECT", "RELEASE", "SET"]
    # Satu device: bentuk SELECT satuan lama persis.
    db1 = _FakeLockDb()
    await job_service._acs_cleanup_xact_lock(db1, "dev-a")
    lock1 = [(s, p) for s, p in db1.calls
             if "pg_advisory_xact_lock" in s]
    assert len(lock1) == 1
    assert lock1[0][1] == {"key": "nexfiber:acs-cleanup:dev-a"}


# --- F315-1: predikat sibuk-tulis dinilai per device kandidat ---------------

async def test_write_busy_job_asing_tidak_menahan_kandidat():
    tag = _tag()
    olt_ids, user_ids = [], []
    try:
        async with SessionLocal() as db:
            admin_a, olt_a, _pairs = await _seed_olt_onus(
                db, tag, "a", 1)
            admin_b, olt_b, _pairs_b = await _seed_olt_onus(
                db, tag, "b", 1)
            olt_ids = [olt_a.id, olt_b.id]
            user_ids = [admin_a.id, admin_b.id]
            now = datetime.now(UTC)
            # Zombie OLT A sudah lewat jendela (sejam lalu).
            zombie_old = Job(
                job_type="authorize_onu", olt_id=olt_a.id,
                status="failed", attempts=3, max_attempts=3,
                error_code="JobTimeoutError",
                finished_at=now - timedelta(hours=1),
                created_by=admin_a.id)
            following = Job(
                job_type="authorize_onu", olt_id=olt_a.id,
                status="pending", run_after=now, priority=100,
                created_by=admin_a.id)
            # Job tulis running di OLT B (device fisik lain:
            # host sama, port CLI beda).
            foreign_running = Job(
                job_type="authorize_onu", olt_id=olt_b.id,
                status="running", run_after=now, priority=100,
                created_by=admin_b.id)
            db.add_all([zombie_old, following, foreign_running])
            await db.commit()
            following_id, zombie_id = following.id, zombie_old.id

        async def _claimable() -> bool:
            async with SessionLocal() as db:
                row = await db.scalar(
                    select(Job.id)
                    .outerjoin(Olt, Job.olt_id == Olt.id)
                    .where(Job.id == following_id,
                           job_repo._write_busy_condition()))
                return row is not None

        # Job running asing tidak menahan kandidat OLT A.
        assert await _claimable()
        # Zombie segar se-device menahan.
        async with SessionLocal() as db:
            row = await db.get(Job, zombie_id)
            row.finished_at = datetime.now(UTC) - timedelta(seconds=30)
            await db.commit()
        assert not await _claimable()
    finally:
        await _cleanup(olt_ids, user_ids)
