"""Putaran 224 backend (rotasi C job/worker + D integrasi device).

C224-1: saringan teks SECRET_HINTS scrub permanen housekeeping
        is not mencakup semua bentuk yang bisa diredaksi
        redact_secrets: kredensial userinfo URL, token community
        baris snmp-server host, Value auth/priv beralgoritme, dan
        session=<nilai> cannot hold satu pun kata petunjuk lama,
        sehingga loop redaksi permanen putaran 221 is not pernah
        memproses barisnya dan salinan mentahnya bertahan 180 hari
        di DB/backup walau jalur baca meredaksinya.
C224-2: penanda handler_started_at adalah penanda per klaim,
        tetapi mark_failed (cabang pending/retry) dan
        requeue_unpenalized mengakhiri klaim tanpa
        membersihkannya (release_stale_locks cabang requeue
        membersihkannya). Job pending hasil retry membawa penanda
        percobaan sebelumnya; membatalkannya (cancel_job/
        cancel_pending_*) lalu menghasilkan baris cancelled
        ber-finished_at sekarang dengan penanda terisi, yang
        dihitung exists_cli_job_finished_since sebagai bukti
        sesi CLI aktif di jendela peValue — bukti semu yang
        menunda penolakan sesi sungguhan tanpa penalti (kelas
        putaran 182 C2/176 C1).
D224-1: blok PPPoE laporan WAN memilih klaim NAT pertama
        (_PPPOE_NAT_RE.search) dan mengarang WAN ID 1 bila baris
        pppoe cannot hold token nat: baris "pppoe 2 user ..."
        tampil sebagai PPPoE WAN 1 connected dari aktivitas
        host 1, dua baris pppoe ber-NAT bertentangan memilih
        yang pertama, Value nat not enable/disable tampil apa
        adanya, dan indeks di luar 1..64 tampil sebagai ID.
        Klaim PPPoE kini diValue utuh: indeks tunggal sah dan
        NAT konsisten, selain itu unreadable jujur.
D224-2: blok laporan LAN/VLAN/MAC/histori merender baris
        duplikat bertentangan apa adanya: port eth yang sama
        dua kali dengan speed berbeda tampil dua baris
        bertentangan, interface VLAN dan MAC yang sama begitu
        pula, dan nomor histori yang sama dengan sebab berbeda
        tampil ganda. Duplikat identik kini satu baris sah;
        duplikat bertentangan dikeluarkan (tidak terbaca),
        pola parser port-status/kartu.
"""

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, text, update

from app.core.db import SessionLocal, engine
from app.drivers import onu_report
from app.drivers.errors import redact_secrets
from app.models.job import Job
from app.models.olt import Olt
from app.models.user import User
from app.repositories import job_repo
from app.services import housekeeping_service as hk


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


# ------------------------------------------------------------------- C1

# Bentuk rahasia yang redact_secrets kenali; saringan scrub wajib
# memilih barisnya (ILIKE petunjuk = substring huruf kecil).
_REDACTABLE_SAMPLES = [
    "gagal membuka http://admin:s3cr3t224@192.0.2.1:7547/acs",
    "snmp-server host 192.0.2.1 traps C0mm224Value",
    "snmp-server user u1 g1 v3 auth sha Auth224Value priv aes Priv224Value",
    "session=Sess224Value",
    "password rahasia224",
    "Cookie: sid=Cook224Value",
]


@pytest.mark.parametrize("sample", _REDACTABLE_SAMPLES)
def test_petunjuk_scrub_mencakup_bentuk_teredaksi(sample):
    assert redact_secrets(sample) != sample  # memang bentuk teredaksi
    lowered = sample.lower()
    assert any(hint in lowered for hint in hk.SECRET_HINTS), (
        f"saringan scrub melewatkan bentuk teredaksi: {sample!r}")


