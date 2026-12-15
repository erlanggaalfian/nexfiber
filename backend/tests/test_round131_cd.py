"""Putaran 131 C/D: token digit raksasa di akuntansi baseinfo,
redaksi debug_log jalur baca, validasi bentuk record rantai
onboarding, bukti keutuhan running-config inventaris/community,
dan scrub before/after log aktivitas di titik simpan.

D131-1 verify_onu_serial mengint() token regex baseinfo secara
   polos: token digit ribuan dari keluaran device rusak
   meledakkan ValueError (batas konversi int Python) alih-alih
   putusan "unverified" yang jujur, dan worker me-retry-nya
   sebagai kesalahan internal. Akuntansi baris kini memakai
   _safe_int yang sama dengan parser posisi.
D131-2 redact_job meredaksi raw_command/raw_output/commands di
   jalur baca for semua pembaca, tetapi is not debug_log
   bersarang (jejak CLI job push VLAN/port): baris lama/jalur
   yang lolos redaksi sumber mengembalikan rahasia lewat kunci
   itu. Kini command/output debug_log diredaksi juga.
C131-1 _load rantai onboarding only memeriksa key/status/
   job_type tahap: tahap tanpa label/job_id or ber-job_id
   not int lolos lalu meledakkan status_payload
   (sync-status 500) dan memajukan rantai tiap tick sampai
   timeout 2 jam (atau selamanya bila run_started_at ikut
   rusak). Validasi kini mencerminkan bentuk _blank; record
   rusak = is not ada record, start_chain bisa memulai segar.
D131-3 fetch_inventory dan baca community menerima
   running-config tanpa terminator "end": potongan di tengah
   stanza terbaca utuh-tanpa-PPPoE/WAN sehingga adopsi bisa
   membersihkan kredensial pelanggan, dan potongan tanpa baris
   snmp-server terbaca "community is not ada" sehingga community
   baru created di atas yang lama. Bukti keutuhan backup
   (_running_config_complete) kini dipakai ketiganya.
D131-4 log_activity meredaksi raw_command/raw_output di titik
   simpan tetapi menyimpan before/after apa adanya: pemanggil
   hari ini menyaring field rahasianya sendiri, tetapi
   pemanggil masa depan yang meneruskan dict mentah akan
   menyimpan kredensial ke activity_logs (ikut backup 365
   hari). Scrub payload yang sama kini diterapkan di titik
   simpan.
"""

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.core.exceptions import DriverError
from app.drivers.zte_c320 import ZteC320Driver
from app.services import job_service, olt_onboarding

NOW = datetime(2026, 12, 7, 13, 40, tzinfo=UTC)
GIANT = "9" * 5000


def _zc_driver() -> ZteC320Driver:
    return ZteC320Driver(
        host="192.0.2.1", cli_username="u", cli_password="<redacted>",
        cli_protocol="telnet", cli_port=23, snmp_community="c",
        snmp_port=161)


class _Cli:
    def __init__(self, replies):
        self.replies = replies
        self.commands: list[str] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False

    async def show(self, command, read_timeout=60):
        self.commands.append(command)
        for key, value in self.replies.items():
            if key in command:
                return value
        return ""

    send_command = show


def _install_cli(driver, replies):
    def open_cli():
        return _Cli(replies)

    driver._open_cli = open_cli  # noqa: SLF001 - test seam


_BASEINFO = (
    "OnuIndex            Type        Mode    AuthInfo                State\n"
    "-------------------------------------------------------------------------------\n"
    "gpon-onu_1/6/1:1    ALL-ONT     sn      SN:ZTEGC1234567       ready\n"
)


# --- D131-1: token digit raksasa tidak meledakkan verify --------------------

@pytest.mark.asyncio
async def test_verify_serial_index_raksasa_unverified():
    driver = _zc_driver()
    _install_cli(driver, {"baseinfo": _BASEINFO.replace(
        "gpon-onu_1/6/1:1", f"gpon-onu_1/6/1:{GIANT}")})
    assert await driver.verify_onu_serial(6, 1, 1, "ZTEGC1234567") == "unverified"


@pytest.mark.asyncio
async def test_verify_serial_slot_raksasa_unverified():
    driver = _zc_driver()
    _install_cli(driver, {"baseinfo": _BASEINFO.replace(
        "gpon-onu_1/6/1:1", f"gpon-onu_1/{GIANT}/1:1")})
    assert await driver.verify_onu_serial(6, 1, 1, "ZTEGC1234567") == "unverified"


