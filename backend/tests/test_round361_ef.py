"""Putaran 361 E/F: gerbang C untuk pembersihan teks SNMP.

E361-1: _snmp_text menilai tiga field metadata (nama, deskripsi,
tipe) per ONU pada sinkron metadata SNMP tiap menit, ditambah
nama profil/PON pada walk lain. Bentuk lama membangun ulang
seluruh teks dengan generator Python per karakter
(ord(c) < 32 or ord(c) == 127) walau teks perangkat hampir
selalu bersih tanpa karakter kontrol: terukur lokal 8,9 ms per
2.600 teks campuran nama/deskripsi/serial/tipe. Pembersihan
kini satu definisi _clean_snmp_text: regex terkompilasi
[\x00-\x1f\x7f] memindai di C dan teks bersih langsung
strip() (1,0 ms per 2.600 teks yang sama); teks yang memang
memuat kontrol diterjemahkan str.translate (juga C), bukan
generator per karakter. Hasil wajib persis bentuk lama,
termasuk strip Unicode dan kontrol C1 yang dipertahankan.
"""

from app.drivers import zte_c320
from app.drivers.zte_c320 import _snmp_text


class _CountingPattern:
    def __init__(self, real, counter):
        self._real = real
        self._counter = counter

    def search(self, text):
        self._counter[0] += 1
        return self._real.search(text)


def test_snmp_text_bersih_lewat_gerbang_regex(monkeypatch):
    counter = [0]
    monkeypatch.setattr(
        zte_c320, "_SNMP_CONTROL_RE",
        _CountingPattern(zte_c320._SNMP_CONTROL_RE, counter))
    assert _snmp_text("Budi Santoso") == "Budi Santoso"
    assert _snmp_text("name_Budi_zone_Wonosobo_odb_WNG-01B0102") == \
        "name_Budi_zone_Wonosobo_odb_WNG-01B0102"
    # Jalur bytes (OctetString pysnmp) memakai gerbang yang sama.
    assert _snmp_text("ONU-type-eth-4-pots-2-catv-0".encode()) == \
        "ONU-type-eth-4-pots-2-catv-0"
    assert counter[0] == 3


def test_snmp_text_hasil_tidak_berubah():
    cases = {
        "": "",
        "  Budi Santoso  ": "Budi Santoso",
        "a\tb\nc\rd\x7fe\x00f": "a b c d e f",
        "\x01\x02": "",
        # strip() Unicode lama dipertahankan apa adanya.
        "\xa0Budi\xa0": "Budi",
        # Bukan kontrol <32/127: dipertahankan, bukan dibuang.
        "a\u200bb": "a\u200bb",
        "a\x80\x9fb": "a\x80\x9fb",
        "José": "José",
        "x" * 512: "x" * 512,
    }
    for raw, expected in cases.items():
        assert _snmp_text(raw) == expected, repr(raw)
        assert _snmp_text(raw.encode()) == expected, repr(raw)
    # Byte latin-1 bukan UTF-8 sah jatuh ke latin-1 seperti lama.
    assert _snmp_text(b"caf\xe9") == "café"
    # Klaim kosong sah berbeda dari tidak terbaca.
    assert _snmp_text(b"") == ""
    assert _snmp_text(None) is None
    assert _snmp_text(True) is None
    assert _snmp_text(123) is None


def test_snmp_text_octetstring_like_tetap_terbaca():
    class _Octet:
        def asOctets(self):
            return "  WNG-01B0102\x07 ".encode()

    assert _snmp_text(_Octet()) == "WNG-01B0102"
