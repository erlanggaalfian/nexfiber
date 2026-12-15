"""Putaran 290 backend A/B.

A290-1: aksi eth-port tanpa dhcp memasang dhcp-ip no-ctrl ke
perangkat (bawaan "none" pada builder yang selalu mengirim
dhcp-ip). A290-2: aksi wifi-port tanpa auth_mode memilih
wpa2-psk diam-diam. A290-3: dhcp WiFi selain "none" sukses
tanpa pernah dikirim ke perangkat. A290-4: Mode ONU tanpa
pilihan akses jarak jauh mematikan akses jarak jauh WAN
diam-diam. A290-5: IP manajemen dhcp/static tanpa wan_remote
mematikan akses jarak jauh manajemen diam-diam. Kelimanya
pola A288-1..3 pada field yang belum ditutup: field absen
diperlakukan sebagai perintah keadaan-penuh, bukan 422.

A290-6: koherensi ubah tipe VLAN tidak mencakup VLAN
manajemen terpasang ONU dan rujukan port_configs. A290-7:
field nat Mode ONU OMCI diterima tetapi diabaikan (PPPoE
selalu nat enable). A290-8: item generik TR-069 tanpa value
mengosongkan parameter teks diam-diam. A290-9: PUT olt-access
dengan body {} mencabut semua akses. A290-10: rincian hapus
ONU tanpa reason tidak masuk log aktivitas.

B290-1: balapan duplikat splitter auto-provision tanpa code
dan tanpa zone: kunci identitas advisory kosong dan tidak
ada indeks unik ember itu, sehingga dua sinkron bersamaan
membuat dua baris master untuk satu ODP fisik.

B290-2: validasi egress VLAN aksi ONU membayar dua probe
skalar per VLAN (sampai 32 VLAN) padahal bentuk batch
egress_proven_numbers sudah ada sejak putaran 283.

B290-3: daftar ONU detail splitter tanpa tiebreaker id:
serial hanya unik per OLT, jadi urutan baris seri tidak
stabil.
"""

from types import SimpleNamespace

import pytest
from sqlalchemy.dialects import postgresql

from app.core.exceptions import ConflictError, ValidationAppError
from app.models.splitter import Splitter
from app.repositories import master_data_repo
from app.schemas.tr069 import Tr069GenericItem
from app.schemas.user import OltAccessIds
from app.services import master_data_service as mds
from app.services import onu_action_service as oas
from app.services import onu_service
from app.services import tr069_service
from app.services import vlan_service


def _onu_pon():
    onu = SimpleNamespace(
        id=7, olt_id=1, pon_port_id=3, onu_index=5,
        serial_number="ZTEG12345678", config_state="success",
        config_method="omci", external_id="EXT-1")
    pon = SimpleNamespace(id=3, slot=1, port=2)
    return onu, pon


# --- A290-1: dhcp eth-port wajib eksplisit -----------------------------------

@pytest.mark.parametrize("body", [
    {"port": 1, "enabled": True, "mode": "access", "vlan_id": 100},
    {"port": 1, "enabled": True, "mode": "access", "vlan_id": 100,
     "dhcp": None},
])
def test_eth_port_tanpa_dhcp_ditolak(body):
    onu, pon = _onu_pon()
    with pytest.raises(ValidationAppError, match="dhcp is required"):
        oas._build_commands("eth-port", onu, pon, body)


def test_eth_port_dhcp_eksplisit_tetap_membangun():
    onu, pon = _onu_pon()
    commands = oas._build_commands(
        "eth-port", onu, pon,
        {"port": 1, "enabled": True, "mode": "access", "vlan_id": 100,
         "dhcp": "isp"})
    assert any("dhcp-ip ethuni" in c and "from-internet" in c
               for c in commands)


# --- A290-2: auth_mode wifi-port wajib eksplisit ------------------------------

@pytest.mark.parametrize("body", [
    {"port": 1, "enabled": True, "mode": "access", "vlan_id": 100,
     "ssid": "Rumah", "password": "sandi12345"},
    {"port": 1, "enabled": True, "mode": "access", "vlan_id": 100,
     "ssid": "Rumah", "password": "sandi12345", "auth_mode": None},
])
def test_wifi_port_tanpa_auth_mode_ditolak(body):
    onu, pon = _onu_pon()
    with pytest.raises(ValidationAppError, match="auth_mode is required"):
        oas._build_commands("wifi-port", onu, pon, body)


def test_wifi_port_auth_auto_tetap_membangun():
    onu, pon = _onu_pon()
    commands = oas._build_commands(
        "wifi-port", onu, pon,
        {"port": 1, "enabled": True, "mode": "access", "vlan_id": 100,
         "ssid": "Rumah", "password": "sandi12345", "auth_mode": "auto"})
    assert any("wpa-wpa2-psk" in c for c in commands)