async def test_scrub_meredaksi_userinfo_dan_snmp_host_terminal_tua():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    old = datetime.now(UTC) - timedelta(hours=2)
    async with SessionLocal() as db:
        user = User(username=f"r224_{tag}", full_name=tag,
                    password_hash="x", role="admin")
        db.add(user)
        await db.flush()
        olt = Olt(name=f"r224_{tag}", host="192.0.2.34", vendor="zte",
                  model="C320", cli_username="x", cli_password_enc=b"x",
                  snmp_community_enc=b"x", owner_id=user.id,
                  pon_port_count=16,
                  cli_port=20000 + int(tag, 16) % 40000)
        db.add(olt)
        await db.flush()
        job = Job(job_type="read_onu_status", olt_id=olt.id,
                  status="failed", run_after=old, finished_at=old,
                  error_message="gagal http://admin:s3cr3t224@192.0.2.1/acs",
                  result={"raw_output":
                          "snmp-server host 192.0.2.1 traps C0mm224Value"})
        db.add(job)
        await db.commit()
        ids = {"user": user.id, "olt": olt.id, "job": job.id}
        await db.execute(update(Job).where(Job.id == job.id)
                         .values(updated_at=old))
        await db.commit()
    try:
        async with SessionLocal() as db:
            scrubbed = await hk.scrub_sensitive_job_results(db)
        assert scrubbed >= 1
        async with SessionLocal() as db:
            job = await db.get(Job, ids["job"])
            assert "s3cr3t224" not in (job.error_message or "")
            assert "C0mm224Value" not in str(job.result)
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(Job).where(Job.id == ids["job"]))
            await db.execute(delete(Olt).where(Olt.id == ids["olt"]))
            await db.execute(delete(User).where(User.id == ids["user"]))
            await db.commit()


# ------------------------------------------------------------------- C2

class _FakeResult:
    rowcount = 1

    def all(self):
        return []


class _FakeDb:
    """Sesi palsu penangkap UPDATE: mark_failed/requeue hanya
    butuh execute (rowcount) dan commit."""

    def __init__(self):
        self.statements = []

    async def execute(self, stmt):
        self.statements.append(stmt)
        return _FakeResult()

    async def commit(self):
        pass

    async def rollback(self):
        pass


def _running_job(**overrides):
    now = datetime.now(UTC)
    base = dict(id=224001, job_type="authorize_onu", status="running",
                attempts=1, max_attempts=3, started_at=now,
                handler_started_at=now, onu_id=None, olt_id=1,
                created_by=None)
    base.update(overrides)
    return SimpleNamespace(**base)


async def test_mark_failed_retry_membersihkan_penanda_handler():
    db = _FakeDb()
    job = _running_job()
    ok = await job_repo.mark_failed(db, job, "gagal sesaat",
                                    started_at=job.started_at)
    assert ok is True
    assert job.status == "pending"
    # Klaim berakhir: penanda handler klaim itu tidak boleh
    # tertinggal pada baris pending hasil retry.
    assert job.handler_started_at is None
    assert job.started_at is None


async def test_requeue_unpenalized_membersihkan_penanda_handler():
    db = _FakeDb()
    job = _running_job()
    ok = await job_repo.requeue_unpenalized(
        db, job, timedelta(seconds=5), "sesi sibuk",
        started_at=job.started_at)
    assert ok is True
    assert job.status == "pending"
    assert job.handler_started_at is None
    assert job.started_at is None


async def test_cancel_pending_membersihkan_penanda_klaim():
    db = _FakeDb()
    await job_repo.cancel_pending_for_olt(db, 1)
    sql = str(db.statements[-1].compile(
        compile_kwargs={"literal_binds": True}))
    assert "handler_started_at" in sql
    assert "started_at" in sql


async def test_cancel_pending_inaktif_membersihkan_penanda_klaim():
    db = _FakeDb()
    await job_repo.cancel_pending_for_inactive_olts(db)
    sql = str(db.statements[-1].compile(
        compile_kwargs={"literal_binds": True}))
    assert "handler_started_at" in sql
    assert "started_at" in sql


async def test_cancel_job_operator_membersihkan_penanda_klaim():
    from app.services import job_service

    now = datetime.now(UTC)
    job = SimpleNamespace(
        id=224002, job_type="sync_unconfigured", status="pending",
        created_by=None, olt_id=1, onu_id=None,
        started_at=now, handler_started_at=now,
        error_message=None, error_code="WorkerDied", finished_at=None)

    class _Db(_FakeDb):
        async def scalar(self, stmt):
            return job

    ok_job = await job_service.cancel_job(_Db(), job.id, None)
    assert ok_job.status == "cancelled"
    assert ok_job.started_at is None
    assert ok_job.handler_started_at is None


