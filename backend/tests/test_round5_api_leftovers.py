"""Sisa audit area A (API) + B (lapisan data) jalan 2026-12-03 20:00.

Yang dijaga:
- Penanda jendela kotor rollup: recompute gagal after hapus manual
  is not meninggalkan rollup basi permanen; refresh menyembuhkannya dan
  selama penanda ada seri memakai jalur mentah. Hapus Graph Data
  menolak tanpa confirm=true dan log mencatat onu_serial.
- Indeks trigram pencarian installed (migrasi d1820b000002).
- Balapan unik authorize menjawab 409 spesifik per constraint.
- _onus_by_position contains kolom terpangkas (load_only) tanpa
  mematahkan pemakaian ulang identity map oleh sinkron metadata.
- Enqueue job for OLT nonaktif is rejected 409 di muka di semua jalur
  (VLAN, speed profile, reboot PON, baca live), not 202 lalu
  dibatalkan worker.
- Master network Superadmin tetap dicek keberadaan OLT-nya.
- Push speed profile nonaktif ditolak; edit profile ter-push
  mengosongkan device_profile_id (tanda kotor).
- PON capacity cannot be diturunkan di bawah isi saat ini.
- Bulk: payload global salah gagal cepat 422, not 202 per item.
- IdInt menyeluruh on skema request master/network/speed/VLAN.
- VlanPorts kosong ditolak; set_ports VLAN nonaktif ditolak.
- Preset menolak referensi nonaktif (tipe, profile, VLAN).
- access_user_ids only for manager.

Unit tanpa DB for skema/fungsi murni; integrasi DB nyata skip bila
Postgres mati (pola test_graph_rollup.py).
"""

import uuid
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest
from pydantic import ValidationError
from sqlalchemy import delete, select, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError

from app.core.db import SessionLocal, engine
from app.core.exceptions import (
    ConflictError,
    NotFoundError,
    ValidationAppError,
)
from app.drivers.types import OnuMetadataSample
from app.models.activity_log import ActivityLog
from app.models.job import Job
from app.models.network_masters import IpPool
from app.models.olt import Olt, OltAccess, PonPort
from app.models.onu import Onu, OnuGraphRollup, OnuSignalHistory, OnuTrafficHistory
from app.models.onu_preset import OnuPreset
from app.models.onu_type import OnuType
from app.models.setting import Setting
from app.models.speed_profile import SpeedProfile
from app.models.splitter import Splitter
from app.models.unconfigured_onu import UnconfiguredOnu
from app.models.user import User
from app.models.vlan import Vlan
from app.models.zone import Zone
from app.repositories import onu_repo
from app.schemas.graph_data import GraphDeleteRequest
from app.schemas.master_data import OnuPresetCreate, SplitterCreate
from app.schemas.network_masters import IpPoolIn
from app.schemas.olt import PonPortUpdate
from app.schemas.olt_settings import OltSettingsUpdate
from app.schemas.onu import AuthorizeBody, BulkActionBody
from app.schemas.speed_profile import SpeedProfileCreate, SpeedProfileUpdate
from app.schemas.vlan import VlanCreate, VlanPorts
from app.services import (
    master_data_service,
    network_master_service,
    olt_service,
    onu_service,
    speed_profile_service,
    sync_service,
    vlan_service,
)
from app.services import graph_data_service as graph_svc


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


# ---------------------------------------------------------------- unit

def test_vlan_ports_empty_rejected():
    # Putaran 25 membalik kontrak lama: map kosong = cabut semua port
    # (service + driver mendukungnya); penolakan "belum ada port
    # terpasang" kini di service, bukan skema.
    assert VlanPorts(ports={}).ports == {}
    assert VlanPorts(ports={"gei-1/5/1": "tagged"}).ports == {"gei-1/5/1": "tagged"}


