"""Putaran 327 lapis C: gerbang FIFO lintas level menilai
target VLAN job ACS tr069_set_params, dan commit sukses
_record ter-fencing token klaim seperti jalur gagalnya.
"""
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.core.exceptions import DriverError
from app.drivers.types import DriverResult
from app.services import onu_service, vlan_service


async def _db_up_327():
    from sqlalchemy import text

    from app.core.db import engine

    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


# ---------------------------------------------------------------- C327-1

def test_c327_1_sql_fifo_menilai_target_vlan_acs():
    from app.repositories import job_repo

    cond = job_repo._fifo_gate_condition()
    sql = str(cond.compile(compile_kwargs={"literal_binds": True}))
    assert "tr069_set_params" in sql
    assert "wan_vlan" in sql
    assert "VLANID" in sql
    assert "X_HW_VLAN" in sql
    assert "wan_mode" in sql


@pytest.mark.asyncio
async def test_c327_1_fifo_acs_vlan_dua_arah():
    import uuid
    from datetime import timedelta

    from conftest import park_foreign_pending_jobs, purge_test_graph, unpark_pending_jobs

    from app.core.db import SessionLocal, engine
    from app.core.security import encrypt_secret
    from app.models.job import Job
    from app.models.olt import Olt, PonPort
    from app.models.onu import Onu
    from app.models.user import User
    from app.models.vlan import Vlan
    from app.repositories import job_repo

    if not await _db_up_327():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    now = datetime.now(UTC)
    future = now + timedelta(minutes=5)
    past = now - timedelta(minutes=1)
    ids = {}
    parked = []
    try:
        async with SessionLocal() as db:
            user = User(username=f"f327_{tag}", full_name="f",
                        password_hash="x", role="admin")
            db.add(user)
            await db.flush()
            olt = Olt(name=f"f327_{tag}", host="192.0.2.60",
                      vendor="zte", model="C320", cli_username="x",
                      cli_password_enc=encrypt_secret("x"),
                      snmp_community_enc=encrypt_secret("x"),
                      owner_id=user.id, pon_port_count=8,
                      cli_port=33000 + int(tag, 16) % 9000)
            db.add(olt)
            await db.flush()
            pon = PonPort(olt_id=olt.id, slot=1, port=1)
            db.add(pon)
            await db.flush()
            v200 = Vlan(olt_id=olt.id, vlan_id=200, name=f"a{tag}")
            v201 = Vlan(olt_id=olt.id, vlan_id=201, name=f"b{tag}")
            db.add_all([v200, v201])
            await db.flush()
            onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                      serial_number=f"F{tag}1", status="online",
                      config_state="success", vlan_id=v200.id)
            db.add(onu)
            await db.flush()
            ids = {"user": user.id, "olt": olt.id, "onu": onu.id,
                   "v200": v200.id, "v201": v201.id}

            def acs(payload, run_after):
                return Job(job_type="tr069_set_params", olt_id=olt.id,
                           onu_id=onu.id, status="pending",
                           payload=payload, priority=100,
                           run_after=run_after)

            def level(job_type, vlan_db_id, run_after):
                return Job(job_type=job_type, olt_id=olt.id,
                           onu_id=None, status="pending",
                           payload={"vlan_db_id": vlan_db_id},
                           priority=100, run_after=run_after)

            acs_old = acs({"section": "wan_mode",
                           "fields": {"wan_vlan": 200}}, future)
            del_new = level("delete_vlan", v200.id, past)
            db.add_all([acs_old, del_new])
            await db.commit()
            ids["acs_old"], ids["del_new"] = acs_old.id, del_new.id
        parked = await park_foreign_pending_jobs(
            {ids["acs_old"], ids["del_new"]})
        # Job ACS lama bertarget VLAN 200 menahan delete_vlan baru.
        async with SessionLocal() as db:
            claimed = await job_repo.claim_next(db, "uji-327c1")
            assert claimed is None or claimed.id != ids["del_new"]
            await db.rollback()
        async with SessionLocal() as db:
            old = await db.get(Job, ids["acs_old"])
            old.status = "success"
            old.finished_at = datetime.now(UTC)
            await db.commit()
        async with SessionLocal() as db:
            claimed = await job_repo.claim_next(db, "uji-327c1")
            assert claimed is not None and claimed.id == ids["del_new"]
            await db.rollback()

        # Arah sebaliknya: create_vlan lama menahan kandidat ACS
        # section ppp dengan fields.vlan string numerik.
        async with SessionLocal() as db:
            done = await db.get(Job, ids["del_new"])
            done.status = "success"
            done.finished_at = datetime.now(UTC)
            create_old = Job(job_type="create_vlan", olt_id=ids["olt"],
                             onu_id=None, status="pending",
                             payload={"vlan_db_id": ids["v200"]},
                             priority=100, run_after=future)
            acs_new = Job(job_type="tr069_set_params", olt_id=ids["olt"],
                          onu_id=ids["onu"], status="pending",
                          payload={"section": "ppp",
                                   "fields": {"vlan": "200"}},
                          priority=100, run_after=past)
            db.add_all([create_old, acs_new])
            await db.commit()
            ids["create_old"], ids["acs_new"] = create_old.id, acs_new.id
        await unpark_pending_jobs(parked)
        parked = await park_foreign_pending_jobs(
            {ids["create_old"], ids["acs_new"]})
        async with SessionLocal() as db:
            claimed = await job_repo.claim_next(db, "uji-327c1")
            assert claimed is None or claimed.id != ids["acs_new"]
            await db.rollback()
        async with SessionLocal() as db:
            old = await db.get(Job, ids["create_old"])
            old.status = "success"
            old.finished_at = datetime.now(UTC)
            await db.commit()
        async with SessionLocal() as db:
            claimed = await job_repo.claim_next(db, "uji-327c1")
            assert claimed is not None and claimed.id == ids["acs_new"]
            await db.rollback()

        # Generic X_HW_VLAN menahan delete_vlan nomor yang sama.
        async with SessionLocal() as db:
            done = await db.get(Job, ids["acs_new"])
            done.status = "success"
            done.finished_at = datetime.now(UTC)
            generic_old = Job(
                job_type="tr069_set_params", olt_id=ids["olt"],
                onu_id=ids["onu"], status="pending",
                payload={"section": "generic", "items": [{
                    "path": "InternetGatewayDevice.WANDevice.1."
                            "WANConnectionDevice.1.WANIPConnection.1."
                            "X_HW_VLAN",
                    "value": 201}]},
                priority=100, run_after=future)
            del201 = Job(job_type="delete_vlan", olt_id=ids["olt"],
                         onu_id=None, status="pending",
                         payload={"vlan_db_id": ids["v201"]},
                         priority=100, run_after=past)
            db.add_all([generic_old, del201])
            await db.commit()
            ids["generic_old"], ids["del201"] = generic_old.id, del201.id
        await unpark_pending_jobs(parked)
        parked = await park_foreign_pending_jobs(
            {ids["generic_old"], ids["del201"]})
        async with SessionLocal() as db:
            claimed = await job_repo.claim_next(db, "uji-327c1")
            assert claimed is None or claimed.id != ids["del201"]
            await db.rollback()
        async with SessionLocal() as db:
            old = await db.get(Job, ids["generic_old"])
            old.status = "success"
            old.finished_at = datetime.now(UTC)
            await db.commit()
        async with SessionLocal() as db:
            claimed = await job_repo.claim_next(db, "uji-327c1")
            assert claimed is not None and claimed.id == ids["del201"]
            await db.rollback()

        # Section tanpa target VLAN tidak menahan, dan payload
        # korup tidak meledakkan query klaim.
        async with SessionLocal() as db:
            done = await db.get(Job, ids["del201"])
            done.status = "success"
            done.finished_at = datetime.now(UTC)
            security_old = Job(
                job_type="tr069_set_params", olt_id=ids["olt"],
                onu_id=ids["onu"], status="pending",
                payload={"section": "security", "fields": {}},
                priority=100, run_after=future)
            ports_new = Job(job_type="set_vlan_ports", olt_id=ids["olt"],
                            onu_id=None, status="pending",
                            payload={"vlan_db_id": ids["v200"]},
                            priority=100, run_after=past)
            db.add_all([security_old, ports_new])
            await db.commit()
            ids["ports_new"] = ports_new.id
            ids["security_old"] = security_old.id
            keep = {security_old.id, ports_new.id}
        await unpark_pending_jobs(parked)
        parked = await park_foreign_pending_jobs(keep)
        async with SessionLocal() as db:
            claimed = await job_repo.claim_next(db, "uji-327c1")
            assert claimed is not None and claimed.id == ids["ports_new"]
            await db.rollback()
        # Payload korup dinilai sesudah job security selesai
        # (indeks anti tumpuk melarang dua set-params aktif
        # per ONU): klaim tetap jalan tanpa meledak.
        async with SessionLocal() as db:
            old = await db.get(Job, ids["security_old"])
            old.status = "success"
            old.finished_at = datetime.now(UTC)
            corrupt_old = Job(
                job_type="tr069_set_params", olt_id=ids["olt"],
                onu_id=ids["onu"], status="pending",
                payload={"section": "ip", "fields": {"vlan": "abc"}},
                priority=100, run_after=future)
            db.add(corrupt_old)
            await db.commit()
            keep = {corrupt_old.id, ids["ports_new"]}
        await unpark_pending_jobs(parked)
        parked = await park_foreign_pending_jobs(keep)
        async with SessionLocal() as db:
            claimed = await job_repo.claim_next(db, "uji-327c1")
            assert claimed is not None and claimed.id == ids["ports_new"]
            await db.rollback()
    finally:
        if ids:
            await purge_test_graph(olt_ids=[ids["olt"]],
                                   user_ids=[ids["user"]])
        await unpark_pending_jobs(parked)
        await engine.dispose()


