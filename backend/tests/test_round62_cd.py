"""Putaran 62 (rotasi backend C job/worker + D integrasi perangkat).

Fokus audit kode baru 6c60813 (metrik ringan/penuh, adopsi massal),
8546b29 (inventaris CLI paralel, driver per model), 1299d2f
(pra-baca sejajar inventaris), ca4bdbd (penanda akhir job):

- Pra-baca metrik: kegagalan non-DriverError menjadi kegagalan
  fasenya (bukan menggagalkan siklus), dan task pra-baca tidak
  hidup sesudah job gagal di tengah jalan (drain di finally).
- Cap last_full_inventory_at hanya maju bila snapshot ter-resolve
  utuh; snapshot sebagian tidak menunda rekonsiliasi sejam.
- Handler mode penuh/ringan tahan cap naive dan cap masa depan.
- Sampel optik pra-baca yang sudah kalah segar dari bacaan job
  optik mandiri dilewati, histori dicap waktu baca.
- Sesi baseinfo yang ditolak perangkat menurunkan snapshot menjadi
  tidak ter-resolve, bukan menggagalkan inventaris; sesi beracun
  ditutup sebelum sesi pengganti dibuka.
- ONU baru ber-serial terverifikasi diadopsi sinkron metadata SNMP
  semenit (premisi mode ringan), tanpa menduplikasi serial/posisi.

Tes DB nyata skip bila Postgres mati (pola test_round59_cd).
"""

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, select, text

from app.core.db import SessionLocal, engine
from app.core.exceptions import DriverError
from app.drivers.types import (
    OltHealth,
    OltInventory,
    OltProvisioning,
    OnuMetadataSample,
    OpticalSample,
    PonPortInfo,
)
from app.drivers.zte_c320 import ZteC320Driver
from app.models.olt import Olt, PonPort
from app.models.onu import Onu, OnuSignalHistory
from app.models.user import User
from app.services import sync_service
from app.worker import handlers


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


# --- C: keputusan mode handler tahan cap aneh -------------------------------

async def _handler_full(monkeypatch, *, last_full):
    captured = {}

    async def fake_metrics(db, olt, driver, *, full=True):
        captured["full"] = full
        return {}

    monkeypatch.setattr(sync_service, "sync_olt_metrics", fake_metrics)
    job = SimpleNamespace(payload={})
    olt = SimpleNamespace(last_full_inventory_at=last_full)
    await handlers.sync_olt_metrics(None, job, olt, None)
    return captured["full"]


@pytest.mark.asyncio
async def test_handler_cap_naive_tidak_meledak(monkeypatch):
    naive_old = (datetime.now(UTC) - timedelta(hours=2)).replace(tzinfo=None)
    assert await _handler_full(monkeypatch, last_full=naive_old) is True
    naive_recent = (datetime.now(UTC) - timedelta(minutes=5)).replace(
        tzinfo=None)
    assert await _handler_full(monkeypatch, last_full=naive_recent) is False


@pytest.mark.asyncio
async def test_handler_cap_masa_depan_penuh(monkeypatch):
    future = datetime.now(UTC) + timedelta(hours=3)
    assert await _handler_full(monkeypatch, last_full=future) is True


# --- C: pra-baca metrik -----------------------------------------------------

class _MetricsDb:
    async def commit(self):
        pass

    async def rollback(self):
        pass

    async def refresh(self, _obj):
        pass


def _olt():
    return SimpleNamespace(
        id=62, host="192.0.2.62", cli_port=22, snmp_port=161,
        cpu_pct=None, ram_pct=None, temperature_c=None, uptime_seconds=None,
        software_version=None, sys_name=None, sys_location=None,
        cards=None, uplink_ports=None, health_cli_at=None,
        health_snmp_at=None, last_full_inventory_at=None)


def _patch_phases(monkeypatch, *, adopt=None, apply_exc=None):
    async def fake_optical(db, olt, driver, **_kw):
        return {"olt_marked_ok": True}

    async def fake_metadata(db, olt, driver, **_kw):
        return {}

    async def fake_lock(db, _olt_id):
        return None

    async def fake_upsert(db, _olt_id, _ports, _now):
        return None

    async def fake_refresh(db, olt, driver):
        return 0

    async def fake_pre_fetch(db, olt):
        return {}

    async def fake_apply(db, olt, inv, pre, now):
        if apply_exc is not None:
            raise apply_exc
        return await adopt(db, olt, None, now)

    monkeypatch.setattr(sync_service, "_adoption_pre_fetch", fake_pre_fetch)
    monkeypatch.setattr(sync_service, "_apply_adoption", fake_apply)
    monkeypatch.setattr(sync_service, "sync_onu_optical", fake_optical)
    monkeypatch.setattr(sync_service.onboarding_sync, "sync_onu_metadata",
                        fake_metadata)
    monkeypatch.setattr(sync_service.olt_repo, "lock_olt_for_write_phase",
                        fake_lock)
    monkeypatch.setattr(sync_service, "_upsert_pon_ports", fake_upsert)
    monkeypatch.setattr(sync_service, "_refresh_pon_oper_states", fake_refresh)
    monkeypatch.setattr(sync_service, "_mark_olt_ok", lambda olt, now: None)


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


