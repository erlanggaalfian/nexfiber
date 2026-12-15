"""Putaran 432 area A (API) + B (lapisan data).

B432-1: routes VPN tersimpan (JSONB) hanya dinilai bentuknya
di constraint DB (array string); jalur baca _route_networks
sebelumnya hanya mem-parse IPv4Network longgar. Baris
warisan/suntingan manual berisi route bukan unicast
(0.0.0.0/0, loopback, multicast), duplikat, atau daftar
melewati plafon tulis 32 lolos apa adanya ke semua konsumen
baca: _out (respons daftar), _ccd_content (iroute CCD),
_apply_routes (sudo route replace per entri, termasuk route
default lewat tunnel_ip), dan cek overlap (0.0.0.0/0 tunnel
lain menelan semua route baru). Jalur tulis _validate_routes
menolak bukan-unicast, mendedupe, dan memplafon 32; jalur
baca harus menilai dengan definisi yang sama
(normalize_ipv4_network), sambil tetap melebarkan host-bits
warisan seperti sebelumnya (192.168.1.5/24 -> 192.168.1.0/24).
"""

from app.services import vpn_service


def test_b432_1_route_bukan_unicast_dilewati():
    nets = vpn_service._route_networks([
        "0.0.0.0/0", "127.0.0.0/8", "224.0.0.0/4",
        "240.0.0.0/4", "10.20.0.0/24",
    ])
    assert [str(n) for n in nets] == ["10.20.0.0/24"]


def test_b432_1_ccd_tidak_memuat_iroute_default():
    content = vpn_service._ccd_content(
        ["0.0.0.0/0", "10.20.0.0/24"])
    assert content == "iroute 10.20.0.0 255.255.255.0\n"


def test_b432_1_duplikat_runtuh_ke_satu():
    # Dua ejaan network yang sama sesudah pelebaran host-bits
    # juga satu route, bukan dua spawn sudo/iroute.
    nets = vpn_service._route_networks([
        "10.20.0.0/24", "10.20.0.0/24", "10.20.0.5/24",
        "10.21.0.0/24",
    ])
    assert [str(n) for n in nets] == [
        "10.20.0.0/24", "10.21.0.0/24"]


def test_b432_1_plafon_32_route_sah_pertama():
    raw = [f"10.{i}.0.0/24" for i in range(100)]
    nets = vpn_service._route_networks(raw)
    assert len(nets) == 32
    assert str(nets[0]) == "10.0.0.0/24"
    assert str(nets[-1]) == "10.31.0.0/24"