# ---------------------------------------------------------------- C327-2

class _RecordDb:
    def __init__(self):
        self.rollbacks = 0
        self.commits = 0

    async def rollback(self):
        self.rollbacks += 1

    async def commit(self):
        self.commits += 1


def _ok_result():
    return DriverResult(success=True, raw_command="cmd",
                        raw_output="out", message="ok")


def _job():
    return SimpleNamespace(
        id=7, created_by=1, job_type="authorize_onu",
        started_at=datetime(2026, 12, 12, tzinfo=UTC))


@pytest.mark.asyncio
async def test_c327_2_record_sukses_zombie_berhenti(monkeypatch):
    logs = []

    async def fake_owned(_db, _job_id, _token):
        return False

    async def fake_log(_db, **kw):
        logs.append(kw)

    monkeypatch.setattr(onu_service.job_repo, "claim_owned", fake_owned)
    monkeypatch.setattr(onu_service, "log_activity", fake_log)
    db = _RecordDb()
    onu = SimpleNamespace(id=5, olt_id=2, config_state="configuring")
    with pytest.raises(DriverError):
        await onu_service._record(db, _job(), onu, "onu.authorize",
                                  _ok_result())
    # Mutasi sukses tidak ditulis zombie; log pertukaran tetap
    # disimpan sebagai sukses karena pertukarannya memang terjadi.
    assert onu.config_state == "configuring"
    assert db.rollbacks == 1 and db.commits == 1
    assert len(logs) == 1 and logs[0]["success"] is True


