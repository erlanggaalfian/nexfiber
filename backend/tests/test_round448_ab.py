"""Putaran 448 A/B: teks kartu OLT JSONB di luar domain parser.

Kartu hidup di JSONB olts.cards tanpa constraint isi.
Parser driver membatasi cfg_type/real_type/status 32
karakter dan hardware/software version 50 karakter
(_parse_cards/_bounded_text/_version_text), tetapi
OltCardOut menerima kelima field teks itu sebagai str
polos: baris warisan atau suntingan manual berteks raksasa
lolos apa adanya ke respons Detail OLT (ukuran respons
tumbuh mengikuti JSONB, bukan domain kartu; jumlah kartu
sudah terplafon slot 0..64 sejak putaran 437), dan nilai
bukan-teks (angka/objek) menggagalkan validasi sehingga
seluruh kartu dibuang _cards_parsed padahal slot dan
beban CPU/RAM-nya sah. Di luar domain bukan bacaan:
field itu menjadi None, pola PercentFloat putaran 368 dan
bounded_int_or_none putaran 371, kartu tetap tampil.
"""

from app.schemas.olt import OltCardOut
from app.services.olt_service import _cards_parsed


def test_teks_kartu_raksasa_menjadi_tanpa_bacaan():
    card = OltCardOut(
        slot=3, cfg_type="G" * 10_000, real_type="R" * 33,
        hardware_version="H" * 51, software_version="1" * 51,
        status="S" * 33, port_count=16, cpu_pct=42.5)
    assert card.slot == 3
    assert card.cfg_type is None
    assert card.real_type is None
    assert card.hardware_version is None
    assert card.software_version is None
    assert card.status is None
    assert card.port_count == 16
    assert card.cpu_pct == 42.5


def test_teks_kartu_bukan_teks_dan_kontrol_tanpa_bacaan():
    card = OltCardOut(
        slot=1, cfg_type=123, real_type={"x": 1},
        hardware_version="V1.0\x00", software_version="   ",
        status=True)
    assert card.cfg_type is None
    assert card.real_type is None
    assert card.hardware_version is None
    assert card.software_version is None
    assert card.status is None


def test_teks_kartu_batas_dan_sah_tetap():
    card = OltCardOut(
        slot=0, cfg_type="G" * 32, real_type="R" * 32,
        hardware_version="H" * 50, software_version="V" * 50,
        status="s" * 32)
    assert card.cfg_type == "G" * 32
    assert card.real_type == "R" * 32
    assert card.hardware_version == "H" * 50
    assert card.software_version == "V" * 50
    assert card.status == "s" * 32
    card = OltCardOut(slot=2, cfg_type=" GTGO ", status="inservice")
    assert card.cfg_type == "GTGO"
    assert card.status == "inservice"


def test_kartu_teks_korup_tidak_dibuang_seluruhnya():
    cards, invalid = _cards_parsed(448001, [{
        "slot": 3, "cfg_type": "G" * 10_000, "status": 123,
        "port_count": 16, "cpu_pct": 42.5, "ram_pct": 55.0,
    }])
    assert invalid == 0
    assert len(cards) == 1
    assert cards[0].cfg_type is None
    assert cards[0].status is None
    assert cards[0].port_count == 16
    assert cards[0].cpu_pct == 42.5
