"""Putaran 561 C/D: bukti VID pada nama WAN OTHER harus persis.

Klasifikasi WAN PPPoE service list OTHER (bentuk SmartOLT ONU
7266) menerima VID di nama sebagai bukti VLAN internet, tetapi
pemeriksaannya substring: nama VID_150 mengandung substring
"VID_15", jadi koneksi OTHER di VLAN 150 terbaca internet
VLAN 15 dan jalur tulis boleh menyentuhnya padahal buktinya
menunjuk VLAN lain. Kelas yang sama dengan lubang klasifikasi
WAN 7266: koneksi bukan-internet dinilai internet.
"""

from app.services import genieacs_service as acs


def test_vid_nama_harus_persis_bukan_awalan():
    # VLAN node terbaca 150, internet 15: nama VID_150 bukan
    # bukti VID_15.
    assert acs.wan_classification(
        "3_OTHER_R_VID_150", "OTHER", 150,
        mgmt_vlan=100, internet_vlan=15,
        username="user1", kind="ppp") == "unknown"
    # Cabang tanpa internet_vlan diketahui: VLAN node 15 tetapi
    # nama menyatakan VID_150, bukti nama dan VLAN bertentangan.
    assert acs.wan_classification(
        "3_OTHER_R_VID_150", "OTHER", 15,
        mgmt_vlan=100, internet_vlan=None,
        username="user1", kind="ppp") == "unknown"
    # Bentuk sah 7266 tetap internet, termasuk VID berawalan nol.
    assert acs.wan_classification(
        "3_OTHER_R_VID_15", "OTHER", 15,
        mgmt_vlan=100, internet_vlan=15,
        username="user1", kind="ppp") == "internet"
    assert acs.wan_classification(
        "3_OTHER_R_VID_015", "OTHER", None,
        mgmt_vlan=100, internet_vlan=15,
        username="user1", kind="ppp") == "internet"
    assert acs.wan_classification(
        "3_OTHER_R_VID_150", "OTHER", 150,
        mgmt_vlan=100, internet_vlan=150,
        username="user1", kind="ppp") == "internet"
