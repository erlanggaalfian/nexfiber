"""Putaran 330 lapis C/D: gerbang FIFO delete_vlan menilai
rujukan baris ONU, tipe max_attempts dinilai sebelum pemaksaan
sekali-percobaan, dan redaksi rahasia menutup kopula prosa.
"""
from datetime import UTC, datetime

import pytest

from app.core.exceptions import ValidationAppError
from app.drivers.errors import redact_secrets
from app.services.job_service import _validate_enqueue


async def _db_up_330():
    from sqlalchemy import text

    from app.core.db import engine

    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


# ---------------------------------------------------------------- C330-1

def test_c330_1_sql_fifo_menilai_rujukan_baris_delete_vlan():
    from app.repositories import job_repo

    cond = job_repo._fifo_gate_condition()
    sql = str(cond.compile(compile_kwargs={"literal_binds": True}))
    assert "delete_vlan" in sql
    assert "service_vlan_ids" in sql
    assert "wan_vlan" in sql


@pytest.mark.asyncio
async def test_c330_1_fifo_delete_vlan_dua_arah():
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

    if not await _db_up_330():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    now = datetime.now(UTC)
    future = now + timedelta(minutes=5)
    past = now - timedelta(minutes=1)
    ids = {}
    parked = []
    try:
        async with SessionLocal() as db:
            user = User(username=f"f330_{tag}", full_name="f",
                        password_hash="x", role="admin")
            db.add(user)
            await db.flush()
            olt = Olt(name=f"f330_{tag}", host="192.0.2.61",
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
            # ONU merujuk VLAN 200 lewat FK primer dan VLAN 201
            # lewat nomor layanan (service_vlan_ids).
            onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                      serial_number=f"F{tag}1", status="online",
                      config_state="success", vlan_id=v200.id,
                      service_vlan_ids=[200, 201])
            db.add(onu)
            await db.flush()
            ids = {"user": user.id, "olt": olt.id, "onu": onu.id,
                   "v200": v200.id, "v201": v201.id}

            def onu_job(job_type, run_after, payload=None):
                return Job(job_type=job_type, olt_id=olt.id,
                           onu_id=onu.id, status="pending",
                           payload=payload or {}, priority=100,
                           run_after=run_after)

            def del_vlan(vlan_db_id, run_after):
                return Job(job_type="delete_vlan", olt_id=olt.id,
                           onu_id=None, status="pending",
                           payload={"vlan_db_id": vlan_db_id},
                           priority=100, run_after=run_after)

            # delete_onu lama yang tertunda menahan delete_vlan
            # baru atas VLAN primer ONU itu: tanpa gerbang,
            # delete_vlan menyalip lalu gagal permanen di
            # recheck pemakaian padahal delete_onu akan
            # membebaskan rujukannya.
            del_onu_old = onu_job("delete_onu", future,
                                  {"confirm": True})
            del_vlan_new = del_vlan(v200.id, past)
            db.add_all([del_onu_old, del_vlan_new])
            await db.commit()
            ids["del_onu_old"] = del_onu_old.id
            ids["del_vlan_new"] = del_vlan_new.id
        parked = await park_foreign_pending_jobs(
            {ids["del_onu_old"], ids["del_vlan_new"]})
        async with SessionLocal() as db:
            claimed = await job_repo.claim_next(db, "uji-330c1")
            assert claimed is None or claimed.id != ids["del_vlan_new"]
            await db.rollback()
        async with SessionLocal() as db:
            old = await db.get(Job, ids["del_onu_old"])
            old.status = "success"
            old.finished_at = datetime.now(UTC)
            await db.commit()
        async with SessionLocal() as db:
            claimed = await job_repo.claim_next(db, "uji-330c1")
            assert claimed is not None and claimed.id == ids["del_vlan_new"]
            await db.rollback()

        # Rujukan nomor layanan ikut menahan: set_onu_vlan lama
        # (target tujuan VLAN lain) menahan delete_vlan atas
        # VLAN 201 yang dirujuk service_vlan_ids baris ONU.
        async with SessionLocal() as db:
            done = await db.get(Job, ids["del_vlan_new"])
            done.status = "success"
            done.finished_at = datetime.now(UTC)
            set_old = Job(job_type="set_onu_vlan", olt_id=ids["olt"],
                          onu_id=ids["onu"], status="pending",
                          payload={"vlan_id": ids["v200"]},
                          priority=100, run_after=future)
            del201_new = Job(job_type="delete_vlan", olt_id=ids["olt"],
                             onu_id=None, status="pending",
                             payload={"vlan_db_id": ids["v201"]},
                             priority=100, run_after=past)
            db.add_all([set_old, del201_new])
            await db.commit()
            ids["set_old"] = set_old.id
            ids["del201_new"] = del201_new.id
        await unpark_pending_jobs(parked)
        parked = await park_foreign_pending_jobs(
            {ids["set_old"], ids["del201_new"]})
        async with SessionLocal() as db:
            claimed = await job_repo.claim_next(db, "uji-330c1")
            assert claimed is None or claimed.id != ids["del201_new"]
            await db.rollback()
        async with SessionLocal() as db:
            old = await db.get(Job, ids["set_old"])
            old.status = "success"
            old.finished_at = datetime.now(UTC)
            await db.commit()
        async with SessionLocal() as db:
            claimed = await job_repo.claim_next(db, "uji-330c1")
            assert claimed is not None and claimed.id == ids["del201_new"]
            await db.rollback()

        # Arah sebaliknya: delete_vlan lama menahan kandidat
        # per-ONU yang barisnya merujuk VLAN itu, supaya urutan
        # maksud operator utuh.
        async with SessionLocal() as db:
            done = await db.get(Job, ids["del201_new"])
            done.status = "success"
            done.finished_at = datetime.now(UTC)
            del_old = Job(job_type="delete_vlan", olt_id=ids["olt"],
                          onu_id=None, status="pending",
                          payload={"vlan_db_id": ids["v200"]},
                          priority=100, run_after=future)
            reboot_new = Job(job_type="reboot_onu", olt_id=ids["olt"],
                             onu_id=ids["onu"], status="pending",
                             payload={"confirm": True},
                             priority=100, run_after=past)
            db.add_all([del_old, reboot_new])
            await db.commit()
            ids["del_old"] = del_old.id
            ids["reboot_new"] = reboot_new.id
        await unpark_pending_jobs(parked)
        parked = await park_foreign_pending_jobs(
            {ids["del_old"], ids["reboot_new"]})
        async with SessionLocal() as db:
            claimed = await job_repo.claim_next(db, "uji-330c1")
            assert claimed is None or claimed.id != ids["reboot_new"]
            await db.rollback()
        async with SessionLocal() as db:
            old = await db.get(Job, ids["del_old"])
            old.status = "success"
            old.finished_at = datetime.now(UTC)
            await db.commit()
        async with SessionLocal() as db:
            claimed = await job_repo.claim_next(db, "uji-330c1")
            assert claimed is not None and claimed.id == ids["reboot_new"]
            await db.rollback()

        # ONU yang tidak merujuk VLAN kandidat tidak menahan:
        # delete_vlan atas VLAN tanpa rujukan baris ONU mana pun
        # tetap terklaim selagi delete_onu lama tertunda.
        async with SessionLocal() as db:
            done = await db.get(Job, ids["reboot_new"])
            done.status = "success"
            done.finished_at = datetime.now(UTC)
            v202 = Vlan(olt_id=ids["olt"], vlan_id=202, name=f"c{tag}")
            db.add(v202)
            await db.flush()
            del_onu_old2 = Job(job_type="delete_onu", olt_id=ids["olt"],
                               onu_id=ids["onu"], status="pending",
                               payload={"confirm": True},
                               priority=100, run_after=future)
            del202_new = Job(job_type="delete_vlan", olt_id=ids["olt"],
                             onu_id=None, status="pending",
                             payload={"vlan_db_id": v202.id},
                             priority=100, run_after=past)
            db.add_all([del_onu_old2, del202_new])
            await db.commit()
            ids["del202_new"] = del202_new.id
            keep = {del_onu_old2.id, del202_new.id}
        await unpark_pending_jobs(parked)
        parked = await park_foreign_pending_jobs(keep)
        async with SessionLocal() as db:
            claimed = await job_repo.claim_next(db, "uji-330c1")
            assert claimed is not None and claimed.id == ids["del202_new"]
            await db.rollback()
    finally:
        if ids:
            await purge_test_graph(olt_ids=[ids["olt"]],
                                   user_ids=[ids["user"]])
        await unpark_pending_jobs(parked)
        await engine.dispose()


