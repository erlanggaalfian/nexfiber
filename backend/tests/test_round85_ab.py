"""Putaran 85 (rotasi backend A API + B lapisan data).

- A1 Gerbang tipe angka skema request: field int/float on skema
  terstruktur (IdInt, PathId, SlotPort, SplitterPort, dan field int
  polos seperti speed_kbps/cli_port/eth_ports) sebelumnya memakai
  koersi longgar Pydantic: JSON true menjadi 1 (id menyamar sebagai
  baris 1), 5.0 menjadi 5, dan true on latitude menjadi 1.0.
  Putaran 82-83 menutup permukaan payload bebas dan filter
  pencarian; permukaan skema terstruktur ini belum. Kini bool dan
  float is rejected 422 for field int, bool is rejected for field
  float, lewat satu definisi StrictInt/StrictFloat di schemas/base
  (string angka bulat tetap diterima koersi biasa, sama seperti
  query string dan strict_int payload).
- A2 Body bebas aksi ONU: vlan_id/allowed_vlans eth-port dan
  wifi-port bertipe asing on mode yang is not memakainya
  (transparent/trunk/tag) sebelumnya diabaikan diam-diam; kini
  diValue strict-int 1..4094 sebelum builder, mode apa pun.
- A3 wan_remote bukan-bool ("true", 1) on mgmt-ip dan onu-mode
  sebelumnya diValue False diam-diam oleh `is True`; kini 422 di
  pintu enqueue.
"""

import pytest
from pydantic import ValidationError

from app.schemas.graph_data import GraphDeleteRequest
from app.schemas.master_data import OnuTypeCreate, SplitterCreate, ZoneCreate
from app.schemas.network_masters import VoipProfileIn
from app.schemas.olt import OltCreate, OltTestRequest, PonPortUpdate
from app.schemas.olt_settings import AdvancedSettingsUpdate, OltSettingsUpdate
from app.schemas.onu import AuthorizeBody, VlanBody
from app.schemas.speed_profile import SpeedProfileCreate
from app.schemas.tr069 import Tr069ActionBody, Tr069ProfileCreate
from app.schemas.user import OltAccessIds, UserCreate
from app.schemas.vlan import VlanCreate
from app.schemas.vpn import VpnSettingsUpdate
from app.services import onu_action_service as oas

FOREIGN_INTS = [True, 5.0, 1.5]


def _rejects(cls, **kwargs):
    with pytest.raises(ValidationError):
        cls(**kwargs)


# --- A1: IdInt dan field int polos menolak bool/float -------------------------


@pytest.mark.parametrize("value", FOREIGN_INTS)
def test_idint_bool_float_ditolak(value):
    _rejects(SpeedProfileCreate, name="x", direction="download",
             speed_kbps=1000, olt_id=value)
    _rejects(SpeedProfileCreate, name="x", direction="download",
             speed_kbps=1000, vlan_db_id=value)
    _rejects(UserCreate, username="u", full_name="U", password="x",
             role="user", admin_id=value)
    _rejects(GraphDeleteRequest, kinds=["traffic"],
             date_from="2026-01-01", date_to="2026-01-02", olt_id=value)
    _rejects(Tr069ActionBody, action="reboot", profile_id=value)
    _rejects(OltAccessIds, olt_ids=[value])


@pytest.mark.parametrize("value", FOREIGN_INTS)
def test_int_polos_bool_float_ditolak(value):
    _rejects(SpeedProfileCreate, name="x", direction="download",
             speed_kbps=value)
    _rejects(OnuTypeCreate, name="T", eth_ports=value)
    _rejects(OnuTypeCreate, name="T", wifi_ssids=value)
    _rejects(OnuTypeCreate, name="T", voip_ports=value)
    _rejects(VoipProfileIn, name="v", sip_port=value)
    _rejects(OltTestRequest, snmp_port=value)
    _rejects(PonPortUpdate, max_onus=value)
    _rejects(PonPortUpdate, range_m=value)
    _rejects(AdvancedSettingsUpdate, polling_status_seconds=value)
    _rejects(OltSettingsUpdate, cli_port=value)
    _rejects(OltSettingsUpdate, max_igmp_channels=value)
    _rejects(VlanCreate, vlan_id=value)
    _rejects(VlanCreate, vlan_id=100, gemport=value)
    _rejects(VlanCreate, vlan_id=100, user_vlan=value)
    _rejects(VpnSettingsUpdate, port=value)
    _rejects(Tr069ProfileCreate, name="p", acs_url="http://x",
             periodic_inform_interval=value)
    _rejects(Tr069ProfileCreate, name="p", acs_url="http://x",
             mgmt_vlan=value)
    _rejects(Tr069ActionBody, action="reboot", wlan_index=value)
    _rejects(Tr069ActionBody, action="reboot", index=value)
    _rejects(VlanBody, vlan_id=value)
    _rejects(AuthorizeBody, serial_number="ABCD1234", olt_id=value)


@pytest.mark.parametrize("value", FOREIGN_INTS)
def test_olt_create_int_ditolak(value):
    base = dict(name="O", host="10.0.0.1", model="C320")
    _rejects(OltCreate, **base, cli_port=value)
    _rejects(OltCreate, **base, snmp_port=value)
    _rejects(OltCreate, **base, pon_port_count=value)
    _rejects(OltCreate, **base, max_onu_per_port=value)
    _rejects(OltCreate, **base, owner_id=value)
    _rejects(OltCreate, **base, access_user_ids=[value])


