"""Putaran 597 C/D: Job baca-sedikit-kolom tanpa JSONB tak terpakai.

Sisa putaran 596: keluarga Job masih memuat entitas utuh di
beberapa situs yang hanya membaca sedikit kolom, sehingga
payload/result JSONB (payload bisa membawa kata sandi write-only
tr069_set_params/onu_mode) ikut ter-detoast lalu dibuang.
Semantik dipertahankan: pesan galat, urutan, nilai kembalian,
flush/commit.

Yang SENGAJA tetap entitas penuh, dikunci tes penjaga di bawah:
klaim worker FOR UPDATE SKIP LOCKED, bacaan worker
populate_existing (segarkan identitas + mutasi entitas job),
run_job (entitas diteruskan ke handler), auth/login/
change_password/user_and_revocation_state (password_hash dipakai
dan user diteruskan ke semua endpoint), lock_user/lock_users
FOR UPDATE populate_existing jalur tulis, baris tampilan
ActivityLog/User/Job daftar (load_only kolom tampil / JobOut),
enqueue cleanup idempoten (mengembalikan entitas Job pemanggil),
dan housekeeping (load_only JSONB yang memang disapu).
"""

import re
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.core.exceptions import ConflictError
from app.models.job import Job

_JOB_ABSENT = ("jobs.payload", "jobs.result", "jobs.run_after",
               "jobs.locked_at", "jobs.locked_by",
               "jobs.first_claimed_at", "jobs.handler_started_at",
               "jobs.device_may_be_touched", "jobs.zombie_until",
               "jobs.error_message", "jobs.error_code",
               "jobs.created_at", "jobs.updated_at")


def _sql(stmt) -> str:
    return str(stmt.compile(
        compile_kwargs={"literal_binds": True})).lower()


def _assert_cols(sql, present, absent):
    for col in present:
        assert col in sql, f"kolom {col} hilang: {sql}"
    for col in absent:
        assert col not in sql, f"kolom {col} ikut terbaca: {sql}"


class _Result:
    def __init__(self, row=None, rows=()):
        self._row = row
        self._rows = list(rows or ())

    def first(self):
        return self._row

    def all(self):
        return list(self._rows)

    def scalars(self):
        rows = self._rows
        return SimpleNamespace(
            all=lambda: list(rows), __iter__=lambda: iter(rows))

    def __iter__(self):
        return iter(self._rows)


class _Db:
    """Fake antrean: execute/scalar hasil berurutan, get entitas lama."""

    def __init__(self, *, execute=(), scalar_values=(),
                 get_entities=None):
        self.execute_queue = list(execute)
        self.scalar_values = list(scalar_values)
        self.get_entities = get_entities or {}
        self.get_calls = []
        self.statements = []
        self.scalar_statements = []
        self.commits = 0

    async def get(self, model, pk, **_kw):
        self.get_calls.append((model, pk))
        ent = self.get_entities.get(model)
        return ent() if callable(ent) else ent

    async def execute(self, stmt, *_a, **_kw):
        self.statements.append(stmt)
        item = self.execute_queue.pop(0) if self.execute_queue else None
        if isinstance(item, tuple) and len(item) == 2 \
                and isinstance(item[1], list):
            return _Result(row=item[0], rows=item[1])
        rows = item if isinstance(item, list) else []
        return _Result(row=item, rows=rows)

    async def scalar(self, stmt, *_a, **_kw):
        self.scalar_statements.append(stmt)
        return self.scalar_values.pop(0) if self.scalar_values else None

    async def commit(self):
        self.commits += 1


def _row(**kw):
    return SimpleNamespace(**kw)


def _no_get(db, *models):
    assert [m for m, _ in db.get_calls if m in models] == []


# --- job_repo.running_jobs_for_olt ---------------------------------------


@pytest.mark.asyncio
async def test_running_jobs_id_tipe_saja():
    from app.repositories import job_repo

    rows = [_row(id=5, job_type="sync_unconfigured"),
            _row(id=9, job_type="authorize_onu")]
    db = _Db(execute=[rows])
    out = await job_repo.running_jobs_for_olt(db, 3)
    assert [(j.id, j.job_type) for j in out] == [
        (5, "sync_unconfigured"), (9, "authorize_onu")]
    _assert_cols(_sql(db.statements[0]),
                 ("jobs.id", "jobs.job_type"),
                 # status/olt_id hanya predikat WHERE, bukan
                 # kolom hasil.
                 _JOB_ABSENT + ("jobs.onu_id", "jobs.priority",
                                "jobs.attempts"))


# --- olt_onboarding._adoptable -------------------------------------------


