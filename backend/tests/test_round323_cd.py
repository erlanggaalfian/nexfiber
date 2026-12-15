"""Putaran 323 C/D: jendela zombie WorkerDied, penanda divergensi
terminal, bukti sesi zombie, jangkar penundaan, isolasi sapuan
klaim, parser PPPoE/vlan-filter, redaksi CamelCase, titik koma
validator, galat tergabung prompt, varbind Null, fase tidak
terbaca, community kosong, dan kontrak jendela recent_activity
Dashboard.

Kontrak 2 frontend 322 (penanda truncated per kunci filter
Configured) dinilai tidak layak sebagai penanda backend:
backend tidak pernah memotong nilai filter diam-diam; daftar
di atas 200 nilai per kunci dijawab 422 oleh max_length Query.
Tes di sini memaku perilaku 422 itu.
"""

from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.exceptions import DriverError
from app.drivers import onu_report
from app.drivers import zte_onu_actions as za
from app.drivers.errors import (
    ZTE_ERROR_PATTERNS,
    CommandValidationError,
    is_error_output,
    redact_secrets,
)
from app.drivers.onu_report import PPPOE_UNREADABLE, parse_pppoe
from app.main import app
from app.repositories import job_repo
from app.schemas.dashboard import DashboardOut
from app.services import dashboard_service
from app.worker import main as worker


# --- Kontrak 1: penanda jendela recent_activity -------------------------------

def _log_row(i: int):
    return SimpleNamespace(id=i)


@pytest.mark.parametrize("n_items,expected_truncated", [(0, False), (10, False), (11, True)])
async def test_dashboard_recent_activity_truncated_marker(monkeypatch, n_items, expected_truncated):
    async def fake_search_logs(db, user, **kwargs):
        assert kwargs["size"] == 11
        assert kwargs["need_total"] is False
        return SimpleNamespace(items=[_log_row(i) for i in range(n_items)])

    async def fake_counts(db, scope):
        return [], 0

    async def fake_list_rows(db, user, onu_counts=None):
        return []

    async def fake_attention(db, scope, by_kind=None):
        return [], 0, {}

    async def fake_count_pending(db, scope):
        return 0

    monkeypatch.setattr(dashboard_service.activity_log_service, "search_logs", fake_search_logs)
    monkeypatch.setattr(dashboard_service.onu_repo, "dashboard_counts_and_pending", fake_counts)
    monkeypatch.setattr(dashboard_service.olt_service, "list_rows", fake_list_rows)
    monkeypatch.setattr(dashboard_service.onu_repo, "attention_onus", fake_attention)
    monkeypatch.setattr(dashboard_service.onu_repo, "count_pending", fake_count_pending)

    db = SimpleNamespace(rollback=AsyncMock(), execute=AsyncMock())
    user = SimpleNamespace(id=1, username="t", full_name="t", role="superadmin", admin_id=None)
    out = await dashboard_service.summary(db, user)
    assert out["recent_activity_truncated"] is expected_truncated
    assert len(out["recent_activity"]) == min(n_items, 10)


def test_dashboard_out_carries_truncated_field_with_safe_default():
    out = DashboardOut(
        olt_by_status={}, onu_by_status={}, onu_by_signal={}, unconfigured=0,
        last_poll_at=None, olts=[], recent_activity=[], attention=[],
        attention_total=0, attention_by_kind={},
    )
    assert out.recent_activity_truncated is False


async def test_configured_filter_over_200_values_is_422_not_silent_truncation():
    from app.core.deps import get_current_user

    async def fake_user():
        return SimpleNamespace(id=1, username="t", full_name="t",
                               role="superadmin", admin_id=None)

    app.dependency_overrides[get_current_user] = fake_user
    try:
        params = [("onu_type", f"type-{i}") for i in range(201)]
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
            r = await c.get("/api/onus", params=params)
    finally:
        app.dependency_overrides.pop(get_current_user, None)
    assert r.status_code == 422


# --- C323-1: jendela zombie WorkerDied ---------------------------------------

class _MarkDb:
    def __init__(self):
        self.statements = []

    async def execute(self, stmt, *a, **k):
        self.statements.append(stmt)
        return SimpleNamespace(rowcount=1, all=lambda: [])

    async def commit(self):
        pass

    async def rollback(self):
        pass

    async def refresh(self, _job):
        pass

    async def flush(self):
        pass


def _job(**kw):
    base = dict(id=3231, job_type="resync_onu", status="running",
                attempts=3, max_attempts=3, onu_id=None, olt_id=7,
                created_by=1, started_at=datetime.now(UTC),
                handler_started_at=datetime.now(UTC),
                device_may_be_touched=False, error_code=None,
                payload={}, first_claimed_at=None)
    base.update(kw)
    return SimpleNamespace(**base)


