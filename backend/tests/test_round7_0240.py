"""Putaran ketujuh 2026-12-04 02:40: kapasitas PON efektif, push profil
ke OLT yang salah, normalisasi port VLAN, batas skema, gate reboot
massal, dan penanda rollup berfase."""

from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app.core.exceptions import (
    CommandRejectedError,
    ConflictError,
    ForbiddenError,
    ValidationAppError,
)
from app.drivers.types import DriverResult, TrafficProfile
from app.models.olt import Olt, PonPort, pon_capacity
from app.models.onu import Onu
from app.models.speed_profile import SpeedProfile
from app.schemas.onu import AuthorizeBody
from app.schemas.vlan import VlanCreate, VlanPorts
from app.services import graph_data_service, olt_service, onu_service
from app.services import speed_profile_service, vlan_service


@pytest.fixture(autouse=True)
def _allow_writes(monkeypatch):
    monkeypatch.setattr("app.services.onu_service.settings.allow_write_commands", True)


async def _noop_log(*_a, **_kw):
    return None


# --- kapasitas PON efektif ---------------------------------------------------

def test_pon_capacity_override_wins_over_default():
    olt = Olt(id=1, max_onu_per_port=128)
    assert pon_capacity(PonPort(id=1, max_onus=8), olt) == 8
    assert pon_capacity(PonPort(id=2, max_onus=None), olt) == 128
    assert pon_capacity(PonPort(id=3, max_onus=200), olt) == 200


class _ScalarSeqDb:
    def __init__(self, values):
        self.values = list(values)

    async def scalar(self, _stmt):
        return self.values.pop(0)


class _CapacityFactsDb:
    """Fake cek lantai kapasitas: satu execute mengembalikan
    (jumlah, largest existing ONU ID). scalar() tetap ada supaya tes ini
    juga jalan terhadap bentuk lama dua query, dan jumlah statement
    total yang membedakannya (putaran 48)."""

    def __init__(self, count, max_index):
        self.count, self.max_index = count, max_index
        self.statements = 0
        self._scalar_values = [count, max_index]

    async def scalar(self, _stmt):
        self.statements += 1
        return self._scalar_values.pop(0)

    async def execute(self, _stmt):
        self.statements += 1
        count, max_index = self.count, self.max_index

        class _R:
            def one(self_inner):
                return (count, max_index)
        return _R()


async def test_capacity_floor_rejects_below_max_index():
    # Satu ONU di index 100: penurunan ke 50 lolos hitungan jumlah
    # (1 <= 50) tetapi harus ditolak oleh largest existing ONU ID.
    pon = SimpleNamespace(id=7, slot=1, port=2, max_onus=None)
    db = _CapacityFactsDb(1, 100)
    with pytest.raises(ConflictError, match="largest existing ONU ID"):
        await olt_service._check_pon_capacity_floor(
            db, Olt(id=1, max_onu_per_port=128), pon=pon, new_max_onus=50)
    assert db.statements == 1


async def test_capacity_floor_accepts_above_max_index():
    pon = SimpleNamespace(id=7, slot=1, port=2, max_onus=None)
    db = _CapacityFactsDb(2, 5)
    await olt_service._check_pon_capacity_floor(
        db, Olt(id=1, max_onu_per_port=128), pon=pon, new_max_onus=8)
    assert db.statements == 1


class _AuthorizeDb:
    def __init__(self, onu, pon, olt):
        self.onu, self.pon, self.olt = onu, pon, olt
        self.commits = 0

    async def get(self, model, _pk):
        return {Onu: self.onu, PonPort: self.pon, Olt: self.olt}[model]

    async def scalar(self, stmt):
        if "FOR UPDATE" in str(stmt):
            return self.pon
        return None

    async def execute(self, stmt):
        # Penilaian kapasitas index eksplisit membaca skalar
        # PonPort/Olt di dalam savepoint (putaran 262); bacaan
        # lain (index terpakai DB) tetap scalars kosong.
        sql = str(stmt)
        if "FROM pon_ports" in sql:
            row = (self.pon.id, self.pon.max_onus)
        elif "FROM olts" in sql:
            row = (self.olt.id, self.olt.max_onu_per_port)
        else:
            row = None
        return SimpleNamespace(
            first=lambda: row,
            scalars=lambda: SimpleNamespace(all=lambda: []))

    async def flush(self):
        pass

    async def begin_nested(self):
        class _Nested:
            async def rollback(self_inner):
                pass

        return _Nested()

    async def commit(self):
        self.commits += 1

    @property
    def no_autoflush(self):
        # Cek bentrok dini authorize (putaran 182 C1) berjalan di
        # bawah no_autoflush: fake menjawab konteks kosong.
        import contextlib
        return contextlib.nullcontext()


