"""Putaran 238 backend (rotasi A API + B lapisan data) — tes.

A238-1: urutan daftar TR-069 is not deterministik on seri.
        list_faults mengurutkan only menurut timestamp lalu
        memotong [:limit]: fault ber-timestamp sama (satu siklus
        inform, or timestamp tak terbaca yang jatuh ke epoch)
        urutannya mengikuti urutan mentah NBI GenieACS yang tidak
        berparameter sort, jadi himpunan yang masuk potongan limit
        bisa berganti after cache kedaluwarsa walau datanya
        sama. list_devices mengurutkan (onu_id kosong, serial)
        tanpa penentu seri: dua device berserial sama (terdaftar
        ulang di ACS) or sama-sama tanpa serial urutannya
        mengikuti urutan kembalian ACS. Perbaikan: penentu seri
        _id (faults, menurun searah timestamp) dan device_id
        (devices).

A238-2/B238-1: enqueue cleanup device ACS on hapus OLT adalah
        N+1: satu enqueue() penuh per ONU (kunci baris OLT
        SET LOCAL + SELECT FOR UPDATE + SET LOCAL pengembali,
        savepoint, INSERT) di dalam satu transaksi DELETE yang
        sama, sekitar 5-6 statement per ONU. OLT 2.000 ONU
        TR-069 berarti belasan ribu statement sebelum commit
        sambil menahan kunci baris OLT. Jalur auto-hapus sinkron
        inventaris memakai loop yang sama per kandidat.
        Perbaikan: enqueue_device_cleanups massal (kunci OLT
        sekali + satu INSERT multi-baris, semantik cleanup
        putaran 214/236 C2 dipertahankan: tanpa onu_id, payload
        cleanup_device_id/cleanup_onu_id, handler idempoten),
        dipakai hapus OLT dan auto-hapus sinkron.

B238-2: _update_info_onu tanpa kunci baris OLT/ONU: UPDATE
        edit yang menunggu kunci baris dari soft-delete/transfer
        bersamaan mendarat after commit hapus/transfer (tulis
        + log ke baris terhapus, lalu baca-balik 404; or zone/
        of splitter pemilik lama after remap transfer).
        Perbaikan: kunci OLT->ONU FOR UPDATE + populate_existing
        di awal, Value ulang deleted_at dan scope.

B238-3: CHECK port/prioritas hilang di DB (cli/snmp port,
        sip_port, jobs.priority/max_attempts) walau skema +
        service membatasinya; kelas putaran 181/184 yang
        terlewat. Migrasi e2130a000044; produksi terverifikasi
        dalam rentang (cli 22..22099, snmp 161..2170, priority
        10..200, max_attempts 1..3; max_attempts 0 warisan
        tetap sah).

Perbaikan tes lama: cleanup test_round214_ab menghapus Job
        per onu_id padahal job cleanup ACS ber-onu_id NULL
        sejak putaran 236 C2, sehingga delete Olt menabrak FK
        jobs_olt_id_fkey on jalan DB; kini per olt_id.
"""

import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, event, select, text

from app.core.db import SessionLocal, engine
from app.models.activity_log import ActivityLog
from app.models.job import Job
from app.models.olt import Olt, PonPort
from app.models.onu import Onu
from app.models.user import User
from app.services import olt_service, tr069_service

SUPERADMIN = SimpleNamespace(id=1, role="superadmin", admin_id=None,
                             username="t238", full_name="t238")


# --- A238-1: penentu seri urutan TR-069 --------------------------------

class _FakeAcs:
    def __init__(self, faults=None, devices=None):
        self._faults = faults or []
        self._devices = devices or []

    async def faults(self, _limit, device_ids=None):
        return [dict(f) for f in self._faults]

    async def list_devices(self):
        return [dict(d) for d in self._devices]


def _fault(fid, ts="2026-12-09T08:00:00.000Z"):
    return {"_id": fid, "device": f"dev-{fid}", "code": "9007",
            "message": "x", "detail": None, "timestamp": ts,
            "retries": 0}


@pytest.mark.asyncio
class _CommitDb:
    async def commit(self):
        return None


async def test_a2381_faults_tiebreak_deterministic(monkeypatch):
    faults = [_fault("f1"), _fault("f3"), _fault("f2"),
              _fault("f9", ts="2026-12-09T09:00:00.000Z")]

    async def fake_client(_db):
        return _FakeAcs(faults=list(reversed(faults)))

    monkeypatch.setattr(tr069_service, "_client", fake_client)
    first = (await tr069_service.list_faults_page(_CommitDb(), SUPERADMIN, limit=3))[0]
    # Urutan masukan ACS dibalik: hasil tidak boleh ikut berbalik.
    async def fake_client2(_db):
        return _FakeAcs(faults=list(faults))

    monkeypatch.setattr(tr069_service, "_client", fake_client2)
    second = (await tr069_service.list_faults_page(_CommitDb(), SUPERADMIN, limit=3))[0]
    assert [f["id"] for f in first] == [f["id"] for f in second]
    # Timestamp terbaru dulu; seri dipecahkan _id menurun.
    assert [f["id"] for f in first] == ["f9", "f3", "f2"]


