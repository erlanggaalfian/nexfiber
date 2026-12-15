"""Putaran 282 A/B — sisa backend-needed frontend 281 dituntaskan.

A282-1: skema OnuDetail tidak membawa olt_is_active (hanya
olt_status beku + olt_last_sync_at), jadi Detail ONU tidak bisa
menggerbangi OLT nonaktif berpenjelasan di muka dan aksi berakhir
409 sesudah form diisi. Kini join _onu_rows membawa Olt.is_active
ke OnuDetail.olt_is_active (default True untuk tuple baris lama).

A282-2: jalur onu-mode OMCI dan TR-069 sama-sama mewajibkan
password PPPoE ketikan; role User (password tersimpan tidak
ditampilkan kepadanya) tidak bisa mengubah WAN VLAN saja tanpa
mengarang password baru. Kini password null = pertahankan
simpanan (username null = username tersimpan), 422 hanya bila
simpanan tidak ada/tidak terbaca. Password dipertahankan dinilai
pola token CLI di OMCI, tetapi di TR-069 cukup bisa dikirim ACS
(password warisan di luar pola yang hidup di perangkat tidak
dikunci).

B282-1: writeback onu-mode hanya menyimpan wan_ip_address dan
mgmt-ip hanya ip_address; subnet/gateway/DNS tidak disimpan,
jadi perubahan sekecil WAN VLAN pada ONU static menuntut trio
dikarang ulang dan DNS kosong menghapus DNS perangkat. Kini
lima kolom trio (migrasi e2130a000058) ditulis writeback OMCI,
writeback TR-069, sinkron CLI (kandidat ip-host kini 6-tuple
ber-trio tervalidasi parser), dan derive TR-069, ditampilkan di
OnuDetail untuk prefill modal, dan dikosongkan saat mode
terbukti bukan static.
"""

from datetime import timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select
from sqlalchemy.dialects import postgresql

from app.core import pppoe as pppoe_core
from app.core.security import decrypt_secret, encrypt_secret
from app.drivers.onu_report import parse_management_ip
from app.repositories import onu_repo
from app.schemas.onu import OnuDetail, OnuRow
from app.services import onu_action_service, onu_service, sync_service, tr069_service


def _sql(stmt) -> str:
    return str(stmt.compile(dialect=postgresql.dialect()))


# --- A282-1: olt_is_active di Detail ONU -------------------------------------


def test_a282_1_onu_detail_schema_olt_is_active():
    field = OnuDetail.model_fields["olt_is_active"]
    assert field.default is True
    assert "bool" in str(field.annotation)


def test_a282_1_onu_rows_membawa_is_active_olt():
    detail_sql = _sql(onu_repo._onu_rows())
    list_sql = _sql(onu_repo._onu_rows(list_only=True))
    assert "olts.is_active" in detail_sql
    assert "olts.is_active" in list_sql


def _detail_onu(**over):
    onu = SimpleNamespace(
        id=1, serial_number="ZTEGC0000001", name=None,
        customer_name="Pelanggan", customer_id="C1", olt_id=3,
        onu_index=1, onu_type=None, status="online",
        config_state="success", admin_state="enabled",
        rx_power_dbm=-20.0, olt_rx_power_dbm=None, last_seen_at=None,
        last_down_at=None, last_down_reason=None, description=None,
        pppoe_password=None, pon_port_id=9, auth_type="sn", loid=None,
        match_state=None, bias_current_ma=None, last_sync_at=None,
        preset_id=None, preset_name=None, onu_type_id=None,
        registered_by_name=None, address=None, phone=None, contact=None,
        external_id=None, tx_power_dbm=None, temperature_c=None,
        voltage_v=None, distance_m=None, mac_address=None,
        ip_address=None, wan_ip_address=None, vlan_id=None,
        zone_id=None, splitter_id=None, splitter_port=None,
        download_speed_profile_id=None, upload_speed_profile_id=None,
        line_profile_id=None, srv_profile_id=None,
        software_version=None, hardware_version=None,
        onu_mode=None, wan_mode=None, mgmt_ip_mode=None,
        pppoe_username=None, latitude=None, longitude=None,
        registered_at=None, port_configs=None,
        wan_subnet_mask=None, wan_gateway=None, wan_dns=None,
        mgmt_subnet_mask=None, mgmt_gateway=None)
    for key, value in over.items():
        setattr(onu, key, value)
    return onu


def _detail_row(olt_is_active):
    return (_detail_onu(), "OLT WNG", 1, 1, None, None, None, None,
            None, None, None, None, None, "online", None, None,
            olt_is_active)


