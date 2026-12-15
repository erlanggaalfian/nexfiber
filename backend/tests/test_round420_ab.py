"""Putaran 420: sanitasi map uplink_ports VLAN korup.

_uplink_ports_out adalah sanitasi bersama jalur tampil, set_ports
(removed_ports), dan push_ports worker. Bentuk lama hanya menilai
pasangan teks->teks, jadi kunci bukan port dan mode di luar
tagged/untagged dari JSONB korup/warisan lolos: tampil sebagai
keadaan perangkat di respons, lalu menjadi removed_ports yang
ditolak validator worker/driver sehingga job set_vlan_ports gagal
permanen dan operator tidak bisa memperbaiki port VLAN itu.
"""

from app.services import vlan_service


def test_uplink_ports_out_melewati_kunci_bukan_port_dan_mode_asing():
    out = vlan_service._uplink_ports_out(1, {
        "gei_1/1/1": "tagged",
        "evil;cmd": "tagged",
        "gei_1/1/2": "banana",
        "gei_1/1/3": "untagged",
        5: "tagged",
        "gei_1/1/4": 7,
    })
    assert out == {"gei_1/1/1": "tagged", "gei_1/1/3": "untagged"}


def test_uplink_ports_out_kanonis_dan_duplikat_konflik_tidak_menimpa():
    # Dua ejaan port yang sama: bentuk kanonis satu kunci, mode
    # pertama yang dipertahankan (kehadiran port untuk pencabutan
    # tetap terbaca), bukan entri kedua menimpa diam-diam.
    out = vlan_service._uplink_ports_out(1, {
        "gei-1/1/1": "tagged",
        "gei_1/1/1": "untagged",
    })
    assert out == {"gei_1/1/1": "tagged"}


def test_uplink_ports_out_korup_semua_kosong():
    # Map yang isinya korup semua berarti tidak ada port terpasang
    # yang terbukti: set_ports tidak boleh mengizinkan pencabutan
    # kosong atau mengirim removed_ports karangan karenanya.
    assert vlan_service._uplink_ports_out(
        1, {"bukan-port": "tagged", "gei_1/1/1": "banana"}) == {}
