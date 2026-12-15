"""Putaran 256 A/B — response_model dashboard/config-options/actions/
refresh-ip/VPN-sync, no-store yang terlewat, paginasi splitters di
query, dan ringkasan device TR-069 hanya untuk halaman.

A256-1/2: endpoint dict bebas tidak lagi meneruskan field asing
service ke kawat; rx perhatian dashboard terkoersi FiniteFloat
(Decimal menjadi angka JSON, NaN menjadi None, bukan token NaN).
A256-3: respons ber-token/kata sandi sementara/data pelanggan yang
belum no-store kini no-store pola A253-1.
B256-1: limit/offset splitters dijalankan repo sebagai
LIMIT/OFFSET + COUNT, bukan potong daftar penuh di Python.
B256-2: halaman device TR-069 hanya membangun device_list_row
untuk baris halaman; total dan urutan sama seperti daftar penuh.
"""

from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.db import get_db
from app.core.deps import get_current_user
from app.core.exceptions import ValidationAppError
from app.main import app
from app.schemas.job import JobOut
from app.schemas.tr069 import Tr069DeviceRow
from app.schemas.vpn import VpnListOut
from app.services import (
    auth_service,
    dashboard_service,
    job_service,
    master_data_service,
    onu_action_service,
    onu_service,
    onu_traffic_history_service,
    tr069_service,
    user_service,
    vpn_service,
)


@pytest.fixture
async def client():
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport,
                           base_url="http://test") as ac:
        yield ac


def _override(role: str):
    async def _fake_db():
        yield SimpleNamespace()

    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
        id=1, role=role, admin_id=None)
    app.dependency_overrides[get_db] = _fake_db


@pytest.fixture
def authed():
    _override("admin")
    yield
    app.dependency_overrides.pop(get_current_user, None)
    app.dependency_overrides.pop(get_db, None)


@pytest.fixture
def superadmin():
    _override("superadmin")
    yield
    app.dependency_overrides.pop(get_current_user, None)
    app.dependency_overrides.pop(get_db, None)


def _dashboard_payload() -> dict:
    return {
        "olt_by_status": {"online": 2},
        "onu_by_status": {"online": 5, "los": 1},
        "onu_by_signal": {"good": 4, "critical": 1},
        "unconfigured": 3,
        "last_poll_at": datetime.now(UTC),
        "olts": [],
        "recent_activity": [],
        "attention": [
            {"onu_id": 1, "serial_number": "HWTC1",
             "customer_name": "Cust", "status": "los",
             "admin_state": "enabled", "kind": "los",
             "rx_power_dbm": Decimal("-22.80"),
             "last_down_reason": None, "last_down_at": None,
             "olt_id": 9, "olt_name": "OLT", "slot": 1, "port": 2,
             "olt_password": "bocor"},
            {"onu_id": 2, "serial_number": "HWTC2",
             "customer_name": None, "status": "online",
             "admin_state": "enabled", "kind": "weak",
             "rx_power_dbm": float("nan"),
             "last_down_reason": None, "last_down_at": None,
             "olt_id": 9, "olt_name": "OLT", "slot": 1, "port": 3},
        ],
        "attention_total": 2,
        "attention_by_kind": {"los": 1, "weak": 1},
        "password_hash": "bocor",
    }


async def test_dashboard_response_model_filters_and_coerces(
        client, authed, monkeypatch):
    async def _summary(db, user):
        return _dashboard_payload()

    monkeypatch.setattr(dashboard_service, "summary", _summary)
    r = await client.get("/api/dashboard")
    assert r.status_code == 200
    assert "password_hash" not in r.text
    assert "olt_password" not in r.text
    assert "NaN" not in r.text
    body = r.json()
    assert body["attention"][0]["rx_power_dbm"] == -22.8
    assert isinstance(body["attention"][0]["rx_power_dbm"], float)
    assert body["attention"][1]["rx_power_dbm"] is None
    assert body["attention_total"] == 2
    assert r.headers["cache-control"] == "no-store"


