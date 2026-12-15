"""Putaran 574 area E (kinerja jalur panas) + F (tes).

Halaman Unconfigured (list_pending_page, polling) membayar dua
statement data berurutan tanpa filter (CTE halaman+total lalu
probe LATERAL cap pindai) dan tiga dengan filter olt_id
(gerbang keberadaan OLT di depannya), padahal ketiganya membaca
snapshot yang sama dan tidak ada yang membaca hasil yang lain:
gerbang adalah EXISTS atas scope yang sama, cap adalah probe
atas himpunan OLT aktif ter-scope yang sama. Keduanya bisa
menumpang statement halaman sebagai kolom ekor baris pembawa
total (pola gerbang jobs putaran 543), jadi satu muat halaman
pending adalah satu statement data.
"""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy.dialects import postgresql

from app.core.exceptions import NotFoundError
from app.services import onu_service

NOW = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)
T_A = NOW - timedelta(hours=2)
T_B = NOW - timedelta(minutes=10)

PENDING = SimpleNamespace(
    id=11, olt_id=7, pon_port_id=3, serial_number="ZTEG574",
    onu_type="F609", first_seen_at=NOW - timedelta(hours=3),
    last_seen_at=T_A)
ADMIN = SimpleNamespace(id=1, username="r574", full_name="r574",
                        role="admin", admin_id=None)


def _sql(stmt) -> str:
    return str(stmt.compile(
        dialect=postgresql.dialect(),
        compile_kwargs={"literal_binds": True}))


class _FakeDb:
    """Menjawab menurut bentuk statement, mencatat semuanya.

    Bentuk lama: scalar gerbang, execute halaman, execute probe
    LATERAL cap. Bentuk baru: satu execute halaman yang ekornya
    membawa gerbang dan peta cap (jsonb_object_agg).
    """

    def __init__(self, *, page_rows, scan_rows, scan_map,
                 gate_ok=True):
        self.page_rows = page_rows
        self.scan_rows = scan_rows
        self.scan_map = scan_map
        self.gate_ok = gate_ok
        self.statements: list[str] = []

    async def scalar(self, stmt):
        self.statements.append(_sql(stmt))
        return 7 if self.gate_ok else None

    async def execute(self, stmt):
        sql = _sql(stmt)
        self.statements.append(sql)
        if "jsonb_object_agg" in sql:
            return [(*row, self.gate_ok, self.scan_map)
                    for row in self.page_rows]
        if "LATERAL" in sql:
            return list(self.scan_rows)
        return list(self.page_rows)


async def test_pending_page_tanpa_filter_satu_statement():
    db = _FakeDb(
        page_rows=[(PENDING, "OLT-A", 1, 1, 1)],
        scan_rows=[(7, T_A), (9, T_B)],
        scan_map={"7": T_A.isoformat(), "9": T_B.isoformat()})
    rows, total, last_scan_at = await onu_service.list_pending_page(
        db, None, ADMIN, limit=1000, offset=0)
    assert total == 1 and len(rows) == 1
    assert rows[0].last_scan_at == T_A
    assert last_scan_at == T_B
    assert len(db.statements) == 1, db.statements
    sql = db.statements[0]
    assert "unconfigured_onus" in sql
    assert "LATERAL" in sql
    assert "wipe_skipped_empty_untrusted" in sql


async def test_pending_page_ekor_kosong_satu_statement():
    db = _FakeDb(
        page_rows=[(None, None, None, None, 1)],
        scan_rows=[(7, T_A), (9, T_B)],
        scan_map={"7": T_A.isoformat(), "9": T_B.isoformat()})
    rows, total, last_scan_at = await onu_service.list_pending_page(
        db, None, ADMIN, limit=1000, offset=50)
    assert rows == [] and total == 1
    assert last_scan_at == T_B
    assert len(db.statements) == 1, db.statements


async def test_pending_page_filter_olt_gerbang_ikut_statement():
    db = _FakeDb(
        page_rows=[(PENDING, "OLT-A", 1, 1, 1)],
        scan_rows=[(7, T_A)],
        scan_map={"7": T_A.isoformat()})
    rows, total, last_scan_at = await onu_service.list_pending_page(
        db, 7, ADMIN, limit=1000, offset=0)
    assert total == 1 and len(rows) == 1
    assert rows[0].last_scan_at == T_A
    assert last_scan_at == T_A
    assert len(db.statements) == 1, db.statements


async def test_pending_page_olt_hantu_404_satu_statement():
    db = _FakeDb(
        page_rows=[(None, None, None, None, 0)],
        scan_rows=[],
        scan_map={},
        gate_ok=False)
    with pytest.raises(NotFoundError):
        await onu_service.list_pending_page(
            db, 2_000_000_000, ADMIN, limit=1000, offset=0)
    assert len(db.statements) == 1, db.statements
