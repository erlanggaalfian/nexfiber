"""Putaran 154: dua temuan live induk.

C154-1: _vacuum_rollup memanggil .execute on coroutine
AsyncConnection.execution_options tanpa await, sehingga VACUUM
rollup is not pernah jalan di produksi (AttributeError tertelan
except + RuntimeWarning coroutine never awaited, jurnal worker
2026-12-08 03:05 WIB). Fake tes 144 meniru execution_options
sinkron sehingga bug-nya lolos; tes di sini memakai fake yang
setia on kontrak async SQLAlchemy.

C154-2: loop klaim worker membeku 15+-minute time limit (heartbeat dan
last_poll_at berhenti, jobs_pending menumpuk, scheduler tetap
jalan): heartbeat, stale-release, dan klaim berbagi satu loop
tanpa batas waktu, dan satu instans advance_active_chains
menggantung sehingga tick berikutnya dilewatkan scheduler.
Tiap langkah kini dibatasi wait_for dengan peringatan log.
"""

import asyncio
import logging
import warnings
from types import SimpleNamespace

import pytest

from app.core.exceptions import ForbiddenError, NotFoundError, ValidationAppError
from app.services import genieacs_service, graph_data_service as svc
from app.services import (job_service, master_data_service, olt_onboarding,
                          olt_service, onu_service, speed_profile_service,
                          tr069_service, user_service, vlan_service)
from app.worker import main as worker_main

# --- C154-1: VACUUM rollup benar-benar mengeksekusi --------------------------


class _AsyncVacuumConn:
    """Koneksi palsu setia kontrak AsyncConnection: execution_options
    adalah coroutine yang mengembalikan koneksi yang sama."""

    def __init__(self, record):
        self._record = record

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def execution_options(self, **kwargs):
        self._record.append(("options", kwargs))
        return self

    async def execute(self, stmt):
        self._record.append(("execute", str(stmt)))
        return None


class _AsyncVacuumDb:
    def __init__(self):
        self.record = []
        record = self.record
        self.bind = SimpleNamespace(
            dialect=SimpleNamespace(name="postgresql"),
            connect=lambda: _AsyncVacuumConn(record))


@pytest.mark.asyncio
async def test_vacuum_rollup_mengeksekusi_vacuum():
    db = _AsyncVacuumDb()
    with warnings.catch_warnings():
        # Coroutine yang tidak di-await memunculkan RuntimeWarning:
        # bentuk lama gagal di sini dua kali (execute tidak tercatat
        # dan warning muncul).
        warnings.simplefilter("error", RuntimeWarning)
        await svc._vacuum_rollup(db)
    assert db.record == [
        ("options", {"isolation_level": "AUTOCOMMIT"}),
        ("execute", "VACUUM onu_graph_rollup"),
        # Tingkat kasar (putaran 183) divacuum pada koneksi yang sama.
        ("execute", "VACUUM onu_graph_rollup_coarse"),
    ]


# --- C154-2: langkah loop klaim berbatas waktu -------------------------------


@pytest.mark.asyncio
async def test_run_bounded_mengembalikan_nilai():
    async def ok():
        return 42

    assert await worker_main._run_bounded(ok(), 1.0, "uji") == 42


@pytest.mark.asyncio
async def test_run_bounded_timeout_none_dan_peringatan(caplog):
    async def hang():
        await asyncio.sleep(60)

    with caplog.at_level(logging.WARNING, logger="nexfiber.worker"):
        assert await worker_main._run_bounded(hang(), 0.05, "uji macet") is None
    assert any("uji macet" in r.message for r in caplog.records)


@pytest.mark.asyncio
async def test_run_bounded_galat_lain_diteruskan():
    async def boom():
        raise ValueError("rusak")

    with pytest.raises(ValueError):
        await worker_main._run_bounded(boom(), 1.0, "uji")


