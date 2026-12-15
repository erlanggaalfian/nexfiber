"""Putaran 18 (jalan 13:20): area E (kinerja) + F (tes) dan sisa putaran 17.

Cacat yang ditutup:
- enqueue job menerima pasangan (onu_id, olt_id) yang is not cocok:
  worker membangun driver dari olt job sedangkan handler membaca
  posisi dari baris ONU, jadi pasangan keliru mengirim perintah CLI
  ke OLT fisik yang salah. Cek pusat di enqueue + cek ulang di worker.
- _fail_fallback menyalin sebagian aturan _fail dan menyimpang:
  test_connection yang is rejected device menjadi permanen pada
  percobaan pertama, IntegrityError di-retry mengulang operasi
  device, pesan operator CommandValidationError berubah generik,
  penanda replace konflik unik dan status OLT hilang. Keduanya kini
  berbagi _apply_failure_outcome.
- list_onu_ids menjawab daftar kosong/parsial for keluaran yang
  is not terparse (not galat device), sehingga authorize bisa
  memilih index yang is already used by ONU hasil CLI. Keluaran tanpa
  header interface or dengan baris onu rusak kini gagal-baca
  eksplisit.
- Daftar Configured (onu_repo.search) mengevaluasi seluruh filter
  dua kali per muat (query count lalu query baris) dan men-join Olt
  dua kali for ambang rx_warn. Total kini count(*) OVER() di query
  baris itu sendiri dan ambang rx_warn memakai join Olt utama.
"""

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.exc import IntegrityError

from app.core.exceptions import (
    CommandRejectedError,
    DriverError,
    ValidationAppError,
)
from app.drivers.errors import CommandValidationError
from app.drivers.zte_c320 import ZteC320Driver
from app.models.onu import OnuStatus
from app.repositories import onu_repo
from app.schemas.onu import OnuRow
from app.services import job_service, onu_service
from app.worker import main as worker_main

NOW = datetime(2026, 12, 4, 6, 20, tzinfo=UTC)


# --- 17a: pasangan (onu_id, olt_id) di enqueue pusat -------------------------


class _Savepoint:
    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False


class _EnqueueDb:
    """Sesi at least for enqueue: get OLT aktif + ONU yang disiapkan."""

    def __init__(self, onu):
        self._onu = onu
        self.added: list = []

    async def get(self, model, ident, **_kw):
        if model.__name__ == "Olt":
            return SimpleNamespace(id=ident, deleted_at=None, is_active=True)
        if model.__name__ == "Onu":
            return self._onu
        return None

    def add(self, obj):
        self.added.append(obj)

    def begin_nested(self):
        return _Savepoint()

    async def flush(self):
        pass


async def test_enqueue_onu_milik_olt_lain_ditolak():
    db = _EnqueueDb(SimpleNamespace(id=5, olt_id=99))
    with pytest.raises(ValidationAppError):
        await job_service.enqueue(db, "reboot_onu", olt_id=31, onu_id=5,
                                  created_by=1)
    assert db.added == []


async def test_enqueue_onu_tidak_ditemukan_ditolak():
    db = _EnqueueDb(None)
    with pytest.raises(ValidationAppError):
        await job_service.enqueue(db, "reboot_onu", olt_id=31, onu_id=5,
                                  created_by=1)
    assert db.added == []


async def test_enqueue_onu_pasangan_cocok_lolos():
    db = _EnqueueDb(SimpleNamespace(id=5, olt_id=31))
    job = await job_service.enqueue(db, "reboot_onu", olt_id=31, onu_id=5,
                                    created_by=1)
    assert job.onu_id == 5 and job.olt_id == 31
    assert db.added == [job]


# --- 17a: cek ulang pasangan di worker sebelum handler jalan -----------------


class _SessionCM:
    def __init__(self, db):
        self._db = db

    async def __aenter__(self):
        return self._db

    async def __aexit__(self, exc_type, exc, tb):
        return False


