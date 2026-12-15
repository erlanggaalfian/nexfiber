"""Putaran 345 backend C/D.

D345-1: SNMP get() melewati baris varbind kosong diam-diam.
Balasan GET berbaris kosong di samping varbind sah diterima
sebagai bacaan utuh, padahal walk GETBULK menolak baris kosong
yang sama sebagai bentuk di luar kontrak pysnmp (putaran 309
D2): agen/proxy rusak yang membuang satu varbind tidak boleh
diklaim menjawab utuh di jalur get.

D345-2: parse_pon_oper_state mengatribusikan "line protocol"
interface berikutnya ke port PON yang ditanyakan. Segmen port
hanya berakhir di header gpon-olt berikutnya, jadi keluaran
bergeser yang memuat seksi uplink/smartgroup sesudah header
PON tanpa klaimnya sendiri terbaca sebagai keadaan oper PON
itu (kelas atribusi putaran 197/200).

D345-3: validate_cli_text tanpa batas panjang. Validator
builder lain semuanya berbatas (token 255, profil 64, SSID
byte); teks bebas raksasa dari payload/baris korup terkirim
sebagai satu perintah CLI raksasa yang dipotong/ditolak
perangkat, terpasang berbeda dari tercatat. Batas 512 =
lebar kolom terlebar pemanggilnya (description ONU).
"""
import asyncio

import pytest

from app.core.exceptions import DriverError
from app.drivers import zte_onu_actions as za
from app.drivers.transport import snmp as snmp_mod
from app.drivers.transport.snmp import SnmpTransport
from app.drivers.zte_c320 import parse_pon_oper_state


class _FakeEngine:
    transportDispatcher = None


def _get_with_var_binds(monkeypatch, var_binds):
    async def fake_get_cmd(*_args, **_kwargs):
        return None, None, None, var_binds

    monkeypatch.setattr(snmp_mod, "getCmd", fake_get_cmd)
    monkeypatch.setattr(snmp_mod, "_make_engine",
                        lambda _ctx: _FakeEngine())
    transport = SnmpTransport("192.0.2.1", "public")
    return asyncio.run(transport.get("1.3.6.1.2.1.1.3.0"))


def test_d345_1_snmp_get_baris_varbind_kosong_ditolak(monkeypatch):
    with pytest.raises(DriverError):
        _get_with_var_binds(
            monkeypatch,
            [[], [("1.3.6.1.2.1.1.3.0", 12345)]])


def test_d345_1_snmp_get_sah_tetap_terbaca(monkeypatch):
    assert _get_with_var_binds(
        monkeypatch, [[("1.3.6.1.2.1.1.3.0", 12345)]]) == 12345


def test_d345_2_oper_interface_lain_bukan_bukti_pon():
    out = ("gpon-olt_1/2/10 is activate\n"
           "xgei_1/3/1 is up, line protocol is up\n")
    assert parse_pon_oper_state(out, 2, 10) is None
    out_smart = ("gpon-olt_1/2/10 is activate\n"
                 "smartgroup1 is up, line protocol is down\n")
    assert parse_pon_oper_state(out_smart, 2, 10) is None


def test_d345_2_oper_pon_sendiri_tetap_terbaca():
    out = ("gpon-olt_1/2/10 is activate,line protocol is down.\n"
           "  The port is activate.\n"
           "xgei_1/3/1 is up, line protocol is up\n")
    assert parse_pon_oper_state(out, 2, 10) == "down"


def test_d345_3_validate_cli_text_berbatas_panjang():
    with pytest.raises(ValueError):
        za.validate_cli_text("x" * 513, "ONU Description")
    assert za.validate_cli_text("x" * 512, "ONU Description") == "x" * 512
    assert za.validate_cli_text("Pelanggan Satu", "ONU Name") \
        == "Pelanggan Satu"
