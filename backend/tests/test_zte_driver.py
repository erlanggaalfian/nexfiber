"""Parser/registry unit tests for the ZTE driver. list_unconfigured/fetch_inventory kini
diverifikasi terhadap transkrip nyata OLT SBI (lihat test_olt_inventory_sync.py);
delete/set_state/reboot CLI syntax masih UNVERIFIED.
"""

from pathlib import Path

import pytest

from app.drivers.errors import ZTE_ERROR_PATTERNS, is_error_output
from app.drivers.registry import get_driver_class
from app.drivers.zte_c320 import (
    OID_IF_DESCR,
    OID_IF_NAME,
    OID_OLT_RX_POWER,
    OID_ONU_PHASE_STATE,
    OID_ONU_RX_POWER,
    OID_ONU_SERIAL,
    ZteC320Driver,
    _decode_olt_rx_dbm,
    _decode_onu_rx_dbm,
    _parse_onu_ids,
    _parse_onu_iface,
    _parse_port_status,
    _parse_slot_port,
    _parse_unconfigured,
    build_port_config_commands,
    decode_pon_ifindex,
    encode_pon_ifindex,
    phase_state_to_status,
)
from app.drivers.zte_onu_actions import CommandValidationError

IFX_1_3_6 = 268435456 + 3 * 65536 + 6 * 256  # gpon-olt_1/3/6 under the UNVERIFIED layout
# Skema index KEDUA (tabel optical 1082.500): nilai nyata OLT SBI untuk PON 1/6/1 & 1/6/2.
OPT_IFX_1_6_1 = 285279745
OPT_IFX_1_6_2 = 285279746
IFX_1_4_3 = 268435456 + 4 * 65536 + 3 * 256

def _driver() -> ZteC320Driver:
    return ZteC320Driver(
        host="10.0.0.1", cli_username="a", cli_password="b", cli_protocol="ssh",
        cli_port=22, snmp_community="public", snmp_port=161,
    )

def test_open_cli_uses_zte_zxros_device_type():
    # BUG NYATA (OLT SBI, 2026-10-24): device_type default netmiko "generic_termserver"
    # tak tahu login-prompt ZXA10 -- session macet di "Username:"/"Password:" selamanya.
    ssh = _driver()._open_cli()
    assert ssh._params["device_type"] == "zte_zxros"
    telnet = ZteC320Driver(
        host="10.0.0.1", cli_username="a", cli_password="b", cli_protocol="telnet",
        cli_port=23, snmp_community="public", snmp_port=161,
    )._open_cli()
    assert telnet._params["device_type"] == "zte_zxros_telnet"


def test_decode_pon_ifindex():
    assert decode_pon_ifindex(268501248) == (1, 1)
    assert decode_pon_ifindex(IFX_1_3_6) == (3, 6)
    assert decode_pon_ifindex(IFX_1_4_3) == (4, 3)


def test_parse_unconfigured_matches_real_gpon_onu_prefix():
    # Format asli (verifikasi live, driver SmartOLT) — bukan "gpon-olt_" seperti dugaan lama.
    output = "gpon-onu_1/2/1:1      ZTEGCC929729      unknown\ngpon-onu_1/2/3:5      ZTEGAABBCCDD\n"
    onus = _parse_unconfigured(output)
    assert [(o.slot, o.port, o.serial_number, o.onu_type) for o in onus] == [
        (2, 1, "ZTEGCC929729", "unknown"),
        (2, 3, "ZTEGAABBCCDD", None),
    ]

def test_phase_state_to_status():
    # Nilai nyata (NEXFIBER-SNMP-OID + silang `show gpon onu state` OLT SBI):
    # 3 working, 4 dyingGasp, 1 los, 6 offline. Lihat test_olt_inventory_sync.py.
    assert phase_state_to_status(3) == "online"
    assert phase_state_to_status(1) == "los"
    assert phase_state_to_status(4) == "dying_gasp"
    assert phase_state_to_status(6) == "offline"
    for transitional in (0, 2, 5, 99, None, "x"):
        assert phase_state_to_status(transitional) == "unknown"

