"""Putaran 96 area E (kinerja) + F (tes).

E1: daftar pool IP mem-parse ulang seluruh baris IP armada untuk
setiap pool (pool x ONU panggilan ipaddress); kini baris di-parse
sekali menjadi indeks per OLT dan query-nya DISTINCT.
E2: _transfer_masters membayar query per zone/preset (probe shared,
lookup pemilik baru, update per remap); kini seluruh pembacaan
dibatch dan penulisan ulang tautan satu UPDATE CASE.
E3: _ensure_unused VLAN menembak sampai tujuh scalar berurutan;
kini tujuh probe murah satu UNION ALL berlabel (probe jsonpath
tetap terpisah terakhir).
E4: /api/system/status membayar tiga round trip per poll header;
kini satu pernyataan.
E5: _row_for speed profile membayar tiga round trip berurutan;
kini satu pernyataan outerjoin + subquery hitungan.
F: anggaran statement jalur yang disentuh dipaku di Postgres
nyata supaya regresi N+1 is not lolos diam-diam.
"""

import ipaddress
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy import delete, event, text, update
from sqlalchemy.dialects import postgresql

from app.core.db import SessionLocal, engine
from app.core.exceptions import ConflictError, NotFoundError
from app.main import system_status
from app.models.job import Job
from app.models.network_masters import IpPool
from app.models.olt import Olt, PonPort
from app.models.onu import Onu
from app.models.onu_preset import OnuPreset
from app.models.onu_type import OnuType
from app.models.setting import Setting
from app.models.speed_profile import SpeedProfile
from app.models.splitter import Splitter
from app.models.user import User
from app.models.vlan import Vlan
from app.models.zone import Zone
from app.services import (
    job_service,
    network_master_service,
    olt_service,
    speed_profile_service,
    vlan_service,
)


async def _require_db() -> None:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception:
        pytest.skip("Postgres is not terjangkau")


def _tag() -> str:
    return uuid.uuid4().hex[:8]


def _sql(stmt) -> str:
    return str(stmt.compile(dialect=postgresql.dialect()))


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

    @property
    def selects(self) -> int:
        return sum(1 for s in self.statements
                   if s.strip().upper().startswith("SELECT"))


async def _seed_olt(db, tag: str, owner_id: int, suffix: str = "") -> tuple[Olt, PonPort]:
    olt = Olt(name=f"r96{tag}{suffix}", host="192.0.2.96", vendor="zte",
              model="C320", cli_username="x", cli_password_enc=b"x",
              snmp_community_enc=b"x", owner_id=owner_id,
              pon_port_count=16,
              cli_port=20000 + uuid.uuid4().int % 40000)
    db.add(olt)
    await db.flush()
    pon = PonPort(olt_id=olt.id, slot=1, port=1)
    db.add(pon)
    await db.flush()
    return olt, pon


# ---------------------------------------------------------------- E1


def test_ip_index_parse_sekali_semantik_sama(monkeypatch):
    rows = [(1, "10.0.0.5"), (1, "10.0.0.5"), (1, "bukan-ip"),
            (1, "2001:db8::1"), (2, "10.0.0.6"), (2, "10.0.1.6")]
    calls = []
    real = ipaddress.ip_address

    def counting(value):
        calls.append(value)
        return real(value)

    monkeypatch.setattr(ipaddress, "ip_address", counting)
    by_olt, flat = network_master_service._ip_index(rows)
    pool_a = SimpleNamespace(olt_id=1, cidr="10.0.0.0/24")
    pool_b = SimpleNamespace(olt_id=2, cidr="10.0.0.0/24")
    pool_g = SimpleNamespace(olt_id=None, cidr="10.0.0.0/24")
    assert network_master_service._used_from_index(
        pool_a, by_olt, flat) == {ipaddress.IPv4Address("10.0.0.5")}
    assert network_master_service._used_from_index(
        pool_b, by_olt, flat) == {ipaddress.IPv4Address("10.0.0.6")}
    assert network_master_service._used_from_index(
        pool_g, by_olt, flat) == {ipaddress.IPv4Address("10.0.0.5"),
                                  ipaddress.IPv4Address("10.0.0.6")}
    # Tiga pool dinilai, parse tetap sekali per baris (bukan 3x).
    assert len(calls) == len(rows)
    # Delegasi baris mentah memberi himpunan yang sama.
    assert network_master_service._used_from_rows(pool_g, rows) == {
        ipaddress.IPv4Address("10.0.0.5"), ipaddress.IPv4Address("10.0.0.6")}


