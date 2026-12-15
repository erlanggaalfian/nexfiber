"""Putaran 104 (C job & worker + D integrasi device).

C1 Gerbang fase tulis lock_olt_for_write_phase meloloskan baris
   OLT yang hilang sama sekali: getattr(None, ...) menjawab
   deleted_at None dan is_active True, jadi fase tulis handler
   sinkron lanjut menulis di bawah OLT tanpa baris. Kini gagal
   tertutup dengan OltDeletedDuringJob.
C2 (C104-1) SSE kehilangan event sukses job bertransaksi panjang:
   updated_at adalah cap awal transaksi handler (heartbeat sengaja
   menahannya), jadi commit after CLI 2-4-minute time limit membawa
   updated_at jauh di belakang seed tick pertama dan suksesnya
   ditandai terkirim tanpa yield; transaksi >15-minute time limit bahkan
   commit di luar jendela overlap lama. Overlap kini 35-minute time limit
   (batas keras job 30-minute time limit + margin) dan seed tick pertama
   meValue finished_at baris terminal, not updated_at saja.
C3 (C104-2) Scrub watermark melewatkan baris terminal
   finished_at NULL warisan selamanya: cabang aged memakai
   updated_at tetapi jendela watermark mensyaratkan updated_at
   after batas bawah, padahal watermark produksi sudah monoton
   jauh di depan baris warisan. Cabang NULL kini tanpa batas
   bawah dan padam sendiri after ter-scrub.
C4 (C104-3) Satu payload/result korup bukan-objek mewedgekan
   scrub permanen: penugasan penanda on list/str meledak
   TypeError sebelum watermark maju, dan jalan berikutnya
   menabrak baris yang sama. Bentuk bukan-objek kini diganti
   penanda scrub.
C5 (C104-4) Batas keras job menandai OLT sehat unreachable:
   TimeoutError polos dari wait_for worker dihitung bukti
   konektivitas. Kini JobTimeoutError khusus (not bukti
   konektivitas, pesan operator tetap sama) dan TimeoutError
   polos keluar dari CONNECTION_ERRORS.
C6 (C104-5) Klaim is not melewatkan job tulis yang device-nya
   sedang menjalankan job tulis: backlog tulis massal satu OLT
   berputar klaim-tunda dan membuat job operator OLT lain
   kelaparan slot. claim_next kini melewatkan kandidat tulis
   selagi job tulis se-device running (NOT EXISTS, predikat
   device sama dengan probe penundaan).
C7 (C104-6) Predikat progres _defer_expired salah mengukur
   kelas SNMP dan penolakan sesi: progres SNMP only dihitung
   dari sampler dan sukses sync_unconfigured is not dihitung
   progres sesi. Pemanggil kini meneruskan progress_types per
   kelas.
C8 (C104-7) Fase pra-handler run_job is not berbatas waktu:
   lock_olt recheck menunggu FOR UPDATE tanpa batas dan
   heartbeat membuat job is not pernah stale. Recheck kini
   memakai timeout_ms terbatas plus refresh keadaan OLT.
C9 (C104-8) Retry after batas keras job bisa mendahului
   matinya thread transport zombie: backoff 15-30 seconds melawan
   thread netmiko yang hidup sampai 150 seconds sesudah
   pembatalan. JobTimeoutError kini mendapat lantai jeda retry
   180 seconds lewat min_delay mark_failed.
D1 Konstruksi SnmpEngine/UdpTransportTarget belum terbungkus
   DriverError: fd exhaustion (insiden produksi 2026-10-26)
   meledak sebelum try pemanggil dan menembus isolasi fase.
D2 HTTP 408/429 GenieACS diperlakukan deterministik padahal
   sesaat menurut semantik HTTP.
D3 Worker parameter generik TR-069 menelan path duplikat dan
   tipe asing: pertahanan worker kini sama ketatnya dengan
   validator enqueue (satu definisi GENERIC_TYPES/batas item).
D4 Validator WPA key dan token CLI menerima tanda kutip:
   token tak terkuotasi yang contains kutip bisa mengubah
   tokenisasi parser device. Kini is rejected seperti SSID.
   Tanda titik koma tetap boleh: is not ada bukti CLI ZTE
   memisah perintah dengan ';' dan password ISP sah bisa
   memuatnya.
D104-1 Refresh detail/diagnostik is not memverifikasi serial
   device on posisi: ONU pengganti di posisi sama menulis
   Rx/versi dan mengadopsi WAN/PPPoE ke baris lama. Serial
   detail-info kini diekstrak satu definisi bersama dan
   diverifikasi layanan (beda = gagal jujur tanpa output,
   unreadable = tulis DB ditahan).
D104-2 parse_onu_running_state is not memverifikasi posisi
   stanza: stanza ONU lain dari keluaran bergeser dibaca
   sebagai keadaan target. Posisi kini wajib cocok expected
   dan kedua stanza wajib sepakat.
D104-3 Snapshot ACL FiberHome menimpa Direction/WanPort
   dengan bawaan dan mengarang ALL/WAN for field hilang;
   ringkasan sama; Huawei HG6 diklasifikasi FiberHome.
   Satu pembaca aturan jujur kini dipakai snapshot+ringkasan,
   field tak terbaca membatalkan tambah, klasifikasi HG6
   menuntut manufacturer not Huawei.
D104-4 Community tulis yang gagal di tengah urutan pembuatan
   hilang permanen: kini perintah tulis dikirim ulang sekali
   dalam sesi yang sama.
D104-5 Timeout satu blok opsional menggagalkan laporan
   detail/status utuh: blok kini terisolasi, sesi teracuni
   dibuka segar, blok wajib tetap gagal jujur.
D104-6 Duplikat serial ACS diputus urutan _id: kini rank lalu
   _lastInform terbaru, seri ambigu jatuh ke fase berikutnya.
D104-7 Instance baru belum terbaca after addObject adalah
   keadaan sesaat: kini AcsError transient supaya job retry.
D104-8 Posisi hanya-Rx-OLT on fetch_optical hilang dari
   sampel: kini sampel sentinel Rx ONU None.
D104-9 Baseinfo lintas PON menimpa serial posisi lain dan
   pekerja konkuren last-wins: kini disaring per PON dan
   digabung berkonflik.
D104-10 Pengosongan field teks TR-069 ditelan validator dan
   worker: satu definisi present_fields, string kosong
   terkirim for cast string, kunci tak dikenal gagal.
D104-11 Keluaran profil berpenanda tetapi nol terparse
   dijawab daftar kosong sukses: kini DriverError jujur.
D104-12 View SNMP excluded is not diValue dan baris view
   is not dijangkar: view kini wajib mencakup subtree wajib
   tanpa excluded tumpang tindih.
D104-13 Token VLAN uplink is not sah dilewati diam-diam:
   kini daftar VLAN unreadable (None).
D104-14 ModifyRequest.vlan_id kontrak palsu dihapus; nama
   profil divalidasi sebelum suffix (None/angka is not lagi
   menjadi token sah lewat f-string).
D104-15 LANDevice.1 not dict meledak AttributeError;
   entri task not objek dijawab is not ada task pending;
   _lastInform naif meledak TypeError. Ketiganya kini
   dijaga jujur.
"""
import asyncio
import json
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import delete, select, text, update
from sqlalchemy.dialects import postgresql

from app.core.db import SessionLocal, engine
from app.core.exceptions import (
    DriverError,
    JobTimeoutError,
    OltDeletedDuringJob,
    SessionRefusedError,
    ValidationAppError,
)
from app.drivers import onu_report
from app.drivers import zte_c320 as zc
from app.drivers import zte_onu_actions as za
from app.drivers.errors import CommandValidationError
from app.drivers.transport import snmp as snmp_mod
from app.drivers.transport.snmp import SnmpTransport
from app.drivers.types import (
    DriverResult,
    ModifyRequest,
    OnuLiveDetail,
    OnuReport,
)
from app.drivers.zte_c320 import ZteC320Driver
from app.models.job import Job
from app.models.olt import Olt
from app.models.user import User
from app.repositories import job_repo, olt_repo
from app.services import genieacs_service as acs
from app.services import housekeeping_service, job_service, onu_service
from app.services import tr069_service
from app.worker import main as worker_main
from fakes_onu_detail import FakeDb, FakeJob, _onu, _pon


def _compile(stmt) -> str:
    return str(stmt.compile(
        dialect=postgresql.dialect(),
        compile_kwargs={"literal_binds": True}))


# --- C1: gerbang fase tulis gagal tertutup ---------------------------------

async def test_kunci_fase_menolak_baris_olt_hilang():
    class _Db:
        async def get(self, _model, _id):
            return None

    with pytest.raises(OltDeletedDuringJob):
        await olt_repo.lock_olt_for_write_phase(_Db(), 1)


# --- C2: SSE event sukses transaksi panjang ---------------------------------

