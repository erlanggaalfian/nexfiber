"""Putaran 514 (backend A/B): note master network pada respons
wajib kanonis seperti domain tulisnya.

Jalur tulis pool IP, ACL remote, dan profil VoIP sudah kanonis
(Field max_length=255 + clean_optional_text di skema, cermin
_validated_note di service: spasi tepi dibuang, kosong menjadi
None, karakter kontrol dan panjang mentah di atas 255 ditolak),
tetapi konstruktor respons meneruskan note tersimpan apa adanya.
Baris warisan/suntingan manual ber-spasi tepi, spasi-saja,
berkarakter kontrol, atau melebihi kolom tampil sebagai nilai
ketiga yang tidak pernah dihasilkan jalur tulis: form yang
menyimpannya kembali ditolak 422 (kontrol/panjang) atau memicu
perubahan palsu (strip), pola zone/splitter putaran 508 dan
gateway pool putaran 511. Di luar domain tulis bukan nilai sah,
jadi None, bukan teks terpotong karangan.
"""

from types import SimpleNamespace

from app.services.network_master_service import _pool_out


def _pool(note, cidr="10.0.0.0/30"):
    return SimpleNamespace(
        id=1, name="WAN", cidr=cidr, kind="wan", olt_id=None,
        gateway=None, note=note)


def _acl(note):
    from app.services.network_master_service import _acl_out

    return _acl_out(SimpleNamespace(
        id=2, name="ACL", cidr="10.0.0.0/24", purpose="wan",
        olt_id=None, note=note))


def _voip(note):
    from app.services.network_master_service import _voip_out

    return _voip_out(SimpleNamespace(
        id=3, name="SIP", sip_server="10.0.0.50", sip_port=5060,
        codecs=["G.711"], olt_id=None, is_default=False, note=note))


def test_note_pool_dikanonisasi_saat_dibaca():
    assert _pool_out(_pool("  Catatan pool  "), set()).note == "Catatan pool"
    assert _pool_out(_pool("Catatan pool"), set()).note == "Catatan pool"
    assert _pool_out(_pool(None), set()).note is None
    assert _pool_out(_pool("x" * 255), set()).note == "x" * 255


def test_note_pool_kosong_dan_di_luar_domain_jadi_none():
    for raw in ("", "   ", "Catatan\x01pool", "baris\nbaru",
                "\nCatatan\n", "x" * 256, " " + "x" * 255, 42):
        assert _pool_out(_pool(raw), set()).note is None


def test_note_pool_ipv6_warisan_dikanonisasi_saat_dibaca():
    out = _pool_out(_pool("  Catatan lama  ", cidr="fd00::/64"), set())
    assert out.note == "Catatan lama"
    out = _pool_out(_pool("   ", cidr="fd00::/64"), set())
    assert out.note is None


def test_note_acl_dikanonisasi_saat_dibaca():
    assert _acl("  Catatan ACL  ").note == "Catatan ACL"
    assert _acl("Catatan ACL").note == "Catatan ACL"
    assert _acl(None).note is None
    for raw in ("", "   ", "Catatan\x7fACL", "baris\nbaru",
                "x" * 256, 42):
        assert _acl(raw).note is None


def test_note_voip_dikanonisasi_saat_dibaca():
    assert _voip("  Catatan VoIP  ").note == "Catatan VoIP"
    assert _voip("Catatan VoIP").note == "Catatan VoIP"
    assert _voip(None).note is None
    for raw in ("", "   ", "Catatan\x01VoIP", "baris\nbaru",
                "x" * 256, 42):
        assert _voip(raw).note is None