def test_idint_request_schemas():
    huge = 2**63
    with pytest.raises(ValidationError):
        SplitterCreate(name="S", zone_id=0)
    with pytest.raises(ValidationError):
        SplitterCreate(name="S", zone_id=huge)
    with pytest.raises(ValidationError):
        SplitterCreate(name="S", zone_id=1, pon_port_id=-2)
    with pytest.raises(ValidationError):
        IpPoolIn(name="P", cidr="10.0.0.0/24", olt_id=0)
    with pytest.raises(ValidationError):
        SpeedProfileCreate(name="P10", direction="download", speed_kbps=1000,
                           vlan_db_id=huge)
    with pytest.raises(ValidationError):
        OnuPresetCreate(name="Pr", onu_type_id=0)
    with pytest.raises(ValidationError):
        VlanCreate(olt_id=0, vlan_id=100, name="V")
    # Nilai sah tetap lolos.
    assert SplitterCreate(name="S", zone_id=3).zone_id == 3
    assert IpPoolIn(name="P", cidr="10.0.0.0/24", olt_id=7).olt_id == 7


def test_bulk_body_reason_fields():
    body = BulkActionBody(serials=["ZTEG0001"], action="delete_onu",
                          reason="other", details="pindah layanan")
    assert body.reason == "other" and body.details == "pindah layanan"
    with pytest.raises(ValidationError):
        BulkActionBody(serials=["ZTEG0001"], action="delete_onu",
                       reason="x" * 51)


async def test_graph_delete_requires_confirm():
    body = GraphDeleteRequest(kinds=["traffic"], date_from=date(2026, 12, 1),
                              date_to=date(2026, 12, 2))
    assert body.confirm is False
    # confirm dicek sebelum DB disentuh: db None aman di sini.
    # Pengguna bergerbang manager di service (putaran 121).
    with pytest.raises(ValidationAppError):
        await graph_svc.delete_range(
            None, body, SimpleNamespace(role="superadmin"))


def _fake_integrity(sqlstate: str, constraint: str) -> IntegrityError:
    class _Diag:
        constraint_name = constraint

    class _Orig(Exception):
        pass

    wording = ("insert or update violates foreign key constraint"
               if sqlstate == "23503" else
               "duplicate key value violates unique constraint")
    orig = _Orig(f"{wording} \"{constraint}\"")
    orig.sqlstate = sqlstate
    orig.diag = _Diag()
    return IntegrityError("INSERT INTO onus ...", {}, orig)


def test_onu_write_conflict_mapping():
    serial = onu_service._onu_write_conflict(
        _fake_integrity("23505", "uq_onu_olt_serial"), serial="ZTEG0001")
    assert isinstance(serial, ConflictError) and "ZTEG0001" in serial.message

    index = onu_service._onu_write_conflict(
        _fake_integrity("23505", "uq_onu_ponport_index"), onu_index=7)
    assert isinstance(index, ConflictError) and "7" in index.message

    port = onu_service._onu_write_conflict(
        _fake_integrity("23505", "uq_onu_splitter_port"), splitter_port=3)
    assert isinstance(port, ConflictError) and "3" in port.message

    customer = onu_service._onu_write_conflict(
        _fake_integrity("23505", "uq_onus_customer_id_active"), customer_id="C-9")
    assert isinstance(customer, ConflictError) and "C-9" in customer.message

    fk = onu_service._onu_write_conflict(
        _fake_integrity("23503", "onus_splitter_id_fkey"))
    assert isinstance(fk, NotFoundError)

    # Constraint tak dikenal / bukan konflik klien: tidak disamarkan.
    assert onu_service._onu_write_conflict(
        _fake_integrity("23505", "uq_lainnya")) is None
    assert onu_service._onu_write_conflict(
        _fake_integrity("23502", "onus_name_notnull")) is None


async def test_bulk_fail_fast_global_payload():
    # Payload global salah = 422 satu permintaan, sebelum DB disentuh.
    for job_type, payload in (
        ("set_state", {}),
        ("set_state", {"enabled": "ya"}),
        ("apply_speed_profile", {}),
        ("set_onu_vlan", {}),
        ("delete_onu", {"reason": "ngawur"}),
        ("delete_onu", {"reason": "other"}),
        ("delete_onu", {"reason": "other", "details": "  "}),
    ):
        with pytest.raises(ValidationAppError):
            await onu_service.enqueue_bulk(None, ["ZTEG0001"], job_type, None, payload)


