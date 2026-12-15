"""Putaran 398, item 19 antrean test ONU FHTTC19C689D.

Tambah port forward lewat form web (payload tanpa field enabled)
menghasilkan aturan enabled false/Inactive tanpa cara
mengaktifkan: add_port_mapping hanya mengirim field yang
diberikan sehingga PortMappingEnabled tidak pernah true
(job tambah 236221 success, aturan terbaca lengkap tetapi
enabled false).

Perbaikan: add tanpa enabled eksplisit mengirim
PortMappingEnabled true (aturan yang ditambah operator harus
aktif), enabled eksplisit dihormati dan tipe tidak sah ditolak
jujur, dan action update baru mengubah field aturan existing
(termasuk enabled) supaya aturan Inactive lama bisa
diaktifkan dari web.
"""

import pytest

from app.core.exceptions import ValidationAppError
from app.services import genieacs_service as acs
from app.services import tr069_service as tr069

_WAN = ("InternetGatewayDevice.WANDevice.1.WANConnectionDevice.1"
        ".WANPPPConnection.1")
_PATH = _WAN + ".PortMapping.1"
_ADD_FIELDS = {"action": "add", "wan_path": _WAN,
               "description": "TEST-25", "external_port": 18025,
               "internal_client": "192.168.1.25",
               "internal_port": 18025, "protocol": "TCP"}


def _tree(port_mappings=None):
    def v(x):
        return {"_value": x}

    node = {"Name": v("Internet_PPPoE")}
    if port_mappings is not None:
        node["PortMapping"] = {
            idx: {k: v(val) for k, val in pm.items()}
            for idx, pm in port_mappings.items()}
    return {"InternetGatewayDevice": {"WANDevice": {"1": {
        "WANConnectionDevice": {"1": {"WANPPPConnection": {"1": node}}},
    }}}}


class _FakeClient:
    def __init__(self, tree):
        self._tree = tree
        self.set_calls: list = []
        self.add_calls = 0

    async def get_device(self, _device_id, **_kw):
        return self._tree

    async def set_params(self, _device_id, params, timeout=10.0):
        self.set_calls.append(params)
        return False

    async def refresh(self, _device_id, _path, timeout=15.0):
        return False

    async def add_object(self, _device_id, _path):
        self.add_calls += 1
        node = self._tree["InternetGatewayDevice"]["WANDevice"]["1"][
            "WANConnectionDevice"]["1"]["WANPPPConnection"]["1"]
        node.setdefault("PortMapping", {})["1"] = {}
        return False

    def sent_params(self):
        merged = {}
        for call in self.set_calls:
            merged.update(call)
        return merged


# --- add: enabled bawaan true -------------------------------------------


@pytest.mark.asyncio
async def test_add_tanpa_enabled_mengirim_port_mapping_enabled_true():
    client = _FakeClient(_tree())
    res = await acs.add_port_mapping(client, "d1", _WAN, dict(_ADD_FIELDS))
    assert res["failed"] == []
    assert "enabled" in res["sent"]
    assert client.sent_params()[f"{_PATH}.PortMappingEnabled"] == (
        True, "xsd:boolean")


@pytest.mark.asyncio
async def test_add_enabled_none_dianggap_absen_dan_aktif():
    client = _FakeClient(_tree())
    res = await acs.add_port_mapping(
        client, "d1", _WAN, {**_ADD_FIELDS, "enabled": None})
    assert "enabled" in res["sent"]
    assert client.sent_params()[f"{_PATH}.PortMappingEnabled"][0] is True


@pytest.mark.asyncio
async def test_add_pakai_ulang_instance_parsial_juga_aktif():
    # Retry/sisa addObject: jalur pakai-ulang instance parsial
    # harus ikut mengaktifkan, bukan hanya instance baru.
    client = _FakeClient(_tree({"1": {
        "ExternalPort": 0, "InternalClient": "", "InternalPort": 0,
        "PortMappingProtocol": ""}}))
    res = await acs.add_port_mapping(client, "d1", _WAN, dict(_ADD_FIELDS))
    assert client.add_calls == 0
    assert "enabled" in res["sent"]
    assert client.sent_params()[f"{_PATH}.PortMappingEnabled"][0] is True


@pytest.mark.asyncio
async def test_add_enabled_eksplisit_false_dihormati():
    client = _FakeClient(_tree())
    res = await acs.add_port_mapping(
        client, "d1", _WAN, {**_ADD_FIELDS, "enabled": False})
    assert "enabled" in res["sent"]
    assert client.sent_params()[f"{_PATH}.PortMappingEnabled"] == (
        False, "xsd:boolean")


