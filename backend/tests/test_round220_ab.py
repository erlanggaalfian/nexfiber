"""Putaran 220 (rotasi A API + B lapisan data) — tes.

A220-1: promosi Admin beranak ke Superadmin lolos tanpa penjaga.
Anak tetap admin_id menunjuk Superadmin, padahal _parent_id
mewajibkan induk berperan Admin aktif; scope anak (owner_of =
admin_id) lalu ikut membuka setiap OLT milik Superadmin itu.
Perbaikan: promosi Admin->Superadmin dengan anak aktif ditolak
409 (sejajar demote ke User), dan _parent_active meValue induk
dengan definisi yang sama seperti _parent_id (baris ada, tidak
terhapus, berperan Admin, aktif) supaya keadaan warisan promosi
lama cannot be diaktifkan kembali.

A220-2/B220-1: filter mode WAN/ONU Configured melewatkan baris
mode "" (string kosong). Detail ONU (_apply_mode_defaults)
membaca None DAN "" sebagai default efektif yang sama
(routing/webpage), dan filter tipe ONU "none" sudah mencakup
"", tetapi filter mode only IS NULL: ONU ber-wan_mode "" yang
detailnya tampil webpage/default is not muncul on filter
webpage maupun none. Perbaikan: bentuk kosong kolom mode teks
adalah IS NULL OR = '' (admin_state kolom ENUM tetap IS NULL
saja, perbandingan "" di sana meledak 22P02).
"""

import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, select, text
from sqlalchemy.dialects import postgresql

from app.core.db import SessionLocal, engine
from app.core.exceptions import ConflictError
from app.models.activity_log import ActivityLog
from app.models.olt import Olt, PonPort
from app.models.onu import Onu, OnuSignalHistory
from app.models.user import User
from app.repositories import onu_repo
from app.schemas.user import UserUpdate
from app.services import user_service


# --- A220-2: bentuk SQL filter mode (tanpa DB) -------------------------

def _mode_sql(**kwargs):
    stmt = onu_repo._apply_filters(
        select(Onu.id), q=None, olt_id=None, pon_port_id=None,
        state=None, download_speed_profile_id=None,
        upload_speed_profile_id=None, **kwargs)
    return str(stmt.compile(dialect=postgresql.dialect(),
                            compile_kwargs={"literal_binds": True}))


def test_a2202_wan_default_filter_covers_empty_string():
    sql = _mode_sql(wan_modes=["webpage"])
    assert "onus.wan_mode IS NULL" in sql
    assert "onus.wan_mode = ''" in sql


def test_a2202_onu_none_filter_covers_empty_string():
    sql = _mode_sql(onu_modes=["none"])
    assert "onus.onu_mode IS NULL" in sql
    assert "onus.onu_mode = ''" in sql


def test_a2202_admin_state_none_stays_null_only():
    # Kolom ENUM: perbandingan '' meledak 22P02 di Postgres.
    sql = _mode_sql(admin_states=["none"])
    assert "onus.admin_state IS NULL" in sql
    assert "admin_state = ''" not in sql


def test_a2202_non_default_mode_filter_unchanged():
    sql = _mode_sql(wan_modes=["pppoe"])
    assert "onus.wan_mode IN ('pppoe')" in sql
    assert "wan_mode IS NULL" not in sql
    assert "wan_mode = ''" not in sql


# --- A220-1: _parent_active cermin _parent_id (tanpa DB) ---------------

class _LockDb:
    """db palsu for lock_user: execute(...).scalar_one_or_none()."""

    def __init__(self, parent):
        self._parent = parent

    async def execute(self, stmt):
        parent = self._parent

        class _Result:
            def scalar_one_or_none(self):
                return parent

        return _Result()


def _child():
    return SimpleNamespace(id=9, role="user", admin_id=3)


async def test_a2201_parent_active_rejects_superadmin_parent():
    parent = SimpleNamespace(id=3, role="superadmin", is_active=True,
                             deleted_at=None)
    with pytest.raises(ConflictError):
        await user_service._parent_active(_LockDb(parent), _child())


async def test_a2201_parent_active_rejects_missing_parent():
    with pytest.raises(ConflictError):
        await user_service._parent_active(_LockDb(None), _child())


async def test_a2201_parent_active_accepts_active_admin():
    parent = SimpleNamespace(id=3, role="admin", is_active=True,
                             deleted_at=None)
    await user_service._parent_active(_LockDb(parent), _child())