def _device(did, serial="SAME123"):
    return {"_id": did,
            "InternetGatewayDevice": {"DeviceInfo": {
                "SerialNumber": {"_value": serial}}}}


@pytest.mark.asyncio
async def test_a2381_devices_tiebreak_deterministic(monkeypatch):
    devices = [_device("dev-b"), _device("dev-a"),
               _device("dev-c", serial="AAA111")]

    async def fake_client(_db):
        return _FakeAcs(devices=list(reversed(devices)))

    async def fake_match(_db, _user, _devices):
        return {}

    monkeypatch.setattr(tr069_service, "_client", fake_client)
    monkeypatch.setattr(tr069_service, "_match_devices", fake_match)
    first = (await tr069_service.list_devices_page(_CommitDb(), SUPERADMIN))[0]

    async def fake_client2(_db):
        return _FakeAcs(devices=list(devices))

    monkeypatch.setattr(tr069_service, "_client", fake_client2)
    second = (await tr069_service.list_devices_page(_CommitDb(), SUPERADMIN))[0]
    assert [d["device_id"] for d in first] == \
        [d["device_id"] for d in second]
    # Serial menaik; seri serial sama dipecahkan device_id.
    assert [d["device_id"] for d in first] == ["dev-c", "dev-a", "dev-b"]


# --- A238-2/B238-1: cleanup massal hapus OLT ---------------------------

async def _require_db():
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception:
        pytest.skip("Postgres is not terjangkau")


def _tag():
    return uuid.uuid4().hex[:8]


async def _seed_olt(tag, n_onus):
    async with SessionLocal() as db:
        adm = User(username=f"t238a_{tag}", full_name=tag,
                   password_hash="x", role="admin")
        db.add(adm)
        await db.flush()
        olt = Olt(name=f"t238_{tag}", host="192.0.2.65", vendor="zte",
                  model="C320", cli_username="x", cli_password_enc=b"x",
                  snmp_community_enc=b"x", owner_id=adm.id,
                  cli_port=29000 + int(tag, 16) % 6000,
                  pon_port_count=1, max_onu_per_port=128)
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        db.add(pon)
        await db.flush()
        for i in range(n_onus):
            db.add(Onu(
                olt_id=olt.id, pon_port_id=pon.id,
                serial_number=f"T238{tag}{i:04d}".upper()[:50],
                onu_index=i + 1, status="online",
                config_state="success", config_method="tr069",
                genieacs_device_id=f"dev-{tag}-{i}"))
        await db.commit()
        return SimpleNamespace(adm=adm.id, olt=olt.id, name=olt.name)


async def _cleanup(ids):
    async with SessionLocal() as db:
        await db.execute(delete(Job).where(Job.olt_id == ids.olt))
        await db.execute(delete(ActivityLog).where(
            ActivityLog.olt_id == ids.olt))
        await db.execute(delete(Onu).where(Onu.olt_id == ids.olt))
        await db.execute(delete(PonPort).where(PonPort.olt_id == ids.olt))
        await db.execute(delete(Olt).where(Olt.id == ids.olt))
        await db.execute(delete(ActivityLog).where(
            ActivityLog.user_id == ids.adm))
        await db.execute(delete(User).where(User.id == ids.adm))
        await db.commit()


async def _delete_counting_statements(ids):
    counter = {"n": 0}

    def _count(conn, cursor, statement, parameters, context, executemany):
        counter["n"] += 1

    sync_engine = engine.sync_engine
    event.listen(sync_engine, "before_cursor_execute", _count)
    try:
        async with SessionLocal() as db:
            user = await db.get(User, ids.adm)
            counter["n"] = 0
            await olt_service.delete_olt(db, ids.olt, user,
                                         confirm_name=ids.name)
    finally:
        event.remove(sync_engine, "before_cursor_execute", _count)
    return counter["n"]


@pytest.mark.asyncio
async def test_a2382_delete_olt_cleanup_statement_count_flat():
    await _require_db()
    small = await _seed_olt(_tag(), 10)
    big = await _seed_olt(_tag(), 40)
    try:
        n_small = await _delete_counting_statements(small)
        n_big = await _delete_counting_statements(big)
        # 30 ONU tambahan tidak boleh menambah puluhan statement:
        # kunci OLT sekali + INSERT massal (bentuk lama: ~5-6 per ONU).
        assert n_big - n_small < 30, (n_small, n_big)
        async with SessionLocal() as db:
            jobs = (await db.execute(
                select(Job).where(
                    Job.olt_id == big.olt,
                    Job.job_type == "tr069_delete_device"))).scalars().all()
        assert len(jobs) == 40
        assert {j.payload["cleanup_device_id"] for j in jobs} == \
            {f"dev-{big.name[5:]}-{i}" for i in range(40)}
        assert all(j.onu_id is None for j in jobs)
        assert all(j.payload["cleanup_onu_id"] for j in jobs)
    finally:
        await _cleanup(small)
        await _cleanup(big)