async def test_fetch_onu_status_decodes_every_pon(monkeypatch):
    driver = _driver()

    async def fake_bulkwalk(base_oid):
        if base_oid == OID_ONU_SERIAL:
            return [(f"{OID_ONU_SERIAL}.{IFX_1_3_6}.59", "ZTEGC0000059")]
        assert base_oid == OID_ONU_PHASE_STATE
        return [
            (f"{OID_ONU_PHASE_STATE}.{IFX_1_3_6}.59", 3),
            (f"{OID_ONU_PHASE_STATE}.{IFX_1_4_3}.46", 1),
            (f"{OID_ONU_PHASE_STATE}.{IFX_1_3_6}", 3),  # malformed suffix, skipped
        ]

    monkeypatch.setattr(driver._snmp, "bulkwalk", fake_bulkwalk)
    samples = await driver.fetch_onu_status()
    assert [(s.slot, s.port, s.onu_id, s.status) for s in samples] == [
        (3, 6, 59, "online"),
        (4, 3, 46, "los"),
    ]
    assert samples[0].serial_number == "ZTEGC0000059"
    assert samples[1].serial_number == "" 

FIXTURES = Path(__file__).parent / "fixtures" / "cli"

def test_registry_resolves_zte_c320():
    assert get_driver_class("zte", "C320") is ZteC320Driver

def test_registry_raises_for_unknown_vendor():
    # Vendor tanpa driver = kemampuan belum terimplementasi (501), bukan
    # ValueError yang dulu disamarkan handler global menjadi 422.
    from app.core.exceptions import NotSupportedError

    with pytest.raises(NotSupportedError):
        get_driver_class("cdata", "FD1602S-B1")

def test_parse_slot_port_matches_real_transcript():
    # From tests/fixtures/cli/zte_show_running_config_onu.txt: "interface gpon-olt_1/3/6"
    assert _parse_slot_port("gpon-olt_1/3/6") == (3, 6)

def test_parse_onu_iface_matches_real_transcript():
    # "interface gpon-onu_1/3/6:59"
    assert _parse_onu_iface("gpon-onu_1/3/6:59") == (3, 6, 59)

def test_is_error_output_detects_known_zte_errors():
    assert is_error_output("% Invalid input detected", ZTE_ERROR_PATTERNS)
    assert is_error_output("Unknown command", ZTE_ERROR_PATTERNS)
    assert not is_error_output("tcont 1 profile SMARTOLT-HFA_Lite-UP", ZTE_ERROR_PATTERNS)

def test_real_transcript_contains_expected_authorize_fields():
    text = (FIXTURES / "zte_show_running_config_onu.txt").read_text()
    assert "onu 59 type ALL-ONT sn ZTEGD3A146F9" in text
    assert "tcont 1 profile SMARTOLT-HFA_Lite-UP" in text

@pytest.mark.parametrize(
    ("fixture", "onu_type"),
    [
        ("zte_show_running_config_onu.txt", "ALL-ONT"),
        ("zte_show_running_config_onu_2.txt", "ONU-type-eth-4-pots-2-catv-0"),
        ("zte_show_running_config_onu_3.txt", "HG8245H5"),
    ],
)
def test_real_transcripts_have_varying_onu_type(fixture, onu_type):
    # Regression guard: authorize() used to hardcode "ALL-ONT" for every ONU, but real
    # transcripts show the type varies per ONU model (ZTE/Fiberhome/Huawei CPEs all register
    # against the same ZTE OLT with their own type string).
    text = (FIXTURES / fixture).read_text()
    assert f"type {onu_type} sn" in text

def test_decode_onu_rx_dbm_handles_signed_16bit_and_sentinel():
    assert _decode_onu_rx_dbm(2147483647) is None  # SNMP "not available"
    assert _decode_onu_rx_dbm(65536 - 1292) == pytest.approx(-32.58)  # raw 64244 -> -1292 raw units
    # (15000*0.002)-30 = 0: Rx nyata selalu negatif, 0 dBm artefak belum terukur.
    assert _decode_onu_rx_dbm(15000) is None
    assert _decode_onu_rx_dbm(14750) == pytest.approx(-0.5)  # kelewat kuat tapi negatif: sah
    assert _decode_onu_rx_dbm("not-a-number") is None
    # Sentinel ONU mati: semua 32 ONU phase los/dyingGasp di WNG raw 65535. Dulu lolos
    # sebagai -30.02 dBm (konversi signed -> -1) dan tampil seperti Rx sah.
    assert _decode_onu_rx_dbm(65535) is None
    assert _decode_onu_rx_dbm(0) is None  # belum diukur, bukan -30 dBm
    # Ambang bawah -40, bukan -30: ONU working nyata di WNG ada yang -30.46 dBm.
    assert _decode_onu_rx_dbm(65536 - 230) == pytest.approx(-30.46)

