"""Item 21 antrean test ONU (2026-12-12, kasus 27).

Hapus device ACS sukses dan inform berikutnya mendaftarkan
ulang device yang sama, tetapi pohon ACS baru terpotong: PPP
WAN kosong, hanya koneksi IP tanpa nama ber-external_ip IP
management, Detail tetap config_state success dan wan_ip sama
IP management sampai refresh WANDevice manual memulihkan
bacaan PPP test VLAN 68 (konfigurasi perangkat utuh).
Keluarga item 17/20, pemicu kali ini delete-device: job lama
selesai begitu DELETE terkirim, tanpa menunggu inform
pendaftaran ulang dan tanpa menilai niat WAN tersimpan.

Fixture sintetis, DB palsu, tidak menyentuh perangkat.
"""
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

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
    tree = {"_id": "DEV21", "InternetGatewayDevice": {
        "ManagementServer": {"ConnectionRequestURL": _v(
            f"http://{MGMT_IP}:7547/")},
        "WANDevice": {"1": {"WANConnectionDevice": wcd}}}}
    if inform is not None:
        tree["_lastInform"] = inform.isoformat()
    return tree


class _Db:
    def __init__(self, onu):
        self._onu = onu

    async def get(self, _model, _id):
        return self._onu

    async def commit(self):
        pass

    async def rollback(self):
        pass

    async def execute(self, _stmt):
        return SimpleNamespace(rowcount=1)


def _onu(**over):
    base = dict(
        id=7377, olt_id=31, deleted_at=None, config_method="tr069",
        config_state="success", serial_number="TEST00000021",
        genieacs_device_id="DEV21", status="online",
        onu_mode="routing", wan_mode="pppoe", wan_vlan=68,
        pppoe_username="test",
        pppoe_password_enc=encrypt_secret("s3cret-test"),
        wan_ip_address=MGMT_IP, wan_subnet_mask=None,
        wan_gateway=None, wan_dns=None, wan_dns_secondary=None,
        ip_address=MGMT_IP, mgmt_ip_mode="dhcp",
        mgmt_subnet_mask=None, mgmt_gateway=None)
    base.update(over)
    return SimpleNamespace(**base)


def _job():
    return SimpleNamespace(
        id=236379, onu_id=7377, created_by=1,
        started_at=datetime.now(UTC), attempts=1, max_attempts=3,
        payload={}, job_type="tr069_delete_device")


class _Client:
    """DELETE berhasil, device hilang sesaat, lalu inform
    mendaftarkan ulang dengan pohon terpotong (PPP kosong);
    refresh WANDevice membuktikan PPP sesuai ppp_after_refresh
    (None = pohon pendaftaran ulang sudah memuat PPP)."""

    def __init__(self, *, ppp_after_refresh=True,
                 reregister=True, absent_polls=2):
        self.ppp_after_refresh = ppp_after_refresh
        self.reregister = reregister
        self.absent_polls = absent_polls
        self.deleted = []
        self.refreshed = False
        self.polls = 0
        self.reregister_inform = None

    async def delete_device(self, device_id):
        self.deleted.append(device_id)
        # Cap inform masa depan tidak terbaca (putaran 533);
        # pendaftaran ulang dinilai dari urutan poll sesudah
        # DELETE, capnya waktu DELETE itu sendiri.
        self.reregister_inform = datetime.now(UTC)
        return {}

    async def refresh(self, _device_id, _path, **_kw):
        self.refreshed = True
        return False

    async def get_device(self, _device_id, **_kw):
        self.polls += 1
        if not self.reregister or self.polls <= self.absent_polls:
            return None
        if self.refreshed:
            return _tree(ppp=self.ppp_after_refresh,
                         inform=self.reregister_inform)
        return _tree(ppp=self.ppp_after_refresh is None,
                     inform=self.reregister_inform)


async def _run_delete(monkeypatch, onu, client, *, wait_s=2.0):
    enqueued = []
    records = []

    async def fake_client(_db):
        return client

    async def fake_mgmt_ip(_db, _onu):
        return MGMT_IP

    async def fake_verified(_client, _onu, _mgmt_ip):
        return "DEV21", _tree(ppp=True)

    async def fake_foreign(*_a, **_kw):
        return None

    async def fake_record(_db, _job, _onu, _action, ok, message):
        records.append((ok, message))

    async def fake_enqueue(_db, job_type, **kw):
        enqueued.append((job_type, kw))
        return SimpleNamespace(id=236500)

    async def fake_none(*_a, **_kw):
        return None

    monkeypatch.setattr(tr069_service, "_client", fake_client)
    monkeypatch.setattr(tr069_service, "_onu_mgmt_ip", fake_mgmt_ip)
    monkeypatch.setattr(
        tr069_service, "_verified_device", fake_verified)
    monkeypatch.setattr(
        tr069_service, "_device_foreign", fake_foreign)
    monkeypatch.setattr(tr069_service, "_record_acs", fake_record)
    monkeypatch.setattr(tr069_service, "enqueue", fake_enqueue)
    monkeypatch.setattr(
        tr069_service, "_reject_duplicate_static_wan_ip", fake_none)
    # Penantian pendaftaran ulang dipersingkat untuk tes;
    # raising=False supaya tes tetap jalan (dan gagal) di kode
    # lama yang belum punya konstanta penantian ini.
    monkeypatch.setattr(
        tr069_service, "DELETE_DEVICE_REREGISTER_WAIT_S",
        wait_s, raising=False)
    monkeypatch.setattr(
        tr069_service, "DELETE_DEVICE_REREGISTER_POLL_S",
        0.01, raising=False)
    monkeypatch.setattr(
        tr069_service, "PUSH_WAN_FRESH_WAIT_S", 0.05, raising=False)
    monkeypatch.setattr(
        tr069_service, "PUSH_WAN_FRESH_POLL_S", 0.01, raising=False)
    result = await tr069_service.run_acs_action(_Db(onu), _job())
    return result, enqueued, records


