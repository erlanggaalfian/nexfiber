"""Putaran 329 backend A/B: epoch armada ONU lintas proses,
urutan gerbang diagnostics, pin wiring HTTP, dan sapuan
pagination ekstrem.

Temuan:
- B329-1: cache `_fleet_arrays` ber-TTL 30 detik per proses
  tanpa validasi lintas proses, jadi ONU yang dibuat/dihapus
  proses lain (authorize API, delete worker, auto-delete
  sync, hapus OLT) tidak terlihat penyebut armada seri
  sampai TTL habis. Kini trigger DB (migrasi 069) menaikkan
  epoch settings `onu_fleet_epoch` dalam transaksi mutasi
  yang sama pada INSERT/DELETE/UPDATE created_at/deleted_at
  tabel onus, dan hit cache memvalidasi epoch itu. UPDATE
  status/optik rutin tidak ikut membatalkan cache.
- A329-1: gerbang diagnostics menilai keadaan OLT 409
  (nonaktif) sebelum otorisasi peran 403 view running,
  jadi peran non-manager menerima 409 keadaan OLT padahal
  ia tidak berhak membuka view itu. Kini urutannya 404
  keberadaan/scope, lalu 403 peran, lalu 409 keadaan.
- A329-2 (pin wiring HTTP): remote-acls, quick-search
  scope, reboot-onus PON/slot, speed-profiles, voip, dan
  pon-ports belum terpin HTTP; salah kabel literal/status
  hanya muncul sebagai galat produksi. Dipin lewat HTTP.
- A329-3 (pin pagination ekstrem): batas router dan
  gerbang service daftar ber-total dipin pada nilai
  negatif, nol, di atas plafon, dan halaman/offset di
  luar jangkauan (200 kosong dengan total jujur).
"""

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select, text, update

from app.core.db import SessionLocal, engine
from app.core.exceptions import ConflictError, ForbiddenError, NotFoundError
from app.core.security import create_access_token
from app.main import app
from app.models.activity_log import ActivityLog
from app.models.job import Job
from app.models.network_masters import RemoteAcl, VoipProfile
from app.models.olt import Olt, PonPort
from app.models.onu import Onu
from app.models.speed_profile import SpeedProfile
from app.models.user import User
from app.services import graph_data_service as graph_svc
from app.services import onu_service


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


async def _require_db():
    if not await _db_up():
        pytest.skip("Postgres unreachable")


def _tag() -> str:
    return uuid.uuid4().hex[:8]


def _user(tag, suffix, role="admin"):
    return User(username=f"t329{suffix}_{tag}", full_name=tag,
                password_hash="x", role=role)


def _olt(tag, suffix, owner_id, seed, **kw):
    # Port dibedakan per suffix: dua seed dalam satu tes
    # berbagi tag yang sama dan (host, cli_port) unik.
    offset = sum(suffix.encode()) % 997
    return Olt(name=f"t329{suffix}_{tag}", host="192.0.2.202",
               vendor="zte", model="C320", cli_username="x",
               cli_password_enc=b"x", snmp_community_enc=b"x",
               owner_id=owner_id,
               cli_port=28000 + (seed + offset * 7) % 5000,
               pon_port_count=1, max_onu_per_port=128, **kw)


def _onu(tag, suffix, olt_id, pon_id, index=1, **kw):
    base = dict(olt_id=olt_id, pon_port_id=pon_id, onu_index=index,
                serial_number=f"T329{suffix}{tag}", status="online",
                config_state="success", auth_type="sn",
                config_method="omci", wan_remote_access=False)
    base.update(kw)
    return Onu(**base)


def _headers(uid, role="admin"):
    return {"Authorization": f"Bearer {create_access_token(uid, role, 'x')}"}


async def _seed_olt(tag, suffix, role="admin", **olt_kw):
    seed = int(tag, 16)
    async with SessionLocal() as db:
        adm = _user(tag, suffix, role)
        db.add(adm)
        await db.flush()
        olt = _olt(tag, suffix, adm.id, seed, **olt_kw)
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        db.add(pon)
        await db.commit()
        return SimpleNamespace(adm=adm.id, olt=olt.id, pon=pon.id)