def test_decode_olt_rx_dbm_reads_millidbm():
    # Nilai nyata OLT SBI: raw -23768 = -23.768 dBm (silang `show pon power olt-rx`).
    assert _decode_olt_rx_dbm(2147483647) is None
    assert _decode_olt_rx_dbm(-23768) == pytest.approx(-23.77)
    assert _decode_olt_rx_dbm(-23115) == pytest.approx(-23.11)  # pembulatan 2 desimal
    assert _decode_olt_rx_dbm(120080) is None  # di luar -40..10 dBm
    assert _decode_olt_rx_dbm(-80000) is None  # sentinel "tidak ada signal"
    assert _decode_olt_rx_dbm(0) is None  # belum diukur

@pytest.mark.asyncio
async def test_fetch_optical_decodes_and_joins_olt_rx(monkeypatch):
    driver = ZteC320Driver(
        host="10.0.0.1", cli_username="a", cli_password="b", cli_protocol="ssh",
        cli_port=22, snmp_community="public", snmp_port=161,
    )

    async def fake_bulkwalk(base_oid):
        if base_oid == OID_ONU_RX_POWER:
            return [(f"{OID_ONU_RX_POWER}.{OPT_IFX_1_6_1}.1.1", 5470),
                    (f"{OID_ONU_RX_POWER}.{OPT_IFX_1_6_2}.1.1", 5470)]  # PON lain, difilter
        if base_oid == OID_OLT_RX_POWER:
            return [(f"{OID_OLT_RX_POWER}.{OPT_IFX_1_6_1}.1", -23768)]
        if base_oid == OID_ONU_SERIAL:
            return [(f"{OID_ONU_SERIAL}.{encode_pon_ifindex(6, 1)}.1",
                     "ZTEGC0000001")]
        raise AssertionError(f"unexpected OID {base_oid}")

    monkeypatch.setattr(driver._snmp, "bulkwalk", fake_bulkwalk)
    samples = await driver.fetch_optical(slot=6, port=1)
    assert len(samples) == 1
    sample = samples[0]
    assert (sample.slot, sample.port, sample.onu_id) == (6, 1, 1)
    assert sample.rx_power_dbm == pytest.approx(-19.06)
    assert sample.olt_rx_power_dbm == pytest.approx(-23.77)
    assert sample.serial_number == "ZTEGC0000001" 


def test_parse_onu_ids_from_real_transcript():
    text = (FIXTURES / "zte_show_running_config_onu.txt").read_text()
    assert _parse_onu_ids(text) == [59]

async def test_list_pon_ports_filters_ifdescr(monkeypatch):
    """Jalur cadangan ifDescr tetap hidup: bila walk ifName is not menghasilkan
    port PON (firmware lama tanpa ifXTable, or only interface non-PON),
    daftar PON dibaca dari ifDescr dan interface non-PON tersaring keluar.
    ifName selalu dikonsultasikan lebih dulu (di C320 produksi ifDescr port
    GPON berisi deskripsi operator)."""
    driver = _driver()
    calls = []

    async def fake_bulkwalk(base_oid):
        calls.append(base_oid)
        if base_oid == OID_IF_NAME:
            return [(f"{OID_IF_NAME}.1", "gei_1/9/1")]  # bukan PON: tidak menghasilkan port
        assert base_oid == OID_IF_DESCR
        return [(f"{OID_IF_DESCR}.{IFX_1_3_6}", "gpon-olt_1/3/6"),
                (f"{OID_IF_DESCR}.1", "gei_1/9/1")]

    monkeypatch.setattr(driver._snmp, "bulkwalk", fake_bulkwalk)
    ports = await driver.list_pon_ports()
    assert [(p.slot, p.port, p.ifindex) for p in ports] == [(3, 6, IFX_1_3_6)]
    assert calls == [OID_IF_NAME, OID_IF_DESCR]


# --- Tab Interfaces: port uplink (PRD 3.4.7) ----------------------------------

def test_parse_port_status_from_real_transcript():
    """Transkrip nyata OLT SBI: 2 port sah + 2 baris error, header must be terlewat."""
    text = (FIXTURES / "zte_show_interface_port_status.txt").read_text()
    rows = _parse_port_status(text)
    assert [r.name for r in rows] == ["xgei_1/19/1", "xgei_1/19/2"]
    first = rows[0]
    assert (first.media, first.pvid, first.auto_nego) == ("optical", 1, "disable")
    assert (first.speed, first.duplex, first.flow_ctrl) == ("10000", "full", "disable")
    assert (first.admin_status, first.link) == ("activate", "up")
    assert rows[1].link == "down"


