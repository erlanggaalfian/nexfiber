"""Putaran 624 backend: Rx artefak baris perhatian Dashboard.

AttentionRow hanya memakai FiniteFloat, sedangkan OnuRow dan
SignalPoint menilai Rx lewat valid_rx_dbm (satu definisi domain
Rx di core.signal). Baris perhatian berstatus los/offline bisa
membawa artefak warisan Rx >= 0 (sentinel belum terukur) atau
di bawah -40 dBm: Dashboard menampilkannya sebagai bacaan
nyata, padahal daftar Configured untuk ONU yang sama menjawab
tanpa bacaan (strip) dan bucket-nya los. Query perhatian
memang memilih kolom rx mentah untuk baris halaman, jadi
penyaringan domainnya wajib di skema respons ini juga.
"""

from decimal import Decimal

from app.schemas.dashboard import AttentionRow


def _row(rx):
    return AttentionRow(
        onu_id=1, serial_number="FHTT0123ABCD", customer_name=None,
        status="los", admin_state="enabled", kind="los",
        rx_power_dbm=rx, last_down_reason=None, last_down_at=None,
        olt_id=1, olt_name="OLT A", slot=1, port=1)


def test_rx_artefak_barisan_perhatian_tanpa_bacaan():
    # Sentinel 0 dan nilai positif bukan daya terima GPON;
    # di bawah lantai -40 dBm juga artefak belum terukur.
    assert _row(Decimal("0.00")).rx_power_dbm is None
    assert _row(Decimal("5.00")).rx_power_dbm is None
    assert _row(Decimal("-40.01")).rx_power_dbm is None
    assert _row(Decimal("NaN")).rx_power_dbm is None
    assert _row(Decimal("Infinity")).rx_power_dbm is None
    assert _row(None).rx_power_dbm is None


def test_rx_sah_barisan_perhatian_tidak_berubah():
    # Batas domain yang sama dengan valid_rx_dbm: -40 sampai
    # di bawah 0, termasuk Rx kelewat kuat -7 yang memang
    # bucket critical dan alasan baris ini masuk perhatian.
    assert _row(Decimal("-40.00")).rx_power_dbm == -40.0
    assert _row(Decimal("-22.80")).rx_power_dbm == -22.8
    assert _row(Decimal("-7.00")).rx_power_dbm == -7.0
    assert _row(Decimal("-0.01")).rx_power_dbm == -0.01
