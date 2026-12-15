"""Putaran 139 (2026-12-07): audit A API + B lapisan data.

Tema sama dengan putaran 115/121/124/136: gerbang validasi lapisan
service adalah gerbang terakhir bagi pemanggil non-router (objek
dimutasi/model_construct, body dict mentah). Putaran 136 menutup
TR-069 push-profile, VLAN, splitter, dan authorize; putaran ini
menutup sisanya yang masih meneruskan bool/teks/enum asing/angka
rusak ke DB or device: admin_id pengguna, id + kbps speed
profile, nama/external zone, port/bool katalog tipe ONU, teks +
insertion_loss splitter, mode/vlan/nama profile preset, nama/
olt_id/note master network + SIP VoIP, port/rahasia/location/
vendor/is_active OLT, max_onus + zone PON, ambang/NTP/IGMP
pengaturan OLT, interval pengaturan lanjutan, kredensial + null
parsial profil TR-069, item generik + action port-forward +
field terisi-tidak-diterapkan wan_mode, subnet/route/pengaturan
VPN, ip login not teks, body/kind aksi ONU, field terisi Mode
ONU OMCI, teks + splitter_port edit info ONU, dan filter bool +
kata pencarian daftar.

Semua kasus di bawah gagal di kode lama (500 mentah, baris salah
tersimpan, or sukses palsu) dan dijawab 422 sebelum DB/device
disentuh after perbaikan; Value sah dikanonikkan.
"""

import math
from types import SimpleNamespace

import pytest

from app.core.exceptions import UnauthorizedError, ValidationAppError
from app.core.like import clean_search_term
from app.schemas.master_data import (
    OnuPresetCreate,
    SplitterCreate,
    ZoneCreate,
    ZoneUpdate,
)
from app.schemas.network_masters import IpPoolIn
from app.schemas.olt import OltCreate
from app.schemas.olt_settings import AdvancedSettingsUpdate, OltSettingsUpdate
from app.schemas.onu import OnuInfoBody
from app.schemas.speed_profile import SpeedProfileCreate
from app.schemas.user import UserCreate
from app.services import (
    auth_service,
    master_data_service,
    network_master_service,
    olt_service,
    onu_action_service,
    onu_service,
    speed_profile_service,
    tr069_service,
    user_service,
    vlan_service,
    vpn_service,
)


async def _noop_log(*_args, **_kwargs):
    return None


class _NoDb:
    """Sesi palsu yang meledak bila query apa pun dieksekusi: gerbang
    validasi must be menolak sebelum DB disentuh."""

    bind = None

    def add(self, _obj):
        raise AssertionError("DB disentuh sebelum validasi menolak")

    async def execute(self, *_a, **_k):
        raise AssertionError("DB disentuh sebelum validasi menolak")

    async def scalar(self, *_a, **_k):
        raise AssertionError("DB disentuh sebelum validasi menolak")

    async def get(self, *_a, **_k):
        raise AssertionError("DB disentuh sebelum validasi menolak")

    async def flush(self):
        raise AssertionError("DB disentuh sebelum validasi menolak")

    async def commit(self):
        pass

    async def rollback(self):
        pass


# --- A139-1: admin_id pengguna dinilai payload_id -----------------------------

@pytest.mark.parametrize("bad", [True, "abc", 1.5, 0, -1])
def test_user_fields_admin_id_rusak_422(bad):
    with pytest.raises(ValidationAppError):
        user_service._validate_user_fields({"admin_id": bad})


def test_user_fields_admin_id_digit_dikanonikkan():
    values = {"admin_id": "5"}
    user_service._validate_user_fields(values)
    assert values["admin_id"] == 5
    assert isinstance(values["admin_id"], int)


async def test_create_user_admin_id_bool_422_sebelum_db():
    body = UserCreate.model_construct(
        username="budi", full_name="Budi", password="rahasia",
        role="user", admin_id=True)
    actor = SimpleNamespace(id=1, role="superadmin")
    with pytest.raises(ValidationAppError):
        await user_service.create_user(_NoDb(), body, actor)


# --- A139-2: speed profile id + kbps null -------------------------------------

@pytest.mark.parametrize("values", [
    {"speed_kbps": None},
    {"speed_kbps": True},
    {"olt_id": True},
    {"olt_id": "abc"},
    {"vlan_db_id": 1.5},
    {"vlan_db_id": 0},
    {"description": "baris\nbaru"},
    {"description": "x" * 256},
])
def test_speed_profile_values_rusak_422(values):
    with pytest.raises(ValidationAppError):
        speed_profile_service._validate_profile_values(dict(values))


def test_speed_profile_values_digit_dikanonikkan():
    values = {"olt_id": "5", "vlan_db_id": "7", "speed_kbps": "10240"}
    speed_profile_service._validate_profile_values(values)
    assert values == {"olt_id": 5, "vlan_db_id": 7, "speed_kbps": 10240}


