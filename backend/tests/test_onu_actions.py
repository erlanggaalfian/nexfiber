"""Unit test aksi/konfigurasi ONU — TANPA device.

Yang dijaga di sini: validasi batas (VLAN/IP/SSID/enum), `confirm` wajib for aksi yang
menulis ke device, redaksi rahasia, dan 501 for kind yang belum terbukti.
Perintah di `expected` adalah yang BENAR-BENAR dijalankan di ONU uji gpon-onu_1/4/1:11
(OLT TGR id=8, 2026-10-25) — jangan diubah tanpa transkrip baru dari device.
"""

import pytest

from app.core.exceptions import ValidationAppError
from app.drivers import zte_onu_actions as za
from app.services.onu_action_service import ensure_confirmed, redact_commands

SLOT, PORT, IDX = 4, 1, 11


def test_templat_penuh_authorize_sama_templat_produksi():
    # Templat authorize/replace 2026-12-11 meniru konfigurasi
    # produksi ONU 1701 (WNG 1/2/3:20): manajemen VLAN 100 +
    # TR-069 + security-mgmt LAN 998/999 + dhcp-ip ethuni.
    cmds = za.build_onu_full_template(
        2, 3, 20, wan_vlan=15, mgmt_vlan=100,
        mgmt_profile="SMARTOLT-VOIPMNG-10M",
        tr069_url="http://10.198.198.1:7547",
        tr069_username="admin1", tr069_password="admin1")
    for expected in (
            "tcont 2 profile SMARTOLT-VOIPMNG-10M",
            "gemport 2 tcont 2",
            "gemport 2 traffic-limit downstream SMARTOLT-VOIPMNG-10M",
            "service-port 2 vport 2 user-vlan 100 vlan 100",
            "flow 1 switch switch_0/1",
            "flow 2 switch switch_0/1",
            "flow mode 1 tag-filter vlan-filter untag-filter discard",
            "flow mode 2 tag-filter vlan-filter untag-filter discard",
            "flow 1 pri 0 vlan 15",
            "flow 2 pri 2 vlan 100",
            "gemport 1 flow 1",
            "gemport 2 flow 2",
            "switchport-bind switch_0/1 iphost 1",
            "switchport-bind switch_0/1 iphost 2",
            "switchport-bind switch_0/1 veip 1",
            "ip-host 2 dhcp-enable enable ping-response enable "
            "traceroute-response enable",
            "vlan-filter-mode iphost 1 tag-filter vlan-filter "
            "untag-filter discard",
            "vlan-filter-mode iphost 2 tag-filter vlan-filter "
            "untag-filter discard",
            "vlan-filter iphost 1 pri 0 vlan 15",
            "vlan-filter iphost 2 pri 2 vlan 100",
            "dhcp-ip ethuni eth_0/1 from-onu",
            "dhcp-ip ethuni eth_0/4 from-onu",
            "veip 1 port udp 1232 host 2",
            "tr069-mgmt 1 state unlock",
            "tr069-mgmt 1 acs http://10.198.198.1:7547 validate basic "
            "username admin1 password admin1",
            "tr069-mgmt 1 tag pri 2 vlan 100",
            "security-mgmt 998 state enable mode forward "
            "ingress-type lan protocol web https",
            "security-mgmt 999 state enable ingress-type lan "
            "protocol ftp telnet ssh snmp tr069"):
        assert expected in cmds, expected
    # Tanpa URL ACS tidak ada baris tr069-mgmt yang dikarang.
    tanpa = za.build_onu_full_template(
        2, 3, 20, wan_vlan=15, mgmt_vlan=100,
        mgmt_profile="SMARTOLT-VOIPMNG-10M")
    assert not [c for c in tanpa if c.startswith("tr069-mgmt")]
    # Mode inactive: bawaan OMCI saja, tanpa infrastruktur
    # manajemen dan tanpa TR-069.
    nonaktif = za.build_onu_full_template(
        2, 3, 20, wan_vlan=15, mgmt_vlan=100,
        mgmt_profile="SMARTOLT-VOIPMNG-10M", mgmt_mode="inactive",
        tr069_url="http://10.198.198.1:7547")
    assert "flow 1 pri 0 vlan 15" in nonaktif
    assert "dhcp-ip ethuni eth_0/1 from-onu" in nonaktif
    assert not [c for c in nonaktif if c.startswith(
        ("tcont 2", "service-port 2", "flow 2", "ip-host 2",
         "tr069-mgmt"))]
    # Mode static: ip-host 2 memakai trio statis pilihan form.
    statis = za.build_onu_full_template(
        2, 3, 20, wan_vlan=15, mgmt_vlan=100,
        mgmt_profile="SMARTOLT-VOIPMNG-10M", mgmt_mode="static",
        mgmt_ip="10.112.2.84", mgmt_subnet_mask="255.255.248.0",
        mgmt_gateway="10.112.0.1", wan_remote=True)
    assert ("ip-host 2 ip 10.112.2.84 mask 255.255.248.0 "
            "gateway 10.112.0.1") in statis
    assert ("security-mgmt 1 state enable mode forward "
            "ingress-type wan protocol web") in statis


