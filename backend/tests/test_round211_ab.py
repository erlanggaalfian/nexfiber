"""Tes putaran 211 area A (API) dan B (lapisan data).

Yang dijaga:
- B211-1 identitas of splitter berkode berlabel awalan: sinkron
  memperlakukan label awalan (Barat vs Barat PDAM) sebagai ODP
  yang sama (_same_odp_label), tetapi cek unik manual lama
  membandingkan kunci nama utuh sehingga pasangan manual
  berlabel awalan dalam ember OLT yang sama lolos. Token
  device lalu cocok ke keduanya, baris ber-id lebih kecil
  terpilih dan diganti namanya ke label terpanjang, dan flush
  sinkron menabrak uq_splitter_olt_code_name milik baris
  satunya tiap siklus. Cek unik manual kini meValue label
  dengan _same_odp_label yang sama, _find mendahulukan label
  eksak di dalam ember OLT yang sama, dan ganti nama label
  terpanjang dilewati bila nama tujuannya is already in use baris
  lain dalam ember indeks yang sama. Label berbeda penuh tetap
  master terpisah (keputusan pemilik 2026-12-02).
- B211-2 catch-up partisi activity_logs: Postgres menolak
  CREATE PARTITION selama partisi DEFAULT berisi baris dalam
  rentang partisi baru, jadi worker yang mati melewati batas
  bulan membuat partisi bulan itu gagal tercipta selamanya.
  Pembuatan partisi kini memindahkan baris rentang itu dari
  DEFAULT dalam transaksi yang sama (DETACH, CREATE, INSERT
  tanpa kolom generated, DELETE, ATTACH), dan catch-up
  restart juga membuat partisi for bulan lama yang barisnya
  masih di DEFAULT.
- B211-3 state PON himpunan tertutup: kelompok oper sinkron
  menulis state driver apa adanya (kelompok admin sudah
  disaring enabled/disabled), dan kolomnya tanpa check
  constraint. State asing kini dilewati sinkron dan DB
  menegakkan himpunannya (migrasi e2130a000041; nilai
  produksi terverifikasi bersih 2026-12-09).
"""

from datetime import date
from types import SimpleNamespace

import pytest
from sqlalchemy.dialects import postgresql

from app.core.exceptions import ConflictError
from app.services import master_data_service, sync_service
from app.worker import schedules


def _sql(stmt) -> str:
    return str(stmt.compile(dialect=postgresql.dialect(),
                            compile_kwargs={"literal_binds": True}))


# --- B211-1: identitas splitter berlabel awalan ------------------------------


class _CodeUniqueDb:
    """Fake _check_splitter_code_unique: execute menjawab baris
    (name, olt_id) kandidat berkode sama."""

    def __init__(self, rows):
        self.rows = list(rows)

    async def execute(self, stmt, *_a, **_kw):
        return SimpleNamespace(all=lambda: self.rows)


@pytest.mark.asyncio
async def test_splitter_code_unique_rejects_prefix_label_pair():
    db = _CodeUniqueDb([("WNG-01B0301-Barat", 3)])
    with pytest.raises(ConflictError):
        await master_data_service._check_splitter_code_unique(
            db, "WNG-01B0301", "WNG-01B0301-Barat PDAM", 3, None)


@pytest.mark.asyncio
async def test_splitter_code_unique_rejects_prefix_label_shorter():
    # Arah sebaliknya: label baru adalah awalan label lama.
    db = _CodeUniqueDb([("WNG-01B0301-Barat PDAM", 3)])
    with pytest.raises(ConflictError):
        await master_data_service._check_splitter_code_unique(
            db, "WNG-01B0301", "WNG-01B0301-Barat", 3, None)


