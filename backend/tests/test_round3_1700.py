"""Putaran ketiga area A (API) + B (lapisan data), jalan 2026-12-03 17:00 WIB.

Mengunci perbaikan jalan ini:
- enqueue job di savepoint: konflik job kedua tidak menghapus job
  pemanggil sebelumnya yang sudah ter-flush (reboot massal kehilangan
  job diam-diam), dan IntegrityError bukan-unik tidak disamarkan 409.
- handler IntegrityError global: 23505/23503 menjadi 409, SQLSTATE
  lain menjadi 500 tercatat.
- token CLI pada serial replace, nama profil kecepatan, dan nama tipe
  ONU ditolak di skema dan di builder driver sebelum CLI dibuka.
- string perangkat kepanjangan dipotong sebelum simpan (metadata SNMP
  dan inventaris), bukan menggagalkan job sinkron satu OLT.
- Graph Data jalur serial memilih baris aktif sesudah serial dipakai
  ulang; jalur hapus histori tetap bisa menjangkau baris terhapus.
- satu definisi Rx sah -40..0 untuk bucket dan agregat.
- /api/system/status melaporkan jobs_stalled terpisah dari antrean
  normal job berkala.
- identitas splitter: kode sama label berbeda menjadi dua master.

DB-gated mengikuti pola test_master_data (skip bila Postgres tidak
terjangkau); sisanya sesi palsu tanpa perangkat.
"""

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.core.exceptions import ConflictError
from app.core.signal import bucket_filter, rx_bucket, valid_rx_dbm
from app.drivers.types import ModifyRequest
from app.drivers.zte_c320 import ZteC320Driver
from app.main import integrity_error_handler, system_status
from app.models.onu import Onu
from app.models.user import User
from app.schemas.master_data import OnuTypeCreate
from app.schemas.onu import ReplaceOnuBody
from app.schemas.speed_profile import SpeedProfileCreate
from app.services import graph_data_service, job_service, sync_service


class _PgError(Exception):
    def __init__(self, sqlstate, constraint=None):
        super().__init__(sqlstate)
        self.sqlstate = sqlstate
        self.constraint_name = constraint


def _integrity(sqlstate, constraint=None) -> IntegrityError:
    return IntegrityError("INSERT", {}, _PgError(sqlstate, constraint))


# --- enqueue savepoint -------------------------------------------------------

class _Savepoint:
    def __init__(self, session):
        self._session = session
        self._mark = 0

    async def __aenter__(self):
        self._mark = len(self._session.pending)
        return self

    async def __aexit__(self, exc_type, exc, tb):
        if exc_type is not None:
            del self._session.pending[self._mark:]
        return False


class _JobSession:
    """Sesi palsu: flush pertama berhasil (id terisi), flush berikutnya
    melempar IntegrityError sesuai sqlstate yang disetel."""

    def __init__(self, fail_sqlstate=None, fail_from=2):
        self.pending: list = []
        self.flushed: list = []
        self.rollbacks = 0
        self._flushes = 0
        self._fail_sqlstate = fail_sqlstate
        self._fail_from = fail_from

    def add(self, obj):
        self.pending.append(obj)

    def begin_nested(self):
        return _Savepoint(self)

    async def flush(self):
        self._flushes += 1
        if self._fail_sqlstate and self._flushes >= self._fail_from:
            raise _integrity(self._fail_sqlstate)
        for obj in self.pending:
            if obj not in self.flushed:
                obj.id = 100 + len(self.flushed)
                self.flushed.append(obj)

    async def rollback(self):
        self.rollbacks += 1
        self.pending.clear()

    async def scalar(self, stmt, *args, **kwargs):
        # Job aktif yang menabrak INSERT (konflik enqueue membawanya
        # sebagai active_job_id).
        return 4242

    def __contains__(self, obj):
        return obj in self.pending

    def expunge(self, obj):
        self.pending.remove(obj)


async def test_enqueue_conflict_keeps_previously_flushed_job():
    db = _JobSession(fail_sqlstate="23505", fail_from=2)
    first = await job_service.enqueue(db, "reboot_onu", olt_id=31, created_by=1)
    assert first.id == 100
    with pytest.raises(ConflictError):
        await job_service.enqueue(db, "reboot_onu", olt_id=31, created_by=1)
    # Job pertama tetap hidup: rollback penuh tidak pernah dipanggil dan
    # hanya job yang konflik yang dibuang savepoint.
    assert db.rollbacks == 0
    assert [j.id for j in db.flushed] == [100]
    assert [j.id for j in db.pending] == [100]


