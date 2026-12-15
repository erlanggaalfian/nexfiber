"""Putaran 4 jalan 2026-12-03 17:50 bagian B: base RequestModel/PatchModel
(null eksplisit + field asing), hitungan cakupan seri Graph Data, bucket
histori signal per ONU, dan kanonisasi serial number.

Unit tanpa DB for skema, agregasi bucket, parser, dan adopsi dengan
fake session; integrasi DB nyata skip bila Postgres mati (pola _db_up
test_round4_1750_a.py).
"""

import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError
from sqlalchemy import delete, select, text

from app.core.db import SessionLocal, engine
from app.core.security import create_access_token
from app.drivers.types import OltInventory, OnuSnapshot, PonPortInfo
from app.drivers.types import UnconfiguredOnu as DriverPending
from app.drivers.zte_c320 import _parse_onu_baseinfo, _parse_unconfigured
from app.main import app
from app.models.activity_log import ActivityLog
from app.models.olt import Olt, PonPort
from app.models.onu import Onu, OnuGraphRollup, OnuSignalHistory
from app.models.splitter import Splitter
from app.models.unconfigured_onu import UnconfiguredOnu
from app.models.user import User
from app.models.zone import Zone
from app.repositories import onu_repo
from app.routers.auth import ChangePasswordRequest
from app.routers.onu_actions import LocationBody
from app.schemas.auth import LoginRequest, SetupRequest
from app.schemas.graph_data import GraphDeleteRequest, GraphRetention, GraphSeriesPoint
from app.schemas.master_data import (
    OnuPresetCreate,
    OnuTypeCreate,
    OnuTypeUpdate,
    SplitterCreate,
    SplitterUpdate,
    ZoneCreate,
    ZoneOut,
    ZoneUpdate,
)
from app.schemas.network_masters import IpPoolIn, RemoteAclIn, VoipProfileIn
from app.schemas.olt import (
    OltCreate,
    OltTestRequest,
    OltUpdate,
    PonPortUpdate,
    PonZoneChange,
    PortConfigRequest,
)
from app.schemas.olt_settings import AdvancedSettingsUpdate, OltSettingsUpdate
from app.schemas.onu import (
    AuthorizeBody,
    BulkActionBody,
    DiagnosticBody,
    OnuInfoBody,
    ReplaceOnuBody,
    SignalPoint,
    SpeedProfileBody,
    StateBody,
    VlanBody,
)
from app.schemas.speed_profile import SpeedProfileCreate, SpeedProfileUpdate
from app.schemas.user import OltAccessIds, UserCreate, UserUpdate
from app.schemas.vlan import VlanCreate, VlanPorts, VlanUpdate
from app.services import graph_data_service as graph_svc
from app.services import onu_service, sync_service


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


# ---------------------------------------------------------------- PatchModel

PATCH_CASES = [
    (ZoneUpdate, ["name"], ["external_id", "latitude", "longitude"]),
    (OnuTypeUpdate, ["pon_type", "name", "eth_ports", "wifi_ssids",
                     "voip_ports", "catv", "capability",
                     "allow_custom_profiles", "is_active"], []),
    (SplitterUpdate, ["name", "type", "ratio", "zone_id"],
     ["parent_id", "olt_id", "pon_port_id", "code", "location",
      "latitude", "longitude", "insertion_loss_db", "notes"]),
    (OltUpdate, ["name", "host", "cli_protocol", "cli_port", "cli_username",
                 "snmp_port", "pon_port_count", "max_onu_per_port",
                 "is_active"],
     ["location", "snmp_community_rw", "owner_id", "access_user_ids",
      "cli_password", "cli_enable_password", "snmp_community"]),
    (UserUpdate, ["full_name", "password", "role", "is_active"], ["admin_id"]),
    (SpeedProfileUpdate, ["name", "speed_kbps", "is_active"],
     ["olt_id", "vlan_db_id", "description"]),
    (VlanUpdate, ["name", "type", "tag_action"],
     ["description", "gemport", "user_vlan"]),
    (OnuInfoBody, ["customer_id"],
     ["customer_name", "name", "description", "address", "phone",
      "contact", "external_id", "zone_id", "splitter_id", "splitter_port",
      "latitude", "longitude"]),
]


@pytest.mark.parametrize("cls,non_clearable,clearable", PATCH_CASES,
                         ids=[c[0].__name__ for c in PATCH_CASES])
