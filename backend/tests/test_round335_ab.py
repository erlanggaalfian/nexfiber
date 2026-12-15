"""Putaran 335 backend A/B.

- A335-1: parameter query single-value yang dikirim duplikat
  sebelumnya diterima dengan nilai terakhir menang dan nilai
  awal (termasuk yang rusak) diabaikan diam-diam, termasuk
  confirm_name pada DELETE OLT. Parameter list sah tetap
  boleh berulang.
- B335-1: baris settings epoch rusak (epoch teks/float/bool/
  negatif/raksasa) membuat cast ::bigint di trigger epoch
  armada dan _bump_graph_epoch meledak, sehingga mutasi ONU
  ikut rollback hanya karena baris turunan cache. Pembaca
  epoch sudah toleran (rusak = 0); penulisnya wajib sama.
- B335-2: status OLT asing (TolerantEnum, mis. nilai enum
  masa depan sesudah rollback) masuk mentah sebagai kunci
  olt_by_status dashboard, sehingga kategori sah tidak
  menjumlah ke total OLT aktif. Status ONU asing sudah
  dikanonisasi unknown; OLT mengikuti pola yang sama.
"""

from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from app.core.db import SessionLocal, engine, get_db
from app.core.deps import get_current_user
from app.main import app
from app.services import dashboard_service, graph_data_service, olt_service
from app.services import onu_service

_ADMIN = SimpleNamespace(id=1, role="superadmin")


async def _fake_db():
    yield SimpleNamespace()


def _client():
    return AsyncClient(transport=ASGITransport(app=app),
                       base_url="http://test")


# ---------------------------------------------------------------- A335-1

async def test_a335_1_query_single_duplikat_ditolak_422(monkeypatch):
    async def fake_page(db, user, limit=None, offset=0):
        return [], 0

    monkeypatch.setattr(olt_service, "list_olts_page", fake_page)
    app.dependency_overrides[get_current_user] = lambda: _ADMIN
    app.dependency_overrides[get_db] = _fake_db
    try:
        async with _client() as client:
            for url in ("/api/olts?limit=5&limit=10",
                        "/api/olts?limit=abc&limit=5",
                        "/api/olts?limit=5&%6cimit=10"):
                resp = await client.get(
                    url, headers={"Authorization": "Bearer uji"})
                assert resp.status_code == 422, url
                assert "limit" in resp.json()["detail"]
            # Nilai tunggal tetap jalan.
            resp = await client.get(
                "/api/olts?limit=5",
                headers={"Authorization": "Bearer uji"})
            assert resp.status_code == 200
            assert resp.json() == []
    finally:
        app.dependency_overrides.pop(get_current_user, None)
        app.dependency_overrides.pop(get_db, None)


async def test_a335_1_query_list_boleh_berulang(monkeypatch):
    captured = {}

    async def fake_search(db, user, **kw):
        captured.update(kw)
        return [], 0

    monkeypatch.setattr(onu_service, "search_onus", fake_search)
    app.dependency_overrides[get_current_user] = lambda: _ADMIN
    app.dependency_overrides[get_db] = _fake_db
    try:
        async with _client() as client:
            resp = await client.get(
                "/api/onus?olt_id=1&olt_id=2&status=online&status=los",
                headers={"Authorization": "Bearer uji"})
            assert resp.status_code == 200
            assert captured["olt_ids"] == [1, 2]
            # Single-value di rute yang sama tetap ditolak duplikat.
            resp = await client.get(
                "/api/onus?page=1&page=2",
                headers={"Authorization": "Bearer uji"})
            assert resp.status_code == 422
            assert "page" in resp.json()["detail"]
    finally:
        app.dependency_overrides.pop(get_current_user, None)
        app.dependency_overrides.pop(get_db, None)


async def test_a335_1_duplikat_tanpa_sesi_tetap_401():
    # Urutan auth gerbang query lama dipertahankan: tanpa header
    # Authorization pada rute ber-auth, 401 yang menjawab.
    async with _client() as client:
        resp = await client.get("/api/olts?limit=5&limit=10")
    assert resp.status_code == 401


# ---------------------------------------------------------------- B335-2

def test_b335_2_status_olt_asing_dikanonisasi_unknown():
    rows = [
        SimpleNamespace(is_active=True, status="online",
                        last_sync_at=None),
        SimpleNamespace(is_active=True, status="maintenance",
                        last_sync_at=None),
        SimpleNamespace(is_active=True, status="offline",
                        last_sync_at=None),
        SimpleNamespace(is_active=False, status="maintenance",
                        last_sync_at=None),
    ]
    by_status, _last = dashboard_service._olt_status_and_last_poll(rows)
    assert by_status == {"online": 1, "offline": 1, "unknown": 1}
    assert sum(by_status.values()) == 3


# ---------------------------------------------------------------- B335-1

async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


async def _setting_row(db, key):
    row = (await db.execute(text(
        "SELECT value, description FROM settings WHERE key = :k"),
        {"k": key})).first()
    return None if row is None else (row[0], row[1])


async def _restore_setting(db, key, saved):
    await db.execute(text("DELETE FROM settings WHERE key = :k"),
                     {"k": key})
    if saved is not None:
        await db.execute(text(
            "INSERT INTO settings (key, value, description, updated_at) "
            "VALUES (:k, CAST(:v AS jsonb), :d, now())"),
            {"k": key, "v": __import__("json").dumps(saved[0]),
             "d": saved[1]})
    await db.commit()


@pytest.mark.parametrize("corrupt", [
    '{"epoch": "x"}', '{"epoch": 1.5}', '{"epoch": true}',
    '{"epoch": -5}', '{"epoch": 999999999999999999999}',
    '{"lain": 1}',
])
async def test_b335_1_epoch_rusak_tidak_memblokir_mutasi(corrupt):
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    keys = (graph_data_service.FLEET_EPOCH_KEY,
            graph_data_service.GRAPH_EPOCH_KEY)
    async with SessionLocal() as db:
        saved = {k: await _setting_row(db, k) for k in keys}
    try:
        async with SessionLocal() as db:
            for key in keys:
                await db.execute(text(
                    "INSERT INTO settings (key, value, updated_at) "
                    "VALUES (:k, CAST(:v AS jsonb), now()) "
                    "ON CONFLICT (key) DO UPDATE SET "
                    "value = EXCLUDED.value"),
                    {"k": key, "v": corrupt})
            await db.commit()
        async with SessionLocal() as db:
            # Trigger statement-level epoch armada: UPDATE kolom
            # deleted_at (nol baris pun memicu trigger) tidak
            # boleh meledak karena epoch rusak.
            await db.execute(text(
                "UPDATE onus SET deleted_at = deleted_at WHERE false"))
            # Penulis epoch graph yang sama toleransinya.
            await graph_data_service._bump_graph_epoch(db)
            await db.commit()
        async with SessionLocal() as db:
            for key in keys:
                value = (await _setting_row(db, key))[0]
                assert value == {"epoch": 1}, (key, corrupt, value)
                assert await graph_data_service._setting_epoch(
                    db, key) == 1
    finally:
        async with SessionLocal() as db:
            for key in keys:
                await _restore_setting(db, key, saved[key])
