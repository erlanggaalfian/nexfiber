"""Putaran 274 (rotasi A API + B lapisan data).

A274-1: koordinat dan insertion_loss_db melebihi skala kolom
Numeric-nya dibulatkan Postgres diam-diam; server kini menolak
desimal berlebih dengan 422 alih-alih menjawab sukses atas nilai
yang berubah.

A274-2: preset milik Superadmin tidak terhitung penjaga
hapus/ganti nama Speed Profile dan VLAN per-OLT (himpunan
pemilik preset hanya pemilik OLT + penerima akses), padahal
validasi preset Superadmin sah merujuk master per-OLT mana pun.

A274-3: rujukan preset (tipe ONU, splitter) dan Speed Profile
(VLAN) dibaca tanpa kunci FOR SHARE sehingga balapan
nonaktif/pindah zone/ubah tipe melahirkan rujukan tidak
koheren; profil juga bisa merujuk VLAN management.

A274-4: change_password tanpa kunci baris user bisa membatalkan
reset kata sandi manager secara diam-diam.

B274-1: fallback get_pending tanpa tiebreaker id memilih baris
pending warisan secara nondeterministik.

B274-2: konsistensi OLT/PON induk-turunan splitter tidak
ditegakkan dua arah.

B274-3: update_ip_pool tanpa kunci baris membiarkan PATCH CIDR
dan PATCH gateway bersamaan melanggar gateway-di-dalam-CIDR.

A274-5: aksi massal destruktif (bulk delete/reboot/set_state
nonaktif), shutdown PON, dan replace ONU tidak punya gerbang
confirm server seperti reboot massal PON dan aksi TR-069
destruktif; dialog UI adalah satu-satunya penahan.

A274-6: body JSON pada rute POST tanpa parameter body
diabaikan FastAPI diam-diam, sehingga permintaan berbentuk
salah tampak berhasil persis seperti permintaan sah.

A274-7: OltCardOut mengoersi int longgar sehingga kartu
JSONB korup (slot bool, port_count raksasa) lolos sanitasi
_cards_out menjadi kartu karangan.

B274-4: predikat sibuk-tulis klaim dan probe zombie timeout
tidak punya indeks penutup; keadaan "device tidak sibuk"
memindai riwayat job per OLT.

B274-5: genieacs_device_id aktif tidak unik dan penulis
binding tidak memeriksa pemegang aktif lain, sehingga satu
device bisa terikat ke dua ONU aktif lintas OLT.

B274-6: unconfigured_onus belum punya FK gabungan
(pon_port_id, olt_id) seperti onus dan splitters.

B274-7: engine DB tanpa pool_pre_ping/pool_recycle membuat
koneksi pool basi sesudah restart Postgres menjawab
OperationalError pada pemakaian pertama.
"""

from decimal import Decimal

import pytest
from pydantic import ValidationError

from app.core.exceptions import ValidationAppError
from app.schemas.base import check_coordinate_pair
from app.schemas.master_data import SplitterCreate, ZoneCreate
from app.schemas.onu import OnuInfoBody
from app.services.master_data_service import _validate_splitter_text_values


# --- A274-1: koordinat > 6 desimal -------------------------------------

def test_coordinate_seven_decimals_rejected():
    with pytest.raises(ValueError, match="6 decimal places"):
        check_coordinate_pair(-7.1234567, 110.1234567)


def test_coordinate_seven_decimals_latitude_only_rejected():
    with pytest.raises(ValueError, match="Latitude"):
        check_coordinate_pair(-7.1234567, 110.4)


def test_coordinate_six_decimals_accepted():
    check_coordinate_pair(-7.123456, 110.123456)
    check_coordinate_pair(Decimal("-7.123456"), Decimal("110.123456"))
    check_coordinate_pair(-7.8, 110.4)
    check_coordinate_pair(0.000001, -0.000001)
    check_coordinate_pair(90, 180)
    check_coordinate_pair(None, None)


def test_coordinate_tiny_seventh_decimal_rejected():
    # 1e-7 punya 7 desimal: Numeric(9,6) menyimpannya 0.000000.
    with pytest.raises(ValueError, match="6 decimal places"):
        check_coordinate_pair(0.0000001, 110.4)


def test_coordinate_decimal_input_seven_places_rejected():
    with pytest.raises(ValueError, match="6 decimal places"):
        check_coordinate_pair(Decimal("-7.1234567"), Decimal("110.4"))


def test_zone_create_seven_decimal_coordinate_rejected():
    with pytest.raises(ValidationError):
        ZoneCreate(name="Zona Uji", latitude=-7.1234567,
                   longitude=110.1234567)


def test_zone_create_six_decimal_coordinate_accepted():
    body = ZoneCreate(name="Zona Uji", latitude=-7.123456,
                      longitude=110.123456)
    assert body.latitude == -7.123456


def test_onu_info_patch_seven_decimals_rejected_at_service_gate():
    # Skema PATCH menilai pasangan di service (keadaan akhir);
    # definisi tunggalnya menolak desimal ketujuh.
    body = OnuInfoBody(latitude=-7.1234567, longitude=110.4)
    with pytest.raises(ValueError, match="6 decimal places"):
        check_coordinate_pair(body.latitude, body.longitude)