def test_patch_null_non_clearable_rejected_clearable_accepted(
        cls, non_clearable, clearable):
    assert set(cls.CLEARABLE) == set(clearable)
    assert set(cls.CLEARABLE) <= set(cls.model_fields)
    for field in non_clearable:
        with pytest.raises(ValidationError):
            cls(**{field: None})
    for field in clearable:
        model = cls(**{field: None})
        assert model.model_dump(exclude_unset=True) == {field: None}
    # Field tidak dikirim tidak berubah: dump exclude_unset kosong.
    assert cls().model_dump(exclude_unset=True) == {}


def test_patch_regressions_splitter_ratio_customer_id_user_role():
    # Tiga regresi audit item 2: dulu 500 / korupsi diam-diam.
    with pytest.raises(ValidationError):
        SplitterUpdate(ratio=None)
    with pytest.raises(ValidationError):
        OnuInfoBody(customer_id=None)
    with pytest.raises(ValidationError):
        UserUpdate(role=None)


def test_empty_string_optional_text_still_becomes_none():
    # Validator mode="before" melihat input mentah: "" bukan null,
    # jadi clean_optional_text tetap mengubahnya menjadi None.
    assert ZoneUpdate(external_id="").external_id is None
    assert SplitterUpdate(code="").code is None
    assert OnuInfoBody(name="").name is None
    assert ZoneCreate(name="Z", external_id="").external_id is None


# ---------------------------------------------------------------- extra=forbid

EXTRA_CASES = [
    (ZoneCreate, {"name": "Z"}),
    (ZoneUpdate, {}),
    (OnuTypeCreate, {"name": "T1"}),
    (OnuTypeUpdate, {}),
    (SplitterCreate, {"name": "S", "zone_id": 1}),
    (SplitterUpdate, {}),
    (OnuPresetCreate, {"name": "P", "onu_type_id": 1}),
    (OltCreate, {"name": "O", "host": "192.0.2.1", "cli_username": "u",
                 "cli_password": "p", "snmp_community": "c"}),
    (OltUpdate, {}),
    (OltTestRequest, {"host": "192.0.2.1", "snmp_community": "c"}),
    (PonPortUpdate, {}),
    (PonZoneChange, {"zone_id": 1}),
    (PortConfigRequest, {"auto_nego": "enable"}),
    (UserCreate, {"username": "abc", "full_name": "A B",
                  "password": "password1234", "role": "admin"}),
    (UserUpdate, {}),
    (OltAccessIds, {"olt_ids": []}),
    (SpeedProfileCreate, {"name": "P1", "direction": "download",
                          "speed_kbps": 1000}),
    (SpeedProfileUpdate, {}),
    (VlanCreate, {"vlan_id": 100, "name": "V"}),
    (VlanUpdate, {}),
    (VlanPorts, {"ports": {"gei-1/5/1": "tagged"}}),
    (AuthorizeBody, {"olt_id": 1, "serial_number": "ZTEG12345678",
                     "customer_id": "C1", "customer_name": "Customer"}),
    (StateBody, {"enabled": True}),
    (OnuInfoBody, {}),
    (SpeedProfileBody, {}),
    (VlanBody, {"vlan_id": 1}),
    (ReplaceOnuBody, {"serial_number": "ZTEG12345678"}),
    (DiagnosticBody, {"view": "status"}),
    (BulkActionBody, {"serials": ["ZTEG1234"], "action": "reboot_onu"}),
    (GraphRetention, {"traffic": 30, "signal": 30}),
    (GraphDeleteRequest, {"kinds": ["traffic"],
                          "date_from": "2026-12-01", "date_to": "2026-12-02"}),
    (LoginRequest, {"username": "abc", "password": "x"}),
    (SetupRequest, {"username": "abc", "full_name": "A B",
                    "password": "password1234",
                    "password_confirm": "password1234"}),
    (IpPoolIn, {"name": "P", "cidr": "10.0.0.0/24"}),
    (RemoteAclIn, {"name": "A", "cidr": "10.0.0.0/24"}),
    (VoipProfileIn, {"name": "V", "sip_server": "10.0.0.1"}),
    (OltSettingsUpdate, {}),
    (AdvancedSettingsUpdate, {}),
    (ChangePasswordRequest, {"old_password": "a", "new_password": "b" * 12}),
    # LocationBody kini PUT penuh: semua field wajib ada (boleh null),
    # jadi payload sahnya membawa kedelapan field.
    (LocationBody, {"zone_id": None, "splitter_id": None, "splitter_port": None,
                    "customer_name": None, "address": None, "contact": None,
                    "latitude": None, "longitude": None}),
]


