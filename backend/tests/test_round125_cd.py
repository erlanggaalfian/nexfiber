"""Putaran 125 C/D: penolakan `write` karena penulisan lain masih
berjalan (%Code 30) adalah keadaan sibuk sesaat, not penolakan
deterministik.

Bukti produksi TGR (OLT 1159, C300) 2026-12-07: job save_olt_config
145411 percobaan pertama gagal "did not complete" (read timeout 90 dtk,
write device still running di sisi device), percobaan kedua
27 seconds kemudian dijawab device:

    write
    %Code 30: Writing is on, please wait for a moment
    GPON-MAMURA#

Klasifikasi lama: is_error_output cocok "%code" -> "rejected" ->
transient=False -> CommandRejectedError permanen, job gagal final
padahal write percobaan pertama selesai sesudahnya dan percobaan
berikutnya akan sukses (job 145833 pola sama berakhir sukses pada
percobaan kedua). Write TGR terukur 42-91 seconds per job sukses,
jadi batas baca 90 seconds _run_write berada persis di tepi dan
memicu rantai timeout -> sibuk -> gagal permanen itu.
"""

import pytest

from app.core.exceptions import CommandRejectedError, DriverError
from app.drivers.errors import is_write_busy_output, result_error
from app.drivers.zte_c320 import ZteC320Driver

# Keluaran nyata activity_logs 5600 (job 145411, OLT 1159).
WRITE_BUSY = ("write\n%Code 30: Writing is on, please wait for a moment\n"
              "GPON-MAMURA#")
WRITE_OK = ("write\nBackuping old configuration into flash...\n"
            "Collecting configuration into memory..........\n"
            "Writing configuration into flash........[OK]\nGPON-MAMURA#")


def _driver() -> ZteC320Driver:
    return ZteC320Driver(
        host="10.0.0.1", cli_username="a", cli_password="b",
        cli_protocol="ssh", cli_port=22,
        snmp_community="public", snmp_port=161)


class _WriteCli:
    """CLI palsu show() menunggu-prompt seperti transport nyata."""

    def __init__(self, write_out=WRITE_OK, raise_on_write=False):
        self.write_out = write_out
        self.raise_on_write = raise_on_write
        self.sent: list[str] = []
        self.show_kwargs: list[dict] = []

    async def show(self, command: str, read_timeout: float = 60,
                   expect_string=None) -> str:
        self.sent.append(command)
        self.show_kwargs.append(
            {"read_timeout": read_timeout, "expect_string": expect_string})
        if self.raise_on_write:
            raise TimeoutError("read timeout")
        return self.write_out

    async def send_command(self, command: str) -> str:
        self.sent.append(command)
        return ""

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return None


# --- D125-1: deteksi sibuk hanya dari baris galat device ---

def test_write_busy_terdeteksi_dari_keluaran_nyata():
    assert is_write_busy_output(WRITE_BUSY) is True


def test_write_busy_bukan_galat_lain():
    assert is_write_busy_output("%Error 20206: Unrecognized command") is False
    assert is_write_busy_output(WRITE_OK) is False
    assert is_write_busy_output("") is False


def test_write_busy_frasa_di_teks_bebas_bukan_sibuk():
    # Echo perintah/deskripsi pelanggan yang memuat frasa yang sama
    # di tengah baris bukan pernyataan sibuk device.
    assert is_write_busy_output(
        "description writing is on cafe\nGPON-MAMURA#") is False


# --- C125-1: save_config sibuk = gagal sesaat yang di-retry ---

async def test_save_config_sibuk_transient_bukan_ditolak(monkeypatch):
    driver = _driver()
    cli = _WriteCli(WRITE_BUSY)
    monkeypatch.setattr(driver, "_open_cli", lambda: cli)
    result = await driver.save_config()
    assert result.success is False
    assert result.transient is True
    assert "still running" in result.message
    assert "rejected" not in result.message


async def test_save_config_sibuk_menjadi_driver_error_bukan_permanen(monkeypatch):
    """result_error: sibuk must be DriverError biasa (worker retry
    dengan backoff), not CommandRejectedError permanen."""
    driver = _driver()
    cli = _WriteCli(WRITE_BUSY)
    monkeypatch.setattr(driver, "_open_cli", lambda: cli)
    result = await driver.save_config()
    err = result_error(result, "'write' failed")
    assert isinstance(err, DriverError)
    assert not isinstance(err, CommandRejectedError)


async def test_save_config_ditolak_sungguhan_tetap_permanen(monkeypatch):
    driver = _driver()
    cli = _WriteCli("%Error 20206: Unrecognized command")
    monkeypatch.setattr(driver, "_open_cli", lambda: cli)
    result = await driver.save_config()
    assert result.success is False
    assert result.transient is False
    assert "rejected" in result.message
    assert isinstance(result_error(result, "x"), CommandRejectedError)


async def test_save_config_tidak_selesai_tetap_transient(monkeypatch):
    driver = _driver()
    cli = _WriteCli(raise_on_write=True)
    monkeypatch.setattr(driver, "_open_cli", lambda: cli)
    result = await driver.save_config()
    assert result.success is False
    assert result.transient is True


# --- C125-2: jalur persist lain ikut transient saat sibuk ---

async def test_persist_running_sibuk_transient(monkeypatch):
    driver = _driver()
    cli = _WriteCli(WRITE_BUSY)
    result = await driver._persist_running(cli, "prior", "already matches")
    assert result.success is False
    assert result.transient is True
    assert "still running" in result.message
    assert "NOT been saved" in result.message


async def test_send_config_persist_sibuk_transient(monkeypatch):
    driver = _driver()
    cli = _WriteCli(WRITE_BUSY)
    monkeypatch.setattr(driver, "_open_cli", lambda: cli)
    result = await driver.create_vlan(4094, "uji")
    assert result.success is False
    assert result.transient is True
    assert "still running" in result.message


# --- C125-3: batas baca write tidak lagi di tepi durasi TGR ---

async def test_run_write_batas_baca_di_atas_durasi_tgr(monkeypatch):
    """Write sukses TGR terukur sampai 91 seconds per job; batas baca
    90 seconds memicu timeout on write yang sebenarnya sehat."""
    driver = _driver()
    cli = _WriteCli()
    monkeypatch.setattr(driver, "_open_cli", lambda: cli)
    result = await driver.save_config()
    assert result.success is True
    assert cli.show_kwargs
    assert cli.show_kwargs[0]["read_timeout"] >= 150
