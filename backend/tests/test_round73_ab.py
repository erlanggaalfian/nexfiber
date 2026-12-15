"""Putaran 73 (rotasi backend A API + B lapisan data).

- A1 Invariant zone mengikuti splitter: authorize ber-splitter tanpa
  zone menyimpan zone of splitter itu, dan PATCH yang memasang splitter
  on ONU tanpa zone mengisi zone splitter. Baris lama yang sudah
  melanggar is not berubah diam-diam on PATCH tak terkait. Zone
  eksplisit yang is not cocok dengan of splitter tetap 422.
- A2 Gerbang paginasi service (core.pagination): page/size/limit/
  offset di luar batas Query router is rejected 422 di pintu masuk
  service sebelum query dieksekusi (page=0 sebelumnya menjadi offset
  negatif galat SQL, limit negatif/raksasa lolos ke LIMIT).
  search_onus size eksplisit mencerminkan router (1..200); size None
  tetap plafon internal CSV_MAX. list_pending offset mencerminkan
  router (0..1_000_000). onu_logs kini punya offset di router (putaran 300).
- A3 Gerbang kind/range grafik: series/preview_delete/delete_range
  menolak jenis or rentang asing dengan 422 sebelum DB disentuh
  dan sebelum penanda kotor delete_range ditulis (sebelumnya
  KeyError 500 or jatuh diam-diam ke rentang 1d).

Tes DB nyata skip bila Postgres mati (pola putaran sebelumnya).
"""

import uuid
from datetime import UTC, date, datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, select, text

from app.core.db import SessionLocal, engine
from app.core.exceptions import ValidationAppError
from app.core.pagination import (
    require_limit,
    require_offset,
    require_page,
    require_page_size,
    require_size,
)
from app.models.activity_log import ActivityLog
from app.models.job import Job
from app.models.olt import Olt, PonPort
from app.models.onu import Onu
from app.models.splitter import Splitter
from app.models.unconfigured_onu import UnconfiguredOnu
from app.models.user import User
from app.models.zone import Zone
from app.schemas.graph_data import GraphDeleteByOlt
from app.schemas.onu import AuthorizeBody, OnuInfoBody
from app.services import (
    activity_log_service,
    graph_data_service,
    job_service,
    onu_service,
)


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


def _superadmin() -> User:
    return User(id=1, username="r73", full_name="R73",
                password_hash="x", role="superadmin")


class _ExplodingDb:
    """DB palsu yang meledak bila disentuh: gerbang must be menolak
    sebelum query apa pun dieksekusi."""

    def __init__(self):
        self.touched = []

    async def execute(self, *args, **kwargs):
        self.touched.append("execute")
        raise AssertionError("execute is not boleh terpanggil")

    async def scalar(self, *args, **kwargs):
        self.touched.append("scalar")
        raise AssertionError("scalar is not boleh terpanggil")

    async def scalars(self, *args, **kwargs):
        self.touched.append("scalars")
        raise AssertionError("scalars is not boleh terpanggil")

    async def get(self, *args, **kwargs):
        self.touched.append("get")
        raise AssertionError("get is not boleh terpanggil")

    async def commit(self):
        self.touched.append("commit")
        raise AssertionError("commit is not boleh terpanggil")

    async def rollback(self):
        self.touched.append("rollback")


# --- A2: helper paginasi ----------------------------------------------------

def test_helper_paginasi_menolak_bool_float_dan_di_luar_rentang():
    with pytest.raises(ValidationAppError):
        require_page(True)  # True == 1 tidak boleh menyamar sebagai halaman 1
    with pytest.raises(ValidationAppError):
        require_size(1.5, size_max=200)
    with pytest.raises(ValidationAppError):
        require_page(0)
    with pytest.raises(ValidationAppError):
        require_page(10_001)
    with pytest.raises(ValidationAppError):
        require_offset(-1)
    with pytest.raises(ValidationAppError):
        require_limit(0, limit_max=200)
    # Batas sah lolos apa adanya.
    assert require_page_size(10_000, 200, size_max=200) == (10_000, 200)
    assert require_page_size(1, 1, size_max=200) == (1, 1)
    assert require_limit("10", limit_max=200) == 10