async def test_create_speed_profile_olt_bool_422_sebelum_db():
    body = SpeedProfileCreate.model_construct(
        name="Paket10", direction="download", speed_kbps=10240,
        olt_id=True, vlan_db_id=None, description=None)
    user = SimpleNamespace(id=1, role="superadmin")
    with pytest.raises(ValidationAppError):
        await speed_profile_service.create_profile(_NoDb(), body, user)


# --- A139-3: zone nama + external_id ------------------------------------------

async def test_create_zone_nama_panjang_422_sebelum_db():
    body = ZoneCreate.model_construct(
        name="x" * 101, external_id=None, latitude=None, longitude=None)
    user = SimpleNamespace(id=1, role="superadmin")
    with pytest.raises(ValidationAppError):
        await master_data_service.create_zone(_NoDb(), body, user)


@pytest.mark.parametrize("external", [123, "x" * 51, "a\nb"])
async def test_create_zone_external_rusak_422_sebelum_db(external):
    body = ZoneCreate.model_construct(
        name="Selogiri", external_id=external,
        latitude=None, longitude=None)
    user = SimpleNamespace(id=1, role="superadmin")
    with pytest.raises(ValidationAppError):
        await master_data_service.create_zone(_NoDb(), body, user)


class _ZoneDb:
    def __init__(self, zone):
        self._zone = zone
        self.added = []

    async def get(self, _model, _pk):
        return self._zone

    # _zone_for_write kini membaca terkunci lewat scalar
    # (putaran 294 B294-1): select entitas Zone menjawab zone,
    # scalar lain (cek nama terpakai) menjawab None.
    async def scalar(self, stmt):
        if stmt.column_descriptions[0].get("name") == "Zone":
            return self._zone
        return None

    def add(self, obj):
        self.added.append(obj)

    async def flush(self):
        pass

    async def commit(self):
        pass

    async def refresh(self, _obj):
        pass

    async def rollback(self):
        pass

    async def execute(self, *_a, **_k):
        raise AssertionError("query is not diharapkan on jalur 422")


async def test_update_zone_external_rusak_422(monkeypatch):
    monkeypatch.setattr(master_data_service, "log_activity", _noop_log)
    zone = SimpleNamespace(id=2, owner_id=1, name="Selogiri",
                           external_id=None, latitude=None, longitude=None)
    body = ZoneUpdate.model_construct(
        _fields_set={"external_id"}, external_id=123)
    user = SimpleNamespace(id=1, role="superadmin")
    with pytest.raises(ValidationAppError):
        await master_data_service.update_zone(_ZoneDb(zone), 2, body, user)
    assert zone.external_id is None


# --- A139-4: katalog tipe ONU null + nama terpotong ---------------------------

@pytest.mark.parametrize("values", [
    {"eth_ports": None},
    {"wifi_ssids": None},
    {"voip_ports": True},
    {"catv": None},
    {"allow_custom_profiles": 1},
    {"is_active": None},
    {"name": "FIBERHOME-"},
    {"name": "F609-"},
])
def test_onu_type_values_rusak_422(values):
    with pytest.raises(ValidationAppError):
        master_data_service._validate_onu_type_values(dict(values))


def test_onu_type_values_sah_dikanonikkan():
    values = {"name": " F609 ", "eth_ports": "4", "catv": True}
    master_data_service._validate_onu_type_values(values)
    assert values == {"name": "F609", "eth_ports": 4, "catv": True}


# --- A139-5: splitter teks + insertion_loss_db --------------------------------

class _SplitterDb:
    def __init__(self):
        self.added = []
        self.bind = None

    def add(self, obj):
        self.added.append(obj)

    async def flush(self):
        pass

    async def commit(self):
        pass

    async def refresh(self, _obj):
        pass

    async def rollback(self):
        pass

    async def get(self, _model, _pk):
        return SimpleNamespace(id=1, owner_id=1)

    async def execute(self, *_a, **_k):
        return SimpleNamespace(first=lambda: None, all=lambda: [],
                               scalars=lambda: SimpleNamespace(all=lambda: []))

    async def scalar(self, *_a, **_k):
        return None


def _splitter_body(**overrides):
    values = {
        "name": "ODP Uji", "type": "odp", "ratio": "1:8", "zone_id": 1,
        "parent_id": None, "olt_id": None, "pon_port_id": None,
        "code": None, "location": None, "latitude": None,
        "longitude": None, "insertion_loss_db": None, "notes": None,
    }
    values.update(overrides)
    return SplitterCreate.model_construct(**values)


@pytest.mark.parametrize("overrides", [
    {"insertion_loss_db": "abc"},
    {"insertion_loss_db": 999},
    {"insertion_loss_db": -1},
    {"insertion_loss_db": True},
    {"insertion_loss_db": float("nan")},
    {"insertion_loss_db": float("inf")},
    {"location": 123},
    {"location": "x" * 256},
    {"notes": "x" * 501},
    {"code": "A\nB"},
])
async def test_create_splitter_nilai_rusak_422(monkeypatch, overrides):
    monkeypatch.setattr(master_data_service, "log_activity", _noop_log)
    user = SimpleNamespace(id=1, role="superadmin", admin_id=None)
    db = _SplitterDb()
    with pytest.raises(ValidationAppError):
        await master_data_service.create_splitter(
            db, _splitter_body(**overrides), user)
    assert db.added == []


