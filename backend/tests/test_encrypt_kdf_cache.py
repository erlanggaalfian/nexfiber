"""Enkripsi kredensial tidak boleh membakar KDF berulang (2026-12-05).

Adopsi inventaris mengenkripsi ulang password PPPoE 113 ONU tiap
siklus metrik; salt acak per nilai membuat derivasi PBKDF2 0,63
detik tidak pernah kena cache: 71 detik dari 115 detik job.
Enkripsi kini memakai salt per proses (derivasi sekali, IV Fernet
tetap acak per token) dan jalur sinkron melewatkan enkripsi ulang
bila plaintext tidak berubah.
"""
from app.core.security import (
    decrypt_secret, encrypt_secret, encrypt_secret_if_changed)


def test_roundtrip_tetap():
    token = encrypt_secret("rahasia-pppoe")
    assert token.startswith(b"v2:")
    assert decrypt_secret(token) == "rahasia-pppoe"


def test_salt_proses_sama_token_tetap_unik():
    a = encrypt_secret("sama")
    b = encrypt_secret("sama")
    salt_a = a.split(b":", 2)[1]
    salt_b = b.split(b":", 2)[1]
    assert salt_a == salt_b
    assert a != b
    assert decrypt_secret(a) == decrypt_secret(b) == "sama"


def test_if_changed_mempertahankan_ciphertext():
    token = encrypt_secret("tetap")
    assert encrypt_secret_if_changed(token, "tetap") == token


def test_if_changed_mengenkripsi_bila_berubah():
    token = encrypt_secret("lama")
    baru = encrypt_secret_if_changed(token, "baru")
    assert baru != token
    assert decrypt_secret(baru) == "baru"


def test_if_changed_kosong_dan_rusak():
    assert encrypt_secret_if_changed(b"v2:rusak", None) is None
    assert encrypt_secret_if_changed(None, "") is None
    token = encrypt_secret_if_changed(b"bukan-token", "isi")
    assert decrypt_secret(token) == "isi"
