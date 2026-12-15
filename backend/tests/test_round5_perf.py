"""Tes putaran kinerja kelima (2026-12-03, area E): penggabungan query
jalur panas tanpa mengubah hasil.

Yang dijaga:
- token_revocation_state: dua baris settings revokasi dibaca satu
  query per request autentikasi, semantik jti/epoch is not berubah.
- Dashboard: jenis perhatian diturunkan dari scan (status, bucket)
  yang sama; attention_onus dengan by_kind pasokan is not menembak
  scan GROUP BY kind kedua; status OLT + last_sync satu query.
- Jobs & pending: halaman + total satu query window count, total
  sama dengan hitungan terpisah lama, termasuk halaman kosong di
  offset > 0 (fallback count).
- Resolusi serial ramping (get_onu_id_by_serial/get_traffic_target):
  semantik eksak/fallback upper/tolak kembar sama dengan
  get_row_by_serial.
- Daftar master (tipe/splitter/preset): hitungan ONU lewat satu
  LEFT JOIN + GROUP BY, not subquery skalar per baris.
- Indeks ekspresi upper(serial_number) ada after migrasi head.
"""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import delete, event, text
from sqlalchemy.dialects import postgresql

from app.core.db import SessionLocal, engine
from app.core.exceptions import ValidationAppError
from app.core.rbac import scope_olt_ids
from app.models.job import Job
from app.models.olt import Olt, PonPort
from app.models.onu import Onu
from app.models.onu_preset import OnuPreset
from app.models.onu_type import OnuType
from app.models.splitter import Splitter
from app.models.unconfigured_onu import UnconfiguredOnu
from app.models.user import User
from app.models.zone import Zone
from app.repositories import master_data_repo, olt_repo, onu_repo
from app.services import auth_service, dashboard_service, job_service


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


class _QueryCounter:
    """Hitung statement SQL yang benar-benar dikirim ke Postgres."""

    def __init__(self):
        self.count = 0
        self.statements: list[str] = []

    def __enter__(self):
        def _count(_conn, _cursor, _statement, _params, _ctx, _many):
            # BEGIN/COMMIT bukan query kerja; yang dihitung hanya
            # statement baca/tulis sungguhan. set_config penalaan
            # paralel (putaran 144) juga bukan query data: ia
            # mengatur sesi sebelum statement kerja, jadi tidak
            # ikut dihitung agar asersi "satu statement data"
            # tetap menilai bentuk query-nya.
            if _statement.strip().upper().startswith(
                    ("BEGIN", "COMMIT", "ROLLBACK", "SAVEPOINT", "RELEASE")):
                return
            if "set_config" in _statement.lower():
                return
            self.count += 1
            self.statements.append(_statement)

        self._fn = _count
        event.listen(engine.sync_engine, "before_cursor_execute", _count)
        return self

    def __exit__(self, *_exc):
        event.remove(engine.sync_engine, "before_cursor_execute", self._fn)
        return False


async def _seed(tag: str):
    async with SessionLocal() as db:
        admin = User(username=f"r5_{tag}", full_name=tag, password_hash="x",
                     role="admin")
        db.add(admin)
        await db.flush()
        olt = Olt(name=f"r5_{tag}", host="192.0.2.40", vendor="zte",
                  model="C320", cli_username="x", cli_password_enc=b"x",
                  snmp_community_enc=b"x", owner_id=admin.id,
                  pon_port_count=16, cli_port=41000 + int(tag, 16) % 9000,
                  status="online",
                  last_sync_at=datetime.now(UTC) - timedelta(minutes=5))
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        db.add(pon)
        await db.flush()
        await db.commit()
    return admin, olt, pon


async def _cleanup(admin, olt, pon, onus=(), jobs=(), pending=(), extra=()):
    async with SessionLocal() as db:
        if jobs:
            await db.execute(delete(Job).where(Job.id.in_([j.id for j in jobs])))
        if pending:
            await db.execute(delete(UnconfiguredOnu).where(
                UnconfiguredOnu.id.in_([p.id for p in pending])))
        if onus:
            await db.execute(delete(Onu).where(Onu.id.in_([o.id for o in onus])))
        for model, ids in extra:
            await db.execute(delete(model).where(model.id.in_(ids)))
        await db.execute(delete(PonPort).where(PonPort.id == pon.id))
        await db.execute(delete(Olt).where(Olt.id == olt.id))
        await db.execute(delete(User).where(User.id == admin.id))
        await db.commit()


