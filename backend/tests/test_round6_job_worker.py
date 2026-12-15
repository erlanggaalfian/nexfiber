"""Tes putaran keenam area C (job dan worker), 2026-12-03.

Temuan yang dikunci di sini:
1. Fallback idempotensi authorize di service mengubah kegagalan jujur
   driver (another serial di index, blok penerapan ditolak) menjadi sukses
   palsu only karena index ada di device.
2. sync_speed_profiles (baca-saja, manual + rantai onboarding) terklasifikasi
   job tulis dan is not pernah retry karena awalan "sync_".
3. Rantai onboarding mati on satu kegagalan sesaat tahapnya.
4. create/delete VLAN tanpa anti-tumpuk per target: klik ganda mengantrekan
   job kedua yang pasti gagal.
5. Scheduler: galat satu OLT membatalkan enqueue OLT lain, zone waktu cron
   implisit, jadwal harian terlewat saat worker mati is not pernah diputar
   ulang, interval rusak bisa menggagalkan start worker, dan pengaturan
   polling_metadata_seconds is not pernah bisa diatur operator.
6. Stream SSE jalur fallback is not menghitung ulang scope viewer.
7. _fail menandai OLT unreachable for galat bug on test_connection,
   dan kegagalan mencatat kegagalan menggantung job sampai stale-release.
8. Handler sample_onu_traffic memulihkan status OLT dari potret basi.
"""

import asyncio
import logging
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy.dialects import postgresql

from app.core.exceptions import CommandRejectedError, ConflictError, DriverError
from app.drivers.types import DriverResult
from app.models.job import Job
from app.repositories import job_repo
from app.services import job_service, olt_onboarding, onu_service
from app.worker import handlers, main as worker, schedules

TOKEN = datetime(2026, 12, 3, 20, 0, tzinfo=UTC)
OTHER_TOKEN = datetime(2026, 12, 3, 20, 5, tzinfo=UTC)


# --- 1. authorize: kegagalan driver tidak menjadi sukses palsu ----------------

class _AuthDb:
    def __init__(self, onu, pon):
        self._onu = onu
        self._pon = pon
        self.committed = False

    async def get(self, model, _ident, **_kw):
        name = model.__name__
        if name == "Onu":
            return self._onu
        if name == "PonPort":
            return self._pon
        return None

    async def scalar(self, _stmt, *_a, **_kw):
        return None

    async def execute(self, stmt, *_a, **_kw):
        # Penilaian kapasitas index eksplisit membaca skalar
        # PonPort di dalam savepoint (putaran 262).
        if "FROM pon_ports" in str(stmt):
            row = (self._pon.id, getattr(self._pon, "max_onus", None))
            return SimpleNamespace(rowcount=1, first=lambda: row)
        if "FROM vlans" in str(stmt):
            # Query VLAN manajemen templat authorize
            # (2026-12-11): OLT fake tanpa VLAN manajemen.
            return iter(())
        return SimpleNamespace(rowcount=1, first=lambda: None)

    async def begin_nested(self):
        class _Nested:
            async def rollback(self_inner):
                pass

        return _Nested()

    async def scalar(self, _stmt, *_a, **_kw):
        # Probe job tulis aktif (penundaan sinkron berkala): tidak ada.
        return None

    def add(self, _obj):
        pass

    async def flush(self):
        pass

    async def commit(self):
        self.committed = True

    async def rollback(self):
        pass

    @property
    def no_autoflush(self):
        # Cek bentrok dini authorize (putaran 182 C1) berjalan di
        # bawah no_autoflush: fake menjawab konteks kosong.
        import contextlib
        return contextlib.nullcontext()


def _auth_onu():
    return SimpleNamespace(
        id=7, olt_id=1, pon_port_id=3, onu_index=40,
        serial_number="TEST00000001", auth_type="sn", onu_type="ALL-ONT",
        name="Pelanggan Uji", description=None, loid=None, vlan_id=None,
        download_speed_profile_id=None, upload_speed_profile_id=None,
        config_state="configuring", registered_at=None, registered_by=None,
        deleted_at=None)


