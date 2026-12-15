"""Putaran 260 rotasi C/D: regresi temuan audit job/worker dan integrasi perangkat."""

import pytest

from app.drivers.errors import redact_secrets


# --- D260-1: header Authorization Digest -------------------------------------
# Bentuk Digest menaruh kredensial setara kata sandi (response=...) sesudah
# token pertama; redaksi kata kunci lama hanya mengganti token pertama
# (username="...") dan membocorkan response/nonce sesudahnya ke log/respons.

def test_digest_authorization_response_is_redacted():
    out = redact_secrets(
        'Authorization: Digest username="u", realm="r", nonce="n1", '
        'uri="/x", response="deadbeefcafe", qop=auth')
    assert "deadbeefcafe" not in out
    assert "n1" not in out
    assert "<REDACTED>" in out


def test_digest_authorization_second_line_untouched():
    out = redact_secrets(
        'Authorization: Digest username="u", response="deadbeef"\n'
        "show running-config")
    assert "deadbeef" not in out
    assert "show running-config" in out


def test_basic_authorization_still_redacted():
    out = redact_secrets("Authorization: Basic dXNlcjpwYXNz")
    assert "dXNlcjpwYXNz" not in out
    assert "<REDACTED>" in out


def test_bearer_authorization_still_redacted():
    out = redact_secrets("Authorization: Bearer abc123token")
    assert "abc123token" not in out
    assert "<REDACTED>" in out

# --- C260-2: recheck worker membatalkan wan_mode User -----------------------
# Enqueue putaran 214 mengizinkan User mengantrekan tr069_set_params
# section wan_mode lewat aksi onu-mode (hak ubah mode PRD 3.7), tetapi
# recheck peran worker membatalkannya karena tipenya manager-only.

async def _run_set_params_job(monkeypatch, section, creator_role="user"):
    from contextlib import asynccontextmanager
    from datetime import UTC, datetime
    from types import SimpleNamespace

    from app.models.job import Job
    from app.models.olt import Olt
    from app.models.onu import Onu
    from app.models.user import User
    from app.worker import main as worker_main

    now = datetime.now(UTC)
    token = now
    job = SimpleNamespace(
        id=31, job_type="tr069_set_params", status="running",
        started_at=token, created_at=now, first_claimed_at=now,
        created_by=7, onu_id=5, olt_id=8,
        payload={"section": section, "fields": {}},
        attempts=1, max_attempts=3, error_code=None,
        handler_started_at=None, locked_at=now)
    olt = SimpleNamespace(
        id=8, deleted_at=None, is_active=True, host="192.0.2.8",
        cli_port=23, snmp_port=161)
    creator = SimpleNamespace(
        id=7, role=creator_role, deleted_at=None, is_active=True)
    onu = SimpleNamespace(id=5, olt_id=8)
    captured: dict = {}

    class _RunDb:
        async def get(self, model, _id, populate_existing=False):
            if model is Job:
                return job
            if model is Olt:
                return olt
            if model is User:
                return creator
            if model is Onu:
                return onu
            return None

        async def scalar(self, _stmt):
            # Probe zombie sesudah klaim (307 C2) menilai
            # error_code: tidak ada zombie di fixture ini.
            if "error_code" in str(_stmt):
                return None
            return 8

        async def execute(self, stmt, *_a, **_kw):
            # Recheck wewenang pembuat worker lima kolom
            # (putaran 590): jawab baris pembuat fixture.
            if "users.role" in str(stmt):
                return SimpleNamespace(
                    first=lambda: (creator.id, creator.role,
                                   getattr(creator, "admin_id", None),
                                   creator.deleted_at,
                                   creator.is_active,
                                   getattr(creator,
                                           "must_change_password",
                                           False)),
                    rowcount=1)
            # Recheck pasangan (onu_id, olt_id) worker satu kolom
            # (putaran 589): jawab baris olt_id ONU fixture.
            if "onus.olt_id" in str(stmt):
                return SimpleNamespace(
                    first=lambda: (onu.olt_id,), rowcount=1)
            return SimpleNamespace(rowcount=0)

        async def commit(self):
            return None

        async def rollback(self):
            return None

    class _SessionCtx:
        async def __aenter__(self):
            return _RunDb()

        async def __aexit__(self, *_exc):
            return False

    async def fake_lock(_db, _olt_id, timeout_ms=None):
        return olt, True

    async def fake_hb(_job_id, stop, _token):
        await stop.wait()

    async def fake_execute(*_a, **_kw):
        captured["executed"] = True

    async def fake_cancel(_db, _job, reason, started_at=None):
        captured["cancelled"] = reason
        return True

    @asynccontextmanager
    async def fake_true_lock(*_a, **_kw):
        yield True

    monkeypatch.setattr(worker_main, "SessionLocal", lambda: _SessionCtx())
    monkeypatch.setattr(worker_main.olt_repo, "try_lock_olt", fake_lock)
    monkeypatch.setattr(worker_main, "_heartbeat_loop", fake_hb)
    monkeypatch.setattr(worker_main, "_execute_with_heartbeat", fake_execute)
    monkeypatch.setattr(worker_main.job_repo, "cancel_claimed", fake_cancel)
    monkeypatch.setattr(worker_main, "scope_olt_ids", lambda _u: None)
    monkeypatch.setattr(worker_main, "onu_write_lock", fake_true_lock)
    monkeypatch.setattr(worker_main, "olt_cli_lock", fake_true_lock)
    await worker_main.run_job(31, 8, token)
    return captured


