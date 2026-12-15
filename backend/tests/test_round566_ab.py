"""Putaran 566 A/B: kandidat LogRow putaran 554 ternyata sudah
diperbaiki putaran 557. Audit permukaan identitas sekeluarga yang
sama menemukan sisa yang masih mentah padahal jalur tulisnya
kanonis dan permukaan entitas yang sama sudah dikanonisasi
(LogRow/AttentionRow 557, OnuRow 563, nama join SpeedProfileRow
554, username UserOut 551):

- SplitterOnu.serial_number (detail splitter): nama dan
  customer_name di baris yang sama sudah kanonis di service,
  serial hasil join mentah.
- GraphDeleteByOlt.olt_name (pratinjau dan hasil hapus Graph
  Data): nama OLT join mentah.
- Tr069DeviceRow.serial_number/onu_name (daftar device TR-069)
  dan OnuTr069DetailOut.serial_number (detail TR-069 per ONU):
  serial dan nama ONU mentah.
- OnuTrafficSample/OnuLiveSample.serial_number (sampel traffic
  dan popup LIVE): serial DB mentah; item batch histori sengaja
  sebagaimana diminta, tidak diubah.
- VpnTunnelOut.username: jalur tulis strip + pola
  [A-Za-z0-9_-]{1,64} (huruf besar dipertahankan), respons
  mentah.

Pola yang sama: nilai sah menjadi bentuk tulisnya, nilai di
luar domain tulis tampil apa adanya (baris tidak hilang,
identitas tidak dikarang), None tetap None; onu_name opsional
mengikuti name OnuRow (bounded_text_or_none: spasi-saja atau
berkontrol menjadi None).
"""

from datetime import UTC, datetime

from app.schemas.graph_data import GraphDeleteByOlt
from app.schemas.master_data import SplitterOnu
from app.schemas.onu_traffic import OnuLiveSample, OnuTrafficSample
from app.schemas.tr069 import OnuTr069DetailOut, Tr069DeviceRow
from app.schemas.vpn import VpnTunnelOut


def test_splitter_onu_serial_canonical():
    row = SplitterOnu(id=1, serial_number=" fhtt0123abcd ",
                      name="ONU", customer_name="Pelanggan",
                      splitter_port=1)
    assert row.serial_number == "FHTT0123ABCD"


def test_graph_delete_olt_name_canonical():
    row = GraphDeleteByOlt(olt_id=2, olt_name="  OLT-WNG ",
                           deleted={"traffic": 3}, total=3)
    assert row.olt_name == "OLT-WNG"


def test_tr069_device_identity_canonical():
    row = Tr069DeviceRow(
        device_id="dev-1", serial_number=" fhtt0123abcd ",
        manufacturer="FiberHome", model="HG", software_version="1",
        last_inform=None, optical_power=None, onu_id=3,
        onu_name="  ONU Budi ", config_method="tr069")
    assert row.serial_number == "FHTT0123ABCD"
    assert row.onu_name == "ONU Budi"


def test_onu_tr069_detail_serial_canonical():
    row = OnuTr069DetailOut(onu_id=3, serial_number=" fhtt0123abcd ",
                            config_method="tr069")
    assert row.serial_number == "FHTT0123ABCD"


def test_vpn_username_canonical_case_kept():
    now = datetime(2026, 12, 14, tzinfo=UTC)
    row = VpnTunnelOut(
        id=1, username="  Mikrotik-1 ", routes=[], status="disconnected",
        client_ip=None, tunnel_ip=None, last_seen_at=None,
        cert_issued_at=None, bytes_in=None, bytes_out=None,
        created_at=now, updated_at=now)
    assert row.username == "Mikrotik-1"


def test_outside_write_domain_kept():
    # Di luar domain tulis: tampil apa adanya, baris tidak hilang.
    assert SplitterOnu(
        id=1, serial_number="SN-legacy-1", name=None,
        customer_name=None, splitter_port=None
    ).serial_number == "SN-legacy-1"
    assert GraphDeleteByOlt(
        olt_id=2, olt_name="   ", deleted={}, total=0
    ).olt_name == "   "
    assert GraphDeleteByOlt(
        olt_id=2, olt_name=None, deleted={}, total=0
    ).olt_name is None
    row = Tr069DeviceRow(
        device_id="dev-1", serial_number="SN-legacy-1",
        manufacturer=None, model=None, software_version=None,
        last_inform=None, optical_power=None, onu_id=None,
        onu_name="   ", config_method=None)
    assert row.serial_number == "SN-legacy-1"
    assert row.onu_name is None
    assert OnuTr069DetailOut(
        onu_id=3, serial_number="SN-legacy-1",
        config_method="tr069").serial_number == "SN-legacy-1"
    now = datetime(2026, 12, 14, tzinfo=UTC)
    assert VpnTunnelOut(
        id=1, username=" tunnel lama ", routes=[],
        status="disconnected", client_ip=None, tunnel_ip=None,
        last_seen_at=None, cert_issued_at=None, bytes_in=None,
        bytes_out=None, created_at=now, updated_at=now
    ).username == " tunnel lama "


def test_traffic_sample_serial_canonical():
    now = datetime(2026, 12, 14, tzinfo=UTC)
    sample = OnuTrafficSample(
        serial_number=" fhtt0123abcd ", sampled_at=now,
        in_octets="1", out_octets="2", counter_bits=64)
    assert sample.serial_number == "FHTT0123ABCD"
    live = OnuLiveSample(
        serial_number=" fhtt0123abcd ", sampled_at=now,
        rx_power_dbm=None, olt_rx_power_dbm=None,
        in_octets="1", out_octets="2", in_counter_bits=64,
        out_counter_bits=64)
    assert live.serial_number == "FHTT0123ABCD"
    legacy = OnuTrafficSample(
        serial_number="SN-legacy-1", sampled_at=now,
        in_octets="1", out_octets="2", counter_bits=32)
    assert legacy.serial_number == "SN-legacy-1"