def test_attached_vlans_terbukti_di_onu_uji():
    cmds = za.build_attached_vlans(SLOT, PORT, IDX, [15, 100])
    assert cmds[0] == "interface gpon-onu_1/4/1:11"
    assert "service-port 1 vport 1 user-vlan 15 vlan 15" in cmds
    assert "service-port 2 vport 2 user-vlan 100 vlan 100" in cmds
    assert "no service-port 1" in cmds  # idempotent: kirim ulang nilai sama tidak ditolak
    # flow/gemport TIDAK disentuh: `no flow N` menghapus definisi flow dan mematikan traffic.
    assert not [c for c in cmds if c.startswith(("flow ", "no flow ", "gemport "))]


@pytest.mark.parametrize("vlans", [[0], [4095], [-1], [], [1.5]])
def test_vlan_di_luar_batas_ditolak(vlans):
    with pytest.raises(ValueError):
        za.build_attached_vlans(SLOT, PORT, IDX, vlans)


def test_vlan_bool_bukan_int_valid():
    with pytest.raises(ValueError):
        za.validate_vlan(True)


def test_eth_port_mode_tag():
    cmds = za.build_eth_port(SLOT, PORT, IDX, eth_port=1, enabled=True, mode="lan",
                             vlan_id=15, allowed_vlans=None, dhcp="onu")
    assert cmds == [
        "pon-onu-mng gpon-onu_1/4/1:11",
        "interface eth eth_0/1 state unlock",
        "vlan port eth_0/1 mode tag vlan 15",
        "dhcp-ip ethuni eth_0/1 from-onu",
        "exit",
    ]


def test_eth_port_shutdown_dan_trunk_allowed_vlans():
    cmds = za.build_eth_port(SLOT, PORT, IDX, eth_port=2, enabled=False, mode="trunk",
                             vlan_id=None, allowed_vlans=[15, 100], dhcp="none")
    assert "interface eth eth_0/2 state lock" in cmds
    assert "vlan port eth_0/2 mode trunk" in cmds
    assert "vlan port eth_0/2 vlan 15,100" in cmds
    assert "dhcp-ip ethuni eth_0/2 no-ctrl" in cmds


def test_eth_port_mode_dan_dhcp_enum_dijaga():
    for bad in ({"mode": "bogus"}, {"dhcp": "bogus"}):
        kwargs = {"eth_port": 1, "enabled": True, "mode": "lan", "vlan_id": 15,
                  "allowed_vlans": None, "dhcp": "none", **bad}
        with pytest.raises(ValueError):
            za.build_eth_port(SLOT, PORT, IDX, **kwargs)


def test_eth_port_mode_tag_tanpa_vlan_ditolak():
    with pytest.raises(ValueError):
        za.build_eth_port(SLOT, PORT, IDX, eth_port=1, enabled=True, mode="access",
                          vlan_id=None, allowed_vlans=None, dhcp="none")