def test_stream_overlap_menutup_batas_keras_job():
    assert job_service.STREAM_OVERLAP >= timedelta(minutes=30)


async def _first_frame(monkeypatch, jobs: dict) -> str:
    now = datetime.now(UTC)
    keys = [(job_id, job.updated_at) for job_id, job in jobs.items()]

    async def fake_keys(_cutoff, _scope):
        return list(keys)

    async def fake_fetch(ids, _scope):
        return [jobs[i] for i in ids if i in jobs]

    def fake_redact(job, _viewer):
        return SimpleNamespace(
            model_dump_json=lambda job_id=job.id: json.dumps(
                {"id": job_id}))

    monkeypatch.setattr(job_service, "_changed_keys", fake_keys)
    monkeypatch.setattr(job_service, "_fetch_jobs", fake_fetch)
    monkeypatch.setattr(job_service, "_fetch_seed_rows", fake_fetch)
    monkeypatch.setattr(job_service, "redact_job", fake_redact)
    monkeypatch.setattr(job_service, "STREAM_INTERVAL_S", 0.01)
    job_service._shutdown_requested.clear()
    agen = job_service.stream_job_events(None)
    try:
        return await asyncio.wait_for(agen.__anext__(), timeout=5)
    finally:
        await agen.aclose()


@pytest.mark.asyncio
async def test_sse_sukses_transaksi_panjang_terkirim_saat_sambung(monkeypatch):
    now = datetime.now(UTC)
    # Transaksi handler mulai 10 menit lalu (updated_at), commit
    # 5 detik lalu (finished_at): daftar klien belum memuatnya.
    job = SimpleNamespace(
        id=7, status="success",
        updated_at=now - timedelta(minutes=10),
        finished_at=now - timedelta(seconds=5))
    frame = await _first_frame(monkeypatch, {7: job})
    assert frame.startswith("event: job")
    assert '"id": 7' in frame


@pytest.mark.asyncio
async def test_sse_sukses_lama_tidak_diputar_ulang(monkeypatch):
    # Kontrak berubah putaran 304 A1 (sisa C303-2): sukses
    # lama yang masih dalam jendela overlap kini diputar
    # ulang sekali saat (re)koneksi, karena klien tidak
    # menginvalidasi query saat onopen dan job bisa saja
    # selesai selama koneksi putus >120 detik. Nama tes
    # dipertahankan sebagai penanda riwayat.
    now = datetime.now(UTC)
    job = SimpleNamespace(
        id=7, status="success",
        updated_at=now - timedelta(minutes=10),
        finished_at=now - timedelta(minutes=10))
    frame = await _first_frame(monkeypatch, {7: job})
    assert frame.startswith("event: job")
    assert '"id": 7' in frame


@pytest.mark.asyncio
async def test_sse_job_running_lama_tidak_diputar_ulang(monkeypatch):
    now = datetime.now(UTC)
    job = SimpleNamespace(
        id=7, status="running",
        updated_at=now - timedelta(minutes=10),
        finished_at=None)
    frame = await _first_frame(monkeypatch, {7: job})
    assert frame == ": ping\n\n"


# --- C3 + C4: scrub watermark dan baris racun --------------------------------

class _ScrubDb:
    def __init__(self, row_batches, watermark_days_ago=1):
        self._batches = list(row_batches)
        self.stmts = []
        self._watermark = (
            datetime.now(UTC) - timedelta(days=watermark_days_ago)
        ).isoformat()

    async def get(self, _model, _key):
        return SimpleNamespace(
            value={"finished_before": self._watermark})

    async def execute(self, stmt):
        self.stmts.append(stmt)
        if stmt.is_select and "settings" in str(stmt):
            # Baca ulang watermark di bawah kunci baris saat
            # menyimpan (putaran 263 C5).
            row = SimpleNamespace(
                value={"finished_before": self._watermark})
            return SimpleNamespace(
                scalar_one_or_none=lambda: row,
                scalars=lambda: [])
        rows = self._batches.pop(0) if self._batches else []
        return SimpleNamespace(scalars=lambda rows=rows: list(rows))

    async def commit(self):
        pass


@pytest.mark.asyncio
async def test_scrub_jendela_null_tanpa_batas_bawah():
    db = _ScrubDb([[], []])
    await housekeeping_service.scrub_sensitive_job_results(db)
    sql = _compile(db.stmts[0])
    assert "finished_at IS NULL" in sql
    # Cabang NULL tidak lagi mensyaratkan updated_at sesudah batas
    # bawah watermark; aged tetap memakai updated_at < cutoff.
    # Satu-satunya updated_at > adalah cabang cap masa depan
    # putaran 427, bukan batas bawah watermark.
    assert sql.count("updated_at >") == 1
    assert "updated_at <" in sql


@pytest.mark.asyncio
async def test_scrub_baris_racun_bukan_objek_tidak_mewedge():
    result_job = SimpleNamespace(result=["running_config"], payload=None)
    payload_job = SimpleNamespace(
        result=None, payload=[{"password": "rahasia-104"}])
    db = _ScrubDb([[result_job], [payload_job]])
    total = await housekeeping_service.scrub_sensitive_job_results(db)
    assert result_job.result == {"sensitive_scrubbed": True}
    assert payload_job.payload == {"sensitive_scrubbed": True}
    assert "rahasia-104" not in str(payload_job.payload)
    assert total == 2


# --- C5 + C9: batas keras job bukan bukti konektivitas -----------------------

@pytest.mark.asyncio
async def test_batas_keras_job_job_timeout_error(monkeypatch):
    async def slow_execute(_db, _job, _olt, _token):
        await asyncio.sleep(10)

    monkeypatch.setattr(worker_main, "JOB_TIMEOUT_S", 0.05)
    monkeypatch.setattr(worker_main, "_execute", slow_execute)
    with pytest.raises(JobTimeoutError):
        await worker_main._execute_with_heartbeat(
            None, SimpleNamespace(id=1), None, heartbeat=False)


class _OutcomeDb:
    def __init__(self, olt):
        self._olt = olt

    async def get(self, _model, _id, populate_existing=False):
        return self._olt

    async def execute(self, stmt):
        if getattr(stmt, "is_update", False) and stmt.table.name == "olts":
            # Penanda unreachable UPDATE dua kolom (591): terapkan ke
            # namespace OLT palsu seperti mutasi instance lama.
            for column, value in stmt._values.items():
                if column.key != "updated_at":
                    setattr(self._olt, column.key,
                            getattr(value, "value", value))
            return SimpleNamespace(rowcount=1)
        # Cap zombie membaca tiga kolom identitas saja (586);
        # olt fake ini tanpa host/port, sama seperti getattr lama.
        return SimpleNamespace(first=lambda: (None, None, None))


def _outcome_job(job_type="authorize_onu"):
    return SimpleNamespace(
        id=5, job_type=job_type, olt_id=8, onu_id=None,
        attempts=1, max_attempts=3)


@pytest.mark.asyncio
async def test_job_timeout_tidak_menandai_olt_unreachable():
    olt = SimpleNamespace(status="online", last_error=None)
    job = _outcome_job()
    message = await worker_main._apply_failure_outcome(
        _OutcomeDb(olt), job,
        JobTimeoutError("Job stopped at the 30-minute time limit"))
    assert message == "Job stopped at the 30-minute time limit"
    assert olt.status == "online"
    assert olt.last_error is None
    assert job.attempts == 1  # retry biasa, bukan permanen


@pytest.mark.asyncio
async def test_timeout_polos_bukan_bukti_konektivitas():
    assert TimeoutError not in worker_main.CONNECTION_ERRORS
    olt = SimpleNamespace(status="online", last_error=None)
    message = await worker_main._apply_failure_outcome(
        _OutcomeDb(olt), _outcome_job(), TimeoutError("pool timeout"))
    assert olt.status == "online"
    assert message == "Internal error while running the job"


@pytest.mark.asyncio
async def test_driver_error_timeout_tetap_menandai_unreachable():
    olt = SimpleNamespace(status="online", last_error=None)
    await worker_main._apply_failure_outcome(
        _OutcomeDb(olt), _outcome_job("sync_onu_status"),
        DriverError("SNMP get timeout"))
    assert olt.status == "unreachable"


def test_retry_floor_hanya_job_timeout():
    assert worker_main._retry_floor(JobTimeoutError("x")) == \
        worker_main.JOB_TIMEOUT_RETRY_FLOOR
    assert worker_main._retry_floor(ValueError("x")) is None
    assert worker_main.JOB_TIMEOUT_RETRY_FLOOR >= timedelta(seconds=150)


class _MarkDb:
    def __init__(self):
        self.stmt = None

    async def execute(self, stmt):
        self.stmt = stmt
        return SimpleNamespace(rowcount=1)

    async def commit(self):
        pass

    async def rollback(self):
        pass