# --- A139-6: preset mode/vlan/nama profile ------------------------------------

class _PresetDb:
    def __init__(self):
        self.bind = None

    async def get(self, _model, _pk):
        return SimpleNamespace(id=3, is_active=True)

    async def execute(self, *_a, **_k):
        raise AssertionError("query is not diharapkan on jalur 422")

    async def scalar(self, *_a, **_k):
        return None


def _preset_body(**overrides):
    values = {
        "name": "Preset Uji", "onu_type_id": 3, "vlan": None,
        "download_profile": None, "upload_profile": None,
        "onu_mode": "routing", "wan_mode": "dhcp",
        "zone_id": None, "splitter_id": None,
    }
    values.update(overrides)
    return OnuPresetCreate.model_construct(**values)


@pytest.mark.parametrize("overrides", [
    {"onu_mode": "bogus"},
    {"onu_mode": None},
    {"wan_mode": "bogus"},
    {"vlan": True},
    {"vlan": 4095},
    {"vlan": "abc"},
    {"download_profile": 123},
    {"upload_profile": "x" * 101},
])
async def test_preset_refs_rusak_422(overrides):
    user = SimpleNamespace(id=1, role="superadmin", admin_id=None)
    with pytest.raises(ValidationAppError):
        await master_data_service._validate_preset_refs(
            _PresetDb(), _preset_body(**overrides), user)


# --- A139-7: master network ---------------------------------------------------

@pytest.mark.parametrize("values", [
    {"name": None},
    {"name": "x" * 101},
    {"olt_id": True},
    {"olt_id": "abc"},
    {"note": 123},
    {"note": "x" * 256},
])
def test_pool_values_rusak_422(values):
    with pytest.raises(ValidationAppError):
        network_master_service._validate_pool_values(dict(values))


def test_pool_values_digit_dikanonikkan():
    values = {"olt_id": "5"}
    network_master_service._validate_pool_values(values)
    assert values["olt_id"] == 5


@pytest.mark.parametrize("values", [
    {"sip_server": None},
    {"sip_server": "x" * 256},
    {"sip_server": 123},
    {"sip_port": True},
    {"sip_port": 70000},
    {"olt_id": 1.5},
    {"note": "x" * 256},
])
def test_voip_values_rusak_422(values):
    with pytest.raises(ValidationAppError):
        network_master_service._validate_voip_values(dict(values))


def test_voip_sip_port_digit_tetap_ditolak():
    # StrictInt skema + gerbang putaran 115: string digit ditolak,
    # bukan dikanonikkan.
    with pytest.raises(ValidationAppError):
        network_master_service._validate_voip_values({"sip_port": "5060"})


async def test_create_ip_pool_olt_bool_422_sebelum_db():
    body = IpPoolIn.model_construct(
        name="Pool Uji", cidr="192.168.1.0/24", kind="wan",
        olt_id=True, gateway=None, note=None)
    user = SimpleNamespace(id=1, role="superadmin")
    with pytest.raises(ValidationAppError):
        await network_master_service.create_ip_pool(_NoDb(), body, user)


# --- A139-8: koneksi OLT --------------------------------------------------------

@pytest.mark.parametrize("values,create", [
    ({"cli_port": None}, False),
    ({"snmp_port": None}, False),
    ({"max_onu_per_port": None}, False),
    ({"cli_port": "abc"}, False),
    ({"snmp_community": "a\nb", "cli_password": "x"}, True),
    ({"snmp_community": "x" * 256, "cli_password": "x"}, True),
    ({"cli_password": "x" * 1025, "snmp_community": "public"}, True),
    ({"snmp_community_rw": "a\tb"}, False),
    ({"location": 123}, False),
    ({"location": "x" * 256}, False),
    ({"is_active": "yes"}, False),
    ({"is_active": 1}, False),
    ({"vendor": "huawei"}, False),
    ({"vendor": None}, False),
])
def test_olt_conn_values_rusak_422(values, create):
    with pytest.raises(ValidationAppError):
        olt_service._validate_olt_conn_values(dict(values), create=create)


def test_olt_conn_values_digit_dikanonikkan():
    values = {"cli_port": "2222", "vendor": "zte"}
    olt_service._validate_olt_conn_values(values, create=False)
    assert values["cli_port"] == 2222


async def test_create_olt_vendor_asing_422_bukan_501():
    body = OltCreate.model_construct(
        name="OLT Uji", host="10.0.0.9", vendor="huawei", model="MA5800",
        cli_protocol="ssh", cli_port=22, cli_username="admin",
        cli_password="rahasia", cli_enable_password=None,
        snmp_community="public", snmp_community_rw=None, snmp_port=161,
        snmp_version="2c", pon_port_count=0, max_onu_per_port=128,
        location=None, owner_id=None, access_user_ids=None)
    user = SimpleNamespace(id=1, role="superadmin")
    with pytest.raises(ValidationAppError):
        await olt_service.create_olt(_NoDb(), body, user)