class _RowsDb:
    def __init__(self):
        self.stmts = []

    async def execute(self, stmt):
        self.stmts.append(stmt)
        return [(1, "10.0.0.5")]


@pytest.mark.asyncio
async def test_onu_ip_rows_distinct_dan_scope():
    db = _RowsDb()
    user = SimpleNamespace(role="superadmin", id=1, admin_id=None)
    rows = await network_master_service._onu_ip_rows(db, "wan", user)
    assert rows == [(1, "10.0.0.5")]
    sql = _sql(db.stmts[0])
    assert "DISTINCT" in sql.upper()
    assert "wan_ip_address IS NOT NULL" in sql
    assert "deleted_at IS NULL" in sql


@pytest.mark.asyncio
async def test_list_ip_pools_semantik_dan_anggaran_db():
    await _require_db()
    tag = _tag()
    ids = SimpleNamespace(pool_ids=[], onu_ids=[], pon_ids=[],
                          olt_ids=[], user_ids=[])
    try:
        async with SessionLocal() as db:
            admin = User(username=f"r96p_{tag}", full_name=tag,
                         password_hash="x", role="superadmin")
            db.add(admin)
            await db.flush()
            ids.user_ids.append(admin.id)
            olt_a, pon_a = await _seed_olt(db, tag, admin.id, "a")
            olt_b, pon_b = await _seed_olt(db, tag, admin.id, "b")
            ids.olt_ids += [olt_a.id, olt_b.id]
            ids.pon_ids += [pon_a.id, pon_b.id]
            onus = [
                Onu(olt_id=olt_a.id, pon_port_id=pon_a.id, onu_index=1,
                    serial_number=f"R96{tag}A1", status="online",
                    config_state="success", wan_ip_address="10.99.0.5",
                    ip_address="10.98.0.6"),
                Onu(olt_id=olt_a.id, pon_port_id=pon_a.id, onu_index=2,
                    serial_number=f"R96{tag}A2", status="online",
                    config_state="success", wan_ip_address="10.99.0.6"),
                Onu(olt_id=olt_b.id, pon_port_id=pon_b.id, onu_index=1,
                    serial_number=f"R96{tag}B1", status="online",
                    config_state="success", wan_ip_address="10.99.0.5"),
                # Terhapus: tidak ikut terhitung.
                Onu(olt_id=olt_a.id, pon_port_id=pon_a.id, onu_index=3,
                    serial_number=f"R96{tag}A3", status="online",
                    config_state="success", wan_ip_address="10.99.0.1",
                    deleted_at=datetime.now(UTC)),
            ]
            db.add_all(onus)
            await db.flush()
            ids.onu_ids = [o.id for o in onus]
            pools = [
                IpPool(name=f"wan-a-{tag}", cidr="10.99.0.0/29", kind="wan",
                       olt_id=olt_a.id, gateway="10.99.0.1"),
                IpPool(name=f"wan-g-{tag}", cidr="10.99.0.0/29", kind="wan",
                       olt_id=None),
                IpPool(name=f"mgmt-{tag}", cidr="10.98.0.0/29",
                       kind="management", olt_id=olt_a.id),
            ]
            db.add_all(pools)
            await db.flush()
            ids.pool_ids = [p.id for p in pools]
            await db.commit()
            admin_id = admin.id
        async with SessionLocal() as db:
            viewer = await db.get(User, admin_id)
            with _QueryCounter() as counter:
                out = (await network_master_service.list_ip_pools_page(db, viewer))[0]
        by_name = {p.name: p for p in out}
        wan_a = by_name[f"wan-a-{tag}"]
        # Host /29: .1-.6; terpakai ONU aktif A .5,.6 (baris
        # terhapus .1 tidak terhitung), gateway .1 menempati host.
        # Putaran 178: used menghitung gateway juga (used+free=6).
        assert wan_a.used_addresses == 3
        assert wan_a.free_addresses == 3
        assert wan_a.next_free_ip == "10.99.0.2"
        wan_g = by_name[f"wan-g-{tag}"]
        # Global: IP .5 dari dua OLT menyatu satu alamat terpakai.
        assert wan_g.used_addresses == 2
        assert wan_g.next_free_ip == "10.99.0.1"
        mgmt = by_name[f"mgmt-{tag}"]
        assert mgmt.used_addresses == 1
        assert mgmt.next_free_ip == "10.98.0.1"
        # Pool 1 query + baris IP per jenis 2 query, berapa pun
        # pool-nya.
        assert counter.count <= 5, counter.statements
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(IpPool).where(
                IpPool.id.in_(ids.pool_ids or [0])))
            await db.execute(delete(Onu).where(
                Onu.id.in_(ids.onu_ids or [0])))
            await db.execute(delete(PonPort).where(
                PonPort.id.in_(ids.pon_ids or [0])))
            await db.execute(delete(Olt).where(
                Olt.id.in_(ids.olt_ids or [0])))
            await db.execute(delete(User).where(
                User.id.in_(ids.user_ids or [0])))
            await db.commit()