async def test_enqueue_fk_violation_is_not_masked_as_conflict():
    db = _JobSession(fail_sqlstate="23503", fail_from=1)
    with pytest.raises(IntegrityError):
        await job_service.enqueue(db, "reboot_onu", olt_id=31, created_by=1)


# --- handler IntegrityError global -------------------------------------------

def _request():
    req = MagicMock()
    req.method = "POST"
    req.url.path = "/api/zones"
    return req


async def test_integrity_handler_maps_sqlstates():
    r = await integrity_error_handler(_request(), _integrity("23505", "uq_x"))
    assert r.status_code == 409
    r = await integrity_error_handler(_request(), _integrity("23503", "fk_x"))
    assert r.status_code == 409
    # NOT NULL = skema tertinggal/bug server, bukan konflik klien.
    r = await integrity_error_handler(_request(), _integrity("23502"))
    assert r.status_code == 500


# --- token CLI di skema --------------------------------------------------------

def test_replace_serial_must_be_cli_token():
    ok = ReplaceOnuBody(serial_number="ZTEG12345678", onu_type="F609")
    assert ok.serial_number == "ZTEG12345678"
    for bad in ("ZTEG 1234", "ZTEG1234\nwrite", "ZTEG;1234", "AB1"):
        with pytest.raises(ValidationError):
            ReplaceOnuBody(serial_number=bad)
    with pytest.raises(ValidationError):
        ReplaceOnuBody(serial_number="ZTEG12345678", onu_type="Tipe Uji")


def test_speed_profile_name_must_be_cli_token():
    SpeedProfileCreate(name="X" * 61, direction="download", speed_kbps=1024)
    for bad in ("Paket 10M", "A;write", "X" * 62, "   "):
        with pytest.raises(ValidationError):
            SpeedProfileCreate(name=bad, direction="download", speed_kbps=1024)


def test_onu_type_name_must_be_cli_token():
    OnuTypeCreate(name="ONU-type-eth-4-pots-2-catv-0")
    with pytest.raises(ValidationError):
        OnuTypeCreate(name="Tipe Uji")


# --- token CLI di builder driver ------------------------------------------------

def _driver() -> ZteC320Driver:
    return ZteC320Driver(
        host="192.0.2.1", cli_username="u", cli_password="x", cli_protocol="ssh",
        cli_port=22, snmp_community="c", snmp_port=161,
    )


async def test_driver_rejects_bad_profile_name_before_cli(monkeypatch):
    driver = _driver()

    def _boom():
        raise AssertionError("CLI tidak boleh dibuka untuk token tidak sah")

    monkeypatch.setattr(driver, "_open_cli", _boom)
    with pytest.raises(Exception) as exc:
        await driver.create_traffic_profile("Paket 10M", "upload", 1024)
    assert "CLI tidak boleh dibuka" not in str(exc.value)
    with pytest.raises(Exception) as exc:
        await driver.modify(ModifyRequest(slot=1, port=1, onu_id=1,
                                          upload_profile="X;write"))
    assert "CLI tidak boleh dibuka" not in str(exc.value)


# --- pemotongan string perangkat (metadata SNMP) --------------------------------

class _MetaDb:
    def __init__(self, existing):
        self.existing = existing
        self.added: list = []

    async def execute(self, stmt):
        text_stmt = str(stmt)
        if "pon_ports" in text_stmt and text_stmt.strip().lower().startswith("select"):
            return iter([(6, 1, 9)])
        if "FROM onus" in text_stmt:
            existing = self.existing

            class _Ro:
                rowcount = 1

                def scalars(self_inner):
                    return iter([existing])

                def __iter__(self_inner):
                    return iter(())

            return _Ro()

        class _R:
            rowcount = 1

            def scalars(self_inner):
                return iter(())

            def __iter__(self_inner):
                return iter(())

        return _R()

    def add(self, obj):
        self.added.append(obj)

    async def scalar(self, stmt):
        return None

    async def flush(self):
        pass

    def begin_nested(self):
        from contextlib import asynccontextmanager

        @asynccontextmanager
        async def _sp():
            yield

        return _sp()


