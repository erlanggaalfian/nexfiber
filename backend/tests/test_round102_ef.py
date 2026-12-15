"""Putaran 102 E/F: ekstraksi ringan pohon ACS tanpa ringkasan penuh.

Jalur yang only membaca sebagian pohon device (daftar device
Settings, pencocokan PPPoE, derive mode WAN, ACL FiberHome)
sebelumnya membangun device_summary utuh per device: seluruh
kartu PPP/WLAN/hosts/voice/security/survey dibangun lalu dibuang.
Terukur lokal: 0,19 ms/device ringkasan penuh vs 0,002 ms
device_list_row dan 0,035 ms wan_entries on pohon realistis.

Tes di sini mengunci kesetaraan Value jalur ringan dengan subset
device_summary yang sama, termasuk akar rusak dan serial TR-181,
supaya penghematan is not mengubah satu Value pun yang tampil.
"""

from types import SimpleNamespace

import pytest

from app.core.exceptions import NotFoundError, ValidationAppError
from app.models.user import User
from app.repositories import olt_repo, user_repo
from app.services import genieacs_service as acs
from app.services import olt_service, tr069_service


def _v(x):
    return {"_value": x}


def _rich_device():
    hosts = {str(i): {"MACAddress": _v(f"AA:BB:CC:DD:EE:{i:02X}"),
                      "IPAddress": _v(f"192.168.100.{i}"),
                      "HostName": _v(f"host-{i}")}
             for i in range(1, 6)}
    return {
        "_id": "dev-1", "_lastInform": "2026-12-04T15:00:00Z",
        "VirtualParameters": {"OpticalPower": _v(-21.5)},
        "InternetGatewayDevice": {
            "DeviceInfo": {
                "Manufacturer": _v("Huawei"), "ModelName": _v("HG8145V5"),
                "ProductClass": _v("HG8145V5"),
                "SerialNumber": _v("4857544300000001"),
                "SoftwareVersion": _v("V5"), "HardwareVersion": _v("26AD.A"),
            },
            "WANDevice": {"1": {"WANConnectionDevice": {
                "1": {
                    "WANPPPConnection": {"1": {
                        "Name": _v("Internet"), "Enable": _v(True),
                        "Username": _v("user@x"), "Password": _v("rahasia"),
                        "ConnectionStatus": _v("Connected"),
                        "ConnectionType": _v("IP_Routed"),
                        "ExternalIPAddress": _v("172.29.1.2"),
                        "X_HW_VLAN": _v(100), "X_HW_SERVICELIST": _v("INTERNET"),
                        "PortMapping": {"1": {
                            "PortMappingEnabled": _v(True),
                            "ExternalPort": _v(8080), "InternalPort": _v(80),
                        }},
                    }},
                    "WANIPConnection": {"1": {
                        "Name": _v("TR069"), "Enable": _v(True),
                        "ConnectionStatus": _v("Connected"),
                        "ConnectionType": _v("IP_Routed"),
                        "AddressingType": _v("DHCP"),
                        "ExternalIPAddress": _v("10.111.1.2"),
                        "X_HW_SERVICELIST": _v("TR069"),
                    }},
                },
                "2": {"WANPPPConnection": {"1": {
                    "Name": _v("IPTV"), "Username": _v("iptv@x"),
                    "ConnectionStatus": _v("Disconnected"),
                }}},
            }}},
            "LANDevice": {"1": {"Hosts": {"Host": hosts}}},
        },
    }


def _fh_device():
    return {
        "_id": "dev-fh",
        "InternetGatewayDevice": {
            "DeviceInfo": {"Manufacturer": _v("FiberHome"),
                           "ModelName": _v("HG6145F"),
                           "SerialNumber": _v("FHTT00000001")},
            "X_FH_ACL": {
                "Enable": _v(1), "AclMode": _v(1),
                "Rule": {"1": {"Enable": _v(1), "StartIp": _v(""),
                               "EndIp": _v(""), "Protocol": _v("ALL"),
                               "Interface": _v("WAN")}},
            },
            "UserInterface": {"X_FH_WebUserInfo": {"RemoteAccess": _v(1)}},
        },
    }


def test_wan_entries_identik_dengan_summary():
    for device in (_rich_device(), _fh_device(), {}, {"_id": "x"},
                   {"InternetGatewayDevice": "rusak"},
                   {"InternetGatewayDevice": {"WANDevice": {"1": "rusak"}}}):
        summary = acs.device_summary(device)
        assert acs.wan_entries(device) == {
            "ppp": summary["ppp"], "ip": summary["ip"]}


