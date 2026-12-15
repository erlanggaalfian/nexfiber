"""Putaran 298 backend A/B — tes DB balapan dua sesi.

B298-1: cek scope/aktif OLT jalur tulis master berjalan tanpa
kunci baris OLT (TOCTOU): hapus/transfer/pencabutan akses OLT
bisa commit di antara cek dan tulis master. Perbaikan:
exists_active_share menahan baris OLT FOR SHARE sampai commit
tulis master; set_user_access mengunci baris OLT terdampak;
authorize menilai ulang scope sesudah kunci OLT terpegang.

B298-2: siklus splitter multi-node dari pasangan reparent
lepas (B induk C bersamaan D induk A atas A->B, C->D): kunci
pasangan (splitter, induk) tidak menyerialkan keduanya.
Perbaikan: kunci advisory reparent global sebelum kunci
baris + penelusuran leluhur populate_existing.

B298-3: update/delete ACL dan VoIP serta delete IP pool tanpa
kunci baris: PATCH yang kalah balapan dengan DELETE meledak
StaleDataError 500, DELETE menilai scope dari potret basi.
Perbaikan: _get_master_for_update FOR UPDATE +
populate_existing untuk semua jalur tulis master network.
"""

import asyncio
import uuid

import pytest
from sqlalchemy import delete, select, text
from sqlalchemy.orm.exc import StaleDataError

from app.core.db import SessionLocal, engine
from app.core.exceptions import NotFoundError, ValidationAppError
from app.models.activity_log import ActivityLog
from app.models.network_masters import IpPool, RemoteAcl, VoipProfile
from app.models.olt import Olt
from app.models.splitter import Splitter
from app.models.user import User
from app.models.zone import Zone
from app.schemas.master_data import SplitterCreate, SplitterUpdate
from app.schemas.network_masters import (
    IpPoolIn,
    IpPoolPatch,
    RemoteAclIn,
    RemoteAclPatch,
    VoipProfileIn,
    VoipProfilePatch,
)
from app.services import master_data_service, network_master_service


async def _require_db():
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception:
        pytest.skip("Postgres is not terjangkau")


def _tag():
    return uuid.uuid4().hex[:8]


def _user(tag, suffix, role="admin"):
    return User(username=f"t298{suffix}_{tag}", full_name=tag,
                password_hash="x", role=role)


def _olt(tag, owner_id, suffix=""):
    return Olt(name=f"t298{suffix}_{tag}", host="192.0.2.62", vendor="zte",
               model="C320", cli_username="x", cli_password_enc=b"x",
               snmp_community_enc=b"x", owner_id=owner_id,
               cli_port=26000 + (int(tag, 16)
                                 + sum(map(ord, suffix)) * 977) % 8000,
               pon_port_count=2, max_onu_per_port=128)


async def _cleanup(user_ids=(), olt_ids=(), zone_ids=(), splitter_ids=()):
    async with SessionLocal() as db:
        if user_ids:
            await db.execute(delete(ActivityLog).where(
                ActivityLog.user_id.in_(list(user_ids))))
        if olt_ids:
            await db.execute(delete(RemoteAcl).where(
                RemoteAcl.olt_id.in_(list(olt_ids))))
            await db.execute(delete(VoipProfile).where(
                VoipProfile.olt_id.in_(list(olt_ids))))
            await db.execute(delete(IpPool).where(
                IpPool.olt_id.in_(list(olt_ids))))
        if splitter_ids:
            await db.execute(delete(Splitter).where(
                Splitter.id.in_(list(splitter_ids))))
        if zone_ids:
            await db.execute(delete(Zone).where(
                Zone.id.in_(list(zone_ids))))
        if olt_ids:
            await db.execute(delete(Olt).where(
                Olt.id.in_(list(olt_ids))))
        if user_ids:
            await db.execute(delete(User).where(
                User.id.in_(list(user_ids))))
        await db.commit()


