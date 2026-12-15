"""Putaran 253 A/B — sensor token log akses + audit API/lapisan data.

A253-1: token SSE (dan token unduh VPN) tidak lagi tercatat utuh
di log akses uvicorn. Observasi putaran 252 menemukan satu baris
log akses memuat token SSE utuh: uvicorn mencatat path+query
apa adanya, dan EventSource memaksa token lewat query string.
Token SSE sekali pakai berumur 120 detik, tetapi token unduh
VPN (mikrotik-script ?token= dan /api/vpn-cert/{filename}/{token})
berumur panjang selama api_token tidak dirotasi. Filter
AccessLogRedactionFilter menyensor ketiganya di logger
uvicorn.access sebelum handler memformat record; kontrak API
dan frontend tidak berubah.
"""

import io
import logging

from app.core.log_redaction import (
    AccessLogRedactionFilter,
    install_access_log_redaction,
    redact_path_with_query,
)

SSE_PATH = "/api/stream/jobs?token=eyJhbGciOiJIUzI1NiJ9.payload.sig"
SCRIPT_PATH = "/api/settings/vpn-tunnels/7/mikrotik-script?token=abc123secret"
CERT_PATH = "/api/vpn-cert/mikrotik-1.key/deadbeefsecret"


def test_sse_token_query_is_redacted():
    out = redact_path_with_query(SSE_PATH)
    assert "eyJhbGciOiJIUzI1NiJ9" not in out
    assert out == "/api/stream/jobs?token=[REDACTED]"


def test_vpn_script_token_query_is_redacted():
    out = redact_path_with_query(SCRIPT_PATH)
    assert "abc123secret" not in out
    assert out.endswith("?token=[REDACTED]")


def test_vpn_cert_path_token_is_redacted_filename_kept():
    out = redact_path_with_query(CERT_PATH)
    assert "deadbeefsecret" not in out
    assert out == "/api/vpn-cert/mikrotik-1.key/[REDACTED]"


def test_other_params_and_paths_untouched():
    path = "/api/onus?status=online&page=2&q=HWTC"
    assert redact_path_with_query(path) == path
    assert redact_path_with_query("/api/dashboard") == "/api/dashboard"
    # Param lain di samping token tetap utuh, token tetap tersensor.
    out = redact_path_with_query("/api/stream/jobs?x=1&token=zzz&y=2")
    assert out == "/api/stream/jobs?x=1&token=[REDACTED]&y=2"
    # Token kosong tidak mengubah bentuk baris log.
    assert redact_path_with_query("/api/stream/jobs?token=") == \
        "/api/stream/jobs?token=[REDACTED]"


def _uvicorn_record(path: str) -> logging.LogRecord:
    # Bentuk persis uvicorn 0.34 h11/httptools:
    # access_logger.info('%s - "%s %s HTTP/%s" %d', client,
    # method, get_path_with_query_string(scope), version, status)
    return logging.LogRecord(
        name="uvicorn.access", level=logging.INFO, pathname="",
        lineno=0, msg='%s - "%s %s HTTP/%s" %d',
        args=("127.0.0.1:50000", "GET", path, "1.1", 200),
        exc_info=None)


def test_filter_redacts_uvicorn_access_record():
    record = _uvicorn_record(SSE_PATH)
    assert AccessLogRedactionFilter().filter(record) is True
    rendered = record.getMessage()
    assert "eyJhbGciOiJIUzI1NiJ9" not in rendered
    assert 'GET /api/stream/jobs?token=[REDACTED] HTTP/1.1" 200' in rendered


def test_filter_redacts_cert_record_and_keeps_clean_record():
    record = _uvicorn_record(CERT_PATH)
    AccessLogRedactionFilter().filter(record)
    assert "deadbeefsecret" not in record.getMessage()
    clean = _uvicorn_record("/api/onus?status=los")
    AccessLogRedactionFilter().filter(clean)
    assert "/api/onus?status=los" in clean.getMessage()


def test_install_is_idempotent_and_logger_output_is_redacted():
    install_access_log_redaction()
    install_access_log_redaction()
    logger = logging.getLogger("uvicorn.access")
    filters = [f for f in logger.filters
               if isinstance(f, AccessLogRedactionFilter)]
    assert len(filters) == 1

    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(logging.Formatter("%(message)s"))
    old_level, old_propagate = logger.level, logger.propagate
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    try:
        logger.handle(_uvicorn_record(SSE_PATH))
    finally:
        logger.removeHandler(handler)
        logger.setLevel(old_level)
        logger.propagate = old_propagate
    out = stream.getvalue()
    assert "eyJhbGciOiJIUzI1NiJ9" not in out
    assert "token=[REDACTED]" in out