def test_wifi_port_lengkap():
    cmds = za.build_wifi_port(SLOT, PORT, IDX, wifi_port=1, enabled=True, mode="lan",
                              vlan_id=15, allowed_vlans=None, ssid="Nexfiber Test",
                              auth_mode="wpa2", password="rahasia123", dhcp="none")
    assert "ssid ctrl wifi_0/1 name Nexfiber Test" in cmds
    assert "ssid auth wpa wifi_0/1 wpa2-psk encrypt aes key rahasia123" in cmds
    assert "vlan port wifi_0/1 mode tag vlan 15" in cmds


def test_wifi_dhcp_belum_terbukti_ditolak():
    # DHCP WiFi non-none belum terbukti sintaksnya: ditolak jujur,
    # bukan diterima lalu dibuang diam-diam (D23).
    with pytest.raises(ValueError):
        za.build_wifi_port(SLOT, PORT, IDX, wifi_port=1, enabled=True, mode="lan",
                           vlan_id=15, allowed_vlans=None, ssid="X",
                           auth_mode="open", password=None, dhcp="onu")


def test_wifi_open_ditolak():
    # Firmware tidak bisa menghapus ssid auth wpa lama (build_wifi_clear):
    # open diterima berarti DB mengklaim terbuka padahal device tetap
    # meminta kunci lama. Ditolak jujur seperti DHCP WiFi (D23).
    with pytest.raises(ValueError):
        za.build_wifi_port(SLOT, PORT, IDX, wifi_port=1, enabled=True, mode="lan",
                           vlan_id=15, allowed_vlans=None, ssid="Terbuka",
                           auth_mode="open", password=None, dhcp="none")


@pytest.mark.parametrize("pwd", ["pendek", "a" * 64, "ada spasi disini"])
def test_password_wifi_tidak_valid_ditolak(pwd):
    with pytest.raises(ValueError):
        za.build_wifi_port(SLOT, PORT, IDX, wifi_port=1, enabled=True, mode="lan",
                           vlan_id=15, allowed_vlans=None, ssid="X", auth_mode="wpa2",
                           password=pwd, dhcp="none")


def test_ssid_panjang_ditolak():
    with pytest.raises(ValueError):
        za.validate_ssid("x" * 33)


def test_wifi_clear():
    assert za.build_wifi_clear(SLOT, PORT, IDX, wifi_port=1) == [
        "pon-onu-mng gpon-onu_1/4/1:11", "no ssid ctrl wifi_0/1 name",
        "no vlan port wifi_0/1 mode", "restore wifi", "exit",
    ]


def test_mgmt_ip_manual_dan_pool():
    assert za.build_mgmt_ip(SLOT, PORT, IDX, mode="pool", ip=None)[1] == "mgmt-ip auto-assign"
    cmds = za.build_mgmt_ip(SLOT, PORT, IDX, mode="manual", ip="192.0.2.9")
    assert cmds[1] == "mgmt-ip 192.0.2.9 255.255.255.0"


@pytest.mark.parametrize("ip", ["999.1.1.1", "bukan-ip", "10.1.1", ""])
def test_mgmt_ip_tidak_valid_ditolak(ip):
    with pytest.raises(ValueError):
        za.build_mgmt_ip(SLOT, PORT, IDX, mode="manual", ip=ip)


def test_voip_enable_disable():
    assert za.build_voip(SLOT, PORT, IDX, enabled=True)[1] == "voip protocol sip"
    assert za.build_voip(SLOT, PORT, IDX, enabled=False)[1] == "voip protocol none"


def test_speed_profile_dua_arah():
    cmds = za.build_speed_profile(SLOT, PORT, IDX, upload_profile="SMARTOLT-HFA_3-UP",
                                  download_profile="SMARTOLT-HFA_3-DOWN")
    assert "tcont 1 profile SMARTOLT-HFA_3-UP" in cmds
    assert "gemport 1 traffic-limit downstream SMARTOLT-HFA_3-DOWN" in cmds