@pytest.mark.asyncio
async def test_loop_klaim_lanjut_sesudah_heartbeat_menggantung(monkeypatch):
    """Heartbeat yang menggantung is not boleh menghentikan klaim:
    loop membatalkannya on batas waktu lalu tetap mengklaim."""
    calls = {"heartbeat": 0, "claim": 0, "stale": 0}

    async def hang_heartbeat():
        calls["heartbeat"] += 1
        await asyncio.sleep(60)

    async def fake_stale():
        calls["stale"] += 1

    async def fake_claim():
        calls["claim"] += 1
        return None

    async def fake_listener(wake, stop):
        await stop.wait()

    monkeypatch.setattr(worker_main, "heartbeat", hang_heartbeat)
    monkeypatch.setattr(worker_main, "release_stale", fake_stale)
    monkeypatch.setattr(worker_main, "claim_one", fake_claim)
    monkeypatch.setattr(worker_main, "_listen_job_notifications",
                        fake_listener)
    monkeypatch.setattr(worker_main, "HEARTBEAT_TIMEOUT_S", 0.05)
    monkeypatch.setattr(worker_main, "STALE_RELEASE_TIMEOUT_S", 0.05)
    monkeypatch.setattr(worker_main, "CLAIM_TIMEOUT_S", 0.05)
    monkeypatch.setattr(worker_main, "POLL_INTERVAL_S", 0.01)
    monkeypatch.setattr(worker_main, "HEARTBEAT_INTERVAL_S", 0.02)
    monkeypatch.setattr(worker_main, "STALE_CHECK_INTERVAL_S", 0.02)

    stop = asyncio.Event()
    task = asyncio.create_task(worker_main.run(stop))
    await asyncio.sleep(0.4)
    stop.set()
    await asyncio.wait_for(task, 2.0)
    assert calls["heartbeat"] >= 2  # dicoba lagi sesudah dibatalkan
    assert calls["claim"] >= 2      # klaim tetap jalan di siklus yang sama
    assert calls["stale"] >= 2


@pytest.mark.asyncio
async def test_loop_klaim_lanjut_sesudah_klaim_menggantung(monkeypatch):
    """Klaim yang menggantung dibatalkan batasnya; heartbeat siklus
    berikutnya tetap terkirim."""
    calls = {"heartbeat": 0, "claim": 0}

    async def fake_heartbeat():
        calls["heartbeat"] += 1

    async def hang_claim():
        calls["claim"] += 1
        await asyncio.sleep(60)

    async def fake_stale():
        return None

    async def fake_listener(wake, stop):
        await stop.wait()

    monkeypatch.setattr(worker_main, "heartbeat", fake_heartbeat)
    monkeypatch.setattr(worker_main, "release_stale", fake_stale)
    monkeypatch.setattr(worker_main, "claim_one", hang_claim)
    monkeypatch.setattr(worker_main, "_listen_job_notifications",
                        fake_listener)
    monkeypatch.setattr(worker_main, "HEARTBEAT_TIMEOUT_S", 0.05)
    monkeypatch.setattr(worker_main, "STALE_RELEASE_TIMEOUT_S", 0.05)
    monkeypatch.setattr(worker_main, "CLAIM_TIMEOUT_S", 0.05)
    monkeypatch.setattr(worker_main, "POLL_INTERVAL_S", 0.01)
    monkeypatch.setattr(worker_main, "HEARTBEAT_INTERVAL_S", 0.02)
    monkeypatch.setattr(worker_main, "STALE_CHECK_INTERVAL_S", 60)

    stop = asyncio.Event()
    task = asyncio.create_task(worker_main.run(stop))
    await asyncio.sleep(0.4)
    stop.set()
    await asyncio.wait_for(task, 2.0)
    assert calls["claim"] >= 2
    assert calls["heartbeat"] >= 2


@pytest.mark.asyncio
async def test_heartbeat_job_refresh_menggantung_tetap_berputar(monkeypatch):
    """Refresh locked_at yang menggantung dibatalkan batasnya dan
    loop heartbeat job mencoba lagi, not berhenti selamanya."""
    refreshes = []

    async def hang_refresh(db, job_id, started_at=None):
        refreshes.append(job_id)
        await asyncio.sleep(60)

    class _FakeSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def commit(self):
            return None

    monkeypatch.setattr(worker_main.job_repo, "refresh_lock", hang_refresh)
    monkeypatch.setattr(worker_main, "SessionLocal", lambda: _FakeSession())
    monkeypatch.setattr(worker_main, "JOB_HEARTBEAT_INTERVAL_S", 0.01)
    monkeypatch.setattr(worker_main, "JOB_HEARTBEAT_REFRESH_TIMEOUT_S", 0.03)

    stop = asyncio.Event()
    task = asyncio.create_task(
        worker_main._heartbeat_loop(7, stop, claim_token=None))
    await asyncio.sleep(0.3)
    stop.set()
    await asyncio.wait_for(task, 2.0)
    assert len(refreshes) >= 2


# --- C154-2: pemajuan rantai berbatas waktu ----------------------------------


class _ChainResult:
    def __init__(self, keys):
        self._keys = keys

    def scalars(self):
        return SimpleNamespace(all=lambda: list(self._keys))


class _ChainSession:
    def __init__(self, record, keys):
        self._record = record
        self._keys = keys

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def execute(self, stmt):
        return _ChainResult(self._keys)

    async def commit(self):
        self._record.append("commit")

    async def rollback(self):
        self._record.append("rollback")


