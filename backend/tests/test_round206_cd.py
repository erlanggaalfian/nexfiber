"""Putaran 206 backend (rotasi C job/worker + D integrasi device).

C206-1: timeout rantai onboarding only berbatas bawah:
        run_started_at masa depan (suntingan manual/korupsi
        record, jam mundur after cap ditulis) membuat selisih
        umur negatif sehingga rantai macet is not pernah
        ditutup failed sampai masa depan itu ditambah 2 jam
        lewat — kelas cap masa depan putaran 200/203 pada
        situs yang tertinggal. Jendela diValue dua sisi pola
        jendela zombie 203 C3: cap masa depan dalam satu
        jendela timeout tetap menunggu sampai cap+jendela
        (skew jam kecil is not membunuh rantai sehat), cap
        masa depan jauh not bukti rantai baru mulai.
D206-2: scan unconfigured parsial diterima sebagai utuh: baris
        berbentuk baris uncfg yang serialnya rusak, posisinya
        mustahil, or serialnya berkonflik dilewati diam-diam
        parser, lalu sinkron menghapus pending serial itu
        (delete not-in seen) seolah ONU-nya hilang dari
        device. Akuntansi kelengkapan pola _state_accounting:
        baris berbentuk uncfg yang is not ter-resolve membuat
        scan gagal jujur, pending lama is not disentuh.
D206-3: baris `security-mgmt 1 state disable` unreadable
        parser Akses Remote WAN: aturan yang dimatikan adalah
        bukti positif akses tertutup, tetapi parser hanya
        mengenal `state enable`, sehingga kolom DB basi True
        is not pernah dikoreksi sinkron inventaris dan keadaan
        security upsert membaca aturan mati sebagai is not ada.
"""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.core.exceptions import DriverError
from app.drivers.zte_c320 import (
    ZteC320Driver,
    _parse_onu_wan_remote,
    parse_onu_running_state,
)
from app.services import olt_onboarding
from app.services.olt_onboarding import CHAIN_TIMEOUT


def _driver() -> ZteC320Driver:
    return ZteC320Driver(
        host="192.0.2.206", cli_username="x", cli_password="y",
        cli_protocol="ssh", cli_port=22, snmp_community="z",
        snmp_port=161)


class _FakeCli:
    """CLI palsu: show/send_command mengembalikan keluaran per
    perintah or melempar exc yang ditetapkan."""

    def __init__(self, outputs=None, exc=None):
        self.outputs = outputs or {}
        self.exc = exc
        self.sent = []
        self.opened = False

    async def __aenter__(self):
        self.opened = True
        return self

    async def __aexit__(self, *_args):
        return None

    async def show(self, command, read_timeout=60, expect_string=None):
        self.sent.append(command)
        if self.exc is not None:
            raise self.exc
        return self.outputs.get(command, "")

    async def send_command(self, command, **_kw):
        self.sent.append(command)
        if self.exc is not None:
            raise self.exc
        return self.outputs.get(command, "")


# --- C206-1: timeout rantai onboarding berbatas dua sisi --------------------

_NOW = datetime(2026, 12, 9, 2, 0, tzinfo=UTC)


def _record(started: datetime | str) -> dict:
    value = started.isoformat() if isinstance(started, datetime) else started
    return {"run_started_at": value}


def test_rantai_timeout_umur_biasa():
    from app.services.olt_onboarding import _chain_timed_out

    assert _chain_timed_out(_record(_NOW - timedelta(hours=3)), _NOW)
    assert not _chain_timed_out(_record(_NOW - timedelta(hours=1)), _NOW)
    assert not _chain_timed_out(_record(_NOW), _NOW)


