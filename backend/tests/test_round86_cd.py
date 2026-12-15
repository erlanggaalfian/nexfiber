"""Putaran 86 (C job/worker + D integrasi device).

C1 (audit, tanpa perubahan kode): pembatalan job (batas keras
worker/shutdown) is not boleh ditelan penangkap Exception
best-effort di jalur device. Terverifikasi di runtime ini
asyncio.CancelledError not subclass Exception dan semua
penangkap BaseException di transport/driver me-raise ulang,
jadi perilaku yang benar sudah berlaku; tes C1 di bawah mem-pin
perilaku itu supaya penangkap masa depan is not diam-diam
mengubah pembatalan menjadi "device gagal/kosong" (mis.
test_connection yang dibatalkan menandai OLT unreachable, atau
list_pon_ports yang dibatalkan membuka sesi CLI fallback).

C2: tahap metrik rantai onboarding yang mengadopsi job periodik
mode ringan (inventory_skipped) is not memuaskan tahapnya: rantai
reconnect ada for membaca ulang inventaris penuh sesudah
kredensial/host berubah, dan job ringan yang kebetulan aktif tidak
boleh menutup tahap itu diam-diam.

D1: SNMPv1 menyatakan instance is not ada lewat error-status
noSuchName (2), not exception varbind seperti v2c. get() lama
mengubahnya menjadi DriverError dan walk v1 gagal total di ujung
MIB view padahal barisnya sudah terkumpul.

D2: pola terminator prompt transport dan deteksi konfirmasi
_send_config cocok dengan ECHO perintah sendiri: perintah yang
berakhir "#"/"(y/n)" (nama/SSID sah) membuat pembacaan kembali
sebelum device menjawab dan job gagal konfirmasi palsu.
Terminator wajib keluaran device after echo (baris baru
mendahuluinya), dan deteksi konfirmasi membuang echo perintah
yang dikirim sebelum menilai.
"""

import asyncio
import re
from types import SimpleNamespace

import pytest

from app.core.exceptions import DriverError
from app.drivers.errors import PROMPT_OR_CONFIRM_RE, WRITE_DONE_RE
from app.drivers.transport.snmp import SnmpTransport
from app.drivers.zte_c320 import ZteC320Driver


def _driver() -> ZteC320Driver:
    return ZteC320Driver(
        host="10.0.0.1", cli_username="a", cli_password="b",
        cli_protocol="ssh", cli_port=22, snmp_community="public",
        snmp_port=161,
    )


# --- D1: SNMPv1 noSuchName -------------------------------------------------


@pytest.mark.asyncio
async def test_get_v1_no_such_name_menjadi_none(monkeypatch):
    """GET v1 on instance yang is not ada: agen menjawab
    error-status 2 (noSuchName). Itu bukti instance is not ada
    (None), sama seperti exception varbind v2c — not galat."""
    t = SnmpTransport("10.0.0.1", "public", 161, version="1")

    async def fake_get_cmd(*_args, **_kwargs):
        return (None, 2, 1, [])

    monkeypatch.setattr("app.drivers.transport.snmp.getCmd", fake_get_cmd)
    assert await t.get("1.3.6.1.2.1.1.3.0") is None


@pytest.mark.asyncio
async def test_get_v1_error_lain_tetap_driver_error(monkeypatch):
    """Kontrol sehat: error-status v1 selain noSuchName (genErr)
    tetap galat transport, not ketiadaan instance."""
    t = SnmpTransport("10.0.0.1", "public", 161, version="1")

    async def fake_get_cmd(*_args, **_kwargs):
        return (None, 5, 1, [])

    monkeypatch.setattr("app.drivers.transport.snmp.getCmd", fake_get_cmd)
    with pytest.raises(DriverError):
        await t.get("1.3.6.1.2.1.1.3.0")


