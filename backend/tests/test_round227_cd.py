"""Putaran 227 backend (rotasi C job/worker + D integrasi device).

C227-1: job pembersihan device ACS yatim (tr069_delete_device
        ber-payload cleanup_device_id, putaran 214) lahir dari
        penghapusan OLT/ONU, tetapi tiga lapis after enqueue
        memperlakukannya seperti job OLT biasa: sapuan
        cancel_pending_for_inactive_olts on jalur klaim
        membatalkannya, syarat OLT aktif claim_next is not pernah
        mengklaimnya for OLT terhapus/nonaktif, dan recheck
        run_job membatalkan klaimnya sebagai "OLT
        dihapus/dinonaktifkan". Akibatnya pembersihan sesudah
        hapus OLT is not pernah berjalan dan device yatim di
        GenieACS bisa terikat ke ONU berikutnya yang menerima
        Management IP yang sama — persis bahaya yang putaran 214
        ada for mencegah. Pembersihan kini dikecualikan di
        ketiga lapis itu (predikat bersama is_acs_cleanup_job),
        termasuk recheck wewenang pembuat karena ia pekerjaan
        sistem after penghapusan.
C227-2: tahap rantai onboarding meValue job terikatnya hanya
        dari status: record suntingan manual/korup yang
        job_id-nya menunjuk job OLT or tipe lain yang sukses
        menandai tahap (dan rantai) sukses tanpa sinkron OLT
        ini pernah berjalan. Ikatan yang is not cocok kini
        dilepas dan tahap mengantre job yang benar.
D227-1: builder Mode ONU OMCI meValue DNS statis only dengan
        validate_ip + cek multicast, sehingga 0.0.0.0,
        255.255.255.255, dan alamat reserved 240/4 lolos ke
        perintah primary-dns walau jalur service menolaknya
        422 (normalize_ipv4). Builder adalah titik terakhir
        payload job lama/korup; DNS kini diValue definisi
        bersama yang sama.
D227-2: _oid_tuple jalur teks memakai int() polos: komponen
        negatif ("-1.2.3") terurai sah lalu diValue di luar
        subtree sehingga walk berakhir seolah tabel kosong
        utuh, dan segmen kosong/tanda plus/digit Unicode
        dikanonikkan diam-diam. OID device sah adalah
        komponen desimal ASCII 32-bit; bentuk lain kini None
        (agen rusak, walk gagal jujur).
"""

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, text

from app.core.db import SessionLocal, engine
from app.drivers import zte_onu_actions as za
from app.drivers.errors import CommandValidationError
from app.drivers.transport import snmp as snmp_mod
from app.models.job import Job
from app.models.olt import Olt
from app.models.user import User
from app.repositories import job_repo
from app.services import olt_onboarding


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


# ------------------------------------------------------------------- C1

def _cleanup_job(**overrides):
    base = dict(job_type="tr069_delete_device",
                payload={"cleanup_device_id": "dev-yatim-227"})
    base.update(overrides)
    return SimpleNamespace(**base)


@pytest.mark.parametrize("job,expected", [
    (_cleanup_job(), True),
    (_cleanup_job(payload={"cleanup_device_id": ""}), False),
    (_cleanup_job(payload={"cleanup_device_id": 123}), False),
    (_cleanup_job(payload={"cleanup_device_id": None}), False),
    (_cleanup_job(payload={}), False),
    (_cleanup_job(payload=None), False),
    (_cleanup_job(payload="cleanup_device_id"), False),
    (_cleanup_job(job_type="tr069_refresh"), False),
    (SimpleNamespace(), False),
])
def test_predikat_pembersihan_acs(job, expected):
    assert job_repo.is_acs_cleanup_job(job) is expected


class _FakeResult:
    rowcount = 0

    def all(self):
        return []

    def scalar_one_or_none(self):
        return None


class _FakeDb:
    def __init__(self):
        self.statements = []

    async def execute(self, stmt, *args, **kwargs):
        self.statements.append(stmt)
        return _FakeResult()

    async def scalar(self, stmt, *args, **kwargs):
        self.statements.append(stmt)
        return None

    async def commit(self):
        pass

    async def rollback(self):
        pass

    async def flush(self):
        pass


def _sql(stmt) -> str:
    return str(stmt.compile(compile_kwargs={"literal_binds": True})).lower()


async def test_sapuan_pembatalan_mengecualikan_pembersihan_acs():
    db = _FakeDb()
    await job_repo.cancel_pending_for_inactive_olts(db)
    sql = _sql(db.statements[-1])
    assert "cleanup_device_id" in sql
    assert "jsonb_typeof" in sql

    db = _FakeDb()
    await job_repo.cancel_pending_for_olt(db, 7)
    sql = _sql(db.statements[-1])
    assert "cleanup_device_id" in sql
    assert "jsonb_typeof" in sql


