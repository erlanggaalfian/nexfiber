"""Putaran 586 C/D: cap zombie worker tanpa entitas Olt penuh.

Lima titik cap zombie di worker (_requeue_on_shutdown dua cabang,
_fail_fallback, _fail, _apply_failure_outcome) hanya membaca host,
cli_port, dan snmp_port untuk device_key, tetapi bentuk lama
db.get(Olt, populate_existing=True) memuat entitas utuh: bytes
kredensial terenkripsi (cli_password_enc, cli_enable_password_enc,
snmp_community_enc, snmp_community_rw_enc) dan JSONB
cards/settings/capabilities/uplink ikut terbaca di jalur pemulihan
kegagalan, padahal tidak pernah dibaca. Perbaikan: satu helper
_stamp_zombie_for_olt membaca tiga kolom identitas perangkat saja
dan dipakai kelima titik itu (DRY).
"""

from types import SimpleNamespace

import pytest

from app.core.db import device_key
from app.core.exceptions import DriverError, wrap_command_error
from app.models.job import Job
from app.models.olt import Olt
from app.worker import main as worker_main


class _FakeDb:
    """Fake dua bentuk: get entitas (lama) dan execute baris (baru)."""

    def __init__(self, row=("192.0.2.1", 22, 161)):
        self.row = row
        self.get_calls = []
        self.statements = []

    async def rollback(self):
        pass

    async def get(self, model, pk, populate_existing=False):
        self.get_calls.append((model, pk))
        if model is Job:
            return SimpleNamespace(
                status="running", started_at="token-baru",
                olt_id=7, job_type="authorize_onu")
        return SimpleNamespace(
            host="192.0.2.1", cli_port=22, snmp_port=161,
            status="online", last_error=None)

    async def execute(self, stmt):
        self.statements.append(stmt)
        row = self.row
        return SimpleNamespace(first=lambda: row)


def _fake_job(job_type="authorize_onu"):
    return SimpleNamespace(
        id=1, job_type=job_type, attempts=0, max_attempts=3,
        olt_id=7, onu_id=None, created_by=None)


def _poisoned():
    """DriverError teracuni tanpa penanda timeout: cap zombie jalan,
    penanda status unreachable tidak, jadi yang dinilai murni cap."""
    exc = DriverError("sesi teracuni di tengah perintah")
    exc.session_poisoned = True
    return exc


def _patch_stamp(monkeypatch):
    stamped = []

    async def fake_stamp(dkey):
        stamped.append(dkey)

    monkeypatch.setattr(worker_main, "stamp_cli_write_zombie", fake_stamp)
    return stamped


def _assert_no_olt_entity(db):
    assert [c for c in db.get_calls if c[0] is Olt] == [], \
        "cap zombie tidak boleh db.get entitas Olt penuh"
    assert len(db.statements) == 1
    sql = str(db.statements[0].compile(
        compile_kwargs={"literal_binds": True})).lower()
    for column in ("olts.host", "olts.cli_port", "olts.snmp_port"):
        assert column in sql
    for leaked in ("cli_password_enc", "cli_enable_password_enc",
                   "snmp_community_enc", "snmp_community_rw_enc",
                   "cli_username", "cards", "settings", "capabilities",
                   "uplink_ports", "uplink_snapshot"):
        assert leaked not in sql


@pytest.mark.asyncio
async def test_apply_failure_outcome_cap_zombie_tiga_kolom(monkeypatch):
    stamped = _patch_stamp(monkeypatch)
    db = _FakeDb()
    await worker_main._apply_failure_outcome(
        db, _fake_job(), _poisoned())
    assert stamped == [device_key("192.0.2.1", 7, 22, 161)]
    _assert_no_olt_entity(db)


@pytest.mark.asyncio
async def test_fail_klaim_berpindah_cap_zombie_tiga_kolom(monkeypatch):
    stamped = _patch_stamp(monkeypatch)
    db = _FakeDb()
    poisoned = wrap_command_error(TimeoutError())
    await worker_main._fail(db, 1, poisoned, claim_token="token-lama")
    assert stamped == [device_key("192.0.2.1", 7, 22, 161)]
    _assert_no_olt_entity(db)


@pytest.mark.asyncio
async def test_cap_zombie_baris_olt_hilang_tanpa_cap(monkeypatch):
    """Paritas bentuk lama: OLT tidak ditemukan berarti tanpa cap,
    bukan galat baru di jalur pemulihan."""
    stamped = _patch_stamp(monkeypatch)
    db = _FakeDb(row=None)
    await worker_main._apply_failure_outcome(
        db, _fake_job(), _poisoned())
    assert stamped == []
    _assert_no_olt_entity(db)
