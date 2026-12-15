"""Putaran 64 (rotasi backend A API + B lapisan data).

Fokus audit jalur baru sejak putaran 61 (driver per model C300/C320,
metrik ringan/penuh, adopsi metadata SNMP, adopsi massal):

- Cap last_full_inventory_at memakai predikat snapshot utuh yang
  sama dengan auto-hapus: bacaan state kosong (state_total=0) dan
  serial ganda antarposisi (seen menyusut dari total) is not lagi
  memajukan cap walau state_unresolved=0.
- Adopsi massal: snapshot ber-serial ganda or berposisi ganda
  dilewati sebelum eviksi pemilik posisi dan dihitung jujur,
  not dibuang diam-diam ON CONFLICT after eviksi terlanjur
  jalan.
- Metadata SNMP: ONU yang berpindah posisi (serial sama, posisi
  baru kosong) dipindahkan siklus itu juga dengan penjaga job
  aktif/duplikat/posisi berpenghuni; INSERT massal per 500 baris
  seperti adopsi inventaris.
- PATCH OLT menerima koreksi vendor/model dengan validasi create
  (kanonisasi + 501 tanpa driver) sebelum tulis apa pun; driver
  berganti mereset cap inventaris penuh dan memulai rantai
  sinkron ulang.

Tes DB nyata skip bila Postgres mati (pola test_round62_cd).
"""

import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from pydantic import ValidationError
from sqlalchemy import delete, select, text

from app.core.db import SessionLocal, engine
from app.core.exceptions import NotSupportedError
from app.drivers.types import (
    OltHealth,
    OltInventory,
    OltProvisioning,
    OnuMetadataSample,
    OnuSnapshot,
)
from app.models.olt import Olt, PonPort
from app.models.onu import Onu, OnuSignalHistory
from app.models.user import User
from app.schemas.olt import OltUpdate
from app.services import olt_service, sync_service


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


# --- B: fake adopsi inventaris ----------------------------------------------


class _Olt:
    id = 64
    status = None
    last_sync_at = None
    last_error = None


class _Result:
    rowcount = 1

    def __init__(self, rows=()):
        self._rows = list(rows)

    def scalars(self):
        rows = self._rows

        class _Scalars:
            def __iter__(self):
                return iter(rows)

            def all(self):
                return list(rows)

        return _Scalars()

    def all(self):
        return list(self._rows)

    def __iter__(self):
        return iter(self._rows)


def _insert_rows(stmt):
    params = stmt.compile().params
    if "serial_number_m0" not in params:
        return [params]
    rows, idx = [], 0
    while f"serial_number_m{idx}" in params:
        suffix = f"_m{idx}"
        rows.append({k[: -len(suffix)]: v for k, v in params.items()
                     if k.endswith(suffix)})
        idx += 1
    return rows


class _AdoptDb:
    """Session at least adopsi: PON 6/1 ada (id 9), baris existing
    dan job aktif bisa diatur; INSERT dicatat sebagai objek."""

    def __init__(self, existing=(), active_job_ids=()):
        self.existing = list(existing)
        self.active_job_ids = list(active_job_ids)
        self.added: list = []
        self.insert_statements = 0

    async def execute(self, stmt):
        text_stmt = str(stmt)
        low = text_stmt.strip().lower()
        if low.startswith("select") and "pon_ports" in low \
                and "join" not in low:
            return _Result([(6, 1, 9)])
        if "INSERT INTO onus" in text_stmt:
            self.insert_statements += 1
            rows = _insert_rows(stmt)
            self.added.extend(SimpleNamespace(**row) for row in rows)
            result = _Result([(900 + i, row.get("serial_number"))
                               for i, row in enumerate(rows)])
            result.rowcount = len(rows)
            return result
        if low.startswith("select") and "from onus" in low:
            return _Result(self.existing)
        if low.startswith("select") and "from jobs" in low:
            return _Result(self.active_job_ids)
        return _Result()

    def add(self, obj):
        self.added.append(obj)

    async def scalar(self, stmt):
        return None

    async def flush(self):
        for obj in self.added:
            if getattr(obj, "id", None) is None:
                obj.id = 500 + len(
                    [o for o in self.added
                     if getattr(o, "id", None) is not None])

    def begin_nested(self):
        @asynccontextmanager
        async def _savepoint():
            yield

        return _savepoint()