async def _cleanup(ids):
    async with SessionLocal() as db:
        await db.execute(delete(ActivityLog).where(
            ActivityLog.olt_id == ids.olt))
        await db.execute(delete(Job).where(Job.olt_id == ids.olt))
        await db.execute(delete(Onu).where(Onu.olt_id == ids.olt))
        await db.execute(delete(RemoteAcl).where(
            RemoteAcl.olt_id == ids.olt))
        await db.execute(delete(VoipProfile).where(
            VoipProfile.olt_id == ids.olt))
        await db.execute(delete(SpeedProfile).where(
            SpeedProfile.olt_id == ids.olt))
        await db.execute(delete(PonPort).where(PonPort.olt_id == ids.olt))
        await db.execute(delete(Olt).where(Olt.id == ids.olt))
        await db.execute(delete(User).where(User.id == ids.adm))
        await db.commit()


# ---------------------------------------------------------------- B329-1

@pytest.mark.asyncio
async def test_b329_1_trigger_bumps_fleet_epoch_only_on_fleet_columns():
    await _require_db()
    tag = _tag()
    ids = await _seed_olt(tag, "ep")
    try:
        async with SessionLocal() as db:
            epoch0 = await graph_svc._fleet_epoch(db)
        # INSERT ONU proses lain menaikkan epoch.
        async with SessionLocal() as other:
            onu = _onu(tag, "ep", ids.olt, ids.pon)
            other.add(onu)
            await other.commit()
            onu_id = onu.id
        async with SessionLocal() as db:
            epoch1 = await graph_svc._fleet_epoch(db)
        assert epoch1 > epoch0
        # UPDATE status rutin bukan kolom armada: epoch diam,
        # cache tidak dibatalkan sinkronisasi status.
        async with SessionLocal() as other:
            await other.execute(update(Onu).where(
                Onu.id == onu_id).values(status="offline"))
            await other.commit()
        async with SessionLocal() as db:
            assert await graph_svc._fleet_epoch(db) == epoch1
        # Soft-delete menaikkan epoch lagi.
        async with SessionLocal() as other:
            await other.execute(update(Onu).where(
                Onu.id == onu_id).values(
                    deleted_at=datetime.now(UTC)))
            await other.commit()
        async with SessionLocal() as db:
            assert await graph_svc._fleet_epoch(db) > epoch1
    finally:
        await _cleanup(ids)


@pytest.mark.asyncio
async def test_b329_1_fleet_cache_sees_other_process_create_and_delete():
    await _require_db()
    tag = _tag()
    ids = await _seed_olt(tag, "fc")
    graph_svc._fleet_cache.clear()
    try:
        async with SessionLocal() as db:
            _cn, _cs, _ds, total0 = await graph_svc._fleet_arrays(db, None)
        # Panggilan kedua tanpa mutasi: hit cache (entri ada).
        async with SessionLocal() as db:
            _cn, _cs, _ds, total_hit = await graph_svc._fleet_arrays(db, None)
        assert total_hit == total0
        assert None in graph_svc._fleet_cache
        # ONU dibuat proses lain: penyebut langsung naik,
        # tidak menunggu TTL 30 detik (kode lama basi).
        async with SessionLocal() as other:
            onu = _onu(tag, "fc", ids.olt, ids.pon)
            other.add(onu)
            await other.commit()
            onu_id = onu.id
        async with SessionLocal() as db:
            _cn, _cs, _ds, total1 = await graph_svc._fleet_arrays(db, None)
        assert total1 == total0 + 1
        # Soft-delete proses lain: penyebut langsung turun dan
        # peristiwa hapus ikut larik deleted_sorted.
        async with SessionLocal() as other:
            await other.execute(update(Onu).where(
                Onu.id == onu_id).values(
                    deleted_at=datetime.now(UTC)))
            await other.commit()
        async with SessionLocal() as db:
            _cn, _cs, deleted, total2 = await graph_svc._fleet_arrays(
                db, None)
        assert total2 == total0
        assert len(deleted) >= 1
    finally:
        graph_svc._fleet_cache.clear()
        await _cleanup(ids)


