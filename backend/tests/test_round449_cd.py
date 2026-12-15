"""Putaran 449 area D: label pengisi confirmation/answer dan
frasa pemilik (password for/of <nama> is/:) membocorkan nilai
rahasia utuh ke log/result, kelas yang sama dengan pengisi
value/string (342) dan code/number (396). Bentuk terstruktur
security_answer juga lolos sensor kunci.
"""

from app.drivers.errors import is_secret_key_name, redact_secrets

SECRET = "hunter2xyz"


def test_label_pengisi_confirmation_answer_tidak_bocor():
    for text in (
        f"password confirmation: {SECRET}",
        f"password confirmation is {SECRET}",
        f"password confirm: {SECRET}",
        f"secret answer: {SECRET}",
        f"secret answer is {SECRET}",
        f'"password confirmation": "{SECRET}"',
    ):
        out = redact_secrets(text)
        assert SECRET not in out, text


def test_security_answer_teks_dan_terstruktur_tidak_bocor():
    for text in (
        f"security answer: {SECRET}",
        f"security answer is {SECRET}",
        f'"security answer": "{SECRET}"',
        f"<security_answer>{SECRET}</security_answer>",
    ):
        assert SECRET not in redact_secrets(text), text
    for key in ("security_answer", "security-answer",
                "security answer", "securityanswer"):
        assert is_secret_key_name(key), key


def test_password_pemilik_tidak_bocor():
    for text in (
        f"password for admin is {SECRET}",
        f"password for admin: {SECRET}",
        f"password for user admin is {SECRET}",
        f"password of admin: {SECRET}",
        f"the password of the admin is {SECRET}",
    ):
        assert SECRET not in redact_secrets(text), text


def test_prosa_tanpa_nilai_tidak_kehilangan_kata_sesudahnya():
    # Pengisi wajib diikuti pemisah/kopula (kontrak pengisi
    # value/code lama): prosa label tanpa nilai tidak boleh
    # kehilangan kata sesudah pengisinya.
    assert redact_secrets(
        "password confirmation must match").endswith("must match")
    assert redact_secrets(
        "secret answer policy is enabled").endswith(
            "policy is enabled")
    assert redact_secrets(
        "password for admin must be changed").endswith(
            "admin must be changed")
