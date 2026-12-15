"""Putaran 160 (rotasi A API + B lapisan data), sisa A/B putaran 157.

Yang dikunci di sini:
- A157-3: parameter query tak dikenal is rejected 422 (not diabaikan
  diam-diam seolah filter is not dipasang), tanpa mengubah urutan
  401 for permintaan tanpa sesi on rute ber-auth;
- filter onu_type: bentuk divalidasi (kosong/kontrol/>50 = 422),
  keberadaannya dicek (katalog global or string device dalam
  scope; hantu = 404 seperti filter master lain), dan ejaan
  hurufnya dikanonisasi ke ejaan tersimpan supaya cocok
  case-insensitive tanpa kehilangan indeks string;
- allowlist job_type service: enqueue_olt_job, _enqueue_for_onu,
  dan enqueue_bulk only menerima tipe job milik jalurnya, dan
  payload job only membawa kunci milik tipenya;
- A157-7: aksi ONU berbasis job menjawab 202 (aksi langsung 200),
  hapus VLAN sinkron menjawab 200 (berjob 202);
- getter service manager-only (profil TR-069, tunnel VPN, retensi
  Graph Data jalur API) menegakkan peran di service, not hanya
  di router.
"""

from types import SimpleNamespace

import pytest
from fastapi import Response
from fastapi.testclient import TestClient

from app.core.db import get_db
from app.core.deps import get_current_user
from app.core.exceptions import (
    ForbiddenError,
    NotFoundError,
    ValidationAppError,
)
from app.main import app
from app.models.user import User
from app.routers import vlans as vlans_router
from app.services import (
    graph_data_service,
    olt_service,
    onu_action_service,
    onu_service,
    tr069_service,
    vlan_service,
    vpn_service,
)

_ADMIN = User(id=1, username="uji", full_name="Uji", role="admin")
_USER = User(id=2, username="uji2", full_name="Uji2", role="user",
             admin_id=1)
_SUPER = User(id=3, username="uji3", full_name="Uji3", role="superadmin")


def _client():
    return TestClient(app, raise_server_exceptions=False)


# --- A157-3: parameter query tak dikenal -----------------------------------


def test_query_tak_dikenal_422_dengan_sesi():
    r = _client().get("/api/onus?bogus=1",
                      headers={"Authorization": "Bearer x"})
    assert r.status_code == 422
    assert "bogus" in r.json()["detail"]


def test_query_tak_dikenal_tanpa_sesi_tetap_401():
    # Urutan lama dipertahankan: tanpa sesi, rute ber-auth menjawab
    # 401 sebelum validasi parameter (sama seperti page=abc).
    r = _client().get("/api/onus?bogus=1")
    assert r.status_code == 401


def test_query_alias_sah_lolos_nama_field_ditolak():
    c = _client()
    # Alias "status" sah: lolos gerbang query, gagal di auth.
    r = c.get("/api/onus?status=online",
              headers={"Authorization": "Bearer x"})
    assert r.status_code == 401
    # Nama field "onu_status" bukan alias yang diterima FastAPI:
    # sebelumnya diabaikan diam-diam (daftar tanpa saringan).
    r = c.get("/api/onus?onu_status=online",
              headers={"Authorization": "Bearer x"})
    assert r.status_code == 422
    assert "onu_status" in r.json()["detail"]


def test_query_tak_dikenal_rute_publik_422():
    r = _client().post("/api/auth/login?bogus=1",
                       json={"username": "x", "password": "y"})
    assert r.status_code == 422
    assert "bogus" in r.json()["detail"]


def test_query_tak_dikenal_sse_422():
    r = _client().get("/api/stream/jobs?token=x&bogus=1")
    assert r.status_code == 422
    assert "bogus" in r.json()["detail"]


def test_query_options_preflight_tidak_digerbangi():
    r = _client().options(
        "/api/onus?bogus=1",
        headers={"Origin": "http://contoh.test",
                 "Access-Control-Request-Method": "GET"})
    assert r.status_code != 422


