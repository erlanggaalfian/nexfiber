"""Putaran 182 rotasi C job/worker + D integrasi device.

C1: balapan unik serial/index on replace/move is not lagi
meracuni sesi pemulihan (PendingRollbackError flake t8 putaran
181): cek bentrok dini authorize di bawah no_autoflush, pemulihan
rollback+refresh, ConflictError deterministik.
C2: bukti sesi CLI exists_cli_job_finished_since mensyaratkan
handler benar-benar mulai (handler_started_at) for cabang
failed/cancelled.
C3: jendela zombie batas keras menahan jalur tulis langsung API
dan probe community, not only klaim job.
C4: kegagalan transport fase verifikasi _delete_for_reauthorize
tidak menandai baris failed (delete terbukti belum terkirim).
D1: raw_command _persist_running diredaksi di sumber.

DB only lewat conftest (akhiran _test); tes DB skip bila
Postgres mati.
"""

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, func, select, text, update

from app.core.db import SessionLocal, engine
from app.core.exceptions import (
    ConflictError,
    DriverError,
    SessionRefusedError,
)
from app.core.security import hash_password
from app.drivers.types import DriverResult
from app.models.activity_log import ActivityLog
from app.models.job import Job
from app.models.olt import Olt, PonPort
from app.models.onu import Onu
from app.models.user import User
from app.repositories import job_repo
from app.services import olt_service, onu_service


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


async def _seed(tag: str):
    async with SessionLocal() as db:
        admin = User(username=f"r182_{tag}", full_name=tag,
                     password_hash=hash_password("password1234"),
                     role="admin")
        db.add(admin)
        await db.flush()
        olt = Olt(name=f"r182_{tag}", host="192.0.2.182", vendor="zte",
                  model="C320", cli_username="x", cli_password_enc=b"x",
                  snmp_community_enc=b"x", owner_id=admin.id,
                  pon_port_count=16, cli_port=32000 + int(tag, 16) % 9000,
                  snmp_port=1161)
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        pon2 = PonPort(olt_id=olt.id, slot=1, port=2)
        db.add_all([pon, pon2])
        await db.flush()
        onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                  serial_number=f"R182{tag}01", customer_name="Customer",
                  status="online", config_state="success",
                  mac_address="00:11:22:33:44:55",
                  last_sync_at=datetime.now(UTC))
        db.add(onu)
        await db.commit()
        return SimpleNamespace(
            admin_id=admin.id, olt_id=olt.id, pon_id=pon.id,
            pon2_id=pon2.id, onu_id=onu.id, serial=onu.serial_number,
            cli_port=olt.cli_port)


async def _cleanup(tag: str, ids) -> None:
    async with SessionLocal() as db:
        olt_ids = list((await db.execute(
            select(Olt.id).where(Olt.name.like(f"r182_{tag}%")))).scalars().all())
        if olt_ids:
            await db.execute(delete(ActivityLog).where(
                ActivityLog.olt_id.in_(olt_ids)))
            await db.execute(delete(Job).where(Job.olt_id.in_(olt_ids)))
            await db.execute(delete(Onu).where(Onu.olt_id.in_(olt_ids)))
            await db.execute(delete(PonPort).where(
                PonPort.olt_id.in_(olt_ids)))
            await db.execute(delete(Olt).where(Olt.id.in_(olt_ids)))
        await db.execute(delete(User).where(
            User.username.like(f"r182_{tag}%")))
        await db.commit()


async def _make_job(db, ids, job_type, payload):
    job = Job(job_type=job_type, olt_id=ids.olt_id, onu_id=ids.onu_id,
              payload=payload, created_by=ids.admin_id,
              run_after=datetime.now(UTC))
    db.add(job)
    await db.flush()
    return job


async def _insert_racing(ids, serial, index=7, pon_id=None):
    async with SessionLocal() as other:
        other.add(Onu(olt_id=ids.olt_id,
                      pon_port_id=pon_id or ids.pon_id,
                      onu_index=index, serial_number=serial,
                      status="online", config_state="success"))
        await other.commit()


# ---------------------------------------------------------------- C1

