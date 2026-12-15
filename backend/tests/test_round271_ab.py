"""Putaran 271 (rotasi A API + B lapisan data).

A271-1/B271-1: pool IP se-jenis (wan/management) dan se-cakupan
(global, atau OLT yang sama) yang CIDR-nya tumpang tindih belum
ditolak di jalur buat/ubah pool. Dua pool seperti itu adalah satu
domain alokasi yang sama: keduanya menghitung pemakaian atas
himpunan IP yang sama dan keduanya menawarkan next_free_ip yang
sama, jadi operator yang memilih IP dari pool kedua baru ditolak
penjaga IP statis ganda di hilir (atau memasang IP yang sama dari
dua pool sebelum salah satunya tercatat). Pool beda jenis adalah
domain L2 berbeda (VLAN WAN vs VLAN manajemen) dan pool global
vs per-OLT adalah cakupan berbeda, jadi keduanya tetap boleh
tumpang tindih. Perbaikan: cek tumpang tindih se-jenis se-cakupan
pada buat pool dan pada ubah pool yang mengubah cidr/kind/olt_id,
di bawah kunci advisory per jenis supaya dua buat bersamaan tidak
sama-sama lolos cek (pola kunci overlap rute VPN).
"""

from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.db import get_db
from app.core.deps import get_current_user, get_optional_user
from app.core.exceptions import ConflictError, ValidationAppError
from app.main import app
from app.schemas.network_masters import IpPoolIn, IpPoolPatch
from app.schemas.tr069 import _acs_number, _acs_scalar
from app.services import graph_data_service, network_master_service as svc
from app.services import onu_action_service, onu_traffic_history_service
from app.services import sync_service, tr069_service, vpn_service


def _pool271(pid, name, cidr, kind="wan", olt_id=None):
    return SimpleNamespace(id=pid, name=name, cidr=cidr, kind=kind,
                           olt_id=olt_id, gateway=None, note=None)


class _FakeDb271:
    """Sesi palsu: execute menjawab kunci advisory dan daftar pool
    se-jenis dari `pools`; add/flush/commit hanya dicatat."""

    def __init__(self, pools):
        self.pools = list(pools)
        self.added = []
        self.committed = False
        self.lock_keys = []

    async def execute(self, stmt, params=None):
        text = str(stmt)
        if "pg_advisory_xact_lock" in text:
            self.lock_keys.append((params or {}).get("key"))
            return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: []))
        rows = [(p.id, p.name, p.cidr, p.kind, p.olt_id)
                for p in self.pools]

        class _Result:
            def __iter__(self_inner):
                return iter(rows)

        return _Result()

    async def scalar(self, stmt):
        return None

    def add(self, obj):
        self.added.append(obj)

    async def flush(self):
        for obj in self.added:
            if getattr(obj, "id", None) is None:
                obj.id = 99

    async def commit(self):
        self.committed = True

    async def rollback(self):
        return None

    async def get(self, model, pk):
        for pool in self.pools:
            if pool.id == pk:
                return pool
        return None


def _superadmin271():
    return SimpleNamespace(id=1, role="superadmin", admin_id=None)


@pytest.fixture
def _pool_fakes271(monkeypatch):
    async def fake_log(*_args, **_kwargs):
        return None

    async def fake_used(_db, _pool, _user):
        return set()

    monkeypatch.setattr(svc, "log_activity", fake_log)
    monkeypatch.setattr(svc, "_used_ips", fake_used)


async def test_a271_buat_pool_tumpang_tindih_sejenis_secukupan_ditolak(
        _pool_fakes271):
    db = _FakeDb271([_pool271(1, "WAN-A", "10.0.0.0/24")])
    with pytest.raises(ConflictError, match="overlaps"):
        await svc.create_ip_pool(
            db, IpPoolIn(name="WAN-B", cidr="10.0.0.128/25"),
            _superadmin271())
    assert db.added == []
    assert db.committed is False


async def test_a271_buat_pool_tidak_tumpang_tindih_lolos(_pool_fakes271):
    db = _FakeDb271([_pool271(1, "WAN-A", "10.0.0.0/24")])
    out = await svc.create_ip_pool(
        db, IpPoolIn(name="WAN-B", cidr="10.0.1.0/24"), _superadmin271())
    assert out.name == "WAN-B"
    assert db.committed is True


