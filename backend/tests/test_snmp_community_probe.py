"""Deteksi otomatis community SNMP lewat CLI (keputusan pemilik 2026-12-05).

Community dibaca dari konfigurasi perangkat sesudah operator
membuktikan akses SSH/Telnet; opsi manual tetap ada di formulir.
Parser tidak boleh menebak: baris terenkripsi dilewati, rw dipakai
sebagai baca hanya bila ro tidak ada.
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
    """Sintaks perangkat nyata (OLT WNG 2026-12-05): view di antara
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


def _body():
    return SnmpCommunityProbeRequest(
        host="192.0.2.9", vendor="zte", model="ZXA10 C300",
        cli_protocol="ssh", cli_port=22,
        cli_username="admin", cli_password="secret")


def _patch_driver(monkeypatch, result):
    class FakeDriver:
        def __init__(self, **kw):
            self.kw = kw

        async def fetch_snmp_communities(self):
            if isinstance(result, Exception):
                raise result
            return result

    monkeypatch.setattr(
        "app.drivers.registry.get_driver_class", lambda v, m: FakeDriver)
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
    _patch_driver(monkeypatch, ("public", "rahasia1"))
    result = await olt_service.probe_snmp_community(_FakeDb(), _body(), _user())
    assert result.community == "public"
    assert result.community_rw == "rahasia1"


@pytest.mark.asyncio
async def test_probe_rw_sama_baca_tidak_diisi_rw(monkeypatch):
    _patch_driver(monkeypatch, ("private", "private"))
    result = await olt_service.probe_snmp_community(_FakeDb(), _body(), _user())
    assert result.community == "private"
    assert result.community_rw is None


@pytest.mark.asyncio
async def test_probe_cli_gagal_menjawab_jujur(monkeypatch):
    _patch_driver(monkeypatch, RuntimeError("connection refused"))
    with pytest.raises(ValidationAppError) as exc:
        await olt_service.probe_snmp_community(_FakeDb(), _body(), _user())
    assert "manual" in exc.value.message


@pytest.mark.asyncio
async def test_probe_tidak_terbaca_menjawab_jujur(monkeypatch):
    _patch_driver(monkeypatch, (None, None))
    with pytest.raises(ValidationAppError) as exc:
        await olt_service.probe_snmp_community(_FakeDb(), _body(), _user())
    assert "tidak terbaca" in exc.value.message


def _user():
    from types import SimpleNamespace
    return SimpleNamespace(id=1)
