"""Putaran 599: alias port eth laporan ONU dikanoniskan.

Token port eth_0/01 dan ETH_0/1 menunjuk UNI yang sama dengan
eth_0/1, tetapi kunci duplikat laporan LAN/VLAN memakai token
mentah: dua klaim bertentangan untuk port yang sama tampil
bersamaan, bukan dikeluarkan sebagai konflik seperti ejaan
persisnya (putaran 224). Alias identik juga tampil dua baris.
"""

from app.drivers import onu_report


def test_lan_alias_berkonflik_dikeluarkan():
    table = ("eth_0/01 auto unlock 1632 3\n"
             "ETH_0/1 100 lock 1518 9\n"
             "eth_0/2 1000 unlock 1632 1\n")
    body = onu_report.lan_block(table)
    assert "eth_0/1" not in body
    assert "eth_0/01" not in body
    assert "eth_0/2" in body


def test_lan_alias_identik_satu_baris_kanonis():
    blocks = ("Interface: eth_0/01\n"
              "Speed config: auto\n"
              "Admin status: unlock\n"
              "Max frame: 1632\n"
              "Status changes: 3\n"
              "Interface: ETH_0/1\n"
              "Speed config: auto\n"
              "Admin status: unlock\n"
              "Max frame: 1632\n"
              "Status changes: 3\n")
    body = onu_report.lan_block(blocks)
    assert body.count("eth_0/1") == 1
    assert "eth_0/01" not in body
    assert "ETH_0/1" not in body


def test_vlan_alias_berkonflik_dikeluarkan():
    vlan = ("eth_0/01 access 100 0 100\n"
            "ETH_0/1 trunk 200 0 200\n"
            "eth_0/2 access 300 0 300\n")
    body = onu_report.vlan_block(vlan, "")
    assert "eth_0/1" not in body
    assert "eth_0/01" not in body
    assert "eth_0/2" in body


def test_mac_alias_port_identik_satu_baris_kanonis():
    macs = ("0011.2233.4455 100 Dynamic eth_0/01 vport 1\n"
            "0011.2233.4455 100 Dynamic ETH_0/1 vport 1\n")
    body = onu_report.mac_block(macs)
    assert body.count("00:11:22:33:44:55") == 1
    assert "eth_0/1" in body
    assert "eth_0/01" not in body
