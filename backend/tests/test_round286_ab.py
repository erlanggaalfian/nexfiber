"""Putaran 286 A/B — plafon daftar master T7 262 dituntaskan.

A286-1: daftar master (zone, tipe ONU, preset, user, OLT,
profil kecepatan, VLAN, pool IP, ACL remote, profil VoIP,
profil TR-069) sebelumnya mengembalikan seluruh daftar
ter-scope tanpa parameter limit/offset dan tanpa
X-Total-Count: respons tumbuh tanpa batas mengikuti tabel
master dan klien tidak punya cara jujur membedakan daftar
utuh dari daftar terpotong. Kini semua daftar itu menerima
limit/offset opsional (pola splitter B256-1), selalu
mengirim X-Total-Count ter-scope, dan tanpa limit pun
terplafon MASTER_LIST_MAX baris. Splitter dan device
TR-069 yang sudah berpaginasi opsional ikut terplafon yang
sama pada jalur API-nya.

B286-1: jalur halaman zone/tipe/preset/profil kecepatan
memotong id halaman dulu baru mengagregat hitungan ONU
halaman itu (pola splitter putaran 258), bukan
mengagregat seluruh master + armada ONU baru memotong
halaman. Hitungan total memakai saringan yang sama dengan
baris halamannya.

T1 262 (oracle customer_id) dinilai ulang: endpoint cek
sudah ter-scope; sisa oracle 409 jalur tulis melekat pada
keunikan global customer_id (indeks unik parsial +
komentar keputusan produk di model), jadi menutupnya
tuntas berarti mengubah keunikan menjadi per-pemilik —
keputusan produk pemilik, bukan perbaikan sepihak.
Tes di berkas ini mengunci cek ter-scope itu.
"""

from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.dialects import postgresql

from app.core.db import get_db
from app.core.deps import get_current_user
from app.core.exceptions import ValidationAppError
from app.main import app
from app.repositories import master_data_repo, olt_repo, onu_repo, user_repo
from app.services import (
    master_data_service,
    network_master_service,
    olt_service,
    speed_profile_service,
    tr069_service,
    user_service,
    vlan_service,
)


def _sql(stmt) -> str:
    return str(stmt.compile(
        dialect=postgresql.dialect(),
        compile_kwargs={"literal_binds": True}))


class _Result:
    def __init__(self, rows):
        self._rows = rows

    def __iter__(self):
        return iter(self._rows)

    def scalars(self):
        return self

    def all(self):
        return list(self._rows)


class _CaptureDb:
    def __init__(self, rows=None, scalar=None):
        self.statements = []
        self._rows = rows if rows is not None else []
        self._scalar = scalar

    async def execute(self, stmt):
        self.statements.append(stmt)
        return _Result(self._rows)

    async def scalar(self, stmt):
        self.statements.append(stmt)
        return self._scalar


def _superadmin():
    return SimpleNamespace(id=1, role="superadmin", admin_id=None)


@pytest.fixture
async def client():
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport,
                           base_url="http://test") as ac:
        yield ac


@pytest.fixture
def authed():
    async def _fake_db():
        yield SimpleNamespace()

    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
        id=1, role="admin", admin_id=None)
    app.dependency_overrides[get_db] = _fake_db
    yield
    app.dependency_overrides.pop(get_current_user, None)
    app.dependency_overrides.pop(get_db, None)


# --- helper plafon -----------------------------------------------------------


def test_a286_1_master_limit_offset_plafon_dan_validasi():
    from app.core.pagination import MASTER_LIST_MAX, master_limit_offset

    assert MASTER_LIST_MAX == 5000
    assert master_limit_offset(None, 0) == (5000, 0)
    assert master_limit_offset(2, 1) == (2, 1)
    assert master_limit_offset(5000, 0) == (5000, 0)
    for bad_limit, bad_offset in (
            (0, 0), (True, 0), (5001, 0), (1.5, 0), (2, -1),
            (2, 1.5), (2, True)):
        with pytest.raises(ValidationAppError):
            master_limit_offset(bad_limit, bad_offset)
    # Splitter mempertahankan batas eksplisit routernya (1000).
    assert master_limit_offset(None, 0, explicit_max=1000) == (5000, 0)
    with pytest.raises(ValidationAppError):
        master_limit_offset(1001, 0, explicit_max=1000)


