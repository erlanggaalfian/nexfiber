"""Ketahanan integrasi perangkat terhadap keluaran aneh (audit area d, 2026-12-03).

Satu baris SNMP/CLI yang rusak tidak boleh menjatuhkan seluruh job sinkron,
posisi hasil decode yang tidak masuk akal tidak boleh menjadi baris PON
karangan, walk SNMP yang tidak maju harus gagal jujur (bukan loop
selamanya), perintah CLI yang menggantung harus timeout, dan rahasia pada
perintah/keluaran CLI tidak boleh masuk hasil driver yang disimpan.
"""

import asyncio
import time

import pytest

from app.core.exceptions import DriverError
from app.drivers.errors import redact_secrets
from app.drivers.transport import snmp as snmp_transport
from app.drivers.transport.snmp import SnmpTransport, _in_subtree
from app.drivers.transport.ssh import SshTransport
from app.drivers.types import DriverResult, debug_log
from app.drivers.zte_c320 import (
    OID_IF_DESCR,
    OID_ONU_PHASE_STATE,
    OID_ONU_RX_POWER,
    ZteC320Driver,
    _dbm,
    _meters,
    _oid_suffix_ints,
    _parse_onu_state,
    _parse_slot_port,
    _parse_vlan_summary,
    _valid_position,
    encode_pon_ifindex,
)


def _driver() -> ZteC320Driver:
    return ZteC320Driver(
        host="192.0.2.1", cli_username="u", cli_password="x", cli_protocol="ssh",
        cli_port=22, snmp_community="c", snmp_port=161,
    )


# --- suffix OID & posisi -----------------------------------------------------

def test_oid_suffix_ints_rejects_malformed():
    base = "1.3.6.1.4.1.3902.1012.3.28.1.1.4"
    assert _oid_suffix_ints(f"{base}.268501248.7", base, 2) == (268501248, 7)
    assert _oid_suffix_ints(f"{base}.abc.7", base, 2) is None
    assert _oid_suffix_ints(f"{base}.268501248", base, 2) is None
    assert _oid_suffix_ints(f"{base}.268501248.7.9", base, 2) is None
    # Tabel sebelah yang berbagi awalan string bukan suffix tabel ini.
    assert _oid_suffix_ints(f"{base}0.1.2", base, 2) is None
    assert _oid_suffix_ints("1.3.6.1.2.1.1.3.0", base, 2) is None


def test_valid_position_bounds():
    assert _valid_position(6, 1, 40)
    assert _valid_position(6, 1)
    assert not _valid_position(-3, 1, 40)   # ifindex di bawah basis skema
    assert not _valid_position(0, 1, 40)
    assert not _valid_position(6, 0, 40)
    assert not _valid_position(6, 1, 0)
    assert not _valid_position(6, 1, 9999)
    assert not _valid_position(999, 1, 40)


async def test_fetch_onu_status_skips_malformed_rows(monkeypatch):
    driver = _driver()
    good_ifx = encode_pon_ifindex(6, 1)

    async def fake_bulkwalk(base_oid):
        assert base_oid == OID_ONU_PHASE_STATE
        return [
            (f"{OID_ONU_PHASE_STATE}.{good_ifx}.40", 3),          # working
            (f"{OID_ONU_PHASE_STATE}.bukan-angka.41", 3),          # suffix rusak
            (f"{OID_ONU_PHASE_STATE}.12345.42", 3),                # ifindex di bawah basis
            (f"{OID_ONU_PHASE_STATE}.{good_ifx}.9999", 3),         # onu_id tak masuk akal
            (f"{OID_ONU_PHASE_STATE}.{good_ifx}.43", "aneh"),      # status tak dikenal
        ]

    monkeypatch.setattr(driver._snmp, "bulkwalk", fake_bulkwalk)
    samples = await driver.fetch_onu_status()
    assert [(s.slot, s.port, s.onu_id, s.status) for s in samples] == [
        (6, 1, 40, "online"),
        (6, 1, 43, "unknown"),  # nilai aneh = unknown jujur, bukan tebakan
    ]


