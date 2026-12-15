"""Putaran 325 rotasi A (API) + B (lapisan data).

A325-1: enqueue_push profil kecepatan menilai gerbang tulis
sebelum resolusi scope _get, sehingga profil hantu/di luar
scope menjawab 403 berisi keadaan konfigurasi global, bukan
404 kontrak scope (kelas F324-2). Gerbang kini sesudah _get
dan require_manager.

A325-2: create_and_enqueue_authorize menilai gerbang tulis
sebelum _check_authorize, sehingga OLT hantu/di luar scope
menjawab 403 yang sama, bukan 404. Gerbang kini sesudah
_check_authorize (yang tidak menulis baris apa pun).

B325-1: enam fungsi repository mati tanpa pemanggil
produksi/tes (count_onu_types, count_splitters,
count_presets, count_vlans, list_speed_profiles,
olt_repo.count_active) dihapus; pin memastikan nama itu
tidak hidup lagi dan modul tetap terimpor.

Pin ekor kosong daftar ber-total yang belum terpin putaran
321/324: profil kecepatan, master network (pool IP lewat
_master_page_with_total bersama), dan log per ONU.
"""

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, select, text

from app.core.db import SessionLocal, engine
from app.core.exceptions import ForbiddenError, NotFoundError
from app.models.activity_log import ActivityLog
from app.models.network_masters import IpPool
from app.models.olt import Olt, PonPort
from app.models.onu import Onu
from app.models.speed_profile import SpeedProfile
from app.models.user import User
from app.repositories import job_repo, master_data_repo, olt_repo, onu_repo
from app.schemas.onu import AuthorizeBody
from app.services import (
    job_service,
    master_data_service,
    network_master_service,
    onu_action_service,
    onu_service,
)
from app.services import speed_profile_service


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


def _user(tag: str, suffix: str, role: str = "admin",
          admin_id: int | None = None) -> User:
    return User(username=f"t325{suffix}_{tag}", full_name=tag,
                password_hash="x", role=role, admin_id=admin_id)


def _olt(tag: str, suffix: str, owner_id: int, seed: int) -> Olt:
    return Olt(name=f"t325{suffix}_{tag}", host="192.0.2.125",
               vendor="zte", model="C320", cli_username="x",
               cli_password_enc=b"x", snmp_community_enc=b"x",
               owner_id=owner_id, cli_port=27000 + seed % 6000,
               pon_port_count=1, max_onu_per_port=128)


# ---------------------------------------------------------------- A325-1

@pytest.mark.asyncio
async def test_a325_1_push_profile_out_of_scope_404_when_writes_off(
        monkeypatch):
    monkeypatch.setattr(
        onu_service.settings, "allow_write_commands", False)
    admin = SimpleNamespace(id=1, role="admin", admin_id=None)

    async def missing(_db, _profile_id, _user):
        raise NotFoundError("Speed profile not found")

    monkeypatch.setattr(speed_profile_service, "_get", missing)
    # Profil hantu/tenant lain: 404 kontrak scope, bukan 403
    # berisi keadaan konfigurasi global.
    with pytest.raises(NotFoundError):
        await speed_profile_service.enqueue_push(object(), 999999, admin)

    async def found(_db, profile_id, _user):
        return SimpleNamespace(id=profile_id, olt_id=7, is_active=True)

    monkeypatch.setattr(speed_profile_service, "_get", found)
    # Kontrol dalam scope: gerbang tulis tetap 403.
    with pytest.raises(ForbiddenError):
        await speed_profile_service.enqueue_push(object(), 7, admin)


# ---------------------------------------------------------------- A325-2