async def test_a271_buat_pool_beda_jenis_tumpang_tindih_lolos(
        _pool_fakes271):
    # Pool manajemen dan pool WAN adalah domain L2 berbeda: rentang
    # yang sama pada jenis berbeda bukan bentrok alokasi.
    db = _FakeDb271([_pool271(1, "MGMT-A", "10.0.0.0/24",
                              kind="management")])
    out = await svc.create_ip_pool(
        db, IpPoolIn(name="WAN-B", cidr="10.0.0.0/24"), _superadmin271())
    assert out.name == "WAN-B"


async def test_a271_buat_pool_perolt_vs_global_tumpang_tindih_lolos(
        _pool_fakes271, monkeypatch):
    # Kontrak berubah putaran 304 A4: pasangan global vs
    # per-OLT kini ditolak. Alasan lama putaran 271 (pemakaian
    # global dihitung searmada) hanya menutup arah sebaliknya:
    # pool per-OLT menghitung pemakaian OLT-nya saja dan
    # penjaga IP statis per-OLT, jadi IP yang dipakai ONU OLT
    # lain lewat pool global bisa ditawarkan ulang dan lolos.
    # Nama tes dipertahankan sebagai penanda riwayat.
    async def fake_scope(_db, _olt_id, _user):
        return None

    monkeypatch.setattr(svc, "_check_olt_scope", fake_scope)
    db = _FakeDb271([_pool271(1, "WAN-GLOBAL", "10.0.0.0/24")])
    with pytest.raises(ConflictError, match="overlaps"):
        await svc.create_ip_pool(
            db, IpPoolIn(name="WAN-OLT1", cidr="10.0.0.128/25",
                         olt_id=7),
            _superadmin271())
    assert db.committed is False


async def test_a271_ubah_pool_ke_cidr_tumpang_tindih_ditolak(
        _pool_fakes271, monkeypatch):
    async def fake_scope(_db, _olt_id, _user):
        return None

    monkeypatch.setattr(svc, "_check_olt_scope", fake_scope)
    target = _pool271(2, "WAN-B", "10.0.1.0/24")
    db = _FakeDb271([_pool271(1, "WAN-A", "10.0.0.0/24"), target])
    with pytest.raises(ConflictError, match="overlaps"):
        await svc.update_ip_pool(
            db, 2, IpPoolPatch(cidr="10.0.0.128/25"), _superadmin271())
    assert target.cidr == "10.0.1.0/24"
    assert db.committed is False


async def test_a271_ubah_note_pool_warisan_tumpang_tindih_tetap_lolos(
        _pool_fakes271, monkeypatch):
    # Pool warisan yang sudah tumpang tindih sebelum penjaga ini
    # tidak boleh terkunci dari suntingan tak terkait: cek hanya
    # berjalan bila cidr/kind/olt_id berubah.
    async def fake_scope(_db, _olt_id, _user):
        return None

    monkeypatch.setattr(svc, "_check_olt_scope", fake_scope)
    target = _pool271(2, "WAN-B", "10.0.0.128/25")
    db = _FakeDb271([_pool271(1, "WAN-A", "10.0.0.0/24"), target])
    out = await svc.update_ip_pool(
        db, 2, IpPoolPatch(note="catatan"), _superadmin271())
    assert out.note == "catatan"
    assert db.committed is True


async def test_b271_cek_overlap_mengambil_kunci_advisory_per_jenis(
        _pool_fakes271):
    # Balapan dua buat bersamaan: cek harus berjalan di bawah
    # kunci advisory transaksi per jenis pool, sama seperti cek
    # overlap rute VPN, supaya cek+insert terserialkan.
    db = _FakeDb271([])
    await svc.create_ip_pool(
        db, IpPoolIn(name="WAN-A", cidr="10.0.0.0/24"), _superadmin271())
    assert db.lock_keys == ["nexfiber_ip_pools:wan"]


# --- A271-2/A271-3: no-store ------------------------------------------------


@pytest.fixture
async def client271():
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport,
                           base_url="http://test") as ac:
        yield ac