def test_build_port_config_commands_auto_nego_rejects_speed_duplex():
    # Putaran 91: speed/duplex terisi bersama auto-nego enable
    # sebelumnya dibuang diam-diam (job sukses seolah diterapkan);
    # kini ditolak builder supaya enqueue menjawab 422.
    with pytest.raises(CommandValidationError):
        build_port_config_commands("xgei_1/19/2", "enable", "1000", "half")
    assert build_port_config_commands("xgei_1/19/2", "enable", None, None) == [
        "interface xgei_1/19/2", "negotiation auto", "exit",
    ]


def test_build_port_config_commands_manual():
    assert build_port_config_commands("xgei_1/19/2", "disable", "10000", "full") == [
        "interface xgei_1/19/2", "no negotiation auto", "speed 10000", "duplex full", "exit",
    ]


@pytest.mark.parametrize(
    "port,auto_nego,speed,duplex",
    [
        ("gpon-olt_1/3/6", "disable", "1000", "full"),  # bukan port uplink
        ("xgei_1/19/2", "maybe", "1000", "full"),
        ("xgei_1/19/2", "disable", "2500", "full"),  # speed di luar daftar
        ("gei_1/19/2", "disable", "10000", "full"),  # port GE tak bisa 10G
        ("xgei_1/19/2", "disable", "1000", "auto"),
        ("xgei_1/19/2", "disable", None, None),
    ],
)
def test_build_port_config_commands_rejects_bad_input(port, auto_nego, speed, duplex):
    with pytest.raises(ValueError):
        build_port_config_commands(port, auto_nego, speed, duplex)


async def test_fetch_interfaces_probes_cards_when_ifdescr_empty(monkeypatch):
    """BUG NYATA (OLT SBI): seluruh ifDescr kosong, jadi nama port ditebak dari
    `show card` dan port yang is rejected device hilang sendiri."""
    driver = _driver()
    status = (FIXTURES / "zte_show_interface_port_status.txt").read_text()
    cards = (
        "Rack Shelf Slot CfgType RealType Port  HardVer SoftVer         Status\n"
        "1    1     6    GTGO    GTGOG    8     V1.0.0  V2.1.0          INSERVICE\n"
        "1    1     19   HUVQ    HUVQ     2     V1.0.0  V2.1.0          INSERVICE\n"
    )
    seen: list[str] = []

    async def fake_bulkwalk(_base_oid):
        return []  # ifDescr kosong, seperti device nyata

    class FakeCli:
        async def send_command(self, command: str) -> str:
            seen.append(command)
            if command == "show card":
                return cards
            if command.endswith("xgei_1/19/1"):
                return status.split("show interface port-status xgei_1/19/2")[0]
            if command.endswith("xgei_1/19/2"):
                return status
            return "%Error 20202: Invalid input detected at '^' marker."

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return None

    monkeypatch.setattr(driver._snmp, "bulkwalk", fake_bulkwalk)
    monkeypatch.setattr(driver, "_open_cli", lambda: FakeCli())
    from app.drivers import zte_c320

    zte_c320._UPLINK_NAMES_CACHE.clear()
    rows = await driver.fetch_interfaces()
    assert sorted({r.name for r in rows}) == ["xgei_1/19/1", "xgei_1/19/2"]
    # Kartu PON slot 6 ditolak di port 1 untuk kedua awalan -> tidak diprobe 8x.
    assert seen.count("show interface port-status xgei_1/6/1") == 1
    assert "show interface port-status xgei_1/6/2" not in seen

    # Panggilan kedua memakai cache nama hasil probe: tanpa `show card`
    # dan tanpa probe kartu PON lagi, status dan stanza tetap dibaca
    # live per port (probe penuh terukur ~28 detik di WNG, 2026-12-03).
    seen.clear()
    rows2 = await driver.fetch_interfaces()
    assert sorted({r.name for r in rows2}) == ["xgei_1/19/1", "xgei_1/19/2"]
    assert "show card" not in seen
    assert sorted(seen) == [
        "show interface port-status xgei_1/19/1",
        "show interface port-status xgei_1/19/1-2",
        "show interface port-status xgei_1/19/2",
        "show running-config interface xgei_1/19/1",
        "show running-config interface xgei_1/19/2",
    ]
    zte_c320._UPLINK_NAMES_CACHE.clear()


