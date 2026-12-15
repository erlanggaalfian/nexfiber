"""Putaran 369 C/D: varbind integer pada OID teks/serial SNMP.

_decode_onu_serial meneruskan nilai apa pun ke bytes(value):
untuk integer, bytes(n) BUKAN representasi biner n melainkan
n byte NUL, jadi varbind bertipe salah dari agen rusak
(Integer32/Counter64 pada OID serial, kelas disiplin tipe
putaran 320 D1/317 D4) mengalokasikan memori sebesar nilai
integernya sebelum pemeriksaan panjang 8 byte sempat menolak
(Counter64 50 juta = alokasi 50 MB; nilai mendekati batas
Integer32/Counter64 bisa menghabiskan memori worker atau
meledak MemoryError yang tidak tertangkap tuple except-nya).

Pasangannya di _snmp_text: asOctets() yang mengembalikan
integer mengalami bytes(int) yang sama, lalu byte NUL-nya
dibersihkan menjadi spasi dan di-strip menjadi "" — klaim
teks kosong sah yang diadopsi sinkron sebagai nama/deskripsi
kosong, padahal varbindnya bertipe salah dan harus tidak
terbaca (None), dibedakan dari OctetString("") sah.

Perbaikan: hanya bytes/bytearray/memoryview yang diterima
sebagai oktet mentah (langsung maupun hasil asOctets);
tipe lain pada jalur serial hanya sah sebagai teks token
serial/hex seperti sebelumnya, dan pada _snmp_text tidak
terbaca.
"""

import tracemalloc

from pysnmp.proto.rfc1902 import Counter64, Integer32, OctetString

from app.drivers.zte_c320 import _decode_onu_serial, _snmp_text

# Cukup besar untuk terlihat di tracemalloc, cukup kecil untuk
# tidak membebani mesin tes pada kode lama.
_BIG = 20_000_000


def _peak_bytes(fn) -> int:
    tracemalloc.start()
    try:
        fn()
        return tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


def test_serial_varbind_integer_tidak_mengalokasi_sebesar_nilai():
    hasil = {}

    def jalan():
        hasil["counter"] = _decode_onu_serial(Counter64(_BIG))
        hasil["int"] = _decode_onu_serial(_BIG)

    assert _peak_bytes(jalan) < 1_000_000
    assert hasil == {"counter": None, "int": None}


def test_serial_varbind_integer_kecil_tetap_tidak_terbaca():
    assert _decode_onu_serial(Integer32(8)) is None
    assert _decode_onu_serial(8) is None
    assert _decode_onu_serial(True) is None


def test_serial_bentuk_sah_tetap_terbaca():
    raw = b"FHTT" + bytes.fromhex("C19C447C")
    assert _decode_onu_serial(raw) == "FHTTC19C447C"
    assert _decode_onu_serial(bytearray(raw)) == "FHTTC19C447C"
    assert _decode_onu_serial(OctetString(raw)) == "FHTTC19C447C"
    assert _decode_onu_serial("0x46485454c19c447c") == "FHTTC19C447C"
    assert _decode_onu_serial("FHTTC19C447C") == "FHTTC19C447C"


class _AsOctetsInteger:
    def asOctets(self):
        return _BIG


class _AsOctetsTeks:
    def asOctets(self):
        return "bukan oktet"


def test_snmp_text_asoctets_integer_tidak_terbaca_tanpa_alokasi():
    hasil = {}

    def jalan():
        hasil["nilai"] = _snmp_text(_AsOctetsInteger())

    assert _peak_bytes(jalan) < 1_000_000
    assert hasil["nilai"] is None


def test_snmp_text_asoctets_bukan_oktet_tidak_terbaca():
    assert _snmp_text(_AsOctetsTeks()) is None
    assert _snmp_text(Counter64(_BIG)) is None


def test_snmp_text_bentuk_sah_tetap_terbaca():
    assert _snmp_text(OctetString(b"Pelanggan A")) == "Pelanggan A"
    assert _snmp_text(OctetString(b"")) == ""
    assert _snmp_text(b"Pelanggan A") == "Pelanggan A"
    assert _snmp_text("Pelanggan A") == "Pelanggan A"