async def test_worker_menolak_job_onu_milik_olt_lain(monkeypatch):
    job = SimpleNamespace(id=77, job_type="reboot_onu", onu_id=5, olt_id=31,
                          status="running", started_at=NOW, created_by=None,
                          attempts=1, max_attempts=1, created_at=NOW)
    olt = SimpleNamespace(id=31, deleted_at=None, is_active=True)
    onu = SimpleNamespace(id=5, olt_id=99)

    class _Db:
        async def get(self, model, ident, **_kw):
            return {"Job": job, "Onu": onu, "Olt": olt}.get(model.__name__)

        async def execute(self, stmt, *_a, **_kw):
            # Recheck pasangan (onu_id, olt_id) worker satu kolom
            # (putaran 589): jawab baris olt_id ONU fixture (99,
            # tetap beda dari olt job 31 sehingga ditolak).
            if "onus.olt_id" in str(stmt):
                return SimpleNamespace(
                    first=lambda: (onu.olt_id,), rowcount=1)
            return SimpleNamespace(rowcount=0)

    monkeypatch.setattr(worker_main, "SessionLocal", lambda: _SessionCM(_Db()))
    monkeypatch.setattr(worker_main.olt_repo, "lock_olt",
                        AsyncMock(return_value=olt))
    execute = AsyncMock()
    monkeypatch.setattr(worker_main, "_execute_with_heartbeat", execute)
    fail = AsyncMock()
    monkeypatch.setattr(worker_main, "_fail", fail)

    await worker_main.run_job(77, 31, NOW)

    execute.assert_not_awaited()
    fail.assert_awaited_once()
    assert isinstance(fail.await_args.args[2], ValidationAppError)


# --- 17b: _fail_fallback menyamai _fail --------------------------------------


class _PgOrig(Exception):
    def __init__(self, sqlstate, constraint=None):
        super().__init__("unique violation")
        self.sqlstate = sqlstate
        self.diag = SimpleNamespace(constraint_name=constraint)


def _unique_exc(constraint="uq_onu_olt_serial"):
    return IntegrityError("INSERT INTO onus", {}, _PgOrig("23505", constraint))


class _FallbackDb:
    def __init__(self, job, onu=None, olt=None):
        self._job = job
        self._onu = onu
        self._olt = olt

    async def get(self, model, ident, **_kw):
        return {"Job": self._job, "Onu": self._onu,
                "Olt": self._olt}.get(model.__name__)

    async def execute(self, stmt):
        if getattr(stmt, "is_update", False) and stmt.table.name == "olts":
            # Penanda unreachable UPDATE dua kolom (591): terapkan ke
            # namespace OLT palsu seperti mutasi instance lama.
            for column, value in stmt._values.items():
                if column.key != "updated_at":
                    setattr(self._olt, column.key,
                            getattr(value, "value", value))
            return SimpleNamespace(rowcount=1)
        return SimpleNamespace(
            rowcount=0, first=lambda: (None, None, None))


def _job_ns(**over):
    base = dict(id=88, job_type="authorize_onu", onu_id=5, olt_id=31,
                status="running", started_at=NOW, created_by=1,
                attempts=1, max_attempts=3, created_at=NOW)
    base.update(over)
    return SimpleNamespace(**base)


async def _run_fallback(monkeypatch, job, exc, onu=None, olt=None):
    db = _FallbackDb(job, onu=onu, olt=olt)
    monkeypatch.setattr(worker_main, "SessionLocal", lambda: _SessionCM(db))
    mark = AsyncMock(return_value=True)
    monkeypatch.setattr(worker_main.job_repo, "mark_failed", mark)
    monkeypatch.setattr(worker_main, "log_activity", AsyncMock())
    await worker_main._fail_fallback(job.id, exc, NOW)
    return mark


async def test_fallback_test_connection_ditolak_tetap_retry(monkeypatch):
    job = _job_ns(job_type="test_connection", onu_id=None)
    olt = SimpleNamespace(id=31, status="online", last_error=None)
    mark = await _run_fallback(
        monkeypatch, job,
        CommandRejectedError("CLI dan SNMP sama-sama gagal"), olt=olt)
    # Bukan permanen: attempts tidak dimaksimalkan, retry backoff jalan.
    assert job.attempts == 1
    assert mark.await_args.args[2] == "CLI dan SNMP sama-sama gagal"
    # Penanda OLT yang sama dengan _fail tetap ditulis.
    assert olt.status == "unreachable"


