"""Putaran 4 jalan 2026-12-03 18:20 paket B: kebenaran dan lapisan data.

Mencakup T2 (push ulang VLAN), T3 (demote pemilik OLT), T4 (ambang
sinyal per OLT + reject_below), T8 (kunci baris aksi langsung), S1
(validasi port VLAN), S2 (PATCH parsial master jaringan dan preset),
S3 (indeks unik speed profile), S4 (splitter manual), S5 (settings
OLT memulai rantai), S8/S9/S17 (total dan paginasi), S10 (histori
sinyal date_bin SQL), S11 (dashboard satu snapshot), S12 (GET
sync-status murni baca), S13 (Graph Data), S14 (master jaringan),
S15 (username lowercase), S18 (nonaktifkan OLT dengan job running).

Unit tanpa DB untuk skema dan fungsi murni; integrasi DB nyata skip
bila Postgres mati (pola _db_up test_round4_1750_b.py). DB hanya lewat
conftest (akhiran _test).
"""

import ipaddress
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError
from sqlalchemy import delete, func, select, text
from sqlalchemy.exc import IntegrityError

from app.core.db import SessionLocal, engine
from app.core.exceptions import ConflictError
from app.core.security import create_access_token, hash_password
from app.core.signal import (
    olt_reject_below_dbm,
    olt_signal_warn_dbm,
)
from app.drivers.types import DriverResult
from app.main import app
from app.models.activity_log import ActivityLog
from app.models.job import Job
from app.models.network_masters import IpPool, VoipProfile
from app.models.olt import Olt, PonPort
from app.models.onu import Onu, OnuSignalHistory, OnuTrafficHistory
from app.models.onu_preset import OnuPreset
from app.models.onu_type import OnuType
from app.models.speed_profile import SpeedProfile
from app.models.splitter import Splitter
from app.models.unconfigured_onu import UnconfiguredOnu
from app.models.user import User
from app.models.vlan import Vlan
from app.models.zone import Zone
from app.repositories import onu_repo
from app.schemas.auth import LoginRequest, SetupRequest
from app.schemas.graph_data import GraphDeleteRequest
from app.schemas.master_data import OnuPresetPatch
from app.schemas.network_masters import IpPoolIn, IpPoolPatch, VoipProfilePatch
from app.schemas.vlan import VlanPorts
from app.services import graph_data_service as graph_svc
from app.services import job_service, onu_service, sync_service, vlan_service
from app.services.network_master_service import _next_free_ip


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


# ---------------------------------------------------------------- unit

def test_s1_vlan_ports_max_64_entries():
    ports = {f"gei_1/5/{i}": "tagged" for i in range(1, 65)}
    assert len(VlanPorts(ports=ports).ports) == 64
    ports["gei_1/5/65"] = "tagged"
    with pytest.raises(ValidationError):
        VlanPorts(ports=ports)


def test_s2_patch_schemas_are_partial():
    assert IpPoolPatch(name="Baru").model_dump(exclude_unset=True) == {"name": "Baru"}
    assert VoipProfilePatch(is_default=True).model_dump(exclude_unset=True) == {
        "is_default": True}
    assert OnuPresetPatch(name="P2").model_dump(exclude_unset=True) == {"name": "P2"}
    with pytest.raises(ValidationError):
        IpPoolPatch(name=None)


def test_s14_gateway_outside_cidr_rejected():
    with pytest.raises(ValidationError):
        IpPoolIn(name="P", cidr="10.0.0.0/24", gateway="10.0.1.1")
    assert IpPoolIn(name="P", cidr="10.0.0.0/24", gateway="10.0.0.1").gateway == "10.0.0.1"


def test_s14_next_free_ip_large_pool_without_host_list():
    network = ipaddress.ip_network("10.0.0.0/8")
    used = {ipaddress.ip_address("10.0.0.1"), ipaddress.ip_address("10.0.0.2")}
    assert _next_free_ip(network, used, ipaddress.ip_address("10.0.0.1")) == "10.0.0.3"
    assert _next_free_ip(network, set(), None) == "10.0.0.1"
    small = ipaddress.ip_network("10.0.0.0/30")
    assert _next_free_ip(small, {ipaddress.ip_address("10.0.0.1"),
                                  ipaddress.ip_address("10.0.0.2")}, None) is None


