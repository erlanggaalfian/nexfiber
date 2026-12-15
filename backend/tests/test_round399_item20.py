"""Item 20 antrean test ONU (2026-12-12, kasus 26).

Reboot via ACS sukses dan ONU online lagi dengan inform boot
baru, tetapi WAN PPPoE hilang dari pohon ACS (PPP kosong, hanya
koneksi management) dan Detail tetap config_state success
dengan wan_ip_address sama IP management. Pemulihan manual
onu-mode mengembalikan PPP. Keluarga item 16/17 (rantai
pemasangan ulang WAN tersimpan sesudah push-profile), pemicu
kali ini reboot: job reboot lama selesai begitu perintah
terkirim, tanpa menunggu inform boot dan tanpa menilai niat
WAN tersimpan terhadap pohon ACS segar.

Fixture sintetis, DB palsu, tidak menyentuh perangkat.
"""
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.core.exceptions import DriverError
from app.core.security import encrypt_secret
from app.services import tr069_service

MGMT_IP = "192.0.2.148"


def _v(value):
    return {"_value": value}


def _tree(*, ppp=True, inform=None):
    wcd = {"1": {"WANIPConnection": {"1": {
        "Name": _v("1_TR069_R_VID_100"), "Enable": _v(True),
        "ConnectionStatus": _v("Connected"),
        "ConnectionType": _v("IP_Routed"),
        "AddressingType": _v("DHCP"),
        "ExternalIPAddress": _v(MGMT_IP),
        "VLANID": _v(100)}}}}
    if ppp:
        wcd["2"] = {"WANPPPConnection": {"1": {
            "Name": _v("2_INTERNET_R_VID_68"), "Enable": _v(True),
            "ConnectionStatus": _v("Connecting"),
            "ConnectionType": _v("IP_Routed"),
            "Username": _v("test"), "VLANID": _v(68)}}}
    tree = {"_id": "DEV20", "InternetGatewayDevice": {
        "ManagementServer": {"ConnectionRequestURL": _v(
            f"http://{MGMT_IP}:7547/")},
        "WANDevice": {"1": {"WANConnectionDevice": wcd}}}}
    if inform is not None:
        tree["_lastInform"] = inform.isoformat()
    return tree


class _Db:
    def __init__(self, onu):
        self._onu = onu
        self.added = []

    async def get(self, _model, _id):
        return self._onu

    def add(self, row):
        self.added.append(row)

    async def commit(self):
        pass

    async def rollback(self):
        pass

    async def execute(self, _stmt):
        # fenced_log_commit: klaim job masih dimiliki eksekusi ini.
        return SimpleNamespace(rowcount=1)


def _onu(**over):
    base = dict(
        id=7377, olt_id=31, deleted_at=None, config_method="tr069",
        config_state="success", serial_number="TEST00000020",
        genieacs_device_id="DEV20", status="online",
        rx_power_dbm=-26.02, tx_power_dbm=2.1,
        olt_rx_power_dbm=-30.0, temperature_c=41.0, voltage_v=3.3,
        bias_current_ma=12.0, last_down_at=None,
        last_down_reason=None, onu_mode="routing",
        wan_mode="pppoe", wan_vlan=68, pppoe_username="test",
        pppoe_password_enc=encrypt_secret("s3cret-test"),
        wan_ip_address=MGMT_IP, wan_subnet_mask=None,
        wan_gateway=None, wan_dns=None, wan_dns_secondary=None,
        ip_address=MGMT_IP, mgmt_ip_mode="dhcp",
        mgmt_subnet_mask=None, mgmt_gateway=None)
    base.update(over)
    return SimpleNamespace(**base)


def _job():
    return SimpleNamespace(
        id=236265, onu_id=7377, created_by=1,
        started_at=datetime.now(UTC), attempts=1, max_attempts=1,
        payload={}, job_type="tr069_reboot")


async def _run_reboot(monkeypatch, onu, client, *, wait_s=2.0):
    enqueued = []
    records = []

    async def fake_resolve(_db, _onu, **_kw):
        return client, "DEV20"

    async def fake_record(_db, _job, _onu, _action, ok, message):
        records.append((ok, message))

    async def fake_enqueue(_db, job_type, **kw):
        enqueued.append((job_type, kw))
        return SimpleNamespace(id=236400)

    async def fake_none(*_a, **_kw):
        return None

    monkeypatch.setattr(tr069_service, "_resolve_device", fake_resolve)
    monkeypatch.setattr(tr069_service, "_record_acs", fake_record)
    monkeypatch.setattr(tr069_service, "enqueue", fake_enqueue)
    monkeypatch.setattr(
        tr069_service, "_reject_duplicate_static_wan_ip", fake_none)
    # Penantian boot dipersingkat untuk tes; raising=False supaya
    # tes tetap jalan (dan gagal) di kode lama yang belum punya
    # konstanta penantian ini.
    monkeypatch.setattr(
        tr069_service, "REBOOT_BOOT_WAIT_S", wait_s, raising=False)
    monkeypatch.setattr(
        tr069_service, "REBOOT_BOOT_POLL_S", 0.01, raising=False)
    monkeypatch.setattr(
        tr069_service, "PUSH_WAN_FRESH_WAIT_S", 0.05, raising=False)
    monkeypatch.setattr(
        tr069_service, "PUSH_WAN_FRESH_POLL_S", 0.01, raising=False)
    result = await tr069_service.run_acs_action(_Db(onu), _job())
    return result, enqueued, records