@pytest.mark.parametrize("cls,kwargs", EXTRA_CASES,
                         ids=[c[0].__name__ for c in EXTRA_CASES])
def test_request_schema_rejects_unknown_field(cls, kwargs):
    cls(**kwargs)  # payload sah tanpa field asing tetap lolos
    with pytest.raises(ValidationError) as excinfo:
        cls(**{**kwargs, "field_asing_xyz": 1})
    assert any(e["type"] == "extra_forbidden" for e in excinfo.value.errors())


def test_response_schemas_untouched_by_extra_forbid():
    zone = ZoneOut(id=1, owner_id=1, name="Z", external_id=None,
                   latitude=None, longitude=None, splitter_count=0,
                   onu_count=0, field_asing_xyz=1)
    assert zone.name == "Z"
    point = GraphSeriesPoint(sampled_at=datetime.now(UTC), field_asing_xyz=1)
    assert point.onu_measured is None and point.onu_total is None


# ---------------------------------------------------------------- 6a unit

def test_points_carry_measured_and_total():
    ts = datetime(2026, 12, 3, 10, 0, tzinfo=UTC)
    rows = [(ts, -21.0, -25.0, 2, 3)]
    points = graph_svc._points("signal", rows)
    assert points[0].rx_dbm == -21.0
    assert points[0].onu_measured == 2
    assert points[0].onu_total == 3
    traffic = graph_svc._points("traffic", [(ts, 1000.0, 2000.0, 2, 3)])
    assert traffic[0].onu_measured == 2 and traffic[0].onu_total == 3
    # Baris 4-tuple lama: total jatuh ke terukur.
    legacy = graph_svc._points("signal", [(ts, -21.0, -25.0, 2)])
    assert legacy[0].onu_total == 2


def test_covered_buckets_still_judges_by_measured_not_total():
    ts = datetime(2026, 12, 3, 10, 0, tzinfo=UTC)
    rows = [(ts, -21.0, -25.0, 100, 100), (ts, -19.0, -22.0, 1, 100)]
    covered = graph_svc._covered_buckets(rows)
    assert covered == rows[:1]


# ---------------------------------------------------------------- 6b unit

def _sig(ts, rx=None, tx=None, olt_rx=None, status="online"):
    return SimpleNamespace(sampled_at=ts, rx_power_dbm=rx, tx_power_dbm=tx,
                           olt_rx_power_dbm=olt_rx, status=status,
                           source="optical")


def test_signal_bucket_worst_status_wins():
    base = datetime(2026, 12, 3, 10, 0, tzinfo=UTC)
    rows = [
        _sig(base + timedelta(minutes=1), rx=-20.0, status="online"),
        _sig(base + timedelta(minutes=2), status="los"),
        _sig(base + timedelta(minutes=3), rx=-21.0, status="online"),
        _sig(base + timedelta(minutes=31), rx=-22.0, status="offline"),
        _sig(base + timedelta(minutes=32), rx=-23.0, status="power_off"),
        _sig(base + timedelta(minutes=61), rx=-24.0, status="power_off"),
        _sig(base + timedelta(minutes=62), rx=-24.0, status="dying_gasp"),
    ]
    points = onu_service.aggregate_signal_points(rows, timedelta(minutes=30))
    assert [p.status for p in points] == ["los", "power_off", "dying_gasp"]
    assert points[0].sampled_at == base
    assert points[0].sample_count == 3


def test_signal_bucket_all_los_and_artefact_excluded():
    base = datetime(2026, 12, 3, 10, 0, tzinfo=UTC)
    rows = [
        _sig(base + timedelta(minutes=1), rx=5.0, tx=2.0, status="online"),
        _sig(base + timedelta(minutes=2), rx=-20.0, tx=3.0, status="online"),
        _sig(base + timedelta(minutes=3), rx=-22.0, status="online"),
        _sig(base + timedelta(minutes=4), rx=-45.0, status="online"),
        _sig(base + timedelta(minutes=40), status="los"),
        _sig(base + timedelta(minutes=41), status="los"),
    ]
    points = onu_service.aggregate_signal_points(rows, timedelta(minutes=30))
    # Artefak >= 0 dan < -40 tidak menarik rata-rata: (-20 + -22) / 2.
    assert points[0].rx_power_dbm == -21.0
    assert points[0].tx_power_dbm == 2.5  # Tx positif dirata-rata apa adanya
    # Bucket semua LOS: tanpa bacaan, status los.
    assert points[1].rx_power_dbm is None
    assert points[1].status == "los"
    assert points[1].sample_count == 2