def test_a282_1_row_detail_membawa_olt_is_active_false():
    detail = OnuDetail(**onu_service._row(*_detail_row(False)))
    assert detail.olt_is_active is False


def test_a282_1_row_detail_olt_is_active_true_dan_default_lama():
    assert OnuDetail(**onu_service._row(*_detail_row(True))).olt_is_active is True
    # Tuple baris lama tanpa kolom is_active: default True, bukan galat.
    old_row = _detail_row(True)[:-1]
    assert OnuDetail(**onu_service._row(*old_row)).olt_is_active is True


# --- A282-2: pertahankan-kredensial PPPoE ------------------------------------


def test_a282_2_resolve_pertahankan_simpanan():
    user, password, kept = pppoe_core.resolve_pppoe_credentials(
        None, None, "pelanggan@isp", "rahasia1",
        enforce_password_pattern=True)
    assert (user, password, kept) == ("pelanggan@isp", "rahasia1", True)


def test_a282_2_resolve_username_baru_password_simpanan():
    user, password, kept = pppoe_core.resolve_pppoe_credentials(
        "baru@isp", None, "lama@isp", "rahasia1",
        enforce_password_pattern=True)
    assert (user, password, kept) == ("baru@isp", "rahasia1", True)


def test_a282_2_resolve_tanpa_simpanan_ditolak():
    with pytest.raises(ValueError, match="no stored password"):
        pppoe_core.resolve_pppoe_credentials(
            "pelanggan@isp", None, "pelanggan@isp", None,
            enforce_password_pattern=True)


def test_a282_2_resolve_password_kosong_bukan_pertahankan():
    with pytest.raises(ValueError):
        pppoe_core.resolve_pppoe_credentials(
            "pelanggan@isp", "", "pelanggan@isp", "rahasia1",
            enforce_password_pattern=True)


def test_a282_2_resolve_warisan_di_luar_pola_hanya_acs():
    # Password warisan ber-spasi: OMCI menolak (token CLI),
    # TR-069 menerima (sudah hidup di perangkat lewat ACS).
    with pytest.raises(ValueError):
        pppoe_core.resolve_pppoe_credentials(
            "pelanggan@isp", None, "pelanggan@isp", "ada spasi",
            enforce_password_pattern=True)
    _user, password, kept = pppoe_core.resolve_pppoe_credentials(
        "pelanggan@isp", None, "pelanggan@isp", "ada spasi",
        enforce_password_pattern=False)
    assert password == "ada spasi" and kept is True


def test_a282_2_resolve_password_ketikan_tetap_pola_penuh():
    with pytest.raises(ValueError):
        pppoe_core.resolve_pppoe_credentials(
            "pelanggan@isp", "ada spasi", "pelanggan@isp", "rahasia1",
            enforce_password_pattern=False)


def _mode_onu(**over):
    onu = SimpleNamespace(
        wan_vlan=100, wan_remote_access=False,
        pppoe_username="pelanggan@isp",
        pppoe_password_enc=encrypt_secret("rahasia1"))
    for key, value in over.items():
        setattr(onu, key, value)
    return onu


def test_a282_2_prepare_omci_password_null_memakai_simpanan():
    payload = onu_action_service._prepare_onu_mode(_mode_onu(), {
        "onu_mode": "routing", "wan_mode": "pppoe", "wan_vlan": 200,
        "pppoe_username": "pelanggan@isp", "pppoe_password": None,
        "wan_remote": False})
    assert payload["pppoe_password"] == "rahasia1"
    assert payload["pppoe_username"] == "pelanggan@isp"
    assert payload["wan_vlan"] == 200


def test_a282_2_prepare_omci_username_null_memakai_simpanan():
    payload = onu_action_service._prepare_onu_mode(_mode_onu(), {
        "onu_mode": "routing", "wan_mode": "pppoe", "wan_vlan": 200,
        "pppoe_username": None, "pppoe_password": None,
        "wan_remote": False})
    assert payload["pppoe_username"] == "pelanggan@isp"


def test_a282_2_prepare_omci_tanpa_simpanan_422():
    with pytest.raises(Exception) as excinfo:
        onu_action_service._prepare_onu_mode(
            _mode_onu(pppoe_password_enc=None), {
                "onu_mode": "routing", "wan_mode": "pppoe",
                "wan_vlan": 200, "pppoe_username": "pelanggan@isp",
                "pppoe_password": None, "wan_remote": False})
    assert "no stored password" in str(excinfo.value)


