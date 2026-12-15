"""Putaran 236 backend (rotasi C job/worker + D integrasi device).

C236-1: pekerjaan scheduler yang menjadi korban deadlock Postgres
        hilang tanpa pengulangan. Bukti produksi 2026-12-09
        14:57 WIB (log Postgres DETAIL): transaksi pemindahan
        partisi activity_logs (INSERT ... SELECT dari DEFAULT
        memicu cek FK KEY SHARE ke baris olts/jobs), enqueue
        INSERT jobs, dan transaksi pemegang olts FOR UPDATE
        membentuk siklus deadlock tiga pihak. Korbannya bergantian:
        enqueue sync_onu_metadata/sample_onu_traffic is not terantre
        on tick itu (for backup cron 02:00 berarti backup OLT
        itu hilang hari itu) dan pemindahan partisi bulan
        2026-01..03 gagal di setiap boot (216 baris tertinggal di
        partisi DEFAULT, terverifikasi query baca-saja produksi).
        Transaksi korban deadlock sudah di-rollback utuh Postgres,
        jadi pengulangan di sesi segar aman dan idempoten.
        Perbaikan: _enqueue_one mengulang enqueue per OLT sampai 3
        kali khusus deadlock/serialisasi (dipakai tick berkala dan
        catch-up backup), _create_activity_log_partition mengulang
        percobaan DDL-nya, dan kedua purge cron mengulang badannya.
        Galat non-deadlock is not diulang. Pembuatan partisi juga
        mengambil LOCK ACCESS EXCLUSIVE induk lalu DEFAULT lebih
        dulu (urutan yang sama dengan jalur insert log) supaya
        transaksi DDL is not memegang AccessShare DEFAULT selagi
        mengantre kunci DETACH.
"""

from datetime import UTC, date, datetime
from types import SimpleNamespace

import pytest
from sqlalchemy.exc import DBAPIError

from app.core.exceptions import ConflictError
from app.services import job_service
from app.worker import schedules


class _Orig(Exception):
    def __init__(self, sqlstate="40P01"):
        super().__init__("deadlock detected")
        self.sqlstate = sqlstate


def _deadlock():
    return DBAPIError("INSERT INTO jobs ...", None, _Orig("40P01"))


class _Scalars:
    def __init__(self, ids):
        self._ids = list(ids)

    def all(self):
        return list(self._ids)

    def __iter__(self):
        return iter(self._ids)


class _SchedSession:
    """SessionLocal palsu scheduler: query OLT aktif dan query
    backup terpenuhi dibedakan dari teks stmt (pola putaran 6)."""

    def __init__(self, olt_ids=(), covered=()):
        self.olt_ids = list(olt_ids)
        self.covered = list(covered)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False

    async def execute(self, stmt, *_a, **_kw):
        text = str(stmt)
        ids = self.covered if "FROM jobs" in text else self.olt_ids
        return SimpleNamespace(scalars=lambda: _Scalars(ids),
                               all=lambda: [])

    async def commit(self):
        return None

    async def rollback(self):
        return None


@pytest.mark.asyncio
async def test_enqueue_deadlock_sekali_lalu_terantre(monkeypatch):
    calls: list[int] = []
    enqueued: list[int] = []

    async def fake_enqueue(_db, _job_type, olt_id=None, priority=100):
        calls.append(olt_id)
        if olt_id == 2 and calls.count(2) == 1:
            raise _deadlock()
        enqueued.append(olt_id)

    monkeypatch.setattr(schedules, "SessionLocal",
                        lambda: _SchedSession(olt_ids=[1, 2, 3]))
    monkeypatch.setattr(job_service, "enqueue", fake_enqueue)
    monkeypatch.setattr(schedules, "_deadlock_backoff",
                        lambda _a: _no_sleep())
    await schedules.enqueue_for_active_olts("sync_onu_status")
    # OLT 2 korban deadlock percobaan pertama tetap terantre pada
    # pengulangan; kode lama kehilangan tick OLT 2.
    assert enqueued == [1, 2, 3]
    assert calls == [1, 2, 2, 3]


async def _no_sleep():
    return None


@pytest.mark.asyncio
async def test_enqueue_deadlock_habis_isolasi_tetap(monkeypatch):
    calls: list[int] = []
    enqueued: list[int] = []

    async def fake_enqueue(_db, _job_type, olt_id=None, priority=100):
        calls.append(olt_id)
        if olt_id == 2:
            raise _deadlock()
        enqueued.append(olt_id)

    monkeypatch.setattr(schedules, "SessionLocal",
                        lambda: _SchedSession(olt_ids=[1, 2, 3]))
    monkeypatch.setattr(job_service, "enqueue", fake_enqueue)
    monkeypatch.setattr(schedules, "_deadlock_backoff",
                        lambda _a: _no_sleep())
    await schedules.enqueue_for_active_olts("sync_onu_status")
    # Pengulangan terbatas 3 kali, lalu OLT berikutnya tetap jalan.
    assert calls.count(2) == schedules._DEADLOCK_ATTEMPTS
    assert enqueued == [1, 3]