@pytest.mark.asyncio
async def test_pra_baca_non_driver_error_jadi_kegagalan_fase(monkeypatch):
    class _Driver(_BaseDriver):
        async def fetch_optical(self, slot, port):
            raise ValueError("parser optik meledak")

    async def adopt_ok(db, olt, driver, now):
        return {"onus_added": 0, "state_unresolved": 0,
                "description_changed_onu_ids": []}

    _patch_phases(monkeypatch, adopt=adopt_ok)
    out = await sync_service.sync_olt_metrics(
        _MetricsDb(), _olt(), _Driver(), full=True)
    assert out["optical_failed"] is True
    assert "ValueError" in out["optical_error"]
    # Fase lain tetap jalan: kesehatan terbaca, job tidak gagal total.
    assert out["olt_marked_ok"] is True


@pytest.mark.asyncio
async def test_pra_baca_didrain_saat_adopsi_meledak(monkeypatch):
    cancelled = asyncio.Event()

    class _Driver(_BaseDriver):
        async def fetch_health(self):
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled.set()
                raise

    async def apply_yield_lalu_meledak(db, olt, driver, now):
        # Yield dulu supaya task pra-baca benar-benar mulai (di
        # produksi fetch inventaris selalu yield pada I/O nyata);
        # tanpa itu task dibatalkan sebelum langkah pertama dan
        # badan fetch_health tidak pernah berjalan.
        await asyncio.sleep(0)
        raise RuntimeError("DB meledak")

    _patch_phases(monkeypatch, adopt=apply_yield_lalu_meledak)
    with pytest.raises(RuntimeError):
        await sync_service.sync_olt_metrics(
            _MetricsDb(), _olt(), _Driver(), full=True)
    # Task pra-baca kesehatan yang menggantung dibatalkan drain,
    # bukan dibiarkan hidup memegang bacaan perangkat.
    assert cancelled.is_set()


@pytest.mark.asyncio
async def test_cap_penuh_hanya_bila_snapshot_ter_resolve(monkeypatch):
    sentinel = datetime(2026, 12, 5, 8, 0, tzinfo=UTC)

    async def adopt_partial(db, olt, driver, now):
        return {"onus_added": 1, "state_unresolved": 2,
                "snapshot_complete": False,
                "description_changed_onu_ids": []}

    _patch_phases(monkeypatch, adopt=adopt_partial)
    olt = _olt()
    olt.last_full_inventory_at = sentinel
    out = await sync_service.sync_olt_metrics(
        _MetricsDb(), olt, _BaseDriver(), full=True)
    assert out["state_unresolved"] == 2
    assert olt.last_full_inventory_at == sentinel

    async def adopt_complete(db, olt, driver, now):
        return {"onus_added": 1, "state_unresolved": 0,
                "snapshot_complete": True,
                "description_changed_onu_ids": []}

    _patch_phases(monkeypatch, adopt=adopt_complete)
    olt = _olt()
    olt.last_full_inventory_at = sentinel
    await sync_service.sync_olt_metrics(
        _MetricsDb(), olt, _BaseDriver(), full=True)
    assert olt.last_full_inventory_at > sentinel


# --- D: sesi baseinfo ditolak / beracun -------------------------------------

_STATE = (
    "OnuIndex            Admin State   OMCC State   Phase State\n"
    "1/2/1:1    enable        enable       working\n"
    "1/2/1:2    enable        enable       working\n"
)
_BASEINFO = (
    "OnuIndex            Type        Mode    AuthInfo                State\n"
    "gpon-onu_1/2/1:1    ZTEG-F609   sn      SN:ZTEGAAA00001         ready\n"
    "gpon-onu_1/2/1:2    ZTEG-F609   sn      SN:ZTEGAAA00002         ready\n"
)
_CONFIG = (
    "interface gpon-onu_1/2/1:1\n  name Pelanggan_Satu\n!\n"
    "interface gpon-onu_1/2/1:2\n  name Pelanggan_Dua\n!\nend\n"
)