def test_speed_profile_tanpa_arah_ditolak():
    with pytest.raises(ValueError):
        za.build_speed_profile(SLOT, PORT, IDX, upload_profile=None, download_profile=None)


def test_nama_profil_disuntik_ditolak():
    with pytest.raises(ValueError):
        za.build_speed_profile(SLOT, PORT, IDX, upload_profile="A ; reload", download_profile=None)


def test_replace_sn_validasi():
    cmds = za.build_replace_sn(SLOT, PORT, IDX, onu_type="ZTE-F670L", new_sn="ztegaaaa1111")
    assert cmds[1] == "onu 11 type ZTE-F670L sn ZTEGAAAA1111"
    with pytest.raises(ValueError):
        za.build_replace_sn(SLOT, PORT, IDX, onu_type="ZTE-F670L", new_sn="bad sn!")


def test_resync_config_bukan_clear_langsung():
    # Dulu: modal resync-config hanya mengirim `clear` lalu tidak mengirim ulang
    # konfigurasi — ONU kehilangan layanan. Sekarang resync-config adalah job
    # resync_onu (authorize ulang dari DB), dan tidak ada lagi builder `clear`.
    from app.services import onu_action_service as oas

    assert oas.JOB_KINDS["resync-config"] == "resync_onu"
    assert not hasattr(za, "build_resync_config")


def test_redaksi_password_wifi_dan_pppoe():
    raw = [
        "ssid auth wpa wifi_0/1 wpa2-psk encrypt aes key rahasia123",
        "pppoe 1 nat enable user u@isp password SangatRahasia",
        "tr069-mgmt 1 acs http://acs.example validate basic username acsuser password AcsDummy1",
        "vlan port eth_0/1 mode tag vlan 15",
    ]
    out = redact_commands(raw)
    assert "rahasia123" not in " ".join(out)
    assert "SangatRahasia" not in " ".join(out)
    assert "acsuser password <REDACTED>" in out[2]
    assert out[3] == raw[3]  # perintah tanpa rahasia tidak diubah


def test_redaksi_tidak_menyentuh_kata_default():
    assert redact_commands(["ssid auth wpa wifi_0/1 key default"])[0].endswith("key default")


def test_confirm_wajib_untuk_aksi_tulis():
    with pytest.raises(ValidationAppError):
        ensure_confirmed("eth-port", {"port": 1})
    ensure_confirmed("eth-port", {"port": 1, "confirm": True})


def test_confirm_tidak_wajib_untuk_aksi_db():
    ensure_confirmed("external-id", {"external_id": "X1"})


def test_kind_belum_terbukti_tidak_punya_pembangun():
    assert set(za.UNSUPPORTED_KINDS) == {"iptv", "restore-factory"}
    assert not set(za.UNSUPPORTED_KINDS) & set(za.SUPPORTED_KINDS)


def test_semua_kind_kontrak_terdaftar():
    kontrak = {
        "attached-vlans", "onu-mode", "eth-port", "wifi-port", "wifi-clear", "external-id",
        "onu-type", "speed-profile", "move", "replace-sn", "mgmt-ip", "voip-enable",
        "voip-disable", "iptv", "reboot", "disable", "enable", "restore-factory",
        "resync-config", "delete",
    }
    assert kontrak == set(za.SUPPORTED_KINDS) | set(za.UNSUPPORTED_KINDS)


