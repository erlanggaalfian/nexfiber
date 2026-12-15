"""Putaran 367 E/F: gerbang cepat _csv_safe ekspor Configured.

Ekspor CSV menilai _csv_safe atas 20 sel per baris sampai
50.000 baris (1 juta sel). Bentuk lama menjalankan
cell.lstrip(...) yang mengalokasikan string baru untuk setiap
sel, padahal sel yang karakter pertamanya bukan whitespace
maupun penanda formula (= + - @) tidak mungkin berubah:
lstrip tidak membuang apa pun dan stripped[:1] bukan penanda.
Terukur lokal: 350 ribu sel campuran 186 ms bentuk lama,
gerbang karakter pertama 91 ms; potong ekspor 5.000 baris
190 ms per jalan. Sel berawalan whitespace/formula tetap
melewati penilaian lama persis (lstrip + regex angka), jadi
netralisasi injeksi formula tidak berubah.
"""

from app.services.onu_service import _csv_safe


class _CountingStr(str):
    """String yang menghitung panggilan lstrip."""

    lstrips = 0

    def lstrip(self, chars=None):
        type(self).lstrips += 1
        return super().lstrip(chars)


def test_csv_safe_sel_polos_tanpa_lstrip():
    _CountingStr.lstrips = 0
    for cell in ("ZTEG00000001", "Pelanggan Budi", "Wonosobo",
                 "online", "10Mbps", "1/2", ""):
        assert _csv_safe(_CountingStr(cell)) == cell
    assert _CountingStr.lstrips == 0


def test_csv_safe_semantik_tidak_berubah():
    cases = {
        "": "",
        "Budi": "Budi",
        # Formula dinetralkan, termasuk sesudah whitespace awal.
        "=cmd|' /C calc'!A0": "'=cmd|' /C calc'!A0",
        " =cmd": "' =cmd",
        "\t+cmd": "'\t+cmd",
        "\r\n@SUM(A1)": "'\r\n@SUM(A1)",
        "\v-f(x)": "'\v-f(x)",
        "\f=g": "'\f=g",
        # Angka polos bukan formula (Rx negatif, laju bertanda).
        "-22,8": "-22,8",
        "-22.8": "-22.8",
        "+10": "+10",
        " -22,8": " -22,8",
        # Bukan angka polos: tetap dinetralkan.
        "-22,8x": "'-22,8x",
        "-": "'-",
        "@": "'@",
        # Whitespace awal tanpa formula dibiarkan apa adanya.
        "  Budi": "  Budi",
        "\t": "\t",
    }
    for raw, expected in cases.items():
        assert _csv_safe(raw) == expected, repr(raw)
