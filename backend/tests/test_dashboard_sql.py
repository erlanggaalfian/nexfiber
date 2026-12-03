"""Agregasi dashboard di SQL: kesetaraan bucket sinyal dengan rx_bucket()
Python pada nilai tepi, dan urutan/total attention_onus.

DB nyata, skip bila Postgres mati (pola test_dashboard.py). Menjaga dua
regresi 2026-12-02: status perlu perhatian harus nilai enum onu_status
sah, dan rx_power_dbm pada respons harus angka (float), bukan Decimal.
"""

import uuid
from collections import Counter

import pytest
from sqlalchemy import delete, text

from app.core.db import SessionLocal, engine
from app.core.rbac import scope_olt_ids
from app.core.signal import rx_bucket
from app.models.olt import Olt, PonPort
from app.models.onu import Onu
from app.models.user import User
from app.repositories import onu_repo

VALID_STATUSES = {"online", "offline", "los", "dying_gasp", "power_off", "unknown"}


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


@pytest.fixture(autouse=True)
async def _fresh_pool():
    # Lihat test_graph_rollup._fresh_pool: pool asyncpg terikat event loop.
    await engine.dispose()
    yield
    await engine.dispose()


async def _seed(tag: str, specs: list[tuple[str, float | None]]):
    async with SessionLocal() as db:
        admin = User(username=f"ds_{tag}", full_name=tag, password_hash="x", role="admin")
        db.add(admin)
        await db.flush()
        olt = Olt(name=f"ds_{tag}", host="192.0.2.30", vendor="zte", model="C320",
                  cli_username="x", cli_password_enc=b"x", snmp_community_enc=b"x",
                  owner_id=admin.id, pon_port_count=16,
                  cli_port=40000 + int(tag, 16) % 10000)
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        db.add(pon)
        await db.flush()
        onus = []
        for i, (status, rx) in enumerate(specs, start=1):
            onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=i,
                      serial_number=f"DS{tag}{i}", status=status, rx_power_dbm=rx)
            db.add(onu)
            onus.append(onu)
        await db.flush()
        await db.commit()
    return admin, olt, pon, onus


async def _cleanup(admin, olt, pon, onus):
    async with SessionLocal() as db:
        await db.execute(delete(Onu).where(Onu.id.in_([o.id for o in onus])))
        await db.execute(delete(PonPort).where(PonPort.id == pon.id))
        await db.execute(delete(Olt).where(Olt.id == olt.id))
        await db.execute(delete(User).where(User.id == admin.id))
        await db.commit()


async def test_count_by_signal_matches_python_buckets_at_edges():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    # Nilai tepi tiap bucket: STRONG=-8, FAIR=-25, WEAK=-27, CRITICAL=-28.
    rx_values = [None, -7.9, -8.0, -8.1, -24.9, -25.0, -25.1,
                 -26.9, -27.0, -27.1, -27.9, -28.0, -28.1, -20.0]
    admin, olt, pon, onus = await _seed(tag, [("online", rx) for rx in rx_values])
    try:
        async with SessionLocal() as db:
            counts = await onu_repo.count_by_signal(db, scope_olt_ids(admin))
        expected = Counter(rx_bucket(rx) for rx in rx_values)
        for bucket in ("los", "critical", "weak", "fair", "good"):
            assert counts[bucket] == expected.get(bucket, 0), bucket
    finally:
        await _cleanup(admin, olt, pon, onus)


async def test_attention_onus_order_total_and_kinds():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    specs = [
        ("los", None),          # los, rx kosong
        ("los", -30.0),         # los menang atas critical
        ("offline", None),      # down
        ("dying_gasp", None),   # powerdown
        ("power_off", None),    # powerdown
        ("online", -30.0),      # critical
        ("online", -27.5),      # weak (bucket weak = -28 < rx < -27)
        ("online", -20.0),      # sehat: tidak masuk perhatian
        ("unknown", -20.0),     # unknown + rx sehat: tidak masuk
    ]
    admin, olt, pon, onus = await _seed(tag, specs)
    try:
        async with SessionLocal() as db:
            rows, total, by_kind = await onu_repo.attention_onus(
                db, scope_olt_ids(admin), limit=3)
            all_rows, total_all, _ = await onu_repo.attention_onus(
                db, scope_olt_ids(admin), limit=50)
        assert total == 7
        assert total_all == 7
        assert by_kind == {"los": 2, "down": 1, "powerdown": 2,
                           "critical": 1, "weak": 1}
        assert sum(by_kind.values()) == total
        # Urutan peringkat: los (rx terendah dulu, kosong terakhir), down,
        # powerdown, critical, weak.
        assert [r["kind"] for r in rows] == ["los", "los", "down"]
        assert rows[0]["rx_power_dbm"] == -30.0
        assert rows[1]["rx_power_dbm"] is None
        assert [r["kind"] for r in all_rows] == [
            "los", "los", "down", "powerdown", "powerdown", "critical", "weak"]
        for row in all_rows:
            assert row["status"] in VALID_STATUSES
            assert row["rx_power_dbm"] is None or isinstance(row["rx_power_dbm"], float)
    finally:
        await _cleanup(admin, olt, pon, onus)