async def test_port_status_prefers_prompt_read_and_falls_back(monkeypatch):
    """Port-status dibaca menunggu prompt (show), not jeda tetap.

    Terukur di WNG 2026-12-03: send_command_timing 2,2 seconds per port,
    pembacaan prompt 0,5 seconds dengan keluaran identik. Bila pembacaan
    prompt gagal, jatuh ke bentuk timing lama supaya perilaku tidak
    pernah lebih buruk dari sebelumnya.
    """
    driver = _driver()
    status = (FIXTURES / "zte_show_interface_port_status.txt").read_text()
    calls: list[str] = []

    class FakeCli:
        def __init__(self, show_fails: bool):
            self._show_fails = show_fails

        async def show(self, command: str) -> str:
            calls.append(f"show:{command}")
            if self._show_fails:
                raise TimeoutError("prompt not found")
            return status

        async def send_command(self, command: str) -> str:
            calls.append(f"timing:{command}")
            return status

    out = await driver._port_status(FakeCli(show_fails=False), "xgei_1/19/1")
    assert out == status
    assert calls == ["show:show interface port-status xgei_1/19/1"]

    calls.clear()
    out = await driver._port_status(FakeCli(show_fails=True), "xgei_1/19/1")
    assert out == status
    assert calls == [
        "show:show interface port-status xgei_1/19/1",
        "timing:show interface port-status xgei_1/19/1",
    ]


async def test_parse_baseinfo_joins_wrapped_type_column():
    """Nama tipe yang exceeds lebar kolom Type dipecah device ke baris
    lanjutan berindentasi; parser menggabungkannya kembali utuh (transkrip
    nyata OLT WNG 2026-12-02)."""
    from app.drivers.zte_c320 import _parse_onu_baseinfo

    text = (
        "gpon-onu_1/2/4:21   ZTE-F660V5. sn      SN:ZTEGC70B7894         ready\n"
        "                    0                                           \n"
        "gpon-onu_1/2/4:42   ALL-ONT     sn      SN:FHTTC239AE18         ready\n"
        "gpon-onu_1/2/4:43   ONU-type-et sn      SN:ZTEGD33BFF21         ready\n"
        "                    h-4-pots-2-                                 \n"
        "                    catv-0                                      \n"
        "OLT_32O_WNG#\n"
    )
    rows = _parse_onu_baseinfo(text)
    assert rows[(2, 4, 21)] == ("ZTEGC70B7894", "ZTE-F660V5.0")
    assert rows[(2, 4, 42)] == ("FHTTC239AE18", "ALL-ONT")
    assert rows[(2, 4, 43)] == ("ZTEGD33BFF21", "ONU-type-eth-4-pots-2-catv-0")


async def test_fetch_inventory_reports_snapshot_completeness(monkeypatch):
    """Penanda keutuhan snapshot for penjaga auto-hapus: state_total = semua baris
    state, state_unresolved = baris yang serialnya gagal dibaca (baseinfo PON gagal)."""
    from app.drivers.zte_c320 import _parse_onu_state

    driver = _driver()
    # Transport SNMP asli menunjuk 10.0.0.1: dua bulkwalk
    # list_pon_ports menunggu timeout SNMP penuh (~50 detik, separuh
    # waktu suite) sebelum jatuh ke fallback CLI yang memang jalur
    # yang diuji di sini. Walk kosong instan mempertahankan fallback
    # CLI yang sama persis (daftar PON dari state) tanpa menunggu
    # network (putaran 81 F).
    async def _empty_walk(_oid):
        return []

    monkeypatch.setattr(driver._snmp, "bulkwalk", _empty_walk)
    state_text = (FIXTURES / "zte_show_gpon_onu_state.txt").read_text()
    baseinfo_text = (FIXTURES / "zte_show_gpon_onu_baseinfo.txt").read_text()
    states = _parse_onu_state(state_text)
    on_62 = [s for s in states if (s.slot, s.port) == (6, 2)]
    assert on_62  # fixture memang punya ONU di 6/2

    def make_cli(baseinfo_62: str):
        class FakeCli:
            async def show(self, command: str, read_timeout: float = 60) -> str:
                return await self.send_command(command)

            async def send_command(self, command: str) -> str:
                if command == "show gpon onu state":
                    return state_text
                if command == "show vlan summary":
                    return (FIXTURES / "zte_show_vlan_summary.txt").read_text()
                if command == "show running-config":
                    return (FIXTURES / "zte_show_running_config_inventory.txt").read_text()
                if command.endswith("gpon-olt_1/6/1"):
                    return baseinfo_text
                if command.endswith("gpon-olt_1/6/2"):
                    return baseinfo_62
                return "%Error 20202: Invalid input detected at '^' marker."

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_exc):
                return None

        return FakeCli()

    # Baseinfo 6/2 ditolak device: ONU 6/2 tidak ter-resolve -> snapshot tidak utuh.
    monkeypatch.setattr(driver, "_open_cli",
                        lambda: make_cli("%Error 20203: Incomplete command"))
    inv = await driver.fetch_inventory()
    assert inv.state_total == len(states)
    assert inv.state_unresolved == len(on_62)
    assert len(inv.onus) == inv.state_total - inv.state_unresolved

    # Baseinfo 6/2 lengkap: semua baris state ter-resolve -> snapshot utuh.
    full_62 = "\n".join(
        f"gpon-onu_1/6/2:{s.onu_id}    HG8145V5    sn      SN:TEST{s.onu_id:08d}         ready"
        for s in on_62
    )
    monkeypatch.setattr(driver, "_open_cli", lambda: make_cli(full_62))
    inv = await driver.fetch_inventory()
    assert inv.state_total == len(states)
    assert inv.state_unresolved == 0
    assert len(inv.onus) == len(states)