class _Cli:
    def __init__(self, events, *, baseinfo_fail_first=False):
        self.events = events
        self.baseinfo_fail_first = baseinfo_fail_first

    async def show(self, command, read_timeout=60):
        if command == "show running-config":
            return _CONFIG
        if command == "show gpon onu state":
            return _STATE
        if command == "show vlan summary":
            return "VLAN 1\nVLAN 100\n"
        if command.startswith("show gpon onu baseinfo"):
            if self.baseinfo_fail_first:
                self.baseinfo_fail_first = False
                raise DriverError("timeout baseinfo")
            return _BASEINFO
        return ""


class _Ctx:
    def __init__(self, cli, events, *, fail_open=False):
        self._cli = cli
        self.events = events
        self.fail_open = fail_open

    async def __aenter__(self):
        if self.fail_open:
            self.events.append("open_ditolak")
            raise DriverError("sesi CLI ditolak perangkat")
        self.events.append("open")
        return self._cli

    async def __aexit__(self, *_exc):
        self.events.append("close")
        return None


def _driver_with_sessions(monkeypatch, make_ctx):
    drv = ZteC320Driver("192.0.2.62", "u", "p", "telnet", 23, "c", 161)
    monkeypatch.setattr(drv, "_open_cli", make_ctx)

    async def fake_pons():
        return [PonPortInfo(slot=2, port=1, ifindex=1)]

    monkeypatch.setattr(drv, "list_pon_ports", fake_pons)
    return drv


@pytest.mark.asyncio
async def test_sesi_baseinfo_ditolak_snapshot_tidak_ter_resolve(monkeypatch):
    events = []
    calls = {"n": 0}

    def make_ctx():
        calls["n"] += 1
        # Dua sesi pertama (config + state) lolos; sesi baseinfo
        # ditolak batas sesi perangkat.
        return _Ctx(_Cli(events), events, fail_open=calls["n"] >= 3)

    drv = _driver_with_sessions(monkeypatch, make_ctx)
    inv = await asyncio.wait_for(drv.fetch_inventory(), 10)
    assert inv.state_total == 2
    assert inv.state_unresolved == 2
    assert inv.onus == []


@pytest.mark.asyncio
async def test_sesi_baseinfo_beracun_ditutup_sebelum_pengganti(monkeypatch):
    events = []
    calls = {"n": 0}

    def make_ctx():
        calls["n"] += 1
        cli = _Cli(events, baseinfo_fail_first=calls["n"] == 3)
        return _Ctx(cli, events)

    drv = _driver_with_sessions(monkeypatch, make_ctx)
    inv = await asyncio.wait_for(drv.fetch_inventory(), 10)
    assert {o.serial_number for o in inv.onus} == {
        "ZTEGAAA00001", "ZTEGAAA00002"}
    # Sesi baseinfo pertama ditutup sebelum sesi pengganti dibuka:
    # urutan open/close tidak menyisakan dua sesi baseinfo bersamaan
    # dari pekerja yang sama.
    baseinfo_events = events[2:]
    assert baseinfo_events.index("close") < len(baseinfo_events) - 1


# --- DB nyata: optik basi + adopsi metadata ---------------------------------

async def _seed_olt(tag: str):
    async with SessionLocal() as db:
        owner = User(username=f"r62_{tag}", full_name=tag,
                     password_hash="x", role="admin")
        db.add(owner)
        await db.flush()
        olt = Olt(name=f"r62_{tag}", host="192.0.2.62", vendor="zte",
                  model="C320", cli_username="x", cli_password_enc=b"x",
                  snmp_community_enc=b"x", owner_id=owner.id,
                  pon_port_count=16, is_active=True,
                  cli_port=43000 + int(tag, 16) % 9000)
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        db.add(pon)
        await db.commit()
        return owner, olt, pon


async def _cleanup(tag: str):
    async with SessionLocal() as db:
        olt_ids = [r[0] for r in await db.execute(
            text("SELECT id FROM olts WHERE name = :n"), {"n": f"r62_{tag}"})]
        for olt_id in olt_ids:
            onu_ids = [r[0] for r in await db.execute(
                text("SELECT id FROM onus WHERE olt_id = :i"), {"i": olt_id})]
            if onu_ids:
                await db.execute(delete(OnuSignalHistory).where(
                    OnuSignalHistory.onu_id.in_(onu_ids)))
                await db.execute(delete(Onu).where(Onu.id.in_(onu_ids)))
            await db.execute(delete(PonPort).where(PonPort.olt_id == olt_id))
            await db.execute(delete(Olt).where(Olt.id == olt_id))
        await db.execute(delete(User).where(User.username == f"r62_{tag}"))
        await db.commit()


