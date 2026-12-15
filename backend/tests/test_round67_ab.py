"""Putaran 67 (rotasi backend A API + B lapisan data).

Fokus audit permukaan A/B yang belum tersentuh putaran 64:

- Filter eksplisit `olt_id`/`onu_id`/`pon_port_id`/`zone_id` pada
  daftar job, log, ONU (daftar + ekspor CSV), pending, dan splitter
  wajib menunjuk baris nyata dalam scope pemanggil. Sebelumnya id
  hantu or milik tenant lain menjawab daftar kosong seolah tidak
  ada data (kelas A1 yang sudah ditutup di daftar VLAN, speed
  profile, master network, dan grafik); kini 404, sesuai aturan
  "di luar cakupan = 404". OLT/ONU ter-soft-delete tetap lolos
  supaya history job/log-nya tetap bisa difilter.
- Route VPN: overlap lintas tunnel, route yang menelan subnet VPN,
  dan 0.0.0.0/0 is rejected di pintu masuk (iroute ganda membuat
  traffic pergi ke MikroTik yang salah tanpa galat); subnet VPN
  baru yang menelan route tunnel juga ditolak.
- Pindah zone splitter: induk beranak di zone lama dan splitter
  yang dirujuk preset ber-zone lama is rejected 409, menjaga invariant
  induk-satu-zone dan pasangan (zone, splitter) preset yang
  ditegakkan semua jalur tulis lain.

Tes DB nyata skip bila Postgres mati (pola test_round64_ab).
"""

import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, text

from app.core.db import SessionLocal, engine
from app.core.exceptions import ConflictError, NotFoundError, ValidationAppError
from app.core.rbac import require_olt_filter, require_olt_filters, scope_olt_ids
from app.models.activity_log import ActivityLog
from app.models.onu_preset import OnuPreset
from app.models.onu_type import OnuType
from app.models.splitter import Splitter
from app.models.user import User
from app.models.zone import Zone
from app.schemas.master_data import SplitterUpdate
from app.services import (
    activity_log_service,
    job_service,
    master_data_service,
    onu_service,
    vpn_service,
)


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


def _superadmin() -> User:
    return User(id=1, username="r67", full_name="R67",
                password_hash="x", role="superadmin")


def _admin() -> User:
    return User(id=7, username="r67a", full_name="R67A",
                password_hash="x", role="admin")


class _FakeDb:
    """DB palsu perekam: scalar/scalars/execute/get dari queue nilai."""

    def __init__(self, *, scalar_values=(), scalars_values=(),
                 execute_rows=(), get_value=None):
        self._scalar_values = list(scalar_values)
        self._scalars_values = list(scalars_values)
        self._execute_rows = list(execute_rows)
        self._get_value = get_value
        self.scalar_stmts = []
        self.scalars_stmts = []
        self.execute_stmts = []
        self.added = []

    async def scalar(self, stmt):
        self.scalar_stmts.append(stmt)
        return self._scalar_values.pop(0) if self._scalar_values else None

    async def scalars(self, stmt):
        self.scalars_stmts.append(stmt)
        return list(self._scalars_values)

    async def execute(self, stmt):
        self.execute_stmts.append(stmt)
        sql = _sql(stmt).lower()
        if "olt_filter_ok" in sql and self._scalar_values:
            # Gerbang filter job putaran 543: keberadaan filter
            # adalah kolom EXISTS di ekor statement halaman;
            # nilai scalar queue adalah keberadaan filter itu.
            value = self._scalar_values.pop(0)
            rows = [(None, 0, value is not None, value is not None)]
        elif "label" in sql and "jobs" not in sql \
                and ("olts" in sql or "onus" in sql) \
                and self._scalar_values:
            # Validasi filter log: execute UNION ALL berlabel;
            # nilai scalar queue adalah keberadaan filter itu.
            value = self._scalar_values.pop(0)
            rows = [] if value is None else [
                ("OLT" if "olts" in sql else "ONU", value)]
        else:
            rows = list(self._execute_rows)

        class _Result:
            def __iter__(self):
                return iter(rows)

            def all(self):
                return list(rows)

            def scalars(self):
                return list(rows)

        return _Result()

    async def get(self, model, ident):
        return self._get_value

    def add(self, obj):
        self.added.append(obj)


def _sql(stmt) -> str:
    return str(stmt.compile(compile_kwargs={"literal_binds": True}))


# --- A: helper require_olt_filter(s) ----------------------------------------

async def test_require_olt_filter_hantu_404():
    with pytest.raises(NotFoundError):
        await require_olt_filter(_FakeDb(scalar_values=[None]), 999, None)


