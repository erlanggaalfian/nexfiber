"""Putaran 134 C/D: klasifikasi keluarga galat transport SSH/netmiko,
gerbang payload enqueue pusat, token on sensor rahasia, dan
akuntansi posisi state inventaris.

D134-1 Klasifikasi galat transport berbasis nama tipe persis
   melewatkan subclass: paramiko ChannelException/
   BadHostKeyException/PasswordRequiredException dan netmiko
   ReadException/WriteException/ConnectionException lolos mentah
   dari wrap_command_error/wrap_connect_error, is not meracuni
   sesi (is_session_breaking_error), dan menembus isolasi fase
   `except DriverError` pemanggil sehingga tercatat "kesalahan
   internal" yang di-retry. Klasifikasi kini meValue keluarga
   SSHException/NetmikoBaseException lewat MRO.
C134-1 Gerbang enqueue pusat is not meValue payload: payload bukan
   objek meledak AttributeError on cabang PAYLOAD_SINGLE_ACTIVE
   (500, not 422) or tersimpan korup lalu gagal permanen di
   worker after 202; Value tak ter-serialisasi JSON meledak
   TypeError di flush. _validate_enqueue kini menolak payload
   not objek, kunci not teks, dan Value tak ter-JSON-kan.
D134-2 "token" is not ada di sensor rahasia terstruktur
   (_SECRET_KEY_PARTS), petunjuk scrub housekeeping, maupun
   redaksi teks: item generik TR-069 berpath Token menyimpan
   nilainya ke payload yang terbaca non-manager lewat JobOut
   dan bertahan 180 hari. Ketiga daftar kini contains token.
D134-3 Akuntansi keutuhan snapshot inventaris menghitung baris
   state per baris, sedangkan parser memperlakukan duplikat
   identik sebagai satu sampel ter-resolve: duplikat identik
   membuat snapshot is not pernah utuh (auto-hapus tertahan,
   rekonsiliasi penuh tiap siklus). Akuntansi kini per posisi
   berbeda (_state_accounting).
"""

import asyncio
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from app.core.exceptions import (
    DriverError,
    SessionRefusedError,
    ValidationAppError,
    is_auth_refusal,
    is_session_breaking_error,
    is_session_refusal,
    wrap_command_error,
    wrap_connect_error,
)
from app.drivers.errors import redact_secrets
from app.drivers import zte_c320 as zc
from app.drivers.transport.ssh import SshTransport
from app.drivers.zte_c320 import _parse_onu_state
from app.services import job_service
from app.services.job_service import (
    _validate_enqueue,
    redact_job,
    scrub_payload_secrets,
)


# --- D134-1: keluarga galat transport lewat MRO -------------------------
# Kelas palsu meniru hierarki paramiko/netmiko: nama kelas sama,
# pewarisan sama, tanpa mengimpor transport nyata ke tes.

class SSHException(Exception):
    pass


class ChannelException(SSHException):
    pass


class BadHostKeyException(SSHException):
    pass


class AuthenticationException(SSHException):
    pass


class PasswordRequiredException(AuthenticationException):
    pass


class NetmikoBaseException(Exception):
    pass


class ReadException(NetmikoBaseException):
    pass


class ReadTimeout(ReadException):
    pass


class WriteException(NetmikoBaseException):
    pass


class NetmikoParsingException(ReadException):
    pass


class ConnectionException(NetmikoBaseException):
    pass


@pytest.mark.parametrize("exc", [
    ChannelException("channel closed"),
    BadHostKeyException("host key mismatch"),
    ReadException("read failed"),
    WriteException("write failed"),
    NetmikoParsingException("prompt parse failed"),
])
def test_keluarga_transport_meracuni_sesi(exc):
    assert is_session_breaking_error(exc) is True


@pytest.mark.parametrize("exc", [
    ChannelException("channel closed"),
    ReadException("read failed"),
    WriteException("write failed"),
    NetmikoParsingException("prompt parse failed"),
    ConnectionException("connection lost"),
])
def test_keluarga_transport_tengah_perintah_driver_error(exc):
    wrapped = wrap_command_error(exc)
    assert isinstance(wrapped, DriverError)
    assert not isinstance(wrapped, SessionRefusedError)
    # Bukan penolakan sesi baru: worker tidak boleh menundanya
    # tanpa penalti seolah sesi baru ditolak.
    assert is_session_refusal(wrapped) is False


