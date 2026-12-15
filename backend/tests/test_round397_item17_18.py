"""Item 17 dan 18 antrean test ONU (2026-12-12, kasus 21 dan 23).

Item 17: push-profile ulang sukses tetapi PPP ACS hilang sesudah
inform bergerak; perbaikan item 16 menilai pohon ACS apa adanya,
jadi pohon basi pra-push yang masih menampilkan PPP dinilai
terbukti dan rantai pemasangan ulang tidak terpicu. Bukti
terpasang wajib segar: refresh WANDevice sesudah push dan baca
ulang, atau rantai bila kesegaran tidak terbukti.

Item 18: set WLAN auto_channel false dan tx_power job sukses
tetapi terbaca balik tetap auto_channel true tx_power 100
(channel 6 terpasang). Fault per parameter tidak ditelan kode;
perangkat menerima setParameterValues tetapi tidak menerapkan
field radio itu, dan job tidak memverifikasi baca-balik.

Fixture sintetis, DB palsu, tidak menyentuh perangkat.
"""
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.core.exceptions import CommandRejectedError
from app.core.security import encrypt_secret
from app.drivers.types import DriverResult
from app.services import genieacs_service as acs
from app.services import onu_service, tr069_service


def _v(value):
    return {"_value": value}


# ---------------------------------------------------------------- item 17

def _tree(*, ppp=True, inform=None):
    wcd = {"1": {"WANIPConnection": {"1": {
        "Name": _v("1_TR069_R_VID_100"), "Enable": _v(True),
        "ConnectionStatus": _v("Connected"),
        "ConnectionType": _v("IP_Routed"),
        "AddressingType": _v("DHCP"),
        "ExternalIPAddress": _v("10.111.192.148"),
        "VLANID": _v(100)}}}}
    if ppp:
        wcd["2"] = {"WANPPPConnection": {"1": {
            "Name": _v("2_INTERNET_R_VID_68"), "Enable": _v(True),
            "ConnectionStatus": _v("Connecting"),
            "ConnectionType": _v("IP_Routed"),
            "Username": _v("test"), "VLANID": _v(68)}}}
    tree = {"_id": "DEV17", "InternetGatewayDevice": {
        "ManagementServer": {"ConnectionRequestURL": _v(
            "http://10.111.192.148:7547/")},
        "WANDevice": {"1": {"WANConnectionDevice": wcd}}}}
    if inform is not None:
        tree["_lastInform"] = inform.isoformat()
    return tree


class _PushDb:
    def __init__(self, onu, profile):
        self.onu, self.profile = onu, profile

    async def scalar(self, _stmt):
        return self.profile

    async def get(self, _model, _pk):
        return self.onu

    async def execute(self, _stmt):
        return SimpleNamespace(rowcount=1)

    async def commit(self):
        pass

    async def rollback(self):
        pass


def _push_onu():
    return SimpleNamespace(
        id=7377, olt_id=31, onu_index=106,
        serial_number="TEST00000017", config_state="success",
        config_method="tr069", tr069_profile_id=1,
        genieacs_device_id="DEV17", vlan_id=70,
        onu_mode="routing", wan_mode="pppoe", wan_vlan=68,
        pppoe_username="test",
        pppoe_password_enc=encrypt_secret("test"),
        wan_ip_address=None, wan_subnet_mask=None,
        wan_gateway=None, wan_dns=None, wan_dns_secondary=None,
        wan_remote_access=False, ip_address="10.111.192.148")


