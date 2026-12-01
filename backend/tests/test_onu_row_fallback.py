"""Nama zona/splitter baris ONU: master dulu, master kosong jatuh ke token
description perangkat (keputusan pemilik 2026-12-01: splitter dari
description tampil di daftar, bukan "—", dan tanpa label penanda asal).
Hanya tampilan: FK splitter_id/zone_id tidak diubah.
"""

from types import SimpleNamespace

from app.services import onu_service


def _onu_row(description, zone_name=None, splitter_name=None):
    onu = SimpleNamespace(description=description, ip_address=None,
                          wan_ip_address=None)
    return onu_service._row(onu, "WNG", 2, 1, None,
                            zone_name=zone_name, splitter_name=splitter_name)


def test_row_splitter_falls_back_to_description_token():
    row = _onu_row("zone_Wonogiri_descr_Bulusulur 02/03 Wonogiri_odb_WNG-01B0102_authd_20261130")
    assert row["splitter_name"] == "WNG-01B0102"
    assert row["zone_name"] == "Wonogiri"


def test_row_master_names_win_over_description():
    row = _onu_row("zone_Lama_descr_X_odb_ODB-LAMA_authd_20260101",
                   zone_name="Zona Master", splitter_name="Splitter Master")
    assert row["splitter_name"] == "Splitter Master"
    assert row["zone_name"] == "Zona Master"


def test_row_free_text_description_stays_empty():
    row = _onu_row("Alamat bebas tanpa token terstruktur")
    assert row["splitter_name"] is None
    assert row["zone_name"] is None