async def test_access_wanted_batas_200(monkeypatch):
    async def fake_lock_users(_db, ids):
        return {i: SimpleNamespace(
            id=i, deleted_at=None, is_active=True, role="admin")
            for i in ids}

    monkeypatch.setattr(olt_service.user_repo, "lock_users", fake_lock_users)
    user = SimpleNamespace(id=1, role="superadmin")
    with pytest.raises(ValidationAppError):
        await olt_service._access_wanted(
            SimpleNamespace(), 1, list(range(2, 203)), user)


async def test_set_port_config_port_bukan_teks_422(monkeypatch):
    async def fake_get_olt(_db, _olt_id, _user):
        return SimpleNamespace(id=1, uplink_ports=[])

    monkeypatch.setattr(olt_service, "get_olt_for_action", fake_get_olt)
    monkeypatch.setattr(olt_service, "ensure_writes_allowed", lambda: None)
    from app.schemas.olt import PortConfigRequest
    body = PortConfigRequest.model_construct(
        auto_nego="enable", speed=None, duplex=None)
    user = SimpleNamespace(id=1, role="superadmin")
    with pytest.raises(ValidationAppError):
        await olt_service.set_port_config(
            SimpleNamespace(), 1, 123, body, user)


# --- A139-9: PON max_onus + zone ------------------------------------------------

class _PonDb:
    bind = None

    async def execute(self, *_a, **_k):
        return SimpleNamespace(one=lambda: (0, None))

    async def scalar(self, *_a, **_k):
        return None

    async def get(self, *_a, **_k):
        raise AssertionError("db.get is not diharapkan on jalur 422")

    async def commit(self):
        pass

    async def rollback(self):
        pass


async def test_update_pon_max_onus_rusak_422(monkeypatch):
    async def fake_get_olt(_db, _olt_id, _user):
        return SimpleNamespace(id=1, max_onu_per_port=128)

    async def fake_get_pon(_db, _olt_id, _slot, _port):
        return SimpleNamespace(id=9, slot=1, port=1, max_onus=128)

    monkeypatch.setattr(olt_service, "get_olt_gate", fake_get_olt)
    monkeypatch.setattr(olt_service.olt_repo, "get_pon_port", fake_get_pon)
    from app.schemas.olt import PonPortUpdate
    body = PonPortUpdate.model_construct(
        _fields_set={"max_onus"}, max_onus="abc",
        admin_state=None, range_m=None, rogue_detect=None)
    user = SimpleNamespace(id=1, role="superadmin")
    with pytest.raises(ValidationAppError):
        await olt_service.update_pon_port(_PonDb(), 1, 1, 1, body, user)


async def test_pon_change_zone_zone_bool_422(monkeypatch):
    async def fake_get_pon(_db, _olt_id, _slot, _port, _user):
        return SimpleNamespace(id=9, olt_id=1, slot=1, port=1)

    async def fake_lock(_db, _olt_id):
        return None

    monkeypatch.setattr(olt_service, "_get_pon", fake_get_pon)
    monkeypatch.setattr(olt_service.olt_repo, "lock_olt", fake_lock)
    from app.schemas.olt import PonZoneChange
    body = PonZoneChange.model_construct(zone_id=True)
    user = SimpleNamespace(id=1, role="superadmin")
    with pytest.raises(ValidationAppError):
        await olt_service.pon_change_zone(_PonDb(), 1, 1, 1, body, user)


async def test_get_pon_slot_rusak_422(monkeypatch):
    async def fake_get_olt(_db, _olt_id, _user):
        return SimpleNamespace(id=1)

    monkeypatch.setattr(olt_service, "get_olt_gate", fake_get_olt)
    user = SimpleNamespace(id=1, role="superadmin")
    with pytest.raises(ValidationAppError):
        await olt_service._get_pon(_PonDb(), 1, "abc", 1, user)


# --- A139-10: pengaturan OLT + lanjutan ------------------------------------------

def _settings_olt():
    return SimpleNamespace(
        id=3, name="WNG", host="10.0.0.3", vendor="zte", model="C320",
        cli_protocol="ssh", cli_port=22, cli_username="admin",
        cli_password_enc=b"enc", cli_enable_password_enc=None,
        snmp_version="2c", snmp_port=161, snmp_community_enc=b"enc",
        snmp_community_rw_enc=None, max_onu_per_port=128,
        software_version="2.1.0", firmware_version="1.0", settings={},
        is_active=True)


class _SettingsDb:
    bind = None

    async def flush(self):
        pass

    async def commit(self):
        pass

    async def rollback(self):
        pass

    async def refresh(self, _obj):
        pass

    async def scalar(self, *_a, **_k):
        return None

    async def execute(self, *_a, **_k):
        return SimpleNamespace(rowcount=0)


def _settings_setup(monkeypatch):
    olt = _settings_olt()

    async def fake_get_olt(_db, _olt_id, _user):
        return olt

    async def fake_lock(_db, _olt_id):
        return olt

    monkeypatch.setattr(olt_service, "get_olt", fake_get_olt)
    monkeypatch.setattr(olt_service.olt_repo, "lock_olt", fake_lock)
    monkeypatch.setattr(olt_service, "log_activity", _noop_log)
    return olt


