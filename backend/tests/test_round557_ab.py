"""Putaran 557 A/B: identitas warisan di LogRow dan AttentionRow
tampil mentah padahal jalur tulisnya kanonis.

Username ditulis strip+lowercase (sudah dikanonisasi di
UserOut/MeResponse putaran 551), nama OLT di-strip maks 100
(OltOut putaran 541, nama join SpeedProfileRow putaran 554),
serial ONU disimpan uppercase tanpa spasi tepi
(core.serial.normalize_serial). Tetapi LogRow (daftar/detail
Logs dan recent_activity Dashboard) meneruskan username,
olt_name, dan onu_serial hasil join apa adanya, dan
AttentionRow (perhatian Dashboard) meneruskan serial_number,
olt_name, dan last_down_reason apa adanya: baris warisan
ber-spasi tepi/huruf kecil tampil bukan bentuk yang dipakai
login/pencarian, tidak konsisten dengan permukaan lain yang
menampilkan entitas yang sama. Pola required_text_out/
username_out: nilai sah dikanonisasi, nilai di luar domain
tulis tampil apa adanya (baris tidak hilang, identitas tidak
dikarang); last_down_reason opsional mengikuti
customer_name (bounded_text_or_none: spasi-saja/berkontrol
menjadi None).
"""

from datetime import UTC, datetime

from app.schemas.activity_log import LogRow
from app.schemas.dashboard import AttentionRow


def _log(**over):
    base = dict(
        id=1, created_at=datetime(2026, 12, 14, tzinfo=UTC),
        username="budi", action="onu.reboot", category="reboot",
        olt_id=2, olt_name="OLT-WNG", onu_id=3,
        onu_serial="FHTT0123ABCD", entity_type="onu",
        entity_id="3", success=True, raw_command=None,
        raw_output=None)
    return LogRow(**{**base, **over})


def _attention(**over):
    base = dict(
        onu_id=3, serial_number="FHTT0123ABCD",
        customer_name="Pelanggan", status="los", admin_state=None,
        kind="los", rx_power_dbm=None, last_down_reason="los",
        last_down_at=None, olt_id=2, olt_name="OLT-WNG",
        slot=1, port=1)
    return AttentionRow(**{**base, **over})


def test_log_row_identity_canonical():
    row = _log(username="  Budi ", olt_name="  OLT-WNG ",
               onu_serial=" fhtt0123abcd ")
    assert row.username == "budi"
    assert row.olt_name == "OLT-WNG"
    assert row.onu_serial == "FHTT0123ABCD"


def test_log_row_identity_outside_write_domain_kept():
    # Di luar domain tulis: tampil apa adanya, baris tidak hilang.
    row = _log(username="Budi Santoso", olt_name="   ",
               onu_serial="SN-legacy-1")
    assert row.username == "Budi Santoso"
    assert row.olt_name == "   "
    assert row.onu_serial == "SN-legacy-1"
    row_none = _log(username=None, olt_name=None, onu_serial=None)
    assert row_none.username is None
    assert row_none.olt_name is None
    assert row_none.onu_serial is None


def test_attention_row_identity_canonical():
    row = _attention(serial_number=" fhtt0123abcd ",
                     olt_name="  OLT-WNG ",
                     last_down_reason="  dying_gasp ")
    assert row.serial_number == "FHTT0123ABCD"
    assert row.olt_name == "OLT-WNG"
    assert row.last_down_reason == "dying_gasp"


def test_attention_row_outside_domain_kept_or_none():
    row = _attention(serial_number="SN-legacy-1", olt_name="   ",
                     last_down_reason="   ")
    assert row.serial_number == "SN-legacy-1"
    assert row.olt_name == "   "
    # Opsional: spasi-saja bukan alasan, menjadi None seperti
    # customer_name di baris yang sama.
    assert row.last_down_reason is None
    assert _attention(last_down_reason=None).last_down_reason is None
