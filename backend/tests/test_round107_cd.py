"""Putaran 107 (C job & worker + D integrasi device).

D107-1 Job tulis berbasis posisi is not memverifikasi serial fisik
   penghuni posisi: ONU pengganti di posisi yang sama menerima
   delete/reboot/modify/VLAN/TR-069 baris lama. Driver kini
   menyediakan verify_onu_serial (baseinfo PON) dan layanan
   menegakkannya sebelum perintah tulis pertama; posisi terbukti
   kosong only sah for hapus idempoten.
D107-2 refresh-ip menulis IP posisi ke baris DB tanpa serial
   device, dan diagnostik running menganggap detail-info
   %Error sebagai legacy lalu menyinkronkan WAN dari blok config
   tanpa verifikasi posisi stanza. fetch_onu_ip_host kini
   mengembalikan serial posisi, detail-info %Error gagal jujur,
   header stanza wajib berposisi sama, dan sinkron WAN only pada
   verdict ok.
D107-3 Task GenieACS menganggap semua 2xx selain 202 terkirim
   tanpa memvalidasi payload: 204/HTML/JSON not task menjadi
   sukses palsu dan DB WAN tertulis. _task kini only menerima
   200/202 berobjek task ber-_id (name/device cocok bila ada).
D107-4 Pemilihan instance WAN tulis (entri pertama) is not konsisten
   dengan derive (enabled+Connected): tulis mengenai koneksi basi
   lalu derive membatalkan perubahan. Satu pemilih bersama dan
   penonaktifan menutup koneksi sejenis lain serta Enable belum
   terbaca.
D107-5 Derive PPP PPPoE_Bridged mengembalikan wan_mode pppoe +
   kredensial lama: ONU bridging hidup lagi sebagai PPPoE pada
   pembukaan Detail ONU berikutnya. Cabang PPP kini bridging
   tanpa adopsi kredensial, semantik cabang IP.
D107-6 Baris provisioning SNMP rusak (suffix is not persis,
   Value VLAN gagal decode) dilewati diam-diam: cermin melepas
   profil dan mengosongkan VLAN. Baris rusak kini menandai
   posisi unreadable (unresolved/vlan_unresolved) or walk
   is not lengkap.
D107-7 Indeks service-port parsial mengaku lengkap: baris
   terpotong/wrap is not cocok regex dan indeks di luar domain
   builder disaring diam-diam konsumen, sehingga pengurangan
   VLAN meninggalkan service-port lama. Parser kini menolak
   stanza wrap/baris rusak/indeks luar domain dan konsumen
   memperlakukan daftar luar domain sebagai unreadable.
D107-8 PortMapping memakai ulang instance only berdasarkan
   ExternalPort: mapping aktif lain tertimpa InternalClient-nya.
   Pakai ulang kini only instance parsial sisa addObject atau
   identitas sama persis; ExternalPort terpakai mapping lengkap
   lain adalah konflik jujur.
C107-1 Probe community SNMP membuka sesi CLI tulis tanpa kunci
   advisory OLT: probe bisa bertabrakan dengan job tulis yang
   sedang berjalan. Probe kini memegang kunci yang sama dan
   menolak jujur bila OLT sedang dipakai.
C107-2 Tier aged klaim job masih mengurutkan prioritas sebelum
   FIFO: job tua berprioritas rendah bisa terus dilompati job
   yang baru menua. Urutan klaim kini FIFO di dalam tier aged,
   prioritas only menentukan di tier muda.
C107-3 Recheck worker is not memeriksa ulang peran pembuat:
   Admin yang diturunkan menjadi User tetap mengeksekusi job
   khusus manager yang sudah antre. Job khusus manager kini
   dibatalkan bila peran pembuat is not lagi MANAGERS.
C107-4 Baris job ber-payload/result non-objek mematahkan
   JobOut on daftar dan stream. Jalur baca kini menormalkan
   bentuk racun dan scrub housekeeping menormalkan baris
   terminal non-objek semua tipe.
C107-5 Pembatalan shutdown meninggalkan job running sampai
   stale-release dan membuang satu attempt. Worker kini
   mengembalikan klaim in-flight ke queue tanpa penalti
   lewat sesi segar ter-shield; stale-release tetap cadangan.
C107-6 Seed SSE menandai kunci fase 2 sehingga transisi
   non-terminal di antara fase 1 dan 2 tertelan. Job yang
   berubah antar fase kini is not ditandai dan terkirim.
"""
from types import SimpleNamespace

