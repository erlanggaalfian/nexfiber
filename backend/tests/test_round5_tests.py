"""Area F putaran kelima (2026-12-03): kunci regresi count_pending,
jadwal worker, 501 driver, redaksi job, housekeeping, guard user,
onboarding murni, transport telnet, dan config.ini.

Latar temuan putaran ini:
- `count_pending`/`_pending_stmt(count=True)` membangun
  `select(func.count()).join(Olt, ...)` tanpa `select_from`: inferensi
  FROM implisit SQLAlchemy bergantung susunan proses, sehingga query
  yang sama bisa lulus di suite penuh dan meledak InvalidRequestError
  saat berkas tesnya jalan sendiri (dashboard superadmin ikut terancam
  500 after restart yang sial). Tes di sini mengunci FROM eksplisit
  secara deterministik lewat get_final_froms, not lewat keberuntungan
  kompilasi.
- Fixture pool terpusat di conftest mengekspos tes DB yang selama ini
  ter-skip palsu; berkas ini menambah cakupan for modul yang tipis
  (schedules 49%, factory, housekeeping batch, guard user_service,
  helper murni olt_onboarding) dengan penekanan perilaku jujur:
  keadaan is not diketahui tetap None, sintaks belum terbukti 501,
  kredensial is not bocor ke hasil job non-manager.
"""

import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from app.core.db import SessionLocal, engine
from app.core.exceptions import (
    ConflictError,
    ForbiddenError,
    NotSupportedError,
    SessionRefusedError,
    ValidationAppError,
    wrap_connect_error,
)
from app.core.rbac import scope_olt_ids
from app.core.security import encrypt_secret
from app.models.job import Job
from app.models.olt import Olt
from app.models.unconfigured_onu import UnconfiguredOnu
from app.models.user import User
from app.repositories import onu_repo
from app.schemas.onu import SignalPoint
from app.services import housekeeping_service as hk
from app.services import job_service, olt_onboarding, user_service


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


# --- regresi count_pending: FROM eksplisit, bukan inferensi implisit -----------

def test_count_pending_statements_have_explicit_from():
    """Deterministik tanpa DB: tabel asal must be eksplisit di statement.

    Tanpa select_from, kompilasi bergantung inferensi implisit yang
    hasilnya berubah antar proses (lulus di suite penuh, gagal saat
    subset) — tes kompilasi biasa bisa ikut beruntung, jadi yang
    dikunci adalah get_final_froms-nya.
    """
    admin = User(id=7, username="r5t", full_name="t", password_hash="x", role="admin")
    for scope in (None, scope_olt_ids(admin)):
        for stmt in (onu_repo._pending_count_stmt(None, scope),
                     onu_repo._pending_count_stmt(3, scope)):
            # _from_obj hanya terisi oleh select_from eksplisit; tanpa itu
            # kosong dan join bergantung inferensi implisit.
            assert UnconfiguredOnu.__table__ in stmt._from_obj
            assert "FROM unconfigured_onus JOIN olts" in str(stmt)


async def test_count_pending_executes_for_superadmin_and_admin_scopes():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    async with SessionLocal() as db:
        sup = User(username=f"r5t_{tag}s", full_name=tag, password_hash="x",
                   role="superadmin")
        adm = User(username=f"r5t_{tag}a", full_name=tag, password_hash="x",
                   role="admin")
        db.add_all([sup, adm])
        await db.commit()
        sup_id, adm_id = sup.id, adm.id
    try:
        async with SessionLocal() as db:
            sup = await db.get(User, sup_id)
            adm = await db.get(User, adm_id)
            # Scope None (superadmin) adalah jalur yang paling rapuh:
            # scoped() tidak menambah WHERE apa pun di sana.
            assert await onu_repo.count_pending(db, scope_olt_ids(sup)) >= 0
            assert await onu_repo.count_pending(db, scope_olt_ids(adm)) >= 0
            assert await onu_repo.count_pending_filtered(
                db, None, scope_olt_ids(sup)) >= 0
            assert await onu_repo.count_pending_filtered(
                db, None, scope_olt_ids(adm)) >= 0
    finally:
        async with SessionLocal() as db:
            for uid in (sup_id, adm_id):
                row = await db.get(User, uid)
                if row is not None:
                    await db.delete(row)
            await db.commit()