@pytest.mark.asyncio
async def test_a325_2_authorize_out_of_scope_404_when_writes_off(
        monkeypatch):
    monkeypatch.setattr(
        onu_service.settings, "allow_write_commands", False)
    admin = SimpleNamespace(id=1, role="admin", admin_id=None)
    body = AuthorizeBody(olt_id=999999, serial_number="ZTEG0325AB01",
                         customer_name="T325")

    async def missing(_db, _body, _user):
        raise NotFoundError("OLT not found")

    monkeypatch.setattr(onu_service, "_check_authorize", missing)
    # OLT hantu/di luar scope: 404 kontrak scope, bukan 403.
    with pytest.raises(NotFoundError):
        await onu_service.create_and_enqueue_authorize(
            object(), body, admin)

    async def found(_db, _body, _user):
        return SimpleNamespace(onu_type=None, pon_port_id=1)

    monkeypatch.setattr(onu_service, "_check_authorize", found)
    # Kontrol dalam scope: gerbang tulis tetap 403 dan tidak
    # ada baris ONU yang disisipkan sebelum gerbang itu.
    with pytest.raises(ForbiddenError):
        await onu_service.create_and_enqueue_authorize(
            object(), body, admin)


# ---------------------------------------------------------------- B325-1

def test_b325_1_dead_repository_functions_removed():
    for module, name in (
            (master_data_repo, "count_onu_types"),
            (master_data_repo, "count_splitters"),
            (master_data_repo, "count_presets"),
            (onu_repo, "count_vlans"),
            (onu_repo, "list_speed_profiles"),
            (olt_repo, "count_active"),
            # Putaran kedua (auditor B): nol referensi app+tes.
            (job_repo, "exists_active_for_olt"),
            (network_master_service, "list_voip_profiles"),
            (onu_action_service, "speed_profile_names")):
        assert not hasattr(module, name), (
            f"{module.__name__}.{name} hidup lagi tanpa pemanggil")


# ------------------------------------------------------- pin ekor kosong

@pytest.mark.asyncio
async def test_b325_pin_speed_profiles_tail_keeps_total():
    await _require_db()
    tag = _tag()
    seed = int(tag, 16)
    async with SessionLocal() as db:
        adm = _user(tag, "a")
        db.add(adm)
        await db.flush()
        olt = _olt(tag, "s", adm.id, seed)
        db.add(olt)
        await db.flush()
        profiles = [SpeedProfile(name=f"SP325-{i}-{tag}",
                                 direction="download",
                                 speed_kbps=10000, olt_id=olt.id)
                    for i in range(3)]
        db.add_all(profiles)
        await db.commit()
        ids = SimpleNamespace(a=adm.id, olt=olt.id,
                              profiles=[p.id for p in profiles])
        viewer = SimpleNamespace(id=adm.id, role="admin", admin_id=None)
    try:
        async with SessionLocal() as db:
            rows, total = await speed_profile_service.list_profiles_page(
                db, ids.olt, viewer, q=tag, limit=2, offset=0)
            assert total == 3 and len(rows) == 2
            rows, total = await speed_profile_service.list_profiles_page(
                db, ids.olt, viewer, q=tag, limit=2, offset=10)
            assert rows == [] and total == 3
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(SpeedProfile).where(
                SpeedProfile.id.in_(ids.profiles)))
            await db.execute(delete(Olt).where(Olt.id == ids.olt))
            await db.execute(delete(User).where(User.id == ids.a))
            await db.commit()