async def _add_onu(db, olt, pon, index, serial, status="online", rx=-20.0,
                   **kw):
    onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=index,
              serial_number=serial, status=status, rx_power_dbm=rx, **kw)
    db.add(onu)
    await db.flush()
    return onu


# --- token_revocation_state -------------------------------------------------


class _SettingsResult:
    def __init__(self, row):
        self._row = row

    def one(self):
        return self._row


class _SettingsDb:
    """Menjawab pasangan skalar (exp jti, epoch) hasil ekstraksi
    SQL value -> kunci per panggilan (putaran 459); penyaringan
    kunci kini di SQL, bukan lagi di Python atas dict utuh."""

    def __init__(self, rows):
        self._rows = list(rows)
        self.execute_calls = 0
        self.statements = []

    async def execute(self, stmt):
        self.execute_calls += 1
        self.statements.append(stmt)
        return _SettingsResult(self._rows.pop(0))


async def test_token_revocation_state_one_query_semantics():
    now = datetime.now(UTC).timestamp()
    db = _SettingsDb([
        (now + 3600, now - 60),   # jti-hidup tercabut, epoch user 7
        (now - 10, now - 60),     # jti-mati: exp sudah lewat
        (None, None),             # tanpa jti, user 8 tanpa epoch
    ])
    revoked, epoch = await auth_service.token_revocation_state(db, 7, "jti-hidup")
    assert revoked is True
    assert epoch == pytest.approx(now - 60)
    revoked, _ = await auth_service.token_revocation_state(db, 7, "jti-mati")
    assert revoked is False  # exp lewat = tidak lagi tercabut
    revoked, epoch = await auth_service.token_revocation_state(db, 8, None)
    assert revoked is False and epoch is None
    assert db.execute_calls == 3  # tepat satu query per panggilan

    # Baris settings absen: kedua subquery skalar menjawab NULL.
    empty = _SettingsDb([(None, None)])
    assert await auth_service.token_revocation_state(empty, 7, "apa") == (False, None)


# --- perhatian dashboard ----------------------------------------------------


def test_attention_kind_mapping():
    cases = {
        ("los", "los"): "los",
        ("los", "critical"): "los",       # status menang atas bucket
        ("offline", "los"): "down",
        ("dying_gasp", "critical"): "powerdown",
        ("power_off", "weak"): "powerdown",
        ("online", "critical"): "critical",
        ("online", "weak"): "weak",
        ("online", "los"): None,          # Rx kosong bukan perhatian
        ("online", "good"): None,
        ("unknown", "fair"): None,
    }
    for (status, bucket), expected in cases.items():
        assert onu_repo._attention_kind(status, bucket) == expected, (status, bucket)


class _CapturingDb:
    def __init__(self):
        self.execute_calls = 0

    async def execute(self, stmt):
        self.execute_calls += 1
        return iter([])


async def test_attention_onus_skips_kind_scan_when_supplied():
    db = _CapturingDb()
    rows, total, by_kind = await onu_repo.attention_onus(
        db, None, by_kind={"los": 2})
    assert (rows, total, by_kind) == ([], 2, {"los": 2})
    assert db.execute_calls == 1  # hanya query baris teratas

    db2 = _CapturingDb()
    await onu_repo.attention_onus(db2, None)
    assert db2.execute_calls == 2  # tanpa pasokan: baris + GROUP BY kind


async def test_attention_kinds_from_combined_scan_match_legacy():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    admin, olt, pon = await _seed(tag)
    specs = [("los", None), ("offline", -30.0), ("dying_gasp", None),
             ("online", -30.0), ("online", -27.5), ("online", -20.0),
             ("online", None), ("unknown", -20.0)]
    onus = []
    try:
        async with SessionLocal() as db:
            for i, (status, rx) in enumerate(specs, start=1):
                onus.append(await _add_onu(db, olt, pon, i, f"R5{tag}{i}",
                                           status=status, rx=rx))
            await db.commit()
        async with SessionLocal() as db:
            scope = scope_olt_ids(admin)
            by_status, by_signal, by_kind = \
                await onu_repo.count_status_signal_attention(db, scope)
            _rows, total, legacy_kind = await onu_repo.attention_onus(db, scope)
            rows2, total2, kind2 = await onu_repo.attention_onus(
                db, scope, by_kind=by_kind)
        assert by_kind == legacy_kind == kind2
        assert total == total2 == sum(by_kind.values())
        assert by_kind == {"los": 1, "down": 1, "powerdown": 1,
                           "critical": 1, "weak": 1}
        assert by_status["online"] == 4
        assert sum(by_signal.values()) == len(specs)
    finally:
        await _cleanup(admin, olt, pon, onus)


