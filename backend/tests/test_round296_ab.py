"""Putaran 296 backend A/B.

A296-1: cap last_scan_at agregat untuk antrean pending
kosong (sisa putaran 294). Field per baris A294-1 tidak
terbawa saat antrean kosong, sehingga label "Last scan"
Unconfigured menampilkan "Queue empty" padahal pindai
sukses terakhir tercatat. GET /api/onus/pending kini
membawa header aditif X-Last-Scan-At: cap pindai
sync_unconfigured sukses terpercaya terbaru di antara
OLT aktif dalam scope (dan filter olt_id bila ada),
dihitung dari probe per-OLT yang sama dengan A294-1.
Tanpa pindai sukses tercatat header absen (jujur).

A296-3: faults TR-069 terpotong diam-diam tanpa offset
dan total; kini list_faults_page + X-Total-Count.
A296-4: include_inactive peran user dibuang diam-diam;
kini 422. A296-5: /api/system/status tanpa no-store.
A296-6: /api/olts/rows tanpa plafon dan total.
A296-7: POST /setup menjawab 200 untuk pembuatan
Superadmin pertama; kini 201. A296-8: galat validasi
endpoint aksi ONU berbentuk global, bukan ActionResult.
A296-9: settings TR-069/VPN PUT berperilaku PATCH
(alias PATCH ditambah) dan daftar config-options tanpa
plafon/penanda truncated.

B296-1/B296-2 (MissingGreenlet PonPort parsial dan
racun load_only state_only) ada di test_round296_db.py.
"""

from datetime import UTC, datetime
from types import SimpleNamespace

from sqlalchemy.dialects import postgresql

from app.repositories import onu_repo
from app.routers import onus as onus_router
from app.services import onu_service

SCAN_AT = datetime(2026, 12, 11, 5, 0, tzinfo=UTC)
SCAN_LAMA = datetime(2026, 12, 11, 4, 0, tzinfo=UTC)


def _user(role="superadmin", admin_id=None):
    return SimpleNamespace(id=1, role=role, admin_id=admin_id,
                           is_active=True, deleted_at=None)


class _AggDb:
    """DB palsu agregat: satu execute probe cap LATERAL atas
    subquery OLT aktif (putaran 516 E; bentuk lama menjawab
    daftar id dulu lalu probe unnest) menjawab baris
    (olt_id, cap) dari peta."""

    def __init__(self, olt_ids, answers):
        self.olt_ids = olt_ids
        self.answers = answers
        self.execute_statements = []

    async def execute(self, stmt):
        self.execute_statements.append(stmt)
        return [(olt_id, value) for olt_id, value
                in self.answers.items()]


async def test_agregat_scan_memilih_cap_terbaru_olt_aktif_scope():
    db = _AggDb([7, 9], {7: SCAN_LAMA, 9: SCAN_AT})
    out = await onu_repo.latest_unconfigured_scan_at(db, None, None)
    assert out == SCAN_AT
    sql = str(db.execute_statements[0].compile(
        dialect=postgresql.dialect(),
        compile_kwargs={"literal_binds": True}))
    # Hanya OLT aktif belum soft-delete: OLT nonaktif tidak
    # dipoll lagi, cap-nya membeku dan bukan "pindai terakhir"
    # antrean yang ditawarkan (sejajar _pending_filtered).
    assert "olts.deleted_at IS NULL" in sql
    assert "olts.is_active IS true" in sql
    # Probe cap satu statement LATERAL atas subquery OLT
    # aktif (putaran 516 E) dengan saringan terpercaya
    # A294-1, bukan scalar per OLT dan bukan daftar id
    # termaterialisasi yang dikirim balik unnest.
    assert len(db.execute_statements) == 1
    assert "wipe_skipped_empty_untrusted" in sql
    assert "LATERAL" in sql
    assert "unnest" not in sql


