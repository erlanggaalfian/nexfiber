"""Putaran 230 backend (rotasi C job/worker + D integrasi device).

C230-1: jendela zombie thread transport after JobTimeoutError
        (putaran 179 C1) hilang begitu job pending-retry hasil
        timeout dibatalkan. Semua jalur pembatalan (cancel_job
        operator, sapuan cancel_pending_for_inactive_olts,
        cancel_pending_for_olt, cancel_claimed) mengosongkan
        error_code (putaran 224 C2), padahal predikat zombie
        _write_busy_condition dan timeout_zombie_write_active
        only mengenali baris pending/failed ber-error_code
        JobTimeoutError. Operator yang membatalkan retry timeout
        lalu langsung mengantre job tulis berikutnya membuat job
        itu diklaim dan membuka sesi config kedua selagi thread
        netmiko eksekusi timeout masih mungkin hidup — persis
        tumpang tindih yang jendela 180 seconds ada for mencegah.
        Pembatalan kini mempertahankan error_code JobTimeoutError
        sebagai bukti zombie (penanda klaim started_at/
        handler_started_at tetap dibersihkan seperti 224 C2,
        jadi baris batal is not menjadi bukti sesi CLI), dan
        predikat zombie meValue baris cancelled ber-kode itu
        dari finished_at-nya (waktu pembatalan, is not ikut maju
        oleh sentuhan housekeeping sesudahnya).

D230-1: baris PPPoE berbentuk `pppoe N ...` yang is not terparse
        utuh tetapi cannot hold kata user/password (mis. baris
        terpotong `pppoe 1 nat enable` di akhir stanza, atau
        entri kedua `pppoe 2 nat enable` di samping entri sah)
        terbaca sebagai "tidak ada PPPoE": parse_pppoe
        mengembalikan None dan parse_onu_running_state membaca
        pppoe={}. Adopsi inventaris (device-wins) membaca
        ketiadaan itu sebagai PPPoE dicabut lalu mengosongkan
        kredensial pelanggan dan mengikuti DHCP, dan builder
        upsert mengirim perintah pppoe baru di atas entri lama
        yang belum terhapus. Baris berbentuk pppoe yang gagal
        parse kini unreadable jujur (PPPOE_UNREADABLE /
        keadaan mng None), pola baris berbentuk-rusak
        putaran 212 D1.
"""

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, select, text
from sqlalchemy.dialects import postgresql

from app.core.db import SessionLocal, engine
from app.drivers.onu_report import PPPOE_UNREADABLE, parse_pppoe
from app.drivers.zte_c320 import _parse_onu_pppoe, parse_onu_running_state
from app.models.job import Job
from app.models.olt import Olt
from app.models.user import User
from app.repositories import job_repo
from app.services import job_service


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


def _compiled(stmt) -> str:
    return str(stmt.compile(dialect=postgresql.dialect(),
                            compile_kwargs={"literal_binds": True}))


class _CaptureDb:
    def __init__(self):
        self.statements = []

    async def execute(self, stmt, *args, **kwargs):
        self.statements.append(stmt)
        return SimpleNamespace(rowcount=1, all=lambda: [])

    async def scalar(self, stmt, *args, **kwargs):
        self.statements.append(stmt)
        return None

    async def commit(self):
        pass

    async def rollback(self):
        pass


# ------------------------------------------------------------------- C230-1

def test_jendela_zombie_klaim_memuat_cancelled_timeout():
    now = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)
    sql = _compiled(select(Job.id).where(
        job_repo._write_busy_condition(now)))
    assert "'cancelled'" in sql
    assert "JobTimeoutError" in sql
    # Cabang cancelled dinilai dari finished_at (waktu batal),
    # bukan updated_at yang bisa maju oleh sentuhan sesudahnya.
    assert "finished_at >" in sql
    assert "finished_at <" in sql
    # Cabang lama pending/failed tetap ada.
    assert "'pending'" in sql and "'failed'" in sql


async def test_jendela_zombie_probe_memuat_cancelled_timeout():
    db = _CaptureDb()
    now = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)
    await job_repo.timeout_zombie_write_active(db, olt_id=31, now=now)
    # Probe kini dua statement (baris job lalu cap settings
    # putaran 239): yang dinilai di sini statement baris job-nya.
    sql = _compiled(db.statements[0])
    assert "'cancelled'" in sql
    assert "JobTimeoutError" in sql
    assert "finished_at >" in sql
    assert "finished_at <" in sql


def _pending_job(error_code):
    now = datetime.now(UTC)
    return SimpleNamespace(
        id=230001, job_type="authorize_onu", status="pending",
        created_by=None, olt_id=1, onu_id=None,
        started_at=now, handler_started_at=now,
        error_message="batas keras job tercapai", error_code=error_code,
        finished_at=None, attempts=1, max_attempts=3)