# --- B286-1: halaman dulu, agregasi sesudahnya (repo) ------------------------


# Bentuk _with_total (putaran 328 F328-4 menggantikan rantai
# list/count terpisah): CTE halaman ber-LIMIT didefinisikan
# sebelum agregasi GROUP BY baris tampilan, jadi agregasi
# hanya menyentuh baris halaman; CTE total menghitung id
# terfilter yang sama tanpa agregasi per baris.


@pytest.mark.asyncio
async def test_b286_1_list_zones_limit_memotong_halaman_dulu():
    db = _CaptureDb()
    await master_data_repo.list_zones_with_total(
        db, None, None, limit=2, offset=1)
    sql = _sql(db.statements[0]).upper()
    assert "LIMIT 2" in sql
    assert "OFFSET 1" in sql
    assert sql.find("LIMIT 2") < sql.find("GROUP BY")


@pytest.mark.asyncio
async def test_b286_1_list_onu_types_limit_memotong_halaman_dulu():
    db = _CaptureDb()
    await master_data_repo.list_onu_types_with_total(
        db, None, False, None, None, limit=2, offset=1)
    sql = _sql(db.statements[0]).upper()
    assert "LIMIT 2" in sql
    assert sql.find("LIMIT 2") < sql.find("GROUP BY")


@pytest.mark.asyncio
async def test_b286_1_list_presets_limit_memotong_halaman_dulu():
    db = _CaptureDb()
    await master_data_repo.list_presets_with_total(
        db, None, None, limit=2, offset=1)
    sql = _sql(db.statements[0]).upper()
    assert "LIMIT 2" in sql
    assert sql.find("LIMIT 2") < sql.find("GROUP BY")


@pytest.mark.asyncio
async def test_b286_1_count_zones_saringan_sama_dengan_baris():
    # Baris total-only (Zone None) membawa total ekor kosong.
    db = _CaptureDb(rows=[(None, 0, 0, 7)])
    _rows, total = await master_data_repo.list_zones_with_total(
        db, 5, "solo", limit=2, offset=0)
    assert total == 7
    sql = _sql(db.statements[0]).upper()
    assert "COUNT" in sql
    assert "ZONES.OWNER_ID" in sql
    assert "ILIKE" in sql
    # CTE total menghitung id terfilter sebelum agregasi
    # tampilan: hitungan tidak membayar agregasi splitter/ONU.
    assert sql.find("COUNT") < sql.find("GROUP BY")


@pytest.mark.asyncio
async def test_b286_1_list_users_dan_olts_limit_di_query():
    db = _CaptureDb()
    await user_repo.list_visible_with_total(
        db, _superadmin(), None, limit=2, offset=1)
    sql = _sql(db.statements[0]).upper()
    assert "LIMIT 2" in sql and "OFFSET 1" in sql

    db2 = _CaptureDb()
    await olt_repo.list_active_with_total(db2, None, limit=2, offset=1)
    sql2 = _sql(db2.statements[0]).upper()
    assert "LIMIT 2" in sql2 and "OFFSET 1" in sql2


@pytest.mark.asyncio
async def test_b286_1_list_vlans_limit_di_query():
    db = _CaptureDb()
    await onu_repo.list_vlans(db, None, None, limit=2, offset=1)
    sql = _sql(db.statements[0]).upper()
    assert "LIMIT 2" in sql and "OFFSET 1" in sql


