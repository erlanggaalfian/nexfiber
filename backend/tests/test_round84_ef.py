"""Tes putaran 84 area E (kinerja) dan F (tes).

Yang dijaga:
- master_data_repo: hitungan daftar zone memakai dua tabel turunan
  GROUP BY zone_id (not dua subquery skalar berkorelasi per zone)
  dan hitungan daftar tipe/splitter/preset memakai count(kolom FK)
  yang bisa index-only, not count(onus.id) yang memaksa heap.
- onu_service._validate_master_filters: semua jenis master yang
  terisi diValue dalam satu statement UNION ALL berlabel, urutan
  galat dan pesan 404 sama seperti loop lama, filter kosong tanpa
  query, dan saringan owner Admin tetap diterapkan.
- sync_service.sync_unconfigured: satu upsert multi-baris per scan
  (serial kembar didedupe, kemunculan terakhir menang), hitungan
  found/skipped is not berubah, scan kosong tanpa INSERT.
- schedules.enqueue_missed_daily_backup: OLT terpenuhi dibaca dalam
  satu query jobs, enqueue only for yang belum terpenuhi.
- Paritas hasil keempatnya di Postgres nyata (dilewati bila DB
  is not terjangkau): hitungan master termasuk baris ter-soft-delete
  yang is not ikut, validasi filter master, dan upsert pending
  termasuk first_seen_at yang is not tertimpa scan berikutnya.
"""

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, select, text
from sqlalchemy.dialects import postgresql

from app.core.db import SessionLocal, engine
from app.core.exceptions import NotFoundError
from app.models.olt import Olt, PonPort
from app.models.onu import Onu
from app.models.onu_preset import OnuPreset
from app.models.onu_type import OnuType
from app.models.splitter import Splitter
from app.models.unconfigured_onu import UnconfiguredOnu
from app.models.user import User
from app.models.zone import Zone
from app.repositories import master_data_repo
from app.services import job_service, onu_service, sync_service
from app.worker import schedules


def _sql(stmt) -> str:
    return str(stmt.compile(dialect=postgresql.dialect(),
                            compile_kwargs={"literal_binds": True}))


class _CaptureDb:
    """Sesi fake yang mencatat statement dan menjawab baris preset."""

    def __init__(self, rows=()):
        self.statements = []
        self._rows = list(rows)

    async def execute(self, stmt, *_a, **_kw):
        self.statements.append(stmt)
        return iter(self._rows)


# --- hitungan master: bentuk SQL ----------------------------------------------


async def test_list_zones_dua_turunan_group_by():
    db = _CaptureDb()
    assert (await master_data_repo.list_zones_with_total(db, None, None, limit=5000, offset=0))[0] == []
    assert len(db.statements) == 1
    sql = _sql(db.statements[0])
    assert "GROUP BY splitters.zone_id" in sql
    assert "GROUP BY onus.zone_id" in sql
    assert "coalesce" in sql.lower()
    # Bentuk lama: dua subquery skalar count(id) per zone.
    assert "count(splitters.id)" not in sql
    assert "count(onus.id)" not in sql
    # ONU ter-soft-delete tidak ikut hitungan zone.
    assert "onus.deleted_at IS NULL" in sql


async def test_hitungan_master_count_kolom_fk():
    db = _CaptureDb()
    await master_data_repo.list_onu_types_with_total(db, None, False, None, None, limit=5000, offset=0)
    await master_data_repo.list_splitters_with_total(db, None, None, None, None, limit=5000, offset=0)
    await master_data_repo.list_presets_with_total(db, None, None, limit=5000, offset=0)
    types_sql, splitters_sql, presets_sql = (_sql(s) for s in db.statements)
    assert "count(onus.onu_type_id)" in types_sql
    assert "count(onus.splitter_id)" in splitters_sql
    assert "count(onus.preset_id)" in presets_sql
    for sql in (types_sql, splitters_sql, presets_sql):
        assert "count(onus.id)" not in sql
        # Master tanpa ONU aktif tetap muncul: LEFT JOIN + deleted_at di ON.
        assert "LEFT OUTER JOIN onus" in sql
        assert "onus.deleted_at IS NULL" in sql


