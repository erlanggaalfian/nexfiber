"""Putaran 254 C/D: heartbeat worker, enqueue berkala, SNMP, redaksi.

C1: heartbeat Setting worker berjalan di task tersendiri, bukan
langkah loop klaim — delapan klaim berurutan yang masing-masing
menunggu batasnya tidak lagi menunda heartbeat melewati ambang
WORKER_ALIVE 2 menit selagi worker hidup (tangkapan live
2026-12-10 02:33 WIB "Worker down" padahal worker aktif).
C2: refresh locked_at job yang gagal dicoba lagi 10 detik
kemudian, bukan interval penuh 60 detik, supaya DB lambat
beberapa menit tidak membuat job hidup tampak stale
(jurnal 2026-12-10 02:27 WIB refresh job 189446 timeout).
C3: enqueue berkala per OLT sejajar terbatas + batas per OLT —
satu OLT macet tidak menahan seluruh tick melewati interval
60 detiknya (jurnal 02:23/02:25 WIB "maximum number of
running instances reached").
D1: walk SNMP menolak baris/varbind exception ber-OID sebelum
subtree yang diminta sebagai agen rusak, bukan tabel kosong utuh.
D2: redaksi community snmp-server host mengenal opsi inform/vrf.
D3: fragmen wrap 1-2 karakter sesudah nilai teredaksi ikut diredaksi.
D4: _snmp_int menolak Decimal/Fraction pecahan dan string non-kanonis.
D5: sensor payload mengenali akhiran Key/PIN/Pass ber-pemisah
tanda hubung dan CamelCase tak peka huruf.
"""
import asyncio
import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from fractions import Fraction
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.core.exceptions import DriverError
from app.drivers.errors import redact_secrets
from app.drivers.transport.snmp import SnmpTransport
from app.drivers.zte_c320 import _snmp_int, phase_state_to_status
from app.services.job_service import _is_secret_name
from app.worker import main as worker_main
from app.worker import schedules


# ---------------------------------------------------------------- C1

@pytest.mark.asyncio
async def test_heartbeat_task_menulis_berkala_dan_berhenti(monkeypatch):
    writes = []

    async def fake_heartbeat():
        writes.append(time.monotonic())

    monkeypatch.setattr(worker_main, "heartbeat", fake_heartbeat)
    monkeypatch.setattr(worker_main, "HEARTBEAT_INTERVAL_S", 0.02)
    stop = asyncio.Event()
    task = asyncio.create_task(worker_main._heartbeat_task(stop))
    await asyncio.sleep(0.12)
    stop.set()
    await asyncio.wait_for(task, timeout=2)
    assert len(writes) >= 3
    count = len(writes)
    await asyncio.sleep(0.06)
    assert len(writes) == count


@pytest.mark.asyncio
async def test_heartbeat_task_selamat_dari_galat_penulisan(monkeypatch):
    attempts = {"n": 0}

    async def flaky_heartbeat():
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise OSError("db sesaat putus")

    monkeypatch.setattr(worker_main, "heartbeat", flaky_heartbeat)
    monkeypatch.setattr(worker_main, "HEARTBEAT_INTERVAL_S", 0.02)
    stop = asyncio.Event()
    task = asyncio.create_task(worker_main._heartbeat_task(stop))
    await asyncio.sleep(0.12)
    stop.set()
    await asyncio.wait_for(task, timeout=2)
    assert attempts["n"] >= 3


@pytest.mark.asyncio
async def test_heartbeat_tidak_tertahan_loop_klaim_macet(monkeypatch):
    """Loop klaim yang klaimnya selalu menunggu batasnya tidak
    menunda heartbeat: penulisan tetap berkala dari task-nya."""
    writes = []

    async def fake_heartbeat():
        writes.append(time.monotonic())

    async def fake_listen(wake, stop):
        await stop.wait()

    async def fake_release_stale():
        return None

    async def hanging_claim():
        await asyncio.sleep(60)
        return None

    monkeypatch.setattr(worker_main, "heartbeat", fake_heartbeat)
    monkeypatch.setattr(
        worker_main, "_listen_job_notifications", fake_listen)
    monkeypatch.setattr(worker_main, "release_stale", fake_release_stale)
    monkeypatch.setattr(worker_main, "claim_one", hanging_claim)
    monkeypatch.setattr(worker_main, "HEARTBEAT_INTERVAL_S", 0.02)
    monkeypatch.setattr(worker_main, "CLAIM_TIMEOUT_S", 0.2)
    stop = asyncio.Event()
    task = asyncio.create_task(worker_main.run(stop))
    await asyncio.sleep(0.5)
    stop.set()
    await asyncio.wait_for(task, timeout=5)
    assert len(writes) >= 5


