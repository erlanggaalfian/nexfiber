"""Putaran 61 rotasi A (API) + B (lapisan data).

Fokus: kode baru sejak putaran 58 (enkripsi kredensial KDF
13175d4, kunci sesi per device b89e114/3b7bbce/e190f7e,
rollback fase metrik 2cb865f, backend putaran 59/60).

- Jalur penolakan sesi worker is not membaca atribut ORM sesudah
  rollback: identitas device ditangkap sebagai Value polos
  sebelum handler jalan, jadi penundaan tanpa penalti benar-benar
  terjadi (kelas bug MissingGreenlet putaran 56 yang diperkenalkan
  lagi putaran 60 lewat device_key(getattr(olt, ...)) di blok
  except).
- Pendaftaran sesi baca live tab Interfaces memakai device_key
  device yang sama dengan probe worker; id mentah menghasilkan
  kunci advisory berbeda sehingga worker is not pernah melihatnya.
- _other_cli_activity menurunkan kunci dari host/port pemanggil
  bila dkey is not diteruskan.
- encrypt_secret_if_changed memigrasikan ciphertext skema lama
  (SHA-256 tanpa KDF) ke v2, not mempertahankannya selamanya.
- Serial device ACS TR-181 (akar Device.) ikut terbaca identitas
  dan pencocokan scope, sama seperti jalur pencarian another serial.
- Penyelesaian derive TR-069 latar belakang is not menulis baris
  ONU yang sudah ter-soft-delete selagi derive berjalan.
- Cache armada grafik dibatasi: entri kedaluwarsa disapu saat
  cache melewati ambang.
"""

import asyncio
import time
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import delete, select

from app.core.db import SessionLocal, device_key
from app.core.exceptions import SessionRefusedError
from app.core.security import (
    _encryption_salt,
    _fernet_legacy,
    decrypt_secret,
    encrypt_secret,
    encrypt_secret_if_changed,
)
from app.models.activity_log import ActivityLog
from app.models.job import Job
from app.models.olt import Olt, PonPort
from app.models.onu import Onu
from app.models.user import User
from app.services import genieacs_service as acs
from app.services import graph_data_service as gds
from app.services import olt_service, tr069_service
from app.worker import main as worker

# ---------------------------------------------------------- enkripsi KDF


def test_if_changed_memigrasikan_ciphertext_legacy_ke_v2():
    legacy = _fernet_legacy().encrypt(b"kata-sandi-pppoe")
    out = encrypt_secret_if_changed(legacy, "kata-sandi-pppoe")
    assert out is not None and out.startswith(b"v2:")
    assert decrypt_secret(out) == "kata-sandi-pppoe"


def test_if_changed_v2_salt_proses_tidak_dienkripsi_ulang():
    current = encrypt_secret("rahasia")
    assert encrypt_secret_if_changed(current, "rahasia") == current


def test_if_changed_v2_salt_asing_dikonvergensikan():
    import base64

    from app.core.security import _fernet_v2

    salt_asing = b"\x01" * 16
    token = _fernet_v2(salt_asing).encrypt(b"rahasia")
    current = b"v2:" + base64.urlsafe_b64encode(salt_asing) + b":" + token
    out = encrypt_secret_if_changed(current, "rahasia")
    assert out != current
    assert base64.urlsafe_b64decode(out.split(b":", 2)[1]) == _encryption_salt()
    assert decrypt_secret(out) == "rahasia"


def test_if_changed_plaintext_berubah_dan_korup():
    current = encrypt_secret("lama")
    out = encrypt_secret_if_changed(current, "baru")
    assert decrypt_secret(out) == "baru"
    out2 = encrypt_secret_if_changed(b"bukan-ciphertext", "baru")
    assert decrypt_secret(out2) == "baru"
    assert encrypt_secret_if_changed(current, "") is None
    assert encrypt_secret_if_changed(None, None) is None


# ------------------------------------------------- kunci sesi per device