@pytest.mark.asyncio
async def test_enqueue_galat_biasa_tidak_diulang(monkeypatch):
    calls: list[int] = []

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
    # Galat non-deadlock dan ConflictError tidak diulang.
    assert calls == [1, 2, 3]


@pytest.mark.asyncio
async def test_catch_up_backup_deadlock_sekali_tetap_terantre(monkeypatch):
    calls: list[int] = []

    async def fake_enqueue(_db, _job_type, olt_id=None, priority=100):
        calls.append(olt_id)
        if olt_id == 1 and calls.count(1) == 1:
            raise _deadlock()

    monkeypatch.setattr(schedules, "SessionLocal",
                        lambda: _SchedSession(olt_ids=[1, 2], covered=[2]))
    monkeypatch.setattr(job_service, "enqueue", fake_enqueue)
    monkeypatch.setattr(schedules, "_deadlock_backoff",
                        lambda _a: _no_sleep())
    now = datetime(2026, 12, 9, 5, 0, tzinfo=UTC)  # 12:00 WIB
    assert await schedules.enqueue_missed_daily_backup(now) == [1]
    assert calls == [1, 1]


# --- C236-1 partisi: retry + urutan kunci -------------------------------


class _PartitionAttempt:
    """Satu sesi partisi palsu; execute bisa meledak deadlock
    on statement pertama yang cocok needle."""

    def __init__(self, scalars=(), fail_on=None):
        self._scalars = list(scalars)
        self.fail_on = fail_on
        self.executed: list[str] = []
        self.committed = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False

    async def scalar(self, stmt, *_a, **_kw):
        return self._scalars.pop(0) if self._scalars else None

    async def execute(self, stmt, *_a, **_kw):
        text = str(stmt)
        self.executed.append(text)
        if self.fail_on and self.fail_on in text:
            raise _deadlock()
        return SimpleNamespace(
            scalars=lambda: SimpleNamespace(all=lambda: []))

    async def commit(self):
        self.committed = True


def _index_of(statements, needle):
    for i, text in enumerate(statements):
        if needle in text:
            return i
    return -1


@pytest.mark.asyncio
async def test_partisi_deadlock_diulang_dan_kunci_berurutan(monkeypatch):
    attempts = [
        _PartitionAttempt(scalars=[None], fail_on="LOCK TABLE activity_logs IN"),
        _PartitionAttempt(scalars=[None, True]),
    ]
    sessions = iter(attempts)
    monkeypatch.setattr(schedules, "SessionLocal", lambda: next(sessions))
    monkeypatch.setattr(schedules, "_deadlock_backoff",
                        lambda _a: _no_sleep())
    await schedules.create_next_activity_log_partition(
        today=date(2026, 12, 25))
    first, second = attempts
    assert not first.committed
    assert second.committed
    # Kunci induk mendahului kunci DEFAULT, dan keduanya mendahului
    # DETACH (urutan jalur insert log).
    lock_parent = _index_of(second.executed,
                            "LOCK TABLE activity_logs IN ACCESS EXCLUSIVE")
    lock_default = _index_of(second.executed,
                             "LOCK TABLE activity_logs_default")
    detach = _index_of(second.executed, "DETACH PARTITION")
    assert 0 <= lock_parent < lock_default < detach


@pytest.mark.asyncio
async def test_partisi_galat_biasa_tidak_diulang(monkeypatch):
    class _Boom(_PartitionAttempt):
        async def execute(self, stmt, *_a, **_kw):
            raise RuntimeError("DDL ditolak")

    made: list[_Boom] = []

    def factory():
        session = _Boom(scalars=[None])
        made.append(session)
        return session

    monkeypatch.setattr(schedules, "SessionLocal", factory)
    await schedules.create_next_activity_log_partition(
        today=date(2026, 12, 25))
    assert len(made) == 1
    assert not made[0].committed


@pytest.mark.asyncio
async def test_partisi_sudah_ada_tanpa_kunci_eksklusif(monkeypatch):
    fake = _PartitionAttempt(scalars=[12345])
    monkeypatch.setattr(schedules, "SessionLocal", lambda: fake)
    await schedules.create_next_activity_log_partition(
        today=date(2026, 12, 25))
    # Jalur no-op tidak mengambil LOCK ACCESS EXCLUSIVE, tidak
    # membuat ulang partisi, dan sejak putaran 278 C1 juga tidak
    # menjalankan ALTER SET parameter (probe saja, tanpa commit
    # DDL).
    assert _index_of(fake.executed, "LOCK TABLE") == -1
    assert _index_of(fake.executed, "CREATE TABLE") == -1
    assert _index_of(fake.executed, "ALTER TABLE") == -1