def test_device_list_row_identik_subset_summary():
    keys = ("device_id", "manufacturer", "model", "product_class",
            "serial_number", "software_version", "last_inform",
            "optical_power")
    devices = [
        _rich_device(), _fh_device(), {}, {"_id": "dev-x"},
        {"InternetGatewayDevice": "rusak"},
        # Serial TR-181: identitas jatuh ke akar Device, skalar
        # DeviceInfo tetap akar IGD seperti ringkasan lama.
        {"_id": "dev-181",
         "Device": {"DeviceInfo": {"SerialNumber": _v("ZTEG00000009")}}},
    ]
    for device in devices:
        summary = acs.device_summary(device)
        row = acs.device_list_row(device)
        assert {k: row[k] for k in keys} == {k: summary[k] for k in keys}


def test_fh_acl_of_identik_dengan_summary():
    for device in (_fh_device(), _rich_device(), {},
                   {"InternetGatewayDevice": "rusak"}):
        assert acs.fh_acl_of(device) == acs.device_summary(device)["fh_acl"]


def test_pppoe_matches_dan_conflicts_tanpa_ringkasan_penuh(monkeypatch):
    def _boom(_d):
        raise AssertionError("device_summary is not boleh dipanggil")

    monkeypatch.setattr(acs, "device_summary", _boom)
    client = acs.GenieAcsClient("http://127.0.0.1:7559")
    device = _rich_device()
    assert client.pppoe_matches("user@x", device) is True
    assert client.pppoe_matches("lain@x", device) is False
    assert client.pppoe_conflicts("user@x", device) is False
    assert client.pppoe_conflicts("lain@x", device) is True
    # Pohon tanpa username termuat bukan bukti konflik.
    assert client.pppoe_conflicts("user@x", {}) is False
    assert client.pppoe_matches("user@x", {}) is False


def test_derive_from_device_tanpa_ringkasan_penuh(monkeypatch):
    def _boom(_d):
        raise AssertionError("device_summary is not boleh dipanggil")

    monkeypatch.setattr(acs, "device_summary", _boom)
    derived = tr069_service._derive_from_device(_rich_device())
    assert derived["wan_mode"] == "pppoe"
    assert derived["pppoe_username"] == "user@x"
    assert derived["wan_ip_address"] == "172.29.1.2"
    assert derived["wan_vlan"] == 100
    assert derived["onu_mode"] == "routing"
    # IP manajemen dari koneksi TR069 tetap terbaca.
    assert derived["ip_address"] == "10.111.1.2"


async def test_list_devices_tanpa_ringkasan_penuh(monkeypatch):
    def _boom(_d):
        raise AssertionError("device_summary is not boleh dipanggil")

    monkeypatch.setattr(acs, "device_summary", _boom)
    devices = [_rich_device()]

    class _Client:
        async def list_devices(self):
            return devices

    async def fake_client(_db):
        return _Client()

    monkeypatch.setattr(tr069_service, "_client", fake_client)
    onu = SimpleNamespace(id=7, serial_number="4857544300000001",
                          ip_address=None, name="Customer",
                          config_method="tr069", olt_id=1)

    class _Result:
        def scalars(self):
            return self

        def all(self):
            return [onu]

    class _Db:
        async def execute(self, _stmt):
            return _Result()

        async def commit(self):
            return None

    user = User(id=1, username="root", role="superadmin")
    out = (await tr069_service.list_devices_page(_Db(), user))[0]
    assert len(out) == 1
    row = out[0]
    assert row["device_id"] == "dev-1"
    assert row["serial_number"] == "4857544300000001"
    assert row["manufacturer"] == "Huawei"
    assert row["model"] == "HG8145V5"
    assert row["software_version"] == "V5"
    assert row["last_inform"] == "2026-12-04T15:00:00Z"
    assert row["optical_power"] == -21.5
    assert row["onu_id"] == 7
    assert row["onu_name"] == "Customer"
    assert row["config_method"] == "tr069"


# --- batching validasi akses bersama -------------------------------------
#
# set_user_access lama memanggil get_active (entitas Olt penuh) per
# id dan _access_wanted mengunci penerima satu per satu: sampai 200
# round trip per pengaturan akses Superadmin. Bentuk batch harus
# menjawab persis sama: 404 pertama dalam urutan masukan, OLT milik
# target sendiri dikecualikan, penerima tidak sah pertama dalam
# urutan id menaik yang ditolak, pemilik utama dikeluarkan.


