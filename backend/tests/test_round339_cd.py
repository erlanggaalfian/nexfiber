"""Putaran 339 lapis C/D: cross-join helper bersarang gerbang
FIFO (sisa 336 nomor 1) dan kopula prosa has been set to /
changed to pada redact_secrets (sisa 336 nomor 2).
"""
from datetime import UTC, datetime

import pytest

from app.drivers.errors import redact_secrets


async def _db_up_339():
    from sqlalchemy import text

    from app.core.db import engine

    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


# ---------------------------------------------------------------- C339-1

@pytest.mark.asyncio
async def test_c339_1_fifo_helper_bersarang_tidak_cross_join_jobs():
    # Helper _mgmt_vlan_target/_wan_number_target lama adalah
    # exists bersarang yang merujuk payload kandidat (Job):
    # rujukan itu tidak terkorelasi sehingga subquery-nya
    # cross-join semua baris jobs. Job lama yang sudah selesai
    # dengan payload vlan_db_id menunjuk VLAN manajemen (atau
    # nomor WAN yang cocok) ikut menahan kandidat yang target
    # sebenarnya bukan manajemen / nomornya beda, selama job
    # per-ONU yang lebih tua masih pending tertunda.
    import uuid
    from datetime import timedelta

    from conftest import (
        park_foreign_pending_jobs,
        purge_test_graph,
        unpark_pending_jobs,
    )

    from app.core.db import SessionLocal, engine
    from app.core.security import encrypt_secret
    from app.models.job import Job
    from app.models.olt import Olt, PonPort
    from app.models.onu import Onu
    from app.models.user import User
    from app.models.vlan import Vlan
    from app.repositories import job_repo

    if not await _db_up_339():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    now = datetime.now(UTC)
    future = now + timedelta(minutes=5)
    past = now - timedelta(minutes=1)
    ids = {}
    parked = []
    try:
        async with SessionLocal() as db:
            user = User(username=f"f339_{tag}", full_name="f",
                        password_hash="x", role="admin")
            db.add(user)
            await db.flush()
            olt = Olt(name=f"f339_{tag}", host="192.0.2.63",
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
            onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                      serial_number=f"F{tag}1", status="online",
                      config_state="success")
            mgmt = Vlan(olt_id=olt.id, vlan_id=100,
                        name=f"mgmt-{tag}", type="management")
            inet = Vlan(olt_id=olt.id, vlan_id=200,
                        name=f"inet-{tag}", type="internet")
            wan999 = Vlan(olt_id=olt.id, vlan_id=999,
                          name=f"wan-{tag}", type="internet")
            db.add_all([onu, mgmt, inet, wan999])
            await db.flush()
            ids = {"user": user.id, "olt": olt.id, "onu": onu.id,
                   "mgmt": mgmt.id, "inet": inet.id,
                   "wan999": wan999.id}

            def job(job_type, onu_id, payload, run_after,
                    status="pending"):
                return Job(job_type=job_type, olt_id=ids["olt"],
                           onu_id=onu_id, status=status,
                           payload=payload, priority=100,
                           run_after=run_after)

            async def claim_expect(keep_ids, expect_id):
                nonlocal parked
                await unpark_pending_jobs(parked)
                parked = await park_foreign_pending_jobs(set(keep_ids))
                async with SessionLocal() as db2:
                    claimed = await job_repo.claim_next(db2, "uji-339c1")
                    if expect_id is None:
                        assert claimed is None \
                            or claimed.id not in keep_ids
                    else:
                        assert claimed is not None \
                            and claimed.id == expect_id
                    await db2.rollback()

            async def finish(job_id):
                async with SessionLocal() as db2:
                    row = await db2.get(Job, job_id)
                    row.status = "success"
                    row.finished_at = datetime.now(UTC)
                    await db2.commit()

            # Racun cross-join: job selesai yang payloadnya
            # menunjuk VLAN manajemen dan VLAN nomor 999.
            poison1 = job("create_vlan", None,
                          {"vlan_db_id": ids["mgmt"]}, past, "success")
            poison2 = job("create_vlan", None,
                          {"vlan_db_id": ids["wan999"]}, past, "success")
            db.add_all([poison1, poison2])
            await db.commit()

            # Skenario 1: authorize lama tertunda, kandidat
            # create_vlan internet (bukan manajemen) bebas.
            auth_old = job("authorize_onu", ids["onu"], {}, future)
            cand_inet = job("create_vlan", None,
                            {"vlan_db_id": ids["inet"]}, past)
            db.add_all([auth_old, cand_inet])
            await db.commit()
            await claim_expect([auth_old.id, cand_inet.id], cand_inet.id)
            await finish(cand_inet.id)
            await finish(auth_old.id)

            # Skenario 2 (pin positif): kandidat create_vlan
            # manajemen tetap tertahan authorize lama.
            auth_old2 = job("authorize_onu", ids["onu"], {}, future)
            cand_mgmt = job("create_vlan", None,
                            {"vlan_db_id": ids["mgmt"]}, past)
            db.add_all([auth_old2, cand_mgmt])
            await db.commit()
            await claim_expect([auth_old2.id, cand_mgmt.id], None)
            await finish(auth_old2.id)
            await claim_expect([auth_old2.id, cand_mgmt.id],
                               cand_mgmt.id)
            await finish(cand_mgmt.id)

            # Skenario 3: onu_mode lama wan_vlan 999 tertunda,
            # kandidat create_vlan nomor 200 bebas walau ada
            # job selesai berpayload baris VLAN 999.
            mode_old = job("onu_mode", ids["onu"],
                           {"wan_vlan": 999}, future)
            cand200 = job("create_vlan", None,
                          {"vlan_db_id": ids["inet"]}, past)
            db.add_all([mode_old, cand200])
            await db.commit()
            await claim_expect([mode_old.id, cand200.id], cand200.id)
            await finish(cand200.id)
            await finish(mode_old.id)

            # Skenario 4 (pin positif wan): kandidat baris
            # VLAN 999 tetap tertahan onu_mode wan 999 lama.
            mode_old2 = job("onu_mode", ids["onu"],
                            {"wan_vlan": 999}, future)
            cand999 = job("create_vlan", None,
                          {"vlan_db_id": ids["wan999"]}, past)
            db.add_all([mode_old2, cand999])
            await db.commit()
            await claim_expect([mode_old2.id, cand999.id], None)
            await finish(mode_old2.id)
            await claim_expect([mode_old2.id, cand999.id], cand999.id)
            await finish(cand999.id)
            # Skenario 5: job ACS generic lama target VLANID
            # 999 tertunda, kandidat baris VLAN 200 bebas
            # walau racun payload VLAN 999 ada (cabang
            # cross_acs_vlan join langsung yang sama).
            acs_payload = {"section": "generic", "items": [
                {"path": "WAN.VLANID", "value": 999}]}
            acs_old = job("tr069_set_params", ids["onu"],
                          dict(acs_payload), future)
            cand_acs200 = job("create_vlan", None,
                              {"vlan_db_id": ids["inet"]}, past)
            db.add_all([acs_old, cand_acs200])
            await db.commit()
            await claim_expect([acs_old.id, cand_acs200.id],
                               cand_acs200.id)
            await finish(cand_acs200.id)
            await finish(acs_old.id)

            # Skenario 6 (pin positif ACS): kandidat baris
            # VLAN 999 tetap tertahan job ACS generic lama.
            acs_old2 = job("tr069_set_params", ids["onu"],
                           dict(acs_payload), future)
            cand_acs999 = job("create_vlan", None,
                              {"vlan_db_id": ids["wan999"]}, past)
            db.add_all([acs_old2, cand_acs999])
            await db.commit()
            await claim_expect([acs_old2.id, cand_acs999.id], None)
            await finish(acs_old2.id)
            await claim_expect([acs_old2.id, cand_acs999.id],
                               cand_acs999.id)
            await finish(cand_acs999.id)

    finally:
        if ids:
            await purge_test_graph(olt_ids=[ids["olt"]],
                                   user_ids=[ids["user"]])
        await unpark_pending_jobs(parked)
        await engine.dispose()