@pytest.mark.asyncio
async def test_splitter_code_unique_allows_fully_different_label():
    # Kode sama label berbeda penuh tetap master terpisah
    # (keputusan pemilik 2026-12-02).
    db = _CodeUniqueDb([("WNG-01B0301-Barat", 3)])
    await master_data_service._check_splitter_code_unique(
        db, "WNG-01B0301", "WNG-01B0301-Timur", 3, None)


@pytest.mark.asyncio
async def test_splitter_code_unique_prefix_other_olt_bucket_allowed():
    db = _CodeUniqueDb([("WNG-01B0301-Barat", 4)])
    await master_data_service._check_splitter_code_unique(
        db, "WNG-01B0301", "WNG-01B0301-Barat PDAM", 3, None)


class _SplitterDb:
    """Sesi fake get_or_create_splitter: statement _find (ber-
    ILIKE) menjawab baris kandidat; statement penjaga ganti
    nama (select nama saja) menjawab guard_names."""

    bind = None

    def __init__(self, rows, guard_names=()):
        self.rows = list(rows)
        self.guard_names = list(guard_names)
        self.added = []
        self.statements = []

    async def execute(self, stmt, *_a, **_kw):
        sql = _sql(stmt)
        self.statements.append(sql)
        if "ILIKE" in sql:
            rows = self.rows
            return SimpleNamespace(scalars=lambda: iter(rows))
        names = self.guard_names
        return SimpleNamespace(scalars=lambda: iter(names))

    def begin_nested(self):
        outer = self

        class _Nested:
            async def __aenter__(self):
                return outer

            async def __aexit__(self, *_exc):
                return False

        return _Nested()

    def add(self, obj):
        self.added.append(obj)

    async def flush(self):
        for obj in self.added:
            if getattr(obj, "id", None) is None:
                obj.id = 99


def _splitter_row(id, name, code="WNG-01B0301", olt_id=3, zone_id=5):
    return SimpleNamespace(
        id=id, name=name, code=code, olt_id=olt_id, zone_id=zone_id,
        pon_port_id=None, type="odp")


@pytest.mark.asyncio
async def test_get_or_create_splitter_prefers_exact_label_over_prefix():
    prefix_row = _splitter_row(7, "WNG-01B0301-Barat")
    exact_row = _splitter_row(8, "WNG-01B0301-Barat PDAM")
    db = _SplitterDb([prefix_row, exact_row])
    found = await master_data_service.get_or_create_splitter(
        db, "WNG-01B0301-Barat_PDAM", zone_id=5, olt_id=3)
    # Baris label eksak yang dipilih walau id-nya lebih besar:
    # memilih baris awalan membuat ganti namanya menabrak
    # indeks unik baris eksak ini.
    assert found is exact_row
    assert db.added == []
    assert prefix_row.name == "WNG-01B0301-Barat"


@pytest.mark.asyncio
async def test_get_or_create_splitter_rename_skipped_on_name_clash():
    prefix_row = _splitter_row(7, "WNG-01B0301-Barat")
    # Baris lain dalam ember (olt, code) yang sama sudah memakai
    # nama tujuan ganti nama (mis. tercipta di antara _find dan
    # flush): ganti nama dilewati, sinkron tidak gagal.
    db = _SplitterDb([prefix_row],
                     guard_names=["WNG-01B0301-Barat PDAM"])
    found = await master_data_service.get_or_create_splitter(
        db, "WNG-01B0301-Barat_PDAM", zone_id=5, olt_id=3)
    assert found is prefix_row
    assert prefix_row.name == "WNG-01B0301-Barat"
    assert db.added == []


@pytest.mark.asyncio
async def test_get_or_create_splitter_rename_longest_label_kept():
    # Tanpa bentrokan, perilaku lama dipertahankan: label
    # terpanjang dipakai.
    prefix_row = _splitter_row(7, "WNG-01B0301-Barat")
    db = _SplitterDb([prefix_row], guard_names=[])
    found = await master_data_service.get_or_create_splitter(
        db, "WNG-01B0301-Barat_PDAM", zone_id=5, olt_id=3)
    assert found is prefix_row
    assert prefix_row.name == "WNG-01B0301-Barat PDAM"