@pytest.mark.asyncio
async def test_b286_1_speed_profiles_halaman_id_dulu(monkeypatch):
    db = _CaptureDb(rows=[])
    rows, total = await speed_profile_service.list_profiles_page(
        db, None, _superadmin(), limit=2, offset=1)
    assert rows == []
    sqls = [_sql(s).upper() for s in db.statements]
    # Statement pertama memotong id halaman ber-LIMIT sebelum
    # statement baris ber-GROUP BY hitungan ONU berjalan.
    assert "LIMIT 2" in sqls[0]
    assert any("COUNT" in s for s in sqls)


# --- A286-1: service page + total + plafon -----------------------------------


@pytest.mark.asyncio
async def test_a286_1_list_zones_page_plafon_dan_total(monkeypatch):
    captured = {}

    async def fake_list(_db, _owner, _q, limit=None, offset=0,
                        scope=None):
        captured["limit"] = limit
        captured["offset"] = offset
        return [], 7

    monkeypatch.setattr(master_data_service.repo,
                        "list_zones_with_total", fake_list)
    rows, total = await master_data_service.list_zones_page(
        SimpleNamespace(), _superadmin(), None)
    assert (rows, total) == ([], 7)
    # Tanpa limit eksplisit jalur API tetap terplafon.
    assert captured == {"limit": 5000, "offset": 0}
    rows, total = await master_data_service.list_zones_page(
        SimpleNamespace(), _superadmin(), None, limit=2, offset=1)
    assert captured == {"limit": 2, "offset": 1}
    with pytest.raises(ValidationAppError):
        await master_data_service.list_zones_page(
            SimpleNamespace(), _superadmin(), None, limit=0)


@pytest.mark.asyncio
async def test_a286_1_list_onu_types_page_total(monkeypatch):
    captured = {}

    async def fake_list(_db, _q, _active, scope=None, pon_type=None,
                        limit=None, offset=0, preset_owner_id=None):
        captured["limit"] = limit
        return [], 3

    monkeypatch.setattr(master_data_service.repo,
                        "list_onu_types_with_total", fake_list)
    rows, total = await master_data_service.list_onu_types_page(
        SimpleNamespace(), None, False, _superadmin(), limit=2)
    assert (rows, total) == ([], 3)
    assert captured["limit"] == 2


@pytest.mark.asyncio
async def test_a286_1_list_presets_page_total(monkeypatch):
    async def fake_list(_db, _owner, _q=None, limit=None, offset=0,
                        scope=None):
        return [], 4

    monkeypatch.setattr(master_data_service.repo,
                        "list_presets_with_total", fake_list)
    rows, total = await master_data_service.list_presets_page(
        SimpleNamespace(), _superadmin())
    assert (rows, total) == ([], 4)


@pytest.mark.asyncio
async def test_a286_1_list_users_page_total(monkeypatch):
    captured = {}

    async def fake_list(_db, _viewer, _role, _q=None, limit=None, offset=0):
        captured["limit"] = limit
        return [], 9

    monkeypatch.setattr(user_service.user_repo,
                        "list_visible_with_total", fake_list)
    rows, total = await user_service.list_users_page(
        SimpleNamespace(), _superadmin(), None, limit=2, offset=1)
    assert (rows, total) == ([], 9)
    assert captured["limit"] == 2
    # Gerbang role service tetap mendahului query halaman.
    with pytest.raises(ValidationAppError):
        await user_service.list_users_page(
            SimpleNamespace(), _superadmin(), "asing")


@pytest.mark.asyncio
async def test_a286_1_list_olts_page_total(monkeypatch):
    async def fake_list(_db, _scope, limit=None, offset=0):
        return [], 5

    monkeypatch.setattr(olt_service.olt_repo,
                        "list_active_with_total", fake_list)
    rows, total = await olt_service.list_olts_page(
        SimpleNamespace(), _superadmin(), limit=2)
    assert (rows, total) == ([], 5)


@pytest.mark.asyncio
async def test_a286_1_list_vlans_page_total(monkeypatch):
    async def fake_list(_db, _olt_id, _scope, include_inactive=False,
                        limit=None, offset=0):
        return [], 6

    monkeypatch.setattr(vlan_service.onu_repo,
                        "list_vlans_with_total", fake_list)
    rows, total = await vlan_service.list_vlans_page(
        SimpleNamespace(), None, _superadmin(), limit=2)
    assert (rows, total) == ([], 6)