import httpx
import pytest

from app.core.exceptions import DriverError
from app.drivers import zte_c320 as zc
from app.drivers.zte_c320 import ZteC320Driver
from app.services import genieacs_service as acs
from app.services import onu_service, tr069_service as tr069


def _zc_driver() -> ZteC320Driver:
    return ZteC320Driver(
        host="192.0.2.1", cli_username="u", cli_password="x",
        cli_protocol="telnet", cli_port=23, snmp_community="c",
        snmp_port=161)


class _Cli:
    def __init__(self, replies):
        self.replies = replies
        self.commands: list[str] = []
        self._broken = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False

    async def show(self, command, read_timeout=60):
        self.commands.append(command)
        for key, value in self.replies.items():
            if key in command:
                return value
        return ""

    send_command = show


def _install_cli(driver, replies):
    sessions: list[_Cli] = []

    def open_cli():
        cli = _Cli(replies)
        sessions.append(cli)
        return cli

    driver._open_cli = open_cli  # noqa: SLF001 - test seam
    return sessions


_BASEINFO = (
    "OnuIndex            Type        Mode    AuthInfo                State\n"
    "-------------------------------------------------------------------------------\n"
    "gpon-onu_1/6/1:1    ALL-ONT     sn      SN:ZTEGC1234567       ready\n"
    "gpon-onu_1/6/1:2    HG8145V5    sn      SN:HWTC12345678       ready\n"
)


# --- D107-1: verify_onu_serial + gerbang layanan -----------------------------

@pytest.mark.asyncio
async def test_verify_serial_cocok_beda_kosong():
    driver = _zc_driver()
    _install_cli(driver, {"baseinfo": _BASEINFO})
    assert await driver.verify_onu_serial(6, 1, 1, "ZTEGC1234567") == "ok"
    assert await driver.verify_onu_serial(6, 1, 1, "ztegc1234567") == "ok"
    assert await driver.verify_onu_serial(6, 1, 1, "HWTC12345678") == "mismatch"
    assert await driver.verify_onu_serial(6, 1, 9, "ZTEGC1234567") == "absent"


@pytest.mark.asyncio
async def test_verify_serial_bacaan_rusak_tidak_terverifikasi():
    driver = _zc_driver()
    _install_cli(driver, {"baseinfo": "%Error 20203: Incomplete command\n"})
    assert await driver.verify_onu_serial(6, 1, 1, "ZTEGC1234567") == "unverified"
    _install_cli(driver, {"baseinfo": "keluaran aneh tanpa header\n"})
    assert await driver.verify_onu_serial(6, 1, 1, "ZTEGC1234567") == "unverified"
    # Baris PON lain = keluaran bergeser, bukan bukti posisi kosong.
    _install_cli(driver, {"baseinfo": _BASEINFO.replace("1/6/1", "1/6/2")})
    assert await driver.verify_onu_serial(6, 1, 1, "ZTEGC1234567") == "unverified"


class _GateDriver:
    def __init__(self, verdict):
        self.verdict = verdict
        self.deleted = False

    async def verify_onu_serial(self, slot, port, onu_id, expected):
        return self.verdict

    async def delete(self, slot, port, onu_id):
        self.deleted = True
        raise AssertionError("delete is not boleh terpanggil")


@pytest.mark.asyncio
async def test_gerbang_serial_menahan_tulis():
    onu = SimpleNamespace(serial_number="ZTEGC1234567", onu_index=1)
    pon = SimpleNamespace(slot=6, port=1)
    for verdict in ("mismatch", "unverified", "absent"):
        with pytest.raises(DriverError):
            await onu_service._require_position_serial(
                _GateDriver(verdict), pon, onu)
    # absent sah khusus hapus idempoten; ok/legacy lolos.
    assert await onu_service._require_position_serial(
        _GateDriver("absent"), pon, onu, allow_absent=True) == "absent"
    assert await onu_service._require_position_serial(
        _GateDriver("ok"), pon, onu) == "ok"
    assert await onu_service._require_position_serial(
        _GateDriver("legacy"), pon, onu) == "legacy"


# --- D107-2: ip-host ber-serial + running config jujur -----------------------

_DETAIL = "Phase state: working\nSerial number: ZTEGC1234567\n"


