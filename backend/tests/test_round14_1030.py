"""Putaran 14 (jalan 10:30): cap penundaan job, kegagalan deterministik
permanen, enqueue wajib OLT, frasa galat berjangkar, penanda potong,
_meters overflow, serial SNMP, duplikat state, password PPPoE, dan
transport rusak after timeout."""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from app.core.exceptions import ConflictError, DriverError, ValidationAppError
from app.drivers.errors import ZTE_ERROR_PATTERNS, is_absence_output, is_error_output
from app.drivers.onu_report import PPPOE_UNREADABLE, parse_pppoe
from app.drivers.transport.output import TRUNCATION_MARKER, cap_output
from app.drivers.zte_c320 import (
    _decode_onu_serial,
    _meters,
    _parse_onu_state,
    _raise_on_cli_error,
    _state_row_lines,
)
from app.worker import main as worker_main


class _Job:
    def __init__(self, age_minutes: float):
        self.id = 1
        self.olt_id = 8
        self.created_at = datetime.now(UTC) - timedelta(minutes=age_minutes)


class _NoProgressDb:
    async def scalar(self, _stmt):
        return None


async def test_defer_expired_melewati_batas_30_menit():
    # Putaran 20: tenggat berbasis progres queue; tanpa job sekelas
    # yang selesai, umur job tetap menentukan seperti putaran 14.
    db = _NoProgressDb()
    assert await worker_main._defer_expired(db, _Job(31), worker_main.WRITE_CLI_JOBS) is True
    assert await worker_main._defer_expired(db, _Job(5), worker_main.WRITE_CLI_JOBS) is False
    assert await worker_main._defer_expired(db, _Job(0), worker_main.WRITE_CLI_JOBS) is False


def test_conflict_error_permanen():
    assert ConflictError in worker_main.PERMANENT_ERRORS


def test_heartbeat_dan_stale_putaran14():
    assert worker_main.JOB_HEARTBEAT_INTERVAL_S == 60
    assert worker_main.STALE_AFTER == timedelta(minutes=5)


@pytest.mark.asyncio
async def test_enqueue_tanpa_olt_ditolak():
    from app.services import job_service

    with pytest.raises(ValidationAppError):
        await job_service.enqueue(None, "sync_onu_status")


def test_frasa_galat_tidak_menembak_teks_bebas():
    running = "interface gpon-onu_1/2/1:1\n description pelanggan operation failed kemarin\n!"
    assert is_error_output(running, ZTE_ERROR_PATTERNS) is False
    assert is_error_output("description already exist cafe", ZTE_ERROR_PATTERNS) is False
    assert is_error_output("%Error 20202: Invalid input detected", ZTE_ERROR_PATTERNS) is True
    assert is_error_output("% Invalid input detected", ZTE_ERROR_PATTERNS) is True
    assert is_error_output("Unknown command", ZTE_ERROR_PATTERNS) is True
    assert is_error_output("%Error: profile already exist", ZTE_ERROR_PATTERNS) is True


def test_absence_berjangkar_baris_galat():
    assert is_absence_output("%Code 63953-GPONRM : Flow does not exist.") is True
    assert is_absence_output("description rumah not found kemarin") is False


def test_penanda_potong_menggagalkan_baca():
    out = cap_output("x" * 8_000_001)
    assert TRUNCATION_MARKER in out
    with pytest.raises(DriverError):
        _raise_on_cli_error("show gpon onu state", out)


def test_meters_token_km_raksasa_none_bukan_overflow():
    assert _meters("1" + "0" * 307 + " km") is None
    assert _meters("1.83(km)") == 1830


def test_serial_snmp_vendor_digit_ditolak():
    assert _decode_onu_serial(bytes.fromhex("1234C19C447C")) is None
    assert _decode_onu_serial(bytes.fromhex("5A544547C19C447C")) == "ZTEGC19C447C"


def test_state_duplikat_bertentangan_tidak_ter_resolve():
    out = (
        "1/2/1:1 enable sn working\n"
        "1/2/1:1 enable sn los\n"
        "1/2/1:2 enable sn working\n"
        "1/2/1:2 enable sn working\n"
    )
    states = _parse_onu_state(out)
    keys = {(s.slot, s.port, s.onu_id) for s in states}
    assert (2, 1, 2) in keys
    assert (2, 1, 1) not in keys
    # Selisih baris device vs hasil parse menandai unresolved.
    assert _state_row_lines(out) - len(states) >= 1


def test_password_pppoe_raksasa_tidak_terbaca():
    running = "pppoe 1 nat enable user pelanggan1 password " + "x" * 5000
    assert parse_pppoe(running) == PPPOE_UNREADABLE
    ok = "pppoe 1 nat enable user pelanggan1 password rahasia123"
    assert parse_pppoe(ok) == ("pelanggan1", "rahasia123")


class _SlowConn:
    def __init__(self):
        import threading

        self.calls = 0
        self.disconnected = False
        self.finished = threading.Event()

    def send_command_timing(self, command, **kwargs):
        import time

        self.calls += 1
        time.sleep(0.5)
        self.finished.set()
        return "selesai"

    def disconnect(self):
        self.disconnected = True


@pytest.mark.asyncio
async def test_transport_rusak_sesudah_timeout():
    from app.drivers.transport.ssh import SshTransport

    transport = SshTransport("10.0.0.1", "u", "p")
    conn = _SlowConn()
    transport._conn = conn
    with pytest.raises(DriverError):
        await transport.send_command("show version", timeout_s=0.05)
    assert transport._conn is None
    assert transport._broken is True
    with pytest.raises(DriverError):
        await transport.send_command("show version", timeout_s=1)
    # Tunggu thread perintah lambat benar-benar selesai lewat
    # event-nya, bukan sleep tetap 0,6 detik (putaran 237 F,
    # pola putaran 234): sleep tetap tidak menilai apa pun
    # sesudahnya dan di mesin terbebani thread 0,5 detik bisa
    # belum selesai saat tes berakhir. Sesudah thread selesai,
    # sesi wajib tetap teracuni dan koneksi lamanya terputus:
    # penyelesaian telat tidak boleh menghidupkan sesi lagi.
    deadline = asyncio.get_running_loop().time() + 5.0
    while not conn.finished.is_set() \
            and asyncio.get_running_loop().time() < deadline:
        await asyncio.sleep(0.02)
    assert conn.finished.is_set()
    assert transport._conn is None
    assert transport._broken is True
    assert conn.disconnected is True