@pytest.mark.asyncio
async def test_mark_failed_min_delay_menjadi_lantai():
    now = datetime.now(UTC)
    job = SimpleNamespace(id=5, attempts=1, max_attempts=3,
                          started_at=now)
    db = _MarkDb()
    ok = await job_repo.mark_failed(
        db, job, "time limit", "JobTimeoutError", started_at=now,
        min_delay=timedelta(seconds=180))
    assert ok is True
    params = db.stmt.compile(dialect=postgresql.dialect()).params
    run_after = next(v for k, v in params.items()
                     if k.startswith("run_after"))
    assert run_after >= now + timedelta(seconds=170)
    assert run_after <= now + timedelta(seconds=200)


@pytest.mark.asyncio
async def test_mark_failed_tanpa_min_delay_backoff_biasa():
    now = datetime.now(UTC)
    job = SimpleNamespace(id=5, attempts=1, max_attempts=3,
                          started_at=now)
    db = _MarkDb()
    await job_repo.mark_failed(db, job, "failed", "DriverError",
                               started_at=now)
    params = db.stmt.compile(dialect=postgresql.dialect()).params
    run_after = next(v for k, v in params.items()
                     if k.startswith("run_after"))
    assert run_after <= now + timedelta(seconds=60)


# --- C6: klaim melewatkan device sibuk tulis ------------------------------

def test_kondisi_klaim_memuat_not_exists_tulis():
    stmt = (
        select(Job).outerjoin(Olt, Job.olt_id == Olt.id)
        .where(job_repo._write_busy_condition()))
    sql = _compile(stmt)
    assert "EXISTS" in sql
    assert "IS NOT DISTINCT FROM" in sql
    assert "authorize_onu" in sql
    assert "running" in sql


async def _require_db() -> None:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception:
        pytest.skip("Postgres is not terjangkau")


@pytest.mark.asyncio
async def test_klaim_melewatkan_tulis_perangkat_sibuk_db():
    await _require_db()
    tag = uuid.uuid4().hex[:8]
    now = datetime.now(UTC)
    user_id = None
    olt_ids: list[int] = []
    job_ids: list[int] = []
    deferred: list[tuple[int, datetime]] = []
    try:
        async with SessionLocal() as db:
            user = User(username=f"r104_{tag}", full_name=tag,
                        password_hash="x", role="admin")
            db.add(user)
            await db.flush()
            user_id = user.id

            def make_olt(suffix, host, cli_port, snmp_port):
                return Olt(
                    name=f"r104{tag}{suffix}", host=host, vendor="zte",
                    model="C320", cli_username="x",
                    cli_password_enc=b"x", snmp_community_enc=b"x",
                    owner_id=user_id, pon_port_count=16,
                    cli_port=cli_port, snmp_port=snmp_port,
                    is_active=True)

            # Saudara satu host wajib beda cli_port (uq_olt_host_cliport,
            # pola NAT WNG/TGR); port dari tag agar sisa jalan lama
            # tidak bertabrakan.
            base_port = 20000 + (int(tag[:4], 16) % 20000)
            olt_a = make_olt("a", "192.0.2.104", base_port, None)
            olt_c = make_olt("c", "192.0.2.104", base_port + 1, None)
            olt_b = make_olt("b", "192.0.2.105", base_port, None)
            db.add_all([olt_a, olt_c, olt_b])
            await db.flush()
            olt_ids = [olt_a.id, olt_c.id, olt_b.id]

            def make_job(olt_id, status, job_type="authorize_onu"):
                return Job(
                    job_type=job_type, status=status, olt_id=olt_id,
                    payload={}, attempts=1 if status == "running" else 0,
                    run_after=now - timedelta(minutes=1),
                    started_at=now if status == "running" else None,
                    locked_at=now if status == "running" else None)

            running_a = make_job(olt_a.id, "running")
            pending_a = make_job(olt_a.id, "pending")
            pending_c = make_job(olt_c.id, "pending")
            pending_b = make_job(olt_b.id, "pending")
            db.add_all([running_a, pending_a, pending_c, pending_b])
            await db.commit()
            job_ids = [running_a.id, pending_a.id, pending_c.id,
                       pending_b.id]

        # Isolasi: claim_next memilih global, jadi job pending sisa
        # jalan tes lama di DB tes bersama akan ter-klaim lebih dulu
        # dan menggagalkan asersi tanpa hubungan dengan predikat
        # yang diuji. Tunda job asing yang siap klaim, pulihkan
        # run_after aslinya di finally.
        async with SessionLocal() as db:
            rows = (await db.execute(
                select(Job.id, Job.run_after).where(
                    Job.status == "pending",
                    Job.run_after <= now,
                    Job.id.notin_(job_ids)))).all()
            deferred = [(r.id, r.run_after) for r in rows]
            if deferred:
                await db.execute(
                    update(Job)
                    .where(Job.id.in_([d[0] for d in deferred]))
                    .values(run_after=now + timedelta(days=1)))
                await db.commit()

        async with SessionLocal() as db:
            claimed = await job_repo.claim_next(db, "r104-test")
            await db.commit()
            assert claimed is not None
            # A dilewati (tulis A berjalan). C sehost tetapi beda
            # cli_port = device fisik berbeda di belakang NAT
            # (semantik _device_olt_condition), jadi C yang diklaim,
            # bukan B yang id-nya lebih besar.
            assert claimed.id == pending_c.id

        async with SessionLocal() as db:
            claimed = await job_repo.claim_next(db, "r104-test")
            await db.commit()
            assert claimed is not None
            # C kini menjalankan tulisnya sendiri; B device lain
            # tetap bisa diklaim, A tetap dilewati.
            assert claimed.id == pending_b.id

        async with SessionLocal() as db:
            # Job baca A tetap bisa diklaim selagi tulis A berjalan.
            read_a = Job(
                job_type="refresh_onu_detail", status="pending",
                olt_id=olt_a.id, payload={},
                run_after=now - timedelta(minutes=1))
            db.add(read_a)
            await db.commit()
            job_ids.append(read_a.id)
            claimed = await job_repo.claim_next(db, "r104-test")
            await db.commit()
            assert claimed is not None
            assert claimed.id == read_a.id
    finally:
        async with SessionLocal() as db:
            for jid, run_after in deferred:
                await db.execute(
                    update(Job).where(Job.id == jid)
                    .values(run_after=run_after))
            if job_ids:
                await db.execute(
                    delete(Job).where(Job.id.in_(job_ids)))
            if olt_ids:
                await db.execute(
                    delete(Olt).where(Olt.id.in_(olt_ids)))
            if user_id:
                await db.execute(
                    delete(User).where(User.id == user_id))
            await db.commit()


def test_predikat_sibuk_tulis_berkorelasi_bukan_cross_join():
    # Regresi putaran 105: bentuk IN bersarang lama mengompilasi
    # subquery saudara menjadi "FROM olts AS olts_1, olts" (cross
    # join), sehingga satu job tulis berjalan memblokir klaim tulis
    # di semua OLT. Predikat harus JOIN saudara di dalam EXISTS dan
    # berkorelasi ke Olt kandidat.
    stmt = (
        select(Job.id)
        .outerjoin(Olt, Job.olt_id == Olt.id)
        .where(job_repo._write_busy_condition())
    )
    sql = str(stmt.compile(dialect=postgresql.dialect()))
    assert "FROM olts AS olts_1, olts" not in sql
    assert "JOIN olts AS olts_1" in sql
    assert "olts_1.host = olts.host" in sql


# --- C7: progres penundaan per kelas ------------------------------------------

class _ScalarDb:
    def __init__(self, value):
        self._value = value
        self.stmt = None

    async def scalar(self, stmt):
        self.stmt = stmt
        return self._value


@pytest.mark.asyncio
async def test_progres_snmp_mencakup_job_berkala():
    now = datetime.now(UTC)
    db = _ScalarDb(now - timedelta(minutes=5))
    expired = await worker_main._defer_expired(
        db, SimpleNamespace(), worker_main.SNMP_ONLY_JOBS,
        created_at=now - timedelta(minutes=40), olt_id=8, job_id=99,
        progress_types=worker_main.SNMP_ONLY_JOBS)
    assert expired is False
    sql = _compile(db.stmt)
    assert "sync_onu_status" in sql
    assert "NOT IN" not in sql


@pytest.mark.asyncio
async def test_progres_tulis_tetap_mengecualikan_berkala():
    now = datetime.now(UTC)
    db = _ScalarDb(now - timedelta(minutes=5))
    await worker_main._defer_expired(
        db, SimpleNamespace(), worker_main.WRITE_CLI_JOBS,
        created_at=now - timedelta(minutes=40), olt_id=8, job_id=99)
    sql = _compile(db.stmt)
    assert "NOT IN" in sql
    assert "sync_olt_metrics" in sql


def test_progres_sesi_mencakup_unconfigured_bukan_metrik():
    assert "sync_unconfigured" in worker_main.SESSION_PROGRESS_TYPES
    assert "sync_olt_metrics" not in worker_main.SESSION_PROGRESS_TYPES
    assert "authorize_onu" in worker_main.SESSION_PROGRESS_TYPES