@pytest.mark.asyncio
async def test_b329_1_fleet_cache_hit_requires_same_epoch():
    await _require_db()
    tag = _tag()
    ids = await _seed_olt(tag, "fh")
    graph_svc._fleet_cache.clear()
    try:
        async with SessionLocal() as db:
            await graph_svc._fleet_arrays(db, None)
        stamp, epoch, arrays = graph_svc._fleet_cache[None]
        # Entri sentinel ber-epoch sama disajikan apa adanya:
        # hit tidak memindai ulang.
        graph_svc._fleet_cache[None] = (stamp, epoch, (0, [], [], 999))
        async with SessionLocal() as db:
            _cn, _cs, _ds, total = await graph_svc._fleet_arrays(db, None)
        assert total == 999
        # Epoch DB bergerak (mutasi proses lain): sentinel
        # tidak disajikan lagi walau TTL belum habis.
        async with SessionLocal() as other:
            onu = _onu(tag, "fh", ids.olt, ids.pon)
            other.add(onu)
            await other.commit()
        async with SessionLocal() as db:
            _cn, _cs, _ds, total = await graph_svc._fleet_arrays(db, None)
        assert total != 999
    finally:
        graph_svc._fleet_cache.clear()
        await _cleanup(ids)


# ---------------------------------------------------------------- A329-1

class _FakeDb:
    async def rollback(self):
        return None

    async def commit(self):
        return None


@pytest.fixture
def diag_patched(monkeypatch):
    onu = Onu(id=1, olt_id=8, pon_port_id=3,
              serial_number="TESTSN000329", onu_index=11,
              status="online", config_state="success",
              admin_state="enabled")
    state = {"olt_state": (True, None)}
    enqueued: list[dict] = []

    async def fake_resolve(_db, serials, _user):
        from app.repositories.onu_repo import EnqueueTarget

        if onu.serial_number not in serials:
            return {}, set()
        return {onu.serial_number: EnqueueTarget(
            id=onu.id, olt_id=onu.olt_id, pon_port_id=onu.pon_port_id,
            onu_index=onu.onu_index, config_state=onu.config_state,
            vlan_id=None, serial_number=onu.serial_number)}, set()

    async def fake_olt_states(_db, _olt_ids):
        return {onu.olt_id: state["olt_state"]}

    async def fake_active(_db, _onu_id, _types):
        return None

    async def fake_enqueue(_db, job_type, **kw):
        enqueued.append({"job_type": job_type, **kw})
        return SimpleNamespace(id=42)

    async def fake_lock(_db, _onu_id):
        return None

    monkeypatch.setattr(onu_service, "_resolve_enqueue_targets",
                        fake_resolve)
    monkeypatch.setattr(onu_service, "_olt_states", fake_olt_states)
    monkeypatch.setattr(onu_service.job_repo, "active_for_onu",
                        fake_active)
    monkeypatch.setattr(onu_service.job_service, "enqueue", fake_enqueue)
    monkeypatch.setattr(onu_service.job_service, "diagnostic_xact_lock",
                        fake_lock)
    return state, enqueued


@pytest.mark.asyncio
async def test_a329_1_running_forbidden_before_inactive_conflict(diag_patched):
    state, enqueued = diag_patched
    state["olt_state"] = (False, None)  # OLT nonaktif
    # Peran user + view running pada OLT nonaktif: 403
    # otorisasi mendahului 409 keadaan (kode lama 409).
    with pytest.raises(ForbiddenError):
        await onu_service.enqueue_diagnostic(
            _FakeDb(), "TESTSN000329", "running", User(id=2, role="user"))
    assert enqueued == []


@pytest.mark.asyncio
async def test_a329_1_deleted_olt_is_404_before_forbidden(diag_patched):
    state, _enqueued = diag_patched
    state["olt_state"] = (True, datetime.now(UTC))  # OLT terhapus
    # Keberadaan/scope 404 tetap mendahului 403 peran.
    with pytest.raises(NotFoundError):
        await onu_service.enqueue_diagnostic(
            _FakeDb(), "TESTSN000329", "running", User(id=2, role="user"))


