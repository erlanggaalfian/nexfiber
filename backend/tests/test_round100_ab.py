"""Putaran 100 (A API + B lapisan data).

A1 strict_int: string digit di atas batas konversi int Python
   (4300 digit) sebelumnya melempar ValueError menjadi 500 pada
   filter pencarian ONU dan payload job; kini None sehingga
   pemanggil menjawab 422. Dua titik int() sekelas di
   onu_action_service (attached-vlans, netmask IP manajemen)
   memakai strict_int yang sama.
A2 Validasi enqueue TR-069 set-params: field alamat section
   lan_dhcp/ppp/port_forward, enum TR-098 (protocol, beacon,
   security, bitrate, duplex, addressing/connection type,
   trigger), SSID 1-32 byte, dan KeyPassphrase WPA 8-63
   (atau 64 heksa) is rejected 422 di pintu masuk, not menjadi
   job yang gagal sebagai fault device.
Paku tiga bug 2026-12-02: status perhatian Value enum sah,
   rx_power_dbm angka, interval date_bin timedelta.
"""
from datetime import timedelta
from types import SimpleNamespace

import pytest

from app.core.exceptions import ValidationAppError
from app.core.payload_int import payload_id, payload_int, strict_int
from app.core.rbac import SUPERADMIN
from app.services import graph_data_service, onu_action_service, onu_service
from app.services import tr069_service

GIANT_DIGITS = "9" * 5000


# --- A1: strict_int dan pemanggilnya -----------------------------------------

def test_strict_int_digit_raksasa_none_bukan_valueerror():
    assert strict_int(GIANT_DIGITS) is None
    assert strict_int("-" + GIANT_DIGITS) is None
    assert strict_int(" +" + GIANT_DIGITS + " ") is None


def test_strict_int_bentuk_sah_tetap_diterima():
    assert strict_int(" +00042 ") == 42
    assert strict_int("-7") == -7
    assert strict_int(5) == 5
    assert strict_int(True) is None
    assert strict_int(5.0) is None
    assert strict_int("5.0") is None


def test_payload_int_digit_raksasa_422():
    with pytest.raises(ValidationAppError):
        payload_int(GIANT_DIGITS, "id", 1, 100)
    with pytest.raises(ValidationAppError):
        payload_id(GIANT_DIGITS, "id")


def test_filter_pencarian_digit_raksasa_422():
    # Jalur yang sama dipakai daftar Configured dan ekspor CSV.
    with pytest.raises(ValidationAppError):
        onu_service._validate_search_filters(
            sort="serial", signal=None, vlan_ids=[GIANT_DIGITS])
    with pytest.raises(ValidationAppError):
        onu_service._validate_search_filters(
            sort="serial", signal=None, olt_ids=[GIANT_DIGITS])
    with pytest.raises(ValidationAppError):
        onu_service._validate_search_filters(
            sort="serial", signal=None, vlan_id=GIANT_DIGITS)


def test_filter_pencarian_bentuk_sah_tetap_lolos():
    filters = onu_service._validate_search_filters(
        sort="serial", signal=None, vlan_ids=["100", "none"],
        olt_ids=["7"])
    assert filters["vlan_ids"] == ["100", "none"]
    assert filters["olt_ids"] == [7]


async def test_mgmt_ip_netmask_digit_aneh_tidak_500(monkeypatch):
    # Superskrip Unicode: isdigit() True tetapi int() ValueError.
    # Digit raksasa: int() melewati batas konversi Python.
    # Keduanya jatuh ke prefix=None (netmask tidak ditulis ulang)
    # lalu ditolak validasi trio statis sebagai 422, bukan 500.
    # Jalur static dipakai sejak putaran 121: netmask terisi pada
    # mode inactive/dhcp kini ditolak sebagai field tak terpakai.
    onu = SimpleNamespace(id=1, olt_id=1, download_speed_profile_id=None)

    class _Db:
        async def get(self, model, key):
            return SimpleNamespace(is_active=True, olt_id=None,
                                   type="management", vlan_id=100)

        async def execute(self, _stmt):
            # Gerbang VLAN empat kolom (putaran 594).
            row = SimpleNamespace(is_active=True, olt_id=None,
                                  type="management", vlan_id=100)
            return SimpleNamespace(first=lambda: row)

    async def _profile(db, olt_id):
        return "prof-mgmt"

    monkeypatch.setattr(onu_action_service, "_mgmt_tcont_profile_name",
                        _profile)
    for raw in ("²⁴", GIANT_DIGITS):
        with pytest.raises(ValidationAppError):
            await onu_action_service._prepare_mgmt_ip(
                _Db(), onu, {"mode": "static", "vlan_id": 5,
                             "ip": "10.0.0.5", "netmask": raw,
                             "gateway": "10.0.0.1"})