@pytest.mark.asyncio
async def test_other_cli_activity_menurunkan_kunci_dari_host(monkeypatch):
    captured = {}

    async def fake_write_held(_db, dkey):
        captured["write"] = dkey
        return False

    async def fake_read_held(_db, dkey):
        captured["read"] = dkey
        return True

    monkeypatch.setattr(worker.job_repo, "exists_other_running_job",
                        AsyncMock(return_value=False))
    monkeypatch.setattr(worker, "olt_write_lock_held", fake_write_held)
    monkeypatch.setattr(worker, "cli_read_lock_held", fake_read_held)
    out = await worker._other_cli_activity(
        object(), 31, 7, host="192.0.2.31", cli_port=2222, snmp_port=1161)
    assert out is True
    expected = device_key("192.0.2.31", 31, 2222, 1161)
    assert captured == {"write": expected, "read": expected}


@pytest.mark.asyncio
async def test_interfaces_mendaftarkan_sesi_baca_dengan_device_key(monkeypatch):
    captured = {}

    @asynccontextmanager
    async def fake_cli_read_session(dkey):
        captured["dkey"] = dkey
        yield

    class OkDriver:
        async def fetch_interfaces(self, force=False):
            return []

    async def fake_get_olt(_db, olt_id, _user):
        return SimpleNamespace(id=olt_id, name="OLT-TEST",
                               host="192.0.2.8", cli_port=2222,
                               snmp_port=1161, is_active=True)

    class FakeDb:
        async def commit(self):
            pass

        async def scalar(self, _stmt):
            # Probe scope ulang sesudah CLI (putaran 320 A2):
            # OLT fake tetap dalam scope pemanggil.
            return 8

        async def execute(self, _stmt):
            class _R:
                def scalar_one_or_none(self):
                    return None

                def first(self):
                    return None

            return _R()

    olt_service._interfaces_cache.clear()
    olt_service._interfaces_locks.clear()
    monkeypatch.setattr(olt_service, "get_olt_for_action", fake_get_olt)
    monkeypatch.setattr(olt_service, "build_driver", lambda _olt: OkDriver())
    monkeypatch.setattr(olt_service, "cli_read_session", fake_cli_read_session)
    await olt_service.list_interfaces(FakeDb(), 8, User(id=1, role="admin"))
    assert captured["dkey"] == device_key("192.0.2.8", 8, 2222, 1161)


# ------------------------------------------------------- serial TR-181


def _tr181_device(serial="HWTC12345678"):
    return {"_id": "00259E-HG8145V5-HWTC12345678",
            "Device": {"DeviceInfo": {
                "SerialNumber": {"_value": serial}}}}


def test_device_identity_membaca_akar_tr181():
    device_id, serial = acs.device_identity(_tr181_device())
    assert device_id == "00259E-HG8145V5-HWTC12345678"
    assert serial == "HWTC12345678"


def test_device_identity_igd_menang_atas_tr181():
    device = _tr181_device("HWTC00000000")
    device["InternetGatewayDevice"] = {"DeviceInfo": {
        "SerialNumber": {"_value": "HWTC12345678"}}}
    _id, serial = acs.device_identity(device)
    assert serial == "HWTC12345678"


@pytest.mark.asyncio
async def test_match_devices_mencocokkan_device_tr181():
    onu = SimpleNamespace(id=5, serial_number="HWTC12345678",
                          ip_address=None, name="Customer",
                          config_method="tr069", olt_id=1)

    class FakeDb:
        async def execute(self, _stmt):
            class _R:
                def scalars(self):
                    return self

                def all(self):
                    return [onu]

            return _R()

    matched = await tr069_service._match_devices(
        FakeDb(), User(id=1, role="superadmin"), [_tr181_device()])
    assert matched == {"HWTC12345678": onu}


# --------------------------------------------- derive latar belakang aman