# --- B211-2: catch-up partisi activity_logs ---------------------------------


class _PartitionSession:
    """SessionLocal palsu partisi: scalar menjawab queue
    probe (to_regclass, EXISTS baris DEFAULT), execute mencatat
    statement, dan query bulan DEFAULT menjawab months."""

    def __init__(self, scalars=(), months=()):
        self._scalars = list(scalars)
        self._months = list(months)
        self.executed: list[str] = []
        self.committed = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False

    async def scalar(self, stmt, *_a, **_kw):
        return self._scalars.pop(0) if self._scalars else None

    async def execute(self, stmt, *_a, **_kw):
        self.executed.append(str(stmt))
        months = self._months
        return SimpleNamespace(
            scalars=lambda: SimpleNamespace(all=lambda: list(months)))

    async def commit(self):
        self.committed = True


def _index_of(statements, needle):
    for i, text in enumerate(statements):
        if needle in text:
            return i
    return -1


@pytest.mark.asyncio
async def test_partition_moves_default_rows_in_range(monkeypatch):
    fake = _PartitionSession(scalars=[None, True])
    monkeypatch.setattr(schedules, "SessionLocal", lambda: fake)
    await schedules.create_next_activity_log_partition(
        today=date(2026, 12, 25))
    assert fake.committed
    detach_i = _index_of(fake.executed, "DETACH PARTITION")
    create_i = _index_of(fake.executed, "CREATE TABLE")
    insert_i = _index_of(fake.executed, "INSERT INTO activity_logs")
    delete_i = _index_of(fake.executed, "DELETE FROM activity_logs_default")
    attach_i = _index_of(fake.executed, "ATTACH PARTITION")
    assert 0 <= detach_i < create_i < insert_i < delete_i < attach_i
    # Kolom generated category tidak boleh ikut INSERT.
    insert_sql = fake.executed[insert_i]
    assert "category" not in insert_sql
    assert "created_at" in insert_sql


@pytest.mark.asyncio
async def test_partition_plain_create_without_default_rows(monkeypatch):
    fake = _PartitionSession(scalars=[None, False])
    monkeypatch.setattr(schedules, "SessionLocal", lambda: fake)
    await schedules.create_next_activity_log_partition(
        today=date(2026, 12, 25))
    assert fake.committed
    assert _index_of(fake.executed, "CREATE TABLE") >= 0
    assert _index_of(fake.executed, "DETACH PARTITION") == -1


@pytest.mark.asyncio
async def test_partition_existing_skips_create(monkeypatch):
    fake = _PartitionSession(scalars=[12345])
    monkeypatch.setattr(schedules, "SessionLocal", lambda: fake)
    await schedules.create_next_activity_log_partition(
        today=date(2026, 12, 25))
    # Putaran 278 C1: partisi yang ada berhenti pada probe
    # to_regclass — CREATE dan ALTER SET berjalan satu transaksi
    # saat pembuatan, jadi parameter autovacuum pasti sudah
    # terpasang dan ALTER per jalan (kunci ACCESS EXCLUSIVE)
    # tidak diperlukan lagi.
    assert _index_of(fake.executed, "CREATE TABLE") == -1
    assert _index_of(fake.executed, "ALTER TABLE activity_logs_2027_01") == -1


@pytest.mark.asyncio
async def test_ensure_partitions_heals_default_months(monkeypatch):
    # Bulan berjalan + berikutnya sudah ada; bulan lama
    # 2026-11 masih di DEFAULT dan ikut dibuatkan partisi.
    fake = _PartitionSession(
        scalars=[111, 222, None, True],
        months=[date(2026, 11, 1)])
    monkeypatch.setattr(schedules, "SessionLocal", lambda: fake)
    await schedules.ensure_activity_log_partitions(date(2026, 12, 30))
    joined = "\n".join(fake.executed)
    assert "activity_logs_2026_11" in joined
    assert _index_of(fake.executed, "DETACH PARTITION") >= 0