@pytest.mark.asyncio
async def test_b325_pin_network_master_tail_keeps_total():
    await _require_db()
    tag = _tag()
    seed = int(tag, 16)
    async with SessionLocal() as db:
        adm = _user(tag, "a")
        db.add(adm)
        await db.flush()
        olt = _olt(tag, "n", adm.id, seed)
        db.add(olt)
        await db.flush()
        pools = [IpPool(name=f"POOL325-{i}-{tag}",
                        cidr=f"10.99.{i}.0/24", kind="wan",
                        olt_id=olt.id)
                 for i in range(3)]
        db.add_all(pools)
        await db.commit()
        ids = SimpleNamespace(a=adm.id, olt=olt.id,
                              pools=[p.id for p in pools])
        viewer = SimpleNamespace(id=adm.id, role="admin", admin_id=None)
    try:
        async with SessionLocal() as db:
            rows, total = await network_master_service.list_ip_pools_page(
                db, viewer, ids.olt, limit=2, offset=0)
            assert total == 3 and len(rows) == 2
            rows, total = await network_master_service.list_ip_pools_page(
                db, viewer, ids.olt, limit=2, offset=10)
            assert rows == [] and total == 3
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(IpPool).where(
                IpPool.id.in_(ids.pools)))
            await db.execute(delete(Olt).where(Olt.id == ids.olt))
            await db.execute(delete(User).where(User.id == ids.a))
            await db.commit()


@pytest.mark.asyncio
async def test_b325_pin_onu_logs_tail_keeps_total():
    await _require_db()
    tag = _tag()
    seed = int(tag, 16)
    serial = f"T325{tag}".upper()
    async with SessionLocal() as db:
        adm = _user(tag, "a")
        db.add(adm)
        await db.flush()
        olt = _olt(tag, "l", adm.id, seed)
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        db.add(pon)
        await db.flush()
        onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                  serial_number=serial, status="online",
                  config_state="success")
        db.add(onu)
        await db.flush()
        logs = [ActivityLog(action="onu.reboot", entity_type="onu",
                            entity_id=str(onu.id), success=True,
                            user_id=adm.id, olt_id=olt.id,
                            onu_id=onu.id,
                            created_at=datetime.now(UTC))
                for _ in range(3)]
        db.add_all(logs)
        await db.commit()
        ids = SimpleNamespace(a=adm.id, olt=olt.id, pon=pon.id,
                              onu=onu.id)
        viewer = SimpleNamespace(id=adm.id, role="admin", admin_id=None)
    try:
        async with SessionLocal() as db:
            rows, total = await onu_service.onu_logs_with_total(
                db, serial, 2, viewer, offset=0)
            assert total == 3 and len(rows) == 2
            rows, total = await onu_service.onu_logs_with_total(
                db, serial, 2, viewer, offset=10)
            assert rows == [] and total == 3
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(ActivityLog).where(
                ActivityLog.onu_id == ids.onu))
            await db.execute(delete(Onu).where(Onu.id == ids.onu))
            await db.execute(delete(PonPort).where(
                PonPort.id == ids.pon))
            await db.execute(delete(Olt).where(Olt.id == ids.olt))
            await db.execute(delete(User).where(User.id == ids.a))
            await db.commit()


# ---------------------------------------------------------------- A325-3

@pytest.mark.asyncio
async def test_a325_3_ghost_route_404_405_not_swallowed_by_gates():
    from httpx import ASGITransport, AsyncClient

    from app.main import app

    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        # Path hantu: query asing tidak mengubah 404 menjadi 422.
        r = await c.get("/api/rute-hantu-325?foo=1")
        assert r.status_code == 404
        r = await c.get("/api/rute-hantu-325")
        assert r.status_code == 404
        # Body ke path hantu: 404, bukan 422 body tak diterima.
        r = await c.post("/api/rute-hantu-325", json={"x": 1})
        assert r.status_code == 404
        # Metode salah pada rute nyata: 405 + Allow, query
        # asing tidak mengubahnya menjadi 422.
        r = await c.post("/api/system/status?page=2")
        assert r.status_code == 405
        assert "GET" in r.headers.get("allow", "")
        r = await c.post("/api/system/status", json={"x": 1})
        assert r.status_code == 405
        # Kontrol: query asing pada rute nyata tetap 422
        # (header Authorization ada, jadi gerbang menilai).
        r = await c.get("/api/olts?foo=1",
                        headers={"Authorization": "Bearer x"})
        assert r.status_code == 422
        # Kontrol: rute ber-auth tanpa Authorization tetap 401.
        r = await c.get("/api/olts?foo=1")
        assert r.status_code == 401