def test_signal_bucket_30d_point_count_bounded_and_24h_raw():
    assert onu_service.SIGNAL_BUCKETS["24h"] is None
    # Keranjang mengikuti kepadatan dummy sejak 2026-12-03 (7 hari 84
    # titik, 1 bulan 120 titik) supaya garis tidak terlihat bergerigi.
    assert onu_service.SIGNAL_BUCKETS["7d"] == timedelta(hours=2)
    assert onu_service.SIGNAL_BUCKETS["30d"] == timedelta(hours=6)
    start = datetime(2026, 11, 3, 0, 0, tzinfo=UTC)
    rows = [_sig(start + timedelta(minutes=i), rx=-20.0)
            for i in range(30 * 24 * 60)]
    points = onu_service.aggregate_signal_points(
        rows, onu_service.SIGNAL_BUCKETS["30d"])
    assert len(points) == 120
    assert sum(p.sample_count for p in points) == len(rows)
    assert SignalPoint(sampled_at=start, rx_power_dbm=-20.0,
                       tx_power_dbm=None, olt_rx_power_dbm=None,
                       status="online").sample_count == 1


# ---------------------------------------------------------------- serial unit

def test_driver_parsers_canonicalize_serial():
    baseinfo = ("gpon-onu_1/6/1:2    HG8145V5    sn      "
                "SN:FhttC19c447C         ready\n")
    rows = _parse_onu_baseinfo(baseinfo)
    assert rows[(6, 1, 2)][0] == "FHTTC19C447C"
    uncfg = _parse_unconfigured("gpon-onu_1/6/1:1  FhttC19c447C  ALL-ONT\n")
    assert [u.serial_number for u in uncfg] == ["FHTTC19C447C"]



def _insert_rows(stmt):
    """Baris INSERT massal dari parameter terkompilasi (berindeks _m0.._mN)."""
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


class _Result:
    rowcount = 1

    def __init__(self, rows=()):
        self._rows = list(rows)

    def scalars(self):
        return iter(())

    def all(self):
        return list(self._rows)

    def __iter__(self):
        return iter(())


class _FakeDb:
    """Session at least for _adopt_inventory/sync_unconfigured: PON 6/1
    ada; INSERT ditangkap params-nya; baris existing disuntikkan."""

    def __init__(self, existing=()):
        self.existing = list(existing)
        self.added: list = []
        self.inserted: list[dict] = []

    async def execute(self, stmt):
        text = str(stmt)
        lowered = text.strip().lower()
        if "pon_ports" in text and lowered.startswith("select"):
            return iter([(6, 1, 9)])
        if "INSERT INTO onus" in text or "INSERT INTO unconfigured_onus" in text:
            rows = _insert_rows(stmt)
            self.inserted.extend(rows)
            self.added.extend(SimpleNamespace(**row) for row in rows)
            result = _Result([(900 + i, row.get("serial_number"))
                               for i, row in enumerate(rows)])
            result.rowcount = len(rows)
            return result
        if lowered.startswith("select") and "onus" in text:
            rows = list(self.existing)

            class _R(_Result):
                def scalars(self_inner):
                    return iter(rows)

            return _R()
        return _Result()

    def add(self, obj):
        self.added.append(obj)

    async def scalar(self, stmt):
        return None

    async def flush(self):
        for obj in self.added:
            if getattr(obj, "id", None) is None:
                obj.id = 500 + len(
                    [o for o in self.added if getattr(o, "id", None) is not None])

    def begin_nested(self):
        @asynccontextmanager
        async def _savepoint():
            yield

        return _savepoint()


class _FakeOlt:
    id = 31
    status = None
    last_sync_at = None
    last_error = None


class _InventoryDriver:
    def __init__(self, inv):
        self.inv = inv

    async def fetch_inventory(self):
        return self.inv


async def test_adopt_inventory_stores_canonical_serial():
    inv = OltInventory(
        onus=[OnuSnapshot(slot=6, port=1, onu_id=1,
                          serial_number="FhttC19c447C", status="online",
                          onu_type="ALL-ONT", admin_state="enabled")],
        vlan_ids=[], state_total=1, state_unresolved=0)
    db = _FakeDb()
    out = await sync_service._adopt_inventory(
        db, _FakeOlt(), _InventoryDriver(inv), datetime.now(UTC))
    assert out["onus_added"] == 1
    assert [p["serial_number"] for p in db.inserted] == ["FHTTC19C447C"]