async def test_cancel_job_mempertahankan_bukti_timeout():
    job = _pending_job("JobTimeoutError")

    class _Db(_CaptureDb):
        async def scalar(self, stmt, *args, **kwargs):
            return job

    ok_job = await job_service.cancel_job(_Db(), job.id, None)
    assert ok_job.status == "cancelled"
    # Bukti zombie dipertahankan; penanda klaim tetap bersih
    # (224 C2: baris batal bukan bukti sesi CLI aktif).
    assert ok_job.error_code == "JobTimeoutError"
    assert ok_job.started_at is None
    assert ok_job.handler_started_at is None
    assert ok_job.error_message == "Cancelled by operator"


async def test_cancel_job_kode_lain_tetap_dibersihkan():
    # WorkerDied ikut bukti zombie sejak putaran 281 C1;
    # kode non-bukti yang dipakai di sini DriverError.
    job = _pending_job("DriverError")

    class _Db(_CaptureDb):
        async def scalar(self, stmt, *args, **kwargs):
            return job

    ok_job = await job_service.cancel_job(_Db(), job.id, None)
    assert ok_job.status == "cancelled"
    assert ok_job.error_code is None


async def test_cancel_pending_mempertahankan_bukti_timeout():
    db = _CaptureDb()
    await job_repo.cancel_pending_for_olt(db, 7)
    sql = _compiled(db.statements[-1])
    assert "JobTimeoutError" in sql
    assert "CASE" in sql.upper()

    db = _CaptureDb()
    await job_repo.cancel_pending_for_inactive_olts(db)
    sql = _compiled(db.statements[-1])
    assert "JobTimeoutError" in sql
    assert "CASE" in sql.upper()


async def test_cancel_claimed_mempertahankan_bukti_timeout():
    now = datetime.now(UTC)
    job = SimpleNamespace(
        id=230002, job_type="authorize_onu", status="running",
        olt_id=1, onu_id=None, started_at=now,
        handler_started_at=None, error_code="JobTimeoutError",
        error_message=None, finished_at=None, duration_ms=None,
        locked_at=now, locked_by="tes230", attempts=2, max_attempts=3,
        created_by=None)
    db = _CaptureDb()
    ok = await job_repo.cancel_claimed(
        db, job, "OLT deleted/deactivated", started_at=now)
    assert ok is True
    assert job.status == "cancelled"
    assert job.error_code == "JobTimeoutError"
    assert job.started_at is None


async def test_batal_retry_timeout_tetap_menahan_tulis_berikutnya():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    now = datetime.now(UTC)
    ids = {}
    try:
        async with SessionLocal() as db:
            user = User(username=f"r230_{tag}", full_name=tag,
                        password_hash="x", role="admin")
            db.add(user)
            await db.flush()
            olt = Olt(name=f"r230_{tag}", host="192.0.2.230", vendor="zte",
                      model="C320", cli_username="x", cli_password_enc=b"x",
                      snmp_community_enc=b"x", owner_id=user.id,
                      pon_port_count=16,
                      cli_port=20000 + int(tag, 16) % 40000)
            db.add(olt)
            await db.flush()
            # Baris pending-retry hasil JobTimeoutError persis
            # bentuk mark_failed cabang pending.
            timed_out = Job(
                job_type="authorize_onu", olt_id=olt.id, status="pending",
                run_after=now + timedelta(seconds=600), priority=100,
                attempts=1, max_attempts=3, error_code="JobTimeoutError",
                error_message="batas keras job tercapai",
                created_by=user.id)
            following = Job(
                job_type="authorize_onu", olt_id=olt.id, status="pending",
                run_after=now, priority=100, created_by=user.id)
            db.add_all([timed_out, following])
            await db.commit()
            ids = {"user": user.id, "olt": olt.id,
                   "timed_out": timed_out.id, "following": following.id}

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

        # Sebelum batal: jendela zombie menahan job tulis berikut.
        assert not await _following_claimable()
        async with SessionLocal() as db:
            assert await job_repo.timeout_zombie_write_active(
                db, olt_id=ids["olt"])

        # Operator membatalkan retry timeout.
        async with SessionLocal() as db:
            viewer = await db.get(User, ids["user"])
            cancelled = await job_service.cancel_job(
                db, ids["timed_out"], None, viewer)
            assert cancelled.status == "cancelled"
            assert cancelled.error_code == "JobTimeoutError"
            assert cancelled.started_at is None
            assert cancelled.handler_started_at is None

        # Sesudah batal pun thread zombie masih mungkin hidup:
        # job tulis berikut tetap tertahan di kedua predikat.
        assert not await _following_claimable()
        async with SessionLocal() as db:
            assert await job_repo.timeout_zombie_write_active(
                db, olt_id=ids["olt"])

        # Jendela lewat (finished_at lebih tua dari jendela zombie 300 detik):
        # penahanan berakhir, job berikut boleh diklaim.
        async with SessionLocal() as db:
            row = await db.get(Job, ids["timed_out"])
            row.finished_at = datetime.now(UTC) - timedelta(seconds=301)
            await db.commit()
        assert await _following_claimable()
        async with SessionLocal() as db:
            assert not await job_repo.timeout_zombie_write_active(
                db, olt_id=ids["olt"])
    finally:
        if ids:
            async with SessionLocal() as db:
                await db.execute(delete(Job).where(
                    Job.id.in_([ids["timed_out"], ids["following"]])))
                await db.execute(delete(Olt).where(Olt.id == ids["olt"]))
                await db.execute(delete(User).where(User.id == ids["user"]))
                await db.commit()


