"""Putaran 285 backend C/D: trio statis TR-069 terbukti absen.

D285-1: gateway/mask/DNS ACS yang dilaporkan kosong eksplisit
adalah bukti perangkat tidak memasangnya; derive lama menjawab
trio tidak terbukti sehingga simpanan lama bertahan menempel
pada IP baru. Parameter absen dan token rusak tetap tidak
diketahui (simpanan bertahan).
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy.dialects import postgresql

from app.models.onu import OnuStatus as DbOnuStatus
from app.repositories import onu_repo
from app.schemas.tr069 import Tr069IpOut
from app.services import genieacs_service, tr069_service


def _v(value):
    return {"_value": value}


_ABSENT = object()


def _static_device(gateway=_ABSENT, mask=_ABSENT, dns=_ABSENT,
                   ip="172.29.97.50", mgmt=False):
    conn = {
        "Name": _v("2_INTERNET_R_VID_200"),
        "Enable": _v(True),
        "ConnectionStatus": _v("Connected"),
        "ConnectionType": _v("IP_Routed"),
        "AddressingType": _v("Static"),
        "ExternalIPAddress": _v(ip),
        "VLANID": _v(200),
    }
    if mask is not _ABSENT:
        conn["SubnetMask"] = _v(mask)
    if gateway is not _ABSENT:
        conn["DefaultGateway"] = _v(gateway)
    if dns is not _ABSENT:
        conn["DNSServers"] = _v(dns)
    wcd = {"2": {"WANIPConnection": {"1": conn}}}
    if mgmt:
        wcd["1"] = {"WANIPConnection": {"1": {
            "Name": _v("1_TR069_R_VID_100"),
            "Enable": _v(True),
            "ConnectionStatus": _v("Connected"),
            "ConnectionType": _v("IP_Routed"),
            "AddressingType": _v("Static"),
            "ExternalIPAddress": _v("10.111.199.172"),
            "SubnetMask": _v("255.255.255.0"),
            "DefaultGateway": _v("" if gateway == "" else "10.111.199.1"),
            "VLANID": _v(100),
        }}}
    return {"InternetGatewayDevice": {
        "WANDevice": {"1": {"WANConnectionDevice": wcd}}}}


def _onu():
    return SimpleNamespace(
        id=7, olt_id=3,
        onu_mode=None, wan_mode=None, pppoe_username=None,
        pppoe_password_enc=None, wan_ip_address="172.29.97.50",
        wan_vlan=None, ip_address=None, mgmt_ip_mode=None,
        wan_subnet_mask="255.255.255.0", wan_gateway="172.29.97.1",
        wan_dns="8.8.8.8", wan_dns_secondary="1.1.1.1",
        mgmt_subnet_mask="255.255.255.0", mgmt_gateway="10.111.199.1")


def _ip_entry(device):
    return genieacs_service.wan_entries(device)["ip"][0]


# --- D285-1: penanda kosong terbukti di wan_entries ---------------------------


def test_d285_1_penanda_gateway_kosong_terbukti():
    assert _ip_entry(_static_device(gateway=""))["gateway_absent"] is True
    assert _ip_entry(
        _static_device(gateway="0.0.0.0"))["gateway_absent"] is True
    # Parameter absen dan token rusak bukan bukti kosong.
    assert _ip_entry(_static_device())["gateway_absent"] is False
    assert _ip_entry(
        _static_device(gateway="999.999.999.999"))["gateway_absent"] is False
    assert _ip_entry(
        _static_device(gateway="172.29.97.1"))["gateway_absent"] is False


def test_d285_1_penanda_mask_dan_dns_kosong_terbukti():
    entry = _ip_entry(_static_device(mask="", dns=""))
    assert entry["mask_absent"] is True
    assert entry["dns_absent"] is True
    entry = _ip_entry(_static_device(mask="0.0.0.0", dns="0.0.0.0"))
    assert entry["mask_absent"] is True
    assert entry["dns_absent"] is True
    entry = _ip_entry(_static_device(dns="999.1.1.1"))
    assert entry["dns_absent"] is False
    assert entry["mask_absent"] is False


def test_d285_1_skema_ip_out_membawa_penanda():
    out = Tr069IpOut.model_validate(
        _ip_entry(_static_device(gateway="", mask="255.255.255.0")))
    assert out.gateway_absent is True
    assert out.mask_absent is False
    assert out.dns_absent is False


# --- D285-1: derive WAN -------------------------------------------------------


def test_d285_1_gateway_terbukti_absen_mengosongkan_simpanan():
    onu = _onu()
    derived = tr069_service._derive_from_device(_static_device(
        gateway="", mask="255.255.255.0", dns="8.8.8.8"))
    assert derived["_wan_trio_proven"] is True
    assert derived["wan_subnet_mask"] == "255.255.255.0"
    assert derived["wan_gateway"] is None
    assert tr069_service.apply_derived_wan(onu, derived) is True
    assert onu.wan_gateway is None
    assert onu.wan_subnet_mask == "255.255.255.0"


def test_d285_1_gateway_sentinel_sama_dengan_kosong():
    onu = _onu()
    derived = tr069_service._derive_from_device(_static_device(
        gateway="0.0.0.0", mask="255.255.255.0"))
    assert tr069_service.apply_derived_wan(onu, derived) is True
    assert onu.wan_gateway is None


def test_d285_1_gateway_absen_parameter_simpanan_bertahan():
    onu = _onu()
    derived = tr069_service._derive_from_device(_static_device(
        mask="255.255.255.0"))
    assert "_wan_trio_proven" not in derived
    tr069_service.apply_derived_wan(onu, derived)
    assert onu.wan_gateway == "172.29.97.1"
    assert onu.wan_subnet_mask == "255.255.255.0"


def test_d285_1_gateway_token_rusak_simpanan_bertahan():
    onu = _onu()
    derived = tr069_service._derive_from_device(_static_device(
        gateway="999.999.999.999", mask="255.255.255.0"))
    assert "_wan_trio_proven" not in derived
    tr069_service.apply_derived_wan(onu, derived)
    assert onu.wan_gateway == "172.29.97.1"


def test_d285_1_mask_terbukti_absen_mengosongkan_trio():
    onu = _onu()
    derived = tr069_service._derive_from_device(_static_device(
        gateway="172.29.97.1", mask=""))
    assert derived["_wan_trio_proven"] is True
    assert tr069_service.apply_derived_wan(onu, derived) is True
    assert onu.wan_subnet_mask is None
    assert onu.wan_gateway is None


def test_d285_1_mask_absen_parameter_simpanan_bertahan():
    onu = _onu()
    derived = tr069_service._derive_from_device(_static_device(
        gateway="172.29.97.1"))
    assert "_wan_trio_proven" not in derived
    tr069_service.apply_derived_wan(onu, derived)
    assert onu.wan_subnet_mask == "255.255.255.0"
    assert onu.wan_gateway == "172.29.97.1"


def test_d285_1_gateway_absen_ip_jaringan_tetap_mustahil():
    onu = _onu()
    derived = tr069_service._derive_from_device(_static_device(
        gateway="", mask="255.255.255.0", ip="172.29.97.0"))
    assert "_wan_trio_proven" not in derived
    tr069_service.apply_derived_wan(onu, derived)
    assert onu.wan_gateway == "172.29.97.1"


def test_d285_1_dns_terbukti_absen_mengosongkan_primer_dan_sekunder():
    onu = _onu()
    derived = tr069_service._derive_from_device(_static_device(
        gateway="172.29.97.1", mask="255.255.255.0", dns=""))
    assert derived["_wan_dns_list_proven"] is True
    assert tr069_service.apply_derived_wan(onu, derived) is True
    assert onu.wan_dns is None
    assert onu.wan_dns_secondary is None


def test_d285_1_dns_absen_parameter_simpanan_bertahan():
    onu = _onu()
    derived = tr069_service._derive_from_device(_static_device(
        gateway="172.29.97.1", mask="255.255.255.0"))
    assert "_wan_dns_list_proven" not in derived
    tr069_service.apply_derived_wan(onu, derived)
    assert onu.wan_dns == "8.8.8.8"
    assert onu.wan_dns_secondary == "1.1.1.1"


def test_d285_1_trio_utuh_sah_tetap_tersimpan():
    onu = _onu()
    onu.wan_subnet_mask = None
    onu.wan_gateway = None
    derived = tr069_service._derive_from_device(_static_device(
        gateway="172.29.97.1", mask="255.255.255.0", dns="9.9.9.9"))
    assert tr069_service.apply_derived_wan(onu, derived) is True
    assert onu.wan_subnet_mask == "255.255.255.0"
    assert onu.wan_gateway == "172.29.97.1"
    assert onu.wan_dns == "9.9.9.9"
    assert onu.wan_dns_secondary is None


# --- D285-1: derive manajemen -------------------------------------------------


def test_d285_1_mgmt_gateway_terbukti_absen_mengosongkan():
    onu = _onu()
    derived = tr069_service._derive_from_device(_static_device(
        gateway="", mask="255.255.255.0", mgmt=True))
    assert derived["_mgmt_trio_proven"] is True
    assert derived["mgmt_subnet_mask"] == "255.255.255.0"
    assert derived["mgmt_gateway"] is None
    assert tr069_service.apply_derived_wan(onu, derived) is True
    assert onu.mgmt_gateway is None
    assert onu.mgmt_subnet_mask == "255.255.255.0"


def test_d285_1_mgmt_trio_utuh_tetap_tersimpan():
    onu = _onu()
    onu.mgmt_subnet_mask = None
    onu.mgmt_gateway = None
    derived = tr069_service._derive_from_device(_static_device(
        gateway="172.29.97.1", mask="255.255.255.0", mgmt=True))
    assert tr069_service.apply_derived_wan(onu, derived) is True
    assert onu.mgmt_subnet_mask == "255.255.255.0"
    assert onu.mgmt_gateway == "10.111.199.1"


# --- Pin tiga bug 2026-12-02 ---------------------------------------------------


def test_pin_status_perhatian_enum_sah():
    assert set(onu_repo.ATTENTION_DOWN_STATUSES) <= set(DbOnuStatus.enums)


def test_pin_rx_power_dbm_angka_bukan_string_decimal():
    from app.schemas.onu import OnuRow

    row = OnuRow(
        id=1, serial_number="ABC123", name=None, customer_name=None,
        customer_id=None, olt_id=1, olt_name="OLT", slot=1, port=1,
        onu_index=1, onu_type=None, status="online",
        config_state="success", admin_state="enabled",
        rx_power_dbm=Decimal("-20.50"), olt_rx_power_dbm=None,
        download_profile_name=None, upload_profile_name=None,
        vlan_number=None, zone_name=None, splitter_name=None,
        last_seen_at=None, last_down_at=None, last_down_reason=None)
    assert isinstance(row.rx_power_dbm, float)
    assert '"rx_power_dbm":-20.5' in row.model_dump_json()


@pytest.mark.asyncio
async def test_pin_date_bin_interval_timedelta():
    captured = {}

    class _Db:
        async def execute(self, stmt):
            captured["stmt"] = stmt
            return iter([])

    await onu_repo.signal_history_bucketed(
        _Db(), 1, datetime(2026, 12, 9, tzinfo=UTC),
        timedelta(minutes=30),
        until=datetime(2026, 12, 10, tzinfo=UTC))
    compiled = captured["stmt"].compile(dialect=postgresql.dialect())
    assert "date_bin" in str(compiled)
    assert timedelta(minutes=30) in compiled.params.values()
