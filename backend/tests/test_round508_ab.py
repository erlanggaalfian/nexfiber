"""Putaran 508 (backend A/B): teks opsional zone/splitter pada
respons wajib kanonis seperti domain tulisnya.

Jalur tulis sudah kanonis (external_id zone dan location/notes
splitter lewat _clean_optional_text, code splitter lewat
_canonical_splitter_code huruf besar ber-dash), tetapi _zone_out
dan _splitter_out meneruskan nilai tersimpan apa adanya. Baris
warisan/suntingan manual ber-spasi tepi, spasi-saja, berkarakter
kontrol, atau code huruf kecil tampil sebagai nilai ketiga yang
tidak pernah dihasilkan jalur tulis: form yang menyimpannya
kembali ditolak 422 (kontrol) atau memicu perubahan palsu
(strip/kapitalisasi), pola connection_note putaran 499 dan
bounded_text_or_none putaran 448. Di luar domain tulis bukan
nilai sah, jadi None, bukan teks terpotong karangan.
"""

from types import SimpleNamespace

from app.services.master_data_service import _splitter_out, _zone_out


def _zone(external_id):
    return SimpleNamespace(
        id=1, owner_id=2, name="Gedang", external_id=external_id,
        latitude=None, longitude=None)


def _splitter(**overrides):
    base = dict(
        id=1, name="ODP Gedang", code="WNG-01B0101", type="odp",
        ratio="1:8", capacity=8, zone_id=1, parent_id=None,
        olt_id=None, pon_port_id=None, location="Gedang A",
        latitude=None, longitude=None, insertion_loss_db=None,
        notes="Catatan")
    base.update(overrides)
    return SimpleNamespace(**base)


def test_external_id_zone_dikanonisasi_saat_dibaca():
    assert _zone_out(_zone("  EXT-1  "), 0, 0).external_id == "EXT-1"
    assert _zone_out(_zone("EXT-1"), 0, 0).external_id == "EXT-1"
    assert _zone_out(_zone(None), 0, 0).external_id is None


def test_external_id_zone_kosong_dan_di_luar_domain_jadi_none():
    for raw in ("", "   ", "EXT\x01-1", "EXT\n1", 42):
        assert _zone_out(_zone(raw), 0, 0).external_id is None


def test_teks_splitter_dikanonisasi_saat_dibaca():
    out = _splitter_out(
        _splitter(code=" wng-01b0101 ", location="  Gedang A  ",
                  notes="  Catatan  "),
        "Gedang", None, 0)
    assert out.code == "WNG-01B0101"
    assert out.location == "Gedang A"
    assert out.notes == "Catatan"


def test_code_bebas_splitter_huruf_besar_saat_dibaca():
    out = _splitter_out(_splitter(code=" odp-a "), "Gedang", None, 0)
    assert out.code == "ODP-A"


def test_teks_splitter_kosong_dan_di_luar_domain_jadi_none():
    out = _splitter_out(
        _splitter(code="   ", location="", notes="   "),
        "Gedang", None, 0)
    assert out.code is None
    assert out.location is None
    assert out.notes is None

    out = _splitter_out(
        _splitter(code="WNG\x01", location="Gedang\x7fA",
                  notes="baris\nbaru"),
        "Gedang", None, 0)
    assert out.code is None
    assert out.location is None
    assert out.notes is None

    out = _splitter_out(
        _splitter(code=42, location=42, notes=42), "Gedang", None, 0)
    assert out.code is None
    assert out.location is None
    assert out.notes is None


def test_teks_splitter_sah_tetap_apa_adanya():
    out = _splitter_out(_splitter(), "Gedang", None, 0)
    assert out.code == "WNG-01B0101"
    assert out.location == "Gedang A"
    assert out.notes == "Catatan"
    out = _splitter_out(
        _splitter(code=None, location=None, notes=None),
        "Gedang", None, 0)
    assert out.code is None
    assert out.location is None
    assert out.notes is None
