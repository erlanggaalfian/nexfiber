"""Putaran 279 E/F — load_only ONU ter-scope TR-069 dan klaim job
dua langkah berindeks parsial.

E279-1: get_scoped_onu (satu-satunya pintu baca _scoped_onu
TR-069: panel detail + enqueue aksi) memuat seluruh entitas Onu
per permintaan, termasuk bytes kredensial terenkripsi
(auth_password_enc, pppoe_password_enc), JSONB port_configs dan
service_port_indices, serta teks panjang description/address yang
tidak pernah dibaca kedua jalur itu. Kolom yang benar-benar
dibaca sudah diaudit per aksi: panel (serial, config_method,
genieacs_device_id, tr069_profile_id, ip_address,
pppoe_username) dan enqueue (olt_id, config_method, wan_vlan,
wan_mode, wan_ip_address, service_vlan_ids, vlan_id).
load_only atas gabungan itu membuang detoast kolom berat tanpa
mengubah semantik 404/scope.

E279-2: urutan klaim lama ORDER BY CASE tier aging, CASE FIFO,
priority, id tidak bisa dilayani indeks mana pun: planner
mengambil himpunan pending runnable lalu mengurutkannya utuh
pada tiap klaim (EXPLAIN produksi 2026-12-10: Sort di atas
Index Scan status). Saat pending segelintir biayanya kecil,
tetapi ledakan bulk (authorize/reboot ribuan ONU) membuat tiap
klaim mengurutkan ribuan baris berulang. Klaim kini dua
langkah dengan semantik persis sama (tier aged FIFO
created_at/priority/id lebih dulu, lalu tier muda
priority/id): tiap langkah adalah pemindaian berurutan indeks
parsial pending yang berhenti pada baris cocok pertama, tanpa
sortir himpunan.

F279: suite penuh hijau termasuk
tests/test_optical_clear_on_refresh.py (9 lulus) — 7 kegagalan
lama dan galat koleksi yang disebut instruksi job sudah tidak
ada sejak putaran 258; putaran ini memverifikasi ulang dan
menambah pin supaya tidak kembali diam-diam.
"""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy.dialects import postgresql

from app.repositories import job_repo, onu_repo


def _sql(stmt) -> str:
    return str(stmt.compile(dialect=postgresql.dialect()))


# ------------------------------------------------------------------- E279-1

class _ScopedDb:
    def __init__(self, found=None):
        self.stmts = []
        self.found = found

    async def execute(self, stmt, *_a, **_kw):
        self.stmts.append(stmt)
        found = self.found
        return SimpleNamespace(
            scalars=lambda: SimpleNamespace(first=lambda: found))


@pytest.mark.asyncio
async def test_e279_1_scoped_onu_load_only_kolom_teraudit():
    db = _ScopedDb(found=None)
    assert await onu_repo.get_scoped_onu(db, 7, None) is None
    sql = _sql(db.stmts[-1])
    select_part = sql.split("FROM", 1)[0]
    # Kolom yang dibaca panel + enqueue aksi TR-069 wajib ada.
    for col in ("onus.id", "onus.olt_id", "onus.serial_number",
                "onus.config_method", "onus.genieacs_device_id",
                "onus.tr069_profile_id", "onus.ip_address",
                "onus.pppoe_username", "onus.wan_vlan",
                # Putaran 282: pertahankan-kredensial wan_mode
                # membaca password tersimpan di enqueue.
                "onus.pppoe_password_enc",
                "onus.wan_mode", "onus.wan_ip_address",
                "onus.service_vlan_ids", "onus.vlan_id"):
        assert col in select_part, col
    # Kolom berat yang tidak dibaca jalur ini tidak boleh ikut.
    for col in ("onus.auth_password_enc",
                "onus.port_configs", "onus.service_port_indices",
                "onus.description", "onus.device_description",
                "onus.address", "onus.customer_name",
                "onus.rx_power_dbm"):
        assert col not in select_part, col
    # Semantik scope/soft-delete tidak berubah.
    assert "onus.deleted_at IS NULL" in sql
    assert "onus.id =" in sql


@pytest.mark.asyncio
async def test_e279_1_scoped_onu_meneruskan_baris_dan_scope():
    sentinel = SimpleNamespace(id=7, olt_id=3)
    db = _ScopedDb(found=sentinel)
    assert await onu_repo.get_scoped_onu(db, 7, [3]) is sentinel
    sql = _sql(db.stmts[-1])
    assert "onus.olt_id IN" in sql


# ------------------------------------------------------------------- E279-2

class _ClaimDb:
    """FakeDb klaim: hasil SELECT klaim diantrekan per panggilan.

    Sapuan awal claim_next (UPDATE ... RETURNING) menerima hasil
    kosong; SELECT klaim (FOR UPDATE) mengambil antrean
    claim_results berurutan.
    """

    def __init__(self, claim_results=()):
        self.stmts = []
        self.claim_results = list(claim_results)

    async def execute(self, stmt, *_a, **_kw):
        self.stmts.append(stmt)
        sql = _sql(stmt)
        if "FOR UPDATE" in sql:
            job = self.claim_results.pop(0) if self.claim_results else None
            return SimpleNamespace(
                scalar_one_or_none=lambda: job, rowcount=0)
        return SimpleNamespace(
            scalars=lambda: [], scalar_one_or_none=lambda: None,
            rowcount=0)

    async def flush(self):
        return None

    def claim_sqls(self):
        return [_sql(s) for s in self.stmts if "FOR UPDATE" in _sql(s)]


def _fake_job(job_id=11):
    return SimpleNamespace(
        id=job_id, status="pending", attempts=0, locked_at=None,
        locked_by=None, started_at=None, first_claimed_at=None,
        handler_started_at=None, error_message="lama",
        error_code="JobTimeoutError")