async def test_adopt_inventory_heals_mixed_case_row():
    existing = SimpleNamespace(
        id=77, serial_number="FhttC19c447C", pon_port_id=9, onu_index=1,
        status="unknown", last_sync_at=None, last_seen_at=None,
        onu_type=None, onu_type_id=None, admin_state="enabled",
        name=None, description=None, device_name=None,
        device_description=None, config_state="success",
        pppoe_username=None, pppoe_password_enc=None, wan_mode=None,
        onu_mode=None, wan_vlan=None, mgmt_ip_mode=None, ip_address=None,
        wan_ip_address=None, customer_name=None, deleted_at=None)
    inv = OltInventory(
        onus=[OnuSnapshot(slot=6, port=1, onu_id=1,
                          serial_number="FHTTC19C447C", status="online",
                          admin_state="enabled")],
        vlan_ids=[], state_total=1, state_unresolved=0)
    db = _FakeDb(existing=[existing])
    out = await sync_service._adopt_inventory(
        db, _FakeOlt(), _InventoryDriver(inv), datetime.now(UTC))
    # Baris lama ditemukan lewat kunci kanonis (bukan dianggap hilang),
    # ejaannya disembuhkan, tidak ada baris ganda dan tidak terhapus.
    assert out["onus_added"] == 0
    assert out["onus_updated"] == 1
    assert out["onus_auto_deleted"] == 0
    assert existing.serial_number == "FHTTC19C447C"


async def test_sync_unconfigured_stores_canonical_serial():
    class _Driver:
        async def list_unconfigured(self):
            return [DriverPending(slot=6, port=1,
                                  serial_number="FhttC19c447C",
                                  onu_type="ALL-ONT")]

        async def list_pon_ports(self):
            return [PonPortInfo(slot=6, port=1, ifindex=123)]

    db = _FakeDb()
    out = await sync_service.sync_unconfigured(db, _FakeOlt(), _Driver())
    assert out["found"] == 1
    assert [p["serial_number"] for p in db.inserted] == ["FHTTC19C447C"]


def test_alembic_single_head_is_serial_canonical():
    # Paket alembic tertutup folder lokal backend/alembic saat pytest
    # jalan dari backend/, jadi head dihitung dari berkas revisi:
    # head = revisi yang tidak dirujuk down_revision mana pun.
    import re

    versions = Path(__file__).resolve().parent.parent / "alembic" / "versions"
    revisions: dict[str, str | None] = {}
    for path in versions.glob("*.py"):
        text = path.read_text()
        rev = re.search(r"^revision(?:: str)? = [\"']([^\"']+)[\"']",
                        text, re.M)
        down = re.search(r"^down_revision[^=\n]*=\s*[\"']([^\"']+)[\"']",
                         text, re.M)
        if rev:
            revisions[rev.group(1)] = down.group(1) if down else None
    referenced = {d for d in revisions.values() if d}
    heads = sorted(set(revisions) - referenced)
    # Invarian yang dikunci: tepat SATU head (AGENTS: Alembic satu head)
    # dan rantai serial-kanonis tetap leluhur head itu. Nama head persis
    # berubah sah tiap migrasi baru, jadi tidak dikunci di sini.
    assert len(heads) == 1
    chain = []
    current: str | None = heads[0]
    while current is not None:
        chain.append(current)
        current = revisions[current]
    canonical = ["d1820b000002", "d1820b000001", "f0a1b2c3d4e5", "e0f1a2b3c4d5"]
    positions = [chain.index(rev) for rev in canonical]
    assert positions == sorted(positions)


# ---------------------------------------------------------------- PG seed