@pytest.mark.asyncio
async def test_rantai_menggantung_tidak_menghentikan_rantai_lain(monkeypatch):
    """Rantai OLT 7 menggantung (mis. menunggu kunci baris OLT dari
    transaksi fase tulis yang macet): pemajuannya dibatalkan batas
    waktu + rollback, rantai OLT 8 tetap dimajukan dan ter-commit,
    dan tick selesai cepat alih-alih menggantung tanpa batas."""
    record = []
    advanced = []

    async def fake_advance(db, olt_id):
        advanced.append(olt_id)
        if olt_id == 7:
            await asyncio.sleep(60)
        return {}

    monkeypatch.setattr(
        olt_onboarding, "SessionLocal",
        lambda: _ChainSession(record, ["olt_sync:7", "olt_sync:8"]))
    monkeypatch.setattr(olt_onboarding, "advance_chain", fake_advance)
    monkeypatch.setattr(olt_onboarding, "CHAIN_ADVANCE_TIMEOUT_S", 0.05)

    await asyncio.wait_for(olt_onboarding.advance_active_chains(), 2.0)
    assert advanced == [7, 8]
    assert record == ["rollback", "commit"]


@pytest.mark.asyncio
async def test_kunci_rantai_menggantung_tick_dilewati(monkeypatch):
    """Query kunci rantai yang menggantung melewatkan tick ini
    dengan peringatan, not menggantung instans scheduler."""
    class _HangSession(_ChainSession):
        async def execute(self, stmt):
            await asyncio.sleep(60)

    monkeypatch.setattr(
        olt_onboarding, "SessionLocal",
        lambda: _HangSession([], []))
    monkeypatch.setattr(olt_onboarding, "CHAIN_KEYS_TIMEOUT_S", 0.05)

    await asyncio.wait_for(olt_onboarding.advance_active_chains(), 2.0)


# --- B154-1: kbps profil device dibatasi di titik tulis -------------------


def _device_profile(name, direction, kbps):
    return SimpleNamespace(name=name, direction=direction, kbps=kbps)


def test_merge_profiles_kbps_di_luar_rentang_dilewati():
    device = [
        _device_profile("SENTINEL_DN", "download", 2_147_483_647),
        _device_profile("RAKSASA_DN", "download", 10**20),
        _device_profile("NOL_DN", "download", 0),
        _device_profile("BOOL_DN", "download", True),
        _device_profile("SAH_DN", "download", 100_000),
    ]
    rows = speed_profile_service.merge_profiles([], device)
    assert rows == [("SAH_DN", "download", 100_000)]


class _ProfileDb:
    def __init__(self):
        self.added = []

    async def scalar(self, stmt):
        return None

    def add(self, obj):
        self.added.append(obj)

    async def flush(self):
        return None

    def begin_nested(self):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


@pytest.mark.asyncio
@pytest.mark.parametrize("kbps", [None, 0, 63, 10_000_001, 2_147_483_647,
                                  10**20, True, "100000", 100.5])
async def test_get_or_create_kbps_tidak_sah_tidak_dibuat(kbps):
    db = _ProfileDb()
    out = await speed_profile_service.get_or_create_from_device(
        db, 1, "PAKET_DN", "download", kbps)
    assert out is None
    assert db.added == []


@pytest.mark.asyncio
async def test_get_or_create_kbps_sah_dibuat():
    db = _ProfileDb()
    out = await speed_profile_service.get_or_create_from_device(
        db, 1, "PAKET_DN", "download", 100_000)
    assert out is not None
    assert out.speed_kbps == 100_000
    assert len(db.added) == 1


# --- A154-1: id filter job kanonis diteruskan ke statement -------------------


@pytest.mark.asyncio
async def test_validate_job_filters_mengembalikan_id_kanonis():
    # Seam putaran 543: _job_filter_gates mengembalikan id
    # kanonis yang sama untuk statement halaman.
    olt_id, onu_id, shape_error, _gates = job_service._job_filter_gates(
        None, olt_id="5", onu_id="9")
    assert (olt_id, onu_id) == (5, 9)
    assert isinstance(olt_id, int) and isinstance(onu_id, int)
    assert shape_error is None


@pytest.mark.asyncio
async def test_list_jobs_string_digit_tiba_kanonis_di_statement():
    """list_jobs dengan id string digit: statement yang dieksekusi
    membawa parameter int, not string mentah ke kolom bigint."""
    captured = {}

    class _Db:
        async def execute(self, stmt):
            captured["params"] = stmt.compile().params
            return [(None, 0, True, True)]

    out = (await job_service.list_jobs_with_total(
        _Db(), None, olt_id="5", onu_id="9", limit=10, offset=0))[0]
    assert out == []
    values = list(captured["params"].values())
    assert 5 in values and 9 in values
    assert "5" not in values and "9" not in values


async def _async_value(value):
    return value


# --- A154-2: gerbang peran service untuk aksi manager -----------------------

_USER = SimpleNamespace(id=3, role="user", admin_id=2)
_ADMIN = SimpleNamespace(id=2, role="admin", admin_id=None)
_OLT = SimpleNamespace(id=5, created_at=None)