@pytest.mark.asyncio
async def test_defer_expired_tanpa_progres_kedaluwarsa():
    now = datetime.now(UTC)
    db = _ScalarDb(now - timedelta(minutes=40))
    expired = await worker_main._defer_expired(
        db, SimpleNamespace(), worker_main.SNMP_ONLY_JOBS,
        created_at=now - timedelta(minutes=40), olt_id=8, job_id=99,
        progress_types=worker_main.SNMP_ONLY_JOBS)
    assert expired is True


# --- C8: recheck worker berbatas waktu ----------------------------------------

@pytest.mark.asyncio
async def test_recheck_worker_memakai_timeout_kunci(monkeypatch):
    now = datetime.now(UTC)
    token = now
    job = SimpleNamespace(
        id=11, job_type="tr069_refresh", status="running",
        started_at=token, created_at=now, created_by=None,
        onu_id=None, olt_id=8)
    olt = SimpleNamespace(
        id=8, deleted_at=None, is_active=True, host="192.0.2.8",
        cli_port=23, snmp_port=161)
    captured: dict = {}

    class _RunDb:
        async def get(self, model, _id, populate_existing=False):
            if model is Job:
                return job
            if model is Olt:
                captured["olt_populate"] = populate_existing
                return olt
            return None

        async def commit(self):
            pass

        async def rollback(self):
            pass

    class _SessionCtx:
        async def __aenter__(self):
            return _RunDb()

        async def __aexit__(self, *_exc):
            return False

    async def fake_lock(_db, _olt_id, timeout_ms=None):
        captured["timeout_ms"] = timeout_ms
        # Putaran 109: recheck memakai try_lock_olt (baris, terkunci).
        return olt, True

    async def fake_hb(_job_id, stop, _token):
        await stop.wait()

    async def fake_execute(*_a, **_kw):
        captured["executed"] = True

    monkeypatch.setattr(worker_main, "SessionLocal",
                        lambda: _SessionCtx())
    monkeypatch.setattr(worker_main.olt_repo, "try_lock_olt", fake_lock)
    monkeypatch.setattr(worker_main, "_heartbeat_loop", fake_hb)
    monkeypatch.setattr(worker_main, "_execute_with_heartbeat",
                        fake_execute)
    await worker_main.run_job(11, 8, token)
    assert captured["timeout_ms"] == 1000
    assert captured["olt_populate"] is True
    assert captured["executed"] is True


# --- D1: konstruksi SNMP terbungkus DriverError -------------------------------

def _boom_engine():
    raise OSError("fd habis")


@pytest.mark.asyncio
async def test_snmp_engine_gagal_driver_error(monkeypatch):
    monkeypatch.setattr(snmp_mod, "SnmpEngine", _boom_engine)
    transport = SnmpTransport("192.0.2.1", "public")
    with pytest.raises(DriverError, match="engine failed to be created"):
        await transport.get("1.3.6.1.2.1.1.3.0")
    with pytest.raises(DriverError, match="engine failed to be created"):
        await transport.bulkwalk("1.3.6.1.2.1.1")


def test_snmp_target_gagal_driver_error(monkeypatch):
    def boom_target(*_a, **_kw):
        raise ValueError("port di luar rentang")

    monkeypatch.setattr(snmp_mod, "UdpTransportTarget", boom_target)
    transport = SnmpTransport("192.0.2.1", "public", port=161)
    with pytest.raises(DriverError, match="target"):
        transport._target()


@pytest.mark.asyncio
async def test_snmp_get_target_gagal_tidak_dibungkus_ganda(monkeypatch):
    def boom_target(*_a, **_kw):
        raise ValueError("port di luar rentang")

    monkeypatch.setattr(snmp_mod, "UdpTransportTarget", boom_target)
    transport = SnmpTransport("192.0.2.1", "public", port=161)
    with pytest.raises(DriverError) as excinfo:
        await transport.get("1.3.6.1.2.1.1.3.0")
    assert "target" in str(excinfo.value)
    assert "gagal: DriverError" not in str(excinfo.value)


# --- D2: 408/429 sesaat --------------------------------------------------------

@pytest.mark.asyncio
@pytest.mark.parametrize("status,transient", [
    (408, True), (429, True), (500, True), (400, False), (404, False),
])
async def test_genieacs_status_transient(status, transient):
    def handler(_request):
        return httpx.Response(status, json={})

    client = acs.GenieAcsClient(
        "http://127.0.0.1:7559", transport=httpx.MockTransport(handler))
    with pytest.raises(acs.AcsError) as excinfo:
        await client._request_status("GET", "/devices")
    assert excinfo.value.transient is transient
    assert excinfo.value.status == status


# --- D3: pertahanan worker parameter generik -----------------------------------

class _GenericClient:
    def __init__(self):
        self.calls = []

    async def set_params(self, _device_id, param_values, timeout=15.0):
        self.calls.append(param_values)
        return False


_PATH = "InternetGatewayDevice.LANDevice.1.WLANConfiguration.1.SSID"


@pytest.mark.asyncio
async def test_generic_path_duplikat_ditolak_worker():
    client = _GenericClient()
    with pytest.raises(acs.AcsError):
        await acs.edit_generic_params(client, "d1", [
            {"path": _PATH, "value": "satu", "type": "xsd:string"},
            {"path": _PATH, "value": "dua", "type": "xsd:string"},
        ])
    assert client.calls == []


@pytest.mark.asyncio
async def test_generic_tipe_asing_ditolak_worker():
    client = _GenericClient()
    with pytest.raises(acs.AcsError):
        await acs.edit_generic_params(client, "d1", [
            {"path": _PATH, "value": "1.5", "type": "xsd:float"}])
    assert client.calls == []


@pytest.mark.asyncio
async def test_generic_nilai_teks_wajib_teks():
    client = _GenericClient()
    for bad in (123, {"a": 1}, ["x"], True):
        with pytest.raises(acs.AcsError):
            await acs.edit_generic_params(client, "d1", [
                {"path": _PATH, "value": bad, "type": "xsd:string"}])
    assert client.calls == []


@pytest.mark.asyncio
async def test_generic_datetime_divalidasi_worker():
    client = _GenericClient()
    with pytest.raises(acs.AcsError):
        await acs.edit_generic_params(client, "d1", [
            {"path": _PATH, "value": "bukan-tanggal",
             "type": "xsd:dateTime"}])
    res = await acs.edit_generic_params(client, "d1", [
        {"path": _PATH, "value": "2026-12-06T10:00:00Z",
         "type": "xsd:dateTime"}])
    assert res["sent"] == [_PATH]


@pytest.mark.asyncio
async def test_generic_batas_item_worker():
    client = _GenericClient()
    items = [{"path": f"{_PATH}{i}", "value": "x",
              "type": "xsd:string"}
             for i in range(acs.GENERIC_MAX_ITEMS + 1)]
    with pytest.raises(acs.AcsError):
        await acs.edit_generic_params(client, "d1", items)
    assert client.calls == []


@pytest.mark.asyncio
async def test_generic_campuran_sah_tetap_terkirim():
    client = _GenericClient()
    res = await acs.edit_generic_params(client, "d1", [
        {"path": _PATH, "value": "SSID-BARU", "type": "xsd:string"},
        {"path": "InternetGatewayDevice.LANDevice.1."
                 "WLANConfiguration.1.Enable",
         "value": True, "type": "xsd:boolean"},
        {"path": "InternetGatewayDevice.LANDevice.1."
                 "WLANConfiguration.1.Channel",
         "value": 6, "type": "xsd:unsignedInt"},
    ])
    assert res["failed"] == []
    assert len(client.calls) == 1
    assert client.calls[0][_PATH] == ("SSID-BARU", "xsd:string")


def test_generic_satu_definisi_enqueue_worker():
    assert tr069_service._GENERIC_TYPES is acs.GENERIC_TYPES


# --- D4: tanda kutip pada token/kunci ------------------------------------------

def test_wpa_key_tanda_kutip_ditolak():
    with pytest.raises(CommandValidationError):
        za.validate_wpa_key('abc"def123')
    # Titik koma ditolak sejak putaran 323 D3 (premis pemisah
    # perintah parser device putaran 299 D2 mengalahkan
    # penilaian lama tes ini); simbol lain tetap sah.
    with pytest.raises(CommandValidationError):
        za.validate_wpa_key("Abc;123!@#")
    assert za.validate_wpa_key("Abc!123@#x") == "Abc!123@#x"


def test_build_wifi_tanda_kutip_ditolak():
    with pytest.raises(CommandValidationError):
        za.build_wifi_port(
            1, 1, 1, wifi_port=1, enabled=True, mode="bridge",
            vlan_id=100, allowed_vlans=None, ssid="SSID",
            auth_mode="wpa2", password='kunci"123', dhcp="none")


