"""Putaran 65 (rotasi backend C job/worker + D integrasi device).

Fokus audit kode baru sejak putaran 62 (pindah posisi metadata
putaran 64, inventaris CLI paralel, driver per model):

- fetch_inventory: kegagalan cabang state on jalur cadangan
  PON is not lagi meninggalkan task running-config yatim, dan
  pembatalan job is not ditelan cabang list_pon_ports/pekerja
  baseinfo.
- Metadata SNMP: pertukaran posisi dua ONU (swap/siklus
  permutasi) diselesaikan siklus semenit yang sama, bukan
  menunggu rekonsiliasi inventaris sejam sambil status/optik
  berbasis posisi menulis data pasangan yang salah.
- Pindah posisi metadata: UPDATE bersyarat posisi asal +
  NOT EXISTS job aktif/penghuni tujuan dan savepoint, jadi
  balapan enqueue operator berakhir ditahan jujur, bukan
  menggagalkan seluruh siklus metadata; serial kandidat
  kanonis ganda ditahan, not memilih baris sembarang.
- Adopsi inventaris: baris yang berpindah ke posisi pemilik
  berjob aktif dibekukan (posisi asal dipulihkan), dan ke
  posisi pemilik yang sudah hilang dari snapshot dieviksi
  dulu sebelum posisi ditulis; sebelumnya flush commit
  menabrak unique (pon_port_id, onu_index) dan seluruh job
  metrik gagal IntegrityError.

Tes DB nyata skip bila Postgres mati (pola test_round62_cd).
"""

import asyncio
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, select, text
from sqlalchemy.exc import IntegrityError

from app.core.db import SessionLocal, engine
from app.core.exceptions import DriverError
from app.drivers.types import OltInventory, OltProvisioning, OnuMetadataSample, OnuSnapshot
from app.drivers.zte_c320 import ZteC320Driver
from app.models.olt import Olt, PonPort
from app.models.onu import Onu, OnuSignalHistory
from app.models.user import User
from app.services import olt_service, sync_service


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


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

    def __iter__(self):
        return iter(self._rows)


class _Olt:
    id = 65
    status = None
    last_sync_at = None
    last_error = None


# --- D: fetch_inventory tidak meninggalkan task yatim -------------------------


class _FakeCli:
    """Sesi CLI palsu: running-config menggantung sampai dilepas,
    state/vlan menjawab teks yang diatur tes."""

    def __init__(self, state_out="%Error 20203: Incomplete command"):
        self.state_out = state_out
        self.config_started = asyncio.Event()
        self.config_cancelled = False
        self.release_config = asyncio.Event()

    async def show(self, command, read_timeout=60, **_kw):
        if command == "show running-config":
            self.config_started.set()
            try:
                await self.release_config.wait()
            except asyncio.CancelledError:
                self.config_cancelled = True
                raise
            return "running-config palsu"
        if command == "show gpon onu state":
            return self.state_out
        if command == "show vlan summary":
            return ""
        return ""


def _inventory_driver(cli, pon_list=()):
    driver = ZteC320Driver("192.0.2.65", "u", "p", "ssh", 22, "c", 161)

    @asynccontextmanager
    async def fake_open_cli():
        yield cli

    async def fake_list_pon_ports():
        return list(pon_list)

    driver._open_cli = fake_open_cli
    driver.list_pon_ports = fake_list_pon_ports
    return driver


@pytest.mark.asyncio
async def test_fetch_inventory_state_gagal_tidak_meninggalkan_config():
    """Jalur cadangan PON (SNMP kosong): state gagal harus
    membatalkan task running-config, not meninggalkannya
    menahan sesi device sampai 300 seconds."""
    cli = _FakeCli()
    driver = _inventory_driver(cli)
    try:
        with pytest.raises(DriverError):
            await driver.fetch_inventory()
        assert cli.config_cancelled is True
    finally:
        cli.release_config.set()
        await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_fetch_inventory_pembatalan_tidak_ditelan_list_pon():
    """CancelledError saat list_pon_ports adalah pembatalan job,
    not kegagalan SNMP: inventaris must be berhenti, bukan
    lanjut mengambil state dan mengembalikan snapshot."""
    cli = _FakeCli(state_out="gpon-onu_1/6/1:1 working")
    driver = _inventory_driver(cli)

    async def cancelled_list():
        await cli.config_started.wait()
        raise asyncio.CancelledError

    driver.list_pon_ports = cancelled_list
    try:
        with pytest.raises(asyncio.CancelledError):
            await driver.fetch_inventory()
        assert cli.config_cancelled is True
    finally:
        cli.release_config.set()
        await asyncio.sleep(0)