async def test_fetch_optical_skips_malformed_rows(monkeypatch):
    driver = _driver()

    async def fake_bulkwalk(base_oid):
        if base_oid == OID_ONU_RX_POWER:
            return [
                (f"{OID_ONU_RX_POWER}.285279745.1.1", 5470),   # PON 6/1 sah
                (f"{OID_ONU_RX_POWER}.285279745.x.1", 5470),   # suffix rusak
                (f"{OID_ONU_RX_POWER}.256.2.1", 5470),         # slot hasil decode 1, port 0
            ]
        return []

    monkeypatch.setattr(driver._snmp, "bulkwalk", fake_bulkwalk)
    samples = await driver.fetch_optical(None, None)
    assert [(s.slot, s.port, s.onu_id) for s in samples] == [(6, 1, 1)]


async def test_list_pon_ports_skips_broken_ifdescr(monkeypatch):
    driver = _driver()

    async def fake_bulkwalk(base_oid):
        assert base_oid == OID_IF_DESCR
        return [
            (f"{OID_IF_DESCR}.268501248", "gpon-olt_1/1/1"),
            (f"{OID_IF_DESCR}.268501249", "gpon-olt_rusak"),     # bentuk rusak
            (f"{OID_IF_DESCR}.268501250", "gpon-olt_1/999/1"),   # slot tak masuk akal
        ]

    monkeypatch.setattr(driver._snmp, "bulkwalk", fake_bulkwalk)
    ports = await driver.list_pon_ports()
    assert [(p.slot, p.port, p.ifindex) for p in ports] == [(1, 1, 268501248)]


async def test_fetch_onu_metadata_skips_malformed_rows(monkeypatch):
    from app.drivers.zte_c320 import OID_ONU_NAME

    driver = _driver()
    good_ifx = encode_pon_ifindex(6, 1)

    async def fake_bulkwalk(base_oid):
        if base_oid == OID_ONU_NAME:
            return [
                (f"{OID_ONU_NAME}.{good_ifx}.40", "Pelanggan Uji"),
                (f"{OID_ONU_NAME}.rusak.41", "Suffix rusak"),
                (f"{OID_ONU_NAME}.12345.42", "Posisi karangan"),
            ]
        return []

    monkeypatch.setattr(driver._snmp, "bulkwalk", fake_bulkwalk)
    samples = await driver.fetch_onu_metadata()
    assert [(s.slot, s.port, s.onu_id, s.name) for s in samples] == [
        (6, 1, 40, "Pelanggan Uji"),
    ]


def test_parse_slot_port_rejects_garbage():
    assert _parse_slot_port("gpon-olt_1/3/6") == (3, 6)
    assert _parse_slot_port("gpon-onu_1/3/6") == (3, 6)
    with pytest.raises(ValueError):
        _parse_slot_port("gpon-olt_rusak")
    with pytest.raises(ValueError):
        _parse_slot_port("")


# --- parser CLI --------------------------------------------------------------

def test_parse_onu_state_unknown_admin_is_none_not_disabled():
    out = (
        "1/6/1:7     enable       disable      Working      1(GPON)\n"
        "1/6/1:8     disable      disable      DyingGasp    1(GPON)\n"
        "1/6/1:9     ???          disable      Working      1(GPON)\n"
    )
    snaps = _parse_onu_state(out)
    assert [s.admin_state for s in snaps] == ["enabled", "disabled", None]
    assert [s.status for s in snaps] == ["online", "dying_gasp", "online"]


def test_parse_vlan_summary_huge_range_is_clamped():
    out = "All created vlan num: 3\n1-99999999\n"
    vlans = _parse_vlan_summary(out)
    assert vlans[0] == 1 and vlans[-1] == 4094 and len(vlans) == 4094
    assert _parse_vlan_summary("10-5\n") == []  # rentang terbalik dilewati


def test_dbm_and_meters_survive_weird_values():
    assert _dbm("(dbm)") is None
    assert _dbm("") is None
    assert _dbm("-22.106(dbm)") == -22.11
    assert _meters("(km)") is None
    assert _meters("1.83(km)") == 1830


# --- walk SNMP ---------------------------------------------------------------

def test_in_subtree_respects_component_boundary():
    base = "1.3.6.1.4.1.3902.1012.3.28.1.1.4"
    assert _in_subtree(f"{base}.1.2", base)
    assert _in_subtree(base, base)
    assert not _in_subtree(f"{base}0.1.2", base)


class _FakeBulkCmd:
    """bulkCmd palsu: mengembalikan halaman-halaman yang disiapkan tes."""

    def __init__(self, pages):
        self.pages = pages
        self.calls = 0

    async def __call__(self, engine, auth, target, ctx, non_repeaters, max_reps, obj,
                       lexicographicMode=False):
        page = self.pages[min(self.calls, len(self.pages) - 1)]
        self.calls += 1
        return None, None, 0, [[(oid, value)] for oid, value in page]


