"""Putaran 275 C/D: catch-up purge per jam, gerbang serial laporan
software, redaksi result job di titik tulis.

C275-1: catch-up purge hanya berjalan sekali sesudah boot. Purge cron
03:00/03:30 yang gagal sesaat selagi worker hidup (DB putus sesaat,
deadlock sesudah anggaran retry habis) tidak punya jalan berikutnya
hari itu sampai restart, padahal catch-up backup sudah per jam
sejak putaran 266 C3 dengan alasan yang sama. Catch-up purge
memeriksa bukti "sudah jalan hari ini", jadi jalan per jam murah
dan tidak menggandakan purge yang sudah sukses.

D275-1: fetch_onu_software_report tidak membaca detail-info dan
tidak mengembalikan serial posisi, sehingga _run_diagnostic menilai
verdict "legacy" dan menampilkan equip/capability ONU pengganti di
posisi yang sama sebagai laporan ONU baris DB ini. Laporan Status
dan Running config sudah menutup jendela pertukaran itu lewat
serial detail-info (putaran 104 D1); laporan Software adalah
diagnostik posisi ketiga yang tertinggal. %Error pada detail-info
juga bukan laporan sukses berblok error.

D275-2: mark_success menyimpan result handler apa adanya (hanya
sanitasi bentuk JSON). Redaksi jalur baca redact_job hanya menutup
kunci tingkat atas yang dikenal (raw_command, raw_output, commands,
debug_log.command/output, empat kunci teks), jadi rahasia bersarang
(result.steps[].command, result.nested.password) tersimpan utuh di
DB dan keluar ke semua pembaca JobOut. Redaksi rekursif di titik
tulis menutup semua produsen result; output/running_config job
sensitif manager dipertahankan utuh (keputusan pemilik, digerbang
peran di jalur baca dan di-scrub housekeeping).
"""

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.core.exceptions import DriverError
from app.repositories import job_repo
from app.worker import schedules

NOW = datetime(2026, 12, 10, 8, 0, tzinfo=UTC)
IFACE = "gpon-onu_1/4/1:11"
DETAIL_INFO = (
    "ONU interface: gpon-onu_1/4/1:11\n"
    "Serial number: TESTSN000011\n"
    "Phase state: working\n"
)
EQUIP = (
    "Vendor ID            : ZTEG\n"
    "Version              : V5.3\n"
    "SN                   : TESTSN000011\n"
    "Model                : F660\n"
)
CAPABILITY = "Ethernet UNI number  : 4 (10GE:0 GE:4 FE:0)\n"


# ================================================================ C275-1

@pytest.mark.asyncio
async def test_c275_1_catchup_purge_terdaftar_per_jam():
    scheduler = schedules.start_scheduler({})
    try:
        jobs = [j for j in scheduler.get_jobs()
                if j.func is schedules.catch_up_purges]
        triggers = sorted(type(j.trigger).__name__ for j in jobs)
        assert triggers == ["DateTrigger", "IntervalTrigger"]
        interval = next(j for j in jobs
                        if type(j.trigger).__name__ == "IntervalTrigger")
        assert interval.trigger.interval == timedelta(hours=1)
        assert interval.max_instances == 1
    finally:
        scheduler.shutdown(wait=False)


# ================================================================ D275-1

class _FakeCli:
    def __init__(self, replies: dict[str, str], log: list[str]):
        self._replies, self._log = replies, log

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False

    async def send_command(self, command: str) -> str:
        self._log.append(command)
        return self._replies.get(command, "")

    show = send_command


def _driver(replies: dict[str, str]):
    from app.drivers.zte_c320 import ZteC320Driver

    driver = ZteC320Driver(
        host="127.0.0.1", cli_username="u", cli_password="x",
        cli_protocol="ssh", cli_port=22, snmp_community="c",
        snmp_port=161,
    )
    log: list[str] = []
    driver._open_cli = lambda: _FakeCli(replies, log)  # noqa: SLF001
    return driver, log


