"""Deteksi otomatis community SNMP lewat CLI (keputusan pemilik 2026-12-05).

Community dibaca dari konfigurasi device after operator
membuktikan akses SSH/Telnet; opsi manual tetap ada di formulir.
Parser is not boleh menebak: baris terenkripsi dilewati, rw dipakai
sebagai baca only bila ro is not ada.
"""
import pytest

from app.core.exceptions import ValidationAppError
from app.drivers.zte_c320 import parse_snmp_communities
from app.schemas.olt import SnmpCommunityProbeRequest
from app.services import olt_service


def test_parser_ro_dan_rw():
    text = """
snmp-server community public ro
snmp-server community rahasia1 rw
snmp-server host 10.0.0.1 public
"""
    assert parse_snmp_communities(text) == ("public", "rahasia1")


def test_parser_hanya_rw_dipakai_baca():
    assert parse_snmp_communities(
        "snmp-server community private rw") == ("private", "private")


def test_parser_hanya_ro():
    assert parse_snmp_communities(
        "snmp-server community monitor ro view all") == ("monitor", None)


def test_parser_view_sebelum_mode():
    """Sintaks device nyata (OLT WNG 2026-12-05): view di antara
    nama community dan mode ro/rw."""
    text = """
snmp-server community public view allview ro
snmp-server community private view allview rw
"""
    assert parse_snmp_communities(text) == ("public", "private")


def test_parser_terenkripsi_dilewati():
    text = "snmp-server community encrypt $1$abc ro"
    assert parse_snmp_communities(text) == (None, None)


def test_parser_tanpa_community():
    assert parse_snmp_communities("hostname WNG\nvlan 15") == (None, None)


class _FakeDb:
    def __init__(self):
        self.committed = False

    async def commit(self):
        self.committed = True

    async def scalar(self, *_a, **_kw):
        # Probe jendela zombie (182 C3): tidak ada job timeout.
        return None


def _body():
    return SnmpCommunityProbeRequest(
        host="192.0.2.9", vendor="zte", model="ZXA10 C300",
        cli_protocol="ssh", cli_port=22,
        cli_username="admin", cli_password="secret")


def _patch_driver(monkeypatch, result):
    class FakeDriver:
        def __init__(self, **kw):
            self.kw = kw

        async def ensure_snmp_communities(self, snmp_port=161, snmp_version="2c"):
            if isinstance(result, Exception):
                raise result
            return result

    monkeypatch.setattr(
        "app.drivers.registry.get_driver_class", lambda v, m: FakeDriver)
    from contextlib import asynccontextmanager as _acm

    @_acm
    async def _free_cli_lock(_dkey):
        yield True

    monkeypatch.setattr(olt_service, "olt_cli_lock", _free_cli_lock)

    # probe mengimpor get_driver_class di dalam fungsi dari registry.
    import app.drivers.registry as registry
    monkeypatch.setattr(registry, "get_driver_class", lambda v, m: FakeDriver)
    monkeypatch.setattr(
        olt_service, "log_activity", _fake_log)
    return FakeDriver


async def _fake_log(*a, **kw):
    return None


@pytest.mark.asyncio
async def test_probe_berhasil_mengembalikan_community(monkeypatch):
    _patch_driver(monkeypatch, ("public", "rahasia1", False, True, True))
    result = await olt_service.probe_snmp_community(_FakeDb(), _body(), _user())
    assert result.community == "public"
    assert result.community_rw == "rahasia1"
    assert result.created is False
    assert result.verified is True
    assert result.verified_rw is True


@pytest.mark.asyncio
async def test_probe_membuat_community_bila_belum_ada(monkeypatch):
    _patch_driver(monkeypatch, ("baru123", "baru456", True, True, False))
    result = await olt_service.probe_snmp_community(_FakeDb(), _body(), _user())
    assert result.community == "baru123"
    assert result.created is True
    assert result.verified is True
    # Community tulis baru belum terbukti menjawab: jujur False,
    # bukan ikut mengaku terverifikasi.
    assert result.verified_rw is False


