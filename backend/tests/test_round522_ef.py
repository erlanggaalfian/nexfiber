"""Putaran 522 (rotasi E kinerja jalur panas + F tes).

Halaman OLT Management (GET /api/olts/rows) membayar dua
statement baca plus snapshot REPEATABLE READ (rollback + SET
TRANSACTION) pada tiap muat: statement halaman
list_rows_with_total lalu access_map terpisah untuk
access_user_ids baris yang terlihat Superadmin/pemilik.
Dashboard sudah membawa daftar itu di ekor barisnya sejak
putaran 483 lewat subquery array_agg berkorelasi yang sama;
jalur halaman tertinggal, padahal satu statement halaman yang
membawa daftar aksesnya adalah snapshotnya sendiri sehingga
snapshot terpisah tidak lagi dibutuhkan.
"""

from ipaddress import IPv4Address
from types import SimpleNamespace

import pytest
from sqlalchemy.dialects import postgresql

from app.models.user import User
from app.repositories import olt_repo
from app.services import olt_service


def _olt(owner_id=1):
    return SimpleNamespace(
        id=1, name="OLT-1", host=IPv4Address("10.0.0.1"), vendor="zte",
        model="C320", firmware_version=None, cli_protocol="ssh",
        cli_port=22, cli_username="admin", snmp_port=161,
        snmp_version="2c", pon_port_count=16, max_onu_per_port=128,
        location=None, status="online", last_sync_at=None,
        health_cli_at=None, health_snmp_at=None, last_error=None,
        is_active=True, owner_id=owner_id, cpu_pct=10.0, ram_pct=20.0,
        temperature_c=40.0,
    )


class _Db:
    """Fake sesi: menangkap statement, menjawab baris selebar
    bentuk yang diminta statement itu (dengan atau tanpa kolom
    daftar akses di ekor sebelum total)."""

    def __init__(self, olt, *, empty=False):
        self._olt = olt
        self._empty = empty
        self.statements = []

    async def execute(self, stmt):
        self.statements.append(stmt)
        sql = str(stmt.compile(dialect=postgresql.dialect()))
        if self._empty:
            row = (None, None, 0, 0, 0, None, 3) \
                if "array_agg" in sql else (None, None, 0, 0, 0, 3)
        elif "array_agg" in sql:
            row = (self._olt, "Pemilik", 100, 90, 1, [7, 9], 1)
        else:
            row = (self._olt, "Pemilik", 100, 90, 1, 1)
        return [row]


@pytest.mark.asyncio
async def test_olt_rows_page_carries_access_ids_in_one_statement():
    db = _Db(_olt())
    rows, total = await olt_repo.list_rows_with_total(
        db, None, None, limit=50, offset=0)

    assert len(db.statements) == 1
    sql = str(db.statements[0].compile(dialect=postgresql.dialect()))
    # Daftar akses ikut statement halaman, saringan penerima
    # yang sama dengan access_map/dashboard putaran 483.
    assert "array_agg" in sql
    assert "olt_access" in sql
    assert "is_active" in sql
    assert "deleted_at IS NULL" in sql
    # Bentuk baris sama dengan jalur Dashboard: hitungan di
    # indeks 2..4, daftar akses di ekor, total tetap jujur.
    assert total == 1
    assert rows[0][2:5] == (100, 90, 1)
    assert rows[0][5] == [7, 9]


@pytest.mark.asyncio
async def test_olt_rows_page_empty_page_keeps_total():
    db = _Db(_olt(), empty=True)
    rows, total = await olt_repo.list_rows_with_total(
        db, None, None, limit=50, offset=10)

    assert rows == []
    assert total == 3


@pytest.mark.asyncio
async def test_list_rows_page_never_pays_access_map(monkeypatch):
    async def fake_rows(db, scope, search, limit=None, offset=0):
        return [(_olt(owner_id=1), "Pemilik", 100, 90, 1, [7, 9])], 1

    async def forbidden_access_map(db, olt_ids):
        raise AssertionError("access_map tidak boleh dipanggil")

    monkeypatch.setattr(olt_repo, "list_rows_with_total", fake_rows)
    monkeypatch.setattr(olt_service.olt_repo, "access_map",
                        forbidden_access_map)
    root = User(id=99, username="root", full_name="Root",
                role="superadmin")
    rows, total = await olt_service.list_rows_page(object(), root)

    assert total == 1
    assert rows[0].access_user_ids == [7, 9]
    assert (rows[0].onu_count, rows[0].onu_online,
            rows[0].onu_los) == (100, 90, 1)