@pytest.fixture
def authed271():
    async def _fake_db():
        yield _DbFake271()

    user = SimpleNamespace(id=1, username="op271", full_name="Op 271",
                           role="superadmin", admin_id=None,
                           password_hash="hash271",
                           must_change_password=False)
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_optional_user] = lambda: user
    app.dependency_overrides[get_db] = _fake_db
    yield user
    app.dependency_overrides.pop(get_current_user, None)
    app.dependency_overrides.pop(get_optional_user, None)
    app.dependency_overrides.pop(get_db, None)


async def test_a271_skrip_mikrotik_no_store_tidak_terbuang(
        client271, authed271, monkeypatch):
    async def fake_script(_db, _tunnel_id):
        return "tunnel.rsc", "/ip cloud set ddns-enabled=no"

    monkeypatch.setattr(vpn_service, "mikrotik_script", fake_script)
    r = await client271.get("/api/settings/vpn-tunnels/3/mikrotik-script")
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-store"
    assert r.headers["content-disposition"] == \
        'attachment; filename="tunnel.rsc"'


async def test_a271_token_sse_dan_me_no_store(client271, authed271):
    r = await client271.post("/api/stream/jobs/token")
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-store"
    r = await client271.get("/api/auth/me")
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-store"


async def test_a271_vpn_settings_put_no_store(
        client271, authed271, monkeypatch):
    async def fake_update(_db, _values, _uid):
        return None

    async def fake_list(_db, _user):
        return {"subnet": "10.198.198.0/24", "server_host": "vpn.example",
                "port": 1194, "enabled": True, "total": 0, "connected": 0,
                "disconnected": 0, "tunnels": []}

    monkeypatch.setattr(vpn_service, "update_settings", fake_update)
    monkeypatch.setattr(vpn_service, "list_tunnels", fake_list)
    r = await client271.put("/api/settings/vpn-tunnels/settings", json={})
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-store"


async def test_a271_tr069_status_settings_profiles_no_store(
        client271, authed271, monkeypatch):
    async def fake_status(_db, _user):
        return {"enabled": True, "cwmp_url": "http://acs:7547",
                "nbi_url": "http://acs:7559", "services": {},
                "nbi_ok": True, "device_count": 0, "online_24h": 0,
                "faults_count": 0, "tr069_onu_count": 0}

    async def fake_settings(_db):
        return {"enabled": True, "nbi_url": "http://acs:7559",
                "cwmp_url": "http://acs:7547"}

    async def fake_profiles(_db, _user, limit=None, offset=0):
        return [], 0

    monkeypatch.setattr(tr069_service, "status", fake_status)
    monkeypatch.setattr(tr069_service, "get_settings", fake_settings)
    monkeypatch.setattr(tr069_service, "list_profiles_page", fake_profiles)
    for path in ("/api/settings/tr069/status",
                 "/api/settings/tr069/settings",
                 "/api/settings/tr069/profiles"):
        r = await client271.get(path)
        assert r.status_code == 200, path
        assert r.headers["cache-control"] == "no-store", path


async def test_a271_daftar_olt_no_store(client271, authed271, monkeypatch):
    from app.services import olt_service

    async def fake_list(_db, _user, limit=None, offset=0):
        return [], 0

    monkeypatch.setattr(olt_service, "list_olts_page", fake_list)
    r = await client271.get("/api/olts")
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-store"


# --- A271-4: list_actions jujur per peran -----------------------------------


async def test_a271_list_actions_kind_manager_tidak_supported_untuk_user(
        monkeypatch):
    async def fake_load(_db, _onu_id, _user):
        return None

    # Gerbang keberadaan ramping putaran 581, bukan _onu_and_pon.
    monkeypatch.setattr(onu_action_service, "_require_scoped_onu", fake_load)
    user = SimpleNamespace(id=5, role="user", admin_id=1)
    out = await onu_action_service.list_actions(SimpleNamespace(), 9, user)
    by_kind = {a["kind"]: a for a in out["actions"]}
    for kind in ("delete", "move"):
        assert by_kind[kind]["supported"] is False
        assert by_kind[kind]["note"] == "Requires the manager role"
    assert by_kind["restore-factory"]["supported"] is False
    assert by_kind["reboot"]["supported"] is True

    manager = SimpleNamespace(id=2, role="admin", admin_id=None)
    out = await onu_action_service.list_actions(
        SimpleNamespace(), 9, manager)
    by_kind = {a["kind"]: a for a in out["actions"]}
    assert by_kind["delete"]["supported"] is True
    assert by_kind["move"]["supported"] is True


