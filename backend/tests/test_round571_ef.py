"""Putaran 571 (E kinerja + F tes): ambang rx_warn hanya OLT terfilter.

Daftar Configured dan ekspor CSV berfilter state=rx_warn membaca
ambang signal_warn_dbm SELURUH OLT dalam scope, walau filter
olt_id/olt_ids yang sama sudah mempersempit hasil ke segelintir
OLT. Ambang OLT di luar filter tidak pernah bisa cocok (saringan
olt_id dinilai di CTE yang sama), tetapi id-nya tetap ikut cabang
IN (...) per ambang di CTE halaman DAN total, jadi statement dan
parameter tumbuh sebesar armada untuk muat yang hanya menanyakan
satu OLT. Pembacaan ambang kini dipersempit ke OLT terfilter bila
filter itu terisi; tanpa filter OLT perilaku lama utuh (seluruh
scope), dan presedensi multi-nilai atas nilai tunggal mengikuti
_apply_filters yang sama.
"""
from sqlalchemy.dialects import postgresql

from app.repositories import onu_repo


def _sql(stmt) -> str:
    return str(stmt.compile(dialect=postgresql.dialect(),
                            compile_kwargs={"literal_binds": True}))


class _ThresholdRes:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return list(self._rows)


class _Db:
    """DB palsu: statement ambang dikenali dari signal_warn_dbm,
    statement pencarian/ekspor menjawab kosong."""

    def __init__(self):
        self.records: list[str] = []

    async def execute(self, stmt):
        sql = _sql(stmt)
        self.records.append(sql)
        if "signal_warn_dbm" in sql:
            return _ThresholdRes([(3, "-27"), (5, "-27")])
        return iter([])

    async def stream(self, stmt):
        self.records.append(_sql(stmt))

        class _Stream:
            async def partitions(self, _size):
                if False:
                    yield []

            async def close(self):
                pass

        return _Stream()

    def threshold_sqls(self):
        return [s for s in self.records if "signal_warn_dbm" in s]


_SEARCH_KW = dict(q=None, pon_port_id=None, state="rx_warn",
                  download_speed_profile_id=None,
                  upload_speed_profile_id=None,
                  sort="serial", page=1, size=50)


async def test_search_rx_warn_ambang_hanya_olt_terfilter():
    db = _Db()
    rows, total = await onu_repo.search(
        db, None, olt_id=None, olt_ids=[3, 5], **_SEARCH_KW)
    assert (rows, total) == ([], 0)
    sqls = db.threshold_sqls()
    assert len(sqls) == 1
    assert "olts.id IN (3, 5)" in sqls[0]
    # Cabang ambang di statement pencarian hanya memuat OLT
    # terfilter yang sama, bukan armada lain.
    search_sql = [s for s in db.records
                  if "signal_warn_dbm" not in s][0]
    assert "onus.olt_id IN (3, 5)" in search_sql


async def test_search_rx_warn_olt_tunggal_mempersempit_ambang():
    db = _Db()
    await onu_repo.search(db, None, olt_id=7, olt_ids=None,
                          **_SEARCH_KW)
    sqls = db.threshold_sqls()
    assert len(sqls) == 1
    assert "olts.id IN (7)" in sqls[0]


async def test_search_rx_warn_tanpa_filter_olt_tetap_seluruh_scope():
    db = _Db()
    await onu_repo.search(db, None, olt_id=None, olt_ids=[],
                          **_SEARCH_KW)
    sqls = db.threshold_sqls()
    assert len(sqls) == 1
    assert "olts.id IN" not in sqls[0]


async def test_export_rx_warn_ambang_hanya_olt_terfilter():
    db = _Db()
    filters = dict(q=None, olt_id=None, olt_ids=[3, 5],
                   pon_port_id=None, state="rx_warn",
                   download_speed_profile_id=None,
                   upload_speed_profile_id=None)
    parts = [part async for part in onu_repo.search_export(
        db, None, sort="serial", limit=100, chunk_size=10,
        filters=filters)]
    assert parts == [([], 0)]
    sqls = db.threshold_sqls()
    assert len(sqls) == 1
    assert "olts.id IN (3, 5)" in sqls[0]