@pytest.mark.asyncio
async def test_c260_2_wan_mode_user_lolos_recheck(monkeypatch):
    captured = await _run_set_params_job(monkeypatch, "wan_mode")
    assert captured.get("executed") is True
    assert "cancelled" not in captured


@pytest.mark.asyncio
async def test_c260_2_section_lain_user_tetap_dibatalkan(monkeypatch):
    captured = await _run_set_params_job(monkeypatch, "ppp")
    assert "executed" not in captured
    assert "no longer authorized" in captured["cancelled"]


@pytest.mark.asyncio
async def test_c260_2_wan_mode_admin_tetap_jalan(monkeypatch):
    captured = await _run_set_params_job(
        monkeypatch, "wan_mode", creator_role="admin")
    assert captured.get("executed") is True
    assert "cancelled" not in captured


# --- C260-3: jendela cap zombie sinkron tertinggal 180 detik ----------------
# Jendela thread job naik ke 300 detik (257 C2) tetapi cap zombie tulis
# sinkron tetap 180: probe tulis langsung membuka sesi config kedua
# selagi thread pertama masih mungkin menulis.

def test_c260_3_jendela_cap_zombie_sinkron_300_detik():
    from app.core.db import (
        CLI_WRITE_ZOMBIE_WINDOW_S,
        cli_write_zombie_epoch_active,
    )
    from app.repositories.job_repo import TIMEOUT_THREAD_WINDOW

    # Satu jendela thread untuk bukti baris job dan cap sinkron.
    assert CLI_WRITE_ZOMBIE_WINDOW_S == TIMEOUT_THREAD_WINDOW.total_seconds()
    epoch = 1_700_000_000.0
    assert cli_write_zombie_epoch_active(epoch, epoch + 200)
    assert not cli_write_zombie_epoch_active(epoch, epoch + 301)


# --- C260-4: scrub menghidupkan lagi jendela zombie baris failed ------------
# Baris failed JobTimeoutError dinilai dari updated_at; scrub
# housekeeping menulis ulang baris terminal ~1 jam sesudah gagal dan
# onupdate menaikkan updated_at, sehingga tulis terblokir 5 menit
# tanpa thread zombie apa pun.

def test_c260_4_predikat_zombie_memakai_finished_at_failed():
    from datetime import UTC, datetime

    from sqlalchemy import select
    from sqlalchemy.dialects import postgresql

    from app.models.job import Job
    from app.repositories import job_repo

    now = datetime(2026, 12, 10, 6, 0, tzinfo=UTC)
    sql = str(select(Job.id).where(
        job_repo._write_busy_condition(now)).compile(
        dialect=postgresql.dialect(),
        compile_kwargs={"literal_binds": True}))
    # Jangkar failed = finished_at (lewat CASE), pending tetap
    # updated_at; bentuk lama menilai keduanya dari updated_at
    # (finished_at lama hanya milik cabang cancelled).
    import re

    assert re.search(
        r"status = 'failed'\) THEN [A-Za-z0-9_.]*finished_at", sql)
    assert "coalesce" in sql.lower()


