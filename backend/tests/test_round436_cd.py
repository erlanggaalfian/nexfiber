"""Putaran 436 D1: label tipe nilai berpemisah [:=] bocor.

Token tipe/mode di antara kata kunci rahasia dan nilainya
(hash, cipher, type, level, read/write, algoritme, digit)
hanya dikonsumsi awalan bila diikuti spasi (putaran 272/311),
jadi bentuk label "password hash: <nilai>" meredaksi kata
"hash:" dan membocorkan nilai aslinya utuh, padahal bentuk
ber-spasi "password hash <nilai>" dan bentuk menempel
"password_hash: <nilai>" sama-sama teredaksi. Kelas yang
sama pada pola beralgoritme (auth/priv, authentication-key,
key-string, privacy-mode, authentication-mode, securityname
cipher) dan token salt yang belum dikenal awalan sama sekali
("password salt <nilai>" pun bocor).
"""

import pytest

from app.drivers.errors import redact_secrets

VALUE = "Val436Secret"


@pytest.mark.parametrize("text", [
    f"password hash: {VALUE}",
    f"password hash= {VALUE}",
    f"password hash : {VALUE}",
    f"password digest: {VALUE}",
    f"password salt {VALUE}",
    f"password salt: {VALUE}",
    f"token salt: {VALUE}",
    f"password cipher: {VALUE}",
    f"password simple: {VALUE}",
    f"password encrypted: {VALUE}",
    f"password type: {VALUE}",
    f"secret level: {VALUE}",
    f"secret 5: {VALUE}",
    f"password 7: {VALUE}",
    f"password aes256: {VALUE}",
    f"password md5: {VALUE}",
    f"community read: {VALUE}",
    f"community write: {VALUE}",
    f"snmp-agent community read: {VALUE}",
    f"psk cipher: {VALUE}",
    f"wifi_key hash: {VALUE}",
    f"securityname cipher: {VALUE}",
    f"auth sha256: {VALUE}",
    f"priv aes256: {VALUE}",
    f"priv aes 128: {VALUE}",
    f"authentication-key md5: {VALUE}",
    f"authentication-key 1: {VALUE}",
    f"key-string 7: {VALUE}",
    f"privacy-mode aes256: {VALUE}",
    f"authentication-mode md5: {VALUE}",
])
def test_d436_1_label_tipe_berpemisah_teredaksi(text):
    assert VALUE not in redact_secrets(text)


@pytest.mark.parametrize("text", [
    # Bentuk ber-spasi lama tetap teredaksi.
    f"password hash {VALUE}",
    f"password type 7 {VALUE}",
    f"community read {VALUE}",
    f"auth sha256 {VALUE}",
    # Teks sah tanpa kata kunci rahasia tidak berubah.
    "hash of the file is unchanged",
    "reading group meets weekly",
])
def test_d436_1_bentuk_lama_dan_teks_sah(text):
    out = redact_secrets(text)
    assert VALUE not in out
    if VALUE not in text:
        assert out == text