def test_app_import_installs_redaction():
    # Mengimpor aplikasi (jalur uvicorn memuat app) memasang
    # sensor pada logger akses sebelum permintaan pertama.
    import app.main  # noqa: F401

    logger = logging.getLogger("uvicorn.access")
    assert any(isinstance(f, AccessLogRedactionFilter)
               for f in logger.filters)


# --- A253-1..4: higiene kontrak API -------------------------------------
#
# A253-1 Cache-Control no-store pada daftar/detail log, daftar ONU,
# dan dashboard (respons sensitif yang terlewat pola R9).
# A253-2 response_model kecil untuk pon_admin, VLAN ports/push/
# delete, dan customer-id-taken (kawat tidak berubah).
# A253-3 batas panjang parameter token/nama/port dan kinds grafik.
# A253-4 paginasi opsional daftar device TR-069 + X-Total-Count.

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.db import get_db
from app.core.deps import get_current_user
from app.main import app
from app.schemas.activity_log import LogPage, LogRow
from app.schemas.tr069 import Tr069DeviceRow
from app.services import (
    activity_log_service,
    dashboard_service,
    olt_service,
    onu_service,
    tr069_service,
    vlan_service,
)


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


def _log_row() -> LogRow:
    return LogRow(
        id=1, created_at=datetime.now(UTC), username="op",
        action="onu.read_status", category="service", olt_id=1,
        olt_name="OLT", onu_id=2, onu_serial="HWTC1",
        entity_type="onu", entity_id="2", success=True,
        raw_command="show x", raw_output="ok", has_raw=True)


async def test_logs_list_and_detail_are_no_store(client, authed, monkeypatch):
    async def _search(db, user, **kw):
        return LogPage(items=[_log_row()], total=1, page=1, size=50)

    async def _get(db, user, log_id):
        return _log_row()

    monkeypatch.setattr(activity_log_service, "search_logs", _search)
    monkeypatch.setattr(activity_log_service, "get_log", _get)
    r = await client.get("/api/logs")
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-store"
    r = await client.get("/api/logs/1")
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-store"


async def test_dashboard_and_onu_list_are_no_store(client, authed, monkeypatch):
    async def _summary(db, user):
        # Bentuk sah DashboardOut (putaran 256 memasang
        # response_model): fake lama {"ok": True} kini ditolak
        # validasi respons sebagaimana service rusak sungguhan.
        return {"olt_by_status": {}, "onu_by_status": {},
                "onu_by_signal": {}, "unconfigured": 0,
                "last_poll_at": None, "olts": [],
                "recent_activity": [], "attention": [],
                "attention_total": 0, "attention_by_kind": {}}

    async def _search(db, user, **kw):
        return [], 0

    monkeypatch.setattr(dashboard_service, "summary", _summary)
    monkeypatch.setattr(onu_service, "search_onus", _search)
    r = await client.get("/api/dashboard")
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-store"
    r = await client.get("/api/onus")
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-store"


async def test_job_endpoints_keep_wire_shape_with_models(
        client, authed, monkeypatch):
    async def _pon_admin(db, olt_id, slot, port, enabled, user,
                         confirm=False):
        return 42

    async def _set_ports(db, vlan_id, ports, user):
        return 43

    async def _push(db, vlan_id, user):
        return 44

    async def _delete(db, vlan_id, user):
        return None

    async def _taken(db, customer_id, user):
        return True

    monkeypatch.setattr(olt_service, "set_pon_admin", _pon_admin)
    monkeypatch.setattr(vlan_service, "set_ports", _set_ports)
    monkeypatch.setattr(vlan_service, "push_vlan", _push)
    monkeypatch.setattr(vlan_service, "delete_vlan", _delete)
    monkeypatch.setattr(onu_service, "customer_id_taken", _taken)

    r = await client.post("/api/olts/1/pon-ports/1/1/admin",
                          json={"enabled": True})
    assert r.status_code == 202 and r.json() == {"job_id": 42}
    r = await client.put("/api/vlans/5/ports",
                         json={"ports": {"gei_1/1/1": "tagged"}})
    assert r.status_code == 202 and r.json() == {"job_id": 43}
    r = await client.post("/api/vlans/5/push")
    assert r.status_code == 202 and r.json() == {"job_id": 44}
    r = await client.delete("/api/vlans/5")
    assert r.status_code == 200 and r.json() == {"job_id": None}
    r = await client.get("/api/onus/customer-id-taken?customer_id=C1")
    assert r.status_code == 200 and r.json() == {"taken": True}


