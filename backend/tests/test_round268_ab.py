"""Putaran 268 (rotasi A API + B lapisan data).

A268-1/B268-1: kebijakan kapasitas splitter (audit 2026-10-28,
master_data_service.get_or_create_splitter) menyatakan otorisasi
ke splitter berkapasitas NULL (auto-provision, ratio belum diisi)
HARUS ditolak sampai ratio diisi. _check_authorize hanya menolak
bila splitter_port ikut dikirim; authorize ber-splitter tanpa
port lolos dan menempelkan ONU ke splitter yang kapasitasnya
belum diketahui, dan jalur itu bisa diulang tanpa batas karena
cek jumlah menempel hanya berjalan bila capacity terisi.
_update_info_onu punya celah yang sama saat ONU dipindah ke
splitter berkapasitas NULL tanpa port. Perbaikan: tempelan baru
ke splitter berkapasitas NULL ditolak di kedua jalur; ONU yang
sudah menempel dari sinkron perangkat tetap bisa di-PATCH untuk
field tak terkait (keadaan lama tidak menghalangi edit lain,
pola penjaga jumlah kapasitas yang sama).

A268-2: sensor token log akses uvicorn (putaran 253) hanya
mengenali nama parameter query harfiah "token"/"*_token"/
"details"/"reason". Starlette mengurai percent-encoding pada
kunci query, jadi "?%74oken=RAHASIA" mencapai handler sebagai
token yang sama tetapi lolos sensor dan token utuh masuk
journal. Perbaikan: pola sensor menerima ejaan percent-encoded
per huruf untuk kunci sensitif itu.

A268-3: pola no-store A253-1 belum menjangkau empat respons
berdata pelanggan/pengguna: histori sinyal per ONU, log per
ONU, daftar akses OLT pengguna (GET dan PUT), dan seri Graph
Data (per ONU bila onu_serial terisi). Keduanya kini no-store
seperti daftar/detail saudara-saudaranya.
"""

from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.db import get_db
from app.core.deps import get_current_user
from app.core.exceptions import ValidationAppError
from app.core.log_redaction import redact_path_with_query
from app.main import app
from app.schemas.onu import AuthorizeBody, OnuInfoBody
from app.services import onu_service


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


# --- A268-1: authorize ke splitter berkapasitas NULL --------------------

def _authorize_fakes268(monkeypatch, splitter=None, attached=0):
    async def fake_exists_active(_db, _olt_id, _scope):
        return True

    async def fake_try_lock(_db, _olt_id, timeout_ms=None, **_kw):
        return SimpleNamespace(id=1, is_active=True, deleted_at=None,
                               max_onu_per_port=128), True

    async def fake_pending(_db, _olt_id, _serial):
        return SimpleNamespace(pon_port_id=1)

    async def fake_false(*_args, **_kwargs):
        return False

    monkeypatch.setattr(onu_service.olt_repo, "exists_active",
                        fake_exists_active)
    # Putaran 298: authorize menilai ulang scope terkunci.
    monkeypatch.setattr(onu_service.olt_repo, "exists_active_share",
                        fake_exists_active)
    monkeypatch.setattr(onu_service.olt_repo, "try_lock_olt", fake_try_lock)
    monkeypatch.setattr(onu_service.onu_repo, "get_pending", fake_pending)
    monkeypatch.setattr(onu_service, "_serial_taken", fake_false)
    monkeypatch.setattr(onu_service.onu_repo, "exists_customer_id",
                        fake_false)

    class _Db:
        async def get(self, model, pk):
            return None

        async def scalar(self, stmt):
            text = str(stmt).lower()
            if "count" in text:
                return attached
            if "from splitters" in text:
                return splitter
            return None

    return _Db()


def _splitter268(capacity):
    return SimpleNamespace(id=10, olt_id=None, pon_port_id=None,
                           zone_id=None, capacity=capacity)