# ---------------------------------------------------------------- E3


class _EnsureDb:
    """DB palsu _ensure_unused: execute mengembalikan label rujukan
    yang disiapkan, scalar (probe jsonpath) mengembalikan nilai
    yang disiapkan, get mengembalikan pemilik preset."""

    def __init__(self, found, port_hit=None, owner_id=7):
        self._found = found
        self._port_hit = port_hit
        self._owner_id = owner_id
        self.executes = []
        self.scalars = []

    async def get(self, _model, _pk):
        return SimpleNamespace(owner_id=self._owner_id)

    async def execute(self, stmt):
        self.executes.append(stmt)
        return list(self._found)

    async def scalar(self, stmt):
        self.scalars.append(stmt)
        return self._port_hit


@pytest.mark.asyncio
async def test_ensure_unused_satu_union_prioritas_pesan():
    db = _EnsureDb([("wan", 9), ("primer", 3)])
    vlan = SimpleNamespace(id=5, vlan_id=200, olt_id=8)
    with pytest.raises(ConflictError) as exc:
        await vlan_service._ensure_unused(db, vlan)
    assert "primary VLAN" in str(exc.value)
    assert len(db.executes) == 1
    # Probe jsonpath tidak jalan bila probe murah sudah menolak.
    assert db.scalars == []
    sql = _sql(db.executes[0])
    assert "UNION ALL" in sql.upper()
    params = db.executes[0].compile(
        dialect=postgresql.dialect()).params.values()
    for label in ("primer", "profil", "preset", "layanan", "wan",
                  "tr069", "user_vlan"):
        assert label in params


@pytest.mark.asyncio
async def test_ensure_unused_bersih_lalu_probe_port():
    db = _EnsureDb([])
    vlan = SimpleNamespace(id=5, vlan_id=200, olt_id=None)
    await vlan_service._ensure_unused(db, vlan, reason="mengubah tipe")
    assert len(db.executes) == 1
    assert len(db.scalars) == 1  # jsonpath port_configs terakhir

    db2 = _EnsureDb([], port_hit=11)
    with pytest.raises(ConflictError) as exc:
        await vlan_service._ensure_unused(db2, vlan, reason="mengubah tipe")
    assert "port_configs" in str(exc.value)
    assert "mengubah tipe" in str(exc.value)