def test_read_timeout_tetap_timeout_bukan_putus():
    wrapped = wrap_command_error(ReadTimeout("timed out"))
    assert isinstance(wrapped, DriverError)
    assert "Timeout" in str(wrapped)


@pytest.mark.parametrize("exc,auth", [
    (BadHostKeyException("host key mismatch"), False),
    (ConnectionException("connection failed"), False),
    (ChannelException("channel closed"), False),
    (PasswordRequiredException("password required"), True),
    (AuthenticationException("auth failed"), True),
])
def test_keluarga_transport_fase_connect_penolakan_sesi(exc, auth):
    wrapped = wrap_connect_error(exc)
    assert isinstance(wrapped, SessionRefusedError)
    assert wrapped.auth_refused is auth
    assert is_session_refusal(wrapped) is True
    assert is_auth_refusal(wrapped) is auth


def test_galat_biasa_tidak_berubah():
    exc = ValueError("bug pemrograman")
    assert is_session_breaking_error(exc) is False
    assert wrap_command_error(exc) is exc
    assert wrap_connect_error(exc) is exc


class _ConnKanalMati:
    """Koneksi netmiko palsu yang channel-nya mati di tengah perintah."""

    def __init__(self):
        self.disconnected = False

    def send_command(self, *args, **kwargs):
        raise ChannelException("Channel closed")

    def disconnect(self):
        self.disconnected = True


def test_transport_ssh_kanal_mati_diracuni_dan_driver_error():
    transport = SshTransport("192.0.2.1", "u", "p")
    transport._conn = _ConnKanalMati()

    async def run():
        with pytest.raises(DriverError):
            await transport.show("show version-running")
        # Sesi teracuni: perintah berikutnya ditolak tanpa
        # menyentuh channel mati.
        with pytest.raises(DriverError, match="cannot be reused"):
            await transport.show("show version-running")

    asyncio.run(run())


# --- C134-1: gerbang payload enqueue ------------------------------------

def test_validate_enqueue_payload_bukan_objek_ditolak():
    for payload in (["x"], "teks", 7, True):
        with pytest.raises(ValidationAppError):
            _validate_enqueue("create_vlan", 1, 100, 3, payload)


def test_validate_enqueue_payload_kunci_bukan_teks_ditolak():
    with pytest.raises(ValidationAppError):
        _validate_enqueue("set_state", 1, 100, 3, {1: "x"})


def test_validate_enqueue_payload_tak_ter_json_ditolak():
    for payload in ({"v": Decimal("1.5")},
                    {"v": datetime.now(UTC)},
                    {"v": {"a", "b"}},
                    {"v": object()}):
        with pytest.raises(ValidationAppError):
            _validate_enqueue("set_state", 1, 100, 3, payload)


def test_validate_enqueue_payload_sah_lolos():
    assert _validate_enqueue("set_state", 1, 100, 3, None) == 3
    assert _validate_enqueue(
        "create_vlan", 1, 100, 3, {"vlan_db_id": 5}) == 3
    assert _validate_enqueue(
        "set_state", 1, 100, 3,
        {"enabled": True, "items": [{"path": "a.b", "value": 1.5}]}) == 3
    # Pemanggil lama 4 argumen tidak berubah.
    assert _validate_enqueue("set_state", 1, 100, 3) == 3


def test_enqueue_payload_list_gagal_422_bukan_attribute_error():
    # Cabang PAYLOAD_SINGLE_ACTIVE (create_vlan) sebelumnya
    # memanggil payload.get pada list -> AttributeError 500.
    # Gerbang pusat kini menolak sebelum DB disentuh.
    async def run():
        with pytest.raises(ValidationAppError):
            await job_service.enqueue(
                None, "create_vlan", olt_id=1, payload=["korup"])

    asyncio.run(run())


# --- D134-2: token pada sensor rahasia ----------------------------------