# ---------------------------------------------------------------- A325-4

@pytest.mark.asyncio
async def test_a325_4_bulk_writes_off_keeps_per_item_results(monkeypatch):
    monkeypatch.setattr(
        onu_service.settings, "allow_write_commands", False)
    admin = SimpleNamespace(id=1, role="admin", admin_id=None)

    async def no_targets(_db, ordered, _user):
        return {}, set()

    monkeypatch.setattr(
        onu_service, "_resolve_enqueue_targets", no_targets)
    # Serial hantu: hasil per item seperti writes hidup,
    # bukan 403 satu permintaan.
    results = await onu_service.enqueue_bulk(
        object(), ["GHOST32501"], "reboot_onu", admin, None)
    assert len(results) == 1
    assert results[0]["job_id"] is None
    assert "not found" in results[0]["error"]

    # Bentuk payload salah: 422, bukan 403.
    with pytest.raises(Exception) as excinfo:
        await onu_service.enqueue_bulk(
            object(), ["GHOST32501"], "set_state", admin, {})
    assert excinfo.value.status_code == 422

    async def one_target(_db, ordered, _user):
        onu = SimpleNamespace(id=5, olt_id=7, pon_port_id=9,
                              config_state="success", onu_index=1)
        return {ordered[0]: onu}, set()

    monkeypatch.setattr(
        onu_service, "_resolve_enqueue_targets", one_target)
    # Target sah dalam scope: gerbang tulis menjawab 403
    # sebelum loop enqueue.
    with pytest.raises(ForbiddenError):
        await onu_service.enqueue_bulk(
            object(), ["REAL325001"], "reboot_onu", admin, None)


# ---------------------------------------------------------------- A325-5

@pytest.mark.asyncio
async def test_a325_5_pon_admin_ghost_pon_404_when_writes_off(monkeypatch):
    from app.services import olt_service

    monkeypatch.setattr(
        onu_service.settings, "allow_write_commands", False)
    admin = SimpleNamespace(id=1, role="admin", admin_id=None)

    async def fake_olt(_db, olt_id, _user):
        return SimpleNamespace(id=olt_id)

    monkeypatch.setattr(olt_service, "get_olt_for_action", fake_olt)

    async def missing_pon(_db, _olt_id, slot, port, _user):
        raise NotFoundError(f"Port PON {slot}/{port} not found on this OLT")

    monkeypatch.setattr(olt_service, "_get_pon", missing_pon)
    with pytest.raises(NotFoundError):
        await olt_service.set_pon_admin(
            object(), 7, 9, 9, True, admin)

    async def found_pon(_db, _olt_id, slot, port, _user):
        return SimpleNamespace(id=3, slot=slot, port=port)

    monkeypatch.setattr(olt_service, "_get_pon", found_pon)
    # PON nyata: gerbang tulis tetap 403.
    with pytest.raises(ForbiddenError):
        await olt_service.set_pon_admin(
            object(), 7, 1, 1, True, admin)


# ---------------------------------------------------------------- A325-6

