"""Putaran 241 backend (rotasi A API + B lapisan data) — tes.

A241-1: oracle keberadaan user_id di GET /api/logs. Gerbang
        putaran 163 menjawab 404 only bila baris users tidak
        pernah ada; pengguna nyata yang seluruh lognya di luar
        scope OLT pemanggil menjawab 200 kosong. Pemanggil
        peran user/admin dengan begitu bisa memetakan id
        pengguna mana yang pernah ada (termasuk ter-soft-delete)
        di tenant lain only dari beda 404/200, padahal daftar
        pengguna tenant lain is not pernah ia lihat. Perbaikan:
        keberadaan diValue di dalam semesta log pemanggil —
        dirinya sendiri, aktor yang punya log on OLT dalam
        scope, or (Superadmin, scope tak terbatas) pengguna
        mana pun yang pernah ada. Di luar itu 404 yang sama
        dengan id hantu.

B241-1 (sisa B238-4): invarian numerik histori/rollup traffic
        dan bentuk JSONB onus tanpa penegak DB: n_a/n_b >= 0,
        sum NULL tepat bila n = 0, sum traffic >= 0, keselarasan
        bucket 30/240-minute time limit ke epoch, octet/bps >= 0, pasangan
        slot/port, service_vlan_ids array bilangan bulat
        1..4094, port_configs objek. Produksi terverifikasi
        0 pelanggaran 2026-12-09 sebelum migrasi. Migrasi
        e2130a000045.

B241-2 (sisa B238-5, sebagian): FK gabungan
        onus(pon_port_id, olt_id) -> pon_ports(id, olt_id):
        ONU cannot be menunjuk PON belongs to OLT lain. FK gabungan
        vlan/profil/splitter TIDAK dipasang: baris global
        (olt_id NULL) sah dipakai lintas OLT dan splitter
        manual ber-olt_id NULL, jadi FK gabungan polos akan
        menolak pemakaian sah; penegaknya butuh trigger.
"""

import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import delete, select, text
from sqlalchemy.exc import IntegrityError

from app.core.db import SessionLocal, engine
from app.core.exceptions import NotFoundError
from app.models.activity_log import ActivityLog
from app.models.olt import Olt, PonPort
from app.models.onu import (Onu, OnuGraphRollup, OnuGraphRollupCoarse,
                            OnuTrafficHistory)
from app.models.user import User
from app.services import activity_log_service


async def _require_db():
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception:
        pytest.skip("Postgres is not terjangkau")


def _tag():
    return uuid.uuid4().hex[:8]


def _olt(tag, owner_id, suffix):
    return Olt(name=f"t241{suffix}_{tag}", host="192.0.2.65", vendor="zte",
               model="C320", cli_username="x", cli_password_enc=b"x",
               snmp_community_enc=b"x", owner_id=owner_id,
               cli_port=29000 + int(tag, 16) % 3000
               + (3000 if suffix == "b" else 0),
               pon_port_count=1, max_onu_per_port=128)


async def _seed_two_tenants(tag):
    async with SessionLocal() as db:
        adm_a = User(username=f"t241a_{tag}", full_name=tag,
                     password_hash="x", role="admin")
        adm_b = User(username=f"t241b_{tag}", full_name=tag,
                     password_hash="x", role="admin")
        db.add_all([adm_a, adm_b])
        await db.flush()
        user_a = User(username=f"t241ua_{tag}", full_name=tag,
                      password_hash="x", role="user", admin_id=adm_a.id)
        db.add(user_a)
        await db.flush()
        olt_a = _olt(tag, adm_a.id, "a")
        olt_b = _olt(tag, adm_b.id, "b")
        db.add_all([olt_a, olt_b])
        await db.flush()
        pon_a = PonPort(olt_id=olt_a.id, slot=1, port=1)
        pon_b = PonPort(olt_id=olt_b.id, slot=1, port=1)
        db.add_all([pon_a, pon_b])
        await db.flush()
        onu_a = Onu(olt_id=olt_a.id, pon_port_id=pon_a.id,
                    serial_number=f"T241{tag}A".upper()[:50],
                    onu_index=1, status="online",
                    config_state="success", config_method="omci")
        db.add(onu_a)
        await db.flush()
        now = datetime.now(UTC)
        # Aktor tenant A (user_a) beraksi di OLT A; adm_b hanya
        # beraksi di OLT B. Pemanggil adm_a tidak boleh bisa
        # membedakan adm_b dari id hantu lewat filter user_id.
        db.add_all([
            ActivityLog(created_at=now, action="olt.update",
                        entity_type="olt", entity_id=str(olt_a.id),
                        success=True, user_id=user_a.id,
                        olt_id=olt_a.id),
            ActivityLog(created_at=now, action="olt.update",
                        entity_type="olt", entity_id=str(olt_b.id),
                        success=True, user_id=adm_b.id,
                        olt_id=olt_b.id),
        ])
        await db.commit()
        return dict(adm_a=adm_a.id, adm_b=adm_b.id, user_a=user_a.id,
                    olt_a=olt_a.id, olt_b=olt_b.id, pon_a=pon_a.id,
                    pon_b=pon_b.id, onu_a=onu_a.id)