def test_scrub_payload_token_tersensor():
    payload = {
        "fields": {"token": "rahasia-token", "name": "tetap"},
        "items": [
            {"path": "InternetGatewayDevice.X_AuthToken",
             "value": "nilai-token", "type": "xsd:string"},
            {"path": "InternetGatewayDevice.DeviceInfo.SoftwareVersion",
             "value": "tetap", "type": "xsd:string"},
        ],
        "api_token": "rahasia-api",
    }
    scrubbed = scrub_payload_secrets(payload)
    assert scrubbed["fields"]["token"] is None
    assert scrubbed["fields"]["name"] == "tetap"
    assert scrubbed["items"][0]["value"] is None
    assert scrubbed["items"][1]["value"] == "tetap"
    assert scrubbed["api_token"] is None


def test_redact_job_payload_token_non_manager():
    from types import SimpleNamespace

    now = datetime.now(UTC)
    job = SimpleNamespace(
        id=1, job_type="tr069_set_params", status="success",
        olt_id=1, onu_id=1, priority=100, attempts=1, max_attempts=3,
        created_by=2, created_at=now, updated_at=now, started_at=now,
        finished_at=now, run_after=now, locked_at=None, locked_by=None,
        error_message=None, error_code=None, duration_ms=1,
        payload={"items": [{"path": "InternetGatewayDevice.X_Token",
                            "value": "nilai-token"}]},
        result={"message": "ok"})
    viewer = SimpleNamespace(id=9, role="user")
    out = redact_job(job, viewer)
    assert out.payload["items"][0]["value"] is None


@pytest.mark.parametrize("text,secret", [
    ("token=abc123rahasia", "abc123rahasia"),
    ("Token: abc123rahasia", "abc123rahasia"),
    ("api_token abc123rahasia", "abc123rahasia"),
    ("AuthToken abc123rahasia", "abc123rahasia"),
    ('"token": "abc123rahasia"', "abc123rahasia"),
])
def test_redact_secrets_token(text, secret):
    assert secret not in redact_secrets(text)


def test_redact_secrets_token_bukan_kata_lain():
    # Kata sah yang memuat rangkaian huruf token di tengah kata
    # tidak ikut tersensor.
    assert redact_secrets("stokenty aman") == "stokenty aman"


# --- D134-3: akuntansi posisi state -------------------------------------

def _accounting(out: str):
    states = _parse_onu_state(out)
    fn = getattr(zc, "_state_accounting", None)
    if fn is not None:
        return fn(out, states)
    # Kode lama: akuntansi per baris yang digantikan putaran ini.
    lines = zc._state_row_lines(out)
    return max(len(states), lines), max(0, lines - len(states))


def test_state_duplikat_identik_ter_resolve():
    out = (
        "1/2/1:1 enable sn working\n"
        "1/2/1:1 enable sn working\n"
        "1/2/1:2 enable sn working\n"
    )
    total, unresolved = _accounting(out)
    assert total == 2
    assert unresolved == 0


def test_state_duplikat_bertentangan_tidak_ter_resolve():
    out = (
        "1/2/1:1 enable sn working\n"
        "1/2/1:1 enable sn los\n"
        "1/2/1:2 enable sn working\n"
        "1/2/1:2 enable sn working\n"
    )
    total, unresolved = _accounting(out)
    assert total == 2
    assert unresolved == 1


def test_state_baris_rusak_tetap_tidak_ter_resolve():
    out = (
        "1/2/1:1 enable sn working\n"
        "1/2/1:2 enable\n"
    )
    total, unresolved = _accounting(out)
    assert total == 2
    assert unresolved == 1


def test_state_posisi_mustahil_tetap_tidak_ter_resolve():
    out = (
        "1/2/1:1 enable sn working\n"
        "1/99/1:2 enable sn working\n"
    )
    total, unresolved = _accounting(out)
    assert total == 2
    assert unresolved == 1


def test_state_token_raksasa_tidak_meledak():
    giant = "9" * 5000
    out = (
        "1/2/1:1 enable sn working\n"
        f"1/{giant}/1:2 enable sn working\n"
    )
    total, unresolved = _accounting(out)
    assert total == 2
    assert unresolved == 1