# --- save_config (`write`): sukses hanya bila device menjawab [OK] ---
# Bukti produksi 2026-12-01: output write utuh =
# "Backuping old configuration into flash...\nCollecting configuration into
# memory...\nWriting configuration into flash....[OK]" (~7 dtk). Cara lama
# (send_command_timing lalu sesi tutup) kembali pada "Collecting..." tanpa
# tanda selesai pernah terbaca, jadi simpan tidak pernah terkonfirmasi.

WRITE_OK = ("write\nBackuping old configuration into flash...\n"
            "Collecting configuration into memory...\n"
            "Writing configuration into flash....[OK]\nOLT#")


class _WriteCli:
    """CLI palsu dengan show() menunggu-prompt seperti transport nyata."""

    def __init__(self, write_out=WRITE_OK, raise_on_write=False):
        self.write_out = write_out
        self.raise_on_write = raise_on_write
        self.sent: list[str] = []

    async def show(self, command: str, read_timeout: float = 60) -> str:
        self.sent.append(command)
        if self.raise_on_write:
            raise TimeoutError("read timeout")
        return self.write_out

    async def send_command(self, command: str) -> str:
        self.sent.append(command)
        return ""

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return None


async def test_save_config_success_requires_ok_marker(monkeypatch):
    driver = _driver()
    cli = _WriteCli()
    monkeypatch.setattr(driver, "_open_cli", lambda: cli)
    result = await driver.save_config()
    assert result.success is True
    assert result.raw_command == "write"
    assert "[OK]" in result.raw_output


async def test_save_config_without_ok_is_failure(monkeypatch):
    driver = _driver()
    cli = _WriteCli("write\nBackuping old configuration into flash...\n"
                    "Collecting configuration into memory...\nOLT#")
    monkeypatch.setattr(driver, "_open_cli", lambda: cli)
    result = await driver.save_config()
    assert result.success is False
    assert "did not complete" in result.message


async def test_save_config_error_output_is_failure(monkeypatch):
    driver = _driver()
    cli = _WriteCli("%Error 20206: Unrecognized command")
    monkeypatch.setattr(driver, "_open_cli", lambda: cli)
    result = await driver.save_config()
    assert result.success is False
    assert "rejected" in result.message


async def test_save_config_timeout_is_failure(monkeypatch):
    driver = _driver()
    cli = _WriteCli(raise_on_write=True)
    monkeypatch.setattr(driver, "_open_cli", lambda: cli)
    result = await driver.save_config()
    assert result.success is False
    assert "n" in cli.sent  # jawaban batal sebisanya, bukan sukses palsu


async def test_persist_waits_for_write_completion(monkeypatch):
    """Persist _send_config memakai jalur tunggu-[OK] yang sama: write tanpa
    [OK] = perintah teraplikasi tapi NOT been saved (gagal), not sukses."""
    driver = _driver()
    cli = _WriteCli("write\nCollecting configuration into memory...\nOLT#")
    monkeypatch.setattr(driver, "_open_cli", lambda: cli)
    result = await driver.create_vlan(4094, "uji")
    assert result.success is False
    assert "NOT been saved" in result.message

    cli_ok = _WriteCli()
    monkeypatch.setattr(driver, "_open_cli", lambda: cli_ok)
    result = await driver.create_vlan(4094, "uji")
    assert result.success is True
    assert "write" in result.raw_command