class _ExistingOnu(SimpleNamespace):
    def __init__(self, serial, onu_index, **kw):
        super().__init__(
            id=kw.pop("id", 71), serial_number=serial, pon_port_id=9,
            onu_index=onu_index, status="online", config_state="success",
            onu_type=None, onu_type_id=None, name=None, customer_name=None,
            description=None, device_name=None, device_description=None,
            admin_state=None, mgmt_ip_mode=None, ip_address=None,
            wan_ip_address=None, wan_mode=None, onu_mode=None,
            pppoe_username=None, pppoe_password_enc=None, wan_vlan=None,
            service_port_indices=None, wan_remote_access=False,
            last_sync_at=datetime.now(UTC), last_seen_at=None,
            last_down_at=None, last_down_reason=None, deleted_at=None,
            rx_power_dbm=None, tx_power_dbm=None, olt_rx_power_dbm=None,
            temperature_c=None, voltage_v=None, bias_current_ma=None,
            **kw)


def _patch_adopt(monkeypatch):
    async def fake_lock(db, _olt_id, claim=None):
        return None

    monkeypatch.setattr(
        sync_service.olt_repo, "lock_olt_for_write_phase", fake_lock)


def _snap(serial, onu_id, status="online"):
    return OnuSnapshot(slot=6, port=1, onu_id=onu_id,
                       serial_number=serial, status=status)


@pytest.mark.asyncio
async def test_snapshot_state_kosong_tidak_utuh(monkeypatch):
    _patch_adopt(monkeypatch)
    inv = OltInventory(onus=[], vlan_ids=[], state_total=0,
                       state_unresolved=0)
    out = await sync_service._apply_adoption(
        _AdoptDb(), _Olt(), inv, {}, datetime.now(UTC))
    assert out["snapshot_complete"] is False
    assert out["onus_added"] == 0


@pytest.mark.asyncio
async def test_snapshot_seen_menyusut_tidak_utuh(monkeypatch):
    _patch_adopt(monkeypatch)
    inv = OltInventory(onus=[_snap("TEST00000001", 1)], vlan_ids=[],
                       state_total=2, state_unresolved=0)
    out = await sync_service._apply_adoption(
        _AdoptDb(), _Olt(), inv, {}, datetime.now(UTC))
    assert out["snapshot_complete"] is False
    assert out["onus_added"] == 1


@pytest.mark.asyncio
async def test_snapshot_utuh_penuh(monkeypatch):
    _patch_adopt(monkeypatch)
    inv = OltInventory(onus=[_snap("TEST00000001", 1)], vlan_ids=[],
                       state_total=1, state_unresolved=0)
    out = await sync_service._apply_adoption(
        _AdoptDb(), _Olt(), inv, {}, datetime.now(UTC))
    assert out["snapshot_complete"] is True
    assert out["onus_added"] == 1


@pytest.mark.asyncio
async def test_serial_ganda_snapshot_tidak_mengeviksi(monkeypatch):
    """Serial sama di dua posisi: duplikat kedua dilewati sebelum
    eviksi, pemilik posisi kedua is not di-offline-kan dan tidak
    ter-auto-hapus (snapshot memang is not utuh)."""
    _patch_adopt(monkeypatch)
    owner = _ExistingOnu("TEST00000009", 2)
    db = _AdoptDb(existing=[owner])
    inv = OltInventory(
        onus=[_snap("TEST00000001", 1), _snap("TEST00000001", 2)],
        vlan_ids=[], state_total=2, state_unresolved=0)
    out = await sync_service._apply_adoption(
        db, _Olt(), inv, {}, datetime.now(UTC))
    assert out["onus_added"] == 1
    assert out["onus_skipped_duplicate_snapshot"] == 1
    assert out["onus_auto_deleted"] == 0
    assert owner.onu_index == 2
    assert owner.status == "online"
    assert owner.deleted_at is None
    inserted = [o for o in db.added if hasattr(o, "serial_number")]
    assert [o.onu_index for o in inserted] == [1]