# --- A2: search_onus --------------------------------------------------------

@pytest.mark.parametrize("page,size", [
    (0, 10), (-1, 10), (10_001, 10), (1, 0), (1, -1), (1, 201),
])
async def test_search_onus_paginasi_di_luar_batas_422_sebelum_query(page, size):
    db = _ExplodingDb()
    with pytest.raises(ValidationAppError):
        await onu_service.search_onus(
            db, _superadmin(), q=None, sort="serial", page=page, size=size)
    assert db.touched == []


async def test_search_onus_paginasi_batas_sah_lolos(monkeypatch):
    captured = {}

    async def fake_search(db, scope, **kw):
        captured.update(kw)
        return [], 0

    monkeypatch.setattr(onu_service.onu_repo, "search", fake_search)
    rows, total = await onu_service.search_onus(
        None, _superadmin(), q=None, sort="serial", page=10_000, size=200)
    assert (rows, total) == ([], 0)
    assert captured["page"] == 10_000 and captured["size"] == 200
    # size None tetap plafon internal CSV_MAX, bukan ditolak gerbang.
    await onu_service.search_onus(
        None, _superadmin(), q=None, sort="serial", page=1, size=None)
    assert captured["size"] == onu_service.CSV_MAX


# --- A2: search_logs --------------------------------------------------------

@pytest.mark.parametrize("page,size", [
    (0, 10), (10_001, 10), (1, 0), (1, -1), (1, 201),
])
async def test_search_logs_paginasi_di_luar_batas_422_sebelum_query(page, size):
    db = _ExplodingDb()
    with pytest.raises(ValidationAppError):
        await activity_log_service.search_logs(
            db, _superadmin(), q=None, olt_id=None, user_id=None,
            category=None, since=None, until=None, page=page, size=size)
    assert db.touched == []


async def test_search_logs_paginasi_batas_sah_lolos(monkeypatch):
    captured = {}

    async def fake_search(db, scope, **kw):
        captured.update(kw)
        return [], 0

    monkeypatch.setattr(
        activity_log_service.activity_log_repo, "search", fake_search)
    page = await activity_log_service.search_logs(
        None, _superadmin(), q=None, olt_id=None, user_id=None,
        category=None, since=None, until=None, page=10_000, size=200)
    assert page.page == 10_000 and page.size == 200
    assert captured["page"] == 10_000 and captured["size"] == 200


# --- A2: list_jobs / list_jobs_with_total -----------------------------------

@pytest.mark.parametrize("limit,offset", [
    (0, 0), (-1, 0), (201, 0), (50, -1), (50, 1_000_001),
])
async def test_list_jobs_paginasi_di_luar_batas_422_sebelum_query(limit, offset):
    db = _ExplodingDb()
    with pytest.raises(ValidationAppError):
        (await job_service.list_jobs_with_total(db, None, limit=limit, offset=offset))[0]
    assert db.touched == []
    with pytest.raises(ValidationAppError):
        await job_service.list_jobs_with_total(
            db, None, limit=limit, offset=offset)
    assert db.touched == []


class _JobsResult:
    """Hasil execute halaman kosong: teriterasi kosong untuk
    list_jobs_with_total dan scalars().all() kosong for list_jobs."""

    def scalars(self):
        return SimpleNamespace(all=lambda: [])

    def __iter__(self):
        return iter([])


class _JobsDb:
    """DB palsu daftar job: execute menjawab halaman kosong,
    scalar menjawab hitungan ekor paginasi."""

    def __init__(self):
        self.statements = []

    async def execute(self, stmt):
        self.statements.append(stmt)
        return _JobsResult()

    async def scalar(self, stmt):
        self.statements.append(stmt)
        return 0


