"""Putaran 644 backend: penjaga Superadmin aktif terakhir.

DECISIONS: "Superadmin aktif terakhir tidak bisa dinonaktifkan/
dihapus". Penjaga lama hanya membandingkan hitungan Superadmin
aktif <= 1 tanpa menilai apakah targetnya sendiri aktif, jadi
Superadmin yang SUDAH nonaktif tidak pernah bisa dihapus atau
didemote selama tepat satu Superadmin aktif lain tersisa:
menghapus/menurunkan baris nonaktif itu tidak mengurangi jumlah
Superadmin aktif sama sekali. Skenario nyata: dua Superadmin,
satu dinonaktifkan (sah), lalu yang nonaktif hendak dihapus,
dijawab 409 "The last Superadmin cannot be deactivated"
selamanya.
"""

import pytest

from app.core.exceptions import ConflictError
from app.models.user import User
from app.services import user_service


class _FakeDb:
    """db.scalar berurutan: count_children lalu
    count_active_superadmins (urutan panggilan
    _check_deactivable)."""

    def __init__(self, *scalars):
        self._scalars = list(scalars)

    async def scalar(self, _stmt):
        return self._scalars.pop(0)


def _superadmin(*, is_active: bool) -> User:
    return User(id=7, username="t644", full_name="t644",
                password_hash="x", role="superadmin",
                is_active=is_active)


@pytest.mark.asyncio
async def test_inactive_superadmin_deletable_when_one_active_remains():
    # Anak 0, Superadmin aktif tersisa 1 (orang lain): target
    # nonaktif bukan Superadmin aktif terakhir, jadi
    # _check_deactivable (dipakai delete_user dan jalur
    # nonaktif update_user) tidak boleh menolak.
    db = _FakeDb(0, 1)
    await user_service._check_deactivable(
        db, _superadmin(is_active=False), olt_count=0)


@pytest.mark.asyncio
async def test_demote_guard_helper_judges_target_activity():
    # Penjaga demote update_user memakai helper yang sama:
    # target nonaktif bukan Superadmin aktif terakhir (dan
    # hitungan tidak perlu ditanyakan), target aktif dengan
    # hitungan 1 adalah, hitungan 2 bukan.
    assert await user_service._is_last_active_superadmin(
        _FakeDb(), _superadmin(is_active=False)) is False
    assert await user_service._is_last_active_superadmin(
        _FakeDb(1), _superadmin(is_active=True)) is True
    assert await user_service._is_last_active_superadmin(
        _FakeDb(2), _superadmin(is_active=True)) is False


@pytest.mark.asyncio
async def test_last_active_superadmin_still_protected():
    # Pin perilaku lama: target aktif dan hitungan aktif 1
    # tetap ditolak.
    db = _FakeDb(0, 1)
    with pytest.raises(ConflictError):
        await user_service._check_deactivable(
            db, _superadmin(is_active=True), olt_count=0)