@pytest.mark.asyncio
async def test_system_status_worker_alive_dari_heartbeat():
    from app.main import system_status
    from app.models.user import User

    user = User(id=1, username="uji", full_name="Uji",
                password_hash="x", role="superadmin")
    now = datetime.now(UTC)
    for last, expected in (
            (now - timedelta(seconds=30), True),
            (now - timedelta(minutes=3), False),
            (None, False)):
        db = MagicMock()
        result = MagicMock()
        result.one = MagicMock(return_value=(last, 1, 0, now))
        db.execute = AsyncMock(return_value=result)
        out = await system_status(SimpleNamespace(headers={}), user=user, db=db)
        assert out["worker_alive"] is expected
        assert out["worker_heartbeat_at"] == last


# ---------------------------------------------------------------- C2

@pytest.mark.asyncio
async def test_heartbeat_job_retry_cepat_sesudah_gagal(monkeypatch):
    attempts = []

    class FakeSession:
        async def commit(self):
            return None

    class FakeCM:
        async def __aenter__(self):
            return FakeSession()

        async def __aexit__(self, *_exc):
            return None

    async def flaky_refresh(_db, _job_id, started_at=None):
        attempts.append(time.monotonic())
        if len(attempts) < 3:
            raise TimeoutError("refresh melewati batas")

    monkeypatch.setattr(worker_main, "SessionLocal", lambda: FakeCM())
    monkeypatch.setattr(
        worker_main.job_repo, "refresh_lock", flaky_refresh)
    monkeypatch.setattr(worker_main, "JOB_HEARTBEAT_INTERVAL_S", 0.2)
    monkeypatch.setattr(worker_main, "JOB_HEARTBEAT_RETRY_S", 0.01)
    monkeypatch.setattr(
        worker_main, "JOB_HEARTBEAT_REFRESH_TIMEOUT_S", 1.0)
    stop = asyncio.Event()
    task = asyncio.create_task(
        worker_main._heartbeat_loop(7, stop, claim_token=None))
    # Percobaan pertama pada 0,2 dtk; retry 0,01 dtk sesudahnya
    # memberi percobaan ketiga jauh sebelum 0,35 dtk, sedangkan
    # jeda interval penuh lama baru memberi percobaan kedua
    # pada 0,4 dtk.
    await asyncio.sleep(0.35)
    stop.set()
    await asyncio.wait_for(task, timeout=2)
    assert len(attempts) >= 3


# ---------------------------------------------------------------- C3

class _FakeScalars:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return self._rows


class _FakeResult:
    def __init__(self, rows):
        self._rows = rows

    def scalars(self):
        return _FakeScalars(self._rows)


class _FakeDb:
    def __init__(self, olt_ids):
        self._olt_ids = olt_ids

    async def execute(self, _stmt):
        return _FakeResult(self._olt_ids)


class _FakeDbCM:
    def __init__(self, olt_ids):
        self._olt_ids = olt_ids

    async def __aenter__(self):
        return _FakeDb(self._olt_ids)

    async def __aexit__(self, *_exc):
        return None


@pytest.mark.asyncio
async def test_enqueue_berkala_olt_macet_dilewati_tick_ini(monkeypatch):
    enqueued = []

    async def fake_enqueue_one(_job_type, olt_id):
        if olt_id == 2:
            await asyncio.sleep(60)
        enqueued.append(olt_id)
        return True

    monkeypatch.setattr(
        schedules, "SessionLocal", lambda: _FakeDbCM([1, 2, 3]))
    monkeypatch.setattr(schedules, "_enqueue_one", fake_enqueue_one)
    monkeypatch.setattr(schedules, "ENQUEUE_OLT_TIMEOUT_S", 0.1)
    await asyncio.wait_for(
        schedules.enqueue_for_active_olts("sync_onu_status"),
        timeout=3)
    assert sorted(enqueued) == [1, 3]