# --- regresi 2026-12-02: rx_power_dbm angka, bukan string Decimal -------------

def test_signal_point_rx_decimal_serializes_as_number():
    point = SignalPoint(sampled_at=datetime.now(UTC),
                        rx_power_dbm=Decimal("-21.50"),
                        tx_power_dbm=Decimal("2.0"),
                        olt_rx_power_dbm=Decimal("-23.25"), status="online")
    payload = point.model_dump_json()
    assert '"rx_power_dbm":-21.5' in payload
    assert '"rx_power_dbm":"' not in payload  # bukan string Decimal
    assert isinstance(point.rx_power_dbm, float)
    # Artefak Rx >= 0 (belum terukur) disajikan sebagai tanpa bacaan,
    # bukan angka karangan.
    artifact = SignalPoint(sampled_at=datetime.now(UTC),
                           rx_power_dbm=Decimal("0"), tx_power_dbm=None,
                           olt_rx_power_dbm=None, status="online")
    assert artifact.rx_power_dbm is None


# --- jadwal worker (DECISIONS: interval terkunci, tanpa sync_olt_health) ------

def test_next_month_first_rolls_year():
    from app.worker.schedules import _next_month_first

    assert _next_month_first(date(2026, 1, 31)) == date(2026, 2, 1)
    assert _next_month_first(date(2026, 12, 25)) == date(2027, 1, 1)