@pytest.mark.asyncio
async def test_ensure_unused_semantik_db():
    await _require_db()
    tag = _tag()
    ids = SimpleNamespace(onu_ids=[], pon_ids=[], olt_ids=[],
                          user_ids=[], vlan_ids=[], preset_ids=[],
                          type_ids=[])
    try:
        async with SessionLocal() as db:
            owner = User(username=f"r96v_{tag}", full_name=tag,
                         password_hash="x", role="admin")
            other = User(username=f"r96w_{tag}", full_name=tag,
                         password_hash="x", role="admin")
            db.add_all([owner, other])
            await db.flush()
            ids.user_ids = [owner.id, other.id]
            olt_a, pon_a = await _seed_olt(db, tag, owner.id, "a")
            olt_b, pon_b = await _seed_olt(db, tag, other.id, "b")
            ids.olt_ids = [olt_a.id, olt_b.id]
            ids.pon_ids = [pon_a.id, pon_b.id]
            vlan = Vlan(olt_id=olt_a.id, vlan_id=640, name=f"r96{tag}",
                        type="internet", is_active=True)
            db.add(vlan)
            await db.flush()
            ids.vlan_ids = [vlan.id]
            onu_a = Onu(olt_id=olt_a.id, pon_port_id=pon_a.id, onu_index=1,
                        serial_number=f"R96{tag}V1", status="online",
                        config_state="success", service_vlan_ids=[640])
            onu_b = Onu(olt_id=olt_b.id, pon_port_id=pon_b.id, onu_index=1,
                        serial_number=f"R96{tag}V2", status="online",
                        config_state="success", service_vlan_ids=[640])
            db.add_all([onu_a, onu_b])
            await db.flush()
            ids.onu_ids = [onu_a.id, onu_b.id]
            otype = OnuType(name=f"r96t_{tag}")
            db.add(otype)
            await db.flush()
            ids.type_ids = [otype.id]
            preset_other = OnuPreset(owner_id=other.id,
                                     name=f"r96p_{tag}",
                                     onu_type_id=otype.id, vlan=640)
            db.add(preset_other)
            await db.flush()
            ids.preset_ids = [preset_other.id]
            await db.commit()
            vlan_id, onu_a_id = vlan.id, onu_a.id
        async with SessionLocal() as db:
            vlan = await db.get(Vlan, vlan_id)
            # Rujukan service VLAN di OLT yang sama menghalangi.
            with pytest.raises(ConflictError) as exc:
                await vlan_service._ensure_unused(db, vlan)
            assert "service VLAN" in str(exc.value)
            # Lepas rujukan OLT A: rujukan OLT B dan preset tenant
            # lain tidak menghalangi VLAN OLT A.
            await db.execute(update(Onu).where(Onu.id == onu_a_id)
                             .values(service_vlan_ids=[]))
            await db.commit()
            with _QueryCounter() as counter:
                await vlan_service._ensure_unused(db, vlan)
            # get pemilik + UNION ALL + probe jsonpath.
            assert counter.count <= 3, counter.statements
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(Onu).where(
                Onu.id.in_(ids.onu_ids or [0])))
            await db.execute(delete(OnuPreset).where(
                OnuPreset.id.in_(ids.preset_ids or [0])))
            await db.execute(delete(OnuType).where(
                OnuType.id.in_(ids.type_ids or [0])))
            await db.execute(delete(Vlan).where(
                Vlan.id.in_(ids.vlan_ids or [0])))
            await db.execute(delete(PonPort).where(
                PonPort.id.in_(ids.pon_ids or [0])))
            await db.execute(delete(Olt).where(
                Olt.id.in_(ids.olt_ids or [0])))
            await db.execute(delete(User).where(
                User.id.in_(ids.user_ids or [0])))
            await db.commit()


# ---------------------------------------------------------------- E4


@pytest.mark.asyncio
async def test_system_status_satu_pernyataan():
    now = datetime.now(UTC)
    db = MagicMock()
    result = MagicMock()
    result.one = MagicMock(return_value=(now, 3, 1, now))
    captured = {}

    async def fake_execute(stmt):
        captured["stmt"] = stmt
        return result

    db.execute = AsyncMock(side_effect=fake_execute)
    db.get = AsyncMock()
    db.scalar = AsyncMock()
    user = User(id=1, username="uji", full_name="Uji",
                password_hash="x", role="superadmin")
    out = await system_status(SimpleNamespace(headers={}), user=user, db=db)
    assert out == {"worker_alive": True, "worker_heartbeat_at": now,
                   "jobs_pending": 3, "jobs_stalled": 1,
                   "last_poll_at": now}
    assert db.execute.await_count == 1
    assert db.get.await_count == 0
    assert db.scalar.await_count == 0
    sql = _sql(captured["stmt"])
    assert "FILTER" in sql.upper()
    assert "worker_heartbeat" in str(
        captured["stmt"].compile(dialect=postgresql.dialect()).params)
    assert "max(olts.last_sync_at)" in sql