async def _seed(tag: str):
    async with SessionLocal() as db:
        root = User(username=f"r4b_{tag}_root", full_name="Root",
                    password_hash="x", role="superadmin")
        admin = User(username=f"r4b_{tag}", full_name=tag, password_hash="x",
                     role="admin")
        db.add_all([root, admin])
        await db.flush()
        olt = Olt(name=f"r4b_{tag}", host="192.0.2.60", vendor="zte",
                  model="C320", cli_username="x", cli_password_enc=b"x",
                  snmp_community_enc=b"x", owner_id=admin.id,
                  pon_port_count=16, cli_port=30000 + int(tag, 16) % 20000)
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        zone = Zone(owner_id=admin.id, name=f"Zone {tag}",
                    external_id="EXT-1")
        db.add_all([pon, zone])
        await db.flush()
        splitter = Splitter(name=f"ODP {tag}", type="odp", ratio="1:8",
                            capacity=8, zone_id=zone.id, code="R4B-CODE")
        db.add(splitter)
        await db.flush()
        onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                  serial_number=f"R4B{tag}1", customer_id=f"CUST-{tag}",
                  customer_name="Customer", address="Jl. Awal",
                  zone_id=zone.id, splitter_id=splitter.id, splitter_port=1,
                  status="online", config_state="success")
        db.add(onu)
        await db.commit()
        ids = SimpleNamespace(root_id=root.id, admin_id=admin.id,
                              olt_id=olt.id, pon_id=pon.id, zone_id=zone.id,
                              splitter_id=splitter.id, onu_id=onu.id,
                              serial=onu.serial_number)
    return ids


async def _cleanup(tag: str, ids) -> None:
    async with SessionLocal() as db:
        onu_ids = list((await db.execute(
            select(Onu.id).where(Onu.olt_id == ids.olt_id))).scalars().all())
        if onu_ids:
            await db.execute(delete(OnuSignalHistory).where(
                OnuSignalHistory.onu_id.in_(onu_ids)))
            await db.execute(delete(OnuGraphRollup).where(
                OnuGraphRollup.onu_id.in_(onu_ids)))
            await db.execute(delete(ActivityLog).where(
                ActivityLog.onu_id.in_(onu_ids)))
        await db.execute(delete(ActivityLog).where(
            ActivityLog.olt_id == ids.olt_id))
        await db.execute(delete(UnconfiguredOnu).where(
            UnconfiguredOnu.olt_id == ids.olt_id))
        await db.execute(delete(Onu).where(Onu.olt_id == ids.olt_id))
        await db.execute(delete(Splitter).where(Splitter.id == ids.splitter_id))
        await db.execute(delete(Zone).where(Zone.id == ids.zone_id))
        await db.execute(delete(PonPort).where(PonPort.id == ids.pon_id))
        await db.execute(delete(Olt).where(Olt.id == ids.olt_id))
        mine = select(User.id).where(User.username.like(f"r4b_{tag}%"))
        await db.execute(delete(ActivityLog).where(ActivityLog.user_id.in_(mine)))
        await db.execute(delete(User).where(User.username.like(f"r4b_{tag}%")))
        await db.commit()


def _headers(user_id: int, role: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(user_id, role)}"}


# ---------------------------------------------------------------- PG: PATCH

async def test_patch_null_and_extra_field_api_regressions():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    ids = await _seed(tag)
    try:
        root_h = _headers(ids.root_id, "superadmin")
        async with AsyncClient(transport=ASGITransport(app=app),
                               base_url="http://t") as c:
            # Splitter ratio null -> 422 (dulu mengosongkan ratio, capacity
            # lama bertahan); ratio tidak berubah.
            r = await c.patch(f"/api/splitters/{ids.splitter_id}",
                              headers=root_h, json={"ratio": None})
            assert r.status_code == 422
            r = await c.get(f"/api/splitters/{ids.splitter_id}", headers=root_h)
            assert r.json()["ratio"] == "1:8"

            # Field clearable null -> 200 dan terhapus.
            r = await c.patch(f"/api/splitters/{ids.splitter_id}",
                              headers=root_h, json={"code": None})
            assert r.status_code == 200
            assert r.json()["code"] is None

            # Zone: name null 422; external_id null 200 terhapus;
            # field tidak dikirim tidak berubah.
            r = await c.patch(f"/api/zones/{ids.zone_id}", headers=root_h,
                              json={"name": None})
            assert r.status_code == 422
            r = await c.patch(f"/api/zones/{ids.zone_id}", headers=root_h,
                              json={"name": f"Zone {tag} Baru"})
            assert r.status_code == 200
            assert r.json()["external_id"] == "EXT-1"
            r = await c.patch(f"/api/zones/{ids.zone_id}", headers=root_h,
                              json={"external_id": None})
            assert r.status_code == 200
            assert r.json()["external_id"] is None

            # User role null -> 422, bukan 500; peran tidak berubah.
            r = await c.patch(f"/api/users/{ids.admin_id}", headers=root_h,
                              json={"role": None})
            assert r.status_code == 422
            r = await c.get(f"/api/users/{ids.admin_id}", headers=root_h)
            assert r.json()["role"] == "admin"

            # Field asing -> 422 pada PATCH dan POST.
            r = await c.patch(f"/api/zones/{ids.zone_id}", headers=root_h,
                              json={"name": "X", "asing": 1})
            assert r.status_code == 422
            r = await c.post("/api/zones", headers=root_h,
                             json={"name": f"Zone asing {tag}", "asing": 1})
            assert r.status_code == 422
    finally:
        await _cleanup(tag, ids)


