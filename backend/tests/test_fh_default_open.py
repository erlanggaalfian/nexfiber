"""Akses WAN bawaan FiberHome saat pendaftaran TR-069 pertama.

Keputusan pemilik 2026-12-05: ONU FiberHome yang baru terdaftar
langsung bisa diakses remote, bawaan ACL aktif + aturan ALL/WAN.
"""
import pytest

from app.services import genieacs_service as acs
from app.services import tr069_service


def _fh_device(enable="0", rules=None, remote=None):
    acl = {"Enable": {"_value": enable}, "AclMode": {"_value": "0"}}
    if rules:
        acl["Rule"] = rules
    igd = {
        "DeviceInfo": {
            "Manufacturer": {"_value": "FiberHome"},
            "ModelName": {"_value": "HG6045F3"},
            "SerialNumber": {"_value": "FHTTC0000001"},
        },
        "X_FH_ACL": acl,
    }
    if remote is not None:
        igd["UserInterface"] = {
            "X_FH_WebUserInfo": {"RemoteAccess": {"_value": remote}}}
    return {"_id": "000AC2-HG6045F3-FHTTC0000001",
            "InternetGatewayDevice": igd}


RULE_OPEN = {"1": {
    "Enable": {"_value": 1}, "StartIp": {"_value": ""},
    "EndIp": {"_value": ""}, "Protocol": {"_value": "ALL"},
    "Interface": {"_value": "WAN"}}}


class FakeClient:
    def __init__(self, device):
        self.device = device
        self.refreshes = []

    async def refresh(self, device_id, object_name=""):
        self.refreshes.append(object_name)
        return False

    async def get_device(self, device_id):
        return self.device


@pytest.fixture
def edit_calls(monkeypatch):
    calls = []

    async def fake_edit(client, device_id, fields):
        calls.append(fields)
        return {"sent": ["x"], "queued": [], "failed": [],
                "failed_transient": []}

    monkeypatch.setattr(acs, "edit_fh_acl", fake_edit)
    return calls


@pytest.mark.asyncio
async def test_bawaan_membuka_saklar_dan_aturan(edit_calls):
    client = FakeClient(_fh_device(enable="0", rules=None, remote="0"))
    note = await tr069_service._open_fh_wan_default(client, "dev-1")
    assert note is not None and "opened by default" in note
    assert edit_calls[0] == {"action": "set_master", "acl_enable": True,
                             "remote_access": True}
    assert edit_calls[1]["action"] == "add"
    assert edit_calls[1]["protocol"] == "ALL"
    assert edit_calls[1]["interface"] == "WAN"


@pytest.mark.asyncio
async def test_bawaan_sudah_terbuka_tidak_mengubah(edit_calls):
    client = FakeClient(_fh_device(enable="1", rules=RULE_OPEN))
    note = await tr069_service._open_fh_wan_default(client, "dev-1")
    assert note is None
    assert edit_calls == []


@pytest.mark.asyncio
async def test_bukan_fiberhome_dilewati(edit_calls):
    device = {"_id": "x", "InternetGatewayDevice": {
        "DeviceInfo": {"Manufacturer": {"_value": "Huawei"},
                       "ModelName": {"_value": "HG8145V5"}}}}
    client = FakeClient(device)
    note = await tr069_service._open_fh_wan_default(client, "dev-1")
    assert note is None
    assert edit_calls == []


@pytest.mark.asyncio
async def test_saklar_aktif_tanpa_aturan_menambah_aturan(edit_calls):
    client = FakeClient(_fh_device(enable="1", rules=None))
    note = await tr069_service._open_fh_wan_default(client, "dev-1")
    assert note is not None
    assert [c["action"] for c in edit_calls] == ["add"]