def test_s15_username_normalized_lowercase_in_auth_schemas():
    assert LoginRequest(username="BUDI", password="x").username == "budi"
    assert SetupRequest(username="Budi.Satu", full_name="B", password="password1234",
                        password_confirm="password1234").username == "budi.satu"


def test_t4_s16_settings_coercion_defensive():
    assert olt_signal_warn_dbm({"signal_warn_dbm": "abc"}) == -30.0
    assert olt_signal_warn_dbm({}) == -30.0
    assert olt_signal_warn_dbm({"signal_warn_dbm": -24.5}) == -24.5
    assert olt_reject_below_dbm({"reject_below_dbm": "rusak"}) is None
    assert olt_reject_below_dbm({"reject_below_dbm": -27}) == -27.0


# ---------------------------------------------------------------- seed

async def _seed(tag: str):
    async with SessionLocal() as db:
        root = User(username=f"r1820b_{tag}_root", full_name="Root",
                    password_hash=hash_password("password1234"), role="superadmin")
        admin = User(username=f"r1820b_{tag}", full_name=tag,
                     password_hash=hash_password("password1234"), role="admin")
        db.add_all([root, admin])
        await db.flush()
        olt = Olt(name=f"r1820b_{tag}", host="192.0.2.61", vendor="zte",
                  model="C320", cli_username="x", cli_password_enc=b"x",
                  snmp_community_enc=b"x", owner_id=admin.id,
                  pon_port_count=16, cli_port=31000 + int(tag, 16) % 15000,
                  uplink_ports=["gei_1/5/1", "gei_1/5/2"])
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        zone = Zone(owner_id=admin.id, name=f"Zona {tag}")
        db.add_all([pon, zone])
        await db.flush()
        splitter = Splitter(name=f"ODP {tag}", type="odp", ratio="1:16",
                            capacity=16, zone_id=zone.id)
        onu_type = OnuType(name=f"Tipe {tag}")
        db.add_all([splitter, onu_type])
        await db.flush()
        onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                  serial_number=f"R1820B{tag}1", customer_name="Pelanggan",
                  zone_id=zone.id, splitter_id=splitter.id, splitter_port=16,
                  status="online", config_state="success", rx_power_dbm=-26.0)
        db.add(onu)
        await db.commit()
        return SimpleNamespace(
            root_id=root.id, admin_id=admin.id, olt_id=olt.id, pon_id=pon.id,
            zone_id=zone.id, splitter_id=splitter.id, onu_id=onu.id,
            onu_type_id=onu_type.id, serial=onu.serial_number)


async def _cleanup(tag: str, ids) -> None:
    async with SessionLocal() as db:
        olt_ids = list((await db.execute(
            select(Olt.id).where(Olt.name.like(f"r1820b_{tag}%")))).scalars().all())
        onu_ids = list((await db.execute(
            select(Onu.id).where(Onu.olt_id.in_(olt_ids)))).scalars().all()) if olt_ids else []
        if onu_ids:
            await db.execute(delete(OnuSignalHistory).where(
                OnuSignalHistory.onu_id.in_(onu_ids)))
            await db.execute(delete(OnuTrafficHistory).where(
                OnuTrafficHistory.onu_id.in_(onu_ids)))
        if olt_ids:
            await db.execute(delete(ActivityLog).where(ActivityLog.olt_id.in_(olt_ids)))
            await db.execute(delete(Job).where(Job.olt_id.in_(olt_ids)))
            await db.execute(delete(UnconfiguredOnu).where(
                UnconfiguredOnu.olt_id.in_(olt_ids)))
            await db.execute(delete(Onu).where(Onu.olt_id.in_(olt_ids)))
            await db.execute(delete(Vlan).where(Vlan.olt_id.in_(olt_ids)))
            await db.execute(delete(SpeedProfile).where(SpeedProfile.olt_id.in_(olt_ids)))
            await db.execute(delete(PonPort).where(PonPort.olt_id.in_(olt_ids)))
            await db.execute(delete(Olt).where(Olt.id.in_(olt_ids)))
        await db.execute(delete(SpeedProfile).where(
            SpeedProfile.name.like(f"%{tag}%")))
        await db.execute(delete(IpPool).where(IpPool.name.like(f"%{tag}%")))
        await db.execute(delete(VoipProfile).where(VoipProfile.name.like(f"%{tag}%")))
        mine = select(User.id).where(
            User.username.like(f"r1820b_{tag}%")
            | User.username.like(f"budi_{tag}%"))
        await db.execute(delete(OnuPreset).where(OnuPreset.owner_id.in_(mine)))
        await db.execute(delete(ActivityLog).where(ActivityLog.user_id.in_(mine)))
        await db.execute(delete(Splitter).where(Splitter.zone_id == ids.zone_id))
        await db.execute(delete(Zone).where(Zone.id == ids.zone_id))
        await db.execute(delete(OnuType).where(OnuType.id == ids.onu_type_id))
        await db.execute(delete(User).where(User.username.like(f"r1820b_{tag}%")))
        await db.execute(delete(User).where(User.username.like(f"budi_{tag}%")))
        await db.commit()