@pytest.mark.asyncio
async def test_a325_6_replace_confirm_after_scope(monkeypatch):
    admin = SimpleNamespace(id=1, role="admin", admin_id=None)

    async def no_targets(_db, ordered, _user):
        return {}, set()

    monkeypatch.setattr(
        onu_service, "_resolve_enqueue_targets", no_targets)
    # Serial hantu tanpa confirm: 404 scope, bukan 422.
    with pytest.raises(NotFoundError):
        await onu_service.enqueue_onu_job(
            object(), "GHOST32501", "replace_onu", admin,
            {"serial_number": "NEW032500001"})

    async def one_target(_db, ordered, _user):
        onu = SimpleNamespace(id=5, olt_id=7, pon_port_id=9,
                              config_state="success", onu_index=1,
                              serial_number="REAL325001")
        return {ordered[0]: onu}, set()

    monkeypatch.setattr(
        onu_service, "_resolve_enqueue_targets", one_target)

    async def ok_states(_db, _ids):
        return {7: (True, None)}

    monkeypatch.setattr(onu_service, "_olt_states", ok_states)

    async def not_taken(_db, _olt_id, _serial, exclude_id=None):
        return False

    monkeypatch.setattr(onu_service, "_serial_taken", not_taken)
    # ONU sah tanpa confirm: tetap 422 konfirmasi.
    with pytest.raises(Exception) as excinfo:
        await onu_service.enqueue_onu_job(
            object(), "REAL325001", "replace_onu", admin,
            {"serial_number": "NEW032500001"})
    assert excinfo.value.status_code == 422
    assert "confirm" in excinfo.value.message


@pytest.mark.asyncio
async def test_a325_6_graph_delete_confirm_after_scope(monkeypatch):
    from datetime import date

    from app.schemas.graph_data import GraphDeleteRequest
    from app.services import graph_data_service as graph_svc

    admin = SimpleNamespace(id=1, role="admin", admin_id=None)
    body = GraphDeleteRequest(
        kinds=["signal"], date_from=date(2026, 12, 1),
        date_to=date(2026, 12, 2), olt_id=999999, confirm=False)

    async def missing_scope(_db, _user, _olt_id, _serial, **_kw):
        raise NotFoundError("OLT 999999 not found")

    monkeypatch.setattr(graph_svc, "_onu_ids", missing_scope)
    # olt_id hantu tanpa confirm: 404 scope, bukan 422.
    with pytest.raises(NotFoundError):
        await graph_svc.delete_range(object(), body, admin)

    async def ok_scope(_db, _user, _olt_id, _serial, **_kw):
        return [1]

    monkeypatch.setattr(graph_svc, "_onu_ids", ok_scope)

    async def materialize(_db, onu_ids):
        return onu_ids

    monkeypatch.setattr(graph_svc, "_materialize_onu_ids", materialize)
    # Cakupan sah tanpa confirm: tetap 422 dan penanda
    # kotor tidak tertulis (materialize tidak dipanggil
    # sesudahnya karena galat mendahului penanda).
    with pytest.raises(Exception) as excinfo:
        await graph_svc.delete_range(object(), body, admin)
    assert excinfo.value.status_code == 422


# ---------------------------------------------------------------- B325-2