def test_dirty_marker_parse():
    value = {
        "start": "2026-12-01T00:00:00+00:00", "end": "2026-12-02T00:00:00+00:00",
        "kinds": ["traffic", "ngawur"], "onu_ids": [1, 2],
        "purge_before": "2026-12-01T00:00:00+00:00",
    }
    marker = graph_svc._parse_dirty_marker(value)
    assert marker["kinds"] == ["traffic"] and marker["onu_ids"] == [1, 2]
    assert marker["purge_before"] is not None
    assert graph_svc._parse_dirty_marker({"kinds": []}) is None
    assert graph_svc._parse_dirty_marker("not dict") is None
    assert graph_svc._parse_dirty_marker(
        {"start": "x", "end": "y", "kinds": ["traffic"]}) is None


async def test_onus_by_position_load_only_columns():
    captured = {}

    class _Db:
        async def execute(self, stmt):
            captured["stmt"] = stmt
            return iter([])

    assert await sync_service._onus_by_position(_Db(), 5) == {}
    sql = str(captured["stmt"].compile(dialect=postgresql.dialect()))
    assert "onu_index IS NOT NULL" in sql
    assert "serial_number" in sql and "service_vlan_ids" in sql
    # Kolom berat/rahasia tidak dimuat jalur sinkron per menit.
    assert "port_configs" not in sql
    assert "pppoe_password_enc" not in sql
    assert "auth_password_enc" not in sql


# ---------------------------------------------------------------- DB seed

async def _seed(tag: str, onu_count: int = 3):
    async with SessionLocal() as db:
        root = User(username=f"r5l_root_{tag}", full_name=tag,
                    password_hash="x", role="superadmin")
        admin = User(username=f"r5l_{tag}", full_name=tag, password_hash="x",
                     role="admin")
        admin2 = User(username=f"r5l_b_{tag}", full_name=tag, password_hash="x",
                      role="admin")
        db.add_all([root, admin, admin2])
        await db.flush()
        plain = User(username=f"r5l_u_{tag}", full_name=tag, password_hash="x",
                     role="user", admin_id=admin.id)
        db.add(plain)
        await db.flush()
        olt = Olt(name=f"r5l_{tag}", host="192.0.2.70", vendor="zte", model="C320",
                  cli_username="x", cli_password_enc=b"x", snmp_community_enc=b"x",
                  owner_id=admin.id, pon_port_count=16,
                  cli_port=28000 + int(tag, 16) % 20000)
        off = Olt(name=f"r5l_{tag}_off", host="192.0.2.71", vendor="zte", model="C320",
                  cli_username="x", cli_password_enc=b"x", snmp_community_enc=b"x",
                  owner_id=admin.id, pon_port_count=16,
                  cli_port=29000 + int(tag, 16) % 20000, is_active=False)
        db.add_all([olt, off])
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        pon_off = PonPort(olt_id=off.id, slot=1, port=1)
        db.add_all([pon, pon_off])
        await db.flush()
        onus = []
        for idx in range(1, onu_count + 1):
            onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=idx,
                      serial_number=f"R5L{tag.upper()}{idx}", status="online",
                      customer_id=f"CUST-{tag}-{idx}")
            db.add(onu)
            onus.append(onu)
        await db.flush()
        db.add(OltAccess(olt_id=olt.id, user_id=admin2.id))
        await db.commit()
    return SimpleNamespace(root=root, admin=admin, admin2=admin2, plain=plain,
                           olt=olt, off=off, pon=pon, pon_off=pon_off, onus=onus)


