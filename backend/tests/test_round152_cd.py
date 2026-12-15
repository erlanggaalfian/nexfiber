"""Putaran 152 area C/D: cacat kebenaran/keandalan berikutnya.

D152-1: redact_secrets membocorkan kata after kata pertama pada
Value rahasia terkuotasi yang kutip penutupnya hilang (keluaran
device terpotong cap transport, or potongan [:200] di titik
pesan galat driver yang memotong sebelum meredaksi). Pola nilai
'"[^"]*"' menuntut kutip penutup; tanpa penutup, alternatif \\S+
only meredaksi '"frasa' dan kata berikutnya ('rahasia') lolos ke
error_message job, raw_output, dan log aktivitas. Titik galat
driver dan fault GenieACS juga memotong teks sebelum meredaksi,
persis urutan yang _bounded_raw log aktivitas larang.

C152-1: _json_safe_result is not menjamin hasilnya aman JSON.
Int raksasa (>4300 digit) lolos apa adanya sehingga json.dumps
hasil sanitasi tetap meledak ValueError di flush mark_success;
kunci dict int raksasa meledak ValueError di str(k); objek yang
__str__-nya meledak meneruskan RuntimeError keluar sanitasi.
Ketiganya mengubah job yang sudah sukses di device menjadi
gagal + retry (tulis bisa teraplikasi dua kali), persis kelas
yang penjaga putaran 140/146 ada for mencegah. _scrub_value
jalur baca punya celah int raksasa yang sama.

D152-2: expect_prompt_delay (delay_factor netmiko) tidak
divalidasi di transport SSH/Telnet, pasangan timeout yang sudah
divalidasi require_timeout (putaran 143 D3). Value NaN/negatif/
teks/raksasa meledak di dalam thread netmiko sebagai galat
mentah yang lolos wrap_command_error dan isolasi fase
DriverError, or membuat pembacaan timing menunggu tanpa
makna. Validasi wajib sebelum thread jalan, sesi is not disentuh.
"""

import asyncio
import json
import math

import pytest

from app.core.exceptions import DriverError
from app.drivers.errors import redact_secrets
from app.drivers.transport.ssh import SshTransport
from app.drivers.transport.telnet import TelnetTransport
from app.drivers.zte_c320 import _raise_on_cli_error
from app.repositories.job_repo import _json_safe_result
from app.services.job_service import _scrub_value


# --- D152-1: kutip penutup hilang tidak boleh membocorkan frasa -----------

@pytest.mark.parametrize("text", [
    'password "frasa rahasia',
    "snmp-server community 'frasa rahasia",
    'password 7 "frasa rahasia',
    'PSK: "frasa rahasia',
    r'\"password\": \"frasa rahasia',
    'auth md5 "frasa rahasia',
    'x' * 170 + ' password "frasa rahasia panjang"',
])
def test_redaksi_kutip_tak_tertutup_tidak_bocor(text):
    out = redact_secrets(text)
    assert "rahasia" not in out
    assert "frasa" not in out


def test_redaksi_potong_dulu_tetap_tidak_bocor():
    # Urutan lama titik galat driver: potong 200 lalu redaksi.
    text = "x" * 170 + ' password "frasa rahasia panjang"'
    out = redact_secrets(text[:200])
    assert "rahasia" not in out
    assert "frasa" not in out


def test_redaksi_kutip_tertutup_tetap_utuh():
    out = redact_secrets('password "frasa rahasia" sesudah')
    assert "rahasia" not in out
    assert "sesudah" in out
    assert redact_secrets('description "cafe rahasia"') == \
        'description "cafe rahasia"'
    # Baris berikutnya sesudah kutip tak tertutup tidak ikut terhapus.
    out = redact_secrets('password "frasa rahasia\nbaris lain')
    assert "rahasia" not in out
    assert "baris lain" in out


def test_galat_cli_tidak_membocorkan_frasa_terpotong():
    output = "%Error 20202: " + "x" * 170 + \
        ' password "frasa rahasia panjang"'
    with pytest.raises(DriverError) as excinfo:
        _raise_on_cli_error("show gpon onu state", output)
    assert "rahasia" not in str(excinfo.value)
    assert "frasa" not in str(excinfo.value)


# --- C152-1: sanitasi result wajib menghasilkan JSON yang sah -------------

def _dumpsable(value) -> bool:
    try:
        json.dumps(value, allow_nan=False)
        return True
    except (TypeError, ValueError, RecursionError):
        return False


def test_result_int_raksasa_tersanitasi():
    result = _json_safe_result({"x": 10 ** 5000})
    assert _dumpsable(result)
    assert result == {"x": None}


def test_result_kunci_int_raksasa_tersanitasi():
    result = _json_safe_result({10 ** 5000: 1})
    assert _dumpsable(result)


def test_result_objek_str_meledak_tersanitasi():
    class Bad:
        def __str__(self):
            raise RuntimeError("boom")

    result = _json_safe_result({"x": Bad()})
    assert _dumpsable(result)
    assert result == {"x": None}


def test_result_int_raksasa_bersarang_tersanitasi():
    result = _json_safe_result({"a": [1, 10 ** 5000, "ok"]})
    assert _dumpsable(result)
    assert result == {"a": [1, None, "ok"]}


def test_result_sah_tidak_berubah():
    clean = {"a": 1, "b": "x", "c": [1.5, True, None], "d": {"e": 2}}
    assert _json_safe_result(clean) == clean


def test_scrub_int_raksasa_tersanitasi():
    scrubbed = _scrub_value({"x": 10 ** 5000, "password": "abc"})
    assert _dumpsable(scrubbed)
    assert scrubbed == {"x": None, "password": None}


# --- D152-2: delay_factor divalidasi sebelum thread jalan ------------------

class _FakeConn:
    def __init__(self):
        self.calls = []

    def send_command_timing(self, command, **kwargs):
        self.calls.append((command, kwargs))
        return "keluaran\r\nOLT#"


@pytest.mark.parametrize("delay", [
    math.nan, math.inf, -1.0, 0, "1.0", None, True, 10_000.0,
])
def test_delay_tidak_sah_ditolak_sebelum_thread(delay):
    transport = SshTransport("host", "user", "pass")
    conn = _FakeConn()
    transport._conn = conn
    with pytest.raises(DriverError):
        asyncio.run(transport.send_command(
            "show version", expect_prompt_delay=delay))
    assert conn.calls == []
    assert transport._broken is False


def test_delay_tidak_sah_telnet_ditolak():
    transport = TelnetTransport("host", "user", "pass")
    conn = _FakeConn()
    transport._conn = conn
    with pytest.raises(DriverError):
        asyncio.run(transport.send_command(
            "show version", expect_prompt_delay=math.nan))
    assert conn.calls == []
    assert transport._broken is False


def test_delay_sah_tetap_jalan():
    transport = SshTransport("host", "user", "pass")
    conn = _FakeConn()
    transport._conn = conn
    out = asyncio.run(transport.send_command(
        "show version", expect_prompt_delay=1.0))
    assert out == "keluaran\nOLT#"
    assert conn.calls[0][1]["delay_factor"] == 1.0