def test_job_endpoints_declare_response_models():
    from app.routers.vlans import VlanDeleted
    from app.schemas.olt import JobAccepted
    from app.schemas.onu import CustomerIdTaken

    by_path = {(r.path, m): r for r in app.routes
               for m in getattr(r, "methods", ()) or ()}
    assert by_path[("/api/olts/{olt_id}/pon-ports/{slot}/{port}/admin",
                    "POST")].response_model is JobAccepted
    assert by_path[("/api/vlans/{vlan_db_id}/ports",
                    "PUT")].response_model is JobAccepted
    assert by_path[("/api/vlans/{vlan_db_id}/push",
                    "POST")].response_model is JobAccepted
    assert by_path[("/api/vlans/{vlan_db_id}",
                    "DELETE")].response_model is VlanDeleted
    assert by_path[("/api/onus/customer-id-taken",
                    "GET")].response_model is CustomerIdTaken


async def test_oversized_token_and_name_params_are_422(
        client, authed):
    r = await client.get("/api/stream/jobs?token=" + "x" * 600)
    assert r.status_code == 422
    r = await client.get(
        "/api/settings/vpn-tunnels/1/mikrotik-script?token=" + "x" * 200)
    assert r.status_code == 422
    r = await client.get("/api/vpn-cert/" + "a" * 81 + "/tok")
    assert r.status_code == 422
    r = await client.post(
        "/api/olts/1/interfaces/" + "x" * 65 + "/config", json={})
    assert r.status_code == 422
    r = await client.post(
        "/api/settings/graph-data/delete",
        json={"kinds": ["traffic", "signal", "traffic"],
              "date_from": "2026-01-01", "date_to": "2026-01-02"})
    assert r.status_code == 422


async def test_tr069_devices_optional_pagination(client, authed, monkeypatch):
    def _row(i):
        return Tr069DeviceRow(
            device_id=f"d{i}", serial_number=None, manufacturer=None,
            model=None, software_version=None, last_inform=None,
            optical_power=None, onu_id=None, onu_name=None,
            config_method=None)

    async def _devices(db, user, limit=None, offset=0):
        # Router kini memanggil list_devices_page (B256-2:
        # pemotongan halaman di service sebelum ringkasan
        # dibangun); perilaku kawat yang dinilai tes ini sama.
        rows = [_row(i) for i in range(5)]
        page = rows[offset:] if limit is None else rows[offset:offset + limit]
        return page, len(rows)

    monkeypatch.setattr(tr069_service, "list_devices_page", _devices)
    r = await client.get("/api/settings/tr069/devices")
    assert r.status_code == 200
    assert r.headers["x-total-count"] == "5"
    assert len(r.json()) == 5
    r = await client.get("/api/settings/tr069/devices?limit=2&offset=1")
    assert r.status_code == 200
    assert r.headers["x-total-count"] == "5"
    assert [d["device_id"] for d in r.json()] == ["d1", "d2"]
    r = await client.get("/api/settings/tr069/devices?limit=0")
    assert r.status_code == 422


# --- B253-1/2/4: lapisan data -------------------------------------------
#
# B253-1 hitung ulang primer VLAN: satu UPDATE per nilai primer
# baru, bukan per baris ONU.
# B253-2 exists_serial satu probe upper() (indeks ekspresi
# ix_onus_upper_serial_olt_active), bukan dua probe berurutan.
# B253-4 indeks FK preset (onu_type_id/zone_id/splitter_id),
# migrasi e2130a000050 satu head.

import re
from pathlib import Path

from app.repositories import onu_repo
from app.services import vlan_service


class _FakeResult:
    def __init__(self, rows=(), rowcount=0):
        self._rows = list(rows)
        self.rowcount = rowcount

    def all(self):
        return self._rows


class _FakeDb:
    """db stub: select dijawab antrean, UPDATE dicatat dari
    parameter terkompilasi (rowcount = jumlah id IN)."""

    def __init__(self, select_rows):
        self._selects = list(select_rows)
        self.updates: list[dict] = []
        self.scalars: list[str] = []

    async def execute(self, stmt):
        from sqlalchemy import Update

        if isinstance(stmt, Update):
            params = dict(stmt.compile().params)
            self.updates.append(params)
            ids = next((v for v in params.values()
                        if isinstance(v, (list, tuple))), None)
            return _FakeResult(rowcount=len(ids) if ids else 1)
        return _FakeResult(rows=self._selects.pop(0))

    async def scalar(self, stmt):
        self.scalars.append(
            str(stmt.compile(compile_kwargs={"literal_binds": True})))
        return None