@pytest.mark.asyncio
async def test_posisi_ganda_snapshot_dilewati(monkeypatch):
    _patch_adopt(monkeypatch)
    inv = OltInventory(
        onus=[_snap("TEST00000001", 1), _snap("TEST00000002", 1)],
        vlan_ids=[], state_total=2, state_unresolved=0)
    out = await sync_service._apply_adoption(
        _AdoptDb(), _Olt(), inv, {}, datetime.now(UTC))
    assert out["onus_added"] == 1
    assert out["onus_skipped_duplicate_snapshot"] == 1


# --- B: cap metrik memakai predikat utuh -------------------------------------


class _MetricsDb:
    async def commit(self):
        pass

    async def rollback(self):
        pass

    async def refresh(self, _obj):
        pass


def _metrics_olt():
    return SimpleNamespace(
        id=64, host="192.0.2.64", cli_port=22, snmp_port=161,
        cpu_pct=None, ram_pct=None, temperature_c=None,
        uptime_seconds=None, software_version=None, sys_name=None,
        sys_location=None, cards=None, uplink_ports=None,
        health_cli_at=None, health_snmp_at=None,
        last_full_inventory_at=None)


class _BaseDriver:
    async def fetch_health(self):
        return OltHealth(cpu_pct=10.0, snmp_read=True)

    async def fetch_optical(self, slot, port):
        return []

    async def fetch_provisioning(self):
        return OltProvisioning(profiles=[], onus={})

    async def list_pon_ports(self):
        return []

    async def fetch_inventory(self):
        return OltInventory(onus=[], vlan_ids=[], state_total=0,
                            state_unresolved=0)


def _patch_metrics(monkeypatch, adopt_result):
    async def fake_optical(db, olt, driver, **_kw):
        return {"olt_marked_ok": True}

    async def fake_metadata(db, olt, driver, **_kw):
        return {}

    async def fake_lock(db, _olt_id, claim=None):
        return None

    async def fake_upsert(db, _olt_id, _ports, _now):
        return None

    async def fake_refresh(db, olt, driver, prefetched=None):
        return 0

    async def fake_pre_fetch(db, olt):
        return {}

    async def fake_apply(db, olt, inv, pre, now, **_kw):
        return adopt_result

    monkeypatch.setattr(sync_service, "_adoption_pre_fetch", fake_pre_fetch)
    monkeypatch.setattr(sync_service, "_apply_adoption", fake_apply)
    monkeypatch.setattr(sync_service, "sync_onu_optical", fake_optical)
    monkeypatch.setattr(sync_service.onboarding_sync, "sync_onu_metadata",
                        fake_metadata)
    monkeypatch.setattr(sync_service.olt_repo, "lock_olt_for_write_phase",
                        fake_lock)
    monkeypatch.setattr(sync_service, "_upsert_pon_ports", fake_upsert)
    monkeypatch.setattr(sync_service, "_refresh_pon_oper_states",
                        fake_refresh)
    monkeypatch.setattr(sync_service, "_mark_olt_ok", lambda olt, now: None)


@pytest.mark.asyncio
async def test_cap_tidak_maju_pada_state_kosong(monkeypatch):
    sentinel = datetime(2026, 12, 5, 8, 0, tzinfo=UTC)
    _patch_metrics(monkeypatch, {
        "onus_added": 0, "state_total": 0, "state_unresolved": 0,
        "snapshot_complete": False, "description_changed_onu_ids": []})
    olt = _metrics_olt()
    olt.last_full_inventory_at = sentinel
    await sync_service.sync_olt_metrics(
        _MetricsDb(), olt, _BaseDriver(), full=True)
    assert olt.last_full_inventory_at == sentinel


@pytest.mark.asyncio
async def test_cap_maju_pada_snapshot_utuh(monkeypatch):
    sentinel = datetime(2026, 12, 5, 8, 0, tzinfo=UTC)
    _patch_metrics(monkeypatch, {
        "onus_added": 1, "state_total": 1, "state_unresolved": 0,
        "snapshot_complete": True, "description_changed_onu_ids": []})
    olt = _metrics_olt()
    olt.last_full_inventory_at = sentinel
    await sync_service.sync_olt_metrics(
        _MetricsDb(), olt, _BaseDriver(), full=True)
    assert olt.last_full_inventory_at > sentinel