@pytest.mark.asyncio
async def test_c260_4_failed_dinilai_dari_finished_at():
    import uuid
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import delete, select, text

    from app.core.db import SessionLocal, engine
    from app.models.job import Job
    from app.models.olt import Olt
    from app.models.user import User
    from app.repositories import job_repo

    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception:
        pytest.skip("DB tes tidak tersedia")

    tag = uuid.uuid4().hex[:8]
    now = datetime.now(UTC)
    ids: dict = {}
    try:
        async with SessionLocal() as db:
            user = User(username=f"r260_{tag}", password_hash="x",
                        full_name="Round 260 test", role="admin")
            db.add(user)
            await db.flush()
            olt = Olt(name=f"r260_{tag}",
                      host=f"192.0.2.{1 + int(tag, 16) % 250}", vendor="zte",
                      model="C320", cli_username="x", cli_password_enc=b"x",
                      snmp_community_enc=b"x", owner_id=user.id,
                      pon_port_count=16,
                      cli_port=20000 + int(tag, 16) % 40000)
            db.add(olt)
            await db.flush()
            # Job tulis gagal terminal JobTimeoutError sejam lalu;
            # sentuhan sesudahnya (scrub) menaikkan updated_at ke
            # sekarang lewat onupdate saat commit di bawah.
            timed_out = Job(
                job_type="authorize_onu", olt_id=olt.id, status="failed",
                attempts=3, max_attempts=3, error_code="JobTimeoutError",
                error_message="batas keras job tercapai",
                finished_at=now - timedelta(hours=1),
                created_by=user.id)
            following = Job(
                job_type="authorize_onu", olt_id=olt.id, status="pending",
                run_after=now, priority=100, created_by=user.id)
            db.add_all([timed_out, following])
            await db.commit()
            ids = {"user": user.id, "olt": olt.id,
                   "timed_out": timed_out.id, "following": following.id}
            # Simulasi scrub: tulis ulang baris terminal.
            timed_out.error_message = "batas keras job tercapai (scrub)"
            await db.commit()

        async def _following_claimable() -> bool:
            # Olt kandidat wajib ter-join seperti klaim produksi
            # (315 F1): tanpa join, referensi Olt di dalam EXISTS
            # predikat menjadi eksistensial atas semua baris OLT,
            # sehingga job tulis running atau cap zombie milik
            # tes lain di DB bersama ikut menahan kandidat ini.
            async with SessionLocal() as db:
                row = await db.scalar(
                    select(Job.id)
                    .outerjoin(Olt, Job.olt_id == Olt.id)
                    .where(
                        Job.id == ids["following"],
                        job_repo._write_busy_condition()))
                return row is not None

        # finished_at sejam lalu: jendela zombie sudah lewat
        # walau updated_at baru saja naik oleh scrub.
        assert await _following_claimable()
        async with SessionLocal() as db:
            assert not await job_repo.timeout_zombie_write_active(
                db, olt_id=ids["olt"])

        # finished_at 100 detik lalu: thread masih mungkin
        # hidup, kedua predikat tetap menahan.
        async with SessionLocal() as db:
            row = await db.get(Job, ids["timed_out"])
            row.finished_at = datetime.now(UTC) - timedelta(seconds=100)
            await db.commit()
        assert not await _following_claimable()
        async with SessionLocal() as db:
            assert await job_repo.timeout_zombie_write_active(
                db, olt_id=ids["olt"])
    finally:
        if ids:
            async with SessionLocal() as db:
                await db.execute(delete(Job).where(
                    Job.id.in_([ids["timed_out"], ids["following"]])))
                await db.execute(delete(Olt).where(Olt.id == ids["olt"]))
                await db.execute(delete(User).where(User.id == ids["user"]))
                await db.commit()


# --- C260-5: galat DB pada requeue penundaan menerminalkan job --------------
# Requeue penundaan kunci-sibuk yang gagal sesaat jatuh ke _fail dan
# menutup kelas sekali-percobaan terminal padahal perintah belum
# terkirim. Cadangan sesi segar (pola 179 C2) kini menutup semua
# jalur penundaan lewat _defer_requeue.

@pytest.mark.asyncio
async def test_c260_5_requeue_gagal_jatuh_ke_sesi_segar(monkeypatch):
    from datetime import UTC, datetime, timedelta
    from types import SimpleNamespace

    from app.worker import main as worker_main

    calls = {"primary": 0, "fresh": 0}

    async def flaky_requeue(_db, _job, _delay, _reason, started_at=None):
        calls["primary"] += 1
        raise RuntimeError("koneksi DB putus sesaat")

    async def fake_fresh(job_id, claim_token, reason, delay=None):
        calls["fresh"] += 1
        assert delay == timedelta(seconds=42)
        return True

    monkeypatch.setattr(
        worker_main.job_repo, "requeue_unpenalized", flaky_requeue)
    monkeypatch.setattr(worker_main, "_requeue_deferred_fresh", fake_fresh)
    token = datetime.now(UTC)
    job = SimpleNamespace(id=9, job_type="reboot_onu")
    # Tidak melempar: penundaan tercatat lewat sesi segar,
    # bukan kegagalan terminal.
    await worker_main._defer_requeue(
        object(), job, 9, token, timedelta(seconds=42),
        "Waiting for the OLT CLI session currently in use")
    assert calls == {"primary": 1, "fresh": 1}