def test_splitter_create_seven_decimals_rejected():
    with pytest.raises(ValidationError):
        SplitterCreate(name="ODP Uji", type="odp", ratio="1:8",
                       zone_id=1, latitude=-7.1234567, longitude=110.4)


# --- A274-1: insertion_loss_db > 2 desimal ------------------------------

def test_insertion_loss_three_decimals_rejected():
    values = {"insertion_loss_db": 17.555}
    with pytest.raises(ValidationAppError, match="2 decimal places"):
        _validate_splitter_text_values(values)


def test_insertion_loss_two_decimals_accepted():
    for raw in (17.55, 17.5, 17, 0, 0.01, 99.0, Decimal("3.25")):
        values = {"insertion_loss_db": raw}
        _validate_splitter_text_values(values)
        assert values["insertion_loss_db"] == float(raw)


def test_insertion_loss_out_of_range_still_rejected_first():
    with pytest.raises(ValidationAppError, match="0-99"):
        _validate_splitter_text_values({"insertion_loss_db": 100.001})


# --- B274-1: fallback get_pending deterministik --------------------------

class _EmptyResult:
    def scalars(self):
        return self

    def first(self):
        return None


class _PendingFakeDb:
    """execute() menangkap satu statement eksak-dulu untuk
    dinilai urutannya (putaran 312 E: jalur scalar persis +
    fallback terpisah digabung satu statement)."""

    def __init__(self):
        self.statements = []

    async def execute(self, stmt):
        self.statements.append(stmt)
        return _EmptyResult()


@pytest.mark.asyncio
async def test_get_pending_fallback_orders_by_id_tiebreaker():
    from app.repositories.onu_repo import get_pending

    db = _PendingFakeDb()
    assert await get_pending(db, 7, "hwtc123") is None
    assert len(db.statements) == 1
    sql = str(db.statements[-1].compile(
        compile_kwargs={"literal_binds": True})).upper()
    # Eksak dulu, lalu last_seen_at/id DESC: tanpa baris eksak
    # fallback huruf memilih baris termuda deterministik.
    assert "UNCONFIGURED_ONUS.LAST_SEEN_AT DESC, " \
        "UNCONFIGURED_ONUS.ID DESC" in sql
    assert "CASE WHEN (UNCONFIGURED_ONUS.SERIAL_NUMBER = " \
        "'HWTC123') THEN 1 ELSE 0 END DESC" in sql


@pytest.mark.asyncio
async def test_get_pending_exact_match_short_circuits():
    from app.repositories.onu_repo import get_pending

    class _HitDb:
        def __init__(self):
            self.statements = []

        async def execute(self, stmt):
            self.statements.append(stmt)

            class _Result:
                def scalars(self):
                    return self

                def first(self):
                    return "row"

            return _Result()

    db = _HitDb()
    assert await get_pending(db, 7, "HWTC123") == "row"
    # Satu statement saja: tidak ada probe fallback kedua.
    assert len(db.statements) == 1


# --- A274-2: preset Superadmin terhitung penjaga master per-OLT ----------

def test_preset_owner_stmt_includes_superadmins():
    from sqlalchemy.dialects import postgresql

    from app.core.rbac import olt_preset_owner_ids_stmt

    sql = str(olt_preset_owner_ids_stmt(7).compile(
        dialect=postgresql.dialect(),
        compile_kwargs={"literal_binds": True})).lower()
    assert "users" in sql and "superadmin" in sql
    assert "olt_access" in sql and "olts" in sql


@pytest.mark.asyncio
async def test_preset_refs_counts_superadmin_preset(monkeypatch):
    """_preset_refs atas profil per-OLT: preset milik Superadmin
    (id 99) yang merujuk nama profil harus terhitung. Fake
    scalars meniru UNION nyata: id Superadmin hanya masuk
    himpunan bila statement-nya memuat cabang superadmin."""
    from types import SimpleNamespace

    from app.services import speed_profile_service as sp_svc

    profile = SimpleNamespace(id=5, direction="download", olt_id=7,
                              name="10M")
    presets = [
        SimpleNamespace(id=1, owner_id=2, download_profile="10M",
                        upload_profile=None),
        SimpleNamespace(id=2, owner_id=99, download_profile="10M",
                        upload_profile=None),
        SimpleNamespace(id=3, owner_id=55, download_profile="10M",
                        upload_profile=None),
    ]

    class _Db:
        async def scalars(self, stmt):
            sql = str(stmt.compile(
                compile_kwargs={"literal_binds": True})).lower()
            owners = {2}
            if "superadmin" in sql:
                owners.add(99)
            return owners

        async def execute(self, stmt):
            sql = str(stmt.compile(
                compile_kwargs={"literal_binds": True}))
            assert "99" in sql or "superadmin" in sql.lower() \
                or "owner_id IN" in sql
            # Tiru saringan owner_id IN (...) dari statement nyata:
            # hanya preset pemilik dalam himpunan owners yang
            # kembali, dinilai dari literal yang terkompilasi.
            chosen = [p for p in presets
                      if f"owner_id IN" not in sql
                      or str(p.owner_id) in sql.split("owner_id IN")[-1]]
            return SimpleNamespace(scalars=lambda: chosen)

    refs = await sp_svc._preset_refs(_Db(), profile, "10M")
    assert {p.id for p in refs} == {1, 2}