def test_a282_2_prepare_omci_simpanan_rusak_422():
    with pytest.raises(Exception) as excinfo:
        onu_action_service._prepare_onu_mode(
            _mode_onu(pppoe_password_enc=b"bukan-ciphertext"), {
                "onu_mode": "routing", "wan_mode": "pppoe",
                "wan_vlan": 200, "pppoe_username": "pelanggan@isp",
                "pppoe_password": None, "wan_remote": False})
    assert "cannot be read" in str(excinfo.value)


def test_a282_2_validate_wan_mode_tr069_kept_warisan_lolos():
    fields = {"onu_mode": "routing", "wan_mode": "pppoe",
              "pppoe_username": "pelanggan@isp",
              "pppoe_password": "ada spasi"}
    # Tanpa penanda kept: pola penuh menolak.
    with pytest.raises(Exception):
        tr069_service._validate_wan_mode_fields(dict(fields))
    # Dengan penanda kept: password ACS yang hidup diterima.
    assert tr069_service._validate_wan_mode_fields(
        dict(fields), pppoe_password_kept=True) is None


def test_a282_2_kolom_kredensial_dimuat_jalur_aksi():
    # Prepare/enqueue membaca pasangan tersimpan sebelum kunci
    # baris: kolomnya wajib ada di load_only kedua jalur.
    assert onu_repo.Onu.pppoe_password_enc in onu_repo._ACTION_ONU_COLUMNS
    assert onu_repo.Onu.pppoe_username in onu_repo._ACTION_ONU_COLUMNS
    assert onu_repo.Onu.pppoe_password_enc in onu_repo._TR069_ONU_COLUMNS


# --- B282-1: trio statis tersimpan dan tampil ---------------------------------


def test_b282_1_onu_detail_schema_trio():
    for field in ("wan_subnet_mask", "wan_gateway", "wan_dns",
                  "mgmt_subnet_mask", "mgmt_gateway"):
        assert field in OnuDetail.model_fields
        assert OnuDetail.model_fields[field].default is None


def test_b282_1_model_dan_migrasi_trio():
    from app.models.onu import Onu

    for column in ("wan_subnet_mask", "wan_gateway", "wan_dns",
                   "mgmt_subnet_mask", "mgmt_gateway"):
        assert column in Onu.__table__.columns
    import pathlib

    migration = pathlib.Path(
        "alembic/versions/e2130a000058_round282_static_trio.py")
    text = migration.read_text()
    assert 'down_revision: Union[str, None] = "e2130a000057"' in text
    for column in ("wan_subnet_mask", "wan_gateway", "wan_dns",
                   "mgmt_subnet_mask", "mgmt_gateway"):
        assert column in text


def _wan_onu(**over):
    onu = SimpleNamespace(
        onu_mode="routing", wan_mode="pppoe", wan_vlan=15,
        wan_remote_access=False, pppoe_username="pelanggan@isp",
        pppoe_password_enc="ciphertext-lama",
        wan_ip_address="172.29.97.35", wan_subnet_mask=None,
        wan_gateway=None, wan_dns=None)
    for key, value in over.items():
        setattr(onu, key, value)
    return onu


def test_b282_1_writeback_static_menyimpan_trio_dan_dns():
    onu = _wan_onu()
    onu_action_service._apply_onu_mode_writeback(onu, {
        "onu_mode": "routing", "wan_mode": "static", "wan_vlan": 15,
        "wan_ip": "172.29.97.50", "subnet_mask": "255.255.255.0",
        "gateway": "172.29.97.1", "dns": "8.8.8.8",
        "wan_remote": False})
    assert onu.wan_subnet_mask == "255.255.255.0"
    assert onu.wan_gateway == "172.29.97.1"
    assert onu.wan_dns == "8.8.8.8"


def test_b282_1_writeback_static_tanpa_dns_mengosongkan_dns():
    onu = _wan_onu(wan_mode="static", wan_dns="1.1.1.1")
    onu_action_service._apply_onu_mode_writeback(onu, {
        "onu_mode": "routing", "wan_mode": "static", "wan_vlan": 15,
        "wan_ip": "172.29.97.50", "subnet_mask": "255.255.255.0",
        "gateway": "172.29.97.1", "wan_remote": False})
    assert onu.wan_dns is None


