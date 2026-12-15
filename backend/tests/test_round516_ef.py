"""Putaran 516 (rotasi backend E kinerja + F tes).

Cap pindai header Unconfigured dinilai dua statement berurutan
pada tiap muat halaman pending (list_pending_page, polling
halaman Unconfigured) dan tiap pending_last_scan_at:
active_scan_olt_ids mematerialisasi id OLT aktif ter-scope,
lalu last_unconfigured_scan_at mengirim id itu kembali sebagai
unnest(array[...]) untuk probe LATERAL per OLT. Himpunan OLT
aktifnya adalah subquery biasa, jadi probe yang sama bisa
menempel langsung padanya dalam satu statement: round trip
daftar id hilang, probe indeks per OLT dan saringannya
(aktif, belum soft-delete, scope, filter olt_id, hasil
terpercaya, cap tidak masa depan) tidak berubah.
"""

from datetime import UTC, datetime

from sqlalchemy.dialects import postgresql

from app.repositories import onu_repo

SCAN_LAMA = datetime(2026, 12, 11, 4, 0, tzinfo=UTC)
SCAN_AT = datetime(2026, 12, 11, 5, 0, tzinfo=UTC)


class _FakeDb:
    """Menjawab menurut bentuk statement: probe LATERAL
    menjawab baris (olt_id, cap); statement daftar id polos
    (bentuk lama) menjawab id lewat scalars()."""

    def __init__(self, scan_rows):
        self.scan_rows = scan_rows
        self.statements = []

    async def execute(self, stmt):
        self.statements.append(stmt)
        sql = str(stmt.compile(dialect=postgresql.dialect()))
        if "LATERAL" in sql:
            return list(self.scan_rows)
        ids = [row[0] for row in self.scan_rows]

        class _Result:
            def scalars(self):
                return self

            def all(self):
                return ids

        return _Result()


def _sql(stmt) -> str:
    return str(stmt.compile(
        dialect=postgresql.dialect(),
        compile_kwargs={"literal_binds": True}))


async def test_latest_scan_satu_statement_probe_atas_olt_aktif():
    db = _FakeDb([(7, SCAN_LAMA), (9, SCAN_AT)])
    out = await onu_repo.latest_unconfigured_scan_at(db, None, None)
    assert out == SCAN_AT
    assert len(db.statements) == 1, [_sql(s) for s in db.statements]
    sql = _sql(db.statements[0])
    # Himpunan OLT aktif dan probe cap dalam statement yang sama.
    assert "olts.deleted_at IS NULL" in sql
    assert "olts.is_active IS true" in sql
    assert "LATERAL" in sql
    assert "wipe_skipped_empty_untrusted" in sql
    # Id tidak lagi dimaterialisasi lalu dikirim balik unnest.
    assert "unnest" not in sql


async def test_latest_scan_filter_olt_satu_statement_tanpa_pindai_none():
    db = _FakeDb([(9, None)])
    out = await onu_repo.latest_unconfigured_scan_at(db, 9, None)
    assert out is None
    assert len(db.statements) == 1, [_sql(s) for s in db.statements]
    assert "olts.id = 9" in _sql(db.statements[0])


async def test_active_scan_map_satu_statement():
    db = _FakeDb([(7, SCAN_LAMA), (9, None)])
    out = await onu_repo.active_unconfigured_scan_at(db, None, None)
    assert out == {7: SCAN_LAMA}
    assert len(db.statements) == 1, [_sql(s) for s in db.statements]
