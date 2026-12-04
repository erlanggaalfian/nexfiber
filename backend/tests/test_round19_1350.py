"""Putaran 19 (jalan 13:50): area A (API) + B (lapisan data).

Cacat yang ditutup: PATCH/PUT yang tidak mengubah apa pun (body kosong
atau nilai sama persis, pola form edit yang mengisi ulang seluruh
field) tetap menulis log aktivitas "update" dan commit di semua
service, sehingga halaman Log mengklaim perubahan yang tidak terjadi.
Dua jalur OLT lebih jauh: update_olt menghitung reconnect dari kunci
yang dikirim (bukan nilai), dan update_olt_settings menandai rahasia
yang dikirim ulang sebagai perubahan, sehingga simpan form tanpa
mengubah apa pun membatalkan job pending dan memulai rantai sinkron.

Perbaikan: satu pembanding bersama (app.core.changes) yang sadar tipe
kolom (Decimal vs float, CIDR/INET vs string). Setiap jalur update
menghitung perubahan efektif sesudah semua validasi dan penjaga;
tanpa perubahan efektif tidak ada tulis, log, pembatalan job, atau
rantai baru, dan payload log `after` hanya memuat field yang berubah.
"""

import uuid
from decimal import Decimal
from ipaddress import IPv4Address, IPv4Network
from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select, text

from app.core.changes import changed_after, effective_changes, same_value
from app.core.db import SessionLocal, engine
from app.core.security import create_access_token, encrypt_secret
from app.main import app
from app.models.activity_log import ActivityLog
from app.models.job import Job
from app.models.user import User
from app.services.olt_service import _secret_changed


# --- pembanding bersama ------------------------------------------------------


def test_same_value_decimal_float():
    # Kolom Numeric kembali sebagai Decimal, skema mengirim float:
    # Decimal("-6.200000") == -6.2 adalah False tanpa Decimal(str()).
    assert same_value(Decimal("-6.200000"), -6.2)
    assert same_value(Decimal("3.50"), 3.5)
    assert not same_value(Decimal("-6.200000"), -6.21)
    assert same_value(Decimal("8"), 8)


def test_same_value_ip_and_bool_and_none():
    assert same_value(IPv4Network("10.0.0.0/24"), "10.0.0.0/24")
    assert same_value(IPv4Address("10.0.0.1"), "10.0.0.1")
    assert not same_value(IPv4Network("10.0.0.0/24"), "10.0.1.0/24")
    assert same_value(True, True)
    assert not same_value(True, 1)
    assert same_value(None, None)
    assert not same_value(None, 0)
    assert not same_value(0, None)


def test_effective_changes_and_changed_after():
    obj = SimpleNamespace(name="A", latitude=Decimal("-6.200000"), note=None)
    changed = effective_changes(obj, {"name": "A", "latitude": -6.2, "note": "x"})
    assert changed == {"note": "x"}
    dump = {"name": "A", "latitude": -6.2, "note": "x"}
    assert changed_after(dump, changed) == {"note": "x"}


def test_secret_changed_compares_plaintext():
    olt = SimpleNamespace(cli_password_enc=encrypt_secret("rahasia-1"),
                          snmp_community_enc=None)
    assert not _secret_changed(olt, "cli_password", "rahasia-1")
    assert _secret_changed(olt, "cli_password", "rahasia-2")
    assert _secret_changed(olt, "snmp_community", "public")


# --- PATCH tanpa perubahan tidak menulis log (Postgres) ----------------------


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


def _auth(u: User) -> dict:
    return {"Authorization": f"Bearer {create_access_token(u.id, u.role)}"}


async def _log_count(action: str, entity_id) -> int:
    async with SessionLocal() as db:
        return int(await db.scalar(
            select(func.count()).select_from(ActivityLog).where(
                ActivityLog.action == action,
                ActivityLog.entity_id == str(entity_id))) or 0)


async def _last_after(action: str, entity_id):
    async with SessionLocal() as db:
        return await db.scalar(
            select(ActivityLog.after).where(
                ActivityLog.action == action,
                ActivityLog.entity_id == str(entity_id))
            .order_by(ActivityLog.created_at.desc(), ActivityLog.id.desc())
            .limit(1))


