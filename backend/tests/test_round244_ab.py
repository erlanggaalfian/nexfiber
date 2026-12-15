"""Putaran 244 backend (rotasi A API + B lapisan data) — tes.

B244 (sisa B238-5): pasangan master per-OLT/global untuk
        vlan/profil/splitter dan peran target users.admin_id
        only dijaga sebagian jalur service; DB sendiri
        menerima ONU yang menunjuk VLAN/profil/splitter milik
        OLT lain, master global yang disempitkan menjadi
        per-OLT selagi ONU asing merujuknya, of splitter ber-PON
        OLT lain or tanpa OLT, induk of splitter lintas OLT
        or dirinya sendiri, dan admin_id menunjuk pengguna
        berperan user or induk terhapus. Migrasi
        e2130a000047 memasang trigger pasangan + penyempitan,
        FK gabungan PON splitter, dan trigger induk admin.
        Produksi 0 pelanggaran on semua invarian itu
        (probe baca-saja 2026-12-09).

A diaudit tanpa temuan baru on putaran ini: filter id
        eksplisit jobs/graph-data/logs/pending/VLAN/profil/
        splitter/pool/ACL semuanya sudah meValue keberadaan
        di dalam scope (404 luar cakupan), meneruskan pola
        putaran 108/117/163/241.
"""

import uuid

import pytest
from sqlalchemy import delete, select, text, update
from sqlalchemy.exc import IntegrityError

from app.core.db import SessionLocal, engine
from app.models.olt import Olt, PonPort
from app.models.onu import Onu
from app.models.speed_profile import SpeedProfile
from app.models.splitter import Splitter
from app.models.user import User
from app.models.vlan import Vlan


async def _require_db():
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception:
        pytest.skip("Postgres is not terjangkau")


def _tag():
    return uuid.uuid4().hex[:8]


def _olt(tag, owner_id, suffix):
    return Olt(name=f"t244{suffix}_{tag}", host="192.0.2.65", vendor="zte",
               model="C320", cli_username="x", cli_password_enc=b"x",
               snmp_community_enc=b"x", owner_id=owner_id,
               cli_port=29000 + int(tag, 16) % 3000
               + (3000 if suffix == "b" else 0),
               pon_port_count=1, max_onu_per_port=128)


def _onu(tag, olt_id, pon_id, index, **kw):
    return Onu(olt_id=olt_id, pon_port_id=pon_id,
               serial_number=f"T244{tag}{index}".upper()[:50],
               onu_index=index, status="online",
               config_state="success", config_method="omci", **kw)


async def _seed(tag):
    async with SessionLocal() as db:
        adm = User(username=f"t244adm_{tag}", full_name=tag,
                   password_hash="x", role="admin")
        db.add(adm)
        await db.flush()
        olt_a = _olt(tag, adm.id, "a")
        olt_b = _olt(tag, adm.id, "b")
        db.add_all([olt_a, olt_b])
        await db.flush()
        pon_a = PonPort(olt_id=olt_a.id, slot=1, port=1)
        pon_b = PonPort(olt_id=olt_b.id, slot=1, port=1)
        db.add_all([pon_a, pon_b])
        await db.flush()
        vlan_a = Vlan(olt_id=olt_a.id, vlan_id=100, name=f"t244v{tag}")
        vlan_g = Vlan(olt_id=None, vlan_id=200, name=f"t244vg{tag}")
        prof_a = SpeedProfile(name=f"t244p{tag}", direction="download",
                              speed_kbps=10240, olt_id=olt_a.id)
        prof_g = SpeedProfile(name=f"t244pg{tag}", direction="download",
                              speed_kbps=10240, olt_id=None)
        sp_a = Splitter(name=f"t244s{tag}", type="odp", olt_id=olt_a.id)
        sp_g = Splitter(name=f"t244sg{tag}", type="odp", olt_id=None)
        db.add_all([vlan_a, vlan_g, prof_a, prof_g, sp_a, sp_g])
        await db.commit()
        return dict(adm=adm.id, olt_a=olt_a.id, olt_b=olt_b.id,
                    pon_a=pon_a.id, pon_b=pon_b.id, vlan_a=vlan_a.id,
                    vlan_g=vlan_g.id, prof_a=prof_a.id, prof_g=prof_g.id,
                    sp_a=sp_a.id, sp_g=sp_g.id)