async def test_fallback_konflik_unik_replace_permanen_dan_menandai(monkeypatch):
    job = _job_ns(job_type="replace_onu")
    onu = SimpleNamespace(id=5, deleted_at=None, config_state="success",
                          last_sync_at=NOW)
    mark = await _run_fallback(monkeypatch, job, _unique_exc(), onu=onu)
    assert job.attempts == job.max_attempts
    assert mark.await_args.args[2] == \
        "Serial Number already used by another ONU on this OLT"
    assert onu.config_state == "failed"
    assert onu.last_sync_at is None
    worker_main.log_activity.assert_awaited_once()


async def test_fallback_pesan_validasi_perintah_tidak_generik(monkeypatch):
    job = _job_ns()
    mark = await _run_fallback(
        monkeypatch, job, CommandValidationError("perintah is not sah"))
    assert job.attempts == job.max_attempts
    assert mark.await_args.args[2] == "perintah is not sah"


async def test_fallback_galat_tak_terduga_generik_dan_retry(monkeypatch):
    job = _job_ns()
    mark = await _run_fallback(monkeypatch, job, RuntimeError("detail rahasia"))
    assert job.attempts == 1
    assert mark.await_args.args[2] == "Internal error while running the job"


async def test_fallback_klaim_berpindah_dilewati(monkeypatch):
    job = _job_ns(status="pending", started_at=None)
    mark = await _run_fallback(monkeypatch, job, RuntimeError("x"))
    mark.assert_not_awaited()


# --- 17c: list_onu_ids gagal-baca eksplisit ----------------------------------


def _driver_with_output(output: str) -> ZteC320Driver:
    driver = ZteC320Driver.__new__(ZteC320Driver)

    class _CliCM:
        async def __aenter__(self):
            return object()

        async def __aexit__(self, exc_type, exc, tb):
            return False

    async def fake_read(cli, command, read_timeout=60):
        return output

    driver._open_cli = lambda: _CliCM()
    driver._read = fake_read
    return driver


_VALID = ("Building configuration...\n"
          "interface gpon-olt_1/4/1\n"
          " onu 10 type ALL-ONT sn TESTSN000010\n"
          " onu 11 type F660 sn TESTSN000011\n"
          "!\nend\n")


async def test_list_onu_ids_keluaran_sah():
    assert await _driver_with_output(_VALID).list_onu_ids(4, 1) == [10, 11]


async def test_list_onu_ids_pon_kosong_sah():
    output = "interface gpon-olt_1/4/1\n!\nend\n"
    assert await _driver_with_output(output).list_onu_ids(4, 1) == []


@pytest.mark.parametrize("output", [
    "ZXAN#\n",
    "",
    "interface gpon-olt_1/4/2\n onu 10 type ALL-ONT sn TESTSN000010\n!\nend\n",
    "interface gpon-olt_1/4/1\n onu 12 type\n!\nend\n",
    "interface gpon-olt_1/4/1\n onu abc type ALL-ONT sn TESTSN000010\n!\nend\n",
    "interface gpon-olt_1/4/1\n onu 12 ty ALL-ONT\n!\nend\n",
    "%Error 20202 Invalid parameter.\n",
])
async def test_list_onu_ids_tidak_terparse_gagal_jujur(output):
    with pytest.raises(DriverError):
        await _driver_with_output(output).list_onu_ids(4, 1)


# --- E: search Configured satu query window count ----------------------------


class _SearchDb:
    def __init__(self, rows, scalar_total=0):
        self._rows = rows
        self._scalar_total = scalar_total
        self.execute_stmts: list = []
        self.scalar_stmts: list = []

    async def execute(self, stmt):
        self.execute_stmts.append(stmt)
        if "settings" in str(stmt):
            # Query ambang rx_warn per OLT (putaran 40): satu baris
            # OLT id 1 dengan ambang -27,5. Putaran 54 mengambil nilai
            # kunci itu sebagai teks JSONB (`->>`), jadi barisnya
            # (id, "-27.5"), bukan dict settings utuh.
            from types import SimpleNamespace
            return SimpleNamespace(
                all=lambda: [(1, "-27.5")])
        return list(self._rows)

    async def scalar(self, stmt):
        self.scalar_stmts.append(stmt)
        return self._scalar_total


