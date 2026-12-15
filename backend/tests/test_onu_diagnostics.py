"""Regresi diagnostik Detail ONU: parser/formatter per blok, job, dan RBAC.

TIDAK ADA satu pun test di sini yang menyentuh OLT/ONU nyata — driver diganti objek
palsu dan seluruh keluaran CLI berasal dari teks fixture di file ini.

Fixture SENGAJA memakai Value sintetis for apa pun yang berbentuk kredensial
(`SECRET-NOT-REAL`): contoh output asli milik user contains kredensial nyata dan tidak
boleh disalin ke repo.
"""

from types import SimpleNamespace

import pytest

from app.core.exceptions import ConflictError, ForbiddenError, ValidationAppError
from app.drivers import onu_report
from app.drivers.types import OnuReport, OpticalSample
from app.models.job import JobType
from app.models.olt import PonPort
from app.models.onu import Onu
from app.models.user import User
from app.services import onu_service
from app.worker.handlers import HANDLERS

# --- fixture teks CLI ---------------------------------------------------------------

ATTENUATION = """\
ZXAN#show pon power attenuation gpon-onu_1/4/1:11
Wavelength  OLT                   ONU                  Attenuation
1310nm      Rx :-18.240(dbm)      Tx:2.250(dbm)        20.490(dB)
1490nm      Tx :7.236(dbm)        Rx:-26.576(dbm)      33.812(dB)
"""

DETAIL_INFO = """\
ONU interface: gpon-onu_1/4/1:11
Name: Rumah A
Type: F660
State: ready
Admin state: enable
Phase state: working
Serial number: TESTSN000011
ONU Distance: 1832 m
Online Duration: 3 day 04:31:22
History:
     Authpass Time          OfflineTime             Cause
 1   2026-08-05 14:53:24    2026-08-06 10:10:55     Power Fail
 2   2026-08-06 10:14:46    ONU is currently online
Software version: V1.2.3P4
"""

IP_HOST = """\
Host ID: 1
MAC address: 0011.2233.4455
Current IP address: 10.0.0.9
Current mask: 255.255.255.0
"""

# Dua blok Host (format laporan nyata: TANPA baris VLAN — VLAN dari pasangan running-config).
IP_HOST_MIXED = """\
Host ID: 1
MAC address: 0011.2233.4455
Current IP address: 192.0.2.7
Current mask: 255.255.255.0
Host ID: 2
MAC address: 0011.2233.4466
Current IP address: 10.31.0.9
Current mask: 255.255.255.0
"""

# Pasangan running-config (format nyata, DECISIONS.md): ip-host 1 -> gemport 1 flow 1
# -> vlan 77 (non-management); ip-host 2 -> gemport 2 flow 2 -> vlan 2310 (management).
RUNNING_MIXED = """\
pon-onu-mng gpon-onu_1/6/1:7
  ip-host 1 dhcp-enable enable
  ip-host 2 dhcp-enable enable
!
interface gpon-onu_1/6/1:7
  gemport 1 flow 1
  gemport 2 flow 2
  flow 1 pri 0 vlan 77
  flow 2 pri 0 vlan 2310
!
"""

# Host 1 satu-satunya -> vlan 23 (management).
RUNNING_ONE = """\
pon-onu-mng gpon-onu_1/6/1:7
  ip-host 1 dhcp-enable enable
!
interface gpon-onu_1/6/1:7
  gemport 1 flow 1
  flow 1 pri 0 vlan 23
!
"""

# Laporan produksi nyata (job 13256, format persis; IP/kredensial diganti sintetis):
# Host 1 (ppp0, DHCP) membawa IP non-management, Host 2 (nas0_3) membawa IP management.
IP_HOST_PRODUCTION = """\
ONU WAN Interfaces
Host ID:            1
Host name:          ppp0
Identify:
IP addres:          0.0.0.0
Mask:               0.0.0.0
Gateway:            0.0.0.0
Primary DNS:        0.0.0.0
Second DNS:         0.0.0.0
DHCP enable:        disable
Ping response:      disable
Traceroute response:disable
MAC address:        0055.a1b2.c3d4
Current IP address: 172.29.74.88
Current mask:       255.255.255.255
Current gateway:    172.29.28.60
Current primary DNS:103.163.102.102
Current second DNS: 0.0.0.0
Domain name:

Host ID:            2
Host name:          nas0_3
Identify:
IP addres:          0.0.0.0
Mask:               0.0.0.0
Gateway:            0.0.0.0
Primary DNS:        0.0.0.0
Second DNS:         0.0.0.0
DHCP enable:        enable
Ping response:      enable
Traceroute response:enable
MAC address:        0055.a1b2.c3d5
Current IP address: 192.168.100.20
Current mask:       255.255.255.0
Current gateway:    192.168.100.1
Current primary DNS:192.168.100.1
Current second DNS: 0.0.0.0
Domain name:
"""

# Running-config produksi (job 11255): host 1 TIDAK punya baris `ip-host 1` —
# pasangan host->VLAN hanya lewat `vlan-filter iphost N ... vlan V`.
RUNNING_PRODUCTION = """\
pon-onu-mng gpon-onu_1/2/5:11
  flow mode 1 tag-filter vlan-filter untag-filter discard
  flow mode 2 tag-filter vlan-filter untag-filter discard
  flow 1 pri 0 vlan 15
  flow 2 pri 2 vlan 100
  gemport 1 flow 1
  gemport 2 flow 2
  switchport-bind switch_0/1 iphost 1
  switchport-bind switch_0/1 iphost 2
  ip-host 2 dhcp-enable enable ping-response enable traceroute-response enable
  vlan-filter iphost 1 pri 0 vlan 15
  vlan-filter iphost 2 pri 2 vlan 100
!
"""

ETH = """\
Port          Speed        Admin     Max-frame  Status changes
eth_0/1       auto         unlock    1632       3
"""

VLAN = """\
Interface     Mode        VLAN-ID    Def-Prio    Vlan-list
eth_0/1       tag         100        0           100
"""

MACS = """\
Mac address         Vlan  Type      Port                     Vc
0011.2233.4455      100   Dynamic   gpon-onu_1/4/1:11        vport 1
"""

# Bentuk keluaran device nyata (C320, ditangkap 2026-12-02; nilai diganti
# sintetis): attenuation baris up/down, detail-info berindentasi + histori
# LOSi/DyingGasp, eth blok per interface, MAC format titik.
ATTENUATION_REAL = """\
           OLT                  ONU              Attenuation
--------------------------------------------------------------------------
 up      Rx :-27.500(dbm)      Tx:2.500(dbm)        30.000(dB)

 down    Tx :6.000(dbm)        Rx:-21.500(dbm)      27.500(dB)
"""