@pytest.mark.asyncio
async def test_system_status_semantik_dan_anggaran_db():
    await _require_db()
    tag = _tag()
    ids = SimpleNamespace(job_ids=[], olt_ids=[], user_ids=[])
    old_hb = None
    try:
        async with SessionLocal() as db:
            admin = User(username=f"r96s_{tag}", full_name=tag,
                         password_hash="x", role="superadmin")
            db.add(admin)
            await db.flush()
            ids.user_ids.append(admin.id)
            olt, pon = await _seed_olt(db, tag, admin.id)
            ids.olt_ids.append(olt.id)
            ids.pon_ids = [pon.id]
            now = datetime.now(UTC)
            olt.last_sync_at = now - timedelta(minutes=5)
            old_hb = await db.get(Setting, "worker_heartbeat")
            old_hb = (dict(old_hb.value), old_hb.updated_at) \
                if old_hb is not None else None
            await db.merge(Setting(key="worker_heartbeat", value={}))
            await db.flush()
            await db.execute(update(Setting)
                             .where(Setting.key == "worker_heartbeat")
                             .values(updated_at=now))
            jobs = [
                Job(job_type="read_onu_status", status="pending",
                    olt_id=olt.id, payload={},
                    run_after=now - timedelta(minutes=10)),
                Job(job_type="read_onu_software", status="pending",
                    olt_id=olt.id, payload={},
                    run_after=now + timedelta(minutes=10)),
                Job(job_type="read_onu_running_config", status="running",
                    olt_id=olt.id, payload={}, run_after=now),
            ]
            db.add_all(jobs)
            await db.flush()
            ids.job_ids = [j.id for j in jobs]
            await db.commit()
            admin_id = admin.id
            sync_at = now - timedelta(minutes=5)
        async with SessionLocal() as db:
            viewer = await db.get(User, admin_id)
            with _QueryCounter() as counter:
                out = await system_status(SimpleNamespace(headers={}), user=viewer, db=db)
        assert out["worker_alive"] is True
        # Pending global bisa memuat job tes lain yang berjalan
        # bersamaan di DB yang sama: nilai OLT uji adalah lantai.
        assert out["jobs_pending"] >= 2
        assert out["jobs_stalled"] >= 1
        assert out["last_poll_at"] >= sync_at
        assert counter.count == 1, counter.statements
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(Job).where(
                Job.id.in_(ids.job_ids or [0])))
            await db.execute(delete(PonPort).where(
                PonPort.id.in_(getattr(ids, "pon_ids", []) or [0])))
            await db.execute(delete(Olt).where(
                Olt.id.in_(ids.olt_ids or [0])))
            await db.execute(delete(User).where(
                User.id.in_(ids.user_ids or [0])))
            if old_hb is None:
                await db.execute(delete(Setting).where(
                    Setting.key == "worker_heartbeat"))
            else:
                await db.merge(Setting(key="worker_heartbeat",
                                       value=old_hb[0]))
                await db.flush()
                await db.execute(update(Setting)
                                 .where(Setting.key == "worker_heartbeat")
                                 .values(updated_at=old_hb[1]))
            await db.commit()


# ---------------------------------------------------------------- E5


class _RowForDb:
    def __init__(self, row):
        self._row = row
        self.stmts = []

    async def execute(self, stmt):
        self.stmts.append(stmt)
        row = self._row
        return SimpleNamespace(first=lambda: row)


@pytest.mark.asyncio
async def test_row_for_satu_pernyataan():
    profile = SimpleNamespace(id=9, name="10M", direction="download",
                              speed_kbps=10000, olt_id=3, vlan_db_id=7,
                              device_profile_id=None, description=None,
                              is_active=True)
    # Bentuk baris list_one satu statement (putaran 562):
    # (profil, nama OLT, vlan_id, nama VLAN, hitungan, gerbang).
    db = _RowForDb((profile, "OLT A", 200, "NET", 4, True))
    viewer = SimpleNamespace(id=1, role="superadmin", admin_id=None)
    row = await speed_profile_service.list_one(db, profile.id, viewer)
    assert (row.olt_name, row.vlan_id, row.vlan_name,
            row.onu_count) == ("OLT A", 200, "NET", 4)
    assert len(db.stmts) == 1
    sql = _sql(db.stmts[0])
    assert "LEFT OUTER JOIN olts" in sql
    assert "LEFT OUTER JOIN vlans" in sql
    assert "download_speed_profile_id" in sql

    global_profile = SimpleNamespace(
        id=10, name="5M", direction="upload", speed_kbps=5000,
        olt_id=None, vlan_db_id=None, device_profile_id=None,
        description=None, is_active=True)
    db2 = _RowForDb((global_profile, None, None, None, 0, True))
    row2 = await speed_profile_service.list_one(
        db2, global_profile.id, viewer)
    assert (row2.olt_name, row2.vlan_id, row2.onu_count) == (None, None, 0)
    assert "upload_speed_profile_id" in _sql(db2.stmts[0])

    with pytest.raises(NotFoundError):
        await speed_profile_service.list_one(
            _RowForDb(None), profile.id, viewer)