def _patch_olt_gates(monkeypatch):
    async def _for_action(db, olt_id, user):
        return _OLT

    async def _get(db, olt_id, user):
        return _OLT

    monkeypatch.setattr(olt_service, "get_olt_for_action", _for_action)
    monkeypatch.setattr(olt_service, "get_olt", _get)
    # Putaran 584: GET settings membaca bentuk ramping repo.
    monkeypatch.setattr(
        olt_service.olt_repo, "get_active_settings", _get)
    # Putaran 276: gerbang baca ramping untuk slot_reboot dkk.
    monkeypatch.setattr(olt_service, "get_olt_gate", _get)


@pytest.mark.asyncio
async def test_set_port_config_role_user_ditolak(monkeypatch):
    _patch_olt_gates(monkeypatch)
    body = SimpleNamespace(auto_nego="enable", speed=None, duplex=None)
    with pytest.raises(ForbiddenError):
        await olt_service.set_port_config(None, 5, "gei_1/5/1", body, _USER)


@pytest.mark.asyncio
async def test_sync_all_role_user_ditolak(monkeypatch):
    _patch_olt_gates(monkeypatch)
    with pytest.raises(ForbiddenError):
        await olt_service.sync_all(None, 5, _USER)


@pytest.mark.asyncio
async def test_enqueue_olt_job_gerbang_per_tipe(monkeypatch):
    _patch_olt_gates(monkeypatch)
    enqueued = []

    async def _enqueue(db, job_type, **kwargs):
        enqueued.append((job_type, kwargs.get("olt_id")))
        return SimpleNamespace(id=11)

    monkeypatch.setattr(job_service, "enqueue", _enqueue)

    class _Db:
        async def commit(self):
            pass

    with pytest.raises(ForbiddenError):
        await olt_service.enqueue_olt_job(
            _Db(), "5", "save_olt_config", _USER)
    # Tipe baca yang boleh role user tetap jalan, olt_id kanonis.
    job_id = await olt_service.enqueue_olt_job(
        _Db(), "5", "sync_unconfigured", _USER)
    assert job_id == 11
    assert enqueued == [("sync_unconfigured", 5)]


@pytest.mark.asyncio
async def test_pon_change_zone_role_user_ditolak(monkeypatch):
    async def _get_pon(db, olt_id, slot, port, user):
        return SimpleNamespace(id=9, olt_id=5, slot=1, port=2)

    monkeypatch.setattr(olt_service, "_get_pon", _get_pon)
    body = SimpleNamespace(zone_id=7)
    with pytest.raises(ForbiddenError):
        await olt_service.pon_change_zone(None, "5", "1", "2", body, _USER)


@pytest.mark.asyncio
async def test_reboot_massal_role_user_ditolak(monkeypatch):
    _patch_olt_gates(monkeypatch)
    monkeypatch.setattr(olt_service, "ensure_writes_allowed", lambda: None)
    with pytest.raises(ForbiddenError):
        await olt_service._reboot_onus(None, 5, _USER, 1, 2, confirm=True)


@pytest.mark.asyncio
async def test_push_vlan_role_user_ditolak(monkeypatch):
    async def _scoped(db, vlan_db_id, user, **_kw):
        return SimpleNamespace(id=4, olt_id=5, vlan_id=100, is_active=False)

    monkeypatch.setattr(vlan_service, "_get_scoped", _scoped)
    with pytest.raises(ForbiddenError):
        await vlan_service.push_vlan(None, 4, _USER)


@pytest.mark.asyncio
async def test_enqueue_push_sync_profile_role_user_ditolak(monkeypatch):
    async def _get(db, profile_id, user):
        return SimpleNamespace(id=8, olt_id=5, is_active=True)

    monkeypatch.setattr(speed_profile_service, "_get", _get)
    monkeypatch.setattr(
        speed_profile_service, "ensure_writes_allowed", lambda: None)
    with pytest.raises(ForbiddenError):
        await speed_profile_service.enqueue_push(None, 8, _USER)

    async def _exists_active(db, olt_id, scope):
        assert olt_id == 5 and isinstance(olt_id, int)
        return True

    monkeypatch.setattr(
        speed_profile_service.olt_repo, "exists_active", _exists_active)
    # Putaran 298: enqueue_sync memakai exists_active_share.
    monkeypatch.setattr(
        speed_profile_service.olt_repo, "exists_active_share",
        _exists_active)
    with pytest.raises(ForbiddenError):
        await speed_profile_service.enqueue_sync(None, "5", _USER)


@pytest.mark.asyncio
async def test_list_interfaces_dan_settings_role_user_ditolak(monkeypatch):
    _patch_olt_gates(monkeypatch)
    with pytest.raises(ForbiddenError):
        await olt_service.list_interfaces(None, 5, _USER)
    with pytest.raises(ForbiddenError):
        await olt_service.get_olt_settings(None, 5, _USER)


