"""Regresi jalan 2026-12-04 06:40 WIB.

Insiden live: GET /api/dashboard menjawab 422 after field
health_cli_at/health_snmp_at ditambah ke OltOut, karena query baris
OLT memakai load_only tanpa kedua kolom itu. Pydantic membaca atribut
ORM yang belum termuat di sesi async dan memicu MissingGreenlet.
Fase metrik juga dikunci: optik dan health yang berhasil harus
ter-commit sebelum fase berikutnya yang bisa rollback.
"""
from types import SimpleNamespace

import pytest
from sqlalchemy.dialects import postgresql

from app.core.exceptions import DriverError
from app.drivers.types import OltHealth
from app.repositories import olt_repo
from app.services import sync_service


class _Result:
    def __iter__(self):
        return iter(())


class _CapturingDb:
    def __init__(self):
        self.stmt = None

    async def execute(self, stmt):
        self.stmt = stmt
        return _Result()


@pytest.mark.asyncio
async def test_olt_rows_sql_loads_health_timestamps():
    db = _CapturingDb()
    await olt_repo.list_rows(db, None)
    sql = str(db.stmt.compile(dialect=postgresql.dialect())).lower()
    assert "olts.health_cli_at" in sql
    assert "olts.health_snmp_at" in sql
    # Pemangkasan kolom berat tetap berlaku.
    assert "olts.cli_password_enc" not in sql
    assert "olts.cards" not in sql


@pytest.mark.asyncio
async def test_olt_rows_sql_loads_every_oltout_column():
    """Setiap field kolom OltOut/OltRow wajib termuat load_only.

    Field skema baru yang lupa ditambahkan ke load_only is not gagal
    di suite lokal (tes DB ter-skip), tetapi meledak MissingGreenlet
    di produksi saat Pydantic membaca atribut yang belum termuat.
    Tes ini mengunci daftarnya dari skema, not dari ingatan.
    """
    from app.models.olt import Olt
    from app.schemas.olt import OltRow

    db = _CapturingDb()
    await olt_repo.list_rows(db, None)
    sql = str(db.stmt.compile(dialect=postgresql.dialect())).lower()
    columns = {c.key for c in Olt.__table__.columns}
    for field in OltRow.model_fields:
        if field in columns:
            assert f"olts.{field}" in sql, f"kolom {field} hilang dari load_only"


class _PhaseDb:
    """DB palsu yang meniru commit/rollback atas penanda fase."""

    def __init__(self, olt):
        self.olt = olt
        self.optical_written = False
        self.committed_optical = False
        self.committed_health_cli_at = None
        self.commits = 0
        self.rollbacks = 0

    async def commit(self):
        self.commits += 1
        self.committed_optical = self.optical_written
        self.committed_health_cli_at = self.olt.health_cli_at

    async def rollback(self):
        self.rollbacks += 1
        self.optical_written = self.committed_optical
        self.olt.health_cli_at = self.committed_health_cli_at


async def _coro(value):
    return value


class _PhaseDriver:
    async def fetch_health(self):
        return OltHealth(cpu_pct=10.0, cli_read=True, snmp_read=False)

    async def list_pon_ports(self):
        return []

    async def fetch_inventory(self):
        from app.drivers.types import OltInventory
        return OltInventory(onus=[], vlan_ids=[], state_total=0,
                            state_unresolved=0)


@pytest.mark.asyncio
async def test_metrics_phase_commits_survive_later_rollbacks(monkeypatch):
    olt = SimpleNamespace(
        id=158, status="offline", last_sync_at=None, last_error="lama",
        cpu_pct=None, ram_pct=None, temperature_c=None, uptime_seconds=None,
        software_version=None, sys_name=None, sys_location=None,
        cards=[], uplink_ports=[], health_cli_at=None, health_snmp_at=None,
    )
    db = _PhaseDb(olt)

    async def fake_inventory(_db, _olt, _inv, _pre, _now, **_kw):
        return {"onus_added": 0, "onus_updated": 0,
                "description_changed_onu_ids": []}

    async def fake_optical(_db, _olt, _driver, **_kw):
        _db.optical_written = True
        return {"updated": 1, "olt_marked_ok": True}

    async def failing_metadata(*_args, **_kwargs):
        raise DriverError("provisioning timeout")

    async def fake_upsert(_db, _olt_id, _ports, _now):
        return None

    async def failing_refresh(_db, _olt, _driver, prefetched=None):
        raise DriverError("oper state timeout")

    monkeypatch.setattr(sync_service, "_adoption_pre_fetch",
                        lambda _db, _olt: _coro({}))
    monkeypatch.setattr(sync_service, "_apply_adoption", fake_inventory)
    monkeypatch.setattr(sync_service, "sync_onu_optical", fake_optical)
    monkeypatch.setattr(
        sync_service.onboarding_sync, "sync_onu_metadata", failing_metadata)
    monkeypatch.setattr(sync_service, "_upsert_pon_ports", fake_upsert)
    monkeypatch.setattr(
        sync_service, "_refresh_pon_oper_states", failing_refresh)

    out = await sync_service.sync_olt_metrics(db, olt, _PhaseDriver())

    assert out["metadata_failed"] is True
    assert out["pon_refresh_failed"] is True
    # Rollback metadata tidak membuang optik; rollback PON tidak
    # membuang cap health CLI.
    assert db.optical_written is True
    assert olt.health_cli_at is not None
    assert olt.cpu_pct == 10.0
    assert db.commits >= 3
    assert db.rollbacks == 2