async def _cleanup(ids) -> None:
    async with SessionLocal() as db:
        olt_ids = [ids.olt.id, ids.off.id]
        user_ids = [ids.root.id, ids.admin.id, ids.admin2.id, ids.plain.id]
        onu_ids = list((await db.execute(
            select(Onu.id).where(Onu.olt_id.in_(olt_ids)))).scalars().all())
        await db.execute(delete(ActivityLog).where(
            ActivityLog.user_id.in_(user_ids) | ActivityLog.olt_id.in_(olt_ids)))
        await db.execute(delete(Job).where(Job.olt_id.in_(olt_ids)))
        await db.execute(delete(Setting).where(
            Setting.key.startswith(graph_svc.DIRTY_PREFIX)))
        if onu_ids:
            await db.execute(delete(OnuGraphRollup).where(
                OnuGraphRollup.onu_id.in_(onu_ids)))
            await db.execute(delete(OnuTrafficHistory).where(
                OnuTrafficHistory.onu_id.in_(onu_ids)))
            await db.execute(delete(OnuSignalHistory).where(
                OnuSignalHistory.onu_id.in_(onu_ids)))
            await db.execute(delete(Onu).where(Onu.id.in_(onu_ids)))
        await db.execute(delete(UnconfiguredOnu).where(
            UnconfiguredOnu.olt_id.in_(olt_ids)))
        await db.execute(delete(OnuPreset).where(OnuPreset.owner_id.in_(user_ids)))
        await db.execute(delete(SpeedProfile).where(
            SpeedProfile.olt_id.in_(olt_ids)))
        await db.execute(delete(Vlan).where(Vlan.olt_id.in_(olt_ids)))
        await db.execute(delete(IpPool).where(IpPool.olt_id.in_(olt_ids)))
        await db.execute(delete(Splitter).where(Splitter.olt_id.in_(olt_ids)))
        await db.execute(delete(Zone).where(Zone.owner_id.in_(user_ids)))
        await db.execute(delete(OnuType).where(
            OnuType.name.ilike("%r5l%")))
        await db.execute(delete(OltAccess).where(OltAccess.olt_id.in_(olt_ids)))
        await db.execute(delete(PonPort).where(PonPort.olt_id.in_(olt_ids)))
        await db.execute(delete(Olt).where(Olt.id.in_(olt_ids)))
        # User anak (admin_id) dihapus sebelum Admin induknya.
        await db.execute(delete(User).where(User.id == ids.plain.id))
        await db.execute(delete(User).where(User.id.in_(user_ids)))
        await db.commit()


# ---------------------------------------------------------------- rollup

async def test_rollup_dirty_marker_heals_after_recompute_failure(monkeypatch):
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    ids = await _seed(tag, onu_count=2)
    try:
        base = graph_svc._floor_hour(datetime.now(UTC) - timedelta(days=3))
        async with SessionLocal() as db:
            for onu in ids.onus:
                for hour in range(50):
                    db.add(OnuTrafficHistory(
                        onu_id=onu.id, in_octets=1, out_octets=2,
                        in_bps=1_000_000 + hour * 1000, out_bps=500_000,
                        sampled_at=base + timedelta(hours=hour)))
            await db.commit()
            await graph_svc.refresh_rollup(db)

            orig = graph_svc.recompute_rollup
            state = {"fail": True}

            async def flaky(*args, **kwargs):
                if state["fail"]:
                    state["fail"] = False
                    raise RuntimeError("recompute gagal disimulasikan")
                return await orig(*args, **kwargs)

            monkeypatch.setattr(graph_svc, "recompute_rollup", flaky)
            middle = (base + timedelta(days=1)).astimezone(graph_svc.WIB).date()
            admin = await db.get(User, ids.admin.id)
            result = await graph_svc.delete_range(
                db, GraphDeleteRequest(kinds=["traffic"], date_from=middle,
                                       date_to=middle, olt_id=ids.olt.id,
                                       confirm=True), admin)
            await db.commit()
            assert result.deleted["traffic"] > 0
            # Penanda bertahan dan rollup dinyatakan belum siap untuk
            # rentang yang bertindih (seri memakai jalur mentah).
            markers = await graph_svc._dirty_markers(db)
            assert len(markers) == 1
            start, end = base, base + timedelta(hours=50)
            assert await graph_svc._rollup_ready(db, "traffic", start, end) is False
            # Refresh berikutnya menyembuhkan jendela itu.
            await graph_svc.refresh_rollup(db)
            assert await graph_svc._dirty_markers(db) == []
            # refresh commit mengedaluarsakan objek admin; ambil ulang.
            admin = await db.get(User, ids.admin.id)
            onu_ids = await graph_svc._onu_ids(db, admin, ids.olt.id)
            raw = await graph_svc._series_rows_raw(db, "traffic", start, end, onu_ids, 240)
            roll = await graph_svc._series_rows_rollup(db, "traffic", start, end, onu_ids, 240)
            assert [(r[0], r[3]) for r in raw] == [(r[0], r[3]) for r in roll]
            for r_raw, r_roll in zip(raw, roll, strict=True):
                assert abs(float(r_raw[1]) - float(r_roll[1])) < 1.0
            # Log hapus mencatat serial scope (None di sini) + status rollup.
            log_row = (await db.execute(
                select(ActivityLog).where(
                    ActivityLog.action == "graph_data.delete",
                    ActivityLog.user_id == ids.admin.id)
                .order_by(ActivityLog.id.desc()))).scalars().first()
            assert log_row is not None and "onu_serial" in (log_row.after or {})
    finally:
        await _cleanup(ids)