async def test_require_olt_filter_ada_lolos_dan_ter_scope():
    db = _FakeDb(scalar_values=[5])
    await require_olt_filter(db, 5, scope_olt_ids(_admin()))
    sql = _sql(db.scalar_stmts[0])
    # Scope Admin adalah subquery IN, bukan tanpa batasan.
    assert "IN (SELECT" in sql
    # OLT ter-soft-delete tidak disaring: history job/log-nya tetap
    # bisa difilter (daftar tanpa filter pun menampilkannya).
    assert "deleted_at" not in sql


async def test_require_olt_filters_sebut_id_hilang():
    db = _FakeDb(scalars_values=[3])
    with pytest.raises(NotFoundError, match="OLT 9"):
        await require_olt_filters(db, [9, 3], None)
    await require_olt_filters(_FakeDb(scalars_values=[3, 9]), [9, 3], None)
    kosong = _FakeDb()
    await require_olt_filters(kosong, [], None)
    assert kosong.scalars_stmts == []  # tanpa filter = tanpa query


# --- A: daftar job -----------------------------------------------------------

async def test_jobs_olt_hantu_404_satu_statement():
    db = _FakeDb(scalar_values=[None])
    with pytest.raises(NotFoundError):
        await job_service.list_jobs_with_total(db, None, olt_id=999)
    # Satu execute: gerbang EXISTS ikut statement halaman
    # (putaran 543), bukan probe validasi terpisah.
    assert len(db.execute_stmts) == 1
    sql = _sql(db.execute_stmts[0]).lower()
    assert "exists" in sql and "jobs" in sql


async def test_jobs_onu_hantu_404():
    db = _FakeDb(scalar_values=[None])
    with pytest.raises(NotFoundError, match="ONU"):
        await job_service.list_jobs_with_total(db, None, onu_id=999)
    assert len(db.execute_stmts) == 1
    sql = _sql(db.execute_stmts[0]).lower()
    assert "exists" in sql and "jobs" in sql


async def test_jobs_filter_sah_tetap_jalan():
    db = _FakeDb(scalar_values=[5], execute_rows=[])
    jobs, total = await job_service.list_jobs_with_total(
        db, None, olt_id=5, limit=2, offset=0)
    assert (jobs, total) == ([], 0)
    # Gerbang + halaman satu statement (putaran 543).
    assert len(db.execute_stmts) == 1


# --- A: daftar log -----------------------------------------------------------

async def test_logs_olt_hantu_404(monkeypatch):
    async def fake_search(*_a, **_k):
        raise AssertionError("repo search is not boleh jalan")

    monkeypatch.setattr(activity_log_service.activity_log_repo,
                        "search", fake_search)
    with pytest.raises(NotFoundError):
        await activity_log_service.search_logs(
            _FakeDb(scalar_values=[None]), _superadmin(), q=None,
            olt_id=999, user_id=None, category=None, since=None,
            until=None, page=1, size=50)


async def test_logs_olt_sah_tetap_jalan(monkeypatch):
    async def fake_search(db, scope, **kwargs):
        assert kwargs["olt_id"] == 5
        return [], 0

    monkeypatch.setattr(activity_log_service.activity_log_repo,
                        "search", fake_search)
    page = await activity_log_service.search_logs(
        _FakeDb(scalar_values=[5]), _superadmin(), q=None, olt_id=5,
        user_id=None, category=None, since=None, until=None,
        page=1, size=50)
    assert page.total == 0


# --- A: pencarian ONU + ekspor ----------------------------------------------

async def test_search_onus_olt_hantu_404():
    db = _FakeDb(scalars_values=[])
    with pytest.raises(NotFoundError, match="OLT 999"):
        await onu_service.search_onus(
            db, _superadmin(), q=None, sort="serial", page=1, size=10,
            olt_ids=[999])


async def test_search_onus_pon_hantu_404():
    db = _FakeDb(scalar_values=[None])
    with pytest.raises(NotFoundError, match="PON"):
        await onu_service.search_onus(
            db, _superadmin(), q=None, sort="serial", page=1, size=10,
            pon_port_id=999)


async def test_search_onus_filter_sah_tetap_jalan(monkeypatch):
    async def fake_search(db, scope, **kwargs):
        return [], 0

    monkeypatch.setattr(onu_service.onu_repo, "search", fake_search)
    # Validasi keberadaan filter kini satu UNION ALL berlabel
    # (putaran 108): baris temuannya ("OLT", 5) dan ("PON", 7).
    db = _FakeDb(execute_rows=[("OLT", 5), ("PON", 7)])
    rows, total = await onu_service.search_onus(
        db, _superadmin(), q=None, sort="serial", page=1, size=10,
        olt_ids=[5], pon_port_id=7)
    assert (rows, total) == ([], 0)


