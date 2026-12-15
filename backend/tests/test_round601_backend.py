"""Putaran 601 (kinerja jalur panas Dashboard + halaman OLT).

access_user_ids hanya ditampilkan ke Superadmin dan pemilik OLT
(_rows_out membuangnya untuk pemanggil lain), tetapi subquery
array_agg berkorelasi _access_ids_expr dinilai untuk SETIAP baris
OLT pada tiap polling dashboard dan muat halaman OLT Management,
termasuk untuk role User yang tidak pernah melihat satu pun
daftar itu dan untuk baris bukan milik Admin pemanggil.

Perbaikan: service meneruskan visibilitas pemanggil ke repo.
Role User: ekspresi akses tidak ikut statement sama sekali
(nilai ekor baris tetap daftar kosong, sama seperti hasil
buangan _rows_out sebelumnya). Admin: subquery hanya dinilai
pada baris miliknya (CASE malas Postgres). Superadmin dan
pemanggil repo lama tanpa argumen: perilaku lama utuh.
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
    """Fake sesi: menangkap statement, menjawab satu baris selebar
    kolom terpilihnya."""

    def __init__(self, olt):
        self._olt = olt
        self.statements = []

    async def execute(self, stmt):
        self.statements.append(stmt)
        # Tanpa subquery akses di statement, kolom ekornya NULL
        # seperti literal kosong jalur include_access=False.
        access = [7, 9] if "olt_access" in _sql(stmt) else None
        if "GROUP BY" not in _sql(stmt):
            # Jalur dashboard: (olt, nama pemilik, daftar akses).
            return [(self._olt, "Pemilik", access)]
        # Jalur halaman: hitungan ONU + daftar akses + total.
        return [(self._olt, "Pemilik", 100, 90, 1, access, 1)]


def _sql(stmt):
    return str(stmt.compile(dialect=postgresql.dialect()))


@pytest.mark.asyncio
async def test_dashboard_rows_without_access_visibility_skip_subquery():
    db = _Db(_olt())
    rows = await olt_repo.list_rows(
        db, None, onu_counts={1: (100, 90, 1)}, include_access=False)

    sql = _sql(db.statements[0])
    assert "olt_access" not in sql
    assert "array_agg" not in sql
    # Bentuk baris tidak berubah: ekor akses tetap ada, kosong.
    assert rows[0][2:5] == (100, 90, 1)
    assert rows[0][5] == []


@pytest.mark.asyncio
async def test_dashboard_rows_admin_access_only_on_owned_rows():
    db = _Db(_olt())
    rows = await olt_repo.list_rows(
        db, None, onu_counts={1: (100, 90, 1)}, access_viewer_id=42)

    sql = _sql(db.statements[0])
    assert "array_agg" in sql
    # Subquery hanya di cabang CASE baris milik pemanggil.
    assert "CASE WHEN" in sql
    assert "owner_id" in sql
    assert rows[0][5] == [7, 9]


@pytest.mark.asyncio
async def test_olt_page_without_access_visibility_skips_subquery():
    db = _Db(_olt())
    rows, total = await olt_repo.list_rows_with_total(
        db, None, None, limit=50, offset=0, include_access=False)

    sql = _sql(db.statements[0])
    assert "olt_access" not in sql
    assert "array_agg" not in sql
    assert total == 1
    assert rows[0][5] == []


@pytest.mark.asyncio
async def test_service_passes_access_visibility_by_role(monkeypatch):
    seen = []

    async def fake_repo_list_rows(db, scope, search=None, **kwargs):
        seen.append(kwargs)
        return []

    monkeypatch.setattr(olt_service.olt_repo, "list_rows",
                        fake_repo_list_rows)
    plain = User(id=3, username="plain", full_name="Plain", role="user")
    admin = User(id=2, username="admin", full_name="Admin", role="admin")
    root = User(id=1, username="root", full_name="Root",
                role="superadmin")
    for user in (plain, admin, root):
        await olt_service.list_rows(object(), user, onu_counts={})

    assert seen[0].get("include_access") is False
    assert seen[1].get("access_viewer_id") == 2
    assert seen[1].get("include_access", True) is True
    assert seen[2].get("access_viewer_id") is None
    assert seen[2].get("include_access", True) is True


@pytest.mark.asyncio
async def test_service_page_passes_access_visibility_by_role(monkeypatch):
    seen = []

    async def fake_repo_page(db, scope, search, **kwargs):
        seen.append(kwargs)
        return [], 0

    monkeypatch.setattr(olt_service.olt_repo, "list_rows_with_total",
                        fake_repo_page)
    plain = User(id=3, username="plain", full_name="Plain", role="user")
    admin = User(id=2, username="admin", full_name="Admin", role="admin")
    await olt_service.list_rows_page(object(), plain)
    await olt_service.list_rows_page(object(), admin)

    assert seen[0].get("include_access") is False
    assert seen[1].get("access_viewer_id") == 2