@pytest.mark.asyncio
async def test_c327_2_record_sukses_pemilik_lanjut(monkeypatch):
    logs = []

    async def fake_owned(_db, _job_id, _token):
        return True

    async def fake_log(_db, **kw):
        logs.append(kw)

    monkeypatch.setattr(onu_service.job_repo, "claim_owned", fake_owned)
    monkeypatch.setattr(onu_service, "log_activity", fake_log)
    db = _RecordDb()
    onu = SimpleNamespace(id=5, olt_id=2, config_state="configuring")
    await onu_service._record(db, _job(), onu, "onu.authorize",
                              _ok_result())
    assert db.rollbacks == 0 and db.commits == 0
    assert len(logs) == 1 and logs[0]["success"] is True


@pytest.mark.asyncio
async def test_c327_2_record_vlan_sukses_zombie_berhenti(monkeypatch):
    logs = []

    async def fake_owned(_db, _job_id, _token):
        return False

    async def fake_log(_db, **kw):
        logs.append(kw)

    monkeypatch.setattr(vlan_service.job_repo, "claim_owned", fake_owned)
    monkeypatch.setattr(vlan_service, "log_activity", fake_log)
    db = _RecordDb()
    vlan = SimpleNamespace(id=3, olt_id=2, is_active=False)
    job = SimpleNamespace(
        id=8, created_by=1, job_type="create_vlan",
        started_at=datetime(2026, 12, 12, tzinfo=UTC), result=None)
    with pytest.raises(DriverError):
        await vlan_service._record(db, job, vlan, "vlan.push_create",
                                   _ok_result())
    assert vlan.is_active is False
    assert db.rollbacks == 1 and db.commits == 1
    assert len(logs) == 1 and logs[0]["success"] is True


def test_c327_2_commit_authorize_dan_rantai_terfencing():
    import inspect

    src = inspect.getsource(onu_service.authorize_onu)
    fence = src.index("_log_exchange_and_stop_zombie(\n            db, job, onu, \"onu.authorize\", result)")
    commit = src.index("await db.commit()", fence)
    assert fence < commit
    chain = src.index("await _require_claim_owned(db, job)", commit)
    enqueue = src.index("enqueue_onu_job_by_id", chain)
    assert chain < enqueue
