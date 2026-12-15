"""Putaran 36 (2026-12-05 00:00 WIB): instance TR-069 non-numerik.

_instances menjanjikan instance numerik, tetapi kunci not digit
(metadata tanpa garis bawah, sisa pohon aneh dari ACS) ikut lolos dan
mengalir menjadi index ringkasan: judul WLAN bisa menampilkan kunci
aneh dan PATHS.wlan(Number(index)) menjadi NaN di frontend. Kini
only kunci digit yang instance sungguhan.
"""
import pytest

from app.services import genieacs_service as acs
from app.services import tr069_service


@pytest.fixture(autouse=True)
def _bersihkan_cache_derive():
    # Cache derive Detail ONU bersifat global proses; tes detail di
    # berkas ini memock derive_wan_modes dan harus mulai dari cache
    # kosong supaya hasil tes lain tidak bocor masuk.
    tr069_service.clear_derive_cache()
    yield
    tr069_service.clear_derive_cache()


def test_instances_hanya_kunci_digit():
    node = {
        "2": {"SSID": {"_value": "Dua"}},
        "1": {"SSID": {"_value": "Satu"}},
        "10": {"SSID": {"_value": "Sepuluh"}},
        "_timestamp": {"_value": "2026"},
        "metadata": {"_value": "aneh"},
        "1a": {"SSID": {"_value": "Campuran"}},
        "3": "not dict",
    }
    out = acs._instances(node)
    assert [k for k, _n in out] == ["1", "2", "10"]


def test_instances_bukan_dict_kosong():
    assert acs._instances(None) == []
    assert acs._instances("teks") == []
    assert acs._instances({}) == []


def test_device_summary_wlan_kunci_aneh_diabaikan():
    def v(x):
        return {"_value": x}

    device = {
        "_id": "dev-36", "_lastInform": "2026-12-05T00:00:00Z",
        "InternetGatewayDevice": {
            "DeviceInfo": {"SerialNumber": v("4857544300000036")},
            "LANDevice": {"1": {"WLANConfiguration": {
                "1": {"SSID": v("Rumah"), "Enable": v(True)},
                "aneh": {"SSID": v("Hantu"), "Enable": v(True)},
                "_meta": {"SSID": v("Meta")},
            }}},
        },
    }
    s = acs.device_summary(device)
    assert [w["index"] for w in s["wlan"]] == [1]
    assert s["wlan"][0]["ssid"] == "Rumah"


def test_device_summary_wan_kunci_aneh_diabaikan():
    def v(x):
        return {"_value": x}

    device = {
        "_id": "dev-36b",
        "InternetGatewayDevice": {
            "WANDevice": {"1": {"WANConnectionDevice": {
                "1": {"WANIPConnection": {"1": {
                    "Name": v("Internet"), "ExternalIPAddress": v("100.64.0.2"),
                }}},
                "x": {"WANIPConnection": {"1": {
                    "Name": v("Hantu"), "ExternalIPAddress": v("100.64.0.9"),
                }}},
            }}},
        },
    }
    s = acs.device_summary(device)
    assert len(s["ip"]) == 1
    assert s["ip"][0]["external_ip"] == "100.64.0.2"


# --------------------------------------- token VPN domain terpisah (F3)

@pytest.mark.asyncio
async def test_token_tunnel_ca_tidak_sama_token_ca(monkeypatch):
    """Username tunnel "ca" sah, tetapi tokennya is not boleh sama
    dengan token CA yang tertanam di setiap skrip .rsc: scope
    tunnel berawalan "tunnel:" memisahkan domain HMAC-nya.
    Sejak putaran 322 A322-1 derivasi memakai baris tunnel
    (id + sidik ciphertext kata sandi), bukan username."""
    from types import SimpleNamespace

    from app.services import vpn_service as vpn

    async def fake_master(_db, _cfg=None):
        return "token-induk-uji"

    monkeypatch.setattr(vpn, "api_token", fake_master)
    ca = SimpleNamespace(id=7, username="ca", password_enc=b"sandi-ca")
    ca_besar = SimpleNamespace(id=7, username="CA", password_enc=b"sandi-ca")
    lain = SimpleNamespace(id=8, username="mikrotik-1",
                           password_enc=b"sandi-lain")
    assert await vpn.tunnel_token(None, ca) != await vpn.ca_token(None)
    assert await vpn.tunnel_token(None, ca_besar) == await vpn.tunnel_token(None, ca)
    assert await vpn.tunnel_token(None, lain) != await vpn.ca_token(None)


# --------------------------------------- derive tanpa ambil ulang (E-01)

@pytest.mark.asyncio
async def test_derive_tidak_mengambil_device_dua_kali(monkeypatch):
    """Pohon device dari verifikasi serial dipakai langsung:
    get_device is not dipanggil lagi oleh derive."""
    from app.services import tr069_service as tr069

    def v(x):
        return {"_value": x}

    device = {"_id": "d36", "InternetGatewayDevice": {"WANDevice": {"1": {
        "WANConnectionDevice": {"1": {"WANPPPConnection": {"1": {
            "Name": v("Internet"), "Username": v("user36"),
            "ConnectionStatus": v("Connected"),
            "ConnectionType": v("IP_Routed"),
            "ExternalIPAddress": v("172.29.36.9"), "X_HW_VLAN": v(15),
        }}}},
    }}}}

    class CountingClient:
        calls = 0

        async def get_device(self, _id):
            CountingClient.calls += 1
            return device

    async def resolve(_db, _onu, **_kw):  # putaran 38: terima release_db_before_http
        return CountingClient(), "d36", device

    monkeypatch.setattr(tr069, "_resolve_device_raw", resolve)
    out = await tr069.derive_wan_modes(None, object())
    assert out["pppoe_username"] == "user36"
    assert CountingClient.calls == 0