def _search_kwargs(**over):
    base = dict(q=None, olt_id=None, pon_port_id=None, state=None,
                download_speed_profile_id=None, upload_speed_profile_id=None,
                sort="serial", page=1, size=10)
    base.update(over)
    return base


async def test_search_total_dari_cte_satu_query():
    rows = [tuple(range(13)) + (7,), tuple(range(13)) + (7,)]
    db = _SearchDb(rows)
    found, total = await onu_repo.search(db, None, **_search_kwargs())
    assert total == 7
    assert found == [tuple(range(13)), tuple(range(13))]
    assert len(db.execute_stmts) == 1
    assert db.scalar_stmts == []
    # Putaran 150: total dari CTE total dalam statement yang
    # sama, bukan count() OVER() window.
    sql = str(db.execute_stmts[0])
    assert "count(*) OVER" not in sql
    assert "page AS" in sql and "total AS" in sql


async def test_search_halaman_kosong_pertama_tanpa_count():
    db = _SearchDb([])
    found, total = await onu_repo.search(db, None, **_search_kwargs())
    assert (found, total) == ([], 0)
    assert db.scalar_stmts == []


async def test_search_ekor_paginasi_total_dari_cte():
    # Putaran 150: halaman kosong pada offset > 0 membawa total
    # lewat baris LEFT JOIN CTE total (Onu NULL + total), tanpa
    # statement count cadangan terpisah.
    db = _SearchDb([(None,) * 13 + (42,)])
    found, total = await onu_repo.search(
        db, None, **_search_kwargs(page=3, size=10))
    assert (found, total) == ([], 42)
    assert len(db.execute_stmts) == 1
    assert db.scalar_stmts == []
    assert "count(*)" in str(db.execute_stmts[0])


async def test_search_rx_warn_satu_join_olts():
    from sqlalchemy.dialects import postgresql

    db = _SearchDb([tuple(range(13)) + (1,)])
    await onu_repo.search(db, None, **_search_kwargs(state="rx_warn"))
    # Putaran 40 (E-10): ambang per OLT dihitung sekali di Python
    # (statement pertama), jadi statement halaman tidak lagi memuat
    # JSONB signal_warn_dbm maupun join alias ambang; join olts yang
    # tersisa hanya join nama OLT probe PK untuk baris halaman.
    sql = str(db.execute_stmts[1].compile(
        dialect=postgresql.dialect(),
        compile_kwargs={"literal_binds": True}))
    assert "signal_warn_dbm" not in sql
    assert "-27.5" in sql
    assert sql.count("JOIN olts AS") == 0
    assert sql.count("JOIN olts") == 1


# --- Penjaga regresi 2026-12-02 ----------------------------------------------


def test_status_perhatian_nilai_enum_sah():
    assert set(onu_repo.ATTENTION_DOWN_STATUSES) <= set(OnuStatus.enums)
    assert set(onu_repo.DOWN_STATUSES) <= set(OnuStatus.enums)
    for status in OnuStatus.enums:
        kind = onu_repo._attention_kind(status, "good")
        assert kind is None or kind in {
            "los", "down", "powerdown", "critical", "weak"}


def test_rx_power_dbm_respons_angka_bukan_string():
    row = OnuRow(
        id=1, serial_number="ZTEGC0000001", name=None, customer_name=None,
        customer_id=None, olt_id=1, olt_name="OLT", slot=1, port=1,
        onu_index=1, onu_type=None, status="online", config_state="success",
        admin_state="enabled", rx_power_dbm=Decimal("-20.50"),
        olt_rx_power_dbm=Decimal("-24.25"), download_profile_name=None,
        upload_profile_name=None, vlan_number=None, zone_name=None,
        splitter_name=None, last_seen_at=None, last_down_at=None,
        last_down_reason=None)
    parsed = json.loads(row.model_dump_json())
    assert isinstance(parsed["rx_power_dbm"], float)
    assert parsed["rx_power_dbm"] == -20.5
    assert isinstance(parsed["olt_rx_power_dbm"], float)


def test_interval_date_bin_timedelta_bukan_string():
    for bucket in onu_service.SIGNAL_BUCKETS.values():
        assert bucket is None or isinstance(bucket, timedelta)
