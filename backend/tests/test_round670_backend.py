"""Putaran 670 backend: lower() Postgres tidak melipat username.

Putaran 669 menutup sisi Python (ascii_lower): masukan "Kadmin"
(U+212A) tidak lagi terbaca "kadmin". Sisa yang disebut laporan
669 adalah sisi Postgres: lookup login dan username VPN masih
memakai func.lower(kolom), dan indeks unik keduanya lower(
username). lower() Postgres (locale ICU/glibc) juga memetakan
K menjadi k, jadi baris warisan "Kadmin" tetap cocok dengan
login/lookup "kadmin" (identitas lain), dan pembuatan akun atau
tunnel "kadmin" ditolak konflik oleh baris asing itu. Lipatan
yang benar hanya A-Z: translate(kolom, 'ABC...Z', 'abc...z'),
cermin SQL dari ascii_lower, dipakai lookup dan indeks unik.
"""

import importlib.util
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.dialects import postgresql

from app.core.exceptions import NotFoundError, UnauthorizedError
from app.models.user import User
from app.models.vpn import VpnTunnel
from app.services import auth_service, vpn_service

KELVIN = "K"


class _FakeDb:
    """db.scalar menangkap statement lalu menjawab tidak ada baris."""

    def __init__(self):
        self.statements = []

    async def scalar(self, stmt):
        self.statements.append(stmt)
        return None

    async def commit(self):
        pass


def _compiled(stmt) -> str:
    return str(stmt.compile(
        dialect=postgresql.dialect(),
        compile_kwargs={"literal_binds": True}))


def _assert_ascii_fold_sql(stmt):
    sql = _compiled(stmt)
    assert "translate(" in sql
    assert "'ABCDEFGHIJKLMNOPQRSTUVWXYZ'" in sql
    assert "'abcdefghijklmnopqrstuvwxyz'" in sql
    assert "lower(" not in sql
    return sql


def test_helper_sql_ascii_lower():
    from app.core.serial import ascii_lower_sql

    sql = _compiled(
        User.__table__.select().where(
            ascii_lower_sql(User.username) == "kadmin"))
    assert "translate(users.username" in sql
    assert "lower(" not in sql


@pytest.mark.asyncio
async def test_login_lookup_tidak_memakai_lower_postgres(monkeypatch):
    monkeypatch.setattr(auth_service, "_log_login", AsyncMock())
    monkeypatch.setattr(
        auth_service, "verify_password_async", AsyncMock(return_value=False))
    db = _FakeDb()
    with pytest.raises(UnauthorizedError):
        await auth_service.login(db, "KAdmin", "salah", "127.0.0.1")
    sql = _assert_ascii_fold_sql(db.statements[0])
    assert "'kadmin'" in sql


@pytest.mark.asyncio
async def test_cert_path_lookup_tidak_memakai_lower_postgres():
    db = _FakeDb()
    with pytest.raises(NotFoundError):
        await vpn_service.cert_path(db, "KAdmin.crt")
    sql = _assert_ascii_fold_sql(db.statements[0])
    assert "'kadmin'" in sql


@pytest.mark.asyncio
async def test_token_ok_cert_lookup_tidak_memakai_lower_postgres():
    db = _FakeDb()
    assert await vpn_service.token_ok_cert(db, "KAdmin.key", "token") is False
    sql = _assert_ascii_fold_sql(db.statements[0])
    assert "'kadmin'" in sql


def test_indeks_unik_username_melipat_ascii_saja():
    for table, name in ((User.__table__, "uq_users_username_active"),
                        (VpnTunnel.__table__, "uq_vpn_tunnels_username")):
        index = next(i for i in table.indexes if i.name == name)
        expr = str(index.expressions[0])
        assert expr.startswith("translate(username,"), expr
        assert "lower(" not in expr


def test_migrasi_indeks_username_ascii(monkeypatch):
    import sys
    import types

    # Direktori alembic lokal menaungi paket alembic dari folder
    # backend (pola test_round189_ef): stub op sebelum memuat.
    stub = types.ModuleType("alembic")
    stub.op = object()
    monkeypatch.setitem(sys.modules, "alembic", stub)
    path = (Path(__file__).resolve().parents[1] / "alembic" / "versions"
             / "e2130a000079_username_ascii_lower_index_round670.py")
    spec = importlib.util.spec_from_file_location("mig670", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.revision == "e2130a000079"
    assert module.down_revision == "e2130a000078"

    calls = []

    class _Op:
        def drop_index(self, name, table_name=None):
            calls.append(("drop", name, table_name))

        def create_index(self, name, table, columns, **kwargs):
            calls.append(("create", name, table,
                          [str(c) for c in columns], kwargs))

    module.op = _Op()
    module.upgrade()
    creates = [c for c in calls if c[0] == "create"]
    assert {c[1] for c in creates} == {
        "uq_users_username_active", "uq_vpn_tunnels_username"}
    for create in creates:
        assert create[3][0].startswith("translate(username,"), create
        assert "lower(" not in create[3][0]
    users_create = next(c for c in creates
                        if c[1] == "uq_users_username_active")
    assert "deleted_at IS NULL" in str(
        users_create[4].get("postgresql_where"))

    calls.clear()
    module.downgrade()
    creates = [c for c in calls if c[0] == "create"]
    assert {c[1] for c in creates} == {
        "uq_users_username_active", "uq_vpn_tunnels_username"}
    for create in creates:
        assert create[3][0] == "lower(username)", create