async def _base(tag):
    """Dua Admin + satu OLT Admin pertama."""
    async with SessionLocal() as db:
        a, b = _user(tag, "a"), _user(tag, "b")
        db.add_all([a, b])
        await db.flush()
        olt = _olt(tag, a.id)
        db.add(olt)
        await db.flush()
        ids = (a.id, b.id, olt.id)
        await db.commit()
        return ids


async def test_b298_1_tulis_master_menahan_transfer_olt(monkeypatch):
    await _require_db()
    tag = _tag()
    a_id, b_id, olt_id = await _base(tag)
    try:
        # Jeda sesudah cek scope, sebelum INSERT: jendela
        # TOCTOU yang sebenarnya. (Sesudah flush, kunci KEY
        # SHARE FK kebetulan menahan transfer bahkan di kode
        # lama, jadi jeda di log_activity tidak membedakan.)
        entered = asyncio.Event()
        release = asyncio.Event()
        real_scope = network_master_service._check_olt_scope

        async def _paused_scope(db, olt_id_arg, user):
            await real_scope(db, olt_id_arg, user)
            entered.set()
            await release.wait()

        monkeypatch.setattr(network_master_service, "_check_olt_scope",
                            _paused_scope)

        async def _create_acl():
            async with SessionLocal() as db:
                user = await db.get(User, a_id)
                return await network_master_service.create_acl(
                    db, RemoteAclIn(name=f"ACL {tag}", cidr="10.0.0.0/24",
                                    olt_id=olt_id), user)

        async def _transfer():
            async with SessionLocal() as db:
                olt = await db.scalar(
                    select(Olt).where(Olt.id == olt_id).with_for_update()
                    .execution_options(populate_existing=True))
                olt.owner_id = b_id
                await db.commit()

        create_task = asyncio.create_task(_create_acl())
        await asyncio.wait_for(entered.wait(), 5)
        transfer_task = asyncio.create_task(_transfer())
        # Transfer harus menunggu kunci FOR SHARE tulis master.
        # Pada kode lama transfer commit di tengah tulis ACL.
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(asyncio.shield(transfer_task), 0.7)
        release.set()
        await create_task
        await transfer_task

        async with SessionLocal() as db:
            olt = await db.get(Olt, olt_id)
            assert olt.owner_id == b_id
            acl = await db.scalar(select(RemoteAcl).where(
                RemoteAcl.olt_id == olt_id))
            assert acl is not None  # lahir sah sebelum transfer

        # Sesudah transfer, Admin lama tidak bisa lagi menulis
        # master ke OLT itu (di luar cakupan = 404).
        async with SessionLocal() as db:
            user = await db.get(User, a_id)
            with pytest.raises(NotFoundError):
                await network_master_service.create_acl(
                    db, RemoteAclIn(name=f"ACL2 {tag}", cidr="10.0.1.0/24",
                                    olt_id=olt_id), user)
    finally:
        await _cleanup(user_ids=[a_id, b_id], olt_ids=[olt_id])


