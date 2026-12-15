"""Putaran 618: token metadata description ganda yang bertentangan.

Description terstruktur ditulis sekali dengan satu token per field
(zone/descr/odb/contact/extid). Bentuk lama _field memakai
re.search, jadi klaim pertama menang diam-diam: "zone_A_zone_B"
mengaitkan ONU ke zone A dan "odb_ODP-1_odb_ODP-2" ke splitter
ODP-1 padahal description yang sama menyatakan nilai lain juga.
Klaim berbeda untuk field yang sama adalah konflik: field itu
tidak terbaca (None), pola parser konflik repo lain. Klaim
identik berulang tetap satu nilai sah.
"""

from app.services.onu_device_metadata import (
    parse_device_description,
    parse_zone_splitter,
)


def test_zone_ganda_berbeda_tidak_terbaca():
    meta = parse_device_description("zone_A_zone_B_odb_ODP-1")
    assert meta.zone is None
    # Field lain yang tidak berkonflik tetap terbaca.
    assert meta.splitter == "ODP-1"
    assert parse_zone_splitter("zone_A_zone_B_odb_ODP-1") == (None, "ODP-1")


def test_splitter_ganda_berbeda_tidak_terbaca():
    meta = parse_device_description("zone_A_odb_ODP-1_odb_ODP-2")
    assert meta.zone == "A"
    assert meta.splitter is None
    assert parse_zone_splitter("zone_A_odb_ODP-1_odb_ODP-2") == ("A", None)


def test_field_lain_ganda_berbeda_tidak_terbaca():
    meta = parse_device_description(
        "zone_A_descr_Jalan 1_descr_Jalan 2_contact_0811_contact_0822"
        "_extid_X1_extid_X2")
    assert meta.address is None
    assert meta.contact is None
    assert meta.external_id is None


def test_klaim_identik_berulang_tetap_sah():
    meta = parse_device_description("zone_A_zone_A_odb_ODP-1_odb_ODP-1")
    assert meta.zone == "A"
    assert meta.splitter == "ODP-1"
    assert parse_zone_splitter("zone_A_zone_A") == ("A", None)


def test_klaim_kosong_melawan_nilai_tidak_terbaca():
    # Token pertama kosong/None adalah klaim "tidak ada" yang
    # bertentangan dengan nilai token kedua, bukan alasan memilih
    # salah satu diam-diam.
    assert parse_device_description("zone__zone_B").zone is None
    assert parse_device_description("zone_None_zone_B").zone is None
    assert parse_device_description("zone_B_zone_None").zone is None


def test_satu_token_tidak_berubah():
    meta = parse_device_description(
        "zone_Nawangan_descr_Grandring Pucung_odb_LGD-01B0214")
    assert meta.zone == "Nawangan"
    assert meta.address == "Grandring Pucung"
    assert meta.splitter == "LGD-01B0214"


def test_duplikat_terpotong_di_ekor_tidak_terbaca():
    # truncated=True: klaim terakhir mencapai ujung teks terpotong,
    # jadi tidak bisa dibuktikan identik dengan klaim pertama.
    meta = parse_device_description("zone_A_zone_A", truncated=True)
    assert meta.zone is None