def _manager_user(uid, role="admin", active=True, deleted=False):
    return User(id=uid, username=f"u{uid}", role=role, is_active=active,
                deleted_at="2026-12-06" if deleted else None)


async def test_set_user_access_satu_query_pemilik(monkeypatch):
    calls = {"owners": 0, "get_active": 0}
    owners_map = {10: 99, 11: 5, 12: 99}  # 11 milik target sendiri

    async def fake_active_owners(_db, ids):
        calls["owners"] += 1
        return {i: owners_map[i] for i in ids if i in owners_map}

    async def fake_get_active(_db, _olt_id, _scope):
        calls["get_active"] += 1
        raise AssertionError("get_active per id is not boleh dipanggil")

    async def fake_manager(_db, _user_id):
        return _manager_user(5)

    saved = {}

    async def fake_access_olt_ids(_db, _user_id):
        return []

    async def fake_set_user_access(_db, user_id, olt_ids):
        saved["user_id"] = user_id
        saved["olt_ids"] = list(olt_ids)

    async def fake_log(_db, **_kw):
        return None

    monkeypatch.setattr(olt_repo, "active_owners", fake_active_owners)
    monkeypatch.setattr(olt_repo, "get_active", fake_get_active)
    monkeypatch.setattr(olt_repo, "access_olt_ids", fake_access_olt_ids)
    monkeypatch.setattr(olt_repo, "set_user_access", fake_set_user_access)
    monkeypatch.setattr(olt_service, "_manager", fake_manager)
    monkeypatch.setattr(olt_service, "log_activity", fake_log)

    class _Db:
        async def commit(self):
            return None

    actor = _manager_user(1, role="superadmin")
    wanted = await olt_service.set_user_access(
        _Db(), 5, [10, 11, 12, 10], actor)
    assert wanted == [10, 12]
    assert saved == {"user_id": 5, "olt_ids": [10, 12]}
    assert calls == {"owners": 1, "get_active": 0}


async def test_set_user_access_404_pertama_urutan_masukan(monkeypatch):
    async def fake_active_owners(_db, ids):
        return {i: 99 for i in ids if i != 77}

    async def fake_manager(_db, _user_id):
        return _manager_user(5)

    monkeypatch.setattr(olt_repo, "active_owners", fake_active_owners)
    monkeypatch.setattr(olt_service, "_manager", fake_manager)
    actor = _manager_user(1, role="superadmin")
    # 77 hilang dan muncul sebelum 88 yang juga hilang: pesan
    # menyebut 77, sama seperti loop lama yang berhenti di id
    # hilang pertama menurut urutan masukan.
    with pytest.raises(NotFoundError, match="OLT 77 not found"):
        await olt_service.set_user_access(
            object(), 5, [10, 77, 88], actor)


async def test_access_wanted_satu_kunci_batch(monkeypatch):
    calls = {"lock_users": 0, "lock_user": 0}
    users = {3: _manager_user(3), 4: _manager_user(4),
             9: _manager_user(9, active=False)}

    async def fake_lock_users(_db, ids):
        calls["lock_users"] += 1
        assert ids == sorted(ids)
        return {i: users[i] for i in ids if i in users}

    async def fake_lock_user(_db, _user_id):
        calls["lock_user"] += 1
        raise AssertionError("lock_user per penerima is not boleh dipanggil")

    monkeypatch.setattr(user_repo, "lock_users", fake_lock_users)
    monkeypatch.setattr(user_repo, "lock_user", fake_lock_user)
    actor = _manager_user(1, role="superadmin")
    # Pemilik utama (4) dikeluarkan sebelum kunci; urutan hasil
    # mengikuti masukan terdedup seperti bentuk lama.
    wanted = await olt_service._access_wanted(object(), 4, [3, 4, 3], actor)
    assert wanted == [3]
    assert calls == {"lock_users": 1, "lock_user": 0}
    # Penerima nonaktif ditolak dengan pesan yang sama.
    with pytest.raises(ValidationAppError):
        await olt_service._access_wanted(object(), 4, [3, 9], actor)
    # Penerima hilang (tidak ada di hasil kunci) juga ditolak.
    with pytest.raises(ValidationAppError):
        await olt_service._access_wanted(object(), 4, [42], actor)