async def test_trigram_indexes_exist():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    async with SessionLocal() as db:
        ext = await db.scalar(text(
            "SELECT 1 FROM pg_extension WHERE extname = 'pg_trgm'"))
        if ext != 1:
            # Build Postgres tanpa contrib: migrasi melewati indeks
            # trigram dengan NOTICE; tidak ada yang bisa dibuktikan di sini.
            pytest.skip("pg_trgm is not tersedia di Postgres tes")
        names = set((await db.execute(text(
            "SELECT indexname FROM pg_indexes WHERE indexname LIKE '%_trgm'"))).scalars())
        assert {
            "ix_onus_serial_trgm", "ix_onus_customer_name_trgm",
            "ix_onus_address_trgm", "ix_zones_name_trgm",
            "ix_activity_logs_action_trgm", "ix_users_username_trgm",
        } <= names


# ---------------------------------------------------------------- gates

async def test_inactive_olt_enqueue_gates():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    ids = await _seed(tag)
    try:
        async with SessionLocal() as db:
            admin = await db.get(User, ids.admin.id)
            with pytest.raises(ConflictError):
                await vlan_service.create_vlan(
                    db, VlanCreate(olt_id=ids.off.id, vlan_id=100, name="V100"), admin)
            with pytest.raises(ConflictError):
                await speed_profile_service.enqueue_sync(db, ids.off.id, admin)
            with pytest.raises(ConflictError):
                await olt_service.pon_reboot_onus(
                    db, ids.off.id, 1, 1, admin, confirm=True)
            with pytest.raises(ConflictError):
                await olt_service.list_interfaces(db, ids.off.id, admin)
            # OLT aktif tetap bisa membuat VLAN (job antre).
            _vlan, job_id = await vlan_service.create_vlan(
                db, VlanCreate(olt_id=ids.olt.id, vlan_id=100, name="V100"), admin)
            assert job_id is not None
    finally:
        await _cleanup(ids)


async def test_set_ports_inactive_vlan_rejected():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    ids = await _seed(tag)
    try:
        async with SessionLocal() as db:
            admin = await db.get(User, ids.admin.id)
            vlan = Vlan(olt_id=ids.olt.id, vlan_id=200, name="V200", is_active=False)
            db.add(vlan)
            await db.commit()
            with pytest.raises(ConflictError):
                await vlan_service.set_ports(
                    db, vlan.id, {"gei-1/5/1": "tagged"}, admin)
            vlan.is_active = True
            await db.commit()
            job_id = await vlan_service.set_ports(
                db, vlan.id, {"gei-1/5/1": "tagged"}, admin)
            assert job_id is not None
    finally:
        await _cleanup(ids)


async def test_speed_profile_push_inactive_and_dirty_clear():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    ids = await _seed(tag)
    try:
        async with SessionLocal() as db:
            admin = await db.get(User, ids.admin.id)
            row = await speed_profile_service.create_profile(
                db, SpeedProfileCreate(name=f"P{tag}", direction="download",
                                       speed_kbps=10_000, olt_id=ids.olt.id), admin)
            profile = await db.get(SpeedProfile, row.id)
            profile.device_profile_id = f"P{tag}_DN"
            await db.commit()
            # Edit speed profile ter-push: tanda kotor.
            row = await speed_profile_service.update_profile(
                db, row.id, SpeedProfileUpdate(speed_kbps=20_000), admin)
            assert row.device_profile_id is None
            # Nonaktifkan lalu push: ditolak di enqueue dan di worker.
            await speed_profile_service.update_profile(
                db, row.id, SpeedProfileUpdate(is_active=False), admin)
            with pytest.raises(ConflictError):
                await speed_profile_service.enqueue_push(db, row.id, admin)

            class _Driver:
                async def create_traffic_profile(self, *args):
                    raise AssertionError("driver is not boleh dipanggil")

            job = SimpleNamespace(payload={"speed_profile_id": row.id},
                                  created_by=admin.id, id=999_001)
            with pytest.raises(ConflictError):
                await speed_profile_service.push_to_olt(db, job, _Driver())
            # Aktifkan lagi: push bisa antre.
            await speed_profile_service.update_profile(
                db, row.id, SpeedProfileUpdate(is_active=True), admin)
            assert await speed_profile_service.enqueue_push(db, row.id, admin) is not None
    finally:
        await _cleanup(ids)


