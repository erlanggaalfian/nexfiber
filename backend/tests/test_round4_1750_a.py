"""Putaran 4 jalan 2026-12-03 17:50 bagian A: demote Admin beranak,
zona waktu filter Logs, hitungan Logs tanpa join sia-sia, indeks unik
customer_id, dan hitungan dashboard gabungan.

Unit tanpa DB untuk normalisasi zona, metadata indeks, dan deteksi
konflik customer_id; integrasi DB nyata skip bila Postgres mati
(pola _db_up test_dashboard_sql.py).
"""

import uuid
from collections import Counter
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select, text
from sqlalchemy.exc import IntegrityError

from app.core.db import SessionLocal, engine
from app.core.exceptions import ConflictError, ValidationAppError
from app.core.rbac import scope_olt_ids
from app.core.security import create_access_token
from app.core.signal import rx_bucket
from app.main import app
from app.models.activity_log import ActivityLog
from app.models.olt import Olt, PonPort
from app.models.onu import Onu
from app.models.user import User
from app.repositories import onu_repo
from app.schemas.onu import OnuInfoBody
from app.services import activity_log_service, onu_service
from app.services.activity_log_service import normalize_log_datetime

WIB = ZoneInfo("Asia/Jakarta")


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


# ---------------------------------------------------------------- unit

def test_normalize_log_datetime_naive_becomes_wib():
    naive = datetime(2026, 12, 3, 0, 0, 0)
    out = normalize_log_datetime(naive)
    assert out is not None and out.tzinfo is not None
    assert out.utcoffset() == timedelta(hours=7)
    # Batas hari WIB 2026-12-03 00:00 = 2026-12-02 17:00 UTC.
    assert out.astimezone(UTC) == datetime(2026, 12, 2, 17, 0, tzinfo=UTC)


def test_normalize_log_datetime_aware_unchanged_and_none():
    aware = datetime(2026, 12, 3, 0, 0, tzinfo=UTC)
    assert normalize_log_datetime(aware) == aware
    assert normalize_log_datetime(aware).tzinfo is UTC
    assert normalize_log_datetime(None) is None


def test_normalize_mixed_aware_naive_comparable():
    since = normalize_log_datetime(datetime(2026, 12, 3, 0, 0, tzinfo=UTC))
    until = normalize_log_datetime(datetime(2026, 12, 3, 23, 59, 59))
    # Campuran aware/naive mentah melempar TypeError; sesudah normalisasi tidak.
    assert since is not None and until is not None
    assert since < until
    assert not (since > until)


def test_customer_id_index_metadata_unique_partial():
    indexes = {ix.name: ix for ix in Onu.__table__.indexes}
    assert "ix_onus_customer_id_active" not in indexes
    ix = indexes["uq_onus_customer_id_active"]
    assert ix.unique is True
    assert [c.name for c in ix.columns] == ["customer_id"]
    where = str(ix.dialect_options["postgresql"]["where"])
    assert "deleted_at IS NULL" in where
    assert "customer_id IS NOT NULL" in where


class _FakeDiag:
    def __init__(self, constraint_name):
        self.constraint_name = constraint_name


class _FakeOrig(Exception):
    def __init__(self, constraint_name, sqlstate="23505"):
        if sqlstate == "23505":
            msg = f"duplicate key violates unique constraint {constraint_name}"
        else:
            msg = f"insert violates constraint {constraint_name}"
        super().__init__(msg)
        self.diag = _FakeDiag(constraint_name)
        self.sqlstate = sqlstate


def _integrity_error(constraint_name, sqlstate="23505"):
    return IntegrityError("INSERT INTO onus ...", {}, _FakeOrig(constraint_name, sqlstate))


def test_is_customer_id_conflict_detection():
    assert onu_service._is_customer_id_conflict(
        _integrity_error("uq_onus_customer_id_active")) is True
    assert onu_service._is_customer_id_conflict(
        _integrity_error("uq_onu_olt_serial")) is False
    assert onu_service._is_customer_id_conflict(
        _integrity_error("uq_onus_customer_id_active", sqlstate="23503")) is False


# ---------------------------------------------------------------- PG seed

def _olt(tag: str, owner_id: int) -> Olt:
    return Olt(name=f"r4_{tag}", host="192.0.2.50", vendor="zte", model="C320",
               cli_username="x", cli_password_enc=b"x", snmp_community_enc=b"x",
               owner_id=owner_id, pon_port_count=16,
               cli_port=30000 + int(tag, 16) % 20000)


async def _seed_olt(tag: str):
    async with SessionLocal() as db:
        admin = User(username=f"r4_{tag}", full_name=tag, password_hash="x", role="admin")
        db.add(admin)
        await db.flush()
        olt = _olt(tag, admin.id)
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        db.add(pon)
        await db.commit()
    return admin, olt, pon