DETAIL_REAL = """\
ONU interface:         gpon-onu_1/4/1:11
  Name:                Rumah A
  Type:                F660
  State:               ready
  Current channel:     1(GPON)
  Admin state:         enable
  Phase state:         working
  Serial number:       TESTSN000011
  Description:         zone_Uji_descr_Jalan Uji_odb_TST-01A0101_authd_20260101
  ONU Status:          enable
  ONU Distance:        1832m
  Online Duration:     3h 04m 31s
------------------------------------------
       Authpass Time          OfflineTime             Cause
   1   2026-08-05 14:53:24    2026-08-05 14:54:00     LOSi
   2   2026-08-05 14:54:10    2026-08-06 10:10:55     DyingGasp
   3   2026-08-06 10:14:46    0000-00-00 00:00:00
"""

ETH_BLOCKS = """\
Interface      : eth_0/1
Speed status   : auto
Admin status   : unlock
Speed config   : auto
Max frame      : 1632
Status changes : 3

Interface      : eth_0/2
Speed status   : 100
Admin status   : lock
Speed config   : 100
Max frame      : 1518
Status changes : 1
"""

MACS_REAL = """\
Total mac address : 2

Mac address      Vlan  Type      Port	                  Vc
-------------------------------------------------------------------------------
0011.2233.4455   100   Dynamic   gpon-onu_1/4/1:11        vport 1
0011.2233.4466   200   Dynamic   gpon-onu_1/4/1:11        vport 2
"""

OLT_IFACE_CONFIG = """\
ZXAN#show running-config interface gpon-olt_1/4/1
Building configuration...
interface gpon-olt_1/4/1
 onu 10 type ALL-ONT sn TESTSN000010
 onu 11 type F660 sn TESTSN000011
 onu 12 type ALL-ONT sn TESTSN000012
!
end
"""

ONU_IFACE_CONFIG = """\
ZXAN#show running-config interface gpon-onu_1/4/1:11
Building configuration...
interface gpon-onu_1/4/1:11
 name Rumah A
 tcont 1 profile PAKET20_UP
 gemport 1 tcont 1
 service-port 1 vport 1 user-vlan 100 vlan 100
!
end
"""

ONU_MNG_CONFIG = """\
ZXAN#show onu running config gpon-onu_1/4/1:11
pon-onu-mng gpon-onu_1/4/1:11
 flow 1 pri 0 vlan 100
 pppoe 1 nat enable user fixture@example.invalid password SECRET-NOT-REAL
 wifi-ssid 1 name FIXTURE-SSID key SECRET-NOT-REAL
!
end
"""

EQUIP = """\
Vendor ID            : ZTEG
Version              : V5.3
SN                   : TESTSN000011
OMCC version         : b2
Model                : F660
"""

CAPABILITY = """\
Ethernet UNI number  : 4 (10GE:0 GE:4 FE:0)
POTS UNI number      : 1
Video UNI number     : 0
WIFI UNI number      : 4
"""

ERROR_OUT = "ZXAN#show gpon remote-onu vlan gpon-onu_1/4/1:11\n%Error 20202 Invalid parameter.\n"

# Pola khas data demo aplikasi referensi; tidak boleh pernah muncul dari Nexfiber.
REFERENCE_DEMO_STRINGS = (
    "ec6c.b532.be20", "172.29.24.246", "eth_0/1       auto         unlock    1632       0",
    "Tel line:           pots_0/1\nService status:     none\nTel line:           pots_0/2",
    "DEMOSN000001", "F609V5.3", "10438m",
)


# --- formatter per blok -------------------------------------------------------------

def test_clean_output_drops_echo_and_prompt_keeps_content():
    cleaned = onu_report.clean_output(ATTENUATION)
    assert not cleaned.startswith("ZXAN#")
    assert "1310nm      Rx :-18.240(dbm)" in cleaned
    assert "Wavelength  OLT" in cleaned


def test_block_text_marks_missing_output_instead_of_inventing():
    assert onu_report.block_text("") == onu_report.NOT_REPORTED
    assert onu_report.block_text("   \n\n") == onu_report.NOT_REPORTED


def test_block_text_shows_device_error_verbatim():
    body = onu_report.block_text(ERROR_OUT)
    assert "%Error 20202 Invalid parameter." in body
    assert onu_report.NOT_REPORTED not in body


def test_status_report_block_titles_and_order_are_the_contract():
    output = _status_output()
    positions = [output.index(title) for title in onu_report.STATUS_BLOCKS]
    assert positions == sorted(positions), "urutan blok Status berubah"
    assert output.startswith("Optical status\n")


def test_status_report_snmp_line_only_when_attenuation_unparsable():
    # Tabel attenuation ter-parse: Rx OLT sudah dilaporkan device,
    # baris SNMP tidak ditambahkan.
    output = _status_output(olt_rx_dbm=-18.24)
    assert "1310nm      Rx :-18.240(dbm)" in output
    assert "[SNMP]" not in output
    # Attenuation tidak ter-parse: baris SNMP tetap jadi sumber Rx OLT.
    fallback = onu_report.optical_block("teks bebas tanpa tabel", -18.24)
    assert "1310nm OLT Rx for this ONU: -18.24 (dBm) [SNMP]" in fallback
    assert "[SNMP]" not in onu_report.optical_block("teks bebas tanpa tabel", None)


def test_status_report_history_comes_from_detail_info_without_extra_command():
    output = _status_output()
    history = output.split("History\n", 1)[1].split("\n\nONU WAN", 1)[0]
    assert "Power Fail" in history
    assert "ONU is currently online" in history


def test_status_report_history_missing_is_marked_not_fabricated():
    assert onu_report.history_block("Name: X\nType: F660\n") == onu_report.NOT_REPORTED


def test_status_report_empty_device_answers_never_fabricate_demo_data():
    output = onu_report.status_report(
        attenuation="", detail_info="", ip_host="", eth="", vlan="", macs="",
    )
    for title in onu_report.STATUS_BLOCKS:
        assert f"{title}\n{onu_report.NOT_REPORTED}" in output
    for demo in REFERENCE_DEMO_STRINGS:
        assert demo not in output


def test_optical_table_from_up_down_rows():
    body = onu_report.optical_block(ATTENUATION_REAL, None)
    assert body.split("\n") == [
        "Wavelength  OLT                   ONU                  Attenuation",
        "1310nm      Rx :-27.500(dbm)      Tx:2.500(dbm)        30.000(dB)",
        "1490nm      Tx :6.000(dbm)        Rx:-21.500(dbm)      27.500(dB)",
    ]