@pytest.mark.asyncio
async def test_series_role_user_ditolak_sesudah_cakupan(monkeypatch):
    async def _onu_ids(db, user, olt_id, onu_serial=None):
        return []

    async def _materialize(db, ids):
        return []

    monkeypatch.setattr(svc, "_onu_ids", _onu_ids)
    monkeypatch.setattr(svc, "_materialize_onu_ids", _materialize)
    with pytest.raises(ForbiddenError):
        await svc.series(None, _USER, "traffic", "1d")


# --- A154-3: id kanonis diteruskan (sisa kelas A151-3) ----------------------


@pytest.mark.asyncio
async def test_slot_reboot_slot_bool_ditolak_string_digit_kanonis(monkeypatch):
    _patch_olt_gates(monkeypatch)

    class _Db:
        async def scalar(self, stmt):
            params = stmt.compile().params
            assert 1 in params.values()
            assert "1" not in params.values()
            return 0

    with pytest.raises(ValidationAppError):
        await olt_service.slot_reboot_onus(_Db(), 5, True, _ADMIN)
    with pytest.raises(NotFoundError):
        await olt_service.slot_reboot_onus(_Db(), "5", "1", _ADMIN)


@pytest.mark.asyncio
async def test_delete_zone_id_kanonis_ke_probe(monkeypatch):
    async def _zone_for_write(db, zone_id, user, **_k):
        return SimpleNamespace(id=7)

    captured = {}

    async def _usage_hits(db, checks):
        captured["checks"] = checks
        return ["onu"]

    monkeypatch.setattr(master_data_service, "_zone_for_write", _zone_for_write)
    monkeypatch.setattr(master_data_service.repo, "usage_hits", _usage_hits)
    from app.core.exceptions import ConflictError

    with pytest.raises(ConflictError):
        await master_data_service.delete_zone(None, "7", _ADMIN)
    for _label, stmt in captured["checks"]:
        values = list(stmt.compile().params.values())
        assert 7 in values and "7" not in values


@pytest.mark.asyncio
async def test_update_preset_kandidat_dari_merged_kanonis(monkeypatch):
    preset = SimpleNamespace(
        id=6, owner_id=2, name="Preset", onu_type_id=1, vlan=None,
        download_profile=None, upload_profile=None, onu_mode="routing",
        wan_mode="dhcp", zone_id=None, splitter_id=None)
    captured = {}

    class _Db:
        async def get(self, model, pk):
            return preset

        async def scalar(self, stmt):
            # Bacaan terkunci preset (putaran 294 B294-2)
            # memilih entitas OnuPreset; cek nama memilih id.
            if stmt.column_descriptions[0].get("name") == "OnuPreset":
                return preset
            return None

    async def _refs(db, merged, user):
        captured["merged_zone"] = merged.zone_id

    def _changes(obj, candidate):
        captured["candidate"] = dict(candidate)
        return {}

    async def _count(db, cond, scope=None):
        return 0

    monkeypatch.setattr(master_data_service, "_validate_preset_refs", _refs)
    monkeypatch.setattr(master_data_service, "effective_changes", _changes)
    monkeypatch.setattr(master_data_service.repo, "count_onus", _count)
    monkeypatch.setattr(
        master_data_service, "_preset_out",
        lambda p, n: SimpleNamespace(id=p.id))
    from app.schemas.master_data import OnuPresetPatch

    body = OnuPresetPatch.model_construct(zone_id="7")
    out = await master_data_service.update_preset(_Db(), 6, body, _ADMIN)
    assert out.id == 6
    assert captured["candidate"]["zone_id"] == 7
    assert isinstance(captured["candidate"]["zone_id"], int)


@pytest.mark.asyncio
async def test_update_user_id_string_digit_kanonis(monkeypatch):
    target = SimpleNamespace(
        id=5, role="user", admin_id=2, full_name="Target",
        is_active=True, must_change_password=False)
    captured = {}

    async def _get(db, user_id, actor):
        return target, None, 0

    async def _lock_rows(db, user_ids, target_id):
        captured["lock_ids"] = set(user_ids)
        captured["target_id"] = target_id

    async def _count(db, user_id):
        captured["count_id"] = user_id
        return 0

    monkeypatch.setattr(user_service, "_get", _get)
    monkeypatch.setattr(user_service, "_lock_user_rows", _lock_rows)
    monkeypatch.setattr(user_service.user_repo, "count_owned_olts", _count)
    monkeypatch.setattr(
        user_service, "_out", lambda row: SimpleNamespace(id=row[0].id))

    class _Db:
        async def commit(self):
            pass

        async def rollback(self):
            pass

        async def refresh(self, obj):
            pass

    from app.schemas.user import UserUpdate

    out = await user_service.update_user(
        _Db(), "5", UserUpdate.model_construct(), _ADMIN)
    assert out.id == 5
    assert captured["lock_ids"] == {5}
    assert captured["count_id"] == 5