def test_parse_uplink_config_reads_stanza_fields():
    from app.drivers.zte_c320 import parse_uplink_config

    text = """interface gei_1/10/1
 description SmartGroup1 / LAG member
 mtu 1600
 switchport mode trunk
 switchport vlan 1,200 tag
 switchport vlan 1 untag
 exit
interface xgei_1/19/1
 description Uplink_SFP+Switch_TGR
 switchport mode trunk
 switchport vlan 1,15,39,100,200 tag
 exit
"""
    parsed = parse_uplink_config(text)
    assert parsed["gei_1/10/1"]["description"] == "SmartGroup1 / LAG member"
    assert parsed["gei_1/10/1"]["mtu"] == 1600
    assert parsed["gei_1/10/1"]["tagged_vlans"] == "1,200"
    assert parsed["xgei_1/19/1"]["tagged_vlans"] == "1,15,39,100,200"
    assert parsed["xgei_1/19/1"]["mtu"] is None  # tidak ada barisnya, tidak ditebak


# --- authorize idempoten: entry sudah ada (bukti produksi 2026-12-03) ---------

class _FakeCli:
    """CLI palsu: pembuatan entry is rejected 62391 seperti OLT produksi WNG."""

    def __init__(self, baseinfo_serial="TEST00000001"):
        self.sent: list[str] = []
        self.baseinfo_serial = baseinfo_serial
        self.applied_name: str | None = None

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False

    async def send_command(self, cmd):
        self.sent.append(cmd)
        if cmd.startswith("onu "):
            return ("%Code 62391-GPONSRV : The entry is existed. "
                    "This is a re-create operation.")
        if cmd.startswith("show gpon onu baseinfo"):
            return (f"gpon-onu_1/6/1:40    ALL-ONT     sn      "
                    f"SN:{self.baseinfo_serial}       ready\n")
        if cmd.startswith("name "):
            self.applied_name = cmd[len("name "):]
            return ""
        if cmd.startswith("show running-config interface"):
            # Keadaan interface untuk upsert + verifikasi nama
            # sesudah tulis (putaran 305 D4): sebelum penerapan
            # stanza kosong, sesudahnya nama terpasang utuh.
            if self.applied_name:
                return (f"interface gpon-onu_1/6/1:40\n"
                        f" name {self.applied_name}\n"
                        " tcont 1 profile UP1\n gemport 1 tcont 1\n"
                        " service-port 1 vport 1 user-vlan 15 vlan 15\n"
                        "!\n")
            return "interface gpon-onu_1/6/1:40\n!\n"
        if cmd == "write":
            return "Writing configuration into flash....[OK]"
        return ""


def _authorize_driver(cli):
    from app.drivers.zte_c320 import ZteC320Driver

    driver = ZteC320Driver(host="192.0.2.1", cli_username="u", cli_password="p",
                           cli_protocol="telnet", cli_port=23, snmp_community="c",
                           snmp_port=161)
    driver._open_cli = lambda: cli  # noqa: SLF001 - test seam
    return driver


async def test_authorize_entry_exists_applies_rest_of_config():
    """Resync ONU terdaftar: 62391 not kegagalan — serial diverifikasi lalu
    nama/profil/service-port tetap diterapkan."""
    from app.drivers.types import AuthorizeRequest

    cli = _FakeCli()
    req = AuthorizeRequest(slot=6, port=1, onu_id=40, serial_number="TEST00000001",
                           auth_type="sn", onu_type="ALL-ONT", name="Pelanggan Uji",
                           upload_profile="UP1", vlan_id=15)
    result = await _authorize_driver(cli).authorize(req)
    assert result.success
    assert any(c.startswith("show gpon onu baseinfo") for c in cli.sent)
    assert "name Pelanggan Uji" in cli.sent
    assert "tcont 1 profile UP1" in cli.sent
    assert "service-port 1 vport 1 user-vlan 15 vlan 15" in cli.sent
    assert "write" in cli.sent


async def test_authorize_entry_exists_other_serial_fails_without_applying():
    """Index dipakai another serial: gagal jujur, konfigurasi is not diterapkan
    ke ONU yang salah."""
    from app.drivers.types import AuthorizeRequest

    cli = _FakeCli(baseinfo_serial="TEST99999999")
    req = AuthorizeRequest(slot=6, port=1, onu_id=40, serial_number="TEST00000001",
                           auth_type="sn", onu_type="ALL-ONT", name="Pelanggan Uji",
                           upload_profile="UP1", vlan_id=15)
    result = await _authorize_driver(cli).authorize(req)
    assert not result.success
    assert "another serial" in (result.message or "")
    assert not any(c.startswith("tcont") for c in cli.sent)
    assert "write" not in cli.sent


# --- metadata ONU via SNMP (sinkron cepat 2026-12-03) -------------------------