def test_query_sah_tetap_lolos():
    r = _client().get("/api/jobs?limit=5&status=pending",
                      headers={"Authorization": "Bearer x"})
    assert r.status_code == 401  # lolos gerbang query, gagal auth


# --- filter onu_type --------------------------------------------------------


def _filters(**overrides):
    kwargs = dict(sort="serial", signal=None, q=None)
    kwargs.update(overrides)
    return onu_service._validate_search_filters(**kwargs)


@pytest.mark.parametrize("values", [
    ["  "], [""], ["F609\x00"], ["F6\n09"], ["x" * 51], [None], [5],
])
def test_filter_onu_type_bentuk_tidak_sah_422(values):
    with pytest.raises(ValidationAppError):
        _filters(onu_types=values)


def test_filter_onu_type_tunggal_kosong_422():
    with pytest.raises(ValidationAppError):
        _filters(onu_type="   ")


def test_filter_onu_type_kanonis_dedupe():
    f = _filters(onu_types=[" f609 ", "F609", "none", "NONE", "HG8145V5"])
    assert f["onu_types"] == ["f609", "none", "HG8145V5"]


class _QueueDb:
    """Sesi fake: tiap execute menjawab daftar baris berikutnya."""

    def __init__(self, *row_lists):
        self.statements = []
        self._queue = list(row_lists)

    async def execute(self, stmt, *_a, **_kw):
        self.statements.append(stmt)
        rows = self._queue.pop(0) if self._queue else []
        return iter(rows)


async def test_filter_onu_type_hantu_404():
    db = _QueueDb([])
    with pytest.raises(NotFoundError, match="ONU type HANTU not found"):
        await onu_service._validate_filter_existence(
            db, _SUPER, _filters(onu_types=["HANTU"]))
    assert len(db.statements) == 1


async def test_filter_onu_type_kanonisasi_ejaan_tersimpan():
    db = _QueueDb([("ONU Type", "F609")])
    f = _filters(onu_types=["f609"])
    await onu_service._validate_filter_existence(db, _SUPER, f)
    assert f["onu_types"] == ["F609"]


async def test_filter_onu_type_dua_ejaan_perangkat():
    db = _QueueDb([("ONU Type", "f609"), ("ONU Type", "F609")])
    f = _filters(onu_types=["F609"])
    await onu_service._validate_filter_existence(db, _SUPER, f)
    assert f["onu_types"] == ["F609", "f609"]


async def test_filter_onu_type_katalog_saja_lolos():
    # Tipe ada di katalog global walau belum ada ONU memakainya:
    # hasil kosong jujur, sama seperti filter VLAN tanpa pemakai.
    db = _QueueDb([("ONU Type", "ALL-ONT")])
    f = _filters(onu_types=["all-ont", "none"])
    await onu_service._validate_filter_existence(db, _SUPER, f)
    assert f["onu_types"] == ["none", "ALL-ONT"]


async def test_filter_onu_type_none_tanpa_query():
    db = _QueueDb()
    await onu_service._validate_filter_existence(
        db, _SUPER, _filters(onu_types=["none"]))
    assert db.statements == []


async def test_filter_onu_type_galat_sesudah_olt():
    # Urutan galat lama tidak berubah: OLT hilang dilaporkan dulu.
    db = _QueueDb([("Zone", 5)])
    with pytest.raises(NotFoundError, match="OLT 4 not found"):
        await onu_service._validate_filter_existence(
            db, _SUPER, _filters(onu_types=["HANTU"], zone_ids=["5"]),
            olt_ids=[4])


# --- allowlist job_type service ---------------------------------------------


