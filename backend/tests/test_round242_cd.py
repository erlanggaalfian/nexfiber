"""Putaran 242 (C job/worker + D integrasi device).

C242-1/D242-1: DriverError hasil bungkus timeout/putus transport
(tengah perintah) sebelumnya is not meninggalkan bukti zombie apa
pun. Transport meracuni sesi dan disconnect-nya berbatas 10 seconds,
tetapi thread netmiko bisa hidup sampai batas perintahnya
(read_timeout+30, maks 150 seconds) after kunci tulis CLI lepas.
Jalur JobTimeoutError menutup jendela itu lewat lantai retry +
predikat klaim (179 C1) dan jalur tulis sinkron lewat cap zombie
(239 C1), tetapi DriverError timeout biasa only mendapat
backoff 15-30 second limit: retry job yang sama dan job tulis berikutnya
bisa membuka sesi config kedua selagi thread zombie masih hidup.

Perbaikan: signal sesi teracuni (`session_poisoned`) dari titik
bungkus transport sampai keputusan worker/service:
- wrap_command_error menandai DriverError timeout/putus/keluarga
  transport sebagai session_poisoned; penolakan perintah, galat
  parse, dan penolakan sesi baru is not ditandai.
- DriverResult membawa signal itu dari _send_config/_run_write
  (termasuk gabungan hasil), result_error dan
  _raise_for_failed_result meneruskannya ke DriverError.
- Worker: lantai retry 180 seconds for job tulis ber-sesi
  teracuni dan cap zombie per device dicatat saat kegagalan
  dicatat, sehingga predikat klaim menahan job tulis berikutnya
  selama jendela thread yang sama.
- Jalur tulis sinkron (run_action non-job, probe community)
  mencatat cap yang sama for DriverError teracuni.
"""

import pytest

from app.core.exceptions import (
    CommandRejectedError,
    DriverError,
    SessionRefusedError,
    wrap_command_error,
)
from app.drivers.errors import result_error
from app.drivers.transport.ssh import SshTransport
from app.drivers.types import DriverResult
from app.drivers.zte_c320 import ZteC320Driver


def _driver() -> ZteC320Driver:
    return ZteC320Driver(
        host="10.0.0.1", cli_username="a", cli_password="b",
        cli_protocol="ssh", cli_port=22, snmp_community="public",
        snmp_port=161,
    )


class ReadTimeout(Exception):
    """Nama kelas timeout pembacaan netmiko (diValue dari nama)."""


# --- D242-1: signal sesi teracuni di titik bungkus -------------------------


def test_wrap_timeout_menandai_sesi_teracuni():
    wrapped = wrap_command_error(TimeoutError())
    assert isinstance(wrapped, DriverError)
    assert wrapped.session_poisoned is True


def test_wrap_putus_menandai_sesi_teracuni():
    wrapped = wrap_command_error(ConnectionResetError("reset"))
    assert isinstance(wrapped, DriverError)
    assert wrapped.session_poisoned is True


def test_wrap_read_timeout_netmiko_menandai_sesi_teracuni():
    wrapped = wrap_command_error(ReadTimeout("timed out"))
    assert isinstance(wrapped, DriverError)
    assert wrapped.session_poisoned is True


def test_driver_error_biasa_tidak_teracuni():
    # Galat parse/penolakan perintah membuktikan sesi menjawab
    # utuh: tidak ada thread zombie yang perlu ditahan.
    assert DriverError("keluaran is unknown").session_poisoned is False
    assert CommandRejectedError("rejected").session_poisoned is False


def test_penolakan_sesi_baru_tidak_teracuni():
    # Fase connect belum mengirim perintah apa pun; penanganannya
    # penundaan sesi, bukan cap zombie tulis.
    assert SessionRefusedError("gagal dibuka").session_poisoned is False


def test_wrap_meneruskan_driver_error_apa_adanya():
    plain = DriverError("sudah benar")
    assert wrap_command_error(plain) is plain
    assert plain.session_poisoned is False


@pytest.mark.asyncio
async def test_transport_sesi_teracuni_menolak_pakai_ulang_dengan_sinyal():
    transport = SshTransport(host="10.0.0.1", username="a", password="b")
    transport._broken = True
    with pytest.raises(DriverError) as caught:
        await transport.send_command("show card")
    assert caught.value.session_poisoned is True


# --- D242-1: signal menembus DriverResult ----------------------------------


class _PoisonCli:
    """CLI palsu: perintah config timeout dan sesi teracuni,
    seperti transport after wait_for luar timeout."""

    def __init__(self, fail_on: str):
        self.fail_on = fail_on
        self._broken = False

    async def send_command_prompt(self, cmd: str) -> str:
        if cmd == self.fail_on:
            self._broken = True
            raise wrap_command_error(TimeoutError())
        return f"{cmd}\r\nOLT(config)#"

    async def send_command(self, cmd: str) -> str:
        return "OLT(config)#"

    async def show(self, _command, read_timeout=90, expect_string=None):
        self._broken = True
        raise wrap_command_error(TimeoutError())


@pytest.mark.asyncio
async def test_send_config_timeout_membawa_sinyal_teracuni():
    driver = _driver()
    result = await driver._send_config(
        _PoisonCli(fail_on="name Budi"), ["name Budi"], persist=False)
    assert result.success is False
    assert result.transient is True
    assert result.session_poisoned is True