def test_port_config_entry_eth_dan_wifi_tanpa_sandi():
    from app.services.onu_action_service import port_config_entry
    eth = port_config_entry("eth-port", {"port": 1, "enabled": True, "mode": "lan",
                                         "vlan_id": 15, "allowed_vlans": None, "dhcp": "onu"})
    assert eth == ("eth", "1", {"enabled": True, "mode": "lan", "vlan_id": 15,
                                "allowed_vlans": [], "dhcp": "onu"})
    # Body wifi membawa password (dikirim ke OLT) tapi entri yang disimpan
    # TIDAK boleh mengandungnya — modal selalu meminta sandi baru.
    wifi = port_config_entry("wifi-port", {"port": 2, "enabled": True, "mode": "lan",
                                           "vlan_id": 15, "ssid": "Rumah",
                                           "auth_mode": "wpa2", "password": "rahasia123"})
    assert wifi == ("wifi", "2", {"enabled": True, "mode": "lan", "vlan_id": 15,
                                  "allowed_vlans": [], "ssid": "Rumah", "auth_mode": "wpa2"})
    assert "password" not in wifi[2]
    assert port_config_entry("mgmt-ip", {"mode": "pool"}) is None



# ------------------------------------------------- Management IP ip-host 2

def test_mgmt_ip_host_dhcp_membangun_infrastruktur():
    from app.drivers.zte_onu_actions import build_mgmt_ip_host

    cmds = build_mgmt_ip_host(1, 1, 5, mode="dhcp", vlan=100,
                              profile="SMARTOLT-VOIPMNG-10M")
    assert "tcont 2 profile SMARTOLT-VOIPMNG-10M" in cmds
    assert "service-port 2 vport 2 user-vlan 100 vlan 100" in cmds
    assert "flow 2 pri 2 vlan 100" in cmds
    assert any(c.startswith("ip-host 2 dhcp-enable enable") for c in cmds)
    assert any("security-mgmt 1" in c and "mode discard" in c for c in cmds)


def test_mgmt_ip_host_static_ip_subnet_gateway():
    from app.drivers.zte_onu_actions import build_mgmt_ip_host

    cmds = build_mgmt_ip_host(1, 1, 5, mode="static", vlan=100,
                              ip="192.168.1.100", netmask="255.255.255.0",
                              gateway="192.168.1.1",
                              profile="SMARTOLT-VOIPMNG-10M", wan_remote=True)
    assert ("ip-host 2 ip 192.168.1.100 mask 255.255.255.0 "
            "gateway 192.168.1.1") in cmds
    assert any("security-mgmt 1" in c and "mode forward" in c for c in cmds)
    assert any("security-mgmt 2" in c and "protocol telnet" in c for c in cmds)


def test_mgmt_ip_host_inactive_membongkar():
    from app.drivers.zte_onu_actions import build_mgmt_ip_host

    cmds = build_mgmt_ip_host(1, 1, 5, mode="inactive")
    for expected in ("no service-port 2", "no gemport 2", "no tcont 2",
                     "no ip-host 2", "no flow 2", "tr069-mgmt 1 state lock"):
        assert expected in cmds


def test_mgmt_ip_host_menolak_input_tidak_sah():
    from app.drivers.errors import CommandValidationError
    from app.drivers.zte_onu_actions import build_mgmt_ip_host

    with pytest.raises(CommandValidationError):
        build_mgmt_ip_host(1, 1, 5, mode="static", vlan=100,
                           profile="X-10M")  # tanpa ip
    with pytest.raises(CommandValidationError):
        build_mgmt_ip_host(1, 1, 5, mode="dhcp", profile="X-10M")  # tanpa vlan
    with pytest.raises(CommandValidationError):
        build_mgmt_ip_host(1, 1, 5, mode="pool", vlan=100, profile="X-10M")


def test_parse_wan_remote_dari_running_config():
    from app.drivers.zte_c320 import _parse_onu_wan_remote

    out = (
        "pon-onu-mng gpon-onu_1/1/1:5\n"
        "  security-mgmt 1 state enable mode forward ingress-type wan protocol web\n"
        "  security-mgmt 2 state enable mode forward ingress-type wan protocol telnet\n"
        "!\n"
        "pon-onu-mng gpon-onu_1/1/1:6\n"
        "  security-mgmt 1 state enable mode discard ingress-type wan protocol web\n"
        "!\n"
        "pon-onu-mng gpon-onu_1/1/1:7\n"
        "  flow 1 switch switch_0/1\n"
        "!\n"
        # Render device nyata (ONU 633, 2026-12-04): forward tanpa
        # ingress-type dan tanpa kata mode sama sekali.
        "pon-onu-mng gpon-onu_1/1/1:8\n"
        "  security-mgmt 1 state enable protocol web\n"
        "  security-mgmt 998 state enable mode forward ingress-type lan protocol web https\n"
        "!\n"
    )
    rows = _parse_onu_wan_remote(out)
    assert rows[(1, 1, 5)] is True
    assert rows[(1, 1, 6)] is False
    assert (1, 1, 7) not in rows
    assert rows[(1, 1, 8)] is True