@pytest.mark.parametrize("body", [
    {"onu_mode": "routing", "wan_mode": "dhcp", "wan_vlan": 15,
     "wan_remote": False},
    {"onu_mode": "routing", "wan_mode": "webpage", "wan_vlan": 15,
     "wan_remote": False},
    {"onu_mode": "bridging", "wan_vlan": 15, "wan_remote": False},
])
def test_b282_1_writeback_bukan_static_mengosongkan_trio(body):
    onu = _wan_onu(wan_mode="static", wan_subnet_mask="255.255.255.0",
                   wan_gateway="172.29.97.1", wan_dns="8.8.8.8")
    onu_action_service._apply_onu_mode_writeback(onu, body)
    assert onu.wan_subnet_mask is None
    assert onu.wan_gateway is None
    assert onu.wan_dns is None


def test_b282_1_writeback_mgmt_static_menyimpan_trio():
    onu = SimpleNamespace(
        mgmt_ip_mode="dhcp", ip_address=None, service_vlan_ids=[],
        config_method="omci", tr069_profile_id=None,
        genieacs_device_id=None, wan_remote_access=False,
        mgmt_subnet_mask=None, mgmt_gateway=None)
    onu_action_service._apply_mgmt_ip_writeback(onu, {
        "mode": "static", "ip": "10.111.199.10",
        "netmask": "255.255.255.0", "gateway": "10.111.199.1",
        "_mgmt_vlan_number": 100, "wan_remote": False}, {100})
    assert onu.mgmt_subnet_mask == "255.255.255.0"
    assert onu.mgmt_gateway == "10.111.199.1"


@pytest.mark.parametrize("mode", ["dhcp", "inactive"])
def test_b282_1_writeback_mgmt_bukan_static_mengosongkan_trio(mode):
    onu = SimpleNamespace(
        mgmt_ip_mode="static", ip_address="10.111.199.10",
        service_vlan_ids=[100], config_method="omci",
        tr069_profile_id=None, genieacs_device_id=None,
        wan_remote_access=False, mgmt_subnet_mask="255.255.255.0",
        mgmt_gateway="10.111.199.1")
    onu_action_service._apply_mgmt_ip_writeback(onu, {
        "mode": mode, "_mgmt_vlan_number": 100,
        "wan_remote": False}, {100})
    assert onu.mgmt_subnet_mask is None
    assert onu.mgmt_gateway is None


_RUNNING_STATIC = """pon-onu-mng gpon-onu_1/2/3:22
  gemport 1 flow 1
  gemport 2 flow 2
  flow 1 pri 1 vlan 200
  flow 2 pri 2 vlan 100
  ip-host 1 ip 172.29.97.50 mask 255.255.255.0 gateway 172.29.97.1 primary-dns 8.8.8.8
  ip-host 2 dhcp-enable enable
"""


def test_b282_1_parse_management_ip_membawa_trio():
    rows = parse_management_ip(_RUNNING_STATIC)
    assert rows is not None
    by_vlan = {row[0]: row for row in rows}
    assert by_vlan[200] == (200, "static", "172.29.97.50",
                            "255.255.255.0", "172.29.97.1", "8.8.8.8")
    assert by_vlan[100] == (100, "dhcp", None, None, None, None)


def test_b282_1_candidate_static_trio_validasi_kesatuan():
    assert sync_service._candidate_static_trio(
        (200, "static", "172.29.97.50", "255.255.255.0",
         "172.29.97.1", "8.8.8.8")) == ("255.255.255.0", "172.29.97.1", "8.8.8.8")
    # Gateway di luar subnet: trio mustahil tidak disimpan.
    assert sync_service._candidate_static_trio(
        (200, "static", "172.29.97.50", "255.255.255.0",
         "10.0.0.1", None)) is None
    # Bentuk lama 3-tuple dan mode dhcp: tidak ada trio.
    assert sync_service._candidate_static_trio(
        (200, "static", "172.29.97.50")) is None
    assert sync_service._candidate_static_trio(
        (100, "dhcp", None, None, None, None)) is None
    # DNS tidak sah menjadi None tanpa membatalkan trio.
    assert sync_service._candidate_static_trio(
        (200, "static", "172.29.97.50", "255.255.255.0",
         "172.29.97.1", "bukan-ip")) == ("255.255.255.0", "172.29.97.1", None)


def _v(value):
    return {"_value": value}