async def test_export_olt_hantu_404_sebelum_stream(monkeypatch):
    def fake_stream(*_a, **_k):
        raise AssertionError("stream ekspor is not boleh dibuka")

    monkeypatch.setattr(onu_service.onu_repo, "search_export", fake_stream)
    with pytest.raises(NotFoundError):
        await onu_service.open_csv_export(
            _FakeDb(scalars_values=[]), _superadmin(), q=None,
            pon_port_id=None, state=None, sort="serial", olt_ids=[999])


# --- A: pending ---------------------------------------------------------------

async def test_pending_olt_hantu_404():
    with pytest.raises(NotFoundError):
        await onu_service.list_pending_with_total(
            _FakeDb(scalar_values=[None]), 999, _superadmin())
    with pytest.raises(NotFoundError):
        await onu_service.count_pending(
            _FakeDb(scalar_values=[None]), 999, _superadmin())


# --- A: daftar splitter per zone ---------------------------------------------

# Putusan gerbang zone kini kolom EXISTS zone_filter_ok pada
# statement halaman (putaran 550), bukan probe db.get terpisah:
# baris pembawa total bergerbang False adalah zone hantu/di
# luar scope pemilik yang sama seperti probe lama.
async def test_splitters_zone_hantu_404():
    with pytest.raises(NotFoundError):
        (await master_data_service.list_splitters_page(
            _FakeDb(execute_rows=[(None, None, None, 0, 0, False)]),
            _superadmin(), None, 999))[0]


async def test_splitters_zone_tenant_lain_404():
    with pytest.raises(NotFoundError):
        (await master_data_service.list_splitters_page(
            _FakeDb(execute_rows=[(None, None, None, 0, 0, False)]),
            _admin(), None, 4))[0]


async def test_splitters_zone_sah_tetap_jalan():
    db = _FakeDb(execute_rows=[(None, None, None, 0, 0, True)])
    assert (await master_data_service.list_splitters_page(
        db, _superadmin(), None, 4))[0] == []


# --- A: route VPN tumpang tindih ----------------------------------------------

def _vpn_db() -> _FakeDb:
    return _FakeDb(execute_rows=[
        (1, "mikrotik-1", ["10.10.0.0/24"]),
        (2, "mikrotik-2", ["10.20.0.0/24", "bukan-cidr"]),
    ])


async def test_vpn_route_overlap_tunnel_lain_409():
    with pytest.raises(ConflictError, match="mikrotik-1"):
        await vpn_service._check_route_overlaps(_vpn_db(), ["10.10.0.128/25"])


async def test_vpn_route_menelan_subnet_vpn_422():
    with pytest.raises(ValidationAppError, match="VPN subnet"):
        await vpn_service._check_route_overlaps(_vpn_db(), ["10.198.198.0/25"])


async def test_vpn_route_default_ditolak():
    with pytest.raises(ValidationAppError, match="0.0.0.0/0"):
        await vpn_service._check_route_overlaps(_vpn_db(), ["0.0.0.0/0"])


async def test_vpn_route_bersih_dan_milik_sendiri_lolos():
    await vpn_service._check_route_overlaps(_vpn_db(), ["10.30.0.0/24"])
    # Route tunnel sendiri tidak bertabrakan dengan dirinya saat update.
    await vpn_service._check_route_overlaps(
        _vpn_db(), ["10.10.0.0/24"], exclude_tunnel_id=1)


async def test_vpn_subnet_baru_menelan_route_ditolak():
    # check_subnet_against_routes memilih (username, routes) saja.
    db = _FakeDb(execute_rows=[
        ("mikrotik-1", ["10.10.0.0/24"]),
        ("mikrotik-2", ["10.20.0.0/24"]),
    ])
    with pytest.raises(ValidationAppError, match="mikrotik-2"):
        await vpn_service.check_subnet_against_routes(db, "10.20.0.0/24")
    await vpn_service.check_subnet_against_routes(db, "10.99.0.0/24")


async def test_vpn_create_overlap_tanpa_efek_samping(monkeypatch):
    async def boom(db, routes, *, exclude_tunnel_id=None):
        raise ConflictError("tumpang tindih")

    monkeypatch.setattr(vpn_service, "_check_route_overlaps", boom)
    db = _FakeDb(scalar_values=[None])
    with pytest.raises(ConflictError):
        await vpn_service.create_tunnel(
            db, {"username": "mikrotik-3", "password": "rahasia1",
                 "routes": ["10.10.0.0/24"]}, _superadmin())
    assert db.added == []  # baris tunnel tidak pernah dibuat


