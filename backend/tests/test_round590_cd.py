"""Putaran 590 C/D: recheck wewenang pembuat job worker lima kolom.

Sebelum handler jalan, run_job memeriksa ulang wewenang pembuat job
(job.created_by): cakupan OLT lewat scope_olt_ids (membaca id, role,
admin_id), deleted_at, is_active, dan role untuk job khusus manager.
Bentuk lama db.get(User, job.created_by) memuat entitas User utuh di
tiap job ber-created_by: password_hash ikut terbaca padahal tidak
pernah dibaca, bersama username/email/full_name. Ini sisa pola
putaran 581-589 di jalur worker. Perbaikan: helper _load_job_creator
membaca lima kolom itu saja dan mengembalikan namespace polos yang
cukup untuk scope_olt_ids dan penilaian sesudahnya; baris hilang
tetap None sehingga penilaian in_scope lama tidak berubah. Bacaan
kolom juga selalu membaca baris ter-commit terbaru, bukan salinan
identity map sesi.

Kandidat pasangan putaran ini, db.get(Olt, olt_id,
populate_existing=True) recheck keadaan OLT di run_job, SENGAJA tidak
dipersempit: instance olt yang sama diteruskan ke
_execute_with_heartbeat -> _execute -> build_driver(olt) dan handler,
yang mendekripsi kredensial CLI/SNMP dan membaca settings dari
instance itu. Refresh populate_existing adalah jaminan handler
melihat baris ter-commit terbaru (rotasi kredensial, perubahan
settings); bacaan kolom terpisah akan membiarkan instance handler
basi, dan load_only pada entitas yang sama meracuni identity map
(kelas putaran 296). Tes terakhir mengunci keputusan itu.
"""

import inspect
from types import SimpleNamespace

import pytest

from app.core.rbac import scope_olt_ids
from app.models.user import User
from app.worker import main as worker_main

# must_change_password ikut terbaca sejak putaran 606 (recheck
# wewenang pembuat job); kolom rahasia lain tetap dilarang.
_SECRET_COLS = ("password_hash", "username", "email", "full_name",
                "last_login_at")


class _FakeDb:
    """Fake dua bentuk: get entitas (lama) dan execute baris (baru)."""

    def __init__(self, row=(5, "admin", None, None, True, False)):
        self.row = row
        self.get_calls = []
        self.statements = []

    async def get(self, model, pk, **_kw):
        self.get_calls.append((model, pk))
        if self.row is None:
            return None
        return SimpleNamespace(
            id=self.row[0], role=self.row[1], admin_id=self.row[2],
            deleted_at=self.row[3], is_active=self.row[4])

    async def execute(self, stmt, *_a, **_kw):
        self.statements.append(stmt)
        row = self.row
        return SimpleNamespace(first=lambda: row)


def _assert_column_only(db):
    assert [m for m, _pk in db.get_calls if m is User] == [], \
        "recheck pembuat tidak boleh db.get entitas User penuh"
    assert len(db.statements) == 1
    sql = str(db.statements[0].compile(
        compile_kwargs={"literal_binds": True})).lower()
    for col in ("users.id", "users.role", "users.admin_id",
                "users.deleted_at", "users.is_active",
                "users.must_change_password"):
        assert col in sql, f"kolom {col} hilang dari bacaan: {sql}"
    for col in _SECRET_COLS:
        assert col not in sql, f"kolom {col} ikut terbaca: {sql}"


@pytest.mark.asyncio
async def test_pembuat_dimuat_lima_kolom_tanpa_hash():
    db = _FakeDb()
    creator = await worker_main._load_job_creator(db, 5)
    _assert_column_only(db)
    assert creator.id == 5
    assert creator.role == "admin"
    assert creator.admin_id is None
    assert creator.deleted_at is None
    assert creator.is_active is True


@pytest.mark.asyncio
async def test_pembuat_hilang_tetap_none():
    db = _FakeDb(row=None)
    creator = await worker_main._load_job_creator(db, 5)
    _assert_column_only(db)
    assert creator is None


@pytest.mark.asyncio
async def test_namespace_cukup_untuk_scope_olt_ids():
    # Superadmin: scope None (tanpa batasan), sama seperti entitas.
    db = _FakeDb(row=(1, "superadmin", None, None, True, False))
    creator = await worker_main._load_job_creator(db, 1)
    assert scope_olt_ids(creator) is None
    # Admin: owner dirinya sendiri masuk subquery cakupan.
    db = _FakeDb(row=(5, "admin", None, None, True, False))
    creator = await worker_main._load_job_creator(db, 5)
    sql = str(scope_olt_ids(creator).compile(
        compile_kwargs={"literal_binds": True}))
    assert "owner_id = 5" in sql
    # User: owner Admin induknya (admin_id), bukan dirinya.
    db = _FakeDb(row=(9, "user", 5, None, True, False))
    creator = await worker_main._load_job_creator(db, 9)
    sql = str(scope_olt_ids(creator).compile(
        compile_kwargs={"literal_binds": True}))
    assert "owner_id = 5" in sql
    # User yatim tanpa admin_id: scope kosong, bukan tanpa batasan.
    db = _FakeDb(row=(9, "user", None, None, True, False))
    creator = await worker_main._load_job_creator(db, 9)
    sql = str(scope_olt_ids(creator).compile(
        compile_kwargs={"literal_binds": True})).lower()
    assert "false" in sql


def test_run_job_memakai_helper_bukan_db_get_user():
    source = inspect.getsource(worker_main.run_job)
    assert "_load_job_creator(db, job.created_by)" in source
    assert "db.get(User, job.created_by)" not in source


def test_recheck_olt_tetap_refresh_penuh_untuk_handler():
    # Instance olt recheck diteruskan ke build_driver/handler yang
    # butuh kredensial terenkripsi dan settings terbaru; mempersempit
    # bacaan ini mengubah perilaku (lihat docstring modul).
    source = inspect.getsource(worker_main.run_job)
    assert "db.get(Olt, olt_id, populate_existing=True)" in source
