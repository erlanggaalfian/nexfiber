"""Putaran 247 (A API + B lapisan data).

Temuan yang diperbaiki:

A247-1 Kode status ganti password. Password lama yang salah pada
POST /api/auth/change-password dijawab 422 (ValidationAppError),
padahal itu kegagalan kredensial, bukan bentuk permintaan tidak
valid. Login menjawab keadaan yang sama dengan 401
(UnauthorizedError, yang docstring-nya sendiri menyatakan
"kredensial salah: 401, bukan 422"). Perbaikan berpasangan:
backend menjawab 401 untuk password lama salah, frontend
mengecualikan endpoint ini dari redirect 401 ke login (sesi masih
sah; formulir menampilkan pesan galat di tempat). Password baru
yang sama dengan yang lama tetap 422 karena itu penolakan
kebijakan atas permintaan yang sah bentuknya, bukan kegagalan
identitas. Lockout tetap 429 dan audit kegagalan tetap tercatat
dengan alasan yang sama.

Area B diaudit tanpa perbaikan pada putaran ini (rincian di
laporan putaran): agregasi dashboard/count_pending memakai
predikat soft-delete dan scope yang sama dengan daftar,
dashboard_counts_by_olt menyaring deleted_at, penulis status ONU
tunggal menolak nilai di luar enum menjadi "unknown", filter
status/state Configured divalidasi tertutup di router dan
service, date_bin selalu menerima timedelta, dan query .all()
yang tersisa terikat cakupan (per OLT, per himpunan id, atau
tabel master kecil).
"""

from types import SimpleNamespace

import pytest

from app.core.exceptions import UnauthorizedError, ValidationAppError
from app.core.security import hash_password, verify_password
from app.services import auth_service


class _FakeDb:
    def __init__(self):
        self.commits = 0

    async def commit(self):
        self.commits += 1


def _user(**kw):
    base = dict(id=7, username="budi",
                password_hash=hash_password("lama-12345"),
                must_change_password=True)
    base.update(kw)
    return SimpleNamespace(**base)


@pytest.fixture(autouse=True)
def _clean_fails():
    auth_service._fails.clear()
    yield
    auth_service._fails.clear()


async def test_wrong_old_password_is_401_not_422(monkeypatch):
    reasons = []

    async def _capture(_db, _user, _ip, reason):
        reasons.append(reason)

    monkeypatch.setattr(auth_service, "_log_change_password_failure",
                        _capture)
    user = _user()
    before = user.password_hash
    with pytest.raises(UnauthorizedError) as exc:
        await auth_service.change_password(
            _FakeDb(), user, "salah-total", "baru-beda-678",
            ip="10.0.0.1")
    assert exc.value.status_code == 401
    assert "Current password is incorrect" in exc.value.message
    # Perilaku lain tidak berubah: hash utuh, flag tetap menyala,
    # audit mencatat alasan yang sama, lockout menghitung gagal.
    assert user.password_hash == before
    assert user.must_change_password is True
    assert reasons == ["wrong_old_password"]
    assert ("10.0.0.1", "budi") in auth_service._fails


async def test_same_password_stays_422(monkeypatch):
    async def _noop(*_a, **_k):
        return None

    monkeypatch.setattr(auth_service, "_log_change_password_failure",
                        _noop)
    user = _user()
    with pytest.raises(ValidationAppError) as exc:
        await auth_service.change_password(
            _FakeDb(), user, "lama-12345", "lama-12345", ip="10.0.0.1")
    assert exc.value.status_code == 422
    assert user.must_change_password is True


async def test_correct_change_still_works(monkeypatch):
    async def _noop(*_a, **_k):
        return None

    monkeypatch.setattr(auth_service, "log_activity", _noop)
    user = _user()
    await auth_service.change_password(
        _FakeDb(), user, "lama-12345", "baru-beda-678", ip="10.0.0.1")
    assert user.must_change_password is False
    assert verify_password("baru-beda-678", user.password_hash)


def test_status_code_parity_with_login():
    # Login melempar UnauthorizedError untuk kredensial salah;
    # ganti password kini memakai kelas yang sama, dan 422 tetap
    # khusus pelanggaran bentuk/kebijakan.
    assert UnauthorizedError.status_code == 401
    assert ValidationAppError.status_code == 422
