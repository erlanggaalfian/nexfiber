"""Putaran 245 (C job/worker + D integrasi device).

C245-1/D245-1: sinyal zombie putaran 242 konservatif — cap zombie
dan lantai retry 180 detik dicatat walau disconnect sesi teracuni
tuntas dalam batas 10 detik dan thread netmiko-nya sudah berakhir.
Sinyal `session_poisoned` ditetapkan saat galat dibungkus, sebelum
hasil disconnect diketahui, sehingga kegagalan timeout yang
disconnect-nya bersih ikut menahan penulis berikutnya 180 detik
tanpa bukti thread masih hidup.

Perbaikan: sinyal kedua `disconnect_incomplete` yang difinalisasi
transport di akhir disconnect():
- Transport melacak task thread perintah dan disconnect; sesudah
  penantian berbatas DISCONNECT_TIMEOUT_S, thread yang masih hidup
  berarti disconnect tidak tuntas.
- Galat dan DriverResult ber-sesi teracuni didaftarkan ke transport
  (register_poisoned) dan menerima nilai finalnya di akhir
  disconnect; sebelum finalisasi nilainya True (konservatif).
- Worker (lantai retry + cap), jalur sinkron run_action, dan probe
  community hanya menahan penulis berikutnya bila
  session_poisoned DAN disconnect_incomplete.
"""

import threading

import pytest

from app.core.exceptions import DriverError, wrap_command_error
from app.drivers.errors import result_error
from app.drivers.transport import ssh as ssh_module
from app.drivers.transport import telnet as telnet_module
from app.drivers.transport.ssh import SshTransport
from app.drivers.transport.telnet import TelnetTransport
from app.drivers.types import DriverResult
from app.drivers.zte_c320 import ZteC320Driver


def _driver() -> ZteC320Driver:
    return ZteC320Driver(
        host="10.0.0.1", cli_username="a", cli_password="b",
        cli_protocol="ssh", cli_port=22, snmp_community="public",
        snmp_port=161,
    )


class _FakeConn:
    """Koneksi netmiko palsu: perintah menggantung sampai dilepas,
    disconnect bisa melepasnya (socket tertutup membunuh bacaan)
    atau ikut menggantung (disconnect tidak tuntas)."""

    def __init__(self, disconnect_releases: bool = True,
                 fail_fast: Exception | None = None):
        self.release = threading.Event()
        self.disconnect_releases = disconnect_releases
        self.fail_fast = fail_fast
        self.disconnect_calls = 0

    def send_command_timing(self, _command, **_kwargs):
        if self.fail_fast is not None:
            raise self.fail_fast
        self.release.wait(timeout=30)
        raise ConnectionResetError("socket tertutup")

    def disconnect(self):
        self.disconnect_calls += 1
        if self.disconnect_releases:
            self.release.set()
        else:
            self.release.wait(timeout=30)


# --- D245-1: finalisasi sinyal di transport --------------------------------


@pytest.mark.asyncio
async def test_disconnect_tuntas_memfinalisasi_sinyal_bersih(monkeypatch):
    monkeypatch.setattr(ssh_module, "DISCONNECT_TIMEOUT_S", 2.0)
    transport = SshTransport(host="10.0.0.1", username="a", password="b")
    conn = _FakeConn(disconnect_releases=True)
    transport._conn = conn
    with pytest.raises(DriverError) as caught:
        await transport.send_command("show card", timeout_s=0.1)
    err = caught.value
    assert err.session_poisoned is True
    # Sebelum disconnect berjalan hasil thread belum terbukti:
    # konservatif True.
    assert err.disconnect_incomplete is True
    await transport.disconnect()
    # Disconnect menutup socket dan thread perintah berakhir di
    # dalam batas: tidak ada zombie yang perlu ditahan.
    assert err.disconnect_incomplete is False
    assert transport.disconnect_incomplete is False


@pytest.mark.asyncio
async def test_disconnect_tidak_tuntas_memfinalisasi_sinyal_zombie(monkeypatch):
    monkeypatch.setattr(ssh_module, "DISCONNECT_TIMEOUT_S", 0.2)
    transport = SshTransport(host="10.0.0.1", username="a", password="b")
    conn = _FakeConn(disconnect_releases=False)
    transport._conn = conn
    with pytest.raises(DriverError) as caught:
        await transport.send_command("show card", timeout_s=0.1)
    err = caught.value
    await transport.disconnect()
    # Thread perintah dan thread disconnect masih hidup sesudah
    # batas: zombie sungguhan, cap dan lantai retry berlaku.
    assert err.disconnect_incomplete is True
    assert transport.disconnect_incomplete is True
    # Bersihkan thread palsu supaya tidak menggantung suite.
    conn.release.set()
    await transport.disconnect()
    assert transport.disconnect_incomplete is False


