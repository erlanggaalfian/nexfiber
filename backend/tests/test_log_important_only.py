"""Log only menyimpan yang penting (keputusan pemilik 2026-12-08):
sukses rutin otomatis (read_ip_host, refresh_detail, tr069_refresh,
save_config berkala) is not disimpan; kegagalan apa pun tetap
disimpan; bacaan diagnostik eksplisit operator tetap disimpan;
adopsi ONU mencatat baris onu.authorize supaya History
menampilkan peristiwa otorisasinya.
"""
import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import delete, select, text

from app.core.db import SessionLocal, engine
from app.models.activity_log import ActivityLog
from app.models.olt import Olt, PonPort
from app.models.onu import Onu
from app.models.user import User
from app.repositories.activity_log_repo import (
    is_routine_success,
    log_activity,
    log_adopted_onus,
)


def test_routine_success_classification():
    for action in ("onu.read_ip_host", "onu.refresh_detail",
                   "onu.tr069_refresh", "olt.save_config"):
        assert is_routine_success(action, True)
        assert not is_routine_success(action, False)
    # Bacaan diagnostik eksplisit operator adalah jejak akses.
    for action in ("onu.read_status", "onu.read_running", "onu.read_software"):
        assert not is_routine_success(action, True)
    # Aksi pengubah keadaan dan security bukan rutin.
    for action in ("onu.authorize", "onu.delete", "onu.tr069_push",
                   "user.login", "olt.create"):
        assert not is_routine_success(action, True)


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


async def test_log_activity_skips_routine_success_keeps_failure_and_important():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    async with SessionLocal() as db:
        owner = User(username=f"t_{tag}_o", full_name="o", password_hash="x",
                     role="admin")
        db.add(owner)
        await db.flush()
        olt = Olt(name=f"t_{tag}_olt", host="192.0.2.1", vendor="zte",
                  model="C320", cli_username="x", cli_password_enc=b"x",
                  snmp_community_enc=b"x", owner_id=owner.id,
                  pon_port_count=16, cli_port=21000 + int(tag, 16) % 9000)
        db.add(olt)
        await db.flush()
        olt_id = olt.id
        await log_activity(db, action="onu.read_ip_host", entity_type="onu",
                           success=True, olt_id=olt_id)
        await log_activity(db, action="olt.save_config", entity_type="olt",
                           success=True, olt_id=olt_id)
        await log_activity(db, action="onu.read_ip_host", entity_type="onu",
                           success=False, olt_id=olt_id)
        await log_activity(db, action="onu.read_running", entity_type="onu",
                           success=True, olt_id=olt_id)
        await log_activity(db, action="onu.authorize", entity_type="onu",
                           success=True, olt_id=olt_id)
        await db.commit()
    try:
        async with SessionLocal() as db:
            rows = (await db.execute(
                select(ActivityLog.action, ActivityLog.success)
                .where(ActivityLog.olt_id == olt_id)
                .order_by(ActivityLog.id))).all()
        assert [(a, s) for a, s in rows] == [
            ("onu.read_ip_host", False),
            ("onu.read_running", True),
            ("onu.authorize", True),
        ]
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(ActivityLog).where(ActivityLog.olt_id == olt_id))
            await db.execute(delete(Olt).where(Olt.id == olt_id))
            await db.execute(delete(User).where(User.id == owner.id))
            await db.commit()
        await engine.dispose()


async def test_log_adopted_onus_writes_authorize_rows():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    now = datetime.now(UTC)
    async with SessionLocal() as db:
        owner = User(username=f"t_{tag}_o", full_name="o", password_hash="x",
                     role="admin")
        db.add(owner)
        await db.flush()
        olt = Olt(name=f"t_{tag}_olt", host="192.0.2.1", vendor="zte",
                  model="C320", cli_username="x", cli_password_enc=b"x",
                  snmp_community_enc=b"x", owner_id=owner.id,
                  pon_port_count=16, cli_port=21000 + int(tag, 16) % 9000)
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        db.add(pon)
        await db.flush()
        onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                  serial_number=f"TEST{tag.upper()}",
                  auth_type="sn", status="unknown", config_state="success",
                  registered_at=now)
        db.add(onu)
        await db.flush()
        olt_id, onu_id = olt.id, onu.id
        await log_adopted_onus(db, olt_id=olt_id,
                               adopted=[(onu_id, onu.serial_number)],
                               created_at=now)
        await db.commit()
    try:
        async with SessionLocal() as db:
            row = (await db.execute(
                select(ActivityLog).where(ActivityLog.onu_id == onu_id))).scalar_one()
        assert row.action == "onu.authorize"
        assert row.success is True
        assert row.olt_id == olt_id
        assert row.after["source"] == "adopsi"
        assert row.after["serial_number"] == f"TEST{tag.upper()}"
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(ActivityLog).where(ActivityLog.olt_id == olt_id))
            await db.execute(delete(Onu).where(Onu.id == onu_id))
            await db.execute(delete(PonPort).where(PonPort.olt_id == olt_id))
            await db.execute(delete(Olt).where(Olt.id == olt_id))
            await db.execute(delete(User).where(User.id == owner.id))
            await db.commit()
        await engine.dispose()
