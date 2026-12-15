"""Putaran 608: alias notasi MAC laporan ONU adalah klaim yang sama.

Kunci duplikat mac_block sudah memakai bentuk kolon kanonis
(putaran 224/599), tetapi perbandingan barisnya memakai token
mentah: MAC yang sama dalam bentuk titik ZTE dan bentuk kolon,
atau dengan alias field yang sama (VLAN/vport berawalan nol,
tipe beda huruf), dinilai konflik dan dikeluarkan dari tabel
padahal klaimnya identik. Klaim yang benar-benar berbeda
(VLAN/port/vport lain) tetap konflik dan dikeluarkan.
"""

from app.drivers import onu_report

_OTHER = "0011.2233.4466 300 Dynamic eth_0/2 vport 3\n"


def test_mac_notasi_titik_dan_kolon_identik_satu_baris():
    macs = ("0011.2233.4455 100 Dynamic eth_0/1 vport 1\n"
            "00:11:22:33:44:55 100 Dynamic eth_0/1 vport 1\n"
            + _OTHER)
    body = onu_report.mac_block(macs)
    assert body.count("00:11:22:33:44:55") == 1
    assert "00:11:22:33:44:66" in body


def test_mac_huruf_besar_kecil_identik_satu_baris():
    macs = ("00:11:22:33:44:AA 100 Dynamic eth_0/1 vport 1\n"
            "00:11:22:33:44:aa 100 Dynamic eth_0/1 vport 1\n"
            + _OTHER)
    body = onu_report.mac_block(macs)
    assert body.count("00:11:22:33:44:aa") == 1
    assert "00:11:22:33:44:66" in body


def test_mac_alias_field_identik_satu_baris():
    macs = ("0011.2233.4455 0100 Dynamic eth_0/01 vport 01\n"
            "0011.2233.4455 100 dynamic eth_0/1 vport 1\n"
            + _OTHER)
    body = onu_report.mac_block(macs)
    assert body.count("00:11:22:33:44:55") == 1
    assert "00:11:22:33:44:66" in body


def test_mac_notasi_alias_tetapi_klaim_berbeda_tetap_konflik():
    macs = ("0011.2233.4455 100 Dynamic eth_0/1 vport 1\n"
            "00:11:22:33:44:55 200 Dynamic eth_0/1 vport 1\n"
            + _OTHER)
    body = onu_report.mac_block(macs)
    assert "00:11:22:33:44:55" not in body
    assert "00:11:22:33:44:66" in body