async def test_list_jobs_paginasi_batas_sah_lolos():
    db = _JobsDb()
    assert (await job_service.list_jobs_with_total(db, None, limit=200, offset=1_000_000))[0] == []
    assert (await job_service.list_jobs_with_total(db, None, limit=1, offset=0))[0] == []
    jobs, total = await job_service.list_jobs_with_total(
        db, None, limit=200, offset=0)
    assert (jobs, total) == ([], 0)
    # Offset di batas atas: halaman kosong ekor jatuh ke hitungan.
    jobs, total = await job_service.list_jobs_with_total(
        db, None, limit=1, offset=1_000_000)
    assert (jobs, total) == ([], 0)


# --- A2: list_pending_with_total / onu_logs ---------------------------------

@pytest.mark.parametrize("limit,offset", [
    (0, 0), (-1, 0), (1001, 0), (100, -1), (100, 1_000_001),
])
async def test_list_pending_paginasi_di_luar_batas_422_sebelum_query(limit, offset):
    db = _ExplodingDb()
    with pytest.raises(ValidationAppError):
        await onu_service.list_pending_with_total(
            db, None, _superadmin(), limit=limit, offset=offset)
    assert db.touched == []


async def test_list_pending_paginasi_batas_sah_lolos(monkeypatch):
    captured = {}

    async def fake_list(db, olt_id, scope, **kw):
        captured.update(kw)
        return [], 0

    monkeypatch.setattr(
        onu_service.onu_repo, "list_pending_with_total", fake_list)
    rows, total = await onu_service.list_pending_with_total(
        None, None, _superadmin(), limit=1000, offset=1_000_000)
    assert (rows, total) == ([], 0)
    assert captured == {"limit": 1000, "offset": 1_000_000}


@pytest.mark.parametrize("limit", [0, -1, 501])
async def test_onu_logs_limit_di_luar_batas_422_sebelum_query(limit):
    db = _ExplodingDb()
    with pytest.raises(ValidationAppError):
        await onu_service.onu_logs(db, "ZTEGC1234567", limit, _superadmin())
    assert db.touched == []


async def test_onu_logs_limit_batas_sah_lolos(monkeypatch):
    async def fake_id(db, serial, scope):
        return 5

    async def fake_logs(db, onu_id, limit, offset=0):
        return [], 0

    monkeypatch.setattr(onu_service.onu_repo, "get_onu_id_by_serial", fake_id)
    monkeypatch.setattr(onu_service.onu_repo, "logs_with_total", fake_logs)
    assert await onu_service.onu_logs(
        None, "ZTEGC1234567", 500, _superadmin()) == []
    assert await onu_service.onu_logs(
        None, "ZTEGC1234567", 1, _superadmin()) == []


# --- A3: gerbang kind/range grafik ------------------------------------------

@pytest.mark.parametrize("kind,range_key", [
    ("bogus", "1d"), ("traffic", "bogus"), ("signal", "7d"), ("", "1d"),
])
async def test_series_kind_range_asing_422_sebelum_query(kind, range_key):
    db = _ExplodingDb()
    with pytest.raises(ValidationAppError):
        await graph_data_service.series(db, _superadmin(), kind, range_key)
    assert db.touched == []


async def test_series_nilai_sah_lolos(monkeypatch):
    async def fake_ids(db, user, olt_id, onu_serial=None):
        return None

    async def fake_materialize(db, ids):
        return None

    async def fake_rows(db, kind, start, end, onu_ids, bucket_min):
        return []

    async def fake_fleet(db, onu_ids, rows, bucket):
        return {}, {}

    monkeypatch.setattr(graph_data_service, "_onu_ids", fake_ids)
    monkeypatch.setattr(
        graph_data_service, "_materialize_onu_ids", fake_materialize)
    monkeypatch.setattr(graph_data_service, "_series_rows", fake_rows)
    monkeypatch.setattr(graph_data_service, "_fleet_by_bucket", fake_fleet)
    monkeypatch.setattr(graph_data_service, "_points", lambda *a: [])
    out = await graph_data_service.series(
        None, _superadmin(), "signal", "1m")
    assert out.kind == "signal" and out.range == "1m" and out.points == []


