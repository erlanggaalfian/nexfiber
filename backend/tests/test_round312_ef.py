"""Putaran 312 area E (kinerja) + F (tes).

E312-1: cap pindai unconfigured per OLT (last_unconfigured_scan_at)
sebelumnya satu probe scalar per OLT (N+1 round trip pada tiap muat
daftar Unconfigured dan agregat header-nya). Kini satu statement:
unnest id OLT + LATERAL probe yang sama per OLT (probe indeks
ix_jobs_olt_id_id berhenti di baris cocok pertama, semantik cap
terpercaya A294-1 utuh).

E312-2: log per ONU (logs_with_total) CTE halamannya hanya membawa
id lalu men-join activity_logs pada id saja. activity_logs
berpartisi created_at dengan PK komposit (id, created_at), jadi
join id-saja tidak bisa memangkas partisi (pola yang sudah
dihindari activity_log_repo.search). CTE halaman kini membawa
created_at dan join memakai pasangan PK itu.

E312-3: pencarian Logs ber-q menilai saringan yang sama dua kali
(CTE halaman + CTE total): OR empat ILIKE trigram + dua subquery
ARRAY username/serial dieksekusi per CTE. Jalur ber-q kini
mematerialisasi himpunan terfilter (id, created_at) sekali, pola
_search_ctes Configured putaran 243; jalur tanpa q mempertahankan
CTE halaman berhenti-di-LIMIT.

E312-4: get_pending membayar statement kedua pada setiap serial
yang tidak cocok eksak (jalur otorisasi). Satu statement
eksak-dulu (pola get_row_by_serial putaran 189): baris eksak
menang atas varian huruf yang lebih baru, fallback huruf memilih
last_seen_at/id termuda yang sama seperti sebelumnya.
"""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import delete, event, select, text

from app.core.db import SessionLocal, engine
from app.models.activity_log import ActivityLog
from app.models.job import Job
from app.models.olt import Olt, PonPort
from app.models.onu import Onu
from app.models.unconfigured_onu import UnconfiguredOnu
from app.models.user import User
from app.repositories import activity_log_repo, onu_repo

NOW = datetime(2026, 12, 11, 10, 0, tzinfo=UTC)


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


class _QueryCounter:
    def __init__(self):
        self.count = 0
        self.statements: list[str] = []

    def __enter__(self):
        def _count(_conn, _cursor, _statement, _params, _ctx, _many):
            head = _statement.strip().upper()
            if head.startswith(("BEGIN", "COMMIT", "ROLLBACK",
                                "SAVEPOINT", "RELEASE", "SET ")):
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


def _tag() -> str:
    return uuid.uuid4().hex[:8]


async def _seed_admin_olt(db, tag: str, suffix: str = ""):
    admin = User(username=f"r312_{tag}{suffix}", full_name=tag,
                 password_hash="x", role="superadmin", is_active=True)
    db.add(admin)
    await db.flush()
    olt = Olt(name=f"r312_{tag}{suffix}", host="192.0.2.112",
              vendor="zte", model="C320", cli_username="x",
              cli_password_enc=b"x", snmp_community_enc=b"x",
              owner_id=admin.id, pon_port_count=16,
              cli_port=34000 + int(tag, 16) % 8000)
    db.add(olt)
    await db.flush()
    pon = PonPort(olt_id=olt.id, slot=1, port=1)
    db.add(pon)
    await db.flush()
    return admin, olt, pon


async def _cleanup(tag: str):
    async with SessionLocal() as db:
        olt_ids = list((await db.execute(
            select(Olt.id).where(
                Olt.name.like(f"r312_{tag}%")))).scalars())
        # urutan FK: log/job/pending/onu dulu, lalu pon/olt/user
        await db.execute(delete(ActivityLog).where(
            ActivityLog.olt_id.in_(olt_ids or [0])))
        await db.execute(delete(Job).where(
            Job.olt_id.in_(olt_ids or [0])))
        await db.execute(delete(UnconfiguredOnu).where(
            UnconfiguredOnu.olt_id.in_(olt_ids or [0])))
        await db.execute(delete(Onu).where(
            Onu.olt_id.in_(olt_ids or [0])))
        await db.execute(delete(PonPort).where(
            PonPort.olt_id.in_(olt_ids or [0])))
        await db.execute(delete(Olt).where(
            Olt.id.in_(olt_ids or [0])))
        await db.execute(delete(User).where(
            User.username.like(f"r312_{tag}%")))
        await db.commit()


# --- E312-1: satu statement cap pindai untuk banyak OLT --------------------

