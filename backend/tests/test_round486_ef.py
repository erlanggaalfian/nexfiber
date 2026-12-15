"""Putaran 486 E/F: kanonisasi filter tipe ONU Configured satu lintasan.

_apply_onu_type_filter_result menilai keberadaan dari himpunan
lower ejaan tersimpan, lalu untuk TIAP tipe yang diminta memindai
ulang seluruh daftar ejaan tersimpan dengan strip+lower per
perbandingan. Filter Configured menerima sampai 200 nilai tipe,
dan cabang keberadaan mengembalikan tiap ejaan berbeda (katalog
plus varian huruf/spasi device), jadi kerja validasi tumbuh
kuadratik terhadap (tipe diminta x ejaan tersimpan) pada tiap
muat Configured/ekspor berfilter tipe. Pengelompokan ejaan per
lower sekali di awal memberi hasil yang sama persis.
"""
import pytest

from app.core.exceptions import NotFoundError
from app.services import onu_service


class _CountingNames(list):
    """Daftar ejaan yang menghitung berapa kali ia diiterasi."""

    def __init__(self, values):
        super().__init__(values)
        self.iterations = 0

    def __iter__(self):
        self.iterations += 1
        return super().__iter__()


def test_kanonisasi_tipe_memindai_ejaan_tersimpan_sekali():
    found = _CountingNames(
        ["F609", " f609", "HG8145V5", "hg8145v5 ", "ALL-ONT"])
    filters = {"onu_types": ["f609", "HG8145V5", "all-ont", "none"],
               "onu_type": None}
    onu_service._apply_onu_type_filter_result(
        filters, ["f609", "HG8145V5", "all-ont"], found)
    # Hasil sama seperti bentuk lama: none di depan, lalu ejaan
    # tersimpan terurut per tipe mengikuti urutan permintaan.
    assert filters["onu_types"] == [
        "none", " f609", "F609", "HG8145V5", "hg8145v5 ", "ALL-ONT"]
    assert found.iterations == 1


def test_kanonisasi_tipe_tunggal_dan_hantu_tetap_sama():
    filters = {"onu_types": None, "onu_type": "f609"}
    onu_service._apply_onu_type_filter_result(
        filters, ["f609"], ["F609", "f609", "F609"])
    assert filters["onu_types"] == ["F609", "f609"]
    assert filters["onu_type"] is None

    with pytest.raises(NotFoundError, match="ONU type HANTU not found"):
        onu_service._apply_onu_type_filter_result(
            {"onu_types": ["HANTU"], "onu_type": None},
            ["HANTU"], ["F609"])