class _ListDriver:
    def __init__(self, ids):
        self.ids = ids
        self.authorize_calls = 0

    async def list_onu_ids(self, _slot, _port):
        return list(self.ids)

    async def authorize(self, _req):
        self.authorize_calls += 1
        return DriverResult(success=True, raw_command="onu", raw_output="")


async def test_worker_pick_respects_pon_override():
    # Override 2 dan index 1-2 terpakai: PON penuh, bukan memilih 3
    # dari default OLT 128.
    onu = Onu(id=9, olt_id=1, pon_port_id=7, serial_number="ZTEGC0000001",
              onu_index=None, config_state="configuring")
    pon = PonPort(id=7, olt_id=1, slot=1, port=2, max_onus=2)
    db = _AuthorizeDb(onu, pon, Olt(id=1, max_onu_per_port=128))
    job = SimpleNamespace(id=3, onu_id=9, created_by=None, job_type="authorize_onu")
    with pytest.raises(CommandRejectedError, match="full"):
        await onu_service.authorize_onu(db, job, _ListDriver([1, 2]))
    assert onu.config_state == "failed"


async def test_worker_rejects_explicit_index_above_override():
    onu = Onu(id=9, olt_id=1, pon_port_id=7, serial_number="ZTEGC0000001",
              onu_index=100, config_state="configuring")
    pon = PonPort(id=7, olt_id=1, slot=1, port=2, max_onus=8)
    db = _AuthorizeDb(onu, pon, Olt(id=1, max_onu_per_port=128))
    job = SimpleNamespace(id=3, onu_id=9, created_by=None, job_type="authorize_onu")
    driver = _ListDriver([])
    with pytest.raises(CommandRejectedError, match="exceeds the capacity"):
        await onu_service.authorize_onu(db, job, driver)
    assert driver.authorize_calls == 0
    assert onu.config_state == "failed"


# --- speed profile -----------------------------------------------------------

def test_merge_profiles_duplicate_clean_names_one_row():
    device = [
        TrafficProfile("SMARTOLT-5M_DN", "download", 5000),
        TrafficProfile("5M_DN", "download", 5000),
    ]
    rows = speed_profile_service.merge_profiles([], device)
    assert len(rows) == 1


class _PushDb:
    def __init__(self, profile):
        self.profile = profile

    async def get(self, _model, _pk):
        return self.profile

    async def execute(self, _stmt):
        # Bacaan kolom profil awal push (putaran 595).
        profile = self.profile
        return SimpleNamespace(first=lambda: profile)

    async def commit(self):
        pass


class _PushDriver:
    def __init__(self):
        self.calls = []

    async def create_traffic_profile(self, name, direction, kbps):
        self.calls.append((name, direction, kbps))
        return DriverResult(success=True, raw_command="profile", raw_output="")


async def test_push_profile_wrong_olt_fails_before_driver(monkeypatch):
    profile = SpeedProfile(id=5, name="PAKET20", direction="upload",
                           speed_kbps=10000, olt_id=9, is_active=True)
    driver = _PushDriver()
    monkeypatch.setattr(speed_profile_service, "log_activity", _noop_log)
    job = SimpleNamespace(id=1, created_by=None, olt_id=8,
                          payload={"speed_profile_id": 5})
    with pytest.raises(ConflictError, match="moved to another OLT"):
        await speed_profile_service.push_to_olt(_PushDb(profile), job, driver)
    assert driver.calls == []
    assert profile.device_profile_id is None


async def test_push_profile_global_fails_before_driver(monkeypatch):
    profile = SpeedProfile(id=5, name="PAKET20", direction="upload",
                           speed_kbps=10000, olt_id=None, is_active=True)
    driver = _PushDriver()
    monkeypatch.setattr(speed_profile_service, "log_activity", _noop_log)
    job = SimpleNamespace(id=1, created_by=None, olt_id=8,
                          payload={"speed_profile_id": 5})
    with pytest.raises(ConflictError, match="moved to another OLT"):
        await speed_profile_service.push_to_olt(_PushDb(profile), job, driver)
    assert driver.calls == []