async def test_c182_authorize_serial_dimutasi_balapan_jawab_conflict():
    # Keadaan replace persis: serial baru sudah ditulis sementara ke
    # objek, baris balapan sudah commit di sesi lain. Kode lama:
    # query kunci PON meng-autoflush mutasi itu menabrak indeks unik
    # -> IntegrityError meracuni sesi (bukan ConflictError).
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    ids = await _seed(tag)
    new_sn = f"NEW{tag}182"
    try:
        await _insert_racing(ids, new_sn)

        class _Driver:
            async def authorize(self, req):  # pragma: no cover
                raise AssertionError("authorize is not boleh mencapai CLI")

        async with SessionLocal() as db:
            job = await _make_job(db, ids, "replace_onu",
                                  {"serial_number": new_sn})
            onu = await db.get(Onu, ids.onu_id)
            onu.serial_number = new_sn
            onu.config_state = "configuring"
            with pytest.raises(ConflictError):
                await onu_service.authorize_onu(db, job, _Driver())
            # Sesi tetap sehat sesudah ConflictError (bukan teracuni
            # IntegrityError autoflush): rollback membersihkan
            # mutasi serial sementara dan query berikutnya berjalan
            # normal, baris asal tidak berubah.
            await db.rollback()
            assert await db.scalar(select(func.count(Onu.id)).where(
                Onu.olt_id == ids.olt_id)) == 2
            fresh = await db.get(Onu, ids.onu_id, populate_existing=True)
            assert fresh.serial_number == ids.serial
    finally:
        await _cleanup(tag, ids)


async def test_c182_replace_balapan_saat_authorize_pulih_utuh(monkeypatch):
    # Balapan mendarat tepat sesudah cek dini authorize (hook
    # _serial_taken panggilan kedua: panggilan pertama adalah
    # cek pra-delete replace): flush pertama sesudahnya
    # (kunci PON) menabrak indeks unik -> IntegrityError
    # meracuni sesi. Pemulihan wajib menulis serial lama +
    # failed + last_sync kosong, log delete tetap tercatat,
    # dan galat yang keluar ConflictError deterministik. Kode
    # lama: commit pemulihan pada sesi teracuni meledak
    # PendingRollbackError, pemulihan hilang, baris tertinggal
    # success ber-last_sync lama (risiko auto-hapus).
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    ids = await _seed(tag)
    new_sn = f"NEW{tag}182"
    try:
        original_taken = onu_service._serial_taken
        calls = {"n": 0}

        async def _racing_taken(db, olt_id, serial, exclude_id=None):
            result = await original_taken(
                db, olt_id, serial, exclude_id=exclude_id)
            calls["n"] += 1
            if calls["n"] == 2:
                # Baris balapan di PON lain: INSERT-nya mengambil
                # KEY SHARE FK baris PON, yang bertabrakan dengan
                # kunci FOR UPDATE baris PON target yang akan
                # diambil authorize — di PON yang sama INSERT ini
                # menunggu kunci yang baru lepas sesudah authorize
                # selesai (gantung). Unik serial per-OLT tetap
                # membuatnya balapan yang sama.
                await _insert_racing(ids, new_sn, pon_id=ids.pon2_id)
            return result

        monkeypatch.setattr(onu_service, "_serial_taken", _racing_taken)

        class _RacingDriver:
            async def delete(self, slot, port, onu_index):
                return DriverResult(success=True, raw_command="no onu",
                                    raw_output="ok")

            async def authorize(self, req):  # pragma: no cover
                raise AssertionError("authorize is not boleh mencapai CLI")

        async with SessionLocal() as db:
            job = await _make_job(db, ids, "replace_onu",
                                  {"serial_number": new_sn})
            with pytest.raises(ConflictError):
                await onu_service.replace_onu(db, job, _RacingDriver())
        async with SessionLocal() as db:
            onu = await db.get(Onu, ids.onu_id)
            assert onu.serial_number == ids.serial
            assert onu.config_state == "failed"
            assert onu.last_sync_at is None
            assert onu.mac_address == "00:11:22:33:44:55"
            n = await db.scalar(select(func.count(ActivityLog.id)).where(
                ActivityLog.onu_id == ids.onu_id,
                ActivityLog.action == "onu.replace.delete"))
            assert n == 1
    finally:
        await _cleanup(tag, ids)