# --- A290-3: dhcp WiFi selain none ditolak jujur ------------------------------

def test_wifi_port_dhcp_tidak_diterapkan_ditolak():
    onu, pon = _onu_pon()
    with pytest.raises(ValidationAppError, match="WiFi DHCP"):
        oas._build_commands(
            "wifi-port", onu, pon,
            {"port": 1, "enabled": True, "mode": "access",
             "vlan_id": 100, "ssid": "Rumah",
             "password": "sandi12345", "auth_mode": "wpa2",
             "dhcp": "forbidden"})


# --- A290-4: pilihan akses jarak jauh WAN wajib eksplisit ---------------------

@pytest.mark.parametrize("body", [
    {},
    {"wan_remote_access": None},
    {"wan_remote": None},
    {"wan_remote_access": "", "wan_remote": None},
])
def test_wan_remote_tanpa_pilihan_ditolak(body):
    with pytest.raises(ValidationAppError,
                       match="wan_remote_access is required"):
        oas._parse_wan_remote(body)


def test_wan_remote_pilihan_eksplisit_tetap_dinilai():
    assert oas._parse_wan_remote({"wan_remote": False}) is False
    assert oas._parse_wan_remote({"wan_remote": True}) is True
    assert oas._parse_wan_remote({"wan_remote_access": "disabled"}) is False
    assert oas._parse_wan_remote({"wan_remote_access": "any"}) is True


def test_prepare_onu_mode_tanpa_pilihan_remote_ditolak():
    onu = SimpleNamespace(wan_vlan=100)
    with pytest.raises(ValidationAppError,
                       match="wan_remote_access is required"):
        oas._prepare_onu_mode(
            onu, {"onu_mode": "bridging", "wan_vlan": 200})


# --- A290-5: wan_remote IP manajemen wajib eksplisit --------------------------

@pytest.mark.asyncio
@pytest.mark.parametrize("body", [
    {"mode": "dhcp", "vlan_id": 5},
    {"mode": "dhcp", "vlan_id": 5, "wan_remote": None},
    {"mode": "static", "vlan_id": 5, "ip": "10.0.0.5",
     "netmask": "255.255.255.0", "gateway": "10.0.0.1"},
])
async def test_mgmt_ip_aktif_tanpa_wan_remote_ditolak(body):
    onu = SimpleNamespace(id=1, olt_id=1, download_speed_profile_id=None)
    with pytest.raises(ValidationAppError, match="wan_remote is required"):
        await oas._prepare_mgmt_ip(None, onu, body)


@pytest.mark.asyncio
async def test_mgmt_ip_inactive_tanpa_wan_remote_tetap_sah():
    onu = SimpleNamespace(id=1, olt_id=1, download_speed_profile_id=None)
    prepared = await oas._prepare_mgmt_ip(None, onu, {"mode": "inactive"})
    assert prepared["mode"] == "inactive"


@pytest.mark.asyncio
async def test_mgmt_ip_dhcp_wan_remote_eksplisit_tetap_sah(monkeypatch):
    onu = SimpleNamespace(id=1, olt_id=1, download_speed_profile_id=None)

    class _Db:
        async def get(self, _model, _key):
            return SimpleNamespace(is_active=True, olt_id=None,
                                   type="management", vlan_id=100)

        async def execute(self, _stmt):
            # Gerbang VLAN empat kolom (putaran 594).
            row = SimpleNamespace(is_active=True, olt_id=None,
                                  type="management", vlan_id=100)
            return SimpleNamespace(first=lambda: row)

    async def _profile(_db, _olt_id):
        return "prof-mgmt"

    monkeypatch.setattr(oas, "_mgmt_tcont_profile_name", _profile)
    prepared = await oas._prepare_mgmt_ip(
        _Db(), onu, {"mode": "dhcp", "vlan_id": 5, "wan_remote": True})
    assert prepared["_mgmt_vlan_number"] == 100
    assert prepared["wan_remote"] is True


# --- B290-1: ember splitter tanpa code dan tanpa zone -------------------------

def test_kunci_identitas_splitter_tanpa_code_tanpa_zone():
    keys = mds._splitter_identity_keys(
        code=None, name="ODP Barat", zone_id=None, olt_id=3)
    assert keys, "ember code/zone kosong tidak boleh tanpa kunci"
    assert any("name_nz:3:" in key for key in keys)


def test_indeks_unik_splitter_nz_ada_di_model():
    names = {idx.name for idx in Splitter.__table__.indexes}
    assert "uq_splitter_nz_name" in names


class _NameDb:
    """execute mengembalikan nama splitter ember yang sama."""

    def __init__(self, names):
        self._names = names

    async def execute(self, _stmt):
        names = self._names
        return SimpleNamespace(
            scalars=lambda: SimpleNamespace(all=lambda: list(names)))


