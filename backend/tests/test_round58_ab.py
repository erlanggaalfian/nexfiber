"""Putaran 58: audit backend A (API) dan B (lapisan data).

Fokus: fitur community SNMP otomatis (endpoint probe, parser,
canonical_model, pon_port_count hasil scan) dan sisa helper IPv4
putaran 55-56. Yang dijaga di sini:

- Parser community is not mengarang mode dari nama view/acl
  bertanda hubung dan is not membaca teks bebas di tengah baris
  sebagai konfigurasi community.
- Satu perintah CLI timeout is not menggagalkan seluruh deteksi
  bila perintah cadangan menjawab; kegagalan semua perintah
  tetap menjawab sebab CLI, not "could not be read".
- Probe ter-serial per endpoint dan ber-cooldown kegagalan per
  pengguna (429 + Retry-After), teks galat teredaksi sebelum
  masuk log/respons, dan log menyebut host yang diuji.
- Validasi community dan kredensial probe selaras antar jalur
  masuk (create/update/settings/test/probe).
- Trio IPv4 statis menolak alamat yang is not pernah menjawab
  sebagai host (unspecified, broadcast terbatas, multicast,
  reserved, loopback, mask /0).
- pon_port_count hasil scan is not ditulis ulang tiap siklus
  bila hitungannya is not berubah.
"""
import asyncio
import time
from types import SimpleNamespace

import pytest
from pydantic import ValidationError as PydanticValidationError
from sqlalchemy.dialects import postgresql

from app.core.exceptions import (
    DriverError,
    NotSupportedError,
    TooManyRequestsError,
    ValidationAppError,
)
from app.core.ipv4 import (
    StaticIpv4Error,
    normalize_ipv4,
    normalize_netmask,
    normalize_static_ipv4,
)
from app.drivers.registry import canonical_model
from app.drivers.zte_c320 import ZteC320Driver, parse_snmp_communities
from app.repositories import onu_repo
from app.schemas.olt import (
    OltCreate,
    OltTestRequest,
    OltUpdate,
    SnmpCommunityProbeRequest,
)
from app.schemas.olt_settings import OltSettingsUpdate
from app.services import olt_service, sync_service

# --- Parser community ---

def test_parser_acl_bertanda_hubung_bukan_mode():
    """`acl rw-list ro`: mode baris adalah ro; "rw" di dalam nama
    acl is not boleh terbaca sebagai community tulis."""
    text = "snmp-server community public view allview acl rw-list ro"
    assert parse_snmp_communities(text) == ("public", None)


def test_parser_view_bertanda_hubung_bukan_mode():
    text = "snmp-server community private view ro-view rw"
    assert parse_snmp_communities(text) == ("private", "private")


def test_parser_teks_bebas_di_tengah_baris_bukan_community():
    """Running-config penuh contains deskripsi bebas: frasa yang sama
    di tengah baris not konfigurasi community aktif."""
    text = """
interface gei_1/5/1
 description snmp-server community palsu ro
no snmp-server community lama ro
! snmp-server community komentar rw
"""
    assert parse_snmp_communities(text) == (None, None)


def test_parser_baris_berindentasi_tetap_terbaca():
    text = "  snmp-server community public view allview ro"
    assert parse_snmp_communities(text) == ("public", None)


def test_parser_bentuk_wng_tetap_terbaca():
    text = """
snmp-server community public view allview ro
snmp-server community private view allview rw
"""
    assert parse_snmp_communities(text) == ("public", "private")


# --- fetch_snmp_communities: perintah cadangan sesudah kegagalan ---

class _FakeCli:
    def __init__(self, behavior):
        self.behavior = behavior

    async def show(self, command, read_timeout=60):
        result = self.behavior[command]
        if isinstance(result, Exception):
            raise result
        return result


class _FakeCliSession:
    def __init__(self, cli):
        self.cli = cli

    async def __aenter__(self):
        return self.cli

    async def __aexit__(self, *exc):
        return False


