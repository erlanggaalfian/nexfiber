"""Putaran 616 backend: layout tipe ONU tidak dikarang dari token rusak.

_ONU_TYPE_LAYOUT_RE memakai \\d (digit Unicode ikut) tanpa batas
token: nama perangkat ``...-catv-1x`` terbaca catv True,
``xeth-4-pots-2-catv-0`` terbaca layout utuh, dan digit Arab
``eth-٤-pots-٢-catv-١`` terparse int(). Layout karangan itu
tersimpan ke katalog tipe ONU (eth_ports/voip_ports/catv) dari
sinkron inventaris. Bentuk sahnya token utuh
``eth-<n>-pots-<n>-catv-<n>`` digit ASCII, boleh diikuti
pemisah seperti ``-rev2``.
"""

from app.services.master_data_service import _ONU_TYPE_LAYOUT_RE


def test_catv_berakhiran_huruf_ditolak():
    assert _ONU_TYPE_LAYOUT_RE.search("ONU-type-eth-4-pots-2-catv-1x") is None


def test_eth_menempel_huruf_ditolak():
    assert _ONU_TYPE_LAYOUT_RE.search("xeth-4-pots-2-catv-0") is None


def test_digit_unicode_ditolak():
    assert _ONU_TYPE_LAYOUT_RE.search("ONU-type-eth-٤-pots-٢-catv-١") is None


def test_layout_sah_tetap_terbaca():
    m = _ONU_TYPE_LAYOUT_RE.search("ONU-type-eth-4-pots-2-catv-0")
    assert m is not None and m.groups() == ("4", "2", "0")
    m = _ONU_TYPE_LAYOUT_RE.search("ONU-type-eth-8-pots-0-catv-1-rev2")
    assert m is not None and m.groups() == ("8", "0", "1")
