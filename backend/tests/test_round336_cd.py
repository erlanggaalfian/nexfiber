"""Putaran 336 lapis C/D: FIFO push_speed_profile melawan
_mgmt_profile onu_mgmt_ip, konflik dhcp-enable enable/disable
pada parse_ip_host_value, dan kopula prosa lanjutan
redact_secrets (sisa tercatat putaran 333).
"""
from datetime import UTC, datetime

import pytest

from app.drivers.errors import redact_secrets
from app.drivers.onu_report import parse_ip_host_value


async def _db_up_336():
    from sqlalchemy import text

    from app.core.db import engine

    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


# ---------------------------------------------------------------- C336-1

@pytest.mark.asyncio
async def test_c336_1_fifo_push_speed_profile_melawan_onu_mgmt_ip():
    import uuid
    from datetime import timedelta

    from conftest import park_foreign_pending_jobs, purge_test_graph, unpark_pending_jobs

    from app.core.db import SessionLocal, engine
    from app.core.security import encrypt_secret
    from app.models.job import Job
    from app.models.olt import Olt, PonPort
    from app.models.onu import Onu
    from app.models.speed_profile import SpeedProfile
    from app.models.user import User
    from app.repositories import job_repo

    if not await _db_up_336():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    now = datetime.now(UTC)
    future = now + timedelta(minutes=5)
    past = now - timedelta(minutes=1)
    ids = {}
    parked = []
    # _mgmt_profile di payload adalah nama PERANGKAT: katalog
    # VOIPMNG-10M-<tag> menunjuk device SMARTOLT-..._UP dan
    # _prepare_mgmt_ip membuang akhiran arahnya (bukti live
    # GBB/TGR 2026-12-11). Gerbang harus menilai nama itu,
    # bukan hanya nama katalog.
    mgmt_device = f"SMARTOLT-VOIPMNG-{tag}"
    mgmt_payload = {"mode": "dhcp", "wan_remote": False,
                    "_mgmt_vlan_number": 100,
                    "_mgmt_profile": mgmt_device}
    try:
        async with SessionLocal() as db:
            user = User(username=f"f336_{tag}", full_name="f",
                        password_hash="x", role="admin")
            db.add(user)
            await db.flush()
            olt = Olt(name=f"f336_{tag}", host="192.0.2.62",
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
            prof = SpeedProfile(
                name=f"VOIPMNG-10M-{tag}", direction="upload",
                speed_kbps=10240, olt_id=olt.id,
                device_profile_id=f"{mgmt_device}_UP", is_active=True)
            lain = SpeedProfile(
                name=f"LAIN-{tag}", direction="upload",
                speed_kbps=10240, olt_id=olt.id,
                device_profile_id=f"LAIN-{tag}_UP", is_active=True)
            db.add_all([onu, prof, lain])
            await db.flush()
            ids = {"user": user.id, "olt": olt.id, "onu": onu.id,
                   "prof": prof.id, "lain": lain.id}

            def push(profile_id, run_after):
                return Job(job_type="push_speed_profile",
                           olt_id=ids["olt"], onu_id=None,
                           status="pending",
                           payload={"speed_profile_id": profile_id},
                           priority=100, run_after=run_after)

            def mgmt(run_after, payload=None):
                return Job(job_type="onu_mgmt_ip", olt_id=ids["olt"],
                           onu_id=ids["onu"], status="pending",
                           payload=payload or dict(mgmt_payload),
                           priority=100, run_after=run_after)

            async def claim_expect(keep_ids, expect_id):
                nonlocal parked
                await unpark_pending_jobs(parked)
                parked = await park_foreign_pending_jobs(set(keep_ids))
                async with SessionLocal() as db:
                    claimed = await job_repo.claim_next(db, "uji-336c1")
                    if expect_id is None:
                        assert claimed is None or claimed.id not in keep_ids
                    else:
                        assert claimed is not None \
                            and claimed.id == expect_id
                    await db.rollback()

            async def finish(job_id):
                async with SessionLocal() as db:
                    job = await db.get(Job, job_id)
                    job.status = "success"
                    job.finished_at = datetime.now(UTC)
                    await db.commit()

            # Arah 1: push profil manajemen lama tertunda,
            # onu_mgmt_ip baru tidak boleh menyalipnya lalu
            # ditolak perangkat karena tcont profile belum ada.
            push_old, mgmt_new = push(ids["prof"], future), mgmt(past)
            db.add_all([push_old, mgmt_new])
            await db.commit()
            keep = [push_old.id, mgmt_new.id]
            await claim_expect(keep, None)
            await finish(push_old.id)
            await claim_expect(keep, mgmt_new.id)
            await finish(mgmt_new.id)

            # Arah 2: onu_mgmt_ip lama tertunda menahan push
            # profil yang sama yang lebih baru (urutan maksud
            # operator utuh kedua arah).
            mgmt_old, push_new = mgmt(future), push(ids["prof"], past)
            db.add_all([mgmt_old, push_new])
            await db.commit()
            keep = [mgmt_old.id, push_new.id]
            await claim_expect(keep, None)
            await finish(mgmt_old.id)
            await claim_expect(keep, push_new.id)
            await finish(push_new.id)

            # Profil lain tidak menahan: push profil tak terkait
            # yang tertunda tidak menggerbang onu_mgmt_ip.
            push_lain, mgmt_bebas = push(ids["lain"], future), mgmt(past)
            db.add_all([push_lain, mgmt_bebas])
            await db.commit()
            keep = [push_lain.id, mgmt_bebas.id]
            await claim_expect(keep, mgmt_bebas.id)
            await finish(mgmt_bebas.id)
            await finish(push_lain.id)

            # Mode inactive tidak membawa _mgmt_profile dan
            # tidak menyasar profil: tidak ikut tertahan push
            # profil manajemen yang tertunda.
            push_old2 = push(ids["prof"], future)
            mgmt_inactive = mgmt(past, {"mode": "inactive"})
            db.add_all([push_old2, mgmt_inactive])
            await db.commit()
            keep = [push_old2.id, mgmt_inactive.id]
            await claim_expect(keep, mgmt_inactive.id)
            await finish(mgmt_inactive.id)
            await finish(push_old2.id)
    finally:
        if ids:
            await purge_test_graph(olt_ids=[ids["olt"]],
                                   user_ids=[ids["user"]])
        await unpark_pending_jobs(parked)
        await engine.dispose()


# ---------------------------------------------------------------- D336-1

def test_d336_1_konflik_dhcp_enable_adalah_unknown():
    # Klaim enable dan disable bersamaan adalah ambigu, bukan
    # DHCP yang dipilih diam-diam (sisa putaran 333): sinkron
    # yang menyimpan mode dhcp dari baris bertentangan
    # mengosongkan IP statis tersimpan.
    assert parse_ip_host_value(
        "dhcp-enable enable dhcp-enable disable") == {"mode": "unknown"}
    assert parse_ip_host_value(
        "dhcp-enable disable dhcp-enable enable") == {"mode": "unknown"}
    assert parse_ip_host_value(
        "dhcp-enable disable dhcp-enable enable "
        "ip 10.0.0.5 mask 255.255.255.0 gateway 10.0.0.1"
    ) == {"mode": "unknown"}
    # Token dhcp-enable tanpa nilai sah adalah kata kunci
    # berbentuk ip-host yang tidak terparse (kelas 321 D321-1):
    # tidak boleh diabaikan di samping klaim lain yang sah.
    assert parse_ip_host_value(
        "dhcp-enable enable dhcp-enable foo") == {"mode": "unknown"}
    assert parse_ip_host_value(
        "dhcp-enable foo ip 10.0.0.5 mask 255.255.255.0 "
        "gateway 10.0.0.1") == {"mode": "unknown"}
    assert parse_ip_host_value(
        "ip 10.0.0.5 mask 255.255.255.0 gateway 10.0.0.1 "
        "dhcp-enable") == {"mode": "unknown"}


def test_d336_1_bentuk_sah_tetap_terbaca():
    assert parse_ip_host_value(
        "dhcp-enable enable ping-response enable "
        "traceroute-response enable") == {"mode": "dhcp"}
    assert parse_ip_host_value(
        "dhcp-enable enable dhcp-enable enable") == {"mode": "dhcp"}
    static = parse_ip_host_value(
        "dhcp-enable disable ip-address 192.0.2.9 "
        "mask 255.255.255.0")
    assert static["mode"] == "static" and static["ip"] == "192.0.2.9"
    static2 = parse_ip_host_value(
        "dhcp-enable disable dhcp-enable disable "
        "ip 10.0.0.5 mask 255.255.255.0 gateway 10.0.0.1")
    assert static2["mode"] == "static" and static2["ip"] == "10.0.0.5"


# ---------------------------------------------------------------- D336-2

def test_d336_2_kopula_lanjutan_tidak_membocorkan_nilai():
    # Sisa putaran 333: kopula was/ialah/menjadi dan frasa
    # set to di antara kata kunci dan nilai sebelumnya
    # teredaksi sebagai nilai dan nilai aslinya lolos utuh.
    for text in (
            "password was S3CRET",
            "password ialah S3CRET",
            "password menjadi S3CRET",
            "password set to S3CRET",
            "password was set to S3CRET",
            "password is set to S3CRET",
            "secret was S3CRET",
            "token menjadi S3CRET",
            "otp_code was 123456",
            "session_id was S3CRET",
            "otp was 123456",
            "credential was S3CRET",
            "psk was S3CRET",
            "key set to S3CRET",
    ):
        out = redact_secrets(text)
        assert "S3CRET" not in out and "123456" not in out, text
        assert "<REDACTED>" in out, text


def test_d336_2_kopula_tidak_menelan_kata_biasa():
    # Kata berawalan kopula adalah nilai, bukan awalan:
    # nilainya sendiri yang teredaksi, token sesudahnya utuh.
    assert redact_secrets("password wasteland tetap") == \
        "password <REDACTED> tetap"
    assert redact_secrets("password island tetap") == \
        "password <REDACTED> tetap"
    # Bentuk lama tetap: is/adalah (kopula dikonsumsi awalan,
    # tidak dipertahankan pada hasil) dan nilai langsung.
    assert redact_secrets("password is S3CRET") == \
        "password <REDACTED>"
    assert redact_secrets("password S3CRET") == "password <REDACTED>"