@pytest.mark.asyncio
async def test_item21_pohon_terpotong_refresh_membuktikan_ppp(
        monkeypatch):
    # Kenyataan kasus 27: pohon pendaftaran ulang PPP kosong,
    # refresh WANDevice membuktikan PPP utuh. Aplikasi wajib
    # me-refresh sendiri tanpa aksi manual, tanpa rantai
    # pemasangan ulang, dan wan_ip bukan lagi IP management.
    onu = _onu()
    client = _Client(ppp_after_refresh=True)
    result, enqueued, _records = await _run_delete(
        monkeypatch, onu, client)
    assert client.deleted == ["DEV21"]
    assert client.refreshed is True
    assert enqueued == []
    assert result.get("chained_job_id") is None
    assert "re-registered" in result["message"]
    assert onu.config_state == "success"
    assert onu.wan_ip_address is None


@pytest.mark.asyncio
async def test_item21_ppp_tetap_kosong_sesudah_refresh_rantai(
        monkeypatch):
    # Refresh membuktikan PPP memang hilang dari perangkat:
    # niat WAN tersimpan dirantai pasang ulang seperti
    # item 16/20, password tidak ikut payload, wan_ip interim
    # kosong jujur.
    onu = _onu()
    client = _Client(ppp_after_refresh=False)
    result, enqueued, _records = await _run_delete(
        monkeypatch, onu, client)
    assert client.refreshed is True
    assert result["chained_job_id"] == 236500
    assert len(enqueued) == 1
    job_type, kw = enqueued[0]
    assert job_type == "tr069_set_params"
    assert kw["payload"]["section"] == "wan_mode"
    fields = kw["payload"]["fields"]
    assert fields["wan_mode"] == "pppoe"
    assert fields["wan_vlan"] == 68
    assert fields["pppoe_username"] == "test"
    assert fields.get("pppoe_password") is None
    assert "s3cret-test" not in result["message"]
    assert onu.wan_ip_address is None


@pytest.mark.asyncio
async def test_item21_inform_pendaftaran_ulang_tidak_terlihat(
        monkeypatch):
    # Device tidak mendaftar ulang dalam batas tunggu: DELETE
    # memang tercapai, tetapi WAN tersimpan belum terverifikasi
    # tidak boleh disajikan success tanpa tanda; config_state
    # failed, wan_ip terakhir tetap tampil (2026-12-14).
    onu = _onu()
    client = _Client(reregister=False)
    result, enqueued, _records = await _run_delete(
        monkeypatch, onu, client, wait_s=0.05)
    assert client.deleted == ["DEV21"]
    assert enqueued == []
    assert "not seen" in result["message"]
    assert onu.config_state == "failed"
    assert onu.wan_ip_address == "192.0.2.148"


@pytest.mark.asyncio
async def test_item21_tanpa_niat_wan_tidak_menunggu(monkeypatch):
    # Tanpa niat WAN tersimpan delete-device perilaku lama:
    # selesai begitu DELETE terkirim, tanpa penantian inform.
    onu = _onu(onu_mode=None, wan_mode=None, wan_vlan=None,
               pppoe_username=None, pppoe_password_enc=None,
               wan_ip_address=None)
    client = _Client()
    result, enqueued, _records = await _run_delete(
        monkeypatch, onu, client)
    assert client.deleted == ["DEV21"]
    assert client.polls == 0
    assert enqueued == []
    assert onu.config_state == "success"


@pytest.mark.asyncio
async def test_item21_bridging_tanpa_vlan_tidak_menunggu(
        monkeypatch):
    onu = _onu(onu_mode="bridging", wan_mode="bridging",
               wan_vlan=None, pppoe_username=None,
               pppoe_password_enc=None, wan_ip_address=None)
    client = _Client()
    result, enqueued, _records = await _run_delete(
        monkeypatch, onu, client)
    assert client.polls == 0
    assert enqueued == []
    assert onu.config_state == "success"


@pytest.mark.asyncio
async def test_item21_profil_dilepas_tidak_menunggu(monkeypatch):
    # Profil TR-069 sudah dilepas sesudah job terantre: device
    # tidak diharapkan inform lagi ke ACS aplikasi, delete
    # adalah pembersihan dan tidak ditandai failed.
    onu = _onu(config_method="omci")
    client = _Client()
    result, enqueued, _records = await _run_delete(
        monkeypatch, onu, client)
    assert client.deleted == ["DEV21"]
    assert client.polls == 0
    assert enqueued == []
    assert onu.config_state == "success"