async def test_mgmt_ip_netmask_prefix_sah_tetap_kanonis(monkeypatch):
    onu = SimpleNamespace(id=1, olt_id=1, download_speed_profile_id=None)

    class _Db:
        async def get(self, model, key):
            return SimpleNamespace(is_active=True, olt_id=None,
                                   type="management", vlan_id=100)

        async def execute(self, _stmt):
            # Gerbang VLAN empat kolom (putaran 594).
            row = SimpleNamespace(is_active=True, olt_id=None,
                                  type="management", vlan_id=100)
            return SimpleNamespace(first=lambda: row)

    async def _profile(db, olt_id):
        return "prof-mgmt"

    async def _no_duplicate(db, onu_, body, **kwargs):
        return None

    monkeypatch.setattr(onu_action_service, "_mgmt_tcont_profile_name",
                        _profile)
    monkeypatch.setattr(onu_action_service,
                        "_reject_duplicate_static_mgmt_ip", _no_duplicate)
    body = await onu_action_service._prepare_mgmt_ip(
        _Db(), onu, {"mode": "static", "vlan_id": 5, "ip": "10.0.0.5",
                     "netmask": "24", "gateway": "10.0.0.1",
                     "wan_remote": False})
    assert body["netmask"] == "255.255.255.0"


async def test_attached_vlans_digit_raksasa_422(monkeypatch):
    onu = SimpleNamespace(
        id=1, olt_id=1, config_method="omci", config_state="configured",
        service_vlan_ids=[])
    olt = SimpleNamespace(id=1, vendor="zte", is_active=True,
                          deleted_at=None)

    async def fake_onu_and_pon(db, onu_id, user):
        return onu, SimpleNamespace(slot=1, port=1)

    class _Db:
        async def get(self, model, pk):
            return olt

    monkeypatch.setattr(onu_action_service, "_onu_and_pon",
                        fake_onu_and_pon)
    user = SimpleNamespace(role=SUPERADMIN)
    with pytest.raises(ValidationAppError):
        await onu_action_service.run_action(
            _Db(), 1, "attached-vlans",
            {"vlans": [GIANT_DIGITS], "confirm": True}, user)


# --- A2: validasi enqueue TR-069 ----------------------------------------------

_PPP_BASE = ("InternetGatewayDevice.WANDevice.1.WANConnectionDevice.1"
             ".WANPPPConnection.1")
_IP_BASE = ("InternetGatewayDevice.WANDevice.1.WANConnectionDevice.1"
            ".WANIPConnection.1")


def _validate(section, fields, base_path=None):
    payload = {"section": section, "fields": dict(fields)}
    if base_path is not None:
        payload["base_path"] = base_path
    tr069_service._validate_set_params(payload)
    return payload["fields"]


def test_lan_dhcp_ip_rusak_ditolak():
    for fields in ({"dhcp_start": "banana"},
                   {"dhcp_end": "192.168.1.999"},
                   {"lan_ip": "10.0.0.1/24"},
                   {"lan_subnet": "255.255.0.255"},
                   {"dns_servers": "8.8.8.8,banana"},
                   {"dns_servers": ",,,"}):
        with pytest.raises(ValidationAppError):
            _validate("lan_dhcp", fields)


def test_lan_dhcp_rentang_terbalik_ditolak():
    with pytest.raises(ValidationAppError):
        _validate("lan_dhcp", {"dhcp_start": "192.168.1.200",
                               "dhcp_end": "192.168.1.100"})


def test_lan_dhcp_sah_dikanonisasi():
    fields = _validate("lan_dhcp", {
        "dhcp_start": " 192.168.1.100 ",
        "dhcp_end": "192.168.1.200",
        "lan_ip": "192.168.1.1",
        "lan_subnet": "255.255.255.0",
        "dns_servers": "8.8.8.8, 1.1.1.1",
    })
    assert fields["dhcp_start"] == "192.168.1.100"
    assert fields["dns_servers"] == "8.8.8.8,1.1.1.1"


def test_lan_dhcp_satu_ujung_tidak_dinilai_terbalik():
    # Suntingan parsial satu ujung tidak bisa dinilai terhadap
    # ujung device; hanya bentuk alamatnya yang dijaga.
    _validate("lan_dhcp", {"dhcp_start": "192.168.1.200"})


def test_ppp_dmz_ip_dan_trigger():
    with pytest.raises(ValidationAppError):
        _validate("ppp", {"dmz_ip": "bukan-ip"}, _PPP_BASE)
    with pytest.raises(ValidationAppError):
        _validate("ppp", {"trigger": "Kadang"}, _PPP_BASE)
    fields = _validate("ppp", {"dmz_ip": "192.168.1.50",
                               "trigger": "AlwaysOn"}, _PPP_BASE)
    assert fields["dmz_ip"] == "192.168.1.50"


def test_port_forward_ip_dan_protokol():
    with pytest.raises(ValidationAppError):
        _validate("port_forward", {"internal_client": "host.lokal"}, _IP_BASE)
    with pytest.raises(ValidationAppError):
        _validate("port_forward", {"remote_host": "999.1.1.1"}, _IP_BASE)
    with pytest.raises(ValidationAppError):
        _validate("port_forward", {"protocol": "ICMP"}, _IP_BASE)
    for protocol in ("TCP", "UDP", "TCP/UDP"):
        # Putaran 291 D7: add wajib identitas lengkap
        # (external_port/internal_port/internal_client).
        _validate("port_forward", {"protocol": protocol,
                                   "external_port": 8080,
                                   "internal_port": 80,
                                   "internal_client": "192.168.1.10"},
                  _IP_BASE)