async def test_klaim_mengizinkan_pembersihan_acs_olt_nonaktif():
    db = _FakeDb()
    claimed = await job_repo.claim_next(db, "tes227")
    assert claimed is None  # sesi palsu: tidak ada kandidat
    claim_sql = _sql(db.statements[-1])
    assert "cleanup_device_id" in claim_sql
    assert "jsonb_typeof" in claim_sql


async def _make_deleted_olt_with_jobs(tag):
    now = datetime.now(UTC)
    async with SessionLocal() as db:
        user = User(username=f"r227_{tag}", full_name=tag,
                    password_hash="x", role="admin")
        db.add(user)
        await db.flush()
        olt = Olt(name=f"r227_{tag}", host="192.0.2.227", vendor="zte",
                  model="C320", cli_username="x", cli_password_enc=b"x",
                  snmp_community_enc=b"x", owner_id=user.id,
                  pon_port_count=16,
                  cli_port=20000 + int(tag, 16) % 40000,
                  is_active=False, deleted_at=now)
        db.add(olt)
        await db.flush()
        cleanup = Job(job_type="tr069_delete_device", olt_id=olt.id,
                      status="pending", run_after=now, priority=100,
                      payload={"cleanup_device_id": f"dev227-{tag}"},
                      created_by=user.id)
        normal = Job(job_type="sync_unconfigured", olt_id=olt.id,
                     status="pending", run_after=now, priority=200,
                     created_by=user.id)
        db.add_all([cleanup, normal])
        await db.commit()
        return {"user": user.id, "olt": olt.id,
                "cleanup": cleanup.id, "normal": normal.id}


async def _drop_jobs(ids):
    from conftest import purge_test_graph

    await purge_test_graph(olt_ids=[ids["olt"]], user_ids=[ids["user"]])


async def test_klaim_pembersihan_acs_olt_terhapus_dan_sapuan_normal():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    ids = await _make_deleted_olt_with_jobs(uuid.uuid4().hex[:8])
    # Isolasi klaim (putaran 240 F): klaim global bisa memilih
    # job pending sisa tes lain; parkir mereka selama tes ini.
    from conftest import park_foreign_pending_jobs, unpark_pending_jobs

    parked = await park_foreign_pending_jobs(
        [ids["cleanup"], ids["normal"]])
    try:
        async with SessionLocal() as db:
            claimed = await job_repo.claim_next(db, "tes227")
            await db.commit()
        # Pembersihan diklaim walau OLT terhapus/nonaktif; job
        # biasa OLT yang sama tetap dibatalkan sapuan klaim.
        assert claimed is not None
        assert claimed.id == ids["cleanup"]
        async with SessionLocal() as db:
            normal = await db.get(Job, ids["normal"])
            assert normal.status == "cancelled"
            cleanup = await db.get(Job, ids["cleanup"])
            assert cleanup.status == "running"
    finally:
        await unpark_pending_jobs(parked)
        await _drop_jobs(ids)


async def test_worker_menjalankan_pembersihan_acs_olt_terhapus(monkeypatch):
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    from app.services import tr069_service
    from app.worker import main as worker

    ids = await _make_deleted_olt_with_jobs(uuid.uuid4().hex[:8])
    deleted = []

    class _FakeAcs:
        async def get_device(self, device_id):
            return {"_id": device_id}

        async def delete_device(self, device_id):
            deleted.append(device_id)

    async def _fake_client(db):
        return _FakeAcs()

    monkeypatch.setattr(tr069_service, "_client", _fake_client)
    from conftest import park_foreign_pending_jobs, unpark_pending_jobs

    parked = await park_foreign_pending_jobs(
        [ids["cleanup"], ids["normal"]])
    try:
        claimed = await worker.claim_one()
        assert claimed is not None
        job_id, olt_id, token = claimed
        assert job_id == ids["cleanup"]
        await worker.run_job(job_id, olt_id, token)
        async with SessionLocal() as db:
            job = await db.get(Job, ids["cleanup"])
            assert job.status == "success", job.error_message
        assert len(deleted) == 1
        assert deleted[0].startswith("dev227-")
    finally:
        await unpark_pending_jobs(parked)
        await _drop_jobs(ids)


# ------------------------------------------------------------------- C2

class _ChainDb:
    def __init__(self, job):
        self._job = job

    async def get(self, model, key, **kwargs):
        return self._job

    async def execute(self, stmt, *_a, **_kw):
        # Bacaan kolom Job rantai (putaran 597), bukan db.get.
        job = self._job
        return SimpleNamespace(first=lambda: job)


def _chain_record(job_id=5):
    record = olt_onboarding._blank(datetime.now(UTC), "tes227")
    record["state"] = "running"
    for stage in record["stages"][1:]:
        stage["status"] = "success"
    first = record["stages"][0]
    first["status"] = "running"
    first["job_id"] = job_id
    first["started_at"] = datetime.now(UTC).isoformat()
    return record


