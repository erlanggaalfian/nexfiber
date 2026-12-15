"""Putaran 613 backend: surogat tunggal pada token CLI/ACS/PPPoE.

Validator SSID, kunci WPA, dan teks bebas CLI sudah menolak
surogat tunggal sejak putaran 288 (tidak bisa dikodekan UTF-8,
meledak sebagai galat generik sesudah sesi CLI dibuka atau saat
enkripsi), tetapi keluarga validator token tunggal tertinggal:
password PPPoE (core.pppoe), token ACS lapisan simpan
(tr069_service._acs_token), dan token CLI builder
(zte_onu_actions._validate_cli_token) semuanya meloloskan
"abc\\ud800def". Akibatnya simpan profil TR-069/authorize
meledak UnicodeEncodeError di encrypt_secret (500, bukan 422
berlabel), dan builder menghasilkan perintah CLI yang tidak
bisa dikodekan transport. Password PPPoE dipertahankan jalur
ACS (enforce_password_pattern=False) juga lolos apa adanya.
"""

import pytest

SURROGATE = "abc\ud800def"


def test_pppoe_password_surogat_ditolak():
    from app.core.pppoe import validate_pppoe_password

    with pytest.raises(ValueError):
        validate_pppoe_password(SURROGATE)


def test_pppoe_password_dipertahankan_surogat_ditolak():
    from app.core.pppoe import resolve_pppoe_credentials

    with pytest.raises(ValueError):
        resolve_pppoe_credentials(
            None, None, "user@isp", SURROGATE,
            enforce_password_pattern=False)


def test_acs_token_surogat_ditolak():
    from app.core.exceptions import ValidationAppError
    from app.services.tr069_service import _acs_token

    with pytest.raises(ValidationAppError):
        _acs_token(SURROGATE, "Password ACS")
    with pytest.raises(ValidationAppError):
        _acs_token(SURROGATE, "Username ACS", 100)


def test_cli_token_builder_surogat_ditolak():
    from app.drivers.errors import CommandValidationError
    from app.drivers.zte_onu_actions import _validate_cli_token, build_tr069

    with pytest.raises(CommandValidationError):
        _validate_cli_token(SURROGATE, "Password PPPoE")
    with pytest.raises(CommandValidationError):
        build_tr069(1, 1, 1, acs_url="http://192.0.2.1:7547",
                    username="u", password=SURROGATE, mgmt_vlan=100)


def test_token_sah_tetap_lolos():
    from app.core.pppoe import resolve_pppoe_credentials, validate_pppoe_password
    from app.drivers.zte_onu_actions import _validate_cli_token, build_tr069
    from app.services.tr069_service import _acs_token

    validate_pppoe_password("s3cret!")
    assert _acs_token("s3cret!", "Password ACS") == "s3cret!"
    assert _validate_cli_token("s3cret!", "Password PPPoE") == "s3cret!"
    # Password warisan ber-spasi jalur ACS tetap dipertahankan.
    assert resolve_pppoe_credentials(
        None, None, "user@isp", "warisan ber spasi",
        enforce_password_pattern=False) == (
            "user@isp", "warisan ber spasi", True)
    cmds = build_tr069(1, 1, 1, acs_url="http://192.0.2.1:7547",
                       username="u", password="s3cret!", mgmt_vlan=100)
    assert any("validate basic username u password s3cret!" in c
               for c in cmds)