def test_details_block_fields_from_detail_and_equip():
    body = onu_report.details_block(DETAIL_REAL, EQUIP)
    assert "Vendor ID:           ZTEG" in body
    # Label Version equip = firmware aktif, bukan HW (260 D5).
    assert "SW Version:          V5.3" in body
    assert "HW Version" not in body
    assert "Detected ONU type:   F660" in body
    assert "Name:                Rumah A" in body
    assert "Current channel:     1(GPON)" in body
    assert "Serial number:       TESTSN000011" in body
    assert "ONU Distance:        1832m" in body
    assert "Online Duration:     3h 04m 31s" in body
    # field device di luar daftar contoh tidak ikut tampil
    assert "ONU interface" not in body


def test_history_block_maps_causes_and_online_row():
    body = onu_report.history_block(DETAIL_REAL)
    assert " 1   2026-08-05 14:53:24    2026-08-05 14:54:00     Optical Interference" in body
    assert " 2   2026-08-05 14:54:10    2026-08-06 10:10:55     Power Fail" in body
    assert " 3   2026-08-06 10:14:46    ONU is currently online" in body
    assert "LOSi" not in body and "DyingGasp" not in body


DETAIL_OFFLINE = DETAIL_REAL.replace("Phase state:         working", "Phase state:         dying_gasp").replace(
    "   3   2026-08-06 10:14:46    0000-00-00 00:00:00",
    "   3   2026-08-06 10:14:46    2026-08-06 12:58:00")


def test_history_block_empty_cause_is_tidak_merespons():
    body = onu_report.history_block(DETAIL_OFFLINE)
    assert "2026-08-06 12:58:00     Not responding" in body


def test_status_report_offline_onu_shows_na_optical_and_wan():
    output = onu_report.status_report(
        attenuation=ATTENUATION_REAL, detail_info=DETAIL_OFFLINE,
        ip_host=IP_HOST_PRODUCTION, eth=ETH_BLOCKS, vlan="", macs="",
        running=ONU_MNG_CONFIG)
    assert "Rx :N/A" in output and "Tx:N/A" in output
    assert "ONU is not online, optical levels cannot be measured." in output
    assert "-21.500" not in output
    assert "IPv4 address:     N/A" in output
    assert "172.29.74.88" not in output
    assert "Status:           disconnected" in output


def test_status_report_online_onu_keeps_measured_optical():
    output = onu_report.status_report(
        attenuation=ATTENUATION_REAL, detail_info=DETAIL_REAL,
        ip_host=IP_HOST_PRODUCTION, eth=ETH_BLOCKS, vlan="", macs="",
        running=ONU_MNG_CONFIG)
    assert "Rx:-21.500(dbm)" in output
    assert "IPv4 address:     172.29.74.88" in output


def test_wan_block_active_stub_and_pppoe():
    body = onu_report.wan_block(IP_HOST_PRODUCTION, ONU_MNG_CONFIG)
    assert "WAN ID:           1" in body
    assert "MAC address:      0055.a1b2.c3d4" in body
    assert "IPv4 address:     172.29.74.88" in body
    assert "Subnet mask:      255.255.255.255" in body
    assert "Default gateway:  172.29.28.60" in body
    assert "DNS server 1:     103.163.102.102" in body
    assert "PPPoE WAN:        1" in body
    assert "NAT:              enable" in body
    assert "Username:         fixture@example.invalid" in body
    assert "Status:           connected" in body
    # password PPPoE tidak pernah ikut ke output Status
    assert "SECRET-NOT-REAL" not in body


def test_lan_block_from_interface_blocks():
    body = onu_report.lan_block(ETH_BLOCKS)
    assert "Port          Speed        Admin     Max-frame  Status changes" in body
    assert "eth_0/1       auto         unlock    1632       3" in body
    assert "eth_0/2       100          lock      1518       1" in body


def test_vlan_block_error_falls_back_to_na_rows_from_eth():
    body = onu_report.vlan_block(ERROR_OUT, ETH_BLOCKS)
    assert "Interface     Mode        VLAN-ID    Def-Prio    Vlan-list" in body
    assert "eth_0/1       N/A         --         --          --" in body
    assert "eth_0/2       N/A         --         --          --" in body
    assert "%Error" not in body


def test_mac_block_converts_dotted_to_colon():
    body = onu_report.mac_block(MACS_REAL)
    assert "Mac address         Vlan  Type      Port                     Vc" in body
    assert "00:11:22:33:44:55   100   Dynamic   gpon-onu_1/4/1:11        vport 1" in body
    assert "00:11:22:33:44:66   200   Dynamic   gpon-onu_1/4/1:11        vport 2" in body
    assert "Total mac address" not in body


def test_running_config_report_has_three_blocks_separated_by_bang():
    output = _running_output()
    assert output.count("\n!\n") == 2
    assert output.endswith("\n!")
    assert output.index("interface gpon-olt_1/4/1") < output.index("interface gpon-onu_1/4/1:11")
    assert output.index("interface gpon-onu_1/4/1:11") < output.index("pon-onu-mng")


def test_running_config_registration_block_filters_only_this_onu():
    block = onu_report.registration_block(DETAIL_INFO, "1/4/1", 11)
    assert "onu 11 type F660 sn TESTSN000011" in block
    assert "TESTSN000010" not in block and "TESTSN000012" not in block


def test_running_config_is_unmasked_by_explicit_decision():
    """User eksplisit minta config TIDAK disamarkan for tampilan berwenang.

    Pagar keamanannya ada di RBAC + is not disimpan/dilog, not di masking.
    """
    output = _running_output()
    assert "password SECRET-NOT-REAL" in output
    assert "key SECRET-NOT-REAL" in output
    assert "[REDACTED]" not in output and "***" not in output


def test_running_config_missing_block_marked_not_reported():
    output = onu_report.running_config_report(
        detail_info="", onu_iface_config=ONU_IFACE_CONFIG, onu_mng_config="",
        pon="1/4/1", onu_id=11,
    )
    assert output.count(onu_report.NOT_REPORTED) == 2
    assert "service-port 1 vport 1 user-vlan 100 vlan 100" in output


def test_running_config_strips_end_and_trailing_bang_without_losing_lines():
    output = _running_output()
    assert "\nend" not in output
    assert "Building configuration..." not in output
    assert output.count("!") == 3  # 2 separator + 1 penutup


def test_software_report_blocks_and_region_not_fabricated():
    output = onu_report.software_report(equip=EQUIP, capability=CAPABILITY)
    positions = [output.index(title) for title in onu_report.SOFTWARE_BLOCKS]
    assert positions == sorted(positions)
    assert "OMCC version         : b2" in output
    assert "Ethernet UNI number  : 4 (10GE:0 GE:4 FE:0)" in output
    # Region 1/2 OMCI-only: ditulis apa adanya sebagai tidak dilaporkan, bukan angka tebakan
    region = output.split("Software Region\n", 1)[1]
    assert onu_report.NOT_REPORTED in region
    assert "Active: yes" not in output


