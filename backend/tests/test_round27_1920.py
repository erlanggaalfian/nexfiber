"""Tes putaran 27 (2026-12-04, rotasi E kinerja + F tes).

Yang dijaga:
- Logs/Jobs/Configured: halaman dipilih di subquery sempit
  (id + window count) dan join tampilan only menyentuh baris
  halaman; total, urutan, dan fallback halaman kosong di offset
  dalam is not berubah. Bukti produksi: Jobs 357 -> 56 ms,
  Logs bawaan 15,8 -> 2,4 ms (EXPLAIN ANALYZE 2026-12-04).
- Pencarian q Logs: cabang username/serial sebagai subquery IN
  setara semantik join lama (NULL is not cocok, ONU ter-soft-delete
  tetap ikut).
- Seri grafik: work_mem lokal 64 MB only di Postgres (menghilangkan
  sort eksternal penumpah temp on seri mentah 1m), sesi fake
  tanpa dialect Postgres is not disentuh.
"""

import re
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, text

from app.core.db import SessionLocal, engine
from app.core.rbac import scope_olt_ids
from app.models.activity_log import ActivityLog
from app.models.job import Job
from app.models.olt import Olt, PonPort
from app.models.onu import Onu, OnuGraphRollup, OnuTrafficHistory
from app.models.user import User
from app.repositories import activity_log_repo, onu_repo
from app.services import graph_data_service, job_service


def _norm(sql: str) -> str:
    return re.sub(r"\s+", " ", sql)


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


@pytest.fixture(autouse=True)
async def _fresh_pool():
    await engine.dispose()
    yield
    await engine.dispose()


# --- Bentuk SQL (tanpa DB) ---------------------------------------------------


class _FakeDb:
    def __init__(self, rows, scalar_total=0):
        self._rows = rows
        self._scalar_total = scalar_total
        self.execute_stmts: list = []
        self.scalar_stmts: list = []

    async def execute(self, stmt):
        self.execute_stmts.append(stmt)
        return list(self._rows)

    async def scalar(self, stmt):
        self.scalar_stmts.append(stmt)
        return self._scalar_total


async def test_logs_halaman_subquery_sebelum_join_tampilan():
    # Putaran 39 (E-06): baris repo kini 7 kolom (log, username, OLT,
    # serial, kepala raw_command, kepala raw_output, has_raw) + total.
    rows = [("log1", "admin", "OLT-A", "SN1", "cmd", "out", True, 7),
            ("log2", "admin", "OLT-A", "SN2", None, None, False, 7)]
    db = _FakeDb(rows)
    found, total = await activity_log_repo.search(
        db, None, q="cari", olt_id=None, user_id=None, page=1, size=2)
    assert total == 7
    assert found == [tuple(r[:7]) for r in rows]
    assert len(db.execute_stmts) == 1
    sql = _norm(str(db.execute_stmts[0]))
    # Putaran 153: halaman+total bentuk CTE (pola jobs putaran
    # 117 dan Configured putaran 150), bukan window count yang
    # membaca seluruh himpunan terfilter sebelum LIMIT berhenti.
    assert "count(*) OVER" not in sql
    assert "page AS" in sql
    assert "total AS" in sql
    # LIMIT hidup di CTE halaman activity_logs; join tampilan
    # users/olts/onus di query luar hanya menyentuh baris hasil
    # CTE itu lewat PK komposit.
    assert "activity_logs.id = page.id" in sql
    assert sql.index("LIMIT") < sql.index("activity_logs.id = page.id")
    # Cabang q username/serial: subquery atas FK, bukan ILIKE join.
    # Bentuk ANY (array((SELECT ...))) sejak putaran 252 (IN dan
    # ANY polos dieksekusi ulang per partisi activity_logs).
    assert "activity_logs.user_id = ANY (array((SELECT users.id" in sql
    assert "activity_logs.onu_id = ANY (array((SELECT onus.id" in sql


async def test_logs_tanpa_total_tidak_menghitung_window():
    db = _FakeDb([("log1", "admin", "OLT-A", "SN1")])
    found, total = await activity_log_repo.search(
        db, None, q=None, olt_id=None, user_id=None, page=1, size=10,
        count_total=False)
    assert (len(found), total) == (1, 0)
    sql = _norm(str(db.execute_stmts[0]))
    assert "count(*) OVER" not in sql
    # Putaran 153: tanpa total tidak ada CTE total sama sekali.
    assert "total AS" not in sql


