"""Putaran 662 backend: serial builder CLI non-ASCII.

Putaran 654 menutup normalize_serial: str.upper() memetakan
karakter non-ASCII menjadi huruf ASCII (ß -> SS, ﬀ -> FF,
ſ -> S, ı -> I), sehingga serial yang diketik operator berubah
menjadi serial GPON lain yang sah. Dua builder perintah tulis
terakhir belum memakai definisi itu: build_authorize_create_commands
dan build_replace_sn masih strip().upper() lalu regex
^[A-Z0-9]{8,20}$, jadi "ßHT12345678" lolos sebagai perintah
"sn SSHT12345678". Pada replace itu berarti entry ONU lama
dihapus lalu penggantinya diauthorize dengan serial yang tidak
pernah diketik operator. Builder adalah gerbang terakhir
sebelum perintah destruktif dikirim ke OLT, jadi ia wajib
menilai serial dengan normalize_serial yang sama; huruf kecil
ASCII tetap diterima dan diangkat seperti sebelumnya.
"""

import pytest

from app.drivers import zte_onu_actions as za
from app.drivers.errors import CommandValidationError
from app.drivers.types import AuthorizeRequest
from app.drivers.zte_c320 import build_authorize_create_commands

# Tiap token hanya menjadi serial sah sesudah pemetaan upper()
# non-ASCII: ß->SS, ﬀ->FF, ſ->S, ı->I.
MAPPED_SERIALS = (
    "ßHT12345678",
    "ﬀHT12345678",
    "ſHT123456789",
    "ıHT123456789",
)


@pytest.mark.parametrize("serial", MAPPED_SERIALS)
def test_builder_authorize_menolak_serial_terpetakan_upper(serial):
    req = AuthorizeRequest(
        slot=2, port=3, onu_id=46, serial_number=serial,
        auth_type="sn")
    with pytest.raises(CommandValidationError):
        build_authorize_create_commands(req)


@pytest.mark.parametrize("serial", MAPPED_SERIALS)
def test_builder_replace_menolak_serial_terpetakan_upper(serial):
    with pytest.raises(CommandValidationError):
        za.build_replace_sn(
            2, 3, 46, onu_type="ALL-ONT", new_sn=serial)


@pytest.mark.parametrize("serial", (None, 12345678, True))
def test_builder_authorize_menolak_serial_bukan_teks(serial):
    req = AuthorizeRequest(
        slot=2, port=3, onu_id=46, serial_number=serial,
        auth_type="sn")
    with pytest.raises(CommandValidationError):
        build_authorize_create_commands(req)


def test_builder_serial_ascii_huruf_kecil_tetap_sah():
    req = AuthorizeRequest(
        slot=2, port=3, onu_id=46, serial_number=" hwtc12345678 ",
        auth_type="sn")
    assert any(
        "sn HWTC12345678" in command
        for command in build_authorize_create_commands(req))
    commands = za.build_replace_sn(
        2, 3, 46, onu_type="ALL-ONT", new_sn=" hwtc12345678 ")
    assert any("sn HWTC12345678" in command for command in commands)