async def test_enqueue_olt_job_tipe_asing_422(monkeypatch):
    called = {}

    async def fake_get(db, olt_id, user):
        return SimpleNamespace(id=olt_id)

    async def fake_enqueue(db, job_type, **kw):
        called["job_type"] = job_type
        return SimpleNamespace(id=5)

    monkeypatch.setattr(olt_service, "get_olt_for_action", fake_get)
    monkeypatch.setattr(olt_service.job_service, "enqueue", fake_enqueue)
    with pytest.raises(ValidationAppError):
        await olt_service.enqueue_olt_job(object(), 7, "delete_onu", _ADMIN)
    assert called == {}


async def test_enqueue_olt_job_tipe_bukan_teks_422(monkeypatch):
    async def fake_get(db, olt_id, user):
        return SimpleNamespace(id=olt_id)

    monkeypatch.setattr(olt_service, "get_olt_for_action", fake_get)
    with pytest.raises(ValidationAppError):
        await olt_service.enqueue_olt_job(object(), 7, ["sync"], _ADMIN)


async def test_enqueue_olt_job_tipe_sah_lolos(monkeypatch):
    async def fake_get(db, olt_id, user):
        return SimpleNamespace(id=olt_id)

    async def fake_enqueue(db, job_type, **kw):
        return SimpleNamespace(id=5)

    class _Db:
        async def commit(self):
            pass

    monkeypatch.setattr(olt_service, "get_olt_for_action", fake_get)
    monkeypatch.setattr(olt_service.job_service, "enqueue", fake_enqueue)
    job_id = await olt_service.enqueue_olt_job(
        _Db(), 7, "sync_unconfigured", _USER)
    assert job_id == 5


def _patch_onu_enqueue(monkeypatch, captured):
    onu = SimpleNamespace(id=22, olt_id=2, serial_number="ZTEG12345678",
                          config_state="success", onu_index=5)

    async def fake_scoped(db, onu_id, scope):
        return onu, SimpleNamespace(id=9)

    async def fake_states(db, olt_ids):
        return {2: (True, None)}

    async def fake_gate(db, onu_, job_type):
        captured["gate"] = job_type

    async def fake_enqueue(db, job_type, olt_id, onu_id, payload, created_by):
        captured.update(job_type=job_type, payload=payload)
        return SimpleNamespace(id=77)

    class _Db:
        async def commit(self):
            pass

    monkeypatch.setattr(onu_service.onu_repo, "get_scoped_onu_with_pon",
                        fake_scoped)
    monkeypatch.setattr(onu_service, "_olt_states", fake_states)
    monkeypatch.setattr(onu_service, "_check_onu_job_gate", fake_gate)
    monkeypatch.setattr(onu_service, "ensure_writes_allowed", lambda: None)
    monkeypatch.setattr(onu_service.job_service, "enqueue", fake_enqueue)
    return _Db()


async def test_enqueue_onu_job_tipe_olt_422(monkeypatch):
    captured = {}
    db = _patch_onu_enqueue(monkeypatch, captured)
    with pytest.raises(ValidationAppError):
        await onu_service.enqueue_onu_job_by_id(
            db, 22, "sync_olt_metrics", _ADMIN, {})
    assert "job_type" not in captured


async def test_enqueue_onu_job_payload_asing_422(monkeypatch):
    captured = {}
    db = _patch_onu_enqueue(monkeypatch, captured)
    with pytest.raises(ValidationAppError, match="vlan_id"):
        await onu_service.enqueue_onu_job_by_id(
            db, 22, "reboot_onu", _ADMIN, {"vlan_id": 3})
    assert "job_type" not in captured


async def test_enqueue_onu_job_payload_bukan_dict_422(monkeypatch):
    captured = {}
    db = _patch_onu_enqueue(monkeypatch, captured)
    with pytest.raises(ValidationAppError):
        await onu_service.enqueue_onu_job_by_id(
            db, 22, "reboot_onu", _ADMIN, ["x"])
    assert "job_type" not in captured


