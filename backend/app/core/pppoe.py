"""Satu definisi bentuk kredensial PPPoE yang bisa diterapkan.

Dipakai gerbang authorize (penyimpanan kredensial), penerapan
Mode ONU OMCI, dan validasi wan_mode TR-069. Bentuk lama tiap
pintu memakai aturannya sendiri: authorize menyimpan username
100 karakter atau password ber-spasi, lalu penerapan Mode ONU
menolaknya 422 sehingga kredensial tersimpan tidak pernah bisa
dipakai. Aturan di sini adalah aturan penerapan OMCI yang
paling ketat (token CLI tunggal): username 1-64 karakter
[A-Za-z0-9@._-], password 1-64 tanpa spasi, ';', '?', atau
karakter kontrol ('?' membuka bantuan interaktif CLI ZTE dan
memotong perintah di tengah jalan)."""

import re

PPPOE_USER_RE = re.compile(r"^[A-Za-z0-9@._\-]{1,64}$")
PPPOE_PASS_RE = re.compile(r"^[^\s;?\x00-\x1f\x7f]{1,64}$")


def _has_control(value: str) -> bool:
    return any(ord(c) < 32 or ord(c) == 127 for c in value)


def validate_pppoe_credentials(username, password) -> None:
    """Pasangan kredensial PPPoE sah, atau ValueError berlabel."""
    if not isinstance(username, str) or not PPPOE_USER_RE.match(username):
        if isinstance(username, str) and _has_control(username):
            raise ValueError(
                "PPPoE Username must not contain control characters")
        raise ValueError("PPPoE Username is invalid")
    if not isinstance(password, str) or not PPPOE_PASS_RE.match(password):
        if isinstance(password, str) and _has_control(password):
            raise ValueError(
                "PPPoE Password must not contain control characters")
        raise ValueError("PPPoE Password is invalid")