def _headers(user_id: int, role: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(user_id, role)}"}


def _client() -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://t")


# ---------------------------------------------------------------- T3

async def test_t3_demote_superadmin_owning_olt_rejected():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    ids = await _seed(tag)
    try:
        async with SessionLocal() as db:
            sa2 = User(username=f"r1820b_{tag}_sa2", full_name="SA2",
                       password_hash="x", role="superadmin")
            db.add(sa2)
            await db.flush()
            olt = await db.get(Olt, ids.olt_id)
            olt.owner_id = sa2.id
            await db.commit()
            sa2_id = sa2.id
        async with _client() as c:
            r = await c.patch(f"/api/users/{sa2_id}",
                              headers=_headers(ids.root_id, "superadmin"),
                              json={"role": "user", "admin_id": ids.admin_id})
            assert r.status_code == 422
            assert "OLT" in r.json()["detail"]
    finally:
        await _cleanup(tag, ids)


# ---------------------------------------------------------------- T2 + S1

class _OkDriver:
    async def create_vlan(self, vlan_id, description):
        return DriverResult(success=True, raw_command="vlan", raw_output="ok")


async def test_t2_vlan_push_retry_after_failure():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    ids = await _seed(tag)
    try:
        h = _headers(ids.admin_id, "admin")
        async with _client() as c:
            r = await c.post("/api/vlans", headers=h, json={
                "olt_id": ids.olt_id, "vlan_id": 100, "name": f"V{tag}"})
            assert r.status_code == 201, r.text
            vlan_id = r.json()["id"]
            # Daftar bawaan (dropdown) tidak memuat baris belum aktif.
            r = await c.get(f"/api/vlans?olt_id={ids.olt_id}", headers=h)
            assert all(v["id"] != vlan_id for v in r.json())
            # Manager dengan include_inactive melihatnya sebagai pending.
            r = await c.get(
                f"/api/vlans?olt_id={ids.olt_id}&include_inactive=true", headers=h)
            row = next(v for v in r.json() if v["id"] == vlan_id)
            assert row["push_state"] == "pending"
            # Job gagal: baris terlihat gagal, bukan hilang.
            async with SessionLocal() as db:
                await db.execute(
                    Job.__table__.update().where(Job.olt_id == ids.olt_id)
                    .values(status="failed"))
                await db.commit()
            r = await c.get(
                f"/api/vlans?olt_id={ids.olt_id}&include_inactive=true", headers=h)
            row = next(v for v in r.json() if v["id"] == vlan_id)
            assert row["push_state"] == "failed"
            # Push ulang mengantre job baru.
            r = await c.post(f"/api/vlans/{vlan_id}/push", headers=h)
            assert r.status_code == 202, r.text
            job_id = r.json()["job_id"]
            # Push ulang lagi selagi pending: idempoten, job yang sama.
            r = await c.post(f"/api/vlans/{vlan_id}/push", headers=h)
            assert r.json()["job_id"] == job_id
        # Driver pulih: push_create mengaktifkan baris.
        async with SessionLocal() as db:
            job = await db.get(Job, job_id)
            await vlan_service.push_create(db, job, _OkDriver())
            await db.commit()
            vlan = await db.get(Vlan, vlan_id)
            assert vlan.is_active is True
        async with _client() as c:
            r = await c.post(f"/api/vlans/{vlan_id}/push", headers=h)
            assert r.status_code == 409
    finally:
        await _cleanup(tag, ids)


