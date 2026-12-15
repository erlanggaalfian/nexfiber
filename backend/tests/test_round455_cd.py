"""Putaran 455 area D: sensor kunci terstruktur hanya mengenal
otp/pwd berpemisah underscore (otp_code, user_pwd) dan session
berawalan/berakhiran persis, padahal redaksi teks mengenal
bentuk hyphen/spasi/CamelCase yang sama (otp-code, otp code,
otpCode, user-otp, my_session_id, session id; komentar putaran
333/363 bahkan mengklaim paritas itu). Akibatnya nilai di
payload/result job berkunci itu lolos scrub jalur baca/tulis,
pasangan nama-nilai {name: otp-code, value: ...} lolos sensor,
dan elemen XML <otpCode> lolos redaksi karena penilaian tagnya
memakai sensor yang sama.
"""

from app.drivers.errors import (
    is_secret_key_name,
    pair_name_is_secret,
    redact_secrets,
)
from app.repositories.job_repo import _redact_result_value
from app.services.job_service import scrub_payload_secrets

SECRET = "S3CRET455"


def test_kunci_otp_pwd_majemuk_semua_pemisah_rahasia():
    for key in (
        "otp_code", "otp-code", "otp code", "otpCode", "OTPCode",
        "OtpCode", "user_otp", "user-otp", "user otp", "userOtp",
        "otp_user", "otp-user", "otp user", "otpUser",
        "user_pwd", "user-pwd", "user pwd", "userPwd",
        "pwd_user", "pwd-user", "pwd user", "pwdUser",
        "pwd_code", "pwd-code", "pwd code", "pwdCode",
        "InternetGatewayDevice.OTPCode",
        "InternetGatewayDevice.user-pwd",
    ):
        assert is_secret_key_name(key), key


def test_kunci_session_majemuk_semua_pemisah_rahasia():
    for key in (
        "session_id", "session-id", "session id", "sessionId",
        "my_session_id", "my-session-id", "my session id",
        "userSessionId", "userSession", "user_session",
    ):
        assert is_secret_key_name(key), key


def test_nilai_berkunci_majemuk_tidak_lolos_scrub_job():
    payload = {"otp-code": SECRET, "nested": {"userPwd": SECRET},
               "items": [{"name": "otp code", "value": SECRET}],
               "ssid": "Rumah455"}
    scrubbed = scrub_payload_secrets(payload)
    assert SECRET not in repr(scrubbed), scrubbed
    assert scrubbed["ssid"] == "Rumah455"

    result = {"my_session_id": SECRET, "otpCode": SECRET,
              "status": "online"}
    redacted = _redact_result_value(result, "authorize_onu")
    assert SECRET not in repr(redacted), redacted
    assert redacted["status"] == "online"

    assert pair_name_is_secret({"name": "otp-code", "value": SECRET})
    assert pair_name_is_secret({"path": "userPwd", "value": SECRET})


def test_elemen_xml_bertag_majemuk_tidak_bocor():
    for text in (
        f"<otpCode>{SECRET}</otpCode>",
        f"<otp-code>{SECRET}</otp-code>",
        f"<mySessionId>{SECRET}</mySessionId>",
        f"<userPwd>{SECRET}</userPwd>",
    ):
        assert SECRET not in redact_secrets(text), text


def test_kata_sah_mirip_tidak_ikut_tersensor():
    # Komponen otp/pwd/session wajib utuh pada batas kata:
    # kata sah yang hanya memuat potongannya tetap tampil,
    # dan session/sessions polos tetap bukan rahasia (281).
    for key in ("adopt", "adopted", "hotspot", "pwdless", "otps",
                "pwds", "session", "sessions", "ssid", "monkey",
                "ping"):
        assert not is_secret_key_name(key), key
    assert redact_secrets("<adopt>tetap</adopt>") == \
        "<adopt>tetap</adopt>"