async def test_olt_status_and_last_sync_one_query_matches_legacy():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    admin, olt, pon = await _seed(tag)
    inactive = None
    try:
        async with SessionLocal() as db:
            inactive = Olt(name=f"r5i_{tag}", host="192.0.2.41", vendor="zte",
                           model="C320", cli_username="x",
                           cli_password_enc=b"x", snmp_community_enc=b"x",
                           owner_id=admin.id, pon_port_count=16,
                           cli_port=42000 + int(tag, 16) % 9000,
                           status="offline", is_active=False,
                           last_sync_at=datetime.now(UTC))
            db.add(inactive)
            await db.commit()
        scope = dashboard_service._active_scope(admin)
        async with SessionLocal() as db:
            with _QueryCounter() as counter:
                by_status, last_sync = \
                    await olt_repo.status_counts_and_last_sync(db, scope)
            assert counter.count == 1
            legacy_status = await olt_repo.count_by_status(db, scope)
            legacy_sync = await olt_repo.last_sync_at(db, scope)
        assert by_status == legacy_status == {"online": 1}
        assert last_sync == legacy_sync
        # OLT nonaktif ber-last_sync lebih baru tidak ikut: scope aktif.
        assert last_sync < inactive.last_sync_at
    finally:
        async with SessionLocal() as db:
            if inactive is not None:
                await db.execute(delete(Olt).where(Olt.id == inactive.id))
                await db.commit()
        await _cleanup(admin, olt, pon)


# --- jobs & pending window count --------------------------------------------


async def test_list_jobs_with_total_matches_separate_count():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    admin, olt, pon = await _seed(tag)
    jobs = []
    try:
        async with SessionLocal() as db:
            for status in ("success", "success", "failed", "pending",
                           "success"):
                job = Job(job_type="read_onu_status", status=status,
                          olt_id=olt.id, payload={},
                          run_after=datetime.now(UTC))
                db.add(job)
                jobs.append(job)
            await db.flush()
            await db.commit()
        scope = scope_olt_ids(admin)
        async with SessionLocal() as db:
            with _QueryCounter() as counter:
                page, total = await job_service.list_jobs_with_total(
                    db, scope, status="success", limit=2, offset=0)
            assert counter.count == 1, counter.statements  # satu statement CTE halaman+total, bukan list+count
            legacy = (await job_service.list_jobs_with_total(
                db, scope, status="success", limit=2, offset=0))[0]
            from sqlalchemy import func as _func
            from sqlalchemy import select as _select

            legacy_total = await db.scalar(
                _select(_func.count()).select_from(Job).where(
                    Job.status == "success",
                    Job.olt_id.in_(scope)))
            empty, empty_total = await job_service.list_jobs_with_total(
                db, scope, status="success", limit=2, offset=50)
        assert [j.id for j in page] == [j.id for j in legacy]
        assert total == legacy_total == 3
        assert empty == [] and empty_total == 3  # fallback count di ekor
    finally:
        await _cleanup(admin, olt, pon, jobs=jobs)