@pytest.mark.asyncio
async def test_enqueue_berkala_sejajar_bukan_serial(monkeypatch):
    async def slow_enqueue_one(_job_type, _olt_id):
        await asyncio.sleep(0.2)
        return True

    monkeypatch.setattr(
        schedules, "SessionLocal", lambda: _FakeDbCM([1, 2, 3]))
    monkeypatch.setattr(schedules, "_enqueue_one", slow_enqueue_one)
    monkeypatch.setattr(schedules, "ENQUEUE_OLT_TIMEOUT_S", 5.0)
    started = time.monotonic()
    await schedules.enqueue_for_active_olts("sync_onu_status")
    # Serial: 0,6 dtk. Sejajar terbatas: sekitar 0,2 dtk.
    assert time.monotonic() - started < 0.45


@pytest.mark.asyncio
async def test_enqueue_berkala_galat_satu_olt_isolasi(monkeypatch):
    enqueued = []

    async def flaky_enqueue_one(_job_type, olt_id):
        if olt_id == 2:
            raise OSError("db sesaat putus")
        enqueued.append(olt_id)
        return True

    monkeypatch.setattr(
        schedules, "SessionLocal", lambda: _FakeDbCM([1, 2, 3]))
    monkeypatch.setattr(schedules, "_enqueue_one", flaky_enqueue_one)
    await schedules.enqueue_for_active_olts("sync_onu_status")
    assert sorted(enqueued) == [1, 3]


# ---------------------------------------------------------------- D1

class _FakeDispatcher:
    def closeDispatcher(self):  # noqa: N802 - nama API pysnmp
        return None


class _FakeEngine:
    def __init__(self):
        self.transportDispatcher = _FakeDispatcher()  # noqa: N803


def _walk_transport(monkeypatch, rows):
    async def fake_bulk_cmd(*_args, **_kwargs):
        return (None, 0, 0, rows)

    monkeypatch.setattr(
        "app.drivers.transport.snmp.SnmpEngine", _FakeEngine)
    monkeypatch.setattr(
        "app.drivers.transport.snmp.UdpTransportTarget",
        lambda *_a, **_k: None)
    monkeypatch.setattr(
        "app.drivers.transport.snmp.bulkCmd", fake_bulk_cmd)
    return SnmpTransport("10.0.0.1", "public", 161)


@pytest.mark.asyncio
async def test_walk_baris_sebelum_subtree_agen_rusak(monkeypatch):
    t = _walk_transport(
        monkeypatch, [[("1.3.6.1.2.1.1.0", "sebelum")]])
    with pytest.raises(DriverError):
        await t.bulkwalk("1.3.6.1.2.1.1.1")


@pytest.mark.asyncio
async def test_walk_exception_sebelum_subtree_agen_rusak(monkeypatch):
    from pysnmp.hlapi.asyncio import EndOfMibView

    t = _walk_transport(
        monkeypatch, [[("1.3.6.1.2.1.1.0", EndOfMibView())]])
    with pytest.raises(DriverError):
        await t.bulkwalk("1.3.6.1.2.1.1.1")


@pytest.mark.asyncio
async def test_walk_baris_sesudah_subtree_akhir_normal(monkeypatch):
    t = _walk_transport(
        monkeypatch, [[("1.3.6.1.2.1.2.1.0", "sesudah")]])
    assert await t.bulkwalk("1.3.6.1.2.1.1.1") == []