async def test_agregat_scan_filter_olt_id_dan_tanpa_pindai_none():
    db = _AggDb([9], {9: None})
    out = await onu_repo.latest_unconfigured_scan_at(db, 9, None)
    assert out is None
    sql = str(db.execute_statements[0].compile(
        dialect=postgresql.dialect(),
        compile_kwargs={"literal_binds": True}))
    assert "olts.id = 9" in sql


async def test_service_pending_last_scan_at_meneruskan_scope(monkeypatch):
    seen = {}

    async def _agg(db, olt_id, scope):
        seen["olt_id"] = olt_id
        seen["scope"] = scope
        return SCAN_AT

    monkeypatch.setattr(
        onu_repo, "latest_unconfigured_scan_at", _agg)
    out = await onu_service.pending_last_scan_at(
        object(), None, _user())
    assert out == SCAN_AT
    assert seen["olt_id"] is None
    # Superadmin: scope None (tanpa batasan).
    assert seen["scope"] is None


async def test_router_pending_header_last_scan_saat_antrean_kosong(monkeypatch):
    # Putaran 318 E: router memakai halaman gabungan
    # list_pending_page (baris, total, cap agregat).
    async def _page(db, olt_id, user, limit=1000, offset=0):
        return [], 0, SCAN_AT

    monkeypatch.setattr(onu_service, "list_pending_page", _page)
    response = SimpleNamespace(headers={})
    rows = await onus_router.list_pending(
        response, olt_id=None, limit=1000, offset=0,
        db=object(), user=_user())
    assert rows == []
    assert response.headers["X-Total-Count"] == "0"
    assert response.headers["X-Last-Scan-At"] == SCAN_AT.isoformat()


async def test_router_pending_tanpa_pindai_header_absen(monkeypatch):
    async def _page(db, olt_id, user, limit=1000, offset=0):
        return [], 0, None

    monkeypatch.setattr(onu_service, "list_pending_page", _page)
    response = SimpleNamespace(headers={})
    await onus_router.list_pending(
        response, olt_id=None, limit=1000, offset=0,
        db=object(), user=_user())
    # Belum ada pindai sukses: header absen, bukan cap karangan.
    assert "X-Last-Scan-At" not in response.headers

# --- A296-3: faults TR-069 ber-offset dan total ---------------------------

class _FaultDb:
    async def commit(self):
        return None


def _fault(fid, minute):
    return {"_id": fid, "device": "dev-a", "code": "9007",
            "message": "m", "detail": None,
            "timestamp": f"2026-12-11T00:{minute:02d}:00Z",
            "retries": 0}


async def test_faults_page_total_dan_halaman_kedua(monkeypatch):
    from app.services import tr069_service

    faults = [_fault(f"f{i}", i) for i in range(5)]

    class _Client:
        async def faults(self, _x, device_ids=None):
            return list(faults)

    async def _fake_client(db):
        return _Client()

    monkeypatch.setattr(tr069_service, "_client", _fake_client)
    rows, total = await tr069_service.list_faults_page(
        _FaultDb(), _user(), limit=2, offset=2)
    assert total == 5
    assert [r["id"] for r in rows] == ["f2", "f1"]
    # Wrapper lama tetap menjawab halaman pertama saja.
    first = (await tr069_service.list_faults_page(_FaultDb(), _user(), 2))[0]
    assert [r["id"] for r in first] == ["f4", "f3"]


async def test_router_faults_header_total(monkeypatch):
    from app.routers import tr069 as tr069_router
    from app.services import tr069_service

    async def _page(db, user, limit=50, offset=0):
        assert (limit, offset) == (50, 10)
        return [], 123

    monkeypatch.setattr(tr069_service, "list_faults_page", _page)
    response = SimpleNamespace(headers={})
    rows = await tr069_router.list_faults(
        response, limit=50, offset=10, db=object(), user=_user())
    assert rows == []
    assert response.headers["X-Total-Count"] == "123"