@pytest.mark.asyncio
async def test_derive_latar_belakang_melewatkan_onu_terhapus(monkeypatch):
    onu = SimpleNamespace(id=9, deleted_at=datetime.now(UTC),
                          config_method="tr069", onu_mode=None,
                          wan_mode=None, pppoe_username=None,
                          wan_ip_address=None, wan_vlan=None,
                          ip_address=None, mgmt_ip_mode=None,
                          pppoe_password_enc=None)
    commits = {"n": 0}

    class FakeDb:
        async def get(self, _model, _id):
            return onu

        async def commit(self):
            commits["n"] += 1

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return False

    monkeypatch.setattr(tr069_service, "_derive_session_factory",
                        lambda: (lambda: FakeDb()))
    derived = {"onu_mode": "routing", "wan_mode": "pppoe",
               "pppoe_username": "pelanggan"}
    task = asyncio.ensure_future(asyncio.sleep(0, result=derived))
    await tr069_service._derive_finish_background(9, "dev-9", "SERIAL9", task)
    assert commits["n"] == 0
    assert onu.onu_mode is None


# ------------------------------------------------------ cache armada grafik


@pytest.mark.asyncio
async def test_fleet_cache_menyapu_entri_kedaluwarsa():
    class FakeDb:
        bind = SimpleNamespace(
            dialect=SimpleNamespace(name="postgresql"))

        async def execute(self, _stmt):
            now = datetime.now(UTC)
            return [(now - timedelta(days=1), None),
                    (now - timedelta(days=2), now)]

    gds._fleet_cache.clear()
    try:
        stale_ts = time.monotonic() - gds._FLEET_CACHE_TTL_S - 5
        for i in range(300):
            gds._fleet_cache[(100000 + i,)] = (stale_ts, (0, [], [], 0))
        created_none, created, deleted, total = await gds._fleet_arrays(
            FakeDb(), [7])
        assert (created_none, len(created), len(deleted), total) == (0, 2, 1, 1)
        # 300 entri kedaluwarsa disapu; hanya kunci segar yang tinggal.
        assert len(gds._fleet_cache) == 1
    finally:
        gds._fleet_cache.clear()


# ------------------------------------- penolakan sesi sesudah rollback (DB)


async def _db_up() -> bool:
    try:
        async with SessionLocal() as db:
            await db.scalar(select(1))
        return True
    except Exception:
        return False


@pytest.mark.asyncio
async def test_penolakan_sesi_sesudah_commit_handler_ditunda(monkeypatch):
    """Handler commit dulu (menulis), lalu sesi ditolak: rollback
    blok except mengedaluarsakan olt, tetapi jalur penundaan tetap
    mengantre ulang tanpa penalti memakai tangkapan polos."""
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    token = datetime.now(UTC)
    now = token
    cli_port = 20000 + int(tag, 16) % 40000
    async with SessionLocal() as db:
        user = User(username=f"r61_{tag}", full_name=tag,
                    password_hash="x", role="admin")
        db.add(user)
        await db.flush()
        olt = Olt(name=f"r61_{tag}", host="192.0.2.61", vendor="zte",
                  model="C320", cli_username="x",
                  cli_password_enc=encrypt_secret("x"),
                  snmp_community_enc=encrypt_secret("x"),
                  owner_id=user.id, pon_port_count=16,
                  cli_port=cli_port)
        db.add(olt)
        await db.flush()
        job = Job(job_type="sync_unconfigured", olt_id=olt.id,
                  status="running", attempts=1, max_attempts=3,
                  run_after=now, started_at=token, locked_at=now,
                  locked_by="tes", payload={})
        db.add(job)
        await db.commit()
        ids = {"user": user.id, "olt": olt.id, "job": job.id}
    try:
        async def committing_refusing_handler(db, job, olt, driver):
            await db.execute(select(1))
            await db.commit()
            raise SessionRefusedError("sesi is rejected device")

        monkeypatch.setitem(worker.HANDLERS, "sync_unconfigured",
                            committing_refusing_handler)
        dkey = device_key("192.0.2.61", ids["olt"], cli_port, 161)
        worker._cli_sessions[dkey] = 1
        try:
            await worker.run_job(ids["job"], ids["olt"], token)
        finally:
            worker._cli_sessions.pop(dkey, None)
        async with SessionLocal() as db:
            job = await db.get(Job, ids["job"])
            assert job.status == "pending"
            assert job.attempts == 0
            assert job.error_code is None
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(ActivityLog).where(
                ActivityLog.job_id == ids["job"]))
            await db.execute(delete(Job).where(Job.id == ids["job"]))
            await db.execute(delete(PonPort).where(
                PonPort.olt_id == ids["olt"]))
            await db.execute(delete(Olt).where(Olt.id == ids["olt"]))
            await db.execute(delete(User).where(User.id == ids["user"]))
            await db.commit()