class _AuthDriver:
    def __init__(self, result):
        self._result = result
        self.list_ids_calls = 0

    async def authorize(self, _req):
        return self._result

    async def list_onu_ids(self, _slot, _port):
        self.list_ids_calls += 1
        return [40]


async def test_authorize_serial_lain_di_index_tetap_gagal():
    """Driver menolak karena index dipakai another serial (raw_output tetap
    contains 62391): service is not boleh mengubahnya jadi sukses."""
    onu = _auth_onu()
    db = _AuthDb(onu, SimpleNamespace(id=3, slot=6, port=1))
    driver = _AuthDriver(DriverResult(
        success=False, raw_command="onu 40 type ALL-ONT sn TEST00000001",
        raw_output=("%Code 62391-GPONSRV : The entry is existed. "
                    "This is a re-create operation."),
        message="ONU ID 40 is already used by another serial di device"))
    job = Job(job_type="authorize_onu", created_by=1, onu_id=7, olt_id=1,
              payload={})
    with pytest.raises(CommandRejectedError):
        await onu_service.authorize_onu(db, job, driver)
    assert onu.config_state == "failed"
    assert onu.registered_at is None
    assert driver.list_ids_calls == 0


async def test_authorize_blok_penerapan_ditolak_tetap_gagal():
    """Entry-exists terverifikasi serialnya tetapi blok penerapan ditolak
    device: raw_output gabungan contains 62391, hasil tetap gagal."""
    onu = _auth_onu()
    db = _AuthDb(onu, SimpleNamespace(id=3, slot=6, port=1))
    driver = _AuthDriver(DriverResult(
        success=False, raw_command="onu 40 ... ; tcont 1 profile UP1",
        raw_output=("%Code 62391-GPONSRV : The entry is existed.\n"
                    "%Error 20202: profile tcont is not ada"),
        message="OLT rejected the command"))
    job = Job(job_type="authorize_onu", created_by=1, onu_id=7, olt_id=1,
              payload={})
    with pytest.raises(CommandRejectedError):
        await onu_service.authorize_onu(db, job, driver)
    assert onu.config_state == "failed"
    assert onu.registered_at is None


async def test_authorize_sukses_driver_tetap_sukses():
    """Jalur idempoten yang sah (driver memverifikasi serial + menerapkan
    sisa konfigurasi lalu sukses) tetap sukses di service."""
    onu = _auth_onu()
    db = _AuthDb(onu, SimpleNamespace(id=3, slot=6, port=1))
    driver = _AuthDriver(DriverResult(
        success=True, raw_command="onu 40 ... ; service-port 1 ...",
        raw_output=""))
    job = Job(job_type="authorize_onu", created_by=1, onu_id=7, olt_id=1,
              payload={})
    result = await onu_service.authorize_onu(db, job, driver)
    assert result["raw_command"].startswith("onu 40")
    assert onu.config_state == "success"
    assert onu.registered_at is not None


# --- 2. klasifikasi job tulis dan retry sync ----------------------------------

def test_sync_speed_profiles_bukan_job_tulis_dan_bukan_berkala():
    assert "sync_speed_profiles" not in worker.WRITE_CLI_JOBS
    assert "sync_speed_profiles" not in worker.PERIODIC_SYNC_JOBS
    assert "push_speed_profile" in worker.WRITE_CLI_JOBS
    assert worker.PERIODIC_SYNC_JOBS == frozenset({
        "sync_onu_status", "sync_onu_metadata", "sync_onu_optical",
        "sync_olt_metrics", "sync_unconfigured"})


class _FailDb:
    """Sesi palsu for _fail: get Job/Olt, execute update mark_failed."""

    def __init__(self, job, olt):
        self._job = job
        self._olt = olt

    async def rollback(self):
        pass

    async def commit(self):
        pass

    async def get(self, model, _ident, **_kw):
        return self._job if model.__name__ == "Job" else self._olt

    async def execute(self, stmt, *_a, **_kw):
        if getattr(stmt, "is_update", False) and stmt.table.name == "olts":
            # Penanda unreachable UPDATE dua kolom (591): terapkan ke
            # namespace OLT palsu seperti mutasi instance lama.
            for column, value in stmt._values.items():
                if column.key != "updated_at":
                    setattr(self._olt, column.key,
                            getattr(value, "value", value))
            return SimpleNamespace(rowcount=1)
        return SimpleNamespace(rowcount=1)


