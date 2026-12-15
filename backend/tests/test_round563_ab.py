"""Putaran 563 A/B: identitas warisan di OnuRow tampil mentah
padahal jalur tulisnya kanonis dan permukaan lain sudah
dikanonisasi.

Serial ONU disimpan uppercase tanpa spasi tepi
(core.serial.normalize_serial; LogRow/AttentionRow putaran
557), nama OLT di-strip maks 100 (OltOut 541, join
SpeedProfileRow 554), nama zona/splitter/profil kecepatan
di-strip maks 100 kolomnya (clean_name), tipe ONU kolom
String(50) token CLI tanpa spasi tepi, dan last_down_reason
opsional mengikuti AttentionRow (bounded_text_or_none:
spasi-saja/berkontrol menjadi None). Tetapi OnuRow (daftar
Configured dan, lewat warisan, Detail ONU) meneruskan
semuanya apa adanya: baris warisan ber-spasi tepi/huruf kecil
tampil bukan bentuk yang dipakai pencarian/filter/prefill,
tidak konsisten dengan LogRow/AttentionRow untuk entitas
yang sama. Pola required_text_out/serial_out: nilai sah
dikanonisasi, nilai di luar domain tulis tampil apa adanya
(baris tidak hilang, identitas tidak dikarang).
"""

from app.schemas.onu import OnuRow
from app.services import onu_service


def _row(**over):
    base = dict(
        id=3, serial_number="FHTT0123ABCD", name=None,
        customer_name="Pelanggan", customer_id="CUST-1",
        olt_id=2, olt_name="OLT-WNG", slot=1, port=1,
        onu_index=7, onu_type="HG8145V5", status="online",
        config_state="success", admin_state="enabled",
        rx_power_dbm=-20.0, olt_rx_power_dbm=None,
        download_profile_name="HFA_Lite",
        upload_profile_name="HFA_Lite", vlan_number=100,
        zone_name="WNG", splitter_name="WNG-01B0102",
        last_seen_at=None, last_down_at=None,
        last_down_reason="los")
    return OnuRow(**{**base, **over})


def test_onu_row_identity_canonical():
    row = _row(
        serial_number=" fhtt0123abcd ", olt_name="  OLT-WNG ",
        onu_type="  HG8145V5 ",
        download_profile_name="  HFA_Lite ",
        upload_profile_name=" HFA_Lite  ",
        zone_name="  WNG ", splitter_name=" WNG-01B0102  ",
        last_down_reason="  dying_gasp ")
    assert row.serial_number == "FHTT0123ABCD"
    assert row.olt_name == "OLT-WNG"
    assert row.onu_type == "HG8145V5"
    assert row.download_profile_name == "HFA_Lite"
    assert row.upload_profile_name == "HFA_Lite"
    assert row.zone_name == "WNG"
    assert row.splitter_name == "WNG-01B0102"
    assert row.last_down_reason == "dying_gasp"


def test_onu_row_identity_outside_write_domain_kept():
    # Di luar domain tulis: tampil apa adanya, baris tidak hilang.
    row = _row(
        serial_number="SN-legacy-1", olt_name="   ",
        onu_type="   ", download_profile_name="x" * 101,
        upload_profile_name=None, zone_name="   ",
        splitter_name="WNG\n01", last_down_reason="   ")
    assert row.serial_number == "SN-legacy-1"
    assert row.olt_name == "   "
    assert row.onu_type == "   "
    assert row.download_profile_name == "x" * 101
    assert row.upload_profile_name is None
    assert row.zone_name == "   "
    assert row.splitter_name == "WNG\n01"
    # Opsional: spasi-saja bukan alasan, menjadi None seperti
    # AttentionRow untuk field yang sama.
    assert row.last_down_reason is None
    assert _row(last_down_reason=None).last_down_reason is None
    assert _row(onu_type=None, zone_name=None,
                splitter_name=None).onu_type is None


def test_csv_export_identity_matches_onu_row():
    # Jalur ekspor CSV melewati validator OnuRow (pola 545/475):
    # identitas warisan yang sama harus keluar kanonis yang sama,
    # bukan mentah hanya karena diekspor.
    row = (" fhtt0123abcd ", None, "CUST-1", "Pelanggan",
           "  OLT-WNG ", 1, 1, 7, "  HG8145V5 ", "online",
           "enabled", None, None, "  HFA_Lite ", " HFA_Lite  ",
           100, "  WNG ", " WNG-01B0102  ", None,
           "  dying_gasp ", None)
    text = onu_service.csv_chunk_bytes_from_export(
        [row], include_header=False, bom=False).decode()
    assert "FHTT0123ABCD" in text
    assert "OLT-WNG" in text and "  OLT-WNG " not in text
    assert "HG8145V5" in text and "  HG8145V5 " not in text
    assert "HFA_Lite" in text and "  HFA_Lite " not in text
    assert ",WNG," in text
    assert "WNG-01B0102" in text and " WNG-01B0102  " not in text
    assert "dying_gasp" in text and "  dying_gasp " not in text
