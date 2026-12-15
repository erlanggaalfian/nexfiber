"""Putaran 463 backend rotasi A/B (lapisan data).

Penjaga pindah OLT/PON splitter menilai seluruh turunan lewat CTE
rekursif `splitter_descendants` (putaran 322 B322-2). CTE itu memakai
UNION ALL, jadi siklus parent_id warisan/suntingan manual yang
memuat splitter yang diubah (1 induk 3, 2 induk 1, 3 induk 2)
membuat rekursi menghasilkan baris yang sama tanpa henti: PATCH
olt_id/pon_port_id menggantung di query itu selamanya (tidak ada
statement_timeout di engine), bukan menjawab konflik turunan
terikat OLT lama. Penelusuran leluhur di fungsi yang sama sudah
berpenjaga `seen` untuk siklus yang sama; CTE turunannya belum.

Perbaikan: UNION (distinct) pada CTE rekursif, sehingga tiap id
turunan dinilai sekali dan rekursi berhenti walau ada siklus.
Hasil penjaga tidak berubah pada pohon normal: konsumennya hanya
probe keberadaan turunan yang konflik (LIMIT 1).

Tes menjalankan statement yang benar-benar dibangun _check_refs
atas SQLite (semantik WITH RECURSIVE sama: UNION menghentikan
duplikat, UNION ALL tidak) dengan progress handler sebagai
pengaman supaya bentuk lama gagal cepat, bukan menggantung suite.
"""

import sqlite3
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.dialects import sqlite

from app.core.exceptions import ConflictError
from app.services import master_data_service as md


class _FakeDb:
    """Sesi palsu: hanya scalar() penjaga turunan yang dieksekusi,
    atas tabel splitters SQLite berisi siklus 1 <- 2 <- 3 <- 1
    (parent_id: 1->3, 2->1, 3->2), semua terikat OLT 1."""

    bind = SimpleNamespace(
        dialect=SimpleNamespace(name="sqlite"))

    def __init__(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.execute(
            "CREATE TABLE splitters (id INTEGER, parent_id INTEGER,"
            " olt_id INTEGER, pon_port_id INTEGER)")
        self.conn.executemany(
            "INSERT INTO splitters VALUES (?, ?, 1, NULL)",
            [(1, 3), (2, 1), (3, 2)])
        # Pengaman: rekursi tak berhenti dibatalkan sesudah
        # anggaran langkah terlampaui, bukan menggantung tes.
        self._steps = 0
        self.conn.set_progress_handler(self._guard, 1000)

    def _guard(self):
        self._steps += 1
        return 1 if self._steps > 200 else 0

    async def scalar(self, stmt):
        sql = str(stmt.compile(
            dialect=sqlite.dialect(),
            compile_kwargs={"literal_binds": True}))
        row = self.conn.execute(sql).fetchone()
        return row[0] if row else None


@pytest.mark.asyncio
async def test_pindah_olt_splitter_bersiklus_warisan_tidak_menggantung(
        monkeypatch):
    monkeypatch.setattr(
        md.olt_repo, "exists_active_share", AsyncMock(return_value=True))
    actor = SimpleNamespace(id=1, role="superadmin", admin_id=None)
    # Snapshot current tanpa induk supaya hanya penjaga turunan
    # yang dinilai; siklusnya hidup di baris tabel di atas.
    current = SimpleNamespace(
        zone_id=None, parent_id=None, olt_id=1, pon_port_id=None)
    # Turunan (termasuk dirinya lewat siklus) terikat OLT lama:
    # jawaban jujurnya ConflictError, dan query-nya harus berhenti.
    with pytest.raises(ConflictError, match="descendants bound"):
        await md._check_refs(
            _FakeDb(), {"olt_id": 2}, actor, 1, current=current)