# --- validasi filter master: satu statement -----------------------------------


def _superadmin():
    return SimpleNamespace(id=1, role="superadmin", admin_id=None)


_ALL_FILTERS = {
    "vlan_ids": ["11"], "zone_ids": ["5"], "splitter_ids": ["7"],
    "download_speed_profile_ids": ["21"],
    "upload_speed_profile_ids": ["22"],
}
_ALL_FOUND = [("VLAN", 11), ("Zone", 5), ("Splitter", 7),
              ("Download speed profile", 21),
              ("Upload speed profile", 22)]


async def test_validate_master_filters_satu_union_all():
    db = _CaptureDb(rows=_ALL_FOUND)
    await onu_service._validate_master_filters(db, _superadmin(),
                                               dict(_ALL_FILTERS))
    assert len(db.statements) == 1
    sql = _sql(db.statements[0])
    assert sql.count("UNION ALL") == 4
    for label in ("VLAN", "Zone", "Splitter", "Download speed profile",
                  "Upload speed profile"):
        assert f"'{label}'" in sql
    # Arah profil tetap dinilai per cabang filternya.
    assert "speed_profiles.direction = 'download'" in sql
    assert "speed_profiles.direction = 'upload'" in sql


async def test_validate_master_filters_urutan_galat_sama():
    # VLAN dan Zone sama-sama hilang: VLAN dilaporkan lebih dulu,
    # persis urutan loop lama, walau baris UNION tidak berurutan.
    db = _CaptureDb(rows=[("Zone", 5)])
    with pytest.raises(NotFoundError, match="VLAN 9 not found"):
        await onu_service._validate_master_filters(
            db, _superadmin(), {"vlan_ids": ["9"], "zone_ids": ["5", "7"]})
    # VLAN ada, Zone hilang dua: id hilang terkecil yang dilaporkan.
    db = _CaptureDb(rows=[("VLAN", 9), ("Zone", 5)])
    with pytest.raises(NotFoundError, match="Zone 7 not found"):
        await onu_service._validate_master_filters(
            db, _superadmin(), {"vlan_ids": ["9"], "zone_ids": ["5", "7", "12"]})


async def test_validate_master_filters_kosong_tanpa_query():
    db = _CaptureDb()
    await onu_service._validate_master_filters(db, _superadmin(), {})
    await onu_service._validate_master_filters(
        db, _superadmin(), {"zone_ids": ["none"]})
    assert db.statements == []


async def test_validate_master_filters_admin_tetap_owner_scoped():
    db = _CaptureDb(rows=[("Zone", 5), ("Splitter", 7)])
    admin = SimpleNamespace(id=3, role="admin", admin_id=None)
    await onu_service._validate_master_filters(
        db, admin, {"zone_ids": ["5"], "splitter_ids": ["7"]})
    sql = _sql(db.statements[0])
    assert "zones.owner_id = 3" in sql


# --- sync_unconfigured: satu upsert -------------------------------------------


class _FakeDriver:
    def __init__(self, found, pon_ports):
        self._found = found
        self._pon_ports = pon_ports

    async def list_unconfigured(self):
        return self._found

    async def list_pon_ports(self):
        return self._pon_ports


def _item(slot, port, serial, onu_type="T"):
    return SimpleNamespace(slot=slot, port=port, serial_number=serial,
                           onu_type=onu_type)