async def test_s1_vlan_ports_validated_against_uplinks():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    ids = await _seed(tag)
    try:
        async with SessionLocal() as db:
            vlan = Vlan(olt_id=ids.olt_id, vlan_id=200, name=f"VP{tag}",
                        is_active=True)
            db.add(vlan)
            await db.commit()
            vlan_id = vlan.id
        h = _headers(ids.admin_id, "admin")
        async with _client() as c:
            r = await c.put(f"/api/vlans/{vlan_id}/ports", headers=h,
                            json={"ports": {"gei-1/5/9": "tagged"}})
            assert r.status_code == 422, r.text
            r = await c.put(f"/api/vlans/{vlan_id}/ports", headers=h,
                            json={"ports": {"gei-1/5/1": "tagged"}})
            assert r.status_code == 202, r.text
    finally:
        await _cleanup(tag, ids)


# ---------------------------------------------------------------- S3 S4

async def test_s3_speed_profile_unique_name_index():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    ids = await _seed(tag)
    try:
        h = _headers(ids.admin_id, "admin")
        async with _client() as c:
            body = {"name": f"P{tag}", "direction": "download",
                    "speed_kbps": 10000, "olt_id": ids.olt_id}
            r = await c.post("/api/speed-profiles", headers=h, json=body)
            assert r.status_code == 201, r.text
            r = await c.post("/api/speed-profiles", headers=h,
                             json={**body, "name": f"p{tag}"})
            assert r.status_code == 409
        # Indeks DB menahan insert langsung yang melewati cek aplikasi.
        async with SessionLocal() as db:
            db.add(SpeedProfile(name=f"P{tag}", direction="download",
                                speed_kbps=10000, olt_id=ids.olt_id))
            with pytest.raises(IntegrityError):
                await db.flush()
            await db.rollback()
    finally:
        await _cleanup(tag, ids)


async def test_s4_splitter_duplicate_and_ratio_down():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    ids = await _seed(tag)
    try:
        h = _headers(ids.admin_id, "admin")
        async with _client() as c:
            r = await c.post("/api/splitters", headers=h, json={
                "name": f"odp {tag}", "type": "odp", "ratio": "1:8",
                "zone_id": ids.zone_id})
            assert r.status_code == 409, r.text
            # Turun ratio: ONU di port 16, kapasitas 8 ditolak.
            r = await c.patch(f"/api/splitters/{ids.splitter_id}", headers=h,
                              json={"ratio": "1:8"})
            assert r.status_code == 409, r.text
    finally:
        await _cleanup(tag, ids)


# ---------------------------------------------------------------- S5 S18 S12

async def test_s5_settings_host_change_cancels_pending_and_starts_chain():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    ids = await _seed(tag)
    try:
        async with SessionLocal() as db:
            admin = await db.get(User, ids.admin_id)
            job = await job_service.enqueue(
                db, "sync_unconfigured", olt_id=ids.olt_id, created_by=admin.id)
            await db.commit()
            job_id = job.id
        h = _headers(ids.admin_id, "admin")
        async with _client() as c:
            r = await c.patch(f"/api/olts/{ids.olt_id}/settings", headers=h,
                              json={"host": "192.0.2.99"})
            assert r.status_code == 200, r.text
            r = await c.get(f"/api/olts/{ids.olt_id}/sync-status", headers=h)
            assert r.json()["state"] in ("running", "pending")
        async with SessionLocal() as db:
            job = await db.get(Job, job_id)
            assert job.status == "cancelled"
    finally:
        await _cleanup(tag, ids)


async def test_s18_deactivate_olt_with_running_read_job_cancels_it():
    # Semantik putaran 65 (keputusan pemilik 2026-12-05): nonaktifkan
    # membatalkan job BACA yang running (aman lewat penanda akhir
    # bersyarat token klaim) dan hanya menolak job tulis perangkat.
    # sync_unconfigured adalah job baca, jadi nonaktifkan berhasil
    # dan jobnya ter-cancel; penolakan job tulis dipaku tes round59.
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    ids = await _seed(tag)
    try:
        async with SessionLocal() as db:
            job = Job(job_type="sync_unconfigured", status="running",
                      olt_id=ids.olt_id, payload={}, run_after=datetime.now(UTC))
            db.add(job)
            await db.commit()
            job_id = job.id
        h = _headers(ids.admin_id, "admin")
        async with _client() as c:
            r = await c.patch(f"/api/olts/{ids.olt_id}", headers=h,
                              json={"is_active": False})
            assert r.status_code == 200, r.text
            assert r.json()["is_active"] is False
        async with SessionLocal() as db:
            job = await db.get(Job, job_id)
            assert job.status == "cancelled"
    finally:
        await _cleanup(tag, ids)


