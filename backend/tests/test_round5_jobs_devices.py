"""Putaran kelima area C (job/worker) + D (integrasi device SNMP/CLI).

Temuan yang dikunci tes ini:
1. delete_vlan / delete ONU / aksi ONU langsung: perintah `no ...` yang
   targetnya sudah is not ada di device adalah keadaan tujuan tercapai
   (absent_ok), dan langkah `write` tetap jalan — retry after kegagalan
   parsial is not berhenti permanen dan startup-config is not menyimpan
   entri yang sudah terhapus.
2. Metadata SNMP: baris deskripsi absen dari tabel = unreadable
   (None), not deskripsi kosong; sinkron is not mengosongkan deskripsi
   dan turunan zone/splitter karenanya.
3. Push speed profile: penolakan "already exist" only sukses bila
   profile terbukti ada di device dengan kbps yang sama.
4. mark_failed terminal melepas kunci klaim dan menyimpan attempts.
5. Parser menolak digit Unicode non-desimal tanpa meledak (satu baris
   rusak is not menjatuhkan job).
"""
import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, select, text

from app.core.db import SessionLocal, engine
from app.core.exceptions import CommandRejectedError
from app.drivers.types import DriverResult, OnuMetadataSample, TrafficProfile
from app.drivers.zte_c320 import (
    OID_ONU_DESCRIPTION,
    OID_ONU_NAME,
    OID_ONU_SERIAL,
    OID_ONU_TYPE,
    ZteC320Driver,
    _duration_seconds,
    _kbps_after,
    _oid_suffix_ints,
    _parse_onu_ids,
    encode_pon_ifindex,
)
from app.models.job import Job
from app.models.olt import Olt, PonPort
from app.models.onu import Onu
from app.models.speed_profile import SpeedProfile
from app.models.user import User
from app.repositories import job_repo
from app.services import speed_profile_service, sync_service

WRITE_OK = "Collecting configuration into memory...\nWriting configuration into flash....[OK]\nZXAN#"
ABSENCE = "%Code 63953-GPONRM : The entry does not exist."
SYNTAX_ERROR = "%Error 20206: Unrecognized command"


def _driver() -> ZteC320Driver:
    return ZteC320Driver(
        host="192.0.2.1", cli_username="u", cli_password="x", cli_protocol="ssh",
        cli_port=22, snmp_community="c", snmp_port=161,
    )


class _FakeCli:
    """CLI palsu: keluaran per perintah dari peta, write selalu [OK]."""

    def __init__(self, outputs: dict[str, str]):
        self.outputs = outputs
        self.sent: list[str] = []
        self.write_calls = 0

    async def send_command(self, command: str) -> str:
        self.sent.append(command)
        return self.outputs.get(command, "ZXAN(config)#")

    async def show(self, command: str, read_timeout: float = 60) -> str:
        assert command == "write"
        self.write_calls += 1
        return WRITE_OK


class _FakeCliCtx:
    def __init__(self, cli: _FakeCli):
        self.cli = cli

    async def __aenter__(self):
        return self.cli

    async def __aexit__(self, *_exc):
        return None


def _with_cli(monkeypatch, outputs: dict[str, str]) -> _FakeCli:
    cli = _FakeCli(outputs)
    driver = _driver()
    monkeypatch.setattr(driver, "_open_cli", lambda: _FakeCliCtx(cli))
    return driver, cli


# --- 1: absent_ok pada penghapusan -------------------------------------------

async def test_delete_vlan_absent_target_still_writes(monkeypatch):
    driver, cli = _with_cli(monkeypatch, {"no vlan 100": ABSENCE})
    result = await driver.delete_vlan(100)
    assert result.success is True
    assert cli.write_calls == 1  # startup-config ikut dibersihkan


async def test_delete_vlan_syntax_error_still_fails(monkeypatch):
    driver, cli = _with_cli(monkeypatch, {"no vlan 100": SYNTAX_ERROR})
    result = await driver.delete_vlan(100)
    assert result.success is False
    assert cli.write_calls == 0


async def test_delete_onu_absent_target_still_writes(monkeypatch):
    driver, cli = _with_cli(monkeypatch, {"no onu 5": ABSENCE})
    result = await driver.delete(1, 2, 5)
    assert result.success is True
    assert cli.write_calls == 1


