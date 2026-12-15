"""Putaran 512 C/D: teks bebas CLI dikanonisasi di builder.

validate_cli_text adalah satu-satunya validator builder yang
mengembalikan nilai apa adanya: validator SSID/profil/token CLI
men-strip spasi tepi dan menolak hasil kosong, skema API
(clean_optional_text) men-strip nama/deskripsi ONU dan deskripsi
VLAN, dan verifikasi keadaan akhir _verify_onu_text_fields
men-strip nilai yang diharapkan karena perangkat menyimpan
bentuk ter-strip-nya. Nilai warisan/suntingan manual ber-spasi
tepi yang mencapai builder (baris lama, payload job lama)
sebelumnya:

- terkirim apa adanya (`name   Budi Santoso  `), dan
- tidak pernah sama dengan keadaan terbaca perangkat
  ("Budi Santoso"), sehingga upsert authorize/resync/modify
  mengirim ulang perintah name/description + write pada setiap
  jalan walau perangkat sudah persis seperti diminta
  (upsert tidak idempoten), dan
- nilai spasi-saja yang truthy lolos sebagai perintah
  `name    ` tanpa isi, yang ditolak perangkat dengan sebab
  generik alih-alih validasi permanen yang menunjuk field-nya
  (kelas yang sama dengan deskripsi VLAN spasi-saja putaran
  359, yang hanya ditutup di lapisan service).
"""

import pytest

from app.drivers import zte_onu_actions as za
from app.drivers.errors import CommandValidationError
from app.drivers.types import AuthorizeRequest
from app.drivers.zte_c320 import (
    build_authorize_apply_commands,
    build_authorize_apply_upsert,
)


def _req(**kw):
    base = dict(slot=1, port=1, onu_id=1, onu_type="ALL-ONT",
                auth_type="sn", serial_number="HWTC51200001")
    base.update(kw)
    return AuthorizeRequest(**base)


def test_teks_cli_bebas_spasi_tepi_dikanonisasi():
    assert za.validate_cli_text("  Budi Santoso  ", "ONU Name") \
        == "Budi Santoso"
    assert za.validate_cli_text("  Pelanggan lama  ", "ONU Description") \
        == "Pelanggan lama"
    assert za.validate_cli_text("  Internet  ", "VLAN Description") \
        == "Internet"


def test_teks_cli_bebas_spasi_saja_ditolak():
    for value in ("", "   ", " \u00a0 "):
        with pytest.raises(CommandValidationError):
            za.validate_cli_text(value, "ONU Name")


def test_authorize_perintah_nama_deskripsi_terstrip():
    commands = build_authorize_apply_commands(_req(
        name="  Budi Santoso  ", description="  Pelanggan lama  "))
    assert "name Budi Santoso" in commands
    assert "description Pelanggan lama" in commands


def test_upsert_nama_deskripsi_sudah_sama_tidak_dikirim_ulang():
    # Keadaan perangkat terbaca bentuk ter-strip-nya; permintaan
    # warisan ber-spasi tepi adalah keadaan yang sama, jadi
    # upsert tidak mengirim perintah apa pun.
    commands = build_authorize_apply_upsert(
        _req(name="  Budi Santoso  ",
             description="  Pelanggan lama  "),
        {"name": "Budi Santoso", "description": "Pelanggan lama"})
    assert commands == []


def test_authorize_nama_spasi_saja_ditolak_builder():
    with pytest.raises(CommandValidationError):
        build_authorize_apply_commands(_req(name="   "))


def test_teks_cli_bebas_sah_tidak_berubah():
    # Spasi di tengah dan kutip tunggal tetap sah; kontrol di
    # tepi tetap ditolak (strip tidak menyelamatkan newline).
    assert za.validate_cli_text("Ma'ruf Ahmad", "ONU Name") \
        == "Ma'ruf Ahmad"
    assert za.validate_cli_text("x" * 512, "ONU Description") == "x" * 512
    with pytest.raises(CommandValidationError):
        za.validate_cli_text("\nBudi Santoso", "ONU Name")