async def test_s12_sync_status_get_creates_no_jobs():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    ids = await _seed(tag)
    try:
        h = _headers(ids.admin_id, "admin")
        async with _client() as c:
            r = await c.post(f"/api/olts/{ids.olt_id}/sync-all", headers=h)
            assert r.status_code == 202, r.text

            async def _job_count():
                async with SessionLocal() as db:
                    return await db.scalar(select(func.count(Job.id)).where(
                        Job.olt_id == ids.olt_id))

            before = await _job_count()
            for _ in range(2):
                r = await c.get(f"/api/olts/{ids.olt_id}/sync-status", headers=h)
                assert r.status_code == 200
            assert await _job_count() == before
    finally:
        await _cleanup(tag, ids)


# ---------------------------------------------------------------- S8 S9 S17

async def test_s8_jobs_offset_and_total_header():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    ids = await _seed(tag)
    try:
        async with SessionLocal() as db:
            for _ in range(3):
                db.add(Job(job_type="sync_unconfigured", status="success",
                           olt_id=ids.olt_id, payload={}, run_after=datetime.now(UTC)))
            await db.commit()
        h = _headers(ids.root_id, "superadmin")
        async with _client() as c:
            r = await c.get(f"/api/jobs?olt_id={ids.olt_id}&limit=2&offset=2",
                            headers=h)
            assert r.status_code == 200
            assert r.headers["x-total-count"] == "3"
            assert len(r.json()) == 1
    finally:
        await _cleanup(tag, ids)


async def test_s9_csv_truncation_headers(monkeypatch):
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    ids = await _seed(tag)
    try:
        async with SessionLocal() as db:
            db.add(Onu(olt_id=ids.olt_id, pon_port_id=ids.pon_id, onu_index=2,
                       serial_number=f"R1820B{tag}2", status="online",
                       config_state="success"))
            await db.commit()
        h = _headers(ids.root_id, "superadmin")
        async with _client() as c:
            r = await c.get(f"/api/onus/export.csv?olt_id={ids.olt_id}", headers=h)
            assert r.headers["x-total-count"] == "2"
            assert r.headers["x-truncated"] == "false"
            monkeypatch.setattr(onu_service, "CSV_MAX", 1)
            r = await c.get(f"/api/onus/export.csv?olt_id={ids.olt_id}", headers=h)
            assert r.headers["x-total-count"] == "2"
            assert r.headers["x-truncated"] == "true"
    finally:
        await _cleanup(tag, ids)


async def test_s17_pending_pagination_and_total():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    ids = await _seed(tag)
    try:
        async with SessionLocal() as db:
            for i in (1, 2, 3):
                now = datetime.now(UTC)
                db.add(UnconfiguredOnu(
                    olt_id=ids.olt_id, pon_port_id=ids.pon_id,
                    serial_number=f"PEND{tag}{i}",
                    first_seen_at=now, last_seen_at=now))
            await db.commit()
        h = _headers(ids.admin_id, "admin")
        async with _client() as c:
            r = await c.get(f"/api/onus/pending?olt_id={ids.olt_id}&limit=2",
                            headers=h)
            assert r.headers["x-total-count"] == "3"
            assert len(r.json()) == 2
            r = await c.get(
                f"/api/onus/pending?olt_id={ids.olt_id}&limit=2&offset=2",
                headers=h)
            assert len(r.json()) == 1
    finally:
        await _cleanup(tag, ids)


# ---------------------------------------------------------------- S11 S13

async def test_s11_dashboard_summary_consistent_snapshot():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    ids = await _seed(tag)
    try:
        h = _headers(ids.admin_id, "admin")
        async with _client() as c:
            r = await c.get("/api/dashboard", headers=h)
            assert r.status_code == 200, r.text
            data = r.json()
            assert sum(data["onu_by_status"].values()) == 1
            assert data["onu_by_status"].get("online") == 1
    finally:
        await _cleanup(tag, ids)