@pytest.mark.asyncio
async def test_b325_2_batch_delete_ordered_by_sampled_at(monkeypatch):
    await _require_db()
    from datetime import timedelta

    from sqlalchemy import event, func, select

    from app.models.onu import OnuSignalHistory
    from app.services import graph_data_service as graph_svc

    tag = _tag()
    seed = int(tag, 16)
    base = datetime.now(UTC) - timedelta(days=1)
    async with SessionLocal() as db:
        adm = _user(tag, "a")
        db.add(adm)
        await db.flush()
        olt = _olt(tag, "g", adm.id, seed)
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        db.add(pon)
        await db.flush()
        onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                  serial_number=f"T325{tag}".upper(), status="online",
                  config_state="success")
        db.add(onu)
        await db.flush()
        db.add_all([OnuSignalHistory(
            onu_id=onu.id, rx_power_dbm=-23.0, status="online",
            sampled_at=base + timedelta(minutes=i), source="optical")
            for i in range(25)])
        await db.commit()
        ids = SimpleNamespace(a=adm.id, olt=olt.id, pon=pon.id,
                              onu=onu.id)
    statements: list[str] = []

    def _capture(_conn, _cursor, statement, _params, _ctx, _many):
        if "onu_signal_history" in statement and (
                "DELETE" in statement or "SELECT" in statement):
            statements.append(statement)

    monkeypatch.setattr(graph_svc, "BATCH", 10)
    event.listen(engine.sync_engine, "before_cursor_execute", _capture)
    try:
        async with SessionLocal() as db:
            removed = await graph_svc._delete_batched(
                db, OnuSignalHistory,
                graph_svc._range_filter(
                    OnuSignalHistory, base - timedelta(hours=1),
                    base + timedelta(hours=2), [ids.onu], db))
            left = await db.scalar(
                select(func.count()).select_from(OnuSignalHistory)
                .where(OnuSignalHistory.onu_id == ids.onu))
        assert removed == 25 and left == 0
        # Tiga batch (10+10+5): tiap batch diawali SELECT kunci
        # terurut (sampled_at, onu_id, id), dan SELECT batch
        # kedua/ketiga membawa perbandingan tupel kursor
        # sehingga awalan mati tidak dipindai ulang.
        deletes = [s for s in statements if "DELETE" in s]
        key_selects = [s for s in statements
                       if "SELECT" in s and "sampled_at" in s
                       and "ORDER BY" in s]
        assert len(deletes) == 3
        assert len(key_selects) >= 3
        assert any(">" in s and "sampled_at" in s
                   for s in key_selects[1:])
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute",
                     _capture)
        async with SessionLocal() as db:
            await db.execute(delete(OnuSignalHistory).where(
                OnuSignalHistory.onu_id == ids.onu))
            await db.execute(delete(Onu).where(Onu.id == ids.onu))
            await db.execute(delete(PonPort).where(
                PonPort.id == ids.pon))
            await db.execute(delete(Olt).where(Olt.id == ids.olt))
            await db.execute(delete(User).where(User.id == ids.a))
            await db.commit()


# ---------------------------------------------------------------- B325-3

@pytest.mark.asyncio
async def test_b325_3_index_include_covers_hot_probes():
    await _require_db()
    async with SessionLocal() as db:
        defs = {r[0]: r[1] for r in (await db.execute(text(
            "SELECT indexname, indexdef FROM pg_indexes WHERE "
            "indexname IN ('ix_jobs_write_busy_olt', "
            "'ix_onus_olt_id_all')"))).all()}
        assert "zombie_until" in defs["ix_jobs_write_busy_olt"]
        assert "pon_port_id" in defs["ix_onus_olt_id_all"]
        # Index Only Scan hanya dipilih planner bila visibility map
        # menandai halaman all-visible; DB tes yang berputar lama
        # membuat planner memilih indeks pesaing dengan heap fetch.
        # VACUUM ANALYZE (autocommit, di luar transaksi tes)
        # memulihkan keadaan yang dinilai pin ini.
        async with engine.connect() as conn:
            await conn.execution_options(isolation_level="AUTOCOMMIT")
            await conn.execute(text("VACUUM (ANALYZE) jobs"))
            await conn.execute(text("VACUUM (ANALYZE) onus"))
        await db.execute(text("SET LOCAL enable_seqscan = off"))
        plan = "\n".join(r[0] for r in (await db.execute(text(
            "EXPLAIN SELECT id, zombie_until FROM jobs WHERE "
            "olt_id = 1 AND (status = 'running' OR error_code IN "
            "('JobTimeoutError', 'WorkerDied')) AND "
            "zombie_until > now()"))).all())
        assert "Index Only Scan" in plan, plan
        plan = "\n".join(r[0] for r in (await db.execute(text(
            "EXPLAIN SELECT id FROM onus WHERE olt_id = 1 AND "
            "pon_port_id = 1"))).all())
        assert "Index Only Scan" in plan, plan
        await db.rollback()


# ---------------------------------------------------------------- B325-4