def test_software_report_shows_regions_when_device_reports_them():
    equip = EQUIP + "Region 1 version : V1.0.0  Active: yes\nRegion 2 version : V0.9.9\n"
    output = onu_report.software_report(equip=equip, capability=CAPABILITY)
    assert "Region 1 version : V1.0.0  Active: yes" in output
    assert onu_report.NOT_REPORTED not in output.split("Software Region\n", 1)[1]


def _status_output(olt_rx_dbm=None) -> str:
    return onu_report.status_report(
        attenuation=ATTENUATION, detail_info=DETAIL_INFO, ip_host=IP_HOST,
        eth=ETH, vlan=VLAN, macs=MACS, equip=EQUIP, running=ONU_MNG_CONFIG,
        olt_rx_dbm=olt_rx_dbm,
    )


def _running_output() -> str:
    return onu_report.running_config_report(
        detail_info=DETAIL_INFO, onu_iface_config=ONU_IFACE_CONFIG,
        onu_mng_config=ONU_MNG_CONFIG, pon="1/4/1", onu_id=11,
    )


# --- driver: satu sesi CLI, command yang dipakai -----------------------------------

class FakeCli:
    def __init__(self, replies: dict[str, str], log: list[str]):
        self._replies, self._log = replies, log

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False

    async def send_command(self, command: str) -> str:
        self._log.append(command)
        return self._replies.get(command, "")

    show = send_command


def _driver(replies: dict[str, str]) -> tuple:
    from app.drivers.zte_c320 import ZteC320Driver

    driver = ZteC320Driver(
        host="127.0.0.1", cli_username="u", cli_password="p", cli_protocol="ssh",
        cli_port=22, snmp_community="c", snmp_port=161,
    )
    log: list[str] = []
    sessions: list[int] = []

    def open_cli():
        sessions.append(1)
        return FakeCli(replies, log)

    driver._open_cli = open_cli  # noqa: SLF001 - test double, tidak ada device nyata
    return driver, log, sessions


async def test_driver_status_report_uses_allowed_commands_in_one_session():
    iface = "gpon-onu_1/4/1:11"
    replies = {
        f"show pon power attenuation {iface}": ATTENUATION,
        f"show gpon onu detail-info {iface}": DETAIL_INFO,
        f"show gpon remote-onu ip-host {iface}": IP_HOST,
        f"show gpon remote-onu interface eth {iface}": ETH,
        f"show gpon remote-onu vlan {iface}": VLAN,
        f"show mac gpon onu {iface}": MACS,
        f"show gpon remote-onu equip {iface}": EQUIP,
        f"show onu running config {iface}": ONU_MNG_CONFIG,
    }
    driver, log, sessions = _driver(replies)

    async def fake_optical(slot, port):
        assert (slot, port) == (4, 1)
        return [OpticalSample(slot=4, port=1, onu_id=11, olt_rx_power_dbm=-18.24)]

    driver.fetch_optical = fake_optical
    report = await driver.fetch_onu_status_report(4, 1, 11)

    assert isinstance(report, OnuReport) and report.view == "status"
    assert log == list(replies)  # urutan command persis, tidak ada command tambahan
    assert len(sessions) == 1  # satu sesi CLI untuk semua command (PRD 4.3)
    assert "[SNMP]" not in report.output  # Rx OLT sudah ada di output attenuation CLI
    # command yang terdaftar "Ditolak" di NEXFIBER-CLI-REFERENCE tidak boleh dipakai
    for banned in ("wan-info", "eth-status", "traffic-info", f"show mac {iface}"):
        assert banned not in report.raw_command


async def test_driver_running_config_report_reads_three_blocks():
    pon, iface = "1/4/1", "gpon-onu_1/4/1:11"
    replies = {
        f"show gpon onu detail-info {iface}": DETAIL_INFO,
        f"show running-config interface {iface}": ONU_IFACE_CONFIG,
        f"show onu running config {iface}": ONU_MNG_CONFIG,
    }
    driver, log, sessions = _driver(replies)
    report = await driver.fetch_onu_running_config(4, 1, 11)
    assert log == list(replies)
    assert len(sessions) == 1
    assert report.view == "running"
    assert report.output.count("\n!\n") == 2
    # tidak ada `| include` (bentuk belum terverifikasi di CLI-REFERENCE)
    assert "|" not in report.raw_command


async def test_driver_software_report_reads_equip_and_capability():
    iface = "gpon-onu_1/4/1:11"
    replies = {
        f"show gpon onu detail-info {iface}": DETAIL_INFO,
        f"show gpon remote-onu equip {iface}": EQUIP,
        f"show gpon remote-onu capability {iface}": CAPABILITY,
    }
    driver, log, sessions = _driver(replies)
    report = await driver.fetch_onu_software_report(4, 1, 11)
    assert log == list(replies)
    assert len(sessions) == 1
    assert report.view == "software"
    assert "Model                : F660" in report.output


# --- job: handler terdaftar, enum, hasil ------------------------------------------

def test_diagnostic_job_types_registered_everywhere():
    """Enum DB, HANDLERS worker, dan map service must be sepakat (satu sumber per lapis)."""
    expected = {"read_onu_status", "read_onu_running_config", "read_onu_software"}
    assert expected <= set(JobType.enums)
    assert expected <= set(HANDLERS)
    assert set(onu_service.DIAGNOSTIC_JOBS.values()) == expected


class FakeDb:
    def __init__(self, users: dict[int, User] | None = None):
        self._users, self.commits = users or {}, 0

    async def get(self, model, pk, **_kw):
        if model is User:
            return self._users.get(pk)
        if model.__name__ == "Olt":
            # Gate is_active di enqueue: tes ini mengasumsikan OLT aktif
            # (tidak soft-delete, is_active=True); OLT nonaktif diuji terpisah.
            from types import SimpleNamespace
            return SimpleNamespace(id=pk, is_active=True, deleted_at=None)
        return None

    async def execute(self, _stmt):
        class _R:
            def __iter__(self):
                return iter(())

            def scalars(self):
                return iter(())
        return _R()

    async def scalar(self, stmt):
        # Baca ulang identitas posisi sesudah CLI (putaran 26).
        if "users.role" in str(stmt):
            # Role pembuat satu kolom (putaran 593).
            user = next(iter(self._users.values()), None)
            return user.role if user is not None else None
        if "onus" in str(stmt):
            from types import SimpleNamespace
            return SimpleNamespace(pon_port_id=3, onu_index=11,
                                   serial_number="TESTSN000011")
        return None

    async def commit(self):
        self.commits += 1

    async def flush(self):
        return None

    async def rollback(self):
        return None


class FakeJob:
    def __init__(self, created_by=1, view="status"):
        self.id, self.onu_id, self.olt_id = 7, 1, 8
        self.created_by, self.payload = created_by, {"view": view}