@pytest.mark.asyncio
async def test_a329_1_manager_inactive_still_conflict(diag_patched):
    state, enqueued = diag_patched
    state["olt_state"] = (False, None)
    with pytest.raises(ConflictError):
        await onu_service.enqueue_diagnostic(
            _FakeDb(), "TESTSN000329", "running", User(id=1, role="admin"))
    assert enqueued == []


@pytest.mark.asyncio
async def test_a329_1_status_view_inactive_conflict_for_user(diag_patched):
    state, _enqueued = diag_patched
    state["olt_state"] = (False, None)
    # View status boleh peran user: gerbang berikutnya 409.
    with pytest.raises(ConflictError):
        await onu_service.enqueue_diagnostic(
            _FakeDb(), "TESTSN000329", "status", User(id=2, role="user"))


# ---------------------------------------------------------------- A329-2

@pytest.mark.asyncio
async def test_a329_2_quick_search_scope_and_blank_query():
    await _require_db()
    tag = _tag()
    ids_a = await _seed_olt(tag, "qa")
    ids_b = await _seed_olt(tag, "qb")
    try:
        async with AsyncClient(
                transport=ASGITransport(app=app, raise_app_exceptions=False),
                base_url="http://t") as c:
            r = await c.get("/api/olts/quick-search",
                            params={"q": f"t329qb_{tag}"},
                            headers=_headers(ids_a.adm))
            assert r.status_code == 200
            # OLT milik admin lain di luar scope tidak bocor.
            assert r.json() == []
            r = await c.get("/api/olts/quick-search",
                            params={"q": f"t329qa_{tag}"},
                            headers=_headers(ids_a.adm))
            assert r.status_code == 200
            assert [row["id"] for row in r.json()] == [ids_a.olt]
            r = await c.get("/api/olts/quick-search",
                            params={"q": " "},
                            headers=_headers(ids_a.adm))
            assert r.status_code == 200
            assert r.json() == []
    finally:
        await _cleanup(ids_a)
        await _cleanup(ids_b)


@pytest.mark.asyncio
async def test_a329_2_remote_acls_http_wiring():
    await _require_db()
    tag = _tag()
    ids = await _seed_olt(tag, "ac")
    async with SessionLocal() as db:
        plain = User(username=f"t329au_{tag}", full_name=tag,
                     password_hash="x", role="user", admin_id=ids.adm)
        db.add(plain)
        await db.commit()
        plain_id = plain.id
    try:
        async with AsyncClient(
                transport=ASGITransport(app=app, raise_app_exceptions=False),
                base_url="http://t") as c:
            body = {"name": f"acl-{tag}", "cidr": "198.51.100.0/24",
                    "purpose": "management", "olt_id": ids.olt}
            r = await c.post("/api/remote-acls", json=body,
                             headers=_headers(ids.adm))
            assert r.status_code == 201
            acl_id = r.json()["id"]
            assert r.json()["cidr"] == "198.51.100.0/24"
            # Nama duplikat: 409, bukan 500.
            r = await c.post("/api/remote-acls", json=body,
                             headers=_headers(ids.adm))
            assert r.status_code == 409
            # CIDR tidak sah pada PATCH: 422.
            r = await c.patch(f"/api/remote-acls/{acl_id}",
                              json={"cidr": "bukan-cidr"},
                              headers=_headers(ids.adm))
            assert r.status_code == 422
            # Peran user tidak boleh membuat ACL: 403.
            r = await c.post("/api/remote-acls", json=body,
                             headers=_headers(plain_id, "user"))
            assert r.status_code == 403
            # ACL hantu: 404.
            r = await c.patch("/api/remote-acls/999999999",
                              json={"note": "x"},
                              headers=_headers(ids.adm))
            assert r.status_code == 404
            r = await c.delete(f"/api/remote-acls/{acl_id}",
                               headers=_headers(ids.adm))
            assert r.status_code == 204
            r = await c.delete(f"/api/remote-acls/{acl_id}",
                               headers=_headers(ids.adm))
            assert r.status_code == 404
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(User).where(User.id == plain_id))
            await db.commit()
        await _cleanup(ids)