def _stage_job(**overrides):
    base = dict(id=5, olt_id=42, job_type="test_connection",
                status="success", result={"cli_ok": True},
                finished_at=datetime.now(UTC), error_message=None)
    base.update(overrides)
    return SimpleNamespace(**base)


@pytest.mark.parametrize("job", [
    _stage_job(olt_id=999),                 # job OLT lain
    _stage_job(job_type="sync_onu_status"),  # tipe lain
    _stage_job(olt_id=None),
])
async def test_tahap_melepas_ikatan_job_yang_tidak_cocok(job):
    record = _chain_record()
    changed = await olt_onboarding._advance_one(_ChainDb(job), 42, record)
    assert changed is True
    first = record["stages"][0]
    # Ikatan palsu dilepas, bukan dinilai sukses dari job asing.
    assert first["job_id"] is None
    assert first["status"] == "pending"
    assert record["state"] == "running"


async def test_tahap_job_cocok_tetap_sukses():
    record = _chain_record()
    changed = await olt_onboarding._advance_one(
        _ChainDb(_stage_job()), 42, record)
    assert changed is True
    assert record["stages"][0]["status"] == "success"
    assert record["state"] == "success"


# ------------------------------------------------------------------- D1

def _static_cmds(dns):
    return za.build_onu_mode_omci_full(
        1, 1, 1, onu_mode="routing", wan_mode="static", wan_vlan=100,
        wan_ip="192.0.2.10", subnet_mask="255.255.255.0",
        gateway="192.0.2.1", dns=dns)


@pytest.mark.parametrize("dns", [
    "0.0.0.0", "255.255.255.255", "224.0.0.5", "240.0.0.5",
    "999.1.1.1", "bukan-ip",
])
def test_builder_menolak_dns_tidak_menjawab(dns):
    with pytest.raises(CommandValidationError):
        _static_cmds(dns)


@pytest.mark.parametrize("dns", ["8.8.8.8", "127.0.0.1", "192.0.2.53"])
def test_builder_menerima_dns_unicast(dns):
    cmds = _static_cmds(dns)
    assert any(f"primary-dns {dns}" in c for c in cmds)


# ------------------------------------------------------------------- D2

@pytest.mark.parametrize("oid,expected", [
    ("1.3.6.1.4.1", (1, 3, 6, 1, 4, 1)),
    (".1.3.6.1", (1, 3, 6, 1)),
    ("01.3", (1, 3)),
    ((1, 3, 6), (1, 3, 6)),
    ("-1.2.3", None),
    ("+1.2", None),
    ("1..2", None),
    ("1.2.", None),
    (" 1.2", None),
    ("1.2 ", None),
    ("١.2", None),
    ("4294967296.1", None),
    ("4294967295.1", (4294967295, 1)),
    ("", None),
    ("1.2a", None),
    ((1, -1), None),
    ((1, 4294967296), None),
])
def test_oid_tuple_ketat(oid, expected):
    assert snmp_mod._oid_tuple(oid) == expected


async def test_walk_oid_rusak_gagal_jujur(monkeypatch):
    async def fake_bulk(*args, **kwargs):
        return None, None, 0, [[("-1.2.3", 1)]]

    monkeypatch.setattr(snmp_mod, "bulkCmd", fake_bulk)
    transport = snmp_mod.SnmpTransport("192.0.2.227", "public")
    with pytest.raises(Exception) as excinfo:
        await transport.bulkwalk("1.3.6.1.4.1.3902")
    assert "OID unreadable" in str(excinfo.value)


async def test_walk_oid_sah_tetap_berjalan(monkeypatch):
    base = "1.3.6.1.4.1.3902"
    # Baris kedua adalah akhir subtree lewat OID sah yang lebih
    # besar dari baris sebelumnya.
    pages = [
        [[(f"{base}.1.1", 10)], [("1.3.6.1.4.1.9999.1", 1)]],
    ]

    async def fake_bulk(*args, **kwargs):
        return None, None, 0, pages.pop(0)

    monkeypatch.setattr(snmp_mod, "bulkCmd", fake_bulk)
    transport = snmp_mod.SnmpTransport("192.0.2.227", "public")
    rows = await transport.bulkwalk(base)
    assert rows == [(f"{base}.1.1", 10)]


# ------------------------------------------------- penjaga bug 2026-12-02

def test_penjaga_bug_2026_12_02():
    from app.drivers.zte_c320 import (
        PHASE_STATE_TO_STATUS, _decode_onu_rx_dbm, phase_state_to_status,
    )

    # Status hasil pemetaan selalu nilai enum yang sah/unknown.
    for raw in (0, 1, 2, 3, 4, 5, 6, 99, None, "x"):
        assert phase_state_to_status(raw) in (
            set(PHASE_STATE_TO_STATUS.values()) | {"unknown"})
    # Rx hasil decode adalah angka float, bukan string Decimal.
    value = _decode_onu_rx_dbm(2500)
    assert isinstance(value, float)
