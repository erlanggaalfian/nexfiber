"""Putaran 626: lockout kredensial menilai percobaan yang sedang berjalan.

Cek lockout lama hanya menghitung kegagalan yang SUDAH tercatat,
lalu menunggu verify argon2 (await) sebelum mencatat kegagalan
baru. Ledakan percobaan bersamaan untuk kunci (IP, username) yang
sama karena itu semuanya lolos cek sebelum satu pun tercatat:
12 tebakan bersamaan semuanya sampai verify, bukan berhenti di
MAX_FAILS. Perbaikan menghitung percobaan berjalan (reservasi)
pada cek yang sama untuk login dan ganti kata sandi, yang berbagi
penghitung lockout yang sama.
"""

import asyncio
from types import SimpleNamespace

import pytest

from app.core.exceptions import UnauthorizedError
from app.services import auth_service


class _Db:
    def __init__(self, user):
        self.user = user

    async def scalar(self, _stmt):
        return self.user

    async def commit(self):
        return None


def _user():
    return SimpleNamespace(
        id=7, username="budi", is_active=True, deleted_at=None,
        password_hash="hash", role="user", last_login_at=None,
        must_change_password=False)


@pytest.fixture(autouse=True)
def _bersih(monkeypatch):
    auth_service._fails.clear()
    if hasattr(auth_service, "_pending_attempts"):
        auth_service._pending_attempts.clear()

    async def _log(*_args, **_kwargs):
        return None

    monkeypatch.setattr(auth_service, "log_activity", _log)
    yield
    auth_service._fails.clear()
    if hasattr(auth_service, "_pending_attempts"):
        auth_service._pending_attempts.clear()


def _verify_terhalang(monkeypatch):
    """Verify yang menahan semua pemanggil sampai dilepas tes."""
    panggilan = []
    lepas = asyncio.Event()

    async def _verify(_candidate, _hashed):
        panggilan.append(1)
        await lepas.wait()
        return False

    monkeypatch.setattr(auth_service, "verify_password_async", _verify)
    return panggilan, lepas


@pytest.mark.asyncio
async def test_login_bersamaan_berhenti_di_max_fails(monkeypatch):
    panggilan, lepas = _verify_terhalang(monkeypatch)
    db = _Db(_user())
    tugas = [asyncio.create_task(
        auth_service.login(db, "budi", f"salah-{i}", "10.0.0.9"))
        for i in range(12)]
    await asyncio.sleep(0.05)
    lepas.set()
    hasil = await asyncio.gather(*tugas, return_exceptions=True)

    # Hanya MAX_FAILS tebakan yang boleh sampai verify; sisanya
    # 429 lockout tanpa membayar argon2.
    assert len(panggilan) == auth_service.MAX_FAILS
    assert sum(isinstance(h, UnauthorizedError) for h in hasil) \
        == auth_service.MAX_FAILS
    assert sum(isinstance(h, auth_service.TooManyAttempts)
               for h in hasil) == 12 - auth_service.MAX_FAILS


@pytest.mark.asyncio
async def test_ganti_password_bersamaan_berhenti_di_max_fails(
        monkeypatch):
    panggilan, lepas = _verify_terhalang(monkeypatch)
    db = _Db(_user())
    tugas = [asyncio.create_task(auth_service.change_password(
        db, _user(), f"salah-{i}", "baru-123", "10.0.0.9"))
        for i in range(12)]
    await asyncio.sleep(0.05)
    lepas.set()
    hasil = await asyncio.gather(*tugas, return_exceptions=True)

    assert len(panggilan) == auth_service.MAX_FAILS
    assert sum(isinstance(h, UnauthorizedError) for h in hasil) \
        == auth_service.MAX_FAILS
    assert sum(isinstance(h, auth_service.TooManyAttempts)
               for h in hasil) == 12 - auth_service.MAX_FAILS