async def _cleanup(ids):
    async with SessionLocal() as db:
        await db.execute(delete(Onu).where(
            Onu.olt_id.in_([ids["olt_a"], ids["olt_b"]])))
        await db.execute(update(Splitter).where(
            Splitter.olt_id.in_([ids["olt_a"], ids["olt_b"]]))
            .values(parent_id=None))
        await db.execute(delete(Splitter).where(Splitter.id.in_(
            [ids["sp_a"], ids["sp_g"]])))
        await db.execute(delete(SpeedProfile).where(SpeedProfile.id.in_(
            [ids["prof_a"], ids["prof_g"]])))
        await db.execute(delete(Vlan).where(Vlan.id.in_(
            [ids["vlan_a"], ids["vlan_g"]])))
        await db.execute(delete(PonPort).where(
            PonPort.olt_id.in_([ids["olt_a"], ids["olt_b"]])))
        await db.execute(delete(Olt).where(
            Olt.id.in_([ids["olt_a"], ids["olt_b"]])))
        await db.execute(delete(User).where(User.admin_id == ids["adm"]))
        await db.execute(delete(User).where(User.id == ids["adm"]))
        if ids.get("extra_users"):
            await db.execute(delete(User).where(
                User.id.in_(ids["extra_users"])))
        await db.commit()


async def _expect_rejected(make):
    async with SessionLocal() as db:
        db.add(make())
        with pytest.raises(IntegrityError):
            await db.flush()
        await db.rollback()


@pytest.mark.asyncio
async def test_b2441_onu_cannot_reference_other_olts_masters():
    await _require_db()
    tag = _tag()
    ids = await _seed(tag)
    try:
        # Master per-OLT A ditolak untuk ONU OLT B, tiga FK.
        await _expect_rejected(lambda: _onu(
            tag, ids["olt_b"], ids["pon_b"], 1, vlan_id=ids["vlan_a"]))
        await _expect_rejected(lambda: _onu(
            tag, ids["olt_b"], ids["pon_b"], 2,
            download_speed_profile_id=ids["prof_a"]))
        await _expect_rejected(lambda: _onu(
            tag, ids["olt_b"], ids["pon_b"], 3, splitter_id=ids["sp_a"]))
        # Master global sah dipakai lintas OLT; master per-OLT A
        # sah untuk ONU A.
        async with SessionLocal() as db:
            db.add(_onu(tag, ids["olt_b"], ids["pon_b"], 4,
                        vlan_id=ids["vlan_g"],
                        download_speed_profile_id=ids["prof_g"],
                        splitter_id=ids["sp_g"]))
            db.add(_onu(tag, ids["olt_a"], ids["pon_a"], 5,
                        vlan_id=ids["vlan_a"],
                        download_speed_profile_id=ids["prof_a"],
                        splitter_id=ids["sp_a"]))
            await db.commit()
        # Jalur UPDATE juga dijaga: ONU B berpindah ke VLAN A.
        async with SessionLocal() as db:
            onu_b = await db.scalar(select(Onu).where(
                Onu.olt_id == ids["olt_b"]))
            onu_b.vlan_id = ids["vlan_a"]
            with pytest.raises(IntegrityError):
                await db.flush()
            await db.rollback()
    finally:
        await _cleanup(ids)


@pytest.mark.asyncio
async def test_b2442_master_narrowing_and_splitter_pon_parent():
    await _require_db()
    tag = _tag()
    ids = await _seed(tag)
    try:
        async with SessionLocal() as db:
            db.add(_onu(tag, ids["olt_b"], ids["pon_b"], 1,
                        vlan_id=ids["vlan_g"]))
            await db.commit()
        # Menyempitkan VLAN global menjadi per-OLT A selagi ONU
        # B merujuknya ditolak; menyempitkan ke B sah.
        async with SessionLocal() as db:
            vlan = await db.get(Vlan, ids["vlan_g"])
            vlan.olt_id = ids["olt_a"]
            with pytest.raises(IntegrityError):
                await db.flush()
            await db.rollback()
        async with SessionLocal() as db:
            vlan = await db.get(Vlan, ids["vlan_g"])
            vlan.olt_id = ids["olt_b"]
            await db.commit()
        # PON splitter: lintas OLT dan tanpa OLT sama-sama ditolak.
        await _expect_rejected(lambda: Splitter(
            name=f"t244x{tag}", type="odp", olt_id=ids["olt_b"],
            pon_port_id=ids["pon_a"]))
        await _expect_rejected(lambda: Splitter(
            name=f"t244y{tag}", type="odp", olt_id=None,
            pon_port_id=ids["pon_a"]))
        async with SessionLocal() as db:
            sp = await db.get(Splitter, ids["sp_a"])
            sp.pon_port_id = ids["pon_a"]
            await db.commit()
        # Induk splitter per-OLT A tidak boleh menaungi anak B;
        # induk global boleh; induk diri sendiri ditolak.
        await _expect_rejected(lambda: Splitter(
            name=f"t244z{tag}", type="odp", olt_id=ids["olt_b"],
            parent_id=ids["sp_a"]))
        async with SessionLocal() as db:
            sp = await db.get(Splitter, ids["sp_a"])
            sp.parent_id = sp.id
            with pytest.raises(IntegrityError):
                await db.flush()
            await db.rollback()
        async with SessionLocal() as db:
            db.add(Splitter(name=f"t244w{tag}", type="odp",
                            olt_id=ids["olt_b"], parent_id=ids["sp_g"]))
            await db.commit()
            child = await db.scalar(select(Splitter.id).where(
                Splitter.parent_id == ids["sp_g"]))
            await db.execute(delete(Splitter).where(Splitter.id == child))
            await db.commit()
    finally:
        await _cleanup(ids)