def _fail_job(job_type):
    return SimpleNamespace(
        id=5, job_type=job_type, olt_id=1, attempts=1, max_attempts=3,
        status="running", started_at=TOKEN, error_message=None,
        error_code=None, run_after=None, finished_at=None, duration_ms=None,
        locked_at=TOKEN, locked_by="w", result=None)


def _fail_olt():
    return SimpleNamespace(id=1, status="online", last_error="galat lama")


async def test_sync_speed_profiles_retry_saat_galat_sesaat():
    job, olt = _fail_job("sync_speed_profiles"), _fail_olt()
    await worker._fail(_FailDb(job, olt), 5,
                       DriverError("baca profile timeout"), TOKEN)
    assert job.status == "pending"  # retry, bukan ditutup permanen
    assert job.attempts == 1
    assert job.run_after is not None and job.run_after > datetime.now(UTC)
    assert olt.status == "unreachable"  # galat koneksi sungguhan tetap ditandai


async def test_sync_berkala_tetap_tidak_retry():
    job, olt = _fail_job("sync_onu_status"), _fail_olt()
    await worker._fail(_FailDb(job, olt), 5,
                       DriverError("SNMP walk gagal"), TOKEN)
    assert job.status == "failed"
    assert job.attempts == 3


async def test_test_connection_galat_bug_tidak_menandai_unreachable():
    job, olt = _fail_job("test_connection"), _fail_olt()
    await worker._fail(_FailDb(job, olt), 5,
                       RuntimeError("detail internal rahasia"), TOKEN)
    assert olt.status == "online"
    assert olt.last_error == "galat lama"
    assert job.error_message == "Internal error while running the job"
    assert "rahasia" not in (job.error_message or "")


async def test_test_connection_kedua_protokol_gagal_menandai_unreachable():
    job, olt = _fail_job("test_connection"), _fail_olt()
    await worker._fail(_FailDb(job, olt), 5,
                       CommandRejectedError("CLI: timeout | SNMP: timeout"),
                       TOKEN)
    assert olt.status == "unreachable"
    assert olt.last_error == "CLI: timeout | SNMP: timeout"
    # Kegagalan kedua protokol bisa sesaat (R5): percobaan pertama
    # retry, bukan permanen.
    assert job.status == "pending"
    job.status = "running"
    job.started_at = TOKEN
    job.attempts = job.max_attempts
    await worker._fail(_FailDb(job, olt), 5,
                       CommandRejectedError("CLI: timeout | SNMP: timeout"),
                       TOKEN)
    assert job.status == "failed"


# --- 3. rantai onboarding: satu antre ulang per tahap ---------------------------

class _ChainDb:
    def __init__(self, jobs):
        self._jobs = jobs

    async def get(self, model, ident, **_kw):
        return self._jobs.get(ident)

    async def execute(self, stmt, *_a, **_kw):
        # Bacaan kolom Job rantai (putaran 597), bukan db.get.
        job = self._jobs.get(stmt.compile().params.get("id_1"))
        return SimpleNamespace(first=lambda: job)

    async def scalar(self, _stmt, *_a, **_kw):
        return None


def _chain_record():
    record = olt_onboarding._blank(datetime.now(UTC), "manual", created_by=1)
    record["state"] = "running"
    record["stages"][0]["status"] = "success"
    record["stages"][1]["status"] = "running"
    record["stages"][1]["job_id"] = 5
    return record


def _failed_job(job_id):
    return SimpleNamespace(id=job_id, status="failed",
                           error_message="OLT blip sesaat",
                           finished_at=datetime.now(UTC), result=None)