async def test_b298_2_siklus_splitter_multi_node_ditolak(monkeypatch):
    await _require_db()
    tag = _tag()
    a_id, b_id, olt_id = await _base(tag)
    splitter_ids = []
    zone_id = None
    try:
        async with SessionLocal() as db:
            zone = Zone(owner_id=a_id, name=f"Zone {tag}")
            db.add(zone)
            await db.flush()
            zone_id = zone.id
            await db.commit()

        async def _make(name, parent_id=None):
            async with SessionLocal() as db:
                user = await db.get(User, a_id)
                out = await master_data_service.create_splitter(
                    db, SplitterCreate(name=name, type="odc", ratio="1:8",
                                       zone_id=zone_id,
                                       parent_id=parent_id), user)
                return out.id

        sp_b = await _make(f"B {tag}")
        sp_a = await _make(f"A {tag}", parent_id=sp_b)
        sp_d = await _make(f"D {tag}")
        sp_c = await _make(f"C {tag}", parent_id=sp_d)
        splitter_ids = [sp_a, sp_b, sp_c, sp_d]

        # Kedua reparent diselaraskan di pintu _check_refs:
        # pada kode lama keduanya masuk dan menilai rantai
        # lama; pada kode baru kunci advisory menahan yang
        # kedua sebelum _check_refs, jadi yang pertama lolos
        # sesudah tenggat dan yang kedua menilai rantai baru.
        both_inside = asyncio.Event()
        entries = 0
        real_check = master_data_service._check_refs

        async def _gated_check(db, values, user, splitter_id,
                               current=None):
            nonlocal entries
            entries += 1
            if entries >= 2:
                both_inside.set()
            try:
                await asyncio.wait_for(both_inside.wait(), 1.5)
            except TimeoutError:
                pass
            return await real_check(db, values, user, splitter_id,
                                    current=current)

        monkeypatch.setattr(master_data_service, "_check_refs",
                            _gated_check)

        async def _reparent(splitter_id, parent_id):
            async with SessionLocal() as db:
                user = await db.get(User, a_id)
                return await master_data_service.update_splitter(
                    db, splitter_id, SplitterUpdate(parent_id=parent_id),
                    user)

        results = await asyncio.gather(
            _reparent(sp_b, sp_c), _reparent(sp_d, sp_a),
            return_exceptions=True)
        failures = [r for r in results if isinstance(r, Exception)]
        assert len(failures) == 1, results
        assert isinstance(failures[0], ValidationAppError), failures
        assert "cycle" in str(failures[0])

        async with SessionLocal() as db:
            parents = {s.id: s.parent_id for s in (await db.execute(
                select(Splitter).where(
                    Splitter.id.in_(splitter_ids)))).scalars()}
            for start in splitter_ids:
                seen = set()
                node = start
                while parents.get(node) is not None:
                    assert node not in seen, f"cycle at {node}"
                    seen.add(node)
                    node = parents[node]
    finally:
        await _cleanup(user_ids=[a_id, b_id], olt_ids=[olt_id],
                       zone_ids=[zone_id] if zone_id else [],
                       splitter_ids=splitter_ids)


async def test_b298_3_update_acl_kalah_hapus_tidak_500(monkeypatch):
    await _require_db()
    tag = _tag()
    a_id, b_id, olt_id = await _base(tag)
    try:
        async with SessionLocal() as db:
            user = await db.get(User, a_id)
            acl = await network_master_service.create_acl(
                db, RemoteAclIn(name=f"ACL {tag}", cidr="10.0.0.0/24",
                                olt_id=olt_id), user)
            acl_id = acl.id

        entered = asyncio.Event()
        release = asyncio.Event()
        real_scope = network_master_service._check_olt_scope
        paused = False

        async def _paused_scope(db, olt_id_arg, user):
            nonlocal paused
            if not paused:
                paused = True
                entered.set()
                await release.wait()
            return await real_scope(db, olt_id_arg, user)

        monkeypatch.setattr(network_master_service, "_check_olt_scope",
                            _paused_scope)

        async def _update():
            async with SessionLocal() as db:
                user = await db.get(User, a_id)
                return await network_master_service.update_acl(
                    db, acl_id, RemoteAclPatch(note="baru"), user)

        async def _delete():
            async with SessionLocal() as db:
                user = await db.get(User, a_id)
                return await network_master_service.delete_acl(
                    db, acl_id, user)

        update_task = asyncio.create_task(_update())
        await asyncio.wait_for(entered.wait(), 5)
        delete_task = asyncio.create_task(_delete())
        await asyncio.sleep(0.7)
        release.set()
        # Kode lama: hapus commit di tengah update, flush
        # update meledak StaleDataError (500). Kode baru:
        # update memegang kunci baris, hapus menunggu lalu
        # menghapus baris hasil update.
        try:
            await update_task
        except StaleDataError as exc:
            pytest.fail(f"update meledak StaleDataError: {exc}")
        await delete_task
        async with SessionLocal() as db:
            assert await db.get(RemoteAcl, acl_id) is None
    finally:
        await _cleanup(user_ids=[a_id, b_id], olt_ids=[olt_id])