async def test_retry_lalu_batal_bukan_bukti_sesi():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    now = datetime.now(UTC)
    async with SessionLocal() as db:
        user = User(username=f"r224c_{tag}", full_name=tag,
                    password_hash="x", role="admin")
        db.add(user)
        await db.flush()
        olt = Olt(name=f"r224c_{tag}", host="192.0.2.35", vendor="zte",
                  model="C320", cli_username="x", cli_password_enc=b"x",
                  snmp_community_enc=b"x", owner_id=user.id,
                  pon_port_count=16,
                  cli_port=20000 + int(tag, 16) % 40000)
        db.add(olt)
        await db.flush()
        assessor = Job(job_type="sync_unconfigured", olt_id=olt.id,
                       status="running", run_after=now, started_at=now,
                       created_by=user.id)
        db.add(assessor)
        await db.flush()
        job = Job(job_type="authorize_onu", olt_id=olt.id,
                  status="running", run_after=now, started_at=now,
                  handler_started_at=now, attempts=1, max_attempts=3,
                  created_by=user.id)
        db.add(job)
        await db.commit()
        ids = {"user": user.id, "olt": olt.id,
               "job": job.id, "assessor": assessor.id}
    try:
        async with SessionLocal() as db:
            job = await db.get(Job, ids["job"])
            # Percobaan pertama gagal sesaat: retry pending.
            await job_repo.mark_failed(db, job, "gagal sesaat",
                                       started_at=job.started_at)
            # Operator membatalkan retry-nya.
            await job_repo.cancel_pending_for_olt(db, ids["olt"])
            await db.commit()
            evidence = await job_repo.exists_cli_job_finished_since(
                db, ids["olt"], ids["assessor"],
                now - timedelta(minutes=5))
            # Sesi percobaan pertama berakhir sebelum pembatalan;
            # baris cancelled hasil batal-retry bukan bukti sesi
            # aktif di jendela penilai.
            assert evidence is False
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(Job).where(
                Job.id.in_([ids["job"], ids["assessor"]])))
            await db.execute(delete(Olt).where(Olt.id == ids["olt"]))
            await db.execute(delete(User).where(User.id == ids["user"]))
            await db.commit()


# ------------------------------------------------------------------- D1

_IP_HOST = (
    "Host ID: 1\n"
    "Current IP address: 172.29.10.5\n"
    "Current mask: 255.255.255.0\n"
    "Current gateway: 172.29.10.1\n"
    "MAC address: 0055.a1b2.c3d4\n"
    "Host ID: 2\n"
    "Current IP address: 0.0.0.0\n"
)


def test_pppoe_indeks_dua_tanpa_nat_bukan_wan_satu():
    running = "  pppoe 2 user u224@x.invalid password P-NOT-REAL\n"
    body = onu_report.wan_block(_IP_HOST, running)
    assert "PPPoE WAN:        2" in body
    # Host 2 not active: bukan connected dari aktivitas host 1.
    assert "Status:           disconnected" in body


def test_pppoe_nat_berkonflik_tidak_terbaca():
    running = (
        "  pppoe 1 nat enable user u224@x.invalid password P-NOT-REAL\n"
        "  pppoe 1 nat disable user u224@x.invalid password P-NOT-REAL\n")
    body = onu_report.wan_block(_IP_HOST, running)
    assert "PPPoE WAN:        unreadable" in body
    assert "NAT:" not in body
    assert "Status:           unreadable" in body


def test_pppoe_nat_nilai_mustahil_tidak_terbaca():
    running = "  pppoe 1 nat banana user u224@x.invalid password P-NOT-REAL\n"
    body = onu_report.wan_block(_IP_HOST, running)
    assert "banana" not in body
    assert "PPPoE WAN:        unreadable" in body


def test_pppoe_indeks_mustahil_tidak_tampil_sebagai_id():
    running = "  pppoe 999 nat enable user u224@x.invalid password P-NOT-REAL\n"
    body = onu_report.wan_block(_IP_HOST, running)
    assert "999" not in body
    assert "PPPoE WAN:        unreadable" in body


