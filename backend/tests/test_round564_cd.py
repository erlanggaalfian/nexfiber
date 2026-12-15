"""Putaran 564 C/D: hasil job test_connection wajib teredaksi.

Handler meredaksi last_error (putaran 124), tetapi result job yang
disimpan ke job.result dan tampil di UI membawa cli_message,
snmp_message, dan raw_output apa adanya dari driver. Driver ZTE
memang meredaksi raw_output-nya, tetapi pesan galatnya dibangun dari
detail DriverError dan driver lain/fake tidak boleh membocorkan
rahasia lewat jalur ini, pola jaring pengaman debug_log.
"""

from types import SimpleNamespace

from app.worker.handlers import test_connection as run_test_connection


async def _async_value(value):
    return value


async def test_result_test_connection_diredaksi_di_handler():
    check = SimpleNamespace(
        cli_ok=True, snmp_ok=False,
        cli_message="CLI responded",
        snmp_message="SNMP failed: community S3cretComm ditolak",
        raw_output="show version\npassword S3cretPass\ncommunity S3cretComm")
    driver = SimpleNamespace(
        test_connection=lambda: _async_value(check))
    olt = SimpleNamespace(status="unreachable", last_error=None,
                          last_sync_at=None)
    result = await run_test_connection(
        object(), SimpleNamespace(created_by=1), olt, driver)
    assert result["cli_ok"] is True
    assert result["snmp_ok"] is False
    assert "S3cretComm" not in result["snmp_message"]
    assert "S3cretPass" not in result["raw_output"]
    assert "S3cretComm" not in result["raw_output"]
    assert "<REDACTED>" in result["snmp_message"]
    assert "<REDACTED>" in result["raw_output"]
    assert "S3cretComm" not in (olt.last_error or "")


async def test_result_test_connection_bersih_tidak_berubah():
    check = SimpleNamespace(
        cli_ok=True, snmp_ok=True,
        cli_message="CLI responded",
        snmp_message="SNMP responded",
        raw_output="ZXA10 C320 software version V2.1.0")
    driver = SimpleNamespace(
        test_connection=lambda: _async_value(check))
    olt = SimpleNamespace(status="unreachable", last_error=None,
                          last_sync_at=None)
    result = await run_test_connection(
        object(), SimpleNamespace(created_by=1), olt, driver)
    assert result["cli_message"] == "CLI responded"
    assert result["snmp_message"] == "SNMP responded"
    assert result["raw_output"] == "ZXA10 C320 software version V2.1.0"
    assert olt.status == "online"
    assert olt.last_error is None