def _driver_with_cli(monkeypatch, behavior):
    driver = ZteC320Driver(
        host="192.0.2.1", cli_username="u", cli_password="p",
        cli_protocol="ssh", cli_port=22, snmp_community="public",
        snmp_port=161)
    monkeypatch.setattr(driver, "_open_cli",
                        lambda: _FakeCliSession(_FakeCli(behavior)))
    return driver


@pytest.mark.asyncio
async def test_fetch_perintah_pertama_timeout_cadangan_menjawab(monkeypatch):
    driver = _driver_with_cli(monkeypatch, {
        "show running-config | include snmp-server community":
            DriverError("Timeout reading OLT output"),
        "show snmp config": "snmp-server community public ro",
        "show running-config": "tidak dipanggil",
    })
    assert await driver.fetch_snmp_communities() == ("public", None)


@pytest.mark.asyncio
async def test_fetch_semua_perintah_gagal_menjawab_sebab_cli(monkeypatch):
    driver = _driver_with_cli(monkeypatch, {
        "show running-config | include snmp-server community":
            DriverError("Timeout reading OLT output"),
        "show snmp config": DriverError("Timeout reading OLT output"),
        "show running-config": DriverError("Timeout reading OLT output"),
    })
    with pytest.raises(DriverError):
        await driver.fetch_snmp_communities()


@pytest.mark.asyncio
async def test_fetch_keluaran_galat_perangkat_tidak_terbaca(monkeypatch):
    driver = _driver_with_cli(monkeypatch, {
        "show running-config | include snmp-server community":
            "%Error 20206: Unrecognized command",
        "show snmp config": "%Error 20206: Unrecognized command",
        "show running-config": "%Error 20206: Unrecognized command",
    })
    # Putaran 320 D2: ketiga perintah %Error bukan bukti
    # konfigurasi kosong; galat CLI terakhir dilempar sesuai
    # docstring _read_snmp_config.
    with pytest.raises(DriverError):
        await driver.fetch_snmp_communities()


@pytest.mark.asyncio
async def test_fetch_keluaran_terbaca_tanpa_community_tidak_menyerah(monkeypatch):
    """Satu perintah terbaca utuh tanpa community adalah bukti
    konfigurasi memang is not memuatnya; timeout perintah lain
    is not mengubah jawaban itu menjadi kegagalan CLI."""
    driver = _driver_with_cli(monkeypatch, {
        "show running-config | include snmp-server community":
            "hostname WNG\nvlan 15",
        "show snmp config": DriverError("Timeout reading OLT output"),
        "show running-config": "%Error 20206: Unrecognized command",
    })
    assert await driver.fetch_snmp_communities() == (None, None)


# --- canonical_model ---

@pytest.mark.parametrize("raw,expected", [
    ("ZXA10", "ZXA10"),
    ("---", "---"),
    ("ZXA10 C300", "C300"),
    ("c320", "C320"),
])
def test_canonical_model_tidak_pernah_kosong_untuk_isian(raw, expected):
    assert canonical_model("zte", raw) == expected


# --- Skema probe dan community ---

def test_probe_skema_menolak_model_dan_username_spasi_saja():
    with pytest.raises(PydanticValidationError):
        SnmpCommunityProbeRequest(
            host="192.0.2.9", model="   ",
            cli_username="admin", cli_password="secret")
    with pytest.raises(PydanticValidationError):
        SnmpCommunityProbeRequest(
            host="192.0.2.9", model="C300",
            cli_username="   ", cli_password="secret")


def test_probe_skema_strip_username_dan_menerima_password_panjang():
    body = SnmpCommunityProbeRequest(
        host="192.0.2.9", model="C300",
        cli_username=" admin ", cli_password="x" * 300)
    assert body.cli_username == "admin"
    assert len(body.cli_password) == 300


def _create_body(**over):
    body = {
        "name": "SMG", "host": "192.0.2.2", "vendor": "zte",
        "model": "C300", "cli_username": "u", "cli_password": "p",
        "snmp_community": "public",
    }
    body.update(over)
    return OltCreate(**body)


