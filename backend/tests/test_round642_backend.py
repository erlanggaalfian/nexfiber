"""Putaran 642 backend: username login ber-NUL/surogat tunggal.

Skema login menerima escape JSON \\u0000 pada username (maks 64
karakter, tanpa pola), dan sisi log aktivitas sudah dibersihkan
db_safe_text sejak putaran 287. Tetapi lookup akun di
auth_service.login meneruskan username itu apa adanya sebagai
parameter teks ke Postgres: kolom text dan parameter teks
menolak NUL (22021, catatan core/like.py) dan surogat tunggal
tidak bisa dikodekan UTF-8 oleh driver, jadi percobaan login
tanpa autentikasi itu menjawab 500, bukan 401 "Incorrect
username or password" seperti kredensial salah lain, dan
kegagalannya tidak tercatat ke lockout maupun audit.

Username semacam itu tidak mungkin cocok akun mana pun
(username tersimpan tidak bisa memuat NUL/surogat tunggal),
jadi jalur yang benar adalah jalur user-tidak-ada yang sudah
ada: verify dummy berbiaya sama, kegagalan tercatat, 401 yang
sama, tanpa query lookup yang pasti meledak di database.
"""

import pytest

from app.core.exceptions import UnauthorizedError
from app.services import auth_service


class _Db:
    """Sesi palsu: mencatat query lookup dan commit."""

    def __init__(self):
        self.scalar_calls = 0
        self.commits = 0

    async def scalar(self, _stmt):
        self.scalar_calls += 1
        return None

    async def commit(self):
        self.commits += 1


@pytest.fixture(autouse=True)
def _bersih(monkeypatch):
    auth_service._fails.clear()
    auth_service._pending_attempts.clear()
    catatan = {"verify": [], "log": []}

    async def _verify(candidate, hashed):
        catatan["verify"].append((candidate, hashed))
        return False

    async def _log(_db, **kwargs):
        catatan["log"].append(kwargs)

    monkeypatch.setattr(auth_service, "verify_password_async", _verify)
    monkeypatch.setattr(auth_service, "log_activity", _log)
    yield catatan
    auth_service._fails.clear()
    auth_service._pending_attempts.clear()


@pytest.mark.asyncio
@pytest.mark.parametrize("username", ["budi\x00x", "\x00", "budi\ud800x"])
async def test_login_username_tidak_bisa_disimpan_db_401_bukan_query(
        username, _bersih):
    db = _Db()
    with pytest.raises(UnauthorizedError) as exc:
        await auth_service.login(db, username, "salah", "10.0.0.9")

    # 401 yang sama persis dengan kredensial salah lain.
    assert exc.value.status_code == 401
    assert exc.value.message == "Incorrect username or password"
    # Lookup tidak pernah dikirim ke Postgres: parameternya
    # pasti ditolak database dan mengubah 401 menjadi 500.
    assert db.scalar_calls == 0
    # Biaya verify dummy tetap dibayar (anti timing oracle),
    # kegagalan tercatat ke lockout dan audit, lalu commit.
    assert _bersih["verify"] == [("salah", auth_service._DUMMY_HASH)]
    assert len(auth_service._fails[("10.0.0.9", username)]) == 1
    assert len(_bersih["log"]) == 1
    assert _bersih["log"][0]["success"] is False
    assert db.commits == 1


@pytest.mark.asyncio
async def test_login_username_biasa_tetap_lookup_db(_bersih):
    db = _Db()
    with pytest.raises(UnauthorizedError):
        await auth_service.login(db, "budi", "salah", "10.0.0.9")
    assert db.scalar_calls == 1
    assert _bersih["verify"] == [("salah", auth_service._DUMMY_HASH)]