async def test_config_options_and_actions_response_models(
        client, authed, monkeypatch):
    async def _options(db, onu_id, user):
        return {
            "vlans": [{"number": 100, "name": "DATA",
                       "is_management": False, "has_egress": True,
                       "secret": "x"}],
            "zones": [{"id": 1, "name": "Z1"}],
            "splitters": [{"id": 2, "name": "SP1", "zone_id": 1,
                           "ports": 8}],
            "sectors": [{"id": 1, "name": "Z1"}],
            "speed_profiles": [{"id": 3, "name": "10M",
                                "direction": "down", "speed_kbps": 10240,
                                "pushed": True}],
            "onu_types": [{"id": 4, "name": "HG8145"}],
            "wan_modes": ["pppoe"],
            "olt_password": "bocor",
        }

    async def _actions(db, onu_id, user):
        return {"actions": [
            {"kind": "reboot", "supported": True,
             "writes_device": True, "note": None, "secret": "x"}],
            "olt_password": "bocor"}

    monkeypatch.setattr(onu_action_service, "config_options", _options)
    monkeypatch.setattr(onu_action_service, "list_actions", _actions)
    r = await client.get("/api/onus/7/config-options")
    assert r.status_code == 200
    assert "olt_password" not in r.text and "secret" not in r.text
    assert r.json()["speed_profiles"][0]["speed_kbps"] == 10240
    assert r.json()["vlans"][0]["number"] == 100
    assert r.headers["cache-control"] == "no-store"
    r = await client.get("/api/onus/7/actions")
    assert r.status_code == 200
    assert "olt_password" not in r.text and "secret" not in r.text
    assert r.json()["actions"][0]["kind"] == "reboot"
    assert r.headers["cache-control"] == "no-store"


async def test_refresh_ip_response_model_and_no_store(
        client, authed, monkeypatch):
    async def _refresh(db, onu_id, user):
        return {"ip_address": "10.0.0.5", "wan_ip_address": None,
                "olt_password": "bocor"}

    monkeypatch.setattr(onu_action_service, "refresh_ip", _refresh)
    r = await client.post("/api/onus/7/refresh-ip")
    assert r.status_code == 200
    assert r.json() == {"ip_address": "10.0.0.5",
                        "wan_ip_address": None}
    assert r.headers["cache-control"] == "no-store"


async def test_vpn_sync_response_model_and_no_store(
        client, superadmin, monkeypatch):
    async def _sync(db, **kw):
        return {"total": 2, "connected": 1, "disconnected": 1,
                "status_log_readable": True,
                "route_failures": ["mikrotik-1"],
                "api_token": "bocor"}

    monkeypatch.setattr(vpn_service, "sync_status", _sync)
    r = await client.post("/api/settings/vpn-tunnels/sync")
    assert r.status_code == 200
    assert "api_token" not in r.text
    assert r.json()["route_failures"] == ["mikrotik-1"]
    assert r.headers["cache-control"] == "no-store"


async def test_login_and_setup_tokens_are_no_store(client, monkeypatch):
    async def _login(db, username, password, ip):
        return "token-abc"

    async def _needs(db):
        return True

    async def _setup(db, username, full_name, password):
        return "token-def"

    monkeypatch.setattr(auth_service, "login", _login)
    monkeypatch.setattr(auth_service, "needs_setup", _needs)
    monkeypatch.setattr(auth_service, "setup", _setup)
    r = await client.post("/api/auth/login",
                          json={"username": "op", "password": "x"})
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-store"
    r = await client.post("/api/auth/setup", json={
        "username": "operator", "full_name": "Op", "password": "x",
        "password_confirm": "x"})
    # Pembuatan Superadmin pertama = 201 (putaran 296).
    assert r.status_code == 201
    assert r.headers["cache-control"] == "no-store"


async def test_user_endpoints_are_no_store(client, authed, monkeypatch):
    async def _list(db, actor, role, q=None, limit=None, offset=0):
        return [], 0

    async def _reset(db, user_id, actor):
        return "temp-secret"

    monkeypatch.setattr(user_service, "list_users_page", _list)
    monkeypatch.setattr(user_service, "reset_password", _reset)
    r = await client.get("/api/users")
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-store"
    r = await client.post("/api/users/3/reset-password")
    assert r.status_code == 200
    assert r.json()["password"] == "temp-secret"
    assert r.headers["cache-control"] == "no-store"


def _device_row(i: int) -> Tr069DeviceRow:
    return Tr069DeviceRow(
        device_id=f"d{i}", serial_number=f"S{i}", manufacturer="M",
        model="X", software_version="1", last_inform=None,
        optical_power=None, onu_id=None, onu_name=None,
        config_method=None)