@pytest.mark.asyncio
async def test_e279_2_klaim_dua_langkah_aged_lalu_muda():
    db = _ClaimDb(claim_results=[None, None])
    assert await job_repo.claim_next(db, "worker-279") is None
    sqls = db.claim_sqls()
    assert len(sqls) == 2
    aged_sql, young_sql = sqls
    for sql in sqls:
        assert "FOR UPDATE OF jobs SKIP LOCKED" in sql
        assert "LEFT OUTER JOIN olts" in sql
        # Urutan CASE lama tidak bisa dilayani indeks.
        assert "CASE WHEN" not in sql.split("ORDER BY", 1)[1]
    aged_order = aged_sql.split("ORDER BY", 1)[1]
    assert aged_order.index("jobs.created_at") \
        < aged_order.index("jobs.priority") \
        < aged_order.index("jobs.id")
    assert "jobs.created_at <=" in aged_sql
    young_order = young_sql.split("ORDER BY", 1)[1]
    assert young_order.index("jobs.priority") \
        < young_order.index("jobs.id")
    assert "jobs.created_at >" in young_sql


@pytest.mark.asyncio
async def test_e279_2_aged_menang_tanpa_query_muda():
    job = _fake_job()
    db = _ClaimDb(claim_results=[job])
    claimed = await job_repo.claim_next(db, "worker-279")
    assert claimed is job
    assert job.status == "running"
    assert job.attempts == 1
    assert job.error_code is None
    # Tier aged menemukan baris: langkah muda tidak dijalankan.
    assert len(db.claim_sqls()) == 1


@pytest.mark.asyncio
async def test_e279_2_muda_diklaim_bila_aged_kosong():
    job = _fake_job(job_id=12)
    db = _ClaimDb(claim_results=[None, job])
    claimed = await job_repo.claim_next(db, "worker-279")
    assert claimed is job
    assert job.status == "running"
    assert len(db.claim_sqls()) == 2


def test_e279_2_indeks_parsial_klaim_dan_migrasi_057():
    import re
    from pathlib import Path

    from app.models.job import Job

    indexes = {ix.name: ix for ix in Job.__table__.indexes}
    for name in ("ix_jobs_claim_aged", "ix_jobs_claim_young"):
        assert name in indexes, name
        where = str(indexes[name].dialect_options["postgresql"]["where"])
        assert "pending" in where
    aged_cols = [c.name for c in indexes["ix_jobs_claim_aged"].columns]
    assert aged_cols[:3] == ["created_at", "priority", "id"]
    young_cols = [c.name for c in indexes["ix_jobs_claim_young"].columns]
    assert young_cols[:2] == ["priority", "id"]

    versions = (Path(__file__).resolve().parent.parent
                / "alembic" / "versions")
    revisions, downs = set(), set()
    for path in versions.glob("*.py"):
        text_src = path.read_text()
        m = re.search(r'^revision[^\n=]*=\s*"([^"]+)"', text_src, re.M)
        if m:
            revisions.add(m.group(1))
        m = re.search(r'^down_revision[^\n=]*=\s*"([^"]+)"', text_src, re.M)
        if m:
            downs.add(m.group(1))
    assert revisions - downs == {"e2130a000085"}  # head indeks nama speed profile ASCII putaran 676
    mig = (versions
           / "e2130a000057_round279_claim_indexes.py").read_text()
    assert 'down_revision: Union[str, None] = "e2130a000056"' in mig
    assert "ix_jobs_claim_aged" in mig
    assert "ix_jobs_claim_young" in mig


# ------------------------------------------------------------------- F279

def test_f279_optical_clear_on_refresh_terkoleksi_dan_lulus():
    """Pin F: berkas yang dulu galat koleksi tetap terkoleksi.

    Koleksi dijalankan di proses terpisah supaya pin ini tidak
    mengeksekusi tesnya dua kali di suite utama; yang dijaga
    adalah tidak ada galat impor/koleksi yang kembali.
    """
    import subprocess
    import sys
    from pathlib import Path

    backend = Path(__file__).resolve().parent.parent
    proc = subprocess.run(
        [sys.executable, "-m", "pytest",
         "tests/test_optical_clear_on_refresh.py",
         "--collect-only", "-q"],
        cwd=backend, capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "9 tests collected" in proc.stdout


# --- Pin tiga bug 2026-12-02 --------------------------------------------------


def test_pin_status_perhatian_enum_sah():
    from typing import get_args

    from app.models.onu import OnuStatus as DbOnuStatus
    from app.schemas.onu import OnuStatus

    assert set(get_args(OnuStatus)) == set(DbOnuStatus.enums)
    assert set(onu_repo.ATTENTION_DOWN_STATUSES) <= set(DbOnuStatus.enums)


def test_pin_rx_power_angka_bukan_string():
    from app.schemas.onu import OnuRow

    field = OnuRow.model_fields["rx_power_dbm"]
    assert "float" in str(field.annotation)


def test_pin_date_bin_timedelta():
    from app.models.onu import OnuSignalHistory
    from app.services import graph_data_service as gds

    assert isinstance(gds.ROLLUP_BUCKET, timedelta)
    assert isinstance(gds.COARSE_BUCKET, timedelta)
    # Interval date_bin yang terkompilasi adalah timedelta,
    # bukan string (bug 2026-12-02: string interval ditolak
    # Postgres sebagai tipe tak dikenal pada date_bin).
    from sqlalchemy import func, select

    stmt = select(func.date_bin(
        gds.ROLLUP_BUCKET, OnuSignalHistory.sampled_at, gds.EPOCH))
    compiled = stmt.compile(dialect=postgresql.dialect())
    assert gds.ROLLUP_BUCKET in compiled.params.values()