class ReportDriver:
    def __init__(self):
        self.calls: list[tuple] = []

    async def fetch_onu_status_report(self, slot, port, onu_id):
        self.calls.append(("status", slot, port, onu_id))
        return OnuReport(view="status", output=_status_output(), raw_command="show ...")

    async def fetch_onu_running_config(self, slot, port, onu_id):
        self.calls.append(("running", slot, port, onu_id))
        return OnuReport(view="running", output=_running_output(), raw_command="show ...")

    async def fetch_onu_software_report(self, slot, port, onu_id):
        self.calls.append(("software", slot, port, onu_id))
        return OnuReport(
            view="software",
            output=onu_report.software_report(equip=EQUIP, capability=CAPABILITY),
            raw_command="show ...",
        )


@pytest.fixture
def patched(monkeypatch):
    onu = Onu(id=1, olt_id=8, pon_port_id=3, serial_number="TESTSN000011", onu_index=11,
              status="online", config_state="success", admin_state="enabled")
    pon = PonPort(id=3, olt_id=8, slot=4, port=1)
    logs: list[dict] = []

    async def fake_load(_db, _job):
        return onu, pon

    async def fake_log(_db, **kw):
        logs.append(kw)

    monkeypatch.setattr(onu_service, "_load", fake_load)
    monkeypatch.setattr(onu_service, "log_activity", fake_log)
    return onu, pon, logs


async def test_read_onu_status_job_returns_output_and_view(patched):
    driver = ReportDriver()
    result = await onu_service.read_onu_status(FakeDb(), FakeJob(), driver)
    assert driver.calls == [("status", 4, 1, 11)]
    assert result["view"] == "status"
    assert result["output"].startswith("Optical status\n")


async def test_read_onu_software_job_returns_output(patched):
    driver = ReportDriver()
    result = await onu_service.read_onu_software(FakeDb(), FakeJob(view="software"), driver)
    assert driver.calls == [("software", 4, 1, 11)]
    assert result["view"] == "software"
    assert "Features reported by ONU" in result["output"]


async def test_diagnostic_job_never_writes_output_to_activity_logs(patched):
    """Output (terutama running-config) is not boleh ikut ke activity_logs/backup."""
    _onu, _pon, logs = patched
    db = FakeDb({1: User(id=1, role="admin")})
    result = await onu_service.read_onu_running_config(db, FakeJob(), ReportDriver())
    assert "SECRET-NOT-REAL" in result["output"]  # sampai ke UI lewat job.result
    assert len(logs) == 1
    entry = logs[0]
    assert entry.get("raw_output") is None
    assert "SECRET-NOT-REAL" not in repr(entry)
    assert entry["after"]["lines"] > 0  # jejak akses: jumlah baris saja
    assert entry["action"] == "onu.read_running"


async def test_read_running_config_job_rejects_non_manager_creator(patched):
    db = FakeDb({1: User(id=1, role="user")})
    with pytest.raises(ForbiddenError):
        await onu_service.read_onu_running_config(db, FakeJob(), ReportDriver())


async def test_read_running_config_job_rejects_missing_creator(patched):
    with pytest.raises(ForbiddenError):
        await onu_service.read_onu_running_config(FakeDb(), FakeJob(created_by=None),
                                                  ReportDriver())


# --- RBAC enqueue ------------------------------------------------------------------

@pytest.fixture
def enqueue_patched(monkeypatch):
    onu = Onu(id=1, olt_id=8, pon_port_id=3, serial_number="TESTSN000011", onu_index=11,
              status="online", config_state="success", admin_state="enabled")
    enqueued: list[dict] = []
    state = {"active_type": None, "active_id": 77}

    async def fake_resolve(_db, serials, _user):
        # Seam resolusi ramping putaran 54: target dibangun dari nilai
        # onu saat ini supaya mutasi tes (onu_index None, config_state
        # failed) tetap terbaca gerbang diagnostik.
        from app.repositories.onu_repo import EnqueueTarget

        if onu.serial_number not in serials:
            return {}, set()
        target = EnqueueTarget(
            id=onu.id, olt_id=onu.olt_id, pon_port_id=onu.pon_port_id,
            onu_index=onu.onu_index, config_state=onu.config_state,
            vlan_id=None, serial_number=onu.serial_number)
        return {onu.serial_number: target}, set()

    async def fake_olt_states(_db, _olt_ids):
        return {onu.olt_id: (True, None)}

    async def fake_active_for_onu(_db, _onu_id, _job_types):
        if state["active_type"] is None:
            return None
        return (state["active_id"], state["active_type"])

    async def fake_enqueue(_db, job_type, **kw):
        enqueued.append({"job_type": job_type, **kw})
        return type("J", (), {"id": 42})()

    monkeypatch.setattr(onu_service, "_resolve_enqueue_targets", fake_resolve)
    monkeypatch.setattr(onu_service, "_olt_states", fake_olt_states)
    monkeypatch.setattr(onu_service.job_repo, "active_for_onu", fake_active_for_onu)
    monkeypatch.setattr(onu_service.job_service, "enqueue", fake_enqueue)
    return onu, enqueued, state


@pytest.mark.parametrize("role", ["superadmin", "admin"])
async def test_enqueue_running_config_allowed_for_managers(enqueue_patched, role):
    _onu, enqueued, _state = enqueue_patched
    job_id = await onu_service.enqueue_diagnostic(
        FakeDb(), "TESTSN000011", "running", User(id=1, role=role))
    assert job_id == 42
    assert enqueued[0]["job_type"] == "read_onu_running_config"
    assert enqueued[0]["payload"] == {"view": "running"}


async def test_enqueue_running_config_forbidden_for_role_user(enqueue_patched):
    _onu, enqueued, _state = enqueue_patched
    with pytest.raises(ForbiddenError):
        await onu_service.enqueue_diagnostic(
            FakeDb(), "TESTSN000011", "running", User(id=2, role="user"))
    assert enqueued == []


@pytest.mark.parametrize("view", ["status", "software"])
async def test_enqueue_status_and_software_allowed_for_role_user(enqueue_patched, view):
    _onu, enqueued, _state = enqueue_patched
    await onu_service.enqueue_diagnostic(FakeDb(), "TESTSN000011", view, User(id=2, role="user"))
    assert enqueued[0]["job_type"] == onu_service.DIAGNOSTIC_JOBS[view]


async def test_enqueue_out_of_scope_onu_is_404_not_403(enqueue_patched):
    """Di luar scope = 404 (AGENTS.md), supaya data Admin lain is not terbocorkan."""
    from app.core.exceptions import NotFoundError

    with pytest.raises(NotFoundError):
        await onu_service.enqueue_diagnostic(
            FakeDb(), "OTHERSN00001", "running", User(id=1, role="superadmin"))