def test_mgmt_ip_kind_berbasis_job():
    """Management IP diantrekan sebagai job onu_mgmt_ip (perintah pemilik
    2026-12-04): popup is not menahan operator selama CLI berjalan."""
    from app.models.job import JobType
    from app.services.onu_action_service import JOB_KINDS
    from app.worker.handlers import HANDLERS
    from app.worker.main import WRITE_CLI_JOBS

    assert JOB_KINDS["mgmt-ip"] == "onu_mgmt_ip"
    assert "onu_mgmt_ip" in JobType.enums
    assert "onu_mgmt_ip" in HANDLERS
    assert "onu_mgmt_ip" in WRITE_CLI_JOBS



_RUNNING_633 = """show onu running config gpon-onu_1/2/3:46
interface gpon-onu_1/2/3:46
  name Sdr_Yomas_Panji
  tcont 1 profile 50M
  tcont 2 profile SMARTOLT-VOIPMNG-10M
  gemport 1 tcont 1
  gemport 2 tcont 2
  gemport 2 traffic-limit downstream SMARTOLT-VOIPMNG-10M
  service-port 1 vport 1 user-vlan 15 vlan 15
  service-port 2 vport 2 user-vlan 100 vlan 100
!
pon-onu-mng gpon-onu_1/2/3:46
  flow 2 switch switch_0/1
  flow mode 2 tag-filter vlan-filter untag-filter discard
  flow 2 pri 2 vlan 100
  gemport 2 flow 2
  switchport-bind switch_0/1 iphost 2
  ip-host 2 dhcp-enable enable ping-response enable traceroute-response enable
  vlan-filter-mode iphost 2 tag-filter vlan-filter untag-filter discard
  vlan-filter iphost 2 pri 2 vlan 100
  security-mgmt 1 state enable protocol web
  security-mgmt 998 state enable mode forward ingress-type lan protocol web https
!
"""


def test_parse_onu_running_state_bentuk_nyata():
    from app.drivers.zte_c320 import parse_onu_running_state

    iface, mng = parse_onu_running_state(_RUNNING_633)
    assert iface["tcont"][2] == "SMARTOLT-VOIPMNG-10M"
    assert iface["service_port"][2] == {"vport": 2, "user_vlan": 100, "vlan": 100}
    assert iface["service_port"][1]["vlan"] == 15
    assert mng["ip_host"][2] == {"mode": "dhcp"}
    assert mng["security_mgmt"][1] == "forward"
    assert mng["vlan_filter"][2] == [(2, 100)]


def test_mgmt_ip_upsert_sudah_sesuai_tanpa_perintah():
    from app.drivers.zte_c320 import parse_onu_running_state
    from app.drivers.zte_onu_actions import build_mgmt_ip_host_upsert

    iface, mng = parse_onu_running_state(_RUNNING_633)
    cmds = build_mgmt_ip_host_upsert(
        2, 3, 46, mode="dhcp", vlan=100, profile="SMARTOLT-VOIPMNG-10M",
        wan_remote=True, iface_state=iface, mng_state=mng)
    # Telnet belum ada di device: hanya baris itu yang dikirim.
    assert cmds == [
        "pon-onu-mng gpon-onu_1/2/3:46",
        "security-mgmt 2 state enable mode forward ingress-type wan protocol telnet",
        "exit",
    ]


