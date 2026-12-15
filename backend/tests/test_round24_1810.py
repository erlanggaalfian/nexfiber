"""Putaran 24 (jalan 2026-12-04 18:10 WIB): kelengkapan per walk per PON
pada cermin provisioning, plus perbaikan audit E/F yang terbukti cacat
dari kode (duplikat host-VLAN bertentangan, %Error fetch_onu_detail,
TR-069 management tanpa VLAN, status log VPN tak terbaca, host health
GenieACS, sentinel Rx -1, disconnect sesi teracuni, byte SSID).

Semua fixture sintetis, DB dan transport palsu, is not menyentuh
device or berkas produksi.
"""

import asyncio
import threading
import time
from datetime import UTC, datetime
from types import SimpleNamespace

import httpx
import pytest

from app.core.exceptions import DriverError
from app.drivers import onu_report
from app.drivers.errors import CommandValidationError
from app.drivers.transport.ssh import SshTransport
from app.drivers.types import OnuProvisioning, OltProvisioning
from app.drivers.zte_c320 import (
    OID_ONU_DISTANCE,
    OID_ONU_GEMPORT_DOWN_PROFILE_REF,
    OID_ONU_SERVICE_PORT_VLAN,
    OID_ONU_TCONT_PROFILE_REF,
    OID_TCONT_PROFILE_MAX_KBPS,
    OID_TCONT_PROFILE_NAME,
    OID_TRAFFIC_PROFILE_NAME,
    OID_TRAFFIC_PROFILE_PIR_KBPS,
    ZteC320Driver,
    _decode_onu_rx_dbm,
    encode_pon_ifindex,
)
from app.drivers.zte_onu_actions import build_tr069, validate_ssid
from app.models.onu import Onu
from app.services import genieacs_service as acs
from app.services import onboarding_sync
from app.services import vpn_service as vpn


class _Olt:
    id = 31
    owner_id = 1


def _onu(pon_port_id, onu_index, onu_id, **kw):
    onu = Onu(olt_id=31, pon_port_id=pon_port_id, onu_index=onu_index,
              serial_number=f"TESTSN{onu_id:08d}")
    onu.id = onu_id
    onu.download_speed_profile_id = 1
    onu.upload_speed_profile_id = 2
    onu.line_profile_id = "PAKET20_DN"
    onu.srv_profile_id = "PAKET20_UP"
    onu.vlan_id = 70
    onu.service_vlan_ids = [15]
    for key, value in kw.items():
        setattr(onu, key, value)
    return onu


class _ProvDb:
    async def execute(self, stmt):
        class _Rv:
            def scalars(self_inner):
                return iter([
                    SimpleNamespace(id=70, vlan_id=15, type="service",
                                    is_active=True),
                    SimpleNamespace(id=71, vlan_id=100, type="management",
                                    is_active=True),
                ])

            def all(self_inner):
                return list(self_inner.scalars())
        return _Rv()


def _profiles():
    return [
        SimpleNamespace(name="PAKET50_DN", direction="download", kbps=51200),
        SimpleNamespace(name="PAKET50_UP", direction="upload", kbps=10240),
    ]


async def _run_provisioning(monkeypatch, onus_by_pos, provisioning):
    async def fake_by_position(db, olt_id, onus):
        return onus_by_pos

    async def fake_profile(db, olt_id, device_name, direction, kbps):
        return SimpleNamespace(id=42 if direction == "download" else 43)

    monkeypatch.setattr(onboarding_sync, "_onus_by_position", fake_by_position)
    monkeypatch.setattr(onboarding_sync.speed_profile_service,
                        "get_or_create_from_device", fake_profile)
    return await onboarding_sync._provisioning_from_snmp(
        _ProvDb(), _Olt(), provisioning, list(onus_by_pos.values()),
        datetime.now(UTC))


# ------------------------------------------------- cermin provisioning

