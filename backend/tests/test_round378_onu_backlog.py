"""Putaran 378, antrean test ONU item 1 (2026-12-12 17:25 WIB).

Authorize ONU baru FHTTC19C689D di TGR (C300) gagal permanen:
job 232883 CommandRejectedError "OLT rejected command
'no service-port 2'; commands after it were not sent", ONU
tertinggal config_state failed. Templat penuh membongkar dulu
secara buta (`no service-port 2`, `no flow 1`, `no ip-host 2`,
...) padahal authorize sudah membaca keadaan perangkat untuk
upsert blok penerapan (konsep pemilik 2026-12-04, DECISIONS.md
"Mgmt IP dan Setup WAN upsert": tambahkan yang belum ada,
perbarui yang berbeda, jangan sentuh yang sudah sama).
Penghapusan target yang belum ada memang ditandai absent_ok,
tetapi toleransi itu hanya bekerja bila teks penolakan
ketiadaan perangkat dikenali is_absence_output; penolakan
C300 pada job itu tidak dikenali, jadi urutan berhenti.

Perbaikan yang dipin di sini: templat penuh menilai keadaan
terbaca yang sama. Perintah `no ...` hanya dikirim bila
targetnya terbukti ada di perangkat, service-port 2 yang
sudah persis tidak dibongkar-pasang ulang, dan yang berbeda
tetap dibongkar lalu dibuat ulang. Keadaan tidak terbaca
(None) tetap jatuh ke urutan penuh lama. Jalur pemulihan
baris aktif config_state failed (resync = authorize ulang,
entry-exists) melewati titik yang sama tanpa penghapusan
buta itu.
"""

import pytest

from app.drivers import zte_onu_actions as za
from app.drivers.types import AuthorizeRequest
from app.drivers.zte_c320 import ZteC320Driver

SLOT, PORT, IDX = 2, 6, 106
IFACE = f"gpon-onu_1/{SLOT}/{PORT}:{IDX}"

# Stanza interface ONU yang baru dibuat: belum ada service-port,
# tcont, gemport apa pun. Stanza pon-onu-mng belum ada sama
# sekali (bacaan kosong = memang belum ada konfigurasi mng).
_IFACE_BARU = f"interface {IFACE}\n  name test\n!\n"
# Keadaan sesudah kegagalan item 1: service-port 1 WAN sudah
# terpasang blok penerapan, templat berhenti sebelum
# service-port 2 dibuat, jadi manajemen belum ada.
_IFACE_FAILED = (
    f"interface {IFACE}\n"
    "  name test\n"
    "  tcont 1 profile HFA_Lite_UP\n"
    "  gemport 1 tcont 1\n"
    "  gemport 1 traffic-limit downstream HFA_Lite_DN\n"
    "  service-port 1 vport 1 user-vlan 68 vlan 68\n"
    "!\n"
)


class _FakeCli:
    """CLI palsu C300: penghapusan target absen ditolak %Error
    yang teksnya bukan penanda ketiadaan yang dikenali
    is_absence_output (persis kegagalan job 232883: absent_ok
    tidak menolong), perintah lain diterima."""

    def __init__(self, iface_cfg: str, *, entry_exists: bool = False):
        self.iface_cfg = iface_cfg
        self.entry_exists = entry_exists
        self.sent: list[str] = []

    async def send_command(self, command, **_kw):
        self.sent.append(command)
        if command.startswith("show running-config interface"):
            return self.iface_cfg
        if command.startswith("show onu running config"):
            return ""
        if command.startswith("show gpon onu baseinfo"):
            return (f"{IFACE}   ALL-ONT     sn      "
                    "SN:FHTTC19C689D         ready\n")
        if self.entry_exists and command.startswith(f"onu {IDX} type"):
            return ("%Code 62391-GPONSRV : The entry is existed. "
                    "This is a re-create operation.\nZXAN(config)#")
        if command.startswith("no "):
            return "%Error 20206: command rejected by device\nZXAN(config)#"
        if command == "write":
            return "Writing configuration into flash....[OK]\nZXAN#"
        return "ZXAN(config)#"


class _CliCtx:
    def __init__(self, cli):
        self._cli = cli

    async def __aenter__(self):
        return self._cli

    async def __aexit__(self, *_exc):
        return None


def _req() -> AuthorizeRequest:
    return AuthorizeRequest(
        slot=SLOT, port=PORT, onu_id=IDX, onu_type="ALL-ONT",
        serial_number="FHTTC19C689D", auth_type="sn", name="test",
        upload_profile="HFA_Lite_UP", download_profile="HFA_Lite_DN",
        vlan_id=68, mgmt_vlan=100, mgmt_profile="VOIPMNG-10M",
        mgmt_mode="dhcp")