# --- C/D: metadata SNMP swap + pindah bersyarat -------------------------------


class _MetaDb:
    """Session at least metadata putaran 65: peta posisi, kandidat
    serial, penghuni tujuan, job aktif; UPDATE dicatat dan bisa
    created gagal lewat update_hook."""

    def __init__(self, *, position_rows=(), candidate_rows=(),
                 occupant_rows=(), active_job_ids=(),
                 pon_rows=((6, 1, 9),)):
        self.position_rows = list(position_rows)
        self.candidate_rows = list(candidate_rows)
        self.occupant_rows = list(occupant_rows)
        self.active_job_ids = list(active_job_ids)
        self.pon_rows = list(pon_rows)
        self.updates: list[dict] = []
        self.update_hook = None

    async def execute(self, stmt):
        text_stmt = str(stmt)
        low = text_stmt.strip().lower()
        if low.startswith("update onus"):
            params = stmt.compile().params
            self.updates.append(params)
            if self.update_hook is not None:
                return self.update_hook(params)
            return _Result()
        if low.startswith("select") and "join" in low:
            return _Result(self.position_rows)
        if "upper(onus.serial_number)" in low:
            return _Result(self.candidate_rows)
        if low.startswith("select") and "from jobs" in low:
            return _Result(self.active_job_ids)
        if low.startswith("select") and "pon_port_id in" in low:
            return _Result(self.occupant_rows)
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


class _MetaOnu(SimpleNamespace):
    def __init__(self, serial, onu_index, **kw):
        super().__init__(
            id=kw.pop("id", 71), serial_number=serial, pon_port_id=9,
            onu_index=onu_index, status="online", config_state="success",
            onu_type=None, onu_type_id=None, name=None, customer_name=None,
            description=None, device_name=None, device_description=None,
            deleted_at=None, **kw)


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
async def test_metadata_swap_dua_onu_diselesaikan(monkeypatch):
    """Serial A di posisi lama B dan sebaliknya: kedua baris
    diputar siklus ini (index dilepas dulu, baru posisi final),
    not dibiarkan mismatch sampai inventaris sejam."""
    _patch_meta(monkeypatch)
    serial_a, serial_b = "TESTSN0000000A", "TESTSN0000000B"
    db = _MetaDb(
        position_rows=[(6, 1, _MetaOnu(serial_a, 1, id=7)),
                       (6, 1, _MetaOnu(serial_b, 2, id=8))],
        candidate_rows=[(7, serial_a, 9, 1), (8, serial_b, 9, 2)],
        occupant_rows=[(7, serial_a, 9, 1), (8, serial_b, 9, 2)])
    out = await sync_service.sync_onu_metadata_snmp(
        db, _Olt(), _meta_driver([_sample(serial_b, 1),
                                  _sample(serial_a, 2)]))
    assert out["swapped"] == 2
    assert out["moved"] == 2
    assert out["serial_mismatch_skipped"] == 0
    assert out["inserted"] == 0
    releases = [u for u in db.updates if u.get("onu_index") is None]
    finals = [u for u in db.updates if u.get("onu_index") is not None]
    assert len(releases) == 2
    assert sorted(u["onu_index"] for u in finals) == [1, 2]
    # Pelepasan wajib mendahului penulisan final (unique posisi).
    assert db.updates.index(finals[0]) > db.updates.index(releases[-1])