def _delete_body(kinds, confirm=True):
    return SimpleNamespace(
        kinds=kinds, date_from=date(2026, 11, 1), date_to=date(2026, 11, 30),
        olt_id=None, onu_serial=None, confirm=confirm)


@pytest.mark.parametrize("kinds", [["bogus"], ["traffic", "bogus"], [], None])
async def test_preview_delete_kind_asing_422_sebelum_query(kinds, monkeypatch):
    called = []

    async def fake_by_olt(*args, **kwargs):
        called.append(True)
        return []

    monkeypatch.setattr(graph_data_service, "_by_olt", fake_by_olt)
    db = _ExplodingDb()
    with pytest.raises(ValidationAppError):
        await graph_data_service.preview_delete(
            db, _delete_body(kinds), _superadmin())
    assert called == [] and db.touched == []


async def test_preview_delete_kind_sah_lolos(monkeypatch):
    async def fake_ids(db, user, olt_id, serial, include_deleted=False):
        return None

    async def fake_by_olt(db, kinds, start, end, onu_ids):
        return [GraphDeleteByOlt(
            olt_id=1, olt_name="WNG", deleted={"traffic": 3}, total=3)]

    monkeypatch.setattr(graph_data_service, "_onu_ids", fake_ids)
    monkeypatch.setattr(graph_data_service, "_by_olt", fake_by_olt)
    result = await graph_data_service.preview_delete(
        SimpleNamespace(), _delete_body(["traffic"]), _superadmin())
    assert result.deleted == {"traffic": 3} and result.total == 3


@pytest.mark.parametrize("kinds", [["bogus"], ["signal", "bogus"], []])
async def test_delete_range_kind_asing_422_sebelum_penanda_kotor(kinds, monkeypatch):
    marker = []

    async def fake_marker(*args, **kwargs):
        marker.append(True)
        return "kunci"

    monkeypatch.setattr(graph_data_service, "_write_dirty_marker", fake_marker)
    db = _ExplodingDb()
    with pytest.raises(ValidationAppError):
        await graph_data_service.delete_range(
            db, _delete_body(kinds), _superadmin())
    assert marker == [] and db.touched == []


async def test_delete_range_kind_sah_tetap_butuh_konfirmasi():
    # Kind sah melewati gerbang kind lalu jatuh ke gerbang confirm
    # yang lama, tetap sebelum DB disentuh.
    with pytest.raises(ValidationAppError, match="confirmation"):
        await graph_data_service.delete_range(
            None, _delete_body(["traffic"], confirm=False), _superadmin())


# --- A1: invariant zone mengikuti splitter (DB nyata) ------------------------

