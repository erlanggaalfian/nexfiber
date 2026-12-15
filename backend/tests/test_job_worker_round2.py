"""Putaran kedua area c (job/worker) + d (integrasi device) 2026-12-03 16:30:

- fencing penyelesaian job: eksekusi zombie (sudah di-requeue stale-release
  dan diklaim ulang) is not boleh menimpa klaim baru;
- stale-release mencakup job running dengan locked_at NULL;
- enqueue menolak tipe job tak dikenal dan batas prioritas/percobaan;
- registri handler persis sama dengan enum job_type (drift = job antre
  yang is not pernah bisa jalan / gagal 500 saat enqueue);
- redaksi rahasia menutup Value terkuotasi dan bentuk "secret 5 <hash>";
- skema master menolak nama spasi-saja dan memvalidasi gateway/CIDR/NTP;
- sinkron status is not menandai offline massal dari walk parsial dan
  melewati sampel berstatus di luar enum tanpa menggagalkan siklus.
"""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app.core.exceptions import ValidationAppError
from app.drivers.errors import redact_secrets
from app.drivers.types import OnuStatusSample
from app.models.job import JobType
from app.repositories import job_repo
from app.services import job_service, sync_service
from app.worker import main as worker
from app.worker.handlers import HANDLERS


# --- fencing penyelesaian job ------------------------------------------------

class _FencingDb:
    """Fake sesi: UPDATE job only mengenai baris bila syarat klaim
    (status running + started_at token) cocok dengan baris saat ini."""

    def __init__(self, row):
        self.row = row
        self.commits = 0
        self.rollbacks = 0

    async def execute(self, stmt):
        params = stmt.compile().params
        token = next((v for k, v in params.items()
                      if k.startswith("started_at") and isinstance(v, datetime)), None)
        if self.row.status != "running" or self.row.started_at != token:
            return SimpleNamespace(rowcount=0)
        for column, value in stmt._values.items():
            setattr(self.row, column.key, getattr(value, "value", value))
        return SimpleNamespace(rowcount=1)

    async def commit(self):
        self.commits += 1

    async def rollback(self):
        self.rollbacks += 1


def _job_row(started_at):
    return SimpleNamespace(
        id=5, status="running", attempts=1, max_attempts=3,
        started_at=started_at, finished_at=None, duration_ms=None,
        error_message=None, error_code=None, locked_at=started_at,
        locked_by="w", run_after=None, result=None)


async def test_zombie_success_does_not_clobber_new_claim():
    claim_a = datetime.now(UTC)
    claim_b = claim_a + timedelta(minutes=20)
    row = _job_row(claim_b)  # klaim baru sudah berjalan
    db = _FencingDb(row)
    zombie_job = _job_row(claim_a)
    ok = await job_repo.mark_success(db, zombie_job, {"ok": True}, started_at=claim_a)
    assert ok is False
    assert db.rollbacks == 1 and db.commits == 0
    assert row.status == "running" and row.result is None  # klaim baru utuh


async def test_zombie_failure_and_requeue_are_fenced():
    claim_a = datetime.now(UTC)
    claim_b = claim_a + timedelta(minutes=20)
    row = _job_row(claim_b)
    db = _FencingDb(row)
    zombie_job = _job_row(claim_a)
    assert await job_repo.mark_failed(db, zombie_job, "failed", "DriverError",
                                      started_at=claim_a) is False
    assert await job_repo.requeue_unpenalized(db, zombie_job, timedelta(seconds=5),
                                              "antre", started_at=claim_a) is False
    assert row.status == "running" and row.attempts == 1


async def test_current_claim_completes_normally():
    claim = datetime.now(UTC)
    row = _job_row(claim)
    db = _FencingDb(row)
    job = _job_row(claim)
    assert await job_repo.mark_success(db, job, {"ok": True}, started_at=claim) is True
    assert row.status == "success" and db.commits == 1


async def test_stale_release_covers_null_locked_at():
    """Statement stale-release must be memakai coalesce(locked_at, started_at):
    `locked_at < cutoff` saja is not pernah mengenai baris NULL."""
    captured = []

    class _Db:
        async def execute(self, stmt):
            from sqlalchemy.dialects import postgresql

            captured.append(str(stmt.compile(
                dialect=postgresql.dialect(),
                compile_kwargs={"literal_binds": True})))
            return SimpleNamespace(rowcount=0)

        async def commit(self):
            pass

    await job_repo.release_stale_locks(_Db(), timedelta(minutes=15))
    assert captured and all("coalesce" in sql for sql in captured)


# --- enqueue + registri handler ----------------------------------------------

async def test_enqueue_rejects_unknown_job_type_and_bad_bounds():
    class _Db:
        pass

    with pytest.raises(ValidationAppError):
        await job_service.enqueue(_Db(), "job_ngawur", olt_id=1)
    with pytest.raises(ValidationAppError):
        await job_service.enqueue(_Db(), "sync_onu_status", olt_id=1, priority=40000)
    with pytest.raises(ValidationAppError):
        await job_service.enqueue(_Db(), "sync_onu_status", olt_id=1, max_attempts=99)


def test_handlers_match_job_type_enum_exactly():
    assert set(HANDLERS) == set(JobType.enums)
    assert worker.WRITE_CLI_JOBS <= set(JobType.enums)
    assert worker.SNMP_ONLY_JOBS <= set(JobType.enums)
    assert not (worker.WRITE_CLI_JOBS & worker.SNMP_ONLY_JOBS)


# --- redaksi rahasia -----------------------------------------------------------