@pytest.mark.asyncio
async def test_a329_2_reboot_onus_http_wiring(monkeypatch):
    await _require_db()
    from app.core.config import settings

    monkeypatch.setattr(settings, "allow_write_commands", True)
    tag = _tag()
    ids = await _seed_olt(tag, "rb")
    other = await _seed_olt(tag, "ro")
    try:
        async with SessionLocal() as db:
            db.add(_onu(tag, "rb", ids.olt, ids.pon))
            await db.commit()
        async with AsyncClient(
                transport=ASGITransport(app=app, raise_app_exceptions=False),
                base_url="http://t") as c:
            url = f"/api/olts/{ids.olt}/pon-ports/1/1/reboot-onus"
            # Tanpa confirm=true: 422 dan tidak ada job.
            r = await c.post(url, json={"confirm": False},
                             headers=_headers(ids.adm))
            assert r.status_code == 422
            # confirm bukan bool sejati: 422 skema StrictBool.
            r = await c.post(url, json={"confirm": "true"},
                             headers=_headers(ids.adm))
            assert r.status_code == 422
            # Slot tidak ada: 404, bukan sukses 0 job.
            r = await c.post(
                f"/api/olts/{ids.olt}/slots/9/reboot-onus",
                json={"confirm": True}, headers=_headers(ids.adm))
            assert r.status_code == 404
            # OLT di luar scope: 404.
            r = await c.post(url, json={"confirm": True},
                             headers=_headers(other.adm))
            assert r.status_code == 404
            # Jalur sah: 202, satu job reboot_onu terantre.
            r = await c.post(url, json={"confirm": True},
                             headers=_headers(ids.adm))
            assert r.status_code == 202
            assert r.json()["queued"] == 1
            assert r.json()["skipped"] == 0
        async with SessionLocal() as db:
            jobs = (await db.execute(select(Job).where(
                Job.olt_id == ids.olt,
                Job.job_type == "reboot_onu"))).scalars().all()
        assert len(jobs) == 1
    finally:
        await _cleanup(ids)
        await _cleanup(other)


@pytest.mark.asyncio
async def test_a329_2_speed_profiles_and_voip_http_wiring():
    await _require_db()
    tag = _tag()
    ids = await _seed_olt(tag, "sp")
    try:
        async with AsyncClient(
                transport=ASGITransport(app=app, raise_app_exceptions=False),
                base_url="http://t") as c:
            r = await c.post("/api/speed-profiles", json={
                "name": f"SP329-{tag}", "direction": "download",
                "speed_kbps": 10240, "olt_id": ids.olt},
                headers=_headers(ids.adm))
            assert r.status_code == 201
            profile_id = r.json()["id"]
            r = await c.patch(f"/api/speed-profiles/{profile_id}",
                              json={"speed_kbps": 20480},
                              headers=_headers(ids.adm))
            assert r.status_code == 200
            assert r.json()["speed_kbps"] == 20480
            # Hantu: PATCH/DELETE/push semuanya 404.
            for method, path in (
                    ("PATCH", "/api/speed-profiles/999999999"),
                    ("DELETE", "/api/speed-profiles/999999999"),
                    ("POST", "/api/speed-profiles/999999999/push")):
                r = await c.request(method, path, json={},
                                    headers=_headers(ids.adm))
                assert r.status_code == 404, (method, path, r.text)
            r = await c.delete(f"/api/speed-profiles/{profile_id}",
                               headers=_headers(ids.adm))
            assert r.status_code == 204
            # VoIP: buat, patch hantu 404, hapus.
            r = await c.post("/api/voip-profiles", json={
                "name": f"VP329-{tag}", "sip_server": "sip.example.com",
                "codecs": ["G.711"], "olt_id": ids.olt},
                headers=_headers(ids.adm))
            assert r.status_code == 201, r.text
            voip_id = r.json()["id"]
            r = await c.patch("/api/voip-profiles/999999999",
                              json={"sip_port": 5061},
                              headers=_headers(ids.adm))
            assert r.status_code == 404
            r = await c.delete(f"/api/voip-profiles/{voip_id}",
                               headers=_headers(ids.adm))
            assert r.status_code == 204
    finally:
        await _cleanup(ids)