async def test_patch_onu_info_customer_id_and_zone_splitter_rules():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    ids = await _seed(tag)
    try:
        root_h = _headers(ids.root_id, "superadmin")
        async with AsyncClient(transport=ASGITransport(app=app),
                               base_url="http://t") as c:
            info = f"/api/onus/{ids.serial}/info"
            # customer_id null -> 422, identitas tidak terhapus.
            r = await c.patch(info, headers=root_h,
                              json={"customer_id": None})
            assert r.status_code == 422
            # zone_id null saat splitter terpasang -> 422 service.
            r = await c.patch(info, headers=root_h, json={"zone_id": None})
            assert r.status_code == 422
            assert "splitter" in r.json()["detail"]
            # address null -> 200 terhapus; customer_id tetap.
            r = await c.patch(info, headers=root_h, json={"address": None})
            assert r.status_code == 200
            assert r.json()["address"] is None
            assert r.json()["customer_id"] == f"CUST-{tag}"
            # Lepas splitter dan zone bersamaan -> 200.
            r = await c.patch(info, headers=root_h,
                              json={"zone_id": None, "splitter_id": None,
                                    "splitter_port": None})
            assert r.status_code == 200
            assert r.json()["zone_id"] is None
            assert r.json()["splitter_id"] is None
            # Pasang lagi -> 200.
            r = await c.patch(info, headers=root_h,
                              json={"zone_id": ids.zone_id,
                                    "splitter_id": ids.splitter_id,
                                    "splitter_port": 1})
            assert r.status_code == 200
            assert r.json()["splitter_id"] == ids.splitter_id
    finally:
        await _cleanup(tag, ids)


# ---------------------------------------------------------------- PG: 6a

async def test_graph_signal_counts_raw_and_rollup():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    ids = await _seed(tag)
    try:
        base = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
        async with SessionLocal() as db:
            onus = [Onu(olt_id=ids.olt_id, pon_port_id=ids.pon_id,
                        onu_index=i, serial_number=f"R4B{tag}G{i}",
                        status="online", config_state="success")
                    for i in (2, 3)]
            db.add_all(onus)
            await db.flush()
            all_ids = [ids.onu_id, onus[0].id, onus[1].id]
            db.add_all([
                OnuSignalHistory(onu_id=all_ids[0], rx_power_dbm=-20.0,
                                 olt_rx_power_dbm=-25.0, status="online",
                                 sampled_at=base + timedelta(minutes=5)),
                OnuSignalHistory(onu_id=all_ids[1], rx_power_dbm=-22.0,
                                 olt_rx_power_dbm=-25.0, status="online",
                                 sampled_at=base + timedelta(minutes=6)),
                # ONU ketiga punya baris tetapi tanpa bacaan (LOS):
                # ikut total, tidak ikut terukur.
                OnuSignalHistory(onu_id=all_ids[2], rx_power_dbm=None,
                                 olt_rx_power_dbm=None, status="los",
                                 sampled_at=base + timedelta(minutes=7)),
            ])
            await db.commit()
        start, end = base, base + timedelta(hours=2)
        async with SessionLocal() as db:
            admin = await db.get(User, ids.admin_id)
            onu_ids = await graph_svc._onu_ids(db, admin, ids.olt_id)
            raw = await graph_svc._series_rows_raw(
                db, "signal", start, end, onu_ids, 60)
            await graph_svc.recompute_rollup(
                db, start, end, onu_ids=onu_ids, kinds=("signal",))
            await db.commit()
            roll = await graph_svc._series_rows_rollup(
                db, "signal", start, end, onu_ids, 60)
        for rows in (raw, roll):
            assert len(rows) == 1
            assert float(rows[0][1]) == pytest.approx(-21.0)
            assert rows[0][3] == 2  # terukur
            assert rows[0][4] == 3  # total
        points = graph_svc._points("signal", raw)
        assert points[0].onu_measured == 2
        assert points[0].onu_total == 3
    finally:
        await _cleanup(tag, ids)