@pytest.mark.parametrize("field,value", [
    ("signal_warn_dbm", 999),
    ("signal_warn_dbm", "abc"),
    ("signal_warn_dbm", float("nan")),
    ("signal_warn_dbm", True),
    ("signal_warn_dbm", None),
    ("signal_critical_dbm", 0),
    ("reject_below_dbm", -41),
    ("max_igmp_channels", 99999),
    ("max_igmp_channels", "abc"),
    ("ntp_servers", "pool.ntp.org"),
    ("ntp_servers", ["a b"]),
    ("ntp_servers", [123]),
    ("ntp_servers", ["x" * 256]),
    ("iptv_enabled", "yes"),
    ("snmp_traps_enabled", 1),
    ("clear_reject_below", "yes"),
    ("connection_note", 123),
    ("connection_note", "x" * 256),
    ("cli_port", None),
])
async def test_update_olt_settings_rusak_422(monkeypatch, field, value):
    olt = _settings_setup(monkeypatch)
    body = OltSettingsUpdate.model_construct(
        _fields_set={field}, **{field: value})
    user = SimpleNamespace(id=1, role="superadmin")
    with pytest.raises(ValidationAppError):
        await olt_service.update_olt_settings(_SettingsDb(), 3, body, user)
    assert olt.settings == {}


async def test_update_olt_settings_sah_dikanonikkan(monkeypatch):
    olt = _settings_setup(monkeypatch)
    body = OltSettingsUpdate.model_construct(
        _fields_set={"signal_warn_dbm", "ntp_servers", "max_igmp_channels"},
        signal_warn_dbm=-28, ntp_servers=[" pool.ntp.org ", "pool.ntp.org"],
        max_igmp_channels="64")
    user = SimpleNamespace(id=1, role="superadmin")
    out = await olt_service.update_olt_settings(_SettingsDb(), 3, body, user)
    assert out.signal_warn_dbm == -28.0
    assert out.ntp_servers == ["pool.ntp.org"]
    assert out.max_igmp_channels == 64


def _advanced_setup(monkeypatch):
    async def fake_lock(_db, _key):
        return None

    async def fake_current(_db):
        return dict(olt_service.ADVANCED_DEFAULTS)

    monkeypatch.setattr(olt_service.setting_repo, "lock_setting", fake_lock)
    monkeypatch.setattr(olt_service, "get_advanced_settings", fake_current)
    monkeypatch.setattr(olt_service, "log_activity", _noop_log)


@pytest.mark.parametrize("field,value", [
    ("polling_status_seconds", 999999),
    ("polling_status_seconds", True),
    ("polling_status_seconds", "abc"),
    ("polling_status_seconds", None),
    ("auto_save_config_enabled", "false"),
    ("traffic_sample_minutes", 0),
])
async def test_update_advanced_rusak_422(monkeypatch, field, value):
    _advanced_setup(monkeypatch)
    body = AdvancedSettingsUpdate.model_construct(
        _fields_set={field}, **{field: value})
    user = SimpleNamespace(id=1, role="superadmin")
    with pytest.raises(ValidationAppError):
        await olt_service.update_advanced_settings(
            _SettingsDb(), body, user)


async def test_update_advanced_digit_dikanonikkan(monkeypatch):
    _advanced_setup(monkeypatch)
    body = AdvancedSettingsUpdate.model_construct(
        _fields_set={"polling_status_seconds"},
        polling_status_seconds="120")
    user = SimpleNamespace(id=1, role="superadmin")
    out = await olt_service.update_advanced_settings(
        _SettingsDb(), body, user)
    assert out.polling_status_seconds == 120


# --- A139-11: TR-069 --------------------------------------------------------------

def _profile_obj():
    return SimpleNamespace(
        name="ACS", acs_url="http://10.0.0.1:7547", username=None,
        password_enc=None, periodic_inform_interval=300, mgmt_vlan=None,
        mgmt_priority=2, vlan_mode="internet", is_active=True,
        is_default=False, description=None)


@pytest.mark.parametrize("body", [
    {"username": 123},
    {"password": True},
    {"password": 12345},
    {"vlan_mode": ""},
    {"vlan_mode": None},
    {"vlan_mode": 123},
    {"periodic_inform_interval": None},
    {"mgmt_priority": None},
])
def test_tr069_profile_partial_rusak_422(body):
    with pytest.raises(ValidationAppError):
        tr069_service._apply_profile_fields(
            _profile_obj(), dict(body), partial=True)


def test_tr069_profile_create_vlan_mode_none_422():
    body = {"name": "ACS", "acs_url": "http://10.0.0.1:7547",
            "vlan_mode": None}
    with pytest.raises(ValidationAppError):
        tr069_service._apply_profile_fields(
            _profile_obj(), body, partial=False)