def test_rantai_timeout_cap_masa_depan_jauh():
    from app.services.olt_onboarding import _chain_timed_out

    # Cap masa depan jauh bukan bukti rantai baru mulai: tanpa
    # batas atas rantai macet menunggu sampai masa depan itu
    # ditambah jendela timeout lewat.
    assert _chain_timed_out(
        _record(_NOW + CHAIN_TIMEOUT + timedelta(hours=1)), _NOW)
    assert _chain_timed_out(_record(_NOW + timedelta(days=365)), _NOW)


def test_rantai_timeout_cap_masa_depan_dalam_jendela():
    from app.services.olt_onboarding import _chain_timed_out

    # Skew jam kecil (cap dalam satu jendela timeout di masa
    # depan) tidak membunuh rantai sehat: timeoutnya tetap
    # tercapai pada cap+jendela, terbatas dua kali jendela.
    assert not _chain_timed_out(_record(_NOW + timedelta(minutes=5)), _NOW)
    assert not _chain_timed_out(_record(_NOW + timedelta(hours=1)), _NOW)


def test_rantai_timeout_cap_rusak_tidak_terbukti():
    from app.services.olt_onboarding import _chain_timed_out

    assert not _chain_timed_out(_record("bukan-cap"), _NOW)
    assert not _chain_timed_out({}, _NOW)
    # Cap naif dibaca UTC seperti cap lain di worker.
    assert _chain_timed_out(
        _record("2026-12-08T23:00:00"), _NOW)


@pytest.mark.asyncio
async def test_rantai_cap_masa_depan_jauh_ditutup_failed(monkeypatch):
    record = {
        "state": "running",
        "run_started_at": (
            datetime.now(UTC) + timedelta(days=30)).isoformat(),
        "created_by": None,
        "trigger": "test",
        "updated_at": None,
        "stages": [{
            "key": "test_connection", "label": "Connection check",
            "job_type": "test_connection", "status": "running",
            "job_id": 7, "count": None, "error": None,
            "started_at": None, "finished_at": None,
        }],
    }
    store = {"record": record}

    class _FakeDb:
        bind = None

        async def get(self, _model, _key):
            return SimpleNamespace(value=store["record"])

    async def fake_lock_olt(_db, _olt_id, **_kw):
        return SimpleNamespace(
            id=1, deleted_at=None, is_active=True)

    async def fake_save(_db, _olt_id, saved):
        store["record"] = saved

    monkeypatch.setattr(
        olt_onboarding.olt_repo, "lock_olt", fake_lock_olt)
    monkeypatch.setattr(olt_onboarding, "_save", fake_save)
    result = await olt_onboarding.advance_chain(_FakeDb(), 1)
    assert result["state"] == "failed"
    assert result["stages"][0]["status"] == "failed"


# --- D206-2: scan unconfigured parsial gagal jujur --------------------------

_UNCFG_CLEAN = (
    "OLT#show gpon onu uncfg\n"
    "gpon-onu_1/2/1:1      ZTEGCC929729      unknown\n"
    "gpon-onu_1/2/3:5      ZTEGAABBCCDD      HG8145V5\n"
    "OLT#\n"
)


def _uncfg_driver(monkeypatch, output):
    driver = _driver()
    fake_cli = _FakeCli({"show gpon onu uncfg": output})
    monkeypatch.setattr(driver, "_open_cli", lambda: fake_cli)
    return driver


@pytest.mark.asyncio
async def test_uncfg_bersih_lolos(monkeypatch):
    driver = _uncfg_driver(monkeypatch, _UNCFG_CLEAN)
    rows = await driver.list_unconfigured()
    assert [r.serial_number for r in rows] == [
        "ZTEGCC929729", "ZTEGAABBCCDD"]


@pytest.mark.asyncio
async def test_uncfg_serial_rusak_gagal_jujur(monkeypatch):
    # Baris kedua berposisi sah tetapi serialnya terpotong:
    # scan parsial, bukan bukti ONU itu hilang dari device.
    output = _UNCFG_CLEAN.replace(
        "ZTEGAABBCCDD", "ZTEG12")
    driver = _uncfg_driver(monkeypatch, output)
    with pytest.raises(DriverError):
        await driver.list_unconfigured()


