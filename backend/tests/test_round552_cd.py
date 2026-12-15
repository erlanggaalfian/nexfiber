"""Putaran 552 C/D: label cookie majemuk dan bentuk JSON teredaksi.

Sensor terstruktur is_secret_key_name mengenal cookie sebagai
substring di mana pun pada nama kunci (sessionCookie, setCookie,
http_cookie, cookie_header semuanya rahasia), dan bentuk header
polos Cookie/Set-Cookie teredaksi sampai akhir baris sejak
putaran 149/179. Tetapi pola teks _SECRET_COOKIE_RE hanya
mengenal label persis set-cookie/cookie berimbuhan
value/string/text menempel dan pemisah [:=] tepat sesudahnya:
bentuk majemuk menempel (sessionCookie, setCookie, authCookie,
CookieHeader), berunderscore (http_cookie, cookie_header),
berindeks (cookie2), dan bentuk JSON/repr berkutip
("cookie": "...", 'setCookie': '...') lolos utuh ke
raw_command/raw_output, log aktivitas, dan pesan galat ACS
yang menggemakan header/JSON itu sebagai teks bebas.
"""

from app.drivers.errors import is_secret_key_name, redact_secrets

SECRET = "Sesi552Rahasia"


def test_label_cookie_majemuk_header_teredaksi():
    for label in ("sessionCookie", "setCookie", "authCookie",
                  "http_cookie", "cookie_header", "CookieHeader",
                  "cookie2", "session_cookie"):
        assert is_secret_key_name(label), label
        assert SECRET not in redact_secrets(
            f"{label}: sess={SECRET}; theme=dark"), label
        assert SECRET not in redact_secrets(
            f"{label}=sess={SECRET}"), label


def test_nilai_cookie_header_utuh_sampai_akhir_baris():
    out = redact_secrets(f"CookieHeader: sess={SECRET}; theme=dark")
    assert SECRET not in out
    assert "theme=dark" not in out


def test_cookie_bentuk_json_dan_repr_teredaksi():
    for text in (
            '{"cookie": "sess=' + SECRET + '", "ok": true}',
            '{"setCookie": "sess=' + SECRET + '", "ok": true}',
            '{"sessionCookie": "' + SECRET + '", "ok": true}',
            "{'cookie': 'sess=" + SECRET + "', 'ok': True}",
            '{\\"cookie\\": \\"sess=' + SECRET + '\\", \\"ok\\": true}',
            '{"cookie": "sess=' + SECRET):
        out = redact_secrets(text)
        assert SECRET not in out, text
    # Nilai terkuotasi berhenti di kutip penutupnya: field JSON
    # sesudahnya bukan bagian nilai cookie dan tetap terbaca.
    out = redact_secrets(
        '{"cookie": "sess=' + SECRET + '", "ok": true}')
    assert '"ok": true' in out


def test_cookie_polos_dan_set_cookie_tetap_teredaksi():
    assert SECRET not in redact_secrets(f"Cookie: sess={SECRET}")
    assert SECRET not in redact_secrets(
        f"Set-Cookie: sess={SECRET}; Path=/")
    assert SECRET not in redact_secrets(f"cookieValue={SECRET}")


def test_kata_cookie_sah_tetap_utuh():
    for text in ("cookies: enabled",
                 "cookiepolicy: strict",
                 "cookie jar is empty",
                 "monkey: banana"):
        assert redact_secrets(text) == text, text