# --- B211-3: state PON himpunan tertutup -------------------------------------


class _RecordingDb:
    bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

    def __init__(self):
        self.statements: list[str] = []

    async def execute(self, stmt, *_a, **_kw):
        self.statements.append(_sql(stmt))
        return SimpleNamespace(
            rowcount=1,
            scalars=lambda: SimpleNamespace(all=lambda: []),
            all=lambda: [])


@pytest.mark.asyncio
async def test_refresh_pon_oper_states_skips_foreign_state():
    db = _RecordingDb()

    class _Driver:
        async def fetch_pon_oper_states(self):
            return {(1, 1): "up", (1, 2): "testing", (1, 3): "down"}

    written = await sync_service._refresh_pon_oper_states(
        db, SimpleNamespace(id=158), _Driver())
    updates = [s for s in db.statements if "UPDATE pon_ports" in s]
    assert len(updates) == 2
    assert all("testing" not in s for s in updates)
    assert written == 2


def test_pon_port_state_check_constraints_registered():
    from app.models.olt import PonPort

    names = {c.name for c in PonPort.__table__.constraints
             if getattr(c, "name", None)}
    assert "ck_pon_ports_admin_state" in names
    assert "ck_pon_ports_oper_state" in names


def test_migration_41_chains_from_40():
    from pathlib import Path

    body = (Path(__file__).resolve().parents[1] / "alembic" / "versions"
            / "e2130a000041_pon_port_state_checks.py").read_text()
    assert 'revision: str = "e2130a000041"' in body
    assert 'down_revision: str | None = "e2130a000040"' in body
    assert "ck_pon_ports_admin_state" in body
    assert "ck_pon_ports_oper_state" in body


# --- A211-1: kode status prasyarat keadaan -----------------------------------


@pytest.mark.asyncio
async def test_build_commands_without_index_conflict():
    from app.core.exceptions import ConflictError as _Conflict
    from app.services import onu_action_service

    onu = SimpleNamespace(onu_index=None)
    pon = SimpleNamespace(slot=1, port=1)
    with pytest.raises(_Conflict):
        onu_action_service._build_commands(
            "eth-port", onu, pon, {"port": 1, "enabled": True})


@pytest.mark.asyncio
async def test_refresh_ip_without_index_conflict(monkeypatch):
    from unittest.mock import AsyncMock

    from app.core.exceptions import ConflictError as _Conflict
    from app.services import onu_action_service

    onu = SimpleNamespace(id=9, olt_id=3, onu_index=None)
    pon = SimpleNamespace(slot=1, port=1)

    async def fake_onu_and_pon(db, onu_id, user):
        return onu, pon

    monkeypatch.setattr(onu_action_service, "_onu_and_pon", fake_onu_and_pon)
    olt = SimpleNamespace(id=3, deleted_at=None, is_active=True, vendor="zte")
    db = SimpleNamespace(get=AsyncMock(return_value=olt))
    with pytest.raises(_Conflict):
        await onu_action_service.refresh_ip(
            db, 9, SimpleNamespace(id=1, role="admin"))


@pytest.mark.asyncio
async def test_run_action_configuring_conflict(monkeypatch):
    from unittest.mock import AsyncMock

    from app.core.exceptions import ConflictError as _Conflict
    from app.services import onu_action_service

    onu = SimpleNamespace(
        id=9, olt_id=3, onu_index=4, pon_port_id=2,
        config_state="configuring", config_method="omci",
        serial_number="TEST0001")
    pon = SimpleNamespace(id=2, slot=1, port=1)

    async def fake_onu_and_pon(db, onu_id, user):
        return onu, pon

    monkeypatch.setattr(onu_action_service, "_onu_and_pon", fake_onu_and_pon)
    olt = SimpleNamespace(id=3, deleted_at=None, is_active=True, vendor="zte")
    db = SimpleNamespace(get=AsyncMock(return_value=olt))
    with pytest.raises(_Conflict):
        await onu_action_service.run_action(
            db, 9, "eth-port", {"confirm": True, "port": 1, "enabled": True},
            SimpleNamespace(id=1, role="admin"))


