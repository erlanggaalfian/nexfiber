"""Putaran 381, antrean test ONU item 5 (2026-12-12 17:55 WIB).

Authorize ulang ONU baru FHTTC19C689D di TGR (C300) sesudah
delete gagal permanen: job 233216 CommandRejectedError "OLT
rejected command 'flow 1 switch switch_0/1'; commands after it
were not sent", ONU tertinggal config_state failed. Stanza
pon-onu-mng ONU baru kosong di running-config, tetapi
perangkat menolak pembuatan flow 1 dengan %Code 63869-GPONRM
"Record already exists": flow 1 switch_0/1 adalah record
implisit bawaan yang tidak tampil di stanza kosong.

Pembanding SmartOLT produksi (driver zte_c300.py/zte_c320.py
di server): authorize tidak pernah mengirim `flow 1 switch`,
langsung `flow mode 1...`, `flow 1 pri 0 vlan`, `gemport 1
flow 1`, switchport-bind; yang dikirim hanya `flow 2 switch
switch_0/1` untuk jalur manajemen.

Perbaikan yang dipin di sini: bila keadaan mng terbaca dan
flow 1 tidak terbukti ada (tanpa jejak flow_switch/flow_mode/
flow_pri_vlan/gemport_flow untuk 1), templat tidak mengirim
`flow 1 switch switch_0/1` karena record implisitnya sudah
ada. Bila flow 1 terbukti ada, urutan lama dipertahankan
(`no flow 1` lalu buat ulang). Keadaan tidak terbaca (None)
tetap urutan penuh lama.
"""

import pytest

from app.drivers import zte_onu_actions as za
from app.drivers.types import AuthorizeRequest
from app.drivers.zte_c320 import ZteC320Driver

SLOT, PORT, IDX = 2, 6, 106
IFACE = f"gpon-onu_1/{SLOT}/{PORT}:{IDX}"

# Stanza interface ONU yang baru dibuat sesudah delete +
# authorize ulang: belum ada tcont/gemport/service-port.
_IFACE_BARU = f"interface {IFACE}\n  name test\n!\n"


class _FakeCli:
    """CLI palsu C300 job 233216: stanza pon-onu-mng kosong,
    `flow 1 switch switch_0/1` ditolak %Code 63869 (record
    implisit sudah ada), perintah lain diterima."""

    def __init__(self):
        self.sent: list[str] = []

    async def send_command(self, command, **_kw):
        self.sent.append(command)
        if command.startswith("show running-config interface"):
            return _IFACE_BARU
        if command.startswith("show onu running config"):
            return ""
        if command.startswith("show gpon onu baseinfo"):
            return (f"{IFACE}   ALL-ONT     sn      "
                    "SN:FHTTC19C689D         ready\n")
        if command == "flow 1 switch switch_0/1":
            return ("%Code 63869-GPONRM : Record already exists.\n"
                    "ZXAN(config)#")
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


@pytest.mark.asyncio
async def test_authorize_baru_tanpa_flow_1_switch_implisit(monkeypatch):
    cli = _FakeCli()
    drv = ZteC320Driver("192.0.2.78", "u", "p", "ssh", 22, "c", 161)
    monkeypatch.setattr(drv, "_open_cli", lambda: _CliCtx(cli))
    req = AuthorizeRequest(
        slot=SLOT, port=PORT, onu_id=IDX, onu_type="ALL-ONT",
        serial_number="FHTTC19C689D", auth_type="sn", name="test",
        upload_profile="HFA_Lite_UP", download_profile="HFA_Lite_DN",
        vlan_id=68, mgmt_vlan=100, mgmt_profile="VOIPMNG-10M",
        mgmt_mode="dhcp")
    result = await drv.authorize(req)
    assert result.success, result.message
    # Record implisit tidak dibuat ulang, tetapi sisa templat
    # flow 1 dan jalur manajemen tetap terkirim seperti
    # urutan SmartOLT.
    assert "flow 1 switch switch_0/1" not in cli.sent
    for expected in (
            "flow mode 1 tag-filter vlan-filter untag-filter discard",
            "flow 1 pri 0 vlan 68",
            "gemport 1 flow 1",
            "flow 2 switch switch_0/1",
            "ip-host 2 dhcp-enable enable ping-response enable "
            "traceroute-response enable"):
        assert expected in cli.sent, expected


def _template(mng_state):
    return za.build_onu_full_template(
        SLOT, PORT, IDX, wan_vlan=68, mgmt_vlan=100,
        mgmt_profile="VOIPMNG-10M",
        iface_state={"service_port": {}}, mng_state=mng_state)


def test_builder_state_terbaca_flow1_absen_tanpa_flow_1_switch():
    cmds = _template({})
    assert "flow 1 switch switch_0/1" not in cmds
    assert "no flow 1" not in cmds
    # Sisa flow 1 dan flow 2 tetap dikirim.
    for expected in (
            "flow mode 1 tag-filter vlan-filter untag-filter discard",
            "flow 1 pri 0 vlan 68",
            "gemport 1 flow 1",
            "flow 2 switch switch_0/1"):
        assert expected in cmds, expected


@pytest.mark.parametrize("key,value", [
    ("flow_switch", {1: "switch_0/1"}),
    ("flow_mode", {1: "tag-filter vlan-filter untag-filter discard"}),
    ("flow_pri_vlan", {1: [(0, 68)]}),
    ("gemport_flow", {1: 1}),
])
def test_builder_flow1_terbukti_ada_bongkar_lalu_buat_ulang(key, value):
    cmds = _template({key: value})
    assert cmds.index("no flow 1") < cmds.index(
        "flow 1 switch switch_0/1")


def test_builder_state_none_urutan_lama_memuat_keduanya():
    cmds = za.build_onu_full_template(
        SLOT, PORT, IDX, wan_vlan=68, mgmt_vlan=100,
        mgmt_profile="VOIPMNG-10M")
    assert cmds.index("no flow 1") < cmds.index(
        "flow 1 switch switch_0/1")