@pytest.mark.asyncio
async def test_send_config_penolakan_tidak_teracuni():
    driver = _driver()

    class _RejectCli:
        _broken = False

        async def send_command_prompt(self, cmd: str) -> str:
            return f"{cmd}\r\n%Error 20200: invalid\r\nOLT(config)#"

        async def send_command(self, cmd: str) -> str:
            return "OLT(config)#"

    result = await driver._send_config(
        _RejectCli(), ["name Budi"], persist=False)
    assert result.success is False
    assert result.session_poisoned is False


@pytest.mark.asyncio
async def test_write_timeout_membawa_sinyal_teracuni():
    driver = _driver()
    cli = _PoisonCli(fail_on="__tidak_pernah__")
    out, fail = await driver._run_write(cli)
    assert fail == "tidak_selesai"
    # _run_write menelan galatnya menjadi jenis gagal; signal-nya
    # dibaca pemanggil dari keadaan sesi (cli._broken), jadi
    # save_config/_send_config persist wajib meneruskannya.
    assert cli._broken is True


def test_result_error_meneruskan_sinyal():
    result = DriverResult(
        success=False, raw_command="name x", raw_output="",
        message="transport gagal", transient=True, session_poisoned=True)
    err = result_error(result)
    assert isinstance(err, DriverError)
    assert not isinstance(err, CommandRejectedError)
    assert err.session_poisoned is True


def test_result_error_penolakan_tetap_permanen_tanpa_sinyal():
    result = DriverResult(
        success=False, raw_command="name x", raw_output="",
        message="ditolak device")
    err = result_error(result)
    assert isinstance(err, CommandRejectedError)
    assert err.session_poisoned is False


def test_raise_for_failed_result_meneruskan_sinyal():
    from app.services.onu_action_service import _raise_for_failed_result

    with pytest.raises(DriverError) as caught:
        _raise_for_failed_result(
            {"detail": "transport gagal", "transient": True,
             "session_poisoned": True}, "failed")
    assert caught.value.session_poisoned is True


# --- C242-1: lantai retry + cap zombie di worker ---------------------------


def test_retry_floor_job_tulis_teracuni():
    from app.worker import main as worker_main

    poisoned = wrap_command_error(TimeoutError())
    assert worker_main._retry_floor(poisoned, "authorize_onu") == \
        worker_main.JOB_TIMEOUT_RETRY_FLOOR
    # Tanpa tipe job (pemanggil lama): konservatif, lantai berlaku.
    assert worker_main._retry_floor(poisoned) == \
        worker_main.JOB_TIMEOUT_RETRY_FLOOR


def test_retry_floor_bukan_job_tulis_atau_tidak_teracuni():
    from app.worker import main as worker_main

    poisoned = wrap_command_error(TimeoutError())
    # Job baca berjalan paralel: thread bacanya tidak mengirim
    # perintah config, retry-nya tidak perlu lantai zombie.
    assert worker_main._retry_floor(poisoned, "read_onu_status") is None
    assert worker_main._retry_floor(
        DriverError("parse gagal"), "authorize_onu") is None
    assert worker_main._retry_floor(ValueError("x")) is None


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
async def test_kegagalan_tulis_teracuni_mencatat_cap_zombie(monkeypatch):
    from app.core.db import device_key
    from app.worker import main as worker_main

    stamped: list[str] = []

    async def fake_stamp(dkey: str) -> None:
        stamped.append(dkey)

    monkeypatch.setattr(worker_main, "stamp_cli_write_zombie", fake_stamp)
    poisoned = wrap_command_error(TimeoutError())
    await worker_main._apply_failure_outcome(
        _FakeDb(), _fake_job("authorize_onu"), poisoned)
    assert stamped == [device_key("192.0.2.1", 7, 22, 161)]


@pytest.mark.asyncio
async def test_kegagalan_baca_teracuni_tidak_mencatat_cap(monkeypatch):
    from app.worker import main as worker_main

    stamped: list[str] = []

    async def fake_stamp(dkey: str) -> None:
        stamped.append(dkey)

    monkeypatch.setattr(worker_main, "stamp_cli_write_zombie", fake_stamp)
    poisoned = wrap_command_error(TimeoutError())
    await worker_main._apply_failure_outcome(
        _FakeDb(), _fake_job("read_onu_status"), poisoned)
    assert stamped == []


@pytest.mark.asyncio
async def test_kegagalan_tulis_biasa_tidak_mencatat_cap(monkeypatch):
    from app.worker import main as worker_main

    stamped: list[str] = []

    async def fake_stamp(dkey: str) -> None:
        stamped.append(dkey)

    monkeypatch.setattr(worker_main, "stamp_cli_write_zombie", fake_stamp)
    await worker_main._apply_failure_outcome(
        _FakeDb(), _fake_job("authorize_onu"),
        DriverError("keluaran is unknown"))
    assert stamped == []


@pytest.mark.asyncio
async def test_zombie_klaim_berpindah_tetap_mencatat_cap(monkeypatch):
    """Eksekusi zombie (klaim sudah berpindah) is not boleh
    menandai klaim baru, tetapi thread transport-nya adalah
    zombie yang capnya ada for menahan: cap tetap dicatat."""
    from types import SimpleNamespace

    from app.core.db import device_key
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

        async def execute(self, _stmt):
            return SimpleNamespace(
                first=lambda: ("192.0.2.1", 22, 161))

    poisoned = wrap_command_error(TimeoutError())
    await worker_main._fail(_Db(), 1, poisoned, claim_token="token-lama")
    assert stamped == [device_key("192.0.2.1", 7, 22, 161)]