@pytest.mark.asyncio
async def test_row_for_semantik_db():
    await _require_db()
    tag = _tag()
    ids = SimpleNamespace(onu_ids=[], pon_ids=[], olt_ids=[],
                          user_ids=[], vlan_ids=[], profile_ids=[])
    try:
        async with SessionLocal() as db:
            admin = User(username=f"r96r_{tag}", full_name=tag,
                         password_hash="x", role="superadmin")
            db.add(admin)
            await db.flush()
            ids.user_ids.append(admin.id)
            olt, pon = await _seed_olt(db, tag, admin.id)
            ids.olt_ids.append(olt.id)
            ids.pon_ids.append(pon.id)
            vlan = Vlan(olt_id=olt.id, vlan_id=700, name=f"r96{tag}",
                        type="internet", is_active=True)
            db.add(vlan)
            await db.flush()
            ids.vlan_ids.append(vlan.id)
            dl = SpeedProfile(name=f"r96dl{tag}", direction="download",
                              speed_kbps=10000, olt_id=olt.id,
                              vlan_db_id=vlan.id)
            ul = SpeedProfile(name=f"r96ul{tag}", direction="upload",
                              speed_kbps=5000, olt_id=olt.id)
            db.add_all([dl, ul])
            await db.flush()
            ids.profile_ids = [dl.id, ul.id]
            onus = [
                Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                    serial_number=f"R96{tag}R1", status="online",
                    config_state="success",
                    download_speed_profile_id=dl.id,
                    upload_speed_profile_id=ul.id),
                Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=2,
                    serial_number=f"R96{tag}R2", status="online",
                    config_state="success",
                    download_speed_profile_id=dl.id,
                    deleted_at=datetime.now(UTC)),
            ]
            db.add_all(onus)
            await db.flush()
            ids.onu_ids = [o.id for o in onus]
            await db.commit()
            dl_id, ul_id, olt_name = dl.id, ul.id, olt.name
            admin_id = admin.id
        async with SessionLocal() as db:
            viewer = SimpleNamespace(id=admin_id, role="superadmin",
                                     admin_id=None)
            with _QueryCounter() as counter:
                row = await speed_profile_service.list_one(db, dl_id, viewer)
            assert counter.count == 1, counter.statements
            assert (row.olt_name, row.vlan_id, row.vlan_name) == (
                olt_name, 700, f"r96{tag}")
            # ONU ter-soft-delete tidak terhitung.
            assert row.onu_count == 1
            row_ul = await speed_profile_service.list_one(db, ul_id, viewer)
            assert row_ul.onu_count == 1
            assert row_ul.vlan_id is None
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(Onu).where(
                Onu.id.in_(ids.onu_ids or [0])))
            await db.execute(delete(SpeedProfile).where(
                SpeedProfile.id.in_(ids.profile_ids or [0])))
            await db.execute(delete(Vlan).where(
                Vlan.id.in_(ids.vlan_ids or [0])))
            await db.execute(delete(PonPort).where(
                PonPort.id.in_(ids.pon_ids or [0])))
            await db.execute(delete(Olt).where(
                Olt.id.in_(ids.olt_ids or [0])))
            await db.execute(delete(User).where(
                User.id.in_(ids.user_ids or [0])))
            await db.commit()


# ---------------------------------------------------------------- E2