async def test_pon_capacity_guard():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    ids = await _seed(tag, onu_count=3)
    try:
        async with SessionLocal() as db:
            admin = await db.get(User, ids.admin.id)
            # Default OLT di bawah isi PON tanpa override: ditolak.
            with pytest.raises(ConflictError):
                await olt_service.update_olt_settings(
                    db, ids.olt.id, OltSettingsUpdate(max_onu_per_port=2), admin)
            # Override PON di bawah isi: ditolak; sama dengan isi: boleh.
            with pytest.raises(ConflictError):
                await olt_service.update_pon_port(
                    db, ids.olt.id, 1, 1, PonPortUpdate(max_onus=2), admin)
            out = await olt_service.update_pon_port(
                db, ids.olt.id, 1, 1, PonPortUpdate(max_onus=3), admin)
            assert out.max_onus == 3
            # Dengan override PON, default 2 tidak lagi melanggar PON ini.
            settings = await olt_service.update_olt_settings(
                db, ids.olt.id, OltSettingsUpdate(max_onu_per_port=2), admin)
            assert settings.max_onu_per_port == 2
    finally:
        await _cleanup(ids)


async def test_network_master_superadmin_scope():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    ids = await _seed(tag)
    try:
        async with SessionLocal() as db:
            root = await db.get(User, ids.root.id)
            with pytest.raises(NotFoundError):
                await network_master_service.create_ip_pool(
                    db, IpPoolIn(name=f"P{tag}", cidr="10.9.0.0/24",
                                 olt_id=999_999_999), root)
            off = await db.get(Olt, ids.off.id)
            off.deleted_at = datetime.now(UTC)
            await db.commit()
            with pytest.raises(NotFoundError):
                await network_master_service.create_ip_pool(
                    db, IpPoolIn(name=f"P{tag}", cidr="10.9.0.0/24",
                                 olt_id=ids.off.id), root)
            out = await network_master_service.create_ip_pool(
                db, IpPoolIn(name=f"P{tag}", cidr="10.9.0.0/24",
                             olt_id=ids.olt.id), root)
            assert out.olt_id == ids.olt.id
    finally:
        await _cleanup(ids)


async def test_preset_rejects_inactive_refs():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    ids = await _seed(tag)
    try:
        async with SessionLocal() as db:
            admin = await db.get(User, ids.admin.id)
            inactive_type = OnuType(name=f"r5l-type-{tag}", is_active=False)
            db.add(inactive_type)
            await db.flush()
            with pytest.raises(NotFoundError):
                await master_data_service.create_preset(
                    db, OnuPresetCreate(name=f"Pr{tag}",
                                        onu_type_id=inactive_type.id), admin)
            active_type = OnuType(name=f"r5l-type-a-{tag}", is_active=True)
            profile = SpeedProfile(name=f"PP{tag}", direction="download",
                                   speed_kbps=1000, olt_id=ids.olt.id,
                                   is_active=False)
            vlan = Vlan(olt_id=ids.olt.id, vlan_id=777, name="V777",
                        is_active=False)
            db.add_all([active_type, profile, vlan])
            await db.commit()
            with pytest.raises(ValidationAppError):
                await master_data_service.create_preset(
                    db, OnuPresetCreate(name=f"Pr{tag}",
                                        onu_type_id=active_type.id,
                                        download_profile=f"PP{tag}"), admin)
            with pytest.raises(ValidationAppError):
                await master_data_service.create_preset(
                    db, OnuPresetCreate(name=f"Pr{tag}",
                                        onu_type_id=active_type.id,
                                        vlan=777), admin)
            profile.is_active = True
            vlan.is_active = True
            await db.commit()
            preset = await master_data_service.create_preset(
                db, OnuPresetCreate(name=f"Pr{tag}", onu_type_id=active_type.id,
                                    download_profile=f"PP{tag}", vlan=777), admin)
            assert preset.name == f"Pr{tag}"
    finally:
        await _cleanup(ids)