@pytest.mark.asyncio
async def test_metadata_swap_ditahan_job_aktif(monkeypatch):
    _patch_meta(monkeypatch)
    serial_a, serial_b = "TESTSN0000000A", "TESTSN0000000B"
    db = _MetaDb(
        position_rows=[(6, 1, _MetaOnu(serial_a, 1, id=7)),
                       (6, 1, _MetaOnu(serial_b, 2, id=8))],
        candidate_rows=[(7, serial_a, 9, 1), (8, serial_b, 9, 2)],
        occupant_rows=[(7, serial_a, 9, 1), (8, serial_b, 9, 2)],
        active_job_ids=[8])
    out = await sync_service.sync_onu_metadata_snmp(
        db, _Olt(), _meta_driver([_sample(serial_b, 1),
                                  _sample(serial_a, 2)]))
    assert out["swapped"] == 0
    assert out["moved"] == 0
    assert out["serial_mismatch_skipped"] == 2
    assert db.updates == []


@pytest.mark.asyncio
async def test_metadata_pindah_kalah_balapan_unik_tidak_menggagalkan(monkeypatch):
    """UPDATE pindah yang menabrak unique karena balapan
    antartransaksi ditahan di savepoint: siklus metadata tetap
    selesai dan pindahnya terhitung ditahan."""
    _patch_meta(monkeypatch)
    serial = "TEST00000001"
    db = _MetaDb(
        position_rows=[(6, 1, _MetaOnu(serial, 1, id=7))],
        candidate_rows=[(7, serial, 9, 1)])

    def boom(_params):
        raise IntegrityError("UPDATE onus", None, Exception("duplicate key"))

    db.update_hook = boom
    out = await sync_service.sync_onu_metadata_snmp(
        db, _Olt(), _meta_driver([_sample(serial, 5)]))
    assert out["moved"] == 0
    assert out["moved_skipped"] == 1
    assert out["inserted"] == 0


@pytest.mark.asyncio
async def test_metadata_pindah_rowcount_nol_ditahan(monkeypatch):
    """Syarat UPDATE is not terpenuhi (posisi asal berubah / job
    aktif muncul / tujuan terisi di antara baca dan tulis):
    rowcount 0 berarti ditahan, not sukses palsu."""
    _patch_meta(monkeypatch)
    serial = "TEST00000001"
    db = _MetaDb(
        position_rows=[(6, 1, _MetaOnu(serial, 1, id=7))],
        candidate_rows=[(7, serial, 9, 1)])
    db.update_hook = lambda _p: _Result()
    db.update_hook = lambda _p: SimpleNamespace(rowcount=0)
    out = await sync_service.sync_onu_metadata_snmp(
        db, _Olt(), _meta_driver([_sample(serial, 5)]))
    assert out["moved"] == 0
    assert out["moved_skipped"] == 1


@pytest.mark.asyncio
async def test_metadata_kandidat_serial_kanonis_ganda_ditahan(monkeypatch):
    """Dua baris aktif ber-serial kanonis sama: pindah ditahan,
    not memindahkan baris yang kebetulan terbaca terakhir."""
    _patch_meta(monkeypatch)
    serial = "TEST00000001"
    db = _MetaDb(
        position_rows=[(6, 1, _MetaOnu(serial, 1, id=7))],
        candidate_rows=[(7, serial, 9, 1), (8, serial.lower(), 9, 3)])
    out = await sync_service.sync_onu_metadata_snmp(
        db, _Olt(), _meta_driver([_sample(serial, 5)]))
    assert out["moved"] == 0
    assert out["moved_skipped"] == 1
    assert db.updates == []
    assert out["inserted"] == 0


# --- C: adopsi inventaris tabrakan posisi --------------------------------------


class _AdoptDb:
    def __init__(self, existing=(), active_job_ids=()):
        self.existing = list(existing)
        self.active_job_ids = list(active_job_ids)
        self.added: list = []

    async def execute(self, stmt):
        low = str(stmt).strip().lower()
        if low.startswith("select") and "pon_ports" in low \
                and "join" not in low:
            return _Result([(6, 1, 9)])
        if "insert into onus" in low:
            return _Result()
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
        pass

    def begin_nested(self):
        @asynccontextmanager
        async def _savepoint():
            yield

        return _savepoint()


def _patch_adopt(monkeypatch, auto_delete=True):
    async def fake_lock(db, _olt_id, claim=None):
        return None

    async def fake_settings(db):
        return {"auto_delete_missing_enabled": auto_delete}

    monkeypatch.setattr(
        sync_service.olt_repo, "lock_olt_for_write_phase", fake_lock)
    monkeypatch.setattr(olt_service, "get_advanced_settings", fake_settings)