async def _run_sync(monkeypatch, found):
    async def _noop_upsert_ports(_db, _olt_id, _ports, _now):
        return None

    async def _positions(_db, _olt_id):
        return {(1, 1): 11, (1, 2): 12}

    async def _noop_lock(_db, _olt_id, claim=None):
        return None

    monkeypatch.setattr(sync_service, "_upsert_pon_ports", _noop_upsert_ports)
    monkeypatch.setattr(sync_service, "_pon_ports_by_position", _positions)
    monkeypatch.setattr(sync_service.olt_repo, "lock_olt_for_write_phase",
                        _noop_lock)
    driver = _FakeDriver(found, [
        SimpleNamespace(slot=1, port=1, ifindex=100),
        SimpleNamespace(slot=1, port=2, ifindex=101),
    ])
    db = _CaptureDb()
    olt = SimpleNamespace(id=1, status=None, last_sync_at=None,
                          last_error="x")
    result = await sync_service.sync_unconfigured(db, olt, driver)
    inserts = [s for s in db.statements
               if str(s).lstrip().upper().startswith("INSERT INTO")]
    return result, inserts, olt


async def test_sync_unconfigured_satu_upsert_dedupe_serial(monkeypatch):
    result, inserts, olt = await _run_sync(monkeypatch, [
        _item(1, 1, "AAA1", "T1"),
        _item(1, 2, "aaa1", "T2"),   # serial kanonis sama, menang terakhir
        _item(1, 1, "BBB2", "T3"),
        _item(9, 9, "CCC3", "T4"),   # PON tidak terdaftar: dilewati
    ])
    assert result == {"found": 3, "skipped_unknown_port": 1}
    assert olt.status == "online"
    assert len(inserts) == 1
    sql = _sql(inserts[0])
    assert "ON CONFLICT" in sql
    assert "excluded.pon_port_id" in sql
    # Serial kembar menyatu satu baris: kemunculan terakhir (PON 12, T2).
    assert sql.count("'AAA1'") == 1
    assert "'T2'" in sql and "'T1'" not in sql
    assert "'BBB2'" in sql and "'CCC3'" not in sql


async def test_sync_unconfigured_kosong_tanpa_insert(monkeypatch):
    result, inserts, _olt = await _run_sync(monkeypatch, [])
    assert result == {"found": 0, "skipped_unknown_port": 0}
    assert inserts == []


# --- catch-up backup: satu query terpenuhi ------------------------------------


class _Scalars(list):
    def all(self):
        return list(self)


class _BackupSession:
    def __init__(self, olt_ids, covered):
        self._olt_ids = list(olt_ids)
        self._covered = list(covered)
        self.jobs_queries = 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_a):
        return False

    async def execute(self, stmt, *_a, **_kw):
        if "FROM jobs" in str(stmt):
            self.jobs_queries += 1
            ids = self._covered
        else:
            ids = self._olt_ids
        return SimpleNamespace(scalars=lambda: _Scalars(ids))

    async def commit(self):
        pass

    async def rollback(self):
        pass


async def test_catch_up_backup_satu_query_terpenuhi(monkeypatch):
    enqueued = []

    async def fake_enqueue(_db, _job_type, olt_id=None, priority=100):
        enqueued.append(olt_id)

    session = _BackupSession(olt_ids=[1, 2, 3], covered=[2])
    monkeypatch.setattr(schedules, "SessionLocal", lambda: session)
    monkeypatch.setattr(job_service, "enqueue", fake_enqueue)
    now = datetime(2026, 12, 6, 5, 0, tzinfo=UTC)  # 12:00 WIB
    assert await schedules.enqueue_missed_daily_backup(now) == [1, 3]
    assert enqueued == [1, 3]
    assert session.jobs_queries == 1


async def test_catch_up_backup_semua_terpenuhi(monkeypatch):
    enqueued = []

    async def fake_enqueue(_db, _job_type, olt_id=None, priority=100):
        enqueued.append(olt_id)

    session = _BackupSession(olt_ids=[1, 2], covered=[1, 2])
    monkeypatch.setattr(schedules, "SessionLocal", lambda: session)
    monkeypatch.setattr(job_service, "enqueue", fake_enqueue)
    now = datetime(2026, 12, 6, 5, 0, tzinfo=UTC)
    assert await schedules.enqueue_missed_daily_backup(now) == []
    assert enqueued == []
    assert session.jobs_queries == 1