async def _run_push(monkeypatch, onu, client):
    enqueued = []

    async def fake_enqueue(_db, job_type, **kw):
        enqueued.append((job_type, kw))
        return SimpleNamespace(id=236100)

    async def fake_none(*_a, **_kw):
        return None

    async def fake_true(*_a, **_kw):
        return True

    async def fake_load(_db, _job):
        return onu, SimpleNamespace(slot=2, port=6)

    async def fake_mgmt_vlan(_db, _onu, _profile):
        return 100

    async def fake_client(_db):
        return client

    async def fake_registered(*_a, **_kw):
        return "DEV17"

    monkeypatch.setattr(tr069_service, "_load_onu_pon", fake_load)
    monkeypatch.setattr(
        tr069_service, "_validate_tr069_push_path", fake_none)
    monkeypatch.setattr(
        tr069_service, "_resolve_mgmt_vlan", fake_mgmt_vlan)
    monkeypatch.setattr(
        onu_service, "_require_position_serial", fake_none)
    monkeypatch.setattr(tr069_service, "_client", fake_client)
    monkeypatch.setattr(tr069_service, "_onu_mgmt_ip", fake_none)
    monkeypatch.setattr(
        tr069_service, "_await_registration", fake_registered)
    monkeypatch.setattr(tr069_service, "log_activity", fake_none)
    monkeypatch.setattr(tr069_service, "lock_acs_device", fake_true)
    monkeypatch.setattr(
        tr069_service, "_active_genieacs_holder", fake_none)
    monkeypatch.setattr(
        tr069_service, "_enqueue_displaced_cleanup", fake_none)
    monkeypatch.setattr(
        tr069_service, "_open_fh_wan_default", fake_none)
    monkeypatch.setattr(
        tr069_service, "_reject_duplicate_static_wan_ip", fake_none)
    monkeypatch.setattr(tr069_service, "enqueue", fake_enqueue)
    monkeypatch.setattr(
        tr069_service, "PUSH_WAN_FRESH_WAIT_S", 0.05, raising=False)
    monkeypatch.setattr(
        tr069_service, "PUSH_WAN_FRESH_POLL_S", 0.01, raising=False)

    class _Driver:
        async def set_tr069_profile(self, *_a, **_kw):
            return DriverResult(success=True, raw_command="acs ...",
                                raw_output="ok")

    profile = SimpleNamespace(
        id=1, name="ACS-Smartolt", is_active=True,
        acs_url="http://acs.example:7547/", username=None,
        password_enc=None, vlan_mode="management", mgmt_vlan=100,
        mgmt_priority=2)
    job = SimpleNamespace(
        id=235964, onu_id=onu.id, created_by=1,
        started_at=datetime.now(UTC), attempts=1, max_attempts=3,
        payload={"profile_id": 1, "vlan_mode": "management"})
    out = await tr069_service.run_tr069_push(
        _PushDb(onu, profile), job, _Driver())
    return out, enqueued


@pytest.mark.asyncio
async def test_item17_pohon_basi_ppp_hilang_sesudah_refresh_rantai(
        monkeypatch):
    # Pohon pra-push masih menampilkan PPP test VLAN 68; refresh
    # WANDevice sesudah push membuktikan PPP sudah hilang dari
    # perangkat (kenyataan kasus 21). Rantai wan_mode wajib
    # terpicu, bukan sukses diam dari bukti basi.
    stale = datetime.now(UTC) - timedelta(minutes=4)

    class _Client:
        def __init__(self):
            self.refreshed = False

        async def refresh(self, _device_id, _path, **_kw):
            self.refreshed = True
            return False

        async def get_device(self, _device_id, **_kw):
            if self.refreshed:
                return _tree(ppp=False,
                             inform=datetime.now(UTC))
            return _tree(ppp=True, inform=stale)

    onu = _push_onu()
    out, enqueued = await _run_push(monkeypatch, onu, _Client())
    assert out["chained_job_id"] == 236100
    assert len(enqueued) == 1
    fields = enqueued[0][1]["payload"]["fields"]
    assert fields["wan_mode"] == "pppoe"
    assert fields["pppoe_username"] == "test"


@pytest.mark.asyncio
async def test_item17_ppp_terbukti_segar_tidak_rantai(monkeypatch):
    # Refresh sesudah push tetap membuktikan PPP terpasang:
    # push ulang tidak menulis WAN operator lagi.
    class _Client:
        async def refresh(self, _device_id, _path, **_kw):
            return False

        async def get_device(self, _device_id, **_kw):
            return _tree(ppp=True, inform=datetime.now(UTC))

    onu = _push_onu()
    out, enqueued = await _run_push(monkeypatch, onu, _Client())
    assert enqueued == []
    assert out.get("chained_job_id") is None


@pytest.mark.asyncio
async def test_item17_refresh_antre_inform_diam_rantai(monkeypatch):
    # Kesegaran tidak terbukti (refresh hanya terantre, inform
    # tidak bergerak): bukti basi tidak boleh menahan rantai.
    stale = datetime.now(UTC) - timedelta(minutes=4)

    class _Client:
        async def refresh(self, _device_id, _path, **_kw):
            return True

        async def get_device(self, _device_id, **_kw):
            return _tree(ppp=True, inform=stale)

    onu = _push_onu()
    out, enqueued = await _run_push(monkeypatch, onu, _Client())
    assert out["chained_job_id"] == 236100
    assert len(enqueued) == 1


# ---------------------------------------------------------------- item 18