@pytest.mark.asyncio
async def test_probe_rw_sama_baca_tidak_diisi_rw(monkeypatch):
    _patch_driver(monkeypatch, ("private", "private", False, True, True))
    result = await olt_service.probe_snmp_community(_FakeDb(), _body(), _user())
    assert result.community == "private"
    assert result.community_rw is None
    assert result.verified_rw is None


@pytest.mark.asyncio
async def test_probe_cli_gagal_menjawab_jujur(monkeypatch):
    _patch_driver(monkeypatch, RuntimeError("connection refused"))
    with pytest.raises(ValidationAppError) as exc:
        await olt_service.probe_snmp_community(_FakeDb(), _body(), _user())
    assert "manual" in exc.value.message


@pytest.mark.asyncio
async def test_probe_tidak_terbaca_menjawab_jujur(monkeypatch):
    _patch_driver(monkeypatch, (None, None, False, False, None))
    with pytest.raises(ValidationAppError) as exc:
        await olt_service.probe_snmp_community(_FakeDb(), _body(), _user())
    assert "could not be read" in exc.value.message


def test_view_13_ditemukan():
    from app.drivers.zte_c320 import parse_snmp_view

    text = "snmp-server view AllView 1.3 included\nsnmp-server view allview 1.3 included"
    assert parse_snmp_view(text) == "AllView"
    assert parse_snmp_view("snmp-server view sempit 1.3.6.1.2 included") is None


def test_builder_membuat_view_bila_belum_ada():
    from app.drivers.zte_c320 import build_snmp_community_commands

    assert build_snmp_community_commands("ro1", "rw1", None) == [
        "snmp-server view allview 1.3 included",
        "snmp-server community ro1 view allview ro",
        "snmp-server community rw1 view allview rw",
    ]
    assert build_snmp_community_commands("ro1", "rw1", "AllView") == [
        "snmp-server community ro1 view AllView ro",
        "snmp-server community rw1 view AllView rw",
    ]


@pytest.mark.asyncio
async def test_driver_ensure_membuat_bila_belum_ada(monkeypatch):
    """Device tanpa community: driver membuat view+community,
    menyimpan (persist), membaca ulang, dan menguji SNMP."""
    from contextlib import asynccontextmanager

    from app.drivers import zte_c320
    from app.drivers.types import DriverResult

    driver = zte_c320.ZteC320Driver(
        host="192.0.2.9", cli_username="u", cli_password="p",
        cli_protocol="ssh", cli_port=22, snmp_community="public",
        snmp_port=161)
    sent = {}
    reads = {"n": 0}

    @asynccontextmanager
    async def fake_open_cli():
        yield object()

    async def fake_read(cli, command):
        reads["n"] += 1
        if "commands" not in sent:
            return "snmp-server location lab\n"
        ro, rw = sent["commands"][1].split()[2], sent["commands"][2].split()[2]
        return (f"snmp-server community {ro} view allview ro\n"
                f"snmp-server community {rw} view allview rw\n")

    async def fake_send_config(cli, commands, *, persist=False, **kw):
        sent["commands"] = commands
        sent["persist"] = persist
        return DriverResult(success=True, raw_command="", raw_output="")

    class FakeSnmp:
        def __init__(self, *a):
            pass

        async def bulkwalk(self, oid):
            return [(oid, "ZTE")]

    monkeypatch.setattr(driver, "_open_cli", fake_open_cli)
    monkeypatch.setattr(driver, "_read", fake_read)
    monkeypatch.setattr(driver, "_send_config", fake_send_config)
    monkeypatch.setattr(zte_c320, "SnmpTransport", FakeSnmp)

    ro, rw, created, verified, verified_rw = await driver.ensure_snmp_communities()
    assert created is True
    assert verified is True and verified_rw is True
    assert ro and rw and ro != rw
    assert sent["persist"] is True
    assert sent["commands"][0] == "snmp-server view allview 1.3 included"


def _user():
    from types import SimpleNamespace
    return SimpleNamespace(id=1, role="admin")
