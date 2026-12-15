"""Putaran 137 area C (job/worker) dan D (integrasi device).

C137-1: gerbang payload enqueue menerima float NaN/Infinity karena
json.dumps bawaan Python menulisnya sebagai token NaN/Infinity yang
not JSON sah; kolom JSONB Postgres menolaknya di flush sebagai
galat DB 500, not 422 pintu masuk seperti payload tak
ter-serialisasi lain (kelas C134-1).

C137-2: backoff_delay menghitung 30 * 2**(attempts-1) tanpa jepitan;
baris warisan/suntingan manual ber-max_attempts raksasa membuat
mark_failed meledak OverflowError, pencatatan kegagalan gagal di
jalur utama dan cadangan, job tertinggal running lalu di-requeue
stale-release dan handler tulisnya berjalan lagi tanpa batas.

D137-1: get_device dan _task_fault GenieACS menerima baris pertama
balasan query _id tanpa memverifikasi _id-nya (pola yang sama sudah
dijaga _task, _task_still_pending, dan SNMP get): NBI/proxy rusak
yang mengabaikan query membuat panel dan aksi ACS membaca device
pelanggan lain, dan fault task lain menutup job ini dengan kode
fault yang not miliknya.

D137-2: _send_config dengan daftar perintah kosong dan persist=True
mengaku sukses tanpa pernah mengirim write; kontrak persist-nya
adalah langkah write after perintah, dan jalur tanpa selisih yang
melewati write adalah celah putaran 101 (startup kosong hilang saat
OLT reboot padahal DB mengaku sukses).

D137-3: sensor rahasia terstruktur is not mengenal passwd dan segmen
berakhiran Pass, dan redaksi teks is not mengenal PIN, padahal
redaksi teks sudah mengenal passwd/pass dan sensor terstruktur
sudah mengenal segmen PIN (putaran 110): item generik TR-069
berpath Passwd/UserPass dan teks device ber-PIN lolos ke JobOut
non-manager dan bertahan di DB.
"""

import math

import httpx
import pytest

from app.core.exceptions import ValidationAppError
from app.drivers.errors import redact_secrets
from app.drivers.zte_c320 import ZteC320Driver
from app.repositories.job_repo import backoff_delay
from app.services import genieacs_service as acs
from app.services.job_service import _validate_enqueue, scrub_payload_secrets

# --- C137-1: NaN/Infinity bukan JSON sah untuk JSONB -------------------------

@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf])
def test_payload_float_non_finite_ditolak_422(bad):
    with pytest.raises(ValidationAppError):
        _validate_enqueue("sync_onu_status", 1, 100, 3, {"x": bad})


def test_payload_non_finite_bersarang_ditolak_422():
    with pytest.raises(ValidationAppError):
        _validate_enqueue("sync_onu_status", 1, 100, 3,
                          {"items": [{"value": math.nan}]})


def test_payload_finite_tetap_lolos():
    assert _validate_enqueue(
        "sync_onu_status", 1, 100, 3, {"x": 1.5, "y": [1, "a"]}) == 3


# --- C137-2: backoff tidak meledak pada attempts warisan raksasa -------------

def test_backoff_attempts_raksasa_tidak_meledak():
    delay = backoff_delay(10 ** 6, jitter=1.0)
    assert delay.total_seconds() <= 30.0 * 2 ** 9


def test_backoff_attempts_sah_tidak_berubah():
    assert backoff_delay(1, jitter=0.0).total_seconds() == 15.0
    assert backoff_delay(1, jitter=1.0).total_seconds() == 30.0
    assert backoff_delay(3, jitter=1.0).total_seconds() == 120.0
    assert backoff_delay(10, jitter=1.0).total_seconds() == 30.0 * 2 ** 9


# --- D137-1: identitas baris balasan NBI wajib cocok --------------------------

def _client(handler) -> acs.GenieAcsClient:
    return acs.GenieAcsClient(
        "http://127.0.0.1:7559", transport=httpx.MockTransport(handler))


@pytest.mark.asyncio
async def test_get_device_id_lain_bukan_device_ini():
    def handler(request):
        return httpx.Response(200, json=[{"_id": "OTHER", "x": 1}])

    with pytest.raises(acs.AcsError) as excinfo:
        await _client(handler).get_device("dev1")
    assert excinfo.value.transient is True


@pytest.mark.asyncio
async def test_get_device_memilih_baris_yang_cocok():
    def handler(request):
        return httpx.Response(200, json=[
            {"_id": "OTHER", "x": 1}, {"_id": "dev1", "x": 2}])

    assert await _client(handler).get_device("dev1") == {"_id": "dev1", "x": 2}


@pytest.mark.asyncio
async def test_get_device_kosong_tetap_none():
    def handler(request):
        return httpx.Response(200, json=[])

    assert await _client(handler).get_device("dev1") is None


