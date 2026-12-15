"""Putaran 423: sanitasi daftar uplink_ports OLT korup.

Driver hanya menyimpan nama hasil validate_uplink_name
(gei/xgei kanonis), tetapi _uplink_ports_out OLT hanya menyaring
teks: string korup/warisan (deskripsi operator, kosong, perintah)
tampil sebagai port uplink di Detail OLT dan membuat daftar
known_uplinks tidak kosong, sehingga set_port_config dan
set_vlan_ports menolak port sah mana pun 422 (tidak ada di
daftar) dan operator terkunci. Pola putaran 420 untuk map VLAN.
"""

from app.services import olt_service


def test_uplink_ports_out_olt_melewati_nama_bukan_port():
    out = olt_service._uplink_ports_out(7, [
        "gei_1/1/1", "Uplink utama", "", "evil;cmd",
        "gpon-olt_1/1/1", "gei_1/1/2", 5, None,
    ])
    assert out == ["gei_1/1/1", "gei_1/1/2"]


def test_uplink_ports_out_olt_kanonis_dan_dedupe():
    out = olt_service._uplink_ports_out(7, [
        "gei-1/1/1", "gei_1/1/1", "XGEI-1/2/1", "xgei_1/2/1",
    ])
    assert out == ["gei_1/1/1", "xgei_1/2/1"]


def test_uplink_ports_out_olt_korup_semua_kosong():
    # Semua korup berarti daftar uplink tidak terbukti: gerbang
    # known_uplinks harus longgar (kosong), bukan mengunci port sah.
    assert olt_service._uplink_ports_out(
        7, ["bukan-port", "", "ge-0/0/1"]) == []
