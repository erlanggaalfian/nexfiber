"""Putaran 473 (rotasi C/D): prompt config dinilai dari substring.

_leave_config mengulang `exit` selama keluaran exit memuat
substring "(config" di mana pun, dan cabang configure-terminal
yang ditolak menganggap sesi sudah di mode config dari
substring yang sama. Keluaran telat perintah sebelumnya bisa
memuat teks "(config" (mis. echo description pelanggan) selagi
prompt penutupnya sudah prompt exec: exit tambahan terkirim di
prompt exec dan menurunkan sesi ke mode user/logout, lalu
`write` persist atau urutan _send_config berikutnya pada sesi
yang sama berjalan di mode yang salah. Sebaliknya configure
terminal yang ditolak dengan teks "(config" pada baris galat
tetapi prompt exec diteruskan seolah sudah masuk config,
sehingga perintah config terkirim di prompt exec.

Prompt config yang sah adalah prompt penutup keluaran
("OLT(config)#", "OLT(config-if)#"), pola jangkar baris
penutup yang sama dengan prompt konfirmasi putaran 430.
"""

import pytest

from app.drivers.zte_c320 import ZteC320Driver


def _driver():
    return ZteC320Driver(
        host="192.0.2.1", cli_username="u", cli_password="p",
        cli_protocol="ssh", cli_port=22, snmp_community="c",
        snmp_port=161)


class _FakeCli:
    """CLI palsu jalur prompt: keluaran per perintah, exit berantre."""

    def __init__(self, outputs, exit_outputs):
        self.outputs = outputs
        self.exit_outputs = list(exit_outputs)
        self.sent = []

    async def send_command_prompt(self, command):
        self.sent.append(command)
        if command == "exit" and self.exit_outputs:
            return self.exit_outputs.pop(0)
        return self.outputs.get(command, "OLT(config)#")

    async def send_command(self, command):
        self.sent.append(command)
        return self.outputs.get(command, "OLT#")

    async def show(self, command, read_timeout=60, expect_string=None):
        self.sent.append(command)
        return self.outputs.get(
            command, "Writing configuration into flash....[OK]\nOLT#")


@pytest.mark.asyncio
async def test_exit_tidak_diulang_karena_teks_config_di_keluaran_telat():
    # Keluaran exit pertama: echo telat description memuat
    # "(config", tetapi prompt penutupnya sudah exec. Satu
    # exit cukup; exit kedua di prompt exec menurunkan sesi.
    cli = _FakeCli(
        {"configure terminal": "OLT(config)#",
         "tcont 1 profile P": "OLT(config)#"},
        exit_outputs=[
            "description cafe (config wifi)\nOLT#",
            "OLT#",
        ])
    result = await _driver()._send_config(
        cli, ["tcont 1 profile P"], persist=True)
    assert result.success is True
    assert cli.sent.count("exit") == 1
    assert cli.sent[-1] == "write"


@pytest.mark.asyncio
async def test_configure_terminal_ditolak_prompt_exec_tidak_diteruskan():
    # configure terminal ditolak dan prompt penutupnya exec:
    # teks "(config" pada baris galat bukan bukti sesi sudah
    # di mode config, perintah config tidak boleh terkirim.
    cli = _FakeCli(
        {"configure terminal":
         "%Error 20200: not in (config) mode\nOLT#",
         "tcont 1 profile P": "OLT#"},
        exit_outputs=["OLT#"])
    result = await _driver()._send_config(
        cli, ["tcont 1 profile P"], persist=False)
    assert result.success is False
    assert "tcont 1 profile P" not in cli.sent


@pytest.mark.asyncio
async def test_exit_bertingkat_sampai_prompt_exec_tetap_jalan():
    # Kontrol: submode bertingkat tetap di-exit sampai exec.
    cli = _FakeCli(
        {"configure terminal": "OLT(config)#",
         "tcont 1 profile P": "OLT(config-if)#"},
        exit_outputs=["OLT(config-if)#", "OLT(config)#", "OLT#"])
    result = await _driver()._send_config(
        cli, ["tcont 1 profile P"], persist=True)
    assert result.success is True
    assert cli.sent.count("exit") == 3
    assert cli.sent[-1] == "write"


@pytest.mark.asyncio
async def test_configure_terminal_sudah_config_tetap_diteruskan():
    # Kontrol C300: configure terminal ditolak %Error 20200
    # karena sesi sudah di config (prompt penutup config):
    # urutan tetap jalan.
    cli = _FakeCli(
        {"configure terminal":
         "%Error 20200: invalid input\nOLT(config)#",
         "tcont 1 profile P": "OLT(config)#"},
        exit_outputs=["OLT#"])
    result = await _driver()._send_config(
        cli, ["tcont 1 profile P"], persist=False)
    assert result.success is True
    assert "tcont 1 profile P" in cli.sent
