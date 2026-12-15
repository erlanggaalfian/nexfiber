"""Putaran 273 E/F: urutan fetch optik/metadata, kunci OLT
ramping, scrub housekeeping ramping, indeks probe jadwal v2.

- E273-1: sync_onu_optical (jalur mandiri) dan
  onboarding_sync.sync_onu_metadata (jalur tanpa pra-baca)
  memuat armada ONU dari DB SEBELUM bulkwalk SNMP-nya:
  SELECT itu membuka transaksi yang tertahan
  idle-in-transaction selama walk berjalan (koneksi pool +
  horizon xmin) dan potret status/deskripsi ONU menua selama
  walk. Keduanya kini fetch dulu, muat armada sesudahnya
  (pola sync_onu_status/metadata/unconfigured).
- E273-2: lock_olt menarik entitas Olt utuh (JSONB
  cards/settings/uplink + kredensial terenkripsi) pada tiap
  enqueue dan kunci fase tulis padahal pemanggilnya hanya
  menilai deleted_at/is_active. state_only membatasi
  SELECT-nya ke tiga kolom keadaan.
- E273-3: empat loop scrub housekeeping memilih entitas Job
  penuh per batch 20.000: loop payload ikut men-detoast
  result (running_config megabita) dan loop result ikut
  menarik payload. load_only per loop membatasi kolomnya ke
  yang benar-benar dibaca/ditulis loop itu.
- E273-4: indeks parsial probe jadwal (270) tertinggal dari
  predikat query 272: gerbang save menilai
  max(coalesce(finished_at, created_at)) dan probe backup
  menghitung cancelled-operator. Migrasi e2130a000054
  menyelaraskan kunci/predikat indeksnya.
- F273: pin tiga bug 2026-12-02 (status perhatian enum sah,
  rx_power_dbm angka, date_bin timedelta) di jalur yang
  disentuh putaran ini.
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy import func, or_, select
from sqlalchemy.dialects import postgresql

from app.models.job import Job
from app.models.onu import OnuStatus
from app.repositories import olt_repo, onu_repo
from app.repositories.job_repo import OPERATOR_CANCEL_MESSAGE
from app.services import housekeeping_service, onboarding_sync, sync_service
from app.services import job_service
from app.core.signal import valid_rx_dbm


# --- E273-1: fetch optik mendahului muatan armada ---------------------------


class _OpticalDb:
    def __init__(self):
        self.added = []

    def add(self, row):
        self.added.append(row)

    async def execute(self, _stmt):
        return iter([])


@pytest.mark.asyncio
async def test_optik_fetch_sebelum_muat_armada(monkeypatch):
    events = []

    class _Driver:
        async def fetch_optical(self, _slot, _port):
            events.append("fetch")
            return [SimpleNamespace(
                slot=1, port=1, onu_id=1, serial_number="ABC123",
                rx_power_dbm=-20.0, tx_power_dbm=2.0,
                olt_rx_power_dbm=-21.0, temperature_c=40.0,
                voltage_v=3.3, bias_current_ma=10.0)]

    onu = SimpleNamespace(
        id=7, serial_number="ABC123", status="online",
        rx_power_dbm=None, tx_power_dbm=None, olt_rx_power_dbm=None,
        temperature_c=None, voltage_v=None, bias_current_ma=None,
        registered_at=None, last_sync_at=None)

    async def fake_onus(_db, _olt_id):
        events.append("onus_load")
        return {(1, 1, 1): onu}

    async def fake_lock(_db, _olt_id, claim=None):
        events.append("lock")

    monkeypatch.setattr(sync_service, "_onus_by_position", fake_onus)
    monkeypatch.setattr(
        sync_service.olt_repo, "lock_olt_for_write_phase", fake_lock)
    db = _OpticalDb()
    olt = SimpleNamespace(id=1, settings=None)
    out = await sync_service.sync_onu_optical(db, olt, _Driver())
    assert events[0] == "fetch"
    assert events.index("fetch") < events.index("onus_load")
    assert out["updated"] == 1
    assert onu.rx_power_dbm == -20.0
    assert len(db.added) == 1
    assert db.added[0].sampled_at is not None


@pytest.mark.asyncio
async def test_metadata_fetch_sebelum_muat_armada(monkeypatch):
    events = []

    class _Driver:
        async def fetch_provisioning(self):
            events.append("fetch")
            return SimpleNamespace(profiles=[], onus=[])

    class _Db:
        async def execute(self, _stmt):
            events.append("onus_load")
            return SimpleNamespace(scalars=lambda: [])

    async def fake_lock(_db, _olt_id, claim=None):
        events.append("lock")

    async def fake_meta(_db, _olt, _onus, **_kw):
        return {}

    async def fake_prov(_db, _olt, _prov, _onus, _now, **_kw):
        return {}

    monkeypatch.setattr(
        onboarding_sync.olt_repo, "lock_olt_for_write_phase", fake_lock)
    monkeypatch.setattr(
        onboarding_sync, "_metadata_from_description", fake_meta)
    monkeypatch.setattr(
        onboarding_sync, "_provisioning_from_snmp", fake_prov)
    olt = SimpleNamespace(id=1, owner_id=1)
    out = await onboarding_sync.sync_onu_metadata(
        _Db(), olt, _Driver(), prefetched_provisioning=None)
    assert events.index("fetch") < events.index("onus_load")
    assert out["onus"] == 0


# --- E273-2: kunci OLT ramping ----------------------------------------------


class _LockDb:
    """Sesi Postgres palsu jalur _lock_olt_row: scalar menangkap
    statement dan mengembalikan baris mentah."""

    def __init__(self):
        self.stmts = []
        self.bind = SimpleNamespace(
            dialect=SimpleNamespace(name="postgresql"))

    async def scalar(self, stmt):
        self.stmts.append(stmt)
        return SimpleNamespace(id=7, deleted_at=None, is_active=True)

    async def execute(self, stmt):
        # Jalur state_only kolom (putaran 296): execute
        # menjawab baris kolom keadaan.
        self.stmts.append(stmt)
        row = SimpleNamespace(id=7, deleted_at=None, is_active=True,
                              max_onu_per_port=128)

        class _Result:
            def first(self):
                return row

        return _Result()


def _select_list(stmt) -> str:
    sql = str(stmt.compile(dialect=postgresql.dialect()))
    return sql.split(" FROM ")[0]


@pytest.mark.asyncio
async def test_lock_olt_state_only_ramping():
    db = _LockDb()
    row, held = await olt_repo._lock_olt_row(db, 7, None, state_only=True)
    assert held is True and row.id == 7
    cols = _select_list(db.stmts[0])
    assert "olts.deleted_at" in cols and "olts.is_active" in cols
    assert "olts.cards" not in cols
    assert "olts.settings" not in cols
    assert "cli_password_enc" not in cols
    assert "snmp_community_enc" not in cols
    assert "FOR UPDATE" in str(
        db.stmts[0].compile(dialect=postgresql.dialect()))


@pytest.mark.asyncio
async def test_lock_olt_penuh_tetap_entitas_utuh():
    db = _LockDb()
    await olt_repo._lock_olt_row(db, 7, None)
    cols = _select_list(db.stmts[0])
    assert "olts.cards" in cols and "olts.settings" in cols


@pytest.mark.asyncio
async def test_fase_tulis_memakai_state_only(monkeypatch):
    seen = {}

    async def fake_lock(_db, _olt_id, **kw):
        seen.update(kw)
        return SimpleNamespace(id=1, deleted_at=None, is_active=True)

    monkeypatch.setattr(olt_repo, "lock_olt", fake_lock)
    locked = await olt_repo.lock_olt_for_write_phase(
        SimpleNamespace(), 1)
    assert locked.id == 1
    assert seen.get("state_only") is True


@pytest.mark.asyncio
async def test_enqueue_memakai_state_only(monkeypatch):
    seen = {}

    async def fake_lock(_db, _olt_id, **kw):
        seen.update(kw)
        return SimpleNamespace(deleted_at=None, is_active=True)

    class _Db:
        def add(self, _job):
            pass

        async def flush(self):
            pass

        def begin_nested(self):
            class _Ctx:
                async def __aenter__(self):
                    return None

                async def __aexit__(self, *_a):
                    return False

            return _Ctx()

    monkeypatch.setattr(job_service.olt_repo, "lock_olt", fake_lock)
    job = await job_service.enqueue(
        _Db(), "sync_onu_status", olt_id=31)
    assert job.job_type == "sync_onu_status"
    assert seen.get("state_only") is True


# --- E273-3: scrub housekeeping ramping -------------------------------------


class _ScrubResult:
    def __init__(self, rows):
        self._rows = rows

    def scalars(self):
        return iter(self._rows)

    def scalar_one_or_none(self):
        return None


class _ScrubDb:
    def __init__(self, batches):
        self._batches = list(batches)
        self.stmts = []
        self.commits = 0

    async def get(self, _model, _key):
        return None

    async def execute(self, stmt, *_a, **_kw):
        self.stmts.append(stmt)
        rows = self._batches.pop(0) if self._batches else []
        return _ScrubResult(rows)

    async def commit(self):
        self.commits += 1


@pytest.mark.asyncio
async def test_scrub_load_only_per_loop_dan_perilaku():
    job_result = SimpleNamespace(
        result={"running_config": "rahasia", "x": 1})
    job_payload = SimpleNamespace(payload={"password": "abc123"})
    job_text = SimpleNamespace(
        id=9, error_message="password abc123",
        result={"message": "password abc123"})
    db = _ScrubDb([[job_result], [job_payload], [], [job_text], [], []])
    total = await housekeeping_service.scrub_sensitive_job_results(
        db, now=datetime(2026, 12, 10, tzinfo=UTC))
    # Perilaku scrub tidak berubah.
    assert job_result.result == {"x": 1, "sensitive_scrubbed": True}
    assert job_payload.payload["password"] is None
    assert job_payload.payload["sensitive_scrubbed"] is True
    assert "abc123" not in job_text.error_message
    assert "abc123" not in job_text.result["message"]
    assert total == 3
    # Bentuk statement: daftar SELECT tiap loop hanya kolomnya.
    loop_cols = [_select_list(s) for s in db.stmts[:4]]
    assert "jobs.result" in loop_cols[0]
    assert "jobs.payload" not in loop_cols[0]
    assert "jobs.payload" in loop_cols[1]
    assert "jobs.result" not in loop_cols[1]
    assert "jobs.payload" in loop_cols[2]
    assert "jobs.result" in loop_cols[2]
    assert "jobs.error_message" in loop_cols[3]
    assert "jobs.result" in loop_cols[3]
    assert "jobs.payload" not in loop_cols[3]


# --- E273-4: indeks probe jadwal v2 ------------------------------------------


def test_indeks_probe_jadwal_v2_terdaftar():
    from sqlalchemy.schema import CreateIndex

    by_name = {idx.name: idx for idx in Job.__table__.indexes}
    save_ddl = str(CreateIndex(
        by_name["ix_jobs_save_success_olt_created"]).compile(
            dialect=postgresql.dialect()))
    assert "coalesce(finished_at, created_at)" in save_ddl
    backup = by_name["ix_jobs_backup_cover_olt_created"]
    backup_where = str(backup.dialect_options["postgresql"]["where"])
    assert "cancelled" in backup_where
    # Literal predikat adalah konstanta penulis pembatalan
    # operator yang sama dengan yang dinilai query-nya.
    assert OPERATOR_CANCEL_MESSAGE in backup_where


def test_probe_jadwal_query_mengimplikasikan_indeks_v2():
    save_stmt = (
        select(Job.olt_id,
               func.max(func.coalesce(Job.finished_at, Job.created_at)))
        .where(Job.olt_id.in_([1, 2]),
               Job.job_type == "save_olt_config",
               Job.status == "success")
        .group_by(Job.olt_id))
    save_sql = str(save_stmt.compile(
        dialect=postgresql.dialect(),
        compile_kwargs={"literal_binds": True}))
    assert "coalesce(jobs.finished_at, jobs.created_at)" in save_sql
    backup_stmt = select(Job.olt_id).where(
        Job.olt_id.in_([1, 2]),
        Job.job_type == "backup_olt_config",
        or_(Job.status.in_(("success", "pending", "running")),
            (Job.status == "cancelled")
            & (Job.error_message == OPERATOR_CANCEL_MESSAGE)))
    backup_sql = str(backup_stmt.compile(
        dialect=postgresql.dialect(),
        compile_kwargs={"literal_binds": True}))
    assert "cancelled" in backup_sql
    assert OPERATOR_CANCEL_MESSAGE in backup_sql


def test_migrasi_054_satu_head_dan_bentuk():
    import re
    from pathlib import Path

    versions = (Path(__file__).resolve().parent.parent
                / "alembic" / "versions")
    revisions, downs = set(), set()
    for path in versions.glob("*.py"):
        text_src = path.read_text()
        m = re.search(r'^revision[^\n=]*=\s*"([^"]+)"', text_src, re.M)
        if m:
            revisions.add(m.group(1))
        m = re.search(
            r'^down_revision[^\n=]*=\s*"([^"]+)"', text_src, re.M)
        if m:
            downs.add(m.group(1))
    # Head bergerak ke e2130a000056 pada putaran 277; bentuk
    # migrasi 054 di bawah tetap dinilai apa adanya.
    assert revisions - downs == {"e2130a000085"}  # head indeks nama speed profile ASCII putaran 676
    mig = (versions
           / "e2130a000054_job_schedule_probe_indexes_v2.py").read_text()
    assert 'down_revision: Union[str, None] = "e2130a000053"' in mig
    assert "coalesce(finished_at, created_at)" in mig
    assert "Cancelled by operator" in mig
    # Downgrade mengembalikan bentuk 052.
    assert mig.count("ix_jobs_save_success_olt_created") >= 4
    assert mig.count("ix_jobs_backup_cover_olt_created") >= 4


# --- F273: pin tiga bug 2026-12-02 -------------------------------------------


def test_status_perhatian_nilai_enum_sah():
    assert set(onu_repo.ATTENTION_DOWN_STATUSES) <= set(OnuStatus.enums)


def test_rx_power_dbm_angka_bukan_string_decimal():
    # Bug 2026-12-02: rx_power_dbm di respons harus angka
    # JSON, bukan string hasil serialisasi Decimal kolom
    # Numeric. valid_rx_dbm menjaga domainnya; koersi ke
    # float adalah field float skema respons.
    from app.schemas.onu import OnuRow

    assert valid_rx_dbm(Decimal("-20.50")) == Decimal("-20.50")
    row = OnuRow(
        id=1, serial_number="ABC123", name=None, customer_name=None,
        customer_id=None, olt_id=1, olt_name="OLT", slot=1, port=1,
        onu_index=1, onu_type=None, status="online",
        config_state="success", admin_state="enabled",
        rx_power_dbm=Decimal("-20.50"), olt_rx_power_dbm=None,
        download_profile_name=None, upload_profile_name=None,
        vlan_number=None, zone_name=None, splitter_name=None,
        last_seen_at=None, last_down_at=None, last_down_reason=None)
    assert isinstance(row.rx_power_dbm, float)
    assert '"rx_power_dbm":-20.5' in row.model_dump_json()


@pytest.mark.asyncio
async def test_date_bin_interval_timedelta():
    captured = {}

    class _Db:
        async def execute(self, stmt):
            captured["stmt"] = stmt
            return iter([])

    await onu_repo.signal_history_bucketed(
        _Db(), 1, datetime(2026, 12, 9, tzinfo=UTC),
        timedelta(minutes=30),
        until=datetime(2026, 12, 10, tzinfo=UTC))
    sql = str(captured["stmt"].compile(
        dialect=postgresql.dialect(),
        compile_kwargs={"literal_binds": True}))
    assert "date_bin" in sql
    # Interval timedelta terkompilasi sebagai INTERVAL, bukan
    # teks polos yang ditolak Postgres date_bin.
    assert "INTERVAL" in sql.upper()