# --- C236-1 purge: retry deadlock ----------------------------------------


@pytest.mark.asyncio
async def test_purge_graph_deadlock_sekali_lalu_sukses(monkeypatch):
    calls = {"purge": 0, "commit": 0}

    class _Db:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return False

        async def commit(self):
            calls["commit"] += 1

    async def fake_purge(_db):
        calls["purge"] += 1
        if calls["purge"] == 1:
            raise _deadlock()
        return {"samples": 3}

    async def fake_log(_db, **_kw):
        return None

    monkeypatch.setattr(schedules, "SessionLocal", lambda: _Db())
    monkeypatch.setattr(schedules.graph_data_service, "purge_expired",
                        fake_purge)
    monkeypatch.setattr(schedules.activity_log_repo, "log_activity",
                        fake_log)
    monkeypatch.setattr(schedules, "_deadlock_backoff",
                        lambda _a: _no_sleep())
    await schedules.purge_graph_data()
    assert calls == {"purge": 2, "commit": 1}


@pytest.mark.asyncio
async def test_purge_housekeeping_deadlock_habis_meledak(monkeypatch):
    calls = {"purge": 0}

    class _Db:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return False

    async def fake_purge(_db):
        calls["purge"] += 1
        raise _deadlock()

    monkeypatch.setattr(schedules, "SessionLocal", lambda: _Db())
    monkeypatch.setattr(schedules.housekeeping_service, "purge_all",
                        fake_purge)
    monkeypatch.setattr(schedules, "_deadlock_backoff",
                        lambda _a: _no_sleep())
    with pytest.raises(DBAPIError):
        await schedules.purge_housekeeping()
    assert calls["purge"] == schedules._DEADLOCK_ATTEMPTS


# --- C236-2: cleanup device berbeda tidak saling menelan -------------------


@pytest.mark.asyncio
async def test_cleanup_dua_device_berbeda_sama_sama_terantre(monkeypatch):
    from app.services import tr069_service

    calls: list[dict] = []

    async def fake_enqueue(_db, job_type, *, olt_id, onu_id, payload,
                           created_by):
        calls.append({"job_type": job_type, "olt_id": olt_id,
                      "onu_id": onu_id, "payload": payload})

    monkeypatch.setattr(job_service, "enqueue", fake_enqueue)
    db = object()
    await tr069_service.enqueue_device_cleanup(
        db, olt_id=9, onu_id=42, device_id="dev-A", created_by=1)
    await tr069_service.enqueue_device_cleanup(
        db, olt_id=9, onu_id=42, device_id="dev-B", created_by=1)
    # Keduanya terantre sebagai job sendiri tanpa onu_id (indeks
    # anti-numpuk per ONU tidak berlaku); kode lama mengantre
    # dengan onu_id=42 sehingga yang kedua tertelan konflik.
    assert [c["payload"]["cleanup_device_id"] for c in calls] == [
        "dev-A", "dev-B"]
    assert all(c["onu_id"] is None for c in calls)
    assert all(c["payload"]["cleanup_onu_id"] == 42 for c in calls)


@pytest.mark.asyncio
async def test_cleanup_guard_adopsi_ulang_lewat_payload(monkeypatch):
    from app.services import tr069_service

    onu = SimpleNamespace(id=42, olt_id=9, deleted_at=None,
                          genieacs_device_id="dev-A")

    class _Db:
        async def get(self, _model, pk):
            return onu if pk == 42 else None

        async def scalar(self, stmt):
            # Baris cleanup load_only (putaran 594).
            params = stmt.compile().params
            pk = next((v for v in params.values()
                       if isinstance(v, int)
                       and not isinstance(v, bool)), None)
            return onu if pk == 42 else None

        async def execute(self, stmt, *_a, **_kw):
            # Penjaga adopsi ulang kini menanyakan ONU hidup
            # mana pun yang menunjuk device (putaran 263 C1):
            # jawab dari baris fake yang sama.
            params = stmt.compile().params
            device = next((v for v in params.values()
                           if isinstance(v, str)), None)
            live = onu.id if (onu.deleted_at is None
                              and onu.genieacs_device_id == device) else None
            return SimpleNamespace(scalar=lambda: live)

    deleted: list[str] = []

    class _Client:
        async def get_device(self, device_id):
            return {"_id": device_id}

        async def delete_device(self, device_id):
            deleted.append(device_id)

    async def fake_client(_db):
        return _Client()

    async def fake_record(*_a, **_kw):
        return None

    monkeypatch.setattr(tr069_service, "_client", fake_client)
    monkeypatch.setattr(tr069_service, "_record_acs", fake_record)
    job = SimpleNamespace(
        id=7, job_type="tr069_delete_device", onu_id=None,
        created_by=1,
        payload={"cleanup_device_id": "dev-A", "cleanup_onu_id": 42})
    out = await tr069_service.run_acs_action(_Db(), job)
    # ONU hidup menunjuk device yang sama: cleanup dilewati.
    assert "in use again" in out["message"]
    assert deleted == []
    # Device berbeda dari yang ditunjuk ONU: cleanup berjalan.
    job.payload = {"cleanup_device_id": "dev-B", "cleanup_onu_id": 42}
    out = await tr069_service.run_acs_action(_Db(), job)
    assert deleted == ["dev-B"]