# --- port VLAN ---------------------------------------------------------------

def test_normalize_ports_empty_rejected():
    with pytest.raises(ValidationAppError):
        vlan_service._normalize_ports({})
    with pytest.raises(ValidationAppError):
        vlan_service._normalize_ports(None)
    with pytest.raises(ValidationAppError):
        vlan_service._normalize_ports({"gei_1/5/1": "trunk"})


def test_normalize_ports_conflicting_duplicate_rejected():
    with pytest.raises(ValidationAppError, match="conflicting"):
        vlan_service._normalize_ports({"gei-1/5/1": "tagged", "gei_1/5/1": "untagged"})
    assert vlan_service._normalize_ports(
        {"gei-1/5/1": "tagged", "gei_1/5/1": "tagged"}) == {"gei_1/5/1": "tagged"}


def test_vlan_ports_schema_rejects_bad_names():
    with pytest.raises(ValidationError):
        VlanPorts(ports={"..": "tagged"})
    with pytest.raises(ValidationError):
        VlanPorts(ports={"eth0": "tagged"})
    with pytest.raises(ValidationError):
        VlanPorts(ports={"gei_1/5/1" + "x" * 40: "tagged"})
    assert VlanPorts(ports={"gei-1/5/1": "tagged"}).ports == {"gei-1/5/1": "tagged"}


# --- batas skema -------------------------------------------------------------

def test_schema_integer_bounds():
    with pytest.raises(ValidationError):
        VlanCreate(vlan_id=100, name="INTERNET", gemport=2147483648)
    body = dict(olt_id=1, serial_number="ZTEGC0000001", customer_id="C1",
                customer_name="Customer")
    with pytest.raises(ValidationError):
        AuthorizeBody(**body, onu_index=257)
    assert AuthorizeBody(**body, onu_index=256).onu_index == 256


# --- gate reboot massal ------------------------------------------------------

async def test_pon_reboot_writes_off_rejected(monkeypatch):
    monkeypatch.setattr("app.services.onu_service.settings.allow_write_commands", False)
    user = SimpleNamespace(id=1, role="superadmin")
    with pytest.raises(ForbiddenError):
        await olt_service._reboot_onus(
            _ScalarSeqDb([]), 1, user, 1, 2, confirm=True)


# --- penanda rollup ----------------------------------------------------------

def test_window_delete_bound():
    with pytest.raises(ValidationAppError, match="366"):
        graph_data_service._window(date(2024, 1, 1), date(2025, 6, 1))
    start, end = graph_data_service._window(date(2025, 1, 1), date(2025, 12, 31))
    assert end - start == timedelta(days=365)


def test_parse_dirty_marker_phase_and_strictness():
    now = datetime.now(UTC)
    marker = graph_data_service._parse_dirty_marker({
        "start": now.isoformat(), "end": (now + timedelta(hours=1)).isoformat(),
        "kinds": ["traffic"], "onu_ids": [1, 2], "phase": "deleting",
        "updated_at": now.isoformat(),
    })
    assert marker["phase"] == "deleting"
    assert marker["updated_at"] == now
    # onu_ids string bukan daftar id: penanda rusak, bukan karakter.
    assert graph_data_service._parse_dirty_marker({
        "start": now.isoformat(), "end": (now + timedelta(hours=1)).isoformat(),
        "kinds": ["traffic"], "onu_ids": "12",
    }) is None
    # Datetime tanpa zone dan rentang terbalik: rusak.
    assert graph_data_service._parse_dirty_marker({
        "start": "2026-01-01T00:00:00", "end": "2026-01-02T00:00:00",
        "kinds": ["traffic"],
    }) is None
    assert graph_data_service._parse_dirty_marker({
        "start": (now + timedelta(hours=1)).isoformat(), "end": now.isoformat(),
        "kinds": ["traffic"],
    }) is None


async def test_marker_blocks_only_intersecting_scope():
    marker = {"onu_ids": [10, 11]}
    assert await graph_data_service._marker_blocks(None, marker, [11, 12]) is True
    assert await graph_data_service._marker_blocks(None, marker, [12, 13]) is False
    assert await graph_data_service._marker_blocks(None, marker, None) is True
    assert await graph_data_service._marker_blocks(None, {"onu_ids": None}, [1]) is True