# ---------------------------------------------------------------- D339-1

def test_d339_1_kopula_has_been_changed_to_tidak_bocor():
    # Sisa 336 nomor 2: frasa has/have been set to dan
    # changed to di antara kata kunci dan nilai sebelumnya
    # teredaksi sebagian dan nilai aslinya lolos utuh.
    for text in (
            "password has been set to S3CRET",
            "password have been set to S3CRET",
            "password has been changed to S3CRET",
            "password changed to S3CRET",
            "password was changed to S3CRET",
            "password is now S3CRET",
            "otp_code has been set to 123456",
            "session_id changed to S3CRET",
            "credentials have been changed to S3CRET",
            "credential changed to S3CRET",
            "psk has been set to S3CRET",
            "key changed to S3CRET",
    ):
        out = redact_secrets(text)
        assert "S3CRET" not in out and "123456" not in out, text
        assert "<REDACTED>" in out, text


def test_d339_1_prosa_tanpa_nilai_tetap_utuh():
    assert redact_secrets("credentials expired") == \
        "credentials expired"
    assert redact_secrets("session timeout") == "session timeout"
    # Kata berawalan kopula tetap nilai, bukan awalan.
    assert redact_secrets("password changedx tetap") == \
        "password <REDACTED> tetap"
    assert redact_secrets("password nowhere tetap") == \
        "password <REDACTED> tetap"