async def _cleanup_olt(admin, olt, pon):
    async with SessionLocal() as db:
        onu_ids = list((await db.execute(
            text("SELECT id FROM onus WHERE olt_id = :oid").bindparams(oid=olt.id)
        )).scalars().all())
        await db.execute(delete(ActivityLog).where(ActivityLog.olt_id == olt.id))
        if onu_ids:
            await db.execute(delete(ActivityLog).where(ActivityLog.onu_id.in_(onu_ids)))
            await db.execute(delete(Onu).where(Onu.id.in_(onu_ids)))
        await db.execute(delete(PonPort).where(PonPort.id == pon.id))
        await db.execute(delete(Olt).where(Olt.id == olt.id))
        await db.execute(delete(ActivityLog).where(ActivityLog.user_id == admin.id))
        await db.execute(delete(User).where(User.id == admin.id))
        await db.commit()


# ---------------------------------------------------------------- PG: demote

async def test_demote_admin_with_children_rejected_then_succeeds_after_move():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    async with SessionLocal() as db:
        root = User(username=f"r4_{tag}_root", full_name="Root", password_hash="x",
                    role="superadmin")
        root2 = User(username=f"r4_{tag}_root2", full_name="Root2", password_hash="x",
                     role="superadmin")
        admin = User(username=f"r4_{tag}_adm", full_name="Adm", password_hash="x", role="admin")
        admin2 = User(username=f"r4_{tag}_adm2", full_name="Adm2", password_hash="x",
                      role="admin")
        db.add_all([root, root2, admin, admin2])
        await db.flush()
        child = User(username=f"r4_{tag}_u", full_name="U", password_hash="x", role="user",
                     admin_id=admin.id)
        db.add(child)
        await db.commit()
        root_id, admin_id, admin2_id, child_id = root.id, admin.id, admin2.id, child.id
    try:
        root_h = {"Authorization": f"Bearer {create_access_token(root_id, 'superadmin')}"}
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
            # Admin masih punya anak: demote ditolak 422, peran tidak berubah.
            r_demote = await c.patch(f"/api/users/{admin_id}", headers=root_h,
                                     json={"role": "user", "admin_id": admin2_id})
            assert r_demote.status_code == 422
            assert "masih punya User di bawahnya" in r_demote.json()["detail"]
            r_check = await c.get(f"/api/users/{admin_id}", headers=root_h)
            assert r_check.json()["role"] == "admin"

            # Pindahkan anak ke Admin lain, lalu demote sukses.
            r_move = await c.patch(f"/api/users/{child_id}", headers=root_h,
                                   json={"admin_id": admin2_id})
            assert r_move.status_code == 200
            assert r_move.json()["admin_id"] == admin2_id

            r_demote2 = await c.patch(f"/api/users/{admin_id}", headers=root_h,
                                      json={"role": "user", "admin_id": admin2_id})
            assert r_demote2.status_code == 200
            assert r_demote2.json()["role"] == "user"
            assert r_demote2.json()["admin_id"] == admin2_id
    finally:
        async with SessionLocal() as db:
            mine = select(User.id).where(User.username.like(f"r4_{tag}%"))
            await db.execute(delete(ActivityLog).where(
                ActivityLog.user_id.in_(mine)))
            await db.execute(delete(User).where(
                User.username.like(f"r4_{tag}%"), User.role == "user"))
            await db.execute(delete(User).where(User.username.like(f"r4_{tag}%")))
            await db.commit()


# ---------------------------------------------------------------- PG: Logs

async def test_logs_naive_filter_uses_wib_day_boundary():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    admin, olt, pon = await _seed_olt(tag)
    try:
        wib_today = datetime.now(WIB).date()
        log_at = datetime.combine(wib_today, time(0, 30), tzinfo=WIB)
        async with SessionLocal() as db:
            db.add(ActivityLog(created_at=log_at, action="onu.authorize", entity_type="onu",
                               entity_id=f"r4{tag}", success=True, olt_id=olt.id,
                               user_id=admin.id))
            await db.commit()

        since = datetime.combine(wib_today, time.min)
        until = datetime.combine(wib_today, time(23, 59, 59))
        async with SessionLocal() as db:
            page = await activity_log_service.search_logs(
                db, admin, q=None, olt_id=olt.id, user_id=None, category=None,
                since=since, until=until, page=1, size=50)
        assert any(row.entity_id == f"r4{tag}" for row in page.items)

        prev = wib_today - timedelta(days=1)
        async with SessionLocal() as db:
            page_prev = await activity_log_service.search_logs(
                db, admin, q=None, olt_id=olt.id, user_id=None, category=None,
                since=datetime.combine(prev, time.min),
                until=datetime.combine(prev, time(23, 59, 59)), page=1, size=50)
        assert not any(row.entity_id == f"r4{tag}" for row in page_prev.items)

        # Campuran aware/naive tidak 500; rentang terbalik campuran = 422.
        async with SessionLocal() as db:
            page_mixed = await activity_log_service.search_logs(
                db, admin, q=None, olt_id=olt.id, user_id=None, category=None,
                since=since.replace(tzinfo=UTC), until=until, page=1, size=50)
        assert page_mixed.total >= 0
        async with SessionLocal() as db:
            with pytest.raises(ValidationAppError) as excinfo:
                await activity_log_service.search_logs(
                    db, admin, q=None, olt_id=olt.id, user_id=None, category=None,
                    since=until, until=since.replace(tzinfo=UTC), page=1, size=50)
        assert excinfo.value.status_code == 422
    finally:
        await _cleanup_olt(admin, olt, pon)