def test_token_cli_tanda_kutip_ditolak():
    with pytest.raises(CommandValidationError):
        za._validate_cli_token('user"name', "Username PPPoE")
    # Titik koma ikut ditolak sejak putaran 299 D2 (aturan
    # token proyek sendiri di core.pppoe mengeluarkannya;
    # putusan lama yang meloloskannya digantikan).
    with pytest.raises(CommandValidationError):
        za._validate_cli_token("user;name", "Username PPPoE")


# --- D104-2: posisi stanza running-state -------------------------------------

_RUNNING_OK = (
    "interface gpon-onu_1/2/3:46\n"
    "  name TEST\n"
    "  tcont 1 profile 50M\n"
    "!\n"
    "pon-onu-mng gpon-onu_1/2/3:46\n"
    "  ip-host 1 dhcp-enable enable\n"
    "!\n"
)


def test_running_state_posisi_cocok_terbaca():
    iface, mng = zc.parse_onu_running_state(
        _RUNNING_OK, expected=(2, 3, 46))
    assert iface is not None and iface["name"] == "TEST"
    assert mng is not None and 1 in mng["ip_host"]


def test_running_state_stanza_onu_lain_ditolak():
    iface, mng = zc.parse_onu_running_state(
        _RUNNING_OK, expected=(2, 3, 47))
    assert iface is None
    assert mng is None


def test_running_state_stanza_tidak_sepakat_ditolak():
    shifted = _RUNNING_OK.replace(
        "pon-onu-mng gpon-onu_1/2/3:46", "pon-onu-mng gpon-onu_1/2/3:47")
    iface, mng = zc.parse_onu_running_state(shifted)
    assert iface is None
    assert mng is None


# --- D104-9: gabungan baseinfo berkonflik -------------------------------------

def test_merge_baseinfo_serial_konflik_tidak_ter_resolve():
    dst = {(6, 1, 1): ("ZTEGC0000001", "F660")}
    zc._merge_baseinfo(dst, {(6, 1, 1): ("ZTEGC0000002", "F660")})
    assert dst[(6, 1, 1)] == (None, "F660")


def test_merge_baseinfo_tipe_konflik_tipe_none():
    dst = {(6, 1, 1): ("ZTEGC0000001", "F660")}
    zc._merge_baseinfo(dst, {(6, 1, 1): ("ZTEGC0000001", "F609")})
    assert dst[(6, 1, 1)] == ("ZTEGC0000001", None)


def test_merge_baseinfo_baru_dan_identik():
    dst = {(6, 1, 1): ("ZTEGC0000001", "F660")}
    zc._merge_baseinfo(dst, {(6, 1, 1): ("ZTEGC0000001", "F660"),
                             (6, 2, 1): ("ZTEGC0000009", "F609")})
    assert dst == {(6, 1, 1): ("ZTEGC0000001", "F660"),
                   (6, 2, 1): ("ZTEGC0000009", "F609")}


# --- D104-5: isolasi blok laporan detail/status --------------------------------

def _zc_driver() -> ZteC320Driver:
    return ZteC320Driver(
        host="192.0.2.1", cli_username="u", cli_password="p",
        cli_protocol="telnet", cli_port=23, snmp_community="c",
        snmp_port=161)


class _BlockCli:
    def __init__(self, replies, fail_on=(), exc=None):
        self.replies = replies
        self.fail_on = fail_on
        self.exc = exc
        self._broken = False
        self.commands: list[str] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False

    async def show(self, command, read_timeout=60):
        self.commands.append(command)
        for key in self.fail_on:
            if key in command:
                self._broken = True
                raise self.exc or DriverError(
                    "Timeout reading OLT output")
        for key, value in self.replies.items():
            if key in command:
                return value
        return ""

    send_command = show


def _install_cli(driver, replies, fail_on=(), exc=None):
    sessions: list[_BlockCli] = []

    def open_cli():
        cli = _BlockCli(replies, fail_on, exc)
        sessions.append(cli)
        return cli

    driver._open_cli = open_cli  # noqa: SLF001 - test seam
    return sessions


_DETAIL_OK = (
    "Phase state: working\n"
    "Serial number: ZTEGC1234567\n"
    "ONU RX power: -20.50(dbm)\n"
)


@pytest.mark.asyncio
async def test_detail_blok_opsional_timeout_sesi_segar():
    driver = _zc_driver()
    sessions = _install_cli(driver, {
        "detail-info": _DETAIL_OK,
        "equip": "Version: V1.0\n",
        "running-config interface": "interface gpon-onu_1/4/1:11\n name T\n",
    }, fail_on=("attenuation",))
    detail = await driver.fetch_onu_detail(4, 1, 11)
    assert detail.rx_power_dbm == -20.5
    assert detail.serial_number == "ZTEGC1234567"
    # Sesi teracuni timeout atenuasi ditutup; equip+config dibaca
    # di sesi segar, bukan sesi rusak yang sama.
    assert len(sessions) == 2
    assert any("equip" in c for c in sessions[1].commands)


@pytest.mark.asyncio
async def test_detail_blok_wajib_gagal_tetap_gagal():
    driver = _zc_driver()
    _install_cli(driver, {}, fail_on=("detail-info",))
    with pytest.raises(DriverError):
        await driver.fetch_onu_detail(4, 1, 11)


@pytest.mark.asyncio
async def test_detail_penolakan_sesi_diteruskan():
    driver = _zc_driver()
    _install_cli(driver, {"detail-info": _DETAIL_OK},
                 fail_on=("attenuation",),
                 exc=SessionRefusedError("sesi ditolak"))
    with pytest.raises(SessionRefusedError):
        await driver.fetch_onu_detail(4, 1, 11)


@pytest.mark.asyncio
async def test_status_blok_opsional_timeout_laporan_tetap():
    driver = _zc_driver()
    sessions = _install_cli(
        driver, {"detail-info": _DETAIL_OK}, fail_on=("attenuation",))
    report = await driver.fetch_onu_status_report(4, 1, 11)
    assert report.view == "status"
    assert report.serial_number == "ZTEGC1234567"
    assert len(sessions) == 2


@pytest.mark.asyncio
async def test_blok_opsional_tanpa_racun_sesi_sama():
    driver = _zc_driver()
    sessions = _install_cli(driver, {"satu": "1", "tiga": "3"},
                            fail_on=("dua",))
    # Kegagalan tanpa _broken (mis. keluaran terpotong): sesi
    # yang sama dipakai ulang, blok gagal menjawab kosong.
    for cli in sessions:
        pass

    class _SoftCli(_BlockCli):
        async def show(self, command, read_timeout=60):
            if "dua" in command:
                raise DriverError("keluaran terpotong")
            return await super().show(command, read_timeout)

    soft: list[_SoftCli] = []

    def open_soft():
        cli = _SoftCli({"satu": "1", "tiga": "3"})
        soft.append(cli)
        return cli

    driver._open_cli = open_soft  # noqa: SLF001 - test seam
    outputs = await driver._read_blocks_isolated(
        [("satu", 60), ("dua", 60), ("tiga", 60)],
        required=frozenset({0}))
    assert outputs == ["1", "", "3"]
    assert len(soft) == 1


# --- D104-8: posisi hanya Rx OLT menjadi sampel sentinel -----------------------

@pytest.mark.asyncio
async def test_optical_posisi_olt_saja_sentinel(monkeypatch):
    driver = _zc_driver()
    ifx = 285279745  # PON 6/1 skema 1082.500
    pon_ifx = zc.encode_pon_ifindex(6, 1)

    async def fake_bulkwalk(base_oid):
        if base_oid == zc.OID_ONU_RX_POWER:
            return [(f"{zc.OID_ONU_RX_POWER}.{ifx}.1.1", 5470)]
        if base_oid == zc.OID_OLT_RX_POWER:
            return [
                (f"{zc.OID_OLT_RX_POWER}.{ifx}.1", -23768),
                (f"{zc.OID_OLT_RX_POWER}.{ifx}.2", -25000),
                # Posisi 3 konflik dua nilai: dikeluarkan.
                (f"{zc.OID_OLT_RX_POWER}.{ifx}.3", -20000),
                (f"{zc.OID_OLT_RX_POWER}.{ifx}.3", -21000),
            ]
        if base_oid == zc.OID_ONU_SERIAL:
            return [(f"{zc.OID_ONU_SERIAL}.{pon_ifx}.2", "ZTEGC0000002")]
        return []

    monkeypatch.setattr(driver._snmp, "bulkwalk", fake_bulkwalk)
    samples = await driver.fetch_optical(None, None)
    by_pos = {(s.slot, s.port, s.onu_id): s for s in samples}
    assert set(by_pos) == {(6, 1, 1), (6, 1, 2)}
    assert by_pos[(6, 1, 1)].rx_power_dbm == -19.06
    assert by_pos[(6, 1, 1)].olt_rx_power_dbm == -23.77
    sentinel = by_pos[(6, 1, 2)]
    assert sentinel.rx_power_dbm is None
    assert sentinel.olt_rx_power_dbm == -25.0
    assert sentinel.serial_number == "ZTEGC0000002"
    # Filter PON berlaku juga untuk sentinel.
    assert await driver.fetch_optical(6, 2) == []


