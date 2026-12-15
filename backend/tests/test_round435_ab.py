"""Putaran 435 A/B: duplikat JSONB codecs VoIP pada jalur baca.

Jalur tulis (skema VoipProfileIn/Patch max_length=3 + validator
_codecs, gerbang service _validate_voip_values) mendedupe codec dan
memplafonnya tiga, tetapi constraint DB ck_voip_profiles_codecs
hanya membatasi anggota pada katalog G.711/G.729/G.722, bukan
keunikan atau panjang array. Baris warisan/suntingan manual karena
itu bisa menyimpan codec sah yang sama berulang tanpa batas, dan
_codecs_out meneruskannya apa adanya ke respons daftar/detail
VoIP: ukuran respons tumbuh mengikuti panjang JSONB, bukan jumlah
codec unik (maksimum 3), dan UI menampilkan codec yang sama
berkali-kali seolah pilihan berbeda.
"""

from app.services.network_master_service import _codecs_out


def test_codecs_out_duplikat_jsonb_didedupe_urutan_pertama():
    raw = ["G.729"] + ["G.711"] * 10_000 + ["G.729"] * 10_000 + ["G.722"]
    assert _codecs_out(raw) == ["G.729", "G.711", "G.722"]


def test_codecs_out_anggota_asing_dan_bentuk_korup_tetap_dibuang():
    assert _codecs_out(["G.999", "G.711", None, 711, "G.711"]) == ["G.711"]
    assert _codecs_out("G.711") == []
    assert _codecs_out(None) == []
    assert _codecs_out([]) == []