def test_decode_onu_serial_from_snmp_bytes():
    from app.drivers.zte_c320 import _decode_onu_serial

    assert _decode_onu_serial(bytes([0x46, 0x48, 0x54, 0x54, 0xC1, 0x9C, 0x44, 0x7C])) == "FHTTC19C447C"
    assert _decode_onu_serial("0x46485454c19c447c") == "FHTTC19C447C"
    assert _decode_onu_serial(None) is None
    assert _decode_onu_serial(b"\x01\x02") is None


async def test_fetch_onu_metadata_reads_four_tables():
    from app.drivers.zte_c320 import (OID_ONU_DESCRIPTION, OID_ONU_NAME,
                                      OID_ONU_SERIAL, OID_ONU_TYPE,
                                      encode_pon_ifindex)

    class FakeSnmpMeta:
        async def bulkwalk(self, base_oid):
            idx = f"{encode_pon_ifindex(2, 9)}.40"
            return {
                OID_ONU_NAME: [(f"{OID_ONU_NAME}.{idx}", "Ibu Wening indradi")],
                OID_ONU_DESCRIPTION: [(f"{OID_ONU_DESCRIPTION}.{idx}",
                                       "zone_Wonogiri_odb_WNG-01B0907")],
                OID_ONU_TYPE: [(f"{OID_ONU_TYPE}.{idx}", "ALL-ONT")],
                OID_ONU_SERIAL: [(f"{OID_ONU_SERIAL}.{idx}",
                                  bytes([0x46, 0x48, 0x54, 0x54, 0xC1, 0x96, 0x68, 0x25]))],
            }[base_oid]

    driver = _authorize_driver(_FakeCli())
    driver._snmp = FakeSnmpMeta()  # noqa: SLF001 - test seam
    samples = await driver.fetch_onu_metadata()
    assert len(samples) == 1
    s = samples[0]
    assert (s.slot, s.port, s.onu_id) == (2, 9, 40)
    assert s.name == "Ibu Wening indradi"
    assert s.description == "zone_Wonogiri_odb_WNG-01B0907"
    assert s.onu_type == "ALL-ONT"
    assert s.serial_number == "FHTTC1966825"



async def test_send_config_tolerated_error_mendarat_di_exit():
    """Error perintah opsional yang mendarat telat di keluaran `exit`
    tetap ditoleransi (bukti live 2026-12-04: security-mgmt telnet
    %Code 63994 terbaca on exit sesudahnya)."""
    driver = _driver()

    class LateErrorCli:
        def __init__(self):
            self.sent: list[str] = []
            self._pending_error = ""

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def send_command(self, cmd: str) -> str:
            self.sent.append(cmd)
            out = self._pending_error
            self._pending_error = ""
            if "security-mgmt 2" in cmd:
                # Error perintah ini baru kembali pada bacaan berikutnya.
                self._pending_error = (
                    "%Code 63994-GPONRM : ONT return error:unknown ME instance.\n")
                return "OLT(config-if)#"
            if cmd == "write":
                return "write\nWriting configuration into flash....[OK]\nOLT#"
            return out + "OLT#"

    cli = LateErrorCli()
    commands = [
        "pon-onu-mng gpon-onu_1/2/3:46",
        "security-mgmt 1 state enable mode discard ingress-type wan protocol web",
        "security-mgmt 2 state enable mode discard ingress-type wan protocol telnet",
        "exit",
    ]
    result = await driver._send_config(
        cli, commands, persist=True,
        tolerated_ok=frozenset(c for c in commands if c.startswith("security-mgmt")))
    assert result.success is True
    assert "security-mgmt 2" in result.message
    assert "write" in result.raw_command



async def test_send_config_memakai_jalur_prompt_bila_tersedia():
    """_send_config memakai send_command_prompt transport bila ada,
    not jeda timing per perintah."""
    driver = _driver()

    class PromptCli:
        def __init__(self):
            self.prompt_sent: list[str] = []
            self.timing_sent: list[str] = []

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def send_command_prompt(self, cmd: str) -> str:
            self.prompt_sent.append(cmd)
            return "OLT#"

        async def send_command(self, cmd: str) -> str:
            self.timing_sent.append(cmd)
            return "OLT#"

    cli = PromptCli()
    result = await driver._send_config(
        cli, ["pon-onu-mng gpon-onu_1/2/3:46", "exit"])
    assert result.success is True
    assert cli.timing_sent == []
    assert "pon-onu-mng gpon-onu_1/2/3:46" in cli.prompt_sent