async def test_scheduler_registers_locked_intervals():
    from app.worker.schedules import start_scheduler

    scheduler = start_scheduler()
    try:
        by_type = {}
        others = []
        for job in scheduler.get_jobs():
            if job.args:
                by_type[job.args[0]] = job
            else:
                others.append(job)
            assert job.max_instances == 1 and job.coalesce is True
        # DECISIONS "Job & scheduling": unconfigured 1 menit, optical +
        # kesehatan satu job 15 menit, TIDAK ada sync_olt_health terpisah.
        assert by_type["sync_unconfigured"].trigger.interval == timedelta(seconds=60)
        assert by_type["sync_olt_metrics"].trigger.interval == timedelta(seconds=900)
        assert by_type["sync_onu_status"].trigger.interval == timedelta(seconds=60)
        assert by_type["sync_onu_metadata"].trigger.interval == timedelta(seconds=60)
        # Putaran 179 C5: tick save 5 menit; interval save
        # sesungguhnya ditegakkan gerbang save_config_due
        # per OLT di enqueue_for_active_olts.
        assert by_type["save_olt_config"].trigger.interval == timedelta(minutes=5)
        assert "sync_olt_health" not in by_type

        def cron_fields(job):
            return {f.name: str(f) for f in job.trigger.fields}

        # Backup harian terkunci 02:00 jam dinding WIB: zone cron kini
        # eksplisit Asia/Jakarta (sebelumnya mengikuti zone server), jadi
        # jamnya tidak bergeser bila server dibangun ulang di UTC.
        backup = cron_fields(by_type["backup_olt_config"])
        assert (backup["hour"], backup["minute"]) == ("2", "0")
        assert str(by_type["backup_olt_config"].trigger.timezone) == "Asia/Jakarta"
        # Job non-per-OLT berkala: rollup 15 menit, purge graph 03:00,
        # purge housekeeping 03:30, partisi log tanggal 25, rantai
        # onboarding 5 dtk. Tiga job catch-up sekali jalan (DateTrigger)
        # ditambahkan sesudah restart untuk menutup cron yang terlewat
        # selagi worker mati; hitungan lama (5) memeriksa jumlah saja,
        # sekarang identitas + jadwal tiap job dikunci eksplisit supaya
        # tambahan job baru tidak lolos diam-diam.
        by_name = {job.func.__name__: job for job in others}
        assert set(by_name) == {
            "refresh_graph_rollup", "purge_graph_data", "purge_housekeeping",
            "create_next_activity_log_partition", "advance_active_chains",
            "ensure_activity_log_partitions", "enqueue_missed_daily_backup",
            "catch_up_purges", "scrub_sensitive_results", "sync_vpn_status",
            # Sapuan cleanup ACS yatim per jam (299 C8).
            "sweep_acs_cleanups",
        }
        assert by_name["sweep_acs_cleanups"].trigger.interval == timedelta(minutes=60)
        assert by_name["refresh_graph_rollup"].trigger.interval == timedelta(minutes=15)
        assert by_name["sync_vpn_status"].trigger.interval == timedelta(seconds=60)
        assert by_name["advance_active_chains"].trigger.interval == timedelta(seconds=5)
        purge_graph = cron_fields(by_name["purge_graph_data"])
        assert (purge_graph["hour"], purge_graph["minute"]) == ("3", "0")
        purge_hk = cron_fields(by_name["purge_housekeeping"])
        assert (purge_hk["hour"], purge_hk["minute"]) == ("3", "30")
        partition = cron_fields(by_name["create_next_activity_log_partition"])
        assert (partition["day"], partition["hour"], partition["minute"]) == ("25", "4", "0")
        for name in ("purge_graph_data", "purge_housekeeping",
                     "create_next_activity_log_partition"):
            assert str(by_name[name].trigger.timezone) == "Asia/Jakarta"
        # Catch-up backup per jam sejak putaran 266 C3: retry job
        # backup cron habis dalam hitungan menit, dan pemeriksa
        # bukti terpenuhi hari ini mencegah penggandaan.
        from apscheduler.triggers.date import DateTrigger
        from apscheduler.triggers.interval import IntervalTrigger

        # Catch-up purge ikut per jam sejak putaran 275 C1 dan
        # catch-up partisi sejak putaran 278 C1 (pola backup
        # 266 C3): cron yang gagal sesaat selagi worker hidup
        # tidak menunggu restart berikutnya; pemeriksa bukti
        # hari ini (purge) dan probe keberadaan partisi tanpa
        # DDL (partisi) mencegah penggandaan.
        for func_name in ("enqueue_missed_daily_backup", "catch_up_purges",
                          "ensure_activity_log_partitions"):
            func_jobs = [job for job in others
                         if job.func.__name__ == func_name]
            assert sorted(type(job.trigger).__name__ for job in func_jobs) == \
                ["DateTrigger", "IntervalTrigger"], func_name
            interval_job = next(job for job in func_jobs
                                if isinstance(job.trigger, IntervalTrigger))
            assert interval_job.trigger.interval == timedelta(hours=1)
    finally:
        scheduler.shutdown(wait=False)


async def test_scheduler_honors_advanced_overrides():
    from app.worker.schedules import start_scheduler

    scheduler = start_scheduler({"polling_unconfigured_seconds": 30,
                                 "polling_optical_seconds": 600,
                                 "auto_save_config_minutes": 15})
    try:
        by_type = {job.args[0]: job for job in scheduler.get_jobs() if job.args}
        assert by_type["sync_unconfigured"].trigger.interval == timedelta(seconds=30)
        assert by_type["sync_olt_metrics"].trigger.interval == timedelta(seconds=600)
        # Putaran 179 C5: override auto_save_config_minutes kini
        # dibaca gerbang save_config_due tiap tick 5 menit,
        # bukan lagi interval trigger-nya.
        assert by_type["save_olt_config"].trigger.interval == timedelta(minutes=5)
    finally:
        scheduler.shutdown(wait=False)