async def test_vpn_update_overlap_tanpa_mutasi(monkeypatch):
    async def boom(db, routes, *, exclude_tunnel_id=None):
        raise ConflictError("tumpang tindih")

    monkeypatch.setattr(vpn_service, "_check_route_overlaps", boom)
    tunnel = SimpleNamespace(id=1, username="mikrotik-1", routes=[],
                             password_enc="lama", status="disconnected",
                             tunnel_ip=None)
    db = _FakeDb(get_value=tunnel)
    with pytest.raises(ConflictError):
        await vpn_service.update_tunnel(
            db, 1, {"routes": ["10.10.0.0/24"], "password": "baru12345"},
            _superadmin())
    assert tunnel.password_enc == "lama"
    assert tunnel.routes == []


# --- B: pindah zone splitter (DB nyata) ----------------------------------------

@pytest.mark.asyncio
async def test_pindah_zone_splitter_beranak_dan_berpreset_ditolak():
    if not await _db_up():
        pytest.skip("Postgres is not terjangkau")
    tag = uuid.uuid4().hex[:8]
    async with SessionLocal() as db:
        user = User(username=f"r67_{tag}", full_name=tag,
                    password_hash="x", role="superadmin")
        db.add(user)
        await db.flush()
        zone_a = Zone(owner_id=user.id, name=f"r67a-{tag}")
        zone_b = Zone(owner_id=user.id, name=f"r67b-{tag}")
        db.add_all([zone_a, zone_b])
        await db.flush()
        odc = Splitter(name=f"ODC-{tag}", type="odc", zone_id=zone_a.id)
        db.add(odc)
        await db.flush()
        anak = Splitter(name=f"ODP-ANAK-{tag}", type="odp",
                        zone_id=zone_a.id, parent_id=odc.id)
        lepas = Splitter(name=f"ODP-LEPAS-{tag}", type="odp",
                         zone_id=zone_a.id)
        bebas = Splitter(name=f"ODP-BEBAS-{tag}", type="odp",
                         zone_id=zone_a.id)
        db.add_all([anak, lepas, bebas])
        await db.flush()
        tipe = OnuType(name=f"R67-{tag}")
        db.add(tipe)
        await db.flush()
        preset = OnuPreset(owner_id=user.id, name=f"preset-{tag}",
                           onu_type_id=tipe.id, zone_id=zone_a.id,
                           splitter_id=lepas.id)
        db.add(preset)
        await db.commit()
        ids = (user.id, zone_a.id, zone_b.id, odc.id, anak.id,
               lepas.id, bebas.id, tipe.id, preset.id)
    user_id, zone_a_id, zone_b_id, odc_id, _anak_id, lepas_id, bebas_id, \
        tipe_id, preset_id = ids
    try:
        async with SessionLocal() as db:
            # Objek lepas: rollback sesudah penolakan pertama
            # mengedaluarsakan objek sesi, dan owner_scope_id membaca
            # role secara sinkron (lazy-load async meledak).
            user = User(id=user_id, username=f"r67_{tag}", full_name=tag,
                        password_hash="x", role="superadmin")
            # Induk beranak di zone lama: pindah zone ditolak.
            with pytest.raises(ConflictError, match="descendants"):
                await master_data_service.update_splitter(
                    db, odc_id, SplitterUpdate(zone_id=zone_b_id), user)
            await db.rollback()
            # Splitter dirujuk preset ber-zone lama: ditolak.
            with pytest.raises(ConflictError, match="preset"):
                await master_data_service.update_splitter(
                    db, lepas_id, SplitterUpdate(zone_id=zone_b_id), user)
            await db.rollback()
            # Splitter bebas: pindah zone sah dan terbaca kembali.
            hasil = await master_data_service.update_splitter(
                db, bebas_id, SplitterUpdate(zone_id=zone_b_id), user)
            assert hasil.zone_id == zone_b_id
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(ActivityLog).where(
                ActivityLog.user_id == user_id))
            await db.execute(delete(OnuPreset).where(
                OnuPreset.id == preset_id))
            await db.execute(delete(Splitter).where(
                Splitter.zone_id.in_([zone_a_id, zone_b_id])))
            await db.execute(delete(Zone).where(
                Zone.id.in_([zone_a_id, zone_b_id])))
            await db.execute(delete(OnuType).where(OnuType.id == tipe_id))
            await db.execute(delete(User).where(User.id == user_id))
            await db.commit()