# --- C236-4: lepas profil mengantre cleanup ---------------------------------


@pytest.mark.asyncio
async def test_lepas_profil_mengantre_cleanup(monkeypatch):
    from app.drivers.types import DriverResult
    from app.services import onu_service, tr069_service

    onu = SimpleNamespace(id=42, olt_id=9, onu_index=3,
                          serial_number="HWTC23600001",
                          config_method="tr069", tr069_profile_id=5,
                          genieacs_device_id="dev-lepas")
    pon = SimpleNamespace(slot=1, port=2)

    async def fake_load(_db, _job):
        return onu, pon

    async def fake_verify(*_a, **_kw):
        return None

    class _Driver:
        async def set_tr069_profile(self, slot, port, index, acs_url):
            assert acs_url is None
            return DriverResult(success=True, raw_command="no tr069",
                                raw_output="ok")

    cleanups: list[dict] = []

    async def fake_cleanup(_db, *, olt_id, onu_id, device_id, created_by):
        cleanups.append({"olt_id": olt_id, "onu_id": onu_id,
                         "device_id": device_id})

    async def fake_log(*_a, **_kw):
        return None

    monkeypatch.setattr(tr069_service, "_load_onu_pon", fake_load)
    monkeypatch.setattr(onu_service, "_require_position_serial",
                        fake_verify)
    monkeypatch.setattr(tr069_service, "enqueue_device_cleanup",
                        fake_cleanup)
    monkeypatch.setattr(tr069_service, "log_activity", fake_log)
    job = SimpleNamespace(id=7, onu_id=42, created_by=1,
                          payload={"profile_id": None})
    out = await tr069_service.run_tr069_push(object(), job, _Driver())
    assert onu.genieacs_device_id is None
    assert cleanups == [{"olt_id": 9, "onu_id": 42,
                         "device_id": "dev-lepas"}]
    assert "disabled" in out["message"]


# --- C236-5: penanda bulk reboot + recheck peran -----------------------------


@pytest.mark.asyncio
async def test_reboot_massal_berpenanda_bulk(monkeypatch):
    from app.services import olt_service

    captured: dict = {}

    async def fake_many(_db, job_type, *, olt_id, onu_ids, payload=None,
                        priority=100, created_by=None, max_attempts=3):
        captured["payload"] = payload
        return [101]

    class _Db:
        async def execute(self, _stmt):
            return SimpleNamespace(
                scalars=lambda: SimpleNamespace(all=lambda: [42]))

        async def commit(self):
            return None

    async def fake_get_olt(_db, olt_id, _user):
        return SimpleNamespace(id=olt_id)

    async def fake_log(*_a, **_kw):
        return None

    monkeypatch.setattr(job_service, "enqueue_many_onu", fake_many)
    monkeypatch.setattr(olt_service, "get_olt_for_action", fake_get_olt)
    monkeypatch.setattr(olt_service, "log_activity", fake_log)
    monkeypatch.setattr(olt_service, "ensure_writes_allowed", lambda: None)
    user = SimpleNamespace(id=1, role="admin")
    await olt_service._reboot_onus(_Db(), 9, user, None, None, confirm=True)
    assert captured["payload"] == {"bulk": True}


def test_recheck_bulk_hanya_reboot_berpenanda():
    from app.worker.main import MANAGER_JOB_TYPES

    # reboot_onu satuan tetap bukan manager-only; penanda bulk
    # yang membedakannya di recheck worker.
    assert "reboot_onu" not in MANAGER_JOB_TYPES