@pytest.mark.asyncio
async def test_optik_pra_baca_basi_dilewati():
    if not await _db_up():
        pytest.skip("Postgres tidak terjangkau")
    tag = uuid.uuid4().hex[:8]
    try:
        _owner, olt, pon = await _seed_olt(tag)
        now = datetime.now(UTC)
        async with SessionLocal() as db:
            onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                      serial_number=f"ZTEG{tag.upper()}", status="online",
                      config_state="success", rx_power_dbm=-20.0,
                      last_sync_at=now)
            db.add(onu)
            await db.flush()
            db.add(OnuSignalHistory(
                onu_id=onu.id, status="online", sampled_at=now,
                rx_power_dbm=-20.0, source="optical"))
            await db.commit()
            onu_id = onu.id

        class _Driver:
            async def fetch_optical(self, slot, port):
                raise AssertionError("samples pra-baca harus dipakai")

        stale_at = now - timedelta(minutes=5)
        async with SessionLocal() as db:
            olt_row = await db.get(Olt, olt.id)
            out = await sync_service.sync_onu_optical(
                db, olt_row, _Driver(),
                samples=[OpticalSample(slot=1, port=1, onu_id=1,
                                       rx_power_dbm=-30.0)],
                sampled_at=stale_at)
            await db.commit()
        assert out["skipped_stale"] == 1
        assert out["updated"] == 0
        async with SessionLocal() as db:
            onu = await db.get(Onu, onu_id)
            assert float(onu.rx_power_dbm) == -20.0
            rows = (await db.execute(select(OnuSignalHistory).where(
                OnuSignalHistory.onu_id == onu_id))).scalars().all()
            assert len(rows) == 1
    finally:
        await _cleanup(tag)


@pytest.mark.asyncio
async def test_metadata_snmp_mengadopsi_onu_baru():
    if not await _db_up():
        pytest.skip("Postgres tidak terjangkau")
    tag = uuid.uuid4().hex[:8]
    serial = f"ZTEG{tag.upper()}"
    try:
        _owner, olt, _pon = await _seed_olt(tag)

        class _Driver:
            async def fetch_onu_metadata(self):
                return [OnuMetadataSample(
                    slot=1, port=1, onu_id=7, serial_number=serial,
                    name="Pelanggan_Baru", description="Pelanggan Baru",
                    onu_type="ZTEG-F609")]

            async def fetch_provisioning(self):
                return OltProvisioning(profiles=[], onus={})

        async with SessionLocal() as db:
            olt_row = await db.get(Olt, olt.id)
            out = await sync_service.sync_onu_metadata_snmp(
                db, olt_row, _Driver())
            await db.commit()
        assert out["inserted"] == 1
        assert out["unmatched"] == 1
        async with SessionLocal() as db:
            row = (await db.execute(select(Onu).where(
                Onu.olt_id == olt.id,
                Onu.serial_number == serial))).scalar_one()
            assert row.status == "unknown"
            assert row.config_state == "success"
            assert row.onu_index == 7
            assert row.name == "Pelanggan_Baru"

        # Siklus berikutnya mencocokkan baris yang sama, tanpa duplikat.
        async with SessionLocal() as db:
            olt_row = await db.get(Olt, olt.id)
            out = await sync_service.sync_onu_metadata_snmp(
                db, olt_row, _Driver())
            await db.commit()
        assert out["inserted"] == 0
        assert out["matched"] == 1
    finally:
        await _cleanup(tag)


@pytest.mark.asyncio
async def test_metadata_snmp_serial_beda_tidak_mengadopsi():
    if not await _db_up():
        pytest.skip("Postgres tidak terjangkau")
    tag = uuid.uuid4().hex[:8]
    try:
        _owner, olt, pon = await _seed_olt(tag)
        async with SessionLocal() as db:
            db.add(Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=3,
                       serial_number=f"ZTEG{tag.upper()}A", status="online",
                       config_state="success"))
            await db.commit()

        class _Driver:
            async def fetch_onu_metadata(self):
                return [OnuMetadataSample(
                    slot=1, port=1, onu_id=3,
                    serial_number=f"ZTEG{tag.upper()}B",
                    name="ONU_Lain", description="", onu_type="ZTEG-F609")]

            async def fetch_provisioning(self):
                return OltProvisioning(profiles=[], onus={})

        async with SessionLocal() as db:
            olt_row = await db.get(Olt, olt.id)
            out = await sync_service.sync_onu_metadata_snmp(
                db, olt_row, _Driver())
            await db.commit()
        assert out["inserted"] == 0
        assert out["serial_mismatch_skipped"] == 1
        async with SessionLocal() as db:
            rows = (await db.execute(select(Onu).where(
                Onu.olt_id == olt.id))).scalars().all()
            assert len(rows) == 1
            assert rows[0].name is None
    finally:
        await _cleanup(tag)