async def test_tr069_devices_and_faults_are_no_store(
        client, authed, monkeypatch):
    async def _page(db, user, limit=None, offset=0):
        return [_device_row(1)], 1

    async def _faults(db, user, limit=50, offset=0):
        return [], 0

    monkeypatch.setattr(tr069_service, "list_devices_page", _page,
                        raising=False)
    monkeypatch.setattr(tr069_service, "list_faults_page", _faults)
    r = await client.get("/api/settings/tr069/devices")
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-store"
    assert r.headers["x-total-count"] == "1"
    r = await client.get("/api/settings/tr069/faults")
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-store"


async def test_vpn_list_pending_and_traffic_history_are_no_store(
        client, authed, monkeypatch):
    async def _tunnels(db, user, **_kw):
        return VpnListOut(subnet="10.8.0.0/24", server_host="h",
                          port=1194, enabled=True, total=0,
                          connected=0, disconnected=0, tunnels=[])

    async def _pending(db, olt_id, user, *, limit, offset):
        return [], 0, None

    async def _history(db, serial, range_, user):
        return []

    async def _batch(db, serials, range_, user):
        return []

    monkeypatch.setattr(vpn_service, "list_tunnels", _tunnels)
    # Putaran 318 E: router pending memakai list_pending_page.
    monkeypatch.setattr(onu_service, "list_pending_page", _pending)
    monkeypatch.setattr(onu_traffic_history_service, "history", _history)
    monkeypatch.setattr(onu_traffic_history_service, "history_batch",
                        _batch)
    r = await client.get("/api/settings/vpn-tunnels")
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-store"
    r = await client.get("/api/onus/pending")
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-store"
    r = await client.get("/api/onus/HWTC1/traffic/history")
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-store"
    r = await client.post("/api/onus/traffic/history/batch",
                          json={"serials": ["HWTC1"], "range": "24h"})
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-store"


async def test_job_cancel_is_no_store_like_job_detail(
        client, authed, monkeypatch):
    job = JobOut(id=1, job_type="reboot_onu", status="cancelled",
                 priority=0, payload={}, result=None, olt_id=1,
                 onu_id=2, created_by=1, attempts=0, max_attempts=3,
                 created_at=datetime.now(UTC), started_at=None,
                 finished_at=None, duration_ms=None,
                 error_message=None, error_code=None)

    async def _cancel(db, job_id, scope, viewer=None):
        return job

    monkeypatch.setattr(job_service, "cancel_job", _cancel)
    monkeypatch.setattr(job_service, "redact_job",
                        lambda j, viewer: j)
    r = await client.post("/api/jobs/1/cancel")
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-store"


# --- B256-1 paginasi splitters -------------------------------------------

async def test_splitter_repo_applies_limit_offset_in_query():
    from sqlalchemy.dialects import postgresql

    from app.repositories import master_data_repo as repo

    captured = {}

    class FakeDb:
        async def execute(self, stmt):
            captured["sql"] = str(stmt.compile(
                dialect=postgresql.dialect(),
                compile_kwargs={"literal_binds": True}))
            return []

    rows = (await repo.list_splitters_with_total(
        FakeDb(), None, None, None, None, limit=2, offset=1))[0]
    assert rows == []
    assert "LIMIT 2" in captured["sql"]
    assert "OFFSET 1" in captured["sql"]


def _splitter_tuple(i: int):
    s = SimpleNamespace(
        id=i, code=None, name=f"SP{i}", type="1:8", zone_id=None,
        parent_id=None, olt_id=None, pon_port_id=None, capacity=8,
        ratio=None, location=None, latitude=None, longitude=None,
        insertion_loss_db=None, notes=None,
        created_at=datetime.now(UTC), updated_at=datetime.now(UTC))
    return s, None, None, 0


async def test_splitter_page_service_passes_limit_and_counts(monkeypatch):
    captured = {}

    async def fake_list(_db, _owner, _q, _zone, _scope=None,
                        limit=None, offset=0):
        captured["limit"] = limit
        captured["offset"] = offset
        return [_splitter_tuple(1), _splitter_tuple(2)], 7

    monkeypatch.setattr(master_data_service.repo,
                        "list_splitters_with_total", fake_list)
    viewer = SimpleNamespace(role="superadmin", id=1, admin_id=None)
    rows, total = await master_data_service.list_splitters_page(
        SimpleNamespace(), viewer, None, None, limit=2, offset=1)
    assert total == 7
    assert [r.id for r in rows] == [1, 2]
    assert captured == {"limit": 2, "offset": 1}