async def test_run_onu_commands_removal_absent_continues(monkeypatch):
    driver, cli = _with_cli(monkeypatch, {"no service-port 2": ABSENCE})
    result = await driver.run_onu_commands([
        "interface gpon-onu_1/1/1:1",
        "no service-port 2",
        "service-port 2 vport 2 user-vlan 100 vlan 100",
        "exit",
    ])
    assert result.success is True
    assert "service-port 2 vport 2 user-vlan 100 vlan 100" in cli.sent
    assert cli.write_calls == 1


async def test_run_onu_commands_absence_on_create_still_fails(monkeypatch):
    # Toleransi absen hanya untuk perintah penghapusan: perintah buat
    # yang dijawab "does not exist" (mis. flow belum ada) tetap gagal.
    driver, cli = _with_cli(monkeypatch, {
        "service-port 1 vport 1 user-vlan 100 vlan 100": ABSENCE})
    result = await driver.run_onu_commands([
        "interface gpon-onu_1/1/1:1",
        "service-port 1 vport 1 user-vlan 100 vlan 100",
        "exit",
    ])
    assert result.success is False
    assert cli.write_calls == 0


# --- 2: metadata SNMP, deskripsi absen bukan kosong --------------------------

async def test_fetch_onu_metadata_absent_description_is_none(monkeypatch):
    driver = _driver()
    ifx = encode_pon_ifindex(1, 1)

    async def fake_bulkwalk(base_oid):
        if base_oid == OID_ONU_NAME:
            return [(f"{OID_ONU_NAME}.{ifx}.1", "Ada Deskripsi"),
                    (f"{OID_ONU_NAME}.{ifx}.2", "Tanpa Baris Deskripsi"),
                    (f"{OID_ONU_NAME}.{ifx}.3", "Deskripsi Kosong")]
        if base_oid == OID_ONU_DESCRIPTION:
            return [(f"{OID_ONU_DESCRIPTION}.{ifx}.1", "zone_WNG odb_WNG-01B0102"),
                    (f"{OID_ONU_DESCRIPTION}.{ifx}.3", "")]
        if base_oid == OID_ONU_SERIAL:
            return [(f"{OID_ONU_SERIAL}.{ifx}.{i}", b"FHTT\x00\x00\x00\x01")
                    for i in (1, 2, 3)]
        if base_oid == OID_ONU_TYPE:
            return [(f"{OID_ONU_TYPE}.{ifx}.{i}", "HG8145V5") for i in (1, 2, 3)]
        return []

    monkeypatch.setattr(driver._snmp, "bulkwalk", fake_bulkwalk)
    samples = await driver.fetch_onu_metadata()
    by_id = {s.onu_id: s for s in samples}
    assert by_id[1].description == "zone_WNG odb_WNG-01B0102"
    assert by_id[2].description is None  # baris absen = tidak terbaca
    assert by_id[3].description == ""    # baris ada, nilai kosong


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


async def _fixture(tag: str):
    async with SessionLocal() as db:
        user = User(username=f"r5{tag}", full_name="r5", password_hash="x",
                    role="admin")
        db.add(user)
        await db.flush()
        olt = Olt(name=f"r5{tag}", host="192.0.2.52", vendor="zte", model="C320",
                  cli_username="x", cli_password_enc=b"x", snmp_community_enc=b"x",
                  owner_id=user.id, pon_port_count=8,
                  cli_port=25000 + int(tag, 16) % 9000)
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        db.add(pon)
        await db.flush()
        onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                  serial_number=f"R5{tag}0001", status="online",
                  config_state="success", name="Nama Lama",
                  description="zone_WNG odb_WNG-01B0102 Jl. Uji 1",
                  device_name="Nama Lama",
                  device_description="zone_WNG odb_WNG-01B0102 Jl. Uji 1")
        db.add(onu)
        await db.flush()
        onu_id = onu.id
        await db.commit()
        return olt.id, user.id, onu_id