@pytest.mark.asyncio
async def test_d275_1_software_report_membawa_serial_posisi():
    replies = {
        f"show gpon onu detail-info {IFACE}": DETAIL_INFO,
        f"show gpon remote-onu equip {IFACE}": EQUIP,
        f"show gpon remote-onu capability {IFACE}": CAPABILITY,
    }
    driver, log = _driver(replies)
    report = await driver.fetch_onu_software_report(4, 1, 11)
    assert report.serial_number == "TESTSN000011"
    assert log == list(replies)
    assert "Model                : F660" in report.output


@pytest.mark.asyncio
async def test_d275_1_software_report_detail_error_gagal_jujur():
    replies = {
        f"show gpon onu detail-info {IFACE}":
            "%Error 20202: Invalid input detected",
        f"show gpon remote-onu equip {IFACE}": EQUIP,
        f"show gpon remote-onu capability {IFACE}": CAPABILITY,
    }
    driver, _log = _driver(replies)
    with pytest.raises(DriverError):
        await driver.fetch_onu_software_report(4, 1, 11)


@pytest.mark.asyncio
async def test_d275_1_serial_pengganti_ditolak_verdict():
    from app.services import onu_service

    replies = {
        f"show gpon onu detail-info {IFACE}":
            DETAIL_INFO.replace("TESTSN000011", "OTHERSN000099"),
        f"show gpon remote-onu equip {IFACE}": EQUIP,
        f"show gpon remote-onu capability {IFACE}": CAPABILITY,
    }
    driver, _log = _driver(replies)
    report = await driver.fetch_onu_software_report(4, 1, 11)
    onu = SimpleNamespace(serial_number="TESTSN000011")
    with pytest.raises(DriverError):
        onu_service._position_serial_verdict(report.serial_number, onu)


# ================================================================ D275-2

class _MarkDb:
    def __init__(self):
        self.values = {}

    async def execute(self, stmt, *_a, **_kw):
        for column, value in stmt._values.items():
            self.values[column.key] = getattr(value, "value", value)
        return SimpleNamespace(rowcount=1)

    async def commit(self):
        pass

    async def rollback(self):
        pass


def _mark_job(job_type="read_onu_status"):
    return SimpleNamespace(
        id=275, job_type=job_type, status="running", started_at=NOW,
        attempts=1, result=None, finished_at=None, duration_ms=None,
        error_message="lama", error_code="Lama", locked_at=None,
        locked_by=None)


_SECRET = "SECRET-NOT-REAL-275"


@pytest.mark.asyncio
async def test_d275_2_result_bersarang_tersensor_di_titik_tulis():
    db = _MarkDb()
    result = {
        "steps": [{"command": f"pppoe 1 nat enable user a password {_SECRET}"}],
        "password": _SECRET,
        "nested": {"api_key": _SECRET, "note": f"token={_SECRET}"},
        "output": f"baris perangkat password {_SECRET}",
        "ok": 2,
    }
    assert await job_repo.mark_success(db, _mark_job(), result) is True
    stored = db.values["result"]
    assert _SECRET not in json.dumps(stored)
    assert stored["password"] is None
    assert stored["nested"]["api_key"] is None
    assert stored["ok"] == 2


@pytest.mark.asyncio
async def test_d275_2_output_sensitif_manager_tetap_utuh():
    db = _MarkDb()
    running = f"pon-onu-mng\n pppoe 1 nat enable user a password {_SECRET}\n"
    result = {
        "output": running,
        "running_config": running,
        "raw_command": f"pppoe 1 nat enable user a password {_SECRET}",
    }
    job = _mark_job("read_onu_running_config")
    assert await job_repo.mark_success(db, job, result) is True
    stored = db.values["result"]
    # Permukaan manager khusus (output/running_config) utuh seperti
    # keputusan pemilik; kunci lain tetap tersensor di titik tulis.
    assert stored["output"] == running
    assert stored["running_config"] == running
    assert _SECRET not in stored["raw_command"]