async def test_c182_move_sesi_teracuni_pulih_dan_log_delete_tunggal():
    # Authorize move meracuni sesi lewat flush balapan unik di
    # sesi yang sama (kelas autoflush C1): pemulihan wajib
    # mengembalikan PON/index lama + failed, menjawab
    # ConflictError, dan log delete tercatat tepat satu kali
    # (rollback pemulihan membuang log belum commit, lalu
    # dicatat ulang tanpa duplikat).
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    ids = await _seed(tag)
    new_sn = f"NEW{tag}182"
    try:
        await _insert_racing(ids, new_sn, index=9)

        async with SessionLocal() as db:
            job = await _make_job(db, ids, "move_onu",
                                  {"pon_port_id": ids.pon2_id})

            class _PoisonDriver:
                async def list_onu_ids(self, slot, port):
                    return []

                async def delete(self, slot, port, onu_index):
                    return DriverResult(success=True, raw_command="no onu",
                                        raw_output="ok")

                async def authorize(self, req):
                    onu = await db.get(Onu, ids.onu_id)
                    onu.serial_number = new_sn
                    await db.flush()  # IntegrityError: sesi teracuni
                    raise AssertionError("tidak tercapai")  # pragma: no cover

            with pytest.raises(ConflictError):
                await onu_service.move_onu(db, job, _PoisonDriver())
        async with SessionLocal() as db:
            onu = await db.get(Onu, ids.onu_id)
            assert onu.pon_port_id == ids.pon_id
            assert onu.onu_index == 1
            assert onu.serial_number == ids.serial
            assert onu.config_state == "failed"
            assert onu.last_sync_at is None
            n = await db.scalar(select(func.count(ActivityLog.id)).where(
                ActivityLog.onu_id == ids.onu_id,
                ActivityLog.action == "onu.move.delete"))
            assert n == 1
    finally:
        await _cleanup(tag, ids)


async def test_c182_recover_helper_tahan_sesi_teracuni():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    ids = await _seed(tag)
    new_sn = f"NEW{tag}182"
    try:
        await _insert_racing(ids, new_sn)
        async with SessionLocal() as db:
            onu = await db.get(Onu, ids.onu_id)
            onu.serial_number = new_sn
            with pytest.raises(Exception):
                await db.flush()
            fresh = await onu_service._recover_onu_after_failure(
                db, ids.onu_id,
                {"serial_number": ids.serial, "config_state": "failed",
                 "last_sync_at": None})
            assert fresh is not None
            assert fresh.serial_number == ids.serial
            assert fresh.config_state == "failed"
    finally:
        await _cleanup(tag, ids)


# ---------------------------------------------------------------- C4

async def test_c182_verifikasi_ditolak_sesi_tidak_menandai_failed():
    # SessionRefusedError pada fase verifikasi serial: delete
    # terbukti belum terkirim, entry utuh. Kode lama menandai
    # failed + mengosongkan last_sync_at untuk kegagalan yang
    # worker tunda tanpa penalti.
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    ids = await _seed(tag)
    new_sn = f"NEW{tag}182"
    try:
        class _RefusingDriver:
            async def verify_onu_serial(self, slot, port, onu_id, expected):
                raise SessionRefusedError("sesi is rejected device")

            async def delete(self, slot, port, onu_index):  # pragma: no cover
                raise AssertionError("delete is not boleh terkirim")

            async def authorize(self, req):  # pragma: no cover
                raise AssertionError("authorize is not boleh terkirim")

        async with SessionLocal() as db:
            job = await _make_job(db, ids, "replace_onu",
                                  {"serial_number": new_sn})
            with pytest.raises(SessionRefusedError):
                await onu_service.replace_onu(db, job, _RefusingDriver())
        async with SessionLocal() as db:
            onu = await db.get(Onu, ids.onu_id)
            assert onu.config_state == "success"
            assert onu.last_sync_at is not None
            assert onu.serial_number == ids.serial
    finally:
        await _cleanup(tag, ids)


# ---------------------------------------------------------------- C2

