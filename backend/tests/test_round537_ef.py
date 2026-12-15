"""Putaran 537 (rotasi E kinerja jalur panas + F tes).

GET /api/olts/{id}/pon-ports (tab PON Detail OLT, modal Move)
membayar dua statement berurutan per muat: gerbang
get_olt_gate (hanya keberadaan/scope + max_onu_per_port yang
dibaca) lalu agregat list_pon_ports, padahal statement agregat
sudah men-join baris OLT yang sama untuk coalesce kapasitas.
Kini gerbang dan agregat satu statement outer join: OLT
hilang/di luar scope/ter-soft-delete tetap 404, OLT sah tanpa
PON tetap daftar kosong, kapasitas bawaan OLT tetap menjadi
cadangan max_onus per PON.
"""

from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy.dialects import postgresql

from app.core.exceptions import NotFoundError
from app.services import olt_service

_SUPER = SimpleNamespace(id=1, role="superadmin", admin_id=None)
_ADMIN = SimpleNamespace(id=2, role="admin", admin_id=None)


def _pon(**kw):
    base = dict(id=11, slot=1, port=1, ifindex=7, oper_state="up",
                max_onus=None, last_sync_at=None, description=None,
                admin_state="enable", tx_power_dbm=None,
                temperature_c=None)
    base.update(kw)
    return SimpleNamespace(**base)


class _Db:
    """Fake sesi: catat semua statement; scalar menjawab gerbang
    bentuk lama supaya kegagalan sebelum perbaikan adalah soal
    jumlah statement/bentuk baris, bukan AttributeError fake."""

    def __init__(self, rows):
        self._rows = rows
        self.statements = []

    async def execute(self, stmt):
        self.statements.append(stmt)
        return list(self._rows)

    async def scalar(self, stmt):
        self.statements.append(stmt)
        return SimpleNamespace(id=3, max_onu_per_port=128,
                               is_active=True)


def _sql(db):
    return str(db.statements[0].compile(
        dialect=postgresql.dialect(),
        compile_kwargs={"literal_binds": True}))


@pytest.mark.asyncio
async def test_pon_ports_one_statement_carries_gate_and_rows():
    db = _Db([(128, _pon(), 5, 4, Decimal("-21.5"), 5),
              (128, _pon(id=12, port=2, max_onus=64), 0, 0, None, 0)])
    out = await olt_service.list_pon_ports(db, 3, _ADMIN)

    assert len(db.statements) == 1
    assert [p.id for p in out] == [11, 12]
    # Kapasitas: cadangan max_onu_per_port OLT dari statement
    # yang sama, override per PON menang.
    assert out[0].capacity == 128
    assert out[1].capacity == 64
    assert out[0].onu_count == 5
    assert out[0].online_count == 4
    assert out[0].avg_rx_dbm == -21.5
    assert isinstance(out[0].avg_rx_dbm, float)
    sql = _sql(db)
    assert "LEFT OUTER JOIN pon_ports" in sql
    assert "max_onu_per_port" in sql
    # Gerbang lama ikut statement yang sama: OLT ter-soft-delete
    # tersaring dan scope Admin (pemilik/akses bersama) dinilai
    # di SQL, bukan dari entitas gerbang terpisah.
    assert "olts.deleted_at IS NULL" in sql
    assert "owner_id" in sql
    assert "olt_access" in sql


@pytest.mark.asyncio
async def test_pon_ports_olt_without_pon_is_empty_one_statement():
    db = _Db([(128, None, 0, 0, None, 0)])
    out = await olt_service.list_pon_ports(db, 3, _SUPER)

    assert out == []
    assert len(db.statements) == 1


@pytest.mark.asyncio
async def test_pon_ports_missing_olt_404_one_statement():
    db = _Db([])
    with pytest.raises(NotFoundError):
        await olt_service.list_pon_ports(db, 3, _SUPER)

    assert len(db.statements) == 1


@pytest.mark.asyncio
async def test_pon_ports_superadmin_without_scope_filter():
    db = _Db([(128, _pon(), 1, 1, None, 1)])
    out = await olt_service.list_pon_ports(db, 3, _SUPER)

    assert [p.id for p in out] == [11]
    assert len(db.statements) == 1
    # Superadmin scope None seperti gerbang lama: tanpa saringan
    # pemilik/akses, tetapi deleted_at OLT tetap tersaring.
    sql = _sql(db)
    assert "owner_id" not in sql
    assert "olts.deleted_at IS NULL" in sql