async def test_walk_terpotong_tidak_melepas_tautan_dan_vlan_pon_ekor(monkeypatch):
    """Walk referensi profil + VLAN berhenti on PON 6/2 padahal roster
    punya PON 6/3 (item 6/3 ada dari walk jarak): PON 6/1 yang dilewati
    utuh tetap tersinkron destruktif, PON 6/2 (jangkauan terakhir) dan
    6/3 (tidak tercapai) mempertahankan tautan profil dan VLAN lama.
    Bukti positif profil on PON is not lengkap tetap diterapkan, daftar
    VLAN positif on PON is not lengkap is not (bisa potongan)."""
    onu_a = _onu(91, 1, 1)   # PON 6/1 lengkap
    onu_b = _onu(92, 1, 2)   # PON 6/2 jangkauan terakhir
    onu_b2 = _onu(92, 2, 3)  # PON 6/2 bukti positif
    onu_c = _onu(93, 1, 4)   # PON 6/3 tidak tercapai walk destruktif
    by_pos = {(6, 1, 1): onu_a, (6, 2, 1): onu_b, (6, 2, 2): onu_b2,
              (6, 3, 1): onu_c}
    provisioning = OltProvisioning(
        profiles=_profiles(),
        onus=[
            OnuProvisioning(slot=6, port=1, onu_id=1, vlan_ids=[]),
            OnuProvisioning(slot=6, port=2, onu_id=1, vlan_ids=[]),
            OnuProvisioning(slot=6, port=2, onu_id=2,
                            download_profile="PAKET50_DN", vlan_ids=[100]),
            OnuProvisioning(slot=6, port=3, onu_id=1, vlan_ids=[],
                            distance_m=800),
        ],
        vlan_rows_decoded=1,
        profile_ref_rows={"download": 1, "upload": 1},
        walk_reach={"download": (6, 2, 2), "upload": (6, 2, 2),
                    "vlan": (6, 2, 2)},
    )
    stats = await _run_provisioning(monkeypatch, by_pos, provisioning)

    # PON 6/1 lengkap: profil dicabut dan VLAN dikosongkan jujur.
    assert onu_a.download_speed_profile_id is None
    assert onu_a.upload_speed_profile_id is None
    assert onu_a.line_profile_id is None and onu_a.srv_profile_id is None
    assert onu_a.service_vlan_ids == [] and onu_a.vlan_id is None
    # PON 6/2 jangkauan terakhir: not proven utuh, semua dipertahankan.
    assert onu_b.download_speed_profile_id == 1
    assert onu_b.upload_speed_profile_id == 2
    assert onu_b.service_vlan_ids == [15] and onu_b.vlan_id == 70
    # PON 6/2 bukti positif: profil baru diterapkan, upload tanpa bukti
    # dipertahankan, daftar VLAN tidak ditimpa potongan walk.
    assert onu_b2.download_speed_profile_id == 42
    assert onu_b2.line_profile_id == "PAKET50_DN"
    assert onu_b2.upload_speed_profile_id == 2
    assert onu_b2.service_vlan_ids == [15] and onu_b2.vlan_id == 70
    # PON 6/3 tidak tercapai: dipertahankan, jarak tetap diterapkan.
    assert onu_c.download_speed_profile_id == 1
    assert onu_c.service_vlan_ids == [15] and onu_c.vlan_id == 70
    assert onu_c.distance_m == 800
    assert stats["profile_mirror_skipped_incomplete_walk"] == 5
    assert stats["vlan_mirror_skipped_incomplete_walk"] == 3


async def test_walk_lengkap_sampai_pon_terakhir_tetap_mencerminkan(monkeypatch):
    """Walk yang mencapai PON terakhir roster adalah lengkap: pencabutan
    profil dan VLAN on PON ekor tetap dicerminkan (penjaga tidak
    membekukan cermin selamanya)."""
    onu_a = _onu(91, 1, 1)
    onu_c = _onu(93, 1, 4)
    by_pos = {(6, 1, 1): onu_a, (6, 3, 1): onu_c}
    provisioning = OltProvisioning(
        profiles=_profiles(),
        onus=[
            OnuProvisioning(slot=6, port=1, onu_id=1, vlan_ids=[15]),
            OnuProvisioning(slot=6, port=3, onu_id=1, vlan_ids=[]),
        ],
        vlan_rows_decoded=1,
        profile_ref_rows={"download": 1, "upload": 1},
        walk_reach={"download": (6, 3, 1), "upload": (6, 3, 1),
                    "vlan": (6, 3, 1)},
    )
    await _run_provisioning(monkeypatch, by_pos, provisioning)
    assert onu_c.download_speed_profile_id is None
    assert onu_c.upload_speed_profile_id is None
    assert onu_c.service_vlan_ids == [] and onu_c.vlan_id is None