# --- B238-2: edit info ONU vs hapus OLT bersamaan -----------------------

@pytest.mark.asyncio
async def test_b2382_update_info_loses_to_concurrent_soft_delete():
    """Edit info yang UPDATE-nya menunggu kunci baris dari
    soft-delete bersamaan is not boleh mendarat after commit
    hapus: tanpa kunci baris ONU/OLT + penilaian ulang di
    _update_info_onu, tulis + log onu.update_info persisten ke
    baris terhapus lalu pemanggil tetap menerima 404 dari
    baca-balik (operator melihat gagal padahal tulis mendarat,
    log edit after log hapus)."""
    await _require_db()
    import asyncio
    from datetime import UTC, datetime

    from sqlalchemy import update as sa_update

    from app.core.exceptions import NotFoundError
    from app.schemas.onu import OnuInfoBody
    from app.services import onu_service

    ids = await _seed_olt(_tag(), 1)
    try:
        async with SessionLocal() as db:
            onu_id = await db.scalar(
                select(Onu.id).where(Onu.olt_id == ids.olt))
            orig_name = await db.scalar(
                select(Onu.customer_name).where(Onu.id == onu_id))
        # Sesi B: soft-delete baris ONU, kunci baris ditahan
        # sampai commit sesudah edit A mulai.
        async with SessionLocal() as db_b:
            await db_b.execute(sa_update(Onu).where(Onu.id == onu_id)
                               .values(deleted_at=datetime.now(UTC)))
            await db_b.flush()

            async def _edit():
                async with SessionLocal() as db_a:
                    user = await db_a.get(User, ids.adm)
                    return await onu_service.update_info_by_id(
                        db_a, onu_id,
                        OnuInfoBody(customer_name="Nama Balapan"), user)

            task = asyncio.create_task(_edit())
            await asyncio.sleep(0.5)
            await db_b.commit()
        with pytest.raises(NotFoundError):
            await task
        async with SessionLocal() as db:
            row = (await db.execute(
                select(Onu.customer_name, Onu.deleted_at)
                .where(Onu.id == onu_id))).one()
            assert row[1] is not None
            # Tulis edit tidak mendarat ke baris terhapus...
            assert row[0] == orig_name
            # ...dan tidak ada log edit sesudah penghapusan.
            logs = (await db.execute(
                select(ActivityLog).where(
                    ActivityLog.onu_id == onu_id,
                    ActivityLog.action == "onu.update_info"))).scalars().all()
            assert logs == []
    finally:
        await _cleanup(ids)


# --- B238-3: CHECK port/prioritas ditegakkan DB --------------------------

@pytest.mark.asyncio
async def test_b2383_db_rejects_impossible_ports_and_priority():
    """Rentang yang only dijaga skema+service (port OLT/VoIP
    1..65535, prioritas job 0..32767, max_attempts 0..10 dengan
    0 warisan sah) ditegakkan CHECK DB juga (kelas putaran
    181/184 yang terlewat for port): penulis menyimpang atau
    suntingan manual cannot be menyimpan Value mustahil."""
    await _require_db()
    from datetime import UTC, datetime

    from sqlalchemy.exc import IntegrityError

    from app.models.network_masters import VoipProfile

    ids = await _seed_olt(_tag(), 1)
    try:
        async with SessionLocal() as db:
            olt = await db.get(Olt, ids.olt)
            olt.cli_port = 0
            with pytest.raises(IntegrityError):
                await db.flush()
            await db.rollback()
        async with SessionLocal() as db:
            olt = await db.get(Olt, ids.olt)
            olt.snmp_port = 70000
            with pytest.raises(IntegrityError):
                await db.flush()
            await db.rollback()
        async with SessionLocal() as db:
            db.add(VoipProfile(name=f"t238-{_tag()}",
                               sip_server="sip.example", sip_port=0))
            with pytest.raises(IntegrityError):
                await db.flush()
            await db.rollback()
        async with SessionLocal() as db:
            db.add(Job(job_type="sync_unconfigured", olt_id=ids.olt,
                       status="pending", priority=-1,
                       run_after=datetime.now(UTC)))
            with pytest.raises(IntegrityError):
                await db.flush()
            await db.rollback()
        async with SessionLocal() as db:
            db.add(Job(job_type="sync_unconfigured", olt_id=ids.olt,
                       status="pending", max_attempts=11,
                       run_after=datetime.now(UTC)))
            with pytest.raises(IntegrityError):
                await db.flush()
            await db.rollback()
    finally:
        await _cleanup(ids)
