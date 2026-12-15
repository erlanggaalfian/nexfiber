"""Putaran 598: alias kunci instance TR-069 berawalan nol.

Pohon ACS rusak bisa memuat kunci "01" dan "1" sekaligus. Keduanya
instance numerik 1 yang sama: bentuk lama mengembalikan dua entri
berindeks 1 (urutan seri mengikuti urutan dict), sehingga ringkasan
menampilkan dua WLAN/port-mapping/rule berindeks sama dan path
tulis keduanya menunjuk instance yang sama dengan nilai berbeda.
Klaim identik adalah satu instance sah ber-kunci kanonis; klaim
berbeda adalah konflik dan instance itu tidak terbaca, pola parser
konflik repo lain.
"""
from app.services import genieacs_service as acs


def test_alias_konflik_instance_dikeluarkan():
    node = {
        "01": {"SSID": {"_value": "Alias"}},
        "1": {"SSID": {"_value": "Kanonis"}},
        "2": {"SSID": {"_value": "Dua"}},
    }
    out = acs._instances(node)
    assert [k for k, _n in out] == ["2"]


def test_alias_identik_satu_instance_kanonis():
    isi = {"SSID": {"_value": "Satu"}}
    node = {"001": dict(isi), "01": dict(isi), "1": dict(isi)}
    out = acs._instances(node)
    assert out == [("1", isi)]


def test_alias_tunggal_dikanonikkan():
    # Kunci tunggal berawalan nol: path yang dibangun pemanggil
    # (...WLANConfiguration.01) tidak menunjuk instance perangkat;
    # kunci kanonis "1" yang dikembalikan.
    node = {"01": {"SSID": {"_value": "Satu"}}}
    assert [k for k, _n in acs._instances(node)] == ["1"]


def test_instance_normal_tidak_berubah():
    node = {"10": {"a": 1}, "2": {"a": 2}, "1": {"a": 3}}
    assert [k for k, _n in acs._instances(node)] == ["1", "2", "10"]