async def _cleanup(ids):
    async with SessionLocal() as db:
        await db.execute(delete(OnuTrafficHistory).where(
            OnuTrafficHistory.onu_id == ids["onu_a"]))
        await db.execute(delete(OnuGraphRollup).where(
            OnuGraphRollup.onu_id == ids["onu_a"]))
        await db.execute(delete(OnuGraphRollupCoarse).where(
            OnuGraphRollupCoarse.onu_id == ids["onu_a"]))
        await db.execute(delete(ActivityLog).where(
            ActivityLog.olt_id.in_([ids["olt_a"], ids["olt_b"]])))
        await db.execute(delete(Onu).where(
            Onu.olt_id.in_([ids["olt_a"], ids["olt_b"]])))
        await db.execute(delete(PonPort).where(
            PonPort.olt_id.in_([ids["olt_a"], ids["olt_b"]])))
        await db.execute(delete(Olt).where(
            Olt.id.in_([ids["olt_a"], ids["olt_b"]])))
        await db.execute(delete(ActivityLog).where(ActivityLog.user_id.in_(
            [ids["adm_a"], ids["adm_b"], ids["user_a"]])))
        await db.execute(delete(User).where(User.id == ids["user_a"]))
        await db.execute(delete(User).where(User.id.in_(
            [ids["adm_a"], ids["adm_b"]])))
        await db.commit()


async def _search(db, viewer_id, user_id):
    viewer = await db.get(User, viewer_id)
    return await activity_log_service.search_logs(
        db, viewer, q=None, olt_id=None, user_id=user_id,
        category=None, since=None, until=None, page=1, size=10)


# --- A241-1: oracle user_id Logs ---------------------------------------

@pytest.mark.asyncio
async def test_a2411_logs_user_id_outside_scope_is_404_like_ghost():
    await _require_db()
    ids = await _seed_two_tenants(_tag())
    try:
        async with SessionLocal() as db:
            # adm_b nyata, tetapi seluruh lognya di OLT tenant B:
            # bagi adm_a ia harus tak terbedakan dari id hantu.
            with pytest.raises(NotFoundError):
                await _search(db, ids["adm_a"], ids["adm_b"])
            with pytest.raises(NotFoundError):
                await _search(db, ids["adm_a"], 999_999_999)
            # Aktor dengan log di OLT dalam scope tetap sah.
            page = await _search(db, ids["adm_a"], ids["user_a"])
            assert page.total == 1
            # Dirinya sendiri selalu sah difilter.
            page = await _search(db, ids["adm_a"], ids["adm_a"])
            assert page.total == 0
        async with SessionLocal() as db:
            # Superadmin (scope tak terbatas) mempertahankan
            # perilaku putaran 163: pengguna nyata lolos,
            # id hantu 404.
            sup = User(username=f"t241s_{_tag()}", full_name="s",
                       password_hash="x", role="superadmin")
            db.add(sup)
            await db.commit()
            sup_id = sup.id
        try:
            async with SessionLocal() as db:
                page = await _search(db, sup_id, ids["adm_b"])
                assert page.total == 1
                with pytest.raises(NotFoundError):
                    await _search(db, sup_id, 999_999_999)
        finally:
            async with SessionLocal() as db:
                await db.execute(delete(User).where(User.id == sup_id))
                await db.commit()
    finally:
        await _cleanup(ids)


# --- B241-1: invarian histori/rollup + JSONB ditegakkan DB --------------

def _hist(onu_id, **kw):
    base = dict(onu_id=onu_id, in_octets=100, out_octets=50,
                in_bps=800, out_bps=400,
                sampled_at=datetime(2026, 12, 9, 0, 0, tzinfo=UTC),
                slot=1, port=1, onu_index=1)
    base.update(kw)
    return OnuTrafficHistory(**base)


def _rollup(onu_id, **kw):
    base = dict(onu_id=onu_id, kind="traffic",
                hour_start=datetime(2026, 12, 9, 0, 30, tzinfo=UTC),
                slot=1, port=1, sum_a=100, n_a=1, sum_b=50, n_b=1)
    base.update(kw)
    return OnuGraphRollup(**base)