async def test_list_pending_with_total_matches_separate_count():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    admin, olt, pon = await _seed(tag)
    onus, pending = [], []
    now = datetime.now(UTC)
    try:
        async with SessionLocal() as db:
            onus.append(await _add_onu(db, olt, pon, 1, f"R5P{tag}REG"))
            for serial in (f"R5P{tag}A", f"R5P{tag}B", f"R5P{tag}REG"):
                row = UnconfiguredOnu(
                    olt_id=olt.id, pon_port_id=pon.id, serial_number=serial,
                    first_seen_at=now, last_seen_at=now)
                db.add(row)
                pending.append(row)
            await db.commit()
        scope = scope_olt_ids(admin)
        async with SessionLocal() as db:
            with _QueryCounter() as counter:
                rows, total = await onu_repo.list_pending_with_total(
                    db, None, scope, limit=1, offset=0)
            assert counter.count == 1, counter.statements
            legacy_total = await onu_repo.count_pending_filtered(db, None, scope)
            empty, empty_total = await onu_repo.list_pending_with_total(
                db, None, scope, limit=1, offset=50)
        # Serial yang sudah terdaftar disembunyikan anti-join: 2 dari 3.
        assert total == legacy_total == 2
        assert len(rows) == 1 and len(rows[0]) == 4
        assert empty == [] and empty_total == 2
    finally:
        await _cleanup(admin, olt, pon, onus=onus, pending=pending)


# --- resolusi serial ramping --------------------------------------------------


async def test_lean_serial_resolution_semantics():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6].upper()
    admin, olt, pon = await _seed(tag.lower())
    onus = []
    other_olt = other_pon = None
    try:
        async with SessionLocal() as db:
            onus.append(await _add_onu(db, olt, pon, 1, f"R5S{tag}EXACT"))
            # Baris lama berhuruf campuran: jalur eksak gagal, fallback
            # upper() yang menemukannya.
            onus.append(await _add_onu(db, olt, pon, 2, f"r5s{tag.lower()}mixed"))
            await db.commit()
        scope = scope_olt_ids(admin)
        async with SessionLocal() as db:
            assert await onu_repo.get_onu_id_by_serial(
                db, f"R5S{tag}EXACT", scope) == onus[0].id
            assert await onu_repo.get_onu_id_by_serial(
                db, f"R5S{tag}MIXED", scope) == onus[1].id
            assert await onu_repo.get_onu_id_by_serial(
                db, f"R5S{tag}NOPE", scope) is None
            target = await onu_repo.get_traffic_target(
                db, f"R5S{tag}EXACT", scope)
            assert target[0] == onus[0].id
            assert target[2] == 1 and target[4] == 1 and target[5] == 1
            assert str(target[6]) == "192.0.2.40"
            assert target[9] is True and target[10] is None
            with _QueryCounter() as counter:
                await onu_repo.get_traffic_target(db, f"R5S{tag}EXACT", scope)
            assert counter.count == 1, counter.statements  # satu query, bukan baris detail + OLT

        # Serial kembar di OLT kedua dalam scope: ditolak, bukan dipilih.
        async with SessionLocal() as db:
            other_olt = Olt(name=f"r5o_{tag}", host="192.0.2.42",
                            vendor="zte", model="C320", cli_username="x",
                            cli_password_enc=b"x", snmp_community_enc=b"x",
                            owner_id=admin.id, pon_port_count=16,
                            cli_port=43000 + int(tag, 16) % 9000)
            db.add(other_olt)
            await db.flush()
            other_pon = PonPort(olt_id=other_olt.id, slot=1, port=1)
            db.add(other_pon)
            await db.flush()
            onus.append(await _add_onu(db, other_olt, other_pon, 1,
                                       f"R5S{tag}EXACT"))
            await db.commit()
        async with SessionLocal() as db:
            with pytest.raises(ValidationAppError):
                await onu_repo.get_onu_id_by_serial(
                    db, f"R5S{tag}EXACT", scope_olt_ids(admin))
            with pytest.raises(ValidationAppError):
                await onu_repo.get_traffic_target(
                    db, f"R5S{tag}EXACT", scope_olt_ids(admin))
    finally:
        async with SessionLocal() as db:
            if onus:
                await db.execute(delete(Onu).where(
                    Onu.id.in_([o.id for o in onus])))
            if other_pon is not None:
                await db.execute(delete(PonPort).where(PonPort.id == other_pon.id))
            if other_olt is not None:
                await db.execute(delete(Olt).where(Olt.id == other_olt.id))
            await db.commit()
        await _cleanup(admin, olt, pon)


# --- daftar master GROUP BY ---------------------------------------------------


def _sql(stmt) -> str:
    return str(stmt.compile(dialect=postgresql.dialect(),
                            compile_kwargs={"literal_binds": True})).lower()


