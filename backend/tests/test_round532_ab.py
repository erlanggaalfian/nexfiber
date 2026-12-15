"""Putaran 532 A/B: nama master dan profil preset kanonis saat dibaca.

Jalur tulis zone menormalisasi nama (spasi tepi dibuang, spasi
dalam dirapatkan, `_` menjadi spasi), splitter/preset/tipe ONU
men-strip nama lewat clean_name, dan profil preset adalah teks
opsional (strip, kosong menjadi None, kontrol ditolak). Konstruktor
respons meneruskan nilai tersimpan apa adanya, jadi baris
warisan/suntingan manual ber-spasi tepi tampil sebagai nilai yang
tidak pernah dihasilkan jalur tulis: form yang menyimpannya
kembali memicu perubahan palsu (strip) atau ditolak 422 (kontrol
pada profil preset), dan nama zone bergaris bawah tidak cocok
dengan bentuk yang dinilai cek duplikat. Pola yang sama dengan
teks opsional zone/splitter putaran 508 dan description master
putaran 529. Nama wajib yang di luar domain tulis (spasi-saja,
kontrol) tetap tampil apa adanya: barisnya tidak boleh hilang
atau namanya dikarang.
"""

from types import SimpleNamespace

from app.services import master_data_service as svc


def _zone(name):
    return SimpleNamespace(id=1, owner_id=1, name=name, external_id=None,
                           latitude=None, longitude=None)


def _splitter(name):
    return SimpleNamespace(
        id=1, name=name, code=None, type="odp", ratio="1:8", capacity=8,
        zone_id=1, parent_id=2, olt_id=None, pon_port_id=None,
        location=None, latitude=None, longitude=None,
        insertion_loss_db=None, notes=None)


def _type(name):
    return SimpleNamespace(
        id=1, pon_type="gpon", name=name, eth_ports=1, wifi_ssids=0,
        voip_ports=0, catv=False, capability="bridging",
        allow_custom_profiles=False, is_active=True)


def _preset(name="Preset", download=None, upload=None):
    return SimpleNamespace(
        id=1, owner_id=1, name=name, onu_type_id=1, vlan=None,
        download_profile=download, upload_profile=upload,
        onu_mode="routing", wan_mode="dhcp", zone_id=None,
        splitter_id=None)


def test_nama_zone_kanonis_saat_dibaca():
    out = svc._zone_out
    assert out(_zone("  Kecamatan_Selogiri  "), 0, 0).name == \
        "Kecamatan Selogiri"
    assert out(_zone("Jakarta  Selatan"), 0, 0).name == "Jakarta Selatan"
    assert out(_zone("Sah"), 0, 0).name == "Sah"
    # Di luar domain tulis: tampil apa adanya, bukan dikarang.
    assert out(_zone("___"), 0, 0).name == "___"


def test_nama_splitter_dan_rujukannya_kanonis_saat_dibaca():
    out = svc._splitter_out(_splitter("  ODP-01  "), "  Zone A  ",
                            "  ODC-01  ", 0)
    assert out.name == "ODP-01"
    assert out.zone_name == "Zone A"
    assert out.parent_name == "ODC-01"
    assert svc._splitter_out(_splitter("   "), None, None, 0).name == "   "


def test_nama_tipe_onu_dan_preset_kanonis_saat_dibaca():
    assert svc._onu_type_out(_type("  HG8145V5  "), 0).name == "HG8145V5"
    assert svc._preset_out(_preset(name="  Rumahan  ")).name == "Rumahan"


def test_profil_preset_kanonis_saat_dibaca():
    out = svc._preset_out(_preset(download="  SMARTOLT-10Mbps  ",
                                   upload="   "))
    assert out.download_profile == "10Mbps"
    assert out.upload_profile is None
    out = svc._preset_out(_preset(download="baris\nbaru"))
    assert out.download_profile is None
    out = svc._preset_out(_preset(download="10Mbps"))
    assert out.download_profile == "10Mbps"
    assert svc._preset_out(_preset()).download_profile is None