async def _seed(tag: str):
    async with SessionLocal() as db:
        admin = User(username=f"r73_{tag}", full_name=tag,
                     password_hash="x", role="admin")
        db.add(admin)
        await db.flush()
        olt = Olt(name=f"r73_{tag}", host="192.0.2.73", vendor="zte",
                  model="C320", cli_username="x", cli_password_enc=b"x",
                  snmp_community_enc=b"x", owner_id=admin.id,
                  pon_port_count=16,
                  cli_port=31000 + int(tag, 16) % 15000)
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        db.add(pon)
        await db.flush()
        zone = Zone(owner_id=admin.id, name=f"R73-{tag}")
        zone2 = Zone(owner_id=admin.id, name=f"R73B-{tag}")
        db.add_all([zone, zone2])
        await db.flush()
        splitter = Splitter(name=f"ODP-R73-{tag}", type="odp",
                            zone_id=zone.id, olt_id=olt.id,
                            pon_port_id=pon.id, capacity=8, ratio="1:8")
        splitter2 = Splitter(name=f"ODP-R73B-{tag}", type="odp",
                             zone_id=zone.id, olt_id=olt.id,
                             pon_port_id=pon.id, capacity=8, ratio="1:8")
        db.add_all([splitter, splitter2])
        await db.flush()
        now = datetime.now(UTC)
        serial_a = f"R73{tag.upper()}A1"
        serial_b = f"R73{tag.upper()}B2"
        db.add_all([
            UnconfiguredOnu(olt_id=olt.id, pon_port_id=pon.id,
                            serial_number=serial_a,
                            first_seen_at=now, last_seen_at=now),
            UnconfiguredOnu(olt_id=olt.id, pon_port_id=pon.id,
                            serial_number=serial_b,
                            first_seen_at=now, last_seen_at=now),
        ])
        await db.commit()
    return SimpleNamespace(admin=admin, olt=olt, pon=pon, zone=zone,
                           zone2=zone2, splitter=splitter,
                           splitter2=splitter2, serial_a=serial_a,
                           serial_b=serial_b)


async def _cleanup(ids) -> None:
    async with SessionLocal() as db:
        await db.execute(delete(ActivityLog).where(
            (ActivityLog.user_id == ids.admin.id)
            | (ActivityLog.olt_id == ids.olt.id)))
        await db.execute(delete(Job).where(Job.olt_id == ids.olt.id))
        await db.execute(delete(Onu).where(Onu.olt_id == ids.olt.id))
        await db.execute(delete(UnconfiguredOnu).where(
            UnconfiguredOnu.olt_id == ids.olt.id))
        await db.execute(delete(Splitter).where(
            Splitter.olt_id == ids.olt.id))
        await db.execute(delete(Zone).where(Zone.owner_id == ids.admin.id))
        await db.execute(delete(PonPort).where(PonPort.olt_id == ids.olt.id))
        await db.execute(delete(Olt).where(Olt.id == ids.olt.id))
        await db.execute(delete(User).where(User.id == ids.admin.id))
        await db.commit()


async def test_authorize_splitter_tanpa_zone_mengisi_zone_dan_filter_zone_memuat():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    ids = await _seed(tag)
    try:
        async with SessionLocal() as db:
            admin = await db.get(User, ids.admin.id)
            job_id = await onu_service.create_and_enqueue_authorize(
                db, AuthorizeBody(
                    olt_id=ids.olt.id, serial_number=ids.serial_a,
                    customer_id=f"CUST-{tag}-a", customer_name="Pelanggan A",
                    splitter_id=ids.splitter.id, splitter_port=1),
                admin)
            assert job_id > 0
            onu = (await db.execute(select(Onu).where(
                Onu.serial_number == ids.serial_a))).scalar_one()
            assert onu.splitter_id == ids.splitter.id
            assert onu.zone_id == ids.zone.id
            # Filter zone memuat ONU hasil authorize itu.
            rows, total = await onu_service.search_onus(
                db, admin, q=None, sort="serial", page=1, size=50,
                zone_ids=[str(ids.zone.id)])
            assert ids.serial_a in {r.serial_number for r in rows}
            assert total >= 1
            rows, _ = await onu_service.search_onus(
                db, admin, q=None, sort="serial", page=1, size=50,
                zone_id=ids.zone.id)
            assert ids.serial_a in {r.serial_number for r in rows}
            # Zone lain tidak memuatnya.
            rows, _ = await onu_service.search_onus(
                db, admin, q=None, sort="serial", page=1, size=50,
                zone_ids=[str(ids.zone2.id)])
            assert ids.serial_a not in {r.serial_number for r in rows}
    finally:
        await _cleanup(ids)