# ---------------------------------------------------------------- C330-2

def test_c330_2_tipe_max_attempts_dinilai_sebelum_pemaksaan():
    # Tipe rusak untuk job sekali-percobaan ditolak 422 seperti
    # tipe lain, bukan ditimpa diam-diam menjadi 1.
    for bad in ("3", 3.0, True, None):
        with pytest.raises(ValidationAppError):
            _validate_enqueue("reboot_onu", 1, 100, bad)
        with pytest.raises(ValidationAppError):
            _validate_enqueue("restore_factory", 1, 100, bad)
    # Nilai int sah tetap dipaksa satu percobaan.
    assert _validate_enqueue("reboot_onu", 1, 100, 3) == 1
    assert _validate_enqueue("tr069_factory_reset", 1, 100, 5) == 1
    # Tipe non-sekali-percobaan tidak berubah perilakunya.
    assert _validate_enqueue("sync_unconfigured", 1, 100, 3) == 3
    with pytest.raises(ValidationAppError):
        _validate_enqueue("sync_unconfigured", 1, 100, "3")


# ---------------------------------------------------------------- D330-1

def test_d330_1_kopula_prosa_tidak_membocorkan_nilai():
    assert redact_secrets("description password is hunter2") == \
        "description password <REDACTED>"
    assert redact_secrets("password adalah S3CRET") == \
        "password <REDACTED>"
    assert redact_secrets("the token is: S3CRET") == \
        "the token <REDACTED>"
    assert redact_secrets("password: is S3CRET") == \
        "password <REDACTED>"


def test_d330_1_kopula_tidak_menelan_kata_biasa():
    # Kata berawalan "is" adalah nilai, bukan kopula.
    assert redact_secrets("password island123") == \
        "password <REDACTED>"
    # Kopula di akhir baris tanpa nilai: kopula itu sendiri
    # teredaksi (backtrack awalan), bukan lolos polos.
    assert redact_secrets("password is") == "password <REDACTED>"
    # Pengecualian bentuk perangkat "key default" utuh.
    assert redact_secrets("key default") == "key default"
    # Bentuk perintah sah tidak berubah.
    assert redact_secrets(
        "pppoe 1 nat enable user bob password S3CRET") == \
        "pppoe 1 nat enable user bob password <REDACTED>"