@pytest.mark.asyncio
async def test_b325_4_pon_legacy_ids_scoped_by_olt():
    await _require_db()
    from sqlalchemy import event

    from app.services import graph_data_service as graph_svc

    tag = _tag()
    seed = int(tag, 16)
    async with SessionLocal() as db:
        adm = _user(tag, "p")
        db.add(adm)
        await db.flush()
        olt = _olt(tag, "p", adm.id, seed)
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        db.add(pon)
        await db.flush()
        gone = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                   serial_number=f"T325P{tag}".upper(),
                   status="online", config_state="success",
                   deleted_at=datetime.now(UTC))
        db.add(gone)
        await db.commit()
        ids = SimpleNamespace(a=adm.id, olt=olt.id, pon=pon.id,
                              onu=gone.id)
    statements: list[str] = []

    def _capture(_conn, _cursor, statement, _params, _ctx, _many):
        if "FROM onus" in statement and "pon_port_id" in statement:
            statements.append(statement)

    event.listen(engine.sync_engine, "before_cursor_execute", _capture)
    try:
        async with SessionLocal() as db:
            adm = await db.get(User, ids.a)
            out = await graph_svc.pon_traffic_series(
                db, adm, ids.olt, 1, 1, "1d")
        assert out.points == []
        # Query legacy_ids kini berpredikat olt_id (dapat
        # dilayani ix_onus_olt_id_all) dan tetap tanpa saringan
        # deleted_at: anggota ter-soft-delete tetap anggota.
        legacy = [s for s in statements if "deleted_at" not in s]
        assert legacy and all("olt_id" in s for s in legacy), statements
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute",
                     _capture)
        async with SessionLocal() as db:
            await db.execute(delete(Onu).where(Onu.id == ids.onu))
            await db.execute(delete(PonPort).where(
                PonPort.id == ids.pon))
            await db.execute(delete(Olt).where(Olt.id == ids.olt))
            await db.execute(delete(User).where(User.id == ids.a))
            await db.commit()


# ---------------------------------------------------------------- B325-5

@pytest.mark.asyncio
async def test_b325_5_delete_splitter_serialized_with_binder():
    await _require_db()
    import asyncio

    from app.core.exceptions import ConflictError
    from app.models.splitter import Splitter
    from app.models.zone import Zone

    tag = _tag()
    seed = int(tag, 16)
    async with SessionLocal() as db:
        adm = _user(tag, "s")
        db.add(adm)
        await db.flush()
        olt = _olt(tag, "s", adm.id, seed)
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        db.add(pon)
        zone = Zone(name=f"z325{tag}", owner_id=adm.id)
        db.add(zone)
        await db.flush()
        splitter = Splitter(name=f"sp325{tag}", zone_id=zone.id,
                            type="odp", ratio="1:8", capacity=8)
        db.add(splitter)
        onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                  serial_number=f"T325S{tag}".upper(),
                  status="online", config_state="success")
        db.add(onu)
        await db.commit()
        ids = SimpleNamespace(a=adm.id, olt=olt.id, pon=pon.id,
                              zone=zone.id, sp=splitter.id,
                              onu=onu.id)
    try:
        # Pengikat memegang kunci splitter FOR UPDATE lalu
        # menempelkan ONU dan commit; delete_splitter yang
        # berjalan bersamaan harus menunggu kunci itu lalu
        # menjawab 409 spesifik pemakaian, bukan 409 generik
        # FK atau menghapus splitter yang baru terpakai.
        async with SessionLocal() as binder:
            await binder.scalar(select(Splitter.id).where(
                Splitter.id == ids.sp).with_for_update())

            async def _delete():
                async with SessionLocal() as db:
                    adm = await db.get(User, ids.a)
                    await master_data_service.delete_splitter(
                        db, ids.sp, adm)

            task = asyncio.create_task(_delete())
            await asyncio.sleep(0.5)
            assert not task.done(), (
                "delete_splitter tidak menunggu kunci baris")
            onu = await binder.get(Onu, ids.onu)
            onu.splitter_id = ids.sp
            onu.splitter_port = 1
            await binder.commit()
        with pytest.raises(ConflictError, match="still used by an ONU"):
            await asyncio.wait_for(task, timeout=10)
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(Onu).where(Onu.id == ids.onu))
            await db.execute(delete(Splitter).where(
                Splitter.id == ids.sp))
            await db.execute(delete(Zone).where(Zone.id == ids.zone))
            await db.execute(delete(PonPort).where(
                PonPort.id == ids.pon))
            await db.execute(delete(Olt).where(Olt.id == ids.olt))
            await db.execute(delete(User).where(User.id == ids.a))
            await db.commit()


