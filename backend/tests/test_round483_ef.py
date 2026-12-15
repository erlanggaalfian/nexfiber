"""Putaran 483 (rotasi E kinerja jalur panas + F tes).

Baris OLT Dashboard (list_rows ber-onu_counts pasokan agregat
dashboard) sebelumnya tidak membawa access_user_ids, jadi
_rows_out membayar satu query access_map terpisah pada tiap
polling dashboard 60 detik untuk Superadmin/pemilik, padahal
statement baris OLT itu sendiri bisa membawa daftar penerima
aksesnya sebagai subquery array_agg berkorelasi dengan saringan
yang sama persis dengan access_map (pengguna aktif, belum
terhapus, peran manager, urut user_id).

Jalur halaman OLT Management (list_rows_page) tidak berubah:
halaman + access_map tetap dua statement dalam satu snapshot
(putaran 328). Bentuk baris lama 5-tuple tetap diterima
_rows_out lewat cadangan access_map.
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
    kolom terpilihnya (olt, nama pemilik, daftar akses)."""

    def __init__(self, olt):
        self._olt = olt
        self.statements = []

    async def execute(self, stmt):
        self.statements.append(stmt)
        row = (self._olt, "Pemilik", [7, 9])
        return [row[:len(stmt.selected_columns)]]


@pytest.mark.asyncio
async def test_dashboard_olt_rows_carry_access_ids_in_one_statement():
    db = _Db(_olt())
    rows = await olt_repo.list_rows(db, None, onu_counts={1: (100, 90, 1)})

    assert len(db.statements) == 1
    sql = str(db.statements[0].compile(dialect=postgresql.dialect()))
    # Daftar akses ikut statement barisnya, bukan query kedua.
    assert "array_agg" in sql
    assert "olt_access" in sql
    # Saringan penerima yang sama dengan access_map.
    assert "is_active" in sql
    assert "deleted_at IS NULL" in sql
    # Bentuk baris: hitungan pasokan tetap di indeks 2..4,
    # daftar akses menyusul di ekor.
    assert rows[0][2:5] == (100, 90, 1)
    assert rows[0][5] == [7, 9]


@pytest.mark.asyncio
async def test_rows_out_uses_carried_access_ids_without_access_map(
        monkeypatch):
    async def forbidden_access_map(db, olt_ids):
        raise AssertionError("access_map tidak boleh dipanggil")

    monkeypatch.setattr(olt_service.olt_repo, "access_map",
                        forbidden_access_map)
    row = (_olt(owner_id=1), "Pemilik", 100, 90, 1, [7, 9])

    root = User(id=99, username="root", full_name="Root",
                role="superadmin")
    out = await olt_service._rows_out(object(), root, [row])
    assert out[0].access_user_ids == [7, 9]

    owner = User(id=1, username="owner", full_name="Owner", role="admin")
    out = await olt_service._rows_out(object(), owner, [row])
    assert out[0].access_user_ids == [7, 9]

    # Penerima akses bersama bukan pemilik: daftar penerima lain
    # tetap tidak ditampilkan walau barisnya membawa daftar itu.
    other = User(id=2, username="other", full_name="Other", role="admin")
    out = await olt_service._rows_out(object(), other, [row])
    assert out[0].access_user_ids == []