async def test_scan_at_satu_statement_semantik_utuh():
    tag = _tag()
    try:
        async with SessionLocal() as db:
            _admin, olt1, _pon = await _seed_admin_olt(db, tag, "a")
            olt2 = Olt(name=f"r312_{tag}b", host="192.0.2.113",
                       vendor="zte", model="C320", cli_username="x",
                       cli_password_enc=b"x", snmp_community_enc=b"x",
                       owner_id=_admin.id, pon_port_count=16,
                       cli_port=34000 + int(tag, 16) % 8000 + 1)
            olt3 = Olt(name=f"r312_{tag}c", host="192.0.2.114",
                       vendor="zte", model="C320", cli_username="x",
                       cli_password_enc=b"x", snmp_community_enc=b"x",
                       owner_id=_admin.id, pon_port_count=16,
                       cli_port=34000 + int(tag, 16) % 8000 + 2)
            db.add_all([olt2, olt3])
            await db.flush()
            t_old = NOW - timedelta(hours=2)
            t_trusted = NOW - timedelta(hours=1)
            t_untrusted = NOW - timedelta(minutes=5)
            t_created = NOW - timedelta(minutes=30)
            db.add_all([
                # olt1: sukses lama, sukses terpercaya, lalu sukses
                # tak-terpercaya termuda -> cap adalah yang terpercaya.
                Job(job_type="sync_unconfigured", status="success",
                    olt_id=olt1.id, created_at=t_old,
                    finished_at=t_old, result=None),
                Job(job_type="sync_unconfigured", status="success",
                    olt_id=olt1.id, created_at=t_trusted,
                    finished_at=t_trusted, result={"seen": 3}),
                Job(job_type="sync_unconfigured", status="success",
                    olt_id=olt1.id, created_at=t_untrusted,
                    finished_at=t_untrusted,
                    result={"wipe_skipped_empty_untrusted": True}),
                # job jenis lain yang lebih baru tidak boleh menang.
                Job(job_type="sync_olt_metrics", status="success",
                    olt_id=olt1.id, created_at=NOW, finished_at=NOW,
                    result=None),
                # olt2: finished_at kosong jatuh ke created_at.
                Job(job_type="sync_unconfigured", status="success",
                    olt_id=olt2.id, created_at=t_created,
                    finished_at=None, result=None),
                # olt3: hanya gagal -> tidak ada cap.
                Job(job_type="sync_unconfigured", status="failed",
                    olt_id=olt3.id, created_at=NOW, finished_at=NOW,
                    result=None),
            ])
            await db.commit()
            ids = {olt1.id, olt2.id, olt3.id}
            with _QueryCounter() as counter:
                out = await onu_repo.last_unconfigured_scan_at(db, ids)
            assert out == {olt1.id: t_trusted, olt2.id: t_created}
            assert counter.count == 1, counter.statements
            sql = counter.statements[0].upper()
            assert "LATERAL" in sql
            # Saringan tak-terpercaya: kunci JSONB terikat
            # sebagai parameter, bentuk ekstraknya yang terlihat.
            assert "JOBS.RESULT ->>" in sql
            # Himpunan kosong: tanpa statement sama sekali.
            with _QueryCounter() as empty_counter:
                assert await onu_repo.last_unconfigured_scan_at(
                    db, set()) == {}
            assert empty_counter.count == 0
    finally:
        await _cleanup(tag)


# --- E312-4: get_pending satu statement, eksak menang -----------------------

async def test_get_pending_satu_statement_eksak_menang():
    tag = _tag()
    try:
        async with SessionLocal() as db:
            _admin, olt, pon = await _seed_admin_olt(db, tag)
            serial = f"ZTEG{tag.upper()}"
            exact = UnconfiguredOnu(
                olt_id=olt.id, pon_port_id=pon.id,
                serial_number=serial, onu_type=None,
                first_seen_at=NOW - timedelta(hours=3),
                last_seen_at=NOW - timedelta(hours=2))
            variant = UnconfiguredOnu(
                olt_id=olt.id, pon_port_id=pon.id,
                serial_number=serial.lower(), onu_type=None,
                first_seen_at=NOW - timedelta(hours=1),
                last_seen_at=NOW - timedelta(minutes=10))
            db.add_all([exact, variant])
            await db.commit()
            with _QueryCounter() as counter:
                found = await onu_repo.get_pending(db, olt.id, serial)
            # Eksak menang walau varian huruf lebih baru terlihat.
            assert found is not None and found.id == exact.id
            assert counter.count == 1, counter.statements
            # Serial tak dikenal: None jujur, tetap satu statement
            # (bentuk lama membayar probe fallback kedua).
            with _QueryCounter() as miss_counter:
                missing = await onu_repo.get_pending(
                    db, olt.id, f"ZTEG{tag.upper()}XX")
            assert missing is None
            assert miss_counter.count == 1, miss_counter.statements
            # Hapus baris eksak: fallback huruf memilih variannya.
            await db.execute(delete(UnconfiguredOnu).where(
                UnconfiguredOnu.id == exact.id))
            await db.commit()
            with _QueryCounter() as fb_counter:
                fallback = await onu_repo.get_pending(
                    db, olt.id, serial)
            assert fallback is not None and fallback.id == variant.id
            assert fb_counter.count == 1, fb_counter.statements
    finally:
        await _cleanup(tag)