def test_community_distrip_di_semua_jalur_masuk():
    assert _create_body(snmp_community=" public ").snmp_community == "public"
    assert _create_body(snmp_community_rw="  ").snmp_community_rw == ""
    assert OltUpdate(snmp_community=" public ").snmp_community == "public"
    assert OltUpdate(snmp_community="  ").snmp_community == ""
    assert OltTestRequest(
        host="192.0.2.2", snmp_community=" public ").snmp_community == "public"
    assert OltSettingsUpdate(
        snmp_community=" public ").snmp_community == "public"
    assert OltSettingsUpdate(
        snmp_community_rw=" ").snmp_community_rw == ""


def test_community_spasi_saja_ditolak_di_jalur_wajib():
    with pytest.raises(PydanticValidationError):
        _create_body(snmp_community="   ")
    with pytest.raises(PydanticValidationError):
        OltTestRequest(host="192.0.2.2", snmp_community="   ")


# --- Service probe ---

class _FakeDb:
    def __init__(self):
        self.committed = False

    async def commit(self):
        self.committed = True

    async def scalar(self, *_a, **_kw):
        # Probe jendela zombie (182 C3): tidak ada job timeout.
        return None


def _probe_body(**over):
    body = {
        "host": "192.0.2.9", "vendor": "zte", "model": "ZXA10 C300",
        "cli_protocol": "ssh", "cli_port": 22,
        "cli_username": "admin", "cli_password": "secret",
    }
    body.update(over)
    return SnmpCommunityProbeRequest(**body)


def _patch_probe(monkeypatch, behavior):
    """behavior: hasil fetch, Exception, or callable hitungan."""
    logs = []
    calls = {"count": 0, "kwargs": []}

    class FakeDriver:
        def __init__(self, **kw):
            calls["kwargs"].append(kw)

        async def fetch_snmp_communities(self):
            calls["count"] += 1
            result = behavior() if callable(behavior) else behavior
            if isinstance(result, Exception):
                raise result
            return result

        async def ensure_snmp_communities(self, snmp_port=161, snmp_version="2c"):
            ro, rw = await self.fetch_snmp_communities()
            return ro, rw, False, True, None

    import app.drivers.registry as registry
    monkeypatch.setattr(registry, "get_driver_class", lambda v, m: FakeDriver)
    from contextlib import asynccontextmanager as _acm

    @_acm
    async def _free_cli_lock(_dkey):
        yield True

    monkeypatch.setattr(olt_service, "olt_cli_lock", _free_cli_lock)


    async def fake_log(*a, **kw):
        logs.append(kw)

    monkeypatch.setattr(olt_service, "log_activity", fake_log)
    return calls, logs


@pytest.mark.asyncio
async def test_probe_cooldown_kegagalan_per_pengguna(monkeypatch):
    calls, _logs = _patch_probe(monkeypatch, RuntimeError("connection refused"))
    user1 = SimpleNamespace(id=1, role="admin")
    user2 = SimpleNamespace(id=2, role="admin")
    with pytest.raises(ValidationAppError):
        await olt_service.probe_snmp_community(_FakeDb(), _probe_body(), user1)
    with pytest.raises(TooManyRequestsError) as exc:
        await olt_service.probe_snmp_community(_FakeDb(), _probe_body(), user1)
    assert exc.value.headers.get("Retry-After")
    assert calls["count"] == 1  # sesi CLI kedua tidak dibuka
    # Pengguna lain tidak ikut ter-cooldown oleh kegagalan user1.
    with pytest.raises(ValidationAppError):
        await olt_service.probe_snmp_community(_FakeDb(), _probe_body(), user2)
    assert calls["count"] == 2


@pytest.mark.asyncio
async def test_probe_keberhasilan_membersihkan_cooldown(monkeypatch):
    state = {"fail": True}

    def behavior():
        return RuntimeError("connection refused") if state["fail"] \
            else ("public", None)

    _patch_probe(monkeypatch, behavior)
    user = SimpleNamespace(id=1, role="admin")
    with pytest.raises(ValidationAppError):
        await olt_service.probe_snmp_community(_FakeDb(), _probe_body(), user)
    # Jendela cooldown lewat: keberhasilan berikutnya membersihkan
    # catatan kegagalan, kegagalan sesudahnya kembali menjawab 422
    # (bukan 429 warisan kegagalan lama).
    for key in list(olt_service._probe_failure_at):
        olt_service._probe_failure_at[key] = (
            time.monotonic() - olt_service.PROBE_FAILURE_COOLDOWN_S - 1)
    state["fail"] = False
    result = await olt_service.probe_snmp_community(_FakeDb(), _probe_body(), user)
    assert result.community == "public"
    assert not olt_service._probe_failure_at
    state["fail"] = True
    with pytest.raises(ValidationAppError):
        await olt_service.probe_snmp_community(_FakeDb(), _probe_body(), user)


