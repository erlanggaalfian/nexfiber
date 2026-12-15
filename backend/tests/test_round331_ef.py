"""Putaran 331 backend E/F: plafon dict epoch samping cache
Graph Data dan pin HTTP diagnostics satuan.

Temuan:
- E331-1: cache Graph Data berplafon keras 256 entri
  (putaran 192), tetapi dict epoch sampingnya
  (_series_cache_epoch, _stats_count_epoch,
  _stats_oldest_epoch, putaran 328) tidak pernah dieviksi:
  kunci seri memuat tuple id ONU cakupan plus tepi bucket
  30 menit, jadi tiap bucket baru menambah kunci baru yang
  menahan tuple ribuan id selamanya selama proses API hidup
  (hanya invalidasi hapus histori yang mengosongkannya).
  Epoch tanpa entri cache tidak pernah dibaca (hit dinilai
  dari cache dulu), jadi dict epoch dipangkas ke kunci yang
  masih ada di cache-nya pada tiap simpan.
- F331-1 (pin HTTP diagnostics satuan): rute
  POST /api/onus/{serial}/diagnostics belum terpin lewat
  HTTP; salah kabel status/header/gerbang peran hanya
  muncul sebagai galat produksi. Dipin: 202 + job_id +
  no-store + job read_onu_status terantre, debounce view
  sama mengembalikan job yang sama, view berbeda 409,
  running peran user 403, serial hantu/di luar scope 404,
  view tidak sah 422.
"""

import uuid
from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select, text

from app.core.db import SessionLocal, engine
from app.core.security import create_access_token
from app.main import app
from app.models.activity_log import ActivityLog
from app.models.job import Job
from app.models.olt import Olt, PonPort
from app.models.onu import Onu
from app.models.user import User
from app.services import graph_data_service as gd


# ---------------------------------------------------------------- E331-1

@pytest.fixture
def _clean_graph_caches():
    saved = (
        dict(gd._series_cache), dict(gd._series_cache_epoch),
        dict(gd._stats_count_cache), dict(gd._stats_count_epoch),
        dict(gd._stats_oldest_cache), dict(gd._stats_oldest_epoch),
    )
    for cache in (gd._series_cache, gd._series_cache_epoch,
                  gd._stats_count_cache, gd._stats_count_epoch,
                  gd._stats_oldest_cache, gd._stats_oldest_epoch):
        cache.clear()
    yield
    (gd._series_cache, gd._series_cache_epoch,
     gd._stats_count_cache, gd._stats_count_epoch,
     gd._stats_oldest_cache, gd._stats_oldest_epoch) = (
        dict(s) for s in saved)


def test_e331_1_series_epoch_sidecar_bounded(_clean_graph_caches):
    generation = gd._cache_generation
    # Kunci bentuk produksi: (kind, range, tuple id cakupan,
    # tepi bucket) — bucket bergeser tiap 30 menit.
    for i in range(gd._CACHE_MAX_ENTRIES + 50):
        key = ("traffic", "1d", tuple(range(2000)), i)
        gd._store_series_points(key, [], generation, epoch=7)
    assert len(gd._series_cache) <= gd._CACHE_MAX_ENTRIES
    # Epoch tidak boleh menahan kunci yang sudah dieviksi.
    assert set(gd._series_cache_epoch) <= set(gd._series_cache)
    assert len(gd._series_cache_epoch) <= gd._CACHE_MAX_ENTRIES


def test_e331_1_stats_epoch_sidecars_bounded(_clean_graph_caches):
    generation = gd._cache_generation
    for i in range(gd._CACHE_MAX_ENTRIES + 50):
        gd._store_stats_count(("traffic", (i,)), i, generation, epoch=3)
        gd._store_stats_oldest(("traffic", (i,)), None, generation,
                               epoch=3)
    assert len(gd._stats_count_cache) <= gd._CACHE_MAX_ENTRIES
    assert set(gd._stats_count_epoch) <= set(gd._stats_count_cache)
    assert len(gd._stats_oldest_cache) <= gd._CACHE_MAX_ENTRIES
    assert set(gd._stats_oldest_epoch) <= set(gd._stats_oldest_cache)


def test_e331_1_epoch_of_live_entry_kept(_clean_graph_caches):
    generation = gd._cache_generation
    key = ("signal", "1w", None, 42)
    gd._store_series_points(key, [], generation, epoch=11)
    gd._store_stats_count(("signal", None), 5, generation, epoch=12)
    gd._store_stats_oldest(("signal", None), None, generation, epoch=13)
    assert gd._series_cache_epoch[key] == 11
    assert gd._stats_count_epoch[("signal", None)] == 12
    assert gd._stats_oldest_epoch[("signal", None)] == 13