async def test_splitter_page_rejects_bad_pagination(monkeypatch):
    async def fake_list(*a, **kw):  # pragma: no cover
        raise AssertionError("repo tidak boleh terpanggil")

    monkeypatch.setattr(master_data_service.repo,
                        "list_splitters_with_total", fake_list)
    viewer = SimpleNamespace(role="superadmin", id=1, admin_id=None)
    for bad in ({"limit": 0}, {"limit": True}, {"limit": 1001},
                {"offset": -1}, {"offset": 1.5}):
        with pytest.raises(ValidationAppError):
            await master_data_service.list_splitters_page(
                SimpleNamespace(), viewer, None, None, **bad)


async def test_splitter_router_pagination_and_total_header(
        client, authed, monkeypatch):
    captured = {}

    async def _page(db, user, q, zone_id, limit=None, offset=0):
        captured["limit"] = limit
        captured["offset"] = offset
        return [], 7

    monkeypatch.setattr(master_data_service, "list_splitters_page",
                        _page, raising=False)
    r = await client.get("/api/splitters?limit=2&offset=1")
    assert r.status_code == 200
    assert r.headers["x-total-count"] == "7"
    assert captured == {"limit": 2, "offset": 1}
    r = await client.get("/api/splitters?limit=0")
    assert r.status_code == 422


# --- B256-2 halaman device TR-069 ----------------------------------------

def _tr069_fakes(monkeypatch, n=5):
    devices = [{"_id": f"d{i}", "serial": f"S{i}"} for i in range(n)]
    calls = {"row": 0}

    class FakeClient:
        async def list_devices(self):
            return devices

    async def _client(db):
        return FakeClient()

    async def _match(db, user, devs):
        return {}

    def _identity(d):
        return d["_id"], d["serial"]

    def _row(d):
        calls["row"] += 1
        return {"device_id": d["_id"], "serial_number": d["serial"],
                "manufacturer": "M", "model": "X",
                "product_class": "X", "software_version": "1",
                "last_inform": None, "optical_power": None}

    monkeypatch.setattr(tr069_service, "_client", _client)
    monkeypatch.setattr(tr069_service, "_match_devices", _match)
    monkeypatch.setattr(tr069_service.acs, "device_identity", _identity)
    monkeypatch.setattr(tr069_service.acs, "device_list_row", _row)
    return calls


class _CommitDb:
    async def commit(self):
        return None


async def test_tr069_devices_page_builds_rows_only_for_page(monkeypatch):
    calls = _tr069_fakes(monkeypatch, n=5)
    viewer = SimpleNamespace(role="superadmin", id=1, admin_id=None)
    rows, total = await tr069_service.list_devices_page(
        _CommitDb(), viewer, limit=2, offset=1)
    assert total == 5
    assert [r["serial_number"] for r in rows] == ["S1", "S2"]
    assert calls["row"] == 2


def test_preset_count_comment_no_longer_claims_dropped_index():
    # B256-3: ix_onus_preset_active dibuang putaran 213 E dan
    # produksi putaran 256 tetap 0 preset / 0 ONU ber-preset_id,
    # jadi komentar _onu_count_join tidak boleh lagi menyebutnya
    # sebagai indeks parsial yang melayani count(FK).
    import inspect

    from app.repositories import master_data_repo

    doc = inspect.getdoc(master_data_repo._onu_count_join) or ""
    assert "uq_onu_splitter_port, ix_onus_preset_active" not in doc
    assert "213" in doc


async def test_tr069_devices_page_without_limit_matches_full_list(
        monkeypatch):
    calls = _tr069_fakes(monkeypatch, n=3)
    viewer = SimpleNamespace(role="superadmin", id=1, admin_id=None)
    rows, total = await tr069_service.list_devices_page(
        _CommitDb(), viewer)
    assert total == 3
    assert [r["serial_number"] for r in rows] == ["S0", "S1", "S2"]
    assert calls["row"] == 3
    # Pembungkus lama tetap mengembalikan daftar penuh.
    full = (await tr069_service.list_devices_page(_CommitDb(), viewer))[0]
    assert [r["serial_number"] for r in full] == ["S0", "S1", "S2"]
