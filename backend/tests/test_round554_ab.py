"""Putaran 554 A/B: nama VLAN (dan nama OLT pendamping) warisan
tampil mentah di respons padahal jalur tulis kanonis.

VlanCreate/VlanUpdate men-strip name (maks 100, tanpa kontrol,
kosong ditolak), OltCreate men-strip name (maks 100). Tetapi
VlanOut, OnuServiceVlan (Detail ONU), dan SpeedProfileRow
(vlan_name/olt_name hasil join) meneruskan nilai tersimpan apa
adanya: baris warisan/suntingan manual ber-spasi tepi tampil
tidak kanonis dan nama berkontrol ditolak 422 saat form edit
menyimpannya kembali sehingga perubahan lain ikut tertahan.
Pola required_text_out putaran 541/551: nilai sah dikanonisasi,
nilai di luar domain tulis tampil apa adanya (baris tidak hilang,
teks wajib tidak dikarang).
"""

from types import SimpleNamespace

from app.schemas.onu import OnuServiceVlan, VlanOut
from app.schemas.speed_profile import SpeedProfileRow
from app.services.vlan_service import _vlan_out


def _vlan(name):
    return SimpleNamespace(
        id=1, olt_id=None, vlan_id=100, name=name, type="internet",
        description=None, gemport=None, tag_action="tag",
        user_vlan=None, uplink_ports={}, is_active=True)


def test_vlan_out_name_stripped():
    assert VlanOut(**_vlan_out(_vlan("  Internet  "), set())).name == "Internet"
    assert _vlan_out(_vlan("  Internet  "), set())["name"] == "Internet"


def test_vlan_out_name_outside_write_domain_kept():
    # Spasi-saja / berkontrol / melebihi kolom: tampil apa adanya,
    # baris tidak hilang dan nama tidak dikarang.
    for raw in ("   ", "Inter\nnet", "x" * 101):
        assert VlanOut(**_vlan_out(_vlan(raw), set())).name == raw


def test_onu_service_vlan_name_stripped():
    assert OnuServiceVlan(vlan_id=100, name="  Mgmt ").name == "Mgmt"
    assert OnuServiceVlan(vlan_id=100, name=None).name is None
    assert OnuServiceVlan(vlan_id=100, name="   ").name == "   "


def test_speed_profile_row_joined_names_stripped():
    row = SpeedProfileRow(
        id=1, name="HFA", direction="download", speed_kbps=10000,
        olt_id=2, olt_name="  OLT-WNG ", vlan_db_id=3, vlan_id=100,
        vlan_name="  Internet ", device_profile_id=None,
        description=None, is_active=True, onu_count=0)
    assert row.olt_name == "OLT-WNG"
    assert row.vlan_name == "Internet"
    row_none = SpeedProfileRow(
        id=1, name="HFA", direction="download", speed_kbps=10000,
        olt_id=None, olt_name=None, vlan_db_id=None, vlan_id=None,
        vlan_name=None, device_profile_id=None,
        description=None, is_active=True, onu_count=0)
    assert row_none.olt_name is None and row_none.vlan_name is None