async def test_rantai_antre_ulang_tahap_gagal_sekali(monkeypatch):
    record = _chain_record()
    db = _ChainDb({5: _failed_job(5), 99: _failed_job(99)})

    async def fake_enqueue(_db, _job_type, **_kw):
        return SimpleNamespace(id=99)

    monkeypatch.setattr(job_service, "enqueue", fake_enqueue)
    assert await olt_onboarding._advance_one(db, 1, record) is True
    stage = record["stages"][1]
    assert stage["retried"] is True
    assert stage["job_id"] is None
    assert stage["status"] == "pending"
    assert record["state"] == "running"
    # Langkah berikut mengantrekan job segar tahap itu.
    assert await olt_onboarding._advance_one(db, 1, record) is True
    assert stage["job_id"] == 99
    assert stage["status"] == "running"
    # Job segar gagal lagi: antre ulang habis, rantai failed.
    assert await olt_onboarding._advance_one(db, 1, record) is True
    assert stage["status"] == "failed"
    assert record["state"] == "failed"


async def test_rantai_job_cancelled_tidak_diantre_ulang():
    record = _chain_record()
    cancelled = SimpleNamespace(id=5, status="cancelled",
                                error_message="Cancelled by operator",
                                finished_at=datetime.now(UTC), result=None)
    db = _ChainDb({5: cancelled})
    assert await olt_onboarding._advance_one(db, 1, record) is True
    stage = record["stages"][1]
    assert stage["status"] == "failed"
    assert not stage.get("retried")
    assert record["state"] == "failed"


# --- 4. anti-tumpuk per target payload VLAN ------------------------------------

class _Savepoint:
    def __init__(self, session):
        self._session = session
        self._mark = 0

    async def __aenter__(self):
        self._mark = len(self._session._pending)
        return self

    async def __aexit__(self, exc_type, _exc, _tb):
        if exc_type is not None:
            del self._session._pending[self._mark:]
        return False


class _PgSession:
    def __init__(self, active_job_id):
        from unittest.mock import MagicMock

        self.bind = MagicMock()
        self.bind.dialect.name = "postgresql"
        self.active_job_id = active_job_id
        self.lock_keys = []
        self._pending = []

    async def execute(self, stmt, params=None):
        if params and "key" in params:
            self.lock_keys.append(params["key"])
        if "max_onu_per_port" in str(stmt):
            # Kunci OLT state_only jalur kolom (putaran 296).
            row = SimpleNamespace(id=31, deleted_at=None,
                                  is_active=True, max_onu_per_port=128)

            class _Result:
                def first(self):
                    return row

            return _Result()
        return SimpleNamespace(rowcount=1)

    async def scalar(self, _stmt, *_a, **_kw):
        if "olts" in str(_stmt):
            return 31
        return self.active_job_id

    def add(self, obj):
        self._pending.append(obj)

    def begin_nested(self):
        return _Savepoint(self)

    async def flush(self):
        pass


async def test_enqueue_create_vlan_target_sama_konflik():
    db = _PgSession(active_job_id=777)
    with pytest.raises(ConflictError):
        await job_service.enqueue(db, "create_vlan", olt_id=31,
                                  payload={"vlan_db_id": 7}, created_by=1)
    assert db.lock_keys and db.lock_keys[0].endswith(":create_vlan:7")


async def test_enqueue_delete_vlan_target_beda_lolos():
    db = _PgSession(active_job_id=None)
    job = await job_service.enqueue(db, "delete_vlan", olt_id=31,
                                    payload={"vlan_db_id": 8}, created_by=1)
    assert job.job_type == "delete_vlan"
    assert job.payload == {"vlan_db_id": 8}
    assert db.lock_keys and db.lock_keys[0].endswith(":delete_vlan:8")


