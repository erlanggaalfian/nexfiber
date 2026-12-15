"""Putaran 538 (backend A/B): nama master network dan sip_server
pada respons wajib kanonis seperti domain tulisnya.

Jalur tulis pool IP, ACL remote, dan profil VoIP sudah kanonis
(name lewat clean_name/_validated_name: spasi tepi dibuang, kosong
dan karakter kontrol dan hasil di atas 100 ditolak; sip_server
lewat _sip_server: spasi tepi dan titik akar FQDN dibuang, host
tidak sah/loopback ditolak), tetapi konstruktor respons
meneruskan nilai tersimpan apa adanya. Baris warisan/suntingan
manual ber-spasi tepi tampil sebagai nilai yang tidak pernah
dihasilkan jalur tulis: form yang menyimpannya kembali memicu
perubahan palsu (strip) atau ditolak 422 (kontrol/panjang),
pola note putaran 514 dan nama master putaran 532. Field wajib
di luar domain tulis tampil apa adanya: tidak boleh menjadi None
atau dikarang, dan barisnya tidak boleh hilang dari daftar.
"""

from types import SimpleNamespace

from app.services.network_master_service import _acl_out, _pool_out, _voip_out


def _pool(name, cidr="10.0.0.0/30"):
    return SimpleNamespace(
        id=1, name=name, cidr=cidr, kind="wan", olt_id=None,
        gateway=None, note=None)


def _acl(name):
    return _acl_out(SimpleNamespace(
        id=2, name=name, cidr="10.0.0.0/24", purpose="wan",
        olt_id=None, note=None))


def _voip(name="SIP", sip_server="10.0.0.50"):
    return _voip_out(SimpleNamespace(
        id=3, name=name, sip_server=sip_server, sip_port=5060,
        codecs=["G.711"], olt_id=None, is_default=False, note=None))


def test_nama_master_network_dikanonisasi_saat_dibaca():
    assert _pool_out(_pool("  WAN utama  "), set()).name == "WAN utama"
    assert _acl("  ACL WAN  ").name == "ACL WAN"
    assert _voip(name="  SIP utama  ").name == "SIP utama"
    # Cabang pool IPv6 warisan memakai nama kanonis yang sama.
    out = _pool_out(_pool("  Pool lama  ", cidr="fd00::/64"), set())
    assert out.name == "Pool lama"
    # Nama sah tidak berubah.
    assert _pool_out(_pool("WAN"), set()).name == "WAN"
    assert _acl("ACL").name == "ACL"
    assert _voip(name="SIP").name == "SIP"


def test_nama_master_network_di_luar_domain_tampil_apa_adanya():
    # Nama wajib tidak boleh menjadi None/dikarang: baris warisan
    # kosong, spasi-saja, berkontrol, atau hasil strip di atas 100
    # tetap tampil apa adanya supaya operator bisa memperbaikinya.
    for raw in ("", "   ", "WAN\x01utama", "baris\nbaru", "x" * 101):
        assert _pool_out(_pool(raw), set()).name == raw
        assert _acl(raw).name == raw
        assert _voip(name=raw).name == raw


def test_sip_server_dikanonisasi_saat_dibaca():
    assert _voip(sip_server="  sip.example.id  ").sip_server == \
        "sip.example.id"
    # Titik akar FQDN bentuk kanonisnya tanpa titik akar, sama
    # seperti jalur tulis (normalize_host_token).
    assert _voip(sip_server="sip.example.id.").sip_server == \
        "sip.example.id"
    assert _voip(sip_server="  10.0.0.50  ").sip_server == "10.0.0.50"
    assert _voip(sip_server="sip.example.id").sip_server == \
        "sip.example.id"


def test_sip_server_di_luar_domain_tampil_apa_adanya():
    # Field wajib: host mustahil/loopback/berkontrol/melebihi kolom
    # tidak dikarang menjadi server lain dan tidak menjadi None.
    for raw in ("999.999.999.999", "127.0.0.1", "localhost",
                "sip server", "sip\x01.example.id", "x" * 256, ""):
        assert _voip(sip_server=raw).sip_server == raw