@pytest.mark.asyncio
async def test_verify_serial_sah_tetap_ok():
    driver = _zc_driver()
    _install_cli(driver, {"baseinfo": _BASEINFO})
    assert await driver.verify_onu_serial(6, 1, 1, "ZTEGC1234567") == "ok"
    assert await driver.verify_onu_serial(6, 1, 9, "ZTEGC1234567") == "absent"


# --- D131-2: debug_log diredaksi di jalur baca -------------------------------

def _job_with_debug_log():
    return SimpleNamespace(
        id=9, job_type="create_vlan", status="success", priority=100,
        payload={}, olt_id=1, onu_id=None, created_by=3, attempts=1,
        max_attempts=3, created_at=NOW, started_at=NOW, finished_at=NOW,
        duration_ms=5, error_message=None, error_code=None,
        result={"debug_log": {
            "command": "pppoe 1 user pelanggan password rahasia123",
            "output": "snmp-server community rahasia456 ro",
            "success": True}})


@pytest.mark.parametrize("viewer", [
    None,
    SimpleNamespace(role="user"),
    SimpleNamespace(role="admin"),
])
def test_redact_job_debug_log_semua_pembaca(viewer):
    out = job_service.redact_job(_job_with_debug_log(), viewer)
    debug = out.result["debug_log"]
    assert "rahasia123" not in debug["command"]
    assert "rahasia456" not in debug["output"]
    assert "<REDACTED>" in debug["command"]
    assert "<REDACTED>" in debug["output"]
    assert debug["success"] is True


def test_redact_job_debug_log_bersih_tidak_berubah():
    job = _job_with_debug_log()
    job.result = {"debug_log": {"command": "vlan 100", "output": "%Code 0",
                                "success": True}}
    out = job_service.redact_job(job, None)
    assert out.result["debug_log"] == job.result["debug_log"]


# --- C131-1: bentuk record rantai divalidasi penuh ---------------------------

class _SettingDb:
    def __init__(self, row):
        self.row = row

    async def get(self, _model, key):
        return self.row if self.row is not None and self.row.key == key else None


def _record(**overrides):
    record = olt_onboarding._blank(NOW, "test", created_by=7)
    record["state"] = "running"
    record.update(overrides)
    return record


async def _load_of(value):
    from app.models.setting import Setting

    db = _SettingDb(Setting(key="olt_sync:1", value=value))
    return await olt_onboarding._load(db, 1)


@pytest.mark.asyncio
async def test_load_rantai_sah_diterima():
    record = _record()
    assert await _load_of(record) == record


@pytest.mark.asyncio
async def test_load_rantai_tahap_rusak_ditolak():
    variants = []

    rec = _record()
    del rec["stages"][0]["label"]
    variants.append(rec)

    rec = _record()
    rec["stages"][0]["job_id"] = "12"
    variants.append(rec)

    rec = _record()
    rec["stages"][0]["job_id"] = True
    variants.append(rec)

    rec = _record()
    del rec["stages"][0]["job_id"]
    variants.append(rec)

    rec = _record()
    rec["stages"][0]["status"] = "bogus"
    variants.append(rec)

    rec = _record()
    rec["stages"][0]["job_type"] = "sync_olt_metrics"
    variants.append(rec)

    rec = _record()
    rec["stages"][0]["count"] = "3"
    variants.append(rec)

    rec = _record()
    rec["stages"] = rec["stages"] + [dict(rec["stages"][0])]
    variants.append(rec)

    variants.append(_record(state="bogus"))
    variants.append(_record(stages=[]))

    for rusak in variants:
        assert await _load_of(rusak) is None


@pytest.mark.asyncio
async def test_load_rantai_created_by_rusak_dinormalkan():
    loaded = await _load_of(_record(created_by="bukan-int"))
    assert loaded is not None
    assert loaded["created_by"] is None


@pytest.mark.asyncio
async def test_status_payload_record_rusak_tidak_meledak():
    rec = _record()
    del rec["stages"][0]["label"]
    loaded = await _load_of(rec)
    payload = olt_onboarding.status_payload(1, NOW, loaded)
    assert payload["state"] == "pending"
    assert payload["stages"][0]["label"] == "Connection check"