# --- A154-4: gerbang authorize untuk onu_type/identitas/PPPoE ---------------


def _authorize_body(**overrides):
    from app.schemas.onu import AuthorizeBody

    fields = {
        "olt_id": 5, "serial_number": "HWTC12345678",
        "customer_id": "CUST1", "customer_name": "Customer",
        "address": None, "name": None, "description": None,
        "phone": None, "contact": None, "external_id": None,
        "onu_type": None, "onu_type_id": None, "vlan_id": None,
        "download_speed_profile_id": None,
        "upload_speed_profile_id": None, "line_profile_id": None,
        "srv_profile_id": None, "zone_id": None, "splitter_id": None,
        "splitter_port": None, "preset_id": None, "onu_mode": None,
        "wan_mode": None, "pppoe_username": None,
        "pppoe_password": None, "latitude": None, "longitude": None,
        "onu_index": None,
    }
    fields.update(overrides)
    return AuthorizeBody.model_construct(**fields)


@pytest.mark.parametrize("overrides", [
    {"onu_type": 123},
    {"onu_type": "BAD TYPE\nINJECT"},
    {"onu_type": "FIBERHOME-"},
    {"customer_id": "ABC\nDEF"},
    {"serial_number": "HWTC1234\n678"},
    {"pppoe_username": 123},
    {"pppoe_password": 123},
])
def test_canonicalize_authorize_menolak_bentuk_rusak(overrides):
    with pytest.raises(ValidationAppError):
        onu_service._canonicalize_authorize_body(_authorize_body(**overrides))


def test_canonicalize_authorize_bentuk_sah_lolos():
    body = _authorize_body(onu_type="HG8145V5", pppoe_username="user@isp")
    onu_service._canonicalize_authorize_body(body)
    assert body.onu_type == "HG8145V5"


# --- A154-5: baris TR-069 dari pohon ACS rusak tidak menjatuhkan daftar -----


def test_device_list_row_skalar_rusak_dikoersi():
    device = {
        "_id": 123,
        "_lastInform": 1720000000,
        "InternetGatewayDevice": {"DeviceInfo": {
            "Manufacturer": {"_value": 42},
            "ModelName": {"_value": {"nested": True}},
            "ProductClass": {"_value": True},
            "SerialNumber": {"_value": "HWTC12345678"},
            "SoftwareVersion": {"_value": "V1.0"},
        }},
    }
    row = genieacs_service.device_list_row(device)
    assert row["device_id"] == "123"
    assert row["manufacturer"] == "42"
    assert row["model"] is None
    assert row["product_class"] is None
    assert row["serial_number"] == "HWTC12345678"
    assert row["last_inform"] == "1720000000"
    from app.schemas.tr069 import Tr069DeviceRow

    parsed = Tr069DeviceRow(
        **{k: row[k] for k in (
            "device_id", "serial_number", "manufacturer", "model",
            "software_version", "last_inform", "optical_power")},
        onu_id=None, onu_name=None, config_method=None)
    assert parsed.device_id == "123"


@pytest.mark.asyncio
class _CommitDb:
    async def commit(self):
        return None


async def test_list_faults_skalar_rusak_dikoersi(monkeypatch):
    superadmin = SimpleNamespace(id=1, role="superadmin", admin_id=None)

    class _Client:
        async def faults(self, limit, device_ids=None):
            return [{
                "_id": 9, "device": 77, "code": 9007,
                "message": "failed", "detail": {"x": 1},
                "timestamp": 1720000000, "retries": True,
            }, {
                "_id": "f2", "device": "dev-2", "code": "9002",
                "message": None, "detail": None,
                "timestamp": "2026-12-08T00:00:00Z", "retries": 2.0,
            }]

    async def _client(db):
        return _Client()

    monkeypatch.setattr(tr069_service, "_client", _client)
    rows = (await tr069_service.list_faults_page(_CommitDb(), superadmin, 50))[0]
    by_id = {r["id"]: r for r in rows}
    assert by_id["9"]["code"] == "9007"
    assert by_id["9"]["device_id"] == "77"
    assert by_id["9"]["retries"] is None
    assert by_id["f2"]["retries"] == 2
    from app.schemas.tr069 import Tr069FaultRow

    for row in rows:
        Tr069FaultRow(**row)


# --- B154-2: log auto-delete inventaris satu flush --------------------------


class _InvResult154:
    rowcount = 1

    def scalars(self):
        return iter(())

    def __iter__(self):
        return iter(())