@pytest.mark.asyncio
async def test_adoptable_payload_saja():
    from app.services import olt_onboarding as svc

    stage = {"job_type": "sync_olt_metrics"}
    db = _Db(scalar_values=[{"full": True}],
             get_entities={Job: _row(payload={"full": True})})
    assert await svc._adoptable(db, stage, 9) is True
    _no_get(db, Job)
    _assert_cols(_sql(db.scalar_statements[0]), ("jobs.payload",),
                 tuple(c for c in _JOB_ABSENT
                       if c != "jobs.payload"))


@pytest.mark.asyncio
async def test_adoptable_ringan_hilang_dan_tipe_lain_tetap():
    from app.services import olt_onboarding as svc

    stage = {"job_type": "sync_olt_metrics"}
    for payload in ({"full": False}, {}, None, "korup"):
        db = _Db(scalar_values=[payload])
        assert await svc._adoptable(db, stage, 9) is False
    # Tahap selain metrik tidak menyentuh DB sama sekali.
    db = _Db()
    assert await svc._adoptable(
        db, {"job_type": "test_connection"}, 9) is True
    assert db.scalar_statements == [] and db.get_calls == []


# --- olt_onboarding._advance_one -----------------------------------------


def _chain_record():
    return {"state": "running", "stages": [{
        "key": "test_connection", "job_type": "test_connection",
        "job_id": 9, "status": "running", "started_at": None,
        "finished_at": None, "error": None, "count": None}]}


@pytest.mark.asyncio
async def test_advance_one_kolom_tahap_saja():
    from app.services import olt_onboarding as svc

    finished = datetime(2026, 12, 15, tzinfo=UTC)
    row = _row(olt_id=3, job_type="test_connection",
               status="success", error_message=None,
               finished_at=finished, result={})
    db = _Db(execute=[row], get_entities={Job: row})
    record = _chain_record()
    assert await svc._advance_one(db, 3, record) is True
    assert record["stages"][0]["status"] == "success"
    assert record["state"] == "success"
    _no_get(db, Job)
    _assert_cols(
        _sql(db.statements[0]),
        ("jobs.olt_id", "jobs.job_type", "jobs.status",
         "jobs.error_message", "jobs.finished_at", "jobs.result"),
        tuple(c for c in _JOB_ABSENT
              if c not in ("jobs.result", "jobs.error_message")))


@pytest.mark.asyncio
async def test_advance_one_job_hilang_tetap_gagal_jujur():
    from app.services import olt_onboarding as svc

    db = _Db(execute=[None])
    record = _chain_record()
    assert await svc._advance_one(db, 3, record) is True
    assert record["stages"][0]["status"] == "failed"
    assert record["stages"][0]["error"] == "Job not found"
    assert record["state"] == "failed"


# --- tr069_service._chain_stored_wan konflik aktif -----------------------


@pytest.mark.asyncio
async def test_chain_stored_wan_aktif_tipe_payload_saja(monkeypatch):
    from app.services import tr069_service as svc

    fields = {"onu_mode": "routing", "wan_mode": "dhcp",
              "wan_vlan": 200, "pppoe_username": None,
              "wan_ip": None, "subnet_mask": None,
              "gateway": None, "dns": None}
    monkeypatch.setattr(svc, "_stored_wan_fields",
                        lambda onu: dict(fields))
    monkeypatch.setattr(svc, "_stored_wan_proven",
                        lambda f, d: False)
    monkeypatch.setattr(svc, "_validate_wan_mode_fields",
                        lambda f, **_kw: {})

    async def _no_dup(db, onu, f):
        return None

    async def _conflict(db, *a, **kw):
        raise ConflictError("aktif", extra={"active_job_id": 42})

    monkeypatch.setattr(svc, "_reject_duplicate_static_wan_ip",
                        _no_dup)
    monkeypatch.setattr(svc, "enqueue", _conflict)
    active = _row(job_type="tr069_set_params",
                  payload={"section": "wan_mode",
                           "fields": dict(fields)})
    db = _Db(execute=[active], get_entities={Job: active})
    onu = _row(id=7, olt_id=3, config_state="success",
               wan_ip_address=None, wan_vlan=200,
               pppoe_password_enc=None)
    job = _row(created_by=1)
    out = await svc._chain_stored_wan(
        db, job, onu, None, None, False)
    assert out[0] == 42 and out[1] is None
    assert "already queued" in out[2]
    _no_get(db, Job)
    _assert_cols(_sql(db.statements[0]),
                 ("jobs.job_type", "jobs.payload"),
                 tuple(c for c in _JOB_ABSENT
                       if c != "jobs.payload"))


# --- olt_service.enqueue_olt_job metrik aktif ----------------------------