class _BootClient:
    """Reboot terkirim, inform sesi lalu inform boot, pohon
    sesudah boot sesuai ppp_after_boot (refresh bisa mengubah)."""

    def __init__(self, *, ppp_after_boot, ppp_after_refresh=None,
                 queued=False):
        self.ppp_after_boot = ppp_after_boot
        self.ppp_after_refresh = ppp_after_refresh
        self.queued = queued
        self.session_inform = None
        self.polls = 0
        self.refreshed = False
        self.get_device_calls = 0
        self.pending_calls = 0

    async def reboot(self, _device_id):
        self.session_inform = datetime.now(UTC)
        # Inform boot dinilai dari urutan poll, bukan cap masa
        # depan: cap inform yang belum terjadi tidak terbaca
        # (putaran 533), jadi boot memakai waktu poll-nya.
        return self.queued

    async def pending_tasks(self, _device_id):
        self.pending_calls += 1
        if self.queued and self.pending_calls <= 1:
            return [{"_id": "t-reboot", "device": "DEV20",
                     "name": "reboot",
                     "timestamp": self.session_inform.isoformat()}]
        return []

    async def refresh(self, _device_id, _path, **_kw):
        self.refreshed = True
        return False

    async def get_device(self, _device_id, **_kw):
        self.get_device_calls += 1
        self.polls += 1
        if self.refreshed and self.ppp_after_refresh is not None:
            return _tree(ppp=self.ppp_after_refresh,
                         inform=datetime.now(UTC))
        if self.polls <= 2:
            # Inform sesi connection-request yang mengeksekusi
            # reboot, bukan inform boot.
            return _tree(ppp=True, inform=self.session_inform)
        return _tree(ppp=self.ppp_after_boot,
                     inform=datetime.now(UTC))


@pytest.mark.asyncio
async def test_item20_reboot_ppp_hilang_sesudah_boot_rantai(
        monkeypatch):
    # Kenyataan kasus 26: PPP kosong sesudah inform boot, hanya
    # management. Rantai wan_mode pemasangan ulang wajib terpicu
    # tanpa pemulihan manual, wan_ip interim kosong jujur.
    onu = _onu()
    client = _BootClient(ppp_after_boot=False)
    result, enqueued, _records = await _run_reboot(
        monkeypatch, onu, client)
    assert result["chained_job_id"] == 236400
    assert result["queued"] is False
    assert len(enqueued) == 1
    job_type, kw = enqueued[0]
    assert job_type == "tr069_set_params"
    assert kw["payload"]["section"] == "wan_mode"
    fields = kw["payload"]["fields"]
    assert fields["wan_mode"] == "pppoe"
    assert fields["wan_vlan"] == 68
    assert fields["pppoe_username"] == "test"
    # Password tidak ikut payload rantai maupun hasil job.
    assert fields.get("pppoe_password") is None
    assert "s3cret-test" not in result["message"]
    assert "boot" in result["message"].lower()
    # Keadaan antara jujur: wan_ip bukan lagi IP management.
    assert onu.wan_ip_address is None


@pytest.mark.asyncio
async def test_item20_reboot_ppp_terbukti_segar_tidak_rantai(
        monkeypatch):
    # PPP terbukti di pohon segar sesudah refresh WANDevice
    # pasca-boot: reboot tidak menulis ulang WAN operator.
    onu = _onu(wan_ip_address=None)
    client = _BootClient(ppp_after_boot=True)
    result, enqueued, _records = await _run_reboot(
        monkeypatch, onu, client)
    assert enqueued == []
    assert result.get("chained_job_id") is None
    assert client.refreshed is True


@pytest.mark.asyncio
async def test_item20_ppp_absen_pohon_boot_refresh_membuktikan(
        monkeypatch):
    # Pohon inform boot terpotong (PPP belum tampil) tetapi
    # refresh WANDevice membuktikan PPP ada: tidak dirantai.
    onu = _onu(wan_ip_address=None)
    client = _BootClient(ppp_after_boot=False,
                         ppp_after_refresh=True)
    result, enqueued, _records = await _run_reboot(
        monkeypatch, onu, client)
    assert enqueued == []
    assert result.get("chained_job_id") is None