@pytest.mark.asyncio
async def test_uncfg_serial_berkonflik_gagal_jujur(monkeypatch):
    output = (
        "OLT#show gpon onu uncfg\n"
        "gpon-onu_1/2/1:1      ZTEGCC929729      unknown\n"
        "gpon-onu_1/2/3:5      ZTEGCC929729      unknown\n"
        "OLT#\n"
    )
    driver = _uncfg_driver(monkeypatch, output)
    with pytest.raises(DriverError):
        await driver.list_unconfigured()


@pytest.mark.asyncio
async def test_uncfg_posisi_mustahil_gagal_jujur(monkeypatch):
    output = (
        "OLT#show gpon onu uncfg\n"
        "gpon-onu_1/2/1:1      ZTEGCC929729      unknown\n"
        "gpon-onu_1/99/1:1     ZTEG11112222      unknown\n"
        "OLT#\n"
    )
    driver = _uncfg_driver(monkeypatch, output)
    with pytest.raises(DriverError):
        await driver.list_unconfigured()


@pytest.mark.asyncio
async def test_uncfg_baris_terpotong_gagal_jujur(monkeypatch):
    output = (
        "OLT#show gpon onu uncfg\n"
        "gpon-onu_1/2/1:1      ZTEGCC929729      unknown\n"
        "gpon-onu_1/2/3:5\n"
        "OLT#\n"
    )
    driver = _uncfg_driver(monkeypatch, output)
    with pytest.raises(DriverError):
        await driver.list_unconfigured()


@pytest.mark.asyncio
async def test_uncfg_kosong_sah_tetap_kosong(monkeypatch):
    output = (
        "OLT#show gpon onu uncfg\n"
        "%Code 62310-GPONSRV : No related information to show\n"
        "OLT#\n"
    )
    driver = _uncfg_driver(monkeypatch, output)
    assert await driver.list_unconfigured() == []


# --- D206-3: security-mgmt state disable adalah bukti tertutup --------------

def _mng_output(security_line: str) -> str:
    return (
        "pon-onu-mng gpon-onu_1/2/1:1\n"
        "  flow 1 switch switch_0/1\n"
        f"  {security_line}\n"
        "!\n"
        "end\n"
    )


def test_wan_remote_state_disable_terbaca_tertutup():
    rows = _parse_onu_wan_remote(_mng_output(
        "security-mgmt 1 state disable protocol web"))
    assert rows == {(2, 1, 1): False}


def test_wan_remote_enable_discard_tertutup():
    rows = _parse_onu_wan_remote(_mng_output(
        "security-mgmt 1 state enable mode discard "
        "ingress-type wan protocol web"))
    assert rows == {(2, 1, 1): False}


def test_wan_remote_enable_forward_terbuka():
    rows = _parse_onu_wan_remote(_mng_output(
        "security-mgmt 1 state enable mode forward "
        "ingress-type wan protocol web"))
    assert rows == {(2, 1, 1): True}


def test_wan_remote_forward_dan_disable_ambigu():
    output = (
        "pon-onu-mng gpon-onu_1/2/1:1\n"
        "  security-mgmt 1 state enable mode forward "
        "ingress-type wan protocol web\n"
        "  security-mgmt 1 state disable protocol web\n"
        "!\n"
        "end\n"
    )
    assert _parse_onu_wan_remote(output) == {}


def test_running_state_security_disable_terbaca_discard():
    output = (
        "interface gpon-onu_1/2/1:1\n"
        "  name Pelanggan\n"
        "!\n"
        "pon-onu-mng gpon-onu_1/2/1:1\n"
        "  security-mgmt 1 state disable protocol web\n"
        "!\n"
        "end\n"
    )
    _iface, mng = parse_onu_running_state(output, expected=(2, 1, 1))
    assert mng is not None
    assert mng["security_mgmt"] == {1: "discard"}
