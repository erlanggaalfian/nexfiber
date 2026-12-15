"""Tes putaran 363 (rotasi C job/worker + D integrasi perangkat).

D363-1: bentuk teks label rahasia yang diakui sensor terstruktur
is_secret_key_name lolos redact_secrets utuh ke raw_command/
raw_output/log aktivitas/error_message:

- check_code/check-code: pola _SECRET_RE mengenalnya (281 D1) dan
  petunjuk scrub housekeeping menutupinya (293 C1), tetapi gerbang
  pemicu substring (355 E) hanya memuat "checkcode", jadi teks
  "check_code: <nilai>" kembali sebelum pola mana pun dinilai.
  Pasangannya auth_code/auth-code selamat hanya karena pemicu
  "auth" kebetulan ada.
- Label majemuk otp/pwd selain dua bentuk persis putaran 333
  (otp_code, user_pwd): user_otp, otp_user, admin_pwd, pwd_admin
  diakui sensor terstruktur (otp_*/*_otp/pwd_*/*_pwd) tetapi
  bentuk teksnya lolos berpemisah [:=] maupun spasi.
- Label sesi majemuk *_session/*-session/*Session dan
  my_session_id: diakui sensor terstruktur (*_session/session_id)
  tetapi pola teks hanya mengenal session polos berpemisah [:=]
  dan session_id/sessionid di awal kata.

Bentuk polos yang sengaja dikecualikan keputusan tercatat tidak
berubah: "pwd <nilai>"/"otp <nilai>" spasi sebelum non-digit
(188 D3) dan frasa "session timeout" tetap utuh.
"""
import pytest

from app.drivers.errors import is_secret_key_name, redact_secrets

VALUE = "hunter2rahasia"


@pytest.mark.parametrize("text", [
    f"check_code: {VALUE}",
    f"check_code {VALUE}",
    f"check-code: {VALUE}",
    f"check-code {VALUE}",
    f"check_code={VALUE}",
    # Pasangan yang sudah tertutup, pin supaya tidak regresi.
    f"auth_code: {VALUE}",
    f"checkcode {VALUE}",
])
def test_d363_1_check_code_teredaksi(text):
    out = redact_secrets(text)
    assert VALUE not in out
    assert "<REDACTED>" in out


@pytest.mark.parametrize("label", [
    "user_otp", "otp_user", "admin-otp", "otp-admin",
    "admin_pwd", "pwd_admin", "user-pwd", "pwd-user",
    "otp_code", "user_pwd",
])
@pytest.mark.parametrize("sep", [": ", " ", "="])
def test_d363_1_label_majemuk_otp_pwd_teredaksi(label, sep):
    # Sensor terstruktur mengenal bentuk underscore; bentuk
    # hyphen tetap diredaksi teks sebagai pertahanan berlapis.
    if "_" in label:
        assert is_secret_key_name(label) is True
    out = redact_secrets(f"{label}{sep}{VALUE}")
    assert VALUE not in out
    assert "<REDACTED>" in out


@pytest.mark.parametrize("text", [
    f"user_session: {VALUE}",
    f"user_session {VALUE}",
    f"auth-session {VALUE}",
    f"userSession: {VALUE}",
    f"userSession {VALUE}",
    f"my_session_id: {VALUE}",
    f"my_session_id {VALUE}",
    # Bentuk lama yang sudah tertutup, pin supaya tidak regresi.
    f"session_id {VALUE}",
    f"session={VALUE}",
])
def test_d363_1_label_sesi_majemuk_teredaksi(text):
    out = redact_secrets(text)
    assert VALUE not in out
    assert "<REDACTED>" in out


@pytest.mark.parametrize("text", [
    # Keputusan tercatat 188 D3: pwd/otp polos bentuk spasi
    # sebelum non-digit bukan penanda nilai rahasia.
    "pwd /home/operator",
    "otp expired kemarin",
    "credentials expired",
    # Frasa biasa session, bukan label kredensial sesi.
    "session timeout 300",
    "session timeout",
    # Kata sah berakhiran mirip label tidak ikut tersensor.
    "checklist code review selesai",
    "hotspot session aktif",
])
def test_d363_1_bentuk_sah_tetap_utuh(text):
    assert redact_secrets(text) == text
