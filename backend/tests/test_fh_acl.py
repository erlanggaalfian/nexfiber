"""ACL FiberHome (X_FH_ACL): ringkasan, validasi, dan CRUD aturan.

Terbukti live HG6045F3 2026-12-05: Enable=1 tanpa aturan menutup
akses WAN; Rule ALL/WAN IP kosong membuka web ONU dari IP WAN
(HTTP 200). Tes ini memaku bentuk ringkasan dan penolakan masukan
tidak sah di pintu enqueue.
"""

from unittest.mock import AsyncMock, MagicMock

import pytest

from app.core.exceptions import ValidationAppError
from app.services import genieacs_service as acs
from app.services import tr069_service


def _fh_device() -> dict:
    return {
        "_id": "000AC2-HG6045F3-FHTTC193ACD0",
        "InternetGatewayDevice": {
            "DeviceInfo": {
                "Manufacturer": {"_value": "FiberHome"},
                "ModelName": {"_value": "HG6045F3"},
            },
            "X_FH_ACL": {
                "Enable": {"_value": "1"},
                "AclMode": {"_value": "0"},
                "Rule": {
                    "1": {
                        "Enable": {"_value": 1},
                        "StartIp": {"_value": ""},
                        "EndIp": {"_value": ""},
                        "Protocol": {"_value": "ALL"},
                        "Interface": {"_value": "WAN"},
                        "Direction": {"_value": 1},
                        "WanPort": {"_value": 0},
                    },
                    "2": {
                        "Enable": {"_value": 0},
                        "StartIp": {"_value": "10.0.0.1"},
                        "EndIp": {"_value": "10.0.0.9"},
                        "Protocol": {"_value": "TCP"},
                        "Interface": {"_value": "LAN"},
                        "Direction": {"_value": 1},
                        "WanPort": {"_value": 0},
                    },
                },
            },
        },
    }


def test_fh_acl_summary_reads_rules() -> None:
    summary = acs.device_summary(_fh_device())
    fh = summary["fh_acl"]
    assert fh["enable"] is True
    assert [r["index"] for r in fh["rules"]] == [1, 2]
    assert fh["rules"][0]["enable"] is True
    assert fh["rules"][0]["protocol"] == "ALL"
    assert fh["rules"][1]["enable"] is False
    assert fh["rules"][1]["start_ip"] == "10.0.0.1"


def test_fh_acl_summary_none_for_huawei() -> None:
    device = {"InternetGatewayDevice": {"DeviceInfo": {
        "Manufacturer": {"_value": "Huawei"},
        "ModelName": {"_value": "HG8145V5"}}}}
    assert acs.device_summary(device)["fh_acl"] is None


def test_fh_acl_summary_placeholder_when_subtree_unread() -> None:
    device = {"InternetGatewayDevice": {"DeviceInfo": {
        "Manufacturer": {"_value": "FiberHome"},
        "ModelName": {"_value": "HG6045F3"}}}}
    fh = acs.device_summary(device)["fh_acl"]
    assert fh == {"enable": None, "mode": None, "remote_access": None,
                  "rules": []}


def _validate(fields: dict) -> None:
    tr069_service._validate_set_params(
        {"section": "security_fh", "fields": fields})


def test_security_fh_validation_accepts_add_rule() -> None:
    _validate({"action": "add", "enable": True, "start_ip": "",
               "end_ip": "", "protocol": "ALL", "interface": "WAN"})


def test_security_fh_validation_rejects_bad_ip() -> None:
    with pytest.raises(ValidationAppError):
        _validate({"action": "add", "enable": True,
                   "start_ip": "999.1.1.1", "protocol": "ALL",
                   "interface": "WAN"})


def test_security_fh_validation_rejects_reversed_range() -> None:
    with pytest.raises(ValidationAppError):
        _validate({"action": "add", "enable": True,
                   "start_ip": "10.0.0.9", "end_ip": "10.0.0.1",
                   "protocol": "ALL", "interface": "WAN"})


def test_security_fh_validation_rejects_bad_protocol_and_index() -> None:
    with pytest.raises(ValidationAppError):
        _validate({"action": "add", "enable": True,
                   "protocol": "HTTP", "interface": "WAN"})
    with pytest.raises(ValidationAppError):
        _validate({"action": "delete", "index": 0})


async def test_edit_fh_acl_set_master_sends_string_flag() -> None:
    client = MagicMock()
    client.set_params = AsyncMock(return_value=False)
    res = await acs.edit_fh_acl(client, "DEV", {"action": "set_master", "acl_enable": False})
    assert res["sent"] == ["acl_enable"]
    sent = client.set_params.await_args.args[1]
    assert sent == {"InternetGatewayDevice.X_FH_ACL.Enable": ("0", "xsd:string")}