async def test_logs_ekor_paginasi_jatuh_ke_count():
    # Putaran 153: halaman kosong membawa total dari baris NULL
    # LEFT JOIN CTE total dalam statement yang sama, tanpa
    # statement count cadangan.
    db = _FakeDb([(None, None, None, None, None, None, None, 42)],
                 scalar_total=42)
    found, total = await activity_log_repo.search(
        db, None, q=None, olt_id=None, user_id=None, page=4, size=10)
    assert (found, total) == ([], 42)
    assert len(db.execute_stmts) == 1
    assert len(db.scalar_stmts) == 0


async def test_jobs_halaman_subquery_id():
    job = SimpleNamespace(id=99)
    db = _FakeDb([(job, 3)])
    found, total = await job_service.list_jobs_with_total(
        db, None, status="success", limit=2, offset=0)
    assert found == [job] and total == 3
    assert len(db.execute_stmts) == 1
    sql = _norm(str(db.execute_stmts[0]))
    # Putaran 126: CTE halaman+total menggantikan window count
    # (WindowAgg menahan seluruh himpunan terfilter sebelum LIMIT
    # berhenti). CTE halaman id + LIMIT menentukan halaman;
    # entitas penuh hanya diambil untuk id hasil CTE itu.
    assert "count(*) OVER" not in sql
    assert "page AS" in sql
    assert "total AS" in sql
    assert "jobs.id = page.id" in sql
    assert sql.index("LIMIT") < sql.index("jobs.id = page.id")


async def test_onus_search_subquery_halaman():
    rows = [tuple(range(13)) + (7,)]
    db = _FakeDb(rows)
    found, total = await onu_repo.search(
        db, None, q=None, olt_id=None, pon_port_id=None, state=None,
        download_speed_profile_id=None, upload_speed_profile_id=None,
        sort="-rx", page=1, size=10)
    assert total == 7 and found == [tuple(range(13))]
    assert len(db.execute_stmts) == 1
    sql = _norm(str(db.execute_stmts[0]))
    # Putaran 150: halaman+total bentuk CTE (pola jobs putaran
    # 117), bukan window count yang membaca seluruh himpunan
    # terfilter sebelum LIMIT berhenti.
    assert "count(*) OVER" not in sql
    assert "page AS" in sql
    assert "total AS" in sql
    # LIMIT hidup di CTE halaman, sebelum join tampilan luar.
    assert sql.index("LIMIT") < sql.index("FROM total")
    assert "LEFT OUTER JOIN onus ON onus.id = page.id" in sql
    assert "sort_key DESC NULLS LAST" in sql


class _GraphDb:
    def __init__(self, dialect_name=None):
        self.stmts: list[str] = []
        self.bind = (SimpleNamespace(dialect=SimpleNamespace(name=dialect_name))
                     if dialect_name else None)

    async def execute(self, stmt):
        self.stmts.append(_norm(str(stmt)))
        return []


async def test_seri_mentah_work_mem_hanya_postgres():
    end = datetime.now(UTC)
    start = end - timedelta(hours=720)
    pg = _GraphDb("postgresql")
    assert await graph_data_service._series_rows_raw(pg, "traffic", start, end, None, 720) == []
    assert "set_config('work_mem', '64MB', true)" in pg.stmts[0]
    fake = _GraphDb(None)
    assert await graph_data_service._series_rows_raw(fake, "traffic", start, end, None, 720) == []
    assert all("set_config" not in s for s in fake.stmts)


class _FleetDb:
    def __init__(self, spans):
        self._spans = spans

    async def execute(self, stmt):
        return list(self._spans)


async def test_fleet_by_bucket_sapuan_batas_persis():
    base = datetime(2026, 12, 1, tzinfo=UTC)
    spans = [
        (None, None),                                        # selalu ikut
        (base + timedelta(hours=1), None),                   # lahir tepat di akhir bucket 0
        (base - timedelta(hours=2), base + timedelta(hours=1)),  # hapus tepat di awal bucket 1
        (base + timedelta(minutes=30), base + timedelta(hours=1, minutes=30)),
    ]
    rows = [(base + timedelta(hours=h), 1.0, 2.0, 1, 1) for h in range(3)]
    fleet, total = await graph_data_service._fleet_by_bucket(
        _FleetDb(spans), None, rows, timedelta(hours=1))
    assert fleet == {
        base: 3,
        base + timedelta(hours=1): 3,
        base + timedelta(hours=2): 2,
    }
    # Putaran 37: total aktif dari pemindaian yang sama (dua span
    # ber-deleted_at dari empat).
    assert total == 2