@pytest.mark.asyncio
async def test_a329_2_pon_ports_http_wiring():
    await _require_db()
    tag = _tag()
    ids = await _seed_olt(tag, "pp")
    other = await _seed_olt(tag, "po")
    try:
        async with AsyncClient(
                transport=ASGITransport(app=app, raise_app_exceptions=False),
                base_url="http://t") as c:
            r = await c.get("/api/olts/999999999/pon-ports",
                            headers=_headers(ids.adm))
            assert r.status_code == 404
            r = await c.get(f"/api/olts/{ids.olt}/pon-ports",
                            headers=_headers(other.adm))
            assert r.status_code == 404
            r = await c.get(f"/api/olts/{ids.olt}/pon-ports",
                            headers=_headers(ids.adm))
            assert r.status_code == 200
            assert [(row["slot"], row["port"]) for row in r.json()] == [(1, 1)]
            r = await c.patch(f"/api/olts/{ids.olt}/pon-ports/1/1",
                              json={"max_onus": 64},
                              headers=_headers(ids.adm))
            assert r.status_code == 200
            assert r.json()["max_onus"] == 64
            r = await c.patch(f"/api/olts/{ids.olt}/pon-ports/9/9",
                              json={"max_onus": 64},
                              headers=_headers(ids.adm))
            assert r.status_code == 404
    finally:
        await _cleanup(ids)
        await _cleanup(other)


# ---------------------------------------------------------------- A329-3

@pytest.mark.asyncio
async def test_a329_3_jobs_pagination_extremes():
    await _require_db()
    tag = _tag()
    ids = await _seed_olt(tag, "pj")
    try:
        async with AsyncClient(
                transport=ASGITransport(app=app, raise_app_exceptions=False),
                base_url="http://t") as c:
            for params in ({"limit": 0}, {"limit": -1}, {"limit": 201},
                           {"offset": -5}, {"offset": 1000001},
                           {"limit": "1.5"}):
                r = await c.get("/api/jobs", params=params,
                                headers=_headers(ids.adm))
                assert r.status_code == 422, (params, r.text)
            # Offset maksimum sah: 200 kosong, total jujur.
            r = await c.get("/api/jobs", params={"offset": 1000000},
                            headers=_headers(ids.adm))
            assert r.status_code == 200
            assert r.json() == []
            assert r.headers["X-Total-Count"] == "0"
    finally:
        await _cleanup(ids)


@pytest.mark.asyncio
async def test_a329_3_configured_pagination_extremes():
    await _require_db()
    tag = _tag()
    ids = await _seed_olt(tag, "pc")
    try:
        async with SessionLocal() as db:
            db.add(_onu(tag, "pc", ids.olt, ids.pon))
            await db.commit()
        async with AsyncClient(
                transport=ASGITransport(app=app, raise_app_exceptions=False),
                base_url="http://t") as c:
            for params in ({"page": 0}, {"page": -1}, {"page": 10001},
                           {"size": 0}, {"size": 201}, {"size": -3}):
                r = await c.get("/api/onus", params=params,
                                headers=_headers(ids.adm))
                assert r.status_code == 422, (params, r.text)
            # Halaman di luar jangkauan: 200 kosong, total tetap.
            r = await c.get("/api/onus",
                            params={"page": 10000, "size": 50},
                            headers=_headers(ids.adm))
            assert r.status_code == 200
            assert r.json()["items"] == []
            assert r.json()["total"] == 1
    finally:
        await _cleanup(ids)


@pytest.mark.asyncio
async def test_a329_3_master_list_pagination_extremes():
    await _require_db()
    tag = _tag()
    ids = await _seed_olt(tag, "pm")
    try:
        async with AsyncClient(
                transport=ASGITransport(app=app, raise_app_exceptions=False),
                base_url="http://t") as c:
            for params in ({"limit": 0}, {"limit": -2},
                           {"limit": 5001}, {"offset": -1},
                           {"offset": 1000001}):
                r = await c.get("/api/remote-acls", params=params,
                                headers=_headers(ids.adm))
                assert r.status_code == 422, (params, r.text)
            r = await c.get("/api/remote-acls",
                            params={"offset": 1000000},
                            headers=_headers(ids.adm))
            assert r.status_code == 200
            assert r.json() == []
            assert r.headers["X-Total-Count"] == "0"
    finally:
        await _cleanup(ids)