async def test_mark_failed_timeout_sets_zombie_until_thread_window():
    job = _job()
    before = datetime.now(UTC)
    ok = await job_repo.mark_failed(_MarkDb(), job, "timeout", "JobTimeoutError")
    assert ok is True
    assert job.zombie_until is not None
    assert before + timedelta(seconds=290) <= job.zombie_until \
        <= datetime.now(UTC) + timedelta(seconds=310)


async def test_mark_failed_workerdied_zombie_until_from_handler_start():
    handler_start = datetime.now(UTC) - timedelta(minutes=10)
    job = _job(handler_started_at=handler_start)
    ok = await job_repo.mark_failed(_MarkDb(), job, "died", "WorkerDied")
    assert ok is True
    # Handler zombie hidup sampai batas kerasnya (1800 dtk)
    # plus jendela thread (300 dtk) dari mulai handler,
    # bukan 300 detik dari pencatatan kegagalan.
    assert job.zombie_until == handler_start + timedelta(seconds=2100)


async def test_mark_failed_plain_error_clears_zombie_until():
    job = _job(zombie_until=datetime.now(UTC) + timedelta(minutes=5))
    ok = await job_repo.mark_failed(_MarkDb(), job, "boom", "DriverError")
    assert ok is True
    assert job.zombie_until is None


def test_claim_predicates_carry_zombie_until_and_attempts_guard():
    aged, _young = job_repo._claim_stmts(datetime.now(UTC))
    sql = str(aged.compile(compile_kwargs={"literal_binds": False}))
    assert "zombie_until" in sql
    assert "attempts" in sql and "max_attempts" in sql


async def test_stale_release_requeue_waits_for_zombie_until():
    db = _MarkDb()
    await job_repo.release_stale_locks(db, timedelta(seconds=300))
    sqls = [str(s.compile()) for s in db.statements]
    requeue_sql = [s for s in sqls if "WorkerDied" in s or "zombie_until" in s]
    assert requeue_sql, "stale-release harus menulis zombie_until"
    joined = " ".join(requeue_sql).lower()
    assert "zombie_until" in joined
    assert "greatest" in joined


# --- C323-2: penanda divergensi terminal -------------------------------------

async def test_mark_failed_terminal_prior_touch_marks_divergence(monkeypatch):
    calls = []

    async def fake_effects(db, rows, **kw):
        calls.append((rows, kw))

    monkeypatch.setattr(job_repo, "_mark_exhausted_onu_effects", fake_effects)
    job = _job(onu_id=42, device_may_be_touched=True)
    ok = await job_repo.mark_failed(
        _MarkDb(), job, "profile gone", "NotFoundError",
        mark_onu_divergence=False)
    assert ok is True
    assert job.status == "failed"
    assert calls, "percobaan sebelumnya menyentuh perangkat: penanda wajib lahir"
    assert calls[0][0][0].onu_id == 42


async def test_mark_failed_terminal_untouched_no_divergence(monkeypatch):
    calls = []

    async def fake_effects(db, rows, **kw):
        calls.append(rows)

    monkeypatch.setattr(job_repo, "_mark_exhausted_onu_effects", fake_effects)
    job = _job(onu_id=42, device_may_be_touched=False)
    ok = await job_repo.mark_failed(
        _MarkDb(), job, "profile gone", "NotFoundError",
        mark_onu_divergence=False)
    assert ok is True
    assert not calls


async def test_cancel_claimed_prior_touch_marks_divergence(monkeypatch):
    calls = []

    async def fake_effects(db, rows, **kw):
        calls.append((rows, kw))

    monkeypatch.setattr(job_repo, "_mark_exhausted_onu_effects", fake_effects)
    job = _job(onu_id=42, device_may_be_touched=True)
    ok = await job_repo.cancel_claimed(_MarkDb(), job, "creator demoted")
    assert ok is True
    assert job.status == "cancelled"
    assert calls
    assert calls[0][1]["write_action"] == "onu.write.cancelled_after_attempt"


# --- C323-3: bukti sesi zombie pada penilaian penolakan sesi ------------------

async def test_other_cli_activity_sees_zombie_session(monkeypatch):
    async def no(*a, **k):
        return False

    async def yes(*a, **k):
        return True

    monkeypatch.setattr(job_repo, "exists_other_running_job", no)
    monkeypatch.setattr(worker, "olt_write_lock_held", no)
    monkeypatch.setattr(worker, "cli_read_lock_held", no)
    monkeypatch.setattr(worker, "cli_read_ended_since", no)
    monkeypatch.setattr(job_repo, "exists_cli_job_finished_since", no)
    monkeypatch.setattr(job_repo, "zombie_cli_session_active", yes)
    result = await worker._other_cli_activity(
        object(), 7, 3231, dkey="dev", since=datetime.now(UTC))
    assert result is True