async def test_exists_active_payload_sql_memuat_payload():
    captured = {}

    class _Db:
        async def scalar(self, stmt, *_a, **_kw):
            captured["stmt"] = stmt
            return None

    assert await job_repo.exists_active_for_olt_payload(
        _Db(), 31, "delete_vlan", "vlan_db_id", 7) is False
    sql = str(captured["stmt"].compile(
        dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
    assert "payload" in sql and "vlan_db_id" in sql and "->>" in sql


# --- 5. scheduler ---------------------------------------------------------------

class _Scalars(list):
    def all(self):
        return list(self)


class _SchedSession:
    def __init__(self, olt_ids=(), scalars=(), sql_log=None, covered=()):
        self._olt_ids = list(olt_ids)
        self._scalars = list(scalars)
        self._covered = list(covered)
        self.sql_log = sql_log if sql_log is not None else []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_a):
        return False

    async def execute(self, stmt, *_a, **_kw):
        self.sql_log.append(str(stmt))
        # Catch-up backup (putaran 84 E) membaca OLT terpenuhi dalam
        # satu query jobs: statement FROM jobs menjawab covered,
        # statement OLT menjawab olt_ids.
        ids = self._covered if "FROM jobs" in str(stmt) else self._olt_ids
        return SimpleNamespace(scalars=lambda: _Scalars(ids))

    async def scalar(self, _stmt, *_a, **_kw):
        return self._scalars.pop(0) if self._scalars else None

    async def commit(self):
        pass

    async def rollback(self):
        pass


async def test_enqueue_olts_isolasi_galat_per_olt(monkeypatch):
    calls = []

    async def fake_enqueue(_db, _job_type, olt_id=None, priority=100):
        calls.append(olt_id)
        if olt_id == 2:
            raise RuntimeError("DB putus sesaat")
        if olt_id == 3:
            raise ConflictError("masih aktif")

    monkeypatch.setattr(schedules, "SessionLocal",
                        lambda: _SchedSession(olt_ids=[1, 2, 3]))
    monkeypatch.setattr(job_service, "enqueue", fake_enqueue)
    await schedules.enqueue_for_active_olts("sync_onu_status")
    assert calls == [1, 2, 3]


async def test_scheduler_zona_waktu_grace_dan_interval_rusak():
    scheduler = schedules.start_scheduler({
        "polling_status_seconds": "rusak",
        "polling_metadata_seconds": 0,
        "polling_optical_seconds": 999999,
    })
    try:
        assert str(scheduler.timezone) == "Asia/Jakarta"
        jobs = scheduler.get_jobs()
        backup = next(j for j in jobs
                      if j.func is schedules.enqueue_for_active_olts
                      and tuple(j.args) == ("backup_olt_config",))
        assert backup.misfire_grace_time == 3600
        intervals = {
            j.args[0]: j.trigger.interval.total_seconds()
            for j in jobs if j.func is schedules.enqueue_for_active_olts
            and hasattr(j.trigger, "interval")
        }
        assert intervals["sync_onu_status"] == 60      # rusak -> default
        assert intervals["sync_onu_metadata"] == 30    # 0 dijepit ke batas bawah
        assert intervals["sync_olt_metrics"] == 86400  # dijepit ke batas atas
        catchups = {j.func for j in jobs}
        assert schedules.ensure_activity_log_partitions in catchups
        assert schedules.enqueue_missed_daily_backup in catchups
        assert schedules.catch_up_purges in catchups
    finally:
        scheduler.shutdown(wait=False)


async def test_catch_up_backup_mengantre_yang_belum_ada_backup_hari_ini(monkeypatch):
    enqueued = []

    async def fake_enqueue(_db, _job_type, olt_id=None, priority=100):
        enqueued.append(olt_id)

    # OLT 1 belum terpenuhi, OLT 2 sudah punya backup sukses hari ini,
    # OLT 3 belum terpenuhi.
    session = _SchedSession(olt_ids=[1, 2, 3], covered=[2])
    monkeypatch.setattr(schedules, "SessionLocal", lambda: session)
    monkeypatch.setattr(job_service, "enqueue", fake_enqueue)
    now = datetime(2026, 12, 4, 5, 0, tzinfo=UTC)  # 12:00 WIB
    assert await schedules.enqueue_missed_daily_backup(now) == [1, 3]
    assert enqueued == [1, 3]


async def test_catch_up_backup_sebelum_jam_dua_tidak_apa_apa(monkeypatch):
    enqueued = []

    async def fake_enqueue(_db, _job_type, olt_id=None, priority=100):
        enqueued.append(olt_id)

    monkeypatch.setattr(schedules, "SessionLocal",
                        lambda: _SchedSession(olt_ids=[1]))
    monkeypatch.setattr(job_service, "enqueue", fake_enqueue)
    now = datetime(2026, 12, 3, 18, 0, tzinfo=UTC)  # 01:00 WIB besoknya
    assert await schedules.enqueue_missed_daily_backup(now) == []
    assert enqueued == []


async def test_catch_up_purge_menjalankan_yang_terlewat(monkeypatch):
    ran = []

    async def fake_graph():
        ran.append("graph")
        return {}

    async def fake_house():
        ran.append("house")
        return {}

    # Ringkasan purge_graph hari ini belum ada; housekeeping sudah ada.
    session = _SchedSession(scalars=[None, 77])
    monkeypatch.setattr(schedules, "SessionLocal", lambda: session)
    monkeypatch.setattr(schedules, "purge_graph_data", fake_graph)
    monkeypatch.setattr(schedules, "purge_housekeeping", fake_house)
    now = datetime(2026, 12, 4, 3, 0, tzinfo=UTC)  # 10:00 WIB
    assert await schedules.catch_up_purges(now) == ["purge_graph"]
    assert ran == ["graph"]


async def test_ensure_partisi_bulan_berjalan_dan_berikutnya(monkeypatch):
    sql_log = []
    monkeypatch.setattr(schedules, "SessionLocal",
                        lambda: _SchedSession(sql_log=sql_log))
    await schedules.ensure_activity_log_partitions(date(2026, 12, 30))
    joined = "\n".join(sql_log)
    assert "activity_logs_2026_12" in joined
    assert "activity_logs_2027_01" in joined


def test_pengaturan_metadata_terdaftar_dan_berbatas():
    from pydantic import ValidationError

    from app.schemas.olt_settings import (
        AdvancedSettingsOut,
        AdvancedSettingsUpdate,
    )
    from app.services.olt_service import ADVANCED_DEFAULTS

    assert ADVANCED_DEFAULTS["polling_metadata_seconds"] == 60
    out = AdvancedSettingsOut(**ADVANCED_DEFAULTS)
    assert out.polling_metadata_seconds == 60
    assert AdvancedSettingsUpdate(
        polling_metadata_seconds=120).polling_metadata_seconds == 120
    with pytest.raises(ValidationError):
        AdvancedSettingsUpdate(polling_metadata_seconds=10)


# --- 6. stream SSE fallback menghitung ulang scope ------------------------------

async def test_stream_fallback_menghitung_ulang_scope(monkeypatch):
    scopes = []

    async def fake_keys(_since, scope):
        scopes.append(scope)
        return []

    async def fake_fetch(_ids, _scope):
        return []

    fresh = SimpleNamespace(id=1, role="admin", admin_id=None,
                            is_active=True, deleted_at=None,
                            must_change_password=False)

    async def fake_viewer(_user_id):
        return fresh

    monkeypatch.setattr(job_service, "_changed_keys", fake_keys)
    monkeypatch.setattr(job_service, "_fetch_jobs", fake_fetch)
    monkeypatch.setattr(job_service, "_stream_viewer", fake_viewer)
    monkeypatch.setattr(job_service, "STREAM_INTERVAL_S", 0.001)
    job_service._shutdown_requested.clear()
    viewer = SimpleNamespace(id=1, role="superadmin", admin_id=None,
                             is_active=True, deleted_at=None)
    stream = job_service.stream_job_events(scope=None, viewer=viewer)
    try:
        for _ in range(65):
            await stream.__anext__()
    finally:
        await stream.aclose()
    assert scopes[0] is None            # scope awal superadmin
    assert scopes[-1] is not None       # sesudah validasi ulang: scope admin segar


# --- 7. pencatatan kegagalan yang gagal -----------------------------------------

class _RunDb:
    def __init__(self, job, olt):
        self._job = job
        self._olt = olt

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_a):
        return False

    async def get(self, model, _ident, **_kw):
        return self._job if model.__name__ == "Job" else self._olt

    async def rollback(self):
        pass

    async def commit(self):
        pass

    async def execute(self, _stmt, *_a, **_kw):
        return SimpleNamespace(rowcount=1)

    async def scalar(self, _stmt, *_a, **_kw):
        # Probe job tulis aktif (penundaan sinkron berkala): tidak ada.
        return None