# --- A271-5: plafon plausibilitas bps ---------------------------------------


def test_a271_safe_bps_menolak_negatif_dan_di_atas_batas_fisik():
    for fn in (graph_data_service._safe_bps,
               onu_traffic_history_service._safe_bps):
        assert fn(-5) is None
        assert fn(Decimal("9.9E+19")) is None
        assert fn(10_000_000_001) is None
        assert fn(10_000_000_000) == 10_000_000_000
        assert fn(1_500_000_000) == 1_500_000_000
        assert fn(0) == 0
        assert fn(None) is None


def test_a271_safe_bps_ratio_menolak_negatif_dan_raksasa():
    ratio = onu_traffic_history_service._safe_bps_ratio
    assert ratio(-100, 2) is None
    assert ratio(Decimal("9.9E+19"), 1) is None
    assert ratio(3_000_000_000, 2) == 1_500_000_000
    assert ratio(100, 0) is None
    assert ratio(100, -2) is None


# --- A271-6: batas int aman JSON pada validator ACS -------------------------


def test_a271_acs_number_dan_scalar_batas_2p53():
    bound = 2 ** 53 - 1
    assert _acs_number(bound) == bound
    assert _acs_number(bound + 1) is None
    assert _acs_number(10 ** 18 - 1) is None
    assert _acs_number(1e300) is None
    assert _acs_number(5.0) == 5
    assert _acs_number(5.5) == 5.5
    assert _acs_scalar(bound) == bound
    assert _acs_scalar(bound + 1) is None
    assert _acs_scalar(1e300) is None
    assert _acs_scalar(5.5) == 5.5
    assert _acs_scalar("teks") == "teks"


# --- A271-7: pesan galat berbahasa Inggris ----------------------------------


def test_a271_pesan_path_ganda_berbahasa_inggris():
    path = ("InternetGatewayDevice.WANDevice.1."
            "WANConnectionDevice.1.WANIPConnection.1.Enable")
    payload = {"section": "generic", "items": [
        {"path": path, "type": "xsd:string", "value": "a"},
        {"path": path, "type": "xsd:string", "value": "b"}]}
    with pytest.raises(ValidationAppError, match="^Duplicate path:"):
        tr069_service._validate_set_params(payload)


# --- B271-2: pelepasan transaksi sebelum kerja lama -------------------------


class _SyncFake271:
    def __init__(self, dirty=False):
        self.new = set()
        self.dirty = {object()} if dirty else set()
        self.deleted = set()


class _DbFake271:
    def __init__(self, dirty=False, events=None):
        self.sync_session = _SyncFake271(dirty)
        self.events = events if events is not None else []

    async def commit(self):
        self.events.append("commit")

    async def scalar(self, _stmt):
        # Penjaga kepemilikan device (putaran 316): tidak ada
        # ONU aktif lain pemegang device ini.
        return None


async def test_b271_release_db_if_clean_hanya_sesi_bersih():
    from app.core.db import release_db_if_clean

    clean = _DbFake271()
    assert await release_db_if_clean(clean) is True
    assert clean.events == ["commit"]
    dirty = _DbFake271(dirty=True)
    assert await release_db_if_clean(dirty) is False
    assert dirty.events == []
    assert await release_db_if_clean(SimpleNamespace()) is False


async def test_b271_seri_teriris_melepas_transaksi_pemanggil(monkeypatch):
    events = []
    db = _DbFake271(events=events)
    start = datetime(2026, 12, 10, tzinfo=UTC)
    end = datetime(2026, 12, 11, tzinfo=UTC)

    monkeypatch.setattr(graph_data_service, "_series_slicing_ok",
                        lambda *_a: True)
    monkeypatch.setattr(graph_data_service, "_slice_windows",
                        lambda *_a: [(start, end)])

    class _SliceDb:
        async def __aenter__(self):
            events.append("slice-open")
            return self

        async def __aexit__(self, *_a):
            return False

    import app.core.db as core_db

    monkeypatch.setattr(core_db, "SessionLocal", lambda: _SliceDb())

    async def path(_db, _start, _end):
        events.append("path")
        return ["baris"]

    rows = await graph_data_service._run_series_path(
        db, "traffic", start, end, [1] * 1000, 60, None, path)
    assert rows == ["baris"]
    assert events == ["commit", "slice-open", "path"]