@pytest.mark.asyncio
async def test_cek_nama_splitter_tanpa_zone_bentrok_ditolak():
    with pytest.raises(ConflictError):
        await mds._check_splitter_name_unique(
            _NameDb(["ODP  Barat"]), None, "odp-barat", None,
            code=None, olt_id=3)


@pytest.mark.asyncio
async def test_cek_nama_splitter_berkode_tanpa_zone_tidak_dinilai_nama():
    # Ember berkode dinilai cek kode; nama sama bukan bentrok nama.
    await mds._check_splitter_name_unique(
        _NameDb(["ODP Barat"]), None, "odp-barat", None,
        code="WNG-01B0101", olt_id=3)


# --- B290-2: egress VLAN batch ------------------------------------------------

def _vlan(master_id, number, olt_id=1, uplink=None):
    return SimpleNamespace(id=master_id, vlan_id=number, olt_id=olt_id,
                           uplink_ports=uplink)


@pytest.mark.asyncio
async def test_require_vlans_egress_satu_bacaan_batch(monkeypatch):
    calls = []

    async def fake_proven(_db, _olt_id, candidates, **_kw):
        calls.append(dict(candidates))
        return {200}

    monkeypatch.setattr(onu_service, "egress_proven_numbers", fake_proven)
    rows = [_vlan(1, 100, olt_id=None), _vlan(2, 200), _vlan(3, 300)]
    with pytest.raises(ValidationAppError, match="VLAN 300"):
        await onu_service.require_vlans_egress(None, rows, 1)
    assert len(calls) == 1
    # Baris intrinsik (global) tidak masuk kandidat bukti.
    assert calls[0] == {2: 200, 3: 300}


@pytest.mark.asyncio
async def test_require_vlans_egress_kegagalan_pertama(monkeypatch):
    async def fake_proven(_db, _olt_id, _candidates, **_kw):
        return set()

    monkeypatch.setattr(onu_service, "egress_proven_numbers", fake_proven)
    rows = [_vlan(2, 200), _vlan(3, 300)]
    with pytest.raises(ValidationAppError, match="VLAN 200"):
        await onu_service.require_vlans_egress(None, rows, 1)


@pytest.mark.asyncio
async def test_require_vlans_egress_semua_terbukti_lolos(monkeypatch):
    async def fake_proven(_db, _olt_id, _candidates, **_kw):
        return {200, 300}

    monkeypatch.setattr(onu_service, "egress_proven_numbers", fake_proven)
    await onu_service.require_vlans_egress(
        None, [_vlan(2, 200), _vlan(3, 300)], 1)


# --- B290-3: tiebreaker id daftar ONU splitter --------------------------------

@pytest.mark.asyncio
async def test_splitter_onus_order_by_berakhir_id():
    captured = {}

    class _Db:
        async def execute(self, stmt):
            captured["stmt"] = stmt
            return []

    await master_data_repo.get_splitter_detail(_Db(), 9, None, None)
    compiled = str(captured["stmt"].compile(
        dialect=postgresql.dialect()))
    order = compiled.rsplit("ORDER BY", 1)[-1]
    assert "onus.splitter_port" in order
    assert "onus.serial_number" in order
    assert "onus.id" in order


# --- A290-6: koherensi ubah tipe VLAN -----------------------------------------

class _CoherenceDb:
    def __init__(self, scalar_value=0, execute_rows=()):
        self._scalar_value = scalar_value
        self._execute_rows = list(execute_rows)

    async def scalar(self, _stmt):
        return self._scalar_value

    async def execute(self, _stmt):
        rows = self._execute_rows.pop(0) if self._execute_rows else []
        return SimpleNamespace(all=lambda: list(rows))


@pytest.mark.asyncio
async def test_ubah_tipe_ke_management_port_configs_ditolak():
    vlan = SimpleNamespace(id=5, vlan_id=100, olt_id=1, type="internet")
    with pytest.raises(ConflictError, match="port configuration"):
        await vlan_service._ensure_type_change_coherent(
            _CoherenceDb(scalar_value=1), vlan, "management")


@pytest.mark.asyncio
async def test_ubah_tipe_dari_management_terpasang_ditolak():
    vlan = SimpleNamespace(id=5, vlan_id=100, olt_id=1, type="management")
    db = _CoherenceDb(execute_rows=[
        [SimpleNamespace(id=7, olt_id=1, service_vlan_ids=[100, 200])],
        [(100, 1, "management"), (200, 1, "internet")],
    ])
    with pytest.raises(ConflictError, match="installed management VLAN"):
        await vlan_service._ensure_type_change_coherent(db, vlan, "internet")