# --- A274-3: kunci FOR SHARE rujukan preset dan profil -------------------

def _pg_sql(stmt) -> str:
    from sqlalchemy.dialects import postgresql

    return str(stmt.compile(dialect=postgresql.dialect(),
                            compile_kwargs={"literal_binds": True})).upper()


@pytest.mark.asyncio
async def test_preset_refs_locks_onu_type_for_share(monkeypatch):
    from types import SimpleNamespace

    from app.schemas.master_data import OnuPresetCreate
    from app.services import master_data_service as md

    statements = []

    class _Db:
        async def scalar(self, stmt):
            statements.append(stmt)
            return SimpleNamespace(id=3, is_active=True)

        async def get(self, model, pk):  # jalur lama
            statements.append(("get", model, pk))
            return SimpleNamespace(id=3, is_active=True)

        async def execute(self, stmt):
            statements.append(stmt)
            return SimpleNamespace(
                scalars=lambda: SimpleNamespace(all=lambda: []))

    body = OnuPresetCreate(name="Preset Uji", onu_type_id=3)
    user = SimpleNamespace(id=1, role="superadmin", admin_id=None)
    await md._validate_preset_refs(_Db(), body, user)
    locked = [s for s in statements
              if not isinstance(s, tuple) and "FOR SHARE" in _pg_sql(s)]
    assert locked, "baris tipe ONU harus dikunci FOR SHARE"
    assert "ONU_TYPES" in _pg_sql(locked[0])


@pytest.mark.asyncio
async def test_preset_refs_splitter_zone_revalidated_from_locked_row(monkeypatch):
    from types import SimpleNamespace

    from app.schemas.master_data import OnuPresetCreate
    from app.services import master_data_service as md

    async def fake_zone_for_write(_db, _zone_id, _user):
        return None

    async def fake_get_splitter_row(_db, _sid, _owner, _scope):
        # Potret sebelum pindah zone: splitter masih zone 5.
        return (SimpleNamespace(id=9, name="ODP-1", zone_id=5),)

    monkeypatch.setattr(md, "_zone_for_write", fake_zone_for_write)
    monkeypatch.setattr(md.repo, "get_splitter_row", fake_get_splitter_row)

    class _Db:
        async def scalar(self, stmt):
            sql = _pg_sql(stmt)
            if "ONU_TYPES" in sql:
                return SimpleNamespace(id=3, is_active=True)
            if "SPLITTERS" in sql and "FOR SHARE" in sql:
                # Baris terkunci: zone sudah berpindah ke 6.
                return 6
            return None

        async def get(self, model, pk):
            return SimpleNamespace(id=3, is_active=True)

        async def execute(self, stmt):
            return SimpleNamespace(
                scalars=lambda: SimpleNamespace(all=lambda: []))

    body = OnuPresetCreate(name="Preset Uji", onu_type_id=3,
                           zone_id=5, splitter_id=9)
    user = SimpleNamespace(id=1, role="superadmin", admin_id=None)
    with pytest.raises(ValidationAppError, match="different zone"):
        await md._validate_preset_refs(_Db(), body, user)


@pytest.mark.asyncio
async def test_profile_refs_rejects_management_vlan_and_locks():
    from types import SimpleNamespace

    from app.services import speed_profile_service as sp_svc

    statements = []

    class _Db:
        async def scalar(self, stmt):
            statements.append(stmt)
            return SimpleNamespace(id=4, olt_id=None, is_active=True,
                                   type="management", vlan_id=100)

        async def get(self, model, pk):  # jalur lama
            statements.append(("get", model, pk))
            return SimpleNamespace(id=4, olt_id=None, is_active=True,
                                   type="management", vlan_id=100)

    user = SimpleNamespace(id=1, role="superadmin", admin_id=None)
    with pytest.raises(ValidationAppError, match="management VLAN"):
        await sp_svc._check_refs(_Db(), None, 4, user)
    locked = [s for s in statements
              if not isinstance(s, tuple) and "FOR SHARE" in _pg_sql(s)]
    assert locked and "VLANS" in _pg_sql(locked[0])


@pytest.mark.asyncio
async def test_profile_refs_service_vlan_accepted():
    from types import SimpleNamespace

    from app.services import speed_profile_service as sp_svc

    class _Db:
        async def scalar(self, stmt):
            return SimpleNamespace(id=4, olt_id=None, is_active=True,
                                   type="internet", vlan_id=100)

    user = SimpleNamespace(id=1, role="superadmin", admin_id=None)
    await sp_svc._check_refs(_Db(), None, 4, user)


# --- B274-2: konsistensi OLT/PON induk-turunan splitter ------------------