# --- Perilaku DB nyata --------------------------------------------------------


async def _seed(tag: str):
    async with SessionLocal() as db:
        admin = User(username=f"r27_{tag}", full_name=tag, password_hash="x",
                     role="admin")
        db.add(admin)
        await db.flush()
        olt = Olt(name=f"r27_{tag}", host="192.0.2.41", vendor="zte",
                  model="C320", cli_username="x", cli_password_enc=b"x",
                  snmp_community_enc=b"x", owner_id=admin.id,
                  pon_port_count=16, cli_port=42000 + int(tag, 16) % 9000,
                  status="online")
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        db.add(pon)
        await db.flush()
        await db.commit()
    return admin, olt, pon


async def _cleanup(admin, olt, pon, onus=(), jobs=(), log_actions=()):
    async with SessionLocal() as db:
        if log_actions:
            await db.execute(delete(ActivityLog).where(
                ActivityLog.action.in_(log_actions)))
        if jobs:
            await db.execute(delete(Job).where(Job.id.in_([j.id for j in jobs])))
        if onus:
            await db.execute(delete(Onu).where(Onu.id.in_([o.id for o in onus])))
        await db.execute(delete(PonPort).where(PonPort.id == pon.id))
        await db.execute(delete(Olt).where(Olt.id == olt.id))
        await db.execute(delete(User).where(User.id == admin.id))
        await db.commit()


async def test_logs_q_username_serial_dan_total_ekor():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    admin, olt, pon = await _seed(tag)
    serial = f"R27{tag.upper()}"
    actions = [f"r27a_{tag}", f"r27b_{tag}", f"r27c_{tag}"]
    onus = []
    try:
        async with SessionLocal() as db:
            onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                      serial_number=serial, status="online",
                      config_state="success")
            db.add(onu)
            await db.flush()
            onus.append(onu)
            now = datetime.now(UTC)
            db.add(ActivityLog(created_at=now, action=actions[0],
                               entity_type="test", entity_id="satu",
                               success=True, user_id=admin.id, olt_id=olt.id))
            db.add(ActivityLog(created_at=now, action=actions[1],
                               entity_type="test", entity_id="dua",
                               success=True, onu_id=onu.id, olt_id=olt.id))
            db.add(ActivityLog(created_at=now, action=actions[2],
                               entity_type="test", entity_id=f"entitas-{tag}",
                               success=False))
            await db.commit()
        async with SessionLocal() as db:
            by_user, total_user = await activity_log_repo.search(
                db, None, q=f"r27_{tag}", olt_id=None, user_id=None,
                actions=actions)
            by_serial, total_serial = await activity_log_repo.search(
                db, None, q=serial, olt_id=None, user_id=None, actions=actions)
            by_entity, total_entity = await activity_log_repo.search(
                db, None, q=f"entitas-{tag}", olt_id=None, user_id=None,
                actions=actions)
            deep, deep_total = await activity_log_repo.search(
                db, None, q=None, olt_id=None, user_id=None,
                actions=actions, page=5, size=2)
        assert total_user == 1 and by_user[0][0].action == actions[0]
        assert total_serial == 1 and by_serial[0][0].action == actions[1]
        assert total_entity == 1 and by_entity[0][0].action == actions[2]
        assert deep == [] and deep_total == 3
    finally:
        await _cleanup(admin, olt, pon, onus=onus, log_actions=actions)


async def test_jobs_total_dan_halaman_dalam():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    admin, olt, pon = await _seed(tag)
    jobs = []
    try:
        async with SessionLocal() as db:
            for status in ("success", "success", "success", "failed", "failed"):
                job = Job(job_type="read_onu_status", status=status,
                          olt_id=olt.id, payload={},
                          run_after=datetime.now(UTC))
                db.add(job)
                jobs.append(job)
            await db.commit()
        scope = scope_olt_ids(admin)
        async with SessionLocal() as db:
            page1, total1 = await job_service.list_jobs_with_total(
                db, scope, status="success", limit=2, offset=0)
            page2, total2 = await job_service.list_jobs_with_total(
                db, scope, status="success", limit=2, offset=2)
            deep, deep_total = await job_service.list_jobs_with_total(
                db, scope, status="success", limit=2, offset=50)
        assert (total1, total2, deep_total) == (3, 3, 3)
        assert deep == []
        ids = [j.id for j in page1] + [j.id for j in page2]
        assert len(ids) == 3 and len(set(ids)) == 3
        assert ids == sorted(ids, reverse=True)
    finally:
        await _cleanup(admin, olt, pon, jobs=jobs)