@pytest.mark.asyncio
async def test_b2443_admin_id_must_point_at_live_admin():
    await _require_db()
    tag = _tag()
    ids = await _seed(tag)
    try:
        async with SessionLocal() as db:
            child = User(username=f"t244u{tag}", full_name=tag,
                         password_hash="x", role="user",
                         admin_id=ids["adm"])
            db.add(child)
            await db.commit()
            child_id = child.id
        # admin_id menunjuk peran user ditolak DB.
        await _expect_rejected(lambda: User(
            username=f"t244v{tag}", full_name=tag, password_hash="x",
            role="user", admin_id=child_id))
        # admin_id menunjuk induk terhapus ditolak DB.
        async with SessionLocal() as db:
            gone = User(username=f"t244g{tag}", full_name=tag,
                        password_hash="x", role="admin")
            db.add(gone)
            await db.commit()
            gone_id = gone.id
            await db.execute(update(User).where(User.id == gone_id)
                             .values(deleted_at=text("now()")))
            await db.commit()
        await _expect_rejected(lambda: User(
            username=f"t244h{tag}", full_name=tag, password_hash="x",
            role="user", admin_id=gone_id))
        # Menurunkan induk beranak aktif menjadi user ditolak;
        # induk tanpa anak boleh turun.
        async with SessionLocal() as db:
            adm = await db.get(User, ids["adm"])
            adm.role = "user"
            adm.admin_id = gone_id
            with pytest.raises(IntegrityError):
                await db.flush()
            await db.rollback()
        async with SessionLocal() as db:
            await db.execute(delete(User).where(User.id == child_id))
            await db.commit()
            adm = await db.get(User, ids["adm"])
            adm.role = "user"
            adm.admin_id = gone_id
            with pytest.raises(IntegrityError):
                await db.flush()  # gone terhapus: target tidak sah
            await db.rollback()
            live = User(username=f"t244l{tag}", full_name=tag,
                        password_hash="x", role="superadmin")
            db.add(live)
            await db.flush()
            adm = await db.get(User, ids["adm"])
            adm.role = "user"
            adm.admin_id = live.id
            await db.commit()
            # adm masih pemilik OLT seed: penghapusan pengguna
            # menunggu _cleanup menghapus OLT lebih dulu.
            ids["extra_users"] = [live.id, gone_id]
    finally:
        await _cleanup(ids)


def test_b244_alembic_single_head_047():
    # Parse berkas revisi langsung (pola putaran 213): paket
    # alembic tertutup direktori alembic/ lokal di sys.path tes.
    import re
    from pathlib import Path

    revisions, downs = {}, set()
    for path in Path("alembic/versions").glob("*.py"):
        body = path.read_text()
        rev = re.search(r'^revision[^\n]*=\s*["\']([^"\']+)', body, re.M)
        down = re.search(r'^down_revision[^\n]*=\s*["\']([^"\']+)', body, re.M)
        if rev:
            revisions[rev.group(1)] = down.group(1) if down else None
        if down:
            downs.add(down.group(1))
    assert set(revisions) - downs == {"e2130a000085"}  # head indeks nama speed profile ASCII putaran 676
    assert revisions["e2130a000047"] == "e2130a000046"