@pytest.mark.asyncio
async def test_item20_reboot_tanpa_niat_wan_tidak_rantai(
        monkeypatch):
    # Tanpa niat WAN tersimpan reboot tetap sukses terkirim,
    # tanpa penantian boot dan tanpa rantai.
    onu = _onu(onu_mode=None, wan_mode=None, wan_vlan=None,
               pppoe_username=None, pppoe_password_enc=None,
               wan_ip_address=None)
    client = _BootClient(ppp_after_boot=False)
    result, enqueued, _records = await _run_reboot(
        monkeypatch, onu, client)
    assert enqueued == []
    assert result.get("chained_job_id") is None
    assert result["queued"] is False


@pytest.mark.asyncio
async def test_item20_reboot_bridging_tanpa_wan_tidak_rantai(
        monkeypatch):
    onu = _onu(onu_mode="bridging", wan_mode="bridging",
               wan_vlan=None, pppoe_username=None,
               pppoe_password_enc=None, wan_ip_address=None)
    client = _BootClient(ppp_after_boot=False)
    result, enqueued, _records = await _run_reboot(
        monkeypatch, onu, client)
    assert enqueued == []
    assert result.get("chained_job_id") is None


@pytest.mark.asyncio
async def test_item20_reboot_terantre_boot_lalu_rantai(
        monkeypatch):
    # Task reboot hanya terantre: inform berikutnya
    # mengeksekusinya, inform boot sesudahnya membuktikan
    # reboot, lalu PPP hilang dirantai seperti jalur terkirim.
    onu = _onu()
    client = _BootClient(ppp_after_boot=False, queued=True)
    result, enqueued, _records = await _run_reboot(
        monkeypatch, onu, client)
    assert result["chained_job_id"] == 236400
    assert result["queued"] is False
    assert len(enqueued) == 1


@pytest.mark.asyncio
async def test_item20_inform_boot_tidak_bergerak_job_gagal_jujur(
        monkeypatch):
    # Inform boot tidak pernah datang dalam batas tunggu: job
    # reboot sekali-percobaan gagal jujur menyebut belum
    # terbukti, bukan success yang mengklaim WAN utuh, dan
    # config_state ditandai failed sebagai jalan pemulihan.
    onu = _onu()

    class _SilentClient(_BootClient):
        async def get_device(self, _device_id, **_kw):
            self.get_device_calls += 1
            return _tree(ppp=True, inform=self.session_inform)

    client = _SilentClient(ppp_after_boot=False)
    with pytest.raises(DriverError) as excinfo:
        await _run_reboot(monkeypatch, onu, client, wait_s=0.05)
    message = str(excinfo.value).lower()
    assert "boot" in message
    assert "not" in message
    assert onu.config_state == "failed"


# ------------------------------------------------------- kejujuran Detail

def test_item20_wan_ip_sama_management_ppp_kosong_dikosongkan():
    # Derive pohon hanya-management (PPP terbukti kosong) pada
    # baris wan_mode pppoe: wan_ip sama IP management adalah
    # sisa basi, dikosongkan; niat PPPoE (mode + username)
    # tidak ikut terhapus.
    onu = _onu()
    derived = tr069_service._derive_from_device(_tree(ppp=False))
    tr069_service.apply_derived_wan(onu, derived)
    assert onu.wan_ip_address is None
    assert onu.wan_mode == "pppoe"
    assert onu.pppoe_username == "test"


def test_item20_wan_ip_statis_tidak_dikosongkan_pohon_management():
    # Kontrol: IP statis adalah niat operator (trio), pohon
    # hanya-management tidak boleh menghapusnya; rantai
    # pemasangan ulang membutuhkannya.
    onu = _onu(wan_mode="static", pppoe_username=None,
               pppoe_password_enc=None,
               wan_subnet_mask="255.255.255.0",
               wan_gateway="192.0.2.1")
    derived = tr069_service._derive_from_device(_tree(ppp=False))
    tr069_service.apply_derived_wan(onu, derived)
    assert onu.wan_ip_address == MGMT_IP


def test_item20_lease_dhcp_terbukti_tidak_dikosongkan():
    # Kontrol item 13: lease DHCP terbukti (mask/gateway ikut
    # dilaporkan) yang IP-nya kebetulan sama IP management
    # tetap dipercaya.
    tree = _tree(ppp=False)
    wcd = tree["InternetGatewayDevice"]["WANDevice"]["1"][
        "WANConnectionDevice"]
    wcd["2"] = {"WANIPConnection": {"1": {
        "Name": _v("2_INTERNET_R_VID_68"), "Enable": _v(True),
        "ConnectionStatus": _v("Connected"),
        "ConnectionType": _v("IP_Routed"),
        "AddressingType": _v("DHCP"),
        "ExternalIPAddress": _v(MGMT_IP),
        "SubnetMask": _v("255.255.255.0"),
        "DefaultGateway": _v("192.0.2.1"),
        "VLANID": _v(68)}}}
    onu = _onu(wan_mode="dhcp", pppoe_username=None,
               pppoe_password_enc=None)
    derived = tr069_service._derive_from_device(tree)
    tr069_service.apply_derived_wan(onu, derived)
    assert onu.wan_ip_address == MGMT_IP