async def test_enqueue_rejects_unknown_view(enqueue_patched):
    with pytest.raises(ValidationAppError):
        await onu_service.enqueue_diagnostic(
            FakeDb(), "TESTSN000011", "wifi", User(id=1, role="admin"))


async def test_enqueue_same_view_active_returns_existing_job(enqueue_patched):
    """Klik ulang view sama saat job-nya masih jalan (mis. halaman dimuat
    ulang, UI kehilangan id job): job aktif dikembalikan for ditonton,
    not 409 berulang (produksi 2026-12-03: 8 POST 409 dalam 2-minute time limit)."""
    _onu, enqueued, state = enqueue_patched
    state["active_type"] = "read_onu_status"
    job_id = await onu_service.enqueue_diagnostic(
        FakeDb(), "TESTSN000011", "status", User(id=1, role="admin"))
    assert job_id == state["active_id"]
    assert enqueued == []


async def test_enqueue_debounces_while_other_view_active(enqueue_patched):
    _onu, enqueued, state = enqueue_patched
    state["active_type"] = "read_onu_software"
    with pytest.raises(ConflictError):
        await onu_service.enqueue_diagnostic(
            FakeDb(), "TESTSN000011", "status", User(id=1, role="admin"))
    assert enqueued == []


async def test_enqueue_diagnostic_tidak_retry_otomatis(enqueue_patched):
    """Pembacaan manual read-only: 1 percobaan saja.

    BUG NYATA (produksi 2026-10-26): dengan max_attempts=3 satu klik yang gagal menahan
    tombol ~90 seconds (backoff 30s+60s) dan selama itu klik ulang dijawab 409 "Pembacaan
    for ONU ini still running, tunggu selesai." — padahal job-nya sudah gagal.
    """
    _onu, enqueued, _state = enqueue_patched
    await onu_service.enqueue_diagnostic(
        FakeDb(), "TESTSN000011", "status", User(id=1, role="admin"))
    assert enqueued[0]["max_attempts"] == 1


async def test_enqueue_diagnostic_is_readonly_even_when_writes_disabled(enqueue_patched,
                                                                        monkeypatch):
    """Diagnostik read-only must be tetap jalan saat ALLOW_WRITE_COMMANDS=false."""
    monkeypatch.setattr("app.services.onu_service.settings.allow_write_commands", False)
    job_id = await onu_service.enqueue_diagnostic(
        FakeDb(), "TESTSN000011", "status", User(id=1, role="admin"))
    assert job_id == 42


# --- tidak ada persistensi permanen ------------------------------------------------

def test_no_db_column_stores_diagnostic_output():
    """Aplikasi referensi menyimpan output ke onus.last_status_cli / last_running_config.

    Nexfiber sengaja tidak: hasil hidup di jobs.result saja (retensi job), karena
    running-config contains kredensial dan kolom DB ikut ke backup.
    """
    columns = set(Onu.__table__.columns.keys())
    assert not {"last_status_cli", "last_running_config"} & columns


def test_refresh_onu_detail_no_longer_logs_running_config(patched):
    """Regresi: refresh_onu_detail dulu menulis running-config penuh ke raw_output."""
    import inspect

    source = inspect.getsource(onu_service.refresh_onu_detail)
    assert "raw_output=detail.running_config" not in source


def test_parse_pppoe_from_running_config():
    from app.drivers.onu_report import parse_pppoe
    cfg = "pon-onu-mng gpon-onu_1/1/1:1\n  pppoe 1 nat enable user a@b.invalid password X-NOT-REAL\n"
    assert parse_pppoe(cfg) == ("a@b.invalid", "X-NOT-REAL")
    assert parse_pppoe("  ip-host 2 ip 10.0.0.2 mask 255.255.255.0") is None


def test_parse_current_ip_only_from_management_vlan():
    """Aturan keras: only IP yang bisa dipasangkan ke VLAN management (pasangan
    `ip-host N` ↔ `gemport N flow F` ↔ `flow F ... vlan V`, DECISIONS.md)."""
    from app.drivers.onu_report import parse_current_ip
    # Host 1 -> vlan 77 (non-management) dilewati; Host 2 -> vlan 2310 dipakai.
    assert parse_current_ip(IP_HOST_MIXED, RUNNING_MIXED, {23, 2310}) == "10.31.0.9"
    assert parse_current_ip(IP_HOST_MIXED, RUNNING_MIXED, {23}) is None
    assert parse_current_ip(IP_HOST, RUNNING_ONE, {23}) == "10.0.0.9"
    # Tanpa pasangan running-config tidak bisa diverifikasi -> None,
    # bukan IP pertama yang kebetulan ada.
    assert parse_current_ip(IP_HOST, "", {23}) is None
    assert parse_current_ip("", RUNNING_MIXED, {2310}) is None
    assert parse_current_ip("Host ID: 1\nCurrent IP address: 0.0.0.0", RUNNING_ONE, {23}) is None


def test_parse_wan_ip_first_non_management_host():
    """Aturan keras kebalikan `parse_current_ip`: IP dari blok Host yang installed
    ke VLAN NON-management, urutan Host ID, pertama yang not 0.0.0.0."""
    from app.drivers.onu_report import parse_wan_ip
    # Host 1 (192.0.2.7, vlan 77) dipakai; Host 2 management tidak pernah masuk.
    assert parse_wan_ip(IP_HOST_MIXED, RUNNING_MIXED, {23, 2310}) == "192.0.2.7"
    # Sebaliknya: bila justru vlan 77 yang ditandai management, IP-nya Host 2.
    assert parse_wan_ip(IP_HOST_MIXED, RUNNING_MIXED, {77}) == "10.31.0.9"
    # Laporan & running-config produksi: host 1 hanya punya pasangan `vlan-filter iphost`.
    assert parse_wan_ip(IP_HOST_PRODUCTION, RUNNING_PRODUCTION, {100}) == "172.29.74.88"
    # Tanpa pasangan / laporan kosong / semua 0.0.0.0 = None, tidak pernah menebak.
    assert parse_wan_ip(IP_HOST_PRODUCTION, "", {100}) is None
    assert parse_wan_ip("", RUNNING_PRODUCTION, {100}) is None
    assert parse_wan_ip("Host ID: 1\nCurrent IP address: 0.0.0.0",
                        RUNNING_PRODUCTION, {100}) is None
    assert parse_wan_ip(IP_HOST, RUNNING_ONE, {23}) is None  # satu-satunya host = management


