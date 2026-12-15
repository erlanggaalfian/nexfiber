"""Unit test Fase B4: parser profile speed ZTE + merge hasil "Baca dari OLT",
plus push VLAN/speed profile lewat driver palsu (TIDAK pernah menyentuh device nyata).
"""

from types import SimpleNamespace

import pytest

from app.core.exceptions import CommandRejectedError
from app.drivers.types import DriverResult, TrafficProfile
from app.drivers.zte_c320 import _parse_traffic_profiles
from app.models.speed_profile import SpeedProfile
from app.services import speed_profile_service, vlan_service

CLI_OUTPUT = """
profile tcont PAKET20_UP type 5 fixed 64 assured 64 maximum 20000
profile tcont PAKET50_UP type 5 fixed 64 assured 64 maximum 50000
profile traffic PAKET20_DN sir 1000 pir 20000
profile traffic PAKET50_DN sir 1000 pir 50000
profile traffic BROKEN_DN sir 1000
ZXAN#
"""


def test_parse_traffic_profiles():
    got = _parse_traffic_profiles(CLI_OUTPUT)
    assert got == [
        TrafficProfile("PAKET20_UP", "upload", 20000),
        TrafficProfile("PAKET50_UP", "upload", 50000),
        TrafficProfile("PAKET20_DN", "download", 20000),
        TrafficProfile("PAKET50_DN", "download", 50000),
        TrafficProfile("BROKEN_DN", "download", None),
    ]


def test_merge_profiles_skips_known_unpaired_and_unparsed():
    device = _parse_traffic_profiles(CLI_OUTPUT) + [TrafficProfile("ORPHAN_UP", "upload", 1000)]
    existing = [SpeedProfile(name="PAKET20", direction="download", speed_kbps=20000)]
    # Putaran 115: nama yang dikembalikan adalah nama device utuh.
    assert speed_profile_service.merge_profiles(existing, device) == [
        ("PAKET20_UP", "upload", 20000), ("PAKET50_UP", "upload", 50000),
        ("PAKET50_DN", "download", 50000), ("ORPHAN_UP", "upload", 1000),
    ]


# --- driver palsu: push VLAN / speed profile tanpa device nyata --------------

class FakeDriver:
    def __init__(self, success=True):
        self.success = success
        self.calls: list[tuple] = []

    async def create_vlan(self, vlan_id, description):
        self.calls.append(("create_vlan", vlan_id, description))
        return self._result(f"vlan {vlan_id}")

    async def delete_vlan(self, vlan_id):
        self.calls.append(("delete_vlan", vlan_id))
        return self._result(f"no vlan {vlan_id}")

    async def create_traffic_profile(self, name, direction, kbps):
        self.calls.append(("create_traffic_profile", name, direction, kbps))
        suffix = "_UP" if direction == "upload" else "_DN"
        return self._result(f"profile tcont {name}{suffix}")

    def _result(self, command):
        return DriverResult(
            success=self.success, raw_command=command,
            raw_output="" if self.success else "%Error: command rejected",
            message="" if self.success else "OLT rejected command",
        )


class FakeJob:
    id = 1
    created_by = None
    olt_id = 8

    def __init__(self, payload):
        self.payload = payload


class FakeDb:
    """Cukup for service: get() objek yang sudah disiapkan, add/delete/commit dicatat."""

    def __init__(self, obj):
        self.obj = obj
        self.deleted: list = []
        self.added: list = []
        self.commits = 0

    async def get(self, _model, _pk, **_kw):
        return self.obj

    async def scalar(self, stmt):
        # push_delete mengunci baris VLAN lewat scalar(select ... FOR
        # UPDATE): kembalikan objeknya. Guard _ensure_unused memakai
        # db.scalar() hitungan rujukan: tidak ada rujukan, jadi None.
        if "FOR UPDATE" in str(stmt):
            return self.obj
        return None

    async def execute(self, stmt):
        # Guard _ensure_unused membaca probe rujukannya lewat satu
        # UNION ALL (putaran 96): tidak ada rujukan, jadi kosong.
        # push_delete mengosongkan FK baris ONU terhapus lewat UPDATE.
        if getattr(stmt, "is_select", False):
            if "speed_kbps" in str(stmt):
                obj = self.obj
                return SimpleNamespace(first=lambda: obj)
            return []
        return SimpleNamespace(rowcount=0)

    async def scalars(self, stmt):
        # olt_preset_owner_ids membaca penerima akses bersama
        # (putaran 115): tidak ada penerima akses pada fake ini.
        return []

    def add(self, obj):
        self.added.append(obj)

    async def delete(self, obj):
        self.deleted.append(obj)

    async def flush(self):
        pass

    async def commit(self):
        self.commits += 1


@pytest.fixture(autouse=True)
def _allow_writes(monkeypatch):
    monkeypatch.setattr("app.services.onu_service.settings.allow_write_commands", True)


async def test_push_create_vlan_sends_command_and_activates(monkeypatch):
    from app.models.vlan import Vlan

    vlan = Vlan(id=3, olt_id=8, vlan_id=100, name="INTERNET", description=None, is_active=False)
    db, driver = FakeDb(vlan), FakeDriver()
    monkeypatch.setattr(vlan_service, "log_activity", _noop_log)
    out = await vlan_service.push_create(db, FakeJob({"vlan_db_id": 3}), driver)
    assert driver.calls == [("create_vlan", 100, "INTERNET")]
    assert vlan.is_active is True
    # Jejak CLI live (tab VLANs/Interfaces) ikut di job.result sebagai debug_log.
    assert out["debug_log"]["command"] == "vlan 100"
    assert out["debug_log"]["success"] is True


async def test_push_delete_vlan_removes_row(monkeypatch):
    from app.models.vlan import Vlan

    vlan = Vlan(id=3, olt_id=8, vlan_id=100, name="INTERNET")
    db, driver = FakeDb(vlan), FakeDriver()
    monkeypatch.setattr(vlan_service, "log_activity", _noop_log)
    await vlan_service.push_delete(db, FakeJob({"vlan_db_id": 3}), driver)
    assert driver.calls == [("delete_vlan", 100)]
    assert db.deleted == [vlan]


async def test_rejected_vlan_command_raises_and_keeps_row(monkeypatch):
    from app.models.vlan import Vlan

    vlan = Vlan(id=3, olt_id=8, vlan_id=100, name="INTERNET")
    db, driver = FakeDb(vlan), FakeDriver(success=False)
    monkeypatch.setattr(vlan_service, "log_activity", _noop_log)
    with pytest.raises(CommandRejectedError):
        await vlan_service.push_delete(db, FakeJob({"vlan_db_id": 3}), driver)
    assert db.deleted == []


async def test_push_speed_profile_sets_device_profile_name(monkeypatch):
    profile = SpeedProfile(id=5, name="PAKET20", direction="upload", speed_kbps=10000, olt_id=8)
    db, driver = FakeDb(profile), FakeDriver()
    monkeypatch.setattr(speed_profile_service, "log_activity", _noop_log)
    await speed_profile_service.push_to_olt(db, FakeJob({"speed_profile_id": 5}), driver)
    assert driver.calls == [("create_traffic_profile", "PAKET20", "upload", 10000)]
    assert profile.device_profile_id == "PAKET20_UP"


async def _noop_log(*_a, **_kw):
    return None