# --- D104-11/12/13/14: penjaga parser profil/view/uplink/kontrak ---------------

def test_profil_berpenanda_nol_terparse_gagal_jujur():
    with pytest.raises(DriverError, match="could not be parsed"):
        zc._profiles_or_honest_error(
            "show gpon profile tcont", "Profile name :FOO\n", [],
            gpon=True)
    with pytest.raises(DriverError, match="could not be parsed"):
        zc._profiles_or_honest_error(
            "include", "profile tcont FOO type 5\n", [], gpon=False)
    assert zc._profiles_or_honest_error("x", "", [], gpon=True) == []
    assert zc._profiles_or_honest_error(
        "x", "tidak ada profil", [], gpon=False) == []


@pytest.mark.asyncio
async def test_list_profil_format_bergeser_gagal():
    driver = _zc_driver()
    _install_cli(driver, {"profile tcont": "Profile name :FOO\n"})
    with pytest.raises(DriverError, match="could not be parsed"):
        await driver.list_traffic_profiles()


@pytest.mark.asyncio
async def test_list_profil_kosong_sah():
    driver = _zc_driver()
    _install_cli(driver, {})
    assert await driver.list_traffic_profiles() == []


def test_view_snmp_excluded_memblokir():
    assert zc.parse_snmp_view(
        "snmp-server view allview 1.3 included\n") == "allview"
    assert zc.parse_snmp_view(
        "snmp-server view allview 1.3 included\n"
        "snmp-server view allview 1.3.6.1.4.1.3902 excluded\n") is None
    assert zc.parse_snmp_view(
        "snmp-server view v1 1.3.6.1.2.1 included\n"
        "snmp-server view v1 1.3.6.1.4.1.3902 included\n") == "v1"
    assert zc.parse_snmp_view(
        "snmp-server view v1 1.3 included\n"
        "snmp-server view v1 1.3.6.1.2.1.2 excluded\n") is None
    # Excluded di luar subtree wajib tidak memblokir.
    assert zc.parse_snmp_view(
        "snmp-server view v1 1.3 included\n"
        "snmp-server view v1 1.3.6.1.4.1.9999 excluded\n") == "v1"
    # Baris tidak dijangkar awal baris bukan baris view.
    assert zc.parse_snmp_view(
        "catatan snmp-server view v1 1.3 included\n") is None


def test_uplink_token_vlan_tidak_sah_tidak_terbaca():
    ok = zc.parse_uplink_config(
        "interface xgei-1/1/1\n switchport vlan 10,20-22 tag\n!\n")
    entry = next(iter(ok.values()))
    assert entry["tagged_vlans"] == "10,20,21,22"
    for bad in ("10,abc", "20-10", "4095", "0"):
        out = zc.parse_uplink_config(
            f"interface xgei-1/1/1\n switchport vlan {bad} tag\n!\n")
        entry = next(iter(out.values()))
        assert entry["tagged_vlans"] is None, bad
        assert entry["untagged_vlans"] is None, bad


def test_modify_request_tanpa_vlan_id():
    assert not hasattr(ModifyRequest(1, 1, 1), "vlan_id")
    with pytest.raises(TypeError):
        ModifyRequest(1, 1, 1, vlan_id=100)


@pytest.mark.asyncio
async def test_buat_profil_nama_tidak_sah_ditolak():
    driver = _zc_driver()
    for bad in (None, 123, "a b", "x" * 63):
        with pytest.raises(CommandValidationError):
            await driver.create_traffic_profile(bad, "upload", 1000)


@pytest.mark.asyncio
async def test_buat_profil_nama_sah_suffix():
    driver = _zc_driver()
    _install_cli(driver, {})
    captured: dict = {}

    async def fake_send(_cli, commands, persist=False, **_kw):
        captured["commands"] = commands
        return DriverResult(success=True, raw_command="", raw_output="")

    driver._send_config = fake_send  # noqa: SLF001 - test seam
    await driver.create_traffic_profile("PAKET", "upload", 1000)
    assert any("profile tcont PAKET_UP" in c
               for c in captured["commands"])


# --- D104-4: community tulis dibuat ulang sekali --------------------------------

def _community_driver(monkeypatch, rereads):
    driver = _zc_driver()
    _install_cli(driver, {})
    generated = iter(["readcomm104", "writecomm104"])
    monkeypatch.setattr(
        zc, "_generate_community", lambda: next(generated))
    reads = list(rereads)

    async def fake_read_config(_cli):
        return reads.pop(0)

    sent: list[list[str]] = []

    async def fake_send(_cli, commands, persist=False, **_kw):
        sent.append(list(commands))
        return DriverResult(success=True, raw_command="", raw_output="")

    async def fake_verify(_community, _port, _version):
        return True

    driver._read_snmp_config = fake_read_config  # noqa: SLF001
    driver._send_config = fake_send  # noqa: SLF001
    driver._verify_snmp_community = fake_verify  # noqa: SLF001
    return driver, sent


@pytest.mark.asyncio
async def test_community_tulis_dikirim_ulang(monkeypatch):
    read_line = "snmp-server community readcomm104 view allview ro\n"
    both = read_line + \
        "snmp-server community writecomm104 view allview rw\n"
    driver, sent = _community_driver(monkeypatch, [
        ("", None, None),
        (read_line, "readcomm104", None),
        (both, "readcomm104", "writecomm104"),
    ])
    result = await driver.ensure_snmp_communities()
    assert result == ("readcomm104", "writecomm104", True, True, True)
    assert sent[0] == zc.build_snmp_community_commands(
        "readcomm104", "writecomm104", None)
    # Kirim ulang hanya perintah tulisnya, bukan seluruh urutan.
    assert sent[1] == [
        "snmp-server community writecomm104 view allview rw"]


@pytest.mark.asyncio
async def test_community_tulis_tetap_hilang_gagal_jujur(monkeypatch):
    read_line = "snmp-server community readcomm104 view allview ro\n"
    driver, _sent = _community_driver(monkeypatch, [
        ("", None, None),
        (read_line, "readcomm104", None),
        (read_line, "readcomm104", None),
    ])
    with pytest.raises(DriverError, match="write"):
        await driver.ensure_snmp_communities()


# --- D104-7 + D104-15: penjaga bentuk ACS ---------------------------------------

def test_instance_baru_belum_terbaca_transient():
    err = acs.new_instance_unread_error("belum terbaca")
    assert isinstance(err, acs.AcsError)
    assert err.transient is True


def test_parse_last_inform_jujur():
    aware = acs.parse_last_inform("2026-12-06T10:00:00Z")
    assert aware == datetime(2026, 12, 6, 10, 0, tzinfo=UTC)
    naive = acs.parse_last_inform("2026-12-06T10:00:00")
    assert naive == aware
    assert acs.parse_last_inform("bukan-tanggal") is None
    assert acs.parse_last_inform(None) is None
    assert acs.parse_last_inform(12345) is None


def test_device_summary_lan_rusak_tidak_meledak():
    summary = acs.device_summary(
        {"InternetGatewayDevice": {"LANDevice": {"1": "rusak"}}})
    assert summary["wlan"] == []
    summary = acs.device_summary(
        {"InternetGatewayDevice": {"LANDevice": "rusak"}})
    assert summary["wlan"] == []


@pytest.mark.asyncio
async def test_task_pending_entri_bukan_objek_galat(monkeypatch):
    client = acs.GenieAcsClient()

    async def fake_request(_method, _path, body=None, timeout=10.0):
        return ["bukan-objek"]

    monkeypatch.setattr(client, "_request", fake_request)
    with pytest.raises(acs.AcsError) as excinfo:
        await client._has_pending_task("d1", "reboot")
    assert excinfo.value.transient is True


@pytest.mark.asyncio
async def test_task_pending_terbaca(monkeypatch):
    client = acs.GenieAcsClient()

    async def fake_request(_method, _path, body=None, timeout=10.0):
        # Baris task GenieACS selalu membawa field device pemiliknya;
        # fake menyertakannya sejak putaran 140 D1 memverifikasi
        # baris daftar task menunjuk device yang diminta.
        return [{"name": "reboot", "device": "d1"},
                {"name": "addObject", "device": "d1",
                 "objectName": "X.Rule"}]

    monkeypatch.setattr(client, "_request", fake_request)
    assert await client._has_pending_task("d1", "reboot") is True
    assert await client._has_pending_task("d1", "factoryReset") is False
    assert await client._has_pending_task(
        "d1", "addObject", "X.Rule") is True
    assert await client._has_pending_task(
        "d1", "addObject", "X.Lain") is False