async def test_tr069_settings_kunci_asing_422(monkeypatch):
    async def fake_lock(_db, _key):
        return None

    async def fake_get(_db):
        return dict(tr069_service.DEFAULTS)

    async def fake_upsert(*_a, **_k):
        return None

    monkeypatch.setattr(tr069_service.setting_repo, "lock_setting", fake_lock)
    monkeypatch.setattr(tr069_service, "get_settings", fake_get)
    monkeypatch.setattr(tr069_service.setting_repo, "upsert_setting",
                        fake_upsert)
    user = SimpleNamespace(id=1, role="superadmin")
    with pytest.raises(ValidationAppError):
        await tr069_service.update_settings(
            _SettingsDb(), {"enabeld": False}, user)


async def test_tr069_create_profile_kunci_asing_422():
    user = SimpleNamespace(id=1, role="superadmin")
    body = {"name": "ACS", "acs_url": "http://10.0.0.1:7547",
            "bogus_key": 1}
    with pytest.raises(ValidationAppError):
        await tr069_service.create_profile(_NoDb(), body, user)


@pytest.mark.parametrize("payload", [
    {"section": "generic", "items": "abc"},
    {"section": "generic", "items": [123]},
    {"section": "generic", "items": {"path": "x"}},
    {"section": "port_forward",
     "fields": {"action": "bogus",
                "wan_path": "InternetGatewayDevice.WANDevice.1."
                            "WANConnectionDevice.1.WANPPPConnection.1"},
     "base_path": None},
])
def test_set_params_rusak_422(payload):
    payload.setdefault("fields", {})
    payload.setdefault("items", [])
    with pytest.raises(ValidationAppError):
        tr069_service._validate_set_params(payload)


@pytest.mark.parametrize("fields", [
    {"onu_mode": "bridging", "wan_mode": "pppoe",
     "pppoe_username": "u", "pppoe_password": "p"},
    {"onu_mode": "bridging", "wan_ip": "10.0.0.5"},
    {"onu_mode": "routing", "wan_mode": "dhcp",
     "pppoe_username": "u", "pppoe_password": "p"},
    {"onu_mode": "routing", "wan_mode": "pppoe",
     "pppoe_username": "u", "pppoe_password": "p",
     "gateway": "10.0.0.1"},
    {"onu_mode": "routing", "wan_mode": "static",
     "wan_ip": "10.0.0.5", "subnet_mask": "255.255.255.0",
     "gateway": "10.0.0.1", "pppoe_password": "p"},
    {"onu_mode": "routing", "wan_mode": "webpage", "dns": "8.8.8.8"},
])
def test_wan_mode_field_terisi_tidak_diterapkan_422(fields):
    with pytest.raises(ValidationAppError):
        tr069_service._validate_wan_mode_fields(dict(fields))


def test_wan_mode_bridging_webpage_sah():
    tr069_service._validate_wan_mode_fields(
        {"onu_mode": "bridging", "wan_mode": "webpage"})


# --- A139-12: VPN -----------------------------------------------------------------

@pytest.mark.parametrize("value", [
    {"port": None, "subnet": "10.198.198.0/24"},
    {"enabled": None, "subnet": "10.198.198.0/24"},
    {"server_host": 123, "subnet": "10.198.198.0/24"},
    {"subnet": 123},
    {"subnet": None},
])
def test_vpn_validate_settings_rusak_422(value):
    with pytest.raises(ValidationAppError):
        vpn_service.validate_settings(dict(value))


@pytest.mark.parametrize("routes", [[123], [None], [True], ["x" * 44]])
def test_vpn_routes_rusak_422(routes):
    with pytest.raises(ValidationAppError):
        vpn_service._validate_routes(routes)


async def test_vpn_update_settings_kunci_asing_422(monkeypatch):
    async def fake_get(_db, _model, _pk):
        return SimpleNamespace(id=1, role="superadmin", deleted_at=None)

    class _Db:
        async def get(self, model, pk):
            return await fake_get(self, model, pk)

        async def commit(self):
            pass

    user_id = 1
    with pytest.raises(ValidationAppError):
        await vpn_service.update_settings(_Db(), {"bogus": 1}, user_id)


class _TunnelDb:
    def __init__(self, tunnel):
        self._tunnel = tunnel
        self.bind = None

    async def get(self, _model, _pk):
        return self._tunnel

    async def flush(self):
        pass

    async def commit(self):
        pass

    async def rollback(self):
        pass


def _tunnel_setup(monkeypatch):
    tunnel = SimpleNamespace(
        id=4, username="mikrotik-1", password_enc=b"enc",
        routes=["192.168.9.0/24"], status="disconnected",
        tunnel_ip=None, client_ip=None, last_seen_at=None,
        cert_issued_at=None, bytes_in=None, bytes_out=None,
        created_at=None, updated_at=None)

    async def fake_run(*_a, **_k):
        return None

    async def fake_chap(_db):
        return []

    monkeypatch.setattr(vpn_service, "_run", fake_run)
    monkeypatch.setattr(vpn_service, "_sync_chap_secrets", fake_chap)
    monkeypatch.setattr(vpn_service, "log_activity", _noop_log)
    return tunnel


