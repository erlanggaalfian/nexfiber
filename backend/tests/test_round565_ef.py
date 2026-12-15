"""Putaran 565 (E kinerja + F tes): ukuran tabel stats Graph Data
Superadmin menumpang statement ujung histori.

stats() tanpa cakupan sebelumnya membayar statement
pg_total_relation_size tersendiri di samping statement empat probe
ujung (putaran 63) dan statement hitungan (putaran 114): tiga round
trip untuk satu muat Graph Data Superadmin, padahal ukuran kedua
tabel adalah dua nilai skalar yang bisa dibaca statement ujung yang
sama. Jalur ter-scope tidak berubah: ukuran global tetap tidak
dibaca sama sekali supaya volume tenant lain tidak bocor.
"""

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from sqlalchemy.dialects import postgresql

from app.models.user import User
from app.services import graph_data_service as svc

T_LO = datetime(2026, 11, 1, tzinfo=UTC)
T_HI = datetime(2026, 12, 4, tzinfo=UTC)
S_LO = datetime(2026, 10, 2, tzinfo=UTC)
S_HI = datetime(2026, 12, 3, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _clean_stats_cache():
    svc._invalidate_stats_counts()
    yield
    svc._invalidate_stats_counts()


def _sql(stmt) -> str:
    return str(stmt.compile(dialect=postgresql.dialect(),
                            compile_kwargs={"literal_binds": True}))


class _Scalars(list):
    def all(self):
        return list(self)


class _Res:
    def __init__(self, one=None, scalars=None):
        self._one = one
        self._scalars = scalars or []

    def one(self):
        return self._one

    def scalars(self):
        return _Scalars(self._scalars)


class _StatsDb:
    """DB palsu stats: nilai berbeda per jenis supaya pemetaan
    traffic/signal yang tertukar ketahuan. Statement gabungan
    ujung+ukuran dikenali dari pg_total_relation_size yang hidup
    bersama probe ORDER BY ... LIMIT 1 dalam satu statement."""

    bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

    def __init__(self, scope_ids=()):
        self.scope_ids = scope_ids
        self.records: list[str] = []

    async def execute(self, stmt):
        sql = _sql(stmt)
        self.records.append(sql)
        if "FROM olts" in sql:
            return _Res(scalars=list(self.scope_ids))
        if "pg_total_relation_size" in sql and "ORDER BY" in sql:
            return _Res(one=(T_LO, T_HI, S_LO, S_HI, 111, 222))
        if "pg_total_relation_size" in sql:
            return _Res(one=(111, 222))
        if "count(*)" in sql:
            return _Res(one=(41, 17))
        return _Res(one=(T_LO, T_HI, S_LO, S_HI))

    async def scalar(self, stmt, *a, **k):
        self.records.append(_sql(stmt))
        return 0


async def test_stats_superadmin_ukuran_menumpang_statement_ujung():
    db = _StatsDb()
    user = User(id=1, username="root565", full_name="root",
                password_hash="x", role="superadmin")
    out = await svc.stats(db, user)
    by_kind = {s.kind: s for s in out}
    assert (by_kind["traffic"].oldest_at,
            by_kind["traffic"].newest_at) == (T_LO, T_HI)
    assert (by_kind["signal"].oldest_at,
            by_kind["signal"].newest_at) == (S_LO, S_HI)
    assert by_kind["traffic"].size_bytes == 111
    assert by_kind["signal"].size_bytes == 222
    assert by_kind["traffic"].rows == 41
    assert by_kind["signal"].rows == 17
    size_sqls = [s for s in db.records if "pg_total_relation_size" in s]
    assert len(size_sqls) == 1
    # Ukuran hidup di statement ujung yang sama, bukan statement
    # tersendiri: empat probe ujung indeks tetap utuh.
    assert "ORDER BY" in size_sqls[0]
    assert size_sqls[0].count("LIMIT 1") == 4
    assert "onu_traffic_history" in size_sqls[0]
    assert "onu_signal_history" in size_sqls[0]
    # Total dua statement data: ujung+ukuran dan hitungan
    # (set_config penalaan scan paralel hitungan dingin bukan
    # statement data).
    data_sqls = [s for s in db.records if "set_config" not in s]
    assert len(data_sqls) == 2


async def test_stats_ter_scope_tidak_membaca_ukuran_global():
    db = _StatsDb(scope_ids=(101, 202))
    user = User(id=9, username="adm565", full_name="Admin",
                password_hash="x", role="admin", is_active=True)
    out = await svc.stats(db, user)
    assert all(s.size_bytes is None for s in out)
    assert not any("pg_total_relation_size" in s for s in db.records)
