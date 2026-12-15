"""Putaran 161 area C (job/worker) dan D (integrasi device).

C161-1: job tulis yang habis percobaan lewat _fail biasa
(mark_failed terminal) is not menerima penanda divergensi ONU
yang diterima jalur stale-release: timeout di tengah urutan CLI
sesudah sebagian perintah teraplikasi meninggalkan baris DB
success ber-last_sync_at lama seolah device sama dengan DB,
dan sinkron inventaris is not membaca metode TR-069/IP manajemen
sehingga divergensinya bertahan diam-diam. mark_failed kini
menerapkan _mark_exhausted_onu_effects yang sama on penutupan
terminal bila worker menyatakan handler sudah berjalan dan
kegagalannya not validasi pra-device.

D161-1: genErr SNMP (code 5) adalah agen gagal memproses
permintaan di bawah beban (bukti live 24 jam: 2 genErr di antara
23 timeout walk OID Rx ONU), not penolakan deterministik.
Putaran walk genErr memakai anggaran retry yang sama dengan
putaran timeout (repetisi menurun), dan pesan galat walk/get
menyebut error-index varbind penyebabnya.

D161-2: asyncio.gather meneruskan pengecualian pertama tetapi
task saudara tetap berjalan di latar: walk SNMP saudara terus
membebani agen yang baru saja gagal, memegang engine/socket
sampai batas walk-nya, dan pengecualiannya is not pernah diambil.
gather_cancel_on_error membatalkan saudara on kegagalan
pertama dan dipakai semua gather walk SNMP.

D161-3: _running_config_complete menerima baris "end" di mana
pun: keluaran terpotong after baris "end" lain di tengah
konfigurasi tetap terbaca utuh. Terminator kini wajib baris isi
terakhir (prompt penutup sesudahnya dilewati).
"""

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.core.exceptions import (
    DriverError,
    JobTimeoutError,
    NotSupportedError,
    ValidationAppError,
)
from app.drivers import zte_c320
from app.drivers.transport import snmp as snmp_module
from app.drivers.transport.snmp import SnmpTransport

# Simbol baru diakses lewat modul di dalam tes supaya bukti
# kode lama gagal per tes (AttributeError), bukan galat koleksi.
from app.repositories import job_repo
from app.worker import main as worker

NOW = datetime(2026, 12, 8, 8, 0, tzinfo=UTC)


# --- C161-1: penanda divergensi pada kegagalan terminal ----------------------

class _MarkDb:
    """Sesi palsu penanda akhir: UPDATE diterapkan ke objek job,
    statement Onu dan baris activity log ditangkap for dinilai."""

    def __init__(self, job):
        self._job = job
        self.statements = []
        self.added = []

    async def execute(self, stmt):
        self.statements.append(stmt)
        return SimpleNamespace(rowcount=1)

    def add(self, obj):
        self.added.append(obj)

    async def commit(self):
        pass

    async def rollback(self):
        pass

    async def refresh(self, _job):
        pass

    async def flush(self):
        pass

    def onu_update_params(self):
        """Params UPDATE tabel onus terakhir (penanda divergensi)."""
        for stmt in reversed(self.statements):
            if getattr(stmt, "table", None) is not None \
                    and stmt.table.name == "onus":
                return stmt.compile().params
        return None


def _job(job_type="tr069_push", attempts=3, max_attempts=3, onu_id=161):
    return SimpleNamespace(
        id=1611, job_type=job_type, status="running",
        attempts=attempts, max_attempts=max_attempts, onu_id=onu_id,
        olt_id=7, created_by=3, started_at=NOW)


@pytest.mark.asyncio
async def test_mark_failed_terminal_menandai_divergensi_tulis():
    job = _job()
    db = _MarkDb(job)
    ok = await job_repo.mark_failed(
        db, job, "Timeout reading OLT output", "DriverError",
        mark_onu_divergence=True)
    assert ok is True
    assert job.status == "failed"
    params = db.onu_update_params()
    assert params is not None
    assert params["last_sync_at"] is None
    logs = [o for o in db.added
            if getattr(o, "action", None) == "onu.write.failed_terminal"]
    assert len(logs) == 1
    assert logs[0].after["needs_sync"] is True
    assert logs[0].after["job_type"] == "tr069_push"


@pytest.mark.asyncio
async def test_mark_failed_tanpa_flag_tidak_menandai():
    job = _job()
    db = _MarkDb(job)
    ok = await job_repo.mark_failed(
        db, job, "Timeout reading OLT output", "DriverError")
    assert ok is True
    assert job.status == "failed"
    assert db.onu_update_params() is None
    assert db.added == []


@pytest.mark.asyncio
async def test_mark_failed_retry_belum_terminal_tidak_menandai():
    job = _job(attempts=1, max_attempts=3)
    db = _MarkDb(job)
    ok = await job_repo.mark_failed(
        db, job, "Timeout reading OLT output", "DriverError",
        mark_onu_divergence=True)
    assert ok is True
    assert job.status == "pending"
    assert db.onu_update_params() is None
    assert db.added == []


@pytest.mark.asyncio
async def test_mark_failed_terminal_replace_menandai_failed():
    job = _job(job_type="replace_onu")
    db = _MarkDb(job)
    ok = await job_repo.mark_failed(
        db, job, "Timeout reading OLT output", "DriverError",
        mark_onu_divergence=True)
    assert ok is True
    params = db.onu_update_params()
    assert params is not None
    assert params["config_state"] == "failed"
    assert params["last_sync_at"] is None


