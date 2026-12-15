"""Putaran 589 C/D: recheck pasangan (onu_id, olt_id) worker satu kolom.

Sebelum handler jalan, run_job memeriksa ulang pasangan
(job.onu_id, job.olt_id) supaya perintah CLI tidak terkirim ke OLT
fisik yang salah. Pemeriksaan itu hanya membaca onu.olt_id, tetapi
bentuk lama db.get(Onu, job_onu_id) memuat entitas Onu utuh: bytes
kredensial terenkripsi (auth_password_enc, pppoe_password_enc) dan
JSONB service_vlan_ids/service_port_indices/port_configs ikut
terbaca di tiap job ber-onu_id padahal tidak pernah dibaca. Ini sisa
pola putaran 581-588 di jalur worker. Perbaikan: helper
_check_job_onu_olt membaca satu kolom olt_id saja; baris hilang
(first() None) tetap NotFoundError dan olt_id beda tetap
ValidationAppError permanen dengan pesan yang sama persis.
deleted_at sengaja tidak dinilai di sini seperti bentuk lama:
delete_onu atas baris ter-soft-delete adalah sukses idempoten.
"""

import inspect
from types import SimpleNamespace

import pytest

from app.core.exceptions import NotFoundError, ValidationAppError
from app.models.onu import Onu
from app.worker import main as worker_main

_SECRET_COLS = ("auth_password_enc", "pppoe_password_enc",
                "pppoe_username", "service_vlan_ids",
                "service_port_indices", "port_configs",
                "serial_number", "customer_name", "address", "phone")


class _FakeDb:
    """Fake dua bentuk: get entitas (lama) dan execute baris (baru)."""

    def __init__(self, row=(7,)):
        self.row = row
        self.get_calls = []
        self.statements = []

    async def get(self, model, pk, **_kw):
        self.get_calls.append((model, pk))
        if self.row is None:
            return None
        return SimpleNamespace(olt_id=self.row[0])

    async def execute(self, stmt, *_a, **_kw):
        self.statements.append(stmt)
        row = self.row
        return SimpleNamespace(first=lambda: row)


def _assert_column_only(db):
    assert [m for m, _pk in db.get_calls if m is Onu] == [], \
        "recheck pasangan tidak boleh db.get entitas Onu penuh"
    assert len(db.statements) == 1
    sql = str(db.statements[0].compile(
        compile_kwargs={"literal_binds": True})).lower()
    assert "onus.olt_id" in sql
    for col in _SECRET_COLS:
        assert col not in sql, f"kolom {col} ikut terbaca: {sql}"


@pytest.mark.asyncio
async def test_recheck_pasangan_cocok_satu_kolom():
    db = _FakeDb(row=(7,))
    await worker_main._check_job_onu_olt(db, 9, 7)
    _assert_column_only(db)


@pytest.mark.asyncio
async def test_recheck_onu_hilang_not_found_sama():
    db = _FakeDb(row=None)
    with pytest.raises(NotFoundError, match="ONU 9 not found"):
        await worker_main._check_job_onu_olt(db, 9, 7)
    _assert_column_only(db)


@pytest.mark.asyncio
async def test_recheck_olt_beda_validation_sama():
    db = _FakeDb(row=(8,))
    with pytest.raises(
            ValidationAppError,
            match="ONU 9 belongs to OLT 8, not OLT 7"):
        await worker_main._check_job_onu_olt(db, 9, 7)
    _assert_column_only(db)


def test_run_job_memakai_helper_bukan_db_get_onu():
    source = inspect.getsource(worker_main.run_job)
    assert "_check_job_onu_olt(db, job_onu_id, olt.id)" in source
    assert "db.get(Onu, job_onu_id)" not in source