def _splitter274(sid, *, type="odp", zone_id=5, parent_id=None,
                 olt_id=None, pon_port_id=None):
    from types import SimpleNamespace

    return SimpleNamespace(id=sid, name=f"S{sid}", type=type,
                           zone_id=zone_id, parent_id=parent_id,
                           olt_id=olt_id, pon_port_id=pon_port_id)


class _SplitterFakeDb:
    """scalar() menjawab cek turunan; get() menjawab PonPort dan
    rantai induk; execute() tidak dipakai di jalur non-PG."""

    def __init__(self, child_conflict=None):
        self.child_conflict = child_conflict
        self.statements = []

    async def scalar(self, stmt):
        self.statements.append(stmt)
        if "pon_ports" in str(stmt):
            # Bacaan olt_id PON saja (putaran 595).
            pk = next(iter(stmt.compile().params.values()))
            return 2 if pk == 20 else 1
        return self.child_conflict

    async def get(self, model, pk):
        from types import SimpleNamespace

        # PON 10/11 milik OLT 1, PON 20 milik OLT 2.
        return SimpleNamespace(id=pk, olt_id=2 if pk == 20 else 1,
                               parent_id=None)

    async def execute(self, stmt):  # pragma: no cover - non-PG
        raise AssertionError("kunci PG tidak boleh jalan di fake")


@pytest.fixture
def _splitter_refs_fakes(monkeypatch):
    from app.services import master_data_service as md

    async def fake_zone_for_write(_db, _zone_id, _user):
        return None

    async def fake_exists_active(_db, _olt_id, _scope):
        return True

    parent = _splitter274(1, type="odc", olt_id=1, pon_port_id=10)

    async def fake_get_splitter_row(_db, sid, _owner, _scope):
        return (parent,) if sid == 1 else None

    monkeypatch.setattr(md, "_zone_for_write", fake_zone_for_write)
    monkeypatch.setattr(md.olt_repo, "exists_active", fake_exists_active)
    # Putaran 298: cek OLT jalur tulis splitter memakai
    # exists_active_share (FOR SHARE); fake yang sama menjawabnya.
    monkeypatch.setattr(md.olt_repo, "exists_active_share",
                        fake_exists_active)
    monkeypatch.setattr(md.repo, "get_splitter_row", fake_get_splitter_row)
    return md


def _manager274():
    from types import SimpleNamespace

    return SimpleNamespace(id=2, role="admin", admin_id=None)


@pytest.mark.asyncio
async def test_splitter_child_other_olt_than_parent_rejected(
        _splitter_refs_fakes):
    md = _splitter_refs_fakes
    with pytest.raises(ValidationAppError, match="different OLT"):
        await md._check_refs(
            _SplitterFakeDb(),
            {"zone_id": 5, "parent_id": 1, "olt_id": 2, "pon_port_id": 20},
            _manager274(), None)


@pytest.mark.asyncio
async def test_splitter_child_other_pon_than_parent_rejected(
        _splitter_refs_fakes):
    md = _splitter_refs_fakes
    with pytest.raises(ValidationAppError, match="different PON"):
        await md._check_refs(
            _SplitterFakeDb(),
            {"zone_id": 5, "parent_id": 1, "olt_id": 1, "pon_port_id": 11},
            _manager274(), None)


@pytest.mark.asyncio
async def test_splitter_child_same_olt_pon_as_parent_accepted(
        _splitter_refs_fakes):
    md = _splitter_refs_fakes
    await md._check_refs(
        _SplitterFakeDb(),
        {"zone_id": 5, "parent_id": 1, "olt_id": 1, "pon_port_id": 10},
        _manager274(), None)


@pytest.mark.asyncio
async def test_splitter_child_unbound_accepted(_splitter_refs_fakes):
    md = _splitter_refs_fakes
    await md._check_refs(
        _SplitterFakeDb(),
        {"zone_id": 5, "parent_id": 1},
        _manager274(), None)


@pytest.mark.asyncio
async def test_splitter_patch_olt_only_revalidates_parent(
        _splitter_refs_fakes):
    md = _splitter_refs_fakes
    current = _splitter274(9, parent_id=1, olt_id=1, pon_port_id=10)
    with pytest.raises(ValidationAppError, match="different OLT"):
        await md._check_refs(
            _SplitterFakeDb(), {"olt_id": 2}, _manager274(), 9,
            current=current)


@pytest.mark.asyncio
async def test_splitter_parent_olt_move_blocked_by_bound_child(
        _splitter_refs_fakes):
    from app.core.exceptions import ConflictError

    md = _splitter_refs_fakes
    current = _splitter274(1, type="odc", olt_id=1, pon_port_id=10)
    db = _SplitterFakeDb(child_conflict=9)
    with pytest.raises(ConflictError, match="descendants bound"):
        await md._check_refs(
            db, {"olt_id": 2, "pon_port_id": 20}, _manager274(), 1,
            current=current)
    sql = _pg_sql(db.statements[-1])
    assert "PARENT_ID" in sql and "OLT_ID" in sql


