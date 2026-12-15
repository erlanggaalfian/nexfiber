"""Putaran 611 backend: hash kata sandi tersimpan yang korup.

verify_password berjanji "hash korup = bukan password yang benar,
bukan 500", tetapi hanya menangkap VerifyMismatchError dan
InvalidHash. Hash berformat argon2 yang parameter/salt/encoding-nya
rusak (suntingan manual, migrasi parsial) melempar VerificationError
induknya ("Salt is too short", "Decoding failed", "Memory allocation
error" untuk m raksasa), sehingga login dan ganti kata sandi
menjawab 500 untuk akun itu, bukan penolakan jujur.
"""

from app.core.security import hash_password, verify_password


def test_corrupt_argon2_hash_is_false_not_error():
    # Salt terlalu pendek untuk parameter argon2.
    assert verify_password(
        "x", "$argon2id$v=19$m=999999999,t=999,p=999$c2FsdA$aGFzaA") is False
    # Salt bukan base64 yang bisa didekode.
    assert verify_password(
        "x", "$argon2id$v=19$m=8,t=1,p=1$!!!$aGFzaA") is False


def test_hash_with_impossible_memory_param_is_false_not_error():
    hashed = hash_password("lama-12345")
    # m= di luar kemampuan alokasi: VerificationError, bukan 500.
    corrupt = hashed.replace("m=65536", "m=4294967295")
    assert corrupt != hashed
    assert verify_password("lama-12345", corrupt) is False


def test_valid_hash_still_verifies():
    hashed = hash_password("lama-12345")
    assert verify_password("lama-12345", hashed) is True
    assert verify_password("salah", hashed) is False
    assert verify_password("lama-12345", "bukan-hash") is False