class _RefreshDb:
    """Session at least `refresh_ip`: OLT vendor zte + master VLAN management apa adanya."""

    def __init__(self, mgmt_vlan_ids):
        self.mgmt_vlan_ids = mgmt_vlan_ids
        self.committed = False

    async def get(self, model, key):
        return SimpleNamespace(vendor="zte")

    async def execute(self, stmt):
        vlans = [SimpleNamespace(vlan_id=v, olt_id=None,
                                 type="management")
                 for v in self.mgmt_vlan_ids]

        class _R:
            def __iter__(self_inner):
                return iter(vlans)

            def scalars(self_inner):
                return iter(vlans)
        return _R()

    _onu_ref = None

    async def scalar(self, stmt):
        # Baca ulang identitas posisi sesudah CLI (putaran 26).
        return self._onu_ref

    def add(self, obj):
        pass

    async def flush(self):
        pass

    async def commit(self):
        self.committed = True


def _stub_refresh(monkeypatch, onu, report, running=""):
    from app.services import onu_action_service

    async def _fake_onu_and_pon(db, onu_id, user):
        return onu, SimpleNamespace(slot=6, port=1)

    class _Driver:
        async def fetch_onu_ip_host(self, slot, port, onu_id):
            return report, running

    monkeypatch.setattr(onu_action_service, "_onu_and_pon", _fake_onu_and_pon)
    monkeypatch.setattr("app.drivers.factory.build_driver", lambda olt: _Driver())
    _RefreshDb._onu_ref = onu
    # Cooldown refresh-ip per ONU (keadaan modul) tidak boleh bocor
    # antar-tes yang memakai onu_id yang sama.
    onu_action_service._refresh_ip_state.clear()
    onu_action_service._refresh_ip_locks.clear()


async def test_refresh_ip_never_saves_unverifiable_ip(monkeypatch):
    """IP tanpa pasangan running-config cannot be dipasangkan ke VLAN management ->
    is not pernah disimpan/dikembalikan; `ip_address` valid is not ditimpa, yang kosong
    is not ditebak (chip "Mgmt IP" is not boleh pernah menampilkan IP di luar VLAN
    management)."""
    from types import SimpleNamespace

    from app.services import onu_action_service
    onu = SimpleNamespace(id=5, olt_id=31, onu_index=7, ip_address="10.50.0.7",
                          wan_ip_address="10.60.0.7")
    _stub_refresh(monkeypatch, onu, IP_HOST, "")  # 10.0.0.9 tanpa pasangan running-config
    out = await onu_action_service.refresh_ip(_RefreshDb({2310}), 5, SimpleNamespace(id=1))
    assert onu.ip_address == "10.50.0.7"  # 10.0.0.9 tidak pernah masuk
    assert onu.wan_ip_address == "10.60.0.7"  # tanpa pasangan -> nilai lama dibiarkan
    assert out == {"ip_address": "10.50.0.7", "wan_ip_address": "10.60.0.7"}

    kosong = SimpleNamespace(id=6, olt_id=31, onu_index=8, ip_address=None,
                             wan_ip_address=None)
    _stub_refresh(monkeypatch, kosong, IP_HOST, "")
    out = await onu_action_service.refresh_ip(_RefreshDb({2310}), 6, SimpleNamespace(id=1))
    assert kosong.ip_address is None  # tidak menebak
    assert kosong.wan_ip_address is None
    assert out == {"ip_address": None, "wan_ip_address": None}


async def test_refresh_ip_saves_only_management_vlan_ip(monkeypatch):
    """Blok Host yang pasangannya VLAN non-management is not pernah masuk `ip_address`
    (begitu pula sebaliknya); yang tersimpan only Host di VLAN management."""
    from types import SimpleNamespace

    from app.services import onu_action_service
    onu = SimpleNamespace(id=5, olt_id=31, onu_index=7, ip_address=None, wan_ip_address=None)
    _stub_refresh(monkeypatch, onu, IP_HOST_MIXED, RUNNING_MIXED)  # Host 1 vlan 77, Host 2 vlan 2310
    out = await onu_action_service.refresh_ip(_RefreshDb({23, 2310}), 5, SimpleNamespace(id=1))
    assert onu.ip_address == "10.31.0.9"  # Host 1 (192.0.2.7) tidak pernah masuk
    assert onu.wan_ip_address == "192.0.2.7"  # ...tapi masuk ke kolom WAN
    assert out == {"ip_address": "10.31.0.9", "wan_ip_address": "192.0.2.7"}

    wan = SimpleNamespace(id=6, olt_id=31, onu_index=8, ip_address="10.50.0.7",
                          wan_ip_address=None)
    _stub_refresh(monkeypatch, wan, IP_HOST_MIXED, RUNNING_MIXED)
    await onu_action_service.refresh_ip(_RefreshDb({23}), 6, SimpleNamespace(id=1))
    assert wan.ip_address == "10.50.0.7"  # tak ada host di VLAN management -> tak ditimpa


async def test_refresh_ip_production_report_fills_both_columns_without_overlap(monkeypatch):
    """Laporan produksi (host 1 tanpa baris `ip-host 1`, pasangan via `vlan-filter
    iphost`): `ip_address` = IP VLAN management, `wan_ip_address` = IP VLAN non-
    management, dua-duanya terisi satu kali refresh dan is not pernah tumpang tindih."""
    from types import SimpleNamespace

    from app.services import onu_action_service
    onu = SimpleNamespace(id=5, olt_id=31, onu_index=11, ip_address=None, wan_ip_address=None)
    _stub_refresh(monkeypatch, onu, IP_HOST_PRODUCTION, RUNNING_PRODUCTION)
    out = await onu_action_service.refresh_ip(_RefreshDb({100}), 5, SimpleNamespace(id=1))
    assert onu.ip_address == "192.168.100.20"
    assert onu.wan_ip_address == "172.29.74.88"
    assert out == {"ip_address": "192.168.100.20", "wan_ip_address": "172.29.74.88"}


def test_sync_wan_from_running_sets_pppoe_and_keeps_secret_encrypted():
    from types import SimpleNamespace
    from app.core.security import decrypt_secret
    from app.services.onu_service import _sync_wan_from_running
    onu = SimpleNamespace(wan_mode="dhcp", onu_mode=None, pppoe_username=None, pppoe_password_enc=None)
    _sync_wan_from_running(onu, "  pppoe 1 nat enable user u@x.invalid password P-NOT-REAL", set())
    assert (onu.wan_mode, onu.onu_mode, onu.pppoe_username) == ("pppoe", "routing", "u@x.invalid")
    assert decrypt_secret(onu.pppoe_password_enc) == "P-NOT-REAL"
    _sync_wan_from_running(onu, "tanpa pppoe", set())
    assert onu.wan_mode == "pppoe"


def test_inventory_parses_pppoe_per_onu():
    from app.drivers.zte_c320 import _parse_onu_pppoe
    cfg = ("interface gpon-onu_1/3/6:59\n  name X\n!\npon-onu-mng gpon-onu_1/3/6:59\n"
           "  pppoe 1 nat enable user u@x.invalid password P-NOT-REAL\n!\n"
           "pon-onu-mng gpon-onu_1/3/6:60\n  ip-host 2 ip 10.0.0.2 mask 255.255.255.0\n!\n")
    assert _parse_onu_pppoe(cfg) == {(3, 6, 59): ("u@x.invalid", "P-NOT-REAL")}