async def test_vpn_update_tunnel_routes_null_422(monkeypatch):
    tunnel = _tunnel_setup(monkeypatch)
    user = SimpleNamespace(id=1, role="superadmin")
    with pytest.raises(ValidationAppError):
        await vpn_service.update_tunnel(
            _TunnelDb(tunnel), 4, {"routes": None}, user)
    assert tunnel.routes == ["192.168.9.0/24"]


async def test_vpn_update_tunnel_password_kosong_422(monkeypatch):
    tunnel = _tunnel_setup(monkeypatch)
    user = SimpleNamespace(id=1, role="superadmin")
    with pytest.raises(ValidationAppError):
        await vpn_service.update_tunnel(
            _TunnelDb(tunnel), 4, {"password": ""}, user)


async def test_vpn_update_tunnel_kunci_asing_422(monkeypatch):
    tunnel = _tunnel_setup(monkeypatch)
    user = SimpleNamespace(id=1, role="superadmin")
    with pytest.raises(ValidationAppError):
        await vpn_service.update_tunnel(
            _TunnelDb(tunnel), 4, {"username": "baru"}, user)


# --- A139-13: auth ip bukan teks ---------------------------------------------------

class _LoginDb:
    async def scalar(self, *_a, **_k):
        return None

    async def commit(self):
        pass


async def test_login_ip_bukan_teks_tetap_401(monkeypatch):
    monkeypatch.setattr(auth_service, "log_activity", _noop_log)
    auth_service._fails.clear()
    with pytest.raises(UnauthorizedError):
        await auth_service.login(_LoginDb(), "budi", "x", ["1.2.3.4"])


# --- A139-14: aksi ONU ---------------------------------------------------------------

def _action_setup(monkeypatch):
    onu = SimpleNamespace(
        id=7, olt_id=3, pon_port_id=9, onu_index=11,
        serial_number="HWTC00000001", config_method="omci",
        config_state="success", service_vlan_ids=[],
        service_port_indices=[], wan_vlan=None, wan_remote_access=False,
        onu_type="ALL-ONT")
    pon = SimpleNamespace(id=9, slot=1, port=1)

    async def fake_onu_pon(_db, _onu_id, _user):
        return onu, pon

    monkeypatch.setattr(onu_action_service, "_onu_and_pon", fake_onu_pon)
    return onu, pon


async def test_run_action_body_bukan_dict_422(monkeypatch):
    _action_setup(monkeypatch)
    user = SimpleNamespace(id=1, role="superadmin")
    with pytest.raises(ValidationAppError):
        await onu_action_service.run_action(
            SimpleNamespace(), 7, "reboot", 123, user)


async def test_run_action_kind_bukan_teks_422(monkeypatch):
    _action_setup(monkeypatch)
    user = SimpleNamespace(id=1, role="superadmin")
    with pytest.raises(ValidationAppError):
        await onu_action_service.run_action(
            SimpleNamespace(), 7, ["reboot"], {"confirm": True}, user)


async def test_attached_vlans_gema_galat_pendek(monkeypatch):
    onu, _pon = _action_setup(monkeypatch)

    class _Db:
        async def get(self, _model, _pk):
            return SimpleNamespace(
                id=3, deleted_at=None, is_active=True, vendor="zte")

    async def fake_list_vlans(_db, _olt_id, _scope):
        return []

    monkeypatch.setattr(onu_action_service.onu_repo, "list_vlans",
                        fake_list_vlans)
    user = SimpleNamespace(id=1, role="superadmin")
    with pytest.raises(ValidationAppError) as excinfo:
        await onu_action_service.run_action(
            _Db(), 7, "attached-vlans",
            {"vlans": [9999] * 600, "confirm": True}, user)
    assert len(str(excinfo.value)) < 500


@pytest.mark.parametrize("body", [
    {"onu_mode": "bridging", "wan_mode": "pppoe",
     "pppoe_username": "u", "pppoe_password": "p", "wan_vlan": 100},
    {"onu_mode": "routing", "wan_mode": "dhcp", "wan_ip": "10.0.0.5",
     "wan_vlan": 100},
    {"onu_mode": "routing", "wan_mode": "pppoe",
     "pppoe_username": "u", "pppoe_password": "p",
     "gateway": "10.0.0.1", "wan_vlan": 100},
    {"onu_mode": "routing", "wan_mode": "static",
     "wan_ip": "10.0.0.5", "subnet_mask": "255.255.255.0",
     "gateway": "10.0.0.1", "pppoe_password": "p", "wan_vlan": 100},
    {"onu_mode": "routing", "wan_mode": "webpage", "dns": "8.8.8.8",
     "wan_vlan": 100},
])
def test_prepare_onu_mode_field_terisi_tidak_diterapkan_422(body):
    onu = SimpleNamespace(wan_vlan=100)
    with pytest.raises(ValidationAppError):
        onu_action_service._prepare_onu_mode(onu, dict(body))


def test_prepare_onu_mode_bridging_webpage_sah():
    onu = SimpleNamespace(wan_vlan=100)
    payload = onu_action_service._prepare_onu_mode(
        onu, {"onu_mode": "bridging", "wan_mode": "webpage",
              "wan_vlan": 100, "pppoe_username": None,
              "wan_remote": False})
    assert payload["onu_mode"] == "bridging"