# --- paritas di Postgres nyata -------------------------------------------------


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


async def test_paritas_master_dan_pending_postgres():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    created: dict[str, list[int]] = {
        "onus": [], "unconfigured_onus": [], "pon_ports": [],
        "splitters": [], "zones": [], "onu_presets": [],
        "onu_types": [], "olts": [], "users": [],
    }
    try:
        async with SessionLocal() as db:
            admin = User(username=f"r84_{tag}", full_name=tag,
                         password_hash="x", role="admin")
            db.add(admin)
            await db.flush()
            created["users"].append(admin.id)
            olt = Olt(name=f"r84_{tag}", host="192.0.2.84", vendor="zte",
                      model="C320", cli_username="x",
                      cli_password_enc=b"x", snmp_community_enc=b"x",
                      owner_id=admin.id, pon_port_count=16,
                      cli_port=45000 + int(tag, 16) % 9000,
                      status="online")
            db.add(olt)
            await db.flush()
            created["olts"].append(olt.id)
            pon = PonPort(olt_id=olt.id, slot=1, port=1)
            pon2 = PonPort(olt_id=olt.id, slot=1, port=2)
            db.add_all([pon, pon2])
            zone_a = Zone(owner_id=admin.id, name=f"R84A{tag}")
            zone_b = Zone(owner_id=admin.id, name=f"R84B{tag}")
            zone_c = Zone(owner_id=admin.id, name=f"R84C{tag}")
            db.add_all([zone_a, zone_b, zone_c])
            await db.flush()
            created["pon_ports"] += [pon.id, pon2.id]
            created["zones"] += [zone_a.id, zone_b.id, zone_c.id]
            sp1 = Splitter(name=f"R84S1{tag}", type="odp",
                           zone_id=zone_a.id, olt_id=olt.id)
            sp2 = Splitter(name=f"R84S2{tag}", type="odp",
                           zone_id=zone_a.id, olt_id=olt.id)
            sp3 = Splitter(name=f"R84S3{tag}", type="odp",
                           zone_id=zone_b.id, olt_id=olt.id)
            db.add_all([sp1, sp2, sp3])
            otype = OnuType(name=f"R84T{tag}")
            db.add(otype)
            await db.flush()
            created["splitters"] += [sp1.id, sp2.id, sp3.id]
            created["onu_types"].append(otype.id)
            preset = OnuPreset(owner_id=admin.id, name=f"R84P{tag}",
                               onu_type_id=otype.id)
            db.add(preset)
            await db.flush()
            created["onu_presets"].append(preset.id)

            def _onu(serial, **kw):
                return Onu(olt_id=olt.id, pon_port_id=pon.id,
                           serial_number=serial, **kw)

            onus = [
                _onu(f"R84A{tag}1", zone_id=zone_a.id,
                     splitter_id=sp1.id, onu_type_id=otype.id,
                     preset_id=preset.id),
                _onu(f"R84A{tag}2", zone_id=zone_a.id,
                     splitter_id=sp1.id, onu_type_id=otype.id,
                     preset_id=preset.id),
                _onu(f"R84B{tag}1", zone_id=zone_b.id),
                # Ter-soft-delete: tidak ikut hitungan mana pun.
                _onu(f"R84D{tag}1", zone_id=zone_a.id,
                     splitter_id=sp2.id, onu_type_id=otype.id,
                     preset_id=preset.id, deleted_at=datetime.now(UTC)),
            ]
            db.add_all(onus)
            await db.commit()
            created["onus"] += [o.id for o in onus]

            zones = {z.id: (n_sp, n_onu) for z, n_sp, n_onu in
                     (await master_data_repo.list_zones_with_total(db, admin.id, None, limit=5000, offset=0))[0]}
            assert zones[zone_a.id] == (2, 2)
            assert zones[zone_b.id] == (1, 1)
            assert zones[zone_c.id] == (0, 0)

            types = {t.id: n for t, n in
                     (await master_data_repo.list_onu_types_with_total(db, None, False, None, None, limit=5000, offset=0))[0]}
            assert types[otype.id] == 2

            splitters = {s.id: n for s, _zn, _pn, n in
                         (await master_data_repo.list_splitters_with_total(
                             db, admin.id, None, None, None,
                             limit=5000, offset=0))[0]}
            assert splitters[sp1.id] == 2
            assert splitters[sp2.id] == 0
            assert splitters[sp3.id] == 0

            presets = {p.id: n for p, n in
                       (await master_data_repo.list_presets_with_total(
                           db, admin.id, None,
                           limit=5000, offset=0))[0]}
            assert presets[preset.id] == 2

            # Validasi filter master nyata: sah lolos, hantu 404.
            viewer = SimpleNamespace(id=admin.id, role="admin",
                                     admin_id=None)
            await onu_service._validate_master_filters(
                db, viewer, {"zone_ids": [str(zone_a.id)],
                             "splitter_ids": [str(sp1.id)]})
            with pytest.raises(NotFoundError,
                               match="Zone 999999999 not found"):
                await onu_service._validate_master_filters(
                    db, viewer, {"zone_ids": [str(zone_a.id), "999999999"]})

            # Upsert pending massal: serial kembar menyatu, scan
            # kedua memperbarui PON tanpa menimpa first_seen_at.
            driver = _FakeDriver([
                _item(1, 1, f"R84P{tag}1", "TA"),
                _item(1, 2, f"r84p{tag}1", "TB"),
                _item(1, 1, f"R84P{tag}2", "TC"),
            ], [SimpleNamespace(slot=1, port=1, ifindex=100),
                SimpleNamespace(slot=1, port=2, ifindex=101)])
            result = await sync_service.sync_unconfigured(db, olt, driver)
            await db.commit()
            assert result == {"found": 3, "skipped_unknown_port": 0}
            rows = {r.serial_number: r for r in (await db.execute(
                select(UnconfiguredOnu).where(
                    UnconfiguredOnu.olt_id == olt.id))).scalars()}
            created["unconfigured_onus"] += [r.id for r in rows.values()]
            # Serial tersimpan kanonis huruf besar (normalize_serial),
            # tag hex huruf kecil ikut terangkat.
            assert set(rows) == {f"R84P{tag}1".upper(),
                                 f"R84P{tag}2".upper()}
            first = rows[f"R84P{tag}1".upper()]
            assert first.pon_port_id == pon2.id and first.onu_type == "TB"
            first_seen = first.first_seen_at

            driver2 = _FakeDriver([
                _item(1, 1, f"R84P{tag}1", "TD"),
            ], [SimpleNamespace(slot=1, port=1, ifindex=100),
                SimpleNamespace(slot=1, port=2, ifindex=101)])
            await sync_service.sync_unconfigured(db, olt, driver2)
            await db.commit()
            # Upsert massal Core tidak menyegarkan identity map sesi
            # (expire_on_commit=False): refresh barisnya supaya
            # asersi membaca DB sebenarnya, bukan objek basi.
            moved = await db.get(UnconfiguredOnu, first.id)
            await db.refresh(moved)
            assert moved.pon_port_id == pon.id and moved.onu_type == "TD"
            assert moved.first_seen_at == first_seen
    finally:
        async with SessionLocal() as db:
            for table, model in (
                    ("onus", Onu), ("unconfigured_onus", UnconfiguredOnu),
                    ("pon_ports", PonPort), ("splitters", Splitter),
                    ("onu_presets", OnuPreset), ("onu_types", OnuType),
                    ("zones", Zone), ("olts", Olt), ("users", User)):
                ids = created[table]
                if ids:
                    await db.execute(delete(model).where(model.id.in_(ids)))
            await db.commit()