# --- DB: promosi beranak + filter mode atas baris nyata ----------------

async def _require_db():
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception:
        pytest.skip("Postgres is not terjangkau")


def _tag():
    return uuid.uuid4().hex[:8]


def _user(tag, suffix, role="admin", admin_id=None):
    return User(username=f"t220{suffix}_{tag}", full_name=tag,
                password_hash="x", role=role, admin_id=admin_id)


async def _cleanup(user_ids=(), olt_ids=()):
    # Helper terpusat aman-FK (putaran 240 F).
    from conftest import purge_test_graph

    await purge_test_graph(olt_ids=list(olt_ids), user_ids=list(user_ids))


async def test_a2201_promote_admin_with_children_conflict():
    await _require_db()
    tag = _tag()
    async with SessionLocal() as db:
        root = _user(tag, "r", role="superadmin")
        admin = _user(tag, "a")
        db.add_all([root, admin])
        await db.flush()
        child = _user(tag, "c", role="user", admin_id=admin.id)
        solo = _user(tag, "s")
        db.add_all([child, solo])
        await db.commit()
        ids = (root.id, admin.id, child.id, solo.id)
    try:
        async with SessionLocal() as db:
            actor = await db.get(User, ids[0])
            with pytest.raises(ConflictError):
                await user_service.update_user(
                    db, ids[1], UserUpdate(role="superadmin"), actor)
            await db.rollback()
        async with SessionLocal() as db:
            target = await db.get(User, ids[1])
            assert target.role == "admin"
            # Kontrol: Admin tanpa anak tetap bisa dipromosikan.
            actor = await db.get(User, ids[0])
            out = await user_service.update_user(
                db, ids[3], UserUpdate(role="superadmin"), actor)
            assert out.role == "superadmin"
    finally:
        await _cleanup(user_ids=ids)


async def test_a2202_mode_filter_matches_empty_string_rows():
    await _require_db()
    tag = _tag()
    async with SessionLocal() as db:
        admin = _user(tag, "a")
        db.add(admin)
        await db.flush()
        olt = Olt(name=f"t220_{tag}", host="192.0.2.62", vendor="zte",
                  model="C320", cli_username="x", cli_password_enc=b"x",
                  snmp_community_enc=b"x", owner_id=admin.id,
                  cli_port=27000 + int(tag, 16) % 8000,
                  pon_port_count=2, max_onu_per_port=128)
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        db.add(pon)
        await db.flush()
        # Baris "" tidak lagi bisa ditanam: CHECK ck_onus_onu_mode
        # / ck_onus_wan_mode (migrasi 033, putaran 181) menolaknya
        # di DB, jadi bentuk "belum terisi" yang sah di DB kini
        # hanya NULL. Cabang "" pada filter tetap diuji tes unit
        # murni di atas (putaran 240 F).
        empty = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                    serial_number=f"T220{tag}A", wan_mode=None, onu_mode=None)
        null_mode = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=2,
                        serial_number=f"T220{tag}B",
                        wan_mode=None, onu_mode=None)
        pppoe = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=3,
                    serial_number=f"T220{tag}C",
                    wan_mode="pppoe", onu_mode="routing")
        db.add_all([empty, null_mode, pppoe])
        await db.commit()
        ids = SimpleNamespace(admin=admin.id, olt=olt.id,
                              empty=empty.id, null_mode=null_mode.id,
                              pppoe=pppoe.id)
    try:
        async with SessionLocal() as db:
            actor = await db.get(User, ids.admin)
            from app.services import onu_service

            async def _ids(**kw):
                rows, _total = await onu_service.search_onus(
                    db, actor, q=None, sort="serial", page=1, size=50,
                    **kw)
                return {r.id for r in rows}

            # Default efektif webpage mencakup NULL, bukan pppoe.
            assert await _ids(wan_modes=["webpage"]) == {
                ids.empty, ids.null_mode}
            # "none" = belum terisi: NULL.
            assert await _ids(wan_modes=["none"]) == {
                ids.empty, ids.null_mode}
            assert await _ids(onu_modes=["routing"]) == {
                ids.empty, ids.null_mode, ids.pppoe}
            assert await _ids(wan_modes=["pppoe"]) == {ids.pppoe}
    finally:
        await _cleanup(user_ids=(ids.admin,), olt_ids=(ids.olt,))
