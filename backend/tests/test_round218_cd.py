"""Putaran 218 (rotasi C job/worker, D integrasi device).

Temuan D yang diperbaiki dan dibuktikan di sini:

D218-1 Sakelar boolean builder CLI menerima non-bool lewat
truthiness: `enabled="false"` menghasilkan perintah `enable`,
`wan_remote="false"` menghasilkan `security-mgmt ... mode
forward` (akses WAN dibuka padahal diminta tertutup). Builder
adalah titik terakhir sebelum after the command was sent ke device dan
validator lain di berkas yang sama (posisi, VLAN, kbps) sudah
menolak tipe salah; sakelar boolean kini menolak non-bool dengan
CommandValidationError. Lapisan service sudah menjawab 422 untuk
non-bool, jadi kontrak API is not berubah.

D218-2 `build_wan_vlan_upsert` menginterpolasi `old_vlan` ke
perintah pencabutan tanpa validate_vlan (saudara
`build_onu_mode_omci_full` sudah memvalidasi): Value non-int dari
baris korup menjadi token CLI karangan or pencabutan yang
diam-diam is not pernah cocok.

D218-3 `parse_attenuation` only mengambil token Rx/Tx/atenuasi
PERTAMA per baris arah, jadi baris gema tergabung dengan dua
token berbeda lolos first-wins dan melewati deteksi konflik
_resolve_dbm/_resolve_attenuation yang memang ada for itu.
Semua token baris kini dikumpulkan; Value berbeda = sel tidak
ter-resolve (None), Value sama tetap ter-resolve.

Area C diaudit tanpa perubahan on putaran ini (rincian di
laporan putaran): klaim/fencing/heartbeat, penundaan tanpa
penalti berbatas, stale-release dua sisi, anti-tumpuk indeks
parsial, dan prioritas tulis operator atas sinkron berkala
semuanya sudah keras dan teruji putaran-putaran sebelumnya.
"""

import pytest

from app.drivers import zte_onu_actions as za
from app.drivers.errors import CommandValidationError
from app.drivers.onu_report import parse_attenuation

SLOT, PORT, IDX = 4, 1, 11

NON_BOOL = ["false", "true", 1, 0, 1.0, None, [], ""]


# --- D218-1: sakelar boolean builder menolak non-bool ---------------

@pytest.mark.parametrize("bad", NON_BOOL)
def test_build_state_non_bool_ditolak(bad):
    with pytest.raises(CommandValidationError):
        za.build_state(SLOT, PORT, IDX, enabled=bad)


@pytest.mark.parametrize("bad", NON_BOOL)
def test_build_voip_non_bool_ditolak(bad):
    with pytest.raises(CommandValidationError):
        za.build_voip(SLOT, PORT, IDX, enabled=bad)


@pytest.mark.parametrize("bad", NON_BOOL)
def test_build_eth_port_non_bool_ditolak(bad):
    with pytest.raises(CommandValidationError):
        za.build_eth_port(SLOT, PORT, IDX, eth_port=1, enabled=bad,
                          mode="lan", vlan_id=15, allowed_vlans=None,
                          dhcp="onu")


@pytest.mark.parametrize("bad", NON_BOOL)
def test_build_wifi_port_non_bool_ditolak(bad):
    with pytest.raises(CommandValidationError):
        za.build_wifi_port(SLOT, PORT, IDX, wifi_port=1, enabled=bad,
                           mode="lan", vlan_id=15, allowed_vlans=None,
                           ssid="Rumah", auth_mode="wpa2",
                           password="kata-sandi-123", dhcp="none")


@pytest.mark.parametrize("bad", NON_BOOL)
def test_build_mgmt_ip_host_wan_remote_non_bool_ditolak(bad):
    with pytest.raises(CommandValidationError):
        za.build_mgmt_ip_host(SLOT, PORT, IDX, mode="dhcp", vlan=100,
                              profile="MGMT", wan_remote=bad)


@pytest.mark.parametrize("bad", NON_BOOL)
def test_build_mgmt_ip_host_upsert_wan_remote_non_bool_ditolak(bad):
    with pytest.raises(CommandValidationError):
        za.build_mgmt_ip_host_upsert(
            SLOT, PORT, IDX, mode="dhcp", vlan=100, profile="MGMT",
            wan_remote=bad, iface_state={}, mng_state={})


@pytest.mark.parametrize("bad", NON_BOOL)
def test_build_onu_mode_omci_full_wan_remote_non_bool_ditolak(bad):
    with pytest.raises(CommandValidationError):
        za.build_onu_mode_omci_full(
            SLOT, PORT, IDX, onu_mode="bridging", wan_mode="webpage",
            wan_vlan=15, wan_remote=bad)