def _coarse(onu_id, **kw):
    base = dict(onu_id=onu_id, kind="traffic",
                bucket_start=datetime(2026, 12, 9, 4, 0, tzinfo=UTC),
                slot=1, port=1, sum_a=100, n_a=1, sum_b=50, n_b=1)
    base.update(kw)
    return OnuGraphRollupCoarse(**base)


@pytest.mark.asyncio
async def test_b2411_db_rejects_broken_rollup_history_invariants():
    await _require_db()
    ids = await _seed_two_tenants(_tag())
    onu_id = ids["onu_a"]
    bad = [
        _hist(onu_id, in_octets=-1),
        _hist(onu_id, out_bps=-5),
        _hist(onu_id, slot=1, port=None),
        _hist(onu_id, slot=0),
        _rollup(onu_id, n_a=-1),
        _rollup(onu_id, n_a=0, sum_a=5),
        _rollup(onu_id, n_b=2, sum_b=None),
        _rollup(onu_id, sum_a=-1),
        _rollup(onu_id, hour_start=datetime(2026, 12, 9, 0, 15,
                                            tzinfo=UTC)),
        _coarse(onu_id, bucket_start=datetime(2026, 12, 9, 1, 0,
                                              tzinfo=UTC)),
        _coarse(onu_id, n_b=-1),
    ]
    try:
        for row in bad:
            async with SessionLocal() as db:
                db.add(row)
                with pytest.raises(IntegrityError):
                    await db.flush()
                await db.rollback()
        # Bentuk JSONB onus: service_vlan_ids array bilangan
        # bulat 1..4094, port_configs objek.
        for field, value in [("service_vlan_ids", ["100"]),
                             ("service_vlan_ids", [5000]),
                             ("service_vlan_ids", [1.5]),
                             ("service_vlan_ids", {"vlan": 100}),
                             ("service_port_indices", [0]),
                             ("service_port_indices", ["1"]),
                             ("port_configs", [])]:
            async with SessionLocal() as db:
                onu = await db.get(Onu, onu_id)
                setattr(onu, field, value)
                with pytest.raises(IntegrityError):
                    await db.flush()
                await db.rollback()
        # Baris sah tetap masuk: bps 0, rollup signal ber-sum
        # negatif (dBm), bucket n=0 ber-sum NULL.
        async with SessionLocal() as db:
            db.add(_hist(onu_id, in_bps=0, out_bps=0))
            db.add(_rollup(onu_id, kind="signal", slot=None, port=None,
                           sum_a=-23.5, n_a=1, sum_b=None, n_b=0))
            db.add(_coarse(onu_id))
            onu = await db.get(Onu, onu_id)
            onu.service_vlan_ids = [100, 200]
            onu.service_port_indices = [1, 3]
            onu.port_configs = {"eth": {}}
            await db.commit()
        # Menulis None menyimpan SQL NULL, bukan JSON 'null'
        # (none_as_null): jalur hapus konfigurasi tidak lagi
        # meninggalkan representasi kosong kedua.
        async with SessionLocal() as db:
            onu = await db.get(Onu, onu_id)
            onu.service_vlan_ids = None
            onu.service_port_indices = None
            onu.port_configs = None
            await db.commit()
            row = (await db.execute(text(
                "SELECT service_vlan_ids IS NULL, "
                "service_port_indices IS NULL, port_configs IS NULL "
                "FROM onus WHERE id = :i"), {"i": onu_id})).one()
            assert tuple(row) == (True, True, True)
    finally:
        await _cleanup(ids)


# --- B241-2: FK gabungan PON-OLT -----------------------------------------

@pytest.mark.asyncio
async def test_b2412_onu_cannot_point_at_other_olts_pon_port():
    await _require_db()
    ids = await _seed_two_tenants(_tag())
    try:
        async with SessionLocal() as db:
            db.add(Onu(olt_id=ids["olt_b"], pon_port_id=ids["pon_a"],
                       serial_number=f"T241X{_tag()}".upper()[:50],
                       onu_index=2, status="online",
                       config_state="success", config_method="omci"))
            with pytest.raises(IntegrityError):
                await db.flush()
            await db.rollback()
        async with SessionLocal() as db:
            # Pasangan yang benar tetap sah.
            db.add(Onu(olt_id=ids["olt_b"], pon_port_id=ids["pon_b"],
                       serial_number=f"T241Y{_tag()}".upper()[:50],
                       onu_index=2, status="online",
                       config_state="success", config_method="omci"))
            await db.commit()
            n = await db.scalar(select(Onu.id).where(
                Onu.olt_id == ids["olt_b"]))
            assert n is not None
    finally:
        await _cleanup(ids)
