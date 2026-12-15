"""Putaran 648: token metadata yang menempel langsung sesudah token lain.

Description terstruktur memisahkan field dengan ``_<token>_``.
Bila field kosong ditulis rapat, token berikutnya menempel
langsung sesudah underscore field kosong itu, mis.
``zone_descr_Jalan 1_odb_WNG-1`` (zone kosong, alamat Jalan 1)
atau ``odb_authd_20250101`` (splitter kosong, tanggal otorisasi).

Bentuk lama _field hanya berhenti di ``_<token>_`` berikutnya,
jadi nilai field kosong itu ditangkap utuh sebagai teks token
berikutnya: zone menjadi "descr_Jalan 1" dan splitter menjadi
"authd_20250101", lalu sinkron membuat master Zone/Splitter
bernama sampah itu dan menautkan ONU ke sana, padahal karakter
yang sama juga dibaca sebagai token alamat/tanggalnya. Satu
rangkaian karakter tidak boleh menjadi dua klaim sekaligus:
field yang nilainya diawali token dikenal adalah klaim kosong,
dan token berikutnya tetap terbaca sebagai fieldnya sendiri.
"""

from datetime import date

from app.services.onu_device_metadata import (
    parse_device_description,
    parse_zone_splitter,
)


def test_zone_kosong_rapat_tidak_menjadi_nama_token_berikutnya():
    meta = parse_device_description("zone_descr_Jalan 1_odb_WNG-1")
    assert meta.zone is None
    assert meta.address == "Jalan 1"
    assert meta.splitter == "WNG-1"
    assert parse_zone_splitter("zone_descr_Jalan 1_odb_WNG-1") == (
        None, "WNG-1")


def test_splitter_kosong_rapat_tidak_menjadi_token_authd():
    meta = parse_device_description("zone_A_odb_authd_20250101")
    assert meta.zone == "A"
    assert meta.splitter is None
    assert meta.authorized_on == date(2025, 1, 1)
    assert parse_zone_splitter("zone_A_odb_authd_20250101") == ("A", None)


def test_alamat_kosong_rapat_tidak_mengarang_zone_dari_isi_alamat():
    # Token zone di awal nilai descr adalah delimiter zone,
    # bukan isi alamat sekaligus zone.
    meta = parse_device_description("descr_zone_Budi_odb_WNG-1")
    assert meta.address is None
    assert meta.zone == "Budi"
    assert meta.splitter == "WNG-1"


def test_contact_dan_extid_kosong_rapat():
    meta = parse_device_description(
        "zone_A_contact_extid_X1_descr_Jalan 1")
    assert meta.contact is None
    assert meta.external_id == "X1"
    assert meta.address == "Jalan 1"
    meta = parse_device_description("extid_contact_0811_zone_A")
    assert meta.external_id is None
    assert meta.contact == "0811"


def test_token_sama_rapat_adalah_klaim_kosong_melawan_nilai():
    # zone_zone_A: klaim zone pertama kosong (token berikutnya
    # langsung menempel), klaim kedua "A"; kosong melawan nilai
    # adalah konflik putaran 618, bukan nilai "zone_A".
    assert parse_device_description("zone_zone_A").zone is None
    assert parse_device_description("odb_odb_WNG-1").splitter is None
    assert parse_device_description(
        "descr_descr_Jalan 1").address is None


def test_nilai_biasa_yang_mirip_token_tidak_berubah():
    # Tanpa underscore sesudah kata token, itu isi nilai biasa.
    meta = parse_device_description(
        "zone_descrJalan_descr_zona odb_odbWNG-1")
    assert meta.zone == "descrJalan"
    assert meta.address == "zona odb_odbWNG-1"
    # Token di tengah nilai tetap delimiter seperti sebelumnya.
    meta = parse_device_description("descr_Rumah_zone_Budi")
    assert meta.address == "Rumah"
    assert meta.zone == "Budi"
    # Bentuk normal satu token per field tidak berubah.
    meta = parse_device_description(
        "name_Budi_zone_A_descr_Jalan 1_odb_WNG-1_authd_20250101")
    assert (meta.zone, meta.address, meta.splitter) == (
        "A", "Jalan 1", "WNG-1")
    assert meta.authorized_on == date(2025, 1, 1)
