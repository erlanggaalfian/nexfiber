"""Putaran 658 backend: token VID nama WAN berdigit raksasa/Unicode.

_name_has_vid mengurai token VID_<angka> dari nama WAN pohon ACS
dengan int() atas tangkapan \\d+ tanpa batas. Nama rusak dari ACS
ber-VID 5000 digit (termasuk nol awalan panjang yang nilainya
sebenarnya 15) meledakkan ValueError batas konversi int Python,
sehingga klasifikasi WAN panel/jalur tulis menjawab 500/job
gagal, bukan unknown/internet yang jujur. Digit desimal Unicode
(VID_١٥) juga ikut cocok sebagai VID_15 lewat \\d + int(), padahal
nama WAN perangkat selalu digit ASCII: bukti internet tidak boleh
dikarang dari bentuk yang tidak pernah ditulis perangkat.
"""

from app.services import genieacs_service as acs


def _classify(name):
    return acs.wan_classification(
        name, "OTHER", None,
        mgmt_vlan=100, internet_vlan=15,
        username="user1", kind="ppp")


def test_vid_digit_raksasa_tidak_meledak_dan_bukan_bukti():
    # Nilai jauh di atas VLAN sah: bukan bukti, bukan galat.
    assert _classify("3_OTHER_R_VID_" + "9" * 5000) == "unknown"


def test_vid_nol_awalan_panjang_tetap_nilai_yang_sama():
    # Nol awalan sah sejak putaran 561 (VID_015 = 15); nol
    # sebanyak apa pun tidak mengubah nilainya dan tidak boleh
    # meledakkan batas konversi int.
    assert _classify("3_OTHER_R_VID_" + "0" * 5000 + "15") == "internet"


def test_vid_digit_unicode_bukan_bukti():
    assert _classify("3_OTHER_R_VID_١٥") == "unknown"


def test_vid_sah_tetap_internet():
    assert _classify("3_OTHER_R_VID_15") == "internet"
    assert _classify("3_OTHER_R_VID_015") == "internet"
    assert _classify("3_OTHER_R_VID_150") == "unknown"