@pytest.mark.asyncio
async def test_ip_host_mengembalikan_serial_posisi():
    driver = _zc_driver()
    _install_cli(driver, {
        "ip-host": "Host ID: 1\nCurrent IP address: 10.0.0.5\n",
        "running config": "pon-onu-mng gpon-onu_1/6/1:1\n ip-host 1 dhcp-enable enable\n",
        "detail-info": _DETAIL,
    })
    report, mng_cfg, serial = await driver.fetch_onu_ip_host(6, 1, 1)
    assert "10.0.0.5" in report
    assert serial == "ZTEGC1234567"


@pytest.mark.asyncio
async def test_ip_host_detail_ditolak_gagal_jujur():
    driver = _zc_driver()
    _install_cli(driver, {
        "ip-host": "Host ID: 1\n",
        "running config": "pon-onu-mng gpon-onu_1/6/1:1\n",
        "detail-info": "%Error 20200: Invalid parameter\n",
    })
    with pytest.raises(DriverError):
        await driver.fetch_onu_ip_host(6, 1, 1)


@pytest.mark.asyncio
async def test_ip_host_stanza_posisi_lain_ditolak():
    driver = _zc_driver()
    _install_cli(driver, {
        "ip-host": "Host ID: 1\n",
        "running config": "pon-onu-mng gpon-onu_1/6/1:2\n ip-host 1 dhcp-enable enable\n",
        "detail-info": _DETAIL,
    })
    with pytest.raises(DriverError):
        await driver.fetch_onu_ip_host(6, 1, 1)


@pytest.mark.asyncio
async def test_running_config_detail_error_gagal_jujur():
    driver = _zc_driver()
    _install_cli(driver, {
        "detail-info": "%Error 20200: Invalid parameter\n",
        "running-config interface": "interface gpon-onu_1/6/1:1\n name T\n",
        "running config": "pon-onu-mng gpon-onu_1/6/1:1\n",
    })
    with pytest.raises(DriverError):
        await driver.fetch_onu_running_config(6, 1, 1)


@pytest.mark.asyncio
async def test_running_config_stanza_bergeser_ditolak():
    driver = _zc_driver()
    _install_cli(driver, {
        "detail-info": _DETAIL,
        "running-config interface": "interface gpon-onu_1/6/1:2\n name Lain\n",
        "running config": "pon-onu-mng gpon-onu_1/6/1:1\n",
    })
    with pytest.raises(DriverError):
        await driver.fetch_onu_running_config(6, 1, 1)


def test_verify_config_position_tanpa_header_lolos():
    # Stanza memang tidak ada (blok kosong) bukan bukti pergeseran.
    zc._verify_config_position("", "interface", 6, 1, 1)
    zc._verify_config_position("interface gpon-onu_1/6/1:1\n", "interface", 6, 1, 1)
    with pytest.raises(DriverError):
        zc._verify_config_position(
            "pon-onu-mng gpon-onu_1/6/1:3\n", "pon-onu-mng", 6, 1, 1)


# --- D107-3: validasi payload task NBI ---------------------------------------

def _acs_client(handler) -> acs.GenieAcsClient:
    return acs.GenieAcsClient(
        "http://127.0.0.1:7559", transport=httpx.MockTransport(handler))


@pytest.mark.asyncio
@pytest.mark.parametrize("status,kwargs", [
    (204, {}),
    (200, {"text": "<html>proxy</html>"}),
    (201, {"json": {"ok": True}}),
    (200, {"json": {}}),
    (200, {"json": {"_id": "  "}}),
    (200, {"json": {"_id": "t1", "name": "factoryReset"}}),
    (200, {"json": {"_id": "t1", "name": "reboot", "device": "lain"}}),
])
async def test_task_payload_bukan_task_transient(status, kwargs):
    def handler(request):
        if request.method == "GET":
            return httpx.Response(200, json=[])
        return httpx.Response(status, **kwargs)

    with pytest.raises(acs.AcsError) as excinfo:
        await _acs_client(handler).reboot("dev1")
    assert excinfo.value.transient is True


@pytest.mark.asyncio
async def test_task_payload_sah_tetap_terkirim_dan_terantre():
    def handler(status):
        def _handler(request):
            if request.method == "GET":
                return httpx.Response(200, json=[])
            return httpx.Response(status, json={
                "_id": "t1", "name": "reboot", "device": "dev1"})
        return _handler

    assert await _acs_client(handler(200)).reboot("dev1") is False
    assert await _acs_client(handler(202)).reboot("dev1") is True


# --- D107-4/D107-5: pemilihan WAN + derive bridging --------------------------