async def test_run_job_pencatatan_gagal_jatuh_ke_cadangan(monkeypatch):
    job = SimpleNamespace(id=9, job_type="sync_onu_status", status="running",
                          started_at=TOKEN, olt_id=1, created_by=None,
                          attempts=1, max_attempts=3)
    olt = SimpleNamespace(id=1, deleted_at=None, is_active=True)

    async def raising_handler(_db, _job, _olt, _driver):
        raise DriverError("SNMP walk gagal")

    async def raising_fail(_db, _job_id, _exc, _token, **_kw):
        raise RuntimeError("DB putus saat mencatat")

    captured = {}

    async def fake_fallback(job_id, exc, claim_token, **_kw):
        captured.update(job_id=job_id, exc=exc, token=claim_token,
                        handler_started=_kw.get("handler_started"))

    monkeypatch.setattr(worker, "SessionLocal", lambda: _RunDb(job, olt))
    monkeypatch.setattr(worker, "build_driver", lambda _olt: object())
    monkeypatch.setitem(worker.HANDLERS, "sync_onu_status", raising_handler)
    monkeypatch.setattr(worker, "_fail", raising_fail)
    monkeypatch.setattr(worker, "_fail_fallback", fake_fallback)
    await worker.run_job(9, 1, TOKEN)
    assert captured["job_id"] == 9
    assert isinstance(captured["exc"], DriverError)
    assert captured["token"] == TOKEN
    # Handler sudah berjalan saat gagal: jalur cadangan menerima
    # fakta itu untuk penanda divergensi terminal (putaran 161).
    assert captured["handler_started"] is True