# ---------------------------------------------------------------- PG: 6b

async def test_signal_history_bucketed_service():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    ids = await _seed(tag)
    try:
        now = datetime.now(UTC)
        # Sampel ditaruh relatif terhadap batas bucket 2 jam produksi
        # (SIGNAL_BUCKETS 7d, date_bin berorigin epoch): satu bucket
        # offline penuh lalu bucket berikutnya berisi online/los/online.
        # Bentuk lama menaruh sampel +31 menit dan mengharap bucket
        # 30 menit; lebar bucket produksi berubah 2026-12-03 (603759f)
        # menjadi 48h 30 menit, 7d 2 jam, 30d 6 jam.
        epoch = datetime(1970, 1, 1, tzinfo=UTC)
        bucket_start = epoch + timedelta(
            hours=2 * int((now - epoch).total_seconds() // 7200))
        older = bucket_start - timedelta(hours=4)
        newer = bucket_start - timedelta(hours=2)
        async with SessionLocal() as db:
            db.add_all([
                OnuSignalHistory(onu_id=ids.onu_id, rx_power_dbm=-22.0,
                                 status="offline",
                                 sampled_at=older + timedelta(minutes=1)),
                OnuSignalHistory(onu_id=ids.onu_id, rx_power_dbm=-20.0,
                                 tx_power_dbm=2.0, status="online",
                                 sampled_at=newer + timedelta(minutes=1)),
                OnuSignalHistory(onu_id=ids.onu_id, rx_power_dbm=None,
                                 status="los",
                                 sampled_at=newer + timedelta(minutes=2)),
                OnuSignalHistory(onu_id=ids.onu_id, rx_power_dbm=5.0,
                                 tx_power_dbm=3.0, status="online",
                                 sampled_at=newer + timedelta(minutes=3)),
            ])
            await db.commit()
        async with SessionLocal() as db:
            admin = await db.get(User, ids.admin_id)
            raw = await onu_service.signal_history(db, ids.serial, "24h", admin)
            week = await onu_service.signal_history(db, ids.serial, "7d", admin)
            month = await onu_service.signal_history(
                db, ids.serial, "30d", admin)
        # 24h tetap mentah: empat baris apa adanya.
        assert [r.status for r in raw] == [
            "offline", "online", "los", "online"]
        # 7d bucket 2 jam: bucket offline sendiri, bucket berikutnya LOS
        # menang, artefak 5.0 tidak menarik rata-rata, sample_count
        # menghitung sampel mentah.
        assert len(week) == 2
        assert week[0].status == "offline"
        assert week[0].rx_power_dbm == -22.0
        assert week[1].status == "los"
        assert week[1].rx_power_dbm == -20.0
        assert week[1].tx_power_dbm == 2.5
        assert week[1].sample_count == 3
        # 30d bucket 6 jam: jumlah sampel utuh, titik jauh lebih sedikit.
        assert sum(p.sample_count for p in month) == 4
        assert len(month) <= 2
        assert any(p.status == "los" for p in month)
    finally:
        await _cleanup(tag, ids)


# ---------------------------------------------------------------- PG: serial

async def test_mixed_case_serial_lookup_and_pending():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    ids = await _seed(tag)
    mixed = f"FhTt{tag}c1"
    pending_mixed = f"ZtEg{tag}p9"
    try:
        async with SessionLocal() as db:
            onu = await db.get(Onu, ids.onu_id)
            onu.serial_number = mixed  # baris lama berhuruf campuran
            db.add(UnconfiguredOnu(
                olt_id=ids.olt_id, pon_port_id=ids.pon_id,
                serial_number=pending_mixed,
                first_seen_at=datetime.now(UTC),
                last_seen_at=datetime.now(UTC)))
            await db.commit()
        async with SessionLocal() as db:
            admin = await db.get(User, ids.admin_id)
            # Lookup huruf kecil dan kanonis sama-sama menemukan baris.
            detail = await onu_service.get_onu(db, mixed.lower(), admin)
            assert detail.serial_number == mixed
            detail2 = await onu_service.get_onu(db, mixed.upper(), admin)
            assert detail2.id == ids.onu_id
            assert await onu_repo.exists_serial(
                db, ids.olt_id, mixed.upper()) is True
            pending = await onu_repo.get_pending(
                db, ids.olt_id, pending_mixed.lower())
            assert pending is not None
            assert pending.serial_number == pending_mixed
    finally:
        await _cleanup(tag, ids)