async def test_bulkwalk_stops_at_subtree_boundary(monkeypatch):
    base = "1.3.6.1.2.1.31.1.1.1.1"
    fake = _FakeBulkCmd([
        [(f"{base}.1", "a"), (f"{base}.2", "b")],
        [(f"{base}0.1", "tabel sebelah")],
    ])
    monkeypatch.setattr(snmp_transport, "bulkCmd", fake)
    rows = await SnmpTransport("192.0.2.1", "c").bulkwalk(base)
    assert rows == [(f"{base}.1", "a"), (f"{base}.2", "b")]


async def test_bulkwalk_non_advancing_agent_fails_honestly(monkeypatch):
    base = "1.3.6.1.2.1.31.1.1.1.1"
    fake = _FakeBulkCmd([[(f"{base}.1", "a")]])  # halaman sama selamanya
    monkeypatch.setattr(snmp_transport, "bulkCmd", fake)
    with pytest.raises(DriverError, match="tidak maju"):
        await SnmpTransport("192.0.2.1", "c").bulkwalk(base)
    assert fake.calls <= 3  # berhenti cepat, bukan loop selamanya


# --- timeout transport CLI ---------------------------------------------------

class _HangingConn:
    def send_command_timing(self, command, **kwargs):
        time.sleep(5)
        return "terlambat"

    def disconnect(self):
        pass


async def test_ssh_send_command_times_out_instead_of_hanging():
    transport = SshTransport(host="192.0.2.1", username="u", password="x")
    transport._conn = _HangingConn()
    with pytest.raises(TimeoutError):
        await transport.send_command("show version-running", timeout_s=0.2)


# --- redaksi rahasia ----------------------------------------------------------

def test_redact_secrets_masks_values():
    cmd = "ssid auth wpa wifi_0/1 wpa2-psk encrypt aes key RahasiaWifi123"
    assert redact_secrets(cmd) == "ssid auth wpa wifi_0/1 wpa2-psk encrypt aes key <REDACTED>"
    assert redact_secrets("pppoe 1 user pelanggan password PppoeRahasia") == \
        "pppoe 1 user pelanggan password <REDACTED>"
    assert redact_secrets("show gpon onu state") == "show gpon onu state"


class _EchoCli:
    """CLI palsu yang menggemakan perintah (seperti send_command_timing
    dengan strip_command=False) lalu menolak perintah WiFi."""

    async def send_command(self, cmd):
        if "key " in cmd:
            return f"{cmd}\n%Error 20202: Invalid input detected"
        return f"{cmd}\n"


async def test_send_config_redacts_secret_everywhere():
    driver = _driver()
    result = await driver._send_config(
        _EchoCli(),
        ["pon-onu-mng gpon-onu_1/6/1:40",
         "ssid auth wpa wifi_0/1 wpa2-psk encrypt aes key RahasiaWifi123"],
    )
    assert not result.success
    for text in (result.raw_command, result.raw_output, result.message):
        assert "RahasiaWifi123" not in text
        assert "<REDACTED>" in text


def test_debug_log_redacts_secrets():
    result = DriverResult(
        success=True,
        raw_command="ssid auth wpa wifi_0/1 wpa2-psk encrypt aes key RahasiaWifi123",
        raw_output="ssid auth wpa wifi_0/1 wpa2-psk encrypt aes key RahasiaWifi123\nOK",
    )
    log = debug_log(result)
    assert "RahasiaWifi123" not in log["command"]
    assert "RahasiaWifi123" not in log["output"]


def test_command_validation_error_is_value_error_subclass():
    # Pemanggil lama menangkap ValueError dari pembangun perintah; subclass
    # ini menjaga kompatibilitas itu sambil memungkinkan handler HTTP
    # membedakannya dari bug pemrograman.
    from app.drivers import zte_onu_actions as za
    from app.drivers.errors import CommandValidationError

    with pytest.raises(CommandValidationError):
        za.validate_vlan(9999)
    with pytest.raises(ValueError):
        za.validate_vlan(9999)


def test_asyncio_import_used():
    # Penjaga sederhana: modul tes ini memang memakai asyncio di atas.
    assert asyncio.iscoroutinefunction(SshTransport.send_command)