def test_pppoe_sah_tetap_terbaca():
    running = "  pppoe 1 nat enable user u224@x.invalid password P-NOT-REAL\n"
    body = onu_report.wan_block(_IP_HOST, running)
    assert "PPPoE WAN:        1" in body
    assert "NAT:              enable" in body
    assert "Status:           connected" in body


def test_pppoe_offline_nat_berkonflik_tidak_terbaca():
    running = (
        "  pppoe 1 nat enable user u224@x.invalid password P-NOT-REAL\n"
        "  pppoe 2 nat enable user u224@x.invalid password P-NOT-REAL\n")
    body = onu_report.wan_block_offline(_IP_HOST, running)
    assert "PPPoE WAN:        unreadable" in body
    assert "NAT:" not in body
    assert "Status:           disconnected" in body


# ------------------------------------------------------------------- D2

_ETH_DUP_CONFLICT = (
    "Interface: eth_0/1\n"
    "Speed config: auto\n"
    "Admin status: unlock\n"
    "Max frame: 1632\n"
    "Status changes: 3\n"
    "Interface: eth_0/1\n"
    "Speed config: 100\n"
    "Admin status: lock\n"
    "Max frame: 1518\n"
    "Status changes: 9\n"
    "Interface: eth_0/2\n"
    "Speed config: 1000\n"
    "Admin status: unlock\n"
    "Max frame: 1632\n"
    "Status changes: 1\n"
)


def test_lan_port_ganda_berkonflik_dikeluarkan():
    body = onu_report.lan_block(_ETH_DUP_CONFLICT)
    assert "eth_0/1" not in body
    assert "eth_0/2" in body


def test_lan_port_ganda_identik_satu_baris():
    one = ("Interface: eth_0/1\n"
           "Speed config: auto\n"
           "Admin status: unlock\n"
           "Max frame: 1632\n"
           "Status changes: 3\n")
    body = onu_report.lan_block(one + one)
    assert body.count("eth_0/1") == 1


def test_lan_tabel_ganda_berkonflik_dikeluarkan():
    table = ("eth_0/1 auto unlock 1632 3\n"
             "eth_0/1 100 lock 1518 9\n"
             "eth_0/2 1000 unlock 1632 1\n")
    body = onu_report.lan_block(table)
    assert "eth_0/1" not in body
    assert "eth_0/2" in body


def test_vlan_interface_ganda_berkonflik_dikeluarkan():
    vlan = ("eth_0/1 access 100 0 100\n"
            "eth_0/1 trunk 200 0 200\n"
            "eth_0/2 access 300 0 300\n")
    body = onu_report.vlan_block(vlan, "")
    assert "eth_0/1" not in body
    assert "eth_0/2" in body


def test_mac_ganda_berkonflik_dikeluarkan():
    macs = ("0011.2233.4455 100 Dynamic gpon-onu_1/4/1:11 vport 1\n"
            "0011.2233.4455 200 Dynamic gpon-onu_1/4/1:11 vport 2\n"
            "0011.2233.4466 300 Dynamic gpon-onu_1/4/1:11 vport 3\n")
    body = onu_report.mac_block(macs)
    assert "00:11:22:33:44:55" not in body
    assert "00:11:22:33:44:66" in body


def test_mac_ganda_identik_satu_baris():
    row = "0011.2233.4455 100 Dynamic gpon-onu_1/4/1:11 vport 1\n"
    body = onu_report.mac_block(row + row)
    assert body.count("00:11:22:33:44:55") == 1


def test_histori_nomor_ganda_berkonflik_dikeluarkan():
    detail = (
        "1 2026-08-06 10:00:00 2026-08-06 12:00:00 LOSi\n"
        "1 2026-08-06 10:00:00 2026-08-06 12:00:00 DyingGasp\n"
        "2 2026-08-05 09:00:00 0000-00-00 00:00:00\n")
    body = onu_report.history_block(detail)
    assert "Optical Interference" not in body
    assert "Power Fail" not in body
    assert "ONU is currently online" in body