def test_wlan_ssid_byte_dan_kontrol():
    with pytest.raises(ValidationAppError):
        _validate("wlan", {"ssid": "a" * 33})
    with pytest.raises(ValidationAppError):
        # 17 karakter dua byte = 34 byte: batasnya byte, bukan karakter.
        _validate("wlan", {"ssid": "é" * 17})
    with pytest.raises(ValidationAppError):
        _validate("wlan", {"ssid": "wifi\x07rumah"})
    _validate("wlan", {"ssid": "é" * 16})  # tepat 32 byte
    _validate("wlan", {"ssid": "Mamura-5G"})


def test_wlan_password_wpa():
    with pytest.raises(ValidationAppError):
        _validate("wlan", {"password": "pendek"})
    with pytest.raises(ValidationAppError):
        _validate("wlan", {"password": "x" * 65})
    with pytest.raises(ValidationAppError):
        _validate("wlan", {"password": "z" * 64})  # 64 bukan heksa
    _validate("wlan", {"password": "12345678"})
    _validate("wlan", {"password": "x" * 63})
    _validate("wlan", {"password": "0123456789abcdef" * 4})  # PSK 64 heksa


def test_wlan_beacon_dan_security_enum():
    with pytest.raises(ValidationAppError):
        _validate("wlan", {"beacon_type": "WPA3"})
    with pytest.raises(ValidationAppError):
        _validate("wlan", {"security": "WEPEncryption"})
    for beacon in ("None", "Basic", "WPA", "11i", "WPAand11i"):
        _validate("wlan", {"beacon_type": beacon})
    for security in ("TKIPEncryption", "AESEncryption",
                     "TKIPandAESEncryption"):
        _validate("wlan", {"security": security})


def test_lan_port_enum():
    with pytest.raises(ValidationAppError):
        _validate("lan_port", {"max_bit_rate": "2500"})
    with pytest.raises(ValidationAppError):
        _validate("lan_port", {"duplex_mode": "Quarter"})
    _validate("lan_port", {"max_bit_rate": "1000", "duplex_mode": "Full"})
    _validate("lan_port", {"max_bit_rate": "Auto", "duplex_mode": "Auto"})


def test_ip_addressing_dan_connection_type_enum():
    with pytest.raises(ValidationAppError):
        _validate("ip", {"addressing_type": "PPPoE"}, _IP_BASE)
    with pytest.raises(ValidationAppError):
        _validate("ip", {"connection_type": "IP_Routed_v6"}, _IP_BASE)
    _validate("ip", {"addressing_type": "Static",
                     "connection_type": "IP_Routed"}, _IP_BASE)


def test_ip_section_lama_tetap_dijaga():
    # Regresi: refactor helper bersama tidak melonggarkan section ip.
    with pytest.raises(ValidationAppError):
        _validate("ip", {"external_ip": "banana"}, _IP_BASE)
    with pytest.raises(ValidationAppError):
        _validate("ip", {"subnet_mask": "255.0.255.0"}, _IP_BASE)
    fields = _validate("ip", {"external_ip": " 10.0.0.5 "}, _IP_BASE)
    assert fields["external_ip"] == "10.0.0.5"


# --- Paku tiga bug 2026-12-02 --------------------------------------------------

def test_status_perhatian_nilai_enum_sah():
    from app.models.onu import OnuStatus
    from app.repositories.onu_repo import ATTENTION_DOWN_STATUSES

    sah = set(OnuStatus.enums)
    assert set(ATTENTION_DOWN_STATUSES) <= sah


def test_rx_power_dbm_respons_angka():
    from decimal import Decimal

    from app.schemas.onu import OnuRow

    field = OnuRow.model_fields["rx_power_dbm"]
    # Anotasi float: Decimal dari kolom Numeric terkonversi angka
    # JSON, bukan string.
    assert field.annotation in (float | None, "float | None")
    dumped = OnuRow.model_validate(
        _onu_row_minimal(rx_power_dbm=Decimal("-24.70"))).model_dump(
            mode="json")
    assert dumped["rx_power_dbm"] == -24.7
    assert isinstance(dumped["rx_power_dbm"], float)


def _onu_row_minimal(**overrides):
    from app.schemas.onu import OnuRow

    base = {name: None for name in OnuRow.model_fields}
    base.update({
        "id": 1, "serial_number": "HWTC00000001", "olt_id": 1,
        "olt_name": "OLT", "slot": 1, "port": 1, "status": "online",
        "config_state": "configured",
    })
    base.update(overrides)
    return base


def test_interval_date_bin_timedelta():
    assert isinstance(graph_data_service.ROLLUP_BUCKET, timedelta)