def test_master_lists_group_by_not_scalar_subqueries():
    for stmt, fk in ((master_data_repo._onu_type_rows(), "onu_type_id"),
                     (master_data_repo._splitter_rows(), "splitter_id")):
        sql = _sql(stmt)
        assert "group by" in sql
        assert "(select count" not in sql
        # count kolom FK (index-only, putaran 84 E), bukan count(id).
        assert f"count(onus.{fk})" in sql
        assert "count(onus.id)" not in sql


async def test_master_counts_correct_with_group_by():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    admin, olt, pon = await _seed(tag)
    onus = []
    zone = splitter = otype = preset = None
    try:
        async with SessionLocal() as db:
            zone = Zone(owner_id=admin.id, name=f"R5Z{tag}")
            db.add(zone)
            await db.flush()
            splitter = Splitter(zone_id=zone.id, name=f"R5SP{tag}",
                                code=f"R5{tag}", type="odp")
            db.add(splitter)
            otype = OnuType(name=f"R5T{tag}", pon_type="gpon")
            db.add(otype)
            await db.flush()
            preset = OnuPreset(owner_id=admin.id, name=f"R5PR{tag}",
                               onu_type_id=otype.id)
            db.add(preset)
            await db.flush()
            onus.append(await _add_onu(
                db, olt, pon, 1, f"R5M{tag}1", splitter_id=splitter.id,
                onu_type_id=otype.id, preset_id=preset.id))
            onus.append(await _add_onu(
                db, olt, pon, 2, f"R5M{tag}2", splitter_id=splitter.id,
                onu_type_id=otype.id,
                deleted_at=datetime.now(UTC)))
            await db.commit()
        async with SessionLocal() as db:
            splitters = (await master_data_repo.list_splitters_with_total(
                db, admin.id, f"R5SP{tag}", None, None,
                limit=5000, offset=0))[0]
            types = (await master_data_repo.list_onu_types_with_total(db, f"R5T{tag}", False, None, None, limit=5000, offset=0))[0]
            presets = (await master_data_repo.list_presets_with_total(db, admin.id, None, limit=5000, offset=0))[0]
        assert [(s.id, n) for s, _z, _p, n in splitters] == [(splitter.id, 1)]
        assert [(t.id, n) for t, n in types] == [(otype.id, 1)]
        mine = [(p.id, n) for p, n in presets if p.id == preset.id]
        assert mine == [(preset.id, 1)]  # soft-delete tidak dihitung
    finally:
        extra = []
        if preset is not None:
            extra.append((OnuPreset, [preset.id]))
        if splitter is not None:
            extra.append((Splitter, [splitter.id]))
        if otype is not None:
            extra.append((OnuType, [otype.id]))
        if zone is not None:
            extra.append((Zone, [zone.id]))
        await _cleanup(admin, olt, pon, onus=onus, extra=extra)


# --- bentuk count & indeks ----------------------------------------------------


async def test_count_queries_use_count_star():
    class _ScalarDb:
        def __init__(self):
            self.stmt = None

        async def scalar(self, stmt):
            self.stmt = stmt
            return 0

        async def execute(self, stmt):
            self.stmt = stmt
            return iter([])

    db = _ScalarDb()
    await job_service.list_jobs_with_total(db, None, status="success")
    assert "count(*)" in _sql(db.stmt)

    # search kini membawa totalnya sebagai CTE total count(*) satu
    # statement dengan CTE halaman (putaran 150, menggantikan
    # count(*) OVER() putaran 18): tidak ada query count terpisah,
    # dan bentuknya tetap count(*) bukan count(id).
    class _RowsDb(_ScalarDb):
        async def execute(self, stmt):
            self.stmt = stmt
            return iter([])

    db2 = _RowsDb()
    await onu_repo.search(db2, None, q=None, olt_id=None, pon_port_id=None,
                          state=None, download_speed_profile_id=None,
                          upload_speed_profile_id=None, sort="serial",
                          page=1, size=10)
    sql2 = _sql(db2.stmt)
    assert "with total as" in sql2
    assert "count(*) as n" in sql2
    assert "count(onus.id)" not in sql2


async def test_upper_serial_index_exists():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    async with engine.connect() as conn:
        found = await conn.scalar(text(
            "SELECT 1 FROM pg_indexes WHERE indexname = "
            "'ix_onus_upper_serial_olt_active'"))
    assert found == 1
