"""Putaran 258 E/F — saringan CIDR pool IP di SQL dan agregasi
splitter hanya atas halaman.

E258-1: _onu_ip_rows dengan pools hanya mengembalikan baris di
dalam CIDR pool (rentang INET di SQL, pool per-OLT sekaligus
dibatasi OLT-nya); bentuk lama menarik semua IP armada lalu
mem-parse dan membuangnya di Python. Semantik _used_from_index
tidak berubah: baris di luar CIDR memang selalu dibuangnya.
E258-2: list_splitters berlimit memotong id halaman dulu baru
mengagregat hitungan ONU halaman itu; bentuk B256-1 menaruh
LIMIT sesudah GROUP BY sehingga seluruh splitter ter-scope
diagregat sebelum dipotong.
F258: suite penuh lokal hijau (5.754 lulus, 475 dilewati, 0
gagal) termasuk test_optical_clear_on_refresh.py yang dulu
disebut galat koleksi — tidak ada kegagalan lama yang tersisa
untuk diperbaiki di sumbernya pada putaran ini.
"""

import ipaddress
from types import SimpleNamespace

import pytest
from sqlalchemy.dialects import postgresql

from app.repositories import master_data_repo as repo
from app.services import network_master_service as svc


def _sql(stmt) -> str:
    # Tanpa literal_binds: nilai INET tidak punya renderer
    # literal; parameter bind ikut disertakan supaya batas
    # rentang tetap bisa dinilai.
    compiled = stmt.compile(dialect=postgresql.dialect())
    return f"{compiled} || {compiled.params!r}"


class _RowsDb:
    def __init__(self, rows=()):
        self.stmts = []
        self.rows = list(rows)

    async def execute(self, stmt):
        self.stmts.append(stmt)
        return list(self.rows)


def _pool(cidr, olt_id=None, kind="wan"):
    return SimpleNamespace(cidr=cidr, olt_id=olt_id, kind=kind)


# --- E258-1: saringan CIDR di SQL -------------------------------------------

@pytest.mark.asyncio
async def test_onu_ip_rows_pools_menyaring_rentang_cidr_di_sql():
    db = _RowsDb([(1, "10.99.0.5")])
    user = SimpleNamespace(role="superadmin", id=1, admin_id=None)
    rows = await svc._onu_ip_rows(
        db, "management", user, pools=[_pool("10.99.0.0/29", kind="management")])
    assert rows == [(1, "10.99.0.5")]
    sql = _sql(db.stmts[0])
    # Rentang network..broadcast sebagai batas INET, bukan
    # penarikan seluruh armada.
    assert "10.99.0.0" in sql and "10.99.0.7" in sql
    assert ">=" in sql and "<=" in sql
    assert "DISTINCT" in sql.upper()


@pytest.mark.asyncio
async def test_onu_ip_rows_pool_per_olt_dibatasi_oltnya():
    db = _RowsDb()
    user = SimpleNamespace(role="superadmin", id=1, admin_id=None)
    await svc._onu_ip_rows(
        db, "wan", user, pools=[_pool("10.99.0.0/29", olt_id=7)])
    sql = _sql(db.stmts[0])
    assert "olt_id =" in sql and "7" in sql
    # wan_ip_address String: cast INET hanya di cabang regex
    # oktet 0-255, nilai rusak tidak meledakkan cast.
    assert "25[0-5]" in sql
    assert "CAST" in sql.upper()


@pytest.mark.asyncio
async def test_onu_ip_rows_pool_ipv6_tanpa_query():
    class _BoomDb:
        async def execute(self, stmt):  # pragma: no cover
            raise AssertionError("pool IPv6 tidak boleh menembak DB")

    user = SimpleNamespace(role="superadmin", id=1, admin_id=None)
    rows = await svc._onu_ip_rows(
        _BoomDb(), "wan", user, pools=[_pool("fd00::/64")])
    assert rows == []


@pytest.mark.asyncio
async def test_used_ips_meneruskan_pool_ke_saringan_sql(monkeypatch):
    seen = {}

    async def fake_rows(db, kind, user, *, fleet_wide=False, pools=None):
        seen["fleet_wide"] = fleet_wide
        seen["pools"] = pools
        return [(1, "10.0.0.5"), (2, "10.0.0.6")]

    monkeypatch.setattr(svc, "_onu_ip_rows", fake_rows)
    user = SimpleNamespace(role="admin", id=7, admin_id=None)
    pool_g = _pool("10.0.0.0/24")
    used = await svc._used_ips(None, pool_g, user)
    assert seen["fleet_wide"] is True
    assert seen["pools"] == [pool_g]
    assert len(used) == 2


def test_hasil_terpakai_sama_dengan_bentuk_lama():
    """Baris tersaring SQL (di dalam CIDR saja) memberi himpunan
    terpakai yang sama dengan baris armada penuh bentuk lama."""
    pool = _pool("10.99.0.0/29", olt_id=1)
    full = [(1, "10.99.0.5"), (1, "10.99.0.6"), (1, "10.99.0.9"),
            (2, "10.99.0.5"), (1, "192.168.1.10"), (1, "bukan-ip"),
            (1, "999.1.1.1")]
    network = ipaddress.ip_network(pool.cidr)
    filtered = []
    for olt_id, value in full:
        try:
            ip = ipaddress.ip_address(value)
        except ValueError:
            continue
        if olt_id == pool.olt_id and ip in network:
            filtered.append((olt_id, value))
    assert svc._used_from_rows(pool, filtered) == \
        svc._used_from_rows(pool, full)
    assert svc._used_from_rows(pool, full) == {
        ipaddress.ip_address("10.99.0.5"),
        ipaddress.ip_address("10.99.0.6")}


# --- E258-2: halaman splitter dulu, agregasi sesudahnya ---------------------

@pytest.mark.asyncio
async def test_list_splitters_limit_memotong_halaman_dulu():
    db = _RowsDb()
    await repo.list_splitters_with_total(
        db, None, None, None, None, limit=50, offset=0)
    sql = str(db.stmts[0].compile(
        dialect=postgresql.dialect(),
        compile_kwargs={"literal_binds": True}))
    upper = sql.upper()
    # CTE halaman ber-LIMIT didefinisikan sebelum GROUP BY
    # hitungan ONU: agregasi hanya menyentuh splitter halaman.
    assert "LIMIT 50" in upper
    assert upper.find("LIMIT 50") < upper.find("GROUP BY")


@pytest.mark.asyncio
async def test_list_splitters_tanpa_limit_tetap_daftar_penuh():
    # Jalur tanpa limit kini halaman penuh terplafon
    # MASTER_LIST_MAX (putaran 328 F328-4): statement tetap
    # mengagregat hitungan ONU (GROUP BY) dan total ikut
    # statement yang sama.
    db = _RowsDb()
    await repo.list_splitters_with_total(
        db, None, None, None, None, limit=5000, offset=0)
    sql = _sql(db.stmts[0])
    assert "LIMIT" in sql.upper() and "5000" in sql
    assert "GROUP BY" in sql.upper()
    assert "COUNT" in sql.upper()