@pytest.mark.asyncio
async def test_splitter_parent_olt_move_without_child_conflict_ok(
        _splitter_refs_fakes):
    md = _splitter_refs_fakes
    current = _splitter274(1, type="odc", olt_id=1, pon_port_id=10)
    await md._check_refs(
        _SplitterFakeDb(child_conflict=None),
        {"olt_id": 1, "pon_port_id": 10}, _manager274(), 1,
        current=current)


# --- B274-3: update_ip_pool mengunci baris sebelum menilai akhir ---------

@pytest.mark.asyncio
async def test_update_ip_pool_gateway_revalidated_against_locked_cidr(monkeypatch):
    from types import SimpleNamespace

    from app.schemas.network_masters import IpPoolPatch
    from app.services import network_master_service as svc

    async def fake_log(*_a, **_k):
        return None

    async def fake_used(_db, _pool, _user):
        return set()

    monkeypatch.setattr(svc, "log_activity", fake_log)
    monkeypatch.setattr(svc, "_used_ips", fake_used)

    stale = SimpleNamespace(id=3, name="WAN-A", cidr="10.0.0.0/24",
                            kind="wan", olt_id=None, gateway="10.0.0.1",
                            note=None)
    locked = SimpleNamespace(id=3, name="WAN-A", cidr="10.0.0.0/25",
                             kind="wan", olt_id=None, gateway="10.0.0.1",
                             note=None)
    statements = []

    class _Db:
        bind = SimpleNamespace(
            dialect=SimpleNamespace(name="postgresql"))

        async def scalar(self, stmt):
            statements.append(stmt)
            return locked

        async def get(self, model, pk):  # jalur lama: potret basi
            return stale

        async def execute(self, stmt, params=None):
            return SimpleNamespace(
                scalars=lambda: SimpleNamespace(all=lambda: []))

        async def flush(self):
            return None

        async def commit(self):
            return None

        async def rollback(self):
            return None

    user = SimpleNamespace(id=1, role="superadmin", admin_id=None)
    with pytest.raises(ValidationAppError):
        await svc.update_ip_pool(
            _Db(), 3, IpPoolPatch(gateway="10.0.0.200"), user)
    assert statements and "FOR UPDATE" in _pg_sql(statements[0])


# --- A274-4: change_password mengunci baris user -------------------------

@pytest.mark.asyncio
async def test_change_password_verifies_against_locked_hash(monkeypatch):
    from types import SimpleNamespace

    from app.core.exceptions import UnauthorizedError
    from app.core.security import hash_password, verify_password
    from app.services import auth_service

    auth_service._fails.clear()

    async def noop(*_a, **_k):
        return None

    monkeypatch.setattr(auth_service, "_log_change_password_failure", noop)
    monkeypatch.setattr(auth_service, "log_activity", noop)

    stale_user = SimpleNamespace(
        id=7, username="budi", password_hash=hash_password("lama-12345"),
        must_change_password=True)
    # Baris terkunci: manager sudah me-reset kata sandi.
    locked_user = SimpleNamespace(
        id=7, username="budi", password_hash=hash_password("sementara-9"),
        must_change_password=True, deleted_at=None, is_active=True)
    statements = []

    class _Db:
        bind = SimpleNamespace(
            dialect=SimpleNamespace(name="postgresql"))

        async def scalar(self, stmt):
            statements.append(stmt)
            return locked_user

        async def commit(self):
            return None

    with pytest.raises(UnauthorizedError):
        await auth_service.change_password(
            _Db(), stale_user, "lama-12345", "baru-beda-678", ip="10.0.0.1")
    # Kata sandi sementara manager tidak tertimpa.
    assert verify_password("sementara-9", locked_user.password_hash)
    assert statements and "FOR UPDATE" in _pg_sql(statements[0])
    auth_service._fails.clear()


@pytest.mark.asyncio
async def test_change_password_with_locked_current_password_works(monkeypatch):
    from types import SimpleNamespace

    from app.core.security import hash_password, verify_password
    from app.services import auth_service

    auth_service._fails.clear()

    async def noop(*_a, **_k):
        return None

    monkeypatch.setattr(auth_service, "_log_change_password_failure", noop)
    monkeypatch.setattr(auth_service, "log_activity", noop)

    locked_user = SimpleNamespace(
        id=7, username="budi", password_hash=hash_password("lama-12345"),
        must_change_password=True, deleted_at=None, is_active=True)
    stale_user = SimpleNamespace(
        id=7, username="budi", password_hash=hash_password("lama-12345"),
        must_change_password=True)

    class _Db:
        bind = SimpleNamespace(
            dialect=SimpleNamespace(name="postgresql"))

        async def scalar(self, stmt):
            return locked_user

        async def commit(self):
            return None

    await auth_service.change_password(
        _Db(), stale_user, "lama-12345", "baru-beda-678", ip="10.0.0.1")
    assert verify_password("baru-beda-678", locked_user.password_hash)
    assert locked_user.must_change_password is False
    auth_service._fails.clear()


# --- A274-5/A274-6: gerbang confirm dan body tak terduga -----------------

@pytest.fixture
async def client274():
    from httpx import ASGITransport, AsyncClient

    from app.main import app

    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport,
                           base_url="http://test") as ac:
        yield ac


