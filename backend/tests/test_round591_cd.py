"""Putaran 591 C/D: penanda unreachable OLT tanpa entitas Olt penuh.

Dua cabang _apply_failure_outcome (bukti konektivitas dan
test_connection kedua protokol gagal) hanya menulis status dan
last_error, tetapi bentuk lama db.get(Olt, populate_existing=True)
memuat entitas utuh: bytes kredensial terenkripsi dan JSONB
cards/settings/capabilities/uplink ikut terbaca di jalur gagal
tanpa pernah dibaca. Perbaikan: satu helper _mark_olt_unreachable
mengirim UPDATE dua kolom (+ updated_at onupdate) di transaksi
sesi yang sama, sehingga penanda tetap atomik dengan mark_failed
sesudahnya: commit-nya yang menyimpan penanda, rollback rowcount-0
mark_failed (klaim berpindah) membatalkannya, persis mutasi
instance bentuk lama. synchronize_session bawaan ORM UPDATE
menyinkronkan instance Olt yang mungkin sudah ada di identity map
sesi eksekusi, dan autoflush execute menulis perubahan belum-flush
(job.attempts, penanda replace) di transaksi yang sama seperti
SELECT populate_existing bentuk lama. Baris OLT hilang berarti
UPDATE rowcount 0 tanpa galat, paritas pemeriksaan olt is not None.
"""

import inspect
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.core.exceptions import CommandRejectedError, DriverError
from app.models.olt import Olt
from app.worker import main as worker_main


class _FakeDb:
    """Fake dua bentuk: get entitas (lama) dan execute UPDATE (baru)."""

    def __init__(self, rowcount=1):
        self.rowcount = rowcount
        self.get_calls = []
        self.statements = []

    async def get(self, model, pk, populate_existing=False):
        self.get_calls.append((model, pk))
        return SimpleNamespace(status="online", last_error=None)

    async def execute(self, stmt):
        self.statements.append(stmt)
        return SimpleNamespace(rowcount=self.rowcount,
                               first=lambda: None)


def _job(job_type):
    return SimpleNamespace(
        id=591, job_type=job_type, status="running",
        attempts=1, max_attempts=3, olt_id=31, onu_id=None,
        created_by=None, started_at=datetime.now(UTC))


def _assert_marker_update(db, *, last_error_part):
    assert [c for c in db.get_calls if c[0] is Olt] == [], \
        "penanda unreachable tidak boleh db.get entitas Olt penuh"
    assert len(db.statements) == 1
    compiled = db.statements[0].compile(
        compile_kwargs={"literal_binds": True})
    sql = str(compiled).lower()
    assert sql.startswith("update olts set")
    for column in ("status=", "last_error=", "updated_at=now()",
                   "where olts.id = 31"):
        assert column in sql
    for leaked in ("cli_password_enc", "cli_enable_password_enc",
                   "snmp_community_enc", "snmp_community_rw_enc",
                   "cli_username", "cards", "settings", "capabilities",
                   "uplink_ports", "uplink_snapshot"):
        assert leaked not in sql
    params = db.statements[0].compile().params
    assert params["status"] == "unreachable"
    assert last_error_part in params["last_error"]
    # Redaksi titik tulis putaran 124 tetap berlaku di bentuk baru.
    assert "rahasia591" not in params["last_error"]


@pytest.mark.asyncio
async def test_bukti_konektivitas_update_dua_kolom():
    db = _FakeDb()
    exc = DriverError(
        "No SNMP response received before timeout "
        "password=rahasia591")
    await worker_main._apply_failure_outcome(
        db, _job("sync_olt_status"), exc)
    _assert_marker_update(db, last_error_part="No SNMP response")


@pytest.mark.asyncio
async def test_test_connection_ditolak_update_dua_kolom():
    db = _FakeDb()
    exc = CommandRejectedError(
        "kedua protokol gagal password=rahasia591")
    await worker_main._apply_failure_outcome(
        db, _job("test_connection"), exc)
    _assert_marker_update(db, last_error_part="kedua protokol gagal")


@pytest.mark.asyncio
async def test_baris_olt_hilang_tanpa_galat():
    """Paritas bentuk lama: OLT tidak ditemukan berarti tanpa
    penanda, bukan galat baru di jalur pemulihan."""
    db = _FakeDb(rowcount=0)
    message = await worker_main._apply_failure_outcome(
        db, _job("sync_olt_status"),
        DriverError("No SNMP response received before timeout"))
    assert "No SNMP response" in message
    assert len(db.statements) == 1


@pytest.mark.asyncio
async def test_bukan_bukti_konektivitas_tanpa_update():
    """Penjaga perilaku lama: galat non-konektivitas job pemilik
    status tidak menulis penanda apa pun."""
    db = _FakeDb()
    await worker_main._apply_failure_outcome(
        db, _job("sync_olt_status"),
        DriverError("perintah ditolak perangkat"))
    assert db.statements == []
    assert db.get_calls == []


def test_dua_cabang_memakai_helper_bukan_db_get_olt():
    source = inspect.getsource(worker_main._apply_failure_outcome)
    assert "db.get(Olt, job.olt_id" not in source
    assert source.count("_mark_olt_unreachable(db, job.olt_id, exc)") == 2