async def test_logs_count_same_with_and_without_q():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    admin, olt, pon = await _seed_olt(tag)
    try:
        async with SessionLocal() as db:
            for i in range(3):
                db.add(ActivityLog(created_at=datetime.now(UTC), action="onu.authorize",
                                   entity_type="onu", entity_id=f"r4{tag}{i}", success=True,
                                   olt_id=olt.id, user_id=admin.id))
            await db.commit()
        async with SessionLocal() as db:
            no_q = await activity_log_service.search_logs(
                db, admin, q=None, olt_id=olt.id, user_id=None, category=None,
                since=None, until=None, page=1, size=50)
            with_q = await activity_log_service.search_logs(
                db, admin, q=f"r4{tag}", olt_id=olt.id, user_id=None, category=None,
                since=None, until=None, page=1, size=50)
            by_user = await activity_log_service.search_logs(
                db, admin, q=f"r4_{tag}", olt_id=olt.id, user_id=None, category=None,
                since=None, until=None, page=1, size=50)
        assert no_q.total == 3
        assert with_q.total == no_q.total
        assert by_user.total == no_q.total  # q lewat join User.username
        assert len(with_q.items) == 3
    finally:
        await _cleanup_olt(admin, olt, pon)


# ---------------------------------------------------------------- PG: customer_id

async def test_customer_id_duplicate_rejected_and_reusable_after_soft_delete():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    admin, olt, pon = await _seed_olt(tag)
    cid = f"CUST-{tag}"
    try:
        async with SessionLocal() as db:
            first = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                        serial_number=f"R4{tag}1", customer_id=cid)
            db.add(first)
            await db.commit()
            first_id = first.id
        async with SessionLocal() as db:
            db.add(Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=2,
                       serial_number=f"R4{tag}2", customer_id=cid))
            with pytest.raises(IntegrityError):
                await db.flush()
            await db.rollback()
        # Sesudah soft-delete, customer_id bebas dipakai ulang.
        async with SessionLocal() as db:
            row = await db.get(Onu, first_id)
            row.deleted_at = datetime.now(UTC)
            await db.commit()
        async with SessionLocal() as db:
            db.add(Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=2,
                       serial_number=f"R4{tag}2", customer_id=cid))
            await db.commit()
    finally:
        await _cleanup_olt(admin, olt, pon)


async def test_update_info_customer_id_race_maps_to_conflict(monkeypatch):
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    admin, olt, pon = await _seed_olt(tag)
    cid = f"CUST-{tag}"
    try:
        async with SessionLocal() as db:
            db.add_all([
                Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                    serial_number=f"R4{tag}1", customer_id=cid),
                Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=2,
                    serial_number=f"R4{tag}2", customer_id=f"LAIN-{tag}"),
            ])
            await db.commit()
            second_id = (await db.execute(
                text("SELECT id FROM onus WHERE serial_number = :s")
                .bindparams(s=f"R4{tag}2"))).scalar_one()

        # Simulasi balapan: cek aplikasi lolos (False), constraint DB menolak.
        async def _never_taken(db, customer_id):
            return False

        monkeypatch.setattr(onu_repo, "exists_customer_id", _never_taken)
        async with SessionLocal() as db:
            with pytest.raises(ConflictError) as excinfo:
                await onu_service.update_info_by_id(
                    db, second_id, OnuInfoBody(customer_id=cid), admin)
        assert excinfo.value.status_code == 409
        assert cid in excinfo.value.message
    finally:
        await _cleanup_olt(admin, olt, pon)


# ---------------------------------------------------------------- PG: dashboard

async def test_dashboard_combined_counts_match_legacy():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    admin, olt, pon = await _seed_olt(tag)
    specs = [
        ("online", -20.0), ("online", -26.0), ("online", -27.5),
        ("online", -30.0), ("online", None), ("los", None),
        ("los", -30.0), ("offline", -20.0), ("dying_gasp", None),
        ("power_off", -7.0), ("unknown", -25.0), ("offline", None),
    ]
    try:
        async with SessionLocal() as db:
            for i, (status, rx) in enumerate(specs, start=1):
                db.add(Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=i,
                           serial_number=f"R4{tag}{i}", status=status, rx_power_dbm=rx))
            await db.commit()
        scope = scope_olt_ids(admin)
        async with SessionLocal() as db:
            by_status, by_signal = await onu_repo.count_status_and_signal(db, scope)
            legacy_status = await onu_repo.count_by_status(db, scope)
            legacy_signal = await onu_repo.count_by_signal(db, scope)
        expected_status = dict(Counter(s for s, _ in specs))
        expected_signal = {b: 0 for b in ("good", "fair", "weak", "critical", "los")}
        expected_signal.update(Counter(rx_bucket(rx) for _, rx in specs))
        assert by_status == expected_status == legacy_status
        assert by_signal == expected_signal == legacy_signal
        assert sum(by_status.values()) == sum(by_signal.values()) == len(specs)
    finally:
        await _cleanup_olt(admin, olt, pon)