async def _cleanup(olt_id: int, user_id: int) -> None:
    async with SessionLocal() as db:
        from app.models.activity_log import ActivityLog
        await db.execute(delete(ActivityLog).where(ActivityLog.olt_id == olt_id))
        await db.execute(delete(Job).where(Job.olt_id == olt_id))
        await db.execute(delete(Onu).where(Onu.olt_id == olt_id))
        await db.execute(delete(SpeedProfile).where(SpeedProfile.olt_id == olt_id))
        await db.execute(delete(PonPort).where(PonPort.olt_id == olt_id))
        await db.execute(delete(Olt).where(Olt.id == olt_id))
        await db.execute(delete(User).where(User.id == user_id))
        await db.commit()


class _MetadataDriver:
    def __init__(self, samples):
        self.samples = samples

    async def fetch_onu_metadata(self):
        return self.samples

    async def fetch_provisioning(self):
        # Jalur turunan deskripsi (onboarding_sync) ikut membaca
        # provisioning: katalog kosong = penjaga walk gagal, cermin
        # dilewati, jadi tes ini hanya menilai adopsi deskripsi.
        from app.drivers.types import OltProvisioning
        return OltProvisioning(profiles=[], onus=[])


async def test_metadata_unread_description_preserves_db_description():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    olt_id, user_id, onu_id = await _fixture(tag)
    try:
        serial = f"R5{tag}0001"
        samples = [OnuMetadataSample(
            slot=1, port=1, onu_id=1, name="Nama Baru", description=None,
            onu_type=None, serial_number=serial)]
        async with SessionLocal() as db:
            olt = await db.get(Olt, olt_id)
            out = await sync_service.sync_onu_metadata_snmp(
                db, olt, _MetadataDriver(samples))
            await db.commit()
        assert out["descriptions_unread_skipped"] == 1
        assert out["descriptions_adopted"] == 0
        async with SessionLocal() as db:
            onu = await db.get(Onu, onu_id)
        assert onu.name == "Nama Baru"  # nama tetap diadopsi
        assert onu.description == "zone_WNG odb_WNG-01B0102 Jl. Uji 1"
        assert onu.device_description == "zone_WNG odb_WNG-01B0102 Jl. Uji 1"
    finally:
        await _cleanup(olt_id, user_id)


async def test_metadata_empty_description_still_adopted():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    olt_id, user_id, onu_id = await _fixture(tag)
    try:
        serial = f"R5{tag}0001"
        samples = [OnuMetadataSample(
            slot=1, port=1, onu_id=1, name="Nama Lama", description="",
            onu_type=None, serial_number=serial)]
        async with SessionLocal() as db:
            olt = await db.get(Olt, olt_id)
            out = await sync_service.sync_onu_metadata_snmp(
                db, olt, _MetadataDriver(samples))
            await db.commit()
        # Deskripsi kosong yang BENAR-BENAR terbaca tetap diadopsi
        # (device sumber kebenaran), berbeda dari baris absen.
        assert out["descriptions_adopted"] == 1
        async with SessionLocal() as db:
            onu = await db.get(Onu, onu_id)
        assert onu.description is None
    finally:
        await _cleanup(olt_id, user_id)


# --- 3: push speed profile, verifikasi "already exist" ------------------------

class _ProfileDriver:
    def __init__(self, device_profiles):
        self.device_profiles = device_profiles

    async def create_traffic_profile(self, name, direction, kbps):
        return DriverResult(
            success=False, raw_command=f"profile tcont {name}_UP",
            raw_output="%Error: profile already exist",
            message="OLT rejected command")

    async def list_traffic_profiles(self):
        return self.device_profiles

    async def save_config(self):
        # Putaran 266 D5: jalur verified_existing wajib write
        # sebelum mengaku ter-push.
        return DriverResult(success=True, raw_command="write",
                            raw_output="ok")


class _FakeJob:
    id = 1
    created_by = None
    olt_id = 8

    def __init__(self, payload):
        self.payload = payload


class _FakeDb:
    def __init__(self, obj):
        self.obj = obj
        self.commits = 0

    async def get(self, _model, _pk, **_kw):
        return self.obj

    async def execute(self, _stmt):
        obj = self.obj
        return SimpleNamespace(first=lambda: obj)

    async def commit(self):
        self.commits += 1


async def _noop_log(*_a, **_kw):
    return None


@pytest.fixture(autouse=True)
def _allow_writes(monkeypatch):
    monkeypatch.setattr("app.services.onu_service.settings.allow_write_commands", True)