async def test_c182_bukti_sesi_mensyaratkan_handler_mulai():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    ids = await _seed(tag)
    now = datetime.now(UTC)
    try:
        async with SessionLocal() as db:
            assessor = await _make_job(db, ids, "sync_unconfigured", {})
            assessor_id = assessor.id

            async def evidence():
                return await job_repo.exists_cli_job_finished_since(
                    db, ids.olt_id, assessor_id, now - timedelta(hours=1))

            # Failed galat tak terduga TANPA handler mulai: bukan bukti.
            pre = Job(job_type="authorize_onu", olt_id=ids.olt_id,
                      status="failed", error_code="RuntimeError",
                      finished_at=now, run_after=now,
                      created_by=ids.admin_id)
            db.add(pre)
            await db.commit()
            assert await evidence() is False

            # Failed yang sama DENGAN handler mulai: bukti sah.
            pre.handler_started_at = now
            await db.commit()
            assert await evidence() is True

            # Cancelled klaim pra-handler (started_at terisi,
            # handler belum mulai): bukan bukti.
            await db.execute(delete(Job).where(Job.id == pre.id))
            cancelled = Job(job_type="sync_unconfigured",
                            olt_id=ids.olt_id, status="cancelled",
                            started_at=now, finished_at=now,
                            run_after=now, created_by=ids.admin_id)
            db.add(cancelled)
            await db.commit()
            assert await evidence() is False

            cancelled.handler_started_at = now
            await db.commit()
            assert await evidence() is True
    finally:
        await _cleanup(tag, ids)


# ---------------------------------------------------------------- C3

async def test_c182_jendela_zombie_menahan_probe_community(monkeypatch):
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    ids = await _seed(tag)
    try:
        sentinel = object()

        async def _locked(db, body, user, host):
            return sentinel

        monkeypatch.setattr(
            olt_service, "_probe_snmp_community_locked", _locked)
        from app.schemas.olt import SnmpCommunityProbeRequest

        body = SnmpCommunityProbeRequest(
            host="192.0.2.182", cli_username="x", cli_password="y",
            cli_protocol="ssh", cli_port=ids.cli_port, snmp_port=1161,
            vendor="zte", model="C320", snmp_version="2c")
        async with SessionLocal() as db:
            admin = await db.get(User, ids.admin_id)
            # Tanpa zombie: probe lolos ke tahap terkunci.
            assert await olt_service.probe_snmp_community(
                db, body, admin) is sentinel
            # Job tulis baru timeout: probe ditolak sebelum CLI.
            zombie = Job(job_type="authorize_onu", olt_id=ids.olt_id,
                         status="failed", error_code="JobTimeoutError",
                         run_after=datetime.now(UTC),
                         created_by=ids.admin_id)
            db.add(zombie)
            await db.commit()
            assert await job_repo.timeout_zombie_write_active(
                db, olt_id=ids.olt_id) is True
            with pytest.raises(ConflictError):
                await olt_service.probe_snmp_community(db, body, admin)
            # Jendela lewat: probe lolos lagi.
            # Jendela zombie kini 300 detik berjangkar finished_at
            # untuk failed (putaran 260): mundurkan keduanya.
            await db.execute(update(Job).where(Job.id == zombie.id).values(
                updated_at=datetime.now(UTC) - timedelta(seconds=301),
                finished_at=datetime.now(UTC) - timedelta(seconds=301)))
            await db.commit()
            assert await job_repo.timeout_zombie_write_active(
                db, olt_id=ids.olt_id) is False
            assert await olt_service.probe_snmp_community(
                db, body, admin) is sentinel
            # Job baca timeout bukan zombie tulis.
            await db.execute(update(Job).where(Job.id == zombie.id).values(
                job_type="sync_unconfigured",
                updated_at=datetime.now(UTC)))
            await db.commit()
            assert await job_repo.timeout_zombie_write_active(
                db, olt_id=ids.olt_id) is False
    finally:
        await _cleanup(tag, ids)


# ---------------------------------------------------------------- D1

async def test_d182_persist_running_raw_command_teredaksi():
    from app.drivers.zte_c320 import ZteC320Driver

    driver = ZteC320Driver(
        host="192.0.2.1", cli_username="x", cli_password="y",
        cli_protocol="ssh", cli_port=22, snmp_community="c",
        snmp_port=161)

    async def _fake_write(cli):
        return "Writing configuration into flash....[OK]", None

    driver._run_write = _fake_write
    result = await driver._persist_running(
        None, "", "sesuai",
        command_prefix="pppoe 1 nat enable user u1 password rahasia182")
    assert result.success is True
    assert "rahasia182" not in result.raw_command
    assert "<REDACTED>" in result.raw_command
    assert result.raw_command.endswith("write")