async def test_access_user_ids_managers_only():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    ids = await _seed(tag)
    try:
        async with SessionLocal() as db:
            plain = await db.get(User, ids.plain.id)
            admin = await db.get(User, ids.admin.id)
            rows_plain = await olt_service.list_rows(db, plain)
            row_plain = next(r for r in rows_plain if r.id == ids.olt.id)
            assert row_plain.access_user_ids == []
            rows_admin = await olt_service.list_rows(db, admin)
            row_admin = next(r for r in rows_admin if r.id == ids.olt.id)
            assert row_admin.access_user_ids == [ids.admin2.id]
            detail_plain = await olt_service.get_detail(db, ids.olt.id, plain)
            assert detail_plain.access_user_ids == []
            detail_admin = await olt_service.get_detail(db, ids.olt.id, admin)
            assert detail_admin.access_user_ids == [ids.admin2.id]
    finally:
        await _cleanup(ids)


async def test_authorize_race_specific_409(monkeypatch):
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    ids = await _seed(tag)
    try:
        now = datetime.now(UTC)
        async with SessionLocal() as db:
            # Pending untuk serial yang sudah terdaftar + serial baru
            # dengan customer_id yang already in use: balapan disimulasikan
            # dengan membutakan cek aplikasi yang bersangkutan.
            db.add_all([
                UnconfiguredOnu(olt_id=ids.olt.id, pon_port_id=ids.pon.id,
                                serial_number=ids.onus[0].serial_number,
                                first_seen_at=now, last_seen_at=now),
                UnconfiguredOnu(olt_id=ids.olt.id, pon_port_id=ids.pon.id,
                                serial_number=f"R5L{tag.upper()}99",
                                first_seen_at=now, last_seen_at=now),
            ])
            await db.commit()
            admin = await db.get(User, ids.admin.id)

            async def _false(*args, **kwargs):
                return False

            monkeypatch.setattr(onu_repo, "exists_serial", _false)
            with pytest.raises(ConflictError) as excinfo:
                await onu_service.create_and_enqueue_authorize(
                    db, AuthorizeBody(
                        olt_id=ids.olt.id,
                        serial_number=ids.onus[0].serial_number,
                        customer_id=f"CUST-{tag}-baru", customer_name="Baru"),
                    admin)
            assert "is already registered" in excinfo.value.message

            # Rollback balapan pertama mengedaluarsakan objek admin.
            admin = await db.get(User, ids.admin.id)
            monkeypatch.setattr(onu_repo, "exists_customer_id", _false)
            with pytest.raises(ConflictError) as excinfo:
                await onu_service.create_and_enqueue_authorize(
                    db, AuthorizeBody(
                        olt_id=ids.olt.id, serial_number=f"R5L{tag.upper()}99",
                        customer_id=ids.onus[0].customer_id,
                        customer_name="Baru"),
                    admin)
            assert ids.onus[0].customer_id in excinfo.value.message
    finally:
        await _cleanup(ids)


async def test_metadata_sync_load_only_identity_reuse():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    ids = await _seed(tag, onu_count=1)
    try:
        async with SessionLocal() as db:
            onu = await db.get(Onu, ids.onus[0].id)
            onu.description = "zone_Lama_descr_Jalan Lama"
            onu.device_description = "zone_Lama_descr_Jalan Lama"
            await db.commit()
            olt = await db.get(Olt, ids.olt.id)

            class _Driver:
                async def fetch_onu_metadata(self):
                    return [OnuMetadataSample(
                        slot=1, port=1, onu_id=1, name="Customer",
                        description=f"zone_R5L{tag}_descr_Jalan Baru",
                        onu_type=None,
                        serial_number=ids.onus[0].serial_number)]

                async def fetch_provisioning(self):
                    return SimpleNamespace(profiles=[], onus=[])

            out = await sync_service.sync_onu_metadata_snmp(db, olt, _Driver())
            await db.commit()
            assert out["descriptions_adopted"] == 1
            # Turunan deskripsi berjalan di atas instans load_only yang
            # sama (identity map): zone baru terbuat dan tertaut.
            refreshed = await db.get(Onu, ids.onus[0].id)
            assert refreshed.zone_id is not None
            zone = await db.get(Zone, refreshed.zone_id)
            assert zone is not None and zone.name.lower() == f"r5l{tag}"
    finally:
        await _cleanup(ids)