# --- E312-2: log per ONU join PK komposit (id, created_at) ------------------

async def test_logs_per_onu_join_pk_komposit_dan_total():
    tag = _tag()
    try:
        async with SessionLocal() as db:
            admin, olt, pon = await _seed_admin_olt(db, tag)
            onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                      serial_number=f"ZTEG{tag.upper()}",
                      status="online", config_state="success")
            db.add(onu)
            await db.flush()
            actions = [f"onu.r312_{i}" for i in range(5)]
            for i, action in enumerate(actions):
                db.add(ActivityLog(
                    created_at=NOW - timedelta(hours=5 - i),
                    user_id=admin.id, olt_id=olt.id, onu_id=onu.id,
                    action=action, entity_type="onu",
                    entity_id=str(onu.id), success=True))
            await db.commit()
            with _QueryCounter() as counter:
                rows, total = await onu_repo.logs_with_total(
                    db, onu.id, limit=2, offset=0)
            assert total == 5
            assert [r[0].action for r in rows] == [
                actions[4], actions[3]]
            sql = " ".join(counter.statements)
            assert "activity_logs.created_at = page.created_at" in sql
            # Ekor paginasi: halaman kosong tetap membawa total.
            rows, total = await onu_repo.logs_with_total(
                db, onu.id, limit=2, offset=10)
            assert rows == [] and total == 5
            rows, total = await onu_repo.logs_with_total(
                db, onu.id, limit=2, offset=4)
            assert total == 5
            assert [r[0].action for r in rows] == [actions[0]]
    finally:
        await _cleanup(tag)


# --- E312-3: pencarian Logs ber-q menilai saringan sekali -------------------

async def test_logs_search_q_materialized_sekali():
    tag = _tag()
    try:
        async with SessionLocal() as db:
            admin, olt, _pon = await _seed_admin_olt(db, tag)
            needle = f"r312q{tag}"
            for i in range(3):
                db.add(ActivityLog(
                    created_at=NOW - timedelta(hours=3 - i),
                    user_id=admin.id, olt_id=olt.id,
                    action=f"onu.{needle}_{i}", entity_type="onu",
                    entity_id="1", success=True))
            db.add(ActivityLog(
                created_at=NOW, user_id=admin.id, olt_id=olt.id,
                action="onu.lain", entity_type="onu", entity_id="1",
                success=True))
            await db.commit()
            with _QueryCounter() as counter:
                rows, total = await activity_log_repo.search(
                    db, None, q=needle, olt_id=None, user_id=None,
                    page=1, size=2, viewer_id=admin.id)
            assert total == 3
            assert [r[0].action for r in rows] == [
                f"onu.{needle}_2", f"onu.{needle}_1"]
            sql = " ".join(counter.statements)
            assert "MATERIALIZED" in sql.upper()
            # Empat ILIKE (action, entity_id, username, serial)
            # dinilai sekali; bentuk lama menilainya di CTE halaman
            # DAN CTE total (delapan).
            assert sql.upper().count("ILIKE") == 4, sql
            # Halaman ekor ber-q tetap membawa total yang sama.
            rows, total = await activity_log_repo.search(
                db, None, q=needle, olt_id=None, user_id=None,
                page=5, size=2, viewer_id=admin.id)
            assert rows == [] and total == 3
            # Tanpa q: jalur berhenti-di-LIMIT lama utuh, tanpa
            # materialisasi yang memaksa seluruh himpunan dibaca.
            with _QueryCounter() as plain_counter:
                rows, total = await activity_log_repo.search(
                    db, None, q=None, olt_id=olt.id, user_id=None,
                    page=1, size=2, viewer_id=admin.id)
            assert total == 4
            assert len(rows) == 2
            plain_sql = " ".join(plain_counter.statements)
            assert "MATERIALIZED" not in plain_sql.upper()
    finally:
        await _cleanup(tag)