async def _run_reboot_job(monkeypatch, payload, creator_role="user"):
    from contextlib import asynccontextmanager

    from app.models.job import Job
    from app.models.olt import Olt
    from app.models.onu import Onu
    from app.models.user import User
    from app.worker import main as worker_main

    now = datetime.now(UTC)
    token = now
    job = SimpleNamespace(
        id=31, job_type="reboot_onu", status="running",
        started_at=token, created_at=now, first_claimed_at=now,
        created_by=7, onu_id=5, olt_id=8, payload=payload)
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
async def test_reboot_bulk_pembuat_turun_peran_dibatalkan(monkeypatch):
    captured = await _run_reboot_job(monkeypatch, {"bulk": True})
    assert "executed" not in captured
    assert "no longer authorized" in captured["cancelled"]


@pytest.mark.asyncio
async def test_reboot_satuan_user_tetap_jalan(monkeypatch):
    captured = await _run_reboot_job(monkeypatch, {})
    assert captured.get("executed") is True
    assert "cancelled" not in captured


@pytest.mark.asyncio
async def test_reboot_bulk_manager_tetap_jalan(monkeypatch):
    captured = await _run_reboot_job(
        monkeypatch, {"bulk": True}, creator_role="admin")
    assert captured.get("executed") is True
    assert "cancelled" not in captured


# --- C236-6: jangkar penundaan reset pada requeue shutdown -------------------


@pytest.mark.asyncio
async def test_requeue_shutdown_mereset_jangkar_penundaan():
    from app.repositories import job_repo

    captured: dict = {}

    class _Outcome:
        rowcount = 1

    class _Db:
        async def execute(self, stmt):
            captured["sql"] = str(stmt.compile(
                compile_kwargs={"literal_binds": False}))
            return _Outcome()

        async def rollback(self):
            return None

        async def commit(self):
            return None

    job = SimpleNamespace(id=7, attempts=2, started_at=None,
                          first_claimed_at=datetime.now(UTC))
    # Jalur shutdown: jangkar ikut dikosongkan.
    assert await job_repo.requeue_unpenalized(
        _Db(), job, _timedelta0(), "Worker berhenti", reset_anchor=True)
    assert "first_claimed_at" in captured["sql"]
    assert job.first_claimed_at is None
    # Penundaan sungguhan: jangkar dipertahankan.
    job.first_claimed_at = datetime.now(UTC)
    assert await job_repo.requeue_unpenalized(
        _Db(), job, _timedelta0(), "Menunggu kunci")
    assert "first_claimed_at" not in captured["sql"]


def _timedelta0():
    from datetime import timedelta

    return timedelta(0)


# --- D236-1: token atenuasi rusak tidak mengarang nilai ----------------------


def test_token_atenuasi_rusak_tidak_terbaca():
    from app.drivers.onu_report import parse_attenuation

    base = "down Rx: -22.10 Tx: 3.20 25.30(dB)"
    for rusak in ("1e2(dB)", "-22.11.99(dB)", "25.3.1(dB)"):
        r = parse_attenuation(
            f"up Rx: -23.50 Tx: 2.10 {rusak}\n{base}")
        # Token rusak bukan pengukuran: atenuasi up tidak terbaca,
        # bukan awalan/ekoran numeriknya (kode lama: 2.0/11.99).
        assert r.att_up is None, rusak
        assert r.att_down == 25.30
    sah = parse_attenuation(
        f"up Rx: -23.50 Tx: 2.10 25.60(dB)\n{base}")
    assert sah.att_up == 25.60


# --- D236-2: versi firmware bukan echo perintah ------------------------------


def _fixture(name: str) -> str:
    from pathlib import Path

    return (Path(__file__).parent / "fixtures" / "cli" / name).read_text()


def test_versi_firmware_bukan_echo_perintah():
    from app.drivers.zte_c320 import _parse_software_version

    fx = _fixture("zte_show_version_running_sintetis.txt")
    assert _parse_software_version(fx) == "V2.1.0"
    # VerType huruf kecil tetap baris firmware utama; kode
    # lama jatuh ke fallback dan memilih echo perintah.
    assert _parse_software_version(fx.replace("MVR", "mvr")) == "V2.1.0"
    # Jawaban kosong (echo + prompt saja) tidak terbaca,
    # bukan versi "show version-running".
    assert _parse_software_version(
        "show version-running\nOLT#\n") is None
    # VerTag kosong menggeser BuildTime ke posisi VerTag:
    # tanggal bukan versi.
    assert _parse_software_version(
        fx.replace("V2.1.0            ", "")) is None


# --- D236-3: stanza iface rusak tidak terbaca sebagai ketiadaan ---------------