@pytest.fixture
def authed274():
    from types import SimpleNamespace

    from app.core.db import get_db
    from app.core.deps import get_current_user, get_optional_user
    from app.main import app

    async def _fake_db():
        yield SimpleNamespace()

    user = SimpleNamespace(
        id=1, username="op274", full_name="Op 274", role="superadmin",
        admin_id=None, password_hash="hash274",
        must_change_password=False, is_active=True)
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_optional_user] = lambda: user
    app.dependency_overrides[get_db] = _fake_db
    yield user
    app.dependency_overrides.pop(get_current_user, None)
    app.dependency_overrides.pop(get_optional_user, None)
    app.dependency_overrides.pop(get_db, None)


@pytest.fixture
def bulk_calls274(monkeypatch):
    from app.services import onu_service

    calls = []

    async def fake_enqueue_bulk(_db, serials, action, _user, payload):
        calls.append((list(serials), action, payload))
        return [{"serial_number": s, "job_id": 11, "error": None}
                for s in serials]

    monkeypatch.setattr(onu_service, "enqueue_bulk", fake_enqueue_bulk)
    return calls


async def test_bulk_delete_without_confirm_rejected(
        client274, authed274, bulk_calls274):
    r = await client274.post("/api/onus/bulk", json={
        "serials": ["ZTEG12345678"], "action": "delete_onu"})
    assert r.status_code == 422
    assert "confirm=true" in r.json()["detail"]
    assert bulk_calls274 == []


async def test_bulk_delete_with_confirm_queued_without_payload_leak(
        client274, authed274, bulk_calls274):
    r = await client274.post("/api/onus/bulk", json={
        "serials": ["ZTEG12345678"], "action": "delete_onu",
        "confirm": True, "reason": "pindah"})
    assert r.status_code == 202
    assert r.json()["queued"] == 1
    assert bulk_calls274[0][2] == {"reason": "pindah"}


async def test_bulk_reboot_and_disable_require_confirm(
        client274, authed274, bulk_calls274):
    r = await client274.post("/api/onus/bulk", json={
        "serials": ["ZTEG12345678"], "action": "reboot_onu"})
    assert r.status_code == 422
    r = await client274.post("/api/onus/bulk", json={
        "serials": ["ZTEG12345678"], "action": "set_state",
        "enabled": False})
    assert r.status_code == 422
    assert bulk_calls274 == []
    # Mengaktifkan kembali bukan aksi destruktif: tanpa
    # confirm tetap jalan seperti sebelumnya.
    r = await client274.post("/api/onus/bulk", json={
        "serials": ["ZTEG12345678"], "action": "set_state",
        "enabled": True})
    assert r.status_code == 202
    assert bulk_calls274[0][2] == {"enabled": True}


async def test_replace_without_confirm_rejected(
        client274, authed274, monkeypatch):
    from app.services import onu_service

    calls = []

    async def fake_enqueue(_db, serial, job_type, _user, payload=None):
        # Cermin gerbang confirm _enqueue_for_onu sesudah
        # resolusi scope (putaran 325 A325-6): confirm
        # diteruskan router ke enqueue dan dipisahkan di
        # sana, bukan dinilai router sebelum scope.
        payload = dict(payload or {})
        if payload.pop("confirm", None) is not True:
            raise ValidationAppError(
                "replace_onu writes to the device: requires confirm=true")
        calls.append((serial, job_type, payload))
        return 21

    monkeypatch.setattr(onu_service, "enqueue_onu_job", fake_enqueue)
    r = await client274.post(
        "/api/onus/ZTEG12345678/replace",
        json={"serial_number": "HWTC87654321"})
    assert r.status_code == 422
    assert "confirm=true" in r.json()["detail"]
    assert calls == []
    r = await client274.post(
        "/api/onus/ZTEG12345678/replace",
        json={"serial_number": "HWTC87654321", "confirm": True})
    assert r.status_code == 202
    assert calls[0][1] == "replace_onu"
    assert "confirm" not in calls[0][2]


@pytest.mark.asyncio
async def test_pon_shutdown_requires_confirm(monkeypatch):
    from types import SimpleNamespace

    from app.services import olt_service

    enqueued = []

    async def fake_get_olt(_db, olt_id, _user):
        return SimpleNamespace(id=olt_id)

    async def fake_get_pon(_db, _olt_id, slot, port, _user):
        return SimpleNamespace(id=5, slot=slot, port=port)

    async def fake_enqueue(_db, job_type, **kw):
        enqueued.append((job_type, kw))
        return SimpleNamespace(id=9)

    async def fake_log(*_a, **_k):
        return None

    monkeypatch.setattr(olt_service, "get_olt_for_action", fake_get_olt)
    monkeypatch.setattr(olt_service, "_get_pon", fake_get_pon)
    monkeypatch.setattr(olt_service, "ensure_writes_allowed",
                        lambda: None)
    monkeypatch.setattr(olt_service.job_service, "enqueue", fake_enqueue)
    monkeypatch.setattr(olt_service, "log_activity", fake_log)

    class _Db:
        async def commit(self):
            return None

    user = SimpleNamespace(id=1, role="superadmin", admin_id=None)
    with pytest.raises(ValidationAppError, match="confirm=true"):
        await olt_service.set_pon_admin(_Db(), 1, 1, 1, False, user)
    assert enqueued == []
    assert await olt_service.set_pon_admin(
        _Db(), 1, 1, 1, False, user, confirm=True) == 9
    # Menyalakan kembali tidak butuh confirm.
    assert await olt_service.set_pon_admin(
        _Db(), 1, 1, 1, True, user) == 9
    assert len(enqueued) == 2