@pytest.mark.asyncio
async def test_adopsi_posisi_pindah_dan_pakai_ulang_satu_siklus():
    """ONU lama pindah posisi dan serial baru memakai posisi lamanya
    on snapshot yang sama: serial baru must be teradopsi siklus ini
    juga (indeks posisi mengikuti perpindahan, not menahan pemilik
    lama sampai siklus berikutnya)."""
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    from app.drivers.types import OltInventory, OnuSnapshot
    from app.services import sync_service

    tag = uuid.uuid4().hex[:8]
    now = datetime.now(UTC)
    serial_a = f"ZTEG{tag[:4].upper()}A001"
    serial_b = f"ZTEG{tag[:4].upper()}B002"
    assert serial_a < serial_b  # A diproses lebih dulu (urut serial)
    async with SessionLocal() as db:
        user = User(username=f"r61p_{tag}", full_name=tag,
                    password_hash="x", role="admin")
        db.add(user)
        await db.flush()
        olt = Olt(name=f"r61p_{tag}", host="192.0.2.62", vendor="zte",
                  model="C320", cli_username="x",
                  cli_password_enc=encrypt_secret("x"),
                  snmp_community_enc=encrypt_secret("x"),
                  owner_id=user.id, pon_port_count=16,
                  cli_port=20000 + int(tag, 16) % 40000)
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        db.add(pon)
        await db.flush()
        onu_a = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                    serial_number=serial_a, status="online",
                    config_state="success", last_sync_at=now)
        db.add(onu_a)
        await db.commit()
        ids = {"user": user.id, "olt": olt.id, "pon": pon.id, "a": onu_a.id}
    try:
        class FakeDriver:
            async def fetch_inventory(self):
                return OltInventory(
                    onus=[
                        OnuSnapshot(slot=1, port=1, onu_id=2,
                                    serial_number=serial_a, status="online"),
                        OnuSnapshot(slot=1, port=1, onu_id=1,
                                    serial_number=serial_b, status="online"),
                    ],
                    vlan_ids=[], state_total=2, state_unresolved=0)

        async with SessionLocal() as db:
            olt_row = await db.get(Olt, ids["olt"])
            result = await sync_service._adopt_inventory(
                db, olt_row, FakeDriver(), now)
            await db.commit()
        assert result["onus_added"] == 1
        async with SessionLocal() as db:
            a = await db.get(Onu, ids["a"])
            b = await db.scalar(select(Onu).where(
                Onu.serial_number == serial_b))
            assert a.onu_index == 2
            assert b is not None and b.onu_index == 1
            assert b.deleted_at is None
    finally:
        # Adopsi kini menulis log onu.authorize per ONU baru:
        # cleanup lama menghapus ONU sebelum lognya dan menabrak
        # FK activity_logs (putaran 240 F). Helper terpusat
        # menghapus anak sebelum induk.
        from conftest import purge_test_graph

        await purge_test_graph(olt_ids=[ids["olt"]], user_ids=[ids["user"]])
