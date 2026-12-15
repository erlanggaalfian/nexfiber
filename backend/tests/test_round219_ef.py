"""Putaran 219 (rotasi E kinerja + F tes).

E219-1: _compute_stats_by_olt beragregasi dua tingkat. Bentuk
satu tingkat putaran 216 membayar probe hash join ke onus
for setiap baris histori (jutaan probe per jenis tiap
penyegaran stats 120 seconds) padahal yang dibutuhkan dari onus
only olt_id per ONU. Tingkat dalam kini mengelompokkan per
onu_id (count + min atas indeks (onu_id, sampled_at)), tingkat
luar bergabung ke onus sekali per ONU lalu mengelompokkan per
OLT. Hasil identik: jumlah count per ONU adalah count
kelompok OLT-nya, min dari min per ONU adalah min kelompoknya,
dan onu_id FK non-null ke onus jadi join luar is not membuang
kelompok mana pun.

E219-2: _by_olt (rincian pratinjau hapus Graph Data) memakai
bentuk dua tingkat yang sama: count per onu_id atas rentang
dulu, baru join onus/olts sekali per ONU. Pratinjau rentang
lebar sebelumnya memprobe join onus per baris histori dalam
rentang.

E219-3: cabang keberadaan filter tipe ONU ikut UNION ALL
validasi filter Configured/ekspor dalam statement yang sama.
Bentuk lama membayar statement kedua khusus tipe on tiap
muat berfilter tipe. Urutan galat is not berubah: OLT/PON/
master diValue dan dilaporkan lebih dulu, ketiadaan tipe
terakhir (putaran 160), dan kanonisasi ejaan tersimpan tetap
ditulis balik ke filters. Kolom id cabang lain di-cast ke
String only bila cabang tipe ikut, karena UNION Postgres
menolak campuran integer dan varchar.
"""

from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy.dialects import postgresql

from app.core.exceptions import NotFoundError
from app.services import graph_data_service as graph_svc
from app.services import onu_service

T0 = datetime(2026, 11, 8, 3, 0, tzinfo=UTC)
T1 = datetime(2026, 12, 5, 15, 59, tzinfo=UTC)
S0 = datetime(2026, 11, 8, 3, 12, tzinfo=UTC)
_SUPER = SimpleNamespace(id=1, role="superadmin", admin_id=None)


def _sql(stmt) -> str:
    return str(stmt.compile(
        dialect=postgresql.dialect(),
        compile_kwargs={"literal_binds": True}))


# ------------------------------------------------- E219-1: stats per OLT dua tingkat

class _ByOltDb:
    """Sesi semu: baris luar (olt_id, jumlah, tertua) per jenis;
    jumlah traffic berupa Decimal seperti sum(bigint) Postgres."""

    bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

    def __init__(self):
        self.statements: list[str] = []

    async def execute(self, stmt, *a, **k):
        sql = _sql(stmt)
        self.statements.append(sql)
        if "set_config" in sql:
            return SimpleNamespace(one=lambda: (None, None, None))
        if "onu_traffic_history" in sql:
            return [(101, Decimal(30), T1), (102, Decimal(11), T0)]
        return [(101, 7, S0)]


@pytest.mark.asyncio
async def test_stats_per_olt_dua_tingkat_per_onu_dulu():
    db = _ByOltDb()
    counts, oldest = await graph_svc._compute_stats_by_olt(db)
    grouped = [s for s in db.statements if "set_config" not in s]
    assert len(grouped) == 2
    for sql, table in zip(grouped, ("onu_traffic_history",
                                    "onu_signal_history"), strict=True):
        # Tingkat dalam: count + min per ONU atas tabel histori.
        assert f"GROUP BY {table}.onu_id" in sql
        assert "count(*)" in sql
        # Tingkat luar: jumlah count per ONU + min ujung per ONU,
        # bergabung ke onus lewat subquery per-ONU, bukan join
        # langsung ke baris histori.
        assert "sum(" in sql.lower()
        assert "min(" in sql.lower()
        assert "GROUP BY onus.olt_id" in sql
        assert "JOIN onus" in sql
        assert f"onus.id = {table}.onu_id" not in sql
    # Jumlah sum(bigint) Postgres kembali sebagai Decimal:
    # hitungan yang diteruskan tetap int.
    assert counts == {"traffic": {101: 30, 102: 11},
                      "signal": {101: 7}}
    assert all(isinstance(n, int) for per_olt in counts.values()
               for n in per_olt.values())
    assert oldest == {"traffic": {101: T1, 102: T0},
                      "signal": {101: S0}}


# ------------------------------------------------- E219-2: rincian hapus per OLT

class _ByOltDeleteDb:
    bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

    def __init__(self):
        self.statements: list[str] = []

    async def execute(self, stmt, *a, **k):
        sql = _sql(stmt)
        self.statements.append(sql)
        if "onu_traffic_history" in sql:
            return [(101, "OLT-A", Decimal(30)), (102, "OLT-B", Decimal(4))]
        return [(101, "OLT-A", Decimal(7))]