def _wan_conn(name, enable, status="Connected", **extra):
    node = {"Name": {"_value": name}}
    if enable is not None:
        node["Enable"] = {"_value": enable}
    node["ConnectionStatus"] = {"_value": status}
    for key, value in extra.items():
        node[key] = {"_value": value}
    return node


def _device(ppp=(), ip=()):
    wcd = {}
    if ppp:
        wcd["WANPPPConnection"] = {str(i + 1): n for i, n in enumerate(ppp)}
    if ip:
        wcd["WANIPConnection"] = {str(i + 1): n for i, n in enumerate(ip)}
    return {"InternetGatewayDevice": {"WANDevice": {"1": {
        "WANConnectionDevice": {"1": wcd}}}}}


def test_pilih_wan_mengutamakan_connected():
    device = _device(ppp=[
        _wan_conn("INTERNET", True, status="Disconnected",
                  X_HW_SERVICELIST="INTERNET"),
        _wan_conn("INTERNET", True, status="Connected",
                  X_HW_SERVICELIST="INTERNET"),
    ])
    entries = acs.find_wan_instances(device)["ppp"]
    picked = tr069._pick_internet_wan_entry(entries)
    assert picked["path"].endswith("WANPPPConnection.2")


def test_pilih_wan_semua_nonaktif_jatuh_ke_pertama():
    device = _device(ppp=[
        _wan_conn("INTERNET", False, X_HW_SERVICELIST="INTERNET"),
        _wan_conn("INTERNET", False, X_HW_SERVICELIST="INTERNET"),
    ])
    entries = acs.find_wan_instances(device)["ppp"]
    picked = tr069._pick_internet_wan_entry(entries)
    assert picked["path"].endswith("WANPPPConnection.1")


class _WanClient:
    def __init__(self, device):
        self.device = device
        self.calls = []

    async def get_device(self, _id):
        return self.device

    async def set_params(self, _id, params):
        self.calls.append(params)
        return False

    async def refresh(self, _id, _path, timeout=15.0):
        # Verifikasi instance PortMapping putaran 110: refresh
        # terkirim; pohon fake sudah utuh.
        return False


@pytest.mark.asyncio
async def test_disable_other_wan_menutup_sejenis_dan_enable_belum_terbaca():
    device = _device(
        ppp=[
            _wan_conn("INTERNET", True, X_HW_SERVICELIST="INTERNET"),
            _wan_conn("INTERNET", True, X_HW_SERVICELIST="INTERNET"),
        ],
        ip=[
            # Enable belum terbaca (absen): derive menganggapnya
            # kandidat aktif, jadi wajib dinonaktifkan eksplisit.
            _wan_conn("INTERNET", None, X_HW_SERVICELIST="INTERNET"),
            _wan_conn("1_TR069_R_VID_100", True, X_HW_SERVICELIST="TR069"),
        ])
    client = _WanClient(device)
    keep = ("InternetGatewayDevice.WANDevice.1.WANConnectionDevice.1"
            ".WANPPPConnection.2")
    res = await tr069._disable_other_wan(client, "dev1", "ppp", keep_path=keep)
    assert not res["failed"]
    sent = [p for call in client.calls for p in call]
    assert any(p.endswith("WANPPPConnection.1.Enable") for p in sent)
    assert any(p.endswith("WANIPConnection.1.Enable") for p in sent)
    assert not any("WANPPPConnection.2." in p for p in sent)
    assert not any("WANIPConnection.2." in p for p in sent)


def test_derive_ppp_bridged_tidak_menghidupkan_pppoe():
    device = _device(ppp=[
        _wan_conn("INTERNET", True, ConnectionType="PPPoE_Bridged",
                  X_HW_SERVICELIST="INTERNET", Username="pelanggan1",
                  Password="rahasia", X_HW_VLAN=100),
    ])
    derived = tr069._derive_from_device(device)
    assert derived["onu_mode"] == "bridging"
    assert derived["wan_mode"] == "bridging"
    assert derived["pppoe_username"] is None
    assert not derived.get("pppoe_password")


def test_derive_ppp_routed_tetap_pppoe():
    device = _device(ppp=[
        _wan_conn("INTERNET", True, ConnectionType="IP_Routed",
                  X_HW_SERVICELIST="INTERNET", Username="pelanggan1",
                  Password="rahasia", X_HW_VLAN=100),
    ])
    derived = tr069._derive_from_device(device)
    assert derived["wan_mode"] == "pppoe"
    assert derived["pppoe_username"] == "pelanggan1"
    assert derived["pppoe_password"] == "rahasia"