async def test_b271_seri_tidak_teriris_tidak_commit(monkeypatch):
    events = []
    db = _DbFake271(events=events)
    monkeypatch.setattr(graph_data_service, "_series_slicing_ok",
                        lambda *_a: False)

    async def path(caller_db, _start, _end):
        assert caller_db is db
        return []

    start = datetime(2026, 12, 10, tzinfo=UTC)
    await graph_data_service._run_series_path(
        db, "traffic", start, start, None, 60, None, path)
    assert events == []


async def test_b271_fetch_inventaris_melepas_transaksi_pra_fetch(monkeypatch):
    events = []
    db = _DbFake271(events=events)

    async def fake_prefetch(_db, _olt):
        events.append("prefetch")
        return {}

    async def fake_apply(_db, _olt, _inv, _pre, _now, **_kw):
        events.append("apply")
        return {"ok": True}

    class _Driver:
        async def fetch_inventory(self):
            events.append("fetch")
            return SimpleNamespace()

    monkeypatch.setattr(sync_service, "_adoption_pre_fetch", fake_prefetch)
    monkeypatch.setattr(sync_service, "_apply_adoption", fake_apply)
    out = await sync_service._adopt_inventory(
        db, SimpleNamespace(id=1), _Driver(),
        datetime(2026, 12, 10, tzinfo=UTC))
    assert out == {"ok": True}
    assert events == ["prefetch", "commit", "fetch", "apply"]


async def test_b271_resolusi_acs_melepas_transaksi_bersih_sebelum_http(
        monkeypatch):
    events = []
    db = _DbFake271(events=events)
    onu = SimpleNamespace(id=1, serial_number="HWTC271",
                          genieacs_device_id="dev-1")

    async def fake_client(_db):
        return SimpleNamespace()

    async def fake_ip(_db, _onu):
        return "10.111.0.5"

    async def fake_verified(_client, _onu, _ip, **_kw):
        events.append("http")
        return "dev-1", {"id": "dev-1"}

    monkeypatch.setattr(tr069_service, "_client", fake_client)
    monkeypatch.setattr(tr069_service, "_onu_mgmt_ip", fake_ip)
    monkeypatch.setattr(tr069_service, "_verified_device", fake_verified)
    _client, device_id, _raw = await tr069_service._resolve_device_raw(
        db, onu)
    assert device_id == "dev-1"
    assert events == ["commit", "http"]

    events.clear()
    dirty_db = _DbFake271(dirty=True, events=events)
    await tr069_service._resolve_device_raw(dirty_db, onu)
    assert events == ["http"]


# --- B271-3: indeks ekspresi btrim IP WAN statis ----------------------------


def test_b271_indeks_btrim_ip_wan_statis_ada_di_model_dan_migrasi():
    from pathlib import Path

    from app.models.onu import Onu

    indexes = {idx.name: idx for idx in Onu.__table__.indexes}
    idx = indexes["ix_onus_wan_ip_static_active"]
    rendered = [str(expr) for expr in idx.expressions]
    assert any("btrim(wan_ip_address)" in expr for expr in rendered)
    where = str(idx.dialect_options["postgresql"]["where"])
    assert "wan_mode = 'static'" in where
    assert "deleted_at IS NULL" in where
    include = idx.dialect_options["postgresql"]["include"]
    assert {"wan_vlan", "serial_number", "id"} <= set(include)

    migration = Path(
        "alembic/versions/e2130a000053_wan_ip_static_index.py").read_text()
    assert 'down_revision: Union[str, None] = "e2130a000052"' in migration
    assert "ix_onus_wan_ip_static_active" in migration


def test_b271_query_holder_memakai_ekspresi_btrim_yang_sama():
    from sqlalchemy import func, select
    from sqlalchemy.dialects import postgresql

    from app.models.onu import Onu

    stmt = select(Onu.serial_number).where(
        func.btrim(Onu.wan_ip_address) == "10.0.0.9")
    sql = str(stmt.compile(dialect=postgresql.dialect()))
    assert "btrim(onus.wan_ip_address)" in sql