def _meta_onu(**kw):
    base = dict(
        id=7, serial_number="TESTSN00000001", pon_port_id=None, onu_index=None,
        status="unknown", last_sync_at=None, last_seen_at=None, onu_type="ALL-ONT",
        onu_type_id=None, admin_state="enabled", name="Nama Lama",
        description="zone_Lama", customer_name="Nama Lama",
        device_name="Nama Lama", device_description="zone_Lama",
        wan_vlan=None, pppoe_username=None, pppoe_password_enc=None,
        wan_mode=None, onu_mode=None, mgmt_ip_mode=None, ip_address=None,
        wan_ip_address=None, vlan_id=None,
    )
    base.update(kw)
    return SimpleNamespace(**base)


async def test_metadata_snmp_clips_long_device_strings(monkeypatch):
    from app.drivers.types import OnuMetadataSample
    from app.services import onboarding_sync

    existing = _meta_onu()
    long_name = "N" * 150
    long_desc = "zone_" + "D" * 200
    long_type = "T" * 80
    sample = OnuMetadataSample(
        slot=6, port=1, onu_id=40, name=long_name, description=long_desc,
        onu_type=long_type, serial_number="TESTSN00000001")

    async def fake_by_position(_db, _olt_id):
        return {(6, 1, 40): existing}

    derived_calls = []

    async def fake_derived(_db, _olt, _driver, *, create_master=True,
                           description_changed_ids=None,
                           provisioning_exclude_positions=None):
        derived_calls.append(set(provisioning_exclude_positions or set()))
        return {"relinked_zone": 0, "relinked_splitter": 0}

    async def fake_type(_db, _name):
        return SimpleNamespace(id=99)

    monkeypatch.setattr(sync_service, "_onus_by_position", fake_by_position)
    monkeypatch.setattr(onboarding_sync, "sync_onu_metadata", fake_derived)
    monkeypatch.setattr(sync_service.master_data_service,
                        "get_or_create_onu_type", fake_type)

    class _MetaDriver:
        async def fetch_onu_metadata(self):
            return [sample]

    out = await sync_service.sync_onu_metadata_snmp(
        _MetaDb(existing), SimpleNamespace(id=31), _MetaDriver())
    assert out["matched"] == 1
    assert derived_calls == [set()]  # serial cocok: tidak ada posisi dikecualikan
    assert existing.name == long_name[:100]
    assert existing.device_name == long_name[:100]
    assert existing.description == long_desc[:512]
    assert existing.device_description == long_desc[:512]
    assert existing.onu_type == long_type[:50]


# --- definisi Rx sah ------------------------------------------------------------

def test_rx_valid_range_single_definition():
    assert valid_rx_dbm(-40.0) == -40.0
    assert valid_rx_dbm(-0.5) == -0.5
    assert valid_rx_dbm(0.0) is None
    assert valid_rx_dbm(3.0) is None
    assert valid_rx_dbm(-40.1) is None
    assert rx_bucket(0.0) == "los"
    assert rx_bucket(-45.0) == "los"
    assert rx_bucket(-40.0) == "critical"
    assert rx_bucket(-5.0) == "critical"
    assert rx_bucket(-20.0) == "good"
    los_sql = str(bucket_filter(Onu.rx_power_dbm, "los").compile(
        compile_kwargs={"literal_binds": True}))
    assert "IS NULL" in los_sql and ">= 0" in los_sql and "< -40" in los_sql


# --- jobs_stalled ----------------------------------------------------------------

async def test_system_status_reports_stalled_separately():
    hb = SimpleNamespace(updated_at=datetime.now(UTC))
    db = MagicMock()
    db.get = AsyncMock(return_value=hb)
    # Pending + macet kini satu agregat FILTER (putaran 30): execute
    # mengembalikan pasangan (5, 2); scalar tinggal last_sync_at.
    counts_result = MagicMock()
    counts_result.one = MagicMock(return_value=(5, 2))
    db.execute = AsyncMock(return_value=counts_result)
    db.scalar = AsyncMock(return_value=datetime.now(UTC))
    user = User(id=1, username="uji", full_name="Uji", password_hash="x",
                role="superadmin")
    out = await system_status(user=user, db=db)
    assert out["jobs_pending"] == 5
    assert out["jobs_stalled"] == 2
    assert out["worker_alive"] is True


