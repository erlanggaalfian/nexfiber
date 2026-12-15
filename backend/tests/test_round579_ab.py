"""Putaran 579 (A): konfirmasi hapus OLT menilai nama kanonis yang tampil.

OltOut/OltQuickSearchOut menampilkan nama OLT lewat
required_text_out(100) sejak putaran 541: spasi tepi warisan
dibuang. delete_olt membandingkan confirm_name dengan olt.name
mentah, jadi OLT warisan bernama "  OLT-WNG  " tidak pernah bisa
dihapus selagi masih punya ONU: operator mengetik persis nama
yang tampil ("OLT-WNG") dan tetap dijawab 409. Perbandingan
wajib memakai bentuk kanonis yang sama di kedua sisi, dan nama
yang benar-benar berbeda tetap ditolak.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core.exceptions import ConflictError
from app.services import olt_service, tr069_service


def _wire(monkeypatch, olt):
    monkeypatch.setattr(olt_service, "get_olt",
                        AsyncMock(return_value=olt))
    monkeypatch.setattr(olt_service.olt_repo, "lock_olt",
                        AsyncMock(return_value=olt))
    monkeypatch.setattr(olt_service.job_repo, "running_jobs_for_olt",
                        AsyncMock(return_value=[]))
    monkeypatch.setattr(olt_service.olt_repo, "count_onus",
                        AsyncMock(return_value=3))
    monkeypatch.setattr(olt_service.job_repo, "cancel_running_for_olt",
                        AsyncMock(return_value=0))
    monkeypatch.setattr(olt_service.job_repo, "cancel_pending_for_olt",
                        AsyncMock())
    monkeypatch.setattr(olt_service.olt_onboarding, "cancel_chain",
                        AsyncMock())
    monkeypatch.setattr(tr069_service, "enqueue_device_cleanups",
                        AsyncMock())
    monkeypatch.setattr(olt_service.olt_repo, "soft_delete_onus",
                        AsyncMock(return_value=3))
    monkeypatch.setattr(olt_service, "log_activity", AsyncMock())
    return SimpleNamespace(execute=AsyncMock(return_value=[]),
                           commit=AsyncMock())


def _olt():
    return SimpleNamespace(id=7, name="  OLT-WNG  ", deleted_at=None,
                           is_active=True, owner_id=5)


_USER = SimpleNamespace(id=5, role="admin", admin_id=None)


@pytest.mark.asyncio
@pytest.mark.parametrize("confirm_name", ["OLT-WNG", "  OLT-WNG  "])
async def test_delete_olt_confirm_canonical_name(monkeypatch, confirm_name):
    olt = _olt()
    db = _wire(monkeypatch, olt)
    await olt_service.delete_olt(db, 7, _USER, confirm_name)
    assert olt.deleted_at is not None
    assert olt.is_active is False
    db.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_delete_olt_confirm_wrong_name_still_conflict(monkeypatch):
    olt = _olt()
    db = _wire(monkeypatch, olt)
    with pytest.raises(ConflictError):
        await olt_service.delete_olt(db, 7, _USER, "OLT-GBB")
    assert olt.deleted_at is None
    db.commit.assert_not_awaited()