class _FakeSession:
    """SessionLocal palsu: mencatat SQL yang dieksekusi."""

    def __init__(self, fail: bool = False):
        self.executed: list[str] = []
        self.committed = False
        self.fail = fail

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def execute(self, stmt, *a, **kw):
        if self.fail:
            raise RuntimeError("ddl gagal")
        self.executed.append(str(stmt))

    async def scalar(self, stmt, *a, **kw):
        # Probe partisi putaran 211 (to_regclass + baris DEFAULT):
        # partisi belum ada dan DEFAULT kosong untuk rentangnya.
        if self.fail:
            raise RuntimeError("ddl gagal")
        return None

    async def commit(self):
        self.committed = True


async def test_partition_ddl_targets_next_month(monkeypatch):
    from app.worker import schedules

    fake = _FakeSession()
    monkeypatch.setattr(schedules, "SessionLocal", lambda: fake)
    await schedules.create_next_activity_log_partition(today=date(2026, 12, 25))
    assert fake.committed
    # Statement pertama kini LOCK ACCESS EXCLUSIVE induk
    # (putaran 236 C1); DDL partisi dicari dari isinya.
    create = next(s for s in fake.executed if "CREATE TABLE" in s)
    assert "activity_logs_2027_01" in create
    assert "FROM ('2027-01-01') TO ('2027-02-01')" in create


async def test_partition_ddl_failure_is_logged_not_raised(monkeypatch):
    from app.worker import schedules

    fake = _FakeSession(fail=True)
    monkeypatch.setattr(schedules, "SessionLocal", lambda: fake)
    # Kegagalan DDL tidak boleh menggagalkan scheduler (docstring fungsi).
    await schedules.create_next_activity_log_partition(today=date(2026, 6, 25))
    assert not fake.committed


async def test_enqueue_skips_save_config_when_disabled(monkeypatch):
    from app.worker import schedules

    async def _settings(_db):
        return {"auto_save_config_enabled": False}

    monkeypatch.setattr("app.services.olt_service.get_advanced_settings", _settings)
    called = []
    monkeypatch.setattr(schedules, "SessionLocal", lambda: _FakeSession())
    monkeypatch.setattr(job_service, "enqueue",
                        lambda *a, **kw: called.append(1))
    await schedules.enqueue_for_active_olts("save_olt_config")
    assert called == []


# --- driver: 501 jujur untuk yang belum terbukti -------------------------------

def test_registry_unknown_vendor_is_501_not_500():
    from app.drivers.registry import get_driver_class
    from app.drivers.zte_c300 import ZteC300Driver
    from app.drivers.zte_c320 import ZteC320Driver

    assert get_driver_class("zte", "C320") is ZteC320Driver
    assert get_driver_class("zte", "C300") is ZteC300Driver
    for vendor, model in (("cdata", "FD1608"), ("zte", "C999"), ("huawei", "MA5800")):
        with pytest.raises(NotSupportedError) as exc:
            get_driver_class(vendor, model)
        assert exc.value.status_code == 501


async def test_base_driver_unproven_actions_answer_501():
    from app.drivers.base import OltDriver

    async def _stub(self, *a, **kw):
        raise AssertionError("stub abstrak is not boleh terpanggil di tes ini")

    # Stub semua metode abstrak apa pun namanya, supaya tes ini hanya
    # menilai dua metode default non-abstrak di base.
    namespace = {"vendor": "uji", "model": "X1",
                 **{name: _stub for name in OltDriver.__abstractmethods__}}
    driver = type("_Bare", (OltDriver,), namespace)()
    with pytest.raises(NotSupportedError):
        await driver.fetch_onu_ip_host(1, 1, 1)
    with pytest.raises(NotSupportedError):
        await driver.run_onu_commands(["show version"])


def test_build_driver_decrypts_and_omits_enable_when_absent():
    from app.drivers.factory import build_driver

    olt = Olt(name="r5t", host="192.0.2.9", vendor="zte", model="C320",
              cli_username="oper", cli_password_enc=encrypt_secret("cli-rahasia"),
              snmp_community_enc=encrypt_secret("komunitas"),
              cli_enable_password_enc=None, owner_id=1, pon_port_count=8)
    driver = build_driver(olt)
    assert driver._cli_password == "cli-rahasia"
    assert driver._snmp._auth.communityName == "komunitas"
    assert driver._cli_enable_password is None
    olt.cli_enable_password_enc = encrypt_secret("enable-rahasia")
    assert build_driver(olt)._cli_enable_password == "enable-rahasia"