@pytest.mark.asyncio
async def test_enqueue_olt_job_metrik_aktif_payload_status_saja(
        monkeypatch):
    from app.services import olt_service as svc

    async def _olt(db, olt_id, user):
        return _row(id=olt_id)

    async def _conflict(db, *a, **kw):
        raise ConflictError("aktif")

    async def _active_id(db, olt_id, job_type):
        return 42

    monkeypatch.setattr(svc, "get_olt_for_action", _olt)
    monkeypatch.setattr(svc.job_service, "enqueue", _conflict)
    monkeypatch.setattr(svc.job_repo, "active_id_for_olt",
                        _active_id)
    active = _row(payload={"full": True}, status="running")
    db = _Db(execute=[active], get_entities={Job: active})
    user = _row(id=1, role="admin", admin_id=None)
    out = await svc.enqueue_olt_job(db, 3, "sync_olt_metrics", user)
    assert out == 42
    _no_get(db, Job)
    _assert_cols(_sql(db.statements[0]),
                 ("jobs.payload", "jobs.status"),
                 tuple(c for c in _JOB_ABSENT
                       if c != "jobs.payload"))


# --- job_service.get_job / _fetch_jobs -----------------------------------


@pytest.mark.asyncio
async def test_get_job_load_only_kolom_jobout_dan_batal():
    from app.services import job_service as svc

    job = _row(id=9)
    db = _Db(scalar_values=[job])
    assert await svc.get_job(db, 9, None) is job
    _assert_cols(
        _sql(db.scalar_statements[0]),
        ("jobs.payload", "jobs.result", "jobs.error_code",
         "jobs.device_may_be_touched", "jobs.handler_started_at"),
        ("jobs.run_after", "jobs.locked_at", "jobs.locked_by",
         "jobs.first_claimed_at", "jobs.zombie_until",
         "jobs.updated_at"))


@pytest.mark.asyncio
async def test_fetch_jobs_load_only_kolom_jobout_updated(monkeypatch):
    from app.services import job_service as svc

    stamp = datetime(2026, 12, 15, tzinfo=UTC)
    rows = [_row(id=9, updated_at=stamp)]
    db = _Db(execute=[rows])

    class _Session:
        async def __aenter__(self):
            return db

        async def __aexit__(self, *a):
            return False

    monkeypatch.setattr(svc, "SessionLocal", lambda: _Session())
    out = await svc._fetch_jobs([9], None)
    assert [j.id for j in out] == [9]
    _assert_cols(
        _sql(db.statements[0]),
        ("jobs.payload", "jobs.result", "jobs.updated_at"),
        ("jobs.run_after", "jobs.locked_at", "jobs.locked_by",
         "jobs.first_claimed_at", "jobs.handler_started_at",
         "jobs.device_may_be_touched", "jobs.zombie_until"))


# --- penjaga sumber --------------------------------------------------------


def _src(rel):
    return (Path(__file__).resolve().parents[1] / rel).read_text()


def test_sumber_db_get_job_hanya_worker():
    root = Path(__file__).resolve().parents[1] / "app"
    hits = []
    for path in sorted(root.rglob("*.py")):
        code = "\n".join(
            line for line in path.read_text().splitlines()
            if not line.lstrip().startswith("#"))
        for _m in re.finditer(r"await db\.get\(Job\b", code):
            hits.append(path.relative_to(root).as_posix())
    # Sisa db.get(Job) hanya worker: populate_existing segarkan
    # identitas + entitas diteruskan/dimutasi handler dan penanda
    # akhir; run_job satu-satunya tanpa populate_existing.
    assert set(hits) == {"worker/main.py"}, hits
    worker = _src("app/worker/main.py")
    assert worker.count("await db.get(Job, job_id, "
                        "populate_existing=True)") == 7
    assert worker.count("await db.get(Job, job_id)") == 1


def test_sumber_terkunci_tampilan_dan_auth_tetap_entitas_penuh():
    job_repo = _src("app/repositories/job_repo.py")
    # Klaim FOR UPDATE SKIP LOCKED tetap entitas (dimutasi klaim).
    assert "with_for_update(skip_locked=True, of=Job)" in job_repo
    auth = _src("app/services/auth_service.py")
    assert "select(User)" in auth
    assert "select(User, exp_expr" in auth
    user_repo = _src("app/repositories/user_repo.py")
    assert user_repo.count("populate_existing=True") >= 2
    # Baris tampilan log/user tetap load_only kolom tampil.
    onu_repo = _src("app/repositories/onu_repo.py")
    assert "load_only(\n                ActivityLog.created_at" \
        in onu_repo
    assert "User.password_hash" not in user_repo.split(
        "def _rows")[1].split("def _search_filter")[0]
    job_svc = _src("app/services/job_service.py")
    # Daftar penuh + cleanup idempoten tetap entitas Job.
    assert "select(Job, total_cte.c.n, *gates)" in job_svc
    assert "existing_cleanup = await db.scalar(" in job_svc