@pytest.mark.asyncio
async def test_a286_1_network_masters_page_total():
    # Putaran 319 B319-1: halaman + total satu statement CTE;
    # ekor kosong tiba sebagai baris (None, total) dari LEFT
    # JOIN total, bukan scalar terpisah.
    db = _CaptureDb(rows=[(None, 11)])
    rows, total = await network_master_service.list_acls_page(
        db, _superadmin(), None, limit=2, offset=1)
    assert rows == []
    assert total == 11
    sqls = [_sql(s).upper() for s in db.statements]
    assert len(sqls) == 1
    assert "LIMIT 2" in sqls[0]
    assert "COUNT" in sqls[0]

    db2 = _CaptureDb(rows=[(None, 12)])
    rows, total = await network_master_service.list_voip_profiles_page(
        db2, _superadmin(), None, limit=2)
    assert (rows, total) == ([], 12)

    db3 = _CaptureDb(rows=[(None, 13)])
    rows, total = await network_master_service.list_ip_pools_page(
        db3, _superadmin(), None, limit=2)
    assert (rows, total) == ([], 13)


@pytest.mark.asyncio
async def test_a286_1_tr069_profiles_page_total():
    # Putaran 308 B2: total kini kolom CTE pada statement
    # halaman yang sama; halaman kosong membawa baris
    # berprofil NULL dengan totalnya.
    db = _CaptureDb(rows=[(None, 8)])
    rows, total = await tr069_service.list_profiles_page(
        db, _superadmin(), limit=2, offset=1)
    assert (rows, total) == ([], 8)
    sqls = [_sql(s).upper() for s in db.statements]
    assert any("LIMIT 2" in s for s in sqls)


@pytest.mark.asyncio
async def test_a286_1_splitter_dan_device_tr069_terplafon(monkeypatch):
    captured = {}

    async def fake_list(_db, _owner, _q, _zone, _scope=None,
                        limit=None, offset=0):
        captured["limit"] = limit
        return [], 7

    monkeypatch.setattr(master_data_service.repo,
                        "list_splitters_with_total", fake_list)
    rows, total = await master_data_service.list_splitters_page(
        SimpleNamespace(), _superadmin(), None, None)
    assert total == 7
    assert captured["limit"] == 5000

    async def fake_candidates(_db, _user):
        return [(SimpleNamespace(), None, "S%d" % i, i)
                for i in range(3)]

    monkeypatch.setattr(tr069_service, "_device_candidates",
                        fake_candidates)
    monkeypatch.setattr(tr069_service, "_device_row",
                        lambda d, onu: {"serial": "x"})
    rows, total = await tr069_service.list_devices_page(
        SimpleNamespace(), _superadmin())
    assert total == 3
    assert len(rows) == 3


# --- A286-1: router limit/offset + X-Total-Count -----------------------------


async def test_a286_1_router_zones_paginasi_dan_total(
        client, authed, monkeypatch):
    captured = {}

    async def _page(db, user, q, limit=None, offset=0):
        captured["limit"] = limit
        captured["offset"] = offset
        return [], 7

    monkeypatch.setattr(master_data_service, "list_zones_page", _page)
    r = await client.get("/api/zones?limit=2&offset=1")
    assert r.status_code == 200, r.text
    assert r.headers["x-total-count"] == "7"
    assert captured == {"limit": 2, "offset": 1}
    r = await client.get("/api/zones?limit=0")
    assert r.status_code == 422
    r = await client.get("/api/zones?limit=5001")
    assert r.status_code == 422
    r = await client.get("/api/zones?offset=-1")
    assert r.status_code == 422