def test_parse_wan_vlan_takes_flow_1_only():
    """`flow 1` = layanan WAN; flow lain (mgmt/VoIP) is not boleh dianggap VLAN WAN."""
    from app.drivers.onu_report import parse_wan_vlan
    body = "  flow 1 pri 0 vlan 15\n  flow 2 pri 2 vlan 100\n"
    assert parse_wan_vlan(body) == 15
    assert parse_wan_vlan("  flow 2 pri 2 vlan 100\n") is None
    assert parse_wan_vlan("") is None


def test_parse_management_ip_real_dhcp_config():
    from app.drivers.onu_report import parse_management_ip
    body = """  voip protocol sip
  flow 1 pri 0 vlan 15
  flow 2 pri 2 vlan 100
  gemport 1 flow 1
  gemport 2 flow 2
  switchport-bind switch_0/1 iphost 1
  switchport-bind switch_0/1 iphost 2
  switchport-bind switch_0/1 veip 1
  ip-host 2 dhcp-enable enable ping-response enable traceroute-response enable
"""
    assert parse_management_ip(body) == [(15, "inactive", None, None, None, None), (100, "dhcp", None, None, None, None)]
    # `ip-host 2` berpasangan dengan `gemport 2 flow 2` -> vlan 100, bukan menyebar
    # ke flow lain; `ip-host 1` tanpa baris konfigurasi = inactive.


def test_parse_management_ip_static_inactive_and_unknown():
    from app.drivers.onu_report import parse_management_ip
    static = """  flow 1 pri 0 vlan 15
  gemport 1 flow 1
  switchport-bind switch_0/1 iphost 1
  ip-host 1 dhcp-enable disable ip-address 192.0.2.9 mask 255.255.255.0
"""
    assert parse_management_ip(static) == [(15, "static", "192.0.2.9", "255.255.255.0", None, None)]
    assert parse_management_ip("  flow 1 pri 0 vlan 15\n  gemport 1 flow 1\n") \
        == [(15, "inactive", None, None, None, None)]
    # Bentuk unknown pada host yang BERPASANGAN: None (parsing tak bisa dipercaya).
    assert parse_management_ip("  flow 1 pri 0 vlan 15\n  gemport 1 flow 1\n  ip-host 1 magic on\n") is None
    # Sebaliknya ip-host yang TAK berpasangan ke gemport hanya dilewati — sebelumnya
    # satu host seperti ini membatalkan seluruh daftar (Area 2).
    assert parse_management_ip("  flow 1 pri 0 vlan 15\n  gemport 1 flow 1\n  ip-host 2 magic on\n") \
        == [(15, "inactive", None, None, None, None)]


def test_inventory_parses_management_ip_per_onu():
    from app.drivers.zte_c320 import _parse_onu_management_ips
    cfg = ("pon-onu-mng gpon-onu_1/2/3:22\n  flow 1 pri 0 vlan 15\n"
           "  gemport 1 flow 1\n  switchport-bind switch_0/1 iphost 1\n"
           "  ip-host 1 dhcp-enable enable\n!\n")
    assert _parse_onu_management_ips(cfg) == {(2, 3, 22): [(15, "dhcp", None, None, None, None)]}


def test_inventory_parses_wan_vlan_per_onu():
    from app.drivers.zte_c320 import _parse_onu_wan_vlan
    cfg = ("pon-onu-mng gpon-onu_1/3/6:59\n  flow 1 pri 0 vlan 15\n  flow 2 pri 2 vlan 100\n!\n"
           "pon-onu-mng gpon-onu_1/3/6:60\n  flow 2 pri 2 vlan 100\n!\n")
    assert _parse_onu_wan_vlan(cfg) == {(3, 6, 59): 15}


def test_wan_vlan_from_real_running_config_fixture():
    """Fixture transkrip nyata (PRD Bagian 5: parser CLI wajib diuji dengan fixture teks)."""
    from pathlib import Path
    from app.drivers.zte_c320 import _parse_onu_wan_vlan
    base = Path(__file__).parent / "fixtures" / "cli"
    assert _parse_onu_wan_vlan((base / "zte_show_running_config_onu.txt").read_text()) \
        == {(3, 6, 59): 15}
    assert _parse_onu_wan_vlan((base / "zte_show_running_config_onu_2.txt").read_text()) \
        == {(4, 3, 46): 15}


def test_sync_wan_from_running_sets_wan_vlan_and_keeps_old_when_absent():
    from types import SimpleNamespace
    from app.services.onu_service import _sync_wan_from_running
    onu = SimpleNamespace(wan_mode=None, onu_mode=None, pppoe_username=None,
                          pppoe_password_enc=None, wan_vlan=None)
    _sync_wan_from_running(onu, "  flow 1 pri 0 vlan 15\n  flow 2 pri 2 vlan 100\n", set())
    assert onu.wan_vlan == 15
    # Tanpa baris `flow 1`: nilai lama dipertahankan, tidak di-NULL-kan.
    _sync_wan_from_running(onu, "  flow 2 pri 2 vlan 100\n", set())
    assert onu.wan_vlan == 15
    # Aturan: WAN = VLAN yang BUKAN ditandai management. `flow 1` kena VLAN
    # management -> WAN jatuh ke kandidat non-management berikutnya (vlan 100).
    body = ("  flow 1 pri 0 vlan 15\n  flow 2 pri 2 vlan 100\n"
            "  gemport 1 flow 1\n  gemport 2 flow 2\n")
    _sync_wan_from_running(onu, body, {15})
    assert onu.wan_vlan == 100


async def test_enqueue_diagnostic_allowed_when_config_failed_but_position_known(
        enqueue_patched):
    """Diagnostik baca-saja is not diblokir config_state failed selama posisi
    ONU di device diketahui (bukti produksi 2026-12-03: resync gagal
    membuat ONU online cannot be Get Status)."""
    onu, enqueued, _state = enqueue_patched
    onu.config_state = "failed"
    job_id = await onu_service.enqueue_diagnostic(
        FakeDb(), "TESTSN000011", "status", User(id=1, role="admin"))
    assert job_id == 42
    assert enqueued[0]["job_type"] == "read_onu_status"


async def test_enqueue_diagnostic_rejected_without_position(enqueue_patched):
    onu, enqueued, _state = enqueue_patched
    onu.onu_index = None
    with pytest.raises(ConflictError):
        await onu_service.enqueue_diagnostic(
            FakeDb(), "TESTSN000011", "status", User(id=1, role="admin"))
    assert enqueued == []