def _driver(cli: _FakeCli, monkeypatch) -> ZteC320Driver:
    drv = ZteC320Driver("192.0.2.78", "u", "p", "ssh", 22, "c", 161)
    monkeypatch.setattr(drv, "_open_cli", lambda: _CliCtx(cli))
    return drv


@pytest.mark.asyncio
async def test_authorize_baru_tanpa_hapus_buta_service_port_2(monkeypatch):
    cli = _FakeCli(_IFACE_BARU)
    result = await _driver(cli, monkeypatch).authorize(_req())
    assert result.success, result.message
    # Tidak satu pun penghapusan dikirim: semua target templat
    # terbukti belum ada dari bacaan keadaan.
    assert not [c for c in cli.sent if c.startswith("no ")]
    assert "service-port 2 vport 2 user-vlan 100 vlan 100" in cli.sent
    assert "ip-host 2 dhcp-enable enable ping-response enable " \
        "traceroute-response enable" in cli.sent


@pytest.mark.asyncio
async def test_resync_baris_failed_melewati_titik_yang_sama(monkeypatch):
    # Pemulihan baris aktif config_state failed: entry sudah ada
    # di perangkat (62391), serial terverifikasi sama, keadaan
    # terbaca tanpa service-port 2. Resync tidak boleh berhenti
    # lagi pada penghapusan buta yang sama.
    cli = _FakeCli(_IFACE_FAILED, entry_exists=True)
    result = await _driver(cli, monkeypatch).authorize(_req())
    assert result.success, result.message
    assert "no service-port 2" not in cli.sent
    assert "service-port 2 vport 2 user-vlan 100 vlan 100" in cli.sent


def test_templat_state_terbaca_upsert_service_port_2():
    kosong = za.build_onu_full_template(
        SLOT, PORT, IDX, wan_vlan=68, mgmt_vlan=100,
        mgmt_profile="VOIPMNG-10M",
        iface_state={"service_port": {}}, mng_state={})
    assert not [c for c in kosong if c.startswith("no ")]
    assert "service-port 2 vport 2 user-vlan 100 vlan 100" in kosong

    sama = za.build_onu_full_template(
        SLOT, PORT, IDX, wan_vlan=68, mgmt_vlan=100,
        mgmt_profile="VOIPMNG-10M",
        iface_state={"service_port": {
            2: {"vport": 2, "user_vlan": 100, "vlan": 100}}},
        mng_state={})
    # Sudah persis: jangan sentuh (device menolak service-port
    # yang sama dengan 66661 bila dibuat ulang tanpa hapus).
    assert "no service-port 2" not in sama
    assert not [c for c in sama if c.startswith("service-port 2")]

    beda = za.build_onu_full_template(
        SLOT, PORT, IDX, wan_vlan=68, mgmt_vlan=100,
        mgmt_profile="VOIPMNG-10M",
        iface_state={"service_port": {
            2: {"vport": 2, "user_vlan": 99, "vlan": 99}}},
        mng_state={"flow_switch": {1: "switch_0/1", 2: "switch_0/1"},
                   "vlan_filter_mode": {1: "x", 2: "x"},
                   "ip_host": {2: {"mode": "dhcp"}}})
    # Berbeda/terbukti ada: bongkar dulu tetap dikirim, urutan
    # hapus sebelum buat ulang dipertahankan.
    assert beda.index("no service-port 2") < beda.index(
        "service-port 2 vport 2 user-vlan 100 vlan 100")
    for expected in ("no vlan-filter-mode iphost 1", "no flow 1",
                     "no ip-host 2", "no vlan-filter-mode iphost 2",
                     "no flow 2"):
        assert expected in beda


def test_templat_tanpa_state_urutan_penuh_lama():
    # Keadaan tidak terbaca (None): kontrak DECISIONS.md, jatuh
    # ke urutan penuh lama yang membongkar dulu + absent_ok.
    cmds = za.build_onu_full_template(
        SLOT, PORT, IDX, wan_vlan=68, mgmt_vlan=100,
        mgmt_profile="VOIPMNG-10M")
    for expected in ("no service-port 2", "no vlan-filter-mode iphost 1",
                     "no flow 1", "no ip-host 2",
                     "no vlan-filter-mode iphost 2", "no flow 2"):
        assert expected in cmds