async def test_enqueue_onu_job_payload_sah_lolos(monkeypatch):
    captured = {}
    db = _patch_onu_enqueue(monkeypatch, captured)
    job_id = await onu_service.enqueue_onu_job_by_id(
        db, 22, "set_state", _ADMIN, {"enabled": True})
    assert job_id == 77
    assert captured["payload"] == {"enabled": True}


async def test_enqueue_bulk_tipe_asing_422(monkeypatch):
    monkeypatch.setattr(onu_service, "ensure_writes_allowed", lambda: None)

    async def fake_resolve(db, serials, user):
        return {}, set()

    async def fake_states(db, olt_ids):
        return {}

    monkeypatch.setattr(onu_service, "_resolve_enqueue_targets", fake_resolve)
    monkeypatch.setattr(onu_service, "_olt_states", fake_states)
    with pytest.raises(ValidationAppError):
        await onu_service.enqueue_bulk(
            object(), ["ZTEG12345678"], "sync_olt_metrics", _ADMIN, {})


# --- A157-7: 202 job async ---------------------------------------------------


def _override_auth_and_db():
    async def fake_db():
        yield object()

    app.dependency_overrides[get_db] = fake_db
    app.dependency_overrides[get_current_user] = lambda: _ADMIN
    app.dependency_overrides[vlans_router.manager] = lambda: _ADMIN


def _clear_overrides():
    app.dependency_overrides.clear()


def test_aksi_onu_berjob_202(monkeypatch):
    async def fake_run(db, onu_id, kind, body, user):
        return {"ok": True, "executed": False, "job_id": 9,
                "detail": "job reboot_onu #9 created", "commands": []}

    monkeypatch.setattr(onu_action_service, "run_action", fake_run)
    _override_auth_and_db()
    try:
        r = _client().post("/api/onus/5/actions/reboot",
                           json={"confirm": True})
    finally:
        _clear_overrides()
    assert r.status_code == 202
    assert r.json()["job_id"] == 9


def test_aksi_onu_langsung_200(monkeypatch):
    async def fake_run(db, onu_id, kind, body, user):
        return {"ok": True, "executed": True, "job_id": None,
                "detail": "selesai", "commands": []}

    monkeypatch.setattr(onu_action_service, "run_action", fake_run)
    _override_auth_and_db()
    try:
        r = _client().post("/api/onus/5/actions/external-id",
                           json={"confirm": True, "external_id": "X1"})
    finally:
        _clear_overrides()
    assert r.status_code == 200


def test_hapus_vlan_sinkron_200_berjob_202(monkeypatch):
    _override_auth_and_db()
    try:
        async def fake_delete_none(db, vlan_db_id, user):
            return None

        monkeypatch.setattr(vlan_service, "delete_vlan", fake_delete_none)
        r = _client().delete("/api/vlans/5")
        assert r.status_code == 200
        assert r.json() == {"job_id": None}

        async def fake_delete_job(db, vlan_db_id, user):
            return 7

        monkeypatch.setattr(vlan_service, "delete_vlan", fake_delete_job)
        r = _client().delete("/api/vlans/5")
        assert r.status_code == 202
        assert r.json() == {"job_id": 7}
    finally:
        _clear_overrides()


# --- getter service gerbang peran -------------------------------------------


async def test_list_profiles_tr069_butuh_manager():
    with pytest.raises(ForbiddenError):
        (await tr069_service.list_profiles_page(object(), _USER))[0]


async def test_list_tunnels_vpn_butuh_manager():
    with pytest.raises(ForbiddenError):
        await vpn_service.list_tunnels(object(), _USER)


async def test_get_retention_jalur_api_butuh_manager():
    with pytest.raises(ForbiddenError):
        await graph_data_service.get_retention(object(), user=_USER)


async def test_get_retention_internal_tanpa_user_tetap_jalan():
    class _Db:
        async def get(self, model, key):
            return None

    out = await graph_data_service.get_retention(_Db())
    assert out.traffic == graph_data_service.DEFAULT_RETENTION["traffic"]