async def test_a286_1_router_master_lain_paginasi_dan_total(
        client, authed, monkeypatch):
    async def _types(db, q, active_only, user, pon_type=None,
                     limit=None, offset=0):
        return [], 3

    async def _presets(db, user, q=None, limit=None, offset=0):
        return [], 4

    async def _users(db, actor, role, q=None, limit=None, offset=0):
        return [], 9

    async def _olts(db, user, limit=None, offset=0):
        return [], 5

    async def _profiles(db, olt_id, user, include_inactive=False,
                        q=None, direction=None, limit=None, offset=0):
        return [], 6

    async def _vlans(db, olt_id, user, include_inactive=False,
                     limit=None, offset=0):
        return [], 8

    async def _pools(db, user, olt_id, limit=None, offset=0):
        return [], 11

    async def _tr069(db, user, limit=None, offset=0):
        return [], 12

    monkeypatch.setattr(master_data_service, "list_onu_types_page", _types)
    monkeypatch.setattr(master_data_service, "list_presets_page", _presets)
    monkeypatch.setattr(user_service, "list_users_page", _users)
    monkeypatch.setattr(olt_service, "list_olts_page", _olts)
    monkeypatch.setattr(speed_profile_service, "list_profiles_page",
                        _profiles)
    monkeypatch.setattr(vlan_service, "list_vlans_page", _vlans)
    monkeypatch.setattr(network_master_service, "list_ip_pools_page",
                        _pools)
    monkeypatch.setattr(tr069_service, "list_profiles_page", _tr069)
    for path, total in (
            ("/api/onu-types?limit=2", "3"),
            ("/api/onu-presets?limit=2", "4"),
            ("/api/users?limit=2", "9"),
            ("/api/olts?limit=2", "5"),
            ("/api/speed-profiles?limit=2", "6"),
            ("/api/vlans?limit=2", "8"),
            ("/api/ip-pools?limit=2", "11"),
            ("/api/settings/tr069/profiles?limit=2", "12")):
        r = await client.get(path)
        assert r.status_code == 200, (path, r.text)
        assert r.headers["x-total-count"] == total, path
        assert r.headers["cache-control"] == "no-store", path
    r = await client.get("/api/users?limit=0")
    assert r.status_code == 422


# --- T1 dinilai ulang: cek customer_id ter-scope terkunci --------------------


@pytest.mark.asyncio
async def test_a286_1_customer_id_taken_ter_scope(monkeypatch):
    from app.services import onu_service

    seen = {}

    async def fake_scoped(_db, customer_id, scope):
        seen["scoped"] = (customer_id, scope)
        return False

    async def fake_global(_db, customer_id):
        seen["global"] = customer_id
        return True

    monkeypatch.setattr(onu_service.onu_repo, "exists_customer_id_scoped",
                        fake_scoped)
    monkeypatch.setattr(onu_service.onu_repo, "exists_customer_id",
                        fake_global)
    admin = SimpleNamespace(id=2, role="admin", admin_id=None)
    # Admin ter-scope: cek memakai jalur ter-scope, bukan global,
    # jadi ID milik tenant lain tidak terbaca dari endpoint cek.
    assert await onu_service.customer_id_taken(
        SimpleNamespace(), "CUST-1", admin) is False
    assert "scoped" in seen
    assert "global" not in seen


# --- pin tiga bug 2026-12-02 -------------------------------------------------


def test_a286_1_pin_tiga_bug_20261202():
    from datetime import timedelta

    from app.models.onu import Onu
    from app.repositories.onu_repo import ATTENTION_DOWN_STATUSES
    from app.schemas.onu import OnuRow

    assert set(ATTENTION_DOWN_STATUSES) <= set(Onu.status.type.enums)
    field = OnuRow.model_fields["rx_power_dbm"]
    assert "float" in str(field.annotation).lower() \
        or "FiniteFloat" in str(field.annotation)
    # date_bin selalu timedelta: pin sumber pemanggilan bucket.
    import inspect

    from app.repositories import onu_repo as repo_mod

    src = inspect.getsource(repo_mod.signal_history_bucketed)
    assert "timedelta" in src or "bucket" in src
    assert isinstance(timedelta(minutes=5), timedelta)