def _snap(serial, onu_id, status="online"):
    return OnuSnapshot(slot=6, port=1, onu_id=onu_id,
                       serial_number=serial, status=status)


@pytest.mark.asyncio
async def test_adopsi_swap_kedua_baris_berpindah(monkeypatch):
    _patch_adopt(monkeypatch)
    a = _MetaOnu("TESTSN0000000A", 1, id=7)
    b = _MetaOnu("TESTSN0000000B", 2, id=8)
    for onu in (a, b):
        onu.last_sync_at = datetime.now(UTC)
        onu.admin_state = None
        onu.rx_power_dbm = onu.tx_power_dbm = None
        onu.olt_rx_power_dbm = None
        onu.temperature_c = onu.voltage_v = onu.bias_current_ma = None
        onu.last_seen_at = onu.last_down_at = None
        onu.last_down_reason = None
        onu.mgmt_ip_mode = onu.ip_address = onu.wan_ip_address = None
        onu.wan_mode = onu.onu_mode = None
        onu.pppoe_username = onu.pppoe_password_enc = None
        onu.wan_vlan = None
        onu.service_port_indices = None
        onu.wan_remote_access = False
    inv = OltInventory(
        onus=[_snap("TESTSN0000000A", 2), _snap("TESTSN0000000B", 1)],
        vlan_ids=[], state_total=2, state_unresolved=0)
    out = await sync_service._apply_adoption(
        _AdoptDb(existing=[a, b]), _Olt(), inv, {}, datetime.now(UTC))
    assert a.onu_index == 2
    assert b.onu_index == 1
    assert out["onus_auto_deleted"] == 0


@pytest.mark.asyncio
async def test_adopsi_pindah_ke_pemilik_job_aktif_dibekukan(monkeypatch):
    """A berpindah ke posisi B yang berjob aktif: penulisan A
    dibekukan dan posisi asalnya dipulihkan, not menabrak
    unique (pon, index) saat commit."""
    _patch_adopt(monkeypatch)
    a = _MetaOnu("TESTSN0000000A", 1, id=7)
    b = _MetaOnu("TESTSN0000000B", 2, id=8)
    for onu in (a, b):
        onu.last_sync_at = datetime.now(UTC)
        onu.admin_state = None
        onu.rx_power_dbm = onu.tx_power_dbm = None
        onu.olt_rx_power_dbm = None
        onu.temperature_c = onu.voltage_v = onu.bias_current_ma = None
        onu.last_seen_at = onu.last_down_at = None
        onu.last_down_reason = None
        onu.mgmt_ip_mode = onu.ip_address = onu.wan_ip_address = None
        onu.wan_mode = onu.onu_mode = None
        onu.pppoe_username = onu.pppoe_password_enc = None
        onu.wan_vlan = None
        onu.service_port_indices = None
        onu.wan_remote_access = False
    inv = OltInventory(
        onus=[_snap("TESTSN0000000A", 2), _snap("TESTSN0000000B", 1)],
        vlan_ids=[], state_total=2, state_unresolved=0)
    await sync_service._apply_adoption(
        _AdoptDb(existing=[a, b], active_job_ids=[8]),
        _Olt(), inv, {}, datetime.now(UTC))
    assert a.onu_index == 1
    assert b.onu_index == 2


@pytest.mark.asyncio
async def test_adopsi_pindah_ke_pemilik_hilang_mengeviksi_dulu(monkeypatch):
    """A berpindah ke posisi B yang sudah is not ada di snapshot:
    B dieviksi (offline, index dilepas) sebelum A menulis
    posisinya, walau auto-hapus dimatikan pengaturan."""
    _patch_adopt(monkeypatch, auto_delete=False)
    a = _MetaOnu("TESTSN0000000A", 1, id=7)
    b = _MetaOnu("TESTSN0000000B", 2, id=8)
    for onu in (a, b):
        onu.last_sync_at = datetime.now(UTC)
        onu.admin_state = None
        onu.rx_power_dbm = onu.tx_power_dbm = None
        onu.olt_rx_power_dbm = None
        onu.temperature_c = onu.voltage_v = onu.bias_current_ma = None
        onu.last_seen_at = onu.last_down_at = None
        onu.last_down_reason = None
        onu.mgmt_ip_mode = onu.ip_address = onu.wan_ip_address = None
        onu.wan_mode = onu.onu_mode = None
        onu.pppoe_username = onu.pppoe_password_enc = None
        onu.wan_vlan = None
        onu.service_port_indices = None
        onu.wan_remote_access = False
    inv = OltInventory(
        onus=[_snap("TESTSN0000000A", 2)],
        vlan_ids=[], state_total=1, state_unresolved=0)
    out = await sync_service._apply_adoption(
        _AdoptDb(existing=[a, b]), _Olt(), inv, {}, datetime.now(UTC))
    assert a.onu_index == 2
    assert b.onu_index is None
    assert b.status == "offline"
    assert b.last_down_reason == "position_reused_by_new_serial"
    assert out["onus_auto_deleted"] == 0