async def test_onus_search_sortir_rx_dan_rx_warn():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    admin, olt, pon = await _seed(tag)
    onus = []
    try:
        async with SessionLocal() as db:
            for i, rx in enumerate((-20.0, -25.0, -31.0, None), start=1):
                onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=i,
                          serial_number=f"R27{tag.upper()}{i}",
                          status="online", config_state="success",
                          rx_power_dbm=rx)
                db.add(onu)
                onus.append(onu)
            await db.commit()
        kwargs = dict(q=None, olt_id=olt.id, pon_port_id=None, state=None,
                      download_speed_profile_id=None,
                      upload_speed_profile_id=None, sort="-rx", size=2)
        async with SessionLocal() as db:
            page1, total1 = await onu_repo.search(db, None, page=1, **kwargs)
            page2, total2 = await onu_repo.search(db, None, page=2, **kwargs)
            warn, warn_total = await onu_repo.search(
                db, None, page=1, **{**kwargs, "state": "rx_warn", "size": 50})
        assert (total1, total2) == (4, 4)
        serials = [r[0].serial_number for r in page1 + page2]
        assert serials == [f"R27{tag.upper()}{i}" for i in (1, 2, 3, 4)]
        # Ambang bawaan -30 dBm: hanya Rx -31 yang masuk rx_warn.
        assert warn_total == 1
        assert warn[0][0].serial_number == f"R27{tag.upper()}3"
    finally:
        await _cleanup(admin, olt, pon, onus=onus)


async def test_rollup_ready_kandidat_tanpa_sampel_tidak_memblokir():
    """Cek cakupan bentuk kandidat: ONU ber-sampel mentah tanpa baris
    rollup memblokir, ONU tanpa sampel sama sekali tidak."""
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    from sqlalchemy import select

    tag = uuid.uuid4().hex[:8]
    admin, olt, pon = await _seed(tag)
    base = datetime.now(UTC).replace(minute=0, second=0, microsecond=0) - timedelta(days=2)
    onus = []
    try:
        async with SessionLocal() as db:
            for idx in (1, 2, 3):
                onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=idx,
                          serial_number=f"R27{tag.upper()}G{idx}",
                          status="online", config_state="success")
                db.add(onu)
                onus.append(onu)
            await db.flush()
            for onu in onus[:2]:  # ONU 3 sengaja tanpa sampel
                for hour in range(10):
                    db.add(OnuTrafficHistory(
                        onu_id=onu.id, in_octets=1, out_octets=2,
                        in_bps=1_000_000, out_bps=500_000,
                        sampled_at=base + timedelta(hours=hour)))
            await db.commit()
        start, end = base, base + timedelta(hours=10)
        async with SessionLocal() as db:
            only_first = select(Onu.id).where(Onu.id == onus[0].id)
            await graph_data_service.recompute_rollup(
                db, start, end, onu_ids=only_first)
            await db.commit()
            graph_data_service._rollup_probe_cache.clear()
            both = select(Onu.id).where(Onu.id.in_([onus[0].id, onus[1].id]))
            covered_and_empty = select(Onu.id).where(
                Onu.id.in_([onus[0].id, onus[2].id]))
            assert not await graph_data_service._rollup_ready(
                db, "traffic", start, end, both)
            assert await graph_data_service._rollup_ready(
                db, "traffic", start, end, covered_and_empty)
    finally:
        async with SessionLocal() as db:
            ids = [o.id for o in onus]
            await db.execute(delete(OnuGraphRollup).where(
                OnuGraphRollup.onu_id.in_(ids)))
            await db.execute(delete(OnuTrafficHistory).where(
                OnuTrafficHistory.onu_id.in_(ids)))
            await db.commit()
        await _cleanup(admin, olt, pon, onus=onus)