async def test_b298_3_update_voip_kalah_hapus_tidak_500(monkeypatch):
    await _require_db()
    tag = _tag()
    a_id, b_id, olt_id = await _base(tag)
    try:
        async with SessionLocal() as db:
            user = await db.get(User, a_id)
            prof = await network_master_service.create_voip_profile(
                db, VoipProfileIn(name=f"VoIP {tag}",
                                  sip_server="sip.example.test",
                                  codecs=["G.711"], olt_id=olt_id), user)
            prof_id = prof.id

        entered = asyncio.Event()
        release = asyncio.Event()
        real_scope = network_master_service._check_olt_scope
        paused = False

        async def _paused_scope(db, olt_id_arg, user):
            nonlocal paused
            if not paused:
                paused = True
                entered.set()
                await release.wait()
            return await real_scope(db, olt_id_arg, user)

        monkeypatch.setattr(network_master_service, "_check_olt_scope",
                            _paused_scope)

        async def _update():
            async with SessionLocal() as db:
                user = await db.get(User, a_id)
                return await network_master_service.update_voip_profile(
                    db, prof_id, VoipProfilePatch(sip_port=5061), user)

        async def _delete():
            async with SessionLocal() as db:
                user = await db.get(User, a_id)
                return await network_master_service.delete_voip_profile(
                    db, prof_id, user)

        update_task = asyncio.create_task(_update())
        await asyncio.wait_for(entered.wait(), 5)
        delete_task = asyncio.create_task(_delete())
        await asyncio.sleep(0.7)
        release.set()
        try:
            await update_task
        except StaleDataError as exc:
            pytest.fail(f"update meledak StaleDataError: {exc}")
        await delete_task
        async with SessionLocal() as db:
            assert await db.get(VoipProfile, prof_id) is None
    finally:
        await _cleanup(user_ids=[a_id, b_id], olt_ids=[olt_id])


async def test_b298_3_hapus_pool_tidak_menghapus_pool_berpindah(monkeypatch):
    await _require_db()
    tag = _tag()
    a_id, b_id, olt_id = await _base(tag)
    olt2_id = None
    try:
        async with SessionLocal() as db:
            olt2 = _olt(tag, a_id, "2")
            db.add(olt2)
            await db.flush()
            olt2_id = olt2.id
            await db.commit()
        async with SessionLocal() as db:
            user = await db.get(User, a_id)
            pool = await network_master_service.create_ip_pool(
                db, IpPoolIn(name=f"Pool {tag}", cidr="10.9.0.0/24",
                             olt_id=olt_id), user)
            pool_id = pool.id

        entered = asyncio.Event()
        release = asyncio.Event()
        real_write = network_master_service._check_master_write
        paused = False

        async def _paused_write(db, olt_id_arg, user, **kwargs):
            nonlocal paused
            if not paused:
                paused = True
                entered.set()
                await release.wait()
            return await real_write(db, olt_id_arg, user, **kwargs)

        monkeypatch.setattr(network_master_service, "_check_master_write",
                            _paused_write)

        async def _delete():
            async with SessionLocal() as db:
                user = await db.get(User, a_id)
                return await network_master_service.delete_ip_pool(
                    db, pool_id, user)

        async def _move():
            async with SessionLocal() as db:
                user = await db.get(User, a_id)
                return await network_master_service.update_ip_pool(
                    db, pool_id, IpPoolPatch(olt_id=olt2_id), user)

        delete_task = asyncio.create_task(_delete())
        await asyncio.wait_for(entered.wait(), 5)
        move_task = asyncio.create_task(_move())
        await asyncio.sleep(0.7)
        release.set()
        await delete_task
        # Kode lama: pindah commit di tengah hapus, lalu hapus
        # menghapus pool yang sudah milik OLT lain. Kode baru:
        # hapus memegang kunci baris, pindah menunggu lalu 404.
        with pytest.raises(NotFoundError):
            await move_task
        async with SessionLocal() as db:
            assert await db.get(IpPool, pool_id) is None
    finally:
        await _cleanup(user_ids=[a_id, b_id],
                       olt_ids=[x for x in (olt_id, olt2_id) if x])