async def test_body_on_no_body_route_rejected(
        client274, authed274, monkeypatch):
    from app.services import onu_service

    calls = []

    async def fake_enqueue(_db, serial, job_type, _user, payload=None):
        calls.append((serial, job_type, payload))
        return 31

    monkeypatch.setattr(onu_service, "enqueue_onu_job", fake_enqueue)
    # Header Authorization wajib hadir supaya gerbang body
    # menilai permintaan (tanpa header, 401 yang menjawab
    # lebih dulu, pola gerbang query A157-3).
    auth = {"Authorization": "Bearer test274"}
    # Putaran 294: reboot kini rute ber-body ConfirmBody,
    # jadi gerbang body-tanpa-tempat dinilai pada resync
    # yang tetap tanpa body; reboot ber-field asing tetap
    # 422 lewat extra=forbid skemanya.
    r = await client274.post(
        "/api/onus/ZTEG12345678/resync",
        json={"serial_number": "SERIALLAIN1"}, headers=auth)
    assert r.status_code == 422
    assert "body" in r.json()["detail"].lower()
    assert calls == []
    r = await client274.post(
        "/api/onus/ZTEG12345678/reboot",
        json={"serial_number": "SERIALLAIN1"}, headers=auth)
    assert r.status_code == 422
    assert calls == []
    # Tanpa body dan body JSON kosong tetap jalan pada
    # rute tanpa body.
    r = await client274.post(
        "/api/onus/ZTEG12345678/resync", headers=auth)
    assert r.status_code == 202
    r = await client274.post(
        "/api/onus/ZTEG12345678/resync", json={}, headers=auth)
    assert r.status_code == 202
    # Rute ber-body tidak disentuh gerbang ini.
    r = await client274.post(
        "/api/onus/ZTEG12345678/vlan", json={"vlan_id": 5},
        headers=auth)
    assert r.status_code == 202
    assert calls[-1][1] == "set_onu_vlan"


# --- A274-7: OltCardOut ketat ---------------------------------------------

def test_olt_card_out_rejects_coerced_corrupt_ints():
    from app.schemas.olt import OltCardOut

    for bad in ({"slot": True, "port_count": 16},
                {"slot": 1, "port_count": 2**70},
                {"slot": 65},
                {"slot": -1},
                {"slot": 1, "port_count": -1},
                {"slot": 1, "port_count": 129},
                {"slot": 1.0}):
        with pytest.raises(ValidationError):
            OltCardOut.model_validate(bad)
    assert OltCardOut.model_validate(
        {"slot": 0, "port_count": 128}).slot == 0
    assert OltCardOut.model_validate(
        {"slot": 3, "port_count": 16}).port_count == 16


def test_cards_out_skips_corrupt_card():
    from app.services import olt_service

    out = olt_service._cards_out(1, [
        {"slot": True, "port_count": 16},
        {"slot": 3, "port_count": 16},
        {"slot": 4, "port_count": 2**70},
    ])
    assert [c.slot for c in out] == [3]


# --- B274-4/B274-5/B274-6/B274-7: metadata lapisan data -------------------

def test_write_busy_index_registered():
    from sqlalchemy.dialects import postgresql
    from sqlalchemy.schema import CreateIndex

    from app.models.job import Job

    by_name = {idx.name: idx for idx in Job.__table__.indexes}
    idx = by_name["ix_jobs_write_busy_olt"]
    ddl = str(CreateIndex(idx).compile(dialect=postgresql.dialect()))
    assert "JobTimeoutError" in ddl
    assert "INCLUDE" in ddl.upper()
    where = str(idx.dialect_options["postgresql"]["where"])
    assert "running" in where and "JobTimeoutError" in where
    include = idx.dialect_options["postgresql"]["include"]
    assert {"job_type", "status", "error_code", "finished_at",
            "updated_at"} <= set(include)


def test_genieacs_device_index_unique_active():
    from app.models.onu import Onu

    by_name = {idx.name: idx for idx in Onu.__table__.indexes}
    idx = by_name["ix_onus_genieacs_device_active"]
    assert idx.unique is True
    where = str(idx.dialect_options["postgresql"]["where"])
    assert "deleted_at IS NULL" in where