async def test_primary_recompute_groups_updates_by_new_primary():
    candidates = [
        SimpleNamespace(id=1, olt_id=1, vlan_id=9,
                        service_vlan_ids=[100, 200]),
        SimpleNamespace(id=2, olt_id=1, vlan_id=9,
                        service_vlan_ids=[100, 200]),
        SimpleNamespace(id=3, olt_id=1, vlan_id=9,
                        service_vlan_ids=[100, 200]),
        SimpleNamespace(id=4, olt_id=1, vlan_id=9,
                        service_vlan_ids=[100]),
        SimpleNamespace(id=5, olt_id=1, vlan_id=9,
                        service_vlan_ids=[100]),
        SimpleNamespace(id=6, olt_id=1, vlan_id=21,
                        service_vlan_ids=[200]),
    ]
    master_rows = [(9, 100, None, "management", True),
                   (21, 200, None, "internet", True)]
    db = _FakeDb([candidates, master_rows])
    vlan = SimpleNamespace(id=9, vlan_id=100, olt_id=None)

    changed = await vlan_service._recompute_primaries_after_type_change(
        db, vlan)

    assert changed == 5
    # Dua nilai primer baru (21 dan None) = dua UPDATE, bukan lima.
    assert len(db.updates) == 2
    assert {u.get("vlan_id") for u in db.updates} == {21, None}


async def test_exists_serial_is_one_upper_probe():
    db = _FakeDb([])
    assert await onu_repo.exists_serial(db, 7, "hwtc123") is False
    assert len(db.scalars) == 1
    assert "upper(onus.serial_number)" in db.scalars[0].lower()
    db2 = _FakeDb([])
    await onu_repo.exists_serial(db2, 7, "HWTC123", exclude_id=5)
    assert len(db2.scalars) == 1
    assert "onus.id != 5" in db2.scalars[0]


def test_preset_fk_indexes_and_migration_head():
    from app.models.onu_preset import OnuPreset

    names = {ix.name for ix in OnuPreset.__table__.indexes}
    assert {"ix_onu_presets_onu_type_id", "ix_onu_presets_zone_id",
            "ix_onu_presets_splitter_id"} <= names

    versions = Path(__file__).resolve().parents[1] / "alembic" / "versions"
    revisions, downs = {}, set()
    for path in versions.glob("*.py"):
        revision = down = None
        for line in path.read_text().splitlines():
            if line.startswith("revision") and "=" in line:
                revision = line.split("=", 1)[1].strip().strip("\"'")
            if line.startswith("down_revision") and "=" in line:
                down = line.split("=", 1)[1].strip().strip("\"'")
        if revision:
            revisions[revision] = down
            if down and down != "None":
                downs.add(down)
    assert revisions.get("e2130a000050") == "e2130a000049"
    # Head bergerak ke e2130a000056 pada putaran 277.
    assert set(revisions) - downs == {"e2130a000085"}  # head indeks nama speed profile ASCII putaran 676

    text = (versions / "e2130a000050_preset_fk_indexes.py").read_text()
    for name in ("ix_onu_presets_onu_type_id", "ix_onu_presets_zone_id",
                 "ix_onu_presets_splitter_id"):
        assert f'op.create_index("{name}"' in text
        assert f'op.drop_index("{name}"' in text


# --- A253-5: pesan cooldown 429 tidak pernah "1 seconds" -------------
# Temuan frontend putaran 253: pesan lockout auth berbunyi "Try again
# in 1 seconds" saat sisa kunci 1 detik. Empat pesan 429 (lockout
# login, uji koneksi OLT, deteksi community, baca IP ONU) kini memakai
# satu helper seconds_phrase dari app.core.exceptions.


def test_seconds_phrase_singular_and_plural():
    from app.core.exceptions import seconds_phrase

    assert seconds_phrase(1) == "1 second"
    assert seconds_phrase(2) == "2 seconds"
    assert seconds_phrase(900) == "900 seconds"


def test_cooldown_messages_use_seconds_phrase():
    from pathlib import Path

    services = Path(__file__).resolve().parent.parent / "app" / "services"
    for name in ("auth_service.py", "olt_service.py",
                 "onu_action_service.py"):
        text = (services / name).read_text()
        assert "seconds_phrase(" in text, name
        assert "} seconds" not in text, name