@pytest.mark.asyncio
async def test_galat_dalam_thread_disconnect_bersih_tanpa_zombie(monkeypatch):
    # ReadTimeout dari dalam thread: thread perintah sudah selesai
    # saat galat naik; disconnect bersih berarti tidak ada zombie.
    monkeypatch.setattr(telnet_module, "DISCONNECT_TIMEOUT_S", 2.0)
    transport = TelnetTransport(host="10.0.0.1", username="a", password="b")
    transport._conn = _FakeConn(fail_fast=ConnectionResetError("putus"))
    with pytest.raises(DriverError) as caught:
        await transport.send_command("show card", timeout_s=1.0)
    err = caught.value
    assert err.session_poisoned is True
    await transport.disconnect()
    assert err.disconnect_incomplete is False


@pytest.mark.asyncio
async def test_pakai_ulang_sesi_teracuni_ikut_terfinalisasi(monkeypatch):
    monkeypatch.setattr(ssh_module, "DISCONNECT_TIMEOUT_S", 2.0)
    transport = SshTransport(host="10.0.0.1", username="a", password="b")
    transport._conn = _FakeConn(disconnect_releases=True)
    with pytest.raises(DriverError):
        await transport.send_command("show card", timeout_s=0.1)
    with pytest.raises(DriverError) as caught:
        await transport.send_command("show card", timeout_s=0.1)
    reuse_err = caught.value
    assert reuse_err.session_poisoned is True
    await transport.disconnect()
    assert reuse_err.disconnect_incomplete is False


def test_bungkus_galat_belum_terfinalisasi_konservatif():
    wrapped = wrap_command_error(TimeoutError())
    assert wrapped.session_poisoned is True
    assert wrapped.disconnect_incomplete is True
    # Galat biasa tidak teracuni; sinyal kedua tidak relevan.
    assert DriverError("parse gagal").session_poisoned is False


# --- D245-1: sinyal menembus DriverResult -----------------------------------


def test_result_error_meneruskan_finalisasi_bersih():
    result = DriverResult(
        success=False, raw_command="name x", raw_output="",
        message="transport gagal", transient=True,
        session_poisoned=True, disconnect_incomplete=False)
    err = result_error(result)
    assert err.session_poisoned is True
    assert err.disconnect_incomplete is False


def test_result_error_meneruskan_finalisasi_zombie():
    result = DriverResult(
        success=False, raw_command="name x", raw_output="",
        message="transport gagal", transient=True,
        session_poisoned=True, disconnect_incomplete=True)
    err = result_error(result)
    assert err.disconnect_incomplete is True


def test_driver_result_bawaan_konservatif():
    # Hasil ber-sesi teracuni yang finalisasinya belum terbukti
    # (mis. transport palsu/driver lain) tetap menahan penulis
    # berikutnya: bawaan True.
    result = DriverResult(
        success=False, raw_command="", raw_output="",
        session_poisoned=True)
    assert result.disconnect_incomplete is True


class _RegisteringCli:
    """CLI palsu yang meniru kontrak transport: hasil ber-sesi
    teracuni didaftarkan dan menerima finalisasi saat disconnect."""

    def __init__(self, fail_on: str):
        self.fail_on = fail_on
        self._broken = False
        self.registered: list = []

    def register_poisoned(self, obj) -> None:
        self.registered.append(obj)

    def finalize(self, incomplete: bool) -> None:
        for obj in self.registered:
            obj.disconnect_incomplete = incomplete

    async def send_command_prompt(self, cmd: str) -> str:
        if cmd == self.fail_on:
            self._broken = True
            raise wrap_command_error(TimeoutError())
        return f"{cmd}\r\nOLT(config)#"

    async def send_command(self, cmd: str) -> str:
        return "OLT(config)#"


@pytest.mark.asyncio
async def test_send_config_mendaftarkan_hasil_ke_transport():
    driver = _driver()
    cli = _RegisteringCli(fail_on="name Budi")
    result = await driver._send_config(cli, ["name Budi"], persist=False)
    assert result.session_poisoned is True
    assert result in cli.registered
    # Disconnect tuntas sesudah hasil dibuat: hasil yang sama
    # menerima finalisasi bersih sebelum worker/service menilai.
    cli.finalize(False)
    assert result.disconnect_incomplete is False
    err = result_error(result)
    assert err.disconnect_incomplete is False


