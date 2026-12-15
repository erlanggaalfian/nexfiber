"""Putaran 355 E/F: gerbang substring redact_secrets dan pola
terkompilasi parse description ONU.

E355-1: redact_secrets menjalankan 18 pola regex + split/join
wrap pada SETIAP string, termasuk string polos tanpa kata
kunci rahasia apa pun (nama pelanggan, serial, perintah show).
Jalur ini dipanggil per string payload/result job pada tiap
frame SSE dan halaman daftar job (redact_job/_scrub_value/
_redact_result_value) serta per kepala raw log. Terukur lokal:
string polos pendek sekitar 68-92 us, teks polos 2,4 KB
sekitar 4,7 ms, padahal tidak satu pun pola bisa cocok tanpa
substring pemicunya. Gerbang substring (lower + any) menolak
teks tanpa pemicu dalam sekitar 6 us; teks berpemicu tetap
melewati seluruh pola persis seperti sebelumnya.

E355-2: parse_zone_splitter (fallback baris Configured dan
ekspor CSV sampai 50.000 baris) serta parse_device_description
(sinkron onboarding per ONU) membangun pola regex dari string
rf-string pada tiap panggilan _field dan memakai re.search/
re.sub berstring pola untuk token, pembersihan splitter, dan
penyatuan baris. Pola kini terkompilasi sekali di modul dan
teks tanpa token zone_/odb_ ditolak gerbang substring.
"""

import re

from app.drivers import errors
from app.services import onu_device_metadata as metadata
from app.services.onu_device_metadata import (
    parse_device_description,
    parse_zone_splitter,
)

_PATTERN_NAMES = (
    "_SECRET_ALGO_RE", "_SECRET_AUTHKEY_RE", "_SECRET_KEYSTRING_RE",
    "_SECRET_PRIVACYMODE_RE", "_SECRET_SECURITYNAME_RE",
    "_SECRET_AUTHMODE_RE", "_SECRET_COOKIE_RE",
    "_SECRET_AUTH_HEADER_RE", "_SECRET_PSK_RE", "_SECRET_SESSION_RE",
    "_SECRET_CRED_LABEL_RE", "_SECRET_CRED_RE", "_SECRET_RE",
    "_SECRET_KEY_RE", "_SECRET_GLUED_RE", "_SECRET_SEGMENT_RE",
    "_SNMP_HOST_RE", "_URL_USERINFO_RE",
)


class _CountingPattern:
    def __init__(self, real, counter):
        self._real = real
        self._counter = counter

    def sub(self, repl, text):
        self._counter[0] += 1
        return self._real.sub(repl, text)


def test_redact_teks_polos_tanpa_satu_pun_pola_regex(monkeypatch):
    counter = [0]
    for name in _PATTERN_NAMES:
        monkeypatch.setattr(
            errors, name,
            _CountingPattern(getattr(errors, name), counter))
    plain = [
        "show gpon onu state gpon-olt_1/1/1",
        "Budi Santoso pelanggan Griya Rivera",
        "interface gpon-onu_1/2/3:4 description pelanggan tcont 1",
        "",
    ]
    for text in plain:
        assert errors.redact_secrets(text) == text
    assert counter[0] == 0


# Setiap keluarga pemicu pola: nilai rahasia tidak boleh
# bertahan sesudah gerbang substring dipasang.
_SECRET_CASES = [
    ("pppoe 1 username budi password rahasia123", "rahasia123"),
    ("wifi_key = abcdef123", "abcdef123"),
    ("ConnectionRequestPassword: s3cretvalue", "s3cretvalue"),
    ("snmp-server host 10.0.0.1 version 2c public123", "public123"),
    ("privacy-mode aes256 cipher privval", "privval"),
    ("params securityname commval123", "commval123"),
    ("session=abc123def", "abc123def"),
    ("Cookie: sid=abc123; theme=dark", "abc123"),
    ("wpa psk mypskvalue", "mypskvalue"),
    ("otp: 123456", "123456"),
    ("credential=hunter2x", "hunter2x"),
    ("auth sha authvalue123 priv aes privvalue123", "authvalue123"),
    ("auth sha authvalue123 priv aes privvalue123", "privvalue123"),
    ("key-string 7 keyvalue123", "keyvalue123"),
    ("ntp authentication-key 1 md5 ntpvalue123", "ntpvalue123"),
    ("authentication-mode md5 cipher modevalue123", "modevalue123"),
    ("checkcode 12345678", "12345678"),
    ("community public123", "public123"),
    ("http://user:sandi123@host.local:7547/path", "sandi123"),
    ("token tokenvalue123", "tokenvalue123"),
    ("pin 987654", "987654"),
    ("secret secretvalue123", "secretvalue123"),
]


def test_redact_semua_keluarga_pemicu_tetap_teredaksi():
    for text, secret in _SECRET_CASES:
        out = errors.redact_secrets(text)
        assert secret not in out, text
        assert "<REDACTED>" in out, text


def test_redact_wrap_dan_prosa_tidak_berubah():
    # Fragmen wrap sesudah <REDACTED> literal tetap diredaksi
    # (gerbang memuat pemicu "<redacted>").
    assert errors.redact_secrets(
        "baris <REDACTED>\ntokentunggal") == "baris <REDACTED>\n<REDACTED>"
    assert errors.redact_secrets(
        "password rahasia\nfragmenwrap") == "password <REDACTED>\n<REDACTED>"
    # Prosa berpemicu tetapi bukan nilai rahasia tetap utuh.
    for text in ("session timeout 300",
                 "credentials expired kemarin",
                 "monkey business bypass"):
        assert errors.redact_secrets(text) == text


def test_parse_description_tanpa_regex_string(monkeypatch):
    counter = [0]
    real_search, real_sub = re.search, re.sub

    def counting_search(*args, **kwargs):
        counter[0] += 1
        return real_search(*args, **kwargs)

    def counting_sub(*args, **kwargs):
        counter[0] += 1
        return real_sub(*args, **kwargs)

    monkeypatch.setattr(metadata.re, "search", counting_search)
    monkeypatch.setattr(metadata.re, "sub", counting_sub)
    assert parse_zone_splitter(
        "name_Budi_zone_Wonosobo_descr_Jl Merdeka 1"
        "_odb_WNG-01B0102_authd_20240101") == ("Wonosobo", "WNG-01B0102")
    assert parse_zone_splitter("Pelanggan biasa tanpa token") == (None, None)
    meta = parse_device_description(
        "name_Budi_zone_Wonosobo_descr_Jl Merdeka 1"
        "_odb_WNG-01B0102_authd_20240101")
    assert meta.zone == "Wonosobo"
    assert meta.splitter == "WNG-01B0102"
    assert counter[0] == 0


def test_parse_description_hasil_tidak_berubah():
    assert parse_zone_splitter(
        "zone_Griya Rivera_odb_ODP WNG-02A0304 lat -7.1 long 109.2"
    ) == ("Griya Rivera", "WNG-02A0304")
    assert parse_zone_splitter("odb_WNG-01B0102_auth") == (None, "WNG-01B0102")
    assert parse_zone_splitter("") == (None, None)
    assert parse_zone_splitter(None) == (None, None)
    meta = parse_device_description(
        "name_X_zone_Z1_descr_A\nB_odb_ABC-01_authd_20231231")
    assert (meta.zone, meta.address, meta.splitter) == ("Z1", "A B", "ABC-01")
    assert str(meta.authorized_on) == "2023-12-31"
    bebas = parse_device_description("Pelanggan biasa tanpa token")
    assert bebas.structured is False
    assert bebas.free_text == "Pelanggan biasa tanpa token"