# --- redaksi hasil job untuk non-manager ---------------------------------------

def _job(job_type: str, result: dict) -> Job:
    now = datetime.now(UTC)
    return Job(id=1, job_type=job_type, status="success", priority=100,
               payload={}, result=result, olt_id=1, onu_id=2, created_by=3,
               attempts=1, max_attempts=3, run_after=now, created_at=now,
               updated_at=now)


def test_redact_job_hides_running_config_from_plain_user():
    job = _job("read_onu_running_config",
               {"output": "password rahasia", "running_config": "isi",
                "serial": "ABC"})
    viewer = User(id=9, username="u", full_name="u", password_hash="x", role="user")
    out = job_service.redact_job(job, viewer)
    assert "running_config" not in out.result
    assert out.result["output"] is None
    assert out.result["serial"] == "ABC"  # field non-sensitif tetap terbaca


def test_redact_job_manager_and_nonsensitive_untouched():
    manager = User(id=9, username="a", full_name="a", password_hash="x", role="admin")
    sensitive = _job("refresh_onu_detail", {"running_config": "isi"})
    assert job_service.redact_job(sensitive, manager).result == {"running_config": "isi"}
    plain = _job("sync_onu_status", {"running_config": "not sensitif di tipe ini"})
    viewer = User(id=10, username="u", full_name="u", password_hash="x", role="user")
    assert job_service.redact_job(plain, viewer).result == plain.result
    # viewer None (mis. jalur internal tanpa pengguna) diperlakukan
    # non-manager: rahasia tidak bocor lewat ketiadaan penonton.
    assert "running_config" not in job_service.redact_job(sensitive, None).result


# --- housekeeping: batching dan predikat purge ----------------------------------

class _FakeDeleteDb:
    """Fake sesi untuk _delete_batched berkursor (putaran 325
    B325-2): SELECT id menyajikan batch berikutnya dari antrean
    (kosong sesudah habis, termasuk sapuan ulang), DELETE
    menyajikan rowcount berikutnya."""

    def __init__(self, batches, rowcounts):
        self.batches = [list(b) for b in batches]
        self.rowcounts = list(rowcounts)
        self.commits = 0
        self.calls = 0

    async def execute(self, stmt):
        from sqlalchemy.sql import Select

        if isinstance(stmt, Select):
            ids = self.batches.pop(0) if self.batches else []
            return SimpleNamespace(
                scalars=lambda: SimpleNamespace(all=lambda: ids))
        self.calls += 1
        return SimpleNamespace(rowcount=self.rowcounts.pop(0))

    async def commit(self):
        self.commits += 1


async def test_delete_batched_loops_until_short_batch(monkeypatch):
    monkeypatch.setattr(hk, "BATCH", 3)
    db = _FakeDeleteDb([[1, 2, 3], [4, 5, 6], [7]], [3, 3, 1])
    total = await hk._delete_batched(db, Job, [Job.id > 0])
    assert total == 7 and db.calls == 3 and db.commits == 3


async def test_delete_batched_none_rowcount_stops(monkeypatch):
    monkeypatch.setattr(hk, "BATCH", 3)
    db = _FakeDeleteDb([[1, 2, 3]], [None])
    assert await hk._delete_batched(db, Job, [Job.id > 0]) == 0
    assert db.calls == 1


