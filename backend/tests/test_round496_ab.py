"""Putaran 496 (backend A): location OLT wajib kanonis seperti
teks opsional lain (location splitter, description VLAN/profil):
spasi tepi dibuang dan spasi-saja menjadi None, bukan tersimpan
sebagai lokasi kosong yang tampil non-null."""

from app.services.olt_service import _validate_olt_conn_values


def test_location_olt_spasi_tepi_dibuang():
    values = {"location": "  Gedang A  "}
    _validate_olt_conn_values(values, create=False)
    assert values["location"] == "Gedang A"


def test_location_olt_spasi_saja_menjadi_none():
    for raw in ("", "   "):
        values = {"location": raw}
        _validate_olt_conn_values(values, create=False)
        assert values["location"] is None


def test_location_olt_none_dan_sah_tetap():
    values = {"location": None}
    _validate_olt_conn_values(values, create=False)
    assert values["location"] is None
    values = {"location": "Gedang A"}
    _validate_olt_conn_values(values, create=False)
    assert values["location"] == "Gedang A"