def test_zombie_session_probe_sql_carries_zombie_until():
    import inspect

    src = inspect.getsource(job_repo.zombie_cli_session_active)
    assert "_zombie_until_active" in src
    assert "ZOMBIE_EVIDENCE_ERROR_CODES" in src


# --- C323-4: jangkar penundaan tidak direset siklus recheck -------------------

async def test_recheck_timeout_requeue_keeps_defer_anchor(monkeypatch):
    captured = {}

    async def fake_requeue(db, job, delay, reason, **kw):
        captured.update(kw)
        return True

    job = _job(payload={})

    class _Db:
        async def get(self, _model, _id, populate_existing=False):
            return job

    @asynccontextmanager
    async def fake_session():
        yield _Db()

    monkeypatch.setattr(worker, "_control_session", fake_session)
    monkeypatch.setattr(job_repo, "requeue_unpenalized", fake_requeue)
    await worker._recheck_timeout_requeue(job.id, job.started_at, job.job_type)
    assert captured.get("reset_anchor", False) is False


# --- C323-7: sapuan klaim terisolasi ------------------------------------------

async def test_sweep_isolated_swallows_failure():
    calls = []

    async def boom():
        calls.append(True)
        raise RuntimeError("poison row")

    # Pin keadaan akhir (putaran 334 F): sapuan benar-benar
    # dijalankan sekali dan kegagalannya ditelan.
    assert await job_repo._sweep_isolated(object(), "test", boom) is None
    assert calls == [True]


async def test_claim_next_survives_sweep_failure(monkeypatch):
    async def boom(db):
        raise RuntimeError("poison row")

    monkeypatch.setattr(job_repo, "cancel_pending_for_inactive_olts", boom)
    job = _job(status="pending", attempts=0, max_attempts=3)

    class _Db:
        @asynccontextmanager
        async def begin_nested(self):
            yield

        async def execute(self, stmt, *a, **k):
            return SimpleNamespace(
                scalar_one_or_none=lambda: job, rowcount=0,
                all=lambda: [])

        async def flush(self):
            pass

    claimed = await job_repo.claim_next(_Db(), "worker-test")
    assert claimed is job
    assert claimed.status == "running"
    assert claimed.zombie_until is None


# --- D323-1: parse_pppoe ketat ------------------------------------------------

@pytest.mark.parametrize("text", [
    "pppoe 999 nat enable user cust01 password rahasia1",
    "pppoe 0 nat enable user cust01 password rahasia1",
    "pppoe 2 nat enable user cust01 password rahasia1",
    "pppoe ١ nat enable user cust01 password rahasia1",
    "pppoe 1 nat enable user cust01 password pertama password kedua",
    "pppoe 1 nat enable user cust01 user cust02 password rahasia1",
    "pppoe 1 nat enable user cust01\n!",
])
def test_parse_pppoe_incomplete_or_ambiguous_is_unreadable(text):
    assert parse_pppoe(text) == PPPOE_UNREADABLE


def test_parse_pppoe_valid_line_still_parses():
    assert parse_pppoe(
        "pppoe 1 nat enable user cust01 password rahasia1") == ("cust01", "rahasia1")
    assert parse_pppoe("  ip-host 2 ip 10.0.0.2 mask 255.255.255.0") is None


# --- D323-2: vlan-filter ketat -------------------------------------------------

def test_vlanfilter_ambiguous_line_unresolved():
    running = "  vlan-filter iphost 2 pri 2 vlan 100 vlan 200\n"
    assert onu_report._host_vlan_map(running) == {}


def test_vlanfilter_broken_pri_unresolved():
    running = "  vlan-filter iphost 2 pri2 vlan 100\n"
    assert onu_report._host_vlan_map(running) == {}


def test_vlanfilter_strict_forms_still_parse():
    running = ("  vlan-filter iphost 1 pri 0 vlan 200\n"
               "  vlan-filter iphost 2 priority 2 vlan 100\n"
               "  vlan-filter iphost 3 vlan 300\n")
    assert onu_report._host_vlan_map(running) == {1: 200, 2: 100, 3: 300}


# --- D323-3: titik koma validator ----------------------------------------------

def test_semicolon_rejected_by_ssid_wpa_and_cli_text():
    with pytest.raises(CommandValidationError):
        za.validate_ssid("Rumah;5G")
    with pytest.raises(CommandValidationError):
        za.validate_wpa_key("abcd;efgh")
    with pytest.raises(CommandValidationError):
        za.validate_cli_text("Budi;exit", "ONU Name")
    assert za.validate_ssid("Rumah 5G") == "Rumah 5G"
    assert za.validate_wpa_key("abcd efgh".replace(" ", "x")) == "abcdxefgh"
    assert za.validate_cli_text("Budi Santoso", "ONU Name") == "Budi Santoso"