# --------------------------------------- Detail ONU derive DHCP (F2)

class _DetailDb36:
    """Fake sesi Detail ONU putaran 36: _service_vlans + commit."""

    def __init__(self):
        self.commits = 0

    async def get(self, model, _id):
        raise AssertionError(f"db.get({model}) tidak boleh dipanggil")

    async def execute(self, stmt):
        return iter([(100, "Internet", "internet"), (200, "Mgmt", "management")])

    async def commit(self):
        self.commits += 1


def _detail_onu36():
    from app.core.security import encrypt_secret
    from app.models.onu import Onu

    onu = Onu()
    onu.id = 36
    onu.serial_number = "TEST00000036"
    onu.olt_id = 3
    onu.pon_port_id = 9
    onu.auth_type = "sn"
    onu.status = "online"
    onu.config_state = "success"
    onu.service_vlan_ids = [100, 200]
    onu.description = None
    onu.config_method = "tr069"
    onu.tr069_profile_id = None
    onu.onu_mode = "routing"
    onu.wan_mode = "pppoe"
    onu.wan_vlan = 15
    onu.wan_ip_address = "172.29.1.9"
    onu.pppoe_username = "pelanggan-lama"
    onu.pppoe_password_enc = encrypt_secret("sandi-lama")
    onu.wan_remote_access = False
    return onu


def _detail_row36(onu):
    from datetime import UTC, datetime

    last_sync = datetime(2026, 12, 5, 0, 30, tzinfo=UTC)
    return (onu, "WNG", 1, 2, None, None, 100, None, None, None, None,
            None, None, "online", last_sync)


@pytest.mark.asyncio
async def test_detail_derive_dhcp_membersihkan_respons_dan_db(monkeypatch):
    """Sesudah device ganti PPPoE ke DHCP, respons pertama Detail
    ONU is not boleh lagi menampilkan username PPPoE lama."""
    from types import SimpleNamespace

    from app.services import onu_service, tr069_service

    async def derive_dhcp(_db, _onu):
        return {"onu_mode": "routing", "wan_mode": "dhcp",
                "pppoe_username": None, "pppoe_password": None,
                "wan_ip_address": "172.29.36.20", "wan_vlan": 200}

    monkeypatch.setattr(tr069_service, "derive_wan_modes", derive_dhcp)
    onu = _detail_onu36()
    detail = await onu_service._detail_from_row(
        _DetailDb36(), _detail_row36(onu), SimpleNamespace(role="admin"))
    assert detail.wan_mode == "dhcp"
    assert detail.pppoe_username is None
    assert detail.pppoe_password is None
    assert onu.pppoe_username is None
    assert onu.pppoe_password_enc is None


@pytest.mark.asyncio
async def test_detail_ciphertext_korup_tidak_500(monkeypatch):
    """Ciphertext PPPoE korup ditimpa Value device, Detail ONU
    tetap menjawab dengan password terbaca for manager."""
    from types import SimpleNamespace

    from app.services import onu_service, tr069_service

    async def derive_pppoe(_db, _onu):
        return {"onu_mode": "routing", "wan_mode": "pppoe",
                "pppoe_username": "pelanggan-baru",
                "pppoe_password": "sandi-device",
                "wan_ip_address": "172.29.36.21", "wan_vlan": 15}

    monkeypatch.setattr(tr069_service, "derive_wan_modes", derive_pppoe)
    onu = _detail_onu36()
    onu.pppoe_password_enc = "bukan-ciphertext-sah"
    detail = await onu_service._detail_from_row(
        _DetailDb36(), _detail_row36(onu), SimpleNamespace(role="admin"))
    assert detail.pppoe_username == "pelanggan-baru"
    assert detail.pppoe_password == "sandi-device"


# --------------------------------------- count index-only (E-08a)

def test_count_olt_dan_pon_memakai_kolom_indeks():
    """count(kolom indeks), not count() filter id IS NOT NULL
    yang menggugurkan index-only scan."""
    import inspect

    from app.repositories import olt_repo

    src_rows = inspect.getsource(olt_repo.list_rows)
    # Putaran 72: statement PON bersama _pon_ports_stmt (list_pon_ports
    # dan pon_port_row satu PON); kolom agregatnya satu definisi
    # _pon_aggregate_columns sejak putaran 537, count indeks
    # diperiksa di sana.
    src_pon = inspect.getsource(olt_repo._pon_aggregate_columns)
    assert "func.count(Onu.olt_id)" in src_rows
    assert "func.count(Onu.pon_port_id)" in src_pon
    assert "Onu.id.isnot(None)" not in src_rows
    assert "Onu.id.isnot(None)" not in src_pon