@pytest.mark.asyncio
async def test_transfer_masters_semantik_dan_anggaran_db():
    await _require_db()
    tag = _tag()
    user_ids: list[int] = []
    olt_ids: list[int] = []
    type_ids: list[int] = []
    try:
        async with SessionLocal() as db:
            old = User(username=f"r96o_{tag}", full_name=tag,
                       password_hash="x", role="admin")
            new = User(username=f"r96n_{tag}", full_name=tag,
                       password_hash="x", role="admin")
            other = User(username=f"r96x_{tag}", full_name=tag,
                         password_hash="x", role="admin")
            db.add_all([old, new, other])
            await db.flush()
            user_ids = [old.id, new.id, other.id]
            olt_a, pon_a = await _seed_olt(db, tag, old.id, "a")
            olt_b, pon_b = await _seed_olt(db, tag, old.id, "b")
            olt_ids = [olt_a.id, olt_b.id]
            otype = OnuType(name=f"r96t_{tag}")
            db.add(otype)
            await db.flush()
            type_ids = [otype.id]

            def zone(owner_id, name):
                z = Zone(owner_id=owner_id, name=f"{name}{tag}")
                db.add(z)
                return z

            z1 = zone(old.id, "Z1")
            z2 = zone(old.id, "Z2")
            z3 = zone(old.id, "Z3")
            z3n = zone(new.id, "Z3")
            z4 = zone(other.id, "Z4")
            extras = [zone(old.id, f"ZX{i}") for i in range(8)]
            await db.flush()
            s_a = Splitter(olt_id=olt_a.id, zone_id=z2.id,
                           name=f"SA{tag}", type="odp")
            s_b = Splitter(olt_id=olt_b.id, zone_id=None,
                           name=f"SB{tag}", type="odp")
            db.add_all([s_a, s_b])
            await db.flush()

            def preset(owner_id, name, **kw):
                p = OnuPreset(owner_id=owner_id, name=f"{name}{tag}",
                              onu_type_id=otype.id, **kw)
                db.add(p)
                return p

            p1 = preset(old.id, "P1", zone_id=z1.id)
            p2 = preset(old.id, "P2", zone_id=z2.id)
            p3 = preset(old.id, "P3")
            p3n = preset(new.id, "P3")
            p4 = preset(old.id, "P4", splitter_id=s_b.id)
            await db.flush()

            idx = 0

            def onu_a(**kw):
                nonlocal idx
                idx += 1
                o = Onu(olt_id=olt_a.id, pon_port_id=pon_a.id,
                        onu_index=idx, serial_number=f"R96{tag}A{idx}",
                        status="online", config_state="success", **kw)
                db.add(o)
                return o

            a1 = onu_a(zone_id=z1.id, preset_id=p1.id)
            a2 = onu_a(zone_id=z2.id, preset_id=p2.id, splitter_id=s_a.id)
            a3 = onu_a(zone_id=z2.id, deleted_at=datetime.now(UTC))
            a4 = onu_a(zone_id=z3.id)
            a5 = onu_a(zone_id=z4.id)
            a6 = onu_a(preset_id=p3.id)
            a7 = onu_a(preset_id=p4.id)
            extra_onus = [onu_a(zone_id=z.id) for z in extras]
            b1 = Onu(olt_id=olt_b.id, pon_port_id=pon_b.id, onu_index=1,
                     serial_number=f"R96{tag}B1", status="online",
                     config_state="success", zone_id=z2.id,
                     preset_id=p2.id)
            db.add(b1)
            await db.flush()
            await db.commit()
            keep = SimpleNamespace(
                old=old.id, new=new.id, other=other.id,
                olt_a=olt_a.id, z1=z1.id, z2=z2.id, z3=z3.id,
                z3n=z3n.id, z4=z4.id, extras=[z.id for z in extras],
                s_a=s_a.id, p1=p1.id, p2=p2.id, p3n=p3n.id, p4=p4.id,
                a1=a1.id, a2=a2.id, a3=a3.id, a4=a4.id, a5=a5.id,
                a6=a6.id, a7=a7.id, b1=b1.id,
                extra_onus=[o.id for o in extra_onus])
        async with SessionLocal() as db:
            with _QueryCounter() as counter:
                out = await olt_service._transfer_masters(
                    db, keep.olt_a, keep.old, keep.new)
            await db.commit()
        # presets_stranded (putaran 226): preset pemilik lama
        # yang terikat OLT ini lewat splitter/profil/VLAN tanpa
        # dirujuk ONU OLT ini; fixture ini tidak punya yang
        # seperti itu, jadi 0 (putaran 240 F menyelaraskan
        # asersi dengan kunci hasil yang baru).
        assert out == {"zones_moved": 9, "zones_cloned": 2,
                       "presets_moved": 2, "presets_cloned": 1,
                       "presets_stranded": 0}
        # SELECT konstan berapa pun zone/preset: pembacaan
        # terbatch (id, preset, zone splitter, shared preset,
        # zone, zone pemilik baru, 3 shared zone, preset pemilik
        # baru, splitter preset) ditambah semesta preset
        # terdampar putaran 226 (kandidat, cakupan sesudah
        # transfer, splitter/profil/VLAN per-OLT) yang tetap
        # konstan: terukur 13 pada fixture ini (putaran 240 F).
        # Putaran 294 B294-1 menambah select kunci FOR UPDATE
        # terbatch semesta splitter/preset/zone + hitung ulang
        # zone dari keadaan terkunci (tetap konstan, bukan
        # per baris): terukur 18 pada fixture ini (putaran 298).
        assert counter.selects <= 18, counter.statements
        async with SessionLocal() as db:
            assert (await db.get(Zone, keep.z1)).owner_id == keep.new
            for zid in keep.extras:
                assert (await db.get(Zone, zid)).owner_id == keep.new
            assert (await db.get(Zone, keep.z2)).owner_id == keep.old
            assert (await db.get(Zone, keep.z3)).owner_id == keep.old
            assert (await db.get(Zone, keep.z4)).owner_id == keep.other
            a2 = await db.get(Onu, keep.a2)
            a3 = await db.get(Onu, keep.a3)
            a4 = await db.get(Onu, keep.a4)
            a5 = await db.get(Onu, keep.a5)
            a6 = await db.get(Onu, keep.a6)
            b1 = await db.get(Onu, keep.b1)
            z2_clone = await db.get(Zone, a2.zone_id)
            assert z2_clone.owner_id == keep.new
            assert z2_clone.name == f"Z2{tag}"
            # ONU ter-soft-delete ikut dialihkan (UPDATE lama tanpa
            # saringan deleted_at, dipertahankan).
            assert a3.zone_id == z2_clone.id
            assert b1.zone_id == keep.z2
            assert (await db.get(Splitter, keep.s_a)).zone_id == z2_clone.id
            assert a4.zone_id == keep.z3n
            z4_clone = await db.get(Zone, a5.zone_id)
            assert z4_clone.owner_id == keep.new
            assert z4_clone.name == f"Z4{tag}"
            p1 = await db.get(OnuPreset, keep.p1)
            assert p1.owner_id == keep.new and p1.zone_id == keep.z1
            assert (await db.get(OnuPreset, keep.p2)).owner_id == keep.old
            p2_clone = await db.get(OnuPreset, a2.preset_id)
            assert p2_clone.owner_id == keep.new
            assert p2_clone.zone_id == z2_clone.id
            assert b1.preset_id == keep.p2
            assert a6.preset_id == keep.p3n
            p4 = await db.get(OnuPreset, keep.p4)
            assert p4.owner_id == keep.new and p4.splitter_id is None
            for oid, zid in zip(keep.extra_onus, keep.extras):
                assert (await db.get(Onu, oid)).zone_id == zid
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(Onu).where(
                Onu.olt_id.in_(olt_ids or [0])))
            await db.execute(delete(OnuPreset).where(
                OnuPreset.owner_id.in_(user_ids or [0])))
            await db.execute(delete(Splitter).where(
                Splitter.olt_id.in_(olt_ids or [0])))
            await db.execute(delete(Zone).where(
                Zone.owner_id.in_(user_ids or [0])))
            await db.execute(delete(PonPort).where(
                PonPort.olt_id.in_(olt_ids or [0])))
            await db.execute(delete(Olt).where(
                Olt.id.in_(olt_ids or [0])))
            await db.execute(delete(OnuType).where(
                OnuType.id.in_(type_ids or [0])))
            await db.execute(delete(User).where(
                User.id.in_(user_ids or [0])))
            await db.commit()