async def test_authorize_splitter_zone_tidak_cocok_tetap_422():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    ids = await _seed(tag)
    try:
        async with SessionLocal() as db:
            admin = await db.get(User, ids.admin.id)
            with pytest.raises(ValidationAppError):
                await onu_service.create_and_enqueue_authorize(
                    db, AuthorizeBody(
                        olt_id=ids.olt.id, serial_number=ids.serial_b,
                        customer_id=f"CUST-{tag}-b",
                        customer_name="Pelanggan B",
                        zone_id=ids.zone2.id, splitter_id=ids.splitter.id,
                        splitter_port=2),
                    admin)
            await db.rollback()
            found = (await db.execute(select(Onu.id).where(
                Onu.serial_number == ids.serial_b))).scalar_one_or_none()
            assert found is None
    finally:
        await _cleanup(ids)


async def _direct_onu(db, ids, idx: int, **kw) -> Onu:
    onu = Onu(olt_id=ids.olt.id, pon_port_id=ids.pon.id, onu_index=idx,
              serial_number=f"R73{uuid.uuid4().hex[:6].upper()}D{idx}",
              status="online", customer_id=f"CUST-D{idx}-{uuid.uuid4().hex[:6]}",
              **kw)
    db.add(onu)
    await db.commit()
    return onu


async def test_patch_splitter_saja_mengisi_zone():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    ids = await _seed(tag)
    try:
        async with SessionLocal() as db:
            admin = await db.get(User, ids.admin.id)
            onu = await _direct_onu(db, ids, 5)
            detail = await onu_service.update_info_by_id(
                db, onu.id,
                OnuInfoBody(splitter_id=ids.splitter2.id, splitter_port=3),
                admin)
            assert detail.splitter_id == ids.splitter2.id
            assert detail.zone_id == ids.zone.id
            # Log jujur memuat zone yang terisi otomatis.
            log = (await db.execute(select(ActivityLog).where(
                ActivityLog.onu_id == onu.id,
                ActivityLog.action == "onu.update_info").order_by(
                ActivityLog.id.desc()))).scalars().first()
            assert log is not None
            assert (log.after or {}).get("zone_id") == ids.zone.id
    finally:
        await _cleanup(ids)


async def test_patch_splitter_zone_tidak_cocok_tetap_422():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    ids = await _seed(tag)
    try:
        async with SessionLocal() as db:
            admin = await db.get(User, ids.admin.id)
            onu = await _direct_onu(db, ids, 6)
            onu_id = onu.id  # ditangkap sebelum rollback mengedaluarsakan objek
            with pytest.raises(ValidationAppError):
                await onu_service.update_info_by_id(
                    db, onu_id,
                    OnuInfoBody(splitter_id=ids.splitter.id,
                                zone_id=ids.zone2.id),
                    admin)
            await db.rollback()
            row = await db.get(Onu, onu_id)
            assert row.zone_id is None and row.splitter_id is None
    finally:
        await _cleanup(ids)


async def test_patch_tak_terkait_tidak_mengubah_baris_lama_melanggar():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    ids = await _seed(tag)
    try:
        async with SessionLocal() as db:
            admin = await db.get(User, ids.admin.id)
            # Baris lama melanggar: splitter terpasang, zone kosong.
            onu = await _direct_onu(
                db, ids, 7, splitter_id=ids.splitter.id, splitter_port=7)
            detail = await onu_service.update_info_by_id(
                db, onu.id, OnuInfoBody(name="Nama Baru"), admin)
            assert detail.name == "Nama Baru"
            assert detail.zone_id is None  # tidak berubah diam-diam
            # Memasang ulang splitter yang sama secara eksplisit
            # mengisi zone splitter itu.
            detail = await onu_service.update_info_by_id(
                db, onu.id, OnuInfoBody(splitter_id=ids.splitter.id), admin)
            assert detail.zone_id == ids.zone.id
    finally:
        await _cleanup(ids)