# --- A211-2: hitungan katalog ter-scope --------------------------------------


def test_onu_type_rows_count_scoped():
    from app.core.rbac import scope_olt_ids
    from app.repositories import master_data_repo as repo

    admin = SimpleNamespace(id=5, role="admin", admin_id=None)
    scoped_sql = _sql(repo._onu_type_rows(scope_olt_ids(admin)))
    assert "onus.olt_id IN" in scoped_sql
    unscoped_sql = _sql(repo._onu_type_rows())
    assert "onus.olt_id IN" not in unscoped_sql


@pytest.mark.asyncio
async def test_speed_profile_counts_scoped_for_admin():
    from app.services import speed_profile_service

    class _Db:
        def __init__(self):
            self.statements = []

        async def execute(self, stmt, *_a, **_kw):
            self.statements.append(_sql(stmt))
            return iter([])

    db = _Db()
    admin = SimpleNamespace(id=5, role="admin", admin_id=None)
    rows = (await speed_profile_service.list_profiles_page(db, None, admin))[0]
    assert rows == []
    # Dua subquery hitungan (download + upload) sama-sama
    # menyaring onus.olt_id ke scope pemanggil.
    assert db.statements[0].count("onus.olt_id IN") == 2

    db2 = _Db()
    superadmin = SimpleNamespace(id=1, role="superadmin", admin_id=None)
    (await speed_profile_service.list_profiles_page(db2, None, superadmin))[0]
    assert "onus.olt_id IN" not in db2.statements[0]


# --- A211-3: penilaian ulang baris OLT terkunci ------------------------------


def test_require_locked_olt_alive():
    from datetime import UTC, datetime

    from app.core.exceptions import NotFoundError as _NotFound
    from app.services import olt_service

    olt_service._require_locked_olt_alive(
        SimpleNamespace(deleted_at=None), 3)
    olt_service._require_locked_olt_alive(None, 3)
    with pytest.raises(_NotFound):
        olt_service._require_locked_olt_alive(
            SimpleNamespace(deleted_at=datetime.now(UTC)), 3)


@pytest.mark.asyncio
async def test_update_olt_after_concurrent_delete_404(monkeypatch):
    from datetime import UTC, datetime
    from unittest.mock import AsyncMock

    from app.core.exceptions import NotFoundError as _NotFound
    from app.schemas.olt import OltUpdate
    from app.services import olt_service

    alive = SimpleNamespace(id=3, deleted_at=None, is_active=True,
                            owner_id=5)
    deleted = SimpleNamespace(id=3, deleted_at=datetime.now(UTC),
                              is_active=False, owner_id=5)
    monkeypatch.setattr(olt_service, "get_olt",
                        AsyncMock(return_value=alive))
    monkeypatch.setattr(olt_service.olt_repo, "lock_olt",
                        AsyncMock(return_value=deleted))
    with pytest.raises(_NotFound):
        await olt_service.update_olt(
            SimpleNamespace(), 3, OltUpdate(name="Baru"),
            SimpleNamespace(id=5, role="admin", admin_id=None))