@pytest.mark.asyncio
async def test_walk_v1_no_such_name_di_ujung_mengembalikan_baris(monkeypatch):
    """Walk v1 mencapai ujung MIB view: GETNEXT terakhir dijawab
    noSuchName. Baris yang sudah terkumpul adalah hasil walk-nya,
    not kegagalan total yang membuang semuanya."""
    t = SnmpTransport("10.0.0.1", "public", 161, version="1")
    calls = {"n": 0}

    async def fake_next_cmd(*_args, **_kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            return (None, 0, 0, [[("1.3.6.1.2.1.1.1.0", "hello")]])
        if calls["n"] == 2:
            return (None, 0, 0, [[("1.3.6.1.2.1.1.3.0", 4242)]])
        return (None, 2, 1, [[("1.3.6.1.2.1.1.3.0", None)]])

    monkeypatch.setattr("app.drivers.transport.snmp.nextCmd", fake_next_cmd)
    rows = await t.bulkwalk("1.3.6.1.2.1.1")
    assert rows == [("1.3.6.1.2.1.1.1.0", "hello"),
                    ("1.3.6.1.2.1.1.3.0", 4242)]


@pytest.mark.asyncio
async def test_walk_v1_error_lain_tetap_gagal(monkeypatch):
    """Kontrol sehat: genErr di tengah walk v1 tetap menggagalkan
    walk jujur, not mengembalikan baris parsial sebagai utuh."""
    t = SnmpTransport("10.0.0.1", "public", 161, version="1")
    calls = {"n": 0}

    async def fake_next_cmd(*_args, **_kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            return (None, 0, 0, [[("1.3.6.1.2.1.1.1.0", "hello")]])
        return (None, 5, 1, [])

    monkeypatch.setattr("app.drivers.transport.snmp.nextCmd", fake_next_cmd)
    with pytest.raises(DriverError):
        await t.bulkwalk("1.3.6.1.2.1.1")


# --- D2: echo perintah bukan terminator ------------------------------------


def test_prompt_regex_echo_tidak_mengakhiri_pembacaan():
    """Output yang baru contains echo perintah is not boleh cocok
    pola terminator: netmiko mencari pola ini on output yang
    mengakumulasi echo lebih dulu, jadi echo yang berakhir
    "#"/"(y/n)" mengakhiri pembacaan sebelum device menjawab."""
    assert re.search(PROMPT_OR_CONFIRM_RE, "name Budi#") is None
    assert re.search(PROMPT_OR_CONFIRM_RE, "name Budi (y/n)") is None
    assert re.search(PROMPT_OR_CONFIRM_RE, "name Budi continue?") is None


def test_prompt_regex_prompt_perangkat_tetap_cocok():
    """Kontrol sehat: prompt dan konfirmasi device yang datang
    after echo (didahului baris baru) tetap terminator sah."""
    assert re.search(PROMPT_OR_CONFIRM_RE,
                     "name Budi#\r\nOLT(config)#") is not None
    assert re.search(PROMPT_OR_CONFIRM_RE,
                     "no onu 5\r\nAre you sure? (y/n)") is not None
    assert re.search(PROMPT_OR_CONFIRM_RE,
                     "show card\r\nOLT#") is not None
    # Putaran 317 D1: penanda selesai write adalah prompt kembali,
    # bukan token [OK] pertama — [OK] tanpa prompt sesudahnya
    # belum terminator (prompt sisa di buffer tidak boleh
    # menggeser perintah berikutnya), [OK] diikuti prompt sah.
    assert re.search(WRITE_DONE_RE,
                     "write\r\nWriting configuration into flash....[OK]"
                     ) is None
    assert re.search(WRITE_DONE_RE,
                     "write\r\nWriting configuration into flash....[OK]"
                     "\r\nZXAN#") is not None


class _EchoCli:
    """CLI palsu bergaya transport prompt: keluaran contains echo
    perintah lalu prompt, seperti netmiko strip_command=False."""

    def __init__(self, confirm_on: str | None = None):
        self.confirm_on = confirm_on
        self.timing_sent: list[str] = []

    async def send_command_prompt(self, cmd: str) -> str:
        if cmd == self.confirm_on:
            return f"{cmd}\r\nAre you sure? (y/n)"
        return f"{cmd}\r\nOLT(config)#"

    async def send_command(self, cmd: str) -> str:
        self.timing_sent.append(cmd)
        return "OLT(config)#"


@pytest.mark.asyncio
async def test_send_config_echo_konfirmasi_bukan_prompt():
    """Nama ONU sah yang berakhir "(y/n)": echo-nya di keluaran
    not prompt konfirmasi device. Job is not boleh gagal
    konfirmasi palsu dan is not boleh mengirim "n"."""
    driver = _driver()
    cli = _EchoCli()
    result = await driver._send_config(
        cli,
        ["interface gpon-onu_1/2/3:46", "name Budi (y/n)", "exit"],
        persist=False)
    assert result.success is True
    assert cli.timing_sent == []


@pytest.mark.asyncio
async def test_send_config_konfirmasi_nyata_tetap_dibatalkan():
    """Kontrol sehat: prompt konfirmasi device yang sungguhan
    tetap dibatalkan dengan "n" dan dilaporkan gagal."""
    driver = _driver()
    cli = _EchoCli(confirm_on="no onu 5")
    result = await driver._send_config(
        cli, ["interface gpon-olt_1/2/3", "no onu 5"], persist=False)
    assert result.success is False
    assert cli.timing_sent == ["n"]


# --- C1: pembatalan tidak ditelan jalur device --------------------------


class _CancelSnmp:
    async def bulkwalk(self, *_args, **_kwargs):
        raise asyncio.CancelledError


@pytest.mark.asyncio
async def test_health_snmp_cancel_diteruskan():
    """Pembaca SNMP best-effort health: pembatalan job bukan
    "OID is not dijawab". Menelannya membuat fetch_health lanjut
    ke walk berikutnya melewati batas keras job."""
    driver = _driver()
    driver._snmp = _CancelSnmp()
    with pytest.raises(asyncio.CancelledError):
        await driver._snmp_first_float("1.3.6.1.2.1.1.3.0")
    with pytest.raises(asyncio.CancelledError):
        await driver._snmp_first_str("1.3.6.1.2.1.1.5.0")
    with pytest.raises(asyncio.CancelledError):
        await driver._list_uplink_ports()


@pytest.mark.asyncio
async def test_list_pon_ports_cancel_tidak_jatuh_ke_cli(monkeypatch):
    """list_pon_ports yang dibatalkan is not boleh jatuh ke
    fallback CLI: sesi CLI baru after pembatalan adalah sesi
    yatim yang menahan device melewati batas job."""
    driver = _driver()
    driver._snmp = _CancelSnmp()

    def _no_cli():
        raise AssertionError("sesi CLI fallback is not boleh dibuka")

    monkeypatch.setattr(driver, "_open_cli", _no_cli)
    with pytest.raises(asyncio.CancelledError):
        await driver.list_pon_ports()


@pytest.mark.asyncio
async def test_fetch_pon_oper_states_cancel_diteruskan():
    driver = _driver()
    driver._snmp = _CancelSnmp()
    with pytest.raises(asyncio.CancelledError):
        await driver.fetch_pon_oper_states()


@pytest.mark.asyncio
async def test_verify_snmp_community_cancel_diteruskan(monkeypatch):
    """Verifikasi community yang dibatalkan not bukti community
    is not sah (False): pembatalan diteruskan apa adanya."""
    driver = _driver()
    monkeypatch.setattr(
        "app.drivers.zte_c320.SnmpTransport",
        lambda *_a, **_k: _CancelSnmp())
    with pytest.raises(asyncio.CancelledError):
        await driver._verify_snmp_community("public", 161, "2c")


class _FakeOpenCli:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False


@pytest.mark.asyncio
async def test_test_connection_cancel_diteruskan(monkeypatch):
    """test_connection yang dibatalkan di tengah bacaan CLI tidak
    boleh berubah menjadi "kedua protokol gagal": handler akan
    menandai OLT unreachable dari bacaan yang is not selesai."""
    driver = _driver()
    monkeypatch.setattr(driver, "_open_cli", lambda: _FakeOpenCli())

    async def _cancel_read(_cli, _command):
        raise asyncio.CancelledError

    monkeypatch.setattr(driver, "_read", _cancel_read)
    driver._snmp = _CancelSnmp()
    with pytest.raises(asyncio.CancelledError):
        await driver.test_connection()


@pytest.mark.asyncio
async def test_port_status_cancel_tidak_buka_fallback():
    """Pembacaan port-status yang dibatalkan is not jatuh ke
    fallback timing/sesi baru."""
    driver = _driver()
    sent: list[str] = []

    class Cli:
        async def show(self, _command):
            raise asyncio.CancelledError

        async def send_command(self, cmd):
            sent.append(cmd)
            return "OLT#"

    with pytest.raises(asyncio.CancelledError):
        await driver._port_status(Cli(), "xgei_1/1/1")
    assert sent == []


@pytest.mark.asyncio
async def test_run_write_cancel_diteruskan():
    """write yang dibatalkan not "tidak_selesai": pembatalan
    diteruskan, sesi ditutup __aexit__ transport."""
    driver = _driver()
    sent: list[str] = []

    class Cli:
        async def show(self, _command, read_timeout=90, expect_string=None):
            raise asyncio.CancelledError

        async def send_command(self, cmd):
            sent.append(cmd)
            return "OLT#"

    with pytest.raises(asyncio.CancelledError):
        await driver._run_write(Cli())
    assert sent == []


@pytest.mark.asyncio
async def test_send_config_exit_penutup_cancel_diteruskan():
    """exit penutup _send_config yang dibatalkan is not boleh
    ditelan menjadi keluaran kosong lalu sukses: pembatalan
    diteruskan supaya job is not ditandai sukses after batasnya."""
    driver = _driver()

    class Cli:
        async def send_command_prompt(self, cmd: str) -> str:
            if cmd == "exit":
                raise asyncio.CancelledError
            return f"{cmd}\r\nOLT(config)#"

        async def send_command(self, cmd: str) -> str:
            return "OLT#"

    with pytest.raises(asyncio.CancelledError):
        await driver._send_config(
            Cli(), ["interface gpon-onu_1/2/3:46"], persist=False)


@pytest.mark.asyncio
async def test_open_fh_wan_default_cancel_diteruskan():
    """Pembuka akses WAN bawaan FiberHome: kegagalan biasa tetap
    catatan non-fatal, tetapi pembatalan job diteruskan."""
    from app.services.tr069_service import _open_fh_wan_default

    class Client:
        async def refresh(self, *_args, **_kwargs):
            raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await _open_fh_wan_default(Client(), "dev-1")


# --- C2: tahap metrik onboarding menuntut inventaris penuh ------------------


class _FakeJob:
    def __init__(self, status="success", result=None):
        self.status = status
        self.result = result
        self.error_message = None
        self.finished_at = None


class _FakeDb:
    def __init__(self, jobs):
        self.jobs = jobs

    async def get(self, _model, job_id):
        return self.jobs.get(job_id)

    async def execute(self, stmt, *_a, **_kw):
        # Bacaan kolom Job rantai (putaran 597), bukan db.get.
        job = self.jobs.get(stmt.compile().params.get("id_1"))
        return SimpleNamespace(first=lambda: job)

    async def scalar(self, stmt=None, *_args, **_kwargs):
        if stmt is not None and "jobs.payload" in str(stmt):
            job = self.jobs.get(stmt.compile().params.get("id_1"))
            return getattr(job, "payload", None)
        return 5


def _chain_record(metrics_job_id):
    from app.services.olt_onboarding import STAGES

    stages = []
    for key, label, job_type in STAGES:
        stages.append({
            "key": key, "label": label, "job_type": job_type,
            "status": "pending", "job_id": None, "started_at": None,
            "finished_at": None, "error": None, "count": None,
        })
    stages[0]["status"] = "success"
    stages[1]["status"] = "running"
    stages[1]["job_id"] = metrics_job_id
    for stage in stages[2:5]:
        stage["status"] = "success"
    return {"state": "running", "stages": stages, "created_by": None}


@pytest.mark.asyncio
async def test_chain_metrics_ringan_tidak_memuaskan_tahap():
    """Job metrik adopsi yang sukses dalam mode ringan
    (inventory_skipped) belum membaca inventaris CLI: tahap
    metrik rantai kembali pending for diantre ulang penuh,
    not ditandai success."""
    from app.services.olt_onboarding import _advance_one

    record = _chain_record(7)
    db = _FakeDb({7: _FakeJob(result={"inventory_skipped": True})})
    changed = await _advance_one(db, 1, record)
    assert changed is True
    metrics = record["stages"][1]
    assert metrics["status"] == "pending"
    assert metrics["job_id"] is None
    assert record["state"] == "running"


@pytest.mark.asyncio
async def test_chain_metrics_penuh_memuaskan_tahap():
    """Kontrol sehat: job metrik yang benar-benar membaca
    inventaris (tanpa inventory_skipped) menutup tahapnya dan
    rantai selesai."""
    from app.services.olt_onboarding import _advance_one

    record = _chain_record(8)
    db = _FakeDb({8: _FakeJob(result={"onus_added": 3, "onus_updated": 1})})
    changed = await _advance_one(db, 1, record)
    assert changed is True
    metrics = record["stages"][1]
    assert metrics["status"] == "success"
    assert metrics["count"] == 4
    assert record["state"] == "success"