@pytest.mark.asyncio
async def test_ubah_tipe_dari_management_bukan_pilihan_terpasang_sah():
    # Kandidat terpilih ONU adalah 200 (urutan service-port,
    # sama-sama baris OLT), jadi 100 boleh berubah tipe.
    vlan = SimpleNamespace(id=5, vlan_id=100, olt_id=1, type="management")
    db = _CoherenceDb(execute_rows=[
        [SimpleNamespace(id=7, olt_id=1, service_vlan_ids=[200, 100])],
        [(100, 1, "management"), (200, 1, "management")],
    ])
    await vlan_service._ensure_type_change_coherent(db, vlan, "internet")


# --- A290-7: nat Mode ONU OMCI dinilai jujur ----------------------------------

def _mode_onu():
    return SimpleNamespace(wan_vlan=100, pppoe_username=None,
                           pppoe_password_enc=None)


def test_onu_mode_omci_nat_false_pppoe_ditolak():
    with pytest.raises(ValidationAppError,
                       match="NAT cannot be disabled via OMCI"):
        oas._prepare_onu_mode(_mode_onu(), {
            "onu_mode": "routing", "wan_mode": "pppoe", "wan_vlan": 200,
            "pppoe_username": "pelanggan@isp",
            "pppoe_password": "sandi123", "wan_remote": False,
            "nat": False})


def test_onu_mode_omci_nat_bukan_bool_ditolak():
    with pytest.raises(ValidationAppError, match="nat must be boolean"):
        oas._prepare_onu_mode(_mode_onu(), {
            "onu_mode": "routing", "wan_mode": "pppoe", "wan_vlan": 200,
            "pppoe_username": "pelanggan@isp",
            "pppoe_password": "sandi123", "wan_remote": False,
            "nat": "false"})


def test_onu_mode_omci_nat_true_pppoe_sah():
    payload = oas._prepare_onu_mode(_mode_onu(), {
        "onu_mode": "routing", "wan_mode": "pppoe", "wan_vlan": 200,
        "pppoe_username": "pelanggan@isp", "pppoe_password": "sandi123",
        "wan_remote": False, "nat": True})
    assert payload["wan_mode"] == "pppoe"


def test_onu_mode_omci_nat_mode_lain_ditolak():
    with pytest.raises(ValidationAppError, match="not used by this mode"):
        oas._prepare_onu_mode(_mode_onu(), {
            "onu_mode": "routing", "wan_mode": "dhcp", "wan_vlan": 200,
            "wan_remote": False, "nat": True})


# --- A290-8: value item generik TR-069 wajib hadir ----------------------------

def test_generic_item_tanpa_value_ditolak_skema():
    with pytest.raises(Exception):
        Tr069GenericItem(path="InternetGatewayDevice.DeviceInfo.SoftwareVersion")
    item = Tr069GenericItem(
        path="InternetGatewayDevice.DeviceInfo.SoftwareVersion", value="")
    assert item.value == ""


def test_generic_item_tanpa_value_ditolak_validator():
    with pytest.raises(ValidationAppError, match="is required"):
        tr069_service._validate_set_params({
            "section": "generic",
            "items": [{"path":
                       "InternetGatewayDevice.DeviceInfo.SoftwareVersion"}]})


# --- A290-9: body PUT olt-access wajib menyebut olt_ids -----------------------

def test_olt_access_tanpa_field_ditolak():
    with pytest.raises(Exception):
        OltAccessIds()
    assert OltAccessIds(olt_ids=[]).olt_ids == []


# --- A290-10: rincian hapus tanpa reason masuk log ----------------------------

@pytest.mark.asyncio
async def test_delete_details_tanpa_reason_masuk_log(monkeypatch):
    onu = SimpleNamespace(
        id=7, olt_id=1, onu_index=None, deleted_at=None,
        genieacs_device_id=None)
    pon = SimpleNamespace(slot=1, port=2)
    logs = []

    async def fake_load(_db, _job):
        return onu, pon

    async def fake_log(_db, **kwargs):
        logs.append(kwargs)

    monkeypatch.setattr(onu_service, "_load", fake_load)
    monkeypatch.setattr(onu_service, "log_activity", fake_log)

    class _Db:
        async def get(self, _model, _pk):
            return onu

        async def execute(self, _stmt):
            # Cek idempoten deleted_at saja (putaran 594).
            return SimpleNamespace(
                first=lambda: (onu.deleted_at,))

    job = SimpleNamespace(
        id=9, onu_id=7, created_by=1,
        payload={"reason": None, "details": "kabel drop putus"})
    result = await onu_service.delete_onu(_Db(), job, driver=None)
    assert result == {"raw_command": ""}
    reason_logs = [entry for entry in logs
                   if entry.get("action") == "onu.delete_reason"]
    assert len(reason_logs) == 1
    assert reason_logs[0]["after"]["details"] == "kabel drop putus"