def _task_handler(faults):
    def handler(request):
        if request.method == "GET" and request.url.path.startswith("/faults"):
            return httpx.Response(200, json=list(faults))
        if request.method == "GET":
            return httpx.Response(200, json=[])
        return httpx.Response(202, json={
            "_id": "t1", "name": "setParameterValues", "device": "dev1"})

    return handler


@pytest.mark.asyncio
async def test_fault_task_lain_bukan_fault_task_ini():
    handler = _task_handler([{
        "_id": "other:task_t9", "code": "9007",
        "message": "Invalid parameter value"}])
    with pytest.raises(acs.AcsError) as excinfo:
        await _client(handler).set_params(
            "dev1", {"InternetGatewayDevice.X": ("v", "xsd:string")})
    # Balasan tidak menunjuk fault task ini: keadaan ACS tidak
    # diketahui (sesaat), bukan penolakan deterministik 9007.
    assert excinfo.value.transient is True
    assert excinfo.value.fault_code is None


@pytest.mark.asyncio
async def test_fault_task_ini_tetap_deterministik():
    handler = _task_handler([{
        "_id": "dev1:task_t1", "code": "9007",
        "message": "Invalid parameter value"}])
    with pytest.raises(acs.AcsError) as excinfo:
        await _client(handler).set_params(
            "dev1", {"InternetGatewayDevice.X": ("v", "xsd:string")})
    assert excinfo.value.transient is False
    assert excinfo.value.fault_code == "9007"


# --- D137-2: perintah kosong + persist tetap wajib write ---------------------

WRITE_OK = ("write\nWriting configuration into flash........[OK]\n"
            "GPON-MAMURA#")
WRITE_BUSY = ("write\n%Code 30: Writing is on, please wait for a moment\n"
              "GPON-MAMURA#")


def _driver() -> ZteC320Driver:
    return ZteC320Driver(
        host="10.0.0.1", cli_username="a", cli_password="b",
        cli_protocol="ssh", cli_port=22,
        snmp_community="public", snmp_port=161)


class _WriteCli:
    def __init__(self, write_out=WRITE_OK):
        self.write_out = write_out
        self.sent: list[str] = []

    async def show(self, command: str, read_timeout: float = 60,
                   expect_string=None) -> str:
        self.sent.append(command)
        return self.write_out

    async def send_command(self, command: str) -> str:
        self.sent.append(command)
        return ""

    async def send_command_prompt(self, command: str,
                                  read_timeout: float = 30) -> str:
        self.sent.append(command)
        return ""


@pytest.mark.asyncio
async def test_send_config_kosong_persist_tetap_write():
    cli = _WriteCli()
    result = await _driver()._send_config(cli, [], persist=True)
    assert result.success is True
    assert cli.sent == ["write"]


@pytest.mark.asyncio
async def test_send_config_kosong_persist_write_sibuk_transient():
    cli = _WriteCli(WRITE_BUSY)
    result = await _driver()._send_config(cli, [], persist=True)
    assert result.success is False
    assert result.transient is True
    assert cli.sent == ["write"]


@pytest.mark.asyncio
async def test_send_config_kosong_tanpa_persist_tidak_write():
    cli = _WriteCli()
    result = await _driver()._send_config(cli, [], persist=False)
    assert result.success is True
    assert cli.sent == []


# --- D137-3: passwd/Pass/PIN adalah materi rahasia ----------------------------

def test_scrub_passwd_dan_user_pass():
    out = scrub_payload_secrets({"passwd": "rahasia", "user_pass": "rahasia2"})
    assert out == {"passwd": None, "user_pass": None}


def test_scrub_path_passwd_dan_userpass():
    out = scrub_payload_secrets({"items": [
        {"path": "InternetGatewayDevice.X_Passwd", "value": "rahasia"},
        {"path": "InternetGatewayDevice.UserPass", "value": "rahasia2"},
    ]})
    assert [item["value"] for item in out["items"]] == [None, None]


def test_scrub_nama_sah_bermuatan_pass_tidak_tersensor():
    out = scrub_payload_secrets({"passage": "teks", "compass": "utara"})
    assert out == {"passage": "teks", "compass": "utara"}


def test_redact_teks_pin():
    assert "12345678" not in redact_secrets("DevicePIN: 12345678")
    assert "12345678" not in redact_secrets("PIN: 12345678")
    assert "12345678" not in redact_secrets("wps_pin=12345678")


def test_redact_teks_ping_tidak_tersensor():
    assert redact_secrets("ping 10.0.0.1") == "ping 10.0.0.1"


def test_petunjuk_scrub_housekeeping_memuat_pass():
    from app.services.housekeeping_service import SECRET_HINTS

    assert "pass" in SECRET_HINTS