# --- D323-4: galat tergabung prompt ---------------------------------------------

def test_error_phrase_merged_with_prompt_detected():
    assert is_error_output("ZXAN# Unknown command", ZTE_ERROR_PATTERNS)
    assert is_error_output("ZXAN(config)# Invalid input detected", ZTE_ERROR_PATTERNS)
    assert not is_error_output(
        "ZXAN# description operation failed cafe", ZTE_ERROR_PATTERNS)


def test_block_text_keeps_prompt_merged_error():
    assert onu_report.block_text(
        "ZXAN# %Error 20202: Invalid input detected") == \
        "%Error 20202: Invalid input detected"
    assert onu_report.block_text("ZXAN# show gpon onu state") == \
        "not reported by device"


# --- D323-5: redaksi CamelCase ----------------------------------------------------

@pytest.mark.parametrize("text", [
    "appSecret: hunter2x",
    "wifiKey: abc12345",
    "sharedSecret=hunter2x",
    "dbSecret: hunter2x",
])
def test_redact_camelcase_glued_secret(text):
    out = redact_secrets(text)
    assert "hunter2x" not in out and "abc12345" not in out
    assert "<REDACTED>" in out


def test_redact_camelcase_no_false_positive():
    assert redact_secrets("monkey: banana") == "monkey: banana"
    assert redact_secrets("bypass: jalan") == "bypass: jalan"


# --- D323-6: fase tidak terbaca bukan online ---------------------------------------

_DETAIL_NO_PHASE = "ONU ID: 1\nSerial number: FHTT12345678\n"
_DETAIL_WORKING = "Phase state: working\nSerial number: FHTT12345678\n"
_DETAIL_CONFLICT = "Phase state: working\nPhase state: offline\n"


def _status(detail):
    return onu_report.status_report(
        attenuation="Rx: -22.11 dBm", detail_info=detail,
        ip_host="Host ID: 1\nCurrent IP address: 10.0.0.5\n",
        eth="", vlan="", macs="", running="")


def test_status_report_unknown_phase_not_online():
    for detail in (_DETAIL_NO_PHASE, _DETAIL_CONFLICT):
        out = _status(detail)
        assert "phase state not reported" in out
        assert "10.0.0.5" not in out


def test_status_report_working_phase_online_path():
    out = _status(_DETAIL_WORKING)
    assert "phase state not reported" not in out
    assert "ONU is not online" not in out


# --- D323-7: varbind Null -------------------------------------------------------------

async def test_snmp_get_null_varbind_is_driver_error(monkeypatch):
    from pyasn1.type.univ import Null

    from app.drivers.transport import snmp as snmp_mod

    class _VarBind:
        # ObjectType kawat pysnmp terurai (oid, nilai);
        # konstruksi ObjectType manual ber-Null tidak
        # terinisialisasi penuh, jadi fake ini meniru
        # penguraian kawatnya saja (OID teks bertitik
        # dinilai _oid_tuple jalur teks yang sama).
        def __iter__(self):
            yield "1.3.6.1.2.1.1.3.0"
            yield Null()

    async def fake_get_cmd(engine, auth, target, ctx, obj):
        return None, 0, 0, [_VarBind()]

    monkeypatch.setattr(snmp_mod, "getCmd", fake_get_cmd)
    transport = snmp_mod.SnmpTransport("192.0.2.1", "public")
    with pytest.raises(DriverError, match="Null"):
        await transport.get("1.3.6.1.2.1.1.3.0")


def test_snmp_int_null_object_is_unreadable():
    from app.drivers.zte_c320 import _snmp_int

    class Exploding:
        def __int__(self):
            raise RuntimeError("PyAsn1Error stand-in")

    assert _snmp_int(Exploding()) is None


# --- D323-8: blok WAN offline kosong ---------------------------------------------------

def test_wan_block_offline_invalid_host_ids_show_device_text():
    out = onu_report.wan_block_offline("Host ID: 0\nCurrent IP address: 10.0.0.5\n")
    assert out != ""
    assert "not reported by device" in out or "Host ID" in out
    out2 = onu_report.wan_block_offline("Host ID: 999\nCurrent IP address: 10.0.0.5\n")
    assert out2 != ""


# --- D323-9: community kosong -------------------------------------------------------------

def test_snmp_transport_empty_community_honest_error():
    from app.drivers.transport.snmp import SnmpTransport

    with pytest.raises(DriverError):
        SnmpTransport("192.0.2.1", "")
    with pytest.raises(DriverError):
        SnmpTransport("192.0.2.1", "   ")
    assert SnmpTransport("192.0.2.1", "public").host == "192.0.2.1"