def test_stanza_iface_terpotong_tidak_terbaca():
    from app.drivers.zte_c320 import parse_onu_running_state

    onu = _fixture("zte_show_running_config_onu.txt")
    iface, _mng = parse_onu_running_state(onu)
    assert iface is not None
    assert set(iface["service_port"]) == {1, 2}
    # Token VLAN service-port 2 hilang: kode lama membaca
    # service_port hanya {1} sehingga pencabutan
    # `no service-port 2` tidak pernah terkirim.
    rusak = onu.replace(
        "service-port 2 vport 2 user-vlan 100 vlan 100",
        "service-port 2 vport 2 user-vlan 100 vlan")
    assert parse_onu_running_state(rusak)[0] is None
    # Baris tcont terpotong: \s+ lama menangkap token baris
    # berikutnya sebagai profil karangan "tcont".
    rusak = onu.replace(
        "tcont 1 profile SMARTOLT-HFA_Lite-UP", "tcont 1 profile")
    assert parse_onu_running_state(rusak)[0] is None
    rusak = onu.replace(
        "gemport 1 traffic-limit downstream SMARTOLT-HFA_Lite-DOWN",
        "gemport 1 traffic-limit downstream")
    assert parse_onu_running_state(rusak)[0] is None


def test_metadata_baris_nama_telanjang_tidak_terbaca():
    import re as _re

    from app.drivers.zte_c320 import _parse_onu_metadata

    onu = _fixture("zte_show_running_config_onu.txt")
    assert (3, 6, 59) in _parse_onu_metadata(onu)
    # Baris `name` telanjang adalah baris rusak, bukan
    # ketiadaan nilai: kode lama mengadopsi "" dan sinkron
    # mengosongkan nama pelanggan DB.
    rusak = _re.sub(r"(?m)^(\s+)name \S.*$", r"\1name", onu, count=1)
    assert (3, 6, 59) not in _parse_onu_metadata(rusak)


# --- D236-4: kelengkapan uplink sebelum sinkron destruktif --------------------


def test_inversi_uplink_stanza_konflik_dan_smartgroup_absen():
    from app.drivers.zte_c320 import invert_uplink_stanzas, parse_uplink_config

    konflik = (
        "interface gei_1/5/1\n switchport vlan 15,100 tag\n!\n"
        "interface gei_1/5/1\n switchport vlan 15 tag\n!\n"
        "interface gei_1/5/2\n switchport vlan 15 tag\n!\n")
    # Stanza ganda ber-isi berbeda: inversi sebagian akan
    # mengklaim VLAN 100 tidak dibawa port mana pun.
    assert invert_uplink_stanzas(parse_uplink_config(konflik)) is None
    anggota = (
        "interface gei_1/10/1\n smartgroup 1 mode active\n!\n"
        "interface gei_1/10/2\n smartgroup 1 mode active\n!\n")
    # Anggota LACP tanpa stanza grupnya: daftar VLAN grup
    # belum terbaca, inversi tidak boleh mengklaim kosong.
    assert invert_uplink_stanzas(parse_uplink_config(anggota)) is None
    lengkap = anggota + (
        "interface smartgroup1\n switchport vlan 15 tag\n!\n")
    inverted = invert_uplink_stanzas(parse_uplink_config(lengkap))
    assert inverted is not None
    assert inverted[0] == {15: {"gei_1/10/1": "tagged",
                                "gei_1/10/2": "tagged"}}


@pytest.mark.asyncio
async def test_uplink_status_gagal_tetap_baris_penanda():
    from app.drivers.types import InterfaceStatus
    from app.drivers.zte_c320 import ZteC320Driver

    driver = ZteC320Driver.__new__(ZteC320Driver)
    driver._host = "192.0.2.236"
    driver._cli_port = 23

    async def fake_bulkwalk(_oid):
        return []

    driver._snmp = SimpleNamespace(bulkwalk=fake_bulkwalk)

    async def fake_range(_cli, _run):
        # gei_1/5/1 menjawab %Error: hanya 5/2 terparse.
        return {"gei_1/5/2": InterfaceStatus(
            name="gei_1/5/2", link="up", admin_status="activate")}

    async def fake_read(_cli, command, **_kw):
        name = command.rsplit(" ", 1)[-1]
        return f"interface {name}\n switchport vlan 15 tag\n!\n"

    async def fake_tasks(tasks):
        for task in tasks:
            await task(object())

    driver._port_status_range = fake_range
    driver._read = fake_read
    driver._run_cli_tasks = fake_tasks
    rows = await driver._read_uplinks(
        ["gei_1/5/1", "gei_1/5/2"], [], {}, force=True)
    by_name = {r.name: r for r in rows}
    # Port yang bacaannya gagal tetap tampil sebagai penanda
    # tidak terbaca; gerbang sinkron konsumen
    # all(stanza_read) menjadi False sehingga tidak ada
    # keanggotaan VLAN yang dikosongkan.
    assert by_name["gei_1/5/1"].stanza_read is False
    assert by_name["gei_1/5/1"].link is None
    assert by_name["gei_1/5/2"].stanza_read is True
    assert not all(r.stanza_read for r in rows)