@pytest.mark.asyncio
async def test_delete_olt_second_delete_404(monkeypatch):
    from datetime import UTC, datetime
    from unittest.mock import AsyncMock

    from app.core.exceptions import NotFoundError as _NotFound
    from app.services import olt_service

    alive = SimpleNamespace(id=3, deleted_at=None, is_active=True,
                            owner_id=5, name="OLT-3")
    deleted = SimpleNamespace(id=3, deleted_at=datetime.now(UTC),
                              is_active=False, owner_id=5, name="OLT-3")
    monkeypatch.setattr(olt_service, "get_olt",
                        AsyncMock(return_value=alive))
    monkeypatch.setattr(olt_service.olt_repo, "lock_olt",
                        AsyncMock(return_value=deleted))
    with pytest.raises(_NotFound):
        await olt_service.delete_olt(
            SimpleNamespace(), 3,
            SimpleNamespace(id=5, role="admin", admin_id=None), "OLT-3")


# --- A211-4: card_reboot slot tidak ada --------------------------------------


@pytest.mark.asyncio
async def test_card_reboot_missing_slot_404_existing_501(monkeypatch):
    from unittest.mock import AsyncMock

    from app.core.exceptions import NotFoundError as _NotFound
    from app.core.exceptions import NotSupportedError as _NotSupported
    from app.services import olt_service

    olt = SimpleNamespace(id=3, cards=[{"slot": 2, "status": "normal"}])
    monkeypatch.setattr(olt_service, "get_olt_cards",
                        AsyncMock(return_value=olt))
    user = SimpleNamespace(id=5, role="admin", admin_id=None)
    db = SimpleNamespace(scalar=AsyncMock(return_value=0))
    with pytest.raises(_NotFound):
        await olt_service.card_reboot(db, 3, 999, user)
    # Slot kartu kontrol tanpa PonPort tetap 501.
    with pytest.raises(_NotSupported):
        await olt_service.card_reboot(db, 3, 2, user)
    # Slot ber-PonPort juga 501.
    db2 = SimpleNamespace(scalar=AsyncMock(return_value=4))
    with pytest.raises(_NotSupported):
        await olt_service.card_reboot(db2, 3, 5, user)


# --- A211-5: vlan_mode saat lepas profil -------------------------------------


@pytest.mark.asyncio
async def test_tr069_detach_with_vlan_mode_rejected(monkeypatch):
    from app.core.exceptions import ValidationAppError as _Validation
    from app.services import tr069_service

    async def fake_scoped_onu(db, onu_id, user):
        return SimpleNamespace(id=9, olt_id=3)

    monkeypatch.setattr(tr069_service, "_scoped_onu", fake_scoped_onu)
    with pytest.raises(_Validation):
        await tr069_service.enqueue_action(
            SimpleNamespace(), 9, "push-profile",
            {"profile_id": None, "vlan_mode": "internet"},
            SimpleNamespace(id=5, role="admin", admin_id=None))


# --- A211-6: titik traffic non-finite -----------------------------------------


def test_graph_points_traffic_non_finite_becomes_gap():
    from datetime import UTC, datetime
    from decimal import Decimal

    from app.services import graph_data_service

    ts = datetime(2026, 12, 9, tzinfo=UTC)
    points = graph_data_service._points(
        "traffic", [(ts, Decimal("NaN"), Decimal("1E+999"), 3)])
    # Putaran 623: kedua arah artefak adalah celah tanpa titik,
    # bukan titik ber-onu_measured tanpa nilai tampil.
    assert points == []
    points = graph_data_service._points(
        "traffic", [(ts, Decimal("1500.6"), Decimal("10"), 3)])
    assert points[0].download_bps == 1501
    assert points[0].upload_bps == 10


def test_traffic_history_safe_bps():
    from decimal import Decimal

    from app.services import onu_traffic_history_service as hist

    assert hist._safe_bps(Decimal("NaN")) is None
    assert hist._safe_bps(Decimal("1E+999")) is None
    assert hist._safe_bps(None) is None
    assert hist._safe_bps_ratio(Decimal("NaN"), 2) is None
    assert hist._safe_bps_ratio(Decimal("100"), Decimal("0")) is None
    assert hist._safe_bps_ratio(Decimal("1000"), Decimal("4")) == 250