# ------------------------------------------------------- pin ekor tambahan

@pytest.mark.asyncio
async def test_b325_pin_olt_active_and_job_summaries_tail():
    await _require_db()
    tag = _tag()
    seed = int(tag, 16)
    async with SessionLocal() as db:
        adm = _user(tag, "t")
        db.add(adm)
        await db.flush()
        olt = _olt(tag, "t", adm.id, seed)
        db.add(olt)
        await db.commit()
        ids = SimpleNamespace(a=adm.id, olt=olt.id)
    try:
        async with SessionLocal() as db:
            rows, total = await olt_repo.list_active_with_total(
                db, None, limit=5, offset=10 ** 6)
            assert rows == [] and total >= 1
            rows, total = await job_service.list_job_summaries_with_total(
                db, None, limit=5, offset=10 ** 6)
            assert rows == [] and total >= 0
            # Total ekor sama dengan total halaman pertama.
            _r, total_first = (
                await job_service.list_job_summaries_with_total(
                    db, None, limit=5, offset=0))
            assert total == total_first
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(Olt).where(Olt.id == ids.olt))
            await db.execute(delete(User).where(User.id == ids.a))
            await db.commit()


# ---------------------------------------------------------------- B325-6

@pytest.mark.asyncio
async def test_b325_6_series_bracket_recomputes_after_change(monkeypatch):
    await _require_db()
    from app.services import graph_data_service as graph_svc

    tag = _tag()
    async with SessionLocal() as db:
        adm = _user(tag, "b")
        db.add(adm)
        await db.commit()
        adm_id = adm.id
    from app.schemas.graph_data import GraphSeriesPoint

    stale = GraphSeriesPoint(sampled_at=datetime.now(UTC),
                             rx_dbm=-30.0)
    fresh = GraphSeriesPoint(sampled_at=datetime.now(UTC),
                             rx_dbm=-23.0)
    calls = {"n": 0}

    async def fake_compute(db, kind, onu_ids, start, end, bucket_min):
        calls["n"] += 1
        if calls["n"] == 1:
            # Perubahan commit di tengah hitungan pertama:
            # generasi bergeser seperti delete/refresh.
            graph_svc._bump_cache_generation()
            return [stale]
        return [fresh]

    monkeypatch.setattr(graph_svc, "_compute_series_points",
                        fake_compute)
    try:
        async with SessionLocal() as db:
            adm = await db.get(User, adm_id)
            out = await graph_svc.series(db, adm, "traffic", "1d")
        # Hitungan pertama membaca campuran keadaan; kurung
        # bergeser sehingga seri dihitung ulang dan respons
        # menyajikan hasil sesudah perubahan.
        assert calls["n"] == 2
        assert out.points == [fresh]
        # Tanpa perubahan di tengah, kurung tetap: satu
        # hitungan saja.
        calls["n"] = 0

        async def calm_compute(db, kind, onu_ids, start, end,
                               bucket_min):
            calls["n"] += 1
            return [fresh]

        monkeypatch.setattr(graph_svc, "_compute_series_points",
                            calm_compute)
        graph_svc._series_cache.clear()
        async with SessionLocal() as db:
            adm = await db.get(User, adm_id)
            out = await graph_svc.series(db, adm, "traffic", "1d")
        assert calls["n"] == 1
        assert out.points == [fresh]
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(User).where(User.id == adm_id))
            await db.commit()