# --- D236-5: pri 0 asing dicabut builder WAN ----------------------------------


def test_wan_upsert_mencabut_pri0_asing():
    from app.drivers.zte_onu_actions import build_wan_vlan_upsert

    iface_state = {"service_port": {
        1: {"vport": 1, "user_vlan": 200, "vlan": 200}}}
    mng_state = {"flow_pri_vlan": {1: [(0, 15), (5, 300)]},
                 "vlan_filter": {1: [(0, 15)]}}
    for old in (100, None):
        cmds = build_wan_vlan_upsert(
            3, 6, 59, new_vlan=200, old_vlan=old,
            iface_state=iface_state, mng_state=mng_state)
        # Entri pri 0 asing (15) dicabut sebelum pri 0 baru;
        # entri pri 5 (VLAN terpasang) tidak disentuh.
        assert cmds.index("no flow 1 pri 0 vlan 15") < cmds.index(
            "flow 1 pri 0 vlan 200")
        assert "no vlan-filter iphost 1 pri 0 vlan 15" in cmds
        assert not any("pri 5" in c for c in cmds)
    sudah = build_wan_vlan_upsert(
        3, 6, 59, new_vlan=200, old_vlan=200,
        iface_state=iface_state,
        mng_state={"flow_pri_vlan": {1: [(0, 200), (5, 300)]},
                   "vlan_filter": {1: [(0, 200)]}})
    assert sudah == []


# --- D236-6: temperature 0 sentinel dan token ketat -----------------------------------


@pytest.mark.asyncio
async def test_suhu_snmp_sentinel_dan_notasi_ilmiah():
    from app.drivers.zte_c320 import OID_OLT_TEMPERATURE, ZteC320Driver

    driver = ZteC320Driver.__new__(ZteC320Driver)
    answers = {}

    async def fake_bulkwalk(_oid):
        return answers.get("rows", [])

    driver._snmp = SimpleNamespace(bulkwalk=fake_bulkwalk)
    for raw, expected in ((0, None), ("1e2", None), ("nan", None),
                          (45, 45.0), ("59.5", 59.5)):
        answers["rows"] = [(f"{OID_OLT_TEMPERATURE}.1", raw)]
        assert await driver._snmp_temperature_c() == expected, raw


def test_suhu_detail_info_nol_sentinel():
    from app.drivers.zte_c320 import _parse_onu_detail_info

    detail = _parse_onu_detail_info(
        "Temperature : 0.00 C\nVoltage : 3.30 V\n")
    assert detail.temperature_c is None
    assert detail.voltage_v == 3.3
    detail = _parse_onu_detail_info("Temperature : 41.50 C\n")
    assert detail.temperature_c == 41.5


# --- D236-7: redaksi bentuk label dan akhiran kata kunci ------------------------


def test_redaksi_bentuk_baru_236():
    from app.drivers.errors import redact_secrets

    bocor = {
        "snmp-server host 10.0.0.1 informs timeout 10 retries 3 "
        "S3cretComm": "S3cretComm",
        "community name: S3cretNameForm": "S3cretNameForm",
        "password-hash: S3cretHash": "S3cretHash",
        "session-id: S3cretSess": "S3cretSess",
        "sessionid=S3cretSess2": "S3cretSess2",
        "password2: S3cretPw2": "S3cretPw2",
        "snmp-server host 10.0.0.1 version 2c S3cretOk": "S3cretOk",
    }
    for text, secret in bocor.items():
        out = redact_secrets(text)
        assert secret not in out, text
        assert "<REDACTED>" in out, text
    # Bentuk sah tidak ikut tersensor.
    assert redact_secrets("monkey business as usual") == \
        "monkey business as usual"
    assert redact_secrets("key default") == "key default"


# --- C236-3: penanda payload replace bertahan melewati retry (DB) -------------


async def _db_up() -> bool:
    from sqlalchemy import text

    from app.core.db import engine

    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