async def test_s13_graph_stats_size_and_delete_by_olt():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    ids = await _seed(tag)
    try:
        now = datetime.now(UTC)
        async with SessionLocal() as db:
            for i in range(3):
                db.add(OnuSignalHistory(
                    onu_id=ids.onu_id, rx_power_dbm=-20.0, status="online",
                    sampled_at=now - timedelta(hours=2, minutes=i)))
            await db.commit()
        async with _client() as c:
            r = await c.get("/api/settings/graph-data/stats",
                            headers=_headers(ids.admin_id, "admin"))
            assert r.status_code == 200, r.text
            assert all(s["size_bytes"] is None for s in r.json())
            r = await c.get("/api/settings/graph-data/stats",
                            headers=_headers(ids.root_id, "superadmin"))
            assert all(s["size_bytes"] is not None for s in r.json())
        # Jendela hapus memakai tanggal WIB (graph_data_service._window):
        # tanggal UTC membuat tes gagal pada 00:00-07:00 WIB karena baris
        # 2 jam lalu jatuh di luar akhir jendela (gagal nyata 02:37 WIB).
        today = datetime.now(graph_svc.WIB).date()
        body = GraphDeleteRequest(
            kinds=["signal"], date_from=today - timedelta(days=1),
            date_to=today, olt_id=ids.olt_id, confirm=True)
        async with SessionLocal() as db:
            admin = await db.get(User, ids.admin_id)
            result = await graph_svc.delete_range(db, body, admin)
        assert result.total == 3
        assert sum(b.total for b in result.by_olt) == result.total
        assert result.by_olt[0].olt_id == ids.olt_id
    finally:
        await _cleanup(tag, ids)


# ---------------------------------------------------------------- S2 S14 S15

async def test_s2_s14_network_master_patch_and_voip_default():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    ids = await _seed(tag)
    try:
        h = _headers(ids.root_id, "superadmin")
        async with _client() as c:
            r = await c.post("/api/ip-pools", headers=h, json={
                "name": f"Pool {tag}", "cidr": "10.9.0.0/24",
                "gateway": "10.9.0.1"})
            assert r.status_code == 201, r.text
            pool_id = r.json()["id"]
            r = await c.patch(f"/api/ip-pools/{pool_id}", headers=h,
                              json={"name": f"Pool {tag} Baru"})
            assert r.status_code == 200, r.text
            assert r.json()["gateway"] == "10.9.0.1"
            assert r.json()["cidr"] == "10.9.0.0/24"
            r = await c.patch(f"/api/ip-pools/{pool_id}", headers=h,
                              json={"gateway": "10.9.1.1"})
            assert r.status_code == 422
            # Preset PATCH satu field.
            r = await c.post("/api/onu-presets", headers=h, json={
                "name": f"Preset {tag}", "onu_type_id": ids.onu_type_id})
            assert r.status_code == 201, r.text
            preset_id = r.json()["id"]
            r = await c.patch(f"/api/onu-presets/{preset_id}", headers=h,
                              json={"wan_mode": "static"})
            assert r.status_code == 200, r.text
            assert r.json()["name"] == f"Preset {tag}"
            assert r.json()["wan_mode"] == "static"
            # VoIP default tunggal per scope global.
            r = await c.post("/api/voip-profiles", headers=h, json={
                "name": f"VoIP {tag} A", "sip_server": "10.0.0.1",
                "codecs": ["G.711"], "is_default": True})
            assert r.status_code == 201, r.text
            r = await c.post("/api/voip-profiles", headers=h, json={
                "name": f"VoIP {tag} B", "sip_server": "10.0.0.2",
                "codecs": ["G.711"], "is_default": True})
            assert r.status_code == 201, r.text
            r = await c.get("/api/voip-profiles", headers=h)
            defaults = [p for p in r.json()
                        if p["name"].startswith(f"VoIP {tag}") and p["is_default"]]
            assert len(defaults) == 1
            assert defaults[0]["name"].endswith(" B")
    finally:
        await _cleanup(tag, ids)


async def test_s15_username_case_insensitive_create_and_login():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    ids = await _seed(tag)
    try:
        h = _headers(ids.root_id, "superadmin")
        async with _client() as c:
            r = await c.post("/api/users", headers=h, json={
                "username": f"budi_{tag}", "full_name": "Budi",
                "password": "password1234", "role": "admin"})
            assert r.status_code == 201, r.text
            r = await c.post("/api/users", headers=h, json={
                "username": f"BUDI_{tag}", "full_name": "Budi Dua",
                "password": "password1234", "role": "admin"})
            assert r.status_code == 409
            r = await c.post("/api/auth/login", json={
                "username": f"BUDI_{tag}", "password": "password1234"})
            assert r.status_code == 200, r.text
    finally:
        await _cleanup(tag, ids)


# ---------------------------------------------------------------- T4