class _InvDb154:
    """Fake sesi adopsi inventaris (PON 6/1 ada), disalin minimal
    dari pola tes inventaris: impor antar modul tes dilarang."""

    def __init__(self, existing_rows):
        self.existing_rows = existing_rows
        self.added = []

    async def execute(self, stmt):
        text = str(stmt)
        if "pon_ports" in text and text.strip().lower().startswith("select"):
            return iter(((6, 1, 9),))
        if text.strip().lower().startswith("update onus") \
                and "deleted_at" in text:
            # UPDATE auto-hapus massal RETURNING id (putaran 240):
            # kembalikan id kandidat dari parameter IN.
            ids = []
            for value in stmt.compile().params.values():
                if isinstance(value, (list, tuple)):
                    ids.extend(v for v in value if isinstance(v, int))
            result = _InvResult154()
            result.scalars = lambda: iter(ids)
            return result
        if "FROM jobs" in text:
            return _InvResult154()
        if "FROM onus" in text and text.strip().lower().startswith("select"):
            result = _InvResult154()
            rows = self.existing_rows
            result.scalars = lambda: iter(rows)
            return result
        if "INSERT INTO onus" in text:
            result = _InvResult154()
            result.rowcount = 0
            return result
        return _InvResult154()

    def add(self, obj):
        self.added.append(obj)

    async def scalar(self, stmt):
        return None

    async def flush(self):
        for obj in self.added:
            if getattr(obj, "id", None) is None:
                obj.id = 500

    def begin_nested(self):
        from contextlib import asynccontextmanager

        @asynccontextmanager
        async def _savepoint():
            yield

        return _savepoint()


def _existing_onu154(id_, serial):
    from datetime import UTC, datetime

    return SimpleNamespace(
        id=id_, serial_number=serial, pon_port_id=9, onu_index=id_,
        status="online", last_sync_at=datetime.now(UTC),
        last_seen_at=None, onu_type=None, admin_state="enabled",
        name=None, description=None, wan_vlan=None,
        pppoe_username=None, pppoe_password_enc=None, wan_mode=None,
        onu_mode=None, customer_name=f"Pelanggan {id_}",
        device_name=None, device_description=None,
        wan_ip_address=None, vlan_id=42, mgmt_ip_mode=None,
        ip_address=None, deleted_at=None, config_state="success")


@pytest.mark.asyncio
async def test_auto_delete_log_tanpa_flush_per_baris(monkeypatch):
    from datetime import UTC, datetime

    from app.drivers.types import OltInventory, OnuSnapshot
    from app.services import sync_service

    log_calls = []

    async def _log(db, **kwargs):
        log_calls.append(kwargs)

    monkeypatch.setattr(sync_service, "log_activity", _log)
    rows = [_existing_onu154(4, "TEST00000004")] + [
        _existing_onu154(100 + i, f"TESTSN{100 + i:08d}") for i in range(3)]
    db = _InvDb154(rows)
    flushes = {"n": 0}
    orig_flush = db.flush

    async def _flush():
        flushes["n"] += 1
        return await orig_flush()

    db.flush = _flush
    inv = OltInventory(
        onus=[OnuSnapshot(slot=6, port=1, onu_id=1,
                          serial_number="TEST00000004",
                          status="online")],
        vlan_ids=[], state_total=1, state_unresolved=0)
    driver = SimpleNamespace(
        fetch_inventory=lambda: _async_value(inv))
    out = await sync_service._adopt_inventory(
        db, SimpleNamespace(id=31, status=None, last_sync_at=None,
                            last_error=None),
        driver, datetime.now(UTC))
    assert out["onus_auto_deleted"] == 3
    delete_logs = [c for c in log_calls if c.get("action") == "onu.delete"]
    assert len(delete_logs) == 3
    # Semua log auto-delete tanpa flush per baris, lalu satu
    # flush sesudah loop (flush lain jalur adopsi tidak dihitung
    # di sini: yang dinilai argumen flush tiap log).
    assert all(c.get("flush") is False for c in delete_logs)
    assert flushes["n"] >= 1


# --- B154-3: kompensasi kegagalan commit akhir VPN --------------------------

_SUPER = SimpleNamespace(id=1, role="superadmin", admin_id=None)


class _VpnDb:
    def __init__(self, *, commit_fails=False, row_after=None):
        self.commit_fails = commit_fails
        self.row_after = row_after
        self.scalar_calls = 0

    async def scalar(self, stmt):
        self.scalar_calls += 1
        # Panggilan pertama cek exists create; berikutnya cek
        # keberadaan sesudah rollback.
        return None if self.scalar_calls == 1 else self.row_after

    def add(self, obj):
        obj.id = 42

    async def flush(self):
        pass

    async def commit(self):
        if self.commit_fails:
            raise RuntimeError("koneksi putus saat commit")

    async def rollback(self):
        pass

    async def get(self, model, pk):
        return self.row_after

    async def delete(self, obj):
        pass