@pytest.mark.parametrize("value", [True, False])
def test_float_bool_ditolak(value):
    _rejects(ZoneCreate, name="Z", latitude=value, longitude=1.0)
    _rejects(ZoneCreate, name="Z", latitude=1.0, longitude=value)
    _rejects(SplitterCreate, name="S", zone_id=1, insertion_loss_db=value)
    _rejects(OltSettingsUpdate, signal_warn_dbm=value)
    _rejects(OltSettingsUpdate, reject_below_dbm=value)
    _rejects(AuthorizeBody, serial_number="ABCD1234", olt_id=1,
             latitude=value, longitude=1.0)


def test_angka_sah_tetap_diterima():
    # Int sejati dan string angka (jalur query/form) tetap sah;
    # float menerima int sejati seperti sebelumnya.
    assert SpeedProfileCreate(name="x", direction="download",
                              speed_kbps=1000, olt_id=5).olt_id == 5
    assert SpeedProfileCreate(name="x", direction="download",
                              speed_kbps="1000", olt_id="5").olt_id == 5
    assert ZoneCreate(name="Z", latitude=-7, longitude=110.5).latitude == -7.0
    assert OltAccessIds(olt_ids=[1, 2]).olt_ids == [1, 2]


# --- A2: vlan_id/allowed_vlans body bebas dinilai di semua mode ---------------


class _Onu:
    onu_index = 3


class _Pon:
    slot = 1
    port = 2


@pytest.mark.parametrize("mode", ["transparent", "trunk", "lan", "hybrid"])
@pytest.mark.parametrize("vlan_id", [True, 1.5, "abc", 0, 4095, [100]])
def test_eth_vlan_id_asing_ditolak_semua_mode(mode, vlan_id):
    body = {"port": 1, "enabled": True, "mode": mode,
            "vlan_id": vlan_id, "dhcp": "none"}
    with pytest.raises(oas.ValidationError):
        oas._build_commands("eth-port", _Onu(), _Pon(), body)


@pytest.mark.parametrize("mode", ["transparent", "lan"])
@pytest.mark.parametrize("allowed", [True, "100", [True], [1.5], ["x"], [0]])
def test_eth_allowed_vlans_asing_ditolak(mode, allowed):
    body = {"port": 1, "enabled": True, "mode": mode, "vlan_id": 100,
            "allowed_vlans": allowed, "dhcp": "none"}
    with pytest.raises(oas.ValidationError):
        oas._build_commands("eth-port", _Onu(), _Pon(), body)


@pytest.mark.parametrize("vlan_id", [True, "abc", 5000])
def test_wifi_vlan_id_asing_ditolak_mode_trunk(vlan_id):
    body = {"port": 1, "enabled": True, "mode": "trunk",
            "vlan_id": vlan_id, "ssid": "S", "auth_mode": "wpa2",
            "password": "secret123", "dhcp": "none"}
    with pytest.raises(oas.ValidationError):
        oas._build_commands("wifi-port", _Onu(), _Pon(), body)


def test_eth_vlan_sah_tetap_jalan():
    body = {"port": 1, "enabled": True, "mode": "transparent",
            "vlan_id": None, "allowed_vlans": None, "dhcp": "none"}
    cmds = oas._build_commands("eth-port", _Onu(), _Pon(), body)
    assert any("transparent" in c for c in cmds)
    body = {"port": 1, "enabled": True, "mode": "lan", "vlan_id": 100,
            "dhcp": "none"}
    cmds = oas._build_commands("eth-port", _Onu(), _Pon(), body)
    assert any("vlan 100" in c for c in cmds)


# --- A3: wan_remote bukan-bool ditolak, bukan False diam-diam -----------------


@pytest.mark.parametrize("value", ["true", "yes", 1, 0, []])
def test_wan_remote_asing_onu_mode_ditolak(value):
    body = {"onu_mode": "bridging", "wan_vlan": 100, "wan_remote": value}
    with pytest.raises(oas.ValidationError):
        oas._prepare_onu_mode(_OnuModeTarget(), body)


class _OnuModeTarget:
    wan_vlan = 100


def test_wan_remote_bool_onu_mode_diterima():
    payload = oas._prepare_onu_mode(
        _OnuModeTarget(),
        {"onu_mode": "bridging", "wan_vlan": 100, "wan_remote": True})
    assert payload["wan_remote"] is True
    # Putaran 290: pilihan akses jarak jauh wajib eksplisit;
    # absen tidak lagi dinilai False diam-diam.
    with pytest.raises(oas.ValidationError, match="wan_remote_access is required"):
        oas._prepare_onu_mode(
            _OnuModeTarget(), {"onu_mode": "bridging", "wan_vlan": 100})


@pytest.mark.asyncio
@pytest.mark.parametrize("value", ["true", 1, []])
async def test_wan_remote_asing_mgmt_ip_ditolak(value):
    body = {"mode": "inactive", "wan_remote": value}
    with pytest.raises(oas.ValidationError):
        await oas._prepare_mgmt_ip(None, _OnuModeTarget(), body)