# --- D131-3: running-config tanpa terminator ditolak -------------------------

def test_running_config_complete_terminator():
    from app.drivers.zte_c320 import _running_config_complete

    assert _running_config_complete("hostname OLT\nend\n") is True
    assert _running_config_complete("hostname OLT\ninterface gpon-onu_1/6/1:1\n") is False
    assert _running_config_complete("") is False


@pytest.mark.asyncio
async def test_inventaris_config_terpotong_gagal_jujur():
    driver = _zc_driver()

    async def no_pons():
        return []

    driver.list_pon_ports = no_pons
    _install_cli(driver, {
        "show running-config": "hostname OLT\ninterface gpon-onu_1/6/1:1\n name X\n",
        "show gpon onu state": "OnuIndex Admin State Phase State\n",
        "show vlan summary": "",
    })
    with pytest.raises(DriverError, match="end terminator"):
        await driver.fetch_inventory()


@pytest.mark.asyncio
async def test_inventaris_config_utuh_jalan():
    driver = _zc_driver()

    async def no_pons():
        return []

    driver.list_pon_ports = no_pons
    _install_cli(driver, {
        "show running-config": "hostname OLT\nend\n",
        "show gpon onu state": "OnuIndex Admin State Phase State\n",
        "show vlan summary": "",
    })
    inventory = await driver.fetch_inventory()
    assert inventory.onus == []
    assert inventory.state_total == 0


@pytest.mark.asyncio
async def test_baca_community_config_terpotong_tidak_membuktikan_kosong():
    driver = _zc_driver()
    cli = _Cli({
        "show snmp config": "%Error 20203: Incomplete command\n",
        "include snmp-server community": "%Error 20203: Incomplete command\n",
        "show running-config": "hostname OLT\nsnmp-server view 1.3\n",
    })
    with pytest.raises(DriverError, match="end terminator"):
        await driver._read_snmp_config(cli)  # noqa: SLF001 - test seam


@pytest.mark.asyncio
async def test_baca_community_terbaca_di_potongan_tetap_sah():
    driver = _zc_driver()
    cli = _Cli({
        "show snmp config": "%Error 20203: Incomplete command\n",
        "include snmp-server community": "%Error 20203: Incomplete command\n",
        "show running-config": "snmp-server community baca123 ro\n",
    })
    _config, read_community, _write = await driver._read_snmp_config(cli)  # noqa: SLF001
    assert read_community == "baca123"


@pytest.mark.asyncio
async def test_baca_community_config_utuh_tanpa_community():
    driver = _zc_driver()
    cli = _Cli({
        "show snmp config": "%Error 20203: Incomplete command\n",
        "include snmp-server community": "%Error 20203: Incomplete command\n",
        "show running-config": "hostname OLT\nend\n",
    })
    _config, read_community, write_community = \
        await driver._read_snmp_config(cli)  # noqa: SLF001
    assert read_community is None and write_community is None


# --- D131-4: before/after log aktivitas disensor di titik simpan -------------

class _CaptureDb:
    def __init__(self):
        self.added = []

    def add(self, obj):
        self.added.append(obj)

    async def flush(self):
        return None


@pytest.mark.asyncio
async def test_log_activity_scrub_before_after():
    from app.repositories.activity_log_repo import log_activity

    db = _CaptureDb()
    await log_activity(
        db, action="user.update", entity_type="user", entity_id="7",
        success=True,
        before={"password": "rahasia-lama", "name": "Budi"},
        after={"nested": {"community": "rahasia456"}, "role": "admin",
               "items": [{"path": "WEPKey", "value": "kunci789"}]})
    row = db.added[0]
    assert row.before == {"password": None, "name": "Budi"}
    assert row.after["nested"]["community"] is None
    assert row.after["items"][0]["value"] is None
    assert row.after["role"] == "admin"
    assert "rahasia" not in str(row.before) + str(row.after)


@pytest.mark.asyncio
async def test_log_activity_before_after_bersih_tidak_berubah():
    from app.repositories.activity_log_repo import log_activity

    db = _CaptureDb()
    await log_activity(
        db, action="olt.update", entity_type="olt", entity_id="1",
        success=True, before={"name": "WNG"}, after={"name": "WNG-2"})
    row = db.added[0]
    assert row.before == {"name": "WNG"}
    assert row.after == {"name": "WNG-2"}
