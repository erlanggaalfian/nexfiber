"""Putaran 525 (rotasi E kinerja jalur panas + F tes).

Detail OLT (GET /api/olts/{id}/detail) untuk Superadmin/pemilik
membayar tiga statement baca per muat: OLT+nama pemilik
(get_active_with_owner), baris PON+hitungan status, lalu
access_user_ids terpisah hanya untuk daftar penerima akses
bersama. Dashboard (putaran 483) dan halaman OLT Management
(putaran 522) sudah membawa daftar itu di ekor barisnya lewat
subquery array_agg berkorelasi yang sama; Detail OLT tertinggal,
padahal statement pertamanya membaca baris OLT yang sama persis.
Daftar itu kini ikut statement pertama; visibilitasnya tetap
dinilai service (Superadmin/pemilik saja), penerima akses
bersama dan role User tetap menerima daftar kosong.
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
        temperature_c=40.0, uptime_seconds=3600, software_version=None,
        sys_name=None, sys_location=None, cards=[], uplink_ports=[],
    )


class _Db:
    """Fake sesi: menjawab baris selebar bentuk yang diminta
    statement itu (dengan atau tanpa kolom daftar akses)."""

    def __init__(self, olt, *, access_ids=(7, 9), missing=False):
        self._olt = olt
        self._access_ids = access_ids
        self._missing = missing
        self.statements = []

    async def execute(self, stmt):
        self.statements.append(stmt)
        sql = str(stmt.compile(dialect=postgresql.dialect()))
        if self._missing:
            return SimpleNamespace(first=lambda: None)
        if "array_agg" in sql:
            row = (self._olt, "Pemilik", list(self._access_ids) or None)
        else:
            row = (self._olt, "Pemilik")
        return SimpleNamespace(first=lambda: row)


@pytest.mark.asyncio
async def test_detail_row_carries_access_ids_in_one_statement():
    db = _Db(_olt())
    found = await olt_repo.get_active_with_owner(db, 1, None)

    assert len(db.statements) == 1
    sql = str(db.statements[0].compile(dialect=postgresql.dialect()))
    # Daftar akses ikut statement baris OLT, saringan penerima
    # yang sama dengan access_user_ids/access_map putaran 483/522.
    assert "array_agg" in sql
    assert "olt_access" in sql
    assert "is_active" in sql
    assert "deleted_at IS NULL" in sql
    assert found is not None
    assert found[0].id == 1
    assert found[1] == "Pemilik"
    assert found[2] == [7, 9]


@pytest.mark.asyncio
async def test_detail_row_without_recipients_is_empty_list():
    db = _Db(_olt(), access_ids=())
    found = await olt_repo.get_active_with_owner(db, 1, None)
    # array_agg atas himpunan kosong = NULL, dibaca daftar kosong
    # seperti jalur Dashboard/OLT Management.
    assert found is not None and found[2] == []


@pytest.mark.asyncio
async def test_detail_row_missing_stays_none():
    db = _Db(_olt(), missing=True)
    assert await olt_repo.get_active_with_owner(db, 1, None) is None


@pytest.mark.asyncio
async def test_get_detail_never_pays_access_query(monkeypatch):
    async def fake_found(db, olt_id, scope):
        return _olt(owner_id=1), "Pemilik", [7, 9]

    async def fake_pon(db, olt_id):
        return [], {"online": 90, "los": 1}

    async def forbidden_access(db, olt_id):
        raise AssertionError("access_user_ids tidak boleh dipanggil")

    monkeypatch.setattr(olt_service.olt_repo, "get_active_with_owner",
                        fake_found)
    monkeypatch.setattr(olt_service.olt_repo, "pon_ports_with_status",
                        fake_pon)
    monkeypatch.setattr(olt_service.olt_repo, "access_user_ids",
                        forbidden_access)

    root = User(id=99, username="root", full_name="Root",
                role="superadmin")
    detail = await olt_service.get_detail(object(), 1, root)
    assert detail.access_user_ids == [7, 9]
    assert detail.onu_count == 91

    owner = User(id=1, username="owner", full_name="Owner",
                 role="admin")
    detail = await olt_service.get_detail(object(), 1, owner)
    assert detail.access_user_ids == [7, 9]

    # Penerima akses bersama bukan pemilik: daftar yang ikut
    # statement tidak bocor, sama seperti bentuk lama yang
    # tidak menembak query-nya sama sekali untuk pemanggil ini.
    recipient = User(id=7, username="peer", full_name="Peer",
                     role="admin")
    detail = await olt_service.get_detail(object(), 1, recipient)
    assert detail.access_user_ids == []