# --- D107-6: baris provisioning SNMP rusak -----------------------------------

@pytest.mark.asyncio
async def test_provisioning_baris_rusak_menandai_tidak_terbaca(monkeypatch):
    driver = _zc_driver()
    pon_ifx = zc.encode_pon_ifindex(6, 1)
    pon2_ifx = zc.encode_pon_ifindex(6, 2)

    async def fake_bulkwalk(base_oid):
        if base_oid == zc.OID_ONU_TCONT_PROFILE_REF:
            return [
                # Suffix 4 komponen untuk ONU 1 PON 6/1: rusak tetapi
                # teratribusi ke posisi itu.
                (f"{base_oid}.{pon_ifx}.1.1.9", 1),
                # Baris sah di PON ekor: walk terbukti melewati 6/1.
                (f"{base_oid}.{pon2_ifx}.1.1", 1),
            ]
        if base_oid == zc.OID_ONU_SERVICE_PORT_VLAN:
            return [
                # Nilai VLAN gagal decode untuk ONU 2 PON 6/1.
                (f"{base_oid}.{pon_ifx}.2.1.1", -5),
                (f"{base_oid}.{pon2_ifx}.1.1.16484", 0x4064),
            ]
        if base_oid == zc.OID_ONU_DISTANCE:
            return [
                (f"{base_oid}.{pon_ifx}.1", 1000),
                (f"{base_oid}.{pon_ifx}.2", 1000),
                (f"{base_oid}.{pon2_ifx}.1", 1000),
            ]
        if base_oid == zc.OID_ONU_SERIAL:
            return [
                (f"{base_oid}.{pon_ifx}.1", "ZTEGC1234567"),
                (f"{base_oid}.{pon_ifx}.2", "ZTEGC1234568"),
                (f"{base_oid}.{pon2_ifx}.1", "ZTEGC1234569"),
            ]
        return []

    async def fake_catalog(name_oid, kbps_oid, direction):
        return {"1": "PROF-10M"}, [], 0

    monkeypatch.setattr(driver._snmp, "bulkwalk", fake_bulkwalk)
    monkeypatch.setattr(driver, "_snmp_profile_catalog", fake_catalog)
    prov = await driver.fetch_provisioning()
    by_pos = {(e.slot, e.port, e.onu_id): e for e in prov.onus}
    assert by_pos[(6, 1, 1)].upload_unresolved is True
    assert by_pos[(6, 1, 1)].upload_profile is None
    assert by_pos[(6, 1, 2)].vlan_unresolved is True
    assert by_pos[(6, 2, 1)].vlan_unresolved is False
    assert by_pos[(6, 2, 1)].vlan_ids == [100]


# --- D107-7: indeks service-port parsial -------------------------------------

_STANZA_OK = (
    "interface gpon-onu_1/6/1:1\n"
    " name Pelanggan\n"
    " service-port 1 vport 1 user-vlan 100 vlan 100\n"
    " service-port 3 vport 3 user-vlan 200 vlan 200\n"
    "!\n"
)


def test_service_port_indices_stanza_utuh():
    rows = zc._parse_onu_service_port_indices(_STANZA_OK)
    assert rows == {(6, 1, 1): [1, 3]}


def test_service_port_indices_exit_bukan_wrap():
    rows = zc._parse_onu_service_port_indices(
        _STANZA_OK.replace("!\n", " exit\nOLT#\n"))
    assert rows == {(6, 1, 1): [1, 3]}


def test_service_port_indices_baris_terpotong_tidak_terbaca():
    rusak = _STANZA_OK.replace(
        "service-port 3 vport 3 user-vlan 200 vlan 200",
        "service-port 3 vport 3 user-vlan 200")
    assert zc._parse_onu_service_port_indices(rusak) == {}


def test_service_port_indices_wrap_tidak_terbaca():
    rusak = _STANZA_OK.replace(
        " service-port 3 vport 3 user-vlan 200 vlan 200\n",
        " service-port 3 vport 3 user-vlan 200 vlan\n 200\n")
    assert zc._parse_onu_service_port_indices(rusak) == {}


def test_service_port_indices_luar_domain_tidak_terbaca():
    rusak = _STANZA_OK.replace("service-port 3", "service-port 600")
    assert zc._parse_onu_service_port_indices(rusak) == {}