@pytest.mark.asyncio
async def test_c260_5_cadangan_gagal_meneruskan_galat_asli(monkeypatch):
    from datetime import UTC, datetime, timedelta
    from types import SimpleNamespace

    from app.worker import main as worker_main

    async def flaky_requeue(_db, _job, _delay, _reason, started_at=None):
        raise RuntimeError("koneksi DB putus sesaat")

    async def fake_fresh(job_id, claim_token, reason, delay=None):
        return False

    monkeypatch.setattr(
        worker_main.job_repo, "requeue_unpenalized", flaky_requeue)
    monkeypatch.setattr(worker_main, "_requeue_deferred_fresh", fake_fresh)
    token = datetime.now(UTC)
    job = SimpleNamespace(id=9, job_type="reboot_onu")
    with pytest.raises(RuntimeError, match="koneksi DB putus"):
        await worker_main._defer_requeue(
            object(), job, 9, token, timedelta(seconds=42),
            "Waiting for the OLT CLI session currently in use")


# --- C260-6: kunci baris job gerbang fase menahan heartbeat -----------------
# Gerbang fase tulis mengunci baris Job FOR UPDATE sampai commit fase;
# heartbeat menunggu kunci itu sehingga fase >5 menit membuat job
# hidup tampak stale dan di-requeue WorkerDied. Gerbang kini menyentuh
# locked_at dalam transaksi yang sama.

@pytest.mark.asyncio
async def test_c260_6_gerbang_menyentuh_locked_at(monkeypatch):
    from datetime import UTC, datetime, timedelta
    from types import SimpleNamespace

    from app.repositories import olt_repo

    t0 = datetime.now(UTC) - timedelta(minutes=10)
    row = SimpleNamespace(
        id=9, status="running", started_at=t0, locked_at=t0)

    class _PhaseDb:
        def __init__(self):
            self.stmts = []

        async def execute(self, stmt, *a, **kw):
            self.stmts.append(stmt)
            return SimpleNamespace(
                scalar_one_or_none=lambda: row, rowcount=1)

    async def fake_lock_olt(_db, _olt_id, **_kw):
        return SimpleNamespace(id=1, deleted_at=None, is_active=True)

    monkeypatch.setattr(olt_repo, "lock_olt", fake_lock_olt)
    db = _PhaseDb()
    locked = await olt_repo.lock_olt_for_write_phase(db, 1, claim=(9, t0))
    assert locked.id == 1
    # locked_at disegarkan di dalam transaksi gerbang.
    assert row.locked_at > t0
    assert len(db.stmts) == 2
    # Statement kedua adalah UPDATE locked_at baris job ini.
    from sqlalchemy.dialects import postgresql

    sql = str(db.stmts[1].compile(
        dialect=postgresql.dialect(),
        compile_kwargs={"literal_binds": True}))
    assert "UPDATE jobs" in sql and "locked_at" in sql


# --- D260-2: parse_pppoe mengarang username "password" -----------------------
# Baris `user password secret`: token sesudah user adalah kata kunci
# password itu sendiri. Parser lama mengembalikan ("password", None)
# dan adopsi inventaris menimpa kredensial pelanggan di DB.

def test_d260_2_user_password_tidak_terbaca():
    from app.drivers.onu_report import PPPOE_UNREADABLE, parse_pppoe

    assert parse_pppoe(
        "pppoe 1 nat enable user password secret") == PPPOE_UNREADABLE
    assert parse_pppoe(
        "pppoe 1 nat enable user password password secret"
    ) == PPPOE_UNREADABLE
    assert parse_pppoe(
        "pppoe 1 nat enable user Password secret") == PPPOE_UNREADABLE


def test_d260_2_pasangan_sah_tetap_terparse():
    from app.drivers.onu_report import parse_pppoe

    assert parse_pppoe(
        "pppoe 1 nat enable user alice@isp password secret"
    ) == ("alice@isp", "secret")
    # Username sah yang mirip kata kunci bukan bentuk rusak.
    assert parse_pppoe(
        "pppoe 1 nat enable user password1 password secret"
    ) == ("password1", "secret")