def test_odp_label_separator_variants_are_same_label():
    from app.services.master_data_service import _same_odp_label, split_odp_name

    assert split_odp_name("WNG-01B0102-Barat") == ("WNG-01B0102", "Barat")
    assert split_odp_name("WNG-01B0102_barat") == ("WNG-01B0102", "barat")
    assert _same_odp_label("Barat", "barat")
    assert _same_odp_label("Suka-Maju", "Suka Maju")
    assert not _same_odp_label("Barat", "Timur")


# --- DB-gated: serial Graph Data + identitas splitter -----------------------------

async def _db_up() -> bool:
    from app.core.db import engine

    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


async def test_graph_serial_prefers_active_row_after_reuse():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    from app.core.db import SessionLocal
    from app.models.olt import Olt, PonPort

    tag = uuid.uuid4().hex[:8].upper()
    serial = f"TEST{tag}0001"
    async with SessionLocal() as db:
        sup = User(username=f"g_{tag.lower()}", full_name="s", password_hash="x",
                   role="superadmin")
        db.add(sup)
        await db.flush()
        olt = Olt(name=f"OLT-{tag}", host="192.0.2.99", vendor="zte",
                  model="C320", owner_id=sup.id, pon_port_count=16,
                  cli_username="u", cli_password_enc=b"x",
                  snmp_community_enc=b"x")
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        db.add(pon)
        await db.flush()
        dead = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                   serial_number=serial, status="unknown",
                   deleted_at=datetime.now(UTC))
        db.add(dead)
        await db.flush()
        try:
            # Hanya baris terhapus: seri menolak (ONU aktif tidak ada),
            # jalur hapus histori tetap menjangkau baris terhapus.
            with pytest.raises(Exception):
                await graph_data_service._onu_ids(db, sup, None, serial)
            ids = await graph_data_service._onu_ids(
                db, sup, None, serial, include_deleted=True)
            got = list((await db.execute(ids)).scalars().all())
            assert got == [dead.id]
            # Serial dipakai ulang: baris aktif yang menang, bukan galat
            # "lebih dari satu OLT".
            alive = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=2,
                        serial_number=serial, status="unknown")
            db.add(alive)
            await db.flush()
            ids = await graph_data_service._onu_ids(db, sup, None, serial)
            got = list((await db.execute(ids)).scalars().all())
            assert got == [alive.id]
            await db.rollback()
        finally:
            await db.rollback()


async def test_splitter_same_code_different_label_is_separate_master():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    from app.core.db import SessionLocal
    from app.models.olt import Olt
    from app.models.splitter import Splitter

    tag = uuid.uuid4().hex[:8].upper()
    code = f"WNG-{tag}"
    async with SessionLocal() as db:
        sup = User(username=f"s_{tag.lower()}", full_name="s", password_hash="x",
                   role="superadmin")
        db.add(sup)
        await db.flush()
        olt = Olt(name=f"OLT-{tag}", host="192.0.2.98", vendor="zte",
                  model="C320", owner_id=sup.id, pon_port_count=16,
                  cli_username="u", cli_password_enc=b"x",
                  snmp_community_enc=b"x")
        db.add(olt)
        await db.flush()
        try:
            db.add(Splitter(olt_id=olt.id, code=code, type="odp",
                            name=f"{code}-Barat", ratio="1:8"))
            await db.flush()
            # Label berbeda penuh, kode sama: master terpisah (keputusan
            # pemilik 2026-12-02), bukan IntegrityError.
            db.add(Splitter(olt_id=olt.id, code=code, type="odp",
                            name=f"{code}-Timur", ratio="1:8"))
            await db.flush()
            # Varian gaya label yang sama tetap ditolak unik.
            db.add(Splitter(olt_id=olt.id, code=code, type="odp",
                            name=f"{code}_barat", ratio="1:8"))
            with pytest.raises(IntegrityError):
                await db.flush()
            await db.rollback()
        finally:
            await db.rollback()