@pytest.mark.asyncio
async def test_replace_retry_sesudah_pick_commit_tetap_cleanup(monkeypatch):
    """Worker mati after commit pick index authorize (serial baru
    + genieacs_device_id=None terpersist) tetapi sebelum
    mark_success: retry replace wajib tetap mengantre cleanup
    device lama dari penanda payload. Kode lama membaca
    old_genieacs dari baris DB yang sudah dikosongkan commit
    pick, jadi cleanup is not pernah terantre."""
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    import uuid

    from sqlalchemy import delete, select

    from app.core.db import SessionLocal
    from app.core.security import hash_password
    from app.models.activity_log import ActivityLog
    from app.models.job import Job
    from app.models.olt import Olt, PonPort
    from app.models.onu import Onu
    from app.models.user import User
    from app.services import onu_service

    # tag huruf besar: serial produksi dikanonikkan normalize_serial
    # (huruf besar), jadi serial uji harus sudah kanonis.
    tag = uuid.uuid4().hex[:6].upper()
    old_sn = f"OLD{tag}236"
    new_sn = f"NEW{tag}236"
    ids = {}
    try:
        async with SessionLocal() as db:
            admin = User(username=f"r236_{tag}", full_name=tag,
                         password_hash=hash_password("password1234"),
                         role="admin")
            db.add(admin)
            await db.flush()
            olt = Olt(name=f"r236_{tag}", host="192.0.2.236",
                      vendor="zte", model="C320", cli_username="x",
                      cli_password_enc=b"x", snmp_community_enc=b"x",
                      owner_id=admin.id, pon_port_count=16,
                      cli_port=36000 + int(tag, 16) % 9000,
                      snmp_port=1162)
            db.add(olt)
            await db.flush()
            pon = PonPort(olt_id=olt.id, slot=1, port=1)
            db.add(pon)
            await db.flush()
            onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=None,
                      serial_number=old_sn, customer_name="Customer",
                      status="offline", config_state="failed",
                      genieacs_device_id="dev-lama236")
            db.add(onu)
            await db.flush()
            job = Job(job_type="replace_onu", olt_id=olt.id,
                      onu_id=onu.id,
                      payload={"serial_number": new_sn},
                      created_by=admin.id,
                      run_after=datetime.now(UTC))
            db.add(job)
            await db.commit()
            ids = {"admin": admin.id, "olt": olt.id, "pon": pon.id,
                   "onu": onu.id, "job": job.id}

        class _Driver:
            async def verify_onu_serial(self, slot, port, index, serial):
                return "absent"

            async def delete(self, slot, port, index):
                # C299-4: posisi absent tetap lewat driver.delete
                # supaya write mempersist hapus percobaan lama.
                from app.drivers.base import DriverResult

                return DriverResult(success=True, raw_command="no onu",
                                    raw_output="ok")

        calls = {"n": 0}

        async def fake_authorize(db, job, driver):
            calls["n"] += 1
            if calls["n"] == 1:
                # Commit pick index persis seperti authorize asli:
                # serial baru + index + id ACS kosong terpersist,
                # lalu worker mati sebelum mark_success.
                onu = await db.get(Onu, job.onu_id)
                onu.onu_index = 7
                onu.genieacs_device_id = None
                await db.commit()
                raise KeyboardInterrupt
            return {"raw_command": "authorize ok"}

        monkeypatch.setattr(onu_service, "authorize_onu", fake_authorize)

        async with SessionLocal() as db:
            job = await db.get(Job, ids["job"])
            with pytest.raises(KeyboardInterrupt):
                await onu_service.replace_onu(db, job, _Driver())
        async with SessionLocal() as db:
            job = await db.get(Job, ids["job"])
            assert job.payload.get(
                "replace_old_genieacs_device_id") == "dev-lama236"
            onu = await db.get(Onu, ids["onu"])
            assert onu.genieacs_device_id is None
            assert onu.serial_number == new_sn
            await onu_service.replace_onu(db, job, _Driver())
            await db.commit()
        async with SessionLocal() as db:
            cleanup = await db.scalar(select(Job).where(
                Job.olt_id == ids["olt"],
                Job.job_type == "tr069_delete_device"))
            assert cleanup is not None
            assert cleanup.payload["cleanup_device_id"] == "dev-lama236"
            assert cleanup.payload["cleanup_onu_id"] == ids["onu"]
            assert cleanup.onu_id is None
    finally:
        if ids:
            async with SessionLocal() as db:
                await db.execute(delete(ActivityLog).where(
                    ActivityLog.olt_id == ids["olt"]))
                await db.execute(delete(Job).where(
                    Job.olt_id == ids["olt"]))
                await db.execute(delete(Onu).where(
                    Onu.olt_id == ids["olt"]))
                await db.execute(delete(PonPort).where(
                    PonPort.olt_id == ids["olt"]))
                await db.execute(delete(Olt).where(Olt.id == ids["olt"]))
                await db.execute(delete(User).where(
                    User.id == ids["admin"]))
                await db.commit()


# --- Penjaga tiga bug 2026-12-02 ------------------------------------------


def test_penjaga_bug_2026_12_02():
    from app.drivers.zte_c320 import (
        PHASE_STATE_TO_STATUS, _decode_onu_rx_dbm, phase_state_to_status,
    )

    for raw in (0, 1, 2, 3, 4, 5, 6, 99, None, "x"):
        assert phase_state_to_status(raw) in (
            set(PHASE_STATE_TO_STATUS.values()) | {"unknown"})
    rx = _decode_onu_rx_dbm(2500)
    assert isinstance(rx, float)