def test_d260_2_stanza_mng_tidak_mengarang_username():
    from app.drivers.onu_report import PPPOE_UNREADABLE
    from app.drivers.zte_c320 import _parse_onu_pppoe

    out = ("pon-onu-mng gpon-onu_1/2/3:4\n"
           " pppoe 1 nat enable user password secret\n"
           "!\nend\n")
    result = _parse_onu_pppoe(out)
    assert result.get((2, 3, 4)) == PPPOE_UNREADABLE


# --- D260-3: daftar profil fallback parsial mengaku lengkap ------------------
# Jalur GPON punya akuntansi header (203 D3); jalur fallback
# running-config tidak. Baris kandidat rusak membuat daftar parsial
# yang dikembalikan sebagai sukses.

def test_d260_3_profil_fallback_baris_rusak_gagal_jujur():
    from app.drivers.errors import DriverError
    from app.drivers.zte_c320 import _profiles_or_honest_error, _parse_traffic_profiles

    out = ("profile tcont GOOD1 type 5 maximum 20000\n"
           "profile tcont\n")
    profiles = _parse_traffic_profiles(out)
    assert [p.name for p in profiles] == ["GOOD1"]
    with pytest.raises(DriverError):
        _profiles_or_honest_error(
            "show running-config | include profile tcont", out,
            profiles, gpon=False)


def test_d260_3_profil_fallback_utuh_dan_kosong():
    from app.drivers.zte_c320 import _profiles_or_honest_error, _parse_traffic_profiles

    out = ("profile tcont GOOD1 type 5 maximum 20000\n"
           "profile traffic GOOD2 sir 1000 pir 20000\n")
    profiles = _parse_traffic_profiles(out)
    assert _profiles_or_honest_error(
        "cmd", out, profiles, gpon=False) == profiles
    # Nama tidak sah dilewati jujur seperti header GPON (203 D3):
    # profil semacam itu tidak bisa disimpan/dikirim balik CLI.
    long_name = "P" * 70
    out2 = (f"profile tcont GOOD1 type 5 maximum 20000\n"
            f"profile tcont {long_name} type 5 maximum 20000\n")
    profiles2 = _parse_traffic_profiles(out2)
    assert _profiles_or_honest_error(
        "cmd", out2, profiles2, gpon=False) == profiles2
    assert _profiles_or_honest_error("cmd", "tidak ada profil", [],
                                     gpon=False) == []


# --- D260-4: field port-status mustahil diterima sebagai status --------------

def test_d260_4_baris_port_status_mustahil_dilewati():
    from app.drivers.zte_c320 import _parse_port_status

    out = "gei_1/3/1 optical 1 banana 99999 banana banana banana up\n"
    assert _parse_port_status(out) == []
    # Satu field mustahil saja cukup mengeluarkan barisnya.
    out2 = "gei_1/3/1 optical 1 enable auto full disable activate up\n"
    rows = _parse_port_status(out2)
    assert len(rows) == 1 and rows[0].link == "up"
    out3 = "gei_1/3/1 optical 1 enable 2500 full disable activate up\n"
    assert _parse_port_status(out3) == []


def test_d260_4_fixture_port_status_tetap_terparse():
    from pathlib import Path

    from app.drivers.zte_c320 import _parse_port_status

    text = (Path(__file__).parent / "fixtures" / "cli"
            / "zte_show_interface_port_status.txt").read_text()
    rows = _parse_port_status(text)
    assert [r.name for r in rows] == ["xgei_1/19/1", "xgei_1/19/2"]
    assert rows[0].speed == "10000" and rows[0].link == "up"


# --- D260-5: label Version equip adalah firmware, bukan HW -------------------

def test_d260_5_details_block_label_sw_bukan_hw():
    from pathlib import Path

    from app.drivers import onu_report

    base = Path(__file__).parent / "fixtures" / "cli"
    detail = (base / "zte_show_gpon_onu_detail_info_kaya_sintetis.txt"
              ).read_text()
    equip = (base / "zte_show_gpon_remote_onu_equip.txt").read_text()
    body = onu_report.details_block(detail, equip)
    assert "SW Version:          V7.1" in body
    assert "HW Version" not in body
    assert "Detected ONU type:   TF210G" in body


def test_d260_5_details_block_hw_dari_label_hardware():
    from app.drivers import onu_report

    detail = "Serial number:       TESTSN000011\nName:                Rumah A\n"
    equip = ("Vendor ID: ZTEG\nHardware version: V2.0\n"
             "Version: V5.3\nModel: F660\n")
    body = onu_report.details_block(detail, equip)
    assert "HW Version:          V2.0" in body
    assert "SW Version:          V5.3" in body