async def test_t4_rx_warn_per_olt_threshold():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    ids = await _seed(tag)
    try:
        async with SessionLocal() as db:
            olt_a = await db.get(Olt, ids.olt_id)
            olt_a.settings = {"signal_warn_dbm": -25.0}
            olt_b = Olt(name=f"r1820b_{tag}b", host="192.0.2.62", vendor="zte",
                        model="C320", cli_username="x", cli_password_enc=b"x",
                        snmp_community_enc=b"x", owner_id=ids.admin_id,
                        pon_port_count=16, cli_port=32000 + int(tag, 16) % 10000)
            db.add(olt_b)
            await db.flush()
            pon_b = PonPort(olt_id=olt_b.id, slot=1, port=1)
            db.add(pon_b)
            await db.flush()
            db.add(Onu(olt_id=olt_b.id, pon_port_id=pon_b.id, onu_index=1,
                       serial_number=f"R1820B{tag}B", status="online",
                       config_state="success", rx_power_dbm=-26.0))
            await db.commit()
            olt_b_id = olt_b.id
        h = _headers(ids.admin_id, "admin")
        async with _client() as c:
            r = await c.get("/api/onus?state=rx_warn", headers=h)
            serials = {o["serial_number"] for o in r.json()["items"]}
            assert ids.serial in serials
            assert f"R1820B{tag}B" not in serials
            # Ubah ambang OLT B: hanya hasil OLT B yang berubah.
            r = await c.patch(f"/api/olts/{olt_b_id}/settings", headers=h,
                              json={"signal_warn_dbm": -24.0})
            assert r.status_code == 200, r.text
            r = await c.get("/api/onus?state=rx_warn", headers=h)
            serials = {o["serial_number"] for o in r.json()["items"]}
            assert f"R1820B{tag}B" in serials
            # Settings rusak: settings OLT tetap 200 dengan default.
            async with SessionLocal() as db:
                olt_b_row = await db.get(Olt, olt_b_id)
                olt_b_row.settings = {"signal_warn_dbm": "abc"}
                await db.commit()
            r = await c.get(f"/api/olts/{olt_b_id}/settings", headers=h)
            assert r.status_code == 200
            assert r.json()["signal_warn_dbm"] == -30.0
    finally:
        await _cleanup(tag, ids)


class _OpticalDriver:
    def __init__(self, rx: float):
        self.rx = rx

    async def fetch_optical(self, slot, port):
        return [SimpleNamespace(slot=1, port=1, onu_id=1, rx_power_dbm=self.rx,
                                tx_power_dbm=2.0, olt_rx_power_dbm=-25.0,
                                temperature_c=None, voltage_v=None,
                                bias_current_ma=None)]


async def test_t4_reject_below_warning_once_on_first_optical():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    ids = await _seed(tag)
    try:
        async with SessionLocal() as db:
            olt = await db.get(Olt, ids.olt_id)
            olt.settings = {"reject_below_dbm": -27.0}
            onu = await db.get(Onu, ids.onu_id)
            onu.registered_at = datetime.now(UTC) - timedelta(hours=1)
            onu.rx_power_dbm = None
            await db.commit()
        async with SessionLocal() as db:
            olt = await db.get(Olt, ids.olt_id)
            out = await sync_service.sync_onu_optical(db, olt, _OpticalDriver(-29.0))
            await db.commit()
            assert out["reject_below_warnings"] == [ids.serial]
            out = await sync_service.sync_onu_optical(db, olt, _OpticalDriver(-29.0))
            await db.commit()
            assert out["reject_below_warnings"] == []
            n = await db.scalar(select(func.count(ActivityLog.id)).where(
                ActivityLog.action == "onu.signal_below_reject_threshold",
                ActivityLog.onu_id == ids.onu_id))
            assert n == 1
            onu = await db.get(Onu, ids.onu_id)
            assert onu.config_state == "success"  # tidak di-deauthorize
    finally:
        await _cleanup(tag, ids)


# ---------------------------------------------------------------- S10

