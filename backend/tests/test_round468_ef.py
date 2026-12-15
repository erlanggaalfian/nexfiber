"""Putaran 468 E/F: hash dummy login tidak dihitung saat import.

Hash dummy untuk timing oracle login (user tidak ada/nonaktif)
sebelumnya dibuat dengan hash_password() pada level modul
auth_service: tiap proses API dan tiap koleksi tes membayar
satu argon2 penuh (terukur self-time import auth_service
sekitar 220 ms) hanya untuk nilai yang tidak pernah berubah
selama proses hidup. Hash-nya kini konstanta berparameter
argon2 yang sama persis dengan hasher aktif, jadi biaya
verify pada jalur user-tidak-ada tidak berubah; tes parameter
di bawah gagal bila default hasher kelak berubah dan konstanta
ini harus dibuat ulang supaya biaya timing-nya tetap setara.
"""

import importlib
import re

from app.core import security
from app.services import auth_service


def test_import_auth_service_tanpa_hash_argon2(monkeypatch):
    """Reload modul tidak memanggil hash_password sama sekali."""
    calls = []
    original = security.hash_password

    def counting(raw):
        calls.append(raw)
        return original(raw)

    monkeypatch.setattr(security, "hash_password", counting)
    try:
        importlib.reload(auth_service)
    finally:
        monkeypatch.undo()
        importlib.reload(auth_service)
    assert calls == []


def test_hash_dummy_setara_biaya_hasher_aktif():
    """Parameter dummy sama dengan hasher aktif dan formatnya sah.

    check_needs_rehash False membuktikan parameter (memori,
    waktu, paralelisme, panjang hash/salt) konstanta dummy
    masih persis parameter yang dipakai hash akun nyata,
    sehingga verify dummy berbiaya sama dengan verify nyata.
    Nilai dummy bukan hash password yang diketahui: kandidat
    apa pun tidak pernah cocok dengannya.
    """
    dummy = auth_service._DUMMY_HASH
    match = re.fullmatch(
        r"\$argon2id\$v=19\$m=(\d+),t=(\d+),p=(\d+)\$[^$]+\$[^$]+",
        dummy)
    assert match is not None
    memory, time_cost, parallelism = (int(g) for g in match.groups())
    assert (memory, time_cost, parallelism) == (
        security._hasher.memory_cost,
        security._hasher.time_cost,
        security._hasher.parallelism)
    assert security._hasher.check_needs_rehash(dummy) is False
    assert security.verify_password("kandidat-apa-pun", dummy) is False
    assert security.verify_password("", dummy) is False