@pytest.mark.asyncio
async def test_probe_galat_teredaksi_dan_log_menyebut_host(monkeypatch):
    _calls, logs = _patch_probe(
        monkeypatch,
        RuntimeError("login gagal community=rahasia9 password=hunter2"))
    with pytest.raises(ValidationAppError) as exc:
        await olt_service.probe_snmp_community(
            _FakeDb(), _probe_body(), SimpleNamespace(id=1, role="admin"))
    assert "rahasia9" not in exc.value.message
    assert "hunter2" not in exc.value.message
    assert logs and logs[0]["success"] is False
    assert "rahasia9" not in logs[0]["raw_output"]
    assert "192.0.2.9" in logs[0]["raw_output"]


@pytest.mark.asyncio
async def test_probe_log_keberhasilan_menyebut_host_tanpa_community(monkeypatch):
    _calls, logs = _patch_probe(monkeypatch, ("rahasia9", None))
    result = await olt_service.probe_snmp_community(
        _FakeDb(), _probe_body(), SimpleNamespace(id=1, role="admin"))
    assert result.community == "rahasia9"
    assert logs and logs[0]["success"] is True
    assert "192.0.2.9" in logs[0]["raw_output"]
    assert "rahasia9" not in logs[0]["raw_output"]


@pytest.mark.asyncio
async def test_probe_enable_password_kosong_menjadi_none(monkeypatch):
    calls, _logs = _patch_probe(monkeypatch, ("public", None))
    await olt_service.probe_snmp_community(
        _FakeDb(), _probe_body(cli_enable_password=""),
        SimpleNamespace(id=1, role="admin"))
    assert calls["kwargs"][0]["cli_enable_password"] is None


@pytest.mark.asyncio
async def test_probe_driver_belum_didukung_tetap_501_dan_tercatat(monkeypatch):
    logs = []

    import app.drivers.registry as registry

    def _raise(v, m):
        raise NotSupportedError(
            f"Driver untuk vendor={v!r} model={m!r} belum didukung")

    monkeypatch.setattr(registry, "get_driver_class", _raise)
    from contextlib import asynccontextmanager as _acm

    @_acm
    async def _free_cli_lock(_dkey):
        yield True

    monkeypatch.setattr(olt_service, "olt_cli_lock", _free_cli_lock)


    async def fake_log(*a, **kw):
        logs.append(kw)

    monkeypatch.setattr(olt_service, "log_activity", fake_log)
    with pytest.raises(NotSupportedError):
        await olt_service.probe_snmp_community(
            _FakeDb(), _probe_body(vendor="cdata", model="FD1608"),
            SimpleNamespace(id=1, role="admin"))
    assert logs and logs[0]["success"] is False
    assert "192.0.2.9" in logs[0]["raw_output"]


@pytest.mark.asyncio
async def test_probe_endpoint_sama_disserialkan(monkeypatch):
    active = {"now": 0, "max": 0}

    class SlowDriver:
        def __init__(self, **kw):
            pass

        async def fetch_snmp_communities(self):
            active["now"] += 1
            active["max"] = max(active["max"], active["now"])
            await asyncio.sleep(0.05)
            active["now"] -= 1
            return "public", None

        async def ensure_snmp_communities(self, snmp_port=161, snmp_version="2c"):
            ro, rw = await self.fetch_snmp_communities()
            return ro, rw, False, True, None

    import app.drivers.registry as registry
    monkeypatch.setattr(registry, "get_driver_class", lambda v, m: SlowDriver)
    from contextlib import asynccontextmanager as _acm

    @_acm
    async def _free_cli_lock(_dkey):
        yield True

    monkeypatch.setattr(olt_service, "olt_cli_lock", _free_cli_lock)


    async def fake_log(*a, **kw):
        return None

    monkeypatch.setattr(olt_service, "log_activity", fake_log)
    results = await asyncio.gather(
        olt_service.probe_snmp_community(
            _FakeDb(), _probe_body(), SimpleNamespace(id=1, role="admin")),
        olt_service.probe_snmp_community(
            _FakeDb(), _probe_body(), SimpleNamespace(id=2, role="admin")),
    )
    assert [r.community for r in results] == ["public", "public"]
    assert active["max"] == 1