def test_mgmt_ip_upsert_ganti_vlan_hanya_bagian_berbeda():
    from app.drivers.zte_c320 import parse_onu_running_state
    from app.drivers.zte_onu_actions import build_mgmt_ip_host_upsert

    iface, mng = parse_onu_running_state(_RUNNING_633)
    cmds = build_mgmt_ip_host_upsert(
        2, 3, 46, mode="static", vlan=200, ip="192.168.200.10",
        netmask="255.255.255.0", gateway="192.168.200.1",
        profile="SMARTOLT-VOIPMNG-10M", wan_remote=False,
        iface_state=iface, mng_state=mng)
    assert "no service-port 2" in cmds
    assert "service-port 2 vport 2 user-vlan 200 vlan 200" in cmds
    assert "flow 2 pri 2 vlan 200" in cmds
    assert "vlan-filter iphost 2 pri 2 vlan 200" in cmds
    assert "ip-host 2 ip 192.168.200.10 mask 255.255.255.0 gateway 192.168.200.1" in cmds
    assert "security-mgmt 1 state enable mode discard ingress-type wan protocol web" in cmds
    # Bagian yang sudah sama tidak disentuh.
    assert not any(c.startswith("tcont 2") for c in cmds)
    assert not any(c.startswith("gemport 2 tcont") for c in cmds)
    assert not any(c.startswith("flow 2 switch") for c in cmds)


def test_mgmt_ip_upsert_baru_semua_ditambahkan():
    from app.drivers.zte_onu_actions import build_mgmt_ip_host_upsert

    cmds = build_mgmt_ip_host_upsert(
        1, 1, 5, mode="dhcp", vlan=100, profile="SMARTOLT-VOIPMNG-10M",
        wan_remote=True, iface_state={}, mng_state={})
    assert "tcont 2 profile SMARTOLT-VOIPMNG-10M" in cmds
    assert "service-port 2 vport 2 user-vlan 100 vlan 100" in cmds
    assert "no service-port 2" not in cmds
    assert "ip-host 2 dhcp-enable enable ping-response enable traceroute-response enable" in cmds


def test_mgmt_ip_upsert_inactive_hanya_yang_ada():
    from app.drivers.zte_c320 import parse_onu_running_state
    from app.drivers.zte_onu_actions import build_mgmt_ip_host_upsert

    iface, mng = parse_onu_running_state(_RUNNING_633)
    cmds = build_mgmt_ip_host_upsert(
        2, 3, 46, mode="inactive", iface_state=iface, mng_state=mng)
    assert cmds == [
        "interface gpon-onu_1/2/3:46",
        "no service-port 2", "no gemport 2", "no tcont 2", "exit",
        "pon-onu-mng gpon-onu_1/2/3:46",
        "no ip-host 2", "no vlan-filter-mode iphost 2", "no flow 2", "exit",
    ]
    assert build_mgmt_ip_host_upsert(
        1, 1, 5, mode="inactive", iface_state={}, mng_state={}) == []


def test_wan_vlan_upsert_sudah_sesuai_dan_ganti():
    from app.drivers.zte_c320 import parse_onu_running_state
    from app.drivers.zte_onu_actions import build_wan_vlan_upsert

    iface, mng = parse_onu_running_state(_RUNNING_633)
    mng = {**mng, "flow_pri_vlan": {1: [(0, 15), (0, 39)]},
           "vlan_filter": {1: [(0, 15)]}}
    # Pri 0 adalah slot pembawa WAN tunggal (semantik
    # _resolve_pri_vlan): entri pri 0 kedua membuat VLAN WAN
    # ambigu/tidak terbaca dan device menolak pri ganda,
    # jadi upsert mencabut pri 0 asing walau tujuan sudah
    # ada (putaran 236 D4). Entri pri bukan 0 tetap
    # VLAN terpasang yang tidak disentuh.
    assert build_wan_vlan_upsert(
        2, 3, 46, new_vlan=15, old_vlan=15,
        iface_state=iface, mng_state=mng) == [
        "pon-onu-mng gpon-onu_1/2/3:46",
        "no flow 1 pri 0 vlan 39",
        "exit",
    ]
    cmds = build_wan_vlan_upsert(
        2, 3, 46, new_vlan=19, old_vlan=15,
        iface_state=iface, mng_state=mng)
    assert cmds == [
        "interface gpon-onu_1/2/3:46",
        "no service-port 1",
        "service-port 1 vport 1 user-vlan 19 vlan 19",
        "exit",
        "pon-onu-mng gpon-onu_1/2/3:46",
        "no flow 1 pri 0 vlan 15",
        "no flow 1 pri 0 vlan 39",
        "flow 1 pri 0 vlan 19",
        "no vlan-filter iphost 1 pri 0 vlan 15",
        "vlan-filter iphost 1 pri 0 vlan 19",
        "exit",
    ]