@pytest.mark.parametrize("bad", NON_BOOL)
def test_build_onu_mode_omci_upsert_wan_remote_non_bool_ditolak(bad):
    with pytest.raises(CommandValidationError):
        za.build_onu_mode_omci_upsert(
            SLOT, PORT, IDX, onu_mode="bridging", wan_mode="webpage",
            wan_vlan=15, wan_remote=bad, iface_state={}, mng_state={})


def test_bool_sejati_tetap_menghasilkan_perintah_yang_sama():
    assert za.build_state(SLOT, PORT, IDX, enabled=True)[1] == "enable"
    assert za.build_state(SLOT, PORT, IDX, enabled=False)[1] == "disable"
    assert za.build_voip(SLOT, PORT, IDX, enabled=True)[1] == "voip protocol sip"
    assert za.build_voip(SLOT, PORT, IDX, enabled=False)[1] == "voip protocol none"
    eth = za.build_eth_port(SLOT, PORT, IDX, eth_port=1, enabled=False,
                            mode="lan", vlan_id=15, allowed_vlans=None,
                            dhcp="onu")
    assert "interface eth eth_0/1 state lock" in eth
    tutup = za.build_mgmt_ip_host(SLOT, PORT, IDX, mode="dhcp", vlan=100,
                                  profile="MGMT", wan_remote=False)
    assert any("mode discard" in c for c in tutup)
    assert not any("mode forward" in c for c in tutup)
    buka = za.build_mgmt_ip_host(SLOT, PORT, IDX, mode="dhcp", vlan=100,
                                 profile="MGMT", wan_remote=True)
    assert any("mode forward" in c for c in buka)


# --- D218-2: old_vlan upsert WAN divalidasi ---------------------------

@pytest.mark.parametrize("bad", ["100", True, 4095, 0, 100.0, [100]])
def test_build_wan_vlan_upsert_old_vlan_non_int_ditolak(bad):
    with pytest.raises(CommandValidationError):
        za.build_wan_vlan_upsert(
            SLOT, PORT, IDX, new_vlan=200, old_vlan=bad,
            iface_state={}, mng_state={})


def test_build_wan_vlan_upsert_old_vlan_sah_tetap_mencabut():
    cmds = za.build_wan_vlan_upsert(
        SLOT, PORT, IDX, new_vlan=200, old_vlan=100,
        iface_state={"service_port": {1: {"vport": 1, "user_vlan": 200,
                                          "vlan": 200}}},
        mng_state={"flow_pri_vlan": {1: [(0, 100)]},
                   "vlan_filter": {1: [(0, 100)]}})
    assert "no flow 1 pri 0 vlan 100" in cmds
    assert "no vlan-filter iphost 1 pri 0 vlan 100" in cmds
    assert "flow 1 pri 0 vlan 200" in cmds


# --- D218-3: token ganda satu baris arah = konflik, bukan first-wins --

def test_attenuation_rx_ganda_berbeda_satu_baris_konflik():
    out = ("1310nm Rx: -16.80 Tx: 1.90\n"
           "1490nm Tx: 2.50 Rx: -21.30 Rx: -19.00\n")
    reading = parse_attenuation(out)
    assert reading.rx is None
    assert reading.raw_rx is None
    assert reading.olt_tx == pytest.approx(2.50)
    assert reading.olt_rx == pytest.approx(-16.80)
    assert reading.tx == pytest.approx(1.90)


def test_attenuation_rx_ganda_sama_satu_baris_tetap_terbaca():
    out = "1490nm Tx: 2.50 Rx: -21.30 Rx: -21.30\n"
    reading = parse_attenuation(out)
    assert reading.rx == pytest.approx(-21.30)
    assert reading.olt_tx == pytest.approx(2.50)


def test_attenuation_db_ganda_berbeda_satu_baris_konflik():
    out = ("1490nm Tx :7.236(dbm) Rx:-26.576(dbm) 33.812(dB) 30.100(dB)\n"
           "1310nm Rx :-18.240(dbm) Tx:2.250(dbm) 20.490(dB)\n")
    reading = parse_attenuation(out)
    assert reading.att_down is None
    # Nilai dibulatkan dua desimal oleh dbm_float/_attenuation_float.
    assert reading.att_up == pytest.approx(20.49)
    assert reading.rx == pytest.approx(-26.58)
    assert reading.olt_rx == pytest.approx(-18.24)


def test_attenuation_tx_ganda_berbeda_baris_up_konflik():
    out = "up Tx: 2.10 Tx: 3.40 Rx: -25.30\n"
    reading = parse_attenuation(out)
    assert reading.tx is None
    assert reading.olt_rx == pytest.approx(-25.30)