@pytest.mark.asyncio
async def test_add_enabled_tidak_sah_gagal_per_field_bukan_true_diam():
    # Payload lama antre sebelum validator: enabled rusak tidak
    # boleh diterjemahkan diam-diam menjadi true/false.
    client = _FakeClient(_tree())
    res = await acs.add_port_mapping(
        client, "d1", _WAN, {**_ADD_FIELDS, "enabled": "yes"})
    assert "enabled" in res["failed"]
    assert "enabled" not in res["sent"]
    assert f"{_PATH}.PortMappingEnabled" not in client.sent_params()


def test_validator_add_enabled_tipe_tidak_sah_ditolak():
    for bad in ("yes", 2, 1.0, [True]):
        with pytest.raises(ValidationAppError, match="enabled must be boolean"):
            tr069._validate_set_params(
                {"section": "port_forward", "base_path": _WAN,
                 "fields": {**_ADD_FIELDS, "enabled": bad}})


def test_validator_add_enabled_sah_dan_absen_lolos():
    for fields in (dict(_ADD_FIELDS), {**_ADD_FIELDS, "enabled": True},
                   {**_ADD_FIELDS, "enabled": False},
                   {**_ADD_FIELDS, "enabled": None}):
        tr069._validate_set_params(
            {"section": "port_forward", "base_path": _WAN, "fields": fields})


# --- update: toggle aturan existing --------------------------------------


@pytest.mark.asyncio
async def test_edit_port_mapping_mengaktifkan_aturan_existing():
    client = _FakeClient(_tree())
    res = await acs.edit_port_mapping(
        client, "d1", _PATH, {"action": "update", "path": _PATH,
                               "enabled": True})
    assert res["sent"] == ["enabled"]
    assert res["failed"] == []
    assert client.sent_params() == {
        f"{_PATH}.PortMappingEnabled": (True, "xsd:boolean")}


@pytest.mark.asyncio
async def test_edit_port_mapping_menonaktifkan_dan_field_lain():
    client = _FakeClient(_tree())
    res = await acs.edit_port_mapping(
        client, "d1", _PATH, {"enabled": False, "description": "baru"})
    assert set(res["sent"]) == {"enabled", "description"}
    assert client.sent_params()[f"{_PATH}.PortMappingEnabled"][0] is False


@pytest.mark.asyncio
async def test_edit_port_mapping_path_dan_field_tidak_sah_ditolak():
    client = _FakeClient(_tree())
    for bad_path in (
            "InternetGatewayDevice.ManagementServer.PortMapping.1",
            _WAN + ".PortMapping",
            _WAN + ".PortMapping.1.ExternalPort", "", None):
        with pytest.raises(acs.AcsError):
            await acs.edit_port_mapping(
                client, "d1", bad_path, {"enabled": True})
    with pytest.raises(acs.AcsError, match="No fields"):
        await acs.edit_port_mapping(
            client, "d1", _PATH, {"action": "update", "path": _PATH})
    assert client.set_calls == []


def test_validator_update_toggle_lolos():
    tr069._validate_set_params(
        {"section": "port_forward",
         "fields": {"action": "update", "path": _PATH, "enabled": True}})
    tr069._validate_set_params(
        {"section": "port_forward",
         "fields": {"action": "update", "path": _PATH, "enabled": False}})


def test_validator_update_tidak_sah_ditolak():
    cases = [
        # Tanpa field aturan: tidak mengubah apa pun.
        {"action": "update", "path": _PATH},
        # Path absen/rusak.
        {"action": "update", "enabled": True},
        {"action": "update", "path": _WAN, "enabled": True},
        # Field lintas-action.
        {"action": "update", "path": _PATH, "enabled": True,
         "wan_path": _WAN},
        # Tipe enabled tidak sah.
        {"action": "update", "path": _PATH, "enabled": "yes"},
    ]
    for fields in cases:
        with pytest.raises(ValidationAppError):
            tr069._validate_set_params(
                {"section": "port_forward", "fields": fields})
    with pytest.raises(ValidationAppError, match="base_path is not used"):
        tr069._validate_set_params(
            {"section": "port_forward", "base_path": _WAN,
             "fields": {"action": "update", "path": _PATH, "enabled": True}})


def test_refresh_path_update_diturunkan_dari_path_aturan():
    # Sesudah toggle, subtree WAN di-refresh supaya panel
    # menampilkan enabled terbaru (payload update tanpa
    # base_path, sama seperti delete).
    payload = {"section": "port_forward",
               "fields": {"action": "update", "path": _PATH,
                          "enabled": True}}
    assert tr069._section_refresh_path("port_forward", payload) == _WAN