# --- D104-6: pemilihan device ACS duplikat ---------------------------------------

def _acs_raw(serial, last_inform):
    return {
        "_id": "X",
        "_lastInform": last_inform,
        "InternetGatewayDevice": {"DeviceInfo": {
            "SerialNumber": {"_value": serial}}},
    }


def test_pick_device_rank_mengalahkan_recency():
    old_direct = _acs_raw("ZTEGC1234567", "2026-12-01T10:00:00Z")
    new_alt = _acs_raw("ZTEGC1234567", "2026-12-06T10:00:00Z")
    picked = acs._pick_verified_device(
        [(1, "alt", new_alt), (0, "direct", old_direct)])
    assert picked[0] == "direct"


def test_pick_device_recency_memutus_seri():
    stale = _acs_raw("ZTEGC1234567", "2026-12-01T10:00:00Z")
    fresh = _acs_raw("ZTEGC1234567", "2026-12-06T10:00:00Z")
    picked = acs._pick_verified_device(
        [(0, "AAAA", stale), (0, "CCCC", fresh)])
    assert picked[0] == "CCCC"


def test_pick_device_ambigu_menjawab_none():
    same = "2026-12-06T10:00:00Z"
    assert acs._pick_verified_device([
        (0, "AAAA", _acs_raw("ZTEGC1234567", same)),
        (0, "CCCC", _acs_raw("ZTEGC1234567", same)),
    ]) is None
    assert acs._pick_verified_device([
        (0, "AAAA", _acs_raw("ZTEGC1234567", "rusak")),
        (0, "CCCC", _acs_raw("ZTEGC1234567", None)),
    ]) is None
    assert acs._pick_verified_device([]) is None


def _find_client(monkeypatch, raws):
    client = acs.GenieAcsClient()
    rows = [{"_id": device_id} for device_id in raws]

    async def fake_request(_method, _path, body=None, timeout=10.0):
        return list(rows)

    async def fake_get(device_id, timeout=10.0):
        return raws[device_id]

    monkeypatch.setattr(client, "_request", fake_request)
    monkeypatch.setattr(client, "get_device", fake_get)
    return client


@pytest.mark.asyncio
async def test_find_device_duplikat_pilih_terbaru(monkeypatch):
    raws = {
        "AAAA-BBBB-ZTEGC1234567": _acs_raw(
            "ZTEGC1234567", "2026-12-01T10:00:00Z"),
        "CCCC-DDDD-ZTEGC1234567": _acs_raw(
            "ZTEGC1234567", "2026-12-06T10:00:00Z"),
    }
    client = _find_client(monkeypatch, raws)
    assert await client.find_device_id("ZTEGC1234567") == \
        "CCCC-DDDD-ZTEGC1234567"


@pytest.mark.asyncio
async def test_find_device_duplikat_ambigu_none(monkeypatch):
    same = "2026-12-06T10:00:00Z"
    raws = {
        "AAAA-BBBB-ZTEGC1234567": _acs_raw("ZTEGC1234567", same),
        "CCCC-DDDD-ZTEGC1234567": _acs_raw("ZTEGC1234567", same),
    }
    client = _find_client(monkeypatch, raws)
    assert await client.find_device_id("ZTEGC1234567") is None


# --- D104-1: verifikasi serial detail/diagnostik ---------------------------------

def test_parse_detail_serial_semantik():
    assert onu_report.parse_detail_serial("Phase state: working\n") is None
    assert onu_report.parse_detail_serial(
        "Serial number: ztegc1234567\n") == "ZTEGC1234567"
    assert onu_report.parse_detail_serial(
        "Serial number: READY\n") == ""
    assert onu_report.parse_detail_serial(
        "Serial number: ZTEGC1111111\n"
        "Serial number: ZTEGC2222222\n") == ""
    assert onu_report.parse_detail_serial(
        "Serial number: ZTEGC1234567\n"
        "Serial number: ZTEGC1234567\n") == "ZTEGC1234567"


def test_parser_detail_memuat_serial():
    detail = zc._parse_onu_detail_info(_DETAIL_OK)
    assert detail.serial_number == "ZTEGC1234567"
    assert zc._parse_onu_detail_info(
        "Phase state: working\n").serial_number is None


def test_blok_registrasi_serial_tidak_sah():
    block = onu_report.registration_block(
        "Type: F660\nSerial number: READY\n", "1/4/1", 11)
    assert block == onu_report.NOT_REPORTED
    block = onu_report.registration_block(
        "Type: F660\nSerial number: ZTEGC1234567\n", "1/4/1", 11)
    assert "sn ZTEGC1234567" in block


def test_verdict_serial_posisi():
    onu = _onu()
    assert onu_service._position_serial_verdict(None, onu) == "legacy"
    assert onu_service._position_serial_verdict("", onu) == "unverified"
    assert onu_service._position_serial_verdict(
        "ZTEGC1234567", onu) == "ok"
    with pytest.raises(DriverError, match="ONU serial"):
        onu_service._position_serial_verdict("ZTEG99999999", onu)


def _service_onu(monkeypatch):
    onu, pon = _onu(), _pon()
    onu.rx_power_dbm = -30.0
    onu.wan_vlan = 99
    onu.pppoe_username = "lama"

    async def fake_load(_db, _job):
        return onu, pon

    async def noop(*_a, **_kw):
        return None

    monkeypatch.setattr(onu_service, "_load", fake_load)
    monkeypatch.setattr(onu_service, "log_activity", noop)
    return onu


class _DetailDriver:
    def __init__(self, detail=None, report=None):
        self._detail = detail
        self._report = report

    async def fetch_onu_detail(self, _slot, _port, _onu_id):
        return self._detail

    async def fetch_onu_running_config(self, _slot, _port, _onu_id):
        return self._report

    async def fetch_onu_status_report(self, _slot, _port, _onu_id):
        return self._report

    async def fetch_onu_software_report(self, _slot, _port, _onu_id):
        return self._report


def _live_detail(serial):
    return OnuLiveDetail(
        serial_number=serial, phase_state="working",
        rx_power_dbm=-20.0, running_config="cfg", raw_command="cmd")


@pytest.mark.asyncio
async def test_refresh_serial_beda_gagal_tanpa_tulis(monkeypatch):
    onu = _service_onu(monkeypatch)
    driver = _DetailDriver(detail=_live_detail("ZTEG99999999"))
    with pytest.raises(DriverError, match="ONU serial"):
        await onu_service.refresh_onu_detail(FakeDb(), FakeJob(), driver)
    assert onu.rx_power_dbm == -30.0


@pytest.mark.asyncio
async def test_refresh_serial_tak_terbaca_tahan_tulis(monkeypatch):
    onu = _service_onu(monkeypatch)
    driver = _DetailDriver(detail=_live_detail(""))
    out = await onu_service.refresh_onu_detail(FakeDb(), FakeJob(), driver)
    assert out["rx_power_dbm"] == -20.0  # laporan tetap kembali
    assert onu.rx_power_dbm == -30.0  # tulis DB ditahan
    assert onu.last_sync_at is None


@pytest.mark.asyncio
async def test_refresh_serial_cocok_menulis(monkeypatch):
    onu = _service_onu(monkeypatch)
    driver = _DetailDriver(detail=_live_detail("ZTEGC1234567"))
    await onu_service.refresh_onu_detail(FakeDb(), FakeJob(), driver)
    assert onu.rx_power_dbm == -20.0
    assert onu.last_sync_at is not None


_RUNNING_OUT = (
    "  flow 1 pri 0 vlan 15\n"
    "  pppoe 1 nat enable user u1 password p1\n"
)


def _running_report(serial):
    return OnuReport(view="running", output=_RUNNING_OUT,
                     raw_command="cmd", serial_number=serial)


@pytest.mark.asyncio
async def test_diagnostik_serial_beda_tanpa_output(monkeypatch):
    onu = _service_onu(monkeypatch)
    driver = _DetailDriver(report=_running_report("ZTEG99999999"))
    with pytest.raises(DriverError, match="ONU serial"):
        await onu_service._run_diagnostic(
            FakeDb(), FakeJob(), driver, "running")
    assert onu.wan_vlan == 99
    assert onu.pppoe_username == "lama"


@pytest.mark.asyncio
async def test_diagnostik_serial_tak_terbaca_tahan_sinkron(monkeypatch):
    onu = _service_onu(monkeypatch)
    driver = _DetailDriver(report=_running_report(""))
    out = await onu_service._run_diagnostic(
        FakeDb(), FakeJob(), driver, "running")
    assert out["output"] == _RUNNING_OUT
    assert onu.wan_vlan == 99
    assert onu.pppoe_username == "lama"


@pytest.mark.asyncio
async def test_diagnostik_serial_cocok_sinkron(monkeypatch):
    onu = _service_onu(monkeypatch)
    driver = _DetailDriver(report=_running_report("ZTEGC1234567"))
    await onu_service._run_diagnostic(
        FakeDb(), FakeJob(), driver, "running")
    assert onu.wan_vlan == 15
    assert onu.pppoe_username == "u1"