# ------------------------------------------------------------------- D230-1

def test_parse_pppoe_baris_terpotong_tidak_terbaca():
    # Baris terpotong di akhir stanza: tanpa kata user/password,
    # bukan wrap (baris berikut penutup stanza).
    truncated = (
        "pon-onu-mng gpon-onu_1/2/3:46\n"
        "  pppoe 1 nat enable\n"
        "!\n"
    )
    assert parse_pppoe(truncated) == PPPOE_UNREADABLE
    # Entri tanpa user sama sekali.
    assert parse_pppoe("  pppoe 1 nat disable\n") == PPPOE_UNREADABLE
    assert parse_pppoe("  pppoe 2\n") == PPPOE_UNREADABLE


def test_parse_pppoe_entri_kedua_rusak_tidak_terbaca():
    # Satu entri sah + satu entri berbentuk pppoe yang tidak
    # terparse: kredensial aktif tidak bisa diputuskan.
    mixed = (
        "  pppoe 1 nat enable user u230@x.invalid password P-NOT-REAL\n"
        "  pppoe 2 nat enable\n"
    )
    assert parse_pppoe(mixed) == PPPOE_UNREADABLE


def test_parse_pppoe_bentuk_sah_dan_absen_tetap():
    whole = "  pppoe 1 nat enable user u230@x.invalid password P-NOT-REAL\n"
    assert parse_pppoe(whole) == ("u230@x.invalid", "P-NOT-REAL")
    assert parse_pppoe("  ip-host 2 dhcp-enable enable\n") is None
    assert parse_pppoe("") is None


def test_inventaris_pppoe_terpotong_tidak_terbaca_bukan_dicabut():
    # Jalur adopsi inventaris: posisi berbaris pppoe terpotong
    # harus muncul sebagai tidak terbaca, bukan hilang dari
    # peta (ketiadaan dibaca adopsi sebagai PPPoE dicabut).
    config = (
        "pon-onu-mng gpon-onu_1/2/3:46\n"
        "  flow 1 pri 0 vlan 15\n"
        "  pppoe 1 nat enable\n"
        "!\n"
    )
    rows = _parse_onu_pppoe(config)
    assert rows.get((2, 3, 46)) == PPPOE_UNREADABLE


_MNG_STANZA = """show onu running config gpon-onu_1/2/3:46
interface gpon-onu_1/2/3:46
  name fixture230
  tcont 1 profile 50M
  gemport 1 tcont 1
  service-port 1 vport 1 user-vlan 15 vlan 15
!
pon-onu-mng gpon-onu_1/2/3:46
  flow 1 switch switch_0/1
  flow mode 1 tag-filter vlan-filter untag-filter discard
  flow 1 pri 0 vlan 15
  gemport 1 flow 1
  switchport-bind switch_0/1 iphost 1
  ip-host 1 dhcp-enable enable ping-response enable traceroute-response enable
  vlan-filter-mode iphost 1 tag-filter vlan-filter untag-filter discard
  vlan-filter iphost 1 pri 0 vlan 15
  security-mgmt 1 state enable protocol web
{pppoe_line}!
"""


def test_running_state_tanpa_pppoe_terbaca_kosong():
    _iface, mng = parse_onu_running_state(_MNG_STANZA.format(pppoe_line=""))
    assert mng is not None
    assert mng["pppoe"] == {}


def test_running_state_pppoe_utuh_terbaca():
    _iface, mng = parse_onu_running_state(_MNG_STANZA.format(
        pppoe_line="  pppoe 1 nat enable user u230@x.invalid "
                   "password P-NOT-REAL\n"))
    assert mng is not None
    assert mng["pppoe"][1]["user"] == "u230@x.invalid"
    assert mng["pppoe"][1]["nat"] is True


def test_running_state_pppoe_terpotong_tidak_terbaca():
    _iface, mng = parse_onu_running_state(_MNG_STANZA.format(
        pppoe_line="  pppoe 1 nat enable\n"))
    assert mng is None


# ------------------------------------------------- penjaga bug 2026-12-02

def test_penjaga_bug_2026_12_02():
    from app.drivers.zte_c320 import (
        PHASE_STATE_TO_STATUS, _decode_onu_rx_dbm, phase_state_to_status,
    )

    for raw in (0, 1, 2, 3, 4, 5, 6, 99, None, "x"):
        assert phase_state_to_status(raw) in (
            set(PHASE_STATE_TO_STATUS.values()) | {"unknown"})
    value = _decode_onu_rx_dbm(2500)
    assert isinstance(value, float)