# --- Trio IPv4 statis ---

@pytest.mark.parametrize("ip,mask,gw", [
    ("0.0.0.0", "255.255.255.255", "198.51.100.1"),
    ("255.255.255.255", "255.255.255.255", "198.51.100.1"),
    ("224.0.0.5", "255.255.255.0", "224.0.0.1"),
    ("240.0.0.5", "255.255.255.0", "240.0.0.1"),
    ("127.0.0.5", "255.0.0.0", "127.0.0.1"),
    ("198.51.100.5", "255.255.255.255", "255.255.255.255"),
    ("198.51.100.5", "255.255.255.255", "127.0.0.1"),
    ("198.51.100.5", "0.0.0.0", "198.51.100.1"),
])
def test_trio_menolak_alamat_bukan_host(ip, mask, gw):
    with pytest.raises(StaticIpv4Error):
        normalize_static_ipv4(ip, mask, gw)


def test_trio_sah_tetap_lolos():
    assert normalize_static_ipv4(
        "198.51.100.10", "255.255.255.0", "198.51.100.1") == (
        "198.51.100.10", "255.255.255.0", "198.51.100.1")
    # /31 RFC 3021: kedua alamat adalah host sah.
    assert normalize_static_ipv4(
        "198.51.100.0", "255.255.255.254", "198.51.100.1") == (
        "198.51.100.0", "255.255.255.254", "198.51.100.1")
    # /32 dengan gateway on-link di luar subnet tetap sah.
    assert normalize_static_ipv4(
        "198.51.100.10", "255.255.255.255", "203.0.113.1") == (
        "198.51.100.10", "255.255.255.255", "203.0.113.1")


def test_normalize_ipv4_menolak_bukan_host_tetapi_dns_loopback_lolos():
    with pytest.raises(StaticIpv4Error):
        normalize_ipv4("0.0.0.0", "DNS")
    with pytest.raises(StaticIpv4Error):
        normalize_ipv4("224.0.0.1", "DNS")
    assert normalize_ipv4("127.0.0.1", "DNS") == "127.0.0.1"
    with pytest.raises(StaticIpv4Error):
        normalize_netmask("0.0.0.0")


# --- Lapisan data: pon_port_count dan pemegang IP manajemen ---

@pytest.mark.asyncio
async def test_upsert_port_tidak_menulis_ulang_bila_hitung_sama():
    from datetime import UTC, datetime

    executed = []

    class FakeSession:
        async def execute(self, stmt):
            executed.append(stmt)

    await sync_service._upsert_pon_ports(
        FakeSession(), 7, {(2, 1): 101}, datetime.now(UTC))
    update_sql = str(executed[-1].compile(
        dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
    assert "pon_port_count" in update_sql
    assert "IS DISTINCT FROM" in update_sql


@pytest.mark.asyncio
async def test_pemegang_ip_manajemen_tanpa_btrim_inet():
    """ip_address adalah kolom INET: btrim(inet) is not terdefinisi
    di Postgres (suite server putaran 58 membuktikannya), dan INET
    sudah kanonis saat simpan. Penjaga ini memastikan perbandingan
    langsung is not diganti btrim seperti pemegang WAN (String)."""
    captured = {}

    class FakeDb:
        async def scalar(self, stmt):
            captured["stmt"] = stmt
            return None

    await onu_repo.static_mgmt_ip_holder(FakeDb(), 1, "198.51.100.5", 100, 7)
    sql = str(captured["stmt"].compile(dialect=postgresql.dialect()))
    assert "btrim" not in sql.lower()
    assert "ip_address" in sql.lower()