def _authorize_body268(**overrides):
    values = {
        "olt_id": 1, "serial_number": "HWTC26800001",
        "customer_id": "CUST268", "customer_name": "Customer",
    }
    values.update(overrides)
    return AuthorizeBody(**values)


async def test_a268_authorize_splitter_kapasitas_null_tanpa_port_ditolak(
        monkeypatch):
    db = _authorize_fakes268(monkeypatch, splitter=_splitter268(None))
    user = SimpleNamespace(id=1, role="superadmin", admin_id=None)
    with pytest.raises(ValidationAppError, match="capacity is not filled"):
        await onu_service._check_authorize(
            db, _authorize_body268(splitter_id=10), user)


async def test_a268_authorize_splitter_kapasitas_null_berport_tetap_ditolak(
        monkeypatch):
    db = _authorize_fakes268(monkeypatch, splitter=_splitter268(None))
    user = SimpleNamespace(id=1, role="superadmin", admin_id=None)
    with pytest.raises(ValidationAppError, match="capacity is not filled"):
        await onu_service._check_authorize(
            db, _authorize_body268(splitter_id=10, splitter_port=1), user)


async def test_a268_authorize_splitter_kapasitas_terisi_tanpa_port_lolos(
        monkeypatch):
    db = _authorize_fakes268(monkeypatch, splitter=_splitter268(8),
                             attached=3)
    user = SimpleNamespace(id=1, role="superadmin", admin_id=None)
    pending = await onu_service._check_authorize(
        db, _authorize_body268(splitter_id=10), user)
    assert pending.pon_port_id == 1


# --- A268-1: update_info memindah ONU ke splitter berkapasitas NULL -----

def _info_fakes268(monkeypatch, splitter, attached=0):
    async def fake_require(_db, _id, _user, **_kw):
        return SimpleNamespace(id=_id)

    async def fake_log(*_args, **_kwargs):
        return None

    async def fake_detail(_db, _onu_id, _user):
        return "DETAIL"

    monkeypatch.setattr(onu_service.master_data_service,
                        "require_splitter", fake_require)
    monkeypatch.setattr(onu_service.master_data_service,
                        "require_zone", fake_require)
    monkeypatch.setattr(onu_service, "log_activity", fake_log)
    monkeypatch.setattr(onu_service, "get_onu_by_id", fake_detail)

    class _Db:
        async def scalar(self, stmt):
            text = str(stmt).lower()
            if "count" in text:
                return attached
            if "from splitters" in text:
                return splitter
            return None

        async def commit(self):
            return None

        async def rollback(self):
            return None

        async def refresh(self, _obj):
            return None

    return _Db()