def test_service_port_indices_tanpa_service_port_kosong_jujur():
    kosong = "interface gpon-onu_1/6/1:1\n name Pelanggan\n!\n"
    assert zc._parse_onu_service_port_indices(kosong) == {(6, 1, 1): []}


# --- D107-8: PortMapping tidak menimpa mapping aktif lain --------------------

def _pm_device(mappings):
    node = _wan_conn("INTERNET", True, X_HW_SERVICELIST="INTERNET")
    node["PortMapping"] = {str(i + 1): m for i, m in enumerate(mappings)}
    return _device(ppp=[node])


def _pm(ext, client_ip, internal_port, protocol="TCP"):
    return {
        "ExternalPort": {"_value": ext},
        "InternalClient": {"_value": client_ip},
        "InternalPort": {"_value": internal_port},
        "PortMappingProtocol": {"_value": protocol},
    }


_WAN_BASE = ("InternetGatewayDevice.WANDevice.1.WANConnectionDevice.1"
             ".WANPPPConnection.1")


@pytest.mark.asyncio
async def test_port_mapping_external_terpakai_konflik():
    client = _WanClient(_pm_device([_pm(8080, "192.168.1.10", 80)]))
    with pytest.raises(acs.AcsError):
        await acs.add_port_mapping(client, "dev1", _WAN_BASE, {
            "external_port": 8080, "internal_client": "192.168.1.20",
            "internal_port": 80, "protocol": "TCP", "enabled": True})
    assert client.calls == []


@pytest.mark.asyncio
async def test_port_mapping_retry_identitas_sama_idempoten():
    client = _WanClient(_pm_device([_pm(8080, "192.168.1.10", 80)]))
    result = await acs.add_port_mapping(client, "dev1", _WAN_BASE, {
        "external_port": 8080, "internal_client": "192.168.1.10",
        "internal_port": 80, "protocol": "TCP", "enabled": True})
    assert not result["failed"]
    sent = [p for call in client.calls for p in call]
    assert any("PortMapping.1." in p for p in sent)


@pytest.mark.asyncio
async def test_port_mapping_instance_parsial_dipakai_ulang():
    # Parsial = field identitas ADA tetapi kosong (sisa addObject
    # sesudah refresh); field absen kini memicu refresh dan
    # penolakan sesaat, bukan pakai ulang (putaran 110).
    parsial = _pm(0, "", 0)
    client = _WanClient(_pm_device([parsial]))
    result = await acs.add_port_mapping(client, "dev1", _WAN_BASE, {
        "external_port": 8080, "internal_client": "192.168.1.20",
        "internal_port": 80, "protocol": "TCP", "enabled": True})
    assert not result["failed"]
    sent = [p for call in client.calls for p in call]
    assert any("PortMapping.1.InternalClient" in p for p in sent)


# --- C107-1: probe community memegang kunci tulis advisory -------------------

@pytest.mark.asyncio
async def test_probe_community_kunci_sibuk_ditolak(monkeypatch):
    from contextlib import asynccontextmanager

    from app.core.exceptions import ConflictError
    from app.schemas.olt import SnmpCommunityProbeRequest
    from app.services import olt_service

    @asynccontextmanager
    async def busy_lock(_dkey):
        yield False

    monkeypatch.setattr(olt_service, "olt_cli_lock", busy_lock)
    called = []

    async def fake_locked(*_a, **_kw):
        called.append(True)

    monkeypatch.setattr(
        olt_service, "_probe_snmp_community_locked", fake_locked)
    body = SnmpCommunityProbeRequest(
        host="192.0.2.9", vendor="zte", model="ZXA10 C300",
        cli_protocol="ssh", cli_port=22,
        cli_username="admin", cli_password="x")
    with pytest.raises(ConflictError):
        await olt_service.probe_snmp_community(
            SimpleNamespace(), body, SimpleNamespace(id=1, role="admin"))
    assert called == []