async def test_kelengkapan_per_walk_mandiri(monkeypatch):
    """Walk download terpotong is not menahan cermin upload dan VLAN
    yang walk-nya lengkap sampai PON terakhir."""
    onu_a = _onu(91, 1, 1)
    onu_c = _onu(93, 1, 4)
    by_pos = {(6, 1, 1): onu_a, (6, 3, 1): onu_c}
    provisioning = OltProvisioning(
        profiles=_profiles(),
        onus=[
            OnuProvisioning(slot=6, port=1, onu_id=1,
                            download_profile="PAKET50_DN", vlan_ids=[15]),
            OnuProvisioning(slot=6, port=3, onu_id=1, vlan_ids=[]),
        ],
        vlan_rows_decoded=1,
        profile_ref_rows={"download": 1, "upload": 1},
        walk_reach={"download": (6, 1, 1), "upload": (6, 3, 1),
                    "vlan": (6, 3, 1)},
    )
    await _run_provisioning(monkeypatch, by_pos, provisioning)
    assert onu_c.download_speed_profile_id == 1  # walk download terpotong
    assert onu_c.upload_speed_profile_id is None  # walk upload lengkap
    assert onu_c.service_vlan_ids == [] and onu_c.vlan_id is None


async def test_driver_melaporkan_jangkauan_per_walk(monkeypatch):
    driver = ZteC320Driver(
        host="10.0.0.1", cli_username="a", cli_password="x",
        cli_protocol="ssh", cli_port=22, snmp_community="public",
        snmp_port=161)
    ifx61 = encode_pon_ifindex(6, 1)
    opt61 = (1 << 28) | (6 << 8) | 1
    opt62 = (1 << 28) | (6 << 8) | 2
    rows = {
        OID_TCONT_PROFILE_NAME: [(f"{OID_TCONT_PROFILE_NAME}.11", "PAKET_UP")],
        OID_TCONT_PROFILE_MAX_KBPS: [(f"{OID_TCONT_PROFILE_MAX_KBPS}.11", 10240)],
        OID_TRAFFIC_PROFILE_NAME: [(f"{OID_TRAFFIC_PROFILE_NAME}.21", "PAKET_DN")],
        OID_TRAFFIC_PROFILE_PIR_KBPS: [
            (f"{OID_TRAFFIC_PROFILE_PIR_KBPS}.21", 51200)],
        OID_ONU_TCONT_PROFILE_REF: [
            (f"{OID_ONU_TCONT_PROFILE_REF}.{ifx61}.1.1", 11)],
        OID_ONU_GEMPORT_DOWN_PROFILE_REF: [
            (f"{OID_ONU_GEMPORT_DOWN_PROFILE_REF}.{ifx61}.1.1", 21),
            (f"{OID_ONU_GEMPORT_DOWN_PROFILE_REF}.{ifx61}.2.1", 21)],
        OID_ONU_SERVICE_PORT_VLAN: [
            (f"{OID_ONU_SERVICE_PORT_VLAN}.{ifx61}.1.1.100", 16484)],
        OID_ONU_DISTANCE: [
            (f"{OID_ONU_DISTANCE}.{opt61}.1", 500),
            (f"{OID_ONU_DISTANCE}.{opt62}.1", 600)],
    }

    async def fake_bulkwalk(oid, stop_oid=None):
        return rows.get(oid, [])

    monkeypatch.setattr(driver._snmp, "bulkwalk", fake_bulkwalk)
    result = await driver.fetch_provisioning()
    assert result.walk_reach == {"upload": (6, 1, 1), "download": (6, 1, 2),
                                 "vlan": (6, 1, 1)}
    by_pos = {(o.slot, o.port, o.onu_id): o for o in result.onus}
    assert by_pos[(6, 1, 1)].download_profile == "PAKET_DN"
    assert by_pos[(6, 1, 1)].vlan_ids == [100]
    # ONU PON 6/2 hanya terbaca walk jarak: item ada tanpa profil/VLAN,
    # persis keadaan yang dulu menutupi truncasi walk destruktif.
    assert by_pos[(6, 2, 1)].distance_m == 600
    assert by_pos[(6, 2, 1)].download_profile is None
    assert by_pos[(6, 2, 1)].vlan_ids == []


# ------------------------------------------------- parser host-VLAN