async def test_noop_patches_write_no_update_log() -> None:
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    async with SessionLocal() as db:
        sup = User(username=f"r19_{tag}_s", full_name="s", password_hash="x",
                   role="superadmin")
        adm = User(username=f"r19_{tag}_a", full_name="a", password_hash="x",
                   role="admin")
        db.add_all([sup, adm])
        await db.commit()
        for u in (sup, adm):
            await db.refresh(u)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
            # Zona: PATCH kosong dan PATCH nilai sama (float vs Decimal
            # tersimpan) tidak menulis log; PATCH nama menulis satu log
            # dengan after hanya nama.
            rz = await c.post("/api/zones", headers=_auth(adm), json={
                "name": f"Zona-{tag}", "latitude": -6.2, "longitude": 106.8})
            assert rz.status_code == 201, rz.text
            zid = rz.json()["id"]
            base = await _log_count("zone.update", zid)
            r = await c.patch(f"/api/zones/{zid}", headers=_auth(adm), json={})
            assert r.status_code == 200, r.text
            r = await c.patch(f"/api/zones/{zid}", headers=_auth(adm), json={
                "name": f"Zona-{tag}", "latitude": -6.2, "longitude": 106.8})
            assert r.status_code == 200, r.text
            assert await _log_count("zone.update", zid) == base
            r = await c.patch(f"/api/zones/{zid}", headers=_auth(adm),
                              json={"name": f"Zona-{tag}-baru"})
            assert r.status_code == 200, r.text
            assert await _log_count("zone.update", zid) == base + 1
            assert await _last_after("zone.update", zid) == {"name": f"Zona-{tag}-baru"}

            # Splitter: ratio sama tidak menulis log; ratio baru menulis
            # log dengan after hanya ratio (capacity turunan ikut berubah
            # di baris tetapi bukan field body).
            rs = await c.post("/api/splitters", headers=_auth(adm), json={
                "name": f"ODC-{tag}", "type": "odc", "ratio": "1:8", "zone_id": zid})
            assert rs.status_code == 201, rs.text
            sid = rs.json()["id"]
            base = await _log_count("splitter.update", sid)
            r = await c.patch(f"/api/splitters/{sid}", headers=_auth(adm),
                              json={"ratio": "1:8"})
            assert r.status_code == 200, r.text
            assert await _log_count("splitter.update", sid) == base
            r = await c.patch(f"/api/splitters/{sid}", headers=_auth(adm),
                              json={"ratio": "1:16"})
            assert r.status_code == 200, r.text
            assert await _log_count("splitter.update", sid) == base + 1
            assert await _last_after("splitter.update", sid) == {"ratio": "1:16"}

            # Pool IP: CIDR sama (objek network vs string) bukan perubahan
            # (pool global tanpa OLT hanya bisa ditulis Superadmin).
            rp = await c.post("/api/ip-pools", headers=_auth(sup), json={
                "name": f"POOL-{tag}", "cidr": "172.29.99.0/24", "kind": "wan",
                "gateway": "172.29.99.1"})
            assert rp.status_code == 201, rp.text
            pid = rp.json()["id"]
            base = await _log_count("ip_pool.update", pid)
            r = await c.patch(f"/api/ip-pools/{pid}", headers=_auth(sup), json={
                "cidr": "172.29.99.0/24", "gateway": "172.29.99.1"})
            assert r.status_code == 200, r.text
            assert await _log_count("ip_pool.update", pid) == base
            r = await c.patch(f"/api/ip-pools/{pid}", headers=_auth(sup),
                              json={"note": "catatan"})
            assert r.status_code == 200, r.text
            assert await _log_count("ip_pool.update", pid) == base + 1

            # VLAN global: keterangan sama bukan perubahan (baris global
            # hanya bisa ditulis Superadmin).
            rv = await c.post("/api/vlans", headers=_auth(sup), json={
                "vlan_id": 3999, "name": f"VLAN-{tag}", "description": "awal"})
            assert rv.status_code == 201, rv.text
            vid = rv.json()["id"]
            base = await _log_count("vlan.update", vid)
            r = await c.patch(f"/api/vlans/{vid}", headers=_auth(sup),
                              json={"description": "awal"})
            assert r.status_code == 200, r.text
            assert await _log_count("vlan.update", vid) == base

            # Pengguna: nama dan status sama bukan perubahan.
            base = await _log_count("user.update", adm.id)
            r = await c.patch(f"/api/users/{adm.id}", headers=_auth(sup), json={
                "full_name": "a", "is_active": True})
            assert r.status_code == 200, r.text
            assert await _log_count("user.update", adm.id) == base
            r = await c.patch(f"/api/users/{adm.id}", headers=_auth(sup),
                              json={"full_name": "a-baru"})
            assert r.status_code == 200, r.text
            assert await _log_count("user.update", adm.id) == base + 1
            assert await _last_after("user.update", adm.id) == {"full_name": "a-baru"}

            # Retensi Graph Data: nilai sama tidak menulis log.
            current = (await c.get("/api/settings/graph-data/retention",
                                   headers=_auth(sup))).json()
            base = await _log_count("graph_data.set_retention", "graph_retention")
            r = await c.put("/api/settings/graph-data/retention",
                            headers=_auth(sup), json=current)
            assert r.status_code == 200, r.text
            assert await _log_count("graph_data.set_retention", "graph_retention") == base
    finally:
        async with SessionLocal() as db:
            await db.execute(text(
                "DELETE FROM activity_logs WHERE user_id IN "
                "(SELECT id FROM users WHERE username LIKE :p)"), {"p": f"%{tag}%"})
            for stmt in (
                "DELETE FROM splitters WHERE name LIKE :p",
                "DELETE FROM zones WHERE name LIKE :p",
                "DELETE FROM ip_pools WHERE name LIKE :p",
                "DELETE FROM vlans WHERE name LIKE :p",
                "DELETE FROM users WHERE username LIKE :p",
            ):
                await db.execute(text(stmt), {"p": f"%{tag}%"})
            await db.commit()


