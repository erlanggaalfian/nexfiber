"""Ketahanan integrasi device terhadap keluaran aneh (audit area d, 2026-12-03).

Satu baris SNMP/CLI yang rusak is not boleh menjatuhkan seluruh job sinkron,
posisi hasil decode yang is not masuk akal is not boleh menjadi baris PON
karangan, walk SNMP yang is not maju must be gagal jujur (not loop
selamanya), perintah CLI yang menggantung must be timeout, dan rahasia pada
perintah/keluaran CLI is not boleh masuk hasil driver yang disimpan.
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
    OID_IF_NAME,
    OID_ONU_PHASE_STATE,
    OID_ONU_RX_POWER,
    OID_ONU_SERIAL,
    ZteC320Driver,
    _dbm,
    _duration_seconds,
    _meters,
    _oid_suffix_ints,
    _parse_cards,
    _parse_onu_detail_info,
    _parse_onu_state,
    _parse_port_status,
    _parse_processor,
    _parse_slot_port,
    _parse_unconfigured,
    _parse_vlan_summary,
    _rx_dbm,
    _snmp_text,
    _tx_dbm,
    _valid_position,
    encode_pon_ifindex,
    parse_uplink_config,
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
        if base_oid == OID_ONU_SERIAL:
            return [(f"{OID_ONU_SERIAL}.{good_ifx}.40", "ZTEGC0000040")]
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
    # Serial terlampir dari walk serial sejajar; posisi tanpa baris
    # serial not verified ("").
    assert samples[0].serial_number == "ZTEGC0000040"
    assert samples[1].serial_number == "" 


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


async def test_list_pon_ports_skips_broken_ifname(monkeypatch):
    """ifName adalah sumber utama daftar PON (di C320 produksi ifDescr port
    GPON berisi deskripsi operator, not nama interface — terverifikasi WNG
    2026-12-02, sama seperti fetch_pon_oper_states). Baris ifName yang rusak
    or berposisi mustahil dilewati, dan ifDescr is not dikonsultasikan
    selama ifName menghasilkan port."""
    driver = _driver()
    calls = []

    async def fake_bulkwalk(base_oid):
        calls.append(base_oid)
        if base_oid == OID_IF_NAME:
            return [
                (f"{OID_IF_NAME}.268501248", "gpon_1/1/1"),
                (f"{OID_IF_NAME}.268501249", "gpon_rusak"),      # bentuk rusak
                (f"{OID_IF_NAME}.268501250", "gpon_1/999/1"),    # slot tak masuk akal
            ]
        return [(f"{OID_IF_DESCR}.268501251", "gpon-olt_1/1/2")]

    monkeypatch.setattr(driver._snmp, "bulkwalk", fake_bulkwalk)
    ports = await driver.list_pon_ports()
    assert [(p.slot, p.port, p.ifindex) for p in ports] == [(1, 1, 268501248)]
    assert calls == [OID_IF_NAME]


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
    # Putaran 149 D2: rentang korup tidak lagi di-clamp menjadi
    # VLAN karangan 1..4094; tokennya dilewati (tidak terbaca),
    # dan anti-gantung tetap berlaku karena rentang sah terbatas
    # 4094 anggota.
    out = "All created vlan num: 3\n1-99999999\n"
    assert _parse_vlan_summary(out) == []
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
    with pytest.raises(DriverError, match="does not strictly increase"):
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
    # Timeout tengah perintah dinormalisasi menjadi DriverError supaya
    # isolasi fase job (except DriverError) benar-benar menahannya.
    with pytest.raises(DriverError):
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


class _SecurityMgmtCli:
    """CLI palsu: security-mgmt web ditolak dengan keluaran terkonfigurasi."""

    def __init__(self, reject_output: str):
        self.reject_output = reject_output

    async def send_command(self, cmd):
        if cmd.startswith("security-mgmt"):
            return f"{cmd}\n{self.reject_output}"
        return f"{cmd}\n"


@pytest.mark.asyncio
async def test_send_config_unsupported_ok_skips_ont_63990_only():
    # FiberHome HG6045F3 menolak ME security-mgmt (63990): aturan
    # web dilewati dan dicatat, urutan tetap sukses.
    driver = _driver()
    web = ("security-mgmt 1 state enable mode forward "
           "ingress-type wan protocol web")
    result = await driver._send_config(
        _SecurityMgmtCli(
            "%Code 63990-GPONRM : ONT return error:command "
            "processing error."),
        ["pon-onu-mng gpon-onu_1/1/6:12", web, "exit"],
        unsupported_ok=frozenset({web}))
    assert result.success
    assert "security-mgmt" in result.message


@pytest.mark.asyncio
async def test_send_config_unsupported_ok_syntax_error_still_fails():
    # Penolakan sintaks bukan bukti ME tidak didukung: tetap gagal
    # (putaran 179 D5 tidak dilemahkan).
    driver = _driver()
    web = ("security-mgmt 1 state enable mode forward "
           "ingress-type wan protocol web")
    result = await driver._send_config(
        _SecurityMgmtCli("%Error 20202: Invalid input detected"),
        ["pon-onu-mng gpon-onu_1/1/6:12", web, "exit"],
        unsupported_ok=frozenset({web}))
    assert not result.success
    assert "security-mgmt" in result.message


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


# --- batas nilai ukur device (audit area d, 2026-12-03 15:50) --------------
# Nilai sentinel/artefak di luar rentang fisik tidak boleh tersimpan:
# kolom Numeric(5,2)/Numeric(6,2) meledak pada nilai raksasa dan
# menggagalkan seluruh transaksi sinkron, dan nilai mustahil yang
# lolos tampil sebagai pengukuran karangan.

def test_dbm_rejects_non_finite_and_out_of_range():
    assert _dbm("nan") is None
    assert _dbm("inf") is None
    assert _dbm("-inf") is None
    assert _rx_dbm("-12345.6") is None      # meledakkan Numeric(6,2) bila lolos
    assert _rx_dbm("-41.0") is None         # di bawah lantai decoder SNMP
    assert _rx_dbm("-30.46") == -30.46      # ONU working nyata terlemah terukur
    assert _rx_dbm("-0.5") == -0.5          # terlalu kuat tetap pengukuran sah
    assert _tx_dbm("2.5") == 2.5
    assert _tx_dbm("999") is None
    assert _tx_dbm("-50") is None


def test_meters_rejects_negative_huge_and_non_finite():
    assert _meters("-5 m") is None
    assert _meters("999999 m") is None
    assert _meters("inf(km)") is None       # int(inf) meledak tanpa penjaga
    assert _meters("1832 m") == 1832
    # 0 m = ONU belum ter-ranging, bukan jarak fisik (putaran 10).
    assert _meters("0 m") is None


def test_detail_info_bounds_temperature_and_voltage():
    out = (
        "Phase state : working\n"
        "Temperature : 2147483647\n"
        "Supply voltage : 999.9\n"
        "Rx optical power : -22.5\n"
    )
    detail = _parse_onu_detail_info(out)
    assert detail.temperature_c is None     # sentinel, bukan temperature
    assert detail.voltage_v is None
    assert detail.rx_power_dbm == -22.5
    ok = _parse_onu_detail_info("Temperature : 45.5\nSupply voltage : 3.3\n")
    assert ok.temperature_c == 45.5 and ok.voltage_v == 3.3


def test_processor_pct_and_slot_bounds():
    out = (
        "1 1 2 10% 9% 8% 1024 40%\n"
        "1 1 3 999% 9% 8% 1024 9999%\n"     # persen mustahil -> None per nilai
        "1 1 999 10% 9% 8% 1024 40%\n"      # slot karangan -> baris dilewati
    )
    load = _parse_processor(out)
    assert load[2] == (10.0, 40.0)
    assert load[3] == (None, None)
    assert 999 not in load


def test_cards_reject_impossible_slot_and_port_count():
    out = (
        "1 1 2 GTGH GTGH 16 V1.0 V2.0 INSERVICE\n"
        "1 1 3 GTGH GTGH 99999 V1.0 V2.0 INSERVICE\n"  # probe uplink akan meledak
        "1 1 999 GTGH GTGH 16 V1.0 V2.0 INSERVICE\n"
    )
    cards = _parse_cards(out)
    assert [(c.slot, c.port_count) for c in cards] == [(2, 16)]


def test_cli_parsers_skip_impossible_positions():
    state = (
        "1/6/1:7     enable       disable      Working      1(GPON)\n"
        "1/999/1:8   enable       disable      Working      1(GPON)\n"
        "1/6/1:9999  enable       disable      Working      1(GPON)\n"
    )
    assert [(s.slot, s.port, s.onu_id) for s in _parse_onu_state(state)] == [(6, 1, 7)]
    uncfg = "gpon-onu_1/6/1:1  FHTTC1966825  ALL-ONT\ngpon-onu_1/999/1:1  FHTTC0000001  ALL-ONT\n"
    assert [(u.slot, u.port) for u in _parse_unconfigured(uncfg)] == [(6, 1)]


def test_port_status_skips_impossible_pvid():
    out = (
        "gei_1/3/1      optical  1       enable     auto    full  disable activate   down\n"
        "gei_1/3/2      optical  99999   enable     auto    full  disable activate   down\n"
    )
    rows = _parse_port_status(out)
    assert [(r.name, r.pvid) for r in rows] == [("gei_1/3/1", 1)]


def test_uplink_config_bounds_mtu_and_pvid():
    cfg = (
        "interface gei_1/3/1\n"
        " mtu 99999999\n"
        " switchport vlan 99999 untag\n"
        " exit\n"
        "interface gei_1/3/2\n"
        " mtu 9000\n"
        " switchport vlan 100 untag\n"
        " exit\n"
    )
    parsed = parse_uplink_config(cfg)
    assert parsed["gei_1/3/1"]["mtu"] is None
    assert parsed["gei_1/3/1"]["pvid"] is None
    assert parsed["gei_1/3/2"]["mtu"] == 9000
    # Daftar untag bukan PVID: PVID hanya dari switchport default vlan.
    assert parsed["gei_1/3/2"]["pvid"] is None
    assert parsed["gei_1/3/2"]["untagged_vlans"] == "100"


def test_duration_seconds_rejects_impossible_clock():
    assert _duration_seconds("04:31:22") == 4 * 3600 + 31 * 60 + 22
    assert _duration_seconds("04:99:22") is None
    assert _duration_seconds("04:31:99") is None
    assert _duration_seconds("12 day 04:31:22") == 12 * 86400 + 4 * 3600 + 31 * 60 + 22


async def test_snmp_health_bounds_sentinel_temperature_and_uptime(monkeypatch):
    from app.drivers.zte_c320 import OID_OLT_TEMPERATURE, OID_SYS_UPTIME

    driver = _driver()
    answers = {
        OID_OLT_TEMPERATURE: [(f"{OID_OLT_TEMPERATURE}.0", 2147483647)],
        OID_SYS_UPTIME: [(f"{OID_SYS_UPTIME}.0", "nan")],
    }

    async def fake_bulkwalk(base_oid):
        return answers.get(base_oid, [])

    monkeypatch.setattr(driver._snmp, "bulkwalk", fake_bulkwalk)
    assert await driver._snmp_temperature_c() is None
    assert await driver._snmp_uptime_seconds() is None
    answers[OID_OLT_TEMPERATURE] = [(f"{OID_OLT_TEMPERATURE}.0", 45)]
    answers[OID_SYS_UPTIME] = [(f"{OID_SYS_UPTIME}.0", 360000)]
    assert await driver._snmp_temperature_c() == 45.0
    assert await driver._snmp_uptime_seconds() == 3600


async def test_provisioning_bounds_distance_and_kbps(monkeypatch):
    from app.drivers.zte_c320 import (
        OID_ONU_DISTANCE,
        OID_ONU_GEMPORT_DOWN_PROFILE_REF,
        OID_ONU_SERVICE_PORT_VLAN,
        OID_ONU_TCONT_PROFILE_REF,
        OID_TCONT_PROFILE_MAX_KBPS,
        OID_TCONT_PROFILE_NAME,
        OID_TRAFFIC_PROFILE_NAME,
        OID_TRAFFIC_PROFILE_PIR_KBPS,
    )

    driver = _driver()
    pon = encode_pon_ifindex(6, 1)

    async def fake_bulkwalk(base_oid):
        if base_oid == OID_TCONT_PROFILE_NAME:
            return [(f"{base_oid}.11", "PAKET20_UP")]
        if base_oid == OID_TCONT_PROFILE_MAX_KBPS:
            return [(f"{base_oid}.11", 2147483647)]  # sentinel agen
        if base_oid == OID_TRAFFIC_PROFILE_NAME:
            return [(f"{base_oid}.12", "PAKET20_DN")]
        if base_oid == OID_TRAFFIC_PROFILE_PIR_KBPS:
            return [(f"{base_oid}.12", 20000)]
        if base_oid == OID_ONU_TCONT_PROFILE_REF:
            return [(f"{base_oid}.{pon}.40.1", 11)]
        if base_oid == OID_ONU_GEMPORT_DOWN_PROFILE_REF:
            return [(f"{base_oid}.{pon}.40.1", 12)]
        if base_oid == OID_ONU_SERVICE_PORT_VLAN:
            return [(f"{base_oid}.{pon}.40.1.100", 100)]
        if base_oid == OID_ONU_DISTANCE:
            # Index skema 2 untuk PON 6/1 = 285279745; jarak negatif rusak.
            return [(f"{base_oid}.285279745.40", -50)]
        return []

    monkeypatch.setattr(driver._snmp, "bulkwalk", fake_bulkwalk)
    prov = await driver.fetch_provisioning()
    by_name = {p.name: p.kbps for p in prov.profiles}
    assert by_name == {"PAKET20_UP": None, "PAKET20_DN": 20000}
    assert [(o.slot, o.port, o.onu_id, o.distance_m) for o in prov.onus] == [(6, 1, 40, None)]


def test_snmp_text_decodes_utf8_and_strips_controls():
    from pysnmp.hlapi.asyncio import OctetString

    assert _snmp_text(OctetString("Pelanggan Élan".encode("utf-8"))) == "Pelanggan Élan"
    assert _snmp_text(OctetString(b"nama\ninjeksi")) == "nama injeksi"
    assert _snmp_text(OctetString(b"\xff\xfeabc")) == "ÿþabc"  # fallback latin-1 lama
    assert _snmp_text(None) is None  # putaran 320 D1: tidak terbaca, bukan ""
    assert _snmp_text("teks polos") == "teks polos"


async def test_bulkwalk_total_deadline_fails_honestly(monkeypatch):
    base = "1.3.6.1.2.1.31.1.1.1.1"
    fake = _FakeBulkCmd([[(f"{base}.1", "a")]])
    monkeypatch.setattr(snmp_transport, "bulkCmd", fake)
    monkeypatch.setattr(snmp_transport, "MAX_WALK_SECONDS", -1.0)
    with pytest.raises(DriverError, match="exceeds"):
        await SnmpTransport("192.0.2.1", "c").bulkwalk(base)
    assert fake.calls == 0


class _HangingDisconnectConn:
    def disconnect(self):
        time.sleep(5)


async def test_ssh_disconnect_does_not_hang(monkeypatch):
    from app.drivers.transport import ssh as ssh_transport

    monkeypatch.setattr(ssh_transport, "DISCONNECT_TIMEOUT_S", 0.2)
    transport = SshTransport(host="192.0.2.1", username="u", password="x")
    transport._conn = _HangingDisconnectConn()
    start = time.monotonic()
    await transport.disconnect()
    assert time.monotonic() - start < 2
    assert transport._conn is None


def test_redact_secrets_covers_colon_and_community_forms():
    assert redact_secrets("Password: Rahasia123") == "Password <REDACTED>"
    assert redact_secrets("snmp community=KomunitasRahasia") == \
        "snmp community <REDACTED>"
    # "psk" bukan kata kunci: nilai rahasia WiFi mengikuti "key".
    assert redact_secrets("ssid auth wpa wifi_0/1 wpa2-psk encrypt aes key KunciRahasia") == \
        "ssid auth wpa wifi_0/1 wpa2-psk encrypt aes key <REDACTED>"
    assert redact_secrets("show gpon onu state") == "show gpon onu state"


# --- IP/VLAN dari laporan device (onu_report) ------------------------------

def test_host_ip_rejects_invalid_and_unassigned():
    from app.drivers.onu_report import parse_current_ip, parse_wan_ip

    report = (
        "Host ID: 1\nCurrent IP address: 999.999.999.999\n"
        "Host ID: 2\nCurrent IP address: 255.255.255.255\n"
        "Host ID: 3\nCurrent IP address: 192.168.100.20\n"
    )
    running = (
        "vlan-filter iphost 1 pri 0 vlan 100\n"
        "vlan-filter iphost 2 pri 0 vlan 100\n"
        "vlan-filter iphost 3 pri 0 vlan 100\n"
    )
    # Host 1 IP mustahil, host 2 penanda belum terpasang: hanya host 3 sah.
    assert parse_current_ip(report, running, {100}) == "192.168.100.20"
    assert parse_wan_ip(report, running, {100}) is None


def test_wan_vlan_rejects_out_of_range():
    from app.drivers.onu_report import parse_management_ip, parse_wan_vlan

    assert parse_wan_vlan("flow 1 pri 0 vlan 99999\n") is None
    assert parse_wan_vlan("flow 1 pri 0 vlan 100\n") == 100
    assert parse_management_ip(
        "gemport 1 flow 1\nflow 1 pri 0 vlan 99999\n") is None