def test_host_vlan_duplikat_bertentangan_tidak_ter_resolve():
    running = (
        "vlan-filter iphost 1 pri 0 vlan 15\n"
        "vlan-filter iphost 1 pri 0 vlan 231\n"
        "vlan-filter iphost 2 pri 2 vlan 231\n"
        "vlan-filter iphost 2 pri 2 vlan 231\n"
    )
    # Host 1 konflik: dikeluarkan. Host 2 duplikat sama: tetap sah.
    assert onu_report._host_vlan_map(running) == {2: 231}
    # IP host konflik tidak boleh diklasifikasikan management/WAN.
    report = "Host ID: 1\nCurrent IP address: 192.0.2.5\n"
    assert onu_report.parse_current_ip(report, running, {231}) is None
    assert onu_report.parse_wan_ip(report, running, {231}) is None


def test_host_vlan_fallback_bertentangan_dilewati():
    running = (
        "ip-host 1 dhcp-enable enable\n"
        "gemport 1 flow 1\n"
        "flow 1 pri 0 vlan 15\n"
        "flow 1 pri 0 vlan 77\n"
    )
    assert onu_report._host_vlan_map(running) == {}


def test_parse_management_ip_konflik_menjadi_tidak_terbaca():
    running = (
        "ip-host 2 ip-address 10.31.0.9/24\n"
        "gemport 2 flow 2\n"
        "flow 2 pri 2 vlan 231\n"
        "flow 2 pri 2 vlan 100\n"
    )
    assert onu_report.parse_management_ip(running) is None
    # Duplikat sama persis bukan konflik.
    ok = running.replace("flow 2 pri 2 vlan 100", "flow 2 pri 2 vlan 231")
    assert onu_report.parse_management_ip(ok) == [(231, "static", "10.31.0.9", "255.255.255.0", None, None)]


def test_parse_wan_vlan_flow1_bertentangan():
    assert onu_report.parse_wan_vlan(
        "flow 1 pri 0 vlan 15\nflow 1 pri 0 vlan 77\n") is None
    assert onu_report.parse_wan_vlan(
        "flow 1 pri 0 vlan 15\nflow 1 pri 0 vlan 15\n") == 15


# ------------------------------------------------- fetch_onu_detail %Error

class _FakeCli:
    def __init__(self, outputs):
        self.outputs = outputs

    async def show(self, command, read_timeout=60):
        for key, value in self.outputs.items():
            if key in command:
                return value
        return ""


def _detail_driver(outputs):
    driver = ZteC320Driver(
        host="10.0.0.1", cli_username="a", cli_password="x",
        cli_protocol="ssh", cli_port=22, snmp_community="public",
        snmp_port=161)
    cli = _FakeCli(outputs)

    class _Ctx:
        async def __aenter__(self):
            return cli

        async def __aexit__(self, *_exc):
            return None

    driver._open_cli = lambda: _Ctx()
    return driver


_OK_OUTPUTS = {
    "detail-info": "Phase state: working\nRx optical power: -22.50 dBm\n",
    "attenuation": "Rx : -22.50 dBm\n",
    "equip": "Software version: V1.0\n",
    "running-config interface": "interface gpon-onu_1/6/1:1\n name TEST\n",
}


async def test_fetch_onu_detail_error_detail_info_gagal_jujur():
    outputs = {**_OK_OUTPUTS, "detail-info": "%Error 20203: Incomplete command"}
    with pytest.raises(DriverError):
        await _detail_driver(outputs).fetch_onu_detail(6, 1, 1)


async def test_fetch_onu_detail_error_running_config_gagal_jujur():
    outputs = {**_OK_OUTPUTS,
               "running-config interface": "%Error 62391: ONU does not exist"}
    with pytest.raises(DriverError):
        await _detail_driver(outputs).fetch_onu_detail(6, 1, 1)


async def test_fetch_onu_detail_atenuasi_error_tetap_tidak_terbaca():
    outputs = {**_OK_OUTPUTS, "attenuation": "%Error: not supported",
               "detail-info": "Phase state: working\n"}
    detail = await _detail_driver(outputs).fetch_onu_detail(6, 1, 1)
    assert detail.phase_state == "working"
    assert detail.rx_power_dbm is None


# ------------------------------------------------- TR-069 builder

def test_build_tr069_management_tanpa_vlan_ditolak():
    with pytest.raises(CommandValidationError):
        build_tr069(1, 2, 5, acs_url="http://acs.example:7547")
    with pytest.raises(CommandValidationError):
        build_tr069(1, 2, 5, acs_url="http://acs.example:7547",
                    vlan_mode="bogus", mgmt_vlan=99)
    # Nonaktifkan tetap boleh tanpa VLAN.
    assert build_tr069(1, 2, 5, acs_url=None)[1] == "tr069-mgmt 1 state lock"


