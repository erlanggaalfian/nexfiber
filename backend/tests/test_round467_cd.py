"""Putaran 467 C/D: build_tr069 menilai kebenaran (truthiness) nilai
non-teks sebagai niat operator.

acs_url falsy bukan teks (0/False/[]/{} dari payload job lama/korup)
sebelumnya jatuh ke cabang nonaktifkan: perintah lock + hapus ACS
terkirim dan job sukses, padahal tidak ada niat menonaktifkan yang
terbaca. Pasangannya, username/password falsy bukan teks dinilai
absen berpasangan sehingga klausa validate dibuang diam-diam dan
profil terpasang tanpa autentikasi. Builder adalah titik terakhir
semua pemanggil (pola _require_bool putaran 218): hanya None dan
string kosong yang berarti nonaktifkan/absen, tipe lain adalah
validasi permanen yang jujur.
"""

import pytest

from app.drivers.errors import CommandValidationError
from app.drivers.zte_onu_actions import build_tr069

URL = "http://acs.example.com:7547"


@pytest.mark.parametrize("bad", [0, False, [], {}])
def test_acs_url_falsy_non_text_is_not_disable(bad):
    with pytest.raises(CommandValidationError):
        build_tr069(1, 2, 3, acs_url=bad)


def test_acs_url_none_and_empty_still_disable():
    for empty in (None, ""):
        cmds = build_tr069(1, 2, 3, acs_url=empty)
        assert cmds[1] == "tr069-mgmt 1 state lock"
        assert "no tr069-mgmt 1 acs" in cmds


@pytest.mark.parametrize("bad", [0, False, [], {}])
def test_acs_credentials_falsy_non_text_not_dropped(bad):
    with pytest.raises(CommandValidationError):
        build_tr069(1, 2, 3, acs_url=URL, mgmt_vlan=100,
                    username=bad, password=bad)


def test_acs_credentials_absent_and_paired_still_work():
    cmds = build_tr069(1, 2, 3, acs_url=URL, mgmt_vlan=100)
    assert not any("validate basic" in c for c in cmds)
    cmds = build_tr069(1, 2, 3, acs_url=URL, mgmt_vlan=100,
                       username="acsuser", password="acspass")
    assert any("validate basic username acsuser" in c for c in cmds)