# --- D24: sentinel PPPoE di jalur running-config ---------------------------

def test_sync_wan_from_running_unreadable_pppoe_keeps_columns():
    from app.services.onu_service import _sync_wan_from_running

    onu = SimpleNamespace(
        wan_mode="pppoe", onu_mode="routing", pppoe_username="lama@isp",
        pppoe_password_enc=b"enkripsi-lama", wan_vlan=15)
    _sync_wan_from_running(
        onu, "pppoe 1 nat enable user pelanggan@isp password\nflow 1 pri 0 vlan 20",
        set())
    # Pasangan tidak terbaca: kolom PPPoE utuh, VLAN WAN tetap mengikuti.
    assert onu.pppoe_username == "lama@isp"
    assert onu.pppoe_password_enc == b"enkripsi-lama"
    assert onu.wan_mode == "pppoe"
    assert onu.wan_vlan == 20
    _sync_wan_from_running(
        onu, f"pppoe 1 user {'u' * 101} password rahasia", set())
    assert onu.pppoe_username == "lama@isp"


def test_sync_wan_from_running_user_without_password_clears_old_secret():
    from app.services.onu_service import _sync_wan_from_running

    onu = SimpleNamespace(
        wan_mode="dhcp", onu_mode=None, pppoe_username="lama@isp",
        pppoe_password_enc=b"enkripsi-lama", wan_vlan=None)
    _sync_wan_from_running(onu, "pppoe 1 nat enable user baru@isp", set())
    # Putaran 323 D1 membalik penilaian lama tes ini: baris
    # pppoe tanpa klausa password adalah baris terpotong
    # (builder tidak pernah membuat PPPoE tanpa password),
    # jadi pasangan tidak terbaca dan adopsi ditahan —
    # kredensial lama tidak dikosongkan oleh bacaan rusak.
    assert onu.pppoe_username == "lama@isp"
    assert onu.pppoe_password_enc == b"enkripsi-lama"


def test_wan_block_unreadable_username_not_blank():
    from app.drivers.onu_report import wan_block_offline

    out = wan_block_offline(
        "Host ID: 1\nCurrent IP address: 0.0.0.0\n",
        "pppoe 1 user pelanggan@isp password")
    assert "unreadable" in out


# --- R1: timeout transport menjadi DriverError -----------------------------

def test_wrap_command_error_timeout_and_cancel():
    import asyncio

    from app.core.exceptions import wrap_command_error

    assert isinstance(wrap_command_error(TimeoutError()), DriverError)

    class ReadTimeout(Exception):
        pass

    assert isinstance(wrap_command_error(ReadTimeout()), DriverError)
    cancelled = asyncio.CancelledError()
    assert wrap_command_error(cancelled) is cancelled


@pytest.mark.asyncio
async def test_ssh_transport_timeout_becomes_driver_error():
    from app.drivers.transport.ssh import SshTransport

    transport = SshTransport.__new__(SshTransport)

    class _Conn:
        def send_command_timing(self, *_a, **_k):
            import time
            time.sleep(0.3)
            return "ok"

    transport._conn = _Conn()
    with pytest.raises(DriverError):
        await transport.send_command("show card", timeout_s=0.01)