# ---------------------------------------------------------------- F


@pytest.mark.asyncio
async def test_list_jobs_anggaran_statement_db():
    """Daftar job adalah jalur panas halaman Jobs: satu query
    halaman (window count), validasi filter OLT satu probe."""
    await _require_db()
    tag = _tag()
    ids = SimpleNamespace(job_ids=[], pon_ids=[], olt_ids=[],
                          user_ids=[])
    try:
        async with SessionLocal() as db:
            admin = User(username=f"r96j_{tag}", full_name=tag,
                         password_hash="x", role="superadmin")
            db.add(admin)
            await db.flush()
            ids.user_ids.append(admin.id)
            olt, pon = await _seed_olt(db, tag, admin.id)
            ids.olt_ids.append(olt.id)
            ids.pon_ids.append(pon.id)
            jobs = [Job(job_type="read_onu_status", status="success",
                        olt_id=olt.id, payload={},
                        run_after=datetime.now(UTC)) for _ in range(3)]
            db.add_all(jobs)
            await db.flush()
            ids.job_ids = [j.id for j in jobs]
            await db.commit()
            olt_id = olt.id
        async with SessionLocal() as db:
            with _QueryCounter() as counter:
                rows, total = await job_service.list_jobs_with_total(
                    db, None, olt_id=olt_id, limit=50, offset=0)
            assert total == 3
            assert [j.id for j in rows] == sorted(ids.job_ids,
                                                  reverse=True)
            assert counter.count <= 3, counter.statements
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(Job).where(
                Job.id.in_(ids.job_ids or [0])))
            await db.execute(delete(PonPort).where(
                PonPort.id.in_(ids.pon_ids or [0])))
            await db.execute(delete(Olt).where(
                Olt.id.in_(ids.olt_ids or [0])))
            await db.execute(delete(User).where(
                User.id.in_(ids.user_ids or [0])))
            await db.commit()