# --- DB nyata: swap metadata ----------------------------------------------------


async def _seed_olt(tag: str):
    async with SessionLocal() as db:
        owner = User(username=f"r65_{tag}", full_name=tag,
                     password_hash="x", role="admin")
        db.add(owner)
        await db.flush()
        olt = Olt(name=f"r65_{tag}", host="192.0.2.65", vendor="zte",
                  model="C320", cli_username="x", cli_password_enc=b"x",
                  snmp_community_enc=b"x", owner_id=owner.id,
                  pon_port_count=16, is_active=True,
                  cli_port=45000 + int(tag, 16) % 9000)
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        db.add(pon)
        await db.commit()
        return owner, olt, pon


async def _cleanup(tag: str):
    async with SessionLocal() as db:
        olt_ids = [r[0] for r in await db.execute(
            text("SELECT id FROM olts WHERE name = :n"), {"n": f"r65_{tag}"})]
        for olt_id in olt_ids:
            onu_ids = [r[0] for r in await db.execute(
                text("SELECT id FROM onus WHERE olt_id = :i"), {"i": olt_id})]
            if onu_ids:
                await db.execute(delete(OnuSignalHistory).where(
                    OnuSignalHistory.onu_id.in_(onu_ids)))
                await db.execute(delete(Onu).where(Onu.id.in_(onu_ids)))
            await db.execute(delete(PonPort).where(PonPort.olt_id == olt_id))
            await db.execute(delete(Olt).where(Olt.id == olt_id))
        await db.execute(delete(User).where(User.username == f"r65_{tag}"))
        await db.commit()


@pytest.mark.asyncio
async def test_metadata_swap_db_nyata():
    if not await _db_up():
        pytest.skip("Postgres is not terjangkau")
    tag = uuid.uuid4().hex[:8]
    serial_a = f"ZTEG{tag.upper()}A"
    serial_b = f"ZTEG{tag.upper()}B"
    try:
        _owner, olt, pon = await _seed_olt(tag)
        async with SessionLocal() as db:
            db.add(Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=3,
                       serial_number=serial_a, status="online",
                       config_state="success",
                       last_sync_at=datetime.now(UTC)))
            db.add(Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=9,
                       serial_number=serial_b, status="online",
                       config_state="success",
                       last_sync_at=datetime.now(UTC)))
            await db.commit()

        class _Driver:
            async def fetch_onu_metadata(self):
                return [
                    OnuMetadataSample(
                        slot=1, port=1, onu_id=9, serial_number=serial_a,
                        name="", description="", onu_type=None),
                    OnuMetadataSample(
                        slot=1, port=1, onu_id=3, serial_number=serial_b,
                        name="", description="", onu_type=None),
                ]

            async def fetch_provisioning(self):
                return OltProvisioning(profiles=[], onus={})

        async with SessionLocal() as db:
            olt_row = await db.get(Olt, olt.id)
            out = await sync_service.sync_onu_metadata_snmp(
                db, olt_row, _Driver())
            await db.commit()
        assert out["swapped"] == 2
        assert out["serial_mismatch_skipped"] == 0
        async with SessionLocal() as db:
            rows = (await db.execute(select(Onu).where(
                Onu.olt_id == olt.id))).scalars().all()
            by_serial = {r.serial_number: r.onu_index for r in rows}
            assert by_serial == {serial_a: 9, serial_b: 3}
    finally:
        await _cleanup(tag)
