"""Putaran 659: kode ODP hanya digit ASCII.

Kode ODP operator (`WNG-01B0301`) adalah identitas splitter:
split_odp_name/splitter_key menentukan master yang sama atau
baru saat sinkron metadata. Regex lama memakai \\d, yang
menerima digit desimal Unicode (Arab-Indic): nama
"WNG-٠١B٠٣٠١-Barat" terbaca berkode "WNG-٠١B٠٣٠١", identitas
kedua yang tidak pernah cocok dengan master ASCII
"WNG-01B0301", jadi sinkron membuat splitter duplikat untuk
ODP yang sama. Digit Unicode di ekor ("WNG-01B0301٢") juga
ditelan sebagai digit kelima kode. Bentuk bukan-ASCII bukan
kode: nama dinilai jalur tanpa kode seperti nama bebas lain.
"""

from app.services.master_data_service import split_odp_name, splitter_key


def test_kode_odp_digit_unicode_bukan_kode():
    assert split_odp_name("WNG-٠١B٠٣٠١-Barat") == (
        None, "WNG-٠١B٠٣٠١-Barat")
    assert split_odp_name("WNG-01B030١-Barat") == (
        None, "WNG-01B030١-Barat")
    assert split_odp_name("WNG-01B0301٢") == (None, "WNG-01B0301٢")


def test_kunci_splitter_unicode_tidak_menyamar_kode_ascii():
    assert splitter_key("WNG-٠١B٠٣٠١-Barat", 1) != \
        splitter_key("WNG-01B0301-Barat", 1)
    assert splitter_key("WNG-٠١B٠٣٠١-Barat", 1)[0] == "name"


def test_kode_odp_ascii_tetap_sah():
    assert split_odp_name("WNG-01B0301-Barat") == ("WNG-01B0301", "Barat")
    assert split_odp_name("wng01b0301") == ("WNG-01B0301", "")
    assert splitter_key("WNG-01B0301-Barat", 1) == \
        splitter_key("WNG01B0301-Lokasi", 2) == ("code", "WNG-01B0301")