@pytest.mark.asyncio
async def test_send_config_tanpa_registrasi_tetap_konservatif():
    # Transport palsu lama tanpa register_poisoned (tes/driver
    # lain): hasil tetap True, tidak meledak.
    driver = _driver()

    class _PlainCli:
        _broken = False

        async def send_command_prompt(self, cmd: str) -> str:
            self._broken = True
            raise wrap_command_error(TimeoutError())

        async def send_command(self, cmd: str) -> str:
            return "OLT(config)#"

    result = await driver._send_config(
        _PlainCli(), ["name Budi"], persist=False)
    assert result.session_poisoned is True
    assert result.disconnect_incomplete is True


def test_raise_for_failed_result_meneruskan_finalisasi():
    from app.services.onu_action_service import _raise_for_failed_result

    with pytest.raises(DriverError) as caught:
        _raise_for_failed_result(
            {"detail": "transport gagal", "transient": True,
             "session_poisoned": True, "disconnect_incomplete": False},
            "gagal")
    assert caught.value.session_poisoned is True
    assert caught.value.disconnect_incomplete is False


def test_raise_for_failed_result_tanpa_kunci_konservatif():
    # Payload lama tanpa kunci finalisasi: belum terbukti tuntas.
    from app.services.onu_action_service import _raise_for_failed_result

    with pytest.raises(DriverError) as caught:
        _raise_for_failed_result(
            {"detail": "transport gagal", "transient": True,
             "session_poisoned": True}, "gagal")
    assert caught.value.disconnect_incomplete is True


# --- C245-1: lantai retry + cap hanya untuk zombie tak tuntas ---------------


def _poisoned(incomplete: bool) -> DriverError:
    err = wrap_command_error(TimeoutError())
    err.disconnect_incomplete = incomplete
    return err


def test_retry_floor_hanya_bila_disconnect_tidak_tuntas():
    from app.worker import main as worker_main

    assert worker_main._retry_floor(_poisoned(True), "authorize_onu") == \
        worker_main.JOB_TIMEOUT_RETRY_FLOOR
    # Disconnect tuntas: thread sudah berakhir, retry memakai
    # backoff biasa.
    assert worker_main._retry_floor(_poisoned(False), "authorize_onu") is None


class _FakeOlt:
    host = "192.0.2.1"
    cli_port = 22
    snmp_port = 161
    status = "online"
    last_error = None


class _FakeDb:
    async def get(self, _model, _pk, populate_existing=False):
        return _FakeOlt()

    async def execute(self, _stmt):
        # Cap zombie membaca host/cli_port/snmp_port saja (586).
        from types import SimpleNamespace

        return SimpleNamespace(
            first=lambda: ("192.0.2.1", 22, 161))


def _fake_job(job_type: str):
    from types import SimpleNamespace

    return SimpleNamespace(
        id=1, job_type=job_type, attempts=0, max_attempts=3,
        olt_id=7, onu_id=None, created_by=None)


@pytest.mark.asyncio
async def test_kegagalan_tulis_disconnect_tuntas_tidak_mencatat_cap(monkeypatch):
    from app.worker import main as worker_main

    stamped: list[str] = []

    async def fake_stamp(dkey: str) -> None:
        stamped.append(dkey)

    monkeypatch.setattr(worker_main, "stamp_cli_write_zombie", fake_stamp)
    await worker_main._apply_failure_outcome(
        _FakeDb(), _fake_job("authorize_onu"), _poisoned(False))
    assert stamped == []


@pytest.mark.asyncio
async def test_kegagalan_tulis_disconnect_tidak_tuntas_mencatat_cap(monkeypatch):
    from app.core.db import device_key
    from app.worker import main as worker_main

    stamped: list[str] = []

    async def fake_stamp(dkey: str) -> None:
        stamped.append(dkey)

    monkeypatch.setattr(worker_main, "stamp_cli_write_zombie", fake_stamp)
    await worker_main._apply_failure_outcome(
        _FakeDb(), _fake_job("authorize_onu"), _poisoned(True))
    assert stamped == [device_key("192.0.2.1", 7, 22, 161)]


@pytest.mark.asyncio
async def test_zombie_klaim_berpindah_disconnect_tuntas_tidak_mencatat_cap(
        monkeypatch):
    from types import SimpleNamespace

    from app.models.job import Job
    from app.worker import main as worker_main

    stamped: list[str] = []

    async def fake_stamp(dkey: str) -> None:
        stamped.append(dkey)

    monkeypatch.setattr(worker_main, "stamp_cli_write_zombie", fake_stamp)

    class _Db:
        async def rollback(self):
            pass

        async def get(self, model, _pk, populate_existing=False):
            if model is Job:
                return SimpleNamespace(
                    status="running", started_at="token-baru",
                    olt_id=7, job_type="authorize_onu")
            return _FakeOlt()

    await worker_main._fail(
        _Db(), 1, _poisoned(False), claim_token="token-lama")
    assert stamped == []