def test_divergence_marker_applies_gerbang():
    # Handler berjalan + kegagalan device/batas keras: layak.
    assert worker._divergence_marker_applies(
        DriverError("timed out"), True) is True
    assert worker._divergence_marker_applies(
        JobTimeoutError("batas"), True) is True
    # Handler belum berjalan (penundaan pra-handler): tidak.
    assert worker._divergence_marker_applies(
        DriverError("timed out"), False) is False
    # Validasi pra-device dan 501: device belum disentuh.
    assert worker._divergence_marker_applies(
        ValidationAppError("payload"), True) is False
    assert worker._divergence_marker_applies(
        NotSupportedError("501"), True) is False


# --- D161-1: genErr SNMP -----------------------------------------------------

def test_is_gen_err_dan_error_detail():
    _is_gen_err = snmp_module._is_gen_err
    _error_detail = snmp_module._error_detail
    assert _is_gen_err(5) is True
    assert _is_gen_err("genErr") is True
    assert _is_gen_err(2) is False
    assert _is_gen_err(None) is False
    assert _error_detail(None, "genErr", 3) == "genErr (error-index 3)"
    assert _error_detail(None, "genErr", 0) == "genErr"
    assert _error_detail("No SNMP response", None, None) == "No SNMP response"


class _FakeBulkCmd:
    """bulkCmd palsu: genErr on panggilan pertama, halaman sah
    (varbind exception penutup) sesudahnya."""

    def __init__(self, failures):
        self.failures = failures
        self.calls = 0
        self.repetitions = []

    async def __call__(self, engine, auth, target, ctx, non_rep,
                       max_rep, obj, lexicographicMode=False):
        self.calls += 1
        self.repetitions.append(max_rep)
        if self.calls <= self.failures:
            return None, 5, 1, []
        return None, None, None, [[("1.3.6.1.4.1.3902.1.1.1",
                                    _EndOfMib())]]


class _EndOfMib:
    pass


_EndOfMib.__name__ = "EndOfMibView"


@pytest.mark.asyncio
async def test_walk_generr_di_retry_dengan_repetisi_menurun(monkeypatch):
    fake = _FakeBulkCmd(failures=2)
    monkeypatch.setattr(snmp_module, "bulkCmd", fake)
    monkeypatch.setattr(
        SnmpTransport, "_target", lambda self: object())
    transport = SnmpTransport("192.0.2.1", "public")
    rows = await transport.bulkwalk("1.3.6.1.4.1.3902.1.1")
    assert rows == []
    assert fake.calls == 3
    assert fake.repetitions[0] == snmp_module.MAX_REPETITIONS
    assert fake.repetitions[1] < fake.repetitions[0]
    assert fake.repetitions[2] < fake.repetitions[1]


@pytest.mark.asyncio
async def test_walk_generr_menetap_gagal_jujur_ber_error_index(monkeypatch):
    fake = _FakeBulkCmd(failures=99)
    monkeypatch.setattr(snmp_module, "bulkCmd", fake)
    monkeypatch.setattr(
        SnmpTransport, "_target", lambda self: object())
    transport = SnmpTransport("192.0.2.1", "public")
    with pytest.raises(DriverError) as excinfo:
        await transport.bulkwalk("1.3.6.1.4.1.3902.1.1")
    assert fake.calls == 1 + snmp_module.ROUND_TIMEOUT_RETRIES
    assert "error-index 1" in str(excinfo.value)


# --- D161-2: gather membatalkan saudara --------------------------------------

@pytest.mark.asyncio
async def test_gather_cancel_on_error_membatalkan_saudara():
    cancelled = asyncio.Event()

    async def boom():
        await asyncio.sleep(0.01)
        raise DriverError("walk gagal")

    async def slow():
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    with pytest.raises(DriverError, match="walk gagal"):
        await snmp_module.gather_cancel_on_error(boom(), slow())
    assert cancelled.is_set()


@pytest.mark.asyncio
async def test_gather_cancel_on_error_sukses_menjaga_urutan():
    async def value(n):
        await asyncio.sleep(0.01 * (3 - n))
        return n

    assert await snmp_module.gather_cancel_on_error(
        value(1), value(2), value(3)) == [1, 2, 3]
    assert await snmp_module.gather_cancel_on_error() == []


@pytest.mark.asyncio
async def test_gather_cancel_on_error_pembatalan_pemanggil():
    cancelled = asyncio.Event()

    async def slow():
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    task = asyncio.create_task(snmp_module.gather_cancel_on_error(slow()))
    await asyncio.sleep(0.02)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert cancelled.is_set()


# --- D161-3: terminator running-config baris isi terakhir --------------------

def test_running_config_complete_terminator_terakhir():
    complete = zte_c320._running_config_complete
    assert complete("hostname OLT\nend\n") is True
    assert complete("hostname OLT\nend\nOLT#\n") is True
    assert complete("hostname OLT\nend\nOLT_C300_SBI_01#") is True
    # "end" di tengah (teks banner) lalu stanza lain: terpotong.
    assert complete(
        "banner motd\nend\ninterface gpon-onu_1/6/1:1\n name X\n") is False
    assert complete(
        "hostname OLT\ninterface gpon-onu_1/6/1:1\n name X\n") is False
    assert complete("") is False
    fixture = open(
        "tests/fixtures/cli/zte_show_running_config_inventory.txt",
        encoding="utf-8").read()
    assert complete(fixture) is True