def _static_device():
    wcd = {
        "1": {"WANIPConnection": {"1": {
            "Name": _v("1_TR069_R_VID_100"),
            "Enable": _v(True),
            "ConnectionStatus": _v("Connected"),
            "ConnectionType": _v("IP_Routed"),
            "AddressingType": _v("Static"),
            "ExternalIPAddress": _v("10.111.199.10"),
            "SubnetMask": _v("255.255.255.0"),
            "DefaultGateway": _v("10.111.199.1"),
            "VLANID": _v(100),
        }}},
        "2": {"WANIPConnection": {"1": {
            "Name": _v("2_INTERNET_R_VID_200"),
            "Enable": _v(True),
            "ConnectionStatus": _v("Connected"),
            "ConnectionType": _v("IP_Routed"),
            "AddressingType": _v("Static"),
            "ExternalIPAddress": _v("172.29.97.50"),
            "SubnetMask": _v("255.255.255.0"),
            "DefaultGateway": _v("172.29.97.1"),
            "DNSServers": _v("8.8.8.8,1.1.1.1"),
            "VLANID": _v(200),
        }}},
    }
    return {"InternetGatewayDevice": {
        "WANDevice": {"1": {"WANConnectionDevice": wcd}}}}


def test_b282_1_derive_tr069_membawa_trio_wan_dan_mgmt():
    derived = tr069_service._derive_from_device(_static_device())
    assert derived["wan_mode"] == "static"
    assert derived["wan_subnet_mask"] == "255.255.255.0"
    assert derived["wan_gateway"] == "172.29.97.1"
    assert derived["wan_dns"] == "8.8.8.8"
    assert derived["mgmt_subnet_mask"] == "255.255.255.0"
    assert derived["mgmt_gateway"] == "10.111.199.1"


def test_b282_1_apply_derived_trio_dan_pengosongan():
    onu = SimpleNamespace(
        onu_mode=None, wan_mode=None, pppoe_username=None,
        pppoe_password_enc=None, wan_ip_address=None, wan_vlan=None,
        ip_address=None, mgmt_ip_mode=None, wan_subnet_mask=None,
        wan_gateway=None, wan_dns=None, mgmt_subnet_mask=None,
        mgmt_gateway=None)
    derived = tr069_service._derive_from_device(_static_device())
    assert tr069_service.apply_derived_wan(onu, derived) is True
    assert onu.wan_gateway == "172.29.97.1"
    assert onu.mgmt_gateway == "10.111.199.1"
    # Mode terbukti bukan static mengosongkan trio WAN.
    assert tr069_service.apply_derived_wan(
        onu, {"wan_mode": "dhcp"}) is True
    assert onu.wan_subnet_mask is None
    assert onu.wan_dns is None
    assert onu.mgmt_gateway == "10.111.199.1"
    # Mgmt dhcp mengosongkan trio mgmt. Sejak putaran 391 mode
    # manajemen milik OMCI: yang mengosongkan trio adalah mode
    # dhcp pada baris (tulis balik job/sinkron CLI), bukan
    # AddressingType ACS yang menimpa mode dikenal.
    onu.mgmt_ip_mode = "dhcp"
    assert tr069_service.apply_derived_wan(
        onu, {"mgmt_ip_mode": "dhcp"}) is True
    assert onu.mgmt_subnet_mask is None


def test_b282_1_detail_row_membawa_trio_tersimpan():
    detail = OnuDetail(**onu_service._row(*_detail_row(True)))
    assert detail.wan_subnet_mask is None
    row = list(_detail_row(True))
    row[0] = _detail_onu(wan_subnet_mask="255.255.255.0",
                         wan_gateway="172.29.97.1", wan_dns="8.8.8.8",
                         mgmt_subnet_mask="255.255.255.0",
                         mgmt_gateway="10.111.199.1")
    detail = OnuDetail(**onu_service._row(*row))
    assert detail.wan_gateway == "172.29.97.1"
    assert detail.mgmt_gateway == "10.111.199.1"


# --- Pin tiga bug 2026-12-02 --------------------------------------------------


def test_pin_status_perhatian_enum_sah():
    from typing import get_args

    from app.models.onu import OnuStatus as DbOnuStatus
    from app.schemas.onu import OnuStatus

    assert set(get_args(OnuStatus)) == set(DbOnuStatus.enums)
    assert set(onu_repo.ATTENTION_DOWN_STATUSES) <= set(DbOnuStatus.enums)


def test_pin_rx_power_angka_bukan_string():
    field = OnuRow.model_fields["rx_power_dbm"]
    assert "float" in str(field.annotation)


def test_pin_date_bin_timedelta():
    from app.models.onu import OnuSignalHistory
    from app.services import graph_data_service as gds

    assert isinstance(gds.ROLLUP_BUCKET, timedelta)
    assert isinstance(gds.COARSE_BUCKET, timedelta)
    stmt = select(func.date_bin(
        gds.ROLLUP_BUCKET, OnuSignalHistory.sampled_at, gds.EPOCH))
    compiled = stmt.compile(dialect=postgresql.dialect())
    assert gds.ROLLUP_BUCKET in compiled.params.values()