def test_purge_jobs_statement_only_terminal_unreferenced():
    from sqlalchemy.dialects import postgresql

    captured = {}

    class _CaptureDb:
        async def execute(self, stmt):
            captured.setdefault("sqls", []).append(str(stmt.compile(
                dialect=postgresql.dialect(),
                compile_kwargs={"literal_binds": True})))
            return SimpleNamespace(
                rowcount=0,
                scalars=lambda: SimpleNamespace(all=lambda: []))

        async def commit(self):
            pass

    import asyncio
    asyncio.run(hk.purge_jobs(_CaptureDb(), datetime.now(UTC)))
    # Statement pertama kini SELECT id berkursor (B325-2);
    # predikat terminal+tak terujuk hidup di SELECT itu.
    sql = " ".join(captured["sqls"]).lower()
    assert "'success'" in sql and "'failed'" in sql and "'cancelled'" in sql
    assert "'pending'" not in sql and "'running'" not in sql
    assert "not (exists" in sql  # job terujuk activity_log dilewati


# --- guard user_service (DECISIONS: peran dan larangan kunci diri sendiri) -----

def test_may_set_role_matrix():
    sup = User(id=1, username="s", full_name="s", password_hash="x", role="superadmin")
    adm = User(id=2, username="a", full_name="a", password_hash="x", role="admin",
               is_active=True)
    user_service._may_set_role("superadmin", sup)
    user_service._may_set_role("admin", adm)
    user_service._may_set_role("user", adm)
    with pytest.raises(ForbiddenError):
        user_service._may_set_role("superadmin", adm)


def test_not_self_blocks_lockout():
    me = User(id=5, username="m", full_name="m", password_hash="x", role="admin")
    other = User(id=6, username="o", full_name="o", password_hash="x", role="admin")
    user_service._not_self(other, me, "deactivate")
    with pytest.raises(ValidationAppError):
        user_service._not_self(me, me, "delete")


class _GetDb:
    def __init__(self, row):
        self.row = row

    async def get(self, model, pk):
        return self.row

    async def execute(self, stmt):
        # lock_user membaca baris yang sama lewat SELECT ... FOR UPDATE.
        row = self.row

        class _R:
            def scalar_one_or_none(self_inner):
                return row

        return _R()


async def test_parent_id_rules():
    adm = User(id=2, username="a", full_name="a", password_hash="x", role="admin",
               is_active=True)
    sup = User(id=1, username="s", full_name="s", password_hash="x", role="superadmin")
    # Peran non-user tidak punya induk; Admin selalu induk user-nya sendiri.
    assert await user_service._parent_id(_GetDb(None), "admin", None, adm) is None
    assert await user_service._parent_id(_GetDb(adm), "user", 99, adm) == adm.id
    # Superadmin wajib menunjuk Admin aktif.
    with pytest.raises(ValidationAppError):
        await user_service._parent_id(_GetDb(None), "user", None, sup)
    inactive = User(id=3, username="i", full_name="i", password_hash="x",
                    role="admin", is_active=False)
    # Induk nonaktif = keadaan rujukan: 409 sejak putaran 214.
    with pytest.raises(ConflictError):
        await user_service._parent_id(_GetDb(inactive), "user", 3, sup)
    active = User(id=4, username="v", full_name="v", password_hash="x",
                  role="admin", is_active=True)
    assert await user_service._parent_id(_GetDb(active), "user", 4, sup) == 4


async def test_parent_active_guard():
    orphan = User(id=8, username="o", full_name="o", password_hash="x",
                  role="user", admin_id=None)
    await user_service._parent_active(_GetDb(None), orphan)  # tanpa induk: lolos
    child = User(id=9, username="c", full_name="c", password_hash="x",
                 role="user", admin_id=3)
    dead_parent = User(id=3, username="p", full_name="p", password_hash="x",
                       role="admin", is_active=False)
    with pytest.raises(ConflictError):
        await user_service._parent_active(_GetDb(dead_parent), child)


# --- helper murni onboarding -----------------------------------------------------

def test_onboarding_count_per_stage():
    assert olt_onboarding._count("olt_metrics",
                                 {"onus_added": 2, "onus_updated": 3}) == 5
    assert olt_onboarding._count("onu_status",
                                 {"changed": 1, "unchanged_online": 4}) == 5
    assert olt_onboarding._count("onu_unconfigured", {"found": 7}) == 7
    assert olt_onboarding._count("speed_profiles", {"profiles": 9}) == 9
    assert olt_onboarding._count("speed_profiles", {"found": "bukan-int"}) is None
    assert olt_onboarding._count("olt_metrics", None) is None
    assert olt_onboarding._count("tahap-asing", {"found": 1}) is None