# --- D104-10: pengosongan field teks TR-069 ---------------------------------------

_WAN_IP_BASE = ("InternetGatewayDevice.WANDevice.1."
                "WANConnectionDevice.1.WANIPConnection.1")


def test_present_fields_satu_definisi():
    assert acs.present_fields(
        {"a": "", "b": None, "c": 0, "d": False}) == {
            "a": "", "c": 0, "d": False}


@pytest.mark.asyncio
async def test_worker_kirim_pengosongan_teks():
    client = _GenericClient()
    base = _WAN_IP_BASE + ".PortMapping.1"
    res = await acs._send_per_field(
        client, "d1", base, acs.PORT_MAPPING_FIELDS, {
            "description": "",
            "external_port": "",
            "enabled": "",
            "remote_host": None,
            "kunci_asing": "x",
        })
    assert res["sent"] == ["description"]
    assert set(res["failed"]) == {
        "external_port", "enabled", "kunci_asing"}
    assert client.calls == [
        {f"{base}.PortMappingDescription": ("", "xsd:string")}]


@pytest.mark.asyncio
async def test_worker_kredensial_kosong_gagal_per_field():
    client = _GenericClient()
    res = await acs._send_per_field(
        client, "d1", "InternetGatewayDevice.WANDevice.1."
        "WANConnectionDevice.1.WANPPPConnection.1",
        acs.PPP_FIELDS, {"username": "", "conn_name": ""})
    assert res["sent"] == ["conn_name"]
    assert res["failed"] == ["username"]


def test_validator_pengosongan_tunggal_lolos():
    # Pengosongan string tunggal tetap sah (291 D7 hanya
    # mewajibkan identitas mapping ikut terkirim).
    payload = {"section": "port_forward", "base_path": _WAN_IP_BASE,
               "fields": {"action": "add", "description": "",
                          "external_port": 8080, "internal_port": 80,
                          "internal_client": "192.168.1.50"}}
    tr069_service._validate_set_params(payload)


def test_validator_remote_host_kosong_sah():
    payload = {"section": "port_forward", "base_path": _WAN_IP_BASE,
               "fields": {"action": "add", "remote_host": "",
                          "internal_client": "192.168.1.10",
                          "external_port": 8080, "internal_port": 80,
                          "protocol": "TCP"}}
    tr069_service._validate_set_params(payload)
    assert payload["fields"]["remote_host"] == ""


def test_validator_pengosongan_terlarang_ditolak():
    with pytest.raises(ValidationAppError, match="username"):
        tr069_service._validate_set_params(
            {"section": "ppp",
             "base_path": ("InternetGatewayDevice.WANDevice.1."
                           "WANConnectionDevice.1.WANPPPConnection.1"),
             "fields": {"username": ""}})
    with pytest.raises(ValidationAppError, match="ssid"):
        tr069_service._validate_set_params(
            {"section": "wlan", "fields": {"ssid": ""}})
    with pytest.raises(ValidationAppError):
        tr069_service._validate_set_params(
            {"section": "port_forward", "base_path": _WAN_IP_BASE,
             "fields": {"action": "add", "external_port": ""}})
    with pytest.raises(ValidationAppError, match="No fields"):
        tr069_service._validate_set_params(
            {"section": "general",
             "fields": {"provisioning_code": None}})


# --- D104-3: snapshot/ringkasan ACL FiberHome -------------------------------------

def _fh_node(**values):
    return {key: {"_value": value} for key, value in values.items()}


_FH_COMPLETE = _fh_node(
    Enable=1, StartIp="", EndIp="", Protocol="TCP",
    Interface="WAN", Direction=2, WanPort=8080)


def test_fh_rule_dari_node_jujur():
    rule = acs._fh_rule_from_node(_FH_COMPLETE)
    assert rule == {"enable": True, "start_ip": "", "end_ip": "",
                    "protocol": "TCP", "interface": "WAN",
                    "direction": 2, "wan_port": 8080}
    partial = acs._fh_rule_from_node(_fh_node(Enable=1, StartIp=""))
    assert partial["start_ip"] == ""
    assert partial["protocol"] is None
    assert partial["direction"] is None
    assert acs._fh_rule_from_node(
        _fh_node(WanPort="8080"))["wan_port"] == 8080
    assert acs._fh_rule_from_node(
        _fh_node(WanPort=70000))["wan_port"] is None
    assert acs._fh_rule_from_node(
        _fh_node(Direction=True))["direction"] is None


def test_fh_snapshot_menangkap_direction_wanport():
    snapshot = acs._fh_snapshot_from_device({"Rule": {"1": _FH_COMPLETE}})
    assert snapshot == [("1", {
        "enable": True, "start_ip": "", "end_ip": "",
        "protocol": "TCP", "interface": "WAN",
        "direction": 2, "wan_port": 8080})]


@pytest.mark.parametrize("missing,match", [
    ("Direction", "Direction"), ("WanPort", "WanPort"),
    ("Interface", "Interface"), ("StartIp", "StartIp"),
])
def test_fh_snapshot_field_hilang_membatalkan(missing, match):
    node = {k: v for k, v in _FH_COMPLETE.items() if k != missing}
    with pytest.raises(acs.AcsError, match=match):
        acs._fh_snapshot_from_device({"Rule": {"1": node}})


def test_fh_snapshot_protocol_hilang_membatalkan():
    # Protocol hilang pada aturan ber-IP terisi: aturan nyata yang
    # tidak bisa dipulihkan persis, bukan instance kosong.
    node = {k: v for k, v in _FH_COMPLETE.items() if k != "Protocol"}
    node["StartIp"] = {"_value": "10.0.0.1"}
    with pytest.raises(acs.AcsError, match="Protocol"):
        acs._fh_snapshot_from_device({"Rule": {"1": node}})


def test_fh_snapshot_nilai_tidak_sah_membatalkan():
    bad = dict(_FH_COMPLETE, Protocol={"_value": "BOGUS"})
    with pytest.raises(acs.AcsError, match="Protocol"):
        acs._fh_snapshot_from_device({"Rule": {"1": bad}})
    bad = dict(_FH_COMPLETE, StartIp={"_value": "999.1.1.1"})
    with pytest.raises(acs.AcsError, match="StartIp"):
        acs._fh_snapshot_from_device({"Rule": {"1": bad}})


class _FhClient:
    def __init__(self):
        self.calls: list[dict] = []

    async def set_params(self, _device_id, params, timeout=45.0):
        self.calls.append(params)
        return False


@pytest.mark.asyncio
async def test_fh_restore_mengirim_tangkapan():
    client = _FhClient()
    snapshot = acs._fh_snapshot_from_device({"Rule": {"1": _FH_COMPLETE}})
    res = await acs._fh_restore_snapshot(client, "d1", snapshot)
    assert res["failed"] == []
    params = client.calls[0]
    assert params[f"{acs.FH_ACL_BASE}.Rule.1.Direction"] == (
        2, "xsd:unsignedInt")
    assert params[f"{acs.FH_ACL_BASE}.Rule.1.WanPort"] == (
        8080, "xsd:unsignedInt")


@pytest.mark.asyncio
async def test_fh_aturan_baru_memakai_bawaan():
    client = _FhClient()
    await acs._send_fh_rule(client, "d1", "2", {
        "enable": True, "start_ip": "", "end_ip": "",
        "protocol": "ALL", "interface": "WAN"}, include_defaults=True)
    params = client.calls[0]
    assert params[f"{acs.FH_ACL_BASE}.Rule.2.Direction"] == (
        1, "xsd:unsignedInt")
    assert params[f"{acs.FH_ACL_BASE}.Rule.2.WanPort"] == (
        0, "xsd:unsignedInt")


def test_fh_summary_field_hilang_none():
    igd = {"X_FH_ACL": {"Enable": {"_value": "1"}, "Rule": {
        "1": _fh_node(Enable=1, StartIp="")}}}
    info = _fh_node(Manufacturer="FiberHome", ModelName="HG6045F3")
    summary = acs._fh_acl_summary(igd, info)
    assert summary["rules"][0]["protocol"] is None
    assert summary["rules"][0]["interface"] is None
    assert summary["rules"][0]["start_ip"] == ""
    assert summary["rules"][0]["direction"] is None


def test_fh_klasifikasi_hg6():
    huawei = _fh_node(Manufacturer="Huawei", ModelName="HG6245")
    assert acs._fh_acl_summary({}, huawei) is None
    no_manufacturer = _fh_node(ModelName="HG6245")
    assert acs._fh_acl_summary({}, no_manufacturer) is None
    fh = _fh_node(Manufacturer="FiberHome", ModelName="HG6045F3")
    summary = acs._fh_acl_summary({}, fh)
    assert summary == {"enable": None, "mode": None,
                       "remote_access": None, "rules": []}