async def test_replace_sn_onu_type_bukan_teks_422(monkeypatch):
    _action_setup(monkeypatch)
    user = SimpleNamespace(id=1, role="superadmin")
    with pytest.raises(ValidationAppError):
        await onu_action_service.run_action(
            SimpleNamespace(), 7, "replace-sn",
            {"new_sn": "HWTC00000002", "onu_type_name": 123,
             "confirm": True}, user)


async def test_update_location_kunci_asing_422(monkeypatch):
    _action_setup(monkeypatch)

    async def fake_update(_db, _onu_id, _info, _user):
        return {"ok": True}

    monkeypatch.setattr(onu_service, "update_info_by_id", fake_update)
    user = SimpleNamespace(id=1, role="superadmin")
    with pytest.raises(ValidationAppError):
        await onu_action_service.update_location(
            SimpleNamespace(), 7, {"bogus": 1}, user)


async def test_update_location_body_bukan_dict_422(monkeypatch):
    _action_setup(monkeypatch)
    user = SimpleNamespace(id=1, role="superadmin")
    with pytest.raises(ValidationAppError):
        await onu_action_service.update_location(
            SimpleNamespace(), 7, 123, user)


# --- A139-15: edit info ONU ----------------------------------------------------------

class _InfoDb:
    bind = None

    def __init__(self, splitter=None):
        self._splitter = splitter
        self._scalar_calls = 0

    async def scalar(self, *_a, **_k):
        # Scalar pertama = kunci splitter; berikutnya (cek port
        # ganda) tidak menemukan ONU lain.
        self._scalar_calls += 1
        return self._splitter if self._scalar_calls == 1 else None

    async def commit(self):
        pass

    async def rollback(self):
        pass

    async def refresh(self, _obj):
        pass


def _info_onu():
    return SimpleNamespace(
        id=7, olt_id=3, pon_port_id=9, serial_number="HWTC00000001",
        customer_id="CUST1", customer_name="Budi", name=None,
        description=None, address=None, phone=None, contact=None,
        external_id=None, zone_id=None, splitter_id=5, splitter_port=3,
        latitude=None, longitude=None, onu_index=11)


def _info_body(**overrides):
    fields = set(overrides)
    return OnuInfoBody.model_construct(_fields_set=fields, **overrides)


def _info_setup(monkeypatch):
    monkeypatch.setattr(onu_service, "log_activity", _noop_log)

    async def fake_get(_db, _onu_id, _user):
        return {"ok": True}

    monkeypatch.setattr(onu_service, "get_onu_by_id", fake_get)


@pytest.mark.parametrize("overrides", [
    {"splitter_port": "abc"},
    {"splitter_port": True},
    {"splitter_port": 0},
    {"splitter_port": 1.5},
    {"customer_id": 123},
    {"customer_id": None},
    {"customer_id": "x" * 51},
    {"customer_name": 123},
    {"customer_name": "x" * 256},
    {"name": "x" * 101},
    {"address": "a\x00b"},
    {"external_id": "x" * 51},
])
async def test_update_info_rusak_422(monkeypatch, overrides):
    _info_setup(monkeypatch)
    onu = _info_onu()
    splitter = SimpleNamespace(
        id=5, olt_id=3, pon_port_id=9, zone_id=None, capacity=8)
    user = SimpleNamespace(id=1, role="superadmin")
    with pytest.raises(ValidationAppError):
        await onu_service._update_info_onu(
            _InfoDb(splitter), onu, _info_body(**overrides), user)


async def test_update_info_digit_dikanonikkan(monkeypatch):
    _info_setup(monkeypatch)
    onu = _info_onu()
    splitter = SimpleNamespace(
        id=5, olt_id=3, pon_port_id=9, zone_id=None, capacity=8)
    user = SimpleNamespace(id=1, role="superadmin")
    await onu_service._update_info_onu(
        _InfoDb(splitter), onu,
        _info_body(splitter_port="4", customer_name="  Budi  "), user)
    assert onu.splitter_port == 4
    assert isinstance(onu.splitter_port, int)
    assert onu.customer_name == "Budi"


# --- A139-16: filter bool + kata pencarian -------------------------------------------

def test_clean_search_term_bukan_teks_422():
    with pytest.raises(ValidationAppError):
        clean_search_term(123)


async def test_list_onu_types_active_only_bukan_bool_422():
    with pytest.raises(ValidationAppError):
        (await master_data_service.list_onu_types_page(_NoDb(), None, "false"))[0]


async def test_list_profiles_include_inactive_bukan_bool_422():
    user = SimpleNamespace(id=1, role="superadmin")
    with pytest.raises(ValidationAppError):
        (await speed_profile_service.list_profiles_page(
            _NoDb(), None, user, include_inactive="false"))[0]


async def test_list_vlans_include_inactive_bukan_bool_422():
    user = SimpleNamespace(id=1, role="superadmin")
    with pytest.raises(ValidationAppError):
        (await vlan_service.list_vlans_page(
            _NoDb(), None, user, include_inactive="false"))[0]
