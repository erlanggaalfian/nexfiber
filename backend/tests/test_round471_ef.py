"""Putaran 471 E/F: port_configs JSONB tak terbatas di Detail ONU.

Constraint DB hanya menegakkan port_configs objek, bukan bentuk
isinya. Baris warisan/suntingan manual bisa memuat section, port,
field, dan allowed_vlans tanpa batas: _row Detail ONU menyensor
dan mengirim seluruh pohon itu pada tiap muat, dan tulis balik
aksi port mempertahankannya apa adanya. Bentuk sah penulis hanya
eth/wifi, port 1..32 (plafon katalog ONU Types), field entri
port_config_entry, dan allowed_vlans maks 32 nomor sah.
"""
from types import SimpleNamespace

from app.services import onu_action_service, onu_service


def _row(configs):
    onu = SimpleNamespace(description=None, ip_address=None,
                          wan_ip_address=None, port_configs=configs)
    return onu_service._row(onu, "OLT", 1, 1, None,
                            zone_name="Z", splitter_name="S")


def test_port_configs_raksasa_terplafon_bentuk_sah():
    configs = {
        "eth": {
            str(i): {"enabled": True, "mode": "trunk",
                     "allowed_vlans": list(range(1, 4095)) * 3,
                     "junk": "x" * 10_000}
            for i in range(1, 500)
        },
        "wifi": {"1": {"enabled": True, "ssid": "Rumah",
                       "auth_mode": "wpa2", "password": "sandi"}},
        "asing": {str(i): {"mode": "lan"} for i in range(1000)},
    }
    out = _row(configs)["port_configs"]
    assert set(out) == {"eth", "wifi"}
    assert set(out["eth"]) == {str(i) for i in range(1, 33)}
    assert out["eth"]["1"] == {
        "enabled": True, "mode": "trunk",
        "allowed_vlans": list(range(1, 33))}
    assert out["wifi"] == {"1": {"enabled": True, "ssid": "Rumah",
                                  "auth_mode": "wpa2"}}


def test_port_configs_sah_utuh_dan_korup_dibuang_per_field():
    configs = {
        "eth": {
            "1": {"enabled": False, "mode": "access", "vlan_id": 100,
                  "allowed_vlans": [], "dhcp": "none"},
            "2": {"enabled": "ya", "mode": 7, "vlan_id": 9999,
                  "allowed_vlans": [100, 100, True, "200", 200],
                  "dhcp": None},
            "03": {"mode": "lan"},
            "x": {"mode": "lan"},
        },
        "wifi": "korup",
    }
    assert _row(configs)["port_configs"] == {
        "eth": {
            "1": {"enabled": False, "mode": "access", "vlan_id": 100,
                  "allowed_vlans": [], "dhcp": "none"},
            "2": {"allowed_vlans": [100, 200]},
        }}


def test_stored_port_configs_tulis_balik_ikut_tersanitasi():
    onu = SimpleNamespace(port_configs={
        "eth": {"1": {"mode": "lan", "password": "sandi"}},
        "asing": {"1": {"mode": "lan"}},
    })
    assert onu_action_service.stored_port_configs(onu) == {
        "eth": {"1": {"mode": "lan"}}}