@pytest.mark.asyncio
async def test_walk_baris_dalam_subtree_tetap_terbaca(monkeypatch):
    from pysnmp.hlapi.asyncio import EndOfMibView

    calls = {"n": 0}

    async def fake_bulk_cmd(*_args, **_kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            return (None, 0, 0, [[("1.3.6.1.2.1.1.1.0", "halo")]])
        return (None, 0, 0, [[("1.3.6.1.2.1.1.1.0", EndOfMibView())]])

    monkeypatch.setattr(
        "app.drivers.transport.snmp.SnmpEngine", _FakeEngine)
    monkeypatch.setattr(
        "app.drivers.transport.snmp.UdpTransportTarget",
        lambda *_a, **_k: None)
    monkeypatch.setattr(
        "app.drivers.transport.snmp.bulkCmd", fake_bulk_cmd)
    t = SnmpTransport("10.0.0.1", "public", 161)
    assert await t.bulkwalk("1.3.6.1.2.1.1.1") == [
        ("1.3.6.1.2.1.1.1.0", "halo")]


# ---------------------------------------------------------------- D2/D3

def test_redaksi_snmp_host_inform_dan_vrf():
    assert redact_secrets(
        "snmp-server host 10.0.0.1 inform version 2c public123") == \
        "snmp-server host 10.0.0.1 inform version 2c <REDACTED>"
    assert redact_secrets(
        "snmp-server host 10.0.0.1 vrf mgmt version 2c public123") == \
        "snmp-server host 10.0.0.1 vrf mgmt version 2c <REDACTED>"
    assert redact_secrets(
        "snmp-server host 10.0.0.1 traps version 2c public123") == \
        "snmp-server host 10.0.0.1 traps version 2c <REDACTED>"


def test_redaksi_fragmen_wrap_pendek():
    assert redact_secrets("password abc\nx9") == \
        "password <REDACTED>\n<REDACTED>"
    assert redact_secrets("password abc\nz") == \
        "password <REDACTED>\n<REDACTED>"
    # Baris berikutnya ber-token banyak bukan fragmen wrap.
    assert redact_secrets("password abc\nexit now") == \
        "password <REDACTED>\nexit now"


# ---------------------------------------------------------------- D4

def test_snmp_int_decimal_fraction_pecahan_ditolak():
    assert _snmp_int(Decimal("3.9")) is None
    assert _snmp_int(Decimal("3")) == 3
    assert _snmp_int(Decimal("NaN")) is None
    assert _snmp_int(Fraction(7, 2)) is None
    assert _snmp_int(Fraction(6, 2)) == 3
    assert phase_state_to_status(Decimal("3.9")) == "unknown"
    assert phase_state_to_status(Decimal("3")) == "online"


def test_snmp_int_string_kanonis():
    assert _snmp_int("42") == 42
    assert _snmp_int("-5") == -5
    assert _snmp_int(" 42 ") == 42
    assert _snmp_int("1_000") is None
    assert _snmp_int("+3") is None
    assert _snmp_int("٣") is None
    assert _snmp_int("3.0") is None
    assert _snmp_int(b"3") is None


def test_snmp_int_tipe_pysnmp_tetap_sah():
    from pysnmp.hlapi.asyncio import Counter64, Integer32

    assert _snmp_int(Integer32(3)) == 3
    assert _snmp_int(Counter64(18446744073709551615)) == \
        18446744073709551615
    assert _snmp_int(3.0) == 3
    assert _snmp_int(True) is None


# ---------------------------------------------------------------- D5

def test_sensor_payload_akhiran_berpemisah_dan_camelcase():
    for name in ("api-key", "x-api-key", "FooKEY", "WEPKey",
                 "DevicePIN", "UserPass", "wifi_key", "Key",
                 "PIN", "Pass", "user_pass", "KeyPassphrase",
                 "ConnectionRequestPassword", "apikey",
                 # Segmen utuh tak peka huruf (induk putaran 254).
                 "key", "KEY", "pin", "pass", "WEP.key"):
        assert _is_secret_name(name), name
    for name in ("monkey", "devicepin", "ping", "mapping",
                 "passage", "compass", "hotspot", "session"):
        assert not _is_secret_name(name), name


def test_sensor_payload_scrub_kunci_api_key():
    from app.services.job_service import scrub_payload_secrets

    scrubbed = scrub_payload_secrets(
        {"api-key": "rahasia", "fields": {"ssid": "Rumah"}})
    assert scrubbed["api-key"] is None
    assert scrubbed["fields"]["ssid"] == "Rumah"