def test_onboarding_blank_and_status_payload_none_record():
    now = datetime(2026, 12, 3, 21, 30, tzinfo=UTC)
    blank = olt_onboarding._blank(now, "create", created_by=5)
    assert blank["state"] == "pending" and blank["created_by"] == 5
    assert [s["key"] for s in blank["stages"]] == [
        key for key, _label, _job in olt_onboarding.STAGES]
    assert all(s["status"] == "pending" and s["count"] is None
               for s in blank["stages"])
    payload = olt_onboarding.status_payload(42, now, None)
    # Tanpa catatan rantai: pending jujur dengan updated_at None,
    # bukan sukses karangan.
    assert payload["olt_id"] == 42 and payload["state"] == "pending"
    assert payload["updated_at"] is None
    assert len(payload["stages"]) == len(olt_onboarding.STAGES)


# --- transport telnet + pembungkus galat koneksi --------------------------------

async def test_telnet_commands_require_connect():
    from app.drivers.transport.telnet import TelnetTransport

    transport = TelnetTransport(host="192.0.2.1", username="u", password="p")
    with pytest.raises(RuntimeError):
        await transport.send_command("show version")
    with pytest.raises(RuntimeError):
        await transport.show("show version")
    with pytest.raises(RuntimeError):
        await transport.send_config_set(["configure terminal"])
    await transport.disconnect()  # tanpa koneksi: no-op, bukan galat


async def test_telnet_connect_failure_wraps_only_session_refusals(monkeypatch):
    from app.drivers.transport import telnet as telnet_module

    def _refused(**kw):
        raise ConnectionRefusedError("ditolak device")

    monkeypatch.setattr(telnet_module, "ConnectHandler", _refused)
    transport = telnet_module.TelnetTransport(
        host="192.0.2.1", username="u", password="p")
    with pytest.raises(SessionRefusedError):
        await transport.connect()

    def _bug(**kw):
        raise ValueError("bug pemrograman")

    monkeypatch.setattr(telnet_module, "ConnectHandler", _bug)
    # Bug pemrograman tidak disamarkan sebagai penolakan sesi.
    with pytest.raises(ValueError):
        await transport.connect()


def test_wrap_connect_error_semantics():
    already = SessionRefusedError("sudah")
    assert wrap_connect_error(already) is already
    assert isinstance(wrap_connect_error(EOFError("eof")), SessionRefusedError)
    bug = ValueError("bug")
    assert wrap_connect_error(bug) is bug


# --- config.ini: secret terpisah dan fallback lama -------------------------------

def test_from_ini_split_secrets_and_fallback(tmp_path):
    from app.core.config import _from_ini

    split = tmp_path / "split.ini"
    split.write_text(
        "[database]\nurl = postgresql+asyncpg://u:p@h:5432/db\n"
        "[app]\nsecret_key = lama\napp_secret_key = app-baru\njwt_secret_key = jwt-baru\n")
    values = _from_ini(str(split))
    assert values["app_secret_key"] == "app-baru"
    assert values["jwt_secret_key"] == "jwt-baru"
    assert values["database_url"].endswith("/db")

    legacy = tmp_path / "legacy.ini"
    legacy.write_text(
        "[database]\nurl = postgresql+asyncpg://u:p@h:5432/db\n"
        "[app]\nsecret_key = satu-satunya\n")
    values = _from_ini(str(legacy))
    assert values["app_secret_key"] == values["jwt_secret_key"] == "satu-satunya"


def test_from_ini_missing_file_raises(tmp_path):
    from app.core.config import _from_ini

    with pytest.raises(RuntimeError):
        _from_ini(str(tmp_path / "tidak-ada.ini"))