async def test_push_profile_already_exist_verified_succeeds(monkeypatch):
    profile = SpeedProfile(id=5, name="PAKET20", direction="upload",
                           speed_kbps=20000, olt_id=8, is_active=True)
    driver = _ProfileDriver([TrafficProfile("PAKET20_UP", "upload", 20000)])
    monkeypatch.setattr(speed_profile_service, "log_activity", _noop_log)
    out = await speed_profile_service.push_to_olt(
        _FakeDb(profile), _FakeJob({"speed_profile_id": 5}), driver)
    assert out["verified_existing"] is True
    assert profile.device_profile_id == "PAKET20_UP"


async def test_push_profile_already_exist_wrong_kbps_fails(monkeypatch):
    profile = SpeedProfile(id=5, name="PAKET20", direction="upload",
                           speed_kbps=20000, olt_id=8, is_active=True)
    driver = _ProfileDriver([TrafficProfile("PAKET20_UP", "upload", 5000)])
    monkeypatch.setattr(speed_profile_service, "log_activity", _noop_log)
    with pytest.raises(CommandRejectedError):
        await speed_profile_service.push_to_olt(
            _FakeDb(profile), _FakeJob({"speed_profile_id": 5}), driver)
    assert profile.device_profile_id is None


async def test_push_profile_already_exist_unverifiable_fails(monkeypatch):
    profile = SpeedProfile(id=5, name="PAKET20", direction="upload",
                           speed_kbps=20000, olt_id=8, is_active=True)

    class _BrokenList(_ProfileDriver):
        async def list_traffic_profiles(self):
            raise RuntimeError("SNMP/CLI putus")

    monkeypatch.setattr(speed_profile_service, "log_activity", _noop_log)
    with pytest.raises(CommandRejectedError):
        await speed_profile_service.push_to_olt(
            _FakeDb(profile), _FakeJob({"speed_profile_id": 5}),
            _BrokenList([]))
    assert profile.device_profile_id is None


# --- 4: mark_failed terminal --------------------------------------------------

async def test_mark_failed_terminal_clears_lock_and_persists_attempts():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    olt_id, user_id, _onu_id = await _fixture(tag)
    try:
        from datetime import UTC, datetime
        now = datetime.now(UTC)
        async with SessionLocal() as db:
            # Baris running berkunci seperti hasil claim_next (pola tes
            # fencing putaran 4: klaim global tidak dipakai supaya tes
            # tidak balapan dengan job pending tes lain).
            job = Job(job_type="reboot_onu", olt_id=olt_id, status="running",
                      run_after=now, started_at=now, locked_at=now,
                      locked_by="tes-r5", attempts=1, max_attempts=3)
            db.add(job)
            await db.commit()
            job_id = job.id
        async with SessionLocal() as db:
            claimed = await db.get(Job, job_id)
            token = claimed.started_at
            # _fail memaksa attempts=max di memori untuk kegagalan permanen.
            claimed.attempts = claimed.max_attempts
            ok = await job_repo.mark_failed(
                db, claimed, "ditolak permanen", "CommandRejectedError",
                started_at=token)
            assert ok is True
        async with SessionLocal() as db:
            row = await db.get(Job, job_id)
        assert row.status == "failed"
        assert row.locked_at is None and row.locked_by is None
        assert row.attempts == 3
    finally:
        await _cleanup(olt_id, user_id)


# --- 5: parser digit Unicode ---------------------------------------------------

def test_parsers_reject_unicode_digit_without_raising():
    base = "1.3.6.1.4.1.3902.1012.3.28.1.1.4"
    # "²".isdigit() True tetapi int("²") ValueError: suffix aneh harus
    # menjawab None, bukan menjatuhkan job.
    assert _oid_suffix_ints(f"{base}.268501248.²", base, 2) is None
    assert _parse_onu_ids("onu ² type HG8145V5 sn FHTT00000001\n"
                          "onu 7 type HG8145V5 sn FHTT00000002") == [7]
    assert _duration_seconds("²:00:00") is None
    assert _duration_seconds("04:31:22") == 4 * 3600 + 31 * 60 + 22
    assert _kbps_after(["maximum", "²"], "maximum") is None
    assert _kbps_after(["maximum", "20000"], "maximum") == 20000