# --- A296-4: include_inactive peran user ditolak 422 ----------------------

async def test_include_inactive_user_ditolak_422():
    import pytest as _pytest

    from app.core.exceptions import ValidationAppError
    from app.services import speed_profile_service, vlan_service

    user = _user(role="user", admin_id=9)
    with _pytest.raises(ValidationAppError, match="include_inactive"):
        (await vlan_service.list_vlans_page(
            object(), None, user, include_inactive=True))[0]
    with _pytest.raises(ValidationAppError, match="include_inactive"):
        (await speed_profile_service.list_profiles_page(
            object(), None, user, include_inactive=True))[0]


# --- A296-5: /api/system/status no-store ----------------------------------

async def test_system_status_no_store(monkeypatch):
    from app import main as main_module

    class _Result:
        def one(self):
            return (None, 0, 0, None)

    class _Db:
        async def execute(self, stmt):
            return _Result()

    response = SimpleNamespace(headers={})
    out = await main_module.system_status(
        response, user=_user(), db=_Db())
    assert out["worker_alive"] is False
    assert response.headers["Cache-Control"] == "no-store"


# --- A296-6: /api/olts/rows berplafon dan total ---------------------------

async def test_rows_page_plafon_dan_total(monkeypatch):
    from app.repositories import olt_repo
    from app.services import olt_service

    seen = {}

    async def _rows(db, scope, search, limit=None, offset=0):
        seen["limit"] = limit
        seen["offset"] = offset
        return [], 7777

    monkeypatch.setattr(olt_repo, "list_rows_with_total", _rows)
    rows, total = await olt_service.list_rows_page(object(), _user())
    assert rows == []
    assert total == 7777
    # Tanpa limit eksplisit plafon MASTER_LIST_MAX berlaku.
    assert seen["limit"] == 5000
    assert seen["offset"] == 0


# --- A296-7: POST /setup menjawab 201 -------------------------------------

def test_setup_route_201():
    from app.routers import auth as auth_router

    route = next(r for r in auth_router.router.routes
                 if getattr(r, "path", None) == "/api/auth/setup"
                 and "POST" in getattr(r, "methods", set()))
    assert route.status_code == 201


# --- A296-8: galat validasi endpoint aksi berbentuk ActionResult ----------

def test_action_validation_error_berbentuk_action_result():
    import json as _json

    from app import main as main_module

    def _req(path):
        return SimpleNamespace(url=SimpleNamespace(path=path))

    resp = main_module._action_error_response(
        _req("/api/onus/5/actions/kind-asing"), "kind: invalid")
    assert resp is not None
    assert resp.status_code == 422
    body = _json.loads(resp.body)
    assert body["ok"] is False
    assert body["executed"] is False
    assert body["detail"] == "kind: invalid"
    assert body["active_job_id"] is None
    # Rute lain tetap bentuk global (None = handler global).
    assert main_module._action_error_response(
        _req("/api/onus/5"), "x") is None


# --- A296-9: alias PATCH settings + penanda truncated config-options ------

def test_settings_patch_alias_terdaftar():
    from app.routers import tr069 as tr069_router
    from app.routers import vpn as vpn_router

    for router, path in ((tr069_router.router, "/api/settings/tr069/settings"),
                         (vpn_router.router, "/api/settings/vpn-tunnels/settings")):
        methods = set()
        for r in router.routes:
            if getattr(r, "path", None) == path:
                methods |= getattr(r, "methods", set())
        assert {"PUT", "PATCH"} <= methods


def test_config_options_truncated_bawaan_false():
    from app.routers.onu_actions import ConfigOptionsOut

    out = ConfigOptionsOut(
        vlans=[], zones=[], splitters=[], sectors=[],
        speed_profiles=[], onu_types=[], wan_modes=[])
    assert out.zones_truncated is False
    assert out.splitters_truncated is False
    assert out.onu_types_truncated is False