def _wlan_tree(*, auto=True, channel=6, tx=100, ssid="TEST-23"):
    return {"_id": "DEV18", "InternetGatewayDevice": {
        "LANDevice": {"1": {"WLANConfiguration": {"2": {
            "SSID": _v(ssid), "Enable": _v(True),
            "Status": _v("Up"), "Channel": _v(channel),
            "AutoChannelEnable": _v(auto),
            "TransmitPower": _v(tx),
            "TransmitPowerSupported": _v("20,40,60,80,100"),
        }}}}}}


class _WlanDb:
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


async def _run_wlan(monkeypatch, *, fields, sent, client):
    onu = SimpleNamespace(
        id=7377, deleted_at=None, config_method="tr069",
        config_state="success", serial_number="TEST00000018",
        genieacs_device_id="DEV18")
    records = []

    async def fake_resolve(_db, _onu, **_kw):
        return client, "DEV18"

    async def fake_edit_wlan(_client, _device_id, _fields, _index):
        return {"sent": list(sent), "failed": [],
                "failed_transient": [], "queued": []}

    async def fake_record(_db, _job, _onu, _action, ok, message):
        records.append((ok, message))

    monkeypatch.setattr(tr069_service, "_resolve_device", fake_resolve)
    monkeypatch.setattr(acs, "edit_wlan_params", fake_edit_wlan)
    monkeypatch.setattr(tr069_service, "_record_acs", fake_record)
    job = SimpleNamespace(
        id=236121, onu_id=7377, started_at=datetime.now(UTC),
        attempts=1, max_attempts=3,
        payload={"section": "wlan", "fields": fields,
                 "wlan_index": 2},
        job_type="tr069_set_params")
    result = await tr069_service.run_acs_action(_WlanDb(onu), job)
    return result, records


@pytest.mark.asyncio
async def test_item18_auto_tx_tidak_terpasang_job_gagal_jujur(
        monkeypatch):
    # Kenyataan kasus 23: channel 6 terpasang, auto_channel dan
    # tx_power diterima ACS tetapi tidak diterapkan perangkat.
    class _Client:
        async def refresh(self, _device_id, _path, **_kw):
            return False

        async def get_device(self, _device_id, **_kw):
            return _wlan_tree(auto=True, channel=6, tx=100)

    with pytest.raises(CommandRejectedError) as excinfo:
        await _run_wlan(
            monkeypatch,
            fields={"auto_channel": False, "channel": 6,
                    "tx_power": 60},
            sent=["auto_channel", "channel", "tx_power"],
            client=_Client())
    message = str(excinfo.value)
    assert "auto_channel" in message
    assert "tx_power" in message
    # Channel 6 terbaca cocok: tidak ikut daftar berbeda.
    assert "differs: auto_channel, tx_power;" in message


@pytest.mark.asyncio
async def test_item18_baca_balik_cocok_job_sukses(monkeypatch):
    class _Client:
        async def refresh(self, _device_id, _path, **_kw):
            return False

        async def get_device(self, _device_id, **_kw):
            return _wlan_tree(auto=False, channel=6, tx=60)

    result, _records = await _run_wlan(
        monkeypatch,
        fields={"auto_channel": False, "channel": 6,
                "tx_power": 60},
        sent=["auto_channel", "channel", "tx_power"],
        client=_Client())
    assert result["queued"] is False
    assert result["refresh_pending"] is False


@pytest.mark.asyncio
async def test_item18_refresh_antre_belum_terverifikasi_dicatat(
        monkeypatch):
    # Refresh baca-balik hanya terantre: job tidak mengklaim
    # terverifikasi, pesan menyebut field yang belum terbukti.
    class _Client:
        async def refresh(self, _device_id, _path, **_kw):
            return True

        async def get_device(self, _device_id, **_kw):
            return _wlan_tree(auto=True, channel=6, tx=100)

    result, _records = await _run_wlan(
        monkeypatch,
        fields={"auto_channel": False, "tx_power": 60},
        sent=["auto_channel", "tx_power"],
        client=_Client())
    assert "not verified" in result["message"]
    assert "auto_channel" in result["message"]
    assert result["refresh_pending"] is True


@pytest.mark.asyncio
async def test_item18_channel_auto_tidak_dinilai(monkeypatch):
    # Auto channel aktif: perangkat memilih channel sendiri,
    # channel terbaca berbeda bukan kegagalan kiriman.
    class _Client:
        async def refresh(self, _device_id, _path, **_kw):
            return False

        async def get_device(self, _device_id, **_kw):
            return _wlan_tree(auto=True, channel=11, tx=100)

    result, _records = await _run_wlan(
        monkeypatch,
        fields={"auto_channel": True, "channel": 6},
        sent=["auto_channel", "channel"],
        client=_Client())
    assert result["queued"] is False