def _patch_vpn(monkeypatch, tmp_path):
    from app.services import vpn_service

    monkeypatch.setattr(vpn_service, "CERT_DIR", tmp_path)
    calls = []

    async def _run(args, stdin=None):
        calls.append(args)

    async def _ensure(username):
        (tmp_path / f"{username}.crt").write_text("crt")
        (tmp_path / f"{username}.key").write_text("key")
        return True

    async def _chap(db):
        calls.append(["chap-sync"])

    async def _overlaps(db, routes, exclude_tunnel_id=None):
        pass

    async def _log(db, **kwargs):
        pass

    monkeypatch.setattr(vpn_service, "_run", _run)
    monkeypatch.setattr(vpn_service, "_ensure_cert", _ensure)
    monkeypatch.setattr(vpn_service, "_sync_chap_secrets", _chap)
    monkeypatch.setattr(vpn_service, "_check_route_overlaps", _overlaps)
    monkeypatch.setattr(vpn_service, "log_activity", _log)
    return vpn_service, calls


@pytest.mark.asyncio
async def test_vpn_create_commit_gagal_dikompensasi(monkeypatch, tmp_path):
    vpn_service, calls = _patch_vpn(monkeypatch, tmp_path)
    db = _VpnDb(commit_fails=True, row_after=None)
    with pytest.raises(RuntimeError):
        await vpn_service.create_tunnel(
            db, {"username": "mikrotik-9", "password": "rahasia1",
                 "routes": []}, _SUPER)
    assert any("ccd-delete" in c for c in calls)
    assert not (tmp_path / "mikrotik-9.crt").exists()
    assert not (tmp_path / "mikrotik-9.key").exists()


@pytest.mark.asyncio
async def test_vpn_create_commit_mendarat_tidak_dikompensasi(
        monkeypatch, tmp_path):
    vpn_service, calls = _patch_vpn(monkeypatch, tmp_path)
    db = _VpnDb(commit_fails=True, row_after=42)
    with pytest.raises(RuntimeError):
        await vpn_service.create_tunnel(
            db, {"username": "mikrotik-9", "password": "rahasia1",
                 "routes": []}, _SUPER)
    assert not any("ccd-delete" in c for c in calls)
    assert (tmp_path / "mikrotik-9.crt").exists()


@pytest.mark.asyncio
async def test_vpn_delete_commit_mendarat_sertifikat_tetap_dihapus(
        monkeypatch, tmp_path):
    vpn_service, calls = _patch_vpn(monkeypatch, tmp_path)
    (tmp_path / "mikrotik-9.crt").write_text("crt")
    (tmp_path / "mikrotik-9.key").write_text("key")
    tunnel = SimpleNamespace(
        id=42, username="mikrotik-9", status="disconnected",
        tunnel_ip=None, routes=[])
    db = _VpnDb(commit_fails=True, row_after=None)
    gets = {"n": 0}

    async def _get(model, pk):
        gets["n"] += 1
        return tunnel if gets["n"] == 1 else None

    db.get = _get
    await vpn_service.delete_tunnel(db, 42, _SUPER)
    assert not (tmp_path / "mikrotik-9.crt").exists()
    assert not (tmp_path / "mikrotik-9.key").exists()


@pytest.mark.asyncio
async def test_vpn_delete_commit_gagal_baris_hidup_dikompensasi(
        monkeypatch, tmp_path):
    vpn_service, calls = _patch_vpn(monkeypatch, tmp_path)
    tunnel = SimpleNamespace(
        id=42, username="mikrotik-9", status="disconnected",
        tunnel_ip=None, routes=[])
    db = _VpnDb(commit_fails=True, row_after=tunnel)
    with pytest.raises(RuntimeError):
        await vpn_service.delete_tunnel(db, 42, _SUPER)
    assert any("ccd-write" in c for c in calls)


# --- B154-4: derive WAN mengunci baris ONU sebelum cek identitas ------------


@pytest.mark.asyncio
async def test_derive_background_mengunci_baris_onu(monkeypatch):
    import asyncio as _asyncio

    seen = {}

    class _Db:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def scalar(self, stmt):
            seen["sql"] = str(stmt)
            return SimpleNamespace(
                id=7, deleted_at=None, config_method="tr069",
                serial_number="HWTC12345678",
                genieacs_device_id="dev-1", wan_mode=None,
                pppoe_username=None, pppoe_password_enc=None)

        async def commit(self):
            seen["committed"] = True

    monkeypatch.setattr(
        tr069_service, "_derive_session_factory", lambda: lambda: _Db())
    monkeypatch.setattr(
        tr069_service, "apply_derived_wan", lambda onu, d: True)

    async def _derived():
        return {"wan_mode": "dhcp"}

    await tr069_service._derive_finish_background(
        7, "dev-1", "HWTC12345678", _asyncio.ensure_future(_derived()))
    assert "FOR UPDATE" in seen["sql"]
    assert seen.get("committed") is True