@pytest.mark.asyncio
async def test_probe_community_kunci_bebas_jalan(monkeypatch):
    from contextlib import asynccontextmanager

    from app.schemas.olt import SnmpCommunityProbeRequest
    from app.services import olt_service

    seen_keys = []

    @asynccontextmanager
    async def free_lock(dkey):
        seen_keys.append(dkey)
        yield True

    monkeypatch.setattr(olt_service, "olt_cli_lock", free_lock)

    async def fake_locked(_db, _body, _user, host):
        return SimpleNamespace(host=host)

    monkeypatch.setattr(
        olt_service, "_probe_snmp_community_locked", fake_locked)
    body = SnmpCommunityProbeRequest(
        host="192.0.2.9", vendor="zte", model="ZXA10 C300",
        cli_protocol="ssh", cli_port=22,
        cli_username="admin", cli_password="x")
    async def _no_scalar(*_a, **_kw):
        # Probe jendela zombie (182 C3): tidak ada job timeout.
        return None

    result = await olt_service.probe_snmp_community(
        SimpleNamespace(scalar=_no_scalar), body,
        SimpleNamespace(id=1, role="admin"))
    assert result.host == "192.0.2.9"
    assert seen_keys == ["192.0.2.9:22/161"]


# --- C107-2: tier aged FIFO ---------------------------------------------------

def test_claim_order_aged_fifo_sebelum_prioritas():
    from datetime import UTC, datetime

    from sqlalchemy import select
    from sqlalchemy.dialects import postgresql

    from app.models.job import Job
    from app.repositories import job_repo

    now = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)
    # Putaran 279 E: dua statement tier menggantikan urutan
    # CASE; tier aged tetap FIFO created_at sebelum prioritas.
    aged_stmt, young_stmt = job_repo._claim_stmts(now)
    aged_sql = str(aged_stmt.compile(dialect=postgresql.dialect()))
    order = aged_sql.split("ORDER BY", 1)[1]
    # FIFO created_at sebelum prioritas: job 200 tua tidak
    # dilompati job 100 yang baru menua.
    assert order.index("jobs.created_at") < order.index("jobs.priority")
    assert order.index("jobs.priority") < order.index("jobs.id")
    young_sql = str(young_stmt.compile(dialect=postgresql.dialect()))
    young_order = young_sql.split("ORDER BY", 1)[1]
    assert young_order.index("jobs.priority") \
        < young_order.index("jobs.id")


# --- C107-3: recheck peran manager -------------------------------------------

def test_manager_job_types_mencerminkan_gerbang_router():
    from app.worker import main as worker

    for job_type in ("tr069_set_params", "tr069_factory_reset",
                     "create_vlan", "delete_vlan", "set_vlan_ports",
                     "set_port_config", "push_speed_profile",
                     "save_olt_config", "delete_onu", "restore_factory",
                     "move_onu"):
        assert job_type in worker.MANAGER_JOB_TYPES
    # Job yang sah untuk User tidak ikut tergerbang peran.
    for job_type in ("authorize_onu", "reboot_onu", "set_state",
                     "replace_onu", "resync_onu", "onu_mode",
                     "onu_mgmt_ip", "apply_speed_profile"):
        assert job_type not in worker.MANAGER_JOB_TYPES


# --- C107-4: baris job racun tidak mematahkan baca ---------------------------

def test_redact_job_payload_result_nonobjek_aman():
    from datetime import UTC, datetime

    from app.services import job_service

    now = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)
    job = SimpleNamespace(
        id=9, job_type="sync_olt_metrics", status="success", priority=200,
        payload=["x"], result="rusak", olt_id=1, onu_id=None,
        created_by=None, attempts=1, max_attempts=3, created_at=now,
        started_at=now, finished_at=now, duration_ms=5,
        error_message=None, error_code=None)
    out = job_service.redact_job(job, None)
    assert out.payload == {}
    assert out.result == {"sensitive_scrubbed": True}
    assert '"id":9' in out.model_dump_json().replace(" ", "")


def test_redact_job_bentuk_sah_tidak_berubah():
    from datetime import UTC, datetime

    from app.services import job_service

    now = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)
    job = SimpleNamespace(
        id=9, job_type="reboot_onu", status="success", priority=100,
        payload={"a": 1}, result={"message": "ok"}, olt_id=1, onu_id=2,
        created_by=3, attempts=1, max_attempts=3, created_at=now,
        started_at=now, finished_at=now, duration_ms=5,
        error_message=None, error_code=None)
    out = job_service.redact_job(job, None)
    assert out.payload == {"a": 1}
    assert out.result == {"message": "ok"}


# --- C107-5: shutdown mengembalikan job ke queue ---------------------------

