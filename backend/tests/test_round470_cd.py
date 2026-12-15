"""Putaran 470 (rotasi C/D).

Pernyataan ketiadaan bersubjek tanpa % ("Flow does not exist.",
"Vlan 100 not found") dinilai is_absence_output sejak 299 D1,
tetapi tidak pernah dinilai is_error_output, berbeda dari
pasangannya "already exists" bersubjek yang ditutup 303 D1.
Akibatnya dua arah sekaligus:

- Perintah non-absent_ok yang ditolak perangkat dengan bentuk
  itu terbaca sukses palsu dan urutan config lanjut di atas
  keadaan yang tidak dibuat perintah itu.
- Probe uplink yang mensyaratkan is_error AND is_absence
  (probe_port/probe_extra/probe_groups) menilai port/kartu
  yang absen sebagai "unreadable", sehingga penemuan uplink
  dibatalkan jujur padahal perangkat sudah menjawab targetnya
  tidak ada.

Perintah absent_ok tetap harus ditoleransi: cabang absent_ok
_send_config menilai is_error lebih dulu, lalu is_absence.
"""

import pytest

from app.drivers.errors import (
    ZTE_ERROR_PATTERNS,
    is_absence_output,
    is_error_output,
)


def test_subject_absence_is_rejection():
    for out in (
        "Flow does not exist.",
        "The entry does not exist.",
        "Vlan 100 not found",
        "gpon-onu_1/2/3:4 does not exist.",
        "ZXAN# Flow does not exist.",
        "OLT(gpon-onu-mng 1/2/3:46)# Vlan 100 not found",
    ):
        assert is_absence_output(out) is True, out
        assert is_error_output(out, ZTE_ERROR_PATTERNS) is True, out


def test_subject_absence_echoes_stay_clean():
    for out in (
        "description Flow does not exist",
        "name Vlan 100 not found",
        "description cafe not found yesterday",
        "Flow does not exist in the plan notes for tomorrow",
        "onu 5 type HG8145V5 sn ZTEGC1234567",
    ):
        assert is_error_output(out, ZTE_ERROR_PATTERNS) is False, out


class _QueueCli:
    def __init__(self, outputs):
        self.outputs = {k: list(v) for k, v in outputs.items()}
        self.sent = []

    async def send_command_prompt(self, command):
        self.sent.append(command)
        queue = self.outputs.get(command)
        if queue:
            return queue.pop(0)
        return "OLT(config)#"

    async def send_command(self, command):
        return await self.send_command_prompt(command)


def _driver():
    from app.drivers.zte_c320 import ZteC320Driver

    return ZteC320Driver(
        host="192.0.2.1", cli_username="u", cli_password="p",
        cli_protocol="ssh", cli_port=22, snmp_community="c",
        snmp_port=161)


@pytest.mark.asyncio
async def test_non_absent_command_subject_absence_fails():
    cli = _QueueCli({
        "configure terminal": ["OLT(config)#"],
        "flow 1 pri 0 vlan 100": ["Flow does not exist.\nOLT(config)#"],
        "exit": ["OLT#"],
    })
    result = await _driver()._send_config(
        cli, ["flow 1 pri 0 vlan 100", "gemport 1 flow 1"],
        persist=False)
    assert result.success is False
    assert "gemport 1 flow 1" not in cli.sent


@pytest.mark.asyncio
async def test_absent_ok_command_subject_absence_tolerated():
    cli = _QueueCli({
        "configure terminal": ["OLT(config)#"],
        "no flow 1": ["Flow does not exist.\nOLT(config)#"],
        "exit": ["OLT#"],
    })
    result = await _driver()._send_config(
        cli, ["no flow 1"], persist=False,
        absent_ok=frozenset({"no flow 1"}))
    assert result.success is True