@pytest.mark.asyncio
async def test_metrics_inventory_failure_still_runs_snmp_phases(monkeypatch):
    olt = SimpleNamespace(
        id=158, status="offline", last_sync_at=None, last_error="lama",
        cpu_pct=None, ram_pct=None, temperature_c=None, uptime_seconds=None,
        software_version=None, sys_name=None, sys_location=None,
        cards=[], uplink_ports=[], health_cli_at=None, health_snmp_at=None,
    )
    db = _PhaseDb(olt)

    async def failing_inventory(_db, _olt, _inv, _pre, _now, **_kw):
        raise DriverError("timeout inventaris")

    async def fake_optical(_db, _olt, _driver, **_kw):
        _db.optical_written = True
        return {"updated": 1, "olt_marked_ok": True}

    async def fake_metadata(*_args, **_kwargs):
        return {"filled_zone": 0}

    async def fake_upsert(_db, _olt_id, _ports, _now):
        return None

    async def fake_refresh(_db, _olt, _driver, prefetched=None):
        return 3

    monkeypatch.setattr(sync_service, "_adoption_pre_fetch",
                        lambda _db, _olt: _coro({}))
    monkeypatch.setattr(sync_service, "_apply_adoption", failing_inventory)
    monkeypatch.setattr(sync_service, "sync_onu_optical", fake_optical)
    monkeypatch.setattr(
        sync_service.onboarding_sync, "sync_onu_metadata", fake_metadata)
    monkeypatch.setattr(sync_service, "_upsert_pon_ports", fake_upsert)
    monkeypatch.setattr(
        sync_service, "_refresh_pon_oper_states", fake_refresh)

    out = await sync_service.sync_olt_metrics(db, olt, _PhaseDriver())
    assert out["inventory_failed"] is True
    assert db.optical_written is True
    assert olt.health_cli_at is not None
    assert out["pon_oper_written"] == 3


@pytest.mark.asyncio
async def test_fetch_health_one_cli_failure_keeps_other_fields():
    from contextlib import asynccontextmanager

    from app.drivers.zte_c320 import ZteC320Driver

    driver = ZteC320Driver.__new__(ZteC320Driver)

    @asynccontextmanager
    async def fake_open_cli():
        yield object()

    async def fake_read(_cli, command, read_timeout=60):
        if command == "show card":
            return "1 1 0 SCXN SCXN 2 V1.0 V5.10.50 online\n"
        if command == "show processor":
            raise DriverError("timeout processor")
        return "1/1/0 firmware MVR V5.10.50.30 2024\n"

    async def fake_temp():
        return 43.0

    async def fake_uptime():
        return 12345

    async def fake_uplinks():
        return ["gei_1/3/1"]

    async def fake_str(_oid):
        return None

    driver._open_cli = fake_open_cli
    driver._read = fake_read
    driver._snmp_temperature_c = fake_temp
    driver._snmp_uptime_seconds = fake_uptime
    driver._list_uplink_ports = fake_uplinks
    driver._snmp_first_str = fake_str

    health = await driver.fetch_health()
    assert health.software_version == "V5.10.50.30"
    assert health.temperature_c == 43.0
    assert health.cards and health.cards[0].slot == 0
    # Processor gagal: cap CLI tidak maju, cap SNMP maju (temperature+uptime ada).
    assert health.cli_read is False
    assert health.snmp_read is True


# --- P4: gerbang egress VLAN ------------------------------------------------

class _EgressDb:
    # Gerbang egress kini dua query scalar: bukti FK vlan_id lalu bukti
    # contains service_vlan_ids (dulu pemindaian Python atas execute).
    def __init__(self, fk_hit=None, service_hit=None):
        self.hits = [fk_hit, service_hit]

    async def scalar(self, _stmt):
        return self.hits.pop(0) if self.hits else None

    async def execute(self, _stmt):
        # Bayangan VLAN global (putaran 595): tidak ada baris OLT.
        return SimpleNamespace(first=lambda: None)


@pytest.mark.asyncio
async def test_vlan_egress_gate_blocks_new_vlan_without_uplink():
    from app.core.exceptions import ValidationAppError
    from app.services.onu_service import require_vlan_egress

    vlan = SimpleNamespace(id=9, olt_id=158, vlan_id=77, uplink_ports={})
    with pytest.raises(ValidationAppError):
        await require_vlan_egress(_EgressDb(), vlan, 158)
    # Sudah punya port uplink: lolos tanpa query.
    vlan.uplink_ports = {"gei_1/3/1": "tagged"}
    await require_vlan_egress(_EgressDb(), vlan, 158)
    # VLAN adopsi yang sudah used by an ONU lain: lolos.
    vlan.uplink_ports = {}
    await require_vlan_egress(_EgressDb(fk_hit=42), vlan, 158)
    await require_vlan_egress(_EgressDb(service_hit=7), vlan, 158)
    # VLAN global dikecualikan.
    vlan.olt_id = None
    await require_vlan_egress(_EgressDb(), vlan, 158)


# --- R6: parser tahan token aneh -------------------------------------------