def test_redaction_covers_quoted_and_typed_secrets():
    assert redact_secrets('password "frasa rahasia saya"') == "password <REDACTED>"
    assert redact_secrets("secret 5 $1$garam$hashpanjang") == "secret <REDACTED>"
    assert redact_secrets("community: rahasia123") == "community <REDACTED>"
    assert redact_secrets("wpa2-psk encrypt aes key kunciwifi") == \
        "wpa2-psk encrypt aes key <REDACTED>"
    # "key default" bukan rahasia: tetap terbaca.
    assert redact_secrets("key default") == "key default"


# --- skema master ---------------------------------------------------------------

def test_master_names_reject_blank_and_control_chars():
    from app.schemas.master_data import OnuTypeCreate, ZoneCreate
    from app.schemas.speed_profile import SpeedProfileCreate
    from app.schemas.vlan import VlanCreate

    for make in (lambda: ZoneCreate(name="   "),
                 lambda: OnuTypeCreate(name="\t "),
                 lambda: SpeedProfileCreate(name=" ", direction="download", speed_kbps=1000),
                 lambda: VlanCreate(vlan_id=10, name="  "),
                 lambda: ZoneCreate(name="Zone\nBaru")):
        with pytest.raises(ValidationError):
            make()
    assert ZoneCreate(name="  Zone A  ").name == "Zone A"
    assert ZoneCreate(name="Zone", external_id="   ").external_id is None


def test_network_master_validation():
    from app.schemas.network_masters import IpPoolIn, VoipProfileIn
    from app.schemas.olt_settings import OltSettingsUpdate

    with pytest.raises(ValidationError):
        IpPoolIn(name="P", cidr="10.0.0.0/24", gateway="bukan-ip")
    with pytest.raises(ValidationError):
        IpPoolIn(name="P", cidr="x" * 65)
    with pytest.raises(ValidationError):
        VoipProfileIn(name="V", sip_server="sip server")
    voip = VoipProfileIn(name="V", sip_server="sip.example.id",
                         codecs=["G.711", "G.711", "G.729"])
    assert voip.codecs == ["G.711", "G.729"]
    with pytest.raises(ValidationError):
        OltSettingsUpdate(snmp_version="3")  # transport hanya 1/2c
    with pytest.raises(ValidationError):
        OltSettingsUpdate(host="not ip")
    upd = OltSettingsUpdate(ntp_servers=[" pool.ntp.org ", "pool.ntp.org"])
    assert upd.ntp_servers == ["pool.ntp.org"]


# --- shutdown: stream SSE menutup saat proses berhenti -------------------------

async def test_sse_stream_closes_on_shutdown_request(monkeypatch):
    """Regresi insiden deploy 2026-12-03: uvicorn menggantung menunggu
    koneksi SSE. Stream must be berakhir sendiri after request_shutdown."""
    async def no_changes(since, scope):
        return []

    # Seam berubah 1940: stream membaca kunci lewat _changed_keys.
    monkeypatch.setattr(job_service, "_changed_keys", no_changes)
    job_service._shutdown_requested.clear()
    try:
        stream = job_service.stream_job_events(scope=None)
        first = await stream.__anext__()
        assert first.startswith(":")  # ping tick pertama
        job_service.request_shutdown()
        with pytest.raises(StopAsyncIteration):
            await stream.__anext__()
    finally:
        job_service._shutdown_requested.clear()


# --- sinkron status: walk parsial & status tak dikenal -------------------------

def _onu(id_, index, status):
    return SimpleNamespace(
        id=id_, onu_index=index, status=status,
        rx_power_dbm=-20.0, tx_power_dbm=2.0, olt_rx_power_dbm=-21.0,
        temperature_c=40.0, voltage_v=3.3, bias_current_ma=10.0,
        last_down_at=None, last_down_reason=None, last_seen_at=None)


class _StatusDb:
    def __init__(self, rows):
        self.rows = rows
        self.added = []

    async def execute(self, stmt):
        text = str(stmt)
        if "JOIN onus" in text:
            return iter(self.rows)
        if "FROM pon_ports" in text:
            return iter([(1, 1, 9)])
        return SimpleNamespace(rowcount=1)

    def add(self, obj):
        self.added.append(obj)


class _Driver:
    def __init__(self, samples):
        self._samples = samples

    async def fetch_onu_status(self):
        return self._samples


async def test_partial_walk_does_not_mass_mark_offline():
    onus = [_onu(i, i, "online") for i in range(1, 61)]
    db = _StatusDb([(1, 1, o) for o in onus])
    olt = SimpleNamespace(id=31, status=None, last_sync_at=None, last_error=None)
    # Walk parsial: hanya 5 than 60 ONUs online yang terlaporkan.
    samples = [OnuStatusSample(slot=1, port=1, onu_id=i, status="online")
               for i in range(1, 6)]
    out = await sync_service.sync_onu_status(db, olt, _Driver(samples))
    assert out["absent_marked_offline"] == 0
    assert out["absent_skipped_mass"] == 55
    assert all(o.status == "online" for o in onus)


async def test_invalid_status_sample_skipped_not_fatal():
    seen = _onu(1, 1, "online")
    weird = _onu(2, 2, "online")
    db = _StatusDb([(1, 1, seen), (1, 1, weird)])
    olt = SimpleNamespace(id=31, status=None, last_sync_at=None, last_error=None)
    samples = [OnuStatusSample(slot=1, port=1, onu_id=1, status="online"),
               OnuStatusSample(slot=1, port=1, onu_id=2, status="status_ngawur")]
    out = await sync_service.sync_onu_status(db, olt, _Driver(samples))
    assert out["invalid_status_samples"] == 1
    # Device melaporkan ONU 2 (statusnya saja tak terbaca): tidak ditandai absent.
    assert weird.status == "online" and weird.last_down_reason is None
    assert out["absent_marked_offline"] == 0