# ------------------------------------------------- VPN status log

class _VpnDb:
    def __init__(self, tunnels):
        self.tunnels = tunnels
        self.committed = False

    async def execute(self, stmt):
        tunnels = self.tunnels

        class _Scalars:
            def all(self_inner):
                return list(tunnels)

            def __iter__(self_inner):
                return iter(tunnels)

        class _R:
            def scalars(self_inner):
                return _Scalars()
        return _R()

    async def commit(self):
        self.committed = True


async def test_sync_status_log_tak_terbaca_mempertahankan_keadaan(monkeypatch, tmp_path):
    tunnel = SimpleNamespace(username="mikrotik-1", status="connected",
                             client_ip="203.0.113.9", tunnel_ip="10.198.198.2",
                             last_seen_at=None, routes=["10.9.0.0/24"])
    monkeypatch.setattr(vpn, "STATUS_LOG", tmp_path / "tidak-ada.log")
    run_calls = []

    async def fake_run(args, *, stdin=None):
        run_calls.append(args)

    monkeypatch.setattr(vpn, "_run", fake_run)
    db = _VpnDb([tunnel])
    out = await vpn.sync_status(db)
    assert out["status_log_readable"] is False
    assert out["connected"] == 1
    assert tunnel.status == "connected"
    assert tunnel.tunnel_ip == "10.198.198.2"
    assert run_calls == []  # tidak ada route dicabut


async def test_sync_status_log_terbaca_kosong_tetap_putus(monkeypatch, tmp_path):
    log = tmp_path / "openvpn-status.log"
    log.write_text("TITLE,OpenVPN\nEND\n")
    tunnel = SimpleNamespace(username="mikrotik-1", status="connected",
                             client_ip="203.0.113.9", tunnel_ip="10.198.198.2",
                             last_seen_at=None, routes=[])
    monkeypatch.setattr(vpn, "STATUS_LOG", log)
    out = await vpn.sync_status(_VpnDb([tunnel]), apply_routes=False)
    assert out["status_log_readable"] is True
    assert out["connected"] == 0
    assert tunnel.status == "disconnected"


# ------------------------------------------------- GenieACS health

async def test_health_memakai_host_nbi_yang_dikonfigurasi():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url)
        # GET daftar device NBI nyata menjawab JSON array; body
        # kosong 200 adalah balasan rusak (putaran 50), bukan NBI sehat.
        if request.method == "GET":
            return httpx.Response(200, json=[])
        # Jawaban khas GenieACS nyata (putaran 119): CWMP 405,
        # NBI 404 berheader versi, FS 404.
        if request.url.port == 7547:
            return httpx.Response(405)
        if request.url.port == 7567:
            return httpx.Response(404)
        return httpx.Response(404, headers={"GenieACS-Version": "1.2.13"})

    client = acs.GenieAcsClient("http://acs.test:18080",
                                transport=httpx.MockTransport(handler))
    out = await client.health()
    assert {u.host for u in seen} == {"acs.test"}
    assert {u.port for u in seen} == {7547, 18080, 7567}
    assert out["services"]["nbi"]["port"] == 18080
    assert out["nbi_ok"] is True


# ------------------------------------------------- sentinel Rx -1

def test_sentinel_rx_minus_satu_ditolak():
    assert _decode_onu_rx_dbm(-1) is None
    assert _decode_onu_rx_dbm(-230) == pytest.approx(-30.46)


# ------------------------------------------------- disconnect sesi teracuni

async def test_disconnect_menunggu_sesi_teracuni():
    transport = SshTransport(host="10.0.0.1", username="a", password="x")
    done = threading.Event()

    class _Conn:
        def send_command_timing(self, *args, **kwargs):
            time.sleep(0.5)
            return ""

        def disconnect(self):
            time.sleep(0.2)
            done.set()

    transport._conn = _Conn()
    with pytest.raises(DriverError):
        await transport.send_command("show version", timeout_s=0.05)
    assert not done.is_set()
    await transport.disconnect()
    # disconnect() baru kembali sesudah sesi teracuni benar tertutup.
    assert done.is_set()


# ------------------------------------------------- SSID byte

def test_ssid_batas_byte_bukan_karakter():
    with pytest.raises(CommandValidationError):
        validate_ssid("é" * 17)  # 17 karakter, 34 byte
    assert validate_ssid("é" * 16) == "é" * 16  # tepat 32 byte
    assert validate_ssid("Nexfiber Test") == "Nexfiber Test"