def test_parsers_survive_unicode_and_huge_digit_tokens():
    from app.drivers import zte_c320 as zc

    cards = zc._parse_cards(
        "1 1 0 SCXN SCXN ² V1.0 V5.10.50 online\n"
        "1 1 1 GFBT 16 V2.1 online\n"
        f"1 1 {'9' * 5000} GFBT 16 V2.1 online\n")
    assert [c.slot for c in cards] == [1]
    assert zc._parse_vlan_summary(f"1-3,{'9' * 5000},5") == [1, 2, 3, 5]
    assert zc._parse_onu_ids(f"onu {'9' * 5000} type ALL-ONT\nonu 7 type ALL-ONT") == [7]
    assert zc._parse_processor(f"1 1 {'9' * 5000} 10% 10% 10% 1024 20%\n") == {}


def test_stanza_complete_semantics_kept():
    from app.drivers.zte_c320 import _stanza_complete

    assert _stanza_complete("body\n!\n", 5) is True
    assert _stanza_complete("body\nbaris wrap aneh\n", 5) is False
    assert _stanza_complete("body\n", 5) is False
    assert _stanza_complete("body\n\ninterface gpon-onu_1/1/1:2\n", 5) is True


@pytest.mark.asyncio
async def test_list_unconfigured_unparsed_output_raises():
    from app.drivers.zte_c320 import ZteC320Driver

    driver = ZteC320Driver.__new__(ZteC320Driver)
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def fake_open_cli():
        yield object()

    async def fake_read(_cli, _command, read_timeout=60):
        return "format baru firmware tanpa baris onu sah\nOLT#"

    driver._open_cli = fake_open_cli
    driver._read = fake_read
    with pytest.raises(DriverError):
        await driver.list_unconfigured()


# --- D24: relink deskripsi dan token terpotong ------------------------------

def test_truncated_description_drops_tail_token():
    from app.services.onu_device_metadata import parse_device_description

    desc = "name_X_zone_Wonogiri_descr_Jl. A_odb_WNG-01B0"
    meta = parse_device_description(desc, truncated=True)
    assert meta.zone == "Wonogiri"
    assert meta.splitter is None
    meta_full = parse_device_description(desc + "102_authd_20260101")
    assert meta_full.splitter == "WNG-01B0102"


@pytest.mark.asyncio
async def test_metadata_relink_survives_provisioning_failure(monkeypatch):
    from app.services import onboarding_sync

    onu = SimpleNamespace(
        id=5, olt_id=158, pon_port_id=1, onu_index=1,
        description="name_X_zone_Wonogiri_descr_Jl. A_odb_WNG-01B0102_authd_20260101",
        zone_id=99, splitter_id=None, splitter_port=None, address=None,
        contact=None, external_id=None, registered_at=None,
        distance_m=None, last_sync_at=None, line_profile_id=None,
        srv_profile_id=None, service_vlan_ids=None, vlan_id=None,
        download_speed_profile_id=None, upload_speed_profile_id=None)
    olt = SimpleNamespace(id=158, owner_id=1)

    class _Db:
        async def execute(self, _stmt):
            class _R:
                def scalars(self):
                    return [onu]

            return _R()

    class _Driver:
        async def fetch_provisioning(self):
            raise DriverError("SNMP timeout")

    async def fake_zone(_db, _owner, _name, create=True):
        return SimpleNamespace(id=7)

    async def fake_splitter(_db, _name, zone_id=None, olt_id=None, create=True):
        return SimpleNamespace(id=8)

    monkeypatch.setattr(
        onboarding_sync.master_data_service, "get_or_create_zone", fake_zone)
    monkeypatch.setattr(
        onboarding_sync.master_data_service, "get_or_create_splitter",
        fake_splitter)
    # Pra-resolusi massal putaran 267 kosong: fallback
    # get_or_create di atas yang melayani, seperti sebelumnya.
    async def fake_zones_bulk(_db, _owner, _names):
        return {}

    async def fake_splitters_bulk(_db, *, olt_id, requests, existing_ids=()):
        return {}, set(), {}, set()

    async def fake_owners_bulk(_db, _zone_ids):
        return {}

    monkeypatch.setattr(
        onboarding_sync.master_data_service, "find_zones_bulk",
        fake_zones_bulk)
    monkeypatch.setattr(
        onboarding_sync.master_data_service, "find_splitters_bulk",
        fake_splitters_bulk)
    monkeypatch.setattr(
        onboarding_sync.master_data_service, "zone_owners_bulk",
        fake_owners_bulk)

    stats = await onboarding_sync.sync_onu_metadata(
        _Db(), olt, _Driver(), create_master=True,
        description_changed_ids={5})
    assert stats["provisioning_failed"] is True
    assert onu.zone_id == 7
    assert onu.splitter_id == 8
    assert stats["relinked_zone"] == 1