def _onu268(**overrides):
    values = {
        "id": 5, "olt_id": 1, "pon_port_id": 1, "splitter_id": None,
        "splitter_port": None, "zone_id": None, "latitude": None,
        "longitude": None, "customer_id": "CUST268",
        "serial_number": "HWTC26800001", "onu_index": 3,
        "customer_name": "Lama", "address": None, "deleted_at": None,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


async def test_a268_update_info_pindah_ke_splitter_kapasitas_null_ditolak(
        monkeypatch):
    db = _info_fakes268(monkeypatch, _splitter268(None))
    user = SimpleNamespace(id=1, role="superadmin", admin_id=None)
    with pytest.raises(ValidationAppError, match="capacity is not filled"):
        await onu_service._update_info_onu(
            db, _onu268(), OnuInfoBody(splitter_id=10), user)


async def test_a268_update_info_sudah_menempel_kapasitas_null_patch_lain_lolos(
        monkeypatch):
    # ONU menempel dari sinkron perangkat ke splitter yang ratio-nya
    # belum diisi: PATCH field tak terkait tidak boleh terhalang.
    db = _info_fakes268(monkeypatch, _splitter268(None))
    user = SimpleNamespace(id=1, role="superadmin", admin_id=None)
    result = await onu_service._update_info_onu(
        db, _onu268(splitter_id=10),
        OnuInfoBody(address="Jl. Uji 268"), user)
    assert result == "DETAIL"


async def test_a268_update_info_sudah_menempel_kapasitas_null_isi_port_ditolak(
        monkeypatch):
    db = _info_fakes268(monkeypatch, _splitter268(None))
    user = SimpleNamespace(id=1, role="superadmin", admin_id=None)
    with pytest.raises(ValidationAppError, match="capacity is not filled"):
        await onu_service._update_info_onu(
            db, _onu268(splitter_id=10),
            OnuInfoBody(splitter_port=1), user)


async def test_a268_update_info_pindah_ke_splitter_kapasitas_terisi_lolos(
        monkeypatch):
    db = _info_fakes268(monkeypatch, _splitter268(8), attached=2)
    user = SimpleNamespace(id=1, role="superadmin", admin_id=None)
    result = await onu_service._update_info_onu(
        db, _onu268(), OnuInfoBody(splitter_id=10), user)
    assert result == "DETAIL"


# --- A268-2: sensor log percent-encoded ----------------------------------

@pytest.mark.parametrize("path", [
    "/api/stream/jobs?%74oken=RAHASIA268",
    "/api/stream/jobs?tok%65n=RAHASIA268",
    "/api/stream/jobs?TOKEN=RAHASIA268",
    "/api/stream/jobs?api_%74oken=RAHASIA268",
    "/api/stream/jobs?api%5Ftoken=RAHASIA268",
    "/api/onus/HWTC268?%64etails=catatan268",
    "/api/onus/HWTC268?reas%6Fn=alasan268",
])
def test_a268_sensor_log_kunci_percent_encoded(path):
    redacted = redact_path_with_query(path)
    assert "RAHASIA268" not in redacted
    assert "catatan268" not in redacted
    assert "alasan268" not in redacted
    assert "[REDACTED]" in redacted


def test_a268_sensor_log_param_biasa_tidak_berubah():
    path = "/api/onus?q=HWTC268&page=2"
    assert redact_path_with_query(path) == path
    # "token" sebagai nilai parameter lain bukan kunci sensitif.
    path = "/api/onus?q=token"
    assert redact_path_with_query(path) == path


# --- A268-3: no-store -----------------------------------------------------

async def test_a268_signal_dan_logs_no_store(client, authed, monkeypatch):
    async def _signal(db, serial, range_, user):
        return []

    async def _logs(db, serial, limit, user, offset=0):
        return [], 0

    monkeypatch.setattr(onu_service, "signal_history", _signal)
    monkeypatch.setattr(onu_service, "onu_logs_with_total", _logs)
    r = await client.get("/api/onus/HWTC26800001/signal")
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-store"
    r = await client.get("/api/onus/HWTC26800001/logs")
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-store"


async def test_a268_olt_access_no_store(client, authed, monkeypatch):
    from app.services import olt_service, user_service

    async def _get_user(db, user_id, actor):
        return None

    async def _access(db, user_id, actor):
        return [1, 2]

    async def _set_access(db, user_id, olt_ids, actor):
        return [1]

    monkeypatch.setattr(user_service, "get_user", _get_user)
    # GET olt-access satu statement service sejak putaran 534.
    monkeypatch.setattr(user_service, "get_olt_access", _access)
    monkeypatch.setattr(olt_service, "set_user_access", _set_access)
    r = await client.get("/api/users/7/olt-access")
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-store"
    r = await client.put("/api/users/7/olt-access", json={"olt_ids": [1]})
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-store"


async def test_a268_graph_series_no_store(client, authed, monkeypatch):
    from app.services import graph_data_service

    async def _series(db, user, kind, range_key, olt_id, onu_serial):
        return {"kind": kind, "range": range_key, "points": []}

    monkeypatch.setattr(graph_data_service, "series", _series)
    r = await client.get("/api/settings/graph-data/series")
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-store"