def test_onu_mode_omci_upsert_pppoe_dan_bridging():
    from app.drivers import zte_onu_actions as za
    from app.drivers.zte_c320 import parse_onu_running_state
    iface_state, mng_state = parse_onu_running_state(_RUNNING_633)
    # PPPoE baru: L2 already matches, L3 menambah pppoe 1 saja.
    cmds = za.build_onu_mode_omci_upsert(
        2, 3, 46, onu_mode="routing", wan_mode="pppoe", wan_vlan=15,
        old_vlan=15, pppoe_username="user@mamura.net",
        pppoe_password="sandi", wan_remote=True,
        iface_state=iface_state, mng_state=mng_state)
    assert "pppoe 1 nat enable user user@mamura.net password sandi" in cmds
    assert not any(c.startswith("service-port") for c in cmds)
    # Keadaan yang sama lagi: tidak ada perintah.
    mng2 = {**mng_state, "pppoe": {1: {"nat": True, "user": "user@mamura.net",
                                        "password": "sandi"}},
            "security_mgmt": {1: "forward", 2: "forward"},
            "flow_pri_vlan": {1: [(0, 15)]}, "vlan_filter": {1: [(0, 15)]}}
    assert za.build_onu_mode_omci_upsert(
        2, 3, 46, onu_mode="routing", wan_mode="pppoe", wan_vlan=15,
        old_vlan=15, pppoe_username="user@mamura.net",
        pppoe_password="sandi", wan_remote=True,
        iface_state=iface_state, mng_state=mng2) == []
    # Bridging melepas pppoe 1, L2 tetap.
    cmds = za.build_onu_mode_omci_upsert(
        2, 3, 46, onu_mode="bridging", wan_mode="webpage", wan_vlan=15,
        old_vlan=15, wan_remote=True,
        iface_state=iface_state, mng_state=mng2)
    assert cmds == ["pon-onu-mng gpon-onu_1/2/3:46", "no pppoe 1", "exit"]


def test_prepare_onu_mode_validasi():
    from types import SimpleNamespace

    from app.core.exceptions import ValidationAppError
    from app.services.onu_action_service import _prepare_onu_mode
    onu = SimpleNamespace(wan_vlan=15)
    ok = _prepare_onu_mode(onu, {"onu_mode": "routing", "wan_mode": "pppoe",
                                 "wan_vlan": 15, "pppoe_username": "u@x.net",
                                 "pppoe_password": "p", "wan_remote_access": "any"})
    assert ok["wan_remote"] is True and ok["_old_wan_vlan"] == 15
    for bad in ({"onu_mode": "routing", "wan_mode": "pppoe", "wan_vlan": 15,
                 "pppoe_username": "u x", "pppoe_password": "p"},
                {"onu_mode": "routing", "wan_mode": "static", "wan_vlan": 15,
                 "wan_ip": "bukan-ip", "subnet_mask": "255.255.255.0",
                 "gateway": "10.0.0.1"},
                {"onu_mode": "routing", "wan_mode": "dhcp", "wan_vlan": 15,
                 "wan_remote_access": "acl"}):
        try:
            _prepare_onu_mode(onu, bad)
        except ValidationAppError:
            pass
        else:
            raise AssertionError(f"payload buruk lolos: {bad}")