async def test_s10_signal_history_sql_matches_python_reference():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    ids = await _seed(tag)
    try:
        base = datetime.now(UTC).replace(minute=0, second=0, microsecond=0) \
            - timedelta(minutes=30)
        async with SessionLocal() as db:
            db.add_all([
                OnuSignalHistory(onu_id=ids.onu_id, rx_power_dbm=-20.0,
                                 tx_power_dbm=2.0, status="online",
                                 sampled_at=base + timedelta(minutes=1)),
                OnuSignalHistory(onu_id=ids.onu_id, rx_power_dbm=None,
                                 status="los",
                                 sampled_at=base + timedelta(minutes=2)),
                OnuSignalHistory(onu_id=ids.onu_id, rx_power_dbm=5.0,
                                 tx_power_dbm=3.0, status="online",
                                 sampled_at=base + timedelta(minutes=3)),
                # Salinan Rx lama dari perubahan status (audit putaran
                # 5): tidak boleh ikut rata-rata Rx, tetapi statusnya
                # tetap menentukan status terburuk bucket.
                OnuSignalHistory(onu_id=ids.onu_id, rx_power_dbm=-30.0,
                                 olt_rx_power_dbm=-31.0, status="los",
                                 source="status_change",
                                 sampled_at=base + timedelta(minutes=4)),
                OnuSignalHistory(onu_id=ids.onu_id, rx_power_dbm=-22.0,
                                 status="offline",
                                 sampled_at=base + timedelta(minutes=31)),
            ])
            await db.commit()
        async with SessionLocal() as db:
            admin = await db.get(User, ids.admin_id)
            sql_points = await onu_service.signal_history(db, ids.serial, "7d", admin)
            rows = await onu_repo.signal_history(
                db, ids.onu_id, datetime.now(UTC) - timedelta(days=7))
            # Lebar bucket mengikuti SIGNAL_BUCKETS produksi (7d kini
            # 2 jam sejak 603759f), bukan angka tetap di tes.
            py_points = onu_service.aggregate_signal_points(
                rows, onu_service.SIGNAL_BUCKETS["7d"])
            # Rentang 48h tetap berbucket (30 menit sejak 603759f).
            points_48 = await onu_service.signal_history(db, ids.serial, "48h", admin)
        assert len(sql_points) == len(py_points)
        for a, b in zip(sql_points, py_points):
            assert a.sampled_at == b.sampled_at
            assert a.rx_power_dbm == b.rx_power_dbm
            assert a.tx_power_dbm == b.tx_power_dbm
            assert a.status == b.status
            assert a.sample_count == b.sample_count
        assert sum(p.sample_count for p in points_48) == 5
        # Salinan status_change (-30) tidak masuk rata-rata bucket
        # mana pun; rata-rata sahnya hanya -20 dan -22.
        assert all(p.rx_power_dbm in (None, -20.0, -21.0, -22.0)
                   for p in sql_points)
        assert any(p.status == "los" for p in sql_points)
    finally:
        await _cleanup(tag, ids)


# ---------------------------------------------------------------- T8

async def test_t8_replace_sn_conflict_after_cli_answers_device_changed():
    # replace-sn kini job (JOB_KINDS): bentrok sesudah CLI dijaga
    # worker replace_onu. Authorize bersamaan yang mendaftarkan serial
    # baru yang sama selama delete berjalan membuat authorize worker
    # menolak ConflictError; serial lama dipulihkan dan baris ditandai
    # failed (bukan mengklaim serial baru), log delete tetap tercatat.
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    ids = await _seed(tag)
    new_sn = f"NEW{tag}99"
    try:
        from app.drivers.types import DriverResult

        class _RacingDriver:
            async def delete(self, slot, port, onu_index):
                async with SessionLocal() as other:
                    other.add(Onu(
                        olt_id=ids.olt_id, pon_port_id=ids.pon_id, onu_index=7,
                        serial_number=new_sn, status="online",
                        config_state="success"))
                    await other.commit()
                return DriverResult(success=True, raw_command="no onu",
                                    raw_output="ok")

            async def authorize(self, req):
                return DriverResult(success=True, raw_command="onu",
                                    raw_output="ok")

        async with SessionLocal() as db:
            job = Job(job_type="replace_onu", olt_id=ids.olt_id,
                      onu_id=ids.onu_id,
                      payload={"serial_number": new_sn},
                      created_by=ids.admin_id,
                      run_after=datetime.now(UTC))
            db.add(job)
            await db.flush()
            with pytest.raises(ConflictError):
                await onu_service.replace_onu(db, job, _RacingDriver())
            onu = await db.get(Onu, ids.onu_id)
            assert onu.serial_number == ids.serial
            assert onu.config_state == "failed"
            n = await db.scalar(select(func.count(ActivityLog.id)).where(
                ActivityLog.onu_id == ids.onu_id,
                ActivityLog.action == "onu.replace.delete"))
            assert n == 1
    finally:
        await _cleanup(tag, ids)