async def test_edit_fh_acl_set_master_sends_remote_access_gate() -> None:
    client = MagicMock()
    client.set_params = AsyncMock(return_value=False)
    res = await acs.edit_fh_acl(client, "DEV", {
        "action": "set_master", "acl_enable": True, "remote_access": True})
    assert res["sent"] == ["acl_enable", "remote_access"]
    sent = client.set_params.await_args.args[1]
    assert sent["InternetGatewayDevice.UserInterface.X_FH_WebUserInfo.RemoteAccess"] == ("1", "xsd:string")


async def test_edit_fh_acl_add_repushes_snapshot_after_reset_bug() -> None:
    # addObject me-reset rule lama (bug firmware): snapshot rule 1
    # harus dipasang ulang sebelum rule baru diisi.
    client = MagicMock()
    rule1 = {"Enable": {"_value": 1}, "StartIp": {"_value": "10.0.0.1"},
             "EndIp": {"_value": "10.0.0.9"}, "Protocol": {"_value": "TCP"},
             "Interface": {"_value": "WAN"}, "Direction": {"_value": 1},
             "WanPort": {"_value": 0}}
    before = {"InternetGatewayDevice": {"X_FH_ACL": {"Rule": {"1": rule1}}}}
    after = {"InternetGatewayDevice": {"X_FH_ACL": {"Rule": {"1": {}, "2": {}}}}}
    client.get_device = AsyncMock(side_effect=[before, after])
    client.refresh = AsyncMock(return_value=False)
    client.add_object = AsyncMock(return_value=False)
    client.set_params = AsyncMock(return_value=False)
    res = await acs.edit_fh_acl(client, "DEV", {
        "action": "add", "enable": True, "start_ip": "", "end_ip": "",
        "protocol": "ALL", "interface": "WAN"})
    assert res["failed"] == []
    calls = [c.args[1] for c in client.set_params.await_args_list]
    assert len(calls) == 2
    assert calls[0]["InternetGatewayDevice.X_FH_ACL.Rule.1.StartIp"] == ("10.0.0.1", "xsd:string")
    assert "InternetGatewayDevice.X_FH_ACL.Rule.2.Enable" in calls[1]


async def test_edit_fh_acl_add_creates_and_fills_rule() -> None:
    client = MagicMock()
    before = {"InternetGatewayDevice": {"X_FH_ACL": {"Rule": {}}}}
    after = {"InternetGatewayDevice": {"X_FH_ACL": {"Rule": {"1": {}}}}}
    client.get_device = AsyncMock(side_effect=[before, after])
    client.refresh = AsyncMock(return_value=False)
    client.add_object = AsyncMock(return_value=False)
    client.set_params = AsyncMock(return_value=False)
    res = await acs.edit_fh_acl(client, "DEV", {
        "action": "add", "enable": True, "start_ip": "", "end_ip": "",
        "protocol": "all", "interface": "wan"})
    assert res["failed"] == []
    # Satu task atomik untuk semua field aturan.
    assert client.set_params.await_count == 1
    flat = client.set_params.await_args.args[1]
    assert flat["InternetGatewayDevice.X_FH_ACL.Rule.1.Enable"] == (1, "xsd:unsignedInt")
    assert flat["InternetGatewayDevice.X_FH_ACL.Rule.1.Protocol"] == ("ALL", "xsd:string")
    assert flat["InternetGatewayDevice.X_FH_ACL.Rule.1.StartIp"] == ("", "xsd:string")
    assert flat["InternetGatewayDevice.X_FH_ACL.Rule.1.Direction"] == (1, "xsd:unsignedInt")


async def test_edit_fh_acl_delete_targets_rule_index() -> None:
    client = MagicMock()
    client.delete_object = AsyncMock(return_value=False)
    res = await acs.edit_fh_acl(client, "DEV", {"action": "delete", "index": 2})
    assert res["sent"] == ["acl_rule"]
    client.delete_object.assert_awaited_once_with(
        "DEV", "InternetGatewayDevice.X_FH_ACL.Rule.2")


def test_action_schema_accepts_security_fh_section() -> None:
    # Skema API menolak section di luar Literal-nya dengan 422 sebelum
    # service sempat menilai: section baru wajib masuk Literal juga
    # (kasus live 2026-12-05, Simpan ACL FiberHome tidak mengantre job).
    from app.schemas.tr069 import Tr069ActionBody
    body = Tr069ActionBody(section="security_fh", fields={"action": "add"})
    assert body.section == "security_fh"
