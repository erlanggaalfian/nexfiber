"""Putaran 507 (E kinerja jalur panas + F tes): penalaan sesi seri
Graph Data dalam satu statement.

Setiap jalur baris seri (mentah, rollup, hibrida, kasar) memasang
penalaan lokal transaksi lewat dua statement berurutan:
set_config work_mem lalu set_config paralel (tiga kunci dalam satu
SELECT). Keduanya set_config(..., true) atas transaksi yang sama
dan tidak saling bergantung, jadi statement kedua adalah round
trip murni per eksekusi jalur. Seri armada teriris menjalankan
jalur yang sama pada empat sesi irisan sejajar, sehingga tiap
hitungan segar armada besar membayar delapan statement penalaan
untuk empat agregasi, dan penghangat latar membayarnya lagi tiap
siklus untuk tiap kombinasi jenis/rentang yang diminta.

Perbaikan: satu definisi _set_series_tuning memasang work_mem dan,
hanya untuk cakupan besar non-PON, ketiga kunci paralel dalam satu
SELECT set_config. Gerbangnya sama persis: sesi non-Postgres tidak
memasang apa pun, cakupan kecil dan seri PON hanya work_mem, dan
penalaan tetap statement pertama jalur seri (kontrak putaran 27).
Pembungkus lama _set_series_work_mem/_set_series_parallel tetap
ada sebagai delegasi definisi yang sama untuk pemanggil/tes lama.
"""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from sqlalchemy.dialects import postgresql

from app.services import graph_data_service as svc

_START = datetime(2026, 12, 6, tzinfo=UTC)
_END = _START + timedelta(days=30)


def _sql(stmt) -> str:
    return str(stmt.compile(dialect=postgresql.dialect(),
                            compile_kwargs={"literal_binds": True}))


class _ProbeRows(list):
    def one(self):
        return (None, None, None)


class _CaptureDb:
    def __init__(self, dialect_name="postgresql"):
        self.bind = SimpleNamespace(
            dialect=SimpleNamespace(name=dialect_name)) \
            if dialect_name else None
        self.stmts: list[str] = []

    async def execute(self, stmt, *a, **k):
        self.stmts.append(_sql(stmt) if not isinstance(stmt, str)
                          else stmt)
        return _ProbeRows()


def _tuning_stmts(db) -> list[str]:
    return [s for s in db.stmts if "set_config" in s]


async def test_penalaan_armada_besar_satu_statement():
    db = _CaptureDb()
    await svc._series_rows_rollup(db, "traffic", _START, _END, None, 720)
    tuning = _tuning_stmts(db)
    # Satu statement penalaan, dan ia statement pertama jalur ini.
    assert len(tuning) == 1
    assert db.stmts[0] is tuning[0]
    for key in ("set_config('work_mem', '64MB', true)",
                "max_parallel_workers_per_gather",
                "parallel_setup_cost", "parallel_tuple_cost"):
        assert key in tuning[0]
    # Agregasinya tetap berjalan sesudah penalaan.
    assert any("onu_graph_rollup" in s for s in db.stmts[1:])


async def test_penalaan_cakupan_kecil_dan_pon_hanya_work_mem():
    for onu_ids, pon in (([1, 2, 3], None), (None, (1, 1, [1, 2, 3]))):
        db = _CaptureDb()
        await svc._series_rows_raw(db, "traffic", _START, _END,
                                   onu_ids, 720, pon=pon)
        tuning = _tuning_stmts(db)
        assert len(tuning) == 1
        assert "set_config('work_mem', '64MB', true)" in tuning[0]
        assert "max_parallel" not in tuning[0]
        assert "parallel_" not in tuning[0]


async def test_penalaan_sesi_non_postgres_tidak_memasang_apa_pun():
    db = _CaptureDb(dialect_name=None)
    await svc._series_rows_raw(db, "traffic", _START, _END, None, 720)
    assert _tuning_stmts(db) == []
