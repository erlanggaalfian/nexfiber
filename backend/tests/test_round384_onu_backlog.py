"""Putaran 384: item 6 antrean test ONU, reboot timeout di pon-onu-mng.

Bukti live 2026-12-12: job reboot 233642 (max_attempts 1) gagal
"CLI transport failed while sending 'reboot': Timeout reading OLT
output — ... the next attempt repeats this idempotent sequence" dan
ONU tidak terbukti reboot. Urutan SmartOLT produksi (zte_c300.py /
zte_c320.py reboot_onu + helper.execute_ssh_commands) mengirim
pon-onu-mng/reboot/exit TANPA configure terminal, send_command
read_timeout=120, tanpa jawaban konfirmasi. Driver kita menyimpang:
configure terminal dulu, timeout baca 30 detik, dan prompt
konfirmasi hanya dikenali bentuk (y/n)/[y/n]/continue? sehingga
prompt bentuk lain membuat pembacaan timeout dan perintah tidak
pernah dieksekusi perangkat.
"""

import re

import pytest

from app.core.exceptions import DriverError
from app.drivers.errors import PROMPT_OR_CONFIRM_RE, has_confirmation_prompt
from app.drivers.zte_c320 import ZteC320Driver

PON = "pon-onu-mng gpon-onu_1/2/6:106"


class FakeCli:
    """Transport palsu prompt-based: keluaran per perintah, catat urutan."""

    def __init__(self, outputs=None, raise_on=None):
        self.outputs = outputs or {}
        self.raise_on = raise_on or {}
        self.sent: list[str] = []
        self.timeouts: dict[str, float] = {}

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def send_command_prompt(self, cmd: str, read_timeout: float = 30) -> str:
        self.sent.append(cmd)
        self.timeouts[cmd] = read_timeout
        if cmd in self.raise_on:
            raise self.raise_on[cmd]
        return self.outputs.get(cmd, f"{cmd}\r\nOLT#")

    async def send_command(self, cmd: str) -> str:
        self.sent.append(cmd)
        if cmd in self.raise_on:
            raise self.raise_on[cmd]
        return self.outputs.get(cmd, f"{cmd}\r\nOLT#")


def _driver(cli: FakeCli) -> ZteC320Driver:
    driver = ZteC320Driver(
        host="10.0.0.1", cli_username="a", cli_password="x",
        cli_protocol="ssh", cli_port=22, snmp_community="public",
        snmp_port=161)
    driver._open_cli = lambda: cli  # type: ignore[method-assign]
    return driver


def test_confirmation_forms_yes_no_dikenali():
    assert has_confirmation_prompt("Are you sure? [yes/no]:")
    assert has_confirmation_prompt("Reboot ONU? (yes/no)")
    assert has_confirmation_prompt("Are you sure? (y/n):")
    assert re.search(PROMPT_OR_CONFIRM_RE,
                     "reboot\r\nAre you sure? [yes/no]:")
    assert re.search(PROMPT_OR_CONFIRM_RE,
                     "reboot\r\nAre you sure? (yes/no)")
    # Echo perintah saja bukan prompt perangkat.
    assert re.search(PROMPT_OR_CONFIRM_RE, "name Budi [yes/no]:") is None


async def test_reboot_masuk_configure_terminal_dulu():
    # Putaran 412, item 6 terbuka lagi: tanpa configure terminal
    # pon-onu-mng ditolak live di TGR C300 (job 238185). Urutan
    # SmartOLT tanpa mode config bukan bukti karena reboot_onu-nya
    # sukses tanpa memeriksa log.
    cli = FakeCli()
    result = await _driver(cli).reboot(2, 6, 106)
    assert result.success is True
    assert cli.sent == ["configure terminal", PON, "reboot", "exit", "exit"]
    # Jawaban reboot ditunggu sampai 120 detik, bukan 30.
    assert cli.timeouts["reboot"] == 120


async def test_reboot_prompt_yes_no_dijawab_yes_konfirmasi_operator():
    cli = FakeCli({
        "reboot": "reboot\r\nAre you sure to reboot ONU? [yes/no]:",
        "yes": "yes\r\nOLT(gpon-onu-mng 1/2/6:106)#",
    })
    result = await _driver(cli).reboot(2, 6, 106)
    assert result.success is True
    assert cli.sent == ["configure terminal", PON, "reboot", "yes", "exit", "exit"]


async def test_reboot_prompt_y_n_dijawab_y():
    cli = FakeCli({
        "reboot": "reboot\r\nAre you sure? (y/n)",
        "y": "y\r\nOLT(gpon-onu-mng 1/2/6:106)#",
    })
    result = await _driver(cli).reboot(2, 6, 106)
    assert result.success is True
    assert cli.sent == ["configure terminal", PON, "reboot", "y", "exit", "exit"]


async def test_reboot_ditolak_perangkat_gagal_jujur_tanpa_yes():
    cli = FakeCli({"reboot": "reboot\r\n%Error 20206: Unrecognized command"})
    result = await _driver(cli).reboot(2, 6, 106)
    assert result.success is False
    assert "yes" not in cli.sent and "y" not in cli.sent


async def test_reboot_konfirmasi_bertahan_sesudah_yes_gagal():
    cli = FakeCli({
        "reboot": "reboot\r\nAre you sure? [yes/no]:",
        "yes": "yes\r\nAre you sure? [yes/no]:",
        "no": "no\r\nOLT(gpon-onu-mng 1/2/6:106)#",
    })
    result = await _driver(cli).reboot(2, 6, 106)
    assert result.success is False
    assert "no" in cli.sent


async def test_reboot_timeout_pesan_jujur_tanpa_janji_attempt_berikutnya():
    cli = FakeCli(raise_on={
        "reboot": DriverError("Timeout reading OLT output")})
    result = await _driver(cli).reboot(2, 6, 106)
    assert result.success is False
    assert result.transient is True
    assert "next attempt" not in result.message
    assert "unknown" in result.message


async def test_send_config_transport_gagal_pesan_tanpa_next_attempt():
    cli = FakeCli(raise_on={
        "no onu 3": DriverError("Timeout reading OLT output")})
    result = await _driver(cli)._send_config(
        cli, ["interface gpon-olt_1/1/1", "no onu 3", "exit"])
    assert result.success is False
    assert "next attempt" not in result.message
    assert "unknown" in result.message


async def test_konfirmasi_non_preconfirmed_yes_no_dibatalkan_no():
    cli = FakeCli({
        "no onu 3": "no onu 3\r\nAre you sure? [yes/no]:",
        "no": "no\r\nOLT(config-if)#",
    })
    result = await _driver(cli)._send_config(
        cli, ["interface gpon-olt_1/1/1", "no onu 3", "exit"])
    assert result.success is False
    assert "no" in cli.sent
    assert "yes" not in cli.sent
    assert "confirmation" in result.message
