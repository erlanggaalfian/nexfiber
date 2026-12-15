"""Putaran 545 A/B: teks pelanggan ONU kanonis saat dibaca.

Jalur tulis (OnuInfoBody) men-strip teks, kosong menjadi None,
dan menolak karakter kontrol, tetapi OnuRow/OnuDetail/AttentionRow
meneruskan kolom mentah: baris warisan tampil ber-spasi tepi,
customer_name spasi-saja truthy menutupi fallback nama ONU di
dashboard, dan modal edit yang prefill dari detail tertahan 422
untuk field berkontrol yang tidak disentuh operator.
"""

from app.schemas.dashboard import AttentionRow
from app.schemas.onu import OnuDetail, OnuRow


def _row(**over):
    base = dict(
        id=1, serial_number="FHTT00000001", name="ONU Budi",
        customer_name="Budi Santoso", customer_id="CUST-1",
        olt_id=1, olt_name="OLT-1", slot=1, port=1, onu_index=1,
        onu_type=None, status="online", config_state="success",
        admin_state=None, rx_power_dbm=-20.0, olt_rx_power_dbm=None,
        download_profile_name=None, upload_profile_name=None,
        vlan_number=None, zone_name=None, splitter_name=None,
        last_seen_at=None, last_down_at=None, last_down_reason=None)
    base.update(over)
    return OnuRow(**base)


def test_teks_pelanggan_kanonis_di_baris():
    row = _row(name="  ONU Budi  ", customer_name="  Budi  ",
               customer_id="  CUST-1  ")
    assert row.name == "ONU Budi"
    assert row.customer_name == "Budi"
    assert row.customer_id == "CUST-1"
    # Spasi-saja dan berkontrol bukan bacaan: None, bukan tampil
    # kosong atau tertahan 422 saat modal edit disimpan kembali.
    assert _row(name="   ").name is None
    assert _row(customer_name="Budi\x01Santoso").customer_name is None
    # customer_id identitas di luar domain tampil apa adanya.
    assert _row(customer_id="CUST\x011").customer_id == "CUST\x011"
    assert _row(customer_id=None).customer_id is None


def _detail(**over):
    base = dict(
        pon_port_id=1, auth_type="sn", loid=None, match_state=None,
        bias_current_ma=None, last_sync_at=None, preset_id=None,
        preset_name=None, onu_type_id=None, registered_by_name=None,
        description=None, address=None, phone=None, contact=None,
        external_id=None, tx_power_dbm=None, temperature_c=None,
        voltage_v=None, distance_m=None, mac_address=None,
        ip_address=None, vlan_id=None, zone_id=None, splitter_id=None,
        splitter_port=None, download_speed_profile_id=None,
        upload_speed_profile_id=None, line_profile_id=None,
        srv_profile_id=None, software_version=None,
        hardware_version=None, onu_mode=None, wan_mode=None,
        mgmt_ip_mode=None, pppoe_username=None, latitude=None,
        longitude=None, registered_at=None)
    # Field OnuDetail lain yang wajib diisi None lewat default
    # skema bila ada; sisanya dari _row.
    row = _row().model_dump()
    row.update(base)
    row.update(over)
    return OnuDetail(**row)


def test_teks_detail_kanonis():
    detail = _detail(address="  Dusun Krajan  ", phone="   ",
                     contact="Budi\x01", external_id="  EXT-1  ",
                     description="  " + "x" * 200 + "  ")
    assert detail.address == "Dusun Krajan"
    assert detail.phone is None
    assert detail.contact is None
    assert detail.external_id == "EXT-1"
    # Deskripsi perangkat 129-512 sah tidak hilang oleh batas
    # domain tulis 128.
    assert detail.description == "x" * 200


def test_attention_customer_name_kanonis():
    base = dict(onu_id=1, serial_number="FHTT00000001", status="los",
                admin_state=None, kind="los", rx_power_dbm=None,
                last_down_reason=None, last_down_at=None,
                olt_id=1, olt_name="OLT-1", slot=1, port=1)
    assert AttentionRow(customer_name="  Budi  ", **base).customer_name == "Budi"
    assert AttentionRow(customer_name="   ", **base).customer_name is None
    assert AttentionRow(customer_name=None, **base).customer_name is None