async def _job_count(olt_id: int) -> int:
    async with SessionLocal() as db:
        return int(await db.scalar(
            select(func.count()).select_from(Job).where(Job.olt_id == olt_id)) or 0)


async def test_olt_settings_same_secret_starts_no_chain() -> None:
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    async with SessionLocal() as db:
        sup = User(username=f"r19o_{tag}", full_name="s", password_hash="x",
                   role="superadmin")
        db.add(sup)
        await db.commit()
        await db.refresh(sup)
    olt_id = None
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
            ro = await c.post("/api/olts", headers=_auth(sup), json={
                "name": f"OLT-{tag}", "host": "172.29.98.10", "cli_username": "u19",
                "cli_password": "pw-r19-tetap", "snmp_community": "public19"})
            assert ro.status_code == 201, ro.text
            olt_id = ro.json()["id"]
            settings = (await c.get(f"/api/olts/{olt_id}/settings",
                                    headers=_auth(sup))).json()
            jobs_before = await _job_count(olt_id)
            logs_before = await _log_count("olt.settings_update", olt_id)
            # Form Settings mengisi ulang host + kata sandi yang sama:
            # bukan perubahan, jadi tidak ada log dan tidak ada job baru.
            r = await c.patch(f"/api/olts/{olt_id}/settings", headers=_auth(sup), json={
                "host": "172.29.98.10", "cli_password": "pw-r19-tetap",
                "signal_warn_dbm": settings["signal_warn_dbm"],
                "clear_reject_below": True})
            assert r.status_code == 200, r.text
            assert await _log_count("olt.settings_update", olt_id) == logs_before
            assert await _job_count(olt_id) == jobs_before
            # Ambang berubah: satu log, after hanya ambang itu, tanpa job.
            new_warn = settings["signal_warn_dbm"] - 1
            r = await c.patch(f"/api/olts/{olt_id}/settings", headers=_auth(sup),
                              json={"signal_warn_dbm": new_warn})
            assert r.status_code == 200, r.text
            assert await _log_count("olt.settings_update", olt_id) == logs_before + 1
            assert await _last_after("olt.settings_update", olt_id) == {
                "changed": ["signal_warn_dbm"]}
            assert await _job_count(olt_id) == jobs_before
            # Kata sandi benar-benar baru: log + rantai sinkron (job baru).
            r = await c.patch(f"/api/olts/{olt_id}/settings", headers=_auth(sup),
                              json={"cli_password": "pw-r19-baru"})
            assert r.status_code == 200, r.text
            assert await _log_count("olt.settings_update", olt_id) == logs_before + 2
            assert await _job_count(olt_id) > jobs_before
    finally:
        async with SessionLocal() as db:
            if olt_id is not None:
                for stmt in (
                    "DELETE FROM activity_logs WHERE olt_id = :i",
                    "DELETE FROM jobs WHERE olt_id = :i",
                    "DELETE FROM pon_ports WHERE olt_id = :i",
                    "DELETE FROM olt_access WHERE olt_id = :i",
                    "DELETE FROM olts WHERE id = :i",
                ):
                    await db.execute(text(stmt), {"i": olt_id})
            await db.execute(text(
                "DELETE FROM activity_logs WHERE user_id IN "
                "(SELECT id FROM users WHERE username LIKE :p)"), {"p": f"r19o_{tag}%"})
            await db.execute(text("DELETE FROM users WHERE username LIKE :p"),
                             {"p": f"r19o_{tag}%"})
            await db.commit()