# --- B: metadata SNMP pindah posisi + INSERT per 500 -------------------------


class _MetaDb:
    """Session at least metadata: peta posisi, kandidat serial,
    penghuni posisi tujuan, job aktif, UPDATE/INSERT dicatat."""

    def __init__(self, *, position_rows=(), candidate_rows=(),
                 occupied=(), active_job_ids=(), pon_rows=((6, 1, 9),)):
        self.position_rows = list(position_rows)
        self.candidate_rows = list(candidate_rows)
        self.occupied = list(occupied)
        self.active_job_ids = list(active_job_ids)
        self.pon_rows = list(pon_rows)
        self.updates: list[dict] = []
        self.insert_statements = 0
        self._next_id = 900

    async def execute(self, stmt):
        text_stmt = str(stmt)
        low = text_stmt.strip().lower()
        if "INSERT INTO onus" in text_stmt:
            self.insert_statements += 1
            rows = _insert_rows(stmt)
            ids = list(range(self._next_id, self._next_id + len(rows)))
            self._next_id += len(rows)
            return _Result([(i, row.get("serial_number"))
                            for i, row in zip(ids, rows)])
        if low.startswith("update onus"):
            self.updates.append(stmt.compile().params)
            return _Result()
        if low.startswith("select") and "join" in low:
            return _Result(self.position_rows)
        if "upper(onus.serial_number)" in low:
            return _Result(self.candidate_rows)
        if low.startswith("select") and "from jobs" in low:
            return _Result(self.active_job_ids)
        if low.startswith("select") and "onus.pon_port_id" in low \
                and "onus.onu_index" in low:
            return _Result(self.occupied)
        if low.startswith("select") and "pon_ports" in low:
            return _Result(self.pon_rows)
        return _Result()

    async def scalar(self, stmt):
        return None

    async def flush(self):
        pass

    def begin_nested(self):
        @asynccontextmanager
        async def _savepoint():
            yield

        return _savepoint()


def _meta_driver(samples):
    class _Driver:
        async def fetch_onu_metadata(self):
            return samples

        async def fetch_provisioning(self):
            return OltProvisioning(profiles=[], onus={})

    return _Driver()


def _patch_meta(monkeypatch):
    async def fake_lock(db, _olt_id, claim=None):
        return None

    async def fake_derived(db, olt, driver, **_kw):
        return {}

    monkeypatch.setattr(
        sync_service.olt_repo, "lock_olt_for_write_phase", fake_lock)
    monkeypatch.setattr(
        sync_service.onboarding_sync, "sync_onu_metadata", fake_derived)


def _sample(serial, onu_id, slot=6, port=1):
    return OnuMetadataSample(slot=slot, port=port, onu_id=onu_id,
                             name=None, description=None, onu_type=None,
                             serial_number=serial)


@pytest.mark.asyncio
async def test_metadata_onu_pindah_posisi_diadopsi(monkeypatch):
    _patch_meta(monkeypatch)
    serial = "TEST00000001"
    db = _MetaDb(
        position_rows=[(6, 1, _ExistingOnu(serial, 1, id=7))],
        candidate_rows=[(7, serial, 9, 1)],
        occupied=[(9, 1)])
    out = await sync_service.sync_onu_metadata_snmp(
        db, _Olt(), _meta_driver([_sample(serial, 5)]))
    assert out["moved"] == 1
    assert out["moved_skipped"] == 0
    assert out["inserted"] == 0
    assert len(db.updates) == 1
    params = db.updates[0]
    assert params["pon_port_id"] == 9
    assert params["onu_index"] == 5


@pytest.mark.asyncio
async def test_metadata_pindah_ditahan_job_aktif(monkeypatch):
    _patch_meta(monkeypatch)
    serial = "TEST00000001"
    db = _MetaDb(
        position_rows=[(6, 1, _ExistingOnu(serial, 1, id=7))],
        candidate_rows=[(7, serial, 9, 1)],
        occupied=[(9, 1)],
        active_job_ids=[7])
    out = await sync_service.sync_onu_metadata_snmp(
        db, _Olt(), _meta_driver([_sample(serial, 5)]))
    assert out["moved"] == 0
    assert out["moved_skipped"] == 1
    assert db.updates == []


