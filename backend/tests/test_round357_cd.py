"""Putaran 357 C/D: newline penutup menembus regex token driver `$`.

Regex `^...$` yang dinilai dengan `.match()` menerima nilai sah
ditambah "\\n" karena `$` cocok juga sebelum newline penutup
(kelas putaran 353 di lapisan service, tertinggal di builder
driver). Nilai mentah ber-newline itu diinterpolasi apa adanya
ke perintah CLI (`snmp-server community roComm\\n view ...`
menjadi dua baris perintah di device) atau dikembalikan sebagai
token sah (nama UNI, tipe ONU yang mengalir ke perintah
authorize), bukan bentuk yang divalidasi.
"""

import pytest

from app.drivers.errors import CommandValidationError
from app.drivers.zte_c320 import _bounded_onu_type, build_snmp_community_commands
from app.drivers.zte_onu_actions import validate_uni


def test_community_trailing_newline_rejected():
    with pytest.raises(CommandValidationError):
        build_snmp_community_commands("roComm\n", "rwComm", None)
    with pytest.raises(CommandValidationError):
        build_snmp_community_commands("roComm", "rwComm\n", None)


def test_view_trailing_newline_not_interpolated():
    # View tak sah jatuh ke allview + perintah view dibuat,
    # bukan view ber-newline yang terinterpolasi mentah.
    cmds = build_snmp_community_commands("roComm", "rwComm", "allview\n")
    assert cmds == [
        "snmp-server view allview 1.3 included",
        "snmp-server community roComm view allview ro",
        "snmp-server community rwComm view allview rw",
    ]
    assert all("\n" not in cmd for cmd in cmds)


def test_validate_uni_trailing_newline_rejected():
    with pytest.raises(CommandValidationError):
        validate_uni("eth_0/1\n")


def test_bounded_onu_type_trailing_newline_unreadable():
    assert _bounded_onu_type("F660\n") is None


def test_valid_tokens_unchanged():
    assert build_snmp_community_commands("roComm", "rwComm", "AllView") == [
        "snmp-server community roComm view AllView ro",
        "snmp-server community rwComm view AllView rw",
    ]
    assert validate_uni("eth_0/1") == "eth_0/1"
    assert _bounded_onu_type("HG8145V5") == "HG8145V5"