async def test_fail_fallback_melewati_klaim_berpindah(monkeypatch):
    # Atribut olt_id/onu_id/created_by ikut dimodelkan seperti baris
    # Job nyata: jalur cadangan kini menghitung hasil kegagalan lewat
    # _apply_failure_outcome yang sama dengan _fail (putaran 18).
    job = SimpleNamespace(id=9, job_type="sync_onu_status", status="running",
                          started_at=OTHER_TOKEN, attempts=1, max_attempts=3,
                          olt_id=1, onu_id=None, created_by=None)
    marked = []

    async def fake_mark_failed(_db, _job, *_a, **_kw):
        marked.append(True)
        return True

    monkeypatch.setattr(worker, "SessionLocal",
                        lambda: _RunDb(job, SimpleNamespace(id=1)))
    monkeypatch.setattr(job_repo, "mark_failed", fake_mark_failed)
    await worker._fail_fallback(9, DriverError("x"), TOKEN)
    assert marked == []
    job.started_at = TOKEN
    await worker._fail_fallback(9, DriverError("x"), TOKEN)
    assert marked == [True]
    assert job.attempts == 3  # job berkala: percobaan ditutup di jalur cadangan


async def test_done_callback_mengambil_exception_task(caplog):
    tasks = set()
    wake = asyncio.Event()
    callback = worker._job_done_callback(tasks, wake)

    async def boom():
        raise RuntimeError("task boom")

    task = asyncio.create_task(boom())
    tasks.add(task)
    await asyncio.gather(task, return_exceptions=True)
    with caplog.at_level(logging.ERROR, logger="nexfiber.worker"):
        callback(task)
    assert task not in tasks
    assert wake.is_set()
    assert isinstance(task.exception(), RuntimeError)
    assert "task boom" in caplog.text


# --- 8. handler sampler tidak memulihkan status basi ------------------------------

async def test_sample_handler_tidak_memulihkan_status_basi(monkeypatch):
    olt = SimpleNamespace(status="unreachable", last_error="CLI failed")

    async def fake_sample(_db, olt_arg):
        # Sampler yang benar tidak menulis status; penulisan di sini
        # mensimulasikan regresi sampler untuk membuktikan handler tidak
        # lagi menimpanya dengan potret awal handler.
        olt_arg.status = "online"
        return {"samples_written": 3}

    monkeypatch.setattr(handlers.onu_traffic_history_service,
                        "sample_olt", fake_sample)
    result = await handlers.sample_onu_traffic(None, None, olt, None)
    assert result == {"samples_written": 3}
    assert olt.status == "online"
    assert olt.last_error == "CLI failed"