@pytest.mark.asyncio
async def test_active_genieacs_holder_query_shape():
    from app.services import tr069_service

    statements = []

    class _Db:
        async def scalar(self, stmt):
            statements.append(stmt)
            return 42

    holder = await tr069_service._active_genieacs_holder(
        _Db(), "dev-1", 7)
    assert holder == 42
    sql = _pg_sql(statements[0])
    assert "GENIEACS_DEVICE_ID" in sql
    assert "DELETED_AT IS NULL" in sql
    assert "ONUS.ID != 7" in sql


@pytest.mark.asyncio
async def test_resolve_binding_refuses_device_held_by_other_onu(monkeypatch):
    from types import SimpleNamespace

    from app.core.exceptions import CommandRejectedError
    from app.services import tr069_service

    class _Client:
        async def get_device(self, _device_id):
            return {"_id": "dev-1"}

    async def fake_client(_db):
        return _Client()

    async def fake_mgmt_ip(_db, _onu):
        return "192.0.2.5"

    async def fake_verified(_client, _onu, _ip, **_kw):
        return "dev-1", {"_id": "dev-1"}

    async def got_lock(_db, _device_id, **_kw):
        return True

    async def holder(_db, _device_id, _exclude):
        return 99

    monkeypatch.setattr(tr069_service, "_client", fake_client)
    monkeypatch.setattr(tr069_service, "_onu_mgmt_ip", fake_mgmt_ip)
    monkeypatch.setattr(tr069_service, "_verified_device", fake_verified)
    monkeypatch.setattr(tr069_service, "lock_acs_device", got_lock,
                        raising=False)
    monkeypatch.setattr(tr069_service, "_active_genieacs_holder",
                        holder, raising=False)

    class _Db:
        async def commit(self):
            return None

    onu = SimpleNamespace(
        id=77, serial_number="ZTEG123", genieacs_device_id=None)
    with pytest.raises(CommandRejectedError, match="another"):
        await tr069_service._resolve_device_raw(_Db(), onu)
    assert onu.genieacs_device_id is None


@pytest.mark.asyncio
async def test_resolve_binding_succeeds_when_device_free(monkeypatch):
    from types import SimpleNamespace

    from app.services import tr069_service

    class _Client:
        async def get_device(self, _device_id):
            return {"_id": "dev-1"}

    async def fake_client(_db):
        return _Client()

    async def fake_mgmt_ip(_db, _onu):
        return "192.0.2.5"

    async def fake_verified(_client, _onu, _ip, **_kw):
        return "dev-1", {"_id": "dev-1"}

    async def got_lock(_db, _device_id, **_kw):
        return True

    async def no_holder(_db, _device_id, _exclude):
        return None

    monkeypatch.setattr(tr069_service, "_client", fake_client)
    monkeypatch.setattr(tr069_service, "_onu_mgmt_ip", fake_mgmt_ip)
    monkeypatch.setattr(tr069_service, "_verified_device", fake_verified)
    monkeypatch.setattr(tr069_service, "lock_acs_device", got_lock,
                        raising=False)
    monkeypatch.setattr(tr069_service, "_active_genieacs_holder",
                        no_holder, raising=False)

    class _Db:
        async def commit(self):
            return None

    onu = SimpleNamespace(
        id=77, serial_number="ZTEG123", genieacs_device_id=None)
    _client, device_id, _raw = await tr069_service._resolve_device_raw(
        _Db(), onu)
    assert device_id == "dev-1"
    assert onu.genieacs_device_id == "dev-1"


def test_unconfigured_composite_pon_fk_registered():
    from app.models.unconfigured_onu import UnconfiguredOnu

    fks = {fk.name: fk
           for fk in UnconfiguredOnu.__table__.foreign_key_constraints}
    fk = fks["fk_unconfigured_pon_port_olt"]
    assert [c.name for c in fk.columns] == ["pon_port_id", "olt_id"]
    assert [e.target_fullname for e in fk.elements] == [
        "pon_ports.id", "pon_ports.olt_id"]
    # FK satuan pon_port_id lama tidak ada lagi.
    assert "unconfigured_onus_pon_port_id_fkey" not in fks


def test_engines_pre_ping_and_recycle():
    from app.core.db import control_engine, engine

    for eng in (engine, control_engine):
        assert eng.pool._pre_ping is True
        assert eng.pool._recycle == 1800


def test_migration_055_single_head_and_shape():
    import re
    from pathlib import Path

    versions = (Path(__file__).resolve().parent.parent
                / "alembic" / "versions")
    revisions, downs = set(), set()
    for path in versions.glob("*.py"):
        text_src = path.read_text()
        m = re.search(r'^revision[^\n=]*=\s*"([^"]+)"', text_src, re.M)
        if m:
            revisions.add(m.group(1))
        m = re.search(
            r'^down_revision[^\n=]*=\s*"([^"]+)"', text_src, re.M)
        if m:
            downs.add(m.group(1))
    assert revisions - downs == {"e2130a000085"}  # head indeks nama speed profile ASCII putaran 676
    mig = (versions
           / "e2130a000055_round274_data_integrity.py").read_text()
    assert 'down_revision: Union[str, None] = "e2130a000054"' in mig
    assert "ix_jobs_write_busy_olt" in mig
    assert "unique=True" in mig
    assert "fk_unconfigured_pon_port_olt" in mig