@pytest.mark.asyncio
async def test_requeue_on_shutdown_hanya_klaim_ini(monkeypatch):
    from datetime import UTC, datetime

    from app.worker import main as worker

    token = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)
    job = SimpleNamespace(id=5, status="running", started_at=token,
                          attempts=2)
    requeued = []

    class _Db:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            return False

        async def get(self, _model, _id, **_kw):
            return job

    async def fake_requeue(_db, j, delay, reason, started_at=None,
                           reset_anchor=False,
                           device_may_be_touched=False,
                           error_code=None):
        # Requeue shutdown wajib mereset jangkar penundaan
        # (putaran 236 C6).
        assert reset_anchor is True
        # Job fake ini tidak punya penanda handler mulai dan
        # handler_started bawaan False: bukti sentuh perangkat
        # tidak boleh terpasang (putaran 299 C2).
        assert device_may_be_touched is False
        requeued.append((j.id, delay, started_at))
        j.status = "pending"
        j.attempts = max(0, j.attempts - 1)
        return True

    monkeypatch.setattr(worker, "SessionLocal", lambda: _Db())
    monkeypatch.setattr(
        worker.job_repo, "requeue_unpenalized", fake_requeue)
    await worker._requeue_on_shutdown(5, token)
    assert requeued and requeued[0][0] == 5
    assert job.status == "pending"
    assert job.attempts == 1
    # Klaim berpindah: tidak disentuh.
    job.status = "running"
    job.started_at = datetime(2026, 12, 6, 12, 5, tzinfo=UTC)
    await worker._requeue_on_shutdown(5, token)
    assert len(requeued) == 1
    # Sudah terminal: tidak disentuh.
    job.status = "success"
    job.started_at = token
    await worker._requeue_on_shutdown(5, token)
    assert len(requeued) == 1


# --- C107-6: seed SSE tidak menelan transisi antar fase ----------------------

@pytest.mark.asyncio
async def test_sse_seed_transisi_antar_fase_terkirim(monkeypatch):
    import asyncio
    import json
    from datetime import UTC, datetime, timedelta

    from app.services import job_service

    now = datetime.now(UTC)
    old_updated = now - timedelta(minutes=10)
    new_updated = now - timedelta(seconds=1)
    job = SimpleNamespace(
        id=7, status="running", updated_at=new_updated,
        finished_at=None)

    async def fake_keys(_cutoff, _scope):
        # Fase 1 melihat kunci lama (pending); fase 2 membaca
        # keadaan running terbaru.
        return [(7, old_updated)]

    async def fake_fetch(ids, _scope):
        return [job] if 7 in ids else []

    def fake_redact(j, _viewer):
        return SimpleNamespace(
            model_dump_json=lambda: json.dumps(
                {"id": j.id, "status": j.status}))

    monkeypatch.setattr(job_service, "_changed_keys", fake_keys)
    monkeypatch.setattr(job_service, "_fetch_jobs", fake_fetch)
    monkeypatch.setattr(job_service, "_fetch_seed_rows", fake_fetch)
    monkeypatch.setattr(job_service, "redact_job", fake_redact)
    monkeypatch.setattr(job_service, "STREAM_INTERVAL_S", 0.01)
    job_service._shutdown_requested.clear()
    agen = job_service.stream_job_events(None)
    try:
        frame = await asyncio.wait_for(agen.__anext__(), timeout=5)
    finally:
        await agen.aclose()
    assert frame.startswith("event: job")
    assert '"status": "running"' in frame


@pytest.mark.asyncio
async def test_sse_seed_tidak_berubah_tidak_diputar_ulang(monkeypatch):
    import asyncio
    from datetime import UTC, datetime, timedelta

    from app.services import job_service

    now = datetime.now(UTC)
    updated = now - timedelta(minutes=10)
    job = SimpleNamespace(
        id=7, status="running", updated_at=updated, finished_at=None)

    async def fake_keys(_cutoff, _scope):
        return [(7, updated)]

    async def fake_fetch(ids, _scope):
        return [job] if 7 in ids else []

    monkeypatch.setattr(job_service, "_changed_keys", fake_keys)
    monkeypatch.setattr(job_service, "_fetch_jobs", fake_fetch)
    monkeypatch.setattr(job_service, "_fetch_seed_rows", fake_fetch)
    monkeypatch.setattr(job_service, "STREAM_INTERVAL_S", 0.01)
    job_service._shutdown_requested.clear()
    agen = job_service.stream_job_events(None)
    try:
        frame = await asyncio.wait_for(agen.__anext__(), timeout=5)
    finally:
        await agen.aclose()
    assert frame == ": ping\n\n"