@pytest.mark.asyncio
async def test_metadata_pindah_ditahan_duplikat_serial(monkeypatch):
    """Serial cocok di posisi tersimpan DAN muncul di posisi lain:
    duplikat device, not pindah."""
    _patch_meta(monkeypatch)
    serial = "TEST00000001"
    db = _MetaDb(
        position_rows=[(6, 1, _ExistingOnu(serial, 1, id=7))],
        candidate_rows=[(7, serial, 9, 1)],
        occupied=[(9, 1)])
    out = await sync_service.sync_onu_metadata_snmp(
        db, _Olt(), _meta_driver([_sample(serial, 1), _sample(serial, 5)]))
    assert out["matched"] == 1
    assert out["moved"] == 0
    assert out["moved_skipped"] == 1
    assert db.updates == []


@pytest.mark.asyncio
async def test_metadata_insert_per_500(monkeypatch):
    _patch_meta(monkeypatch)
    samples = [
        _sample(f"TESTSN{i:08d}", (i % 256) + 1, port=1 + (i // 256) % 5)
        for i in range(1200)]
    db = _MetaDb(pon_rows=[(6, p, 100 + p) for p in range(1, 6)])
    out = await sync_service.sync_onu_metadata_snmp(
        db, _Olt(), _meta_driver(samples))
    assert db.insert_statements == 3
    assert out["inserted"] == 1200
    assert out["moved"] == 0


# --- A: PATCH OLT koreksi vendor/model ---------------------------------------


def test_skema_patch_model_vendor():
    body = OltUpdate(model="ZXA10 C300")
    assert body.model == "ZXA10 C300"
    with pytest.raises(ValidationError):
        OltUpdate(model="")
    with pytest.raises(ValidationError):
        OltUpdate(vendor="huawei")
    with pytest.raises(ValidationError):
        OltUpdate(model=None)


class _UpdateDb:
    def __init__(self):
        self.commits = 0
        self.rollbacks = 0

    async def flush(self):
        pass

    async def commit(self):
        self.commits += 1

    async def rollback(self):
        self.rollbacks += 1

    async def refresh(self, _obj):
        pass


def _patch_update(monkeypatch, olt):
    async def fake_get_olt(db, olt_id, user):
        return olt

    async def fake_lock(db, _olt_id, claim=None):
        return olt

    async def fake_log(db, **_kw):
        return None

    chains: list[dict] = []

    async def fake_chain(db, olt_id, *, trigger, created_by):
        chains.append({"olt_id": olt_id, "trigger": trigger})
        return {}

    async def fake_refresh_actor(db, user):
        return None

    monkeypatch.setattr(olt_service, "get_olt", fake_get_olt)
    monkeypatch.setattr(olt_service, "_refresh_actor", fake_refresh_actor)
    monkeypatch.setattr(olt_service.olt_repo, "lock_olt", fake_lock)
    monkeypatch.setattr(olt_service, "log_activity", fake_log)
    monkeypatch.setattr(olt_service.olt_onboarding, "start_chain",
                        fake_chain)
    return chains


def _update_olt_obj():
    return SimpleNamespace(
        id=64, name="OLT64", host="192.0.2.64", vendor="zte",
        model="C320", is_active=True, owner_id=3,
        last_full_inventory_at=datetime(2026, 12, 5, 8, 0, tzinfo=UTC))


@pytest.mark.asyncio
async def test_patch_model_tanpa_driver_501_tanpa_tulis(monkeypatch):
    olt = _update_olt_obj()
    chains = _patch_update(monkeypatch, olt)
    db = _UpdateDb()
    with pytest.raises(NotSupportedError):
        await olt_service.update_olt(
            db, 64, OltUpdate(model="C999", name="Nama Baru"),
            SimpleNamespace(id=3, role="admin"))
    # 501 sebelum _apply: tidak ada field PATCH ini yang tertulis.
    assert olt.model == "C320"
    assert olt.name == "OLT64"
    assert db.commits == 0
    assert chains == []


@pytest.mark.asyncio
async def test_patch_model_kanonis_resync_dan_cap_reset(monkeypatch):
    olt = _update_olt_obj()
    chains = _patch_update(monkeypatch, olt)
    db = _UpdateDb()
    out = await olt_service.update_olt(
        db, 64, OltUpdate(model="zxa10 c300"),
        SimpleNamespace(id=3, role="admin"))
    assert out.model == "C300"
    assert olt.last_full_inventory_at is None
    assert db.commits == 1
    assert chains == [{"olt_id": 64, "trigger": "reconnect"}]


@pytest.mark.asyncio
async def test_patch_model_sama_tidak_menulis(monkeypatch):
    olt = _update_olt_obj()
    chains = _patch_update(monkeypatch, olt)
    db = _UpdateDb()
    out = await olt_service.update_olt(
        db, 64, OltUpdate(model="ZXA10 C320"),
        SimpleNamespace(id=3, role="admin"))
    assert out.model == "C320"
    assert olt.last_full_inventory_at is not None
    assert db.commits == 0
    assert db.rollbacks == 1
    assert chains == []


# --- DB nyata: pindah posisi metadata ----------------------------------------


async def _seed_olt(tag: str):
    async with SessionLocal() as db:
        owner = User(username=f"r64_{tag}", full_name=tag,
                     password_hash="x", role="admin")
        db.add(owner)
        await db.flush()
        olt = Olt(name=f"r64_{tag}", host="192.0.2.64", vendor="zte",
                  model="C320", cli_username="x", cli_password_enc=b"x",
                  snmp_community_enc=b"x", owner_id=owner.id,
                  pon_port_count=16, is_active=True,
                  cli_port=44000 + int(tag, 16) % 9000)
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        db.add(pon)
        await db.commit()
        return owner, olt, pon


async def _cleanup(tag: str):
    async with SessionLocal() as db:
        olt_ids = [r[0] for r in await db.execute(
            text("SELECT id FROM olts WHERE name = :n"), {"n": f"r64_{tag}"})]
        for olt_id in olt_ids:
            onu_ids = [r[0] for r in await db.execute(
                text("SELECT id FROM onus WHERE olt_id = :i"), {"i": olt_id})]
            if onu_ids:
                await db.execute(delete(OnuSignalHistory).where(
                    OnuSignalHistory.onu_id.in_(onu_ids)))
                await db.execute(delete(Onu).where(Onu.id.in_(onu_ids)))
            await db.execute(delete(PonPort).where(PonPort.olt_id == olt_id))
            await db.execute(delete(Olt).where(Olt.id == olt_id))
        await db.execute(delete(User).where(User.username == f"r64_{tag}"))
        await db.commit()


@pytest.mark.asyncio
async def test_metadata_pindah_posisi_db_nyata():
    if not await _db_up():
        pytest.skip("Postgres is not terjangkau")
    tag = uuid.uuid4().hex[:8]
    serial = f"ZTEG{tag.upper()}"
    try:
        _owner, olt, pon = await _seed_olt(tag)
        async with SessionLocal() as db:
            db.add(Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=3,
                       serial_number=serial, status="online",
                       config_state="success",
                       last_sync_at=datetime.now(UTC)))
            await db.commit()

        class _Driver:
            async def fetch_onu_metadata(self):
                return [OnuMetadataSample(
                    slot=1, port=1, onu_id=9, serial_number=serial,
                    name="Pelanggan_Pindah", description="",
                    onu_type="ZTEG-F609")]

            async def fetch_provisioning(self):
                return OltProvisioning(profiles=[], onus={})

        async with SessionLocal() as db:
            olt_row = await db.get(Olt, olt.id)
            out = await sync_service.sync_onu_metadata_snmp(
                db, olt_row, _Driver())
            await db.commit()
        assert out["moved"] == 1
        assert out["inserted"] == 0
        async with SessionLocal() as db:
            rows = (await db.execute(select(Onu).where(
                Onu.olt_id == olt.id))).scalars().all()
            assert len(rows) == 1
            assert rows[0].onu_index == 9
    finally:
        await _cleanup(tag)