# ---------------------------------------------------------------- F331-1

async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


def _tag() -> str:
    return uuid.uuid4().hex[:8]


def _headers(uid, role="admin"):
    return {"Authorization": f"Bearer {create_access_token(uid, role, 'x')}"}


async def _seed(tag, suffix):
    seed = int(tag, 16)
    offset = sum(suffix.encode()) % 997
    async with SessionLocal() as db:
        adm = User(username=f"t331{suffix}_{tag}", full_name=tag,
                   password_hash="x", role="admin")
        db.add(adm)
        await db.flush()
        plain = User(username=f"t331{suffix}u_{tag}", full_name=tag,
                     password_hash="x", role="user", admin_id=adm.id)
        db.add(plain)
        olt = Olt(name=f"t331{suffix}_{tag}", host="192.0.2.231",
                  vendor="zte", model="C320", cli_username="x",
                  cli_password_enc=b"x", snmp_community_enc=b"x",
                  owner_id=adm.id,
                  cli_port=28000 + (seed + offset * 7) % 5000,
                  pon_port_count=1, max_onu_per_port=128)
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        db.add(pon)
        await db.flush()
        serial = f"T331{suffix}{tag}".upper()
        db.add(Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                   serial_number=serial, status="online",
                   config_state="success", auth_type="sn",
                   config_method="omci", wan_remote_access=False))
        await db.commit()
        return SimpleNamespace(adm=adm.id, plain=plain.id, olt=olt.id,
                               pon=pon.id, serial=serial)


async def _cleanup(ids):
    async with SessionLocal() as db:
        await db.execute(delete(ActivityLog).where(
            ActivityLog.olt_id == ids.olt))
        await db.execute(delete(Job).where(Job.olt_id == ids.olt))
        await db.execute(delete(Onu).where(Onu.olt_id == ids.olt))
        await db.execute(delete(PonPort).where(PonPort.olt_id == ids.olt))
        await db.execute(delete(Olt).where(Olt.id == ids.olt))
        await db.execute(delete(User).where(
            User.id.in_([ids.adm, ids.plain])))
        await db.commit()


@pytest.mark.asyncio
async def test_f331_1_diagnostics_http_wiring():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = _tag()
    ids = await _seed(tag, "dg")
    other = await _seed(tag, "do")
    try:
        async with AsyncClient(
                transport=ASGITransport(app=app, raise_app_exceptions=False),
                base_url="http://t") as c:
            url = f"/api/onus/{ids.serial}/diagnostics"
            # View tidak sah: 422 skema, bukan job.
            r = await c.post(url, json={"view": "bogus"},
                             headers=_headers(ids.adm))
            assert r.status_code == 422
            # Serial hantu: 404.
            r = await c.post(f"/api/onus/T331GHOST{tag}/diagnostics",
                             json={"view": "status"},
                             headers=_headers(ids.adm))
            assert r.status_code == 404
            # Di luar scope admin lain: 404 yang sama.
            r = await c.post(url, json={"view": "status"},
                             headers=_headers(other.adm))
            assert r.status_code == 404
            # Running-config peran user: 403 (gerbang peran
            # service, bukan hanya UI).
            r = await c.post(url, json={"view": "running"},
                             headers=_headers(ids.plain, "user"))
            assert r.status_code == 403
            # Jalur sah: 202 + job_id + no-store.
            r = await c.post(url, json={"view": "status"},
                             headers=_headers(ids.adm))
            assert r.status_code == 202
            assert r.headers.get("cache-control") == "no-store"
            job_id = r.json()["job_id"]
            assert isinstance(job_id, int) and job_id > 0
            # Debounce view sama: job aktif yang sama kembali.
            r = await c.post(url, json={"view": "status"},
                             headers=_headers(ids.adm))
            assert r.status_code == 202
            assert r.json()["job_id"] == job_id
            # View berbeda selagi job pertama antre: 409.
            r = await c.post(url, json={"view": "software"},
                             headers=_headers(ids.adm))
            assert r.status_code == 409
        async with SessionLocal() as db:
            jobs = (await db.execute(select(Job).where(
                Job.olt_id == ids.olt))).scalars().all()
        assert [(j.id, j.job_type) for j in jobs] == [
            (job_id, "read_onu_status")]
    finally:
        await _cleanup(ids)
        await _cleanup(other)