@pytest.mark.asyncio
async def test_by_olt_dua_tingkat_per_onu_dulu():
    db = _ByOltDeleteDb()
    start = datetime(2026, 12, 1, tzinfo=UTC)
    end = datetime(2026, 12, 9, tzinfo=UTC)
    out = await graph_svc._by_olt(db, ["traffic", "signal"], start, end, None)
    assert len(db.statements) == 2
    for sql, table in zip(db.statements, ("onu_traffic_history",
                                          "onu_signal_history"), strict=True):
        assert f"GROUP BY {table}.onu_id" in sql
        assert "sum(" in sql.lower()
        assert "GROUP BY onus.olt_id" in sql
        assert f"onus.id = {table}.onu_id" not in sql
        # Saringan rentang tetap di tingkat dalam (per baris histori).
        assert f"{table}.sampled_at >=" in sql
    assert [(r.olt_id, r.olt_name, r.deleted, r.total) for r in out] == [
        (101, "OLT-A", {"traffic": 30, "signal": 7}, 37),
        (102, "OLT-B", {"traffic": 4}, 4),
    ]


# ------------------------------------------------- E219-3: tipe ikut satu UNION

class _CaptureDb:
    def __init__(self, rows=()):
        self.statements = []
        self._rows = list(rows)

    async def execute(self, stmt, *_a, **_kw):
        self.statements.append(stmt)
        return iter(self._rows)


def _filters(**overrides):
    kwargs = dict(sort="serial", signal=None, q=None)
    kwargs.update(overrides)
    return onu_service._validate_search_filters(**kwargs)


@pytest.mark.asyncio
async def test_filter_tipe_ikut_union_keberadaan_satu_statement():
    db = _CaptureDb(rows=[("OLT", "3"), ("Zone", "5"),
                          ("ONU Type", "F609")])
    f = _filters(zone_ids=["5"], onu_types=["f609"])
    await onu_service._validate_filter_existence(db, _SUPER, f, olt_ids=[3])
    # Bentuk lama: UNION id + statement tipe terpisah = 2 statement.
    assert len(db.statements) == 1
    sql = _sql(db.statements[0])
    assert "'ONU Type'" in sql
    assert "onu_types" in sql
    # Campuran integer/varchar UNION ditolak Postgres: cabang id
    # di-cast ke String saat cabang tipe ikut.
    assert "CAST" in sql.upper()
    # Kanonisasi ejaan tersimpan tetap ditulis balik.
    assert f["onu_types"] == ["F609"]


@pytest.mark.asyncio
async def test_filter_tipe_galat_tetap_sesudah_id():
    # OLT dan tipe sama-sama hilang: OLT dilaporkan lebih dulu,
    # persis urutan putaran 160.
    db = _CaptureDb(rows=[("Zone", "5")])
    with pytest.raises(NotFoundError, match="OLT 4 not found"):
        await onu_service._validate_filter_existence(
            db, _SUPER, _filters(zone_ids=["5"], onu_types=["HANTU"]),
            olt_ids=[4])
    # Id semua ada, tipe hilang: 404 tipe.
    db = _CaptureDb(rows=[("OLT", "4"), ("Zone", "5")])
    with pytest.raises(NotFoundError, match="ONU type HANTU not found"):
        await onu_service._validate_filter_existence(
            db, _SUPER, _filters(zone_ids=["5"], onu_types=["HANTU"]),
            olt_ids=[4])


@pytest.mark.asyncio
async def test_filter_tipe_saja_tetap_satu_statement():
    db = _CaptureDb(rows=[("ONU Type", "F609"), ("ONU Type", "f609")])
    f = _filters(onu_types=["F609", "none"])
    await onu_service._validate_filter_existence(db, _SUPER, f)
    assert len(db.statements) == 1
    assert f["onu_types"] == ["none", "F609", "f609"]


@pytest.mark.asyncio
async def test_master_filters_tipe_ikut_union_satu_statement():
    db = _CaptureDb(rows=[("Zone", "5"), ("ONU Type", "HG8145V5")])
    f = {"zone_ids": ["5"], "onu_types": ["hg8145v5"]}
    await onu_service._validate_master_filters(db, _SUPER, f)
    assert len(db.statements) == 1
    assert f["onu_types"] == ["HG8145V5"]


@pytest.mark.asyncio
async def test_tanpa_tipe_bentuk_union_tidak_berubah():
    # Tanpa cabang tipe tidak ada cast pembungkus: bentuk UNION
    # putaran 108/84 utuh (id tetap integer di SQL).
    db = _CaptureDb(rows=[("OLT", 3), ("Zone", 5)])
    await onu_service._validate_filter_existence(
        db, _SUPER, {"zone_ids": ["5"]}, olt_ids=[3])
    assert len(db.statements) == 1
    sql = _sql(db.statements[0])
    assert sql.count("UNION ALL") == 1
    assert "CAST" not in sql.upper()
